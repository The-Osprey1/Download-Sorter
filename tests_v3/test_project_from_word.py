"""A new project from one word: find every file with it in Downloads, show where each goes.

The search looks at loose files, the app's own sorted folders and Other, never
inside folders of the person's own. The moves are planned by the shared planner
(``SorterService.plan_fill``). Files already in a project, held 3D print files and
files still being saved are shown but stay where they are.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
import time

import pytest

from download_sorter import folder_designer as fd
from download_sorter import project_finder as pf
from download_sorter.config import Config
from download_sorter.move_plan import MovePlan
from download_sorter.paths import AppPaths
from download_sorter.service import SorterService

pytestmark = pytest.mark.shipped_defaults

OLD = time.time() - 3600


def _names(found: list[pf.FoundFile]) -> list[str]:
    return sorted(f.name for f in found)


@pytest.fixture
def planner(service_instance: SorterService) -> pf.Planner:
    def plan(folders: list[str], cfg: Config, sources: list[Path]) -> MovePlan:
        return service_instance.plan_fill(folders, cfg=cfg, sources=sources)

    return plan


def _gather(root: Path, cfg: Config, name: str, words: list[str] | str, planner: pf.Planner) -> pf.GatherPlan:
    change = fd.add_project(cfg, name, words)
    return pf.plan_gather(root, change.config, change.selected_path, words, planner=planner)


@pytest.fixture
def downloads(app_paths: AppPaths, create_test_file: Callable[..., Path]) -> Path:
    root = app_paths.downloads_dir
    create_test_file("lamp_shade.stl", mtime=OLD)
    create_test_file("Lamp manual.pdf", mtime=OLD, folder=root / "Documents" / "PDF")
    create_test_file("lamp-render.png", mtime=OLD, folder=root / "Images" / "PNG")
    create_test_file("lamp_notes.xyz", mtime=OLD, folder=root / "Other")
    create_test_file("clamp_spec.pdf", mtime=OLD)  # "lamp" inside another word
    create_test_file("benchy.stl", mtime=OLD)
    create_test_file("lamp_old.png", mtime=OLD, folder=root / "My own stuff")
    create_test_file("lamp_copy.png", mtime=OLD, folder=root / "Duplicates")
    create_test_file("lamp_hidden.png", mtime=OLD, folder=root / ".staging" / "x")
    return root


def test_finds_files_everywhere_the_app_sorts(downloads: Path) -> None:
    files, in_projects, capped = pf.find_word_files(downloads, Config.new_install(), "lamp")
    assert sorted((p.name, at) for p, at in files) == [
        ("Lamp manual.pdf", "Documents\\PDF"),
        ("lamp-render.png", "Images\\PNG"),
        ("lamp_notes.xyz", "Other"),
        ("lamp_shade.stl", ""),
    ]
    assert in_projects == [] and not capped


def test_plan_shows_the_project_folder_each_file_goes_to(downloads: Path, planner: pf.Planner) -> None:
    plan = _gather(downloads, Config.new_install(), "Lamp", ["lamp"], planner)
    assert plan.folder == "Projects\\Lamp"
    to = {f.name: f.to for f in plan.moving}
    assert to == {
        "Lamp manual.pdf": "Projects\\Lamp\\Documents",
        "lamp-render.png": "Projects\\Lamp\\Images",
        "lamp_notes.xyz": "Projects\\Lamp",
        "lamp_shade.stl": "Projects\\Lamp\\3D Models",
    }
    assert plan.held == [] and plan.staying == []


def test_the_preview_matches_real_sorting_after_the_project_is_made(downloads: Path, planner: pf.Planner) -> None:
    from download_sorter.router import candidate_from_path, evaluate

    cfg = Config.new_install()
    plan = _gather(downloads, cfg, "Lamp", ["lamp"], planner)
    made = fd.add_project(cfg, "Lamp", ["lamp"]).config
    for f in plan.moving:
        dec = evaluate(candidate_from_path(f.path), made, include_trace=False)
        assert fd.norm_path(str(dec.relative_dest.parent)) == f.to


def test_files_already_in_a_project_stay(
    downloads: Path, create_test_file: Callable[..., Path], planner: pf.Planner
) -> None:
    cfg = fd.add_project(Config.new_install(), "Desk", ["desk"]).config
    create_test_file("desk_lamp.step", mtime=OLD, folder=downloads / "Projects" / "Desk" / "CAD")
    create_test_file("desk_lamp_arm.stl", mtime=OLD)
    plan = _gather(downloads, cfg, "Lamp", ["lamp"], planner)
    staying = {f.name: f.note for f in plan.staying}
    assert staying["desk_lamp.step"] == "Stays in Desk, the project it’s already in"
    # A loose file with both words goes to the older project, so it isn't promised here.
    assert staying["desk_lamp_arm.stl"] == "Has a word from Desk too, so it goes there"
    assert "desk_lamp_arm.stl" not in _names(plan.moving)


def test_a_taken_name_is_not_added_twice_so_no_file_is_listed_twice(
    downloads: Path, create_test_file: Callable[..., Path], planner: pf.Planner
) -> None:
    cfg = fd.add_project(Config.new_install(), "Lamp", ["lamp"]).config
    create_test_file("lamp_arm.step", mtime=OLD, folder=downloads / "Projects" / "Lamp" / "CAD")
    for name in ("Lamp", "lamp"):
        assert len(pf.trial_config(cfg, name, ["lamp"]).projects) == 1
    plan = pf.plan_gather(downloads, pf.trial_config(cfg, "Lamp", "lamp"), "Projects\\Lamp", "lamp", planner=planner)
    rows = [str(f.path) for f in plan.moving + plan.back + plan.held + plan.staying]
    assert len(rows) == len(set(rows)) == plan.found
    assert [f.name for f in plan.staying] == ["lamp_arm.step"]


def test_held_files_show_on_their_own_line(
    downloads: Path, create_test_file: Callable[..., Path], planner: pf.Planner
) -> None:
    cfg = Config.new_install()
    cfg.hold_3mf_enabled, cfg.hold_3mf_days = True, 3
    create_test_file("lamp_base.3mf", mtime=OLD)
    create_test_file("lamp_new.pdf")
    plan = _gather(downloads, cfg, "Lamp", "lamp", planner)
    assert sorted((f.name, f.note) for f in plan.held) == [
        ("lamp_base.3mf", "Kept in Downloads for 3 days for your slicer"),
        ("lamp_new.pdf", "Still being saved"),
    ]
    assert "lamp_base.3mf" not in _names(plan.moving)


def test_only_the_ticked_moves_are_handed_over(downloads: Path, planner: pf.Planner) -> None:
    plan = _gather(downloads, Config.new_install(), "Lamp", "lamp", planner)
    keep = [str(f.path) for f in plan.moving if f.name.endswith(".png")]
    approved = plan.approved(keep)
    assert approved is not None and [m.filename for m in approved.moves] == ["lamp-render.png"]
    assert approved.folders == ["Projects\\Lamp"]


def test_short_or_empty_words_find_nothing(downloads: Path, planner: pf.Planner) -> None:
    cfg = Config.new_install()
    for words in ("", "la", ["  "]):
        plan = pf.plan_gather(downloads, pf.trial_config(cfg, "Lamp", words), "Projects\\Lamp", words, planner=planner)
        assert plan.found == 0 and plan.plan is None


def test_a_huge_folder_stops_the_search_and_says_so(downloads: Path) -> None:
    files, _in_projects, capped = pf.find_word_files(downloads, Config.new_install(), "lamp", limit=2)
    assert capped and len(files) <= 2


def test_nothing_on_disk_changes(downloads: Path, planner: pf.Planner) -> None:
    before = sorted(p.relative_to(downloads) for p in downloads.rglob("*"))
    _gather(downloads, Config.new_install(), "Lamp", "lamp", planner)
    assert sorted(p.relative_to(downloads) for p in downloads.rglob("*")) == before
