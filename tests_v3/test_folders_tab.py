"""Tests for the one-screen Folders designer screen."""

from __future__ import annotations

from download_sorter import folder_designer as fd
from download_sorter.config import Config, Rule, save_config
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
    return win, svc


def _tree_paths(tab) -> list[str]:  # noqa: ANN001
    from PySide6.QtWidgets import QTreeWidgetItemIterator

    from download_sorter.ui.folders.folders_tab import ROLE_PATH

    out = []
    it = QTreeWidgetItemIterator(tab.tree)
    while it.value() is not None:
        out.append(str(it.value().data(0, ROLE_PATH)))
        it += 1
    return out




def test_folders_is_the_first_tab_and_lists_folders(app_paths: AppPaths, v3_qapp) -> None:  # noqa: ANN001
    (app_paths.downloads_dir / "Documents").mkdir()
    win, svc = _window(app_paths, v3_qapp)
    try:
        assert win.tabs.widget(0) is win.folders_tab
        assert win.tabs.tabText(0) == "Folders"
        win.folders_tab.scan_disk()
        v3_qapp.processEvents()
        paths = _tree_paths(win.folders_tab)
        # The list mirrors Downloads: Documents is there, Images isn't made yet.
        assert "Documents" in paths and "Images" not in paths
        # The v3 screens are gone for good.
        assert not hasattr(win, "flow_tab") and not hasattr(win, "arch_tab")
    finally:
        win.close()
        svc.stop(timeout=1.0)


def test_selecting_a_folder_shows_its_sentence_and_preview(app_paths: AppPaths, v3_qapp) -> None:  # noqa: ANN001
    (app_paths.downloads_dir / "Lease_2026.pdf").write_bytes(b"x")
    (app_paths.downloads_dir / "photo.png").write_bytes(b"x")
    win, svc = _window(app_paths, v3_qapp)
    tab = win.folders_tab
    try:
        tab.scan_disk()
        v3_qapp.processEvents()
        tab.select_path("Documents")
        v3_qapp.processEvents()
        page = tab.page_folder
        assert page.path == "Documents"
        assert page.title.text() == "Documents"
        sentence = page.sentence_label.text()
        assert sentence.startswith("Gets documents") and "Change</a>" in sentence
        landing, _clash = tab.preview_for("Documents")
        assert "Lease_2026.pdf" in landing
        assert "photo.png" not in landing
        assert "Tidy 2 files" == tab.btn_tidy.text()
        assert len(tab.planned_moves()) == 2
    finally:
        win.close()
        svc.stop(timeout=1.0)


def test_edits_commit_and_undo(app_paths: AppPaths, v3_qapp) -> None:  # noqa: ANN001
    (app_paths.downloads_dir / "School").mkdir()
    win, svc = _window(app_paths, v3_qapp)
    tab = win.folders_tab
    try:
        assert tab.apply(lambda cfg: fd.add_folder(cfg, "School"))
        v3_qapp.processEvents()
        assert "School" in _tree_paths(tab)
        assert tab.selected_path() == "School"
        # Words make it automatic
        tab.page_folder._set(fd.FolderCues(keywords=["syllabus"]))
        v3_qapp.processEvents()
        assert fd.folder_cues(svc.config, "School").keywords == ["syllabus"]
        # A refused edit leaves settings alone and says why
        before = svc.config.to_dict()
        assert tab.apply(lambda cfg: fd.add_folder(cfg, "school")) is False
        assert svc.config.to_dict() == before
        assert "already has" in win.lbl_footer.text()
        # Undo from the last message puts the previous settings back
        tab.apply(lambda cfg: fd.rename_folder(cfg, "School", "Classes"))
        v3_qapp.processEvents()
        assert "Classes" in _tree_paths(tab)
        win.banner._run_action()
        v3_qapp.processEvents()
        assert "School" in _tree_paths(tab)
    finally:
        win.close()
        svc.stop(timeout=1.0)


