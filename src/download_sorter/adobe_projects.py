"""Know which files Premiere Pro and After Effects projects use, so sorting never breaks them.

Both apps remember each clip by its full location. Move the clip and the project shows it
as offline (Premiere Pro) or missing (After Effects). So a file a project uses stays put.

* **Reading.** A project is only ever read, never changed. A ``.prproj`` is gzipped XML and
  an ``.aep`` keeps each location as a small JSON record inside a binary file. Rather than
  depend on tag names that change between versions, the reader picks out every full path
  written in the file. A path nobody uses any more costs nothing: at worst a file stays put.
* **Finding.** Projects are looked for in the watched folders, in Documents, Desktop and
  Videos (also in OneDrive), in Windows' list of recently opened files and in the two apps'
  own lists of recent projects. Each search is limited in time and size.
* **Remembering.** What was found is saved next to the sorter's settings. A project on a
  drive that isn't connected still counts, and one that disappears counts for another day,
  because apps replace the file while they save it. For the same reason a clip is let go only
  when a project that finished saving no longer names it.

``refresh`` reads the disk: call it off the main thread. Lookups only read memory.
Nothing here ever raises into sorting. Qt-free.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
import html
import json
import logging
import os
from pathlib import Path
import re
import sys
import threading
import time
from typing import Any
import zlib

PREMIERE = "Premiere Pro"
AFTER_EFFECTS = "After Effects"
PROJECT_APPS: dict[str, str] = {".prproj": PREMIERE, ".aep": AFTER_EFFECTS, ".aepx": AFTER_EFFECTS}
# Premiere Pro puts this next to a project while it is open.
LOCK_EXT = ".prlock"

_STATE_FILE_NAME = "adobe_projects.json"
_STATE_VERSION = 1

DISCOVERY_SECONDS = 600.0  # how often automatic sorting looks for new projects
FORGET_AFTER_SECONDS = 24 * 3600.0
_SETTLE_SECONDS = 60.0  # a project saved this lately may not be whole yet
_WALK_SECONDS = 6.0
_WALK_FOLDERS = 20_000
_WALK_DEPTH = 7
_MAX_PROJECTS = 400
_MAX_FILES_PER_PROJECT = 50_000
_MAX_READ_BYTES = 2 * 1024**3  # unpacked
_MAX_LIST_BYTES = 16 * 1024**2
_MAX_CHECKED = 300
_CHUNK = 1024**2
_OVERLAP = 8 * 1024

# Copies the apps make themselves, and folders that never hold a person's projects.
_SKIP_DIRS = frozenset({"node_modules", "appdata", "$recycle.bin", "__pycache__"})
_SKIP_DIR_WORDS = ("auto-save", "auto save", "autosave", "audio previews", "video previews", "media cache")

# What can't be in a Windows file name ends the path (":" only after the drive letter).
_REST_RE = re.compile(rb"[^<>\"|?*:\x00-\x1f]{1,2000}")
# What a full path starts with, and how many bytes of the mark are the path's own: a drive
# (C:), then a network share, then /Users/... where paths look like that (not on Windows).
# Plain searches for these are ten times faster than one pattern over the whole file.
_MARKS: tuple[tuple[bytes, int], ...] = ((b":\\", 1), (b":/", 1), (b">\\\\", 2), (b'"\\\\', 2)) + (
    () if sys.platform == "win32" else ((b">/", 1), (b'"/', 1))
)
_FIRST_TAG_RE = re.compile(rb"<([A-Za-z_][\w:.-]*)")
# Numbered pictures (shot_0001.png, shot_0002.png...) that the two apps use as one clip.
# A camera's or a phone's own numbering is left out: those are separate photos.
_NUMBERED_RE = re.compile(r"(?!img|dsc|pxl|gopr|screenshot|photo)(.*?)(\d+)(\.(?:png|tiff?|tga|dpx|exr|bmp|jpe?g))", re.IGNORECASE)
_MAX_FRAMES = 10_000
_DOUBLED_RE = re.compile(r"[^\\]\\\\[^\\]")
_PROJECT_PATH_RE = re.compile(
    r"(?:[A-Za-z]:[\\/]|\\\\|(?<=[>\"])/)[^<>\"|?*:\x00-\x1f]{1,1000}?\.(?:prproj|aepx?)(?![A-Za-z0-9])", re.IGNORECASE
)


def is_project_file(path: str | Path) -> bool:
    return Path(path).suffix.lower() in PROJECT_APPS


def app_of(path: str | Path) -> str:
    return PROJECT_APPS.get(Path(path).suffix.lower(), "")


def is_open_in_premiere(path: Path) -> bool:
    """True when Premiere Pro's lock file sits next to this project."""
    try:
        return path.suffix.lower() == ".prproj" and path.with_suffix(LOCK_EXT).is_file()
    except OSError:
        return False


