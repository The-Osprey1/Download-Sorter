"""Isolated fixtures for Download Sorter v3 tests."""

from __future__ import annotations

from collections.abc import Callable
import gc
import os
from pathlib import Path
import sys

import pytest

SRC = Path(__file__).resolve().parent.parent / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from download_sorter.paths import AppPaths
from tests_v3.mock_win32 import FakeWin32Desktop


@pytest.fixture
def app_paths(tmp_path: Path) -> AppPaths:
    data = tmp_path / "data"
    downloads = tmp_path / "Downloads"
    data.mkdir(parents=True, exist_ok=True)
    downloads.mkdir(parents=True, exist_ok=True)
    return AppPaths(data_dir=data, downloads_dir=downloads)


@pytest.fixture(scope="session")
def v3_qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    yield app
    for w in list(app.topLevelWidgets()):
        try:
            w.close()
            w.deleteLater()
        except RuntimeError:
            pass
    app.processEvents()
    gc.collect()
    app.processEvents()
    app.quit()


@pytest.fixture(autouse=True)
def _daytime_for_sorty(monkeypatch):
    """Clicking Sorty between midnight and 4 AM finds the Night Owl secret, so a
    test run at night (CI runs on UTC) would see "owl" instead of a tip. Tests
    run at 2 PM unless they set the hour themselves."""
    from download_sorter.ui.motion import SortyMascotWidget

    monkeypatch.setattr(SortyMascotWidget, "_hour", staticmethod(lambda: 14))


@pytest.fixture(autouse=True)
def _cleanup_qt_widgets(v3_qapp):
    yield
    for w in list(v3_qapp.topLevelWidgets()):
        try:
            w.close()
            w.deleteLater()
        except RuntimeError:
            pass
    v3_qapp.processEvents()
    gc.collect()
    v3_qapp.processEvents()


@pytest.fixture(autouse=True)
def _no_live_slicer(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests must not depend on whether a slicer happens to be open on this machine.

    Tests that exercise the slicer hold patch ``download_sorter.service.is_slicer_running``
    themselves; ``fs_ops.is_slicer_running`` is left real so the Win32 helper is testable.
    """
    import download_sorter.service as service_module

    monkeypatch.setattr(service_module, "is_slicer_running", lambda *a, **k: False)


@pytest.fixture(autouse=True)
def _agree_to_move_previews(monkeypatch: pytest.MonkeyPatch) -> None:
    """The "Move files into …?" sheet is modal; a test run has nobody to press Move.

    Window tests agree to the shown plan, as a person pressing Move would. Tests
    of the sheet itself build ``MovePreviewDialog`` directly, and tests that need
    a Cancel replace ``confirm_move_plan`` on the window.
    """
    from download_sorter.ui.main_window import MainWindow

    monkeypatch.setattr(MainWindow, "confirm_move_plan", lambda self, plan, target: True)


@pytest.fixture(autouse=True)
def _legacy_new_install_packs(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Most tests were written when a new install started with the School, Career and
    3D printing rule packs and the full window, and lean on both. New installs now
    start with no packs and the simpler window; tests marked ``shipped_defaults``
    check that real behaviour.
    """
    if request.node.get_closest_marker("shipped_defaults") is not None:
        return
    import download_sorter.config as config_module

    monkeypatch.setattr(config_module, "NEW_INSTALL_TEMPLATES", ("school", "career", "3d_printing"))
    monkeypatch.setattr(config_module, "NEW_INSTALL_HOLD_3MF", True)


@pytest.fixture
def fake_desktop(monkeypatch: pytest.MonkeyPatch) -> FakeWin32Desktop:
    """Provides an isolated in-memory Win32 headless desktop harness for E2E tests."""
    if sys.platform != "win32":
        pytest.skip("needs Windows: the fake desktop replaces Windows-only calls")
    desktop = FakeWin32Desktop()
    desktop.patch(monkeypatch)
    return desktop


@pytest.fixture(autouse=True)
def _no_real_user_folders(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    """The same-folder check looks in Documents, Desktop and OneDrive: point it at an empty home.

    The home sits beside, never inside, the test's own folder, so it can't show up as a folder there.
    """
    from download_sorter import twin_folders

    monkeypatch.setattr(twin_folders, "HOME_OVERRIDE", tmp_path_factory.mktemp("home"))
    # No test may reach the settings of an installed Download Sorter: code that forgets
    # to say which settings folder it means lands in an empty one.
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path_factory.mktemp("localappdata")))


@pytest.fixture
def create_test_file(app_paths: AppPaths) -> Callable[..., Path]:
    """Helper factory fixture to create test download files with configurable names and content."""
    def _create(
        name: str = "sample.pdf",
        content: bytes | str = b"sample content",
        folder: Path | None = None,
        mtime: float | None = None,
    ) -> Path:
        target_dir = folder or app_paths.downloads_dir
        target_dir.mkdir(parents=True, exist_ok=True)
        file_path = target_dir / name
        if isinstance(content, str):
            file_path.write_text(content, encoding="utf-8")
        else:
            file_path.write_bytes(content)
        if mtime is not None:
            os.utime(file_path, (mtime, mtime))
        return file_path

    return _create


