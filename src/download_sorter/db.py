"""Single WAL-mode SQLite store for move history, batches, and undo state."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
import logging
import os
from pathlib import Path
import re
import sqlite3
import threading
import time
from typing import Any

_SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;

CREATE TABLE IF NOT EXISTS moves (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id TEXT NOT NULL,
    filename TEXT NOT NULL,
    src_path TEXT NOT NULL,
    dest_path TEXT NOT NULL,
    reason TEXT NOT NULL,
    matched_rule TEXT NOT NULL,
    match_type TEXT NOT NULL,
    source_url TEXT NOT NULL DEFAULT '',
    size_bytes INTEGER NOT NULL DEFAULT 0,
    is_duplicate INTEGER NOT NULL DEFAULT 0,
    moved_at REAL NOT NULL,
    undone_at REAL,
    status TEXT NOT NULL DEFAULT 'COMPLETED'
);

CREATE INDEX IF NOT EXISTS idx_moves_batch ON moves(batch_id);
CREATE INDEX IF NOT EXISTS idx_moves_active ON moves(undone_at, moved_at DESC);

CREATE TABLE IF NOT EXISTS file_hashes (
    path TEXT PRIMARY KEY,
    size_bytes INTEGER NOT NULL,
    mtime_ns INTEGER NOT NULL,
    sparse_hash TEXT NOT NULL,
    full_hash TEXT,
    updated_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_file_hashes_size_sparse ON file_hashes(size_bytes, sparse_hash);

-- Folders a move had to make because they were not there yet. Undo removes one
-- again once it is empty, so putting files back also puts the folder tree back.
CREATE TABLE IF NOT EXISTS made_folders (
    path_key TEXT PRIMARY KEY,
    path TEXT NOT NULL,
    move_id INTEGER NOT NULL,
    made_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS undo_holds (
    path TEXT PRIMARY KEY,
    file_id TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    mtime_ns INTEGER NOT NULL,
    held_at REAL NOT NULL,
    birth_ns INTEGER NOT NULL DEFAULT 0
);
"""


def _birth_ns(st: os.stat_result) -> int:
    """When the file was made, or 0 where the system doesn't say.

    Windows keeps this time when a program saves by writing a new file and giving it
    the old one's name, as Word does.
    """
    made = getattr(st, "st_birthtime_ns", None)
    if made is None and os.name == "nt":
        made = st.st_ctime_ns
    return int(made or 0)


# Hidden folder that holds partial copies while a cross-volume move or a ZIP
# extraction is in progress (``<folder>\\.staging\\<id>\\``).
STAGING_DIR_NAME = ".staging"
# Names the app gives the folders in there: "xvol-1a2b3c4d" for a copy to another drive,
# "<batch>-1a2b3c4d" or "unzip-1a2b3c4d" for an unzip. Other tools use a ".staging" folder
# too, so anything with another name belongs to someone else and is never touched.
_OWN_STAGING_RE = re.compile(r"(?:xvol|unzip|[a-z]+-[0-9a-f]{8})-[0-9a-f]{8}")


def is_own_staging_dir(path: Path) -> bool:
    """True for a folder in ``.staging`` that Download Sorter made itself."""
    return _OWN_STAGING_RE.fullmatch(path.name) is not None and path.is_dir() and not path.is_symlink()


def _remove_staged_copies(dest: Path) -> int:
    """Delete partial copies of ``dest`` left in ``dest.parent/.staging`` by a crash.

    Only folders the app made itself are looked in (``is_own_staging_dir``), and the
    move the copy belonged to never finished.
    """
    staging_root = dest.parent / STAGING_DIR_NAME
    if not staging_root.is_dir():
        return 0
    removed = 0
    try:
        batch_dirs = [d for d in staging_root.iterdir() if is_own_staging_dir(d)]
    except OSError:
        return 0
    for batch_dir in batch_dirs:
        staged = batch_dir / dest.name
        try:
            if staged.is_file():
                staged.unlink()
                removed += 1
            if not any(batch_dir.iterdir()):
                batch_dir.rmdir()
        except OSError as exc:
            logging.warning("Could not remove staged copy %s: %s", staged, exc)
    try:
        if not any(staging_root.iterdir()):
            staging_root.rmdir()
    except OSError:
        pass
    return removed


# Move lifecycle. A row is written as PENDING before the file is touched and
# becomes COMPLETED once the file is at its destination, so a crash between the
# two never leaves a moved file without history. ROLLED_BACK rows are moves that
# never happened; ORPHANED rows are moves whose sorted file was later deleted.
STATUS_PENDING = "PENDING"
STATUS_COMPLETED = "COMPLETED"
STATUS_ROLLED_BACK = "ROLLED_BACK"
STATUS_ORPHANED = "ORPHANED"

