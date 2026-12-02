"""The "Uninstall Download Sorter?" question shown from Settings.

Says in plain words what goes and what stays, with Cancel as the default button so
a stray Enter never removes the app.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from download_sorter.ui.logo import logo_pixmap

TITLE = "Uninstall Download Sorter?"
GOES = "Download Sorter closes, and Windows removes the app, its shortcuts and its startup entry."
STAYS = (
    "Every file it sorted stays right where it is, and nothing in your folders is deleted. "
    "Your folders, rules and history are kept on this PC, so installing again picks up where you left off."
)


class UninstallDialog(QDialog):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Uninstall Download Sorter")
        self.setModal(True)
        self.setFixedWidth(460)
        self.setStyleSheet(
            "QDialog { background: #1C1C1E; }"
            "QLabel { background: transparent; }"
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 22, 24, 18)
        root.setSpacing(0)

        logo = QLabel()
        dpr = self.devicePixelRatioF() or 1.0
        pix = logo_pixmap(int(56 * dpr))
        pix.setDevicePixelRatio(dpr)
        logo.setPixmap(pix)
        logo.setFixedSize(56, 56)
        root.addWidget(logo, 0, Qt.AlignmentFlag.AlignHCenter)
        root.addSpacing(14)

        title = QLabel(TITLE)
        title.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        title.setStyleSheet("font-size: 16px; font-weight: 600; color: #F5F5F7;")
        root.addWidget(title)
        root.addSpacing(10)

        for text, color in ((GOES, "#E5E5EA"), (STAYS, "#AEAEB2")):
            lbl = QLabel(text)
            lbl.setWordWrap(True)
            lbl.setAlignment(Qt.AlignmentFlag.AlignHCenter)
            lbl.setStyleSheet(f"font-size: 12.5px; color: {color};")
            root.addWidget(lbl)
            root.addSpacing(8)

        root.addSpacing(10)
        buttons = QHBoxLayout()
        buttons.setSpacing(10)
        self.btn_cancel = QPushButton("Cancel")
        self.btn_cancel.setToolTip("Keep Download Sorter")
        self.btn_cancel.setDefault(True)
        self.btn_cancel.setAutoDefault(True)
        self.btn_cancel.clicked.connect(self.reject)
        self.btn_uninstall = QPushButton("Uninstall")
        self.btn_uninstall.setObjectName("DangerButton")
        self.btn_uninstall.setToolTip("Close Download Sorter and remove it from this PC")
        self.btn_uninstall.setAutoDefault(False)
        self.btn_uninstall.clicked.connect(self.accept)
        for btn in (self.btn_cancel, self.btn_uninstall):
            btn.setMinimumHeight(32)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            buttons.addWidget(btn, 1)
        root.addLayout(buttons)
        self.btn_cancel.setFocus()
        # Wrapped text needs its height worked out for the fixed width, or the last line is cut.
        self.setFixedHeight(root.totalHeightForWidth(460) if root.hasHeightForWidth() else self.sizeHint().height())