@pytest.fixture
def service_instance(app_paths: AppPaths):
    """Provides a managed SorterService instance with guaranteed stop() teardown."""
    from download_sorter.service import SorterService

    svc = SorterService(paths=app_paths)
    yield svc
    try:
        svc.stop(timeout=1.0)
    except Exception:
        pass


@pytest.fixture(autouse=True)
def _isolate_slicer_settings(monkeypatch: pytest.MonkeyPatch):
    """Never read or write the real Bambu Studio / OrcaSlicer settings from a test."""
    from download_sorter import slicer_sync

    slicer_sync.reset()
    monkeypatch.setattr(slicer_sync, "_config_root", lambda: None)
    monkeypatch.setattr(slicer_sync, "_running_process_names", lambda: set())
    yield
    slicer_sync.reset()


@pytest.fixture(autouse=True)
def _isolate_adobe_projects(monkeypatch: pytest.MonkeyPatch):
    """Never look for Adobe projects in the real Documents, Desktop, Videos or recent files."""
    from download_sorter import adobe_projects

    monkeypatch.setattr(adobe_projects, "_home", lambda: None)
    monkeypatch.setattr(adobe_projects, "_roaming", lambda: None)


_TEST_REGISTRY_ROOT = r"Software\DownloadSorterTests"


def _redirect_registry_keys() -> tuple[str, ...]:
    """Point every registry key the app writes at a throwaway test branch, for the whole run.

    A test once registered the Chrome host against its temp folder, which left the installed
    app's extension talking to a folder that no longer existed. The write came from a Qt timer
    that fired after the test had ended, so a per-test patch can't catch it: the keys are
    swapped here, once, and never put back while tests run. Returns the real keys.
    """
    from download_sorter import chrome_bridge, windows_integration

    real = (
        *chrome_bridge._REGISTRY_HOST_KEYS,
        windows_integration.RUN_KEY,
        windows_integration.SORT_MENU_KEY,
        windows_integration.UNDO_MENU_KEY,
    )
    root = _TEST_REGISTRY_ROOT
    chrome_bridge._REGISTRY_HOST_KEYS = tuple(
        rf"{root}\{browser}\{chrome_bridge.NATIVE_HOST_NAME}" for browser in ("Chrome", "Edge", "Brave")
    )
    windows_integration.RUN_KEY = rf"{root}\Run"
    windows_integration.SORT_MENU_KEY = rf"{root}\Directory\shell\DownloadSorter"
    windows_integration.UNDO_MENU_KEY = rf"{root}\Directory\Background\shell\DownloadSorterUndo"
    return real


_REAL_REGISTRY_KEYS = _redirect_registry_keys()


def _block_opening_other_programs() -> None:
    """Tests must never open Chrome, Explorer or any other program on the PC running them.

    The Chrome setup dialog starts on a timer and opened a real Chrome window during test
    runs. Swapped once for the whole run, like the registry keys above; tests that check
    what would be opened patch these themselves.
    """
    from PySide6.QtGui import QDesktopServices

    from download_sorter import chrome_setup

    chrome_setup._launch = lambda args: True
    if hasattr(os, "startfile"):
        os.startfile = lambda *a, **k: None  # type: ignore[attr-defined]
    QDesktopServices.openUrl = staticmethod(lambda *a, **k: True)  # type: ignore[method-assign]


_block_opening_other_programs()


def _registry_snapshot(keys: tuple[str, ...]) -> dict[str, list[tuple[str, object]]] | None:
    try:
        import winreg
    except ImportError:
        return None
    snap: dict[str, list[tuple[str, object]]] = {}
    for sub_key in keys:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, sub_key, 0, winreg.KEY_READ) as key:
                values = []
                idx = 0
                while True:
                    try:
                        name, value, _kind = winreg.EnumValue(key, idx)
                    except OSError:
                        break
                    values.append((name, value))
                    idx += 1
                snap[sub_key] = sorted(values, key=lambda v: v[0])
        except OSError:
            snap[sub_key] = []
    return snap


@pytest.fixture(scope="session", autouse=True)
def _real_registry_is_untouched():
    """Fail the run if any real Download Sorter registry key changed while tests ran."""
    before = _registry_snapshot(_REAL_REGISTRY_KEYS)
    yield
    try:
        import winreg

        from download_sorter import windows_integration

        windows_integration._delete_tree(winreg, _TEST_REGISTRY_ROOT)
    except ImportError:
        pass
    after = _registry_snapshot(_REAL_REGISTRY_KEYS)
    assert after == before, "A test changed the real Download Sorter registry keys"


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Skip tests marked ``windows_only`` on other systems, so a real failure stands out there."""
    if sys.platform == "win32":
        return
    for item in items:
        mark = item.get_closest_marker("windows_only")
        if mark is not None:
            reason = mark.args[0] if mark.args else "needs Windows"
            item.add_marker(pytest.mark.skip(reason=f"Windows only: {reason}"))
