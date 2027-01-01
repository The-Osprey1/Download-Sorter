"""Requests from Claude, checked and turned into something the app can show and run (no Qt).

Claude never moves a file or changes a setting by itself. It sends a request
through the Claude connection; this module checks every part of it and turns it
into either a move plan (the same kind the New folder preview runs) or one folder
edit built from the Folders screen's own mistake-proof edits. The app shows the
result on an approval card, and only what the person approved runs.

Nothing here deletes or replaces a file: moves go through the no-overwrite mover,
and the folder edits are the ones people make by hand on the Folders screen.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from download_sorter import folder_designer as fd
from download_sorter import move_plan
from download_sorter.config import Config
from download_sorter.dest import is_under_watch_root
from download_sorter.fs_ops import DUPLICATES_DIR, find_existing_counterpart, find_renamed_duplicate
from download_sorter.router import RouteDecision, candidate_from_path

if TYPE_CHECKING:
    from download_sorter.service import SorterService

# A single request can never reshuffle everything.
MAX_MOVES = 200
MAX_FOLDER_CHANGES = 20
MAX_TEXT = 300

KIND_MOVES = "moves"
KIND_FOLDERS = "folders"
KIND_UNDO = "undo"

CLAUDE_BATCH_PREFIX = "claude"
CLAUDE_MATCH_TYPE = "claude"
CLAUDE_RULE_NAME = "Claude"


class RequestError(ValueError):
    """A request that cannot be shown. The message goes back to Claude as written."""


@dataclass
class CardLine:
    """One line on the approval card: a heading (folder or change) and what it covers."""

    title: str
    detail: str = ""
    why: str = ""
    note: str = ""  # quiet text on the right, like "4 files" or "Stays put: still being saved"


@dataclass
class ClaudeRequest:
    """A checked request, ready for the approval card."""

    request_id: str
    kind: str
    note: str
    lines: list[CardLine] = field(default_factory=list)
    plan: move_plan.MovePlan | None = None
    change: fd.Change | None = None
    skipped: list[str] = field(default_factory=list)  # parts that were left out, and why
    raw: dict[str, Any] = field(default_factory=dict)  # folder changes as Claude sent them (see ``refreshed``)

    @property
    def headline(self) -> str:
        if self.kind == KIND_UNDO:
            return "Claude wants to undo a change"
        if self.kind == KIND_MOVES and self.plan is not None:
            n = self.plan.count
            return f"Claude wants to move {n} file{'s' if n != 1 else ''}"
        n = len(self.lines)
        return f"Claude wants to make {n} folder change{'s' if n != 1 else ''}"

    @property
    def approve_label(self) -> str:
        if self.kind == KIND_MOVES and self.plan is not None:
            n = self.plan.count
            return f"Approve and move {n} file{'s' if n != 1 else ''}"
        return "Undo it" if self.kind == KIND_UNDO else "Approve changes"

    def to_undo(self, request_id: str) -> ClaudeRequest:
        """The card that asks before this approved request is undone."""
        lines = [CardLine(title=line.title, detail=line.detail, note=line.note) for line in self.lines]
        what = "These files go back to where they were" if self.kind == KIND_MOVES else "These changes go back"
        return ClaudeRequest(request_id, KIND_UNDO, f"{what}.", lines)


def _text(value: Any, limit: int = MAX_TEXT) -> str:
    """Plain one-line text from Claude, cut to a sane length."""
    s = " ".join(str(value or "").split())
    return s if len(s) <= limit else s[: limit - 1] + "…"


def _str_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        value = [v for v in value.replace(";", ",").split(",")]
    if not isinstance(value, list):
        raise RequestError("Lists must be lists of words, like [\"lamp\", \"shade\"].")
    out: list[str] = []
    for v in value:
        s = _text(v, 80)
        if s and s.lower() not in {o.lower() for o in out}:
            out.append(s)
    return out


def _types(value: Any) -> list[str]:
    out: list[str] = []
    for t in _str_list(value):
        t = t.strip().lower().lstrip("*")
        if not t.startswith("."):
            t = "." + t
        if len(t) < 2 or any(ch in t for ch in "\\/:*?\"<>| "):
            raise RequestError(f"“{t}” is not a file type. Use types like .step or .pdf.")
        out.append(t)
    return out


def clean_rel(raw: Any) -> str:
    """A path inside Downloads, with backslashes, or an error for anything that leaves it."""
    s = str(raw or "").strip().replace("/", "\\")
    if not s:
        return ""
    if s.startswith("\\") or (len(s) > 1 and s[1] == ":"):
        raise RequestError(f"“{s}” must be a path inside Downloads, like Documents\\Receipts.")
    parts = [p.strip() for p in s.split("\\") if p.strip() and p.strip() != "."]
    if any(p == ".." for p in parts):
        raise RequestError(f"“{s}” leaves the Downloads folder.")
    return "\\".join(parts)


# ---------------------------------------------------------------------------
# Moving files
# ---------------------------------------------------------------------------
def build_move_request(service: SorterService, request_id: str, raw: dict[str, Any]) -> ClaudeRequest:
    """Check a list of moves and make the plan the approval card shows. Reads the disk; moves nothing."""
    items = raw.get("moves")
    if not isinstance(items, list) or not items:
        raise RequestError("Send at least one move: {\"file\": \"name.pdf\", \"to\": \"Documents\"}.")
    if len(items) > MAX_MOVES:
        raise RequestError(f"One request can move at most {MAX_MOVES} files. Send the rest in another request.")
    watch = service.watch_root.resolve()
    if not watch.is_dir():
        raise RequestError("The Downloads folder could not be found.")
    cfg = service.config
    arch = fd.working_architecture(cfg)
    req = ClaudeRequest(request_id, KIND_MOVES, _text(raw.get("note")))
    plan = move_plan.MovePlan(root=str(watch))
    seen: set[str] = set()
    by_folder: dict[str, list[tuple[str, str]]] = {}
    held: list[tuple[str, str]] = []
    for item in items:
        if not isinstance(item, dict):
            raise RequestError("Each move needs a file and a folder: {\"file\": …, \"to\": …}.")
        file_rel = clean_rel(item.get("file"))
        to_rel = clean_rel(item.get("to"))
        why = _text(item.get("why"), 160)
        if not file_rel:
            raise RequestError("A move is missing its file.")
        if not to_rel:
            raise RequestError(f"Say which folder {file_rel} goes to. Files can't be moved to the top of Downloads.")
        src = watch.joinpath(*file_rel.split("\\"))
        try:
            is_file = src.is_file() and not src.is_symlink()
        except OSError:
            is_file = False
        if not is_file:
            req.skipped.append(f"{file_rel}: not found in Downloads")
            continue
        if not is_under_watch_root(src.resolve(), watch):
            req.skipped.append(f"{file_rel}: not inside Downloads")
            continue
        key = str(src.resolve()).lower()
        if key in seen:
            continue
        seen.add(key)
        dest_dir = watch.joinpath(*to_rel.split("\\"))
        if not is_under_watch_root(dest_dir.parent.resolve() / dest_dir.name, watch):
            req.skipped.append(f"{file_rel}: {to_rel} is not inside Downloads")
            continue
        if fd.find_node(arch, to_rel) is None and not dest_dir.is_dir():
            raise RequestError(
                f"There is no folder called {to_rel}. Make it first with propose_folder_changes, "
                "or pick a folder from get_folders."
            )
        if dest_dir.exists() and not dest_dir.is_dir():
            req.skipped.append(f"{file_rel}: {to_rel} is a file, not a folder")
            continue
        try:
            from_rel = "\\".join(src.resolve().parent.relative_to(watch).parts)
        except ValueError:
            req.skipped.append(f"{file_rel}: not inside Downloads")
            continue
        if from_rel.lower() == to_rel.lower():
            req.skipped.append(f"{file_rel}: already in {to_rel}")
            continue
        cand = candidate_from_path(src, lazy_zone=True)
        decision = RouteDecision(
            action="move",
            relative_dest=Path(*to_rel.split("\\"), src.name),
            reason=f"Claude: {why}" if why else "Claude suggested this",
            matched_rule=CLAUDE_RULE_NAME,
            match_type=CLAUDE_MATCH_TYPE,
        )
        planned = move_plan.PlannedMove(
            src=str(src),
            from_folder=from_rel,
            decision=decision,
            stamp=move_plan.FileStamp.of(src),
            source_url=cand.source_url,
            hold=service.hold_reason(src, cfg),
        )
        if planned.hold:
            plan.held.append(planned)
            held.append((src.name, planned.hold))
            continue
        plan.moves.append(planned)
        shown = f"{src.name} (from {move_plan.crumb(from_rel)})" if from_rel else src.name
        copy_of = find_existing_counterpart(src, dest_dir / src.name) or find_renamed_duplicate(
            src, db=service.db, watch_root=watch
        )
        if copy_of is not None:
            shown += f" (an exact copy of {copy_of.name}, so it goes to {DUPLICATES_DIR})"
        by_folder.setdefault(to_rel, []).append((shown, why))
        if to_rel not in plan.folders:
            plan.folders.append(to_rel)
    if not plan.moves and not held:
        detail = "; ".join(req.skipped[:5]) or "nothing to move"
        raise RequestError(f"Nothing in this request can move: {detail}.")
    for folder, files in by_folder.items():
        whys = list(dict.fromkeys(w for _n, w in files if w))
        # Every file is listed: what the person approves is what they can read here.
        one_reason = len(whys) == 1 and all(w for _n, w in files)
        names = "\n".join(n if one_reason or not w else f"{n}: {w}" for n, w in files)
        req.lines.append(
            CardLine(
                title=move_plan.crumb(folder),
                detail=names,
                why=f"Why: {whys[0]}" if one_reason else "",
                note=f"{len(files)} file{'s' if len(files) != 1 else ''}",
            )
        )
    for name, why in held:
        req.lines.append(CardLine(title=f"Stays in place: {name}", note=why))
    req.plan = plan
    return req


# ---------------------------------------------------------------------------
# Changing folders (settings only; files follow through the normal preview)
# ---------------------------------------------------------------------------
_FOLDER_ACTIONS = (
    "add_folder",
    "set_folder",
    "add_project",
    "set_project",
    "rename_folder",
    "move_folder",
    "merge_folder",
    "remove_folder",
    "make_project",
    "project_done",
    "move_my_folder",
)
# These move a whole project folder on disk, and the settings change only once it
# has moved, so each one goes in a request of its own.
_PROJECT_MOVING = ("make_project", "project_done")


def _merge(current: list[str], add: list[str], remove: list[str]) -> list[str]:
    gone = {r.lower() for r in remove}
    out = [c for c in current if c.lower() not in gone]
    for a in add:
        if a.lower() not in {o.lower() for o in out}:
            out.append(a)
    return out


def _describe_cues(types: list[str], words: list[str], sites: list[str]) -> str:
    bits = []
    if types:
        bits.append("types " + ", ".join(types))
    if words:
        bits.append("words " + ", ".join(f"“{w}”" for w in words))
    if sites:
        bits.append("sites " + ", ".join(sites))
    return "; ".join(bits) or "only what you put there by hand"


_SHAPE_ACTIONS = ("set_project", "rename_folder", "move_folder", "merge_folder", "remove_folder", "make_project", "project_done")


def _existing(cfg: Config, raw: dict[str, Any], key: str = "path") -> str:
    path = clean_rel(raw.get(key))
    if not path:
        raise RequestError(f"Give the folder's {key}, exactly as get_folders lists it.")
    if fd.find_node(fd.working_architecture(cfg), path) is None:
        raise RequestError(f"There is no folder called {path}. See get_folders for the exact paths.")
    return path


def _shape_change(cfg: Config, action: str, raw: dict[str, Any], why: str) -> tuple[fd.Change, CardLine]:
    """Changes to the folder layout itself. Files are only ever moved, never deleted."""
    path = _existing(cfg, raw)
    where = move_plan.crumb(path)
    if action == "set_project":
        project = fd.project_at(cfg, path)
        if project is None:
            raise RequestError(f"{path} is not a project. Use set_folder for other folders.")
        words = _merge(list(project.keywords), _str_list(raw.get("add_words")), _str_list(raw.get("remove_words")))
        if not words:
            raise RequestError("A project needs at least one word.")
        if [w.lower() for w in words] == [w.lower() for w in project.keywords]:
            raise RequestError(f"That would not change {path}.")
        change = fd.set_project_words(cfg, path, words)
        return change, CardLine(f"Change project: {project.name}", "Catches files with " + _describe_cues([], words, []), why)
    if action == "rename_folder":
        new_name = _text(raw.get("new_name"), 80)
        if not new_name:
            raise RequestError("rename_folder needs new_name.")
        change = fd.rename_folder(cfg, path, new_name)
        if change.message == "No change":
            raise RequestError(f"{path} already has that name.")
        detail = "The folder and everything in it keep their place; only the name changes."
        return change, CardLine(f"Rename folder: {where} → {fd.clean_name(new_name)}", detail, why)
    if action == "move_folder":
        into = clean_rel(raw.get("into"))
        change = fd.move_folder(cfg, path, into)
        target = move_plan.crumb(into) if into else "the top of Downloads"
        return change, CardLine(f"Move folder: {where} into {target}", "Its files and folders go with it.", why)
    if action == "merge_folder":
        into = _existing(cfg, raw, "into")
        change = fd.merge_folder(cfg, path, into)
        detail = f"Its files go into {move_plan.crumb(into)}, which also catches what it caught. A file never replaces another."
        return change, CardLine(f"Combine folder: {where} into {move_plan.crumb(into)}", detail, why)
    if action == "remove_folder":
        summary = fd.removal_summary(cfg, path)
        change = fd.remove_folder(cfg, path)
        parent = summary.get("parent") or ""
        dest = move_plan.crumb(parent) if parent else "the top of Downloads"
        detail = f"Nothing is deleted: its files move to {dest}"
        if summary.get("subfolders"):
            detail += f", along with the files in its {summary['subfolders']} folder(s) inside"
        detail += "."
        line = CardLine(f"Remove folder: {where}", detail, why)
        if summary.get("rules"):
            line.note = f"{summary['rules']} of your own rule(s) that send files here are removed too."
        return change, line
    if action == "make_project":
        change = fd.make_project(cfg, path)
        new_path = change.project_move[1] if change.project_move else path
        detail = f"The whole folder moves to {move_plan.crumb(new_path)} with its files and folders inside."
        return change, CardLine(f"Make a project: {where}", detail, why)
    # project_done
    project = fd.project_at(cfg, path)
    if project is None:
        raise RequestError(f"{path} is not a project.")
    done = raw.get("done", True)
    done = done if isinstance(done, bool) else str(done).strip().lower() not in ("false", "0", "no")
    change = fd.set_project_done(cfg, path, done)
    if change.message == "No change":
        raise RequestError(f"{project.name} is already {'done' if done else 'active'}.")
    if done:
        return change, CardLine(f"Put away: {project.name}", "It moves to Projects › Done and stops catching new files.", why)
    return change, CardLine(f"Bring back: {project.name}", "It moves back to Projects and catches its files again.", why)


def _rewrite_path(path: str, old: str, new: str) -> str:
    p, o = fd.norm_path(path), fd.norm_path(old)
    if p.lower() == o.lower():
        return fd.norm_path(new)
    if p.lower().startswith(o.lower() + "\\"):
        return fd.norm_path(new) + p[len(o):]
    return p


def _disk_dir(root: Path, rel: str) -> Path | None:
    """``root``\\``rel`` when that is a real folder inside ``root`` (no links), else None."""
    folder = root.joinpath(*rel.split("\\")) if rel else root
    try:
        if folder.is_symlink() or not folder.is_dir():
            return None
        folder.resolve().relative_to(root.resolve())
    except (OSError, ValueError):
        return None
    return folder


def _my_folder_change(cfg: Config, raw: dict[str, Any], why: str, root: Path | None) -> tuple[fd.Change, CardLine]:
    """Move one of the person's own folders (a real one the settings don't list) somewhere else.

    The folder moves whole, with its files and folders inside. It can only go into a
    folder that is really there; if a folder with its name is already there, the two
    are combined (a file never replaces another). Settings don't change.
    """
    if root is None:
        raise RequestError("Download Sorter could not find the Downloads folder.")
    path = clean_rel(raw.get("path"))
    into = clean_rel(raw.get("into"))
    if not path:
        raise RequestError("move_my_folder needs path: the folder to move, as get_folder_tree lists it.")
    if fd.find_node(fd.working_architecture(cfg), path) is not None:
        raise RequestError(f"{path} is one of the folders Download Sorter sorts into. Use move_folder or merge_folder.")
    if fd.in_projects_area(path) or fd.in_projects_area(into):
        raise RequestError("Projects move with make_project and project_done.")
    top = path.split("\\")[0].lower()
    if top in ("duplicates", "_duplicates") or top.startswith((".", "$")):
        raise RequestError(f"{path} is kept by Download Sorter and can't be moved.")
    if _disk_dir(root, path) is None:
        raise RequestError(f"There is no folder called {path} in Downloads. See get_folder_tree.")
    if into and _disk_dir(root, into) is None:
        raise RequestError(f"There is no folder called {into} to move it into. Folders are never made for a move.")
    low, into_low = path.lower(), into.lower()
    if into_low == low or into_low.startswith(low + "\\"):
        raise RequestError("A folder can't go inside itself.")
    leaf = path.split("\\")[-1]
    new = fd.norm_path(f"{into}\\{leaf}" if into else leaf)
    if new.lower() == low:
        raise RequestError(f"{path} is already there.")
    joined = _disk_dir(root, new) is not None
    target = move_plan.crumb(into) if into else "the top of Downloads"
    detail = "Its files and folders go with it."
    if joined:
        detail = f"A folder called {leaf} is already there, so the two are combined. A file never replaces another."
    change = fd.Change(copy.deepcopy(cfg), f"Moved “{leaf}” into {target}", disk_moves=[(path, new)], selected_path=new)
    return change, CardLine(f"Move your folder: {move_plan.crumb(path)} into {target}", detail, why)


def _one_folder_change(cfg: Config, raw: dict[str, Any], root: Path | None = None) -> tuple[fd.Change, CardLine]:
    action = str(raw.get("action") or "").strip().lower()
    why = _text(raw.get("why"), 200)
    if action not in _FOLDER_ACTIONS:
        raise RequestError(f"Unknown change “{action}”. Use one of: {', '.join(_FOLDER_ACTIONS)}.")
    if action == "move_my_folder":
        return _my_folder_change(cfg, raw, why, root)
    try:
        if action == "add_folder":
            name = _text(raw.get("name"), 80)
            parent = clean_rel(raw.get("parent"))
            types, words, sites = _types(raw.get("types")), _str_list(raw.get("words")), _str_list(raw.get("sites"))
            if fd.in_projects_area(parent) or fd.in_projects_area(name):
                raise RequestError("Use add_project for anything in Projects.")
            cues = fd.FolderCues(types, words, [s.lower() for s in sites])
            change = fd.add_folder(cfg, name, parent, cues)
            where = move_plan.crumb(fd.norm_path(f"{parent}\\{fd.clean_name(name)}" if parent else fd.clean_name(name)))
            return change, CardLine(f"New folder: {where}", "Catches " + _describe_cues(types, words, sites), why)
        if action == "add_project":
            name = _text(raw.get("name"), 80)
            words = _str_list(raw.get("words"))
            if not words:
                raise RequestError(f"Give the {name} project at least one word, like its name.")
            change = fd.add_project(cfg, name, words)
            return change, CardLine(f"New project: {name}", "Catches files with " + _describe_cues([], words, []), why)
        if action in _SHAPE_ACTIONS:
            return _shape_change(cfg, action, raw, why)
        # set_folder
        path = clean_rel(raw.get("path"))
        if not path:
            raise RequestError("set_folder needs the folder's path, like 3D Models\\CAD.")
        arch = fd.working_architecture(cfg)
        node = fd.find_node(arch, path)
        if node is None:
            raise RequestError(f"There is no folder called {path}. See get_folders for the exact paths.")
        if fd.project_at(cfg, path) is not None:
            raise RequestError(f"{path} is a project. Change a project's words in the app's Folders screen.")
        now = fd.folder_cues(cfg, path, arch)
        types = _merge(now.extensions, _types(raw.get("add_types")), _types(raw.get("remove_types")))
        words = _merge(now.keywords, _str_list(raw.get("add_words")), _str_list(raw.get("remove_words")))
        sites = _merge(now.domains, [s.lower() for s in _str_list(raw.get("add_sites"))], _str_list(raw.get("remove_sites")))
        if (types, words, sites) == (now.extensions, now.keywords, now.domains):
            raise RequestError(f"That would not change {path}.")
        change = fd.set_cues(cfg, path, fd.FolderCues(types, words, sites, list(now.skip_words)))
        added = [t for t in types if t not in now.extensions] + [w for w in words if w not in now.keywords]
        added += [s for s in sites if s not in now.domains]
        removed = [t for t in now.extensions if t not in types] + [w for w in now.keywords if w not in words]
        removed += [s for s in now.domains if s not in sites]
        detail = []
        if added:
            detail.append("Add " + ", ".join(added))
        if removed:
            detail.append("Stop catching " + ", ".join(removed))
        line = CardLine(f"Change folder: {move_plan.crumb(path)}", ". ".join(detail), why)
        if change.message and "(" in change.message:
            line.note = change.message[change.message.index("(") + 1 : -1]
        return change, line
    except fd.DesignerError as exc:
        raise RequestError(str(exc)) from exc


def build_folder_request(cfg: Config, request_id: str, raw: dict[str, Any], root: Path | None = None) -> ClaudeRequest:
    """Check folder changes and join them into one edit with one Undo. Changes no settings yet."""
    items = raw.get("changes")
    if not isinstance(items, list) or not items:
        raise RequestError("Send at least one change, like {\"action\": \"set_folder\", …}.")
    if len(items) > MAX_FOLDER_CHANGES:
        raise RequestError(f"One request can hold at most {MAX_FOLDER_CHANGES} folder changes.")
    req = ClaudeRequest(request_id, KIND_FOLDERS, _text(raw.get("note")), raw=copy.deepcopy(raw))
    work = copy.deepcopy(cfg)
    disk_moves: list[tuple[str, str]] = []
    removals: list[tuple[str, str | None]] = []
    project_move: tuple[str, str] | None = None
    fills: list[str] = []
    for n, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            raise RequestError("Each change must be an object with an action.")
        try:
            change, line = _one_folder_change(work, item, root)
        except RequestError as exc:
            raise RequestError(f"Change {n}: {exc}") from exc
        if change.project_move:
            if len(items) > 1:
                raise RequestError(
                    f"Change {n} moves a whole project folder, so send it in a request of its own."
                )
            project_move = change.project_move
        work = change.config
        # Folders run on disk in this order: every move first, then every removal. A
        # removal sent before a move that carries its folder somewhere else follows it.
        for old, new in change.disk_moves:
            removals = [(_rewrite_path(r, old, new), _rewrite_path(t, old, new) if t else t) for r, t in removals]
            fills = [_rewrite_path(f, old, new) for f in fills]
        disk_moves += change.disk_moves
        removals += change.disk_removals
        for p in change.all_fill_paths():
            if p and p.lower() not in {f.lower() for f in fills}:
                fills.append(p)
        req.lines.append(line)
    # Folders that later changes moved or removed are not filled.
    arch = fd.working_architecture(work)
    fills = [p for p in fills if fd.find_node(arch, p) is not None]
    message = "Claude: " + "; ".join(line.title for line in req.lines)
    if len(message) > 140:
        message = f"Claude made {len(req.lines)} folder changes"
    if project_move is not None and len(req.lines) == 1:
        message = "Claude: " + req.lines[0].title
    req.change = fd.Change(
        work,
        message,
        disk_moves=disk_moves,
        disk_removals=removals,
        fill_paths=fills,
        project_move=project_move,
    )
    return req


def refreshed(req: ClaudeRequest, cfg: Config, root: Path | None = None) -> fd.Change | None:
    """The approved folder change made again from the settings as they are now.

    The card can wait for hours while the person pauses sorting or edits their folders;
    the change worked out back then would put the old settings back. None when it would
    no longer do exactly what the card said.
    """
    old = req.change
    if old is None:
        return None
    try:
        new = build_folder_request(cfg, req.request_id, req.raw, root=root)
    except RequestError:
        return None
    if new.change is None or new.lines != req.lines[: len(new.lines)]:
        return None
    if (new.change.disk_moves, new.change.disk_removals, new.change.project_move) != (
        old.disk_moves, old.disk_removals, old.project_move
    ):
        return None
    new.change.uses_agreed = list(old.uses_agreed)
    return new.change


__all__ = [
    "CLAUDE_BATCH_PREFIX",
    "CLAUDE_MATCH_TYPE",
    "CardLine",
    "ClaudeRequest",
    "KIND_FOLDERS",
    "KIND_MOVES",
    "MAX_MOVES",
    "RequestError",
    "build_folder_request",
    "build_move_request",
    "clean_rel",
    "refreshed",
]
