"""Drawn pictures for the "Add to Chrome" steps.

Each picture is a simple drawing of the Chrome window with the one button or switch
the person needs ringed in green and labelled, so every step shows exactly where to
click. They are painted with ``QPainter`` (no image files), on a 640 x 360 canvas that
scales to any size.
"""

from __future__ import annotations

from dataclasses import dataclass
import math

import shiboken6
from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QSizePolicy, QWidget

CANVAS_W = 640.0
CANVAS_H = 360.0

ACCENT = QColor("#69E6AD")
CHROME_BLUE = QColor("#8AB4F8")
WINDOW_BG = QColor("#202124")
TOOLBAR_BG = QColor("#35363A")
TAB_BG = QColor("#2B2C2F")
TEXT = QColor("#E8EAED")
MUTED = QColor("#9AA0A6")
LINE = QColor("#3C4043")


@dataclass(frozen=True)
class ChromeStep:
    """One thing the person does in Chrome, with the picture that shows where."""

    key: str
    title: str  # short, names the exact button or switch
    detail: str  # one sentence: where it is and what to do
    picture: str


CHROME_STEPS: tuple[ChromeStep, ...] = (
    ChromeStep(
        "page",
        "Go to the Chrome window we opened",
        "It shows the Extensions page. If you don't see it, press Open the Extensions page.",
        "page",
    ),
    ChromeStep(
        "devmode",
        "Click the Developer mode switch",
        "It's in the top-right corner of the Extensions page. Click it so it turns blue.",
        "devmode",
    ),
    ChromeStep(
        "drag",
        "Drag the chrome_extension folder onto Chrome",
        "It's already selected in File Explorer. Drop it anywhere on the Extensions page.",
        "drag",
    ),
    ChromeStep(
        "done",
        "Wait for the green check",
        "Download Sorter shows up as a card on the page, and this window turns green by itself.",
        "done",
    ),
)

PICTURE_KEYS = ("page", "devmode", "drag", "unpacked", "done")


# ---------------------------------------------------------------------------
# Drawing helpers (all in canvas coordinates)
# ---------------------------------------------------------------------------


def _font(px: float, bold: bool = False) -> QFont:
    f = QFont()
    f.setPixelSize(max(1, int(round(px))))
    f.setBold(bold)
    return f


def _text(p: QPainter, rect: QRectF, text: str, *, px: float = 12, color: QColor = TEXT, bold: bool = False,
          align: Qt.AlignmentFlag = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter) -> None:
    p.setFont(_font(px, bold))
    p.setPen(color)
    p.drawText(rect, int(align), text)


def _rounded(p: QPainter, rect: QRectF, radius: float, fill: QColor | None, stroke: QColor | None = None,
             width: float = 1.0) -> None:
    p.setPen(QPen(stroke, width) if stroke is not None else Qt.PenStyle.NoPen)
    p.setBrush(fill if fill is not None else Qt.BrushStyle.NoBrush)
    p.drawRoundedRect(rect, radius, radius)


def _ring(p: QPainter, rect: QRectF, radius: float = 10.0) -> None:
    """The green highlight around the one thing to click."""
    glow = QColor(ACCENT)
    for grow, alpha in ((9, 30), (6, 55), (3, 90)):
        glow.setAlpha(alpha)
        p.setPen(QPen(glow, 3))
        p.setBrush(Qt.BrushStyle.NoBrush)
        r = rect.adjusted(-grow, -grow, grow, grow)
        p.drawRoundedRect(r, radius + grow, radius + grow)
    p.setPen(QPen(ACCENT, 2.6))
    p.drawRoundedRect(rect.adjusted(-2, -2, 2, 2), radius + 2, radius + 2)


def _number(p: QPainter, center: QPointF, n: str) -> None:
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(ACCENT)
    p.drawEllipse(center, 10, 10)
    _text(p, QRectF(center.x() - 10, center.y() - 10, 20, 20), n, px=12, color=QColor("#0B2A1C"), bold=True,
          align=Qt.AlignmentFlag.AlignCenter)


