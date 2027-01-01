"""Recency-Gated Quick Switcher & Recent File Insert engine for Download Sorter v3.

Identifies active Windows File Open/Upload dialogs (#32770) within the recency window
of freshly sorted downloads and injects or offers recently downloaded files with zero friction.
"""

from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
import ctypes
from dataclasses import dataclass, field
import json
import logging
import os
from pathlib import Path
import shutil
import struct
import sys
import tempfile
import threading
import time
from typing import Any, Callable, Iterable
import uuid

if sys.platform == "win32":
    from ctypes import wintypes

    try:
        _k32 = ctypes.windll.kernel32
        _u32 = ctypes.windll.user32
        _s32 = ctypes.windll.shell32

        _k32.GlobalAlloc.restype = wintypes.HGLOBAL
        _k32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
        _k32.GlobalLock.restype = ctypes.c_void_p
        _k32.GlobalLock.argtypes = [wintypes.HGLOBAL]
        _k32.GlobalUnlock.restype = wintypes.BOOL
        _k32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
        _k32.GlobalFree.restype = wintypes.HGLOBAL
        _k32.GlobalFree.argtypes = [wintypes.HGLOBAL]

        _u32.OpenClipboard.restype = wintypes.BOOL
        _u32.OpenClipboard.argtypes = [wintypes.HWND]
        _u32.CloseClipboard.restype = wintypes.BOOL
        _u32.CloseClipboard.argtypes = []
        _u32.EmptyClipboard.restype = wintypes.BOOL
        _u32.EmptyClipboard.argtypes = []
        _u32.SetClipboardData.restype = wintypes.HANDLE
        _u32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
        _u32.GetClipboardData.restype = wintypes.HANDLE
        _u32.GetClipboardData.argtypes = [wintypes.UINT]

        _u32.GetWindowThreadProcessId.restype = wintypes.DWORD
        _u32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        _u32.PostMessageW.restype = wintypes.BOOL
        _u32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        _u32.IsWindow.restype = wintypes.BOOL
        _u32.IsWindow.argtypes = [wintypes.HWND]
        _u32.IsWindowVisible.restype = wintypes.BOOL
        _u32.IsWindowVisible.argtypes = [wintypes.HWND]

        _s32.DragQueryFileW.restype = wintypes.UINT
        _s32.DragQueryFileW.argtypes = [wintypes.HANDLE, wintypes.UINT, wintypes.LPWSTR, wintypes.UINT]
    except (AttributeError, TypeError):
        pass

from download_sorter.paths import AppPaths, default_downloads_dir

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

STATE_NAME = "recent_files.json"
# Older Open windows take several files from one folder only. For those, the picked files get
# a second name in here, inside the app's own data folder. Versions before 5.0.0 did it for
# every window, in a hidden folder in Downloads that is only ever cleared away now.
STAGE_DIR_NAME = "Open window files"
OLD_STAGE_DIR_NAME = ".sorter_stage"
STAGE_COPY_LIMIT_MB = 200.0  # on another drive a second name isn't possible: copy up to this much
STAGE_KEEP_HOURS = 24.0

THREE_D_EXTENSIONS: tuple[str, ...] = (".3mf", ".stl", ".step", ".stp", ".f3d", ".f3z")
THREE_D_MAX_AGE_SEC: float = 12 * 3600.0  # 12 hours for CAD / 3D printing workflows
DEFAULT_RECENCY_TTL: float = 300.0        # 5 minutes for general downloads

CF_HDROP = 15
DROPEFFECT_COPY = 1
WM_SETTEXT = 0x000C
WM_GETTEXT = 0x000D
WM_GETTEXTLENGTH = 0x000E
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_COMMAND = 0x0111
WM_CLOSE = 0x0010
VK_RETURN = 0x0D
IDOK = 1
IDCANCEL = 2

ADMIN_WARNING = "Can't reach admin windows — drag instead"
TOO_MANY_WARNING = "Too many files — drag instead"
ONE_FILE_NOTE = "This window takes only one file"
NO_FOLDER_NOTE = "This window didn't open the folder"
CHECK_NOTE = "Check that all of them went in"

_THREAD_LOCK = threading.RLock()


# ---------------------------------------------------------------------------
# State File Management
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Pill hotkeys (Settings -> Quick Switcher)
# ---------------------------------------------------------------------------
DEFAULT_HOTKEY_SELECT = "Ctrl+G"
DEFAULT_HOTKEY_ALL = "Ctrl+Shift+G"
DEFAULT_HOTKEY_COPY = "Ctrl+Shift+C"

_MODIFIER_NAMES = {"ctrl": "Ctrl", "control": "Ctrl", "shift": "Shift", "alt": "Alt"}
# Windows virtual-key codes for the modifiers the pill checks.
MODIFIER_VK = {"Ctrl": 0x11, "Shift": 0x10, "Alt": 0x12}


@dataclass(frozen=True)
class Hotkey:
    """A key combination the pill listens for while a file dialog is in front."""

    modifiers: frozenset[str]
    key: str  # "G", "7", "F5"
    vk: int

    @property
    def text(self) -> str:
        order = [m for m in ("Ctrl", "Shift", "Alt") if m in self.modifiers]
        return "+".join([*order, self.key])


def parse_hotkey(text: str) -> Hotkey | None:
    """Parse ``Ctrl+Shift+G`` style text, or return None when it can't be used.

    A hotkey needs Ctrl or Alt: the pill watches the keyboard while a file dialog
    is in front, so a bare letter or Shift+letter would fire while typing a name.
    """
    parts = [p.strip() for p in str(text or "").replace(" ", "").split("+")]
    if len(parts) < 2 or any(not p for p in parts):
        return None
    mods: set[str] = set()
    for raw in parts[:-1]:
        name = _MODIFIER_NAMES.get(raw.lower())
        if name is None or name in mods:
            return None
        mods.add(name)
    if not ({"Ctrl", "Alt"} & mods):
        return None
    key = parts[-1].upper()
    if len(key) == 1 and ("A" <= key <= "Z" or "0" <= key <= "9"):
        vk = ord(key)
    elif key.startswith("F") and key[1:].isdigit() and 1 <= int(key[1:]) <= 24:
        vk = 0x70 + int(key[1:]) - 1
    else:
        return None
    return Hotkey(frozenset(mods), key, vk)


