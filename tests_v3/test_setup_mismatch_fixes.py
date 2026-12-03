"""Saved setups keep matching the real Downloads: lost type subfolders, newer file types, sign-in entry."""

from __future__ import annotations

import pytest

from download_sorter import folder_designer as fd, repairs, windows_integration as wi
from download_sorter.architecture import ArchNode, apply_architecture_to_config, architecture_from_config
from download_sorter.config import (
    DEFAULT_CATEGORY_MAP,
    KNOWN_REPAIRS,
    REPAIR_LOST_SUBFOLDERS,
    REPAIR_NEW_TYPES,
    REPAIR_TYPE_SUBFOLDERS,
    TYPES_ADDED_SINCE_V3,
    Config,
)
from download_sorter.paths import AppPaths
from download_sorter.router import FileCandidate, evaluate
from download_sorter.service import SorterService

INSTALLED = "C:\\Apps\\DownloadSorter\\DownloadSorter.exe"


def _dest(cfg: Config, name: str) -> str:
    decision = evaluate(FileCandidate(name), cfg)
    assert decision.relative_dest is not None
    return str(decision.relative_dest.parent)


def _v3_setup() -> Config:
    """A 3.x setup: PNG and Text work through the settings, but the saved tree lacks them."""
    cfg = Config.new_install()
    subs = dict(cfg.type_subfolders)
    arch = architecture_from_config(cfg)
    arch.nodes = [n for n in arch.nodes if not (n.tier == 2 and n.name in ("PNG", "Text"))]
    docs = next(n for n in arch.nodes_in_tier(1) if n.name == "Documents")
    arch.nodes.append(
        ArchNode(id="n-school", name="School", tier=2, parent_id=docs.id, extensions=[".pdf", ".txt"], keywords=["syllabus"])
    )
    for node in arch.nodes:
        node.extensions = [e for e in node.extensions if e not in TYPES_ADDED_SINCE_V3]
    cfg = apply_architecture_to_config(arch, cfg)
    cfg.type_subfolders = {e: s for e, s in subs.items() if e not in TYPES_ADDED_SINCE_V3}
    cfg.repairs_done = []
    return cfg


def test_subfolders_that_only_live_in_the_settings_survive_the_next_edit() -> None:
    old = _v3_setup()
    assert _dest(old, "a.png") == "Images\\PNG"
    fixed, restored = repairs.restore_type_subfolders(old)
    assert {"Images\\PNG", "Documents\\Text"} <= {r.path for r in restored}
    edited = fd.add_folder(fixed, "Woodshop").config
    assert _dest(edited, "a.png") == "Images\\PNG"
    # School lists .txt only to narrow its words, so it does not stop Text coming back.
    assert _dest(edited, "notes.txt") == "Documents\\Text"
    assert _dest(edited, "syllabus.txt") == "Documents\\School"


def _already_lost() -> Config:
    cfg = _v3_setup()
    cfg.repairs_done = [REPAIR_TYPE_SUBFOLDERS, "own-type-folders-1"]
    return fd.add_folder(cfg, "Woodshop").config


def test_a_setup_that_already_lost_them_gets_back_only_folders_that_exist(app_paths: AppPaths) -> None:
    root = app_paths.downloads_dir
    (root / "Images" / "PNG").mkdir(parents=True)
    loose = root / "Images" / "shot.png"
    loose.write_bytes(b"png")
    cfg = _already_lost()
    assert _dest(cfg, "a.png") == "Images" and _dest(cfg, "a.txt") == "Documents"
    svc = SorterService(app_paths)
    svc.config = cfg
    try:
        folders = sorted(p for p in root.rglob("*") if p.is_dir())
        res = svc.run_startup_repairs()
        assert res["restored"] == ["Images\\PNG"]
        assert _dest(svc.config, "a.png") == "Images\\PNG"
        assert _dest(svc.config, "a.txt") == "Documents", "no Text folder in Downloads, so none is added"
        assert loose.is_file() and sorted(p for p in root.rglob("*") if p.is_dir()) == folders
        assert set(KNOWN_REPAIRS) <= set(svc.config.repairs_done)
        before = svc.config
        again = svc.run_startup_repairs()
        assert not again["restored"] and not again["new_types"] and svc.config is before
    finally:
        svc.stop(timeout=1.0)


