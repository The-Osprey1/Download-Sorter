"""Light and dark appearance.

The app's styles are written once, for dark mode. In light mode every colour
in a stylesheet (and every colour a painter asks for through :func:`c`) is
turned into its light counterpart by one rule, so a new screen gets a light
version for free and the two can never drift apart:

* Dark greys used for surfaces become near-white surfaces. Cards stay one step
  lighter than the window, as in dark mode (white cards on a light grey window).
* Mid greys used for borders and dividers become light greys.
* Light greys used for text become dark greys, keeping their order
  (primary text darkest, secondary lighter).
* Bright accents (blue, green, amber, red) are darkened so they keep their
  contrast on white; dark tinted backgrounds become pale tints of the same hue.
* Pure white (#FFFFFF) stays white: it is the text on blue buttons.

Which one shows follows Windows (Settings > Personalisation > Colours) unless
the person picks Light or Dark in Settings.

Space is a secret third look, unlocked by an Easter egg (see
``sorty_skins.STAR_EGG``). It works the same way, from the dark styles: greys
become deep night-sky blues, blue accents become violet, and cyan stays cyan.
The main window also paints a few stars behind everything (:func:`draw_stars`).
"""

from __future__ import annotations

import colorsys
import re
from functools import lru_cache
from typing import Any

APPEARANCES = ("system", "light", "dark", "space")
MODES = ("light", "dark", "space")

_mode = "dark"
_installed = False
_original_set_stylesheet: Any = None
_DARK_CSS_PROP = "dsDarkCss"

_HEX = re.compile(r"#([0-9A-Fa-f]{8}|[0-9A-Fa-f]{6}|[0-9A-Fa-f]{3})\b")
_RGB = re.compile(r"rgba?\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})\s*(,\s*[\d.]+\s*)?\)")


def mode() -> str:
    """'light', 'dark' or 'space': what is showing now."""
    return _mode


def is_space() -> bool:
    return _mode == "space"


def is_light() -> bool:
    return _mode == "light"


def _clamp(value: float) -> float:
    return max(0.0, min(1.0, value))


@lru_cache(maxsize=4096)
def light_rgb(r: int, g: int, b: int) -> tuple[int, int, int]:
    """The light-mode counterpart of one dark-mode colour."""
    if (r, g, b) == (255, 255, 255):
        return (r, g, b)
    h, lightness, s = colorsys.rgb_to_hls(r / 255.0, g / 255.0, b / 255.0)
    if s < 0.22 or lightness < 0.02:
        # A grey (a hint of tint is kept).
        if lightness <= 0.12:
            new_l = _clamp(0.955 + (lightness - 0.07) * 0.9)  # surfaces: window, cards
        elif lightness < 0.45:
            new_l = _clamp(1.12 - 1.4 * lightness)  # hover, borders, dividers, muted
        else:
            new_l = _clamp(0.92 - 0.85 * lightness)  # text
        new_s = min(s, 0.06)
    elif lightness < 0.3:
        # A dark tinted background (a green or blue wash behind a badge).
        new_l = _clamp(1.0 - lightness * 0.6)
        new_s = s * 0.7
    else:
        # An accent: darker so it reads on white.
        factor = 0.7 if lightness > 0.6 else 0.78
        new_l = lightness * factor
        new_s = s
    nr, ng, nb = colorsys.hls_to_rgb(h, new_l, new_s)
    return (round(nr * 255), round(ng * 255), round(nb * 255))


