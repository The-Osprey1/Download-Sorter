"""The latest folder edits that moved files, kept in the data folder (Qt-free).

Undo of a folder edit puts back its settings and its files together. The Folders screen
knows its own edits while the app is open; this file lets Undo do the same after a
restart, instead of moving the files back while the new settings stay.
"""

from __future__ import annotations

from collections.abc import Iterable
import json
import logging
import os
from pathlib import Path
from typing import Any

from download_sorter.config import Config

FILE_NAME = "folder_edits.json"
KEEP = 10

OPEN_THE_APP = (
    "The last change was made on the Folders screen, so its settings have to go back too. "
    "Open Download Sorter and press Undo there."
)


def _plain(edit: Any) -> dict[str, Any]:
    return {
        "op_id": edit.op_id,
        "message": edit.message,
        "before": edit.before.to_dict(),
        "after": (edit.after or edit.before).to_dict(),
        "batches": list(edit.batches),
        "created_at": edit.created_at,
        "restores": sorted(edit.restores),
    }


def save(data_dir: Path, edits: Iterable[Any]) -> None:
    """Keep the newest edits that changed settings and moved files. Never raises: Undo still works until the app closes."""
    path = data_dir / FILE_NAME
    keep = [e for e in edits if e.batches and e.settings and not e.undone and not e.pending]
    keep = sorted(keep, key=lambda e: e.created_at)[-KEEP:]
    try:
        if not keep:
            path.unlink(missing_ok=True)
            return
        data_dir.mkdir(parents=True, exist_ok=True)
        fresh = path.with_suffix(".new")
        fresh.write_text(json.dumps([_plain(e) for e in keep], ensure_ascii=False), encoding="utf-8")
        os.replace(fresh, path)
    except OSError:
        logging.warning("Could not keep the folder edits for Undo", exc_info=True)


def _read(data_dir: Path) -> list[dict[str, Any]]:
    try:
        rows = json.loads((data_dir / FILE_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []


def load(data_dir: Path) -> list[dict[str, Any]]:
    """The kept edits, oldest first, with ``before`` and ``after`` as settings again."""
    out: list[dict[str, Any]] = []
    for row in _read(data_dir):
        try:
            out.append(
                {
                    "op_id": str(row["op_id"]),
                    "message": str(row["message"]),
                    "before": Config.from_dict(row["before"]),
                    "after": Config.from_dict(row["after"]),
                    "batches": [str(b) for b in row["batches"]],
                    "created_at": float(row["created_at"]),
                    "restores": {str(r) for r in row["restores"]},
                }
            )
        except Exception:  # noqa: BLE001 - one unreadable edit only loses its own Undo of the settings
            logging.warning("Skipped a folder edit that could not be read", exc_info=True)
    return out


def owns_batch(data_dir: Path, batch_id: str) -> bool:
    """True when these moves belong to a folder edit, so undoing only the files would be half an undo."""
    return bool(batch_id) and any(batch_id in (row.get("batches") or []) for row in _read(data_dir))
