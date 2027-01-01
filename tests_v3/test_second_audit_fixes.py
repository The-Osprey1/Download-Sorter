"""Fixes for the second audit of 5.0.0 (Jan 2027). The numbers are that report's.

As in ``test_outside_audit_fixes.py``, each test makes the reported problem happen and checks
that the app does what it promises.
"""

from __future__ import annotations

import copy
import errno
import json
import os
from pathlib import Path
import time

from PySide6.QtCore import Qt, QThreadPool
from PySide6.QtWidgets import QDialog
import pytest

from download_sorter import adobe_projects, checkup, claude_connection, fixes, fs_ops, ipc, settings_merge, twin_folders
from download_sorter import folder_designer as fd
from download_sorter import quick_switcher as qs
from download_sorter.claude_requests import build_move_request
from download_sorter.config import Config, save_config
from download_sorter.db import StateDB
from download_sorter.other_places import OtherPlace, ReadyItem
from download_sorter.paths import AppPaths
from download_sorter.router import FileCandidate, evaluate
from download_sorter.service import SorterService
from tests_v3.test_outside_audit_fixes import _claude_window, _project, _to, _write

DAY = 86400.0


@pytest.fixture
def root(app_paths: AppPaths) -> Path:
    return app_paths.downloads_dir


@pytest.fixture
def svc(app_paths: AppPaths):  # noqa: ANN201
    cfg = Config.new_install()
    cfg.settle_seconds = 0.0
    cfg.tutorial_completed = True
    save_config(cfg, app_paths)
    service = SorterService(app_paths)
    yield service
    service.stop(timeout=1.0)


def _move(svc, root: Path, src: Path, rel: str, batch: str, dest_root: Path | None = None):  # noqa: ANN001, ANN202
    return fs_ops.execute_move(src, _to(rel), batch_id=batch, db=svc.db, watch_root=root, dest_root=dest_root)


def _goes(cfg: Config, name: str) -> str:
    return evaluate(FileCandidate(filename=name), cfg).relative_dest.as_posix()


class _Window:
    """The real window over a temporary Downloads, with what it says kept in ``said``."""

    def __init__(self, app_paths: AppPaths, qapp, monkeypatch: pytest.MonkeyPatch, cfg: Config | None = None) -> None:  # noqa: ANN001
        from download_sorter.ui.main_window import MainWindow

        cfg = cfg or Config.new_install()
        cfg.tutorial_completed = True
        cfg.settle_seconds = 0.0
        save_config(cfg, app_paths)
        monkeypatch.setattr(MainWindow, "confirm_move_plan", lambda _self, _plan, _title: True)
        self.app, self.service = qapp, SorterService(app_paths)
        self.open()

    def open(self) -> None:
        from download_sorter.ui.main_window import MainWindow

        self.win = MainWindow(self.service)
        self.win._first_run_prompted = True
        self.win._repairs_started = True
        self.win.ask_to_remember_fix = lambda *_a: None
        self.tab = self.win.folders_tab
        self.said: list[str] = []
        show = self.win.banner.show_message
        self.win.banner.show_message = lambda text, *a, **k: (self.said.append(text), show(text, *a, **k))[1]
        self.settle()

    def settle(self, limit: float = 15.0) -> None:
        """Wait until the window has nothing left to do."""
        quiet, end = 0, time.time() + limit
        while quiet < 15 and time.time() < end:
            self.app.processEvents()
            time.sleep(0.005)
            busy = (
                self.win._action_running
                or self.win._refresh_running
                or self.tab._scan_running
                or QThreadPool.globalInstance().activeThreadCount()
            )
            quiet = 0 if busy else quiet + 1

    def edit(self, change) -> str:  # noqa: ANN001
        """Make a folder edit and return the id its Undo uses."""
        self.tab.apply(change)
        self.settle()
        return list(self.tab._ops)[-1]

    def close(self) -> None:
        self.settle()
        self.win.close()
        self.service.stop(timeout=1.0)


@pytest.fixture
def window(app_paths: AppPaths, v3_qapp, monkeypatch: pytest.MonkeyPatch):  # noqa: ANN001, ANN201
    opened: list[_Window] = []

    def make(cfg: Config | None = None) -> _Window:
        opened.append(_Window(app_paths, v3_qapp, monkeypatch, cfg))
        return opened[-1]

    yield make
    for win in opened:
        win.close()


