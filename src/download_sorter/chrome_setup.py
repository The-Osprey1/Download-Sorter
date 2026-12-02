"""One-click Chrome extension setup (Qt-free).

Chrome does not let a desktop app install an extension silently: an extension that is
not on the Chrome Web Store can only be added by the person, from the Extensions page,
with Developer mode on. This module does every other step for them in one go:

1. Registers the Native Messaging host for Chrome, Edge and Brave.
2. Copies the extension to a fixed folder in the app's data folder, so the folder
   Chrome remembers never moves when the app is updated or reinstalled.
3. Opens the browser straight on its Extensions page.
4. Opens File Explorer with that folder selected, ready to drag onto the page.

It also tells when the extension is actually connected: the native host leaves a small
"seen" note each time the extension talks to it, and the browser's own profile lists
the extension once it is added.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import logging
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from typing import Any

from download_sorter.about import __version__
from download_sorter.chrome_bridge import EXTENSION_ID, find_extension_dir, install_chrome_native_host
from download_sorter.paths import AppPaths

SEEN_FILE_NAME = "chrome_extension_seen.json"
EXTENSION_FOLDER_NAME = "chrome_extension"


@dataclass(frozen=True)
class Browser:
    key: str
    name: str
    exe_name: str
    extensions_url: str
    # Under %LOCALAPPDATA%, then %PROGRAMFILES% / %PROGRAMFILES(X86)%.
    install_subpath: str
    user_data_subpath: str


BROWSERS: tuple[Browser, ...] = (
    Browser(
        "chrome",
        "Google Chrome",
        "chrome.exe",
        "chrome://extensions/",
        r"Google\Chrome\Application\chrome.exe",
        r"Google\Chrome\User Data",
    ),
    Browser(
        "brave",
        "Brave",
        "brave.exe",
        "brave://extensions/",
        r"BraveSoftware\Brave-Browser\Application\brave.exe",
        r"BraveSoftware\Brave-Browser\User Data",
    ),
    Browser(
        "edge",
        "Microsoft Edge",
        "msedge.exe",
        "edge://extensions/",
        r"Microsoft\Edge\Application\msedge.exe",
        r"Microsoft\Edge\User Data",
    ),
)


@dataclass
class SetupResult:
    """What ``start_chrome_setup`` did, for the window to show."""

    ok: bool
    extension_dir: Path | None = None
    browser: Browser | None = None
    browser_opened: bool = False
    explorer_opened: bool = False
    host_registered: bool = False
    already_connected: bool = False
    started_at: float = field(default_factory=time.time)
    error: str = ""


# ---------------------------------------------------------------------------
# Extension folder
# ---------------------------------------------------------------------------


def installed_extension_dir(data_dir: Path) -> Path:
    """The fixed folder Chrome loads the extension from."""
    return Path(data_dir) / EXTENSION_FOLDER_NAME


def _read_manifest_version(folder: Path) -> str:
    try:
        payload = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ""
    return str(payload.get("version") or "") if isinstance(payload, dict) else ""


def _folder_signature(folder: Path) -> dict[str, tuple[int, bytes]]:
    sig: dict[str, tuple[int, bytes]] = {}
    for p in sorted(folder.rglob("*")):
        if p.is_file():
            try:
                sig[p.relative_to(folder).as_posix()] = (p.stat().st_size, p.read_bytes())
            except OSError:
                continue
    return sig


def sync_extension_folder(data_dir: Path, source: Path | None = None) -> Path | None:
    """Copy the bundled extension into the data folder when it is missing or changed.

    Returns the fixed folder, or None when no bundled extension can be found. Only the
    extension's own files are written; nothing else in the data folder is touched.
    """
    src = source if source is not None else find_extension_dir()
    target = installed_extension_dir(data_dir)
    if src is None or not (Path(src) / "manifest.json").is_file():
        return target if (target / "manifest.json").is_file() else None
    src = Path(src)
    try:
        if src.resolve() == target.resolve():
            return target
    except OSError:
        pass
    if (target / "manifest.json").is_file() and _folder_signature(src) == _folder_signature(target):
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(src, target, dirs_exist_ok=True)
    logging.info("Chrome extension %s copied to %s", _read_manifest_version(target), target)
    return target


# ---------------------------------------------------------------------------
# Finding and opening the browser
# ---------------------------------------------------------------------------


def _registry_app_path(exe_name: str) -> Path | None:
    if sys.platform != "win32":
        return None
    import winreg

    sub_key = rf"Software\Microsoft\Windows\CurrentVersion\App Paths\{exe_name}"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, sub_key, 0, winreg.KEY_READ) as key:
                val, _ = winreg.QueryValueEx(key, "")
        except OSError:
            continue
        cand = Path(str(val).strip().strip('"'))
        if cand.is_file():
            return cand
    return None


def find_browser_exe(browser: Browser, env: dict[str, str] | None = None) -> Path | None:
    """Locate a browser's program file from the registry or its usual install folders."""
    found = _registry_app_path(browser.exe_name)
    if found is not None:
        return found
    environ = env if env is not None else os.environ
    for var in ("LOCALAPPDATA", "PROGRAMFILES", "PROGRAMFILES(X86)"):
        base = environ.get(var)
        if base:
            cand = Path(base) / browser.install_subpath
            if cand.is_file():
                return cand
    return None


