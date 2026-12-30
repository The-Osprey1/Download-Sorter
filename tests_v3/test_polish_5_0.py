"""Small things put right for 5.0: wording and layout a newcomer would trip on."""

from __future__ import annotations

from pathlib import Path

from download_sorter.activity import describe_batch, headline
from download_sorter.paths import AppPaths
from download_sorter.service import SorterService
from download_sorter.ui import appearance
from download_sorter.ui.main_window import MainWindow


def test_activity_keeps_a_folders_own_capitals(tmp_path: Path) -> None:
    move = {"id": 1, "filename": "report.pdf", "src_path": str(tmp_path / "report.pdf"), "dest_path": str(tmp_path / "Documents" / "PDF" / "report.pdf")}
    assert headline(describe_batch("b1", [move], tmp_path)) == "report.pdf: moved into PDF"


def test_an_empty_duplicates_page_stays_at_the_top(v3_qapp, app_paths: AppPaths) -> None:  # noqa: ANN001
    win = MainWindow(SorterService(app_paths))
    try:
        win.resize(1100, 760)
        win.show()
        page = win.folders_tab.page_dupes
        win.folders_tab.show_page(2)
        page.load([])
        v3_qapp.processEvents()
        assert page.empty.isVisible() and not page.list.isVisible()
        gap = page.empty.geometry().top() - page.sub.geometry().bottom()
        assert 0 <= gap <= 24, gap
    finally:
        win.close()


def test_the_chrome_help_link_can_be_read_in_light_mode(v3_qapp, app_paths: AppPaths) -> None:  # noqa: ANN001
    win = MainWindow(SorterService(app_paths))
    before = appearance.mode()
    try:
        appearance.apply("light")
        win.settings._write_chrome_hint()
        text = win.settings.lbl_chrome_hint.text()
        assert "#64D2FF" not in text and appearance.c("#4DA3FF") in text
    finally:
        appearance.apply(before)
        win.close()


def test_remove_waits_for_a_folder_to_be_picked(v3_qapp, app_paths: AppPaths, tmp_path: Path) -> None:  # noqa: ANN001
    win = MainWindow(SorterService(app_paths))
    try:
        tab = win.settings
        remove = next(b for b in tab.findChildren(type(tab.btn_preview_ribbon)) if b.text() == "Remove" and b.toolTip().startswith("Stop tidying"))
        assert not remove.isEnabled()
        tab.list_extra_folders.addItem(str(tmp_path))
        tab.list_extra_folders.setCurrentRow(0)
        assert remove.isEnabled()
    finally:
        win.close()


def test_undo_only_touches_its_own_recent_files_list(app_paths: AppPaths, tmp_path: Path, monkeypatch) -> None:  # noqa: ANN001
    """A try-out's Undo rewrote the installed app's list: the folder was never named."""
    from download_sorter import quick_switcher as qs

    elsewhere = tmp_path / "installed app"
    monkeypatch.setenv("LOCALAPPDATA", str(elsewhere))
    touched: list[object] = []
    real = qs.consume_items
    monkeypatch.setattr(qs, "consume_items", lambda paths, data_dir=None: (touched.append(data_dir), real(paths, data_dir))[1])
    svc = SorterService(app_paths)
    src = app_paths.downloads_dir / "report.pdf"
    src.write_bytes(b"%PDF report")
    assert len(svc.scan_top_level_now(settle_seconds=0.0)["moved"]) == 1
    assert svc.undo_last_batch()["restored"] == 1
    assert touched and all(d == app_paths.data_dir for d in touched), touched
    assert not elsewhere.exists()


def test_activity_never_shows_a_sideways_scrollbar(v3_qapp, app_paths: AppPaths) -> None:  # noqa: ANN001
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QListWidget

    win = MainWindow(SorterService(app_paths))
    try:
        table = win.findChild(type(win.folders_tab.tree).__mro__[1], "RestoreTable")
        assert table is not None
        assert table.horizontalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        assert table.textElideMode() == Qt.TextElideMode.ElideMiddle
        changes = win.findChild(QListWidget, "ChangeList")
        assert changes is not None
        assert changes.horizontalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOff
    finally:
        win.close()


def test_scrollbar_tracks_are_plain() -> None:
    from download_sorter.ui import theme

    css = "".join(v for v in vars(theme).values() if isinstance(v, str))
    assert "QScrollBar::add-page, QScrollBar::sub-page" in css and "QScrollBar:horizontal" in css
