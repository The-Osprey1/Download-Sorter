"""Single-process top-level Downloads watcher, dry-run simulator, and orchestrator."""

from __future__ import annotations

from collections.abc import Callable
import copy
import dataclasses
import logging
import os
from pathlib import Path
import threading
import time
import uuid
from typing import Any

from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer

from download_sorter.architecture import (
    PREMADE_FOLDER_CATALOG,
    TIER2_SUGGESTIONS_BY_PARENT,
    architecture_from_config,
)
from download_sorter.config import (
    DEFAULT_CATEGORY_MAP,
    DEFAULT_TYPE_SUBFOLDERS,
    PROJECTS_FOLDER,
    Config,
    load_config,
    save_config,
)
from download_sorter.db import StateDB
from download_sorter.dest import is_under_watch_root, to_relative_dest
from download_sorter.fs_ops import (
    DUPLICATES_DIR,
    ProgressCallback,
    cleanup_orphaned_staging,
    delete_files_safely,
    FOLDER_MOVE_TYPE,
    FOLDER_MOVED,
    FOLDER_REFUSED,
    execute_folder_move,
    execute_move,
    extract_zip_safely,
    is_file_locked,
    is_slicer_running,
    migrate_duplicates_folder,
    prune_empty_folders,
    resolve_duplicate_delete_new_locate_old,
    resolve_duplicate_keep_both,
    resolve_duplicate_replace_old,
    scan_detox_candidates,
    scan_duplicate_files,
    undo_batch,
    undo_move,
)
from download_sorter import adobe_projects, folder_edits, move_plan, other_places, quick_switcher, slicer_sync
from download_sorter.paths import AppPaths, default_downloads_dir
from download_sorter.router import FileCandidate, RouteDecision, candidate_from_path, evaluate, read_zone_url


# What browsers call a download until it finishes. Not ".tmp": other programs save that way.
_DOWNLOAD_EXTS = frozenset({".crdownload", ".part", ".partial", ".download", ".opdownload"})


class _TopLevelEventHandler(FileSystemEventHandler):
    """Queue new files in ``watch_root``.

    Files directly in the folder are always queued. With ``on_nested`` set, a file
    that is *new* inside a subfolder is queued too: one that was created there, or
    renamed in place (a browser finishing a download). A file moved from one folder
    to another is someone tidying by hand, so it is left alone.
    """

    def __init__(
        self,
        watch_root: Path,
        on_candidate: Callable[[Path], None],
        on_nested: Callable[[Path], None] | None = None,
        on_folder: Callable[[str, bool], None] | None = None,
        on_downloaded: Callable[[Path], None] | None = None,
    ) -> None:
        self.on_downloaded = on_downloaded
        self.given_root = watch_root
        self.watch_root = watch_root.resolve()
        self.on_candidate = on_candidate
        self.on_nested = on_nested
        self.on_folder = on_folder

    def _tell_folder(self, raw_path: str | bytes, *, is_dir: bool) -> None:
        """Pass a folder made, removed or renamed inside the watched folder to ``on_folder``.

        Gets the path relative to the watched folder with backslashes, and whether it is
        known to be a folder (a removed item on Windows can't say, so the listener checks).
        """
        if self.on_folder is None:
            return
        path = self._path(raw_path)
        if path is None:
            return
        rel = None
        for root in (self.given_root, self.watch_root):
            try:
                rel = path.relative_to(root)
                break
            except ValueError:
                continue
        if rel is None or not rel.parts:
            return
        if any(part.startswith((".", "$", "~")) for part in rel.parts):
            return  # hidden, system and the app's own .staging folders never show in the list
        try:
            self.on_folder("\\".join(rel.parts), is_dir)
        except Exception as exc:  # a listener must never stop the watcher
            logging.debug("Folder listener failed: %s", exc)

    @staticmethod
    def _path(raw_path: str | bytes) -> Path | None:
        if not raw_path:
            return None
        text = raw_path.decode("utf-8", errors="ignore") if isinstance(raw_path, bytes) else raw_path
        return Path(text)

    def _parent(self, path: Path) -> Path:
        try:
            return path.resolve().parent
        except OSError:
            return path.parent

    def _enqueue_if_top_level(self, raw_path: str | bytes, *, new_file: bool = False) -> None:
        path = self._path(raw_path)
        if path is None:
            return
        parent = self._parent(path)
        if parent == self.watch_root:
            self.on_candidate(path)
        elif new_file and self.on_nested is not None and self.watch_root in parent.parents:
            self.on_nested(path)

    def on_created(self, event) -> None:  # type: ignore[no-untyped-def]
        if event.is_directory:
            self._tell_folder(event.src_path, is_dir=True)
        else:
            self._enqueue_if_top_level(event.src_path, new_file=True)

    def on_deleted(self, event) -> None:  # type: ignore[no-untyped-def]
        self._tell_folder(event.src_path, is_dir=bool(event.is_directory))

    def on_modified(self, event) -> None:  # type: ignore[no-untyped-def]
        if not event.is_directory:
            self._enqueue_if_top_level(event.src_path)

    def on_moved(self, event) -> None:  # type: ignore[no-untyped-def]
        if event.is_directory:
            self._tell_folder(event.src_path, is_dir=True)
            self._tell_folder(event.dest_path, is_dir=True)
            return
        src, dest = self._path(event.src_path), self._path(event.dest_path)
        renamed_in_place = src is not None and dest is not None and self._parent(src) == self._parent(dest)
        if renamed_in_place and src.suffix.lower() in _DOWNLOAD_EXTS and self.on_downloaded is not None:
            try:
                self.on_downloaded(dest)
            except Exception as exc:  # a listener must never stop the watcher
                logging.debug("Download listener failed: %s", exc)
        self._enqueue_if_top_level(event.dest_path, new_file=renamed_in_place)


def _overlaps(a: Path, b: Path) -> bool:
    """True when one folder is the other or sits inside it."""
    return a == b or a in b.parents or b in a.parents


# A file that is open in another program is retried with a growing pause instead of
# every couple of seconds: base * 2^attempt, never longer than this.
BUSY_RETRY_MAX_SECONDS = 60.0
_BUSY_RETRY_MIN_BASE_SECONDS = 0.5
_BUSY_RETRY_MAX_BASE_SECONDS = 5.0


# After an unexpected error the background loop pauses this long, doubling each time.
LOOP_ERROR_PAUSE_SECONDS = 5.0
LOOP_ERROR_PAUSE_MAX_SECONDS = 300.0

# How often to clear out what the Open window pop-up no longer needs.
STAGE_CHECK_SECONDS = 3600.0

# How often a waiting .3mf is looked at again: when its days run out, but at least
# every hour (a setting may change, or the PC may sleep). Once they have run out and
# only an open slicer keeps it, every few minutes.
HOLD_RECHECK_MAX_SECONDS = 3600.0
HOLD_RECHECK_SLICER_SECONDS = 300.0


# A .3mf whose hold has run out stays put while a slicer is open, but never longer
# than this, so a slicer left running for weeks cannot pin files in Downloads forever.
SLICER_HOLD_MAX_DAYS = 14


