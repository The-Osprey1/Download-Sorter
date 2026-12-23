"""4.0.0-beta.4: fixing wrong sorts, projects, teaching a folder from Other, and the type-folder repair."""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from download_sorter import fixes
from download_sorter import folder_designer as fd
from download_sorter.architecture import apply_architecture_to_config, architecture_from_config
from download_sorter.config import KNOWN_REPAIRS, Config, Project, save_config
from download_sorter.fs_ops import undo_batch
from download_sorter.paths import AppPaths
from download_sorter.router import FileCandidate, evaluate
from download_sorter.service import SorterService


def _dest(cfg: Config, name: str, url: str = "") -> str:
    dec = evaluate(FileCandidate(name, source_url=url), cfg, include_trace=False)
    return fixes.dest_folder(dec)


def _old(path: Path) -> Path:
    t = time.time() - 120
    os.utime(path, (t, t))
    return path


def _write(folder: Path, name: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    f = folder / name
    f.write_bytes(b"x")
    return _old(f)


def _find(root: Path, name: str) -> Path | None:
    hits = [p for p in root.rglob(name) if p.is_file()]
    return hits[0] if hits else None


def _rel_parts(root: Path, path: Path) -> list[str]:
    """Folder parts under ``root``, splitting Windows-style names on Linux too."""
    rel = path.parent.relative_to(root)
    return [x for part in rel.parts for x in part.split("\\") if x]


# ---------------------------------------------------------------------------
# Projects
# ---------------------------------------------------------------------------
def test_projects_come_before_rules_and_types_and_survive_a_save() -> None:
    cfg = Config.new_install()
    assert _dest(cfg, "lamp_base_v3.step") == "3D Models\\STEP"  # CAD lives inside 3D Models
    cfg, project = fixes.add_project(cfg, "Lamp", "lamp, shade")
    assert project.folder == "Projects\\Lamp"
    for name in ("lamp_base_v3.step", "lamp_shade_layers.svg", "Shade-wiring.pdf"):
        assert _dest(cfg, name).startswith("Projects\\Lamp\\"), name  # sorted by type inside (beta.5)
    assert not _dest(cfg, "benchy.3mf").startswith("Projects")
    again = Config.from_dict(cfg.to_dict())
    assert [p.name for p in again.projects] == ["Lamp"] and again.projects[0].keywords == ["lamp", "shade"]


def test_project_names_and_words_are_checked() -> None:
    cfg = Config.new_install()
    assert "name" in fixes.check_project(cfg, "", ["lamp"])
    assert "word" in fixes.check_project(cfg, "Lamp", [])
    assert "three" in fixes.check_project(cfg, "Lamp", ["ab"])
    cfg, _ = fixes.add_project(cfg, "Lamp", ["lamp"])
    with pytest.raises(fixes.FixError):
        fixes.add_project(cfg, "lamp", ["desk"])
    cfg = fixes.update_project(cfg, "Lamp", "lamp, desk")
    assert cfg.projects[0].keywords == ["lamp", "desk"]
    cfg = fixes.remove_project(cfg, "Lamp")
    assert not cfg.projects


def test_removing_or_renaming_the_project_folder_follows_the_project() -> None:
    cfg, _ = fixes.add_project(Config.new_install(), "Lamp", ["lamp"])
    assert fd.find_node(fd.working_architecture(cfg), "Projects\\Lamp") is not None
    renamed = fd.rename_folder(cfg, "Projects\\Lamp", "Desk Lamp").config
    assert renamed.projects[0].folder == "Projects\\Desk Lamp"
    removed = fd.remove_folder(cfg, "Projects").config
    assert not removed.projects


def test_suggest_project_picks_the_shared_word() -> None:
    name, words = fixes.suggest_project("lamp_shade_layers.svg", ["lamp_base.step", "lamp_wiring.pdf", "box.svg"])
    assert name == "Lamp" and "lamp" in words
    assert fixes.project_matches(["lamp"], ["lamp_base.step", "box.svg"]) == ["lamp_base.step"]


# ---------------------------------------------------------------------------
# Review plan and rules from fixes
# ---------------------------------------------------------------------------
def test_unclear_types_ask_once_per_folder_and_name_hints_are_explained() -> None:
    cfg = Config.new_install()
    cfg.rules.insert(
        0,
        fixes.RuleOption("x", keywords=["statement"], extensions=[".ofx"]).rule("Finance"),
    )
    names = ["spoilboard.nc", "logo.nc", "coaster.nc", "Statement_Oct2026.pdf", "photo.png", "walnut.crv"]
    decisions = [(FileCandidate(n), evaluate(FileCandidate(n), cfg, include_trace=False)) for n in names]
    items = {it.filename: it for it in fixes.build_plan(decisions, cfg)}
    flagged = [n for n in names if items[n].unsure]
    assert flagged.count("spoilboard.nc") == 1 and "logo.nc" not in flagged and "coaster.nc" not in flagged
    assert "2 more .nc files go there too" in items["spoilboard.nc"].why
    assert "statement" in items["Statement_Oct2026.pdf"].why and "Finance" in items["Statement_Oct2026.pdf"].why
    assert not items["photo.png"].unsure and not items["walnut.crv"].unsure


def test_always_makes_a_rule_that_beats_the_built_in_sorting_and_finds_look_alikes() -> None:
    cfg = Config.new_install()
    opts = fixes.rule_options("spoilboard.nc", "https://sienci.com/x")
    assert [o.label for o in opts][:2] == [".nc files", ".nc files from sienci.com"]
    cfg2, rule = fixes.add_fix_rule(cfg, opts[0], "CNC")
    assert cfg2.rules[0] is not None and cfg2.rules[0].id == rule.id
    assert _dest(cfg2, "anything.nc") == "CNC"
    assert fixes.rule_sentence(rule) == "Put .nc files in CNC"
    # The same fix again replaces the old rule instead of stacking a second one.
    cfg3, _ = fixes.add_fix_rule(cfg2, opts[0], "Woodshop")
    assert sum(1 for r in cfg3.rules if r.id.startswith(fixes.FIX_RULE_PREFIX)) == 1
    assert _dest(cfg3, "anything.nc") == "Woodshop"
    items = [fixes.PlanItem(path=n, filename=n, dest="3D Models") for n in ("a.nc", "b.nc", "c.stl")]
    assert [i.filename for i in fixes.similar_items(items, opts[0], "CNC", skip=items[0])] == ["b.nc"]
    words = fixes.rule_options("Statement_Oct2026.pdf", "https://chase.com")
    assert words[0].label == "files named “statement”"


def test_rules_can_change_folder_and_be_deleted() -> None:
    cfg, rule = fixes.add_fix_rule(Config.new_install(), fixes.RuleOption(".nc files", extensions=[".nc"]), "CNC")
    cfg = fixes.set_rule_destination(cfg, rule.id, "Woodshop")
    assert _dest(cfg, "a.nc") == "Woodshop"
    assert rule.id in {r.id for r in fixes.user_rules(cfg)}
    cfg = fixes.delete_rule(cfg, rule.id)
    assert rule.id not in {r.id for r in cfg.rules}


# ---------------------------------------------------------------------------
# Service: tidy exactly the reviewed plan, refile, fill from Other
# ---------------------------------------------------------------------------
def _service(app_paths: AppPaths, cfg: Config | None = None) -> SorterService:
    cfg = cfg or Config.new_install()
    cfg.settle_seconds = 0.0
    save_config(cfg, app_paths)
    return SorterService(app_paths)


def test_tidy_moves_exactly_what_the_review_says(app_paths: AppPaths) -> None:
    dl = app_paths.downloads_dir
    a = _write(dl, "spoilboard.nc")
    b = _write(dl, "notes.pdf")
    c = _write(dl, "not_in_plan.zip")
    svc = _service(app_paths)
    try:
        res = svc.tidy_planned({str(a): "CNC", str(b): "Documents"})
        assert len(res["moved"]) == 2
        assert (dl / "CNC" / "spoilboard.nc").is_file()
        assert (dl / "Documents" / "notes.pdf").is_file()
        assert c.is_file(), "a file the review did not show stays put"
        undo = undo_batch(svc.db, res["batch_id"])
        assert undo["restored"] == 2 and a.is_file() and b.is_file()
    finally:
        svc.stop(timeout=1.0)


def test_move_to_refiles_a_sorted_file_with_undo(app_paths: AppPaths) -> None:
    dl = app_paths.downloads_dir
    f = _write(dl / "Images", "lamp_shade.svg")
    svc = _service(app_paths)
    try:
        res = svc.refile([f], "CAD")
        assert res["moved_count"] == 1 and (dl / "CAD" / "lamp_shade.svg").is_file()
        assert undo_batch(svc.db, res["batch_id"])["restored"] == 1
        assert f.is_file()
        outside = app_paths.data_dir / "elsewhere.txt"
        outside.write_text("x")
        assert svc.refile([outside], "CAD")["moved_count"] == 0 and outside.is_file()
    finally:
        svc.stop(timeout=1.0)


def test_adding_a_type_to_a_folder_pulls_those_files_out_of_other(app_paths: AppPaths) -> None:
    dl = app_paths.downloads_dir
    crv = [_write(dl / "Other", f"sign_{i}.crv") for i in range(3)]
    keep = _write(dl / "Other", "mystery.qqq")
    cfg = fd.add_folder(Config.new_install(), "Woodshop").config
    svc = _service(app_paths, cfg)
    try:
        change = fd.set_cues(svc.config, "Woodshop", fd.FolderCues(extensions=[".crv"]))
        assert change.fill_path == "Woodshop"
        svc.update_config(change.config)
        res = svc.execute_move_plan(svc.plan_fill("Woodshop"))
        assert res["moved_count"] == 3
        assert all((dl / "Woodshop" / p.name).is_file() for p in crv)
        assert keep.is_file()
        assert undo_batch(svc.db, res["batch_id"])["restored"] == 3
        assert all(p.is_file() for p in crv)
    finally:
        svc.stop(timeout=1.0)


# ---------------------------------------------------------------------------
# One-time repair of dropped type subfolders
# ---------------------------------------------------------------------------
def _broken_setup() -> Config:
    cfg = Config.new_install()
    cfg.repairs_done = []
    arch = architecture_from_config(cfg)
    arch.nodes = [n for n in arch.nodes if not (n.tier == 2 and n.name in ("PNG", "CNC"))]
    return apply_architecture_to_config(arch, cfg)


def test_new_installs_need_no_repair_and_old_setups_get_one() -> None:
    from download_sorter import repairs

    assert set(KNOWN_REPAIRS) <= set(Config.new_install().repairs_done)
    broken = _broken_setup()
    assert _dest(broken, "a.png") == "Images"
    fixed, restored = repairs.restore_type_subfolders(broken)
    assert {r.path for r in restored} == {"Images\\PNG", "3D Models\\CNC"}
    assert _dest(fixed, "a.png") == "Images\\PNG" and _dest(fixed, "a.nc") == "3D Models\\CNC"
    assert not repairs.needs_type_subfolder_repair(fixed)
    # Runs once: a later check finds nothing to do.
    assert repairs.restore_type_subfolders(fixed)[1] == []


def test_repair_leaves_types_the_person_moved_on_purpose() -> None:
    from download_sorter import repairs

    broken = _broken_setup()
    broken.category_map[".png"] = "Pictures"
    _fixed, restored = repairs.restore_type_subfolders(broken)
    assert "Images\\PNG" not in {r.path for r in restored}


def test_startup_repair_moves_loose_files_into_the_restored_folders(app_paths: AppPaths) -> None:
    dl = app_paths.downloads_dir
    png = _write(dl / "Images", "shot.png")
    jpg = _write(dl / "Images", "photo.jpg")
    svc = _service(app_paths, _broken_setup())
    try:
        res = svc.run_startup_repairs()
        assert "Images\\PNG" in res["restored"]
        # The startup repair changes settings only; moving files is a separate, previewed step.
        assert res["moved_count"] == 0 and png.is_file()
        plan = svc.plan_repair_moves(res["restored"])
        assert [m.filename for m in plan.moves] == ["shot.png"]
        res = svc.execute_move_plan(plan)
        assert res["moved_count"] == 1
        moved = _find(dl, "shot.png")
        assert moved is not None and _rel_parts(dl, moved) == ["Images", "PNG"]
        assert jpg.is_file(), "types that were never dropped are left alone"
        assert svc.run_startup_repairs()["restored"] == []
        assert undo_batch(svc.db, res["batch_id"])["restored"] == 1 and png.is_file()
    finally:
        svc.stop(timeout=1.0)


# ---------------------------------------------------------------------------
# Screens
# ---------------------------------------------------------------------------
def test_review_dialog_marks_unsure_files_and_turns_a_fix_into_a_rule(v3_qapp) -> None:  # noqa: ANN001
    from download_sorter.ui.folders.tidy_review import TidyReviewDialog

    items = [
        fixes.PlanItem(path="/d/a.nc", filename="a.nc", dest="3D Models", why=".nc files can be either."),
        fixes.PlanItem(path="/d/b.nc", filename="b.nc", dest="3D Models"),
        fixes.PlanItem(path="/d/c.pdf", filename="c.pdf", dest="Documents"),
    ]
    saved: list[tuple[str, str]] = []

    def _save(opt: fixes.RuleOption, dest: str) -> str:
        saved.append((opt.label, dest))
        return ""

    dlg = TidyReviewDialog(items, folders=["3D Models", "CNC", "Documents"], save_rule=_save, save_project=lambda n, w: "")
    try:
        assert [it.filename for it in dlg.unsure_items()] == ["a.nc"]
        assert dlg.unsure_box.isVisibleTo(dlg)
        dlg.move_items([0], "CNC")
        v3_qapp.processEvents()
        assert dlg.ask.kind == "rule"
        dlg._on_answer("always", fixes.rule_options("a.nc")[0])
        assert saved == [(".nc files", "CNC")]
        assert dlg.ask.kind == "similar"
        dlg._on_answer("similar", None)
        v3_qapp.processEvents()
        plan = dlg.plan()
        assert plan["/d/a.nc"] == "CNC" and plan["/d/b.nc"] == "CNC" and plan["/d/c.pdf"] == "Documents"
        assert not dlg.unsure_items()
        assert items[1].by_rule and items[0].fixed
    finally:
        dlg.close()


def test_review_dialog_starts_a_project_from_one_file(v3_qapp) -> None:  # noqa: ANN001
    from download_sorter.ui.folders.tidy_review import TidyReviewDialog

    items = [
        fixes.PlanItem(path="/d/lamp_shade.svg", filename="lamp_shade.svg", dest="Images"),
        fixes.PlanItem(path="/d/lamp_base.step", filename="lamp_base.step", dest="CAD"),
        fixes.PlanItem(path="/d/box.stl", filename="box.stl", dest="3D Models"),
    ]
    made: list[tuple[str, list[str]]] = []
    dlg = TidyReviewDialog(items, save_rule=lambda o, d: "", save_project=lambda n, w: made.append((n, w)) or "")
    try:
        dlg.start_project(0)
        assert dlg.ask.kind == "project" and dlg.ask.name_field.text() == "Lamp"
        assert dlg.ask.project_words() == ["lamp"]
        dlg._on_answer("project", ("Lamp", ["lamp"]))
        plan = dlg.plan()
        assert made == [("Lamp", ["lamp"])]
        assert plan["/d/lamp_shade.svg"] == plan["/d/lamp_base.step"] == "Projects\\Lamp"
        assert plan["/d/box.stl"] == "3D Models"
    finally:
        dlg.close()


def test_folders_tab_review_saves_rules_and_projects_into_settings(app_paths: AppPaths, v3_qapp) -> None:  # noqa: ANN001
    from download_sorter.ui.main_window import MainWindow

    svc = _service(app_paths)
    win = MainWindow(svc)
    try:
        tab = win.folders_tab
        assert tab.save_fix_rule(fixes.RuleOption(".nc files", extensions=[".nc"]), "Documents") == ""
        assert _dest(svc.config, "x.nc") == "Documents"
        assert tab.save_project("Lamp", ["lamp"]) == ""
        assert "There is already" in tab.save_project("Lamp", ["lamp"])
        # Inside a project, a type file follows the person's own type rule (.nc -> Documents).
        assert _dest(svc.config, "lamp.nc") == "Projects\\Lamp\\Documents"
        win.settings.rules_page.refresh()
        v3_qapp.processEvents()
        from PySide6.QtWidgets import QLabel

        texts = [w.text() for w in win.settings.rules_page.findChildren(QLabel) if w.isVisibleTo(win.settings.rules_page) or True]
        assert any(t.startswith("Put .nc files in Documents") for t in texts)
        assert any("Projects › Lamp" in t for t in texts)
        assert "Projects\\Lamp" in tab.move_targets()
        tab.last_undo()
        assert not svc.config.projects
    finally:
        win.close()
        svc.stop(timeout=1.0)


def test_project_dataclass_defaults_its_folder() -> None:
    assert Project(name="Desk lamp", keywords=["lamp"]).folder == "Projects\\Desk lamp"


def _own_gcode_setup() -> Config:
    """Like the owner's PC: Code\\G-Code of their own, plus 3D Models still listing G-code."""
    from download_sorter.architecture import ArchNode

    cfg = Config.new_install()
    cfg.repairs_done = [r for r in cfg.repairs_done if r != "own-type-folders-1"]
    arch = architecture_from_config(cfg)
    tops = {n.name: n for n in arch.nodes_in_tier(1)}
    models = tops["3D Models"]
    gexts = [".gcode", ".bgcode", ".gco", ".g"]
    models.extensions = list(dict.fromkeys([*models.extensions, *gexts]))
    if not any(n.parent_id == models.id and n.name == "G-Code" for n in arch.nodes):
        arch.nodes.append(ArchNode(id="t2-m-gc", name="G-Code", tier=2, parent_id=models.id, extensions=list(gexts)))
    code = tops.get("Code")
    if code is None:
        code = ArchNode(id="t1-code", name="Code", tier=1, extensions=[".py"])
        arch.nodes.append(code)
    arch.nodes.append(ArchNode(id="t2-c-gc", name="G-Code", tier=2, parent_id=code.id, extensions=list(gexts)))
    arch.tier_count = max(arch.tier_count, 2)
    return apply_architecture_to_config(arch, cfg)


def test_own_type_folder_becomes_the_only_home_for_its_types() -> None:
    from download_sorter import repairs

    cfg = _own_gcode_setup()
    assert repairs.needs_own_type_folder_repair(cfg)
    fixed, moved = repairs.use_own_type_folders(cfg, can_drop=lambda _p: True)
    assert ".gcode" in moved
    assert _dest(fixed, "benchy.gcode") == "Code\\G-Code"
    assert not fixed.category_map.get(".gcode", "").startswith("3D Models")
    arch = architecture_from_config(fixed)
    paths = {arch.node_relative_path(n.id): n for n in arch.nodes}
    assert ".gcode" not in paths["3D Models"].extensions
    assert "3D Models\\G-Code" not in paths, "the empty built-in copy is dropped when it is not on disk"
    assert ".stl" in paths["3D Models"].extensions, "other types stay"
    assert not repairs.needs_own_type_folder_repair(fixed)


def test_own_type_folder_keeps_a_built_in_folder_that_is_on_disk() -> None:
    from download_sorter import repairs

    fixed, _moved = repairs.use_own_type_folders(_own_gcode_setup(), can_drop=lambda _p: False)
    arch = architecture_from_config(fixed)
    paths = {arch.node_relative_path(n.id): n for n in arch.nodes}
    assert paths["3D Models\\G-Code"].extensions == []
    assert _dest(fixed, "benchy.gcode") == "Code\\G-Code"


def test_type_subfolder_repair_does_not_bring_back_a_folder_the_person_has_elsewhere() -> None:
    from download_sorter import repairs
    from download_sorter.architecture import ArchNode

    cfg = _broken_setup()
    arch = architecture_from_config(cfg)
    images = next(n for n in arch.nodes_in_tier(1) if n.name == "Images")
    other = next(n for n in arch.nodes_in_tier(1) if n.name != "Images")
    arch.nodes.append(ArchNode(id="t2-own-png", name="PNG", tier=2, parent_id=other.id))
    cfg = apply_architecture_to_config(arch, cfg)
    assert images is not None
    _fixed, restored = repairs.restore_type_subfolders(cfg)
    assert "Images\\PNG" not in {r.path for r in restored}


def test_using_an_existing_gcode_folder_takes_gcode_off_3d_models() -> None:
    from download_sorter.architecture import ArchNode, FolderArchitecture

    cfg = Config.new_install()
    assert _dest(cfg, "benchy.gcode").startswith("3D Models")
    scanned = FolderArchitecture(
        tier_count=2,
        nodes=[
            ArchNode(id="s-code", name="Code", tier=1, extensions=[".py"]),
            ArchNode(id="s-gc", name="G-Code", tier=2, parent_id="s-code", extensions=[".gcode"]),
        ],
    )
    change = fd.adopt_existing_folders(cfg, scanned, ["Code\\G-Code"])
    assert _dest(change.config, "benchy.gcode") == "Code\\G-Code"
    arch = architecture_from_config(change.config)
    models = next(n for n in arch.nodes_in_tier(1) if n.name == "3D Models")
    assert ".gcode" not in models.extensions


def test_window_runs_the_own_type_folder_repair_even_when_the_first_repair_is_done(
    app_paths: AppPaths, v3_qapp  # noqa: ANN001
) -> None:
    from download_sorter.ui.main_window import MainWindow

    cfg = _own_gcode_setup()
    assert "type-subfolders-1" in cfg.repairs_done
    svc = _service(app_paths, cfg)
    win = MainWindow(svc)
    try:
        ran: list[dict] = []
        win._run_service_action = lambda fn, done, **_k: (ran.append(fn()), done(ran[-1]))  # type: ignore[assignment]
        win.run_startup_repairs()
        assert ran and ".gcode" in ran[0]["own_types"]
        assert _dest(svc.config, "benchy.gcode") == "Code\\G-Code"
        ran.clear()
        win.run_startup_repairs()
        assert ran == [], "it runs once"
    finally:
        win.close()
        svc.stop(timeout=1.0)
