"""Sorty's bigger moments: the opening animation and two hidden Easter eggs.

``StartupSplash`` covers the main window for about three and a half seconds when the app is
opened by hand: the logo's arrow drops into its folder, Sorty hops up and
catches three files, and "Download Sorter" slides in before it all fades away.
A click or any key skips it. It never plays when animations are off.

``SortyStageOverlay`` plays the Easter eggs on top of the window:

* ``"benchy"``: Sorty wears a nozzle hat and prints the little test boat.
* ``"flip"``: Sorty does a backflip while little files rain down.
* ``"senpai"``: Sorty bows politely while cherry blossom petals fall.
* ``"owl"``: night falls, Sorty pops up in a nightcap and yawns under the stars.
* ``"rocket"``: Sorty blasts off the top of the window and floats back on a parachute.
* ``"snow"``: snow falls, Sorty pops up in a beanie and scarf, and three file
  cards roll themselves into a little snowman.
* ``"wizard"``: Sorty waves a wand, a messy file vanishes in a puff of sparkles
  and pops out of the right folder.
* ``"orbit"``: the window fills with stars and Sorty, in his space helmet,
  circles a purple planet. It unlocks the Space theme.

Both widgets draw everything themselves with ``QPainter`` and are never
translucent windows. Each frame is a pure function of the time, so tests can
render any moment with ``render_frame(ms)`` without running timers.
"""

from __future__ import annotations

import math
import os
import random

from PySide6.QtCore import QElapsedTimer, QEvent, QObject, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PySide6.QtWidgets import QApplication, QWidget
import shiboken6

from download_sorter.ui.logo import LOGO_INK, LOGO_MINT, draw_arrow, draw_folder
from download_sorter.ui.motion import SortyMascotWidget, animations_enabled, sorty_skin

CARD_COLORS = (("#5AC8FA", "PDF"), ("#30D158", "PNG"), ("#FFD60A", "3MF"))
# Looks with a hat or helmet, swapped out while the nozzle hat is on.
HAT_SKINS = ("party", "captain", "school", "owl", "rocket", "snow", "wizard", "ra")
PETAL_COLORS = ("#FFB7C5", "#FFC8D6", "#FF9EB5", "#FFE1E8")
RAIN_COLORS = ("#0A84FF", "#30D158", "#FFD60A", "#FF9F0A", "#BF5AF2", "#64D2FF")
KONAMI: tuple[int, ...] = tuple(
    int(k.value) if hasattr(k, "value") else int(k)
    for k in (
        Qt.Key.Key_Up,
        Qt.Key.Key_Up,
        Qt.Key.Key_Down,
        Qt.Key.Key_Down,
        Qt.Key.Key_Left,
        Qt.Key.Key_Right,
        Qt.Key.Key_Left,
        Qt.Key.Key_Right,
        Qt.Key.Key_B,
        Qt.Key.Key_A,
    )
)


def _clamp(v: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, v))


def _seg(t: float, a: float, b: float) -> float:
    """Progress of ``t`` through the span ``a``..``b``, clamped to 0..1."""
    return _clamp((t - a) / (b - a))


def _out_cubic(x: float) -> float:
    return 1.0 - (1.0 - x) ** 3


def _out_back(x: float) -> float:
    c = 1.70158
    return 1.0 + (c + 1.0) * (x - 1.0) ** 3 + c * (x - 1.0) ** 2


def _in_out(x: float) -> float:
    return 4.0 * x**3 if x < 0.5 else 1.0 - (-2.0 * x + 2.0) ** 3 / 2.0


def _quiet() -> bool:
    """True when nothing should move: reduced motion, or running under pytest."""
    return not animations_enabled() or bool(os.environ.get("PYTEST_CURRENT_TEST"))


def _ui_font(pixel_size: int, bold: bool = False) -> QFont:
    font = QFont()
    font.setFamilies(["Segoe UI Variable Display", "Segoe UI", "Inter", "Helvetica Neue", "Arial"])
    font.setPixelSize(pixel_size)
    font.setBold(bold)
    return font


class _SortyPuppet:
    """Draws Sorty in any pose without a visible widget of its own."""

    def __init__(self, owner: QWidget) -> None:
        self._sorty = SortyMascotWidget(size=64, parent=owner)
        self._sorty.hide()

    def draw(
        self, p: QPainter, size: float, *, happy: bool = False, blink: bool = False, skin: str | None = None
    ) -> None:
        s = self._sorty
        s._skin = skin
        s._pose = "happy" if happy else "smart"
        s._blinking = blink and not happy
        s._cute_prog = 0.0
        s._party_mode = False
        s._working = False
        s._pose_prog = 1.0
        p.save()
        try:
            s._draw(p, int(round(size)), int(round(size)))
        finally:
            p.restore()


def _draw_card(p: QPainter, color: str, label: str) -> None:
    p.setPen(QPen(QColor(255, 255, 255, 180), 1.0))
    p.setBrush(QColor(color))
    p.drawRoundedRect(QRectF(-13, -16, 26, 32), 4, 4)
    p.setPen(QColor("#0B0F14"))
    p.setFont(_ui_font(8, bold=True))
    p.drawText(QRectF(-13, -8, 26, 16), Qt.AlignmentFlag.AlignCenter, label)


