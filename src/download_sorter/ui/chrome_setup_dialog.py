"""The "Add to Chrome" window: one click does the setup, then it waits for Chrome.

``start_chrome_setup`` runs on the worker pool (it copies files, writes registry keys
and starts Chrome and File Explorer). This window then shows the two things only the
person can do in Chrome, and turns green on its own once the extension connects.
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
    QVBoxLayout,
    QWidget,
)

from download_sorter.chrome_setup import (
    SetupResult,
    is_extension_connected,
    open_extensions_page,
    pick_browser,
    reveal_in_explorer,
    start_chrome_setup,
)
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


def _step_label(number: int, text: str) -> QWidget:
    row = QWidget()
    lay = QHBoxLayout(row)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(10)
    num = QLabel(str(number))
    num.setFixedSize(24, 24)
    num.setAlignment(Qt.AlignmentFlag.AlignCenter)
    num.setStyleSheet(
        "background: #2C2C2E; color: #69E6AD; border-radius: 12px; font-weight: 700; font-size: 12px;"
    )
    lay.addWidget(num, 0, Qt.AlignmentFlag.AlignTop)
    body = QLabel(text)
    body.setWordWrap(True)
    body.setTextFormat(Qt.TextFormat.RichText)
    body.setStyleSheet("color: #E5E5EA; font-size: 13px;")
    lay.addWidget(body, 1)
    return row


class ChromeSetupDialog(QDialog):
    """One-click setup for the Chrome extension, with a live "connected" check."""

    def __init__(
        self,
        data_dir: Path,
        *,
        on_connected: Callable[[], None] | None = None,
        on_show_pictures: Callable[[], None] | None = None,
        setup_fn: Callable[..., SetupResult] = start_chrome_setup,
        connected_fn: Callable[..., bool] = is_extension_connected,
        auto_start: bool = True,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._data_dir = Path(data_dir)
        self._on_connected = on_connected
        self._on_show_pictures = on_show_pictures
        self._setup_fn = setup_fn
        self._connected_fn = connected_fn
        self._result: SetupResult | None = None
        self._started_at = time.time()
        self._connected = False
        self._checking = False
        self._drag_offset: QPoint | None = None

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

        self.steps_box = QWidget(container)
        steps = QVBoxLayout(self.steps_box)
        steps.setContentsMargins(0, 2, 0, 2)
        steps.setSpacing(10)
        steps.addWidget(_step_label(1, "In Chrome, turn on <b>Developer mode</b> (the switch at the top right)."))
        steps.addWidget(
            _step_label(
                2,
                "Drag the highlighted <b>chrome_extension</b> folder from File Explorer onto the Chrome page."
                "<br><span style='color:#8E8E93;'>Or click <b>Load unpacked</b>, press Ctrl+V, then Enter."
                " The folder's address is already copied.</span>",
            )
        )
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
        self.btn_pictures = InteractiveRibbonBtn("Show Me With Pictures", make_vector_icon("help", "#69E6AD", 14))
        self.btn_pictures.setObjectName("GhostButton")
        self.btn_pictures.setToolTip("Open the step-by-step picture guide")
        self.btn_pictures.clicked.connect(self._on_pictures_clicked)
        self.btn_pictures.setVisible(on_show_pictures is not None)
        footer.addWidget(self.btn_pictures)
        footer.addStretch(1)
        self.btn_reopen = InteractiveRibbonBtn("Open Chrome Again", make_vector_icon("refresh", "#F5F5F7", 13))
        self.btn_reopen.setObjectName("GhostButton")
        self.btn_reopen.setToolTip("Open the Extensions page and the extension folder again")
        self.btn_reopen.clicked.connect(self._on_reopen_clicked)
        self.btn_reopen.setEnabled(False)
        footer.addWidget(self.btn_reopen)
        self.btn_done = InteractiveRibbonBtn("Close")
        self.btn_done.setObjectName("PrimaryButton")
        self.btn_done.clicked.connect(self.accept)
        footer.addWidget(self.btn_done)
        layout.addLayout(footer)

        self._poll = QTimer(self)
        self._poll.setInterval(POLL_INTERVAL_MS)
        self._poll.timeout.connect(self.check_connection)

        if auto_start:
            QTimer.singleShot(0, self.start)

    # ------------------------------------------------------------------
    @property
    def result_info(self) -> SetupResult | None:
        return self._result

    @property
    def connected(self) -> bool:
        return self._connected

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
        self.btn_reopen.setEnabled(True)
        if result.already_connected:
            self._mark_connected(already=True)
            return
        name = result.browser.name if result.browser else "Chrome"
        if result.browser_opened:
            self.lbl_title.setText(f"Two quick steps in {name}")
            self.lbl_subtitle.setText(
                f"{name} is open on its Extensions page"
                + (", and the extension folder is open next to it." if result.explorer_opened else ".")
            )
        elif result.browser is None:
            self.lbl_title.setText("Open Chrome to finish")
            self.lbl_subtitle.setText(
                "Chrome was not found. Open Chrome, Edge or Brave, type chrome://extensions in the "
                "address bar, then follow these steps."
            )
        else:
            self.lbl_title.setText(f"Open {name} to finish")
            self.lbl_subtitle.setText(f"{name} did not open by itself. Open it, go to its Extensions page, then:")
        self.steps_box.setVisible(True)
        self._set_status("WAITING", "neutral", "Waiting for the extension to connect…")
        self.adjustSize()
        self._poll.start()

    def check_connection(self) -> None:
        """Ask (off the GUI thread) whether the extension has connected yet."""
        if self._connected or self._checking:
            return
        if time.time() - self._started_at > POLL_LIMIT_SECONDS:
            self._poll.stop()
            self._set_status("WAITING", "neutral", "Still not connected. Press Open Chrome Again to retry.")
            return
        self._checking = True
        data_dir, since = self._data_dir, self._started_at
        run_async(
            lambda: bool(self._connected_fn(data_dir, since=since)),
            self._on_check_done,
            lambda _msg: self._on_check_done(False),
            parent=self,
        )

    def _on_check_done(self, ok: bool) -> None:
        if not shiboken6.isValid(self):
            return
        self._checking = False
        if ok:
            self._mark_connected()

    def _mark_connected(self, *, already: bool = False) -> None:
        self._connected = True
        self._poll.stop()
        self.steps_box.setVisible(False)
        self.lbl_title.setText("Chrome is connected" if not already else "Chrome is already connected")
        self.lbl_subtitle.setText(
            "New downloads now save straight into your folders, and Chrome's download bubble still works."
        )
        self._set_status("CONNECTED", "success", "You can close this window.")
        self.btn_done.setText("Done")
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

    def _on_reopen_clicked(self) -> None:
        result = self._result
        if result is None:
            self.start()
            return
        picked = pick_browser(result.browser.key if result.browser else "chrome")
        if picked is not None:
            open_extensions_page(*picked)
        if result.extension_dir is not None:
            reveal_in_explorer(result.extension_dir)
            cb = QApplication.clipboard()
            if cb is not None:
                cb.setText(str(result.extension_dir))
        if not self._connected:
            self._started_at = time.time() - 1.0
            self._set_status("WAITING", "neutral", "Waiting for the extension to connect…")
            self._poll.start()

    def _on_pictures_clicked(self) -> None:
        if self._on_show_pictures is not None:
            self._on_show_pictures()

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