def _callout(p: QPainter, box: QRectF, text: str, tip: QPointF, *, n: str = "") -> None:
    """A label box with an arrow pointing at ``tip``."""
    start = QPointF(
        min(max(tip.x(), box.left() + 14), box.right() - 14),
        box.top() if tip.y() < box.top() else box.bottom(),
    )
    if box.top() <= tip.y() <= box.bottom():
        start = QPointF(box.left() if tip.x() < box.left() else box.right(), box.center().y())
    pen = QPen(ACCENT, 2.4)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    p.setPen(pen)
    p.drawLine(start, tip)
    # arrow head
    ang = math.atan2(tip.y() - start.y(), tip.x() - start.x())
    head = QPainterPath()
    head.moveTo(tip)
    for da in (2.6, -2.6):
        head.lineTo(QPointF(tip.x() + 9 * math.cos(ang + da), tip.y() + 9 * math.sin(ang + da)))
    head.closeSubpath()
    p.setBrush(ACCENT)
    p.drawPath(head)
    _rounded(p, box, 9, QColor("#10251B"), ACCENT, 1.6)
    inner = box.adjusted(12, 0, -10, 0)
    if n:
        _number(p, QPointF(box.left() + 18, box.center().y()), n)
        inner = box.adjusted(34, 0, -10, 0)
    _text(p, inner, text, px=13, bold=True, color=QColor("#F5F5F7"))


def _toggle(p: QPainter, rect: QRectF, on: bool) -> None:
    track = QColor("#5B87C9") if on else QColor("#5F6368")
    _rounded(p, rect, rect.height() / 2, track)
    d = rect.height() + 4
    x = rect.right() - d + 2 if on else rect.left() - 2
    p.setBrush(CHROME_BLUE if on else QColor("#DADCE0"))
    p.setPen(Qt.PenStyle.NoPen)
    p.drawEllipse(QRectF(x, rect.center().y() - d / 2, d, d))


def _browser(p: QPainter, rect: QRectF, url: str = "chrome://extensions") -> tuple[QRectF, QRectF]:
    """Draw a browser window. Returns (address bar rect, page rect)."""
    _rounded(p, rect, 10, WINDOW_BG, LINE)
    # tab strip
    strip = QRectF(rect.left(), rect.top(), rect.width(), 30)
    path = QPainterPath()
    path.addRoundedRect(strip, 10, 10)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#1A1A1C"))
    p.drawPath(path)
    p.drawRect(QRectF(strip.left(), strip.top() + 15, strip.width(), 15))
    tab = QRectF(rect.left() + 12, rect.top() + 6, 150, 24)
    _rounded(p, tab, 7, TOOLBAR_BG)
    _text(p, tab.adjusted(12, 0, -8, 0), "Extensions", px=11, color=TEXT)
    # toolbar
    bar = QRectF(rect.left(), rect.top() + 30, rect.width(), 34)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(TOOLBAR_BG)
    p.drawRect(bar)
    for i in range(3):
        p.setBrush(MUTED)
        p.drawEllipse(QPointF(bar.left() + 18 + i * 20, bar.center().y()), 3.5, 3.5)
    addr = QRectF(bar.left() + 80, bar.top() + 6, min(300, bar.width() - 100), 22)
    _rounded(p, addr, 11, QColor("#202124"))
    _text(p, addr.adjusted(14, 0, -8, 0), url, px=11.5, color=TEXT)
    page = QRectF(rect.left(), bar.bottom(), rect.width(), rect.bottom() - bar.bottom())
    return addr, page


