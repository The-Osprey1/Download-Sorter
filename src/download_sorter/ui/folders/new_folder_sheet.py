"""The New folder sheet: first "what goes in it?", then a short form with a live preview.

Two kinds of top folders:

* **Kinds of files** (a type folder): pick the file types it gets, like Images or CNC.
* **Everything for one project**: files with its word in the name go there, any type.

The preview shows which files sitting in Downloads would move in right now, using
the same router the app sorts with, so what you see is what happens.
"""

from __future__ import annotations

from collections.abc import Callable
import uuid

from PySide6.QtCore import Qt, QTimer
import shiboken6
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from download_sorter import fixes
from download_sorter import folder_designer as fd
from download_sorter.config import Config
from download_sorter.move_plan import MovePlan
from download_sorter.router import FileCandidate, evaluate
from download_sorter.ui.folders.folders_tab import _STYLE, FlowLayout, _clear_layout, _quiet_button
from download_sorter.ui.motion import crossfade_stacked_widget, make_vector_icon
from download_sorter.ui.workers import run_async

KIND_TYPE = "type"
KIND_PROJECT = "project"

_SHEET_STYLE = """
QDialog#NewFolderSheet { background: #1C1C1E; }
QLabel#SheetTitle { font-size: 20px; font-weight: 700; color: #F5F5F7; }
QLabel#FieldLabel { color: #AEAEB2; font-size: 12px; font-weight: 600; }
QLineEdit#SheetField { background: #141416; border: 1px solid #3D3D41; border-radius: 8px; padding: 7px 10px;
    font-size: 14px; }
QLineEdit#SheetField:focus { border-color: #0A84FF; }
QPushButton#Choice { text-align: left; background: #232326; border: 1px solid #2C2C2E; border-radius: 12px;
    padding: 14px; }
QPushButton#Choice:hover { border-color: #0A84FF; background: #26262A; }
QLabel#ChoiceTitle { font-size: 15px; font-weight: 600; color: #F5F5F7; background: transparent; }
QLabel#ChoiceSub { font-size: 12px; color: #98989D; background: transparent; }
QPushButton#Chip { min-height: 30px; padding: 0 12px; border-radius: 15px; font-size: 13px;
    border: 1px solid #3D3D41; background: #141416; color: #D1D1D6; }
QPushButton#Chip:checked { border-color: #0A84FF; background: rgba(10,132,255,0.22); color: #F5F5F7; }
QLabel#Preview { color: #D1D1D6; font-size: 12px; }
QListWidget#PreviewList { background: #141416; border: 1px solid #2C2C2E; border-radius: 8px; font-size: 12px; }
QListWidget#PreviewList::item { padding: 3px 6px; }
"""


def _top(path: str) -> str:
    return fd.norm_path(path).split("\\")[0]


