"""Find the files in Downloads that belong in a new project, before it is made.

The New project sheet asks for one word ("lamp") and shows every file whose name
holds it: loose ones at the top of Downloads, ones already sorted into a type
folder, and ones waiting in Other. Each row says where the file is now and the
folder it would go to inside the project, worked out by the real sorting rules
with the new project added, so the preview always matches what happens.

Files the app would leave alone show on their own lines with the reason: a file
still downloading, a 3D print file held for the slicer, or a file already in
another project. Nothing here touches the disk except to list it, and nothing
uses Qt, so the search can run on a worker thread.
"""

from __future__ import annotations

from collections.abc import Callable
import copy
from dataclasses import dataclass, field
import os
from pathlib import Path
import time

from download_sorter.config import PROJECTS_FOLDER, Config, Project
from download_sorter.db import STAGING_DIR_NAME
from download_sorter.fixes import clean_words, project_folder
from download_sorter.router import candidate_from_path, evaluate, name_has_word

# Stop listing after this many files, so a huge Downloads folder can't hang the search.
MAX_FILES = 50_000
# A file changed this recently is probably still downloading.
SETTLE_SECONDS = 5.0
# Words shorter than this catch too much to be a project's word.
MIN_WORD = 3

_SKIP_DIRS = frozenset({STAGING_DIR_NAME, "duplicates", "_duplicates", "$recycle.bin"})


@dataclass(frozen=True)
class FoundFile:
    """One file whose name holds a project word."""

    path: Path
    # The folder it is in now, inside Downloads ("" for the top of Downloads).
    at: str
    # The folder inside the project it goes to ("" when it stays where it is).
    to: str = ""
    # Why it stays where it is, in words for the sheet ("" when it moves).
    note: str = ""

    @property
    def name(self) -> str:
        return self.path.name


@dataclass
class GatherPlan:
    """What making the project would do: the files that move and the ones that stay."""

    name: str
    folder: str
    words: list[str]
    moving: list[FoundFile] = field(default_factory=list)
    held: list[FoundFile] = field(default_factory=list)
    staying: list[FoundFile] = field(default_factory=list)
    # True when Downloads had more files than the search looks at.
    capped: bool = False

    @property
    def found(self) -> int:
        return len(self.moving) + len(self.held) + len(self.staying)


def usable_words(words: list[str] | str) -> list[str]:
    """The words a project can match on: three letters or more, no repeats."""
    return [w for w in clean_words(words) if len(w) >= MIN_WORD]


def _norm(path: str) -> str:
    return "\\".join(p.strip() for p in str(path or "").replace("/", "\\").split("\\") if p.strip())


def _in_projects(rel: str) -> bool:
    low = _norm(rel).lower()
    top = PROJECTS_FOLDER.lower()
    return low == top or low.startswith(top + "\\")


def _hidden(name: str) -> bool:
    return name.startswith(".") or name.lower() in _SKIP_DIRS


def _sorted_folders(cfg: Config) -> list[str]:
    """The folders the app sorts into, outside Projects, that the search looks in."""
    from download_sorter.folder_designer import path_of, working_architecture

    arch = working_architecture(cfg)
    seen: set[str] = set()
    out: list[str] = []
    for raw in [path_of(arch, node) for node in arch.nodes] + [cfg.default_folder]:
        rel = _norm(raw)
        if not rel or _in_projects(rel) or rel.lower() in seen:
            continue
        seen.add(rel.lower())
        out.append(rel)
    return sorted(out, key=str.lower)


def _files_in(folder: Path) -> list[Path]:
    try:
        with os.scandir(folder) as it:
            return sorted(
                (Path(e.path) for e in it if not _hidden(e.name) and e.is_file(follow_symlinks=False)),
                key=lambda p: p.name.lower(),
            )
    except OSError:
        return []


def _inside(root: Path, rel: str) -> Path | None:
    """``root`` joined with ``rel``, or None when that isn't a real folder inside ``root``."""
    parts = [p for p in _norm(rel).split("\\") if p]
    if not parts:
        return root
    folder = root.joinpath(*parts)
    try:
        if folder.is_symlink() or not folder.is_dir():
            return None
        folder.resolve().relative_to(root.resolve())
    except (OSError, ValueError):
        return None
    return folder


def _project_files(root: Path, cfg: Config, budget: int) -> tuple[list[tuple[Path, str, str]], int]:
    """Files inside existing project folders, as ``(path, folder now, project name)``."""
    out: list[tuple[Path, str, str]] = []
    for project in cfg.projects:
        base = _inside(root, project.folder)
        if base is None:
            continue
        for dirpath, dirnames, filenames in os.walk(base, topdown=True):
            dirnames[:] = sorted(
                (d for d in dirnames if not _hidden(d) and not os.path.islink(os.path.join(dirpath, d))), key=str.lower
            )
            rel = _norm(str(Path(dirpath).relative_to(root)))
            for fname in sorted(filenames, key=str.lower):
                if _hidden(fname):
                    continue
                if budget <= 0:
                    return out, budget
                budget -= 1
                out.append((Path(dirpath) / fname, rel, project.name))
    return out, budget


