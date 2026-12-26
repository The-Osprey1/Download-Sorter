"""The first run: nothing already in Downloads moves until the person agrees."""

from __future__ import annotations

from pathlib import Path
import time

import pytest

from download_sorter.config import Config, save_config
from download_sorter.paths import AppPaths
from download_sorter.service import SorterService


def _wait_for(condition, qapp=None, timeout: float = 30.0) -> bool:  # noqa: ANN001
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if qapp is not None:
            qapp.processEvents()
        if condition():
            return True
        time.sleep(0.02)
    return False


def _new_install(app_paths: AppPaths) -> tuple[SorterService, Path]:
    cfg = Config.with_starter_defaults()
    cfg.tutorial_completed = False
    cfg.settle_seconds = 0.05
    save_config(cfg, app_paths)
    assert app_paths.downloads_dir is not None
    return SorterService(app_paths), app_paths.downloads_dir


@pytest.mark.parametrize("answer", ["set it up", "choose myself", "close"])
def test_files_already_in_downloads_stay_put_through_the_welcome(
    v3_qapp, app_paths: AppPaths, monkeypatch: pytest.MonkeyPatch, answer: str  # noqa: ANN001
) -> None:
    from download_sorter.ui import welcome
    from download_sorter.ui.main_window import MainWindow

    svc, dl = _new_install(app_paths)
    old = dl / "already-here.pdf"
    old.write_bytes(b"was in Downloads before the app")
    reviewed: list[bool] = []
    while_open: list[tuple[bool, bool]] = []

    def answer_welcome(sheet) -> int:  # noqa: ANN001
        time.sleep(1.0)  # the person reads the first page; the sorting thread runs meanwhile
        while_open.append((old.is_file(), svc._first_run_pending()))
        if answer == "set it up":
            sheet._next()
            sheet._next()
        elif answer == "choose myself":
            sheet._choose_myself()
        else:
            sheet.reject()
        return 1

    monkeypatch.setattr(welcome.WelcomeSheet, "exec", answer_welcome)
    win = MainWindow(svc)
    monkeypatch.setattr(win.folders_tab, "_tidy_after_setup", lambda tries=0: reviewed.append(True))
    svc.start()
    try:
        win.open_first_run_setup()
        assert _wait_for(lambda: not svc._first_run_pending(), v3_qapp)
        assert while_open == [(True, True)], "a file moved, or sorting started, with the welcome open"

        new = dl / "new-download.pdf"
        new.write_bytes(b"finished after the welcome")
        assert _wait_for(lambda: not new.exists(), v3_qapp), "new downloads must be sorted now"
        assert old.is_file(), "a file that was there before the app moved without being asked"
        assert reviewed == ([True] if answer == "set it up" else [])
    finally:
        svc.stop(timeout=2.0)
        win.close()


def test_files_left_by_the_welcome_stay_after_a_restart_and_move_with_tidy(app_paths: AppPaths) -> None:
    svc, dl = _new_install(app_paths)
    old = dl / "already-here.pdf"
    old.write_bytes(b"was in Downloads before the app")
    assert svc.leave_loose_files() == 1

    # What the background loop does each time the app starts.
    again = SorterService(app_paths)
    assert again.scan_top_level_now(settle_seconds=0.0, automatic=True)["moved"] == []
    assert old.is_file()

    again.config.settle_seconds = 0.0  # the test's file is brand new; a real one is not
    res = again.tidy_planned({str(old): "Documents"})
    assert len(res["moved"]) == 1
    assert (dl / "Documents" / "already-here.pdf").is_file()


def test_a_new_file_with_an_old_name_is_sorted(app_paths: AppPaths) -> None:
    svc, dl = _new_install(app_paths)
    old = dl / "report.pdf"
    old.write_bytes(b"old")
    svc.leave_loose_files()
    kept = old.rename(dl / "kept-elsewhere.tmpkeep")  # keeps the old file's id in use
    (dl / "report.pdf").write_bytes(b"a different, newer download")

    svc.scan_top_level_now(settle_seconds=0.0, automatic=True)
    assert not (dl / "report.pdf").exists()
    assert kept.name
