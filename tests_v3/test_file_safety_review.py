"""Fixes from the outside code review of 4.0.0-beta.5: file safety first.

Every file-safety check here looks at bytes on disk, the real paths, and what the
history (journal) and Undo report, never only at a return value or a setting.
Only temporary folders are used.
"""

from __future__ import annotations

import errno
import os
import threading
import time
import zipfile
from pathlib import Path

import pytest

from download_sorter import fixes, fs_ops
from download_sorter import folder_designer as fd
from download_sorter.config import Config, Project, Rule
from download_sorter.db import NOTE_KEPT_BOTH, StateDB
from download_sorter.paths import AppPaths
from download_sorter.router import FileCandidate, RouteDecision, evaluate, project_type_folder
from download_sorter.service import SorterService


def _old(path: Path, age: float = 120.0) -> Path:
    t = time.time() - age
    os.utime(path, (t, t))
    return path


def _write(path: Path, data: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return _old(path)


def _decision(rel: str) -> RouteDecision:
    return RouteDecision(action="move", relative_dest=Path(rel), reason="test", matched_rule="Test", match_type="rule")


def _dest(cfg: Config, name: str) -> str:
    return fixes.dest_folder(evaluate(FileCandidate(name), cfg, include_trace=False))


def _tree(root: Path) -> dict[str, bytes]:
    return {
        str(p.relative_to(root)): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file() and ".staging" not in p.parts
    }


def _service(app_paths: AppPaths, cfg: Config | None = None) -> SorterService:
    from download_sorter.config import save_config

    if cfg is not None:
        save_config(cfg, app_paths)
    return SorterService(app_paths)


# ---------------------------------------------------------------------------
# 1. Two different files with the same name racing to one place
# ---------------------------------------------------------------------------
def test_two_same_name_files_racing_both_survive_and_undo_each(tmp_path: Path, monkeypatch) -> None:  # noqa: ANN001
    root = tmp_path / "Downloads"
    a = _write(root / "report.pdf", b"AAAA first file")
    b = _write(root / "Other" / "report.pdf", b"BBBB second, different file")
    db = StateDB(tmp_path / "state.db")
    real_find = fs_ops.find_renamed_duplicate
    raced: list[str] = []

    def _find(src, **kw):  # noqa: ANN001, ANN003
        # B has already picked Documents\report.pdf as free. Now A takes that name.
        if Path(src) == b and not raced:
            raced.append("a")
            assert fs_ops.execute_move(a, _decision("Documents/report.pdf"), batch_id="ba", db=db, watch_root=root)
        return real_find(src, **kw)

    monkeypatch.setattr(fs_ops, "find_renamed_duplicate", _find)
    rec_b = fs_ops.execute_move(b, _decision("Documents/report.pdf"), batch_id="bb", db=db, watch_root=root)
    assert raced and rec_b is not None
    docs = root / "Documents"
    assert (docs / "report.pdf").read_bytes() == b"AAAA first file"
    assert (docs / "report (2).pdf").read_bytes() == b"BBBB second, different file"
    rows = {r["batch_id"]: r for r in db.list_active_moves()}
    assert rows["ba"]["dest_path"] != rows["bb"]["dest_path"]
    assert Path(rows["bb"]["dest_path"]).name == "report (2).pdf"
    assert rows["bb"]["note"] == NOTE_KEPT_BOTH and rows["ba"]["note"] == ""
    assert rec_b["kept_both"] is True
    assert fs_ops.undo_batch(db, "bb")["restored"] == 1
    assert fs_ops.undo_batch(db, "ba")["restored"] == 1
    assert a.read_bytes() == b"AAAA first file"
    assert b.read_bytes() == b"BBBB second, different file"
    # The moves made Documents; with both files back, Undo removes it again.
    assert not docs.exists()


def test_cross_drive_staged_copy_never_replaces_a_file_that_appeared(tmp_path: Path, monkeypatch) -> None:  # noqa: ANN001
    root = tmp_path / "Downloads"
    src = _write(root / "plan.pdf", b"incoming")
    db = StateDB(tmp_path / "state.db")
    real_commit = fs_ops._commit_no_clobber
    real_copy = fs_ops.shutil.copy2

    def _commit(s: Path, d: Path) -> None:
        if Path(s) == src:
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        real_commit(s, d)

    def _copy(s: str, d: str) -> None:
        real_copy(s, d)
        # Another program saves a different plan.pdf while the copy was being made.
        (root / "Documents" / "plan.pdf").write_bytes(b"someone else's file")

    monkeypatch.setattr(fs_ops, "_commit_no_clobber", _commit)
    monkeypatch.setattr(fs_ops.shutil, "copy2", _copy)
    rec = fs_ops.execute_move(src, _decision("Documents/plan.pdf"), batch_id="x", db=db, watch_root=root)
    assert rec is not None and not src.exists()
    assert (root / "Documents" / "plan.pdf").read_bytes() == b"someone else's file"
    assert (root / "Documents" / "plan (2).pdf").read_bytes() == b"incoming"
    assert db.get_move(rec["id"])["dest_path"].endswith("plan (2).pdf")
    assert not (root / "Documents" / ".staging").exists()


def test_undo_keeps_both_when_the_original_name_is_taken_again(tmp_path: Path, monkeypatch) -> None:  # noqa: ANN001
    root = tmp_path / "Downloads"
    src = _write(root / "notes.txt", b"sorted copy")
    db = StateDB(tmp_path / "state.db")
    rec = fs_ops.execute_move(src, _decision("Documents/notes.txt"), batch_id="u", db=db, watch_root=root)
    assert rec is not None
    real_commit = fs_ops._commit_no_clobber

    def _commit(s: Path, d: Path) -> None:
        # Right as Undo puts it back, a new download takes the name.
        if Path(d) == src and not src.exists():
            src.write_bytes(b"new download")
        real_commit(s, d)

    monkeypatch.setattr(fs_ops, "_commit_no_clobber", _commit)
    res = fs_ops.undo_batch(db, "u")
    assert res["restored"] == 1 and res["restored_renamed"]
    assert src.read_bytes() == b"new download"
    assert (root / "notes (Restored).txt").read_bytes() == b"sorted copy"


def test_identical_file_arriving_at_the_name_still_goes_to_duplicates(tmp_path: Path, monkeypatch) -> None:  # noqa: ANN001
    root = tmp_path / "Downloads"
    a = _write(root / "same.bin", b"identical bytes")
    b = _write(root / "Other" / "same.bin", b"identical bytes")
    db = StateDB(tmp_path / "state.db")
    real_find = fs_ops.find_renamed_duplicate

    def _find(src, **kw):  # noqa: ANN001, ANN003
        if Path(src) == b and a.exists():
            fs_ops.execute_move(a, _decision("Archives/same.bin"), batch_id="a", db=db, watch_root=root)
        return real_find(src, **kw)

    monkeypatch.setattr(fs_ops, "find_renamed_duplicate", _find)
    rec = fs_ops.execute_move(b, _decision("Archives/same.bin"), batch_id="b", db=db, watch_root=root)
    assert rec is not None and rec["is_duplicate"]
    assert (root / "Archives" / "same.bin").read_bytes() == b"identical bytes"
    assert Path(rec["dest_path"]).read_bytes() == b"identical bytes"
    assert fs_ops.DUPLICATES_DIR in Path(rec["dest_path"]).parts


def test_watcher_and_move_to_racing_on_threads_keep_both(app_paths: AppPaths, monkeypatch) -> None:  # noqa: ANN001
    """The watcher's sorting path and Activity's Move to… at the same moment."""
    root = app_paths.downloads_dir
    cfg = Config.new_install()
    cfg.rules.insert(0, Rule(id="inv", name="Invoices", destination="Invoices", keywords=["invoice"]))
    svc = _service(app_paths, cfg)
    try:
        loose = _write(root / "invoice.pdf", b"loose download")
        sorted_dir = root / "Images"
        other = _write(sorted_dir / "invoice.pdf", b"already sorted, different")
        target = _dest(svc.config, "invoice.pdf")
        assert target == "Invoices"
        barrier = threading.Barrier(2, timeout=5)
        real_commit = fs_ops._commit_no_clobber
        waited: set[int] = set()

        def _commit(s: Path, d: Path) -> None:
            tid = threading.get_ident()
            if tid not in waited:
                waited.add(tid)
                barrier.wait()  # both moves have picked the same free name
            real_commit(s, d)

        monkeypatch.setattr(fs_ops, "_commit_no_clobber", _commit)
        out: dict[str, object] = {}
        t1 = threading.Thread(target=lambda: out.setdefault("watch", svc._process_paths([loose], settle_seconds=0)))
        t2 = threading.Thread(target=lambda: out.setdefault("refile", svc.refile([other], target)))
        t1.start()
        t2.start()
        t1.join(10)
        t2.join(10)
        monkeypatch.setattr(fs_ops, "_commit_no_clobber", real_commit)
        dest_dir = root.joinpath(*target.split("\\"))
        contents = sorted(p.read_bytes() for p in dest_dir.iterdir() if p.is_file())
        assert contents == [b"already sorted, different", b"loose download"]
        rows = svc.db.list_active_moves()
        assert len({r["dest_path"] for r in rows}) == 2
        for key in ("watch", "refile"):
            fs_ops.undo_batch(svc.db, out[key]["batch_id"])  # type: ignore[index]
        assert loose.read_bytes() == b"loose download"
        assert other.read_bytes() == b"already sorted, different"
    finally:
        svc.stop(timeout=1.0)


def test_interrupted_move_never_deletes_a_file_another_move_put_there(tmp_path: Path) -> None:
    root = tmp_path / "Downloads"
    db = StateDB(tmp_path / "state.db")
    src = _write(root / "a.txt", b"same")
    dest = _write(root / "Documents" / "a.txt", b"same")
    db.record_move(
        batch_id="other", filename="a.txt", src_path=root / "x.txt", dest_path=dest,
        reason="", matched_rule="", match_type="rule",
    )
    db.record_move_intent(
        batch_id="crash", filename="a.txt", src_path=src, dest_path=dest, reason="", matched_rule="", match_type="rule"
    )
    db.reconcile_incomplete_moves()
    assert dest.read_bytes() == b"same" and src.read_bytes() == b"same"


# ---------------------------------------------------------------------------
# Sources must really be inside the watched folder
# ---------------------------------------------------------------------------
@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs links")
def test_moves_refuse_sources_that_lead_outside(tmp_path: Path) -> None:
    root = tmp_path / "Downloads"
    root.mkdir()
    outside = _write(tmp_path / "Private" / "secret.pdf", b"not yours")
    link = root / "secret.pdf"
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("links not allowed here")
    db = StateDB(tmp_path / "state.db")
    assert fs_ops.execute_move(link, _decision("Documents/secret.pdf"), batch_id="x", db=db, watch_root=root) is None
    assert outside.read_bytes() == b"not yours"
    assert db.list_active_moves() == []


# ---------------------------------------------------------------------------
# 2. Project folders move as one piece
# ---------------------------------------------------------------------------
def _lamp_cfg() -> Config:
    return fd.add_project(Config.new_install(), "Desk Lamp", ["lamp"]).config


def test_mark_done_refuses_an_occupied_archive_folder(app_paths: AppPaths) -> None:
    root = app_paths.downloads_dir
    svc = _service(app_paths, _lamp_cfg())
    try:
        _write(root / "Projects" / "Desk Lamp" / "lamp-shade.stl", b"active")
        _write(root / "Projects" / "Done" / "Desk Lamp" / "previous-build.pdf", b"old project")
        before = _tree(root)
        change = fd.set_project_done(svc.config, "Projects\\Desk Lamp", True)
        assert change.project_move == ("Projects\\Desk Lamp", "Projects\\Done\\Desk Lamp")
        assert change.disk_moves == []
        res = svc.relocate_project_folder(*change.project_move)
        assert res["status"] == "occupied"
        assert _tree(root) == before
        assert svc.db.list_active_moves() == []
    finally:
        svc.stop(timeout=1.0)


def test_mark_done_moves_the_whole_folder_with_empty_subfolders_and_undoes(app_paths: AppPaths) -> None:
    root = app_paths.downloads_dir
    svc = _service(app_paths, _lamp_cfg())
    try:
        proj = root / "Projects" / "Desk Lamp"
        _write(proj / "3D Models" / "lamp-shade.stl", b"shade")
        (proj / "Renders").mkdir(parents=True)
        res = svc.relocate_project_folder("Projects\\Desk Lamp", "Projects\\Done\\Desk Lamp")
        assert res["status"] == "moved"
        done = root / "Projects" / "Done" / "Desk Lamp"
        assert (done / "3D Models" / "lamp-shade.stl").read_bytes() == b"shade"
        assert (done / "Renders").is_dir() and not proj.exists()
        undo = fs_ops.undo_batch(svc.db, res["batch_id"])
        assert undo["restored"] == 1
        assert (proj / "3D Models" / "lamp-shade.stl").read_bytes() == b"shade" and (proj / "Renders").is_dir()
        assert not done.exists()
    finally:
        svc.stop(timeout=1.0)


def test_bring_back_never_takes_an_unrelated_active_folder(app_paths: AppPaths) -> None:
    root = app_paths.downloads_dir
    cfg = fd.set_project_done(_lamp_cfg(), "Projects\\Desk Lamp", True).config
    svc = _service(app_paths, cfg)
    try:
        _write(root / "Projects" / "Done" / "Desk Lamp" / "old.pdf", b"archived")
        _write(root / "Projects" / "Desk Lamp" / "unrelated.pdf", b"someone else's")
        before = _tree(root)
        change = fd.set_project_done(svc.config, "Projects\\Done\\Desk Lamp", False)
        assert svc.relocate_project_folder(*change.project_move)["status"] == "occupied"
        assert _tree(root) == before
    finally:
        svc.stop(timeout=1.0)


def test_a_locked_file_keeps_the_project_in_one_piece(app_paths: AppPaths, monkeypatch) -> None:  # noqa: ANN001
    root = app_paths.downloads_dir
    svc = _service(app_paths, _lamp_cfg())
    try:
        locked = _write(root / "Projects" / "Desk Lamp" / "open.3mf", b"open in slicer")
        _write(root / "Projects" / "Desk Lamp" / "notes.pdf", b"notes")
        monkeypatch.setattr(fs_ops, "is_file_locked", lambda p: Path(p) == locked)
        before = _tree(root)
        res = svc.relocate_project_folder("Projects\\Desk Lamp", "Projects\\Done\\Desk Lamp")
        assert res["status"] == "locked" and res["locked_file"].endswith("open.3mf")
        assert _tree(root) == before
        assert svc.db.list_active_moves() == []
    finally:
        svc.stop(timeout=1.0)


def test_a_project_with_no_folder_is_a_settings_only_change(app_paths: AppPaths) -> None:
    svc = _service(app_paths, _lamp_cfg())
    try:
        res = svc.relocate_project_folder("Projects\\Desk Lamp", "Projects\\Done\\Desk Lamp")
        assert res["status"] == "missing" and res["batch_id"] == ""
        assert not (app_paths.downloads_dir / "Projects").exists()
    finally:
        svc.stop(timeout=1.0)


def test_conversion_to_a_project_is_a_folder_move(app_paths: AppPaths) -> None:
    root = app_paths.downloads_dir
    cfg = fd.add_folder(Config.new_install(), "Desk Lamp", "", fd.FolderCues(keywords=["lamp"])).config
    svc = _service(app_paths, cfg)
    try:
        _write(root / "Desk Lamp" / "lamp.stl", b"x")
        (root / "Desk Lamp" / "Empty").mkdir()
        _write(root / "Projects" / "Desk Lamp" / "already.pdf", b"other")
        change = fd.make_project(svc.config, "Desk Lamp")
        assert change.project_move == ("Desk Lamp", "Projects\\Desk Lamp")
        assert svc.relocate_project_folder(*change.project_move)["status"] == "occupied"
        assert (root / "Desk Lamp" / "lamp.stl").exists() and (root / "Desk Lamp" / "Empty").is_dir()
    finally:
        svc.stop(timeout=1.0)


def _sync_window(app_paths: AppPaths, cfg: Config, v3_qapp):  # noqa: ANN001, ANN202
    from download_sorter.ui.main_window import MainWindow

    svc = _service(app_paths, cfg)
    win = MainWindow(svc)

    def _run(fn, done, *_a, pass_progress=False, **_k):  # noqa: ANN001, ANN003
        res = fn(lambda *_x: None) if pass_progress else fn()
        done(res)

    win._run_service_action = _run  # type: ignore[assignment]
    win.folders_tab._run_service_action = _run  # type: ignore[attr-defined]
    win.confirm_move_plan = lambda plan, target: True  # type: ignore[assignment]
    return win, svc


def test_settings_only_undo_leaves_an_unrelated_refile_alone(app_paths: AppPaths, v3_qapp) -> None:  # noqa: ANN001
    root = app_paths.downloads_dir
    win, svc = _sync_window(app_paths, _lamp_cfg(), v3_qapp)
    try:
        tab = win.folders_tab
        assert tab.apply(lambda cfg: fd.set_project_done(cfg, "Projects\\Desk Lamp", True))
        v3_qapp.processEvents()
        assert svc.config.projects[0].done
        undo_done = tab.last_undo
        # An unrelated Move to… afterwards.
        f = _write(root / "Images" / "photo.png", b"png")
        moved = svc.refile([f], "Documents")
        assert moved["moved_count"] == 1
        assert undo_done is not None
        undo_done()
        v3_qapp.processEvents()
        assert not svc.config.projects[0].done
        assert (root / "Documents" / "photo.png").read_bytes() == b"png"
        assert svc.db.get_batch_moves(moved["batch_id"]), "the refile is still in history"
    finally:
        win.close()
        svc.stop(timeout=1.0)


def test_occupied_archive_keeps_project_active_and_shows_the_conflict(app_paths: AppPaths, v3_qapp) -> None:  # noqa: ANN001
    root = app_paths.downloads_dir
    _write(root / "Projects" / "Desk Lamp" / "lamp.stl", b"a")
    _write(root / "Projects" / "Done" / "Desk Lamp" / "previous-build.pdf", b"b")
    win, svc = _sync_window(app_paths, _lamp_cfg(), v3_qapp)
    try:
        tab = win.folders_tab
        before = _tree(root)
        tab.apply(lambda cfg: fd.set_project_done(cfg, "Projects\\Desk Lamp", True))
        v3_qapp.processEvents()
        assert not svc.config.projects[0].done, "settings only change once the folder moved"
        assert _tree(root) == before
        page = tab.page_project
        assert not page.conflict.isHidden()
        assert page.conflict_title.text() == "A folder named Desk Lamp already exists in Done"
        assert page.conflict_active.text() == "Projects › Desk Lamp"
        assert page.conflict_existing.text() == "Projects › Done › Desk Lamp"
        assert "previous-build.pdf" in page.conflict_files.text()
        assert page.conflict_open.text() == "Open existing folder"
        assert page.conflict_keep.text() == "Keep project active"
    finally:
        win.close()
        svc.stop(timeout=1.0)


def test_undo_pressed_while_moving_waits_for_that_edit(app_paths: AppPaths, v3_qapp) -> None:  # noqa: ANN001
    from download_sorter.ui.folders.folders_tab import FolderOperation

    win, svc = _sync_window(app_paths, _lamp_cfg(), v3_qapp)
    try:
        tab = win.folders_tab
        op = FolderOperation(op_id="x", message="m", before=Config.new_install(), pending=True)
        tab._ops["x"] = op
        tab.undo_operation("x")
        assert op.undo_requested and not op.undone
        tab.operation_settled("x", [])
        for _ in range(3):
            v3_qapp.processEvents()
        assert op.undone
    finally:
        win.close()
        svc.stop(timeout=1.0)


# ---------------------------------------------------------------------------
# 3. Preview and execution agree
# ---------------------------------------------------------------------------
def test_plan_covers_other_holds_slicer_files_and_execution_revalidates(app_paths: AppPaths, monkeypatch) -> None:  # noqa: ANN001
    from download_sorter import slicer_sync

    root = app_paths.downloads_dir
    cfg = Config.new_install()
    svc = _service(app_paths, cfg)
    try:
        spec = _write(root / "Other" / "lamp-spec.pdf", b"spec")
        shade = _write(root / "lamp-shade.stl", b"shade")
        base = _write(root / "lamp-base.stl", b"base")
        changed = _write(root / "lamp-wiring.pdf", b"v1")
        monkeypatch.setattr(slicer_sync, "open_in_running_slicer", lambda p: "OrcaSlicer" if Path(p).name == "lamp-base.stl" else "")
        trial = fd.add_project(svc.config, "Desk Lamp", ["lamp"]).config
        plan = svc.plan_fill("Projects\\Desk Lamp", cfg=trial)
        moving = {m.filename: (m.from_folder, m.dest_folder) for m in plan.moves}
        assert moving["lamp-spec.pdf"] == ("Other", "Projects\\Desk Lamp\\Documents")
        assert moving["lamp-shade.stl"] == ("", "Projects\\Desk Lamp\\3D Models")
        assert [(m.filename, m.hold) for m in plan.held] == [("lamp-base.stl", "Waiting for OrcaSlicer to close")]
        assert plan.count == 3
        # After the preview: one file changes, one new matching file arrives.
        changed.write_bytes(b"v2 longer")
        late = _write(root / "lamp-late.pdf", b"late")
        svc.update_config(trial)
        res = svc.execute_move_plan(plan)
        assert res["moved_count"] == 2
        assert [s["src"] for s in res["skipped"]] == [str(changed)]
        assert (root / "Projects" / "Desk Lamp" / "Documents" / "lamp-spec.pdf").read_bytes() == b"spec"
        assert (root / "Projects" / "Desk Lamp" / "3D Models" / "lamp-shade.stl").read_bytes() == b"shade"
        assert base.exists() and changed.exists() and late.exists() and not spec.exists() and not shade.exists()
    finally:
        svc.stop(timeout=1.0)


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs links")
def test_plan_ignores_an_other_folder_that_leads_outside(app_paths: AppPaths) -> None:
    root = app_paths.downloads_dir
    outside = app_paths.downloads_dir.parent / "Elsewhere"
    _write(outside / "lamp-private.pdf", b"private")
    try:
        (root / "Other").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("links not allowed here")
    svc = _service(app_paths, Config.new_install())
    try:
        trial = fd.add_project(svc.config, "Desk Lamp", ["lamp"]).config
        plan = svc.plan_fill("Projects\\Desk Lamp", cfg=trial)
        assert plan.moves == [] and plan.held == []
        svc.update_config(trial)
        svc.execute_move_plan(svc.plan_fill("Projects\\Desk Lamp"))
        assert (outside / "lamp-private.pdf").read_bytes() == b"private"
    finally:
        svc.stop(timeout=1.0)


def test_move_preview_sheet_shows_the_plan(app_paths: AppPaths, v3_qapp, monkeypatch) -> None:  # noqa: ANN001
    from download_sorter import slicer_sync
    from download_sorter.ui.folders.move_preview import MovePreviewDialog

    root = app_paths.downloads_dir
    svc = _service(app_paths, Config.new_install())
    try:
        _write(root / "Other" / "lamp-spec.pdf", b"spec")
        _write(root / "lamp-shade.stl", b"shade")
        _write(root / "lamp-base.stl", b"base")
        monkeypatch.setattr(slicer_sync, "open_in_running_slicer", lambda p: "OrcaSlicer" if Path(p).name == "lamp-base.stl" else "")
        trial = fd.add_project(svc.config, "Desk Lamp", ["lamp"]).config
        plan = svc.plan_fill("Projects\\Desk Lamp", cfg=trial)
        dlg = MovePreviewDialog(plan, "Projects\\Desk Lamp")
        assert dlg.title.text() == "Move files into Desk Lamp?"
        assert sorted(dlg.rows()) == [
            ("lamp-shade.stl", "Downloads", "Desk Lamp › 3D Models"),
            ("lamp-spec.pdf", "Other", "Desk Lamp › Documents"),
        ]
        assert dlg.held_rows == [("lamp-base.stl", "Waiting for OrcaSlicer to close")]
        assert dlg.move_btn.text() == "Move 2 files" and dlg.cancel_btn.text() == "Cancel"
        dlg.deleteLater()
    finally:
        svc.stop(timeout=1.0)


def test_sheet_drops_a_preview_for_old_input_and_after_closing(app_paths: AppPaths, v3_qapp, monkeypatch) -> None:  # noqa: ANN001
    from download_sorter.move_plan import MovePlan
    from download_sorter.ui.folders import new_folder_sheet as nfs

    pending: list[tuple] = []
    monkeypatch.setattr(nfs, "run_async", lambda work, done, *_a, **_k: pending.append((work, done)) or True)
    calls: list[str] = []

    def _planner(cfg: Config, path: str) -> MovePlan:
        calls.append(path)
        return MovePlan(root="", folders=[path])

    # Projects start from a word in their own sheet (test_project_from_word_ui.py checks the
    # same there); the type folder page plans the same way.
    sheet = nfs.NewFolderSheet(Config.new_install(), [], None, start="type", planner=_planner)
    sheet.type_name.setText("Laser")
    sheet._extra_exts = [".dxf", ".lbrn"]
    sheet._build_chips()  # added endings start ticked
    sheet._update_preview()
    first = pending.pop(0)
    sheet._chips[".lbrn"][0].setChecked(False)  # the input changes before the first result is back
    sheet._update_preview()
    first_key, first_plan = first[0]()
    first[1]((first_key, first_plan))
    assert first_key != sheet._want_key
    assert sheet._plan is None, "a result for the old file types is not used"
    work, done = pending.pop(0)
    sheet.reject()
    done(work())  # arrives after the sheet closed: no crash, nothing handed over
    assert sheet.plan is None
    sheet.deleteLater()


# ---------------------------------------------------------------------------
# 4. Routing rules and older setups
# ---------------------------------------------------------------------------
def test_first_configured_project_wins_everywhere(app_paths: AppPaths) -> None:
    cfg = Config.new_install()
    cfg = fd.add_project(cfg, "Lamp", ["lamp"]).config
    cfg = fd.add_project(cfg, "Desk", ["desk"]).config
    assert _dest(cfg, "desk-lamp.stl").startswith("Projects\\Lamp")
    root = app_paths.downloads_dir
    svc = _service(app_paths, cfg)
    try:
        _write(root / "desk-lamp.stl", b"x")
        assert [m.filename for m in svc.plan_fill("Projects\\Lamp").moves] == ["desk-lamp.stl"]
        assert svc.plan_fill("Projects\\Desk").moves == []
        items = fixes.build_plan([(FileCandidate("desk-lamp.stl"), evaluate(FileCandidate("desk-lamp.stl"), cfg))], cfg)
        assert items[0].project == "Lamp"
    finally:
        svc.stop(timeout=1.0)


@pytest.mark.parametrize("word", ["a!!", "!!!", "--", "ab", "a b"])
def test_project_words_are_checked_after_normalizing(word: str) -> None:
    with pytest.raises(fd.DesignerError):
        fd.add_project(Config.new_install(), "Desk Lamp", [word])


@pytest.mark.parametrize("name", ["CON", "nul", "com1", "LPT9", "con.txt"])
def test_project_names_use_the_windows_folder_name_check(name: str) -> None:
    with pytest.raises(fd.DesignerError):
        fd.add_project(Config.new_install(), name, ["lamp"])
    cfg = _lamp_cfg()
    with pytest.raises(fd.DesignerError):
        fd.rename_folder(cfg, "Projects\\Desk Lamp", name)


def test_project_type_folders_use_your_own_and_deep_type_folders() -> None:
    cfg = _lamp_cfg()
    cfg.rules.insert(0, Rule(id="mine", name="G-code", destination="Code\\G-Code\\Marlin", extensions=[".gcode"]))
    assert project_type_folder(cfg, ".gcode") == "Code"
    assert _dest(cfg, "lamp-base.gcode") == "Projects\\Desk Lamp\\Code"
    assert _dest(cfg, "lamp.qqq") == "Projects\\Desk Lamp", "an unclaimed type stays loose"
    # A rule with words is not a type folder.
    cfg.rules.insert(0, Rule(id="w", name="x", destination="Receipts", extensions=[".pdf"], keywords=["receipt"]))
    assert _dest(cfg, "lamp-manual.pdf") == "Projects\\Desk Lamp\\Documents"


def test_beta4_projects_stay_loose_until_type_folders_are_turned_on() -> None:
    data = _lamp_cfg().to_dict()
    for p in data["projects"]:
        p.pop("by_type")
    old = Config.from_dict(data)
    assert _dest(old, "lamp-base.stl") == "Projects\\Desk Lamp"


def test_done_projects_stop_rules_aimed_at_them_and_get_them_back() -> None:
    cfg = _lamp_cfg()
    cfg.rules.insert(0, Rule(id="shades", name="Shades", destination="Projects\\Desk Lamp\\Shades", keywords=["shade"]))
    assert _dest(cfg, "big-shade.pdf") == "Projects\\Desk Lamp\\Shades"
    done = fd.set_project_done(cfg, "Projects\\Desk Lamp", True).config
    kept = next(r for r in done.rules if r.id == "shades")
    assert kept.destination == "Projects\\Done\\Desk Lamp\\Shades"
    assert not _dest(done, "big-shade.pdf").startswith("Projects")
    back = fd.set_project_done(done, "Projects\\Done\\Desk Lamp", False).config
    assert _dest(back, "big-shade.pdf") == "Projects\\Desk Lamp\\Shades"


def test_new_files_saved_inside_projects_stay_put(app_paths: AppPaths) -> None:
    cfg = fd.set_project_done(_lamp_cfg(), "Projects\\Desk Lamp", True).config
    cfg = fd.add_project(cfg, "Robot", ["robot"]).config
    cfg.projects.append(Project(name="Old Place", keywords=["oldplace"], folder="Work\\Old Place"))
    cfg.sort_new_files_in_subfolders = True
    root = app_paths.downloads_dir
    svc = _service(app_paths, cfg)
    try:
        for rel in ("Projects/Done/Desk Lamp/new-photo.png", "Projects/Robot/3D Models/manual.pdf", "Work/Old Place/x.stl"):
            f = _write(root / rel, b"x")
            assert svc._nested_decision(f, root.resolve(), svc.config) is None, rel
    finally:
        svc.stop(timeout=1.0)


def test_make_it_a_project_keeps_independent_rules(app_paths: AppPaths) -> None:
    cfg = fd.add_folder(Config.new_install(), "Desk Lamp", "", fd.FolderCues(keywords=["lamp"])).config
    cfg.rules.insert(0, Rule(id="site", name="From the shop", destination="Desk Lamp", domains=["lampshop.example"]))
    cfg.rules.insert(0, Rule(id="ren", name="Renamed", destination="Desk Lamp", keywords=["bulb"], rename_template="{stem}-bulb"))
    cfg.rules.insert(0, Rule(id="same", name="Same words", destination="Desk Lamp", keywords=["lamp"]))
    change = fd.make_project(cfg, "Desk Lamp")
    by_id = {r.id: r for r in change.config.rules}
    assert by_id["site"].destination == "Projects\\Desk Lamp"
    assert by_id["ren"].destination == "Projects\\Desk Lamp" and by_id["ren"].rename_template == "{stem}-bulb"
    assert "same" not in by_id, "a rule that only repeats the project words goes"


def test_tidy_accepting_a_suggestion_keeps_rename_and_unzip(app_paths: AppPaths) -> None:
    root = app_paths.downloads_dir
    cfg = Config.new_install()
    cfg.rules.insert(
        0,
        Rule(id="kit", name="Kits", destination="Kits", keywords=["kit"], rename_template="kit-{stem}", auto_unzip=True),
    )
    cfg.settle_seconds = 0  # the file's change time can't be set back in a test
    svc = _service(app_paths, cfg)
    try:
        z = root / "lamp kit.zip"
        with zipfile.ZipFile(z, "w") as zf:
            zf.writestr("readme.txt", "hello")
        _old(z)
        routed = _dest(svc.config, z.name)
        res = svc.tidy_planned({str(z): routed})
        assert len(res["moved"]) == 1
        rec = res["moved"][0]
        assert rec["matched_rule"] == "Kits"
        assert Path(rec["dest_path"]).name != z.name, "the rule's rename is kept"
        assert any(p.name == "readme.txt" for p in (root / "Kits").rglob("*")), "the rule's unzip is kept"
    finally:
        svc.stop(timeout=1.0)


def test_project_made_in_tidy_uses_normal_routing_and_keeps_hand_choices(v3_qapp) -> None:  # noqa: ANN001
    from download_sorter.ui.folders.tidy_review import TidyReviewDialog

    holder: dict[str, Config] = {"cfg": fd.add_project(Config.new_install(), "Lamp", ["lamp"]).config}

    def _save(name: str, words: list[str]) -> str:
        holder["cfg"] = fd.add_project(holder["cfg"], name, words).config
        return ""

    def _route(it):  # noqa: ANN001, ANN202
        dec = evaluate(FileCandidate(it.filename), holder["cfg"], include_trace=False)
        return fixes.dest_folder(dec), dec.matched_rule

    plan = [
        fixes.PlanItem(path="/d/desk-lamp.stl", filename="desk-lamp.stl", dest="Projects\\Lamp\\3D Models"),
        fixes.PlanItem(path="/d/desk-notes.pdf", filename="desk-notes.pdf", dest="Documents"),
        fixes.PlanItem(path="/d/desk-photo.png", filename="desk-photo.png", dest="Images"),
    ]
    dlg = TidyReviewDialog(plan, None, save_project=_save, route=_route)
    dlg.move_items([2], "Keep Here", ask=False)
    dlg._on_answer("project", ("Desk", ["desk"]))
    by = {it.filename: it for it in dlg.items}
    assert by["desk-lamp.stl"].dest == "Projects\\Lamp\\3D Models", "the older project still wins"
    assert by["desk-notes.pdf"].dest == "Projects\\Desk\\Documents", "type folder inside the new project"
    assert by["desk-photo.png"].dest == "Keep Here", "a hand-made choice is kept"
    dlg.deleteLater()


def _beta4_broken_setup() -> Config:
    from download_sorter.config import REPAIR_TYPE_SUBFOLDERS

    cfg = Config.new_install()
    cfg.repairs_done = [r for r in cfg.repairs_done if r != REPAIR_TYPE_SUBFOLDERS]
    cfg.type_subfolders = {k: v for k, v in cfg.type_subfolders.items() if k != ".png"}
    return cfg


def test_loading_an_older_setup_moves_no_files_and_offers_a_preview(app_paths: AppPaths) -> None:
    root = app_paths.downloads_dir
    _write(root / "Images" / "shot.png", b"png bytes")
    _write(root / "Images" / "photo.jpg", b"jpg bytes")
    _write(root / "Documents" / "PDF" / "a.pdf", b"pdf")
    svc = _service(app_paths, _beta4_broken_setup())
    try:
        before = _tree(root)
        res = svc.run_startup_repairs()
        assert "batch_id" not in res or not res["batch_id"]
        assert _tree(root) == before, "startup changes settings only"
        assert svc.db.list_active_moves() == []
        if res["restored"]:
            plan = svc.plan_repair_moves(res["restored"])
            assert [m.filename for m in plan.moves] == ["shot.png"]
            out = svc.execute_move_plan(plan, create_folders=False)
            assert out["moved_count"] == 1
            assert (root / "Images" / "PNG" / "shot.png").read_bytes() == b"png bytes"
            assert fs_ops.undo_batch(svc.db, out["batch_id"])["restored"] == 1
            assert (root / "Images" / "shot.png").read_bytes() == b"png bytes"
    finally:
        svc.stop(timeout=1.0)


def test_a_beta4_project_named_done_loads_in_place_and_can_be_renamed(app_paths: AppPaths) -> None:
    root = app_paths.downloads_dir
    cfg = Config.new_install()
    cfg.projects = [
        Project(name="Done", keywords=["finished"], folder="Projects\\Done", by_type=False),
        Project(name="Desk Lamp", keywords=["lamp"], folder="Projects\\Desk Lamp", by_type=False),
    ]
    _write(root / "Projects" / "Done" / "finished-part.stl", b"keep me")
    svc = _service(app_paths, cfg)
    try:
        before = _tree(root)
        svc.run_startup_repairs()
        loaded = svc.config
        assert [p.name for p in loaded.projects] == ["Done", "Desk Lamp"]
        assert _tree(root) == before
        with pytest.raises(fd.DesignerError):
            fd.set_project_done(loaded, "Projects\\Desk Lamp", True)
        change = fd.rename_folder(loaded, "Projects\\Done", "Finished Parts")
        assert change.project_move == ("Projects\\Done", "Projects\\Finished Parts")
        assert svc.relocate_project_folder(*change.project_move)["status"] == "moved"
        assert (root / "Projects" / "Finished Parts" / "finished-part.stl").read_bytes() == b"keep me"
        after = change.config
        assert fd.set_project_done(after, "Projects\\Desk Lamp", True).project_move is not None
    finally:
        svc.stop(timeout=1.0)


# ---------------------------------------------------------------------------
# 5. Activity: Undo bound to one change
# ---------------------------------------------------------------------------
def test_activity_lists_changes_with_an_undo_preview(app_paths: AppPaths, v3_qapp) -> None:  # noqa: ANN001
    from download_sorter.activity import describe_batch, headline

    root = app_paths.downloads_dir
    svc = _service(app_paths, Config.new_install())
    try:
        trial = fd.add_project(svc.config, "Desk Lamp", ["lamp"]).config
        _write(root / "Other" / "lamp-spec.pdf", b"spec")
        _write(root / "lamp-shade.stl", b"shade")
        svc.update_config(trial)
        res = svc.execute_move_plan(svc.plan_fill("Projects\\Desk Lamp"))
        batch = res["batch_id"]
        (bid, moves), = [b for b in svc.db.recent_batch_moves() if b[0] == batch]
        ch = describe_batch(bid, moves, root.resolve())
        assert headline(ch) == "Moved 2 files into Desk Lamp"
        assert ch.undo_label == "Undo these 2 moves"
        assert sorted((r.filename, r.restore_to) for r in ch.rows) == [("lamp-shade.stl", "Downloads"), ("lamp-spec.pdf", "Other")]
        # Each row also says where the file went (4.3.0).
        assert all(r.moved_to.startswith("Projects › Desk Lamp") for r in ch.rows)

        from download_sorter.ui.recent_changes import RecentChangesPanel

        panel = RecentChangesPanel()
        panel.set_changes([ch])
        head = panel.table.headerItem()
        assert [head.text(i) for i in range(3)] == ["File", "Moved to", "Undo puts it back in"]
        assert panel.table.topLevelItem(0).text(1).startswith("Projects › Desk Lamp")
        panel.deleteLater()
    finally:
        svc.stop(timeout=1.0)


def test_containment_holds_while_another_move_is_making_the_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """On Windows, resolving a folder that another move is creating can fail for a moment.

    That must not make a path inside Downloads look like it is outside (which
    refused the second move when the watcher and Move to… raced).
    """
    from download_sorter import dest as dest_mod

    root = tmp_path / "Downloads"
    root.mkdir()
    busy = root / "Invoices"
    real_resolve = Path.resolve

    def flaky(self: Path, strict: bool = False) -> Path:
        if busy in (self, *self.parents):
            raise PermissionError(5, "Access is denied")
        return real_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", flaky)
    target = busy / "invoice.pdf"
    assert dest_mod.steady_resolve(target) == real_resolve(root) / "Invoices" / "invoice.pdf"
    assert dest_mod.is_under_watch_root(target, root)
    assert not dest_mod.is_under_watch_root(busy / ".." / ".." / "elsewhere.pdf", root)


def test_long_path_prefix_is_the_same_place() -> None:
    """Windows can hand back ``\\\\?\\C:\\...`` mid-race; it must still count as inside Downloads."""
    from download_sorter.dest import _plain_windows_path

    assert str(_plain_windows_path(Path("\\\\?\\C:\\Users\\me\\Downloads\\a.pdf"))) == "C:\\Users\\me\\Downloads\\a.pdf"
    assert str(_plain_windows_path(Path("\\\\?\\UNC\\server\\share\\a.pdf"))) == "\\\\server\\share\\a.pdf"
    assert str(_plain_windows_path(Path("C:\\plain.pdf"))) == "C:\\plain.pdf"