def find_word_files(
    root: Path, cfg: Config, words: list[str] | str, *, limit: int = MAX_FILES
) -> tuple[list[tuple[Path, str]], list[tuple[Path, str, str]], bool]:
    """Every file in Downloads whose name holds one of ``words``.

    Returns ``(files, in_projects, capped)``. ``files`` are ``(path, folder now)``
    from the top of Downloads and the app's own sorted folders, outside Projects.
    ``in_projects`` are ``(path, folder now, project name)`` for matching files
    already in a project. Folders of the person's own (ones the app doesn't sort
    into), hidden folders, Duplicates and links to other places are not looked in.
    """
    word_list = usable_words(words)
    if not word_list or not root.is_dir():
        return [], [], False
    budget = max(0, int(limit))
    capped = False
    found: list[tuple[Path, str]] = []
    for rel in ["", *_sorted_folders(cfg)]:
        folder = _inside(root, rel)
        if folder is None:
            continue
        files = _files_in(folder)
        if len(files) > budget:
            files = files[:budget]
            capped = True
        budget -= len(files)
        found.extend((p, rel) for p in files if any(name_has_word(p.name, w) for w in word_list))
        if budget <= 0:
            capped = True
            break
    in_projects: list[tuple[Path, str, str]] = []
    if budget > 0:
        listed, budget = _project_files(root, cfg, budget)
        capped = capped or budget <= 0
        in_projects = [t for t in listed if any(name_has_word(t[0].name, w) for w in word_list)]
    return found, in_projects, capped


def default_held_reason(cfg: Config, now: float | None = None) -> Callable[[Path], str]:
    """Why the app would leave ``path`` where it is for now, or ``""``.

    The same checks as filling a folder: a file still being written, and a 3D print
    file held for the slicer.
    """
    from download_sorter.service import SorterService

    ref = time.time() if now is None else now

    def reason(path: Path) -> str:
        try:
            if ref - path.stat().st_mtime < SETTLE_SECONDS:
                return "Still downloading"
        except OSError:
            return "Can’t be read right now"
        if SorterService._is_3mf_held(path, cfg, now=ref):
            return "Held for your slicer"
        return ""

    return reason


def trial_config(cfg: Config, name: str, words: list[str] | str) -> Config:
    """``cfg`` with the new project added the way making it adds it (last in the list)."""
    out = copy.deepcopy(cfg)
    clean = str(name or "").strip() or "New project"
    out.projects.append(Project(name=clean, keywords=usable_words(words), folder=project_folder(clean)))
    return out


def _folder_of(rel_dest: Path | None) -> str:
    return _norm(str(rel_dest.parent)) if rel_dest is not None else ""


def plan_gather(
    root: Path,
    cfg: Config,
    name: str,
    words: list[str] | str,
    *,
    held_reason: Callable[[Path], str] | None = None,
    limit: int = MAX_FILES,
) -> GatherPlan:
    """What making the project ``name`` with ``words`` would move, and what would stay.

    A file moves when the sorting rules, with the project added, send it into the
    project. A matching file the rules send to another project (because that one
    shares a word) stays out of this one, so the preview never promises a move the
    app would later undo.
    """
    word_list = usable_words(words)
    clean = str(name or "").strip() or "New project"
    folder = project_folder(clean)
    plan = GatherPlan(name=clean, folder=folder, words=word_list)
    if not word_list:
        return plan
    files, in_projects, plan.capped = find_word_files(root, cfg, word_list, limit=limit)
    trial = trial_config(cfg, clean, word_list)
    why_held = held_reason or default_held_reason(cfg)
    want = folder.lower()
    for path, at in files:
        decision = evaluate(candidate_from_path(path), trial, include_trace=False)
        if decision.action != "move" or decision.relative_dest is None:
            continue  # a file the app never sorts, such as a partial download
        dest = _folder_of(decision.relative_dest)
        if dest.lower() != want and not dest.lower().startswith(want + "\\"):
            rule = decision.matched_rule or ""
            if rule.startswith("Project: "):
                other = rule.removeprefix("Project: ").strip()
                plan.staying.append(FoundFile(path, at, note=f"Has a word from {other} too, so it goes there"))
            continue
        held = why_held(path)
        if held:
            plan.held.append(FoundFile(path, at, to=dest, note=held))
        else:
            plan.moving.append(FoundFile(path, at, to=dest))
    for path, at, project_name in in_projects:
        plan.staying.append(FoundFile(path, at, note=f"Stays in {project_name}, the project it’s already in"))
    return plan


__all__ = [
    "MAX_FILES",
    "FoundFile",
    "GatherPlan",
    "default_held_reason",
    "find_word_files",
    "plan_gather",
    "trial_config",
    "usable_words",
]
