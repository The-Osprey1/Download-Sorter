"""Fixes for the outside audit of 5.0.0 (Dec 2026). The numbers are the audit's.

Each test makes the problem the auditor described happen and checks that no file of the
person's is lost, changed or moved behind their back.
"""

from __future__ import annotations

import errno
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

import pytest

from download_sorter import fs_ops
from download_sorter import quick_switcher as qs
from download_sorter.config import Config, save_config
from download_sorter.db import StateDB
from download_sorter.paths import AppPaths
from download_sorter.router import RouteDecision
from download_sorter.service import SorterService

ROOT = Path(__file__).resolve().parents[1]
DAY = 86400.0


def _write(path: Path, data: str = "x", *, age: float = 3600.0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data, encoding="utf-8")
    then = time.time() - age
    os.utime(path, (then, then))
    return path


def _to(rel: str) -> RouteDecision:
    return RouteDecision(action="move", relative_dest=Path(rel), reason="test", matched_rule="test", match_type="rule")


@pytest.fixture
def svc(app_paths: AppPaths):
    cfg = Config.new_install()
    cfg.settle_seconds = 0.0
    cfg.tutorial_completed = True
    save_config(cfg, app_paths)
    service = SorterService(app_paths)
    yield service
    service.stop(timeout=1.0)


@pytest.fixture
def root(app_paths: AppPaths) -> Path:
    return app_paths.downloads_dir


# ---------------------------------------------------------------- 1: picking several files at once


