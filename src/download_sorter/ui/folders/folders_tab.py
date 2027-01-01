"""The one-screen Folders designer.

Left: a "Where would a file go?" tester, the folder list (drag a folder onto
another to nest it) and the things the app handles for you. Right: the selected
folder, described as one sentence you can click to change. Bottom: the files
still sitting loose in Downloads, with where each would go.

Every edit goes through :mod:`download_sorter.folder_designer`, which refuses
edits that cannot work, so the screen never offers a broken choice. Each change
shows a message with Undo. Moving files on disk is handed to the main window,
which runs it off the GUI thread and records it so it can be undone.
"""

from __future__ import annotations

import copy
import html
import logging
from dataclasses import dataclass, field
import os
import re
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from PySide6.QtCore import QPoint, QRect, QSize, Qt, QTimer, QUrl, Signal
import shiboken6
from PySide6.QtGui import QAction, QColor, QCursor, QDesktopServices, QFont, QFontMetrics, QKeySequence, QPainter, QPalette, QPen, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSplitter,
    QStackedWidget,
    QStyle,
    QStyledItemDelegate,
    QStyleFactory,
    QStyleOptionViewItem,
    QToolButton,
    QTreeWidget,
    QTreeWidgetItem,
    QTreeWidgetItemIterator,
    QVBoxLayout,
    QWidget,
    QWidgetItem,
)

from download_sorter.ui.appearance import c as live_color, qcolor
from download_sorter import adobe_projects, fixes, folder_edits
from download_sorter import folder_designer as fd
from download_sorter.activity import left_behind_sentence
from download_sorter.config import Config
from download_sorter.fs_ops import DUPLICATES_DIR
from download_sorter.other_places import WHEN_NOW, is_reachable
from download_sorter.router import FileCandidate, RouteDecision, candidate_from_path, evaluate, name_has_word
from download_sorter.settings_merge import undone
from download_sorter.sorty_skins import tester_egg
from download_sorter.ui.motion import animations_enabled, crossfade_stacked_widget, fade_in, make_vector_icon
from download_sorter.ui.settings_widgets import MacToggle
from download_sorter.ui.workers import run_async
from download_sorter.ui.folders.tidy_review import TidyReviewDialog, folder_menu

ROLE_PATH = Qt.ItemDataRole.UserRole + 1

ACCENT = "#0A84FF"
AMBER = "#FF9F0A"
MUTED = "#98989D"

PAGE_FOLDER = 0
PAGE_OTHER = 1
PAGE_DUPES = 2
PAGE_WAITING = 3
PAGE_EMPTY = 4
PAGE_PROJECT = 5
PAGE_UNLISTED = 6  # a real folder in Downloads that isn't one of your folders
PAGE_PLACE = 7  # one of the other places: a folder outside Downloads
PAGE_FIRST = 8  # right after the welcome: what happened, and the first download

# Sidebar section headers: type folders, projects, and finished projects.
SECTION_TYPES = "types"
SECTION_PROJECTS = "projects"
SECTION_DONE = "done"

_STYLE = """
QFrame#FoldersSidebar { background: #161618; border-right: 1px solid #2C2C2E; }
QLabel#SideEyebrow { color: #8E8E93; font-size: 11px; font-weight: 600; letter-spacing: 0.4px; }
QLineEdit#TesterField { background: #1C1C1E; border: 1px solid #2C2C2E; border-radius: 8px; padding: 6px 10px; }
QLineEdit#TesterField:focus { border-color: #0A84FF; }
QLabel#TesterResult { color: #98989D; font-size: 12px; padding: 2px 2px; }
QTreeWidget#FolderList { background: transparent; border: none; outline: 0; font-size: 13px; }
QLabel#DropZone { color: #98989D; font-size: 12px; border: 1px dashed #3D3D41; border-radius: 8px; padding: 8px; }
QLabel#DropZone[active="true"] { color: #F5F5F7; border: 2px solid #0A84FF; background: rgba(10,132,255,0.18); }
QLabel#DragBanner { color: #F5F5F7; background: rgba(10,132,255,0.16); border-radius: 8px; padding: 6px 8px; font-size: 12px; }
QTreeWidget#FolderList::item { height: 30px; border-radius: 6px; padding-left: 2px; }
QTreeWidget#FolderList { show-decoration-selected: 0; }
QTreeWidget#FolderList::item:selected, QTreeWidget#FolderList::item:hover { background: transparent; color: #F5F5F7; }
QTreeWidget#FolderList::branch, QTreeWidget#FolderList::branch:selected,
QTreeWidget#FolderList::branch:hover { background: transparent; image: none; border-image: none; }
QPushButton#SideRow { text-align: left; background: transparent; border: none; border-radius: 6px;
    padding: 6px 8px; color: #E5E5EA; }
QPushButton#SideRow:hover { background: #232326; }
QPushButton#SideRow:checked { background: rgba(10,132,255,0.22); }
QLabel#SideRowTitle { color: #E5E5EA; font-size: 13px; font-weight: 600; background: transparent; }
QLabel#SideRowSub { color: #8E8E93; font-size: 11px; background: transparent; }
QLabel#SideBadge { color: #AEAEB2; background: #2C2C2E; border-radius: 8px; padding: 1px 7px; font-size: 11px;
    font-weight: 600; }
QPushButton#SideTool { background: transparent; border: none; border-radius: 6px; padding: 3px 8px;
    color: #0A84FF; font-weight: 600; }
QPushButton#SideTool:hover { background: #232326; }
QLineEdit#FolderTitle { background: transparent; border: 1px solid transparent; border-radius: 8px;
    font-size: 24px; font-weight: 700; padding: 2px 6px; }
QLineEdit#FolderTitle:hover { border-color: #2C2C2E; }
QLineEdit#FolderTitle:focus { border-color: #0A84FF; background: #1C1C1E; }
QLabel#Breadcrumb { color: #8E8E93; font-size: 12px; }
QLabel#KindPill { color: #FFB340; background: rgba(255,159,10,0.14); border-radius: 8px; padding: 1px 8px;
    font-size: 11px; font-weight: 600; }
QLabel#NameProblem { color: #FF453A; font-size: 12px; }
QLabel#UnlistedPill { color: #AEAEB2; background: #2C2C2E; border-radius: 8px; padding: 1px 8px;
    font-size: 11px; font-weight: 600; }
QLabel#UnlistedTitle { font-size: 24px; font-weight: 700; padding: 2px 0px; color: #E5E5EA; }
QLabel#MissingPill { color: #FFB340; background: transparent; border: 1px dashed rgba(255,179,64,0.75);
    border-radius: 8px; padding: 1px 8px; font-size: 11px; font-weight: 600; }
QFrame#MissingBar { background: rgba(255,159,10,0.10); border: 1px solid rgba(255,159,10,0.40); border-radius: 10px; }
QLabel#MissingBarText { color: #E5E5EA; font-size: 12px; background: transparent; }
QLabel#SentenceWord { font-size: 16px; color: #F5F5F7; }
QPushButton#Token { font-size: 15px; font-weight: 600; color: #0A84FF; background: rgba(10,132,255,0.12);
    border: 1px solid rgba(10,132,255,0.35); border-radius: 9px; padding: 4px 10px; }
QPushButton#Token:hover { background: rgba(10,132,255,0.22); }
QPushButton#Token[empty="true"] { color: #98989D; background: #1C1C1E; border: 1px dashed #3D3D41; }
QFrame#Card { background: #1C1C1E; border: 1px solid #2C2C2E; border-radius: 12px; }
QFrame#Section { background: transparent; border: none; }
QLabel#SectionLabel { color: #8E8E93; font-size: 12px; font-weight: 600; }
QLabel#Sentence { font-size: 16px; color: #F5F5F7; }
QPushButton#LinkButton { background: transparent; border: none; color: #0A84FF; padding: 0px 2px;
    font-size: 12px; }
QPushButton#LinkButton:hover { color: #64B5FF; text-decoration: underline; }
QFrame#FileRow { background: transparent; border: none; border-bottom: 1px solid #2C2C2E; }
QLabel#FileGlyph { background: #2C2C2E; color: #AEAEB2; border-radius: 4px; font-size: 9px; font-weight: 700;
    padding: 1px 4px; }
QToolButton#SubTile { background: transparent; border: none; border-radius: 8px; color: #E5E5EA;
    font-size: 12px; padding: 4px; }
QToolButton#SubTile:hover { background: #232326; }
QFrame#ClashNote { background: rgba(255,159,10,0.10); border: 1px solid rgba(255,159,10,0.40); border-radius: 10px; }
QFrame#ConflictCard { background: rgba(255,159,10,0.07); border: 1px solid #FF9F0A; border-radius: 12px; }
QLabel#ConflictTitle { font-size: 18px; font-weight: 700; color: #F5F5F7; }
QFrame#PathRow { background: #232326; border: 1px solid #2C2C2E; border-radius: 8px; }
QLabel#PathLabel { font-weight: 600; color: #F5F5F7; }
QFrame#HintNote { background: rgba(10,132,255,0.10); border: 1px solid rgba(10,132,255,0.40); border-radius: 10px; }
QLabel#CardTitle { font-size: 13px; font-weight: 600; }
QLabel#Muted { color: #98989D; font-size: 12px; }
QFrame#Tile { background: #232326; border: 1px solid #2C2C2E; border-radius: 10px; }
QLabel#TileName { font-size: 12px; }
QPushButton#Primary { background: #0A84FF; color: white; border: none; border-radius: 8px; padding: 6px 14px;
    font-weight: 600; }
QPushButton#Primary:hover { background: #3395FF; }
QPushButton#Primary:disabled { background: #2C2C2E; color: #636366; }
QPushButton#Quiet { background: #232326; border: 1px solid #2C2C2E; border-radius: 8px; padding: 5px 12px; }
QPushButton#Quiet:hover { background: #2C2C2E; }
QPushButton#Danger { background: transparent; color: #FF453A; border: 1px solid rgba(255,69,58,0.45);
    border-radius: 8px; padding: 5px 12px; }
QPushButton#Danger:hover { background: rgba(255,69,58,0.12); }
QPushButton#Disclosure { background: transparent; border: none; text-align: left; color: #98989D;
    font-weight: 600; padding: 4px 0; }
QFrame#Tray { background: #161618; border-top: 1px solid #2C2C2E; }
QListWidget#TrayList, QListWidget#PageList { background: transparent; border: none; outline: 0; }
QListWidget#TrayList::item, QListWidget#PageList::item { padding: 5px 4px; border-radius: 6px; }
QListWidget#TrayList::item:hover, QListWidget#PageList::item:hover { background: #232326; }
QListWidget#TrayList::item:selected, QListWidget#PageList::item:selected { background: rgba(10,132,255,0.22); }
"""


def op_snooze_days() -> int:
    from download_sorter.other_places import SNOOZE_DAYS

    return SNOOZE_DAYS


# ---------------------------------------------------------------------------
# Small building blocks
# ---------------------------------------------------------------------------
class FlowLayout(QLayout):
    """Lays out widgets left to right and wraps them onto new lines, like words."""

    def __init__(self, parent: QWidget | None = None, spacing: int = 8) -> None:
        super().__init__(parent)
        self._items: list[QWidgetItem] = []
        self._spacing = spacing
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item) -> None:  # noqa: N802, ANN001
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int):  # noqa: N802, ANN201
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int):  # noqa: N802, ANN201
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self) -> Qt.Orientation:  # noqa: N802
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:  # noqa: N802
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        return self._do_layout(QRect(0, 0, width, 0), test_only=True)

    def setGeometry(self, rect: QRect) -> None:  # noqa: N802
        super().setGeometry(rect)
        self._do_layout(rect, test_only=False)

    def sizeHint(self) -> QSize:  # noqa: N802
        return self.minimumSize()

    def minimumSize(self) -> QSize:  # noqa: N802
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        return size

    def _do_layout(self, rect: QRect, *, test_only: bool) -> int:
        x, y, line_h = rect.x(), rect.y(), 0
        for item in self._items:
            wid = item.widget()
            if wid is not None and wid.isHidden():
                continue
            hint = item.sizeHint()
            if x + hint.width() > rect.right() + 1 and line_h > 0:
                x = rect.x()
                y += line_h + self._spacing
                line_h = 0
            if not test_only:
                # Centre shorter items (words) on the line of taller ones (tokens).
                item.setGeometry(QRect(QPoint(x, y), hint))
            x += hint.width() + self._spacing
            line_h = max(line_h, hint.height())
        return y + line_h - rect.y()


