"""The folder page: recently sorted files beside a panel with what goes here and the folders inside."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
import time

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMenu

from download_sorter import folder_designer as fd
from download_sorter.config import Config, Project, save_config
from download_sorter.paths import AppPaths
from download_sorter.service import SorterService
from download_sorter.ui.folders import folders_tab as ft
from download_sorter.ui.folders.page_parts import (
    FILES_SHOWN,
    FILES_SHOWN_STACKED,
    RecentFile,
    RecentList,
    went_to,
    when_text,
)


def _move(path: Path, when: float) -> dict:
    return {"dest_path": str(path), "moved_at": when}


def _until(qapp, check, seconds: float = 10.0) -> bool:  # noqa: ANN001
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        qapp.processEvents()
        if check():
            return True
        time.sleep(0.01)
    return False


@pytest.fixture
def window(app_paths: AppPaths, v3_qapp):  # noqa: ANN001, ANN201
    from download_sorter.ui.main_window import MainWindow

    cfg = Config.with_starter_defaults()
    cfg.tutorial_completed = True
    cfg.settle_seconds = 0.0
    cfg.projects = [Project(name="Desk Lamp", keywords=["lamp"], folder="Projects\\Desk Lamp")]
    save_config(cfg, app_paths)
    root = app_paths.downloads_dir
    for rel in ("Documents/PDF", "Documents/Old", "Projects/Desk Lamp/Images"):
        (root / rel).mkdir(parents=True)
    (root / "Documents" / "Old" / "a.txt").write_bytes(b"x")
    (root / "Documents" / "Old" / "b.txt").write_bytes(b"x")
    svc = SorterService(app_paths)
    now = time.time()
    for i, rel in enumerate(["Documents/PDF/bill.pdf", "Documents/notes.txt", "Projects/Desk Lamp/Images/lamp.png"]):
        (root / rel).write_bytes(b"x")
        svc.db.record_move(
            batch_id=f"b{i}", filename=Path(rel).name, src_path=str(root / Path(rel).name), dest_path=str(root / rel),
            reason="", matched_rule="", match_type="type", moved_at=now - i * 60,
        )  # fmt: skip
    win = MainWindow(svc)
    win.resize(1400, 900)
    win.show()
    win.folders_tab.scan_disk()
    assert _until(v3_qapp, lambda: win.folders_tab.recent_files("Documents"))
    yield win
    win.close()
    svc.stop(timeout=1.0)


def test_only_files_still_in_place_are_listed_newest_first_and_once(tmp_path: Path) -> None:
    root = tmp_path / "Downloads"
    (root / "Documents" / "PDF").mkdir(parents=True)
    bill, notes, gone = root / "Documents" / "PDF" / "bill.pdf", root / "Documents" / "notes.txt", root / "Documents" / "gone.txt"
    outside = tmp_path / "elsewhere.pdf"
    for p in (bill, notes, outside, root / "loose.txt"):
        p.write_bytes(b"x")
    moves = [_move(p, w) for p, w in ((bill, 50), (gone, 40), (notes, 30), (bill, 20), (outside, 10), (root / "loose.txt", 5))]
    moves.append({"dest_path": "", "moved_at": 1})
    moves.append(_move(root / "Documents", 1))  # a folder move is not a file

    found = ft.recent_by_folder(moves, root)

    assert [(f.name, f.folder, f.when) for f in found["documents"]] == [
        ("bill.pdf", "Documents\\PDF", 50.0), ("notes.txt", "Documents", 30.0)]  # fmt: skip
    assert [f.name for f in found["documents\\pdf"]] == ["bill.pdf"]
    assert set(found) == {"documents", "documents\\pdf"}


def test_a_row_says_where_the_file_went_and_when() -> None:
    assert went_to("3D Models", "3d models") == "This folder"
    assert went_to("3D Models\\CNC\\Coins", "3D Models") == "CNC › Coins"
    assert went_to("3D Models Old\\CNC", "3D Models") == "3D Models Old › CNC"
    now = dt.datetime(2026, 12, 31, 21, 30).timestamp()
    assert when_text(dt.datetime(2026, 12, 31, 21, 14).timestamp(), now) == "Today, 9:14 PM"
    assert when_text(dt.datetime(2026, 12, 27, 9, 0).timestamp(), now) == "Sunday"
    assert when_text(dt.datetime(2026, 12, 1, 9, 0).timestamp(), now) == "Dec 1"
    assert when_text(0) == ""


def test_the_page_shows_files_folders_and_counts(window, v3_qapp) -> None:  # noqa: ANN001
    tab = window.folders_tab
    tab.select_path("Documents")
    v3_qapp.processEvents()
    page = tab.page_folder
    assert page.recent.shown_names() == ["bill.pdf", "notes.txt"]
    assert not page.recent.col_folder.isHidden()
    assert page.crumb.isHidden()
    counts = tab.files_per_folder("Documents")
    assert counts["documents\\pdf"] == 1 and counts["documents\\old"] == 2
    assert page.summary.text().startswith("1 file here and 3 more in ")

    tab.select_path("Documents\\PDF")
    v3_qapp.processEvents()
    assert page.recent.shown_names() == ["bill.pdf"]
    assert page.recent.col_folder.isHidden(), "every file is in this folder, so the column says nothing"
    assert page.crumb.text() == "Downloads › Documents" and not page.crumb.isHidden()


def test_a_row_can_be_shown_and_moved_from_the_keyboard(window, v3_qapp, monkeypatch) -> None:  # noqa: ANN001
    tab = window.folders_tab
    tab.select_path("Documents")
    v3_qapp.processEvents()
    shown: list[str] = []
    monkeypatch.setattr(tab, "_show_sorted", shown.append)
    row = tab.page_folder.recent.row_widgets()[0]
    assert row.actions.isHidden() and row.focusPolicy() == Qt.FocusPolicy.TabFocus
    assert row.accessibleName().startswith("bill.pdf, went to PDF, Today")
    QTest.keyClick(row, Qt.Key.Key_Return)
    assert shown == [row.file.path]

    asked: list[tuple] = []
    monkeypatch.setattr(ft, "folder_menu", lambda parent, folders, now, pick: _Picker(parent, now, pick, "Images"))
    monkeypatch.setattr(window, "_on_refile", lambda *a: asked.append(a))
    tab.refile_requested.disconnect()
    tab.refile_requested.connect(lambda *a: asked.append(a))
    row.btn_move.click()
    assert asked == [([Path(row.file.path)], "Images", "Documents\\PDF")]


class _Picker(QMenu):
    """Stands in for the folder list: picks a folder as soon as it opens."""

    def __init__(self, parent, now, pick, choice) -> None:  # noqa: ANN001
        super().__init__(parent)
        self.pick, self.choice = pick, choice

    def exec(self, *_a) -> None:  # noqa: ANN002
        self.pick(self.choice)


def test_a_file_deleted_since_the_last_look_says_so(window, v3_qapp, monkeypatch) -> None:  # noqa: ANN001
    tab = window.folders_tab
    said: list[str] = []
    tab.notice.connect(lambda text, _undo: said.append(text))
    monkeypatch.setattr(tab, "_show_sorted", lambda _p: pytest.fail("nothing to show"))
    file = tab.recent_files("Documents")[0]
    Path(file.path).unlink()
    tab.show_sorted_file(file.path)
    assert said == ["bill.pdf isn't there any more."]
    assert _until(v3_qapp, lambda: [f.name for f in tab.recent_files("Documents")] == ["notes.txt"])


def test_a_look_that_finds_nothing_new_keeps_the_rows(v3_qapp) -> None:  # noqa: ANN001
    lst = RecentList(None)
    files = [RecentFile(f"{i}.pdf", f"/x/{i}.pdf", "Documents", 1000.0 + i) for i in range(20)]
    lst.show_files(files, "Documents", "")
    rows = lst.row_widgets()
    assert len(rows) == FILES_SHOWN and not lst.btn_all.isHidden()
    lst.show_files(list(files), "Documents", "")
    assert lst.row_widgets() == rows
    lst.btn_all.click()
    assert len(lst.row_widgets()) == 20 and lst.btn_all.text() == "Show fewer"
    lst.show_files(files, "Images", "")  # another folder starts short again
    assert len(lst.row_widgets()) == FILES_SHOWN


def test_the_panel_moves_under_when_the_window_is_narrow(window, v3_qapp) -> None:  # noqa: ANN001
    tab = window.folders_tab
    tab.select_path("Documents")
    beside = tab.page_folder.beside
    assert _until(v3_qapp, lambda: beside.beside is True)
    assert beside.rule.x() > beside.files.x() and beside.rule.width() == beside.folders.width()
    assert beside.folders.y() == beside.rule.y() + beside.rule.height(), "one panel, no gap"
    window.resize(900, 560)
    assert _until(v3_qapp, lambda: beside.beside is False)
    assert _until(v3_qapp, lambda: beside.rule.y() < beside.files.y() < beside.folders.y())
    assert beside.files._short == FILES_SHOWN_STACKED


def test_a_project_page_has_the_same_layout(window, v3_qapp) -> None:  # noqa: ANN001
    tab = window.folders_tab
    tab.select_path("Projects\\Desk Lamp")
    v3_qapp.processEvents()
    page = tab.page_project
    assert tab.stack.currentIndex() == ft.PAGE_PROJECT
    assert page.recent.shown_names() == ["lamp.png"]
    assert page.summary.text() == "1 file in 1 folder"
    assert page.waiting.isHidden()
    (window.service.watch_root / "lamp shade.stl").write_bytes(b"x")
    tab.scan_disk()
    assert _until(v3_qapp, lambda: not page.waiting.isHidden())
    assert page.waiting.names.full == "lamp shade.stl"


def test_the_more_button_holds_what_more_options_did(window, v3_qapp, monkeypatch) -> None:  # noqa: ANN001
    tab = window.folders_tab
    seen: list[list[str]] = []

    class _Menu(QMenu):
        def exec(self, *_a) -> None:  # noqa: ANN002
            seen.append([a.text() for a in self.actions() if a.text()])

    monkeypatch.setattr(ft, "QMenu", _Menu)
    tab.select_path("Documents")
    tab.page_folder.btn_more.click()
    for text in ("New folder inside…", "Rename…", "Find projects inside", "Sort files here automatically",
                 "Skip files named…", "Advanced rule…", "Remove “Documents”…"):  # fmt: skip
        assert text in seen[-1], text
    assert "Show in File Explorer" not in seen[-1], "the page has a button for it"
    tab.select_path("Projects\\Desk Lamp")
    tab.page_project.btn_more.click()
    assert seen[-1] == ["Rename…", "Remove “Desk Lamp”…"]


def test_turning_sorting_off_from_the_menu_empties_the_folder_rule(window, v3_qapp) -> None:  # noqa: ANN001
    tab = window.folders_tab
    tab.select_path("Documents")
    assert not fd.folder_cues(tab.config(), "Documents").is_empty
    menu = QMenu()
    tab.page_folder.add_menu_choices(menu)
    auto = next(a for a in menu.actions() if a.text() == "Sort files here automatically")
    assert auto.isChecked()
    auto.setChecked(False)
    assert fd.folder_cues(tab.config(), "Documents").is_empty
    assert tab.page_folder.sentence_label.text().startswith("Only files you put here yourself.")