class _Choice(QPushButton):
    """A big two-line button: a title and one plain sentence under it."""

    def __init__(self, title: str, sub: str, icon_color: str, parent: QWidget) -> None:
        super().__init__("", parent)
        self.setObjectName("Choice")
        self.setAccessibleName(title)
        self.setToolTip(sub)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        row = QHBoxLayout(self)
        row.setContentsMargins(14, 12, 14, 12)
        row.setSpacing(12)
        ico = QLabel(self)
        ico.setPixmap(make_vector_icon("folder", icon_color, 28).pixmap(28, 28))
        row.addWidget(ico, 0, Qt.AlignmentFlag.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(2)
        t = QLabel(title, self)
        t.setObjectName("ChoiceTitle")
        s = QLabel(sub, self)
        s.setObjectName("ChoiceSub")
        s.setWordWrap(True)
        col.addWidget(t)
        col.addWidget(s)
        row.addLayout(col, 1)
        for w in (ico, t, s):
            w.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setMinimumHeight(row.sizeHint().height() + 6)


class NewFolderSheet(QDialog):
    """Ask what kind of folder, then its name and what it catches, with a live preview."""

    def __init__(
        self,
        cfg: Config,
        loose: list[FileCandidate],
        parent: QWidget | None = None,
        *,
        start: str = "",
        planner: Callable[[Config, str], MovePlan] | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("NewFolderSheet")
        self.setWindowTitle("New folder")
        self.setModal(True)
        self.setMinimumWidth(520)
        self.setStyleSheet(_STYLE + _SHEET_STYLE)
        self._cfg = cfg
        # Names only: the preview must never read the files themselves on every key press.
        self._loose = [FileCandidate(filename=c.filename, source_url=c.source_url) for c in loose]
        self.kind = ""
        self.name = ""
        self.extensions: list[str] = []
        self.words: list[str] = []
        self._extra_exts: list[str] = []
        self._chips: dict[str, tuple[QPushButton, tuple[str, ...]]] = {}
        self._moving = 0
        # The same planner the move uses, run off the GUI thread. A result for input
        # that has since changed (or a closed sheet) is dropped.
        self._planner = planner
        self._plan: MovePlan | None = None
        self._plan_key: tuple = ()
        self._want_key: tuple = ()
        self._plan_running = False
        self.plan: MovePlan | None = None
        self.held: list[tuple[str, str]] = []

        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 20, 22, 18)
        lay.setSpacing(14)
        self.title = QLabel("What goes in this folder?", self)
        self.title.setObjectName("SheetTitle")
        lay.addWidget(self.title)
        self.stack = QStackedWidget(self)
        lay.addWidget(self.stack, 1)
        self.stack.addWidget(self._build_choose())
        self.stack.addWidget(self._build_type())
        self.stack.addWidget(self._build_project())

        self.problem = QLabel("", self)
        self.problem.setObjectName("NameProblem")
        self.problem.setWordWrap(True)
        self.problem.hide()
        lay.addWidget(self.problem)
        buttons = QHBoxLayout()
        self.back_btn = _quiet_button("Back", "Choose the other kind of folder", self)
        self.back_btn.clicked.connect(lambda: self._go(0))
        buttons.addWidget(self.back_btn)
        buttons.addStretch(1)
        self.cancel_btn = _quiet_button("Cancel", "Close without making a folder", self)
        self.cancel_btn.clicked.connect(self.reject)
        buttons.addWidget(self.cancel_btn)
        self.create_btn = _quiet_button("Make it", "Make this folder", self, "Primary")
        self.create_btn.setDefault(True)
        self.create_btn.clicked.connect(self._create)
        buttons.addWidget(self.create_btn)
        lay.addLayout(buttons)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(120)
        self._timer.timeout.connect(self._update_preview)
        self._go({KIND_TYPE: 1, KIND_PROJECT: 2}.get(start, 0), animate=False)

    # ------------------------------------------------------------------
    # Pages
    # ------------------------------------------------------------------
    def _build_choose(self) -> QWidget:
        page = QWidget(self)
        col = QVBoxLayout(page)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(10)
        self.choice_type = _Choice("Kinds of files", "Like Images or CNC. Pick the file types it gets.", "#64B5FF", page)
        self.choice_type.clicked.connect(lambda: self._go(1))
        self.choice_project = _Choice(
            "Everything for one project",
            "Like a lamp you're printing. Files with its word go here, any type.",
            "#FF9F0A",
            page,
        )
        self.choice_project.clicked.connect(lambda: self._go(2))
        col.addWidget(self.choice_type)
        col.addWidget(self.choice_project)
        col.addStretch(1)
        return page

    def _field(self, page: QWidget, col: QVBoxLayout, label: str, placeholder: str) -> QLineEdit:
        lbl = QLabel(label, page)
        lbl.setObjectName("FieldLabel")
        col.addWidget(lbl)
        edit = QLineEdit(page)
        edit.setObjectName("SheetField")
        edit.setPlaceholderText(placeholder)
        edit.setAccessibleName(label)
        edit.textChanged.connect(lambda _t: self._timer.start())
        col.addWidget(edit)
        return edit

    def _build_type(self) -> QWidget:
        page = QWidget(self)
        col = QVBoxLayout(page)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(8)
        self.type_name = self._field(page, col, "Name", "like CNC or Laser")
        lbl = QLabel("It gets these file types", page)
        lbl.setObjectName("FieldLabel")
        col.addSpacing(4)
        col.addWidget(lbl)
        self.chips_host = QWidget(page)
        self.chips = FlowLayout(self.chips_host, spacing=8)
        col.addWidget(self.chips_host)
        self._build_chips()
        self.type_preview = QLabel("", page)
        self.type_preview.setObjectName("Preview")
        self.type_preview.setWordWrap(True)
        col.addSpacing(4)
        col.addWidget(self.type_preview)
        col.addStretch(1)
        return page

    def _owner_of(self, exts: tuple[str, ...]) -> str:
        """The top folder these types go to now, like ``Images``."""
        for ext in exts:
            dest = self._cfg.category_map.get(ext)
            if dest:
                return _top(dest)
        return ""

    def _build_chips(self) -> None:
        _clear_layout(self.chips)
        self._chips = {}
        for name, exts in fd.TYPE_CHOICES:
            if not exts:
                continue
            self._add_chip(name, tuple(exts))
        for ext in self._extra_exts:
            self._add_chip(ext, (ext,), checked=True)
        more = QPushButton("+ File ending…", self.chips_host)
        more.setObjectName("Chip")
        more.setToolTip("Add one file ending, like .lbrn")
        more.setAccessibleName("Add a file ending")
        more.clicked.connect(self._add_ending)
        self.chips.addWidget(more)

    def _add_chip(self, name: str, exts: tuple[str, ...], *, checked: bool = False) -> None:
        owner = self._owner_of(exts)
        if owner.lower() == name.lower():
            owner = ""
        text = f"{name}  · now {owner}" if owner else name
        # "&" would underline the next letter as a shortcut; show it as written.
        chip = QPushButton(text.replace("&", "&&"), self.chips_host)
        chip.setObjectName("Chip")
        chip.setCheckable(True)
        chip.setChecked(checked)
        chip.setAccessibleName(name)
        chip.setToolTip(", ".join(exts) + (f"\nThese go to {owner} now. Picking them moves them here." if owner else ""))
        chip.toggled.connect(lambda _on: self._timer.start())
        self.chips.addWidget(chip)
        self._chips[name] = (chip, exts)

    def _add_ending(self) -> None:
        text, ok = QInputDialog.getText(self, "Add a file ending", "File ending, like .lbrn:")
        ext = text.strip().lower()
        if not ok or not ext.strip("."):
            return
        ext = ext if ext.startswith(".") else f".{ext}"
        if ext not in self._extra_exts:
            self._extra_exts.append(ext)
        checked = {n for n, (c, _e) in self._chips.items() if c.isChecked()}
        self._build_chips()
        for n in checked:
            if n in self._chips:
                self._chips[n][0].setChecked(True)
        self._timer.start()

    def _build_project(self) -> QWidget:
        page = QWidget(self)
        col = QVBoxLayout(page)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(8)
        self.project_name = self._field(page, col, "Project name", "like Desk Lamp")
        col.addSpacing(4)
        self.project_words = self._field(page, col, "Files with this word in the name", "like lamp")
        hint = QLabel("Use commas for more than one word, like lamp, shade.", page)
        hint.setObjectName("Muted")
        col.addWidget(hint)
        self.project_preview_title = QLabel("", page)
        self.project_preview_title.setObjectName("Preview")
        self.project_preview_title.setWordWrap(True)
        col.addSpacing(4)
        col.addWidget(self.project_preview_title)
        self.project_preview = QListWidget(page)
        self.project_preview.setObjectName("PreviewList")
        self.project_preview.setAccessibleName("Files that would go in")
        self.project_preview.setMaximumHeight(150)
        self.project_preview.setSelectionMode(QListWidget.SelectionMode.NoSelection)
        col.addWidget(self.project_preview)
        col.addStretch(1)
        return page

    # ------------------------------------------------------------------
    # Flow
    # ------------------------------------------------------------------
    def _go(self, index: int, *, animate: bool = True) -> None:
        # Only the page shown sets the sheet's height, so short pages have no empty gap.
        for i in range(self.stack.count()):
            page = self.stack.widget(i)
            pol = QSizePolicy.Policy.Preferred if i == index else QSizePolicy.Policy.Ignored
            page.setSizePolicy(pol, pol)
        if animate:
            crossfade_stacked_widget(self.stack, index)
        else:
            self.stack.setCurrentIndex(index)
        self.title.setText(("What goes in this folder?", "New type folder", "New project")[index])
        on_form = index != 0
        self.back_btn.setVisible(on_form)
        self.create_btn.setVisible(on_form)
        self.problem.hide()
        if index == 1:
            self.type_name.setFocus()
        elif index == 2:
            self.project_name.setFocus()
        self._update_preview()
        QTimer.singleShot(0, self.adjustSize)

    def _picked_exts(self) -> list[str]:
        out: list[str] = []
        for chip, exts in self._chips.values():
            if chip.isChecked():
                out += [e for e in exts if e not in out]
        return out

    def _project_words(self) -> list[str]:
        raw = self.project_words.text()
        if not raw.strip():
            # With no word typed yet, the last word of the name is the obvious one.
            last = fd.clean_name(self.project_name.text()).split(" ")[-1] if self.project_name.text().strip() else ""
            return [last.lower()] if len(last) >= 3 else []
        return fixes.clean_words(raw)

    def _planned(self, cfg: Config, path: str, key: tuple) -> MovePlan | None:
        """The plan for ``key`` if it is ready; otherwise ask for it (off the GUI thread)."""
        self._want_key = key
        if self._plan is not None and self._plan_key == key:
            return self._plan
        if not self._plan_running:
            self._plan_running = True
            planner = self._planner
            assert planner is not None

            def _work() -> tuple[tuple, MovePlan]:
                return key, planner(cfg, path)

            def _done(res: tuple[tuple, MovePlan]) -> None:
                self._plan_running = False
                got_key, plan = res
                if not shiboken6.isValid(self):
                    return
                if got_key == self._want_key:
                    self._plan, self._plan_key = plan, got_key
                self._update_preview()  # shows the fresh plan, or asks again for the newer input

            def _failed(_msg: str) -> None:
                self._plan_running = False

            run_async(_work, _done, _failed, parent=self)
        return None

    def _moving_into(self, cfg: Config, path: str, key: tuple = ()) -> list[tuple[str, str]]:
        self.held = []
        if self._planner is not None:
            plan = self._planned(cfg, path, key)
            if plan is None:
                return []
            self.held = [(m.filename, m.hold) for m in plan.held]
            return [(m.filename, m.dest_folder) for m in plan.moves]
        base = fd.norm_path(path).lower()
        out: list[tuple[str, str]] = []
        for cand in self._loose:
            dec = evaluate(cand, cfg, include_trace=False)
            if dec.action != "move" or dec.relative_dest is None:
                continue
            dest = fd.norm_path(str(dec.relative_dest.parent)).replace("/", "\\")
            if dest.lower() == base or dest.lower().startswith(base + "\\"):
                out.append((cand.filename, dest))
        return out

    def _update_preview(self) -> None:
        index = self.stack.currentIndex()
        problem = ""
        self._moving = 0
        if index == 1:
            problem = self._preview_type()
        elif index == 2:
            problem = self._preview_project()
        self.problem.setText(problem)
        self.problem.setVisible(bool(problem) and index != 0)
        self.create_btn.setEnabled(index != 0 and not problem)
        n = self._moving
        self.create_btn.setText(f"Make it and move {n} file{'s' if n != 1 else ''}" if n else "Make it")

    def _preview_type(self) -> str:
        name = self.type_name.text()
        exts = self._picked_exts()
        arch = fd.working_architecture(self._cfg)
        clean, problem = fd.check_folder_name(arch, name, "")
        if not problem and clean.lower() == fd.PROJECTS_FOLDER.lower():
            problem = "Projects is kept for your projects. Pick another name."
        if not name.strip():
            problem = "Give the folder a name."
        if not exts:
            self.type_preview.setText("Pick at least one file type.")
            return problem or "Pick at least one file type."
        trial_name = clean if (clean and not problem) else f"Preview {uuid.uuid4().hex[:6]}"
        try:
            trial = fd.add_folder(self._cfg, trial_name, "", fd.FolderCues(extensions=exts))
        except fd.DesignerError as exc:
            self.type_preview.setText("")
            return problem or str(exc)
        key = ("type", trial.selected_path.lower(), tuple(exts))
        moving = self._moving_into(trial.config, trial.selected_path, key)
        self._moving = len(moving)
        if self._planner is not None and self._plan_key != key:
            self.type_preview.setText("Looking for files that would move in…")
            return problem
        if moving:
            names = ", ".join(n for n, _d in moving[:6]) + ("…" if len(moving) > 6 else "")
            text = f"{len(moving)} file{'s' if len(moving) != 1 else ''} in Downloads would move in: {names}."
        else:
            text = "No files in Downloads match yet. New ones will land here."
        if self.held:
            text += f" {len(self.held)} more wait{'s' if len(self.held) == 1 else ''} for now: " + "; ".join(
                f"{n} ({why})" for n, why in self.held[:3]
            ) + "."
        owners = sorted({self._owner_of((e,)) for e in exts} - {""}, key=str.lower)
        if owners:
            text += f" These types stop going to {' and '.join(owners)}."
        self.type_preview.setText(text)
        return problem

    def _preview_project(self) -> str:
        name = fd.clean_name(self.project_name.text())
        words = self._project_words()
        self.project_preview.clear()
        if not words:
            self.project_preview_title.setText("Type a word to see which files would go in.")
            self.project_preview.hide()
            return "Give the project a name." if not name else "Add a word that appears in the file names."
        try:
            trial = fd.add_project(self._cfg, name or f"Preview {uuid.uuid4().hex[:6]}", words)
        except fd.DesignerError as exc:
            self.project_preview_title.setText("")
            self.project_preview.hide()
            return str(exc)
        key = ("project", trial.selected_path.lower(), tuple(w.lower() for w in words))
        moving = self._moving_into(trial.config, trial.selected_path, key)
        self._moving = len(moving)
        if self._planner is not None and self._plan_key != key:
            self.project_preview_title.setText("Looking for files that would go in…")
            self.project_preview.hide()
            return "" if name else "Give the project a name."
        # Files with the word that an older project catches first stay with that project.
        taken: set[str] = set()
        for cand in self._loose:
            if any(fixes.name_has_word(cand.filename, w) for w in words):
                rule = str(evaluate(cand, self._cfg, include_trace=False).matched_rule or "")
                if rule.startswith("Project: "):
                    taken.add(rule[len("Project: ") :])
        shown = name or "New project"
        base = fd.norm_path(trial.selected_path)
        for filename, dest in moving:
            inner = dest[len(base) + 1 :] if len(dest) > len(base) else ""
            self.project_preview.addItem(f"{filename}   →   {shown}" + (f" › {inner}" if inner else ""))
        for filename, why in self.held:
            self.project_preview.addItem(f"{filename}   —   {why}")
        if moving:
            n = len(moving)
            self.project_preview_title.setText(f"{n} file{'s' if n != 1 else ''} in Downloads would go in, sorted by type:")
        elif taken:
            self.project_preview_title.setText(
                f"Files with this word go to {' and '.join(sorted(taken))} first, because that project already uses it."
            )
        else:
            self.project_preview_title.setText("No files match yet. New downloads with this word will land here.")
        self.project_preview.setVisible(bool(moving or self.held))
        return "" if name else "Give the project a name."

    def _create(self) -> None:
        self._update_preview()
        if not self.create_btn.isEnabled():
            return
        index = self.stack.currentIndex()
        if index == 1:
            self.kind = KIND_TYPE
            self.name = fd.clean_name(self.type_name.text())
            self.extensions = self._picked_exts()
        elif index == 2:
            self.kind = KIND_PROJECT
            self.name = fd.clean_name(self.project_name.text())
            self.words = self._project_words()
        else:
            return
        # Hand over the plan the person saw, only if it is for exactly this input.
        self.plan = self._plan if (self._planner is not None and self._plan_key == self._want_key) else None
        self.accept()

    def preview_count(self) -> int:
        return self._moving
