"""A list of file moves worked out ahead of time, shown to the person, then run as approved.

The New folder preview and the move that follows it use the same plan, so what
the person approved is exactly what runs: nothing is added afterwards, and each
entry is checked again right before it moves. A file that has gone, changed or
been replaced since the preview is skipped and reported.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path

from download_sorter.router import RouteDecision

# Reasons a file is left where it is for now. They are shown as written.
HOLD_STILL_SAVING = "Still being saved"
HOLD_OPEN = "Open in another program"


def hold_waiting_for(app: str) -> str:
    return f"Waiting for {app} to close"


def hold_used_by(project: str) -> str:
    return f"Used by {project}"


def hold_kept_days(days: int) -> str:
    return f"Kept in Downloads for {days} day{'s' if days != 1 else ''} for your slicer"


@dataclass(frozen=True)
class FileStamp:
    """What a file looked like when it was planned: same name, same file, same contents."""

    size: int
    mtime_ns: int
    device: int
    inode: int

    @classmethod
    def of(cls, path: Path) -> FileStamp | None:
        try:
            st = os.stat(path, follow_symlinks=False)
        except OSError:
            return None
        return cls(int(st.st_size), int(st.st_mtime_ns), int(st.st_dev), int(st.st_ino))


@dataclass
class PlannedMove:
    """One file and where it goes. ``hold`` says why it stays put for now (empty: it moves)."""

    src: str
    from_folder: str  # folder it sits in, relative to Downloads ("" for the top)
    decision: RouteDecision
    stamp: FileStamp | None
    source_url: str = ""
    hold: str = ""

    @property
    def filename(self) -> str:
        return Path(self.src).name

    @property
    def dest_folder(self) -> str:
        """Folder it goes to, relative to Downloads, with backslashes."""
        rel = self.decision.relative_dest
        if rel is None:
            return ""
        return rel_folder(rel)

    @property
    def dest_name(self) -> str:
        rel = self.decision.relative_dest
        return Path(rel).name if rel is not None else self.filename


@dataclass
class MovePlan:
    """Files to move into ``folders`` (and the ones held back), worked out at one moment."""

    root: str
    folders: list[str] = field(default_factory=list)
    moves: list[PlannedMove] = field(default_factory=list)
    held: list[PlannedMove] = field(default_factory=list)
    # Set by whoever built the plan, so a late result for old input can be dropped.
    token: int = 0

    @property
    def count(self) -> int:
        return len(self.moves)

    def is_empty(self) -> bool:
        return not self.moves and not self.held

    def merged(self, other: MovePlan) -> MovePlan:
        seen = {m.src.lower() for m in self.moves} | {m.src.lower() for m in self.held}
        out = MovePlan(
            root=self.root or other.root,
            folders=[*self.folders, *[f for f in other.folders if f not in self.folders]],
            moves=list(self.moves),
            held=list(self.held),
            token=self.token,
        )
        for m in other.moves:
            if m.src.lower() not in seen:
                out.moves.append(m)
                seen.add(m.src.lower())
        for m in other.held:
            if m.src.lower() not in seen:
                out.held.append(m)
                seen.add(m.src.lower())
        return out


def rel_folder(rel_dest: object) -> str:
    """The folder of a relative destination, with backslashes, on any system."""
    parts = str(rel_dest).replace("/", "\\").split("\\")[:-1]
    return "\\".join(p for p in parts if p not in ("", "."))


def crumb(rel: str, *, top: str = "Downloads") -> str:
    parts = [p for p in str(rel or "").replace("/", "\\").split("\\") if p]
    return " › ".join(parts) if parts else top


__all__ = [
    "FileStamp",
    "HOLD_OPEN",
    "HOLD_STILL_SAVING",
    "MovePlan",
    "PlannedMove",
    "crumb",
    "hold_kept_days",
    "hold_used_by",
    "hold_waiting_for",
]
