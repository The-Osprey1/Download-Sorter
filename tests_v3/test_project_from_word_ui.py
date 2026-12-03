"""The New project sheet, the fix note on type folders, and the sidebar that points to them."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
import time

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QAbstractButton, QDialog, QLineEdit

from download_sorter import folder_designer as fd
from download_sorter.config import Config, save_config
from download_sorter.paths import AppPaths
from download_sorter.service import SorterService

pytestmark = pytest.mark.shipped_defaults

OLD = time.time() - 3600


def _images_with_lamp() -> Config:
    cfg = Config.new_install()
    cues = fd.folder_cues(cfg, "Images")
    return fd.set_cues(cfg, "Images", fd.FolderCues(extensions=cues.extensions, keywords=["lamp"])).config


def _window(app_paths: AppPaths, v3_qapp, cfg: Config):  # noqa: ANN001, ANN202
    from download_sorter.ui.main_window import MainWindow

    cfg.settle_seconds = 0.0
    save_config(cfg, app_paths)
    svc = SorterService(app_paths)
    win = MainWindow(svc)
    win.show()
    v3_qapp.processEvents()
    return win, svc


def _planner(svc: SorterService):  # noqa: ANN202
    def plan(folders, cfg, sources):  # noqa: ANN001, ANN202
        return svc.plan_fill(folders, cfg=cfg, sources=sources)

    return plan


def _search(sheet) -> None:  # noqa: ANN001
    sheet._timer.stop()  # noqa: SLF001 - skip the typing delay
    sheet._search()  # noqa: SLF001


@pytest.fixture
def lamp_files(app_paths: AppPaths, create_test_file: Callable[..., Path]) -> Path:
    root = app_paths.downloads_dir
    create_test_file("lamp_shade.stl", mtime=OLD)
    create_test_file("lamp_base.3mf", mtime=OLD)
    create_test_file("lamp-render.png", mtime=OLD, folder=root / "Other")
    create_test_file("benchy.stl", mtime=OLD)
    return root


def test_sheet_finds_files_and_fills_the_name_from_the_word(
    service_instance: SorterService, lamp_files: Path, v3_qapp  # noqa: ANN001
) -> None:
    from download_sorter.ui.folders.new_project_sheet import NewProjectSheet

    sheet = NewProjectSheet(Config.new_install(), lamp_files, _planner(service_instance))
    assert "Type a word" in sheet.found_line.text()
    assert not sheet.create_btn.isEnabled()
    sheet.word_edit.setText("lamp")
    assert sheet.name_edit.text() == "Lamp"
    _search(sheet)
    assert sheet.found_line.text() == "3 files have “lamp” in the name."
    rows = {sheet.found.topLevelItem(i).text(0): sheet.found.topLevelItem(i) for i in range(sheet.found.topLevelItemCount())}
    assert rows["lamp-render.png"].text(1) == "Everything else"
    assert rows["lamp-render.png"].text(2) == "Lamp › Images"
    assert rows["lamp_shade.stl"].text(1) == "Downloads"
    assert sheet.create_btn.text() == "Make project and move 3 files"
    rows["lamp_shade.stl"].setCheckState(0, Qt.CheckState.Unchecked)
    assert sheet.create_btn.text() == "Make project and move 2 files"
    # A name typed by hand is kept when the word changes.
    sheet.name_edit.setText("Desk Lamp")
    sheet.word_edit.setText("lamp, shade")
    assert sheet.name_edit.text() == "Desk Lamp"
    # Every button and text box can be announced.
    for w in sheet.findChildren(QAbstractButton) + sheet.findChildren(QLineEdit):
        assert w.text() or w.toolTip() or w.accessibleName()


def test_sheet_says_what_is_wrong(service_instance: SorterService, lamp_files: Path, v3_qapp) -> None:  # noqa: ANN001
    from download_sorter.ui.folders.new_project_sheet import NewProjectSheet

    cfg = fd.add_project(Config.new_install(), "Lamp", ["lamp"]).config
    sheet = NewProjectSheet(cfg, lamp_files, _planner(service_instance))
    sheet.word_edit.setText("lamp")
    _search(sheet)
    assert "already a project called Lamp" in sheet.problem.text()
    assert not sheet.create_btn.isEnabled()
    sheet.word_edit.setText("zz")
    _search(sheet)
    assert "three letters" in sheet.problem.text()


def test_an_existing_projects_word_lists_each_file_once(
    service_instance: SorterService, lamp_files: Path, v3_qapp, create_test_file: Callable[..., Path]  # noqa: ANN001
) -> None:
    from download_sorter.ui.folders.new_project_sheet import ROLE_FILE, NewProjectSheet

    cfg = fd.add_project(Config.new_install(), "Lamp", ["lamp"]).config
    create_test_file("lamp_arm.step", mtime=OLD, folder=lamp_files / "Projects" / "Lamp" / "CAD")
    sheet = NewProjectSheet(cfg, lamp_files, _planner(service_instance))
    sheet.word_edit.setText("lamp")
    _search(sheet)
    files = [sheet.found.topLevelItem(i).data(0, ROLE_FILE) for i in range(sheet.found.topLevelItemCount())]
    names = [Path(f).name for f in files if f]
    assert sorted(names) == sorted(set(names)), f"a file is listed twice: {names}"
    assert names.count("lamp_arm.step") == 1
    assert "4 files" in sheet.found_line.text()
    assert "already a project called Lamp" in sheet.problem.text()
    assert not sheet.create_btn.isEnabled()


def test_sheet_drops_a_search_for_old_input_and_after_closing(
    service_instance: SorterService, lamp_files: Path, v3_qapp, monkeypatch: pytest.MonkeyPatch  # noqa: ANN001
) -> None:
    from download_sorter.ui.folders import new_project_sheet as nps

    pending: list[tuple] = []
    monkeypatch.setattr(nps, "run_async", lambda work, done, *_a, **_k: pending.append((work, done)) or True)
    sheet = nps.NewProjectSheet(Config.new_install(), lamp_files, _planner(service_instance))
    sheet.word_edit.setText("lamp")
    _search(sheet)
    first = pending.pop(0)
    sheet.word_edit.setText("benchy")  # the word changes before the first result is back
    _search(sheet)
    first[1](first[0]())
    assert sheet._plan is None and not sheet.create_btn.isEnabled(), "a result for the old word is not used"
    work, done = pending.pop(0)
    sheet.reject()
    done(work())  # arrives after the sheet closed: no crash, nothing handed over
    assert sheet.approved_plan is None
    sheet.deleteLater()


def test_making_a_project_moves_only_the_ticked_files_and_undo_puts_them_back(
    app_paths: AppPaths, lamp_files: Path, v3_qapp, monkeypatch: pytest.MonkeyPatch  # noqa: ANN001
) -> None:
    from download_sorter.ui.folders import new_project_sheet

    def fake_exec(sheet) -> int:  # noqa: ANN001
        sheet.word_edit.setText("lamp")
        _search(sheet)
        for i in range(sheet.found.topLevelItemCount()):
            item = sheet.found.topLevelItem(i)
            if item.text(0) == "lamp_base.3mf":
                item.setCheckState(0, Qt.CheckState.Unchecked)
        sheet._create()  # noqa: SLF001
        return int(sheet.result())

    monkeypatch.setattr(new_project_sheet.NewProjectSheet, "exec", fake_exec)
    win, svc = _window(app_paths, v3_qapp, Config.new_install())
    try:
        tab = win.folders_tab
        tab.new_project()
        v3_qapp.processEvents()
        assert [p.name for p in svc.config.projects] == ["Lamp"]
        assert tab.selected_path() == "Projects\\Lamp"
        moved = {p.name for p in lamp_files.rglob("*") if p.is_file() and "Lamp" in str(p.parent)}
        assert moved == {"lamp_shade.stl", "lamp-render.png"}
        # The unticked file and the file without the word stay where they were.
        assert (lamp_files / "lamp_base.3mf").exists() and (lamp_files / "benchy.stl").exists()
        tab.last_undo()
        v3_qapp.processEvents()
        assert svc.config.projects == []
        assert (lamp_files / "lamp_shade.stl").exists() and (lamp_files / "Other" / "lamp-render.png").exists()
    finally:
        win.close()
        svc.stop(timeout=1.0)


def test_a_type_folder_with_a_word_gets_a_note_and_the_sidebar_points_to_it(app_paths: AppPaths, v3_qapp) -> None:  # noqa: ANN001
    from download_sorter.ui.folders.folders_tab import ROLE_CHECK, ROLE_PATH, ROLE_SECTION

    win, svc = _window(app_paths, v3_qapp, _images_with_lamp())
    try:
        tab = win.folders_tab
        heads = {str(tab.tree.topLevelItem(i).data(0, ROLE_SECTION)): tab.tree.topLevelItem(i) for i in range(tab.tree.topLevelItemCount())}
        assert heads["types"].text(0) == "Folders"
        assert heads["types"].data(0, ROLE_CHECK) == 1
        top = [heads["types"].child(j) for j in range(heads["types"].childCount())]
        # Folders not in Downloads yet sit one step in, under "Not made yet".
        top += [g.child(k) for g in top if g.data(0, ROLE_SECTION) for k in range(g.childCount())]
        rows = {str(item.data(0, ROLE_PATH)): item for item in top}
        assert rows["Images"].data(0, ROLE_CHECK) and not rows["Documents"].data(0, ROLE_CHECK)
        tab.open_next_check()
        v3_qapp.processEvents()
        card = tab.page_folder.fix_card
        assert tab.selected_path() == "Images" and card.isVisibleTo(tab)
        assert card.title.text() == "“Images” also sorts by name"
        assert card.now_text.text().startswith("Only images named “lamp”")
        assert [b.text() for b in (card.primary_btn, card.second_btn, card.keep_btn)] == [
            "Sort by type only",
            "Make “lamp” a project",
            "Keep it",
        ]
        card.primary_btn.click()
        v3_qapp.processEvents()
        assert fd.type_folder_checks(svc.config) == []
        assert not card.isVisibleTo(tab)
        assert tab.tree.topLevelItem(0).data(0, ROLE_CHECK) in (None, 0)
        tab.last_undo()
        v3_qapp.processEvents()
        assert [c.path for c in fd.type_folder_checks(svc.config)] == ["Images"]
        tab.select_path("Images")
        card.keep_btn.click()
        v3_qapp.processEvents()
        assert svc.config.kept_name_folders == ["Images"]
        assert not card.isVisibleTo(tab)
    finally:
        win.close()
        svc.stop(timeout=1.0)


def test_make_the_word_a_project_from_the_note(
    app_paths: AppPaths, v3_qapp, monkeypatch: pytest.MonkeyPatch, create_test_file: Callable[..., Path]  # noqa: ANN001
) -> None:
    from download_sorter.ui.folders import new_project_sheet

    root = app_paths.downloads_dir
    create_test_file("lamp_render.png", mtime=OLD, folder=root / "Images")
    seen: dict[str, str] = {}

    def fake_exec(sheet) -> int:  # noqa: ANN001
        seen["word"] = sheet.word_edit.text()
        seen["from"] = sheet.from_folder
        _search(sheet)
        sheet._create()  # noqa: SLF001
        return int(sheet.result())

    monkeypatch.setattr(new_project_sheet.NewProjectSheet, "exec", fake_exec)
    win, svc = _window(app_paths, v3_qapp, _images_with_lamp())
    try:
        tab = win.folders_tab
        tab.select_path("Images")
        tab.page_folder.fix_card.second_btn.click()
        v3_qapp.processEvents()
        assert seen == {"word": "lamp", "from": "Images"}
        assert [p.name for p in svc.config.projects] == ["Lamp"]
        assert fd.type_folder_checks(svc.config) == []
        assert not (root / "Images" / "lamp_render.png").exists()
    finally:
        win.close()
        svc.stop(timeout=1.0)


def test_picking_a_project_in_the_new_folder_sheet_opens_the_word_sheet(
    app_paths: AppPaths, v3_qapp, monkeypatch: pytest.MonkeyPatch  # noqa: ANN001
) -> None:
    from download_sorter.ui.folders import new_folder_sheet, new_project_sheet

    opened: list[str] = []

    def choose_project(sheet) -> int:  # noqa: ANN001
        sheet.choice_project.click()
        return int(sheet.result())

    monkeypatch.setattr(new_folder_sheet.NewFolderSheet, "exec", choose_project)
    monkeypatch.setattr(
        new_project_sheet.NewProjectSheet, "exec", lambda sheet: opened.append("project") or int(QDialog.DialogCode.Rejected)
    )
    win, svc = _window(app_paths, v3_qapp, Config.new_install())
    try:
        win.folders_tab.new_top_folder()
        for _ in range(3):
            v3_qapp.processEvents()
        assert opened == ["project"]
    finally:
        win.close()
        svc.stop(timeout=1.0)
