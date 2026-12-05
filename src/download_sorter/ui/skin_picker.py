"""Settings > Customization: pick the look Sorty wears.

One card per look. Looks whose Easter egg is still a secret show a grey Sorty
with a question mark and, if hints are on, a small clue. The cards wrap into as
many columns as fit, so nothing clips in a narrow window.

Once Space Cadet is found, a tiny twinkling star sits in the corner of its
card. Clicking it is a secret of its own (the Space theme).
"""

from __future__ import annotations

import math

import shiboken6
from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QAbstractButton, QGridLayout, QLayout, QPushButton, QSizePolicy, QWidget

from download_sorter.sorty_skins import SKINS, Skin, is_unlocked, star_shows
from download_sorter.ui.motion import SortyMascotWidget, animations_enabled, draw_locked_sorty

CARD_W = 118
CARD_H = 174
GAP = 10


def _font(px: float, bold: bool = False) -> QFont:
    f = QFont()
    f.setPixelSize(int(round(px)))
    f.setBold(bold)
    return f


class SkinCard(QPushButton):
    """One look: Sorty drawn in it, its name, and whether he is wearing it."""

    def __init__(self, skin: Skin, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.skin = skin
        self.unlocked = False
        self.selected = False
        self.show_hint = True
        self._art: QPixmap | None = None
        self.setCheckable(True)
        self.setFixedSize(CARD_W, CARD_H)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setStyleSheet("QPushButton { border: none; background: transparent; }")
        self.set_state(False, False, True)

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(CARD_W, CARD_H)

    def set_state(self, unlocked: bool, selected: bool, show_hint: bool) -> None:
        self.unlocked = unlocked
        self.selected = selected and unlocked
        self.show_hint = show_hint
        self.setEnabled(unlocked)
        self.setChecked(self.selected)
        if unlocked:
            name = self.skin.name
            self.setAccessibleName(f"{name} look" + (", wearing" if self.selected else ""))
            self.setToolTip(f"{name}: {self.skin.about} Found by: {self.skin.how}.")
        else:
            self.setAccessibleName("Look not found yet")
            self.setToolTip(f"Not found yet. Hint: {self.skin.hint}" if show_hint else "Not found yet")
        self._art = None
        self.update()

    def enterEvent(self, event) -> None:  # noqa: ANN001
        super().enterEvent(event)
        self.update()

    def leaveEvent(self, event) -> None:  # noqa: ANN001
        super().leaveEvent(event)
        self.update()

    def _artwork(self, size: int) -> QPixmap:
        if self._art is None:
            ratio = max(1.0, self.devicePixelRatioF())
            px = QPixmap(int(size * ratio), int(size * ratio))
            px.fill(Qt.GlobalColor.transparent)
            p = QPainter(px)
            try:
                if self.unlocked:
                    sorty = SortyMascotWidget(size=64)
                    sorty.set_skin(self.skin.id)
                    sorty._draw(p, px.width(), px.height())
                    sorty.deleteLater()
                else:
                    draw_locked_sorty(p, px.width(), px.height())
            finally:
                p.end()
            px.setDevicePixelRatio(ratio)
            self._art = px
        return self._art

    def paintEvent(self, event) -> None:  # noqa: ANN001
        p = QPainter(self)
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            box = QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5)
            hover = self.underMouse() and self.unlocked
            border = "#0A84FF" if self.selected else ("#48484A" if hover else "#2C2C2E")
            p.setPen(QPen(QColor(border), 2.0 if self.selected else 1.0))
            p.setBrush(QColor("#232326" if self.unlocked else "#1A1A1C"))
            p.drawRoundedRect(box, 12, 12)
            if self.hasFocus():
                p.setPen(QPen(QColor("#64D2FF"), 1.0, Qt.PenStyle.DotLine))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRoundedRect(box.adjusted(3, 3, -3, -3), 10, 10)
            art = 72
            p.drawPixmap(int((self.width() - art) / 2), 10, self._artwork(art))
            text_box = QRectF(6, 88, self.width() - 12, 20)
            p.setFont(_font(13, bold=True))
            p.setPen(QColor("#F5F5F7" if self.unlocked else "#AEAEB2"))
            p.drawText(text_box, Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter, self._title())
            p.setFont(_font(11))
            p.setPen(QColor("#98989D"))
            sub = QRectF(7, 108, self.width() - 14, 44)
            p.drawText(
                sub,
                Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap,
                self._subtitle(),
            )
            if self.selected:
                p.setFont(_font(11, bold=True))
                p.setPen(QColor("#0A84FF"))
                p.drawText(QRectF(6, 150, self.width() - 12, 16), Qt.AlignmentFlag.AlignHCenter, "Wearing")
        finally:
            p.end()

    def _title(self) -> str:
        return self.skin.name if self.unlocked else "Not found yet"

    def _subtitle(self) -> str:
        if self.unlocked:
            return "Always yours" if not self.skin.egg else "Secret found"
        return self.skin.hint if self.show_hint else ""