# 1. Power cut at the end of a move to another drive ------------------------------------------


@pytest.fixture
def lost_rename(svc, root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):  # noqa: ANN001, ANN201
    """The original's removal reached the disk, the copy's rename out of ``.staging`` did not."""
    library = tmp_path / "D" / "Library"
    library.mkdir(parents=True)
    src = _write(root / "wedding.mov", "the only wedding video")
    real = fs_ops._commit_no_clobber
    staged: list[Path] = []

    def commit(a: Path, b: Path) -> None:
        if ".staging" not in str(a):
            raise OSError(errno.EXDEV, "another drive")
        staged.append(Path(a))
        real(a, b)

    def power_cut(*_a, **_k) -> None:  # noqa: ANN002, ANN003
        raise KeyboardInterrupt

    with monkeypatch.context() as m:
        m.setattr(fs_ops, "_commit_no_clobber", commit)
        m.setattr(StateDB, "complete_move_intent", power_cut)
        with pytest.raises(KeyboardInterrupt):
            _move(svc, root, src, "wedding.mov", "b-1", library)
    assert not src.exists()
    staged[0].parent.mkdir(parents=True, exist_ok=True)
    os.rename(library / "wedding.mov", staged[0])
    return library, staged[0]


def test_01_the_only_copy_is_put_in_place_at_the_next_start(svc, lost_rename) -> None:  # noqa: ANN001
    library, _ = lost_rename
    svc.db.reconcile_incomplete_moves()
    assert (library / "wedding.mov").read_text(encoding="utf-8") == "the only wedding video"
    assert svc.db.get_batch_moves("b-1")  # and Undo knows it


def test_01_clearing_old_copies_never_removes_the_only_one(svc, lost_rename) -> None:  # noqa: ANN001
    library, staged = lost_rename
    old = time.time() - DAY
    os.utime(staged.parent, (old, old))
    fs_ops.cleanup_orphaned_staging(library, db=svc.db)
    assert (library / "wedding.mov").exists() or staged.exists()


# 2 to 4. Files and projects Adobe needs ------------------------------------------------------


def test_02_move_to_asks_about_a_project_saved_a_moment_ago(app_paths: AppPaths, root: Path, svc) -> None:  # noqa: ANN001
    clip = _write(root / "Videos" / "clip.mp4")
    _project(root / "Old edit" / "Old.prproj")
    svc.refresh_project_uses(max_age=0)
    _project(root / "New edit" / "New.prproj", clip, age=120)
    first = svc.refile([clip], "Images")
    assert clip.exists() and first["moved_count"] == 0 and len(first["uses"]) == 1
    agreed = svc.refile([clip], "Images", uses_agreed=[u.project for u in first["uses"]])
    assert agreed["moved_count"] == 1


def test_03_a_project_that_is_open_is_never_moved_on(svc, root: Path, tmp_path: Path) -> None:  # noqa: ANN001
    library = tmp_path / "Library"
    library.mkdir()
    project = _project(root / "Videos" / "wedding.prproj")
    _write(root / "Videos" / "wedding.prlock", "")
    cfg = svc.config
    cfg.other_places = [OtherPlace(path=str(library), name="Library", from_folder="Videos", when="now")]
    svc.update_config(cfg)
    svc.move_on_to_places(svc.find_ready_to_move_on())
    assert project.exists()


def test_03_claude_cannot_move_a_project_that_is_open(svc, root: Path) -> None:  # noqa: ANN001
    (root / "Docs").mkdir()
    project = _project(root / "W.prproj", root / "a.mp4")
    _write(root / "W.prlock", "")
    svc.execute_move_plan(build_move_request(svc, "r", {"moves": [{"file": "W.prproj", "to": "Docs"}]}).plan)
    assert project.exists()


def test_04_undo_asks_before_it_moves_a_clip_a_project_uses(svc, root: Path) -> None:  # noqa: ANN001
    clip = _write(root / "clip.mp4")
    res = svc.scan_top_level_now()
    now = Path(res["moved"][0]["dest_path"])
    _project(root / "Edit" / "W.prproj", now)
    svc.refresh_project_uses(max_age=0)
    refused = svc.undo_last_batch()
    assert now.exists() and not clip.exists()
    assert refused["ok"] is False and "W" in refused["error"]


