"""The page a new person sees right after the welcome, on the Folders screen.

It says what happened to their files (moved, or left alone), offers to put them all
back, and waits for their first download so they see the app work once. It is never
shown again after "Got it" or the next start.

Only the screen lives here. ``FoldersTab`` asks the window to move and undo files, then
tells the page what happened.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget

from download_sorter.ui.motion import SortyMascotWidget

_STYLE = """
QLabel#FirstTitle { color: #F5F5F7; font-size: 24px; font-weight: 700; }
QLabel#FirstBody { color: #A1A1A6; font-size: 14px; }
QLabel#FirstCardTitle { color: #F5F5F7; font-size: 16px; font-weight: 600; }
QLabel#FirstNote { color: #D1D1D6; font-size: 13px; }
QLabel#FirstTick { color: #30D158; font-size: 14px; font-weight: 700; }
QFrame#FirstCard { background: #1C1C1E; border: none; border-radius: 12px; }
"""


def files_text(n: int) -> str:
    return f"{n} file{'' if n == 1 else 's'}"


def top_folder(dest: str, root: Path) -> str:
    """The folder in Downloads that ``dest`` is in, or its own folder's name when it is elsewhere."""
    try:
        parts = Path(dest).relative_to(root).parts
    except ValueError:
        return Path(dest).parent.name
    return parts[0] if len(parts) > 1 else "Downloads"


def why_text(record: dict[str, Any]) -> str:
    """Why the app put a file where it did, in one plain sentence."""
    ext = Path(str(record.get("filename") or "")).suffix.lower()
    reason = str(record.get("reason") or "")
    rule = str(record.get("matched_rule") or "")
    if reason.startswith("File type") and ext:
        return f"Because it's a {ext} file."
    if reason.startswith("Fallback"):
        return f"No folder takes {ext or 'this kind of'} files yet."
    if rule.startswith("Project: "):
        return f"Because its name fits your project {rule[len('Project: '):]}."
    return f"Because of the rule “{rule}”." if rule else ""