class SorterService:
    """Single owner of Config, StateDB, non-recursive watcher, and sorting worker."""

    def __init__(
        self,
        paths: AppPaths | None = None,
        on_moves_completed: Callable[[str, list[dict[str, Any]]], None] | None = None,
    ) -> None:
        self.paths = paths or AppPaths.default()
        self.paths.ensure_dirs()
        self._lock = threading.RLock()
        self.config: Config = load_config(self.paths)
        self.db = StateDB(self.paths.db_file)
        self.adobe = adobe_projects.AdobeProjects(self.paths.data_dir)
        self.on_moves_completed = on_moves_completed
        self.on_dialog_detected: Callable[[int, dict[str, Any]], None] | None = None
        self.quick_switcher_monitor: Any | None = None

        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._pending: set[Path] = set()
        # path -> (failed attempts, earliest next retry on self._clock, last error text)
        self._busy_backoff: dict[Path, tuple[int, float, str]] = {}
        self._clock: Callable[[], float] = time.monotonic
        self._next_stage_check = 0.0
        self._observer: Observer | None = None
        self._folder_listeners: list[Callable[[str, bool], None]] = []
        self._folder_listeners_lock = threading.Lock()  # never _lock: the watcher thread takes it
        self._worker_thread: threading.Thread | None = None
        self._config_undo_stack: list[tuple[str, Config]] = []

    @property
    def watch_root(self) -> Path:
        with self._lock:
            return self.config.resolved_watch_folder(self.paths)

    def watch_roots(self) -> list[Path]:
        """Downloads first, then each extra folder that exists and doesn't overlap.

        A folder inside another watched folder (or containing one) is left out: files
        sorted into it could be picked up and sorted again.
        """
        with self._lock:
            primary = self.config.resolved_watch_folder(self.paths)
            extras = self.config.resolved_extra_folders()
        roots = [primary]
        for folder in extras:
            if not folder.is_dir():
                logging.info("Extra folder to tidy is not there, skipped: %s", folder)
                continue
            if any(_overlaps(folder, root) for root in roots):
                logging.warning("Extra folder overlaps another watched folder, skipped: %s", folder)
                continue
            roots.append(folder)
        return roots

    @property
    def paused(self) -> bool:
        with self._lock:
            return self.config.paused

    def set_paused(self, paused: bool) -> Config:
        with self._lock:
            self.config.paused = bool(paused)
            save_config(self.config, self.paths)
            self._wake_event.set()
            return self.config

    def update_config(self, new_config: Config) -> None:
        old_observer: Observer | None = None
        with self._lock:
            old_roots = self.watch_roots()
            save_config(new_config, self.paths)
            self.config = new_config
            new_roots = self.watch_roots()
            if self._observer is not None and new_roots != old_roots:
                # Detach only. The watcher thread takes this same lock in _enqueue(),
                # so joining it while the lock is held would stall both threads.
                old_observer = self._observer
                self._observer = None
        if old_observer is not None:
            self._stop_observer(old_observer)
            self._start_observer()
        self._wake_event.set()

    def reload_config(self) -> Config:
        # Not under self._lock: update_config() must be free to join the watcher.
        loaded = load_config(self.paths)
        self.update_config(loaded)
        return loaded

    def explain(self, filename: str, source_url: str = "") -> RouteDecision:
        cand = FileCandidate(filename=filename, source_url=source_url)
        with self._lock:
            cfg = self.config
            return evaluate(cand, cfg)

    # ------------------------------------------------------------------
    # Files a Premiere Pro or After Effects project uses (adobe_projects)
    # ------------------------------------------------------------------
    def refresh_project_uses(
        self, *, max_age: float = adobe_projects.DISCOVERY_SECONDS, before_move: bool = False
    ) -> None:
        """Look again at which files Adobe projects use. Reads the disk: call it off the main thread.

        ``before_move``: files are about to move, so for a person who works with these apps
        an earlier look is never good enough: a project made a minute ago counts too.
        """
        if self.config.protect_adobe_projects:
            if before_move and self.adobe.in_use():
                max_age = 0.0
            self.adobe.refresh(self.watch_roots(), max_age=max_age)

    def project_using(self, path: Path, cfg: Config | None = None) -> str:
        """The Adobe project that uses ``path``, or "". Answered from memory."""
        return self.adobe.user_of(path) if (cfg or self.config).protect_adobe_projects else ""

    def project_hold(self, path: Path, decision: RouteDecision, cfg: Config | None = None) -> str:
        """Why sorting must leave ``path`` alone for the sake of an Adobe project, or "".

        A project file itself stays unless a rule, project or folder of the person's asks for it.
        """
        cfg = cfg or self.config
        if not cfg.protect_adobe_projects:
            return ""
        if path.suffix.lower() == adobe_projects.LOCK_EXT:
            return "Premiere Pro keeps this file here while a project is open"
        if adobe_projects.is_project_file(path):
            if adobe_projects.is_open_in_premiere(path):
                return move_plan.HOLD_OPEN
            if decision.match_type == "fallback":
                app = adobe_projects.app_of(path)
                return f"{'An' if app[0] in 'AEIOU' else 'A'} {app} project, left where you keep it"
        user = self.project_using(path, cfg)
        return move_plan.hold_used_by(adobe_projects.describe(user)) if user else ""

    def _needed_by_adobe(self, path: Path, cfg: Config | None = None) -> str:
        """Why an Adobe app needs ``path`` to stay: a project uses it, or it is a project that is open now."""
        cfg = cfg or self.config
        if not cfg.protect_adobe_projects:
            return ""
        if path.suffix.lower() == adobe_projects.LOCK_EXT or adobe_projects.is_open_in_premiere(path):
            return move_plan.HOLD_OPEN
        user = self.project_using(path, cfg)
        return move_plan.hold_used_by(adobe_projects.describe(user)) if user else ""

    def project_uses_of(self, files: list[Path]) -> list[adobe_projects.FolderUse]:
        """Adobe projects that use any of these files."""
        counts: dict[str, int] = {}
        for path in files:
            user = self.project_using(path)
            if user:
                counts[user] = counts.get(user, 0) + 1
        return [adobe_projects.FolderUse(p, n) for p, n in counts.items()]

    def project_uses_in_undo(self, moves: list[dict[str, Any]]) -> list[adobe_projects.FolderUse]:
        """Adobe projects that use these moved files (or folders) where they are now."""
        if not self.config.protect_adobe_projects:
            return []
        counts: dict[str, int] = {}
        files: list[Path] = []
        for rec in moves:
            dest = Path(str(rec.get("dest_path") or ""))
            if rec.get("match_type") != FOLDER_MOVE_TYPE:
                files.append(dest)
                continue
            for use in self.adobe.uses_in_folder(dest):
                counts[use.project] = counts.get(use.project, 0) + use.count
        for use in self.project_uses_of(files):
            counts[use.project] = counts.get(use.project, 0) + use.count
        return [adobe_projects.FolderUse(p, n) for p, n in sorted(counts.items(), key=lambda t: (-t[1], t[0].lower()))]

    def project_uses_in(self, rels: list[str]) -> list[adobe_projects.FolderUse]:
        """Adobe projects that use files in these folders of Downloads, most files first."""
        if not self.config.protect_adobe_projects:
            return []
        counts: dict[str, int] = {}
        for rel in rels:
            parts = [x for x in str(rel).replace("/", "\\").split("\\") if x]
            for use in self.adobe.uses_in_folder(self.watch_root.joinpath(*parts)) if parts else []:
                counts[use.project] = counts.get(use.project, 0) + use.count
        return [adobe_projects.FolderUse(p, n) for p, n in sorted(counts.items(), key=lambda t: (-t[1], t[0].lower()))]

    def uses_not_agreed(self, rels: list[str], agreed: list[str]) -> list[adobe_projects.FolderUse]:
        """Projects using files in these folders that the person wasn't asked about. Looks at the disk again first."""
        if not rels:
            return []
        self.refresh_project_uses(before_move=True)
        return [use for use in self.project_uses_in(rels) if use.project not in agreed]

    @staticmethod
    def _is_3mf_held(path: Path, cfg: Config, now: float | None = None) -> bool:
        if not cfg.hold_3mf_enabled or cfg.hold_3mf_days <= 0:
            return False
        if path.suffix.lower() != ".3mf":
            return False
        try:
            mtime = path.stat().st_mtime
        except OSError:
            return False
        ref_now = time.time() if now is None else now
        age_seconds = max(0.0, ref_now - mtime)
        if age_seconds < (cfg.hold_3mf_days * 86400.0):
            return True
        # Hold has run out. A slicer keeps the model in memory without holding the
        # file open, so while one is running the file stays where the slicer expects
        # it, up to the safety cap. "Move Held .3MF" still files it on request.
        if age_seconds < (SLICER_HOLD_MAX_DAYS * 86400.0):
            return bool(is_slicer_running())
        return False

    @staticmethod
    def _hold_recheck_seconds(path: Path, cfg: Config) -> float:
        """How long until a held ``.3mf`` is worth another look."""
        try:
            left = cfg.hold_3mf_days * 86400.0 - (time.time() - path.stat().st_mtime)
        except OSError:
            left = 0.0
        return min(left + 1.0, HOLD_RECHECK_MAX_SECONDS) if left > 0 else HOLD_RECHECK_SLICER_SECONDS

    def list_held_3mf(self, root: Path | None = None) -> list[Path]:
        """Return top-level ``.3mf`` files currently inside the grace-period hold."""
        with self._lock:
            cfg = self.config
            target = (root or cfg.resolved_watch_folder(self.paths)).resolve()
        if not cfg.hold_3mf_enabled or cfg.hold_3mf_days <= 0 or not target.is_dir():
            return []
        held_files: list[Path] = []
        for entry in sorted(target.iterdir(), key=lambda p: p.name.lower()):
            if not entry.is_file() or entry.suffix.lower() != ".3mf":
                continue
            if self._is_3mf_held(entry, cfg):
                decision = evaluate(candidate_from_path(entry), cfg)
                if decision.action == "move":
                    held_files.append(entry)
        return held_files

    def simulate_top_level(self, root: Path | None = None) -> list[tuple[Path, RouteDecision]]:
        """Read-only preview of what ``v3.0`` would do to every top-level file in ``root``."""
        with self._lock:
            cfg = self.config
            target = (root or cfg.resolved_watch_folder(self.paths)).resolve()
        if not target.is_dir():
            return []
        results: list[tuple[Path, RouteDecision]] = []
        for entry in sorted(target.iterdir(), key=lambda p: p.name.lower()):
            if entry.is_file():
                cand = candidate_from_path(entry)
                decision = evaluate(cand, cfg)
                if decision.action == "move" and self._is_3mf_held(entry, cfg):
                    planned = str(decision.relative_dest.parent) if decision.relative_dest else ""
                    decision = RouteDecision(
                        action="leave",
                        relative_dest=decision.relative_dest,
                        reason=f"3MF grace hold ({cfg.hold_3mf_days}d window; planned: {planned})",
                        matched_rule="3MF Hold",
                        match_type="hold",
                        trace=decision.trace,
                    )
                results.append((entry, decision))
        return results

    def scan_top_level_now(
        self,
        settle_seconds: float | None = None,
        *,
        bypass_3mf_hold: bool = False,
        automatic: bool = False,
        on_progress: ProgressCallback | None = None,
    ) -> dict[str, Any]:
        """Sort eligible top-level files in ``watch_root`` cleanly in one batch.

        ``automatic`` is the sweep at startup: it leaves files Undo put back alone, and
        queues files that are busy or still waiting so the background loop tries them again.
        """
        if on_progress is not None:
            on_progress(0, 0, "Scanning Downloads...")
        with self._lock:
            cfg = self.config
        roots = [r for r in self.watch_roots() if r.is_dir()]
        if cfg.paused or not roots:
            return {
                "batch_id": "",
                "moved": [],
                "ignored": 0,
                "left": 0,
                "held": 0,
                "skipped_busy": 0,
                "paused": cfg.paused,
            }

        wait = cfg.settle_seconds if settle_seconds is None else float(settle_seconds)
        candidates: list[Path] = []
        for root in roots:
            try:
                candidates += sorted((e for e in root.iterdir() if e.is_file()), key=lambda p: p.name.lower())
            except OSError as exc:  # an extra folder that can't be opened never holds up the others
                logging.warning("Could not look in %s: %s", root, exc)
        # An explicit sort is a fresh start: forget what the background loop backed off.
        with self._lock:
            self._busy_backoff.clear()
        return self._process_paths(
            candidates,
            settle_seconds=wait,
            requeue_unsettled=automatic,
            bypass_3mf_hold=bypass_3mf_hold,
            automatic=automatic,
            on_progress=on_progress,
        )

    def leave_loose_files(self, seen: set[str] | None = None) -> int:
        """Leave every file now loose in the watched folders where it is, until the person tidies it.

        Used when the welcome closes: those files were there before the app was, so
        automatic sorting must not move them. Tidy still can, and new downloads sort as usual.
        ``seen``: the files the welcome counted in the main folder. Ones that arrived while
        it was open are new downloads and are not held; neither is a download still running.
        """
        files: list[tuple[Path, os.stat_result]] = []
        main = self.watch_root.resolve()
        with self._lock:
            unfinished = set(self.config.ignore_extensions)
        for root in self.watch_roots():
            try:
                entries = list(root.iterdir())
            except OSError as exc:
                logging.warning("Could not look in %s: %s", root, exc)
                continue
            for entry in entries:
                try:
                    if not entry.is_file() or entry.suffix.lower() in unfinished:
                        continue
                    real = entry.resolve()
                    if seen is not None and real.parent == main and str(real) not in seen:
                        continue
                    files.append((entry, entry.stat()))
                except OSError:
                    continue
        if files:
            self.db.hold_undone_files(files)
        return len(files)

    def tidy_planned(
        self,
        plan: dict[str, str],
        *,
        on_progress: ProgressCallback | None = None,
    ) -> dict[str, Any]:
        """Move exactly the files the person checked in the Tidy review, each to its picked folder.

        ``plan`` maps a loose file's path to a folder inside Downloads, or to the whole path
        of a place outside it. Files that are gone, held for a slicer, or still being
        written are left where they are. Pausing only stops automatic sorting, not this.
        """
        if on_progress is not None:
            on_progress(0, 0, "Tidying Downloads...")
        with self._lock:
            cfg = self.config
            self._busy_backoff.clear()
        if not plan:
            return {"batch_id": "", "moved": [], "ignored": 0, "left": 0, "held": 0, "skipped_busy": 0}
        paths = sorted((Path(p) for p in plan), key=lambda p: p.name.lower())
        return self._process_paths(
            paths,
            settle_seconds=cfg.settle_seconds,
            on_progress=on_progress,
            overrides=plan,
        )

    def refile(
        self,
        paths: list[Path],
        dest_folder: str,
        *,
        reason: str = "",
        uses_agreed: list[str] | None = None,
        on_progress: ProgressCallback | None = None,
    ) -> dict[str, Any]:
        """Move already-sorted (or loose) files into ``dest_folder`` as one undoable batch.

        Used by Move to… in Activity and on the Folders screen. Files outside the
        watched folder are never touched. ``uses_agreed`` lists the Adobe projects the
        person was asked about: when another one uses these files too, nothing moves and
        ``uses`` names it, so the window can ask.
        """
        watch_dir = self.watch_root.resolve()
        clean = to_relative_dest(dest_folder, fallback="")
        out: dict[str, Any] = {"batch_id": "", "moved": [], "moved_count": 0, "skipped": 0}
        if not clean or not watch_dir.is_dir():
            return out
        self.refresh_project_uses(before_move=True)
        out["uses"] = [use for use in self.project_uses_of(paths) if use.project not in (uses_agreed or [])]
        if out["uses"]:
            return out
        batch_id = f"fix-{uuid.uuid4().hex[:8]}"
        moved: list[dict[str, Any]] = []
        total = len(paths)
        why = reason or f"You moved it to {str(clean).replace(chr(92), ' › ')}"
        for idx, src in enumerate(paths, start=1):
            if on_progress is not None:
                on_progress(idx - 1, total, src.name)
            try:
                inside = is_under_watch_root(src.resolve(), watch_dir)
            except OSError:
                inside = False
            if not inside or not src.is_file():
                out["skipped"] += 1
                continue
            target_dir = watch_dir.joinpath(*[p for p in str(clean).replace("\\", "/").split("/") if p])
            if src.resolve().parent == target_dir.resolve():
                continue
            decision = RouteDecision(
                action="move",
                relative_dest=Path(clean) / src.name,
                reason=why,
                matched_rule="Your fix",
                match_type="rule",
            )
            try:
                rec = execute_move(src, decision, batch_id=batch_id, db=self.db, watch_root=watch_dir, settle_seconds=0.0)
            except OSError as exc:
                logging.warning("Could not move %s: %s", src, exc)
                out["skipped"] += 1
                continue
            if rec is None:
                out["skipped"] += 1
            else:
                moved.append(rec)
        if on_progress is not None and total:
            on_progress(total, total, "Complete")
        self._finish_moves(batch_id, moved)
        out.update({"batch_id": batch_id if moved else "", "moved": moved, "moved_count": len(moved)})
        return out

    def run_startup_repairs(self) -> dict[str, Any]:
        """Run the one-time repairs this setup still needs (see ``repairs.py``).

        Returns what came back and the batch of files that moved, so the window can
        say so and offer Undo. Safe to call every start: a done repair is skipped.
        """
        from download_sorter import repairs

        with self._lock:
            cfg = self.config
        out: dict[str, Any] = {
            "restored": [], "batch_id": "", "moved_count": 0, "own_types": [], "new_types": [], "cad_folded": []
        }
        root = self.watch_root

        def _on_disk(rel: str) -> bool:
            parts = [p for p in rel.split("\\") if p]
            return bool(parts) and root.joinpath(*parts).is_dir()

        def _has_files(rel: str) -> bool:
            parts = [p for p in rel.split("\\") if p]
            folder = root.joinpath(*parts) if parts else None
            if folder is None or not folder.is_dir():
                return False
            try:
                return any(e.is_file() for e in folder.iterdir())
            except OSError:
                return True  # can't look: leave it alone

        def _not_on_disk(rel: str) -> bool:
            parts = [p for p in rel.split("\\") if p]
            return bool(parts) and not root.joinpath(*parts).exists()

        if repairs.needs_own_type_folder_repair(cfg):
            # Settings only: files already sorted stay where they are.
            fixed_own, own_types = repairs.use_own_type_folders(cfg, can_drop=_not_on_disk)
            self.update_config(fixed_own)
            out["own_types"] = own_types
            cfg = fixed_own
        if repairs.needs_cad_repair(cfg):
            # Settings only: an unused 3D Models\\CAD from before rc.2 folds into 3D Models.
            fixed_cad, out["cad_folded"] = repairs.put_cad_inside_3d_models(cfg, has_files=_has_files)
            self.update_config(fixed_cad)
            cfg = fixed_cad
        fixed, restored = repairs.restore_type_subfolders(cfg, on_disk=_on_disk)
        # After the subfolders are back, so a new type can join the one it belongs in.
        fixed, out["new_types"] = repairs.add_new_types(fixed)
        if fixed != cfg:
            self.update_config(fixed)
        # Settings only. Loading an older setup never moves files by itself: the
        # files that now have a type folder again are offered as a separate step
        # the person previews first (``plan_repair_moves``).
        out["restored"] = [r.path for r in restored]
        return out

    def plan_repair_moves(self, restored: list[str], *, root: Path | None = None) -> move_plan.MovePlan:
        """Loose files that belong in type folders the repair put back, as a plan to preview."""
        with self._lock:
            cfg = self.config
        watch_dir = (root or self.watch_root).resolve()
        plan = move_plan.MovePlan(root=str(watch_dir), folders=[])
        now = time.time()
        for rel in restored:
            clean = to_relative_dest(rel, fallback="")
            parts = [x for x in str(clean).replace("\\", "/").split("/") if x]
            if len(parts) < 2:
                continue
            want = "\\".join(parts).lower()
            parent_dir = self._rel_dir("\\".join(parts[:-1]), watch_dir)
            if parent_dir is None:
                continue
            try:
                entries = sorted((e for e in parent_dir.iterdir() if e.is_file() and not e.is_symlink()), key=lambda e: e.name.lower())
            except OSError:
                continue
            for entry in entries:
                if not self._inside(entry, watch_dir):
                    continue
                # Ask the router, so the plan is exactly where sorting would put the file now.
                decision = evaluate(candidate_from_path(entry), cfg, include_trace=False)
                if decision.action != "move" or decision.relative_dest is None:
                    continue
                if move_plan.rel_folder(decision.relative_dest).lower() != want:
                    continue
                item = move_plan.PlannedMove(
                    src=str(entry),
                    from_folder="\\".join(parts[:-1]),
                    decision=decision,
                    stamp=move_plan.FileStamp.of(entry),
                    hold=self.project_hold(entry, decision, cfg) or self.hold_reason(entry, cfg, now=now),
                )
                (plan.held if item.hold else plan.moves).append(item)
        return plan

    def relocate_project_folder(self, old_rel: str, new_rel: str, *, reason: str = "") -> dict[str, Any]:
        """Move a project's whole folder (Mark done, Bring back, Make it a project).

        Never merges: an existing folder at ``new_rel`` gives ``occupied`` and nothing
        moves. ``missing`` means there is no folder on disk yet, so only settings change.
        """
        watch_dir = self.watch_root.resolve()
        old_clean = to_relative_dest(old_rel, fallback="")
        new_clean = to_relative_dest(new_rel, fallback="")
        if not old_clean or not new_clean:
            return {"status": FOLDER_REFUSED, "batch_id": ""}
        src = watch_dir.joinpath(*[x for x in str(old_clean).replace("\\", "/").split("/") if x])
        dst = watch_dir.joinpath(*[x for x in str(new_clean).replace("\\", "/").split("/") if x])
        res = execute_folder_move(
            src,
            dst,
            batch_id=f"project-{uuid.uuid4().hex[:8]}",
            db=self.db,
            watch_root=watch_dir,
            reason=reason or f"Moved {old_clean} to {new_clean}",
        )
        if res["status"] == FOLDER_MOVED:
            self.db.checkpoint()
        return res

    def file_held_3mf_now(self, *, on_progress: ProgressCallback | None = None) -> dict[str, Any]:
        """Immediately sort all top-level ``.3mf`` files currently inside the grace hold."""
        if on_progress is not None:
            on_progress(0, 0, "Checking held .3MF files...")
        held_files = self.list_held_3mf()
        if not held_files:
            return {
                "batch_id": "",
                "moved": [],
                "ignored": 0,
                "left": 0,
                "held": 0,
                "skipped_busy": 0,
            }
        return self._process_paths(
            held_files,
            settle_seconds=0.0,
            bypass_3mf_hold=True,
            on_progress=on_progress,
        )

    def sort_managed_tiers_now(
        self,
        *,
        settle_seconds: float = 0.0,
        on_progress: ProgressCallback | None = None,
    ) -> dict[str, Any]:
        """Re-sort top-level and managed Tier 1/Tier 2+ folders into their target subfolders."""
        if on_progress is not None:
            on_progress(0, 0, "Scanning managed folders...")
        with self._lock:
            cfg = self.config
            watch_dir = cfg.resolved_watch_folder(self.paths)
        if not watch_dir.is_dir():
            return {"batch_id": "", "moved": []}

        self.refresh_project_uses(max_age=60.0, before_move=True)
        plan = self.preview_architecture_shift(cfg, root=watch_dir)
        planned = plan["moves_planned"]
        total = len(planned)
        batch_id = f"tiers-{uuid.uuid4().hex[:8]}"
        moved: list[dict[str, Any]] = []
        for idx, item in enumerate(planned, start=1):
            if on_progress is not None:
                on_progress(idx - 1, total, Path(item["src"]).name)
            try:
                rec = execute_move(
                    item["src"],
                    item["decision"],
                    batch_id=batch_id,
                    db=self.db,
                    watch_root=watch_dir,
                    settle_seconds=settle_seconds,
                    source_url=str(item.get("source_url") or ""),
                )
            except OSError as exc:
                logging.warning("Tier sort skipped %s: %s", item["src"], exc)
                continue
            if rec is not None:
                moved.append(rec)

        if on_progress is not None and total > 0:
            on_progress(total, total, "Complete")

        self._finish_moves(batch_id, moved)

        return {"batch_id": batch_id if moved else "", "moved": moved}

    # ------------------------------------------------------------------
    # Native Duplicate & Watch-Folder Deletion Helpers
    # ------------------------------------------------------------------
    def list_duplicate_files(self, root: Path | None = None) -> list[dict[str, Any]]:
        """Return quarantined duplicate files inside ``watch_root / 'Duplicates'``."""
        watch_dir = (root or self.watch_root).resolve()
        return scan_duplicate_files(watch_dir, db=self.db)

    def replace_duplicate_with_new(
        self,
        dup_path: Path | str,
        existing_path: Path | str,
        *,
        root: Path | None = None,
        use_recycle_bin: bool = True,
    ) -> dict[str, Any]:
        """Recycle the older existing file and replace it with the newly downloaded duplicate."""
        watch_dir = (root or self.watch_root).resolve()
        with self._lock:
            result = resolve_duplicate_replace_old(
                Path(dup_path),
                Path(existing_path),
                watch_dir,
                db=self.db,
                use_recycle_bin=use_recycle_bin,
            )
            if result.get("ok"):
                self.db.checkpoint()
                logging.info(
                    "Replaced older copy %s with newer duplicate %s",
                    result.get("existing_path"),
                    Path(dup_path).name,
                )
            return result

    def delete_duplicate_and_locate_old(
        self,
        dup_path: Path | str,
        existing_path: Path | str,
        *,
        root: Path | None = None,
        use_recycle_bin: bool = True,
    ) -> dict[str, Any]:
        """Delete the newly downloaded duplicate and return the verified path to the old copy."""
        watch_dir = (root or self.watch_root).resolve()
        with self._lock:
            result = resolve_duplicate_delete_new_locate_old(
                Path(dup_path),
                Path(existing_path),
                watch_dir,
                db=self.db,
                use_recycle_bin=use_recycle_bin,
            )
            if result.get("ok"):
                self.db.checkpoint()
                logging.info(
                    "Deleted duplicate %s; locating older copy at %s",
                    Path(dup_path).name,
                    result.get("existing_path"),
                )
            return result

    def keep_both_duplicate(
        self,
        dup_path: Path | str,
        existing_path: Path | str,
        *,
        root: Path | None = None,
    ) -> dict[str, Any]:
        """Keep both files by moving the quarantined duplicate next to the older copy."""
        watch_dir = (root or self.watch_root).resolve()
        with self._lock:
            result = resolve_duplicate_keep_both(
                Path(dup_path),
                Path(existing_path),
                watch_dir,
                db=self.db,
            )
            if result.get("ok"):
                self.db.checkpoint()
                logging.info(
                    "Kept both files: %s alongside %s",
                    result.get("final_path"),
                    result.get("existing_path"),
                )
            return result

    def scan_detox_now(self, old_days: int = 30, root: Path | None = None) -> dict[str, Any]:
        """Scan ``watch_root`` for old installers and empty directories."""
        watch_dir = (root or self.watch_root).resolve()
        return scan_detox_candidates(watch_dir, old_installer_days=old_days)

    def delete_detox_installers(
        self,
        paths: list[Path | str],
        *,
        use_recycle_bin: bool = True,
    ) -> dict[str, Any]:
        """Move selected old installers to Recycle Bin (strictly inside ``watch_root``)."""
        watch_dir = self.watch_root.resolve()
        res = delete_files_safely(
            paths,
            watch_root=watch_dir,
            confine_dir=watch_dir,
            use_recycle_bin=use_recycle_bin,
            data_dir=self.paths.data_dir,
        )
        if res["deleted"]:
            self.db.mark_orphaned_by_dest(res["deleted"])
            self.db.checkpoint()
        return res

    def prune_detox_folders(self, folder_paths: list[str]) -> dict[str, Any]:
        """Remove empty directories inside ``watch_root``."""
        return prune_empty_folders(folder_paths, self.watch_root.resolve())

    def delete_duplicate_files(
        self,
        paths: list[Path | str],
        *,
        use_recycle_bin: bool = True,
        on_progress: ProgressCallback | None = None,
    ) -> dict[str, Any]:
        """Safely remove selected duplicate files confined strictly inside ``Duplicates``."""
        watch_dir = self.watch_root.resolve()
        dup_root = watch_dir / DUPLICATES_DIR
        res = delete_files_safely(
            paths,
            watch_root=watch_dir,
            confine_dir=dup_root,
            use_recycle_bin=use_recycle_bin,
            data_dir=self.paths.data_dir,
            on_progress=on_progress,
        )
        if res["deleted"]:
            self.db.mark_orphaned_by_dest(res["deleted"])
            self.db.checkpoint()
            # Clean up any empty monthly subfolders inside Duplicates
            if dup_root.is_dir():
                for subdir in sorted(
                    [p for p in dup_root.rglob("*") if p.is_dir()],
                    key=lambda p: len(p.parts),
                    reverse=True,
                ):
                    try:
                        if not any(subdir.iterdir()):
                            subdir.rmdir()
                    except OSError:
                        pass
        return res

    def delete_watch_files(
        self,
        paths: list[Path | str],
        *,
        use_recycle_bin: bool = True,
        on_progress: ProgressCallback | None = None,
    ) -> dict[str, Any]:
        """Safely delete selected files inside ``watch_root`` (via Recycle Bin on Windows)."""
        watch_dir = self.watch_root.resolve()
        res = delete_files_safely(
            paths,
            watch_root=watch_dir,
            confine_dir=watch_dir,
            use_recycle_bin=use_recycle_bin,
            data_dir=self.paths.data_dir,
            on_progress=on_progress,
        )
        if res["deleted"]:
            for deleted_str in res["deleted"]:
                self._clear_busy(Path(deleted_str))
            self.db.mark_orphaned_by_dest(res["deleted"])
            self.db.checkpoint()
        return res

    _PROJECT_MARKER_NAMES: frozenset[str] = frozenset(
        {".git", ".gitignore", ".gitattributes", "pyproject.toml", "package.json", "cargo.toml", "cmakelists.txt"}
    )
    _HIST_MANAGED_SUBFOLDERS: frozenset[str] = frozenset(
        {
            r"audio\wav",
            r"audio\mp3",
            r"audio\m4a",
            r"videos\mp4",
            r"videos\mov",
            r"images\vector",
            r"images\camera",
            r"images\photos",
            r"images\renders",
            r"code\web",
            r"code\c and c++",
            r"code\data",
            r"code\logs",
            r"code\python",
            r"code\scripts & firmware",
            r"3d models\fusion 360",
            r"3d models\step",
            r"3d models\g-code",
            r"cad\cam & cnc toolpaths",
            r"documents\school",
            r"documents\career",
            r"documents\receipts & invoices",
        }
    )

    _BUNDLE_COMPANION_EXTS: frozenset[str] = frozenset(
        {".dll", ".pak", ".xp3", ".pck", ".asar", ".unity3d", ".rpa", ".rgss3a", ".winmd", ".sig"}
    )
    _BUNDLE_COMPANION_DIRS: frozenset[str] = frozenset(
        {"data", "savedata", "save", "saves", "locales", "resources", "www", "mono", "assets"}
    )

    @classmethod
    def _is_project_or_bundle_dir(cls, dir_path: Path) -> bool:
        try:
            folder_stem = dir_path.name.lower()
            parent_name = dir_path.parent.name.lower() if dir_path.parent else ""
            if parent_name in ("games", "portable apps", "extracted"):
                return True
            has_exe = False
            has_bundle_companion = False
            with os.scandir(dir_path) as it:
                for entry in it:
                    ename = entry.name.lower()
                    if ename in cls._PROJECT_MARKER_NAMES:
                        return True
                    if entry.is_file(follow_symlinks=False):
                        # Arduino sketch folder requires <Folder>/<Folder>.ino to stay together
                        if ename == f"{folder_stem}.ino":
                            return True
                        ext = Path(ename).suffix.lower()
                        if ext in (".exe", ".app"):
                            has_exe = True
                        elif ext in cls._BUNDLE_COMPANION_EXTS or ename in ("readme.txt", "config.ini", "settings.ini"):
                            has_bundle_companion = True
                    elif entry.is_dir(follow_symlinks=False) and ename in cls._BUNDLE_COMPANION_DIRS:
                        has_bundle_companion = True
            if has_exe and has_bundle_companion:
                return True
        except OSError:
            return False
        return False

    @classmethod
    def _managed_relative_folders(cls, *configs: Config) -> set[str]:
        """Return all lowercase ``\\\\``-normalized managed folder paths and parent prefixes."""
        rels: set[str] = set()

        def _add_path(raw: str) -> None:
            norm = str(raw or "").replace("/", "\\").strip("\\ ").lower()
            if not norm or norm in ("duplicates", "_duplicates"):
                return
            parts = [p.strip() for p in norm.split("\\") if p.strip()]
            for i in range(1, len(parts) + 1):
                rels.add("\\".join(parts[:i]))

        for ext, cat in DEFAULT_CATEGORY_MAP.items():
            _add_path(cat)
            sub = DEFAULT_TYPE_SUBFOLDERS.get(ext, "")
            if cat and sub:
                _add_path(f"{cat}\\{sub}")
        for tpl in PREMADE_FOLDER_CATALOG:
            tname = str(tpl.get("name", "")).strip()
            pname = str(tpl.get("parent_name", "")).strip()
            _add_path(f"{pname}\\{tname}" if pname else tname)
        for pkey, groups in TIER2_SUGGESTIONS_BY_PARENT.items():
            _add_path(pkey)
            for items in groups.values():
                for sug in items:
                    sname = str(sug.get("name", "")).strip()
                    if sname:
                        _add_path(f"{pkey}\\{sname}")
        for hist in cls._HIST_MANAGED_SUBFOLDERS:
            _add_path(hist)

        for cfg in configs:
            if cfg.default_folder:
                _add_path(cfg.default_folder)
            for ext, cat in cfg.category_map.items():
                _add_path(cat)
                sub = cfg.type_subfolders.get(ext, "")
                if cat and sub:
                    _add_path(f"{cat}\\{sub}")
            for rule in cfg.rules:
                _add_path(rule.destination)
            for folder in architecture_from_config(cfg).all_target_folders():
                _add_path(folder)

        rels.discard("")
        rels.discard("_duplicates")
        rels.discard("duplicates")
        return rels

    @staticmethod
    def _managed_root_names(*configs: Config) -> set[str]:
        roots: set[str] = set()
        for cat in DEFAULT_CATEGORY_MAP.values():
            roots.add(cat.split("\\")[0].strip().lower())
        for cfg in configs:
            if cfg.default_folder:
                roots.add(cfg.default_folder.split("\\")[0].strip().lower())
            for val in cfg.category_map.values():
                top = val.split("\\")[0].strip().lower()
                if top:
                    roots.add(top)
            for rule in cfg.rules:
                top = rule.destination.split("\\")[0].strip().lower()
                if top:
                    roots.add(top)
            if isinstance(cfg.architecture, dict):
                for item in cfg.architecture.get("nodes", []):
                    if isinstance(item, dict) and int(item.get("tier", 1)) == 1:
                        nm = str(item.get("name", "")).strip().lower()
                        if nm:
                            roots.add(nm)
        roots.discard("")
        roots.discard("_duplicates")
        roots.discard("duplicates")
        return roots

    def preview_architecture_shift(
        self,
        target_config: Config,
        root: Path | None = None,
        *,
        on_progress: ProgressCallback | None = None,
    ) -> dict[str, Any]:
        """Compute files to shift (top-level + managed folders) and folders created for ``target_config``."""
        with self._lock:
            cur_cfg = self.config
            watch_dir = (root or target_config.resolved_watch_folder(self.paths)).resolve()

        arch = architecture_from_config(target_config)
        all_folders = arch.all_target_folders()
        surviving_arch_lower = {f.replace("/", "\\").strip("\\").lower() for f in all_folders}
        format_sub_names_lower = {sub.lower() for sub in DEFAULT_TYPE_SUBFOLDERS.values()} | {
            sub.lower() for sub in target_config.type_subfolders.values()
        }
        planned: list[dict[str, Any]] = []
        folders_needed: list[str] = []

        if not watch_dir.is_dir():
            return {"moves_planned": [], "folders_to_create": [], "architecture_folders": all_folders}

        if on_progress is not None:
            on_progress(0, 0, f"Listing files in {watch_dir.name}...")

        self.refresh_project_uses()
        candidates: list[tuple[Path, bool]] = []
        with os.scandir(watch_dir) as it:
            top_entries = sorted(list(it), key=lambda e: e.name.lower())

        # 1. Top-level loose files in Downloads
        for entry in top_entries:
            if entry.is_file():
                candidates.append((Path(entry.path), True))

        # 2. Files currently inside known managed category/rule folders
        managed = self._managed_root_names(cur_cfg, target_config)
        managed_rels = self._managed_relative_folders(cur_cfg, target_config)
        for entry in top_entries:
            if not entry.is_dir() or entry.name.startswith((".", "_")):
                continue
            if entry.name.lower() not in managed:
                continue
            for dirroot, dirnames, filenames in os.walk(entry.path):
                cur_rel = str(Path(dirroot).relative_to(watch_dir)).replace("/", "\\").lower()
                dirnames[:] = sorted(
                    [
                        d
                        for d in dirnames
                        if not d.startswith((".", "_"))
                        and f"{cur_rel}\\{d.lower()}" in managed_rels
                        and not self._is_project_or_bundle_dir(Path(dirroot) / d)
                    ],
                    key=str.lower,
                )
                filenames.sort(key=str.lower)
                root_p = Path(dirroot)
                for fname in filenames:
                    candidates.append((root_p / fname, False))

        total_candidates = len(candidates)
        seen_paths: set[str] = set()
        for idx, (fpath, is_top_level) in enumerate(candidates, start=1):
            if on_progress is not None and (idx == 1 or idx % 500 == 0 or idx == total_candidates):
                on_progress(idx, max(1, total_candidates), fpath.name)

            key_path = os.path.normcase(os.path.abspath(fpath))
            if key_path in seen_paths:
                continue
            seen_paths.add(key_path)

            try:
                cand = candidate_from_path(fpath, lazy_zone=True)
                dec = evaluate(cand, target_config, include_trace=False)
                if dec.action != "move" or dec.relative_dest is None:
                    continue
                if is_top_level and self._is_3mf_held(fpath, target_config):
                    continue
                if self.project_hold(fpath, dec, target_config):
                    continue

                dest_candidate = watch_dir.joinpath(
                    *[p for p in str(dec.relative_dest).replace("\\", "/").split("/") if p not in ("", ".")]
                )
                if os.path.normcase(str(dest_candidate)) == key_path:
                    continue

                resolved = fpath.resolve()
                dest_full = dest_candidate.resolve()
                if dest_full == resolved:
                    continue

                src_rel = str(resolved.relative_to(watch_dir))
                dest_rel = str(dec.relative_dest)

                # Protect files already inside a surviving curated topic/project subfolder
                # (e.g. "Documents\School & Coursework" or "Documents\Bills & Receipts")
                # from being demoted back into a generic extension bucket ("Documents\PDF").
                if not is_top_level and dec.match_type != "rule":
                    cur_rel_dir = str(Path(src_rel).parent).replace("/", "\\").strip("\\")
                    cur_parts = [p for p in cur_rel_dir.split("\\") if p and p != "."]
                    if (
                        len(cur_parts) >= 2
                        and cur_rel_dir.lower() in surviving_arch_lower
                        and cur_parts[-1].lower() not in format_sub_names_lower
                    ):
                        continue
            except (OSError, ValueError) as exc:
                logging.warning("Architecture preview skipped %s: %s", fpath, exc)
                continue
            rel_parent = str(dec.relative_dest.parent)
            if rel_parent and rel_parent != "." and rel_parent not in folders_needed:
                folders_needed.append(rel_parent)
            planned.append(
                {
                    "src": resolved,
                    "dest": dest_full,
                    "src_rel": src_rel,
                    "dest_rel": dest_rel,
                    "decision": dec,
                    "source_url": cand.ensure_source_url(),
                }
            )

        if on_progress is not None and total_candidates > 0:
            on_progress(total_candidates, total_candidates, "Scan complete")

        return {
            "moves_planned": planned,
            "folders_to_create": folders_needed,
            "architecture_folders": all_folders,
        }

    def apply_architecture_and_shift(
        self,
        target_config: Config,
        *,
        shift_files: bool = True,
        create_empty_folders: bool = False,
        batch_prefix: str = "arch",
        precomputed_plan: dict[str, Any] | None = None,
        on_progress: ProgressCallback | None = None,
    ) -> dict[str, Any]:
        """Persist ``target_config`` and shift existing managed/top-level files into their expected folders."""
        if on_progress is not None:
            on_progress(0, 0, "Planning folder shift...")
        with self._lock:
            prev_cfg = copy.deepcopy(self.config)
            watch_dir = target_config.resolved_watch_folder(self.paths)
            managed_before = self._managed_root_names(prev_cfg, target_config)

        plan = (
            precomputed_plan
            if precomputed_plan is not None
            else self.preview_architecture_shift(target_config, root=watch_dir, on_progress=on_progress)
        )
        batch_id = f"{batch_prefix}-{uuid.uuid4().hex[:8]}"
        self._config_undo_stack.append((batch_id, prev_cfg))

        self.update_config(target_config)
        watch_dir.mkdir(parents=True, exist_ok=True)

        folders_created = 0
        if create_empty_folders:
            for rel_folder in plan["architecture_folders"]:
                target_sub = (watch_dir / rel_folder).resolve()
                if not target_sub.exists():
                    target_sub.mkdir(parents=True, exist_ok=True)
                    folders_created += 1

        moved: list[dict[str, Any]] = []
        if shift_files:
            self.refresh_project_uses(max_age=60.0, before_move=True)
            planned = [
                item for item in plan["moves_planned"]
                if not self.project_hold(Path(item["src"]), item["decision"], target_config)
            ]
            total = len(planned)
            for idx, item in enumerate(planned, start=1):
                if on_progress is not None:
                    on_progress(idx - 1, total, Path(item["src"]).name)
                try:
                    rec = execute_move(
                        item["src"],
                        item["decision"],
                        batch_id=batch_id,
                        db=self.db,
                        watch_root=watch_dir,
                        settle_seconds=0.0,
                        source_url=str(item.get("source_url") or ""),
                    )
                except OSError as exc:
                    logging.warning("Architecture shift skipped %s: %s", item["src"], exc)
                    continue
                if rec is not None:
                    moved.append(rec)
            if on_progress is not None and total > 0:
                on_progress(total, total, "Complete")

            # Remove now-empty old managed directories cleanly (never touch Duplicates or unmanaged dirs)
            if watch_dir.is_dir():
                for sub_root in list(watch_dir.iterdir()):
                    if not sub_root.is_dir() or sub_root.name.lower() not in managed_before:
                        continue
                    try:
                        subdirs = [p for p in sub_root.rglob("*") if p.is_dir()] + [sub_root]
                    except OSError:
                        continue
                    for dirpath in sorted(subdirs, key=lambda p: len(p.parts), reverse=True):
                        try:
                            if not any(dirpath.iterdir()):
                                dirpath.rmdir()
                        except OSError:
                            pass

        self._finish_moves(batch_id, moved)

        return {
            "batch_id": batch_id if moved else "",
            "config_undo_id": batch_id,
            "moved": moved,
            "shifted_count": len(moved),
            "folders_created": folders_created,
        }

    def merge_folders_on_disk(
        self,
        source_rel: str,
        target_rel: str,
        *,
        root: Path | None = None,
        on_progress: ProgressCallback | None = None,
    ) -> dict[str, Any]:
        """Move the folder ``source_rel`` to ``target_rel`` inside Downloads with Undo support.

        When there is nothing at ``target_rel`` yet (a rename, or a move into another
        folder) the whole folder moves in one step: one entry in the history, however
        many files are inside, and everything stays together. Combining with a folder
        that exists goes file by file, and so does a folder that can't move as one
        because a file in it is open.
        """
        watch_dir = (root or self.watch_root).resolve()
        src_clean = to_relative_dest(source_rel, fallback="")
        dst_clean = to_relative_dest(target_rel, fallback="")
        if not src_clean or not dst_clean:
            return {"ok": False, "error": "Invalid source or target folder", "moved": [], "moved_count": 0}
        src_parts = [x for x in str(src_clean).replace("/", "\\").split("\\") if x]
        dst_parts = [x for x in str(dst_clean).replace("/", "\\").split("\\") if x]
        src_dir = watch_dir.joinpath(*src_parts).resolve()
        dst_dir = watch_dir.joinpath(*dst_parts).resolve()
        if (
            src_dir == watch_dir
            or not is_under_watch_root(src_dir, watch_dir)
            or not is_under_watch_root(dst_dir, watch_dir)
            or src_dir.as_posix().lower() == dst_dir.as_posix().lower()
        ):
            return {"ok": False, "error": "Invalid folder path inside watch folder", "moved": [], "moved_count": 0}

        if not src_dir.is_dir():
            return {"ok": True, "batch_id": "", "moved": [], "moved_count": 0}

        batch_id = f"merge-{uuid.uuid4().hex[:8]}"
        if not dst_dir.exists():
            try:
                whole = execute_folder_move(
                    src_dir,
                    dst_dir,
                    batch_id=batch_id,
                    db=self.db,
                    watch_root=watch_dir,
                    reason=f"Moved folder '{src_clean}' to '{dst_clean}'",
                    matched_rule="Folder Move",
                )
            except OSError as exc:
                logging.info("Moving %s file by file, it could not move in one step: %s", src_dir, exc)
            else:
                if whole["status"] == FOLDER_MOVED:
                    self.db.checkpoint()
                    n = int(whole["file_count"])
                    if on_progress is not None and n > 0:
                        on_progress(n, n, "Complete")
                    return {"ok": True, "batch_id": batch_id, "moved": [], "moved_count": n}

        files = [p for p in sorted(src_dir.rglob("*"), key=lambda x: x.as_posix().lower()) if p.is_file()]
        total = len(files)
        moved: list[dict[str, Any]] = []
        stayed: list[str] = []  # open in another program
        for idx, fp in enumerate(files, start=1):
            if on_progress is not None:
                on_progress(idx - 1, total, fp.name)
            sub_rel = fp.relative_to(src_dir)
            decision = RouteDecision(
                action="move",
                relative_dest=Path(*dst_parts) / sub_rel,
                reason=f"Merged folder '{src_clean}' into '{dst_clean}'",
                matched_rule="Folder Merge",
                match_type="merge",
            )
            try:
                rec = execute_move(
                    fp,
                    decision,
                    batch_id=batch_id,
                    db=self.db,
                    watch_root=watch_dir,
                    settle_seconds=0.0,
                    look_for_renamed=False,  # what is in the folder stays in the folder
                )
            except OSError as exc:
                logging.warning("Folder merge skipped %s: %s", fp, exc)
                stayed.append(str(fp))
                continue
            if rec is not None:
                moved.append(rec)
            elif fp.exists():
                stayed.append(str(fp))

        if on_progress is not None and total > 0:
            on_progress(total, total, "Complete")

        for dirpath in sorted(
            [p for p in src_dir.rglob("*") if p.is_dir()] + [src_dir],
            key=lambda p: len(p.parts),
            reverse=True,
        ):
            try:
                if dirpath.is_dir() and not any(dirpath.iterdir()):
                    dirpath.rmdir()
            except OSError:
                pass

        self._finish_moves(batch_id, moved)

        return {
            "ok": True,
            "batch_id": batch_id if moved else "",
            "moved": moved,
            "moved_count": len(moved),
            "stayed": stayed,
        }

    # ------------------------------------------------------------------
    # Planned moves: one plan for the preview and the move that follows it
    # ------------------------------------------------------------------
    def hold_reason(self, path: Path, cfg: Config | None = None, *, now: float | None = None) -> str:
        """Why ``path`` should stay where it is for now, or "" when it can move.

        The same checks the watcher makes: a file still being written, a 3D print
        file inside its hold, a file a running slicer lists, a file open elsewhere,
        a file an Adobe project uses, and a project that is open in Premiere Pro.
        """
        cfg = cfg or self.config
        for_project = self._needed_by_adobe(path, cfg)
        if for_project:
            return for_project
        ref = time.time() if now is None else now
        try:
            if ref - path.stat().st_mtime < 5.0:
                return move_plan.HOLD_STILL_SAVING
        except OSError:
            return move_plan.HOLD_STILL_SAVING
        if self._is_3mf_held(path, cfg, now=ref):
            try:
                age_days = (ref - path.stat().st_mtime) / 86400.0
            except OSError:
                age_days = 0.0
            if cfg.hold_3mf_days > 0 and age_days < cfg.hold_3mf_days:
                return move_plan.hold_kept_days(int(cfg.hold_3mf_days))
            return move_plan.hold_waiting_for("your slicer")
        slicer = slicer_sync.open_in_running_slicer(path)
        if slicer:
            return move_plan.hold_waiting_for(slicer)
        if is_file_locked(path):
            return move_plan.HOLD_OPEN
        return ""

    def _inside(self, path: Path, watch_dir: Path) -> bool:
        """True when ``path`` really lives in ``watch_dir`` (a junction or link out does not count)."""
        try:
            return is_under_watch_root(path.resolve(), watch_dir)
        except OSError:
            return False

    def _rel_dir(self, rel: str, watch_dir: Path) -> Path | None:
        clean = to_relative_dest(rel, fallback="")
        if not clean:
            return None
        cand = watch_dir.joinpath(*[p for p in str(clean).replace("\\", "/").split("/") if p])
        try:
            real = cand.resolve()
        except OSError:
            return None
        if not cand.is_dir() or real == watch_dir or not is_under_watch_root(real, watch_dir):
            return None  # missing, or a junction that leads outside Downloads
        return cand

    def plan_fill(
        self,
        folder_rels: list[str] | str,
        *,
        cfg: Config | None = None,
        also_from: list[str] | None = None,
        sources: list[Path] | None = None,
        root: Path | None = None,
    ) -> move_plan.MovePlan:
        """Work out which files would move into ``folder_rels`` now. Reads the disk; moves nothing.

        Looks at the top of Downloads, the parent of a folder inside another, Other,
        each folder in ``also_from`` and each file in ``sources``. Every source has to
        resolve inside Downloads. ``cfg`` lets a preview plan with settings that are
        not saved yet. Files the watcher would hold back are listed in ``held``.
        """
        with self._lock:
            cfg = cfg or self.config
        watch_dir = (root or self.watch_root).resolve()
        rels = [folder_rels] if isinstance(folder_rels, str) else list(folder_rels)
        wants: list[str] = []
        spelled: list[str] = []  # as written, for finding the folders on a case-sensitive disk
        for rel in rels:
            clean = to_relative_dest(rel, fallback="")
            if clean:
                joined = "/".join(p for p in str(clean).replace("\\", "/").split("/") if p)
                spelled.append(joined)
                wants.append(joined.lower())
        plan = move_plan.MovePlan(root=str(watch_dir), folders=[str(r) for r in rels])
        if not wants or not watch_dir.is_dir():
            return plan
        look_in: list[Path] = [watch_dir]
        for want in spelled:
            parts = want.split("/")
            if len(parts) > 1:
                parent = self._rel_dir("\\".join(parts[:-1]), watch_dir)
                if parent is not None:
                    look_in.append(parent)
        for extra in [*(also_from or []), cfg.default_folder]:
            d = self._rel_dir(extra, watch_dir)
            if d is not None and all(d.resolve() != x.resolve() for x in look_in):
                look_in.append(d)
        files: list[Path] = []
        for base in look_in:
            try:
                files += sorted((e for e in base.iterdir() if e.is_file() and not e.is_symlink()), key=lambda q: q.name.lower())
            except OSError:
                continue
        for extra_file in sources or []:
            ef = Path(extra_file)
            if ef.is_file() and not ef.is_symlink():
                files.append(ef)
        seen: set[str] = set()
        now = time.time()
        for entry in files:
            key = str(entry).lower()
            if key in seen:
                continue
            seen.add(key)
            if not self._inside(entry, watch_dir):
                continue
            try:
                rel_parent = entry.resolve().parent.relative_to(watch_dir)
            except (OSError, ValueError):
                continue
            from_rel = "\\".join(rel_parent.parts)
            cand = candidate_from_path(entry)
            decision = evaluate(cand, cfg, include_trace=False)
            if decision.action != "move" or decision.relative_dest is None:
                continue
            dest_folder = move_plan.rel_folder(decision.relative_dest).replace("\\", "/").lower()
            if not any(dest_folder == w or dest_folder.startswith(w + "/") for w in wants):
                continue
            if dest_folder == from_rel.replace("\\", "/").lower():
                continue  # already there
            item = move_plan.PlannedMove(
                src=str(entry),
                from_folder=from_rel,
                decision=decision,
                stamp=move_plan.FileStamp.of(entry),
                source_url=cand.source_url,
                hold=self.project_hold(entry, decision, cfg) or self.hold_reason(entry, cfg, now=now),
            )
            (plan.held if item.hold else plan.moves).append(item)
        return plan

    def execute_move_plan(
        self,
        plan: move_plan.MovePlan,
        *,
        on_progress: ProgressCallback | None = None,
        create_folders: bool = True,
        batch_prefix: str = "fill",
    ) -> dict[str, Any]:
        """Move exactly the files in ``plan.moves``, each checked again first.

        A file that is gone, was changed or replaced since the plan, now sits
        outside Downloads, or is now held, is skipped and listed in ``skipped``.
        Files that arrived after the plan are never added.
        """
        watch_dir = Path(plan.root).resolve() if plan.root else self.watch_root.resolve()
        out: dict[str, Any] = {"ok": True, "batch_id": "", "moved": [], "moved_count": 0, "skipped": [], "created": False}
        if not watch_dir.is_dir():
            out["ok"] = False
            return out
        if create_folders:
            for rel in plan.folders:
                clean = to_relative_dest(rel, fallback="")
                if not clean:
                    continue
                d = watch_dir.joinpath(*[p for p in str(clean).replace("\\", "/").split("/") if p])
                if not is_under_watch_root(d.parent.resolve() / d.name, watch_dir):
                    continue
                if not d.exists():
                    try:
                        d.mkdir(parents=True, exist_ok=True)
                        out["created"] = True
                    except OSError as exc:
                        logging.warning("Could not create folder %s: %s", d, exc)
        with self._lock:
            cfg = self.config
        self.refresh_project_uses(max_age=60.0, before_move=True)
        batch_id = f"{batch_prefix}-{uuid.uuid4().hex[:8]}"
        moved: list[dict[str, Any]] = []
        total = len(plan.moves)
        for idx, item in enumerate(plan.moves, start=1):
            src = Path(item.src)
            if on_progress is not None:
                on_progress(idx - 1, total, src.name)
            why = ""
            if not src.is_file() or src.is_symlink():
                why = "It is no longer there."
            elif not self._inside(src, watch_dir):
                why = "It is no longer inside Downloads."
            elif item.stamp is None or move_plan.FileStamp.of(src) != item.stamp:
                why = "It changed after the preview."
            else:
                hold = self.hold_reason(src, cfg)
                if hold:
                    why = hold
            if why:
                out["skipped"].append({"src": item.src, "why": why})
                continue
            try:
                rec = execute_move(
                    src,
                    item.decision,
                    batch_id=batch_id,
                    db=self.db,
                    watch_root=watch_dir,
                    settle_seconds=0.0,
                    source_url=item.source_url,
                )
            except OSError as exc:
                logging.warning("Planned move skipped %s: %s", src, exc)
                out["skipped"].append({"src": item.src, "why": "It could not be moved."})
                continue
            if rec is None:
                out["skipped"].append({"src": item.src, "why": "It could not be moved."})
            else:
                moved.append(rec)
        if on_progress is not None and total > 0:
            on_progress(total, total, "Complete")
        self._finish_moves(batch_id, moved)
        out.update({"batch_id": batch_id if moved else "", "moved": moved, "moved_count": len(moved)})
        return out

    # ------------------------------------------------------------------
    # Other places (folders outside Downloads) and Downloads as an inbox
    # ------------------------------------------------------------------
    def find_ready_to_move_on(self, *, now: float | None = None) -> list[other_places.ReadyItem]:
        """Files in Downloads ready to move on to one of the person's other places. Reads only."""
        with self._lock:
            cfg = self.config
        self.refresh_project_uses()
        ready = other_places.find_ready(
            cfg, self.watch_root, now=now, skip_dir=self._is_project_or_bundle_dir, read_url=read_zone_url
        )
        return [item for item in ready if not self.project_using(Path(item.src), cfg)]

    def move_on_to_places(
        self,
        items: list[other_places.ReadyItem],
        *,
        on_progress: ProgressCallback | None = None,
    ) -> dict[str, Any]:
        """Move exactly these files to their places, each checked again first. One batch, one Undo.

        A file that is gone, changed since it was listed, is now held (open, still
        saving, waiting for a slicer) or whose place can't be reached is skipped.
        The place folders are never made.
        """
        watch_dir = self.watch_root.resolve()
        with self._lock:
            cfg = self.config
        known = {p.path: p for p in cfg.other_places}
        out: dict[str, Any] = {"ok": True, "batch_id": "", "moved": [], "moved_count": 0, "skipped": []}
        self.refresh_project_uses(max_age=60.0, before_move=True)
        batch_id = f"inbox-{uuid.uuid4().hex[:8]}"
        moved: list[dict[str, Any]] = []
        total = len(items)
        for idx, item in enumerate(items, start=1):
            src = Path(item.src)
            if on_progress is not None:
                on_progress(idx - 1, total, src.name)
            place = known.get(item.place_path)
            why = ""
            try:
                st = os.stat(src, follow_symlinks=False)
            except OSError:
                st = None
            if st is None or not src.is_file() or src.is_symlink():
                why = "It is no longer there."
            elif not self._inside(src, watch_dir):
                why = "It is no longer inside Downloads."
            elif int(st.st_mtime_ns) != item.mtime_ns or int(st.st_size) != item.size:
                why = "It changed after the list was made."
            elif place is None or not place.enabled:
                why = "That place was taken off your list."
            elif not other_places.is_reachable(place):
                why = f"{place.name} can't be reached right now."
            else:
                why = self.hold_reason(src, cfg)
            if why:
                out["skipped"].append({"src": item.src, "why": why})
                continue
            assert place is not None
            decision = RouteDecision(
                action="move",
                relative_dest=Path(*other_places.place_subpath(place, item.rel_folder, src.name)),
                reason=f"Moved on to {place.name}, outside Downloads",
                matched_rule=f"Other place: {place.name}",
                match_type="rule",
            )
            try:
                rec = execute_move(
                    src,
                    decision,
                    batch_id=batch_id,
                    db=self.db,
                    watch_root=watch_dir,
                    settle_seconds=0.0,
                    dest_root=Path(place.path),
                    look_for_renamed=False,
                )
            except OSError as exc:
                logging.warning("Could not move %s on to %s: %s", src, place.path, exc)
                out["skipped"].append({"src": item.src, "why": "It could not be moved."})
                continue
            if rec is None:
                out["skipped"].append({"src": item.src, "why": "It could not be moved."})
            else:
                moved.append(rec)
        if on_progress is not None and total > 0:
            on_progress(total, total, "Complete")
        self._finish_moves(batch_id, moved)
        out.update({"batch_id": batch_id if moved else "", "moved": moved, "moved_count": len(moved)})
        return out

    def combine_twin_folders(
        self,
        keep: str,
        other: str,
        *,
        on_progress: ProgressCallback | None = None,
    ) -> dict[str, Any]:
        """Put the folder ``other`` together with ``keep`` (the same folder kept twice). One batch, one Undo.

        Read again from disk just before anything moves (``twin_folders.plan_combine``):
        files only in ``other`` move into ``keep`` at the same place inside; exact
        copies (whole contents compared) go to the app's own Kept copies space, never
        to Downloads › Duplicates; files with the same name but other contents, and
        cloud-only files, stay where they are. Nothing is replaced or deleted. Folders
        the move left truly empty inside ``other`` are removed and listed in
        ``removed_dirs`` so Undo can make them again.
        """
        from download_sorter import twin_folders

        out: dict[str, Any] = {
            "ok": True, "batch_id": "", "moved": [], "moved_count": 0, "kept_copies": 0,
            "conflicts": [], "online_only": [], "skipped": [], "removed_dirs": [],
        }
        try:
            kr, orr = Path(keep).resolve(), Path(other).resolve()
        except OSError:
            out["ok"] = False
            return out
        home = Path.home().resolve()
        data_dir = self.paths.data_dir.resolve()
        bad = (
            not kr.is_dir() or not orr.is_dir() or kr == orr or kr in orr.parents or orr in kr.parents
            or orr in (home, self.watch_root.resolve()) or orr in home.parents or len(orr.parts) < 3
            or data_dir == orr or data_dir in orr.parents or orr in data_dir.parents
        )
        if bad:
            out["ok"] = False
            return out
        self.refresh_project_uses(max_age=60.0, before_move=True)
        plan = twin_folders.plan_combine(kr, orr)
        out["conflicts"] = list(plan.conflicts)
        out["online_only"] = list(plan.online_only)
        batch_id = f"twins-{uuid.uuid4().hex[:8]}"
        kept_batch = twin_folders.kept_copies_root(self.paths.data_dir) / batch_id
        kept_dir: Path | None = None
        if plan.copies:
            kept_dir = twin_folders.start_kept_batch(self.paths.data_dir, batch_id, kr, orr) / orr.name
            kept_dir.mkdir(parents=True, exist_ok=True)
        moved: list[dict[str, Any]] = []
        jobs = [(src, rel, False) for src, rel in plan.moves] + [(src, rel, True) for src, rel in plan.copies]
        total = len(jobs)
        for idx, (src, rel, is_copy) in enumerate(jobs, start=1):
            if on_progress is not None:
                on_progress(idx - 1, total, src.name)
            why = self._needed_by_adobe(src) or (move_plan.HOLD_OPEN if is_file_locked(src) else "")
            if why:
                out["skipped"].append({"src": str(src), "why": why})
                continue
            parts = [p for p in rel.split("/") if p]
            target_root = kept_dir if is_copy else kr
            if target_root is None:
                continue
            if not is_copy and kr.joinpath(*parts).exists():
                out["conflicts"].append(rel)  # something arrived there since the plan: keep both, decide later
                continue
            decision = RouteDecision(
                action="move",
                relative_dest=Path(*parts),
                reason=(
                    f"An exact copy of a file in {kr.name}, kept for {twin_folders.KEPT_COPIES_DAYS} days"
                    if is_copy
                    else f"Put together with {kr.name} in {kr.parent}"
                ),
                matched_rule="Same folder in two places",
                match_type="rule",
            )
            try:
                rec = execute_move(
                    src,
                    decision,
                    batch_id=batch_id,
                    db=self.db,
                    watch_root=orr,
                    settle_seconds=0.0,
                    dest_root=target_root,
                    duplicates_root=kept_dir or kept_batch,
                    look_for_renamed=False,
                )
            except OSError as exc:
                logging.warning("Could not move %s: %s", src, exc)
                rec = None
            if rec is None:
                out["skipped"].append({"src": str(src), "why": "It could not be moved."})
                continue
            moved.append(rec)
            if is_copy or rec["is_duplicate"]:
                # "W2 (1).pdf" can be an exact copy of the kept "W2.pdf": it is kept aside too.
                if not (kept_batch / twin_folders.MANIFEST).is_file():
                    twin_folders.start_kept_batch(self.paths.data_dir, batch_id, kr, orr)
                out["kept_copies"] += 1
        # Take away the folders the move left truly empty, deepest first. Never one with anything in it.
        for dirpath, _dirs, _files in sorted(os.walk(orr), key=lambda t: -len(t[0])):
            here = Path(dirpath)
            try:
                if here.is_symlink() or any(True for _ in os.scandir(here)):
                    continue
                here.rmdir()
                out["removed_dirs"].append(str(here))
            except OSError:
                continue
        if on_progress is not None and total > 0:
            on_progress(total, total, "Complete")
        self._finish_moves(batch_id, moved)
        out.update({"batch_id": batch_id if moved else "", "moved": moved, "moved_count": len(moved)})
        return out

    def undo_twin_combine(self, batch_id: str, removed_dirs: list[str], *, on_progress: ProgressCallback | None = None) -> dict[str, Any]:
        """Undo one combine: make its removed folders again, then put every file back."""
        for raw in reversed(list(removed_dirs)):
            try:
                Path(raw).mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                logging.warning("Could not make %s again: %s", raw, exc)
        return self.undo_batch_id(batch_id, on_progress=on_progress)

    def undo_batch_id(self, batch_id: str, *, on_progress: ProgressCallback | None = None) -> dict[str, Any]:
        """Undo one named batch (and only that one)."""
        if not batch_id:
            return {"restored": 0, "skipped": 0, "remaining": 0}
        return undo_batch(self.db, batch_id, on_progress=on_progress)

    def place_history(self, place: other_places.OtherPlace, limit: int = 8) -> list[dict[str, Any]]:
        """The latest files the app moved into ``place`` that are still there (newest first)."""
        root = str(place.path).replace("/", "\\").rstrip("\\").lower()
        out: list[dict[str, Any]] = []
        try:
            rows = self.db.list_active_moves(1000)
        except Exception:
            rows = []
        for row in rows:
            norm = str(row.get("dest_path") or "").replace("/", "\\").lower()
            if norm.startswith(root + "\\"):
                out.append(row)
                if len(out) >= limit:
                    break
        return out

    def remove_empty_folders(self, rels: list[str]) -> dict[str, Any]:
        """Remove folders in Downloads that hold nothing at all, deepest first.

        A folder is removed only when it is truly empty at that moment: no files, no
        hidden or system files (desktop.ini stays, and so does its folder), only
        folders that are themselves removed first. Never Downloads itself and never
        anything outside it. Returns ``removed`` (paths relative to Downloads, deepest
        first, so making them again in reverse order puts them back) and ``kept``.
        """
        root = self.watch_root.resolve()
        removed: list[str] = []
        kept: list[str] = []
        for raw in rels:
            clean = to_relative_dest(raw, watch_root=root, fallback="")
            if not clean:
                continue
            top = root.joinpath(*[x for x in str(clean).replace("/", "\\").split("\\") if x]).resolve()
            if top == root or not is_under_watch_root(top, root) or not top.is_dir() or top.is_symlink():
                kept.append(str(raw))
                continue
            gone: list[str] = []
            ok = True
            for dirpath, dirnames, filenames in os.walk(top, topdown=False, followlinks=False):
                here = Path(dirpath)
                try:
                    if filenames or any(True for _ in os.scandir(here)):
                        ok = False  # something is inside: keep it, and so every folder above it
                        continue
                    if here.is_symlink() or here.name.startswith((".", "$", "~")):
                        ok = False  # a link, or a hidden or system folder: never removed
                        continue
                    here.rmdir()
                    gone.append("\\".join(here.relative_to(root).parts))
                except OSError:
                    ok = False
            removed += gone
            if not ok:
                kept.append(str(raw))
        return {"removed": removed, "kept": kept}

    def restore_empty_folders(self, rels: list[str]) -> int:
        """Make again the folders ``remove_empty_folders`` removed (Undo)."""
        root = self.watch_root.resolve()
        made = 0
        for rel in reversed(list(rels)):
            clean = to_relative_dest(rel, watch_root=root, fallback="")
            if not clean:
                continue
            target = root.joinpath(*[x for x in str(clean).replace("/", "\\").split("\\") if x]).resolve()
            if target == root or not is_under_watch_root(target, root):
                continue
            try:
                target.mkdir(parents=True, exist_ok=True)
                made += 1
            except OSError as exc:
                logging.warning("Could not make %s again: %s", target, exc)
        return made

    def _hold_where_it_lands(self, file: Path, place: Path) -> None:
        """Keep automatic sorting away from ``file`` once it is at ``place``."""
        try:
            self.db.hold_undone(place, os.stat(file))
        except OSError:
            logging.debug("Could not hold %s", place, exc_info=True)

    def evacuate_or_remove_folder_on_disk(
        self,
        source_rel: str,
        target_rel: str | None = None,
        *,
        remove_empty_dir: bool = True,
        root: Path | None = None,
        on_progress: ProgressCallback | None = None,
    ) -> dict[str, Any]:
        """Safely move files out of a removed subfolder (never deleting user files) and tidy empty dirs."""
        watch_dir = (root or self.watch_root).resolve()
        src_clean = to_relative_dest(source_rel, watch_root=watch_dir, fallback="")
        if not src_clean:
            return {"ok": False, "error": "Invalid source folder", "moved": [], "moved_count": 0, "removed_dir": False}
        src_dir = (watch_dir / src_clean).resolve()
        if src_dir == watch_dir or not is_under_watch_root(src_dir, watch_dir):
            return {"ok": False, "error": "Source folder must stay inside Downloads", "moved": [], "moved_count": 0, "removed_dir": False}
        if not src_dir.is_dir():
            return {"ok": True, "batch_id": "", "moved": [], "moved_count": 0, "removed_dir": True}

        moved: list[dict[str, Any]] = []
        batch_id = f"evacuate-{uuid.uuid4().hex[:8]}"
        if target_rel is not None:
            raw_target = str(target_rel).strip()
            if raw_target in ("", ".", "\\", "/"):
                dest_prefix = Path(".")
                dest_label = "Downloads"
            else:
                dst_clean = to_relative_dest(raw_target, watch_root=watch_dir, fallback="")
                if not dst_clean:
                    return {"ok": False, "error": "Invalid destination folder", "moved": [], "moved_count": 0, "removed_dir": False}
                dst_dir = (watch_dir / dst_clean).resolve()
                if not is_under_watch_root(dst_dir, watch_dir) or dst_dir.as_posix().lower() == src_dir.as_posix().lower():
                    return {"ok": False, "error": "Invalid destination folder", "moved": [], "moved_count": 0, "removed_dir": False}
                dest_prefix = Path(dst_clean)
                dest_label = f"Downloads\\{dst_clean}"

            files = [p for p in sorted(src_dir.rglob("*"), key=lambda x: x.as_posix().lower()) if p.is_file()]
            total = len(files)
            for idx, fp in enumerate(files, start=1):
                if on_progress is not None:
                    on_progress(idx - 1, total, fp.name)
                sub_rel = fp.relative_to(src_dir)
                rel_dest = sub_rel if str(dest_prefix) == "." else (dest_prefix / sub_rel)
                decision = RouteDecision(
                    action="move",
                    relative_dest=rel_dest,
                    reason=f"Moved from removed folder '{src_clean}' to '{dest_label}'",
                    matched_rule="Folder Removal",
                    match_type="evacuate",
                )
                # These go to Downloads because the person said so: automatic sorting leaves
                # them there, and Undo still finds them. Tidy does sort them.
                self._hold_where_it_lands(fp, watch_dir / rel_dest)
                try:
                    rec = execute_move(
                        fp,
                        decision,
                        batch_id=batch_id,
                        db=self.db,
                        watch_root=watch_dir,
                        settle_seconds=0.0,
                        look_for_renamed=False,  # what was together stays together
                    )
                except OSError as exc:
                    logging.warning("Folder evacuation skipped %s: %s", fp, exc)
                    continue
                if rec is not None:
                    moved.append(rec)
                    landed = Path(str(rec["dest_path"]))
                    if landed != watch_dir / rel_dest:
                        self._hold_where_it_lands(landed, landed)
            if on_progress is not None and total > 0:
                on_progress(total, total, "Complete")

        if remove_empty_dir:
            for dirpath in sorted(
                [p for p in src_dir.rglob("*") if p.is_dir()] + [src_dir],
                key=lambda p: len(p.parts),
                reverse=True,
            ):
                try:
                    if dirpath.is_dir() and not any(dirpath.iterdir()):
                        dirpath.rmdir()
                except OSError:
                    pass

        self._finish_moves(batch_id, moved)

        return {
            "ok": True,
            "batch_id": batch_id if moved else "",
            "moved": moved,
            "moved_count": len(moved),
            "removed_dir": not src_dir.exists(),
        }

    def undo_architecture_or_last_batch(
        self,
        *,
        on_progress: ProgressCallback | None = None,
    ) -> dict[str, Any]:
        """Undo last file batch and also restore previous Folder Architecture config if applicable."""
        if on_progress is not None:
            on_progress(0, 0, "Preparing undo...")
        res = undo_batch(self.db, on_progress=on_progress)
        config_restored = False
        if self._config_undo_stack:
            top_id, prev_cfg = self._config_undo_stack[-1]
            if res.get("batch_id") == top_id or res.get("restored", 0) == 0:
                self._config_undo_stack.pop()
                self.update_config(prev_cfg)
                config_restored = True
        res["config_restored"] = config_restored
        return res

    def why_ask_before_undo(self) -> str:
        """Why the latest moves can't be undone without asking in the app's window, or ""."""
        uses = self.project_uses_in_undo(self.db.get_batch_moves())
        return f"{adobe_projects.uses_sentence(uses)} Nothing was undone. Use Undo in Download Sorter if you still want it." if uses else ""

    def undo_last_batch(self, *, on_progress: ProgressCallback | None = None) -> dict[str, Any]:
        """Undo the latest moves for the command line or Chrome, where there is nobody to ask."""
        moves = self.db.get_batch_moves()
        self.refresh_project_uses(before_move=True)
        why = self.why_ask_before_undo()
        if not why and moves and folder_edits.owns_batch(self.paths.data_dir, str(moves[0]["batch_id"])):
            why = folder_edits.OPEN_THE_APP
        if why:
            return {"ok": False, "error": why, "restored": 0, "remaining": len(moves)}
        res = undo_batch(self.db, on_progress=on_progress)
        config_restored = False
        if self._config_undo_stack and res.get("batch_id") == self._config_undo_stack[-1][0]:
            _, prev_cfg = self._config_undo_stack.pop()
            self.update_config(prev_cfg)
            config_restored = True
        res["config_restored"] = config_restored
        return res

    def undo_single_move(
        self,
        move_id: int,
        *,
        on_progress: ProgressCallback | None = None,
    ) -> dict[str, Any]:
        if on_progress is not None:
            on_progress(0, 1, "Restoring file...")
        return undo_move(self.db, move_id, on_progress=on_progress)

    def start(self) -> None:
        if self._worker_thread is not None and self._worker_thread.is_alive():
            return
        self._stop_event.clear()
        # Settle moves a crash or kill interrupted, before anything new is sorted.
        try:
            self.db.reconcile_incomplete_moves()
        except Exception:
            logging.exception("Could not reconcile interrupted moves")
        # A copy to another drive that a crash cut short leaves only a hidden staging
        # copy in the place (the original is normally still in Downloads): settle those too.
        for place in self.config.other_places:
            base = Path(place.path)
            try:
                if not base.is_dir():
                    continue
                cleanup_orphaned_staging(base, db=self.db)
                for child in base.iterdir():
                    if child.is_dir() and not child.name.startswith("."):
                        cleanup_orphaned_staging(child, db=self.db)
            except OSError:
                continue
        for root in self.watch_roots():
            try:
                cleanup_orphaned_staging(root, db=self.db)
            except Exception:
                logging.exception("Could not clean up orphaned staging directories in %s", root)
            migrate_duplicates_folder(root, self.db)
        slicer_sync.configure(self.paths.data_dir)
        slicer_sync.flush()
        try:
            from download_sorter import twin_folders

            twin_folders.prune_kept_copies(self.paths.data_dir)
        except Exception:
            logging.exception("Could not put away old kept copies")
        try:
            self.db.prune_undo_holds()
            self.db.prune_missing_hashes()
        except Exception:
            logging.debug("Could not prune missing file hashes", exc_info=True)
        try:
            from download_sorter.chrome_bridge import chrome_manifest_path, install_chrome_native_host

            if chrome_manifest_path(self.paths.data_dir).is_file():
                install_chrome_native_host(self.paths.data_dir)
        except Exception:
            logging.debug("Chrome host auto-heal skipped", exc_info=True)
        self._start_observer()
        if self.config.quick_switcher_enabled:
            self._start_quick_switcher()
        self._worker_thread = threading.Thread(target=self._run_loop, name="sorter-v3-worker", daemon=True)
        self._worker_thread.start()
        logging.info(
            "Download Sorter v3 service started (watching top-level %s)",
            ", ".join(str(r) for r in self.watch_roots()),
        )

    def stop(self, timeout: float = 5.0) -> None:
        self._stop_event.set()
        self._wake_event.set()
        self._stop_quick_switcher()
        with self._lock:
            old_observer = self._observer
            self._observer = None
        if old_observer is not None:
            self._stop_observer(old_observer, timeout=timeout)
        if self._worker_thread is not None:
            self._worker_thread.join(timeout=timeout)
            self._worker_thread = None
        # Empty the write-ahead log so state.db is self-contained for backups/updates.
        self.db.close()
        logging.info("Download Sorter v3 service stopped")

    def _start_quick_switcher(self) -> None:
        if self.quick_switcher_monitor is not None and self.quick_switcher_monitor.is_alive():
            return
        try:
            from download_sorter.quick_switcher import QuickSwitcherMonitor

            def _on_detected(hwnd: int, data: dict[str, Any]) -> None:
                if self.on_dialog_detected is not None:
                    try:
                        self.on_dialog_detected(hwnd, data)
                    except Exception as exc:
                        logging.debug("Error in on_dialog_detected: %s", exc)

            self.quick_switcher_monitor = QuickSwitcherMonitor(
                on_dialog_detected=_on_detected,
                data_dir=self.paths.data_dir,
            )
            self.quick_switcher_monitor.start()
        except Exception as exc:
            logging.debug("Could not start QuickSwitcherMonitor: %s", exc)

    def _stop_quick_switcher(self) -> None:
        if self.quick_switcher_monitor is not None:
            try:
                self.quick_switcher_monitor.stop()
            except Exception:
                pass
            self.quick_switcher_monitor = None

    _NESTED_SKIP_PARTS = frozenset({".staging", "duplicates", "_duplicates", "$recycle.bin"})

    def _enqueue_nested(self, path: Path) -> None:
        """A new file inside a subfolder: queue it only when that is switched on."""
        if not self.config.sort_new_files_in_subfolders:
            return
        if any(part.lower() in self._NESTED_SKIP_PARTS or part.startswith(".") for part in path.parts[-6:-1]):
            return
        self._enqueue(path)

    def _nested_decision(self, path: Path, root: Path, cfg: Config) -> RouteDecision | None:
        """Where a new file inside a subfolder of ``root`` should go, or None to leave it.

        It moves only when it landed in one of your designed folders for a different
        kind of file (a STEP file saved into Images). Folders of your own, project
        folders, and any folder of the same kind (a PDF saved into Documents\\Career)
        are left alone.
        """
        try:
            rel_parent = path.resolve().parent.relative_to(root)
        except (OSError, ValueError):
            return None
        parts = rel_parent.parts
        if not parts or any(p.startswith((".", "_")) or p.lower() in self._NESTED_SKIP_PARTS for p in parts):
            return None
        rel_key0 = "\\".join(parts).lower()
        for project in getattr(cfg, "projects", []) or []:
            pk = to_relative_dest(project.folder, fallback="").replace("/", "\\").strip("\\").lower()
            if pk and (rel_key0 == pk or rel_key0.startswith(pk + "\\")):
                return None  # saved inside a project (active or done): it stays
        if parts[0].lower() == PROJECTS_FOLDER.lower():
            return None  # the Projects area holds projects only; never re-sort inside it
        rel_key = "\\".join(parts).lower()
        designed = {f.replace("/", "\\").strip("\\").lower() for f in self._managed_relative_folders(cfg)}
        if rel_key not in designed:
            return None  # a folder of your own, such as a project or an unzipped archive
        cur = root
        for part in parts:
            cur = cur / part
            if self._is_project_or_bundle_dir(cur):
                return None
        decision = evaluate(candidate_from_path(path), cfg, include_trace=False)
        if decision.action != "move" or decision.relative_dest is None or decision.match_type == "fallback":
            return None
        dest_key = str(decision.relative_dest.parent).replace("/", "\\").strip("\\").lower()
        if not dest_key or dest_key == rel_key or rel_key.startswith(dest_key + "\\"):
            return None  # already in the right folder, or a more specific one inside it
        if dest_key.split("\\")[0] == rel_key.split("\\")[0]:
            return None  # same kind of folder (a PDF saved into Documents\\Career stays there)
        return decision

    def _enqueue(self, path: Path) -> None:
        with self._lock:
            self._pending.add(path)
            entry = self._busy_backoff.get(path)
            if entry is not None:
                # The file just changed (a download still being written, or the
                # program that had it open saved and closed it): look again one
                # settle period from now instead of waiting out the long pause.
                attempts, next_retry, message = entry
                soon = self._clock() + self._busy_base_seconds(self.config.settle_seconds)
                if soon < next_retry:
                    self._busy_backoff[path] = (attempts, soon, message)
        self._wake_event.set()

    # ------------------------------------------------------------------
    # Busy-file backoff (background loop only)
    # ------------------------------------------------------------------
    @staticmethod
    def _busy_base_seconds(settle_seconds: float) -> float:
        return max(_BUSY_RETRY_MIN_BASE_SECONDS, min(float(settle_seconds), _BUSY_RETRY_MAX_BASE_SECONDS))

    def _note_busy(self, path: Path, settle_seconds: float, message: str = "") -> bool:
        """Record one more failed attempt for ``path`` and schedule its next retry.

        Returns True when this failure is news (first one, or a different error),
        which is the only time it is worth a WARNING in the log.
        """
        with self._lock:
            attempts, _next, last_message = self._busy_backoff.get(path, (0, 0.0, ""))
            attempts += 1
            delay = min(
                self._busy_base_seconds(settle_seconds) * (2.0 ** min(attempts, 16)),
                BUSY_RETRY_MAX_SECONDS,
            )
            self._busy_backoff[path] = (attempts, self._clock() + delay, message)
            self._pending.add(path)
            return attempts == 1 or message != last_message

    def _look_again_in(self, path: Path, seconds: float, message: str) -> None:
        """Queue ``path`` for another look after ``seconds``. Nothing went wrong with it."""
        with self._lock:
            self._busy_backoff[path] = (0, self._clock() + seconds, message)
            self._pending.add(path)

    def _clear_busy(self, path: Path) -> None:
        with self._lock:
            self._busy_backoff.pop(path, None)

    def _take_due_paths(self) -> list[Path]:
        """Pop the queued paths whose retry time has come; backed-off ones stay queued."""
        with self._lock:
            now = self._clock()
            due = [p for p in self._pending if self._busy_backoff.get(p, (0, 0.0, ""))[1] <= now]
            self._pending.difference_update(due)
            return due

    def _next_wait_seconds(self) -> float:
        """How long the background loop may sleep before something could be ready."""
        with self._lock:
            if not self._pending or self.config.paused:
                return 30.0  # turning sorting back on wakes the loop at once
            settle = max(0.5, min(self.config.settle_seconds, 5.0))
            now = self._clock()
            waits = [
                max(0.05, self._busy_backoff[p][1] - now) if p in self._busy_backoff else settle
                for p in self._pending
            ]
            return min(30.0, min(waits))

    def _start_observer(self) -> None:
        roots = []
        for root in self.watch_roots():
            if root.is_dir():
                roots.append(root)
            else:
                logging.warning("Watched folder does not exist yet: %s", root)
        if not roots:
            return
        observer = Observer()
        main_root = self.watch_root
        for root in roots:
            on_folder = self._tell_folder_listeners if root == main_root else None
            observer.schedule(
                _TopLevelEventHandler(
                    root, self._enqueue, self._enqueue_nested, on_folder, self.db.forget_undo_hold
                ),
                str(root),
                recursive=True,
            )
        observer.start()
        with self._lock:
            displaced = self._observer
            self._observer = observer
        if displaced is not None:
            # Two restarts raced; keep the newest watcher and retire the other.
            self._stop_observer(displaced)

    def add_folder_listener(self, listener: Callable[[str, bool], None]) -> None:
        """Call ``listener(relative path, is_dir)`` from the watcher thread when a folder
        in Downloads is made, removed or renamed. Keeps the Folders list in step without
        rescanning on a timer."""
        with self._folder_listeners_lock:
            if listener not in self._folder_listeners:
                self._folder_listeners.append(listener)

    def remove_folder_listener(self, listener: Callable[[str, bool], None]) -> None:
        with self._folder_listeners_lock:
            if listener in self._folder_listeners:
                self._folder_listeners.remove(listener)

    def _tell_folder_listeners(self, rel: str, is_dir: bool) -> None:
        with self._folder_listeners_lock:
            listeners = list(self._folder_listeners)
        for listener in listeners:
            listener(rel, is_dir)

    @staticmethod
    def _stop_observer(observer: Observer, timeout: float = 3.0) -> None:
        """Stop and join a detached observer. Never call this while holding ``_lock``."""
        try:
            observer.stop()
            observer.join(timeout=timeout)
        except Exception as exc:
            logging.debug("Error stopping watchdog observer: %s", exc)

    def _first_run_pending(self) -> bool:
        """True until the welcome steps have been finished (or skipped) once.

        Nothing is sorted automatically before that: a new install must not empty
        the Downloads folder the moment it starts. "Clean Up Now" and the command
        line still work, because those are things the user asked for.
        """
        with self._lock:
            return not self.config.tutorial_completed

    def _clear_old_stage_folders(self) -> None:
        """Take away what the Open window pop-up no longer needs, once an hour.

        That is the .sorter_stage folder older versions left in Downloads, and the picks
        in the app's own data folder. What was picked today has to wait a day.
        """
        if self._clock() < self._next_stage_check:
            return
        self._next_stage_check = self._clock() + STAGE_CHECK_SECONDS
        try:
            downloads = self.watch_roots()
            if self.paths.downloads_dir is None:
                # Older versions used Windows' own Downloads, also when another folder is watched.
                downloads.append(default_downloads_dir())
            folders = [r / quick_switcher.OLD_STAGE_DIR_NAME for r in downloads]
            folders.append(quick_switcher.stage_root(self.paths.data_dir))
            folders = [f for f in folders if f.is_dir()]
            if not folders:
                return
            # A project that took its clips from there still needs them there.
            self.refresh_project_uses(before_move=True)
            for folder in folders:
                quick_switcher.clear_old_stages(folder, keep=lambda p: bool(self.project_using(p)))
        except Exception:  # noqa: BLE001 - tidying up must never stop sorting
            logging.exception("Could not clear old Open window files")

    def _run_loop(self) -> None:
        swept_existing = False
        failures = 0
        while not self._stop_event.is_set():
            queued: list[Path] = []
            try:
                if not swept_existing and not self._first_run_pending():
                    # Process existing top-level files once: at startup, or as soon as
                    # the welcome steps are done on a first run.
                    self.scan_top_level_now(automatic=True)
                    swept_existing = True
                self._wake_event.wait(timeout=self._next_wait_seconds())
                self._wake_event.clear()
                if self._stop_event.is_set():
                    break
                if slicer_sync.has_pending():
                    # Paths moved while a slicer was open are written once it closes.
                    slicer_sync.flush()
                self._clear_old_stage_folders()
                if self.paused or self._first_run_pending():
                    continue
                queued = self._take_due_paths()
                with self._lock:
                    wait = self.config.settle_seconds
                if queued:
                    self._process_paths(queued, settle_seconds=wait, requeue_unsettled=True, automatic=True)
                failures = 0
            except Exception:  # noqa: BLE001 - this thread is the only one that sorts: it must never end
                logging.exception("Automatic sorting hit a problem and will try again shortly")
                with self._lock:
                    self._pending.update(queued)  # whatever already moved is skipped next time
                self._stop_event.wait(min(LOOP_ERROR_PAUSE_SECONDS * 2.0 ** min(failures, 10), LOOP_ERROR_PAUSE_MAX_SECONDS))
                failures += 1

    def _finish_moves(self, batch_id: str, moved: list[dict[str, Any]]) -> None:
        """Save the history of a batch that moved something, then tell the window about it."""
        if not moved:
            return
        self.db.checkpoint()
        if self.on_moves_completed is None:
            return
        try:
            self.on_moves_completed(batch_id, moved)
        except Exception:
            logging.exception("Error in on_moves_completed callback")

    def _remember_recent(self, recent: dict[Path, list[str]], batch_id: str) -> None:
        """Offer the files of one Tidy in Open and Upload windows, saving that list once."""
        if not self.config.quick_switcher_enabled:
            return
        try:
            from download_sorter.quick_switcher import record_recent_files

            for root, paths in recent.items():
                record_recent_files(paths, downloads_root=root, batch_id=batch_id, data_dir=self.paths.data_dir)
        except Exception as exc:
            logging.debug("Error recording recent files in service: %s", exc)

    def _process_paths(
        self,
        paths_list: list[Path],
        *,
        settle_seconds: float,
        requeue_unsettled: bool = False,
        automatic: bool = False,
        bypass_3mf_hold: bool = False,
        on_progress: ProgressCallback | None = None,
        overrides: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            cfg = self.config
        roots = self.watch_roots()
        chosen = {str(Path(k)).lower(): v for k, v in (overrides or {}).items()}
        primary = roots[0]
        # In an extra folder (a Desktop, say) only files a rule or file type matches move:
        # shortcuts and other unknown files stay instead of going to "Other".
        extra_cfg = dataclasses.replace(cfg, fallback_mode="leave") if len(roots) > 1 else cfg
        batch_id = f"b-{uuid.uuid4().hex[:8]}"
        moved: list[dict[str, Any]] = []
        ignored = 0
        left = 0
        held = 0
        skipped_busy = 0
        waiting_for_slicer: dict[str, int] = {}
        kept_for_projects: dict[str, int] = {}
        if paths_list:
            self.refresh_project_uses(max_age=adobe_projects.DISCOVERY_SECONDS if automatic else 60.0, before_move=True)
        recent: dict[Path, list[str]] = {}  # moved files by watched folder, for the recent list

        total = len(paths_list)
        for index, path in enumerate(paths_list, start=1):
            if on_progress is not None:
                on_progress(index - 1, total, path.name)
            try:
                if not path.exists() or not path.is_file():
                    self._clear_busy(path)  # deleted or moved by the user: nothing to retry
                    continue
                if automatic and self.db.is_undo_held(path):
                    # Undo put it here, or it was here before the app: it stays until the person tidies it.
                    self._clear_busy(path)
                    left += 1
                    continue
                try:
                    root = path.resolve().parent
                except OSError:
                    self._clear_busy(path)
                    continue
                nested = False
                if root not in roots:
                    base = next((r for r in roots if r in root.parents), None)
                    nested_decision = (
                        self._nested_decision(path, base, cfg if base == primary else extra_cfg)
                        if base is not None and cfg.sort_new_files_in_subfolders
                        else None
                    )
                    if nested_decision is None:
                        self._clear_busy(path)
                        continue
                    nested = True
                    root = base

                cand = candidate_from_path(path)
                picked = chosen.get(str(path).lower())
                # After a review only files it showed going outside Downloads may leave it.
                may_leave = picked is None or any(p.path == picked for p in cfg.other_places)
                if picked is not None and may_leave:
                    if not os.path.isdir(picked):
                        skipped_busy += 1  # the drive went away since the review: nothing else was agreed to
                        continue
                    picked = ""
                routed: RouteDecision | None = None
                if picked and not nested:
                    routed = evaluate(cand, cfg if root == primary else extra_cfg, include_trace=False)
                    routed_folder = (
                        move_plan.rel_folder(routed.relative_dest)
                        if routed.action == "move" and routed.relative_dest is not None
                        else None
                    )
                    if routed_folder is not None and routed_folder.lower() == to_relative_dest(picked, fallback="").replace("/", "\\").strip("\\").lower():
                        # Accepted as suggested: keep the router's name, rule and unzip choice.
                        picked = None
                if picked and not nested:
                    # The person checked this file in the Tidy review: it goes exactly there.
                    decision = RouteDecision(
                        action="move",
                        relative_dest=Path(to_relative_dest(picked)) / path.name,
                        reason=f"You picked {picked.replace(chr(92), ' › ')} in the Tidy review",
                        matched_rule="Tidy review",
                        match_type="rule",
                    )
                elif routed is not None:
                    decision = routed
                else:
                    decision = (
                        nested_decision
                        if nested
                        else evaluate(cand, cfg if root == primary else extra_cfg, include_trace=False)
                    )
                if decision.action == "ignore":
                    ignored += 1
                    continue
                if decision.action == "leave":
                    left += 1
                    continue
                for_project = self.project_hold(path, decision, cfg)
                if for_project:
                    # Adobe projects find a file by where it is: moving it would break the project.
                    left += 1
                    user = self.project_using(path, cfg)
                    if user:
                        kept_for_projects[user] = kept_for_projects.get(user, 0) + 1
                    if requeue_unsettled:
                        self._look_again_in(path, adobe_projects.DISCOVERY_SECONDS, for_project)
                    continue
                if not bypass_3mf_hold and self._is_3mf_held(path, cfg):
                    held += 1
                    if requeue_unsettled:
                        self._look_again_in(path, self._hold_recheck_seconds(path, cfg), "waiting out its days")
                    continue
                place_root: Path | None = None
                if (
                    root == primary
                    and not nested
                    and may_leave
                    and decision.relative_dest is not None
                    and decision.match_type != "duplicate"
                ):
                    # A place outside Downloads that takes this file right away. When it
                    # can't be reached the file sorts into Downloads as usual and is
                    # offered later in "ready to move on".
                    place = other_places.send_now_place(
                        cfg,
                        path.name,
                        source_url=cand.source_url,
                        folder=move_plan.rel_folder(decision.relative_dest),
                    )
                    if place is not None:
                        place_root = Path(place.path)
                        decision = RouteDecision(
                            action="move",
                            relative_dest=Path(
                                *other_places.place_subpath(place, move_plan.rel_folder(decision.relative_dest), path.name)
                            ),
                            reason=f"Sent to {place.name}, outside Downloads",
                            matched_rule=f"Other place: {place.name}",
                            match_type="rule",
                        )
                if not bypass_3mf_hold:
                    slicer = slicer_sync.open_in_running_slicer(path)
                    if slicer:
                        # The open slicer lists this file as a recent project and would say
                        # it is missing. It moves once the slicer is closed.
                        held += 1
                        waiting_for_slicer[slicer] = waiting_for_slicer.get(slicer, 0) + 1
                        if requeue_unsettled:
                            self._note_busy(path, settle_seconds, f"listed as recent in {slicer}")
                        continue

                try:
                    rec = execute_move(
                        path,
                        decision,
                        batch_id=batch_id,
                        db=self.db,
                        watch_root=root,
                        settle_seconds=settle_seconds,
                        source_url=cand.source_url,
                        dest_root=place_root,
                        look_for_renamed=place_root is None,
                    )
                except OSError as exc:
                    skipped_busy += 1
                    if requeue_unsettled:
                        # Retried with a growing pause; only the first failure (or a new
                        # kind of failure) is worth a line in the log.
                        if self._note_busy(path, settle_seconds, str(exc)):
                            logging.warning(
                                "Could not move %s: %s (will keep retrying, less often)", path.name, exc
                            )
                        else:
                            logging.debug("Still could not move %s: %s", path.name, exc)
                    else:
                        logging.warning("Could not move %s: %s", path.name, exc)
                    continue

                if rec is None:
                    skipped_busy += 1
                    if requeue_unsettled:
                        self._note_busy(path, settle_seconds)
                else:
                    self._clear_busy(path)
                    moved.append(rec)
                    dest_file = Path(rec["dest_path"])
                    if dest_file.suffix.lower() == ".zip" and place_root is None:
                        matched_rule = (
                            next(
                                (r for r in cfg.rules if r.enabled and r.name == decision.matched_rule and r.auto_unzip),
                                None,
                            )
                            if decision.match_type == "rule"
                            else None
                        )
                        if cfg.auto_unzip_all or matched_rule is not None:
                            extract_zip_safely(
                                dest_file,
                                dest_file.parent,
                                root,
                                db=self.db,
                                batch_id=batch_id,
                                keep_original=bool(cfg.zip_keep_original),
                            )
                    recent.setdefault(root, []).append(rec["dest_path"])
            except Exception:  # noqa: BLE001 - one file must never stop the others
                skipped_busy += 1
                news = self._note_busy(path, settle_seconds, "unexpected error") if requeue_unsettled else True
                if news:
                    logging.exception("Could not sort %s, so it was skipped", path.name)

        if on_progress is not None and total > 0:
            on_progress(total, total, "Complete")

        self._remember_recent(recent, batch_id)
        if automatic:
            for rec in moved:
                rec["automatic"] = True  # sorted on its own, not by Tidy or Move to…
        self._finish_moves(batch_id, moved)

        return {
            "batch_id": batch_id if moved else "",
            "moved": moved,
            "ignored": ignored,
            "left": left,
            "held": held,
            "skipped_busy": skipped_busy,
            "waiting_for_slicer": waiting_for_slicer,
            "kept_for_projects": kept_for_projects,
        }
