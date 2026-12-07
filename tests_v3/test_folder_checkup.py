"""Folder checkup: the read-only checks behind the "Check my folders" button.

Each SURE finding must rest on a fact the app can check, never make a folder the
person didn't ask for, and remove a place to look. Guesses go to UNSURE (for
Claude), and nothing here may touch the disk.
"""

from __future__ import annotations

import os
from pathlib import Path
import time

import pytest

from download_sorter import checkup as ck
from download_sorter import folder_designer as fd
from download_sorter.cli import main as cli_main
from download_sorter.config import Config

pytestmark = pytest.mark.shipped_defaults

NOW = time.time()
OLD = NOW - 3600


def _make(root: Path, rel: str, mtime: float = OLD) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x")
    os.utime(path, (mtime, mtime))
    return path


def _tree(root: Path) -> list[tuple[str, float]]:
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        for name in dirnames + filenames:
            p = Path(dirpath) / name
            out.append((str(p.relative_to(root)), p.stat().st_mtime))
    return sorted(out)


def _kinds(result: ck.CheckupResult) -> list[tuple[str, str]]:
    return [(f.level, f.kind) for f in result.findings]


def _one(result: ck.CheckupResult, kind: str) -> ck.Finding:
    found = [f for f in result.findings if f.kind == kind]
    assert len(found) == 1, [f.title for f in result.findings]
    return found[0]


def _with_projects(*names: str) -> Config:
    cfg = Config()
    for name in names:
        cfg = fd.add_project(cfg, name, [name.lower()]).config
    return cfg


# --- names ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "a,b",
    [
        ("Pictures", "Images"),
        ("PDFs", "PDF"),
        ("pdf", "PDF Files"),
        ("Videos", "Movies"),
        ("Installers", "Setup"),
        ("3D Models", "3D models"),
        ("Docs", "Documents"),
        ("Images (2)", "images"),
        ("Images - Copy", "Images"),
    ],
)
def test_names_that_mean_the_same_have_one_key(a: str, b: str) -> None:
    assert ck.name_key(a) == ck.name_key(b)


@pytest.mark.parametrize(
    "a,b",
    [("Photos", "Images"), ("Screenshots", "Images"), ("Documents", "Downloads"), ("3D Printing", "3D Models"), ("Class", "Glass")],
)
def test_different_names_stay_different(a: str, b: str) -> None:
    assert ck.name_key(a) != ck.name_key(b)


# --- look-alike folders --------------------------------------------------------


def test_look_alikes_with_the_same_kind_of_file_are_sure(tmp_path: Path) -> None:
    for i in range(4):
        _make(tmp_path, f"Pictures/holiday{i}.jpg")
    _make(tmp_path, "Images/PNG/shot.png")
    _make(tmp_path, "Images/PNG/shot2.png")
    result = ck.run_checkup(tmp_path, Config(), now=NOW)
    f = _one(result, ck.COMBINE)
    assert f.level == ck.SURE and f.can_apply
    # Images is where the rules send pictures, so Pictures goes into it.
    assert f.folders == ("Pictures", "Images")
    assert f.count == 4
    assert "pictures" in f.why


def test_type_folders_must_hold_the_same_type(tmp_path: Path) -> None:
    for i in range(3):
        _make(tmp_path, f"PDFs/bill{i}.pdf")
    _make(tmp_path, "Documents/PDF/manual.pdf")
    result = ck.run_checkup(tmp_path, Config(), now=NOW)
    f = _one(result, ck.COMBINE)
    assert f.folders == ("PDFs", "Documents\\PDF")
    assert "PDF" in f.why


def test_same_name_different_contents_is_only_a_question(tmp_path: Path) -> None:
    _make(tmp_path, "Videos/clip.mp4")
    _make(tmp_path, "Movies/script.pdf")
    _make(tmp_path, "Movies/notes.docx")
    result = ck.run_checkup(tmp_path, Config(), now=NOW)
    assert not result.sure
    f = _one(result, ck.ASK_SAME_NAME)
    assert f.level == ck.UNSURE and not f.can_apply


def test_different_names_with_the_same_files_are_left_alone(tmp_path: Path) -> None:
    """People keep Screenshots apart from Images on purpose: no suggestion either way."""
    for i in range(3):
        _make(tmp_path, f"Screenshots/s{i}.png")
        _make(tmp_path, f"Images/i{i}.png")
    result = ck.run_checkup(tmp_path, Config(), now=NOW)
    assert not [f for f in result.findings if f.kind in (ck.COMBINE, ck.ASK_SAME_NAME)]


