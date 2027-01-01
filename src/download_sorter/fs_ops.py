"""Safe atomic file moves, duplicate isolation, lock checks, and SQLite-backed undo."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import datetime
import errno
import functools
import hashlib
import logging
import os
from pathlib import Path
import re
import shutil
import stat
import struct
import sys
import time
from typing import Any
import uuid

from download_sorter.db import FOLDER_MOVE_TYPE, NOTE_KEPT_BOTH, STAGING_DIR_NAME, StateDB, is_own_staging_dir
from download_sorter.dest import is_under_watch_root, steady_resolve
from download_sorter.router import RouteDecision

# Exact copies wait here until the user decides. Before 4.0.0-beta.2 the folder
# was called "_Duplicates"; ``migrate_duplicates_folder`` renames it once.
DUPLICATES_DIR = "Duplicates"
LEGACY_DUPLICATES_DIR = "_Duplicates"


def migrate_duplicates_folder(watch_root: Path, db: StateDB | None = None) -> int:
    """Move ``_Duplicates`` to ``Duplicates`` inside ``watch_root``. Returns files moved.

    Nothing is deleted. When both folders exist, files are moved across one by one
    and a file whose name is already taken is left where it is. The history follows
    exactly the files that moved, so Undo never picks up another file with that name.
    With ``db``, a ``_Duplicates`` folder the app never put a file in is the person's own
    and keeps its name.
    """
    old = watch_root / LEGACY_DUPLICATES_DIR
    new = watch_root / DUPLICATES_DIR
    moved_files: dict[str, str] = {}
    whole = False
    try:
        if not old.is_dir() or (db is not None and not db.ever_moved_into(old)):
            return 0
        moved = 0
        if not new.exists():
            old.rename(new)
            whole = True
            moved = sum(1 for p in new.rglob("*") if p.is_file())
        else:
            for fp in sorted(old.rglob("*")):
                if not fp.is_file():
                    continue
                target = new / fp.relative_to(old)
                try:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    _commit_no_clobber(fp, target)
                except OSError as exc:  # the name is taken, or the file is open: it stays
                    logging.info("Left %s in the old duplicates folder: %s", fp.name, exc)
                    continue
                moved_files[str(fp)] = str(target)
                moved += 1
            for d in sorted((p for p in old.rglob("*") if p.is_dir()), key=lambda p: len(p.parts), reverse=True):
                try:
                    d.rmdir()
                except OSError:
                    pass
            try:
                old.rmdir()
            except OSError:
                pass
    except OSError as exc:
        logging.warning("Could not rename %s to %s: %s", old, new, exc)
        moved = len(moved_files)
    if db is not None:
        try:
            if whole:
                db.rewrite_dest_prefix(str(old), str(new))
            elif moved_files:
                db.rewrite_dest_paths(moved_files)
        except Exception:  # noqa: BLE001 - history repair must never stop the app starting
            logging.exception("Could not update move history after renaming the duplicates folder")
    return moved

ProgressCallback = Callable[[int, int, str], None]

_CHUNK_BYTES = 1024 * 1024

# Tiered duplicate check: files above the threshold are compared by a head + tail
# sample first, so two different multi-gigabyte files of equal size are told apart
# without reading either one in full.
_SAMPLE_BYTES = 64 * 1024
_SAMPLE_THRESHOLD_BYTES = 256 * 1024

# Cloud-sync placeholders (OneDrive Files On-Demand, iCloud): reading their content
# makes Windows download the whole file.
FILE_ATTRIBUTE_OFFLINE = 0x00001000
FILE_ATTRIBUTE_PINNED = 0x00080000
FILE_ATTRIBUTE_UNPINNED = 0x00100000
FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS = 0x00400000
_CLOUD_PLACEHOLDER_MASK = (
    FILE_ATTRIBUTE_OFFLINE
    | FILE_ATTRIBUTE_UNPINNED
    | FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS
)
SPARSE_DEDUP_MIN_BYTES = 1024

# Slicers read a .3mf into memory and close the file, so a lock check cannot tell
# that the user is still working on it. A running slicer is the only signal.
SLICER_PROCESS_NAMES: frozenset[str] = frozenset(
    {
        "bambu-studio.exe",
        "bambustudio.exe",
        "orca-slicer.exe",
        "orcaslicer.exe",
        "prusaslicer.exe",
        "cura.exe",
    }
)
_TH32CS_SNAPPROCESS = 0x00000002

# ERROR_SHARING_VIOLATION, ERROR_LOCK_VIOLATION: the file is open in another program.
_LOCK_WINERRORS = (32, 33)


def is_file_locked(path: Path) -> bool:
    """Return True if another process holds an incompatible lock on ``path``."""
    if not path.exists() or not path.is_file():
        return False
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        # Explicit prototypes: without them ctypes returns the handle as a 32-bit
        # int, which never equals INVALID_HANDLE_VALUE on 64-bit Windows, so a
        # sharing violation went unnoticed and every file looked unlocked.
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateFileW.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.LPVOID,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.HANDLE,
        ]
        kernel32.CreateFileW.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        ctypes.set_last_error(0)
        handle = kernel32.CreateFileW(
            str(path),
            0x80000000,  # GENERIC_READ
            0,           # exclusive share check (non-destructive)
            None,
            3,           # OPEN_EXISTING
            0x80,        # FILE_ATTRIBUTE_NORMAL
            None,
        )
        if handle is None or handle == wintypes.HANDLE(-1).value:
            return ctypes.get_last_error() in _LOCK_WINERRORS
        kernel32.CloseHandle(handle)
        return False
    return False


def is_file_settled(path: Path, settle_seconds: float, now: float | None = None) -> bool:
    """Return True once ``path`` has been untouched for at least ``settle_seconds``."""
    if settle_seconds <= 0:
        return True
    try:
        st = path.stat()
    except OSError:
        return False
    cur = time.time() if now is None else float(now)
    newest_ts = max(st.st_mtime, st.st_ctime)
    return (cur - newest_ts) >= float(settle_seconds)


def is_cloud_placeholder(path: Path) -> bool:
    """Return True when ``path`` is a cloud-only file whose content is not on disk.

    Only the attributes are read (which never triggers a download).
    """
    try:
        attrs = int(getattr(os.stat(path), "st_file_attributes", 0) or 0)
    except OSError:
        return False
    if attrs & FILE_ATTRIBUTE_PINNED:
        return False
    return bool(attrs & _CLOUD_PLACEHOLDER_MASK)


def _iter_process_names() -> Iterator[str]:
    """Yield the lower-cased image name of every running process (Win32 snapshot).

    One ``CreateToolhelp32Snapshot`` call, well under a millisecond; no subprocess.
    """
    if sys.platform != "win32":
        return
    import ctypes
    from ctypes import wintypes

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    # A private handle to kernel32, so the prototypes set here do not change how
    # other modules call the shared ``ctypes.windll.kernel32`` functions.
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.Process32FirstW.restype = wintypes.BOOL
    kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.Process32NextW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    snapshot = kernel32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
    if snapshot is None or snapshot == wintypes.HANDLE(-1).value:
        return
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        more = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            yield entry.szExeFile.lower()
            more = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snapshot)


def is_slicer_running(process_names: set[str] | None = None) -> bool:
    """Return True while a 3D slicer (Bambu Studio, OrcaSlicer, PrusaSlicer, Cura) is open."""
    wanted = (
        SLICER_PROCESS_NAMES
        if process_names is None
        else {str(name).lower() for name in process_names}
    )
    if not wanted:
        return False
    try:
        return any(name in wanted for name in _iter_process_names())
    except Exception as exc:  # never let a process scan break sorting
        logging.debug("Slicer process scan failed: %s", exc)
        return False


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while chunk := fh.read(_CHUNK_BYTES):
            h.update(chunk)
    return h.hexdigest()


def compute_sparse_hash(path: Path, size: int | None = None) -> str:
    """Size-gated 3-point SHA-256 (head / mid / tail 64 KB + size)."""
    sz = path.stat().st_size if size is None else int(size)
    h = hashlib.sha256()
    h.update(struct.pack("<Q", sz))
    with open(path, "rb") as fh:
        if sz <= 3 * _SAMPLE_BYTES:
            while chunk := fh.read(_SAMPLE_BYTES):
                h.update(chunk)
        else:
            # Head 64 KB
            h.update(fh.read(_SAMPLE_BYTES))
            # Mid 64 KB
            fh.seek((sz - _SAMPLE_BYTES) // 2)
            h.update(fh.read(_SAMPLE_BYTES))
            # Tail 64 KB
            fh.seek(sz - _SAMPLE_BYTES)
            h.update(fh.read(_SAMPLE_BYTES))
    return h.hexdigest()


def _sample_sha256(path: Path, size: int) -> str:
    """SHA-256 of the first and last 64 KB of ``path``."""
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        h.update(fh.read(_SAMPLE_BYTES))
        fh.seek(max(0, size - _SAMPLE_BYTES))
        h.update(fh.read(_SAMPLE_BYTES))
    return h.hexdigest()


def _hide_dir_win32(path: Path) -> None:
    if sys.platform != "win32":
        return
    try:
        import ctypes

        FILE_ATTRIBUTE_HIDDEN = 0x2
        attrs = ctypes.windll.kernel32.GetFileAttributesW(str(path))
        if attrs != 0xFFFFFFFF:
            ctypes.windll.kernel32.SetFileAttributesW(str(path), attrs | FILE_ATTRIBUTE_HIDDEN)
    except Exception:
        pass


def _remove_dir_if_empty(path: Path) -> None:
    try:
        if path.is_dir() and not any(path.iterdir()):
            path.rmdir()
    except OSError:
        pass


def _missing_folders(folder: Path, roots: tuple[Path, ...]) -> list[Path]:
    """Folders from inside one of ``roots`` down to ``folder`` that do not exist yet, top first.

    A move will make these. Nothing outside ``roots`` (and never a root itself)
    is listed, so Undo can only ever remove folders inside the folder it sorted.
    """
    missing: list[Path] = []
    cur = Path(folder)
    for _ in range(64):  # a sane depth; paths are never this deep
        if os.path.lexists(cur):
            break
        if not any(cur != r and is_under_watch_root(cur, r) for r in roots):
            return []
        missing.append(cur)
        if cur.parent == cur:
            break
        cur = cur.parent
    return list(reversed(missing))


def _is_link_or_junction(path: Path) -> bool:
    try:
        if path.is_symlink():
            return True
        is_junction = getattr(path, "is_junction", None)
        return bool(is_junction()) if is_junction is not None else False
    except OSError:
        return True


def remove_made_folders(db: StateDB, places: list[Path]) -> list[str]:
    """Remove folders a move made, now that Undo has emptied them. Returns what went.

    For each place a file was put back from, walk up its folders: a folder goes
    only when a move made it (it was not there before), it is truly empty, and
    it is a plain folder (not a link). The first folder that fails stops the walk,
    so a folder the person had, or one with anything inside, always stays.
    """
    removed: list[str] = []
    seen: set[str] = set()
    # Deepest first, so a parent is looked at after its emptied child is gone.
    for start in sorted({Path(p) for p in places}, key=lambda p: len(p.parts), reverse=True):
        cur = start
        while True:
            key = os.path.normcase(str(cur))
            if key in seen:
                break
            seen.add(key)
            if not db.is_made_folder(cur):
                break
            if not os.path.lexists(cur):
                db.forget_made_folder(cur)  # already gone (the person removed it)
                cur = cur.parent
                continue
            if _is_link_or_junction(cur) or not cur.is_dir():
                break
            try:
                os.rmdir(cur)  # fails on anything not empty, which is the point
            except OSError:
                break
            db.forget_made_folder(cur)
            removed.append(str(cur))
            cur = cur.parent
    return removed


def staging_dir_for(base_dir: Path, batch_id: str) -> Path:
    """Create and return ``<base_dir>\\.staging\\<batch_id>``."""
    staging_root = Path(base_dir) / STAGING_DIR_NAME
    staging_root.mkdir(parents=True, exist_ok=True)
    _hide_dir_win32(staging_root)
    batch_dir = staging_root / (batch_id or uuid.uuid4().hex[:8])
    batch_dir.mkdir(parents=True, exist_ok=True)
    return batch_dir


def finish_staged_copy(dest: Path, size: int) -> bool:
    """Put the copy of ``dest`` that waits in ``.staging`` in its place. True when it is there now.

    For a move between drives whose original is gone: the original only ever goes after
    the whole copy was in place, so after a power cut a copy still in ``.staging`` can be
    the only one. One of another size was not finished, and stays where it is.
    """
    staging_root = dest.parent / STAGING_DIR_NAME
    try:
        copies = [d / dest.name for d in staging_root.iterdir() if is_own_staging_dir(d)]
        whole = [c for c in copies if c.is_file() and c.stat().st_size == size]
    except OSError:
        return False
    for copy in whole:
        try:
            _commit_no_clobber(copy, dest)
        except OSError as exc:
            logging.warning("Could not put %s back in place: %s", copy, exc)
            return False
        logging.info("Finished an interrupted move: %s", dest)
        _remove_dir_if_empty(copy.parent)
        _remove_dir_if_empty(staging_root)
        return True
    return False


def _is_only_copy(staged: Path, final: Path, db: StateDB | None) -> bool:
    """True when ``staged`` may be all that is left of the file that was on its way to ``final``."""
    if db is None or not staged.parent.name.startswith("xvol-") or os.path.lexists(final):
        return False
    moves = db.moves_to(final)
    return bool(moves) and not os.path.lexists(str(moves[0]["src_path"]))


def cleanup_orphaned_staging(
    watch_root: Path, max_age_seconds: float = 300.0, db: StateDB | None = None
) -> list[Path]:
    """Remove folders the app left in ``.staging`` once they are older than ``max_age_seconds``.

    They hold unfinished copies: the originals are still where they were. When the history
    (``db``) knows the move and the original is gone, the copy is put in place instead. A
    folder someone else keeps in a ``.staging`` folder is never touched (``is_own_staging_dir``).
    """
    root = Path(watch_root) / STAGING_DIR_NAME
    if not root.is_dir():
        return []
    now = time.time()
    removed: list[Path] = []
    for entry in root.iterdir():
        if not is_own_staging_dir(entry):
            continue
        try:
            # A big copy can take longer than this: the file being written says it is alive.
            age = now - max(p.stat().st_mtime for p in (entry, *entry.iterdir()))
        except OSError:
            continue
        if age >= max_age_seconds:
            try:
                keep = [p for p in entry.iterdir() if p.is_file() and _is_only_copy(p, root.parent / p.name, db)]
                if keep:
                    for staged in keep:
                        assert db is not None
                        finish_staged_copy(root.parent / staged.name, int(db.moves_to(root.parent / staged.name)[0]["size_bytes"]))
                    continue
                shutil.rmtree(entry)
                removed.append(entry)
            except OSError:
                pass
    _remove_dir_if_empty(root)
    return removed


def find_renamed_duplicate(
    src: Path,
    *,
    db: StateDB,
    watch_root: Path,
    min_bytes: int = SPARSE_DEDUP_MIN_BYTES,
) -> Path | None:
    """Find an identical file under ``watch_root`` even if renamed, via size -> 3-point sparse -> full SHA-256."""
    if is_cloud_placeholder(src):
        return None
    try:
        st = src.stat()
    except OSError:
        return None
    if st.st_size < min_bytes:
        return None

    candidates = db.find_hash_candidates(st.st_size, exclude_path=src)
    if not candidates:
        return None

    src_sparse = compute_sparse_hash(src, size=st.st_size)
    sparse_matches = [c for c in candidates if c["sparse_hash"] == src_sparse]
    if not sparse_matches:
        return None

    src_full: str | None = None
    root_resolved = watch_root.resolve()
    for row in sparse_matches:
        other = Path(str(row["path"]))
        if not other.is_file() or not is_under_watch_root(other, root_resolved):
            db.remove_file_hash(other)
            continue
        if is_cloud_placeholder(other):
            continue
        try:
            other_st = other.stat()
        except OSError:
            continue
        if other_st.st_size != st.st_size:
            db.remove_file_hash(other)
            continue
        if src_full is None:
            src_full = _sha256(src)
        other_full = row.get("full_hash")
        if not other_full or other_st.st_mtime_ns != row["mtime_ns"]:
            other_full = _sha256(other)
            db.record_file_hash(
                other,
                size_bytes=other_st.st_size,
                mtime_ns=other_st.st_mtime_ns,
                sparse_hash=str(row["sparse_hash"]),
                full_hash=other_full,
            )
        if src_full == other_full:
            return other
    return None


def _files_identical(a: Path, b: Path) -> bool:
    """Size check, then a head/tail sample for large files, then full SHA-256.

    A cloud-only placeholder is never read: it is reported as "not identical", which
    only means the incoming file gets a numbered name instead of being quarantined.
    """
    try:
        size = a.stat().st_size
        if size != b.stat().st_size:
            return False
        if is_cloud_placeholder(a) or is_cloud_placeholder(b):
            return False
        if size > _SAMPLE_THRESHOLD_BYTES and _sample_sha256(a, size) != _sample_sha256(b, size):
            return False
        return _sha256(a) == _sha256(b)
    except OSError:
        return False


def files_are_identical(a: Path, b: Path) -> bool:
    """Exact content comparison (tiered: size -> head/tail sample -> full SHA-256)."""
    return _files_identical(a, b)


@functools.lru_cache(maxsize=4096)
def _identical_for_versions(
    a: str, a_size: int, a_mtime_ns: int, b: str, b_size: int, b_mtime_ns: int
) -> bool:
    # Sizes and times are part of the key: a change to either file is a new question.
    return _files_identical(Path(a), Path(b))


def files_are_identical_cached(a: Path, b: Path) -> bool:
    """``files_are_identical``, remembered until either file's size or time changes.

    Used where the same pair is asked about again and again (listing ``Duplicates``
    on every refresh). Anything that acts on the answer should call
    ``files_are_identical`` instead.
    """
    try:
        sa = a.stat()
        sb = b.stat()
    except OSError:
        return False
    if sa.st_size != sb.st_size:
        return False
    return _identical_for_versions(
        str(a), sa.st_size, sa.st_mtime_ns, str(b), sb.st_size, sb.st_mtime_ns
    )


def clear_comparison_cache() -> None:
    _identical_for_versions.cache_clear()


def _next_available_name(target: Path) -> Path:
    if not target.exists():
        return target
    parent = target.parent
    stem = target.stem
    suffix = target.suffix
    counter = 2
    while True:
        cand = parent / f"{stem} ({counter}){suffix}"
        if not cand.exists():
            return cand
        counter += 1


def _restored_name(target: Path) -> Path:
    """A free ``name (Restored).ext`` / ``name (Restored 2).ext`` next to ``target``."""
    parent = target.parent
    stem = target.stem
    suffix = target.suffix
    cand = parent / f"{stem} (Restored){suffix}"
    counter = 2
    while os.path.lexists(cand):
        cand = parent / f"{stem} (Restored {counter}){suffix}"
        counter += 1
    return cand


_BROWSER_COPY_RE = re.compile(r"^(?P<base>.+?)\s*\((?P<num>\d+)\)$")


def strip_browser_copy_suffix(filename: str) -> str:
    """Normalize browser-numbered duplicate names like ``report (1).pdf`` to ``report.pdf``."""
    p = Path(filename)
    stem = p.stem
    while True:
        match = _BROWSER_COPY_RE.match(stem)
        if not match:
            break
        candidate = match.group("base").rstrip()
        if not candidate:
            break
        stem = candidate
    return f"{stem}{p.suffix}" if stem else p.name


def find_existing_counterpart(src: Path, planned_dest: Path) -> Path | None:
    """Return an exact copy of ``src`` in ``planned_dest.parent``, if there is one.

    Looks at the file named like ``planned_dest`` and, for a browser-numbered name
    (``report (1).pdf``), at the plain name (``report.pdf``) too. Only the contents
    decide: another month's ``statement (1).pdf`` or a ``Vacation (2025).jpg`` is its
    own file, and a cloud-only file, which is never read, is never called a copy.
    """
    if planned_dest.exists() and planned_dest.is_file() and files_are_identical(src, planned_dest):
        return planned_dest

    canonical_name = strip_browser_copy_suffix(planned_dest.name)
    if canonical_name.lower() != planned_dest.name.lower():
        canonical_dest = planned_dest.parent / canonical_name
        if canonical_dest.is_file() and files_are_identical(src, canonical_dest):
            return canonical_dest
    return None


def resolve_destination(
    src: Path,
    planned_dest: Path,
    watch_root: Path,
    *,
    counterpart: Path | None = None,
    _counterpart_checked: bool = False,
) -> tuple[Path, bool]:
    """Never overwrite an existing destination.

    If an exact copy already sits at ``planned_dest`` (or, for a browser-numbered name
    like ``report (1).pdf``, at its plain name), quarantine the incoming duplicate to
    ``watch_root/Duplicates/<YYYY-MM>/<name>``.
    Otherwise add `` (2)`` / `` (3)`` numbering.
    """
    if not _counterpart_checked:
        counterpart = find_existing_counterpart(src, planned_dest)
    if counterpart is not None:
        month_dir = datetime.now().strftime("%Y-%m")
        dup_target = watch_root / DUPLICATES_DIR / month_dir / src.name
        return _next_available_name(dup_target), True
    if not planned_dest.exists():
        return planned_dest, False
    return _next_available_name(planned_dest), False


# How many times a commit may find its name taken before giving up. Each try
# picks the next free name, so this only runs out if something keeps racing us.
_MAX_NAME_COLLISIONS = 200

CollisionHandler = Callable[[Path], Path]


def _commit_no_clobber(src: Path, dest: Path) -> None:
    """Put ``src`` at ``dest`` in one step, failing with ``FileExistsError`` if ``dest`` is taken.

    A check for ``dest.exists()`` followed by ``os.replace`` lets two moves pick the
    same free name and the second silently overwrites the first. Here the name is
    claimed by the filesystem itself:

    * Windows: ``os.rename`` (MoveFileExW without REPLACE_EXISTING) refuses to
      replace anything, including a name that differs only in letter case.
    * Elsewhere: a hard link is created at ``dest`` (refused when the name exists),
      then the source name is removed. Where hard links are not possible the name
      is reserved with an exclusive create first.

    A move between drives raises the usual ``OSError`` (``EXDEV`` / WinError 17);
    the caller copies into ``.staging`` on the destination drive and commits that.
    """
    if sys.platform == "win32":
        os.rename(src, dest)
        return
    try:
        os.link(src, dest, follow_symlinks=False)
    except FileExistsError:
        raise
    except OSError as exc:
        if exc.errno == errno.EXDEV:
            raise
        # No hard links here (some network or FAT drives): reserve the name with an
        # exclusive create, then replace only our own empty placeholder.
        fd = os.open(dest, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
        try:
            os.replace(src, dest)
        except BaseException:
            try:
                if os.path.getsize(dest) == 0:
                    os.unlink(dest)
            except OSError:
                pass
            raise
        return
    try:
        os.unlink(src)
    except BaseException:
        # The file now has two names. Drop the new one so the source stays the only copy.
        try:
            os.unlink(dest)
        except OSError:
            pass
        raise


def _is_cross_volume(exc: OSError) -> bool:
    return getattr(exc, "winerror", None) == 17 or getattr(exc, "errno", None) == errno.EXDEV


def _unlink_even_read_only(path: Path) -> None:
    """Remove ``path``. Windows refuses for a read-only file until that mark is taken off."""
    try:
        os.unlink(path)
    except PermissionError:
        mode = os.stat(path).st_mode
        if mode & stat.S_IWRITE:
            raise  # not read-only: something else holds it
        os.chmod(path, mode | stat.S_IWRITE)
        try:
            os.unlink(path)
        except OSError:
            os.chmod(path, mode)
            raise


# ERROR_HANDLE_DISK_FULL, ERROR_DISK_FULL: trying again won't make room.
_DISK_FULL_WINERRORS = (39, 112)

_Stamp = tuple[int, int, int]


def _stamp(path: Path) -> _Stamp:
    """What tells one version of a file from the next: which file it is, its size and its date."""
    st = os.stat(path)
    return st.st_ino, st.st_size, st.st_mtime_ns


def _is_disk_full(exc: OSError) -> bool:
    return exc.errno == errno.ENOSPC or getattr(exc, "winerror", None) in _DISK_FULL_WINERRORS


def _flush_to_disk(path: Path) -> None:
    """Wait until the file is really on the drive, so a power cut can't take it."""
    try:
        fd = os.open(path, os.O_RDWR | getattr(os, "O_BINARY", 0))
    except PermissionError:
        return  # read-only, like its original: Windows only flushes a file opened for writing
    try:
        os.fsync(fd)
    except OSError as exc:
        if exc.errno in (errno.EIO, errno.ENOSPC, errno.EDQUOT):
            raise  # the drive could not take it
        logging.debug("Could not flush %s: %s", path, exc)  # some network drives don't offer this
    finally:
        os.close(fd)


