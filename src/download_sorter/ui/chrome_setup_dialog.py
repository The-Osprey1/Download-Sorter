"""The "Add to Chrome" window: one click does the setup, then it walks through Chrome.

``start_chrome_setup`` runs on the worker pool (it copies files, writes registry keys
and starts Chrome and File Explorer). This window then shows four numbered steps, each
naming the exact button or switch, with a picture that rings where it is. It ticks
Developer mode off once the browser saves it, and turns green on its own once the
extension connects.
"""

from __future__ import annotations

from collections.abc import Callable
import os
from pathlib import Path
import time

import shiboken6
from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from download_sorter.chrome_setup import (
    SetupResult,
    browser_developer_mode_on,
    is_extension_connected,
    open_extensions_page,
    pick_browser,
    reveal_in_explorer,
    start_chrome_setup,
)
from download_sorter.ui.chrome_pictures import CHROME_STEPS, ChromeStep, ChromeStepPicture
from download_sorter.ui.motion import (
    InteractiveRibbonBtn,
    SortyMascotWidget,
    make_badge,
    make_vector_icon,
    refresh_style,
)
from download_sorter.ui.workers import run_async

POLL_INTERVAL_MS = 2000
# Stop asking after this long; the person can press "Check again".
POLL_LIMIT_SECONDS = 15 * 60


class _StepRow(QFrame):
    """One numbered step: what to click, where it is, and an optional button."""

    def __init__(self, number: int, step: ChromeStep, on_pick: Callable[[int], None], parent: QWidget) -> None:
        super().__init__(parent)
        self._index = number - 1
        self._on_pick = on_pick
        self.setObjectName("ChromeStepRow")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 9, 10, 9)
        lay.setSpacing(10)
        self.num = QLabel(str(number))
        self.num.setFixedSize(24, 24)
        self.num.setAlignment(Qt.AlignmentFlag.AlignCenter)
        num_col = QVBoxLayout()
        num_col.setContentsMargins(0, 0, 0, 0)
        num_col.addWidget(self.num)
        num_col.addStretch(1)
        lay.addLayout(num_col)
        self.text_box = QWidget(self)
        self.text_box.setStyleSheet("background: transparent; border: none;")
        self.text_box.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        col = QVBoxLayout(self.text_box)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(3)
        self.title = QLabel(step.title)
        self.title.setWordWrap(True)
        col.addWidget(self.title)
        self.detail = QLabel(step.detail)
        self.detail.setWordWrap(True)
        self.detail.setStyleSheet("color: #AEAEB2; font-size: 12px; background: transparent; border: none;")
        col.addWidget(self.detail)
        self.actions = QHBoxLayout()
        self.actions.setSpacing(8)
        col.addLayout(self.actions)
        self.text_layout = col
        lay.addWidget(self.text_box, 1)
        self.set_state(current=False, done=False)

    def add_action(self, widget: QWidget) -> None:
        self.actions.addWidget(widget)
        self.actions.addStretch(1)

    def set_state(self, *, current: bool, done: bool) -> None:
        border = "#69E6AD" if current else "transparent"
        bg = "#1E2A24" if current else "transparent"
        self.setStyleSheet(
            f"QFrame#ChromeStepRow {{ background: {bg}; border: 1.5px solid {border}; border-radius: 10px; }}"
        )
        if done:
            self.num.setText("✓")
            self.num.setStyleSheet(
                "background: #69E6AD; color: #0B2A1C; border-radius: 12px; font-weight: 800; font-size: 13px;"
            )
        else:
            self.num.setText(str(self._index + 1))
            self.num.setStyleSheet(
                "background: #2C2C2E; color: #69E6AD; border-radius: 12px; font-weight: 700; font-size: 12px;"
            )
        color = "#8E8E93" if done and not current else "#F5F5F7"
        self.title.setStyleSheet(
            f"color: {color}; font-size: 13.5px; font-weight: 600; background: transparent; border: none;"
        )

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt override
        if event.button() == Qt.MouseButton.LeftButton:
            QTimer.singleShot(0, lambda: self._on_pick(self._index) if shiboken6.isValid(self) else None)
        super().mousePressEvent(event)