def test_rename_moves_files_on_disk_and_undo_puts_them_back(app_paths: AppPaths, v3_qapp) -> None:  # noqa: ANN001
    cfg = Config.with_starter_defaults()
    cfg = fd.add_folder(cfg, "Work").config
    cfg.rules.insert(0, Rule(id="u1", name="Work", destination="Work", keywords=["memo"]))
    work = app_paths.downloads_dir / "Work"
    work.mkdir()
    (work / "memo.txt").write_text("hi", encoding="utf-8")
    win, svc = _window(app_paths, v3_qapp, cfg)
    tab = win.folders_tab
    try:
        tab.apply(lambda c: fd.rename_folder(c, "Work", "Jobs"))
        v3_qapp.processEvents()
        assert (app_paths.downloads_dir / "Jobs" / "memo.txt").is_file()
        assert any(r.id == "u1" and r.destination == "Jobs" for r in svc.config.rules)
        win.banner._run_action()
        v3_qapp.processEvents()
        assert (app_paths.downloads_dir / "Work" / "memo.txt").is_file()
        assert any(r.id == "u1" and r.destination == "Work" for r in svc.config.rules)
    finally:
        win.close()
        svc.stop(timeout=1.0)


def test_drag_rules_refuse_loops(app_paths: AppPaths, v3_qapp) -> None:  # noqa: ANN001
    (app_paths.downloads_dir / "Documents").mkdir()
    win, svc = _window(app_paths, v3_qapp)
    tab = win.folders_tab
    try:
        tab.apply(lambda c: fd.add_folder(c, "Parent"))
        tab.apply(lambda c: fd.add_folder(c, "Child", "Parent"))
        assert tab._can_drop("Parent", "Parent\\Child") is False
        assert tab._can_drop("Parent\\Child", "Documents") is True
        tab.move_folder("Parent\\Child", "Documents")
        v3_qapp.processEvents()
        assert "Documents\\Child" in _tree_paths(tab)
    finally:
        win.close()
        svc.stop(timeout=1.0)


def test_duplicates_and_other_are_folder_rows_and_waiting_is_in_the_tray(app_paths: AppPaths, v3_qapp) -> None:  # noqa: ANN001
    import time

    from download_sorter.ui.folders.folders_tab import PAGE_DUPES, PAGE_OTHER, PAGE_WAITING, ROLE_PAGE

    (app_paths.downloads_dir / "Duplicates").mkdir()
    (app_paths.downloads_dir / "Other").mkdir()
    win, svc = _window(app_paths, v3_qapp)
    tab = win.folders_tab
    try:
        assert not hasattr(tab, "btn_handled")  # no "Handled for you" box any more
        tab.scan_disk()
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline and tab._page_row(PAGE_DUPES) is None:
            v3_qapp.processEvents()
        dupes, other = tab._page_row(PAGE_DUPES), tab._page_row(PAGE_OTHER)
        assert dupes is not None and dupes.text(0) == "Duplicates"
        assert other is not None and other.text(0) == "Other"
        # Clicking a row opens its page and keeps the row picked.
        tab.tree.setCurrentItem(other)
        v3_qapp.processEvents()
        assert tab._page == PAGE_OTHER and tab.tree.currentItem() is other
        assert other.data(0, ROLE_PAGE) == PAGE_OTHER
        tab.page_other.r_leave.setChecked(True)
        assert svc.config.fallback_mode == "leave"
        tab.page_other.r_other.setChecked(True)
        assert svc.config.fallback_mode == "other"
        # The same choice is in Settings › Rules.
        win.settings.rules_page.refresh()
        win.settings.rules_page.r_leave.setChecked(True)
        assert svc.config.fallback_mode == "leave"
        # Files waiting for the slicer are shown where they are: in Downloads.
        tab._waiting = [app_paths.downloads_dir / "benchy.3mf"]
        tab._refresh_handled_rows()
        assert tab.btn_waiting.text() == "1 waiting for your slicer" and not tab.btn_waiting.isHidden()
        tab.btn_waiting.click()
        v3_qapp.processEvents()
        assert tab._page == PAGE_WAITING
    finally:
        win.close()
        svc.stop(timeout=1.0)


