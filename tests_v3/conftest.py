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
    monkeypatch.setattr(config_module, "NEW_INSTALL_SHOW_ADVANCED", True)
    monkeypatch.setattr(config_module, "NEW_INSTALL_HOLD_3MF", True)


@pytest.fixture
def fake_desktop(monkeypatch: pytest.MonkeyPatch) -> FakeWin32Desktop:
    """Provides an isolated in-memory Win32 headless desktop harness for E2E tests."""
    desktop = FakeWin32Desktop()
    desktop.patch(monkeypatch)
    return desktop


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


_TEST_REGISTRY_ROOT = r"Software\DownloadSorterTests"


@pytest.fixture(autouse=True)
def _isolate_windows_registry(monkeypatch: pytest.MonkeyPatch):
    """Never write the real Chrome/Edge/Brave host keys, Run key or right-click menus.

    A test once registered the Chrome host against its temp folder, which left the
    installed app's extension talking to a folder that no longer existed. Every key the
    app writes is pointed at a throwaway branch that is deleted after each test.
    """
    from download_sorter import chrome_bridge, windows_integration

    root = _TEST_REGISTRY_ROOT
    monkeypatch.setattr(
        chrome_bridge,
        "_REGISTRY_HOST_KEYS",
        tuple(rf"{root}\{browser}\{chrome_bridge.NATIVE_HOST_NAME}" for browser in ("Chrome", "Edge", "Brave")),
    )
    monkeypatch.setattr(windows_integration, "RUN_KEY", rf"{root}\Run")
    monkeypatch.setattr(windows_integration, "SORT_MENU_KEY", rf"{root}\Directory\shell\DownloadSorter")
    monkeypatch.setattr(windows_integration, "UNDO_MENU_KEY", rf"{root}\Directory\Background\shell\DownloadSorterUndo")
    yield
    try:
        import winreg
    except ImportError:  # not Windows (some tests pretend to be)
        return
    windows_integration._delete_tree(winreg, root)
