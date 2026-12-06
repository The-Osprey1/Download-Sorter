"""Other places: folders outside Downloads that some files are sent to.

A place is a folder the person picked that already exists, such as
``D:\\3D-Library`` or a OneDrive folder. Download Sorter never makes one. Each
place says which files go there and when:

``now``
    Right away: a new download that matches skips its Downloads folder and goes
    straight there.
``later``
    After it has been in Downloads for ``Config.inbox_days`` days (Downloads as an
    inbox). Files sort into Downloads as usual and are offered in a
    "ready to move on" list once they are old enough. Only while the inbox is on.

A file for a ``now`` place that could not go there (the drive was unplugged,
OneDrive was offline) sorts into Downloads as usual and shows up in the same list,
ready to move on at once.

Nothing here moves a file or uses Qt.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field
import os
from pathlib import Path, PureWindowsPath
import sys
import time
from typing import TYPE_CHECKING, Any

from download_sorter.dest import to_relative_dest
from download_sorter.router import extract_host, name_has_word

if TYPE_CHECKING:
    from download_sorter.config import Config

WHEN_NOW = "now"
WHEN_LATER = "later"
# How files are laid out inside a place.
LAYOUT_KEEP = "keep"  # keep the folder they were in (3D Models › STEP › a.step -> STEP › a.step)
LAYOUT_FLAT = "flat"  # straight into the place
LAYOUT_MONTH = "month"  # a folder per month (2026-12)
LAYOUTS = (LAYOUT_KEEP, LAYOUT_FLAT, LAYOUT_MONTH)
# Which cue wins when two places take the same file: the most specific one.
STRENGTH_SITE = 4
STRENGTH_WORD = 3
STRENGTH_KIND = 2
STRENGTH_FOLDER = 1
# "Not now" in Ready to move on asks again after this many days (or sooner for new files).
SNOOZE_DAYS = 7
DEFAULT_INBOX_DAYS = 30
MIN_INBOX_DAYS = 1
MAX_INBOX_DAYS = 365

# Never offer more than this many files at once, and never read more than this
# many while looking, so a huge Downloads folder can't hang the list.
MAX_ITEMS = 2_000
MAX_FILES_READ = 50_000

_SKIP_DIRS = frozenset({".staging", "duplicates", "_duplicates", "$recycle.bin", "system volume information"})
_IGNORED_FILES = frozenset({"desktop.ini", "thumbs.db", ".ds_store"})
_PARTIAL_EXTS = frozenset({".crdownload", ".part", ".partial", ".tmp", ".download", ".opdownload"})

# Folders a place may never be: system folders, where programs live, and the
# app data folders. Compared by name below the drive (case ignored).
_SYSTEM_NAMES = frozenset({"windows", "program files", "program files (x86)", "programdata", "$recycle.bin", "system volume information", "recovery", "perflogs"})


@dataclass
class OtherPlace:
    """One folder outside Downloads and the files that go there."""

    path: str
    name: str = ""
    # Which files: any of these file types, words in the name, or websites...
    extensions: list[str] = field(default_factory=list)
    keywords: list[str] = field(default_factory=list)
    domains: list[str] = field(default_factory=list)
    # ...or everything that sorts into this folder inside Downloads ("3D Models").
    from_folder: str = ""
    when: str = WHEN_NOW
    enabled: bool = True
    # How files sit inside the place. Empty: picked from what goes there (flat for
    # words and websites, keep the folder they were in otherwise).
    layout: str = ""

    def __post_init__(self) -> None:
        self.path = str(self.path or "").strip()
        self.name = str(self.name or "").strip() or _leaf(self.path) or "Other place"
        self.extensions = _clean_exts(self.extensions)
        self.keywords = _clean_words(self.keywords)
        self.domains = [d for d in (extract_host(str(x)) for x in self.domains or []) if d]
        self.from_folder = to_relative_dest(self.from_folder, fallback="") if str(self.from_folder or "").strip() else ""
        self.when = self.when if self.when in (WHEN_NOW, WHEN_LATER) else WHEN_NOW
        self.enabled = bool(self.enabled)
        if self.layout not in LAYOUTS:
            self.layout = LAYOUT_FLAT if (self.keywords or self.domains) and not (self.extensions or self.from_folder) else LAYOUT_KEEP

    @property
    def has_cues(self) -> bool:
        return bool(self.extensions or self.keywords or self.domains or self.from_folder)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> OtherPlace:
        return cls(
            path=str(data.get("path", "")),
            name=str(data.get("name", "")),
            extensions=list(data.get("extensions") or []),
            keywords=list(data.get("keywords") or []),
            domains=list(data.get("domains") or []),
            from_folder=str(data.get("from_folder", "")),
            when=str(data.get("when", WHEN_NOW)),
            enabled=bool(data.get("enabled", True)),
            layout=str(data.get("layout", "")),
        )


def _leaf(path: str) -> str:
    text = str(path or "").replace("/", "\\").rstrip("\\")
    return text.rsplit("\\", 1)[-1] if text else ""


def _clean_exts(items: Iterable[Any] | None) -> list[str]:
    out: list[str] = []
    for raw in items or []:
        e = str(raw or "").strip().lower()
        if not e:
            continue
        e = e if e.startswith(".") else "." + e
        if e not in out:
            out.append(e)
    return out


def _clean_words(items: Iterable[Any] | None) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in items or []:
        w = " ".join(str(raw or "").split())
        if w and w.lower() not in seen:
            out.append(w)
            seen.add(w.lower())
    return out


# --- where a place may be -------------------------------------------------------


def _resolve(path: Path) -> Path:
    try:
        return path.resolve()
    except OSError:
        return path.absolute()


def _overlaps(a: Path, b: Path) -> bool:
    return a == b or a in b.parents or b in a.parents


def _system_folders() -> list[Path]:
    out: list[Path] = []
    for var in ("SystemRoot", "windir", "ProgramFiles", "ProgramFiles(x86)", "ProgramData", "APPDATA", "LOCALAPPDATA"):
        val = os.environ.get(var)
        if val:
            out.append(_resolve(Path(val)))
    if sys.platform != "win32":
        out += [Path(p) for p in ("/bin", "/boot", "/dev", "/etc", "/lib", "/proc", "/sbin", "/sys", "/usr", "/var")]
    return out


def check_place_folder(path: str | Path, downloads: Path, *, others: Iterable[str] = ()) -> str:
    """Why ``path`` can't be a place, in words for the person; empty when it can.

    A place must be a folder that already exists, outside Downloads (and not
    holding Downloads), not a whole drive, not a system folder, and not already a
    place.
    """
    text = str(path or "").strip()
    if not text:
        return "Pick a folder."
    p = Path(os.path.expandvars(os.path.expanduser(text)))
    if not p.is_absolute():
        return "Pick a folder by its full path."
    if not p.is_dir():
        return "That folder isn't there. Pick a folder that already exists."
    rp = _resolve(p)
    if rp.parent == rp or str(PureWindowsPath(text)).rstrip("\\/").endswith(":"):
        return "Pick a folder, not a whole drive."
    dl = _resolve(Path(downloads))
    if rp == dl or dl in rp.parents:
        return "That folder is inside Downloads. Make it a folder on the Folders list instead."
    if rp in dl.parents:
        return "That folder holds Downloads. Pick a folder beside it instead."
    home = _resolve(Path.home())
    if rp == home:
        return "Pick a folder inside your user folder, not the whole user folder."
    for sys_dir in _system_folders():
        if rp == sys_dir or sys_dir in rp.parents:
            return "That's a folder Windows or your programs use. Pick one of your own folders."
    if rp.name.lower() in _SYSTEM_NAMES and rp.parent.parent == rp.parent:
        return "That's a folder Windows or your programs use. Pick one of your own folders."
    for other in others:
        try:
            if _resolve(Path(other)) == rp:
                return "That folder is already one of your other places."
        except (OSError, ValueError):
            continue
    return ""


def is_reachable(place: OtherPlace) -> bool:
    """True when the place's folder is there right now (drive plugged in, OneDrive on)."""
    try:
        return Path(place.path).is_dir()
    except OSError:
        return False


