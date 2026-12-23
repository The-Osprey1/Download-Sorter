"""Settings › Uninstall, and the v4 logo on the installer, shortcuts, window and tray.

No test here ever starts a real uninstaller: ``subprocess.Popen`` is always replaced.
"""

from __future__ import annotations

from pathlib import Path
import subprocess
import sys

import pytest
from PIL import Image
from PySide6.QtWidgets import QDialog

from download_sorter import uninstall
from download_sorter.config import Config, save_config
from download_sorter.paths import AppPaths
from download_sorter.service import SorterService
from download_sorter.ui.main_window import MainWindow
from download_sorter.uninstall import Uninstaller, find_uninstaller, start_uninstaller

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def _no_real_processes(monkeypatch: pytest.MonkeyPatch) -> list:
    calls: list = []
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: calls.append((a, k)))
    return calls


def _fake_install(folder: Path, *names: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "DownloadSorter.exe").write_bytes(b"MZ")
    for name in names:
        (folder / name).write_text("x", encoding="utf-8")
    return folder


def test_running_from_source_has_no_uninstaller(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delattr(sys, "frozen", raising=False)
    assert uninstall.app_folder() is None
    assert find_uninstaller() is None


def test_inno_install_uses_its_own_uninstaller_without_a_second_question(tmp_path: Path) -> None:
    folder = _fake_install(tmp_path / "app", "unins000.exe", "uninstall.ps1")
    found = find_uninstaller(folder, registered_location=lambda: None)
    assert found == Uninstaller(command=(str(folder / "unins000.exe"), "/SILENT"), kind="inno")


def test_fallback_install_runs_the_script_and_keeps_user_data(tmp_path: Path) -> None:
    folder = _fake_install(tmp_path / "app", "uninstall.ps1")
    found = find_uninstaller(folder, registered_location=lambda: str(folder))
    assert found is not None and found.kind == "script"
    assert found.command[-3:] == (str(folder / "uninstall.ps1"), "-Silent", "-KeepUserData")
    assert "-PurgeUserData" not in found.command


def test_portable_folder_or_other_copy_is_never_uninstalled(tmp_path: Path) -> None:
    folder = _fake_install(tmp_path / "portable", "uninstall.ps1")
    other = tmp_path / "installed"
    assert find_uninstaller(folder, registered_location=lambda: str(other)) is None
    assert find_uninstaller(folder, registered_location=lambda: None) is None
    assert find_uninstaller(tmp_path / "empty", registered_location=lambda: str(tmp_path / "empty")) is None


def test_start_uninstaller_starts_it_detached(tmp_path: Path) -> None:
    seen: list = []
    start_uninstaller(Uninstaller(command=("unins000.exe", "/SILENT"), kind="inno"), popen=lambda *a, **k: seen.append((a, k)))
    (args, kwargs), = seen
    assert args == (["unins000.exe", "/SILENT"],)
    assert kwargs["close_fds"] is True


@pytest.fixture
def win(v3_qapp, app_paths: AppPaths, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("download_sorter.ui.settings_tab.is_startup_enabled", lambda: False)
    monkeypatch.setattr("download_sorter.ui.settings_tab.is_context_menu_enabled", lambda: False)
    save_config(Config.with_starter_defaults(), app_paths)
    window = MainWindow(SorterService(app_paths))
    window.resize(1100, 760)
    window.show()
    v3_qapp.processEvents()
    yield window
    window.close()


def test_button_is_off_when_run_from_source(win: MainWindow) -> None:
    assert not win.settings.btn_uninstall.isEnabled()
    assert "installer" in win.settings.btn_uninstall.toolTip()
    win.select_preferences_section("backup")
    assert win.settings._prefs_scrolls["backup"].isAncestorOf(win.settings.btn_uninstall)


def test_search_finds_uninstall(win: MainWindow) -> None:
    titles = [e.title for e in win.settings._settings_search_entries()]
    assert "Uninstall Download Sorter" in titles


def _install_fake_uninstaller(win: MainWindow, monkeypatch: pytest.MonkeyPatch, answer) -> list:
    started: list = []
    win.settings._uninstaller = Uninstaller(command=("unins000.exe", "/SILENT"), kind="inno")
    monkeypatch.setattr("download_sorter.ui.settings_tab.start_uninstaller", lambda u: started.append(u))
    monkeypatch.setattr("download_sorter.ui.settings_tab.UninstallDialog.exec", lambda self: answer)
    return started


def test_cancel_keeps_the_app(win: MainWindow, monkeypatch: pytest.MonkeyPatch) -> None:
    started = _install_fake_uninstaller(win, monkeypatch, QDialog.DialogCode.Rejected)
    quits: list = []
    win.uninstall_started.connect(lambda: quits.append(1))
    win.settings._on_uninstall_clicked()
    assert started == [] and quits == []


def test_yes_starts_the_uninstaller_then_quits(win: MainWindow, monkeypatch: pytest.MonkeyPatch) -> None:
    started = _install_fake_uninstaller(win, monkeypatch, QDialog.DialogCode.Accepted)
    quits: list = []
    win.uninstall_started.connect(lambda: quits.append(1))
    win.settings._on_uninstall_clicked()
    assert [u.kind for u in started] == ["inno"] and quits == [1]


def test_question_defaults_to_cancel_and_says_files_stay(v3_qapp) -> None:
    from download_sorter.ui.uninstall_dialog import STAYS, UninstallDialog

    dlg = UninstallDialog()
    assert dlg.btn_cancel.isDefault() and not dlg.btn_uninstall.isDefault()
    assert "stays right where it is" in STAYS and "kept" in STAYS
    dlg.deleteLater()


def test_icon_file_is_the_v4_logo_at_every_size() -> None:
    import installer_builder

    ico = Image.open(ROOT / "DownloadSorter.ico")
    assert {(16, 16), (24, 24), (32, 32), (48, 48), (256, 256)} <= set(ico.info["sizes"])
    big = installer_builder._draw_logo_image(256)
    # Mint rim on the left edge, dark inside, mint arrow in the middle.
    assert big.getpixel((14, 128))[:3] == installer_builder.PALETTE_MINT_RGB
    assert big.getpixel((60, 200))[:3] == installer_builder.PALETTE_SLATE_RGB
    assert big.getpixel((128, 150))[:3] == installer_builder.PALETTE_MINT_RGB


def test_installer_shows_the_logo() -> None:
    iss = (ROOT / "installer.iss").read_text(encoding="utf-8")
    assert "WizardImageFile=packaging\\wizard-large.bmp" in iss
    assert "WizardSmallImageFile=packaging\\wizard-small.bmp" in iss
    assert (ROOT / "packaging" / "wizard-large.bmp").is_file()
    assert (ROOT / "packaging" / "wizard-small.bmp").is_file()


def test_window_and_tray_use_the_logo_not_the_old_v3_badge(v3_qapp) -> None:
    import inspect

    from download_sorter.ui import tray_app
    from download_sorter.ui.logo import app_icon

    assert not app_icon().isNull()
    source = inspect.getsource(tray_app)
    assert '"v3"' not in source and "v3.0" not in source
    assert "app_icon()" in source
