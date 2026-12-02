"""Bambu Studio / OrcaSlicer keep finding files the sorter moves.

The settings file format was checked against real Bambu Studio 2.x, Bambu Studio
Beta and OrcaSlicer files: 4-space JSON with CRLF line endings, then the line
``# MD5 checksum <HEX>`` where HEX is the upper-case MD5 of the JSON text with LF
line endings and no final newline. Re-serialising those files with
``json.dumps(indent=4, ensure_ascii=False)`` gave byte-identical JSON.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import time

import pytest

from download_sorter import fs_ops, slicer_sync
from download_sorter.config import Config, save_config
from download_sorter.db import StateDB
from download_sorter.paths import AppPaths
from download_sorter.router import RouteDecision
from download_sorter.service import SorterService


def _bambu_bytes(data: dict) -> bytes:
    """Write a settings file exactly the way Bambu Studio does on Windows."""
    body = json.dumps(data, indent=4, ensure_ascii=False)
    md5 = hashlib.md5(body.encode("utf-8")).hexdigest().upper()
    return (body + "\n" + f"# MD5 checksum {md5}\n").replace("\n", "\r\n").encode("utf-8")


@pytest.fixture
def slicers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A fake %APPDATA% with Bambu Studio and OrcaSlicer, and a fake process list."""
    root = tmp_path / "AppData" / "Roaming"
    running: set[str] = set()
    monkeypatch.setattr(slicer_sync, "_config_root", lambda: root)
    monkeypatch.setattr(slicer_sync, "_running_process_names", lambda: set(running))

    def make(folder: str, name: str, recent: dict[str, str], **extra) -> Path:  # noqa: ANN003
        conf = root / folder / name
        conf.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "access_code": {"00M00A000000000": "keep-me"},
            "app": {"download_path": "C:\\Users\\me\\Downloads", "language": "en_US"},
            "presets": {"filaments": ["Bambu PLA Basic @BBL X1C"], "名前": "支撑"},
            "recent": {"last_opened_folder": extra.get("last_opened_folder", "")},
            "recent_projects": recent,
        }
        conf.write_bytes(_bambu_bytes(data))
        return conf

    return make, running


def _read(conf: Path) -> dict:
    cfg = slicer_sync.read_config(conf)
    assert cfg is not None, "settings file must stay valid for the slicer"
    return cfg.data


def _move(src: Path, rel: str, db: StateDB, root: Path) -> dict:
    dec = RouteDecision("move", Path(rel), "rule", "3D", "rule")
    rec = fs_ops.execute_move(src, dec, batch_id="b1", db=db, watch_root=root, settle_seconds=0.0)
    assert rec is not None
    return rec


# --------------------------------------------------------------------------- file format


def test_read_and_render_round_trip_byte_for_byte(tmp_path: Path) -> None:
    data = {"a": {"b": "C:\\x\\支撑.3mf"}, "recent_projects": {"001": "C:\\y.stl"}}
    conf = tmp_path / "BambuStudio.conf"
    original = _bambu_bytes(data)
    conf.write_bytes(original)

    cfg = slicer_sync.read_config(conf)
    assert cfg is not None and cfg.crlf and cfg.checksum
    assert cfg.data == data
    assert slicer_sync.render_config(cfg) == original


def test_bad_checksum_is_never_touched(tmp_path: Path) -> None:
    conf = tmp_path / "BambuStudio.conf"
    good = _bambu_bytes({"recent_projects": {"001": "C:\\a.3mf"}})
    broken = good.replace(b"a.3mf", b"b.3mf")  # content changed, checksum did not
    conf.write_bytes(broken)
    assert slicer_sync.read_config(conf) is None


def test_old_implementation_bug_checksum_line_is_not_json(tmp_path: Path) -> None:
    """The trailing checksum line made plain json.loads fail, so nothing was ever updated."""
    conf = tmp_path / "BambuStudio.conf"
    conf.write_bytes(_bambu_bytes({"recent_projects": {}}))
    with pytest.raises(json.JSONDecodeError):
        json.loads(conf.read_text(encoding="utf-8"))
    assert slicer_sync.read_config(conf) is not None


# --------------------------------------------------------------------------- moves


