"""4.0 clean look: a quiet toolbar, folder pages without boxes, one meaning per colour,
Activity as a day-by-day history, and results as a small note with Undo."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

from download_sorter import folder_designer as fd
from download_sorter.activity import day_label, moved_sentence, time_label


@pytest.fixture
def window(v3_qapp, app_paths):  # noqa: ANN001, ANN201
    from download_sorter.config import Config, save_config
    from download_sorter.service import SorterService
    from download_sorter.ui.main_window import MainWindow

    save_config(Config.with_starter_defaults(), app_paths)
    svc = SorterService(app_paths)
    win = MainWindow(svc)
    win.resize(1100, 760)
    win.show()
    v3_qapp.processEvents()
    yield win
    win.close()
    svc.stop(timeout=1.0)


def test_the_toolbar_has_the_folder_the_sections_and_one_switch(window) -> None:  # noqa: ANN001
    from PySide6.QtGui import QKeySequence
    from PySide6.QtWidgets import QAbstractButton

    bar = window.section_buttons[0].parentWidget().parentWidget()
    shown = [b for b in bar.findChildren(QAbstractButton) if b.isVisibleTo(window)]
    names = {b.accessibleName() or b.text() for b in shown}
    assert "Watched folders" in names and "Sort new downloads automatically" in names
    assert not any(n in names for n in ("Undo", "Open Folder", "Guide", "Tidy"))
    # Undo is still one key away.
    assert window._undo_shortcut.key() == QKeySequence(QKeySequence.StandardKey.Undo)
    # No status line at the bottom.
    assert not window.lbl_footer.isVisibleTo(window)


def test_the_folder_menu_opens_the_folder_and_the_guide(window, monkeypatch) -> None:  # noqa: ANN001
    from PySide6.QtWidgets import QMenu

    seen: list[list[str]] = []

    class _Menu(QMenu):
        def exec(self, *_a):  # noqa: ANN002, ANN202
            seen.append([x.text() for x in self.actions()])

    monkeypatch.setattr("download_sorter.ui.main_window.QMenu", _Menu)
    window._open_watch_switcher_menu()
    assert "Open in File Explorer" in seen[0] and "Show the guide" in seen[0]


def test_the_folder_sentence_is_plain_words_with_a_change_link() -> None:
    from download_sorter.ui.folders.folders_tab import _folder_sentence

    name, exts = next((n, list(e)) for n, e in fd.TYPE_CHOICES if len(e) > 3)
    docs = _folder_sentence(fd.FolderCues(extensions=exts))
    assert docs.startswith("Gets ") and f"and {len(exts) - 3} more)" in docs and 'href="change"' in docs
    assert name.lower() in docs.lower()
    loose = _folder_sentence(fd.FolderCues(extensions=[".xyz"]))
    assert loose.startswith("Gets .xyz files.")
    named = _folder_sentence(fd.FolderCues(keywords=["syllabus"], domains=["canvas.edu"]))
    assert "named “syllabus”" in named and "from canvas.edu" in named
    empty = _folder_sentence(fd.FolderCues())
    assert empty.startswith("Only files you put here yourself.") and 'href="start"' in empty


def test_folders_inside_are_folder_icons_and_handled_rows_fold(window, v3_qapp) -> None:  # noqa: ANN001
    from PySide6.QtWidgets import QToolButton

    tab = window.folders_tab
    assert tab.apply(lambda cfg: fd.add_folder(cfg, "School"))
    assert tab.apply(lambda cfg: fd.add_folder(cfg, "Math", "School"))
    tab.select_path("School")
    v3_qapp.processEvents()
    tiles = [t for t in tab.page_folder.sub_host.findChildren(QToolButton) if t.objectName() == "SubTile"]
    assert [t.accessibleName() for t in tiles] == ["Math"]
    # Everything else, Duplicates and Waiting sit under one folded row.
    assert not tab.handled_box.isVisibleTo(tab)
    tab.btn_handled.click()
    assert tab.handled_box.isVisibleTo(tab)
    assert tab.row_other.isVisibleTo(tab)


def test_activity_groups_changes_by_day(v3_qapp) -> None:  # noqa: ANN001
    from download_sorter.activity import RecentChange
    from download_sorter.ui.recent_changes import RecentChangesPanel

    now = dt.datetime(2026, 12, 2, 15, 42).timestamp()
    assert day_label(now, now) == "Today"
    assert day_label(now - 86400, now) == "Yesterday"
    assert day_label(dt.datetime(2026, 11, 20).timestamp(), now) == "Nov 20"
    assert time_label(now) == "3:42 PM"

    today = dt.datetime.combine(dt.date.today(), dt.time(0, 1)).timestamp()
    panel = RecentChangesPanel()
    panel.set_changes(
        [
            RecentChange("a", "Documents", "Moved 2 files", batch_id="a", undoable=2, when=today),
            RecentChange("b", "Images", "Moved 3 files", batch_id="b", undoable=3, when=today - 3600),
        ]
    )
    rows = [panel.list.item(i).text().split("\n")[0] for i in range(panel.list.count())]
    assert rows[0] == "Today" and rows[2] == "Yesterday"
    assert panel.current().key == "a"
    panel.list.setCurrentRow(3)
    assert panel.current().key == "b"


def test_the_note_after_tidy_names_where_files_went(tmp_path: Path) -> None:
    moves = [
        {"dest_path": str(tmp_path / "Documents" / "a.pdf")},
        {"dest_path": str(tmp_path / "Documents" / "b.pdf")},
        {"dest_path": str(tmp_path / "Images" / "c.png")},
    ]
    assert moved_sentence(moves, tmp_path) == "Moved 3 files into 2 folders"
    assert moved_sentence(moves[:1], tmp_path) == "Moved 1 file into Documents"


def test_notes_float_near_the_bottom_of_the_window(window, v3_qapp) -> None:  # noqa: ANN001
    window.banner.show_message("Moved 3 files into 2 folders.", kind="success", action_text="Undo", action=lambda: None)
    v3_qapp.processEvents()
    geo = window.banner.geometry()
    host = window.banner.parentWidget()
    assert geo.bottom() < host.height() and geo.top() > host.height() // 2
    assert abs((geo.left() + geo.right()) // 2 - host.width() // 2) <= 2


def test_new_folder_is_the_heading_plus_and_a_shortcut(window) -> None:  # noqa: ANN001
    tab = window.folders_tab
    assert not tab.btn_new.isVisibleTo(window)
    assert tab._new_shortcut.key().toString() == "Ctrl+Shift+N"
