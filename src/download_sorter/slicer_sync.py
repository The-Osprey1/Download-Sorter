"""Keep 3D slicers pointing at files the sorter moves.

Bambu Studio, Bambu Studio Beta and OrcaSlicer keep a "recent projects" list in
``%APPDATA%\\<App>\\<App>.conf``. The file is JSON followed by one line,
``# MD5 checksum <HEX>``, where HEX is the upper-case MD5 of the JSON text with
``\\n`` line endings. A file whose checksum does not match is thrown away by the
slicer, so every write here recomputes it and is read back before it replaces the
original.

A running slicer keeps its own copy of the list in memory and writes it back when
it saves its settings, which would undo an edit made while it runs. So a move is
queued, and the queue is applied to a slicer's file only while that slicer is closed.
The queue is saved next to the sorter's settings so it survives a restart.

Nothing here ever raises into sorting: every failure is logged and skipped.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import sys
import threading
from typing import Any

_CHECKSUM_RE = re.compile(r"\n# MD5 checksum ([0-9A-Fa-f]{32})\n?$")
_TMP_SUFFIX = ".download-sorter-tmp"
_MAX_PENDING = 500
_STATE_FILE_NAME = "slicer_pending_paths.json"

# Settings that hold a folder the slicer opens its file dialogs in.
_FOLDER_KEYS: tuple[tuple[str, str], ...] = (
    ("recent", "last_opened_folder"),
    ("recent", "settings_folder"),
    ("app", "last_export_path"),
)

_BAMBU_PROCESSES = frozenset({"bambu-studio.exe", "bambustudio.exe"})
_ORCA_PROCESSES = frozenset({"orca-slicer.exe", "orcaslicer.exe"})


@dataclass(frozen=True)
class SlicerApp:
    """One slicer whose settings file lists recent projects."""

    key: str
    label: str
    folder: str
    file_name: str
    processes: frozenset[str]


SLICER_APPS: tuple[SlicerApp, ...] = (
    SlicerApp("bambu", "Bambu Studio", "BambuStudio", "BambuStudio.conf", _BAMBU_PROCESSES),
    SlicerApp("bambu-beta", "Bambu Studio Beta", "BambuStudioBeta", "BambuStudio.conf", _BAMBU_PROCESSES),
    SlicerApp("orca", "OrcaSlicer", "OrcaSlicer", "OrcaSlicer.conf", _ORCA_PROCESSES),
)


def _config_root() -> Path | None:
    """Folder that holds the slicers' settings folders (``%APPDATA%`` on Windows)."""
    if sys.platform != "win32":
        return None
    appdata = os.environ.get("APPDATA", "")
    return Path(appdata) if appdata else None


def _running_process_names() -> set[str]:
    from download_sorter.fs_ops import _iter_process_names

    try:
        return set(_iter_process_names())
    except Exception as exc:  # a failed scan must never break sorting
        logging.debug("Slicer process scan failed: %s", exc)
        return set()


def _norm(path: str | Path) -> str:
    text = str(path).strip()
    if not text:
        return ""
    return os.path.normcase(os.path.normpath(text))


# --------------------------------------------------------------------------- file format


@dataclass
class SlicerConfig:
    data: dict[str, Any]
    crlf: bool
    checksum: bool


def read_config(path: Path) -> SlicerConfig | None:
    """Read a slicer settings file. Returns None when it is missing, unreadable or
    its checksum does not match (the slicer may be writing it right now)."""
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None
    crlf = "\r\n" in text
    text = text.replace("\r\n", "\n")
    match = _CHECKSUM_RE.search(text)
    body = text[: match.start()] if match else text.rstrip("\n")
    if match and hashlib.md5(body.encode("utf-8")).hexdigest().upper() != match.group(1).upper():
        logging.debug("Slicer settings %s: checksum does not match, leaving it alone", path)
        return None
    try:
        data = json.loads(body)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    return SlicerConfig(data=data, crlf=crlf, checksum=bool(match))


def render_config(cfg: SlicerConfig) -> bytes:
    """Serialise the way the slicers do: 4-space JSON, UTF-8, then the checksum line."""
    body = json.dumps(cfg.data, indent=4, ensure_ascii=False)
    text = body + "\n"
    if cfg.checksum:
        text += f"# MD5 checksum {hashlib.md5(body.encode('utf-8')).hexdigest().upper()}\n"
    if cfg.crlf:
        text = text.replace("\n", "\r\n")
    return text.encode("utf-8")