def test_moving_a_recent_project_updates_every_closed_slicer(app_paths: AppPaths, slicers) -> None:
    make, _running = slicers
    root = app_paths.downloads_dir
    assert root is not None
    model = root / "benchy.3mf"
    model.write_bytes(b"3mf")
    stl = root / "bracket.stl"
    stl.write_bytes(b"solid")
    bambu = make("BambuStudio", "BambuStudio.conf", {"001": str(model), "002": str(stl), "003": "C:\\other.3mf"})
    beta = make("BambuStudioBeta", "BambuStudio.conf", {"001": str(stl)})
    orca = make("OrcaSlicer", "OrcaSlicer.conf", {"01": str(model)})
    db = StateDB(app_paths.db_file)

    rec_model = _move(model, "3D Models/3MF/benchy.3mf", db, root)
    rec_stl = _move(stl, "3D Models/STL/bracket.stl", db, root)

    data = _read(bambu)
    assert data["recent_projects"] == {
        "001": rec_model["dest_path"],
        "002": rec_stl["dest_path"],
        "003": "C:\\other.3mf",
    }
    assert data["access_code"] == {"00M00A000000000": "keep-me"}
    assert data["presets"]["名前"] == "支撑"
    assert _read(beta)["recent_projects"] == {"001": rec_stl["dest_path"]}
    assert _read(orca)["recent_projects"] == {"01": rec_model["dest_path"]}
    assert b"\r\n" in bambu.read_bytes()  # line endings kept
    assert not slicer_sync.has_pending()
    assert not list(bambu.parent.glob("*.download-sorter-tmp"))


def test_unlisted_files_never_rewrite_slicer_settings(app_paths: AppPaths, slicers) -> None:
    make, _running = slicers
    root = app_paths.downloads_dir
    assert root is not None
    bambu = make("BambuStudio", "BambuStudio.conf", {"001": "C:\\elsewhere.3mf"})
    before = bambu.read_bytes()
    stamp = bambu.stat().st_mtime_ns
    doc = root / "invoice.pdf"
    doc.write_bytes(b"%PDF")
    _move(doc, "Documents/invoice.pdf", StateDB(app_paths.db_file), root)
    assert bambu.read_bytes() == before and bambu.stat().st_mtime_ns == stamp
    assert not slicer_sync.has_pending()


def test_running_slicer_gets_the_update_after_it_closes(app_paths: AppPaths, slicers) -> None:
    make, running = slicers
    root = app_paths.downloads_dir
    assert root is not None
    model = root / "benchy.3mf"
    model.write_bytes(b"3mf")
    bambu = make("BambuStudio", "BambuStudio.conf", {"001": str(model)})
    orca = make("OrcaSlicer", "OrcaSlicer.conf", {"01": str(model)})
    slicer_sync.configure(app_paths.data_dir)
    running.add("bambu-studio.exe")

    rec = _move(model, "3D Models/3MF/benchy.3mf", StateDB(app_paths.db_file), root)

    # Bambu is open: its file is left alone (it would overwrite the edit). Orca is closed.
    assert _read(bambu)["recent_projects"] == {"001": str(model)}
    assert _read(orca)["recent_projects"] == {"01": rec["dest_path"]}
    assert slicer_sync.pending()[0]["apps"] == ["bambu"]
    assert (app_paths.data_dir / "slicer_pending_paths.json").is_file()

    running.clear()
    assert slicer_sync.flush() == 1
    assert _read(bambu)["recent_projects"] == {"001": rec["dest_path"]}
    assert not slicer_sync.has_pending()
    assert not (app_paths.data_dir / "slicer_pending_paths.json").exists()


def test_queue_survives_a_restart_and_follows_a_second_move(app_paths: AppPaths, slicers, tmp_path: Path) -> None:
    make, running = slicers
    first = str(tmp_path / "Downloads" / "a.3mf")
    middle = str(tmp_path / "Downloads" / "3D" / "a.3mf")
    final = str(tmp_path / "Downloads" / "Prints" / "a.3mf")
    bambu = make("BambuStudio", "BambuStudio.conf", {"001": first})
    slicer_sync.configure(app_paths.data_dir)
    running.add("bambu-studio.exe")

    assert slicer_sync.note_move(first, middle) is True
    slicer_sync.reset()  # the sorter quits while Bambu Studio is still open
    slicer_sync.configure(app_paths.data_dir)
    assert slicer_sync.note_move(middle, final) is True  # moved again before Bambu closed

    running.clear()
    slicer_sync.flush()
    assert _read(bambu)["recent_projects"] == {"001": final}


