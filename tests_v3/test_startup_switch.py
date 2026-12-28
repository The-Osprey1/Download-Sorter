"""The "Start when I sign in to Windows" switch shows what Windows will really do."""

from __future__ import annotations

import os

import pytest

from download_sorter import windows_integration as wi
from download_sorter.paths import AppPaths
from download_sorter.service import SorterService
from download_sorter.ui import settings_tab
from download_sorter.ui.main_window import MainWindow


@pytest.fixture
def settings(v3_qapp, app_paths: AppPaths, monkeypatch: pytest.MonkeyPatch):  # noqa: ANN001, ANN201
    monkeypatch.setattr(settings_tab, "is_startup_enabled", lambda: False)
    monkeypatch.setattr(settings_tab, "is_context_menu_enabled", lambda: False)
    monkeypatch.setattr(settings_tab, "is_startup_turned_off_in_windows", lambda: False)
    win = MainWindow(SorterService(app_paths))
    said: list[str] = []
    monkeypatch.setattr(win.banner, "show_message", lambda text, **_k: said.append(text))
    win.settings.refresh()
    yield win.settings, said
    win.close()


@pytest.mark.parametrize(("switch", "name"), [("chk_startup", "startup"), ("chk_context_menu", "context_menu")])
def test_pressing_the_switch_reaches_windows_and_stays(settings, monkeypatch, switch: str, name: str) -> None:  # noqa: ANN001
    tab, said = settings
    windows = {"on": False}
    monkeypatch.setattr(settings_tab, f"is_{name}_enabled", lambda: windows["on"])
    monkeypatch.setattr(settings_tab, f"set_{name}_enabled", lambda on: windows.update(on=on) or True)
    for on in (True, False):
        getattr(tab, switch).setChecked(on)
        tab._autosave_settings()
        assert windows["on"] is on and getattr(tab, switch).isChecked() is on
    assert said == []


def test_the_switch_goes_back_when_windows_refuses(settings, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: ANN001
    tab, said = settings
    monkeypatch.setattr(settings_tab, "set_startup_enabled", lambda _on: False)
    tab.chk_startup.setChecked(True)
    tab._autosave_settings()
    assert not tab.chk_startup.isChecked()
    assert len(said) == 1 and "didn't let me" in said[0]
    tab._autosave_settings()
    assert len(said) == 1, "the same warning must not come back with the next setting"


def test_turned_off_in_task_manager_says_where_to_turn_it_on(settings, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: ANN001
    tab, said = settings
    monkeypatch.setattr(settings_tab, "set_startup_enabled", lambda _on: True)
    monkeypatch.setattr(settings_tab, "is_startup_turned_off_in_windows", lambda: True)
    tab.chk_startup.setChecked(True)
    tab._autosave_settings()
    assert not tab.chk_startup.isChecked() and "Task Manager" in said[0]


@pytest.mark.windows_only("needs the real registry")
def test_the_real_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    import winreg

    base = rf"Software\DownloadSorterTests\{os.getpid()}"
    monkeypatch.setattr(wi, "RUN_KEY", rf"{base}\Run")  # never the real sign-in list
    monkeypatch.setattr(wi, "APPROVED_KEY", rf"{base}\Approved")
    try:
        assert wi.set_startup_enabled(False), "nothing to remove is fine"
        assert wi.set_startup_enabled(True) and wi.is_startup_enabled()
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, wi.APPROVED_KEY) as key:
            for state, on in ((b"\x02" + bytes(11), True), (b"\x03" + bytes(11), False), (b"\x06" + bytes(11), True)):
                winreg.SetValueEx(key, wi.RUN_VALUE, 0, winreg.REG_BINARY, state)
                assert wi.is_startup_enabled() is on
        assert wi.set_startup_enabled(False) and not wi.startup_command()

        def refuse(*_a: object) -> None:
            raise PermissionError

        assert wi.set_startup_enabled(True)
        with monkeypatch.context() as m:
            m.setattr(winreg, "DeleteValue", refuse)
            assert not wi.set_startup_enabled(False), "a refusal is not a success"
    finally:
        for name in ("Run", "Approved"):
            try:
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, rf"{base}\{name}")
            except OSError:
                pass
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, base)


def test_a_warning_with_steps_stays_until_closed(settings, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: ANN001
    tab, _said = settings
    kept: list[int] = []
    monkeypatch.setattr(tab.win.banner, "show_message", lambda _text, **k: kept.append(k.get("timeout_ms", 6000)))
    monkeypatch.setattr(settings_tab, "set_startup_enabled", lambda _on: False)
    tab.chk_startup.setChecked(True)
    tab._autosave_settings()
    assert kept == [0]
