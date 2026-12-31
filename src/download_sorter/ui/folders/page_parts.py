"""The pieces a folder page and a project page share.

``PageHead`` is the folder's icon, name and buttons. ``RecentList`` lists the files
sorted into the folder: which folder each one went to, when, and two things to do with
it. ``FilesBeside`` lays that list out beside a panel (what goes here, the folders
inside), and stacks them when the window is narrow.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import shiboken6
from PySide6.QtCore import QEvent, QPoint, QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLineEdit,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from download_sorter.activity import day_label, time_label
from download_sorter.ui.motion import make_vector_icon

# A page this wide shows the panel beside the files; a narrower one stacks them.
BESIDE_MIN_WIDTH = 740
# Past this width the columns only drift apart.
PAGE_MAX_WIDTH = 1180
FILES_SHOWN = 12
FILES_SHOWN_STACKED = 6
FOLDERS_SHOWN = 10
KIND_WIDTH = 36
EDGE = 12  # space at each end of a file row

PAGE_STYLE = """
QLabel#PageHeading { color: #F5F5F7; font-size: 14px; font-weight: 600; background: transparent; }
QLabel#PageSummary { color: #AEAEB2; font-size: 13px; background: transparent; }
QLabel#ColumnHead { color: #98989D; font-size: 11px; background: transparent; }
QFrame#ColumnHeads { background: transparent; border: none; border-bottom: 1px solid #2C2C2E; }
QFrame#RecentRow { background: transparent; border: none; border-bottom: 1px solid #232326; }
QFrame#RecentRow[active="true"] { background: #1F1F22; }
QLabel#RecentName { color: #F5F5F7; font-size: 13px; font-weight: 500; background: transparent; }
QLabel#RecentFact { color: #AEAEB2; font-size: 13px; background: transparent; }
QFrame#RecentActions { background: #1F1F22; border: none; }
QLabel#FileKind { background: #2C2C2E; color: #C7C7CC; border-radius: 4px; font-size: 9px; font-weight: 700; }
QFrame#Panel { background: #1C1C1E; border: none; border-radius: 12px; }
QFrame#Panel[joined="top"] { border-bottom-left-radius: 0px; border-bottom-right-radius: 0px; }
QFrame#Panel[joined="bottom"] { border-top-left-radius: 0px; border-top-right-radius: 0px; }
QFrame#Panel QPushButton#Token { font-size: 13px; padding: 3px 9px; }
QPushButton#PanelRow { text-align: left; background: transparent; border: none; border-radius: 6px; padding: 0px; }
QPushButton#PanelRow:hover, QPushButton#PanelRow:focus { background: #2C2C2E; }
QFrame#WaitingNote { background: rgba(10,132,255,0.16); border: none; border-radius: 12px; }
QLabel#WaitingTitle { color: #F5F5F7; font-size: 14px; font-weight: 600; background: transparent; }
"""


@dataclass(frozen=True)
class RecentFile:
    """One file the app sorted, and where it put it."""

    name: str
    path: str = ""  # its full path now
    folder: str = ""  # the folder it went to, inside Downloads
    when: float = 0.0


def quiet_button(text: str, tip: str, parent: QWidget, obj: str = "Quiet") -> QPushButton:
    btn = QPushButton(text, parent)
    btn.setObjectName(obj)
    btn.setToolTip(tip)
    btn.setAccessibleName(text or tip)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    return btn


def clear_layout(layout: QLayout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        if item is None:
            break
        w = item.widget()
        if w is not None:
            w.hide()
            w.setParent(None)
            w.deleteLater()
        elif item.layout() is not None:
            clear_layout(item.layout())


def files_phrase(n: int) -> str:
    return f"{n:,} file{'s' if n != 1 else ''}"


def folder_summary(inside: int, missing: bool = False, below: int = 0, folders: int = 0) -> str:
    """The line under a folder's name: '1,833 files in 5 folders'.

    ``below`` counts the files in the folders inside it, so a type folder whose
    files all went into its PDF and Word folders is not called empty.
    """
    if missing:
        return "Not in Downloads yet"
    if not inside and not below:
        return "Empty for now"
    if not below:
        return files_phrase(inside)
    where = f"{folders} folder{'s' if folders != 1 else ''}" if folders else "folders inside"
    if not inside:
        return f"{files_phrase(below)} in {where}"
    return f"{files_phrase(inside)} here and {below:,} more in {where}"


def when_text(when: float, now: float | None = None) -> str:
    """'Today, 9:14 PM', 'Yesterday', 'Sunday' or 'Dec 26'."""
    if not when:
        return ""
    day = day_label(when, now)
    return f"{day}, {time_label(when)}" if day == "Today" else day


def went_to(folder: str, base: str) -> str:
    """Where a file went, as seen from the page of ``base``."""
    here, top = folder.strip("\\"), base.strip("\\")
    if here.lower() == top.lower():
        return "This folder"
    if here.lower().startswith(top.lower() + "\\"):
        here = here[len(top) + 1 :]
    return here.replace("\\", " › ")


class ElidedLabel(QLabel):
    """One line of plain text that shortens to fit instead of pushing the page wider."""

    def __init__(self, text: str, parent: QWidget, obj: str, mode: Qt.TextElideMode = Qt.TextElideMode.ElideRight) -> None:
        super().__init__(parent)
        self.setObjectName(obj)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self._mode = mode
        self.full = text
        self._room: int | None = None
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setText(text)

    def set_full(self, text: str) -> None:
        self.full = text
        self._fit()

    def set_room(self, width: int | None) -> None:
        """Shorten to less than the label's own width while something lies over its end."""
        self._room = width
        self._fit()

    def resizeEvent(self, event) -> None:  # noqa: N802, ANN001
        super().resizeEvent(event)
        self._fit()

    def _fit(self) -> None:
        width = self.width() if self._room is None else min(self.width(), self._room)
        shown = self.fontMetrics().elidedText(self.full, self._mode, max(0, width))
        if shown != self.text():
            self.setText(shown)


