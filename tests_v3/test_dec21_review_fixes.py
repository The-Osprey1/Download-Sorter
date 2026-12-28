"""Fixes from the December 21 review of 4.3.0: one test (or more) per bug.

The headings use the numbers in the review: fast folder moves (1 and 8), what
counts as a duplicate (2 and 4), sorting that keeps going (3 and 7), and never
losing a file or an Undo (5, 6 and 9).
"""

from __future__ import annotations

import errno
import os
from pathlib import Path
import sqlite3
import sys
import time
import zipfile

import pytest

from download_sorter import fs_ops, router, slicer_sync, twin_folders
from download_sorter.activity import describe_batch, headline
from download_sorter.config import Config, save_config
from download_sorter.other_places import OtherPlace
from download_sorter.paths import AppPaths
from download_sorter.service import SorterService

LICENSE = b"MIT License\n" + b"Permission is hereby granted, free of charge\n" * 60
DAY = 86400.0


def _write(path: Path, data: bytes = b"x" * 50) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _tree(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def _dirs(root: Path) -> set[str]:
    return {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_dir()}


@pytest.fixture
def make_service(app_paths: AppPaths):
    made: list[SorterService] = []

    def _make(**settings: object) -> SorterService:
        cfg = Config.new_install()
        cfg.tutorial_completed = True
        cfg.settle_seconds = 0.0
        cfg.hold_3mf_enabled = False
        for key, value in settings.items():
            setattr(cfg, key, value)
        save_config(cfg, app_paths)
        svc = SorterService(app_paths)
        made.append(svc)
        return svc

    yield _make
    for svc in made:
        svc.stop(timeout=3.0)


def _wait_for(condition, seconds: float = 8.0) -> bool:  # noqa: ANN001
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.02)
    return bool(condition())


# ---------------------------------------------------------------------------
# 1. A folder that is renamed, moved, combined or removed keeps all its files
# ---------------------------------------------------------------------------
def _two_code_projects(root: Path) -> None:
    for name in ("robot", "website"):
        _write(root / "My code" / name / "LICENSE.txt", LICENSE)
        _write(root / "My code" / name / "main.py", f"print('{name}')\n".encode() * 40)


def test_renaming_a_folder_keeps_identical_files_inside_it(make_service, app_paths: AppPaths) -> None:  # noqa: ANN001
    root = app_paths.downloads_dir
    svc = make_service()
    _two_code_projects(root)
    before = _tree(root)

    res = svc.merge_folders_on_disk("My code", "Programs")

    assert res["ok"] and res["moved_count"] == 4
    assert _tree(root) == {k.replace("My code", "Programs"): v for k, v in before.items()}
    svc.undo_batch_id(res["batch_id"])
    assert _tree(root) == before


def test_renaming_a_folder_is_one_step_with_one_undo(make_service, app_paths: AppPaths, monkeypatch) -> None:  # noqa: ANN001
    root = app_paths.downloads_dir
    svc = make_service()
    _two_code_projects(root)
    (root / "My code" / "ideas").mkdir()
    per_file: list[str] = []
    real = fs_ops.execute_move
    import download_sorter.service as service_module

    monkeypatch.setattr(
        service_module, "execute_move", lambda src, *a, **k: per_file.append(str(src)) or real(src, *a, **k)
    )

    res = svc.merge_folders_on_disk("My code", "Work\\Programs")

    assert per_file == []  # nothing was read, compared or recorded file by file
    assert len(svc.db.get_batch_moves(res["batch_id"])) == 1
    assert (root / "Work" / "Programs" / "ideas").is_dir()  # an empty folder comes along
    assert not (root / "My code").exists()
    assert svc.undo_batch_id(res["batch_id"])["restored"] == 1
    assert (root / "My code" / "ideas").is_dir() and (root / "My code" / "robot" / "main.py").is_file()


def test_a_folder_with_an_open_file_still_moves_what_it_can(make_service, app_paths: AppPaths, monkeypatch) -> None:  # noqa: ANN001
    root = app_paths.downloads_dir
    svc = make_service()
    _two_code_projects(root)
    monkeypatch.setattr(fs_ops, "is_file_locked", lambda p: Path(p).as_posix().endswith("robot/main.py"))

    res = svc.merge_folders_on_disk("My code", "Programs")

    assert res["moved_count"] == 3
    assert sorted(_tree(root)) == [
        "My code/robot/main.py",
        "Programs/robot/LICENSE.txt",
        "Programs/website/LICENSE.txt",
        "Programs/website/main.py",
    ]


