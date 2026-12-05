"""The first-run welcome: two short steps, then the Folders screen.

1. Sorty says hello and names the folder it keeps tidy (with a way to pick another).
2. Set it up: what Sorty found and will do, in three lines. One click keeps the folders
   already in Downloads, sorts new downloads, and shows where the loose files would go
   (Tidy's review, so nothing moves before the person sees it). "Let me choose myself"
   changes nothing.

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
QLabel#WelcomeTick { color: #30D158; font-size: 15px; font-weight: 700; }
QLabel#WelcomeLineTitle { color: #F5F5F7; font-size: 14px; font-weight: 600; }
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

STEPS = 2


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
    """Two steps for a first launch. Read the answers with :meth:`chosen_folders` and :attr:`wants_tidy`."""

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
        self._existing = list(existing)
        self._waiting = int(waiting)
        self.wants_chrome = False
        self.folder_changed = False
        self.set_up = False  # True after "Set it up"
        self.wants_tidy = False  # show where the loose files would go, right after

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
        self.secondary = QPushButton("Let me choose myself", self)
        self.secondary.setObjectName("WelcomeQuiet")
        self.secondary.setToolTip("Change nothing now. You can set folders up yourself on the Folders screen.")
        self.secondary.clicked.connect(self._choose_myself)
        lay.addWidget(self.secondary)

        self.pages.addWidget(self._hello_page(watch_folder))
        self.pages.addWidget(self._setup_page())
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

    def _line(self, parent: QWidget, title: str, body: str) -> QWidget:
        row = QWidget(parent)
        rl = QHBoxLayout(row)
        rl.setContentsMargins(0, 4, 0, 4)
        rl.setSpacing(10)
        tick = QLabel("✓", row)
        tick.setObjectName("WelcomeTick")
        rl.addWidget(tick, 0, Qt.AlignmentFlag.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(2)
        t = QLabel(title, row)
        t.setObjectName("WelcomeLineTitle")
        t.setWordWrap(True)
        b = QLabel(body, row)
        b.setObjectName("WelcomeBody")
        b.setWordWrap(True)
        col.addWidget(t)
        col.addWidget(b)
        rl.addLayout(col, 1)
        return row

    def _setup_page(self) -> QWidget:
        page, col = self._page(
            2,
            "I looked through your Downloads",
            "Here is how I'll set things up. No folder is made and no file moves until you see where each one goes.",
        )
        box = QFrame(page)
        box.setObjectName("WelcomeBox")
        bl = QVBoxLayout(box)
        bl.setContentsMargins(14, 8, 14, 8)
        bl.setSpacing(0)
        self.lines: list[str] = []
        n = len(self._existing)
        if n:
            names = [label for label, _key in self._existing]
            shown = ", ".join(names[:3]) + (f" and {n - 3} more" if n > 3 else "")
            title = "Keep your folder as it is" if n == 1 else f"Keep your {n} folders as they are"
            self.lines.append(title)
            bl.addWidget(self._line(box, title, f"{shown}. New files of the same kind go into them. Nothing inside moves."))
        title = "Sort new downloads from now on"
        self.lines.append(title)
        bl.addWidget(
            self._line(
                box,
                title,
                "Each new file goes into a folder for its kind, like Documents or Images. "
                "A folder is made the first time a file needs it.",
            )
        )
        if self._waiting:
            files = f"{self._waiting} loose file{'s' if self._waiting != 1 else ''}"
            title = f"Show where your {files} would go"
            self.lines.append(title)
            bl.addWidget(
                self._line(box, title, "Next you see every file and the folder it would go to, and you can change any before it moves.")
            )
        col.addWidget(box)
        if self._add_to_chrome is not None:
            chrome = QPushButton("Also add the Chrome helper", page)
            chrome.setObjectName("WelcomeLink")
            chrome.setToolTip("Right-click any link and pick a folder before it downloads")
            chrome.setCursor(Qt.CursorShape.PointingHandCursor)
            chrome.clicked.connect(self._on_chrome)
            col.addWidget(chrome, 0, Qt.AlignmentFlag.AlignLeft)
        col.addStretch(1)
        return page

    # -- flow ----------------------------------------------------------
    def step(self) -> int:
        return self.pages.currentIndex()

    def chosen_folders(self) -> list[str]:
        """The folders already in Downloads to keep using: all of them after Set it up, else none."""
        return [key for _label, key in self._existing] if self.set_up and not self.folder_changed else []

    def _show(self, step: int) -> None:
        self.pages.setCurrentIndex(step)
        self.dots.set_step(step)
        if animations_enabled():
            fade_in(self.pages.currentWidget(), 200)
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        last = self.step() >= STEPS - 1
        self.secondary.setVisible(last)
        self.primary.setText("Set it up" if last else "Continue")

    def _next(self) -> None:
        if self.step() >= STEPS - 1:
            self.set_up = True
            self.wants_tidy = self._waiting > 0
            self.accept()
            return
        self._show(self.step() + 1)

    def _choose_myself(self) -> None:
        self.set_up = False
        self.wants_tidy = False
        self.accept()

    def _on_change_folder(self) -> None:
        if self._change_folder is None:
            return
        chosen = self._change_folder()
        if chosen:
            self.lbl_folder.setText(chosen)
            # What was found came from the old place; the Folders screen offers the new one's.
            self.folder_changed = True

    def _on_chrome(self) -> None:
        self.wants_chrome = True
        btn = self.sender()
        if isinstance(btn, QPushButton):
            btn.setText("The Chrome helper is next")
            btn.setEnabled(False)


__all__ = ["WelcomeSheet"]
