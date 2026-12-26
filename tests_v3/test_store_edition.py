"""The Microsoft Store copy: how it is spotted, and how its package is built."""

from __future__ import annotations

import json
from pathlib import Path
import sys
from xml.etree import ElementTree

import pytest

import build_store_package as store_build
from download_sorter import store_edition, uninstall, update_check, updater, windows_integration

ROOT = Path(__file__).resolve().parents[1]
STORE_PACKAGE = "DownloadSorter_4.0.0.0_x64__abc123"


def _store(reader_value: str | None):
    return lambda: reader_value


# --------------------------------------------------------------------------- spotting the Store copy
def test_not_the_store_copy_without_a_package():
    assert store_edition.is_store_install(_store(None)) is False
    assert store_edition.is_store_install(_store("")) is False
    assert store_edition.is_store_install(_store(STORE_PACKAGE)) is True


def test_this_test_run_is_not_the_store_copy():
    assert store_edition.is_store_install() is False


def test_other_programs_use_the_store_shortcut(tmp_path: Path):
    shortcuts = tmp_path / "Microsoft" / "WindowsApps"
    shortcuts.mkdir(parents=True)
    (shortcuts / "DownloadSorter-cli.exe").write_bytes(b"")
    exe = Path(r"C:\Program Files\WindowsApps\pkg_4.0.0.0\DownloadSorter-cli.exe")
    env = {"LOCALAPPDATA": str(tmp_path)}

    got = store_edition.path_for_other_programs(exe, reader=_store(STORE_PACKAGE), env=env)
    assert got == shortcuts / "DownloadSorter-cli.exe"
    # Outside the Store copy nothing changes.
    assert store_edition.path_for_other_programs(exe, reader=_store(None), env=env) == exe


def test_missing_store_shortcut_keeps_the_real_path(tmp_path: Path):
    exe = Path(r"C:\Program Files\WindowsApps\pkg\DownloadSorter.exe")
    got = store_edition.path_for_other_programs(exe, reader=_store(STORE_PACKAGE), env={"LOCALAPPDATA": str(tmp_path)})
    assert got == exe
    assert store_edition.path_for_other_programs(exe, reader=_store(STORE_PACKAGE), env={}) == exe


def test_store_copy_leaves_updates_and_removal_to_windows(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setattr(updater, "is_store_install", lambda: True)
    monkeypatch.setattr(update_check, "is_store_install", lambda: True)
    monkeypatch.setattr(uninstall, "is_store_install", lambda: True)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "DownloadSorter.exe"))
    (tmp_path / "DownloadSorter.exe").write_bytes(b"")
    (tmp_path / "unins000.exe").write_bytes(b"")

    assert updater.can_self_update() is False
    assert update_check.is_enabled(True) is False
    assert uninstall.find_uninstaller() is None


def test_store_copy_starts_at_sign_in_through_its_shortcut(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    shortcut = tmp_path / "Microsoft" / "WindowsApps" / "DownloadSorter.exe"
    shortcut.parent.mkdir(parents=True)
    shortcut.write_bytes(b"")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(store_edition, "_cached_package_name", lambda: STORE_PACKAGE)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "pkg" / "DownloadSorter.exe"))

    assert windows_integration.resolve_executable() == str(shortcut)


