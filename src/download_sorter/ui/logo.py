"""The Download Sorter logo: a mint folder with an arrow dropping into it.

One drawing, used by the opening animation, the window and taskbar icon, and the
tray icon. ``installer_builder.generate_app_icon`` draws the same shapes with
Pillow for the .ico file that Windows shows on the installer and the shortcuts.
"""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPixmap

LOGO_INK = "#171B24"
LOGO_MINT = "#69E6AD"

# The logo is drawn in a 100 x 76 box centred on (0, 2): x from -50 to 50,
# y from -36 (top of the folder tab) to 40 (bottom of the folder).
LOGO_W = 100.0
LOGO_H = 76.0
LOGO_CENTER_Y = 2.0


def draw_folder(p: QPainter) -> QRectF:
    """Draw the folder in logo units and return the dark inner area."""
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(LOGO_MINT))
    p.drawRoundedRect(QRectF(-48, -36, 34, 14), 7, 7)
    p.drawRoundedRect(QRectF(-50, -30, 100, 70), 14, 14)
    p.setBrush(QColor(LOGO_INK))
    inner = QRectF(-44, -24, 88, 58)
    p.drawRoundedRect(inner, 10, 10)
    return inner


def draw_arrow(p: QPainter, drop: float = 0.0) -> None:
    """Draw the arrow in logo units. ``drop`` lifts it by that many units (for the animation)."""
    p.save()
    p.translate(0, 6 - drop)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(LOGO_MINT))
    p.drawRect(QRectF(-8, -26, 16, 22))
    arrow = QPainterPath()
    arrow.moveTo(-22, -6)
    arrow.lineTo(22, -6)
    arrow.lineTo(0, 18)
    arrow.closeSubpath()
    p.drawPath(arrow)
    p.restore()


def draw_logo(p: QPainter, rect: QRectF) -> None:
    """Draw the whole logo, as large as fits, centred in ``rect``."""
    scale = min(rect.width() / LOGO_W, rect.height() / LOGO_H)
    p.save()
    p.translate(rect.center().x(), rect.center().y())
    p.scale(scale, scale)
    p.translate(0, -LOGO_CENTER_Y)
    inner = draw_folder(p)
    clip = QPainterPath()
    clip.addRoundedRect(inner, 10, 10)
    p.setClipPath(clip)
    draw_arrow(p)
    p.restore()


def logo_pixmap(size: int) -> QPixmap:
    """The logo on a transparent square, with a small margin like other app icons."""
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    try:
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        margin = size * 0.04
        draw_logo(p, QRectF(margin, margin, size - 2 * margin, size - 2 * margin))
    finally:
        p.end()
    return pix


def app_icon() -> QIcon:
    """The window, taskbar and tray icon, sharp at every size Windows asks for."""
    icon = QIcon()
    for size in (16, 20, 24, 32, 40, 48, 64, 128, 256):
        icon.addPixmap(logo_pixmap(size))
    return icon