def test_a_folder_that_cannot_move_in_one_step_moves_file_by_file(make_service, app_paths: AppPaths, monkeypatch) -> None:  # noqa: ANN001
    root = app_paths.downloads_dir
    svc = make_service()
    _two_code_projects(root)
    before = _tree(root)

    def _other_drive(src: Path, dest: Path) -> None:
        raise OSError(errno.EXDEV, "Invalid cross-device link")

    monkeypatch.setattr(fs_ops, "move_dir_no_clobber", _other_drive)

    res = svc.merge_folders_on_disk("My code", "Programs")

    assert res["moved_count"] == 4
    assert _tree(root) == {k.replace("My code", "Programs"): v for k, v in before.items()}
    assert svc.db.list_pending_moves() == []


def test_combining_into_a_folder_that_exists_keeps_identical_files(make_service, app_paths: AppPaths) -> None:  # noqa: ANN001
    root = app_paths.downloads_dir
    svc = make_service()
    _two_code_projects(root)
    _write(root / "Programs" / "game" / "LICENSE.txt", LICENSE)

    svc.merge_folders_on_disk("My code", "Programs")

    assert not (root / "Duplicates").exists()
    assert {k for k in _tree(root) if k.endswith("LICENSE.txt")} == {
        "Programs/game/LICENSE.txt",
        "Programs/robot/LICENSE.txt",
        "Programs/website/LICENSE.txt",
    }


def test_removing_a_folder_keeps_identical_files_inside_it(make_service, app_paths: AppPaths) -> None:  # noqa: ANN001
    root = app_paths.downloads_dir
    svc = make_service()
    _two_code_projects(root)
    (root / "Archives").mkdir()

    svc.evacuate_or_remove_folder_on_disk("My code", "Archives")

    assert not (root / "Duplicates").exists()
    assert (root / "Archives" / "robot" / "LICENSE.txt").is_file()
    assert (root / "Archives" / "website" / "LICENSE.txt").is_file()


def test_a_later_copy_is_still_found_after_its_folder_was_renamed(make_service, app_paths: AppPaths) -> None:  # noqa: ANN001
    root = app_paths.downloads_dir
    svc = make_service()
    body = b"%PDF-1.4 " + os.urandom(20_000)
    _write(root / "manual.pdf", body)
    first = svc.scan_top_level_now(settle_seconds=0.0)["moved"][0]
    top = Path(first["dest_path"]).relative_to(root.resolve()).parts[0]
    renamed = svc.merge_folders_on_disk(top, "Papers")

    _write(root / "same manual, other name.pdf", body)
    again = svc.scan_top_level_now(settle_seconds=0.0)["moved"][0]
    assert again["is_duplicate"] and "Papers" in Path(again["existing_path"]).parts

    svc.undo_batch_id(again["batch_id"])
    svc.undo_batch_id(renamed["batch_id"])
    third = svc.tidy_planned({str(root / "same manual, other name.pdf"): top})["moved"][0]
    assert third["is_duplicate"] and top in Path(third["existing_path"]).parts


def test_files_of_an_undone_folder_move_are_left_alone(make_service, app_paths: AppPaths) -> None:  # noqa: ANN001
    root = app_paths.downloads_dir
    svc = make_service()
    _two_code_projects(root)
    res = svc.merge_folders_on_disk("My code", "Programs")
    svc.undo_batch_id(res["batch_id"])
    assert svc.db.is_undo_held(root.resolve() / "My code" / "robot" / "main.py")


@pytest.mark.parametrize(
    ("new", "title", "moved_to", "restore_to"),
    [
        ("Programs", "Renamed My code to Programs", "Programs", "My code"),
        ("Work\\My code", "Moved My code to Work", "Work", "Downloads"),
        ("Work\\Programs", "Moved My code to Work › Programs", "Work › Programs", "My code"),
    ],
)
def test_activity_says_what_happened_to_the_folder(  # noqa: ANN001
    make_service, app_paths: AppPaths, new: str, title: str, moved_to: str, restore_to: str
) -> None:
    root = app_paths.downloads_dir
    svc = make_service()
    _two_code_projects(root)
    res = svc.merge_folders_on_disk("My code", new)
    change = describe_batch(res["batch_id"], svc.db.get_batch_moves(res["batch_id"]), root.resolve())
    assert headline(change) == title
    assert (change.rows[0].filename, change.rows[0].moved_to, change.rows[0].restore_to) == (
        "My code",
        moved_to,
        restore_to,
    )


