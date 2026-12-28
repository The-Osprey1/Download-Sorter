"""The page after the welcome: what happened to the files, and the first download."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from download_sorter.config import Config, save_config
from download_sorter.paths import AppPaths
from download_sorter.service import SorterService
from download_sorter.ui import welcome
from download_sorter.ui.folders.first_steps import FirstStepsPage, why_text
from download_sorter.ui.folders.folders_tab import PAGE_FIRST

FILES = {"bill.pdf": "Documents", "beach.jpg": "Images", "song.mp3": "Audio"}


@pytest.fixture
def first_run(v3_qapp, app_paths: AppPaths, monkeypatch: pytest.MonkeyPatch):  # noqa: ANN001, ANN201
    """A new install with three loose files and a folder of the person's own. Call it with an answer."""
    from download_sorter.ui.main_window import MainWindow

    cfg = Config.with_starter_defaults()
    cfg.tutorial_completed = False
    cfg.settle_seconds = 0.0
    save_config(cfg, app_paths)
    dl = app_paths.downloads_dir
    assert dl is not None
    (dl / "Taxes").mkdir()
    (dl / "Taxes" / "2025.txt").write_text("mine")
    for name in FILES:
        (dl / name).write_bytes(name.encode() * 20)
    svc = SorterService(app_paths)
    win = MainWindow(svc)

    def run(answer: str) -> tuple[MainWindow, Path]:
        def _exec(sheet) -> int:  # noqa: ANN001
            sheet._finish(answer)
            return 1

        monkeypatch.setattr(welcome.WelcomeSheet, "exec", _exec)
        win.open_first_run_setup()
        v3_qapp.processEvents()
        return win, dl

    yield run
    win.close()
    svc.stop(timeout=1.0)


def _names(folder: Path) -> set[str]:
    return {p.name for p in folder.iterdir() if p.is_file()}


def test_move_says_what_really_moved_and_puts_it_all_back(first_run) -> None:  # noqa: ANN001
    win, dl = first_run("move")
    page = win.folders_tab.page_first
    assert win.folders_tab._page == PAGE_FIRST
    assert page.title.text() == "Done. 3 files are in 3 folders."
    assert not _names(dl) & set(FILES)
    assert (dl / "Taxes" / "2025.txt").is_file()

    # A later move is not part of "them all".
    (dl / "later.pdf").write_bytes(b"later")
    assert len(win.service.tidy_planned({str(dl / "later.pdf"): "Documents"})["moved"]) == 1
    page.btn_back.click()
    assert page.title.text() == "3 files are back in Downloads."
    assert set(FILES) <= _names(dl) and "later.pdf" not in _names(dl)
    assert page.btn_back.isHidden() and not page.btn_show.isHidden()


def test_put_back_says_what_it_could_not_put_back(first_run) -> None:  # noqa: ANN001
    win, _dl = first_run("move")
    gone = next(m for m in win.service.db.list_active_moves(limit=10) if m["filename"] == "song.mp3")
    Path(gone["dest_path"]).unlink()  # the person deleted it meanwhile
    page = win.folders_tab.page_first
    page.btn_back.click()
    assert page.title.text() == "2 files are back in Downloads."
    assert "1 no longer exist" in page.body.text()


def test_files_that_could_not_go_back_yet_keep_the_button(v3_qapp) -> None:  # noqa: ANN001
    page = FirstStepsPage()
    page.show_moved(3, 2, "b1")
    page.show_put_back(2, "1 still open in another app (a.pdf).", more=True)
    asked: list[str] = []
    page.put_back.connect(asked.append)
    page.btn_back.click()
    assert asked == ["b1"]


def test_leave_moves_nothing_and_says_so(first_run) -> None:  # noqa: ANN001
    win, dl = first_run("leave")
    page = win.folders_tab.page_first
    assert set(FILES) <= _names(dl)
    assert page.title.text() == "You're set. Your 3 files stay where they are."
    assert page.btn_back.isHidden() and not page.btn_show.isHidden()


@pytest.mark.parametrize("agree", [True, False])
def test_review_moves_only_after_yes(first_run, monkeypatch, agree: bool) -> None:  # noqa: ANN001
    from download_sorter.ui.folders import folders_tab

    result = folders_tab.QDialog.DialogCode.Accepted if agree else folders_tab.QDialog.DialogCode.Rejected
    monkeypatch.setattr(folders_tab.TidyReviewDialog, "exec", lambda self: result)
    win, dl = first_run("review")
    assert bool(_names(dl) & set(FILES)) != agree
    want = "Done. 3 files are in 3 folders." if agree else "You're set. Your 3 files stay where they are."
    assert win.folders_tab.page_first.title.text() == want