def _after_effects(path: Path, used: Path, *, folder: bool = False, tail: bytes = b"", age: float = 3600.0) -> Path:
    told = json.dumps({"fullpath": str(used), "platform": 1, "target_is_folder": folder}, ensure_ascii=False)
    body = b"Egg!" + told.encode() + b"\x00" + tail
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"RIFX" + len(body).to_bytes(4, "big") + body)
    then = time.time() - age
    os.utime(path, (then, then))
    return path


@pytest.mark.parametrize("app", ["After Effects", "Premiere Pro"])
def test_numbered_pictures_a_project_uses_all_stay(svc, root: Path, app: str) -> None:  # noqa: ANN001
    """After Effects names only their folder, Premiere Pro only the first one."""
    frames = [_write(root / f"shot_{i:03}.png", str(i)) for i in range(5)]
    if app == "After Effects":
        _after_effects(root / "Comps" / "Titles.aep", root, folder=True)
    else:
        _project(root / "Edit" / "W.prproj", frames[0])
    photo = _write(root / "holiday.png")
    svc.scan_top_level_now()
    assert all(f.exists() for f in frames) and not photo.exists()


def test_a_project_cut_short_frees_nothing(svc, root: Path) -> None:  # noqa: ANN001
    a, b, c = (_write(root / f"{n}.mp4", n) for n in "abc")
    xml, binary = root / "Edit" / "T.aepx", root / "Edit" / "T.aep"
    tag = '<fileReference fullpath="{}"/>'
    whole = f'<?xml version="1.0"?><AfterEffectsProject>{tag.format(a)}{tag.format(b)}</AfterEffectsProject>'
    _write(xml, whole)
    named_last = b'{"fullpath":"' + str(c).encode() + b'"}\x00'
    _after_effects(binary, a, tail=named_last)
    svc.refresh_project_uses(max_age=0)
    assert svc.project_using(b) and svc.project_using(c)
    _write(xml, whole[: whole.index(str(b)) - 5], age=300)  # the power went while it was saving
    _after_effects(binary, a, tail=b"\0" * max(len(named_last), 64), age=300)
    svc.refresh_project_uses(max_age=0)
    assert svc.project_using(b) and svc.project_using(c)


@pytest.mark.parametrize("name", ["clip id=5&region=us.mp4", "Cut&Paste&copy 2.mp4", "Q&A.mp4"])
def test_names_with_an_ampersand_are_read_as_they_are(svc, root: Path, name: str) -> None:  # noqa: ANN001
    clip = _write(root / name)
    _after_effects(root / "Comps" / "T.aep", clip)
    svc.scan_top_level_now()
    assert clip.exists()