def write_config(path: Path, cfg: SlicerConfig) -> bool:
    """Replace ``path`` atomically, only after the new text reads back intact."""
    tmp = path.with_name(path.name + _TMP_SUFFIX)
    try:
        tmp.write_bytes(render_config(cfg))
        check = read_config(tmp)
        if check is None or check.data != cfg.data:
            raise OSError("written settings did not read back intact")
        os.replace(tmp, path)
        return True
    except OSError as exc:
        logging.warning("Could not update %s: %s", path, exc)
        try:
            tmp.unlink()
        except OSError:
            pass
        return False


def recent_paths(data: dict[str, Any]) -> set[str]:
    recent = data.get("recent_projects")
    if not isinstance(recent, dict):
        return set()
    return {_norm(v) for v in recent.values() if isinstance(v, str) and v.strip()}


def apply_moves(data: dict[str, Any], moves: list[tuple[str, str]]) -> int:
    """Point ``data``'s recent projects (and dialog folders that no longer exist) at
    the new places. Moves apply in order, so ``a -> b`` then ``b -> c`` ends at ``c``.
    Returns how many values changed."""
    changed = 0
    recent = data.get("recent_projects")
    for old, new in moves:
        old_n = _norm(old)
        if not old_n:
            continue
        if isinstance(recent, dict):
            for key, val in list(recent.items()):
                if isinstance(val, str) and _norm(val) == old_n and val != new:
                    recent[key] = new
                    changed += 1
        old_parent, new_parent = _norm(Path(old).parent), str(Path(new).parent)
        if old_parent == _norm(new_parent):
            continue
        for section, key in _FOLDER_KEYS:
            block = data.get(section)
            if not isinstance(block, dict):
                continue
            val = block.get(key)
            if not isinstance(val, str) or _norm(val) != old_parent:
                continue
            # Only a folder that is gone: a folder that still exists is still a fine
            # place for the slicer to open its dialogs in.
            if not Path(val).is_dir():
                block[key] = new_parent
                changed += 1
    return changed


# --------------------------------------------------------------------------- the queue


