"""Download Sorter makes no hidden folder in Downloads, and clears the one older versions left."""

from __future__ import annotations

import os
from pathlib import Path
import time

import pytest

from download_sorter import quick_switcher as qs
from download_sorter.config import Config, save_config
from download_sorter.service import STAGE_CHECK_SECONDS, SorterService

DAY = 24 * 3600.0


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _old_stage(root: Path, sources: list[Path], *, days: float = 2.0, name: str = "1a2b3c4d") -> Path:
    """The folder a version before 5.0.0 made: second names (hard links) of the picked files."""
    stage = root / qs.OLD_STAGE_DIR_NAME / name
    stage.mkdir(parents=True)
    for src in sources:
        os.link(src, stage / src.name)
    _age(stage, days)
    return stage


def _age(stage: Path, days: float) -> None:
    then = time.time() - days * DAY
    os.utime(stage, (then, then))


@pytest.fixture
def root(app_paths) -> Path:  # noqa: ANN001
    return app_paths.downloads_dir


@pytest.fixture
def service(app_paths):  # noqa: ANN001, ANN201
    save_config(Config(tutorial_completed=True), app_paths)
    svc = SorterService(app_paths)
    yield svc
    svc.stop()


def test_the_old_folder_goes_away_and_the_files_stay(root: Path) -> None:
    a, b = _write(root / "A" / "a.pdf", "a"), _write(root / "B" / "b.png", "b")
    _old_stage(root, [a, b])
    assert qs.clear_old_stages(root / qs.OLD_STAGE_DIR_NAME)
    assert not (root / qs.OLD_STAGE_DIR_NAME).exists()
    assert a.read_text() == "a" and b.read_text() == "b"


def test_an_empty_old_folder_goes_away(root: Path) -> None:
    (root / qs.OLD_STAGE_DIR_NAME).mkdir()
    assert qs.clear_old_stages(root / qs.OLD_STAGE_DIR_NAME)
    assert not (root / qs.OLD_STAGE_DIR_NAME).exists()


def test_files_picked_today_wait_a_day(root: Path) -> None:
    a = _write(root / "A" / "a.pdf", "a")
    stage = _old_stage(root, [a], days=0.1)
    assert not qs.clear_old_stages(root / qs.OLD_STAGE_DIR_NAME)
    assert (stage / "a.pdf").exists()


def test_the_only_copy_of_a_file_is_never_removed(root: Path) -> None:
    """Work saved in there, or a file whose original was deleted since."""
    a, b = _write(root / "A" / "a.pdf", "a"), _write(root / "B" / "b.png", "b")
    stage = _old_stage(root, [a, b])
    a.unlink()
    _write(stage / "letter.docx", "written there")
    _age(stage, 2)
    assert not qs.clear_old_stages(root / qs.OLD_STAGE_DIR_NAME)
    assert sorted(p.name for p in stage.iterdir()) == ["a.pdf", "letter.docx"]


def test_something_beside_the_picks_is_never_removed(root: Path) -> None:
    mine = _write(root / qs.OLD_STAGE_DIR_NAME / "mine.txt", "mine")
    assert not qs.clear_old_stages(root / qs.OLD_STAGE_DIR_NAME)
    assert mine.read_text() == "mine"


def test_the_app_clears_it_by_itself(service: SorterService, root: Path) -> None:
    a = _write(root / "A" / "a.pdf", "a")
    _old_stage(root, [a])
    service._clear_old_stage_folders()  # noqa: SLF001
    assert not (root / qs.OLD_STAGE_DIR_NAME).exists() and a.read_text() == "a"


def test_the_app_looks_again_an_hour_later(service: SorterService, root: Path) -> None:
    now = [1000.0]
    service._clock = lambda: now[0]  # noqa: SLF001
    a = _write(root / "A" / "a.pdf", "a")
    stage = _old_stage(root, [a], days=0.1)
    service._clear_old_stage_folders()  # noqa: SLF001
    assert stage.exists()
    _age(stage, 2)
    service._clear_old_stage_folders()  # noqa: SLF001
    assert stage.exists()
    now[0] += STAGE_CHECK_SECONDS
    service._clear_old_stage_folders()  # noqa: SLF001
    assert not (root / qs.OLD_STAGE_DIR_NAME).exists()


def test_a_clip_an_adobe_project_took_from_there_stays(
    service: SorterService, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clip, other = _write(root / "A" / "clip.mp4", "clip"), _write(root / "B" / "b.png", "b")
    stage = _old_stage(root, [clip, other])
    monkeypatch.setattr(service, "refresh_project_uses", lambda **_k: None)
    monkeypatch.setattr(service, "project_using", lambda p, cfg=None: "Film.prproj" if p.name == "clip.mp4" else "")
    service._clear_old_stage_folders()  # noqa: SLF001
    assert [p.name for p in stage.iterdir()] == ["clip.mp4"]


def test_an_older_window_gets_second_names_in_the_apps_own_folder(service: SorterService, root: Path, app_paths) -> None:  # noqa: ANN001
    a, b = _write(root / "A" / "a.pdf", "a"), _write(root / "B" / "b.png", "b")
    stage, staged = qs.stage_batch([a, b], app_paths.data_dir)
    assert [p.read_text() for p in staged] == ["a", "b"]
    assert app_paths.data_dir in stage.parents and sorted(p.name for p in root.iterdir()) == ["A", "B"]
    _age(stage, 2)
    service._clear_old_stage_folders()  # noqa: SLF001
    assert not qs.stage_root(app_paths.data_dir).exists()
    assert a.read_text() == "a" and b.read_text() == "b"


@pytest.mark.parametrize("older", [False, True])
def test_the_folder_is_only_used_when_the_window_refuses(root: Path, app_paths, fake_desktop, monkeypatch, older: bool) -> None:  # noqa: ANN001
    a, b = _write(root / "A" / "a.pdf", "a"), _write(root / "B" / "b.png", "b")
    dlg = fake_desktop.create_dialog()
    # What is found after each look: an older window complains twice about the first try.
    answers = [77, 78, 0, 0] if older else [0]
    monkeypatch.setattr(qs, "find_owned_error_dialog", lambda _h, wait=0.5: answers.pop(0))
    res = qs.inject_files_into_dialog(dlg, [a, b], data_dir=app_paths.data_dir)
    assert res.mode == "multi" and res.injected == [str(a.resolve()), str(b.resolve())]
    assert answers == [] and qs.stage_root(app_paths.data_dir).exists() is older
    assert sorted(p.name for p in root.iterdir()) == ["A", "B"]


def test_the_running_app_does_it(service: SorterService, root: Path) -> None:
    a = _write(root / "A" / "a.pdf", "a")
    _old_stage(root, [a])
    service.start()
    service._wake_event.set()  # noqa: SLF001
    assert qs.wait_until(lambda: not (root / qs.OLD_STAGE_DIR_NAME).exists(), timeout=10)
    assert a.read_text() == "a"
