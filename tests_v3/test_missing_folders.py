"""Folders that aren't in Downloads yet: how they look, Create all, and no duplicate type folders."""

from __future__ import annotations

import time
from pathlib import Path

from download_sorter import folder_designer as fd
from download_sorter.config import Config, save_config
from download_sorter.paths import AppPaths
from download_sorter.router import candidate_from_path, evaluate
from download_sorter.service import SorterService


def _route(cfg: Config, tmp: Path, name: str) -> str:
    p = tmp / name
    p.write_bytes(b"x")
    dec = evaluate(candidate_from_path(p), cfg, include_trace=False)
    return str(Path(str(dec.relative_dest)).parent).replace("/", "\\")


CAD_TYPES = [
    ".step", ".stp", ".iges", ".igs", ".f3d", ".f3z", ".ipt", ".iam", ".sldprt", ".sldasm", ".slddrw",
    ".dwg", ".dxf", ".lac", ".lbrn", ".lbrn2", ".scad", ".fcstd",
]


def _with_cad_on_top() -> Config:
    """A setup from before 4.0.0-rc.2, when CAD was its own top folder (still supported)."""
    cfg = Config.with_starter_defaults()
    return fd.add_folder(cfg, "CAD", "", fd.FolderCues(extensions=list(CAD_TYPES))).config


def _paths(cfg: Config) -> list[str]:
    arch = fd.working_architecture(cfg)
    return [fd.path_of(arch, n) for n in arch.nodes]


# ---------------------------------------------------------------------------
# The bug: STEP, SolidWorks and Fusion 360 left behind in one place and made again in another
# ---------------------------------------------------------------------------
def test_taking_types_brings_their_type_folders_along(tmp_path: Path) -> None:
    cfg = _with_cad_on_top()
    assert "CAD\\STEP" in _paths(cfg)
    change = fd.add_folder(cfg, "Engineering", "", fd.FolderCues(extensions=[".step", ".stp", ".f3d", ".f3z"]))
    paths = _paths(change.config)
    # The type folders moved, so there is one STEP and one Fusion 360, not two.
    assert "Engineering\\STEP" in paths and "CAD\\STEP" not in paths
    assert "Engineering\\Fusion 360" in paths and "CAD\\Fusion 360" not in paths
    assert ("CAD\\STEP", "Engineering\\STEP") in change.disk_moves
    assert ("CAD\\Fusion 360", "Engineering\\Fusion 360") in change.disk_moves
    assert _route(change.config, tmp_path, "part.step") == "Engineering\\STEP"
    # Types the new folder did not take stay where they were.
    assert _route(change.config, tmp_path, "part.sldprt") == "CAD\\SolidWorks"


def test_cad_inside_3d_models_does_not_leave_copies_behind(tmp_path: Path) -> None:
    cfg = _with_cad_on_top()
    merged = fd.merge_folder(cfg, "CAD", "3D Models").config
    assert _route(merged, tmp_path, "a.step") == "3D Models\\STEP"
    change = fd.add_folder(
        merged,
        "CAD",
        "3D Models",
        fd.FolderCues(extensions=[".step", ".stp", ".f3d", ".f3z", ".sldprt", ".sldasm", ".slddrw"]),
    )
    paths = [p.lower() for p in _paths(change.config)]
    for sub in ("STEP", "SolidWorks", "Fusion 360"):
        assert f"3d models\\cad\\{sub.lower()}" in paths
        assert f"3d models\\{sub.lower()}" not in paths
        assert (f"3D Models\\{sub}", f"3D Models\\CAD\\{sub}") in change.disk_moves
    assert _route(change.config, tmp_path, "b.f3d") == "3D Models\\CAD\\Fusion 360"


def test_taking_types_moves_the_files_already_sorted(app_paths: AppPaths) -> None:
    cfg = _with_cad_on_top()
    save_config(cfg, app_paths)
    svc = SorterService(app_paths)
    try:
        old = app_paths.downloads_dir / "CAD" / "STEP"
        old.mkdir(parents=True)
        (old / "bracket.step").write_bytes(b"x")
        change = fd.add_folder(svc.config, "Engineering", "", fd.FolderCues(extensions=[".step", ".stp"]))
        svc.update_config(change.config)
        for src, dst in change.disk_moves:
            svc.merge_folders_on_disk(src, dst)
        # Engineering took only STEP's types, so it replaces STEP: the files go straight in.
        assert change.disk_moves == [("CAD\\STEP", "Engineering")]
        assert (app_paths.downloads_dir / "Engineering" / "bracket.step").is_file()
        assert not old.exists()  # the empty old copy is gone, so nothing is in two places
    finally:
        svc.stop(timeout=1.0)