def _copy_whole(src: Path, staged: Path) -> _Stamp:
    """Copy ``src`` to ``staged`` and return what ``src`` was when it was copied.

    Raises, leaving nothing at ``staged``, unless the copy is whole and ``src`` stayed
    the same all along.
    """
    try:
        before = _stamp(src)
        shutil.copy2(str(src), str(staged))
        if staged.stat().st_size != before[1]:
            raise OSError(errno.EIO, "The copy on the other drive came out a different size", str(src))
        _flush_to_disk(staged)
        if _stamp(src) != before:
            raise OSError(errno.EBUSY, "The file was saved again while it was being copied", str(src))
        return before
    except BaseException:
        if os.path.lexists(staged):
            _unlink_even_read_only(staged)
        raise


def _remove_moved_original(src: Path, copy: Path, copied: _Stamp) -> None:
    """Finish a move between drives: the copy is in place, so the original goes.

    ``copied`` is what the original was when it was copied. If someone saved it again
    since, the original is the newer one and stays.

    A virus scanner or a preview may hold the original for a moment. Only its removal
    is tried again, never the copying. When it will not go, the new copy is taken away
    instead: the file stays in one place and the move counts as not done.
    """
    last_err: OSError | None = None
    for attempt in range(1, 5):
        try:
            if _stamp(src) != copied:
                last_err = OSError(errno.EBUSY, "The file was saved again while it was being moved", str(src))
                break
            _unlink_even_read_only(src)
            return
        except FileNotFoundError:
            return
        except OSError as exc:
            last_err = exc
            if attempt < 4:
                time.sleep(0.1 * attempt)
    assert last_err is not None
    try:
        if copied[1] == copy.stat().st_size:
            _unlink_even_read_only(copy)
    except OSError as exc:
        logging.warning("A copy of %s is still at %s: %s", src, copy, exc)
    raise last_err


