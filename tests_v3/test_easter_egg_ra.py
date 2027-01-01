"""Sorty Ra, the sun god of Egypt: "praise the sun" typed in the Folders search box.

Nothing here reads the clock: the scene is drawn with ``render_frame(ms)`` at fixed
moments, and the secret is found by typing.
"""

from __future__ import annotations

import pytest
from PySide6.QtGui import QColor, QPixmap
from PySide6.QtWidgets import QWidget

from download_sorter.config import Config, load_config, save_config
from download_sorter.paths import AppPaths
from download_sorter.service import SorterService
from download_sorter.sorty_skins import ALL_EGGS, EGGS, normalize_eggs, normalize_skin, skin, skin_for_egg
from download_sorter.sorty_skins import tester_egg as egg_for_word
from download_sorter.ui.main_window import MainWindow
from download_sorter.ui.motion import SortyMascotWidget, set_sorty_skin
from download_sorter.ui.sorty_scenes import HAT_SKINS, SortyStageOverlay


@pytest.fixture(autouse=True)
def _classic_after():
    yield
    set_sorty_skin("classic")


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


def _sorty_pixels(skin_id: str, *, party: bool = False) -> list[int]:
    px = QPixmap(64, 64)
    px.fill(QColor("#1C1C1E"))
    s = SortyMascotWidget(64)
    s.set_skin(skin_id)
    s._party_mode = party
    s.grab()  # paints without errors
    s.render(px)
    return _pixels(px)


# ---------------------------------------------------------------------------
# The words and the look
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("typed", "egg"),
    [
        ("praise the sun", "ra"),
        ("Praise the Sun!", "ra"),
        ("  praise   the  sun ", "ra"),
        ("hail ra", "ra"),
        ("Hail Ra!", "ra"),
        # Two letters on the way to a file name must not set it off.
        ("ra", None),
        ("raw.png", None),
        ("sun", None),
        ("praise the sun.png", None),
        ("praise", None),
    ],
)
def test_tester_words(typed: str, egg: str | None) -> None:
    assert egg_for_word(typed) == egg


def test_ra_is_a_look_with_its_own_secret() -> None:
    look = skin_for_egg("ra")
    assert look is not None and look.id == "ra" and look.name == "Sorty Ra"
    assert "ra" in EGGS and "ra" in ALL_EGGS and "ra" in HAT_SKINS
    assert look.hint and look.how and look.about
    # The hint is a clue, not the answer.
    assert "praise the sun" not in look.hint.lower() and "hail ra" not in look.hint.lower()
    assert "praise the sun" in look.how.lower()
    assert skin("ra") is look


def test_ra_can_only_be_worn_once_found() -> None:
    assert normalize_eggs(["Ra", "ra", "nope"]) == ["ra"]
    assert normalize_skin("ra", []) == "classic"
    assert normalize_skin("ra", ["ra"]) == "ra"
    cfg = Config(found_eggs=["ra"], sorty_skin="ra")
    cfg.__post_init__()
    assert Config.from_dict(cfg.to_dict()).sorty_skin == "ra"


def test_ra_is_drawn_differently(v3_qapp) -> None:
    drawn = {sid: tuple(_sorty_pixels(sid)) for sid in ("classic", "wizard", "party", "ra")}
    assert len(set(drawn.values())) == 4
    # At the party the crown takes the sun disk's place, but the collar stays on.
    assert tuple(_sorty_pixels("ra", party=True)) != tuple(_sorty_pixels("classic", party=True))


def test_ra_wears_a_red_sun_disk_on_his_head(v3_qapp) -> None:
    px = QPixmap(128, 128)
    px.fill(QColor("#1C1C1E"))
    s = SortyMascotWidget(128)
    s.set_skin("ra")
    s.render(px)
    disk = QColor(px.toImage().pixel(64, 11))  # just under the top of the disk, clear of the cobra
    assert disk.red() > 200 and disk.red() > disk.blue() + 100


# ---------------------------------------------------------------------------
# The scene (a pure function of time)
# ---------------------------------------------------------------------------
def test_scene_draws_every_moment(v3_qapp) -> None:
    host = QWidget()
    stage = SortyStageOverlay(host)
    total = stage.SCENES["ra"]
    assert 3000 <= total <= 5000
    blank = _pixels(stage.render_frame("ra", 0, 600, 400))
    frames = [_pixels(stage.render_frame("ra", t, 600, 400)) for t in range(100, total, 300)]
    assert all(f != blank for f in frames[1:])
    # The middle and the end look different: things happen.
    assert frames[len(frames) // 2] != frames[-1]
    # Faded away at the very end.
    assert _pixels(stage.render_frame("ra", total, 600, 400)) == blank
    host.deleteLater()


def test_sun_is_up_over_the_pyramid_by_the_end(v3_qapp) -> None:
    host = QWidget()
    stage = SortyStageOverlay(host)
    width, height = 900, 560
    px_x, ground = stage.ra_pyramid_spot(width, height)
    top = ground - stage.RA_PYRAMID_HEIGHT

    early = stage.render_frame("ra", 900, width, height).toImage()
    late = stage.render_frame("ra", 3700, width, height).toImage()

    # Before the first file card lands there is no pyramid; at the end it is gold.
    body_early = QColor(early.pixel(int(px_x), int(ground - 30)))
    body_late = QColor(late.pixel(int(px_x), int(ground - 30)))
    assert body_early != body_late
    assert body_late.red() > 180 and body_late.green() > 130 and body_late.blue() < 140

    # The sun stands just above the tip of the pyramid, and it was not there at the start.
    sun_late = QColor(late.pixel(int(px_x), int(top - stage.RA_SUN_RADIUS)))
    sun_early = QColor(early.pixel(int(px_x), int(top - stage.RA_SUN_RADIUS)))
    assert sun_late.red() > 220 and sun_late.red() > sun_late.blue() + 80
    assert sun_early != sun_late
    host.deleteLater()


def test_scene_fits_a_small_window(v3_qapp) -> None:
    host = QWidget()
    stage = SortyStageOverlay(host)
    for t in (500, 1500, 2500, 3500):
        stage.render_frame("ra", t, 900, 560)
        stage.render_frame("ra", t, 520, 360)
    host.deleteLater()


# ---------------------------------------------------------------------------
# In the app
# ---------------------------------------------------------------------------
def test_typing_praise_the_sun(make_win) -> None:
    win = make_win()
    win.folders_tab.tester.setText("Praise the sun!")
    assert win.service.config.found_eggs == ["ra"]
    assert "Sorty Ra" in win.banner.text()
    assert win._sorty_stage.played[-1] == "ra"
    assert win.settings.lbl_eggs_count.text() == f"1 of {len(ALL_EGGS)} secrets found"
    assert "ra" in win.settings.skin_picker.cards

    win.banner._action()  # "Wear it"
    assert load_config(win.service.paths).sorty_skin == "ra"
    win.grab()  # Sorty Ra paints in the toolbar without errors

    # Typing it again replays the scene without a second unlock.
    win.folders_tab.tester.setText("")
    win.folders_tab.tester.setText("hail ra")
    assert win._sorty_stage.played[-1] == "ra"
    assert win.service.config.found_eggs.count("ra") == 1


def test_typing_ra_on_the_way_to_a_file_name_finds_nothing(make_win) -> None:
    win = make_win()
    for text in ("r", "ra", "raw", "raw.png"):
        win.folders_tab.tester.setText(text)
    assert win.service.config.found_eggs == []
    assert win._sorty_stage.played == []
