"""Sorty's looks: one per Easter egg, picked in the hidden Customization section."""

from __future__ import annotations

import pytest
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QColor, QMouseEvent, QPixmap
from PySide6.QtWidgets import QWidget

from download_sorter.config import Config, load_config, save_config
from download_sorter.paths import AppPaths
from download_sorter.service import SorterService
from download_sorter.sorty_skins import ALL_EGGS, EGGS, SKIN_IDS, SKINS, normalize_eggs, normalize_skin, skin_for_egg
from download_sorter.ui.main_window import MainWindow
from download_sorter.ui.motion import SortyMascotWidget, set_sorty_skin, sorty_skin
from download_sorter.ui.sorty_scenes import KONAMI, SortyStageOverlay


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


def test_every_egg_has_its_own_look() -> None:
    assert SKIN_IDS[0] == "classic"
    assert sorted(EGGS) == ["benchy", "flip", "owl", "party", "ra", "rocket", "senpai", "snow", "wizard"]
    assert len({s.name for s in SKINS}) == len(SKINS)
    assert skin_for_egg("benchy").id == "captain"
    assert skin_for_egg("flip").id == "stunt"
    assert skin_for_egg("party").id == "party"
    assert skin_for_egg("senpai").id == "school"
    assert skin_for_egg("owl").id == "owl"
    assert skin_for_egg("rocket").id == "rocket"
    assert skin_for_egg("nope") is None
    for s in SKINS[1:]:
        assert s.hint and s.how and s.about


def test_config_keeps_only_found_looks(app_paths: AppPaths) -> None:
    assert Config().found_eggs == [] and Config().sorty_skin == "classic"
    assert normalize_eggs(["Flip", "flip", "bogus", "party"]) == ["flip", "party"]
    assert normalize_skin("stunt", []) == "classic"  # not found yet: can't wear it
    assert normalize_skin("stunt", ["flip"]) == "stunt"
    assert normalize_skin("hat", ["flip"]) == "classic"
    cfg = Config.with_starter_defaults()
    cfg.found_eggs = ["flip"]
    cfg.sorty_skin = "stunt"
    cfg.customization_seen = True
    cfg.skin_hints = False
    save_config(cfg, app_paths)
    back = load_config(app_paths)
    assert (back.found_eggs, back.sorty_skin, back.customization_seen, back.skin_hints) == (
        ["flip"], "stunt", True, False
    )
    old = Config.from_dict({})
    assert (old.found_eggs, old.sorty_skin, old.customization_seen, old.skin_hints) == ([], "classic", False, True)


def test_each_look_draws_differently(v3_qapp) -> None:
    drawn = {}
    for skin_id in SKIN_IDS:
        sorty = SortyMascotWidget(64)
        sorty.set_skin(skin_id)
        drawn[skin_id] = _pixels(sorty.to_pixmap(96, 96))
    assert len({tuple(v) for v in drawn.values()}) == len(SKIN_IDS)


def test_set_sorty_skin_dresses_every_sorty(v3_qapp) -> None:
    a, b = SortyMascotWidget(42), SortyMascotWidget(18)
    pinned = SortyMascotWidget(64)
    pinned.set_skin("classic")
    set_sorty_skin("captain")
    assert (a.skin, b.skin, pinned.skin) == ("captain", "captain", "classic")
    set_sorty_skin("not-a-look")
    assert sorty_skin() == "classic"


def test_customization_hidden_until_first_secret(make_win) -> None:
    win = make_win()
    assert "custom" not in win.settings._prefs_nav_keys
    assert win.settings._prefs_nav_buttons["custom"].isHidden()
    win.select_preferences_section("custom")
    assert win.settings.current_preferences_section() == "general"
    win.settings.edit_settings_search.setText("hint")
    assert not any("Customization" in b.accessibleName() for b in win.settings._settings_result_buttons)
    win.settings.edit_settings_search.clear()

    win.folders_tab.tester.setText("benchy")
    cfg = win.service.config
    assert cfg.found_eggs == ["benchy"]
    assert cfg.sorty_skin == "classic"  # finding a look doesn't put it on
    assert "custom" in win.settings._prefs_nav_keys
    assert not win.settings._prefs_nav_buttons["custom"].isHidden()
    assert not win.settings.lbl_custom_new.isHidden()
    assert "Captain Benchy" in win.banner.text()
    assert win.settings.lbl_eggs_count.text() == f"1 of {len(ALL_EGGS)} secrets found"

    win.select_preferences_section("custom")
    assert win.settings.current_preferences_section() == "custom"
    assert win.settings.lbl_custom_new.isHidden()
    assert load_config(win.service.paths).customization_seen is True


def test_wear_it_and_cards(make_win) -> None:
    win = make_win()
    for key in KONAMI:
        win._konami.feed(key)
    assert win.service.config.found_eggs == ["flip"]
    win.banner._action()  # "Wear it" on the popup
    assert win.service.config.sorty_skin == "stunt"
    assert win.header_mascot.skin == "stunt"
    cards = win.settings.skin_picker.cards
    assert cards["stunt"].selected and cards["stunt"].isEnabled()
    assert not cards["party"].isEnabled()  # still a secret
    assert cards["party"].accessibleName() == "Look not found yet"
    cards["classic"].click()
    assert load_config(win.service.paths).sorty_skin == "classic"
    cards["party"].click()  # a locked card does nothing
    assert win.service.config.sorty_skin == "classic"
    # Finding the same secret again doesn't offer the look again.
    for key in KONAMI:
        win._konami.feed(key)
    assert "New look" not in win.banner.text()