def _move_with_retries(src: Path, dest: Path, *, on_collision: CollisionHandler | None = None) -> Path:
    """Move ``src`` to ``dest`` without ever replacing another file. Returns where it went.

    When ``dest`` is taken at the moment of the move, ``on_collision(dest)`` names
    the next place to try (and may update the journal first). Without a handler a
    taken name raises ``FileExistsError``. Other errors (a file open in another
    program, say) are retried a few times. A cross-drive move is copied into
    ``.staging`` on the destination drive and that copy is committed the same way,
    but only once it is whole. A copy that failed is thrown away, never used.
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    last_err: OSError | None = None
    collisions = 0
    staged_file: Path | None = None
    stage_dir: Path | None = None
    copied: _Stamp | None = None
    attempt = 0
    try:
        while attempt < 4:
            try:
                if staged_file is None:
                    try:
                        _commit_no_clobber(src, dest)
                        return dest
                    except FileExistsError:
                        raise
                    except OSError as replace_err:
                        if not _is_cross_volume(replace_err):
                            raise
                        # Cross-volume: copy into .staging on the destination drive first.
                        stage_dir = staging_dir_for(dest.parent, f"xvol-{uuid.uuid4().hex[:8]}")
                        copied = _copy_whole(src, stage_dir / dest.name)
                        staged_file = stage_dir / dest.name
                _commit_no_clobber(staged_file, dest)
                staged_file = None
                break
            except FileExistsError:
                collisions += 1
                if on_collision is None or collisions > _MAX_NAME_COLLISIONS:
                    raise
                taken, dest = dest, on_collision(dest)
                dest.parent.mkdir(parents=True, exist_ok=True)
                if staged_file is not None and dest.parent != taken.parent:
                    # Duplicates can be on another drive than the copy: start over from the original.
                    _unlink_even_read_only(staged_file)
                    staged_file = None
                    if stage_dir is not None:
                        _remove_dir_if_empty(stage_dir)
                        _remove_dir_if_empty(stage_dir.parent)
                continue
            except OSError as exc:
                last_err = exc
                if stage_dir is not None and staged_file is None:
                    _remove_dir_if_empty(stage_dir)
                    _remove_dir_if_empty(stage_dir.parent)
                if _is_disk_full(exc):
                    raise
                attempt += 1
                if attempt < 4:
                    time.sleep(0.05 * attempt)
        else:
            assert last_err is not None
            raise last_err
        assert copied is not None  # only a move between drives gets here
        _remove_moved_original(src, dest, copied)
        return dest
    finally:
        if staged_file is not None:
            try:
                if staged_file.exists():
                    _unlink_even_read_only(staged_file)
            except OSError:
                pass
        if stage_dir is not None:
            _remove_dir_if_empty(stage_dir)
            _remove_dir_if_empty(stage_dir.parent)


def move_dir_no_clobber(src: Path, dest: Path) -> None:
    """Move a whole folder in one step. Raises ``FileExistsError`` when ``dest`` exists.

    Empty subfolders come along. Nothing is merged: an existing ``dest`` (even an
    empty one) is never written into. On Windows a folder with a file open in
    another program raises ``PermissionError`` and stays where it was.
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        os.rename(src, dest)
        return
    # POSIX rename would replace an empty folder at ``dest``: claim the name first.
    os.mkdir(dest)
    try:
        os.rename(src, dest)
    except BaseException:
        try:
            os.rmdir(dest)
        except OSError:
            pass
        raise


