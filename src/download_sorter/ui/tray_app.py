"""Single-process system tray host + IPC server + in-process ToastManager."""

from __future__ import annotations

from collections.abc import Callable
import logging
import os
from pathlib import Path
import sys
import time
from typing import Any
import uuid

from PySide6.QtCore import QLockFile, QObject, Qt, QTimer, Signal
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from download_sorter import quiet_time
from download_sorter.diagnostics import configure_file_logging, install_crash_logging
from download_sorter.db import STATUS_COMPLETED
from download_sorter.dest import is_under_watch_root
from download_sorter.ipc import DEFAULT_IPC_NAME, SHARED_IPC_NAME, DeferredReply, IPCServer, send_ipc_command
from download_sorter.paths import AppPaths
from download_sorter.service import SorterService
from download_sorter.ui.accessibility import install_screen_reader_names
from download_sorter.ui.text_scale import install_text_scaling, read_windows_text_scale
from download_sorter.ui.logo import app_icon
from download_sorter.ui.main_window import MainWindow, _reveal_in_explorer
from download_sorter.ui.toasts import ToastManager
from download_sorter.ui.workers import run_async


def _open_folder(folder: Path) -> None:
    if sys.platform == "win32" and hasattr(os, "startfile"):
        os.startfile(str(folder))


def _present_window(window: MainWindow) -> None:
    window.setWindowState(
        (window.windowState() & ~Qt.WindowState.WindowMinimized) | Qt.WindowState.WindowActive
    )
    window.showNormal()
    window.show()
    window.raise_()
    window.activateWindow()
    window.keep_on_screen()
    # Moving between screens with different scaling can change the size once more.
    QTimer.singleShot(600, window, window.keep_on_screen)


def make_moves_ribbon_handler(
    service: Any,
    toasts: Any,
    *,
    is_quiet_time: Callable[[], bool] = quiet_time.is_quiet_time,
) -> Callable[[str, list[dict[str, Any]]], None]:
    """What happens when files are sorted in the background: show the ribbon, unless
    ribbons are turned off or a full-screen app, presentation or lock screen is up.
    The files are sorted either way, and listed on Home with Undo."""

    def _on_moves(batch_id: str, moves: list[dict[str, Any]]) -> None:
        cfg = service.config
        if not cfg.notifications_enabled:
            return
        if is_quiet_time():
            logging.info("Ribbon for %d sorted file(s) skipped: full-screen or presentation", len(moves))
            return
        toasts.show_moves(batch_id, moves, duration_ms=int(cfg.ribbon_timeout_seconds * 1000))

    return _on_moves


def acquire_instance_lock(data_dir: Path, ipc_name: str = DEFAULT_IPC_NAME) -> QLockFile | None:
    """Claim the right to be the one running copy. None means another copy holds it.

    Asking the running copy over IPC is not enough on its own: two copies started in
    the same instant both find nobody listening yet, and both would start watching.
    The lock file is held open for the life of the process and Windows releases it
    when the process ends, however it ends.
    """
    safe_name = "".join(ch if ch.isalnum() or ch in "_-" else "_" for ch in ipc_name)
    lock = QLockFile(str(Path(data_dir) / f"{safe_name}.lock"))
    lock.setStaleLockTime(0)  # never treat a live holder as stale just because it is old
    return lock if lock.tryLock(0) else None