class ChromeSetupDialog(QDialog):
    """One-click setup for the Chrome extension, then four numbered steps with pictures.

    Each step names the exact button or switch, the picture beside it rings that spot,
    and the steps tick themselves off: Developer mode once the browser saves it, and the
    last step when the extension connects.
    """

    def __init__(
        self,
        data_dir: Path,
        *,
        on_connected: Callable[[], None] | None = None,
        setup_fn: Callable[..., SetupResult] = start_chrome_setup,
        connected_fn: Callable[..., bool] = is_extension_connected,
        devmode_fn: Callable[[], bool] = browser_developer_mode_on,
        auto_start: bool = True,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._data_dir = Path(data_dir)
        self._on_connected = on_connected
        self._setup_fn = setup_fn
        self._connected_fn = connected_fn
        self._devmode_fn = devmode_fn
        self._result: SetupResult | None = None
        self._started_at = time.time()
        self._connected = False
        self._checking = False
        self._drag_offset: QPoint | None = None
        self._step = 0
        self._done: set[int] = set()
        self._show_unpacked = False

        self.setObjectName("WalkthroughModal")
        self.setWindowTitle("Add to Chrome")
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setMinimumWidth(560)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 16, 16, 16)
        container = QFrame(self)
        container.setObjectName("ModalContainer")
        shadow = QGraphicsDropShadowEffect(container)
        shadow.setBlurRadius(32)
        shadow.setOffset(0, 10)
        shadow.setColor(QColor(0, 0, 0, 175))
        container.setGraphicsEffect(shadow)
        outer.addWidget(container)

        layout = QVBoxLayout(container)
        layout.setContentsMargins(24, 22, 24, 20)
        layout.setSpacing(14)

        header = QHBoxLayout()
        header.setSpacing(14)
        self.mascot_widget = SortyMascotWidget(size=48, parent=container)
        self.mascot_widget.setToolTip("Sorty")
        header.addWidget(self.mascot_widget, 0, Qt.AlignmentFlag.AlignTop)
        head_text = QVBoxLayout()
        head_text.setSpacing(4)
        self.lbl_title = QLabel("Getting Chrome ready…")
        self.lbl_title.setStyleSheet("font-size: 17px; font-weight: 600; color: #F5F5F7;")
        self.lbl_title.setWordWrap(True)
        head_text.addWidget(self.lbl_title)
        self.lbl_subtitle = QLabel("")
        self.lbl_subtitle.setWordWrap(True)
        self.lbl_subtitle.setStyleSheet("color: #AEAEB2; font-size: 12.5px;")
        head_text.addWidget(self.lbl_subtitle)
        header.addLayout(head_text, 1)
        layout.addLayout(header)

        # The steps on the left, the picture of the current one on the right.
        self.steps_box = QWidget(container)
        body = QHBoxLayout(self.steps_box)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(16)
        left = QVBoxLayout()
        left.setSpacing(6)
        self.step_rows: list[_StepRow] = []
        for n, step in enumerate(CHROME_STEPS, start=1):
            row = _StepRow(n, step, self.go_to_step, self.steps_box)
            row.setFixedWidth(330)
            self.step_rows.append(row)
            left.addWidget(row)

        self.btn_reopen = InteractiveRibbonBtn("Open the Extensions page", make_vector_icon("refresh", "#F5F5F7", 13))
        self.btn_reopen.setObjectName("GhostButton")
        self.btn_reopen.setToolTip("Open Chrome on its Extensions page again")
        self.btn_reopen.clicked.connect(self._on_reopen_clicked)
        self.btn_reopen.setEnabled(False)
        self.step_rows[0].add_action(self.btn_reopen)

        self.btn_show_folder = InteractiveRibbonBtn("Show the folder again", make_vector_icon("folder", "#F5F5F7", 13))
        self.btn_show_folder.setObjectName("GhostButton")
        self.btn_show_folder.setToolTip("Open File Explorer with the chrome_extension folder selected")
        self.btn_show_folder.clicked.connect(self._on_show_folder_clicked)
        self.btn_show_folder.setEnabled(False)
        self.step_rows[2].add_action(self.btn_show_folder)

        self.lbl_cant_drag = QLabel(
            '<a href="unpacked" style="color: #64D2FF; text-decoration: none;">Can\'t drag it?</a>'
            '<span style="color: #8E8E93;"> Click Load unpacked, press Ctrl+V, then Enter.</span>'
        )
        self.lbl_cant_drag.setWordWrap(True)
        self.lbl_cant_drag.setStyleSheet("font-size: 12px; background: transparent; border: none;")
        self.lbl_cant_drag.setToolTip("Show where the Load unpacked button is")
        self.lbl_cant_drag.linkActivated.connect(lambda _href: self.show_unpacked())
        self.step_rows[2].text_layout.addWidget(self.lbl_cant_drag)
        left.addStretch(1)
        body.addLayout(left)

        right = QVBoxLayout()
        right.setSpacing(8)
        self.picture = ChromeStepPicture(CHROME_STEPS[0].picture, self.steps_box)
        self.picture.setMinimumSize(480, 270)
        right.addWidget(self.picture, 0, Qt.AlignmentFlag.AlignTop)
        self.lbl_picture_note = QLabel("")
        self.lbl_picture_note.setWordWrap(True)
        self.lbl_picture_note.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_picture_note.setObjectName("MutedText")
        right.addWidget(self.lbl_picture_note)
        right.addStretch(1)
        body.addLayout(right, 1)
        self.steps_box.setVisible(False)
        layout.addWidget(self.steps_box)

        status_row = QHBoxLayout()
        status_row.setSpacing(8)
        self.lbl_status = make_badge("SETTING UP", "neutral")
        status_row.addWidget(self.lbl_status)
        self.lbl_status_text = QLabel("")
        self.lbl_status_text.setWordWrap(True)
        self.lbl_status_text.setObjectName("MutedText")
        status_row.addWidget(self.lbl_status_text, 1)
        layout.addLayout(status_row)

        footer = QHBoxLayout()
        footer.setSpacing(8)
        footer.addStretch(1)
        self.btn_back = InteractiveRibbonBtn("Back", make_vector_icon("arrow_left", "#F5F5F7", 14))
        self.btn_back.setObjectName("GhostButton")
        self.btn_back.setToolTip("Show the step before")
        self.btn_back.clicked.connect(lambda: self.go_to_step(self._step - 1))
        footer.addWidget(self.btn_back)
        self.btn_next = InteractiveRibbonBtn("I did this", make_vector_icon("arrow_right", "#FFFFFF", 14))
        self.btn_next.setObjectName("PrimaryButton")
        self.btn_next.setToolTip("Tick this step off and show the next one")
        self.btn_next.clicked.connect(self._on_next_clicked)
        footer.addWidget(self.btn_next)
        self.btn_done = InteractiveRibbonBtn("Close")
        self.btn_done.setObjectName("GhostButton")
        self.btn_done.clicked.connect(self.accept)
        footer.addWidget(self.btn_done)
        layout.addLayout(footer)
        self.btn_back.setVisible(False)
        self.btn_next.setVisible(False)

        self._poll = QTimer(self)
        self._poll.setInterval(POLL_INTERVAL_MS)
        self._poll.timeout.connect(self.check_connection)

        self.go_to_step(0)
        if auto_start:
            QTimer.singleShot(0, self.start)

    # ------------------------------------------------------------------
    @property
    def result_info(self) -> SetupResult | None:
        return self._result

    @property
    def connected(self) -> bool:
        return self._connected

    @property
    def current_step(self) -> int:
        return self._step

    @property
    def done_steps(self) -> set[int]:
        return set(self._done)

    def go_to_step(self, index: int) -> None:
        """Show step ``index``: ring its row and switch the picture."""
        if not shiboken6.isValid(self):
            return
        self._step = max(0, min(len(CHROME_STEPS) - 1, int(index)))
        self._show_unpacked = False
        self._refresh_steps()

    def show_unpacked(self) -> None:
        """The other way to do step 3: a picture of the Load unpacked button."""
        self._step = 2
        self._show_unpacked = True
        self._refresh_steps()

    def _refresh_steps(self) -> None:
        for i, row in enumerate(self.step_rows):
            row.set_state(current=i == self._step, done=i in self._done)
        step = CHROME_STEPS[self._step]
        self.picture.set_picture("unpacked" if self._show_unpacked else step.picture)
        notes = {
            "page": "This is the page Chrome should be showing.",
            "devmode": "Developer mode is the only switch in the top-right corner.",
            "drag": "Drop it anywhere on the Extensions page.",
            "done": "This window checks for you every few seconds.",
        }
        if self._show_unpacked:
            self.lbl_picture_note.setText("The folder's address is already copied, so Ctrl+V pastes it.")
        else:
            self.lbl_picture_note.setText(notes.get(step.key, ""))
        last = self._step == len(CHROME_STEPS) - 1
        self.btn_back.setEnabled(self._step > 0)
        self.btn_next.setEnabled(not last)
        self.btn_next.setText("Waiting…" if last else "I did this")

    def mark_step_done(self, index: int) -> None:
        """Tick step ``index`` (and the ones before it) and move on to the next."""
        for i in range(index + 1):
            self._done.add(i)
        if self._step <= index:
            self.go_to_step(index + 1)
        else:
            self._refresh_steps()

    def _on_next_clicked(self) -> None:
        self.mark_step_done(self._step)

    def start(self) -> None:
        """Run the one-click setup off the GUI thread."""
        self._started_at = time.time()
        self._set_status("SETTING UP", "neutral", "Connecting the app and opening Chrome…")
        data_dir = self._data_dir
        run_async(
            lambda: self._setup_fn(data_dir),
            self._on_setup_done,
            self._on_setup_error,
            parent=self,
        )

    def _on_setup_error(self, message: str) -> None:
        if not shiboken6.isValid(self):
            return
        self.lbl_title.setText("Chrome setup did not finish")
        self._set_status("PROBLEM", "warning", message)

    def _on_setup_done(self, result: SetupResult) -> None:
        if not shiboken6.isValid(self):
            return
        self._result = result
        if not result.ok:
            self._on_setup_error(result.error or "Something went wrong.")
            return
        if result.extension_dir is not None:
            cb = QApplication.clipboard()
            if cb is not None:
                cb.setText(str(result.extension_dir))
        self.btn_reopen.setEnabled(result.browser is not None)
        self.btn_show_folder.setEnabled(result.extension_dir is not None)
        if result.already_connected:
            self._mark_connected(already=True)
            return
        name = result.browser.name if result.browser else "Chrome"
        if result.browser_opened:
            self.lbl_title.setText(f"Add Download Sorter to {name} in 4 steps")
            self.lbl_subtitle.setText(
                f"We opened {name} on its Extensions page"
                + (" and File Explorer with the folder you need." if result.explorer_opened else ".")
                + " Follow the green outline in each picture."
            )
            self._done.add(0)
            self.go_to_step(1)
        elif result.browser is None:
            self.lbl_title.setText("Open Chrome to finish")
            self.lbl_subtitle.setText(
                "Chrome was not found. Open Chrome, Edge or Brave, type chrome://extensions in the "
                "address bar and press Enter, then follow these steps."
            )
        else:
            self.lbl_title.setText(f"Open {name} to finish")
            self.lbl_subtitle.setText(
                f"{name} did not open by itself. Press Open the Extensions page, then follow these steps."
            )
        self.steps_box.setVisible(True)
        self.setMinimumSize(940, 660)
        self.btn_back.setVisible(True)
        self.btn_next.setVisible(True)
        self._set_status("WAITING", "neutral", "Waiting for the extension to connect…")
        self.adjustSize()
        self._poll.start()

    def check_connection(self) -> None:
        """Ask (off the GUI thread) whether Developer mode is on and the extension connected."""
        if self._connected or self._checking:
            return
        if time.time() - self._started_at > POLL_LIMIT_SECONDS:
            self._poll.stop()
            self._set_status("WAITING", "neutral", "Still not connected. Press Open the Extensions page to retry.")
            return
        self._checking = True
        data_dir, since = self._data_dir, self._started_at
        check_dev = 1 not in self._done

        def _check() -> tuple[bool, bool]:
            connected = bool(self._connected_fn(data_dir, since=since))
            dev = False
            if check_dev and not connected:
                try:
                    dev = bool(self._devmode_fn())
                except Exception:
                    dev = False
            return connected, dev

        run_async(_check, self._on_check_done, lambda _msg: self._on_check_done((False, False)), parent=self)

    def _on_check_done(self, state: tuple[bool, bool] | bool) -> None:
        if not shiboken6.isValid(self):
            return
        self._checking = False
        connected, dev = state if isinstance(state, tuple) else (bool(state), False)
        if connected:
            self._mark_connected()
        elif dev and 1 not in self._done:
            self.mark_step_done(1)

    def _mark_connected(self, *, already: bool = False) -> None:
        self._connected = True
        self._poll.stop()
        self._done.update(range(len(CHROME_STEPS)))
        self.steps_box.setVisible(False)
        self.setMinimumSize(560, 0)
        self.btn_back.setVisible(False)
        self.btn_next.setVisible(False)
        self.lbl_title.setText("Chrome is connected" if not already else "Chrome is already connected")
        self.lbl_subtitle.setText(
            "New downloads now save straight into your folders, and Chrome's download bubble still works."
        )
        self._set_status("CONNECTED", "success", "You can close this window.")
        self.btn_done.setText("Done")
        self.btn_done.setObjectName("PrimaryButton")
        refresh_style(self.btn_done)
        self.btn_done.setIcon(make_vector_icon("check", "#FFFFFF", 15))
        if not os.environ.get("PYTEST_CURRENT_TEST"):
            try:
                self.mascot_widget.celebrate()
            except Exception:
                pass
        self.adjustSize()
        if self._on_connected is not None:
            self._on_connected()

    def _set_status(self, badge: str, variant: str, text: str) -> None:
        self.lbl_status.setText(badge)
        self.lbl_status.setProperty("variant", variant)
        refresh_style(self.lbl_status)
        self.lbl_status_text.setText(text)

    def _restart_wait(self) -> None:
        if not self._connected:
            self._started_at = time.time() - 1.0
            self._set_status("WAITING", "neutral", "Waiting for the extension to connect…")
            self._poll.start()

    def _on_reopen_clicked(self) -> None:
        result = self._result
        if result is None:
            self.start()
            return
        picked = pick_browser(result.browser.key if result.browser else "chrome")
        if picked is not None:
            open_extensions_page(*picked)
        self._restart_wait()

    def _on_show_folder_clicked(self) -> None:
        result = self._result
        if result is None or result.extension_dir is None:
            return
        reveal_in_explorer(result.extension_dir)
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(str(result.extension_dir))
        self._restart_wait()

    def done(self, r: int) -> None:  # noqa: D401 - Qt override
        self._poll.stop()
        super().done(r)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._drag_offset is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            self.move(event.globalPosition().toPoint() - self._drag_offset)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        self._drag_offset = None
        super().mouseReleaseEvent(event)
