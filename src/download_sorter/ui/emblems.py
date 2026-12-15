"""Cohesive macOS Sequoia Dark Mode QPainter vector emblems and token chips."""

from __future__ import annotations

import math
from typing import Any, Sequence

from PySide6.QtCore import (
    QEvent,
    QPointF,
    QRectF,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QBrush,
    QColor,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
)
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QWidget,
)

from download_sorter.ui.motion import animations_enabled
from download_sorter.ui.theme import PALETTE


def _with_alpha(hex_color: str, alpha: int) -> QColor:
    c = QColor(hex_color)
    c.setAlpha(max(0, min(255, int(alpha))))
    return c


class DetoxEmblemWidget(QWidget):
    """48x48 QPainter sparkle-shield & clean-sweep broom emblem (#30D158 green + #5AC8FA cyan)."""

    def __init__(self, parent: QWidget | None = None, *, size: int = 48, active: bool = True) -> None:
        super().__init__(parent)
        self._preferred_size = max(36, int(size))
        self._hovered = False
        self._active = bool(active)
        self._phase = 0.0

        self.setMinimumSize(self._preferred_size, self._preferred_size)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

        self._timer = QTimer(self)
        self._timer.setInterval(35)
        self._timer.timeout.connect(self._on_tick)
        self.destroyed.connect(self._stop_timer_safe)
        self._sync_timer_state()

    def sizeHint(self) -> QSize:
        return QSize(self._preferred_size, self._preferred_size)

    def _sync_timer_state(self) -> None:
        should_run = (self._active or self._hovered) and animations_enabled() and self.isVisible()
        if should_run and not self._timer.isActive():
            self._timer.start()
        elif not should_run and self._timer.isActive():
            self._timer.stop()

    def _stop_timer_safe(self, *_args: Any) -> None:
        if hasattr(self, "_timer") and self._timer is not None and self._timer.isActive():
            self._timer.stop()

    def _on_tick(self) -> None:
        if not animations_enabled():
            self._stop_timer_safe()
            self._phase = 0.0
            self.update()
            return
        self._phase = (self._phase + 0.14) % (math.pi * 2.0)
        self.update()

    def showEvent(self, event: QEvent) -> None:
        super().showEvent(event)
        self._sync_timer_state()

    def hideEvent(self, event: QEvent) -> None:
        self._stop_timer_safe()
        super().hideEvent(event)

    def enterEvent(self, event: QEvent) -> None:
        self._hovered = True
        self._sync_timer_state()
        super().enterEvent(event)

    def leaveEvent(self, event: QEvent) -> None:
        self._hovered = False
        self._sync_timer_state()
        super().leaveEvent(event)

    @staticmethod
    def _draw_sparkle(painter: QPainter, center: QPointF, radius: float, color_hex: str, alpha: int = 235) -> None:
        if radius <= 0.5:
            return
        cx, cy = center.x(), center.y()
        w = radius * 0.24
        path = QPainterPath()
        path.moveTo(cx, cy - radius)
        path.quadTo(cx + w, cy - w, cx + radius, cy)
        path.quadTo(cx + w, cy + w, cx, cy + radius)
        path.quadTo(cx - w, cy + w, cx - radius, cy)
        path.quadTo(cx - w, cy - w, cx, cy - radius)
        path.closeSubpath()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(_with_alpha(color_hex, alpha))
        painter.drawPath(path)

    def paintEvent(self, _event: QEvent) -> None:
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            w, h = float(self.width()), float(self.height())
            side = min(w, h) - 3.0
            if side <= 8.0:
                return
            cx, cy = w * 0.5, h * 0.5
            card_rect = QRectF(cx - side * 0.5, cy - side * 0.5, side, side)
            card_path = QPainterPath()
            card_path.addRoundedRect(card_rect, side * 0.26, side * 0.26)

            bg_grad = QLinearGradient(card_rect.topLeft(), card_rect.bottomRight())
            bg_grad.setColorAt(0.0, QColor("#232526"))
            bg_grad.setColorAt(0.55, QColor(PALETTE["bg_card"]))
            bg_grad.setColorAt(1.0, QColor("#141615"))
            painter.fillPath(card_path, QBrush(bg_grad))

            green = PALETTE["accent_green"]
            cyan = PALETTE["accent_cyan"]
            top_y, bot_y, sh_w = cy - side * 0.30, cy + side * 0.32, side * 0.28

            shield = QPainterPath()
            shield.moveTo(cx, top_y)
            shield.quadTo(cx + sh_w * 0.55, top_y + side * 0.03, cx + sh_w, top_y + side * 0.07)
            shield.lineTo(cx + sh_w * 0.94, cy + side * 0.03)
            shield.quadTo(cx + sh_w * 0.72, cy + side * 0.22, cx, bot_y)
            shield.quadTo(cx - sh_w * 0.72, cy + side * 0.22, cx - sh_w * 0.94, cy + side * 0.03)
            shield.lineTo(cx - sh_w, top_y + side * 0.07)
            shield.quadTo(cx - sh_w * 0.55, top_y + side * 0.03, cx, top_y)
            shield.closeSubpath()

            sfill = QLinearGradient(QPointF(cx - sh_w, top_y), QPointF(cx + sh_w, bot_y))
            sfill.setColorAt(0.0, _with_alpha(green, 95))
            sfill.setColorAt(1.0, _with_alpha(cyan, 55))
            sstroke = QLinearGradient(QPointF(cx - sh_w, top_y), QPointF(cx + sh_w, bot_y))
            sstroke.setColorAt(0.0, QColor(green))
            sstroke.setColorAt(1.0, QColor(cyan))
            painter.setPen(QPen(QBrush(sstroke), 1.35))
            painter.setBrush(QBrush(sfill))
            painter.drawPath(shield)

            # Check/swoosh inside shield
            painter.setPen(QPen(QColor(PALETTE["text_primary"]), 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            painter.drawLine(QPointF(cx - side * 0.11, cy + side * 0.01), QPointF(cx - side * 0.02, cy + side * 0.10))
            painter.drawLine(QPointF(cx - side * 0.02, cy + side * 0.10), QPointF(cx + side * 0.13, cy - side * 0.07))

            animating = (self._active or self._hovered) and animations_enabled()
            s1 = (0.78 + 0.30 * math.sin(self._phase)) if animating else 1.0
            s2 = (0.78 + 0.30 * math.sin(self._phase + 2.1)) if animating else 0.9
            self._draw_sparkle(painter, QPointF(cx + side * 0.25, cy - side * 0.24), side * 0.10 * s1, cyan, 225)
            self._draw_sparkle(painter, QPointF(cx - side * 0.25, cy - side * 0.16), side * 0.08 * s2, green, 215)

            border_col = _with_alpha(green, 135) if self._hovered else QColor(PALETTE["border"])
            painter.setPen(QPen(border_col, 1.2))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(card_path)
        finally:
            painter.end()


class TokenChipBar(QWidget):
    """Interactive token chip bar that inserts tokens at the cursor of a bound QLineEdit."""

    token_inserted = Signal(str)

    DEFAULT_TOKENS: tuple[tuple[str, str], ...] = (
        ("{stem}", "Original filename without extension"),
        ("{stem_slug}", "Lowercase hyphenated filename"),
        ("{year}", "Current 4-digit year"),
        ("{month}", "Current 2-digit month"),
        ("{host}", "Source download domain"),
        ("{ext}", "File extension"),
    )

    def __init__(
        self,
        target_edit: QLineEdit,
        parent: QWidget | None = None,
        tokens: Sequence[tuple[str, str]] = DEFAULT_TOKENS,
    ) -> None:
        super().__init__(parent)
        self._target_edit = target_edit
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 2, 0, 0)
        layout.setSpacing(5)

        hint = QLabel("Tokens:")
        hint.setObjectName("MutedText")
        layout.addWidget(hint)

        for token, tooltip in tokens:
            chip = QPushButton(token)
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            chip.setToolTip(f"{token} — {tooltip}")
            chip.setStyleSheet(
                "QPushButton { background: #161618; color: #5AC8FA; border: 1px solid #2C2C2E; "
                "border-radius: 5px; padding: 2px 7px; font-family: 'Cascadia Mono', 'Consolas', monospace; font-size: 11px; }"
                "QPushButton:hover { border-color: #0A84FF; color: #FFFFFF; background: #1B2838; }"
            )
            chip.clicked.connect(lambda _=False, t=token: self._insert_token(t))
            layout.addWidget(chip)
        layout.addStretch(1)

    def _insert_token(self, token: str) -> None:
        text = self._target_edit.text()
        pos = self._target_edit.cursorPosition()
        if pos < 0 or pos > len(text):
            pos = len(text)
        self._target_edit.setText(text[:pos] + token + text[pos:])
        self._target_edit.setFocus()
        self._target_edit.setCursorPosition(pos + len(token))
        self.token_inserted.emit(token)
