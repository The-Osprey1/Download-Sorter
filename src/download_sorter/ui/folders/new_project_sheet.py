"""The New project sheet: type one word, see every file that has it, then make the project.

The search looks through the whole of Downloads (loose files, the type folders and
Everything else) off the GUI thread, and plans the moves with the same planner
every folder fill uses. Each match is a row with a tick box showing where it is
now and where it goes inside the project. Files the app leaves alone (still being
saved, held for the slicer, or already in another project) show on their own lines
with the reason. Only the ticked files move, each checked again just before it
moves, and the whole step can be undone.
"""

from __future__ import annotations

import copy
from pathlib import Path

import shiboken6
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from download_sorter.ui.appearance import qcolor
from download_sorter import fixes
from download_sorter import folder_designer as fd
from download_sorter import project_finder as pf
from download_sorter.config import Config
from download_sorter.move_plan import MovePlan
from download_sorter.ui.folders.folders_tab import _STYLE, _quiet_button
from download_sorter.ui.workers import run_async

ROLE_FILE = Qt.ItemDataRole.UserRole + 1

_SHEET_STYLE = """
QDialog#NewProjectSheet { background: #1C1C1E; }
QLabel#SheetTitle { font-size: 20px; font-weight: 700; color: #F5F5F7; }
QLabel#SheetSub { color: #98989D; font-size: 13px; }
QLabel#FieldLabel { color: #AEAEB2; font-size: 12px; font-weight: 600; }
QLineEdit#WordField { background: #141416; border: 1px solid #3D3D41; border-radius: 10px; padding: 9px 12px;
    font-size: 20px; font-weight: 600; }
QLineEdit#WordField:focus { border-color: #0A84FF; }
QLineEdit#SheetField { background: #141416; border: 1px solid #3D3D41; border-radius: 8px; padding: 6px 10px;
    font-size: 14px; }
QLineEdit#SheetField:focus { border-color: #0A84FF; }
QLabel#FoundLine { color: #F5F5F7; font-size: 13px; font-weight: 600; }
QTreeWidget#FoundList { background: #141416; border: 1px solid #2C2C2E; border-radius: 10px; font-size: 12px;
    outline: 0; }
QTreeWidget#FoundList::item { height: 26px; }
QTreeWidget#FoundList QHeaderView::section { background: #141416; color: #8E8E93; border: none;
    border-bottom: 1px solid #2C2C2E; padding: 4px 6px; font-size: 11px; font-weight: 600; }
"""


def _where(rel: str) -> str:
    """A folder inside Downloads as people see it: Everything else for Other."""
    clean = fd.norm_path(rel)
    if not clean:
        return "Downloads"
    if clean.lower() == "other":
        return "Everything else"
    return fixes.crumb(clean)


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _change_for(cfg: Config, name: str, words: list[str], from_folder: str) -> fd.Change:
    """The settings change making this project is: the same one the preview plans with."""
    if from_folder:
        return fd.project_from_folder_words(cfg, from_folder, name, words)
    return fd.add_project(cfg, name, words)


