"""The Folder checkup sheet: what the checkup is sure about, with ticks, and Ask Claude for the rest.

Nothing moves until Apply. The sheet only shows a ``checkup.CheckupResult``; the
Folders screen runs the ticked changes as one edit with one Undo.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from download_sorter import checkup as ck
from download_sorter.ui.folders.folders_tab import _STYLE, _quiet_button

_MAX_NOTES = 8
_MAX_UNSURE = 5


def _label(text: str, parent: QWidget, obj: str = "", *, wrap: bool = True) -> QLabel:
    lbl = QLabel(text, parent)
    if obj:
        lbl.setObjectName(obj)
    lbl.setWordWrap(wrap)
    lbl.setTextFormat(Qt.TextFormat.PlainText)
    return lbl


class CheckupDialog(QDialog):
    """Shows a checkup. ``chosen()`` is what was ticked; ``ask_claude`` fires for the Ask Claude button."""

    ask_claude = Signal()

    def __init__(self, result: ck.CheckupResult, *, claude_on: bool, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.result = result
        self.setWindowTitle("Folder checkup")
        self.setObjectName("CheckupSheet")
        self.resize(620, 560)
        self.setStyleSheet(_STYLE)
        self._boxes: list[tuple[QCheckBox, ck.Finding]] = []
        self._twin_boxes: list[tuple[QCheckBox, QComboBox, object]] = []
        twins = list(getattr(result, "twins", []) or [])

        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 18, 22, 16)
        lay.setSpacing(10)
        head = _label("Folder checkup", self, wrap=False)
        head.setStyleSheet("font-size: 20px; font-weight: 700;")
        lay.addWidget(head)
        sure = result.sure
        empties = [f for f in result.info if f.kind == ck.EMPTY and f.removable]
        tail = " Nothing moves until you press Apply." if (sure or twins or empties) else ""
        lay.addWidget(_label(ck.summary_line(result) + tail, self, "Muted"))

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        body = QWidget(scroll)
        bl = QVBoxLayout(body)
        bl.setContentsMargins(0, 4, 4, 4)
        bl.setSpacing(12)
        scroll.setWidget(body)
        lay.addWidget(scroll, 1)

        if sure:
            bl.addWidget(_label("READY TO TIDY", body, "SideEyebrow", wrap=False))
            card, cl = self._card(body)
            for f in sure:
                row = QVBoxLayout()
                row.setSpacing(2)
                count = f.count_text()
                box = QCheckBox(f.title + (f"  ·  {count}" if count else ""), card)
                box.setChecked(True)
                box.setAccessibleName(f.title)
                box.setToolTip(f.why)
                box.toggled.connect(lambda _on: self._sync())
                row.addWidget(box)
                why = _label(f.why, card, "Muted")
                why.setContentsMargins(26, 0, 0, 0)
                row.addWidget(why)
                cl.addLayout(row)
                self._boxes.append((box, f))
            bl.addWidget(card)
        elif not twins:
            card, cl = self._card(body)
            cl.addWidget(_label("Nothing here needs changing", card, "CardTitle"))
            cl.addWidget(
                _label(
                    "Your folders already look tidy to the app's own checks. They only change things "
                    "they can be sure about.",
                    card,
                    "Muted",
                )
            )
            bl.addWidget(card)

        if twins:
            bl.addWidget(_label("SAME FOLDER IN TWO PLACES", body, "SideEyebrow", wrap=False))
            for twin in twins:
                bl.addWidget(self._twin_card(body, twin))

        if empties:
            bl.addWidget(_label("EMPTY FOLDERS  ·  TICK TO REMOVE", body, "SideEyebrow", wrap=False))
            card, cl = self._card(body)
            for f in empties:
                box = QCheckBox(f"Remove {f.title.removesuffix(' is empty')}", card)
                box.setChecked(False)  # you may keep an empty folder on purpose
                box.setAccessibleName(f"Remove the empty folder {f.title.removesuffix(' is empty')}")
                box.setToolTip(f.why)
                box.toggled.connect(lambda _on: self._sync())
                cl.addWidget(box)
                self._boxes.append((box, f))
            cl.addWidget(_label("Nothing is inside them, not even hidden files. Undo makes them again.", card, "Muted"))
            bl.addWidget(card)

        notes = [f for f in result.info if not (f.kind == ck.EMPTY and f.removable)]
        if notes:
            bl.addWidget(_label("WORTH A LOOK  ·  NOTHING CHANGES", body, "SideEyebrow", wrap=False))
            card, cl = self._card(body)
            for f in notes[:_MAX_NOTES]:
                cl.addWidget(_label(f.title, card, "CardTitle"))
                cl.addWidget(_label(f.why, card, "Muted"))
            if len(notes) > _MAX_NOTES:
                cl.addWidget(_label(f"and {len(notes) - _MAX_NOTES} more", card, "Muted"))
            bl.addWidget(card)
        # Ask Claude comes last, so the lists you tick sit together above it.
        bl.addWidget(self._claude_card(body, claude_on))
        bl.addStretch(1)

        foot = QHBoxLayout()
        self.foot_note = _label("", self, "Muted")
        foot.addWidget(self.foot_note, 1)
        self.close_btn = _quiet_button("Close" if not (sure or empties or twins) else "Cancel", "Close without changing anything", self)
        self.close_btn.clicked.connect(self.reject)
        foot.addWidget(self.close_btn)
        self.apply_btn = _quiet_button("Apply", "Make the ticked changes. One Undo puts them back.", self, "Primary")
        self.apply_btn.clicked.connect(self.accept)
        self.apply_btn.setVisible(bool(sure or empties or twins))
        foot.addWidget(self.apply_btn)
        lay.addLayout(foot)
        self._sync()

    def _card(self, parent: QWidget) -> tuple[QFrame, QVBoxLayout]:
        frame = QFrame(parent)
        frame.setObjectName("Card")
        cl = QVBoxLayout(frame)
        cl.setContentsMargins(14, 12, 14, 12)
        cl.setSpacing(6)
        return frame, cl

    def _twin_card(self, parent: QWidget, twin: object) -> QFrame:
        """One folder kept twice: both places, which copy to keep, conflicts, and a tick to put them together."""
        from download_sorter import twin_folders as tw

        assert isinstance(twin, tw.TwinFolder)
        card, cl = self._card(parent)
        box = QCheckBox(f"Put “{twin.name}” together  ·  {twin.total} files", card)
        box.setChecked(False)  # outside Downloads: only when the person ticks it
        box.setAccessibleName(f"Put {twin.name} together")
        box.setToolTip(f"{twin.a}\n{twin.b}")
        box.toggled.connect(lambda _on: self._sync())
        cl.addWidget(box)
        for path, place in ((twin.a, twin.a_place), (twin.b, twin.b_place)):
            line = _label(f"{place}:  {twin.same} same, {twin.only_in(path)} only here", card, "Muted")
            line.setToolTip(path)
            line.setContentsMargins(26, 0, 0, 0)
            cl.addWidget(line)
        row = QHBoxLayout()
        row.setContentsMargins(26, 0, 0, 0)
        row.addWidget(_label("Keep the copy in", card, "Muted", wrap=False))
        keep = QComboBox(card)
        keep.setAccessibleName(f"Which copy of {twin.name} to keep")
        keep.setToolTip("The files only in the other copy move into this one")
        keep.addItem(twin.a_place, twin.a)
        keep.addItem(twin.b_place, twin.b)
        keep.setCurrentIndex(0 if twin.keep == twin.a else 1)
        row.addWidget(keep)
        row.addStretch(1)
        cl.addLayout(row)
        why = _label(tw.why_text(twin), card, "Muted")
        why.setContentsMargins(26, 0, 0, 0)
        keep.currentIndexChanged.connect(lambda _i: why.setText(tw.why_text(twin, str(keep.currentData()))))
        cl.addWidget(why)
        conflicts = tw.conflicts_text(twin)
        if conflicts:
            lbl = _label("Conflicts: " + conflicts, card, "Muted")
            lbl.setContentsMargins(26, 0, 0, 0)
            cl.addWidget(lbl)
        if twin.online_only:
            n = twin.online_only
            lbl = _label(
                f"{n} file{'s are' if n != 1 else ' is'} only online in the cloud, so the app doesn't open "
                f"{'them' if n != 1 else 'it'}. {'They stay' if n != 1 else 'It stays'} where {'they are' if n != 1 else 'it is'}.",
                card,
                "Muted",
            )
            lbl.setContentsMargins(26, 0, 0, 0)
            cl.addWidget(lbl)
        heads_up = _label(tw.HEADS_UP, card, "Muted")
        heads_up.setContentsMargins(26, 0, 0, 0)
        cl.addWidget(heads_up)
        self._twin_boxes.append((box, keep, twin))
        return card

    def chosen_twins(self) -> list[tuple[object, str]]:
        """Ticked folders kept twice, each with the full path of the copy to keep."""
        return [(twin, str(keep.currentData())) for box, keep, twin in self._twin_boxes if box.isChecked()]

    def _claude_card(self, parent: QWidget, claude_on: bool) -> QFrame:
        card, cl = self._card(parent)
        unsure = self.result.unsure
        if unsure:
            n = len(unsure)
            title = f"I'm not sure about {n} thing{'s' if n != 1 else ''}, so I left {'them' if n != 1 else 'it'} alone"
        else:
            title = "Want a second look at your own folders?"
        cl.addWidget(_label(title, card, "CardTitle"))
        for f in unsure[:_MAX_UNSURE]:
            cl.addWidget(_label(f"•  {f.title}", card, "Muted"))
        if len(unsure) > _MAX_UNSURE:
            cl.addWidget(_label(f"and {len(unsure) - _MAX_UNSURE} more", card, "Muted"))
        cl.addWidget(
            _label(
                "Claude can look at what your files are and suggest changes, even deep inside your own folders. "
                "It sees folder and file names, not what is inside them. Every change comes back here for you "
                "to approve, with Undo.",
                card,
                "Muted",
            )
        )
        row = QHBoxLayout()
        row.addStretch(1)
        if claude_on:
            self.claude_btn = _quiet_button(
                "Ask Claude", "Open the Claude app with a request about your folders, ready for you to send", card
            )
        else:
            self.claude_btn = _quiet_button(
                "Turn on the Claude connection", "Open Settings › Claude connection to turn it on", card
            )
        self.claude_btn.clicked.connect(self._on_claude)
        row.addWidget(self.claude_btn)
        cl.addLayout(row)
        return card

    def _on_claude(self) -> None:
        self.ask_claude.emit()
        self.reject()

    def chosen(self) -> list[ck.Finding]:
        return [f for box, f in self._boxes if box.isChecked()]

    def _sync(self) -> None:
        picked = self.chosen()
        n = len(picked) + len(self.chosen_twins())
        self.apply_btn.setEnabled(n > 0)
        self.apply_btn.setText(f"Apply {n} change{'s' if n != 1 else ''}" if n else "Apply")
        if not self._boxes and not self._twin_boxes:
            self.foot_note.setText("")
        elif any(f.kind == ck.DONE for f in picked):
            self.foot_note.setText("One Undo puts the files back. A project put in Done has its own Undo.")
        else:
            self.foot_note.setText("One Undo puts it all back. Files are never deleted or replaced.")
