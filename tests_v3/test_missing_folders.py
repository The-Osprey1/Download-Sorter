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


def test_folders_not_made_yet_are_not_listed(app_paths: AppPaths, v3_qapp) -> None:  # noqa: ANN001
    """The list mirrors Downloads: a folder that isn't there yet has no row, grey or otherwise."""
    cfg = Config.with_starter_defaults()
    cfg = fd.add_folder(cfg, "Receipts", "", fd.FolderCues(keywords=["receipt"])).config
    cfg = fd.add_folder(cfg, "Fonts", "", fd.FolderCues(extensions=[".ttf", ".otf"])).config
    (app_paths.downloads_dir / "Documents").mkdir()
    win, svc = _window(app_paths, v3_qapp, cfg)
    tab = win.folders_tab
    try:
        _scan(tab, v3_qapp)
        rows = _all_rows(tab)
        assert "documents" in rows
        assert "receipts" not in rows and "fonts" not in rows and "images" not in rows
        missing = tab.missing_folders()
        assert "Receipts" in missing and "Fonts" in missing and "Documents" not in missing
        assert not hasattr(tab, "missing_bar")  # no "Create all folders": nothing is made unasked

        # A search can still open its page, which says it isn't made yet.
        tab.select_path("Fonts")
        v3_qapp.processEvents()
        assert tab.page_folder.path == "Fonts"
        assert not tab.page_folder.missing_pill.isHidden()
        assert "fonts" not in _all_rows(tab)

        # Once it is in Downloads, it is listed like any other folder.
        (app_paths.downloads_dir / "Fonts").mkdir()
        _scan(tab, v3_qapp)
        assert "fonts" in _all_rows(tab)
        assert "Fonts" not in tab.missing_folders()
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
        assert "Only files you put here yourself" in page.text.text()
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


def test_the_watcher_updates_the_sidebar_without_a_quick_timer(app_paths: AppPaths, v3_qapp) -> None:  # noqa: ANN001
    """Folders made or removed in Explorer show up from the watcher's report, not a 4-second rescan."""
    from download_sorter.ui.folders.folders_tab import WATCH_FALLBACK_MS

    dl = app_paths.downloads_dir
    cfg = Config.with_starter_defaults()
    win, svc = _window(app_paths, v3_qapp, cfg)
    tab = win.folders_tab
    try:
        svc.start()
        _scan(tab, v3_qapp)
        assert tab._watch_timer.interval() == WATCH_FALLBACK_MS  # noqa: SLF001
        assert WATCH_FALLBACK_MS >= 60_000
        (dl / "From Explorer").mkdir()
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline and "from explorer" not in _all_rows(tab):
            v3_qapp.processEvents()
            time.sleep(0.02)
        assert "from explorer" in _all_rows(tab)

        (dl / "From Explorer").rename(dl / "Renamed There")
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline and "renamed there" not in _all_rows(tab):
            v3_qapp.processEvents()
            time.sleep(0.02)
        assert "renamed there" in _all_rows(tab)
        assert "from explorer" not in _all_rows(tab)

        (dl / "Renamed There").rmdir()
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline and "renamed there" in _all_rows(tab):
            v3_qapp.processEvents()
            time.sleep(0.02)
        assert "renamed there" not in _all_rows(tab)
    finally:
        win.close()
        svc.stop(timeout=1.0)


def test_files_and_hidden_folders_do_not_wake_the_sidebar(app_paths: AppPaths, v3_qapp) -> None:  # noqa: ANN001
    cfg = Config.with_starter_defaults()
    win, svc = _window(app_paths, v3_qapp, cfg)
    tab = win.folders_tab
    try:
        _scan(tab, v3_qapp)
        woke: list[int] = []
        tab._folder_event.connect(lambda: woke.append(1))  # noqa: SLF001
        tab._from_watcher("bill.pdf", False)  # noqa: SLF001 - a file left Downloads
        tab._from_watcher("A\\B\\C\\D\\E\\F", True)  # noqa: SLF001 - deeper than the list shows
        v3_qapp.processEvents()
        assert woke == []
        tab._from_watcher("New Folder", True)  # noqa: SLF001
        v3_qapp.processEvents()
        assert woke == [1]
    finally:
        win.close()
        svc.stop(timeout=1.0)


def test_the_watcher_reports_folders_but_not_its_own_staging(tmp_path: Path) -> None:
    from download_sorter.service import _TopLevelEventHandler

    seen: list[tuple[str, bool]] = []
    handler = _TopLevelEventHandler(tmp_path, lambda p: None, None, lambda rel, d: seen.append((rel, d)))
    handler._tell_folder(str(tmp_path / "Bills" / "2026"), is_dir=True)  # noqa: SLF001
    handler._tell_folder(str(tmp_path / ".staging" / "abc"), is_dir=True)  # noqa: SLF001
    handler._tell_folder(str(tmp_path / "Bills" / "~$lock"), is_dir=False)  # noqa: SLF001
    handler._tell_folder(str(tmp_path.parent / "elsewhere"), is_dir=True)  # noqa: SLF001
    assert seen == [("Bills\\2026", True)]
