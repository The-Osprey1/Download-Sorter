"""The main window opens where people can see it, on any set of screens."""

from __future__ import annotations

from PySide6.QtCore import QRect, QSize
import pytest

from download_sorter.ui.on_screen import better_place

MAIN = QRect(0, 0, 2048, 1112)
RIGHT = QRect(2048, 0, 1952, 1040)
LEFT = QRect(-1536, 0, 1536, 824)
SCREENS = [MAIN, RIGHT, LEFT]
SIZE = QSize(1100, 760)


@pytest.mark.parametrize(
    "frame",
    [
        QRect(5751, 300, 2768, 1947),  # what happened on a PC with three screens
        QRect(300, -400, 1100, 760),  # title bar above the top: can't be grabbed
        QRect(1990, 1100, 1100, 760),
        QRect(100, 100, 2768, 1947),  # larger than the screen
        QRect(9000, 9000, 400, 300),
    ],
)
def test_a_window_nobody_can_reach_goes_to_the_middle_of_the_main_screen(frame: QRect) -> None:
    place = better_place(frame, SCREENS, MAIN, SIZE)
    assert place is not None and place.size() == SIZE and MAIN.contains(place)


@pytest.mark.parametrize(
    "frame",
    [
        QRect(400, 100, 1100, 760),
        QRect(-1400, 40, 1100, 760),  # on the left screen
        QRect(1600, 100, 1100, 760),  # across two screens
        QRect(1850, 900, 1100, 760),  # mostly below, but the title bar shows
    ],
)
def test_a_window_people_put_somewhere_is_left_alone(frame: QRect) -> None:
    assert better_place(frame, SCREENS, MAIN, SIZE) is None


def test_it_fits_a_small_screen() -> None:
    small = QRect(0, 0, 1024, 560)
    place = better_place(QRect(5000, 0, 1100, 760), [small], small, SIZE)
    assert place is not None and small.contains(place)


def test_the_real_window_comes_back(v3_qapp, app_paths) -> None:  # noqa: ANN001
    from download_sorter.service import SorterService
    from download_sorter.ui.main_window import MainWindow

    win = MainWindow(SorterService(app_paths))
    win.show()
    win.move(9000, 9000)
    v3_qapp.processEvents()
    win.keep_on_screen()
    v3_qapp.processEvents()
    assert v3_qapp.primaryScreen().availableGeometry().intersects(win.frameGeometry())
    win.close()
