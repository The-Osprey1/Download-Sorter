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


# --- watching keys and windows ----------------------------------------------
# A Python filter on the whole application runs for every event of every widget. Two of
# them made opening the window about a quarter slower.


def _type(widget, keys) -> None:
    from itertools import count

    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent
    from PySide6.QtWidgets import QApplication

    ticks = _type.__dict__.setdefault("ticks", count(1))
    for key in keys:
        event = QKeyEvent(QEvent.Type.KeyPress, int(key), Qt.KeyboardModifier.NoModifier)
        event.setTimestamp(next(ticks))  # as from a real keyboard: no two presses at the same time
        QApplication.sendEvent(widget, event)


@pytest.fixture
def key_window(v3_qapp):
    from PySide6.QtWidgets import QLineEdit, QListWidget, QVBoxLayout, QWidget

    from download_sorter.ui.sorty_scenes import KonamiWatcher

    win = QWidget()
    win.box, win.list = QLineEdit(win), QListWidget(win)
    win.list.addItems(["one", "two", "three"])
    layout = QVBoxLayout(win)
    layout.addWidget(win.box)
    layout.addWidget(win.list)
    win.found = []
    win.watcher = KonamiWatcher(win)
    win.watcher.matched.connect(lambda: win.found.append(1))
    win.show()
    win.activateWindow()
    v3_qapp.processEvents()
    yield win
    win.close()
    win.deleteLater()
    v3_qapp.processEvents()


@pytest.mark.parametrize("where", ["box", "list"])
def test_the_secret_code_works_wherever_the_cursor_is(key_window, where) -> None:
    from download_sorter.ui.sorty_scenes import KONAMI

    getattr(key_window, where).setFocus()
    _type(getattr(key_window, where), KONAMI)
    key_window.box.setFocus()
    _type(key_window.box, KONAMI)

    assert len(key_window.found) == 2


def test_the_secret_code_ignores_other_windows(key_window, v3_qapp) -> None:
    from PySide6.QtWidgets import QLineEdit

    from download_sorter.ui.sorty_scenes import KONAMI

    other = QLineEdit()
    other.show()
    other.activateWindow()
    other.setFocus()
    v3_qapp.processEvents()
    _type(other, KONAMI)
    other.close()

    assert key_window.found == []


def test_nothing_listens_to_every_event_in_the_app(service_instance, v3_qapp, monkeypatch) -> None:
    from download_sorter.ui import accessibility
    from download_sorter.ui.main_window import MainWindow

    listening: list[str] = []
    monkeypatch.setattr(v3_qapp, "installEventFilter", lambda f: listening.append(type(f).__name__), raising=False)
    monkeypatch.setattr(v3_qapp, accessibility._FILTER_ATTR, None, raising=False)

    accessibility.install_screen_reader_names(v3_qapp)
    win = MainWindow(service_instance)
    win.close()

    assert listening == []


def test_an_alert_that_never_takes_focus_still_gets_names(v3_qapp) -> None:
    from download_sorter.ui.toasts import ToastNotification

    alert = ToastNotification("part.step", "3D Models", batch_id="b-1", folder_to_open=None)
    alert.show_animated()

    assert alert.close_btn.accessibleName() == "Close notification"
    alert.close()


# --- the Settings screen ----------------------------------------------------


def test_settings_are_built_when_first_opened(service_instance, v3_qapp) -> None:
    from download_sorter.ui.main_window import MainWindow
    from download_sorter.ui.settings_widgets import SettingRow

    win = MainWindow(service_instance)
    assert win.findChildren(SettingRow) == []

    cfg = Config.new_install()
    cfg.zip_peek_enabled = True
    cfg.inbox_days = 12
    service_instance.update_config(cfg)
    win.refresh_all()
    assert win.findChildren(SettingRow) == []

    win.section_buttons[2].click()

    assert win.findChildren(SettingRow)
    assert win.settings.chk_zip_peek.isChecked()
    assert win.settings.spin_inbox_days.value() == 12
    win.close()


def test_opening_settings_changes_nothing_that_is_saved(service_instance, v3_qapp, monkeypatch) -> None:
    from download_sorter.ui.main_window import MainWindow

    win = MainWindow(service_instance)
    saves = _count_calls(monkeypatch, service_instance, "update_config")
    before = service_instance.config.to_dict()

    win.section_buttons[2].click()
    v3_qapp.processEvents()

    assert saves == []
    assert service_instance.config.to_dict() == before
    win.close()
