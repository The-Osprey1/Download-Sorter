"""Fixes for the outside audit of 5.0.0 (Dec 2026). The numbers are the audit's.

Each test makes the problem the auditor described happen and checks that no file of the
person's is lost, changed or moved behind their back.
"""

from __future__ import annotations

import errno
import gzip
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

import pytest

from download_sorter import adobe_projects as ap
from download_sorter import chrome_bridge, fs_ops, update_check
from download_sorter import folder_designer as fd
from download_sorter import quick_switcher as qs
from download_sorter.claude_requests import build_move_request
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


def test_01_two_files_with_one_name_never_touch_each_other(root: Path, app_paths: AppPaths, hard_links) -> None:  # noqa: ANN001
    school, work = _write(root / "School" / "report.pdf", "school"), _write(root / "Work" / "report.pdf", "work")
    _stage, staged = qs.stage_batch([school, work], app_paths.data_dir)
    assert school.read_text() == "school" and work.read_text() == "work"
    assert [p.name for p in staged] == ["report.pdf", "report (2).pdf"]
    assert [p.read_text() for p in staged] == ["school", "work"]


def test_01_every_pick_uses_a_new_folder(root: Path, app_paths: AppPaths, hard_links) -> None:  # noqa: ANN001
    a, b = _write(root / "A" / "x.txt", "a"), _write(root / "B" / "x.txt", "b")
    first, _ = qs.stage_batch([a], app_paths.data_dir)
    second, staged = qs.stage_batch([b], app_paths.data_dir)
    assert first != second and staged[0].read_text() == "b"
    assert a.read_text() == "a"


def test_01_a_copy_never_lands_on_an_existing_file(tmp_path: Path) -> None:
    mine, other = _write(tmp_path / "mine.txt", "mine"), _write(tmp_path / "other.txt", "other")
    with pytest.raises(FileExistsError):
        qs._copy_to_new(other, mine)  # noqa: SLF001
    assert mine.read_text() == "mine"


def test_01_work_saved_in_the_hidden_folder_is_never_cleared_out(root: Path, app_paths: AppPaths, hard_links) -> None:  # noqa: ANN001
    """Programs remember the last folder they opened from, and save there."""
    a, b = _write(root / "A" / "a.docx", "a"), _write(root / "B" / "b.docx", "b")
    stage, staged = qs.stage_batch([a, b], app_paths.data_dir)
    saved = _write(stage / "new letter.docx", "written today")
    # Word saves by writing a new file and giving it the old one's name.
    staged[1].unlink()
    _write(staged[1], "b, edited")
    then = time.time() - 2 * DAY
    os.utime(stage, (then, then))

    assert not qs.clear_old_stages(qs.stage_root(app_paths.data_dir))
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
    removes = [ln.strip() for ln in text.splitlines() if "Remove-Item" in ln and "-Recurse" in ln]
    assert len(removes) == 3, "only the settings folder (when asked, whole or in part) and the registry entry"


@pytest.mark.windows_only("runs the real uninstall script")
@pytest.mark.parametrize("saved", ["", "a drawing", "kept copies"])
def test_uninstall_keeps_work_saved_among_the_picked_files(tmp_path: Path, saved: str) -> None:
    """Deleting settings and history was agreed to; a drawing saved there, or the second copies put aside, was not."""
    data = tmp_path / "download-sorter-v3"
    a, b = _write(tmp_path / "A" / "a.stl", "a"), _write(tmp_path / "B" / "b.stl", "b")
    _write(data / "config.json", "{}")
    stage, _ = qs.stage_batch([a, b], data)
    mine = {"a drawing": stage / "drawing.3mf", "kept copies": data / "Kept copies" / "twins-1" / "c.txt"}.get(saved)
    if mine:
        _write(mine, "saved there")
    text = (ROOT / "uninstall.ps1").read_text(encoding="utf-8")
    start = text.index("        $picked = Join-Path $appDataDir")
    end = text.index('        Write-Host "[OK] Settings and history deleted."', start)
    part = tmp_path / "part.ps1"
    part.write_text(f"$appDataDir = '{data}'\n" + text[start:end], encoding="utf-8")
    subprocess.run(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(part)], check=True, timeout=120
    )
    assert a.read_text() == "a" and b.read_text() == "b" and not (data / "config.json").exists()
    assert data.exists() is bool(mine)
    if mine:
        assert mine.read_text() == "saved there"
        assert [p.name for p in data.iterdir()] == [mine.relative_to(data).parts[0]]


