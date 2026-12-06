"""Other places (folders outside Downloads) and Downloads as an inbox.

Only temporary folders are used. Every check looks at the files on disk and what
Undo puts back, never only at a return value.
"""

from __future__ import annotations

import os
from pathlib import Path
import time

import pytest

from download_sorter import other_places as op
from download_sorter.config import Config, save_config
from download_sorter.paths import AppPaths
from download_sorter.service import SorterService

DAY = 86400.0


@pytest.fixture(autouse=True)
def _test_folders_like_a_users_own(monkeypatch: pytest.MonkeyPatch) -> None:
    """pytest's tmp_path sits in AppData\\Local\\Temp on Windows, which a place may
    never be, and a file made by a test can't be backdated to an older creation time.
    So here AppData isn't a system folder and only the change time says when a file
    arrived. (The AppData refusal has its own test.)"""
    for var in ("APPDATA", "LOCALAPPDATA"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(op, "created_at", lambda st: 0.0)


def _write(path: Path, data: bytes = b"data", age: float = 120.0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    t = time.time() - age
    os.utime(path, (t, t))
    return path


def _tree(root: Path) -> dict[str, bytes]:
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file() and ".staging" not in p.parts
    }


def _service(app_paths: AppPaths, cfg: Config) -> SorterService:
    cfg.watch_folder = str(app_paths.downloads_dir)
    save_config(cfg, app_paths)
    return SorterService(app_paths)


# --- settings -------------------------------------------------------------------


def test_places_and_inbox_round_trip_through_settings(tmp_path: Path) -> None:
    lib = tmp_path / "3D-Library"
    lib.mkdir()
    cfg = Config(
        other_places=[{"path": str(lib), "extensions": ["STL", ".3mf", "stl"], "when": "later"}],
        inbox_enabled=True,
        inbox_days=9999,
    )
    back = Config.from_dict(cfg.to_dict())
    assert len(back.other_places) == 1
    place = back.other_places[0]
    assert isinstance(place, op.OtherPlace)
    assert place.name == "3D-Library"
    assert place.extensions == [".stl", ".3mf"]
    assert place.when == op.WHEN_LATER
    assert back.inbox_enabled is True
    assert back.inbox_days == op.MAX_INBOX_DAYS


def test_new_setups_have_no_places_and_the_inbox_off() -> None:
    cfg = Config()
    assert cfg.other_places == []
    assert cfg.inbox_enabled is False
    assert cfg.inbox_days == 30


def test_the_same_folder_is_only_one_place(tmp_path: Path) -> None:
    lib = tmp_path / "Lib"
    lib.mkdir()
    cfg = Config(other_places=[{"path": str(lib)}, {"path": str(lib) + os.sep}])
    assert len(cfg.other_places) == 1


# --- where a place may be -------------------------------------------------------


def test_a_place_must_be_an_existing_folder_outside_downloads(tmp_path: Path) -> None:
    downloads = tmp_path / "Downloads"
    (downloads / "Inside").mkdir(parents=True)
    ok = tmp_path / "Library"
    ok.mkdir()
    assert op.check_place_folder(str(ok), downloads) == ""
    assert "isn't there" in op.check_place_folder(str(tmp_path / "Nope"), downloads)
    assert "inside Downloads" in op.check_place_folder(str(downloads / "Inside"), downloads)
    assert "inside Downloads" in op.check_place_folder(str(downloads), downloads)
    assert "holds Downloads" in op.check_place_folder(str(tmp_path), downloads)
    assert "whole drive" in op.check_place_folder(os.path.abspath(os.sep), downloads)
    assert "already one of your other places" in op.check_place_folder(str(ok), downloads, others=[str(ok)])
    assert op.check_place_folder("", downloads) == "Pick a folder."
    assert "full path" in op.check_place_folder("relative/folder", downloads)
    # Checking never makes the folder.
    assert not (tmp_path / "Nope").exists()


def test_which_files_a_place_takes(tmp_path: Path) -> None:
    place = op.OtherPlace(
        path=str(tmp_path),
        extensions=["stl"],
        keywords=["receipt"],
        domains=["https://www.printables.com/model/1"],
        from_folder="3D Models",
    )
    assert op.place_takes(place, "benchy.STL")
    assert op.place_takes(place, "Amazon receipt 2291.pdf")
    assert op.place_takes(place, "thing.zip", source_url="https://media.printables.com/x.zip")
    assert op.place_takes(place, "bracket.step", folder="3D Models\\STEP")
    assert not op.place_takes(place, "bracket.step", folder="Documents")
    assert not op.place_takes(place, "notes.txt")
    place.enabled = False
    assert not op.place_takes(place, "benchy.stl")


def test_place_sentence_reads_plainly(tmp_path: Path) -> None:
    place = op.OtherPlace(path=str(tmp_path / "Bills"), keywords=["receipt", "invoice"], when="now")
    assert place.layout == op.LAYOUT_FLAT  # words: straight in
    assert op.place_sentence(place) == "Files named with “receipt”, “invoice” go here right away."
    later = op.OtherPlace(path=str(tmp_path / "Lib"), extensions=[".stl", ".3mf"], when="later")
    assert later.layout == op.LAYOUT_KEEP  # kinds of files: keep their folders
    assert op.place_sentence(later, 30) == "STL, 3MF files go here once unused for 30 days in Downloads."


def test_the_most_specific_place_wins(tmp_path: Path) -> None:
    lib = op.OtherPlace(path=str(tmp_path / "Lib"), extensions=[".stl", ".pdf"], name="3D Library")
    school = op.OtherPlace(path=str(tmp_path / "School"), keywords=["IME4030"], name="IME4030")
    prints = op.OtherPlace(path=str(tmp_path / "Prints"), domains=["printables.com"], name="Printables")
    whole = op.OtherPlace(path=str(tmp_path / "Whole"), from_folder="Documents", name="Whole")
    places = [lib, whole, school, prints]
    assert op.best_place(places, "IME4030 bracket.stl") is school  # a word beats a kind of file
    assert op.best_place(places, "IME4030 bracket.stl", source_url="https://www.printables.com/m/1") is prints
    assert op.best_place(places, "notes.pdf", folder="Documents") is lib  # a kind of file beats a whole folder
    assert op.best_place(places, "notes.txt", folder="Documents") is whole
    assert op.best_place(places, "notes.txt") is None
    # A file whose closest place is a later one is not sent anywhere right away.
    school.when = op.WHEN_LATER
    cfg = Config(other_places=[lib, school], inbox_enabled=True)
    assert op.place_for(cfg, "IME4030 bracket.stl", when=op.WHEN_NOW) is None
    cfg.inbox_enabled = False  # later places are out of use while the inbox is off
    assert op.place_for(cfg, "IME4030 bracket.stl", when=op.WHEN_NOW) is lib


def test_how_files_are_laid_out_in_a_place(tmp_path: Path) -> None:
    keep = op.OtherPlace(path=str(tmp_path), extensions=[".step"], layout="keep")
    assert op.place_subpath(keep, "3D Models\\STEP", "a.step") == ["STEP", "a.step"]
    assert op.place_subpath(keep, "3D Models", "a.step") == ["a.step"]
    assert op.place_subpath(keep, "", "a.step") == ["a.step"]
    from_folder = op.OtherPlace(path=str(tmp_path), from_folder="3D Models\\CAD", layout="keep")
    assert op.place_subpath(from_folder, "3D Models\\CAD\\Fusion 360", "a.f3d") == ["Fusion 360", "a.f3d"]
    flat = op.OtherPlace(path=str(tmp_path), extensions=[".step"], layout="flat")
    assert op.place_subpath(flat, "3D Models\\STEP", "a.step") == ["a.step"]
    month = op.OtherPlace(path=str(tmp_path), extensions=[".step"], layout="month")
    when = time.mktime((2026, 12, 6, 12, 0, 0, 0, 0, -1))
    assert op.place_subpath(month, "3D Models", "a.step", when=when) == ["2026-12", "a.step"]
    assert op.place_subpath(keep, "..\\..\\Windows", "a.step") == ["a.step"]  # never steps out


def test_onedrive_note_only_when_onedrive_is_off() -> None:
    path = r"C:\Users\me\OneDrive\Documents\Bills"
    assert op.onedrive_note(path, True) == ""
    assert op.onedrive_note(path, None) == ""
    assert "isn't running" in op.onedrive_note(path, False)
    assert op.onedrive_note(r"D:\3D-Library", False) == ""


# --- right away -------------------------------------------------------------------


def test_a_new_download_goes_straight_to_its_place_and_undo_brings_it_back(app_paths: AppPaths, tmp_path: Path) -> None:
    lib = tmp_path / "D-drive" / "3D-Library"
    lib.mkdir(parents=True)
    svc = _service(app_paths, Config(other_places=[{"path": str(lib), "extensions": [".stl"], "when": "now", "layout": "flat"}]))
    downloads = app_paths.downloads_dir
    f = _write(downloads / "benchy.stl", b"solid benchy")
    doc = _write(downloads / "notes.pdf", b"%PDF notes")

    res = svc._process_paths([f, doc], settle_seconds=0)

    assert (lib / "benchy.stl").read_bytes() == b"solid benchy"
    assert not f.exists()
    assert not (downloads / "notes.pdf").exists()  # the PDF sorted inside Downloads as usual
    assert any(p.name == "notes.pdf" for p in downloads.rglob("*.pdf"))
    rec = next(r for r in res["moved"] if r["filename"] == "benchy.stl")
    assert "Sent to 3D-Library" in rec["reason"]

    undo = svc.undo_batch_id(res["batch_id"])
    assert undo["restored"] == 2
    assert f.read_bytes() == b"solid benchy"
    assert not (lib / "benchy.stl").exists()
    assert lib.is_dir()  # the place itself is never removed


def test_an_unreachable_place_lets_the_file_wait_in_downloads(app_paths: AppPaths, tmp_path: Path) -> None:
    lib = tmp_path / "Unplugged" / "3D-Library"  # the drive is not there
    svc = _service(app_paths, Config(other_places=[{"path": str(lib), "extensions": [".stl"], "when": "now", "layout": "flat"}]))
    downloads = app_paths.downloads_dir
    f = _write(downloads / "benchy.stl", b"solid benchy")

    svc._process_paths([f], settle_seconds=0)

    assert not lib.exists()  # never made
    waiting = [p for p in downloads.rglob("benchy.stl")]
    assert len(waiting) == 1 and waiting[0] != f  # sorted into its Downloads folder

    # Once the drive is back, the file is ready to move on at once.
    lib.mkdir(parents=True)
    ready = svc.find_ready_to_move_on()
    assert [Path(r.src).name for r in ready] == ["benchy.stl"]
    out = svc.move_on_to_places(ready)
    assert out["moved_count"] == 1
    assert (lib / "benchy.stl").read_bytes() == b"solid benchy"


def test_a_duplicate_of_a_file_already_in_the_place_never_replaces_it(app_paths: AppPaths, tmp_path: Path) -> None:
    lib = tmp_path / "Lib"
    _write(lib / "benchy.stl", b"the original")
    svc = _service(app_paths, Config(other_places=[{"path": str(lib), "extensions": [".stl"], "layout": "flat"}]))
    f = _write(app_paths.downloads_dir / "benchy.stl", b"a different benchy")

    svc._process_paths([f], settle_seconds=0)

    assert (lib / "benchy.stl").read_bytes() == b"the original"
    assert sorted(p.name for p in lib.iterdir()) == ["benchy (2).stl", "benchy.stl"]
    assert (lib / "benchy (2).stl").read_bytes() == b"a different benchy"


# --- Downloads as an inbox ----------------------------------------------------------


def test_later_places_wait_for_the_inbox_and_the_days(app_paths: AppPaths, tmp_path: Path) -> None:
    lib = tmp_path / "Lib"
    lib.mkdir()
    cfg = Config(other_places=[{"path": str(lib), "from_folder": "3D Models", "when": "later"}], inbox_days=30)
    svc = _service(app_paths, cfg)
    downloads = app_paths.downloads_dir
    old = _write(downloads / "3D Models" / "old.3mf", b"old", age=40 * DAY)
    _write(downloads / "3D Models" / "new.3mf", b"new", age=2 * DAY)
    _write(downloads / "Documents" / "old.pdf", b"pdf", age=40 * DAY)

    assert svc.find_ready_to_move_on() == []  # inbox is off

    cfg = svc.config
    cfg.inbox_enabled = True
    svc.update_config(cfg)
    ready = svc.find_ready_to_move_on()
    assert [r.src for r in ready] == [str(old)]
    assert ready[0].age_days >= 39
    assert ready[0].rel_folder == "3D Models"

    # New downloads that match a later place still sort into Downloads first.
    f = _write(downloads / "fresh.3mf", b"fresh")
    svc._process_paths([f], settle_seconds=0)
    assert not (lib / "fresh.3mf").exists()


def test_moving_on_runs_only_what_was_listed_and_has_one_undo(app_paths: AppPaths, tmp_path: Path) -> None:
    lib = tmp_path / "Lib"
    lib.mkdir()
    cfg = Config(other_places=[{"path": str(lib), "extensions": [".stl"], "when": "later", "layout": "flat"}], inbox_enabled=True)
    svc = _service(app_paths, cfg)
    downloads = app_paths.downloads_dir
    a = _write(downloads / "3D Models" / "a.stl", b"aaa", age=45 * DAY)
    b = _write(downloads / "3D Models" / "b.stl", b"bbb", age=45 * DAY)
    gone = _write(downloads / "3D Models" / "gone.stl", b"ccc", age=45 * DAY)
    ready = svc.find_ready_to_move_on()
    assert len(ready) == 3

    # After the list was made: one file changes, one is deleted by the person, a new one arrives.
    b.write_bytes(b"changed after the list")
    gone.unlink()
    _write(downloads / "3D Models" / "late.stl", b"late", age=45 * DAY)
    before = _tree(downloads)

    out = svc.move_on_to_places(ready)

    assert out["moved_count"] == 1
    assert (lib / "a.stl").read_bytes() == b"aaa"
    whys = {Path(s["src"]).name: s["why"] for s in out["skipped"]}
    assert whys == {"b.stl": "It changed after the list was made.", "gone.stl": "It is no longer there."}
    assert (downloads / "3D Models" / "late.stl").exists()  # never added afterwards

    svc.undo_batch_id(out["batch_id"])
    assert _tree(downloads) == before
    assert a.read_bytes() == b"aaa"
    assert list(lib.iterdir()) == []


def test_moving_on_never_makes_a_missing_place(app_paths: AppPaths, tmp_path: Path) -> None:
    lib = tmp_path / "Lib"
    lib.mkdir()
    cfg = Config(other_places=[{"path": str(lib), "extensions": [".stl"]}])
    svc = _service(app_paths, cfg)
    f = _write(app_paths.downloads_dir / "3D Models" / "a.stl", b"aaa")
    ready = svc.find_ready_to_move_on()
    assert len(ready) == 1
    lib.rmdir()  # unplugged before Move was pressed

    out = svc.move_on_to_places(ready)

    assert out["moved_count"] == 0
    assert "can't be reached" in out["skipped"][0]["why"]
    assert not lib.exists()
    assert f.read_bytes() == b"aaa"


def test_ready_list_skips_projects_and_duplicates(app_paths: AppPaths, tmp_path: Path) -> None:
    lib = tmp_path / "Lib"
    lib.mkdir()
    svc = _service(app_paths, Config(other_places=[{"path": str(lib), "extensions": [".stl"]}]))
    downloads = app_paths.downloads_dir
    _write(downloads / "Projects" / "Drone" / "frame.stl")
    _write(downloads / "Duplicates" / "2026-12" / "frame.stl")
    _write(downloads / "Code" / "repo" / ".git" / "HEAD")
    _write(downloads / "Code" / "repo" / "part.stl")
    keep = _write(downloads / "3D Models" / "frame.stl")
    assert [r.src for r in svc.find_ready_to_move_on()] == [str(keep)]


def test_keep_layout_keeps_the_folder_it_sorted_into(app_paths: AppPaths, tmp_path: Path) -> None:
    lib = tmp_path / "Lib"
    lib.mkdir()
    svc = _service(app_paths, Config(other_places=[{"path": str(lib), "from_folder": "3D Models", "layout": "keep"}]))
    downloads = app_paths.downloads_dir
    f = _write(downloads / "3D Models" / "STEP" / "bracket.step", b"step")
    _write(downloads / "3D Models" / "loose.3mf", b"3mf", age=10 * DAY)  # past the slicer's hold
    ready = svc.find_ready_to_move_on()
    out = svc.move_on_to_places(ready)
    assert out["moved_count"] == 2
    assert (lib / "STEP" / "bracket.step").read_bytes() == b"step"
    assert (lib / "loose.3mf").read_bytes() == b"3mf"
    svc.undo_batch_id(out["batch_id"])
    assert f.read_bytes() == b"step"


def test_files_kept_in_downloads_and_recently_used_files_are_not_offered(app_paths: AppPaths, tmp_path: Path) -> None:
    lib = tmp_path / "Lib"
    lib.mkdir()
    downloads = app_paths.downloads_dir
    kept = _write(downloads / "3D Models" / "kept.stl", age=60 * DAY)
    opened = _write(downloads / "3D Models" / "opened.stl", age=60 * DAY)
    os.utime(opened, (time.time() - DAY, time.time() - 60 * DAY))  # opened yesterday, unchanged for 60 days
    old = _write(downloads / "3D Models" / "old.stl", age=60 * DAY)
    os.utime(old, (time.time() - 60 * DAY, time.time() - 60 * DAY))
    cfg = Config(
        other_places=[{"path": str(lib), "extensions": [".stl"], "when": "later"}],
        inbox_enabled=True,
        inbox_keep=[str(kept)],
    )
    svc = _service(app_paths, cfg)
    assert [Path(r.src).name for r in svc.find_ready_to_move_on()] == ["old.stl"]


def test_website_places_use_where_the_file_came_from(tmp_path: Path) -> None:
    downloads = tmp_path / "Downloads"
    lib = tmp_path / "Lib"
    lib.mkdir()
    a = _write(downloads / "3D Models" / "a.stl")
    _write(downloads / "3D Models" / "b.stl")
    cfg = Config(other_places=[{"path": str(lib), "domains": ["printables.com"]}])
    urls = {str(a): "https://files.printables.com/a.stl"}
    ready = op.find_ready(cfg, downloads, read_url=lambda p: urls.get(str(p), ""))
    assert [r.src for r in ready] == [str(a)]


def test_add_place_preview_counts_ready_files_and_overlaps(tmp_path: Path) -> None:
    downloads = tmp_path / "Downloads"
    for name, age in (("a.stl", 40), ("b.stl", 40), ("c.stl", 2), ("IME4030 part.stl", 40)):
        _write(downloads / "3D Models" / name, age=age * DAY)
    for d in ("Lib", "School"):
        (tmp_path / d).mkdir()
    school = op.OtherPlace(path=str(tmp_path / "School"), keywords=["IME4030"], name="School")
    cfg = Config(other_places=[school], inbox_days=30)
    lib = op.OtherPlace(path=str(tmp_path / "Lib"), extensions=[".stl"], when="later")
    res = op.preview_counts(cfg, lib, downloads)
    assert res == {"total": 3, "ready": 2, "elsewhere": {"School": 1}}
    from download_sorter.ui.folders.places import preview_line

    line = preview_line(res, lib, 30)
    assert line.startswith("3 files in Downloads match. 2 of them haven’t been used for 30+ days")
    assert "1 more match another place more closely" in line
    assert "“School”" in line


def test_a_copy_to_another_drive_that_comes_out_wrong_leaves_the_original(
    app_paths: AppPaths, tmp_path: Path, monkeypatch  # noqa: ANN001
) -> None:
    import errno
    import shutil

    from download_sorter import fs_ops

    lib = tmp_path / "Lib"
    lib.mkdir()
    svc = _service(app_paths, Config(other_places=[{"path": str(lib), "extensions": [".stl"], "layout": "flat"}]))
    f = _write(app_paths.downloads_dir / "3D Models" / "big.stl", b"x" * 4096)
    ready = svc.find_ready_to_move_on()
    real_commit = fs_ops._commit_no_clobber

    def _cross_drive(src: Path, dest: Path) -> None:
        if ".staging" not in str(src):
            raise OSError(errno.EXDEV, "cross-device link")
        real_commit(src, dest)

    def _short_copy(src: str, dst: str) -> None:
        Path(dst).write_bytes(Path(src).read_bytes()[:100])

    monkeypatch.setattr(fs_ops, "_commit_no_clobber", _cross_drive)
    monkeypatch.setattr(shutil, "copy2", _short_copy)
    out = svc.move_on_to_places(ready)
    assert out["moved_count"] == 0
    assert f.read_bytes() == b"x" * 4096
    assert [p for p in lib.rglob("*") if p.is_file()] == []


def test_appdata_and_program_folders_are_never_a_place(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    appdata = tmp_path / "AppData" / "Local"
    (appdata / "Some App").mkdir(parents=True)
    monkeypatch.setenv("LOCALAPPDATA", str(appdata))
    assert "Windows or your programs use" in op.check_place_folder(str(appdata / "Some App"), downloads)
    assert "Windows or your programs use" in op.check_place_folder(str(appdata), downloads)


def test_a_files_creation_time_counts_as_its_arrival(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    f = _write(tmp_path / "a.stl", age=40 * 86400)
    st = f.stat()
    monkeypatch.setattr(op, "created_at", lambda s: time.time())
    assert op.arrived_at(st) > st.st_mtime + 39 * 86400