def _draw_sparkles(p: QPainter, points: list[tuple[float, float]], r: float) -> None:
    if r <= 0.2:
        return
    p.setPen(QPen(QColor("#FFD60A"), 3.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    for x, y in points:
        p.drawLine(QPointF(x - r, y), QPointF(x + r, y))
        p.drawLine(QPointF(x, y - r), QPointF(x, y + r))


class StartupSplash(QWidget):
    """About three and a half seconds of Sorty and the logo over the window. Click or any key skips."""

    finished = Signal()

    # The timings below are in design time. PACE stretches them on screen: 1.75 turns the
    # 2.1 second design into about 3.7 seconds, slow enough to follow (testers found
    # 2.1 seconds too quick to see).
    PACE = 1.75
    DURATION_MS = 2100
    SKIP_FADE_MS = 100  # about 0.18 s on screen
    DESIGN_W = 800.0
    DESIGN_H = 500.0
    WORDMARK = "Download Sorter"
    TAGLINE = "Getting your folders ready"

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName("Opening animation. Click or press any key to skip.")
        self.setToolTip("Click or press any key to skip")
        self._puppet = _SortyPuppet(self)
        self._clock = QElapsedTimer()
        self._timer = QTimer(self)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._tick)
        self._ms = 0.0
        self._skip_at: float | None = None
        self._playing = False
        self._done = False
        self.skipped = False
        self.hide()

    # -- lifecycle -------------------------------------------------------
    @property
    def is_playing(self) -> bool:
        return self._playing

    def play(self) -> bool:
        """Start the animation. Returns False (and finishes at once) when motion is off."""
        if self._playing or self._done:
            return self._playing
        if _quiet():
            self._finish()
            return False
        parent = self.parentWidget()
        if parent is not None:
            self.setGeometry(parent.rect())
            parent.installEventFilter(self)
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)
        self._playing = True
        self._ms = 0.0
        # Draw one tiny frame first so fonts are loaded before anything is on screen,
        # and start the clock at the first real paint, so no frame is lost to setup.
        self.render_frame(1300, 80, 50)
        self.show()
        self.raise_()
        self._timer.start()
        return True

    def skip(self) -> None:
        if self._playing and self._skip_at is None:
            self._skip_at = self._ms
            self.skipped = True

    def _tick(self) -> None:
        if not self._clock.isValid():
            self.update()
            return
        self._ms = float(self._clock.elapsed()) / self.PACE
        ended = self._ms >= self.DURATION_MS or (
            self._skip_at is not None and self._ms >= self._skip_at + self.SKIP_FADE_MS
        )
        if ended:
            self._finish()
            return
        self.update()

    def _finish(self) -> None:
        if self._done:
            return
        self._done = True
        self._playing = False
        self._timer.stop()
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
        parent = self.parentWidget()
        if parent is not None:
            parent.removeEventFilter(self)
        self.hide()
        self.finished.emit()
        self.deleteLater()

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        if not self._playing:
            return False
        et = event.type()
        if obj is self.parentWidget() and et == QEvent.Type.Resize:
            self.setGeometry(self.parentWidget().rect())
            return False
        if et == QEvent.Type.KeyPress:
            # Any key skips. Swallow it so it does not also type into the window.
            self.skip()
            return True
        return False

    def mousePressEvent(self, event) -> None:  # noqa: ANN001
        self.skip()
        event.accept()

    # -- drawing ---------------------------------------------------------
    def render_frame(self, ms: float, width: int = 800, height: int = 500) -> QPixmap:
        """Draw the frame at ``ms`` into a pixmap (for tests and previews)."""
        px = QPixmap(width, height)
        px.fill(QColor("#FFFFFF"))
        p = QPainter(px)
        try:
            self._draw(p, width, height, ms, None)
        finally:
            p.end()
        return px

    def paintEvent(self, event) -> None:  # noqa: ANN001
        if self._playing and not self._clock.isValid():
            self._clock.start()
        p = QPainter(self)
        try:
            self._draw(p, self.width(), self.height(), self._ms, self._skip_at)
        finally:
            p.end()

    def _draw(self, p: QPainter, width: int, height: int, ms: float, skip_at: float | None) -> None:
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        if ms >= self.DURATION_MS:
            return
        # A skip fades everything out quickly.
        skip_fade = 1.0 if skip_at is None else 1.0 - _seg(ms, skip_at, skip_at + self.SKIP_FADE_MS)
        if skip_fade <= 0.0:
            return
        # At the end the content fades and lifts, then a circle opens from the
        # middle to show the app, so the window never turns a flat grey.
        content = 1.0 - _out_cubic(_seg(ms, 1550, 1750))
        fade = skip_fade * content
        radius = _out_cubic(_seg(ms, 1700, self.DURATION_MS)) * math.hypot(width, height) / 2.0 * 1.04
        ground = QPainterPath()
        ground.addRect(QRectF(0, 0, width, height))
        if radius > 0.5:
            ground.addEllipse(QPointF(width / 2.0, height / 2.0), radius, radius)
        ground.setFillRule(Qt.FillRule.OddEvenFill)
        p.setOpacity(skip_fade)
        p.setPen(Qt.PenStyle.NoPen)
        p.fillPath(ground, QColor(LOGO_INK))
        if fade <= 0.0:
            return
        p.setClipPath(ground)
        p.setOpacity(fade)

        # Scale the 800x500 design to fit, centred, and lift it a little as it fades.
        scale = min(width / self.DESIGN_W, height / self.DESIGN_H)
        scale = max(0.45, min(1.35, scale))
        lift = 1.0 + 0.04 * (1.0 - content)
        p.save()
        p.translate(width / 2.0, height / 2.0)
        p.scale(scale * lift, scale * lift)
        p.translate(-self.DESIGN_W / 2.0, -self.DESIGN_H / 2.0)

        glow_a = _out_cubic(_seg(ms, 0, 500))
        grad = QRadialGradient(QPointF(400, 225), 440)
        c0 = QColor(LOGO_MINT)
        c0.setAlphaF(0.22 * glow_a)
        c1 = QColor(LOGO_MINT)
        c1.setAlphaF(0.0)
        grad.setColorAt(0.0, c0)
        grad.setColorAt(1.0, c1)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(grad)
        p.drawRect(QRectF(-400, -300, 1600, 1100))

        self._draw_logo(p, ms, fade)
        sx, sy = self._draw_sorty_and_cards(p, ms, fade)
        k = _seg(ms, 1150, 1500)
        _draw_sparkles(
            p,
            [(sx - 4, sy + 6), (sx + 104, sy + 8), (sx + 112, sy + 60)],
            10.0 * math.sin(k * math.pi) if 0.0 < k < 1.0 else 0.0,
        )
        self._draw_words(p, ms, fade)
        p.restore()

    def _draw_logo(self, p: QPainter, ms: float, fade: float) -> None:
        lp = _out_back(_seg(ms, 60, 460))
        p.save()
        p.setOpacity(fade * _seg(ms, 60, 260))
        p.translate(330, 205)
        p.scale(0.6 + 0.4 * lp, 0.6 + 0.4 * lp)
        inner = draw_folder(p)
        # The arrow drops in from above and lands with a small bounce.
        ad = _out_back(_seg(ms, 220, 620))
        clip = QPainterPath()
        clip.addRoundedRect(inner, 10, 10)
        p.setClipPath(clip)
        draw_arrow(p, drop=52 - 52 * ad)
        p.restore()

    def _draw_sorty_and_cards(self, p: QPainter, ms: float, fade: float) -> tuple[float, float]:
        sp = _seg(ms, 420, 900)
        sx = 405.0
        if sp < 1.0:
            sy = 235.0 - 60.0 * math.sin(sp * math.pi * 0.5) * _out_cubic(sp) - 30.0 * math.sin(sp * math.pi) * (1.0 - sp)
        else:
            sy = 175.0
        squash = 1.0 - 0.12 * math.sin(_seg(ms, 880, 1080) * math.pi) if 880 < ms < 1080 else 1.0
        tilt = math.sin(_seg(ms, 1000, 1350) * math.pi * 2.0) * 6.0
        happy = ms > 1000
        blink = 960 < ms < 1020
        size = 64 * 1.6

        # Three files arc into Sorty's folder, one after another.
        for i, (color, label) in enumerate(CARD_COLORS):
            t = _seg(ms, 620 + i * 90, 980 + i * 90)
            if t <= 0.0:
                alpha = _seg(ms, 520 + i * 90, 620 + i * 90)
            elif t >= 1.0:
                alpha = 0.0
            else:
                alpha = 1.0 - _seg(t, 0.85, 1.0)
            if alpha <= 0.0:
                continue
            x0, y0 = ((250.0, 60.0), (600.0, 40.0), (690.0, 150.0))[i]
            x1, y1 = sx + 51.0, sy + 35.0
            e = _in_out(t)
            x = x0 + (x1 - x0) * e
            y = y0 + (y1 - y0) * e - 70.0 * math.sin(t * math.pi)
            p.save()
            p.setOpacity(fade * alpha)
            p.translate(x, y)
            p.rotate((1.0 - e) * (-20.0, 15.0, 25.0)[i])
            p.scale(1.0 - 0.6 * e, 1.0 - 0.6 * e)
            _draw_card(p, color, label)
            p.restore()

        p.save()
        p.setOpacity(fade * _seg(ms, 420, 560))
        p.translate(sx + size / 2.0, sy + size * 0.84)
        p.rotate(tilt)
        p.scale(2.0 - squash, squash)
        p.translate(-size / 2.0, -size * 0.84)
        self._puppet.draw(p, size, happy=happy, blink=blink)
        p.restore()
        return sx, sy

    def _draw_words(self, p: QPainter, ms: float, fade: float) -> None:
        font = _ui_font(40, bold=True)
        fm = QFontMetricsF(font)
        total = fm.horizontalAdvance(self.WORDMARK)
        x = 400.0 - total / 2.0
        rise = 12.0 * (1.0 - _out_cubic(_seg(ms, 800, 1300)))
        p.save()
        p.setFont(font)
        p.setPen(QColor("#FFFFFF"))
        for i, ch in enumerate(self.WORDMARK):
            q = _out_cubic(_seg(ms, 800 + i * 28, 1200 + i * 28))
            if q > 0.0:
                p.setOpacity(fade * q)
                p.drawText(QPointF(x, 318.0 + rise), ch)
            x += fm.horizontalAdvance(ch)
        tag_font = _ui_font(16)
        p.setFont(tag_font)
        p.setOpacity(fade * _seg(ms, 1100, 1400))
        p.setPen(QColor("#9AA4B2"))
        tw = QFontMetricsF(tag_font).horizontalAdvance(self.TAGLINE)
        p.drawText(QPointF(400.0 - tw / 2.0, 350.0), self.TAGLINE)
        p.setOpacity(fade)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#2A303B"))
        p.drawRoundedRect(QRectF(340, 372, 120, 3), 1.5, 1.5)
        p.setBrush(QColor(LOGO_MINT))
        p.drawRoundedRect(QRectF(340, 372, 120 * _in_out(_seg(ms, 900, 1650)), 3), 1.5, 1.5)
        p.restore()


