"""Sorty's looks: one per Easter egg, picked in the hidden Customization section."""

from __future__ import annotations

import pytest
from PySide6.QtGui import QColor, QPixmap
from PySide6.QtWidgets import QWidget

from download_sorter.config import Config, load_config, save_config
from download_sorter.paths import AppPaths
from download_sorter.service import SorterService
from download_sorter.sorty_skins import SECRETS, SKIN_IDS, SKINS, normalize_secrets, normalize_skin, skin_for_secret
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
        monkeypatch.setattr("download_sorter.ui.main_window.is_startup_enabled", lambda: False)
        monkeypatch.setattr("download_sorter.ui.main_window.is_context_menu_enabled", lambda: False)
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
    assert sorted(SECRETS) == ["benchy", "flip", "party", "senpai"]
    assert len({s.name for s in SKINS}) == len(SKINS)
    assert skin_for_secret("benchy").id == "captain"
    assert skin_for_secret("flip").id == "stunt"
    assert skin_for_secret("party").id == "party"
    assert skin_for_secret("senpai").id == "school"
    assert skin_for_secret("nope") is None
    for s in SKINS[1:]:
        assert s.hint and s.how and s.about


def test_config_keeps_only_found_looks(app_paths: AppPaths) -> None:
    assert Config().found_secrets == [] and Config().sorty_skin == "classic"
    assert normalize_secrets(["Flip", "flip", "bogus", "party"]) == ["flip", "party"]
    assert normalize_skin("stunt", []) == "classic"  # not found yet: can't wear it
    assert normalize_skin("stunt", ["flip"]) == "stunt"
    assert normalize_skin("hat", ["flip"]) == "classic"
    cfg = Config.with_starter_defaults()
    cfg.found_secrets = ["flip"]
    cfg.sorty_skin = "stunt"
    cfg.customization_seen = True
    cfg.skin_hints = False
    save_config(cfg, app_paths)
    back = load_config(app_paths)
    assert (back.found_secrets, back.sorty_skin, back.customization_seen, back.skin_hints) == (
        ["flip"], "stunt", True, False
    )
    old = Config.from_dict({})
    assert (old.found_secrets, old.sorty_skin, old.customization_seen, old.skin_hints) == ([], "classic", False, True)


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
    assert "custom" not in win._prefs_nav_keys
    assert win._prefs_nav_buttons["custom"].isHidden()
    win.select_preferences_section("custom")
    assert win.current_preferences_section() == "general"
    win.edit_settings_search.setText("hint")
    assert not any("Customization" in b.accessibleName() for b in win._settings_result_buttons)
    win.edit_settings_search.clear()

    win.folders_tab.tester.setText("benchy")
    cfg = win.service.config
    assert cfg.found_secrets == ["benchy"]
    assert cfg.sorty_skin == "classic"  # finding a look doesn't put it on
    assert "custom" in win._prefs_nav_keys
    assert not win._prefs_nav_buttons["custom"].isHidden()
    assert not win.lbl_custom_new.isHidden()
    assert "Captain Benchy" in win.banner.text()
    assert win.lbl_secrets_count.text() == f"1 of {len(SECRETS)} secrets found"

    win.select_preferences_section("custom")
    assert win.current_preferences_section() == "custom"
    assert win.lbl_custom_new.isHidden()
    assert load_config(win.service.paths).customization_seen is True


def test_wear_it_and_cards(make_win) -> None:
    win = make_win()
    for key in KONAMI:
        win._konami.feed(key)
    assert win.service.config.found_secrets == ["flip"]
    win.banner._action()  # "Wear it" on the popup
    assert win.service.config.sorty_skin == "stunt"
    assert win.header_mascot.skin == "stunt"
    cards = win.skin_picker.cards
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
    assert win.service.config.found_secrets == ["party"]
    assert "Party King" in win.banner.text()
    win.folders_tab.tester.setText("senpai")
    assert win._sorty_stage.played[-1] == "senpai"
    assert win.service.config.found_secrets == ["party", "senpai"]
    assert "School Days" in win.banner.text()


def test_saved_look_is_worn_on_start_and_hints_toggle(make_win) -> None:
    win = make_win(found_secrets=["party", "senpai"], sorty_skin="school", customization_seen=True)
    assert sorty_skin() == "school"
    assert win.header_mascot.skin == "school"
    assert win.lbl_custom_new.isHidden()
    assert win.skin_picker.cards["captain"].show_hint is True
    win.chk_skin_hints.click()
    assert win.service.config.skin_hints is False
    assert win.skin_picker.cards["captain"].show_hint is False


def test_senpai_scene_draws(v3_qapp) -> None:
    host = QWidget()
    stage = SortyStageOverlay(host)
    for ms in (300, 1200, 2200):
        px = stage.render_frame("senpai", ms, 600, 400)
        white = QColor("#FFFFFF").rgb()
        assert sum(1 for p in _pixels(px) if p != white) > 20, ms
    host.deleteLater()


def test_skin_cards_paint(v3_qapp, make_win) -> None:
    win = make_win(found_secrets=["benchy"], sorty_skin="captain")
    for card in win.skin_picker.cards.values():
        px = QPixmap(card.size())
        px.fill(QColor("#000000"))
        card.render(px)
        assert len(set(_pixels(px))) > 3
