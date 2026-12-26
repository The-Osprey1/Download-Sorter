"""The Microsoft Store copy of Download Sorter (no Qt).

The Store installs apps as a package in a locked folder under
``C:\\Program Files\\WindowsApps\\<package>_<version>_...``. That folder's name
changes with every update, and other programs (Chrome, the Claude app, Explorer,
Windows at sign-in) can't always start an exe from inside it. So when this copy
came from the Store:

* other programs start it through its Store shortcut,
  ``%LOCALAPPDATA%\\Microsoft\\WindowsApps\\DownloadSorter.exe`` (and
  ``DownloadSorter-cli.exe``), which Windows keeps pointing at the newest version;
* the Store, not the app, installs updates;
* the app is removed from Installed apps in Windows Settings, not by the app.

Everything here answers "no" outside the Store copy, so the normal installer and
a copy run from source behave exactly as before.
"""

from __future__ import annotations

from functools import lru_cache
import os
from pathlib import Path, PureWindowsPath
import sys
from typing import Callable

GUI_EXE = "DownloadSorter.exe"
CLI_EXE = "DownloadSorter-cli.exe"

# GetCurrentPackageFullName answers this when the process has no package.
_NO_PACKAGE = 15700
_BUFFER_TOO_SMALL = 122


def _read_package_name() -> str | None:
    """Ask Windows for this process's package name, or None when it has none."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        get_name = ctypes.WinDLL("kernel32").GetCurrentPackageFullName
    except (AttributeError, OSError):  # Windows older than 8 has no packages
        return None
    get_name.argtypes = [ctypes.POINTER(wintypes.UINT), wintypes.LPWSTR]
    get_name.restype = wintypes.LONG
    length = wintypes.UINT(0)
    result = get_name(ctypes.byref(length), None)
    if result == _NO_PACKAGE or result != _BUFFER_TOO_SMALL or not length.value:
        return None
    buffer = ctypes.create_unicode_buffer(length.value)
    if get_name(ctypes.byref(length), buffer) != 0:
        return None
    return buffer.value or None


def package_name(reader: Callable[[], str | None] | None = None) -> str | None:
    """The Store package's full name when this copy came from the Store, else None."""
    if reader is not None:
        return reader() or None
    return _cached_package_name()


@lru_cache(maxsize=1)
def _cached_package_name() -> str | None:
    try:
        return _read_package_name()
    except Exception:  # noqa: BLE001 - any failure means "not the Store copy"
        return None


def is_store_install(reader: Callable[[], str | None] | None = None) -> bool:
    """True when this copy was installed from the Microsoft Store."""
    return package_name(reader) is not None


def shortcut_path(exe_name: str, env: dict[str, str] | None = None) -> Path | None:
    """Where Windows keeps the Store copy's always-current shortcut for ``exe_name``."""
    env = os.environ if env is None else env
    local = env.get("LOCALAPPDATA", "")
    if not local:
        return None
    return Path(local) / "Microsoft" / "WindowsApps" / exe_name


def path_for_other_programs(
    exe: Path,
    *,
    reader: Callable[[], str | None] | None = None,
    env: dict[str, str] | None = None,
) -> Path:
    """The path other programs should run for ``exe``.

    The Store shortcut in the Store copy (when Windows has made it), else ``exe``.
    """
    if not is_store_install(reader):
        return exe
    shortcut = shortcut_path(PureWindowsPath(exe).name, env)
    if shortcut is None:
        return exe
    # The shortcut is a special link: exists() can say False for it, so check the folder entry.
    try:
        present = shortcut.exists() or shortcut.is_symlink() or shortcut.name in os.listdir(shortcut.parent)
    except OSError:
        present = False
    return shortcut if present else exe


__all__ = [
    "CLI_EXE",
    "GUI_EXE",
    "is_store_install",
    "package_name",
    "path_for_other_programs",
    "shortcut_path",
]