def describe(project: str) -> str:
    """'the Premiere Pro project “Wedding”', for sentences people read."""
    return f"the {app_of(project)} project “{Path(project).stem}”"


def _norm(path: str | Path) -> str:
    text = str(path).strip()
    return os.path.normcase(os.path.normpath(text)) if text else ""


# --------------------------------------------------------------------------- reading a project


def _chunks(path: Path) -> Iterator[bytes]:
    """The file's bytes, unpacked when it is gzipped. Raises when it is cut short or damaged."""
    total = 0
    with path.open("rb") as fh:
        head = fh.read(2)
        fh.seek(0)
        if head != b"\x1f\x8b":
            while data := fh.read(_CHUNK):
                yield data
                total += len(data)
                if total > _MAX_READ_BYTES:
                    return
            return
        unzip = zlib.decompressobj(wbits=31)
        while data := fh.read(_CHUNK):
            while data:
                out = unzip.decompress(data, _CHUNK)
                if out:
                    yield out
                    total += len(out)
                    if total > _MAX_READ_BYTES:
                        return
                data = unzip.unconsumed_tail
                if unzip.eof:
                    return
        if not unzip.eof:
            raise ValueError("the project file is cut short (it may be saving right now)")


def _clean(raw: bytes, *, xml: bool = True) -> str:
    """One found path as plain text: XML and JSON escapes undone."""
    text = raw.decode("utf-8", errors="replace")
    if xml and "&" in text:  # elsewhere "&" is part of the name: "Cut&Paste&copy 2.mp4"
        text = html.unescape(text)
    if _DOUBLED_RE.search(text):  # JSON writes every backslash twice
        try:
            text = str(json.loads(f'"{text}"'))
        except ValueError:
            pass
    return text.strip()


def _paths_in(block: bytes) -> list[tuple[int, int]]:
    """Where each full path in ``block`` starts and ends, in order."""
    out: list[tuple[int, int]] = []
    for mark, own in _MARKS:
        at = block.find(mark)
        while at >= 0:
            start = at + len(mark) - own
            if mark[:1] == b":":
                # One drive letter with nothing wordy before it: "C:" but not the end of "http:".
                start = at - 1
                if start < 0 or not block[start : at].isalpha() or block[max(0, start - 1) : start].isalnum():
                    start = -1
            rest = _REST_RE.match(block, at + len(mark)) if start >= 0 else None
            if rest is not None:
                out.append((start, rest.end()))
            at = block.find(mark, rest.end() if rest is not None else at + 1)
    return sorted(out)


def read_used_paths(path: Path) -> list[str]:
    """Every full path written in a project file, each once. Raises OSError/ValueError/zlib.error."""
    found: dict[str, None] = {}
    xml = path.suffix.lower() != ".aep"
    tail = b""
    for data in _chunks(path):
        block = tail + data
        # A path that reaches the end may go on in the next chunk: it is read again there.
        keep_from = max(0, len(block) - _OVERLAP)
        for start, end in _paths_in(block):
            if end == len(block) and start >= keep_from:
                continue
            found.setdefault(_clean(block[start:end], xml=xml), None)
            if len(found) >= _MAX_FILES_PER_PROJECT:
                return list(found)
        tail = block[keep_from:]
    for start, end in _paths_in(tail):
        found.setdefault(_clean(tail[start:end], xml=xml), None)
    return [p for p in found if p]


