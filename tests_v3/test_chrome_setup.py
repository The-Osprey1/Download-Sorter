"""Tests for the one-click "Add to Chrome" setup."""

from __future__ import annotations

import io
import json
from pathlib import Path
import time

from PySide6.QtWidgets import QApplication
import pytest

from download_sorter import chrome_bridge, chrome_setup
from download_sorter.chrome_setup import (
    BROWSERS,
    SetupResult,
    browser_has_extension,
    find_browser_exe,
    installed_extension_dir,
    is_extension_connected,
    last_seen_time,
    pick_browser,
    record_extension_seen,
    start_chrome_setup,
    sync_extension_folder,
)
from download_sorter.paths import AppPaths


@pytest.fixture(autouse=True)
def _no_real_browser_lookup(monkeypatch) -> None:
    """Tests use fake folders only; never find the browser really installed on this PC."""
    monkeypatch.setattr(chrome_setup, "_registry_app_path", lambda _exe: None)


def _fake_browser_install(root: Path, browser_key: str) -> Path:
    browser = next(b for b in BROWSERS if b.key == browser_key)
    exe = root / browser.install_subpath
    exe.parent.mkdir(parents=True, exist_ok=True)
    exe.write_bytes(b"")
    return exe


def _fake_profile(local: Path, browser_key: str, payload: dict, profile: str = "Default") -> Path:
    browser = next(b for b in BROWSERS if b.key == browser_key)
    prof = local / browser.user_data_subpath / profile
    prof.mkdir(parents=True, exist_ok=True)
    (prof / "Secure Preferences").write_text(json.dumps(payload), encoding="utf-8")
    return prof