def build_ipc_handler(
    service: SorterService,
    window: MainWindow,
    *,
    parent: QObject | None,
    on_show_window: Callable[[], None],
    on_quit: Callable[[], None],
) -> Callable[[dict[str, Any]], "dict[str, Any] | DeferredReply"]:
    """The command handler behind the single-instance IPC server.

    ``ping``, ``show_window`` and ``quit`` answer immediately. ``sort_now``,
    ``file_held`` and ``undo`` move files, so they run on the worker pool and the
    reply is written when they finish; the GUI thread is never blocked on them.
    Under pytest ``run_async`` is inline, so the reply is already resolved on return.
    """

    def _in_background(
        work: Callable[[], dict[str, Any]],
        describe: Callable[[dict[str, Any]], dict[str, Any]],
    ) -> DeferredReply:
        reply = DeferredReply()

        def _done(res: dict[str, Any]) -> None:
            try:
                window.refresh_all()
            finally:
                reply.resolve({"ok": True, **describe(res)})

        def _failed(message: str) -> None:
            try:
                window.refresh_all()
            finally:
                reply.resolve({"ok": False, "error": message})

        run_async(work, _done, _failed, parent=parent)
        return reply

    def _claude_bridge() -> Any:
        # Requests from the Claude connection (see claude_connection.py), made on first use.
        bridge = getattr(window, "claude_bridge", None)
        if bridge is None:
            from download_sorter.ui.claude_bridge import ClaudeBridge

            bridge = ClaudeBridge(window, on_show=on_show_window)
            window.claude_bridge = bridge
        return bridge

    def _handle_ipc(req: dict[str, Any]) -> "dict[str, Any] | DeferredReply":
        cmd = str(req.get("cmd", "")).lower()
        if cmd == "ping":
            return {"ok": True, "paused": service.paused, "watch_root": str(service.watch_root)}
        if cmd == "show_window":
            on_show_window()
            # Opening the app again while it runs in the tray counts as opening it by
            # hand, so the opening animation plays the first time.
            play_splash = getattr(window, "play_startup_splash", None)
            if callable(play_splash):
                play_splash()
            return {"ok": True}
        if cmd == "setup_chrome":
            on_show_window()
            QTimer.singleShot(400, window.open_chrome_setup_when_ready)
            return {"ok": True}
        if cmd == "sort_now":
            return _in_background(service.scan_top_level_now, lambda res: {"moved": len(res["moved"])})
        if cmd == "file_held":
            return _in_background(service.file_held_3mf_now, lambda res: {"moved": len(res["moved"])})
        if cmd == "undo":
            # Moves that belong to a folder edit go back together with its settings.
            used = service.why_ask_before_undo()
            if used:
                return {"ok": False, "error": used}
            whole_edit = DeferredReply()
            why = window.undo_latest_edit(
                asked=True,
                on_finished=lambda res: whole_edit.resolve({"ok": not res.get("error"), **res, "remaining": len(res.get("remaining") or [])}),
            )
            if why is not None:
                return {"ok": False, "error": why} if why else whole_edit
            return _in_background(service.undo_last_batch, lambda res: dict(res))
        if cmd == "set_paused":
            paused = bool(req.get("paused", not service.paused))
            service.set_paused(paused)
            window.refresh_all()
            return {"ok": True, "paused": service.paused}
        if cmd == "reload_config":
            service.reload_config()
            window.refresh_all()
            return {"ok": True, "rules_count": sum(1 for r in service.config.rules if r.enabled)}
        if cmd == "chrome_routed":
            watch_dir = service.watch_root.resolve()
            raw_dest = str(req.get("dest_path") or "").strip()
            if not raw_dest:
                return {"ok": False, "error": "Missing dest_path"}
            dest_path = Path(raw_dest).resolve()
            if not is_under_watch_root(dest_path, watch_dir):
                return {"ok": False, "error": "Destination outside watch root"}
            filename = str(req.get("filename") or dest_path.name)
            src_path = str(req.get("src_path") or (watch_dir / filename))
            matched_rule = str(req.get("matched_rule") or "Chrome Extension")
            match_type = str(req.get("match_type") or "chrome")
            reason = str(req.get("reason") or "Routed directly by Chrome Extension")
            source_url = str(req.get("source_url") or "")
            size_bytes = int(req.get("size_bytes") or (dest_path.stat().st_size if dest_path.is_file() else 0))
            batch_id = f"chrome-{uuid.uuid4().hex[:8]}"
            now_ts = time.time()
            move_id = service.db.record_move(
                batch_id=batch_id,
                filename=filename,
                src_path=src_path,
                dest_path=str(dest_path),
                reason=reason,
                matched_rule=matched_rule,
                match_type=match_type,
                source_url=source_url,
                size_bytes=size_bytes,
                is_duplicate=False,
                moved_at=now_ts,
                status=STATUS_COMPLETED,
            )
            service.db.checkpoint()
            if service.config.quick_switcher_enabled and dest_path.is_file():
                try:
                    from download_sorter.quick_switcher import record_recent_file

                    record_recent_file(
                        str(dest_path),
                        downloads_root=watch_dir,
                        batch_id=batch_id,
                        data_dir=service.paths.data_dir,
                    )
                except Exception as exc:
                    logging.debug("Quick Switcher chrome_routed error: %s", exc)
            try:
                folder_display = str(dest_path.parent.relative_to(watch_dir))
            except ValueError:
                folder_display = str(dest_path.parent)
            rec = {
                "id": move_id,
                "batch_id": batch_id,
                "file_name": filename,
                "filename": filename,
                "src_path": src_path,
                "dest_path": str(dest_path),
                "folder_display": folder_display,
                "reason": reason,
                "matched_rule": matched_rule,
                "match_type": match_type,
                "source_url": source_url,
                "size_bytes": size_bytes,
                "moved_at": now_ts,
            }
            if service.on_moves_completed is not None:
                try:
                    service.on_moves_completed(batch_id, [rec])
                except Exception:
                    logging.exception("Error emitting chrome_routed move notification")
            else:
                window.refresh_all()
            return {"ok": True, "move_id": move_id, "batch_id": batch_id}
        if cmd == "claude_read":
            # The helper reads nothing itself: this app answers, off the window's thread.
            from download_sorter.claude_connection import read_in_app

            reply = DeferredReply()
            run_async(
                lambda: read_in_app(service, req.get("tool"), req.get("args")),
                reply.resolve,
                lambda message: reply.resolve({"ok": False, "error": message}),
                parent=parent,
            )
            return reply
        if cmd in ("claude_submit", "claude_status", "claude_undo"):
            bridge = _claude_bridge()
            if cmd == "claude_submit":
                return bridge.submit(req)
            if cmd == "claude_status":
                return bridge.status(str(req.get("request_id") or ""))
            return bridge.undo(str(req.get("request_id") or ""))
        if cmd == "quit":
            on_quit()
            return {"ok": True}
        return {"ok": False, "error": f"Unknown command '{cmd}'"}

    return _handle_ipc


