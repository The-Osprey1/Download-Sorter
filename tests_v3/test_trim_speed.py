"""The slow parts of 4.4, kept fast: work done once instead of once per file or per page."""

from __future__ import annotations

from pathlib import Path
import time

import pytest

from download_sorter import quick_switcher
from download_sorter.config import Config, save_config
from download_sorter.paths import AppPaths
from download_sorter.quick_switcher import get_recent_file, record_recent_file, record_recent_files
from download_sorter.service import SorterService


def _count_calls(monkeypatch: pytest.MonkeyPatch, owner: object, name: str) -> list[int]:
    """Count calls to ``owner.name`` while it keeps doing its real work."""
    real = getattr(owner, name)
    calls: list[int] = []

    def counted(*args, **kwargs):
        calls.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(owner, name, counted)
    return calls


def _files(folder: Path, count: int, stem: str = "file") -> list[Path]:
    folder.mkdir(parents=True, exist_ok=True)
    out = []
    for i in range(count):
        path = folder / f"{stem}_{i:03d}.txt"
        path.write_text(f"{stem} {i}", encoding="utf-8")
        out.append(path)
    return out


def _names(data_dir: Path) -> list[str]:
    recent = get_recent_file(data_dir=data_dir)
    return [i["name"] for i in recent["items"]] if recent else []


# --- the recent files list -------------------------------------------------


@pytest.fixture
def sorted_batch(app_paths: AppPaths):
    cfg = Config.with_starter_defaults()
    cfg.settle_seconds = 0.0
    save_config(cfg, app_paths)
    service = SorterService(app_paths)
    _files(service.watch_root, 12, "notes")
    return service


def test_one_tidy_saves_the_recent_list_once(sorted_batch: SorterService, monkeypatch: pytest.MonkeyPatch) -> None:
    writes = _count_calls(monkeypatch, quick_switcher, "_write_state_data")

    res = sorted_batch.scan_top_level_now(settle_seconds=0.0)

    assert len(res["moved"]) == 12
    assert len(writes) == 1
    assert _names(sorted_batch.paths.data_dir) == [Path(m["dest_path"]).name for m in res["moved"]]


def test_one_undo_saves_the_recent_list_once(sorted_batch: SorterService, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(quick_switcher, "resolve_state_file", lambda _d=None: sorted_batch.paths.data_dir / "recent.json")
    keep = _files(sorted_batch.watch_root / "Kept", 1, "kept")[0]
    res = sorted_batch.scan_top_level_now(settle_seconds=0.0)
    record_recent_files([keep], batch_id=res["batch_id"], downloads_root=sorted_batch.watch_root)
    writes = _count_calls(monkeypatch, quick_switcher, "_write_state_data")

    assert sorted_batch.undo_batch_id(res["batch_id"])["restored"] == 12

    assert len(writes) == 1
    assert _names(sorted_batch.paths.data_dir) == ["kept_000.txt"]


@pytest.mark.parametrize("batch_id", [None, "tidy-1"])
@pytest.mark.parametrize("earlier_age", [5.0, 500.0])
def test_saving_the_list_once_gives_the_same_list_as_one_by_one(tmp_path: Path, batch_id, earlier_age) -> None:
    files = _files(tmp_path / "Downloads" / "Docs", 60)
    earlier = _files(tmp_path / "Downloads" / "Docs", 3, "earlier")
    files[7].unlink()  # gone again before the list is saved
    batch = [*files, files[59], earlier[1]]
    now = time.time()
    lists = []
    for way in ("one", "all"):
        data = tmp_path / way
        data.mkdir()
        root = tmp_path / "Downloads"
        for path in earlier:
            record_recent_file(path, root, "before", now=now - earlier_age, data_dir=data)
        if way == "one":
            for path in batch:
                record_recent_file(path, root, batch_id, now=now, data_dir=data)
        else:
            record_recent_files(batch, root, batch_id, now=now, data_dir=data)
        recent = get_recent_file(data_dir=data)
        assert recent is not None
        lists.append([{k: v for k, v in item.items()} for item in recent["items"]])

    assert lists[0] == lists[1]
    assert len(lists[0]) == 50


def test_an_empty_batch_leaves_the_recent_list_alone(tmp_path: Path) -> None:
    record_recent_files([], tmp_path, "tidy-1", data_dir=tmp_path)

    assert get_recent_file(data_dir=tmp_path) is None
