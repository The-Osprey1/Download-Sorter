"""The window has three tabs, and "Tidy Files Inside Folders" is always in Settings.

The old "Show Advanced Tools" switch only hid that one button, so 4.0.0-beta.3 removed it.
4.3.0 stopped saving it (and the unused "group projects" setting); older setups that
still have them load unchanged.
"""

from __future__ import annotations

from download_sorter.config import Config


def test_old_settings_that_are_no_longer_used_still_load() -> None:
    old = Config().to_dict()
    old["show_advanced_tools"] = False
    old["project_grouping_enabled"] = True
    cfg = Config.from_dict(old)
    saved = cfg.to_dict()
    assert "show_advanced_tools" not in saved
    assert "project_grouping_enabled" not in saved
    assert cfg.watch_folder == Config().watch_folder


def test_tidy_inside_folders_is_always_shown(service_instance, v3_qapp) -> None:
    from download_sorter.ui.main_window import MainWindow

    win = MainWindow(service_instance)
    assert win.tabs.count() == 3
    assert win.btn_sort_tiers.isHidden() is False
    assert not hasattr(win, "chk_show_advanced")
    win.close()


def test_zip_content_sorting_has_a_switch(service_instance, v3_qapp) -> None:
    from download_sorter.ui.main_window import MainWindow

    win = MainWindow(service_instance)
    assert win.chk_zip_peek.isChecked() is False
    win.chk_zip_peek.setChecked(True)
    win._save_settings_form()
    assert service_instance.config.zip_peek_enabled is True
    win.close()

