"""Activity › Recent changes: pick one change, see where each file goes back, undo just that.

The list holds one row per change (a batch of moves, or a folder settings edit
that moved nothing). The right side previews the Undo file by file, and its
button undoes exactly that change.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from download_sorter.activity import RecentChange, headline

_STYLE = """
QListWidget#ChangeList { background: transparent; border: none; font-size: 13px; }
QListWidget#ChangeList::item { padding: 8px 10px; border-radius: 8px; color: #F5F5F7; }
QListWidget#ChangeList::item:selected { background: #0F3A66; }
QLabel#ChangeHeadline { font-size: 18px; font-weight: 700; color: #F5F5F7; }
QLabel#ChangeSection { font-size: 14px; font-weight: 700; color: #F5F5F7; }
QTreeWidget#RestoreTable { background: #141416; border: 1px solid #2C2C2E; border-radius: 10px; font-size: 13px; }
QTreeWidget#RestoreTable::item { padding: 5px 4px; }
"""


class RecentChangesPanel(QWidget):
    """A list of recent changes and the Undo preview of the selected one."""

    undo_requested = Signal(object)  # RecentChange

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setStyleSheet(_STYLE)
        self._changes: list[RecentChange] = []
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(12)
        self.list = QListWidget(self)
        self.list.setObjectName("ChangeList")
        self.list.setAccessibleName("Recent changes")
        self.list.setMinimumWidth(200)
        self.list.setMaximumWidth(280)
        self.list.currentRowChanged.connect(self._show)
        row.addWidget(self.list, 2)

        detail = QWidget(self)
        col = QVBoxLayout(detail)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(8)
        self.headline = QLabel("", detail)
        self.headline.setObjectName("ChangeHeadline")
        self.headline.setWordWrap(True)
        col.addWidget(self.headline)
        self.section = QLabel("Undo preview", detail)
        self.section.setObjectName("ChangeSection")
        col.addWidget(self.section)
        self.table = QTreeWidget(detail)
        self.table.setObjectName("RestoreTable")
        self.table.setAccessibleName("Where each file goes back")
        self.table.setColumnCount(2)
        self.table.setHeaderLabels(["File", "Restore to"])
        self.table.setRootIsDecorated(False)
        self.table.setSelectionMode(QTreeWidget.SelectionMode.NoSelection)
        self.table.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.header().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        col.addWidget(self.table, 1)
        self.note = QLabel("", detail)
        self.note.setObjectName("MutedText")
        self.note.setWordWrap(True)
        col.addWidget(self.note)
        btn_row = QHBoxLayout()
        self.undo_btn = QPushButton("Undo", detail)
        self.undo_btn.setObjectName("PrimaryButton")
        self.undo_btn.setToolTip("Put back exactly the files listed here")
        self.undo_btn.setAccessibleName("Undo this change")
        self.undo_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.undo_btn.clicked.connect(self._undo)
        btn_row.addWidget(self.undo_btn)
        btn_row.addStretch(1)
        col.addLayout(btn_row)
        row.addWidget(detail, 5)
        self.empty = QLabel("No changes yet.", self)
        self.empty.setObjectName("MutedText")
        col.addWidget(self.empty)
        self._show(-1)

    def set_changes(self, changes: list[RecentChange]) -> None:
        keep = self.current().key if self.current() is not None else ""
        self._changes = list(changes)
        self.list.blockSignals(True)
        self.list.clear()
        pick = 0
        for i, ch in enumerate(self._changes):
            item = QListWidgetItem(f"{ch.title}\n{ch.subtitle}")
            item.setToolTip(headline(ch))
            self.list.addItem(item)
            if ch.key == keep:
                pick = i
        self.list.blockSignals(False)
        if self._changes:
            self.list.setCurrentRow(pick)
            self._show(pick)
        else:
            self._show(-1)

    def current(self) -> RecentChange | None:
        i = self.list.currentRow() if hasattr(self, "list") else -1
        return self._changes[i] if 0 <= i < len(self._changes) else None

    def _show(self, index: int) -> None:
        ch = self._changes[index] if 0 <= index < len(self._changes) else None
        has = ch is not None
        for w in (self.headline, self.section, self.table, self.undo_btn, self.note):
            w.setVisible(has)
        self.empty.setVisible(not has)
        if ch is None:
            return
        self.headline.setText(headline(ch))
        self.table.clear()
        for r in ch.rows:
            self.table.addTopLevelItem(QTreeWidgetItem([r.filename, r.restore_to]))
        self.table.setVisible(bool(ch.rows))
        self.section.setVisible(bool(ch.rows))
        self.undo_btn.setText(ch.undo_label)
        self.undo_btn.setAccessibleName(ch.undo_label)
        can = bool(ch.undoable) if ch.batch_id else bool(ch.op_id)
        self.undo_btn.setEnabled(can)
        if ch.batch_id and not ch.undoable:
            self.note.setText("Already undone.")
        elif not ch.batch_id:
            self.note.setText("This change moved no files. Undo puts the folder settings back as they were.")
        else:
            self.note.setText("")

    def _undo(self) -> None:
        ch = self.current()
        if ch is not None:
            self.undo_requested.emit(ch)


__all__ = ["RecentChangesPanel"]