def _is_cut_short(path: Path) -> bool:
    """True when a project that isn't gzipped looks as if its saving never finished.

    An After Effects project says in its first bytes how long it is. A power cut can also
    leave the right length with nothing but zeros at the end. One saved as XML ends by
    closing the tag it began with.
    """
    try:
        with path.open("rb") as fh:
            head = fh.read(4096)
            size = fh.seek(0, os.SEEK_END)
            fh.seek(max(0, size - 64))
            end = fh.read()
    except OSError:
        return True
    if len(end) == 64 and not end.strip(b"\0"):
        return True
    if head[:4] == b"RIFX":
        return size < int.from_bytes(head[4:8], "big") + 8
    first = _FIRST_TAG_RE.search(head) if head.lstrip(b"\xef\xbb\xbf \t\r\n").startswith(b"<") else None
    return first is not None and not end.rstrip().endswith((b"</" + first.group(1) + b">", b"/>"))


# --------------------------------------------------------------------------- finding projects


def _home() -> Path | None:
    """The person's own folder. Only on Windows, where the app runs; tests replace this."""
    return Path.home() if sys.platform == "win32" else None


def _roaming() -> Path | None:
    appdata = os.environ.get("APPDATA", "") if sys.platform == "win32" else ""
    return Path(appdata) if appdata else None