def test_projects_other_and_program_folders_are_never_combined(tmp_path: Path) -> None:
    _make(tmp_path, "Projects/Images/a.png")
    _make(tmp_path, "Images/b.png")
    _make(tmp_path, "Other/c.png")
    _make(tmp_path, "Tools/Images/.git")
    _make(tmp_path, "Tools/Images/d.png")
    (tmp_path / "Tools" / "Images" / ".git").unlink()
    (tmp_path / "Tools" / "Images" / ".git").mkdir()
    result = ck.run_checkup(tmp_path, Config(), now=NOW)
    assert not [f for f in result.findings if f.kind == ck.COMBINE]


# --- projects ------------------------------------------------------------------


def test_scattered_project_files_are_gathered_where_the_rules_put_them(tmp_path: Path) -> None:
    _make(tmp_path, "Projects/Lamp/lamp_shade.stl")
    _make(tmp_path, "3D Models/STL/lamp_base.stl")
    _make(tmp_path, "Images/PNG/lamp-render.png")
    _make(tmp_path, "clamp_spec.pdf")  # "lamp" inside another word
    _make(tmp_path, "My own stuff/lamp_idea.png")  # a folder of the person's own: not looked in
    cfg = _with_projects("Lamp")
    result = ck.run_checkup(tmp_path, cfg, now=NOW)
    f = _one(result, ck.GATHER)
    assert f.level == ck.SURE
    assert sorted(f.files) == ["3D Models\\STL\\lamp_base.stl", "Images\\PNG\\lamp-render.png"]
    assert all(d.lower().startswith("projects\\lamp") for d in f.dests)


def test_quiet_projects_are_offered_for_done_and_busy_ones_are_not(tmp_path: Path) -> None:
    _make(tmp_path, "Projects/Lamp/lamp.stl", NOW - 200 * 86400)
    _make(tmp_path, "Projects/Desk/desk.stl", NOW - 10 * 86400)
    cfg = _with_projects("Lamp", "Desk")
    result = ck.run_checkup(tmp_path, cfg, now=NOW)
    f = _one(result, ck.DONE)
    assert f.project == "Lamp" and "200 days" in f.why
    # A shorter wait catches both.
    assert len([x for x in ck.run_checkup(tmp_path, cfg, now=NOW, quiet_days=5).findings if x.kind == ck.DONE]) == 2


def test_a_project_already_done_is_not_offered_again(tmp_path: Path) -> None:
    _make(tmp_path, "Projects/Lamp/lamp.stl", NOW - 200 * 86400)
    cfg = _with_projects("Lamp")
    cfg = fd.set_project_done(cfg, cfg.projects[0].folder, True).config
    result = ck.run_checkup(tmp_path, cfg, now=NOW)
    assert not [f for f in result.findings if f.kind == ck.DONE]


def test_a_file_is_in_one_change_only_and_the_project_wins(tmp_path: Path) -> None:
    for i in range(3):
        _make(tmp_path, f"Pictures/holiday{i}.jpg")
    _make(tmp_path, "Images/PNG/x.png")
    _make(tmp_path, "lamp_photo.jpg")
    _make(tmp_path, "Projects/Lamp/lamp.stl")
    cfg = _with_projects("Lamp")
    result = ck.run_checkup(tmp_path, cfg, now=NOW)
    gathered = {p.lower() for f in result.findings if f.kind == ck.GATHER for p in f.files}
    assert "lamp_photo.jpg" in gathered
    for f in result.findings:
        if f.kind in (ck.COMBINE, ck.LOOSE):
            assert not gathered & {p.lower() for p in f.files}


def test_a_folder_holding_project_files_is_combined_only_after_they_are_gathered(tmp_path: Path) -> None:
    """Combining moves the whole folder on disk, so it would carry a project file along."""
    for i in range(3):
        _make(tmp_path, f"Pictures/holiday{i}.jpg")
    _make(tmp_path, "Pictures/lamp_photo.jpg")
    _make(tmp_path, "Images/PNG/x.png")
    _make(tmp_path, "Projects/Lamp/lamp.stl")
    cfg = fd.add_folder(_with_projects("Lamp"), "Pictures", "").config  # a folder the app sorts into
    assert [f.kind for f in ck.run_checkup(tmp_path, cfg, now=NOW).sure] == [ck.GATHER]
    (tmp_path / "Pictures" / "lamp_photo.jpg").rename(tmp_path / "Projects" / "Lamp" / "lamp_photo.jpg")
    assert [f.kind for f in ck.run_checkup(tmp_path, cfg, now=NOW).sure] == [ck.COMBINE]