def normalize_hotkey(text: str, default: str) -> str:
    """Tidy ``text`` (``ctrl + g`` -> ``Ctrl+G``), or return ``default`` if it can't be used."""
    parsed = parse_hotkey(text)
    return parsed.text if parsed is not None else default


def resolve_state_file(data_dir: Path | str | None = None) -> Path:
    if data_dir is not None:
        return Path(data_dir) / STATE_NAME
    try:
        return AppPaths.default().recent_state_file
    except Exception:
        return Path(tempfile.gettempdir()) / f"download_sorter_v3_{STATE_NAME}"


@contextmanager
def state_lock(data_dir: Path | str | None = None, timeout: float = 2.0):
    """Cross-process file lock around read-modify-write of the recent state file."""
    with _THREAD_LOCK:
        handle = None
        locked = False
        msvcrt = None
        if sys.platform == "win32":
            try:
                import msvcrt  # type: ignore[import-not-found]

                lock_path = resolve_state_file(data_dir).with_suffix(".lock")
                lock_path.parent.mkdir(parents=True, exist_ok=True)
                handle = open(lock_path, "a+")
                deadline = time.time() + timeout
                while True:
                    try:
                        handle.seek(0)
                        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                        locked = True
                        break
                    except OSError:
                        if time.time() >= deadline:
                            break
                        time.sleep(0.02)
            except OSError:
                handle = None
        try:
            yield
        finally:
            if handle is not None:
                try:
                    if locked and msvcrt is not None:
                        handle.seek(0)
                        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                finally:
                    handle.close()


