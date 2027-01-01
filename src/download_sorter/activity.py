"""Recent changes for the Activity screen, as plain data (no Qt).

Each change is one batch of moves (or one settings edit that moved nothing). It
says what happened in a sentence and lists, file by file, where Undo puts each
one back, so the person sees exactly what "Undo these 2 moves" will do.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath
from typing import Any

from download_sorter.db import FOLDER_MOVE_TYPE, NOTE_KEPT_BOTH


@dataclass
class RestoreRow:
    filename: str
    restore_to: str  # folder, in words, like "Other" or "Downloads"
    move_id: int = 0
    moved_to: str = ""  # where the app put it, in the same words


@dataclass
class RecentChange:
    key: str  # batch id, or "op:<id>" for a settings edit
    title: str
    subtitle: str
    rows: list[RestoreRow] = field(default_factory=list)
    batch_id: str = ""
    op_id: str = ""
    undoable: int = 0  # moves Undo can still put back
    when: float = 0.0  # seconds since 1970, when it happened (0 = not known)

    @property
    def undo_label(self) -> str:
        if self.batch_id:
            n = self.undoable
            return f"Undo these {n} moves" if n != 1 else "Undo this move"
        return "Undo this change"


def _rel_folder(path: str, root: Path) -> str:
    try:
        rel = Path(path).relative_to(root)
    except ValueError:
        return Path(path).parent.name or str(Path(path).parent)
    parts = [p for p in rel.parent.parts if p not in ("", ".")]
    return " › ".join(parts) if parts else "Downloads"


def _rel_dir(path: str, root: Path) -> list[str]:
    try:
        return [p for p in Path(path).relative_to(root).parts if p not in ("", ".")]
    except ValueError:
        return []


def describe_batch(batch_id: str, moves: list[dict[str, Any]], root: Path) -> RecentChange:
    active = [m for m in moves if m.get("undone_at") is None and str(m.get("status") or "COMPLETED") == "COMPLETED"]
    shown = active or moves
    n = len(moves)
    folders = [m for m in moves if m.get("match_type") == FOLDER_MOVE_TYPE]
    if folders:
        f = folders[0]
        src, dest = _rel_dir(str(f["src_path"]), root), _rel_dir(str(f["dest_path"]), root)
        same_name = src[-1:] == dest[-1:]
        if same_name:
            restore_to, moved_to = " › ".join(src[:-1]) or "Downloads", " › ".join(dest[:-1]) or "Downloads"
        else:  # it has another name now, so both places are shown with the folder's name
            restore_to, moved_to = " › ".join(src) or "Downloads", " › ".join(dest) or "Downloads"
        renamed = bool(src and dest) and not same_name and src[:-1] == dest[:-1]
        title = f"Renamed {f['filename']} to {dest[-1]}" if renamed else f"Moved {f['filename']} to {moved_to}"
        subtitle = "Folder renamed" if renamed else "Folder moved"
        rows = [RestoreRow(str(f["filename"]), restore_to, int(f["id"]), moved_to)]
        return RecentChange(batch_id, title, subtitle, rows, batch_id=batch_id, undoable=len(active))
    if n == 1 and str(moves[0].get("note") or "") == NOTE_KEPT_BOTH:
        m = moves[0]
        title = str(Path(str(m["dest_path"])).name)
        subtitle = "Kept both versions"
    else:
        dests = {"\\".join(_rel_dir(str(m["dest_path"]), root)[:-1]) for m in moves}
        tops = {d.split("\\")[0] for d in dests if d}
        # "into Desk Lamp" when everything went into one project or folder.
        common = ""
        if len(dests) == 1:
            common = next(iter(dests)).split("\\")[-1]
        elif len(tops) == 1:
            parts_list = [d.split("\\") for d in dests]
            prefix = []
            for bits in zip(*parts_list, strict=False):
                if len(set(b.lower() for b in bits)) == 1:
                    prefix.append(bits[0])
                else:
                    break
            common = prefix[-1] if prefix else next(iter(tops))
        noun = f"{n} file{'s' if n != 1 else ''}"
        if n == 1:
            title = str(moves[0]["filename"])
            subtitle = f"Moved into {common or 'Downloads'}"
        else:
            title = common or (f"{len(tops)} folders" if len(tops) > 1 else "Downloads")
            subtitle = f"Moved {noun}"
        if any(str(m.get("note") or "") == NOTE_KEPT_BOTH for m in moves) and n > 1:
            subtitle += " · kept both versions of a same-named file"
    if batch_id.startswith("claude-"):
        subtitle += " · by Claude"
    rows = [
        RestoreRow(
            str(m["filename"]),
            _rel_folder(str(m["src_path"]), root),
            int(m["id"]),
            _rel_folder(str(m.get("dest_path") or ""), root) if m.get("dest_path") else "",
        )
        for m in shown
    ]
    return RecentChange(
        batch_id, title, subtitle, rows, batch_id=batch_id, undoable=len(active)
    )


def headline(change: RecentChange) -> str:
    """The big line above the Undo preview, like "Moved 2 files into Desk Lamp"."""
    if change.op_id and not change.batch_id:
        return change.title
    if change.subtitle.startswith("Moved ") and change.subtitle[6:7].isdigit():
        moved = change.subtitle.removesuffix(" · by Claude")
        tail = " (by Claude)" if moved != change.subtitle else ""
        return f"{moved} into {change.title}{tail}"
    if change.subtitle == "Kept both versions":
        return f"Kept both versions of {change.title}"
    if change.subtitle in ("Folder moved", "Folder renamed"):
        return change.title
    # Only the first letter goes small: a folder called PDF keeps its name.
    return f"{change.title}: {change.subtitle[:1].lower()}{change.subtitle[1:]}"


def moved_sentence(moves: list[Any], root: Path) -> str:
    """'Moved 9 files into 4 folders' or 'Moved 1 file into Documents', for the note after a sort."""
    tops: list[str] = []
    for m in moves:
        dest = m.get("dest_path") if isinstance(m, dict) else getattr(m, "dest_path", "")
        rule = str(m.get("matched_rule") or "") if isinstance(m, dict) else ""
        place = rule.removeprefix("Other place: ") if rule.startswith("Other place: ") else ""
        top = f"{place} (outside Downloads)" if place else (_rel_dir(str(dest or ""), root)[:-1] or ["Downloads"])[0]
        if top.lower() not in {t.lower() for t in tops}:
            tops.append(top)
    n = len(moves)
    noun = f"{n} file{'s' if n != 1 else ''}"
    where = tops[0] if len(tops) == 1 else f"{len(tops)} folders"
    return f"Moved {noun} into {where}"


def slicer_wait_sentence(waiting: dict[str, int] | None) -> str:
    """Why files stayed put because an open slicer lists them as recent, or "".

    A slicer would say a moved project is missing, so those files wait until it
    closes. The note names the slicer and what to do, so a Tidy that moved fewer
    files than expected never reads as "nothing needed moving"."""
    waiting = {name: n for name, n in (waiting or {}).items() if n > 0}
    if not waiting:
        return ""
    n = sum(waiting.values())
    names = list(waiting)
    apps = names[0] if len(names) == 1 else ", ".join(names[:-1]) + f" and {names[-1]}"
    noun = f"{n} file{'s' if n != 1 else ''}"
    verb = "is" if len(names) == 1 else "are"
    them = "them" if n != 1 else "it"
    lists = "its recent list" if len(names) == 1 else "their recent lists"
    return f"{noun} stayed in Downloads because {apps} {verb} open with {them} in {lists}. Close {apps} and tidy again."


def project_files_sentence(kept: dict[str, int] | None) -> str:
    """Why files stayed put because Premiere Pro or After Effects projects use them, or ""."""
    from download_sorter.adobe_projects import describe

    kept = {project: n for project, n in (kept or {}).items() if n > 0}
    if not kept:
        return ""
    n = sum(kept.values())
    who = describe(next(iter(kept))) if len(kept) == 1 else f"{len(kept)} Adobe projects"
    them = "them" if n != 1 else "it"
    return f"{n} file{'s' if n != 1 else ''} stayed because {who} use{'s' if len(kept) == 1 else ''} {them}."


def stayed_sentence(res: dict[str, Any]) -> str:
    """Why a sort left files where they are: an open slicer, Adobe projects that use them, or files that are busy."""
    busy = int(res.get("skipped_busy") or 0)
    notes = (
        slicer_wait_sentence(res.get("waiting_for_slicer")),
        project_files_sentence(res.get("kept_for_projects")),
        f"{busy} file{'s' if busy != 1 else ''} could not move yet: still being saved, or open in another program." if busy else "",
        "Sorting is paused, so nothing moved." if res.get("paused") else "",
    )
    return " ".join(note for note in notes if note)


def still_in_old_folder_sentence(files: list[str]) -> str:
    """What a folder that was renamed or moved left behind, and what to do."""
    n = len(files)
    first = Path(files[0])
    what = f"“{first.name}” is" if n == 1 else f"{n} files are"
    them = "it" if n == 1 else "them"
    return (
        f"{what} still in the old “{first.parent.name}” folder, open in another program. "
        f"Close {them}, then move {them} over, or press Undo in Activity."
    )


def moved_on_sentence(paths: list[str]) -> str:
    """Why an Undo left files alone: a newer move took them somewhere else. "" when there are none."""
    n = len(paths)
    if not n:
        return ""
    name = f"“{PureWindowsPath(paths[0]).name}” was" if n == 1 else f"{n} files were"
    return f"{name} moved again since. Undo that newer move first."


def left_behind_sentence(results: list[dict[str, Any]]) -> str:
    """What these Undo results could not put back, and why, or ""."""
    def every(key: str) -> list[str]:
        return [str(p) for res in results for p in res.get(key) or []]

    stuck = len(every("locked_files")) + len(every("blocked"))
    parts = [moved_on_sentence(every("moved_on")), unplugged_sentence(every("unreachable"))]
    if stuck:
        parts.insert(0, f"{stuck} could not go back yet (open in another program, or the old place is taken).")
    return " ".join(p for p in parts if p)


def unplugged_sentence(paths: list[str]) -> str:
    """Why an Undo is waiting: the drives (or shares) these files are on, and what to do, or ""."""
    if not paths:
        return ""
    drives: list[str] = []
    for path in paths:
        drive = PureWindowsPath(path).drive
        if drive and drive.lower() not in {d.lower() for d in drives}:
            drives.append(drive)
    n = len(paths)
    several = len(drives) > 1
    named = (", ".join(drives[:-1]) + f" and {drives[-1]}") if several else "".join(drives)
    where = "on drives that aren't connected" if several else "on a drive that isn't connected"
    return (
        f"{n} file{'s are' if n != 1 else ' is'} {where}{f' ({named})' if named else ''}. "
        f"{'Connect them' if several else 'Plug it in'}, then undo again from Activity."
    )


def not_recycled_sentence(n: int) -> str:
    """What happened to files Windows would not recycle, or ""."""
    if n <= 0:
        return ""
    stayed = f"{n} files stayed where they are" if n != 1 else "1 file stayed where it is"
    return f"{stayed}: Windows could not move {'them' if n != 1 else 'it'} to the Recycle Bin."


def day_label(when: float, now: float | None = None) -> str:
    """'Today', 'Yesterday', 'Monday' within a week, else 'Nov 30' (or 'Nov 30, 2025')."""
    import datetime as _dt

    if not when:
        return "Earlier"
    day = _dt.datetime.fromtimestamp(when).date()
    today = _dt.datetime.fromtimestamp(now if now is not None else _dt.datetime.now().timestamp()).date()
    gap = (today - day).days
    if gap <= 0:
        return "Today"
    if gap == 1:
        return "Yesterday"
    if gap < 7:
        return day.strftime("%A")
    label = f"{day.strftime('%b')} {day.day}"
    return label if day.year == today.year else f"{label}, {day.year}"


def time_label(when: float) -> str:
    """'3:42 PM'."""
    import datetime as _dt

    if not when:
        return ""
    t = _dt.datetime.fromtimestamp(when)
    return f"{t.hour % 12 or 12}:{t.minute:02d} {'AM' if t.hour < 12 else 'PM'}"


__all__ = [
    "RecentChange",
    "RestoreRow",
    "day_label",
    "describe_batch",
    "headline",
    "moved_sentence",
    "not_recycled_sentence",
    "time_label",
    "unplugged_sentence",
]