class PageHead(QWidget):
    """Icon, editable name, one line of facts, and the page's buttons."""

    def __init__(self, parent: QWidget, *, name_label: str, name_tip: str) -> None:
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)
        self.icon = QLabel(self)
        self.icon.setFixedSize(44, 44)
        lay.addWidget(self.icon, 0, Qt.AlignmentFlag.AlignVCenter)
        col = QVBoxLayout()
        col.setSpacing(0)
        # Only a folder inside another says where it is.
        self.crumb = QLabel("", self)
        self.crumb.setObjectName("Breadcrumb")
        self.crumb.setContentsMargins(9, 0, 0, 0)
        self.crumb.hide()
        col.addWidget(self.crumb)
        self.title = QLineEdit("", self)
        self.title.setObjectName("FolderTitle")
        self.title.setAccessibleName(name_label)
        self.title.setToolTip(name_tip)
        col.addWidget(self.title)
        facts = QHBoxLayout()
        facts.setSpacing(8)
        self.summary = QLabel("", self)
        self.summary.setObjectName("PageSummary")
        self.summary.setContentsMargins(9, 0, 0, 0)
        facts.addWidget(self.summary)
        self.facts = facts  # a page adds its badge here
        facts.addStretch(1)
        col.addLayout(facts)
        self.name_problem = QLabel("", self)
        self.name_problem.setObjectName("NameProblem")
        self.name_problem.setContentsMargins(9, 2, 0, 0)
        self.name_problem.setWordWrap(True)
        self.name_problem.hide()
        col.addWidget(self.name_problem)
        lay.addLayout(col, 1)
        self.buttons = QHBoxLayout()
        self.buttons.setSpacing(8)
        lay.addLayout(self.buttons)

    def add_button(self, text: str, tip: str, on_click: Callable[[], None]) -> QPushButton:
        btn = quiet_button(text, tip, self)
        btn.clicked.connect(lambda _=False: on_click())
        self.buttons.addWidget(btn, 0, Qt.AlignmentFlag.AlignVCenter)
        return btn

    def add_more_button(self, tip: str, on_click: Callable[[QPoint], None]) -> QPushButton:
        """The ••• button. ``on_click`` gets the spot under it, for a menu."""
        btn = quiet_button("", tip, self)
        btn.setIcon(make_vector_icon("dots", "#8E8E93", 16))
        btn.setIconSize(QSize(16, 16))
        btn.setStyleSheet("padding-left: 8px; padding-right: 8px;")
        btn.clicked.connect(lambda _=False: on_click(btn.mapToGlobal(btn.rect().bottomLeft() + QPoint(0, 4))))
        self.buttons.addWidget(btn, 0, Qt.AlignmentFlag.AlignVCenter)
        return btn

    def set_crumb(self, text: str) -> None:
        self.crumb.setText(text)
        self.crumb.setVisible(bool(text))


