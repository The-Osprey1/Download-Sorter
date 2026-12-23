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


def test_tidy_inside_folders_is_always_offered(service_instance, v3_qapp, monkeypatch) -> None:
    from PySide6.QtWidgets import QMenu

    from download_sorter.ui import main_window as mw

    seen: list[str] = []

    class _Menu(QMenu):
        def exec(self, *_a):  # noqa: ANN002, ANN202
            seen.extend(a.text() for a in self.actions())

    monkeypatch.setattr(mw, "QMenu", _Menu)
    win = mw.MainWindow(service_instance)
    assert win.tabs.count() == 3
    win._open_activity_more_menu()
    assert "Tidy files inside folders" in seen
    assert not hasattr(win, "chk_show_advanced")
    win.close()


def test_zip_content_sorting_has_a_switch(service_instance, v3_qapp) -> None:
    from download_sorter.ui.main_window import MainWindow

    win = MainWindow(service_instance)
    assert win.settings.chk_zip_peek.isChecked() is False
    win.settings.chk_zip_peek.setChecked(True)
    win.settings._save_settings_form()
    assert service_instance.config.zip_peek_enabled is True
    win.close()