def _personal_folders() -> list[Path]:
    home = _home()
    if home is None:
        return []
    bases = [home, *(Path(os.environ[k]) for k in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial") if os.environ.get(k))]
    out: list[Path] = []
    for base in bases:
        for name in ("Documents", "Desktop", "Videos"):
            folder = base / name
            if folder not in out and folder.is_dir():
                out.append(folder)
    return out


def _skip_dir(name: str) -> bool:
    low = name.lower()
    return low in _SKIP_DIRS or low.startswith((".", "$")) or any(w in low for w in _SKIP_DIR_WORDS)


def _walk_for_projects(roots: Iterable[Path], deadline: float) -> Iterator[Path]:
    """Project files under ``roots``, nearest the top first, until time or the folder limit runs out."""
    todo: deque[tuple[str, int]] = deque((str(r), 0) for r in roots)
    seen: set[str] = set()
    while todo:
        if len(seen) >= _WALK_FOLDERS or time.monotonic() > deadline:
            logging.info("Stopped looking for Adobe projects early: %d folders were read", len(seen))
            return
        here, depth = todo.popleft()
        key = _norm(here)
        if key in seen:
            continue
        seen.add(key)
        try:
            with os.scandir(here) as it:
                entries = list(it)
        except OSError:
            continue
        for e in entries:
            try:
                if Path(e.name).suffix.lower() in PROJECT_APPS:
                    if e.is_file(follow_symlinks=False):
                        yield Path(e.path)
                elif depth < _WALK_DEPTH and e.is_dir(follow_symlinks=False) and not _skip_dir(e.name):
                    if not getattr(e, "is_junction", lambda: False)():
                        todo.append((e.path, depth + 1))
            except OSError:
                continue


def _projects_named_in(path: Path) -> list[str]:
    """Project files whose full path is written in a small file (a shortcut or a settings file)."""
    try:
        if path.stat().st_size > _MAX_LIST_BYTES:
            return []
        raw = path.read_bytes()
    except OSError:
        return []
    out: dict[str, None] = {}
    # Shortcuts hold paths as 8-bit text and as UTF-16, which can start on an odd byte.
    for text in (
        raw.decode("utf-8", errors="replace"),
        raw.decode("mbcs" if sys.platform == "win32" else "cp1252", errors="replace"),
        raw.decode("utf-16-le", errors="replace"),
        raw[1:].decode("utf-16-le", errors="replace"),
    ):
        for m in _PROJECT_PATH_RE.finditer(text):
            found = html.unescape(m.group(0))
            if "�" not in found:
                out.setdefault(os.path.normpath(found), None)
    return list(out)


def _recent_projects() -> list[str]:
    """Projects opened lately: from Windows' recent files and from the two apps' own settings."""
    out: dict[str, None] = {}
    lists: list[Path] = []
    roaming, home = _roaming(), _home()
    try:
        if roaming is not None:
            lists += (roaming / "Microsoft" / "Windows" / "Recent").glob("*.lnk")
            lists += (roaming / "Adobe" / "After Effects").glob("*/*.txt")
        if home is not None:
            for docs in [f for f in _personal_folders() if f.name == "Documents"]:
                lists += (docs / "Adobe" / "Premiere Pro").glob("*/Profile-*/Adobe Premiere Pro Prefs")
    except OSError as exc:
        logging.debug("Could not list recent Adobe projects: %s", exc)
    for path in lists:
        for name in _projects_named_in(path):
            out.setdefault(name, None)
    return list(out)


# --------------------------------------------------------------------------- the index


@dataclass
class _Project:
    path: str
    mtime_ns: int = 0
    size: int = -1
    files: list[str] = field(default_factory=list)
    missing_since: float = 0.0


@dataclass(frozen=True)
class FolderUse:
    """One project that uses files in a folder."""

    project: str
    count: int


def uses_sentence(uses: list[FolderUse]) -> str:
    """What happens to projects when files they use move, for a question before the move."""
    if not uses:
        return ""
    n = sum(u.count for u in uses)
    first = describe(uses[0].project)
    if len(uses) == 1:
        who = first[0].upper() + first[1:]
        return (
            f"{who} uses {n} file{'s' if n != 1 else ''} in here. After the move, {app_of(uses[0].project)} "
            f"may say {'they are' if n != 1 else 'it is'} missing until you find {'them' if n != 1 else 'it'} again there."
        )
    names = ", ".join(f"“{Path(u.project).stem}”" for u in uses[:3]) + (f" and {len(uses) - 3} more" if len(uses) > 3 else "")
    return (
        f"{len(uses)} Adobe projects use files in here: {names}. After the move, they may say "
        "those files are missing until you find them again there."
    )


class AdobeProjects:
    """Which files the known Premiere Pro and After Effects projects use."""

    def __init__(self, data_dir: Path | None = None, *, remember: bool = True) -> None:
        self._remember = remember  # False: read what the app saved, never write it
        self._refresh_lock = threading.Lock()  # one refresh at a time; lookups never wait for it
        self._state_file = Path(data_dir) / _STATE_FILE_NAME if data_dir else None
        self._projects: dict[str, _Project] = {}
        self._users: dict[str, str] = {}  # normalised file path -> project path (replaced whole)
        # First picture of a numbered clip in Premiere Pro: (path up to the number, digits, type) -> (number, project)
        self._first_frames: dict[tuple[str, int, str], tuple[int, str]] = {}
        self._aliases: list[tuple[str, str]] = []
        self._last_look: float | None = None
        self._load()

    # -- lookups (memory only) ------------------------------------------------

    def user_of(self, path: str | Path) -> str:
        """The project that uses ``path``, or ""."""
        key = _norm(path)
        user = self._users.get(key, "")
        if user:
            return user
        folder, name = os.path.split(key)
        numbered = _NUMBERED_RE.fullmatch(name)
        if numbered is None:
            return ""
        # After Effects names only the folder of numbered pictures, Premiere Pro only the first one.
        user = self._users.get(folder, "")
        if user and app_of(user) == AFTER_EFFECTS:
            return user
        start, digits, kind = numbered.groups()
        first, user = self._first_frames.get((os.path.join(folder, start), len(digits), kind), (0, ""))
        return user if user and first < int(digits) <= first + _MAX_FRAMES else ""

    def uses_in_folder(self, folder: str | Path) -> list[FolderUse]:
        """Projects that use files somewhere inside ``folder``, most files first.

        Nearly always answered from memory. Only when a project names something in there
        is it checked (a few hundred at most) that the files still are where it says.
        """
        here = _norm(folder).rstrip("\\/")
        counts: dict[str, int] = {}
        checked = 0
        for key, project in self._users.items():
            if key != here and not key.startswith(here + os.sep):
                continue
            checked += 1
            # After Effects names a whole folder when it uses numbered pictures as one clip.
            if checked <= _MAX_CHECKED and not (
                os.path.isfile(key) or (app_of(project) == AFTER_EFFECTS and os.path.isdir(key))
            ):
                continue
            counts[project] = counts.get(project, 0) + 1
        return [FolderUse(p, n) for p, n in sorted(counts.items(), key=lambda t: (-t[1], t[0].lower()))]

    def in_use(self) -> bool:
        """True when this person seems to work with the two apps: a project is known, or their settings are here."""
        if self._projects:
            return True
        roaming = _roaming()
        spots = [roaming / "Adobe" / app for app in (PREMIERE, AFTER_EFFECTS)] if roaming is not None else []
        spots += [f / "Adobe" / PREMIERE for f in _personal_folders() if f.name == "Documents"]
        return any(spot.is_dir() for spot in spots)

    # -- keeping it up to date (reads the disk) ---------------------------------

    def refresh(self, roots: Iterable[Path], *, max_age: float = DISCOVERY_SECONDS) -> None:
        """Read projects that changed, and look for new ones when the last look is older than ``max_age``."""
        try:
            with self._refresh_lock:
                self._refresh([Path(r) for r in roots], max_age)
        except Exception:  # noqa: BLE001 - must never stop sorting
            logging.exception("Could not check which files Adobe projects use")

    def _refresh(self, roots: list[Path], max_age: float) -> None:
        now = time.monotonic()
        changed = False
        if self._last_look is None or now - self._last_look >= max_age:
            named = [Path(p) for p in _recent_projects()]
            for path in [*named, *_walk_for_projects([*roots, *_personal_folders()], now + _WALK_SECONDS)]:
                key = _norm(path)
                if key not in self._projects and self._make_room_for(path):
                    self._projects[key] = _Project(path=str(path))
            self._last_look = time.monotonic()
        there: dict[str, bool] = {}  # drive or share -> connected; a drive that is away answers slowly
        for key, project in list(self._projects.items()):
            changed |= self._update(key, project, there)
        aliases = self._folder_aliases(roots)
        if changed or aliases != self._aliases:
            self._aliases = aliases
            self._rebuild()
        if changed:
            self._save()

    def _make_room_for(self, path: Path) -> bool:
        """True when ``path`` can be added. A full list lets go of the project saved longest ago."""
        if len(self._projects) < _MAX_PROJECTS:
            return True
        settled = [(p.mtime_ns, key) for key, p in self._projects.items() if p.mtime_ns]
        try:
            if not settled or path.stat().st_mtime_ns <= min(settled)[0]:
                return False
        except OSError:
            return False
        del self._projects[min(settled)[1]]
        return True

    def _update(self, key: str, project: _Project, there: dict[str, bool]) -> bool:
        """Bring one project up to date. Returns True when anything changed."""
        from download_sorter.fs_ops import is_cloud_placeholder

        path = Path(project.path)
        anchor = path.anchor
        if anchor not in there:
            there[anchor] = os.path.isdir(anchor) if anchor else True
        if not there[anchor]:
            if project.size < 0:
                del self._projects[key]  # only ever seen in a list: there is nothing to remember
            return False  # the drive is away: what is known about the project still counts
        try:
            st = path.stat()
        except OSError:
            if project.size < 0:
                del self._projects[key]
                return False
            if not project.missing_since:
                project.missing_since = time.time()
                return True
            if time.time() - project.missing_since > FORGET_AFTER_SECONDS:
                del self._projects[key]
                return True
            return False
        came_back = bool(project.missing_since)
        project.missing_since = 0.0
        if (int(st.st_mtime_ns), int(st.st_size)) == (project.mtime_ns, project.size):
            return came_back
        if is_cloud_placeholder(path):
            return came_back  # online only: reading it would download it
        try:
            files = read_used_paths(path)
            after = path.stat()
        except (OSError, ValueError, zlib.error) as exc:
            logging.info("Could not read %s, will try again: %s", path.name, exc)
            return came_back
        age = time.time() - st.st_mtime
        same = (after.st_mtime_ns, after.st_size) == (st.st_mtime_ns, st.st_size)
        saving = not same or -5.0 < age < _SETTLE_SECONDS
        # An empty or cut short project may be one that never finished saving: it gets a day.
        doubtful = age < FORGET_AFTER_SECONDS and ((bool(project.files) and not files) or _is_cut_short(path))
        if saving or doubtful:
            # Take in the new names but let none go yet, and read the project again next time.
            known = list(dict.fromkeys([*project.files, *files]))
            changed = came_back or known != project.files or project.size < 0
            project.files, project.mtime_ns, project.size = known, 0, int(st.st_size)
            return changed
        project.files = files
        project.mtime_ns, project.size = int(st.st_mtime_ns), int(st.st_size)
        return True

    @staticmethod
    def _folder_aliases(roots: list[Path]) -> list[tuple[str, str]]:
        """Two spellings of one watched folder (Downloads opened through a link)."""
        out: list[tuple[str, str]] = []
        for root in roots:
            try:
                raw, real = _norm(root), _norm(root.resolve())
            except OSError:
                continue
            if raw != real:
                out += [(raw + os.sep, real + os.sep), (real + os.sep, raw + os.sep)]
        return out

    def _rebuild(self) -> None:
        users: dict[str, str] = {}
        for project in self._projects.values():
            own = _norm(project.path)
            for name in project.files:
                key = _norm(name)
                # A project names other projects and itself; those are not media.
                if not key or key == own or Path(key).suffix in PROJECT_APPS:
                    continue
                users.setdefault(key, project.path)
                for this, other in self._aliases:
                    if key.startswith(this):
                        users.setdefault(other + key[len(this) :], project.path)
        frames: dict[tuple[str, int, str], tuple[int, str]] = {}
        for key, project_path in users.items():
            if app_of(project_path) != PREMIERE:
                continue
            folder, name = os.path.split(key)
            numbered = _NUMBERED_RE.fullmatch(name)
            if numbered is not None:
                start, digits, kind = numbered.groups()
                series = (os.path.join(folder, start), len(digits), kind)
                frames[series] = min(frames.get(series, (int(digits), project_path)), (int(digits), project_path))
        self._users, self._first_frames = users, frames

    # -- remembered between runs --------------------------------------------------

    def _load(self) -> None:
        if self._state_file is None:
            return
        try:
            data = json.loads(self._state_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(data, dict) or data.get("version") != _STATE_VERSION:
            return
        for raw in data.get("projects") or []:
            try:
                project = _Project(
                    path=str(raw["path"]),
                    mtime_ns=int(raw["mtime_ns"]),
                    size=int(raw["size"]),
                    files=[str(f) for f in raw["files"]],
                    missing_since=float(raw.get("missing_since") or 0.0),
                )
            except (KeyError, TypeError, ValueError):
                continue
            self._projects[_norm(project.path)] = project
        self._rebuild()

    def _save(self) -> None:
        if self._state_file is None or not self._remember:
            return
        rows: list[dict[str, Any]] = [
            {"path": p.path, "mtime_ns": p.mtime_ns, "size": p.size, "files": p.files, "missing_since": p.missing_since}
            for p in self._projects.values()
            if p.size >= 0
        ]
        tmp = self._state_file.with_name(self._state_file.name + ".tmp")
        try:
            tmp.write_text(json.dumps({"version": _STATE_VERSION, "projects": rows}, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self._state_file)
        except OSError as exc:
            logging.debug("Could not save the list of Adobe projects: %s", exc)