class _RecentRow(QFrame):
    """One sorted file. Its buttons show while the mouse or the keyboard is on it."""

    def __init__(self, file: RecentFile, base: str, owner: RecentList, *, show_folder: bool) -> None:
        super().__init__(owner)
        self.file = file
        self._owner = owner
        self.setObjectName("RecentRow")
        self.setProperty("active", "false")
        self.setFixedHeight(38)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(EDGE, 0, EDGE, 0)
        lay.setSpacing(10)
        kind = QLabel((Path(file.name).suffix[1:5] or "file").upper(), self)
        kind.setObjectName("FileKind")
        kind.setFixedSize(KIND_WIDTH, 18)
        kind.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(kind)
        name = ElidedLabel(file.name, self, "RecentName", Qt.TextElideMode.ElideMiddle)
        lay.addWidget(name, 5)
        where = went_to(file.folder, base)
        self._where = ElidedLabel(where, self, "RecentFact") if show_folder else None
        if self._where is not None:
            lay.addWidget(self._where, 2)
        when = QLabel(when_text(file.when), self)
        when.setObjectName("RecentFact")
        when.setFixedWidth(owner.when_width)
        when.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        lay.addWidget(when)
        facts = ", ".join(x for x in (f"went to {where}" if where else "", when.text()) if x)
        self.setAccessibleName(f"{file.name}, {facts}" if facts else file.name)
        self.setToolTip(f"{file.name}\nWent to {file.folder.replace(chr(92), ' › ')}" if file.folder else file.name)

        # The buttons lie over the end of the row, so nothing moves when they show.
        self.actions = QFrame(self)
        self.actions.setObjectName("RecentActions")
        al = QHBoxLayout(self.actions)
        al.setContentsMargins(EDGE, 0, 0, 0)
        al.setSpacing(10)
        self.btn_show = quiet_button("Show in folder", f"Show {file.name} in File Explorer", self.actions, "LinkButton")
        self.btn_show.clicked.connect(self._show)
        self.btn_move = quiet_button("Move to…", f"Put {file.name} in another folder", self.actions, "LinkButton")
        self.btn_move.clicked.connect(lambda: owner.move_requested.emit(self.file, self.btn_move))
        for btn in (self.btn_show, self.btn_move):
            btn.setAccessibleName(f"{btn.text()}: {file.name}")
            btn.installEventFilter(self)
            al.addWidget(btn)
        self.actions.hide()
        if file.path:
            self.setFocusPolicy(Qt.FocusPolicy.TabFocus)

    def _show(self) -> None:
        self._owner.show_requested.emit(self.file.path)

    def sync(self) -> None:
        """Show the buttons while the mouse or the keyboard is on this row."""
        if not shiboken6.isValid(self):
            return
        on = bool(self.file.path) and (
            self.underMouse() or self.hasFocus() or self.btn_show.hasFocus() or self.btn_move.hasFocus()
        )
        if on == (self.property("active") == "true"):
            return
        self.setProperty("active", "true" if on else "false")
        self.style().unpolish(self)
        self.style().polish(self)
        self.actions.setVisible(on)
        self._place_actions()

    def _place_actions(self) -> None:
        w = self.actions.sizeHint().width()
        self.actions.setGeometry(self.width() - EDGE - w, 1, w, self.height() - 3)
        self.actions.raise_()
        if self._where is not None:
            covered = self.property("active") == "true"
            self._where.set_room(self.actions.x() - self._where.x() if covered else None)

    def resizeEvent(self, event) -> None:  # noqa: N802, ANN001
        super().resizeEvent(event)
        self._place_actions()

    def enterEvent(self, event) -> None:  # noqa: N802, ANN001
        super().enterEvent(event)
        self.sync()

    def leaveEvent(self, event) -> None:  # noqa: N802, ANN001
        super().leaveEvent(event)
        QTimer.singleShot(0, self.sync)

    def focusInEvent(self, event) -> None:  # noqa: N802, ANN001
        super().focusInEvent(event)
        self.sync()

    def focusOutEvent(self, event) -> None:  # noqa: N802, ANN001
        super().focusOutEvent(event)
        QTimer.singleShot(0, self.sync)

    def eventFilter(self, obj, event) -> bool:  # noqa: N802, ANN001
        if event.type() in (QEvent.Type.FocusIn, QEvent.Type.FocusOut):
            QTimer.singleShot(0, self.sync)
        return super().eventFilter(obj, event)

    def keyPressEvent(self, event) -> None:  # noqa: N802, ANN001
        if self.file.path and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._show()
            return
        super().keyPressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802, ANN001
        if self.file.path:
            self._show()
        super().mouseDoubleClickEvent(event)

    def contextMenuEvent(self, event) -> None:  # noqa: N802, ANN001
        if not self.file.path:
            return
        menu = QMenu(self._owner)
        menu.addAction("Show in folder").triggered.connect(self._show)
        file, owner = self.file, self._owner
        menu.addAction("Move to…").triggered.connect(lambda: owner.move_requested.emit(file, owner))
        menu.exec(event.globalPos())


