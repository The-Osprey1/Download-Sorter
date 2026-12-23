"""Sorty's opening animation, new tips, and the Benchy and backflip Easter eggs."""

from __future__ import annotations

from PySide6.QtGui import QColor
from PySide6.QtWidgets import QWidget

from download_sorter.config import Config, load_config, save_config
from download_sorter.paths import AppPaths
from download_sorter.service import SorterService
from download_sorter.ui.main_window import MainWindow
from download_sorter.ui.motion import SortyMascotWidget
from download_sorter.ui.sorty_scenes import KONAMI, KonamiWatcher, SortyStageOverlay, StartupSplash


def _window(app_paths: AppPaths, monkeypatch, **cfg_changes) -> MainWindow:
    monkeypatch.setattr("download_sorter.ui.settings_tab.is_startup_enabled", lambda: False)
    monkeypatch.setattr("download_sorter.ui.settings_tab.is_context_menu_enabled", lambda: False)
    cfg = Config.with_starter_defaults()
    for key, value in cfg_changes.items():
        setattr(cfg, key, value)
    save_config(cfg, app_paths)
    return MainWindow(SorterService(app_paths))


def _lit_pixels(px, step: int = 7) -> int:
    img = px.toImage()
    white = QColor("#FFFFFF").rgb()
    return sum(
        1 for x in range(0, img.width(), step) for y in range(0, img.height(), step) if img.pixel(x, y) != white
    )


def test_tips_cover_the_new_features_and_not_ai_guessing() -> None:
    tips = " ".join(SortyMascotWidget.SORTY_TIPS)
    for words in ("Type folders", "Projects folder", "Projects win", "one word", "Mark done",
                  "Show in Folder", "Delete New", "Recycle Bin", "Just this file, or always?", "Undo"):
        assert words in tips, words
    assert "guess" not in tips.lower()
    assert "I never delete anything" not in tips  # Delete New exists now
    assert len(set(SortyMascotWidget.SORTY_TIPS)) == len(SortyMascotWidget.SORTY_TIPS)


def test_startup_animation_setting_saves_and_defaults_on(app_paths: AppPaths) -> None:
    assert Config().startup_animation is True
    cfg = Config.with_starter_defaults()
    cfg.startup_animation = False
    save_config(cfg, app_paths)
    assert load_config(app_paths).startup_animation is False
    assert Config.from_dict({}).startup_animation is True


def test_splash_frames_draw_and_end_clear(v3_qapp) -> None:
    host = QWidget()
    splash = StartupSplash(host)
    blank = _lit_pixels(splash.render_frame(99999, 400, 250))
    assert blank == 0  # fully faded out: draws nothing
    for ms in (0, 500, 1000, 1400):
        px = splash.render_frame(ms, 400, 250)
        assert _lit_pixels(px) > 100, ms  # the dark ground and the logo cover the window
    host.deleteLater()


def test_splash_never_runs_timers_under_tests_and_finishes(v3_qapp) -> None:
    host = QWidget()
    splash = StartupSplash(host)
    done: list[bool] = []
    splash.finished.connect(lambda: done.append(True))
    assert splash.play() is False
    assert done == [True]
    assert not splash.is_playing
    host.deleteLater()


def test_main_window_plays_splash_once_and_respects_setting(v3_qapp, app_paths: AppPaths, monkeypatch) -> None:
    win = _window(app_paths, monkeypatch)
    calls: list[int] = []
    monkeypatch.setattr(StartupSplash, "play", lambda self: calls.append(1) or True)
    assert win.play_startup_splash() is True
    assert win._splash is not None
    assert win.play_startup_splash() is False  # only once per run
    assert calls == [1]
    win.settings.chk_startup_animation.setChecked(False)
    win.settings._save_settings_form()
    assert load_config(app_paths).startup_animation is False

    off = _window(app_paths, monkeypatch, startup_animation=False)
    assert off.play_startup_splash() is False
    assert calls == [1]
    assert off.settings.chk_startup_animation.isChecked() is False


def test_stage_scenes_draw_something(v3_qapp) -> None:
    host = QWidget()
    stage = SortyStageOverlay(host)
    for scene, ms in (("benchy", 400), ("benchy", 2000), ("benchy", 3500), ("flip", 450), ("flip", 1300)):
        assert _lit_pixels(stage.render_frame(scene, ms, 600, 400), step=5) > 20, (scene, ms)
    assert stage.play("nope") is False
    assert stage.play("benchy") is False  # recorded, but nothing animates under tests
    assert stage.played == ["benchy"]
    host.deleteLater()


def test_konami_code_matches_only_in_order(v3_qapp) -> None:
    host = QWidget()
    watcher = KonamiWatcher(host)
    hits: list[bool] = []
    watcher.matched.connect(lambda: hits.append(True))
    for key in KONAMI[:5]:
        assert watcher.feed(key) is False
    for key in KONAMI:  # a slip starts over; the full code still counts
        watcher.feed(key)
    assert hits == [True]
    up = KONAMI[0]
    for key in (up, up, up, *KONAMI[2:]):  # an extra Up at the start is forgiven
        watcher.feed(key)
    assert hits == [True, True]
    host.deleteLater()


def test_benchy_in_tester_and_konami_play_eggs(v3_qapp, app_paths: AppPaths, monkeypatch) -> None:
    win = _window(app_paths, monkeypatch)
    win.folders_tab.tester.setText("benchy")
    assert win._sorty_stage.played == ["benchy"]
    assert "Benchy" in win.banner.text()
    win.folders_tab.tester.setText("benchy.3mf")  # a real file name is just tested as usual
    assert win._sorty_stage.played == ["benchy"]
    for key in KONAMI:
        win._konami.feed(key)
    assert win._sorty_stage.played == ["benchy", "flip"]
    assert "backflip" in win.banner.text()


def test_splash_plays_at_a_pace_people_can_follow(v3_qapp) -> None:
    """Testers found 2.1 seconds too quick to see: the splash now runs about 3.7 seconds."""
    on_screen_ms = StartupSplash.DURATION_MS * StartupSplash.PACE
    assert 3000 <= on_screen_ms <= 4500
    # Skipping still clears the window quickly.
    assert StartupSplash.SKIP_FADE_MS * StartupSplash.PACE <= 250
