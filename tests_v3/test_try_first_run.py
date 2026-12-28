"""The tryout copy: made-up files, its own settings, nothing outside its folder."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

_SPEC = importlib.util.spec_from_file_location(
    "try_first_run", Path(__file__).resolve().parents[1] / "tools" / "try_first_run.py"
)
assert _SPEC is not None and _SPEC.loader is not None
tryout = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(tryout)


def test_a_fresh_try_keeps_the_last_one(tmp_path: Path) -> None:
    folder = tmp_path / "try"
    downloads, settings = tryout.prepare(folder)
    assert {p.name for p in downloads.iterdir() if p.is_file()} == set(tryout.SAMPLES)
    (downloads / "mine.txt").write_text("mine")
    (settings / "config.json").write_text("{}")
    tryout.prepare(folder)
    assert (downloads / "mine.txt").is_file(), "opening it again keeps the try going"
    tryout.prepare(folder, fresh=True)
    assert not (downloads / "mine.txt").exists() and not (settings / "config.json").exists()
    assert [p.read_text() for p in folder.glob("earlier try */Downloads/mine.txt")] == ["mine"]


def test_a_folder_with_other_files_is_refused(tmp_path: Path) -> None:
    (tmp_path / "something.pdf").write_text("real")
    with pytest.raises(SystemExit):
        tryout.prepare(tmp_path)
    assert [p.name for p in tmp_path.iterdir()] == ["something.pdf"]


def test_the_tryout_says_so_and_can_pretend_a_download(v3_qapp, app_paths, monkeypatch) -> None:  # noqa: ANN001
    from download_sorter.config import Config, save_config
    from download_sorter.service import SorterService
    from download_sorter.ui import tray_app

    monkeypatch.setattr(tray_app, "MainWindow", tray_app.MainWindow)  # put back after the test
    monkeypatch.setattr(tray_app, "QSystemTrayIcon", tray_app.QSystemTrayIcon)
    save_config(Config.with_starter_defaults(), app_paths)
    dl = app_paths.downloads_dir
    tryout.label_as_tryout(dl)
    win = tray_app.MainWindow(SorterService(app_paths))
    win.refresh_all()
    assert "TRY-OUT" in win.windowTitle()
    page = win.folders_tab.page_first
    page.wait_for_download(set())
    win.folders_tab.show_first_left(0)
    assert "try-out" in page.card_body.text() and not win.btn_pretend.isHidden()
    win.btn_pretend.click()
    assert (dl / "receipt-1.pdf").is_file()
    moved = win.service.scan_top_level_now(settle_seconds=0.0, automatic=True)["moved"]
    win._on_background_moves_received("b", moved)
    assert page.card_title.text() == "receipt-1.pdf went to Documents" and win.btn_pretend.isHidden()
    win.close()