def where_text(path: str) -> str:
    """A short, friendly name for where a place lives: "D: drive", "OneDrive", "Documents"."""
    text = str(path or "").replace("/", "\\")
    low = text.lower()
    if "\\onedrive" in low:
        return "OneDrive"
    if "\\iclouddrive" in low or "\\icloud drive" in low:
        return "iCloud Drive"
    if "\\google drive" in low or "\\my drive" in low:
        return "Google Drive"
    drive = PureWindowsPath(text).drive
    home = str(Path.home()).replace("/", "\\").lower()
    if low.startswith(home + "\\"):
        rest = text[len(home) + 1 :].split("\\", 1)[0]
        return rest or "Your user folder"
    if drive and drive.lower() != "c:":
        return f"{drive.upper()} drive"
    parent = _leaf(text.rsplit("\\", 1)[0]) if "\\" in text.rstrip("\\") else ""
    return parent or text


def crumb_text(path: str) -> str:
    """The folder path as a breadcrumb starting at a name people know."""
    text = str(path or "").replace("/", "\\").rstrip("\\")
    home = str(Path.home()).replace("/", "\\").rstrip("\\")
    if home and text.lower().startswith(home.lower() + "\\"):
        text = text[len(home) + 1 :]
    return " › ".join(p for p in text.split("\\") if p)