def test_tidy_review_dialog_groups_by_folder(v3_qapp) -> None:  # noqa: ANN001
    from download_sorter.ui.folders import TidyReviewDialog

    dlg = TidyReviewDialog([("a.pdf", "Documents"), ("b.pdf", "Documents"), ("c.png", "Images")])
    heads = [dlg.tree.topLevelItem(i) for i in range(dlg.tree.topLevelItemCount())]
    docs = next(h for h in heads if h.text(0) == "Documents")
    assert docs.childCount() == 2 and docs.text(1) == "2"
    assert any("c.png" in h.child(j).text(0) for h in heads for j in range(h.childCount()))
    assert dlg.go.text() == "Tidy 3 files"
    dlg.close()


def test_new_folder_is_created_on_disk_and_pulls_in_matching_loose_files(app_paths: AppPaths, v3_qapp) -> None:  # noqa: ANN001
    import os
    import time

    old = time.time() - 120
    for name in ("worksheet.xyzq", "notes.txt"):
        f = app_paths.downloads_dir / name
        f.write_bytes(b"x")
        os.utime(f, (old, old))
    win, svc = _window(app_paths, v3_qapp)
    tab = win.folders_tab
    try:
        assert tab.apply(lambda cfg: fd.add_folder(cfg, "School"))
        v3_qapp.processEvents()
        assert (app_paths.downloads_dir / "School").is_dir()
        assert (app_paths.downloads_dir / "worksheet.xyzq").exists()  # nothing asked for it yet
        cues = fd.FolderCues(extensions=[".xyzq"])
        assert tab.apply(lambda cfg: fd.set_cues(cfg, "School", cues))
        v3_qapp.processEvents()
        assert (app_paths.downloads_dir / "School" / "worksheet.xyzq").exists()
        assert (app_paths.downloads_dir / "notes.txt").exists()
        assert tab.last_undo is not None
        tab.last_undo()
        v3_qapp.processEvents()
        assert (app_paths.downloads_dir / "worksheet.xyzq").exists()
    finally:
        win.close()
        svc.stop(timeout=1.0)


def test_sorty_tosses_a_file_card_for_each_file_sorted(app_paths: AppPaths, v3_qapp) -> None:  # noqa: ANN001
    win, svc = _window(app_paths, v3_qapp)
    try:
        before = win._sorty_toss.tossed
        win._sorty_tosses_file("report.pdf")
        win._sorty_tosses_file("report.pdf")  # same progress label twice counts once
        win._sorty_tosses_file("photo.png")
        win._sorty_tosses_file("Complete")
        assert win._sorty_toss.tossed == before + 2
    finally:
        win.close()
        svc.stop(timeout=1.0)


def test_startup_shows_counts_selects_a_folder_and_hides_repeated_buttons(app_paths: AppPaths, v3_qapp) -> None:  # noqa: ANN001
    from PySide6.QtWidgets import QTreeWidgetItemIterator

    from download_sorter.ui.folders.folders_tab import (
        PAGE_FOLDER,
        ROLE_COUNT,
        ROLE_PATH,
    )

    (app_paths.downloads_dir / "Documents").mkdir()
    (app_paths.downloads_dir / "Documents" / "old.pdf").write_bytes(b"x")
    win, svc = _window(app_paths, v3_qapp)
    tab = win.folders_tab
    try:
        tab.scan_disk()
        v3_qapp.processEvents()
        counts = {}
        it = QTreeWidgetItemIterator(tab.tree)
        while it.value() is not None:
            counts[str(it.value().data(0, ROLE_PATH))] = int(it.value().data(0, ROLE_COUNT) or 0)
            it += 1
        assert counts.get("Documents") == 1
        assert tab._page == PAGE_FOLDER and tab.selected_path()
        # Tidy lives only at the bottom of the Folders screen; the header has no copy.
        assert not hasattr(win, "btn_sort_now") and not hasattr(win, "btn_file_held")
    finally:
        win.close()
        svc.stop(timeout=1.0)