def test_newer_file_types_join_folders_the_setup_already_has() -> None:
    old = _v3_setup()
    assert _dest(old, "mail.ics") == "Other" and _dest(old, "photo.heif") == "Other"
    names = {n.name for n in architecture_from_config(old).nodes}
    fixed, added = repairs.add_new_types(old)
    assert {".ics", ".m", ".bbsflmt", ".heif"} <= set(added)
    assert _dest(fixed, "mail.ics") == "Documents"
    assert _dest(fixed, "graph.m") == "Code"
    assert _dest(fixed, "photo.heif") == "Images\\HEIC"
    assert {n.name for n in architecture_from_config(fixed).nodes} == names, "no new folders"
    assert repairs.add_new_types(fixed)[1] == []


def test_new_types_respect_folders_and_types_the_person_changed() -> None:
    cfg = _v3_setup()
    arch = architecture_from_config(cfg)
    arch.nodes = [n for n in arch.nodes if n.name != "Audio"]
    code = next(n for n in arch.nodes_in_tier(1) if n.name == "Code")
    code.extensions.remove(".log")
    arch.nodes.append(ArchNode(id="t1-raw", name="Raw Photos", tier=1, extensions=[".dng"]))
    cfg = apply_architecture_to_config(arch, cfg)
    fixed, added = repairs.add_new_types(cfg)
    assert ".opus" not in added and _dest(fixed, "a.opus") == "Other", "no Audio folder in this setup"
    assert _dest(fixed, "a.dng") == "Raw Photos"
    assert _dest(fixed, "a.log") == "Other", "a type taken off on purpose stays off"


def test_new_types_without_a_saved_tree() -> None:
    cfg = _v3_setup()
    cfg.architecture = {}
    fixed, added = repairs.add_new_types(cfg)
    assert ".ics" in added and fixed.category_map[".ics"] == "Documents"


def test_every_listed_new_type_is_built_in_and_new_installs_skip_the_repairs() -> None:
    assert set(TYPES_ADDED_SINCE_V3) <= set(DEFAULT_CATEGORY_MAP)
    done = Config.new_install().repairs_done
    assert REPAIR_LOST_SUBFOLDERS in done and REPAIR_NEW_TYPES in done
    assert not repairs.needs_any_repair(Config.new_install())


@pytest.mark.parametrize(
    ("command", "ours"),
    [
        (f'"{INSTALLED}" --tray', True),
        (f'"{INSTALLED.upper()}" --tray', True),
        (f"{INSTALLED} --tray", True),
        ('"C:\\Projects\\sorter\\.venv\\Scripts\\pythonw.exe" "C:\\Projects\\sorter\\main.py" --tray', False),
        ('"C:\\Old\\DownloadSorter.exe" --tray', False),
        (f"{INSTALLED}.old --tray", False),
        ("", False),
    ],
)
def test_startup_switch_is_on_only_for_this_copy(monkeypatch: pytest.MonkeyPatch, command: str, ours: bool) -> None:
    monkeypatch.setattr(wi.sys, "frozen", True, raising=False)
    monkeypatch.setattr(wi, "resolve_executable", lambda exe_path=None: INSTALLED)
    monkeypatch.setattr(wi, "startup_command", lambda: command)
    written: list[bool] = []
    monkeypatch.setattr(wi, "set_startup_enabled", lambda on, exe_path=None: written.append(on) or True)
    assert wi.is_startup_enabled() is ours
    # Another copy's entry is taken over; no entry is made where there was none.
    changed = wi.point_startup_at_this_app()
    assert changed is (bool(command) and not ours)
    assert written == ([True] if changed else [])


def test_a_copy_run_from_source_never_takes_over_the_startup_entry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delattr(wi.sys, "frozen", raising=False)
    monkeypatch.setattr(wi, "startup_command", lambda: f'"{INSTALLED}" --tray')
    monkeypatch.setattr(wi, "set_startup_enabled", lambda *_a, **_k: pytest.fail("must not write"))
    assert wi.is_startup_enabled() is True
    assert wi.point_startup_at_this_app() is False
