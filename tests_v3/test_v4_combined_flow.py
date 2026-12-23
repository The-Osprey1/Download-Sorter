"""The v4 additions working together on one throwaway Downloads folder.

Each feature has its own tests. These walk one person's day through all of them
at once, with real files on disk under ``tmp_path``: everyday sorting (with the
HEIC and rename fixes), a new project made from one word, new downloads landing
in that project, two files with the same name, Mark done, Bring back and Undo,
and the settings the redesigned Settings tab and Sorty's hello rely on. Nothing
here reads or writes the person's real Downloads folder.
"""

from __future__ import annotations

import os
from pathlib import Path
import time

import pytest

from download_sorter import folder_designer as fd
from download_sorter import fs_ops
from download_sorter import project_finder as pf
from download_sorter.config import Config, Rule, load_config, save_config
from download_sorter.paths import AppPaths
from download_sorter.service import SorterService

pytestmark = pytest.mark.shipped_defaults

PDF = b"%PDF-1.7\n"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
STEP = b"ISO-10303-21;\nHEADER;\n"
STL = b"solid lamp\nendsolid lamp\n"
HEIC = b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00mif1heic" + b"\x00" * 16
M4A = b"\x00\x00\x00\x18ftypM4A \x00\x00\x00\x00M4A isom" + b"\x00" * 16


def _rel(path: Path, root: Path) -> str:
    """Where a file sits under ``root``, with ``/`` on every platform.

    On Linux a destination like ``Projects\\Lamp`` is one folder name, so the
    backslash is turned into ``/`` too; on Windows they are real folders.
    """
    return str(path.relative_to(root)).replace("\\", "/")


def _where(root: Path, name: str) -> list[str]:
    return sorted(_rel(p, root) for p in root.rglob("*") if p.is_file() and p.name == name)


