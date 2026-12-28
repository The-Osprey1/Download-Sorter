"""Clean Windows Registry helpers for Startup launch and Explorer context menus."""

from __future__ import annotations

import logging
import ntpath
from pathlib import Path
import sys

from download_sorter.store_edition import path_for_other_programs

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE = "DownloadSorter"
# Where Windows keeps what was turned off in Task Manager › Startup apps.
APPROVED_KEY = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"
SORT_MENU_KEY = r"Software\Classes\Directory\shell\DownloadSorter"
UNDO_MENU_KEY = r"Software\Classes\Directory\Background\shell\DownloadSorterUndo"


def resolve_executable(exe_path: str | None = None) -> str:
    """Return executable path appropriate for Startup and Explorer commands."""
    if exe_path:
        return str(Path(exe_path).resolve())
    if getattr(sys, "frozen", False):
        # The Store copy's folder changes with every update; its shortcut does not.
        return str(path_for_other_programs(Path(sys.executable).resolve()))
    return str(Path(sys.executable).resolve())


def startup_command() -> str:
    """The command Windows runs for Download Sorter at sign-in, or an empty string."""
    if sys.platform != "win32":
        return ""
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, RUN_VALUE)
            return str(val).strip()
    except OSError:
        return ""


def _starts_this_app(command: str, exe: str) -> bool:
    """True when ``command`` runs ``exe`` (quoted or not, any letter case)."""
    cmd = command.strip()
    program = cmd[1:].split('"', 1)[0] if cmd.startswith('"') else cmd
    want = ntpath.normcase(ntpath.normpath(exe))
    have = ntpath.normcase(ntpath.normpath(ntpath.expandvars(program)))
    # An unquoted command carries its arguments along: C:/App/app.exe --tray
    return have == want or (not cmd.startswith('"') and have.startswith(want + " "))


def is_startup_turned_off_in_windows() -> bool:
    """True when the entry was turned off in Task Manager or Settings › Startup apps.

    Windows then skips it at sign-in, whatever the app does. The first byte is odd.
    """
    if sys.platform != "win32":
        return False
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, APPROVED_KEY, 0, winreg.KEY_READ) as key:
            state, _ = winreg.QueryValueEx(key, RUN_VALUE)
    except OSError:
        return False
    return isinstance(state, bytes) and bool(state) and bool(state[0] & 1)


def is_startup_enabled() -> bool:
    """True when Windows starts this copy of the app at sign-in."""
    return _has_own_startup_entry() and not is_startup_turned_off_in_windows()


def _has_own_startup_entry() -> bool:
    """True when there is a sign-in entry for this copy.

    An entry that starts another copy (an older version in another folder) does not
    count for the installed app, so the switch never says On for the wrong app.
    """
    command = startup_command()
    if not command or not getattr(sys, "frozen", False):
        return bool(command)
    return _starts_this_app(command, resolve_executable())


def point_startup_at_this_app() -> bool:
    """Make a sign-in entry left by another copy start this one. True when it changed.

    Starting at sign-in stays the person's choice: with no entry, none is made. Only
    the installed app does this, never a copy run from source.
    """
    command = startup_command()
    if not command or not getattr(sys, "frozen", False) or _has_own_startup_entry():
        return False
    return set_startup_enabled(True)


def set_startup_enabled(enabled: bool, exe_path: str | None = None) -> bool:
    if sys.platform != "win32":
        return False
    import winreg

    try:
        if enabled:
            exe = resolve_executable(exe_path)
            cmd = f'"{exe}" --tray'
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
                winreg.SetValueEx(key, RUN_VALUE, 0, winreg.REG_SZ, cmd)
            return True
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, RUN_VALUE)
        return True
    except FileNotFoundError:
        return not enabled  # there was no entry to remove
    except OSError as exc:
        logging.warning("Windows refused to change the sign-in entry: %s", exc)
        return False


def is_context_menu_enabled() -> bool:
    if sys.platform != "win32":
        return False
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, SORT_MENU_KEY, 0, winreg.KEY_READ):
            return True
    except OSError:
        return False


def _delete_tree(winreg_mod, sub_key: str) -> None:
    try:
        with winreg_mod.OpenKey(winreg_mod.HKEY_CURRENT_USER, sub_key, 0, winreg_mod.KEY_READ) as key:
            children: list[str] = []
            idx = 0
            while True:
                try:
                    children.append(winreg_mod.EnumKey(key, idx))
                    idx += 1
                except OSError:
                    break
        for child in children:
            _delete_tree(winreg_mod, rf"{sub_key}\{child}")
        winreg_mod.DeleteKey(winreg_mod.HKEY_CURRENT_USER, sub_key)
    except OSError:
        pass


def set_context_menu_enabled(enabled: bool, exe_path: str | None = None) -> bool:
    if sys.platform != "win32":
        return False
    import winreg

    try:
        if enabled:
            exe = resolve_executable(exe_path)
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, SORT_MENU_KEY) as key:
                winreg.SetValueEx(key, "", 0, winreg.REG_SZ, "Sort with Download Sorter")
                winreg.SetValueEx(key, "Icon", 0, winreg.REG_SZ, exe)
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, rf"{SORT_MENU_KEY}\command") as key:
                winreg.SetValueEx(key, "", 0, winreg.REG_SZ, f'"{exe}" "%V"')

            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, UNDO_MENU_KEY) as key:
                winreg.SetValueEx(key, "", 0, winreg.REG_SZ, "Undo Last Sort")
                winreg.SetValueEx(key, "Icon", 0, winreg.REG_SZ, exe)
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, rf"{UNDO_MENU_KEY}\command") as key:
                winreg.SetValueEx(key, "", 0, winreg.REG_SZ, f'"{exe}" --undo')
            return True

        _delete_tree(winreg, SORT_MENU_KEY)
        _delete_tree(winreg, UNDO_MENU_KEY)
        return not is_context_menu_enabled()  # a refusal leaves it there
    except OSError:
        return False
