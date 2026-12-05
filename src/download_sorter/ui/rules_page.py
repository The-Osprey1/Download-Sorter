"""Settings › Rules & Projects: every project and rule as one plain sentence.

Projects are checked first; rules come next, ahead of the built-in sorting.
Each row can be changed or deleted. Changes go through the Folders screen's
``commit`` so they show a message with Undo.
"""

from __future__ import annotations

import copy
from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QPushButton,
    QRadioButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from download_sorter import fixes
from download_sorter.config import Config
from download_sorter.ui.folders.tidy_review import folder_menu

_STYLE = """
QFrame#RulesCard { background: #1C1C1E; border: 1px solid #2C2C2E; border-radius: 12px; }
QLabel#RulesHead { color: #F5F5F7; font-size: 15px; font-weight: 700; }
QLabel#RulesSub { color: #8E8E93; font-size: 12px; }
QLabel#RuleSentence { color: #F5F5F7; font-size: 13px; }
QLabel#RuleNote { color: #8E8E93; font-size: 11.5px; }
QLabel#RulesEmpty { color: #8E8E93; font-size: 12.5px; padding: 10px 4px; }
QFrame#RuleRow { border-top: 1px solid #2C2C2E; }
QPushButton#RulesQuiet { background: #232326; border: 1px solid #2C2C2E; border-radius: 7px; padding: 4px 10px; }
QPushButton#RulesQuiet:hover { background: #2C2C2E; }
QPushButton#RulesDanger { background: transparent; border: none; color: #FF453A; padding: 4px 8px; }
QPushButton#RulesPrimary { background: #0A84FF; color: white; border: none; border-radius: 7px; padding: 5px 12px;
    font-weight: 600; }
QPushButton#RulesPrimary:disabled { background: #2C2C2E; color: #636366; }
QLineEdit#RulesField { background: #111113; border: 1px solid #3D3D41; border-radius: 7px; padding: 5px 8px; }
QLineEdit#RulesField:focus { border-color: #0A84FF; }
"""


def _btn(text: str, tip: str, parent: QWidget, obj: str = "RulesQuiet") -> QPushButton:
    b = QPushButton(text, parent)
    b.setObjectName(obj)
    b.setToolTip(tip)
    b.setAccessibleName(f"{text}: {tip}")
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    return b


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


