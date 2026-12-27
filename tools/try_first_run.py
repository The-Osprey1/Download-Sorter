"""Open this copy of the app as a brand-new install, beside the real one.

    python tools/try_first_run.py FOLDER [--fresh]

Everything lives in FOLDER: ``Downloads`` with made-up sample files, and ``settings``.
It is a second app with its own name, so an installed Download Sorter keeps running.
This copy can't change the registry (Chrome link, right-click menu, start with
Windows), slicer settings, the Claude app or the installed app, and never looks at the real Downloads.

``--fresh`` starts over. Nothing is deleted: the last try is renamed and kept.
"""

from __future__ import annotations

import argparse
import dataclasses
import os
from pathlib import Path
import sys
import time

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

IPC_NAME = "download-sorter-tryout"
MARKER = "tryout.txt"
SAMPLES = (
    "electric-bill-march.pdf", "lease-signed.pdf", "resume-final.docx", "budget.xlsx", "beach-01.jpg",
    "beach-02.jpg", "beach-03.jpg", "screenshot.png", "logo.svg", "song.mp3", "podcast.m4a", "clip.mp4",
    "setup-zoom.exe", "spotify.exe", "photos.zip", "bracket.stl", "notes.txt", "thing.xyz",
)  # fmt: skip


def prepare(folder: Path, *, fresh: bool = False) -> tuple[Path, Path]:
    """Make the tryout folder with sample files. Returns (Downloads, settings folder)."""
    if folder.exists() and any(folder.iterdir()) and not (folder / MARKER).is_file():
        raise SystemExit(f"{folder} already has other files in it. Pick a new folder.")
    downloads, settings = folder / "Downloads", folder / "settings"
    if fresh and settings.exists():
        kept = folder / f"earlier try {time.strftime('%Y-%m-%d %H.%M.%S')}"
        kept.mkdir()
        for old in (settings, downloads):  # settings first: it is locked while a try is open
            if old.exists():
                old.rename(kept / old.name)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / MARKER).write_text("Made by tools/try_first_run.py to try Download Sorter. Safe to delete.\n")
    if not downloads.exists():
        for own in ("Pictures", "Taxes 2026"):
            (downloads / own).mkdir(parents=True)
        (downloads / "Pictures" / "holiday.jpg").write_bytes(b"made-up picture")
        (downloads / "Taxes 2026" / "w2.pdf").write_bytes(b"made-up form")
        for name in SAMPLES:
            (downloads / name).write_bytes(f"made-up sample: {name}\n".encode() * 40)
    settings.mkdir(exist_ok=True)
    return downloads.resolve(), settings.resolve()


def keep_apart(folder: Path) -> None:
    """Block everything this copy could change outside ``folder``."""
    from download_sorter import chrome_bridge, claude_setup, slicer_sync, twin_folders, uninstall

    def _refuse(*_a: object, **_k: object) -> None:
        raise PermissionError("Not in a tryout copy")

    if sys.platform == "win32":
        import winreg

        for name in ("CreateKey", "CreateKeyEx", "SetValue", "SetValueEx", "DeleteKey", "DeleteKeyEx", "DeleteValue"):
            setattr(winreg, name, _refuse)
    chrome_bridge.install_chrome_native_host = _refuse
    slicer_sync._config_root = lambda: None
    twin_folders.HOME_OVERRIDE = folder
    uninstall.find_uninstaller = lambda *_a, **_k: None
    claude_setup.config_files = lambda *_a, **_k: []  # as if the Claude app is not installed


def pretend_download(downloads: Path) -> Path:
    """Put a new made-up file in the sample Downloads the way a browser does."""
    number = 1
    while any(downloads.rglob(f"receipt-{number}.pdf")):
        number += 1
    done = downloads / f"receipt-{number}.pdf"
    part = done.with_name(done.name + ".crdownload")
    part.write_bytes(f"made-up receipt {number}\n".encode() * 40)
    part.rename(done)
    return done


def label_as_tryout(downloads: Path) -> None:
    """Tell this copy apart from the installed one, and stand in for the browser.

    A browser saves to the real Downloads, which this copy doesn't watch.
    """
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QPushButton

    from download_sorter.ui import tray_app
    from download_sorter.ui.settings_tab import SettingsTab

    class TryoutTray(tray_app.QSystemTrayIcon):
        def setToolTip(self, text: str) -> None:  # noqa: N802 - Qt's name
            super().setToolTip(f"TRY-OUT of {text}")

    class TryoutWindow(tray_app.MainWindow):
        def __init__(self, *args: object, **kwargs: object) -> None:
            super().__init__(*args, **kwargs)
            self.setWindowTitle("TRY-OUT of Download Sorter 5")
            SettingsTab.startup_problem = "This is a try-out, so that only works in your installed Download Sorter."
            page = self.folders_tab.page_first
            self.btn_pretend = QPushButton("Pretend to download a file", page.file_row.parentWidget())
            self.btn_pretend.setObjectName("Primary")
            self.btn_pretend.clicked.connect(lambda: pretend_download(downloads))
            card = page.file_row.parentWidget().layout()
            card.addWidget(self.btn_pretend)
            card.setAlignment(self.btn_pretend, Qt.AlignmentFlag.AlignLeft)
            after, first = page._after, page.show_first_download

            def _after(**kw: object) -> None:
                after(**kw)
                if not page.record:
                    page.card_body.setText(
                        "This is a try-out, so your browser's downloads don't come here. Press the button instead: "
                        "a made-up receipt arrives, and I sort it a few seconds later."
                    )

            def _first(record: dict, folder: str) -> None:
                self.btn_pretend.hide()
                first(record, folder)

            page._after, page.show_first_download = _after, _first

    tray_app.QSystemTrayIcon = TryoutTray
    tray_app.MainWindow = TryoutWindow


def close_running_try() -> None:
    """Close a try-out that is still open. Never the installed app: it has another name."""
    from download_sorter.ipc import send_ipc_command

    if send_ipc_command("quit", server_name=IPC_NAME) is None:
        return
    for _ in range(40):
        time.sleep(0.25)
        if send_ipc_command("ping", server_name=IPC_NAME, timeout_ms=200) is None:
            break
    time.sleep(1.0)  # its files close a moment after it stops answering


def main() -> int:
    parser = argparse.ArgumentParser(description="Try the app as a new install, beside the real one.")
    parser.add_argument("folder", type=Path)
    parser.add_argument("--fresh", action="store_true", help="start over; the last try is kept under another name")
    args = parser.parse_args()
    folder = args.folder.resolve()

    from download_sorter.config import Config, save_config
    from download_sorter.paths import AppPaths

    real = AppPaths.default().data_dir.resolve()
    if folder == real or real in folder.parents or folder in real.parents:
        raise SystemExit("Pick a folder away from the installed app's settings.")
    if args.fresh:
        close_running_try()
    downloads, settings = prepare(folder, fresh=args.fresh)
    keep_apart(folder)
    paths = AppPaths(data_dir=settings, downloads_dir=downloads)
    if not paths.config_file.exists():
        # The Open/Upload helper and its keys belong to the installed copy.
        save_config(dataclasses.replace(Config.new_install(), quick_switcher_enabled=False), paths)

    from download_sorter.ui.tray_app import run_app

    label_as_tryout(downloads)
    os.chdir(folder)
    return run_app(paths, ipc_name=IPC_NAME)


if __name__ == "__main__":
    raise SystemExit(main())