# ---------------------------------------------------------------------------
# 8. The slicer's recent list follows a folder that moves in one step
# ---------------------------------------------------------------------------
@pytest.fixture
def bambu(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):  # noqa: ANN201
    root = tmp_path / "AppData"
    running: set[str] = set()
    monkeypatch.setattr(slicer_sync, "_config_root", lambda: root)
    monkeypatch.setattr(slicer_sync, "_running_process_names", lambda: set(running))
    conf = root / "BambuStudio" / "BambuStudio.conf"
    conf.parent.mkdir(parents=True)

    def _list(*paths: Path) -> None:
        recent = {f"{i:02d}": str(p) for i, p in enumerate(paths, start=1)}
        assert slicer_sync.write_config(conf, slicer_sync.SlicerConfig({"recent_projects": recent}, False, True))

    def _read() -> list[Path]:
        cfg = slicer_sync.read_config(conf)
        assert cfg is not None
        return [Path(v) for v in cfg.data["recent_projects"].values()]

    return _list, _read, running


def test_a_finished_project_stays_in_the_slicers_recent_list(make_service, app_paths: AppPaths, bambu) -> None:  # noqa: ANN001
    root = app_paths.downloads_dir.resolve()
    list_recent, read_recent, _running = bambu
    svc = make_service()
    frame = _write(root / "Projects" / "Drone" / "3D Models" / "Frame V2.3mf")
    other = _write(root / "3D Models" / "clip.3mf")
    twin = _write(root / "Projects" / "Drone 2" / "arm.3mf")
    list_recent(frame, other, twin)

    res = svc.relocate_project_folder("Projects\\Drone", "Projects\\Done\\Drone")
    moved = root / "Projects" / "Done" / "Drone" / "3D Models" / "Frame V2.3mf"
    assert read_recent() == [moved, other, twin] and moved.is_file()

    svc.undo_batch_id(res["batch_id"])
    assert read_recent() == [frame, other, twin]


def test_a_renamed_folder_stays_in_the_slicers_recent_list(make_service, app_paths: AppPaths, bambu) -> None:  # noqa: ANN001
    root = app_paths.downloads_dir.resolve()
    list_recent, read_recent, running = bambu
    svc = make_service()
    list_recent(_write(root / "Prints" / "frame.3mf"))

    running.add("bambu-studio.exe")  # open: its list can only be changed once it closes
    svc.merge_folders_on_disk("Prints", "3D Prints")
    svc.merge_folders_on_disk("3D Prints", "Printing")
    assert read_recent() == [root / "Prints" / "frame.3mf"]

    running.clear()
    slicer_sync.flush()
    assert read_recent() == [root / "Printing" / "frame.3mf"]


# ---------------------------------------------------------------------------
# 4. Only exact copies are duplicates
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("second", ["statement (1).pdf", "statement (2025).pdf"])
def test_a_numbered_name_with_other_contents_is_not_a_duplicate(make_service, app_paths: AppPaths, second: str) -> None:  # noqa: ANN001
    root = app_paths.downloads_dir
    svc = make_service()
    _write(root / "statement.pdf", b"%PDF-1.4 January " * 300)
    first = svc.scan_top_level_now(settle_seconds=0.0)["moved"][0]

    _write(root / second, b"%PDF-1.4 February " * 300)
    rec = svc.scan_top_level_now(settle_seconds=0.0)["moved"][0]

    assert rec["is_duplicate"] is False
    assert Path(rec["dest_path"]) == Path(first["dest_path"]).with_name(second)


def test_a_numbered_exact_copy_still_goes_to_duplicates(make_service, app_paths: AppPaths) -> None:  # noqa: ANN001
    root = app_paths.downloads_dir
    svc = make_service()
    _write(root / "note.pdf", b"tiny")  # too small for the fingerprint check: found by its name
    first = svc.scan_top_level_now(settle_seconds=0.0)["moved"][0]
    _write(root / "note (1).pdf", b"tiny")
    rec = svc.scan_top_level_now(settle_seconds=0.0)["moved"][0]
    assert rec["is_duplicate"] is True and rec["existing_path"] == first["dest_path"]


# ---------------------------------------------------------------------------
# 2. Combining the same folder in two places never hides a one-of-a-kind file
# ---------------------------------------------------------------------------
def test_combining_two_copies_moves_a_numbered_file_that_is_different(make_service, app_paths: AppPaths, tmp_path: Path) -> None:  # noqa: ANN001
    svc = make_service()
    keep, other = tmp_path / "home" / "Documents" / "Taxes", tmp_path / "home" / "OneDrive" / "Taxes"
    _write(keep / "W2.pdf", b"mine" * 500)
    _write(other / "W2 (1).pdf", b"spouse" * 700)

    res = svc.combine_twin_folders(str(keep), str(other))

    assert _tree(keep) == {"W2.pdf": b"mine" * 500, "W2 (1).pdf": b"spouse" * 700}
    assert res["kept_copies"] == 0
    assert not twin_folders.kept_copies_root(app_paths.data_dir).exists()


