"""4.0.0-beta.5: two kinds of top folders, type folders and projects.

Projects live in one Projects folder, win over type folders, sort their files into
the same type folders inside, and can be marked done (put away in Projects\\Done,
no longer catching new files) with Undo. Setups saved by beta.4 keep working
without anything moving on its own.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from download_sorter import fixes
from download_sorter import folder_designer as fd
from download_sorter.architecture import FolderArchitecture
from download_sorter.config import Config, Project, save_config
from download_sorter.paths import AppPaths
from download_sorter.router import FileCandidate, evaluate
from download_sorter.service import SorterService


def _dest(cfg: Config, name: str) -> str:
    return fixes.dest_folder(evaluate(FileCandidate(name), cfg, include_trace=False))


def _lamp() -> Config:
    return fd.add_project(Config.new_install(), "Desk Lamp", ["lamp"]).config


def _old(path: Path) -> Path:
    t = time.time() - 120
    os.utime(path, (t, t))
    return path


# ---------------------------------------------------------------------------
# Routing
# ---------------------------------------------------------------------------
def test_projects_win_over_type_folders_and_sort_by_type_inside() -> None:
    cfg = _lamp()
    assert _dest(cfg, "lamp_base.stl") == "Projects\\Desk Lamp\\3D Models"
    assert _dest(cfg, "desk_lamp_wiring.pdf") == "Projects\\Desk Lamp\\Documents"
    assert _dest(cfg, "benchy.gcode").startswith("3D Models")
    # A type no folder takes lands loose in the project.
    assert _dest(cfg, "lamp.qqq") == "Projects\\Desk Lamp"


def test_projects_saved_by_beta4_keep_landing_loose() -> None:
    data = _lamp().to_dict()
    for p in data["projects"]:
        p.pop("by_type")
        p.pop("done")
    old = Config.from_dict(data)
    assert old.projects[0].by_type is False and old.projects[0].done is False
    assert _dest(old, "lamp_base.stl") == "Projects\\Desk Lamp"
    turned_on = fd.set_project_by_type(old, "Projects\\Desk Lamp", True).config
    assert _dest(turned_on, "lamp_base.stl") == "Projects\\Desk Lamp\\3D Models"


def test_done_projects_stop_catching_files_and_survive_a_save() -> None:
    change = fd.set_project_done(_lamp(), "Projects\\Desk Lamp", True)
    cfg = change.config
    # The whole folder moves in one step, never as a merge.
    assert change.project_move == ("Projects\\Desk Lamp", "Projects\\Done\\Desk Lamp")
    assert change.disk_moves == []
    assert change.selected_path == "Projects\\Done\\Desk Lamp"
    assert "Done" in change.message
    assert not _dest(cfg, "lamp_base.stl").startswith("Projects")
    again = Config.from_dict(cfg.to_dict())
    assert again.projects[0].done and again.projects[0].folder == "Projects\\Done\\Desk Lamp"
    back = fd.set_project_done(again, "Projects\\Done\\Desk Lamp", False)
    assert back.project_move == ("Projects\\Done\\Desk Lamp", "Projects\\Desk Lamp")
    assert _dest(back.config, "lamp_base.stl") == "Projects\\Desk Lamp\\3D Models"
    assert [p.name for p in fd.active_projects(back.config)] == ["Desk Lamp"]


# ---------------------------------------------------------------------------
# Folder edits
# ---------------------------------------------------------------------------
def test_folder_kinds_and_projects_stay_in_their_folder() -> None:
    cfg = _lamp()
    assert fd.folder_kind(cfg, "Projects\\Desk Lamp") == "project"
    assert fd.folder_kind(cfg, "Projects") == "projects"
    assert fd.folder_kind(cfg, "Images") == "type"
    assert "Mark done" in fd.why_cannot_move(cfg, "Projects\\Desk Lamp", "Images")
    assert "Only projects" in fd.why_cannot_move(cfg, "Images", "Projects")
    assert fd.why_cannot_move(cfg, "Projects", "Images")
    assert not any(fd.in_projects_area(t) for t in fd.merge_targets(cfg, "Images"))
    with pytest.raises(fd.DesignerError):
        fd.rename_folder(cfg, "Projects", "Stuff")
    with pytest.raises(fd.DesignerError):
        fd.add_folder(cfg, "projects")
    with pytest.raises(fd.DesignerError):
        fd.add_project(cfg, "Done", ["done"])


def test_renaming_a_project_renames_the_project_too() -> None:
    renamed = fd.rename_folder(_lamp(), "Projects\\Desk Lamp", "Floor Lamp").config
    assert [(p.name, p.folder) for p in renamed.projects] == [("Floor Lamp", "Projects\\Floor Lamp")]


def test_word_folders_can_become_projects_and_their_files_move_along() -> None:
    cfg = fd.add_folder(Config.new_install(), "Drone", "", fd.FolderCues(keywords=["drone"])).config
    assert fd.can_become_project(cfg, "Drone")
    change = fd.make_project(cfg, "Drone")
    assert change.project_move == ("Drone", "Projects\\Drone")
    project = fd.project_at(change.config, "Projects\\Drone")
    assert project is not None and project.keywords == ["drone"]
    assert fd.find_node(fd.working_architecture(change.config), "Drone") is None
    # Files already there keep their place: no type folders until asked.
    assert _dest(change.config, "drone_arm.stl") == "Projects\\Drone"
    assert not fd.can_become_project(change.config, "Images")


def test_folders_inside_projects_are_not_offered_as_type_folders() -> None:
    scanned = FolderArchitecture()
    scanned.ensure_path_chain("Projects\\Desk Lamp\\3D Models")
    scanned.ensure_path_chain("School")
    found = fd.new_folders_in(_lamp(), scanned)
    assert "School" in found and not any(p.startswith("Projects") for p in found)


# ---------------------------------------------------------------------------
# On disk
# ---------------------------------------------------------------------------
def test_new_project_fills_by_type_and_find_projects_pulls_from_its_folder(app_paths: AppPaths) -> None:
    cfg = Config.new_install()
    cfg.settle_seconds = 0.0
    save_config(cfg, app_paths)
    svc = SorterService(app_paths)
    root = app_paths.downloads_dir
    try:
        for name in ("lamp_base.stl", "lamp_notes.pdf", "other.stl"):
            (root / name).write_bytes(b"x")
            _old(root / name)
        models = root / "3D Models"
        models.mkdir()
        (models / "drone_arm.stl").write_bytes(b"x")
        _old(models / "drone_arm.stl")
        change = fd.add_project(svc.config, "Desk Lamp", ["lamp"])
        svc.config = change.config
        res = svc.fill_folder_on_disk(change.fill_path)
        assert res["moved_count"] == 2
        # On Windows this is Projects\Desk Lamp\3D Models; on Linux the backslashes stay in one name.
        assert any("3D Models" in str(p) and "Desk Lamp" in str(p) for p in root.rglob("lamp_base.stl"))
        assert (root / "other.stl").exists()
        found = fd.add_projects_from(svc.config, "3D Models", [("Drone", ["drone"])])
        assert found.fill_from == ["3D Models"] and found.fill_paths == ["Projects\\Drone"]
        svc.config = found.config
        moved = svc.fill_folder_on_disk("Projects\\Drone", also_from=found.fill_from)
        assert moved["moved_count"] == 1
        assert not (models / "drone_arm.stl").exists()
    finally:
        svc.stop(timeout=1.0)


# ---------------------------------------------------------------------------
# The Folders screen
# ---------------------------------------------------------------------------
def _window(app_paths: AppPaths, v3_qapp, cfg: Config):  # noqa: ANN001, ANN202
    from download_sorter.ui.main_window import MainWindow

    cfg.settle_seconds = 0.0
    save_config(cfg, app_paths)
    svc = SorterService(app_paths)
    win = MainWindow(svc)
    win.show()
    v3_qapp.processEvents()
    return win, svc


def _sections(tab) -> dict[str, list[str]]:  # noqa: ANN001
    from download_sorter.ui.folders.folders_tab import ROLE_PATH, ROLE_SECTION

    out: dict[str, list[str]] = {}
    for i in range(tab.tree.topLevelItemCount()):
        head = tab.tree.topLevelItem(i)
        out[str(head.data(0, ROLE_SECTION))] = [
            str(head.child(j).data(0, ROLE_PATH)) for j in range(head.childCount()) if head.child(j).data(0, ROLE_PATH)
        ]
    return out


def test_sidebar_groups_by_type_projects_and_done(app_paths: AppPaths, v3_qapp) -> None:  # noqa: ANN001
    cfg = _lamp()
    cfg = fd.add_project(cfg, "Drone Frame", ["drone"]).config
    cfg = fd.set_project_done(cfg, "Projects\\Drone Frame", True).config
    win, svc = _window(app_paths, v3_qapp, cfg)
    try:
        tab = win.folders_tab
        sections = _sections(tab)
        assert list(sections) == ["types", "projects", "done"]
        assert sections["projects"] == ["Projects\\Desk Lamp"]
        assert sections["done"] == ["Projects\\Done\\Drone Frame"]
        assert not any(fd.in_projects_area(p) for p in sections["types"])
        tab.select_path("Projects\\Desk Lamp")
        v3_qapp.processEvents()
        from download_sorter.ui.folders.folders_tab import PAGE_PROJECT

        assert tab.stack.currentIndex() == PAGE_PROJECT
        page = tab.page_project
        assert page.done_btn.text() == "Mark done"
        page.done_btn.click()
        v3_qapp.processEvents()
        assert svc.config.projects[0].done or any(p.done for p in svc.config.projects if p.name == "Desk Lamp")
        assert _sections(tab)["projects"] == []
        assert page.done_btn.text() == "Bring back"
        tab.last_undo()
        v3_qapp.processEvents()
        assert not next(p for p in svc.config.projects if p.name == "Desk Lamp").done
    finally:
        win.close()
        svc.stop(timeout=1.0)


def test_tester_says_the_project_wins(app_paths: AppPaths, v3_qapp) -> None:  # noqa: ANN001
    win, svc = _window(app_paths, v3_qapp, _lamp())
    try:
        tab = win.folders_tab
        tab.tester.setText("lamp_base.stl")
        v3_qapp.processEvents()
        assert "Desk Lamp" in tab.tester_result.text()
        assert "the project wins over" in tab.tester_reason.text()
    finally:
        win.close()
        svc.stop(timeout=1.0)


def test_new_folder_sheet_previews_and_makes_both_kinds(app_paths: AppPaths, v3_qapp) -> None:  # noqa: ANN001
    from download_sorter.ui.folders.new_folder_sheet import KIND_PROJECT, KIND_TYPE, NewFolderSheet

    cfg = Config.new_install()
    loose = [FileCandidate(n) for n in ("lamp_shade.stl", "lamp_base.3mf", "logo_cut.dxf", "invoice.pdf")]
    sheet = NewFolderSheet(cfg, loose, start=KIND_PROJECT)
    sheet.project_name.setText("Desk Lamp")
    sheet._update_preview()  # noqa: SLF001 - skip the typing delay
    # With no word typed, the last word of the name is used.
    assert sheet.preview_count() == 2
    assert "Make it and move 2 files" == sheet.create_btn.text()
    items = [sheet.project_preview.item(i).text() for i in range(sheet.project_preview.count())]
    assert any("Desk Lamp › 3D Models" in t for t in items)
    sheet._create()  # noqa: SLF001
    assert sheet.kind == KIND_PROJECT and sheet.words == ["lamp"]

    sheet = NewFolderSheet(cfg, loose, start=KIND_TYPE)
    sheet.type_name.setText("Laser")
    assert not sheet.create_btn.isEnabled() or not sheet._picked_exts()  # noqa: SLF001
    sheet._extra_exts = [".dxf"]  # noqa: SLF001
    sheet._build_chips()  # noqa: SLF001
    sheet._chips[".dxf"][0].setChecked(True)  # noqa: SLF001
    sheet._update_preview()  # noqa: SLF001
    assert sheet.preview_count() == 1 and "logo_cut.dxf" in sheet.type_preview.text()
    sheet._create()  # noqa: SLF001
    assert sheet.kind == KIND_TYPE and sheet.extensions == [".dxf"] and sheet.name == "Laser"


def test_project_dataclass_new_defaults() -> None:
    p = Project(name="Lamp", keywords=["lamp"])
    assert p.by_type and not p.done and p.catches_files
