"""Other places on the Folders screen, Ready to move on, and the inbox setting."""

from __future__ import annotations

import os
from pathlib import Path
import time

import pytest

from download_sorter import other_places as op
from download_sorter.config import Config


@pytest.fixture(autouse=True)
def _test_folders_like_a_users_own(monkeypatch: pytest.MonkeyPatch) -> None:
    """pytest's tmp_path sits in AppData\\Local\\Temp on Windows, which a place may
    never be, and a file made by a test can't be backdated to an older creation time.
    So here AppData isn't a system folder and only the change time says when a file
    arrived. (The AppData refusal has its own test.)"""
    for var in ("APPDATA", "LOCALAPPDATA"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(op, "created_at", lambda st: 0.0)


DAY = 86400.0


def _write(path: Path, data: bytes = b"data", age: float = 120.0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    t = time.time() - age
    os.utime(path, (t, t))
    return path


def _window(app_paths, v3_qapp, cfg: Config | None = None):  # noqa: ANN001, ANN202
    from download_sorter.config import save_config
    from download_sorter.service import SorterService
    from download_sorter.ui.main_window import MainWindow

    cfg = cfg or Config.with_starter_defaults()
    cfg.settle_seconds = 0.0
    cfg.paused = True
    save_config(cfg, app_paths)
    svc = SorterService(app_paths)
    win = MainWindow(svc)
    win.show()
    v3_qapp.processEvents()
    return win, svc


def _settle(v3_qapp, rounds: int = 40) -> None:  # noqa: ANN001
    for _ in range(rounds):
        v3_qapp.processEvents()
        time.sleep(0.01)


def test_adding_a_place_saves_it_moves_nothing_then_lists_files_with_one_undo(
    app_paths, v3_qapp, monkeypatch, tmp_path  # noqa: ANN001
) -> None:
    from download_sorter.ui.folders.places import AddPlaceSheet, ReadyDialog

    lib = tmp_path / "D" / "3D-Library"
    lib.mkdir(parents=True)
    root = app_paths.downloads_dir
    f = _write(root / "3D Models" / "benchy.stl", b"solid")
    win, svc = _window(app_paths, v3_qapp)
    tab = win.folders_tab
    shown: list[object] = []

    def _exec(dlg) -> bool:  # noqa: ANN001
        shown.append(dlg)
        if isinstance(dlg, AddPlaceSheet):
            dlg.folder.setText(str(lib))
            dlg.what.setCurrentIndex(dlg.what.findData("kinds"))
            for i in range(dlg.kinds.count()):
                if ".stl" in (dlg.kinds.itemData(i) or []):
                    dlg.kinds.setCurrentIndex(i)
            assert dlg.problem() == ""
            assert dlg.btn_ok.isEnabled()
            # Adding the place moves nothing.
            assert f.exists()
            return True
        assert isinstance(dlg, ReadyDialog)
        assert [Path(i.src).name for i in dlg.chosen()] == ["benchy.stl"]
        assert dlg.btn_move.text() == "Move 1 file"
        return True

    monkeypatch.setattr(tab, "exec_dialog", _exec)
    try:
        tab.add_place()
        _settle(v3_qapp, 80)
        assert [p.path for p in svc.config.other_places] == [str(lib)]
        assert svc.config.other_places[0].when == op.WHEN_NOW
        assert len(shown) == 2, "the Ready to move on list should open after adding"
        assert (lib / "benchy.stl").read_bytes() == b"solid"
        assert not f.exists()
        tab.places.load(svc.config.other_places)
        assert any("3D-Library" in b.text() for b in tab.places._rows)
        # Undo on the note puts the file back.
        assert tab.last_undo is not None
    finally:
        win.close()
        svc.stop(timeout=1.0)


def test_a_place_inside_downloads_or_missing_cant_be_added(app_paths, v3_qapp, tmp_path) -> None:  # noqa: ANN001
    from download_sorter.ui.folders.places import AddPlaceSheet

    (app_paths.downloads_dir / "Docs").mkdir(parents=True)
    dlg = AddPlaceSheet(Config(), app_paths.downloads_dir, ["Docs"])
    dlg.words.setText("receipt")
    dlg.what.setCurrentIndex(dlg.what.findData("words"))
    dlg.folder.setText(str(app_paths.downloads_dir / "Docs"))
    assert "inside Downloads" in dlg.error.text()
    assert not dlg.btn_ok.isEnabled()
    dlg.folder.setText(str(tmp_path / "Nope"))
    assert "isn't there" in dlg.error.text()
    assert not (tmp_path / "Nope").exists()
    dlg.deleteLater()


def test_the_place_page_shows_the_sentence_and_stopping_keeps_the_folder(
    app_paths, v3_qapp, tmp_path  # noqa: ANN001
) -> None:
    from download_sorter.ui.folders.folders_tab import PAGE_PLACE

    bills = tmp_path / "OneDrive" / "Bills-and-Receipts"
    _write(bills / "old receipt.pdf", b"kept")
    cfg = Config.with_starter_defaults()
    cfg.other_places = [op.OtherPlace(path=str(bills), keywords=["receipt", "invoice"])]
    win, svc = _window(app_paths, v3_qapp, cfg)
    tab = win.folders_tab
    try:
        tab.open_place(str(bills))
        _settle(v3_qapp)
        assert tab._page == PAGE_PLACE
        page = tab.page_place
        assert page.title.text() == "Bills-and-Receipts"
        assert "right away" in page.sentence.text()
        assert "receipt" in page.sentence.text()
        page._on_link("when")
        _settle(v3_qapp)
        assert svc.config.other_places[0].when == op.WHEN_LATER
        assert svc.config.inbox_enabled is True
        tab.remove_place(str(bills))
        _settle(v3_qapp)
        assert svc.config.other_places == []
        assert (bills / "old receipt.pdf").read_bytes() == b"kept"
        tab.last_undo()
        _settle(v3_qapp)
        assert [p.path for p in svc.config.other_places] == [str(bills)]
    finally:
        win.close()
        svc.stop(timeout=1.0)


def test_settings_has_the_inbox_switch_off_by_default(app_paths, v3_qapp) -> None:  # noqa: ANN001
    win, svc = _window(app_paths, v3_qapp)
    try:
        assert win.settings.chk_inbox.isChecked() is False
        assert win.settings.spin_inbox_days.value() == 30
        win.settings.spin_inbox_days.setValue(14)
        win.settings.chk_inbox.click()
        _settle(v3_qapp)
        assert svc.config.inbox_enabled is True
        assert svc.config.inbox_days == 14
    finally:
        win.close()
        svc.stop(timeout=1.0)


def test_ready_list_lets_you_untick_one_file_keep_it_and_snooze(
    app_paths, v3_qapp, monkeypatch, tmp_path  # noqa: ANN001
) -> None:
    from PySide6.QtCore import Qt

    from download_sorter.ui.folders.places import ReadyDialog

    lib = tmp_path / "Lib"
    lib.mkdir()
    root = app_paths.downloads_dir
    a = _write(root / "3D Models" / "a.stl", b"a")
    b = _write(root / "3D Models" / "b.stl", b"b")
    cfg = Config.with_starter_defaults()
    cfg.other_places = [op.OtherPlace(path=str(lib), extensions=[".stl"], layout="flat")]
    win, svc = _window(app_paths, v3_qapp, cfg)
    tab = win.folders_tab
    answers = []

    def _untick_b(dlg) -> bool:  # noqa: ANN001
        assert isinstance(dlg, ReadyDialog)
        row = next(r for r, it in dlg._files if Path(it.src).name == "b.stl")
        row.setCheckState(0, Qt.CheckState.Unchecked)
        v3_qapp.processEvents()  # the count follows once every ticked row has changed
        assert [Path(i.src).name for i in dlg.chosen()] == ["a.stl"]
        assert dlg.btn_move.text() == "Move 1 file"
        dlg.keep_box.setChecked(True)
        answers.append("moved")
        return True

    monkeypatch.setattr(tab, "exec_dialog", _untick_b)
    try:
        tab.open_ready()
        _settle(v3_qapp, 80)
        assert answers == ["moved"]
        assert (lib / "a.stl").exists() and not a.exists()
        assert b.exists()
        assert [p.lower() for p in svc.config.inbox_keep] == [str(b).lower()]
        assert svc.find_ready_to_move_on() == []  # b is kept, never offered again

        # Not now: the same files aren't mentioned again for a while, new ones are.
        c = _write(root / "3D Models" / "c.stl", b"c")

        def _not_now(dlg) -> bool:  # noqa: ANN001
            dlg._on_not_now()
            return False

        monkeypatch.setattr(tab, "exec_dialog", _not_now)
        tab.open_ready()
        _settle(v3_qapp, 40)
        assert svc.config.inbox_snooze_until > time.time() + 6 * DAY
        items = svc.find_ready_to_move_on()
        assert tab.ready_to_show(items) == []
        d = _write(root / "3D Models" / "d.stl", b"d")
        items = svc.find_ready_to_move_on()
        assert [Path(i.src).name for i in tab.ready_to_show(items)] == ["d.stl"]
        assert len(tab.ready_to_show(items, now=time.time() + 8 * DAY)) == 2
        assert c.exists() and d.exists()
    finally:
        win.close()
        svc.stop(timeout=1.0)