class SpaceStar(QAbstractButton):
    """A tiny gold star that twinkles in the corner of the Space Cadet card."""

    SIZE = 22

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(self.SIZE, self.SIZE)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName("A tiny twinkling star")
        self.setToolTip("Hmm, what's this?")
        self._phase = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(70)
        self._timer.timeout.connect(self._tick)

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(self.SIZE, self.SIZE)

    def showEvent(self, event) -> None:  # noqa: ANN001
        super().showEvent(event)
        if animations_enabled():
            self._timer.start()

    def hideEvent(self, event) -> None:  # noqa: ANN001
        super().hideEvent(event)
        self._timer.stop()

    def _tick(self) -> None:
        if not shiboken6.isValid(self):
            return
        self._phase = (self._phase + 0.07) % 1.0
        self.update()

    def twinkle(self) -> float:
        """How bright the star is now, 0.45..1."""
        return 0.45 + 0.55 * (0.5 + 0.5 * math.sin(self._phase * math.pi * 2.0))

    def paintEvent(self, event) -> None:  # noqa: ANN001
        p = QPainter(self)
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            c = self.SIZE / 2.0
            glow = 1.0 if self.underMouse() else self.twinkle()
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(255, 214, 10, int(70 * glow)))
            p.drawEllipse(QPointF(c, c), c - 1, c - 1)
            star = QPainterPath()
            outer, inner = 6.5 + 1.0 * glow, 2.6
            for i in range(10):
                r = outer if i % 2 == 0 else inner
                a = -math.pi / 2.0 + i * math.pi / 5.0
                pt = QPointF(c + r * math.cos(a), c + r * math.sin(a))
                if i == 0:
                    star.moveTo(pt)
                else:
                    star.lineTo(pt)
            star.closeSubpath()
            color = QColor("#FFD60A")
            color.setAlphaF(0.55 + 0.45 * glow)
            p.setBrush(color)
            p.drawPath(star)
            if self.hasFocus():
                p.setPen(QPen(QColor("#64D2FF"), 1.0, Qt.PenStyle.DotLine))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawEllipse(QPointF(c, c), c - 1, c - 1)
        finally:
            p.end()


class SkinPicker(QWidget):
    """The cards for every look, wrapped into as many columns as fit."""

    skin_chosen = Signal(str)
    star_clicked = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(14, 12, 14, 14)
        self._grid.setSpacing(GAP)
        # The cards wrap to fit, so the grid must never force the page wider.
        self._grid.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        self.cards: dict[str, SkinCard] = {}
        for skin in SKINS:
            card = SkinCard(skin, self)
            card.clicked.connect(lambda _c=False, sid=skin.id: self._on_card(sid))
            self.cards[skin.id] = card
        # The secret star rides in the corner of the Space Cadet card.
        self.star = SpaceStar(self.cards["rocket"])
        self.star.move(CARD_W - SpaceStar.SIZE - 6, 6)
        self.star.hide()
        self.star.clicked.connect(self.star_clicked.emit)
        self._columns = 0
        self._found: list[str] = []
        self._current = "classic"
        self._relayout(len(SKINS))

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(CARD_W + 28, super().minimumSizeHint().height())

    def set_state(self, found: list[str], current: str, show_hints: bool) -> None:
        self._found = list(found)
        self._current = current
        for sid, card in self.cards.items():
            card.set_state(is_unlocked(sid, self._found), sid == current, show_hints)
        self.star.setVisible(star_shows(self._found))

    def _on_card(self, skin_id: str) -> None:
        if not is_unlocked(skin_id, self._found):
            return
        self.set_state(self._found, skin_id, next(iter(self.cards.values())).show_hint)
        self.skin_chosen.emit(skin_id)

    def _relayout(self, columns: int) -> None:
        columns = max(1, min(len(SKINS), columns))
        if columns == self._columns:
            return
        self._columns = columns
        for card in self.cards.values():
            self._grid.removeWidget(card)
        for i, card in enumerate(self.cards.values()):
            self._grid.addWidget(card, i // columns, i % columns, Qt.AlignmentFlag.AlignLeft)
        for c in range(len(SKINS) + 1):
            self._grid.setColumnStretch(c, 1 if c == columns else 0)

    def resizeEvent(self, event) -> None:  # noqa: ANN001
        super().resizeEvent(event)
        usable = self.width() - 28
        self._relayout((usable + GAP) // (CARD_W + GAP))