class _Sync:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._pending: list[dict[str, Any]] = []
        self._state_file: Path | None = None
        self._recent_cache: dict[str, tuple[tuple[int, int], set[str]]] = {}

    # -- setup ---------------------------------------------------------------

    def configure(self, data_dir: Path | None) -> None:
        """Remember the queue in ``data_dir`` and load what an earlier run left."""
        with self._lock:
            self._state_file = (Path(data_dir) / _STATE_FILE_NAME) if data_dir else None
            if self._state_file is None or not self._state_file.is_file():
                return
            try:
                loaded = json.loads(self._state_file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return
            known = {e["old"] + "\0" + e["new"] for e in self._pending}
            for entry in loaded if isinstance(loaded, list) else []:
                if not isinstance(entry, dict):
                    continue
                old, new, apps = entry.get("old"), entry.get("new"), entry.get("apps")
                if isinstance(old, str) and isinstance(new, str) and isinstance(apps, list):
                    if old + "\0" + new not in known:
                        self._pending.append({"old": old, "new": new, "apps": [str(a) for a in apps]})

    def reset(self) -> None:
        with self._lock:
            self._pending = []
            self._state_file = None
            self._recent_cache = {}

    def _save(self) -> None:
        if self._state_file is None:
            return
        try:
            if not self._pending:
                if self._state_file.exists():
                    self._state_file.unlink()
                return
            tmp = self._state_file.with_name(self._state_file.name + ".tmp")
            tmp.write_text(json.dumps(self._pending, indent=1, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self._state_file)
        except OSError as exc:
            logging.debug("Could not save the slicer queue: %s", exc)

    # -- reading the slicers' lists -----------------------------------------

    def _installed(self) -> list[tuple[SlicerApp, Path]]:
        root = _config_root()
        if root is None:
            return []
        found = []
        for app in SLICER_APPS:
            path = root / app.folder / app.file_name
            if path.is_file():
                found.append((app, path))
        return found

    def _recent_for(self, path: Path) -> set[str]:
        try:
            st = path.stat()
        except OSError:
            return set()
        stamp = (st.st_mtime_ns, st.st_size)
        cached = self._recent_cache.get(str(path))
        if cached is not None and cached[0] == stamp:
            return cached[1]
        cfg = read_config(path)
        paths = recent_paths(cfg.data) if cfg is not None else set()
        self._recent_cache[str(path)] = (stamp, paths)
        return paths

    def apps_listing(self, file_path: str | Path) -> list[SlicerApp]:
        """Slicers whose recent list names ``file_path``."""
        target = _norm(file_path)
        if not target:
            return []
        with self._lock:
            return [app for app, conf in self._installed() if target in self._recent_for(conf)]

    def open_in_running_slicer(self, file_path: str | Path) -> str:
        """Label of a running slicer that lists ``file_path`` as a recent project, or "".

        The process list is only read when a slicer actually lists the file, so this
        is cheap for the many files no slicer has seen."""
        apps = self.apps_listing(file_path)
        if not apps:
            return ""
        running = _running_process_names()
        for app in apps:
            if app.processes & running:
                return app.label
        return ""

    # -- queueing and applying ------------------------------------------------

    def note_move(self, old: str | Path, new: str | Path) -> bool:
        """Queue ``old -> new`` for every slicer that lists ``old``, then try to apply.

        Returns True when the move was queued for at least one slicer."""
        old_s, new_s = str(old), str(new)
        try:
            with self._lock:
                apps = {app.key for app in self.apps_listing(old_s)}
                old_n = _norm(old_s)
                for entry in self._pending:  # a file moved again before a slicer closed
                    if _norm(entry["new"]) == old_n:
                        apps.update(entry["apps"])
                if not apps:
                    return False
                self._pending.append({"old": old_s, "new": new_s, "apps": sorted(apps)})
                if len(self._pending) > _MAX_PENDING:
                    self._pending = self._pending[-_MAX_PENDING:]
                self._save()
            self.flush()
            return True
        except Exception:  # noqa: BLE001 - must never break a move
            logging.exception("Could not queue a slicer recent-projects update")
            return False

    def note_folder_move(self, old_dir: str | Path, new_dir: str | Path) -> int:
        """``note_move`` for every listed file inside a folder that moved in one step.

        Only the slicers' own (short) lists are read, never the folder, so the cost
        does not grow with what is in it. Returns how many files were queued."""
        prefix = _norm(old_dir).rstrip("\\/")
        if not prefix:
            return 0
        try:
            with self._lock:
                named = {entry["new"] for entry in self._pending}  # moved, but not written to a list yet
                for _app, conf in self._installed():
                    cfg = read_config(conf)
                    recent = cfg.data.get("recent_projects") if cfg is not None else None
                    if isinstance(recent, dict):
                        named.update(v for v in recent.values() if isinstance(v, str))
            inside: dict[str, Path] = {}
            for text in sorted(named):
                norm = _norm(text)
                if norm.startswith((prefix + "\\", prefix + "/")):
                    # The part after the folder keeps the letter case the list has.
                    tail = os.path.normpath(text.strip())[len(prefix) :].strip("\\/")
                    inside.setdefault(norm, Path(new_dir, *re.split(r"[\\/]", tail)))
            return sum(1 for old, new in inside.items() if self.note_move(old, new))
        except Exception:  # noqa: BLE001 - must never break a move
            logging.exception("Could not queue slicer recent-projects updates for a folder")
            return 0

    def has_pending(self) -> bool:
        with self._lock:
            return bool(self._pending)

    def pending(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(e, apps=list(e["apps"])) for e in self._pending]

    def flush(self) -> int:
        """Apply queued moves to every slicer that is closed. Returns values changed."""
        try:
            with self._lock:
                if not self._pending:
                    return 0
                running = _running_process_names()
                installed = {app.key: (app, conf) for app, conf in self._installed()}
                total = 0
                dirty = False
                for key in sorted({k for e in self._pending for k in e["apps"]}):
                    if key not in installed:
                        # Uninstalled, or its settings were removed: nothing left to fix.
                        for e in self._pending:
                            if key in e["apps"]:
                                e["apps"].remove(key)
                        dirty = True
                        continue
                    app, conf = installed[key]
                    if app.processes & running:
                        continue  # it would overwrite the edit when it saves; try later
                    cfg = read_config(conf)
                    if cfg is None:
                        continue  # mid-write or damaged: never touch it, try later
                    moves = [(e["old"], e["new"]) for e in self._pending if key in e["apps"]]
                    changed = apply_moves(cfg.data, moves)
                    if changed and not write_config(conf, cfg):
                        continue
                    if changed:
                        logging.info("Updated %d recent file path(s) in %s", changed, app.label)
                        self._recent_cache.pop(str(conf), None)
                    total += changed
                    for e in self._pending:
                        if key in e["apps"]:
                            e["apps"].remove(key)
                    dirty = True
                if dirty:
                    self._pending = [e for e in self._pending if e["apps"]]
                    self._save()
                return total
        except Exception:  # noqa: BLE001 - must never break sorting
            logging.exception("Could not update slicer recent projects")
            return 0


_SYNC = _Sync()

configure = _SYNC.configure
reset = _SYNC.reset
note_move = _SYNC.note_move
note_folder_move = _SYNC.note_folder_move
flush = _SYNC.flush
has_pending = _SYNC.has_pending
pending = _SYNC.pending
apps_listing = _SYNC.apps_listing
open_in_running_slicer = _SYNC.open_in_running_slicer