def sync_slicer_recent_folder(old_dir: Path, new_dir: Path) -> None:
    """``sync_slicer_recent_projects`` for a whole folder that moved in one step."""
    try:
        from download_sorter import slicer_sync

        slicer_sync.note_folder_move(old_dir, new_dir)
    except Exception:  # noqa: BLE001 - must never break a move
        logging.debug("Slicer recent-projects sync skipped", exc_info=True)


def sync_slicer_recent_projects(old_path: Path, new_path: Path) -> bool:
    """Tell Bambu Studio / OrcaSlicer that a file in their recent list has moved.

    See ``slicer_sync``: the change is queued and written while the slicer is closed.
    """
    try:
        from download_sorter import slicer_sync

        return slicer_sync.note_move(old_path, new_path)
    except Exception:  # noqa: BLE001 - must never break a move
        logging.debug("Slicer recent-projects sync skipped", exc_info=True)
        return False


def _record_made_folders(db: StateDB, move_id: int, made: list[Path], landed_in: Path) -> None:
    """Journal the folders this move made: only ones that now hold where it landed."""
    try:
        here = os.path.normcase(str(landed_in))
        kept = [
            f
            for f in made
            if os.path.isdir(f)
            and (here == os.path.normcase(str(f)) or here.startswith(os.path.normcase(str(f)) + os.sep))
        ]
        db.record_made_folders(move_id, kept)
    except Exception:  # noqa: BLE001 - a missed note only means Undo leaves a folder
        logging.debug("Could not note the folders a move made", exc_info=True)


def execute_move(
    src: Path,
    decision: RouteDecision,
    *,
    batch_id: str,
    db: StateDB,
    watch_root: Path,
    settle_seconds: float = 0.0,
    source_url: str = "",
    dest_root: Path | None = None,
    duplicates_root: Path | None = None,
    look_for_renamed: bool = True,
) -> dict[str, Any] | None:
    """Safely move one settled, unlocked file according to ``decision``.

    The move is journaled in two phases: a PENDING row is written before the file
    is touched and becomes COMPLETED once the file is in place, so a crash in
    between can always be reconciled on the next start.

    ``dest_root`` sends the file to a folder outside ``watch_root`` (one of the
    person's other places): ``decision.relative_dest`` is then relative to it. That
    folder must already exist; it is never made. ``duplicates_root`` is the folder
    whose Duplicates folder takes an exact copy (``watch_root`` when not given).
    ``look_for_renamed`` also treats an identical file under another name in that
    folder as a duplicate.
    """
    if decision.action != "move" or decision.relative_dest is None:
        return None
    if not src.exists() or not src.is_file():
        return None
    if is_file_locked(src) or not is_file_settled(src, settle_seconds):
        return None

    size_bytes = src.stat().st_size
    src_resolved = steady_resolve(src)
    if not is_under_watch_root(src_resolved, watch_root):
        # The file (or a junction or link on its path) leads outside the folder this
        # move was allowed to touch: leave it alone.
        logging.warning("Not moving %s: it is outside the watched folder", src)
        return None
    # Settings write folders with backslashes (Windows); split on both so a path
    # means the same folder on any system.
    rel_parts = [p for p in re.split(r"[\\/]", str(decision.relative_dest)) if p not in ("", ".")]
    target_root = watch_root if dest_root is None else Path(dest_root)
    if dest_root is not None and (not target_root.is_dir() or not rel_parts or ".." in rel_parts):
        # Another place must be there already (drive plugged in, OneDrive on).
        logging.info("Not moving %s: %s is not reachable right now", src.name, target_root)
        return None
    try:
        # The folder may be made by another move at this very moment: resolve steadily.
        planned_dest = steady_resolve(target_root.joinpath(*rel_parts))
    except OSError:
        logging.warning("Not moving %s: could not read where it goes", src.name)
        return None
    if not is_under_watch_root(planned_dest, target_root):
        # Last line of defence: settings are cleaned when they load (dest.py), so
        # this only trips on a hand-made decision. Never move a file out of the folder.
        logging.warning("Not moving %s: %s is outside the watched folder", src.name, planned_dest)
        return None
    dup_root = watch_root if duplicates_root is None else Path(duplicates_root)
    if planned_dest == src_resolved or _same_file(src, planned_dest):
        return None  # already where it belongs: never treat a file as a duplicate of itself
    existing_counterpart = find_existing_counterpart(src, planned_dest)
    final_dest, is_dup = resolve_destination(
        src,
        planned_dest,
        dup_root,
        counterpart=existing_counterpart,
        _counterpart_checked=True,
    )
    if not is_dup and look_for_renamed:
        renamed_dup = find_renamed_duplicate(src, db=db, watch_root=dup_root)
        if renamed_dup is not None:
            month_dir = datetime.now().strftime("%Y-%m")
            dup_target = dup_root / DUPLICATES_DIR / month_dir / src.name
            final_dest = _next_available_name(dup_target)
            is_dup = True
            existing_counterpart = renamed_dup
    if final_dest == src_resolved:
        return None
    final_dest = steady_resolve(final_dest.parent) / final_dest.name

    reason = f"Duplicate -> {DUPLICATES_DIR} ({decision.reason})" if is_dup else decision.reason
    move_id = db.record_move_intent(
        batch_id=batch_id,
        filename=src.name,
        src_path=src_resolved,
        dest_path=final_dest,
        reason=reason,
        matched_rule=decision.matched_rule,
        match_type="duplicate" if is_dup else decision.match_type,
        source_url=source_url,
        size_bytes=size_bytes,
        is_duplicate=is_dup,
    )
    state = {"dest": final_dest, "dup": is_dup, "kept_both": (not is_dup) and final_dest.name != planned_dest.name}
    roots = (Path(target_root), Path(dup_root))
    made: list[Path] = _missing_folders(final_dest.parent, roots)

    def _taken(taken: Path) -> Path:
        # Another file claimed this name between planning and the move. Pick the next
        # free name with the usual rules and journal it before trying again, so a
        # crash at any point leaves a PENDING row that names where the file may be.
        nonlocal existing_counterpart
        if not state["dup"] and taken.is_file() and files_are_identical(src_resolved, taken):
            month_dir = datetime.now().strftime("%Y-%m")
            nxt = _next_available_name(dup_root / DUPLICATES_DIR / month_dir / src.name)
            state["dup"] = True
            existing_counterpart = taken
        else:
            nxt = _next_available_name(taken)
            if not state["dup"]:
                state["kept_both"] = True
        nxt = nxt.parent.resolve() / nxt.name
        for folder in _missing_folders(nxt.parent, roots):
            if folder not in made:
                made.append(folder)
        why = f"Duplicate -> {DUPLICATES_DIR} ({decision.reason})" if state["dup"] else decision.reason
        db.update_move_intent_dest(
            move_id,
            nxt,
            reason=why,
            match_type="duplicate" if state["dup"] else decision.match_type,
            is_duplicate=bool(state["dup"]),
        )
        state["dest"] = nxt
        return nxt

    try:
        final_dest = _move_with_retries(src, final_dest, on_collision=_taken)
    except BaseException:
        # Roll back only when the file is provably still at its source; otherwise
        # leave the row PENDING so the next start reconciles it from the disk state.
        cur = Path(state["dest"])
        if os.path.lexists(src_resolved) and not (os.path.lexists(cur) and _same_file(src_resolved, cur)):
            db.rollback_move_intent(move_id)
        raise
    is_dup = bool(state["dup"])
    reason = f"Duplicate -> {DUPLICATES_DIR} ({decision.reason})" if is_dup else decision.reason
    kept_both = bool(state["kept_both"]) and not is_dup
    db.complete_move_intent(move_id, final_dest, note=NOTE_KEPT_BOTH if kept_both else "")
    _record_made_folders(db, move_id, made, final_dest.parent)
    if not is_dup and size_bytes >= SPARSE_DEDUP_MIN_BYTES and not is_cloud_placeholder(final_dest):
        try:
            st_final = final_dest.stat()
            db.record_file_hash(
                final_dest,
                size_bytes=st_final.st_size,
                mtime_ns=st_final.st_mtime_ns,
                sparse_hash=compute_sparse_hash(final_dest, size=st_final.st_size),
            )
        except OSError:
            pass
    # Recent lists hold .3mf projects and the .stl/.step/.obj models opened directly.
    sync_slicer_recent_projects(src_resolved, final_dest)
    return {
        "id": move_id,
        "batch_id": batch_id,
        "filename": src.name,
        "src_path": str(src_resolved),
        "dest_path": str(final_dest),
        "existing_path": str(existing_counterpart.resolve()) if (is_dup and existing_counterpart is not None) else "",
        "reason": reason,
        "matched_rule": decision.matched_rule,
        "is_duplicate": is_dup,
        "kept_both": kept_both,
        "planned_dest": str(planned_dest),
    }