def test_combining_two_copies_counts_a_numbered_exact_copy(make_service, app_paths: AppPaths, tmp_path: Path) -> None:  # noqa: ANN001
    svc = make_service()
    keep, other = tmp_path / "home" / "Documents" / "Taxes", tmp_path / "home" / "OneDrive" / "Taxes"
    _write(keep / "W2.pdf", b"mine" * 500)
    _write(other / "W2 (1).pdf", b"mine" * 500)
    before = _tree(tmp_path / "home")

    res = svc.combine_twin_folders(str(keep), str(other))

    assert _tree(keep) == {"W2.pdf": b"mine" * 500}
    assert res["kept_copies"] == 1
    kept = twin_folders.kept_copies_root(app_paths.data_dir) / res["batch_id"]
    assert (kept / twin_folders.MANIFEST).is_file()  # dated, so its 30 days are counted
    svc.undo_twin_combine(res["batch_id"], res["removed_dirs"])
    assert _tree(tmp_path / "home") == before


# ---------------------------------------------------------------------------
# 3. One bad moment never stops sorting
# ---------------------------------------------------------------------------
def _zip_needing_a_newer_program(path: Path) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("x.txt", "hi")
    raw = bytearray(path.read_bytes())
    raw[raw.rfind(b"PK\x01\x02") + 6] = 90  # "needs version 9.0 to open"
    path.write_bytes(raw)
    with pytest.raises(NotImplementedError):
        zipfile.ZipFile(path).close()
    return path


def test_a_zip_the_app_cannot_read_is_sorted_as_a_zip(tmp_path: Path) -> None:
    odd = _zip_needing_a_newer_program(tmp_path / "odd.zip")
    assert router.sniff_magic_extension(odd) == ".zip"
    assert router.peek_zip_contents(odd).valid is False