@lru_cache(maxsize=4096)
def space_rgb(r: int, g: int, b: int) -> tuple[int, int, int]:
    """The Space counterpart of one dark-mode colour."""
    if (r, g, b) == (255, 255, 255):
        return (r, g, b)
    h, lightness, s = colorsys.rgb_to_hls(r / 255.0, g / 255.0, b / 255.0)
    if s < 0.22 or lightness < 0.02:
        if lightness <= 0.12:
            # Surfaces: the window and cards become a deep night-sky navy.
            new_h, new_l, new_s = 0.64, _clamp(0.075 + (lightness - 0.07) * 1.25), 0.5
        elif lightness < 0.45:
            # Hover, borders and dividers: a dusky indigo.
            new_h, new_l, new_s = 0.66, _clamp(lightness * 1.08), 0.3
        else:
            # Text keeps its brightness with a faint starlight lavender.
            new_h, new_l, new_s = 0.67, lightness, min(0.35, 0.12 + s)
    elif lightness < 0.3:
        # A dark tinted wash: kept, nudged toward the night sky.
        new_h, new_l, new_s = h, lightness, s
    elif 0.555 <= h <= 0.65:
        # Blue accents (buttons, selection, links) turn violet.
        new_h, new_l, new_s = 0.705, _clamp(min(0.7, lightness + 0.1)), 0.95
    else:
        return (r, g, b)
    nr, ng, nb = colorsys.hls_to_rgb(new_h, new_l, new_s)
    return (round(nr * 255), round(ng * 255), round(nb * 255))


def _hex_through(color: str, fn: Any) -> str:
    text = color.lstrip("#")
    if len(text) == 3:
        text = "".join(ch * 2 for ch in text)
    alpha = ""
    if len(text) == 8:  # Qt's #AARRGGBB
        alpha, text = text[:2], text[2:]
    r, g, b = (int(text[i : i + 2], 16) for i in (0, 2, 4))
    nr, ng, nb = fn(r, g, b)
    return f"#{alpha}{nr:02X}{ng:02X}{nb:02X}"


def space_hex(color: str) -> str:
    """'#0A84FF' -> its Space counterpart."""
    return _hex_through(color, space_rgb)


def light_hex(color: str) -> str:
    """'#0A84FF' -> its light counterpart, same length and case style."""
    text = color.lstrip("#")
    if len(text) == 3:
        text = "".join(ch * 2 for ch in text)
    alpha = ""
    if len(text) == 8:  # Qt's #AARRGGBB
        alpha, text = text[:2], text[2:]
    r, g, b = (int(text[i : i + 2], 16) for i in (0, 2, 4))
    nr, ng, nb = light_rgb(r, g, b)
    return f"#{alpha}{nr:02X}{ng:02X}{nb:02X}"


def _convert_css(css: str, fn: Any) -> str:
    if not css:
        return css

    def hex_sub(match: re.Match[str]) -> str:
        return _hex_through(match.group(0), fn)

    def rgb_sub(match: re.Match[str]) -> str:
        r, g, b = (min(255, int(match.group(i))) for i in (1, 2, 3))
        nr, ng, nb = fn(r, g, b)
        rest = match.group(4)
        if rest:
            return f"rgba({nr}, {ng}, {nb}{rest})"
        return f"rgb({nr}, {ng}, {nb})"

    return _RGB.sub(rgb_sub, _HEX.sub(hex_sub, css))


def light_css(css: str) -> str:
    """Every colour in a stylesheet turned into its light counterpart."""
    return _convert_css(css, light_rgb)


def space_css(css: str) -> str:
    """Every colour in a stylesheet turned into its Space counterpart."""
    return _convert_css(css, space_rgb)


def css(text: str) -> str:
    """A stylesheet for what is showing now."""
    if _mode == "light":
        return light_css(text)
    if _mode == "space":
        return space_css(text)
    return text


def c(color: str) -> str:
    """A colour for a painter, for what is showing now."""
    if not color.startswith("#"):
        return color
    if _mode == "light":
        return light_hex(color)
    if _mode == "space":
        return space_hex(color)
    return color


def qcolor(*args: Any) -> Any:
    """A ``QColor`` for a painter, turned light in light mode.

    Takes what ``QColor`` takes (a '#RRGGBB' string, r, g, b[, a] numbers or
    another colour). Pure black stays black: it is only used for shadows.
    """
    from PySide6.QtGui import QColor

    color = QColor(*args)
    if _mode == "dark" or not color.isValid():
        return color
    r, g, b, a = color.red(), color.green(), color.blue(), color.alpha()
    if (r, g, b) == (0, 0, 0):
        return color
    nr, ng, nb = (light_rgb if _mode == "light" else space_rgb)(r, g, b)
    return QColor(nr, ng, nb, a)