# --- which files go where -------------------------------------------------------


def _ext(name: str) -> str:
    return os.path.splitext(name)[1].lower()


def _in_folder(rel_folder: str, folder: str) -> bool:
    a = rel_folder.replace("/", "\\").strip("\\").lower()
    b = folder.replace("/", "\\").strip("\\").lower()
    return bool(b) and (a == b or a.startswith(b + "\\"))


def match_strength(place: OtherPlace, filename: str, *, source_url: str = "", folder: str = "") -> int:
    """How closely ``place`` takes this file: 0 when it doesn't, higher when the cue is more specific.

    A website beats a word in the name, which beats a kind of file, which beats a
    whole Downloads folder.
    """
    if not place.enabled or not place.has_cues:
        return 0
    if place.domains and source_url:
        host = extract_host(source_url)
        if host and any(host == d or host.endswith("." + d) for d in place.domains):
            return STRENGTH_SITE
    if place.keywords and any(name_has_word(filename, w) for w in place.keywords):
        return STRENGTH_WORD
    if place.extensions and _ext(filename) in place.extensions:
        return STRENGTH_KIND
    if place.from_folder and _in_folder(folder, place.from_folder):
        return STRENGTH_FOLDER
    return 0


def place_takes(place: OtherPlace, filename: str, *, source_url: str = "", folder: str = "") -> bool:
    """True when ``filename`` (sorting into, or sitting in, ``folder`` of Downloads) goes to ``place``."""
    return match_strength(place, filename, source_url=source_url, folder=folder) > 0


def best_place(
    places: Iterable[OtherPlace], filename: str, *, source_url: str = "", folder: str = ""
) -> OtherPlace | None:
    """The place that takes this file most closely; the first listed wins a tie."""
    best: OtherPlace | None = None
    best_strength = 0
    for place in places:
        strength = match_strength(place, filename, source_url=source_url, folder=folder)
        if strength > best_strength:
            best, best_strength = place, strength
    return best


def place_for(cfg: Config, filename: str, *, source_url: str = "", folder: str = "", when: str | None = None) -> OtherPlace | None:
    """The place that takes this file (most specific cue wins), counting only places in use.

    ``when`` narrows the answer: a file whose best place is a ``later`` one has no
    ``now`` place, even when a looser ``now`` place would also take it.
    """
    inbox_on = bool(getattr(cfg, "inbox_enabled", False))
    live = [p for p in getattr(cfg, "other_places", []) or [] if p.when == WHEN_NOW or inbox_on]
    place = best_place(live, filename, source_url=source_url, folder=folder)
    if place is None or (when is not None and place.when != when):
        return None
    return place


