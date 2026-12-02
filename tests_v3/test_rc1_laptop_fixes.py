"""Fixes for glitches seen on a laptop running 4.0.0-rc.1."""

from __future__ import annotations

from PySide6.QtCore import QCoreApplication, QEventLoop, QTimer
from PySide6.QtGui import QFont, QFontMetrics
import pytest

from download_sorter.ui.motion import ConfettiOverlayWidget


def _wait(ms: int) -> None:
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()
    QCoreApplication.processEvents()


@pytest.fixture
def window(v3_qapp, app_paths):  # noqa: ANN001, ANN201
    from download_sorter.config import Config, save_config
    from download_sorter.service import SorterService
    from download_sorter.ui.main_window import MainWindow

    save_config(Config.with_starter_defaults(), app_paths)
    svc = SorterService(app_paths)
    win = MainWindow(svc)
    win.show()
    v3_qapp.processEvents()
    yield win
    win.close()
    svc.stop(timeout=1.0)


def test_picked_section_button_fits_its_bold_name(window) -> None:  # noqa: ANN001
    window.resize(900, 560)
    window.show()
    QCoreApplication.processEvents()
    for btn in window.section_buttons:
        bold = QFont(btn.font())
        bold.setWeight(QFont.Weight.Bold)
        need = QFontMetrics(bold).horizontalAdvance(btn.text()) + 2 * 16
        assert btn.width() >= need, btn.text()


def test_confetti_goes_away_when_windows_animations_are_off(v3_qapp, monkeypatch) -> None:  # noqa: ANN001
    from PySide6.QtWidgets import QWidget

    monkeypatch.setattr("download_sorter.ui.motion.animations_enabled", lambda: False)
    host = QWidget()
    host.resize(600, 400)
    overlay = ConfettiOverlayWidget(host)
    host.show()
    overlay.burst(duration_ms=600)
    assert overlay.isVisible()
    _wait(900)
    assert not overlay.isVisible()
    host.deleteLater()


def test_a_second_burst_is_not_cut_short_by_the_first(v3_qapp, monkeypatch) -> None:  # noqa: ANN001
    from PySide6.QtWidgets import QWidget

    monkeypatch.setattr("download_sorter.ui.motion.animations_enabled", lambda: False)
    host = QWidget()
    overlay = ConfettiOverlayWidget(host)
    host.show()
    overlay.burst(duration_ms=600)
    _wait(400)
    overlay.burst(duration_ms=1200)
    _wait(350)  # the first burst's hide would land here
    assert overlay.isVisible()
    _wait(1200)
    assert not overlay.isVisible()
    host.deleteLater()


@pytest.mark.shipped_defaults
@pytest.mark.parametrize(
    ("name", "folder"),
    [
        ("bracket.step", "3D Models\\STEP"),
        ("lid.f3d", "3D Models\\Fusion 360"),
        ("lid.f3z", "3D Models\\Fusion 360"),
        ("shaft.sldprt", "3D Models\\SolidWorks"),
        ("frame.sldasm", "3D Models\\SolidWorks"),
        ("plate.dxf", "3D Models\\2D Drawings"),
        ("part.ipt", "3D Models\\Inventor"),
        ("benchy.stl", "3D Models\\STL"),
    ],
)
def test_cad_files_go_inside_3d_models_on_a_new_install(name: str, folder: str) -> None:
    from download_sorter import fixes
    from download_sorter.config import Config
    from download_sorter.router import FileCandidate, evaluate

    cfg = Config.new_install()
    assert fixes.dest_folder(evaluate(FileCandidate(name), cfg, include_trace=False)) == folder


@pytest.mark.shipped_defaults
def test_no_separate_cad_top_folder_in_the_built_in_setups() -> None:
    from download_sorter import folder_designer as fd
    from download_sorter.architecture import ARCHITECTURE_PRESETS, PREMADE_FOLDER_CATALOG
    from download_sorter.config import Config

    tops = [n.name for n in fd.working_architecture(Config.new_install()).nodes if n.tier == 1]
    assert "CAD" not in tops and "3D Models" in tops
    for preset in ARCHITECTURE_PRESETS.values():
        assert "t1_cad" not in preset["keys"]
    by_key = {item["key"]: item for item in PREMADE_FOLDER_CATALOG}
    for key in ("t2_step", "t2_fusion360", "t2_solidworks", "t2_2d_drawings"):
        assert by_key[key]["parent_name"] == "3D Models"


@pytest.mark.shipped_defaults
def test_changing_a_parent_folder_leaves_the_folders_inside_it_alone() -> None:
    from download_sorter import fixes
    from download_sorter import folder_designer as fd
    from download_sorter.config import Config
    from download_sorter.router import FileCandidate, evaluate

    cfg = Config.new_install()
    before = fd.folder_cues(cfg, "3D Models\\STL").extensions
    cues = fd.folder_cues(cfg, "3D Models")
    change = fd.set_cues(cfg, "3D Models", fd.FolderCues(extensions=[*cues.extensions, ".dwg", ".stl"]))
    assert change.disk_moves == []
    assert fd.folder_cues(change.config, "3D Models\\STL").extensions == before
    dest = fixes.dest_folder(evaluate(FileCandidate("benchy.stl"), change.config, include_trace=False))
    assert dest == "3D Models\\STL"