def pick_browser(preferred: str = "chrome", env: dict[str, str] | None = None) -> tuple[Browser, Path] | None:
    """Return the preferred browser if installed, else the first installed one."""
    ordered = sorted(BROWSERS, key=lambda b: b.key != preferred)
    for browser in ordered:
        exe = find_browser_exe(browser, env)
        if exe is not None:
            return browser, exe
    return None


def _launch(args: list[str]) -> bool:
    try:
        flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        subprocess.Popen(args, close_fds=True, creationflags=flags)  # noqa: S603 - fixed program paths
        return True
    except OSError as exc:
        logging.debug("Could not start %s: %s", args[:1], exc)
        return False


def open_extensions_page(browser: Browser, exe: Path) -> bool:
    """Open the browser on its Extensions page (allowed from the command line)."""
    return _launch([str(exe), browser.extensions_url])


def reveal_in_explorer(folder: Path) -> bool:
    """Open File Explorer with ``folder`` selected, ready to drag."""
    if sys.platform != "win32":
        return False
    return _launch(["explorer.exe", f"/select,{folder}"])


# ---------------------------------------------------------------------------
# Is it connected?
# ---------------------------------------------------------------------------


def seen_file(data_dir: Path) -> Path:
    return Path(data_dir) / SEEN_FILE_NAME


def record_extension_seen(data_dir: Path, *, origin: str = "") -> None:
    """Called by the native host: note that the extension just talked to the app."""
    payload = {"time": time.time(), "app_version": __version__, "origin": origin}
    try:
        Path(data_dir).mkdir(parents=True, exist_ok=True)
        seen_file(data_dir).write_text(json.dumps(payload), encoding="utf-8")
    except OSError as exc:
        logging.debug("Could not record Chrome extension contact: %s", exc)