@pytest.fixture
def hard_links(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stage files the way Windows does (hard links), on any system."""
    if sys.platform != "win32":
        monkeypatch.setattr(Path, "symlink_to", lambda self, src: os.link(src, self))


def test_01_two_files_with_one_name_never_touch_each_other(root: Path, hard_links) -> None:  # noqa: ANN001
    school, work = _write(root / "School" / "report.pdf", "school"), _write(root / "Work" / "report.pdf", "work")
    _stage, staged = qs.stage_batch([school, work], "b1", root)
    assert school.read_text() == "school" and work.read_text() == "work"
    assert [p.name for p in staged] == ["report.pdf", "report (2).pdf"]
    assert [p.read_text() for p in staged] == ["school", "work"]


def test_01_the_same_batch_twice_uses_a_new_folder(root: Path, hard_links) -> None:  # noqa: ANN001
    a, b = _write(root / "A" / "x.txt", "a"), _write(root / "B" / "x.txt", "b")
    first, _ = qs.stage_batch([a], "same", root)
    second, staged = qs.stage_batch([b], "same", root)
    assert first != second and staged[0].read_text() == "b"
    assert a.read_text() == "a"


def test_01_a_copy_never_lands_on_an_existing_file(tmp_path: Path) -> None:
    mine, other = _write(tmp_path / "mine.txt", "mine"), _write(tmp_path / "other.txt", "other")
    with pytest.raises(FileExistsError):
        qs._copy_to_new(other, mine)  # noqa: SLF001
    assert mine.read_text() == "mine"


def test_01_work_saved_in_the_hidden_folder_is_never_cleared_out(root: Path, hard_links) -> None:  # noqa: ANN001
    """Programs remember the last folder they opened from, and save there."""
    a, b = _write(root / "A" / "a.docx", "a"), _write(root / "B" / "b.docx", "b")
    stage, staged = qs.stage_batch([a, b], "b1", root)
    saved = _write(stage / "new letter.docx", "written today")
    # Word saves by writing a new file and giving it the old one's name.
    staged[1].unlink()
    _write(staged[1], "b, edited")
    then = time.time() - 2 * DAY
    os.utime(stage, (then, then))

    assert qs.prune_stages(root) == 0
    assert sorted(p.name for p in stage.iterdir()) == ["b.docx", "new letter.docx"]
    assert saved.read_text() == "written today" and staged[1].read_text() == "b, edited"
    assert a.read_text() == "a" and b.read_text() == "b"


# ---------------------------------------------------------------- 2 and 3: moves between drives


@pytest.fixture
def two_drives(monkeypatch: pytest.MonkeyPatch) -> None:
    real = fs_ops._commit_no_clobber  # noqa: SLF001

    def _commit(src: Path, dest: Path) -> None:
        if ".staging" not in str(src):
            raise OSError(errno.EXDEV, "cross-device link")
        real(src, dest)

    monkeypatch.setattr(fs_ops, "_commit_no_clobber", _commit)


def _left(folder: Path) -> list[str]:
    return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())


@pytest.mark.parametrize("problem", [errno.ENOSPC, errno.EIO])
def test_02_a_copy_that_was_cut_short_never_replaces_the_original(  # noqa: ANN001
    svc, root: Path, two_drives, monkeypatch, problem: int
) -> None:
    doc = _write(root / "a.pdf", "0123456789abcdef")
    tries: list[str] = []

    def _full(_src: str, dst: str) -> None:
        tries.append(dst)
        Path(dst).write_text("012")
        raise OSError(problem, "the drive said no")

    monkeypatch.setattr(fs_ops.shutil, "copy2", _full)
    with pytest.raises(OSError, match="the drive said no"):
        fs_ops.execute_move(doc, _to("Docs/a.pdf"), batch_id="b", db=svc.db, watch_root=root)
    assert doc.read_text() == "0123456789abcdef"
    assert _left(root) == ["a.pdf"]
    assert svc.db.list_active_moves() == [] and svc.db.list_pending_moves() == []
    assert len(tries) == (1 if problem == errno.ENOSPC else 4), "a full drive is not filled again and again"


def test_02_a_copy_that_works_the_second_time_is_whole(svc, root: Path, two_drives, monkeypatch) -> None:  # noqa: ANN001
    doc = _write(root / "a.pdf", "0123456789abcdef")
    real, tries = shutil.copy2, []

    def _once(src: str, dst: str) -> None:
        tries.append(dst)
        if len(tries) == 1:
            Path(dst).write_text("012")
            raise OSError(errno.EIO, "hiccup")
        real(src, dst)

    monkeypatch.setattr(fs_ops.shutil, "copy2", _once)
    assert fs_ops.execute_move(doc, _to("Docs/a.pdf"), batch_id="b", db=svc.db, watch_root=root)
    assert _left(root) == ["Docs/a.pdf"] and (root / "Docs" / "a.pdf").read_text() == "0123456789abcdef"


def test_03_a_version_saved_during_the_copy_is_kept(svc, root: Path, two_drives, monkeypatch) -> None:  # noqa: ANN001
    doc = _write(root / "a.pdf", "version-1")
    real = shutil.copy2

    def _saved_meanwhile(src: str, dst: str) -> None:
        real(src, dst)
        Path(src).write_text("VERSION-2")  # the same length

    monkeypatch.setattr(fs_ops.shutil, "copy2", _saved_meanwhile)
    with pytest.raises(OSError):
        fs_ops.execute_move(doc, _to("Docs/a.pdf"), batch_id="b", db=svc.db, watch_root=root)
    assert _left(root) == ["a.pdf"] and doc.read_text() == "VERSION-2"
    assert svc.db.list_active_moves() == []


def test_03_a_version_saved_just_before_the_original_goes_is_kept(  # noqa: ANN001
    svc, root: Path, two_drives, monkeypatch
) -> None:
    doc = _write(root / "a.pdf", "version-1")
    real = fs_ops._remove_moved_original  # noqa: SLF001

    def _late(src: Path, copy: Path, copied) -> None:  # noqa: ANN001
        src.write_text("VERSION-2")
        real(src, copy, copied)

    monkeypatch.setattr(fs_ops, "_remove_moved_original", _late)
    with pytest.raises(OSError):
        fs_ops.execute_move(doc, _to("Docs/a.pdf"), batch_id="b", db=svc.db, watch_root=root)
    assert _left(root) == ["a.pdf"] and doc.read_text() == "VERSION-2"
    assert svc.db.list_active_moves() == [] and svc.db.list_pending_moves() == []


# ---------------------------------------------------------------- 4 and 5: tidying up after a crash


def test_04_somebody_elses_staging_folder_is_never_touched(svc, root: Path) -> None:
    mine = _write(root / ".staging" / "my website" / "index.html", "mine", age=9 * DAY)
    os.utime(mine.parent, (1, 1))
    ours = _write(root / ".staging" / "xvol-1a2b3c4d" / "half.iso", "ha", age=9 * DAY)
    os.utime(ours.parent, (1, 1))
    svc.db.record_move_intent(
        batch_id="b", filename="index.html", src_path=root / "index.html", dest_path=root / "index.html",
        reason="", matched_rule="", match_type="rule",
    )
    svc.start()
    assert mine.read_text() == "mine"
    assert not ours.parent.exists()


def test_04_a_copy_still_being_written_is_left_alone(root: Path) -> None:
    busy = _write(root / ".staging" / "xvol-1a2b3c4d" / "big.iso", "so far", age=0)
    os.utime(busy.parent, (1, 1))
    fs_ops.cleanup_orphaned_staging(root)
    assert busy.exists()


@pytest.mark.parametrize("found, stays", [("line1\n", True), ("", True), ("line1\nline2\n", True), ("ours", False)])
def test_05_recovery_only_removes_the_copy_the_app_made(tmp_path: Path, found: str, stays: bool) -> None:
    db = StateDB(tmp_path / "state.db")
    src, dest = _write(tmp_path / "log.txt", "line1\nline2\n"), tmp_path / "Docs" / "log.txt"
    if found == "ours":
        dest.parent.mkdir()
        shutil.copy2(src, dest)
    else:
        _write(dest, found, age=60)
    db.record_move_intent(
        batch_id="b", filename="log.txt", src_path=src, dest_path=dest, reason="", matched_rule="", match_type="rule"
    )
    db.reconcile_incomplete_moves()
    assert dest.exists() is stays
    assert src.read_text() == "line1\nline2\n"


# ---------------------------------------------------------------- 6: the old duplicates folder


def test_06_undo_never_gives_back_another_file(root: Path, tmp_path: Path) -> None:
    db = StateDB(tmp_path / "state.db")
    stays = _write(root / "_Duplicates" / "a.pdf", "mine")
    goes = _write(root / "_Duplicates" / "b.pdf", "also mine")
    _write(root / "Duplicates" / "a.pdf", "a different file")
    for batch, dest in (("a", stays), ("b", goes)):
        db.record_move(
            batch_id=batch, filename=dest.name, src_path=root / dest.name, dest_path=dest,
            reason="", matched_rule="", match_type="duplicate", is_duplicate=True,
        )
    assert fs_ops.migrate_duplicates_folder(root, db) == 1
    fs_ops.undo_batch(db, "a")
    fs_ops.undo_batch(db, "b")
    assert (root / "a.pdf").read_text() == "mine" and (root / "b.pdf").read_text() == "also mine"
    assert (root / "Duplicates" / "a.pdf").read_text() == "a different file"


def test_06_a_file_that_arrives_at_that_moment_is_kept(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write(root / "_Duplicates" / "a.pdf", "old")
    new = root / "Duplicates" / "a.pdf"
    new.parent.mkdir()
    real = fs_ops._commit_no_clobber  # noqa: SLF001

    def _race(src: Path, dest: Path) -> None:
        _write(new, "arrived meanwhile")
        real(src, dest)

    monkeypatch.setattr(fs_ops, "_commit_no_clobber", _race)
    assert fs_ops.migrate_duplicates_folder(root) == 0
    assert new.read_text() == "arrived meanwhile" and (root / "_Duplicates" / "a.pdf").read_text() == "old"


# ---------------------------------------------------------------- 7: setup and uninstall


@pytest.fixture(scope="module")
def tiny_setup(tmp_path_factory: pytest.TempPathFactory) -> Path:
    if sys.platform != "win32":
        pytest.skip("Windows installer")
    sys.path.insert(0, str(ROOT))
    try:
        import installer_builder as builder
    finally:
        sys.path.remove(str(ROOT))
    if builder.find_csc_compiler() is None:
        pytest.skip("csc.exe (.NET Framework compiler) not available")
    work = tmp_path_factory.mktemp("tiny_setup")
    payload = work / "payload"
    _write(payload / "DownloadSorter.exe", "app")
    _write(payload / "README.md", "ours")
    _write(payload / "_internal" / "lib.dll", "lib")
    shutil.copy2(ROOT / "uninstall.ps1", payload / "uninstall.ps1")
    return builder.build_csharp_installer(work / "Tiny.exe", payload, version="5.0.0")


def _install(setup: Path, target: Path) -> None:
    subprocess.run(
        [str(setup), "--silent", "--no-shortcuts", "--no-registry", f"/D={target}"], check=True, timeout=120
    )


@pytest.mark.windows_only("runs the real setup program")
def test_07_setup_never_fills_a_folder_of_the_persons_own(tiny_setup: Path, tmp_path: Path) -> None:
    mine = tmp_path / "My tools"
    _write(mine / "README.md", "mine")
    _write(mine / "_internal" / "other.dll", "another program's")
    _install(tiny_setup, mine)
    assert (mine / "README.md").read_text() == "mine"
    assert (mine / "_internal" / "other.dll").exists()
    assert (mine / "DownloadSorter" / "DownloadSorter.exe").exists()


@pytest.mark.windows_only("runs the real setup program")
def test_07_an_update_removes_only_what_the_last_setup_listed(tiny_setup: Path, tmp_path: Path) -> None:
    app = tmp_path / "Portable"
    _write(app / "DownloadSorter.exe", "old")
    theirs = _write(app / "_internal" / "theirs.txt")
    _install(tiny_setup, app)
    assert theirs.exists(), "a version before 5.0 kept no list, and this is not the standard folder"
    old = _write(app / "_internal" / "gone" / "old.dll")
    outside = _write(tmp_path / "outside.txt")
    names = app / "installed-files.txt"
    names.write_text(names.read_text(encoding="utf-8") + "_internal\\gone\\old.dll\n..\\outside.txt\n", encoding="utf-8")
    _install(tiny_setup, app)
    assert not old.parent.exists() and theirs.exists() and outside.exists()


@pytest.mark.windows_only("runs the real uninstall script")
def test_07_uninstall_leaves_everything_that_is_not_ours(tiny_setup: Path, tmp_path: Path) -> None:
    app = tmp_path / "Portable"
    _write(app / "DownloadSorter.exe", "old")
    notes = _write(app / "my notes" / "todo.txt")
    _install(tiny_setup, app)
    # The part that removes the program files, without the parts that would touch the
    # app installed on this PC (its processes, startup entry, shortcuts and registry key).
    text = (app / "uninstall.ps1").read_text(encoding="utf-8")
    start = text.index("    # Only the files the setup put here are removed")
    end = text.index("    Start-Process -FilePath \"powershell.exe\" -ArgumentList $psArgs", start)
    part = tmp_path / "part.ps1"
    part.write_text(
        f"$root = '{app}'\n" + text[start:end] + "\n& $worker -Todo $todo\n", encoding="utf-8"
    )
    subprocess.run(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(part)], check=True, timeout=120
    )
    assert _left(app) == ["my notes/todo.txt"] and notes.exists()


def test_07_uninstall_never_clears_a_whole_folder() -> None:
    text = (ROOT / "uninstall.ps1").read_text(encoding="utf-8")
    assert "rmdir /s" not in text
    assert text.count("-Recurse") == 2, "only the settings folder (when asked) and the registry entry"