class FirstStepsPage(QWidget):
    """What just happened, and the first download."""

    open_downloads = Signal()
    put_back = Signal(str)  # batch id of the first move
    show_files = Signal()  # see where the files that stayed would go
    show_file = Signal(str)  # a sorted file's path
    pick_folder = Signal(object, object)  # the move's record, the button to open the menu under
    undo_file = Signal(object)  # the move's record
    done = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setStyleSheet(_STYLE)
        self.active = False  # shown, or waiting behind another page, until Got it
        self.waiting = False  # the next new download is the first one
        self.batch_id = ""
        self.record: dict[str, Any] = {}
        self._already_there: set[str] = set()

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        outer.addWidget(scroll)
        body = QWidget(scroll)
        scroll.setWidget(body)
        lay = QVBoxLayout(body)
        lay.setContentsMargins(28, 30, 28, 22)
        lay.setSpacing(18)

        head = QHBoxLayout()
        head.setSpacing(16)
        self.mascot = SortyMascotWidget(size=72, parent=body)
        self.mascot.setToolTip("Sorty")
        head.addWidget(self.mascot, 0, Qt.AlignmentFlag.AlignVCenter)
        col = QVBoxLayout()
        col.setSpacing(6)
        self.title = self._label("FirstTitle", body)
        self.body = self._label("FirstBody", body)
        col.addStretch(1)
        col.addWidget(self.title)
        col.addWidget(self.body)
        col.addStretch(1)
        head.addLayout(col, 1)
        lay.addLayout(head)

        self.after_row = QWidget(body)
        row = QHBoxLayout(self.after_row)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(10)
        self.btn_open = self._button("Open my Downloads", "See the folders in File Explorer", self.after_row)
        self.btn_open.clicked.connect(self.open_downloads)
        self.btn_back = self._button("Put them all back", "Undo: every file goes back where it was", self.after_row)
        self.btn_back.clicked.connect(self._on_put_back)
        self.btn_show = self._button(
            "Show me where they would go", "Look at each file and its folder. Nothing moves until you say so.", self.after_row
        )
        self.btn_show.clicked.connect(self.show_files)
        for btn in (self.btn_open, self.btn_back, self.btn_show):
            row.addWidget(btn)
        row.addStretch(1)
        lay.addWidget(self.after_row)

        card = QFrame(body)
        card.setObjectName("FirstCard")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(20, 18, 20, 18)
        cl.setSpacing(8)
        self.card_title = self._label("FirstCardTitle", card)
        self.card_body = self._label("FirstBody", card)
        cl.addWidget(self.card_title)
        cl.addWidget(self.card_body)
        self.file_row = QWidget(card)
        fr = QHBoxLayout(self.file_row)
        fr.setContentsMargins(0, 6, 0, 0)
        fr.setSpacing(10)
        self.btn_file = self._button("Show it", "Show the file in File Explorer", self.file_row)
        self.btn_file.clicked.connect(lambda: self.show_file.emit(str(self.record.get("dest_path") or "")))
        self.btn_pick = self._button("Wrong folder? Pick another", "Move it, and choose whether to remember that", self.file_row)
        self.btn_pick.clicked.connect(lambda: self.pick_folder.emit(dict(self.record), self.btn_pick))
        self.btn_undo = self._button("Undo", "Put this file back in Downloads", self.file_row)
        self.btn_undo.clicked.connect(lambda: self.undo_file.emit(dict(self.record)))
        for btn in (self.btn_file, self.btn_pick, self.btn_undo):
            fr.addWidget(btn)
        fr.addStretch(1)
        cl.addWidget(self.file_row)
        lay.addWidget(card)

        self.facts = QWidget(body)
        facts = QVBoxLayout(self.facts)
        facts.setContentsMargins(0, 0, 0, 0)
        facts.setSpacing(8)
        for text in ("Every move is listed in Activity, and you can undo any of them.", "I never delete your files."):
            line = QHBoxLayout()
            line.setSpacing(9)
            tick = self._label("FirstTick", self.facts)
            tick.setText("✓")
            tick.setWordWrap(False)
            note = self._label("FirstNote", self.facts)
            note.setText(text)
            line.addWidget(tick, 0, Qt.AlignmentFlag.AlignTop)
            line.addWidget(note, 1)
            facts.addLayout(line)
        lay.addWidget(self.facts)
        lay.addStretch(1)

        end = QHBoxLayout()
        end.setSpacing(12)
        self.btn_done = self._button("Got it", "Go to your folders", body, "Primary")
        self.btn_done.clicked.connect(self._on_done)
        end.addWidget(self.btn_done)
        self.end_note = self._label("FirstBody", body)
        end.addWidget(self.end_note, 1)
        lay.addLayout(end)

    def _label(self, name: str, parent: QWidget) -> QLabel:
        label = QLabel("", parent)
        label.setObjectName(name)
        label.setTextFormat(Qt.TextFormat.PlainText)  # file names are never read as markup
        label.setWordWrap(True)
        return label

    def _button(self, text: str, tip: str, parent: QWidget, name: str = "Quiet") -> QPushButton:
        btn = QPushButton(text, parent)
        btn.setObjectName(name)
        btn.setToolTip(tip)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        return btn

    # -- after the welcome ---------------------------------------------
    def show_moved(self, files: int, folders: int, batch_id: str, note: str = "") -> None:
        """The person's files were moved as ``batch_id``."""
        self.batch_id = batch_id
        where = "1 folder" if folders == 1 else f"{folders} folders"
        self.title.setText(f"Done. {files_text(files)} {'is' if files == 1 else 'are'} in {where}.")
        self.body.setText(note or "Open Downloads to see for yourself. Changed your mind? Put them all back.")
        self._after(moved=True, files=files)

    def show_left(self, files: int) -> None:
        """Nothing was moved: ``files`` loose files stay in Downloads."""
        self.batch_id = ""
        if files:
            verb = "stays where it is" if files == 1 else "stay where they are"
            self.title.setText(f"You're set. Your {files_text(files)} {verb}.")
            self.body.setText("I'll only sort what you download from now on. Tidy moves the others whenever you want.")
        else:
            self.title.setText("You're set.")
            self.body.setText("I'll sort what you download from now on.")
        self._after(moved=False, files=files)

    def show_put_back(self, restored: int, note: str = "", *, more: bool = False) -> None:
        """Put them all back has finished. ``note`` says what could not go back.

        ``more``: some files can still go back later (open in an app, or on a drive that
        isn't connected), so the button stays.
        """
        if restored:
            verb = "is" if restored == 1 else "are"
            self.title.setText(f"{files_text(restored)} {verb} back in Downloads.")
            done = "Everything is as it was. I'll only sort what you download from now on."
        elif more:
            self.title.setText("Nothing could be put back yet.")
            done = ""
        else:
            self.title.setText("There is nothing left to put back.")
            done = "Those files were already put back or moved again. I'll sort what you download from now on."
        if more and not note:
            done = "Windows didn't let me move some files back. Try again in a moment."
        self.body.setText(note or done)
        self._after(moved=more, files=restored)

    def forget_files(self) -> None:
        """Something else moved files (Tidy, an Undo): drop counts that may no longer be true."""
        if self.active and not self.record:
            batch = self.batch_id
            self.show_left(0)
            if batch:  # the first move can still be undone
                self.batch_id = batch
                self._after(moved=True, files=0)

    def _after(self, *, moved: bool, files: int) -> None:
        self.active = True
        self.btn_open.setVisible(moved)
        self.btn_back.setVisible(moved)
        self.btn_back.setEnabled(True)
        self.btn_show.setVisible(not moved and files > 0)
        self.after_row.show()
        if not self.record:
            self.card_title.setText("Now try it: download anything")
            self.card_body.setText(
                "Save a picture or a PDF from your browser. I'll put it in the right folder a few seconds "
                "after it finishes, and show you here where it went."
            )
            self.file_row.hide()
            self.facts.hide()
            self.end_note.setText("You can close this window whenever you like. I keep working next to the clock.")

    def put_back_failed(self) -> None:
        self.btn_back.setEnabled(True)

    def _on_put_back(self) -> None:
        self.btn_back.setEnabled(False)  # one click is one undo
        self.put_back.emit(self.batch_id)

    # -- the first download --------------------------------------------
    def wait_for_download(self, already_there: set[str]) -> None:
        """Start waiting. Files that were in Downloads before now are never the first download."""
        self._already_there = {path.lower() for path in already_there}
        self.waiting = not self.record

    def is_first_download(self, record: dict[str, Any]) -> bool:
        return (
            self.active
            and self.waiting
            and bool(record.get("automatic"))
            and not record.get("is_duplicate")
            and str(record.get("src_path") or "").lower() not in self._already_there
        )

    def show_first_download(self, record: dict[str, Any], folder: str) -> None:
        self.waiting = False
        self.record = dict(record)
        self.title.setText("That's it, it's working.")
        self.body.setText("Your first download was sorted on its own.")
        self.after_row.hide()
        self.card_title.setText(f"{record.get('filename')} went to {folder}")
        self.card_body.setText(why_text(record))
        self.card_body.setVisible(bool(self.card_body.text()))
        self.btn_file.setEnabled(True)
        self.btn_pick.setEnabled(True)
        self.btn_undo.setEnabled(True)
        self.file_row.show()
        self.facts.show()
        self.end_note.setText("This page won't show again.")

    def show_file_moved(self, dest_path: str, folder: str) -> None:
        """The person picked another folder for the first download."""
        self.record["dest_path"] = dest_path
        self.record.pop("id", None)
        self.card_title.setText(f"{self.record.get('filename')} is in {folder} now")
        self.card_body.setText("You picked this folder.")
        self.card_body.show()
        self.btn_undo.setEnabled(False)  # the note about that move has its own Undo

    def show_file_back(self, worked: bool, note: str = "", *, more: bool = False) -> None:
        """Undo of the first download has finished. ``more``: it can be tried again."""
        name = self.record.get("filename")
        if worked:
            title, body = f"{name} is back in Downloads", "It stays there until you move it."
        elif more:
            title, body = f"{name} could not be put back yet", "Windows didn't let me move it. Try again in a moment."
        else:
            title, body = f"{name} was already put back or moved", "Activity shows where it went."
        self.card_title.setText(title)
        self.card_body.setText(note or body)
        self.card_body.show()
        for btn in (self.btn_file, self.btn_pick, self.btn_undo):
            btn.setEnabled(more and not worked)

    def _on_done(self) -> None:
        self.active = False
        self.waiting = False
        self.done.emit()


__all__ = ["FirstStepsPage", "files_text", "top_folder", "why_text"]
