"""Same folder in two places (4.3.0): find it, put the copies together, keep exact copies aside, Undo.

Every test uses a temporary home (see conftest ``_no_real_user_folders``): the check
never reads a real Documents, Desktop or OneDrive folder.
"""

from __future__ import annotations

import json
from pathlib import Path
import time

import pytest

from download_sorter import twin_folders as tw
from download_sorter.config import Config, save_config
from download_sorter.paths import AppPaths
from download_sorter.service import SorterService


def _write(path: Path, data: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _twin_setup(app_paths: AppPaths) -> tuple[Path, Path]:
    """Carvera Tool Files in Downloads and in Documents (the temporary home)."""
    home = tw.HOME_OVERRIDE
    assert home is not None
    dl = app_paths.downloads_dir / "Carvera Tool Files"
    docs = home / "Documents" / "Carvera Tool Files"
    for name in ("endmill.json", "drill.json", "vbit.json", "notes/setup.txt"):
        data = f"same {name}".encode() * 50
        _write(dl / name, data)
        _write(docs / name, data)
    _write(dl / "only-in-downloads.nc", b"G0 X0")
    _write(docs / "only-in-documents.nc", b"G0 Y0")
    _write(dl / "spindle.json", b"short")  # same name, different size
    _write(docs / "spindle.json", b"a much longer and different file")
    _write(dl / "probe.json", b"AAAAAAAA")  # same name and size, different contents
    _write(docs / "probe.json", b"BBBBBBBB")
    return dl, docs


def _service(app_paths: AppPaths) -> SorterService:
    cfg = Config.with_starter_defaults()
    cfg.paused = True
    save_config(cfg, app_paths)
    return SorterService(app_paths)


def test_finds_the_twin_with_conflicts_and_keeps_the_copy_outside_downloads(app_paths: AppPaths) -> None:
    dl, docs = _twin_setup(app_paths)
    scan = tw.find_twins(Config(), app_paths.downloads_dir)
    assert len(scan.twins) == 1
    twin = scan.twins[0]
    assert twin.name == "Carvera Tool Files"
    assert twin.same == 4
    assert sorted(twin.conflicts) == ["probe.json", "spindle.json"]
    assert twin.keep == str(docs.resolve())
    assert twin.only_in(str(dl.resolve())) == 1
    text = tw.conflicts_text(twin)
    assert "probe.json" in text and "Both copies stay" in text
    assert "Recycle Bin" in tw.why_text(twin) and "Duplicates" not in tw.why_text(twin)


def test_kind_and_place_names_are_never_compared(app_paths: AppPaths) -> None:
    home = tw.HOME_OVERRIDE
    assert home is not None
    for name in ("Images", "Projects", "2026", "Archive"):
        for base in (app_paths.downloads_dir, home / "Documents"):
            for i in range(4):
                _write(base / name / f"f{i}.txt", b"same")
    assert tw.find_twins(Config(), app_paths.downloads_dir).twins == []


def test_combining_moves_only_files_keeps_exact_copies_aside_and_undo_puts_all_back(app_paths: AppPaths) -> None:
    dl, docs = _twin_setup(app_paths)
    before_dl = sorted(p.relative_to(dl).as_posix() for p in dl.rglob("*") if p.is_file())
    svc = _service(app_paths)
    try:
        res = svc.combine_twin_folders(str(docs), str(dl))
        assert res["ok"] and res["batch_id"].startswith("twins-")
        assert (docs / "only-in-downloads.nc").read_bytes() == b"G0 X0"
        assert res["kept_copies"] == 4
        kept = tw.kept_copies_root(app_paths.data_dir) / res["batch_id"]
        assert json.loads((kept / "kept.json").read_text())["days"] == tw.KEPT_COPIES_DAYS
        assert (kept / "Carvera Tool Files" / "notes" / "setup.txt").is_file()
        # Conflicts stay where they are, both copies; nothing went to Downloads › Duplicates.
        assert sorted(res["conflicts"]) == ["probe.json", "spindle.json"]
        assert (dl / "probe.json").read_bytes() == b"AAAAAAAA"
        assert (docs / "probe.json").read_bytes() == b"BBBBBBBB"
        assert not (app_paths.downloads_dir / "Duplicates").exists()
        assert sorted(p.name for p in dl.rglob("*") if p.is_file()) == ["probe.json", "spindle.json"]
        assert str(dl / "notes") in res["removed_dirs"]

        out = svc.undo_twin_combine(res["batch_id"], res["removed_dirs"])
        assert out["restored"] == 5
        assert sorted(p.relative_to(dl).as_posix() for p in dl.rglob("*") if p.is_file()) == before_dl
        assert not (docs / "only-in-downloads.nc").exists()
        assert not any(p.is_file() and p.name != "kept.json" for p in kept.rglob("*"))
    finally:
        svc.stop(timeout=1.0)


def test_a_copy_with_nothing_of_its_own_goes_away_and_comes_back_on_undo(app_paths: AppPaths) -> None:
    home = tw.HOME_OVERRIDE
    assert home is not None
    dl = app_paths.downloads_dir / "Lamp Parts"
    docs = home / "Documents" / "Lamp Parts"
    for name in ("base.stl", "shade.stl", "arm.stl"):
        _write(dl / name, name.encode() * 20)
        _write(docs / name, name.encode() * 20)
    (dl / "empty sub").mkdir()
    svc = _service(app_paths)
    try:
        res = svc.combine_twin_folders(str(docs), str(dl))
        assert not dl.exists()
        svc.undo_twin_combine(res["batch_id"], res["removed_dirs"])
        assert sorted(p.name for p in dl.iterdir()) == ["arm.stl", "base.stl", "empty sub", "shade.stl"]
    finally:
        svc.stop(timeout=1.0)


def test_cloud_only_files_are_never_opened_or_moved(app_paths: AppPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    dl, docs = _twin_setup(app_paths)
    online = {"only-in-downloads.nc"}
    monkeypatch.setattr(tw, "is_cloud_placeholder", lambda p: Path(p).name in online)
    plan = tw.plan_combine(docs, dl)
    assert "only-in-downloads.nc" in plan.online_only
    assert all(src.name not in online for src, _rel in plan.moves + plan.copies)


def test_refuses_folders_inside_each_other_or_the_whole_downloads(app_paths: AppPaths) -> None:
    dl, docs = _twin_setup(app_paths)
    svc = _service(app_paths)
    try:
        assert svc.combine_twin_folders(str(docs), str(app_paths.downloads_dir))["ok"] is False
        assert svc.combine_twin_folders(str(dl), str(dl / "notes"))["ok"] is False
        assert svc.combine_twin_folders(str(dl), str(dl))["ok"] is False
    finally:
        svc.stop(timeout=1.0)


def test_old_kept_copies_go_to_the_recycle_bin_only(app_paths: AppPaths) -> None:
    old = tw.start_kept_batch(app_paths.data_dir, "twins-old", Path("a"), Path("b"))
    _write(old / "X" / "a.txt", b"a")
    note = json.loads((old / "kept.json").read_text())
    note["made_at"] = time.time() - (tw.KEPT_COPIES_DAYS + 1) * 86400
    (old / "kept.json").write_text(json.dumps(note))
    new = tw.start_kept_batch(app_paths.data_dir, "twins-new", Path("a"), Path("b"))
    _write(new / "X" / "b.txt", b"b")
    binned: list[str] = []

    def _bin(files: list[str]) -> bool:  # stands in for the Recycle Bin
        binned.extend(files)
        for f in files:
            Path(f).unlink()
        return True

    assert tw.prune_kept_copies(app_paths.data_dir, recycle=_bin) == 1
    assert [Path(p).name for p in binned] == ["a.txt"]
    assert not old.exists()
    assert (new / "X" / "b.txt").exists()
    # A Recycle Bin that refuses leaves the files where they are.
    note = json.loads((new / "kept.json").read_text())
    note["made_at"] = 0
    (new / "kept.json").write_text(json.dumps(note))
    assert tw.prune_kept_copies(app_paths.data_dir, recycle=lambda files: False) == 0
    assert (new / "X" / "b.txt").exists()


def test_the_checkup_sheet_offers_the_twin_unticked_and_combines_it_with_one_undo(
    app_paths: AppPaths, v3_qapp, monkeypatch: pytest.MonkeyPatch  # noqa: ANN001
) -> None:
    from download_sorter.ui.main_window import MainWindow

    dl, docs = _twin_setup(app_paths)
    svc = _service(app_paths)
    win = MainWindow(svc)
    win.show()
    v3_qapp.processEvents()
    tab = win.folders_tab
    seen = []

    def _tick(dlg) -> bool:  # noqa: ANN001
        seen.append(dlg)
        assert len(dlg._twin_boxes) == 1
        box, keep, _twin = dlg._twin_boxes[0]
        assert not box.isChecked()
        assert keep.currentData() == str(docs.resolve())
        box.setChecked(True)
        assert dlg.apply_btn.isEnabled()
        return True

    monkeypatch.setattr(tab, "exec_checkup", _tick)
    try:
        tab.open_checkup()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not (docs / "only-in-downloads.nc").exists():
            v3_qapp.processEvents()
            time.sleep(0.01)
        assert seen and (docs / "only-in-downloads.nc").exists()
        assert tab.last_undo is not None
        tab.last_undo()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not (dl / "only-in-downloads.nc").exists():
            v3_qapp.processEvents()
            time.sleep(0.01)
        assert (dl / "only-in-downloads.nc").exists()
        assert (dl / "notes" / "setup.txt").exists()
    finally:
        win.close()
        svc.stop(timeout=1.0)
