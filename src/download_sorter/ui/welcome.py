"""The first-run welcome: three short steps, then the Folders screen.

1. Sorty says hello and names the folder it keeps tidy (with a way to pick another).
2. The folders already in Downloads, ticked, to keep using. Nothing is renamed or moved.
3. You're all set: how many files are waiting for Tidy, and the optional Chrome helper.

The sheet only asks; the caller applies the answers, so nothing changes on disk here.
"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from download_sorter.ui.motion import SortyMascotWidget, animations_enabled, fade_in

_STYLE = """
QDialog#WelcomeSheet { background-color: #1C1C1E; }
QLabel#WelcomeStep { color: #A1A1A6; font-size: 12px; font-weight: 600; }
QLabel#WelcomeTitle { color: #F5F5F7; font-size: 22px; font-weight: 700; }
QLabel#WelcomeBody { color: #A1A1A6; font-size: 13px; }
QFrame#WelcomeBox { background-color: #232326; border: 1px solid #333336; border-radius: 10px; }
QLabel#WelcomeBoxLabel { color: #A1A1A6; font-size: 12px; font-weight: 600; }
QLabel#WelcomePath { color: #F5F5F7; font-weight: 600; }
QListWidget#WelcomeList { background-color: #232326; border: 1px solid #333336; border-radius: 10px; padding: 4px; }
QListWidget#WelcomeList::item { height: 32px; color: #F5F5F7; border-bottom: 1px solid #2C2C2E; }
QPushButton#WelcomePrimary {
    background-color: #0A84FF; border: 1px solid #0A84FF; color: #FFFFFF;
    border-radius: 10px; padding: 10px 18px; font-size: 14px; font-weight: 600;
}
QPushButton#WelcomePrimary:hover { background-color: #3395FF; }
QPushButton#WelcomeQuiet {
    background: transparent; border: none; color: #A1A1A6; padding: 8px 18px; font-size: 13px;
}
QPushButton#WelcomeQuiet:hover { color: #F5F5F7; }
QPushButton#WelcomeLink {
    background: transparent; border: none; color: #409CFF; padding: 0; font-weight: 600; text-align: left;
}
QPushButton#WelcomeLink:hover { color: #6CB4FF; }
"""

STEPS = 3


class _Dots(QWidget):
    """Three dots under each step; the current one is a wider pill."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        lay.addStretch(1)
        self._dots: list[QFrame] = []
        for _ in range(STEPS):
            dot = QFrame(self)
            dot.setFixedHeight(7)
            self._dots.append(dot)
            lay.addWidget(dot)
        lay.addStretch(1)
        self.set_step(0)

    def set_step(self, step: int) -> None:
        for i, dot in enumerate(self._dots):
            on = i == step
            dot.setFixedWidth(18 if on else 7)
            dot.setStyleSheet(f"background-color: {'#F5F5F7' if on else '#48484A'}; border-radius: 3px;")