def test_party_and_senpai_unlock(make_win) -> None:
    win = make_win()
    win.header_mascot.start_party_mode(duration_ms=800)
    assert win.service.config.found_eggs == ["party"]
    assert "Party King" in win.banner.text()
    win.folders_tab.tester.setText("senpai")
    assert win._sorty_stage.played[-1] == "senpai"
    assert win.service.config.found_eggs == ["party", "senpai"]
    assert "School Days" in win.banner.text()


def test_saved_look_is_worn_on_start_and_hints_toggle(make_win) -> None:
    win = make_win(found_eggs=["party", "senpai"], sorty_skin="school", customization_seen=True)
    assert sorty_skin() == "school"
    assert win.header_mascot.skin == "school"
    assert win.settings.lbl_custom_new.isHidden()
    assert win.settings.skin_picker.cards["captain"].show_hint is True
    win.settings.chk_skin_hints.click()
    assert win.service.config.skin_hints is False
    assert win.settings.skin_picker.cards["captain"].show_hint is False


def test_senpai_scene_draws(v3_qapp) -> None:
    host = QWidget()
    stage = SortyStageOverlay(host)
    for ms in (300, 1200, 2200):
        px = stage.render_frame("senpai", ms, 600, 400)
        white = QColor("#FFFFFF").rgb()
        assert sum(1 for p in _pixels(px) if p != white) > 20, ms
    host.deleteLater()


def test_skin_cards_paint(v3_qapp, make_win) -> None:
    win = make_win(found_eggs=["benchy"], sorty_skin="captain")
    for card in win.settings.skin_picker.cards.values():
        px = QPixmap(card.size())
        px.fill(QColor("#000000"))
        card.render(px)
        assert len(set(_pixels(px))) > 3


def test_night_owl_click_after_midnight(make_win, monkeypatch: pytest.MonkeyPatch) -> None:
    win = make_win()
    sorty = win.header_mascot
    monkeypatch.setattr(SortyMascotWidget, "_hour", staticmethod(lambda: 14))
    assert sorty.trigger_cute_tip() != "owl"  # daytime: just a tip
    assert win.service.config.found_eggs == []
    monkeypatch.setattr(SortyMascotWidget, "_hour", staticmethod(lambda: 2))
    assert sorty.trigger_cute_tip() == "owl"
    assert win.service.config.found_eggs == ["owl"]
    assert win._sorty_stage.played[-1] == "owl"
    assert "Night Owl" in win.banner.text()
    assert sorty.trigger_cute_tip() != "owl"  # once per run; later clicks are tips again


def test_only_the_toolbar_sorty_has_hidden_eggs(v3_qapp, monkeypatch: pytest.MonkeyPatch) -> None:
    sorty = SortyMascotWidget(64)
    seen: list[str] = []
    sorty.secret_found.connect(seen.append)
    monkeypatch.setattr(SortyMascotWidget, "_hour", staticmethod(lambda: 1))
    sorty.trigger_cute_tip()
    sorty.mousePressEvent(_left_mouse(QEvent.Type.MouseButtonPress))
    assert not sorty._hold_timer.isActive()
    assert seen == []


def _left_mouse(kind: QEvent.Type) -> QMouseEvent:
    left = Qt.MouseButton.LeftButton
    return QMouseEvent(kind, QPointF(5, 5), QPointF(5, 5), left, left, Qt.KeyboardModifier.NoModifier)


def test_hold_sorty_for_rocket(make_win) -> None:
    win = make_win()
    sorty = win.header_mascot
    sorty.mousePressEvent(_left_mouse(QEvent.Type.MouseButtonPress))
    assert sorty._hold_timer.isActive() and sorty._holding
    sorty.mouseReleaseEvent(_left_mouse(QEvent.Type.MouseButtonRelease))
    assert not sorty._hold_timer.isActive()  # let go too soon: nothing
    assert win.service.config.found_eggs == []

    sorty.mousePressEvent(_left_mouse(QEvent.Type.MouseButtonPress))
    sorty._hold_timer.timeout.emit()  # three seconds later
    assert not sorty._holding
    assert win.service.config.found_eggs == ["rocket"]
    assert win._sorty_stage.played[-1] == "rocket"
    assert "Space Cadet" in win.banner.text()


@pytest.mark.parametrize("scene", ["owl", "rocket"])
def test_new_scenes_draw_every_moment(v3_qapp, scene: str) -> None:
    host = QWidget()
    stage = SortyStageOverlay(host)
    blank = tuple(_pixels(stage.render_frame(scene, 0)))
    total = stage.SCENES[scene]
    frames = [tuple(_pixels(stage.render_frame(scene, ms))) for ms in range(200, total - 300, 100)]
    assert blank not in frames  # something is on screen the whole time
    assert len(set(frames)) > 10
    stage.render_frame(scene, total / 2, 600, 400)  # a small window draws too
    host.deleteLater()