class RecentList(QWidget):
    """Files sorted into a folder, newest first: the name, where it went and when."""

    show_requested = Signal(str)  # a file's path
    move_requested = Signal(object, object)  # (RecentFile, the widget to open the folder list under)

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self._files: list[RecentFile] = []
        self._base = ""
        self._all = False
        self._short = FILES_SHOWN
        self._drawn: object = None
        self.when_width = self.fontMetrics().horizontalAdvance("Today, 12:59 PM") + 8
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        head = QHBoxLayout()
        head.setContentsMargins(EDGE, 0, EDGE, 8)
        self.title = QLabel("Recently sorted", self)
        self.title.setObjectName("PageHeading")
        head.addWidget(self.title)
        head.addStretch(1)
        self.btn_all = quiet_button("Show more", "Show more of the files sorted here", self, "LinkButton")
        self.btn_all.clicked.connect(self._toggle_all)
        head.addWidget(self.btn_all)
        lay.addLayout(head)
        self.columns = QFrame(self)
        self.columns.setObjectName("ColumnHeads")
        cl = QHBoxLayout(self.columns)
        cl.setContentsMargins(EDGE, 0, EDGE, 6)
        cl.setSpacing(10)
        # As wide as the file kind on each row, so the other headings line up with their columns.
        col_file = QLabel("File", self.columns)
        col_file.setObjectName("ColumnHead")
        col_file.setFixedWidth(KIND_WIDTH)
        self.col_folder = ElidedLabel("Went to", self.columns, "ColumnHead")
        self.col_when = QLabel("When", self.columns)
        self.col_when.setObjectName("ColumnHead")
        self.col_when.setFixedWidth(self.when_width)
        self.col_when.setAlignment(Qt.AlignmentFlag.AlignRight)
        cl.addWidget(col_file)
        cl.addStretch(5)
        cl.addWidget(self.col_folder, 2)
        cl.addWidget(self.col_when)
        lay.addWidget(self.columns)
        self.rows_host = QWidget(self)
        self.rows = QVBoxLayout(self.rows_host)
        self.rows.setContentsMargins(0, 0, 0, 0)
        self.rows.setSpacing(0)
        lay.addWidget(self.rows_host)
        self.empty = QLabel("", self)
        self.empty.setObjectName("Muted")
        self.empty.setWordWrap(True)
        self.empty.setTextFormat(Qt.TextFormat.RichText)
        self.empty.setContentsMargins(EDGE, 4, EDGE, 4)
        lay.addWidget(self.empty)
        lay.addStretch(1)

    def show_files(self, files: list[RecentFile], base: str, empty_text: str) -> None:
        """List ``files`` for the page of ``base``, or say ``empty_text`` when there are none."""
        if base.lower() != self._base.lower():
            self._all = False
        self._files, self._base = list(files), base
        self.empty.setText(empty_text)
        self._draw()

    def set_short(self, count: int) -> None:
        """How many files to list before Show more."""
        if count != self._short:
            self._short = count
            self._draw()

    def shown_names(self) -> list[str]:
        return [r.file.name for r in self.row_widgets()]

    def row_widgets(self) -> list[_RecentRow]:
        items = (self.rows.itemAt(i) for i in range(self.rows.count()))
        return [w for w in (it.widget() for it in items if it is not None) if isinstance(w, _RecentRow)]

    def _toggle_all(self) -> None:
        self._all = not self._all
        self._draw()

    def _draw(self) -> None:
        shown = self._files if self._all else self._files[: self._short]
        # A look at Downloads that found nothing new leaves the rows alone, so the
        # one under the mouse or the keyboard stays as it is.
        drawing = (self._base.lower(), tuple(shown), tuple(when_text(f.when) for f in shown))
        self.btn_all.setVisible(len(self._files) > self._short)
        self.btn_all.setText("Show fewer" if self._all else "Show more")
        self.btn_all.setAccessibleName(self.btn_all.text())
        self.columns.setVisible(bool(shown))
        self.rows_host.setVisible(bool(shown))
        self.empty.setVisible(not shown)
        if drawing == self._drawn:
            return
        self._drawn = drawing
        clear_layout(self.rows)
        # Every file straight in this folder: "This folder" on each row says nothing.
        base = self._base.lower()
        spread = any(f.folder and f.folder.lower() != base for f in shown)
        self.col_folder.setVisible(spread)
        for f in shown:
            self.rows.addWidget(_RecentRow(f, self._base, self, show_folder=spread))