def place_subpath(place: OtherPlace, rel_folder: str, filename: str, *, when: float | None = None) -> list[str]:
    """Where a file goes inside ``place``: folder names then the file name.

    ``keep`` keeps the folder it sorted into or sat in, without the top Downloads
    folder (or without the place's own Downloads folder): ``3D Models › STEP``
    becomes ``STEP``. ``month`` uses a folder per month. ``flat`` puts it straight in.
    """
    parts: list[str] = []
    if place.layout == LAYOUT_MONTH:
        parts = [time.strftime("%Y-%m", time.localtime(time.time() if when is None else when))]
    elif place.layout == LAYOUT_KEEP:
        rel = [p for p in str(rel_folder or "").replace("/", "\\").split("\\") if p and p not in (".", "..")]
        base = [p for p in place.from_folder.split("\\") if p] if place.from_folder else []
        if base and [p.lower() for p in rel[: len(base)]] == [b.lower() for b in base]:
            parts = rel[len(base) :]
        else:
            parts = rel[1:]
    return [*parts, filename]


def layout_text(layout: str) -> str:
    return {
        LAYOUT_KEEP: "in the folder they were in",
        LAYOUT_FLAT: "straight into the folder",
        LAYOUT_MONTH: "in a folder for each month",
    }.get(layout, "")


def send_now_place(cfg: Config, filename: str, *, source_url: str = "", folder: str = "") -> OtherPlace | None:
    """Where a new download goes right away, if a reachable ``now`` place takes it."""
    place = place_for(cfg, filename, source_url=source_url, folder=folder, when=WHEN_NOW)
    if place is None or not is_reachable(place):
        return None
    return place


@dataclass(frozen=True)
class ReadyItem:
    """A file in Downloads that is ready to move on to a place."""

    src: str
    rel_folder: str  # where it sits now, relative to Downloads
    place_path: str
    size: int
    age_days: int
    mtime_ns: int


def arrived_at(st: os.stat_result) -> float:
    """When a file reached Downloads, as near as the disk can tell.

    On Windows a file's creation time is when it was downloaded and stays the same
    when it is moved inside the same drive. The later of that and its change time
    is used, since a few browsers stamp a download with the server's own date.
    """
    return max(float(st.st_mtime), created_at(st))


def created_at(st: os.stat_result) -> float:
    """A file's creation time where the disk keeps one (Windows), else 0."""
    born = float(getattr(st, "st_birthtime", 0.0) or 0.0)
    if sys.platform == "win32":
        born = max(born, float(st.st_ctime))
    return born


def last_used_at(st: os.stat_result) -> float:
    """The last time a file arrived, changed or was opened, as far as the disk records it.

    A file you are still opening counts as in use, so it isn't offered a move yet.
    (Windows doesn't always record openings; then arrival and changes decide.)
    """
    return max(arrived_at(st), float(st.st_atime))


def _norm(path: str | Path) -> str:
    return str(path).replace("/", "\\").lower()