def test_a_folder_the_app_sorts_into_is_never_combined_away_into_one_it_does_not(tmp_path: Path) -> None:
    for i in range(3):
        _make(tmp_path, f"Images/PNG/i{i}.png")
        _make(tmp_path, f"Media/Pictures/p{i}.png")
    for i in range(5):
        _make(tmp_path, f"Pictures/x{i}.png")
    cfg = Config()
    result = ck.run_checkup(tmp_path, cfg, now=NOW)
    for f in result.findings:
        if f.kind == ck.COMBINE:
            assert fd.find_node(fd.working_architecture(cfg), f.folders[0]) is None or fd.find_node(
                fd.working_architecture(cfg), f.folders[1]
            ) is not None


# --- loose files ---------------------------------------------------------------


def test_loose_files_count_only_what_the_rules_place_and_what_has_settled(tmp_path: Path) -> None:
    _make(tmp_path, "receipt.pdf")
    _make(tmp_path, "song.mp3")
    _make(tmp_path, "mystery.qqq")  # no rule knows it
    _make(tmp_path, "fresh.pdf", NOW - 5)  # may still be saving
    result = ck.run_checkup(tmp_path, Config(), now=NOW)
    f = _one(result, ck.LOOSE)
    assert sorted(f.files) == ["receipt.pdf", "song.mp3"]
    assert len(f.dests) == len(f.files)


# --- guesses and notes ---------------------------------------------------------


def test_a_mixed_folder_inside_a_type_folder_is_a_question(tmp_path: Path) -> None:
    _make(tmp_path, "3D Models/Kit/kit.stl")
    _make(tmp_path, "3D Models/Kit/kit.png")
    _make(tmp_path, "3D Models/Kit/kit.pdf")
    result = ck.run_checkup(tmp_path, Config(), now=NOW, guess_projects=False)
    f = _one(result, ck.ASK_PROJECT_FOLDER)
    assert f.level == ck.UNSURE and f.folders == ("3D Models\\Kit",)


def test_empty_and_unnamed_folders_are_notes_only(tmp_path: Path) -> None:
    (tmp_path / "Old stuff").mkdir()
    _make(tmp_path, "New folder (2)/a.txt")
    result = ck.run_checkup(tmp_path, Config(), now=NOW)
    empty = _one(result, ck.EMPTY)
    assert empty.level == ck.INFO
    assert empty.removable and empty.can_apply  # offered on the sheet, never ticked for you
    assert _one(result, ck.ODD_NAME).level == ck.INFO
    assert not any(f.can_apply for f in result.info if f.kind != ck.EMPTY)


def test_ask_claude_asks_for_a_tidy_and_adds_only_what_the_checkup_is_unsure_about(tmp_path: Path) -> None:
    _make(tmp_path, "receipt.pdf")
    plain = ck.claude_request(ck.run_checkup(tmp_path, Config(), now=NOW))
    assert "get_folder_tree" in plain and "approve" in plain and "don't make folders" in plain
    assert "wasn't sure" not in plain and "receipt" not in plain
    _make(tmp_path, "Videos/clip.mp4")
    _make(tmp_path, "Movies/script.pdf")
    _make(tmp_path, "New folder/a.txt")
    text = ck.claude_request(ck.run_checkup(tmp_path, Config(), now=NOW))
    assert "Movies and Videos sound alike" in text
    assert "New folder has no real name" in text
    assert "receipt" not in text


def test_the_claude_link_opens_a_new_chat_with_the_text_filled_in() -> None:
    link = ck.claude_link("Tidy my folders & keep 3D Models")
    assert link.startswith("claude://claude.ai/new?q=")
    assert " " not in link and "&" not in link.split("?q=", 1)[1]
    from urllib.parse import unquote

    assert unquote(link.split("?q=", 1)[1]) == "Tidy my folders & keep 3D Models"


# --- safety --------------------------------------------------------------------


def _messy(root: Path) -> Config:
    for i in range(4):
        _make(root, f"Pictures/p{i}.jpg")
    _make(root, "Images/PNG/a.png")
    _make(root, "PDFs/a.pdf")
    _make(root, "Documents/PDF/b.pdf")
    _make(root, "Projects/Lamp/lamp.stl", NOW - 100 * 86400)
    _make(root, "3D Models/STL/lamp_base.stl")
    _make(root, "receipt.pdf")
    _make(root, "Videos/v.mp4")
    _make(root, "Movies/m.pdf")
    (root / "Empty").mkdir()
    return _with_projects("Lamp")


def test_the_checkup_changes_nothing_on_disk(tmp_path: Path) -> None:
    cfg = _messy(tmp_path)
    before = _tree(tmp_path)
    result = ck.run_checkup(tmp_path, cfg, now=NOW)
    assert result.sure  # it did find things to do
    assert _tree(tmp_path) == before


def test_the_same_folders_always_give_the_same_findings(tmp_path: Path) -> None:
    cfg = _messy(tmp_path)
    first = ck.run_checkup(tmp_path, cfg, now=NOW).findings
    second = ck.run_checkup(tmp_path, cfg, now=NOW).findings
    assert first == second