class FoldersInside(QFrame):
    """The panel's list of folders inside, each with how many files it holds."""

    open_requested = Signal(str)

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("Panel")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 12, 16, 14)
        lay.setSpacing(2)
        title = QLabel("Folders inside", self)
        title.setObjectName("PageHeading")
        lay.addWidget(title)
        self.none = QLabel("None yet.", self)
        self.none.setObjectName("Muted")
        lay.addWidget(self.none)
        self.host = QWidget(self)
        self.rows = QVBoxLayout(self.host)
        self.rows.setContentsMargins(0, 2, 0, 2)
        self.rows.setSpacing(0)
        lay.addWidget(self.host)
        foot = QHBoxLayout()
        foot.setSpacing(14)
        self.btn_all = quiet_button("", "Show every folder inside", self, "LinkButton")
        self.btn_all.clicked.connect(self._toggle_all)
        foot.addWidget(self.btn_all)
        self.btn_new = quiet_button("New folder…", "Make a folder inside this one", self, "LinkButton")
        foot.addWidget(self.btn_new)
        foot.addStretch(1)
        lay.addLayout(foot)
        self._folders: list[tuple[str, str, int, str]] = []
        self._all = False
        self._drawn: object = None

    def show_folders(self, folders: list[tuple[str, str, int, str]], *, fresh: bool = False) -> None:
        """``folders``: (name, path, files in it, tooltip). ``fresh`` is a page just opened."""
        if fresh:
            self._all = False
        self._folders = list(folders)
        self._draw()

    def _toggle_all(self) -> None:
        self._all = not self._all
        self._draw()

    def _draw(self) -> None:
        shown = self._folders if self._all else self._folders[:FOLDERS_SHOWN]
        self.none.setVisible(not shown)
        self.host.setVisible(bool(shown))
        self.btn_all.setVisible(len(self._folders) > FOLDERS_SHOWN)
        self.btn_all.setText("Show fewer" if self._all else f"Show all {len(self._folders)}")
        self.btn_all.setAccessibleName(self.btn_all.text())
        if tuple(shown) == self._drawn:
            return
        self._drawn = tuple(shown)
        clear_layout(self.rows)
        for name, path, count, tip in shown:
            btn = QPushButton("", self.host)
            btn.setObjectName("PanelRow")
            btn.setFixedHeight(32)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setToolTip(tip)
            btn.setAccessibleName(name)
            btn.setAccessibleDescription(files_phrase(count))
            row = QHBoxLayout(btn)
            row.setContentsMargins(4, 0, 6, 0)
            row.setSpacing(8)
            icon = QLabel(btn)
            icon.setPixmap(make_vector_icon("folder", "#64B5FF", 16).pixmap(16, 16))
            row.addWidget(icon)
            row.addWidget(ElidedLabel(name, btn, "RecentName"), 1)
            num = QLabel(f"{count:,}", btn)
            num.setObjectName("RecentFact")
            row.addWidget(num)
            for part in btn.findChildren(QLabel):
                part.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            btn.clicked.connect(lambda _=False, p=path: self.open_requested.emit(p))
            self.rows.addWidget(btn)


