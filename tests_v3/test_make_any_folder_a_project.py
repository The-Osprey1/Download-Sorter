"""Make this a project: any folder, its files and the folders inside it, moves into Projects."""

from __future__ import annotations

from pathlib import Path

from download_sorter import folder_designer as fd
from download_sorter.config import Config, save_config
from download_sorter.paths import AppPaths
from download_sorter.router import candidate_from_path, evaluate
from download_sorter.service import SorterService


def _dest(cfg: Config, tmp: Path, name: str) -> str:
    p = tmp / name
    p.write_bytes(b"x")
    dec = evaluate(candidate_from_path(p), cfg, include_trace=False)
    return str(Path(str(dec.relative_dest)).parent).replace("/", "\\")


def _cast_in_steel() -> Config:
    cfg = fd.add_folder(Config.new_install(), "Cast in Steel", "3D Models").config
    return fd.add_folder(cfg, "Molds", "3D Models\\Cast in Steel").config


def test_a_hand_filled_folder_with_folders_inside_can_become_a_project(tmp_path: Path) -> None:
    cfg = _cast_in_steel()
    assert fd.can_become_project(cfg, "3D Models\\Cast in Steel")
    change = fd.make_project(cfg, "3D Models\\Cast in Steel")
    assert change.project_move == ("3D Models\\Cast in Steel", "Projects\\Cast in Steel")
    assert change.selected_path == "Projects\\Cast in Steel"
    project = fd.project_at(change.config, "Projects\\Cast in Steel")
    assert project is not None and project.keywords == ["Cast in Steel"]
    arch = fd.working_architecture(change.config)
    # The folder inside came along, and nothing is left behind in 3D Models.
    assert fd.find_node(arch, "Projects\\Cast in Steel\\Molds") is not None
    assert fd.find_node(arch, "3D Models\\Cast in Steel") is None
    assert fd.find_node(arch, "3D Models") is not None
    # New downloads named for it go to the project; other models still go to 3D Models.
    assert _dest(change.config, tmp_path, "cast in steel bracket.stl") == "Projects\\Cast in Steel"
    assert _dest(change.config, tmp_path, "benchy.stl").startswith("3D Models")


def test_a_real_folder_that_is_not_set_up_can_become_a_project() -> None:
    cfg = Config.new_install()
    assert fd.can_become_project(cfg, "3D Models\\Desk Lamp")
    change = fd.make_project(cfg, "3D Models\\Desk Lamp")
    assert change.project_move == ("3D Models\\Desk Lamp", "Projects\\Desk Lamp")
    assert fd.project_at(change.config, "Projects\\Desk Lamp") is not None


def test_folders_the_app_keeps_cannot_become_projects() -> None:
    cfg = _cast_in_steel()
    for path in ("Projects", "Projects\\Done", "Duplicates", cfg.default_folder, ""):
        assert not fd.can_become_project(cfg, path), path


def test_a_name_too_short_to_search_says_so() -> None:
    cfg = fd.add_folder(Config.new_install(), "3D", "").config
    try:
        fd.make_project(cfg, "3D")
    except fd.DesignerError as exc:
        assert "too short" in str(exc)
    else:  # pragma: no cover - the edit must refuse
        raise AssertionError("a two-letter name made a project")


def test_the_whole_folder_moves_on_disk_with_what_is_inside(app_paths: AppPaths) -> None:
    root = app_paths.downloads_dir
    cfg = _cast_in_steel()
    save_config(cfg, app_paths)
    svc = SorterService(app_paths)
    try:
        src = root / "3D Models" / "Cast in Steel"
        (src / "Molds").mkdir(parents=True)
        (src / "ladle.stl").write_bytes(b"a")
        (src / "Molds" / "mold.step").write_bytes(b"b")
        change = fd.make_project(svc.config, "3D Models\\Cast in Steel")
        assert svc.relocate_project_folder(*change.project_move)["status"] == "moved"
        dst = root / "Projects" / "Cast in Steel"
        assert (dst / "ladle.stl").read_bytes() == b"a"
        assert (dst / "Molds" / "mold.step").read_bytes() == b"b"
        assert not src.exists()
    finally:
        svc.stop(timeout=1.0)


def test_make_this_a_project_button_asks_first(v3_qapp, app_paths: AppPaths) -> None:  # noqa: ANN001
    from download_sorter.ui.folders.folders_tab import FoldersTab

    save_config(_cast_in_steel(), app_paths)
    svc = SorterService(app_paths)
    try:
        tab = FoldersTab(svc)
        asked: list[str] = []
        tab.confirm = lambda title, text: asked.append(title) or False  # type: ignore[method-assign]
        assert not tab.make_project_from("3D Models\\Cast in Steel")
        assert asked == ["Make “Cast in Steel” a project?"]
        assert fd.project_at(svc.config, "Projects\\Cast in Steel") is None
        tab.deleteLater()
    finally:
        svc.stop(timeout=1.0)
