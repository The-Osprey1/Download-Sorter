"""The Open window pop-up only says what went in, and Activity shows whole buttons and names."""

from __future__ import annotations

import os
from pathlib import Path
import time
from typing import Any
from unittest.mock import patch

from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QPushButton
import pytest

from download_sorter import quick_switcher as qs
from download_sorter.quick_switcher import InjectResult
from download_sorter.ui import quick_switcher_pill as pill_mod

LONG = "Quarterly_Report_2026_final_version_reviewed_by_the_accounting_department.pdf"


@pytest.fixture
def real_font(v3_qapp) -> None:  # noqa: ANN001
    """For checks that text fits. Without fonts (GitHub's Windows machines, where the tests draw
    no real window) every letter is the same wide box, and nothing fits anywhere."""
    from PySide6.QtGui import QFont, QFontMetrics

    metrics = QFontMetrics(QFont())
    if metrics.horizontalAdvance("iiii") == metrics.horizontalAdvance("WWWW"):
        pytest.skip("needs a real font to measure text")


# ---- The pop-up over Open windows ---------------------------------------------------


@pytest.fixture
def pill(v3_qapp, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):  # noqa: ANN001, ANN201
    items = []
    for name in ("one.pdf", "two.pdf", "three.pdf"):
        (tmp_path / name).write_text(name)
        items.append({"path": str(tmp_path / name), "name": name, "category": "default", "color": "#0A84FF"})
    consumed: list[Any] = []
    monkeypatch.setattr(pill_mod, "consume_items", lambda paths, _d=None: consumed.extend(paths))
    monkeypatch.setattr(pill_mod, "clear_recent_file", lambda _d=None: consumed.append("everything"))
    with patch.object(pill_mod.QuickSwitcherPill, "_position_pill"):
        made = pill_mod.QuickSwitcherPill(0, {**items[-1], "items": items}, data_dir=tmp_path / "data")
        made.consumed = consumed
        made.root.show()
        yield made
        made.close()


def _answer(monkeypatch: pytest.MonkeyPatch, result: InjectResult) -> None:
    monkeypatch.setattr(pill_mod, "inject_files_into_dialog", lambda *_a, **_k: result)


def test_a_window_for_one_file_says_that_only_one_went_in(pill, monkeypatch, v3_qapp) -> None:  # noqa: ANN001
    newest = pill.items[-1]["path"]
    _answer(monkeypatch, InjectResult(True, "fallback-latest", qs.ONE_FILE_NOTE, [newest]))
    pill.select_all()
    v3_qapp.processEvents()
    assert pill.all_btn.text() == "✓ 1 of 3"
    assert pill.name_lbl.text() == qs.ONE_FILE_NOTE
    assert "three.pdf" in pill.hint_lbl.text()
    assert pill.consumed == [newest], "the other files must still be offered next time"
    # The Open window is gone by now; the message has to outlive it to be read.
    assert not pill._track_timer.isActive() and not pill.is_closed


@pytest.mark.parametrize("note", [qs.ONE_FILE_NOTE, qs.NO_FOLDER_NOTE, qs.TOO_MANY_WARNING])
def test_the_whole_message_fits(real_font, pill, monkeypatch, v3_qapp, note: str) -> None:  # noqa: ANN001
    _answer(monkeypatch, InjectResult(True, "fallback-latest", note, [pill.items[-1]["path"]]))
    pill.select_all()
    v3_qapp.processEvents()
    assert pill.name_lbl.width() >= pill.name_lbl.sizeHint().width(), "the message is cut off"


def test_all_files_in_is_still_said_plainly(pill, monkeypatch) -> None:  # noqa: ANN001
    _answer(monkeypatch, InjectResult(True, "multi", "", [i["path"] for i in pill.items]))
    pill.select_all()
    assert pill.all_btn.text() == "✓ 3 injected" and pill.consumed == ["everything"]


def test_when_the_window_cannot_be_read_nothing_is_claimed(pill, monkeypatch, v3_qapp) -> None:  # noqa: ANN001
    _answer(monkeypatch, InjectResult(True, "multi", qs.CHECK_NOTE, [i["path"] for i in pill.items]))
    pill.select_all()
    v3_qapp.processEvents()
    assert pill.all_btn.text() == "✓ Sent" and pill.name_lbl.text() == qs.CHECK_NOTE
    assert pill.consumed == [], "files that may not have gone in stay on offer"


@pytest.mark.parametrize("several", [True, False, None])
def test_the_window_is_asked_before_files_are_typed(fake_desktop, monkeypatch, tmp_path: Path, several) -> None:  # noqa: ANN001
    a, b = tmp_path / "a.pdf", tmp_path / "b.pdf"
    a.write_text("a")
    b.write_text("b")
    monkeypatch.setattr(qs, "dialog_takes_several", lambda _h: several)
    dlg = fake_desktop.create_dialog()
    res = qs.inject_files_into_dialog(dlg, [a, b], data_dir=tmp_path / "data")
    typed = fake_desktop.get_edit_control(dlg).text
    if several is False:
        assert (res.mode, res.message, res.injected) == ("fallback-latest", qs.ONE_FILE_NOTE, [str(b.resolve())])
        assert typed == str(b.resolve())
    else:
        assert res.mode == "multi" and len(res.injected) == 2
        assert res.message == ("" if several else qs.CHECK_NOTE)
        assert typed == '"a.pdf" "b.pdf"'