def test_store_copy_never_asks_github_even_when_told_to(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setattr(update_check, "is_store_install", lambda: True)
    asked: list[bool] = []

    assert update_check.check(tmp_path, force=True, fetch=lambda: asked.append(True)) is None
    assert asked == []


def test_settings_in_the_store_copy_say_who_updates_it(v3_qapp, app_paths, monkeypatch: pytest.MonkeyPatch):  # noqa: ANN001
    from PySide6.QtWidgets import QLabel

    from download_sorter.service import SorterService
    from download_sorter.ui import settings_tab
    from download_sorter.ui.main_window import MainWindow

    monkeypatch.setattr(settings_tab, "is_store_install", lambda: True)
    win = MainWindow(SorterService(app_paths))
    try:
        texts = [label.text() for label in win.settings.findChildren(QLabel)]
        assert "Updates come from the Microsoft Store" in texts
        assert "Check for updates once a day" not in texts
        assert win.settings.btn_check_updates.isHidden() and win.settings.chk_check_updates.isHidden()
    finally:
        win.close()


# --------------------------------------------------------------------------- building the package
def test_store_version_keeps_the_last_number_for_the_store():
    assert store_build.store_version("4.0.0") == "4.0.0.0"
    assert store_build.store_version("4.0.1-rc.2") == "4.0.1.0"
    with pytest.raises(store_build.StoreBuildError):
        store_build.store_version("four")


def test_identity_must_be_filled_in(tmp_path: Path):
    path = tmp_path / "identity.json"
    path.write_text(json.dumps({"identity_name": "", "publisher": "", "publisher_display_name": ""}))
    with pytest.raises(store_build.StoreBuildError, match="Partner Center"):
        store_build.load_identity(path)
    path.write_text(json.dumps({"identity_name": "a.b", "publisher": "nope", "publisher_display_name": "x"}))
    with pytest.raises(store_build.StoreBuildError, match="CN="):
        store_build.load_identity(path)


def test_committed_identity_file_reads():
    data = json.loads((ROOT / "packaging" / "store" / "identity.json").read_text(encoding="utf-8"))
    assert {"identity_name", "publisher", "publisher_display_name"} <= set(data)


def test_manifest_is_valid_and_complete():
    text = store_build.render_manifest(store_build.TEST_IDENTITY, "4.0.0")
    root = ElementTree.fromstring(text.encode("utf-8"))
    ns = {
        "m": "http://schemas.microsoft.com/appx/manifest/foundation/windows10",
        "rescap": "http://schemas.microsoft.com/appx/manifest/foundation/windows10/restrictedcapabilities",
        "desktop": "http://schemas.microsoft.com/appx/manifest/desktop/windows10",
    }
    identity = root.find("m:Identity", ns)
    assert identity is not None
    assert identity.get("Version") == "4.0.0.0"
    assert identity.get("Publisher") == "CN=DownloadSorterLocalTest"
    apps = {app.get("Executable") for app in root.findall("m:Applications/m:Application", ns)}
    assert apps == {"DownloadSorter.exe", "DownloadSorter-cli.exe"}
    caps = {cap.get("Name") for cap in root.findall("m:Capabilities/rescap:Capability", ns)}
    assert caps == {"runFullTrust", "unvirtualizedResources"}
    aliases = {a.get("Alias") for a in root.iter("{%s}ExecutionAlias" % ns["desktop"])}
    assert aliases == {"DownloadSorter.exe", "DownloadSorter-cli.exe"}
    # Every picture the manifest names is one the builder draws.
    named = set(re_find_assets(text))
    assert named <= set(store_build.TILES)


def re_find_assets(text: str) -> list[str]:
    import re

    return re.findall(r"Assets\\([A-Za-z0-9x]+\.png)", text)


def test_manifest_escapes_values():
    identity = dict(store_build.TEST_IDENTITY, publisher_display_name='Fidel & "Co"')
    text = store_build.render_manifest(identity, "4.0.0")
    assert "Fidel &amp; &quot;Co&quot;" in text
    ElementTree.fromstring(text.encode("utf-8"))


def test_layout_leaves_out_the_classic_uninstaller(tmp_path: Path):
    app = tmp_path / "app"
    (app / "_internal").mkdir(parents=True)
    for name in ("DownloadSorter.exe", "DownloadSorter-cli.exe", "README.md", "_internal/python313.dll"):
        (app / name).write_bytes(b"x")
    for name in ("uninstall.ps1", "uninstall.bat", "uninstall_startup.ps1", "unins000.exe", "DownloadSorter.cmd"):
        (app / name).write_bytes(b"x")
    layout = tmp_path / "layout"

    left_out = store_build.copy_app(app, layout)

    assert left_out == sorted(
        ["DownloadSorter.cmd", "unins000.exe", "uninstall.bat", "uninstall.ps1", "uninstall_startup.ps1"]
    )
    assert (layout / "DownloadSorter.exe").is_file()
    assert (layout / "_internal" / "python313.dll").is_file()
    assert not (layout / "uninstall.ps1").exists()


def test_layout_needs_the_built_app(tmp_path: Path):
    with pytest.raises(store_build.StoreBuildError, match="build_release.py"):
        store_build.copy_app(tmp_path / "missing", tmp_path / "layout")


def test_tiles_are_drawn_at_their_sizes(tmp_path: Path):
    from PIL import Image

    for path in store_build.draw_tiles(tmp_path / "Assets"):
        with Image.open(path) as img:
            assert img.size == store_build.TILES[path.name]
            assert img.mode == "RGBA"


def test_the_command_line_helper_may_run_more_than_once():
    """Windows refuses to pack a console program that doesn't say so, and Chrome and Claude each start one."""
    root = ElementTree.fromstring(store_build.render_manifest(store_build.TEST_IDENTITY, "5.0.0"))
    apps = root.iter("{http://schemas.microsoft.com/appx/manifest/foundation/windows10}Application")
    desktop4 = "{http://schemas.microsoft.com/appx/manifest/desktop/windows10/4}"
    helper = next(a for a in apps if a.get("Id") == "DownloadSorterCli")
    assert helper.get(desktop4 + "Subsystem") == "console"
    assert helper.get(desktop4 + "SupportsMultipleInstances") == "true"