# ------------------------------------------------- 8, 9, 10: files Adobe projects use


def _project(path: Path, *used: Path, age: float = 3600.0) -> Path:
    media = "".join(f"<Media><ActualMediaFilePath>{u}</ActualMediaFilePath></Media>" for u in used)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(gzip.compress(f"<PremiereData>{media}</PremiereData>".encode()))
    then = time.time() - age
    os.utime(path, (then, then))
    return path


@pytest.mark.parametrize("how", ["automatic", "tidy", "plan", "refile folders"])
def test_08_a_project_made_a_moment_ago_counts(svc, root: Path, how: str) -> None:
    clip = _write(root / "clip.mp4")
    _project(root / "Old edit" / "Old.prproj")  # this person works with Premiere Pro
    svc.refresh_project_uses()
    plan = svc.plan_fill("Videos")
    assert len(plan.moves) == 1
    shift = svc.preview_architecture_shift(svc.config)
    _project(root / "New edit" / "New.prproj", clip, age=1)

    if how == "automatic":
        svc.scan_top_level_now(automatic=True)
    elif how == "tidy":
        svc.tidy_planned({str(clip): "Videos"})
    elif how == "plan":
        assert "New" in svc.execute_move_plan(plan)["skipped"][0]["why"]
    else:
        svc.apply_architecture_and_shift(svc.config, precomputed_plan=shift)
    assert clip.is_file()