def test_leftover_folders_are_never_offered() -> None:
    cfg = _with_cad_on_top()
    arch = fd.working_architecture(cfg)
    step = fd.find_node(arch, "CAD\\STEP")
    assert step is not None
    step.extensions = []  # how older versions left it after STEP files moved away
    cfg = fd._compile(arch, cfg)  # noqa: SLF001 - build the old broken settings
    left = fd.leftover_folders(cfg)
    assert "cad\\step" in left
    assert "cad" not in left and "documents" not in left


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


def _scan(tab, v3_qapp) -> None:  # noqa: ANN001
    tab._scanned = False  # noqa: SLF001
    tab.scan_disk()
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline and not tab._scanned:  # noqa: SLF001
        v3_qapp.processEvents()
    assert tab._scanned  # noqa: SLF001


def _row(tab, path: str):  # noqa: ANN001, ANN202
    from PySide6.QtWidgets import QTreeWidgetItemIterator

    from download_sorter.ui.folders.folders_tab import ROLE_PATH

    it = QTreeWidgetItemIterator(tab.tree)
    while it.value() is not None:
        if str(it.value().data(0, ROLE_PATH)).lower() == path.lower():
            return it.value()
        it += 1
    raise AssertionError(path)


def test_missing_folders_look_different_and_create_all_makes_them(app_paths: AppPaths, v3_qapp, monkeypatch) -> None:  # noqa: ANN001
    from download_sorter.ui.folders.folders_tab import MISSING_TIP, ROLE_MISSING

    cfg = Config.with_starter_defaults()
    cfg = fd.add_folder(cfg, "Receipts", "", fd.FolderCues(keywords=["receipt"])).config
    cfg = fd.add_folder(cfg, "Fonts", "", fd.FolderCues(extensions=[".ttf", ".otf"])).config
    (app_paths.downloads_dir / "Documents").mkdir()
    (app_paths.downloads_dir / "Receipt_42.pdf").write_bytes(b"x")
    old = time.time() - 60
    import os

    os.utime(app_paths.downloads_dir / "Receipt_42.pdf", (old, old))
    win, svc = _window(app_paths, v3_qapp, cfg)
    tab = win.folders_tab
    monkeypatch.setattr(win, "confirm_move_plan", lambda *_a, **_k: True)
    try:
        _scan(tab, v3_qapp)
        receipts, documents = _row(tab, "Receipts"), _row(tab, "Documents")
        assert receipts.data(0, ROLE_MISSING) is True
        assert MISSING_TIP in receipts.toolTip(0)
        assert not documents.data(0, ROLE_MISSING)
        missing = tab.missing_folders()
        assert "Receipts" in missing and "Fonts" in missing and "Documents" not in missing
        # The top folders not made yet fold into one "Not made yet" row with Create all.
        from download_sorter.ui.folders.folders_tab import ROLE_SECTION, SECTION_MISSING

        group = receipts.parent()
        assert group is not None and group.data(0, ROLE_SECTION) == SECTION_MISSING
        assert group.text(0) == "Not made yet"
        assert tab.missing_bar.isHidden()  # the row carries Create all instead
        assert tab.missing_btn.text() == "Create all folders"
        assert tab.drag_tip.isHidden()

        # The folder page says so too.
        tab.select_path("Fonts")
        v3_qapp.processEvents()
        assert not tab.page_folder.missing_pill.isHidden()

        tab.missing_btn.click()
        deadline = time.monotonic() + 15.0
        want = [app_paths.downloads_dir / p.replace("\\", "/") for p in missing]
        while time.monotonic() < deadline and not (
            all(p.is_dir() for p in want) and (app_paths.downloads_dir / "Receipts" / "Receipt_42.pdf").exists()
        ):
            v3_qapp.processEvents()
        assert all(p.is_dir() for p in want)
        assert (app_paths.downloads_dir / "Receipts" / "Receipt_42.pdf").is_file()

        _scan(tab, v3_qapp)
        assert not _row(tab, "Receipts").data(0, ROLE_MISSING)
        assert tab.missing_folders() == [], (missing, tab.missing_folders())
        assert tab.missing_bar.isHidden()
        tab.select_path("Fonts")
        v3_qapp.processEvents()
        assert tab.page_folder.missing_pill.isHidden()
    finally:
        win.close()
        svc.stop(timeout=1.0)