class SortyStageOverlay(QWidget):
    """Click-through overlay that plays Sorty's Easter eggs over the window."""

    SCENES = {
        "benchy": 3900,
        "flip": 2600,
        "senpai": 3400,
        "owl": 3800,
        "rocket": 4200,
        "snow": 4300,
        "wizard": 3900,
        "orbit": 4400,
        "ra": 4500,
    }
    BENCHY_LAYERS = 30

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self._puppet = _SortyPuppet(self)
        self._clock = QElapsedTimer()
        self._timer = QTimer(self)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._tick)
        self._scene = ""
        self._ms = 0.0
        rng = random.Random(7)
        self._drops = [
            (rng.random(), rng.uniform(0, 700), rng.uniform(0, 360), RAIN_COLORS[i % len(RAIN_COLORS)])
            for i in range(28)
        ]
        self._petals = [
            (rng.random(), rng.uniform(0, 1400), rng.uniform(0, 360), rng.uniform(0.7, 1.3), PETAL_COLORS[i % 4])
            for i in range(34)
        ]
        self._stars = [
            (rng.random(), rng.uniform(0.04, 0.55), rng.uniform(0, 6.3), rng.uniform(1.2, 2.6))
            for _ in range(40)
        ]
        self._puffs = [(rng.uniform(-1, 1), rng.uniform(0, 500), rng.uniform(14, 26)) for _ in range(14)]
        self._flakes = [
            (rng.random(), rng.uniform(0, 2600), rng.uniform(0, 6.3), rng.uniform(1.6, 3.6)) for _ in range(60)
        ]
        self._glitter = [(rng.uniform(0, 6.3), rng.uniform(18, 70), rng.uniform(1.5, 3.2)) for _ in range(16)]
        self.played: list[str] = []
        self.hide()

    @property
    def scene(self) -> str:
        return self._scene

    def play(self, scene: str) -> bool:
        """Play one of ``SCENES``. Returns True when it is animating."""
        if scene not in self.SCENES:
            return False
        self.played.append(scene)
        if _quiet():
            return False
        parent = self.parentWidget()
        if parent is not None:
            self.setGeometry(parent.rect())
        self._scene = scene
        self._ms = 0.0
        self._clock.start()
        self.show()
        self.raise_()
        self._timer.start()
        return True

    def _tick(self) -> None:
        self._ms = float(self._clock.elapsed())
        if self._ms >= self.SCENES.get(self._scene, 0):
            self._timer.stop()
            self._scene = ""
            self.hide()
            return
        self.update()

    def render_frame(self, scene: str, ms: float, width: int = 900, height: int = 560) -> QPixmap:
        px = QPixmap(width, height)
        px.fill(QColor("#FFFFFF"))
        p = QPainter(px)
        try:
            self._draw(p, scene, ms, width, height)
        finally:
            p.end()
        return px

    def paintEvent(self, event) -> None:  # noqa: ANN001
        if not self._scene:
            return
        p = QPainter(self)
        try:
            self._draw(p, self._scene, self._ms, self.width(), self.height())
        finally:
            p.end()

    def _draw(self, p: QPainter, scene: str, ms: float, width: int, height: int) -> None:
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        total = self.SCENES.get(scene, 1)
        fade = _seg(ms, 0, 180) * (1.0 - _seg(ms, total - 300, total))
        if fade <= 0.0:
            return
        if scene == "benchy":
            self._draw_benchy(p, ms, fade, width, height)
        elif scene == "flip":
            self._draw_flip(p, ms, fade, width, height)
        elif scene == "senpai":
            self._draw_senpai(p, ms, fade, width, height)
        elif scene == "owl":
            self._draw_owl(p, ms, fade, width, height)
        elif scene == "rocket":
            self._draw_rocket(p, ms, fade, width, height)
        elif scene == "snow":
            self._draw_snow(p, ms, fade, width, height)
        elif scene == "wizard":
            self._draw_wizard(p, ms, fade, width, height)
        elif scene == "orbit":
            self._draw_orbit(p, ms, fade, width, height)
        elif scene == "ra":
            self._draw_ra(p, ms, fade, width, height)

    def _draw_benchy(self, p: QPainter, ms: float, fade: float, width: int, height: int) -> None:
        # A small card near the bottom of the window, like a print bed in a window.
        card = QRectF(width / 2.0 - 170, height - 250, 340, 210)
        p.save()
        p.setOpacity(fade)
        p.setPen(QPen(QColor("#D8DEE6"), 1.0))
        p.setBrush(QColor("#F5F7FA"))
        p.drawRoundedRect(card, 14, 14)
        p.translate(card.left() + 10, card.top() + 20)
        progress = _seg(ms, 300, 3300)
        layers = math.floor(progress * self.BENCHY_LAYERS) / self.BENCHY_LAYERS
        done = progress >= 1.0
        p.setPen(QColor("#11151C"))
        p.setFont(_ui_font(13, bold=True))
        msg = (
            "Printed in 30 layers. No supports needed!"
            if done
            else f"Sorty is printing a Benchy…  layer {max(1, int(layers * self.BENCHY_LAYERS))} of 30"
        )
        p.drawText(QPointF(8, 6), msg)
        # Bed and build plate.
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#C9D3DE"))
        p.drawRoundedRect(QRectF(0, 150, 320, 26), 6, 6)
        p.setBrush(QColor("#8B98A7"))
        p.drawRoundedRect(QRectF(70, 146, 120, 6), 2, 2)
        # The boat, revealed from the bottom up, one layer at a time.
        h = 60.0 * layers
        if h > 0.0:
            p.save()
            p.setClipRect(QRectF(60, 146 - h, 150, h))
            p.setPen(QPen(QColor("#B45309"), 1.5))
            p.setBrush(QColor("#FF9F0A"))
            hull = QPainterPath()
            hull.moveTo(86, 146)
            hull.lineTo(80, 122)
            hull.lineTo(184, 122)
            hull.lineTo(172, 146)
            hull.closeSubpath()
            p.drawPath(hull)
            p.drawRect(QRectF(112, 98, 44, 24))
            p.drawRect(QRectF(146, 86, 10, 12))
            p.setBrush(QColor("#FFD59A"))
            p.drawRoundedRect(QRectF(120, 104, 12, 10), 2, 2)
            p.restore()
        # Sorty glides back and forth above the newest layer, nozzle hat on.
        size = 64 * 1.3
        if done:
            sx, sy = 205.0, 40.0
        else:
            nx = 90.0 + 80.0 * (0.5 + 0.5 * math.sin(ms / 90.0))
            sx, sy = nx - size / 2.0, (146.0 - h) - 80.0
        p.save()
        p.translate(sx, sy)
        # While printing, the nozzle hat replaces any hat Sorty is wearing.
        hatless = None if done or sorty_skin() not in HAT_SKINS else "classic"
        self._puppet.draw(p, size, happy=done, skin=hatless)
        if not done:
            p.scale(size / 64.0, size / 64.0)
            p.setPen(QPen(QColor("#7B8594"), 1.0))
            p.setBrush(QColor("#C0C7D0"))
            p.drawRoundedRect(QRectF(22, 3, 20, 9), 2, 2)
            nozzle = QPainterPath()
            nozzle.moveTo(28, 12)
            nozzle.lineTo(36, 12)
            nozzle.lineTo(32, 18)
            nozzle.closeSubpath()
            p.setBrush(QColor("#7B8594"))
            p.drawPath(nozzle)
        p.restore()
        p.restore()

    def _draw_flip(self, p: QPainter, ms: float, fade: float, width: int, height: int) -> None:
        p.save()
        p.setOpacity(fade)
        # Little files rain down across the whole window.
        for fx, delay, spin, color in self._drops:
            t = _seg(ms, 500 + delay, 1700 + delay)
            if not 0.0 < t < 1.0:
                continue
            p.save()
            p.setOpacity(fade * (1.0 - _seg(t, 0.8, 1.0)))
            p.translate(fx * width, -20 + (height + 40) * t)
            p.rotate(spin + t * 300.0)
            p.setPen(QPen(QColor(255, 255, 255, 170), 1.0))
            p.setBrush(QColor(color))
            p.drawRoundedRect(QRectF(-7, -9, 14, 18), 2.5, 2.5)
            p.restore()
        # Sorty jumps, turns all the way over, and lands with a squash.
        size = 64 * 1.8
        prog = _seg(ms, 0, 900)
        base_y = height - size - 40
        y = base_y - 130.0 * math.sin(prog * math.pi)
        rot = -360.0 * _in_out(prog)
        squash = 1.0 - 0.15 * math.sin(_seg(ms, 900, 1100) * math.pi) if 900 < ms < 1100 else 1.0
        p.translate(width / 2.0, y + size * 0.84)
        p.rotate(rot)
        p.scale(1.0 / squash, squash)
        p.translate(-size / 2.0, -size * 0.84)
        self._puppet.draw(p, size, happy=ms > 500)
        p.restore()
        k = _seg(ms, 1000, 1400)
        if 0.0 < k < 1.0:
            cx = width / 2.0
            _draw_sparkles(
                p,
                [(cx - size * 0.6, base_y + 10), (cx + size * 0.6, base_y), (cx + size * 0.7, base_y + 60)],
                10.0 * math.sin(k * math.pi),
            )


    def _draw_senpai(self, p: QPainter, ms: float, fade: float, width: int, height: int) -> None:
        p.save()
        p.setOpacity(fade)
        # Cherry blossom petals drift down, swaying side to side.
        p.setPen(Qt.PenStyle.NoPen)
        for fx, delay, spin, scale, color in self._petals:
            t = _seg(ms, 100 + delay, 2100 + delay)
            if not 0.0 < t < 1.0:
                continue
            p.save()
            p.setOpacity(fade * (1.0 - _seg(t, 0.85, 1.0)))
            x = fx * width + 28.0 * math.sin(t * math.pi * 3.0 + spin)
            p.translate(x, -16 + (height + 32) * t)
            p.rotate(spin + t * 220.0)
            p.scale(scale, scale)
            p.setBrush(QColor(color))
            petal = QPainterPath()
            petal.moveTo(0, -7)
            petal.cubicTo(6, -6, 6, 5, 0, 7)
            petal.cubicTo(-6, 5, -6, -6, 0, -7)
            p.drawPath(petal)
            p.restore()
        # Sorty steps up, bows from the bottom edge, and stands back up.
        size = 64 * 1.7
        rise = _out_back(_seg(ms, 0, 450))
        base_y = height - size - 34 + (1.0 - rise) * (size + 40)
        bow = math.sin(_seg(ms, 700, 1900) * math.pi)
        cx = width / 2.0
        p.save()
        p.translate(cx, base_y + size * 0.86)
        p.rotate(24.0 * bow)
        p.translate(-size / 2.0, -size * 0.86)
        self._puppet.draw(p, size, happy=bow > 0.15, blink=0.0 < bow <= 0.15)
        p.restore()
        k = _seg(ms, 1500, 1900)
        if k > 0.0:
            p.setOpacity(fade * k)
            p.setFont(_ui_font(15, bold=True))
            text = "Senpai noticed you!"
            tw = QFontMetricsF(p.font()).horizontalAdvance(text)
            bubble = QRectF(cx + size * 0.45, base_y - 18, tw + 28, 34)
            p.setPen(QPen(QColor("#FF9EB5"), 1.5))
            p.setBrush(QColor("#FFF5F8"))
            p.drawRoundedRect(bubble, 17, 17)
            p.setPen(QColor("#B0234F"))
            p.drawText(bubble, Qt.AlignmentFlag.AlignCenter, text)
        p.restore()


    def _bubble(self, p: QPainter, text: str, x: float, y: float, colors: tuple[str, str, str]) -> None:
        edge, fill, ink = colors
        p.setFont(_ui_font(15, bold=True))
        tw = QFontMetricsF(p.font()).horizontalAdvance(text)
        bubble = QRectF(x, y, tw + 28, 34)
        p.setPen(QPen(QColor(edge), 1.5))
        p.setBrush(QColor(fill))
        p.drawRoundedRect(bubble, 17, 17)
        p.setPen(QColor(ink))
        p.drawText(bubble, Qt.AlignmentFlag.AlignCenter, text)

    def _draw_owl(self, p: QPainter, ms: float, fade: float, width: int, height: int) -> None:
        p.save()
        # Night falls over the window: a soft navy sky, a moon and twinkling stars.
        dusk = _seg(ms, 0, 600)
        p.setOpacity(fade * dusk)
        p.fillRect(QRectF(0, 0, width, height), QColor(14, 20, 48, 190))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#FFF6D5"))
        for fx, fy, phase, r in self._stars:
            twinkle = 0.45 + 0.55 * (0.5 + 0.5 * math.sin(ms / 260.0 + phase))
            p.setOpacity(fade * dusk * twinkle)
            p.drawEllipse(QPointF(fx * width, fy * height), r, r)
        p.setOpacity(fade * dusk)
        moon_c = QPointF(width - 110.0, 90.0 - 20.0 * (1.0 - _out_cubic(dusk)))
        moon = QPainterPath()
        moon.addEllipse(moon_c, 38, 38)
        bite = QPainterPath()
        bite.addEllipse(QPointF(moon_c.x() - 17, moon_c.y() - 10), 34, 34)
        p.setBrush(QColor("#FFE08A"))
        p.drawPath(moon.subtracted(bite))
        # Sorty pops up in his nightcap, gives a big yawn, and blinks sleepily.
        size = 64 * 1.7
        rise = _out_back(_seg(ms, 350, 850))
        cx = width / 2.0
        base_y = height - size - 34 + (1.0 - rise) * (size + 40)
        yawn = math.sin(_seg(ms, 1100, 2300) * math.pi)
        p.save()
        p.translate(cx, base_y + size)
        p.scale(1.0 + 0.05 * yawn, 1.0 + 0.09 * yawn)
        p.translate(-size / 2.0, -size)
        sleepy = 1300 < ms < 2200 or 2900 < ms < 3050
        self._puppet.draw(p, size, blink=sleepy, skin="owl")
        if yawn > 0.05:
            p.scale(size / 64.0, size / 64.0)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#5A1A2A"))
            p.drawEllipse(QPointF(32, 47), 3.0 * yawn + 0.5, 4.2 * yawn + 0.5)
        p.restore()
        # Little Zs drift up from his cap.
        p.setFont(_ui_font(18, bold=True))
        p.setPen(QColor("#CFE3FF"))
        for i in range(3):
            t = _seg(ms, 1500 + i * 380, 2900 + i * 380)
            if not 0.0 < t < 1.0:
                continue
            p.setOpacity(fade * math.sin(t * math.pi))
            p.drawText(QPointF(cx + size * 0.45 + 26 * t + i * 8, base_y + 10 - 90 * t), "z" if i < 2 else "Z")
        k = _seg(ms, 1900, 2300)
        if k > 0.0:
            p.setOpacity(fade * k)
            text = "Yaaawn… files can wait till morning."
            self._bubble(p, text, max(12.0, cx - size * 0.5 - 330), base_y - 30, ("#6E7FD8", "#EEF1FF", "#1C2E5A"))
        p.restore()

    def _draw_rocket(self, p: QPainter, ms: float, fade: float, width: int, height: int) -> None:
        p.save()
        p.setOpacity(fade)
        size = 64 * 1.6
        cx = width / 2.0
        ground = height - 34.0
        # 0-700 ms: rumble on the pad. 700-1500 ms: lift-off past the top edge.
        # 1900-3500 ms: drift back down under a parachute. Then a happy landing.
        if ms < 1500:
            self._draw_lift_off(p, ms, fade, size, cx, ground)
        else:
            ping = _seg(ms, 1450, 2150)
            if 0.0 < ping < 1.0:
                # A twinkle where he left the top of the window.
                _draw_sparkles(p, [(cx, 22.0), (cx - 30, 40.0), (cx + 26, 34.0)], 12.0 * math.sin(ping * math.pi))
            drift = _seg(ms, 1900, 3500)
            if drift > 0.0:
                self._draw_parachute(p, ms, fade, drift, size, cx, ground)
                k = _seg(ms, 3500, 3800)
                if k > 0.0:
                    p.setOpacity(fade * k)
                    sparkles = [(cx - size * 0.7, ground - size * 0.6), (cx + size * 0.7, ground - size * 0.8)]
                    _draw_sparkles(p, sparkles, 10.0 * math.sin(k * math.pi * 0.5))
                    colors = ("#64D2FF", "#F0FAFF", "#0A4B78")
                    self._bubble(p, "One small hop for Sorty!", cx + size * 0.55, ground - size - 20, colors)
        p.restore()

    def _draw_lift_off(self, p: QPainter, ms: float, fade: float, size: float, cx: float, ground: float) -> None:
        lift = _seg(ms, 700, 1500)
        y = ground - size - (ground + 40) * (lift * lift)
        shake = (1.0 - lift) * 2.5 * math.sin(ms / 14.0) if ms < 900 else 0.0
        x = cx - size / 2.0 + shake
        # Smoke puffs billow out along the bottom.
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#E5E5EA"))
        for dx, delay, r in self._puffs:
            t = _seg(ms, 500 + delay * 0.6, 1900 + delay)
            if not 0.0 < t < 1.0:
                continue
            p.setOpacity(fade * 0.8 * (1.0 - t))
            grow = r * (0.6 + t)
            p.drawEllipse(QPointF(cx + dx * 140 * _out_cubic(t), ground - 6 - 30 * t), grow, grow)
        p.setOpacity(fade)
        # The flame under Sorty.
        flame = 0.4 + 0.6 * _seg(ms, 200, 700)
        flick = 1.0 + 0.18 * math.sin(ms / 31.0)
        fx, fy = x + size / 2.0, y + size * 0.88
        for color, w, h in (("#FF9F0A", 22, 46), ("#FFD60A", 12, 30)):
            tongue = QPainterPath()
            tongue.moveTo(fx - w * flame, fy)
            tongue.quadTo(fx, fy + h * flame * flick * 1.6, fx + w * flame, fy)
            tongue.closeSubpath()
            p.setBrush(QColor(color))
            p.drawPath(tongue)
        p.save()
        p.translate(x, y)
        self._puppet.draw(p, size, happy=ms > 700, skin="rocket")
        p.restore()

    def _draw_parachute(
        self, p: QPainter, ms: float, fade: float, drift: float, size: float, cx: float, ground: float
    ) -> None:
        y = -size - 120 + (ground + 120) * _out_cubic(drift)
        x = cx + 40.0 * math.sin(drift * math.pi * 2.0) * (1.0 - drift)
        sway = 0.0 if drift >= 1.0 else 7.0 * math.sin(ms / 260.0)
        p.save()
        p.translate(x, y)
        p.rotate(sway)
        # A striped canopy with four lines down to Sorty, folded away once he lands.
        fold = _seg(ms, 3500, 3800)
        if fold < 1.0:
            p.setOpacity(fade * (1.0 - fold))
            top = -120.0
            canopy = QPainterPath()
            canopy.moveTo(-90, top + 50)
            canopy.cubicTo(-90, top - 20, 90, top - 20, 90, top + 50)
            canopy.closeSubpath()
            p.setPen(QPen(QColor("#B0000F"), 1.4))
            p.setBrush(QColor("#FF375F"))
            p.drawPath(canopy)
            p.save()
            p.setClipPath(canopy)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#FFFFFF"))
            for sx in (-54, -6, 42):
                p.drawRect(QRectF(sx, top - 30, 16, 90))
            p.restore()
            p.setPen(QPen(QColor("#8E8E93"), 1.2))
            for ax, bx in ((-88, -size * 0.38), (-30, -size * 0.18), (30, size * 0.18), (88, size * 0.38)):
                p.drawLine(QPointF(ax, top + 50), QPointF(bx, 10))
            p.setOpacity(fade)
        p.translate(-size / 2.0, 0)
        self._puppet.draw(p, size, happy=True, skin="rocket")
        p.restore()


    # ------------------------------------------------------------------
    # Snow Day: "let it snow" typed in the tester
    # ------------------------------------------------------------------
    SNOWMAN_PARTS = ((0.0, 34.0, "#5AC8FA", "PDF"), (-52.0, 25.0, "#30D158", "PNG"), (-92.0, 18.0, "#FFD60A", "3MF"))

    def _draw_snow(self, p: QPainter, ms: float, fade: float, width: int, height: int) -> None:
        p.save()
        # A cold blue hush settles over the window and a snow bank rises along the bottom.
        chill = _seg(ms, 0, 600)
        p.setOpacity(fade * chill)
        p.fillRect(QRectF(0, 0, width, height), QColor(24, 44, 82, 170))
        ground = height - 30.0
        bank = _out_cubic(_seg(ms, 200, 1200))
        drift = QPainterPath()
        drift.moveTo(0, height)
        drift.lineTo(0, ground + 18 - 18 * bank)
        drift.cubicTo(width * 0.3, ground - 14 * bank, width * 0.6, ground + 10 - 22 * bank, width, ground - 6 * bank)
        drift.lineTo(width, height)
        drift.closeSubpath()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#EEF3FA"))
        p.drawPath(drift)
        # Flakes drift down all the way through, swaying gently.
        p.setBrush(QColor("#FFFFFF"))
        for fx, delay, phase, r in self._flakes:
            t = ((ms + delay) % 2600.0) / 2600.0
            x = fx * width + 16.0 * math.sin(t * math.pi * 2.0 + phase)
            y = -10 + (height + 20) * t
            p.setOpacity(fade * chill * (0.55 + 0.45 * (r / 3.6)))
            p.drawEllipse(QPointF(x, y), r, r)
        p.setOpacity(fade)
        # Sorty pops up in his beanie and scarf and catches a flake.
        size = 64 * 1.6
        cx = width / 2.0 - 120.0
        rise = _out_back(_seg(ms, 300, 800))
        base_y = ground - size + 8 + (1.0 - rise) * (size + 40)
        catch = _seg(ms, 900, 1500)
        p.save()
        p.translate(cx - size / 2.0, base_y)
        self._puppet.draw(p, size, happy=catch >= 1.0, skin="snow")
        p.restore()
        if 0.0 < catch < 1.0:
            # One big flake floats down onto the top of his hat.
            p.setBrush(QColor("#FFFFFF"))
            p.drawEllipse(QPointF(cx + 30 * (1.0 - catch), base_y - 60 + 60 * _out_cubic(catch)), 5.0, 5.0)
        elif catch >= 1.0 and ms < 1900:
            _draw_sparkles(p, [(cx, base_y - 6)], 8.0 * math.sin(_seg(ms, 1500, 1900) * math.pi))
        # Three file cards roll in from the right and turn into a snowman, biggest first.
        sx = width / 2.0 + 140.0
        for i, (dy, r, color, label) in enumerate(self.SNOWMAN_PARTS):
            k = _seg(ms, 1300 + i * 450, 1800 + i * 450)
            if k <= 0.0:
                continue
            target = QPointF(sx, ground - r + dy - 4)
            if i == 0:
                target = QPointF(sx, ground - r + 2)
            elif i == 1:
                target = QPointF(sx, ground - 2 * 34.0 - r + 8)
            else:
                target = QPointF(sx, ground - 2 * 34.0 - 2 * 25.0 - r + 14)
            start = QPointF(width + 40.0, target.y())
            pos = start + (target - start) * _out_cubic(k)
            p.save()
            p.translate(pos)
            if k < 0.55:
                # Still a file card, tumbling as it rolls.
                p.rotate(-540.0 * k)
                grow = 1.0 + k
                p.scale(grow, grow)
                _draw_card(p, color, label)
            else:
                m = _seg(k, 0.55, 1.0)
                p.setOpacity(fade * (1.0 - m))
                p.save()
                p.scale(2.0, 2.0)
                _draw_card(p, color, label)
                p.restore()
                p.setOpacity(fade)
                p.setPen(QPen(QColor("#C9D6E8"), 1.5))
                p.setBrush(QColor("#FFFFFF"))
                p.drawEllipse(QPointF(0, 0), r * m, r * m)
            p.restore()
        face = _seg(ms, 2800, 3100)
        if face > 0.0:
            head = QPointF(sx, ground - 2 * 34.0 - 2 * 25.0 - 18.0 + 14)
            p.setOpacity(fade * face)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#1C1C1E"))
            p.drawEllipse(head + QPointF(-6, -4), 2.2, 2.2)
            p.drawEllipse(head + QPointF(6, -4), 2.2, 2.2)
            nose = QPainterPath()
            nose.moveTo(head + QPointF(0, 0))
            nose.lineTo(head + QPointF(16, 3))
            nose.lineTo(head + QPointF(0, 4))
            nose.closeSubpath()
            p.setBrush(QColor("#FF9F0A"))
            p.drawPath(nose)
            # Buttons that are tiny file icons, of course.
            body = QPointF(sx, ground - 2 * 34.0 - 25.0 + 8)
            for j in range(2):
                p.setBrush(QColor(("#5AC8FA", "#30D158")[j]))
                p.drawRoundedRect(QRectF(body.x() - 3.5, body.y() - 9 + j * 12, 7, 9), 1.5, 1.5)
        k = _seg(ms, 3000, 3300)
        if k > 0.0:
            p.setOpacity(fade * k)
            colors = ("#9CC4F2", "#F4F9FF", "#123A6B")
            self._bubble(p, "Snow day! Even files get to play.", max(12.0, cx - size * 0.6), base_y - 62, colors)
        p.restore()

    # ------------------------------------------------------------------
    # Sorty the Wise: "abracadabra" typed in the tester
    # ------------------------------------------------------------------
    def _draw_wizard(self, p: QPainter, ms: float, fade: float, width: int, height: int) -> None:
        p.save()
        dim = _seg(ms, 0, 500)
        p.setOpacity(fade * dim)
        p.fillRect(QRectF(0, 0, width, height), QColor(42, 26, 78, 175))
        p.setOpacity(fade)
        ground = height - 34.0
        size = 64 * 1.7
        cx = width / 2.0 - 130.0
        rise = _out_back(_seg(ms, 200, 700))
        base_y = ground - size + (1.0 - rise) * (size + 40)
        # The wand: a short wave, then a flick toward the messy file.
        wave = math.sin(_seg(ms, 800, 1500) * math.pi * 3.0) * (1.0 - _seg(ms, 1400, 1500))
        flick = _out_back(_seg(ms, 1400, 1600))
        angle = -40.0 + 18.0 * wave + 25.0 * flick
        hand = QPointF(cx + size * 0.42, base_y + size * 0.62)
        p.save()
        p.translate(cx - size / 2.0, base_y)
        self._puppet.draw(p, size, happy=ms > 2600, skin="wizard")
        p.restore()
        p.save()
        p.translate(hand)
        p.rotate(angle)
        p.setPen(QPen(QColor("#5B3A1E"), 5.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(QPointF(0, 0), QPointF(58, 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#FFFFFF"))
        p.drawEllipse(QPointF(60, 0), 5.0, 5.0)
        p.restore()
        tip_angle = math.radians(angle)
        tip = hand + QPointF(60 * math.cos(tip_angle), 60 * math.sin(tip_angle))
        if 800 < ms < 1600:
            _draw_sparkles(p, [(tip.x(), tip.y())], 6.0 + 3.0 * math.sin(ms / 60.0))
        # The messy file: wobbling, then gone in a puff of sparkles.
        fx, fy = width / 2.0 + 150.0, ground - 150.0
        if ms < 1700:
            p.save()
            p.translate(fx, fy)
            p.rotate(12.0 * math.sin(ms / 90.0) * _seg(ms, 300, 600))
            p.scale(2.0, 2.0)
            _draw_card(p, "#AEAEB2", "???")
            p.restore()
        if 1500 < ms < 2300:
            k = _seg(ms, 1500, 2300)
            p.setPen(Qt.PenStyle.NoPen)
            for a, dist, r in self._glitter:
                p.setOpacity(fade * (1.0 - k))
                p.setBrush(QColor("#FFD60A" if r > 2.3 else "#E9D8FF"))
                d = dist * _out_cubic(k) * 1.4
                p.drawEllipse(QPointF(fx + d * math.cos(a), fy + d * math.sin(a)), r, r)
            p.setOpacity(fade * (1.0 - k))
            p.setBrush(QColor(233, 216, 255, 150))
            p.drawEllipse(QPointF(fx, fy), 34 * _out_cubic(k) + 6, 30 * _out_cubic(k) + 6)
            p.setOpacity(fade)
        # The right folder appears, and the file pops out of it, all sorted.
        show = _out_back(_seg(ms, 1900, 2300))
        if show > 0.0:
            folder = QRectF(fx - 62, ground - 70, 124, 78)
            p.save()
            p.translate(folder.center())
            p.scale(show, show)
            p.translate(-folder.center())
            pop = _seg(ms, 2300, 2900)
            if pop > 0.0:
                cy = folder.top() + 20 - 70 * math.sin(pop * math.pi * 0.5) + 40 * _seg(ms, 3000, 3400)
                p.save()
                p.translate(folder.center().x(), cy)
                p.scale(1.8, 1.8)
                _draw_card(p, "#30D158", "PNG")
                p.restore()
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#0071E3"))
            p.drawRoundedRect(QRectF(folder.left(), folder.top() - 12, 50, 22), 6, 6)
            p.setBrush(QColor("#0A84FF"))
            p.drawRoundedRect(folder, 10, 10)
            p.setPen(QColor("#FFFFFF"))
            p.setFont(_ui_font(14, bold=True))
            p.drawText(folder, Qt.AlignmentFlag.AlignCenter, "Images")
            p.restore()
        k = _seg(ms, 2600, 2900)
        if k > 0.0:
            p.setOpacity(fade * k)
            _draw_sparkles(p, [(fx - 80, ground - 120), (fx + 78, ground - 140)], 9.0 * math.sin(k * math.pi * 0.5))
            self._bubble(p, "Ta-da! Sorted by magic.", cx + size * 0.4, base_y - 38, ("#B9A6FF", "#F6F2FF", "#3B2C8F"))
        p.restore()

    # ------------------------------------------------------------------
    # Sorty Ra: "praise the sun" typed in the tester
    # ------------------------------------------------------------------
    RA_PYRAMID_HEIGHT = 190.0
    RA_PYRAMID_HALF = 150.0
    RA_SUN_RADIUS = 40.0
    # The file cards that stack up into the pyramid, bottom row first: (row, place in row, colour, label).
    RA_CARDS = (
        (0, 0, "#5AC8FA", "PDF"),
        (0, 1, "#30D158", "PNG"),
        (0, 2, "#FFD60A", "3MF"),
        (1, 0, "#FF9F0A", "ZIP"),
        (1, 1, "#BF5AF2", "MP3"),
        (2, 0, "#64D2FF", "DOC"),
    )

    def ra_pyramid_spot(self, width: float, height: float) -> tuple[float, float]:
        """Where the pyramid stands: the middle of its base, and the ground it stands on."""
        return min(width / 2.0 + 150.0, width - self.RA_PYRAMID_HALF - 16.0), height - 30.0

    def _draw_ra(self, p: QPainter, ms: float, fade: float, width: int, height: int) -> None:
        p.save()
        px, ground = self.ra_pyramid_spot(width, height)
        top = ground - self.RA_PYRAMID_HEIGHT
        # Night over the desert, warming to dawn as the sun comes up.
        dusk = _seg(ms, 0, 600)
        dawn = _in_out(_seg(ms, 2300, 3400))
        sky = QLinearGradient(0, 0, 0, height)
        sky.setColorAt(0.0, QColor(int(28 + 40 * dawn), int(20 + 44 * dawn), int(66 + 50 * dawn), 190))
        sky.setColorAt(1.0, QColor(int(120 + 125 * dawn), int(58 + 92 * dawn), int(48 + 6 * dawn), 180))
        p.setOpacity(fade * dusk)
        p.fillRect(QRectF(0, 0, width, height), sky)
        # The last stars fade as the day comes.
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#FFF8E1"))
        for sx, sy, phase, r in self._stars:
            p.setOpacity(fade * dusk * (1.0 - dawn) * (0.45 + 0.4 * math.sin(ms / 260.0 + phase)))
            p.drawEllipse(QPointF(sx * width, sy * height), r * 0.7, r * 0.7)
        # The sun rises behind the pyramid and stops just above its tip, rays turning slowly.
        rise = _out_cubic(_seg(ms, 2300, 3400))
        if rise > 0.0:
            r = self.RA_SUN_RADIUS
            sun = QPointF(px, ground + r - (self.RA_PYRAMID_HEIGHT + 2.0 * r) * rise)
            p.setOpacity(fade * rise)
            glow = QRadialGradient(sun, r * 3.4)
            glow.setColorAt(0.0, QColor(255, 214, 10, 150))
            glow.setColorAt(1.0, QColor(255, 159, 10, 0))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(glow)
            p.drawEllipse(sun, r * 3.4, r * 3.4)
            p.save()
            p.translate(sun)
            p.rotate(ms / 40.0)
            p.setPen(QPen(QColor(255, 214, 10, 210), 5.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            for i in range(12):
                p.rotate(30.0)
                far = r * (1.62 if i % 2 == 0 else 1.38) + 3.0 * math.sin(ms / 130.0 + i)
                p.drawLine(QPointF(0, -r * 1.2), QPointF(0, -far))
            p.restore()
            p.setPen(QPen(QColor("#FFD60A"), 4.0))
            p.setBrush(QColor("#E5391B"))
            p.drawEllipse(sun, r, r)
        p.setOpacity(fade)
        # Dunes roll in along the bottom.
        sand = _out_cubic(_seg(ms, 200, 1100))
        dune = QPainterPath()
        dune.moveTo(0, height)
        dune.lineTo(0, ground + 26 - 30 * sand)
        dune.cubicTo(width * 0.25, ground - 22 * sand, width * 0.55, ground + 18 - 20 * sand, width, ground + 4 - 12 * sand)
        dune.lineTo(width, height)
        dune.closeSubpath()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#D9A44A"))
        p.drawPath(dune)
        # File cards drop in and stack up, three, then two, then one.
        built = _seg(ms, 2400, 2900)
        card_w, card_h = 26 * 2.6, 32 * 1.9
        if built < 1.0:
            for i, (row, place, color, label) in enumerate(self.RA_CARDS):
                k = _seg(ms, 900 + i * 230, 1250 + i * 230)
                if k <= 0.0:
                    continue
                in_row = 3 - row
                tx = px + (place - (in_row - 1) / 2.0) * (card_w + 6.0)
                ty = ground - card_h / 2.0 - row * (card_h + 2.0)
                bounce = math.sin(_seg(k, 0.7, 1.0) * math.pi) * -6.0
                y = -40.0 + (ty + 40.0) * min(1.0, _out_cubic(k / 0.7)) + bounce
                p.save()
                p.setOpacity(fade * (1.0 - built))
                p.translate(tx, y)
                p.rotate(40.0 * (1.0 - min(1.0, k / 0.7)) * (1 if i % 2 else -1))
                p.scale(2.6, 1.9)
                _draw_card(p, color, label)
                p.restore()
        # The stack turns to gold: a pyramid with a sunlit side, a shaded side and courses of stone.
        if built > 0.0:
            half = self.RA_PYRAMID_HALF
            apex = QPointF(px, top)
            ridge = QPointF(px + half * 0.28, ground)
            p.setOpacity(fade * built)
            p.setPen(Qt.PenStyle.NoPen)
            lit = QPainterPath()
            lit.moveTo(apex)
            lit.lineTo(px - half, ground)
            lit.lineTo(ridge)
            lit.closeSubpath()
            p.setBrush(QColor("#F5B91C"))
            p.drawPath(lit)
            shade = QPainterPath()
            shade.moveTo(apex)
            shade.lineTo(ridge)
            shade.lineTo(px + half, ground)
            shade.closeSubpath()
            p.setBrush(QColor("#B97A12"))
            p.drawPath(shade)
            p.setPen(QPen(QColor(120, 74, 0, 110), 1.4))
            for j in range(1, 5):
                f = j / 5.0
                y = top + self.RA_PYRAMID_HEIGHT * f
                p.drawLine(QPointF(px - half * f, y), QPointF(px + half * 0.28 * f, y))
            # A bright capstone.
            cap = QPainterPath()
            cap.moveTo(apex)
            cap.lineTo(px - half * 0.16, top + self.RA_PYRAMID_HEIGHT * 0.16)
            cap.lineTo(px + half * 0.16, top + self.RA_PYRAMID_HEIGHT * 0.16)
            cap.closeSubpath()
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#FFF3B0"))
            p.drawPath(cap)
        p.setOpacity(fade)
        # Sorty Ra rises on the left and beams when the sun is up.
        size = 64 * 1.7
        cx = min(width / 2.0 - 130.0, px - self.RA_PYRAMID_HALF - size * 0.75)
        up = _out_back(_seg(ms, 300, 800))
        base_y = ground - size + 6 + (1.0 - up) * (size + 40)
        halo = _seg(ms, 2900, 3400)
        if halo > 0.0:
            p.setOpacity(fade * halo * (0.75 + 0.25 * math.sin(ms / 160.0)))
            shine = QRadialGradient(QPointF(cx, base_y + size * 0.12), size * 0.75)
            shine.setColorAt(0.0, QColor(255, 214, 10, 170))
            shine.setColorAt(1.0, QColor(255, 214, 10, 0))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(shine)
            p.drawEllipse(QPointF(cx, base_y + size * 0.12), size * 0.75, size * 0.75)
            p.setOpacity(fade)
        p.save()
        p.translate(cx - size / 2.0, base_y)
        self._puppet.draw(p, size, happy=ms > 2900, skin="ra")
        p.restore()
        k = _seg(ms, 3300, 3600)
        if k > 0.0:
            p.setOpacity(fade * k)
            _draw_sparkles(p, [(px - 26, top - 4), (px + 30, top + 18)], 9.0 * math.sin(k * math.pi * 0.5))
            colors = ("#F5B91C", "#FFF8E1", "#7A4B00")
            self._bubble(p, "Praise the sun! Sorted for eternity.", max(12.0, cx - size * 0.85), base_y - 80, colors)
        p.restore()

    # ------------------------------------------------------------------
    # The star beside Space Cadet: Sorty goes into orbit (Space theme)
    # ------------------------------------------------------------------
    def _draw_orbit(self, p: QPainter, ms: float, fade: float, width: int, height: int) -> None:
        p.save()
        dark = _seg(ms, 0, 700)
        p.setOpacity(fade * dark)
        sky = QRadialGradient(QPointF(width * 0.7, height * 0.2), max(width, height) * 0.9)
        sky.setColorAt(0.0, QColor("#3B2A7A"))
        sky.setColorAt(0.55, QColor("#121735"))
        sky.setColorAt(1.0, QColor("#070914"))
        p.fillRect(QRectF(0, 0, width, height), sky)
        # Stars rush past for a moment, then settle and twinkle.
        warp = 1.0 - _seg(ms, 300, 1300)
        p.setPen(Qt.PenStyle.NoPen)
        center = QPointF(width / 2.0, height / 2.0)
        for fx, fy, phase, r in self._stars:
            pt = QPointF(fx * width, fy * height * 1.8)
            if warp > 0.0:
                streak = (pt - center) * (0.25 * warp)
                p.setOpacity(fade * dark * 0.9)
                p.setPen(QPen(QColor("#E8ECFF"), r * 0.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                p.drawLine(pt, pt + streak)
                p.setPen(Qt.PenStyle.NoPen)
            twinkle = 0.45 + 0.55 * (0.5 + 0.5 * math.sin(ms / 240.0 + phase))
            p.setOpacity(fade * dark * twinkle)
            p.setBrush(QColor("#FFFFFF"))
            p.drawEllipse(pt, r * 0.8, r * 0.8)
        # A purple planet with a ring rises in the middle.
        grow = _out_back(_seg(ms, 600, 1300))
        planet = QPointF(width / 2.0, height / 2.0 + 20)
        pr = 70.0 * grow
        orbit_rx, orbit_ry = 190.0, 62.0
        lap = _seg(ms, 1100, 3600)
        theta = -math.pi / 2.0 + lap * math.pi * 2.0 * 1.25
        sorty_pos = QPointF(planet.x() + orbit_rx * math.cos(theta), planet.y() + orbit_ry * math.sin(theta))
        behind = math.sin(theta) < 0.0
        size = 64 * 1.2
        p.setOpacity(fade * dark)
        if pr > 0.0:
            p.setPen(QPen(QColor(157, 140, 255, 150), 3.0))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(planet, orbit_rx * grow, orbit_ry * grow)
        if lap > 0.0 and behind:
            self._draw_orbiting_sorty(p, sorty_pos, size, ms)
        if pr > 0.0:
            glow = QRadialGradient(planet - QPointF(pr * 0.35, pr * 0.35), pr * 1.4)
            glow.setColorAt(0.0, QColor("#9D8CFF"))
            glow.setColorAt(1.0, QColor("#4A36B8"))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(glow)
            p.drawEllipse(planet, pr, pr)
            p.setBrush(QColor(255, 255, 255, 40))
            p.drawEllipse(planet + QPointF(pr * 0.3, pr * 0.15), pr * 0.22, pr * 0.14)
            p.drawEllipse(planet + QPointF(-pr * 0.25, pr * 0.45), pr * 0.15, pr * 0.09)
        if lap > 0.0 and not behind:
            self._draw_orbiting_sorty(p, sorty_pos, size, ms)
        k = _seg(ms, 3500, 3800)
        if k > 0.0:
            p.setOpacity(fade * k)
            text = "Welcome to orbit. Space theme unlocked!"
            p.setFont(_ui_font(15, bold=True))
            tw = QFontMetricsF(p.font()).horizontalAdvance(text) + 28
            self._bubble(p, text, width / 2.0 - tw / 2.0, 40.0, ("#9D8CFF", "#F2EEFF", "#2B206E"))
        p.restore()

    def _draw_orbiting_sorty(self, p: QPainter, pos: QPointF, size: float, ms: float) -> None:
        p.save()
        p.translate(pos)
        p.rotate(10.0 * math.sin(ms / 300.0))
        p.translate(-size / 2.0, -size / 2.0)
        self._puppet.draw(p, size, happy=True, skin="rocket")
        p.restore()


class KonamiWatcher(QObject):
    """Watches key presses in one window for ↑ ↑ ↓ ↓ ← → ← → B A. Never eats a key.

    It listens to the window and to the control that has the keyboard, and to nothing
    else: a filter on the whole app would run for every event of every control.
    """

    matched = Signal()

    def __init__(self, window: QWidget) -> None:
        super().__init__(window)
        self._window = window
        self._focused: QWidget | None = None
        self._pos = 0
        self._last: tuple[int, int] | None = None
        window.installEventFilter(self)
        app = QApplication.instance()
        if app is not None:
            app.focusChanged.connect(self._follow_focus)
            self._follow_focus()

    def _follow_focus(self) -> None:
        """Listen to the control the keyboard moved to, and stop listening to the last one."""
        if not shiboken6.isValid(self) or not shiboken6.isValid(self._window):
            return
        if self._focused is not None and shiboken6.isValid(self._focused):
            self._focused.removeEventFilter(self)
        self._focused = None
        now = QApplication.focusWidget()
        if now is not None and now is not self._window and now.window() is self._window:
            now.installEventFilter(self)
            self._focused = now

    def feed(self, key: int) -> bool:
        """Advance with one key. Returns True when the whole code was just typed."""
        if key == KONAMI[self._pos]:
            self._pos += 1
        elif key == KONAMI[0]:
            # Up, Up, Up still ends with Up, Up: keep the start of the code.
            self._pos = 2 if self._pos == 2 else 1
        else:
            self._pos = 0
        if self._pos == len(KONAMI):
            self._pos = 0
            self.matched.emit()
            return True
        return False

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        if event.type() != QEvent.Type.KeyPress or not isinstance(obj, QWidget):
            return False
        try:
            if obj.window() is not self._window or event.isAutoRepeat():
                return False
            # A key a child ignores is passed up to its parent and seen again; count it once.
            stamp = (int(event.timestamp()), int(event.key()))
            if stamp == self._last:
                return False
            self._last = stamp
            self.feed(int(event.key()))
        except RuntimeError:
            return False
        return False
