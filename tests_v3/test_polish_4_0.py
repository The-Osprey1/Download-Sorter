"""4.0 polish: light mode, the slim toolbar and reduced motion."""

from __future__ import annotations

import pytest

from download_sorter.ui import appearance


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


@pytest.fixture(autouse=True)
def _dark_after(v3_qapp):  # noqa: ANN001
    yield
    appearance.apply("dark")


def test_light_rule_turns_surfaces_light_text_dark_and_keeps_white() -> None:
    def lum(hex_color: str) -> float:
        r, g, b = (int(hex_color[i : i + 2], 16) for i in (1, 3, 5))
        return (r + g + b) / 3

    assert lum(appearance.light_hex("#141416")) > 230  # window
    assert lum(appearance.light_hex("#1C1C1E")) > lum(appearance.light_hex("#2C2C2E"))  # cards above wells
    assert lum(appearance.light_hex("#F5F5F7")) < 60  # primary text becomes dark
    assert lum(appearance.light_hex("#F5F5F7")) < lum(appearance.light_hex("#8E8E93"))  # order kept
    assert appearance.light_hex("#FFFFFF") == "#FFFFFF"  # text on blue buttons
    assert appearance.light_hex("#0A84FF") != "#0A84FF"  # accents darkened for white
    assert appearance.light_hex("#800A84FF").startswith("#80")  # Qt's #AARRGGBB keeps its alpha
    css = appearance.light_css("QWidget { color: #F5F5F7; background: rgba(28, 28, 30, 0.5); }")
    assert "#F5F5F7" not in css and "0.5)" in css


def test_qcolor_follows_the_mode_and_keeps_black_shadows(v3_qapp) -> None:  # noqa: ANN001
    appearance.apply("dark")
    assert appearance.qcolor("#1C1C1E").name().upper() == "#1C1C1E"
    appearance.apply("light")
    assert appearance.qcolor("#1C1C1E").lightness() > 230
    shadow = appearance.qcolor(0, 0, 0, 165)
    assert (shadow.red(), shadow.alpha()) == (0, 165)


def test_the_toolbar_switches_sections_and_the_version_shows_once(window) -> None:  # noqa: ANN001
    assert window.tabs.tabBar().isHidden()
    assert [b.text() for b in window.section_buttons] == ["Folders", "Activity", "Settings"]
    window.section_buttons[2].click()
    assert window.tabs.currentIndex() == 2 and window.section_buttons[2].isChecked()
    window.tabs.setCurrentIndex(1)
    assert window.section_buttons[1].isChecked() and not window.section_buttons[0].isChecked()
    assert not hasattr(window, "lbl_version_badge")


def test_appearance_setting_switches_now_and_is_saved(window) -> None:  # noqa: ANN001
    combo = window.settings.combo_appearance
    combo.setCurrentIndex(combo.findData("light"))
    combo.activated.emit(combo.currentIndex())
    assert appearance.mode() == "light"
    assert window.service.config.appearance == "light"
    combo.setCurrentIndex(combo.findData("dark"))
    combo.activated.emit(combo.currentIndex())
    assert appearance.mode() == "dark"


def test_reduced_motion_folders_open_in_place(app_paths, v3_qapp, monkeypatch) -> None:  # noqa: ANN001
    from download_sorter.ui import motion
    from download_sorter.ui.folders.folders_tab import _FolderTree

    monkeypatch.setenv(motion.REDUCED_MOTION_ENV, "1")
    assert not _FolderTree().isAnimated()
