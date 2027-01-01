"""The "Move files into …?" sheet: every file, where it is now, and where it goes.

It shows a ``MovePlan`` exactly as worked out, so the names, places, counts and
the reasons a file waits all come from the plan that runs when the person agrees.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QScrollArea,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from download_sorter.move_plan import MovePlan, PlannedMove, crumb
from download_sorter.ui.folders.folders_tab import _STYLE, _quiet_button
from download_sorter.ui.motion import make_vector_icon

_SHEET_STYLE = """
QDialog#MovePreview { background: #1C1C1E; }
QLabel#SheetTitle { font-size: 22px; font-weight: 700; color: #F5F5F7; }
QLabel#SheetSub { font-size: 14px; color: #AEAEB2; }
QTreeWidget#PlanTable { background: #141416; border: 1px solid #2C2C2E; border-radius: 10px; font-size: 13px; }
QTreeWidget#PlanTable::item { padding: 6px 4px; }
QScrollArea#HeldList, QScrollArea#HeldList > QWidget > QWidget { background: transparent; }
QFrame#HeldRow { background: #1F1F22; border: 1px solid #2C2C2E; border-radius: 10px; }
QLabel#HeldName { color: #F5F5F7; font-size: 13px; }
QLabel#HeldWhy { color: #AEAEB2; font-size: 13px; }
"""


HELD_LIST_HEIGHT = 180


def _short_to(dest_folder: str, base: str) -> str:
    """``Projects\\Desk Lamp\\Documents`` shown as ``Desk Lamp › Documents`` when ``base`` is the project."""
    parts = [p for p in dest_folder.split("\\") if p]
    base_parts = [p for p in base.replace("/", "\\").split("\\") if p]
    if base_parts and [p.lower() for p in parts[: len(base_parts)]] == [p.lower() for p in base_parts]:
        parts = [base_parts[-1], *parts[len(base_parts) :]]
    return " › ".join(parts) if parts else "Downloads"


def _from_label(item: PlannedMove, default_folder: str) -> str:
    folder = item.from_folder
    if folder and default_folder and folder.lower() == default_folder.replace("/", "\\").strip("\\").lower():
        return folder.split("\\")[-1]
    return crumb(folder)


class MovePreviewDialog(QDialog):
    """Ask before moving: "Move files into Desk Lamp?" with File, From and To for each file."""

    def __init__(
        self,
        plan: MovePlan,
        target: str,
        parent: QWidget | None = None,
        *,
        default_folder: str = "Other",
    ) -> None:
        super().__init__(parent)
        self.setObjectName("MovePreview")
        self.plan = plan
        leaf = target.replace("/", "\\").strip("\\").split("\\")[-1] or "Downloads"
        self.setWindowTitle("Move files")
        self.setModal(True)
        self.setMinimumWidth(560)
        self.setStyleSheet(_STYLE + _SHEET_STYLE)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 22, 24, 18)
        lay.setSpacing(12)
        self.title = QLabel(f"Move files into {leaf}?", self)
        self.title.setObjectName("SheetTitle")
        self.title.setWordWrap(True)
        lay.addWidget(self.title)
        sub = QLabel("Review the files before they move.", self)
        sub.setObjectName("SheetSub")
        lay.addWidget(sub)

        self.table = QTreeWidget(self)
        self.table.setObjectName("PlanTable")
        self.table.setAccessibleName("Files that will move")
        self.table.setColumnCount(3)
        self.table.setHeaderLabels(["File", "From", "To"])
        self.table.setRootIsDecorated(False)
        self.table.setSelectionMode(QTreeWidget.SelectionMode.NoSelection)
        self.table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        header = self.table.header()
        header.setStretchLastSection(True)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        base = target.replace("/", "\\").strip("\\")
        for item in plan.moves:
            to = _short_to(item.dest_folder, base)
            if item.dest_name != item.filename:
                to += f" › {item.dest_name}"
            row = QTreeWidgetItem([item.filename, _from_label(item, default_folder), to])
            row.setToolTip(0, item.src)
            self.table.addTopLevelItem(row)
        self.table.setVisible(bool(plan.moves))
        rows = max(1, min(len(plan.moves), 8))
        self.table.setMinimumHeight(36 + rows * 34)
        lay.addWidget(self.table, 1)

        # These scroll: a long list must not push the buttons off the screen.
        self.held_rows: list[tuple[str, str]] = []
        held_box = QWidget(self)
        held_lay = QVBoxLayout(held_box)
        held_lay.setContentsMargins(0, 0, 0, 0)
        held_lay.setSpacing(8)
        for item in plan.held:
            frame = QFrame(held_box)
            frame.setObjectName("HeldRow")
            row_lay = QHBoxLayout(frame)
            row_lay.setContentsMargins(12, 8, 12, 8)
            row_lay.setSpacing(10)
            icon = QLabel(frame)
            icon.setPixmap(make_vector_icon("pause", "#AEAEB2", 18).pixmap(18, 18))
            row_lay.addWidget(icon)
            name = QLabel(item.filename, frame)
            name.setObjectName("HeldName")
            name.setToolTip(item.src)
            row_lay.addWidget(name, 1)
            why = QLabel(item.hold, frame)
            why.setObjectName("HeldWhy")
            row_lay.addWidget(why)
            held_lay.addWidget(frame)
            self.held_rows.append((item.filename, item.hold))
        if plan.held:
            self.held_list = QScrollArea(self)
            self.held_list.setObjectName("HeldList")
            self.held_list.setWidgetResizable(True)
            self.held_list.setFrameShape(QFrame.Shape.NoFrame)
            self.held_list.setWidget(held_box)
            self.held_list.setFixedHeight(min(held_box.sizeHint().height(), HELD_LIST_HEIGHT))
            lay.addWidget(self.held_list)
        else:
            held_box.hide()

        self.empty = QLabel("Nothing can move right now.", self)
        self.empty.setObjectName("SheetSub")
        self.empty.setVisible(not plan.moves)
        lay.addWidget(self.empty)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.cancel_btn = _quiet_button("Cancel", "Close without moving any files", self)
        self.cancel_btn.clicked.connect(self.reject)
        buttons.addWidget(self.cancel_btn)
        n = len(plan.moves)
        self.move_btn = _quiet_button(
            f"Move {n} file{'s' if n != 1 else ''}", "Move the files listed above", self, "Primary"
        )
        self.move_btn.setDefault(True)
        self.move_btn.setEnabled(n > 0)
        self.move_btn.clicked.connect(self.accept)
        buttons.addWidget(self.move_btn)
        lay.addLayout(buttons)

    def rows(self) -> list[tuple[str, str, str]]:
        out = []
        for i in range(self.table.topLevelItemCount()):
            it = self.table.topLevelItem(i)
            out.append((it.text(0), it.text(1), it.text(2)))
        return out


def plan_target_label(plan: MovePlan) -> str:
    """The folder a plan fills, for the sheet's title."""
    return plan.folders[0] if plan.folders else (Path(plan.moves[0].dest_folder).name if plan.moves else "")


__all__ = ["MovePreviewDialog", "plan_target_label"]
