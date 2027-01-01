"""Tidy review and fixing wrong sorts.

``TidyReviewDialog`` shows where every loose file will go before anything
moves. Files the app is unsure about come first, with the reason. Any file can
be moved by dragging it onto a folder or with Move to…; after a move the dialog
asks "Just this file, or always?". Always saves a rule that goes ahead of the
built-in sorting and offers to move the look-alike files too. Move to… can also
start a project.

``FixAskDialog`` asks the same questions after a file is moved from Activity.

All the decisions live in :mod:`download_sorter.fixes`; this module is only
the screen.
"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QMimeData, QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QDrag, QFont
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from download_sorter.ui.appearance import qcolor
from download_sorter import fixes
from download_sorter.fixes import PlanItem, RuleOption

ROLE_DEST = Qt.ItemDataRole.UserRole + 11
ROLE_INDEX = Qt.ItemDataRole.UserRole + 12
_MIME = "application/x-download-sorter-review"

AMBER = "#FF9F0A"
BLUE = "#64B1FF"
GREEN = "#30D158"
PURPLE = "#D69CFF"
MUTED = "#98989D"

STYLE = """
QDialog { background: #111113; }
QLabel#ReviewTitle { font-size: 19px; font-weight: 700; color: #F5F5F7; }
QLabel#Muted { color: #98989D; font-size: 12px; }
QLabel#Notice { color: #30D158; font-size: 12px; }
QFrame#Unsure { background: rgba(255,159,10,0.10); border: 1px solid rgba(255,159,10,0.35); border-radius: 10px; }
QLabel#UnsureHead { color: #FF9F0A; font-size: 12px; font-weight: 700; }
QLabel#UnsureName { color: #F5F5F7; font-size: 13px; }
QLabel#UnsureWhy { color: #FF9F0A; font-size: 12px; }
QLabel#DestPill { color: #D1D1D6; background: #262629; border: 1px solid #2C2C2E; border-radius: 6px;
    padding: 2px 8px; font-size: 12px; }
QFrame#Ask { background: #262629; border: 1px solid #3D3D41; border-radius: 12px; }
QLabel#AskQ { font-size: 15px; font-weight: 600; color: #F5F5F7; }
QLabel#AskNote { color: #98989D; font-size: 12px; }
QPushButton#Chip { border: 1px solid #3D3D41; background: transparent; border-radius: 12px; padding: 4px 11px;
    color: #98989D; }
QPushButton#Chip:checked { background: rgba(10,132,255,0.16); border-color: #0A84FF; color: #F5F5F7; }
QPushButton#Primary { background: #0A84FF; color: white; border: none; border-radius: 8px; padding: 6px 14px;
    font-weight: 600; }