def test_saved_folder_missing_on_disk_offers_to_move_its_files_in(app_paths: AppPaths, v3_qapp) -> None:  # noqa: ANN001
    import os
    import time

    win, svc = _window(app_paths, v3_qapp)
    tab = win.folders_tab
    try:
        # Saved by an older build: the setting exists but nothing was made on disk.
        cfg = fd.add_folder(svc.config, "CNC Files", "3D Models").config
        cfg = fd.set_cues(cfg, "3D Models\\CNC Files", fd.FolderCues(extensions=[".nc"])).config
        svc.update_config(cfg)
        models = app_paths.downloads_dir / "3D Models"
        models.mkdir()
        old = time.time() - 120
        for name in ("Wolf.nc", "TopClamp.nc"):
            (models / name).write_bytes(b"G0 X0")
            os.utime(models / name, (old, old))
        tab.scan_disk()
        v3_qapp.processEvents()
        tab.select_path("3D Models\\CNC Files")
        v3_qapp.processEvents()
        page = tab.page_folder
        assert not page.stray.isHidden()
        assert "2 files" in page.stray_text.text()
        page.stray_btn.click()
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline and (models / "TopClamp.nc").exists():
            v3_qapp.processEvents()
            time.sleep(0.02)
        assert not (models / "Wolf.nc").exists()
        assert not (models / "TopClamp.nc").exists()
        if os.name == "nt":  # off Windows the router's "\\" destinations are literal names
            assert (models / "CNC Files" / "Wolf.nc").exists()
            assert (models / "CNC Files" / "TopClamp.nc").exists()
    finally:
        win.close()
        svc.stop(timeout=1.0)


def _find_file(root, name):  # noqa: ANN001, ANN202
    hits = [p for p in root.rglob(name) if p.is_file()]
    return hits[0] if hits else None


def test_find_projects_adds_a_folder_per_project_and_moves_its_files(app_paths: AppPaths, v3_qapp, monkeypatch) -> None:  # noqa: ANN001
    import os
    import time

    from PySide6.QtWidgets import QDialog

    from download_sorter.ui.folders import folders_tab as ft

    win, svc = _window(app_paths, v3_qapp)
    tab = win.folders_tab
    models = app_paths.downloads_dir / "3D Models"
    models.mkdir()
    old = time.time() - 120
    for name in ("WolfBracket_top.stl", "WolfBracket_base.stl", "WolfBracket_lid.stl", "random.stl"):
        (models / name).write_bytes(b"solid x")
        os.utime(models / name, (old, old))
    picked: list[list[str]] = []
    monkeypatch.setattr(ft.PickListDialog, "exec", lambda self: (picked.append(self.chosen()), QDialog.DialogCode.Accepted)[1])
    try:
        tab.find_projects("3D Models")
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline and (models / "WolfBracket_top.stl").exists():
            v3_qapp.processEvents()
            time.sleep(0.02)
        assert picked and picked[0], "a project was offered"
        # beta.5: found projects go in the one Projects folder, sorted by type inside.
        assert [p.name for p in svc.config.projects] == [picked[0][0]]
        assert fd.project_at(svc.config, "Projects\\" + picked[0][0]) is not None
        assert not (models / "WolfBracket_top.stl").exists()
        assert _find_file(app_paths.downloads_dir, "WolfBracket_top.stl") is not None
        assert (models / "random.stl").exists()
    finally:
        win.close()
        svc.stop(timeout=1.0)