FOLDER_MOVED = "moved"
FOLDER_OCCUPIED = "occupied"
FOLDER_LOCKED = "locked"
FOLDER_MISSING = "missing"
FOLDER_REFUSED = "refused"


def execute_folder_move(
    src_dir: Path,
    dest_dir: Path,
    *,
    batch_id: str,
    db: StateDB,
    watch_root: Path,
    reason: str,
    matched_rule: str = "Project",
) -> dict[str, Any]:
    """Move one whole folder to ``dest_dir`` as a single, journaled, undoable step.

    Unlike a folder merge this never writes into an existing folder: when
    ``dest_dir`` already exists the result is ``occupied`` and nothing moves.
    Empty subfolders move along. A folder with a file open in another program is
    reported as ``locked`` and stays complete where it was. ``missing`` means
    there is no folder on disk to move (a settings-only change). ``file_count`` is
    how many files are inside the folder that moved.
    """
    out: dict[str, Any] = {
        "status": FOLDER_REFUSED,
        "batch_id": "",
        "move_id": 0,
        "src_path": str(src_dir),
        "dest_path": str(dest_dir),
        "locked_file": "",
        "file_count": 0,
    }
    root = watch_root.resolve()
    try:
        src_real = src_dir.resolve()
        dest_real = dest_dir.parent.resolve() / dest_dir.name
    except OSError:
        return out
    if (
        src_real == root
        or not is_under_watch_root(src_real, root)
        or not is_under_watch_root(dest_real, root)
        or is_under_watch_root(dest_real, src_real)
    ):
        return out
    out["src_path"], out["dest_path"] = str(src_real), str(dest_real)
    if not src_real.is_dir():
        out["status"] = FOLDER_MISSING
        return out
    if os.path.lexists(dest_real):
        out["status"] = FOLDER_OCCUPIED
        return out
    for dirpath, _dirs, files in os.walk(src_real):
        out["file_count"] += len(files)
        for fn in files:
            fp = Path(dirpath) / fn
            if is_file_locked(fp):
                out["status"] = FOLDER_LOCKED
                out["locked_file"] = str(fp)
                return out
    made = _missing_folders(dest_real.parent, (root,))
    move_id = db.record_move_intent(
        batch_id=batch_id,
        filename=src_real.name,
        src_path=src_real,
        dest_path=dest_real,
        reason=reason,
        matched_rule=matched_rule,
        match_type=FOLDER_MOVE_TYPE,
    )
    try:
        move_dir_no_clobber(src_real, dest_real)
    except FileExistsError:
        db.rollback_move_intent(move_id)
        out["status"] = FOLDER_OCCUPIED
        return out
    except OSError as exc:
        if os.path.isdir(src_real) and not os.path.lexists(dest_real):
            db.rollback_move_intent(move_id)
        if isinstance(exc, PermissionError) or getattr(exc, "winerror", None) in (*_LOCK_WINERRORS, 5):
            out["status"] = FOLDER_LOCKED
            return out
        raise
    sync_slicer_recent_folder(src_real, dest_real)
    # Earlier moves into this folder now point at its new place, so their Undo still works.
    db.rewrite_dest_prefix(str(src_real), str(dest_real), exclude_id=move_id)
    db.complete_move_intent(move_id, dest_real)
    _record_made_folders(db, move_id, made, dest_real.parent)
    out.update({"status": FOLDER_MOVED, "batch_id": batch_id, "move_id": move_id})
    return out


def _same_file(a: Path, b: Path) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def drive_is_missing(path: Path) -> bool:
    """True when the drive or network share that holds ``path`` is not connected right now."""
    return bool(path.drive) and not os.path.exists(path.anchor)


_RESTORED = "restored"
_LOCKED = "locked"
_MISSING = "missing"
# The drive that holds the file is not connected: nothing moves, Undo stays available.
_UNREACHABLE = "unreachable"
# A later move took the file somewhere else: that one has to be undone first.
_MOVED_ON = "moved_on"
# The original place is taken by another folder: nothing moves, Undo stays available.
_BLOCKED = "blocked"


def _restore_one(record: dict[str, Any], db: StateDB) -> tuple[str, Path | None]:
    """Put one sorted file back. Returns ``(outcome, where_it_went)``.

    Never overwrites: when the original path is occupied by another file, the
    restored one lands beside it as ``name (Restored).ext``.
    """
    src = Path(record["src_path"])
    dest = Path(record["dest_path"])
    if record.get("match_type") == FOLDER_MOVE_TYPE:
        return _restore_folder(record, db)
    move_id = int(record["id"])
    if not dest.is_file() or db.newer_claim(dest, move_id):
        if drive_is_missing(dest):
            return _UNREACHABLE, None
        now_at = db.moved_on_to(dest, move_id)
        if now_at and (os.path.isfile(now_at) or drive_is_missing(Path(now_at))):
            return _MOVED_ON, None
        return _MISSING, None
    if is_file_locked(dest):
        return _LOCKED, None
    target = _restored_name(src) if os.path.lexists(src) else src
    st = os.stat(dest)
    db.hold_undone(target, st)  # before the move, or Auto-Sort could take it straight back

    def _next_name(_taken: Path) -> Path:
        free = _restored_name(src)
        db.hold_undone(free, st)
        return free

    # Never replace a file that reached the original name since the check above.
    target = _move_with_retries(dest, target, on_collision=_next_name)
    sync_slicer_recent_projects(dest, target)
    return _RESTORED, target


def _restore_folder(record: dict[str, Any], db: StateDB) -> tuple[str, Path | None]:
    """Put a whole moved folder back where it was, never into or over another folder."""
    src = Path(record["src_path"])
    dest = Path(record["dest_path"])
    if not dest.is_dir():
        return (_UNREACHABLE if drive_is_missing(dest) else _MISSING), None
    if os.path.lexists(src):
        return _BLOCKED, None
    held: list[tuple[Path, os.stat_result]] = []
    for dirpath, _dirs, files in os.walk(dest):
        back_in = src / Path(dirpath).relative_to(dest)
        for fn in files:
            try:
                held.append((back_in / fn, os.stat(os.path.join(dirpath, fn))))
            except OSError:
                continue
    db.hold_undone_files(held)  # before the move, or Auto-Sort could take them straight back
    try:
        move_dir_no_clobber(dest, src)
    except FileExistsError:
        return _BLOCKED, None
    except PermissionError:
        return _LOCKED, None
    except OSError as exc:
        if getattr(exc, "winerror", None) in (*_LOCK_WINERRORS, 5):
            return _LOCKED, None
        raise
    sync_slicer_recent_folder(dest, src)
    return _RESTORED, src


def _data_dir_of(db: Any) -> Path | None:
    """The settings folder a history database lives in (None when there is no database)."""
    return Path(db.db_path).parent if db is not None and getattr(db, "db_path", None) else None


def _invalidate_recent(paths: list[str], data_dir: Path | None) -> None:
    """Take ``paths`` off the recent files list kept in ``data_dir``.

    The folder is always named: left out, the list of the installed app would be
    changed by a copy that keeps its settings somewhere else (a try-out, a test).
    """
    if not paths or data_dir is None:
        return
    try:
        from download_sorter.quick_switcher import consume_items

        consume_items(paths, data_dir)
    except Exception:
        pass


def _undo_records(
    db: StateDB,
    records: list[dict[str, Any]],
    *,
    on_progress: ProgressCallback | None = None,
) -> dict[str, Any]:
    restored_ids: list[int] = []
    orphaned_ids: list[int] = []
    stale_paths: list[str] = []
    locked_files: list[str] = []
    renamed: list[dict[str, str]] = []
    blocked: list[str] = []
    unreachable: list[str] = []
    moved_on: list[str] = []
    failed_files: list[str] = []
    emptied: list[Path] = []
    failed = 0
    total = len(records)
    for index, rec in enumerate(records, start=1):
        name = str(rec.get("filename") or Path(str(rec.get("dest_path") or "")).name)
        if on_progress is not None:
            on_progress(index - 1, total, name)
        try:
            outcome, target = _restore_one(rec, db)
        except OSError as exc:
            if getattr(exc, "winerror", None) in _LOCK_WINERRORS:
                # Opened by another program between the lock check and the move.
                outcome, target = _LOCKED, None
            else:
                logging.warning("Undo could not restore %s: %s", rec.get("dest_path"), exc)
                failed += 1
                failed_files.append(str(rec.get("dest_path") or ""))
                continue
        if outcome == _RESTORED:
            restored_ids.append(int(rec["id"]))
            stale_paths.append(str(rec["dest_path"]))
            emptied.append(Path(str(rec["dest_path"])).parent)
            if rec.get("match_type") == FOLDER_MOVE_TYPE:
                # Earlier moves into the folder now point at its old place again.
                db.rewrite_dest_prefix(str(rec["dest_path"]), str(rec["src_path"]), exclude_id=int(rec["id"]))
            if target is not None and str(target) != str(rec["src_path"]):
                renamed.append({"original": str(rec["src_path"]), "restored_as": str(target)})
        elif outcome == _LOCKED:
            locked_files.append(str(rec["dest_path"]))
        elif outcome == _BLOCKED:
            blocked.append(str(rec["src_path"]))
        elif outcome == _UNREACHABLE:
            unreachable.append(str(rec["dest_path"]))
        elif outcome == _MOVED_ON:
            moved_on.append(str(rec["dest_path"]))
        else:
            # The sorted file was deleted or moved by the user: nothing to put back.
            orphaned_ids.append(int(rec["id"]))
            stale_paths.append(str(rec["dest_path"]))
    db.mark_undone(restored_ids)
    db.mark_orphaned(orphaned_ids)
    _invalidate_recent(stale_paths, _data_dir_of(db))
    # Folders the sort had to make go too, once they are empty again.
    try:
        removed_folders = remove_made_folders(db, emptied)
    except Exception:  # noqa: BLE001 - leaving an empty folder is always safe
        logging.debug("Could not remove folders a move made", exc_info=True)
        removed_folders = []
    if on_progress is not None and total > 0:
        on_progress(total, total, "Complete")
    return {
        "restored": len(restored_ids),
        "restored_ids": restored_ids,
        "skipped": len(locked_files) + len(orphaned_ids) + failed + len(blocked) + len(unreachable) + len(moved_on),
        "skipped_locked": len(locked_files),
        "locked_files": locked_files,
        "blocked": blocked,
        "unreachable": unreachable,
        "moved_on": moved_on,
        "failed_files": failed_files,
        "orphaned": len(orphaned_ids),
        "restored_renamed": renamed,
        # Moves still waiting to be undone (open in another program, a place taken, a drive
        # that isn't connected, a later move of the same file, or an error): Undo stays available for exactly these.
        "remaining": len(locked_files) + len(blocked) + len(unreachable) + len(moved_on) + failed,
        # Empty folders the sort had made, removed again by this Undo.
        "removed_folders": removed_folders,
    }


