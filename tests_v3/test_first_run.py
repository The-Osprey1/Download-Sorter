"""The first run: nothing already in Downloads moves until the person agrees."""

from __future__ import annotations

from pathlib import Path
import time

import pytest
from PySide6.QtWidgets import QLabel, QPushButton

from download_sorter.config import Config, save_config
from download_sorter.fixes import PlanItem
from download_sorter.paths import AppPaths
from download_sorter.service import SorterService
from download_sorter.ui import welcome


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


@pytest.mark.parametrize("answer", ["move", "leave", "close"])
def test_nothing_moves_until_the_welcome_is_answered(
    v3_qapp, app_paths: AppPaths, monkeypatch: pytest.MonkeyPatch, answer: str  # noqa: ANN001
) -> None:
    from download_sorter.ui.main_window import MainWindow

    svc, dl = _new_install(app_paths)
    old = dl / "already-here.pdf"
    old.write_bytes(b"was in Downloads before the app")
    while_open: list[tuple[bool, bool]] = []

    def answer_welcome(sheet) -> int:  # noqa: ANN001
        time.sleep(1.0)  # the person reads the page; the sorting thread runs meanwhile
        while_open.append((old.is_file(), svc._first_run_pending()))
        {"move": sheet.primary.click, "leave": sheet.secondary.click, "close": sheet.reject}[answer]()
        return 1

    monkeypatch.setattr(welcome.WelcomeSheet, "exec", answer_welcome)
    win = MainWindow(svc)
    svc.start()
    try:
        win.open_first_run_setup()
        assert _wait_for(lambda: not svc._first_run_pending(), v3_qapp)
        assert while_open == [(True, True)], "a file moved, or sorting started, with the welcome open"

        new = dl / "new-download.pdf"
        new.write_bytes(b"finished after the welcome")
        assert _wait_for(lambda: not new.exists(), v3_qapp), "new downloads must be sorted now"
        assert old.is_file() == (answer != "move"), "a file that was there moved without being asked"
    finally:
        svc.stop(timeout=2.0)
        win.close()


def _item(name: str, dest: str) -> PlanItem:
    return PlanItem(path=f"C:/D/{name}", filename=name, dest=dest)


def _sheet(names_to: dict[str, str], **kw):  # noqa: ANN003, ANN202
    plan = welcome.SetupPlan(items=[_item(n, d) for n, d in names_to.items()], **kw)
    return welcome.WelcomeSheet("C:/D", plan)


def test_the_summary_counts_top_folders_most_files_first() -> None:
    lines = welcome.folder_summary(
        [
            _item("song.mp3", "Music"),
            _item("bill.pdf", "Documents\\PDF"),
            _item("cv.docx", "Documents\\Career"),
            _item("notes.txt", "documents"),
        ]
    )
    assert [(x.name, x.count, x.examples) for x in lines] == [
        ("Documents", 3, ("bill.pdf", "cv.docx")),
        ("Music", 1, ("song.mp3",)),
    ]


@pytest.mark.parametrize(
    ("count", "button", "answer"),
    [(18, "Move my 18 files", "move"), (1, "Move my 1 file", "move"), (0, "Start sorting", "leave")],
)
def test_the_main_button_says_what_it_does(v3_qapp, count: int, button: str, answer: str) -> None:  # noqa: ANN001
    sheet = _sheet({f"{i}.pdf": "Documents" for i in range(count)})
    assert sheet.primary.text() == button
    assert sheet.review.isHidden() == sheet.secondary.isHidden() == (count == 0)
    assert sheet.answer == "leave"  # closing the window decides nothing for them
    sheet.primary.click()
    assert sheet.answer == answer


def test_thousands_of_files_in_many_folders_still_fit(v3_qapp) -> None:  # noqa: ANN001
    sheet = _sheet(
        {f"a-very-long-file-name-that-goes-on-and-on-{i}.pdf": f"Folder {i % 40}" for i in range(4000)},
        existing=[f"Mine {i}" for i in range(60)],
        staying=12,
    )
    sheet.show()
    v3_qapp.processEvents()
    texts = [label.text() for label in sheet.findChildren(QLabel)]
    assert "and 3200 files in 32 more folders" in texts
    assert "Your 60 folders stay, with everything in them." in texts
    assert "12 more files stay in Downloads for now." in texts
    assert sheet.minimumSizeHint().height() <= 640 and sheet.minimumSizeHint().width() <= 900
    for btn in sheet.findChildren(QPushButton):
        assert btn.isHidden() or btn.width() >= btn.sizeHint().width() - 1, btn.text()
    sheet.close()


def test_a_different_folder_shows_that_folders_files(v3_qapp) -> None:  # noqa: ANN001
    waiting: list = []
    sheet = welcome.WelcomeSheet(
        "C:/D",
        welcome.SetupPlan(items=[_item("a.pdf", "Documents")]),
        change_folder=lambda: "E:/Other",
        look_again=waiting.append,
    )
    sheet.change.click()
    assert not sheet.primary.isEnabled(), "the old folder's files must not be agreed to for the new one"
    waiting[0](welcome.SetupPlan(items=[_item("b.mp3", "Music"), _item("c.mp3", "Music")]))
    assert sheet.primary.isEnabled() and sheet.primary.text() == "Move my 2 files"
    assert [x.name for x in sheet.lines] == ["Music"]
    assert "E:/Other" in sheet.lbl_folder.text()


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