def _read_state_data(data_dir: Path | str | None = None) -> dict[str, Any] | None:
    target = resolve_state_file(data_dir)
    if not target.exists():
        return None
    for _attempt in range(3):
        try:
            with open(target, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            return data if isinstance(data, dict) else None
        except (OSError, ValueError):
            time.sleep(0.04)
    return None


def _write_state_data(data: dict[str, Any], data_dir: Path | str | None = None) -> bool:
    target = resolve_state_file(data_dir)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f"{target.stem}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
            fh.flush()
            os.fsync(fh.fileno())
    except OSError as exc:
        logging.debug("Could not write recent state tmp: %s", exc)
        return False

    for _attempt in range(4):
        try:
            os.replace(tmp, target)
            return True
        except OSError:
            time.sleep(0.05)
    try:
        tmp.unlink(missing_ok=True)
    except OSError:
        pass
    return False


def _items_from_state(state: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not state:
        return []
    items = state.get("items")
    if isinstance(items, list):
        return [dict(i) for i in items if isinstance(i, dict) and "path" in i]
    if "path" in state and "timestamp" in state:
        return [{k: state[k] for k in ("path", "name", "folder", "category", "color", "timestamp") if k in state}]
    return []


def _file_exists(item: dict[str, Any]) -> bool:
    try:
        p = Path(item["path"])
        return p.exists() and p.is_file()
    except (OSError, KeyError):
        return False


def _compose_state(items: list[dict[str, Any]], batch_id: str) -> dict[str, Any]:
    latest = items[-1]
    return {
        "schema": 2,
        "path": latest["path"],
        "name": latest.get("name", Path(latest["path"]).name),
        "folder": latest.get("folder", ""),
        "category": latest.get("category", "default"),
        "color": latest.get("color", "#69E6AD"),
        "timestamp": latest["timestamp"],
        "batch_id": batch_id,
        "batch_started": items[0]["timestamp"],
        "items": items,
    }


# ---------------------------------------------------------------------------
# Recency Registration & Queries
# ---------------------------------------------------------------------------

def _recent_item(dest: Path, dl_root: Path, batch_id: str | None, timestamp: float) -> dict[str, Any]:
    """The entry the recent list keeps for one file that was just put away."""
    try:
        rel = dest.relative_to(dl_root)
        folder_disp = str(rel.parent) if rel.parent != Path(".") else "Downloads"
    except ValueError:
        folder_disp = dest.parent.name

    category = "default"
    color = "#69E6AD"
    try:
        from download_sorter.ui.toasts import category_info
        color, _badge, category = category_info(dest, folder_disp)
    except Exception:
        if dest.suffix.lower() in THREE_D_EXTENSIONS:
            category = "cad"

    item: dict[str, Any] = {
        "path": str(dest),
        "name": dest.name,
        "folder": folder_disp,
        "category": category,
        "color": color,
        "timestamp": timestamp,
    }
    if batch_id:
        item["source_batch"] = str(batch_id)
    return item


def _joins_batch(item: dict[str, Any], items: list[dict[str, Any]], gap: float, span: float) -> bool:
    """True when ``item`` belongs with the files already listed: same Tidy, or soon enough after."""
    if not items:
        return False
    if item.get("source_batch") and items[-1].get("source_batch") == item["source_batch"]:
        return True
    now = item["timestamp"]
    return now - float(items[-1]["timestamp"]) <= gap and now - float(items[0]["timestamp"]) <= span


def record_recent_files(
    dest_paths: Iterable[str | Path],
    downloads_root: str | Path | None = None,
    batch_id: str | None = None,
    *,
    settings: dict[str, Any] | None = None,
    now: float | None = None,
    data_dir: Path | str | None = None,
) -> None:
    """Add files that were just put away to the recent list, saving it once for all of them."""
    dl_root = Path(downloads_root).resolve() if downloads_root else default_downloads_dir()
    timestamp = time.time() if now is None else float(now)
    new_items = [
        _recent_item(dest, dl_root, batch_id, timestamp)
        for dest in (Path(p).resolve() for p in dest_paths)
        if dest.is_file()
    ]
    if not new_items:
        return
    cfg = settings or {}
    gap = float(cfg.get("gap_seconds", 25.0))
    span = float(cfg.get("max_span_seconds", 120.0))
    cap = int(cfg.get("max_files", 50))

    with state_lock(data_dir):
        state = _read_state_data(data_dir)
        items = [i for i in _items_from_state(state) if _file_exists(i)]
        state_batch = str((state or {}).get("batch_id") or uuid.uuid4().hex[:8])
        added: set[str] = set()
        for item in new_items:
            path = item["path"]
            if any(i["path"] == path and timestamp - float(i["timestamp"]) < gap for i in items):
                continue  # already recorded recently
            if _joins_batch(item, items, gap, span):
                items = [i for i in items if i["path"] != path][-(cap - 1):] if cap > 1 else []
            else:
                items = []
                state_batch = uuid.uuid4().hex[:8]
            items.append(item)
            added.add(path)
        if not added:
            return
        _write_state_data(_compose_state(items, state_batch), data_dir)

    if sys.platform == "win32":
        # Windows' own Recent list, for the files this list keeps.
        for path in (i["path"] for i in items if i["path"] in added):
            try:
                ctypes.windll.shell32.SHAddToRecentDocs(0x00000003, path)
            except Exception:
                pass


def record_recent_file(
    dest_path: str | Path,
    downloads_root: str | Path | None = None,
    batch_id: str | None = None,
    *,
    settings: dict[str, Any] | None = None,
    now: float | None = None,
    data_dir: Path | str | None = None,
) -> None:
    """Add one file that was just put away to the recent list."""
    record_recent_files([dest_path], downloads_root, batch_id, settings=settings, now=now, data_dir=data_dir)


def get_recent_file(
    max_age_sec: float = DEFAULT_RECENCY_TTL,
    data_dir: Path | str | None = None,
) -> dict[str, Any] | None:
    """Return the most recently sorted offering, with 12h extension for 3D/CAD files."""
    state = _read_state_data(data_dir)
    items = [i for i in _items_from_state(state) if _file_exists(i)]
    if not items:
        return None

    latest = items[-1]
    try:
        age = time.time() - float(latest["timestamp"])
    except (TypeError, ValueError, KeyError):
        return None

    limit = max_age_sec
    if str(latest.get("path", "")).lower().endswith(THREE_D_EXTENSIONS):
        limit = max(max_age_sec, THREE_D_MAX_AGE_SEC)

    if age > limit:
        return None

    data = dict(latest)
    data["age_sec"] = age
    data["items"] = items
    data["batch_id"] = str((state or {}).get("batch_id") or "")
    data["batch_count"] = len(items)
    return data


def clear_recent_file(data_dir: Path | str | None = None) -> None:
    target = resolve_state_file(data_dir)
    try:
        if target.exists():
            target.unlink(missing_ok=True)
    except OSError:
        pass


def consume_items(paths: Iterable[str | Path], data_dir: Path | str | None = None) -> None:
    """Remove consumed/handed-off files from the batch buffer, clearing state if empty."""
    gone = {str(Path(p).resolve()) for p in paths}
    with state_lock(data_dir):
        state = _read_state_data(data_dir)
        if not state:
            return
        batch = str(state.get("batch_id") or uuid.uuid4().hex[:8])
        items = [
            i for i in _items_from_state(state)
            if str(Path(i["path"]).resolve()) not in gone and _file_exists(i)
        ]
        if not items:
            clear_recent_file(data_dir)
            return
        _write_state_data(_compose_state(items, batch), data_dir)


# ---------------------------------------------------------------------------
# Win32 Dialog Discovery & Safe Verification
# ---------------------------------------------------------------------------

def is_file_dialog(hwnd: int) -> bool:
    """Return True if hwnd is an active Open/Upload File Dialog (#32770), skipping Save dialogs
    and windows that pick a folder (like "upload folder" in Chrome), which take no files."""
    if sys.platform != "win32" or isinstance(hwnd, bool) or not isinstance(hwnd, int) or hwnd <= 0 or hwnd > 0xFFFFFFFFFFFFFFFF:
        return False

    user32 = ctypes.windll.user32
    try:
        if not user32.IsWindow(hwnd) or not user32.IsWindowVisible(hwnd):
            return False

        class_name = (ctypes.c_wchar * 256)()
        user32.GetClassNameW(hwnd, class_name, 256)
        if class_name.value != "#32770":
            return False

        title = (ctypes.c_wchar * 256)()
        user32.GetWindowTextW(hwnd, title, 256)
        title_lower = title.value.lower()
        if (
            title_lower.startswith(("save", "speichern", "enregistrer", "guardar"))
            or "save as" in title_lower
            or "save file" in title_lower
            or "speichern unter" in title_lower
            or "enregistrer sous" in title_lower
            or "guardar como" in title_lower
        ):
            return False

        has_edit = False
        is_save_btn = False
        # A newer window (its file list is a DirectUIHWND) has a list of earlier names at
        # 1148 when it picks files, and a plain "Folder:" box at 1152 when it picks a folder.
        newer = names_box = folder_box = False

        def enum_child(h: int, _: int) -> bool:
            nonlocal has_edit, is_save_btn, newer, names_box, folder_box
            cn = (ctypes.c_wchar * 256)()
            user32.GetClassNameW(h, cn, 256)
            cname = cn.value
            if cname in ("ComboBoxEx32", "Edit"):
                has_edit = True
                box = user32.GetDlgCtrlID(h)
                names_box = names_box or box == 1148
                folder_box = folder_box or (cname == "Edit" and box == 1152)
            elif cname == "DirectUIHWND":
                newer = True
            elif cname == "Button":
                btn_txt = (ctypes.c_wchar * 256)()
                user32.GetWindowTextW(h, btn_txt, 256)
                txt = btn_txt.value.strip().lower().replace("&", "")
                save_verbs = ("save", "speichern", "enregistrer", "guardar")
                if txt in save_verbs or any(txt.startswith(f"{v} ") for v in save_verbs):
                    is_save_btn = True
            return True

        WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        user32.EnumChildWindows(hwnd, WNDENUMPROC(enum_child), 0)

        if not has_edit or is_save_btn:
            return False
        if newer and folder_box and not names_box:
            return False

        return True
    except Exception:
        return False


def find_dialog_edit_control(dialog_hwnd: int) -> int | None:
    """Find the filename Edit control inside the Windows file dialog (#32770)."""
    if sys.platform != "win32" or isinstance(dialog_hwnd, bool) or not isinstance(dialog_hwnd, int) or dialog_hwnd <= 0 or dialog_hwnd > 0xFFFFFFFFFFFFFFFF:
        return None

    user32 = ctypes.windll.user32
    target_edit = None
    fallback_edit = None

    try:
        if not user32.IsWindow(dialog_hwnd):
            return None

        def enum_child(hwnd: int, _: int) -> bool:
            nonlocal target_edit, fallback_edit
            class_name = (ctypes.c_wchar * 256)()
            user32.GetClassNameW(hwnd, class_name, 256)
            if class_name.value == "Edit":
                if user32.IsWindowVisible(hwnd) and user32.IsWindowEnabled(hwnd):
                    ctrl_id = user32.GetDlgCtrlID(hwnd)
                    # 1148 (0x47C) = ComboBoxEx32 filename box; 1152 (0x480) = Edit filename box
                    if ctrl_id in (1148, 1152):
                        target_edit = hwnd
                        return False
                    parent = user32.GetParent(hwnd)
                    if parent and user32.GetDlgCtrlID(parent) in (1148, 1152):
                        target_edit = hwnd
                        return False
                    if fallback_edit is None:
                        fallback_edit = hwnd
            return True

        WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        user32.EnumChildWindows(dialog_hwnd, WNDENUMPROC(enum_child), 0)
        return target_edit or fallback_edit
    except Exception:
        return None


class _Guid(ctypes.Structure):
    _fields_ = [("a", ctypes.c_uint32), ("b", ctypes.c_uint16), ("c", ctypes.c_uint16), ("d", ctypes.c_ubyte * 8)]


class _Variant(ctypes.Structure):
    _fields_ = [
        ("vt", ctypes.c_ushort), ("reserved", ctypes.c_ushort * 3),
        ("value", ctypes.c_longlong), ("more", ctypes.c_void_p),
    ]


def _list_allows_several(view_hwnd: int) -> bool | None:
    """Ask Windows UI Automation if the file list inside ``view_hwnd`` allows several picks."""
    ole32 = ctypes.windll.ole32
    pointer, by_ref = ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)
    held: list[ctypes.c_void_p] = []

    def made(hresult: int, obj: ctypes.c_void_p) -> bool:
        if obj.value:
            held.append(obj)
        return hresult >= 0 and bool(obj.value)

    started = ole32.CoInitializeEx(None, 2)  # single-threaded, as Qt has it already
    try:
        class_id, interface_id = _Guid(), _Guid()
        ole32.CLSIDFromString(ctypes.c_wchar_p("{FF48DBA4-60EF-4201-AA87-54103EEF594E}"), ctypes.byref(class_id))
        ole32.CLSIDFromString(ctypes.c_wchar_p("{30CBE57D-D9D0-452A-AB13-7AC5AC4825EE}"), ctypes.byref(interface_id))
        automation, view, has_picks, files = pointer(), pointer(), pointer(), pointer()
        hr = ole32.CoCreateInstance(
            ctypes.byref(class_id), None, 1, ctypes.byref(interface_id), ctypes.byref(automation)
        )
        if not made(hr, automation):
            return None
        long = ctypes.c_long
        # IUIAutomation: 6 ElementFromHandle, 23 CreatePropertyCondition.
        hr = _com_call(automation, 6, long, [wintypes.HWND, by_ref], view_hwnd, ctypes.byref(view))
        if not made(hr, view):
            return None
        yes = _Variant(vt=11, value=0xFFFF)  # VT_BOOL, VARIANT_TRUE
        hr = _com_call(
            automation, 23, long, [ctypes.c_int, _Variant, by_ref],
            30037, yes, ctypes.byref(has_picks),  # IsSelectionPatternAvailable
        )
        if not made(hr, has_picks):
            return None
        # IUIAutomationElement: 5 FindFirst (7 = itself and everything below), 10 GetCurrentPropertyValue.
        hr = _com_call(view, 5, long, [ctypes.c_int, pointer, by_ref], 7, has_picks, ctypes.byref(files))
        if not made(hr, files):
            return None
        answer = _Variant()
        hr = _com_call(
            files, 10, long, [ctypes.c_int, ctypes.POINTER(_Variant)], 30060, ctypes.byref(answer)
        )  # SelectionCanSelectMultiple
        return bool(answer.value & 0xFFFF) if hr >= 0 and answer.vt == 11 else None
    finally:
        for obj in reversed(held):
            _com_call(obj, 2, ctypes.c_ulong, [])  # Release
        if started >= 0:
            ole32.CoUninitialize()


def dialog_takes_several(dialog_hwnd: int) -> bool | None:
    """Whether an Open window lets a person pick several files. None when it can't be told.

    A window for one file accepts several typed names without a word and keeps only the
    first, so it has to be asked beforehand. Its file list knows, in newer and older ones.
    """
    if sys.platform != "win32" or not dialog_hwnd:
        return None
    user32 = ctypes.windll.user32
    views: list[int] = []

    def enum_child(hwnd: int, _: int) -> bool:
        name = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(hwnd, name, 64)
        if name.value == "SHELLDLL_DefView" and user32.IsWindowVisible(hwnd):
            views.append(hwnd)
            return False
        return True

    try:
        WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        user32.EnumChildWindows(dialog_hwnd, WNDENUMPROC(enum_child), 0)
        return _list_allows_several(views[0]) if views else None
    except Exception as exc:  # noqa: BLE001 - not knowing is an answer too
        logging.debug("Could not ask the Open window about several files: %s", exc)
        return None


def inject_file_into_dialog(dialog_hwnd: int, file_path: str | Path) -> bool:
    """Inject a file path into the dialog's edit control and trigger Open/IDOK."""
    if sys.platform != "win32" or isinstance(dialog_hwnd, bool) or not isinstance(dialog_hwnd, int) or dialog_hwnd <= 0 or dialog_hwnd > 0xFFFFFFFFFFFFFFFF:
        return False

    target = Path(file_path).resolve()
    if not target.exists():
        return False

    edit_hwnd = find_dialog_edit_control(dialog_hwnd)
    if not edit_hwnd:
        return False

    user32 = ctypes.windll.user32
    path_str = str(target)

    try:
        user32.SetForegroundWindow(dialog_hwnd)
    except Exception:
        pass

    try:
        user32.SendMessageW(edit_hwnd, WM_SETTEXT, 0, path_str)
        time.sleep(0.06)

        user32.PostMessageW(edit_hwnd, WM_KEYDOWN, VK_RETURN, 0)
        user32.PostMessageW(edit_hwnd, WM_KEYUP, VK_RETURN, 0)
        user32.PostMessageW(dialog_hwnd, WM_COMMAND, IDOK, 0)
        return True
    except Exception as exc:
        logging.debug("Error injecting file into dialog: %s", exc)
        return False


# ---------------------------------------------------------------------------
# UIPI Elevation Checking
# ---------------------------------------------------------------------------

def _token_elevated(process_handle: int) -> bool | None:
    advapi32 = ctypes.windll.advapi32
    token = wintypes.HANDLE()
    advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    if not advapi32.OpenProcessToken(process_handle, 0x0008, ctypes.byref(token)):  # TOKEN_QUERY
        return None
    try:
        elevation = wintypes.DWORD(0)
        size = wintypes.DWORD(0)
        advapi32.GetTokenInformation.argtypes = [
            wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
        ]
        ok = advapi32.GetTokenInformation(token, 20, ctypes.byref(elevation), 4, ctypes.byref(size))  # TokenElevation
        return bool(elevation.value) if ok else None
    finally:
        ctypes.windll.kernel32.CloseHandle(token)


def window_is_elevated(hwnd: int) -> bool | None:
    if sys.platform != "win32" or isinstance(hwnd, bool) or not isinstance(hwnd, int) or hwnd <= 0 or hwnd > 0xFFFFFFFFFFFFFFFF:
        return None
    try:
        user32 = ctypes.windll.user32
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return None
        kernel32 = ctypes.windll.kernel32
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        handle = kernel32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return True  # cannot open -> treat as elevated
        try:
            return _token_elevated(handle)
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return None


def self_is_elevated() -> bool:
    if sys.platform != "win32":
        return False
    try:
        kernel32 = ctypes.windll.kernel32
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        return bool(_token_elevated(kernel32.GetCurrentProcess()))
    except Exception:
        return False


def blocked_by_uipi(hwnd: int) -> bool:
    """Return True if hwnd runs elevated while current process is non-elevated."""
    try:
        return bool(window_is_elevated(hwnd)) and not self_is_elevated()
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Batch Staging & Multi-File Dialog Injection
# ---------------------------------------------------------------------------

@dataclass
class InjectionPlan:
    kind: str  # "single" | "same_folder" | "many_folders" | "nothing"
    paths: list[Path]
    folder: Path | None = None
    names: list[str] = field(default_factory=list)


@dataclass
class InjectResult:
    ok: bool
    mode: str  # "single" | "multi" | "fallback-latest" | "blocked" | "failed"
    message: str = ""
    injected: list[str] = field(default_factory=list)


def quote_names(names: Iterable[str]) -> str:
    """Standard Win32 Common Dialog multi-file syntax: "file1" "file2"."""
    return " ".join(f'"{n}"' for n in names)


def total_size_mb(paths: Iterable[Path]) -> float:
    total = 0
    for p in paths:
        try:
            total += Path(p).stat().st_size
        except OSError:
            pass
    return total / (1024 * 1024)


def plan_injection(paths: Iterable[str | Path]) -> InjectionPlan:
    resolved = [Path(p).resolve() for p in paths if Path(p).exists()]
    if not resolved:
        return InjectionPlan("nothing", [])
    if len(resolved) == 1:
        return InjectionPlan("single", resolved, folder=resolved[0].parent, names=[resolved[0].name])
    folders = {p.parent for p in resolved}
    if len(folders) == 1:
        folder = next(iter(folders))
        return InjectionPlan("same_folder", resolved, folder=folder, names=[p.name for p in resolved])

    return InjectionPlan("many_folders", resolved, names=[str(p) for p in resolved])


def _stage_name(name: str, taken: set[str]) -> str:
    """``name``, or ``name (2)`` and so on when another file in this batch already has it."""
    path, n, out = Path(name), 1, name
    while out.lower() in taken:
        n += 1
        out = f"{path.stem} ({n}){path.suffix}"
    taken.add(out.lower())
    return out


def _copy_to_new(src: Path, dest: Path) -> None:
    """Copy ``src`` to ``dest``, which must not exist yet.

    ``shutil.copy2`` writes over whatever is at ``dest``. In a stage folder that can be a
    second name (hard link) of one of the person's own files, and writing to it would
    change that file.
    """
    with open(src, "rb") as fin, open(dest, "xb") as fout:
        shutil.copyfileobj(fin, fout, 1024 * 1024)
    shutil.copystat(src, dest)


def _stamps_file(stage: Path) -> Path:
    return stage.with_name(stage.name + ".json")


def stage_root(data_dir: Path | str | None = None) -> Path:
    return resolve_state_file(data_dir).parent / STAGE_DIR_NAME


def stage_batch(paths: Iterable[str | Path], data_dir: Path | str | None = None) -> tuple[Path, list[Path]]:
    """Give files from several folders a second name (or a copy) in one new folder.

    The folder is never used twice and files with the same name get a number, so
    nothing here ever lands on a file that is already there.
    """
    sources = [Path(p).resolve() for p in paths]
    stage = stage_root(data_dir) / uuid.uuid4().hex
    stage.mkdir(parents=True)

    staged: list[Path] = []
    taken: set[str] = set()
    copied_mb = 0.0
    try:
        for src in sources:
            dest = stage / _stage_name(src.name, taken)
            try:
                if sys.platform == "win32":
                    os.link(src, dest)
                else:
                    dest.symlink_to(src)
            except OSError:
                copied_mb += total_size_mb([src])
                if copied_mb >= STAGE_COPY_LIMIT_MB:
                    raise
                _copy_to_new(src, dest)
            staged.append(dest)
    finally:
        # What was put here, so clearing it out later can tell a file saved here since.
        try:
            stamps = {
                p.name: [p.stat().st_size, p.stat().st_mtime_ns, str(src)] for p, src in zip(staged, sources, strict=False)
            }
            _stamps_file(stage).write_text(json.dumps(stamps), encoding="utf-8")
        except OSError:
            logging.debug("Could not note what is in %s", stage, exc_info=True)
    return stage, staged


def _names_in(root: Path) -> Counter[tuple[int, int]]:
    """How many names each file has inside ``root``."""
    names: Counter[tuple[int, int]] = Counter()
    for path in root.rglob("*"):
        try:
            if path.is_file() and not path.is_symlink():
                st = path.stat()
                names[(st.st_dev, st.st_ino)] += 1
        except OSError:
            continue
    return names


def _clear_stage(stage: Path, keep: Callable[[Path], bool], names_here: Counter[tuple[int, int]]) -> bool:
    """Take an old stage folder away. Returns False when something in it has to stay.

    Programs remember the last folder they opened from, so a person can save work here
    without knowing. Only second names of files that also exist elsewhere (another name
    in here doesn't count), and copies nobody changed since they were put here, are
    removed. A copy whose original is gone could be the last one, so it stays.
    """
    try:
        stamps = json.loads(_stamps_file(stage).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        stamps = {}
    if not isinstance(stamps, dict):
        stamps = {}
    for entry in list(stage.iterdir()):
        if keep(entry):
            continue
        if entry.is_symlink():
            entry.unlink()
            continue
        if not entry.is_file():
            continue
        st = entry.stat()
        size, mtime, *source = stamps.get(entry.name) or [-1, -1]
        unchanged = (size, mtime) == (st.st_size, st.st_mtime_ns)
        if st.st_nlink > names_here[(st.st_dev, st.st_ino)] or (unchanged and source and os.path.isfile(source[0])):
            entry.unlink()
    if any(stage.iterdir()):
        logging.info("Kept %s: files in it were saved, changed or used there", stage)
        return False
    stage.rmdir()
    _stamps_file(stage).unlink(missing_ok=True)
    return True


def clear_old_stages(
    root: Path,
    max_age_hours: float = STAGE_KEEP_HOURS,
    keep: Callable[[Path], bool] = lambda _path: False,
) -> bool:
    """Take away what earlier picks left in ``root``, and ``root`` itself once it is empty.

    Returns True once it is gone. What was put there less than ``max_age_hours`` ago waits,
    because a program may still be reading it. A file saved there, or one ``keep`` asks
    for, always stays, and so does the folder around it.
    """
    if not root.is_dir() or root.is_symlink():
        return not root.exists()
    cutoff = time.time() - max_age_hours * 3600.0
    names_here = _names_in(root)
    for child in list(root.iterdir()):
        try:
            if child.is_dir() and not child.is_symlink() and child.stat().st_mtime < cutoff:
                _clear_stage(child, keep, names_here)
        except OSError:
            logging.debug("Could not clear %s yet", child, exc_info=True)
    try:
        root.rmdir()  # refused by the system while anything at all is inside
    except OSError:
        return False
    return True


def wait_until(predicate: Callable[[], bool], timeout: float = 2.0, interval: float = 0.04) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if predicate():
                return True
        except Exception:
            pass
        time.sleep(interval)
    return False


def find_owned_error_dialog(dialog_hwnd: int, wait: float = 0.5) -> int:
    if sys.platform != "win32" or not dialog_hwnd:
        return 0
    user32 = ctypes.windll.user32
    found = {"hwnd": 0}
    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def enum_proc(hwnd: int, _: int) -> bool:
        if hwnd == dialog_hwnd or not user32.IsWindowVisible(hwnd):
            return True
        cls = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(hwnd, cls, 64)
        if cls.value == "#32770" and user32.GetWindow(hwnd, 4) == dialog_hwnd:  # GW_OWNER = 4
            found["hwnd"] = hwnd
            return False
        return True

    def scan() -> bool:
        found["hwnd"] = 0
        user32.EnumWindows(WNDENUMPROC(enum_proc), 0)
        return bool(found["hwnd"])

    wait_until(scan, timeout=wait, interval=0.03)
    return found["hwnd"]


def dismiss_dialog(hwnd: int) -> None:
    if sys.platform != "win32" or isinstance(hwnd, bool) or not isinstance(hwnd, int) or hwnd <= 0 or hwnd > 0xFFFFFFFFFFFFFFFF:
        return
    try:
        user32 = ctypes.windll.user32
        try:
            user32.PostMessageW.restype = wintypes.BOOL
            user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
            user32.IsWindow.restype = wintypes.BOOL
            user32.IsWindow.argtypes = [wintypes.HWND]
        except (AttributeError, TypeError):
            pass
        user32.PostMessageW(hwnd, WM_COMMAND, IDOK, 0)
        time.sleep(0.05)
        if user32.IsWindow(hwnd):
            user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
    except Exception:
        return


def inject_files_into_dialog(
    dialog_hwnd: int, paths: Iterable[str | Path], *, data_dir: Path | str | None = None
) -> InjectResult:
    """Select several files in an Open dialog; degrades gracefully to single-file fallback.

    Files from one folder go in by name, after the dialog has opened that folder. Files
    from several folders, or drives, go in by their full locations. Browsers and most
    programs take that; older Open windows refuse, and get them from one folder of
    second names (``stage_batch``). A window for one file gets the newest, and the result
    says so; when a window can't be asked, the result's message says to check.
    """
    if sys.platform != "win32" or isinstance(dialog_hwnd, bool) or not isinstance(dialog_hwnd, int) or dialog_hwnd <= 0 or dialog_hwnd > 0xFFFFFFFFFFFFFFFF:
        return InjectResult(False, "failed", "Dialog unavailable")

    plan = plan_injection(paths)
    if plan.kind == "nothing":
        return InjectResult(False, "failed", "Nothing to inject")
    if blocked_by_uipi(dialog_hwnd):
        return InjectResult(False, "blocked", ADMIN_WARNING)

    latest = plan.paths[-1]
    if plan.kind == "single":
        ok = inject_file_into_dialog(dialog_hwnd, latest)
        return InjectResult(ok, "single", "" if ok else "Dialog unavailable", [str(latest)] if ok else [])

    edit = find_dialog_edit_control(dialog_hwnd)
    if not edit:
        return InjectResult(False, "failed", "Dialog unavailable")

    user32 = ctypes.windll.user32
    try:
        user32.SetForegroundWindow(dialog_hwnd)
    except Exception:
        pass

    def _get_text(h: int) -> str:
        length = user32.SendMessageW(h, WM_GETTEXTLENGTH, 0, 0)
        buf = ctypes.create_unicode_buffer(length + 2)
        user32.SendMessageW(h, WM_GETTEXT, length + 1, buf)
        return buf.value

    def _press_enter(d_h: int, e_h: int) -> None:
        user32.PostMessageW(e_h, WM_KEYDOWN, VK_RETURN, 0)
        user32.PostMessageW(e_h, WM_KEYUP, VK_RETURN, 0)
        user32.PostMessageW(d_h, WM_COMMAND, IDOK, 0)

    def _open_folder(folder: Path) -> bool:
        user32.SendMessageW(edit, WM_SETTEXT, 0, str(folder))
        _press_enter(dialog_hwnd, edit)
        if wait_until(lambda: _get_text(edit).strip() != str(folder), timeout=2.0):
            return True
        user32.SendMessageW(edit, WM_SETTEXT, 0, "")
        return False

    def _enter_names(names: list[str]) -> bool:
        user32.SendMessageW(edit, WM_SETTEXT, 0, quote_names(names))
        _press_enter(dialog_hwnd, edit)
        popup = find_owned_error_dialog(dialog_hwnd, wait=0.5)
        if not popup:
            return True
        user32.SendMessageW(edit, WM_SETTEXT, 0, "")
        # Enter and the Open button each get an answer, so an older dialog complains twice.
        # A message left standing would be taken for a refusal of the next try.
        for _ in range(4):
            dismiss_dialog(popup)
            popup = find_owned_error_dialog(dialog_hwnd, wait=0.3)
            if not popup:
                break
        user32.SendMessageW(edit, WM_SETTEXT, 0, "")
        return False

    def _latest_only(message: str) -> InjectResult:
        ok = inject_file_into_dialog(dialog_hwnd, latest)
        return InjectResult(ok, "fallback-latest", message if ok else "Dialog unavailable", [str(latest)] if ok else [])

    several = dialog_takes_several(dialog_hwnd)
    if several is False:
        return _latest_only(ONE_FILE_NOTE)
    note = "" if several else CHECK_NOTE

    folder, names = plan.folder, plan.names
    injected = [str(p) for p in plan.paths]
    if folder is None:
        if _enter_names(names):
            return InjectResult(True, "multi", note, injected)
        try:
            folder, staged = stage_batch(plan.paths, data_dir)
        except OSError as exc:
            logging.debug("Could not gather the picked files: %s", exc)
            return _latest_only(TOO_MANY_WARNING)
        names = [p.name for p in staged]
    if not _open_folder(folder):
        return _latest_only(NO_FOLDER_NOTE)
    if not _enter_names(names):
        return _latest_only(ONE_FILE_NOTE)
    return InjectResult(True, "multi", note, injected)


# ---------------------------------------------------------------------------
# Windows Clipboard (CF_HDROP) & OLE Drag-and-Drop
# ---------------------------------------------------------------------------

def build_dropfiles(paths: Iterable[str | Path]) -> bytes:
    """Build a DROPFILES struct header followed by double-null-terminated UTF-16LE paths."""
    wide = "".join(f"{p}\0" for p in paths) + "\0"
    header = struct.pack("<IiiII", 20, 0, 0, 0, 1)  # pFiles=20, pt.x=0, pt.y=0, fNC=0, fWide=1
    return header + wide.encode("utf-16-le")


def copy_files_to_clipboard(paths: Iterable[str | Path]) -> bool:
    """Copy file paths to the Windows clipboard as CF_HDROP payload (Ctrl+V pasteable)."""
    if sys.platform != "win32":
        return False
    resolved = [str(Path(p).resolve()) for p in paths if Path(p).exists()]
    if not resolved:
        return False

    k32 = ctypes.windll.kernel32
    u32 = ctypes.windll.user32

    k32.GlobalAlloc.restype = wintypes.HGLOBAL
    k32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    k32.GlobalLock.restype = ctypes.c_void_p
    k32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    k32.GlobalUnlock.restype = wintypes.BOOL
    k32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    k32.GlobalFree.restype = wintypes.HGLOBAL
    k32.GlobalFree.argtypes = [wintypes.HGLOBAL]

    u32.OpenClipboard.restype = wintypes.BOOL
    u32.OpenClipboard.argtypes = [wintypes.HWND]
    u32.CloseClipboard.restype = wintypes.BOOL
    u32.CloseClipboard.argtypes = []
    u32.EmptyClipboard.restype = wintypes.BOOL
    u32.EmptyClipboard.argtypes = []
    u32.SetClipboardData.restype = wintypes.HANDLE
    u32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]

    payload = build_dropfiles(resolved)

    h_global = k32.GlobalAlloc(0x0002 | 0x0040, len(payload))  # GMEM_MOVEABLE | GMEM_ZEROINIT
    if not h_global:
        return False
    ptr = k32.GlobalLock(h_global)
    if not ptr:
        k32.GlobalFree(h_global)
        return False
    ctypes.memmove(ptr, payload, len(payload))
    k32.GlobalUnlock(h_global)

    effect_payload = struct.pack("<I", DROPEFFECT_COPY)
    h_effect = k32.GlobalAlloc(0x0002 | 0x0040, len(effect_payload))
    if h_effect:
        e_ptr = k32.GlobalLock(h_effect)
        if e_ptr:
            ctypes.memmove(e_ptr, effect_payload, len(effect_payload))
            k32.GlobalUnlock(h_effect)

    opened = False
    for _ in range(10):
        if u32.OpenClipboard(None):
            opened = True
            break
        time.sleep(0.03)

    if not opened:
        k32.GlobalFree(h_global)
        if h_effect:
            k32.GlobalFree(h_effect)
        return False

    try:
        # Windows owns the memory only once it has taken it; until then it is ours to free.
        if not u32.EmptyClipboard() or not u32.SetClipboardData(CF_HDROP, h_global):
            k32.GlobalFree(h_global)
            if h_effect:
                k32.GlobalFree(h_effect)
            return False
        if h_effect:
            fmt = u32.RegisterClipboardFormatW("Preferred DropEffect")
            if not u32.SetClipboardData(fmt, h_effect):
                k32.GlobalFree(h_effect)
        return True
    finally:
        u32.CloseClipboard()


def _com_call(obj: Any, index: int, restype: Any, argtypes: list[Any], *args: Any) -> Any:
    vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    prototype = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)
    return prototype(vtbl[index])(obj, *args)


