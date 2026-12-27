"""The tryout copy: made-up files, its own settings, nothing outside its folder."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

_SPEC = importlib.util.spec_from_file_location(
    "try_first_run", Path(__file__).resolve().parents[1] / "tools" / "try_first_run.py"
)
assert _SPEC is not None and _SPEC.loader is not None
tryout = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(tryout)


def test_a_fresh_try_keeps_the_last_one(tmp_path: Path) -> None:
    folder = tmp_path / "try"
    downloads, settings = tryout.prepare(folder)
    assert {p.name for p in downloads.iterdir() if p.is_file()} == set(tryout.SAMPLES)
    (downloads / "mine.txt").write_text("mine")
    (settings / "config.json").write_text("{}")
    tryout.prepare(folder)
    assert (downloads / "mine.txt").is_file(), "opening it again keeps the try going"
    tryout.prepare(folder, fresh=True)
    assert not (downloads / "mine.txt").exists() and not (settings / "config.json").exists()
    assert [p.read_text() for p in folder.glob("earlier try */Downloads/mine.txt")] == ["mine"]


def test_a_folder_with_other_files_is_refused(tmp_path: Path) -> None:
    (tmp_path / "something.pdf").write_text("real")
    with pytest.raises(SystemExit):
        tryout.prepare(tmp_path)
    assert [p.name for p in tmp_path.iterdir()] == ["something.pdf"]
