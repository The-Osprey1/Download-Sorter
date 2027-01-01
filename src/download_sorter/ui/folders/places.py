"""Other places on the Folders screen: the sidebar list, a place's page, Add a place, and Ready to move on.

A place is a folder outside Downloads that the person picked, which already
exists. Nothing here moves a file by itself: Add a place only saves a setting, and
"Ready to move on" lists files and moves the ticked ones when the person presses
Move (one batch, one Undo). All disk reads run off the GUI thread.
"""

from __future__ import annotations

from collections.abc import Callable
import copy
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QRadioButton,
    QSpinBox,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)
import shiboken6

from download_sorter import other_places as op
from download_sorter.config import Config
from download_sorter.pipeline import TYPE_BUCKETS
from download_sorter.ui.folders.folders_tab import _STYLE, _card, _quiet_button
from download_sorter.ui.motion import make_vector_icon
from download_sorter.ui.workers import run_async

if TYPE_CHECKING:
    from download_sorter.ui.folders.folders_tab import FoldersTab

PLACE_BLUE = "#5AC8FA"

# What goes there: the choices in Add a place.
WHAT_KINDS = "kinds"
WHAT_FOLDER = "folder"
WHAT_WORDS = "words"
WHAT_SITES = "sites"


def _label(text: str, parent: QWidget, obj: str = "", *, wrap: bool = True) -> QLabel:
    lbl = QLabel(text, parent)
    if obj:
        lbl.setObjectName(obj)
    lbl.setWordWrap(wrap)
    lbl.setTextFormat(Qt.TextFormat.PlainText)
    return lbl


def _split_words(text: str) -> list[str]:
    return [w.strip() for w in str(text or "").replace(";", ",").split(",") if w.strip()]


# ---------------------------------------------------------------------------
# Sidebar section
# ---------------------------------------------------------------------------
class PlacesSection(QFrame):
    """"Other places" under the Downloads folders: one row per place, Ready to move on, and Add."""

    place_clicked = Signal(str)
    add_clicked = Signal()
    ready_clicked = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Section")
        self._rows: list[QPushButton] = []
        self._selected = ""
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 4, 0, 0)
        lay.setSpacing(2)
        self.head = _label("Other places", self, "SideEyebrow", wrap=False)
        self.head.setToolTip("Folders outside Downloads that some files are sent to")
        lay.addWidget(self.head)
        self.rows_box = QVBoxLayout()
        self.rows_box.setSpacing(1)
        lay.addLayout(self.rows_box)
        self.btn_ready = _quiet_button("", "Files that have been in Downloads long enough to move on to their place", self, "LinkButton")
        self.btn_ready.setAccessibleName("Ready to move on")
        self.btn_ready.clicked.connect(self.ready_clicked.emit)
        self.btn_ready.hide()
        lay.addWidget(self.btn_ready, 0, Qt.AlignmentFlag.AlignLeft)
        self.btn_add = _quiet_button(
            "+ Add a place outside Downloads…",
            "Pick a folder that already exists, like one on another drive or in OneDrive, and choose which files go there",
            self,
            "SideTool",
        )
        self.btn_add.clicked.connect(self.add_clicked.emit)
        lay.addWidget(self.btn_add, 0, Qt.AlignmentFlag.AlignLeft)

    def load(self, places: list[op.OtherPlace], *, selected: str = "") -> None:
        for btn in self._rows:
            btn.hide()
            btn.setParent(None)
            btn.deleteLater()
        self._rows = []
        self._selected = selected
        for place in places:
            reach = op.is_reachable(place)
            where = op.where_text(place.path)
            text = f"{place.name}   ·   {where}" if reach else f"{place.name}   ·   can't be reached"
            btn = QPushButton(text, self)
            btn.setObjectName("SideRow")
            btn.setCheckable(True)
            btn.setChecked(place.path == selected)
            btn.setIcon(make_vector_icon("folder", PLACE_BLUE if reach else "#636366", 16))
            btn.setToolTip(f"{place.path}\n{op.place_sentence(place)}")
            btn.setAccessibleName(f"Other place {place.name}")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _c=False, p=place.path: self.place_clicked.emit(p))
            self.rows_box.addWidget(btn)
            self._rows.append(btn)
        self.head.setVisible(True)

    def set_selected(self, path: str) -> None:
        self._selected = path
        for btn in self._rows:
            if shiboken6.isValid(btn):
                btn.setChecked(path != "" and btn.toolTip().split("\n", 1)[0] == path)

    def set_ready(self, count: int) -> None:
        if count > 0:
            self.btn_ready.setText(f"{count} file{'s' if count != 1 else ''} ready to move on")
            self.btn_ready.setAccessibleName(self.btn_ready.text())
            self.btn_ready.show()
        else:
            self.btn_ready.hide()


