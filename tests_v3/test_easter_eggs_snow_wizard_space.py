"""Snow Day, Sorty the Wise, and the secret Space theme behind the star beside Space Cadet.

Nothing here reads the clock: scenes are drawn with ``render_frame(ms)`` at fixed
moments, and every secret is found by typing or clicking.
"""

from __future__ import annotations

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPixmap
from PySide6.QtWidgets import QWidget

from download_sorter.config import Config, load_config, save_config
from download_sorter.paths import AppPaths
from download_sorter.service import SorterService
from download_sorter.sorty_skins import (
    ALL_EGGS,
    EGGS,
    STAR_EGG,
    normalize_eggs,
    skin,
    skin_for_egg,
    space_theme_unlocked,
    star_shows,
)
from download_sorter.sorty_skins import tester_egg as egg_for_word
from download_sorter.ui import appearance
from download_sorter.ui.main_window import MainWindow
from download_sorter.ui.motion import SortyMascotWidget, set_sorty_skin
from download_sorter.ui.sorty_scenes import HAT_SKINS, SortyStageOverlay


@pytest.fixture(autouse=True)
def _reset_looks():
    yield
    set_sorty_skin("classic")
    appearance.set_preference("dark")


@pytest.fixture
def make_win(v3_qapp, app_paths: AppPaths, monkeypatch: pytest.MonkeyPatch):
    made: list[MainWindow] = []

    def _make(**changes) -> MainWindow:
        monkeypatch.setattr("download_sorter.ui.settings_tab.is_startup_enabled", lambda: False)
        monkeypatch.setattr("download_sorter.ui.settings_tab.is_context_menu_enabled", lambda: False)
        cfg = Config.with_starter_defaults()
        for key, value in changes.items():
            setattr(cfg, key, value)
        cfg.__post_init__()
        save_config(cfg, app_paths)
        win = MainWindow(SorterService(app_paths))
        made.append(win)
        return win

    yield _make
    for win in made:
        win.close()


def _pixels(px: QPixmap) -> list[int]:
    img = px.toImage()
    return [img.pixel(x, y) for x in range(0, img.width(), 3) for y in range(0, img.height(), 3)]


# ---------------------------------------------------------------------------
# The words and the looks
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("typed", "egg"),
    [
        ("let it snow", "snow"),
        ("Let It Snow!", "snow"),
        ("  let   it  snow ", "snow"),
        ("abracadabra", "wizard"),
        ("ABRACADABRA!", "wizard"),
        ("benchy", "benchy"),
        ("senpai", "senpai"),
        ("let it", None),
        ("snow.png", None),
        ("abracadabra.pdf", None),
        ("", None),
    ],
)
def test_tester_words(typed: str, egg: str | None) -> None:
    assert egg_for_word(typed) == egg


def test_new_looks_and_secret_count() -> None:
    assert skin_for_egg("snow").name == "Snow Day"
    assert skin_for_egg("wizard").name == "Sorty the Wise"
    assert "snow" in HAT_SKINS and "wizard" in HAT_SKINS
    # The star is a secret of its own, but it unlocks a theme, not a look.
    assert STAR_EGG in ALL_EGGS and STAR_EGG not in EGGS
    assert skin_for_egg(STAR_EGG) is None
    assert normalize_eggs(["star", "snow", "nope", "star"]) == ["star", "snow"]


def test_new_looks_are_drawn_differently(v3_qapp) -> None:
    drawn = {}
    for skin_id in ("classic", "snow", "wizard"):
        px = QPixmap(64, 64)
        px.fill(QColor("#1C1C1E"))
        s = SortyMascotWidget(64)
        s.set_skin(skin_id)
        s.grab()  # paints without errors
        s.render(px)
        drawn[skin_id] = _pixels(px)
    assert len({tuple(v) for v in drawn.values()}) == 3


def test_star_shows_after_space_cadet_and_unlocks_space() -> None:
    assert not star_shows([])
    assert not star_shows(["snow"])
    assert star_shows(["rocket"])
    assert not space_theme_unlocked(["rocket"])
    assert space_theme_unlocked(["rocket", "star"])


def test_space_appearance_needs_its_secret() -> None:
    cfg = Config(appearance="space")
    cfg.__post_init__()
    assert cfg.appearance == "system"
    cfg = Config(appearance="space", found_eggs=["rocket", "star"])
    cfg.__post_init__()
    assert cfg.appearance == "space"
    assert Config.from_dict(cfg.to_dict()).appearance == "space"


