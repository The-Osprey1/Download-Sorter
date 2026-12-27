"""The first-run welcome: one screen that shows where the person's own files would go.

It lists the folders their loose files would go to, with counts and example names.
"Move my 18 files" moves exactly those, "Leave them" keeps them where they are and
sorts only new downloads, and "See or change every file" opens Tidy's review.

The sheet only asks; the caller applies the answer, so nothing changes on disk here.
Closing the window any other way means "leave".
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from download_sorter.fixes import PlanItem
from download_sorter.ui.motion import SortyMascotWidget

_STYLE = """
QDialog#WelcomeSheet { background-color: #111113; }
QLabel#WelcomeTitle { color: #F5F5F7; font-size: 24px; font-weight: 700; }
QLabel#WelcomeBody { color: #A1A1A6; font-size: 14px; }
QLabel#WelcomeSmall { color: #A1A1A6; font-size: 12px; }
QLabel#WelcomeNote { color: #D1D1D6; font-size: 13px; }
QLabel#WelcomeTick { color: #30D158; font-size: 14px; font-weight: 700; }
QFrame#WelcomeRow { background-color: #1C1C1E; border: none; border-radius: 10px; }
QLabel#WelcomeRowName { color: #F5F5F7; font-size: 14px; font-weight: 600; }
QLabel#WelcomeRowCount { color: #D1D1D6; font-size: 13px; }
QFrame#WelcomeLine { background-color: #2C2C2E; border: none; }
QPushButton#WelcomePrimary {
    background-color: #0A6FDB; border: 1px solid #0A6FDB; color: #FFFFFF;
    border-radius: 10px; padding: 10px 20px; font-size: 14px; font-weight: 600;
}
QPushButton#WelcomePrimary:hover { background-color: #2B86E8; }
QPushButton#WelcomePrimary:disabled { background-color: #2C2C2E; border-color: #2C2C2E; color: #8E8E93; }
QPushButton#WelcomeSecond {
    background-color: #2C2C2E; border: 1px solid #2C2C2E; color: #F5F5F7;
    border-radius: 10px; padding: 10px 18px; font-size: 14px; font-weight: 600;
}
QPushButton#WelcomeSecond:hover { background-color: #3A3A3C; }
QPushButton#WelcomeLink {
    background: transparent; border: none; color: #409CFF; padding: 4px 0; font-weight: 600; text-align: left;
}
QPushButton#WelcomeLink:hover { color: #6CB4FF; }
"""

MOVE = "move"
LEAVE = "leave"
REVIEW = "review"

MAX_ROWS = 8
_NAME_CHARS = 24


@dataclass(frozen=True)
class FolderLine:
    """One folder on the welcome: how many files would go there, and two of their names."""

    name: str
    count: int
    examples: tuple[str, ...] = ()


@dataclass
class SetupPlan:
    """What the welcome shows about one Downloads folder."""

    items: list[PlanItem] = field(default_factory=list)  # loose files and where each would go
    existing: list[str] = field(default_factory=list)  # names of the folders already there
    staying: int = 0  # loose files that stay whatever the answer
    unreadable: bool = False  # the folder can't be opened (gone, or its drive isn't connected)


def folder_summary(items: list[PlanItem]) -> list[FolderLine]:
    """The top folders ``items`` go to, most files first."""
    groups: dict[str, tuple[str, list[str]]] = {}
    for item in items:
        top = item.dest.split("\\")[0]
        groups.setdefault(top.lower(), (top, []))[1].append(item.filename)
    lines = [FolderLine(name, len(files), tuple(files[:2])) for name, files in groups.values()]
    return sorted(lines, key=lambda line: (-line.count, line.name.lower()))


def _files(n: int) -> str:
    return f"{n} file{'' if n == 1 else 's'}"


def _short(name: str) -> str:
    """A long file name with its middle left out, so its type still shows."""
    return name if len(name) <= _NAME_CHARS else f"{name[:_NAME_CHARS - 10]}…{name[-9:]}"


def existing_sentence(names: list[str]) -> str:
    """What happens to the folders already in Downloads, or "" with none."""
    if not names:
        return ""
    if len(names) == 1:
        return f"Your folder {names[0]} stays, with everything in it."
    if len(names) <= 3:
        listed = ", ".join(names[:-1]) + f" and {names[-1]}"
        return f"Your {len(names)} folders, {listed}, stay, with everything in them."
    return f"Your {len(names)} folders stay, with everything in them."


class WelcomeSheet(QDialog):
    """Asks once what to do with the files already there. Read :attr:`answer` when it closes."""

    def __init__(
        self,
        watch_folder: str,
        plan: SetupPlan,
        *,
        change_folder: Callable[[], str] | None = None,
        look_again: Callable[[Callable[[SetupPlan], None]], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("WelcomeSheet")
        self.setWindowTitle("Welcome to Download Sorter")
        self.setModal(True)
        self.setStyleSheet(_STYLE)
        self.resize(860, 620)
        self._change_folder = change_folder
        self._look_again = look_again
        self.answer = LEAVE
        self.plan = plan
        self.notes: list[str] = []

        lay = QVBoxLayout(self)
        lay.setContentsMargins(44, 28, 44, 22)
        lay.setSpacing(16)

        head = QHBoxLayout()
        head.setSpacing(18)
        self.mascot = SortyMascotWidget(size=80, parent=self)
        self.mascot.setToolTip("Sorty")
        head.addWidget(self.mascot, 0, Qt.AlignmentFlag.AlignVCenter)
        col = QVBoxLayout()
        col.setSpacing(6)
        self.title = self._label("", "WelcomeTitle", wrap=True)
        self.body = self._label("", "WelcomeBody", wrap=True)
        col.addStretch(1)
        col.addWidget(self.title)
        col.addWidget(self.body)
        col.addStretch(1)
        head.addLayout(col, 1)
        lay.addLayout(head)

        self._middle = QVBoxLayout()
        self._middle.setSpacing(0)
        self._list: QWidget | None = None
        lay.addLayout(self._middle)
        lay.addStretch(1)

        buttons = QHBoxLayout()
        buttons.setSpacing(10)
        self.primary = QPushButton("Start sorting", self)
        self.primary.setObjectName("WelcomePrimary")
        self.primary.clicked.connect(self._on_primary)
        self.secondary = QPushButton("Leave them, only sort new downloads", self)
        self.secondary.setObjectName("WelcomeSecond")
        self.secondary.setToolTip("These files stay where they are. You can move them later with Tidy.")
        self.secondary.clicked.connect(lambda: self._finish(LEAVE))
        self.review = QPushButton("See or change every file", self)
        self.review.setObjectName("WelcomeLink")
        self.review.setToolTip("Look at each file and pick another folder for any of them, before anything moves")
        self.review.clicked.connect(lambda: self._finish(REVIEW))
        buttons.addWidget(self.primary)
        buttons.addWidget(self.secondary)
        buttons.addStretch(1)
        buttons.addWidget(self.review)
        lay.addLayout(buttons)

        rule = QFrame(self)
        rule.setObjectName("WelcomeLine")
        rule.setFixedHeight(1)
        lay.addWidget(rule)
        foot = QHBoxLayout()
        foot.setSpacing(10)
        self.lbl_folder = self._label("", "WelcomeSmall")
        foot.addWidget(self.lbl_folder)
        self.change = QPushButton("Use a different folder", self)
        self.change.setObjectName("WelcomeLink")
        self.change.setToolTip("Pick another folder to keep tidy")
        self.change.clicked.connect(self._on_change_folder)
        self.change.setVisible(change_folder is not None)
        foot.addWidget(self.change)
        foot.addStretch(1)
        lay.addLayout(foot)
        for btn in (self.primary, self.secondary, self.review, self.change):
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            # Enter must not answer: this window opens on its own, maybe while they are typing.
            btn.setAutoDefault(False)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setFocus()

        self._show_folder(watch_folder)
        self.set_plan(plan)

    # -- what it shows -------------------------------------------------
    def _label(self, text: str, name: str, *, wrap: bool = False, parent: QWidget | None = None) -> QLabel:
        label = QLabel(text, parent or self)
        label.setObjectName(name)
        label.setTextFormat(Qt.TextFormat.PlainText)  # file names are never read as markup
        label.setWordWrap(wrap)
        return label

    def _show_folder(self, folder: str) -> None:
        self.lbl_folder.setText(f"Looking after {folder}")

    def set_plan(self, plan: SetupPlan) -> None:
        """Show ``plan``: where the files would go, or that there is nothing to move."""
        self.plan = plan
        n = len(plan.items)
        self.lines = folder_summary(plan.items)
        if n:
            self.title.setText(f"Hi, I'm Sorty. Here's where your {_files(n)} would go.")
            self.body.setText("I looked in your Downloads folder. Nothing has moved, and nothing will until you say so.")
            self.primary.setText(f"Move my {_files(n)}")
        elif plan.unreadable:
            self.title.setText("Hi, I'm Sorty. I can't open this folder.")
            self.body.setText("If it's on another drive, connect the drive and try again. Or use a different folder.")
            self.primary.setText("Try again")
        else:
            self.title.setText("Hi, I'm Sorty. There's nothing to move here.")
            self.body.setText("I'll put each new download in the right folder a few seconds after it finishes.")
            self.primary.setText("Start sorting")
        self.secondary.setVisible(n > 0)
        self.review.setVisible(n > 0)
        self.notes = [existing_sentence(plan.existing)]
        if n:
            self.notes.append("One click puts everything back.")
        if plan.staying:
            verb = "stays" if plan.staying == 1 else "stay"
            self.notes.append(f"{plan.staying} more {'file' if plan.staying == 1 else 'files'} {verb} in Downloads for now.")
        self.notes = [note for note in self.notes if note]
        self._set_busy(False)
        self._fill_middle()

    def _set_busy(self, busy: bool) -> None:
        for btn in (self.primary, self.secondary, self.review, self.change):
            btn.setEnabled(not busy)

    def _fill_middle(self) -> None:
        if self._list is not None:
            self._middle.removeWidget(self._list)
            self._list.hide()
            self._list.setParent(None)
            self._list.deleteLater()
        box = QWidget(self)
        col = QVBoxLayout(box)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(8)
        grid = QGridLayout()
        grid.setSpacing(8)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        for i, line in enumerate(self.lines[:MAX_ROWS]):
            grid.addWidget(self._row(line, box), i // 2, i % 2)
        col.addLayout(grid)
        more = self.lines[MAX_ROWS:]
        if more:
            count = sum(line.count for line in more)
            folders = "1 more folder" if len(more) == 1 else f"{len(more)} more folders"
            col.addWidget(self._label(f"and {_files(count)} in {folders}", "WelcomeSmall", parent=box))
        col.addSpacing(6)
        for note in self.notes:
            row = QHBoxLayout()
            row.setSpacing(9)
            row.addWidget(self._label("✓", "WelcomeTick", parent=box), 0, Qt.AlignmentFlag.AlignTop)
            row.addWidget(self._label(note, "WelcomeNote", wrap=True, parent=box), 1)
            col.addLayout(row)
        self._list = box
        self._middle.addWidget(box)

    def _row(self, line: FolderLine, parent: QWidget) -> QFrame:
        from download_sorter.ui.motion import make_vector_icon

        row = QFrame(parent)
        row.setObjectName("WelcomeRow")
        lay = QHBoxLayout(row)
        lay.setContentsMargins(14, 9, 14, 9)
        lay.setSpacing(12)
        icon = QLabel(row)
        icon.setPixmap(make_vector_icon("folder", "#64B1FF", 22).pixmap(22, 22))
        lay.addWidget(icon)
        col = QVBoxLayout()
        col.setSpacing(1)
        name = self._label(line.name, "WelcomeRowName", parent=row)
        names = self._label(", ".join(_short(x) for x in line.examples), "WelcomeSmall", parent=row)
        for label in (name, names):
            label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        names.setToolTip("\n".join(line.examples))
        col.addWidget(name)
        col.addWidget(names)
        lay.addLayout(col, 1)
        lay.addWidget(self._label(_files(line.count), "WelcomeRowCount", parent=row))
        return row

    # -- answers -------------------------------------------------------
    def _on_primary(self) -> None:
        if self.plan.unreadable:
            self._read_again()
            return
        self._finish(MOVE if self.plan.items else LEAVE)

    def _finish(self, answer: str) -> None:
        self.answer = answer
        self.accept()

    def _on_change_folder(self) -> None:
        chosen = self._change_folder() if self._change_folder is not None else ""
        if not chosen:
            return
        self._show_folder(chosen)
        self._read_again()

    def _read_again(self) -> None:
        if self._look_again is not None:
            # The files on screen belong to the old folder: no answer until the new one is read.
            self._set_busy(True)
            self.body.setText("Looking in the folder…")
            self._look_again(self.set_plan)


__all__ = ["LEAVE", "MOVE", "REVIEW", "FolderLine", "SetupPlan", "WelcomeSheet", "existing_sentence", "folder_summary"]
