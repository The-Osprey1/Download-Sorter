"""Folder checkup: look at what is really in Downloads and list changes that make it easier to find things.

Nothing here moves a file, changes a setting or uses Qt. ``run_checkup`` reads the
disk once and returns findings in three levels:

``SURE``
    Backed by a fact the app can check, so the screen may tick it for the person:
    two folders whose names mean the same thing *and* that hold the same kind of
    file; files whose names hold a project's word, sitting outside that project;
    a project with no new file for a long time; loose files the rules already place.
``UNSURE``
    A guess. The app never offers to do these itself. The screen lists them under
    "Not sure" with Ask Claude, and ``claude_request`` turns them into words Claude
    can act on through the Claude connection (every change still comes back as an
    approval card).
``INFO``
    Worth knowing, nothing to do: empty folders, folders named "New folder".

The rules every check keeps:

* Only folders that are really on disk are looked at, never folders that exist
  only in the settings.
* No check offers to make a new folder. Combining, gathering and Done move things
  into folders that already exist (Done is the place Mark done already uses).
* Every SURE finding removes a place to look: two folders become one, scattered
  files come together, a finished project is put away, a loose file is filed.
* The same Downloads folder always gives the same findings: no scores that learn,
  no counting of past moves.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
import os
from pathlib import Path
import re
import time

from download_sorter.config import (
    DEFAULT_CATEGORY_MAP,
    DONE_FOLDER,
    PROJECTS_FOLDER,
    Config,
)
from download_sorter.router import FileCandidate, RouteDecision, candidate_from_path, evaluate

SURE = "sure"
UNSURE = "unsure"
INFO = "info"

# Kinds of finding (what applying it would do).
COMBINE = "combine"  # move every file of one folder into another, same kind
GATHER = "gather"  # move a project's scattered files into the project
DONE = "done"  # put a quiet project away in Projects\Done
LOOSE = "loose"  # sort loose files the rules already place (same as Tidy)
ASK_SAME_NAME = "ask_same_name"  # names mean the same, contents differ
ASK_PROJECT_FOLDER = "ask_project_folder"  # a folder in a type folder that looks like one project
ASK_NEW_PROJECT = "ask_new_project"  # files in several places share a strong word
EMPTY = "empty"
ODD_NAME = "odd_name"

# A project with no new file for this many days counts as finished.
QUIET_DAYS = 90
# Two folders hold "the same kind of file" when at least this share of each is that kind.
SAME_KIND_SHARE = 0.8
# Files changed this recently may still be saving: left out of loose-file counts.
SETTLE_SECONDS = 120
# Never read more than this many files, so a huge Downloads folder can't hang the check.
MAX_FILES = 50_000
MAX_DEPTH = 6
# Look-alike folders, possible projects and empty folders are only looked for this
# near the top of Downloads. Deeper folders are the person's own filing (year
# folders, project parts, code), which the checkup must not reshuffle.
TOP_DEPTH = 2
# Folder names that describe a place rather than a kind of file, and folders kept
# on purpose for old things: never combined, never called a project.
_PLACE_WORDS = frozenset(
    {
        "project", "projects", "archive", "_archive", "old", "backup", "backups",
        "misc", "other", "stuff", "files", "file", "new", "temp", "tmp", "done", "finished",
        "keep", "saved", "unsorted", "inbox", "sort", "to sort",
    }
)
_YEAR = re.compile(r"^(19|20)\d{2}$")
# A folder with more folders than this inside is a collection, not one project.
PROJECT_MAX_CHILDREN = 3

# At most this many new-project guesses go to Claude.
MAX_PROJECT_GUESSES = 5

_SKIP_DIRS = frozenset({".staging", "duplicates", "_duplicates", "$recycle.bin", "system volume information"})
_IGNORED_FILES = frozenset({"desktop.ini", "thumbs.db", ".ds_store"})
_PARTIAL_EXTS = frozenset({".crdownload", ".part", ".partial", ".tmp", ".download", ".opdownload"})

# Folder names that mean the same thing. Each word maps to one key.
# Kept short on purpose: "Photos" and "Screenshots" are left alone because people
# often keep them apart from other pictures on purpose.
_SAME_WORDS: dict[str, str] = {
    "picture": "image",
    "pic": "image",
    "image": "image",
    "img": "image",
    "doc": "document",
    "document": "document",
    "video": "video",
    "movie": "video",
    "music": "audio",
    "audio": "audio",
    "song": "audio",
    "installer": "installer",
    "setup": "installer",
    "program": "installer",
    "archive": "archive",
    "zip": "archive",
    "compressed": "archive",
    "pdf": "pdf",
    "3dmodel": "3dmodel",
    "3dprint": "3dprint",
    "3dprinting": "3dprint",
    "gcode": "gcode",
    "font": "font",
}

_COPY_TAIL = re.compile(r"(\s*-\s*copy|\s*\(\d{1,3}\)|\s+copy|\s+\d{1,3})+$", re.IGNORECASE)
_ODD_NAMES = re.compile(r"^(new folder|untitled folder|untitled|folder|new)(\s*\(\d+\)|\s+\d+)?$", re.IGNORECASE)


@dataclass(frozen=True)
class Finding:
    """One thing the checkup found. ``level`` says whether the app may offer to do it."""

    kind: str
    level: str
    title: str
    why: str
    # Folders it is about, relative to Downloads (for COMBINE: ``(from, into)``).
    folders: tuple[str, ...] = ()
    # Files it would move (or is about), relative to Downloads.
    files: tuple[str, ...] = ()
    # For GATHER: the project's name. For DONE: the project's name.
    project: str = ""
    # For GATHER and LOOSE: where each file in ``files`` goes, same order.
    dests: tuple[str, ...] = ()
    # For EMPTY: nothing at all is inside (no hidden or system files either) and no
    # rule or file type sends files there, so the sheet may offer to remove it.
    removable: bool = False

    @property
    def count(self) -> int:
        return len(self.files)

    @property
    def can_apply(self) -> bool:
        return self.level == SURE or (self.kind == EMPTY and self.removable)

    def count_text(self) -> str:
        if self.kind == DONE:
            return "1 folder"
        n = self.count
        if n == 0:
            return "empty" if self.kind == EMPTY else ""
        return f"{n} file" if n == 1 else f"{n} files"


@dataclass
class _Folder:
    rel: str
    depth: int
    files: list[str] = field(default_factory=list)  # names directly inside
    children: list[str] = field(default_factory=list)  # rel paths of folders directly inside
    kinds: Counter = field(default_factory=Counter)  # kind of file -> count, whole subtree
    exts: Counter = field(default_factory=Counter)  # extension -> count, whole subtree
    total: int = 0  # files in the whole subtree
    newest: float = 0.0  # newest file change time in the subtree
    bundle: bool = False  # a program or code folder: look, don't touch
    holds_bundle: bool = False  # a program folder is somewhere inside (its files were not counted)
    # Something is inside that the counts leave out (hidden or system files such as
    # desktop.ini, hidden folders, links, or folders too deep to look in), anywhere below.
    keeps_something: bool = False


@dataclass
class CheckupResult:
    root: str
    findings: list[Finding] = field(default_factory=list)
    files_seen: int = 0
    folders_seen: int = 0
    seconds: float = 0.0
    capped: bool = False
    # Folders kept in two places (twin_folders.TwinFolder), filled in by the screen.
    twins: list = field(default_factory=list)

    def by_level(self, level: str) -> list[Finding]:
        return [f for f in self.findings if f.level == level]

    @property
    def sure(self) -> list[Finding]:
        return self.by_level(SURE)

    @property
    def unsure(self) -> list[Finding]:
        return self.by_level(UNSURE)

    @property
    def info(self) -> list[Finding]:
        return self.by_level(INFO)


# --- small helpers -------------------------------------------------------------


def _norm(path: str) -> str:
    return "\\".join(p.strip() for p in str(path or "").replace("/", "\\").split("\\") if p.strip())


def _under(path: str, prefix: str) -> bool:
    p, q = _norm(path).lower(), _norm(prefix).lower()
    return bool(q) and (p == q or p.startswith(q + "\\"))


def _leaf(rel: str) -> str:
    return _norm(rel).split("\\")[-1] if rel else "Downloads"


def _crumb(rel: str) -> str:
    return " › ".join(_norm(rel).split("\\")) if rel else "Downloads"


def _kind_of(ext: str) -> str:
    return DEFAULT_CATEGORY_MAP.get(ext.lower(), "")


def name_key(name: str) -> str:
    """A folder name reduced to what it means: case, plurals, copies and a few synonyms ignored.

    ``"Pictures"`` and ``"images"`` give the same key; ``"PDFs"`` and ``"PDF"`` too;
    ``"New folder (2)"`` and ``"New folder"`` too. Two names with the same key are
    look-alikes.
    """
    base = _COPY_TAIL.sub("", str(name or "").strip())
    base = base.lower().replace("&", " and ")
    words = re.findall(r"[a-z0-9]+", base)
    if not words:
        return ""
    joined = "".join(words)
    if joined in _SAME_WORDS:
        return _SAME_WORDS[joined]
    out: list[str] = []
    for w in words:
        if w in ("and", "the", "my", "of") or (len(words) > 1 and w in ("file", "files", "folder", "folders")):
            continue
        out.append(_singular(w))
    key = "".join(out)
    return _SAME_WORDS.get(key, key)


def _singular(word: str) -> str:
    """``word`` without a plural ending, mapped to its key when it is a known word."""
    tries = [word]
    if len(word) > 2 and word.endswith("s") and not word.endswith("ss"):
        tries.append(word[:-1])
    if len(word) > 3 and word.endswith("es"):
        tries.append(word[:-2])
    if len(word) > 3 and word.endswith("ies"):
        tries.append(word[:-3] + "y")
    for t in tries:
        if t in _SAME_WORDS:
            return _SAME_WORDS[t]
    return tries[-1] if word.endswith("ies") else tries[min(1, len(tries) - 1)]


def _hidden_dir(name: str) -> bool:
    low = name.lower()
    return low.startswith((".", "$", "~")) or low in _SKIP_DIRS


def _hidden_file(name: str) -> bool:
    low = name.lower()
    return low.startswith((".", "~$")) or low in _IGNORED_FILES or Path(low).suffix in _PARTIAL_EXTS


def _is_bundle(path: Path) -> bool:
    from download_sorter.service import SorterService

    return SorterService._is_project_or_bundle_dir(path)


# --- reading the disk ----------------------------------------------------------


def _scan(root: Path, max_files: int) -> tuple[dict[str, _Folder], int, bool]:
    """Every real folder under ``root`` (the top is ``""``), with what is in it."""
    folders: dict[str, _Folder] = {"": _Folder(rel="", depth=0)}
    files_seen = 0
    capped = False
    stack: list[tuple[Path, str, int]] = [(root, "", 0)]
    order: list[str] = [""]
    while stack:
        path, rel, depth = stack.pop()
        info = folders[rel]
        try:
            with os.scandir(path) as it:
                entries = sorted(it, key=lambda e: e.name.lower())
        except OSError:
            continue
        subdirs: list[tuple[Path, str]] = []
        for entry in entries:
            try:
                if entry.is_symlink():
                    info.keeps_something = True
                    continue
                if entry.is_dir(follow_symlinks=False):
                    if _hidden_dir(entry.name):
                        info.keeps_something = True
                        continue
                    subdirs.append((Path(entry.path), _norm(f"{rel}\\{entry.name}" if rel else entry.name)))
                elif entry.is_file(follow_symlinks=False):
                    if _hidden_file(entry.name):
                        info.keeps_something = True
                        continue
                    if files_seen >= max_files:
                        capped = True
                        info.keeps_something = True
                        continue
                    files_seen += 1
                    info.files.append(entry.name)
                    st = entry.stat(follow_symlinks=False)
                    info.newest = max(info.newest, st.st_mtime)
                    ext = Path(entry.name).suffix.lower()
                    info.exts[ext] += 1
                    info.kinds[_kind_of(ext) or "?"] += 1
                    info.total += 1
                else:
                    info.keeps_something = True
            except OSError:
                info.keeps_something = True
                continue
        for sub_path, sub_rel in subdirs:
            child = _Folder(rel=sub_rel, depth=depth + 1)
            child.bundle = _is_bundle(sub_path)
            folders[sub_rel] = child
            info.children.append(sub_rel)
            order.append(sub_rel)
            # Program and code folders are listed but never looked inside or changed.
            if child.bundle:
                info.holds_bundle = True
            if not child.bundle and depth + 1 < MAX_DEPTH:
                stack.append((sub_path, sub_rel, depth + 1))
            elif not child.bundle:
                child.keeps_something = True  # not looked inside
    # Roll totals up from the deepest folders.
    for rel in sorted(order, key=lambda r: r.count("\\") if r else -1, reverse=True):
        if not rel:
            continue
        parent = rel.rsplit("\\", 1)[0] if "\\" in rel else ""
        f, p = folders[rel], folders[parent]
        p.total += f.total
        p.kinds.update(f.kinds)
        p.exts.update(f.exts)
        p.newest = max(p.newest, f.newest)
        p.holds_bundle = p.holds_bundle or f.holds_bundle or f.bundle
        p.keeps_something = p.keeps_something or f.keeps_something
    return folders, files_seen, capped


def _inside_bundle(folders: dict[str, _Folder], rel: str) -> bool:
    parts = _norm(rel).split("\\")
    for i in range(1, len(parts)):
        f = folders.get("\\".join(parts[:i]))
        if f is not None and f.bundle:
            return True
    return False


def _files_under(folders: dict[str, _Folder], rel: str) -> list[str]:
    out: list[str] = []
    for key, f in folders.items():
        if key and _under(key, rel):
            out.extend(f"{key}\\{name}" for name in f.files)
    return sorted(out, key=str.lower)


def _main_kind(f: _Folder) -> tuple[str, float]:
    """The kind of file most of this folder holds, and its share (0..1)."""
    if f.total == 0:
        return "", 0.0
    kind, n = f.kinds.most_common(1)[0]
    return ("" if kind == "?" else kind), n / f.total


def _main_ext(f: _Folder) -> tuple[str, float]:
    if f.total == 0:
        return "", 0.0
    ext, n = f.exts.most_common(1)[0]
    return ext, n / f.total


# --- the checks ----------------------------------------------------------------


def _is_place_name(name: str) -> bool:
    low = str(name or "").strip().lower()
    return low in _PLACE_WORDS or low.lstrip("_") in _PLACE_WORDS or bool(_YEAR.match(low))


def _in_kept_place(rel: str) -> bool:
    """True when any folder on the way (or the folder itself) is an archive, a year or the like."""
    return any(_is_place_name(part) for part in _norm(rel).split("\\"))


def _reserved(rel: str, cfg: Config) -> bool:
    """Folders the checkup leaves alone: Projects, Other, Duplicates and everything in Projects."""
    low = _norm(rel).lower()
    if not low:
        return True
    if _under(low, PROJECTS_FOLDER):
        return True
    return low == _norm(cfg.default_folder).lower()


def _same_kind(a: _Folder, b: _Folder) -> str:
    """The kind both folders hold, when each is mostly that kind (else "")."""
    ka, sa = _main_kind(a)
    kb, sb = _main_kind(b)
    if ka and ka == kb and sa >= SAME_KIND_SHARE and sb >= SAME_KIND_SHARE:
        # Same main kind; for single-extension folders (PDFs vs Documents\PDF) also match the type.
        # Type folders (PDF, PNG, STL) must also hold that same file type.
        if _is_type_name(_leaf(a.rel)) or _is_type_name(_leaf(b.rel)):
            ea, xa = _main_ext(a)
            eb, xb = _main_ext(b)
            if ea != eb or xa < SAME_KIND_SHARE or xb < SAME_KIND_SHARE:
                return ""
        return ka
    return ""


def _is_type_name(name: str) -> bool:
    """True for a folder named after a file type, like "PDF", "PDFs" or "PNG"."""
    key = name_key(name)
    return bool(key) and f".{key}" in DEFAULT_CATEGORY_MAP


_KIND_WORDS = {
    "Documents": "documents",
    "Images": "pictures",
    "Videos": "videos",
    "Audio": "audio files",
    "3D Models": "3D model files",
    "Archives": "archives",
    "Installers": "installers",
    "Code": "code files",
    "Fonts": "fonts",
}


def _kind_words(kind: str, a: _Folder, b: _Folder) -> str:
    ea, xa = _main_ext(a)
    eb, xb = _main_ext(b)
    if ea and ea == eb and xa >= 0.99 and xb >= 0.99:
        return f"only {ea.lstrip('.').upper()} files"
    return _KIND_WORDS.get(kind, kind.lower())


def _rules_home(cfg: Config, ext: str) -> str:
    """The folder the rules send a file of this type to (relative), or ""."""
    if not ext:
        return ""
    dec = evaluate(FileCandidate(filename=f"checkup-sample{ext}"), cfg, include_trace=False)
    if dec.action != "move" or dec.relative_dest is None:
        return ""
    return _norm(str(dec.relative_dest.parent))


def _check_look_alikes(folders: dict[str, _Folder], cfg: Config) -> list[Finding]:
    """Folders whose names mean the same thing. SURE when they also hold the same kind of file."""
    groups: dict[str, list[_Folder]] = {}
    for rel, f in folders.items():
        if _reserved(rel, cfg) or f.bundle or f.depth > TOP_DEPTH or _in_kept_place(rel):
            continue
        if _inside_bundle(folders, rel):
            continue
        key = name_key(_leaf(rel))
        if key and not _ODD_NAMES.match(_leaf(rel)):
            groups.setdefault(key, []).append(f)
    typed = _type_folders(cfg)
    out: list[Finding] = []
    for members in groups.values():
        if len(members) < 2:
            continue
        members.sort(key=lambda f: (f.depth, f.rel.lower()))
        seen: set[str] = set()
        for i, a in enumerate(members):
            for b in members[i + 1 :]:
                if a.rel in seen or b.rel in seen:
                    continue
                if _under(a.rel, b.rel) or _under(b.rel, a.rel):
                    continue  # one inside the other (Images\Images): leave for Claude
                if a.total == 0 or b.total == 0:
                    continue  # an empty one is reported as empty
                kind = _same_kind(a, b)
                if not kind:
                    out.append(
                        Finding(
                            ASK_SAME_NAME,
                            UNSURE,
                            f"{_leaf(a.rel)} and {_leaf(b.rel)} sound alike",
                            "Their names mean the same, but they hold different kinds of files.",
                            folders=(a.rel, b.rel),
                        )
                    )
                    continue
                into, src = _pick_target(a, b, cfg)
                seen.update({a.rel, b.rel})
                kind_word = _kind_words(kind, a, b)
                if src.rel.lower() in typed and into.rel.lower() not in typed:
                    # The app sorts into the one that would go away: a person should choose.
                    out.append(
                        Finding(
                            ASK_SAME_NAME,
                            UNSURE,
                            f"{_leaf(a.rel)} and {_leaf(b.rel)} sound alike",
                            f"Both hold {kind_word}, but only {_leaf(src.rel)} is a folder Download Sorter sorts into.",
                            folders=(a.rel, b.rel),
                        )
                    )
                    continue
                out.append(
                    Finding(
                        COMBINE,
                        SURE,
                        f"Combine {_leaf(src.rel)} into {_crumb(into.rel)}",
                        f"Both hold {kind_word}. Two homes for one kind of file is harder to search.",
                        folders=(src.rel, into.rel),
                        files=tuple(_files_under(folders, src.rel)),
                    )
                )
    return out


def _pick_target(a: _Folder, b: _Folder, cfg: Config) -> tuple[_Folder, _Folder]:
    """Which folder to keep: the one the rules send this kind to, else the fuller one."""
    ext, _ = _main_ext(a)
    home = _rules_home(cfg, ext)
    if home:
        for keep, other in ((a, b), (b, a)):
            if _under(home, keep.rel) and not _under(home, other.rel):
                return keep, other
    if a.total != b.total:
        return (a, b) if a.total > b.total else (b, a)
    return (a, b) if (a.depth, a.rel.lower()) >= (b.depth, b.rel.lower()) else (b, a)


def _check_projects(root: Path, folders: dict[str, _Folder], cfg: Config, now: float, quiet_days: int) -> list[Finding]:
    """Scattered project files (SURE: the person chose the word) and quiet projects (SURE: a date)."""
    from download_sorter.project_finder import find_word_files

    out: list[Finding] = []
    for project in getattr(cfg, "projects", []) or []:
        if project.done or not project.enabled:
            continue
        pfolder = _norm(project.folder)
        found, _in_projects, _capped = find_word_files(root, cfg, project.keywords)
        files: list[str] = []
        dests: list[str] = []
        for path, _at in found:
            rel = _norm(str(path.relative_to(root)))
            if _under(rel, pfolder):
                continue
            dec = evaluate(candidate_from_path(path, lazy_zone=True), cfg, include_trace=False)
            if dec.action != "move" or dec.relative_dest is None:
                continue
            dest = _norm(str(dec.relative_dest.parent))
            if not _under(dest, pfolder):
                continue  # another project wins for this file
            files.append(rel)
            dests.append(dest)
        if files:
            places = sorted({_leaf(f.rsplit("\\", 1)[0]) if "\\" in f else "Downloads" for f in files}, key=str.lower)
            where = ", ".join(places[:3]) + (" and more" if len(places) > 3 else "")
            out.append(
                Finding(
                    GATHER,
                    SURE,
                    f"Gather {project.name} files into its project",
                    f"Their names hold “{project.keywords[0] if project.keywords else project.name}”, "
                    f"but they sit in {where}.",
                    folders=(pfolder,),
                    files=tuple(files),
                    project=project.name,
                    dests=tuple(dests),
                )
            )
        info = folders.get(next((k for k in folders if k.lower() == pfolder.lower()), ""), None)
        if info is not None and info.rel and info.total > 0 and info.newest:
            days = int((now - info.newest) // 86400)
            if days >= quiet_days:
                out.append(
                    Finding(
                        DONE,
                        SURE,
                        f"Put {project.name} in Done",
                        f"No new files in {days} days. It stays one click away in Projects › Done.",
                        folders=(pfolder,),
                        project=project.name,
                    )
                )
    return out


def _check_loose(
    root: Path,
    folders: dict[str, _Folder],
    cfg: Config,
    now: float,
    loose: list[tuple[Path, RouteDecision]] | None,
) -> list[Finding]:
    """Loose files at the top of Downloads that the rules already place (the same as Tidy)."""
    if loose is None:
        loose = []
        for name in folders[""].files:
            path = root / name
            loose.append((path, evaluate(candidate_from_path(path, lazy_zone=True), cfg, include_trace=False)))
    files: list[str] = []
    dests: list[str] = []
    for path, dec in loose:
        if dec.action != "move" or dec.relative_dest is None or dec.match_type in ("fallback", "hold"):
            continue
        try:
            if now - path.stat().st_mtime < SETTLE_SECONDS:
                continue
        except OSError:
            continue
        dest = _norm(str(dec.relative_dest.parent))
        if not dest:
            continue
        files.append(path.name)
        dests.append(dest)
    if not files:
        return []
    return [
        Finding(
            LOOSE,
            SURE,
            "Sort loose files into the folders your rules name",
            "The same as Tidy: each goes where your rules already send it.",
            files=tuple(files),
            dests=tuple(dests),
        )
    ]


def _type_folders(cfg: Config) -> set[str]:
    """Lower-case paths of the folders the settings sort by kind of file (outside Projects)."""
    from download_sorter.folder_designer import path_of, working_architecture

    arch = working_architecture(cfg)
    out = set()
    for node in arch.nodes:
        rel = _norm(path_of(arch, node))
        if rel and not _under(rel, PROJECTS_FOLDER):
            out.add(rel.lower())
    return out


def _check_project_like(folders: dict[str, _Folder], cfg: Config) -> list[Finding]:
    """Folders inside type folders that look like one project. A guess, so UNSURE."""
    typed = _type_folders(cfg)
    out: list[Finding] = []
    for rel, f in folders.items():
        if not rel or "\\" not in rel or _reserved(rel, cfg):
            continue
        if rel.lower() in typed or f.depth != TOP_DEPTH or f.bundle:
            continue  # a folder the settings sort into, too deep, or a program folder
        if _is_place_name(_leaf(rel)) or len(f.children) > PROJECT_MAX_CHILDREN:
            continue  # "Projects", "_Archive", or a big collection of its own
        parent = rel.rsplit("\\", 1)[0]
        if parent.lower() not in typed:
            continue
        kinds = [k for k in f.kinds if k != "?"]
        if f.total >= 3 and len(kinds) >= 2:
            out.append(
                Finding(
                    ASK_PROJECT_FOLDER,
                    UNSURE,
                    f"{_leaf(rel)} might be a project",
                    f"It sits in {_crumb(parent)} but holds {len(kinds)} kinds of files.",
                    folders=(rel,),
                )
            )
    return out


def _check_word_clusters(root: Path, folders: dict[str, _Folder], cfg: Config) -> list[Finding]:
    """Strong shared words across loose files: possible new projects. A guess, so UNSURE."""
    from download_sorter.project_detect import detect_projects_in_folder

    if len(folders[""].files) < 3:
        return []
    taken = {name.lower() for name in (f.rsplit("\\", 1)[-1] for f in folders[""].children)}
    try:
        found = detect_projects_in_folder(root, min_files=3, exclude_subdirs=taken, max_results=MAX_PROJECT_GUESSES)
    except Exception:  # noqa: BLE001 - a guess must never break the checkup
        return []
    existing = {p.name.lower() for p in getattr(cfg, "projects", []) or []}
    out: list[Finding] = []
    for det in found:
        if det.name.lower() in existing:
            continue
        files = tuple(_norm(str(Path(p).relative_to(root))) for p in det.matched_paths if _inside(root, Path(p)))
        out.append(
            Finding(
                ASK_NEW_PROJECT,
                UNSURE,
                f"Maybe a {det.name} project",
                f"{det.file_count} files share “{det.keywords[0] if det.keywords else det.name}” in their names.",
                files=files,
            )
        )
    return out


def _inside(root: Path, path: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except (OSError, ValueError):
        return False


def _set_up_for(rel: str, folders: dict[str, _Folder], cfg: Config) -> str:
    """What the settings send to ``rel`` or a folder inside it, in a few words ("" when nothing).

    A folder that a file type, a rule or a project sends files to comes back on the
    next download, so the checkup never offers to remove it.
    """
    from download_sorter import folder_designer as fd

    inside = {k.lower() for k in folders if k and _under(k, rel)}
    try:
        arch = fd.working_architecture(cfg)
    except Exception:  # noqa: BLE001 - unreadable settings: play safe
        return "files"
    exts: set[str] = set()
    found = False
    for node in arch.nodes:
        if _norm(arch.node_relative_path(node.id)).lower() not in inside:
            continue
        if node.extensions or node.keywords or node.domains:
            found = True
            exts.update(e.lower() for e in node.extensions if e)
    sent_to = [r.destination for r in cfg.rules if r.enabled] + [p.folder for p in cfg.projects]
    if any(_norm(d).lower() in inside for d in sent_to if d):
        found = True
    for ext, base in (cfg.category_map or {}).items():
        dests = [_norm(str(base or ""))]
        sub = str((cfg.type_subfolders or {}).get(ext, "") or "") if cfg.use_type_subfolders else ""
        if sub:
            dests.append(_norm(f"{base}\\{sub}"))
        if any(d and d.lower() in inside for d in dests):
            found = True
            exts.add(str(ext).lower())
    if not found:
        return ""
    shown = sorted(exts)[:3]
    if not shown:
        return "some files"
    return (", ".join(shown[:-1]) + " and " + shown[-1] if len(shown) > 1 else shown[0]) + " files"


def _check_info(folders: dict[str, _Folder], cfg: Config) -> list[Finding]:
    out: list[Finding] = []
    for rel, f in sorted(folders.items(), key=lambda kv: kv[0].lower()):
        if not rel or _reserved(rel, cfg) or f.bundle or f.depth > TOP_DEPTH or _inside_bundle(folders, rel):
            continue
        leaf = _leaf(rel)
        parent = folders.get(rel.rsplit("\\", 1)[0] if "\\" in rel else "")
        if f.total == 0 and not f.holds_bundle and parent is not None and (parent.total > 0 or not parent.rel):
            # The highest folder with no files anywhere inside (its empty subfolders count with it).
            inside = "No files inside" + (", only empty folders." if f.children else ".")
            set_up = _set_up_for(rel, folders, cfg)
            if set_up:
                why = f"{inside} It is still set up for {set_up}, so it comes back when one downloads."
                out.append(Finding(EMPTY, INFO, f"{_crumb(rel)} is empty", why, folders=(rel,)))
            elif f.keeps_something:
                why = f"{inside} It holds hidden or system files (like desktop.ini), so it is left alone."
                out.append(Finding(EMPTY, INFO, f"{_crumb(rel)} is empty", why, folders=(rel,)))
            else:
                why = f"{inside} Tick it to remove it. Undo puts it back."
                out.append(Finding(EMPTY, INFO, f"{_crumb(rel)} is empty", why, folders=(rel,), removable=True))
        elif _ODD_NAMES.match(leaf):
            out.append(
                Finding(
                    ODD_NAME,
                    INFO,
                    f"{_crumb(rel)} has no real name",
                    "A clear name makes it easier to find. Ask Claude for a name if you like.",
                    folders=(rel,),
                )
            )
    return out


# --- the whole checkup ---------------------------------------------------------


def run_checkup(
    root: Path,
    cfg: Config,
    *,
    now: float | None = None,
    quiet_days: int = QUIET_DAYS,
    loose: list[tuple[Path, RouteDecision]] | None = None,
    max_files: int = MAX_FILES,
    guess_projects: bool = True,
    on_progress: Callable[[str], None] | None = None,
) -> CheckupResult:
    """Look at ``root`` (Downloads) and return what would make it easier to find things.

    ``loose`` may pass the top-level files and their decisions as the app's Tidy
    sees them (``SorterService.simulate_top_level``), so both count the same.
    Reads the disk; changes nothing.
    """
    started = time.perf_counter()
    root = Path(root)
    result = CheckupResult(root=str(root))
    if not root.is_dir():
        return result
    now = time.time() if now is None else now

    def step(label: str) -> None:
        if on_progress is not None:
            on_progress(label)

    step("Reading your folders")
    folders, files_seen, capped = _scan(root, max_files)
    result.files_seen, result.folders_seen, result.capped = files_seen, len(folders) - 1, capped

    step("Looking for look-alike folders")
    findings = _check_look_alikes(folders, cfg)
    step("Checking projects")
    findings += _check_projects(root, folders, cfg, now, quiet_days)
    step("Checking loose files")
    findings += _check_loose(root, folders, cfg, now, loose)
    step("Looking for things to ask about")
    findings += _check_project_like(folders, cfg)
    if guess_projects:
        findings += _check_word_clusters(root, folders, cfg)
    findings += _check_info(folders, cfg)

    findings = _without_overlap(findings)
    order = {SURE: 0, UNSURE: 1, INFO: 2}
    kinds = [COMBINE, GATHER, LOOSE, DONE, ASK_SAME_NAME, ASK_PROJECT_FOLDER, ASK_NEW_PROJECT, EMPTY, ODD_NAME]
    findings.sort(key=lambda f: (order[f.level], kinds.index(f.kind), f.title.lower()))
    result.findings = findings
    result.seconds = time.perf_counter() - started
    return result


def _without_overlap(findings: list[Finding]) -> list[Finding]:
    """Each file in at most one change. Gathering into a project wins, as projects win when sorting."""
    from dataclasses import replace

    claimed = {p.lower() for f in findings if f.kind == GATHER for p in f.files}
    out: list[Finding] = []
    for f in findings:
        if f.kind == COMBINE and any(_under(p, f.folders[0]) for p in claimed):
            continue  # the whole folder moves on disk: gather its project files first, combine next time
        if f.kind in (COMBINE, LOOSE) and claimed:
            keep = [i for i, p in enumerate(f.files) if p.lower() not in claimed]
            if len(keep) != len(f.files):
                if not keep and f.kind == LOOSE:
                    continue
                f = replace(
                    f,
                    files=tuple(f.files[i] for i in keep),
                    dests=tuple(f.dests[i] for i in keep) if f.dests else (),
                )
        out.append(f)
    return out


def folder_tree(root: Path, cfg: Config, *, under: str = "", limit: int = 600, max_files: int = MAX_FILES) -> dict:
    """Every real folder in ``root`` (or inside ``under``), for Claude to read. Reads the disk; changes nothing."""
    root = Path(root)
    if not root.is_dir():
        return {"folders": [], "shown": 0, "total": 0}
    folders, files_seen, capped = _scan(root, max_files)
    typed = _type_folders(cfg)
    project_paths = {_norm(p.folder).lower() for p in getattr(cfg, "projects", []) or []}
    rows: list[dict] = []
    keys = sorted((k for k in folders if k and (not under or _under(k, under))), key=str.lower)
    for rel in keys:
        f = folders[rel]
        kinds = [k for k, _n in f.kinds.most_common(3) if k != "?"]
        row: dict = {"path": rel, "files": f.total, "files_directly_inside": len(f.files)}
        if kinds:
            row["kinds"] = kinds
        if f.newest:
            row["last_file"] = time.strftime("%Y-%m-%d", time.localtime(f.newest))
        row["sorted_into"] = rel.lower() in typed or rel.lower() in project_paths
        if rel.lower() in project_paths:
            row["project"] = True
        if f.bundle:
            row["program_folder"] = True
        rows.append(row)
    shown = rows[: max(1, int(limit))]
    out: dict = {
        "root": str(root),
        "files_seen": files_seen,
        "folders": shown,
        "shown": len(shown),
        "total": len(rows),
    }
    if len(rows) > len(shown):
        out["more"] = "Ask again with folder set to one part of the tree to see the rest."
    if capped:
        out["stopped_early"] = True
    return out


# ``planner(folders, cfg, sources)``: the moves into ``folders`` (``SorterService.plan_fill``).
Planner = Callable[[list[str], Config, list[Path]], "object"]


def build_apply(root: Path, cfg: Config, chosen: list[Finding], planner: Planner) -> tuple[object | None, list[str]]:
    """Turn the ticked SURE findings into one folder edit with one Undo.

    Returns ``(change, done_folders)``. ``change`` is a ``folder_designer.Change``
    (or None when nothing but Done was ticked): combined folders move on disk first,
    then the files the sheet listed move by the approved plan, each checked again
    just before it moves. A project put in Done moves as one whole folder, which
    always runs on its own, so those come back as ``done_folders`` for the screen
    to run one by one. Only what the sheet showed is moved.
    """
    import copy

    from download_sorter import folder_designer as fd

    work = copy.deepcopy(cfg)
    disk_moves: list[tuple[str, str]] = []
    wanted: dict[str, str] = {}  # lower-case source path -> folder it goes to
    spelled: list[str] = []  # the same paths as written, for finding them on disk
    done: list[str] = []
    titles: list[str] = []
    for f in chosen:
        if not f.can_apply:
            continue
        if f.kind == COMBINE:
            src, into = f.folders
            arch = fd.working_architecture(work)
            if fd.find_node(arch, src) is not None and fd.find_node(arch, into) is not None:
                change = fd.merge_folder(work, src, into)
                work = change.config
                disk_moves += change.disk_moves
            else:
                disk_moves.append((src, into))
            titles.append(f.title)
        elif f.kind in (GATHER, LOOSE):
            for rel, dest in zip(f.files, f.dests):
                wanted[_norm(rel).lower()] = dest
                spelled.append(_norm(rel))
            titles.append(f.title)
        elif f.kind == DONE:
            done.append(f.folders[0])
    if not disk_moves and not wanted:
        return None, done
    plan = None
    fills: list[str] = []
    if wanted:
        fills = sorted(set(wanted.values()), key=str.lower)
        sources = [root.joinpath(*rel.split("\\")) for rel in spelled]
        plan = planner(fills, work, sources)

        def _rel(m: object) -> str:
            try:
                return _norm(str(Path(m.src).resolve().relative_to(root.resolve()))).lower()
            except (OSError, ValueError):
                return ""

        plan.moves = [m for m in getattr(plan, "moves", []) if _rel(m) in wanted]
        plan.held = [m for m in getattr(plan, "held", []) if _rel(m) in wanted]
    message = "Folder checkup: " + "; ".join(titles) if len(titles) == 1 else f"Folder checkup: {len(titles)} changes"
    change = fd.Change(work, message, disk_moves=disk_moves, fill_paths=fills, approved_plan=plan)
    return change, done


def summary_line(result: CheckupResult) -> str:
    folders = result.folders_seen
    return (
        f"I looked at {result.files_seen:,} files in {folders:,} folder{'s' if folders != 1 else ''}"
        + (" (stopped early: very large folder)" if result.capped else "")
        + "."
    )


def claude_request(result: CheckupResult | None = None) -> str:
    """What Ask Claude sends: tidy my folders, with anything the checkup was unsure about.

    Claude reads Downloads through the Claude connection (get_checkup, get_folder_tree,
    list_files) and sends every change back as a request the person approves in the
    app. The person sees this text in the Claude app before it is sent.
    """
    lines = [
        "Please help me tidy my Downloads folders with the Download Sorter tools. Start with get_checkup "
        "and get_folder_tree to see what is really there, and look inside folders with list_files.",
        "Suggest changes that make things easier to find: fewer places to look, clear names, finished "
        "things put away. Keep my own way of filing where it already works, keep program and code "
        "folders whole, don't make folders I didn't ask for, and send every change as a request I can "
        "approve. Tell me briefly why before you send each request.",
    ]
    if result is not None:
        unsure = result.unsure + [f for f in result.info if f.kind == ODD_NAME]
        if unsure:
            lines += ["", "The app's own checkup wasn't sure about these:"]
            for f in unsure:
                where = ", ".join(_crumb(p) for p in f.folders)
                extra = f" ({where})" if where else ""
                sample = ""
                if f.files:
                    names = [p.rsplit("\\", 1)[-1] for p in f.files[:5]]
                    sample = " Files: " + ", ".join(names) + (" and more" if len(f.files) > 5 else "") + "."
                lines.append(f"- {f.title}{extra}. {f.why}{sample}")
    return "\n".join(lines)


def claude_link(text: str) -> str:
    """A link that opens a new chat in the Claude app with ``text`` filled in, for the person to send."""
    from urllib.parse import quote

    return "claude://claude.ai/new?q=" + quote(text[:12000], safe="")


__all__ = [
    "ASK_NEW_PROJECT",
    "ASK_PROJECT_FOLDER",
    "ASK_SAME_NAME",
    "COMBINE",
    "DONE",
    "DONE_FOLDER",
    "EMPTY",
    "GATHER",
    "INFO",
    "LOOSE",
    "ODD_NAME",
    "QUIET_DAYS",
    "SURE",
    "UNSURE",
    "CheckupResult",
    "Finding",
    "build_apply",
    "claude_link",
    "claude_request",
    "folder_tree",
    "name_key",
    "run_checkup",
    "summary_line",
]