def _empty_undo_result() -> dict[str, Any]:
    return {
        "removed_folders": [],
        "restored": 0,
        "skipped": 0,
        "skipped_locked": 0,
        "locked_files": [],
        "orphaned": 0,
        "restored_renamed": [],
        "restored_ids": [],
        "blocked": [],
        "unreachable": [],
        "moved_on": [],
        "failed_files": [],
        "remaining": 0,
        "batch_id": "",
    }


def undo_move(
    db: StateDB,
    move_id: int,
    *,
    on_progress: ProgressCallback | None = None,
) -> dict[str, Any]:
    """Undo a single recorded move by ID."""
    rec = db.get_move(move_id)
    if (
        not rec
        or rec.get("undone_at") is not None
        or str(rec.get("status") or "COMPLETED") != "COMPLETED"
    ):
        return _empty_undo_result()
    res = _undo_records(db, [rec], on_progress=on_progress)
    res["batch_id"] = rec["batch_id"]
    return res


def undo_batch(
    db: StateDB,
    batch_id: str | None = None,
    *,
    on_progress: ProgressCallback | None = None,
) -> dict[str, Any]:
    """Undo every active move in ``batch_id`` (or the latest active batch).

    Files that are open in another program, or on a drive that isn't connected, are
    skipped and stay undoable; files the user already deleted are retired from
    history; nothing is overwritten.
    """
    moves = db.get_batch_moves(batch_id)
    if not moves:
        return _empty_undo_result()
    res = _undo_records(db, moves, on_progress=on_progress)
    res["batch_id"] = str(moves[0]["batch_id"])
    return res


def has_recycle_bin(path: Path) -> bool:
    """False on a drive where Windows deletes at once: network folders, USB sticks and memory cards."""
    import ctypes

    windll = getattr(ctypes, "windll", None)
    if windll is None:
        return True
    drive_fixed = 3
    anchor = path.resolve().anchor
    return not anchor.startswith("\\\\") and windll.kernel32.GetDriveTypeW(anchor) == drive_fixed


def _send_to_recycle_bin_win32(paths: list[str]) -> bool:
    """Move files to the Windows Recycle Bin using native Shell ``SHFileOperationW``."""
    if sys.platform != "win32" or not paths:
        return False
    import ctypes
    from ctypes import wintypes

    class _SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [
            ("hwnd", wintypes.HWND),
            ("wFunc", wintypes.UINT),
            ("pFrom", wintypes.LPCWSTR),
            ("pTo", wintypes.LPCWSTR),
            ("fFlags", wintypes.WORD),
            ("fAnyOperationsAborted", wintypes.BOOL),
            ("hNameMappings", wintypes.LPVOID),
            ("lpszProgressTitle", wintypes.LPCWSTR),
        ]

    fo_delete = 0x0003
    fof_silent = 0x0004
    fof_noconfirmation = 0x0010
    fof_allowundo = 0x0040
    fof_noerrorui = 0x0400
    fof_wantnukewarning = 0x4000  # ask when a file is too big for the bin, or the bin is switched off

    op = _SHFILEOPSTRUCTW()
    op.hwnd = None
    op.wFunc = fo_delete
    op.pFrom = "\0".join(paths) + "\0\0"
    op.pTo = None
    op.fFlags = fof_allowundo | fof_noconfirmation | fof_noerrorui | fof_silent | fof_wantnukewarning

    shell32 = getattr(ctypes, "windll", None)
    if shell32 is None:
        return False
    result = int(shell32.shell32.SHFileOperationW(ctypes.byref(op)))
    return result == 0 and not bool(op.fAnyOperationsAborted)


def _cleanup_empty_dup_dirs(dup_root: Path) -> None:
    """Remove empty monthly subfolders and ``Duplicates`` if no quarantined files remain."""
    if not dup_root.is_dir():
        return
    try:
        for child in sorted(dup_root.rglob("*"), key=lambda p: len(p.parts), reverse=True):
            if child.is_dir():
                try:
                    next(child.iterdir())
                except StopIteration:
                    child.rmdir()
        try:
            next(dup_root.iterdir())
        except StopIteration:
            dup_root.rmdir()
    except OSError:
        pass


def _index_watch_files(
    root: Path,
    *,
    wanted_keys: set[str] | None = None,
) -> dict[str, list[Path]]:
    """Map lower-cased canonical filename -> candidate paths under ``root``."""
    if wanted_keys is not None and not wanted_keys:
        return {}
    by_canonical: dict[str, list[Path]] = {}
    for cur_dir, dirnames, filenames in os.walk(root):
        dirnames[:] = [
            d for d in dirnames
            if not d.startswith(".") and d.lower() not in ("duplicates", "_duplicates", "_extracted")
        ]
        base = Path(cur_dir)
        for fname in filenames:
            if fname.startswith("."):
                continue
            key = strip_browser_copy_suffix(fname).lower() if "(" in fname else fname.lower()
            if wanted_keys is not None and key not in wanted_keys:
                continue
            by_canonical.setdefault(key, []).append(base / fname)
    return by_canonical


def _best_existing_counterpart(
    dup_file: Path,
    root: Path,
    by_canonical: dict[str, list[Path]],
) -> Path | None:
    """Select the best matching existing file inside ``root`` for quarantined ``dup_file``."""
    canonical_lower = strip_browser_copy_suffix(dup_file.name).lower()
    exact_lower = dup_file.name.lower()
    candidates = by_canonical.get(canonical_lower, [])
    if not candidates:
        return None

    best_path: Path | None = None
    best_score: tuple[int, int, int, float] = (-1, -1, -1, 0.0)
    for cand in candidates:
        if cand == dup_file or not cand.is_file():
            continue
        try:
            rel_parts = cand.relative_to(root).parts
            in_subfolder = 1 if len(rel_parts) > 1 else 0
            st = cand.stat()
            mtime = float(st.st_mtime)
        except (OSError, ValueError):
            continue
        identical = 1 if (not is_cloud_placeholder(cand) and files_are_identical_cached(dup_file, cand)) else 0
        # Exact canonical name matches (e.g. report.pdf for report (1).pdf) outrank numbered copies
        canonical_exact = 1 if cand.name.lower() == canonical_lower else (1 if cand.name.lower() == exact_lower else 0)
        score = (identical, in_subfolder, canonical_exact, mtime)
        if score > best_score:
            best_score = score
            best_path = cand
    return best_path


def scan_duplicate_files(watch_root: Path, *, db: StateDB | None = None) -> list[dict[str, Any]]:
    """Return quarantined files inside ``watch_root / 'Duplicates'``, newest first."""
    _ = db
    root = watch_root.resolve()
    dup_root = root / DUPLICATES_DIR
    if not dup_root.is_dir():
        return []
    dup_files = [p for p in dup_root.rglob("*") if p.is_file()]
    if not dup_files:
        return []
    wanted_keys = {strip_browser_copy_suffix(f.name).lower() for f in dup_files}
    by_canonical = _index_watch_files(root, wanted_keys=wanted_keys)
    entries: list[dict[str, Any]] = []
    for fpath in dup_files:
        try:
            st = fpath.stat()
            rel = str(fpath.relative_to(root))
            rel_parent = str(fpath.parent.relative_to(root))
        except (OSError, ValueError):
            continue
        existing = _best_existing_counterpart(fpath, root, by_canonical)
        existing_rel = ""
        if existing is not None:
            try:
                existing_rel = str(existing.relative_to(root))
            except ValueError:
                existing_rel = str(existing)
        entries.append(
            {
                "path": str(fpath),
                "name": fpath.name,
                "rel_path": rel,
                "subfolder": rel_parent,
                "existing_path": str(existing) if existing is not None else "",
                "existing_rel_path": existing_rel,
                "size_bytes": int(st.st_size),
                "mtime": float(st.st_mtime),
            }
        )
    entries.sort(key=lambda item: (-float(item["mtime"]), str(item["name"]).lower()))
    return entries


