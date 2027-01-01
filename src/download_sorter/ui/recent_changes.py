"""Activity › Recent changes: pick one change, see where each file goes back, undo just that.

The list holds one row per change (a batch of moves, or a folder settings edit
that moved nothing). The right side previews the Undo file by file, and its
button undoes exactly that change.
"""

from __future__ import annotations

import re

from PySide6.QtCore import QEvent, QObject, Qt, Signal
from PySide6.QtGui import QFontMetrics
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

from download_sorter.activity import RecentChange, day_label, headline, time_label

_STYLE = """
QListWidget#ChangeList { background: transparent; border: none; font-size: 13px; }
QListWidget#ChangeList::item { padding: 7px 10px; border-radius: 7px; color: #F5F5F7; }
QListWidget#ChangeList::item:selected { background: #0A84FF; color: #FFFFFF; }
QLabel#ChangeHeadline { font-size: 18px; font-weight: 700; color: #F5F5F7; }
QLabel#ChangeSection { font-size: 14px; font-weight: 700; color: #F5F5F7; }
QTreeWidget#RestoreTable { background: #141416; border: 1px solid #2C2C2E; border-radius: 10px; font-size: 13px; }
QTreeWidget#RestoreTable::item { padding: 5px 4px; }
"""


# What a row's own padding (see _STYLE) and the list's margins take from its width.
_ROW_PADDING = 28


def two_lines(text: str, width: int, metrics: QFontMetrics) -> list[str]:
    """``text`` on one line, or on two when it is wider than ``width``.

    What still doesn't fit is shortened in the middle, so the end, which names the folder
    a file went to, always shows.
    """
    if metrics.horizontalAdvance(text) <= width:
        return [text]
    words = text.split(" ")
    taken = 1
    while taken < len(words) and metrics.horizontalAdvance(" ".join(words[: taken + 1])) <= width:
        taken += 1
    halves = [" ".join(words[:taken]), " ".join(words[taken:])]
    return [metrics.elidedText(half, Qt.TextElideMode.ElideMiddle, width) for half in halves if half]