def test_sync_copies_bundled_extension_and_is_idempotent(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    target = sync_extension_folder(data_dir)
    assert target == installed_extension_dir(data_dir)
    assert (target / "manifest.json").is_file()
    assert (target / "background.js").is_file()
    bundled = chrome_bridge.find_extension_dir()
    assert bundled is not None
    assert (target / "manifest.json").read_bytes() == (bundled / "manifest.json").read_bytes()

    mtime = (target / "manifest.json").stat().st_mtime_ns
    time.sleep(0.01)
    assert sync_extension_folder(data_dir) == target
    assert (target / "manifest.json").stat().st_mtime_ns == mtime


def test_sync_refreshes_a_changed_copy(tmp_path: Path) -> None:
    src = tmp_path / "src_ext"
    src.mkdir()
    (src / "manifest.json").write_text('{"version": "2.0.0"}', encoding="utf-8")
    data_dir = tmp_path / "data"
    target = installed_extension_dir(data_dir)
    target.mkdir(parents=True)
    (target / "manifest.json").write_text('{"version": "1.0.0"}', encoding="utf-8")
    sync_extension_folder(data_dir, source=src)
    assert json.loads((target / "manifest.json").read_text(encoding="utf-8"))["version"] == "2.0.0"


def test_find_and_pick_browser_prefers_chrome_then_falls_back(tmp_path: Path) -> None:
    env = {"LOCALAPPDATA": str(tmp_path / "local"), "PROGRAMFILES": str(tmp_path / "pf")}
    assert pick_browser("chrome", env) is None

    edge_exe = _fake_browser_install(tmp_path / "pf", "edge")
    picked = pick_browser("chrome", env)
    assert picked is not None and picked[0].key == "edge" and picked[1] == edge_exe

    chrome_exe = _fake_browser_install(tmp_path / "local", "chrome")
    chrome = next(b for b in BROWSERS if b.key == "chrome")
    assert find_browser_exe(chrome, env) == chrome_exe
    picked = pick_browser("chrome", env)
    assert picked is not None and picked[0].key == "chrome"
    assert picked[0].extensions_url == "chrome://extensions/"


def test_browser_has_extension_reads_profile_preferences(tmp_path: Path) -> None:
    local = tmp_path / "local"
    env = {"LOCALAPPDATA": str(local)}
    assert browser_has_extension(env) is None

    _fake_profile(local, "chrome", {"extensions": {"settings": {"someotherid": {"path": "x"}}}})
    assert browser_has_extension(env) is None

    # A leftover stub without a path does not count.
    _fake_profile(local, "chrome", {"extensions": {"settings": {chrome_bridge.EXTENSION_ID: {}}}}, "Profile 2")
    assert browser_has_extension(env) is None

    _fake_profile(
        local,
        "chrome",
        {"extensions": {"settings": {chrome_bridge.EXTENSION_ID: {"path": "C:/x/chrome_extension"}}}},
        "Profile 3",
    )
    assert browser_has_extension(env) == "Google Chrome"


def test_developer_mode_is_read_from_the_profile(tmp_path: Path) -> None:
    local = tmp_path / "local"
    env = {"LOCALAPPDATA": str(local)}
    assert chrome_setup.browser_developer_mode_on(env) is False
    _fake_profile(local, "chrome", {"extensions": {"ui": {"developer_mode": False}}})
    assert chrome_setup.browser_developer_mode_on(env) is False
    _fake_profile(local, "edge", {"extensions": {"ui": {"developer_mode": True}}})
    assert chrome_setup.browser_developer_mode_on(env) is True


def test_seen_note_marks_connected_only_after_setup_started(tmp_path: Path) -> None:
    env = {"LOCALAPPDATA": str(tmp_path / "none")}
    assert last_seen_time(tmp_path) is None
    assert not is_extension_connected(tmp_path, env=env)
    record_extension_seen(tmp_path)
    seen = last_seen_time(tmp_path)
    assert seen is not None
    assert is_extension_connected(tmp_path, env=env)
    assert is_extension_connected(tmp_path, since=seen, env=env)
    assert not is_extension_connected(tmp_path, since=seen + 60, env=env)


def test_native_host_leaves_a_seen_note(app_paths: AppPaths) -> None:
    req = json.dumps({"action": "status"}).encode("utf-8")
    stdin = io.BytesIO(len(req).to_bytes(4, "little") + req)
    stdout = io.BytesIO()
    assert chrome_bridge.run_native_host(app_paths, stdin=stdin, stdout=stdout) == 0
    assert last_seen_time(app_paths.data_dir) is not None


def test_start_chrome_setup_does_every_allowed_step(tmp_path: Path, monkeypatch) -> None:
    data_dir = tmp_path / "data"
    env = {"LOCALAPPDATA": str(tmp_path / "local"), "PROGRAMFILES": str(tmp_path / "pf")}
    chrome_exe = _fake_browser_install(tmp_path / "local", "chrome")
    launched: list[list[str]] = []
    monkeypatch.setattr(chrome_setup, "_launch", lambda args: (launched.append(args), True)[1])
    monkeypatch.setattr(chrome_setup.sys, "platform", "win32")
    hosts: list[Path] = []
    monkeypatch.setattr(chrome_setup, "install_chrome_native_host", lambda d: hosts.append(d) or {"ok": True})

    result = start_chrome_setup(data_dir, env=env)
    assert result.ok, result.error
    assert hosts == [data_dir]
    assert result.host_registered
    assert result.extension_dir == installed_extension_dir(data_dir)
    assert result.browser is not None and result.browser.key == "chrome"
    assert result.browser_opened and result.explorer_opened
    assert launched[0] == [str(chrome_exe), "chrome://extensions/"]
    assert launched[1] == ["explorer.exe", f"/select,{result.extension_dir}"]
    assert not result.already_connected


def test_start_chrome_setup_skips_explorer_when_already_added(tmp_path: Path, monkeypatch) -> None:
    local = tmp_path / "local"
    env = {"LOCALAPPDATA": str(local)}
    _fake_browser_install(local, "chrome")
    _fake_profile(local, "chrome", {"extensions": {"settings": {chrome_bridge.EXTENSION_ID: {"path": "p"}}}})
    launched: list[list[str]] = []
    monkeypatch.setattr(chrome_setup, "_launch", lambda args: (launched.append(args), True)[1])
    monkeypatch.setattr(chrome_setup, "install_chrome_native_host", lambda d: {"ok": True})
    result = start_chrome_setup(tmp_path / "data", env=env)
    assert result.ok and result.already_connected
    assert not result.explorer_opened
    assert len(launched) == 1


def test_start_chrome_setup_reports_missing_extension(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(chrome_setup, "find_extension_dir", lambda: None)
    result = start_chrome_setup(tmp_path / "data", open_browser=False, open_explorer=False, env={})
    assert not result.ok
    assert "missing" in result.error.lower()


def test_dialog_waits_then_turns_connected(v3_qapp, tmp_path: Path) -> None:
    from download_sorter.ui.chrome_setup_dialog import ChromeSetupDialog

    chrome = next(b for b in BROWSERS if b.key == "chrome")
    ext_dir = tmp_path / "chrome_extension"
    calls: list[Path] = []

    def _fake_setup(data_dir: Path) -> SetupResult:
        calls.append(data_dir)
        return SetupResult(
            ok=True,
            extension_dir=ext_dir,
            browser=chrome,
            browser_opened=True,
            explorer_opened=True,
            host_registered=True,
        )

    state = {"connected": False}
    connected_events: list[bool] = []
    dlg = ChromeSetupDialog(
        tmp_path,
        setup_fn=_fake_setup,
        connected_fn=lambda _d, since=None: state["connected"],
        devmode_fn=lambda: state["devmode"],
        on_connected=lambda: connected_events.append(True),
        auto_start=False,
    )
    state["devmode"] = False
    dlg.start()
    assert calls == [tmp_path]
    assert QApplication.clipboard().text() == str(ext_dir)
    assert "Google Chrome" in dlg.lbl_title.text()
    assert not dlg.steps_box.isHidden()
    assert dlg.lbl_status.text() == "WAITING"
    assert dlg.btn_reopen.isEnabled()
    assert dlg.btn_show_folder.isEnabled()
    # Chrome opened on its Extensions page, so step 1 is ticked and step 2 is showing.
    assert dlg.done_steps == {0}
    assert dlg.current_step == 1
    assert dlg.picture.picture == "devmode"

    dlg.check_connection()
    assert not dlg.connected
    assert dlg.current_step == 1
    # Turning on Developer mode ticks step 2 by itself and moves on to dragging the folder.
    state["devmode"] = True
    dlg.check_connection()
    assert dlg.done_steps == {0, 1}
    assert dlg.current_step == 2
    assert dlg.picture.picture == "drag"
    dlg.show_unpacked()
    assert dlg.picture.picture == "unpacked"
    dlg.btn_next.click()
    assert dlg.current_step == 3
    assert not dlg.btn_next.isEnabled()
    dlg.go_to_step(0)
    assert dlg.picture.picture == "page"
    state["connected"] = True
    dlg.check_connection()
    assert dlg.connected
    assert dlg.lbl_status.text() == "CONNECTED"
    assert dlg.btn_done.text() == "Done"
    assert dlg.steps_box.isHidden()
    assert connected_events == [True]
    dlg.close()


def test_dialog_shows_problem_when_setup_fails(v3_qapp, tmp_path: Path) -> None:
    from download_sorter.ui.chrome_setup_dialog import ChromeSetupDialog

    dlg = ChromeSetupDialog(
        tmp_path,
        setup_fn=lambda _d: SetupResult(ok=False, error="The Chrome extension is missing."),
        auto_start=False,
    )
    dlg.start()
    assert dlg.lbl_status.text() == "PROBLEM"
    assert "missing" in dlg.lbl_status_text.text()
    assert dlg.steps_box.isHidden()
    dlg.close()


def test_dialog_says_when_chrome_is_not_installed(v3_qapp, tmp_path: Path) -> None:
    from download_sorter.ui.chrome_setup_dialog import ChromeSetupDialog

    dlg = ChromeSetupDialog(
        tmp_path,
        setup_fn=lambda _d: SetupResult(ok=True, extension_dir=tmp_path, host_registered=True),
        connected_fn=lambda _d, since=None: False,
        auto_start=False,
    )
    dlg.start()
    assert "not found" in dlg.lbl_subtitle.text()
    assert not dlg.steps_box.isHidden()
    dlg.close()


def test_settings_add_to_chrome_button_opens_setup(v3_qapp, app_paths: AppPaths, monkeypatch) -> None:
    from PySide6.QtWidgets import QDialog

    from download_sorter.service import SorterService
    from download_sorter.ui import main_window as mw, settings_tab
    from download_sorter.ui.main_window import MainWindow

    monkeypatch.setattr(settings_tab, "is_startup_enabled", lambda: False)
    monkeypatch.setattr(settings_tab, "is_context_menu_enabled", lambda: False)
    monkeypatch.setattr(settings_tab, "is_chrome_host_registered", lambda *a, **k: True)
    monkeypatch.setattr(settings_tab, "is_extension_connected", lambda *a, **k: False)
    opened: list[Path] = []
    # The dialog starts setup on a zero-delay timer; that would register the browser host.
    monkeypatch.setattr(mw.ChromeSetupDialog, "start", lambda self: None)
    monkeypatch.setattr(
        mw.ChromeSetupDialog,
        "exec",
        lambda self: (opened.append(self._data_dir), QDialog.DialogCode.Accepted)[1],
    )
    win = MainWindow(SorterService(app_paths))
    win.settings.refresh_chrome_status()
    assert win.settings.btn_add_to_chrome.text() == "Add to Chrome"
    assert win.settings.lbl_chrome_status.text() == "NOT ADDED YET"
    win.settings.btn_add_to_chrome.click()
    assert opened == [app_paths.data_dir]

    monkeypatch.setattr(settings_tab, "is_extension_connected", lambda *a, **k: True)
    win.settings.refresh_chrome_status()
    assert win.settings.lbl_chrome_status.text() == "CONNECTED"
    assert win.settings.btn_add_to_chrome.text() == "Set Up Again"
    win.close()


def test_cli_setup_chrome_flag_opens_app_with_setup(monkeypatch) -> None:
    from download_sorter import cli
    from download_sorter.ui import tray_app

    calls: list[dict] = []
    monkeypatch.setattr(tray_app, "run_app", lambda paths, **kw: calls.append(kw) or 0)
    assert cli.main(["--setup-chrome"]) == 0
    assert calls == [{"show_window": True, "setup_chrome": True}]


def test_tests_never_touch_the_real_browser_host_keys() -> None:
    from download_sorter import chrome_bridge, windows_integration

    keys = (
        *chrome_bridge._REGISTRY_HOST_KEYS,
        windows_integration.RUN_KEY,
        windows_integration.SORT_MENU_KEY,
        windows_integration.UNDO_MENU_KEY,
    )
    assert all(k.startswith("Software\\DownloadSorterTests\\") for k in keys)
