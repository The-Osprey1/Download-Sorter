"""End-to-end sorting checks with fake downloads in a throwaway Downloads folder.

Every test drives the real ``SorterService`` against ``tmp_path``: files are
written to disk, sorted, and then looked for where they actually landed. Nothing
here reads or writes the person's real Downloads folder.
"""

from __future__ import annotations

import os
from pathlib import Path
import sys
import time

import pytest

from download_sorter import router
from download_sorter.config import Config, save_config
from download_sorter.folder_designer import FolderCues, add_folder
from download_sorter.paths import AppPaths
from download_sorter.service import SorterService

PDF = b"%PDF-1.7\n"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
JPG = b"\xff\xd8\xff\xe0" + b"\x00" * 16
ZIP = b"PK\x03\x04" + b"\x00" * 26
STEP = b"ISO-10303-21;\nHEADER;\n"
GCODE = b"G21\nG90\nG0 X0 Y0\n"


def _rel(path: Path, root: Path) -> str:
    """Where a file sits under ``root``, written with ``/`` on every platform."""
    return str(path.relative_to(root)).replace("\\", "/")


def _where(root: Path, name: str) -> list[str]:
    return sorted(_rel(p, root) for p in root.rglob("*") if p.is_file() and p.name == name)


def _old(path: Path, days: float = 1.0) -> Path:
    t = time.time() - days * 86400.0
    os.utime(path, (t, t))
    return path


def _service(app_paths: AppPaths, cfg: Config | None = None) -> SorterService:
    if cfg is not None:
        save_config(cfg, app_paths)
    return SorterService(paths=app_paths)


@pytest.fixture
def svc(app_paths: AppPaths):
    service = _service(app_paths)
    yield service
    service.stop(timeout=1.0)


