"""The app side of the Claude connection: the approval card and what runs after it.

Requests arrive from the Claude connection helper over the app's local message
channel (``claude_submit``). Each one is checked (``claude_requests``), shown on
an approval card, and only run when the person presses Approve:

* moves run as one move plan through the no-overwrite mover, recorded in the
  history as a ``claude-`` batch (shown "by Claude" in Activity, undoable);
* folder changes are committed like an edit on the Folders screen, so they get
  that screen's Undo, and any loose files that now belong somewhere are shown
  in the usual move preview before they move.

The helper asks ``claude_status`` for the answer and may ask ``claude_undo``.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
import logging
import time
from typing import TYPE_CHECKING, Any
import uuid

from PySide6.QtCore import QObject, Qt, QTimer
from PySide6.QtWidgets import QDialog, QFrame, QHBoxLayout, QLabel, QScrollArea, QVBoxLayout, QWidget

from download_sorter.adobe_projects import uses_sentence
from download_sorter.claude_requests import (
    CLAUDE_BATCH_PREFIX,
    KIND_FOLDERS,
    KIND_MOVES,
    CardLine,
    ClaudeRequest,
    RequestError,
    build_folder_request,
    build_move_request,
    refreshed,
)
from download_sorter.folder_designer import folders_moved_by
from download_sorter.ipc import DeferredReply
from download_sorter.ui.workers import run_async

if TYPE_CHECKING:
    from download_sorter.ui.main_window import MainWindow

# Requests waiting for an answer at once; more are refused so Claude can't pile them up.
MAX_WAITING = 3

_CARD_STYLE = """
QDialog#ClaudeApproval { background: #1C1C1E; }
QLabel#ClaudeKicker { color: #FF9F0A; font-size: 12px; font-weight: 700; }
QLabel#ClaudeTitle { color: #F5F5F7; font-size: 20px; font-weight: 700; }
QLabel#ClaudeSub { color: #AEAEB2; font-size: 13px; }
QFrame#ClaudeList { background: #141416; border: 1px solid #2C2C2E; border-radius: 10px; }
QFrame#ClaudeLine { background: transparent; border: none; border-bottom: 1px solid #2C2C2E; }
QLabel#ClaudeLineTitle { color: #F5F5F7; font-size: 13px; font-weight: 600; }
QLabel#ClaudeLineNote { color: #AEAEB2; font-size: 12px; }
QLabel#ClaudeLineDetail { color: #D1D1D6; font-size: 12px; }
QLabel#ClaudeLineWhy { color: #98989D; font-size: 12px; }
QLabel#ClaudeFoot { color: #98989D; font-size: 12px; }
"""


def _label(text: str, name: str, parent: QWidget, *, wrap: bool = True) -> QLabel:
    lbl = QLabel(text, parent)
    lbl.setObjectName(name)
    lbl.setWordWrap(wrap)
    # Names and reasons come from Claude and from file names: always plain text.
    lbl.setTextFormat(Qt.TextFormat.PlainText)
    return lbl


class ClaudeApprovalDialog(QDialog):
    """"Claude wants to move 8 files": every folder and file, why, and Approve or Decline."""

    def __init__(self, req: ClaudeRequest, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        from download_sorter.ui.folders.folders_tab import _STYLE, _quiet_button

        self.req = req
        self.setObjectName("ClaudeApproval")
        self.setWindowTitle("Claude is asking")
        self.setModal(False)
        self.setMinimumWidth(560)
        self.setStyleSheet(_STYLE + _CARD_STYLE)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 18)
        lay.setSpacing(10)
        lay.addWidget(_label("FROM CLAUDE · WAITING FOR YOU", "ClaudeKicker", self))
        self.title = _label(req.headline, "ClaudeTitle", self)
        lay.addWidget(self.title)
        if req.note:
            lay.addWidget(_label(f"Claude says: {req.note}", "ClaudeSub", self))

        box = QFrame(self)
        box.setObjectName("ClaudeList")
        box_lay = QVBoxLayout(box)
        box_lay.setContentsMargins(14, 4, 14, 4)
        box_lay.setSpacing(0)
        for line in req.lines:
            row = QFrame(box)
            row.setObjectName("ClaudeLine")
            rl = QVBoxLayout(row)
            rl.setContentsMargins(0, 8, 0, 8)
            rl.setSpacing(2)
            top = QHBoxLayout()
            top.setSpacing(8)
            top.addWidget(_label(line.title, "ClaudeLineTitle", row), 1)
            if line.note:
                top.addWidget(_label(line.note, "ClaudeLineNote", row, wrap=False))
            rl.addLayout(top)
            if line.detail:
                rl.addWidget(_label(line.detail, "ClaudeLineDetail", row))
            if line.why:
                rl.addWidget(_label(line.why, "ClaudeLineWhy", row))
            box_lay.addWidget(row)
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(box)
        scroll.setMinimumHeight(min(420, 70 * max(1, len(req.lines)) + 12))
        lay.addWidget(scroll, 1)

        if req.skipped:
            shown = "; ".join(req.skipped[:4]) + (f" and {len(req.skipped) - 4} more" if len(req.skipped) > 4 else "")
            lay.addWidget(_label(f"Left out: {shown}", "ClaudeFoot", self))
        change = req.change
        if req.kind == KIND_FOLDERS and change is not None and (change.disk_moves or change.disk_removals or change.project_move):
            foot = (
                "Folders move with everything inside. Nothing is deleted or replaced, and Undo in the Folders "
                "screen or Activity puts it all back."
            )
        elif req.kind == KIND_FOLDERS:
            foot = "Only settings change now. If files then belong in a new place, you'll see them first."
        else:
            foot = "Nothing is deleted or replaced. You can undo this in Activity."
        lay.addWidget(_label(foot, "ClaudeFoot", self))

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.decline_btn = _quiet_button("Decline", "Say no: nothing changes", self)
        self.decline_btn.clicked.connect(self.reject)
        buttons.addWidget(self.decline_btn)
        self.approve_btn = _quiet_button(req.approve_label, "Do exactly what is listed above", self, "Primary")
        self.approve_btn.clicked.connect(self.accept)
        enabled = bool(req.change) or bool(req.plan and req.plan.moves)
        self.approve_btn.setEnabled(enabled)
        buttons.addWidget(self.approve_btn)
        lay.addLayout(buttons)
        # No default button: Enter must not approve by accident.
        self.decline_btn.setFocus()


@dataclass
class _Entry:
    request: ClaudeRequest
    status: str = "waiting"  # waiting, running, done, declined, failed, undone
    result: dict[str, Any] = field(default_factory=dict)
    batch_id: str = ""
    op_id: str = ""
    dialog: ClaudeApprovalDialog | None = None
    created: float = field(default_factory=time.time)


def _folder_files_text(change: Any) -> str:
    parts: list[str] = []
    if change.project_move:
        parts.append(
            "The project folder moves on disk now, with everything inside. If Projects already has a folder "
            "with that name, the person is asked what to do and the settings stay as they were."
        )
    if change.disk_moves or change.disk_removals:
        parts.append("Folders move on disk with their files; nothing is deleted.")
    if change.all_fill_paths():
        parts.append("Loose files that now belong in a new or changed folder are shown to the person before they move.")
    return " ".join(parts) or "No files needed to move."


class ClaudeBridge(QObject):
    """Holds Claude's requests for this run of the app and answers the helper about them."""

    def __init__(self, window: MainWindow, on_show: Callable[[], None] | None = None) -> None:
        super().__init__(window)
        self.window = window
        self.on_show = on_show
        self.entries: dict[str, _Entry] = {}

    # -- asking ------------------------------------------------------------
    def submit(self, raw: dict[str, Any]) -> dict[str, Any] | DeferredReply:
        if not self.window.service.config.claude_connection_enabled:
            return {"ok": False, "error": "The Claude connection is turned off in Settings."}
        waiting = [e for e in self.entries.values() if e.status == "waiting"]
        if len(waiting) >= MAX_WAITING:
            return {"ok": False, "error": "The person already has requests waiting. Check on those first."}
        kind = str(raw.get("kind") or "")
        request_id = uuid.uuid4().hex[:10]
        if kind == KIND_FOLDERS:
            try:
                req = build_folder_request(self.window.service.config, request_id, raw, root=self.window.service.watch_root)
            except RequestError as exc:
                return {"ok": False, "error": str(exc)}
            self._warn_about_projects(req)
            self._show(req)
            return {"ok": True, "request_id": request_id}
        if kind != KIND_MOVES:
            return {"ok": False, "error": f"Unknown request kind “{kind}”."}
        reply = DeferredReply()
        service = self.window.service

        def _done(result: object) -> None:
            if isinstance(result, ClaudeRequest):
                self._show(result)
                reply.resolve({"ok": True, "request_id": request_id})
            else:
                reply.resolve({"ok": False, "error": str(result)})

        def _work() -> object:
            # Reads the disk (file checks), so it runs off the GUI thread.
            try:
                return build_move_request(service, request_id, raw)
            except RequestError as exc:
                return str(exc)

        run_async(_work, _done, lambda msg: reply.resolve({"ok": False, "error": msg}), parent=self)
        return reply

    def _show(self, req: ClaudeRequest) -> None:
        entry = _Entry(req)
        self.entries[req.request_id] = entry
        if self.on_show is not None:
            try:
                self.on_show()
            except Exception:  # noqa: BLE001 - the card still shows
                logging.debug("Could not bring the window forward for Claude's request")
        dlg = ClaudeApprovalDialog(req, self.window)
        entry.dialog = dlg
        dlg.accepted.connect(lambda rid=req.request_id: QTimer.singleShot(0, lambda: self._approved(rid)))
        dlg.rejected.connect(lambda rid=req.request_id: self._declined(rid))
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    def _warn_about_projects(self, req: ClaudeRequest) -> None:
        """Say on the card when a folder change moves files an Adobe project uses."""
        if req.change is None:
            return
        uses = self.window.service.project_uses_in(folders_moved_by(req.change))
        req.change.uses_agreed = [use.project for use in uses]
        if uses:
            req.lines.append(CardLine(title="Adobe projects use files in there", why=uses_sentence(uses)))

    def _declined(self, request_id: str) -> None:
        entry = self.entries.get(request_id)
        if entry is None or entry.status != "waiting":
            return
        entry.status = "declined"
        entry.result = {"message": "The person declined. Nothing changed."}
        entry.dialog = None

    def _approved(self, request_id: str, tries: int = 0) -> None:
        entry = self.entries.get(request_id)
        if entry is None or entry.status not in ("waiting", "running"):
            return
        entry.status = "running"
        entry.dialog = None
        req = entry.request
        if req.kind == KIND_FOLDERS and req.change is not None:
            tab = getattr(self.window, "folders_tab", None)
            if tab is None:
                self._fail(entry, "The Folders screen is not ready.")
                return
            change = refreshed(req, self.window.service.config, self.window.service.watch_root)
            if change is None:
                self._fail(entry, "The folders changed while this request waited, so nothing was changed. Look at them again and ask once more.")
                self.window.banner.show_message(
                    "Your folders changed while Claude's request was waiting, so nothing was changed. Ask Claude again.",
                    kind="warning",
                )
                return
            tab.commit(change.config, change.message, change=change)
            entry.op_id = change.op_id
            entry.status = "done"
            entry.result = {
                "message": "Approved. The folder settings changed.",
                "changes": [line.title for line in req.lines],
                "files": _folder_files_text(change),
            }
            return
        plan = req.plan
        if plan is None or not plan.moves:
            self._fail(entry, "There was nothing to move.")
            return
        if getattr(self.window, "_action_running", False):
            if tries < 40:
                QTimer.singleShot(750, lambda: self._approved(request_id, tries + 1))
            else:
                self._fail(entry, "Another action kept running, so nothing moved.")
            return
        service = self.window.service

        def _work(report: Callable[[int, int, str], None]) -> dict[str, Any]:
            return service.execute_move_plan(plan, on_progress=report, create_folders=True, batch_prefix=CLAUDE_BATCH_PREFIX)

        def _done(res: Any) -> None:
            res = res if isinstance(res, dict) else {}
            entry.batch_id = str(res.get("batch_id") or "")
            entry.status = "done"
            entry.result = {
                "message": "Approved.",
                "moved": int(res.get("moved_count") or 0),
                "skipped": [f"{s.get('src', '')}: {s.get('why', '')}" for s in res.get("skipped") or []],
            }

        self.window._run_service_action(_work, _done, busy_text="Moving Claude's files…", pass_progress=True)

    def _fail(self, entry: _Entry, message: str) -> None:
        entry.status = "failed"
        entry.result = {"message": message}

    # -- answering the helper -------------------------------------------------
    def status(self, request_id: str) -> dict[str, Any]:
        entry = self.entries.get(str(request_id or ""))
        if entry is None:
            return {"ok": True, "request_id": request_id, "status": "unknown",
                    "message": "No request with that id since Download Sorter last started."}
        return {"ok": True, "request_id": request_id, "status": entry.status, **entry.result}

    def undo(self, request_id: str) -> dict[str, Any] | DeferredReply:
        entry = self.entries.get(str(request_id or ""))
        if entry is None or entry.status != "done":
            return {"ok": False, "error": "Only an approved request from this run of Download Sorter can be undone here. "
                    "The person can still use Undo in Activity."}
        if entry.op_id:
            tab = getattr(self.window, "folders_tab", None)
            if tab is None:
                return {"ok": False, "error": "The Folders screen is not ready."}
            op = tab.operation(entry.op_id)
            waiting = bool(op is not None and op.pending)
            tab.undo_operation(entry.op_id)
            entry.status = "undone"
            if waiting:
                return {"ok": True, "message": "Undo will run as soon as the files that are moving finish."}
            return {"ok": True, "message": "Undone: the folder settings (and any files that moved with them) are back."}
        if not entry.batch_id:
            return {"ok": False, "error": "Nothing moved, so there is nothing to undo."}
        reply = DeferredReply()
        db = self.window.service.db
        batch_id = entry.batch_id

        def _work() -> dict[str, Any]:
            from download_sorter.fs_ops import undo_batch

            return undo_batch(db, batch_id)

        def _done(res: Any) -> None:
            entry.status = "undone"
            res = res if isinstance(res, dict) else {}
            try:
                self.window.refresh_all()
            finally:
                reply.resolve({"ok": True, "message": "Undone.", **{k: v for k, v in res.items() if isinstance(v, (int, str))}})

        run_async(_work, _done, lambda msg: reply.resolve({"ok": False, "error": msg}), parent=self)
        return reply


__all__ = ["ClaudeApprovalDialog", "ClaudeBridge", "MAX_WAITING"]