class FilesBeside(QWidget):
    """The files on the left and the panel on the right, or stacked when there's no room."""

    def __init__(self, parent: QWidget, files: RecentList, rule: QFrame, folders: QFrame) -> None:
        super().__init__(parent)
        self.files, self.rule, self.folders = files, rule, folders
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.beside: bool | None = None
        self._arrange(True)

    def resizeEvent(self, event) -> None:  # noqa: N802, ANN001
        super().resizeEvent(event)
        self._arrange(self.width() >= BESIDE_MIN_WIDTH)

    def _arrange(self, beside: bool) -> None:
        if beside:
            panel = 276 if self.width() >= 780 else 236
            for part in (self.rule, self.folders):
                part.setFixedWidth(panel)
        if beside == self.beside:
            return
        self.beside = beside
        for part in (self.files, self.rule, self.folders):
            self.grid.removeWidget(part)
        if beside:
            # Two parts, one panel: they touch, and only the outer corners are round.
            self.grid.setHorizontalSpacing(24)
            self.grid.setVerticalSpacing(0)
            self.grid.addWidget(self.files, 0, 0, 3, 1)
            self.grid.addWidget(self.rule, 0, 1)
            self.grid.addWidget(self.folders, 1, 1)
        else:
            for part in (self.rule, self.folders):
                part.setMinimumWidth(0)
                part.setMaximumWidth(16777215)
            self.grid.setVerticalSpacing(18)
            self.grid.addWidget(self.rule, 0, 0)
            self.grid.addWidget(self.files, 1, 0)
            self.grid.addWidget(self.folders, 2, 0)
        self.grid.setRowStretch(2, 1 if beside else 0)
        self.grid.setColumnStretch(0, 1)
        for part, joined in ((self.rule, "top"), (self.folders, "bottom")):
            part.setProperty("joined", joined if beside else "")
            part.style().unpolish(part)
            part.style().polish(part)
        self.files.set_short(FILES_SHOWN if beside else FILES_SHOWN_STACKED)


class WaitingNote(QFrame):
    """Files loose in Downloads that belong here, with a button to move them in."""

    def __init__(self, parent: QWidget, on_move: Callable[[], None]) -> None:
        super().__init__(parent)
        self.setObjectName("WaitingNote")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(16, 11, 14, 11)
        lay.setSpacing(16)
        col = QVBoxLayout()
        col.setSpacing(2)
        self.title = QLabel("", self)
        self.title.setObjectName("WaitingTitle")
        self.title.setWordWrap(True)
        col.addWidget(self.title)
        self.names = ElidedLabel("", self, "PageSummary")
        col.addWidget(self.names)
        lay.addLayout(col, 1)
        self.button = quiet_button("Move them in", "See the files, then move them into this folder", self, "Primary")
        self.button.clicked.connect(lambda _=False: on_move())
        lay.addWidget(self.button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.hide()

    def show_waiting(self, names: list[str]) -> None:
        n = len(names)
        self.title.setText(f"{files_phrase(n)} in Downloads belong{'s' if n == 1 else ''} here")
        self.names.set_full(", ".join(names[:8]) + ("…" if n > 8 else ""))
        self.names.setToolTip("\n".join(names[:30]))
        self.button.setText("Move them in" if n != 1 else "Move it in")
        self.button.setAccessibleName(self.button.text())
        self.setVisible(bool(n))


def page_body(page: QWidget) -> tuple[QWidget, QVBoxLayout]:
    """A scrolling page. Its content stops growing at ``PAGE_MAX_WIDTH`` on a wide screen."""
    outer = QVBoxLayout(page)
    outer.setContentsMargins(0, 0, 0, 0)
    scroll = QScrollArea(page)
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    outer.addWidget(scroll)
    host = QWidget(scroll)
    scroll.setWidget(host)
    across = QHBoxLayout(host)
    across.setContentsMargins(28, 20, 28, 22)
    across.setSpacing(0)
    body = QWidget(host)
    body.setMaximumWidth(PAGE_MAX_WIDTH)
    across.addWidget(body, 1)
    across.addStretch(0)
    lay = QVBoxLayout(body)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(16)
    return body, lay