def test_a_damaged_zip_is_left_whole_when_unzipping_fails(tmp_path: Path) -> None:
    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(bad, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("x.txt", os.urandom(50) + b"hello world " * 4000)
    raw = bytearray(bad.read_bytes())
    raw[60:100] = b"\xff" * 40
    bad.write_bytes(raw)

    res = fs_ops.extract_zip_safely(bad, tmp_path, tmp_path)

    assert res["ok"] is False and res["extracted"] == []
    assert _tree(tmp_path) == {"bad.zip": bytes(raw)}


def test_one_file_that_fails_does_not_stop_the_others(make_service, app_paths: AppPaths, monkeypatch) -> None:  # noqa: ANN001
    import download_sorter.service as service_module

    root = app_paths.downloads_dir
    svc = make_service()
    _write(root / "a-bad.pdf")
    _write(root / "b-good.pdf", b"good" * 20)
    real = service_module.evaluate

    def _evaluate(cand, *a, **k):  # noqa: ANN001, ANN202
        if cand.path.name == "a-bad.pdf":
            raise ValueError("could not read this one")
        return real(cand, *a, **k)

    monkeypatch.setattr(service_module, "evaluate", _evaluate)
    res = svc.scan_top_level_now(settle_seconds=0.0)
    assert [m["filename"] for m in res["moved"]] == ["b-good.pdf"]
    assert res["skipped_busy"] == 1 and (root / "a-bad.pdf").is_file()


def test_sorting_carries_on_after_a_database_error(make_service, app_paths: AppPaths, monkeypatch) -> None:  # noqa: ANN001
    import download_sorter.service as service_module

    monkeypatch.setattr(service_module, "LOOP_ERROR_PAUSE_SECONDS", 0.05)
    root = app_paths.downloads_dir
    svc = make_service()
    failures = {"left": 2}
    real_roots = svc.watch_roots

    def _roots() -> list[Path]:
        import threading

        if threading.current_thread() is svc._worker_thread and failures["left"]:
            failures["left"] -= 1
            raise sqlite3.OperationalError("database is locked")
        return real_roots()

    _write(root / "waiting.pdf", b"w" * 40)
    monkeypatch.setattr(svc, "watch_roots", _roots)
    svc.start()
    assert _wait_for(lambda: not (root / "waiting.pdf").exists())  # the startup sweep ran again
    _write(root / "new.pdf", b"n" * 40)
    assert _wait_for(lambda: not (root / "new.pdf").exists())
    assert failures["left"] == 0 and svc._worker_thread.is_alive()


def test_files_taken_from_the_queue_go_back_after_an_error(make_service, app_paths: AppPaths, monkeypatch) -> None:  # noqa: ANN001
    import download_sorter.service as service_module

    monkeypatch.setattr(service_module, "LOOP_ERROR_PAUSE_SECONDS", 0.05)
    root = app_paths.downloads_dir
    svc = make_service()
    svc.start()
    failures = {"left": 1}
    real = svc._process_paths

    def _process(*a, **k):  # noqa: ANN002, ANN003, ANN202
        if failures["left"]:
            failures["left"] -= 1
            raise sqlite3.OperationalError("disk I/O error")
        return real(*a, **k)

    assert _wait_for(lambda: svc._next_wait_seconds() == 30.0)
    monkeypatch.setattr(svc, "_process_paths", _process)
    _write(root / "new.pdf", b"n" * 40)
    assert _wait_for(lambda: failures["left"] == 0)
    assert _wait_for(lambda: not (root / "new.pdf").exists())


# ---------------------------------------------------------------------------
# 7. Files that were busy or waiting are tried again
# ---------------------------------------------------------------------------
class _Clock:
    now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_a_file_busy_at_startup_is_tried_again(make_service, app_paths: AppPaths, monkeypatch) -> None:  # noqa: ANN001
    root = app_paths.downloads_dir
    svc = make_service()
    svc._clock = clock = _Clock()
    letter = _write(root / "letter.pdf")
    monkeypatch.setattr(fs_ops, "is_file_locked", lambda p: Path(p).name == "letter.pdf")

    assert svc.scan_top_level_now(automatic=True)["skipped_busy"] == 1
    assert svc._pending == {letter} and svc._take_due_paths() == []

    monkeypatch.setattr(fs_ops, "is_file_locked", lambda p: False)
    clock.now += 61.0
    due = svc._take_due_paths()
    assert due == [letter]
    assert len(svc._process_paths(due, settle_seconds=0.0, requeue_unsettled=True, automatic=True)["moved"]) == 1


def test_tidy_does_not_queue_files_for_later(make_service, app_paths: AppPaths, monkeypatch) -> None:  # noqa: ANN001
    svc = make_service()
    _write(app_paths.downloads_dir / "letter.pdf")
    monkeypatch.setattr(fs_ops, "is_file_locked", lambda p: True)
    assert svc.scan_top_level_now(settle_seconds=0.0)["skipped_busy"] == 1
    assert svc._pending == set()


def test_a_3mf_moves_when_its_waiting_days_run_out(make_service, app_paths: AppPaths) -> None:  # noqa: ANN001
    root = app_paths.downloads_dir
    svc = make_service(hold_3mf_enabled=True, hold_3mf_days=7)
    svc._clock = clock = _Clock()
    part = _write(root / "part.3mf")
    almost = time.time() - 7 * DAY + 600
    os.utime(part, (almost, almost))

    assert svc.scan_top_level_now(automatic=True)["held"] == 1
    assert svc._pending == {part}
    clock.now += 590
    assert svc._take_due_paths() == []  # not checked again and again before its time
    clock.now += 20
    assert svc._take_due_paths() == [part]

    os.utime(part, (almost - 700, almost - 700))
    res = svc._process_paths([part], settle_seconds=0.0, requeue_unsettled=True, automatic=True)
    assert len(res["moved"]) == 1 and svc._pending == set()


def test_a_long_wait_is_checked_every_hour(make_service, app_paths: AppPaths) -> None:  # noqa: ANN001
    """A changed setting, or a PC that slept, must not leave a file waiting for days more."""
    svc = make_service(hold_3mf_enabled=True, hold_3mf_days=7)
    svc._clock = clock = _Clock()
    part = _write(app_paths.downloads_dir / "part.3mf")
    svc.scan_top_level_now(automatic=True)
    clock.now += 3601
    assert svc._take_due_paths() == [part]


def test_waiting_files_do_not_keep_a_paused_app_busy(make_service, app_paths: AppPaths) -> None:  # noqa: ANN001
    svc = make_service(hold_3mf_enabled=True, hold_3mf_days=7)
    svc._clock = clock = _Clock()
    _write(app_paths.downloads_dir / "part.3mf")
    svc.scan_top_level_now(automatic=True)
    svc.set_paused(True)
    clock.now += 7200  # its next look is long overdue
    assert svc._next_wait_seconds() == 30.0


# ---------------------------------------------------------------------------
# 5. A file is never deleted for good when the Recycle Bin refuses it
# ---------------------------------------------------------------------------
@pytest.fixture
def on_windows(monkeypatch: pytest.MonkeyPatch):  # noqa: ANN201
    """Make ``delete_files_safely`` take its Windows path, with a stand-in Recycle Bin."""
    if sys.platform != "win32":
        monkeypatch.setattr(fs_ops, "sys", type("FakeSys", (), {"platform": "win32"}))
        monkeypatch.setattr(fs_ops, "is_file_locked", lambda p: False)

    def _bin(answer) -> None:  # noqa: ANN001
        monkeypatch.setattr(fs_ops, "_send_to_recycle_bin_win32", answer)

    return _bin


def test_a_refused_recycle_leaves_the_file_where_it_is(app_paths: AppPaths, on_windows) -> None:  # noqa: ANN001
    root = app_paths.downloads_dir
    doc = _write(root / "Documents" / "report.pdf", b"only copy")
    on_windows(lambda paths: False)

    res = fs_ops.delete_files_safely([doc], watch_root=root)

    assert doc.read_bytes() == b"only copy"
    assert res["deleted"] == [] and res["freed_bytes"] == 0 and res["recycled"] is False
    assert [f["path"] for f in res["failed"]] == [str(doc)]
    assert "Recycle Bin" in res["failed"][0]["error"]


def test_files_recycled_before_a_refusal_are_counted(app_paths: AppPaths, on_windows) -> None:  # noqa: ANN001
    root = app_paths.downloads_dir
    first, second = _write(root / "a.pdf", b"12345"), _write(root / "b.pdf")

    def _only_the_first(paths: list[str]) -> bool:
        first.unlink(missing_ok=True)
        return False

    on_windows(_only_the_first)
    res = fs_ops.delete_files_safely([first, second], watch_root=root)
    assert res["deleted"] == [str(first)] and res["freed_bytes"] == 5 and res["recycled"] is True
    assert second.is_file() and [f["path"] for f in res["failed"]] == [str(second)]


# ---------------------------------------------------------------------------
# 6. Undo keeps waiting while a drive is unplugged
# ---------------------------------------------------------------------------
def _rename_folder(src: Path, dst: Path, timeout: float = 10.0) -> None:
    """Rename a folder that was just written to.

    Windows refuses while any program has a file inside open, and its virus scanner
    opens new files for a moment. A file the app itself left open still fails here.
    """
    deadline = time.monotonic() + timeout
    while True:
        try:
            src.rename(dst)
            return
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.05)