def run_app(
    paths: AppPaths | None = None,
    *,
    show_window: bool = True,
    ipc_name: str = DEFAULT_IPC_NAME,
    setup_chrome: bool = False,
) -> int:
    """Start the single-process Download Sorter v3 tray + window + watcher."""
    app_paths = paths or AppPaths.default()
    app_paths.ensure_dirs()
    configure_file_logging(app_paths.log_file)
    install_crash_logging()

    hello = "setup_chrome" if setup_chrome else ("show_window" if show_window else "ping")
    if send_ipc_command(hello, server_name=ipc_name) is not None:
        return 0

    lock_name = SHARED_IPC_NAME if ipc_name == DEFAULT_IPC_NAME else ipc_name
    instance_lock = acquire_instance_lock(app_paths.data_dir, lock_name)
    if instance_lock is None:
        # Another copy is starting up right now. Hand our request to it once it is
        # listening, and never become a second watcher.
        for _ in range(40):
            # The second name is for a copy older than 5.0 that is still running.
            if any(send_ipc_command(hello, server_name=n, timeout_ms=500) is not None for n in dict.fromkeys((ipc_name, lock_name))):
                break
            time.sleep(0.25)
        return 0

    app = QApplication.instance() or QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    install_screen_reader_names(app)
    # Before any window is built: every style set from here on follows Windows' text size.
    install_text_scaling(read_windows_text_scale())
    # Light or dark, before any window is built (follows Windows unless set in Settings).
    from download_sorter.config import load_config
    from download_sorter.ui import appearance

    try:
        appearance.set_preference(load_config(app_paths).appearance)
    except Exception:  # noqa: BLE001 - a broken settings file must not stop the app
        appearance.set_preference("system")
    appearance.install(appearance._preference)
    icon = app_icon()
    app.setWindowIcon(icon)

    service = SorterService(app_paths)
    window = MainWindow(service)
    # One-time repairs also run when the app starts hidden in the tray.
    window.schedule_startup_repairs(3000)
    if not service.config.tutorial_completed:
        # First run: nothing is sorted until the welcome steps have been seen, so
        # show them even when started in the background (--tray, start with Windows).
        show_window = True
    toasts = ToastManager(
        # Same path as the window's Undo button: runs on the worker pool, then
        # refreshes the window and reports what was (and was not) restored.
        # Only what this note is about: something newer may have been moved since.
        on_undo=window.undo_from_toast,
        on_open_folder=_open_folder,
        on_replace_old=window._on_toast_replace_old,
        on_delete_locate_old=window._on_toast_delete_locate_old,
        on_keep_both=window._on_toast_keep_both,
        on_show_file=_reveal_in_explorer,
    )

    window.moves_received.connect(make_moves_ribbon_handler(service, toasts))
    service.on_moves_completed = window.moves_received.emit

    class _QuickSwitcherBridge(QObject):
        dialog_detected = Signal(int, dict)

    qs_bridge = _QuickSwitcherBridge(app)
    active_pill = None

    def _show_quick_switcher(hwnd: int, data: dict[str, Any]) -> None:
        nonlocal active_pill
        if not service.config.quick_switcher_enabled:
            return
        if active_pill is not None and not active_pill.is_closed:
            if active_pill.dialog_hwnd == hwnd:
                return
            active_pill.close()
        try:
            from download_sorter.ui.quick_switcher_pill import QuickSwitcherPill

            cfg = service.config
            active_pill = QuickSwitcherPill(
                hwnd,
                data,
                hotkey_select=cfg.quick_switcher_hotkey,
                hotkey_all=cfg.quick_switcher_hotkey_all,
                hotkey_copy=cfg.quick_switcher_hotkey_copy,
                data_dir=service.paths.data_dir,
            )
            active_pill.root.show()
        except Exception as exc:
            logging.debug("Could not display QuickSwitcherPill: %s", exc)

    qs_bridge.dialog_detected.connect(_show_quick_switcher)
    service.on_dialog_detected = qs_bridge.dialog_detected.emit

    def _quit_from_ipc() -> None:
        service.stop()
        app.quit()

    _handle_ipc = build_ipc_handler(
        service,
        window,
        parent=app,
        on_show_window=lambda: _present_window(window),
        on_quit=_quit_from_ipc,
    )
    ipc = IPCServer(_handle_ipc, server_name=ipc_name, parent=app)
    if not ipc.start():
        logging.error("Could not listen for commands: Chrome, the right-click menu and Claude can't reach this app")

    tray = QSystemTrayIcon(icon, app)
    tray.setToolTip("Download Sorter")
    menu = QMenu()
    act_open = QAction("Open Download Sorter", menu)
    act_open.triggered.connect(lambda: _present_window(window))
    act_sort = QAction("Sort Top-Level Now", menu)
    act_sort.triggered.connect(window._on_sort_now)
    act_file_held = QAction("File Held .3MF Files Now", menu)
    act_file_held.triggered.connect(window._on_file_held_now)
    act_undo = QAction("Undo Last Batch", menu)
    act_undo.triggered.connect(window._on_undo_last)
    act_pause = QAction("Pause / Resume", menu)
    act_pause.triggered.connect(window._toggle_pause)
    act_quit = QAction("Quit", menu)
    def _cleanup_and_quit() -> None:
        nonlocal active_pill
        if active_pill is not None:
            active_pill.close()
            active_pill = None
        ipc.stop()
        service.stop()
        tray.hide()
        app.quit()

    act_quit.triggered.connect(_cleanup_and_quit)
    # Settings › Uninstall started the uninstaller: quit so it can remove the files.
    window.uninstall_started.connect(_cleanup_and_quit)

    menu.addAction(act_open)
    menu.addSeparator()
    menu.addAction(act_sort)
    menu.addAction(act_file_held)
    menu.addAction(act_undo)
    menu.addAction(act_pause)
    menu.addSeparator()
    menu.addAction(act_quit)
    tray.setContextMenu(menu)
    tray.activated.connect(
        lambda reason: _present_window(window)
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick
        else None
    )
    tray.show()

    service.start()
    if not os.environ.get("PYTEST_CURRENT_TEST"):
        try:
            from download_sorter.chrome_bridge import install_chrome_native_host
            from download_sorter.chrome_setup import installed_extension_dir, sync_extension_folder

            install_chrome_native_host(app_paths.data_dir)
            # Once the extension was added from the data folder, keep that copy up to
            # date so Chrome picks up a newer extension after the app is updated.
            if (installed_extension_dir(app_paths.data_dir) / "manifest.json").is_file():
                sync_extension_folder(app_paths.data_dir)
        except Exception as exc:
            logging.debug("Could not sync Chrome Native Messaging host on startup: %s", exc)
        if app_paths.data_dir == AppPaths.default().data_dir:
            from download_sorter.windows_integration import point_startup_at_this_app

            if point_startup_at_this_app():
                logging.info("Sign-in entry started another copy of Download Sorter; it now starts this one")
    if show_window:
        _present_window(window)
        # Only when someone opened the app: never for the quiet start with Windows.
        if not setup_chrome:
            window.play_startup_splash()
    if setup_chrome:
        QTimer.singleShot(1500, window.open_chrome_setup_when_ready)

    # Look for a newer version shortly after start, then a few times a day for a
    # copy that stays open for weeks. GitHub is asked at most once in 24 hours.
    QTimer.singleShot(30_000, window.check_for_updates)
    update_timer = QTimer(app)
    update_timer.setInterval(6 * 60 * 60 * 1000)
    update_timer.timeout.connect(window.check_for_updates)
    update_timer.start()

    exit_code = app.exec()
    ipc.stop()
    service.stop()
    tray.hide()
    instance_lock.unlock()
    return int(exit_code)