def last_seen_time(data_dir: Path) -> float | None:
    try:
        payload = json.loads(seen_file(data_dir).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    value = payload.get("time") if isinstance(payload, dict) else None
    return float(value) if isinstance(value, (int, float)) else None


def _profile_dirs(user_data: Path) -> list[Path]:
    if not user_data.is_dir():
        return []
    out = [user_data / "Default"]
    try:
        out.extend(sorted(p for p in user_data.iterdir() if p.is_dir() and p.name.startswith("Profile ")))
    except OSError:
        pass
    return [p for p in out if p.is_dir()]


def _prefs_list_extension(prefs_file: Path, extension_id: str) -> bool:
    try:
        payload = json.loads(prefs_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return False
    settings = (payload.get("extensions") or {}).get("settings") if isinstance(payload, dict) else None
    entry = settings.get(extension_id) if isinstance(settings, dict) else None
    if not isinstance(entry, dict):
        return False
    # Removed extensions can leave a stub behind; a real one has a path or a manifest.
    return bool(entry.get("path") or entry.get("manifest"))


def browser_has_extension(env: dict[str, str] | None = None, extension_id: str = EXTENSION_ID) -> str | None:
    """Return the name of a browser whose profile lists the extension, else None."""
    environ = env if env is not None else os.environ
    local = environ.get("LOCALAPPDATA")
    if not local:
        return None
    for browser in BROWSERS:
        for profile in _profile_dirs(Path(local) / browser.user_data_subpath):
            for name in ("Secure Preferences", "Preferences"):
                if _prefs_list_extension(profile / name, extension_id):
                    return browser.name
    return None


def _prefs_developer_mode(prefs_file: Path) -> bool:
    try:
        payload = json.loads(prefs_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return False
    ext = payload.get("extensions") if isinstance(payload, dict) else None
    ui = ext.get("ui") if isinstance(ext, dict) else None
    return bool(isinstance(ui, dict) and ui.get("developer_mode") is True)


def browser_developer_mode_on(env: dict[str, str] | None = None) -> bool:
    """True when any browser profile has Developer mode switched on.

    The browser saves this to its profile a few seconds after the switch is clicked,
    so the "Add to Chrome" window can tick that step off by itself.
    """
    environ = env if env is not None else os.environ
    local = environ.get("LOCALAPPDATA")
    if not local:
        return False
    for browser in BROWSERS:
        for profile in _profile_dirs(Path(local) / browser.user_data_subpath):
            if any(_prefs_developer_mode(profile / n) for n in ("Preferences", "Secure Preferences")):
                return True
    return False


def is_extension_connected(
    data_dir: Path,
    *,
    since: float | None = None,
    env: dict[str, str] | None = None,
) -> bool:
    """True once the extension has talked to the app (after ``since``) or a browser lists it."""
    seen = last_seen_time(data_dir)
    if seen is not None and (since is None or seen >= since - 1.0):
        return True
    return browser_has_extension(env) is not None


# ---------------------------------------------------------------------------
# The one click
# ---------------------------------------------------------------------------


def start_chrome_setup(
    data_dir: Path | None = None,
    *,
    preferred_browser: str = "chrome",
    open_browser: bool = True,
    open_explorer: bool = True,
    env: dict[str, str] | None = None,
) -> SetupResult:
    """Do every step Chrome allows an app to do, and return what happened.

    Safe to run again: each step only writes the app's own files and registry keys.
    """
    resolved = Path(data_dir) if data_dir is not None else AppPaths.default().data_dir
    result = SetupResult(ok=False)
    try:
        ext_dir = sync_extension_folder(resolved)
    except OSError as exc:
        result.error = f"Could not copy the extension: {exc}"
        return result
    if ext_dir is None:
        result.error = "The Chrome extension is missing from this copy of Download Sorter. Reinstall it."
        return result
    result.extension_dir = ext_dir
    try:
        install_chrome_native_host(resolved)
        result.host_registered = True
    except OSError as exc:
        result.error = f"Could not connect the app to Chrome: {exc}"
        return result
    result.already_connected = browser_has_extension(env) is not None
    picked = pick_browser(preferred_browser, env)
    if picked is not None:
        result.browser = picked[0]
        if open_browser:
            result.browser_opened = open_extensions_page(picked[0], picked[1])
    if open_explorer and not result.already_connected:
        result.explorer_opened = reveal_in_explorer(ext_dir)
    result.ok = True
    return result


def describe(result: SetupResult) -> dict[str, Any]:
    """Plain dict for logs and the command line."""
    return {
        "ok": result.ok,
        "extension_dir": str(result.extension_dir) if result.extension_dir else "",
        "browser": result.browser.name if result.browser else "",
        "browser_opened": result.browser_opened,
        "explorer_opened": result.explorer_opened,
        "host_registered": result.host_registered,
        "already_connected": result.already_connected,
        "error": result.error,
    }
