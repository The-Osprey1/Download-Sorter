"""Undo puts a file back for good: Auto-Sort must not move it away again."""

from __future__ import annotations

from collections.abc import Callable
import os
from pathlib import Path
import time

import pytest

from download_sorter.config import Config, save_config
from download_sorter.paths import AppPaths
from download_sorter.service import SorterService


def _wait_for(check: Callable[[], bool], seconds: float = 10.0) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.05)
    return check()


@pytest.fixture
def running(app_paths: AppPaths):  # noqa: ANN201
    cfg = Config.with_starter_defaults()
    cfg.settle_seconds = 0.0
    cfg.tutorial_completed = True
    cfg.quick_switcher_enabled = False
    save_config(cfg, app_paths)
    svc = SorterService(app_paths)
    svc.start()
    yield svc
    svc.stop(timeout=3.0)


def _sort_then_undo(svc: SorterService, dl: Path, name: str = "water bill.pdf") -> tuple[Path, Path]:
    top, filed = dl / name, dl / "Documents" / "PDF" / name
    top.write_bytes(b"%PDF-1.4 first")
    assert _wait_for(lambda: filed.exists() and not top.exists())
    # The file reaches its folder a moment before its move is marked finished in
    # history; Undo only sees finished moves, so wait for that too.
    assert _wait_for(lambda: bool(svc.db.get_batch_moves()))
    assert svc.undo_last_batch()["restored"] == 1
    return top, filed


def test_auto_sort_leaves_an_undone_file_alone(running: SorterService, app_paths: AppPaths) -> None:
    top, filed = _sort_then_undo(running, app_paths.downloads_dir)
    time.sleep(2.5)
    assert top.exists()
    assert not filed.exists()


def test_editing_an_undone_file_does_not_send_it_away(running: SorterService, app_paths: AppPaths) -> None:
    top, filed = _sort_then_undo(running, app_paths.downloads_dir)
    with top.open("ab") as fh:
        fh.write(b" and a note")
    time.sleep(2.5)
    assert top.exists()
    assert not filed.exists()


def test_undone_file_stays_after_a_restart_and_tidy_still_moves_it(
    running: SorterService, app_paths: AppPaths
) -> None:
    top, filed = _sort_then_undo(running, app_paths.downloads_dir)
    running.stop(timeout=3.0)
    again = SorterService(app_paths)
    again.start()
    try:
        time.sleep(2.5)
        assert top.exists()
        assert not filed.exists()
        assert len(again.scan_top_level_now()["moved"]) == 1
        assert filed.exists()
    finally:
        again.stop(timeout=3.0)


@pytest.mark.windows_only("Linux reuses a deleted file's number at once; NTFS file ids do not")
def test_a_new_download_with_the_undone_name_is_sorted(
    running: SorterService, app_paths: AppPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    from download_sorter import db

    monkeypatch.setattr(db, "_birth_ns", lambda _st: 1234)  # Windows reuses it for a name freed seconds ago
    dl = app_paths.downloads_dir
    top, filed = _sort_then_undo(running, dl)
    top.unlink()
    part = dl / "new.crdownload"
    part.write_bytes(b"%PDF-1.4 a different bill")
    os.rename(part, top)
    assert _wait_for(lambda: filed.exists() and not top.exists())


def test_a_file_put_back_under_a_restored_name_stays(running: SorterService, app_paths: AppPaths) -> None:
    dl = app_paths.downloads_dir
    top, filed = _sort_then_undo(running, dl)
    # The first one stays in Downloads, so the next undo has to use "(Restored)".
    second = running.scan_top_level_now()
    assert len(second["moved"]) == 1
    running.config.paused = True
    top.write_bytes(b"%PDF-1.4 a newer one with the same name")
    assert running.undo_last_batch()["restored"] == 1
    running.config.paused = False
    restored = dl / "water bill (Restored).pdf"
    assert restored.exists()
    running._enqueue(restored)
    time.sleep(2.5)
    assert restored.exists()
