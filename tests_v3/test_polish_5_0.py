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
