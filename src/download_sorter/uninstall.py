"""Find and start the Windows uninstaller for the installed copy of Download Sorter.

Used by Settings › Backup and updates › "Uninstall Download Sorter". Qt-free so it
can be tested on any system. Nothing here deletes anything itself: it only starts
the same uninstaller that Windows' "Installed apps" list runs. That uninstaller
keeps the user's folders, rules and history (``uninstall.ps1 -KeepUserData``), and
never touches sorted files.

Two kinds of install exist:

* Inno Setup (``installer.iss``) puts ``unins000.exe`` next to the app. It is run
  with ``/SILENT``, which skips its own "Are you sure?" question (the app already
  asked) but still shows its progress window.
* The fallback setup built by ``installer_builder`` registers ``uninstall.ps1``
  under ``HKCU\\...\\Uninstall\\DownloadSorter``. It is run with ``-KeepUserData``.

A copy run from source (``python main.py``) or a portable folder has no
uninstaller, so the button is turned off there.
"""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import subprocess
import sys
from typing import Callable

from download_sorter.store_edition import is_store_install

FALLBACK_UNINSTALL_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\DownloadSorter"


@dataclass(frozen=True)
class Uninstaller:
    """How to remove this copy. ``command`` is ready for ``subprocess.Popen``."""

    command: tuple[str, ...]
    kind: str  # "inno" or "script"


def app_folder() -> Path | None:
    """The folder of the installed DownloadSorter.exe, or None when run from source."""
    if not getattr(sys, "frozen", False):
        return None
    return Path(sys.executable).resolve().parent


def _registered_install_location() -> str | None:
    if sys.platform != "win32":
        return None
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, FALLBACK_UNINSTALL_KEY) as key:
            value, _kind = winreg.QueryValueEx(key, "InstallLocation")
            return str(value) if value else None
    except OSError:
        return None


def _same_folder(a: Path, b: Path) -> bool:
    return os.path.normcase(str(a.resolve())).rstrip("\\/") == os.path.normcase(str(b.resolve())).rstrip("\\/")


def find_uninstaller(
    folder: Path | None = None,
    *,
    registered_location: Callable[[], str | None] = _registered_install_location,
) -> Uninstaller | None:
    """Return how to uninstall the copy in ``folder`` (default: this app's folder)."""
    if folder is None and is_store_install():
        return None  # the Store copy is removed from Installed apps in Windows Settings
    folder = folder if folder is not None else app_folder()
    if folder is None or not (folder / "DownloadSorter.exe").is_file():
        return None

    inno = sorted(folder.glob("unins[0-9][0-9][0-9].exe"))
    if inno:
        return Uninstaller(command=(str(inno[-1]), "/SILENT"), kind="inno")

    script = folder / "uninstall.ps1"
    location = registered_location()
    if script.is_file() and location and _same_folder(Path(location), folder):
        return Uninstaller(
            command=(
                "powershell.exe",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(script),
                "-Silent",
                "-KeepUserData",
            ),
            kind="script",
        )
    return None


def start_uninstaller(uninstaller: Uninstaller, *, popen: Callable[..., object] = subprocess.Popen) -> None:
    """Start the uninstaller on its own, so it keeps running after the app quits."""
    flags = 0
    if sys.platform == "win32":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        if uninstaller.kind == "script":
            flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    cwd = os.environ.get("TEMP") or None
    popen(list(uninstaller.command), creationflags=flags, close_fds=True, cwd=cwd)