class WelcomeSheet(QDialog):
    """Three steps for a first launch. Read the answers with :meth:`chosen_folders`."""

    def __init__(
        self,
        watch_folder: str,
        existing: list[tuple[str, str]],
        waiting: int,
        *,
        change_folder: Callable[[], str] | None = None,
        add_to_chrome: Callable[[], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("WelcomeSheet")
        self.setWindowTitle("Welcome to Download Sorter")
        self.setModal(True)
        self.setStyleSheet(_STYLE)
        self.resize(440, 560)
        self._change_folder = change_folder
        self._add_to_chrome = add_to_chrome
        self.wants_chrome = False
        self.folder_changed = False

        lay = QVBoxLayout(self)
        lay.setContentsMargins(28, 24, 28, 20)
        lay.setSpacing(14)
        self.pages = QStackedWidget(self)
        lay.addWidget(self.pages, 1)
        self.dots = _Dots(self)
        lay.addWidget(self.dots)
        self.primary = QPushButton("Continue", self)
        self.primary.setObjectName("WelcomePrimary")
        self.primary.setDefault(True)
        self.primary.setCursor(Qt.CursorShape.PointingHandCursor)
        self.primary.clicked.connect(self._next)
        lay.addWidget(self.primary)
        self.secondary = QPushButton("Skip", self)
        self.secondary.setObjectName("WelcomeQuiet")
        self.secondary.setToolTip("Don't use these folders. You can add them later from the + in Folders.")
        self.secondary.clicked.connect(self._skip_folders)
        lay.addWidget(self.secondary)

        self.pages.addWidget(self._hello_page(watch_folder))
        self.pages.addWidget(self._folders_page(existing))
        self.pages.addWidget(self._done_page(waiting))
        self._show(0)

    # -- pages ---------------------------------------------------------
    def _page(self, step: int, title: str, body: str, *, centred: bool = False) -> tuple[QWidget, QVBoxLayout]:
        page = QWidget(self)
        col = QVBoxLayout(page)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(12)
        lbl_step = QLabel(f"Step {step} of {STEPS}", page)
        lbl_step.setObjectName("WelcomeStep")
        col.addWidget(lbl_step)
        if centred:
            mascot = SortyMascotWidget(size=88, parent=page)
            mascot.setToolTip("Sorty")
            col.addWidget(mascot, 0, Qt.AlignmentFlag.AlignHCenter)
            self.mascot = mascot
        lbl_title = QLabel(title, page)
        lbl_title.setObjectName("WelcomeTitle")
        lbl_title.setWordWrap(True)
        lbl_body = QLabel(body, page)
        lbl_body.setObjectName("WelcomeBody")
        lbl_body.setWordWrap(True)
        if centred:
            lbl_title.setAlignment(Qt.AlignmentFlag.AlignHCenter)
            lbl_body.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        col.addWidget(lbl_title)
        col.addWidget(lbl_body)
        page.setProperty("title", title)
        return page, col

    def _hello_page(self, watch_folder: str) -> QWidget:
        page, col = self._page(
            1,
            "Hi, I'm Sorty",
            "I put each new download in the right folder a few seconds after it finishes. "
            "Nothing already in Downloads moves until you say so.",
            centred=True,
        )
        box = QFrame(page)
        box.setObjectName("WelcomeBox")
        bl = QVBoxLayout(box)
        bl.setContentsMargins(14, 12, 14, 12)
        bl.setSpacing(4)
        cap = QLabel("I'll keep this folder tidy", box)
        cap.setObjectName("WelcomeBoxLabel")
        self.lbl_folder = QLabel(watch_folder, box)
        self.lbl_folder.setObjectName("WelcomePath")
        self.lbl_folder.setWordWrap(True)
        bl.addWidget(cap)
        bl.addWidget(self.lbl_folder)
        if self._change_folder is not None:
            change = QPushButton("Use a different folder", box)
            change.setObjectName("WelcomeLink")
            change.setToolTip("Pick another folder to keep tidy")
            change.setCursor(Qt.CursorShape.PointingHandCursor)
            change.clicked.connect(self._on_change_folder)
            bl.addWidget(change, 0, Qt.AlignmentFlag.AlignLeft)
        col.addWidget(box)
        col.addStretch(1)
        return page

    def _folders_page(self, existing: list[tuple[str, str]]) -> QWidget:
        if existing:
            body = (
                "These folders are already in Downloads. Ticked ones get new files of their kind. "
                "Nothing is renamed or moved."
            )
        else:
            body = (
                "There are no folders in Downloads yet. I'll make each folder the first time a file needs it, "
                "and you can add your own on the Folders screen."
            )
        page, col = self._page(2, "Keep your folders?" if existing else "Your folders", body)
        self.folder_list = QListWidget(page)
        self.folder_list.setObjectName("WelcomeList")
        self.folder_list.setAccessibleName("Folders already in Downloads")
        for label, key in existing:
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, key)
            item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked)
            self.folder_list.addItem(item)
        self.folder_list.itemChanged.connect(lambda _it: self._sync_buttons())
        self.folder_list.setVisible(bool(existing))
        col.addWidget(self.folder_list, 1)
        if not existing:
            col.addStretch(1)
        return page

    def _done_page(self, waiting: int) -> QWidget:
        if waiting:
            files = f"{waiting} file{'s are' if waiting != 1 else ' is'}"
            body = (
                f"New downloads are sorted from now on. {files} already sitting in Downloads; "
                "Tidy shows where each would go before anything moves."
            )
        else:
            body = "New downloads are sorted from now on. Downloads is already tidy."
        page, col = self._page(3, "You're all set", body)
        if self._add_to_chrome is not None:
            box = QFrame(page)
            box.setObjectName("WelcomeBox")
            bl = QVBoxLayout(box)
            bl.setContentsMargins(14, 12, 14, 12)
            bl.setSpacing(4)
            head = QLabel("Optional: add the Chrome helper", box)
            head.setObjectName("WelcomePath")
            text = QLabel("Right-click any link and pick a folder before it downloads.", box)
            text.setObjectName("WelcomeBody")
            text.setWordWrap(True)
            chrome = QPushButton("Add to Chrome", box)
            chrome.setObjectName("WelcomeLink")
            chrome.setToolTip("Set up the Chrome helper after this window closes")
            chrome.setCursor(Qt.CursorShape.PointingHandCursor)
            chrome.clicked.connect(self._on_chrome)
            bl.addWidget(head)
            bl.addWidget(text)
            bl.addWidget(chrome, 0, Qt.AlignmentFlag.AlignLeft)
            col.addWidget(box)
        col.addStretch(1)
        return page

    # -- flow ----------------------------------------------------------
    def step(self) -> int:
        return self.pages.currentIndex()

    def chosen_folders(self) -> list[str]:
        """The ticked existing folders (empty after Skip)."""
        out = []
        for i in range(self.folder_list.count()):
            item = self.folder_list.item(i)
            if item.checkState() == Qt.CheckState.Checked:
                out.append(str(item.data(Qt.ItemDataRole.UserRole)))
        return out

    def _show(self, step: int) -> None:
        self.pages.setCurrentIndex(step)
        self.dots.set_step(step)
        if animations_enabled():
            fade_in(self.pages.currentWidget(), 200)
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        step = self.step()
        self.secondary.setVisible(step == 1 and self.folder_list.count() > 0)
        if step == 0:
            self.primary.setText("Continue")
        elif step == 1:
            n = len(self.chosen_folders())
            if not self.folder_list.count():
                self.primary.setText("Continue")
            elif n == 0:
                self.primary.setText("Don't use any")
            else:
                self.primary.setText("Use this folder" if n == 1 else f"Use these {n} folders")
        else:
            self.primary.setText("Open Folders")

    def _next(self) -> None:
        if self.step() >= STEPS - 1:
            self.accept()
            return
        self._show(self.step() + 1)

    def _skip_folders(self) -> None:
        for i in range(self.folder_list.count()):
            self.folder_list.item(i).setCheckState(Qt.CheckState.Unchecked)
        self._show(2)

    def _on_change_folder(self) -> None:
        if self._change_folder is None:
            return
        chosen = self._change_folder()
        if chosen:
            self.lbl_folder.setText(chosen)
            # The folders listed came from the old place; the Folders screen offers the new one's.
            self.folder_changed = True
            self.folder_list.clear()
            self.folder_list.hide()

    def _on_chrome(self) -> None:
        self.wants_chrome = True
        self.accept()


__all__ = ["WelcomeSheet"]
