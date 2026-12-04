"""4.0.1: setups saved before rc.2 kept an empty 3D Models\\CAD next to the real type folders."""

from __future__ import annotations

import copy

from download_sorter import repairs
from download_sorter.architecture import ArchNode, apply_architecture_to_config, architecture_from_config
from download_sorter.config import REPAIR_CAD_INSIDE_3D_MODELS, Config, save_config
from download_sorter.paths import AppPaths
from download_sorter.router import FileCandidate, evaluate
from download_sorter.service import SorterService

CAD_KIDS = ("STEP", "Fusion 360", "SolidWorks", "2D Drawings")


def _old_setup() -> Config:
    """A setup like the owner's: 3D Models\\CAD\\{STEP, Fusion 360, SolidWorks, 2D Drawings}."""
    cfg = Config.new_install()
    arch = architecture_from_config(cfg)
    models = next(n for n in arch.nodes if n.name == "3D Models")
    cad = ArchNode(id="cad1", name="CAD", tier=2, parent_id=models.id)
    arch.nodes.append(cad)
    for n in [n for n in arch.children_of(models.id) if n.name in CAD_KIDS]:
        arch.reparent_node(n.id, cad.id)
    old = apply_architecture_to_config(arch, copy.deepcopy(cfg))
    old.repairs_done = [m for m in cfg.repairs_done if m != REPAIR_CAD_INSIDE_3D_MODELS]
    return old


def _paths(cfg: Config) -> set[str]:
    arch = architecture_from_config(cfg)
    return {arch.node_relative_path(n.id) for n in arch.nodes}


def test_old_setup_has_the_cad_tree() -> None:
    assert "3D Models\\CAD\\STEP" in _paths(_old_setup())


def test_unused_cad_folds_into_3d_models() -> None:
    fixed, folded = repairs.put_cad_inside_3d_models(_old_setup(), has_files=lambda _p: False)
    paths = _paths(fixed)
    assert not any(p.startswith("3D Models\\CAD") for p in paths)
    for name in CAD_KIDS:
        assert f"3D Models\\{name}" in paths
    assert "3D Models\\CAD" in folded
    assert REPAIR_CAD_INSIDE_3D_MODELS in fixed.repairs_done
    dest = str(evaluate(FileCandidate(filename="bracket.step"), fixed).relative_dest).replace("/", "\\")
    assert dest == "3D Models\\STEP\\bracket.step"


def test_cad_with_files_is_left_alone() -> None:
    old = _old_setup()
    fixed, folded = repairs.put_cad_inside_3d_models(old, has_files=lambda p: p == "3D Models\\CAD\\STEP")
    assert folded == []
    assert "3D Models\\CAD\\STEP" in _paths(fixed)
    assert REPAIR_CAD_INSIDE_3D_MODELS in fixed.repairs_done  # runs once either way


def test_new_installs_never_run_it() -> None:
    assert not repairs.needs_cad_repair(Config.new_install())


def test_startup_repair_folds_cad_and_touches_no_folder(app_paths: AppPaths) -> None:
    save_config(_old_setup(), app_paths)
    dl = app_paths.downloads_dir
    assert dl is not None
    (dl / "3D Models" / "STEP").mkdir(parents=True)
    (dl / "3D Models" / "STEP" / "old.step").write_bytes(b"step")
    svc = SorterService(app_paths)
    before = sorted(p.relative_to(dl).as_posix() for p in dl.rglob("*"))
    out = svc.run_startup_repairs()
    assert "3D Models\\CAD" in out["cad_folded"]
    assert not any(p.startswith("3D Models\\CAD") for p in _paths(svc.config))
    assert sorted(p.relative_to(dl).as_posix() for p in dl.rglob("*")) == before