def create_file_data_object(paths: Iterable[str | Path]) -> Any:
    """Create a native Windows shell IDataObject carrying CF_HDROP."""
    if sys.platform != "win32":
        return None
    resolved = [str(Path(p).resolve()) for p in paths if Path(p).exists()]
    if not resolved:
        return None

    shell32, ole32 = ctypes.windll.shell32, ctypes.windll.ole32
    shell32.SHParseDisplayName.argtypes = [
        wintypes.LPCWSTR, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p), wintypes.ULONG, ctypes.c_void_p,
    ]
    shell32.CIDLData_CreateFromIDArray.argtypes = [
        ctypes.c_void_p, wintypes.UINT, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_void_p),
    ]
    ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
    shell32.ILFindLastID.argtypes = [ctypes.c_void_p]
    shell32.ILFindLastID.restype = ctypes.c_void_p

    parents = {os.path.dirname(p).lower() for p in resolved}
    same_dir = len(parents) == 1
    pidls = (ctypes.c_void_p * len(resolved))()
    owned: list[int] = []
    folder_pidl = ctypes.c_void_p()

    try:
        if same_dir:
            if shell32.SHParseDisplayName(os.path.dirname(resolved[0]), None, ctypes.byref(folder_pidl), 0, None) != 0:
                same_dir = False
                folder_pidl = ctypes.c_void_p()
        for idx, path in enumerate(resolved):
            pidl = ctypes.c_void_p()
            if shell32.SHParseDisplayName(path, None, ctypes.byref(pidl), 0, None) != 0 or not pidl.value:
                return None
            owned.append(pidl.value)
            pidls[idx] = shell32.ILFindLastID(pidl.value) if same_dir else pidl.value
        data_object = ctypes.c_void_p()
        hr = shell32.CIDLData_CreateFromIDArray(
            folder_pidl if same_dir else None, len(resolved), pidls, ctypes.byref(data_object)
        )
        return data_object if hr == 0 and data_object.value else None
    finally:
        for val in owned:
            ole32.CoTaskMemFree(val)
        if folder_pidl.value:
            ole32.CoTaskMemFree(folder_pidl.value)