def test_sure_changes_only_use_folders_that_exist_or_were_asked_for(tmp_path: Path) -> None:
    cfg = _messy(tmp_path)
    result = ck.run_checkup(tmp_path, cfg, now=NOW)
    project_folders = {p.folder.lower() for p in cfg.projects}
    for f in result.sure:
        if f.kind == ck.COMBINE:
            assert (tmp_path / f.folders[1].replace("\\", "/")).is_dir()
        elif f.kind in (ck.GATHER, ck.DONE):
            assert f.folders[0].lower() in project_folders


def test_order_is_sure_then_unsure_then_notes(tmp_path: Path) -> None:
    cfg = _messy(tmp_path)
    levels = [lvl for lvl, _ in _kinds(ck.run_checkup(tmp_path, cfg, now=NOW))]
    assert levels == sorted(levels, key=[ck.SURE, ck.UNSURE, ck.INFO].index)


def test_a_huge_folder_stops_early_and_says_so(tmp_path: Path) -> None:
    for i in range(30):
        _make(tmp_path, f"f{i}.pdf")
    result = ck.run_checkup(tmp_path, Config(), now=NOW, max_files=10)
    assert result.capped and result.files_seen == 10
    assert "stopped early" in ck.summary_line(result)


def test_cli_checkup_prints_findings_and_moves_nothing(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = tmp_path / "Downloads"
    _messy(root)
    before = _tree(root)
    code = cli_main(["--checkup", "--watch-dir", str(root), "--data-dir", str(tmp_path / "data")])
    out = capsys.readouterr().out
    assert code == 0
    assert "Nothing was moved" in out and "Combine Pictures into Images" in out
    assert _tree(root) == before


def test_claude_can_read_the_checkup_and_sees_what_it_should_look_at(app_paths) -> None:
    from download_sorter import claude_connection as cc
    from download_sorter.config import load_config, save_config

    root = app_paths.downloads_dir
    _make(root, "Videos/clip.mp4")
    _make(root, "Movies/script.pdf")
    for i in range(3):
        _make(root, f"Pictures/p{i}.jpg")
    _make(root, "Images/a.png")
    cfg = load_config(app_paths)
    cfg.claude_connection_enabled = True
    save_config(cfg, app_paths)
    backend = cc.Backend(app_paths, sender=lambda _c, _p, _t: None, sleep=lambda _s: None, wait_seconds=0)
    assert any(t["name"] == "get_checkup" and t["annotations"]["readOnlyHint"] for t in cc.public_tools())
    before = _tree(root)
    out = cc.call_tool(backend, "get_checkup", {})["structuredContent"]
    assert [r["title"] for r in out["for_you_to_look_at"]] == ["Movies and Videos sound alike"]
    assert [r["kind"] for r in out["the_app_handles_these"]] == [ck.COMBINE]
    assert "approves" in out["how_to_help"]
    assert _tree(root) == before


# --- lessons from a real Downloads folder (dry run, Dec 5) ---------------------


def test_year_and_archive_folders_are_never_combined_with_current_ones(tmp_path: Path) -> None:
    for i in range(3):
        _make(tmp_path, f"3D Models/3D Printing/Models/part{i}.stl")
        _make(tmp_path, f"3D Models/3D Printing/_Archive/2023/Models/old{i}.stl")
        _make(tmp_path, f"3D Models/3D Printing/_Archive/2024/Archives/a{i}.zip")
    _make(tmp_path, "Archives/ZIP/x.zip")
    result = ck.run_checkup(tmp_path, Config(), now=NOW)
    assert not [f for f in result.findings if f.kind in (ck.COMBINE, ck.ASK_SAME_NAME)]


def test_place_names_like_projects_are_not_look_alikes_or_projects(tmp_path: Path) -> None:
    _make(tmp_path, "3D Models/Projects/Clock/bom.xlsx")
    _make(tmp_path, "3D Models/Projects/Gate/gate.stl")
    _make(tmp_path, "3D Models/Projects/Shuttle/guide.pdf")
    _make(tmp_path, "3D Models/3D Printing/Projects/Lamp/lamp.stl")
    _make(tmp_path, "3D Models/3D Printing/Projects/Lamp/lamp.pdf")
    result = ck.run_checkup(tmp_path, Config(), now=NOW, guess_projects=False)
    assert not [f for f in result.findings if f.level != ck.INFO], [f.title for f in result.findings]


def test_folders_deep_inside_the_persons_own_folders_are_left_alone(tmp_path: Path) -> None:
    """A docs folder inside a code project is not a second Documents folder."""
    _make(tmp_path, "Documents/a.pdf")
    _make(tmp_path, "Code/FerroWave/docs/guide.md")
    _make(tmp_path, "Code/FerroWave/docs/index.md")
    _make(tmp_path, "Code/FerroWave/main.cpp")
    result = ck.run_checkup(tmp_path, Config(), now=NOW, guess_projects=False)
    assert not [f for f in result.findings if f.kind == ck.COMBINE]


def test_program_folders_are_not_asked_about_and_their_empty_folders_are_not_listed(tmp_path: Path) -> None:
    (tmp_path / "Code" / "Flipper-IRDB-main" / ".git").mkdir(parents=True)
    (tmp_path / "Code" / "Flipper-IRDB-main" / "Sub-GHz" / "Tesla").mkdir(parents=True)
    _make(tmp_path, "Code/Flipper-IRDB-main/readme.md")
    _make(tmp_path, "Code/main.py")
    result = ck.run_checkup(tmp_path, Config(), now=NOW, guess_projects=False)
    assert not [f for f in result.findings if "Flipper" in f.title], [f.title for f in result.findings]


def test_empty_folders_are_only_listed_near_the_top(tmp_path: Path) -> None:
    (tmp_path / "3D Models" / "OBJ").mkdir(parents=True)
    (tmp_path / "3D Models" / "Kit" / "Parts" / "Left").mkdir(parents=True)
    _make(tmp_path, "3D Models/Kit/kit.stl")
    result = ck.run_checkup(tmp_path, Config(), now=NOW, guess_projects=False)
    assert [f.folders for f in result.findings if f.kind == ck.EMPTY] == [("3D Models\\OBJ",)]


def test_a_big_collection_is_not_called_one_project(tmp_path: Path) -> None:
    for name in ("Clock", "Gate", "Helmet", "Rover"):
        _make(tmp_path, f"3D Models/3D Printing/{name}/{name}.stl")
        _make(tmp_path, f"3D Models/3D Printing/{name}/{name}.pdf")
    _make(tmp_path, "3D Models/Cast in Steel/axe.stl")
    _make(tmp_path, "3D Models/Cast in Steel/axe.png")
    _make(tmp_path, "3D Models/Cast in Steel/axe.pdf")
    result = ck.run_checkup(tmp_path, Config(), now=NOW, guess_projects=False)
    assert [f.folders for f in result.findings if f.kind == ck.ASK_PROJECT_FOLDER] == [("3D Models\\Cast in Steel",)]


def test_a_folder_holding_only_empty_folders_is_listed_once(tmp_path: Path) -> None:
    for sub in ("STEP", "Fusion 360", "SolidWorks"):
        (tmp_path / "3D Models" / "CAD" / sub).mkdir(parents=True)
    _make(tmp_path, "3D Models/STL/a.stl")
    result = ck.run_checkup(tmp_path, Config(), now=NOW, guess_projects=False)
    empty = [f for f in result.findings if f.kind == ck.EMPTY]
    assert [f.folders for f in empty] == [("3D Models\\CAD",)]
    assert "only empty folders" in empty[0].why


def test_a_folder_of_games_or_programs_is_not_called_empty(tmp_path: Path) -> None:
    """Program folders aren't looked inside, so their files must not make the folder above look empty."""
    _make(tmp_path, "Games/SomeGame/game.exe")
    _make(tmp_path, "Extracted/Tool/tool.exe")
    _make(tmp_path, "Extracted/Tool/data/x.pak")
    result = ck.run_checkup(tmp_path, Config(), now=NOW, guess_projects=False)
    assert not [f for f in result.findings if f.kind == ck.EMPTY], [f.title for f in result.findings]


# --- Claude's view of the real folders and moving the person's own folders ------


def test_claude_sees_every_real_folder_at_every_level(tmp_path: Path) -> None:
    _make(tmp_path, "3D Models/3D Printing/_Archive/2023/Models/a.stl", NOW - 400 * 86400)
    _make(tmp_path, "Documents/PDF/b.pdf")
    (tmp_path / "Code" / "Tool" / ".git").mkdir(parents=True)
    tree = ck.folder_tree(tmp_path, Config())
    rows = {r["path"]: r for r in tree["folders"]}
    assert "3D Models\\3D Printing\\_Archive\\2023\\Models" in rows
    deep = rows["3D Models\\3D Printing\\_Archive\\2023\\Models"]
    assert deep["files"] == 1 and deep["kinds"] == ["3D Models"] and deep["sorted_into"] is False
    assert rows["Documents\\PDF"]["sorted_into"] is True
    assert rows["Code\\Tool"]["program_folder"] is True
    part = ck.folder_tree(tmp_path, Config(), under="Documents", limit=1)
    assert [r["path"] for r in part["folders"]] == ["Documents"] and part["total"] == 2 and "more" in part


def _move_mine(root: Path, path: str, into: str, cfg: Config | None = None):
    from download_sorter.claude_requests import build_folder_request

    raw = {"changes": [{"action": "move_my_folder", "path": path, "into": into, "why": "test"}]}
    return build_folder_request(cfg or Config(), "r1", raw, root=root)


def test_claude_can_ask_to_move_a_folder_of_the_persons_own(tmp_path: Path) -> None:
    _make(tmp_path, "3D Models/Cast in Steel/axe.stl")
    _make(tmp_path, "3D Models/3D Printing/Projects/Gate/gate.stl")
    req = _move_mine(tmp_path, "3D Models\\Cast in Steel", "3D Models\\3D Printing\\Projects")
    assert req.change.disk_moves == [("3D Models\\Cast in Steel", "3D Models\\3D Printing\\Projects\\Cast in Steel")]
    assert req.change.config.rules == Config().rules  # settings don't change
    assert "Cast in Steel" in req.lines[0].title
    assert (tmp_path / "3D Models" / "Cast in Steel" / "axe.stl").exists()  # nothing moved yet


def test_moving_into_a_folder_with_the_same_name_says_they_are_combined(tmp_path: Path) -> None:
    _make(tmp_path, "Old/Renders/a.png")
    _make(tmp_path, "Art/Renders/b.png")
    req = _move_mine(tmp_path, "Old\\Renders", "Art")
    assert "combined" in req.lines[0].detail


@pytest.mark.parametrize(
    "path,into,message",
    [
        ("Documents", "Art", "sorts into"),
        ("Mine", "Nowhere", "never made"),
        ("Mine", "Mine\\Inner", "inside itself"),
        ("Mine", "Projects", "Projects"),
        ("Duplicates", "Art", "kept by Download Sorter"),
        ("Missing", "Art", "no folder called Missing"),
        ("..\\Desktop", "Art", "leaves"),
    ],
)
def test_moving_a_folder_of_ones_own_is_checked(tmp_path: Path, path: str, into: str, message: str) -> None:
    from download_sorter.claude_requests import RequestError

    for rel in ("Documents/a.pdf", "Art/b.png", "Mine/Inner/c.txt", "Duplicates/d.txt", "Projects/x.txt"):
        _make(tmp_path, rel)
    with pytest.raises(RequestError, match=message):
        _move_mine(tmp_path, path, into)


# --- the "Check my folders" button and sheet ------------------------------------


def _window(app_paths, v3_qapp, cfg: Config | None = None):  # noqa: ANN001, ANN202
    from download_sorter.config import save_config
    from download_sorter.service import SorterService
    from download_sorter.ui.main_window import MainWindow

    cfg = cfg or Config.with_starter_defaults()
    cfg.settle_seconds = 0.0
    save_config(cfg, app_paths)
    svc = SorterService(app_paths)
    win = MainWindow(svc)
    win.show()
    v3_qapp.processEvents()
    return win, svc


def _settle(v3_qapp, rounds: int = 30) -> None:  # noqa: ANN001
    for _ in range(rounds):
        v3_qapp.processEvents()
        time.sleep(0.01)


def test_the_folders_screen_has_a_check_my_folders_button(app_paths, v3_qapp) -> None:  # noqa: ANN001
    win, svc = _window(app_paths, v3_qapp)
    try:
        btn = win.folders_tab.btn_checkup
        assert btn.text() == "Check my folders"
        assert "Nothing moves" in btn.toolTip()
    finally:
        win.close()
        svc.stop(timeout=1.0)


def test_applying_a_sure_combine_moves_the_files_with_one_undo(app_paths, v3_qapp, monkeypatch) -> None:  # noqa: ANN001
    root = app_paths.downloads_dir
    for i in range(4):
        _make(root, f"Pictures/holiday{i}.jpg")
    _make(root, "Images/JPG/old.jpg")
    win, svc = _window(app_paths, v3_qapp)
    tab = win.folders_tab
    seen = []
    monkeypatch.setattr(tab, "exec_checkup", lambda dlg: seen.append(dlg) or True)
    try:
        tab.open_checkup()
        _settle(v3_qapp)
        assert seen, "the sheet should have opened"
        dlg = seen[0]
        assert [f.kind for f in dlg.chosen()] == [ck.COMBINE]
        assert dlg.apply_btn.text() == "Apply 1 change"
        _settle(v3_qapp, 60)
        assert not (root / "Pictures").exists() or not any((root / "Pictures").rglob("*.jpg"))
        moved = sorted(p.name for p in (root / "Images").rglob("holiday*.jpg"))
        assert moved == [f"holiday{i}.jpg" for i in range(4)]
        assert tab.last_undo is not None
        tab.last_undo()
        _settle(v3_qapp, 60)
        assert sorted(p.name for p in (root / "Pictures").glob("*.jpg")) == [f"holiday{i}.jpg" for i in range(4)]
    finally:
        win.close()
        svc.stop(timeout=1.0)


def test_unticking_everything_applies_nothing(app_paths, v3_qapp, monkeypatch) -> None:  # noqa: ANN001
    root = app_paths.downloads_dir
    for i in range(4):
        _make(root, f"Pictures/holiday{i}.jpg")
    _make(root, "Images/JPG/old.jpg")
    win, svc = _window(app_paths, v3_qapp)
    tab = win.folders_tab

    def _untick(dlg) -> bool:  # noqa: ANN001
        for box, _f in dlg._boxes:
            box.setChecked(False)
        assert not dlg.apply_btn.isEnabled()
        assert dlg.chosen() == []
        return False

    monkeypatch.setattr(tab, "exec_checkup", _untick)
    try:
        before = _tree(root)
        tab.open_checkup()
        _settle(v3_qapp, 40)
        assert _tree(root) == before
    finally:
        win.close()
        svc.stop(timeout=1.0)


def test_with_nothing_sure_the_sheet_says_so_and_offers_claude(app_paths, v3_qapp) -> None:  # noqa: ANN001
    from download_sorter.ui.folders.checkup_sheet import CheckupDialog

    result = ck.CheckupResult(root=app_paths.downloads_dir, findings=[], files_seen=10, folders_seen=3, seconds=0.0)
    dlg = CheckupDialog(result, claude_on=False)
    try:
        from PySide6.QtWidgets import QLabel

        texts = " ".join(lbl.text() for lbl in dlg.findChildren(QLabel))
        assert "Nothing here needs changing" in texts
        assert dlg.apply_btn.isHidden()
        assert dlg.claude_btn.text() == "Turn on the Claude connection"
        pressed = []
        dlg.ask_claude.connect(lambda: pressed.append(True))
        dlg.claude_btn.click()
        assert pressed == [True]
        on = CheckupDialog(result, claude_on=True)
        assert on.claude_btn.text() == "Ask Claude"
        on.deleteLater()
    finally:
        dlg.deleteLater()


def test_ask_claude_opens_settings_when_the_connection_is_off(app_paths, v3_qapp) -> None:  # noqa: ANN001
    win, svc = _window(app_paths, v3_qapp)
    tab = win.folders_tab
    asked = []
    tab.action_requested.connect(lambda *a: asked.append(a))
    try:
        tab.ask_claude(None)
        assert ("open_prefs_section", "claude") in asked
        assert getattr(tab, "claude_link_opened", None) is None
    finally:
        win.close()
        svc.stop(timeout=1.0)


def test_ask_claude_opens_a_filled_in_claude_chat_when_the_connection_is_on(app_paths, v3_qapp) -> None:  # noqa: ANN001
    cfg = Config.with_starter_defaults()
    cfg.claude_connection_enabled = True
    win, svc = _window(app_paths, v3_qapp, cfg)
    tab = win.folders_tab
    try:
        tab.ask_claude(None)
        assert tab.claude_link_opened.startswith("claude://claude.ai/new?q=")
        assert "get_checkup" in tab.claude_link_opened
    finally:
        win.close()
        svc.stop(timeout=1.0)


def test_a_quiet_project_ticked_on_the_sheet_goes_to_done(app_paths, v3_qapp, monkeypatch) -> None:  # noqa: ANN001
    root = app_paths.downloads_dir
    _make(root, "Projects/Lamp/lamp.stl", NOW - 200 * 86400)
    cfg = Config.with_starter_defaults()
    cfg = fd.add_project(cfg, "Lamp", ["lamp"]).config
    win, svc = _window(app_paths, v3_qapp, cfg)
    tab = win.folders_tab
    monkeypatch.setattr(tab, "exec_checkup", lambda dlg: True)
    try:
        tab.open_checkup()
        _settle(v3_qapp, 80)
        assert (root / "Projects" / "Done" / "Lamp" / "lamp.stl").exists()
    finally:
        win.close()
        svc.stop(timeout=1.0)


def test_applying_a_gather_moves_only_the_listed_files_with_one_undo(app_paths, v3_qapp, monkeypatch) -> None:  # noqa: ANN001
    root = app_paths.downloads_dir
    _make(root, "Projects/Lamp/lamp_shade.stl")
    _make(root, "3D Models/STL/lamp_base.stl")
    _make(root, "3D Models/STL/bracket.stl")  # not the project's: stays
    cfg = Config.with_starter_defaults()
    cfg = fd.add_project(cfg, "Lamp", ["lamp"]).config
    win, svc = _window(app_paths, v3_qapp, cfg)
    tab = win.folders_tab
    shown = []
    monkeypatch.setattr(tab, "exec_checkup", lambda dlg: shown.append([f.kind for f in dlg.chosen()]) or True)
    try:
        tab.open_checkup()
        _settle(v3_qapp, 80)
        assert ck.GATHER in shown[0]
        assert not (root / "3D Models" / "STL" / "lamp_base.stl").exists()
        assert [p.name for p in (root / "Projects" / "Lamp").rglob("lamp_base.stl")] == ["lamp_base.stl"]
        assert (root / "3D Models" / "STL" / "bracket.stl").exists()
        tab.last_undo()
        _settle(v3_qapp, 80)
        assert (root / "3D Models" / "STL" / "lamp_base.stl").exists()
    finally:
        win.close()
        svc.stop(timeout=1.0)


def test_empty_folders_with_hidden_files_or_still_set_up_are_not_offered(tmp_path: Path) -> None:
    (tmp_path / "Shortcuts").mkdir()
    (tmp_path / "Shortcuts" / "desktop.ini").write_bytes(b"[.ShellClassInfo]")
    (tmp_path / "Plans" / "Phase 1" / "Drafts").mkdir(parents=True)
    _make(tmp_path, "receipt.pdf")
    cfg = Config()
    cfg = fd.add_project(cfg, "Lamp", ["lamp"]).config
    (tmp_path.joinpath(*fd.norm_path(cfg.projects[0].folder).split("\\"))).mkdir(parents=True)
    (tmp_path / "Ebooks").mkdir()
    cfg.category_map[".epub"] = "Ebooks"
    result = ck.run_checkup(tmp_path, cfg, now=NOW)
    empties = {f.folders[0]: f for f in result.findings if f.kind == ck.EMPTY}
    assert empties["Shortcuts"].removable is False
    assert "desktop.ini" in empties["Shortcuts"].why
    assert empties["Ebooks"].removable is False
    assert "still set up for .epub files" in empties["Ebooks"].why
    plans = empties["Plans"]
    assert plans.removable is True
    assert "Plans\\Phase 1" not in empties  # listed once, with its empty folders


def test_removing_empty_folders_goes_deepest_first_keeps_anything_with_a_file_and_comes_back(app_paths) -> None:  # noqa: ANN001
    from download_sorter.service import SorterService

    root = app_paths.downloads_dir
    (root / "Plans" / "Phase 1" / "Drafts").mkdir(parents=True)
    (root / "Keep" / "Inner").mkdir(parents=True)
    (root / "Keep" / "Inner" / "desktop.ini").write_bytes(b"x")
    (root / "Gone").mkdir()
    svc = SorterService(app_paths)
    try:
        res = svc.remove_empty_folders(["Plans", "Keep", "Gone", "..", ""])
        assert res["removed"] == ["Plans\\Phase 1\\Drafts", "Plans\\Phase 1", "Plans", "Gone"]
        assert "Keep" in res["kept"]
        assert (root / "Keep" / "Inner" / "desktop.ini").exists()
        assert not (root / "Plans").exists() and not (root / "Gone").exists()
        assert root.is_dir()
        assert svc.restore_empty_folders(res["removed"]) == 4
        assert (root / "Plans" / "Phase 1" / "Drafts").is_dir() and (root / "Gone").is_dir()
    finally:
        svc.stop(timeout=1.0)


def test_ticking_an_empty_folder_removes_it_and_undo_brings_it_back(app_paths, v3_qapp, monkeypatch) -> None:  # noqa: ANN001
    root = app_paths.downloads_dir
    (root / "Old plans" / "Sketches").mkdir(parents=True)
    _make(root, "Documents/notes.txt")
    win, svc = _window(app_paths, v3_qapp)
    tab = win.folders_tab
    settings_before = svc.config.to_dict()

    def _tick(dlg) -> bool:  # noqa: ANN001
        boxes = [(b, f) for b, f in dlg._boxes if f.kind == ck.EMPTY]
        assert boxes and not any(b.isChecked() for b, _f in boxes)
        for b, f in boxes:
            if f.folders[0] == "Old plans":
                b.setChecked(True)
        assert dlg.apply_btn.isVisible() or not dlg.isVisible()
        return True

    monkeypatch.setattr(tab, "exec_checkup", _tick)
    try:
        tab.open_checkup()
        _settle(v3_qapp, 60)
        assert not (root / "Old plans").exists()
        assert (root / "Documents" / "notes.txt").exists()
        assert tab.last_undo is not None
        tab.last_undo()
        _settle(v3_qapp, 60)
        assert (root / "Old plans" / "Sketches").is_dir()
        assert svc.config.to_dict() == settings_before
    finally:
        win.close()
        svc.stop(timeout=1.0)