def test_undo_waits_for_an_unplugged_drive(make_service, app_paths: AppPaths, tmp_path: Path, monkeypatch) -> None:  # noqa: ANN001
    root = app_paths.downloads_dir
    usb = tmp_path / "usb"
    (usb / "Manuals").mkdir(parents=True)
    svc = make_service(
        other_places=[OtherPlace(path=str(usb / "Manuals"), name="Manuals", extensions=[".pdf"], when="now")]
    )
    _write(root / "drill.pdf", b"drill manual")
    dest = Path(svc.scan_top_level_now(settle_seconds=0.0)["moved"][0]["dest_path"])
    assert usb.resolve() in dest.parents

    monkeypatch.setattr(fs_ops, "drive_is_missing", lambda p: Path(p).is_relative_to(usb.resolve()) and not usb.exists())
    _rename_folder(usb, tmp_path / "unplugged")
    res = svc.undo_last_batch()
    assert res["restored"] == 0 and res["orphaned"] == 0
    assert res["unreachable"] == [str(dest)] and res["remaining"] == 1

    _rename_folder(tmp_path / "unplugged", usb)
    assert svc.undo_last_batch()["restored"] == 1
    assert (root / "drill.pdf").read_bytes() == b"drill manual"


def test_undo_still_drops_a_file_that_was_deleted(make_service, app_paths: AppPaths) -> None:  # noqa: ANN001
    root = app_paths.downloads_dir
    svc = make_service()
    _write(root / "drill.pdf")
    Path(svc.scan_top_level_now(settle_seconds=0.0)["moved"][0]["dest_path"]).unlink()
    res = svc.undo_last_batch()
    assert res["orphaned"] == 1 and res["unreachable"] == [] and res["remaining"] == 0


def test_only_a_missing_drive_counts_as_unplugged(tmp_path: Path) -> None:
    assert fs_ops.drive_is_missing(tmp_path / "gone" / "x.pdf") is False


@pytest.mark.windows_only("drive letters")
def test_a_drive_letter_that_is_not_there_counts_as_unplugged() -> None:
    free = next(c for c in "QXYZWVUTSRPONMLKJIHGF" if not os.path.exists(f"{c}:\\"))
    assert fs_ops.drive_is_missing(Path(f"{free}:\\Manuals\\drill.pdf")) is True