class NewProjectSheet(QDialog):
    """Make a project from a word, showing every file it would gather first.

    After ``exec()`` returns Accepted, ``name``, ``words`` and ``approved_plan`` (the
    planned moves for the ticked rows only) say what to make and move.
    ``from_folder`` is the type folder the word came from, when the sheet was opened
    from its "Make a project" button. ``planner`` is ``SorterService.plan_fill`` as a
    :data:`project_finder.Planner`.
    """

    def __init__(
        self,
        cfg: Config,
        root: Path,
        planner: pf.Planner,
        parent: QWidget | None = None,
        *,
        word: str = "",
        from_folder: str = "",
    ) -> None:
        super().__init__(parent)
        self.setObjectName("NewProjectSheet")
        self.setWindowTitle("New project")
        self.setModal(True)
        self.setMinimumWidth(620)
        self.setStyleSheet(_STYLE + _SHEET_STYLE)
        self._cfg = copy.deepcopy(cfg)
        self._root = Path(root)
        self._planner = planner
        self.from_folder = fd.norm_path(from_folder)
        self.name = ""
        self.words: list[str] = []
        self.approved_plan: MovePlan | None = None
        self._plan: pf.GatherPlan | None = None
        # What the shown plan was made for: (project name, words). A stale one is never handed over.
        self._plan_key: tuple = ()
        self._searching = False
        self._search_id = 0
        self._name_touched = False
        self._filling_name = False

        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 22, 24, 18)
        lay.setSpacing(10)
        title = QLabel("New project", self)
        title.setObjectName("SheetTitle")
        lay.addWidget(title)
        sub = QLabel(
            "Type a word that’s in the file names. Every file with it is shown here before anything moves.",
            self,
        )
        sub.setObjectName("SheetSub")
        sub.setWordWrap(True)
        lay.addWidget(sub)
        if self.from_folder:
            note = QLabel(
                f"“{fd.norm_path(from_folder).split(chr(92))[-1]}” goes back to sorting by type only.", self
            )
            note.setObjectName("Muted")
            note.setWordWrap(True)
            lay.addWidget(note)
        lay.addSpacing(4)

        self.word_edit = QLineEdit(self)
        self.word_edit.setObjectName("WordField")
        self.word_edit.setPlaceholderText("like lamp")
        self.word_edit.setAccessibleName("Word in the file names")
        self.word_edit.setToolTip("Files with this word in the name go in the project. Use commas for more words.")
        self.word_edit.textChanged.connect(self._on_word)
        lay.addWidget(self.word_edit)

        name_row = QHBoxLayout()
        name_row.setSpacing(10)
        name_lbl = QLabel("Project name", self)
        name_lbl.setObjectName("FieldLabel")
        name_row.addWidget(name_lbl)
        self.name_edit = QLineEdit(self)
        self.name_edit.setObjectName("SheetField")
        self.name_edit.setPlaceholderText("fills in from the word")
        self.name_edit.setAccessibleName("Project name")
        self.name_edit.textChanged.connect(self._on_name)
        name_row.addWidget(self.name_edit, 1)
        lay.addLayout(name_row)

        self.found_line = QLabel("", self)
        self.found_line.setObjectName("FoundLine")
        self.found_line.setWordWrap(True)
        lay.addSpacing(4)
        lay.addWidget(self.found_line)

        self.found = QTreeWidget(self)
        self.found.setObjectName("FoundList")
        self.found.setAccessibleName("Files with the word")
        self.found.setColumnCount(3)
        self.found.setHeaderLabels(["File", "Now in", "Goes to"])
        self.found.setRootIsDecorated(False)
        self.found.setUniformRowHeights(True)
        self.found.setSelectionMode(QTreeWidget.SelectionMode.NoSelection)
        self.found.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        head = self.found.header()
        head.setStretchLastSection(True)
        head.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        head.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        head.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.found.setMinimumHeight(220)
        self.found.itemChanged.connect(lambda _i, _c: self._update_buttons())
        lay.addWidget(self.found, 1)

        self.problem = QLabel("", self)
        self.problem.setObjectName("NameProblem")
        self.problem.setWordWrap(True)
        self.problem.hide()
        lay.addWidget(self.problem)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.cancel_btn = _quiet_button("Cancel", "Close without making a project", self)
        self.cancel_btn.clicked.connect(self.reject)
        buttons.addWidget(self.cancel_btn)
        self.create_btn = _quiet_button("Make project", "Make the project and move the ticked files in", self, "Primary")
        self.create_btn.setDefault(True)
        self.create_btn.clicked.connect(self._create)
        buttons.addWidget(self.create_btn)
        lay.addLayout(buttons)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(250)
        self._timer.timeout.connect(self._search)
        if word:
            self.word_edit.setText(word)
        else:
            self._show_plan(None)
        self.word_edit.setFocus()

    # ------------------------------------------------------------------
    # Typing
    # ------------------------------------------------------------------
    def _words(self) -> list[str]:
        return pf.usable_words(self.word_edit.text())

    def _on_word(self, _text: str) -> None:
        if not self._name_touched:
            words = fixes.clean_words(self.word_edit.text())
            self._filling_name = True
            self.name_edit.setText(fixes.cap(words[0]) if words else "")
            self._filling_name = False
        self._timer.start()
        self._update_buttons()

    def _on_name(self, text: str) -> None:
        if not self._filling_name:
            self._name_touched = bool(text.strip())
        self._timer.start()
        self._update_buttons()

    # ------------------------------------------------------------------
    # Search (off the GUI thread)
    # ------------------------------------------------------------------
    def _key(self) -> tuple:
        return (fd.clean_name(self.name_edit.text()).lower(), tuple(w.lower() for w in self._words()))

    def _search(self) -> None:
        words = self._words()
        if not words:
            self._show_plan(None)
            return
        self._search_id += 1
        search_id = self._search_id
        key = self._key()
        self._searching = True
        self.found_line.setText("Looking through Downloads…")
        self._update_buttons()
        cfg, root, planner = self._cfg, self._root, self._planner
        name = fd.clean_name(self.name_edit.text()) or "New project"
        try:
            change = _change_for(cfg, name, words, self.from_folder)
            after, folder, fill = change.config, change.selected_path, change.all_fill_paths()
        except fd.DesignerError:
            # The name has a problem (shown under the list); still show what the word finds.
            after, folder = pf.trial_config(cfg, name, words), fixes.project_folder(name)
            fill = [folder]

        def work() -> pf.GatherPlan:
            return pf.plan_gather(root, after, folder, words, planner=planner, fill=fill)

        def done(plan: pf.GatherPlan) -> None:
            if not shiboken6.isValid(self) or search_id != self._search_id:
                return  # the word changed while this search ran
            self._searching = False
            self._plan_key = key
            self._show_plan(plan)

        def failed(_message: str) -> None:
            if not shiboken6.isValid(self) or search_id != self._search_id:
                return
            self._searching = False
            self._plan = None
            self.found.clear()
            self.found_line.setText("Couldn’t look through Downloads just now. Try again in a moment.")
            self._update_buttons()

        run_async(work, done, failed, parent=self)

    def _row(self, f: pf.FoundFile, *, ticked: bool | None, to: str) -> QTreeWidgetItem:
        item = QTreeWidgetItem([f.name, _where(f.at), to])
        item.setData(0, ROLE_FILE, str(f.path))
        item.setToolTip(0, str(f.path))
        if ticked is None:
            item.setFlags(Qt.ItemFlag.ItemIsEnabled)
            for col in range(3):
                item.setForeground(col, qcolor("#8E8E93"))
        else:
            item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(0, Qt.CheckState.Checked if ticked else Qt.CheckState.Unchecked)
        return item

    def _show_plan(self, plan: pf.GatherPlan | None) -> None:
        self._plan = plan
        self.found.blockSignals(True)
        self.found.clear()
        words = self._words()
        if plan is None or not words:
            self.found_line.setText("Type a word to see the files that have it.")
            self.found.hide()
        else:
            project = plan.name
            base = fd.norm_path(plan.folder)
            for f in plan.moving:
                inner = f.to[len(base) + 1 :] if len(f.to) > len(base) else ""
                to = project + (f" › {inner.replace(chr(92), ' › ')}" if inner else "")
                self.found.addTopLevelItem(self._row(f, ticked=True, to=to))
            if plan.back:
                leaf = self.from_folder.split("\\")[-1] if self.from_folder else ""
                self._gap(f"Back into “{leaf}”, which sorts by type only again" if leaf else "Also moving")
                for f in plan.back:
                    self.found.addTopLevelItem(self._row(f, ticked=True, to=_where(f.to)))
            staying = plan.held + plan.staying
            if staying and (plan.moving or plan.back):
                self._gap("Staying where they are")
            for f in plan.held:
                self.found.addTopLevelItem(self._row(f, ticked=None, to=f"{f.note}, so it stays for now"))
            for f in plan.staying:
                self.found.addTopLevelItem(self._row(f, ticked=None, to=f.note))
            quoted = " or ".join(f"“{w}”" for w in words)
            if plan.found:
                line = f"{_plural(plan.found, 'file')} {'has' if plan.found == 1 else 'have'} {quoted} in the name"
                if plan.capped:
                    line += " (Downloads is very full, so only part of it was searched)"
                self.found_line.setText(line + ".")
            else:
                self.found_line.setText(f"No files have {quoted} yet. New downloads with it will go in the project.")
            self.found.setVisible(plan.found > 0)
        self.found.blockSignals(False)
        self._update_buttons()

    def _gap(self, text: str) -> None:
        gap = QTreeWidgetItem([text, "", ""])
        gap.setFlags(Qt.ItemFlag.NoItemFlags)
        font = QFont(self.found.font())
        font.setBold(True)
        gap.setFont(0, font)
        gap.setForeground(0, qcolor("#AEAEB2"))
        self.found.addTopLevelItem(gap)
        gap.setFirstColumnSpanned(True)  # only works once the row is in the list

    # ------------------------------------------------------------------
    # Buttons
    # ------------------------------------------------------------------
    def ticked_paths(self) -> list[str]:
        out: list[str] = []
        for i in range(self.found.topLevelItemCount()):
            item = self.found.topLevelItem(i)
            if item.flags() & Qt.ItemFlag.ItemIsUserCheckable and item.checkState(0) == Qt.CheckState.Checked:
                out.append(str(item.data(0, ROLE_FILE)))
        return out

    def _problem(self) -> str:
        words = fixes.clean_words(self.word_edit.text())
        if not words:
            return ""
        name = fd.clean_name(self.name_edit.text())
        problem = fixes.check_project(self._cfg, name, words)
        if not problem and fd.find_node(fd.working_architecture(self._cfg), fixes.project_folder(name)) is not None:
            problem = f"Projects already has a folder called “{name}”."
        return problem

    def _update_buttons(self) -> None:
        problem = self._problem()
        self.problem.setText(problem)
        self.problem.setVisible(bool(problem))
        ready = (
            bool(self._words())
            and not problem
            and not self._searching
            and not self._timer.isActive()
            and self._plan is not None
            and self._plan_key == self._key()
        )
        n = len(self.ticked_paths()) if ready else 0
        self.create_btn.setText(f"Make project and move {_plural(n, 'file')}" if n else "Make project")
        self.create_btn.setEnabled(ready)

    def _create(self) -> None:
        if self._timer.isActive() or (self._words() and self._plan_key != self._key()):
            self._timer.stop()
            self._search()  # the button stays off until the plan for this input is shown
        self._update_buttons()
        if not self.create_btn.isEnabled() or self._plan is None:
            return
        self.name = fd.clean_name(self.name_edit.text())
        self.words = fixes.clean_words(self.word_edit.text())
        # Hand over exactly what the person saw and ticked.
        self.approved_plan = self._plan.approved(self.ticked_paths())
        self.accept()

    def preview_count(self) -> int:
        return len(self.ticked_paths())


def project_change(cfg: Config, sheet: NewProjectSheet) -> fd.Change:
    """The settings change for what the sheet chose, carrying the plan the person approved.

    Only the ticked files move, with no second question. If the settings changed so
    the change now fills other folders than the plan was made for, the plan is not
    used and the move is planned and shown again.
    """
    change = _change_for(cfg, sheet.name, sheet.words, sheet.from_folder)
    plan = sheet.approved_plan
    if plan is not None and [fd.norm_path(f).lower() for f in plan.folders] == [
        fd.norm_path(p).lower() for p in change.all_fill_paths()
    ]:
        change.approved_plan = plan
    return change


__all__ = ["NewProjectSheet", "project_change"]