def _write(path: Path, data: bytes, *, age: float = 3600.0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    t = time.time() - age
    os.utime(path, (t, t))
    return path


def _files(root: Path) -> dict[str, bytes]:
    return {_rel(p, root): p.read_bytes() for p in root.rglob("*") if p.is_file() and ".staging" not in p.parts}


@pytest.fixture
def svc(app_paths: AppPaths):
    save_config(Config.new_install(), app_paths)
    service = SorterService(paths=app_paths)
    yield service
    service.stop(timeout=1.0)


def _relocate(svc: SorterService, old: str, new: str) -> dict:
    """Move a project folder, waiting out a virus scanner still reading a file we just wrote.

    On Windows (CI runners especially) Defender opens new files for a moment, so
    the app rightly reports "locked". Real use shows that as a message; here we
    wait a little and try again, up to about five seconds.
    """
    res: dict = {}
    for _ in range(20):
        res = svc.relocate_project_folder(old, new)
        if res.get("status") != "locked":
            return res
        time.sleep(0.25)
    return res


def _commit(svc: SorterService, cfg: Config) -> None:
    svc.update_config(cfg)
    save_config(cfg, svc.paths)


def test_a_day_with_every_v4_addition(app_paths: AppPaths, svc: SorterService) -> None:
    root = app_paths.downloads_dir

    # 1. Everyday sorting, including files that carry no useful extension (#100).
    _write(root / "IMG_4021", HEIC)
    _write(root / "voice memo.bin", M4A)
    _write(root / "bracket.step", STEP)
    _write(root / "lamp_shade.stl", STL)
    _write(root / "lamp-render.png", PNG)
    _write(root / "Lamp manual.pdf", PDF)
    _write(root / "lamp_notes.xyz", b"notes")
    summary = svc.scan_top_level_now(settle_seconds=0.0)
    assert len(summary["moved"]) == 7
    assert _where(root, "IMG_4021") == ["Images/HEIC/IMG_4021"]
    assert [p.split("/")[0] for p in _where(root, "voice memo.bin")] == ["Audio"]
    assert _where(root, "bracket.step") == ["3D Models/STEP/bracket.step"]
    assert _where(root, "lamp_shade.stl") == ["3D Models/STL/lamp_shade.stl"]
    assert _where(root, "lamp_notes.xyz") == ["Other/lamp_notes.xyz"]
    # Every type folder of a new install sorts by type only, so nothing needs a check (#104).
    assert fd.type_folder_checks(svc.config) == []

    # 2. A new project from one word finds the files wherever the app put them (#104),
    #    and the shared planner from the file-safety work moves exactly the ticked ones (#106).
    def planner(folders, cfg, sources):  # noqa: ANN001, ANN202
        return svc.plan_fill(folders, cfg=cfg, sources=sources)

    trial = pf.trial_config(svc.config, "Desk Lamp", "lamp")
    plan = pf.plan_gather(root, trial, "Projects\\Desk Lamp", "lamp", planner=planner)
    assert plan.folder == "Projects\\Desk Lamp"
    to = {f.name: f.to for f in plan.moving}
    assert to == {
        "lamp_shade.stl": "Projects\\Desk Lamp\\3D Models",
        "lamp-render.png": "Projects\\Desk Lamp\\Images",
        "Lamp manual.pdf": "Projects\\Desk Lamp\\Documents",
        "lamp_notes.xyz": "Projects\\Desk Lamp",
    }
    ticked = [str(f.path) for f in plan.moving if f.name != "lamp_notes.xyz"]
    approved = plan.approved(ticked)
    assert approved is not None and len(approved.moves) == 3

    change = fd.add_project(svc.config, "Desk Lamp", "lamp")
    _commit(svc, change.config)
    before_fill = _files(root)
    res = svc.execute_move_plan(approved)
    assert res["moved_count"] == 3 and res["skipped"] == []
    assert _where(root, "lamp_shade.stl") == ["Projects/Desk Lamp/3D Models/lamp_shade.stl"]
    assert _where(root, "lamp-render.png") == ["Projects/Desk Lamp/Images/lamp-render.png"]
    assert _where(root, "Lamp manual.pdf") == ["Projects/Desk Lamp/Documents/Lamp manual.pdf"]
    assert _where(root, "lamp_notes.xyz") == ["Other/lamp_notes.xyz"]  # not ticked, so it stayed
    assert _where(root, "bracket.step") == ["3D Models/STEP/bracket.step"]  # no word, untouched
    fill_batch = res["batch_id"]

    # 3. New downloads with the word land in the project, sorted by type, even with
    #    no extension (HEIC sniffing inside a project); the rest go to type folders.
    _write(root / "lamp_arm.step", STEP)
    _write(root / "lamp photo", HEIC)
    _write(root / "invoice.pdf", PDF)
    svc.scan_top_level_now(settle_seconds=0.0)
    assert _where(root, "lamp_arm.step") == ["Projects/Desk Lamp/3D Models/lamp_arm.step"]
    assert _where(root, "lamp photo") == ["Projects/Desk Lamp/Images/lamp photo"]
    assert [p.split("/")[0] for p in _where(root, "invoice.pdf")] == ["Documents"]

    # 4. A different file with the same name never replaces the first one (#106).
    _write(root / "lamp_arm.step", STEP + b"rev B\n")
    svc.scan_top_level_now(settle_seconds=0.0)
    arms = sorted(p for p in (root.rglob("lamp_arm*.step")))
    assert sorted(p.read_bytes() for p in arms) == sorted([STEP, STEP + b"rev B\n"])
    assert all(_rel(p, root).startswith("Projects/Desk Lamp/3D Models/") for p in arms)

    # 5. Mark done moves the whole project folder in one piece and stops it catching files.
    done = fd.set_project_done(svc.config, "Projects\\Desk Lamp", True)
    assert done.project_move == ("Projects\\Desk Lamp", "Projects\\Done\\Desk Lamp")
    moved = _relocate(svc, *done.project_move)
    assert moved["status"] == "moved", moved
    _commit(svc, done.config)
    assert _where(root, "lamp_shade.stl") == ["Projects/Done/Desk Lamp/3D Models/lamp_shade.stl"]
    _write(root / "lamp_base.stl", STL)
    svc.scan_top_level_now(settle_seconds=0.0)
    assert _where(root, "lamp_base.stl") == ["3D Models/STL/lamp_base.stl"]

    # 6. Bring back, then Undo the fill: the three files go back where they were.
    back = fd.set_project_done(svc.config, "Projects\\Done\\Desk Lamp", False)
    assert back.project_move == ("Projects\\Done\\Desk Lamp", "Projects\\Desk Lamp")
    back_res = _relocate(svc, *back.project_move)
    assert back_res["status"] == "moved", back_res
    _commit(svc, back.config)
    assert _where(root, "lamp_shade.stl") == ["Projects/Desk Lamp/3D Models/lamp_shade.stl"]
    undo = fs_ops.undo_batch(svc.db, fill_batch)
    assert undo["restored"] == 3
    for name in ("lamp_shade.stl", "lamp-render.png", "Lamp manual.pdf"):
        assert _where(root, name) == [k for k, v in before_fill.items() if k.endswith("/" + name)]

    # Nothing was ever lost: every file written today is still somewhere under Downloads.
    for name in ("IMG_4021", "voice memo.bin", "bracket.step", "lamp_notes.xyz", "lamp photo", "invoice.pdf", "lamp_base.stl"):
        assert len(_where(root, name)) == 1, name


def test_rename_rules_keep_extensions_inside_a_project(app_paths: AppPaths, svc: SorterService) -> None:
    """A rename rule (#100) and a project (#104) on the same file: the extension stays."""
    root = app_paths.downloads_dir
    cfg = fd.add_project(svc.config, "Desk Lamp", "lamp").config
    cfg.rules.insert(
        0,
        Rule(id="rename-inv", name="Invoices", keywords=["invoice"], destination="Finance", rename_template="{year}_{stem}"),
    )
    _commit(svc, cfg)
    _write(root / "Invoice No.123.pdf", PDF)
    _write(root / "lamp invoice v1.2.pdf", PDF)
    svc.scan_top_level_now(settle_seconds=0.0)
    year = time.strftime("%Y")
    assert _where(root, f"{year}_Invoice No.123.pdf") == [f"Finance/{year}_Invoice No.123.pdf"]
    # The project wins over the rule, and its name keeps ".pdf".
    landed = [p for p in root.rglob("*lamp invoice v1.2*") if p.is_file()]
    assert len(landed) == 1 and landed[0].suffix == ".pdf"
    assert _rel(landed[0], root).startswith("Projects/Desk Lamp/")


def test_settings_from_every_branch_survive_a_save_and_load(app_paths: AppPaths) -> None:
    """Sorty's hello (#105), kept name folders (#104) and projects round-trip together."""
    cfg = Config.new_install()
    assert cfg.startup_animation is True
    cfg = fd.add_project(cfg, "Desk Lamp", "lamp").config
    cfg.startup_animation = False
    cfg.kept_name_folders = ["Images"]
    save_config(cfg, app_paths)
    loaded = load_config(app_paths)
    assert loaded.startup_animation is False
    assert loaded.kept_name_folders == ["Images"]
    assert [p.name for p in loaded.projects] == ["Desk Lamp"]


def test_settings_search_finds_the_new_switches(v3_qapp, app_paths: AppPaths, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: ANN001
    """The redesigned Settings (#108) lists Sorty's hello (#105) and Rules and projects (#104)."""
    from download_sorter.ui.main_window import MainWindow
    from download_sorter.ui.settings_search import match_settings

    monkeypatch.setattr("download_sorter.ui.settings_tab.is_startup_enabled", lambda: False)
    monkeypatch.setattr("download_sorter.ui.settings_tab.is_context_menu_enabled", lambda: False)
    save_config(fd.add_project(Config.new_install(), "Desk Lamp", "lamp").config, app_paths)
    win = MainWindow(SorterService(app_paths))
    try:
        win.resize(1100, 760)
        win.show()
        v3_qapp.processEvents()
        hello = match_settings(win.settings._settings_search_entries(), "hello")
        # Any hello row in General counts: another setting may mention "hello" too.
        assert any(e.section == "general" and "hello" in e.title.lower() for e in hello), hello
        projects = match_settings(win.settings._settings_search_entries(), "project")
        assert any(e.section == "rules" for e in projects)
    finally:
        win.close()
        win.service.stop(timeout=1.0)