def test_use_existing_folders_adds_the_ticked_folders_without_moving_files(app_paths: AppPaths, v3_qapp, monkeypatch) -> None:  # noqa: ANN001
    import time

    from PySide6.QtWidgets import QDialog

    from download_sorter.ui.folders import folders_tab as ft

    (app_paths.downloads_dir / "School" / "Math").mkdir(parents=True)
    (app_paths.downloads_dir / "School" / "Math" / "hw1.pdf").write_bytes(b"x")
    (app_paths.downloads_dir / "_dupes").mkdir()
    win, svc = _window(app_paths, v3_qapp)
    tab = win.folders_tab
    offered: list[list[str]] = []

    buttons: list[str] = []

    def _exec(self) -> int:  # noqa: ANN001
        offered.append(self.chosen())
        buttons.append(self.go.text())
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(ft.PickListDialog, "exec", _exec)
    try:
        tab.use_existing_folders()
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline and not offered:
            v3_qapp.processEvents()
            time.sleep(0.02)
        v3_qapp.processEvents()
        assert offered and "School" in offered[0] and "School\\Math" in offered[0]
        assert not any("_dupes" in p for p in offered[0])
        # Nothing is made or moved, so the button says "Use", not "Add".
        assert buttons == [f"Use these {len(offered[0])} folders"]
        paths = [fd.path_of(a, n) for a in [fd.working_architecture(svc.config)] for n in a.nodes]
        assert "School" in paths and "School\\Math" in paths
        assert (app_paths.downloads_dir / "School" / "Math" / "hw1.pdf").exists()
    finally:
        win.close()
        svc.stop(timeout=1.0)


def test_folder_page_lists_recent_sorts_and_says_what_is_waiting(app_paths: AppPaths, v3_qapp) -> None:  # noqa: ANN001
    import time

    from download_sorter.ui.folders.page_parts import RecentFile

    win, svc = _window(app_paths, v3_qapp)
    tab = win.folders_tab
    try:
        tab._recent = {"documents": [RecentFile("Lease_2026.pdf", "x", "Documents\\PDF")]}
        tab.select_path("Documents")
        v3_qapp.processEvents()
        page = tab.page_folder
        assert page.recent.shown_names() == ["Lease_2026.pdf"] and page.recent.empty.isHidden()
        assert page.waiting.isHidden()

        tab._recent = {}
        page.refresh_preview()
        assert page.recent.shown_names() == []
        assert "as soon as they finish" in page.recent.empty.text() and not page.recent.empty.isHidden()

        (app_paths.downloads_dir / "Bill_2026.pdf").write_bytes(b"x")
        tab.scan_disk()
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline and not tab.preview_for("Documents")[0]:
            v3_qapp.processEvents()
        page.refresh_preview()
        assert not page.waiting.isHidden()
        assert page.waiting.title.text() == "1 file in Downloads belongs here"
        assert page.waiting.names.full == "Bill_2026.pdf" and page.waiting.button.text() == "Move it in"
    finally:
        win.close()
        svc.stop(timeout=1.0)


def test_a_type_folder_whose_files_went_into_its_folders_inside_is_not_called_empty(
    app_paths: AppPaths, v3_qapp  # noqa: ANN001
) -> None:
    from download_sorter.ui.folders.page_parts import folder_summary

    assert folder_summary(0) == "Empty for now"
    assert folder_summary(0, below=1833, folders=5) == "1,833 files in 5 folders"
    assert folder_summary(3, below=1, folders=1) == "3 files here and 1 more in 1 folder"
    assert folder_summary(1) == "1 file"
    assert folder_summary(0, missing=True) == "Not in Downloads yet"

    cfg = Config.with_starter_defaults()
    cfg.tutorial_completed = True
    cfg.settle_seconds = 0.0
    (app_paths.downloads_dir / "report.pdf").write_bytes(b"%PDF-1.4")
    win, svc = _window(app_paths, v3_qapp, cfg)
    try:
        assert len(svc.scan_top_level_now()["moved"]) == 1
        tab = win.folders_tab
        tab.scan_disk()
        v3_qapp.processEvents()
        assert tab.files_inside("Documents") == 0
        assert tab.files_below("Documents") == 1
        # It was sorted into Documents\PDF, so Documents lists it as recently sorted too.
        assert "report.pdf" in tab.recently_sorted("Documents")
        assert "report.pdf" in tab.recently_sorted(r"Documents\PDF")
    finally:
        win.close()
        svc.stop(timeout=1.0)