def _ext_header(p: QPainter, page: QRectF, *, dev_on: bool) -> dict[str, QRectF]:
    """The top of chrome://extensions. Returns the rects of its controls."""
    out: dict[str, QRectF] = {}
    head = QRectF(page.left(), page.top(), page.width(), 44)
    p.setPen(QPen(LINE, 1))
    p.drawLine(head.bottomLeft(), head.bottomRight())
    _text(p, QRectF(head.left() + 18, head.top(), 160, head.height()), "Extensions", px=17, bold=True)
    toggle = QRectF(head.right() - 50, head.center().y() - 7, 30, 14)
    label = QRectF(toggle.left() - 112, head.top(), 104, head.height())
    _text(p, label, "Developer mode", px=12, color=TEXT,
          align=Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    _toggle(p, toggle, dev_on)
    out["toggle"] = toggle
    out["devmode"] = QRectF(label.left() + 4, head.top() + 8, toggle.right() - label.left() + 6, head.height() - 16)
    y = head.bottom()
    if dev_on:
        row = QRectF(page.left(), head.bottom(), page.width(), 40)
        x = row.left() + 16
        for name, w in (("Load unpacked", 104), ("Pack extension", 108), ("Update", 64)):
            b = QRectF(x, row.top() + 8, w, 24)
            _rounded(p, b, 6, None, QColor("#5F6368"))
            _text(p, b, name, px=11, color=CHROME_BLUE, bold=True, align=Qt.AlignmentFlag.AlignCenter)
            out[name] = b
            x += w + 10
        p.setPen(QPen(LINE, 1))
        p.drawLine(row.bottomLeft(), row.bottomRight())
        y = row.bottom()
    out["body"] = QRectF(page.left(), y, page.width(), page.bottom() - y)
    return out


def _ext_card(p: QPainter, rect: QRectF, name: str, *, ours: bool = False) -> None:
    _rounded(p, rect, 8, QColor("#292A2D"), QColor("#4A4D51") if not ours else ACCENT, 1.0 if not ours else 1.8)
    icon = QRectF(rect.left() + 12, rect.top() + 12, 26, 26)
    _rounded(p, icon, 6, ACCENT if ours else QColor("#5F6368"))
    if ours:
        p.setPen(QPen(QColor("#0B2A1C"), 2.2))
        p.drawLine(QPointF(icon.left() + 7, icon.center().y()), QPointF(icon.right() - 7, icon.center().y()))
        p.drawLine(QPointF(icon.center().x(), icon.top() + 7), QPointF(icon.center().x(), icon.bottom() - 7))
    _text(p, QRectF(icon.right() + 10, rect.top() + 10, rect.width() - 60, 16), name, px=12, bold=True)
    _rounded(p, QRectF(icon.right() + 10, rect.top() + 30, rect.width() * 0.5, 6), 3, QColor("#3C4043"))
    _toggle(p, QRectF(rect.right() - 40, rect.bottom() - 22, 26, 12), True)


def _explorer(p: QPainter, rect: QRectF) -> QRectF:
    """A File Explorer window with the chrome_extension folder selected. Returns that row."""
    _rounded(p, rect, 8, QColor("#1F1F1F"), QColor("#4A4A4A"))
    title = QRectF(rect.left(), rect.top(), rect.width(), 26)
    _text(p, title.adjusted(12, 0, 0, 0), "File Explorer", px=11, color=MUTED)
    addr = QRectF(rect.left() + 10, title.bottom(), rect.width() - 20, 20)
    _rounded(p, addr, 4, QColor("#2B2B2B"))
    _text(p, addr.adjusted(8, 0, 0, 0), "…  Download Sorter", px=10, color=MUTED)
    row_top = addr.bottom() + 12
    selected = QRectF()
    for i, name in enumerate(("backups", "chrome_extension", "logs")):
        r = QRectF(rect.left() + 10, row_top + i * 30, rect.width() - 20, 26)
        if name == "chrome_extension":
            _rounded(p, r, 4, QColor("#26476B"), QColor("#3F7BC0"))
            selected = r
        folder = QRectF(r.left() + 8, r.center().y() - 7, 18, 14)
        _rounded(p, folder, 2, QColor("#E8B64C"))
        _text(p, r.adjusted(34, 0, 0, 0), name, px=12, color=TEXT, bold=name == "chrome_extension")
    return selected


# ---------------------------------------------------------------------------
# The pictures
# ---------------------------------------------------------------------------


def _draw_page(p: QPainter) -> None:
    addr, page = _browser(p, QRectF(20, 22, 600, 316))
    hdr = _ext_header(p, page, dev_on=False)
    body = hdr["body"]
    _ext_card(p, QRectF(body.left() + 24, body.top() + 22, 184, 76), "Translate")
    _ring(p, addr, 11)
    _callout(p, QRectF(300, 160, 290, 40), "Chrome opens on this page", QPointF(addr.right() - 20, addr.bottom() + 6),
             n="1")


def _draw_devmode(p: QPainter) -> None:
    _addr, page = _browser(p, QRectF(20, 22, 600, 316))
    hdr = _ext_header(p, page, dev_on=False)
    body = hdr["body"]
    for i in range(2):
        _ext_card(p, QRectF(body.left() + 24 + i * 200, body.top() + 22, 184, 76), ("Translate", "Dark Reader")[i])
    _ring(p, hdr["devmode"], 8)
    tip = QPointF(hdr["toggle"].center().x(), hdr["devmode"].bottom() + 8)
    _callout(p, QRectF(300, 250, 300, 40), "Click this switch (top-right)", tip, n="2")


def _draw_drag(p: QPainter) -> None:
    _addr, page = _browser(p, QRectF(236, 22, 384, 316))
    hdr = _ext_header(p, page, dev_on=True)
    body = hdr["body"]
    drop = body.adjusted(22, 22, -22, -22)
    pen = QPen(ACCENT, 1.8, Qt.PenStyle.DashLine)
    p.setPen(pen)
    fill = QColor(ACCENT)
    fill.setAlpha(22)
    p.setBrush(fill)
    p.drawRoundedRect(drop, 10, 10)
    _text(p, drop, "Drop it here", px=16, bold=True, color=ACCENT, align=Qt.AlignmentFlag.AlignCenter)
    row = _explorer(p, QRectF(18, 70, 236, 170))
    _ring(p, row, 4)
    # curved arrow from the folder to the drop area
    start = QPointF(row.right() - 20, row.bottom() + 8)
    end = QPointF(drop.center().x() - 30, drop.center().y() + 26)
    path = QPainterPath(start)
    path.cubicTo(QPointF(start.x() + 10, 320), QPointF(end.x() - 60, 320), end)
    p.setBrush(Qt.BrushStyle.NoBrush)
    arrow_pen = QPen(ACCENT, 2.6)
    arrow_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    p.setPen(arrow_pen)
    p.drawPath(path)
    ang = math.atan2(end.y() - 318, end.x() - (end.x() - 60))
    head = QPainterPath()
    head.moveTo(end)
    for da in (2.6, -2.6):
        head.lineTo(QPointF(end.x() + 10 * math.cos(ang + da), end.y() + 10 * math.sin(ang + da)))
    head.closeSubpath()
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(ACCENT)
    p.drawPath(head)
    _callout(p, QRectF(18, 26, 200, 34), "Drag this folder", QPointF(row.right() - 30, row.top() - 4), n="3")


def _draw_unpacked(p: QPainter) -> None:
    _addr, page = _browser(p, QRectF(20, 22, 600, 316))
    hdr = _ext_header(p, page, dev_on=True)
    _ring(p, hdr["Load unpacked"], 6)
    tip = QPointF(hdr["Load unpacked"].center().x(), hdr["Load unpacked"].bottom() + 8)
    _callout(p, QRectF(60, 200, 380, 40), "Click Load unpacked, then Ctrl+V, Enter", tip, n="3")


def _draw_done(p: QPainter) -> None:
    _addr, page = _browser(p, QRectF(20, 22, 600, 316))
    hdr = _ext_header(p, page, dev_on=True)
    body = hdr["body"]
    card = QRectF(body.left() + 24, body.top() + 20, 220, 80)
    _ext_card(p, card, "Download Sorter", ours=True)
    _ext_card(p, QRectF(card.right() + 16, card.top(), 184, 80), "Translate")
    _ring(p, card, 8)
    # green check badge
    c = QPointF(card.right() - 4, card.top() + 4)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(ACCENT)
    p.drawEllipse(c, 13, 13)
    p.setPen(QPen(QColor("#0B2A1C"), 2.6))
    p.drawLine(QPointF(c.x() - 6, c.y()), QPointF(c.x() - 1.5, c.y() + 5))
    p.drawLine(QPointF(c.x() - 1.5, c.y() + 5), QPointF(c.x() + 6.5, c.y() - 5))
    _callout(p, QRectF(40, 290, 330, 36), "Added! This window turns green", QPointF(card.center().x(),
             card.bottom() + 8), n="4")


_DRAWERS = {
    "page": _draw_page,
    "devmode": _draw_devmode,
    "drag": _draw_drag,
    "unpacked": _draw_unpacked,
    "done": _draw_done,
}


def paint_picture(p: QPainter, key: str, target: QRectF) -> None:
    """Paint picture ``key`` scaled to fit ``target`` (keeps its shape, centred)."""
    draw = _DRAWERS.get(key)
    if draw is None:
        return
    scale = min(target.width() / CANVAS_W, target.height() / CANVAS_H)
    w, h = CANVAS_W * scale, CANVAS_H * scale
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
    p.translate(target.left() + (target.width() - w) / 2, target.top() + (target.height() - h) / 2)
    p.scale(scale, scale)
    _rounded(p, QRectF(0, 0, CANVAS_W, CANVAS_H), 14, QColor("#151517"))
    draw(p)
    p.restore()


def render_picture(key: str, width: int, height: int, dpr: float = 1.0) -> QPixmap:
    """Picture ``key`` as a pixmap (for places that show images)."""
    px = QPixmap(int(width * dpr), int(height * dpr))
    px.setDevicePixelRatio(dpr)
    px.fill(Qt.GlobalColor.transparent)
    p = QPainter(px)
    try:
        paint_picture(p, key, QRectF(0, 0, width, height))
    finally:
        p.end()
    return px


class ChromeStepPicture(QWidget):
    """Shows one step's picture; call ``set_picture`` to switch."""

    def __init__(self, key: str = "page", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._key = key
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumSize(320, 180)
        self.setAccessibleName("Picture of where to click in Chrome")

    @property
    def picture(self) -> str:
        return self._key

    def set_picture(self, key: str) -> None:
        if key != self._key:
            self._key = key
            self.update()

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt override
        return QSize(448, 252)

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt override
        if not shiboken6.isValid(self):
            return
        p = QPainter(self)
        try:
            paint_picture(p, self._key, QRectF(self.rect()))
        finally:
            p.end()


__all__ = [
    "CHROME_STEPS",
    "PICTURE_KEYS",
    "ChromeStep",
    "ChromeStepPicture",
    "paint_picture",
    "render_picture",
]