@pytest.fixture
def source_urls(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """Stand-in for the "downloaded from" note Windows keeps beside each download."""
    urls: dict[str, str] = {}
    monkeypatch.setattr(router, "read_zone_url", lambda p: urls.get(Path(p).name, ""))
    return urls


# Name, bytes, where it should end up (folder only).
TYPE_MATRIX: list[tuple[str, bytes, str]] = [
    # CAD
    ("bracket.step", STEP, "3D Models/STEP"),
    ("Bracket_V2.STP", STEP, "3D Models/STEP"),
    ("mount.iges", b"x", "3D Models/IGES"),
    ("enclosure.f3d", b"x", "3D Models/Fusion 360"),
    ("assembly.f3z", b"x", "3D Models/Fusion 360"),
    ("part.SLDPRT", b"x", "3D Models/SolidWorks"),
    ("plate.dxf", b"x", "3D Models/2D Drawings"),
    ("panel.DWG", b"x", "3D Models/2D Drawings"),
    ("sign.lbrn2", b"x", "3D Models/2D Drawings"),
    ("file.with.many.dots.step", STEP, "3D Models/STEP"),
    # 3D models and print files
    ("gear.stl", b"solid gear\n", "3D Models/STL"),
    ("GEAR_BIG.STL", b"solid gear\n", "3D Models/STL"),
    ("Benchy.3mf", ZIP, "3D Models/3MF"),
    ("lamp.obj", b"v 0 0 0\n", "3D Models/OBJ"),
    ("print.gcode", GCODE, "3D Models/G-Code"),
    ("print.bgcode", b"GCDE", "3D Models/G-Code"),
    # CNC
    ("adaptive_clear.nc", GCODE, "3D Models/CNC"),
    ("facing.tap", GCODE, "3D Models/CNC"),
    ("pocket.ngc", GCODE, "3D Models/CNC"),
    ("engrave.cnc", GCODE, "3D Models/CNC"),
    ("router.mks", b"x", "3D Models/CNC"),
    # Documents
    ("random report.pdf", PDF, "Documents/PDF"),
    ("UPPER.PDF", PDF, "Documents/PDF"),
    ("letter.docx", ZIP, "Documents/Word"),
    ("budget.xlsx", ZIP, "Documents/Spreadsheets"),
    ("export.csv", b"a,b\n1,2\n", "Documents/Spreadsheets"),
    ("deck.pptx", ZIP, "Documents/Presentations"),
    ("notes.txt", b"hello", "Documents/Text"),
    # Images
    ("IMG_2034.JPG", JPG, "Images/JPG"),
    ("screenshot.png", PNG, "Images/PNG"),
    ("logo.svg", b"<svg/>", "Images/SVG"),
    ("photo.HEIC", b"x", "Images/HEIC"),
    # Media
    ("clip.mp4", b"x", "Videos"),
    ("song.mp3", b"ID3", "Audio"),
    # Archives and installers
    ("models.zip", ZIP, "Archives"),
    ("stuff.7z", b"7z\xbc\xaf", "Archives"),
    ("backup.tar.gz", b"\x1f\x8b", "Archives"),
    ("ubuntu.iso", b"x", "Archives"),
    ("ChromeSetup.exe", b"MZ", "Installers"),
    ("python-3.13.msi", b"x", "Installers"),
    # Code
    ("script.py", b"print()", "Code"),
    ("data.json", b"{}", "Code"),
    # Unknown types fall to Other
    ("mystery.xyz", b"x", "Other"),
    ("no_extension_at_all", b"x", "Other"),
    # Odd names
    ("weird name (1) [final] #2 & copy.stl", b"x", "3D Models/STL"),
    ("résumé Ünïcödé 日本語.pdf", PDF, "Documents/PDF"),
    ("emoji 🚀 rocket.png", PNG, "Images/PNG"),
    ("  leading spaces.txt", b"x", "Documents/Text"),
]


@pytest.mark.shipped_defaults
def test_every_kind_of_download_lands_in_its_folder(app_paths: AppPaths, svc: SorterService) -> None:
    root = app_paths.downloads_dir
    for name, data, _ in TYPE_MATRIX:
        (root / name).write_bytes(data)

    summary = svc.scan_top_level_now(settle_seconds=0.0)

    misroutes = []
    for name, _, folder in TYPE_MATRIX:
        found = _where(root, name)
        if found != [f"{folder}/{name}"]:
            misroutes.append((name, folder, found))
    assert misroutes == []
    assert len(summary["moved"]) == len(TYPE_MATRIX)
    assert [p.name for p in root.iterdir() if p.is_file()] == []


@pytest.mark.shipped_defaults
def test_a_very_long_name_is_sorted_or_left_safely(app_paths: AppPaths, svc: SorterService) -> None:
    """Windows limits a full path to 260 characters unless long paths are switched on."""
    root = app_paths.downloads_dir
    name = "Very long course handout " + "x" * 190 + ".pdf"
    (root / name).write_bytes(PDF)

    svc.scan_top_level_now(settle_seconds=0.0)

    found = _where(root, name)
    assert found in ([name], [f"Documents/PDF/{name}"])
    assert next(root.rglob(name)).read_bytes() == PDF


def test_files_still_downloading_and_system_files_are_left_alone(app_paths: AppPaths, svc: SorterService) -> None:
    root = app_paths.downloads_dir
    names = ["big.crdownload", "part.part", "x.tmp", "y.download", "z.opdownload", "desktop.ini", "Thumbs.db", ".hidden"]
    for name in names:
        (root / name).write_bytes(b"x")

    summary = svc.scan_top_level_now(settle_seconds=0.0)

    assert summary["moved"] == []
    assert sorted(p.name for p in root.iterdir() if p.is_file()) == sorted(names)


def test_a_finished_download_moves_once_chrome_renames_it(app_paths: AppPaths, svc: SorterService) -> None:
    root = app_paths.downloads_dir
    partial = root / "bracket.step.crdownload"
    partial.write_bytes(STEP)
    assert svc.scan_top_level_now(settle_seconds=0.0)["moved"] == []

    partial.rename(root / "bracket.step")
    svc.scan_top_level_now(settle_seconds=0.0)

    assert _where(root, "bracket.step") == ["3D Models/STEP/bracket.step"]


def test_rule_packs_send_files_by_site_and_by_name(app_paths: AppPaths, source_urls: dict[str, str]) -> None:
    cfg = Config.with_starter_defaults(("school", "career", "3d_printing", "finance", "travel", "contracts"))
    service = _service(app_paths, cfg)
    root = app_paths.downloads_dir
    cases = {
        "makerworld_model.3mf": ("https://makerworld.com/en/models/123", ZIP, "3D Models/MakerWorld"),
        "printables_thing.stl": ("https://www.printables.com/model/5-thing", b"x", "3D Models/Downloaded Models"),
        "thingiverse_part.STEP": ("https://www.thingiverse.com/thing:9", STEP, "3D Models/Downloaded Models"),
        "Resume_John.pdf": ("", PDF, "Documents/Career"),
        "Résumé_Ana_Müller.pdf": ("", PDF, "Documents/Career"),
        "cover letter.docx": ("", ZIP, "Documents/Career"),
        "Homework 3 solutions.pdf": ("", PDF, "Documents/School"),
        "invoice_2024_11.pdf": ("", PDF, "Documents/Bills & Receipts"),
        "lease agreement signed.pdf": ("", PDF, "Documents/Contracts"),
        # A site rule only covers the types it lists: an installer from MakerWorld is still an installer.
        "BambuStudio_setup.exe": ("https://makerworld.com/download", b"MZ", "Installers"),
    }
    for name, (url, data, _) in cases.items():
        (root / name).write_bytes(data)
        if url:
            source_urls[name] = url
    try:
        service.scan_top_level_now(settle_seconds=0.0, bypass_3mf_hold=True)
    finally:
        service.stop(timeout=1.0)

    misroutes = [(n, f, _where(root, n)) for n, (_, _, f) in cases.items() if _where(root, n) != [f"{f}/{n}"]]
    assert misroutes == []


def test_a_batch_arriving_together_sorts_in_one_go_and_undoes_in_one_go(app_paths: AppPaths, svc: SorterService) -> None:
    root = app_paths.downloads_dir
    batch = [f"photo_{i:02d}.jpg" for i in range(25)] + [f"part_{i:02d}.stl" for i in range(15)] + ["specs.pdf"]
    for name in batch:
        data = JPG if name.endswith(".jpg") else PDF if name.endswith(".pdf") else b"solid x\n"
        (root / name).write_bytes(data)

    summary = svc.scan_top_level_now(settle_seconds=0.0)
    assert len(summary["moved"]) == len(batch)
    assert {r["batch_id"] for r in summary["moved"]} == {summary["batch_id"]}
    assert _where(root, "photo_07.jpg") == ["Images/JPG/photo_07.jpg"]
    assert _where(root, "part_14.stl") == ["3D Models/STL/part_14.stl"]

    undo = svc.undo_last_batch()

    assert undo["restored"] == len(batch)
    assert sorted(p.name for p in root.iterdir() if p.is_file()) == sorted(batch)


def test_one_file_can_be_undone_on_its_own(app_paths: AppPaths, svc: SorterService) -> None:
    root = app_paths.downloads_dir
    (root / "a.pdf").write_bytes(PDF)
    (root / "b.pdf").write_bytes(PDF)
    summary = svc.scan_top_level_now(settle_seconds=0.0)
    rec = next(r for r in summary["moved"] if Path(r["dest_path"]).name == "a.pdf")

    svc.undo_single_move(rec["id"])

    assert _where(root, "a.pdf") == ["a.pdf"]
    assert _where(root, "b.pdf") == ["Documents/PDF/b.pdf"]


def test_duplicates_are_set_aside_and_different_files_with_the_same_name_are_kept(
    app_paths: AppPaths, svc: SorterService
) -> None:
    root = app_paths.downloads_dir
    (root / "gear.stl").write_bytes(b"solid gear\n")
    (root / "bracket.step").write_bytes(STEP)
    svc.scan_top_level_now(settle_seconds=0.0)

    # The same model downloaded again, Chrome's "(1)" copy of it, and a new
    # bracket that only shares its name.
    (root / "gear.stl").write_bytes(b"solid gear\n")
    (root / "gear (1).stl").write_bytes(b"solid gear\n")
    (root / "bracket.step").write_bytes(STEP + b"NEW REVISION")
    svc.scan_top_level_now(settle_seconds=0.0)

    assert _where(root, "gear.stl")[0] == "3D Models/STL/gear.stl"
    assert all(p.startswith("Duplicates/") for p in _where(root, "gear.stl")[1:])
    assert len(_where(root, "gear.stl")) == 2
    assert _where(root, "gear (1).stl")[0].startswith("Duplicates/")
    steps = sorted(_rel(p, root) for p in root.rglob("bracket*.step"))
    assert steps == ["3D Models/STEP/bracket (2).step", "3D Models/STEP/bracket.step"]

    undo = svc.undo_last_batch()
    assert undo["restored"] == 3
    assert sorted(p.name for p in root.iterdir() if p.is_file()) == ["bracket.step", "gear (1).stl", "gear.stl"]


def test_new_3mf_waits_while_older_ones_move(app_paths: AppPaths) -> None:
    cfg = Config.new_install()
    cfg.hold_3mf_enabled = True
    cfg.hold_3mf_days = 7
    service = _service(app_paths, cfg)
    root = app_paths.downloads_dir
    fresh = root / "fresh_print.3mf"
    fresh.write_bytes(ZIP)
    old = root / "old_print.3mf"
    old.write_bytes(ZIP)
    _old(old, days=8)
    (root / "Model.3MF").write_bytes(ZIP)  # upper-case extension waits too
    (root / "model.stl").write_bytes(b"solid\n")  # other model files never wait
    try:
        summary = service.scan_top_level_now(settle_seconds=0.0)
        assert summary["held"] == 2
        assert _where(root, "fresh_print.3mf") == ["fresh_print.3mf"]
        assert _where(root, "Model.3MF") == ["Model.3MF"]
        assert _where(root, "old_print.3mf") == ["3D Models/3MF/old_print.3mf"]
        assert _where(root, "model.stl") == ["3D Models/STL/model.stl"]
        assert sorted(p.name for p in service.list_held_3mf()) == ["Model.3MF", "fresh_print.3mf"]

        # "Move held .3MF files now"
        service.file_held_3mf_now()
        assert _where(root, "fresh_print.3mf") == ["3D Models/3MF/fresh_print.3mf"]
        assert _where(root, "Model.3MF") == ["3D Models/3MF/Model.3MF"]
    finally:
        service.stop(timeout=1.0)


def test_3mf_moves_straight_away_when_waiting_is_off(app_paths: AppPaths) -> None:
    cfg = Config.new_install()
    cfg.hold_3mf_enabled = False
    service = _service(app_paths, cfg)
    root = app_paths.downloads_dir
    (root / "fresh_print.3mf").write_bytes(ZIP)
    try:
        service.scan_top_level_now(settle_seconds=0.0)
    finally:
        service.stop(timeout=1.0)
    assert _where(root, "fresh_print.3mf") == ["3D Models/3MF/fresh_print.3mf"]


def test_files_already_in_subfolders_are_never_swept_by_a_normal_sort(app_paths: AppPaths, svc: SorterService) -> None:
    root = app_paths.downloads_dir
    project = root / "My Robot Project"
    project.mkdir()
    for name in ("arm.step", "notes.pdf", "photo.jpg"):
        (project / name).write_bytes(b"x")

    svc.scan_top_level_now(settle_seconds=0.0)

    assert sorted(_rel(p, root) for p in root.rglob("*") if p.is_file()) == [
        "My Robot Project/arm.step",
        "My Robot Project/notes.pdf",
        "My Robot Project/photo.jpg",
    ]


@pytest.mark.skipif(sys.platform != "win32", reason="nested folder names use Windows separators")
def test_a_new_file_saved_into_the_wrong_folder_is_moved_to_the_right_one(
    app_paths: AppPaths, svc: SorterService
) -> None:
    root = app_paths.downloads_dir
    images = root / "Images" / "PNG"
    images.mkdir(parents=True)
    career = root / "Documents" / "Career"
    career.mkdir(parents=True)
    own = root / "My Robot Project"
    own.mkdir()
    wrong = images / "fusion_export.step"
    wrong.write_bytes(STEP)
    same_kind = career / "offer letter.pdf"
    same_kind.write_bytes(PDF)
    mine = own / "arm.step"
    mine.write_bytes(STEP)

    # What the watcher does when each of these files appears.
    svc._process_paths([wrong, same_kind, mine], settle_seconds=0.0)

    assert _where(root, "fusion_export.step") == ["3D Models/STEP/fusion_export.step"]
    assert _where(root, "offer letter.pdf") == ["Documents/Career/offer letter.pdf"]
    assert _where(root, "arm.step") == ["My Robot Project/arm.step"]


@pytest.mark.skipif(sys.platform != "win32", reason="nested folder names use Windows separators")
def test_a_wrong_folder_file_is_left_when_the_setting_is_off(app_paths: AppPaths) -> None:
    cfg = Config.new_install()
    cfg.sort_new_files_in_subfolders = False
    service = _service(app_paths, cfg)
    root = app_paths.downloads_dir
    images = root / "Images"
    images.mkdir()
    wrong = images / "fusion_export.step"
    wrong.write_bytes(STEP)
    try:
        service._process_paths([wrong], settle_seconds=0.0)
    finally:
        service.stop(timeout=1.0)
    assert _where(root, "fusion_export.step") == ["Images/fusion_export.step"]


@pytest.mark.skipif(sys.platform != "win32", reason="nested folder names use Windows separators")
def test_a_new_folder_pulls_in_the_loose_files_that_match_it(app_paths: AppPaths) -> None:
    """The owner's case: CNC files loose in Downloads and in 3D Models, then a CNC Files folder."""
    service = _service(app_paths, Config.new_install())
    root = app_paths.downloads_dir
    models = root / "3D Models"
    models.mkdir()
    for name in ("top_loose.nc", "TOP_LOOSE2.TAP"):
        (root / name).write_bytes(GCODE)
        _old(root / name)
    for name in ("inside_models.nc", "inside_models.mks"):
        (models / name).write_bytes(GCODE)
        _old(models / name)
    (models / "keep.stl").write_bytes(b"solid\n")
    _old(models / "keep.stl")
    (root / "unrelated.pdf").write_bytes(PDF)
    _old(root / "unrelated.pdf")
    try:
        change = add_folder(
            service.config,
            "CNC Files",
            parent_path="3D Models",
            cues=FolderCues(extensions=[".nc", ".tap", ".mks"]),
        )
        service.update_config(change.config)
        fills = list(change.all_fill_paths())
        assert fills == ["3D Models\\CNC Files"]
        result = service.execute_move_plan(service.plan_fill(fills[0]))

        assert result["ok"] is True
        assert result["moved_count"] == 4
        for name in ("top_loose.nc", "TOP_LOOSE2.TAP", "inside_models.nc", "inside_models.mks"):
            assert _where(root, name) == [f"3D Models/CNC Files/{name}"], name
        assert _where(root, "keep.stl") == ["3D Models/keep.stl"]
        assert _where(root, "unrelated.pdf") == ["unrelated.pdf"]

        # Undo puts every one back where it was.
        undo = service.undo_last_batch()
        assert undo["restored"] == 4
        assert _where(root, "inside_models.nc") == ["3D Models/inside_models.nc"]
        assert _where(root, "top_loose.nc") == ["top_loose.nc"]

        # And from now on a new CNC download goes straight there.
        (root / "new_job.ngc").write_bytes(GCODE)
        assert _where(root, "new_job.ngc") == ["new_job.ngc"]
        service.scan_top_level_now(settle_seconds=0.0)
        # .ngc was not one of the folder's types, so it still goes to the type folder.
        assert _where(root, "new_job.ngc") == ["3D Models/CNC/new_job.ngc"]
        (root / "another.nc").write_bytes(GCODE)
        service.scan_top_level_now(settle_seconds=0.0)
        assert _where(root, "another.nc") == ["3D Models/CNC Files/another.nc"]
    finally:
        service.stop(timeout=1.0)


def test_the_live_watcher_sorts_a_burst_of_downloads(app_paths: AppPaths) -> None:
    cfg = Config.new_install()
    cfg.settle_seconds = 0.0
    cfg.tutorial_completed = True  # automatic sorting starts once the welcome is done
    service = _service(app_paths, cfg)
    root = app_paths.downloads_dir
    names = ["a.pdf", "b.step", "c.stl", "d.png", "e.zip", "f.nc"]
    service.start()
    try:
        time.sleep(0.3)
        for name in names:
            (root / name).write_bytes(b"x")
        deadline = time.time() + 15.0
        while time.time() < deadline and any((root / n).exists() for n in names):
            time.sleep(0.2)
    finally:
        service.stop(timeout=2.0)
    assert [n for n in names if (root / n).exists()] == []


@pytest.mark.shipped_defaults
def test_editing_one_folder_never_changes_where_other_kinds_of_file_go() -> None:
    """Adding a folder used to drop Images\\PNG, 3D Models\\CNC and the like.

    The Folders screen only showed eight of the type subfolders, so the first edit
    saved a tree without the rest and those files began landing loose in Images,
    3D Models and CAD.
    """
    from download_sorter.config import DEFAULT_CATEGORY_MAP
    from download_sorter.router import FileCandidate, evaluate

    before = Config.new_install()
    after = add_folder(before, "Receipts").config

    changed = [
        (ext, str(evaluate(FileCandidate(f"f{ext}"), before).relative_dest), str(evaluate(FileCandidate(f"f{ext}"), after).relative_dest))
        for ext in DEFAULT_CATEGORY_MAP
        if evaluate(FileCandidate(f"f{ext}"), before).relative_dest != evaluate(FileCandidate(f"f{ext}"), after).relative_dest
    ]
    assert changed == []

    cnc = add_folder(before, "CNC Files", parent_path="3D Models", cues=FolderCues(extensions=[".nc"])).config

    def dest(name: str) -> str:
        return str(evaluate(FileCandidate(name), cnc).relative_dest).replace("\\", "/")

    assert dest("job.nc") == "3D Models/CNC Files/job.nc"
    assert dest("job.ngc") == "3D Models/CNC/job.ngc"
    assert dest("shot.png") == "Images/PNG/shot.png"