def resolve_duplicate_replace_old(
    dup_path: Path,
    existing_path: Path,
    watch_root: Path,
    *,
    db: StateDB | None = None,
    use_recycle_bin: bool = True,
) -> dict[str, Any]:
    """Replace an existing file under ``watch_root`` with a quarantined duplicate copy."""
    root = watch_root.resolve()
    dup_root = (root / DUPLICATES_DIR).resolve()
    dup = Path(dup_path).resolve()
    existing = Path(existing_path).resolve()

    if not dup.is_file() or not is_under_watch_root(dup, dup_root):
        return {"ok": False, "action": "replace_old", "error": "Duplicate file is no longer in Duplicates."}
    if (
        not existing.is_file()
        or not is_under_watch_root(existing, root)
        or is_under_watch_root(existing, dup_root)
        or dup == existing
    ):
        return {"ok": False, "action": "replace_old", "error": "Original file could not be safely located inside Downloads."}
    if is_file_locked(dup) or is_file_locked(existing):
        return {"ok": False, "action": "replace_old", "error": "One of the files is currently open in another program."}

    del_res = delete_files_safely(
        [existing],
        watch_root=root,
        confine_dir=root,
        use_recycle_bin=use_recycle_bin,
        data_dir=_data_dir_of(db),
    )
    if existing.exists() or not del_res.get("deleted"):
        return {
            "ok": False,
            "action": "replace_old",
            "error": "Could not recycle the older copy before replacing it.",
            "delete_result": del_res,
        }

    existing.parent.mkdir(parents=True, exist_ok=True)
    _move_with_retries(dup, existing)
    sync_slicer_recent_projects(dup, existing)
    if db is not None:
        db.mark_orphaned_by_dest([str(dup)])
    _invalidate_recent([str(dup)], _data_dir_of(db))
    _cleanup_empty_dup_dirs(dup_root)
    return {
        "ok": True,
        "action": "replace_old",
        "dup_path": str(dup),
        "existing_path": str(existing),
        "final_path": str(existing),
    }


def resolve_duplicate_delete_new_locate_old(
    dup_path: Path,
    existing_path: Path,
    watch_root: Path,
    *,
    db: StateDB | None = None,
    use_recycle_bin: bool = True,
) -> dict[str, Any]:
    """Send the quarantined duplicate to Recycle Bin and return the verified old file path."""
    root = watch_root.resolve()
    dup_root = (root / DUPLICATES_DIR).resolve()
    dup = Path(dup_path).resolve()
    existing = Path(existing_path).resolve() if str(existing_path or "").strip() else None

    if not dup.is_file() or not is_under_watch_root(dup, dup_root):
        return {"ok": False, "action": "delete_locate_old", "error": "Duplicate file is no longer in Duplicates."}
    if is_file_locked(dup):
        return {"ok": False, "action": "delete_locate_old", "error": "The duplicate file is open in another program."}

    del_res = delete_files_safely(
        [dup],
        watch_root=root,
        confine_dir=dup_root,
        use_recycle_bin=use_recycle_bin,
        data_dir=_data_dir_of(db),
    )
    if not del_res.get("deleted"):
        return {
            "ok": False,
            "action": "delete_locate_old",
            "error": "Could not delete the duplicate file.",
            "delete_result": del_res,
        }
    if db is not None:
        db.mark_orphaned_by_dest([str(dup)])
    _invalidate_recent([str(dup)], _data_dir_of(db))
    _cleanup_empty_dup_dirs(dup_root)

    valid_existing = (
        existing is not None
        and existing.exists()
        and is_under_watch_root(existing, root)
        and not is_under_watch_root(existing, dup_root)
    )
    return {
        "ok": True,
        "action": "delete_locate_old",
        "dup_path": str(dup),
        "existing_path": str(existing) if valid_existing and existing is not None else "",
        "existing_exists": bool(valid_existing),
    }


def resolve_duplicate_keep_both(
    dup_path: Path,
    existing_path: Path,
    watch_root: Path,
    *,
    db: StateDB | None = None,
) -> dict[str, Any]:
    """Move a quarantined duplicate beside the original using numbered naming (e.g. `` (2)``)."""
    root = watch_root.resolve()
    dup_root = (root / DUPLICATES_DIR).resolve()
    dup = Path(dup_path).resolve()
    existing = Path(existing_path).resolve() if str(existing_path or "").strip() else None

    if not dup.is_file() or not is_under_watch_root(dup, dup_root):
        return {"ok": False, "action": "keep_both", "error": "Duplicate file is no longer in Duplicates."}
    if is_file_locked(dup):
        return {"ok": False, "action": "keep_both", "error": "The duplicate file is open in another program."}

    if existing is not None and is_under_watch_root(existing, root) and not is_under_watch_root(existing, dup_root):
        dest_dir = existing.parent
        canonical_base = strip_browser_copy_suffix(existing.name)
    else:
        dest_dir = root
        canonical_base = strip_browser_copy_suffix(dup.name)

    dest_dir.mkdir(parents=True, exist_ok=True)
    target_dest = _next_available_name(dest_dir / canonical_base)
    target_dest = _move_with_retries(dup, target_dest, on_collision=_next_available_name)
    sync_slicer_recent_projects(dup, target_dest)
    if db is not None:
        db.rewrite_dest_paths({str(dup): str(target_dest)})  # Undo finds it in its new place
    _invalidate_recent([str(dup)], _data_dir_of(db))
    _cleanup_empty_dup_dirs(dup_root)
    return {
        "ok": True,
        "action": "keep_both",
        "dup_path": str(dup),
        "existing_path": str(existing) if existing is not None else "",
        "final_path": str(target_dest),
    }


RECYCLE_REFUSED = "Windows could not move it to the Recycle Bin, so it was left where it is."


NO_RECYCLE_BIN = "This drive has no Recycle Bin, so the file was kept. Delete it yourself if you don't need it."


def delete_files_safely(
    paths: list[Path | str],
    *,
    watch_root: Path,
    confine_dir: Path | None = None,
    use_recycle_bin: bool = True,
    on_progress: ProgressCallback | None = None,
    data_dir: Path | None = None,
) -> dict[str, Any]:
    """Send unlocked files under ``confine_dir`` (default ``watch_root``) to the Recycle Bin.

    When Windows refuses to recycle a file it stays where it is and is listed in
    ``failed``. A file is only deleted for good when the caller asked for that with
    ``use_recycle_bin=False`` (or off Windows, where there is no Recycle Bin).
    """
    root = watch_root.resolve()
    scope_root = (confine_dir if confine_dir is not None else root).resolve()
    unique_paths: list[Path] = []
    seen: set[Path] = set()
    for raw in paths:
        cand = Path(raw)
        try:
            resolved = cand.resolve()
        except OSError:
            resolved = cand
        if resolved in seen:
            continue
        seen.add(resolved)
        unique_paths.append(cand)

    deleted: list[str] = []
    skipped_locked: list[str] = []
    failed: list[dict[str, str]] = []
    missing: list[str] = []
    freed_bytes = 0
    eligible: list[tuple[Path, int]] = []

    for fpath in unique_paths:
        if not os.path.lexists(fpath):
            missing.append(str(fpath))
            continue
        if not is_under_watch_root(fpath, scope_root) or fpath.resolve() == scope_root:
            failed.append({"path": str(fpath), "error": "Refused path outside allowed folder"})
            continue
        if fpath.is_dir():
            failed.append({"path": str(fpath), "error": "Directories are not deleted individually"})
            continue
        if is_file_locked(fpath):
            skipped_locked.append(str(fpath))
            continue
        if use_recycle_bin and not has_recycle_bin(fpath):
            failed.append({"path": str(fpath), "error": NO_RECYCLE_BIN})
            continue
        try:
            size = int(fpath.stat().st_size)
        except OSError:
            size = 0
        eligible.append((fpath, size))

    total = len(eligible)
    used_recycle = False
    recycle_attempted = False
    if eligible and use_recycle_bin and sys.platform == "win32":
        recycle_attempted = True
        if on_progress is not None:
            label = eligible[0][0].name if total == 1 else f"{total} file(s)"
            on_progress(0, total, label)
        try:
            recycle_ok = _send_to_recycle_bin_win32([str(p) for p, _sz in eligible])
        except Exception as exc:
            logging.warning("Windows Recycle Bin call failed: %s", exc)
            recycle_ok = False
        if recycle_ok:
            used_recycle = True
            for idx, (fpath, size) in enumerate(eligible, start=1):
                if on_progress is not None:
                    on_progress(idx, total, fpath.name)
                if not os.path.lexists(fpath):
                    deleted.append(str(fpath))
                    freed_bytes += size
                else:
                    failed.append({"path": str(fpath), "error": "File remained after Recycle Bin request"})
            eligible = []

    for idx, (fpath, size) in enumerate(eligible, start=1):
        if on_progress is not None:
            on_progress(idx - 1, total, fpath.name)
        try:
            if recycle_attempted:
                # One file can spoil the whole request: try each on its own (some may already
                # be in the bin). Never delete instead, because that could not be undone.
                if os.path.lexists(fpath):
                    _send_to_recycle_bin_win32([str(fpath)])
                if os.path.lexists(fpath):
                    failed.append({"path": str(fpath), "error": RECYCLE_REFUSED})
                else:
                    used_recycle = True
                    deleted.append(str(fpath))
                    freed_bytes += size
                continue
            fpath.unlink()
            deleted.append(str(fpath))
            freed_bytes += size
        except OSError as exc:
            if getattr(exc, "winerror", None) in _LOCK_WINERRORS:
                skipped_locked.append(str(fpath))
            else:
                failed.append({"path": str(fpath), "error": str(exc)})

    if deleted:
        _invalidate_recent(deleted, data_dir)
    if on_progress is not None and total > 0:
        on_progress(total, total, "Complete")

    return {
        "deleted": deleted,
        "skipped_locked": skipped_locked,
        "failed": failed,
        "missing": missing,
        "freed_bytes": freed_bytes,
        "recycled": used_recycle,
    }