def _clear_layout(layout: QLayout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        if item is None:
            break
        w = item.widget()
        if w is not None:
            w.hide()
            w.setParent(None)
            w.deleteLater()
        elif item.layout() is not None:
            _clear_layout(item.layout())


def _elide(text: str, limit: int = 30) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _empty_state(title: str, body: str) -> str:
    """A friendly empty state: a short headline, then one plain sentence under it."""
    from html import escape

    return (
        f'<div style="font-size:15px;font-weight:600;color:{live_color("#F5F5F7")}">{escape(title)}</div>'
        f'<div style="margin-top:4px;color:{live_color("#8E8E93")}">{escape(body)}</div>'
    )


def _tick_lines(lines: list[tuple[bool, str]]) -> str:
    """Reasons as rich text, each with a green tick or a grey cross in front."""
    from html import escape

    out = []
    for ok, text in lines:
        if not text:
            continue
        mark = (
            f'<span style="color:{live_color("#30D158")};font-weight:700">✓</span>'
            if ok
            else f'<span style="color:{live_color("#8E8E93")};font-weight:700">✕</span>'
        )
        out.append(f"{mark}&nbsp;&nbsp;{escape(text)}")
    return "<br>".join(out)


def _type_phrase(name: str) -> str:
    """'Documents' reads as 'documents'; '3D & CAD' reads as '3D & CAD files'."""
    if name.endswith("s") and name[:1].isupper() and " " not in name:
        return name.lower()
    return f"{name} files"


def _and_join(parts: list[str], word: str = "and") -> str:
    if len(parts) <= 1:
        return "".join(parts)
    return ", ".join(parts[:-1]) + f" {word} " + parts[-1]


def _folder_sentence(cues: fd.FolderCues, *, has_extra: bool = False) -> str:
    """What goes in a folder as one plain sentence, ending in a Change link (rich text)."""
    from html import escape

    link = live_color("#0A84FF")
    grey = live_color("#8E8E93")
    if cues.is_empty:
        lead = "Nothing else is sorted here." if has_extra else "Only files you put here yourself."
        return (
            f"{escape(lead)} <a href=\"start\" style=\"color:{link};text-decoration:none\">"
            "Sort files here automatically…</a>"
        )
    names, extra = fd.type_names_for(cues.extensions)
    if names:
        what = _and_join([_type_phrase(n) for n in names])
    elif extra:
        what = _and_join(extra[:3]) + " files"
    else:
        what = "files"
    text = f"Gets {escape(what)}"
    if cues.extensions:
        shown = cues.extensions[:3]
        rest = len(cues.extensions) - len(shown)
        examples = ", ".join(shown) + (f" and {rest} more" if rest else "")
        if names:
            text += f' <span style="color:{grey}">({escape(examples)})</span>'
    if cues.keywords:
        text += " named " + escape(" or ".join(f"“{k}”" for k in cues.keywords[:4])) + ("…" if len(cues.keywords) > 4 else "")
    if cues.domains:
        text += " from " + escape(" or ".join(cues.domains[:3])) + ("…" if len(cues.domains) > 3 else "")
    return f'{text}. <a href="change" style="color:{link};text-decoration:none">Change</a>'


def _folder_summary(inside: int, waiting: int, missing: bool, below: int = 0) -> str:
    """The line under a folder's name: '86 files inside · 3 waiting in Downloads'.

    ``below`` counts the files in the folders inside it, so a type folder whose
    files all went into its PDF and Word folders is not called empty.
    """
    parts = []
    if missing:
        parts.append("Not in Downloads yet")
    elif inside:
        parts.append(f"{inside} file{'s' if inside != 1 else ''} inside")
        if below:
            parts.append(f"{below} more in folders inside")
    elif below:
        parts.append(f"{below} file{'s' if below != 1 else ''} in folders inside")
    else:
        parts.append("Empty for now")
    if waiting:
        parts.append(f"{waiting} waiting in Downloads")
    return "  ·  ".join(parts)


def _crumb(path: str) -> str:
    parts = [p for p in fd.norm_path(path).split("\\") if p]
    return " › ".join(["Downloads", *parts])


def _quiet_button(text: str, tip: str, parent: QWidget, obj: str = "Quiet") -> QPushButton:
    btn = QPushButton(text, parent)
    btn.setObjectName(obj)
    btn.setToolTip(tip)
    btn.setAccessibleName(text or tip)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    return btn


def _missing_pill(parent: QWidget) -> QLabel:
    """The "Not made yet" badge beside a folder's name while it isn't in Downloads."""
    pill = QLabel("Not made yet", parent)
    pill.setObjectName("MissingPill")
    pill.setToolTip(MISSING_TIP)
    pill.hide()
    return pill


def _card(parent: QWidget, obj: str = "Card") -> tuple[QFrame, QVBoxLayout]:
    frame = QFrame(parent)
    frame.setObjectName(obj)
    lay = QVBoxLayout(frame)
    if obj == "Section":
        # Folder pages have no boxes: a section is a small grey label and its content.
        lay.setContentsMargins(0, 6, 0, 0)
    else:
        lay.setContentsMargins(14, 12, 14, 12)
    lay.setSpacing(8)
    return frame, lay


_TYPE_GLYPH = {
    ".pdf": "PDF", ".doc": "DOC", ".docx": "DOC", ".xls": "XLS", ".xlsx": "XLS", ".csv": "CSV",
    ".png": "IMG", ".jpg": "IMG", ".jpeg": "IMG", ".gif": "GIF", ".webp": "IMG", ".heic": "IMG",
    ".zip": "ZIP", ".7z": "ZIP", ".rar": "ZIP", ".exe": "APP", ".msi": "APP",
    ".mp4": "VID", ".mov": "VID", ".mp3": "AUD", ".wav": "AUD",
    ".stl": "3D", ".3mf": "3D", ".step": "CAD", ".gcode": "3D",
}


class _Tile(QFrame):
    """One file in "Waiting to go here" or "Recently sorted here": a plain list row."""

    def __init__(self, name: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("FileRow")
        self.setFixedHeight(34)
        self.setToolTip(name)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(2, 0, 2, 0)
        lay.setSpacing(10)
        ext = Path(name).suffix.lower()
        badge = QLabel(_TYPE_GLYPH.get(ext, (ext[1:4] or "FILE").upper()), self)
        badge.setObjectName("FileGlyph")
        badge.setFixedWidth(34)
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(badge)
        lbl = QLabel(self)
        lbl.setObjectName("TileName")
        lbl.setText(lbl.fontMetrics().elidedText(name, Qt.TextElideMode.ElideMiddle, 420))
        lay.addWidget(lbl, 1)


def _sub_tile(name: str, tip: str, parent: QWidget, icon: str = "folder", color: str = "#64B5FF") -> QToolButton:
    """A folder inside this one, drawn as a folder icon with its name under it."""
    btn = QToolButton(parent)
    btn.setObjectName("SubTile")
    btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
    btn.setIcon(make_vector_icon(icon, color, 34))
    btn.setIconSize(QSize(34, 34))
    btn.setFixedWidth(96)
    btn.setText(btn.fontMetrics().elidedText(name, Qt.TextElideMode.ElideRight, 86).replace("&", "&&"))
    btn.setToolTip(tip)
    btn.setAccessibleName(name)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    return btn


# ---------------------------------------------------------------------------
# Folder list with mistake-proof drag to nest
# ---------------------------------------------------------------------------
ROLE_COUNT = Qt.ItemDataRole.UserRole + 2
ROLE_SECTION = Qt.ItemDataRole.UserRole + 3
# On a folder row: True when it is a type folder that also sorts by name or website.
# On the By type heading: how many of those there are.
ROLE_CHECK = Qt.ItemDataRole.UserRole + 4
# Width of the clickable area at the right of a heading (the + and the "to check" pill).
SECTION_ACTION_WIDTH = 96


def _check_pill_text(n: int) -> str:
    return f"{n} to check"


ROLE_MISSING = Qt.ItemDataRole.UserRole + 5  # planned, but not made in Downloads yet
ROLE_UNLISTED = Qt.ItemDataRole.UserRole + 6  # on disk, but not one of your folders
UNLISTED_TIP = "A folder in Downloads. Nothing is sorted here on its own: only files you put here yourself."
# How deep the sidebar looks into Downloads, and how many folders it lists at most.
MIRROR_DEPTH = 5
# The watcher says when a folder in Downloads is made, removed or renamed. This slow
# check only catches what it can miss (a burst too big for Windows to report, or a
# change while the app was busy).
WATCH_FALLBACK_MS = 90_000
FOLDER_EVENT_DELAY_MS = 400
# Typing in the search box also lists files already sorted with that name.
SORTED_SEARCH_MIN_CHARS = 3
SORTED_SEARCH_DELAY_MS = 150
SORTED_SEARCH_ROWS = 6


def find_sorted_files(db, text: str, watch_root: Path, limit: int = SORTED_SEARCH_ROWS) -> list[dict[str, str]]:  # noqa: ANN001
    """Files the app sorted whose name has every word of ``text`` and that are still where it put them.

    Runs off the main thread: it touches the disk. Newest first, one row per file.
    """
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    try:
        root = watch_root.resolve()
    except OSError:
        root = watch_root
    for row in db.search_sorted_files(text, limit=limit * 6):
        dest = Path(str(row.get("dest_path") or ""))
        key = os.path.normcase(str(dest))
        if not str(dest) or key in seen:
            continue
        seen.add(key)
        try:
            if not dest.is_file():
                continue
        except OSError:
            continue  # a drive that isn't there right now
        try:
            folder = _crumb(str(dest.parent.relative_to(root)))
        except ValueError:
            folder = str(dest.parent)
        out.append({"name": dest.name, "path": str(dest), "folder": folder})
        if len(out) >= limit:
            break
    return out


MIRROR_LIMIT = 3000
ROLE_MANUAL = Qt.ItemDataRole.UserRole + 7  # one of your folders that nothing is sorted into
ROLE_PAGE = Qt.ItemDataRole.UserRole + 8  # a real folder with its own page: Duplicates, or Other
MANUAL_TIP = "One of your folders. Nothing is sorted here on its own: only files you put here yourself."
MISSING_TIP = "Not in Downloads yet. It's made when the first file arrives, or click Create it now."


class _FolderRowDelegate(QStyledItemDelegate):
    """Draws each folder row: name, how many files are inside, a grip on hover,
    and a clear outline on the folder a drag would drop into."""

    def __init__(self, tree: _FolderTree) -> None:
        super().__init__(tree)
        self._tree = tree
        self._selected_icon = make_vector_icon("folder", "#FFFFFF", 16)

    def sizeHint(self, option, index) -> QSize:  # noqa: N802, ANN001
        size = super().sizeHint(option, index)
        return QSize(size.width(), max(size.height(), 30))

    def _paint_section(self, painter, option, index) -> None:  # noqa: ANN001
        """A small grey heading (By type, Projects, Done) with an open/closed arrow for Done.

        Projects has a + to make one from a word; By type shows an amber "2 to check"
        when some type folders also sort by name or website.
        """
        section = str(index.data(ROLE_SECTION) or "")
        text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        painter.save()
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            font = QFont(option.font)
            font.setPointSizeF(max(7.0, font.pointSizeF() * 0.92))
            font.setWeight(QFont.Weight.DemiBold)
            painter.setFont(font)
            hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
            painter.setPen(qcolor("#AEAEB2" if (hovered and section == SECTION_DONE) else "#8E8E93"))
            r = option.rect.adjusted(4, 6, -4, 0)
            painter.drawText(r, int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), text)
            if section in (SECTION_PROJECTS, SECTION_TYPES):
                cx, cy = r.right() - 8, r.center().y()
                painter.setPen(QPen(qcolor("#3395FF" if hovered else ACCENT), 1.8, Qt.PenStyle.SolidLine,
                                    Qt.PenCapStyle.RoundCap))
                painter.drawLine(QPoint(cx - 5, cy), QPoint(cx + 5, cy))
                painter.drawLine(QPoint(cx, cy - 5), QPoint(cx, cy + 5))
            checks = 0  # the yellow dots on the rows say which folders need a look
            if section == SECTION_TYPES and checks:
                small = QFont(option.font)
                small.setPointSizeF(max(7.0, small.pointSizeF() * 0.85))
                small.setBold(True)
                label = _check_pill_text(checks)
                w = QFontMetrics(small).horizontalAdvance(label) + 14
                pill = QRect(r.right() - w, r.center().y() - 9, w, 18)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(qcolor(255, 159, 10, 64 if hovered else 40))
                painter.drawRoundedRect(pill, 9, 9)
                painter.setFont(small)
                painter.setPen(qcolor("#FFC56B"))
                painter.drawText(pill, Qt.AlignmentFlag.AlignCenter, label)
            if section == SECTION_DONE:
                w = QFontMetrics(font).horizontalAdvance(text)
                cx, cy = r.left() + w + 10, r.center().y()
                painter.setPen(QPen(qcolor("#8E8E93"), 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                if self._tree.isExpanded(index):
                    painter.drawPolyline([QPoint(cx - 3, cy - 1), QPoint(cx, cy + 2), QPoint(cx + 3, cy - 1)])
                else:
                    painter.drawPolyline([QPoint(cx - 1, cy - 3), QPoint(cx + 2, cy), QPoint(cx - 1, cy + 3)])
        finally:
            painter.restore()

    def paint(self, painter, option, index) -> None:  # noqa: ANN001
        tree = self._tree
        if not shiboken6.isValid(tree):
            return
        if index.data(ROLE_SECTION):
            self._paint_section(painter, option, index)
            return
        path = str(index.data(ROLE_PATH) or "")
        is_target = bool(path) and path == tree.drop_target
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        count = int(index.data(ROLE_COUNT) or 0)
        missing = bool(index.data(ROLE_MISSING))
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        # One meaning per colour: every folder gets the same folder, whether the app
        # sorts into it or not (the folder page says which). Nothing is greyed out:
        # the list only holds folders that are really in Downloads.
        if selected:
            opt.icon = self._selected_icon
            pal = QPalette(opt.palette)
            for group in (QPalette.ColorGroup.Active, QPalette.ColorGroup.Inactive):
                pal.setColor(group, QPalette.ColorRole.Text, QColor("#FFFFFF"))
            opt.palette = pal
        tag_text = ""
        tag_w = 0
        # Draw hover and selection ourselves across the whole row, then let the
        # style draw only the icon and name, so nothing paints a second bar.
        opt.state &= ~QStyle.StateFlag.State_Selected
        opt.state &= ~QStyle.StateFlag.State_MouseOver
        opt.state &= ~QStyle.StateFlag.State_HasFocus
        needs_check = bool(index.data(ROLE_CHECK))
        reserve = 0
        if needs_check:
            reserve += 14
        if tag_text:
            reserve += tag_w + 10
        # How many files: only on the row you point at or have open, in words, so a bare
        # number never reads like unread mail.
        show_count = bool(count) and not missing and (selected or (hovered and not tree.dragging))
        count_text = f"{count} file{'s' if count != 1 else ''}" if show_count else ""
        if show_count:
            reserve += opt.fontMetrics.horizontalAdvance(count_text) + 14
        if hovered and not tree.dragging:
            reserve += 16
        if reserve:
            opt.rect = opt.rect.adjusted(0, 0, -reserve, 0)
        painter.save()
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            if selected or (hovered and not tree.dragging):
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(qcolor(ACCENT) if selected else qcolor("#232326"))
                painter.drawRoundedRect(option.rect.adjusted(0, 1, -1, -1), 6, 6)
            if is_target:
                r = option.rect.adjusted(1, 1, -2, -2)
                painter.setPen(QPen(qcolor(ACCENT), 2))
                painter.setBrush(qcolor(10, 132, 255, 60))
                painter.drawRoundedRect(r, 6, 6)
            style = opt.widget.style() if opt.widget is not None else tree.style()
            style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)
            right = option.rect.right() - 6
            if hovered and not tree.dragging:
                painter.setPen(qcolor("#636366"))
                cx, cy = right - 4, option.rect.center().y()
                painter.setBrush(qcolor("#636366"))
                for dx in (-2, 2):
                    for dy in (-4, 0, 4):
                        painter.drawEllipse(QPoint(cx + dx, cy + dy), 1, 1)
                right -= 16
            if show_count:
                # A plain grey count, like Finder: no pill.
                text = count_text
                w = option.fontMetrics.horizontalAdvance(text) + 4
                painter.setFont(option.font)
                painter.setPen(QColor("#D8E8FF") if selected else qcolor("#8E8E93"))
                painter.drawText(
                    QRect(right - w, option.rect.top(), w, option.rect.height()),
                    int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                    text,
                )
                right -= w + 6
            if needs_check:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(qcolor(AMBER))
                painter.drawEllipse(QPoint(right - 5, option.rect.center().y()), 4, 4)
        finally:
            painter.restore()


class _FolderTree(QTreeWidget):
    move_requested = Signal(str, str)  # (folder path, new parent path or "")
    menu_requested = Signal(str, QPoint)
    drag_state_changed = Signal(bool)  # True while a folder is being dragged
    hover_target_changed = Signal(str)  # name of the folder a drop would go into, or ""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("FolderList")
        # Fusion draws a plain rounded highlight; the Windows 11 style adds an accent bar.
        fusion = QStyleFactory.create("Fusion")
        if fusion is not None:
            fusion.setParent(self)
            self.setStyle(fusion)
        self.setHeaderHidden(True)
        self.setIndentation(16)
        self.setAnimated(animations_enabled())  # folders open in place when Windows' animations are off
        # Top rows are the section headings; folders sit one step in, under them.
        self.setRootIsDecorated(False)
        self.setUniformRowHeights(False)
        self.setMouseTracking(True)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(False)  # the delegate draws a clearer target outline
        self.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._on_context)
        self.setAccessibleName("Your folders")
        self.setItemDelegate(_FolderRowDelegate(self))
        pal = self.palette()
        for group in (QPalette.ColorGroup.Active, QPalette.ColorGroup.Inactive):
            pal.setColor(group, QPalette.ColorRole.Highlight, qcolor(0, 0, 0, 0))
            pal.setColor(group, QPalette.ColorRole.HighlightedText, qcolor("#F5F5F7"))
        self.setPalette(pal)
        self.can_drop: Callable[[str, str], bool] = lambda _src, _dst: True
        self._drag_path = ""
        self.drop_target = ""
        self.dragging = False

    def drag_path(self) -> str:
        return self._drag_path

    def drawBranches(self, painter, rect, index) -> None:  # noqa: N802, ANN001
        """Draw only a small chevron for folders that hold folders; never a highlight."""
        section = index.data(ROLE_SECTION)
        if section or not self.model().hasChildren(index):
            return
        painter.save()
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setPen(QPen(qcolor("#8E8E93"), 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            cx = rect.right() - self.indentation() // 2
            cy = rect.center().y()
            if self.isExpanded(index):
                painter.drawPolyline([QPoint(cx - 4, cy - 2), QPoint(cx, cy + 2), QPoint(cx + 4, cy - 2)])
            else:
                painter.drawPolyline([QPoint(cx - 2, cy - 4), QPoint(cx + 2, cy), QPoint(cx - 2, cy + 4)])
        finally:
            painter.restore()

    def _on_context(self, pos: QPoint) -> None:
        item = self.itemAt(pos)
        if item is None or item.data(0, ROLE_SECTION):
            return
        self.setCurrentItem(item)
        self.menu_requested.emit(str(item.data(0, ROLE_PATH) or ""), self.viewport().mapToGlobal(pos))

    def startDrag(self, actions) -> None:  # noqa: N802, ANN001
        item = self.currentItem()
        self._drag_path = str(item.data(0, ROLE_PATH) or "") if item else ""
        if not self._drag_path:
            return
        self.dragging = True
        self.drag_state_changed.emit(True)
        try:
            super().startDrag(actions)
        finally:
            self.dragging = False
            self._drag_path = ""
            self._set_target("")
            self.drag_state_changed.emit(False)

    def _set_target(self, path: str) -> None:
        if path != self.drop_target:
            self.drop_target = path
            self.hover_target_changed.emit(path)
            self.viewport().update()

    def _target_for(self, event) -> str | None:  # noqa: ANN001
        pos = event.position().toPoint()
        item = self.itemAt(pos)
        if item is None:
            return ""  # empty space: top of Downloads
        if item.data(0, ROLE_SECTION):
            return "" if item.data(0, ROLE_SECTION) == SECTION_TYPES else None
        rect = self.visualItemRect(item)
        # Dropping on the top or bottom edge of a row means "next to it", so the parent.
        edge = max(4, rect.height() // 5)
        if pos.y() < rect.top() + edge or pos.y() > rect.bottom() - edge:
            parent = item.parent()
            if parent is not None and parent.data(0, ROLE_SECTION):
                return "" if parent.data(0, ROLE_SECTION) == SECTION_TYPES else None
            return str(parent.data(0, ROLE_PATH) or "") if parent else ""
        return str(item.data(0, ROLE_PATH) or "")

    def dragEnterEvent(self, event) -> None:  # noqa: N802, ANN001
        if event.source() is self:
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragLeaveEvent(self, event) -> None:  # noqa: N802, ANN001
        self._set_target("")
        super().dragLeaveEvent(event)

    def dragMoveEvent(self, event) -> None:  # noqa: N802, ANN001
        if event.source() is not self or not self._drag_path:
            event.ignore()
            return
        target = self._target_for(event)
        if target is not None and self.can_drop(self._drag_path, target):
            self._set_target(target)
            event.acceptProposedAction()
        else:
            self._set_target("")
            event.ignore()

    def dropEvent(self, event) -> None:  # noqa: N802, ANN001
        src = self._drag_path
        target = self._target_for(event)
        # Never let the view rearrange rows itself; the model is rebuilt from settings.
        event.setDropAction(Qt.DropAction.IgnoreAction)
        event.accept()
        self._set_target("")
        if src and target is not None and self.can_drop(src, target):
            QTimer.singleShot(0, lambda s=src, t=target: self.move_requested.emit(s, t))


class _TopDropZone(QLabel):
    """Shown only while dragging: drop here to move a folder to the top of Downloads."""

    def __init__(self, tree: _FolderTree, parent: QWidget | None = None) -> None:
        super().__init__("Drop here to move it to the top of Downloads", parent)
        self.setObjectName("DropZone")
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setAcceptDrops(True)
        self.setProperty("active", False)
        self._tree = tree

    def _set_active(self, on: bool) -> None:
        self.setProperty("active", on)
        self.style().unpolish(self)
        self.style().polish(self)

    def dragEnterEvent(self, event) -> None:  # noqa: N802, ANN001
        src = self._tree.drag_path()
        if event.source() is self._tree and src and self._tree.can_drop(src, ""):
            self._set_active(True)
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragLeaveEvent(self, event) -> None:  # noqa: N802, ANN001
        self._set_active(False)
        super().dragLeaveEvent(event)

    def dropEvent(self, event) -> None:  # noqa: N802, ANN001
        src = self._tree.drag_path()
        event.setDropAction(Qt.DropAction.IgnoreAction)
        event.accept()
        self._set_active(False)
        if src and self._tree.can_drop(src, ""):
            QTimer.singleShot(0, lambda s=src: self._tree.move_requested.emit(s, ""))


# ---------------------------------------------------------------------------
# Dialogs
# ---------------------------------------------------------------------------
class NameDialog(QDialog):
    """Ask for a folder name and refuse bad ones as you type."""

    def __init__(
        self,
        title: str,
        check: Callable[[str], tuple[str, str]],
        *,
        initial: str = "",
        hint: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(380)
        self._check = check
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 14)
        lay.setSpacing(8)
        head = QLabel(title, self)
        head.setStyleSheet("font-size: 15px; font-weight: 700;")
        lay.addWidget(head)
        if hint:
            sub = QLabel(hint, self)
            sub.setObjectName("Muted")
            sub.setWordWrap(True)
            lay.addWidget(sub)
        self.field = QLineEdit(initial, self)
        self.field.setPlaceholderText("Folder name")
        self.field.setAccessibleName("Folder name")
        self.field.selectAll()
        lay.addWidget(self.field)
        self.problem = QLabel("", self)
        self.problem.setObjectName("NameProblem")
        self.problem.setWordWrap(True)
        lay.addWidget(self.problem)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel, self)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Create" if not initial else "Rename")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        lay.addWidget(self.buttons)
        self.field.textChanged.connect(self._validate)
        self._validate()
        self.setStyleSheet(_STYLE)

    def _validate(self) -> None:
        name, problem = self._check(self.field.text())
        shown = problem if self.field.text().strip() else ""
        if not problem and name != self.field.text().strip():
            shown = f"Will be saved as “{name}”."
            self.problem.setStyleSheet("color: #98989D;")
        else:
            self.problem.setStyleSheet("")
        self.problem.setText(shown)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(not problem)

    def value(self) -> str:
        return self._check(self.field.text())[0]


class PickListDialog(QDialog):
    """A short list of suggestions to tick, with one button that adds the ticked ones."""

    def __init__(
        self,
        title: str,
        subtitle: str,
        items: list[tuple[str, str]],
        verb: str,
        parent: QWidget | None = None,
        *,
        tip: str = "Add the ticked folders",
        count_text: Callable[[int], str] | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(520, 460)
        self.setStyleSheet(_STYLE)
        self._verb = verb
        self._count_text = count_text
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(10)
        head = QLabel(title, self)
        head.setStyleSheet("font-size: 18px; font-weight: 700;")
        lay.addWidget(head)
        sub = QLabel(subtitle, self)
        sub.setObjectName("Muted")
        sub.setWordWrap(True)
        lay.addWidget(sub)
        self.list = QListWidget(self)
        self.list.setObjectName("PageList")
        for label, key in items:
            it = QListWidgetItem(label)
            it.setData(Qt.ItemDataRole.UserRole, key)
            it.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Checked)
            self.list.addItem(it)
        self.list.itemChanged.connect(lambda _it: self._sync())
        lay.addWidget(self.list, 1)
        row = QHBoxLayout()
        row.addStretch(1)
        cancel = _quiet_button("Not now", "Close without changing anything", self)
        cancel.clicked.connect(self.reject)
        self.go = _quiet_button(verb, tip, self, "Primary")
        self.go.setDefault(True)
        self.go.clicked.connect(self.accept)
        row.addWidget(cancel)
        row.addWidget(self.go)
        lay.addLayout(row)
        self._sync()

    def _sync(self) -> None:
        n = len(self.chosen())
        self.go.setEnabled(n > 0)
        if self._count_text is not None:
            self.go.setText(self._count_text(n) if n else self._verb)
        else:
            self.go.setText(f"{self._verb} ({n})" if n else self._verb)

    def chosen(self) -> list[str]:
        out: list[str] = []
        for i in range(self.list.count()):
            it = self.list.item(i)
            if it.checkState() == Qt.CheckState.Checked:
                out.append(str(it.data(Qt.ItemDataRole.UserRole)))
        return out


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------
class _FolderPage(QWidget):
    """The selected folder as a sentence you can click to change."""

    def __init__(self, tab: FoldersTab) -> None:
        super().__init__(tab)
        self.tab = tab
        self.path = ""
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
        lay.setContentsMargins(28, 22, 28, 22)
        lay.setSpacing(14)

        # Header: icon, breadcrumb, editable name
        head = QHBoxLayout()
        head.setSpacing(14)
        self.icon = QLabel(body)
        self.icon.setPixmap(make_vector_icon("folder", "#64B5FF", 44).pixmap(44, 44))
        self.icon.setFixedSize(48, 48)
        head.addWidget(self.icon, 0, Qt.AlignmentFlag.AlignTop)
        title_col = QVBoxLayout()
        title_col.setSpacing(0)
        crumb_row = QHBoxLayout()
        crumb_row.setSpacing(8)
        self.crumb = QLabel("", body)
        self.crumb.setObjectName("Breadcrumb")
        self.crumb.setContentsMargins(8, 0, 0, 0)
        crumb_row.addWidget(self.crumb)
        self.missing_pill = _missing_pill(body)
        crumb_row.addWidget(self.missing_pill)
        crumb_row.addStretch(1)
        title_col.addLayout(crumb_row)
        self.title = QLineEdit("", body)
        self.title.setObjectName("FolderTitle")
        self.title.setAccessibleName("Folder name")
        self.title.setToolTip("Click to rename this folder")
        self.title.textEdited.connect(self._on_title_edited)
        self.title.editingFinished.connect(self._commit_title)
        title_col.addWidget(self.title)
        # One line under the name: how many files are inside, and how many are waiting.
        summary_row = QHBoxLayout()
        summary_row.setSpacing(6)
        self.summary = QLabel("", body)
        self.summary.setObjectName("Breadcrumb")
        self.summary.setContentsMargins(8, 0, 0, 0)
        summary_row.addWidget(self.summary)
        self.btn_show = _quiet_button("Show in File Explorer", "Open this folder", body, "LinkButton")
        self.btn_show.clicked.connect(lambda: self.tab.action_requested.emit("tree:open_explorer", self.path))
        summary_row.addWidget(self.btn_show)
        summary_row.addStretch(1)
        title_col.addLayout(summary_row)
        self.name_problem = QLabel("", body)
        self.name_problem.setObjectName("NameProblem")
        self.name_problem.hide()
        title_col.addWidget(self.name_problem)
        head.addLayout(title_col, 1)
        lay.addLayout(head)

        # A type folder that also sorts by name or website: offer to fix it, never silently.
        from download_sorter.ui.folders.name_fix_card import NameFixCard

        self.fix_card = NameFixCard(
            body,
            sort_by_type=lambda p: self.tab.apply(lambda c: fd.sort_by_type_only(c, p)),
            make_project=lambda p: self.tab.apply(lambda c: fd.make_project(c, p)),
            word_project=lambda p, words: self.tab.new_project(", ".join(words), from_folder=p),
            keep=lambda p: self.tab.apply(lambda c: fd.keep_sorting_by_name(c, p)),
        )
        lay.addWidget(self.fix_card)

        # "You moved N files here. Make that automatic?" for this folder only
        self._hint_key = ""
        self.hint, hint_lay = _card(body, "HintNote")
        self.hint_text = QLabel("", self.hint)
        self.hint_text.setWordWrap(True)
        hint_lay.addWidget(self.hint_text)
        hint_row = QHBoxLayout()
        hint_row.addStretch(1)
        self.hint_no = _quiet_button("Not now", "Hide this suggestion", self.hint)
        self.hint_no.clicked.connect(lambda: self.tab.action_requested.emit("dismiss_suggestion", self._hint_key))
        self.hint_yes = _quiet_button("Make it automatic", "Add this as a rule", self.hint, "Primary")
        self.hint_yes.clicked.connect(lambda: self.tab.action_requested.emit("accept_suggestion", self._hint_key))
        hint_row.addWidget(self.hint_no)
        hint_row.addWidget(self.hint_yes)
        hint_lay.addLayout(hint_row)
        self.hint.hide()
        lay.addWidget(self.hint)

        # Sentence
        # What goes here, as one plain sentence. Its Change link opens the choices.
        self.sentence_card, sc_lay = _card(body, "Section")
        self.sentence_host = self.sentence_card
        self.sentence_label = QLabel("", self.sentence_card)
        self.sentence_label.setObjectName("Sentence")
        self.sentence_label.setWordWrap(True)
        self.sentence_label.setTextFormat(Qt.TextFormat.RichText)
        self.sentence_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.LinksAccessibleByMouse | Qt.TextInteractionFlag.LinksAccessibleByKeyboard
        )
        self.sentence_label.setAccessibleName("What goes in this folder")
        self.sentence_label.linkActivated.connect(self._open_change_menu)
        sc_lay.addWidget(self.sentence_label)
        self.sentence_note = QLabel("", self.sentence_card)
        self.sentence_note.setObjectName("Muted")
        self.sentence_note.setWordWrap(True)
        sc_lay.addWidget(self.sentence_note)
        self.also_host = QWidget(self.sentence_card)
        self.also = QVBoxLayout(self.also_host)
        self.also.setContentsMargins(0, 4, 0, 0)
        self.also.setSpacing(6)
        sc_lay.addWidget(self.also_host)
        lay.addWidget(self.sentence_card)

        # Files that belong here but sit next door, or a folder not made on disk yet
        self.stray, stray_lay = _card(body, "HintNote")
        stray_row = QHBoxLayout()
        self.stray_text = QLabel("", self.stray)
        self.stray_text.setWordWrap(True)
        stray_row.addWidget(self.stray_text, 1)
        self.stray_btn = _quiet_button("Move them in", "Create this folder in Downloads and move those files in", self.stray, "Primary")
        self.stray_btn.clicked.connect(lambda: self.tab.fill_now(self.path))
        stray_row.addWidget(self.stray_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        stray_lay.addLayout(stray_row)
        self.stray.hide()
        lay.addWidget(self.stray)

        # Clash note
        self.clash, clash_lay = _card(body, "ClashNote")
        self.clash_text = QLabel("", self.clash)
        self.clash_text.setWordWrap(True)
        clash_lay.addWidget(self.clash_text)
        self.clash.hide()
        lay.addWidget(self.clash)

        # Will land here
        self.land_card, land_lay = _card(body, "Section")
        land_head = QHBoxLayout()
        self.land_title = QLabel("Recently sorted here", self.land_card)
        self.land_title.setObjectName("SectionLabel")
        land_head.addWidget(self.land_title)
        land_head.addStretch(1)
        self.inside_label = QLabel("", self.land_card)
        self.inside_label.setObjectName("Muted")
        land_head.addWidget(self.inside_label)
        land_lay.addLayout(land_head)
        self.tiles_host = QWidget(self.land_card)
        self.tiles = QVBoxLayout(self.tiles_host)
        self.tiles.setContentsMargins(0, 0, 0, 0)
        self.tiles.setSpacing(0)
        land_lay.addWidget(self.tiles_host)
        self.land_empty = QLabel("Nothing sorted here yet.", self.land_card)
        self.land_empty.setWordWrap(True)
        self.land_empty.setTextFormat(Qt.TextFormat.RichText)
        self.land_empty.setAlignment(Qt.AlignmentFlag.AlignLeft)
        self.land_empty.setContentsMargins(2, 4, 2, 4)
        self.land_empty.setObjectName("Muted")
        land_lay.addWidget(self.land_empty)
        lay.addWidget(self.land_card)

        # Subfolders
        self.sub_card, sub_lay = _card(body, "Section")
        sub_head = QHBoxLayout()
        sub_title = QLabel("Folders inside", self.sub_card)
        sub_title.setObjectName("SectionLabel")
        sub_head.addWidget(sub_title)
        sub_head.addStretch(1)
        self.btn_new_inside = _quiet_button("New folder inside…", "Make a folder inside this one", self.sub_card, "LinkButton")
        self.btn_new_inside.clicked.connect(lambda: self.tab.new_folder(self.path))
        sub_head.addWidget(self.btn_new_inside)
        sub_lay.addLayout(sub_head)
        self.sub_host = QWidget(self.sub_card)
        self.subs = FlowLayout(self.sub_host, spacing=4)
        sub_lay.addWidget(self.sub_host)
        lay.addWidget(self.sub_card)

        # More options
        self.more_btn = _quiet_button("▸  More options", "Show more options for this folder", body, "Disclosure")
        self.more_btn.clicked.connect(self._toggle_more)
        lay.addWidget(self.more_btn, 0, Qt.AlignmentFlag.AlignLeft)
        self.more, more_lay = _card(body, "Section")
        auto_row = QHBoxLayout()
        auto_lbl = QLabel("Sort files here automatically", self.more)
        auto_row.addWidget(auto_lbl, 1)
        self.auto_toggle = MacToggle("", self.more)
        self.auto_toggle.setAccessibleName("Sort files here automatically")
        self.auto_toggle.setToolTip("Off: only files you put here yourself")
        self.auto_toggle.clicked.connect(self._on_auto_toggled)
        auto_row.addWidget(self.auto_toggle)
        more_lay.addLayout(auto_row)
        self.skip_label = QLabel("", self.more)
        self.skip_label.setObjectName("Muted")
        self.skip_label.setWordWrap(True)
        more_lay.addWidget(self.skip_label)
        self.more_buttons_host = QWidget(self.more)
        self.more_buttons = FlowLayout(self.more_buttons_host, spacing=8)
        more_lay.addWidget(self.more_buttons_host)
        btn_skip = _quiet_button("Skip files named…", "Never put files with these words here", self.more)
        btn_skip.clicked.connect(self._edit_skip_words)
        btn_adv = _quiet_button("Advanced rule…", "Add a rule with PDF words, renaming, size or unzip", self.more)
        btn_adv.clicked.connect(lambda: self.tab.action_requested.emit("folders:new_advanced_rule", self.path))
        self.btn_make_project = _quiet_button(
            "Make this a project…", "Move this folder, with everything inside, into Projects", self.more
        )
        self.btn_make_project.clicked.connect(lambda: self.tab.make_project_from(self.path))
        btn_proj = _quiet_button("Find projects inside", "Make projects from files here that belong together", self.more)
        btn_proj.clicked.connect(lambda: self.tab.find_projects(self.path))
        btn_rm = _quiet_button("Remove folder…", "Remove this folder. Files inside are kept", self.more, "Danger")
        btn_rm.clicked.connect(lambda: self.tab.remove_folder(self.path))
        for b in (self.btn_make_project, btn_skip, btn_adv, btn_proj, btn_rm):
            self.more_buttons.addWidget(b)
        self.more.hide()
        lay.addWidget(self.more)
        lay.addStretch(1)

    # -- header -------------------------------------------------------------
    def _parent_path(self) -> str:
        parts = fd.norm_path(self.path).split("\\")
        return "\\".join(parts[:-1])

    def _on_title_edited(self, text: str) -> None:
        arch = fd.working_architecture(self.tab.config())
        _name, problem = fd.check_folder_name(arch, text, self._parent_path(), ignore_path=self.path)
        self.name_problem.setText(problem)
        self.name_problem.setVisible(bool(problem))

    def _commit_title(self) -> None:
        if not self.path:
            return
        leaf = fd.norm_path(self.path).split("\\")[-1]
        text = self.title.text()
        if fd.clean_name(text) == leaf:
            self.title.setText(leaf)
            self.name_problem.hide()
            return
        arch = fd.working_architecture(self.tab.config())
        _name, problem = fd.check_folder_name(arch, text, self._parent_path(), ignore_path=self.path)
        if problem:
            # Put the old name back; the message says why.
            self.title.setText(leaf)
            QTimer.singleShot(2600, self.name_problem.hide)
            return
        self.tab.apply(lambda cfg: fd.rename_folder(cfg, self.path, text))

    # -- sentence -----------------------------------------------------------
    def _open_change_menu(self, href: str = "change") -> None:
        """The sentence's Change link: kinds of files, words in the name, websites."""
        menu = QMenu(self.sentence_label)
        if href == "start":
            self._types_menu(menu)
        else:
            self._types_menu(menu.addMenu("Kinds of files"))
            self._words_menu(menu.addMenu("Words in the name"))
            self._sites_menu(menu.addMenu("Websites"))
        menu.exec(QCursor.pos())

    def _build_sentence(self, cues: fd.FolderCues) -> None:
        self.sentence_label.setText(_folder_sentence(cues, has_extra=bool(fd.extra_rules_for(self.tab.config(), self.path))))
        if cues.is_empty:
            self.sentence_note.setText("Nothing is moved here on its own. Drag files in, or choose what should land here.")
        elif cues.extensions and (cues.keywords or cues.domains):
            joined = " or ".join(
                x for x in ("the name matches" if cues.keywords else "", "the website matches" if cues.domains else "") if x
            )
            self.sentence_note.setText(f"A file needs to be one of those types and {joined}.")
        elif cues.keywords and cues.domains:
            self.sentence_note.setText("A file lands here when its name or its website matches.")
        else:
            self.sentence_note.setText("")
        self.sentence_note.setVisible(bool(self.sentence_note.text()))

    def _cues(self) -> fd.FolderCues:
        return fd.folder_cues(self.tab.config(), self.path)

    def _set(self, cues: fd.FolderCues) -> None:
        self.tab.apply(lambda cfg: fd.set_cues(cfg, self.path, cues))

    def _types_menu(self, menu: QMenu) -> None:
        cues = self._cues()
        have = {e.lower() for e in cues.extensions}
        for name, exts in fd.TYPE_CHOICES:
            act = QAction(name, menu)
            act.setCheckable(True)
            act.setChecked(bool(exts) and set(exts) <= have)
            act.setToolTip(", ".join(exts))

            def _toggle(checked: bool, e=exts) -> None:
                c = self._cues()
                if checked:
                    c.extensions = [*c.extensions, *[x for x in e if x not in c.extensions]]
                else:
                    c.extensions = [x for x in c.extensions if x not in e]
                self._set(c)

            act.toggled.connect(_toggle)
            menu.addAction(act)
        _names, extra = fd.type_names_for(cues.extensions)
        if extra:
            menu.addSeparator()
            for ext in extra:
                act = QAction(ext, menu)
                act.setCheckable(True)
                act.setChecked(True)
                act.toggled.connect(
                    lambda checked, x=ext: (not checked) and self._set(
                        fd.FolderCues([e for e in self._cues().extensions if e != x], *self._rest())
                    )
                )
                menu.addAction(act)
        menu.addSeparator()
        menu.addAction("Add a file ending…").triggered.connect(self._add_extension)
        if not cues.keywords and not cues.domains:
            menu.addAction("Add a word in the name…").triggered.connect(self._add_word)
        if cues.extensions:
            menu.addAction("Any kind of file").triggered.connect(
                lambda: self._set(fd.FolderCues([], *self._rest()))
            )

    def _rest(self) -> tuple[list[str], list[str], list[str]]:
        c = self._cues()
        return c.keywords, c.domains, c.skip_words

    def _words_menu(self, menu: QMenu) -> None:
        cues = self._cues()
        for word in cues.keywords:
            act = QAction(f"“{word}”", menu)
            act.setCheckable(True)
            act.setChecked(True)
            act.toggled.connect(lambda checked, w=word: (not checked) and self._remove_word(w))
            menu.addAction(act)
        if cues.keywords:
            menu.addSeparator()
        menu.addAction("Add a word…").triggered.connect(self._add_word)
        if cues.keywords:
            menu.addAction("Any name").triggered.connect(self._clear_words)

    def _sites_menu(self, menu: QMenu) -> None:
        cues = self._cues()
        for site in cues.domains:
            act = QAction(site, menu)
            act.setCheckable(True)
            act.setChecked(True)
            act.toggled.connect(lambda checked, s=site: (not checked) and self._remove_site(s))
            menu.addAction(act)
        if cues.domains:
            menu.addSeparator()
        menu.addAction("Add a website…").triggered.connect(self._add_site)
        if cues.domains:
            menu.addAction("Any website").triggered.connect(self._clear_sites)

    def _ask(self, title: str, label: str) -> str:
        text, ok = QInputDialog.getText(self, title, label)
        return text.strip() if ok else ""

    def _add_extension(self) -> None:
        raw = self._ask("Add a file ending", "File ending, like stl or .psd:")
        if not raw:
            return
        exts = [f".{p.strip().lstrip('*').lstrip('.').lower()}" for p in raw.replace(";", ",").split(",") if p.strip(" .*")]
        c = self._cues()
        c.extensions = [*c.extensions, *[e for e in exts if e not in c.extensions]]
        self._set(c)

    def _add_word(self) -> None:
        raw = self._ask("Add a word", "Files with this word in their name land here:")
        if not raw:
            return
        c = self._cues()
        c.keywords = [*c.keywords, *[w.strip() for w in raw.split(",") if w.strip()]]
        self._set(c)

    def _remove_word(self, word: str) -> None:
        c = self._cues()
        c.keywords = [w for w in c.keywords if w != word]
        self._set(c)

    def _clear_words(self) -> None:
        c = self._cues()
        c.keywords = []
        self._set(c)

    def _add_site(self) -> None:
        raw = self._ask("Add a website", "Files downloaded from this website land here (like irs.gov):")
        if not raw:
            return
        from download_sorter.rule_text import registrable_domain_tokens as normalize_domain_tokens

        c = self._cues()
        c.domains = [*c.domains, *[d for d in normalize_domain_tokens(raw.split(",")) if d not in c.domains]]
        self._set(c)

    def _remove_site(self, site: str) -> None:
        c = self._cues()
        c.domains = [d for d in c.domains if d != site]
        self._set(c)

    def _clear_sites(self) -> None:
        c = self._cues()
        c.domains = []
        self._set(c)

    def _edit_skip_words(self) -> None:
        c = self._cues()
        text, ok = QInputDialog.getText(
            self,
            "Skip files named…",
            "Files with any of these words never land here (separate with commas):",
            text=", ".join(c.skip_words),
        )
        if ok:
            c.skip_words = [w.strip() for w in text.split(",") if w.strip()]
            self._set(c)

    def _on_auto_toggled(self, checked: bool) -> None:
        if checked:
            self.auto_toggle.setChecked(False)
            self._types_menu_at_toggle()
            return
        self._set(fd.FolderCues())

    def _types_menu_at_toggle(self) -> None:
        menu = QMenu(self.auto_toggle)
        self._types_menu(menu)
        menu.exec(self.auto_toggle.mapToGlobal(self.auto_toggle.rect().bottomLeft()))

    def _toggle_more(self) -> None:
        show = not self.more.isVisible()
        self.more_btn.setText(("▾" if show else "▸") + "  More options")
        if show:
            fade_in(self.more, 160)
        else:
            self.more.hide()

    def _build_also(self, cfg: Config, arch) -> None:  # noqa: ANN001
        _clear_layout(self.also)
        extra = fd.extra_rules_for(cfg, self.path, arch)
        for rule in extra:
            row = QHBoxLayout()
            row.setSpacing(8)
            text = "Also: " + fd.describe_cues(fd.rule_cues(rule))
            if not fd.is_plain_rule(rule):
                text += "  (advanced rule)"
            if not rule.enabled:
                text += "  (turned off)"
            lbl = QLabel(_elide(text, 90), self.also_host)
            lbl.setToolTip(f"{rule.name}: {text}")
            lbl.setWordWrap(True)
            row.addWidget(lbl, 1)
            edit = _quiet_button("Edit", f"Edit the rule “{rule.name}”", self.also_host)
            edit.clicked.connect(lambda _=False, rid=rule.id: self.tab.action_requested.emit("open_full_rule_editor", rid))
            row.addWidget(edit)
            rm = _quiet_button("Remove", f"Stop using the rule “{rule.name}”", self.also_host)
            rm.clicked.connect(lambda _=False, rid=rule.id: self.tab.apply(lambda c, r=rid: fd.remove_rule(c, r)))
            row.addWidget(rm)
            holder = QWidget(self.also_host)
            holder.setLayout(row)
            self.also.addWidget(holder)
        self.also_host.setVisible(bool(extra))

    # -- refresh ------------------------------------------------------------
    def show_folder(self, path: str) -> None:
        cfg = self.tab.config()
        arch = fd.working_architecture(cfg)
        node = fd.find_node(arch, path)
        if node is None:
            return
        changed = not fd.norm_path(path).lower() == fd.norm_path(self.path).lower()
        self.path = fd.path_of(arch, node)
        self.crumb.setText(_crumb("\\".join(self.path.split("\\")[:-1])))
        if not self.title.hasFocus() or changed:
            self.title.setText(node.name)
            self.name_problem.hide()
        cues = fd.folder_cues(cfg, self.path, arch)
        self._build_sentence(cues)
        self.auto_toggle.setChecked(not cues.is_empty)
        self.skip_label.setText(
            "Never here: " + ", ".join(f"“{w}”" for w in cues.skip_words) if cues.skip_words else ""
        )
        self.skip_label.setVisible(bool(cues.skip_words))
        self._build_also(cfg, arch)
        kept = {fd.norm_path(p).lower() for p in cfg.kept_name_folders}
        self.fix_card.show_check(None if self.path.lower() in kept else fd.name_check(cfg, self.path, arch))

        # Subfolders
        _clear_layout(self.subs)
        # The folders really inside it, as File Explorer shows them: none that aren't made yet.
        inside: dict[str, tuple[str, str]] = {}
        for child in arch.children_of(node.id):
            child_path = fd.path_of(arch, child)
            if not self.tab.is_missing(child_path):
                inside[child_path.lower()] = (child.name, child_path)
        prefix = self.path.lower() + "\\"
        for key, rel in self.tab.disk_folders().items():
            if key.startswith(prefix) and "\\" not in key[len(prefix):]:
                inside.setdefault(key, (rel.split("\\")[-1], rel))
        for _key, (name, child_path) in sorted(inside.items()):
            b = _sub_tile(name, f"Open {name}", self.sub_host)
            b.clicked.connect(lambda _=False, p=child_path: self.tab.select_path(p))
            self.subs.addWidget(b)
        self.sub_host.setVisible(bool(inside))
        self.btn_new_inside.setVisible(node.tier < arch.MAX_TIERS)
        self.btn_new_inside.setToolTip(f"Make a folder inside {node.name}")

        self.refresh_preview()
        if changed:
            fade_in(self.sentence_card, 180)

    def refresh_preview(self) -> None:
        if not self.path:
            return
        landing, clash = self.tab.preview_for(self.path)
        # Files waiting in Downloads come first. With nothing waiting, show what was
        # sorted here lately, since new downloads are moved the moment they arrive.
        recent = self.tab.recently_sorted(self.path)
        shown = landing if landing else recent
        self.summary.setText(
            _folder_summary(
                self.tab.files_inside(self.path),
                len(landing),
                self.tab.is_missing(self.path),
                self.tab.files_below(self.path),
            )
        )
        _clear_layout(self.tiles)
        for name in shown[:12]:
            self.tiles.addWidget(_Tile(name, self.tiles_host))
        more = len(shown) - 12
        if more > 0:
            lbl = QLabel(f"+{more} more", self.tiles_host)
            lbl.setObjectName("Muted")
            lbl.setMinimumHeight(74)
            self.tiles.addWidget(lbl)
        n = len(landing)
        auto = self.tab.sorts_on_its_own()
        if n:
            self.land_title.setText(f"Waiting in Downloads to go here  ·  {n}")
        else:
            self.land_title.setText("Recently sorted here")
        if auto:
            body = "New downloads that fit go here as soon as they finish."
        else:
            body = "Sorting is paused, so new downloads wait for Tidy."
        self.land_empty.setText(_empty_state("Nothing here yet", body))
        self.land_empty.setVisible(not shown)
        self.tiles_host.setVisible(bool(shown))
        inside = self.tab.files_inside(self.path)
        self.inside_label.setText(f"{inside} file{'s' if inside != 1 else ''} already inside" if inside else "")
        if clash:
            to_project = sorted(n for n, w in clash.items() if fd.in_projects_area(w))
            rest = {n: w for n, w in clash.items() if not fd.in_projects_area(w)}
            lines: list[str] = []
            if to_project:
                n_p = len(to_project)
                names = ", ".join(to_project[:4]) + ("…" if n_p > 4 else "")
                lines.append(
                    f"{n_p} file{'s' if n_p != 1 else ''} of this type went to a project instead: {names}. "
                    "Projects come first."
                )
            if rest:
                winners = sorted(set(rest.values()), key=str.lower)
                n_c = len(rest)
                where = " and ".join(f"“{w.split(chr(92))[-1]}”" for w in winners[:2])
                lines.append(
                    f"{n_c} file{'s' if n_c != 1 else ''} that fit here go to {where} instead, "
                    "because that folder is more specific. The more specific folder always wins."
                )
            self.clash_text.setText("\n\n".join(lines))
            self.clash.show()
        else:
            self.clash.hide()

    def set_strays(self, strays: int, missing: bool) -> None:
        self.missing_pill.setVisible(missing)
        self.icon.setPixmap(
            make_vector_icon("folder_dashed" if missing else "folder", "#8E8E93" if missing else "#64B5FF", 44).pixmap(44, 44)
        )
        parent = self.path.split("\\")[-2] if "\\" in self.path else "Downloads"
        if strays:
            self.stray_text.setText(
                f"{strays} file{'s' if strays != 1 else ''} that belong here {'are' if strays != 1 else 'is'} "
                f"sitting loose in {parent}."
            )
            self.stray_btn.setText("Move them in" if strays != 1 else "Move it in")
            self.stray.show()
        elif missing:
            self.stray_text.setText("This folder isn't in Downloads yet. It's made when the first file arrives.")
            self.stray_btn.setText("Create it now")
            self.stray.show()
        else:
            self.stray.hide()

    def set_hints(self, suggestions: list[dict]) -> None:
        """Show the first learned suggestion that moves files into this folder."""
        here = fd.norm_path(self.path).lower()
        mine = next(
            (s for s in suggestions if here and fd.norm_path(str(s.get("destination") or "")).lower() == here),
            None,
        )
        self._hint_key = str(mine.get("key") or "") if mine else ""
        if mine:
            self.hint_text.setText(f"{mine.get('summary', '')}. Make that automatic?")
            self.hint.show()
        else:
            self.hint.hide()


class _ProjectPage(QWidget):
    """A project: every file with its words in the name, sorted by type inside."""

    def __init__(self, tab: FoldersTab) -> None:
        super().__init__(tab)
        self.tab = tab
        self.path = ""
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
        lay.setContentsMargins(28, 22, 28, 22)
        lay.setSpacing(14)

        head = QHBoxLayout()
        head.setSpacing(14)
        self.icon = QLabel(body)
        self.icon.setFixedSize(48, 48)
        head.addWidget(self.icon, 0, Qt.AlignmentFlag.AlignTop)
        title_col = QVBoxLayout()
        title_col.setSpacing(0)
        crumb_row = QHBoxLayout()
        crumb_row.setSpacing(8)
        self.crumb = QLabel("Projects", body)
        self.crumb.setObjectName("Breadcrumb")
        self.crumb.setContentsMargins(8, 0, 0, 0)
        crumb_row.addWidget(self.crumb)
        self.kind = QLabel("Project", body)
        self.kind.setObjectName("KindPill")
        crumb_row.addWidget(self.kind)
        self.missing_pill = _missing_pill(body)
        crumb_row.addWidget(self.missing_pill)
        crumb_row.addStretch(1)
        title_col.addLayout(crumb_row)
        self.title = QLineEdit("", body)
        self.title.setObjectName("FolderTitle")
        self.title.setAccessibleName("Project name")
        self.title.setToolTip("Click to rename this project")
        self.title.textEdited.connect(self._on_title_edited)
        self.title.editingFinished.connect(self._commit_title)
        title_col.addWidget(self.title)
        self.name_problem = QLabel("", body)
        self.name_problem.setObjectName("NameProblem")
        self.name_problem.hide()
        title_col.addWidget(self.name_problem)
        head.addLayout(title_col, 1)
        self.done_btn = _quiet_button("Mark done", "Put this project away in Projects › Done", body)
        self.done_btn.clicked.connect(self._toggle_done)
        head.addWidget(self.done_btn, 0, Qt.AlignmentFlag.AlignTop)
        lay.addLayout(head)

        # Mark done found a folder already at the archive place: nothing moved.
        self.conflict, cf_lay = _card(body, "ConflictCard")
        self.conflict_title = QLabel("", self.conflict)
        self.conflict_title.setObjectName("ConflictTitle")
        self.conflict_title.setWordWrap(True)
        cf_lay.addWidget(self.conflict_title)
        cf_sub = QLabel("Nothing was moved or combined. Your project is still active.", self.conflict)
        cf_sub.setObjectName("Muted")
        cf_sub.setWordWrap(True)
        cf_lay.addWidget(cf_sub)
        self.conflict_active = self._path_row(self.conflict, cf_lay, "Active project")
        self.conflict_existing = self._path_row(self.conflict, cf_lay, "Existing folder")
        self.conflict_files = QLabel("", self.conflict)
        self.conflict_files.setObjectName("Muted")
        self.conflict_files.setWordWrap(True)
        cf_lay.addWidget(self.conflict_files)
        cf_btns = QHBoxLayout()
        self.conflict_open = _quiet_button("Open existing folder", "Show the folder that is already in Done", self.conflict, "Primary")
        self.conflict_open.clicked.connect(lambda: self.tab.action_requested.emit("tree:open_explorer", self._conflict_rel))
        cf_btns.addWidget(self.conflict_open)
        self.conflict_keep = _quiet_button("Keep project active", "Close this message and leave the project as it is", self.conflict)
        self.conflict_keep.clicked.connect(self.clear_conflict)
        cf_btns.addWidget(self.conflict_keep)
        cf_btns.addStretch(1)
        cf_lay.addLayout(cf_btns)
        self.conflict.hide()
        self._conflict_rel = ""
        lay.addWidget(self.conflict)

        # A project saved by beta.4 under the name Done sits where finished projects go.
        self.done_name, dn_lay = _card(body, "HintNote")
        dn_row = QHBoxLayout()
        dn_text = QLabel(
            "This project uses the Projects › Done folder, where finished projects are kept. "
            "Its files stay where they are. Rename it to be able to mark projects done.",
            self.done_name,
        )
        dn_text.setWordWrap(True)
        dn_row.addWidget(dn_text, 1)
        dn_btn = _quiet_button("Rename project", "Give this project another name", self.done_name, "Primary")
        dn_btn.clicked.connect(lambda: (self.title.setFocus(), self.title.selectAll()))
        dn_row.addWidget(dn_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        dn_lay.addLayout(dn_row)
        self.done_name.hide()
        lay.addWidget(self.done_name)

        # Sentence: Gets every file with [words] in its name, whatever the type.
        self.sentence_card, sc_lay = _card(body)
        eyebrow = QLabel("WHAT GOES HERE", self.sentence_card)
        eyebrow.setObjectName("SideEyebrow")
        sc_lay.addWidget(eyebrow)
        self.sentence_host = QWidget(self.sentence_card)
        self.sentence = FlowLayout(self.sentence_host, spacing=8)
        sc_lay.addWidget(self.sentence_host)
        self.note = QLabel("", self.sentence_card)
        self.note.setObjectName("Muted")
        self.note.setWordWrap(True)
        sc_lay.addWidget(self.note)
        lay.addWidget(self.sentence_card)

        # Projects saved before type folders inside: offer to start using them.
        self.by_type, bt_lay = _card(body, "HintNote")
        bt_row = QHBoxLayout()
        self.by_type_text = QLabel(
            "New files for this project land loose inside it. They can go into type folders "
            "instead, like 3D Models and Documents. Files already here stay put.",
            self.by_type,
        )
        self.by_type_text.setWordWrap(True)
        bt_row.addWidget(self.by_type_text, 1)
        bt_btn = _quiet_button("Sort by type inside", "New files go into type folders inside this project", self.by_type, "Primary")
        bt_btn.clicked.connect(lambda: self.tab.apply(lambda cfg: fd.set_project_by_type(cfg, self.path, True)))
        bt_row.addWidget(bt_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        bt_lay.addLayout(bt_row)
        self.by_type.hide()
        lay.addWidget(self.by_type)

        # Waiting in Downloads, grouped by the type folder each file goes into.
        self.wait_card, wait_lay = _card(body)
        wait_head = QHBoxLayout()
        self.wait_title = QLabel("Inside, sorted by type", self.wait_card)
        self.wait_title.setObjectName("CardTitle")
        wait_head.addWidget(self.wait_title)
        wait_head.addStretch(1)
        self.inside_label = QLabel("", self.wait_card)
        self.inside_label.setObjectName("Muted")
        wait_head.addWidget(self.inside_label)
        wait_lay.addLayout(wait_head)
        self.groups_host = QWidget(self.wait_card)
        self.groups = QVBoxLayout(self.groups_host)
        self.groups.setContentsMargins(0, 0, 0, 0)
        self.groups.setSpacing(6)
        wait_lay.addWidget(self.groups_host)
        self.wait_empty = QLabel("", self.wait_card)
        self.wait_empty.setObjectName("Muted")
        self.wait_empty.setWordWrap(True)
        wait_lay.addWidget(self.wait_empty)
        move_row = QHBoxLayout()
        move_row.addStretch(1)
        self.move_btn = _quiet_button("Move them in", "Move the files waiting in Downloads into this project", self.wait_card, "Primary")
        self.move_btn.clicked.connect(lambda: self.tab.fill_now(self.path))
        move_row.addWidget(self.move_btn)
        wait_lay.addLayout(move_row)
        lay.addWidget(self.wait_card)

        more = QHBoxLayout()
        more.setSpacing(8)
        btn_show = _quiet_button("Show in File Explorer", "Open this project's folder", body)
        btn_show.clicked.connect(lambda: self.tab.action_requested.emit("tree:open_explorer", self.path))
        btn_rm = _quiet_button("Remove project…", "Stop this project. Files inside are kept", body, "Danger")
        btn_rm.clicked.connect(lambda: self.tab.remove_folder(self.path))
        more.addWidget(btn_show)
        more.addWidget(btn_rm)
        more.addStretch(1)
        lay.addLayout(more)
        lay.addStretch(1)

    def _path_row(self, parent: QWidget, lay: QVBoxLayout, label: str) -> QLabel:
        row = QFrame(parent)
        row.setObjectName("PathRow")
        rl = QHBoxLayout(row)
        rl.setContentsMargins(12, 8, 12, 8)
        name = QLabel(label, row)
        name.setObjectName("PathLabel")
        name.setMinimumWidth(130)
        rl.addWidget(name)
        value = QLabel("", row)
        value.setWordWrap(True)
        rl.addWidget(value, 1)
        lay.addWidget(row)
        return value

    def show_conflict(self, active_rel: str, existing_rel: str, files: list[str]) -> None:
        """Mark done stopped: a folder with this name is already in Done. Offer no merge."""
        leaf = fd.norm_path(active_rel).split("\\")[-1]
        self._conflict_rel = fd.norm_path(existing_rel)
        self.conflict_title.setText(f"A folder named {leaf} already exists in Done")
        self.conflict_active.setText(fd.norm_path(active_rel).replace("\\", " › "))
        self.conflict_existing.setText(fd.norm_path(existing_rel).replace("\\", " › "))
        if files:
            shown = ", ".join(files[:5]) + ("…" if len(files) > 5 else "")
            self.conflict_files.setText(f"Already in that folder: {shown}")
        else:
            self.conflict_files.setText("That folder is empty, but it is kept as it is.")
        self.conflict.show()

    def clear_conflict(self) -> None:
        self.conflict.hide()
        self._conflict_rel = ""

    # -- header -------------------------------------------------------------
    def _project(self):  # noqa: ANN202
        return fd.project_at(self.tab.config(), self.path)

    def _parent_path(self) -> str:
        return "\\".join(fd.norm_path(self.path).split("\\")[:-1])

    def _on_title_edited(self, text: str) -> None:
        arch = fd.working_architecture(self.tab.config())
        _name, problem = fd.check_folder_name(arch, text, self._parent_path(), ignore_path=self.path)
        if not problem and fd.clean_name(text).lower() == "done" and fd.clean_name(text) != fd.norm_path(self.path).split("\\")[-1]:
            problem = "“Done” is where finished projects go. Pick another name."
        self.name_problem.setText(problem)
        self.name_problem.setVisible(bool(problem))

    def _commit_title(self) -> None:
        if not self.path:
            return
        leaf = fd.norm_path(self.path).split("\\")[-1]
        text = self.title.text()
        if fd.clean_name(text) == leaf:
            self.title.setText(leaf)
            self.name_problem.hide()
            return
        if not self.tab.apply(lambda cfg: fd.rename_folder(cfg, self.path, text)):
            self.title.setText(leaf)
            QTimer.singleShot(2600, self.name_problem.hide)

    def _toggle_done(self) -> None:
        project = self._project()
        if project is not None:
            self.tab.apply(lambda cfg, d=not project.done: fd.set_project_done(cfg, self.path, d))

    # -- words --------------------------------------------------------------
    def _word_chip(self, word: str) -> QPushButton:
        btn = QPushButton(_elide(f"“{word}”", 30), self.sentence_host)
        btn.setObjectName("Token")
        btn.setProperty("empty", "false")
        btn.setToolTip("Click to remove this word")
        btn.setAccessibleName(f"Word {word}")
        btn.setCursor(Qt.CursorShape.PointingHandCursor)

        def _menu() -> None:
            menu = QMenu(btn)
            act = menu.addAction(f"Remove “{word}”")
            project = self._project()
            act.setEnabled(bool(project and len(project.keywords) > 1))
            act.triggered.connect(lambda: self._set_words([w for w in (self._project().keywords if self._project() else []) if w != word]))
            menu.addAction("Add a word…").triggered.connect(self._add_word)
            menu.exec(btn.mapToGlobal(btn.rect().bottomLeft() + QPoint(0, 4)))

        btn.clicked.connect(_menu)
        return btn

    def _set_words(self, words: list[str]) -> None:
        self.tab.apply(lambda cfg: fd.set_project_words(cfg, self.path, words))

    def _add_word(self) -> None:
        text, ok = QInputDialog.getText(self, "Add a word", "Files with this word in the name go to this project:")
        project = self._project()
        if ok and text.strip() and project is not None:
            self._set_words([*project.keywords, *fixes.clean_words(text)])

    def _word(self, text: str) -> QLabel:
        lbl = QLabel(text, self.sentence_host)
        lbl.setObjectName("SentenceWord")
        lbl.setMinimumHeight(32)
        return lbl

    # -- refresh ------------------------------------------------------------
    def show_project(self, path: str) -> None:
        cfg = self.tab.config()
        project = fd.project_at(cfg, path)
        if project is None:
            return
        changed = fd.norm_path(path).lower() != fd.norm_path(self.path).lower()
        self.path = fd.norm_path(project.folder)
        self.crumb.setText("Projects  ›  Done" if project.done else "Projects")
        self.kind.setText("Project · Done" if project.done else "Project")
        missing = self.tab.is_missing(self.path)
        self.missing_pill.setVisible(missing)
        if missing:
            self.icon.setPixmap(make_vector_icon("folder_dashed", AMBER, 44).pixmap(44, 44))
        else:
            self.icon.setPixmap(make_vector_icon("folder", "#636366" if project.done else AMBER, 44).pixmap(44, 44))
        if not self.title.hasFocus() or changed:
            self.title.setText(fd.norm_path(project.folder).split("\\")[-1])
            self.name_problem.hide()
        if changed:
            self.clear_conflict()
        at_done = fd.norm_path(project.folder).lower() == fd.DONE_PATH.lower()
        self.done_name.setVisible(at_done and not project.done)
        self.done_btn.setEnabled(not at_done)
        self.done_btn.setText("Bring back" if project.done else "Mark done")
        self.done_btn.setToolTip(
            "Make this project catch new files again" if project.done else "Put this project away in Projects › Done"
        )
        _clear_layout(self.sentence)
        self.sentence.addWidget(self._word("Gets every file with"))
        for i, word in enumerate(project.keywords):
            if i:
                self.sentence.addWidget(self._word("or"))
            self.sentence.addWidget(self._word_chip(word))
        add = QPushButton("+", self.sentence_host)
        add.setObjectName("Token")
        add.setProperty("empty", "true")
        add.setToolTip("Add another word")
        add.setAccessibleName("Add a word")
        add.clicked.connect(self._add_word)
        self.sentence.addWidget(add)
        self.sentence.addWidget(self._word("in its name, whatever the type."))
        if project.done:
            self.note.setText(
                "Done projects stop catching new files. What is already inside stays where it is, "
                f"in Projects › Done › {project.name}."
            )
        else:
            self.note.setText(
                "Projects come first: a file with one of these words comes here, not to its type folder. "
                + ("Inside, it goes into the same type folders as the rest of Downloads." if project.by_type else "")
            )
        self.by_type.setVisible(not project.done and not project.by_type)
        self.refresh_preview()
        if changed:
            fade_in(self.sentence_card, 180)

    def refresh_preview(self) -> None:
        project = self._project()
        if project is None:
            return
        _clear_layout(self.groups)
        groups: dict[str, list[str]] = {}
        base = fd.norm_path(project.folder).lower()
        for cand, dec in self.tab._route_all():  # noqa: SLF001 - same screen
            dest = self.tab._dest_folder(dec)  # noqa: SLF001
            if dest.lower() == base or dest.lower().startswith(base + "\\"):
                inner = dest[len(base) + 1 :] if len(dest) > len(base) else ""
                groups.setdefault(inner or "Loose in the project", []).append(cand.filename)
        waiting = sum(len(v) for v in groups.values())
        for name in sorted(groups, key=str.lower):
            files = groups[name]
            row = QHBoxLayout()
            row.setSpacing(10)
            ico = QLabel(self.groups_host)
            ico.setPixmap(make_vector_icon("folder", "#64B5FF", 16).pixmap(16, 16))
            row.addWidget(ico, 0, Qt.AlignmentFlag.AlignTop)
            title = QLabel(name, self.groups_host)
            title.setObjectName("CardTitle")
            title.setMinimumWidth(110)
            row.addWidget(title, 0, Qt.AlignmentFlag.AlignTop)
            shown = ", ".join(files[:6]) + (f", +{len(files) - 6} more" if len(files) > 6 else "")
            lbl = QLabel(shown, self.groups_host)
            lbl.setObjectName("Muted")
            lbl.setWordWrap(True)
            row.addWidget(lbl, 1)
            holder = QWidget(self.groups_host)
            holder.setLayout(row)
            self.groups.addWidget(holder)
        self.groups_host.setVisible(bool(groups))
        self.wait_title.setText(f"Waiting in Downloads to go here  ·  {waiting}" if waiting else "Inside, sorted by type")
        if project.done:
            empty = "Nothing new comes here while the project is done."
        else:
            empty = "No files with these words in Downloads right now. They'll land here as they download."
        self.wait_empty.setText(empty)
        self.wait_empty.setVisible(not groups)
        self.move_btn.setVisible(bool(waiting))
        self.move_btn.setText("Move them in" if waiting != 1 else "Move it in")
        inside = self.tab.files_inside(self.path)
        self.inside_label.setText(f"{inside} file{'s' if inside != 1 else ''} already inside" if inside else "")


class _OtherPage(QWidget):
    """Everything else: files no folder asked for."""

    def __init__(self, tab: FoldersTab) -> None:
        super().__init__(tab)
        self.tab = tab
        lay = QVBoxLayout(self)
        lay.setContentsMargins(28, 22, 28, 22)
        lay.setSpacing(14)
        title = QLabel("Everything else", self)
        title.setStyleSheet("font-size: 24px; font-weight: 700;")
        lay.addWidget(title)
        sub = QLabel("Files that none of your folders asked for.", self)
        sub.setObjectName("Muted")
        lay.addWidget(sub)
        card, cl = _card(self)
        self.r_other = QRadioButton("Put them in an “Other” folder", card)
        self.r_leave = QRadioButton("Leave them in Downloads", card)
        self.group = QButtonGroup(self)
        self.group.addButton(self.r_other)
        self.group.addButton(self.r_leave)
        cl.addWidget(self.r_other)
        cl.addWidget(self.r_leave)
        self.r_other.toggled.connect(lambda on: on and self._set_mode("other"))
        self.r_leave.toggled.connect(lambda on: on and self._set_mode("leave"))
        lay.addWidget(card)
        self.count = QLabel("", self)
        self.count.setObjectName("Muted")
        lay.addWidget(self.count)
        # Teach a folder a type straight from Other: the waiting files move with it.
        self.teach_card, tl = _card(self, "ClashNote")
        self.teach_text = QLabel("", self.teach_card)
        self.teach_text.setWordWrap(True)
        tl.addWidget(self.teach_text)
        teach_row = QHBoxLayout()
        self.teach_pick = _quiet_button("Choose a folder…", "Pick the folder that should get these files", self.teach_card)
        self.teach_pick.clicked.connect(self._pick_teach_folder)
        teach_row.addWidget(self.teach_pick)
        teach_row.addStretch(1)
        tl.addLayout(teach_row)
        self.teach_card.hide()
        self._teach_ext = ""
        lay.addWidget(self.teach_card)
        lay.addStretch(1)

    def _refresh_teach(self) -> None:
        waiting = self.tab.other_types()
        ext, n = max(waiting.items(), key=lambda kv: kv[1]) if waiting else ("", 0)
        self._teach_ext = ext
        self.teach_card.setVisible(bool(ext) and n >= 1)
        if ext:
            self.teach_text.setText(
                f"{n} {ext} file{'s are' if n != 1 else ' is'} waiting in Other because no folder takes {ext} yet. "
                f"Which folder should get {ext} files? They move there right away, with Undo."
            )
            self.teach_pick.setText(f"Send {ext} files to…")

    def _pick_teach_folder(self) -> None:
        ext = self._teach_ext
        if not ext:
            return
        other = fd.norm_path(self.tab.config().default_folder).lower()
        folders = [f for f in self.tab.move_targets() if f.lower() != other]

        def _go(dest: str) -> None:
            cues = fd.folder_cues(self.tab.config(), dest)
            if ext in cues.extensions:
                return
            cues.extensions = [*cues.extensions, ext]
            self.tab.apply(lambda cfg: fd.set_cues(cfg, dest, cues))

        folder_menu(self, folders, "", _go).exec(self.teach_pick.mapToGlobal(self.teach_pick.rect().bottomLeft()))

    def refresh(self) -> None:
        self._refresh_teach()
        cfg = self.tab.config()
        for b in (self.r_other, self.r_leave):
            b.blockSignals(True)
        self.r_other.setChecked(cfg.fallback_mode == "other")
        self.r_leave.setChecked(cfg.fallback_mode == "leave")
        for b in (self.r_other, self.r_leave):
            b.blockSignals(False)
        n = self.tab.fallback_count()
        self.count.setText(f"{n} file{'s' if n != 1 else ''} in Downloads would go here right now." if n else "")

    def _set_mode(self, mode: str) -> None:
        cfg = copy.deepcopy(self.tab.config())
        if cfg.fallback_mode == mode:
            return
        cfg.fallback_mode = mode
        self.tab.commit(cfg, "Everything else: " + ("put in “Other”" if mode == "other" else "left in Downloads"))


class _ListPage(QWidget):
    """Shared layout for Duplicates and Waiting."""

    def __init__(self, tab: FoldersTab, title: str, subtitle: str) -> None:
        super().__init__(tab)
        self.tab = tab
        lay = QVBoxLayout(self)
        lay.setContentsMargins(28, 22, 28, 22)
        lay.setSpacing(10)
        t = QLabel(title, self)
        t.setStyleSheet("font-size: 24px; font-weight: 700;")
        lay.addWidget(t)
        self.sub = QLabel(subtitle, self)
        self.sub.setObjectName("Muted")
        self.sub.setWordWrap(True)
        lay.addWidget(self.sub)
        self.list = QListWidget(self)
        self.list.setObjectName("PageList")
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        lay.addWidget(self.list, 1)
        self.empty = QLabel("Nothing here. Nice and tidy.", self)
        self.empty.setObjectName("Muted")
        # Takes the room the hidden list leaves, so the page doesn't spread out.
        lay.addWidget(self.empty, 1, Qt.AlignmentFlag.AlignTop)
        self.actions_host = QWidget(self)
        self.actions = FlowLayout(self.actions_host, spacing=8)
        lay.addWidget(self.actions_host)


class _DuplicatesPage(_ListPage):
    def __init__(self, tab: FoldersTab) -> None:
        super().__init__(tab, "Duplicates", "Files you downloaded twice. The second copy waits here until you choose.")
        self.items: list[dict[str, Any]] = []
        self.b_both = _quiet_button("Keep both", "Put the copy next to the original", self.actions_host)
        self.b_new = _quiet_button("Keep the new one", "Send the older copy to the Recycle Bin", self.actions_host)
        self.b_old = _quiet_button("Keep the old one", "Send the new copy to the Recycle Bin", self.actions_host)
        for b in (self.b_both, self.b_new, self.b_old):
            self.actions.addWidget(b)
        self.b_both.clicked.connect(lambda: self._resolve("both"))
        self.b_new.clicked.connect(lambda: self._resolve("new"))
        self.b_old.clicked.connect(lambda: self._resolve("old"))
        self.list.currentRowChanged.connect(lambda _r: self._sync())

    def load(self, items: list[dict[str, Any]]) -> None:
        self.items = list(items)
        self.list.clear()
        for d in self.items:
            where = str(d.get("existing_rel_path") or d.get("existing_path") or "")
            it = QListWidgetItem(f"{d.get('name', '')}\n      Same as {where}")
            self.list.addItem(it)
        self.empty.setVisible(not self.items)
        self.list.setVisible(bool(self.items))
        if self.items:
            self.list.setCurrentRow(0)
        self._sync()

    def _sync(self) -> None:
        ok = 0 <= self.list.currentRow() < len(self.items)
        self.actions_host.setVisible(bool(self.items))
        for b in (self.b_both, self.b_new, self.b_old):
            b.setEnabled(ok)

    def _resolve(self, how: str) -> None:
        row = self.list.currentRow()
        if not (0 <= row < len(self.items)):
            return
        dup = self.items[row]
        svc = self.tab.service
        if how != "both":
            gone = "older copy" if how == "new" else "new copy"
            ans = QMessageBox.question(self, "Recycle a copy", f"Send the {gone} of “{dup.get('name')}” to the Recycle Bin?")
            if ans != QMessageBox.StandardButton.Yes:
                return
        fn = {
            "both": svc.keep_both_duplicate,
            "new": svc.replace_duplicate_with_new,
            "old": svc.delete_duplicate_and_locate_old,
        }[how]
        self.tab.run_action(
            lambda _report: fn(dup["path"], dup["existing_path"]),
            lambda _res: self.tab.reload_handled(),
            "Sorting out the duplicate…",
        )


class _WaitingPage(_ListPage):
    def __init__(self, tab: FoldersTab) -> None:
        super().__init__(
            tab,
            "Waiting",
            "3D print files wait in Downloads for a few days so your slicer can still find them.",
        )
        self.paths: list[Path] = []
        row = QHBoxLayout()
        lbl = QLabel("Hold 3D print files", self)
        row.addWidget(lbl, 1)
        self.hold = MacToggle("", self)
        self.hold.setAccessibleName("Hold 3D print files")
        self.hold.setToolTip("Keep new .3mf files in Downloads for a few days before sorting")
        self.hold.clicked.connect(self._set_hold)
        row.addWidget(self.hold)
        self.layout().insertLayout(2, row)
        self.b_now = _quiet_button("File them now", "Sort the waiting files right away", self.actions_host, "Primary")
        self.b_now.clicked.connect(self._file_now)
        self.actions.addWidget(self.b_now)

    def load(self, paths: list[Path]) -> None:
        cfg = self.tab.config()
        self.hold.blockSignals(True)
        self.hold.setChecked(bool(cfg.hold_3mf_enabled))
        self.hold.blockSignals(False)
        self.sub.setText(
            f"3D print files wait in Downloads for {cfg.hold_3mf_days} days so your slicer can still find them. "
            "When a file moves, Bambu Studio and OrcaSlicer are told where it went."
        )
        self.paths = list(paths)
        self.list.clear()
        for p in self.paths:
            self.list.addItem(QListWidgetItem(p.name))
        self.empty.setVisible(not self.paths)
        self.list.setVisible(bool(self.paths))
        self.actions_host.setVisible(bool(self.paths))

    def _set_hold(self, on: bool) -> None:
        cfg = copy.deepcopy(self.tab.config())
        cfg.hold_3mf_enabled = bool(on)
        self.tab.commit(cfg, "3D print files will wait" if on else "3D print files are sorted right away")

    def _file_now(self) -> None:
        svc = self.tab.service
        self.tab.run_action(
            lambda report: svc.file_held_3mf_now(on_progress=report),
            lambda _res: self.tab.reload_handled(),
            "Filing waiting files…",
        )


# ``match_type`` of a file that stays because of an Adobe project.
PROJECT_HOLD = "project-hold"


def _route_files(
    files: list[FileCandidate],
    waiting: list[Path],
    cfg: Config,
    project_hold: Callable[[Path, RouteDecision, Config], str],
) -> list[tuple[FileCandidate, RouteDecision]]:
    """Work out where each loose file goes. ``waiting`` files stay put for the slicer, and
    ``project_hold`` says why a file has to stay for an Adobe project."""
    held = {str(p) for p in waiting}
    out: list[tuple[FileCandidate, RouteDecision]] = []
    for cand in files:
        dec = evaluate(cand, cfg, include_trace=False)
        if str(cand.path) in held:
            dec = RouteDecision("leave", dec.relative_dest, "Waiting a few days for your slicer", "3MF Hold", "hold")
        elif dec.action == "move" and cand.path is not None:
            why = project_hold(cand.path, dec, cfg)
            if why:
                dec = RouteDecision("leave", dec.relative_dest, why, "Adobe project", PROJECT_HOLD)
        out.append((cand, dec))
    return out


def walk_download_folders(root: Path) -> dict[str, str]:
    """Every real folder in ``root`` (lower-case path -> path), as the sidebar mirrors them.

    Hidden folders (a leading ``.``, ``$`` or ``~``, such as ``.staging``) are left out,
    and the walk stops at ``MIRROR_DEPTH`` levels or ``MIRROR_LIMIT`` folders.
    """
    out: dict[str, str] = {}
    todo: list[tuple[Path, str, int]] = [(root, "", 0)]
    while todo and len(out) < MIRROR_LIMIT:
        here, rel_here, depth = todo.pop()
        if depth >= MIRROR_DEPTH:
            continue
        try:
            subs = [e for e in os.scandir(here) if e.is_dir(follow_symlinks=False)]
        except OSError:
            continue
        for e in subs:
            if e.name.startswith((".", "$", "~")):
                continue
            rel_e = f"{rel_here}\\{e.name}" if rel_here else e.name
            out[rel_e.lower()] = rel_e
            todo.append((Path(e.path), rel_e, depth + 1))
    return out


class _UnlistedPage(QWidget):
    """A plain folder in Downloads that nothing is sorted into: show it, and offer what to do."""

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
        icon.setPixmap(make_vector_icon("folder", "#64B5FF", 44).pixmap(44, 44))
        icon.setFixedSize(48, 48)
        head.addWidget(icon, 0, Qt.AlignmentFlag.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(2)
        crumb_row = QHBoxLayout()
        crumb_row.setSpacing(8)
        self.crumb = QLabel("", self)
        self.crumb.setObjectName("Breadcrumb")
        crumb_row.addWidget(self.crumb)
        crumb_row.addStretch(1)
        col.addLayout(crumb_row)
        self.title = QLabel("", self)
        self.title.setObjectName("UnlistedTitle")
        col.addWidget(self.title)
        head.addLayout(col, 1)
        lay.addLayout(head)

        card, cl = _card(self)
        self.text = QLabel("", card)
        self.text.setWordWrap(True)
        cl.addWidget(self.text)
        add_row = QHBoxLayout()
        self.btn_add = _quiet_button(
            "Sort files here too", "Keep this folder as it is and choose which new files should land here", card, "Primary"
        )
        self.btn_add.clicked.connect(lambda: self.tab.add_unlisted(self.path))
        add_row.addWidget(self.btn_add)
        self.btn_project = _quiet_button(
            "Make this a project…", "Move this folder, with everything inside, into Projects", card
        )
        self.btn_project.clicked.connect(lambda: self.tab.make_project_from(self.path))
        add_row.addWidget(self.btn_project)
        add_row.addStretch(1)
        cl.addLayout(add_row)
        lay.addWidget(card)

        move, ml = _card(self)
        mt = QLabel("Or move its files into one of your folders", move)
        mt.setObjectName("CardTitle")
        ml.addWidget(mt)
        self.move_note = QLabel("", move)
        self.move_note.setObjectName("Muted")
        self.move_note.setWordWrap(True)
        ml.addWidget(self.move_note)
        move_row = QHBoxLayout()
        self.target = QComboBox(move)
        self.target.setAccessibleName("Folder to move the files into")
        self.target.setToolTip("Folder to move the files into")
        self.target.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.target.setMinimumContentsLength(18)
        move_row.addWidget(self.target, 1)
        self.btn_move = _quiet_button("Move its files", "Move every file in this folder into the folder you picked", move)
        self.btn_move.clicked.connect(lambda: self.tab.move_unlisted(self.path, str(self.target.currentData() or "")))
        move_row.addWidget(self.btn_move)
        ml.addLayout(move_row)
        lay.addWidget(move)
        lay.addStretch(1)

    def show_unlisted(self, path: str) -> None:
        self.path = fd.norm_path(path)
        parts = self.path.split("\\")
        self.title.setText(parts[-1])
        self.crumb.setText(_crumb("\\".join(parts[:-1])))
        n = self.tab.files_inside(self.path)
        where = _crumb("\\".join(parts[:-1])) if len(parts) > 1 else "Downloads"
        self.text.setText(
            f"A folder in {where} with {n} file{'s' if n != 1 else ''} directly inside. "
            "Only files you put here yourself: nothing is sorted here on its own, and nothing here moves unless you choose."
        )
        self.target.clear()
        suggested = self.tab.suggested_target(self.path)
        for target in self.tab.unlisted_targets(self.path):
            label = _crumb(target) + ("  (same name)" if target == suggested else "")
            self.target.addItem(label, target)
        if suggested:
            self.target.setCurrentIndex(max(0, self.target.findData(suggested)))
        self.btn_move.setEnabled(self.target.count() > 0)
        self.move_note.setText(
            "Files keep their names and any folders inside come along. Nothing is replaced, and you can undo it."
        )


class _EmptyPage(QWidget):
    def __init__(self, tab: FoldersTab) -> None:
        super().__init__(tab)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(40, 40, 40, 40)
        lay.addStretch(1)
        icon = QLabel(self)
        icon.setPixmap(make_vector_icon("folder", "#3A3A3C", 64).pixmap(64, 64))
        lay.addWidget(icon, 0, Qt.AlignmentFlag.AlignHCenter)
        self.text = QLabel("Pick a folder on the left to see what goes in it.", self)
        self.text.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.text.setWordWrap(True)
        self.text.setStyleSheet("font-size: 15px; color: #98989D;")
        lay.addWidget(self.text)
        row = QHBoxLayout()
        row.addStretch(1)
        self.b_start = _quiet_button(
            "Use my existing folders", "Sort into the folders already in your Downloads", self, "Primary"
        )
        self.b_start.clicked.connect(lambda: tab.use_existing_folders())
        self.b_new = _quiet_button("New folder", "Make an empty folder", self)
        self.b_new.clicked.connect(lambda: tab.new_folder(""))
        row.addWidget(self.b_new)
        row.addWidget(self.b_start)
        row.addStretch(1)
        lay.addLayout(row)
        lay.addStretch(2)

    def set_has_folders(self, has: bool) -> None:
        self.text.setText(
            "Pick a folder on the left to see what goes in it."
            if has
            else "You have no folders yet. Make one, or use the folders already in your Downloads."
        )
        self.b_start.setVisible(not has)


# ---------------------------------------------------------------------------
# The tab
# ---------------------------------------------------------------------------
@dataclass
class FolderOperation:
    """One edit on the Folders screen: its settings before, and the move batches it made."""

    op_id: str
    message: str
    before: Config
    batches: list[str] = field(default_factory=list)
    pending: bool = False  # its disk work has not finished yet
    undo_requested: bool = False  # Undo was pressed while the disk work ran
    undo_asked: bool = False  # and the person had already agreed to move files a project uses
    undone: bool = False
    created_at: float = field(default_factory=time.time)
    # Folders this edit moved away from: Undo brings them back, so the list keeps them.
    restores: set[str] = field(default_factory=set)
    # Empty folders this edit removed (deepest first): Undo makes them again.
    recreate: list[str] = field(default_factory=list)
    # False for an edit that changed no settings: Undo then leaves the settings alone.
    settings: bool = True
    after: Config | None = None  # the settings this edit made
    on_finished: Callable[[dict[str, Any]], None] | None = None  # told once an Undo has put the files back


BUSY_UNDO = "Still working on something else. Press Undo again when it has finished."


class FoldersTab(QWidget):
    """The Folders screen. See the module docstring."""

    config_committed = Signal(object)  # Config
    action_requested = Signal(str, str)
    teach_move_requested = Signal(Path, str)
    disk_change_requested = Signal(object)  # folder_designer.Change
    notice = Signal(str, object)  # (message, undo callable or None)
    tidy_requested = Signal()
    tidy_plan_requested = Signal(object)  # {file path: folder} checked in the Tidy review
    refile_requested = Signal(object, str, str)  # ([paths], folder, original folder)
    # The page after the welcome. The window runs these and answers on ``page_first``.
    first_move_requested = Signal(object)  # {file path: folder} agreed to in the welcome
    first_undo_requested = Signal(str)  # that move's batch id
    first_file_undo_requested = Signal(object)  # the first download's move record
    recycle_requested = Signal(object)  # [paths] in Downloads to send to the Recycle Bin, after a question
    easter_egg = Signal(str)  # a hidden word typed in the tester (see sorty_skins.tester_egg)
    _scan_ready = Signal(object)
    _folder_event = Signal()  # sent from the watcher thread; handled on the main thread

    def __init__(
        self,
        service,  # noqa: ANN001
        parent: QWidget | None = None,
        *,
        run_service_action: Callable[..., None] | None = None,
    ) -> None:
        super().__init__(parent)
        self.service = service
        self._run_service_action = run_service_action
        self._loose: list[FileCandidate] = []
        self._inside_counts: dict[str, int] = {}
        self._recent: dict[str, list[str]] = {}
        self._strays: dict[str, int] = {}
        self._checks: list[fd.NameCheck] = []
        self._other_types: dict[str, int] = {}
        self._missing: set[str] = set()
        self._leftover: set[str] = set()
        self._disk_dirs: dict[str, str] = {}
        # Keep the sidebar in step with Downloads: the watcher reports folders made,
        # removed or renamed (a short pause gathers a burst into one look), with a slow
        # timer and a look whenever the screen shows again as a safety net.
        self._watch_running = False
        self._watch_timer = QTimer(self)
        self._watch_timer.setInterval(WATCH_FALLBACK_MS)
        self._watch_timer.timeout.connect(self.check_disk_folders)
        self._watch_timer.start()
        self._folder_delay = QTimer(self)
        self._folder_delay.setSingleShot(True)
        self._folder_delay.setInterval(FOLDER_EVENT_DELAY_MS)
        self._folder_delay.timeout.connect(self._on_folders_changed)
        self._folder_event.connect(self._folder_delay.start)
        add_listener = getattr(service, "add_folder_listener", None)
        if callable(add_listener):
            listener = self._from_watcher
            add_listener(listener)
            remove = getattr(service, "remove_folder_listener", None)
            if callable(remove):
                self.destroyed.connect(lambda *_a, fn=listener, rm=remove: rm(fn))
        self._leftover_for: object = None
        self._missing_when_listed: set[str] = set()  # so a look at Downloads knows if the list is out of date
        self._scanned = False
        # Where each loose file goes, and the settings that answer was worked out with.
        self._decisions: list[tuple[FileCandidate, RouteDecision]] | None = None
        self._decisions_for: Config | None = None
        self._places_there: set[str] = set()  # "right away" places outside Downloads that can be reached
        self._dupes: list[dict[str, Any]] = []
        self._waiting: list[Path] = []
        self._selected = ""
        self._page = PAGE_EMPTY
        self._scan_running = False
        self._scan_again = False
        self._suggestions: list[dict] = []
        self.last_undo: Callable[[], None] | None = None
        # Edits with their own Undo. The ones that moved files are kept over a restart.
        self._ops: dict[str, FolderOperation] = {e["op_id"]: FolderOperation(**e) for e in folder_edits.load(service.paths.data_dir)}
        self._welcome_running = False
        self.is_busy: Callable[[], bool] = lambda: False  # the window says when files are moving
        self.setStyleSheet(_STYLE)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        split = QSplitter(Qt.Orientation.Horizontal, self)
        split.setChildrenCollapsible(False)
        split.setHandleWidth(1)
        root.addWidget(split, 1)

        # Sidebar ---------------------------------------------------------
        side = QFrame(split)
        side.setObjectName("FoldersSidebar")
        side.setMinimumWidth(220)
        side.setMaximumWidth(380)
        sl = QVBoxLayout(side)
        sl.setContentsMargins(12, 12, 12, 10)
        sl.setSpacing(6)
        # One search field: typing narrows the folder list, and a file name like
        # invoice.pdf also says where that file would go.
        self.tester = QLineEdit(side)
        self.tester.setObjectName("TesterField")
        self.tester.setPlaceholderText("Search folders or a file name")
        self.tester.setToolTip(
            "Type part of a folder name to find it, part of a file name to find where it went, "
            "or a file name like invoice.pdf to see where a new one would go (Ctrl+Shift+Space)"
        )
        self.tester.setAccessibleName("Search folders or a file name")
        self.tester.setClearButtonEnabled(True)
        self.tester.textChanged.connect(self._on_tester)
        sl.addWidget(self.tester)
        self.tester_result = QPushButton("", side)
        self.tester_result.setObjectName("SideRow")
        self.tester_result.setToolTip("Open this folder")
        self.tester_result.setAccessibleName("Tester result")
        self.tester_result.clicked.connect(self._open_tester_folder)
        self.tester_result.hide()
        self.tester_reason = QLabel("", side)
        self.tester_reason.setObjectName("TesterResult")
        self.tester_reason.setWordWrap(True)
        self.tester_reason.setTextFormat(Qt.TextFormat.RichText)
        self.tester_reason.hide()
        sl.addWidget(self.tester_result)
        sl.addWidget(self.tester_reason)
        self._tester_dest = ""
        # Files already sorted with that name, from the move history.
        self.sorted_box = QWidget(side)
        self.sorted_box.setAccessibleName("Already sorted")
        sorted_lay = QVBoxLayout(self.sorted_box)
        sorted_lay.setContentsMargins(0, 4, 0, 0)
        sorted_lay.setSpacing(2)
        self.sorted_title = QLabel("Already sorted", self.sorted_box)
        self.sorted_title.setObjectName("SectionLabel")
        sorted_lay.addWidget(self.sorted_title)
        self.sorted_rows: list[QPushButton] = []
        self._sorted_labels: dict[QPushButton, tuple[QLabel, QLabel]] = {}
        for _ in range(SORTED_SEARCH_ROWS):
            btn = QPushButton("", self.sorted_box)
            btn.setObjectName("SideRow")
            btn.setMinimumHeight(40)
            two = QVBoxLayout(btn)
            two.setContentsMargins(8, 4, 8, 4)
            two.setSpacing(0)
            labels = []
            for name in ("SideRowTitle", "SideRowSub"):
                lab = QLabel("", btn)
                lab.setObjectName(name)
                lab.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
                two.addWidget(lab)
                labels.append(lab)
            self._sorted_labels[btn] = (labels[0], labels[1])
            btn.setToolTip("Show in folder")
            btn.setAccessibleName("Show a sorted file in its folder")
            btn.clicked.connect(lambda _=False, b=btn: self._show_sorted(str(b.property("path") or "")))
            btn.hide()
            sorted_lay.addWidget(btn)
            self.sorted_rows.append(btn)
        self.sorted_box.hide()
        sl.addWidget(self.sorted_box)
        self._sorted_query = ""
        self._sorted_delay = QTimer(self)
        self._sorted_delay.setSingleShot(True)
        self._sorted_delay.setInterval(SORTED_SEARCH_DELAY_MS)
        self._sorted_delay.timeout.connect(self._look_up_sorted)

        # New folder is the + on the Folders heading in the list. This hidden button
        # keeps the action for code and tests; Ctrl+Shift+N opens it from the keyboard.
        self.btn_new = _quiet_button("+", "New folder", side, "SideTool")
        self.btn_new.setAccessibleName("New folder")
        self.btn_new.clicked.connect(self._open_new_menu)
        self.btn_new.hide()
        self._new_shortcut = QShortcut(QKeySequence("Ctrl+Shift+N"), self)
        self._new_shortcut.activated.connect(self._open_new_menu)
        sl.addSpacing(4)

        self.tree = _FolderTree(side)
        self.tree.can_drop = self._can_drop
        self.tree.move_requested.connect(self.move_folder)
        self.tree.menu_requested.connect(self._open_folder_menu)
        self.tree.currentItemChanged.connect(self._on_tree_current)
        self.tree.itemClicked.connect(self._on_tree_clicked)
        self.tree.drag_state_changed.connect(self._on_drag_state)
        self.tree.hover_target_changed.connect(self._on_drag_target)
        sl.addWidget(self.tree, 1)
        self.drag_banner = QLabel("", side)
        self.drag_banner.setObjectName("DragBanner")
        self.drag_banner.setWordWrap(True)
        self.drag_banner.hide()
        sl.addWidget(self.drag_banner)
        self.drop_top = _TopDropZone(self.tree, side)
        self.drop_top.hide()
        sl.addWidget(self.drop_top)
        self.drag_tip = QLabel("Tip: drag a folder onto another to put it inside. Right-click for more.", side)
        self.drag_tip.setObjectName("TesterResult")
        self.drag_tip.setWordWrap(True)
        sl.addWidget(self.drag_tip)
        self._tip_wanted = True
        # The tip shows the first time only. It stays for this visit, then never again.
        self._tip_this_visit = not bool(getattr(service.config, "folder_tip_seen", False))
        self._just_made: set[str] = set()  # lower-case paths of folders made from this screen
        self.btn_checkup = _quiet_button(
            "Check my folders", "Look for ways to make your folders easier to use. Nothing moves until you say so.", side
        )
        self.btn_checkup.clicked.connect(self.open_checkup)
        sl.addWidget(self.btn_checkup)
        from download_sorter.ui.folders.places import PlacesSection

        self._selected_place = ""
        self.places = PlacesSection(side)
        self.places.place_clicked.connect(self.open_place)
        self.places.add_clicked.connect(self.add_place)
        self.places.ready_clicked.connect(self.open_ready)
        sl.addWidget(self.places)
        self._ready: list[Any] = []
        self._ready_running = False

        split.addWidget(side)

        # Detail + tray ---------------------------------------------------
        right = QWidget(split)
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(0)
        self.stack = QStackedWidget(right)
        self.page_folder = _FolderPage(self)
        self.page_other = _OtherPage(self)
        self.page_dupes = _DuplicatesPage(self)
        self.page_wait = _WaitingPage(self)
        self.page_empty = _EmptyPage(self)
        self.page_project = _ProjectPage(self)
        self.page_unlisted = _UnlistedPage(self)
        from download_sorter.ui.folders.places import PlacePage

        self.page_place = PlacePage(self)
        from download_sorter.ui.folders.first_steps import FirstStepsPage

        self.page_first = FirstStepsPage(self)
        self.page_first.open_downloads.connect(self._open_downloads)
        self.page_first.put_back.connect(self.first_undo_requested)
        self.page_first.show_files.connect(self._show_first_files)
        self.page_first.show_file.connect(self._show_sorted)
        self.page_first.pick_folder.connect(self._pick_for_first_download)
        self.page_first.undo_file.connect(self.first_file_undo_requested)
        self.page_first.done.connect(self._leave_first_steps)
        for p in (
            self.page_folder,
            self.page_other,
            self.page_dupes,
            self.page_wait,
            self.page_empty,
            self.page_project,
            self.page_unlisted,
            self.page_place,
            self.page_first,
        ):
            self.stack.addWidget(p)
        self.stack.setCurrentIndex(PAGE_EMPTY)
        rl.addWidget(self.stack, 1)

        self.tray = QFrame(right)
        self.tray.setObjectName("Tray")
        tl = QVBoxLayout(self.tray)
        tl.setContentsMargins(16, 6, 16, 8)
        tl.setSpacing(4)
        th = QHBoxLayout()
        self.tray_toggle = _quiet_button("▸  Still in Downloads", "Show the files still loose in Downloads", self.tray, "Disclosure")
        self.tray_toggle.clicked.connect(self._toggle_tray)
        th.addWidget(self.tray_toggle)
        # 3D print files held for the slicer are in Downloads, so they are shown here.
        self.btn_waiting = _quiet_button("", "3D print files wait here a few days so your slicer can find them", self.tray, "LinkButton")
        self.btn_waiting.setAccessibleName("Waiting for your slicer")
        self.btn_waiting.clicked.connect(lambda: self.show_page(PAGE_WAITING))
        self.btn_waiting.hide()
        th.addWidget(self.btn_waiting)
        th.addStretch(1)
        self.btn_tidy = _quiet_button("Tidy", "See where each file goes, then move them", self.tray, "Primary")
        self.btn_tidy.clicked.connect(self.review_and_tidy)
        th.addWidget(self.btn_tidy)
        tl.addLayout(th)
        self.tray_list = QListWidget(self.tray)
        self.tray_list.setObjectName("TrayList")
        self.tray_list.setMaximumHeight(150)
        self.tray_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tray_list.customContextMenuRequested.connect(self._open_tray_menu)
        self.tray_list.itemActivated.connect(lambda it: self._open_tray_menu_for(it))
        self.tray_list.setAccessibleName("Files still in Downloads")
        self.tray_list.hide()
        tl.addWidget(self.tray_list)
        self.tray_tip = QLabel("Right-click a file to put it somewhere and teach the app.", self.tray)
        self.tray_tip.setObjectName("TesterResult")
        self.tray_tip.hide()
        tl.addWidget(self.tray_tip)
        rl.addWidget(self.tray)
        split.addWidget(right)
        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)
        split.setSizes([270, 760])

        self._scan_ready.connect(self._on_scan_ready)
        self.refresh()
        self._select_first_folder()
        QTimer.singleShot(40, self._first_look)

    # ------------------------------------------------------------------
    # Plumbing
    # ------------------------------------------------------------------
    def config(self) -> Config:
        return self.service.config

    def _on_drag_state(self, dragging: bool) -> None:
        if dragging:
            # They found dragging on their own: the tip has done its job.
            self._tip_this_visit = False
        self._sync_drag_tip()
        src = self.tree.drag_path()
        on_top = bool(src) and "\\" not in fd.norm_path(src)
        self.drop_top.setVisible(dragging and not on_top)
        self.drag_banner.setVisible(dragging)
        if dragging:
            self._on_drag_target("")

    def _on_drag_target(self, target: str) -> None:
        src = self.tree.drag_path()
        if not src:
            return
        name = fd.norm_path(src).split("\\")[-1]
        if target:
            dest = fd.norm_path(target).split("\\")[-1]
            self.drag_banner.setText(f"Let go to put “{name}” inside “{dest}”.")
        else:
            self.drag_banner.setText(f"Drop “{name}” on a folder to put it inside.")

    def run_action(self, work: Callable[..., Any], on_done: Callable[[Any], None], busy: str) -> None:
        if self._run_service_action is not None:
            self._run_service_action(work, on_done, busy, pass_progress=True, finish_text="Done")
            return
        run_async(work, on_done, parent=self, pass_progress=True)

    def commit(self, cfg: Config, message: str, *, change: fd.Change | None = None) -> None:
        """Save ``cfg`` and show ``message`` with an Undo that belongs to this edit only.

        Undo puts back this edit's settings and the files this edit moved (its own
        batches, known once its disk work finished), never another edit's moves. A
        project folder move saves the settings only after the folder has moved.
        """
        op = FolderOperation(
            op_id=uuid.uuid4().hex[:12], message=message, before=copy.deepcopy(self.service.config), after=copy.deepcopy(cfg)
        )
        self._ops[op.op_id] = op
        has_disk = bool(change and (change.disk_moves or change.disk_removals or change.all_fill_paths() or change.project_move))
        if change is not None:
            made = [*change.all_fill_paths(), *(new for _old, new in change.disk_moves)]
            if change.selected_path:
                made.append(change.selected_path)
            self._just_made |= {fd.norm_path(p).lower() for p in made if p}
            op.restores = {fd.norm_path(old).lower() for old, _new in change.disk_moves if old}
        if change is not None:
            change.op_id = op.op_id
        if has_disk:
            op.pending = True
        if change is not None and change.project_move:
            # The window saves ``change.config`` once the folder has really moved.
            self.last_undo = self.undo_for(op.op_id)
            self.disk_change_requested.emit(change)
            self.refresh()
            return
        self.config_committed.emit(cfg)
        if has_disk:
            self.disk_change_requested.emit(change)

        def _undo() -> None:
            self.undo_operation(op.op_id)

        self.last_undo = _undo
        self.notice.emit(message, _undo)
        self.refresh()

    def show_archive_conflict(self, active_rel: str, existing_rel: str, files: list[str]) -> None:
        self._selected = fd.norm_path(active_rel)
        self._page = PAGE_FOLDER
        self.refresh()
        self.page_project.show_conflict(active_rel, existing_rel, files)

    def operation(self, op_id: str) -> FolderOperation | None:
        return self._ops.get(op_id) if op_id else None

    def operation_settled(self, op_id: str, batches: list[str], *, committed: bool = True) -> None:
        """The disk work for an edit finished: remember its batches and run a queued Undo."""
        op = self.operation(op_id)
        if op is None:
            return
        op.batches = [b for b in batches if b]
        op.pending = False
        if not committed:
            self._ops.pop(op_id, None)
            if op.undo_requested and op.on_finished is not None:
                op.on_finished({})  # the change never happened, so there is nothing to put back
            return
        if op.batches:
            folder_edits.save(self.service.paths.data_dir, self._ops.values())
        if op.undo_requested:
            op.undo_requested = False
            QTimer.singleShot(0, lambda: self._run_queued_undo(op))

    def _run_queued_undo(self, op: FolderOperation) -> None:
        tell = op.on_finished
        why = self.undo_operation(op.op_id, asked=op.undo_asked, on_finished=tell)
        if why and tell is not None:
            tell({"error": why})

    def operation_with_batch(self, batch_id: str) -> FolderOperation | None:
        """The edit these moves belong to, unless it was undone."""
        return next((op for op in self._ops.values() if batch_id and batch_id in op.batches and not op.undone), None)

    def undo_for(self, op_id: str) -> Callable[[], None]:
        return lambda: self.undo_operation(op_id)

    def ok_to_undo(self, batches: list[str]) -> bool:
        """Ask before an Undo moves files that an Adobe project uses where they are now."""
        db = self.service.db
        moves = [rec for b in batches if b for rec in db.get_batch_moves(b)]
        return self.ok_to_move_used(self.service.project_uses_in_undo(moves))

    def undo_operation(
        self, op_id: str, *, asked: bool = False, on_finished: Callable[[dict[str, Any]], None] | None = None
    ) -> str:
        """Undo one edit: what it changed in the settings, and exactly its own file moves.

        Edits made since stay. Returns "" when it runs (or will, once its files have
        finished moving), or why nothing was undone, which the person is told too.
        ``asked``: they already agreed to move files an Adobe project uses.
        ``on_finished`` gets the result once the files are back.
        """

        def _refuse(why: str) -> str:
            self.notice.emit(why, None)
            return why

        op = self.operation(op_id)
        if op is None or op.undone:
            return "That change was already undone."
        if op.pending:
            op.undo_requested, op.undo_asked, op.on_finished = True, asked, on_finished
            self.notice.emit("Undo will run as soon as the files finish moving.", None)
            return ""
        if op.batches and self.is_busy():
            return _refuse(BUSY_UNDO)
        settings = undone(op.before, op.after or op.before, self.service.config) if op.settings else None
        if op.settings and settings is None:
            return _refuse(
                "That can't be undone yet: something you changed later depends on it. Undo the later change first."
            )
        if not asked and not self.ok_to_undo(op.batches):
            return "Nothing was undone: an Adobe project uses those files."
        op.undone = True
        op.on_finished = on_finished
        self._just_made |= op.restores
        if settings is not None:
            self.config_committed.emit(settings)
        if op.batches:
            folder_edits.save(self.service.paths.data_dir, self._ops.values())
            self.action_requested.emit("folders:undo_op", op_id)
        if op.recreate:
            svc, rels = self.service, list(op.recreate)
            run_async(lambda: svc.restore_empty_folders(rels), lambda _n: self.scan_disk(), lambda _m: None, parent=self)
        self.refresh()
        if on_finished is not None and not op.batches:
            on_finished({})
        return ""

    def remove_empty_folders(self, rels: list[str]) -> None:
        """Remove folders that hold nothing at all, as one edit with its own Undo."""
        rels = [fd.norm_path(r) for r in rels if fd.norm_path(r)]
        if not rels:
            return
        svc = self.service

        def _done(res: dict[str, Any]) -> None:
            removed = list(res.get("removed") or [])
            kept = list(res.get("kept") or [])
            if not removed:
                self.notice.emit("Nothing was removed: those folders aren't empty any more.", None)
                QTimer.singleShot(0, self.scan_disk)
                return
            tops = [r for r in rels if fd.norm_path(r).lower() in {x.lower() for x in removed}]
            n = len(tops) or 1
            message = f"Removed {n} empty folder{'s' if n != 1 else ''}"
            if kept:
                message += f" ({len(kept)} kept: something is inside)"
            op = FolderOperation(
                op_id=uuid.uuid4().hex[:12],
                message=message,
                before=copy.deepcopy(self.service.config),
                recreate=removed,
                settings=False,
            )
            self._ops[op.op_id] = op
            undo = self.undo_for(op.op_id)
            self.last_undo = undo
            self.notice.emit(message, undo)
            QTimer.singleShot(0, self.scan_disk)

        def _err(msg: str) -> None:
            self.notice.emit(f"Those folders were not removed: {msg}", None)

        run_async(lambda: svc.remove_empty_folders(rels), _done, _err, parent=self)

    def apply(self, edit: Callable[[Config], fd.Change]) -> bool:
        try:
            change = edit(copy.deepcopy(self.service.config))
        except fd.DesignerError as exc:
            self.notice.emit(str(exc), None)
            self.refresh()
            return False
        if change.message == "No change":
            return False
        if not self._ok_to_move_folders(change):
            self.refresh()
            return False
        if change.selected_path:
            self._selected = change.selected_path
            self._page = PAGE_FOLDER
        elif change.disk_removals:
            self._selected = ""
            self._page = PAGE_EMPTY
        self.commit(change.config, change.message, change=change)
        return True

    # ------------------------------------------------------------------
    # Disk scan (off the GUI thread)
    # ------------------------------------------------------------------
    def _first_look(self) -> None:
        """Look at Downloads soon after opening, unless the window has already asked for it."""
        if not self._scanned and not self._scan_running:
            self.scan_disk()

    def scan_disk(self) -> None:
        if self._scan_running:
            self._scan_again = True
            return
        self._scan_running = True
        root = self.service.watch_root
        folders = [fd.path_of(a, n) for a in [fd.working_architecture(self.config())] for n in a.nodes]
        cfg = copy.deepcopy(self.config())
        svc = self.service

        def _work() -> dict[str, Any]:
            loose: list[FileCandidate] = []
            counts: dict[str, int] = {}
            strays: dict[str, int] = {}
            missing: set[str] = set()
            other_types: dict[str, int] = {}
            disk_dirs: dict[str, str] = {}  # every real folder in Downloads: lower-case path -> path
            try:
                other_parts = [x for x in fd.norm_path(cfg.default_folder).split("\\") if x]
                other_dir = root.joinpath(*other_parts) if other_parts else None
                if other_dir is not None and other_dir.is_dir():
                    for e in os.scandir(other_dir):
                        if e.is_file() and not e.name.startswith("."):
                            ext = Path(e.name).suffix.lower()
                            if ext:
                                other_types[ext] = other_types.get(ext, 0) + 1
            except OSError:
                pass
            try:
                if root.is_dir():
                    for entry in sorted(root.iterdir(), key=lambda p: p.name.lower()):
                        if entry.is_file() and not entry.name.startswith("."):
                            loose.append(candidate_from_path(entry))
                wanted = {rel.lower() for rel in folders}
                parents_seen: set[str] = set()
                for rel in folders:
                    d = root.joinpath(*[x for x in rel.split("\\") if x])
                    try:
                        counts[rel.lower()] = sum(1 for e in os.scandir(d) if e.is_file())
                    except OSError:
                        counts[rel.lower()] = 0
                        missing.add(rel.lower())
                    # Files sitting directly in a parent folder that belong in one of its folders.
                    parent = "\\".join(rel.split("\\")[:-1])
                    if not parent or parent.lower() in parents_seen:
                        continue
                    parents_seen.add(parent.lower())
                    try:
                        entries = [e for e in os.scandir(root.joinpath(*[x for x in parent.split("\\") if x])) if e.is_file() and not e.name.startswith(".")]
                    except OSError:
                        continue
                    for e in entries:
                        dec = evaluate(candidate_from_path(Path(e.path), lazy_zone=True), cfg, include_trace=False)
                        if dec.action != "move" or dec.relative_dest is None:
                            continue
                        dest = str(dec.relative_dest.parent).replace("/", "\\").strip("\\").lower()
                        if dest in wanted and dest != parent.lower() and dest.startswith(parent.lower() + "\\"):
                            strays[dest] = strays.get(dest, 0) + 1
            except OSError:
                pass
            # The sidebar mirrors Downloads: note every real folder (and its file count),
            # so folders the settings don't list still show.
            disk_dirs.update(walk_download_folders(root))
            for key, rel_d in disk_dirs.items():
                if key in counts:
                    continue
                try:
                    counts[key] = sum(1 for f in os.scandir(root.joinpath(*rel_d.split("\\"))) if f.is_file())
                except OSError:
                    counts[key] = 0
            try:
                dupes = svc.list_duplicate_files()
            except Exception:  # noqa: BLE001 - a broken duplicate cache must not break the screen
                dupes = []
            try:
                waiting = svc.list_held_3mf()
            except Exception:  # noqa: BLE001
                waiting = []
            recent: dict[str, list[str]] = {}
            try:
                root_r = root.resolve()
                for rec in svc.db.list_active_moves(limit=400):
                    dest = Path(str(rec.get("dest_path") or ""))
                    try:
                        rel = str(dest.parent.resolve().relative_to(root_r)).replace("/", "\\").lower()
                    except (OSError, ValueError):
                        continue
                    # A file sorted into Documents\PDF was also sorted into Documents.
                    parts = [x for x in rel.split("\\") if x and x != "."]
                    for depth in range(len(parts), 0, -1):
                        names = recent.setdefault("\\".join(parts[:depth]), [])
                        if dest.name not in names and len(names) < 24:
                            names.append(dest.name)
            except Exception:  # noqa: BLE001 - history is a nice-to-have here
                recent = {}
            try:
                svc.refresh_project_uses()
                decisions = _route_files(loose, waiting, cfg, svc.project_hold)
            except Exception:  # noqa: BLE001 - worked out again when the screen asks
                decisions = None
            return {
                "places_there": {p.path for p in cfg.other_places if p.when == WHEN_NOW and is_reachable(p)},
                "recent": recent,
                "loose": loose,
                "decisions": decisions,
                "decisions_for": cfg,
                "counts": counts,
                "dupes": dupes,
                "waiting": waiting,
                "strays": strays,
                "missing": missing,
                "disk_dirs": disk_dirs,
                "other_types": other_types,
            }

        def _err(_msg: str) -> None:
            self._scan_running = False

        run_async(_work, self._scan_ready.emit, _err, parent=self)

    def _on_scan_ready(self, state: dict) -> None:
        self._scan_running = False
        self._loose = list(state.get("loose", []))
        self._inside_counts = dict(state.get("counts", {}))
        self._recent = {k: list(v) for k, v in dict(state.get("recent", {})).items()}
        self._strays = dict(state.get("strays", {}))
        self._other_types = dict(state.get("other_types", {}))
        self._missing = set(state.get("missing", set()))
        disk_dirs = dict(state.get("disk_dirs", {}))
        mirror_changed = set(disk_dirs) != set(self._disk_dirs)
        self._disk_dirs = disk_dirs
        self._scanned = True
        self._dupes = list(state.get("dupes", []))
        self._waiting = list(state.get("waiting", []))
        self._places_there = set(state.get("places_there", set()))
        self._decisions = state.get("decisions")
        self._decisions_for = state.get("decisions_for")
        if mirror_changed:
            self._rebuild_tree()
        self._refresh_tree_counts()
        self._refresh_handled_rows()
        self._refresh_tray()
        self.refresh_ready()
        # Folders made from here stay listed: once a look at Downloads finds them, they are
        # listed because they are there.
        self._just_made = {p for p in self._just_made if self.is_missing(p)}
        first_look = not getattr(self, "_looked_once", False)
        self._looked_once = True
        if first_look and self._page == PAGE_FOLDER and self._selected and self.is_missing(self._selected):
            # Opening on a folder that isn't in Downloads: open the first one that is instead.
            self._page = PAGE_EMPTY
        if self._page == PAGE_EMPTY:
            # The open folder isn't in Downloads (yet): open the first one that is.
            self._selected = ""
            self._select_first_folder()
        self._refresh_page()
        if self.stack.currentIndex() != self._stack_index():
            self.stack.setCurrentIndex(self._stack_index())
        if self._scan_again:
            self._scan_again = False
            QTimer.singleShot(0, self.scan_disk)

    def _refresh_tree_counts(self) -> None:
        """Put the scanned file counts on the folder rows without rebuilding the tree."""
        it = QTreeWidgetItemIterator(self.tree)
        while it.value() is not None:
            item = it.value()
            path = str(item.data(0, ROLE_PATH) or "")
            n = self.files_inside(path)
            if int(item.data(0, ROLE_COUNT) or 0) != n:
                item.setData(0, ROLE_COUNT, n)
            missing = bool(path) and self.is_missing(path)
            if bool(item.data(0, ROLE_MISSING)) != missing:
                item.setData(0, ROLE_MISSING, missing)
                tip = str(item.toolTip(0) or "").replace("\n" + MISSING_TIP, "")
                item.setToolTip(0, tip + ("\n" + MISSING_TIP if missing else ""))
            it += 1
        if self._missing_now() != self._missing_when_listed:
            self._rebuild_tree()  # a folder appeared in Downloads or went away: list it, or stop listing it
            return
        self.tree.viewport().update()
        self._update_missing_bar()

    def is_missing(self, path: str) -> bool:
        """True once a disk scan found that this folder is not in Downloads yet."""
        key = fd.norm_path(path).lower()
        if not (self._scanned and key and key in self._missing):
            return False
        # Projects put away in Done keep no new files, so they don't count as waiting to be made.
        if key == fd.DONE_PATH.lower() or key.startswith(fd.DONE_PATH.lower() + "\\"):
            return False
        # A folder that catches nothing (left over after its types moved elsewhere) is never offered.
        return key not in self._leftover_folders()

    def _missing_now(self) -> set[str]:
        """The folders ``is_missing`` says are not in Downloads, in lower case."""
        return {key for key in self._missing if self.is_missing(key)}

    def _leftover_folders(self) -> set[str]:
        cfg = self.config()
        if self._leftover_for is not cfg:
            self._leftover = fd.leftover_folders(cfg)
            self._leftover_for = cfg
        return self._leftover

    def _update_missing_bar(self) -> None:
        """Folders not in Downloads yet aren't listed, so there is no bar for them: only the tip."""
        self._sync_drag_tip()

    def disk_folders(self) -> dict[str, str]:
        """Every real folder in Downloads from the last look (lower-case path -> path)."""
        return dict(self._disk_dirs)

    def unlisted_targets(self, path: str) -> list[str]:
        """Your folders that files from ``path`` could move into (not itself or a folder inside it)."""
        key = fd.norm_path(path).lower()
        arch = fd.working_architecture(self.config())
        out = []
        for node in arch.nodes:
            p = fd.path_of(arch, node)
            low = p.lower()
            if low == key or low.startswith(key + "\\") or fd.is_fixed_projects_folder(p):
                continue
            if low.startswith(fd.DONE_PATH.lower() + "\\"):
                continue
            if self.is_missing(p):
                continue  # only folders that are really there
            out.append(p)
        return sorted(out, key=str.lower)

    def suggested_target(self, path: str) -> str:
        """One of your folders with the same name (like CAD › STEP for a stray STEP), if there is one."""
        leaf = fd.norm_path(path).split("\\")[-1].lower()
        same = [t for t in self.unlisted_targets(path) if t.split("\\")[-1].lower() == leaf]
        return same[0] if len(same) == 1 else ""

    def confirm(self, title: str, text: str) -> bool:
        """Ask before moving files. Tests replace this."""
        ans = QMessageBox.question(self, title, text)
        return ans == QMessageBox.StandardButton.Yes

    def ok_to_move_used(self, uses: list[adobe_projects.FolderUse]) -> bool:
        """Ask before moving files Adobe projects use. True when there are none, or the person agrees."""
        if not uses:
            return True
        return self.confirm("An Adobe project uses these files", f"{adobe_projects.uses_sentence(uses)}\n\nMove anyway?")

    def _ok_to_move_folders(self, change: fd.Change) -> bool:
        """Ask about the Adobe projects known now. The window looks again just before anything moves."""
        uses = self.service.project_uses_in(fd.folders_moved_by(change))
        change.uses_agreed = [use.project for use in uses]
        return self.ok_to_move_used(uses)

    def make_project_from(self, path: str) -> bool:
        """Turn a folder into a project, after saying what will happen. Undo puts it back."""
        rel = fd.norm_path(path)
        leaf = rel.split("\\")[-1]
        if not fd.can_become_project(self.config(), rel):
            self.notice.emit(f"“{leaf}” can't become a project.", None)
            return False
        text = (
            f"“{leaf}” moves to Projects › {leaf}, with its files and any folders inside. "
            f"New downloads with “{leaf}” in their names go there too.\n\n"
            "Nothing is replaced, and you can undo it."
        )
        if not self.confirm(f"Make “{leaf}” a project?", text):
            return False
        return self.apply(lambda c: fd.make_project(c, rel))

    def add_unlisted(self, path: str) -> None:
        """List a real folder as one of your folders, as it is. Nothing moves."""
        rel = fd.norm_path(path)
        parts = rel.split("\\")
        leaf = parts[-1]
        cfg = copy.deepcopy(self.service.config)
        change: fd.Change | None = None
        try:
            # Folders above it that nothing is sorted into come along, as they are.
            for depth in range(1, len(parts) + 1):
                here = "\\".join(parts[:depth])
                if fd.find_node(fd.working_architecture(cfg), here) is not None:
                    continue
                change = fd.add_folder(cfg, parts[depth - 1], "\\".join(parts[: depth - 1]))
                cfg = change.config
        except fd.DesignerError as exc:
            self.notice.emit(str(exc), None)
            return
        if change is None:
            return
        change.fill_path = ""
        change.fill_paths = []
        self._selected = change.selected_path or rel
        self._page = PAGE_FOLDER
        self.commit(change.config, f"New files can be sorted into “{leaf}” now", change=change)

    def move_unlisted(self, path: str, target: str) -> None:
        """Move every file in a real folder into one of your folders, keeping folders inside. With Undo."""
        rel = fd.norm_path(path)
        target = fd.norm_path(target)
        if not rel or not target:
            return
        n = self.files_inside(rel)
        leaf = rel.split("\\")[-1]
        if not self.confirm(
            "Move files",
            f"Move everything in “{leaf}” ({n} file{'s' if n != 1 else ''} directly inside, plus any folders in it) "
            f"into {_crumb(target)}? Nothing is replaced, and you can undo it.",
        ):
            return
        cfg = copy.deepcopy(self.service.config)
        message = f"Moved “{leaf}” into {target.split(chr(92))[-1]}"
        change = fd.Change(cfg, message, disk_moves=[(rel, target)], selected_path=target)
        if not self._ok_to_move_folders(change):
            return
        self._selected = target
        self._page = PAGE_FOLDER
        self.commit(cfg, message, change=change)
        QTimer.singleShot(0, self.scan_disk)

    def reload_handled(self) -> None:
        self.scan_disk()

    def _route_all(self) -> list[tuple[FileCandidate, RouteDecision]]:
        """Every loose file and where it goes. The look at Downloads usually worked it out already."""
        cfg = self.service.config
        if self._decisions is None or self._decisions_for != cfg:
            self._decisions = _route_files(self._loose, self._waiting, cfg, self.service.project_hold)
            self._decisions_for = copy.deepcopy(cfg)
        return self._decisions

    @staticmethod
    def _dest_folder(dec: RouteDecision) -> str:
        if dec.action != "move" or dec.relative_dest is None:
            return ""
        folder, _, _name = str(dec.relative_dest).replace("/", "\\").rpartition("\\")
        return fd.norm_path(folder) or "."

    def preview_for(self, path: str) -> tuple[list[str], dict[str, str]]:
        """Loose files landing in ``path`` and files that fit it but go elsewhere."""
        cues = fd.folder_cues(self.config(), path)
        landing: list[str] = []
        clash: dict[str, str] = {}
        low = fd.norm_path(path).lower()
        for cand, dec in self._route_all():
            dest = self._dest_folder(dec)
            if dest.lower() == low or dest.lower().startswith(low + "\\"):
                landing.append(cand.filename)
            elif dest and not cues.is_empty and self._fits(cand, cues):
                clash[cand.filename] = dest
        return landing, clash

    @staticmethod
    def _fits(cand: FileCandidate, cues: fd.FolderCues) -> bool:
        name = cand.filename.lower()
        ext = Path(name).suffix
        if any(s.lower() in name for s in cues.skip_words):
            return False
        if cues.extensions and ext not in cues.extensions:
            return False
        if cues.keywords or cues.domains:
            host = (cand.source_url or "").lower()
            return any(k.lower() in name for k in cues.keywords) or any(d in host for d in cues.domains)
        return True

    def other_types(self) -> dict[str, int]:
        """File types sitting in Other that no folder takes, with how many of each."""
        cfg = self.config()
        out: dict[str, int] = {}
        for ext, n in self._other_types.items():
            dec = evaluate(FileCandidate(filename=f"x{ext}"), cfg, include_trace=False)
            if dec.match_type == "fallback":
                out[ext] = n
        return out

    def recently_sorted(self, path: str) -> list[str]:
        """Names of files the app recently moved into ``path`` (newest first)."""
        return list(self._recent.get(fd.norm_path(path).lower(), []))

    def sorts_on_its_own(self) -> bool:
        """True when new downloads are sorted as they arrive, so nothing waits for Tidy."""
        return not self.config().paused

    def files_inside(self, path: str) -> int:
        return int(self._inside_counts.get(fd.norm_path(path).lower(), 0))

    def files_below(self, path: str) -> int:
        """Files in the folders inside ``path`` (any depth), not counting its own."""
        prefix = fd.norm_path(path).lower() + "\\"
        return sum(int(n) for key, n in self._inside_counts.items() if key.startswith(prefix))

    def fallback_count(self) -> int:
        return sum(1 for _c, d in self._route_all() if d.match_type == "fallback" and d.action == "move")

    # ------------------------------------------------------------------
    # Refresh
    # ------------------------------------------------------------------
    def refresh(self) -> None:
        self._leftover_for = None
        self._refresh_places()
        self._rebuild_tree()
        self._refresh_handled_rows()
        self._refresh_tray()
        self._refresh_page()
        self._on_tester(self.tester.text())
        if self.stack.currentIndex() != self._stack_index():
            crossfade_stacked_widget(self.stack, self._stack_index())

    def _section_item(self, title: str, section: str) -> QTreeWidgetItem:
        item = QTreeWidgetItem([title])
        item.setData(0, ROLE_SECTION, section)
        item.setData(0, ROLE_PATH, "")
        item.setFlags(Qt.ItemFlag.ItemIsEnabled)
        item.setToolTip(0, self._section_tip(section))
        self.tree.addTopLevelItem(item)
        return item

    @staticmethod
    def _section_tip(section: str) -> str:
        tips = {
            SECTION_TYPES: "Every folder in your Downloads, as File Explorer shows it. "
            "Some catch new files by kind, like Images or Documents; the rest hold only what you put there.",
            SECTION_PROJECTS: "Projects catch every file with their words in the name, whatever the type. "
            "They come first. Click + to make one from a word.",
            SECTION_DONE: "Finished projects. They keep their files and stop catching new ones. Click to show or hide.",
        }
        return tips.get(section, "")

    def _rebuild_tree(self) -> None:
        arch = fd.working_architecture(self.config())
        expanded: set[str] = set()
        done_open = False
        it = QTreeWidgetItemIterator(self.tree)
        while it.value() is not None:
            item = it.value()
            if item.isExpanded():
                if item.data(0, ROLE_SECTION) == SECTION_DONE:
                    done_open = True
                expanded.add(str(item.data(0, ROLE_PATH)).lower())
            it += 1
        self.tree.blockSignals(True)
        self.tree.clear()
        by_id: dict[str, QTreeWidgetItem] = {}
        icon = make_vector_icon("folder", "#64B5FF", 16)
        project_icon = make_vector_icon("folder", AMBER, 16)
        done_icon = project_icon
        cfg = self.config()
        selected_item: QTreeWidgetItem | None = None
        self._checks = fd.type_folder_checks(cfg)
        to_check = {c.path.lower() for c in self._checks}

        def _row(name: str, path: str, tip: str, folder_icon, *, drag: bool) -> QTreeWidgetItem:  # noqa: ANN001
            nonlocal selected_item
            item = QTreeWidgetItem([name])
            item.setData(0, ROLE_PATH, path)
            item.setIcon(0, folder_icon)
            n_inside = self.files_inside(path)
            item.setData(0, ROLE_COUNT, n_inside)
            if n_inside:
                tip += f"\n{n_inside} file{'s' if n_inside != 1 else ''} inside"
            missing = self.is_missing(path)
            item.setData(0, ROLE_MISSING, missing)
            item.setToolTip(0, tip + ("\n" + MISSING_TIP if missing else ""))
            if not drag:
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsDragEnabled & ~Qt.ItemFlag.ItemIsDropEnabled)
            if path.lower() == self._selected.lower():
                selected_item = item
            return item

        # By type: every folder outside Projects, nested as on disk.
        type_nodes = [n for n in arch.nodes if not fd.in_projects_area(fd.path_of(arch, n))]
        types_head = self._section_item("Folders", SECTION_TYPES)
        # The list mirrors Downloads: a folder that isn't there yet isn't listed. It
        # appears the moment the first file needs it (or someone makes it).
        shown = 0
        for tier in range(1, arch.MAX_TIERS + 1):
            for node in sorted((n for n in type_nodes if n.tier == tier), key=lambda n: n.name.lower()):
                parent = types_head if tier == 1 else by_id.get(node.parent_id or "")
                if parent is None:
                    continue
                path = fd.path_of(arch, node)
                # A folder you just made stays listed while it is being made on disk.
                if self.is_missing(path) and path.lower() not in self._just_made:
                    continue
                shown += 1
                manual = fd.is_manual(cfg, path, arch)
                tip = fd.describe_cues(fd.folder_cues(cfg, path, arch)) + "\nDrag onto another folder to put it inside."
                if path.lower() in to_check:
                    tip = "Also sorts by name or website. Click to see the choices.\n" + tip
                if manual:
                    tip = MANUAL_TIP + "\nDrag onto another folder to put it inside."
                # Same blue folder as the others; the folder page says whether files are sorted here.
                item = _row(node.name, path, tip, icon, drag=True)
                item.setData(0, ROLE_MANUAL, manual)
                item.setData(0, ROLE_CHECK, path.lower() in to_check)
                parent.addChild(item)
                by_id[node.id] = item
        types_head.setExpanded(True)
        if self._checks:
            types_head.setData(0, ROLE_CHECK, len(self._checks))
            n = len(self._checks)
            types_head.setToolTip(
                0,
                f"{n} type folder{'s' if n != 1 else ''} also sort{'s' if n == 1 else ''} by name or website. "
                "A yellow dot marks each one.",
            )
        if not shown and not self._disk_dirs:
            empty = QTreeWidgetItem(["No folders yet"])
            empty.setFlags(Qt.ItemFlag.NoItemFlags)
            empty.setData(0, ROLE_PATH, "")
            empty.setToolTip(0, "Folders show up here as soon as they are in Downloads.")
            types_head.addChild(empty)

        # Projects: one row each, plus any loose folder someone made inside Projects.
        proj_head = self._section_item("Projects", SECTION_PROJECTS)
        active = fd.active_projects(cfg)
        for project in active:
            words = ", ".join(f"“{w}”" for w in project.keywords[:4])
            item = _row(project.name, fd.norm_path(project.folder), f"Every file named {words}", project_icon, drag=False)
            proj_head.addChild(item)
        project_paths = {fd.norm_path(p.folder).lower() for p in cfg.projects}
        projects_node = fd.find_node(arch, fd.PROJECTS_FOLDER)
        if projects_node is not None:
            for child in sorted(arch.children_of(projects_node.id), key=lambda n: n.name.lower()):
                path = fd.path_of(arch, child)
                if path.lower() in project_paths or fd.is_fixed_projects_folder(path):
                    continue
                item = _row(child.name, path, "A folder inside Projects", icon, drag=False)
                proj_head.addChild(item)
        if proj_head.childCount() == 0:
            empty = QTreeWidgetItem(["No projects yet"])
            empty.setFlags(Qt.ItemFlag.NoItemFlags)
            empty.setData(0, ROLE_PATH, "")
            empty.setToolTip(0, "Make one with the + next to Projects. Type a word and pick its files.")
            proj_head.addChild(empty)
        proj_head.setExpanded(True)
        disk_selected = self._add_disk_folders(cfg, types_head, proj_head)
        if selected_item is None:
            selected_item = disk_selected

        # Done: finished projects, closed unless one of them is open.
        done = fd.done_projects(cfg)
        if done:
            done_head = self._section_item(f"Done ({len(done)})", SECTION_DONE)
            for project in done:
                item = _row(project.name, fd.norm_path(project.folder), "Done. It no longer catches new files.", done_icon, drag=False)
                done_head.addChild(item)
            done_head.setExpanded(done_open or self._selected.lower().startswith(fd.DONE_PATH.lower() + "\\"))

        it = QTreeWidgetItemIterator(self.tree)
        while it.value() is not None:
            item = it.value()
            path = str(item.data(0, ROLE_PATH)).lower()
            # Start collapsed so the list stays short; open the way to the selected folder.
            if path and (path in expanded or self._selected.lower().startswith(path + "\\")):
                item.setExpanded(True)
            it += 1
        page_row = self._page_row(self._page) if self._page != PAGE_FOLDER else None
        if selected_item is not None and self._page == PAGE_FOLDER:
            self.tree.setCurrentItem(selected_item)
        elif page_row is not None:
            self.tree.setCurrentItem(page_row)
        else:
            self.tree.setCurrentItem(None)
            self.tree.clearSelection()
        self.tree.blockSignals(False)
        if self._page == PAGE_FOLDER and selected_item is None and fd.find_node(arch, self._selected) is None:
            # A folder that isn't in Downloads yet keeps its page open (from a search or
            # from Activity) without a row in the list; anything else is gone.
            self._page = PAGE_EMPTY
        self.page_empty.set_has_folders(bool(arch.nodes))
        self._missing_when_listed = self._missing_now()
        self._tip_wanted = shown > 1
        self._update_missing_bar()
        self._apply_search()
        self.drop_top.hide()
        self.drag_banner.hide()

    def _add_disk_folders(
        self, cfg: Config, types_head: QTreeWidgetItem, proj_head: QTreeWidgetItem
    ) -> QTreeWidgetItem | None:
        """Mirror Downloads: add every real folder the settings don't list, under its real parent.

        Returns the added row for the selected folder, if it is one of them.
        """
        if not self._disk_dirs:
            return None
        selected: QTreeWidgetItem | None = None
        rows: dict[str, QTreeWidgetItem] = {}
        it = QTreeWidgetItemIterator(self.tree)
        while it.value() is not None:
            item = it.value()
            path = str(item.data(0, ROLE_PATH) or "")
            if path and not item.data(0, ROLE_SECTION):
                rows.setdefault(path.lower(), item)
            it += 1
        projects = fd.PROJECTS_FOLDER.lower()
        done = fd.DONE_PATH.lower()
        # Duplicates and the folder for everything else are real folders too: they
        # are listed like the others and open their own page.
        pages = {DUPLICATES_DIR.lower(): PAGE_DUPES}
        other = fd.norm_path(cfg.default_folder).lower()
        if other:
            pages.setdefault(other, PAGE_OTHER)
        page_tips = {
            PAGE_DUPES: "Second copies of a file wait here until you choose which to keep. Nothing is deleted.",
            PAGE_OTHER: "Files that none of your folders asked for land here.",
        }
        icon = make_vector_icon("folder", "#64B5FF", 16)
        added = False
        for key in sorted(self._disk_dirs, key=lambda k: (k.count("\\"), k)):
            if key in rows or key == projects or key == done or key.startswith(done + "\\"):
                continue
            rel = self._disk_dirs[key]
            parent_key = key.rsplit("\\", 1)[0] if "\\" in key else ""
            if parent_key:
                parent = rows.get(parent_key) or (proj_head if parent_key == projects else None)
            else:
                parent = types_head
            if parent is None:
                continue
            name = rel.split("\\")[-1]
            item = QTreeWidgetItem([name])
            item.setData(0, ROLE_PATH, rel)
            page = pages.get(key)
            if page is not None:
                item.setData(0, ROLE_PAGE, page)
            else:
                item.setData(0, ROLE_UNLISTED, True)
            n = self.files_inside(rel)
            item.setData(0, ROLE_COUNT, n)
            item.setIcon(0, icon)
            tip = page_tips[page] if page is not None else UNLISTED_TIP
            item.setToolTip(0, tip + (f"\n{n} file{'s' if n != 1 else ''} inside" if n else ""))
            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsDragEnabled & ~Qt.ItemFlag.ItemIsDropEnabled)
            parent.addChild(item)
            rows[key] = item
            added = True
            if key == self._selected.lower():
                selected = item
        if added:
            # Keep each level in name order, as File Explorer shows it.
            for head in (types_head, proj_head):
                head.sortChildren(0, Qt.SortOrder.AscendingOrder)
        return selected

    def _from_watcher(self, rel: str, is_dir: bool) -> None:
        """Runs on the watcher thread: pass on a change that can alter the Folders list."""
        try:
            if not shiboken6.isValid(self):
                return
            key = fd.norm_path(rel).lower()
            if key.count("\\") >= MIRROR_DEPTH:
                return  # deeper than the list shows
            if not is_dir and key not in self._disk_dirs:
                return  # a file was removed, not a folder
            self._folder_event.emit()
        except RuntimeError:
            pass  # the screen closed while the watcher was reporting

    def _on_folders_changed(self) -> None:
        if not self.isVisible() or not self._scanned:
            return  # showEvent looks again
        self.check_disk_folders()

    def showEvent(self, event) -> None:  # noqa: ANN001
        super().showEvent(event)
        if self._scanned:
            QTimer.singleShot(0, self.check_disk_folders)

    def check_disk_folders(self) -> None:
        """Rescan when a folder was added, renamed or removed in Downloads since the last look."""
        if self._watch_running or self._scan_running or not self.isVisible() or not self._scanned:
            return
        self._watch_running = True
        root = self.service.watch_root

        def _done(found: dict) -> None:
            self._watch_running = False
            if set(found) != set(self._disk_dirs):
                self.scan_disk()

        def _err(_msg: str) -> None:
            self._watch_running = False

        run_async(lambda: walk_download_folders(root), _done, _err, parent=self)

    def is_unlisted(self, path: str) -> bool:
        """True for a real folder in Downloads that isn't one of your folders."""
        key = fd.norm_path(path).lower()
        if not key or key not in self._disk_dirs:
            return False
        return fd.find_node(fd.working_architecture(self.config()), key) is None and fd.project_at(self.config(), key) is None

    def _on_tree_clicked(self, item: QTreeWidgetItem, _col: int) -> None:
        section = item.data(0, ROLE_SECTION)
        if section == SECTION_DONE:
            item.setExpanded(not item.isExpanded())
            return
        # The + on Projects and the "to check" pill on By type sit at the right of the heading.
        pos = self.tree.viewport().mapFromGlobal(QCursor.pos())
        rect = self.tree.visualItemRect(item)
        if pos.x() < rect.right() - SECTION_ACTION_WIDTH:
            return
        if section == SECTION_PROJECTS:
            QTimer.singleShot(0, self.new_project)
        elif section == SECTION_TYPES:
            QTimer.singleShot(0, self._open_new_menu)

    def _refresh_handled_rows(self) -> None:
        """Duplicates and Other are rows in the list; files waiting for the slicer are in the tray."""
        n_w = len(self._waiting)
        self.btn_waiting.setText(f"{n_w} waiting for your slicer" if n_w else "")
        self.btn_waiting.setVisible(n_w > 0)

    def _sync_drag_tip(self) -> None:
        show = self._tip_this_visit and self._tip_wanted and not self.tree.dragging and not self.tester.text().strip()
        self.drag_tip.setVisible(show)
        if show and not self.config().folder_tip_seen:
            self._remember_tip_seen()

    def _remember_tip_seen(self) -> None:
        """Save that the drag tip was shown, quietly: no message and no Undo."""
        cfg = copy.deepcopy(self.service.config)
        cfg.folder_tip_seen = True
        try:
            self.service.update_config(cfg)
        except Exception:  # noqa: BLE001 - a hint that shows again is better than an error
            pass

    def _stack_index(self) -> int:
        """The page to show: a project gets its own page; other folders the sentence page."""
        if self._page == PAGE_FOLDER and self._selected and fd.project_at(self.config(), self._selected):
            return PAGE_PROJECT
        if self._page == PAGE_FOLDER and self._selected and self.is_unlisted(self._selected):
            return PAGE_UNLISTED
        return self._page

    def _refresh_page(self) -> None:
        if self._page == PAGE_PLACE:
            place = self.place_at(self._selected_place)
            if place is None:
                self._page = PAGE_EMPTY
            else:
                self.page_place.show_place(place, self.config().inbox_days)
                return
        if self._stack_index() == PAGE_PROJECT:
            self.page_project.show_project(self._selected)
        elif self._stack_index() == PAGE_UNLISTED:
            self.page_unlisted.show_unlisted(self._selected)
        elif self._page == PAGE_FOLDER and self._selected:
            self.page_folder.show_folder(self._selected)
            self.page_folder.set_hints(self._suggestions)
            key = fd.norm_path(self._selected).lower()
            self.page_folder.set_strays(
                int(self._strays.get(key, 0)), self.is_missing(self._selected)
            )
        elif self._page == PAGE_OTHER:
            self.page_other.refresh()
        elif self._page == PAGE_DUPES:
            self.page_dupes.load(self._dupes)
        elif self._page == PAGE_WAITING:
            self.page_wait.load(self._waiting)

    def show_page(self, page: int) -> None:
        if page != PAGE_FOLDER:
            self.tree.blockSignals(True)
            row = self._page_row(page)
            if row is not None:
                self.tree.setCurrentItem(row)
            else:
                self.tree.setCurrentItem(None)
                self.tree.clearSelection()
            self.tree.blockSignals(False)
        self._page = page
        if page != PAGE_PLACE:
            self.places.set_selected("")
        self._refresh_handled_rows()
        self._refresh_page()
        if self.stack.currentIndex() != self._stack_index():
            crossfade_stacked_widget(self.stack, self._stack_index())

    def select_path(self, path: str) -> None:
        self._selected = fd.norm_path(path)
        self._page = PAGE_FOLDER
        self._rebuild_tree()
        self.show_page(PAGE_FOLDER if self._page == PAGE_FOLDER else PAGE_EMPTY)

    def _select_first_folder(self) -> None:
        """Open on the first folder, so the right side is never a blank page."""
        if self._page != PAGE_EMPTY:
            return
        it = QTreeWidgetItemIterator(self.tree)
        while it.value() is not None:
            path = str(it.value().data(0, ROLE_PATH) or "")
            if path and it.value().data(0, ROLE_PAGE) is None:
                self._selected = path
                self.tree.blockSignals(True)
                self.tree.setCurrentItem(it.value())
                self.tree.blockSignals(False)
                self.show_page(PAGE_FOLDER)
                return
            it += 1

    def selected_path(self) -> str:
        return self._selected if self._page == PAGE_FOLDER else ""

    def _on_tree_current(self, current: QTreeWidgetItem | None, _prev: QTreeWidgetItem | None) -> None:
        if current is None or not current.data(0, ROLE_PATH):
            return
        page = current.data(0, ROLE_PAGE)
        if page is not None:
            self.show_page(int(page))
            return
        self._selected = str(current.data(0, ROLE_PATH) or "")
        self.show_page(PAGE_FOLDER)

    def _page_row(self, page: int) -> QTreeWidgetItem | None:
        """The list row that opens ``page`` (the Duplicates or Other folder), if it is in Downloads."""
        it = QTreeWidgetItemIterator(self.tree)
        while it.value() is not None:
            if it.value().data(0, ROLE_PAGE) == page:
                return it.value()
            it += 1
        return None

    def set_suggestions(self, suggestions: list[dict]) -> None:
        self._suggestions = list(suggestions)
        if self._page == PAGE_FOLDER:
            self.page_folder.set_hints(self._suggestions)

    # ------------------------------------------------------------------
    # Tester
    # ------------------------------------------------------------------
    @staticmethod
    def _looks_like_file(text: str) -> bool:
        """True for a file name (``invoice.pdf``) or a name with a website (``x from site.com``)."""
        if " from " in text:
            return True
        stem, dot, ext = text.rpartition(".")
        return bool(dot and stem.strip() and ext and len(ext) <= 8 and ext.isalnum())

    def _apply_search(self) -> None:
        """Narrow the list to folders whose names hold the search words, with the way to them open."""
        text = self.tester.text().strip() if hasattr(self, "tester") else ""
        query = "" if self._looks_like_file(text) else text.lower()
        was = getattr(self, "_searching", False)
        self._searching = bool(query)
        found = 0

        def _walk(item: QTreeWidgetItem) -> bool:
            nonlocal found
            any_child = False
            for i in range(item.childCount()):
                if _walk(item.child(i)):
                    any_child = True
            if not query:
                item.setHidden(False)
                return True
            if item.data(0, ROLE_SECTION):
                item.setHidden(not any_child)
                if any_child:
                    item.setExpanded(True)
                return any_child
            if not item.data(0, ROLE_PATH):
                item.setHidden(True)  # "No projects yet" and the like
                return False
            match = query in item.text(0).lower()
            found += int(match)
            item.setHidden(not (match or any_child))
            if any_child:
                item.setExpanded(True)
            return match or any_child

        for i in range(self.tree.topLevelItemCount()):
            _walk(self.tree.topLevelItem(i))
        if was and not query:
            # Back to the whole list: close what the search opened, keep the way to the open folder.
            it = QTreeWidgetItemIterator(self.tree)
            while it.value() is not None:
                item = it.value()
                path = str(item.data(0, ROLE_PATH) or "").lower()
                if path and not self._selected.lower().startswith(path + "\\"):
                    item.setExpanded(False)
                it += 1
        if query and not found:
            self.tester_result.hide()
            self.tester_reason.setText(f"No folder is called anything like “{html.escape(_elide(text, 40))}”.")
            self.tester_reason.show()
        elif query:
            self.tester_reason.hide()

    def _on_tester(self, text: str) -> None:
        text = text.strip()
        egg = tester_egg(text)
        if egg:
            self.easter_egg.emit(egg)
        self._apply_search()
        self._sync_drag_tip()
        self._queue_sorted_search(text)
        if not text or not self._looks_like_file(text):
            self.tester_result.hide()
            if not text:
                self.tester_reason.hide()
            self._tester_dest = ""
            return
        url = ""
        name = text
        if " from " in text:
            name, url = text.split(" from ", 1)
            url = url.strip()
            if url and "://" not in url:
                url = "https://" + url
        dec = evaluate(FileCandidate(filename=name.strip(), source_url=url), self.config(), include_trace=False)
        dest = self._dest_folder(dec)
        listed = fd.find_node(fd.working_architecture(self.config()), dest) is not None
        self._tester_dest = dest if listed else ""
        if dec.action == "move" and dest and listed and self.is_missing(dest):
            self.tester_result.setText("→  " + _crumb(dest) + "  (made when it arrives)")
        elif dec.action == "move" and dest:
            self.tester_result.setText("→  " + _crumb(dest))
        elif dec.action == "ignore":
            self.tester_result.setText("Left alone")
        else:
            self.tester_result.setText("Stays in Downloads")
        self.tester_result.setEnabled(bool(self._tester_dest))
        self.tester_reason.setText(_tick_lines(self._tester_why(name.strip(), url, dec)))
        self.tester_result.show()
        self.tester_reason.show()

    def _queue_sorted_search(self, text: str) -> None:
        query = text if len(text) >= SORTED_SEARCH_MIN_CHARS and " from " not in text else ""
        self._sorted_query = query
        if not query:
            self._sorted_delay.stop()
            self._show_sorted_rows([])
            return
        self._sorted_delay.start()

    def _look_up_sorted(self) -> None:
        query = self._sorted_query
        db = getattr(self.service, "db", None)
        if not query or db is None:
            return
        root = self.service.watch_root
        # A file name typed whole ("invoice.pdf") should still find "invoice (2).pdf": look
        # for its words, without the dot before the type.
        words = re.sub(r"[._\-]+", " ", query)

        def _done(rows: list[dict[str, str]]) -> None:
            if query == self._sorted_query:
                self._show_sorted_rows(rows)

        run_async(lambda: find_sorted_files(db, words, root), _done, lambda _m: None, parent=self)

    def _show_sorted_rows(self, rows: list[dict[str, str]]) -> None:
        for btn, row in zip(self.sorted_rows, [*rows, *([None] * len(self.sorted_rows))]):
            if row is None:
                btn.hide()
                btn.setProperty("path", "")
                continue
            title, sub = self._sorted_labels[btn]
            title.setText(_elide(row["name"], 34))
            sub.setText(_elide(row["folder"], 44))
            btn.setProperty("path", row["path"])
            btn.setToolTip(f"Show {row['name']} in {row['folder']}")
            btn.setAccessibleName(f"Show {row['name']} in its folder")
            btn.show()
        self.sorted_box.setVisible(bool(rows))
        if rows and self.tester_reason.text().startswith("No folder is called"):
            self.tester_reason.hide()

    def _show_sorted(self, path: str) -> None:
        if not path:
            return
        target = Path(path)
        from download_sorter.chrome_setup import reveal_in_explorer

        if not reveal_in_explorer(target):
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(target.parent)))

    def focus_search(self) -> None:
        """Put the cursor in the search box, ready to find a folder or a sorted file."""
        self.tester.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self.tester.selectAll()

    def _tester_why(self, name: str, url: str, dec: RouteDecision) -> list[tuple[bool, str]]:
        """Say why in plain words, each with a tick or a cross. For a project, name the type folder it beat."""
        matched = str(dec.matched_rule or "")
        if not matched.startswith("Project: "):
            return [(dec.action == "move", _elide(str(dec.reason or ""), 140))]
        cfg = self.config()
        project = next((p for p in cfg.projects if p.name == matched[len("Project: ") :]), None)
        word = ""
        if project is not None:
            word = next((k for k in project.keywords if name_has_word(name, k)), project.keywords[0] if project.keywords else "")
        no_projects = copy.copy(cfg)
        no_projects.projects = []
        other = self._dest_folder(evaluate(FileCandidate(filename=name, source_url=url), no_projects, include_trace=False))
        beat = other.split("\\")[0] if other else "its type folder"
        return [
            (True, f"Its name has “{word}”, so the project wins over {beat}."),
            (False, f"{beat} would take it too, but projects come first."),
        ]

    def _open_tester_folder(self) -> None:
        if self._tester_dest:
            self.select_path(self._tester_dest)

    def trace_from_activity(self, filename: str, source_url: str = "") -> None:
        self.tester.setText(f"{filename} from {source_url}" if source_url else filename)

    # ------------------------------------------------------------------
    # Folder edits
    # ------------------------------------------------------------------
    def fill_now(self, path: str) -> None:
        """Create ``path`` in Downloads and move in the files that belong there, with Undo."""
        change = fd.Change(copy.deepcopy(self.service.config), "", fill_path=fd.norm_path(path))
        self.disk_change_requested.emit(change)
        QTimer.singleShot(0, self.scan_disk)

    def _can_drop(self, src: str, target: str) -> bool:
        return not fd.why_cannot_move(self.config(), src, target)

    def move_folder(self, src: str, target: str) -> None:
        self.apply(lambda cfg: fd.move_folder(cfg, src, target))

    def find_projects(self, path: str) -> None:
        """Look inside a folder for groups of files that belong together and offer a folder for each."""
        from download_sorter.project_detect import detect_projects_in_folder

        folder = self.service.watch_root.joinpath(*fd.norm_path(path).split("\\"))
        leaf = fd.norm_path(path).split("\\")[-1]
        if not folder.is_dir():
            self.notice.emit(f"“{leaf}” has no files on disk yet.", None)
            return
        taken = {n.name.lower() for a in [fd.working_architecture(self.config())] for n in a.nodes}

        def _work() -> list[Any]:
            found = detect_projects_in_folder(folder, min_files=3, exclude_subdirs=taken)
            return found or detect_projects_in_folder(folder, min_files=2, exclude_subdirs=taken)

        def _done(found: list[Any]) -> None:
            found = [p for p in found if p.name.lower() not in taken]
            if not found:
                self.notice.emit(f"No groups of related files found in “{leaf}”.", None)
                return
            items = []
            for p in found:
                sample = ", ".join(p.sample_files[:2])
                items.append((f"{p.name}   ·   {p.file_count} files   ·   e.g. {sample}", p.name))
            dlg = PickListDialog(
                f"Projects in {leaf}",
                "Each ticked project goes in your Projects folder, and its files move in, sorted by type. "
                "You can undo this.",
                items,
                "Make projects",
                parent=self,
            )
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return
            chosen = set(dlg.chosen())
            picks = [(p.name, list(p.keywords)) for p in found if p.name in chosen]
            if self.apply(lambda cfg: fd.add_projects_from(cfg, path, picks)):
                self.show_page(PAGE_FOLDER)

        run_async(_work, _done, lambda err: self.notice.emit(f"Could not look inside “{leaf}”: {err}", None), parent=self)

    # ------------------------------------------------------------------
    # Folder checkup
    # ------------------------------------------------------------------
    def open_checkup(self) -> None:
        """Run the read-only folder checkup off the GUI thread, then show what it found."""
        from download_sorter import checkup as ck

        root = self.service.watch_root
        cfg = copy.deepcopy(self.service.config)
        svc = self.service

        def _work() -> Any:
            from download_sorter import twin_folders

            result = ck.run_checkup(root, cfg, loose=svc.simulate_top_level())
            try:
                result.twins = twin_folders.find_twins(cfg, root).twins
            except Exception:  # noqa: BLE001 - the rest of the checkup still shows
                logging.exception("Could not look for folders kept in two places")
                result.twins = []
            return result

        self.btn_checkup.setEnabled(False)

        def _done(result: Any) -> None:
            self.btn_checkup.setEnabled(True)
            self.show_checkup(result)

        def _fail(err: str) -> None:
            self.btn_checkup.setEnabled(True)
            self.notice.emit(f"Could not check your folders: {err}", None)

        run_async(_work, _done, _fail, parent=self)

    def show_checkup(self, result: Any) -> None:
        from download_sorter.ui.folders.checkup_sheet import CheckupDialog

        dlg = CheckupDialog(result, claude_on=bool(self.service.config.claude_connection_enabled), parent=self)
        dlg.ask_claude.connect(lambda: self.ask_claude(result))
        self.last_checkup_dialog = dlg
        if self.exec_checkup(dlg):
            self.apply_checkup(result, dlg.chosen())
            twins = dlg.chosen_twins()
            if twins:
                self.combine_twins(twins)

    def combine_twins(self, chosen: list[tuple[Any, str]]) -> None:
        """Put each ticked folder kept twice together, off the GUI thread, with one Undo for all of them."""
        svc = self.service

        def _work(progress: Callable[..., None]) -> dict[str, Any]:
            runs: list[dict[str, Any]] = []
            for twin, keep in chosen:
                other = twin.b if keep == twin.a else twin.a
                res = svc.combine_twin_folders(keep, other, on_progress=progress)
                res["name"] = twin.name
                runs.append(res)
            return {"runs": runs}

        def _done(res: dict[str, Any]) -> None:
            runs = list(res.get("runs") or [])
            undo_parts = [(str(r.get("batch_id") or ""), list(r.get("removed_dirs") or [])) for r in runs]
            undo_parts = [(b, d) for b, d in undo_parts if b or d]
            moved = sum(int(r.get("moved_count", 0)) for r in runs)
            kept = sum(int(r.get("kept_copies", 0)) for r in runs)
            conflicts = sum(len(r.get("conflicts") or []) for r in runs)
            refused = [r.get("name", "") for r in runs if not r.get("ok", True)]
            names = ", ".join(f"“{r.get('name', '')}”" for r in runs if r.get("ok", True))
            if not undo_parts:
                why = " Those folders couldn't be combined." if refused else ""
                self.notice.emit(f"Nothing moved.{why}", None)
                return
            bits = [f"Put {names} together: {moved} file{'s' if moved != 1 else ''} moved"]
            if kept:
                bits.append(f"{kept} exact cop{'ies' if kept != 1 else 'y'} kept aside")
            if conflicts:
                bits.append(f"{conflicts} with different contents left for you")
            message = ", ".join(bits) + "."

            def _undo() -> None:
                def _uwork(progress: Callable[..., None]) -> dict[str, Any]:
                    runs = [svc.undo_twin_combine(batch, dirs, on_progress=progress) for batch, dirs in undo_parts]
                    return {"restored": sum(int(r.get("restored", 0)) for r in runs), "left": left_behind_sentence(runs)}

                def _udone(r: dict[str, Any]) -> None:
                    n = int(r.get("restored", 0))
                    self.notice.emit(f"Put {n} file{'s' if n != 1 else ''} back where they were. {r.get('left', '')}".rstrip(), None)
                    QTimer.singleShot(0, self.scan_disk)

                self.run_action(_uwork, _udone, "Putting files back")

            self.last_undo = _undo
            self.notice.emit(message, _undo)
            QTimer.singleShot(0, self.scan_disk)

        self.run_action(_work, _done, "Putting folders together")

    def exec_checkup(self, dlg: QDialog) -> bool:
        """Show the sheet and return True when the person pressed Apply. Tests replace this."""
        return dlg.exec() == QDialog.DialogCode.Accepted

    def apply_checkup(self, result: Any, chosen: list[Any]) -> None:
        """Run the ticked changes: one edit with one Undo, then each project put in Done."""
        from download_sorter import checkup as ck

        root = self.service.watch_root
        cfg = copy.deepcopy(self.service.config)
        empties = [f.folders[0] for f in chosen if f.kind == ck.EMPTY and f.removable and f.folders]
        chosen = [f for f in chosen if f.kind != ck.EMPTY]
        if empties:
            self.remove_empty_folders(empties)
        if not chosen:
            return

        def planner(folders: list[str], c: Config, sources: list[Path]) -> Any:
            return self.service.plan_fill(folders, cfg=c, sources=sources)

        try:
            change, done = ck.build_apply(root, cfg, chosen, planner)
        except fd.DesignerError as exc:
            self.notice.emit(str(exc), None)
            return
        if change is not None:
            if not self._ok_to_move_folders(change):
                return
            self.commit(change.config, change.message, change=change)
        for folder in done:
            self.apply(lambda c, f=folder: fd.set_project_done(c, f, True))
        QTimer.singleShot(0, self.scan_disk)

    def ask_claude(self, result: Any = None) -> None:
        """Open the Claude app with a tidy-up request filled in, or Settings when the connection is off."""
        from download_sorter import checkup as ck

        if not self.service.config.claude_connection_enabled:
            self.action_requested.emit("open_prefs_section", "claude")
            return
        link = ck.claude_link(ck.claude_request(result))
        self.claude_link_opened = link
        if not QDesktopServices.openUrl(QUrl(link)):
            self.notice.emit("The Claude app didn't open. Install it, or open it and ask it to tidy your folders.", None)

    # ------------------------------------------------------------------
    # Other places (folders outside Downloads) and Ready to move on
    # ------------------------------------------------------------------
    def place_at(self, path: str) -> Any:
        for place in self.config().other_places:
            if place.path == path:
                return place
        return None

    def _refresh_places(self) -> None:
        self.places.load(list(self.config().other_places), selected=self._selected_place if self._page == PAGE_PLACE else "")
        self.places.set_ready(len(self.ready_to_show(self._ready)))

    def ready_to_show(self, items: list[Any], *, now: float | None = None) -> list[Any]:
        """Ready files the sidebar mentions: after "Not now", only files that weren't listed then, until it runs out."""
        cfg = self.config()
        if (time.time() if now is None else now) >= float(cfg.inbox_snooze_until or 0.0):
            return list(items)
        snoozed = {str(p).lower() for p in cfg.inbox_snoozed}
        return [i for i in items if str(i.src).lower() not in snoozed]

    def _save_quietly(self, edit: Callable[[Config], None]) -> None:
        """Save a small setting with no note or Undo (snoozing, files kept in Downloads)."""
        cfg = copy.deepcopy(self.config())
        edit(cfg)
        self.config_committed.emit(cfg)

    def open_place(self, path: str) -> None:
        if self.place_at(path) is None:
            return
        self._selected_place = path
        self.places.set_selected(path)
        self.show_page(PAGE_PLACE)

    def exec_dialog(self, dlg: QDialog) -> bool:
        """Show a sheet and return True when the person pressed its main button. Tests replace this."""
        return dlg.exec() == QDialog.DialogCode.Accepted

    def _top_folders(self) -> list[str]:
        tops = sorted({rel.split("\\", 1)[0] for rel in self._disk_dirs.values() if rel}, key=str.lower)
        return [t for t in tops if t.lower() not in ("duplicates", "projects")]

    def add_place(self) -> None:
        """Add a place outside Downloads. Nothing moves; files already in Downloads are listed afterwards."""
        from download_sorter.ui.folders.places import AddPlaceSheet

        cfg = self.config()
        dlg = AddPlaceSheet(cfg, self.service.watch_root, self._top_folders(), parent=self)
        self.last_place_sheet = dlg
        if not self.exec_dialog(dlg):
            return
        place = dlg.place()
        new = copy.deepcopy(cfg)
        new.other_places.append(place)
        if place.when == "later":
            new.inbox_enabled = True
        self._selected_place = place.path
        self._page = PAGE_PLACE
        self.commit(new, f"Added “{place.name}” as a place outside Downloads")
        QTimer.singleShot(0, lambda: self.open_ready(only_if_any=True))

    def edit_place(self, path: str) -> None:
        from download_sorter.ui.folders.places import AddPlaceSheet

        cfg = self.config()
        place = self.place_at(path)
        if place is None:
            return
        dlg = AddPlaceSheet(cfg, self.service.watch_root, self._top_folders(), place=place, parent=self)
        self.last_place_sheet = dlg
        if not self.exec_dialog(dlg):
            return
        changed = dlg.place()
        new = copy.deepcopy(cfg)
        new.other_places = [changed if p.path == path else p for p in new.other_places]
        if changed.when == "later":
            new.inbox_enabled = True
        self.commit(new, f"Changed what goes to “{changed.name}”")
        QTimer.singleShot(0, lambda: self.open_ready(only_if_any=True))

    def toggle_place_when(self, path: str) -> None:
        place = self.place_at(path)
        if place is None:
            return
        new = copy.deepcopy(self.config())
        for p in new.other_places:
            if p.path == path:
                p.when = "later" if p.when == "now" else "now"
                if p.when == "later":
                    new.inbox_enabled = True
                msg = (
                    f"Files go to “{p.name}” right away"
                    if p.when == "now"
                    else f"Files go to “{p.name}” after {new.inbox_days} days in Downloads"
                )
        self.commit(new, msg)
        self.refresh_ready()

    def remove_place(self, path: str) -> None:
        """Take a place off the list. The folder and its files are never touched."""
        place = self.place_at(path)
        if place is None:
            return
        new = copy.deepcopy(self.config())
        new.other_places = [p for p in new.other_places if p.path != path]
        self._selected_place = ""
        self._page = PAGE_EMPTY
        self.commit(new, f"Stopped sending files to “{place.name}”. The folder wasn't touched.")
        self._select_first_folder()
        self.refresh_ready()

    def refresh_ready(self) -> None:
        """Count the files ready to move on, off the GUI thread."""
        cfg = self.config()
        if not cfg.other_places:
            self._ready = []
            self.places.set_ready(0)
            return
        if self._ready_running:
            return
        self._ready_running = True
        svc = self.service

        def _done(items: list[Any]) -> None:
            self._ready_running = False
            if not shiboken6.isValid(self):
                return
            self._ready = list(items)
            self.places.set_ready(len(self.ready_to_show(self._ready)))

        def _fail(_err: str) -> None:
            self._ready_running = False

        run_async(svc.find_ready_to_move_on, _done, _fail, parent=self)

    def open_ready(self, only_if_any: bool = False) -> None:
        """List what is ready to move on (read fresh), then move the ticked files. One Undo."""
        from download_sorter.ui.folders.places import ReadyDialog

        svc = self.service

        def _done(items: list[Any]) -> None:
            if not shiboken6.isValid(self):
                return
            self._ready = list(items)
            if not items:
                self.places.set_ready(0)
                if not only_if_any:
                    self.notice.emit("Nothing is ready to move on right now.", None)
                return
            dlg = ReadyDialog(self.config(), items, parent=self)
            self.last_ready_dialog = dlg
            if self.exec_dialog(dlg):
                if dlg.keep_unticked() and dlg.unticked():
                    keep = [i.src for i in dlg.unticked()]
                    self._save_quietly(lambda c: setattr(c, "inbox_keep", [*c.inbox_keep, *keep]))
                self._ready = [i for i in self._ready if i not in dlg.chosen()]
                self.move_ready(dlg.chosen())
            elif dlg.not_now:
                until = time.time() + 86400.0 * op_snooze_days()
                listed = [i.src for i in items]

                def _snooze(c: Config) -> None:
                    c.inbox_snooze_until = until
                    c.inbox_snoozed = listed

                self._save_quietly(_snooze)
            self.places.set_ready(len(self.ready_to_show(self._ready)))

        run_async(svc.find_ready_to_move_on, _done, lambda err: self.notice.emit(f"Could not look in Downloads: {err}", None), parent=self)

    def move_ready(self, items: list[Any]) -> None:
        if not items:
            return
        svc = self.service

        def _work(progress: Callable[..., None]) -> dict[str, Any]:
            return svc.move_on_to_places(items, on_progress=progress)

        def _done(res: dict[str, Any]) -> None:
            n = int(res.get("moved_count", 0))
            batch = str(res.get("batch_id") or "")
            skipped = len(res.get("skipped", []))
            tail = f" {skipped} stayed in Downloads." if skipped else ""
            if n and batch:
                self.notice.emit(
                    f"Moved {n} file{'s' if n != 1 else ''} on to {'their places' if n != 1 else 'its place'}.{tail}",
                    lambda b=batch: self.undo_batch(b),
                )
            else:
                self.notice.emit(f"Nothing moved.{tail}", None)
            QTimer.singleShot(0, self.scan_disk)

        self.run_action(_work, _done, "Moving files on")

    def undo_batch(self, *batch_ids: str) -> None:
        """Undo batches this screen ran (moving on, combining folders), off the GUI thread."""
        if not self.ok_to_undo(list(batch_ids)):
            return
        svc = self.service

        def _work(progress: Callable[..., None]) -> dict[str, Any]:
            runs = [svc.undo_batch_id(b, on_progress=progress) for b in batch_ids]
            return {"restored": sum(int(r.get("restored", 0)) for r in runs), "left": left_behind_sentence(runs)}

        def _done(res: dict[str, Any]) -> None:
            n = int(res.get("restored", 0))
            self.notice.emit(f"Put {n} file{'s' if n != 1 else ''} back. {res.get('left', '')}".rstrip(), None)
            QTimer.singleShot(0, self.scan_disk)

        self.run_action(_work, _done, "Putting files back")

    def run_welcome(
        self,
        *,
        change_folder: Callable[[], str] | None = None,
        finished: Callable[[], None] | None = None,
    ) -> None:
        """First launch: show where the files already in Downloads would go, then do what was picked.

        ``finished`` runs once the welcome has closed and those files are marked to stay
        put. Automatic sorting must not start before that.
        """
        from download_sorter.ui import welcome

        if self._welcome_running:
            return
        self._welcome_running = True

        def _failed(err: str) -> None:
            self._welcome_running = False
            # Sorting stays off, so nothing can move unasked. The welcome shows again next time.
            logging.warning("The first setup did not finish: %s", err)
            self.notice.emit("Setup did not finish, so nothing is sorted yet. Close and open Download Sorter to try again.", None)

        def _look(then: Callable[[dict[str, Any]], None]) -> None:
            cfg = copy.deepcopy(self.config())
            root = str(self.service.watch_root)

            def _unreadable(err: str) -> None:
                logging.warning("Could not read %s for the welcome: %s", root, err)
                then({"root": root, "there": set(), "plan": welcome.SetupPlan(unreadable=True)})

            run_async(lambda: self._setup_state(cfg), then, _unreadable, parent=self)

        def _ask(state: dict[str, Any]) -> None:
            seen = {"state": state}

            def _look_again(show: Callable[[Any], None]) -> None:
                def _shown(new: dict[str, Any]) -> None:
                    seen["state"] = new
                    if shiboken6.isValid(sheet):
                        show(new["plan"])

                _look(_shown)

            sheet = welcome.WelcomeSheet(
                str(self.service.watch_root),
                state["plan"],
                change_folder=change_folder,
                look_again=_look_again,
                parent=self.window(),
            )
            sheet.exec()
            answer, state = sheet.answer, seen["state"]
            there: set[str] | None = state["there"]
            if state["root"] != str(self.service.watch_root):
                # Closed while the newly picked folder was still being read.
                answer, there = welcome.LEAVE, None
            elif state["plan"].unreadable:
                self._welcome_running = False
                self.notice.emit(
                    "Nothing is sorted yet, because I can't open your Downloads folder. "
                    "Open Download Sorter again when it's there.",
                    None,
                )
                return
            run_async(lambda: self.service.leave_loose_files(there), lambda _n: _closed(answer, state), _failed, parent=self)

        def _closed(answer: str, state: dict[str, Any]) -> None:
            self._welcome_running = False
            if state["root"] == str(self.service.watch_root):
                # Pictures instead of a new Images, when that is the folder they already have.
                before = self.config()
                after = fd.use_kind_folders(copy.deepcopy(before), state["plan"].existing)
                if after.to_dict() != before.to_dict():
                    self.config_committed.emit(after)
            if finished is not None:
                finished()
            plan = state["plan"]
            self.page_first.wait_for_download(state["there"])
            if answer == welcome.MOVE:
                self.first_move_requested.emit({item.path: item.dest for item in plan.items})
            elif answer == welcome.REVIEW:
                self._review_first_files(plan.items, plan.staying)
            else:
                self.show_first_left(len(plan.items) + plan.staying)
            self.scan_disk()

        _look(_ask)

    def _setup_state(self, cfg: Config) -> dict[str, Any]:
        """What the welcome shows about Downloads, worked out with the folders they already have.

        Reads the disk: call it off the main thread.
        """
        from download_sorter.ui.welcome import SetupPlan

        root = self.service.watch_root
        tops = sorted(
            (p.name for p in root.iterdir() if p.is_dir() and not p.name.startswith((".", "$", "~"))), key=str.lower
        )
        cfg = fd.use_kind_folders(cfg, tops)
        loose = [
            candidate_from_path(p)
            for p in sorted(root.iterdir(), key=lambda p: p.name.lower())
            if p.is_file() and not p.name.startswith(".")
        ]
        self.service.refresh_project_uses(max_age=60.0)
        decisions = _route_files(loose, self.service.list_held_3mf(), cfg, self.service.project_hold)
        return {
            "root": str(root),
            "there": {str(cand.path.resolve()) for cand in loose if cand.path is not None},
            "plan": SetupPlan(
                items=fixes.build_plan(decisions, cfg),
                existing=tops,
                staying=sum(1 for _cand, dec in decisions if dec.action == "leave"),
            ),
        }

    def _show_first_files(self) -> None:
        items = self.review_plan()
        if items:
            self._review_first_files(items, self._loose_count() - len(items))
        else:
            self.notice.emit("No folder takes the files in Downloads yet, so they stay where they are.", None)

    def _loose_count(self) -> int:
        """Loose files that move or stay, without the ones Windows keeps there (desktop.ini)."""
        return sum(1 for _cand, dec in self._route_all() if dec.action in ("move", "leave"))

    def _review_first_files(self, items: list[fixes.PlanItem], staying: int) -> None:
        dlg = TidyReviewDialog(
            items,
            self,
            folders=self.move_targets(),
            save_rule=self.save_fix_rule,
            save_project=self.save_project,
            route=self.route_item,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.first_move_requested.emit(dlg.plan())
        else:
            self.show_first_left(len(items) + staying)

    def show_first_moved(self, res: dict[str, Any], note: str = "") -> None:
        """The welcome's move finished. ``note`` says why some files stayed, if any did."""
        from download_sorter.ui.folders.first_steps import top_folder

        moved = list(res.get("moved") or [])
        if not moved:
            self.show_first_left(self._loose_count())
            if note:
                self.page_first.body.setText(note)
            return
        tops = {top_folder(str(m.get("dest_path") or ""), self.service.watch_root.resolve()).lower() for m in moved}
        self.page_first.show_moved(len(moved), len(tops), str(res.get("batch_id") or ""), note)
        self.show_page(PAGE_FIRST)

    def show_first_left(self, files: int) -> None:
        self.page_first.show_left(files)
        self.show_page(PAGE_FIRST)

    def note_new_moves(self, moves: list[dict[str, Any]]) -> None:
        """Files were just sorted: show the first new download on the page that waits for it."""
        from download_sorter.ui.folders.first_steps import top_folder

        page = self.page_first
        first = next((m for m in moves if page.is_first_download(m)), None)
        if first is not None:
            page.show_first_download(first, top_folder(str(first.get("dest_path") or ""), self.service.watch_root.resolve()))

    def _pick_for_first_download(self, record: dict[str, Any], button: QWidget) -> None:
        path = Path(str(record.get("dest_path") or ""))
        try:
            now = fd.norm_path(str(path.parent.relative_to(self.service.watch_root.resolve())))
        except ValueError:
            now = ""
        menu = folder_menu(self, self.move_targets(), now, lambda dest: self.refile_requested.emit([path], dest, now))
        menu.exec(button.mapToGlobal(button.rect().bottomLeft()))

    def _open_downloads(self) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.service.watch_root)))

    def _leave_first_steps(self) -> None:
        self._page = PAGE_EMPTY
        self._selected = ""
        self._select_first_folder()
        if self._page == PAGE_EMPTY:
            self.show_page(PAGE_EMPTY)

    def use_existing_folders(self, when_none: str = "") -> None:
        """Offer the folders already in Downloads as sorting folders. Nothing moves.

        ``when_none`` replaces the message shown when there is nothing new to offer.
        """
        from download_sorter.architecture import scan_existing_folders

        root = self.service.watch_root

        def _done(res: dict[str, Any]) -> None:
            scanned = res["architecture"]
            new = fd.new_folders_in(self.config(), scanned)
            if not new:
                self.notice.emit(when_none or "Every folder in your Downloads is already listed here.", None)
                return
            dlg = PickListDialog(
                "Use my existing folders",
                "These folders are already in your Downloads. New files will be sorted into the ticked ones. "
                "No folders are made and no files move.",
                [(_crumb(p), p) for p in new],
                "Use these folders",
                parent=self,
                tip="Sort new files into the ticked folders you already have",
                count_text=lambda n: "Use this folder" if n == 1 else f"Use these {n} folders",
            )
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return
            chosen = dlg.chosen()
            if self.apply(lambda cfg: fd.adopt_existing_folders(cfg, scanned, chosen)):
                self._selected = chosen[0]
                self.show_page(PAGE_FOLDER)

        run_async(
            lambda: scan_existing_folders(root),
            _done,
            lambda err: self.notice.emit(f"Could not read your Downloads: {err}", None),
            parent=self,
        )

    def new_folder(self, parent_path: str = "", kind: str = "") -> None:
        if not parent_path:
            self.new_top_folder(kind)
            return
        arch = fd.working_architecture(self.config())
        where = parent_path.split("\\")[-1] if parent_path else "Downloads"
        dlg = NameDialog(
            "New folder",
            lambda text: fd.check_folder_name(arch, text, parent_path),
            hint=f"It goes inside {where}. You choose what lands in it next.",
            parent=self,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        name = dlg.value()
        if self.apply(lambda cfg: fd.add_folder(cfg, name, parent_path)):
            self.show_page(PAGE_FOLDER)

    def new_top_folder(self, kind: str = "") -> None:
        """Ask "Kinds of files" or "Everything for one project", then make it with a live preview."""
        from download_sorter.ui.folders.new_folder_sheet import KIND_PROJECT, NewFolderSheet

        if kind == KIND_PROJECT:
            self.new_project()
            return
        svc = self.service

        def _planner(cfg: Config, path: str) -> Any:
            return svc.plan_fill(path, cfg=cfg)

        sheet = NewFolderSheet(copy.deepcopy(self.config()), list(self._loose), self, start=kind, planner=_planner)
        if sheet.exec() != QDialog.DialogCode.Accepted:
            return
        plan = sheet.plan

        def _with_plan(change: fd.Change) -> fd.Change:
            # The files the person saw in the sheet are the ones that move: no second question.
            if plan is not None and [fd.norm_path(f).lower() for f in plan.folders] == [
                p.lower() for p in change.all_fill_paths()
            ]:
                change.approved_plan = plan
            return change

        if sheet.kind == KIND_PROJECT:
            QTimer.singleShot(0, self.new_project)
            return
        name, exts = sheet.name, list(sheet.extensions)
        if self.apply(lambda cfg: _with_plan(fd.add_folder(cfg, name, "", fd.FolderCues(extensions=exts)))):
            self.show_page(PAGE_FOLDER)

    def new_project(self, word: str = "", from_folder: str = "") -> None:
        """Make a project from a word: show every file with it in Downloads, move the ticked ones in.

        The sheet plans with the same planner the move uses, and only the plan the
        person approved runs. ``from_folder`` is a type folder whose word becomes the
        project; that folder goes back to sorting by type only in the same step.
        """
        from download_sorter.ui.folders.new_project_sheet import NewProjectSheet, project_change

        svc = self.service

        def _planner(folders: list[str], cfg: Config, sources: list[Path]) -> Any:
            return svc.plan_fill(folders, cfg=cfg, sources=sources)

        sheet = NewProjectSheet(
            copy.deepcopy(self.config()), svc.watch_root, _planner, self, word=word, from_folder=from_folder
        )
        if sheet.exec() != QDialog.DialogCode.Accepted:
            return
        if self.apply(lambda cfg: project_change(cfg, sheet)):
            self.show_page(PAGE_FOLDER)

    def rename_folder(self, path: str) -> None:
        arch = fd.working_architecture(self.config())
        leaf = fd.norm_path(path).split("\\")[-1]
        parent = "\\".join(fd.norm_path(path).split("\\")[:-1])
        dlg = NameDialog(
            "Rename folder",
            lambda text: fd.check_folder_name(arch, text, parent, ignore_path=path),
            initial=leaf,
            hint="Files already inside move with it.",
            parent=self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            name = dlg.value()
            self.apply(lambda cfg: fd.rename_folder(cfg, path, name))

    def remove_folder(self, path: str) -> None:
        info = fd.removal_summary(self.config(), path)
        if not info.get("name"):
            return
        where = info["parent"].split("\\")[-1] if info["parent"] else "Downloads"
        lines = [f"Files inside “{info['name']}” will move to {where}. Nothing is deleted."]
        if info["subfolders"]:
            n = info["subfolders"]
            lines.append(f"The {n} folder{'s' if n != 1 else ''} inside it go too, and their files move to {where}.")
        if info["rules"]:
            n = info["rules"]
            lines.append(f"{n} rule{'s' if n != 1 else ''} that send files here will be removed.")
        box = QMessageBox(self)
        box.setWindowTitle("Remove folder")
        box.setText(f"Remove “{info['name']}”?")
        box.setInformativeText("\n\n".join(lines))
        remove = box.addButton("Remove", QMessageBox.ButtonRole.DestructiveRole)
        box.addButton("Cancel", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() is remove:
            self.apply(lambda cfg: fd.remove_folder(cfg, path))

    def _pick_folder(self, title: str, choices: list[str]) -> str | None:
        if not choices:
            self.notice.emit("There is nowhere this folder can go.", None)
            return None
        labels = ["Downloads (top level)" if c == "" else _crumb(c) for c in choices]
        label, ok = QInputDialog.getItem(self, title, "Choose a folder:", labels, 0, False)
        if not ok:
            return None
        return choices[labels.index(label)]

    def _open_folder_menu(self, path: str, global_pos: QPoint) -> None:
        if not path:
            return
        if self.is_unlisted(path):
            menu = QMenu(self)
            menu.addAction("Sort files here too").triggered.connect(lambda: self.add_unlisted(path))
            if fd.can_become_project(self.config(), path):
                menu.addAction("Make this a project…").triggered.connect(lambda: self.make_project_from(path))
            menu.addAction("Move its files into…").triggered.connect(lambda: self.select_path(path))
            menu.addAction("Show in File Explorer").triggered.connect(
                lambda: self.action_requested.emit("tree:open_explorer", path)
            )
            menu.exec(global_pos)
            return
        cfg = self.config()
        leaf = fd.norm_path(path).split("\\")[-1]
        menu = QMenu(self)
        project = fd.project_at(cfg, path)
        if project is not None:
            menu.addAction("Bring back" if project.done else "Mark done").triggered.connect(
                lambda: self.apply(lambda c, d=not project.done: fd.set_project_done(c, path, d))
            )
            menu.addAction(make_vector_icon("edit", "#F5F5F7", 14), "Rename…").triggered.connect(lambda: self.rename_folder(path))
            menu.addAction("Show in File Explorer").triggered.connect(lambda: self.action_requested.emit("tree:open_explorer", path))
            menu.addSeparator()
            menu.addAction(make_vector_icon("trash", "#FF453A", 14), f"Remove “{_elide(leaf, 24)}”…").triggered.connect(
                lambda: self.remove_folder(path)
            )
            menu.exec(global_pos)
            return
        arch = fd.working_architecture(cfg)
        node = fd.find_node(arch, path)
        act_new = menu.addAction(make_vector_icon("plus", "#F5F5F7", 14), "New folder inside…")
        act_new.setEnabled(bool(node and node.tier < arch.MAX_TIERS))
        act_new.triggered.connect(lambda: self.new_folder(path))
        menu.addAction(make_vector_icon("edit", "#F5F5F7", 14), "Rename…").triggered.connect(lambda: self.rename_folder(path))
        move_menu = menu.addMenu("Move to")
        targets = fd.valid_move_targets(cfg, path)
        for tgt in targets:
            act = move_menu.addAction("Downloads (top level)" if tgt == "" else _crumb(tgt))
            act.triggered.connect(lambda _=False, t=tgt: self.move_folder(path, t))
        move_menu.setEnabled(bool(targets))
        merge_menu = menu.addMenu("Combine with")
        merges = fd.merge_targets(cfg, path)
        for tgt in merges:
            act = merge_menu.addAction(_crumb(tgt))
            act.triggered.connect(lambda _=False, t=tgt: self._confirm_merge(path, t))
        merge_menu.setEnabled(bool(merges))
        menu.addSeparator()
        if fd.can_become_project(cfg, path):
            menu.addAction("Make this a project…").triggered.connect(lambda: self.make_project_from(path))
        menu.addAction("Find projects inside").triggered.connect(lambda: self.find_projects(path))
        menu.addAction("Show in File Explorer").triggered.connect(lambda: self.action_requested.emit("tree:open_explorer", path))
        menu.addSeparator()
        menu.addAction(make_vector_icon("trash", "#FF453A", 14), f"Remove “{_elide(leaf, 24)}”…").triggered.connect(
            lambda: self.remove_folder(path)
        )
        menu.exec(global_pos)

    def _confirm_merge(self, src: str, dst: str) -> None:
        s, d = src.split("\\")[-1], dst.split("\\")[-1]
        ans = QMessageBox.question(
            self,
            "Combine folders",
            f"Move everything in “{s}” into “{d}” and remove “{s}”?\n\nFiles are moved, never deleted. You can undo this.",
        )
        if ans == QMessageBox.StandardButton.Yes:
            self.apply(lambda cfg: fd.merge_folder(cfg, src, dst))

    def _open_new_menu(self) -> None:
        sel = self.selected_path()
        if not sel:
            self.new_folder("")
            return
        if fd.in_projects_area(sel):
            self.new_folder("")
            return
        menu = QMenu(self)
        menu.addAction("New folder in Downloads…").triggered.connect(lambda: self.new_folder(""))
        menu.addAction(f"New folder inside “{_elide(sel.split(chr(92))[-1], 22)}”…").triggered.connect(
            lambda: self.new_folder(sel)
        )
        menu.addSeparator()
        menu.addAction("New project from a word…").triggered.connect(lambda: self.new_project())
        menu.exec(QCursor.pos())

    # ------------------------------------------------------------------
    # Still in Downloads + Tidy
    # ------------------------------------------------------------------
    def _refresh_tray(self) -> None:
        decisions = self._route_all()
        opened = not self.tray_list.isHidden()
        self.tray_list.clear()
        movable = sum(1 for _cand, dec in decisions if dec.action == "move" and dec.relative_dest is not None)
        outside = {it.path: it.goes_to for it in self.review_plan() if it.place} if opened and self._places_there else {}
        for cand, dec in decisions if opened else ():
            dest = self._dest_folder(dec)
            if dest:
                place = outside.get(str(cand.path or cand.filename), "")
                text = f"{cand.filename}    →  {place or dest.replace(chr(92), ' › ')}"
            elif dec.match_type == "hold":
                text = f"{cand.filename}    ·  waiting"
            elif dec.match_type == PROJECT_HOLD:
                text = f"{cand.filename}    ·  {dec.reason[0].lower()}{dec.reason[1:]}"
            else:
                text = f"{cand.filename}    ·  stays here"
            item = QListWidgetItem(text)
            item.setData(ROLE_PATH, str(cand.path or cand.filename))
            item.setToolTip(dec.reason)
            self.tray_list.addItem(item)
        n = len(decisions)
        arrow = "▾" if opened else "▸"
        # Say the same number Tidy says: how many it would move, then the rest.
        rest = n - movable
        if not n:
            label = f"{arrow}  Downloads is tidy"
        elif not rest:
            label = f"{arrow}  Still in Downloads  ·  {n}"
        elif not movable:
            label = f"{arrow}  Still in Downloads  ·  {n} staying"
        else:
            label = f"{arrow}  Still in Downloads  ·  {movable} to tidy, {rest} staying"
        self.tray_toggle.setText(label)
        self.btn_tidy.setText(f"Tidy {movable} file{'s' if movable != 1 else ''}" if movable else "Tidy")
        self.btn_tidy.setEnabled(movable > 0)

    def _toggle_tray(self) -> None:
        show = self.tray_list.isHidden()
        self.tray_list.setVisible(show)
        self.tray_tip.setVisible(show)
        if show:
            fade_in(self.tray_list, 160)
        self._refresh_tray()

    def planned_moves(self) -> list[tuple[str, str]]:
        return [
            (c.filename, self._dest_folder(d))
            for c, d in self._route_all()
            if d.action == "move" and self._dest_folder(d)
        ]

    def move_targets(self) -> list[str]:
        """Every folder a file can be moved to, in tree order."""
        cfg = self.config()
        arch = fd.working_architecture(cfg)
        out = {fd.path_of(arch, n).lower(): fd.path_of(arch, n) for n in arch.nodes}
        other = fd.norm_path(cfg.default_folder)
        if other and cfg.fallback_mode == "other":
            out.setdefault(other.lower(), other)
        return sorted(out.values(), key=str.lower)

    def review_plan(self) -> list[fixes.PlanItem]:
        return fixes.build_plan(self._route_all(), self.config(), self._places_there)

    def save_fix_rule(self, opt: fixes.RuleOption, dest: str) -> str:
        """Save a rule made from a fix. Returns a problem to show, or ""."""
        try:
            cfg, rule = fixes.add_fix_rule(copy.deepcopy(self.config()), opt, dest)
        except fixes.FixError as exc:
            return str(exc)
        self.commit(cfg, f"Rule saved: {fixes.rule_sentence(rule)}")
        return ""

    def save_project(self, name: str, words: list[str]) -> str:
        """Make a project. Returns a problem to show, or ""."""
        try:
            cfg, project = fixes.add_project(copy.deepcopy(self.config()), name, words)
        except fixes.FixError as exc:
            return str(exc)
        self.commit(cfg, f"Made the {project.name} project")
        return ""

    def review_and_tidy(self) -> None:
        items = self.review_plan()
        if not items:
            return
        dlg = TidyReviewDialog(
            items,
            self,
            folders=self.move_targets(),
            save_rule=self.save_fix_rule,
            save_project=self.save_project,
            route=self.route_item,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.tidy_plan_requested.emit(dlg.plan())
        else:
            QTimer.singleShot(0, self.refresh)

    def route_item(self, item: Any) -> tuple[str, str]:
        """Where the current settings send a Tidy item: ``(folder, matched rule)``.

        Names only (no file reads), so it is cheap enough for the review screen.
        """
        cand = FileCandidate(filename=str(item.filename), source_url=str(getattr(item, "source_url", "") or ""))
        dec = evaluate(cand, self.service.config, include_trace=False)
        return fixes.dest_folder(dec), str(dec.matched_rule or "")

    def _open_tray_menu(self, pos: QPoint) -> None:
        item = self.tray_list.itemAt(pos)
        if item is not None:
            self._open_tray_menu_for(item, self.tray_list.viewport().mapToGlobal(pos))

    def _open_tray_menu_for(self, item: QListWidgetItem, global_pos: QPoint | None = None) -> None:
        raw = str(item.data(ROLE_PATH) or "")
        path = Path(raw)
        folders = self.move_targets()
        if not folders:
            return
        dec = next((d for c, d in self._route_all() if str(c.path) == raw), None)
        now = self._dest_folder(dec) if dec is not None else ""
        menu = folder_menu(self, folders, now, lambda d: self.refile_requested.emit([path], d, now))
        menu.setTitle("Move to")
        menu.addSeparator()
        menu.addAction("Move to Recycle Bin…").triggered.connect(lambda: self.recycle_requested.emit([path]))
        menu.exec(global_pos or self.tray_list.mapToGlobal(self.tray_list.visualItemRect(item).bottomLeft()))


__all__ = ["FlowLayout", "FoldersTab", "NameDialog", "TidyReviewDialog"]
