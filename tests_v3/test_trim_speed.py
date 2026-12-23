"""The slow parts of 4.4, kept fast: work done once instead of once per file or per page."""

from __future__ import annotations

import copy
from pathlib import Path
import threading
import time

import pytest

from download_sorter import quick_switcher
from download_sorter.config import Config, Rule, save_config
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


# --- the Folders screen: files still in Downloads ----------------------------


@pytest.fixture
def folders(service_instance, app_paths: AppPaths, v3_qapp):  # noqa: ANN001, ANN201
    """The Folders screen after its first look at a Downloads folder with 30 loose files."""
    from download_sorter.ui.main_window import MainWindow

    cfg = Config.new_install()
    cfg.tutorial_completed = True
    service_instance.update_config(cfg)
    _files(app_paths.downloads_dir, 30, stem="loose")
    win = MainWindow(service_instance)
    _look_again(win.folders_tab, v3_qapp)
    yield win.folders_tab
    win.close()


def _look_again(tab, v3_qapp) -> None:  # noqa: ANN001
    """Look at Downloads and wait until the screen shows what was found."""
    seen: list[int] = []
    tab._scan_ready.connect(lambda _state: seen.append(1))
    tab.scan_disk()
    end = time.monotonic() + 10
    while not seen and time.monotonic() < end:
        v3_qapp.processEvents()
        time.sleep(0.005)
    assert seen, "the look at Downloads never finished"
    v3_qapp.processEvents()


@pytest.fixture
def real_threads(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run background work on its own thread, as the app does. Tests run it inline otherwise."""
    from download_sorter.ui import workers

    monkeypatch.setattr(workers, "async_enabled", lambda: True)


def _watch_routing(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """Note every waiting file that is routed: True when the window's own thread did it."""
    from download_sorter.ui.folders import folders_tab

    real = folders_tab.evaluate
    on_window: list[bool] = []

    def watched(cand, *args, **kwargs):  # noqa: ANN001, ANN202
        if cand.filename.startswith("loose_"):
            on_window.append(threading.current_thread() is threading.main_thread())
        return real(cand, *args, **kwargs)

    monkeypatch.setattr(folders_tab, "evaluate", watched)
    return on_window


def test_waiting_files_are_worked_out_away_from_the_window(  # noqa: ANN001
    folders, real_threads, v3_qapp, monkeypatch
) -> None:
    routed = _watch_routing(monkeypatch)

    _look_again(folders, v3_qapp)
    folders.refresh()
    folders.refresh()

    assert routed == [False] * 30
    assert len(folders.planned_moves()) == 30


def test_a_changed_folder_shows_at_once_for_waiting_files(folders, monkeypatch) -> None:  # noqa: ANN001
    before = {dest for _name, dest in folders.planned_moves()}
    routed = _watch_routing(monkeypatch)

    cfg = copy.deepcopy(folders.service.config)
    cfg.rules.insert(
        0, Rule(id="r-loose", name="Loose", destination="Notes", keywords=["loose"], extensions=[], domains=[])
    )
    folders.service.update_config(cfg)
    folders.refresh()

    assert before != {"Notes"}
    assert {dest for _name, dest in folders.planned_moves()} == {"Notes"}
    assert len(routed) == 30


def test_a_file_that_cannot_be_worked_out_does_not_stop_the_screen(  # noqa: ANN001
    folders, real_threads, v3_qapp, monkeypatch
) -> None:
    from download_sorter.ui.folders import folders_tab

    real = folders_tab.evaluate

    def only_the_window_can(cand, *args, **kwargs):  # noqa: ANN001, ANN202
        if threading.current_thread() is not threading.main_thread():
            raise OSError("the file is locked")
        return real(cand, *args, **kwargs)

    monkeypatch.setattr(folders_tab, "evaluate", only_the_window_can)
    _look_again(folders, v3_qapp)

    assert len(folders.planned_moves()) == 30


def test_the_list_of_waiting_files_is_filled_when_it_is_opened(folders) -> None:  # noqa: ANN001
    assert folders.tray_list.count() == 0
    assert "30" in folders.tray_toggle.text()

    folders.tray_toggle.click()

    assert folders.tray_list.count() == 30
    assert "loose_000.txt" in folders.tray_list.item(0).text()

    folders.tray_toggle.click()
    folders.refresh()

    assert folders.tray_list.count() == 0


@pytest.mark.parametrize(
    ("dest", "folder"),
    [
        (r"Documents\PDF\a.pdf", r"Documents\PDF"),
        ("Documents/PDF/a.pdf", r"Documents\PDF"),
        ("Documents/a.pdf", "Documents"),
        ("a.pdf", "."),
    ],
)
def test_the_folder_a_waiting_file_goes_to(dest: str, folder: str) -> None:
    from download_sorter.router import RouteDecision
    from download_sorter.ui.folders.folders_tab import FoldersTab

    assert FoldersTab._dest_folder(RouteDecision("move", Path(dest), "", "", "")) == folder
    assert FoldersTab._dest_folder(RouteDecision("leave", Path(dest), "", "", "")) == ""
    assert FoldersTab._dest_folder(RouteDecision("move", None, "", "", "")) == ""


def test_opening_the_window_builds_the_folder_list_only_when_it_changes(  # noqa: ANN001
    service_instance, app_paths, v3_qapp, monkeypatch
) -> None:
    from download_sorter.ui.folders.folders_tab import FoldersTab
    from download_sorter.ui.main_window import MainWindow

    cfg = Config.new_install()
    cfg.tutorial_completed = True
    service_instance.update_config(cfg)
    (app_paths.downloads_dir / "Documents").mkdir()
    rebuilds = _count_calls(monkeypatch, FoldersTab, "_rebuild_tree")

    win = MainWindow(service_instance)

    # From the settings at first, again with the window's first refresh, then once with
    # what is really in Downloads.
    assert len(rebuilds) == 3
    assert win.folders_tab.selected_path() == "Documents"
    assert win.folders_tab.tree.currentItem().text(0) == "Documents"

    win.folders_tab.scan_disk()  # nothing changed in Downloads
    assert len(rebuilds) == 3

    (app_paths.downloads_dir / "Images").mkdir()
    win.folders_tab.scan_disk()
    assert len(rebuilds) == 4
    win.close()


def test_a_folder_is_found_without_working_out_every_path(monkeypatch: pytest.MonkeyPatch) -> None:
    from download_sorter import folder_designer as fd
    from download_sorter.architecture import FolderArchitecture

    arch = fd.working_architecture(Config.with_starter_defaults())
    paths = [fd.path_of(arch, node) for node in arch.nodes]
    worked_out = _count_calls(monkeypatch, FolderArchitecture, "node_relative_path")

    for path in paths:
        assert fd.path_of(arch, fd.find_node(arch, path.upper().replace("\\", "/"))) == path
    assert fd.find_node(arch, "No such folder") is None
    assert fd.find_node(arch, "") is None

    assert len(worked_out) < 4 * len(paths)