class ZipBombError(Exception):
    """Raised when a ZIP archive fails zip-bomb or path-safety verification."""


def extract_zip_safely(
    zip_path: Path,
    target_dir: Path,
    watch_root: Path,
    *,
    db: StateDB | None = None,
    batch_id: str | None = None,
    keep_original: bool = False,
    max_files: int = 500,
    max_file_bytes: int = 250 * 1024 * 1024,
    max_total_bytes: int = 500 * 1024 * 1024,
    max_compression_ratio: float = 100.0,
) -> dict[str, Any]:
    """Safely extract a ``.zip`` archive inside ``watch_root`` with stream-based zip-bomb verification.

    Verification process:
    1. Rejects > ``max_files`` entries, symlinks, Zip-Slip (``..`` / absolute paths),
       and declared total size > ``max_total_bytes``.
    2. Streams each entry in 64 KB blocks, counting **actual decompressed bytes**
       (ignoring spoofed headers) and aborting immediately if per-file size,
       total size, or compression ratio (> ``max_compression_ratio`` above 1 MB) is exceeded.
    3. Rolls back any partial extraction on failure and leaves the original ``.zip`` untouched.
    """
    import stat as _stat
    import zipfile

    root = watch_root.resolve()
    src = zip_path.resolve()
    if not src.is_file() or src.suffix.lower() != ".zip" or not is_under_watch_root(src, root):
        return {"ok": False, "error": "Invalid or out-of-bounds zip archive", "extracted": []}
    if is_cloud_placeholder(src):
        return {"ok": False, "error": "Cloud placeholder (not hydrated)", "extracted": []}

    extract_root = (target_dir / src.stem).resolve()
    if not is_under_watch_root(extract_root, root):
        return {"ok": False, "error": "Target directory outside watch root", "extracted": []}
    if extract_root.exists():
        extract_root = _next_available_name(extract_root)

    # Stage under the watch root's own .staging folder (same volume as the target,
    # and the folder startup cleanup checks), one folder per extraction.
    stage_name = f"{batch_id or 'unzip'}-{uuid.uuid4().hex[:8]}"
    stage_dir = root / STAGING_DIR_NAME / stage_name
    staged_files: list[str] = []
    extracted: list[str] = []
    total_extracted_bytes = 0
    promoted = False
    try:
        stage_dir = staging_dir_for(root, stage_name)
        with zipfile.ZipFile(src, "r") as zf:
            infos = [info for info in zf.infolist() if not info.is_dir()]
            if len(infos) > max_files:
                raise ZipBombError(f"Archive exceeds {max_files} files ({len(infos)})")

            declared_total = 0
            for info in infos:
                # Reject symlinks stored in Unix external_attr
                if _stat.S_ISLNK((info.external_attr >> 16) & 0o170000):
                    raise ZipBombError(f"Symlink entry blocked: {info.filename}")
                declared_total += max(0, int(info.file_size))
                if declared_total > max_total_bytes:
                    raise ZipBombError("Declared archive size exceeds safety limit")
                if "\\" in info.filename and ".." in info.filename.replace("\\", "/").split("/"):
                    raise ZipBombError(f"Unsafe archive path: {info.filename}")
                rel_member = Path(info.filename.replace("\\", "/"))
                if rel_member.is_absolute() or ".." in rel_member.parts:
                    raise ZipBombError(f"Unsafe archive path: {info.filename}")
                dest_member = (stage_dir / rel_member).resolve()
                if not is_under_watch_root(dest_member, stage_dir.resolve()):
                    raise ZipBombError(f"Unsafe archive target: {info.filename}")

            for info in infos:
                rel_member = Path(info.filename.replace("\\", "/"))
                dest_member = (stage_dir / rel_member).resolve()
                dest_member.parent.mkdir(parents=True, exist_ok=True)
                compress_size = max(1, int(info.compress_size))
                file_bytes = 0

                with zf.open(info, "r") as src_stream, dest_member.open("wb") as out_stream:
                    while True:
                        chunk = src_stream.read(65536)
                        if not chunk:
                            break
                        chunk_len = len(chunk)
                        file_bytes += chunk_len
                        total_extracted_bytes += chunk_len

                        if file_bytes > max_file_bytes:
                            raise ZipBombError(
                                f"File '{info.filename}' exceeded {max_file_bytes // (1024 * 1024)} MB limit"
                            )
                        if total_extracted_bytes > max_total_bytes:
                            raise ZipBombError(
                                f"Archive exceeded {max_total_bytes // (1024 * 1024)} MB total limit"
                            )
                        # Enforce compression ratio once at least 1 MB has been decompressed
                        # so tiny valid files (e.g. small text/JSON) never false-positive.
                        if file_bytes >= 1024 * 1024:
                            ratio = file_bytes / compress_size
                            if ratio > max_compression_ratio:
                                raise ZipBombError(
                                    f"Suspected zip bomb in '{info.filename}' (ratio {ratio:.1f}:1 > {max_compression_ratio:.0f}:1)"
                                )
                        out_stream.write(chunk)
                staged_files.append(str(dest_member.relative_to(stage_dir.resolve())))

        extract_root.parent.mkdir(parents=True, exist_ok=True)
        os.replace(stage_dir, extract_root)
        promoted = True
        extracted = [str((extract_root / rel).resolve()) for rel in staged_files]
        _remove_dir_if_empty(root / STAGING_DIR_NAME)
    except Exception as exc:  # noqa: BLE001 - a damaged zip can fail in many ways (zlib, struct, ...)
        shutil.rmtree(stage_dir, ignore_errors=True)
        if promoted:
            # Only a folder this call created; never one that was already there.
            shutil.rmtree(extract_root, ignore_errors=True)
        _remove_dir_if_empty(root / STAGING_DIR_NAME)
        logging.warning("Zip extraction aborted for %s: %s", src.name, exc)
        return {
            "ok": False,
            "zip_bomb": isinstance(exc, ZipBombError),
            "error": str(exc),
            "extracted": [],
        }

    archived_path = ""
    if not keep_original and db is not None:
        archive_rel = Path("Archives") / "_Extracted" / src.name
        rec = execute_move(
            src,
            RouteDecision(
                action="move",
                relative_dest=archive_rel,
                reason=f"Archived after extracting {len(extracted)} file(s)",
                matched_rule="Auto-Unzip",
                match_type="auto_unzip",
            ),
            batch_id=batch_id or f"unzip-{int(time.time())}",
            db=db,
            watch_root=root,
            settle_seconds=0.0,
        )
        if rec:
            archived_path = str(rec.get("dest_path") or "")

    return {
        "ok": True,
        "extract_dir": str(extract_root),
        "extracted": extracted,
        "total_bytes": total_extracted_bytes,
        "archived_zip": archived_path,
    }


_INSTALLER_EXTS = {".exe", ".msi", ".msix", ".msp"}


def scan_detox_candidates(
    watch_root: Path,
    *,
    old_installer_days: int = 30,
    now: float | None = None,
) -> dict[str, Any]:
    """Find old installers (>.N days) and empty directories inside ``watch_root``."""
    root = watch_root.resolve()
    if not root.is_dir():
        return {"old_installers": [], "empty_folders": [], "total_bytes": 0}

    ref_now = now if now is not None else time.time()
    cutoff = ref_now - max(1, int(old_installer_days)) * 86400.0
    old_installers: list[dict[str, Any]] = []
    empty_folders: list[str] = []
    total_bytes = 0

    for dirpath, dirnames, filenames in os.walk(root, topdown=True):
        cur = Path(dirpath)
        # Skip hidden and internal system/archive folders
        dirnames[:] = [
            d for d in dirnames if not d.startswith(".") and d not in (DUPLICATES_DIR, LEGACY_DUPLICATES_DIR, "_Extracted")
        ]
        for fname in filenames:
            if os.path.splitext(fname)[1].lower() not in _INSTALLER_EXTS:
                continue
            fpath = cur / fname
            try:
                st = fpath.stat()
            except OSError:
                continue
            if st.st_mtime <= cutoff:
                age_days = int((ref_now - st.st_mtime) / 86400.0)
                total_bytes += st.st_size
                old_installers.append(
                    {
                        "path": str(fpath),
                        "name": fpath.name,
                        "size_bytes": st.st_size,
                        "age_days": age_days,
                    }
                )

    # Bottom-up walk for empty directories
    for dirpath, dirnames, filenames in os.walk(root, topdown=False):
        cur = Path(dirpath)
        if cur == root:
            continue
        if cur.name.startswith(".") or cur.name in (DUPLICATES_DIR, LEGACY_DUPLICATES_DIR, "_Extracted"):
            continue
        try:
            if not any(cur.iterdir()):
                empty_folders.append(str(cur))
        except OSError:
            pass

    return {
        "old_installers": sorted(old_installers, key=lambda item: item["age_days"], reverse=True),
        "empty_folders": sorted(empty_folders),
        "total_bytes": total_bytes,
    }


def prune_empty_folders(folder_paths: list[str], watch_root: Path) -> dict[str, Any]:
    """Remove truly empty directories strictly inside ``watch_root``."""
    root = watch_root.resolve()
    removed: list[str] = []
    failed: list[str] = []
    for raw in folder_paths:
        p = Path(raw).resolve()
        if p == root or not is_under_watch_root(p, root) or not p.is_dir():
            continue
        try:
            if not any(p.iterdir()):
                p.rmdir()
                removed.append(str(p))
        except OSError:
            failed.append(str(p))
    return {"removed": removed, "failed": failed}