# ---------------------------------------------------------------------------
# The scenes (pure functions of time)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("scene", ["snow", "wizard", "orbit"])
def test_scenes_draw_every_moment(v3_qapp, scene: str) -> None:
    host = QWidget()
    stage = SortyStageOverlay(host)
    total = stage.SCENES[scene]
    assert 3000 <= total <= 5000
    blank = _pixels(stage.render_frame(scene, 0, 600, 400))
    frames = [_pixels(stage.render_frame(scene, t, 600, 400)) for t in range(100, total, 300)]
    assert all(f != blank for f in frames[1:])
    # The middle and the end look different: things happen.
    assert frames[len(frames) // 2] != frames[-1]
    # Faded away at the very end.
    assert _pixels(stage.render_frame(scene, total, 600, 400)) == blank
    host.deleteLater()


def test_snowman_is_built_by_the_end(v3_qapp) -> None:
    host = QWidget()
    stage = SortyStageOverlay(host)
    width, height = 900, 560
    img = stage.render_frame("snow", 3600, width, height).toImage()
    sx = int(width / 2 + 140)
    ground = height - 30
    # The bottom snowball is white where the file card rolled in.
    assert QColor(img.pixel(sx, ground - 30)).lightness() > 240
    host.deleteLater()


# ---------------------------------------------------------------------------
# In the app
# ---------------------------------------------------------------------------
def test_typing_let_it_snow_and_abracadabra(make_win) -> None:
    win = make_win()
    win.folders_tab.tester.setText("Let it snow!")
    assert win.service.config.found_eggs == ["snow"]
    assert "Snow Day" in win.banner.text()
    assert win._sorty_stage.played[-1] == "snow"

    win.folders_tab.tester.setText("abracadabra")
    assert win.service.config.found_eggs == ["snow", "wizard"]
    assert "Sorty the Wise" in win.banner.text()
    assert win._sorty_stage.played[-1] == "wizard"
    assert win.settings.lbl_eggs_count.text() == f"2 of {len(ALL_EGGS)} secrets found"

    win.banner._action()  # "Wear it"
    assert load_config(win.service.paths).sorty_skin == "wizard"


def test_star_is_hidden_until_space_cadet(make_win) -> None:
    win = make_win(found_eggs=["benchy"])
    assert win.settings.skin_picker.star.isHidden()
    assert win.settings.combo_appearance.findData("space") < 0


def test_star_unlocks_space_theme(make_win) -> None:
    win = make_win(found_eggs=["rocket"])
    star = win.settings.skin_picker.star
    assert not star.isHidden()
    assert star.accessibleName() and star.toolTip()
    assert win.settings.combo_appearance.findData("space") < 0

    star.click()
    assert win._sorty_stage.played[-1] == "orbit"
    assert STAR_EGG in win.service.config.found_eggs
    assert win.settings.combo_appearance.findData("space") >= 0
    assert "Space theme unlocked" in win.banner.text()
    assert win.service.config.appearance != "space"  # finding it doesn't switch to it

    win.banner._action()  # "Turn it on"
    assert load_config(win.service.paths).appearance == "space"
    assert appearance.mode() == "space"
    assert win.settings.combo_appearance.currentData() == "space"
    win.grab()  # the star field paints without errors

    # Clicking the star again replays the trip, without a second unlock.
    star.click()
    assert win._sorty_stage.played[-1] == "orbit"
    assert win.service.config.found_eggs.count(STAR_EGG) == 1


def test_space_theme_saved_and_reloaded(make_win) -> None:
    win = make_win(found_eggs=["rocket", "star"], appearance="space")
    assert win.settings.combo_appearance.currentData() == "space"
    win.settings.combo_appearance.setCurrentIndex(win.settings.combo_appearance.findData("dark"))
    win.settings._on_appearance_changed()
    assert load_config(win.service.paths).appearance == "dark"


# ---------------------------------------------------------------------------
# The Space colours
# ---------------------------------------------------------------------------
def test_space_colours() -> None:
    window = QColor(appearance.space_hex("#111113"))
    assert window.blue() > window.red() + 10 and window.lightness() < 40  # deep night-sky navy
    button = QColor(appearance.space_hex("#0A84FF"))
    assert button.red() > button.green() and button.blue() > 200  # violet
    assert appearance.space_hex("#64D2FF") == "#64D2FF"  # cyan highlights stay cyan
    assert appearance.space_hex("#FFFFFF") == "#FFFFFF"
    text = QColor(appearance.space_hex("#F5F5F7"))
    assert text.lightness() > 235
    assert appearance.space_css("color: #0A84FF;") == f"color: {appearance.space_hex('#0A84FF')};"
    assert appearance.space_hex("#800A84FF").startswith("#80")  # alpha kept


def test_space_mode_paints_colours(v3_qapp) -> None:
    appearance.set_preference("space")
    assert appearance.is_space() and not appearance.is_light()
    assert appearance.qcolor("#111113").name().upper() == appearance.space_hex("#111113")
    assert appearance.qcolor(0, 0, 0).name() == "#000000"
    assert appearance.c("#0A84FF") == appearance.space_hex("#0A84FF")
    assert appearance.css("background: #111113;") == f"background: {appearance.space_hex('#111113')};"
    appearance.set_preference("dark")
    assert appearance.css("background: #111113;") == "background: #111113;"


def test_skin_hint_for_new_looks() -> None:
    for sid in ("snow", "wizard"):
        s = skin(sid)
        assert s.hint and s.how and s.about
        # Hints are clues, not the answer.
        assert "let it snow" not in s.hint.lower() and "abracadabra" not in s.hint.lower()


def test_star_button_size(v3_qapp) -> None:
    from download_sorter.ui.skin_picker import SpaceStar

    star = SpaceStar()
    assert star.width() >= star.sizeHint().width()
    assert star.focusPolicy() != Qt.FocusPolicy.NoFocus
    star.grab()
    star.deleteLater()