def test_one_missing_folder_shows_no_create_all(app_paths: AppPaths, v3_qapp) -> None:  # noqa: ANN001
    cfg = Config.with_starter_defaults()
    win, svc = _window(app_paths, v3_qapp, cfg)
    tab = win.folders_tab
    try:
        for p in fd.working_architecture(cfg).all_target_folders():
            (app_paths.downloads_dir / p.replace("\\", "/")).mkdir(parents=True, exist_ok=True)
        _scan(tab, v3_qapp)
        only = [p for p in tab.missing_folders()]
        for p in only[1:]:
            (app_paths.downloads_dir / p.replace("\\", "/")).mkdir(parents=True, exist_ok=True)
        _scan(tab, v3_qapp)
        assert len(tab.missing_folders()) <= 1
        assert tab.missing_bar.isHidden()
    finally:
        win.close()
        svc.stop(timeout=1.0)


# ---------------------------------------------------------------------------
# The sidebar mirrors Downloads: real folders show even when they aren't your folders
# ---------------------------------------------------------------------------
def test_real_folders_show_even_when_not_set_up(app_paths: AppPaths, v3_qapp, monkeypatch) -> None:  # noqa: ANN001
    from download_sorter.ui.folders.folders_tab import PAGE_UNLISTED, ROLE_UNLISTED

    cfg = Config.with_starter_defaults()
    dl = app_paths.downloads_dir
    for rel in ("3D Models/STEP", "3D Models/CAD/STEP", "3D Models/Cast in Steel/Horsemans Axe", "My Stuff"):
        (dl / rel).mkdir(parents=True, exist_ok=True)
    (dl / "3D Models" / "STEP" / "old.step").write_bytes(b"x")
    (dl / "3D Models" / "Cast in Steel" / "Horsemans Axe" / "axe.stl").write_bytes(b"x")
    (dl / ".staging").mkdir()
    cfg = fd.add_folder(
        cfg,
        "CAD",
        "3D Models",
        fd.FolderCues(extensions=[".step", ".stp", ".f3d", ".f3z", ".sldprt", ".sldasm", ".slddrw"]),
    ).config  # STEP now lives in 3D Models\CAD\STEP
    assert fd.find_node(fd.working_architecture(cfg), "3D Models\\STEP") is None
    win, svc = _window(app_paths, v3_qapp, cfg)
    tab = win.folders_tab
    monkeypatch.setattr(tab, "confirm", lambda *_a: True)
    try:
        _scan(tab, v3_qapp)
        stray = _row(tab, "3D Models\\STEP")
        assert stray.data(0, ROLE_UNLISTED) is True
        assert tab.files_inside("3D Models\\STEP") == 1
        assert _row(tab, "3D Models\\Cast in Steel").data(0, ROLE_UNLISTED) is True
        assert _row(tab, "3D Models\\Cast in Steel\\Horsemans Axe").data(0, ROLE_UNLISTED) is True
        assert _row(tab, "My Stuff").data(0, ROLE_UNLISTED) is True
        assert not _row(tab, "3D Models\\CAD\\STEP").data(0, ROLE_UNLISTED)
        import pytest

        with pytest.raises(AssertionError):
            _row(tab, ".staging")

        # Its page says what it is and offers the folder with the same name.
        tab.select_path("3D Models\\STEP")
        v3_qapp.processEvents()
        assert tab._stack_index() == PAGE_UNLISTED  # noqa: SLF001
        page = tab.page_unlisted
        assert "isn't one of your folders" in page.text.text()
        assert page.target.currentData() == "3D Models\\CAD\\STEP"

        # Move its files: the file lands in CAD\STEP and the stray folder goes away.
        page.btn_move.click()
        deadline = time.monotonic() + 15.0
        moved = dl / "3D Models" / "CAD" / "STEP" / "old.step"
        while time.monotonic() < deadline and not moved.exists():
            v3_qapp.processEvents()
        assert moved.is_file()
        assert not (dl / "3D Models" / "STEP").exists()

        # Add to my folders: My Stuff becomes one of your folders and nothing moves.
        tab.add_unlisted("My Stuff")
        v3_qapp.processEvents()
        assert fd.find_node(fd.working_architecture(svc.config), "My Stuff") is not None
        _scan(tab, v3_qapp)
        assert not _row(tab, "My Stuff").data(0, ROLE_UNLISTED)
    finally:
        win.close()
        svc.stop(timeout=1.0)