# ---------------------------------------------------------------------------
# 9. A move to another drive never leaves a copy on both
# ---------------------------------------------------------------------------
@pytest.fixture
def other_drive(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A folder that behaves like another drive: a file can only be copied to it."""
    place = tmp_path / "other drive" / "Manuals"
    place.mkdir(parents=True)
    real = fs_ops._commit_no_clobber

    def _commit(src: Path, dest: Path) -> None:
        if (place in Path(src).parents) != (place in Path(dest).parents):
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        real(src, dest)

    monkeypatch.setattr(fs_ops, "_commit_no_clobber", _commit)
    monkeypatch.setattr(fs_ops.time, "sleep", lambda s: None)
    return place


def _refuse_to_remove(monkeypatch: pytest.MonkeyPatch, target: Path, times: int) -> dict[str, int]:
    real, seen = os.unlink, {"refused": 0}

    def _unlink(path, *a, **k) -> None:  # noqa: ANN001, ANN002, ANN003
        if Path(path) == target and seen["refused"] < times:
            seen["refused"] += 1
            raise PermissionError(errno.EACCES, "Access is denied", str(path))
        real(path, *a, **k)

    monkeypatch.setattr(fs_ops.os, "unlink", _unlink)
    return seen


def test_an_original_that_is_slow_to_go_is_removed_on_the_next_try(  # noqa: ANN001
    make_service, app_paths: AppPaths, other_drive: Path, monkeypatch
) -> None:
    root = app_paths.downloads_dir
    svc = make_service(
        other_places=[OtherPlace(path=str(other_drive), name="Manuals", extensions=[".pdf"], when="now")]
    )
    doc = _write(root / "drill.pdf", b"drill manual")
    seen = _refuse_to_remove(monkeypatch, doc, 1)

    rec = svc.scan_top_level_now(settle_seconds=0.0)["moved"][0]

    assert seen["refused"] == 1 and rec["is_duplicate"] is False
    assert _tree(root) == {}
    assert list(_tree(other_drive).values()) == [b"drill manual"]


def test_an_original_that_never_goes_stays_the_only_copy(  # noqa: ANN001
    make_service, app_paths: AppPaths, other_drive: Path, monkeypatch
) -> None:
    root = app_paths.downloads_dir
    svc = make_service(
        other_places=[OtherPlace(path=str(other_drive), name="Manuals", extensions=[".pdf"], when="now")]
    )
    doc = _write(root / "drill.pdf", b"drill manual")
    _refuse_to_remove(monkeypatch, doc, 999)

    res = svc.scan_top_level_now(settle_seconds=0.0)

    assert res["moved"] == [] and res["skipped_busy"] == 1
    assert _tree(root) == {"drill.pdf": b"drill manual"} and _tree(other_drive) == {}
    assert svc.db.list_active_moves() == [] and svc.db.list_pending_moves() == []


def test_a_read_only_original_can_leave_its_drive(  # noqa: ANN001
    make_service, app_paths: AppPaths, other_drive: Path, monkeypatch
) -> None:
    """Windows refuses to remove a read-only file, so its move used to leave a copy behind."""
    root = app_paths.downloads_dir
    svc = make_service(
        other_places=[OtherPlace(path=str(other_drive), name="Manuals", extensions=[".pdf"], when="now")]
    )
    doc = _write(root / "drill.pdf", b"drill manual")
    doc.chmod(0o444)
    real = os.unlink

    def _like_windows(path, *a, **k) -> None:  # noqa: ANN001, ANN002, ANN003
        if Path(path) == doc and not os.stat(path).st_mode & 0o200:
            raise PermissionError(errno.EACCES, "Access is denied", str(path))
        real(path, *a, **k)

    monkeypatch.setattr(fs_ops.os, "unlink", _like_windows)
    rec = svc.scan_top_level_now(settle_seconds=0.0)["moved"][0]
    assert _tree(root) == {} and Path(rec["dest_path"]).read_bytes() == b"drill manual"
    assert not os.stat(rec["dest_path"]).st_mode & 0o200  # still read-only in its new place


def test_a_copy_that_arrives_meanwhile_on_the_other_drive_is_a_duplicate(  # noqa: ANN001
    make_service, app_paths: AppPaths, other_drive: Path, monkeypatch
) -> None:
    root = app_paths.downloads_dir
    svc = make_service(
        other_places=[OtherPlace(path=str(other_drive), name="Manuals", extensions=[".pdf"], when="now")]
    )
    _write(root / "drill.pdf", b"drill manual")
    real = fs_ops.shutil.copy2

    def _copy(src: str, staged: str) -> None:
        real(src, staged)
        _write(Path(staged).parents[2] / "drill.pdf", b"drill manual")  # someone else put it there first

    monkeypatch.setattr(fs_ops.shutil, "copy2", _copy)
    rec = svc.scan_top_level_now(settle_seconds=0.0)["moved"][0]
    assert rec["is_duplicate"] is True
    assert list(_tree(root)) == [Path(rec["dest_path"]).relative_to(root.resolve()).as_posix()]
    assert list(_tree(other_drive).values()) == [b"drill manual"] and ".staging" not in _dirs(other_drive)


# ---------------------------------------------------------------------------
# An extra folder that can't be read never holds up the others
# ---------------------------------------------------------------------------
def test_a_folder_that_cannot_be_listed_is_skipped(make_service, app_paths: AppPaths, tmp_path: Path, monkeypatch) -> None:  # noqa: ANN001
    root = app_paths.downloads_dir
    desk = tmp_path / "Desk"
    desk.mkdir()
    svc = make_service(extra_watch_folders=[str(desk)])
    assert len(svc.watch_roots()) == 2
    _write(root / "letter.pdf")
    real = Path.iterdir

    def _iterdir(self: Path):  # noqa: ANN202
        if self == desk.resolve():
            raise PermissionError(errno.EACCES, "Access is denied", str(self))
        return real(self)

    monkeypatch.setattr(Path, "iterdir", _iterdir)
    assert len(svc.scan_top_level_now(settle_seconds=0.0)["moved"]) == 1


# ---------------------------------------------------------------------------
# What the person is told
# ---------------------------------------------------------------------------
def test_undo_says_which_drive_to_plug_in(v3_qapp) -> None:  # noqa: ANN001
    from download_sorter.activity import unplugged_sentence
    from download_sorter.ui.main_window import MainWindow

    assert unplugged_sentence([]) == ""
    assert (
        unplugged_sentence(["E:\\Manuals\\drill.pdf"])
        == "1 file is on a drive that isn't connected (E:). Plug it in, then undo again from Activity."
    )
    assert (
        unplugged_sentence(["E:\\a.pdf", "e:\\b.pdf", "\\\\nas\\files\\c.pdf"])
        == "3 files are on drives that aren't connected (E: and \\\\nas\\files). Connect them, then undo again from Activity."
    )
    note = MainWindow._undo_notes({"unreachable": ["E:\\a.pdf"], "orphaned": 0})
    assert "isn't connected (E:)" in note


def test_the_window_offers_undo_again_once_the_drive_is_back(make_service, app_paths: AppPaths, v3_qapp, monkeypatch) -> None:  # noqa: ANN001
    from download_sorter.ui.main_window import MainWindow

    svc = make_service()
    _write(app_paths.downloads_dir / "drill.pdf")
    rec = svc.scan_top_level_now(settle_seconds=0.0)["moved"][0]
    win = MainWindow(svc)
    shown: list[tuple[str, dict]] = []
    monkeypatch.setattr(win.banner, "show_message", lambda text, **k: shown.append((text, k)))
    notices: list[str] = []
    win.folders_tab.notice.connect(lambda text, _undo: notices.append(text))
    monkeypatch.setattr(fs_ops, "drive_is_missing", lambda p: True)
    gone = Path(rec["dest_path"]).rename(app_paths.data_dir / "drill.pdf")

    win._undo_batches([rec["batch_id"]])
    assert "isn't connected" in shown[-1][0] and shown[-1][1]["action_text"] == "Try again"
    win.folders_tab.undo_batch(rec["batch_id"])
    assert "isn't connected" in notices[-1]

    gone.rename(rec["dest_path"])
    shown[-1][1]["action"]() if "action" in shown[-1][1] else win._undo_batches([rec["batch_id"]])
    assert (app_paths.downloads_dir / "drill.pdf").is_file()


def test_the_window_says_when_the_recycle_bin_refused(make_service, v3_qapp, monkeypatch) -> None:  # noqa: ANN001
    from download_sorter.ui.main_window import MainWindow

    win = MainWindow(make_service())
    shown: list[str] = []
    monkeypatch.setattr(win.banner, "show_message", lambda text, **k: shown.append(text))
    refused = [{"path": "C:\\d\\a.pdf", "error": fs_ops.RECYCLE_REFUSED}]
    win._after_delete_sim_files({"deleted": [], "skipped_locked": [], "failed": refused, "freed_bytes": 0})
    assert shown == ["1 file stayed where it is: Windows could not move it to the Recycle Bin."]
    win._after_delete_sim_files({"deleted": ["x"], "skipped_locked": [], "failed": refused * 2, "freed_bytes": 10, "recycled": True})
    assert "2 files stayed where they are" in shown[-1] and shown[-1].startswith("Moved 1 file(s)")