def test_a_new_project_counts_however_many_there_are(svc, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: ANN001
    monkeypatch.setattr(adobe_projects, "_MAX_PROJECTS", 5)
    for i in range(5):
        _project(root / "Work" / f"P{i}.prproj", age=DAY)
    svc.refresh_project_uses(max_age=0)
    clip = _write(root / "clip.mp4")
    _project(root / "New.prproj", clip)
    svc.refresh_project_uses(max_age=0)
    svc.scan_top_level_now()
    assert clip.exists()


# 6, 8, 9 and 13. Undo of folder edits --------------------------------------------------------


def test_06_undoing_an_older_edit_keeps_everything_since(window, root: Path) -> None:  # noqa: ANN001
    _write(root / "Images" / "a.jpg")
    w = window()
    first = w.edit(lambda c: fd.add_folder(c, "Receipts", "", fd.FolderCues(keywords=["receipt"])))
    w.edit(lambda c: fd.rename_folder(c, "Images", "Photos"))
    w.edit(lambda c: fd.add_project(c, "Lamp", ["lamp"]))
    w.tab.undo_operation(first)
    w.settle()
    cfg = w.service.config
    assert _goes(cfg, "x.jpg").startswith("Photos") and (root / "Photos" / "a.jpg").exists()
    assert [p.name for p in cfg.projects] == ["Lamp"]
    assert "Receipts" not in _goes(cfg, "receipt.pdf")


def test_06_an_edit_others_build_on_is_not_undone(window) -> None:  # noqa: ANN001
    w = window()
    first = w.edit(lambda c: fd.add_folder(c, "Receipts"))
    w.edit(lambda c: fd.add_folder(c, "Shops", "Receipts"))
    before = copy.deepcopy(w.service.config)
    w.tab.undo_operation(first)
    w.settle()
    assert w.service.config == before and not w.tab._ops[first].undone


def test_08_ctrl_z_takes_back_the_settings_with_the_folder(window, root: Path) -> None:  # noqa: ANN001
    _write(root / "Images" / "a.jpg")
    w = window()
    w.edit(lambda c: fd.rename_folder(c, "Images", "Photos"))
    w.win._on_undo_last()
    w.settle()
    assert (root / "Images" / "a.jpg").exists()
    assert _goes(w.service.config, "x.jpg").startswith("Images")


def test_08_an_edit_can_be_undone_after_a_restart(window, root: Path) -> None:  # noqa: ANN001
    _write(root / "Images" / "a.jpg")
    w = window()
    w.edit(lambda c: fd.rename_folder(c, "Images", "Photos"))
    w.win.close()
    w.open()
    w.win._on_undo_change(w.win.recent_changes._changes[0])
    w.settle()
    assert (root / "Images" / "a.jpg").exists()
    assert _goes(w.service.config, "x.jpg").startswith("Images")


def test_08_the_command_line_leaves_a_folder_edit_to_the_window(window, root: Path) -> None:  # noqa: ANN001
    _write(root / "Images" / "a.jpg")
    w = window()
    w.edit(lambda c: fd.rename_folder(c, "Images", "Photos"))
    res = w.service.undo_last_batch()
    assert res["ok"] is False and res["error"]
    assert (root / "Photos" / "a.jpg").exists()


def test_09_undo_while_busy_says_so_and_still_works_after(window, root: Path) -> None:  # noqa: ANN001
    _write(root / "Images" / "a.jpg")
    w = window()
    op = w.edit(lambda c: fd.rename_folder(c, "Images", "Photos"))
    w.said.clear()
    w.win._action_running = True  # a long Tidy
    assert w.tab.undo_operation(op)
    assert w.said and not w.tab._ops[op].undone
    assert _goes(w.service.config, "x.jpg").startswith("Photos") and (root / "Photos" / "a.jpg").exists()
    w.win._action_running = False
    assert w.tab.undo_operation(op) == ""
    w.settle()
    assert (root / "Images" / "a.jpg").exists() and _goes(w.service.config, "x.jpg").startswith("Images")


@pytest.mark.parametrize("newer", ["other batch", "other file"])
def test_10_undo_never_moves_a_file_a_later_move_put_there(svc, root: Path, tmp_path: Path, newer: str) -> None:  # noqa: ANN001
    _move(svc, root, _write(root / "invoice.pdf", "old"), "Documents/invoice.pdf", "b-1")
    if newer == "other file":  # the person took the first one away, and another one came
        os.rename(root / "Documents" / "invoice.pdf", tmp_path / "invoice.pdf")
        _move(svc, root, _write(root / "invoice.pdf", "new"), "Documents/invoice.pdf", "b-2")
        fs_ops.undo_batch(svc.db, "b-1")
        assert (root / "Documents" / "invoice.pdf").read_text(encoding="utf-8") == "new"
        return
    later = svc.refile([root / "Documents" / "invoice.pdf"], "School")
    assert fs_ops.undo_batch(svc.db, "b-1")["moved_on"]
    fs_ops.undo_batch(svc.db, later["batch_id"])
    fs_ops.undo_batch(svc.db, "b-1")
    assert (root / "invoice.pdf").exists()


def test_13_two_projects_put_in_done_both_stay_done(window, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: ANN001
    from download_sorter.ui import workers

    cfg = Config.new_install()
    for name in ("Alpha", "Bravo"):
        cfg = fd.add_project(cfg, name, [name]).config
        for part in "ab":
            _write(root / "Projects" / name / f"{name} {part}.pdf")
    w = window(cfg)
    long_ago = time.time() - 400 * DAY
    for path in root.rglob("*"):
        os.utime(path, (long_ago, long_ago))
    res = checkup.run_checkup(root, w.service.config)
    quiet = [f for f in res.findings if "done" in str(f.kind).lower()]
    assert len(quiet) == 2
    monkeypatch.setattr(workers, "async_enabled", lambda: True)  # files move in the background, as in the real app
    w.tab.apply_checkup(res, quiet)
    end = time.time() + 15
    while time.time() < end and not all(p.done for p in w.service.config.projects):
        w.settle()  # the second project waits for the first
    assert all(p.done for p in w.service.config.projects)
    assert sorted(p.name for p in (root / "Projects" / "Done").iterdir()) == ["Alpha", "Bravo"]


# 7. Claude's Undo ----------------------------------------------------------------------------


def test_07_claudes_undo_waits_for_a_yes(app_paths: AppPaths, root: Path, v3_qapp) -> None:  # noqa: ANN001
    service, win, bridge = _claude_window(app_paths)

    def pump(until) -> None:  # noqa: ANN001
        end = time.time() + 5
        while time.time() < end and not (until() and not win._action_running):
            v3_qapp.processEvents()
            time.sleep(0.01)

    try:
        ask = {"kind": "folders", "changes": [{"action": "set_folder", "path": "Documents", "add_words": ["lamp"]}]}
        rid = bridge.submit(ask)["request_id"]
        bridge.entries[rid].dialog.accept()
        pump(lambda: bridge.status(rid)["status"] == "done")
        win.folders_tab.apply(lambda c: fd.add_project(c, "Kitchen", ["kitchen"]))
        pump(lambda: bool(service.config.projects))

        def words() -> str:
            return json.dumps(service.config.to_dict())

        assert "lamp" in words()
        known = set(bridge.entries)
        bridge.undo(rid)
        v3_qapp.processEvents()
        assert "lamp" in words()  # nothing yet: a card asks first
        card = next(e for key, e in bridge.entries.items() if key not in known)
        card.dialog.accept()
        pump(lambda: "lamp" not in words())
        assert "lamp" not in words()
        assert [p.name for p in service.config.projects] == ["Kitchen"]
    finally:
        win.close()
        service.stop(timeout=1.0)


# 11. Files from a folder that is removed -----------------------------------------------------


def test_11_files_of_a_removed_folder_stay_where_they_were_put(window, root: Path) -> None:  # noqa: ANN001
    _write(root / "Receipts" / "march.pdf")
    w = window(fd.add_folder(Config.new_install(), "Receipts").config)
    w.edit(lambda c: fd.remove_folder(c, "Receipts"))
    landed = root / "march.pdf"
    assert landed.exists()
    w.service._process_paths([landed], settle_seconds=0.0, automatic=True)
    assert landed.exists()
    w.service.scan_top_level_now()  # Tidy does sort it
    assert not landed.exists()


# 12 and 14. Rules and places -----------------------------------------------------------------


def test_12_an_always_answer_stays_about_that_file(root: Path) -> None:
    cfg = Config.new_install()
    cfg, _ = fixes.add_fix_rule(cfg, fixes.rule_options("holiday clip.mov")[0], "Videos")
    before = {n: _goes(cfg, n) for n in ("birthday.mp4", "thesis.pdf", "holiday two.mov")}
    cfg = fd.add_folder(cfg, "Receipts").config
    assert {n: _goes(cfg, n) for n in before} == before


def test_14_the_review_shows_files_that_leave_downloads(svc, root: Path, tmp_path: Path) -> None:  # noqa: ANN001
    work = tmp_path / "Work"
    work.mkdir()
    cfg = svc.config
    cfg.other_places = [OtherPlace(path=str(work), name="Work", keywords=["invoice"], when="now")]
    svc.update_config(cfg)
    invoice = _write(root / "invoice march.pdf")
    cand = FileCandidate(filename=invoice.name, path=invoice)
    item = fixes.build_plan([(cand, evaluate(cand, cfg))], cfg, {str(work)})[0]
    assert item.place == "Work" and item.place_path == str(work)
    # A review that showed a folder inside Downloads is not permission to send it outside.
    svc.tidy_planned({str(invoice): "Documents"})
    assert not (work / invoice.name).exists() and (root / "Documents" / invoice.name).exists()
    again = _write(root / "invoice april.pdf")
    svc.tidy_planned({str(again): str(work)})
    assert (work / again.name).exists()


# 15 and 16. Tidy and the preview -------------------------------------------------------------


def test_15_tidy_works_while_sorting_is_paused(svc, root: Path) -> None:  # noqa: ANN001
    cfg = svc.config
    cfg.paused = True
    svc.update_config(cfg)
    invoice = _write(root / "invoice.pdf")
    assert svc.scan_top_level_now()["paused"] and invoice.exists()
    svc.tidy_planned({str(invoice): "Documents"})
    assert (root / "Documents" / "invoice.pdf").exists()


def test_16_a_long_list_of_held_files_keeps_the_buttons_on_screen(svc, root: Path, v3_qapp, monkeypatch) -> None:  # noqa: ANN001
    from download_sorter.ui.folders.move_preview import MovePreviewDialog

    (root / "Videos").mkdir()
    _write(root / "free.mp4")
    for i in range(60):
        _write(root / f"clip {i:02}.mp4")
    monkeypatch.setattr(svc, "project_using", lambda p, cfg=None: "Trip.prproj" if p.name.startswith("clip") else "")
    plan = svc.plan_fill("Videos")
    assert len(plan.held) == 60
    dlg = MovePreviewDialog(plan, "Videos")
    dlg.show()
    v3_qapp.processEvents()
    assert dlg.minimumSizeHint().height() < 700 and dlg.height() < 900
    dlg.close()


# 17. Two people on one PC --------------------------------------------------------------------


def test_17_each_windows_account_has_its_own_pipe(monkeypatch: pytest.MonkeyPatch) -> None:
    import ctypes
    import sys

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(ctypes, "windll", None, raising=False)  # the desktop's name plays no part here
    names = []
    for person in ("Ana", "ana", "Ben"):
        monkeypatch.setattr(ipc, "_windows_user", lambda person=person: person)
        names.append(ipc._desktop_scoped_ipc_name())
    assert names[0] == names[1] != names[2]
    assert "ben" not in names[2].lower()


@pytest.mark.windows_only("asks Windows who is signed in")
def test_17_windows_says_who_is_signed_in(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("USERNAME", "USER", "LOGNAME"):
        monkeypatch.delenv(name, raising=False)
    assert ipc._windows_user()
    assert ipc.SHARED_IPC_NAME != ipc._desktop_scoped_ipc_name()


# The smaller ones ----------------------------------------------------------------------------


def test_one_folder_per_type_stays_off_after_a_folder_edit() -> None:
    cfg = Config.new_install()
    cfg.use_type_subfolders = False
    before = _goes(cfg, "a.pdf")
    after = fd.add_folder(cfg, "Trips").config
    assert not after.use_type_subfolders and _goes(after, "a.pdf") == before


def test_settings_from_two_edits_are_joined() -> None:
    base = Config.new_install()
    one = fd.add_folder(base, "Receipts").config
    two = fd.add_folder(one, "Trips").config
    undone = settings_merge.undone(base, one, two)
    assert undone is not None
    folders = {p.lower() for p in settings_merge._folders(settings_merge.architecture_from_config(undone))}
    assert "trips" in folders and "receipts" not in folders


def test_claudes_card_says_when_a_file_is_an_exact_copy(svc, root: Path) -> None:  # noqa: ANN001
    _write(root / "Docs" / "report.pdf", "same")
    _write(root / "report (1).pdf", "same")
    req = build_move_request(svc, "r", {"moves": [{"file": "report (1).pdf", "to": "Docs"}]})
    assert "Duplicates" in str(req.lines)


def test_claude_cannot_look_through_a_link_out_of_downloads(app_paths: AppPaths, root: Path, tmp_path: Path) -> None:
    _write(tmp_path / "Private" / "secret.pdf")
    try:
        (root / "Link").symlink_to(tmp_path / "Private", target_is_directory=True)
    except OSError:
        pytest.skip("links need permission here")
    with pytest.raises(claude_connection.ToolError, match="outside Downloads"):
        claude_connection._rel_to_dir(root, "Link")
    assert claude_connection._rel_to_dir(root, "") == root


def test_a_picked_file_whose_original_is_gone_is_kept(tmp_path: Path) -> None:
    original = _write(tmp_path / "A" / "x.txt", "the last one")
    other = _write(tmp_path / "A" / "y.txt", "still there")
    qs.stage_batch([original, other], tmp_path)
    for stage in [d for d in qs.stage_root(tmp_path).iterdir() if d.is_dir()]:
        for path in stage.glob("?.txt"):  # as on a drive that can't make links: a real copy, same date
            source = tmp_path / "A" / path.name
            st, data = source.stat(), source.read_bytes()
            path.unlink()
            path.write_bytes(data)
            os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
        os.utime(stage, (1, 1))
    original.unlink()
    qs.clear_old_stages(qs.stage_root(tmp_path))
    assert [p.name for p in tmp_path.rglob("x.txt")] == ["x.txt"]
    assert [p.parent.name for p in tmp_path.rglob("y.txt")] == ["A"]


def test_a_duplicates_folder_of_the_persons_own_keeps_its_name(svc, root: Path) -> None:  # noqa: ANN001
    _write(root / "_Duplicates" / "mine.txt")
    fs_ops.migrate_duplicates_folder(root, db=svc.db)
    assert (root / "_Duplicates" / "mine.txt").exists()
    _move(svc, root, _write(root / "copy.txt"), "_Duplicates/copy.txt", "b-1")
    fs_ops.migrate_duplicates_folder(root, db=svc.db)
    assert (root / "Duplicates" / "copy.txt").exists()


def test_nothing_is_recycled_on_a_drive_without_a_recycle_bin(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    doomed = _write(root / "a.pdf")
    monkeypatch.setattr(fs_ops, "has_recycle_bin", lambda _p: False)
    monkeypatch.setattr(fs_ops, "_send_to_recycle_bin_win32", lambda _p: pytest.fail("would delete for good"))
    res = fs_ops.delete_files_safely([doomed], watch_root=root)
    assert doomed.exists() and res["failed"][0]["error"] == fs_ops.NO_RECYCLE_BIN


@pytest.mark.windows_only("asks Windows about the drive")
def test_the_system_drive_has_a_recycle_bin() -> None:
    assert fs_ops.has_recycle_bin(Path(os.environ["SystemRoot"]))
    assert not fs_ops.has_recycle_bin(Path(r"\\server\share\a.pdf"))


@pytest.mark.windows_only("the Recycle Bin is Windows'")
def test_kept_copies_wait_on_a_drive_without_a_recycle_bin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    kept = _write(twin_folders.kept_copies_root(tmp_path) / "twins-1" / "a.txt", age=400 * DAY)
    os.utime(kept.parent, (1, 1))
    monkeypatch.setattr(fs_ops, "has_recycle_bin", lambda _p: False)
    assert twin_folders.prune_kept_copies(tmp_path) == 0 and kept.exists()


def test_a_rename_says_which_files_stayed_behind(window, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: ANN001
    _write(root / "Images" / "a.jpg")
    _write(root / "Images" / "open.jpg")
    w = window()
    from download_sorter import service as service_module

    real = service_module.execute_move

    def busy(src: Path, *a, **k):  # noqa: ANN002, ANN003, ANN202
        if Path(src).name == "open.jpg":
            raise PermissionError("open in another program")
        return real(src, *a, **k)

    monkeypatch.setattr(service_module, "execute_move", busy)

    def folder_is_open(*_a, **_k) -> None:  # noqa: ANN002, ANN003
        raise PermissionError("a file inside is open")

    monkeypatch.setattr(service_module, "execute_folder_move", folder_is_open)
    w.edit(lambda c: fd.rename_folder(c, "Images", "Photos"))
    assert (root / "Images" / "open.jpg").exists() and (root / "Photos" / "a.jpg").exists()
    assert any("open.jpg" in text and "old “Images” folder" in text for text in w.said)


def test_unticking_a_whole_group_counts_once(svc, v3_qapp, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: ANN001
    from download_sorter.ui.folders.places import ReadyDialog

    (tmp_path / "Work").mkdir()
    cfg = svc.config
    cfg.other_places = [OtherPlace(path=str(tmp_path / "Work"), name="Work", extensions=[".pdf"], when="now")]
    place = str(tmp_path / "Work")
    items = [ReadyItem(str(tmp_path / f"f{i}.pdf"), "", place, 10, 3, 0) for i in range(50)]
    dlg = ReadyDialog(cfg, items)
    v3_qapp.processEvents()
    counted: list[int] = []
    real = dlg.chosen
    monkeypatch.setattr(dlg, "chosen", lambda: counted.append(1) or real())
    dlg.tree.topLevelItem(0).setCheckState(0, Qt.CheckState.Unchecked)
    v3_qapp.processEvents()
    assert len(counted) <= 2 and not real() and not dlg.btn_move.isEnabled()
    dlg.done(QDialog.DialogCode.Rejected)