def test_08_the_apps_settings_folder_is_enough_to_look_every_time(svc, root: Path, tmp_path: Path, monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.setattr(ap, "_roaming", lambda: tmp_path / "roaming")
    assert not svc.adobe.in_use()
    (tmp_path / "roaming" / "Adobe" / "After Effects").mkdir(parents=True)
    assert svc.adobe.in_use()


@pytest.mark.parametrize("answer", [True, False])
def test_08_a_folder_edit_looks_again_before_it_moves(app_paths: AppPaths, root: Path, v3_qapp, monkeypatch, answer: bool) -> None:  # noqa: ANN001
    from download_sorter.ui.main_window import MainWindow

    cfg = Config.new_install()
    cfg.tutorial_completed = True
    save_config(cfg, app_paths)
    clip = _write(root / "Videos" / "clip.mp4")
    _project(root / "Old edit" / "Old.prproj")
    service = SorterService(app_paths)
    win = MainWindow(service)
    try:
        service.refresh_project_uses()
        _project(root / "New edit" / "New.prproj", clip, age=1)
        asked: list[str] = []
        monkeypatch.setattr(win.folders_tab, "confirm", lambda _t, text: asked.append(text) or answer)
        assert win.folders_tab.apply(lambda c: fd.rename_folder(c, "Videos", "Clips"))
        for _ in range(100):
            v3_qapp.processEvents()
            if asked and (clip.exists() is not answer) and not win._action_running:
                break
            time.sleep(0.02)
        for _ in range(10):
            v3_qapp.processEvents()
        names = {n.name for n in fd.working_architecture(service.config).nodes}
        assert len(asked) == 1 and "New" in asked[0]
        assert clip.is_file() is not answer
        assert (root / "Clips" / "clip.mp4").is_file() is answer
        assert ("Clips" in names) is answer and ("Videos" in names) is not answer
    finally:
        win.close()
        service.stop(timeout=1.0)


def test_09_a_half_saved_project_frees_nothing(svc, root: Path) -> None:
    one, two = _write(root / "one.mp4"), _write(root / "two.mp4")
    project = _project(root / "Edit" / "Wedding.prproj", one, two)
    svc.refresh_project_uses()

    _project(project, age=1)  # nothing in it: the save has only started
    svc.refresh_project_uses()
    assert svc.project_using(one) and svc.project_using(two)

    _project(project, two, age=1)  # part of it
    svc.refresh_project_uses()
    assert svc.project_using(one) and svc.project_using(two)

    _project(project, two, age=120)  # saved a while ago, and one.mp4 really is gone from it
    svc.refresh_project_uses()
    assert not svc.project_using(one) and svc.project_using(two)


def test_09_an_empty_or_cut_short_project_gets_a_day(svc, root: Path) -> None:
    clip = _write(root / "clip.mp4")
    project = _project(root / "Edit" / "Wedding.prproj", clip)
    comp = root / "Edit" / "Titles.aep"
    logo = _write(root / "logo.png")
    body = b"Egg!" + b'{"fullpath":"' + str(logo).encode() + b'"}\x00'
    comp.write_bytes(b"RIFX" + len(body).to_bytes(4, "big") + body)
    os.utime(comp, (time.time() - 3600,) * 2)
    svc.refresh_project_uses()
    assert svc.project_using(logo) and svc.project_using(clip)

    comp.write_bytes(b"RIFX" + len(body).to_bytes(4, "big") + b"Egg!")
    os.utime(comp, (time.time() - 1800,) * 2)
    _project(project, age=1800)
    svc.refresh_project_uses()
    assert svc.project_using(logo) and svc.project_using(clip)

    for path in (project, comp):
        os.utime(path, (time.time() - 2 * DAY,) * 2)
    svc.refresh_project_uses()
    assert not svc.project_using(logo) and not svc.project_using(clip)


def test_10_chrome_asks_before_moving_a_file_a_project_uses(app_paths: AppPaths, svc, root: Path) -> None:
    clip = _write(root / "Videos" / "clip.mp4")
    project = _project(root / "Edit" / "Wedding.prproj", clip)
    ask = {"full_path": str(clip), "new_folder": "Images"}

    res = chrome_bridge.reroute_chrome_file(ask, app_paths, try_ipc=False)
    assert res["ok"] is False and res["needs_confirm"] is True and "Wedding" in res["error"]
    assert clip.is_file()
    assert not (app_paths.data_dir / "adobe_projects.json").exists(), "only the app writes what it remembers"

    project.with_suffix(".prlock").write_text("")
    res = chrome_bridge.reroute_chrome_file(
        {"full_path": str(project), "new_folder": "Images", "confirmed": True}, app_paths, try_ipc=False
    )
    assert not res["ok"] and not res.get("needs_confirm") and project.is_file()

    assert chrome_bridge.reroute_chrome_file({**ask, "confirmed": True}, app_paths, try_ipc=False)["ok"]
    assert (root / "Images" / "clip.mp4").is_file()


# ------------------------------------------------- 11, 12: requests from Claude


def _claude_window(app_paths: AppPaths):  # noqa: ANN202
    from download_sorter.ui.claude_bridge import ClaudeBridge
    from download_sorter.ui.main_window import MainWindow

    cfg = Config.new_install()
    cfg.tutorial_completed = True
    cfg.claude_connection_enabled = True
    save_config(cfg, app_paths)
    service = SorterService(app_paths)
    win = MainWindow(service)
    win.claude_bridge = ClaudeBridge(win)
    return service, win, win.claude_bridge


def test_11_approving_later_keeps_what_changed_meanwhile(app_paths: AppPaths, v3_qapp) -> None:  # noqa: ANN001
    service, win, bridge = _claude_window(app_paths)
    try:
        ask = {"kind": "folders", "changes": [{"action": "set_folder", "path": "Documents", "add_words": ["lamp"]}]}
        first = bridge.submit(ask)["request_id"]
        service.set_paused(True)
        own = fd.add_folder(service.config, "Mine")
        service.update_config(own.config)
        bridge._approved(first)
        assert service.config.paused is True
        arch = fd.working_architecture(service.config)
        assert fd.find_node(arch, "Mine") is not None
        assert "lamp" in fd.folder_cues(service.config, "Documents", arch).keywords

        second = bridge.submit({"kind": "folders", "changes": [{"action": "rename_folder", "path": "Mine", "new_name": "Ours"}]})
        service.update_config(fd.remove_folder(service.config, "Mine").config)
        before = service.config.to_dict()
        bridge._approved(second["request_id"])
        assert bridge.status(second["request_id"])["status"] == "failed"
        assert service.config.to_dict() == before
    finally:
        win.close()
        service.stop(timeout=1.0)


def test_11_undo_of_a_folder_edit_leaves_sorting_paused(app_paths: AppPaths, v3_qapp) -> None:  # noqa: ANN001
    service, win, _bridge = _claude_window(app_paths)
    try:
        assert win.folders_tab.apply(lambda c: fd.set_cues(c, "Documents", fd.FolderCues([".pdf"], ["lamp"], [])))
        for _ in range(20):
            v3_qapp.processEvents()  # the edit's look at the disk finishes
        service.set_paused(True)
        win.folders_tab.last_undo()
        assert "lamp" not in fd.folder_cues(service.config, "Documents", fd.working_architecture(service.config)).keywords
        assert service.config.paused is True
    finally:
        win.close()
        service.stop(timeout=1.0)


def test_12_the_card_names_every_file(svc, root: Path) -> None:
    (root / "Docs").mkdir()
    names = [f"file {n}.pdf" for n in range(9)]
    for name in names:
        _write(root / name)
    _write(root / "Old" / "file 0.pdf", "other")
    moves = [{"file": n, "to": "Docs", "why": f"reason {i}"} for i, n in enumerate(names)]
    req = build_move_request(svc, "r", {"moves": [*moves, {"file": "Old/file 0.pdf", "to": "Docs"}]})
    assert req.plan is not None and len(req.plan.moves) == 10
    lines = req.lines[0].detail.split("\n")
    assert lines == [*(f"file {n}.pdf: reason {n}" for n in range(9)), "file 0.pdf (from Old)"]


# ------------------------------------------------- 13, 14, 16, 17


def test_13_a_slow_app_is_not_the_same_as_no_app(v3_qapp) -> None:  # noqa: ANN001
    from PySide6.QtNetwork import QLocalServer

    from download_sorter.ipc import send_ipc_command

    name = f"audit13-{os.getpid()}"
    silent = {"ok": False, "working": True}
    assert send_ipc_command("undo", server_name=name, timeout_ms=100, if_silent=silent) is None
    server = QLocalServer()
    assert server.listen(name)
    try:
        assert send_ipc_command("undo", server_name=name, timeout_ms=100, reply_timeout_ms=100, if_silent=silent) == silent
        assert send_ipc_command("undo", server_name=name, timeout_ms=100, reply_timeout_ms=100) is None
    finally:
        server.close()


def test_13_nothing_is_done_twice_when_the_app_is_slow(app_paths: AppPaths, svc, root: Path, monkeypatch) -> None:  # noqa: ANN001
    from download_sorter import cli

    for name in ("a", "b"):
        fs_ops.execute_move(_write(root / f"{name}.txt", name), _to(f"Docs/{name}.txt"), batch_id=name, db=svc.db, watch_root=root)
        time.sleep(0.02)

    def slow(cmd: str, *_a, if_silent=None, **_k):  # noqa: ANN001, ANN002, ANN003, ANN202
        if cmd == "undo":
            svc.undo_last_batch()  # the app did it; its answer came too late
        return if_silent

    monkeypatch.setattr(chrome_bridge, "send_ipc_command", slow)
    res = chrome_bridge.undo_last_from_chrome(app_paths)
    assert res["ok"] is False and res["working"] is True
    assert [p.name for p in root.glob("*.txt")] == ["b.txt"]

    loose = _write(root / "loose.pdf")
    assert chrome_bridge.sort_now_from_chrome(app_paths)["working"] is True
    assert loose.is_file()

    done = _write(root / "Docs" / "c.txt")
    assert chrome_bridge.record_chrome_completed({"full_path": str(done)}, app_paths)["ok"] is True
    assert not [m for m in svc.db.list_active_moves() if m["filename"] == "c.txt"], "the app records it"

    monkeypatch.setattr(cli, "send_ipc_command", lambda *_a, if_silent=None, **_k: if_silent)
    with pytest.raises(SystemExit) as stop:
        cli._ask_running_app("undo")
    assert stop.value.code == 0


def test_14_a_kept_duplicate_can_still_be_undone(svc, root: Path) -> None:
    first = _write(root / "Docs" / "x.pdf", "same")
    rec = fs_ops.execute_move(_write(root / "x.pdf", "same"), _to("Docs/x.pdf"), batch_id="d", db=svc.db, watch_root=root)
    assert rec is not None and rec["is_duplicate"]
    kept = Path(svc.keep_both_duplicate(rec["dest_path"], first)["final_path"])
    assert kept.is_file() and first.is_file()
    assert svc.undo_last_batch()["restored"] == 1
    assert (root / "x.pdf").is_file() and first.is_file() and not kept.exists()


@pytest.mark.windows_only("uses the Windows clipboard")
def test_16_a_refused_clipboard_is_not_called_copied(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = _write(root / "a.txt")
    freed: list[int] = []

    class _Call:
        def __init__(self, real, answer=None) -> None:  # noqa: ANN001
            self.real, self.answer = real, answer

        def __call__(self, *args):  # noqa: ANN002, ANN204
            return self.answer(*args) if self.answer else self.real(*args)

    class _Lib:
        def __init__(self, real, **answers) -> None:  # noqa: ANN001, ANN003
            self.calls = {name: _Call(None, fn) for name, fn in answers.items()}
            self.real = real

        def __getattr__(self, name: str):  # noqa: ANN204
            return self.calls.get(name) or getattr(self.real, name)

    class _Dll:
        user32 = _Lib(
            qs.ctypes.windll.user32,
            OpenClipboard=lambda *_a: 1, EmptyClipboard=lambda *_a: 1, CloseClipboard=lambda *_a: 1,
            SetClipboardData=lambda *_a: 0,
        )
        kernel32 = _Lib(qs.ctypes.windll.kernel32, GlobalFree=lambda handle: freed.append(handle))

    monkeypatch.setattr(qs.ctypes, "windll", _Dll)
    assert qs.copy_files_to_clipboard([path]) is False
    assert len(freed) == 2


def test_17_a_failed_check_never_says_latest_version(tmp_path: Path, app_paths: AppPaths, v3_qapp, monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.delenv(update_check.DISABLE_ENV, raising=False)
    with pytest.raises(update_check.CheckFailed):
        update_check.check(tmp_path, force=True, fetch=lambda: None, say_when_it_fails=True)
    newer = {"version": "v99.0.0", "url": update_check.RELEASES_PAGE}
    assert update_check.check(tmp_path, force=True, fetch=lambda: newer) == newer
    assert update_check.check(tmp_path, force=True, fetch=lambda: None, say_when_it_fails=True) == newer

    service, win, _bridge = _claude_window(app_paths)
    try:
        monkeypatch.setattr(update_check, "fetch_latest", lambda *_a, **_k: None)
        win.settings.btn_check_updates.click()
        for _ in range(100):
            v3_qapp.processEvents()
            if win.settings.btn_check_updates.isEnabled():
                break
            time.sleep(0.02)
        assert "Could not check for a new version" in win.banner._text.text()
    finally:
        win.close()
        service.stop(timeout=1.0)
