"""Files a Premiere Pro or After Effects project uses are never moved out from under it.

Dec 2026: beta testers' Adobe projects lost their media because sorting moved clips
out of Downloads. The projects here are stand-ins written the way the two apps keep a
clip's location: gzipped XML for Premiere Pro, a JSON record in a binary file for
After Effects.
"""

from __future__ import annotations

import gzip
import json
import os
import time
from html import escape
from pathlib import Path

import pytest

from download_sorter import adobe_projects as ap
from download_sorter import folder_designer as fd
from download_sorter.activity import project_files_sentence
from download_sorter.config import Config, save_config
from download_sorter.paths import AppPaths
from download_sorter.service import SorterService


def _old(path: Path, data: bytes = b"x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    past = time.time() - 3600
    os.utime(path, (past, past))
    return path


def premiere(path: Path, *used: str | Path) -> Path:
    media = "".join(f"<Media><ActualMediaFilePath>{escape(str(u))}</ActualMediaFilePath></Media>" for u in used)
    return _old(path, gzip.compress(f'<?xml version="1.0"?><PremiereData Version="3">{media}</PremiereData>'.encode()))


def after_effects(path: Path, *used: str | Path) -> Path:
    body = b"RIFX\x00\x00\x10\x00Egg!"
    for u in used:
        record = json.dumps({"fullpath": str(u), "platform": 1, "target_is_folder": False}, separators=(",", ":"))
        body += b"LIST\x00\x00\x01\x00Als2alas\x00\x00\x00\xf0" + record.encode() + b"\x00\xff\xfe"
    return _old(path, body)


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


# ------------------------------------------------------------------ reading a project


def test_reads_windows_paths_as_both_apps_write_them(tmp_path: Path) -> None:
    clip = r"C:\Users\José & Co\Downloads\broll (2).mp4"
    share = r"\\studio\media\take 1.mov"
    assert ap.read_used_paths(premiere(tmp_path / "a.prproj", clip, share)) == [clip, share]
    assert ap.read_used_paths(after_effects(tmp_path / "b.aep", clip, share)) == [clip, share]
    extended = "\\\\?\\" + clip
    assert clip in ap.read_used_paths(premiere(tmp_path / "c.prproj", extended))


def test_a_folder_whose_name_looks_like_an_escape_is_read_as_written(tmp_path: Path) -> None:
    clip = r"C:\new\users\table\u0041.mp4"
    assert ap.read_used_paths(premiere(tmp_path / "a.prproj", clip)) == [clip]


def test_paths_split_between_two_reads_are_whole(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    clips = [rf"C:\Users\x\Downloads\clip number {n}.mp4" for n in range(400)]
    path = premiere(tmp_path / "a.prproj", *clips)
    monkeypatch.setattr(ap, "_CHUNK", 1024)
    monkeypatch.setattr(ap, "_OVERLAP", 300)
    assert ap.read_used_paths(path) == clips


def test_a_project_cut_short_is_not_believed(tmp_path: Path) -> None:
    path = premiere(tmp_path / "a.prproj", *[rf"C:\d\{os.urandom(8).hex()}.mp4" for _ in range(200)])
    whole = path.read_bytes()
    path.write_bytes(whole[: len(whole) // 2])
    with pytest.raises(ValueError):
        ap.read_used_paths(path)


# ------------------------------------------------------------------ sorting leaves them alone


@pytest.mark.parametrize("make, name", [(premiere, "Wedding.prproj"), (after_effects, "Titles.aep")])
@pytest.mark.parametrize("automatic", [True, False])
def test_files_a_project_uses_stay_and_others_are_sorted(svc, root: Path, make, name: str, automatic: bool) -> None:
    used = [_old(root / n, n.encode()) for n in ("intro.mp4", "logo.png", "music.mp3")]
    free = _old(root / "other.mp4", b"other")
    project = make(root / "My edit" / name, *used)
    before = project.read_bytes()

    res = svc.scan_top_level_now(automatic=automatic)

    assert all(p.is_file() for p in used)
    assert not free.exists() and len(res["moved"]) == 1
    assert res["kept_for_projects"] == {str(project): 3}
    assert project.read_bytes() == before


def test_tidy_review_plan_cannot_move_a_used_file(svc, root: Path) -> None:
    clip = _old(root / "intro.mp4")
    premiere(root / "My edit" / "Wedding.prproj", clip)
    res = svc.tidy_planned({str(clip): "Videos"})
    assert clip.is_file() and not res["moved"]


def test_a_loose_project_file_stays_unless_a_folder_asks_for_it(svc, root: Path) -> None:
    project = premiere(root / "Edit.prproj")
    comp = after_effects(root / "Comp.aep")
    lock = _old(root / "Edit.prlock")
    svc.scan_top_level_now()
    assert project.is_file() and comp.is_file() and lock.is_file()

    cfg = Config.from_dict(svc.config.to_dict())
    cfg.category_map[".aep"] = cfg.category_map[".prproj"] = "Videos"
    svc.update_config(cfg)
    svc.scan_top_level_now()
    assert not comp.exists()
    assert project.is_file(), "open in Premiere Pro: its lock file is next to it"
    lock.unlink()
    svc.scan_top_level_now()
    assert not project.exists()


def test_turned_off_everything_sorts_as_before(svc, root: Path) -> None:
    clip = _old(root / "intro.mp4")
    premiere(root / "My edit" / "Wedding.prproj", clip)
    cfg = Config.from_dict(svc.config.to_dict())
    cfg.protect_adobe_projects = False
    svc.update_config(cfg)
    svc.scan_top_level_now()
    assert not clip.exists()


def test_planned_moves_say_which_project_uses_the_file(svc, root: Path) -> None:
    clip = _old(root / "intro.mp4")
    premiere(root / "My edit" / "Wedding.prproj", clip)
    svc.refresh_project_uses()
    plan = svc.plan_fill("Videos")
    assert not plan.moves
    assert [m.hold for m in plan.held] == ["Used by the Premiere Pro project “Wedding”"]


# ------------------------------------------------------------------ finding projects


def test_projects_outside_downloads_are_found(svc, root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home, roaming, away = tmp_path / "home", tmp_path / "roaming", tmp_path / "drive"
    monkeypatch.setattr(ap, "_home", lambda: home)
    monkeypatch.setattr(ap, "_roaming", lambda: roaming)
    clips = [_old(root / f"{n}.mp4", n.encode()) for n in ("walk", "shortcut", "premiere", "effects", "backup")]
    # In Documents.
    premiere(home / "Documents" / "Edits" / "2026" / "Walk.prproj", clips[0])
    # Elsewhere, but opened lately: a Windows shortcut holds the path as UTF-16.
    link = premiere(away / "Shortcut.prproj", clips[1])
    _old(roaming / "Microsoft/Windows/Recent/Shortcut.prproj.lnk", b"L\x00\x01" + b'\x00"\x00' + str(link).encode("utf-16-le") + b"\x00\x00")
    # In the apps' own lists.
    listed = premiere(away / "Listed.prproj", clips[2])
    _old(
        home / "Documents/Adobe/Premiere Pro/26.0/Profile-me/Adobe Premiere Pro Prefs",
        f"<BE.Prefs.MRU.Document.0>{listed}</BE.Prefs.MRU.Document.0>".encode(),
    )
    comp = after_effects(away / "Comp.aep", clips[3])
    _old(roaming / "Adobe/After Effects/26.0/Prefs.txt", f'"MRU Project Path ID # 0" = "{comp}"'.encode())
    # A copy Premiere Pro made itself says nothing about what is in use now.
    premiere(home / "Documents" / "Edits" / "Adobe Premiere Pro Auto-Save" / "Walk-1.prproj", clips[4])

    svc.refresh_project_uses()
    assert [bool(svc.project_using(c)) for c in clips] == [True, True, True, True, False]


def test_a_new_save_is_noticed_and_a_removed_clip_is_let_go(svc, root: Path) -> None:
    one, two = _old(root / "one.mp4", b"1"), _old(root / "two.mp4", b"2")
    project = premiere(root / "My edit" / "Wedding.prproj", one)
    svc.refresh_project_uses()
    premiere(project, two)
    later = time.time() - 600
    os.utime(project, (later, later))
    svc.refresh_project_uses()
    assert not svc.project_using(one) and svc.project_using(two) == str(project)


def test_remembered_while_the_project_is_away(app_paths: AppPaths, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    clip = _old(root / "intro.mp4")
    project = premiere(root / "My edit" / "Wedding.prproj", clip)
    ap.AdobeProjects(app_paths.data_dir).refresh([root])
    project.unlink()

    index = ap.AdobeProjects(app_paths.data_dir)
    index.refresh([root])
    assert index.user_of(clip) == str(project), "apps replace the file while they save it"

    real = time.time
    monkeypatch.setattr(ap.time, "time", lambda: real() + ap.FORGET_AFTER_SECONDS + 60)
    index.refresh([root])
    assert index.user_of(clip) == ""


def test_an_unplugged_drive_never_frees_its_files(app_paths: AppPaths, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    clip = _old(root / "intro.mp4")
    project = premiere(root / "My edit" / "Wedding.prproj", clip)
    ap.AdobeProjects(app_paths.data_dir).refresh([root])
    project.unlink()
    index = ap.AdobeProjects(app_paths.data_dir)
    monkeypatch.setattr(ap.os.path, "isdir", lambda _p: False)
    real = time.time
    monkeypatch.setattr(ap.time, "time", lambda: real() + 90 * 86400)
    index.refresh([root])
    index.refresh([root])
    assert index.user_of(clip) == str(project)


def test_a_damaged_project_or_state_file_never_stops_sorting(app_paths: AppPaths, svc, root: Path) -> None:
    _old(root / "My edit" / "Broken.prproj", b"\x1f\x8bnot really gzip")
    free = _old(root / "other.mp4")
    svc.scan_top_level_now()
    assert not free.exists()
    (app_paths.data_dir / "adobe_projects.json").write_text('{"version": 1, "projects": [{"path": 3}, 7]}', encoding="utf-8")
    assert ap.AdobeProjects(app_paths.data_dir).user_of(free) == ""


# ------------------------------------------------------------------ folder changes ask first


def test_folder_changes_know_which_projects_they_would_break(svc, root: Path) -> None:
    clips = [_old(root / "Videos" / n) for n in ("a.mp4", "b.mp4")]
    gone = root / "Videos" / "gone.mp4"
    project = premiere(root / "My edit" / "Wedding.prproj", *clips, gone)
    svc.refresh_project_uses()
    assert svc.project_uses_in(["Videos"]) == [ap.FolderUse(str(project), 2)]
    assert svc.project_uses_in(["Images"]) == []
    text = ap.uses_sentence(svc.project_uses_in(["Videos"]))
    assert text.startswith("The Premiere Pro project “Wedding” uses 2 files in here.")


def test_renaming_a_folder_asks_first_and_no_means_no(app_paths: AppPaths, v3_qapp, monkeypatch) -> None:
    from download_sorter.ui.main_window import MainWindow

    root = app_paths.downloads_dir
    cfg = Config.new_install()
    cfg.tutorial_completed = True
    save_config(cfg, app_paths)
    clip = _old(root / "Videos" / "a.mp4")
    premiere(root / "My edit" / "Wedding.prproj", clip)
    svc = SorterService(app_paths)
    win = MainWindow(svc)
    try:
        svc.refresh_project_uses()
        asked: list[str] = []
        answer = {"yes": False}
        monkeypatch.setattr(win.folders_tab, "confirm", lambda _t, text: asked.append(text) or answer["yes"])
        ran: list[object] = []
        monkeypatch.setattr(win, "_run_folder_disk_change", ran.append)
        win.folders_tab.disk_change_requested.disconnect()
        win.folders_tab.disk_change_requested.connect(ran.append)

        assert win.folders_tab.apply(lambda c: fd.rename_folder(c, "Videos", "Clips")) is False
        assert len(asked) == 1 and "Wedding" in asked[0]
        assert not ran and "Videos" in {n.name for n in fd.working_architecture(svc.config).nodes}

        answer["yes"] = True
        assert win.folders_tab.apply(lambda c: fd.rename_folder(c, "Videos", "Clips")) is True
        assert len(ran) == 1

        assert win.folders_tab.apply(lambda c: fd.rename_folder(c, "Images", "Pictures")) is True
        assert len(asked) == 2, "a folder no project uses is renamed without a question"
    finally:
        win.close()
        svc.stop(timeout=1.0)


def test_the_note_after_a_sort_says_why_files_stayed() -> None:
    assert project_files_sentence({}) == project_files_sentence(None) == ""
    assert project_files_sentence({"/x/Wedding.prproj": 1}) == (
        "1 file stayed because the Premiere Pro project “Wedding” uses it."
    )
    assert project_files_sentence({"/x/Wedding.prproj": 2, "/x/Titles.aep": 1}) == (
        "3 files stayed because 2 Adobe projects use them."
    )


def test_setting_is_on_and_is_remembered() -> None:
    assert Config().protect_adobe_projects is True
    assert Config.from_dict({}).protect_adobe_projects is True
    cfg = Config(protect_adobe_projects=False)
    assert Config.from_dict(cfg.to_dict()).protect_adobe_projects is False


def test_combining_a_folder_kept_twice_leaves_used_files(svc, root: Path, tmp_path: Path) -> None:
    keep, other = root / "Holiday", tmp_path / "Documents" / "Holiday"
    _old(keep / "same.txt")
    clip, free = _old(other / "clip.mp4", b"clip"), _old(other / "free.mp4", b"free")
    premiere(root / "My edit" / "Wedding.prproj", clip)
    res = svc.combine_twin_folders(str(keep), str(other))
    assert clip.is_file() and (keep / "free.mp4").is_file() and not free.exists()
    assert [s["why"] for s in res["skipped"]] == ["Used by the Premiere Pro project “Wedding”"]