# A whole folder moved in one step (a project put away in Done, say). Its row's
# paths are folders, not files.
FOLDER_MOVE_TYPE = "folder"
# The file landed under a new name because another file already had its name.
# Written only once the file is at that new name and the row is COMPLETED.
NOTE_KEPT_BOTH = "kept_both"

_COMPARE_CHUNK = 1024 * 1024


def _is_leftover_copy(src: Path, dest: Path) -> bool:
    """True when ``dest`` is the whole copy an interrupted move made of ``src``.

    A copy to another drive is finished in ``.staging`` and only then put at ``dest``
    in one step, so a shorter or empty file found there is never ours: it is someone
    else's and stays. Our copy also has the original's date (FAT drives keep it to
    2 seconds).
    """
    try:
        a_st, b_st = src.stat(), dest.stat()
        if a_st.st_size != b_st.st_size or abs(a_st.st_mtime - b_st.st_mtime) > 2.0:
            return False
        with open(src, "rb") as fs, open(dest, "rb") as fd:
            while True:
                a, b = fs.read(_COMPARE_CHUNK), fd.read(_COMPARE_CHUNK)
                if a != b:
                    return False
                if not a:
                    return True
    except OSError:
        return False


def _same_inode(a: Path, b: Path) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


class StateDB:
    """Thread-safe SQLite repository for all Download Sorter state."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=5.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        # synchronous resets to FULL on every new connection, so it has to be set
        # here and not only when the schema is created. Re-asserting WAL is a no-op.
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA synchronous = NORMAL;")
        return conn

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        if self._conn is None:
            self._conn = self._connect()
        yield self._conn

    @contextmanager
    def _on_disk_before_going_on(self, conn: sqlite3.Connection) -> Iterator[None]:
        """Have what is saved inside reach the disk at once, not a while later.

        For the note that a file is about to move: after a power cut that note must be
        there, or the move can't be undone. The rest can wait, which keeps Tidy quick.
        """
        conn.execute("PRAGMA synchronous = FULL;")
        try:
            yield
        finally:
            conn.execute("PRAGMA synchronous = NORMAL;")

    def _init_schema(self) -> None:
        with self._lock, self._connection() as conn:
            conn.executescript(_SCHEMA_SQL)
            columns = {str(row["name"]) for row in conn.execute("PRAGMA table_info(moves)")}
            if "status" not in columns:
                # A state.db from before two-phase journaling: every row is a finished move.
                conn.execute("ALTER TABLE moves ADD COLUMN status TEXT NOT NULL DEFAULT 'COMPLETED'")
            if "note" not in columns:
                conn.execute("ALTER TABLE moves ADD COLUMN note TEXT NOT NULL DEFAULT ''")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_moves_status ON moves(status)")
            # Windows treats names that differ only in letter case as one file.
            conn.execute("CREATE INDEX IF NOT EXISTS idx_moves_dest ON moves(dest_path COLLATE NOCASE)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_moves_src ON moves(src_path COLLATE NOCASE)")
            hold_columns = {str(row["name"]) for row in conn.execute("PRAGMA table_info(undo_holds)")}
            if "birth_ns" not in hold_columns:
                conn.execute("ALTER TABLE undo_holds ADD COLUMN birth_ns INTEGER NOT NULL DEFAULT 0")
            conn.commit()

    def record_move(
        self,
        *,
        batch_id: str,
        filename: str,
        src_path: str | Path,
        dest_path: str | Path,
        reason: str,
        matched_rule: str,
        match_type: str,
        source_url: str = "",
        size_bytes: int = 0,
        is_duplicate: bool = False,
        moved_at: float | None = None,
        status: str = STATUS_COMPLETED,
    ) -> int:
        ts = time.time() if moved_at is None else float(moved_at)
        with self._lock, self._connection() as conn, self._on_disk_before_going_on(conn):
            cur = conn.execute(
                """
                INSERT INTO moves (
                    batch_id, filename, src_path, dest_path,
                    reason, matched_rule, match_type, source_url,
                    size_bytes, is_duplicate, moved_at, undone_at, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?)
                """,
                (
                    batch_id,
                    filename,
                    str(src_path),
                    str(dest_path),
                    reason,
                    matched_rule,
                    match_type,
                    source_url,
                    int(size_bytes),
                    1 if is_duplicate else 0,
                    ts,
                    str(status),
                ),
            )
            conn.commit()
            assert cur.lastrowid is not None
            return int(cur.lastrowid)

    # ------------------------------------------------------------------
    # Two-phase move journal
    # ------------------------------------------------------------------
    def record_move_intent(
        self,
        *,
        batch_id: str,
        filename: str,
        src_path: str | Path,
        dest_path: str | Path,
        reason: str,
        matched_rule: str,
        match_type: str,
        source_url: str = "",
        size_bytes: int = 0,
        is_duplicate: bool = False,
        moved_at: float | None = None,
    ) -> int:
        """Phase 1: journal a move as PENDING before the file is touched."""
        return self.record_move(
            batch_id=batch_id,
            filename=filename,
            src_path=src_path,
            dest_path=dest_path,
            reason=reason,
            matched_rule=matched_rule,
            match_type=match_type,
            source_url=source_url,
            size_bytes=size_bytes,
            is_duplicate=is_duplicate,
            moved_at=moved_at,
            status=STATUS_PENDING,
        )

    def complete_move_intent(self, move_id: int, final_dest: str | Path, *, note: str | None = None) -> None:
        """Phase 2: the file is at ``final_dest``; the move is now part of history."""
        with self._lock, self._connection() as conn:
            if note is None:
                conn.execute(
                    "UPDATE moves SET dest_path = ?, status = ? WHERE id = ?",
                    (str(final_dest), STATUS_COMPLETED, int(move_id)),
                )
            else:
                conn.execute(
                    "UPDATE moves SET dest_path = ?, status = ?, note = ? WHERE id = ?",
                    (str(final_dest), STATUS_COMPLETED, str(note), int(move_id)),
                )
            conn.commit()

    def update_move_intent_dest(
        self,
        move_id: int,
        dest_path: str | Path,
        *,
        reason: str | None = None,
        match_type: str | None = None,
        is_duplicate: bool | None = None,
    ) -> None:
        """A PENDING move found its name taken: journal the next name before trying it."""
        sets = ["dest_path = ?"]
        args: list[Any] = [str(dest_path)]
        if reason is not None:
            sets.append("reason = ?")
            args.append(str(reason))
        if match_type is not None:
            sets.append("match_type = ?")
            args.append(str(match_type))
        if is_duplicate is not None:
            sets.append("is_duplicate = ?")
            args.append(1 if is_duplicate else 0)
        with self._lock, self._connection() as conn, self._on_disk_before_going_on(conn):
            conn.execute(
                f"UPDATE moves SET {', '.join(sets)} WHERE id = ? AND status = ?",
                [*args, int(move_id), STATUS_PENDING],
            )
            conn.commit()

    def dest_claimed_by_other(self, dest_path: str | Path, move_id: int) -> bool:
        """True when another live move row names ``dest_path`` as where its file is."""
        with self._lock, self._connection() as conn:
            row = conn.execute(
                """
                SELECT 1 FROM moves
                WHERE dest_path = ? AND id != ? AND undone_at IS NULL
                  AND status IN ('COMPLETED', 'PENDING')
                LIMIT 1
                """,
                (str(dest_path), int(move_id)),
            ).fetchone()
            return row is not None

    def moves_to(self, dest_path: str | Path) -> list[dict[str, Any]]:
        """Every move of a file to ``dest_path`` that was not undone, newest first, finished or not."""
        with self._lock, self._connection() as conn:
            rows = conn.execute(
                "SELECT * FROM moves WHERE dest_path = ? COLLATE NOCASE AND undone_at IS NULL ORDER BY id DESC",
                (str(dest_path),),
            ).fetchall()
            return [dict(r) for r in rows if r["match_type"] != FOLDER_MOVE_TYPE]

    def ever_moved_into(self, folder: str | Path) -> bool:
        """True when a move put a file somewhere inside ``folder``, undone or not."""
        inside = str(folder).rstrip("\\/") + os.sep
        with self._lock, self._connection() as conn:
            row = conn.execute(
                "SELECT 1 FROM moves WHERE dest_path >= ? COLLATE NOCASE AND dest_path < ? COLLATE NOCASE LIMIT 1",
                (inside, inside + "\U0010ffff"),
            ).fetchone()
            return row is not None

    def newer_claim(self, path: str | Path, move_id: int) -> bool:
        """True when a later move put its own file at ``path``, so what is there isn't this move's file."""
        with self._lock, self._connection() as conn:
            row = conn.execute(
                """
                SELECT 1 FROM moves
                WHERE dest_path = ? COLLATE NOCASE AND id > ? AND undone_at IS NULL AND status = ?
                LIMIT 1
                """,
                (str(path), int(move_id), STATUS_COMPLETED),
            ).fetchone()
            return row is not None

    def moved_on_to(self, path: str | Path, move_id: int) -> str:
        """Where the file a move put at ``path`` is now, when later moves took it further, or ""."""
        here, last = str(path), int(move_id)
        with self._lock, self._connection() as conn:
            while True:
                row = conn.execute(
                    """
                    SELECT id, dest_path FROM moves
                    WHERE src_path = ? COLLATE NOCASE AND id > ? AND undone_at IS NULL AND status = ? AND match_type != ?
                    ORDER BY id LIMIT 1
                    """,
                    (here, last, STATUS_COMPLETED, FOLDER_MOVE_TYPE),
                ).fetchone()
                if row is None:
                    return "" if last == int(move_id) else here
                here, last = str(row["dest_path"]), int(row["id"])

    def rollback_move_intent(self, move_id: int) -> None:
        """The move did not happen; keep the row for diagnosis but out of history."""
        with self._lock, self._connection() as conn:
            conn.execute(
                "UPDATE moves SET status = ? WHERE id = ? AND status = ?",
                (STATUS_ROLLED_BACK, int(move_id), STATUS_PENDING),
            )
            conn.commit()

    def list_pending_moves(self) -> list[dict[str, Any]]:
        with self._lock, self._connection() as conn:
            rows = conn.execute(
                "SELECT * FROM moves WHERE status = ? ORDER BY id", (STATUS_PENDING,)
            ).fetchall()
            return [dict(r) for r in rows]

    def reconcile_incomplete_moves(self) -> dict[str, int]:
        """Settle PENDING rows left by a crash, by looking at what is on disk.

        - neither present, but a whole copy waits in ``.staging``: the power went before the
          last step reached the disk, so that copy is the file -> put in place, COMPLETED
        - source gone, destination present: the move finished -> COMPLETED
        - source present, destination absent: it never started -> ROLLED_BACK
        - both present: the copy arrived but the original was not removed yet; the copy
          goes, but only when it is the same file down to its date -> ROLLED_BACK
        - neither present: nothing left to restore -> ROLLED_BACK, unless a drive isn't
          connected: then it is looked at again next time
        """
        from download_sorter import fs_ops

        summary = {"completed": 0, "rolled_back": 0, "partials_removed": 0}
        for rec in self.list_pending_moves():
            move_id = int(rec["id"])
            src = Path(str(rec["src_path"]))
            dest = Path(str(rec["dest_path"]))
            src_exists = os.path.lexists(src)
            dest_exists = os.path.lexists(dest)
            if src_exists:
                summary["partials_removed"] += _remove_staged_copies(dest)
            elif not dest_exists:
                if fs_ops.drive_is_missing(src) or fs_ops.drive_is_missing(dest):
                    continue
                if fs_ops.finish_staged_copy(dest, int(rec.get("size_bytes") or 0)):
                    self.complete_move_intent(move_id, dest)
                    summary["completed"] += 1
                    continue
            if dest_exists and not src_exists:
                self.complete_move_intent(move_id, dest)
                summary["completed"] += 1
                continue
            if src_exists and dest_exists:
                if str(rec.get("match_type") or "") == FOLDER_MOVE_TYPE or os.path.isdir(dest):
                    logging.warning("Interrupted folder move of %s: %s exists, left untouched", src, dest)
                elif _same_inode(src, dest):
                    # The new name was linked but the old one not yet removed: one file, two names.
                    try:
                        dest.unlink()
                    except OSError as exc:
                        logging.warning("Could not remove second name %s: %s", dest, exc)
                elif self.dest_claimed_by_other(dest, move_id):
                    # Another move put its own file at this name; never touch it.
                    logging.warning("Interrupted move of %s: %s belongs to another move, left untouched", src, dest)
                elif _is_leftover_copy(src, dest):
                    try:
                        dest.unlink()
                        summary["partials_removed"] += 1
                    except OSError as exc:
                        logging.warning("Could not remove the copy %s: %s", dest, exc)
                else:
                    logging.warning(
                        "Interrupted move of %s: %s holds a different file, left untouched", src, dest
                    )
            self.rollback_move_intent(move_id)
            summary["rolled_back"] += 1
        if summary["completed"] or summary["rolled_back"]:
            logging.info("Reconciled interrupted moves: %s", summary)
        return summary

    # ------------------------------------------------------------------
    # WAL hygiene
    # ------------------------------------------------------------------
    def checkpoint(self, truncate: bool = False) -> None:
        """Fold the write-ahead log into state.db (PASSIVE never blocks writers)."""
        mode = "TRUNCATE" if truncate else "PASSIVE"
        try:
            with self._lock, self._connection() as conn:
                conn.execute(f"PRAGMA wal_checkpoint({mode});").fetchall()
        except sqlite3.Error as exc:
            logging.debug("WAL checkpoint (%s) skipped: %s", mode, exc)

    def close(self) -> None:
        """Shutdown hygiene: empty the WAL file, refresh planner stats, and release connection.

        The persistent handle is reopened lazily if the store is queried again afterwards.
        """
        with self._lock:
            conn = self._conn
            try:
                if conn is None and self.db_path.exists():
                    conn = self._connect()
                if conn is not None:
                    conn.execute("PRAGMA wal_checkpoint(TRUNCATE);").fetchall()
                    conn.execute("PRAGMA optimize;").fetchall()
            except sqlite3.Error as exc:
                logging.debug("StateDB close hygiene skipped: %s", exc)
            finally:
                if conn is not None:
                    try:
                        conn.close()
                    except sqlite3.Error:
                        pass
                self._conn = None

    # ------------------------------------------------------------------
    # History queries (only COMPLETED moves are history)
    # ------------------------------------------------------------------
    def list_active_moves(self, limit: int = 200) -> list[dict[str, Any]]:
        with self._lock, self._connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM moves
                WHERE undone_at IS NULL AND status = 'COMPLETED'
                ORDER BY moved_at DESC, id DESC
                LIMIT ?
                """,
                (int(limit),),
            ).fetchall()
            return [dict(r) for r in rows]

    def search_sorted_files(self, text: str, limit: int = 40) -> list[dict[str, Any]]:
        """Finished, not undone file moves whose name has every word of ``text``, newest first.

        Folder moves are left out. The caller checks which files are still there.
        """
        words = [w for w in str(text or "").lower().split() if w][:6]
        if not words:
            return []
        where = " AND ".join("lower(filename) LIKE ? ESCAPE '\\'" for _ in words)
        args: list[Any] = []
        for w in words:
            esc = w.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            args.append(f"%{esc}%")
        args.append(int(limit))
        with self._lock, self._connection() as conn:
            rows = conn.execute(
                f"""
                SELECT filename, dest_path, source_url, moved_at FROM moves
                WHERE undone_at IS NULL AND status = 'COMPLETED' AND match_type != ? AND {where}
                ORDER BY moved_at DESC, id DESC
                LIMIT ?
                """,
                (FOLDER_MOVE_TYPE, *args),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_batch_moves(self, batch_id: str | None = None) -> list[dict[str, Any]]:
        with self._lock, self._connection() as conn:
            target_batch = batch_id
            if not target_batch:
                latest = conn.execute(
                    """
                    SELECT batch_id FROM moves
                    WHERE undone_at IS NULL AND status = 'COMPLETED'
                    ORDER BY moved_at DESC, id DESC
                    LIMIT 1
                    """
                ).fetchone()
                if not latest:
                    return []
                target_batch = str(latest["batch_id"])
            rows = conn.execute(
                """
                SELECT * FROM moves
                WHERE batch_id = ? AND undone_at IS NULL AND status = 'COMPLETED'
                ORDER BY id DESC
                """,
                (target_batch,),
            ).fetchall()
            return [dict(r) for r in rows]

    def recent_batch_moves(self, limit: int = 20) -> list[tuple[str, list[dict[str, Any]]]]:
        """The newest ``limit`` batches of history, each with all its moves (undone ones too)."""
        with self._lock, self._connection() as conn:
            ids = [
                str(r["batch_id"])
                for r in conn.execute(
                    """
                    SELECT batch_id FROM moves
                    WHERE status IN ('COMPLETED', 'ORPHANED')
                    GROUP BY batch_id
                    ORDER BY MAX(moved_at) DESC, MAX(id) DESC
                    LIMIT ?
                    """,
                    (int(limit),),
                ).fetchall()
            ]
            out: list[tuple[str, list[dict[str, Any]]]] = []
            for bid in ids:
                rows = conn.execute(
                    "SELECT * FROM moves WHERE batch_id = ? AND status IN ('COMPLETED', 'ORPHANED') ORDER BY id",
                    (bid,),
                ).fetchall()
                out.append((bid, [dict(r) for r in rows]))
            return out

    def get_move(self, move_id: int) -> dict[str, Any] | None:
        with self._lock, self._connection() as conn:
            row = conn.execute("SELECT * FROM moves WHERE id = ?", (int(move_id),)).fetchone()
            return dict(row) if row else None

    def rewrite_dest_paths(self, moved: dict[str, str]) -> int:
        """Point history rows at the new place of exactly these files (old path -> new path)."""
        new_by_key = {os.path.normcase(old): new for old, new in moved.items()}
        changed = 0
        with self._lock, self._connection() as conn:
            for table, column, key in (("moves", "dest_path", "id"), ("file_hashes", "path", "path")):
                for row in conn.execute(f"SELECT {key} AS k, {column} AS p FROM {table}").fetchall():
                    new = new_by_key.get(os.path.normcase(str(row["p"])))
                    if new is None:
                        continue
                    conn.execute(f"UPDATE OR REPLACE {table} SET {column} = ? WHERE {key} = ?", (new, row["k"]))
                    changed += table == "moves"
            conn.commit()
        return changed

    def rewrite_dest_prefix(self, old_prefix: str, new_prefix: str, *, exclude_id: int | None = None) -> int:
        """Point history rows whose destination is under ``old_prefix`` at ``new_prefix``.

        The remembered fingerprints of the files inside follow too, so a later copy of
        one of them is still recognised. Returns how many history rows changed.
        """
        old_prefix = str(old_prefix).rstrip("\\/")
        new_prefix = str(new_prefix).rstrip("\\/")
        changed = 0
        with self._lock, self._connection() as conn:
            hashed = [str(r["path"]) for r in conn.execute("SELECT path FROM file_hashes").fetchall()]
            conn.executemany(
                "UPDATE OR REPLACE file_hashes SET path = ? WHERE path = ?",
                [
                    (new_prefix + path[len(old_prefix) :], path)
                    for path in hashed
                    if path.startswith((old_prefix + "\\", old_prefix + "/"))
                ],
            )
            rows = conn.execute("SELECT id, dest_path FROM moves").fetchall()
            for row in rows:
                if exclude_id is not None and int(row["id"]) == int(exclude_id):
                    continue
                dest = str(row["dest_path"])
                if dest == old_prefix or dest.startswith((old_prefix + "\\", old_prefix + "/")):
                    conn.execute(
                        "UPDATE moves SET dest_path = ? WHERE id = ?",
                        (new_prefix + dest[len(old_prefix) :], int(row["id"])),
                    )
                    changed += 1
            # Folders made inside a folder that moved are now at its new place.
            for row in conn.execute("SELECT path_key, path, move_id, made_at FROM made_folders").fetchall():
                path = str(row["path"])
                if path == old_prefix or path.startswith((old_prefix + "\\", old_prefix + "/")):
                    moved = new_prefix + path[len(old_prefix) :]
                    conn.execute("DELETE FROM made_folders WHERE path_key = ?", (str(row["path_key"]),))
                    conn.execute(
                        "INSERT OR REPLACE INTO made_folders (path_key, path, move_id, made_at) VALUES (?, ?, ?, ?)",
                        (os.path.normcase(moved), moved, int(row["move_id"]), float(row["made_at"])),
                    )
            conn.commit()
        return changed

    def record_made_folders(self, move_id: int, folders: list[Path]) -> None:
        """Remember folders that move ``move_id`` made (they did not exist before it)."""
        if not folders:
            return
        now = time.time()
        with self._lock, self._connection() as conn:
            conn.executemany(
                "INSERT OR REPLACE INTO made_folders (path_key, path, move_id, made_at) VALUES (?, ?, ?, ?)",
                [(os.path.normcase(str(f)), str(f), int(move_id), now) for f in folders],
            )
            conn.commit()

    def is_made_folder(self, path: Path) -> bool:
        """True when a move made ``path`` and nothing has removed it since."""
        with self._lock, self._connection() as conn:
            row = conn.execute(
                "SELECT 1 FROM made_folders WHERE path_key = ?", (os.path.normcase(str(path)),)
            ).fetchone()
        return row is not None

    def forget_made_folder(self, path: Path) -> None:
        with self._lock, self._connection() as conn:
            conn.execute("DELETE FROM made_folders WHERE path_key = ?", (os.path.normcase(str(path)),))
            conn.commit()

    def hold_undone(self, path: Path, st: os.stat_result) -> None:
        """Remember a file Undo is putting back at ``path``, so Auto-Sort leaves it there.

        Written before the file moves: the watcher sees it the moment it lands.
        """
        self.hold_undone_files([(path, st)])

    def hold_undone_files(self, files: list[tuple[Path, os.stat_result]]) -> None:
        """``hold_undone`` for every file of a folder that Undo puts back in one step."""
        with self._lock, self._connection() as conn:
            self._write_holds(conn, files)
            conn.commit()

    @staticmethod
    def _write_holds(conn: sqlite3.Connection, files: list[tuple[Path, os.stat_result]]) -> None:
        now = time.time()
        conn.executemany(
            "INSERT OR REPLACE INTO undo_holds (path, file_id, size_bytes, mtime_ns, held_at, birth_ns)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            [
                (os.path.normcase(str(p)), str(st.st_ino), int(st.st_size), int(st.st_mtime_ns), now, _birth_ns(st))
                for p, st in files
            ],
        )

    def is_undo_held(self, path: Path) -> bool:
        """True while the file at ``path`` is one that was left there on purpose.

        It is the same file when its file id matches (it may have been edited since),
        its size and time do (Undo copied it from another drive), or it was made at the
        same moment (a program saved it by replacing it). A held file that got a new name
        in the same folder stays held. A different file that took the name later is not,
        and clears the old entry.
        """
        key = os.path.normcase(str(path))
        with self._lock, self._connection() as conn:
            row = conn.execute("SELECT * FROM undo_holds WHERE path = ?", (key,)).fetchone()
            try:
                st = os.stat(path)
            except OSError:
                return False
            if row is None:
                if not self._renamed_from_held(conn, key, st):
                    return False
                self._write_holds(conn, [(path, st)])
                conn.commit()
                return True
            looks = (int(st.st_size), int(st.st_mtime_ns))
            unchanged = looks == (int(row["size_bytes"]), int(row["mtime_ns"]))
            same_file = bool(st.st_ino) and str(st.st_ino) == str(row["file_id"])
            if unchanged and same_file:
                return True
            if unchanged or same_file or self._saved_by_replacing(path, st, row):
                self._write_holds(conn, [(path, st)])  # edited since: know it by how it is now
                conn.commit()
                return True
            conn.execute("DELETE FROM undo_holds WHERE path = ?", (key,))
            conn.commit()
            return False

    @staticmethod
    def _saved_by_replacing(path: Path, st: os.stat_result, row: sqlite3.Row) -> bool:
        """True when a program saved the held file by putting a new one in its place.

        Windows also gives the old creation time to any file that takes a name within
        seconds of it being freed. So when the held file itself is still in the folder
        under another name, this one is something else.
        """
        if not _birth_ns(st) or _birth_ns(st) != int(row["birth_ns"]):
            return False
        try:
            for entry in os.scandir(path.parent):
                if entry.name.lower().endswith(".tmp") or not entry.is_file(follow_symlinks=False):
                    continue  # the program's own copy of the old file, about to go
                if str(os.stat(entry.path).st_ino) == str(row["file_id"]):
                    return False
        except OSError:
            return False
        return True

    def forget_undo_hold(self, path: Path) -> None:
        """The name now belongs to a new download, so it is sorted like any other."""
        with self._lock, self._connection() as conn:
            conn.execute("DELETE FROM undo_holds WHERE path = ?", (os.path.normcase(str(path)),))
            conn.commit()

    @staticmethod
    def _renamed_from_held(conn: sqlite3.Connection, key: str, st: os.stat_result) -> bool:
        """True when the file now called ``key`` was held under another name in the same folder."""
        if not st.st_ino:
            return False
        rows = conn.execute(
            "SELECT path FROM undo_holds WHERE file_id = ? AND size_bytes = ? AND mtime_ns = ?",
            (str(st.st_ino), int(st.st_size), int(st.st_mtime_ns)),
        ).fetchall()
        folder = os.path.dirname(key)

        def _freed(old: str) -> bool:
            try:
                return os.stat(old).st_ino != st.st_ino  # another file has the old name already
            except OSError:
                return True

        return any(os.path.dirname(str(r["path"])) == folder and _freed(str(r["path"])) for r in rows)

    def prune_undo_holds(self) -> int:
        """Forget holds whose file is gone, unless its whole folder is (a drive not plugged in).

        A file renamed while the app was closed keeps its hold under the new name.
        """
        with self._lock, self._connection() as conn:
            rows = conn.execute("SELECT path FROM undo_holds").fetchall()
            missing = [
                (str(r["path"]),)
                for r in rows
                if not os.path.lexists(str(r["path"])) and os.path.isdir(os.path.dirname(str(r["path"])))
            ]
            for folder in {os.path.dirname(path) for (path,) in missing}:
                try:
                    here = [Path(e.path) for e in os.scandir(folder) if e.is_file(follow_symlinks=False)]
                except OSError:
                    continue
                for path in here:
                    try:
                        st = os.stat(path)
                    except OSError:
                        continue
                    if self._renamed_from_held(conn, os.path.normcase(str(path)), st):
                        self._write_holds(conn, [(path, st)])
            if missing:
                conn.executemany("DELETE FROM undo_holds WHERE path = ?", missing)
                conn.commit()
            return len(missing)

    def mark_undone(self, move_ids: list[int]) -> None:
        if not move_ids:
            return
        now = time.time()
        placeholders = ",".join("?" for _ in move_ids)
        with self._lock, self._connection() as conn:
            conn.execute(
                f"UPDATE moves SET undone_at = ? WHERE id IN ({placeholders})",
                [now, *[int(i) for i in move_ids]],
            )
            conn.commit()

    def mark_orphaned(self, move_ids: list[int]) -> None:
        """The sorted file no longer exists: retire the move so undo stops offering it."""
        if not move_ids:
            return
        now = time.time()
        placeholders = ",".join("?" for _ in move_ids)
        with self._lock, self._connection() as conn:
            conn.execute(
                f"UPDATE moves SET undone_at = ?, status = ? WHERE id IN ({placeholders})",
                [now, STATUS_ORPHANED, *[int(i) for i in move_ids]],
            )
            conn.commit()

    def mark_orphaned_by_dest(self, dest_paths: list[str]) -> int:
        """Retire active COMPLETED move rows matching deleted ``dest_path`` entries."""
        cleaned = [str(p) for p in dest_paths if p]
        if not cleaned:
            return 0
        now = time.time()
        placeholders = ",".join("?" for _ in cleaned)
        with self._lock, self._connection() as conn:
            cur = conn.execute(
                f"""
                UPDATE moves
                SET undone_at = ?, status = ?
                WHERE undone_at IS NULL AND status = 'COMPLETED' AND dest_path IN ({placeholders})
                """,
                [now, STATUS_ORPHANED, *cleaned],
            )
            conn.commit()
            return int(cur.rowcount or 0)

    def stats(self) -> dict[str, Any]:
        with self._lock, self._connection() as conn:
            row = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_moves,
                    SUM(CASE WHEN undone_at IS NULL THEN 1 ELSE 0 END) AS active_moves,
                    SUM(CASE WHEN undone_at IS NOT NULL THEN 1 ELSE 0 END) AS undone_moves
                FROM moves
                WHERE status IN ('COMPLETED', 'ORPHANED')
                """
            ).fetchone()
            last = conn.execute(
                """
                SELECT batch_id, moved_at FROM moves
                WHERE undone_at IS NULL AND status = 'COMPLETED'
                ORDER BY moved_at DESC, id DESC
                LIMIT 1
                """
            ).fetchone()
            return {
                "total_moves": int(row["total_moves"] or 0),
                "active_moves": int(row["active_moves"] or 0),
                "undone_moves": int(row["undone_moves"] or 0),
                "last_batch_id": str(last["batch_id"]) if last else "",
                "last_moved_at": float(last["moved_at"]) if last else None,
            }

    # ------------------------------------------------------------------
    # Sparse-hash duplicate index (shares state.db, no second database)
    # ------------------------------------------------------------------
    def record_file_hash(
        self,
        path: str | Path,
        *,
        size_bytes: int,
        mtime_ns: int,
        sparse_hash: str,
        full_hash: str | None = None,
    ) -> None:
        norm = str(Path(path).resolve())
        now = time.time()
        with self._lock, self._connection() as conn:
            conn.execute(
                """
                INSERT INTO file_hashes (path, size_bytes, mtime_ns, sparse_hash, full_hash, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(path) DO UPDATE SET
                    size_bytes = excluded.size_bytes,
                    mtime_ns = excluded.mtime_ns,
                    sparse_hash = excluded.sparse_hash,
                    full_hash = COALESCE(excluded.full_hash, file_hashes.full_hash),
                    updated_at = excluded.updated_at
                """,
                (norm, int(size_bytes), int(mtime_ns), str(sparse_hash), full_hash, now),
            )
            conn.commit()

    def remove_file_hash(self, path: str | Path) -> None:
        norm = str(Path(path).resolve())
        with self._lock, self._connection() as conn:
            conn.execute("DELETE FROM file_hashes WHERE path = ?", (norm,))
            conn.commit()

    def find_hash_candidates(
        self,
        size_bytes: int,
        *,
        exclude_path: str | Path | None = None,
    ) -> list[dict[str, Any]]:
        excl = str(Path(exclude_path).resolve()) if exclude_path is not None else ""
        with self._lock, self._connection() as conn:
            rows = conn.execute(
                """
                SELECT path, size_bytes, mtime_ns, sparse_hash, full_hash, updated_at
                FROM file_hashes
                WHERE size_bytes = ? AND path != ?
                """,
                (int(size_bytes), excl),
            ).fetchall()
            return [dict(r) for r in rows]

    def prune_missing_hashes(self) -> int:
        with self._lock, self._connection() as conn:
            rows = conn.execute("SELECT path FROM file_hashes").fetchall()
            missing = [str(r["path"]) for r in rows if not Path(str(r["path"])).exists()]
            if missing:
                conn.executemany("DELETE FROM file_hashes WHERE path = ?", [(p,) for p in missing])
                conn.commit()
            return len(missing)
