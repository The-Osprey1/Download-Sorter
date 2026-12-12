"""The Settings tab: seven plain sections, search, and saving without a Save button."""

from __future__ import annotations

import pytest
from PySide6.QtWidgets import QPushButton

from download_sorter.config import Config, load_config, save_config
from download_sorter.paths import AppPaths
from download_sorter.service import SorterService
from download_sorter.ui.main_window import MainWindow
from download_sorter.ui.settings_search import SettingsEntry, match_settings
from download_sorter.ui.settings_widgets import SettingRow


@pytest.fixture
def win(v3_qapp, app_paths: AppPaths, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("download_sorter.ui.main_window.is_startup_enabled", lambda: False)
    monkeypatch.setattr("download_sorter.ui.main_window.is_context_menu_enabled", lambda: False)
    save_config(Config.with_starter_defaults(), app_paths)
    window = MainWindow(SorterService(app_paths))
    window.resize(1100, 760)
    window.show()
    v3_qapp.processEvents()
    yield window
    window.close()


def test_sections_are_plain_and_in_order(win: MainWindow) -> None:
    assert win._prefs_nav_keys == ("general", "sorting", "rules", "special", "alerts", "chrome", "claude", "backup")
    labels = [win._prefs_nav_buttons[k].text() for k in win._prefs_nav_keys]
    assert labels == [
        "General",
        "Sorting",
        "Rules and projects",
        "ZIP and 3D files",
        "Alerts and shortcuts",
        "Chrome",
        "Claude connection",
        "Backup and updates",
    ]
    assert win.current_preferences_section() == "general"


def test_old_section_names_still_open_the_right_page(win: MainWindow) -> None:
    win.select_preferences_section("notifications")
    assert win.current_preferences_section() == "alerts"
    win.select_preferences_section("advanced")
    assert win.current_preferences_section() == "backup"
    win.select_preferences_section("no-such-page")
    assert win.current_preferences_section() == "general"


def test_every_setting_is_still_on_some_page(win: MainWindow) -> None:
    controls = [
        win.chk_auto_sort, win.edit_watch_folder, win.list_extra_folders, win.chk_startup,
        win.chk_startup_animation, win.chk_context_menu, win.chk_type_subfolders, win.combo_fallback,
        win.spin_settle, win.chk_auto_align_existing, win.chk_sort_subfolders, win.chk_zip_peek,
        win.chk_auto_unzip_all, win.chk_zip_keep_original, win.chk_hold_3mf, win.spin_hold_days,
        win.chk_notifications, win.spin_ribbon_timeout, win.btn_preview_ribbon, win.btn_close_ribbons,
        win.chk_quick_switcher, win.edit_qs_hotkey, win.spin_qs_timeout, win.spin_qs_3d_hours,
        win.btn_add_to_chrome, win.btn_chrome_guide, win.btn_open_chrome_ext, win.chk_check_updates,
        win.btn_check_updates, win.btn_export_setup, win.btn_carry_over_settings, win.rules_page,
    ]
    pages = list(win._prefs_scrolls.values())
    for ctrl in controls:
        assert any(page.isAncestorOf(ctrl) for page in pages), ctrl


def test_rows_show_their_description(win: MainWindow) -> None:
    rows = win._prefs_scrolls["general"].findChildren(SettingRow)
    assert rows
    for row in rows:
        if row.subtitle_text:
            assert not row.lbl_subtitle.isHidden()
            assert row.lbl_subtitle.text() == row.subtitle_text


def test_no_save_button_and_a_quiet_saved_note(win: MainWindow) -> None:
    buttons = win._settings_tab.findChildren(QPushButton)
    assert not any("Save Settings" in b.text() for b in buttons)
    assert "save by themselves" in win.lbl_prefs_saved.text()
    win.chk_type_subfolders.click()
    assert "Saved" in win.lbl_prefs_saved.text()


def test_number_boxes_save_by_themselves(win: MainWindow, app_paths: AppPaths, v3_qapp) -> None:
    win.spin_hold_days.setValue(11)
    win._settings_autosave_timer.stop()
    win._autosave_settings()
    assert win.service.config.hold_3mf_days == 11
    assert load_config(app_paths).hold_3mf_days == 11


def test_autosave_writes_nothing_when_nothing_changed(win: MainWindow, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []
    monkeypatch.setattr(win, "_save_settings_form", lambda: calls.append(1))
    win._autosave_settings()
    assert calls == []


def test_removing_an_extra_folder_saves(win: MainWindow, tmp_path) -> None:
    extra = tmp_path / "Desktop"
    extra.mkdir()
    win._add_extra_folder(str(extra))
    win._autosave_settings()
    assert win.service.config.extra_watch_folders == [str(extra)]
    win.list_extra_folders.setCurrentRow(0)
    win._remove_extra_folder_and_save()
    assert win.service.config.extra_watch_folders == []


def test_search_finds_a_setting_and_jumps_to_it(win: MainWindow, v3_qapp) -> None:
    win.edit_settings_search.setText("zip")
    assert win.current_preferences_section() == "search"
    titles = [b.accessibleName().split(", in ")[0] for b in win._settings_result_buttons]
    assert "Sort a ZIP by what's inside" in titles
    assert "Unzip automatically" in titles
    first = win._settings_result_buttons[0]
    first.click()
    v3_qapp.processEvents()
    assert win.current_preferences_section() == "special"
    assert win.edit_settings_search.text() == ""


def test_search_uses_hidden_words_and_says_when_nothing_matches(win: MainWindow) -> None:
    win.edit_settings_search.setText("hotkey")
    titles = [b.accessibleName().split(", in ")[0] for b in win._settings_result_buttons]
    assert titles[0] == "Keyboard shortcut"
    win.edit_settings_search.setText("xyzzy")
    assert win._settings_result_buttons == []
    assert not win.lbl_settings_no_results.isHidden()
    win.edit_settings_search.clear()
    assert win.current_preferences_section() == "general"


def test_match_settings_ranks_title_words_first() -> None:
    entries = [
        SettingsEntry("Wait after a download finishes", "Gives your browser time", "delay", "sorting", "Sorting"),
        SettingsEntry("Show an alert with Undo", "A small card", "notification", "alerts", "Alerts"),
        SettingsEntry("Alerts and shortcuts", "", "", "alerts", "Alerts"),
    ]
    assert [e.title for e in match_settings(entries, "alert")] == [
        "Alerts and shortcuts",
        "Show an alert with Undo",
    ]
    assert [e.title for e in match_settings(entries, "delay")] == ["Wait after a download finishes"]
    assert match_settings(entries, "   ") == []
    assert match_settings(entries, "alert delay") == []


def test_a_result_hidden_behind_its_switch_points_at_the_switch(win: MainWindow, v3_qapp) -> None:
    win.chk_hold_3mf.setChecked(False)
    v3_qapp.processEvents()
    win.edit_settings_search.setText("Keep .3MF files for")
    buttons = [b for b in win._settings_result_buttons if b.accessibleName().startswith("Keep .3MF files for")]
    assert buttons
    buttons[0].click()
    v3_qapp.processEvents()
    assert win.current_preferences_section() == "special"
    assert win._settings_hint.startswith("Turn on “Keep new .3MF files in Downloads for a while”")


def test_inbox_days_hide_until_the_inbox_is_on(win: MainWindow, v3_qapp) -> None:
    win.tabs.setCurrentIndex(2)
    win.select_preferences_section("sorting")
    win.chk_inbox.setChecked(False)
    v3_qapp.processEvents()
    assert not win.spin_inbox_days.isVisible()
    win.chk_inbox.setChecked(True)
    v3_qapp.processEvents()
    assert win.spin_inbox_days.isVisible()
