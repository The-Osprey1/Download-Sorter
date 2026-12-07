"""Tidy says why .3mf files stay put while a slicer that lists them is open.

Dec 2026: the owner pressed Tidy with Bambu Studio open and the app said
"Downloads is already tidy" while four .3mf files stayed loose. They moved
once Bambu Studio closed, so the note must name the slicer instead.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

from download_sorter import slicer_sync
from download_sorter.activity import slicer_wait_sentence
from download_sorter.config import Config, save_config
from download_sorter.paths import AppPaths
from download_sorter.service import SorterService


def _old_file(path: Path) -> Path:
    path.write_bytes(b"model")
    past = time.time() - 3600
    os.utime(path, (past, past))
    return path


def test_sentence_names_the_slicer_and_what_to_do() -> None:
    assert slicer_wait_sentence({}) == ""
    assert slicer_wait_sentence(None) == ""
    assert slicer_wait_sentence({"Bambu Studio": 0}) == ""
    assert slicer_wait_sentence({"Bambu Studio": 1}) == (
        "1 file stayed in Downloads because Bambu Studio is open with it in its recent list. "
        "Close Bambu Studio and tidy again."
    )
    assert slicer_wait_sentence({"Bambu Studio": 3, "OrcaSlicer": 1}) == (
        "4 files stayed in Downloads because Bambu Studio and OrcaSlicer are open with them in "
        "their recent lists. Close Bambu Studio and OrcaSlicer and tidy again."
    )


def test_tidy_reports_files_waiting_for_an_open_slicer(app_paths: AppPaths, monkeypatch) -> None:  # noqa: ANN001
    root = app_paths.downloads_dir
    cfg = Config.new_install()
    cfg.hold_3mf_enabled = False
    cfg.settle_seconds = 0.0
    save_config(cfg, app_paths)
    svc = SorterService(app_paths)
    try:
        listed = _old_file(root / "ModernWatchStand4.3mf")
        free = _old_file(root / "Gasket.3mf")
        monkeypatch.setattr(
            slicer_sync,
            "open_in_running_slicer",
            lambda p: "Bambu Studio" if Path(p).name == listed.name else "",
        )
        res = svc.tidy_planned({str(listed): "3D Models", str(free): "3D Models"})
        assert listed.exists() and not free.exists(), res
        assert res["held"] == 1
        assert res["waiting_for_slicer"] == {"Bambu Studio": 1}

        # Bambu Studio closed: the same Tidy now moves it and reports nothing waiting.
        monkeypatch.setattr(slicer_sync, "open_in_running_slicer", lambda p: "")
        res = svc.tidy_planned({str(listed): "3D Models"})
        assert not listed.exists()
        assert res["waiting_for_slicer"] == {}
    finally:
        svc.stop(timeout=1.0)