@pytest.mark.parametrize(("box", "newer", "offered"), [("Edit", True, False), ("Edit", False, True), ("ComboBoxEx32", True, True)])
def test_windows_that_pick_a_folder_get_no_pop_up(fake_desktop, box: str, newer: bool, offered: bool) -> None:  # noqa: ANN001
    from tests_v3.mock_win32 import MockWindow

    dlg = fake_desktop.create_dialog(edit_type=box)
    if newer:
        view = fake_desktop._alloc_hwnd()
        fake_desktop.windows[view] = MockWindow(hwnd=view, parent=dlg, class_name="DirectUIHWND")
    assert qs.is_file_dialog(dlg) is offered


def test_a_window_that_is_not_an_open_window_gives_no_answer() -> None:
    assert qs.dialog_takes_several(0) is None


# ---- Activity -----------------------------------------------------------------------


@pytest.fixture
def activity(v3_qapp, app_paths):  # noqa: ANN001, ANN201
    from download_sorter.config import Config, save_config
    from download_sorter.service import SorterService
    from download_sorter.ui.main_window import MainWindow

    save_config(Config.with_starter_defaults(), app_paths)
    svc = SorterService(app_paths)
    down = app_paths.downloads_dir
    for i, (name, folder, saved_as) in enumerate(
        [(LONG, "Documents/Work/Reports", LONG), ("a.jpg", "Images", "a.jpg"), ("b.pdf", "Documents", "b (2).pdf")]
    ):
        svc.db.record_move(
            batch_id=f"batch{i}", filename=name, src_path=down / name, dest_path=down / folder / saved_as,
            reason="PDF files go to Documents because of the file type", matched_rule="r", match_type="extension",
            moved_at=time.time() - i,
        )
    win = MainWindow(svc)
    win.tabs.setCurrentIndex(1)
    win.show()
    win._refresh_activity()
    yield win
    win.close()
    svc.stop(timeout=1.0)


@pytest.mark.parametrize("size", [(900, 560), (1100, 760), (1400, 900)])
def test_every_file_shows_whole_buttons(activity, v3_qapp, size) -> None:  # noqa: ANN001
    activity.btn_view_files.click()
    activity.resize(*size)
    activity._refresh_activity()
    v3_qapp.processEvents()
    table = activity.tbl_activity
    edge = table.viewport().width()
    assert sum(table.columnWidth(c) for c in range(5)) <= edge
    for row in range(table.rowCount()):
        cell = table.cellWidget(row, 4)
        for btn in cell.findChildren(QPushButton):
            right = btn.mapTo(table.viewport(), QPoint(btn.width(), 0)).x()
            assert btn.width() >= btn.sizeHint().width() and right <= edge and btn.geometry().right() < cell.width()


def test_every_file_gives_long_names_the_room_others_leave(real_font, activity, v3_qapp) -> None:  # noqa: ANN001
    activity.btn_view_files.click()
    activity.resize(1600, 900)
    v3_qapp.processEvents()
    table = activity.tbl_activity
    for column in (1, 2, 3):
        assert table.columnWidth(column) >= table.sizeHintForColumn(column), "there is room for the whole text"
    activity.resize(900, 560)
    v3_qapp.processEvents()
    assert min(table.columnWidth(c) for c in (1, 2, 3)) >= 100
    assert table.textElideMode() == Qt.TextElideMode.ElideMiddle and not table.wordWrap()
    assert table.item(0, 1).toolTip().startswith(LONG)


def test_every_file_names_the_folder_not_the_file_again(activity) -> None:  # noqa: ANN001
    folders = [activity.tbl_activity.item(r, 2).text().replace(os.sep, "/").replace(" › ", "/") for r in range(3)]
    assert folders[:2] == ["Documents/Work/Reports", "Images"]
    assert folders[2] == "Documents/b (2).pdf", "a file that got another name says so"


def test_a_long_name_in_the_change_list_never_hides_the_folder(real_font, activity, v3_qapp) -> None:  # noqa: ANN001
    activity.refresh_all()
    deadline = time.monotonic() + 5
    changes = activity.recent_changes.list
    while changes.count() < 4 and time.monotonic() < deadline:
        v3_qapp.processEvents()
    v3_qapp.processEvents()
    v3_qapp.processEvents()
    for size in ((900, 560), (1000, 700)):
        activity.resize(*size)
        v3_qapp.processEvents()
        assert activity.width() == size[0], "a long name must not push the window wider"
        rows = {changes.item(i).toolTip(): changes.item(i) for i in range(changes.count())}
        row = next(item for text, item in rows.items() if text.startswith(LONG))
        name, folder, when = row.text().split("\n")
        assert name.startswith("Quarterly_") and name.endswith(".pdf:") and folder == "moved into Reports" and when
        for line in (name, folder):
            assert changes.fontMetrics().horizontalAdvance(line) <= changes.viewport().width() - 20
        # All three lines fit in the row.
        assert changes.visualItemRect(row).height() >= 3 * changes.fontMetrics().height()


def test_a_line_that_is_too_long_keeps_its_end(v3_qapp) -> None:  # noqa: ANN001
    from PySide6.QtGui import QFont, QFontMetrics

    from download_sorter.ui.recent_changes import two_lines

    metrics = QFontMetrics(QFont())
    assert two_lines("Moved 2 files into Images", 10_000, metrics) == ["Moved 2 files into Images"]
    width = metrics.horizontalAdvance("moved into a folder")
    lines = two_lines("scan from the office printer.pdf: moved into a folder with a very long name 2026", width, metrics)
    assert len(lines) == 2 and lines[1].endswith("2026") and "…" in lines[1]
    assert all(metrics.horizontalAdvance(line) <= width for line in lines)