def resolve(preference: str | None, app: Any = None) -> str:
    """The mode for a saved preference ('system', 'light', 'dark' or 'space')."""
    if preference in MODES:
        return preference
    try:
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QGuiApplication

        app = app or QGuiApplication.instance()
        if app is not None and app.styleHints().colorScheme() == Qt.ColorScheme.Light:
            return "light"
    except Exception:  # noqa: BLE001 - an old Qt or no screen: stay dark
        pass
    return "dark"


def install(preference: str | None = "system") -> str:
    """Route every stylesheet through :func:`css` and follow Windows' setting.

    Call once, after the QApplication exists and before any window is built.
    Returns the appearance now showing.
    """
    global _installed, _original_set_stylesheet, _mode
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtWidgets import QWidget

    _mode = resolve(preference)
    if not _installed:
        _original_set_stylesheet = QWidget.setStyleSheet

        def set_style_sheet(widget: QWidget, text: str) -> None:
            text = text or ""
            try:
                widget.setProperty(_DARK_CSS_PROP, text)
            except RuntimeError:
                pass
            _original_set_stylesheet(widget, css(text))

        QWidget.setStyleSheet = set_style_sheet  # type: ignore[method-assign]
        _installed = True
        app = QGuiApplication.instance()
        if app is not None:
            try:
                app.styleHints().colorSchemeChanged.connect(lambda _scheme: _follow_system())
            except (AttributeError, RuntimeError):
                pass
    return _mode


_preference = "system"


def set_preference(preference: str | None) -> str:
    """Switch now (Settings > General > Appearance). Returns what shows."""
    global _preference
    _preference = preference if preference in APPEARANCES else "system"
    apply(resolve(_preference))
    return _mode


def _follow_system() -> None:
    if _preference == "system":
        apply(resolve("system"))


def apply(new_mode: str) -> None:
    """Restyle every open widget for ``new_mode`` ('light', 'dark' or 'space')."""
    global _mode
    if new_mode not in MODES or new_mode == _mode:
        _mode = new_mode if new_mode in MODES else _mode
        return
    _mode = new_mode
    if _original_set_stylesheet is None:
        return
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    if app is None:
        return
    for widget in app.allWidgets():
        try:
            dark = widget.property(_DARK_CSS_PROP)
            if isinstance(dark, str) and dark:
                _original_set_stylesheet(widget, css(dark))
            widget.update()
        except RuntimeError:
            continue


# A fixed scatter of stars for the Space look: (x, y) as fractions of the
# window, radius in pixels, brightness 0..1. Fixed so it never shifts.
_STARS = tuple(
    ((i * 0.6180339887) % 1.0, (i * 0.7548776662 + 0.13) % 1.0, 0.6 + (i * 37 % 10) / 14.0, 0.2 + (i * 53 % 10) / 22.0)
    for i in range(1, 56)
)


def draw_stars(painter: Any, width: int, height: int) -> None:
    """Space look: a quiet star field and a soft planet glow behind the window."""
    from PySide6.QtCore import QPointF
    from PySide6.QtGui import QColor, QRadialGradient
    from PySide6.QtCore import Qt

    glow = QRadialGradient(QPointF(width * 0.92, height * 1.02), max(width, height) * 0.55)
    glow.setColorAt(0.0, QColor(94, 75, 216, 70))
    glow.setColorAt(1.0, QColor(94, 75, 216, 0))
    painter.fillRect(0, 0, width, height, glow)
    painter.setPen(Qt.PenStyle.NoPen)
    for fx, fy, r, bright in _STARS:
        painter.setBrush(QColor(235, 238, 255, int(255 * min(1.0, bright))))
        painter.drawEllipse(QPointF(fx * width, fy * height), r, r)