QPushButton#Primary:hover { background: #3395FF; }
QPushButton#Primary:disabled { background: #2C2C2E; color: #636366; }
QPushButton#Quiet { background: #232326; border: 1px solid #2C2C2E; border-radius: 8px; padding: 5px 12px; }
QPushButton#Quiet:hover { background: #2C2C2E; }
QPushButton#Ok { background: #232326; border: 1px solid #2C2C2E; border-radius: 8px; padding: 4px 10px; color: #30D158; }
QLineEdit#Field { background: #1C1C1E; border: 1px solid #3D3D41; border-radius: 7px; padding: 5px 8px; }
QLineEdit#Field:focus { border-color: #0A84FF; }
QTreeWidget#ReviewList { background: #1C1C1E; border: 1px solid #2C2C2E; border-radius: 10px; outline: 0; }
QTreeWidget#ReviewList::item { padding: 3px 2px; }
QTreeWidget#ReviewList::item:selected { background: rgba(10,132,255,0.22); color: #F5F5F7; }
"""


def _button(text: str, tip: str, parent: QWidget, obj: str = "Quiet") -> QPushButton:
    btn = QPushButton(text, parent)
    btn.setObjectName(obj)
    btn.setToolTip(tip)
    btn.setAccessibleName(text or tip)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    return btn


def _clear(layout) -> None:  # noqa: ANN001
    while layout.count():
        it = layout.takeAt(0)
        w = it.widget()
        if w is not None:
            w.hide()
            w.setParent(None)
            w.deleteLater()
        elif it.layout() is not None:
            _clear(it.layout())


def folder_menu(parent: QWidget, folders: list[str], current: str, on_pick: Callable[[str], None]) -> QMenu:
    """A menu of every folder, nested by indent, with the current one marked."""
    menu = QMenu(parent)
    for path in folders:
        depth = path.count("\\")
        label = ("    " * depth) + fixes.leaf(path)
        if path.lower() == (current or "").lower():
            label += "   (now)"
        act = menu.addAction(label)
        act.setToolTip(fixes.crumb(path))
        act.triggered.connect(lambda _=False, p=path: on_pick(p))
    return menu


# ---------------------------------------------------------------------------
# The question card
# ---------------------------------------------------------------------------
class AskCard(QFrame):
    """One question at a time: remember a fix, move look-alikes, or start a project."""

    answered = Signal(str, object)  # (kind, payload)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Ask")
        self.kind = ""
        self._options: list[RuleOption] = []
        self._pick = 0
        self._words: list[tuple[str, bool]] = []
        self._preview: Callable[[list[str]], list[str]] | None = None
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(16, 14, 16, 14)
        self.lay.setSpacing(10)
        self.hide()

    # -- building
    def _reset(self, kind: str) -> None:
        _clear(self.lay)
        self.kind = kind
        self.show()

    def _q(self, text: str) -> QLabel:
        lbl = QLabel(text, self)
        lbl.setObjectName("AskQ")
        lbl.setWordWrap(True)
        lbl.setTextFormat(Qt.TextFormat.RichText)
        self.lay.addWidget(lbl)
        return lbl

    def _note(self, text: str) -> QLabel:
        lbl = QLabel(text, self)
        lbl.setObjectName("AskNote")
        lbl.setWordWrap(True)
        self.lay.addWidget(lbl)
        return lbl

    def _actions(self, *buttons: QPushButton) -> None:
        row = QHBoxLayout()
        row.addStretch(1)
        for b in buttons:
            row.addWidget(b)
        self.lay.addLayout(row)

    @staticmethod
    def _b(text: str) -> str:
        return f"<b style='color:{BLUE}'>{_html(text)}</b>"

    def ask_rule(self, filename: str, from_dest: str, dest: str, options: list[RuleOption]) -> None:
        """Ask "Always put … in …?" after a file was moved."""
        self._reset("rule")
        self._options = list(options)
        self._pick = 0
        self._dest = dest
        self.q_label = self._q("")
        if len(options) > 1:
            chips = QHBoxLayout()
            chips.setSpacing(6)
            group = QButtonGroup(self)
            group.setExclusive(True)
            for i, opt in enumerate(options):
                chip = _button(fixes.cap(opt.label), f"Make the rule for {opt.label}", self, "Chip")
                chip.setCheckable(True)
                chip.setChecked(i == 0)
                chip.clicked.connect(lambda _c=False, n=i: self._set_pick(n))
                group.addButton(chip)
                chips.addWidget(chip)
            chips.addStretch(1)
            self.lay.addLayout(chips)
        moved_from = f"from {fixes.crumb(from_dest)} " if from_dest and from_dest.lower() != dest.lower() else ""
        self._note(f"You moved {filename} {moved_from}to {fixes.crumb(dest)}. Rules you make come before the built-in sorting.")
        once = _button("Just this file", "Move only this file and don't make a rule", self)
        once.clicked.connect(lambda: self._answer("once", None))
        always = _button("Always", "Make a rule so files like this always go here", self, "Primary")
        always.clicked.connect(lambda: self._answer("always", self._options[self._pick] if self._options else None))
        self._actions(once, always)
        self._sync_rule()

    def _set_pick(self, n: int) -> None:
        self._pick = n
        self._sync_rule()

    def _sync_rule(self) -> None:
        if not self._options:
            self.q_label.setText(f"Keep this file in {self._b(fixes.leaf(self._dest))}?")
            return
        opt = self._options[self._pick]
        self.q_label.setText(f"Always put {self._b(opt.label)} in {self._b(fixes.leaf(self._dest))}?")

    def ask_similar(self, names: list[str], dest: str) -> None:
        self._reset("similar")
        n = len(names)
        them = "them" if n > 1 else "it"
        self._q(
            f"{n} more file{'s' if n > 1 else ''} match{'' if n > 1 else 'es'} your new rule. "
            f"Move {them} to {self._b(fixes.leaf(dest))} too?"
        )
        shown = ", ".join(names[:8]) + (f" and {n - 8} more" if n > 8 else "")
        self._note(shown)
        leave = _button(f"Leave {them}", "Keep these files where they are going now", self)
        leave.clicked.connect(lambda: self._answer("leave", None))
        go = _button(f"Move {n} file{'s' if n > 1 else ''}", "Move these files to the same folder", self, "Primary")
        go.clicked.connect(lambda: self._answer("similar", None))
        self._actions(leave, go)

    def ask_project(
        self,
        filename: str,
        name: str,
        words: list[str],
        preview: Callable[[list[str]], list[str]],
        *,
        first_on: str = "",
    ) -> None:
        """Ask for a project name and the name words that send files to it."""
        self._reset("project")
        self._preview = preview
        self._words = [(w, w == (first_on or (words[0] if words else ""))) for w in words]
        self._q(f"Start a project from {_html(filename)}")
        row = QHBoxLayout()
        row.setSpacing(12)
        col1 = QVBoxLayout()
        cap1 = QLabel("Project name", self)
        cap1.setObjectName("AskNote")
        self.name_field = QLineEdit(name, self)
        self.name_field.setObjectName("Field")
        self.name_field.setAccessibleName("Project name")
        self.name_field.setMaximumWidth(260)
        self.name_field.textChanged.connect(lambda _t: self._sync_project())
        col1.addWidget(cap1)
        col1.addWidget(self.name_field)
        row.addLayout(col1)
        col2 = QVBoxLayout()
        cap2 = QLabel("Files whose names include", self)
        cap2.setObjectName("AskNote")
        col2.addWidget(cap2)
        chips = QHBoxLayout()
        chips.setSpacing(6)
        for i, (w, on) in enumerate(self._words):
            chip = _button(w, f"Send files named {w} to this project", self, "Chip")
            chip.setCheckable(True)
            chip.setChecked(on)
            chip.toggled.connect(lambda checked, n=i: self._toggle_word(n, checked))
            chips.addWidget(chip)
        self.word_field = QLineEdit(self)
        self.word_field.setObjectName("Field")
        self.word_field.setPlaceholderText("more words, with commas")
        self.word_field.setAccessibleName("More project words")
        self.word_field.setMaximumWidth(180)
        self.word_field.textChanged.connect(lambda _t: self._sync_project())
        chips.addWidget(self.word_field)
        chips.addStretch(1)
        col2.addLayout(chips)
        row.addLayout(col2, 1)
        self.lay.addLayout(row)
        self.preview_label = self._note("")
        self.problem_label = QLabel("", self)
        self.problem_label.setStyleSheet("color: #FF453A; font-size: 12px;")
        self.problem_label.setWordWrap(True)
        self.problem_label.hide()
        self.lay.addWidget(self.problem_label)
        self._note("Projects come first, before your rules and the built-in sorting. New downloads that match go there too.")
        cancel = _button("Cancel", "Don't make a project", self)
        cancel.clicked.connect(lambda: self._answer("cancel", None))
        self.make_btn = _button("Create project", "Make the project and move the matching files into it", self, "Primary")
        self.make_btn.clicked.connect(lambda: self._answer("project", (self.name_field.text().strip(), self.project_words())))
        self._actions(cancel, self.make_btn)
        self._sync_project()

    def _toggle_word(self, n: int, on: bool) -> None:
        w, _ = self._words[n]
        self._words[n] = (w, on)
        self._sync_project()

    def project_words(self) -> list[str]:
        picked = [w for w, on in self._words if on]
        return fixes.clean_words(picked + fixes.clean_words(self.word_field.text() if hasattr(self, "word_field") else ""))

    def _sync_project(self) -> None:
        words = self.project_words()
        name = self.name_field.text().strip() or "…"
        matches = self._preview(words) if self._preview else []
        if not words:
            self.preview_label.setText("Pick at least one word.")
        elif matches:
            shown = ", ".join(matches[:6]) + (f" and {len(matches) - 6} more" if len(matches) > 6 else "")
            self.preview_label.setText(
                f"{len(matches)} file{'s' if len(matches) != 1 else ''} will go in Projects › {name}, "
                f"whatever type they are: {shown}"
            )
        else:
            self.preview_label.setText("No files here match yet. New downloads that match will go there.")
        self.make_btn.setEnabled(bool(words and self.name_field.text().strip()))

    def show_problem(self, text: str) -> None:
        if self.kind == "project" and hasattr(self, "problem_label"):
            self.problem_label.setText(text)
            self.problem_label.setVisible(bool(text))

    def _answer(self, kind: str, payload: object) -> None:
        self.answered.emit(kind, payload)

    def close_card(self) -> None:
        self.kind = ""
        _clear(self.lay)
        self.hide()


def _html(text: str) -> str:
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


# ---------------------------------------------------------------------------
# The list of files, grouped by folder
# ---------------------------------------------------------------------------
class _ReviewTree(QTreeWidget):
    files_dropped = Signal(list, str)  # (item indexes, folder)
    menu_requested = Signal(list, QPoint)  # (item indexes, global position)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("ReviewList")
        self.setColumnCount(2)
        self.setHeaderHidden(True)
        self.setIndentation(14)
        self.setRootIsDecorated(False)
        self.setUniformRowHeights(False)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._on_context)
        self.itemDoubleClicked.connect(self._on_double)
        self.setAccessibleName("Files and where they will go")
        self.header().setStretchLastSection(False)
        from PySide6.QtWidgets import QHeaderView

        self.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.header().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self._hover: QTreeWidgetItem | None = None

    def selected_indexes(self) -> list[int]:
        out = []
        for it in self.selectedItems():
            idx = it.data(0, ROLE_INDEX)
            if idx is not None:
                out.append(int(idx))
        return out

    def _on_context(self, pos: QPoint) -> None:
        item = self.itemAt(pos)
        if item is None or item.data(0, ROLE_INDEX) is None:
            return
        if not item.isSelected():
            self.clearSelection()
            item.setSelected(True)
        self.menu_requested.emit(self.selected_indexes(), self.viewport().mapToGlobal(pos))

    def _on_double(self, item: QTreeWidgetItem, _col: int) -> None:
        if item.data(0, ROLE_INDEX) is None:
            return
        rect = self.visualItemRect(item)
        self.menu_requested.emit([int(item.data(0, ROLE_INDEX))], self.viewport().mapToGlobal(rect.bottomLeft()))

    def startDrag(self, actions) -> None:  # noqa: N802, ANN001
        idxs = self.selected_indexes()
        if not idxs:
            return
        mime = QMimeData()
        mime.setData(_MIME, ",".join(str(i) for i in idxs).encode("ascii"))
        drag = QDrag(self.window() or self)
        drag.setMimeData(mime)
        drag.exec(Qt.DropAction.MoveAction)
        self._set_hover(None)

    def _folder_at(self, event) -> tuple[QTreeWidgetItem | None, str]:  # noqa: ANN001
        item = self.itemAt(event.position().toPoint())
        if item is None:
            return None, ""
        head = item if item.parent() is None else item.parent()
        return head, str(head.data(0, ROLE_DEST) or "")

    def _set_hover(self, head: QTreeWidgetItem | None) -> None:
        if self._hover is head:
            return
        if self._hover is not None:
            try:
                self._hover.setBackground(0, QBrush())
                self._hover.setBackground(1, QBrush())
                self._hover.setText(1, str(self._hover.data(1, Qt.ItemDataRole.UserRole) or ""))
            except RuntimeError:
                pass
        self._hover = head
        if head is not None:
            tint = QBrush(qcolor(10, 132, 255, 46))
            head.setBackground(0, tint)
            head.setBackground(1, tint)
            head.setText(1, "Drop to move here")

    def dragEnterEvent(self, event) -> None:  # noqa: N802, ANN001
        if event.mimeData().hasFormat(_MIME):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event) -> None:  # noqa: N802, ANN001
        head, dest = self._folder_at(event)
        if event.mimeData().hasFormat(_MIME) and dest:
            self._set_hover(head)
            event.acceptProposedAction()
        else:
            self._set_hover(None)
            event.ignore()

    def dragLeaveEvent(self, event) -> None:  # noqa: N802, ANN001
        self._set_hover(None)
        super().dragLeaveEvent(event)

    def dropEvent(self, event) -> None:  # noqa: N802, ANN001
        _head, dest = self._folder_at(event)
        raw = bytes(event.mimeData().data(_MIME)).decode("ascii", "ignore")
        # The list is rebuilt from the plan; never let the view move rows itself.
        event.setDropAction(Qt.DropAction.IgnoreAction)
        event.accept()
        self._set_hover(None)
        idxs = [int(x) for x in raw.split(",") if x.strip().isdigit()]
        if dest and idxs:
            QTimer.singleShot(0, lambda i=idxs, d=dest: self.files_dropped.emit(i, d))


# ---------------------------------------------------------------------------
# The review dialog
# ---------------------------------------------------------------------------
class TidyReviewDialog(QDialog):
    """Show where every loose file will go, let the person fix any of them, then Tidy."""

    def __init__(
        self,
        plan: list[PlanItem] | list[tuple[str, str]],
        parent: QWidget | None = None,
        *,
        folders: list[str] | None = None,
        save_rule: Callable[[RuleOption, str], str] | None = None,
        save_project: Callable[[str, list[str]], str] | None = None,
        route: Callable[[PlanItem], tuple[str, str]] | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Tidy Downloads")
        self.resize(740, 700)
        self.setStyleSheet(STYLE)
        self.items: list[PlanItem] = [
            it if isinstance(it, PlanItem) else PlanItem(path=str(it[0]), filename=str(it[0]), dest=str(it[1]))
            for it in plan
        ]
        known = {f.lower(): f for f in (folders or [])}
        for it in self.items:
            known.setdefault(it.dest.lower(), it.dest)
        self.folders = sorted(known.values(), key=str.lower)
        self._save_rule = save_rule
        self._save_project = save_project
        self._route = route
        self._asking: PlanItem | None = None
        self._pending_rule: tuple[RuleOption, str] | None = None
        self._similar: list[PlanItem] = []
        self.projects_made: list[str] = []

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(10)
        self.head = QLabel("", self)
        self.head.setObjectName("ReviewTitle")
        lay.addWidget(self.head)
        sub = QLabel("Here is where each one goes. Nothing moves until you press Tidy.", self)
        sub.setObjectName("Muted")
        lay.addWidget(sub)
        self.notice = QLabel("", self)
        self.notice.setObjectName("Notice")
        self.notice.setWordWrap(True)
        self.notice.hide()
        lay.addWidget(self.notice)

        self.ask = AskCard(self)
        self.ask.answered.connect(self._on_answer)
        lay.addWidget(self.ask)

        self.unsure_box = QFrame(self)
        self.unsure_box.setObjectName("Unsure")
        ub = QVBoxLayout(self.unsure_box)
        ub.setContentsMargins(12, 10, 12, 10)
        ub.setSpacing(6)
        self.unsure_head = QLabel("", self.unsure_box)
        self.unsure_head.setObjectName("UnsureHead")
        ub.addWidget(self.unsure_head)
        self.unsure_scroll = QScrollArea(self.unsure_box)
        self.unsure_scroll.setWidgetResizable(True)
        self.unsure_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.unsure_scroll.setStyleSheet("QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; }")
        self.unsure_scroll.setMaximumHeight(190)
        holder = QWidget()
        self.unsure_rows = QVBoxLayout(holder)
        self.unsure_rows.setContentsMargins(0, 0, 0, 0)
        self.unsure_rows.setSpacing(8)
        self.unsure_scroll.setWidget(holder)
        ub.addWidget(self.unsure_scroll)
        lay.addWidget(self.unsure_box)

        self.tree = _ReviewTree(self)
        self.tree.files_dropped.connect(self._on_dropped)
        self.tree.menu_requested.connect(self._open_menu)
        lay.addWidget(self.tree, 1)

        row = QHBoxLayout()
        self.foot = QLabel("", self)
        self.foot.setObjectName("Muted")
        self.foot.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        row.addWidget(self.foot, 1)
        self.btn_move = _button("Move to…", "Move the selected files to another folder", self)
        self.btn_move.clicked.connect(self._move_selected)
        row.addWidget(self.btn_move)
        cancel = _button("Not now", "Close without moving anything", self)
        cancel.clicked.connect(self.reject)
        row.addWidget(cancel)
        self.go = _button("Tidy", "Move these files now", self, "Primary")
        self.go.setDefault(True)
        self.go.clicked.connect(self.accept)
        row.addWidget(self.go)
        lay.addLayout(row)
        self._rebuild()

    # ------------------------------------------------------------------
    def plan(self) -> dict[str, str]:
        """Each file's path and the folder it goes to: one in Downloads, or the whole path of a place outside it."""
        return {it.path: it.place_path or it.dest for it in self.items if it.dest}

    def unsure_items(self) -> list[PlanItem]:
        return [it for it in self.items if it.unsure]

    def _rebuild(self) -> None:
        n = len(self.items)
        files = f"{n} file{'s' if n != 1 else ''}"
        self.head.setText(f"Tidy {files}?")
        self.go.setText(f"Tidy {files}")
        self.go.setEnabled(n > 0)
        unsure = self.unsure_items()
        _clear(self.unsure_rows)
        self.unsure_box.setVisible(bool(unsure))
        self.unsure_head.setText(f"●  Check these first   {len(unsure)}")
        for it in unsure:
            self.unsure_rows.addWidget(self._unsure_row(it))
        # Keep each row readable even when a question card takes room above.
        self.unsure_scroll.setMinimumHeight(min(len(unsure), 2) * 58)
        self.tree.clear()
        groups: dict[str, list[int]] = {}
        names: dict[str, str] = {}
        for i, it in enumerate(self.items):
            if it.unsure:
                continue
            key = it.place_path.lower() or it.dest.lower()
            names.setdefault(key, it.goes_to)
            groups.setdefault(key, []).append(i)
        bold = QFont()
        bold.setBold(True)
        for key in sorted(groups, key=lambda k: names[k].lower()):
            idxs = groups[key]
            first = self.items[idxs[0]]
            head = QTreeWidgetItem([names[key], f"{len(idxs)}"])
            head.setData(0, ROLE_DEST, "" if first.place else first.dest)
            head.setData(1, Qt.ItemDataRole.UserRole, f"{len(idxs)}")
            head.setFont(0, bold)
            head.setForeground(1, QBrush(qcolor(MUTED)))
            head.setFlags(Qt.ItemFlag.ItemIsEnabled | (Qt.ItemFlag.NoItemFlags if first.place else Qt.ItemFlag.ItemIsDropEnabled))
            self.tree.addTopLevelItem(head)
            for i in sorted(idxs, key=lambda j: self.items[j].filename.lower()):
                it = self.items[i]
                tag, color = self._tag(it)
                child = QTreeWidgetItem([f"   {it.filename}", tag])
                child.setData(0, ROLE_INDEX, i)
                child.setData(1, Qt.ItemDataRole.UserRole, tag)
                child.setToolTip(0, f"{it.filename}\nGoes to {it.goes_to}" + (f"\nFrom {it.host}" if it.host else ""))
                if color:
                    child.setForeground(1, QBrush(qcolor(color)))
                child.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsDragEnabled)
                head.addChild(child)
            head.setExpanded(True)
        todo = len(unsure)
        lead = f"{todo} to check · " if todo else "All checked · "
        self.foot.setText(lead + "drag a file onto a folder to change it")
        self.foot.setToolTip("Drag a file onto a folder, or right-click it, to change where it goes")

    @staticmethod
    def _tag(it: PlanItem) -> tuple[str, str]:
        if it.project:
            return "Project", PURPLE
        if it.by_rule:
            return "Your rule", BLUE
        if it.fixed:
            return "Fixed", GREEN
        if it.host:
            return f"from {it.host}", MUTED
        return "", ""

    def _unsure_row(self, it: PlanItem) -> QWidget:
        row = QWidget()
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(8)
        col = QVBoxLayout()
        col.setSpacing(1)
        name = QLabel(it.filename, row)
        name.setObjectName("UnsureName")
        why = QLabel(it.why, row)
        why.setObjectName("UnsureWhy")
        why.setWordWrap(True)
        col.addWidget(name)
        col.addWidget(why)
        h.addLayout(col, 1)
        row.setMinimumHeight(50)
        pill = QLabel(fixes.leaf(it.dest), row)
        pill.setObjectName("DestPill")
        pill.setToolTip(fixes.crumb(it.dest))
        h.addWidget(pill, 0, Qt.AlignmentFlag.AlignVCenter)
        i = self.items.index(it)
        ok = _button("Looks right", f"Keep {it.filename} in {fixes.leaf(it.dest)}", row, "Ok")
        ok.clicked.connect(lambda _c=False, n=i: self._looks_right(n))
        h.addWidget(ok)
        mv = _button("Move to…", f"Move {it.filename} to another folder", row)
        mv.clicked.connect(lambda _c=False, n=i, b=mv: self._open_menu([n], b.mapToGlobal(b.rect().bottomLeft())))
        h.addWidget(mv)
        return row

    def _looks_right(self, i: int) -> None:
        self.items[i].checked = True
        QTimer.singleShot(0, self._rebuild)

    # ------------------------------------------------------------------
    def _move_selected(self) -> None:
        idxs = self.tree.selected_indexes()
        if not idxs:
            self._say("Pick a file in the list first, then Move to….")
            return
        self._open_menu(idxs, self.btn_move.mapToGlobal(self.btn_move.rect().bottomLeft()))

    def _open_menu(self, idxs: list[int], pos: QPoint) -> None:
        if not idxs:
            return
        first = self.items[idxs[0]]
        menu = folder_menu(self, self.folders, first.dest if len(idxs) == 1 else "", lambda d: self.move_items(idxs, d))
        if self._save_project is not None and len(idxs) == 1:
            menu.addSeparator()
            menu.addAction("＋ Add to a new project…").triggered.connect(lambda: self.start_project(idxs[0]))
        if len(idxs) == 1 and first.unsure:
            menu.addAction("Looks right").triggered.connect(lambda: self._looks_right(idxs[0]))
        menu.exec(pos)

    def _on_dropped(self, idxs: list[int], dest: str) -> None:
        self.move_items(idxs, dest)

    def move_items(self, idxs: list[int], dest: str, *, ask: bool = True) -> None:
        """Send these files to ``dest``. One file moved by hand asks whether to make a rule."""
        moved = []
        for i in idxs:
            if not (0 <= i < len(self.items)):
                continue
            it = self.items[i]
            if it.dest.lower() == dest.lower() and not it.place:
                it.checked = True
                continue
            it.send_to(dest)
            it.fixed = True
            it.checked = True
            it.by_rule = False
            it.project = ""
            moved.append(it)
        if dest.lower() not in (f.lower() for f in self.folders):
            self.folders = sorted([*self.folders, dest], key=str.lower)
        QTimer.singleShot(0, self._rebuild)
        if ask and len(moved) == 1 and self._save_rule is not None:
            it = moved[0]
            self._asking = it
            self.ask.ask_rule(it.filename, it.guess, dest, fixes.rule_options(it.filename, it.source_url))
        elif moved:
            self._say(f"Moved {len(moved)} file{'s' if len(moved) != 1 else ''} to {fixes.leaf(dest)}.")

    def start_project(self, i: int) -> None:
        it = self.items[i]
        others = [o.filename for o in self.items if o is not it]
        name, words = fixes.suggest_project(it.filename, others)
        if not words:
            self._say("That file's name has no words to group a project by.")
            return
        self._asking = it
        first = name.lower()
        self.ask.ask_project(
            it.filename,
            name,
            words,
            lambda ws: fixes.project_matches(ws, [o.filename for o in self.items]),
            first_on=first,
        )
        QTimer.singleShot(30, lambda: (self.ask.name_field.setFocus(), self.ask.name_field.selectAll()))

    def _on_answer(self, kind: str, payload: object) -> None:
        if kind == "always" and isinstance(payload, RuleOption) and self._asking is not None:
            dest = self._asking.dest
            problem = self._save_rule(payload, dest) if self._save_rule else ""
            if problem:
                self._say(problem)
                self.ask.close_card()
                return
            self._similar = fixes.similar_items(self.items, payload, dest, skip=self._asking)
            self._pending_rule = (payload, dest)
            if self._similar:
                self.ask.ask_similar([s.filename for s in self._similar], dest)
                return
            self._say(f"Rule saved. {fixes.cap(payload.label)} now go to {fixes.leaf(dest)}.")
        elif kind == "similar" and self._pending_rule is not None:
            opt, dest = self._pending_rule
            for s in self._similar:
                s.send_to(dest)
                s.by_rule = True
                s.checked = True
            n = len(self._similar)
            self._say(f"Rule saved, and {n} more file{'s' if n != 1 else ''} will go to {fixes.leaf(dest)}.")
            QTimer.singleShot(0, self._rebuild)
        elif kind == "leave" and self._pending_rule is not None:
            opt, dest = self._pending_rule
            self._say(f"Rule saved. {fixes.cap(opt.label)} now go to {fixes.leaf(dest)}.")
        elif kind == "project" and isinstance(payload, tuple):
            name, words = payload
            problem = self._save_project(name, list(words)) if self._save_project else "Projects can't be made here."
            if problem:
                self.ask.show_problem(problem)
                return
            folder = fixes.project_folder(name)
            hits = set(fixes.project_matches(list(words), [o.filename for o in self.items]))
            n = 0
            for it in self.items:
                if it.filename not in hits or it.fixed:
                    continue  # a file the person placed by hand keeps their choice
                if self._route is not None:
                    # Ask the router again with the new project saved: an older project
                    # that also matches still comes first, and the file lands in the
                    # project's type folder (Desk Lamp › Documents), as it will for real.
                    dest, rule = self._route(it)
                    if not dest:
                        continue
                    it.send_to(dest)
                    it.project = rule[len("Project: ") :] if rule.startswith("Project: ") else ""
                    it.checked = True
                    it.by_rule = False
                    if it.project == name:
                        n += 1
                    continue
                it.send_to(folder)
                it.project = name
                it.checked = True
                it.fixed = False
                it.by_rule = False
                n += 1
            for f in {folder, *(it.dest for it in self.items if it.project == name)}:
                if f.lower() not in (x.lower() for x in self.folders):
                    self.folders = sorted([*self.folders, f], key=str.lower)
            self.projects_made.append(name)
            self._say(f"Made the {name} project. {n} file{'s' if n != 1 else ''} will go into it.")
            QTimer.singleShot(0, self._rebuild)
        self._asking = None
        self._pending_rule = None
        self._similar = []
        self.ask.close_card()

    def _say(self, text: str) -> None:
        self.notice.setText(text)
        self.notice.show()


