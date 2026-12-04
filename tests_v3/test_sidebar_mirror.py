"""The Folders list mirrors Downloads: one search field, no grey folders, a tip shown once."""

from __future__ import annotations

import time

from download_sorter.config import Config, load_config, save_config
from download_sorter.paths import AppPaths
from download_sorter.service import SorterService


def _window(app_paths: AppPaths, v3_qapp, cfg: Config | None = None):  # noqa: ANN001, ANN202
    from download_sorter.ui.main_window import MainWindow

    cfg = cfg or Config.with_starter_defaults()
    cfg.settle_seconds = 0.0
    save_config(cfg, app_paths)
    svc = SorterService(app_paths)
    win = MainWindow(svc)
    win.show()
    v3_qapp.processEvents()
    tab = win.folders_tab
    tab._scanned = False  # noqa: SLF001
    tab.scan_disk()
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline and not tab._scanned:  # noqa: SLF001
        v3_qapp.processEvents()
    return win, svc


def _visible_rows(tab) -> list[str]:  # noqa: ANN001
    from PySide6.QtWidgets import QTreeWidgetItemIterator

    from download_sorter.ui.folders.folders_tab import ROLE_PATH

    out = []
    it = QTreeWidgetItemIterator(tab.tree)
    while it.value() is not None:
        item = it.value()
        if item.data(0, ROLE_PATH) and not item.isHidden():
            out.append(str(item.data(0, ROLE_PATH)))
        it += 1
    return out


def test_the_search_field_narrows_the_list_and_answers_file_names(app_paths: AppPaths, v3_qapp) -> None:  # noqa: ANN001
    dl = app_paths.downloads_dir
    for rel in ("Documents/PDF", "Images", "Taxes 2026"):
        (dl / rel).mkdir(parents=True)
    win, svc = _window(app_paths, v3_qapp)
    tab = win.folders_tab
    try:
        assert tab.tester.placeholderText() == "Search folders or a file name"
        tab.tester.setText("pdf")
        v3_qapp.processEvents()
        # The folder that matches, and the way to it.
        assert _visible_rows(tab) == ["Documents", "Documents\\PDF"]
        assert tab.tester_result.isHidden()

        tab.tester.setText("zzz")
        v3_qapp.processEvents()
        assert _visible_rows(tab) == []
        assert "No folder is called anything like" in tab.tester_reason.text()

        # A file name keeps the whole list and says where the file would go.
        tab.tester.setText("invoice.pdf")
        v3_qapp.processEvents()
        assert "Taxes 2026" in _visible_rows(tab) and "Images" in _visible_rows(tab)
        assert not tab.tester_result.isHidden() and "Documents" in tab.tester_result.text()

        tab.tester.setText("")
        v3_qapp.processEvents()
        assert {"Documents", "Images", "Taxes 2026"} <= set(_visible_rows(tab))
        assert tab.tester_result.isHidden() and tab.tester_reason.isHidden()
    finally:
        win.close()
        svc.stop(timeout=1.0)


def test_real_folders_look_alike_and_nothing_is_grey(app_paths: AppPaths, v3_qapp) -> None:  # noqa: ANN001
    from download_sorter.ui.folders.folders_tab import UNLISTED_TIP

    (app_paths.downloads_dir / "Old stuff").mkdir()
    (app_paths.downloads_dir / "Images").mkdir()
    win, svc = _window(app_paths, v3_qapp)
    tab = win.folders_tab
    try:
        rows = _visible_rows(tab)
        assert "Old stuff" in rows and "Images" in rows
        assert "Documents" not in rows  # not in Downloads yet, so not listed
        assert "isn't one of your folders" not in UNLISTED_TIP
        tab.select_path("Old stuff")
        v3_qapp.processEvents()
        page = tab.page_unlisted
        assert page.btn_add.text() == "Sort files here too"
        assert "Only files you put here yourself" in page.text.text()
    finally:
        win.close()
        svc.stop(timeout=1.0)


def test_the_drag_tip_shows_once(app_paths: AppPaths, v3_qapp) -> None:  # noqa: ANN001
    for name in ("Images", "Documents"):
        (app_paths.downloads_dir / name).mkdir()
    win, svc = _window(app_paths, v3_qapp)
    try:
        tab = win.folders_tab
        assert tab.drag_tip.isVisibleTo(tab)
        assert load_config(app_paths).folder_tip_seen is True
        tab.tester.setText("ima")  # not while searching
        v3_qapp.processEvents()
        assert not tab.drag_tip.isVisibleTo(tab)
    finally:
        win.close()
        svc.stop(timeout=1.0)
    cfg = load_config(app_paths)
    win, svc = _window(app_paths, v3_qapp, cfg)
    try:
        assert not win.folders_tab.drag_tip.isVisibleTo(win.folders_tab)
    finally:
        win.close()
        svc.stop(timeout=1.0)


def test_unlisted_folder_inside_another_comes_along_when_it_starts_sorting(app_paths: AppPaths, v3_qapp) -> None:  # noqa: ANN001
    from download_sorter import folder_designer as fd

    (app_paths.downloads_dir / "Hobby" / "Knitting").mkdir(parents=True)
    win, svc = _window(app_paths, v3_qapp)
    try:
        win.folders_tab.add_unlisted("Hobby\\Knitting")
        v3_qapp.processEvents()
        arch = fd.working_architecture(svc.config)
        assert fd.find_node(arch, "Hobby") is not None and fd.find_node(arch, "Hobby\\Knitting") is not None
    finally:
        win.close()
        svc.stop(timeout=1.0)
