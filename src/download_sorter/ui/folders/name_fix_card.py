"""The amber note on a type folder that also sorts by name or website.

Type folders should sort by file type alone. When one also uses words in file
names (or the website a file came from), its folder page shows this note: what it
does now next to what it would do by type only, and three choices. Nothing
changes until the person picks one, and every choice can be undone.
"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QGridLayout, QLabel, QWidget

from download_sorter import folder_designer as fd


def _quoted(words: list[str], limit: int = 3) -> str:
    shown = " or ".join(f"“{w}”" for w in words[:limit])
    return shown + ("…" if len(words) > limit else "")


def _sites(sites: list[str], limit: int = 2) -> str:
    return " or ".join(sites[:limit]) + ("…" if len(sites) > limit else "")


def _kind(types: list[str]) -> str:
    """What a type folder holds, in a word: "images" for Images, else "files of its types"."""
    names, _extra = fd.type_names_for(types)
    return names[0].lower() if len(names) == 1 else "files of its types"


def note_text(check: fd.NameCheck) -> dict[str, str]:
    """The words on the note for ``check``: title, body and the two compared rows."""
    name = f"“{check.name}”"
    if check.kind == fd.KIND_MIXED:
        kind = _kind(check.types)
        if check.words:
            title = f"{name} also sorts by name"
            body = (
                f"Type folders work best by file type alone. Because of {_quoted(check.words)}, only files named "
                "that way land here, and the rest go to Everything else."
            )
            now = f"Only {kind} named {_quoted(check.words)}"
            if check.sites:
                now += f" or from {_sites(check.sites)}"
            after = f"All {kind}, whatever the name"
        else:
            title = f"{name} also sorts by website"
            body = (
                f"Type folders work best by file type alone. Only files from {_sites(check.sites)} land here, "
                "and the rest go to Everything else."
            )
            now = f"Only {kind} from {_sites(check.sites)}"
            after = f"All {kind}, from any website"
        return {"title": title, "body": body, "now": now, "after_label": "By type only", "after": after}
    if check.kind == fd.KIND_WORDS:
        return {
            "title": f"{name} sorts by name, not by type",
            "body": (
                f"It gets every file named {_quoted(check.words)}, whatever the type. That’s what a project does, "
                "and projects live together in one place."
            ),
            "now": "Downloads › " + check.path.replace("\\", " › "),
            "after_label": "As a project",
            "after": f"Projects › {check.name}",
        }
    return {
        "title": f"{name} sorts by website, not by type",
        "body": (
            f"It gets files from {_sites(check.sites)}. Type folders work best by file type alone, "
            "so new files would go to their type folder instead."
        ),
        "now": f"Files from {_sites(check.sites)}",
        "after_label": "By type only",
        "after": "Each file goes to its type folder",
    }


class NameFixCard(QWidget):
    """Shows one :class:`folder_designer.NameCheck` and the choices for it."""

    def __init__(
        self,
        parent: QWidget,
        *,
        sort_by_type: Callable[[str], None],
        make_project: Callable[[str], None],
        word_project: Callable[[str, list[str]], None],
        keep: Callable[[str], None],
    ) -> None:
        from download_sorter.ui.folders.folders_tab import FlowLayout, _card, _quiet_button

        super().__init__(parent)
        self.check: fd.NameCheck | None = None
        outer = QGridLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.frame, lay = _card(self, "ClashNote")
        outer.addWidget(self.frame, 0, 0)
        self.title = QLabel("", self.frame)
        self.title.setObjectName("CardTitle")
        self.title.setWordWrap(True)
        lay.addWidget(self.title)
        self.body = QLabel("", self.frame)
        self.body.setObjectName("Muted")
        self.body.setWordWrap(True)
        lay.addWidget(self.body)

        rows = QGridLayout()
        rows.setHorizontalSpacing(14)
        rows.setVerticalSpacing(4)
        rows.setContentsMargins(0, 4, 0, 4)
        self.now_label = QLabel("Now", self.frame)
        self.now_label.setStyleSheet("color: #FFC56B; font-weight: 600; font-size: 12px;")
        self.now_text = QLabel("", self.frame)
        self.now_text.setWordWrap(True)
        self.after_label = QLabel("By type only", self.frame)
        self.after_label.setStyleSheet("color: #8CC8FF; font-weight: 600; font-size: 12px;")
        self.after_text = QLabel("", self.frame)
        self.after_text.setWordWrap(True)
        rows.addWidget(self.now_label, 0, 0, Qt.AlignmentFlag.AlignTop)
        rows.addWidget(self.now_text, 0, 1)
        rows.addWidget(self.after_label, 1, 0, Qt.AlignmentFlag.AlignTop)
        rows.addWidget(self.after_text, 1, 1)
        rows.setColumnStretch(1, 1)
        lay.addLayout(rows)

        host = QWidget(self.frame)
        buttons = FlowLayout(host, spacing=8)
        self.primary_btn = _quiet_button("Sort by type only", "", host, "Primary")
        self.second_btn = _quiet_button("Make it a project", "", host)
        self.keep_btn = _quiet_button("Keep it", "Leave this folder as it is and stop asking about it", host)
        for b in (self.primary_btn, self.second_btn, self.keep_btn):
            buttons.addWidget(b)
        lay.addWidget(host)

        self._sort_by_type = sort_by_type
        self._make_project = make_project
        self._word_project = word_project
        self._keep = keep
        self._primary: Callable[[], None] = lambda: None
        self._second: Callable[[], None] = lambda: None
        self.primary_btn.clicked.connect(lambda: self._primary())
        self.second_btn.clicked.connect(lambda: self._second())
        self.keep_btn.clicked.connect(lambda: self.check is not None and self._keep(self.check.path))
        self.hide()

    def _set(self, btn, text: str, tip: str) -> None:  # noqa: ANN001
        btn.setText(text.replace("&", "&&"))
        btn.setAccessibleName(text)
        btn.setToolTip(tip)

    def show_check(self, check: fd.NameCheck | None) -> None:
        self.check = check
        if check is None:
            self.hide()
            return
        text = note_text(check)
        self.title.setText(text["title"])
        self.body.setText(text["body"])
        self.now_text.setText(text["now"])
        self.after_label.setText(text["after_label"])
        self.after_text.setText(text["after"])
        path, words = check.path, list(check.words)
        first = f"“{words[0]}”" if words else ""
        self.second_btn.show()
        if check.kind == fd.KIND_WORDS and check.can_be_project:
            self._set(self.primary_btn, "Make it a project", f"Move “{check.name}” into Projects with its files")
            self._primary = lambda: self._make_project(path)
            self._set(self.second_btn, "Stop sorting by name", "New files go to their type folder instead")
            self._second = lambda: self._sort_by_type(path)
        elif check.kind == fd.KIND_WORDS:
            self._set(self.primary_btn, f"Make {first} a project", "Pick the files with this word for a new project")
            self._primary = lambda: self._word_project(path, words)
            self._set(self.second_btn, "Stop sorting by name", "New files go to their type folder instead")
            self._second = lambda: self._sort_by_type(path)
        elif check.kind == fd.KIND_SITES:
            self._set(self.primary_btn, "Stop sorting by website", "New files go to their type folder instead")
            self._primary = lambda: self._sort_by_type(path)
            self.second_btn.hide()
        else:
            self._set(self.primary_btn, "Sort by type only", "Every file of these types lands here, whatever its name")
            self._primary = lambda: self._sort_by_type(path)
            if words:
                self._set(self.second_btn, f"Make {first} a project", "Pick the files with this word for a new project")
                self._second = lambda: self._word_project(path, words)
            else:
                self.second_btn.hide()
        self.show()


__all__ = ["NameFixCard", "note_text"]