class RulesPage(QWidget):
    """Projects and rules, each as a sentence with Change and Delete."""

    def __init__(
        self,
        get_config: Callable[[], Config],
        commit: Callable[[Config, str], None],
        *,
        folders: Callable[[], list[str]],
        loose_names: Callable[[], list[str]] = lambda: [],
        open_editor: Callable[[str], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setStyleSheet(_STYLE)
        self._get_config = get_config
        self._commit = commit
        self._folders = folders
        self._loose_names = loose_names
        self._open_editor = open_editor
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)

        # Projects
        self.proj_card, pl = self._card()
        head = QHBoxLayout()
        col = QVBoxLayout()
        col.setSpacing(1)
        t = QLabel("Projects", self.proj_card)
        t.setObjectName("RulesHead")
        s = QLabel("Checked first, before anything else. Files of any type go in.", self.proj_card)
        s.setObjectName("RulesSub")
        col.addWidget(t)
        col.addWidget(s)
        head.addLayout(col, 1)
        self.btn_new_project = _btn("＋ New project", "Group files whose names share a word, like lamp", self.proj_card)
        self.btn_new_project.clicked.connect(self._toggle_form)
        head.addWidget(self.btn_new_project, 0, Qt.AlignmentFlag.AlignTop)
        pl.addLayout(head)

        self.form = QFrame(self.proj_card)
        fl = QVBoxLayout(self.form)
        fl.setContentsMargins(0, 4, 0, 4)
        fl.setSpacing(6)
        row = QHBoxLayout()
        self.f_name = QLineEdit(self.form)
        self.f_name.setObjectName("RulesField")
        self.f_name.setPlaceholderText("Project name, like Desk lamp")
        self.f_name.setAccessibleName("Project name")
        self.f_words = QLineEdit(self.form)
        self.f_words.setObjectName("RulesField")
        self.f_words.setPlaceholderText("Words in the file names, like lamp, shade")
        self.f_words.setAccessibleName("Project words")
        row.addWidget(self.f_name, 1)
        row.addWidget(self.f_words, 2)
        fl.addLayout(row)
        self.f_preview = QLabel("", self.form)
        self.f_preview.setObjectName("RuleNote")
        self.f_preview.setWordWrap(True)
        fl.addWidget(self.f_preview)
        acts = QHBoxLayout()
        acts.addStretch(1)
        cancel = _btn("Cancel", "Close without making a project", self.form)
        cancel.clicked.connect(self._toggle_form)
        self.f_make = _btn("Create project", "Make the project", self.form, "RulesPrimary")
        self.f_make.clicked.connect(self._make_project)
        acts.addWidget(cancel)
        acts.addWidget(self.f_make)
        fl.addLayout(acts)
        self.form.hide()
        self.f_name.textChanged.connect(lambda _t: self._sync_form())
        self.f_words.textChanged.connect(lambda _t: self._sync_form())
        pl.addWidget(self.form)
        self.proj_rows = QVBoxLayout()
        self.proj_rows.setSpacing(0)
        pl.addLayout(self.proj_rows)
        lay.addWidget(self.proj_card)

        # Rules
        self.rule_card, rl = self._card()
        t2 = QLabel("Your rules", self.rule_card)
        t2.setObjectName("RulesHead")
        s2 = QLabel("These come before the built-in sorting, top to bottom.", self.rule_card)
        s2.setObjectName("RulesSub")
        rl.addWidget(t2)
        rl.addWidget(s2)
        self.rule_rows = QVBoxLayout()
        self.rule_rows.setSpacing(0)
        rl.addLayout(self.rule_rows)
        lay.addWidget(self.rule_card)

        # Files no folder asks for: a choice, so it lives here rather than in the folder list.
        self.else_card, el = self._card()
        t3 = QLabel("Files no folder asks for", self.else_card)
        t3.setObjectName("RulesHead")
        s3 = QLabel("When no project, rule or folder wants a file, this decides where it goes.", self.else_card)
        s3.setObjectName("RulesSub")
        s3.setWordWrap(True)
        el.addWidget(t3)
        el.addWidget(s3)
        self.r_other = QRadioButton("Put them in an “Other” folder", self.else_card)
        self.r_other.setToolTip("Files no folder asks for go into a folder called Other")
        self.r_leave = QRadioButton("Leave them in Downloads", self.else_card)
        self.r_leave.setToolTip("Files no folder asks for stay where they are")
        self._else_group = QButtonGroup(self)
        self._else_group.addButton(self.r_other)
        self._else_group.addButton(self.r_leave)
        el.addWidget(self.r_other)
        el.addWidget(self.r_leave)
        self.r_other.toggled.connect(lambda on: on and self._set_fallback("other"))
        self.r_leave.toggled.connect(lambda on: on and self._set_fallback("leave"))
        lay.addWidget(self.else_card)

        foot = QLabel("Deleting a rule or project never moves files back. Use Undo in Activity for that.", self)
        foot.setObjectName("RulesSub")
        foot.setWordWrap(True)
        lay.addWidget(foot)
        lay.addStretch(1)
        self.refresh()

    def _card(self) -> tuple[QFrame, QVBoxLayout]:
        f = QFrame(self)
        f.setObjectName("RulesCard")
        lay = QVBoxLayout(f)
        lay.setContentsMargins(16, 14, 16, 12)
        lay.setSpacing(8)
        return f, lay

    def _row(self, parent: QWidget, sentence: str, note: str, buttons: list[QPushButton]) -> QFrame:
        row = QFrame(parent)
        row.setObjectName("RuleRow")
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 8, 0, 8)
        h.setSpacing(8)
        col = QVBoxLayout()
        col.setSpacing(2)
        lbl = QLabel(sentence, row)
        lbl.setObjectName("RuleSentence")
        lbl.setWordWrap(True)
        lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        col.addWidget(lbl)
        if note:
            n = QLabel(note, row)
            n.setObjectName("RuleNote")
            n.setWordWrap(True)
            n.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            col.addWidget(n)
        h.addLayout(col, 1)
        for b in buttons:
            b.setParent(row)
            h.addWidget(b, 0, Qt.AlignmentFlag.AlignVCenter)
        return row

    def _empty(self, parent: QWidget, text: str) -> QLabel:
        lbl = QLabel(text, parent)
        lbl.setObjectName("RulesEmpty")
        lbl.setWordWrap(True)
        return lbl

    # ------------------------------------------------------------------
    def refresh(self) -> None:
        cfg = self._get_config()
        for b in (self.r_other, self.r_leave):
            b.blockSignals(True)
        self.r_other.setChecked(cfg.fallback_mode == "other")
        self.r_leave.setChecked(cfg.fallback_mode == "leave")
        for b in (self.r_other, self.r_leave):
            b.blockSignals(False)
        _clear(self.proj_rows)
        _clear(self.rule_rows)
        if not cfg.projects:
            self.proj_rows.addWidget(
                self._empty(
                    self.proj_card,
                    "No projects yet. Name one and give it a word or two, like lamp, and every matching download goes there.",
                )
            )
        for p in cfg.projects:
            words = _btn("Change words", f"Change the words for {p.name}", self.proj_card)
            words.clicked.connect(lambda _c=False, n=p.name: self._change_words(n))
            delete = _btn("Delete", f"Delete the project {p.name}", self.proj_card, "RulesDanger")
            delete.clicked.connect(lambda _c=False, n=p.name: self._delete_project(n))
            self.proj_rows.addWidget(self._row(self.proj_card, fixes.project_sentence(p) + ".", "", [words, delete]))
        rules = fixes.user_rules(cfg)
        if not rules:
            self.rule_rows.addWidget(
                self._empty(
                    self.rule_card,
                    "No rules yet. When you fix a file and choose Always, the rule shows up here as a sentence.",
                )
            )
        for r in rules:
            note = "Made when you fixed a file" if r.id.startswith(fixes.FIX_RULE_PREFIX) else r.name
            change = _btn("Change folder", "Send these files to another folder", self.rule_card)
            change.clicked.connect(lambda _c=False, rid=r.id, b=change: self._change_folder(rid, b))
            buttons = [change]
            if self._open_editor is not None:
                more = _btn("Edit…", "Open every option for this rule", self.rule_card)
                more.clicked.connect(lambda _c=False, rid=r.id: self._open_editor(rid))
                buttons.append(more)
            delete = _btn("Delete", "Delete this rule", self.rule_card, "RulesDanger")
            delete.clicked.connect(lambda _c=False, rid=r.id: self._delete_rule(rid))
            buttons.append(delete)
            self.rule_rows.addWidget(self._row(self.rule_card, fixes.rule_sentence(r), note, buttons))

    def _set_fallback(self, mode: str) -> None:
        cfg = copy.deepcopy(self._get_config())
        if cfg.fallback_mode == mode:
            return
        cfg.fallback_mode = mode
        self._commit(cfg, "Files no folder asks for: " + ("put in “Other”" if mode == "other" else "left in Downloads"))

    # -- projects
    def _toggle_form(self) -> None:
        show = self.form.isHidden()
        self.form.setVisible(show)
        self.btn_new_project.setVisible(not show)
        if show:
            self.f_name.clear()
            self.f_words.clear()
            self._sync_form()
            self.f_name.setFocus()

    def _sync_form(self) -> None:
        words = fixes.clean_words(self.f_words.text())
        problem = fixes.check_project(self._get_config(), self.f_name.text(), words) if (
            self.f_name.text().strip() or words
        ) else ""
        if not self.f_words.text().strip():
            text = "Type a word or two that appears in the file names."
        elif problem:
            text = problem
        else:
            hits = fixes.project_matches(words, self._loose_names())
            text = (
                f"{len(hits)} file{'s' if len(hits) != 1 else ''} in Downloads match now: " + ", ".join(hits[:6])
                if hits
                else "No files match yet. New downloads that match will go there."
            )
        self.f_preview.setText(text)
        self.f_make.setEnabled(bool(self.f_name.text().strip() and words and not problem))

    def _make_project(self) -> None:
        try:
            cfg, project = fixes.add_project(copy.deepcopy(self._get_config()), self.f_name.text(), self.f_words.text())
        except fixes.FixError as exc:
            self.f_preview.setText(str(exc))
            return
        self.form.hide()
        self.btn_new_project.show()
        self._commit(cfg, f"Made the {project.name} project. Matching files go to {fixes.crumb(project.folder)}")

    def _change_words(self, name: str) -> None:
        cfg = self._get_config()
        project = next((p for p in cfg.projects if p.name == name), None)
        if project is None:
            return
        text, ok = QInputDialog.getText(
            self, "Project words", f"Words that send files to {name} (separate with commas):", text=", ".join(project.keywords)
        )
        if not ok:
            return
        try:
            out = fixes.update_project(copy.deepcopy(cfg), name, text)
        except fixes.FixError as exc:
            self._commit(cfg, str(exc))
            return
        self._commit(out, f"Updated the {name} project")

    def _delete_project(self, name: str) -> None:
        try:
            out = fixes.remove_project(copy.deepcopy(self._get_config()), name)
        except fixes.FixError:
            return
        self._commit(out, f"Deleted the {name} project. Its files stay where they are")

    # -- rules
    def _change_folder(self, rule_id: str, button: QPushButton) -> None:
        cfg = self._get_config()
        rule = next((r for r in cfg.rules if r.id == rule_id), None)
        if rule is None:
            return

        def _pick(dest: str) -> None:
            try:
                out = fixes.set_rule_destination(copy.deepcopy(self._get_config()), rule_id, dest)
            except fixes.FixError:
                return
            self._commit(out, f"Rule changed: {fixes.rule_sentence(next(r for r in out.rules if r.id == rule_id))}")

        menu = folder_menu(self, self._folders(), rule.destination, _pick)
        menu.exec(button.mapToGlobal(button.rect().bottomLeft()))

    def _delete_rule(self, rule_id: str) -> None:
        try:
            out = fixes.delete_rule(copy.deepcopy(self._get_config()), rule_id)
        except fixes.FixError:
            return
        self._commit(out, "Deleted the rule. Files it moved stay where they are")


__all__ = ["RulesPage"]