def _all_rows(tab) -> set[str]:  # noqa: ANN001
    from PySide6.QtWidgets import QTreeWidgetItemIterator

    from download_sorter.ui.folders.folders_tab import ROLE_PATH

    out: set[str] = set()
    it = QTreeWidgetItemIterator(tab.tree)
    while it.value() is not None:
        path = str(it.value().data(0, ROLE_PATH) or "")
        if path:
            out.add(path.lower())
        it += 1
    return out


def _shown_elsewhere(cfg: Config, key: str) -> bool:
    """Folders the sidebar shows as a heading or a Handled automatically row, not as a folder row."""
    from download_sorter.fs_ops import DUPLICATES_DIR

    return key in {
        DUPLICATES_DIR.lower(),
        fd.norm_path(cfg.default_folder).lower(),
        fd.PROJECTS_FOLDER.lower(),
        fd.DONE_PATH.lower(),
    }


def test_every_real_folder_in_downloads_is_in_the_sidebar(app_paths: AppPaths, v3_qapp) -> None:  # noqa: ANN001
    """The sidebar mirrors Downloads: no real folder may be missing from it."""
    from download_sorter.ui.folders.folders_tab import walk_download_folders

    dl = app_paths.downloads_dir
    for rel in (
        "3D Models/3MF",
        "3D Models/STEP",
        "3D Models/SolidWorks",
        "3D Models/Fusion 360",
        "3D Models/CNC FIles",
        "3D Models/CAD/STEP",
        "3D Models/Projects/Bottle Opener",
        "3D Models/Cast in Steel/Horsemans Axe/Blade",
        "3D Models/Cast in Steel/Reports & Docs",
        "Documents/Taxes 2026",
        "Projects/Garden",
        "Random Folder/Inside/Deeper",
        "Other",
        "Duplicates",
    ):
        (dl / rel).mkdir(parents=True, exist_ok=True)
    cfg = Config.with_starter_defaults()
    win, svc = _window(app_paths, v3_qapp, cfg)
    tab = win.folders_tab
    try:
        _scan(tab, v3_qapp)
        rows = _all_rows(tab)
        on_disk = walk_download_folders(dl)
        assert "3d models\\cast in steel\\horsemans axe\\blade" in on_disk
        missing = sorted(on_disk[k] for k in on_disk if k not in rows and not _shown_elsewhere(svc.config, k))
        assert missing == [], f"Real folders missing from the sidebar: {missing}"
    finally:
        win.close()
        svc.stop(timeout=1.0)


def test_sidebar_follows_folders_made_or_removed_on_disk(app_paths: AppPaths, v3_qapp) -> None:  # noqa: ANN001
    dl = app_paths.downloads_dir
    cfg = Config.with_starter_defaults()
    win, svc = _window(app_paths, v3_qapp, cfg)
    tab = win.folders_tab
    try:
        _scan(tab, v3_qapp)
        assert "made in explorer" not in _all_rows(tab)
        (dl / "Made in Explorer").mkdir()
        tab.check_disk_folders()
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline and "made in explorer" not in _all_rows(tab):
            v3_qapp.processEvents()
        assert "made in explorer" in _all_rows(tab)

        (dl / "Made in Explorer").rmdir()
        tab.check_disk_folders()
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline and "made in explorer" in _all_rows(tab):
            v3_qapp.processEvents()
        assert "made in explorer" not in _all_rows(tab)
        assert tab._watch_timer.isActive()  # noqa: SLF001 - it keeps checking on its own
    finally:
        win.close()
        svc.stop(timeout=1.0)