# ---------------------------------------------------------------------------
# A place's page
# ---------------------------------------------------------------------------
class PlacePage(QWidget):
    """One place: where it is, what goes there and when, whether it can be reached, what was sent lately."""

    def __init__(self, tab: FoldersTab) -> None:
        super().__init__(tab)
        self.tab = tab
        self.path = ""
        lay = QVBoxLayout(self)
        lay.setContentsMargins(28, 22, 28, 22)
        lay.setSpacing(14)
        head = QHBoxLayout()
        head.setSpacing(14)
        icon = QLabel(self)
        icon.setPixmap(make_vector_icon("folder", PLACE_BLUE, 44).pixmap(44, 44))
        icon.setFixedSize(48, 48)
        head.addWidget(icon, 0, Qt.AlignmentFlag.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(2)
        self.title = _label("", self, "UnlistedTitle", wrap=False)
        col.addWidget(self.title)
        self.crumb = _label("", self, "Breadcrumb")
        col.addWidget(self.crumb)
        head.addLayout(col, 1)
        lay.addLayout(head)

        card, cl = _card(self)
        self.sentence = QLabel("", card)
        self.sentence.setObjectName("Sentence")
        self.sentence.setWordWrap(True)
        self.sentence.setTextFormat(Qt.TextFormat.RichText)
        self.sentence.setTextInteractionFlags(Qt.TextInteractionFlag.LinksAccessibleByMouse | Qt.TextInteractionFlag.LinksAccessibleByKeyboard)
        self.sentence.linkActivated.connect(self._on_link)
        cl.addWidget(self.sentence)
        cl.addWidget(_label("Click a blue phrase to change it.", card, "Muted"))
        lay.addWidget(card)

        self.status = _label("", self, "Muted")
        lay.addWidget(self.status)

        self.recent_head = _label("SENT HERE LATELY", self, "SideEyebrow", wrap=False)
        lay.addWidget(self.recent_head)
        self.recent = QListWidget(self)
        self.recent.setObjectName("PageList")
        self.recent.setAccessibleName("Files sent here lately")
        self.recent.setMaximumHeight(200)
        lay.addWidget(self.recent)
        self.recent_empty = _label("Nothing sent here yet.", self, "Muted")
        lay.addWidget(self.recent_empty)

        row = QHBoxLayout()
        self.btn_open = _quiet_button("Open in Explorer", "Open this folder", self)
        self.btn_open.clicked.connect(self._open)
        row.addWidget(self.btn_open)
        self.btn_change = _quiet_button("Change…", "Change which files go here and when", self)
        self.btn_change.clicked.connect(lambda: self.tab.edit_place(self.path))
        row.addWidget(self.btn_change)
        self.btn_stop = _quiet_button(
            "Stop sending files here", "Take this place off the list. The folder and its files are not touched.", self
        )
        self.btn_stop.clicked.connect(lambda: self.tab.remove_place(self.path))
        row.addWidget(self.btn_stop)
        row.addStretch(1)
        lay.addLayout(row)
        lay.addWidget(_label("Stopping never touches the folder or its files.", self, "Muted"))
        lay.addStretch(1)

    def show_place(self, place: op.OtherPlace, days: int) -> None:
        self.path = place.path
        self.title.setText(place.name)
        self.crumb.setText(op.crumb_text(place.path))
        what = op.what_text(place)
        when = op.when_text(place, days)
        link = "color:#0A84FF; text-decoration: underline;"
        self.sentence.setText(
            f'<a href="what" style="{link}">{_esc(what)}</a> go here <a href="when" style="{link}">{_esc(when)}</a>, '
            f'<a href="what" style="{link}">{_esc(op.layout_text(place.layout))}</a>.'
        )
        if op.is_reachable(place):
            self.status.setText(
                f"{op.where_text(place.path)} can be reached. If it can't (offline, drive unplugged), "
                "files wait in Downloads and are ready to move on once it's back."
            )
        else:
            self.status.setText(
                "This folder can't be reached right now. Files for it wait in Downloads until it's back. "
                "Nothing is made in its place."
            )
        cloud = op.onedrive_note(place.path, op.onedrive_running())
        if cloud:
            self.status.setText(self.status.text() + " " + cloud)
        if place.when == op.WHEN_LATER and not self.tab.config().inbox_enabled:
            self.status.setText(self.status.text() + " Downloads as an inbox is off in Settings › Sorting, so nothing is offered yet.")
        self.recent.clear()
        self.recent_empty.hide()
        svc = self.tab.service
        path = place.path

        def _work() -> list[dict[str, Any]]:
            return svc.place_history(place)

        def _done(rows: list[dict[str, Any]]) -> None:
            if not shiboken6.isValid(self) or self.path != path:
                return
            self.recent.clear()
            for r in rows:
                it = QListWidgetItem(f"{r.get('filename', '')}    ·    {str(r.get('moved_at', ''))[:16].replace('T', ' ')}")
                it.setToolTip(str(r.get("dest_path", "")))
                self.recent.addItem(it)
            self.recent.setVisible(bool(rows))
            self.recent_empty.setVisible(not rows)

        run_async(_work, _done, parent=self)

    def _on_link(self, which: str) -> None:
        if which == "when":
            self.tab.toggle_place_when(self.path)
        else:
            self.tab.edit_place(self.path)

    def _open(self) -> None:
        if self.path and Path(self.path).is_dir():
            QDesktopServices.openUrl(QUrl.fromLocalFile(self.path))
        else:
            self.tab.notice.emit("That folder can't be reached right now.", None)


def _esc(text: str) -> str:
    import html

    return html.escape(text, quote=True)


def preview_line(res: dict[str, Any], place: op.OtherPlace, days: int) -> str:
    """The count line in Add a place: how many files match, how many would be listed now, and overlaps."""
    total = int(res.get("total", 0))
    ready = int(res.get("ready", 0))
    if total == 0:
        line = "No files in Downloads match yet."
    elif place.when == op.WHEN_NOW:
        line = f"{total} file{'s' if total != 1 else ''} in Downloads match, ready to review now."
    else:
        line = (
            f"{total} file{'s' if total != 1 else ''} in Downloads match. {ready} of them "
            f"{'haven’t' if ready != 1 else 'hasn’t'} been used for {days}+ days and would be listed to review."
        )
    elsewhere = dict(res.get("elsewhere", {}))
    if elsewhere:
        bits = ", ".join(f"{n} to “{name}”" for name, n in elsewhere.items())
        line += f" {sum(elsewhere.values())} more match another place more closely and go there instead ({bits})."
    return line


# ---------------------------------------------------------------------------
# Add a place
# ---------------------------------------------------------------------------
class AddPlaceSheet(QDialog):
    """Pick an existing folder, say what goes there and when. Nothing moves when it's added."""

    def __init__(
        self,
        cfg: Config,
        downloads: Path,
        top_folders: list[str],
        *,
        place: op.OtherPlace | None = None,
        pick_folder: Callable[[], str] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.cfg = cfg
        self.downloads = Path(downloads)
        self.editing = place
        self._pick_folder = pick_folder
        self._count_token = 0
        self.setWindowTitle("Change a place" if place else "Add a place outside Downloads")
        self.setObjectName("AddPlaceSheet")
        self.setStyleSheet(_STYLE)
        self.resize(560, 520)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 18)
        lay.setSpacing(10)
        head = _label("Change a place" if place else "Add a place outside Downloads", self, wrap=False)
        head.setStyleSheet("font-size: 20px; font-weight: 700;")
        lay.addWidget(head)

        lay.addWidget(_label("Folder", self, "SectionLabel", wrap=False))
        frow = QHBoxLayout()
        self.folder = QLineEdit(self)
        self.folder.setPlaceholderText("Pick a folder that already exists")
        self.folder.setAccessibleName("Folder for this place")
        self.folder.setReadOnly(place is not None)
        self.folder.textChanged.connect(self._sync)
        frow.addWidget(self.folder, 1)
        self.btn_choose = _quiet_button("Choose…", "Pick a folder that already exists", self)
        self.btn_choose.clicked.connect(self._choose)
        self.btn_choose.setVisible(place is None)
        frow.addWidget(self.btn_choose)
        lay.addLayout(frow)
        self.folder_note = _label(
            "Download Sorter never makes this folder for you. Windows, program folders and Downloads itself can't be picked.",
            self,
            "Muted",
        )
        lay.addWidget(self.folder_note)

        lay.addWidget(_label("What goes there", self, "SectionLabel", wrap=False))
        wrow = QHBoxLayout()
        self.what = QComboBox(self)
        self.what.setAccessibleName("What goes there")
        self.what.addItem("Kinds of files", WHAT_KINDS)
        self.what.addItem("Everything in a Downloads folder", WHAT_FOLDER)
        self.what.addItem("Files with a word in the name", WHAT_WORDS)
        self.what.addItem("Files from a website", WHAT_SITES)
        self.what.currentIndexChanged.connect(lambda _i: self._sync_what())
        wrow.addWidget(self.what)
        self.kinds = QComboBox(self)
        self.kinds.setAccessibleName("Kind of file")
        for b in TYPE_BUCKETS:
            self.kinds.addItem(f"{b.name} ({', '.join(e.lstrip('.').upper() for e in b.extensions[:4])}…)", list(b.extensions))
        self.kinds.currentIndexChanged.connect(lambda _i: self._sync())
        wrow.addWidget(self.kinds, 1)
        self.from_folder = QComboBox(self)
        self.from_folder.setAccessibleName("Downloads folder")
        for f in top_folders:
            self.from_folder.addItem(f.replace("\\", " › "), f)
        self.from_folder.currentIndexChanged.connect(lambda _i: self._sync())
        wrow.addWidget(self.from_folder, 1)
        self.words = QLineEdit(self)
        self.words.setPlaceholderText("receipt, invoice")
        self.words.setAccessibleName("Words in the file name")
        self.words.textChanged.connect(self._sync)
        wrow.addWidget(self.words, 1)
        self.sites = QLineEdit(self)
        self.sites.setPlaceholderText("printables.com, makerworld.com")
        self.sites.setAccessibleName("Websites")
        self.sites.textChanged.connect(self._sync)
        wrow.addWidget(self.sites, 1)
        lay.addLayout(wrow)
        self.site_note = _label(
            "Works for new downloads from Chrome, Edge and Firefox, which remember the website a file came from. "
            "Older files and files copied in from elsewhere don't carry it.",
            self,
            "Muted",
        )
        lay.addWidget(self.site_note)

        lay.addWidget(_label("When", self, "SectionLabel", wrap=False))
        self.when_group = QButtonGroup(self)
        self.now = QRadioButton("Right away", self)
        self.now.setToolTip("New downloads go straight there")
        self.later = QRadioButton(f"Once unused for {cfg.inbox_days} days in Downloads", self)
        self.later.setToolTip(
            "Keep using them in Downloads first. Once a file hasn't been opened or changed for this long, "
            "you're asked to move it on"
        )
        self.when_group.addButton(self.now)
        self.when_group.addButton(self.later)
        self.now.setChecked(True)
        self.now.toggled.connect(lambda _on: self._sync())
        wh = QHBoxLayout()
        wh.addWidget(self.now)
        wh.addWidget(self.later)
        wh.addStretch(1)
        lay.addLayout(wh)

        lay.addWidget(_label("Put files", self, "SectionLabel", wrap=False))
        self.layout_box = QComboBox(self)
        self.layout_box.setAccessibleName("How files are laid out in this place")
        self.layout_box.setToolTip("So the place doesn't become one long pile of files")
        self.layout_box.addItem("In the folder they were in (3D Models › STEP goes to STEP)", op.LAYOUT_KEEP)
        self.layout_box.addItem("Straight into the folder", op.LAYOUT_FLAT)
        self.layout_box.addItem("In a folder for each month (2026-12)", op.LAYOUT_MONTH)
        self.layout_box.currentIndexChanged.connect(lambda _i: self._sync())
        self._layout_touched = place is not None
        self.layout_box.activated.connect(lambda _i: setattr(self, "_layout_touched", True))
        lay.addWidget(self.layout_box, 0, Qt.AlignmentFlag.AlignLeft)
        self.cloud_note = _label("", self, "Muted")
        self.cloud_note.hide()
        lay.addWidget(self.cloud_note)

        self.preview = QFrame(self)
        self.preview.setObjectName("HintNote")
        pl = QVBoxLayout(self.preview)
        pl.setContentsMargins(12, 10, 12, 10)
        self.preview_title = _label("", self.preview, "CardTitle")
        pl.addWidget(self.preview_title)
        self.preview_text = _label("", self.preview, "Muted")
        pl.addWidget(self.preview_text)
        lay.addWidget(self.preview)
        self.error = _label("", self, "NameProblem")
        self.error.hide()
        lay.addWidget(self.error)
        lay.addStretch(1)

        foot = QHBoxLayout()
        foot.addStretch(1)
        self.btn_cancel = _quiet_button("Cancel", "Close without adding a place", self)
        self.btn_cancel.clicked.connect(self.reject)
        foot.addWidget(self.btn_cancel)
        self.btn_ok = _quiet_button("Save" if place else "Add place", "Save this place. Nothing moves now.", self, "Primary")
        self.btn_ok.clicked.connect(self.accept)
        foot.addWidget(self.btn_ok)
        lay.addLayout(foot)

        if place is not None:
            self._fill(place)
        self._sync_what()

    def _fill(self, place: op.OtherPlace) -> None:
        self.folder.setText(place.path)
        if place.from_folder:
            self.what.setCurrentIndex(self.what.findData(WHAT_FOLDER))
            i = self.from_folder.findData(place.from_folder)
            if i < 0:
                self.from_folder.addItem(place.from_folder.replace("\\", " › "), place.from_folder)
                i = self.from_folder.count() - 1
            self.from_folder.setCurrentIndex(i)
        elif place.keywords:
            self.what.setCurrentIndex(self.what.findData(WHAT_WORDS))
            self.words.setText(", ".join(place.keywords))
        elif place.domains:
            self.what.setCurrentIndex(self.what.findData(WHAT_SITES))
            self.sites.setText(", ".join(place.domains))
        else:
            self.what.setCurrentIndex(self.what.findData(WHAT_KINDS))
            for i in range(self.kinds.count()):
                if set(self.kinds.itemData(i) or []) == set(place.extensions):
                    self.kinds.setCurrentIndex(i)
                    break
            else:
                self.kinds.addItem(", ".join(e.lstrip(".").upper() for e in place.extensions), list(place.extensions))
                self.kinds.setCurrentIndex(self.kinds.count() - 1)
        (self.later if place.when == op.WHEN_LATER else self.now).setChecked(True)
        self.layout_box.setCurrentIndex(max(0, self.layout_box.findData(place.layout)))

    def _choose(self) -> None:
        if self._pick_folder is not None:
            path = self._pick_folder()
        else:
            path = QFileDialog.getExistingDirectory(self, "Pick a folder that already exists", str(Path.home()))
        if path:
            self.folder.setText(str(Path(path)))

    def _sync_what(self) -> None:
        kind = self.what.currentData()
        self.kinds.setVisible(kind == WHAT_KINDS)
        self.from_folder.setVisible(kind == WHAT_FOLDER)
        self.words.setVisible(kind == WHAT_WORDS)
        self.sites.setVisible(kind == WHAT_SITES)
        self.site_note.setVisible(kind == WHAT_SITES)
        if not self._layout_touched:
            flat = kind in (WHAT_WORDS, WHAT_SITES)
            self.layout_box.setCurrentIndex(self.layout_box.findData(op.LAYOUT_FLAT if flat else op.LAYOUT_KEEP))
        self._sync()

    def place(self) -> op.OtherPlace:
        kind = self.what.currentData()
        base = self.editing
        return op.OtherPlace(
            path=self.folder.text().strip(),
            name=base.name if base is not None else "",
            extensions=list(self.kinds.currentData() or []) if kind == WHAT_KINDS else [],
            from_folder=str(self.from_folder.currentData() or "") if kind == WHAT_FOLDER else "",
            keywords=_split_words(self.words.text()) if kind == WHAT_WORDS else [],
            domains=_split_words(self.sites.text()) if kind == WHAT_SITES else [],
            when=op.WHEN_LATER if self.later.isChecked() else op.WHEN_NOW,
            enabled=base.enabled if base is not None else True,
            layout=str(self.layout_box.currentData() or op.LAYOUT_KEEP),
        )

    def problem(self) -> str:
        place = self.place()
        others = [p.path for p in self.cfg.other_places if self.editing is None or p.path != self.editing.path]
        why = op.check_place_folder(place.path, self.downloads, others=others)
        if why:
            return why
        if not place.has_cues:
            return "Say which files go there."
        return ""

    def _sync(self) -> None:
        why = self.problem() if self.folder.text().strip() else ""
        self.error.setText(why)
        self.error.setVisible(bool(why))
        self.btn_ok.setEnabled(bool(self.folder.text().strip()) and not self.problem())
        self._update_preview()

    def _update_preview(self) -> None:
        place = self.place()
        days = self.cfg.inbox_days
        note = op.onedrive_note(place.path, op.onedrive_running()) if place.path else ""
        self.cloud_note.setText(note)
        self.cloud_note.setVisible(bool(note))
        if place.when == op.WHEN_LATER:
            later_note = f"New files stay in Downloads, and once one hasn't been used for {days} days you're asked to move it on."
            if not self.cfg.inbox_enabled:
                later_note += " This turns on Downloads as an inbox."
        else:
            later_note = "New downloads go straight there from now on."
        self.preview_text.setText(
            f"Nothing moves when you press {'Save' if self.editing else 'Add place'}. Matching files already in "
            f"Downloads are listed first, and one Undo puts them all back. {later_note}"
        )
        if not place.has_cues or not place.path or self.problem():
            self.preview_title.setText("Pick a folder and say which files go there")
            return
        self._count_token += 1
        token = self._count_token
        cfg = copy.deepcopy(self.cfg)
        downloads = self.downloads

        def _work() -> dict[str, Any]:
            from download_sorter.router import read_zone_url

            return op.preview_counts(cfg, place, downloads, read_url=read_zone_url)

        def _done(res: dict[str, Any]) -> None:
            if not shiboken6.isValid(self) or token != self._count_token:
                return
            self.preview_title.setText(preview_line(res, place, days))

        self.preview_title.setText("Counting files in Downloads…")
        run_async(_work, _done, parent=self)

    def accept(self) -> None:
        if self.problem():
            self._sync()
            return
        super().accept()


# ---------------------------------------------------------------------------
# Ready to move on
# ---------------------------------------------------------------------------
class ReadyDialog(QDialog):
    """Files ready to move on, grouped by place. Every file has its own tick. Nothing moves until Move."""

    def __init__(self, cfg: Config, items: list[op.ReadyItem], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.cfg = cfg
        self.items = list(items)
        self.setWindowTitle("Ready to move on")
        self.setObjectName("ReadySheet")
        self.setStyleSheet(_STYLE)
        self.resize(680, 580)
        self.not_now = False
        groups = op.group_ready(cfg, items)
        n = sum(len(g) for _p, g in groups)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 18, 22, 16)
        lay.setSpacing(10)
        title = f"{n} file{'s are' if n != 1 else ' is'} ready to move on" if n else "Nothing is ready to move on"
        head = _label(title, self, wrap=False)
        head.setStyleSheet("font-size: 20px; font-weight: 700;")
        lay.addWidget(head)
        lay.addWidget(
            _label(
                "Each has a place outside Downloads. Untick any file you still want in Downloads. "
                "Moving to another drive copies first and checks the copy, so a file is never left half-moved.",
                self,
                "Muted",
            )
        )
        self.tree = QTreeWidget(self)
        self.tree.setObjectName("PageList")
        self.tree.setHeaderHidden(True)
        self.tree.setColumnCount(2)
        self.tree.setAccessibleName("Files ready to move on")
        self.tree.setRootIsDecorated(True)
        self._files: list[tuple[QTreeWidgetItem, op.ReadyItem]] = []
        for place, got in groups:
            size = op.size_text(sum(i.size for i in got))
            top = QTreeWidgetItem([f"{place.name}   ·   {len(got)} file{'s' if len(got) != 1 else ''}, {size}", ""])
            top.setToolTip(0, f"{place.path}\n{op.layout_text(place.layout).capitalize()}")
            top.setFlags(top.flags() | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsAutoTristate)
            top.setCheckState(0, Qt.CheckState.Checked)
            self.tree.addTopLevelItem(top)
            for it in got:
                where = it.rel_folder.replace("\\", " › ") or "Downloads"
                row = QTreeWidgetItem([Path(it.src).name, f"{where}  ·  {op.size_text(it.size)}  ·  {it.age_days} days"])
                row.setToolTip(0, it.src)
                row.setFlags(row.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                row.setCheckState(0, Qt.CheckState.Checked)
                top.addChild(row)
                self._files.append((row, it))
            top.setExpanded(len(groups) == 1 and len(got) <= 12)
        self.tree.resizeColumnToContents(0)
        # One click on a group changes every file in it: count once, when all of them have changed.
        self._recount = QTimer(self)
        self._recount.setSingleShot(True)
        self._recount.setInterval(0)
        self._recount.timeout.connect(self._sync)
        self.tree.itemChanged.connect(lambda *_a: self._recount.start())
        lay.addWidget(self.tree, 1)
        self.keep_box = QCheckBox("Keep the files I untick in Downloads, and don't ask about them again", self)
        self.keep_box.setToolTip("Otherwise they're offered again next time")
        lay.addWidget(self.keep_box)
        foot = QHBoxLayout()
        foot.addWidget(_label(f"Not now asks again in {op.SNOOZE_DAYS} days, or sooner when more files are ready. Nothing is deleted.", self, "Muted"), 1)
        self.btn_cancel = _quiet_button("Not now", f"Close and ask again in {op.SNOOZE_DAYS} days", self)
        self.btn_cancel.clicked.connect(self._on_not_now)
        foot.addWidget(self.btn_cancel)
        self.btn_move = _quiet_button("Move", "Move the ticked files. One Undo puts them all back.", self, "Primary")
        self.btn_move.clicked.connect(self.accept)
        foot.addWidget(self.btn_move)
        lay.addLayout(foot)
        self._sync()

    def _on_not_now(self) -> None:
        self.not_now = True
        self.reject()

    def chosen(self) -> list[op.ReadyItem]:
        return [it for row, it in self._files if row.checkState(0) == Qt.CheckState.Checked]

    def unticked(self) -> list[op.ReadyItem]:
        return [it for row, it in self._files if row.checkState(0) != Qt.CheckState.Checked]

    def keep_unticked(self) -> bool:
        return self.keep_box.isChecked()

    def _sync(self) -> None:
        n = len(self.chosen())
        self.btn_move.setEnabled(n > 0)
        self.btn_move.setText(f"Move {n} file{'s' if n != 1 else ''}" if n else "Move")
        self.keep_box.setEnabled(n < len(self._files))


class InboxDaysSpin(QSpinBox):
    """Days a file stays in Downloads before it is offered a move to its place."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setRange(op.MIN_INBOX_DAYS, op.MAX_INBOX_DAYS)
        self.setSuffix(" days")
        self.setAccessibleName("Days in Downloads before moving on")
        self.setToolTip("How long files stay in Downloads before you're asked to move them to their place")


__all__ = ["AddPlaceSheet", "InboxDaysSpin", "PlacePage", "PlacesSection", "ReadyDialog"]
