"""One search box: the Folders search also finds where a sorted file went (4.3.0)."""

from __future__ import annotations

import time

from download_sorter.config import Config, save_config
from download_sorter.paths import AppPaths
from download_sorter.service import SorterService
from download_sorter.ui.folders.folders_tab import find_sorted_files


def _sorted_service(app_paths: AppPaths) -> SorterService:
    cfg = Config.with_starter_defaults()
    cfg.settle_seconds = 0.0
    save_config(cfg, app_paths)
    svc = SorterService(app_paths)
    dl = app_paths.downloads_dir
    (dl / "Invoice March 2026.pdf").write_bytes(b"%PDF-1.4 march")
    (dl / "invoice_april.pdf").write_bytes(b"%PDF-1.4 april")
    (dl / "bracket_v2.stl").write_bytes(b"solid bracket")
    (dl / "100%_done.txt").write_bytes(b"done")
    assert len(svc.scan_top_level_now(settle_seconds=0.0)["moved"]) == 4
    return svc


def test_history_search_finds_every_word_and_skips_missing_or_undone(app_paths: AppPaths) -> None:
    svc = _sorted_service(app_paths)
    try:
        root = app_paths.downloads_dir
        names = [r["name"] for r in find_sorted_files(svc.db, "invoice", root)]
        assert sorted(names) == ["Invoice March 2026.pdf", "invoice_april.pdf"]
        assert [r["name"] for r in find_sorted_files(svc.db, "march invoice", root)] == ["Invoice March 2026.pdf"]
        assert find_sorted_files(svc.db, "%", root) == [r for r in find_sorted_files(svc.db, "100%", root)]
        assert [r["name"] for r in find_sorted_files(svc.db, "100%", root)] == ["100%_done.txt"]
        hit = find_sorted_files(svc.db, "bracket", root)[0]
        assert hit["folder"].startswith("Downloads › ")
        # A file removed by hand is no longer offered.
        next(p for p in root.rglob("bracket_v2.stl")).unlink()
        assert find_sorted_files(svc.db, "bracket", root) == []
        # An undone move is not where the app put it.
        svc.undo_last_batch()
        assert find_sorted_files(svc.db, "invoice", root) == []
    finally:
        svc.stop(timeout=1.0)


def test_the_folders_search_lists_sorted_files_without_an_extension(app_paths: AppPaths, v3_qapp) -> None:  # noqa: ANN001
    from download_sorter.ui.main_window import MainWindow

    svc = _sorted_service(app_paths)
    win = MainWindow(svc)
    win.show()
    v3_qapp.processEvents()
    tab = win.folders_tab
    try:
        tab.tester.setText("invoice")
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and not tab.sorted_box.isVisible():
            v3_qapp.processEvents()
            time.sleep(0.01)
        shown = [b for b in tab.sorted_rows if b.isVisible()]
        assert len(shown) == 2
        assert all(str(b.property("path")) for b in shown)
        assert "Downloads ›" in shown[0].toolTip()

        tab.tester.setText("in")  # too short to look up
        v3_qapp.processEvents()
        assert not tab.sorted_box.isVisible()

        # Ctrl+Shift+Space goes to Folders and the search box, no second search window.
        win.tabs.setCurrentIndex(1)
        win._open_quick_search()
        v3_qapp.processEvents()
        assert win.tabs.currentIndex() == 0
        assert not hasattr(win, "btn_quick_search")
    finally:
        win.close()
        svc.stop(timeout=1.0)
