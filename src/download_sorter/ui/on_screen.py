"""Keeps the main window where people can see it.

Windows picks the place for a window that doesn't ask for one. On a PC with several
screens at different scaling, it could open past the edge of all of them and twice
its size, so the app looked like it never started.
"""

from __future__ import annotations

from PySide6.QtCore import QRect, QSize
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QWidget

# How much of the title bar must be on one screen to grab the window with the mouse.
_GRAB_WIDTH = 160
_GRAB_HEIGHT = 24


def better_place(frame: QRect, screens: list[QRect], main: QRect, size: QSize) -> QRect | None:
    """Where a window at ``frame`` should go instead, or None when it is fine.

    It is fine when it can be grabbed and is no larger than the screen it is on.
    Otherwise it goes to the middle of ``main``, at ``size`` or less.
    """
    top = QRect(frame.x(), frame.y(), frame.width(), _GRAB_HEIGHT)
    for screen in screens:
        seen = top.intersected(screen)
        if seen.width() >= min(_GRAB_WIDTH, frame.width()) and seen.height() >= _GRAB_HEIGHT // 2:
            if frame.width() <= screen.width() and frame.height() <= screen.height():
                return None
    fitted = QRect(0, 0, min(size.width(), main.width()), min(size.height(), main.height()))
    fitted.moveCenter(main.center())
    return fitted


def keep_on_screen(window: QWidget, size: QSize) -> bool:
    """Bring ``window`` back when it is off every screen or too large. True if it moved."""
    main = QGuiApplication.primaryScreen()
    if main is None or window.isMaximized() or window.isFullScreen() or window.isMinimized():
        return False
    frame = window.frameGeometry()
    edge = frame.size() - window.size()  # the title bar and borders around the content
    place = better_place(
        frame, [s.availableGeometry() for s in QGuiApplication.screens()], main.availableGeometry(), size + edge
    )
    if place is None:
        return False
    window.resize(place.size() - edge)
    window.move(place.topLeft())
    return True


def centre_on_main_screen(window: QWidget) -> None:
    """Choose the place of a window that hasn't been shown yet, so Windows doesn't."""
    main = QGuiApplication.primaryScreen()
    if main is None:
        return
    area = main.availableGeometry()
    frame = QRect(0, 0, min(window.width(), area.width()), min(window.height(), area.height()))
    frame.moveCenter(area.center())
    window.move(frame.topLeft())


__all__ = ["better_place", "centre_on_main_screen", "keep_on_screen"]