def find_ready(
    cfg: Config,
    downloads: Path,
    *,
    now: float | None = None,
    skip_dir: Callable[[Path], bool] | None = None,
    max_items: int = MAX_ITEMS,
    max_files: int = MAX_FILES_READ,
    read_url: Callable[[Path], str] | None = None,
) -> list[ReadyItem]:
    """Files in Downloads that a reachable place takes and that are ready to move.

    ``now`` places take a file at any age (it waited because the place was out of
    reach); ``later`` places only once the inbox is on and the file hasn't been
    used for ``cfg.inbox_days`` days. When two places take a file the more specific
    one wins, and a file whose best place can't be reached waits. Files the person
    chose to keep in Downloads, files in project folders, program folders
    (``skip_dir``), Duplicates and hidden folders are left alone. ``read_url``
    reads where a file was downloaded from (only asked when a place goes by
    website). Reads the disk, changes nothing.
    """
    inbox_on = bool(getattr(cfg, "inbox_enabled", False))
    places = [
        p for p in getattr(cfg, "other_places", []) or [] if p.enabled and p.has_cues and (p.when == WHEN_NOW or inbox_on)
    ]
    if not places:
        return []
    days = int(getattr(cfg, "inbox_days", DEFAULT_INBOX_DAYS) or DEFAULT_INBOX_DAYS)
    reachable = {p.path: is_reachable(p) for p in places}
    if not any(reachable.values()):
        return []
    keep = {_norm(k) for k in getattr(cfg, "inbox_keep", []) or []}
    wants_url = any(p.domains for p in places)
    now = time.time() if now is None else now
    root = Path(downloads)
    out: list[ReadyItem] = []
    read = 0
    for dirpath, dirnames, filenames in os.walk(root):
        here = Path(dirpath)
        try:
            rel = here.relative_to(root).as_posix().replace("/", "\\")
        except ValueError:
            continue
        rel = "" if rel == "." else rel
        kept_dirs: list[str] = []
        for d in dirnames:
            low = d.lower()
            if d.startswith(".") or low in _SKIP_DIRS:
                continue
            if not rel and low == "projects":
                continue  # projects keep their own files
            child = here / d
            if os.path.islink(child):
                continue
            if skip_dir is not None and skip_dir(child):
                continue
            kept_dirs.append(d)
        dirnames[:] = sorted(kept_dirs)
        for name in sorted(filenames):
            read += 1
            if read > max_files or len(out) >= max_items:
                return out
            low = name.lower()
            if low in _IGNORED_FILES or name.startswith(".") or _ext(name) in _PARTIAL_EXTS:
                continue
            path = here / name
            if _norm(path) in keep:
                continue
            url = ""
            if wants_url and read_url is not None:
                try:
                    url = read_url(path) or ""
                except OSError:
                    url = ""
            place = best_place(places, name, source_url=url, folder=rel)
            if place is None or not reachable[place.path]:
                continue
            try:
                st = os.stat(path, follow_symlinks=False)
            except OSError:
                continue
            if not os.path.isfile(path) or os.path.islink(path):
                continue
            idle = max(0.0, now - last_used_at(st)) / 86400.0
            if place.when == WHEN_LATER and idle < days:
                continue
            out.append(
                ReadyItem(
                    src=str(path),
                    rel_folder=rel,
                    place_path=place.path,
                    size=int(st.st_size),
                    age_days=int(max(0.0, now - arrived_at(st)) / 86400.0),
                    mtime_ns=int(st.st_mtime_ns),
                )
            )
    return out


def preview_counts(cfg: Config, place: OtherPlace, downloads: Path, *, now: float | None = None, read_url: Callable[[Path], str] | None = None) -> dict[str, Any]:
    """What adding (or changing) ``place`` would mean for the files already in Downloads.

    ``total``: files it takes. ``ready``: of those, how many would be listed to move
    now (all of them for ``now``; the ones unused for the inbox days for ``later``).
    ``elsewhere``: place name -> files another place takes more closely, so they
    go there instead. Reads only.
    """
    import copy as _copy

    probe = _copy.deepcopy(place)
    probe.enabled = True
    others = [_copy.deepcopy(p) for p in getattr(cfg, "other_places", []) or [] if p.path != place.path]
    base = _copy.deepcopy(cfg)
    base.inbox_enabled = True
    base.inbox_keep = list(getattr(cfg, "inbox_keep", []) or [])

    def run(places: list[OtherPlace]) -> list[ReadyItem]:
        base.other_places = places
        return find_ready(base, downloads, now=now, max_items=20_000, read_url=read_url)

    alone_now = _copy.deepcopy(probe)
    alone_now.when = WHEN_NOW
    total_items = run([alone_now])
    ready_items = total_items if probe.when == WHEN_NOW else run([probe])
    mine = {i.src for i in total_items}
    ready_srcs = {i.src for i in ready_items}
    elsewhere: dict[str, int] = {}
    lost: set[str] = set()
    if others:
        everyone = [*others, alone_now]
        for o in everyone:
            o.when = WHEN_NOW
        names = {o.path: o.name for o in others}
        for it in run(everyone):
            if it.src in mine and it.place_path != alone_now.path:
                key = names.get(it.place_path, "another place")
                elsewhere[key] = elsewhere.get(key, 0) + 1
                lost.add(it.src)
    return {"total": len(mine - lost), "ready": len(ready_srcs - lost), "elsewhere": elsewhere}