# ---------------------------------------------------------------------------
# After a move from Activity
# ---------------------------------------------------------------------------
class FixAskDialog(QDialog):
    """Ask "Just this file, or always?" and then about look-alikes, for a file already moved.

    ``save_rule(option, dest)`` saves the rule and returns a problem message or "".
    ``find_similar(option, dest)`` returns the names of other recent files the rule
    matches. When the person agrees, ``similar_accepted`` is True after ``exec()``.
    """

    def __init__(
        self,
        filename: str,
        from_dest: str,
        dest: str,
        *,
        source_url: str = "",
        save_rule: Callable[[RuleOption, str], str],
        find_similar: Callable[[RuleOption, str], list[str]],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Remember this fix?")
        self.setStyleSheet(STYLE)
        self.resize(560, 220)
        self._save_rule = save_rule
        self._find_similar = find_similar
        self._dest = dest
        self.option: RuleOption | None = None
        self.similar_accepted = False
        self.similar: list[str] = []
        self.message = ""
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 14, 14, 14)
        self.ask = AskCard(self)
        self.ask.answered.connect(self._on_answer)
        lay.addWidget(self.ask)
        self.ask.ask_rule(filename, from_dest, dest, fixes.rule_options(filename, source_url))

    def _on_answer(self, kind: str, payload: object) -> None:
        if kind == "always" and isinstance(payload, RuleOption):
            problem = self._save_rule(payload, self._dest)
            if problem:
                self.message = problem
                self.accept()
                return
            self.option = payload
            self.message = f"Rule saved. {fixes.cap(payload.label)} now go to {fixes.leaf(self._dest)}."
            self.similar = self._find_similar(payload, self._dest)
            if self.similar:
                self.ask.ask_similar(self.similar, self._dest)
                return
        elif kind == "similar":
            self.similar_accepted = True
        self.accept()


__all__ = ["AskCard", "FixAskDialog", "TidyReviewDialog", "folder_menu"]
