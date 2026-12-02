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
from download_sorter.router import RouteDecision, candidate_from_path

if TYPE_CHECKING:
    from download_sorter.service import SorterService

# A single request can never reshuffle everything.
MAX_MOVES = 200
MAX_FOLDER_CHANGES = 20
MAX_TEXT = 300

KIND_MOVES = "moves"
KIND_FOLDERS = "folders"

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

    @property
    def headline(self) -> str:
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
        return "Approve changes"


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
        by_folder.setdefault(to_rel, []).append((src.name, why))
        if to_rel not in plan.folders:
            plan.folders.append(to_rel)
    if not plan.moves and not held:
        detail = "; ".join(req.skipped[:5]) or "nothing to move"
        raise RequestError(f"Nothing in this request can move: {detail}.")
    for folder, files in by_folder.items():
        whys = list(dict.fromkeys(w for _n, w in files if w))
        names = ", ".join(n for n, _w in files[:6]) + (f" and {len(files) - 6} more" if len(files) > 6 else "")
        req.lines.append(
            CardLine(
                title=move_plan.crumb(folder),
                detail=names,
                why=("Why: " + " ".join(whys[:2])) if whys else "",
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
_FOLDER_ACTIONS = ("add_folder", "set_folder", "add_project")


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


def _one_folder_change(cfg: Config, raw: dict[str, Any]) -> tuple[fd.Change, CardLine]:
    action = str(raw.get("action") or "").strip().lower()
    why = _text(raw.get("why"), 200)
    if action not in _FOLDER_ACTIONS:
        raise RequestError(f"Unknown change “{action}”. Use one of: {', '.join(_FOLDER_ACTIONS)}.")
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


def build_folder_request(cfg: Config, request_id: str, raw: dict[str, Any]) -> ClaudeRequest:
    """Check folder changes and join them into one edit with one Undo. Changes no settings yet."""
    items = raw.get("changes")
    if not isinstance(items, list) or not items:
        raise RequestError("Send at least one change, like {\"action\": \"set_folder\", …}.")
    if len(items) > MAX_FOLDER_CHANGES:
        raise RequestError(f"One request can hold at most {MAX_FOLDER_CHANGES} folder changes.")
    req = ClaudeRequest(request_id, KIND_FOLDERS, _text(raw.get("note")))
    work = copy.deepcopy(cfg)
    disk_moves: list[tuple[str, str]] = []
    fills: list[str] = []
    for n, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            raise RequestError("Each change must be an object with an action.")
        try:
            change, line = _one_folder_change(work, item)
        except RequestError as exc:
            raise RequestError(f"Change {n}: {exc}") from exc
        if change.project_move or change.disk_removals:
            raise RequestError(f"Change {n} would move or remove a project folder, which Claude can't do.")
        work = change.config
        disk_moves += change.disk_moves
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
    req.change = fd.Change(work, message, disk_moves=disk_moves, fill_paths=fills)
    return req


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
]