@pytest.mark.parametrize(
    ("folders", "jpg", "pdf"),
    [
        (["Pictures"], "Pictures", "Documents"),
        (["Photos", "Pictures"], "Pictures", "Documents"),
        (["Photos"], "Photos", "Documents"),
        (["Images", "Pictures"], "Images", "Documents"),
        (["Taxes 2026", "Trip"], "Images", "Documents"),
        (["Docs"], "Images", "Docs"),
    ],
)
def test_the_welcome_uses_a_folder_only_when_its_name_says_the_kind(
    v3_qapp, app_paths: AppPaths, folders: list[str], jpg: str, pdf: str  # noqa: ANN001
) -> None:
    from download_sorter.ui.main_window import MainWindow

    save_config(Config.with_starter_defaults(), app_paths)
    dl = app_paths.downloads_dir
    assert dl is not None
    for folder in folders:
        (dl / folder).mkdir()
        for i in range(6):  # what is inside must not decide it
            (dl / folder / f"{i}.pdf").write_bytes(b"p%d" % i)
            (dl / folder / f"{i}.jpg").write_bytes(b"j%d" % i)
    (dl / "new.jpg").write_bytes(b"new")
    (dl / "new.pdf").write_bytes(b"new")
    win = MainWindow(SorterService(app_paths))
    plan = win.folders_tab._setup_state(win.service.config)["plan"]
    assert {i.filename: i.dest.split("\\")[0] for i in plan.items} == {"new.jpg": jpg, "new.pdf": pdf}
    assert plan.existing == folders
    win.close()


def test_a_folder_called_archive_is_for_old_things_not_zip_files() -> None:
    from download_sorter import folder_designer as fd

    cfg = fd.use_kind_folders(Config.with_starter_defaults(), ["Archive"])
    assert cfg.to_dict() == Config.with_starter_defaults().to_dict()


def test_after_the_welcome_new_pictures_go_to_the_persons_pictures_folder(first_run, app_paths) -> None:  # noqa: ANN001
    assert app_paths.downloads_dir is not None
    (app_paths.downloads_dir / "Pictures").mkdir()
    win, dl = first_run("leave")
    _download(win, dl, "cat.png")
    assert win.folders_tab.page_first.card_title.text() == "cat.png went to Pictures"
    assert not (dl / "Images").exists()


def _download(win, dl: Path, name: str = "receipt.pdf") -> list[dict]:  # noqa: ANN001
    (dl / name).write_bytes(b"new download " + name.encode())
    moved = win.service.scan_top_level_now(settle_seconds=0.0, automatic=True)["moved"]
    win._on_background_moves_received("b", moved)
    return moved


def test_the_first_download_is_shown_and_can_be_undone(first_run) -> None:  # noqa: ANN001
    win, dl = first_run("leave")
    page = win.folders_tab.page_first
    assert len(_download(win, dl)) == 1, "only the new file may move"
    assert page.title.text() == "That's it, it's working."
    assert page.card_title.text() == "receipt.pdf went to Documents"
    assert page.card_body.text() == "Because it's a .pdf file."

    page.btn_undo.click()
    assert (dl / "receipt.pdf").is_file()
    assert page.card_title.text() == "receipt.pdf is back in Downloads"
    assert win.service.scan_top_level_now(settle_seconds=0.0, automatic=True)["moved"] == []
    assert (dl / "receipt.pdf").is_file(), "it must stay after Undo"


def test_another_folder_for_the_first_download(first_run) -> None:  # noqa: ANN001
    win, dl = first_run("leave")
    page = win.folders_tab.page_first
    _download(win, dl)
    win._on_refile([Path(page.record["dest_path"])], "Taxes", "Documents")
    assert (dl / "Taxes" / "receipt.pdf").is_file()
    assert page.card_title.text() == "receipt.pdf is in Taxes now"


def test_a_duplicate_or_an_old_file_is_not_the_first_download(v3_qapp) -> None:  # noqa: ANN001
    page = FirstStepsPage()
    old = os.path.join("D", "Old.pdf")
    page.wait_for_download({old})
    page.show_left(1)
    assert not page.is_first_download({"src_path": old.lower(), "automatic": True})
    assert not page.is_first_download({"src_path": "D/new.pdf", "automatic": True, "is_duplicate": 1})
    assert page.is_first_download({"src_path": "D/new.pdf", "automatic": True})
    assert not page.is_first_download({"src_path": "D/new.pdf"}), "Tidy or Move to… moved it"


def test_the_first_download_never_pulls_the_person_back(first_run) -> None:  # noqa: ANN001
    win, dl = first_run("leave")
    win.folders_tab.select_path("Taxes")
    _download(win, dl)
    assert win.folders_tab.selected_path() == "Taxes"