class RecentChangesPanel(QWidget):
    """A list of recent changes and the Undo preview of the selected one."""

    undo_requested = Signal(object)  # RecentChange

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setStyleSheet(_STYLE)
        self._changes: list[RecentChange] = []
        # List row -> index in self._changes (day headings map to -1).
        self._row_change: list[int] = []
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(12)
        self.list = QListWidget(self)
        self.list.setObjectName("ChangeList")
        self.list.setAccessibleName("Recent changes")
        self.list.setMinimumWidth(240)
        self.list.setMaximumWidth(380)
        # Long lines go on below (_fit_lines) and show whole on hover, never scrolled sideways.
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.viewport().installEventFilter(self)
        self.list.currentRowChanged.connect(self._on_row)
        row.addWidget(self.list, 3)

        detail = QWidget(self)
        col = QVBoxLayout(detail)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(8)
        self.headline = QLabel("", detail)
        self.headline.setObjectName("ChangeHeadline")
        self.headline.setWordWrap(True)
        col.addWidget(self.headline)
        self.section = QLabel("What moved", detail)
        self.section.setObjectName("ChangeSection")
        col.addWidget(self.section)
        self.table = QTreeWidget(detail)
        self.table.setObjectName("RestoreTable")
        self.table.setAccessibleName("Where each file went and where Undo puts it back")
        self.table.setColumnCount(3)
        self.table.setHeaderLabels(["File", "Moved to", "Undo puts it back in"])
        self.table.setRootIsDecorated(False)
        self.table.setSelectionMode(QTreeWidget.SelectionMode.NoSelection)
        # The columns are fitted to the width (_fit_columns), long names are shortened in
        # the middle and shown whole on hover: a sideways scrollbar would lie over the last row.
        self.table.header().setStretchLastSection(False)
        self.table.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column in (1, 2):
            self.table.header().setSectionResizeMode(column, QHeaderView.ResizeMode.Fixed)
        self.table.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.table.viewport().installEventFilter(self)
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
        self.empty = QLabel(
            "Nothing sorted yet.\nEach time files are moved, the change shows up here with an Undo button.",
            self,
        )
        self.empty.setObjectName("MutedText")
        self.empty.setWordWrap(True)
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        col.addWidget(self.empty, 1)
        self._show(-1)

    def set_changes(self, changes: list[RecentChange]) -> None:
        """Newest first, grouped under Today, Yesterday and earlier days."""
        keep = self.current().key if self.current() is not None else ""
        self._changes = list(changes)
        self._row_change = []
        self.list.blockSignals(True)
        self.list.clear()
        pick_row = -1
        last_day = None
        heading_font = self.list.font()
        heading_font.setBold(True)
        for i, ch in enumerate(self._changes):
            day = day_label(ch.when)
            if day != last_day:
                head = QListWidgetItem(day)
                head.setFlags(Qt.ItemFlag.NoItemFlags)
                head.setFont(heading_font)
                head.setForeground(Qt.GlobalColor.gray)
                self.list.addItem(head)
                self._row_change.append(-1)
                last_day = day
            item = QListWidgetItem(headline(ch))
            item.setToolTip(headline(ch))
            # The row may shorten the name; a screen reader still reads all of it.
            item.setData(Qt.ItemDataRole.AccessibleTextRole, f"{headline(ch)}, {time_label(ch.when)}".rstrip(", "))
            self.list.addItem(item)
            self._row_change.append(i)
            if ch.key == keep or (pick_row < 0 and not keep):
                pick_row = self.list.count() - 1
        self._fit_lines()
        self.list.blockSignals(False)
        if self._changes:
            if pick_row < 0:
                pick_row = self._row_change.index(0)
            self.list.setCurrentRow(pick_row)
            self._show(self._row_change[pick_row])
        else:
            self._show(-1)

    def _on_row(self, row: int) -> None:
        self._show(self._row_change[row] if 0 <= row < len(self._row_change) else -1)

    def current(self) -> RecentChange | None:
        row = self.list.currentRow() if hasattr(self, "list") else -1
        i = self._row_change[row] if 0 <= row < len(getattr(self, "_row_change", [])) else -1
        return self._changes[i] if 0 <= i < len(self._changes) else None

    def _show(self, index: int) -> None:
        ch = self._changes[index] if 0 <= index < len(self._changes) else None
        has = ch is not None
        for w in (self.headline, self.section, self.table, self.undo_btn, self.note):
            w.setVisible(has)
        self.empty.setVisible(not has)
        # With no changes at all, the empty list goes too, so the note sits in the middle.
        self.list.setVisible(bool(self._changes))
        if ch is None:
            return
        # A long file name may break after _ - or a dot, or it would push the window wider.
        self.headline.setText(re.sub(r"(?<=[_.\-])(?=\w)", "\u200b", headline(ch)))
        self.table.clear()
        for r in ch.rows:
            item = QTreeWidgetItem([r.filename, r.moved_to or "—", r.restore_to])
            for column in range(3):
                item.setToolTip(column, item.text(column))
            self.table.addTopLevelItem(item)
        self._fit_columns()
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

    def _fit_lines(self) -> None:
        """Write each change on one line, or two when it is long, with its time below."""
        metrics = self.list.fontMetrics()
        width = self.list.viewport().width() - _ROW_PADDING
        for row, i in enumerate(self._row_change):
            if i < 0:
                continue
            lines = two_lines(headline(self._changes[i]), width, metrics)
            when = time_label(self._changes[i].when)
            self.list.item(row).setText("\n".join([*lines, when] if when else lines))

    def _fit_columns(self) -> None:
        """Give "Moved to" and "Undo puts it back in" what they need, up to a share of the width."""
        width = self.table.viewport().width()
        if width <= 0:
            return
        header = self.table.header()
        for column, share in ((1, 0.40), (2, 0.30)):
            need = max(self.table.sizeHintForColumn(column), header.sectionSizeHint(column)) + 12
            header.resizeSection(column, min(need, int(width * share)))

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802
        if event.type() == QEvent.Type.Resize:
            if watched is self.list.viewport():
                self._fit_lines()
            elif watched is self.table.viewport():
                self._fit_columns()
        return super().eventFilter(watched, event)

    def _undo(self) -> None:
        ch = self.current()
        if ch is not None:
            self.undo_requested.emit(ch)


__all__ = ["RecentChangesPanel"]