def group_ready(cfg: Config, items: list[ReadyItem]) -> list[tuple[OtherPlace, list[ReadyItem]]]:
    """Ready files grouped by place, in the places' own order."""
    by_path: dict[str, list[ReadyItem]] = {}
    for it in items:
        by_path.setdefault(it.place_path, []).append(it)
    out: list[tuple[OtherPlace, list[ReadyItem]]] = []
    for place in getattr(cfg, "other_places", []) or []:
        got = by_path.pop(place.path, None)
        if got:
            out.append((place, got))
    return out


def size_text(n: int) -> str:
    size = float(max(0, n))
    for unit in ("bytes", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            if unit == "bytes":
                return f"{int(size)} bytes"
            return f"{size:.1f} {unit}".replace(".0 ", " ")
        size /= 1024
    return f"{int(n)} bytes"


def when_text(place: OtherPlace, days: int = DEFAULT_INBOX_DAYS) -> str:
    if place.when == WHEN_NOW:
        return "right away"
    return f"once unused for {days} day{'s' if days != 1 else ''} in Downloads"


def place_sentence(place: OtherPlace, days: int = DEFAULT_INBOX_DAYS) -> str:
    """The place in one plain sentence: what goes there, and when."""
    return f"{what_text(place)} go here {when_text(place, days)}."


def onedrive_note(path: str, running: bool | None) -> str:
    """A heads-up when a place is in OneDrive and OneDrive isn't running (the folder is still there)."""
    if "\\onedrive" not in _norm(path) or running is None or running:
        return ""
    return "OneDrive isn't running, so files moved here stay on this PC and back up once OneDrive is on again."


def onedrive_running() -> bool | None:
    """True or False on Windows; None where it can't be told."""
    if sys.platform != "win32":
        return None
    stamp, value = _ONEDRIVE_SEEN[0], _ONEDRIVE_SEEN[1]
    if time.monotonic() - stamp < 30.0:
        return value
    try:
        from download_sorter.fs_ops import _iter_process_names

        value = any(n.lower() == "onedrive.exe" for n in _iter_process_names())
    except Exception:  # noqa: BLE001 - only a hint
        value = None
    _ONEDRIVE_SEEN[:] = [time.monotonic(), value]
    return value


_ONEDRIVE_SEEN: list[Any] = [-1e9, None]


def what_text(place: OtherPlace) -> str:
    bits: list[str] = []
    if place.from_folder:
        bits.append(f"Files from {place.from_folder.replace(chr(92), ' › ')}")
    if place.extensions:
        shown = ", ".join(e.lstrip(".").upper() for e in place.extensions[:5])
        more = f" and {len(place.extensions) - 5} more" if len(place.extensions) > 5 else ""
        bits.append(f"{shown}{more} files")
    if place.keywords:
        words = ", ".join(f"“{w}”" for w in place.keywords[:4])
        bits.append(f"Files named with {words}")
    if place.domains:
        bits.append("Files from " + ", ".join(place.domains[:3]))
    if not bits:
        return "Nothing yet"
    text = bits[0] if len(bits) == 1 else ", ".join(bits[:-1]) + " and " + bits[-1].lower()
    return text[0].upper() + text[1:]


__all__ = [
    "DEFAULT_INBOX_DAYS",
    "LAYOUT_FLAT",
    "LAYOUT_KEEP",
    "LAYOUT_MONTH",
    "best_place",
    "preview_counts",
    "layout_text",
    "match_strength",
    "onedrive_note",
    "onedrive_running",
    "place_subpath",
    "when_text",
    "OtherPlace",
    "ReadyItem",
    "WHEN_LATER",
    "WHEN_NOW",
    "check_place_folder",
    "crumb_text",
    "find_ready",
    "group_ready",
    "is_reachable",
    "place_for",
    "place_sentence",
    "place_takes",
    "send_now_place",
    "size_text",
    "what_text",
    "where_text",
]
