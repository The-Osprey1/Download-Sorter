"""Undo puts back the folder tree too: folders a sort had to make go once they are empty.

A folder the person already had, or one with anything else inside, always stays.
"""

from __future__ import annotations

from pathlib import Path

from download_sorter.config import Config, save_config
from download_sorter.db import StateDB
from download_sorter.fs_ops import execute_folder_move, remove_made_folders
from download_sorter.paths import AppPaths
from download_sorter.service import SorterService


def _service(app_paths: AppPaths) -> SorterService:
    cfg = Config.with_starter_defaults()
    cfg.settle_seconds = 0.0
    save_config(cfg, app_paths)
    return SorterService(app_paths)


def _dirs(root: Path) -> list[str]:
    return sorted(str(p.relative_to(root)).replace("\\", "/") for p in root.rglob("*") if p.is_dir())


def test_undo_removes_the_folders_the_sort_made(app_paths: AppPaths) -> None:
    dl = app_paths.downloads_dir
    assert dl is not None
    (dl / "report.pdf").write_bytes(b"%PDF-1.4")
    (dl / "photo.jpg").write_bytes(b"\xff\xd8\xff")
    svc = _service(app_paths)
    try:
        assert _dirs(dl) == []
        assert len(svc.scan_top_level_now(settle_seconds=0.0)["moved"]) == 2
        assert {"Documents/PDF", "Images/JPG"} <= set(_dirs(dl))

        res = svc.undo_last_batch()
        assert res["restored"] == 2
        assert (dl / "report.pdf").exists() and (dl / "photo.jpg").exists()
        assert _dirs(dl) == [], "Undo leaves Downloads as it was, with no empty folders behind"
        assert len(res["removed_folders"]) == 4
    finally:
        svc.stop(timeout=1.0)


def test_a_folder_the_person_had_stays_even_when_empty(app_paths: AppPaths) -> None:
    dl = app_paths.downloads_dir
    assert dl is not None
    (dl / "Documents").mkdir()  # theirs, empty
    (dl / "report.pdf").write_bytes(b"%PDF-1.4")
    svc = _service(app_paths)
    try:
        svc.scan_top_level_now(settle_seconds=0.0)
        assert (dl / "Documents" / "PDF" / "report.pdf").exists()
        svc.undo_last_batch()
        assert (dl / "report.pdf").exists()
        assert _dirs(dl) == ["Documents"], "only the PDF folder the sort made goes"
    finally:
        svc.stop(timeout=1.0)


def test_a_made_folder_with_something_else_inside_stays(app_paths: AppPaths) -> None:
    dl = app_paths.downloads_dir
    assert dl is not None
    (dl / "report.pdf").write_bytes(b"%PDF-1.4")
    svc = _service(app_paths)
    try:
        svc.scan_top_level_now(settle_seconds=0.0)
        # The person saves their own file in the new folder before undoing.
        mine = dl / "Documents" / "PDF" / "my notes.txt"
        mine.write_text("keep me", encoding="utf-8")
        svc.undo_last_batch()
        assert (dl / "report.pdf").exists()
        assert mine.exists()
        assert _dirs(dl) == ["Documents", "Documents/PDF"]
    finally:
        svc.stop(timeout=1.0)


def test_undoing_in_either_order_leaves_no_empty_folders(app_paths: AppPaths) -> None:
    dl = app_paths.downloads_dir
    assert dl is not None
    svc = _service(app_paths)
    try:
        (dl / "first.pdf").write_bytes(b"%PDF-1.4 one")
        first = svc.scan_top_level_now(settle_seconds=0.0)["batch_id"]
        (dl / "second.pdf").write_bytes(b"%PDF-1.4 two")
        second = svc.scan_top_level_now(settle_seconds=0.0)["batch_id"]
        assert first != second

        # The older change first: its folder still holds the newer file, so it stays...
        svc.undo_batch_id(first)
        assert (dl / "Documents" / "PDF" / "second.pdf").exists()
        # ...and goes with the last file out, though that move did not make it.
        svc.undo_batch_id(second)
        assert (dl / "first.pdf").exists() and (dl / "second.pdf").exists()
        assert _dirs(dl) == []
    finally:
        svc.stop(timeout=1.0)


def test_undoing_one_file_removes_its_folder_only_when_empty(app_paths: AppPaths) -> None:
    dl = app_paths.downloads_dir
    assert dl is not None
    (dl / "a.pdf").write_bytes(b"%PDF-1.4 a")
    (dl / "b.pdf").write_bytes(b"%PDF-1.4 b")
    svc = _service(app_paths)
    try:
        res = svc.scan_top_level_now(settle_seconds=0.0)
        ids = {Path(m["dest_path"]).name: int(m["id"]) for m in res["moved"]}
        svc.undo_single_move(ids["a.pdf"])
        assert _dirs(dl) == ["Documents", "Documents/PDF"]
        svc.undo_single_move(ids["b.pdf"])
        assert _dirs(dl) == []
    finally:
        svc.stop(timeout=1.0)


def test_only_folders_a_move_made_are_ever_removed(tmp_path: Path) -> None:
    db = StateDB(tmp_path / "state.db")
    theirs = tmp_path / "Downloads" / "Empty but theirs"
    theirs.mkdir(parents=True)
    assert remove_made_folders(db, [theirs]) == []
    assert theirs.is_dir()


def test_a_folder_move_that_made_its_parent_puts_it_back_on_undo(app_paths: AppPaths) -> None:
    dl = app_paths.downloads_dir
    assert dl is not None
    project = dl / "Projects" / "Bracket"
    project.mkdir(parents=True)
    (project / "bracket.stl").write_bytes(b"solid x")
    svc = _service(app_paths)
    try:
        out = execute_folder_move(
            project,
            dl / "Projects" / "Done" / "Bracket",
            batch_id="proj-test",
            db=svc.db,
            watch_root=dl,
            reason="Marked done",
        )
        assert out["status"] == "moved"
        assert (dl / "Projects" / "Done" / "Bracket" / "bracket.stl").exists()
        svc.undo_batch_id("proj-test")
        assert (project / "bracket.stl").exists()
        assert _dirs(dl) == ["Projects", "Projects/Bracket"], "the Done folder it made is gone again"
    finally:
        svc.stop(timeout=1.0)