def test_got_it_opens_a_folder_and_the_page_never_returns(first_run) -> None:  # noqa: ANN001
    win, dl = first_run("leave")
    page = win.folders_tab.page_first
    page.btn_done.click()
    assert win.folders_tab.selected_path()
    _download(win, dl)
    assert not page.record and win.folders_tab._page != PAGE_FIRST
    assert not win.service._first_run_pending()


def test_a_move_by_hand_is_not_the_first_download(first_run) -> None:  # noqa: ANN001
    win, dl = first_run("move")
    page = win.folders_tab.page_first
    win.service.on_moves_completed = win.moves_received.emit
    bill = next(m for m in win.service.db.list_active_moves(limit=10) if m["filename"] == "bill.pdf")
    win._on_refile([Path(bill["dest_path"])], "Taxes")
    assert (dl / "Taxes" / "bill.pdf").is_file()
    assert not page.record and page.waiting
    assert not page.btn_back.isHidden(), "the first move can still be undone"


def test_put_back_that_windows_refused_does_not_say_all_is_well(first_run, monkeypatch) -> None:  # noqa: ANN001
    win, _dl = first_run("move")
    monkeypatch.setattr(
        win.service, "undo_batch_id", lambda _b, on_progress=None: {"restored": 0, "skipped": 3, "remaining": 3}
    )
    page = win.folders_tab.page_first
    page.btn_back.click()
    assert page.title.text() == "Nothing could be put back yet."
    assert "Try again" in page.body.text()
    assert not page.btn_back.isHidden() and page.btn_back.isEnabled() and page.batch_id


def test_undo_of_a_file_already_put_back_elsewhere(first_run) -> None:  # noqa: ANN001
    win, dl = first_run("leave")
    page = win.folders_tab.page_first
    _download(win, dl)
    win.service.undo_single_move(page.record["id"])
    page.btn_undo.click()
    assert page.card_title.text() == "receipt.pdf was already put back or moved"


def test_desktop_ini_is_not_counted(first_run, monkeypatch) -> None:  # noqa: ANN001
    from download_sorter.ui.folders import folders_tab

    win, dl = first_run("leave")
    (dl / "desktop.ini").write_text("[x]")
    win.folders_tab.scan_disk()
    monkeypatch.setattr(folders_tab.TidyReviewDialog, "exec", lambda self: folders_tab.QDialog.DialogCode.Rejected)
    win.folders_tab.page_first.btn_show.click()
    assert win.folders_tab.page_first.title.text() == "You're set. Your 3 files stay where they are."


def test_counts_are_dropped_when_tidy_moves_the_files(first_run) -> None:  # noqa: ANN001
    win, dl = first_run("leave")
    win._on_tidy_plan({str(dl / "bill.pdf"): "Documents"})
    assert win.folders_tab.page_first.title.text() == "You're set."


def test_an_upgraded_copy_never_sees_the_page(v3_qapp, app_paths: AppPaths) -> None:  # noqa: ANN001
    from download_sorter.ui.main_window import MainWindow

    save_config(Config.with_starter_defaults(), app_paths)
    win = MainWindow(SorterService(app_paths))
    assert not win.folders_tab.page_first.active and win.folders_tab._page != PAGE_FIRST
    win.close()


@pytest.mark.parametrize("size", [(900, 560), (1100, 760)])
@pytest.mark.parametrize("state", ["moved", "left", "download"])
def test_no_button_is_cut_off(first_run, v3_qapp, size, state: str) -> None:  # noqa: ANN001
    win, dl = first_run("move" if state == "moved" else "leave")
    if state == "download":
        _download(win, dl, "a-really-long-file-name-that-somebody-downloaded-from-the-internet-today-(final).pdf")
    win.show()
    win.resize(*size)
    v3_qapp.processEvents()
    page = win.folders_tab.page_first
    from PySide6.QtWidgets import QPushButton

    for btn in page.findChildren(QPushButton):
        if btn.isVisible():
            assert btn.width() >= btn.sizeHint().width() - 1, btn.text()
            right = btn.mapTo(page, btn.rect().topRight()).x()
            assert right <= page.width(), btn.text()


@pytest.mark.parametrize(
    ("record", "why"),
    [
        ({"filename": "a.pdf", "reason": "File type (.pdf -> Documents)"}, "Because it's a .pdf file."),
        ({"filename": "a.pdf", "reason": "x", "matched_rule": "Project: Boat"}, "Because its name fits your project Boat."),
        ({"filename": "a.pdf", "reason": "x", "matched_rule": "Taxes"}, "Because of the rule “Taxes”."),
        ({"filename": "a.pdf"}, ""),
    ],
)
def test_the_reason_is_a_plain_sentence(record: dict, why: str) -> None:
    assert why_text(record) == why