def start_file_drag(paths: Iterable[str | Path], hwnd: int | None = None) -> int:
    """Initiate a native Windows OLE file drag (CF_HDROP). Returns drop effect."""
    if sys.platform != "win32":
        return 0
    ole32, shell32 = ctypes.windll.ole32, ctypes.windll.shell32
    try:
        ole32.OleInitialize(None)
    except Exception:
        pass
    data_object = create_file_data_object(paths)
    if data_object is None:
        return 0
    try:
        shell32.SHDoDragDrop.argtypes = [
            wintypes.HWND, ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
        ]
        effect = wintypes.DWORD(0)
        hr = shell32.SHDoDragDrop(hwnd, data_object, None, DROPEFFECT_COPY, ctypes.byref(effect))
        return int(effect.value) if hr in (0, 0x00040100) else 0
    finally:
        try:
            _com_call(data_object, 2, ctypes.c_ulong, [])  # Release
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Background Window Monitor Daemon
# ---------------------------------------------------------------------------

class QuickSwitcherMonitor(threading.Thread):
    """Background daemon thread polling foreground windows for #32770 dialogs."""

    def __init__(
        self,
        on_dialog_detected: Callable[[int, dict[str, Any]], None] | None = None,
        check_interval: float = 0.25,
        stop_event: threading.Event | None = None,
        data_dir: Path | str | None = None,
    ) -> None:
        super().__init__(daemon=True, name="QuickSwitcherMonitor-v3")
        self.on_dialog_detected = on_dialog_detected
        self.check_interval = check_interval
        self.stop_event = stop_event or threading.Event()
        self.data_dir = data_dir
        self.handled_dialogs: set[int] = set()

    def run(self) -> None:
        if sys.platform != "win32":
            return
        user32 = ctypes.windll.user32
        while not self.stop_event.is_set():
            try:
                # Clean up handles that are no longer valid windows
                self.handled_dialogs = {
                    h for h in self.handled_dialogs
                    if user32.IsWindow(h) and user32.IsWindowVisible(h)
                }
                fg = user32.GetForegroundWindow()
                if fg and fg not in self.handled_dialogs:
                    if is_file_dialog(fg):
                        recent = get_recent_file(data_dir=self.data_dir)
                        if recent:
                            self.handled_dialogs.add(fg)
                            if self.on_dialog_detected is not None:
                                self.on_dialog_detected(fg, recent)
            except Exception as exc:
                logging.debug("QuickSwitcherMonitor poll exception: %s", exc)

            self.stop_event.wait(self.check_interval)

    def stop(self) -> None:
        self.stop_event.set()