def test_undo_points_the_slicer_back(app_paths: AppPaths, slicers) -> None:
    make, _running = slicers
    root = app_paths.downloads_dir
    assert root is not None
    model = root / "benchy.3mf"
    model.write_bytes(b"3mf")
    bambu = make("BambuStudio", "BambuStudio.conf", {"001": str(model)})
    db = StateDB(app_paths.db_file)
    rec = _move(model, "3D Models/3MF/benchy.3mf", db, root)
    assert _read(bambu)["recent_projects"]["001"] == rec["dest_path"]

    res = fs_ops.undo_move(db, int(rec["id"]))
    assert res["restored"] == 1
    assert _read(bambu)["recent_projects"]["001"] == str(model.resolve())


def test_dialog_folder_follows_only_when_the_old_folder_is_gone(tmp_path: Path) -> None:
    gone = tmp_path / "Old Prints"
    kept = tmp_path / "Downloads"
    kept.mkdir()
    new_dir = tmp_path / "3D Models"
    data = {"recent": {"last_opened_folder": str(gone)}, "app": {"last_export_path": str(kept)}}
    changed = slicer_sync.apply_moves(
        data,
        [(str(gone / "a.3mf"), str(new_dir / "a.3mf")), (str(kept / "b.3mf"), str(new_dir / "b.3mf"))],
    )
    assert changed == 1
    assert data["recent"]["last_opened_folder"] == str(new_dir)
    assert data["app"]["last_export_path"] == str(kept)


def test_slicer_settings_damaged_mid_queue_are_left_for_later(app_paths: AppPaths, slicers, tmp_path: Path) -> None:
    make, _running = slicers
    old = str(tmp_path / "a.stl")
    bambu = make("BambuStudio", "BambuStudio.conf", {"001": old})
    slicer_sync._SYNC._pending.append({"old": old, "new": str(tmp_path / "b.stl"), "apps": ["bambu"]})
    bambu.write_bytes(bambu.read_bytes().replace(b"keep-me", b"half-written"))
    before = bambu.read_bytes()
    assert slicer_sync.flush() == 0
    assert bambu.read_bytes() == before
    assert slicer_sync.has_pending()


# --------------------------------------------------------------------------- holding files


def _service(app_paths: AppPaths) -> SorterService:
    cfg = Config.with_starter_defaults()
    cfg.settle_seconds = 0.0
    cfg.tutorial_completed = True
    save_config(cfg, app_paths)
    return SorterService(app_paths)


def test_file_open_in_a_running_slicer_waits_until_it_closes(app_paths: AppPaths, slicers) -> None:
    make, running = slicers
    svc = _service(app_paths)
    root = app_paths.downloads_dir
    assert root is not None
    stl = root / "bracket.stl"
    stl.write_bytes(b"solid bracket")
    old = time.time() - 60
    os.utime(stl, (old, old))
    make("BambuStudio", "BambuStudio.conf", {"001": str(stl)})
    running.add("bambu-studio.exe")

    res = svc._process_paths([stl], settle_seconds=0.0)
    assert res["moved"] == [] and stl.is_file()

    running.clear()
    res = svc._process_paths([stl], settle_seconds=0.0)
    assert len(res["moved"]) == 1 and not stl.exists()
    svc.db.close()


def test_a_running_slicer_does_not_hold_files_it_never_opened(app_paths: AppPaths, slicers) -> None:
    make, running = slicers
    svc = _service(app_paths)
    root = app_paths.downloads_dir
    assert root is not None
    stl = root / "fresh.stl"
    stl.write_bytes(b"solid fresh")
    make("BambuStudio", "BambuStudio.conf", {"001": "C:\\something-else.stl"})
    running.add("bambu-studio.exe")
    res = svc._process_paths([stl], settle_seconds=0.0)
    assert len(res["moved"]) == 1
    svc.db.close()
