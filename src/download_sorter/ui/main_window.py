"""Clean, beginner-friendly 3-tab PySide6 window: Home | Custom Rules | Settings."""

from __future__ import annotations

import copy
from datetime import datetime
import os
from pathlib import Path
import re
import subprocess
import uuid
import sys
from collections.abc import Callable
import logging
from typing import Any

import shiboken6
from PySide6.QtCore import QAbstractAnimation, QEvent, QPoint, QPointF, QSize, Qt, QTimer, Signal
from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices, QFont, QFontMetrics, QKeySequence, QPainter, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGraphicsDropShadowEffect,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QStackedWidget,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from download_sorter.ui.appearance import qcolor
from download_sorter.about import __version__
from download_sorter.activity import not_recycled_sentence, unplugged_sentence
from download_sorter.ui.settings_widgets import MacToggle
from download_sorter.chrome_bridge import (
    EXTENSION_ID as CHROME_EXTENSION_ID,
    find_extension_dir,
    is_chrome_host_registered,
)
from download_sorter.chrome_setup import is_extension_connected
from download_sorter.config import (
    STARTER_PACK_LABELS,
    Config,
    Rule,
    carry_over_setup,
    export_setup_file,
    display_watch_folder,
    stored_watch_folder,
)
from download_sorter.learning import (
    dismiss_suggestion,
    get_rule_suggestions,
)
from download_sorter.paths import AppPaths
from download_sorter.quick_switcher import normalize_hotkey, parse_hotkey
from download_sorter.service import SorterService
from download_sorter import update_check, updater
from download_sorter.uninstall import find_uninstaller, start_uninstaller
from download_sorter.ui.accessibility import name_controls_for_screen_readers
from download_sorter.ui.folders import FoldersTab
from download_sorter.ui.text_scale import scaled_px
from download_sorter.ui.chrome_setup_dialog import ChromeSetupDialog
from download_sorter.ui.chrome_walkthrough import ChromeExtensionWalkthroughDialog
from download_sorter.ui.sorty_scenes import KonamiWatcher, SortyStageOverlay, StartupSplash
from download_sorter.ui.motion import (
    AnimatedBanner,
    AnimatedRibbon,
    CollapsibleRibbonBtn,
    ConfettiOverlayWidget,
    SortyTossOverlay,
    ElidedLabel,
    InteractiveRibbonBtn,
    SortingProgressHUD,
    SortyMascotWidget,
    WalkthroughDiagramCanvas,
    install_global_button_feedback,
    fade_in,
    flash_rows,
    flash_routed_widget,
    make_badge as _make_badge,
    make_vector_icon,
    play_window_open_animation,
    set_sorty_skin,
    slide_toggle,
)
from download_sorter.sorty_skins import ALL_EGGS, STAR_EGG, Skin, skin_for_egg, space_theme_unlocked
from download_sorter.ui.theme import STYLESHEET
from download_sorter.ui.settings_search import SettingsEntry, match_settings
from download_sorter.ui.toasts import ToastManager
from download_sorter.ui.uninstall_dialog import UninstallDialog
from download_sorter.ui.workers import run_async


class UpgradeCarryOverDialog(QDialog):
    """Carry over an existing v2.8 config or exported v3 setup cleanly without losing rules."""

    def __init__(self, service: SorterService, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.service = service
        self.carried_config: Config | None = None
        self.carry_summary: dict[str, Any] = {}
        self.should_shift_now = False

        self.setWindowTitle("Carry Over Setup & Rules (Upgrade Assistant)")
        self.setMinimumWidth(600)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 18, 18, 18)
        root.setSpacing(12)

        hdr = QLabel("Carry Over Your Previous Setup")
        hdr.setStyleSheet("font-size: 16px; font-weight: 600; color: #F5F5F7;")
        root.addWidget(hdr)

        sub = QLabel(
            "Bring over your custom keyword rules, extension overrides, subfolder names, "
            "MakerWorld / G-Code / Haas CNC destinations, hold timer, and your folders.",
            self,
        )
        sub.setVisible(False)
        self.setToolTip(
            "Bring over rules, extension overrides, folder destinations and folders from a v2.8 config or an exported setup."
        )

        src_row = QHBoxLayout()
        src_row.setSpacing(8)
        self.edit_source = QLineEdit()
        v2_default = AppPaths.v2_config_file()
        if v2_default.exists():
            self.edit_source.setText(str(v2_default))
        self.edit_source.setPlaceholderText("Path to v2.8 config.json or exported v3 setup JSON...")
        self.edit_source.setToolTip("Path to an existing Download Sorter v2.8 config.json or exported v3 JSON file")
        self.edit_source.textChanged.connect(self._refresh_preview)
        src_row.addWidget(self.edit_source, 1)

        self.btn_browse = InteractiveRibbonBtn("Browse...")
        self.btn_browse.setToolTip("Browse for a v2.8 config.json or exported v3 setup JSON file")
        self.btn_browse.clicked.connect(self._on_browse)
        src_row.addWidget(self.btn_browse)
        root.addLayout(src_row)

        preview_card = QFrame()
        preview_card.setObjectName("SurfaceCard")
        pl = QVBoxLayout(preview_card)
        pl.setContentsMargins(14, 12, 14, 12)
        pl.setSpacing(6)
        preview_hdr = QLabel("Setup Preview")
        preview_hdr.setStyleSheet("font-weight: 600; color: #F5F5F7; font-size: 12px;")
        pl.addWidget(preview_hdr)
        self.lbl_preview = QLabel("")
        self.lbl_preview.setWordWrap(True)
        self.lbl_preview.setObjectName("MutedText")
        pl.addWidget(self.lbl_preview)
        root.addWidget(preview_card)

        mode_group_box = QFrame()
        mode_group_box.setObjectName("SurfaceCard")
        ml = QVBoxLayout(mode_group_box)
        ml.setContentsMargins(14, 12, 14, 12)
        ml.setSpacing(6)
        self.mode_group = QButtonGroup(self)
        self.rad_full = QRadioButton(
            "Carry over full setup, folders && rules (Recommended for upgraders)"
        )
        self.rad_full.setChecked(True)
        self.rad_merge = QRadioButton(
            "Merge rules && category overrides into my current setup"
        )
        self.mode_group.addButton(self.rad_full)
        self.mode_group.addButton(self.rad_merge)
        ml.addWidget(self.rad_full)
        ml.addWidget(self.rad_merge)
        self.chk_shift_now = QCheckBox(
            "Also shift existing managed files into carried-over folders right away"
        )
        ml.addWidget(self.chk_shift_now)
        root.addWidget(mode_group_box)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self.btn_export = InteractiveRibbonBtn(
            "Export Current Setup...",
            make_vector_icon("folder", "#F5F5F7", 14),
        )
        self.btn_export.setObjectName("GhostButton")
        self.btn_export.setToolTip("Save your rules, settings and folders to a file you can import later")
        self.btn_export.clicked.connect(self._on_export_inline)
        btn_row.addWidget(self.btn_export)
        btn_row.addStretch(1)

        self.btn_cancel = InteractiveRibbonBtn("Cancel")
        self.btn_cancel.setToolTip("Close without changing your current configuration")
        self.btn_cancel.clicked.connect(self.reject)
        btn_row.addWidget(self.btn_cancel)

        self.btn_apply = InteractiveRibbonBtn(
            "Carry Over Now",
            make_vector_icon("check", "#FFFFFF", 14),
        )
        self.btn_apply.setObjectName("PrimaryButton")
        self.btn_apply.setToolTip("Import the selected setup and optionally reorganize matching files now")
        self.btn_apply.clicked.connect(self._on_accept)
        btn_row.addWidget(self.btn_apply)
        root.addLayout(btn_row)

        self._refresh_preview()

    def _on_browse(self) -> None:
        chosen, _ = QFileDialog.getOpenFileName(
            self,
            "Select v2.8 config.json or Exported Setup File",
            str(Path.home()),
            "JSON Files (*.json);;All Files (*)",
        )
        if chosen:
            self.edit_source.setText(chosen)

    def _refresh_preview(self) -> None:
        raw_path = self.edit_source.text().strip()
        if not raw_path:
            self.lbl_preview.setText(
                "No setup file selected yet. Browse to your old Download-Sorter config.json or exported v3 setup JSON."
            )
            self.btn_apply.setEnabled(False)
            return
        src = Path(raw_path).expanduser()
        if not src.exists():
            self.lbl_preview.setText(f"File not found: {src}")
            self.btn_apply.setEnabled(False)
            return
        try:
            _cfg, summary = carry_over_setup(src, self.service.config, merge_rules_only=False)
            hold_txt = (
                f"ON ({summary['hold_3mf_days']} days)" if summary["hold_3mf_enabled"] else "OFF"
            )
            schema_txt = f"v{summary['source_schema']} config"
            self.lbl_preview.setText(
                f"Detected {schema_txt} · {summary['rules_imported']} custom rule(s) · "
                f"{summary['categories_imported']} extension rule(s) · "
                f"{summary['subfolders_imported']} type subfolder(s)\n"
                f"Protected .3MF Hold: {hold_txt} · Watch folder: {display_watch_folder(str(summary['watch_folder']))}\n"
                f"Folders now: {summary['arch_nodes']}, "
                f"up to {summary['tier_count']} level(s) deep."
            )
            self.btn_apply.setEnabled(True)
        except Exception as exc:
            self.lbl_preview.setText(f"Could not read setup file: {exc}")
            self.btn_apply.setEnabled(False)

    def _on_export_inline(self) -> None:
        out_path, _ = QFileDialog.getSaveFileName(
            self,
            "Export your setup",
            str(Path.home() / "DownloadSorter-Setup-Backup.json"),
            "JSON Files (*.json)",
        )
        if not out_path:
            return
        try:
            export_setup_file(self.service.config, Path(out_path))
            QMessageBox.information(
                self,
                "Setup Exported",
                f"Saved your rules, settings and folders to:\n{out_path}",
            )
        except Exception as exc:
            QMessageBox.critical(self, "Export Failed", str(exc))

    def _on_accept(self) -> None:
        src = Path(self.edit_source.text().strip()).expanduser()
        if not src.exists():
            QMessageBox.warning(self, "File Not Found", f"No setup file found at:\n{src}")
            return
        try:
            cfg, summary = carry_over_setup(
                src,
                self.service.config,
                merge_rules_only=self.rad_merge.isChecked(),
            )
            self.carried_config = cfg
            self.carry_summary = summary
            self.should_shift_now = self.chk_shift_now.isChecked()
            self.accept()
        except Exception as exc:
            QMessageBox.critical(self, "Carry Over Failed", str(exc))
from download_sorter.windows_integration import (
    is_context_menu_enabled,
    is_startup_enabled,
    set_context_menu_enabled,
    set_startup_enabled,
)


class RuleEditorDialog(QDialog):
    """Guided modal composer for adding or editing a single custom sorting rule."""

    def __init__(
        self,
        rule: Rule | None = None,
        parent: QWidget | None = None,
        *,
        folder_choices: list[str] | None = None,
    ) -> None:
        super().__init__(parent)
        from download_sorter.ui.emblems import TokenChipBar
        from download_sorter.rule_text import (
            NEW_FOLDER_SENTINEL,
            QUICK_FILE_TYPE_CHIPS,
            describe_rule_plain_english,
            normalize_domain_tokens,
            normalize_ext_tokens,
            normalize_word_tokens,
            rule_has_any_cue,
            suggest_rule_name,
        )

        self._norm_exts = normalize_ext_tokens
        self._norm_domains = normalize_domain_tokens
        self._norm_words = normalize_word_tokens
        self._has_any_cue = rule_has_any_cue
        self._suggest_name = suggest_rule_name
        self._describe_plain = describe_rule_plain_english
        self._new_folder_sentinel = NEW_FOLDER_SENTINEL
        self._quick_chips = QUICK_FILE_TYPE_CHIPS
        self._suppress_sync = False

        self.setWindowTitle("Edit Custom Rule" if rule else "Create New Custom Rule")
        self.setMinimumWidth(520)
        self._base_id = rule.id if rule else ""

        if folder_choices is None and parent is not None and hasattr(parent, "service"):
            try:
                from download_sorter import folder_designer as fd

                arch = fd.working_architecture(parent.service.config)
                folder_choices = sorted((fd.path_of(arch, n) for n in arch.nodes), key=str.lower)
            except Exception:
                folder_choices = None
        if not folder_choices:
            folder_choices = ["Documents", r"Documents\PDF", "Images", "Archives", "Installers", "Videos", "Code"]

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)
        self.setToolTip(
            "Define matching filenames, websites, extensions, and the target folder inside Downloads."
        )

        # Header + Optional Name
        hdr_row = QHBoxLayout()
        hdr_row.setSpacing(8)
        lbl_name_tag = QLabel("Rule Name:")
        lbl_name_tag.setStyleSheet("color: #AEAEB2; font-size: 12px; font-weight: 600;")
        self.edit_name = QLineEdit(rule.name if rule else "")
        self.edit_name.setPlaceholderText("e.g. Stripe Invoices (optional — auto-named from cues)")
        self.edit_name.setToolTip("Rule name shown on the Folders screen (filled in for you if left blank)")
        self.chk_enabled = QCheckBox("Active")
        self.chk_enabled.setChecked(rule.enabled if rule else True)
        self.chk_enabled.setToolTip("Turn this sorting rule on or off")
        hdr_row.addWidget(lbl_name_tag)
        hdr_row.addWidget(self.edit_name, 1)
        hdr_row.addWidget(self.chk_enabled)
        layout.addLayout(hdr_row)

        # ------------------------------------------------------------------
        # 1. What files should this rule catch?
        # ------------------------------------------------------------------
        sec1 = QFrame()
        sec1.setObjectName("SurfaceCard")
        s1_l = QVBoxLayout(sec1)
        s1_l.setContentsMargins(12, 10, 12, 10)
        s1_l.setSpacing(8)

        lbl_s1 = QLabel("1. What files should this rule catch?")
        lbl_s1.setStyleSheet("color: #F5F5F7; font-weight: 600; font-size: 12.5px; border: none;")
        s1_l.addWidget(lbl_s1)

        chips_row = QHBoxLayout()
        chips_row.setSpacing(5)
        self._chip_buttons: list[tuple[QPushButton, tuple[str, ...]]] = []
        init_exts = self._norm_exts(rule.extensions) if rule else []
        for chip_label, chip_exts in self._quick_chips:
            btn = QPushButton(chip_label)
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setToolTip(f"Toggle matching {chip_label} files")
            btn.setAccessibleName(f"File type {chip_label}")
            is_on = all(e in init_exts for e in chip_exts)
            btn.setChecked(is_on)
            btn.clicked.connect(lambda checked=False, exts=chip_exts: self._on_dlg_chip_clicked(exts, checked))
            self._chip_buttons.append((btn, chip_exts))
            chips_row.addWidget(btn)
        chips_row.addStretch(1)
        s1_l.addLayout(chips_row)

        form1 = QFormLayout()
        form1.setContentsMargins(0, 2, 0, 0)
        form1.setSpacing(7)
        self.edit_keywords = QLineEdit(", ".join(rule.keywords) if rule else "")
        self.edit_keywords.setPlaceholderText("e.g. invoice, receipt, syllabus (comma-separated)")
        self.edit_keywords.setToolTip("Match files whose filename contains any of these words")
        self.edit_domains = QLineEdit(", ".join(rule.domains) if rule else "")
        self.edit_domains.setPlaceholderText("e.g. stripe.com or paste a full URL")
        self.edit_domains.setToolTip("Match files downloaded from these websites (full URLs normalize automatically)")
        self.edit_exts = QLineEdit(", ".join(init_exts))
        self.edit_exts.setPlaceholderText("Optional file types, e.g. .pdf, .docx (blank = any)")
        self.edit_exts.setToolTip("File extensions to match (leading dot added automatically)")

        form1.addRow("Filename words:", self.edit_keywords)
        form1.addRow("Website domain:", self.edit_domains)
        form1.addRow("File types:", self.edit_exts)
        s1_l.addLayout(form1)
        layout.addWidget(sec1)

        # ------------------------------------------------------------------
        # 2. Where should they go?
        # ------------------------------------------------------------------
        sec2 = QFrame()
        sec2.setObjectName("SurfaceCard")
        s2_l = QVBoxLayout(sec2)
        s2_l.setContentsMargins(12, 10, 12, 10)
        s2_l.setSpacing(6)
        lbl_s2 = QLabel("2. Where should they go?")
        lbl_s2.setStyleSheet("color: #F5F5F7; font-weight: 600; font-size: 12.5px; border: none;")
        s2_l.addWidget(lbl_s2)

        dest_row = QHBoxLayout()
        dest_row.setSpacing(6)
        self.cmb_dest = QComboBox()
        self.cmb_dest.setEditable(True)
        self.cmb_dest.setToolTip("Select an existing folder inside Downloads or type a path / token")
        self.cmb_dest.setAccessibleName("Move Into Folder")
        init_dest = (rule.destination if rule else "Documents").replace("/", "\\").strip("\\") or "Documents"
        seen_choices: list[str] = []
        for ch in folder_choices:
            norm_ch = ch.replace("/", "\\").strip("\\")
            if norm_ch and norm_ch not in seen_choices:
                seen_choices.append(norm_ch)
        if init_dest not in seen_choices:
            seen_choices.insert(0, init_dest)
        for ch in seen_choices:
            self.cmb_dest.addItem(ch, ch)
        self.cmb_dest.addItem("+ New Folder...", self._new_folder_sentinel)
        idx_dest = self.cmb_dest.findData(init_dest)
        if idx_dest >= 0:
            self.cmb_dest.setCurrentIndex(idx_dest)
        self._last_valid_dest = init_dest

        self.edit_dest = self.cmb_dest.lineEdit()
        assert self.edit_dest is not None
        self.edit_dest.setPlaceholderText(r"e.g. Documents\Bills & Receipts or Documents\Taxes\{year}")
        self.edit_dest.setText(init_dest)
        self.cmb_dest.currentIndexChanged.connect(self._on_dlg_dest_index_changed)
        self.edit_dest.textChanged.connect(self._on_dlg_live_changed)

        self.btn_new_dest_folder = QPushButton("+ New Folder...")
        self.btn_new_dest_folder.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_new_dest_folder.setToolTip("Open Guided Folder Builder to create a new custom folder")
        self.btn_new_dest_folder.setStyleSheet(
            "QPushButton { padding: 5px 10px; font-size: 12px; border-radius: 7px; "
            "background-color: rgba(10, 132, 255, 0.16); border: 1px solid rgba(10, 132, 255, 0.45); "
            "color: #64D2FF; font-weight: 600; }"
            "QPushButton:hover { background-color: #0A84FF; color: #FFFFFF; }"
        )
        self.btn_new_dest_folder.clicked.connect(self._open_new_folder_from_dialog)

        dest_row.addWidget(self.cmb_dest, 1)
        dest_row.addWidget(self.btn_new_dest_folder)
        s2_l.addLayout(dest_row)
        layout.addWidget(sec2)

        # ------------------------------------------------------------------
        # Advanced Conditions (Progressive Disclosure)
        # ------------------------------------------------------------------
        self.edit_content_keywords = QLineEdit(", ".join(rule.content_keywords) if rule else "")
        self.edit_content_keywords.setPlaceholderText("Optional PDF text, e.g. Invoice, Packing Slip")
        self.edit_exclude_keywords = QLineEdit(", ".join(rule.exclude_keywords) if rule else "")
        self.edit_exclude_keywords.setPlaceholderText("Optional words to exclude, e.g. draft, sample")
        self.edit_regex = QLineEdit(rule.regex_pattern if rule else "")
        self.edit_regex.setPlaceholderText(r"Optional regex, e.g. ^INV-\d{4} or (?P<client>\w+)_")
        self.combo_match_mode = QComboBox()
        self.combo_match_mode.setToolTip("Choose whether ANY or ALL positive keyword/website conditions must match")
        self.combo_match_mode.addItem("Match ANY keyword / website (OR)", "any")
        self.combo_match_mode.addItem("Match ALL keywords & websites (AND)", "all")
        if rule and rule.match_mode == "all":
            self.combo_match_mode.setCurrentIndex(1)

        bounds_row = QHBoxLayout()
        bounds_row.setSpacing(6)
        self.spin_min_mb = QDoubleSpinBox()
        self.spin_min_mb.setRange(0.0, 100000.0)
        self.spin_min_mb.setDecimals(1)
        self.spin_min_mb.setSuffix(" MB min")
        self.spin_min_mb.setToolTip("Minimum file size in MB (0 = off)")
        self.spin_min_mb.setValue(rule.min_size_mb if rule else 0.0)
        self.spin_max_mb = QDoubleSpinBox()
        self.spin_max_mb.setRange(0.0, 100000.0)
        self.spin_max_mb.setDecimals(1)
        self.spin_max_mb.setSuffix(" MB max")
        self.spin_max_mb.setToolTip("Maximum file size in MB (0 = off)")
        self.spin_max_mb.setValue(rule.max_size_mb if rule else 0.0)
        self.spin_min_age = QSpinBox()
        self.spin_min_age.setRange(0, 3650)
        self.spin_min_age.setSuffix(" d old")
        self.spin_min_age.setToolTip("Minimum file age in days (0 = off)")
        self.spin_min_age.setValue(rule.min_age_days if rule else 0)
        bounds_row.addWidget(self.spin_min_mb)
        bounds_row.addWidget(self.spin_max_mb)
        bounds_row.addWidget(self.spin_min_age)

        self.edit_rename = QLineEdit(rule.rename_template if rule else "")
        self.edit_rename.setPlaceholderText("Optional rename, e.g. {year}-{month}_{stem_slug}.{ext}")
        self.chk_auto_unzip = QCheckBox("Automatically extract .zip archives matched by this rule")
        self.chk_auto_unzip.setChecked(rule.auto_unzip if rule else False)

        has_advanced = bool(
            rule
            and (
                rule.exclude_keywords
                or rule.regex_pattern
                or rule.match_mode == "all"
                or rule.min_size_mb > 0
                or rule.max_size_mb > 0
                or rule.min_age_days > 0
                or rule.rename_template
                or rule.content_keywords
                or rule.auto_unzip
            )
        )
        btn_adv = QPushButton(
            "▾ Advanced Conditions (Exclude, Regex, Size/Age, Rename)"
            if has_advanced
            else "▸ Advanced Conditions (Exclude, Regex, Size/Age, Rename)"
        )
        btn_adv.setObjectName("GhostButton")
        btn_adv.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_adv.setToolTip("Expand or collapse advanced rule filters (exclusions, regex, PDF text, file size/age, renaming)")
        layout.addWidget(btn_adv)

        adv_box = QFrame()
        adv_box.setObjectName("SurfaceCard")
        adv_form = QFormLayout(adv_box)
        adv_form.setContentsMargins(12, 10, 12, 10)
        adv_form.addRow("Exclude Words:", self.edit_exclude_keywords)
        adv_form.addRow("Regex Pattern:", self.edit_regex)
        adv_form.addRow("Matches Inside PDF:", self.edit_content_keywords)
        adv_form.addRow("Condition Logic:", self.combo_match_mode)
        adv_form.addRow("Size / Age (0 = off):", bounds_row)
        rename_col = QVBoxLayout()
        rename_col.setSpacing(4)
        rename_col.addWidget(self.edit_rename)
        rename_col.addWidget(TokenChipBar(self.edit_rename))
        adv_form.addRow("Rename Template:", rename_col)
        adv_form.addRow("", self.chk_auto_unzip)
        adv_box.setVisible(has_advanced)
        layout.addWidget(adv_box)

        def _toggle_adv() -> None:
            now_vis = not adv_box.isVisible()
            adv_box.setVisible(now_vis)
            btn_adv.setText(
                "▾ Advanced Conditions (Exclude, Regex, Size/Age, Rename)"
                if now_vis
                else "▸ Advanced Conditions (Exclude, Regex, Size/Age, Rename)"
            )
            self.adjustSize()

        btn_adv.clicked.connect(_toggle_adv)

        # ------------------------------------------------------------------
        # 3. Plain-English Live Preview & Completeness Guard
        # ------------------------------------------------------------------
        self.preview_card = QFrame()
        self.preview_card.setObjectName("DlgRulePreviewCard")
        pv_row = QHBoxLayout(self.preview_card)
        pv_row.setContentsMargins(12, 8, 12, 8)
        pv_row.setSpacing(8)
        self.lbl_preview_dot = QLabel("●")
        self.lbl_live_preview = QLabel("")
        self.lbl_live_preview.setWordWrap(True)
        pv_row.addWidget(self.lbl_preview_dot, 0, Qt.AlignmentFlag.AlignTop)
        pv_row.addWidget(self.lbl_live_preview, 1)
        layout.addWidget(self.preview_card)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        self._ok_btn = buttons.button(QDialogButtonBox.StandardButton.Ok)
        if self._ok_btn is not None:
            self._ok_btn.setObjectName("PrimaryButton")
            self._ok_btn.setAccessibleName("Save Rule")
            self._ok_btn.setToolTip("Save this custom sorting rule")
        cancel_btn = buttons.button(QDialogButtonBox.StandardButton.Cancel)
        if cancel_btn is not None:
            cancel_btn.setToolTip("Discard changes to this rule")
        buttons.accepted.connect(self._validate_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        # Wire live normalization & preview updates
        self.edit_keywords.textChanged.connect(self._on_dlg_live_changed)
        self.edit_keywords.editingFinished.connect(self._normalize_dlg_keywords)
        self.edit_domains.textChanged.connect(self._on_dlg_live_changed)
        self.edit_domains.editingFinished.connect(self._normalize_dlg_domains)
        self.edit_exts.textChanged.connect(self._on_dlg_exts_edited)
        self.edit_exts.editingFinished.connect(self._normalize_dlg_exts)
        self.edit_content_keywords.textChanged.connect(self._on_dlg_live_changed)
        self.edit_exclude_keywords.textChanged.connect(self._on_dlg_live_changed)
        self.edit_regex.textChanged.connect(self._on_dlg_live_changed)
        self.combo_match_mode.currentIndexChanged.connect(self._on_dlg_live_changed)
        self.spin_min_mb.valueChanged.connect(self._on_dlg_live_changed)
        self.spin_max_mb.valueChanged.connect(self._on_dlg_live_changed)
        self.spin_min_age.valueChanged.connect(self._on_dlg_live_changed)

        self._refresh_dlg_chip_styles()
        self._sync_dlg_preview()

    def _refresh_dlg_chip_styles(self) -> None:
        cur_exts = set(self._norm_exts(self.edit_exts.text()))
        for btn, chip_exts in self._chip_buttons:
            active = all(e in cur_exts for e in chip_exts)
            btn.blockSignals(True)
            btn.setChecked(active)
            btn.blockSignals(False)
            if active:
                btn.setStyleSheet(
                    "QPushButton { padding: 3px 8px; font-size: 11px; border-radius: 6px; font-weight: 600; "
                    "background-color: rgba(10, 132, 255, 0.22); border: 1px solid #0A84FF; color: #FFFFFF; }"
                )
            else:
                btn.setStyleSheet(
                    "QPushButton { padding: 3px 8px; font-size: 11px; border-radius: 6px; font-weight: 500; "
                    "background-color: #141416; border: 1px solid #2C2C2E; color: #AEAEB2; }"
                    "QPushButton:hover { border-color: #48484A; color: #F5F5F7; }"
                )

    def _on_dlg_chip_clicked(self, chip_exts: tuple[str, ...], checked: bool) -> None:
        cur = self._norm_exts(self.edit_exts.text())
        if checked:
            for e in chip_exts:
                if e not in cur:
                    cur.append(e)
        else:
            cur = [e for e in cur if e not in chip_exts]
        self._suppress_sync = True
        try:
            self.edit_exts.setText(", ".join(cur))
        finally:
            self._suppress_sync = False
        self._refresh_dlg_chip_styles()
        self._sync_dlg_preview()

    def _on_dlg_exts_edited(self) -> None:
        if self._suppress_sync:
            return
        self._refresh_dlg_chip_styles()
        self._sync_dlg_preview()

    def _normalize_dlg_exts(self) -> None:
        norm = self._norm_exts(self.edit_exts.text())
        self._suppress_sync = True
        try:
            self.edit_exts.setText(", ".join(norm))
        finally:
            self._suppress_sync = False
        self._refresh_dlg_chip_styles()
        self._sync_dlg_preview()

    def _normalize_dlg_domains(self) -> None:
        norm = self._norm_domains(self.edit_domains.text())
        self._suppress_sync = True
        try:
            self.edit_domains.setText(", ".join(norm))
        finally:
            self._suppress_sync = False
        self._sync_dlg_preview()

    def _normalize_dlg_keywords(self) -> None:
        norm = self._norm_words(self.edit_keywords.text())
        self._suppress_sync = True
        try:
            self.edit_keywords.setText(", ".join(norm))
        finally:
            self._suppress_sync = False
        self._sync_dlg_preview()

    def _on_dlg_dest_index_changed(self, idx: int) -> None:
        if self._suppress_sync:
            return
        data = str(self.cmb_dest.itemData(idx) or "")
        if data == self._new_folder_sentinel:
            self._suppress_sync = True
            try:
                prev_idx = self.cmb_dest.findData(self._last_valid_dest)
                if prev_idx >= 0:
                    self.cmb_dest.setCurrentIndex(prev_idx)
                elif self.edit_dest is not None:
                    self.edit_dest.setText(self._last_valid_dest)
            finally:
                self._suppress_sync = False
            self._open_new_folder_from_dialog()
            return
        if data:
            self._last_valid_dest = data
        self._sync_dlg_preview()

    def _open_new_folder_from_dialog(self) -> None:
        win = self.parentWidget()
        while win is not None and not hasattr(win, "create_folder"):
            win = win.parentWidget()
        if win is None:
            return
        parent_hint = self._last_valid_dest.split("\\")[0] if self._last_valid_dest else ""
        created = win.create_folder(parent_hint, parent_widget=self)
        if created:
            self._suppress_sync = True
            try:
                existing_idx = self.cmb_dest.findData(created)
                if existing_idx < 0:
                    insert_at = max(0, self.cmb_dest.count() - 1)
                    self.cmb_dest.insertItem(insert_at, created, created)
                    existing_idx = insert_at
                self.cmb_dest.setCurrentIndex(existing_idx)
                if self.edit_dest is not None:
                    self.edit_dest.setText(created)
                self._last_valid_dest = created
            finally:
                self._suppress_sync = False
            self._sync_dlg_preview()

    def _on_dlg_live_changed(self, *_args: Any) -> None:
        if self._suppress_sync:
            return
        if self.edit_dest is not None:
            typed_dest = self.edit_dest.text().strip()
            if typed_dest and typed_dest != "+ New Folder...":
                self._last_valid_dest = typed_dest
        self._sync_dlg_preview()

    def _sync_dlg_preview(self) -> None:
        exts = self._norm_exts(self.edit_exts.text())
        words = self._norm_words(self.edit_keywords.text())
        doms = self._norm_domains(self.edit_domains.text())
        ckws = self._norm_words(self.edit_content_keywords.text())
        excl = self._norm_words(self.edit_exclude_keywords.text())
        rx = self.edit_regex.text().strip()
        dest = (self.edit_dest.text().strip() if self.edit_dest is not None else "") or self._last_valid_dest or "Documents"
        mode = str(self.combo_match_mode.currentData() or "any")
        min_mb = float(self.spin_min_mb.value())
        max_mb = float(self.spin_max_mb.value())
        min_age = int(self.spin_min_age.value())

        has_cue = self._has_any_cue(
            extensions=exts,
            keywords=words,
            domains=doms,
            content_keywords=ckws,
            regex_pattern=rx,
            min_size_mb=min_mb,
            max_size_mb=max_mb,
            min_age_days=min_age,
        )
        sentence = self._describe_plain(
            extensions=exts,
            keywords=words,
            domains=doms,
            destination=dest,
            match_mode=mode,
            exclude_keywords=excl,
            content_keywords=ckws,
            regex_pattern=rx,
            min_size_mb=min_mb,
            max_size_mb=max_mb,
            min_age_days=min_age,
        )
        self.lbl_live_preview.setText(sentence)
        if has_cue:
            self.preview_card.setStyleSheet(
                "QFrame#DlgRulePreviewCard { background-color: rgba(10, 132, 255, 0.10); "
                "border: 1px solid rgba(10, 132, 255, 0.35); border-radius: 9px; }"
            )
            self.lbl_preview_dot.setStyleSheet("color: #3B82F6; font-size: 10px; border: none;")
            self.lbl_live_preview.setStyleSheet("color: #F5F5F7; font-size: 12px; border: none;")
        else:
            self.preview_card.setStyleSheet(
                "QFrame#DlgRulePreviewCard { background-color: rgba(255, 159, 10, 0.10); "
                "border: 1px solid rgba(255, 159, 10, 0.34); border-radius: 9px; }"
            )
            self.lbl_preview_dot.setStyleSheet("color: #FF9F0A; font-size: 10px; border: none;")
            self.lbl_live_preview.setStyleSheet("color: #FFD60A; font-size: 12px; border: none;")

        if self._ok_btn is not None:
            self._ok_btn.setEnabled(has_cue)
            if has_cue:
                leaf = dest.replace("/", "\\").strip("\\").split("\\")[-1] or "Downloads"
                short_leaf = (leaf[:20] + "…") if len(leaf) > 21 else leaf
                self._ok_btn.setText(f"Save Rule → {short_leaf}")
            else:
                self._ok_btn.setText("Pick a file type, word, or website")

    def _validate_accept(self) -> None:
        dest = (self.edit_dest.text().strip() if self.edit_dest is not None else "") or self._last_valid_dest
        if not dest or dest == "+ New Folder...":
            QMessageBox.warning(self, "Missing Folder", "Please select or enter a destination folder.")
            return
        built = self.build_rule()
        if not self._has_any_cue(
            extensions=built.extensions,
            keywords=built.keywords,
            domains=built.domains,
            content_keywords=built.content_keywords,
            regex_pattern=built.regex_pattern,
            min_size_mb=built.min_size_mb,
            max_size_mb=built.max_size_mb,
            min_age_days=built.min_age_days,
        ):
            QMessageBox.warning(
                self,
                "Incomplete Rule",
                "Add at least one file type, filename word, or website so Download Sorter knows which files to catch.",
            )
            return
        self.accept()

    def build_rule(self) -> Rule:
        exts = self._norm_exts(self.edit_exts.text())
        words = self._norm_words(self.edit_keywords.text())
        doms = self._norm_domains(self.edit_domains.text())
        ckws = self._norm_words(self.edit_content_keywords.text())
        excl = self._norm_words(self.edit_exclude_keywords.text())
        dest = (self.edit_dest.text().strip() if self.edit_dest is not None else "") or self._last_valid_dest or "Documents"
        if dest == "+ New Folder...":
            dest = self._last_valid_dest or "Documents"
        name = self.edit_name.text().strip() or self._suggest_name(exts, words, doms, dest)
        return Rule(
            id=self._base_id,
            name=name,
            destination=dest,
            keywords=words,
            domains=doms,
            extensions=exts,
            content_keywords=ckws,
            exclude_keywords=excl,
            regex_pattern=self.edit_regex.text().strip(),
            match_mode=str(self.combo_match_mode.currentData() or "any"),
            min_size_mb=float(self.spin_min_mb.value()),
            max_size_mb=float(self.spin_max_mb.value()),
            min_age_days=int(self.spin_min_age.value()),
            rename_template=self.edit_rename.text().strip(),
            auto_unzip=self.chk_auto_unzip.isChecked(),
            enabled=self.chk_enabled.isChecked(),
        )


class DetoxDialog(QDialog):
    """Downloads Detox dialog for reviewing old installers (>30d) and empty folders."""

    def __init__(self, service: SorterService, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        from download_sorter.ui.emblems import DetoxEmblemWidget

        self.service = service
        self.setWindowTitle("Old files in Downloads")
        self.setMinimumSize(620, 440)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(10)

        hdr = QHBoxLayout()
        hdr.setSpacing(12)
        emblem = DetoxEmblemWidget(size=48, active=True)
        self.lbl_summary = QLabel("Scanning for installers older than 30 days and empty folders...")
        self.lbl_summary.setObjectName("MutedText")
        self.lbl_summary.setWordWrap(True)
        hdr.addWidget(emblem)
        hdr.addWidget(self.lbl_summary, 1)
        root.addLayout(hdr)

        self.tbl_installers = QTableWidget(0, 3)
        self.tbl_installers.setHorizontalHeaderLabels(["Installer", "Age (Days)", "Size"])
        self.tbl_installers.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tbl_installers.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        root.addWidget(self.tbl_installers, 1)

        btn_row = QHBoxLayout()
        self.btn_recycle = QPushButton("Recycle Selected Installers")
        self.btn_recycle.setObjectName("DangerButton")
        self.btn_recycle.setToolTip("Send the highlighted old installer files (.exe/.msi) to the Recycle Bin")
        self.btn_recycle.clicked.connect(self._on_recycle_installers)
        self.btn_prune = QPushButton("Prune Empty Folders")
        self.btn_prune.setToolTip("Remove empty subfolders discovered inside Downloads")
        self.btn_prune.clicked.connect(self._on_prune_folders)
        btn_close = QPushButton("Close")
        btn_close.setToolTip("Close this window")
        btn_close.clicked.connect(self.accept)
        btn_row.addWidget(self.btn_recycle)
        btn_row.addWidget(self.btn_prune)
        btn_row.addStretch(1)
        btn_row.addWidget(btn_close)
        root.addLayout(btn_row)

        self._empty_folders: list[str] = []
        self._reload()

    def _reload(self) -> None:
        scan = self.service.scan_detox_now(old_days=30)
        installers = scan.get("old_installers") or []
        self._empty_folders = list(scan.get("empty_folders") or [])
        total_mb = (int(scan.get("total_bytes") or 0)) / (1024 * 1024)
        self.lbl_summary.setText(
            f"Found {len(installers)} old installer(s) ({total_mb:.1f} MB) and "
            f"{len(self._empty_folders)} empty folder(s)."
        )
        self.btn_prune.setEnabled(bool(self._empty_folders))
        self.tbl_installers.setRowCount(len(installers))
        for idx, item in enumerate(installers):
            name_it = QTableWidgetItem(str(item["name"]))
            name_it.setData(Qt.ItemDataRole.UserRole, str(item["path"]))
            name_it.setToolTip(str(item["path"]))
            age_it = QTableWidgetItem(f"{item['age_days']}d")
            sz_it = QTableWidgetItem(f"{int(item['size_bytes']) / (1024 * 1024):.1f} MB")
            self.tbl_installers.setItem(idx, 0, name_it)
            self.tbl_installers.setItem(idx, 1, age_it)
            self.tbl_installers.setItem(idx, 2, sz_it)

    def _on_recycle_installers(self) -> None:
        rows = {idx.row() for idx in self.tbl_installers.selectionModel().selectedRows()}
        if not rows:
            rows = set(range(self.tbl_installers.rowCount()))
        paths = [
            str(self.tbl_installers.item(r, 0).data(Qt.ItemDataRole.UserRole))
            for r in sorted(rows)
            if self.tbl_installers.item(r, 0) is not None
        ]
        if not paths:
            return
        res = self.service.delete_detox_installers(paths, use_recycle_bin=True)
        self._reload()
        if res["failed"]:
            QMessageBox.warning(self, "Some Files Skipped", not_recycled_sentence(len(res["failed"])))

    def _on_prune_folders(self) -> None:
        if self._empty_folders:
            self.service.prune_detox_folders(self._empty_folders)
            self._reload()


def _fit_bold_text(btn: QPushButton, side_padding: int = 16) -> None:
    """Keep a button wide enough for its text in bold.

    The section buttons turn semi-bold when picked, which makes the text
    wider than the width Qt measured for the normal weight. Without this
    the picked label (for example "Activity") is cut off at both ends.
    """
    btn.ensurePolished()
    bold = QFont(btn.font())
    bold.setWeight(QFont.Weight.Bold)
    text_w = QFontMetrics(bold).horizontalAdvance(btn.text())
    # Padding on both sides, the 1px border, and a little room for rounding.
    btn.setMinimumWidth(text_w + 2 * side_padding + 2 + 4)


def _refresh_style(widget: QWidget) -> None:
    """Re-polish widget after dynamic property mutation for PySide6 QSS rules."""
    widget.style().unpolish(widget)
    widget.style().polish(widget)


def _relayout_up(widget: QWidget) -> None:
    """Recompute the layouts above ``widget`` now.

    A page that is not the current tab does not lay itself out again when a child
    is hidden, so the window kept the old, larger minimum size.
    """
    parent = widget.parentWidget()
    while parent is not None:
        if parent.layout() is not None:
            parent.layout().invalidate()
        parent.updateGeometry()
        if parent.isWindow():
            break
        parent = parent.parentWidget()


def _style_table(table: QTableWidget) -> None:
    """Apply clean borderless-grid Argon table chrome and 40px row spacing."""
    table.setShowGrid(False)
    table.setAlternatingRowColors(True)
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
    table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    table.verticalHeader().setVisible(False)
    table.verticalHeader().setDefaultSectionSize(scaled_px(40))
    table.horizontalHeader().setHighlightSections(False)


class WalkthroughDialog(QDialog):
    """Calm Apple-minimal 3-step onboarding modal with Sorty and finite entrance transitions."""

    def __init__(self, watch_root: Path, hold_days: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("WalkthroughModal")
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFixedSize(600, 440)
        self._drag_offset: QPoint | None = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 16, 16, 16)

        container = QFrame(self)
        container.setObjectName("ModalContainer")
        shadow = QGraphicsDropShadowEffect(container)
        shadow.setBlurRadius(32)
        shadow.setOffset(0, 10)
        shadow.setColor(qcolor(0, 0, 0, 165))
        container.setGraphicsEffect(shadow)
        outer.addWidget(container)

        layout = QVBoxLayout(container)
        layout.setContentsMargins(24, 22, 24, 20)
        layout.setSpacing(16)

        # Clean unboxed Apple header: calm Sorty + eyebrow + title + concise summary
        header_row = QHBoxLayout()
        header_row.setContentsMargins(0, 0, 0, 0)
        header_row.setSpacing(14)

        self.mascot_widget = SortyMascotWidget(size=58, parent=container)
        self.mascot_widget.setToolTip("Click Sorty for a tip & cute animation!")
        self.mascot_widget.clicked.connect(
            lambda tip: self.lbl_mascot_speech.setText(f'Sorty Tip: "{tip}"')
        )
        header_row.addWidget(self.mascot_widget, 0, Qt.AlignmentFlag.AlignTop)

        header_text = QVBoxLayout()
        header_text.setContentsMargins(0, 0, 0, 0)
        header_text.setSpacing(4)

        self.lbl_step_badge = QLabel("STEP 1 OF 3")
        self.lbl_step_badge.setStyleSheet(
            "color: #0A84FF; font-size: 11px; font-weight: 700; letter-spacing: 0.7px;"
        )
        header_text.addWidget(self.lbl_step_badge)

        self.lbl_banner_title = QLabel("Welcome to Download Sorter")
        self.lbl_banner_title.setWordWrap(True)
        self.lbl_banner_title.setStyleSheet("font-size: 18px; font-weight: 600; color: #F5F5F7;")
        header_text.addWidget(self.lbl_banner_title)

        self.lbl_mascot_speech = QLabel("")
        self.lbl_mascot_speech.setWordWrap(True)
        self.lbl_mascot_speech.setStyleSheet("color: #98989D; font-size: 13px; line-height: 1.35;")
        header_text.addWidget(self.lbl_mascot_speech)

        header_row.addLayout(header_text, 1)
        layout.addLayout(header_row)

        # Calm Recessed Diagram Stage; step 2 shows the rule pack chooser in its place.
        self.stage_canvas = WalkthroughDiagramCanvas(container)
        self.stage_canvas.setMinimumSize(500, 148)
        self.packs_panel = self._build_packs_panel()
        self.stage = QStackedWidget()
        self.stage.setFixedHeight(148)
        self.stage.addWidget(self.stage_canvas)
        self.stage.addWidget(self.packs_panel)
        layout.addWidget(self.stage)

        # Concise 1-line footnote per step (unboxed, zero nested border clutter)
        self.pages = QStackedWidget()
        self.pages.setFixedHeight(28)
        self.pages.addWidget(self._build_page(f"Watching: {watch_root}  ·  Every move can be undone"))
        self.pages.addWidget(
            self._build_page("Files nothing asks for still go into a folder for their type, like Documents or Images")
        )
        self.pages.addWidget(
            self._build_page("Type a file name in “Where would a file go?” to test  ·  Reopen Guide from the toolbar")
        )
        layout.addWidget(self.pages)

        layout.addStretch(1)

        # Footer: StepDots on left, Skip / Back / Next on right
        footer = QHBoxLayout()
        footer.setSpacing(8)
        self._dots: list[QLabel] = []
        for _ in range(3):
            dot = QLabel("")
            dot.setObjectName("StepDot")
            self._dots.append(dot)
            footer.addWidget(dot)

        footer.addStretch(1)

        self.btn_chrome_setup = InteractiveRibbonBtn(
            "Chrome Guide",
            make_vector_icon("help", "#69E6AD", 14),
        )
        self.btn_chrome_setup.setObjectName("GhostButton")
        self.btn_chrome_setup.setToolTip("Open the 4-step picture guide to set up the Chrome extension")
        self.btn_chrome_setup.clicked.connect(self._on_open_chrome_guide_clicked)
        self.btn_chrome_setup.setVisible(False)

        self.btn_skip = InteractiveRibbonBtn("Skip")
        self.btn_skip.setObjectName("GhostButton")
        self.btn_skip.setToolTip("Skip the onboarding guide and go straight to Download Sorter")
        self.btn_skip.clicked.connect(self.accept)

        self.btn_back = InteractiveRibbonBtn("Back", make_vector_icon("arrow_left", "#F5F5F7", 15))
        self.btn_back.setToolTip("Go to previous step")
        self.btn_back.clicked.connect(lambda: self._go(self.pages.currentIndex() - 1))

        self.btn_next = InteractiveRibbonBtn("Next", make_vector_icon("arrow_right", "#FFFFFF", 15))
        self.btn_next.setObjectName("PrimaryButton")
        self.btn_next.setToolTip("Continue to next walkthrough step or finish setup")
        self.btn_next.clicked.connect(self._on_next_clicked)

        footer.addWidget(self.btn_chrome_setup)
        footer.addWidget(self.btn_skip)
        footer.addWidget(self.btn_back)
        footer.addWidget(self.btn_next)
        layout.addLayout(footer)

        self._step_meta = [
            (
                "STEP 1 OF 3",
                "Downloads, Kept Tidy",
                "I'm Sorty. When a file lands in Downloads, I put it in the right folder. "
                "Folders you made yourself are left alone.",
            ),
            (
                "STEP 2 OF 3",
                "What Do You Download Most?",
                "Tick any that fit and I'll add folders for them. You can change all of it later on the Folders screen.",
            ),
            (
                "STEP 3 OF 3",
                "Design Your Folders",
                "On Folders, press + to make a folder, then click the blue words to say what goes in it. "
                "Drag a folder onto another to put it inside.",
            ),
        ]
        self._go(0)

    def _build_packs_panel(self) -> QWidget:
        panel = QWidget()
        panel.setObjectName("WalkthroughPacks")
        grid = QGridLayout(panel)
        grid.setContentsMargins(4, 6, 4, 6)
        grid.setHorizontalSpacing(18)
        grid.setVerticalSpacing(10)
        self.pack_boxes: dict[str, QCheckBox] = {}
        for index, (key, (label, description)) in enumerate(STARTER_PACK_LABELS.items()):
            box = QCheckBox(label.replace("&", "&&"))  # a single & would mark a shortcut key
            box.setAccessibleName(label)
            box.setToolTip(description)
            box.setAccessibleDescription(description)
            self.pack_boxes[key] = box
            grid.addWidget(box, index // 2, index % 2)
        return panel

    def selected_packs(self) -> list[str]:
        """The rule packs ticked on step 2, in the order they are offered."""
        return [key for key, box in self.pack_boxes.items() if box.isChecked()]

    def _build_page(self, highlight_text: str) -> QWidget:
        page = QWidget()
        pl = QVBoxLayout(page)
        pl.setContentsMargins(2, 0, 2, 0)
        pl.setSpacing(0)
        pill = QLabel(highlight_text)
        pill.setWordWrap(True)
        pill.setStyleSheet("color: #8E8E93; font-size: 12px;")
        pl.addWidget(pill)
        return page

    def _go(self, index: int) -> None:
        idx = max(0, min(2, index))
        self.pages.setCurrentIndex(idx)
        self.stage_canvas.set_step(idx)
        self.stage.setCurrentWidget(self.packs_panel if idx == 1 else self.stage_canvas)
        self.mascot_widget.set_step(idx)

        badge_txt, title_txt, speech_txt = self._step_meta[idx]
        self.lbl_step_badge.setText(badge_txt)
        self.lbl_banner_title.setText(title_txt)
        self.lbl_mascot_speech.setText(speech_txt)

        for i, dot in enumerate(self._dots):
            dot.setProperty("active", "true" if i == idx else "false")
            dot.setProperty("done", "true" if i < idx else "false")
            _refresh_style(dot)

        self.btn_back.setEnabled(idx > 0)
        self.btn_chrome_setup.setVisible(idx == 2)
        if idx == 2:
            self.btn_next.setText("Finish Guide")
            self.btn_next.setIcon(make_vector_icon("check", "#FFFFFF", 15))
        else:
            self.btn_next.setText("Next")
            self.btn_next.setIcon(make_vector_icon("arrow_right", "#FFFFFF", 15))

    def _on_open_chrome_guide_clicked(self) -> None:
        parent = self.parentWidget()
        self.accept()
        if parent is not None and hasattr(parent, "open_chrome_walkthrough"):
            parent.open_chrome_walkthrough()

    def _on_next_clicked(self) -> None:
        idx = self.pages.currentIndex()
        if idx < 2:
            self._go(idx + 1)
        else:
            self.accept()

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


def _make_surface_card(
    title: str,
    subtitle: str | QWidget = "",
    right_widget: QWidget | None = None,
) -> tuple[QFrame, QVBoxLayout]:
    """Create a borderless-interior Apple-inspired surface card with a 1px hairline divider."""
    card = QFrame()
    card.setObjectName("SurfaceCard")
    root = QVBoxLayout(card)
    root.setContentsMargins(16, 14, 16, 14)
    root.setSpacing(10)

    hdr_row = QHBoxLayout()
    hdr_row.setSpacing(10)
    title_col = QVBoxLayout()
    title_col.setSpacing(2)
    lbl_title = QLabel(title)
    lbl_title.setObjectName("CardTitle")
    title_col.addWidget(lbl_title)
    if isinstance(subtitle, QWidget):
        subtitle.setParent(card)
        subtitle.setVisible(False)
        tip_txt = subtitle.text() if isinstance(subtitle, QLabel) else ""
        if tip_txt:
            lbl_title.setToolTip(tip_txt)
            card.setToolTip(tip_txt)
    elif subtitle:
        lbl_title.setToolTip(subtitle)
        card.setToolTip(subtitle)
    hdr_row.addLayout(title_col, 1)
    if right_widget is not None:
        hdr_row.addWidget(right_widget)
    root.addLayout(hdr_row)

    divider = QFrame()
    divider.setObjectName("CardDivider")
    root.addWidget(divider)
    return card, root


def _format_bytes(size_bytes: int) -> str:
    """Format byte counts concisely for Apple-style storage pills and table columns."""
    value = float(max(0, int(size_bytes)))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024.0 or unit == "TB":
            if unit == "B":
                return f"{int(value)} B"
            return f"{value:.1f} {unit}" if value < 100 else f"{value:.0f} {unit}"
        value /= 1024.0
    return "0 B"


def _reveal_in_explorer(target: Path) -> None:
    """Open Windows Explorer selecting ``target`` when present, or its parent folder."""
    if sys.platform != "win32":
        return
    try:
        if target.exists():
            subprocess.Popen(["explorer.exe", f"/select,{target}"])
        elif target.parent.exists() and hasattr(os, "startfile"):
            os.startfile(str(target.parent))
    except Exception as exc:
        logging.debug("Could not reveal %s in Explorer: %s", target, exc)


def _dup_group_key(item: dict[str, Any]) -> tuple[int, str]:
    """Group quarantined copies sharing exact size and normalized base filename stem."""
    stem = Path(str(item["name"])).stem
    normalized = re.sub(r"(?:\s+\(\d+\)|\s+\(Restored(?:\s+\d+)?\))$", "", stem, flags=re.IGNORECASE)
    return (int(item.get("size_bytes", 0)), normalized.lower())


class DuplicateManagerDialog(QDialog):
    """Native Apple Sequoia dialog to inspect and safely delete files quarantined in ``Duplicates``."""

    duplicates_changed = Signal()

    def __init__(self, service: SorterService, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.service = service
        self._entries: list[dict[str, Any]] = []
        self._checkboxes: list[QCheckBox] = []
        self._syncing_checks = False

        self.setWindowTitle("Manage Duplicate Files")
        self.setMinimumSize(780, 460)
        self.resize(860, 540)
        self.setStyleSheet(STYLESHEET)

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(12)

        hdr_row = QHBoxLayout()
        hdr_row.setSpacing(12)
        title_col = QVBoxLayout()
        title_col.setSpacing(3)
        self.lbl_title = QLabel("Duplicate Files")
        self.lbl_title.setObjectName("CardTitle")
        dup_sub_text = (
            "Duplicate or browser-numbered downloads isolated inside Duplicates\\. "
            "Your sorted originals stay untouched until you choose Replace Old, Delete New, or Keep Both."
        )
        lbl_sub = QLabel(dup_sub_text, self)
        lbl_sub.setVisible(False)
        self.setToolTip(dup_sub_text)
        self.lbl_title.setToolTip(dup_sub_text)
        title_col.addWidget(self.lbl_title)
        hdr_row.addLayout(title_col, 1)

        self.lbl_reclaim_pill = QLabel("0 B")
        self.lbl_reclaim_pill.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_reclaim_pill.setToolTip("Total size of selected or quarantined duplicate files")
        hdr_row.addWidget(self.lbl_reclaim_pill)
        root.addLayout(hdr_row)

        # Smart selection toolbar
        tools = QHBoxLayout()
        tools.setSpacing(8)
        self.btn_select_all = InteractiveRibbonBtn("Select all")
        self.btn_select_all.setToolTip("Check all duplicate files in the table")
        self.btn_select_all.clicked.connect(self.select_all)
        self.btn_keep_newest = InteractiveRibbonBtn("Keep newest copy")
        self.btn_keep_newest.setToolTip(
            "Leave the newest quarantined copy in each group unchecked and select older duplicate copies"
        )
        self.btn_keep_newest.clicked.connect(self.select_all_except_newest)
        self.btn_clear_sel = InteractiveRibbonBtn("Clear")
        self.btn_clear_sel.setObjectName("GhostButton")
        self.btn_clear_sel.setToolTip("Uncheck all selected duplicate files")
        self.btn_clear_sel.clicked.connect(self.clear_selection)
        tools.addWidget(self.btn_select_all)
        tools.addWidget(self.btn_keep_newest)
        tools.addWidget(self.btn_clear_sel)
        tools.addStretch(1)
        root.addLayout(tools)

        self.tbl_dups = QTableWidget(0, 6)
        self.tbl_dups.setHorizontalHeaderLabels(
            ["", "Duplicate File", "Original Copy", "Quarantine Folder", "Modified", "Size"]
        )
        _style_table(self.tbl_dups)
        hdr = self.tbl_dups.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        hdr.setSectionResizeMode(5, QHeaderView.ResizeMode.Fixed)
        self.tbl_dups.setColumnWidth(0, scaled_px(38))
        self.tbl_dups.setColumnWidth(3, scaled_px(136))
        self.tbl_dups.setColumnWidth(4, scaled_px(126))
        self.tbl_dups.setColumnWidth(5, scaled_px(84))
        self.tbl_dups.cellClicked.connect(self._on_cell_clicked)
        self.tbl_dups.itemSelectionChanged.connect(self._update_summary)
        self.tbl_dups.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tbl_dups.customContextMenuRequested.connect(self._show_context_menu)
        root.addWidget(self.tbl_dups, 1)

        self.lbl_empty = QLabel("No quarantined duplicates right now — your Duplicates folder is clean!")
        self.lbl_empty.setObjectName("MutedText")
        self.lbl_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        root.addWidget(self.lbl_empty)

        resolve_bar = QHBoxLayout()
        resolve_bar.setSpacing(8)
        self.btn_replace_old = InteractiveRibbonBtn("Replace Old")
        self.btn_replace_old.setToolTip(
            "Recycle the matched older file inside Downloads and replace it with this newer duplicate"
        )
        self.btn_replace_old.setStyleSheet(
            "QPushButton { background: rgba(255, 159, 10, 32); color: #FF9F0A; "
            "border: 1px solid rgba(255, 159, 10, 120); border-radius: 7px; font-weight: 600; padding: 6px 12px; }"
            "QPushButton:hover { background: rgba(255, 159, 10, 56); }"
            "QPushButton:disabled { background: #1C1C1E; color: #636366; border-color: #2C2C2E; }"
        )
        self.btn_replace_old.clicked.connect(lambda: self.replace_old_for_rows())

        self.btn_delete_locate_old = InteractiveRibbonBtn("Delete New && Locate Old")
        self.btn_delete_locate_old.setToolTip(
            "Move the newly downloaded duplicate to the Recycle Bin and highlight the older file in File Explorer"
        )
        self.btn_delete_locate_old.clicked.connect(lambda: self.delete_new_and_locate_old_for_rows())

        self.btn_keep_both = InteractiveRibbonBtn("Keep Both")
        self.btn_keep_both.setToolTip(
            "Move the duplicate beside its older copy in the destination folder using numbered naming (e.g. name (2))"
        )
        self.btn_keep_both.clicked.connect(lambda: self.keep_both_for_rows())

        resolve_bar.addWidget(self.btn_replace_old)
        resolve_bar.addWidget(self.btn_delete_locate_old)
        resolve_bar.addWidget(self.btn_keep_both)
        resolve_bar.addStretch(1)
        root.addLayout(resolve_bar)

        footer = QHBoxLayout()
        footer.setSpacing(10)
        self.btn_open_dups = InteractiveRibbonBtn(
            "Open Duplicates Folder",
            make_vector_icon("folder", "#F5F5F7", 14),
        )
        self.btn_open_dups.setObjectName("GhostButton")
        self.btn_open_dups.setToolTip("Open the Duplicates quarantine folder in File Explorer")
        self.btn_open_dups.clicked.connect(self._open_duplicates_folder)
        footer.addWidget(self.btn_open_dups)
        footer.addStretch(1)

        btn_close = QPushButton("Close")
        btn_close.setToolTip("Close the duplicate files manager")
        btn_close.clicked.connect(self.accept)
        footer.addWidget(btn_close)

        self.btn_delete_checked = InteractiveRibbonBtn(
            "Delete Selected to Recycle Bin",
            make_vector_icon("delete", "#FFFFFF", 14),
        )
        self.btn_delete_checked.setObjectName("DangerButton")
        self.btn_delete_checked.setToolTip("Move all checked duplicate files to the Windows Recycle Bin")
        self.btn_delete_checked.clicked.connect(lambda: self.delete_checked_files(confirm=True))
        footer.addWidget(self.btn_delete_checked)
        root.addLayout(footer)

        self.reload()

    def reload(self) -> None:
        self._entries = self.service.list_duplicate_files()
        self._checkboxes.clear()
        self.tbl_dups.setRowCount(len(self._entries))
        has_rows = len(self._entries) > 0
        self.tbl_dups.setVisible(has_rows)
        self.lbl_empty.setVisible(not has_rows)

        for idx, entry in enumerate(self._entries):
            chk = QCheckBox()
            chk.setAccessibleName(f"Select {entry.get('name') or 'this duplicate'}")
            chk.stateChanged.connect(lambda _s: self._update_summary())
            holder = QWidget()
            hl = QHBoxLayout(holder)
            hl.setContentsMargins(0, 0, 0, 0)
            hl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            hl.addWidget(chk)
            self.tbl_dups.setCellWidget(idx, 0, holder)
            self._checkboxes.append(chk)

            name_item = QTableWidgetItem(str(entry["name"]))
            name_item.setToolTip(str(entry["path"]))
            name_item.setData(Qt.ItemDataRole.UserRole, str(entry["path"]))
            name_item.setData(Qt.ItemDataRole.UserRole + 1, str(entry.get("existing_path") or ""))
            self.tbl_dups.setItem(idx, 1, name_item)

            orig_rel = str(entry.get("existing_rel_path") or "").strip()
            orig_abs = str(entry.get("existing_path") or "").strip()
            orig_item = QTableWidgetItem(orig_rel if orig_rel else "— (not matched)")
            orig_item.setToolTip(orig_abs if orig_abs else "No matching older file found inside Downloads")
            orig_item.setForeground(qcolor("#64D2FF" if orig_rel else "#636366"))
            self.tbl_dups.setItem(idx, 2, orig_item)

            sub_item = QTableWidgetItem(str(entry["subfolder"]))
            sub_item.setForeground(qcolor("#8E8E93"))
            self.tbl_dups.setItem(idx, 3, sub_item)

            ts = datetime.fromtimestamp(float(entry["mtime"])).strftime("%Y-%m-%d %H:%M")
            ts_item = QTableWidgetItem(ts)
            ts_item.setForeground(qcolor("#8E8E93"))
            self.tbl_dups.setItem(idx, 4, ts_item)

            sz_item = QTableWidgetItem(_format_bytes(int(entry["size_bytes"])))
            sz_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.tbl_dups.setItem(idx, 5, sz_item)

        self._update_summary()

    def _target_rows(self) -> list[int]:
        checked = [i for i, chk in enumerate(self._checkboxes) if i < len(self._entries) and chk.isChecked()]
        if checked:
            return checked
        cur = self.tbl_dups.currentRow()
        if 0 <= cur < len(self._entries):
            return [cur]
        if len(self._entries) == 1:
            return [0]
        return []

    def _on_cell_clicked(self, row: int, col: int) -> None:
        if col != 0 and 0 <= row < len(self._checkboxes):
            chk = self._checkboxes[row]
            chk.setChecked(not chk.isChecked())

    def checked_paths(self) -> list[Path]:
        return [
            Path(str(self._entries[idx]["path"]))
            for idx, chk in enumerate(self._checkboxes)
            if idx < len(self._entries) and chk.isChecked()
        ]

    def select_all(self) -> None:
        self._syncing_checks = True
        try:
            for chk in self._checkboxes:
                chk.setChecked(True)
        finally:
            self._syncing_checks = False
        self._update_summary()

    def clear_selection(self) -> None:
        self._syncing_checks = True
        try:
            for chk in self._checkboxes:
                chk.setChecked(False)
        finally:
            self._syncing_checks = False
        self._update_summary()

    def select_all_except_newest(self) -> None:
        """Select older duplicate copies within each matching group, leaving the newest unchecked."""
        newest_index_by_key: dict[tuple[int, str], int] = {}
        for idx, entry in enumerate(self._entries):
            key = _dup_group_key(entry)
            if key not in newest_index_by_key:
                # _entries is sorted newest-first, so the first seen index is newest.
                newest_index_by_key[key] = idx
        keep_indices = set(newest_index_by_key.values())
        self._syncing_checks = True
        try:
            for idx, chk in enumerate(self._checkboxes):
                chk.setChecked(idx not in keep_indices)
        finally:
            self._syncing_checks = False
        self._update_summary()

    def _update_summary(self) -> None:
        if self._syncing_checks:
            return
        total_count = len(self._entries)
        total_bytes = sum(int(e["size_bytes"]) for e in self._entries)
        selected_indices = [i for i, chk in enumerate(self._checkboxes) if chk.isChecked()]
        sel_count = len(selected_indices)
        sel_bytes = sum(int(self._entries[i]["size_bytes"]) for i in selected_indices)

        self.lbl_title.setText(f"Duplicate Files ({total_count})" if total_count else "Duplicate Files")
        if sel_count > 0:
            self.lbl_reclaim_pill.setText(f"Reclaim {_format_bytes(sel_bytes)} ({sel_count} selected)")
            self.lbl_reclaim_pill.setStyleSheet(
                "background-color: rgba(48, 209, 88, 0.16); color: #30D158; "
                "border: 1px solid rgba(48, 209, 88, 0.42); border-radius: 12px; "
                "padding: 5px 12px; font-size: 12px; font-weight: 600;"
            )
            self.btn_delete_checked.setText(f"Delete Selected ({sel_count})")
            self.btn_delete_checked.setEnabled(True)
        else:
            self.lbl_reclaim_pill.setText(
                f"Total Quarantined: {_format_bytes(total_bytes)}" if total_count else "0 B Quarantined"
            )
            self.lbl_reclaim_pill.setStyleSheet(
                "background-color: rgba(255, 159, 10, 0.14); color: #FF9F0A; "
                "border: 1px solid rgba(255, 159, 10, 0.38); border-radius: 12px; "
                "padding: 5px 12px; font-size: 12px; font-weight: 600;"
            )
            self.btn_delete_checked.setText("Delete Selected to Recycle Bin")
            self.btn_delete_checked.setEnabled(False)

        self.btn_select_all.setEnabled(total_count > 0)
        self.btn_keep_newest.setEnabled(total_count > 1)
        self.btn_clear_sel.setEnabled(sel_count > 0)

        target_rows = self._target_rows()
        has_target = len(target_rows) > 0
        has_replaceable = any(bool(self._entries[r].get("existing_path")) for r in target_rows)
        self.btn_replace_old.setEnabled(has_replaceable)
        self.btn_delete_locate_old.setEnabled(has_target)
        self.btn_keep_both.setEnabled(has_target)

    def _show_context_menu(self, pos: QPoint) -> None:
        row = self.tbl_dups.rowAt(pos.y())
        if row < 0 or row >= len(self._entries):
            return
        entry = self._entries[row]
        has_old = bool(entry.get("existing_path"))
        menu = QMenu(self)
        act_replace = menu.addAction("Replace Older Copy with This")
        act_replace.setEnabled(has_old)
        act_del_loc = menu.addAction("Delete New && Locate Old")
        act_keep_both = menu.addAction("Keep Both (Move Beside Original)")
        menu.addSeparator()
        act_reveal = menu.addAction("Show Duplicate in File Explorer")
        act_reveal_old = menu.addAction("Show Original in File Explorer")
        act_reveal_old.setEnabled(has_old)
        act_toggle = menu.addAction(
            "Uncheck File" if self._checkboxes[row].isChecked() else "Select File for Deletion"
        )
        chosen = menu.exec(self.tbl_dups.viewport().mapToGlobal(pos))
        if chosen == act_replace:
            self.replace_old_for_rows([row])
        elif chosen == act_del_loc:
            self.delete_new_and_locate_old_for_rows([row])
        elif chosen == act_keep_both:
            self.keep_both_for_rows([row])
        elif chosen == act_reveal:
            _reveal_in_explorer(Path(str(entry["path"])))
        elif chosen == act_reveal_old and has_old:
            _reveal_in_explorer(Path(str(entry["existing_path"])))
        elif chosen == act_toggle:
            self._checkboxes[row].setChecked(not self._checkboxes[row].isChecked())

    def replace_old_for_rows(self, rows: list[int] | None = None) -> dict[str, Any]:
        target_rows = self._target_rows() if rows is None else list(rows)
        replaced = 0
        errors: list[str] = []
        for idx in target_rows:
            if not (0 <= idx < len(self._entries)):
                continue
            entry = self._entries[idx]
            existing_raw = str(entry.get("existing_path") or "").strip()
            if not existing_raw:
                errors.append(f"{entry['name']}: original file not found")
                continue
            res = self.service.replace_duplicate_with_new(Path(str(entry["path"])), Path(existing_raw))
            if res.get("ok"):
                replaced += 1
            else:
                errors.append(f"{entry['name']}: {res.get('error') or 'failed'}")
        self.reload()
        self.duplicates_changed.emit()
        if errors:
            QMessageBox.warning(self, "Replace Older Copy", "\n".join(errors))
        return {"replaced": replaced, "errors": errors}

    def delete_new_and_locate_old_for_rows(self, rows: list[int] | None = None) -> dict[str, Any]:
        target_rows = self._target_rows() if rows is None else list(rows)
        deleted = 0
        located_paths: list[str] = []
        errors: list[str] = []
        for idx in target_rows:
            if not (0 <= idx < len(self._entries)):
                continue
            entry = self._entries[idx]
            existing_raw = str(entry.get("existing_path") or "").strip()
            res = self.service.delete_duplicate_and_locate_old(
                Path(str(entry["path"])),
                Path(existing_raw) if existing_raw else Path(""),
            )
            if res.get("ok"):
                deleted += 1
                resolved_old = str(res.get("existing_path") or "")
                if resolved_old and Path(resolved_old).exists():
                    located_paths.append(resolved_old)
            else:
                errors.append(f"{entry['name']}: {res.get('error') or 'failed'}")
        if located_paths:
            _reveal_in_explorer(Path(located_paths[0]))
        self.reload()
        self.duplicates_changed.emit()
        if errors:
            QMessageBox.warning(self, "Delete & Locate Old", "\n".join(errors))
        return {"deleted": deleted, "located_paths": located_paths, "errors": errors}

    def keep_both_for_rows(self, rows: list[int] | None = None) -> dict[str, Any]:
        target_rows = self._target_rows() if rows is None else list(rows)
        kept = 0
        final_paths: list[str] = []
        errors: list[str] = []
        for idx in target_rows:
            if not (0 <= idx < len(self._entries)):
                continue
            entry = self._entries[idx]
            existing_raw = str(entry.get("existing_path") or "").strip()
            res = self.service.keep_both_duplicate(
                Path(str(entry["path"])),
                Path(existing_raw) if existing_raw else Path(""),
            )
            if res.get("ok"):
                kept += 1
                if res.get("final_path"):
                    final_paths.append(str(res["final_path"]))
            else:
                errors.append(f"{entry['name']}: {res.get('error') or 'failed'}")
        self.reload()
        self.duplicates_changed.emit()
        if errors:
            QMessageBox.warning(self, "Keep Both Files", "\n".join(errors))
        return {"kept": kept, "final_paths": final_paths, "errors": errors}

    def _open_duplicates_folder(self) -> None:
        dup_dir = self.service.watch_root / "Duplicates"
        target = dup_dir if dup_dir.exists() else self.service.watch_root
        if sys.platform == "win32" and hasattr(os, "startfile") and target.exists():
            os.startfile(str(target))

    def delete_checked_files(self, *, confirm: bool = True) -> dict[str, Any]:
        paths = self.checked_paths()
        if not paths:
            return {"deleted": [], "skipped_locked": [], "failed": [], "missing": [], "freed_bytes": 0}
        sel_bytes = sum(
            int(self._entries[i]["size_bytes"])
            for i, chk in enumerate(self._checkboxes)
            if i < len(self._entries) and chk.isChecked()
        )
        if confirm:
            ans = QMessageBox.question(
                self,
                "Move Duplicates to Recycle Bin",
                f"Move {len(paths)} duplicate file(s) ({_format_bytes(sel_bytes)}) to the Recycle Bin?\n\n"
                "Your sorted originals stay safe, and you can still recover deleted copies from the Recycle Bin.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            if ans != QMessageBox.StandardButton.Yes:
                return {"deleted": [], "skipped_locked": [], "failed": [], "missing": [], "freed_bytes": 0}

        res = self.service.delete_duplicate_files(paths)
        self.reload()
        self.duplicates_changed.emit()
        if res["skipped_locked"] or res["failed"]:
            why = []
            if res["skipped_locked"]:
                why.append(f"{len(res['skipped_locked'])} file(s) were open in another app.")
            if res["failed"]:
                why.append(not_recycled_sentence(len(res["failed"])))
            QMessageBox.warning(
                self, "Some Files Skipped", f"Deleted {len(res['deleted'])} file(s). {' '.join(why)}"
            )
        return res


def _draft_rule_from_suggestion(sugg: dict[str, Any]) -> Rule:
    """Build an editable draft ``Rule`` from a learned suggestion dictionary."""
    host = str(sugg.get("host") or "")
    ext = str(sugg.get("ext") or "")
    keyword = str(sugg.get("keyword") or "")
    if host:
        rule_name = f"Files from {host}"
    elif keyword:
        rule_name = f"Files with '{keyword}'"
    else:
        rule_name = f"{ext.lstrip('.').upper()} files"
    return Rule(
        id="",
        name=rule_name,
        destination=str(sugg["destination"]),
        keywords=[keyword] if (keyword and not host) else [],
        domains=[host] if host else [],
        extensions=[ext] if (ext and not host and not keyword) else [],
    )


class MainWindow(QMainWindow):
    """Unified, Apple-clean Download Sorter control window."""

    moves_received = Signal(str, list)
    # The uninstaller has started; the app should quit so it can remove the files.
    uninstall_started = Signal()

    def __init__(self, service: SorterService, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.service = service
        self._first_run_prompted = False
        # Background refresh / action bookkeeping (see refresh_all, _run_service_action).
        self._refresh_running = False
        self._refresh_again = False
        self._refresh_callbacks: list[Callable[[], None]] = []
        self._footer_at_refresh: str | None = None
        self._held_count = 0
        self._dup_count = 0
        self._dup_bytes = 0
        self._action_running = False
        self._update_release: dict[str, Any] | None = None
        self._update_downloading = False
        self._preview_toast_mgr = ToastManager(
            on_replace_old=self._on_toast_replace_old,
            on_delete_locate_old=self._on_toast_delete_locate_old,
            on_keep_both=self._on_toast_keep_both,
            on_show_file=_reveal_in_explorer,
            default_duration_ms=int(self.service.config.ribbon_timeout_seconds * 1000),
            parent=self,
        )
        self._confetti = ConfettiOverlayWidget(self)
        self._sorty_toss = SortyTossOverlay(self)
        self._last_toss_label = ""
        # Hidden fun: Sorty's Easter eggs and the opening animation.
        self._sorty_stage = SortyStageOverlay(self)
        self._konami = KonamiWatcher(self)
        self._konami.matched.connect(lambda: self.play_sorty_egg("flip"))
        self._splash: StartupSplash | None = None
        self.setWindowTitle(f"Download Sorter v{__version__}")
        self.resize(1100, 760)
        self.setStyleSheet(STYLESHEET)

        central = QWidget(self)
        self.setCentralWidget(central)
        outer_layout = QVBoxLayout(central)
        outer_layout.setContentsMargins(0, 0, 0, 0)
        outer_layout.setSpacing(0)
        # One slim toolbar across the top: name and status, the three sections, actions.
        outer_layout.addWidget(self._build_header())
        root_layout = QVBoxLayout()
        # Edge to edge, like a Finder window: each screen sets its own inner margins.
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)
        outer_layout.addLayout(root_layout, 1)

        # Results show as a small note over the bottom of the window, with Undo.
        self.banner = AnimatedBanner(central, floating=True)

        self.progress_hud = SortingProgressHUD(self)
        root_layout.addWidget(self.progress_hud)

        self._tab_icon_names = ["folder", "home", "settings"]
        self.tabs = QTabWidget()
        # The one-screen Folders designer is the main view.
        self.folders_tab = FoldersTab(self.service, self, run_service_action=self._run_service_action)
        self.folders_tab.config_committed.connect(self._on_flow_config_committed)
        self.folders_tab.action_requested.connect(self._on_flow_action)
        self.folders_tab.teach_move_requested.connect(self._on_flow_teach_move)
        self.folders_tab.disk_change_requested.connect(self._run_folder_disk_change)
        self.folders_tab.easter_egg.connect(self.play_sorty_egg)
        self.folders_tab.notice.connect(self._on_folders_notice)
        self.folders_tab.tidy_requested.connect(self._on_sort_now)
        self.folders_tab.tidy_plan_requested.connect(self._on_tidy_plan)
        self.folders_tab.refile_requested.connect(self._on_refile)
        self.folders_tab.recycle_requested.connect(lambda paths: self._delete_watch_files(list(paths)))

        self._home_tab = self._build_home_tab()
        self._rules_tab = self._build_rules_tab()
        self._rules_tab.hide()
        self._settings_tab = self._build_settings_tab()

        self.tabs.addTab(self.folders_tab, make_vector_icon("folder", "#F5F5F7", 15), "Folders")
        self.tabs.addTab(self._home_tab, make_vector_icon("home", "#8E8E93", 15), "Activity")
        self.tabs.addTab(self._settings_tab, make_vector_icon("settings", "#8E8E93", 15), "Settings")
        # The toolbar's segmented control switches sections; the tab bar itself is hidden.
        self.tabs.tabBar().hide()
        self.tabs.currentChanged.connect(self._on_tab_changed)
        self._sync_header_for_tab()  # the header is built before the tabs; sync it now too
        root_layout.addWidget(self.tabs, 1)

        # No status line: results show as a note with Undo, and the version is in
        # Settings › Backup and updates. lbl_footer still records the last message
        # for screen readers and tests.
        self.lbl_footer = QLabel("", central)
        self.lbl_footer.setObjectName("MutedText")
        self.lbl_footer.setVisible(False)

        self.moves_received.connect(self._on_background_moves_received)
        self.refresh_all()
        install_global_button_feedback(self, self.lbl_footer)
        # Before a narrow window drops the header buttons' text.
        name_controls_for_screen_readers(self)

    # ------------------------------------------------------------------
    # Single-Row Apple Toolbar
    # ------------------------------------------------------------------
    def _build_header(self) -> AnimatedRibbon:
        bar = AnimatedRibbon(self)
        row = QHBoxLayout(bar)
        row.setContentsMargins(14, 6, 14, 6)
        row.setSpacing(10)

        self.header_mascot = SortyMascotWidget(size=30, parent=bar)
        self.header_mascot.setToolTip("Click Sorty for a tip & cute animation!")
        self.header_mascot.clicked.connect(self._on_sorty_clicked)
        self.header_mascot.easter_egg_triggered.connect(self.trigger_easter_egg)
        self.header_mascot.hidden_eggs = True
        self.header_mascot.secret_found.connect(self.play_sorty_egg)
        row.addWidget(self.header_mascot)

        # Kept for code that still sets them; the bar itself shows none of them.
        # The version lives in Settings › Backup and updates, and the Sorting switch
        # says whether sorting is on.
        self.lbl_version_badge = QLabel(f"v{__version__}", bar)
        self.lbl_version_badge.setObjectName("VersionBadge")
        self.lbl_status_dot = QLabel("●", bar)
        self.lbl_status_badge = _make_badge("WATCHER ACTIVE", "success")
        self.lbl_status_badge.setParent(bar)
        for hidden in (self.lbl_version_badge, self.lbl_status_dot, self.lbl_status_badge):
            hidden.setVisible(False)

        # The watched folder's name, like a Finder window title. Click it to open the
        # folder, watch another one, or reopen the guide.
        self.btn_watch_switcher = QPushButton("Downloads  ▾", bar)
        self.btn_watch_switcher.setObjectName("PlaceButton")
        self.btn_watch_switcher.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_watch_switcher.setAccessibleName("Watched folders")
        self.btn_watch_switcher.setToolTip(
            "Open this folder, keep another folder tidy (like Desktop), or stop watching one"
        )
        self.btn_watch_switcher.clicked.connect(self._open_watch_switcher_menu)
        row.addWidget(self.btn_watch_switcher, 0, Qt.AlignmentFlag.AlignVCenter)

        row.addStretch(1)
        row.addWidget(self._build_section_switcher(bar), 0, Qt.AlignmentFlag.AlignVCenter)
        row.addStretch(1)

        # One switch says whether new downloads are sorted on their own.
        self.lbl_sorting = QLabel("Sorting on", bar)
        self.lbl_sorting.setObjectName("SortingLabel")
        self.switch_sorting = MacToggle(parent=bar)
        self.switch_sorting.setChecked(not self.service.paused)
        self.switch_sorting.setAccessibleName("Sort new downloads automatically")
        self.switch_sorting.setToolTip("Sort new downloads automatically. Turn off to pause.")
        self.switch_sorting.toggled.connect(self._on_sorting_switch)
        row.addWidget(self.lbl_sorting, 0, Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(self.switch_sorting, 0, Qt.AlignmentFlag.AlignVCenter)

        self.btn_file_held = CollapsibleRibbonBtn(
            "Move Held .3MF",
            make_vector_icon("cube", "#FF9F0A", 14),
        )
        self.btn_file_held.setToolTip("Immediately move held .3mf slicer project files into their 3D Printing folders")
        self.btn_file_held.clicked.connect(self._on_file_held_now)
        self.btn_file_held.setVisible(False)  # Folders › Waiting has "File them now"
        row.addWidget(self.btn_file_held)

        # Tidy lives at the bottom of the Folders screen; this copy is never shown.
        self.btn_sort_now = InteractiveRibbonBtn(
            "Tidy",
            make_vector_icon("bolt", "#FFFFFF", 14),
        )
        self.btn_sort_now.setObjectName("PrimaryButton")
        self.btn_sort_now.setToolTip("Sort all settled top-level files in Downloads right now")
        self.btn_sort_now.clicked.connect(self._on_sort_now)
        self.btn_sort_now.setParent(bar)
        self.btn_sort_now.setVisible(False)

        # Undo is the note after each sort, Ctrl+Z, and every change in Activity.
        self._undo_shortcut = QShortcut(QKeySequence.StandardKey.Undo, self)
        self._undo_shortcut.activated.connect(self._on_undo_last)
        self._sync_header_for_tab()
        return bar

    # ------------------------------------------------------------------
    # Tab 1: Home (Onboarding Card + Downloads Preview + Recent Activity)
    # ------------------------------------------------------------------
    def _build_step_card(self, step_title: str, step_body: str) -> QFrame:
        card = QFrame()
        card.setObjectName("stepCard")
        card.setMinimumHeight(86)
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(14, 12, 14, 12)
        card_layout.setSpacing(4)
        lbl_title = QLabel(step_title)
        lbl_title.setStyleSheet("font-weight: 600; color: #F5F5F7; font-size: 13px;")
        lbl_body = QLabel(step_body)
        lbl_body.setWordWrap(True)
        lbl_body.setMinimumHeight(38)
        lbl_body.setObjectName("MutedText")
        card_layout.addWidget(lbl_title)
        card_layout.addWidget(lbl_body)
        return card

    def _build_home_tab(self) -> QWidget:
        """Activity: a plain history of changes, grouped by day, each with Undo.

        The older cards (how it works, last change, Still in Downloads table) are
        still built, because other code keeps them current, but they live in a
        hidden holder: the Folders screen already shows what is still in Downloads,
        and every change here has its own Undo.
        """
        tab = QWidget()
        page = QVBoxLayout(tab)
        page.setContentsMargins(28, 20, 28, 16)
        page.setSpacing(12)
        self._activity_hidden = QWidget(tab)
        self._activity_hidden.hide()
        layout = QVBoxLayout(self._activity_hidden)
        layout.setContentsMargins(0, 0, 0, 0)

        # Collapsible Onboarding Card (hidden completely once walkthrough completes)
        self.instructions_widget = QFrame()
        self.instructions_widget.setObjectName("heroBanner")
        self.instructions_widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        inst_layout = QVBoxLayout(self.instructions_widget)
        inst_layout.setContentsMargins(16, 14, 16, 14)
        inst_layout.setSpacing(12)

        inst_hdr_row = QHBoxLayout()
        inst_hdr_row.setSpacing(10)
        title_stack = QVBoxLayout()
        title_stack.setSpacing(2)
        hero_hdr = QLabel("How Download Sorter Works")
        hero_hdr.setObjectName("CardTitle")
        self.lbl_autosort_explain = QLabel(
            "Automatic Sorting is ON — New downloads are organized automatically."
        )
        self.lbl_autosort_explain.setWordWrap(True)
        self.lbl_autosort_explain.setStyleSheet("color: #30D158; font-weight: 500; font-size: 12px;")
        title_stack.addWidget(hero_hdr)
        title_stack.addWidget(self.lbl_autosort_explain)
        inst_hdr_row.addLayout(title_stack, 1)

        self.btn_home_autosort = InteractiveRibbonBtn(
            "Auto-Sort: ON",
            make_vector_icon("pause", "#30D158", 14),
        )
        self.btn_home_autosort.setToolTip("Pause or resume automatic background sorting of new downloads")
        self.btn_home_autosort.clicked.connect(self._toggle_pause)
        inst_hdr_row.addWidget(self.btn_home_autosort)

        self.btn_hide_instructions = InteractiveRibbonBtn(
            "Dismiss",
            make_vector_icon("check", "#98989D", 14),
        )
        self.btn_hide_instructions.setObjectName("GhostButton")
        self.btn_hide_instructions.setToolTip("Hide instructions")
        self.btn_hide_instructions.clicked.connect(self.complete_walkthrough)
        inst_hdr_row.addWidget(self.btn_hide_instructions)
        inst_layout.addLayout(inst_hdr_row)

        cards_row = QHBoxLayout()
        cards_row.setSpacing(10)
        cards_row.addWidget(
            self._build_step_card(
                "1. Automatic by File Type",
                "New downloads sort cleanly into Documents, Images, Videos, Archives, and more the moment they finish saving.",
            ),
            1,
        )
        cards_row.addWidget(
            self._build_step_card(
                "2. Your Rules Always Win",
                "Teach a folder by filename or website on the Folders screen. Your folders win over sorting by type.",
            ),
            1,
        )
        cards_row.addWidget(
            self._build_step_card(
                "3. Safe & Instant Undo",
                "Active browser downloads and your existing folders are never touched. Every move is logged below with 1-click Undo.",
            ),
            1,
        )
        inst_layout.addLayout(cards_row)
        self.instructions_widget.setVisible(not self.service.config.tutorial_completed)
        layout.addWidget(self.instructions_widget)

        # The last change, with one button to undo it, above everything else.
        self.last_sort_card = QFrame()
        self.last_sort_card.setObjectName("LastSortCard")
        self.last_sort_card.setStyleSheet(
            "QFrame#LastSortCard { background-color: #1C1C1E; border: 1px solid rgba(10, 132, 255, 0.45); "
            "border-radius: 12px; }"
        )
        ls_row = QHBoxLayout(self.last_sort_card)
        ls_row.setContentsMargins(18, 14, 16, 14)
        ls_row.setSpacing(14)
        ls_col = QVBoxLayout()
        ls_col.setSpacing(2)
        ls_eyebrow = QLabel("Last change")
        ls_eyebrow.setStyleSheet("color: #8E8E93; font-size: 12px; font-weight: 600; background: transparent;")
        self.lbl_last_sort = QLabel("")
        self.lbl_last_sort.setStyleSheet("color: #F5F5F7; font-size: 16px; font-weight: 600; background: transparent;")
        self.lbl_last_sort.setWordWrap(True)
        self.lbl_last_sort_sub = QLabel("")
        self.lbl_last_sort_sub.setObjectName("MutedText")
        ls_col.addWidget(ls_eyebrow)
        ls_col.addWidget(self.lbl_last_sort)
        ls_col.addWidget(self.lbl_last_sort_sub)
        ls_row.addLayout(ls_col, 1)
        self.btn_undo_last_sort = QPushButton("Undo")
        self.btn_undo_last_sort.setToolTip("Put back exactly what this change moved")
        self.btn_undo_last_sort.setAccessibleName("Undo the last change")
        self.btn_undo_last_sort.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_undo_last_sort.clicked.connect(self._undo_newest_change)
        ls_row.addWidget(self.btn_undo_last_sort, 0, Qt.AlignmentFlag.AlignVCenter)
        self.last_sort_card.hide()
        layout.addWidget(self.last_sort_card)
        self._newest_change: Any = None

        # Card A: Downloads Folder Preview
        self.lbl_sim_summary = QLabel("Scanning Downloads...")
        self.lbl_sim_summary.setObjectName("MutedText")
        self.btn_delete_selected = InteractiveRibbonBtn(
            "Delete",
            make_vector_icon("delete", "#FFFFFF", 14),
        )
        self.btn_delete_selected.setObjectName("DangerButton")
        self.btn_delete_selected.setToolTip("Move selected files from Downloads to Recycle Bin (Del)")
        self.btn_delete_selected.setVisible(False)
        self.btn_delete_selected.clicked.connect(lambda: self._delete_selected_sim_files(confirm=True))

        self.btn_duplicates = InteractiveRibbonBtn(
            "Duplicates",
            make_vector_icon("duplicates", "#FF9F0A", 14),
        )
        self.btn_duplicates.setToolTip("Inspect and delete quarantined duplicate files inside Duplicates/")
        self.btn_duplicates.clicked.connect(self._open_duplicates_dialog)

        self.btn_refresh_preview = InteractiveRibbonBtn(
            "Refresh",
            make_vector_icon("refresh", "#F5F5F7", 14),
        )
        self.btn_refresh_preview.setToolTip("Refresh Preview")
        self.btn_refresh_preview.clicked.connect(self._on_refresh_preview_clicked)
        self.btn_sort_tiers = InteractiveRibbonBtn(
            "Tidy Files Inside Folders",
            make_vector_icon("layers", "#F5F5F7", 14),
        )
        self.btn_sort_tiers.setToolTip(
            "Move files already inside your folders into the more specific folder each one belongs in"
        )
        self.btn_sort_tiers.clicked.connect(self._on_sort_tiers_now)

        self.btn_detox = CollapsibleRibbonBtn(
            "Old Files",
            make_vector_icon("trash", "#8E8E93", 14),
        )
        self.btn_detox.setToolTip("Review old installers (>30 days) and empty folders inside Downloads")
        self.btn_detox.set_collapsed(True)
        self.btn_detox.clicked.connect(self._open_detox_dialog)

        # One search box: the Folders search also finds where a sorted file went.
        QShortcut(QKeySequence("Ctrl+Shift+Space"), self, activated=self._open_quick_search)

        preview_actions = QWidget()
        preview_actions_row = QHBoxLayout(preview_actions)
        preview_actions_row.setContentsMargins(0, 0, 0, 0)
        preview_actions_row.setSpacing(6)
        preview_actions_row.addWidget(self.btn_delete_selected)
        preview_actions_row.addWidget(self.btn_duplicates)
        preview_actions_row.addWidget(self.btn_sort_tiers)
        preview_actions_row.addWidget(self.btn_refresh_preview)
        sim_card, sim_layout = _make_surface_card(
            "Still in Downloads",
            right_widget=preview_actions,
        )
        self.lbl_sim_summary.setVisible(True)
        sim_layout.addWidget(self.lbl_sim_summary)

        self.tbl_sim = QTableWidget(0, 4)
        self.tbl_sim.setHorizontalHeaderLabels(
            ["File in Downloads", "Action", "Destination Folder", "Why"]
        )
        _style_table(self.tbl_sim)
        self.tbl_sim.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_sim.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tbl_sim.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tbl_sim.customContextMenuRequested.connect(self._show_sim_context_menu)
        self.tbl_sim.doubleClicked.connect(self._on_sim_trace_row)
        self.tbl_sim.selectionModel().selectionChanged.connect(self._on_sim_selection_changed)
        self._sim_delete_shortcut = QShortcut(QKeySequence.StandardKey.Delete, self.tbl_sim)
        self._sim_delete_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._sim_delete_shortcut.activated.connect(lambda: self._delete_selected_sim_files(confirm=True))
        s_hdr = self.tbl_sim.horizontalHeader()
        s_hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        s_hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        s_hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        s_hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.tbl_sim.setColumnWidth(0, scaled_px(240))
        self.tbl_sim.setColumnWidth(1, scaled_px(148))
        sim_layout.addWidget(self.tbl_sim, 1)

        # Card B: Recent Activity
        self.lbl_activity_empty = QLabel(
            "No moves yet. Each file Download Sorter moves shows here, with Undo next to it."
        )
        self.lbl_activity_empty.setObjectName("MutedText")
        act_right = QWidget()
        act_right_row = QHBoxLayout(act_right)
        act_right_row.setContentsMargins(0, 0, 0, 0)
        act_right_row.setSpacing(6)
        act_right_row.addWidget(self.lbl_activity_empty)
        act_right_row.addWidget(self.btn_detox)
        act_card, act_layout = _make_surface_card(
            "Recent changes",
            right_widget=act_right,
        )

        self.tbl_activity = QTableWidget(0, 5)
        self.tbl_activity.setHorizontalHeaderLabels(["When", "File", "Moved Into Folder", "Why It Moved", "Fix"])
        self.tbl_activity.setToolTip("Double-click a move to see why it went there")
        self.tbl_activity.doubleClicked.connect(self._on_activity_trace_row)
        _style_table(self.tbl_activity)
        header = self.tbl_activity.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_activity.setColumnWidth(1, scaled_px(220))
        # Recent changes (one row per change, with an Undo preview) or every file moved.
        from download_sorter.ui.recent_changes import RecentChangesPanel

        view_row = QHBoxLayout()
        view_row.setSpacing(6)
        self.btn_view_changes = QPushButton("By change")
        self.btn_view_changes.setToolTip("One line per change, with what Undo puts back")
        self.btn_view_files = QPushButton("Every file")
        self.btn_view_files.setToolTip("Every file that moved, newest first")
        for b in (self.btn_view_changes, self.btn_view_files):
            b.setCheckable(True)
            b.setObjectName("GhostButton")
            view_row.addWidget(b)
        view_row.addStretch(1)
        act_layout.addLayout(view_row)
        self.activity_stack = QStackedWidget()
        self.recent_changes = RecentChangesPanel()
        self.recent_changes.undo_requested.connect(self._on_undo_change)
        self.activity_stack.addWidget(self.recent_changes)
        self.activity_stack.addWidget(self.tbl_activity)
        act_layout.addWidget(self.activity_stack, 1)

        def _view(i: int) -> None:
            self.activity_stack.setCurrentIndex(i)
            self.btn_view_changes.setChecked(i == 0)
            self.btn_view_files.setChecked(i == 1)

        self.btn_view_changes.clicked.connect(lambda: _view(0))
        self.btn_view_files.clicked.connect(lambda: _view(1))
        _view(0)
        layout.addWidget(act_card, 3)
        layout.addWidget(sim_card, 2)

        # What shows: a title, the two views, one More menu, and the history.
        head = QHBoxLayout()
        head.setSpacing(8)
        title = QLabel("Activity")
        title.setObjectName("PageTitle")
        head.addWidget(title)
        head.addStretch(1)
        views = QFrame(tab)
        views.setObjectName("SegControl")
        views_row = QHBoxLayout(views)
        views_row.setContentsMargins(3, 3, 3, 3)
        views_row.setSpacing(2)
        for b in (self.btn_view_changes, self.btn_view_files):
            b.setParent(views)
            b.setObjectName("SegButton")
            views_row.addWidget(b)
            _fit_bold_text(b)
        head.addWidget(views)
        self.btn_activity_more = QPushButton("More  ▾")
        self.btn_activity_more.setObjectName("GhostButton")
        self.btn_activity_more.setToolTip("Old Files, search, duplicates and tidying files inside folders")
        self.btn_activity_more.setAccessibleName("More activity tools")
        self.btn_activity_more.clicked.connect(self._open_activity_more_menu)
        head.addWidget(self.btn_activity_more)
        page.addLayout(head)
        self.activity_stack.setParent(tab)
        page.addWidget(self.activity_stack, 1)
        return tab

    def _open_activity_more_menu(self) -> None:
        menu = QMenu(self.btn_activity_more)
        menu.addAction("Find a sorted file…").triggered.connect(self._open_quick_search)
        menu.addAction("Old Files…").triggered.connect(self._open_detox_dialog)
        menu.addAction("Duplicates…").triggered.connect(self._open_duplicates_dialog)
        menu.addAction("Tidy files inside folders").triggered.connect(self._on_sort_tiers_now)
        menu.exec(self.btn_activity_more.mapToGlobal(self.btn_activity_more.rect().bottomLeft()))

    # ------------------------------------------------------------------
    # Tab 2: Custom Rules & Quick File Tester
    # ------------------------------------------------------------------
    def _build_rules_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(14)

        packs_wrap = QWidget()
        packs_row = QHBoxLayout(packs_wrap)
        packs_row.setContentsMargins(0, 0, 0, 0)
        packs_row.setSpacing(6)
        self.btn_rule_packs = InteractiveRibbonBtn("+ Rule Pack")
        self.btn_rule_packs.setToolTip("Add a ready-made set of rules for School, Bills & receipts, Travel and more")
        self.menu_rule_packs = QMenu(self.btn_rule_packs)
        for tpl_key, (label, description) in STARTER_PACK_LABELS.items():
            action = self.menu_rule_packs.addAction(f"{label} — {description}".replace("&", "&&"))
            action.setData(tpl_key)
            action.triggered.connect(lambda _=False, k=tpl_key: self._apply_template(k))
        self.btn_rule_packs.clicked.connect(
            lambda: self.menu_rule_packs.exec(
                self.btn_rule_packs.mapToGlobal(self.btn_rule_packs.rect().bottomLeft())
            )
        )
        packs_row.addWidget(self.btn_rule_packs)
        btn_import = InteractiveRibbonBtn("Carry Over v2.8 / Setup...")
        btn_import.setObjectName("GhostButton")
        btn_import.setToolTip("Import rules, overrides, or folder layouts from Download Sorter v2.8 or an exported v3 JSON file")
        btn_import.clicked.connect(self.open_carry_over_dialog)
        packs_row.addWidget(btn_import)

        rules_card, rules_layout = _make_surface_card(
            "Rules",
            "Checked top-to-bottom — first match wins. Standard file types sort automatically.",
            right_widget=packs_wrap,
        )

        toolbar = QHBoxLayout()
        toolbar.setSpacing(6)
        btn_new = InteractiveRibbonBtn("New Rule", make_vector_icon("plus", "#FFFFFF", 14))
        btn_new.setObjectName("PrimaryButton")
        btn_new.setToolTip("Create a new custom sorting rule")
        btn_new.clicked.connect(self._add_rule)
        toolbar.addWidget(btn_new)
        _rule_tips = {
            "Edit": "Edit the selected sorting rule",
            "Delete": "Delete the selected sorting rule",
            "Move Up": "Increase priority (move selected rule higher)",
            "Move Down": "Decrease priority (move selected rule lower)",
            "Smart Order": "Order rules from most specific (domain/content/keywords) to broadest",
        }
        for label, icon_name, cb in (
            ("Edit", "edit", self._edit_rule),
            ("Delete", "delete", self._delete_rule),
            ("Move Up", "up", lambda: self._move_rule(-1)),
            ("Move Down", "down", lambda: self._move_rule(1)),
            ("Smart Order", "bolt", self._sort_rules_by_specificity),
        ):
            btn = InteractiveRibbonBtn(label, make_vector_icon(icon_name, "#F5F5F7", 14))
            btn.setToolTip(_rule_tips[label])
            btn.clicked.connect(cb)
            toolbar.addWidget(btn)
        toolbar.addStretch(1)
        # In a short window the suggestion bar below folds into this button, so the
        # tab keeps fitting 900 x 560; it offers the same two choices from a menu.
        self.btn_rule_suggestion_compact = InteractiveRibbonBtn("Suggestion", make_vector_icon("sparkle", "#64D2FF", 14))
        self.btn_rule_suggestion_compact.setToolTip("Review a suggested rule learned from your manual file moves")
        self.btn_rule_suggestion_compact.clicked.connect(self._show_rule_suggestion_menu)
        self.btn_rule_suggestion_compact.setVisible(False)
        toolbar.addWidget(self.btn_rule_suggestion_compact)
        rules_layout.addLayout(toolbar)

        # Learned suggestion: shown when the same kind of file has been moved into the
        # same folder by hand a few times (see learning.py). Hidden when there is none.
        self._current_suggestion: dict[str, Any] | None = None
        self._rule_suggestions: list[dict[str, Any]] = []
        self.frm_rule_suggestion = QFrame()
        self.frm_rule_suggestion.setObjectName("RuleSuggestion")
        self.frm_rule_suggestion.setStyleSheet(
            "#RuleSuggestion { background: rgba(10, 132, 255, 0.10);"
            " border: 1px solid rgba(10, 132, 255, 0.35); border-radius: 8px; }"
        )
        sugg_row = QHBoxLayout(self.frm_rule_suggestion)
        sugg_row.setContentsMargins(12, 6, 8, 6)
        sugg_row.setSpacing(8)
        self.lbl_rule_suggestion = ElidedLabel("")
        self.lbl_rule_suggestion.setStyleSheet("color: #F5F5F7; background: transparent; border: none;")
        sugg_row.addWidget(self.lbl_rule_suggestion, 1)
        self.btn_accept_suggestion = InteractiveRibbonBtn("Make a Rule...", make_vector_icon("plus", "#FFFFFF", 14))
        self.btn_accept_suggestion.setObjectName("PrimaryButton")
        self.btn_accept_suggestion.setToolTip("Open a new rule filled in from what you did; check it, then save")
        self.btn_accept_suggestion.clicked.connect(self._accept_rule_suggestion)
        sugg_row.addWidget(self.btn_accept_suggestion)
        self.btn_dismiss_suggestion = InteractiveRibbonBtn("Not Now")
        self.btn_dismiss_suggestion.setToolTip("Don't suggest this rule again")
        self.btn_dismiss_suggestion.clicked.connect(self._dismiss_rule_suggestion)
        sugg_row.addWidget(self.btn_dismiss_suggestion)
        self.frm_rule_suggestion.setVisible(False)
        rules_layout.addWidget(self.frm_rule_suggestion)

        self.tbl_rules = QTableWidget(0, 6)
        self.tbl_rules.setHorizontalHeaderLabels(
            ["Active", "Rule Name", "Moves Into Folder", "Matches Words in Filename", "Matches Website", "File Types"]
        )
        _style_table(self.tbl_rules)
        self.tbl_rules.doubleClicked.connect(self._edit_rule)
        r_hdr = self.tbl_rules.horizontalHeader()
        r_hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        r_hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        r_hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        r_hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        r_hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Interactive)
        r_hdr.setSectionResizeMode(5, QHeaderView.ResizeMode.Interactive)
        self.tbl_rules.setColumnWidth(1, scaled_px(180))
        self.tbl_rules.setColumnWidth(2, scaled_px(175))
        self.tbl_rules.setColumnWidth(4, scaled_px(140))
        self.tbl_rules.setColumnWidth(5, scaled_px(120))
        rules_layout.addWidget(self.tbl_rules, 1)
        layout.addWidget(rules_card, 1)

        # The answer goes on its own line under the boxes, shortened to fit, so a long
        # reason never makes the window wider.
        self.lbl_test_result = ElidedLabel("Type a filename below to see which folder it moves into.")
        self.lbl_test_result.setStyleSheet("font-weight: 600; color: #64D2FF;")
        tester_card, tester_layout = _make_surface_card("Test a Filename")
        inputs = QHBoxLayout()
        inputs.setSpacing(8)
        self.edit_test_name = QLineEdit()
        self.edit_test_name.setPlaceholderText("Type any filename to test (e.g. Resume_2026.pdf or Benchy.3mf)")
        self.edit_test_url = QLineEdit()
        self.edit_test_url.setPlaceholderText("Optional website it came from (e.g. canvas.edu or makerworld.com)")
        self.edit_test_name.textChanged.connect(self._update_live_tester)
        self.edit_test_url.textChanged.connect(self._update_live_tester)
        inputs.addWidget(self.edit_test_name, 2)
        inputs.addWidget(self.edit_test_url, 2)
        tester_layout.addLayout(inputs)
        tester_layout.addWidget(self.lbl_test_result)

        self.list_test_trace = QListWidget()
        self.list_test_trace.setMaximumHeight(72)
        tester_layout.addWidget(self.list_test_trace)
        layout.addWidget(tester_card)
        return tab

    # ------------------------------------------------------------------
    # Tab 3: Settings (Apple Preferences Card)
    # ------------------------------------------------------------------
    def _build_settings_tab(self) -> QWidget:
        from PySide6.QtWidgets import QStackedWidget

        from download_sorter.ui.motion import make_icon_tile
        from download_sorter.ui.settings_widgets import (
            DependentSubGroup,
            MacToggle,
            SettingCard,
            SettingRow,
        )

        container = QWidget()
        container.setObjectName("PreferencesRoot")
        root_h = QHBoxLayout(container)
        root_h.setContentsMargins(12, 12, 12, 12)
        root_h.setSpacing(14)

        # ------------------------------------------------------------------
        # Sidebar: search box, one row per section, and a quiet "saved" note.
        # Every change saves by itself, so there is no Save button.
        # ------------------------------------------------------------------
        sidebar = QFrame()
        sidebar.setObjectName("SurfaceCard")
        sidebar.setFixedWidth(scaled_px(212))
        sb_layout = QVBoxLayout(sidebar)
        sb_layout.setContentsMargins(8, 10, 8, 10)
        sb_layout.setSpacing(3)

        self.edit_settings_search = QLineEdit()
        self.edit_settings_search.setPlaceholderText("Search settings")
        self.edit_settings_search.setAccessibleName("Search settings")
        self.edit_settings_search.setToolTip("Type a word, like zip, alert or Windows, to find a setting")
        self.edit_settings_search.setClearButtonEnabled(True)
        self.edit_settings_search.addAction(
            make_vector_icon("search", "#8E8E93", 14), QLineEdit.ActionPosition.LeadingPosition
        )
        from PySide6.QtWidgets import QToolButton

        for tool_btn in self.edit_settings_search.findChildren(QToolButton):
            action = tool_btn.defaultAction()
            is_clear = action is not None and action.objectName() == "_q_qlineeditclearaction"
            tool_btn.setAccessibleName("Clear search" if is_clear else "Search")
            tool_btn.setToolTip("Clear search" if is_clear else "Search settings")
        self.edit_settings_search.textChanged.connect(self._on_settings_search)
        sb_layout.addWidget(self.edit_settings_search)
        sb_layout.addSpacing(6)

        # "custom" (Customization) stays hidden until the first Easter egg is found.
        self._prefs_nav_keys = ("general", "sorting", "rules", "special", "alerts", "chrome", "claude", "backup")
        nav_items = [
            ("general", "General", "settings", "#8E8E93"),
            ("sorting", "Sorting", "folder", "#0A84FF"),
            ("rules", "Rules and projects", "rules", "#AF52DE"),
            ("special", "ZIP and 3D files", "archive", "#C76A00"),
            ("alerts", "Alerts and shortcuts", "bell", "#E0352B"),
            ("chrome", "Chrome", "globe", "#1F9D45"),
            ("claude", "Claude connection", "bolt", "#C15F3C"),
            ("backup", "Backup and updates", "refresh", "#3A7BD5"),
            ("custom", "Customization", "star", "#FF375F"),
        ]
        self._prefs_titles = {key: label for key, label, _i, _c in nav_items}
        self._prefs_nav_buttons: dict[str, QPushButton] = {}
        self._prefs_stack = QStackedWidget()
        self._prefs_scrolls: dict[str, QScrollArea] = {}

        def _make_scroll_page(title: str, subtitle: str) -> tuple[QScrollArea, QVBoxLayout]:
            sc = QScrollArea()
            sc.setObjectName("SettingsScroll")
            sc.setWidgetResizable(True)
            sc.setFrameShape(QFrame.Shape.NoFrame)
            sc.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            sc.setStyleSheet(
                "QScrollArea#SettingsScroll, QScrollArea#SettingsScroll > QWidget > QWidget { background: transparent; }"
                "QScrollBar:vertical { background: transparent; width: 5px; margin: 4px 0; }"
                "QScrollBar::handle:vertical { background: rgba(255, 255, 255, 0.12); border-radius: 2px; min-height: 24px; }"
                "QScrollBar::handle:vertical:hover { background: rgba(255, 255, 255, 0.28); }"
                "QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical, QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: none; height: 0px; }"
            )
            vp = QWidget()
            vp.setObjectName("SettingsViewport")
            outer = QHBoxLayout(vp)
            outer.setContentsMargins(6, 4, 10, 16)
            col = QWidget()
            col.setMaximumWidth(720)
            vl = QVBoxLayout(col)
            vl.setContentsMargins(0, 0, 0, 0)
            vl.setSpacing(16)

            hdr = QVBoxLayout()
            hdr.setSpacing(3)
            t_lbl = QLabel(title)
            t_lbl.setObjectName("SettingsPageTitle")
            t_lbl.setStyleSheet("color: #F5F5F7; font-size: 20px; font-weight: 700;")
            s_lbl = QLabel(subtitle)
            s_lbl.setObjectName("MutedText")
            s_lbl.setWordWrap(True)
            s_lbl.setVisible(bool(subtitle))
            hdr.addWidget(t_lbl)
            hdr.addWidget(s_lbl)
            vl.addLayout(hdr)

            outer.addWidget(col, 1)
            outer.addStretch(0)
            sc.setWidget(vp)
            return sc, vl

        # ==================================================================
        # General: the main switch, which folders, and Windows start-up
        # ==================================================================
        page_general, lay_gen = _make_scroll_page("General", "Which folders get sorted, and how the app starts.")

        card_main = SettingCard("Automatic sorting")
        self.chk_auto_sort = MacToggle()
        row_auto = SettingRow(
            "Sort new downloads automatically",
            "New files are filed as soon as they finish downloading. Turn off to pause.",
            controls=self.chk_auto_sort,
            search_words="pause watch on off",
        )
        row_auto.lbl_title.setStyleSheet("font-size: 14px; font-weight: 600; color: #F5F5F7; background: transparent;")
        card_main.add_row(row_auto)
        lay_gen.addWidget(card_main)

        card_folders = SettingCard("Folders to keep tidy")
        self.edit_watch_folder = QLineEdit()
        self.edit_watch_folder.setMinimumWidth(180)
        self.edit_watch_folder.editingFinished.connect(self._autosave_settings)
        btn_browse = InteractiveRibbonBtn("Change...")
        btn_browse.setToolTip("Choose which folder Download Sorter keeps tidy")
        btn_browse.clicked.connect(self._browse_watch_folder)
        card_folders.add_row(
            SettingRow(
                "Main folder",
                "Usually your Downloads folder.",
                controls=[self.edit_watch_folder, btn_browse],
                search_words="downloads watch folder organize",
            )
        )

        self.list_extra_folders = QListWidget()
        self.list_extra_folders.setMinimumWidth(180)
        self.list_extra_folders.setFixedHeight(scaled_px(64))
        self.list_extra_folders.setStyleSheet(
            "QListWidget { background-color: #141416; border: 1px solid #2C2C2E; border-radius: 8px;"
            " padding: 2px 4px; font-size: 12px; }"
            "QListWidget::item:selected { background-color: #0A84FF; color: #FFFFFF; border-radius: 4px; }"
        )
        btn_add_extra = InteractiveRibbonBtn("Add...")
        btn_add_extra.setToolTip("Choose another folder to keep tidy, like your Desktop or Screenshots")
        btn_add_extra.clicked.connect(self._browse_extra_folder)
        btn_remove_extra = InteractiveRibbonBtn("Remove")
        btn_remove_extra.setToolTip("Stop tidying the selected folder (files already sorted stay where they are)")
        btn_remove_extra.clicked.connect(self._remove_extra_folder_and_save)
        card_folders.add_row(
            SettingRow(
                "Also keep these folders tidy",
                "The same folders and rules, used on places like Desktop or Screenshots.",
                controls=[self.list_extra_folders, btn_add_extra, btn_remove_extra],
                search_words="extra desktop screenshots watch more folders",
            )
        )
        lay_gen.addWidget(card_folders)

        card_look = SettingCard("Look")
        self.combo_appearance = QComboBox()
        self.combo_appearance.addItem("Match Windows", "system")
        self.combo_appearance.addItem("Light", "light")
        self.combo_appearance.addItem("Dark", "dark")
        self.combo_appearance.setAccessibleName("Appearance")
        self.combo_appearance.activated.connect(lambda _i: self._on_appearance_changed())
        card_look.add_row(
            SettingRow(
                "Appearance",
                "Light or dark. Match Windows follows the colour mode in Windows Settings.",
                controls=self.combo_appearance,
                search_words="light dark theme mode colour color appearance",
            )
        )
        lay_gen.addWidget(card_look)

        card_win = SettingCard("With Windows")
        self.chk_startup = MacToggle()
        card_win.add_row(
            SettingRow(
                "Start when I sign in to Windows",
                "Opens quietly in the tray, next to the clock.",
                controls=self.chk_startup,
                search_words="startup boot launch tray",
            )
        )
        self.chk_startup_animation = MacToggle()
        card_win.add_row(
            SettingRow(
                "Play Sorty's hello when the app opens",
                "A short hello of about four seconds. Click or press any key to skip it.",
                controls=self.chk_startup_animation,
                search_words="opening animation splash intro",
            )
        )
        self.chk_context_menu = MacToggle()
        card_win.add_row(
            SettingRow(
                "Add “Sort with Download Sorter” to the right-click menu",
                "Shows when you right-click a folder in File Explorer.",
                controls=self.chk_context_menu,
                search_words="context menu explorer right click",
            )
        )
        lay_gen.addWidget(card_win)
        lay_gen.addStretch(1)

        # ==================================================================
        # Sorting: where files go and when they move
        # ==================================================================
        page_sorting, lay_sort = _make_scroll_page("Sorting", "How files are filed, and when they move.")

        card_where = SettingCard("Where files go")
        self.chk_type_subfolders = MacToggle()
        card_where.add_row(
            SettingRow(
                "Make a folder for each file type",
                "For example Documents › PDF and Images › PNG.",
                controls=self.chk_type_subfolders,
                search_words="type subfolders extension",
            )
        )
        self.combo_fallback = QComboBox()
        self.combo_fallback.addItem("Put them in Other", "other")
        self.combo_fallback.addItem("Leave them in Downloads", "leave")
        self.combo_fallback.activated.connect(lambda _i: self._autosave_settings())
        card_where.add_row(
            SettingRow(
                "Files the app doesn't recognize",
                "What happens when no folder or rule fits a file.",
                controls=self.combo_fallback,
                search_words="unknown unrecognized other fallback",
            )
        )
        lay_sort.addWidget(card_where)

        card_when = SettingCard("When files move")
        self.spin_settle = QDoubleSpinBox()
        self.spin_settle.setRange(0.0, 60.0)
        self.spin_settle.setDecimals(1)
        self.spin_settle.setSingleStep(0.5)
        self.spin_settle.setSuffix(" s")
        card_when.add_row(
            SettingRow(
                "Wait after a download finishes",
                "Gives your browser time to let go of the file.",
                controls=self.spin_settle,
                search_words="delay safety seconds settle",
            )
        )
        self.chk_auto_align_existing = MacToggle()
        card_when.add_row(
            SettingRow(
                "Tidy loose files when I change my folders",
                "Files already in Downloads move into a new or changed folder.",
                controls=self.chk_auto_align_existing,
                search_words="existing loose tidy",
            )
        )
        self.chk_sort_subfolders = MacToggle()
        self.chk_sort_subfolders.setAccessibleName("Sort new files in folders inside Downloads")
        card_when.add_row(
            SettingRow(
                "Fix new files saved into the wrong folder",
                "When an app saves into a folder inside Downloads. Files you move yourself are left alone.",
                controls=self.chk_sort_subfolders,
                search_words="subfolders inside downloads",
            )
        )
        lay_sort.addWidget(card_when)

        from download_sorter.ui.folders.places import InboxDaysSpin

        card_inbox = SettingCard("Downloads as an inbox")
        self.chk_inbox = MacToggle()
        self.chk_inbox.setAccessibleName("Treat Downloads as an inbox")
        self.spin_inbox_days = InboxDaysSpin()
        card_inbox.add_row(
            SettingRow(
                "Treat Downloads as an inbox",
                "Files with a place outside Downloads that is set to “after a while” are offered a move there "
                "once they have been in Downloads for a while. Nothing moves until you say so.",
                controls=self.chk_inbox,
                search_words="inbox move on other places outside downloads onedrive drive",
            )
        )
        inbox_sub = DependentSubGroup(self.chk_inbox, collapse_when_off=True)
        inbox_sub.add_row(
            SettingRow(
                "Days in Downloads first",
                "How long a file stays before it is offered a move.",
                controls=self.spin_inbox_days,
                compact=True,
                search_words="inbox 30 days",
            )
        )
        card_inbox.add_row(inbox_sub, with_divider=False)
        lay_sort.addWidget(card_inbox)
        lay_sort.addStretch(1)

        # ==================================================================
        # Rules and projects
        # ==================================================================
        page_rules, lay_rules = _make_scroll_page(
            "Rules and projects",
            "Projects are checked first, then your rules, then the file type.",
        )
        from download_sorter.ui.rules_page import RulesPage

        self.rules_page = RulesPage(
            lambda: self.service.config,
            lambda cfg, msg: self.folders_tab.commit(cfg, msg),
            folders=lambda: self.folders_tab.move_targets(),
            loose_names=lambda: [c.filename for c in getattr(self.folders_tab, "_loose", [])],
            open_editor=lambda rid: self._on_flow_action("open_full_rule_editor", rid),
        )
        lay_rules.addWidget(self.rules_page)
        lay_rules.addStretch(1)

        # ==================================================================
        # ZIP and 3D files (all optional)
        # ==================================================================
        page_special, lay_special = _make_scroll_page(
            "ZIP and 3D files",
            "Extra care for archives and 3D print files. Each one is off until you turn it on.",
        )
        card_archives = SettingCard("ZIP files")
        self.chk_zip_peek = MacToggle()
        card_archives.add_row(
            SettingRow(
                "Sort a ZIP by what's inside",
                "A ZIP full of STL files goes with your 3D models. It is only looked into, never unpacked.",
                controls=self.chk_zip_peek,
                search_words="zip archive peek inside",
            )
        )
        self.chk_auto_unzip_all = MacToggle()
        card_archives.add_row(
            SettingRow(
                "Unzip automatically",
                "Unpacks each sorted ZIP into a folder named after it.",
                controls=self.chk_auto_unzip_all,
                search_words="zip extract archive unpack",
            )
        )
        zip_sub = DependentSubGroup(self.chk_auto_unzip_all, collapse_when_off=True)
        self.chk_zip_keep_original = MacToggle()
        self.chk_zip_keep_original.setToolTip(
            "Safety guard streams archives in 64 KB chunks, caps expansion at 500 MB / 100:1 ratio, and blocks symlinks & path traversal."
        )
        zip_sub.add_row(
            SettingRow(
                "Keep the original ZIP",
                "When off, it moves to Archives › _Extracted.",
                controls=self.chk_zip_keep_original,
                compact=True,
                search_words="zip original keep",
            )
        )
        card_archives.add_row(zip_sub, with_divider=False)
        lay_special.addWidget(card_archives)

        card_holds = SettingCard("3D print files")
        self.chk_hold_3mf = MacToggle()
        card_holds.add_row(
            SettingRow(
                "Keep new .3MF files in Downloads for a while",
                "Handy while you slice them. They are filed when the time is up.",
                controls=self.chk_hold_3mf,
                search_words="3mf 3d print hold slice slicer",
            )
        )
        hold_sub = DependentSubGroup(self.chk_hold_3mf, collapse_when_off=True)
        self.spin_hold_days = QSpinBox()
        self.spin_hold_days.setRange(1, 60)
        self.spin_hold_days.setSuffix(" days")
        hold_sub.add_row(
            SettingRow(
                "Keep .3MF files for",
                "Days before new .3MF files are filed.",
                controls=self.spin_hold_days,
                compact=True,
                search_words="3mf days hold",
            )
        )
        card_holds.add_row(hold_sub, with_divider=False)
        lay_special.addWidget(card_holds)
        lay_special.addStretch(1)

        # ==================================================================
        # Alerts and shortcuts
        # ==================================================================
        page_alerts, lay_alerts = _make_scroll_page(
            "Alerts and shortcuts",
            "What you see after a file is sorted, and how to find it again fast.",
        )
        card_hud = SettingCard("After a file is sorted")
        self.chk_notifications = MacToggle()
        card_hud.add_row(
            SettingRow(
                "Show an alert with Undo",
                "A small card in the top-right corner of the screen.",
                controls=self.chk_notifications,
                search_words="notification toast undo popup",
            )
        )
        notif_sub = DependentSubGroup(self.chk_notifications, collapse_when_off=True)
        self.spin_ribbon_timeout = QDoubleSpinBox()
        self.spin_ribbon_timeout.setRange(1.0, 30.0)
        self.spin_ribbon_timeout.setDecimals(0)
        self.spin_ribbon_timeout.setSingleStep(1.0)
        self.spin_ribbon_timeout.setSuffix(" s")
        self.spin_ribbon_timeout.setFixedWidth(80)
        self.btn_preview_ribbon = InteractiveRibbonBtn("Show a Sample")
        self.btn_preview_ribbon.setToolTip("Display a sample alert in the top-right corner")
        self.btn_preview_ribbon.clicked.connect(self._on_preview_ribbon)
        self.btn_close_ribbons = InteractiveRibbonBtn("Close alerts")
        self.btn_close_ribbons.setObjectName("GhostButton")
        self.btn_close_ribbons.setToolTip("Close every alert that is showing now")
        self.btn_close_ribbons.clicked.connect(self._on_close_all_ribbons)
        notif_sub.add_row(
            SettingRow(
                "Hide the alert after",
                "Seconds before an alert fades away.",
                controls=[self.spin_ribbon_timeout, self.btn_preview_ribbon, self.btn_close_ribbons],
                compact=True,
                search_words="alert seconds timeout preview sample",
            )
        )
        card_hud.add_row(notif_sub, with_divider=False)
        lay_alerts.addWidget(card_hud)

        card_qs = SettingCard("Recent files in Open and Upload windows")
        self.chk_quick_switcher = MacToggle()
        card_qs.add_row(
            SettingRow(
                "Offer files I just downloaded",
                "When a website or app asks you to pick a file, the ones just sorted are one click away.",
                controls=self.chk_quick_switcher,
                search_words="quick switcher recent open upload dialog",
            )
        )
        qs_sub = DependentSubGroup(self.chk_quick_switcher, collapse_when_off=True)
        self.edit_qs_hotkey = QLineEdit()
        self.edit_qs_hotkey.setFixedWidth(90)
        self.edit_qs_hotkey.editingFinished.connect(self._autosave_settings)
        qs_sub.add_row(
            SettingRow(
                "Keyboard shortcut",
                "Ctrl or Alt plus a letter, number or F-key, like Ctrl+G.",
                controls=self.edit_qs_hotkey,
                compact=True,
                search_words="hotkey shortcut keyboard",
            )
        )
        self.spin_qs_timeout = QDoubleSpinBox()
        self.spin_qs_timeout.setRange(10.0, 3600.0)
        self.spin_qs_timeout.setDecimals(0)
        self.spin_qs_timeout.setSingleStep(30.0)
        self.spin_qs_timeout.setSuffix(" s")
        self.spin_qs_timeout.setFixedWidth(94)
        qs_sub.add_row(
            SettingRow(
                "Offer recent files for",
                "Seconds after a file was sorted.",
                controls=self.spin_qs_timeout,
                compact=True,
                search_words="seconds recent",
            )
        )
        self.spin_qs_3d_hours = QDoubleSpinBox()
        self.spin_qs_3d_hours.setRange(0.5, 72.0)
        self.spin_qs_3d_hours.setDecimals(1)
        self.spin_qs_3d_hours.setSingleStep(1.0)
        self.spin_qs_3d_hours.setSuffix(" hrs")
        self.spin_qs_3d_hours.setFixedWidth(104)
        qs_sub.add_row(
            SettingRow(
                "Offer 3D and CAD files for",
                "Longer, since you often open them in a slicer later.",
                controls=self.spin_qs_3d_hours,
                compact=True,
                search_words="3d cad hours slicer",
            )
        )
        card_qs.add_row(qs_sub, with_divider=False)
        lay_alerts.addWidget(card_qs)
        lay_alerts.addStretch(1)

        # ==================================================================
        # Chrome
        # ==================================================================
        page_chrome, lay_chrome = _make_scroll_page(
            "Chrome",
            "Let Chrome save straight into the right folder, so the download bubble still works.",
        )
        self.lbl_chrome_status = _make_badge("NOT ADDED YET", "neutral")
        card_chrome = SettingCard("Chrome extension", header_right_widget=self.lbl_chrome_status)
        chrome_body = QWidget()
        chrome_col = QVBoxLayout(chrome_body)
        chrome_col.setContentsMargins(14, 10, 14, 10)
        chrome_col.setSpacing(8)
        chrome_row = QHBoxLayout()
        chrome_row.setSpacing(6)
        self.btn_add_to_chrome = InteractiveRibbonBtn("Add to Chrome", make_vector_icon("bolt", "#FFFFFF", 13))
        self.btn_add_to_chrome.setObjectName("PrimaryButton")
        self.btn_add_to_chrome.setToolTip(
            "Connects the app, opens Chrome's Extensions page and the extension folder, all in one click"
        )
        self.btn_add_to_chrome.clicked.connect(self.open_chrome_setup)
        self.btn_chrome_guide = InteractiveRibbonBtn("Picture guide", make_vector_icon("help", "#69E6AD", 14))
        self.btn_chrome_guide.setToolTip("Step-by-step pictures of adding the extension by hand")
        self.btn_chrome_guide.clicked.connect(self.open_chrome_walkthrough)
        self.btn_open_chrome_ext = InteractiveRibbonBtn("Extension folder", make_vector_icon("folder", "#F5F5F7", 13))
        self.btn_open_chrome_ext.setObjectName("GhostButton")
        self.btn_open_chrome_ext.setToolTip("Open the folder Chrome asks for when you add the extension by hand")
        self.btn_open_chrome_ext.clicked.connect(self._on_open_chrome_extension)
        chrome_row.addWidget(self.btn_add_to_chrome)
        chrome_row.addWidget(self.btn_chrome_guide)
        chrome_row.addWidget(self.btn_open_chrome_ext)
        chrome_row.addStretch(1)
        chrome_col.addLayout(chrome_row)

        self.lbl_chrome_hint = QLabel(
            '<span style="color: #AEAEB2;">One click gets everything ready and opens Chrome. '
            "Chrome then asks you to turn on Developer mode and drop in the folder.</span>  "
            '<a href="guide" style="color: #64D2FF; text-decoration: none;"><b>Show me with pictures →</b></a>  '
            f'<span style="color: #8E8E93;">(Extension ID: {CHROME_EXTENSION_ID})</span>'
        )
        self.lbl_chrome_hint.setObjectName("MutedText")
        self.lbl_chrome_hint.setWordWrap(True)
        self.lbl_chrome_hint.setOpenExternalLinks(False)
        self.lbl_chrome_hint.linkActivated.connect(lambda _href: self.open_chrome_walkthrough())
        chrome_col.addWidget(self.lbl_chrome_hint)
        card_chrome.add_row(chrome_body)
        lay_chrome.addWidget(card_chrome)
        lay_chrome.addStretch(1)

        # ==================================================================
        # Claude connection (off until turned on; every change waits for an OK)
        # ==================================================================
        page_claude, lay_claude = _make_scroll_page(
            "Claude connection",
            "Ask Claude, in the Claude app, to tidy what your rules missed or fix your folder setup. "
            "Off until you turn it on.",
        )
        self.lbl_claude_status = _make_badge("NOT ADDED YET", "neutral")
        card_claude = SettingCard("Claude", header_right_widget=self.lbl_claude_status)
        self.chk_claude = MacToggle()
        self.chk_claude.setAccessibleName("Let Claude connect")
        self.chk_claude.clicked.connect(lambda: QTimer.singleShot(0, self._refresh_claude_setup))
        card_claude.add_row(
            SettingRow(
                "Let Claude connect to Download Sorter",
                "Claude sees folder names, file names and the sites files came from, never what's inside "
                "your files. Turning this off disconnects Claude at once.",
                controls=self.chk_claude,
                search_words="claude ai assistant connect model context protocol",
            )
        )
        self.btn_add_to_claude = InteractiveRibbonBtn("Add to Claude", make_vector_icon("bolt", "#FFFFFF", 13))
        self.btn_add_to_claude.setObjectName("PrimaryButton")
        self.btn_add_to_claude.setToolTip("Adds Download Sorter to the Claude app on this PC")
        self.btn_add_to_claude.clicked.connect(self._on_add_to_claude)
        self.btn_remove_from_claude = InteractiveRibbonBtn("Remove", make_vector_icon("undo", "#F5F5F7", 12))
        self.btn_remove_from_claude.setObjectName("GhostButton")
        self.btn_remove_from_claude.setToolTip("Takes Download Sorter out of the Claude app")
        self.btn_remove_from_claude.clicked.connect(self._on_remove_from_claude)
        card_claude.add_row(
            SettingRow(
                "Add to the Claude app",
                "Then quit Claude fully and open it again. Ask it things like \u201ctidy my downloads\u201d "
                "or \u201cwhy did my STEP files go to Other?\u201d",
                controls=[self.btn_remove_from_claude, self.btn_add_to_claude],
                search_words="claude desktop app add install",
            )
        )
        self.btn_copy_claude_code = InteractiveRibbonBtn("Copy", make_vector_icon("copy", "#F5F5F7", 13))
        self.btn_copy_claude_code.setToolTip("Copy the line that adds Download Sorter to Claude Code")
        self.btn_copy_claude_code.clicked.connect(self._on_copy_claude_code)
        card_claude.add_row(
            SettingRow(
                "Use Claude Code instead",
                "Copies one line to paste in a terminal.",
                controls=self.btn_copy_claude_code,
                search_words="claude code terminal command",
            )
        )
        lay_claude.addWidget(card_claude)

        card_claude_may = SettingCard("What Claude may do")
        for title, answer in (
            ("Look at your folders and the files in them", "Always"),
            ("Sort what's waiting, or move files", "Asks you each time"),
            ("Add, rename, move, combine or remove folders", "Asks you each time"),
            ("Change file types, words, sites and projects", "Asks you each time"),
            ("Undo its own changes", "Always"),
            ("Delete or replace files", "Never"),
        ):
            answer_lbl = QLabel(answer)
            answer_lbl.setObjectName("MutedText")
            card_claude_may.add_row(SettingRow(title, "", controls=answer_lbl, compact=True, search_words="claude"))
        lay_claude.addWidget(card_claude_may)
        note = QLabel(
            "Everything Claude moves is listed in Activity as \u201cby Claude\u201d and can be undone."
        )
        note.setObjectName("MutedText")
        note.setWordWrap(True)
        lay_claude.addWidget(note)
        lay_claude.addStretch(1)

        # ==================================================================
        # Backup and updates
        # ==================================================================
        page_backup, lay_backup = _make_scroll_page(
            "Backup and updates",
            "Keep the app up to date, and take your setup to another PC.",
        )
        card_about = SettingCard("About")
        self.lbl_footer_version = QLabel(f"v{__version__}")
        self.lbl_footer_version.setObjectName("MutedText")
        self.lbl_footer_version.setToolTip(f"Download Sorter v{__version__}")
        self.btn_settings_guide = InteractiveRibbonBtn("Show the guide", make_vector_icon("help", "#F5F5F7", 13))
        self.btn_settings_guide.setToolTip("Walk through how Download Sorter works again")
        self.btn_settings_guide.clicked.connect(self.open_walkthrough)
        card_about.add_row(
            SettingRow(
                "Download Sorter",
                "The version you have, and the guide from your first day.",
                controls=[self.lbl_footer_version, self.btn_settings_guide],
                search_words="version about guide help walkthrough",
            )
        )
        lay_backup.addWidget(card_about)

        card_updates = SettingCard("Updates")
        self.chk_check_updates = MacToggle()
        self.chk_check_updates.setToolTip("Checks GitHub once a day for newer versions. Nothing about your files is sent.")
        self.btn_check_updates = InteractiveRibbonBtn("Check now", make_vector_icon("refresh", "#F5F5F7", 13))
        self.btn_check_updates.clicked.connect(self._on_check_updates_now)
        card_updates.add_row(
            SettingRow(
                "Check for updates once a day",
                "Asks GitHub for a newer version. Nothing about your files is sent.",
                controls=[self.btn_check_updates, self.chk_check_updates],
                search_words="update version github",
            )
        )
        lay_backup.addWidget(card_updates)

        card_setup = SettingCard("Your setup")
        self.btn_export_setup = InteractiveRibbonBtn("Save…", make_vector_icon("folder", "#F5F5F7", 13))
        self.btn_export_setup.setToolTip("Save your folders, rules and settings to one file")
        self.btn_export_setup.clicked.connect(self._export_current_setup)
        card_setup.add_row(
            SettingRow(
                "Save my setup to a file",
                "Folders, rules and settings, in one file you can keep.",
                controls=self.btn_export_setup,
                search_words="export backup json",
            )
        )
        self.btn_carry_over_settings = InteractiveRibbonBtn("Bring in…", make_vector_icon("layers", "#F5F5F7", 13))
        self.btn_carry_over_settings.setToolTip("Bring in a saved setup, or one from an earlier version of Download Sorter")
        self.btn_carry_over_settings.clicked.connect(self.open_carry_over_dialog)
        card_setup.add_row(
            SettingRow(
                "Bring in a setup",
                "From a saved file or an earlier version of Download Sorter.",
                controls=self.btn_carry_over_settings,
                search_words="import carry over migrate restore",
            )
        )
        lay_backup.addWidget(card_setup)

        card_remove = SettingCard("Remove Download Sorter")
        self.btn_uninstall = InteractiveRibbonBtn("Uninstall…", make_vector_icon("trash", "#FF453A", 13))
        self.btn_uninstall.setObjectName("DangerButton")
        self.btn_uninstall.clicked.connect(self._on_uninstall_clicked)
        self._uninstaller = find_uninstaller()
        if self._uninstaller is None:
            self.btn_uninstall.setEnabled(False)
            self.btn_uninstall.setToolTip(
                "Only the installed app can uninstall itself. This copy was not set up with the installer."
            )
        else:
            self.btn_uninstall.setToolTip("Remove Download Sorter from this PC. You are asked first.")
        card_remove.add_row(
            SettingRow(
                "Uninstall Download Sorter",
                "Removes the app. Your sorted files, folders and rules stay.",
                controls=self.btn_uninstall,
                search_words="uninstall remove delete app program",
            )
        )
        lay_backup.addWidget(card_remove)
        lay_backup.addStretch(1)

        # ==================================================================
        # Customization (hidden until the first Easter egg is found)
        # ==================================================================
        from download_sorter.ui.skin_picker import SkinPicker

        page_custom, lay_custom = _make_scroll_page(
            "Customization",
            "You found a secret, so Sorty has something new to wear.",
        )
        self.lbl_eggs_count = QLabel()
        self.lbl_eggs_count.setStyleSheet("color: #FFD60A; font-size: 12px; font-weight: 600; background: transparent;")
        card_look = SettingCard("Sorty's look", header_right_widget=self.lbl_eggs_count)
        self.skin_picker = SkinPicker()
        self.skin_picker.skin_chosen.connect(self._wear_sorty_skin)
        self.skin_picker.star_clicked.connect(lambda: self.play_sorty_egg(STAR_EGG))
        card_look.add_row(self.skin_picker)
        self.chk_skin_hints = MacToggle()
        card_look.add_row(
            SettingRow(
                "Show a hint for looks I haven't found",
                "A small clue under each locked look.",
                controls=self.chk_skin_hints,
                search_words="sorty skin look hint secret easter egg",
            )
        )
        lay_custom.addWidget(card_look)
        lay_custom.addStretch(1)

        # ==================================================================
        # Search results (shown while the search box has text)
        # ==================================================================
        page_search, lay_search = _make_scroll_page("Search", "")
        self._settings_search_title = page_search.widget().findChild(QLabel, "SettingsPageTitle")
        self._settings_results_card = QFrame()
        self._settings_results_card.setObjectName("Card")
        self._settings_results_layout = QVBoxLayout(self._settings_results_card)
        self._settings_results_layout.setContentsMargins(0, 4, 0, 4)
        self._settings_results_layout.setSpacing(0)
        lay_search.addWidget(self._settings_results_card)
        self.lbl_settings_no_results = QLabel("No setting matches. Try a word like zip, alert or Windows.")
        self.lbl_settings_no_results.setObjectName("MutedText")
        lay_search.addWidget(self.lbl_settings_no_results)
        lay_search.addStretch(1)
        self._settings_result_buttons: list[QPushButton] = []

        pages = {
            "general": page_general,
            "sorting": page_sorting,
            "rules": page_rules,
            "special": page_special,
            "alerts": page_alerts,
            "chrome": page_chrome,
            "claude": page_claude,
            "backup": page_backup,
            "custom": page_custom,
        }
        for key, page in pages.items():
            self._prefs_scrolls[key] = page
            self._prefs_stack.addWidget(page)
        self._prefs_search_page = page_search
        self._prefs_stack.addWidget(page_search)

        for key, label, icon_name, tile in nav_items:
            btn = QPushButton(label)
            btn.setIcon(make_icon_tile(icon_name, tile, 20))
            btn.setIconSize(QSize(20, 20))
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setToolTip(f"Show the {label} settings")
            btn.setStyleSheet(
                "QPushButton { text-align: left; padding: 6px 8px; border-radius: 8px; "
                "border: 1px solid transparent; background: transparent; color: #E5E5EA; font-size: 12.5px; font-weight: 500; }"
                "QPushButton:hover { background-color: rgba(255, 255, 255, 0.06); color: #F5F5F7; }"
                "QPushButton:checked { background-color: #0A84FF; color: #FFFFFF; font-weight: 600; }"
            )
            btn.clicked.connect(lambda _c=False, k=key: self.select_preferences_section(k))
            self._prefs_nav_buttons[key] = btn
            sb_layout.addWidget(btn)
            if key == "custom":
                badge_row = QHBoxLayout(btn)
                badge_row.setContentsMargins(0, 0, 8, 0)
                badge_row.addStretch(1)
                self.lbl_custom_new = QLabel("New")
                self.lbl_custom_new.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
                self.lbl_custom_new.setStyleSheet(
                    "background-color: #FFD60A; color: #1C1C1E; border-radius: 5px;"
                    " padding: 0px 5px; font-size: 10.5px; font-weight: 700;"
                )
                badge_row.addWidget(self.lbl_custom_new, 0, Qt.AlignmentFlag.AlignVCenter)

        sb_layout.addStretch(1)

        # Everything saves the moment it changes; this note says so.
        self.lbl_prefs_saved = QLabel()
        self.lbl_prefs_saved.setObjectName("MutedText")
        self.lbl_prefs_saved.setWordWrap(True)
        self.lbl_prefs_saved.setStyleSheet("font-size: 11.5px; padding: 6px 8px;")
        sb_layout.addWidget(self.lbl_prefs_saved)
        self._prefs_saved_timer = QTimer(self)
        self._prefs_saved_timer.setSingleShot(True)
        self._prefs_saved_timer.timeout.connect(lambda: self._show_prefs_saved(False))
        self._show_prefs_saved(False)

        # Switches save on click (programmatic setChecked is unaffected).
        for sw in (
            self.chk_auto_sort,
            self.chk_auto_align_existing,
            self.chk_sort_subfolders,
            self.chk_type_subfolders,
            self.chk_zip_peek,
            self.chk_hold_3mf,
            self.chk_auto_unzip_all,
            self.chk_zip_keep_original,
            self.chk_notifications,
            self.chk_quick_switcher,
            self.chk_startup,
            self.chk_startup_animation,
            self.chk_context_menu,
            self.chk_check_updates,
            self.chk_claude,
            self.chk_inbox,
        ):
            sw.clicked.connect(self._save_settings_form)
        self.chk_skin_hints.clicked.connect(self._on_skin_hints_toggled)

        # Number boxes save a moment after they stop changing. Values the app
        # puts there itself match what is saved, so they write nothing.
        self._settings_autosave_timer = QTimer(self)
        self._settings_autosave_timer.setSingleShot(True)
        self._settings_autosave_timer.setInterval(700)
        self._settings_autosave_timer.timeout.connect(self._autosave_settings)
        for spin in (
            self.spin_settle,
            self.spin_inbox_days,
            self.spin_hold_days,
            self.spin_ribbon_timeout,
            self.spin_qs_timeout,
            self.spin_qs_3d_hours,
        ):
            spin.valueChanged.connect(lambda _v: self._settings_autosave_timer.start())

        root_h.addWidget(sidebar)
        root_h.addWidget(self._prefs_stack, 1)
        self._refresh_customization()
        self.select_preferences_section("general")
        return container

    # Older names for sections, still used by links elsewhere in the app.
    _PREFS_SECTION_ALIASES = {
        "notifications": "alerts",
        "advanced": "backup",
        "holds": "special",
        "browser": "chrome",
    }

    def select_preferences_section(self, key: str) -> None:
        """Show one Settings section: general, sorting, rules, special, alerts, chrome, backup
        or, once a secret is found, custom."""
        key = self._PREFS_SECTION_ALIASES.get(key, key)
        if key not in self._prefs_nav_keys:
            key = "general"
        if self.edit_settings_search.text():
            self.edit_settings_search.blockSignals(True)
            self.edit_settings_search.clear()
            self.edit_settings_search.blockSignals(False)
        self._prefs_stack.setCurrentWidget(self._prefs_scrolls[key])
        for k, btn in self._prefs_nav_buttons.items():
            btn.setChecked(k == key)
        if key == "custom" and not self.service.config.customization_seen:
            self._save_sorty_prefs(customization_seen=True)

    # ------------------------------------------------------------------
    # Sorty's looks: secrets found, the hidden Customization section
    # ------------------------------------------------------------------
    def _refresh_customization(self) -> None:
        """Show Customization once a secret is found, and dress Sorty in the saved look."""
        cfg = self.service.config
        set_sorty_skin(cfg.sorty_skin)
        if not hasattr(self, "skin_picker"):
            return
        unlocked = bool(cfg.found_eggs)
        base = ("general", "sorting", "rules", "special", "alerts", "chrome", "claude", "backup")
        self._prefs_nav_keys = (*base, "custom") if unlocked else base
        self._prefs_nav_buttons["custom"].setVisible(unlocked)
        self.lbl_custom_new.setVisible(unlocked and not cfg.customization_seen)
        self.skin_picker.set_state(cfg.found_eggs, cfg.sorty_skin, cfg.skin_hints)
        self.chk_skin_hints.setChecked(cfg.skin_hints)
        self._offer_space_appearance(space_theme_unlocked(cfg.found_eggs))
        total = len(ALL_EGGS)
        self.lbl_eggs_count.setText(f"{len(cfg.found_eggs)} of {total} secrets found")

    def _offer_space_appearance(self, unlocked: bool) -> None:
        """Settings > General > Appearance gets a Space choice once its secret is found."""
        if not hasattr(self, "combo_appearance"):
            return
        at = self.combo_appearance.findData("space")
        if unlocked and at < 0:
            self.combo_appearance.addItem("Space", "space")
        elif not unlocked and at >= 0:
            self.combo_appearance.removeItem(at)
        want = self.combo_appearance.findData(self.service.config.appearance)
        if want >= 0 and want != self.combo_appearance.currentIndex():
            self.combo_appearance.setCurrentIndex(want)

    def _use_space_theme(self) -> None:
        """The "Turn it on" button after the star secret: switch to Space now and save."""
        from download_sorter.ui import appearance

        self._save_sorty_prefs(appearance="space")
        appearance.set_preference("space")
        self.update()

    def _save_sorty_prefs(self, **changes: Any) -> None:
        cfg = copy.deepcopy(self.service.config)
        for name, value in changes.items():
            setattr(cfg, name, value)
        cfg.__post_init__()
        try:
            self.service.update_config(cfg)
        except Exception as exc:  # a failed save must never break an Easter egg
            self.banner.show_message(f"Could not save Sorty's look: {exc}", kind="warning")
            return
        self._refresh_customization()
        self._show_prefs_saved(True)

    def _wear_sorty_skin(self, skin_id: str) -> None:
        if skin_id != self.service.config.sorty_skin:
            self._save_sorty_prefs(sorty_skin=skin_id)
        if shiboken6.isValid(self.header_mascot):
            self.header_mascot.hop()

    def _on_skin_hints_toggled(self) -> None:
        self._save_sorty_prefs(skin_hints=self.chk_skin_hints.isChecked())

    def _on_egg_found(self, egg: str) -> Skin | None:
        """Remember a found Easter egg. Returns the look it unlocks if it is new."""
        if egg not in ALL_EGGS or egg in self.service.config.found_eggs:
            return None
        self._save_sorty_prefs(found_eggs=[*self.service.config.found_eggs, egg])
        return skin_for_egg(egg)

    def _announce_egg(self, msg: str, egg: str) -> None:
        """Show the Easter egg's line, offering its new look the first time it is found."""
        first_time = egg not in self.service.config.found_eggs
        look = self._on_egg_found(egg)
        if egg == STAR_EGG and first_time and space_theme_unlocked(self.service.config.found_eggs):
            self.banner.show_message(
                f"{msg} Find it any time in Settings › General › Appearance.",
                kind="success",
                action_text="Turn it on",
                action=self._use_space_theme,
                timeout_ms=10000,
            )
        elif look is None:
            self.banner.show_message(msg, kind="success")
        else:
            self.banner.show_message(
                f"{msg} New look unlocked: {look.name}. Find it any time in Settings › Customization.",
                kind="success",
                action_text="Wear it",
                action=lambda sid=look.id: self._wear_sorty_skin(sid),
                timeout_ms=10000,
            )
        self.lbl_footer.setText(msg)

    def current_preferences_section(self) -> str:
        """The section on screen, or "search" while search results show."""
        page = self._prefs_stack.currentWidget()
        for key, scroll in self._prefs_scrolls.items():
            if scroll is page:
                return key
        return "search"

    def _settings_search_entries(self) -> list[SettingsEntry]:
        from download_sorter.ui.settings_widgets import SettingRow

        entries: list[SettingsEntry] = []
        for key in self._prefs_nav_keys:
            section = self._prefs_titles[key]
            entries.append(SettingsEntry(section, "", "", key, section))
            for row in self._prefs_scrolls[key].findChildren(SettingRow):
                entries.append(
                    SettingsEntry(row.title_text, row.subtitle_text, row.search_words, key, section, row)
                )
        entries.append(
            SettingsEntry(
                "Chrome extension", "", "browser add extension", "chrome", self._prefs_titles["chrome"]
            )
        )
        return entries

    def _on_settings_search(self, text: str) -> None:
        for btn in self._settings_result_buttons:
            btn.hide()
            btn.setParent(None)
            btn.deleteLater()
        self._settings_result_buttons = []
        query = text.strip()
        if not query:
            current = next((k for k, b in self._prefs_nav_buttons.items() if b.isChecked()), "general")
            self._prefs_stack.setCurrentWidget(self._prefs_scrolls[current])
            return
        for btn in self._prefs_nav_buttons.values():
            btn.setChecked(False)
        if self._settings_search_title is not None:
            self._settings_search_title.setText(f"Results for “{query}”")
        found = match_settings(self._settings_search_entries(), query)
        for entry in found:
            btn = QPushButton()
            btn.setAccessibleName(f"{entry.title}, in {entry.section_title}")
            btn.setToolTip(entry.subtitle or f"Go to {entry.title}")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setMinimumHeight(scaled_px(48))
            btn.setStyleSheet(
                "QPushButton { border: none; border-radius: 0px; background: transparent; }"
                "QPushButton:hover { background-color: rgba(255, 255, 255, 0.06); }"
            )
            inner = QVBoxLayout(btn)
            inner.setContentsMargins(14, 7, 14, 7)
            inner.setSpacing(1)
            for text, style in (
                (entry.title, "color: #F5F5F7; font-size: 13px; font-weight: 500;"),
                (f"In {entry.section_title}", "color: #98989D; font-size: 11.5px;"),
            ):
                lbl = QLabel(text)
                lbl.setStyleSheet(style + " background: transparent;")
                lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
                inner.addWidget(lbl)
            btn.clicked.connect(lambda _c=False, e=entry: self._open_settings_result(e))
            self._settings_results_layout.addWidget(btn)
            self._settings_result_buttons.append(btn)
        self._settings_results_card.setVisible(bool(found))
        self.lbl_settings_no_results.setVisible(not found)
        self._prefs_stack.setCurrentWidget(self._prefs_search_page)

    def _open_settings_result(self, entry: SettingsEntry) -> None:
        self.select_preferences_section(entry.section)
        row = entry.widget
        if row is None or not shiboken6.isValid(row):
            return
        target, hint = self._settings_result_target(row)
        scroll = self._prefs_scrolls[entry.section]
        QTimer.singleShot(0, lambda: shiboken6.isValid(target) and scroll.ensureWidgetVisible(target, 0, 40))
        QTimer.singleShot(0, lambda: shiboken6.isValid(target) and flash_routed_widget(target, "#0A84FF", 1100))
        self._settings_hint = hint
        if hint:
            QTimer.singleShot(
                60,
                lambda: shiboken6.isValid(target)
                and QToolTip.showText(target.mapToGlobal(target.rect().bottomLeft()), hint, target),
            )

    @staticmethod
    def _settings_result_target(row: QWidget) -> tuple[QWidget, str]:
        """Where a settings search result should point, and a hint when it is tucked away.

        A row inside a group that only opens when its switch is on points at that
        switch's row instead, with "Turn on … to change …".
        """
        from download_sorter.ui.settings_widgets import DependentSubGroup, SettingRow

        hidden_group = None
        node = row.parentWidget()
        while node is not None:
            if isinstance(node, DependentSubGroup) and node.isHidden():
                hidden_group = node
            node = node.parentWidget()
        if hidden_group is None:
            return row, ""
        master = hidden_group.master_toggle
        master_row = master.parentWidget() if master is not None and shiboken6.isValid(master) else None
        while master_row is not None and not isinstance(master_row, SettingRow):
            master_row = master_row.parentWidget()
        if master_row is None:
            return hidden_group.parentWidget() or row, ""
        name = row.lbl_title.text() if isinstance(row, SettingRow) else "this"
        return master_row, f"Turn on “{master_row.lbl_title.text()}” to change “{name}”."

    def _show_prefs_saved(self, just_saved: bool) -> None:
        if not hasattr(self, "lbl_prefs_saved"):
            return
        if just_saved:
            self.lbl_prefs_saved.setText('<span style="color: #30D158;">✓</span>  Saved')
            self._prefs_saved_timer.start(2500)
        else:
            self.lbl_prefs_saved.setText('<span style="color: #30D158;">✓</span>  Changes save by themselves')

    # ------------------------------------------------------------------
    # Refresh & Actions
    # ------------------------------------------------------------------
    def _build_section_switcher(self, parent: QWidget) -> QFrame:
        """Folders | Activity | Settings, as one segmented control in the toolbar."""
        seg = QFrame(parent)
        seg.setObjectName("SegControl")
        lay = QHBoxLayout(seg)
        lay.setContentsMargins(3, 3, 3, 3)
        lay.setSpacing(2)
        self._section_group = QButtonGroup(seg)
        self._section_group.setExclusive(True)
        self.section_buttons: list[QPushButton] = []
        for i, name in enumerate(("Folders", "Activity", "Settings")):
            btn = QPushButton(name, seg)
            btn.setObjectName("SegButton")
            btn.setCheckable(True)
            btn.setChecked(i == 0)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setToolTip(f"Show {name}")
            btn.clicked.connect(lambda _=False, idx=i: self.tabs.setCurrentIndex(idx))
            self._section_group.addButton(btn, i)
            self.section_buttons.append(btn)
            lay.addWidget(btn)
            _fit_bold_text(btn)
        return seg

    def _on_tab_changed(self, index: int) -> None:
        for i, btn in enumerate(getattr(self, "section_buttons", [])):
            btn.setChecked(i == index)
        for i, icon_name in enumerate(self._tab_icon_names):
            col = "#F5F5F7" if i == index else "#8E8E93"
            self.tabs.setTabIcon(i, make_vector_icon(icon_name, col, 15))
        page = self.tabs.widget(index)
        if page is not None:
            fade_in(page, 180)
        self._sync_header_for_tab()

    def _sync_header_for_tab(self) -> None:
        """Tidy lives on the Folders screen only, so the header's copy stays hidden."""
        if hasattr(self, "btn_sort_now"):
            self.btn_sort_now.setVisible(False)

    def _on_background_moves_received(self, _batch_id: str, moves: list[dict[str, Any]]) -> None:
        def _after_refresh() -> None:
            if moves:
                for i, rec in enumerate(moves[:6]):
                    name = str(rec.get("filename") or Path(str(rec.get("dest_path") or "")).name)
                    QTimer.singleShot(i * 140, lambda n=name: self._sorty_tosses_file(n))
                self.header_mascot.celebrate()
                if self.tbl_activity.rowCount() > 0:
                    flash_rows(
                        self.tbl_activity,
                        list(range(min(len(moves), self.tbl_activity.rowCount()))),
                        "#30D158",
                    )

        self.refresh_all(then=_after_refresh)

    def _sync_autosort_controls(self, paused: bool, held_exists: bool | None = None) -> None:
        if held_exists is None:
            held_exists = self._held_count > 0
        if paused:
            self.header_mascot.set_pose("sleeping")
            self.lbl_status_dot.setStyleSheet("color: #FF9F0A; font-size: 11px;")
            self.lbl_status_badge.setText("PAUSED")
            self.lbl_status_badge.setProperty("variant", "warning")
            _refresh_style(self.lbl_status_badge)

            toggle_text = "Turn Auto-Sort ON"
            toggle_icon = make_vector_icon("play", "#082411", 14)
            toggle_style = (
                "background-color: #30D158; border: 1px solid #30D158; "
                "color: #082411; font-weight: 600;"
            )
            self.lbl_autosort_explain.setText(
                "Automatic Sorting is PAUSED — Click 'Turn Auto-Sort ON' to resume watching."
            )
            self.lbl_autosort_explain.setStyleSheet("color: #FF9F0A; font-weight: 500; font-size: 12px;")
        else:
            if self.header_mascot.pose != "celebrating":
                self.header_mascot.set_pose("safe" if held_exists else "smart")
            self.lbl_status_dot.setStyleSheet("color: #30D158; font-size: 11px;")
            self.lbl_status_badge.setText("PROTECTED HOLD" if held_exists else "WATCHER ACTIVE")
            self.lbl_status_badge.setProperty("variant", "primary" if held_exists else "success")
            _refresh_style(self.lbl_status_badge)

            toggle_text = "Auto-Sort: ON"
            toggle_icon = make_vector_icon("pause", "#30D158", 14)
            toggle_style = (
                "background-color: rgba(48, 209, 88, 28); border: 1px solid rgba(48, 209, 88, 85); "
                "color: #30D158; font-weight: 600;"
            )
            self.lbl_autosort_explain.setText(
                "Automatic Sorting is ON — New downloads are organized automatically."
            )
            self.lbl_autosort_explain.setStyleSheet("color: #30D158; font-weight: 500; font-size: 12px;")

        if hasattr(self, "switch_sorting"):
            self.lbl_sorting.setText("Sorting paused" if paused else "Sorting on")
            if self.switch_sorting.isChecked() == paused:
                self.switch_sorting.blockSignals(True)
                self.switch_sorting.setChecked(not paused)
                self.switch_sorting.blockSignals(False)
        for btn in (self.btn_home_autosort,):
            btn.setText(toggle_text)
            btn.setIcon(toggle_icon)
            btn.setStyleSheet(toggle_style)
            btn.setToolTip(
                "Automatic sorting is PAUSED — click to resume watching Downloads"
                if paused
                else "Automatic sorting is ON — click to pause watching Downloads"
            )

    def refresh_all(self, then: Callable[[], None] | None = None) -> None:
        """Refresh every view. Config-only widgets update at once; everything that
        needs the disk or the database is collected off the GUI thread and applied
        when it arrives. ``then`` runs after the fresh data is on screen.

        Under pytest the whole refresh (and ``then``) completes before this returns.
        """
        cfg = self.service.config
        self._sync_autosort_controls(cfg.paused)  # last known hold state; corrected by the snapshot
        slide_anim = getattr(self.instructions_widget, "_motion_slide", None)
        if slide_anim is None or slide_anim.state() != QAbstractAnimation.State.Running:
            self.instructions_widget.setVisible(self._show_home_intro())

        self._refresh_rules()
        self._refresh_settings_fields()
        self._update_live_tester()

        if then is not None:
            self._refresh_callbacks.append(then)
        if self._footer_at_refresh is None:
            self._footer_at_refresh = self.lbl_footer.text()
        self._start_snapshot()

    def _start_snapshot(self) -> None:
        if self._refresh_running:
            # One collection at a time; the running one is stale, so go again after it.
            self._refresh_again = True
            return
        self._refresh_running = True
        run_async(self._collect_snapshot, self._on_snapshot_ready, self._on_snapshot_failed, parent=self)

    def _collect_snapshot(self) -> dict[str, Any]:
        """Disk / ADS / SQLite reads only. Runs on a worker thread: no widgets here."""
        service = self.service
        cfg = service.config
        dups = service.list_duplicate_files()
        return {
            "paused": cfg.paused,
            "hold_days": cfg.hold_3mf_days,
            "rules_enabled": sum(1 for r in cfg.rules if r.enabled),
            "watch_dir": service.watch_root,
            "held_count": len(service.list_held_3mf()),
            "dup_count": len(dups),
            "dup_bytes": sum(int(d.get("size_bytes", 0)) for d in dups),
            "simulation": service.simulate_top_level(),
            "activity": service.db.list_active_moves(limit=150),
            "changes": service.db.recent_batch_moves(limit=20),
            "stats": service.db.stats(),
        }

    def _on_snapshot_ready(self, snap: dict[str, Any]) -> None:
        self._refresh_running = False
        if self._refresh_again:
            self._refresh_again = False
            self._start_snapshot()
            return
        self._apply_snapshot(snap)
        self._run_refresh_callbacks()

    def _on_snapshot_failed(self, message: str) -> None:
        self._refresh_running = False
        self._refresh_again = False
        self._footer_at_refresh = None
        logging.error("Could not refresh the window: %s", message)
        self._run_refresh_callbacks()

    def _run_refresh_callbacks(self) -> None:
        callbacks, self._refresh_callbacks = self._refresh_callbacks, []
        for callback in callbacks:
            try:
                callback()
            except Exception:
                logging.exception("Error in post-refresh callback")

    def _apply_snapshot(self, snap: dict[str, Any]) -> None:
        """GUI thread: paint a collected snapshot into the widgets."""
        held_count = int(snap["held_count"])
        self._held_count = held_count
        self._sync_autosort_controls(bool(snap["paused"]), held_count > 0)
        self._show_watch_folder(Path(str(snap["watch_dir"])))

        self.btn_file_held.setText(
            f"Move Held .3MF ({held_count})" if held_count else "Move Held .3MF"
        )
        self.btn_file_held.setEnabled(held_count > 0)
        # Folders › Waiting has "File them now", so the header copy stays hidden.
        self.btn_file_held.setVisible(False)

        dup_count = int(snap.get("dup_count", 0))
        dup_bytes = int(snap.get("dup_bytes", 0))
        self._dup_count = dup_count
        self._dup_bytes = dup_bytes
        if hasattr(self, "btn_duplicates"):
            self.btn_duplicates.setText(f"Duplicates ({dup_count})" if dup_count else "Duplicates")
            self.btn_duplicates.setToolTip(
                f"{dup_count} quarantined duplicate(s) ({_format_bytes(dup_bytes)} reclaimable) in Duplicates/"
                if dup_count
                else "No duplicate files quarantined in Duplicates/"
            )
            self.btn_duplicates.setStyleSheet(
                "background-color: rgba(255, 159, 10, 0.14); border: 1px solid rgba(255, 159, 10, 0.45); "
                "color: #FFB340; font-weight: 600;"
                if dup_count
                else ""
            )

        self._run_simulation(snap["simulation"], hold_days=int(snap["hold_days"]))
        self._refresh_activity(snap["activity"], watch_dir=snap["watch_dir"])
        self._refresh_recent_changes(snap.get("changes") or [], Path(snap["watch_dir"]))
        if hasattr(self, "folders_tab"):
            self.folders_tab.refresh()
            self.folders_tab.scan_disk()

        # A message a handler wrote to the footer while the data was being collected
        # is newer than this snapshot; do not paint the totals over it.
        footer_before = self._footer_at_refresh
        self._footer_at_refresh = None
        if footer_before is None or self.lbl_footer.text() == footer_before:
            stats = snap["stats"]
            self.lbl_footer.setText(
                f"Files sorted so far: {stats['active_moves']}  |  Undone: {stats['undone_moves']}  "
                f"|  Custom rules active: {snap['rules_enabled']}"
            )

    # ------------------------------------------------------------------
    # Newer version available
    # ------------------------------------------------------------------
    def _on_check_updates_now(self) -> None:
        self.lbl_footer.setText("Checking GitHub for updates...")
        self.check_for_updates(force=True, announce_up_to_date=True)

    def check_for_updates(self, force: bool = False, *, announce_up_to_date: bool = False) -> None:
        """Ask, off the GUI thread, whether a newer version has been published.

        At most one request a day reaches GitHub (see update_check.check); calling
        this more often is free. Never runs on its own inside the test suite.
        """
        if not force and os.environ.get("PYTEST_CURRENT_TEST"):
            return
        enabled = bool(self.service.config.check_for_updates)
        if not force and not update_check.is_enabled(enabled):
            return
        data_dir = self.service.paths.data_dir
        if announce_up_to_date and hasattr(self, "btn_check_updates"):
            self.btn_check_updates.setEnabled(False)

        def _work() -> dict[str, Any] | None:
            try:
                updater.clean_old_downloads(data_dir)
            except Exception:
                logging.debug("Could not tidy old update downloads", exc_info=True)
            return update_check.check(data_dir, enabled=enabled, force=force)

        def _done(release: dict[str, Any] | None) -> None:
            if hasattr(self, "btn_check_updates"):
                self.btn_check_updates.setEnabled(True)
            self._on_update_checked(release, announce_up_to_date=announce_up_to_date)

        def _failed(_message: str) -> None:
            if hasattr(self, "btn_check_updates"):
                self.btn_check_updates.setEnabled(True)
            self._on_update_checked(None, announce_up_to_date=announce_up_to_date)

        run_async(_work, _done, _failed, parent=self)

    def _on_update_checked(
        self, release: dict[str, Any] | None, *, announce_up_to_date: bool = False
    ) -> None:
        if release and not self._update_downloading:
            self._update_release = dict(release)
            self._offer_update()
            return
        if not release and announce_up_to_date:
            msg = f"You're on the latest version (v{update_check.__version__})."
            self.banner.show_message(msg, kind="success")
            self.lbl_footer.setText(msg)

    def _offer_update(self) -> None:
        release = self._update_release or {}
        version = update_check.display_version(release)
        if updater.can_self_update() and updater.has_installer(release):
            self.banner.show_message(
                f"Download Sorter {version} is available. Your rules and settings are kept.",
                kind="info",
                action_text="Download and install",
                action=self._start_update_download,
                timeout_ms=0,
            )
        else:
            url = str(release.get("url") or update_check.RELEASES_PAGE)
            self.banner.show_message(
                f"Download Sorter {version} is available. Download it, then run the installer; "
                "your rules and settings are kept.",
                kind="info",
                action_text="Open download page",
                action=lambda: QDesktopServices.openUrl(QUrl(url)),
                timeout_ms=0,
            )

    def _start_update_download(self) -> None:
        release = dict(self._update_release or {})
        if self._update_downloading or not updater.has_installer(release):
            return
        self._update_downloading = True
        version = update_check.display_version(release)
        data_dir = self.service.paths.data_dir
        self.banner.show_message(f"Downloading Download Sorter {version}...", kind="info", timeout_ms=0)

        def _work() -> str:
            # Downloads, then checks size and SHA-256 against the release's checksums.txt.
            return str(updater.download(release, data_dir))

        def _done(installer_path: str) -> None:
            try:
                updater.start_install(Path(installer_path))
            except updater.UpdateError as exc:
                _failed(str(exc))
                return
            self.banner.show_message(
                f"Installing Download Sorter {version}. It will close and open again in a moment.",
                kind="success",
                timeout_ms=0,
            )

        def _failed(message: str) -> None:
            self._update_downloading = False
            # run_async reports "ExceptionName: text"; the user only needs the text.
            text = message.split(": ", 1)[-1] or "Couldn't download the update."
            self.banner.show_message(
                text, kind="warning", action_text="Try again", action=self._start_update_download, timeout_ms=0
            )

        try:
            run_async(_work, _done, _failed, parent=self)
        except updater.UpdateError as exc:  # inline (test) mode raises directly
            _failed(str(exc))

    def _sorty_tosses_file(self, label: str) -> None:
        """Sorty hops and tosses a little file card for each file it sorts."""
        label = str(label or "")
        if not label or label == self._last_toss_label or label in ("Complete", "Preparing...") or "." not in label:
            return
        self._last_toss_label = label
        mascot = self.header_mascot
        if not shiboken6.isValid(mascot) or not shiboken6.isValid(self._sorty_toss):
            return
        origin = mascot.mapTo(self, QPoint(mascot.width() // 2, mascot.height() // 3))
        self._sorty_toss.toss(QPointF(origin), label)
        mascot.hop()

    def _restore_mascot_resting(self) -> None:
        self._last_toss_label = ""
        self.header_mascot.set_working(False)
        self.header_mascot.set_pose("sleeping" if self.service.paused else ("safe" if self._held_count > 0 else "smart"))

    def _run_service_action(
        self,
        work: Callable[..., Any],
        on_done: Callable[[Any], None],
        busy_text: str = "Working...",
        *,
        pass_progress: bool = False,
        finish_text: str = "Done",
        quiet: bool = False,
    ) -> None:
        """Run a file-moving service call off the GUI thread, then ``on_done(result)``.

        Only one such action runs at a time; a second click while one is in flight
        is ignored rather than queued, so a double-click cannot sort twice.
        """
        if self._action_running:
            self.lbl_footer.setText("Still working on the previous request...")
            return
        self._action_running = True
        self.header_mascot.set_working(True, mode="scanning")
        if not quiet:  # a quick check at start-up only says so in the status line
            self.progress_hud.start(busy_text, detail="", total=0)
        self.lbl_footer.setText(busy_text)

        def _on_progress(done: int, total: int, label: str) -> None:
            if total > 0:
                self.header_mascot.set_working(True, mode="working")
                self._sorty_tosses_file(label)
            if not quiet:
                self.progress_hud.update_progress(done, total, label)

        def _finished(result: Any) -> None:
            self._action_running = False
            self._restore_mascot_resting()
            if not quiet:
                self.progress_hud.finish(finish_text, kind="success")
            elif self.lbl_footer.text() == busy_text:
                self.lbl_footer.setText(finish_text)
            on_done(result)

        def _failed(message: str) -> None:
            self._action_running = False
            self._restore_mascot_resting()
            self.progress_hud.finish("Action did not finish", detail=message, kind="warning")
            self.banner.show_message(f"That did not finish: {message}", kind="warning")
            self.lbl_footer.setText(f"That did not finish: {message}")
            self.refresh_all()

        try:
            run_async(
                work,
                _finished,
                _failed,
                parent=self,
                on_progress=_on_progress,
                pass_progress=pass_progress,
            )
        except Exception:
            self._action_running = False
            self._restore_mascot_resting()
            self.progress_hud.collapse()
            raise

    def _refresh_activity(
        self,
        rows: list[dict[str, Any]] | None = None,
        watch_dir: Path | None = None,
    ) -> None:
        if rows is None:
            rows = self.service.db.list_active_moves(limit=150)
        if watch_dir is None:
            watch_dir = self.service.watch_root
        self.lbl_activity_empty.setVisible(len(rows) == 0)
        self.tbl_activity.setRowCount(len(rows))
        fix_width = 0
        for r_idx, rec in enumerate(rows):
            ts = datetime.fromtimestamp(float(rec["moved_at"])).strftime("%Y-%m-%d %H:%M:%S")
            dest_rel = str(rec["dest_path"])
            try:
                dest_rel = str(Path(dest_rel).relative_to(watch_dir))
            except ValueError:
                pass
            self.tbl_activity.setItem(r_idx, 0, QTableWidgetItem(ts))
            self.tbl_activity.setItem(r_idx, 1, QTableWidgetItem(str(rec["filename"])))
            self.tbl_activity.setItem(r_idx, 2, QTableWidgetItem(dest_rel.replace("\\", " › ")))
            self.tbl_activity.setItem(r_idx, 3, QTableWidgetItem(str(rec["reason"]).replace("\\", " › ")))

            cell = QWidget()
            cell_row = QHBoxLayout(cell)
            cell_row.setContentsMargins(2, 0, 2, 0)
            cell_row.setSpacing(4)
            moved_to = Path(str(rec["dest_path"]))
            from_rel = str(Path(dest_rel).parent).replace("/", "\\")
            from_rel = "" if from_rel == "." else from_rel
            btn_move = QPushButton("Move to…")
            btn_move.setToolTip(f"Put {rec['filename']} in another folder")
            btn_move.clicked.connect(
                lambda _=False, p=moved_to, f=from_rel, b=btn_move: self._activity_move_menu(p, f, b)
            )
            btn = QPushButton("Undo")
            btn.setToolTip("Restore this file back to Downloads")
            move_id = int(rec["id"])
            btn.clicked.connect(lambda _=False, mid=move_id: self._on_undo_single(mid))
            cell_row.addWidget(btn_move)
            cell_row.addWidget(btn)
            # The Fix column sizes itself from its header text, not from these buttons,
            # so a narrow column cut "Move to…" down to "ove t". Make room for them.
            cell.setMinimumWidth(cell.sizeHint().width())
            self.tbl_activity.setCellWidget(r_idx, 4, cell)
            fix_width = max(fix_width, cell.sizeHint().width() + 4)
            if self.tbl_activity.rowHeight(r_idx) < cell.sizeHint().height():
                self.tbl_activity.setRowHeight(r_idx, cell.sizeHint().height())
        if fix_width and self.tbl_activity.columnWidth(4) < fix_width:
            self.tbl_activity.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
            self.tbl_activity.setColumnWidth(4, fix_width)

    def _refresh_recent_changes(self, batches: list[tuple[str, list[dict[str, Any]]]], watch_dir: Path) -> None:
        from download_sorter.activity import RecentChange, describe_batch

        entries: list[tuple[float, RecentChange]] = []
        op_of: dict[str, str] = {}
        ops = list(getattr(self.folders_tab, "_ops", {}).values()) if hasattr(self, "folders_tab") else []
        for op in ops:
            for b in op.batches:
                op_of[b] = op.op_id
        for bid, moves in batches:
            if not moves:
                continue
            ch = describe_batch(bid, moves, watch_dir)
            if bid in op_of:
                ch.op_id = op_of[bid]
            entries.append((max(float(m.get("moved_at") or 0) for m in moves), ch))
        for op in ops:
            if op.batches or op.pending or op.undone:
                continue
            entries.append(
                (
                    op.created_at,
                    RecentChange(
                        key=f"op:{op.op_id}",
                        title=op.message or "Folder settings updated",
                        subtitle="Folder settings updated · 0 files moved",
                        op_id=op.op_id,
                    ),
                )
            )
        entries.sort(key=lambda e: e[0], reverse=True)
        for when, ch in entries:
            ch.when = when
        if hasattr(self, "recent_changes"):
            self.recent_changes.set_changes([c for _t, c in entries[:30]])
        self._show_newest_change(entries[0][1] if entries else None)

    def _show_newest_change(self, change: Any) -> None:
        """Activity's top card: the newest change and one button to undo it."""
        if not hasattr(self, "last_sort_card"):
            return
        from download_sorter.activity import headline

        self._newest_change = change
        if change is None:
            self.last_sort_card.hide()
            return
        self.lbl_last_sort.setText(headline(change))
        self.lbl_last_sort_sub.setText(change.spread or change.subtitle)
        if change.op_id and not change.batch_id:
            op = self.folders_tab.operation(change.op_id) if hasattr(self, "folders_tab") else None
            can_undo = op is not None and not op.undone
        else:
            can_undo = change.undoable > 0
        self.btn_undo_last_sort.setText(change.undo_label if can_undo else "Already undone")
        self.btn_undo_last_sort.setEnabled(can_undo)
        self.last_sort_card.show()

    def _undo_newest_change(self) -> None:
        if self._newest_change is not None:
            self._on_undo_change(self._newest_change)

    def _on_undo_change(self, ch: Any) -> None:
        """Undo one change from Activity: an edit's settings and moves, or one batch of moves."""
        if ch.op_id and hasattr(self, "folders_tab"):
            op = self.folders_tab.operation(ch.op_id)
            if op is not None and not op.undone:
                self.folders_tab.undo_operation(ch.op_id)
                QTimer.singleShot(0, self.refresh_all)
                return
        if ch.batch_id:
            self._undo_batches([ch.batch_id], ch.title)

    def _refresh_rules(self) -> None:
        if hasattr(self, "rules_page"):
            self.rules_page.refresh()
        rules = self.service.config.rules
        self.tbl_rules.setRowCount(len(rules))
        for idx, rule in enumerate(rules):
            chk = QCheckBox()
            chk.setAccessibleName(f"Rule {rule.name} is on")
            chk.setToolTip(f"Turn the rule '{rule.name}' on or off")
            chk.setChecked(rule.enabled)
            chk.toggled.connect(lambda checked, i=idx: self._toggle_rule_enabled(i, checked))
            holder = QWidget()
            hl = QHBoxLayout(holder)
            hl.setContentsMargins(6, 0, 6, 0)
            hl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            hl.addWidget(chk)
            self.tbl_rules.setCellWidget(idx, 0, holder)

            self.tbl_rules.setItem(idx, 1, QTableWidgetItem(rule.name))
            self.tbl_rules.setItem(idx, 2, QTableWidgetItem(rule.destination))
            self.tbl_rules.setItem(idx, 3, QTableWidgetItem(", ".join(rule.keywords)))
            self.tbl_rules.setItem(idx, 4, QTableWidgetItem(", ".join(rule.domains)))
            self.tbl_rules.setItem(idx, 5, QTableWidgetItem(", ".join(rule.extensions)))
        self._refresh_rule_suggestion()

    def _refresh_rule_suggestion(self) -> None:
        try:
            suggestions = get_rule_suggestions(self.service.config, self.service.paths.data_dir)
        except Exception:
            logging.debug("Could not read learned rule suggestions", exc_info=True)
            suggestions = []
        self._rule_suggestions = list(suggestions)
        self._current_suggestion = suggestions[0] if suggestions else None
        if self._current_suggestion is not None:
            more = len(suggestions) - 1
            text = f"{self._current_suggestion['summary']}. Make that a rule?"
            if more > 0:
                text += f"  ({more} more suggestion{'s' if more != 1 else ''})"
            self.lbl_rule_suggestion.setText(text)
            self.btn_rule_suggestion_compact.setToolTip(text)
        if hasattr(self, "folders_tab"):
            self.folders_tab.set_suggestions(self._rule_suggestions)
        self._place_rule_suggestion()

    def _place_rule_suggestion(self) -> None:
        """Show the suggestion as a full bar, or as a toolbar button in a short window."""
        has = self._current_suggestion is not None
        roomy = self.height() >= self.TESTER_TRACE_MIN_HEIGHT
        show_bar, show_btn = has and roomy, has and not roomy
        changed = False
        if self.frm_rule_suggestion.isHidden() == show_bar:
            self.frm_rule_suggestion.setVisible(show_bar)
            changed = True
        if self.btn_rule_suggestion_compact.isHidden() == show_btn:
            self.btn_rule_suggestion_compact.setVisible(show_btn)
            changed = True
        if changed:
            _relayout_up(self.frm_rule_suggestion)

    def _show_rule_suggestion_menu(self) -> None:
        if self._current_suggestion is None:
            return
        menu = QMenu(self)
        title = menu.addAction(str(self._current_suggestion["summary"]))
        title.setEnabled(False)
        menu.addSeparator()
        menu.addAction("Make a Rule...", self._accept_rule_suggestion)
        menu.addAction("Not Now", self._dismiss_rule_suggestion)
        btn = self.btn_rule_suggestion_compact
        menu.exec(btn.mapToGlobal(QPoint(0, btn.height())))

    def _accept_rule_suggestion_dict(self, sugg: dict[str, Any]) -> bool:
        draft = _draft_rule_from_suggestion(sugg)
        dlg = RuleEditorDialog(draft, parent=self)
        dlg.setWindowTitle("Make a Rule From What You Did")
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return False
        cfg = copy.deepcopy(self.service.config)
        # Added last, after your own rules, so a learned rule never jumps ahead of them.
        cfg.rules.append(dlg.build_rule())
        self._commit_config(cfg)
        last = len(self.service.config.rules) - 1
        self.tbl_rules.selectRow(last)
        flash_rows(self.tbl_rules, [last], "#0A84FF")
        return True

    def _accept_rule_suggestion(self) -> None:
        sugg = self._current_suggestion
        if sugg is None:
            return
        self._accept_rule_suggestion_dict(sugg)

    def _dismiss_rule_suggestion(self) -> None:
        self._dismiss_rule_suggestion_dict(self._current_suggestion)

    def _suggestion_by_key(self, key: str) -> dict[str, Any] | None:
        """The learned suggestion with ``key``, or the top one when no key is given."""
        if not key:
            return self._current_suggestion
        return next((s for s in self._rule_suggestions if str(s.get("key")) == key), None)

    def _dismiss_rule_suggestion_dict(self, sugg: dict[str, Any] | None) -> None:
        if sugg is None:
            return
        try:
            dismiss_suggestion(str(sugg["key"]), self.service.paths.data_dir)
        except OSError as exc:
            self.banner.show_message(f"Could not save that choice: {exc}", kind="warning")
        self._refresh_rule_suggestion()

    def _refresh_settings_fields(self) -> None:
        cfg = self.service.config
        self.chk_auto_sort.setChecked(not cfg.paused)
        self.chk_auto_align_existing.setChecked(bool(cfg.auto_align_existing))
        self.chk_sort_subfolders.setChecked(bool(getattr(cfg, "sort_new_files_in_subfolders", True)))
        self.edit_watch_folder.setText(display_watch_folder(cfg.watch_folder))
        self.edit_watch_folder.setCursorPosition(0)
        self.list_extra_folders.clear()
        self.list_extra_folders.addItems(cfg.extra_watch_folders)
        self.spin_settle.setValue(cfg.settle_seconds)
        self.chk_inbox.setChecked(bool(cfg.inbox_enabled))
        self.spin_inbox_days.setValue(int(cfg.inbox_days))
        idx = self.combo_fallback.findData(cfg.fallback_mode)
        self.combo_fallback.setCurrentIndex(max(0, idx))
        self.chk_type_subfolders.setChecked(cfg.use_type_subfolders)
        self.chk_notifications.setChecked(cfg.notifications_enabled)
        self.chk_check_updates.setChecked(cfg.check_for_updates)
        self.chk_claude.setChecked(bool(getattr(cfg, "claude_connection_enabled", False)))
        self._refresh_claude_setup()
        self.chk_startup_animation.setChecked(cfg.startup_animation)
        self.combo_appearance.setCurrentIndex(max(0, self.combo_appearance.findData(cfg.appearance)))
        self._refresh_customization()
        self.spin_ribbon_timeout.setValue(max(1.0, min(30.0, float(cfg.ribbon_timeout_seconds))))
        self.spin_ribbon_timeout.setEnabled(cfg.notifications_enabled)
        self.chk_quick_switcher.setChecked(cfg.quick_switcher_enabled)
        self.spin_qs_timeout.setValue(cfg.quick_switcher_timeout_seconds)
        self.spin_qs_3d_hours.setValue(cfg.quick_switcher_3d_timeout_hours)
        self.edit_qs_hotkey.setText(cfg.quick_switcher_hotkey)
        self.spin_qs_timeout.setEnabled(cfg.quick_switcher_enabled)
        self.spin_qs_3d_hours.setEnabled(cfg.quick_switcher_enabled)
        self.edit_qs_hotkey.setEnabled(cfg.quick_switcher_enabled)
        self.chk_zip_peek.setChecked(bool(cfg.zip_peek_enabled))
        self.chk_hold_3mf.setChecked(cfg.hold_3mf_enabled)
        self.spin_hold_days.setValue(max(1, int(cfg.hold_3mf_days)))
        self.spin_hold_days.setEnabled(cfg.hold_3mf_enabled)
        self.chk_auto_unzip_all.setChecked(bool(cfg.auto_unzip_all))
        self.chk_zip_keep_original.setChecked(bool(cfg.zip_keep_original))
        self.chk_zip_keep_original.setEnabled(bool(cfg.auto_unzip_all))
        self.chk_startup.setChecked(is_startup_enabled())
        self.chk_context_menu.setChecked(is_context_menu_enabled())
        self._refresh_chrome_status()

    def _refresh_chrome_status(self) -> None:
        if not hasattr(self, "lbl_chrome_status"):
            return
        self.btn_open_chrome_ext.setEnabled(find_extension_dir() is not None)
        data_dir = self.service.paths.data_dir

        def _check() -> tuple[bool, bool]:
            return is_chrome_host_registered(data_dir), is_extension_connected(data_dir)

        run_async(_check, self._apply_chrome_status, lambda _msg: None, parent=self)

    def _apply_chrome_status(self, status: tuple[bool, bool]) -> None:
        if not hasattr(self, "lbl_chrome_status") or not shiboken6.isValid(self.lbl_chrome_status):
            return
        host_ok, ext_ok = status
        if host_ok and ext_ok:
            self.lbl_chrome_status.setText("CONNECTED")
            self.lbl_chrome_status.setProperty("variant", "success")
            self.btn_add_to_chrome.setText("Set Up Again")
        elif ext_ok:
            self.lbl_chrome_status.setText("NEEDS REPAIR")
            self.lbl_chrome_status.setProperty("variant", "warning")
            self.btn_add_to_chrome.setText("Repair Chrome")
        else:
            self.lbl_chrome_status.setText("NOT ADDED YET")
            self.lbl_chrome_status.setProperty("variant", "neutral")
            self.btn_add_to_chrome.setText("Add to Chrome")
        _refresh_style(self.lbl_chrome_status)

    def open_chrome_setup(self) -> None:
        """One click: connect the app, open Chrome's Extensions page and the folder to drop in."""
        if not hasattr(self, "_chrome_setup_dialog_open"):
            self._chrome_setup_dialog_open = False
        if self._chrome_setup_dialog_open:
            return
        self._chrome_setup_dialog_open = True
        try:
            dlg = ChromeSetupDialog(
                self.service.paths.data_dir,
                on_connected=self._on_chrome_connected,
                parent=self,
            )
            dlg.exec()
        finally:
            self._chrome_setup_dialog_open = False
            self._refresh_chrome_status()

    def open_chrome_setup_when_ready(self, attempts: int = 40) -> None:
        """Open "Add to Chrome" once no other window (like the first-run picker) is in the way."""
        if QApplication.activeModalWidget() is not None and attempts > 0:
            QTimer.singleShot(750, lambda: self.open_chrome_setup_when_ready(attempts - 1))
            return
        self.open_chrome_setup()

    def _on_chrome_connected(self) -> None:
        self._refresh_chrome_status()
        msg = "Chrome is connected. New downloads now save straight into your folders."
        self.banner.show_message(msg, kind="success")
        self.lbl_footer.setText(msg)

    # ------------------------------------------------------------------
    # Claude connection (see claude_connection.py and ui/claude_bridge.py)
    # ------------------------------------------------------------------
    def _refresh_claude_setup(self) -> None:
        """Show whether Download Sorter is in the Claude app's settings (read off the GUI thread)."""
        if not hasattr(self, "lbl_claude_status"):
            return
        from download_sorter import claude_setup

        run_async(claude_setup.is_added, self._apply_claude_status, lambda _msg: None, parent=self)

    def _apply_claude_status(self, added: object) -> None:
        if not hasattr(self, "lbl_claude_status") or not shiboken6.isValid(self.lbl_claude_status):
            return
        on = bool(getattr(self.service.config, "claude_connection_enabled", False))
        if added and on:
            self.lbl_claude_status.setText("CONNECTED")
            self.lbl_claude_status.setProperty("variant", "success")
        elif added:
            self.lbl_claude_status.setText("TURNED OFF")
            self.lbl_claude_status.setProperty("variant", "warning")
        else:
            self.lbl_claude_status.setText("NOT ADDED YET")
            self.lbl_claude_status.setProperty("variant", "neutral")
        self.btn_add_to_claude.setText("Add Again" if added else "Add to Claude")
        self.btn_remove_from_claude.setVisible(bool(added))
        _refresh_style(self.lbl_claude_status)

    def _on_add_to_claude(self) -> None:
        from download_sorter import claude_setup

        if not self.chk_claude.isChecked():
            # Adding it means they want it: turn the connection on too.
            self.chk_claude.setChecked(True)
            self._save_settings_form()
        outcome = claude_setup.add_to_claude(self.service.paths.data_dir)
        self.banner.show_message(outcome.message, kind="success" if outcome.ok else "warning")
        self._refresh_claude_setup()

    def _on_remove_from_claude(self) -> None:
        from download_sorter import claude_setup

        outcome = claude_setup.remove_from_claude()
        self.banner.show_message(outcome.message, kind="info")
        self._refresh_claude_setup()

    def _on_copy_claude_code(self) -> None:
        from download_sorter import claude_setup

        QApplication.clipboard().setText(claude_setup.claude_code_command(self.service.paths.data_dir))
        self.banner.show_message("Copied. Paste it in a terminal where Claude Code is installed.", kind="success")

    def _on_open_chrome_extension(self) -> None:
        ext_dir = find_extension_dir()
        if ext_dir is None:
            QMessageBox.warning(self, "Chrome Extension", "Could not find the chrome_extension folder.")
            return
        if sys.platform == "win32" and hasattr(os, "startfile"):
            os.startfile(str(ext_dir))

    def open_chrome_walkthrough(self) -> None:
        """Open the interactive 4-step picture guide for loading the Chrome extension."""
        dlg = ChromeExtensionWalkthroughDialog(
            self.service.paths.data_dir,
            on_host_updated=self._refresh_chrome_status,
            parent=self,
        )
        dlg.exec()

    def _update_live_tester(self) -> None:
        filename = self.edit_test_name.text().strip()
        if not filename:
            self.lbl_test_result.setText("Type a filename above to see which folder it will move into.")
            self.list_test_trace.clear()
            return
        if filename.lower() in ("sorty", "party", "disco", "easteregg", "benchy.party"):
            self.trigger_easter_egg(from_tester=True)
            self.lbl_test_result.setText(
                "SECRET EASTER EGG UNLOCKED: Sorty Party Mode! -> Downloads\\Party Lounge\\Sorty_VIP"
            )
            self.list_test_trace.clear()
            self.list_test_trace.addItem("EASTER EGG MATCH: Secret guest pass recognized.")
            self.list_test_trace.addItem("Sorty equipped the golden crown & Deal With It shades!")
            return
        decision = self.service.explain(filename, self.edit_test_url.text().strip())
        if decision.action == "move":
            dest_label = f"-> {decision.relative_dest.parent}" if decision.relative_dest else ""
            self.lbl_test_result.setText(f"{dest_label}   ({decision.reason})")
        else:
            self.lbl_test_result.setText(f"[{decision.action.upper()}]   ({decision.reason})")
        fade_in(self.lbl_test_result, 150)

        self.list_test_trace.clear()
        for step in decision.trace:
            tag = "MATCH" if step.matched else "SKIP "
            item = QListWidgetItem(f"[{tag}] {step.stage} | {step.label}: {step.detail}")
            if step.matched:
                item.setForeground(qcolor("#30D158"))
            self.list_test_trace.addItem(item)

    def _commit_config(self, cfg: Config) -> None:
        try:
            self.service.update_config(cfg)
        except Exception as exc:
            QMessageBox.critical(self, "Save Failed", f"Could not save settings:\n{exc}")
            return
        self.refresh_all()

    def _toggle_pause(self) -> None:
        new_paused = not self.service.paused
        try:
            self.service.set_paused(new_paused)
        except Exception as exc:
            QMessageBox.critical(self, "Save Failed", str(exc))
            return
        self.refresh_all()
        if new_paused:
            self.banner.show_message(
                "Sorting is paused. New downloads stay put until you turn it back on.", kind="warning"
            )
        else:
            self.banner.show_message("Sorting is on. New downloads are sorted as they finish.", kind="success")

    def _on_preview_ribbon(self) -> None:
        watch_root = self.service.config.resolved_watch_folder(self.service.paths)
        sample = [
            {
                "file_name": "bracket_assembly.3mf",
                "dest_path": str(watch_root / "3D Models" / "bracket_assembly.3mf"),
                "folder_display": "3D Models",
            }
        ]
        timeout_ms = int(self.spin_ribbon_timeout.value() * 1000)
        self._preview_toast_mgr.default_duration_ms = timeout_ms
        self._preview_toast_mgr.show_moves("preview-ribbon", sample, duration_ms=timeout_ms)
        self.lbl_footer.setText(
            f"Previewing top-right Side Ribbon ({int(self.spin_ribbon_timeout.value())}s timer, hover to pause)."
        )

    def _on_close_all_ribbons(self) -> None:
        self._preview_toast_mgr.close_all()
        self.lbl_footer.setText("Closed active Side Ribbon notifications.")

    def _on_toast_replace_old(self, dup_path: Path, existing_path: Path | None) -> None:
        if existing_path is None:
            self.banner.show_message("Original file path not matched automatically.", kind="warning")
            return
        res = self.service.replace_duplicate_with_new(dup_path, existing_path)
        self.refresh_all()
        if res.get("ok"):
            self.banner.show_message(f"Replaced older copy with {dup_path.name}.", kind="success")
        else:
            self.banner.show_message(str(res.get("error") or "Could not replace older copy."), kind="warning")

    def _on_toast_delete_locate_old(self, dup_path: Path, existing_path: Path | None) -> None:
        res = self.service.delete_duplicate_and_locate_old(dup_path, existing_path or Path(""))
        self.refresh_all()
        if res.get("ok"):
            resolved_old = str(res.get("existing_path") or (existing_path or ""))
            if resolved_old and Path(resolved_old).exists():
                _reveal_in_explorer(Path(resolved_old))
                self.banner.show_message(
                    f"Deleted duplicate {dup_path.name} and located the older copy.",
                    kind="success",
                )
            else:
                self.banner.show_message(
                    f"Deleted duplicate {dup_path.name} (older copy could not be located).",
                    kind="info",
                )
        else:
            self.banner.show_message(str(res.get("error") or "Could not delete duplicate."), kind="warning")

    def _on_toast_keep_both(self, dup_path: Path, existing_path: Path | None) -> None:
        res = self.service.keep_both_duplicate(dup_path, existing_path or Path(""))
        self.refresh_all()
        if res.get("ok"):
            final_name = Path(str(res.get("final_path") or dup_path)).name
            self.banner.show_message(f"Kept both copies ({final_name}).", kind="success")
        else:
            self.banner.show_message(str(res.get("error") or "Could not keep both copies."), kind="warning")

    def _on_sort_now(self) -> None:
        self._run_service_action(
            lambda report: self.service.scan_top_level_now(on_progress=report),
            lambda res: self.refresh_all(then=lambda: self._after_sort_now(res)),
            busy_text="Sorting Downloads...",
            pass_progress=True,
            finish_text="Done",
        )

    def _on_tidy_plan(self, plan: dict[str, str]) -> None:
        """Move exactly what the person checked in the Tidy review."""
        self._run_service_action(
            lambda report: self.service.tidy_planned(dict(plan), on_progress=report),
            lambda res: self.refresh_all(then=lambda: self._after_sort_now(res)),
            busy_text="Tidying Downloads...",
            pass_progress=True,
            finish_text="Done",
        )

    def _after_sort_now(self, res: dict[str, Any]) -> None:
        from download_sorter.activity import slicer_wait_sentence

        moved_n = len(res["moved"])
        waiting = slicer_wait_sentence(res.get("waiting_for_slicer"))
        if moved_n:
            self.header_mascot.celebrate()
            flash_rows(
                self.tbl_activity,
                list(range(min(moved_n, self.tbl_activity.rowCount()))),
                "#30D158",
            )
            from download_sorter.activity import moved_sentence

            msg = moved_sentence(list(res["moved"]), self.service.watch_root) + "."
            if waiting:
                msg = f"{msg} {waiting}"
            self.progress_hud.finish(msg, kind="success")
            self.banner.show_message(
                msg,
                kind="success",
                action_text="Undo",
                action=self._on_undo_last,
            )
            self.lbl_footer.setText(msg)
        elif waiting:
            # Nothing moved because an open slicer lists the files: say so, never
            # "already tidy", or the files look stuck for no reason.
            self.progress_hud.finish("Waiting for your slicer", detail=waiting, kind="info")
            self.banner.show_message(waiting, kind="info")
            self.lbl_footer.setText(waiting)
        else:
            held_n = res.get("held", 0)
            hold_part = f"{held_n} .3MF held, " if held_n else ""
            self.progress_hud.finish(
                "Downloads looks clean",
                detail=f"0 moved ({hold_part}{res['left']} left)",
                kind="success",
            )
            self.banner.show_message("Downloads is already tidy. Nothing needed moving.", kind="info")
            self.lbl_footer.setText(
                f"Everything looks clean: 0 moved ({hold_part}{res['left']} left in Downloads)."
            )

    def _on_sort_tiers_now(self) -> None:
        self._run_service_action(
            lambda report: self.service.sort_managed_tiers_now(on_progress=report),
            lambda res: self.refresh_all(then=lambda: self._after_sort_tiers_now(res)),
            busy_text="Tidying files inside folders…",
            pass_progress=True,
            finish_text="Files Inside Folders Tidied",
        )

    def _after_sort_tiers_now(self, res: dict[str, Any]) -> None:
        moved_n = len(res["moved"])
        if moved_n:
            self.header_mascot.celebrate()
            flash_rows(
                self.tbl_activity,
                list(range(min(moved_n, self.tbl_activity.rowCount()))),
                "#30D158",
            )
            msg = f"Tidied files inside folders: moved {moved_n} file(s) to where they belong."
            self.progress_hud.finish(msg, kind="success")
            self.banner.show_message(msg, kind="success", action_text="Undo", action=self._on_undo_last)
            self.lbl_footer.setText(msg)
        else:
            msg = "Files inside folders are already tidy. Nothing needed moving."
            self.progress_hud.finish("Files inside folders are already tidy", kind="success")
            self.banner.show_message(msg, kind="info")
            self.lbl_footer.setText(msg)

    def _on_file_held_now(self) -> None:
        self._run_service_action(
            lambda report: self.service.file_held_3mf_now(on_progress=report),
            lambda res: self.refresh_all(then=lambda: self._after_file_held_now(res)),
            busy_text="Moving held .3MF files...",
            pass_progress=True,
            finish_text="Moved Held .3MF Files",
        )

    def _after_file_held_now(self, res: dict[str, Any]) -> None:
        moved_n = len(res["moved"])
        if moved_n:
            self.header_mascot.celebrate()
            flash_rows(
                self.tbl_activity,
                list(range(min(moved_n, self.tbl_activity.rowCount()))),
                "#30D158",
            )
            self.banner.show_message(
                f"Moved {moved_n} held .3MF file(s) into 3D Models.",
                kind="success",
                action_text="Undo",
                action=self._on_undo_last,
            )
            self.lbl_footer.setText(f"Moved {moved_n} held .3MF file(s) into 3D Models.")
        else:
            self.lbl_footer.setText("No held .3MF files waiting in Downloads.")

    @staticmethod
    def _undo_notes(res: dict[str, Any]) -> str:
        """Plain-language tail for anything an undo could not put back as-is."""
        notes: list[str] = []
        locked = int(res.get("skipped_locked", 0) or 0)
        if locked:
            names = ", ".join(Path(p).name for p in list(res.get("locked_files", []))[:2])
            more = "" if locked <= 2 else f" and {locked - 2} more"
            notes.append(f"{locked} still open in another app ({names}{more}) - close it and undo again")
        renamed = len(res.get("restored_renamed", []) or [])
        if renamed:
            notes.append(f"{renamed} restored as '(Restored)' because a newer file has that name")
        orphaned = int(res.get("orphaned", 0) or 0)
        if orphaned:
            notes.append(f"{orphaned} no longer exist and were dropped from history")
        text = ("  " + "; ".join(notes) + ".") if notes else ""
        unplugged = unplugged_sentence(list(res.get("unreachable") or []))
        return f"{text}  {unplugged}" if unplugged else text

    def _on_undo_last(self) -> None:
        def _work(report: Callable[[int, int, str], None]) -> dict[str, Any]:
            return self.service.undo_architecture_or_last_batch(on_progress=report)

        def _done(res: dict[str, Any]) -> None:
            self.refresh_all(then=lambda: self._after_undo_last(res))

        self._run_service_action(
            _work,
            _done,
            busy_text="Undoing...",
            pass_progress=True,
            finish_text="Undone",
        )

    def _after_undo_last(self, res: dict[str, Any]) -> None:
        restored = res.get("restored", 0)
        cfg_restored = res.get("config_restored", False)
        notes = self._undo_notes(res)
        if restored or cfg_restored:
            flash_rows(self.tbl_sim, list(range(min(5, self.tbl_sim.rowCount()))), "#0A84FF")
            if cfg_restored and not restored:
                msg = "Undid the last folder change and restored your previous rules."
            elif cfg_restored:
                msg = f"Undid architecture change and restored {restored} shifted file(s)."
            else:
                msg = f"Undid last sort: restored {restored} file(s) back to Downloads."
            msg += notes
            self.banner.show_message(msg, kind="warning" if res.get("skipped_locked") else "info")
            self.lbl_footer.setText(msg)
        elif notes:
            msg = "Nothing was restored." + notes
            self.banner.show_message(msg, kind="warning")
            self.lbl_footer.setText(msg)
        else:
            self.lbl_footer.setText("Nothing to undo.")

    def _on_undo_single(self, move_id: int) -> None:
        self._run_service_action(
            lambda report: self.service.undo_single_move(move_id, on_progress=report),
            lambda res: self.refresh_all(then=lambda: self._after_undo_single(res)),
            busy_text="Restoring file...",
            pass_progress=True,
            finish_text="File Restored",
        )

    def _after_undo_single(self, res: dict[str, Any]) -> None:
        notes = self._undo_notes(res)
        if res.get("restored"):
            flash_rows(self.tbl_sim, list(range(min(3, self.tbl_sim.rowCount()))), "#0A84FF")
            self.banner.show_message("Restored file back to Downloads." + notes, kind="info")
        elif notes:
            self.banner.show_message("Nothing was restored." + notes, kind="warning")

    def _on_refresh_preview_clicked(self) -> None:
        def _show(results: list[tuple[Path, Any]]) -> None:
            self._run_simulation(results)
            if self.tbl_sim.rowCount() > 0:
                flash_rows(self.tbl_sim, list(range(min(5, self.tbl_sim.rowCount()))), "#0A84FF")

        run_async(self.service.simulate_top_level, _show, parent=self)

    def _selected_rule_row(self) -> int:
        row = self.tbl_rules.currentRow()
        return row if 0 <= row < len(self.service.config.rules) else -1

    def _toggle_rule_enabled(self, index: int, enabled: bool) -> None:
        cfg = copy.deepcopy(self.service.config)
        if 0 <= index < len(cfg.rules):
            cfg.rules[index].enabled = enabled
            self._commit_config(cfg)

    def _move_rule(self, delta: int) -> None:
        row = self._selected_rule_row()
        if row < 0:
            return
        new_row = row + delta
        cfg = copy.deepcopy(self.service.config)
        if not (0 <= new_row < len(cfg.rules)):
            return
        cfg.rules[row], cfg.rules[new_row] = cfg.rules[new_row], cfg.rules[row]
        self._commit_config(cfg)
        self.tbl_rules.selectRow(new_row)
        flash_rows(self.tbl_rules, [new_row], "#0A84FF")

    def _sort_rules_by_specificity(self) -> None:
        from download_sorter.router import sort_rules_by_specificity

        cfg = copy.deepcopy(self.service.config)
        if len(cfg.rules) < 2:
            return
        cfg.rules = sort_rules_by_specificity(cfg.rules)
        self._commit_config(cfg)
        self.banner.show_message("Sorted rules by specificity (narrowest rules first).", kind="info")

    def _add_rule(self) -> None:
        dlg = RuleEditorDialog(parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            cfg = copy.deepcopy(self.service.config)
            cfg.rules.insert(0, dlg.build_rule())
            self._commit_config(cfg)
            self.tbl_rules.selectRow(0)
            flash_rows(self.tbl_rules, [0], "#0A84FF")

    def _edit_rule(self) -> None:
        row = self._selected_rule_row()
        if row < 0:
            return
        dlg = RuleEditorDialog(self.service.config.rules[row], parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            cfg = copy.deepcopy(self.service.config)
            cfg.rules[row] = dlg.build_rule()
            self._commit_config(cfg)
            self.tbl_rules.selectRow(row)
            flash_rows(self.tbl_rules, [row], "#0A84FF")

    def _delete_rule(self) -> None:
        row = self._selected_rule_row()
        if row < 0:
            return
        cfg = copy.deepcopy(self.service.config)
        cfg.rules.pop(row)
        self._commit_config(cfg)

    def _apply_template(self, template_key: str) -> None:
        cfg = copy.deepcopy(self.service.config)
        added = cfg.apply_template(template_key)
        self._commit_config(cfg)
        label = STARTER_PACK_LABELS.get(template_key, (template_key, ""))[0]
        message = (
            f"Added the {label} rule pack: {added} new rule(s)."
            if added
            else f"The {label} rule pack is already in your rules."
        )
        self.banner.show_message(message, kind="success" if added else "info")
        self.lbl_footer.setText(message)

    def _on_sorty_clicked(self, tip: str) -> None:
        if "SECRET UNLOCKED" in tip or "PARTY MODE" in tip.upper():
            return
        msg = f"Sorty Tip: {tip}"
        self.banner.show_message(msg, kind="info")
        self.lbl_footer.setText(msg)

    def play_startup_splash(self) -> bool:
        """Play Sorty's opening animation over the window, once. Returns True if it plays.

        Only for a window people opened themselves: the tray start never calls this.
        Off in Settings, with reduced motion, and under tests.
        """
        if self._splash is not None or getattr(self, "_splash_played", False):
            return False
        self._splash_played = True
        if not self.service.config.startup_animation:
            return False
        splash = StartupSplash(self)
        self._splash = splash
        splash.finished.connect(self._on_splash_finished)
        return splash.play()

    def _on_splash_finished(self) -> None:
        self._splash = None
        if not self._first_run_prompted and not self.service.config.tutorial_completed and self.isVisible():
            QTimer.singleShot(150, self._maybe_show_first_run_walkthrough)

    _EGG_LINES = {
        "benchy": "Secret found! Sorty printed a Benchy. No supports needed.",
        "flip": "Secret found! Sorty did a backflip.",
        "senpai": "Secret found! Senpai noticed you.",
        "owl": "Secret found! Sorty is a night owl too. Get some sleep soon.",
        "rocket": "Secret found! Sorty went to space and came back.",
        "snow": "Secret found! Let it snow. Sorty built a snowman out of files.",
        "wizard": "Secret found! Abracadabra. Sorty sorted a file by magic.",
        STAR_EGG: "Secret found! Sorty went into orbit. Space theme unlocked.",
    }

    def play_sorty_egg(self, scene: str) -> None:
        """Easter eggs: "benchy", "senpai", "snow" ("let it snow") and "wizard" ("abracadabra"),
        typed in the tester; "flip" (the arrow-key code); "owl" (clicking Sorty late at night);
        "rocket" (holding Sorty down); and "star" (the star beside Space Cadet, which plays
        the "orbit" scene and unlocks the Space theme)."""
        if self._splash is not None:
            return
        if not shiboken6.isValid(self._sorty_stage):
            return
        scene_name = "orbit" if scene == STAR_EGG else scene
        self._sorty_stage.play(scene_name)
        if shiboken6.isValid(self.header_mascot):
            self.header_mascot.celebrate(self._sorty_stage.SCENES.get(scene_name, 2600))
        self._announce_egg(self._EGG_LINES.get(scene, "Secret found!"), scene)

    def trigger_easter_egg(self, *, from_tester: bool = False) -> None:
        """Activate Sorty Party Mode + confetti celebration Easter Egg."""
        if getattr(self, "_in_easter_egg", False):
            return
        self._in_easter_egg = True
        try:
            if not self.header_mascot._party_mode:
                self.header_mascot.start_party_mode()
            self._confetti.burst(duration_ms=2800)
            self._announce_egg("Secret found! Sorty put on a crown and shades. Party time.", "party")
        finally:
            self._in_easter_egg = False

    def open_carry_over_dialog(self) -> None:
        dlg = UpgradeCarryOverDialog(self.service, self)
        if dlg.exec() != QDialog.DialogCode.Accepted or dlg.carried_config is None:
            return
        carried_config = dlg.carried_config
        shift_now = bool(dlg.should_shift_now)
        summary = dict(dlg.carry_summary)

        def _work(report: Callable[[int, int, str], None]) -> dict[str, Any]:
            return self.service.apply_architecture_and_shift(
                carried_config,
                shift_files=shift_now,
                create_empty_folders=False,
                on_progress=report,
            )

        def _announce(res: dict[str, Any]) -> None:
            shifted = res.get("shifted_count", 0)
            msg = (
                f"Carried over {summary.get('rules_imported', 0)} rule(s) & "
                f"{summary.get('tier_count', 2)}-tier setup"
                + (f" (shifted {shifted} file(s))." if shifted else ".")
            )
            self.header_mascot.celebrate()
            self.progress_hud.finish("Setup Carried Over", detail=msg, kind="success")
            self.banner.show_message(msg, kind="success", action_text="Undo", action=self._on_undo_last)
            self.lbl_footer.setText(msg)

        def _done(res: dict[str, Any]) -> None:
            self.refresh_all(then=lambda: _announce(res))

        self._run_service_action(
            _work,
            _done,
            busy_text="Carrying over your setup...",
            pass_progress=True,
            finish_text="Setup Carried Over",
        )

    def _on_uninstall_clicked(self) -> None:
        uninstaller = self._uninstaller or find_uninstaller()
        if uninstaller is None:
            QMessageBox.information(
                self,
                "Uninstall Download Sorter",
                "This copy was not set up with the installer, so it cannot uninstall itself. "
                "Use Installed apps in Windows Settings instead.",
            )
            return
        if UninstallDialog(self).exec() != QDialog.DialogCode.Accepted:
            return
        try:
            start_uninstaller(uninstaller)
        except OSError as exc:
            QMessageBox.warning(
                self,
                "Uninstall Download Sorter",
                f"The uninstaller did not start ({exc}). Use Installed apps in Windows Settings instead.",
            )
            return
        self.uninstall_started.emit()

    def _export_current_setup(self) -> None:
        out_path, _ = QFileDialog.getSaveFileName(
            self,
            "Export your setup",
            str(Path.home() / "DownloadSorter-Setup-Backup.json"),
            "JSON Files (*.json)",
        )
        if not out_path:
            return
        try:
            export_setup_file(self.service.config, Path(out_path))
            msg = f"Exported your setup to {Path(out_path).name}."
            self.banner.show_message(msg, kind="success")
            self.lbl_footer.setText(msg)
        except Exception as exc:
            QMessageBox.critical(self, "Export Failed", str(exc))

    def _browse_extra_folder(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "Choose a Folder to Keep Tidy", str(Path.home()))
        if chosen:
            self._add_extra_folder(chosen)
            self._autosave_settings()

    def _add_extra_folder(self, folder: str) -> None:
        folder = str(folder).strip()
        existing = {self.list_extra_folders.item(i).text() for i in range(self.list_extra_folders.count())}
        if folder and folder not in existing:
            self.list_extra_folders.addItem(folder)

    def _remove_extra_folder(self) -> None:
        row = self.list_extra_folders.currentRow()
        if row >= 0:
            self.list_extra_folders.takeItem(row)

    def _remove_extra_folder_and_save(self) -> None:
        self._remove_extra_folder()
        self._autosave_settings()

    def _browse_watch_folder(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "Select Folder to Organize", str(self.service.watch_root))
        if chosen:
            self.edit_watch_folder.setText(chosen)
            self._autosave_settings()

    def _settings_form_changed(self) -> bool:
        """True when what the Settings tab shows differs from what is saved."""
        cfg, _note = self._settings_form_config()
        if cfg != self.service.config:
            return True
        return (
            self.chk_startup.isChecked() != is_startup_enabled()
            or self.chk_context_menu.isChecked() != is_context_menu_enabled()
        )

    def _autosave_settings(self) -> None:
        """Save the Settings tab if anything on it changed. Settings has no Save button."""
        if not hasattr(self, "chk_auto_sort") or not shiboken6.isValid(self.chk_auto_sort):
            return
        if self._settings_form_changed():
            self._save_settings_form()

    def _settings_form_config(self) -> tuple[Config, str]:
        """The config the Settings tab describes, and a note if the typed hotkey can't be used."""
        cfg = copy.deepcopy(self.service.config)
        cfg.paused = not self.chk_auto_sort.isChecked()
        cfg.auto_align_existing = self.chk_auto_align_existing.isChecked()
        cfg.sort_new_files_in_subfolders = self.chk_sort_subfolders.isChecked()
        typed = self.edit_watch_folder.text().strip()
        if typed != display_watch_folder(cfg.watch_folder):
            cfg.watch_folder = stored_watch_folder(typed)
        cfg.extra_watch_folders = [
            self.list_extra_folders.item(i).text() for i in range(self.list_extra_folders.count())
        ]
        cfg.settle_seconds = float(self.spin_settle.value())
        cfg.inbox_enabled = self.chk_inbox.isChecked()
        cfg.inbox_days = int(self.spin_inbox_days.value())
        cfg.fallback_mode = str(self.combo_fallback.currentData() or "other")
        cfg.use_type_subfolders = self.chk_type_subfolders.isChecked()
        cfg.notifications_enabled = self.chk_notifications.isChecked()
        cfg.check_for_updates = self.chk_check_updates.isChecked()
        cfg.claude_connection_enabled = self.chk_claude.isChecked()
        cfg.startup_animation = self.chk_startup_animation.isChecked()
        cfg.appearance = str(self.combo_appearance.currentData() or "system")
        cfg.ribbon_timeout_seconds = float(self.spin_ribbon_timeout.value())
        cfg.quick_switcher_enabled = self.chk_quick_switcher.isChecked()
        cfg.quick_switcher_timeout_seconds = float(self.spin_qs_timeout.value())
        cfg.quick_switcher_3d_timeout_hours = float(self.spin_qs_3d_hours.value())
        typed_hotkey = self.edit_qs_hotkey.text().strip()
        hotkey_note = ""
        if typed_hotkey and parse_hotkey(typed_hotkey) is None:
            hotkey_note = (
                f"Settings saved, but kept {cfg.quick_switcher_hotkey} as the hotkey: \"{typed_hotkey}\" "
                "can't be used. A hotkey needs Ctrl or Alt plus a letter, number or F-key, like Alt+F2."
            )
        else:
            cfg.quick_switcher_hotkey = normalize_hotkey(typed_hotkey, "Ctrl+G")
        cfg.zip_peek_enabled = self.chk_zip_peek.isChecked()
        cfg.hold_3mf_enabled = self.chk_hold_3mf.isChecked()
        cfg.hold_3mf_days = int(self.spin_hold_days.value())
        cfg.auto_unzip_all = self.chk_auto_unzip_all.isChecked()
        cfg.zip_keep_original = self.chk_zip_keep_original.isChecked()
        return cfg, hotkey_note

    def _save_settings_form(self) -> None:
        cfg, hotkey_note = self._settings_form_config()
        self._preview_toast_mgr.default_duration_ms = int(cfg.ribbon_timeout_seconds * 1000)
        self.edit_qs_hotkey.setText(cfg.quick_switcher_hotkey)
        self._commit_config(cfg)
        if cfg.auto_align_existing and not cfg.paused and not os.environ.get("PYTEST_CURRENT_TEST"):
            QTimer.singleShot(150, self._on_sort_now)

        warnings: list[str] = []
        want_startup = self.chk_startup.isChecked()
        if want_startup != is_startup_enabled() and not set_startup_enabled(want_startup):
            warnings.append("Could not update Windows Startup setting.")
        want_ctx = self.chk_context_menu.isChecked()
        if want_ctx != is_context_menu_enabled() and not set_context_menu_enabled(want_ctx):
            warnings.append("Could not update File Explorer right-click menu setting.")

        if warnings:
            QMessageBox.warning(self, "Windows Integration Warning", "\n".join(warnings))
            self.banner.show_message("Saved settings, but Windows integration update failed.", kind="warning")
            self.lbl_footer.setText("Saved settings, but Windows integration update failed.")
        elif hotkey_note:
            self.banner.show_message(hotkey_note, kind="warning")
            self.lbl_footer.setText(hotkey_note)
        else:
            # Every change saves by itself, so a quiet "Saved" beats a banner each time.
            self._show_prefs_saved(True)
            self.lbl_footer.setText("Settings saved.")

    def _run_simulation(
        self,
        results: list[tuple[Path, Any]] | None = None,
        hold_days: int | None = None,
    ) -> None:
        """Fill the preview table. With no ``results`` it reads the folder itself."""
        if results is None:
            results = self.service.simulate_top_level()
        if hold_days is None:
            hold_days = self.service.config.hold_3mf_days
        self.tbl_sim.clearSelection()
        self.tbl_sim.setRowCount(len(results))
        move_count = sum(1 for _p, d in results if d.action == "move")
        held_count = sum(1 for _p, d in results if d.match_type == "hold")

        for idx, (path, dec) in enumerate(results):
            planned_dest = str(dec.relative_dest.parent) if dec.relative_dest else ""
            if dec.action == "move":
                what = "Will Move"
                badge_variant = "primary"
                dest_text = (planned_dest or "Sorted folder").replace("\\", " › ")
                why_text = dec.reason.replace("\\", " › ")
            elif dec.match_type == "hold":
                what = "3D Print Hold"
                badge_variant = "warning"
                dest_text = (
                    f"{planned_dest} (after {hold_days} days, or click 'Move Held .3MF Files')"
                    if planned_dest
                    else f"Held ({hold_days} days)"
                )
                why_text = "New .3MF file kept in Downloads for easy slicing"
            elif dec.action == "ignore":
                what = "Skipped"
                badge_variant = "neutral"
                dest_text = "Stays in Downloads"
                why_text = dec.reason
            else:
                what = "Stays"
                badge_variant = "neutral"
                dest_text = "Downloads (unchanged)"
                why_text = dec.reason

            name_item = QTableWidgetItem(path.name)
            name_item.setData(Qt.ItemDataRole.UserRole, str(path))
            name_item.setToolTip(f"{path}\nRight-click or press Delete to move to Recycle Bin")
            self.tbl_sim.setItem(idx, 0, name_item)
            holder = QWidget()
            hl = QHBoxLayout(holder)
            hl.setContentsMargins(6, 0, 6, 0)
            hl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            badge = _make_badge(what, badge_variant)
            badge.setMinimumWidth(scaled_px(108))
            hl.addWidget(badge)
            self.tbl_sim.setCellWidget(idx, 1, holder)

            dest_item = QTableWidgetItem(dest_text)
            dest_item.setForeground(qcolor("#8E8E93"))
            self.tbl_sim.setItem(idx, 2, dest_item)
            self.tbl_sim.setItem(idx, 3, QTableWidgetItem(why_text))

        if not results:
            self.lbl_sim_summary.setText(
                "Your Downloads folder is completely clean! New downloads will be sorted automatically."
            )
        else:
            self.lbl_sim_summary.setText(
                f"{len(results)} file(s) currently in Downloads "
                f"({move_count} ready to move now, {held_count} held for 3D printing)."
            )
        self._on_sim_selection_changed()

    # ------------------------------------------------------------------
    # Preview Selection Deletion & Native Duplicate Manager
    # ------------------------------------------------------------------
    def _selected_sim_paths(self) -> list[Path]:
        if not hasattr(self, "tbl_sim") or self.tbl_sim.selectionModel() is None:
            return []
        rows = sorted({idx.row() for idx in self.tbl_sim.selectionModel().selectedRows()})
        paths: list[Path] = []
        for row in rows:
            item = self.tbl_sim.item(row, 0)
            if item is None:
                continue
            raw = item.data(Qt.ItemDataRole.UserRole)
            if raw:
                paths.append(Path(str(raw)))
        return paths

    def _on_sim_selection_changed(self) -> None:
        if not hasattr(self, "btn_delete_selected"):
            return
        selected = self._selected_sim_paths()
        count = len(selected)
        self.btn_delete_selected.setText(f"Delete ({count})" if count else "Delete")
        self.btn_delete_selected.setVisible(count > 0)
        self.btn_delete_selected.setEnabled(count > 0)

    def _show_sim_context_menu(self, pos: QPoint) -> None:
        selected = self._selected_sim_paths()
        if not selected:
            row = self.tbl_sim.rowAt(pos.y())
            if row >= 0:
                self.tbl_sim.selectRow(row)
                selected = self._selected_sim_paths()
        if not selected:
            return
        menu = QMenu(self)
        act_reveal = menu.addAction("Show in File Explorer")
        menu.addSeparator()
        act_delete = menu.addAction(
            f"Move {len(selected)} File(s) to Recycle Bin\tDel"
            if len(selected) > 1
            else f"Move '{selected[0].name}' to Recycle Bin\tDel"
        )
        chosen = menu.exec(self.tbl_sim.viewport().mapToGlobal(pos))
        if chosen == act_reveal:
            _reveal_in_explorer(selected[0])
        elif chosen == act_delete:
            self._delete_selected_sim_files(confirm=True)

    def _delete_selected_sim_files(self, *, confirm: bool = True) -> None:
        self._delete_watch_files(self._selected_sim_paths(), confirm=confirm)

    def _delete_watch_files(self, paths: list[Path], *, confirm: bool = True) -> None:
        """Send files in Downloads to the Recycle Bin, after one question."""
        if not paths:
            return
        total_bytes = 0
        for p in paths:
            try:
                if p.exists():
                    total_bytes += int(p.stat().st_size)
            except OSError:
                pass
        if confirm:
            preview_names = "\n".join(f"• {p.name}" for p in paths[:6])
            if len(paths) > 6:
                preview_names += f"\n• ...and {len(paths) - 6} more"
            ans = QMessageBox.question(
                self,
                "Move to Recycle Bin",
                f"Move {len(paths)} file(s) ({_format_bytes(total_bytes)}) to the Windows Recycle Bin?\n\n"
                f"{preview_names}",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            if ans != QMessageBox.StandardButton.Yes:
                return

        self._run_service_action(
            lambda report: self.service.delete_watch_files(paths, on_progress=report),
            lambda res: self.refresh_all(then=lambda: self._after_delete_sim_files(res)),
            busy_text=f"Deleting {len(paths)} selected file(s)...",
            pass_progress=True,
            finish_text="Files Removed",
        )

    def _after_delete_sim_files(self, res: dict[str, Any]) -> None:
        deleted_n = len(res.get("deleted", []))
        locked_n = len(res.get("skipped_locked", []))
        freed = _format_bytes(int(res.get("freed_bytes", 0)))
        refused = not_recycled_sentence(len(res.get("failed", [])))
        if deleted_n and refused:
            msg = f"Moved {deleted_n} file(s) ({freed}) to Recycle Bin. {refused}"
            if locked_n:
                msg += f" {locked_n} file(s) are open in another app."
            self.progress_hud.finish("Deleted with Warnings", detail=msg, kind="warning")
            self.banner.show_message(msg, kind="warning")
            self.lbl_footer.setText(msg)
        elif deleted_n and not locked_n:
            where = "Recycle Bin" if res.get("recycled") else "disk"
            msg = f"Moved {deleted_n} file(s) ({freed}) to {where}."
            self.progress_hud.finish("Files Moved to Recycle Bin", detail=msg, kind="success")
            self.banner.show_message(msg, kind="success")
            self.lbl_footer.setText(msg)
        elif deleted_n and locked_n:
            msg = f"Deleted {deleted_n} file(s) ({freed}); {locked_n} file(s) are open in another app."
            self.progress_hud.finish("Deleted with Warnings", detail=msg, kind="warning")
            self.banner.show_message(msg, kind="warning")
            self.lbl_footer.setText(msg)
        elif locked_n:
            msg = f"Could not delete {locked_n} file(s) because they are open in another app."
            self.progress_hud.finish("Files Locked", detail=msg, kind="warning")
            self.banner.show_message(msg, kind="warning")
            self.lbl_footer.setText(msg)
        elif refused:
            self.progress_hud.finish("Not Moved", detail=refused, kind="warning")
            self.banner.show_message(refused, kind="warning")
            self.lbl_footer.setText(refused)

    def _open_duplicates_dialog(self) -> DuplicateManagerDialog:
        dlg = DuplicateManagerDialog(self.service, self)
        dlg.duplicates_changed.connect(self.refresh_all)
        dlg.exec()
        self.refresh_all()
        return dlg

    def _open_detox_dialog(self) -> DetoxDialog:
        dlg = DetoxDialog(self.service, self)
        dlg.exec()
        self.refresh_all()
        return dlg

    def _open_quick_search(self) -> None:
        """Ctrl+Shift+Space: go to Folders with the cursor in its search box."""
        self.tabs.setCurrentIndex(0)
        self.folders_tab.focus_search()

    def complete_walkthrough(self) -> None:
        """Persist tutorial completion and smoothly hide the Home instructions block."""
        slide_toggle(
            self.instructions_widget,
            False,
            animate=not bool(os.environ.get("PYTEST_CURRENT_TEST")),
        )
        cfg = copy.deepcopy(self.service.config)
        if not cfg.tutorial_completed:
            cfg.tutorial_completed = True
            self._commit_config(cfg)
        self.header_mascot.celebrate()

    def open_walkthrough(self) -> None:
        """Launch the interactive 3-step onboarding walkthrough modal."""
        dlg = WalkthroughDialog(self.service.watch_root, self.service.config.hold_3mf_days, self)
        dlg.exec()
        chosen = dlg.selected_packs()
        if chosen:
            cfg = copy.deepcopy(self.service.config)
            added = sum(cfg.apply_template(key) for key in chosen)
            if added:
                self._commit_config(cfg)
        # Finished, skipped or closed with Esc: the tour has been seen either way.
        # Automatic sorting waits for this, so it must not stay pending forever.
        self.complete_walkthrough()

    def open_first_run_setup(self) -> bool:
        """First launch: open the Folders screen and offer the folders already in Downloads.

        Opening the app counts as the first run being seen, because automatic sorting
        waits for ``tutorial_completed``. Always returns True.
        """
        self.complete_walkthrough()
        self.tabs.setCurrentWidget(self.folders_tab)
        self.folders_tab.run_welcome(
            change_folder=self._welcome_change_folder,
            add_to_chrome=self.open_chrome_setup,
        )
        return True

    def _welcome_change_folder(self) -> str:
        """Welcome › Use a different folder: pick it and save it now. Returns the folder, or ''."""
        chosen = QFileDialog.getExistingDirectory(self, "Choose a folder to keep tidy", str(self.service.watch_root))
        if not chosen:
            return ""
        self._refresh_settings_fields()
        self.edit_watch_folder.setText(chosen)
        self._autosave_settings()
        return chosen

    def _maybe_show_first_run_walkthrough(self) -> None:
        if self._first_run_prompted or os.environ.get("PYTEST_CURRENT_TEST"):
            return
        if self._splash is not None:
            return  # asked again when the opening animation ends
        self._first_run_prompted = True
        if not self.service.config.tutorial_completed and self.isVisible():
            self.open_first_run_setup()

    def changeEvent(self, event) -> None:  # noqa: ANN001
        super().changeEvent(event)
        # Coming back to the window: look for folders made or removed meanwhile, in case
        # the watcher missed them.
        if event is not None and event.type() == QEvent.Type.ActivationChange and self.isActiveWindow():
            tab = getattr(self, "folders_tab", None)
            if tab is not None and shiboken6.isValid(tab) and tab.isVisible():
                tab.check_disk_folders()

    def showEvent(self, event) -> None:
        was_spontaneous = event.spontaneous() if event is not None else False
        super().showEvent(event)
        if not was_spontaneous:
            play_window_open_animation(self)
        if (
            not self._first_run_prompted
            and not self.service.config.tutorial_completed
            and not os.environ.get("PYTEST_CURRENT_TEST")
        ):
            QTimer.singleShot(250, self._maybe_show_first_run_walkthrough)
        self.schedule_startup_repairs()

    def schedule_startup_repairs(self, delay_ms: int = 1200) -> None:
        """Run the one-time repairs once, shortly after start (also when started in the tray)."""
        if not getattr(self, "_repairs_started", False) and not os.environ.get("PYTEST_CURRENT_TEST"):
            self._repairs_started = True
            QTimer.singleShot(delay_ms, self.run_startup_repairs)

    def run_startup_repairs(self) -> None:
        """Run one-time repairs (missing type subfolders, own type folders) and say what changed."""
        from download_sorter import repairs

        cfg = self.service.config
        if not repairs.needs_any_repair(cfg):
            return

        def _done(res: dict[str, Any]) -> None:
            restored = list(res.get("restored") or [])
            own_types = list(res.get("own_types") or [])
            new_types = list(res.get("new_types") or [])
            cad_folded = list(res.get("cad_folded") or [])
            if not restored and not own_types and not new_types and not cad_folded:
                return
            self.refresh_all()
            if hasattr(self, "folders_tab"):
                QTimer.singleShot(0, self.folders_tab.refresh)
                QTimer.singleShot(0, self.folders_tab.scan_disk)
            if cad_folded and not restored and not own_types and not new_types:
                self._on_folders_notice(
                    "CAD files now go to your folders inside 3D Models (STEP, Fusion 360, SolidWorks). "
                    "The old CAD folder isn't used any more. No files were moved",
                    None,
                )
                return
            if not restored and not own_types:
                shown = " ".join(new_types[:4])
                more_types = f" and {len(new_types) - 4} more" if len(new_types) > 4 else ""
                self._on_folders_notice(f"New file types now go to your folders instead of Other: {shown}{more_types}", None)
                return
            if not restored:
                shown = " ".join(own_types[:4])
                self._on_folders_notice(f"{shown} files now go only to your own folder for them", None)
                return
            names = ", ".join(r.replace("\\", " › ") for r in restored[:3])
            more = f" and {len(restored) - 3} more" if len(restored) > 3 else ""
            text = f"Put back type folders an earlier version dropped ({names}{more}). No files were moved"
            self.banner.show_message(
                text,
                kind="info",
                action_text="Review files",
                action=lambda r=list(restored): self.offer_repair_moves(r),
                timeout_ms=15000,
            )
            self.lbl_footer.setText(text)

        self._run_service_action(
            lambda: self.service.run_startup_repairs(),
            _done,
            busy_text="Checking your folders…",
            finish_text="All folders checked",
            quiet=True,
        )

    def offer_repair_moves(self, restored: list[str]) -> None:
        """Preview the loose files that belong in the type folders a repair put back, then move them."""
        svc = self.service

        def _work() -> Any:
            return svc.plan_repair_moves(restored)

        def _done(plan: Any) -> None:
            if plan is None or not plan.moves:
                self._on_folders_notice("No loose files need to move into those folders.", None)
                return
            if not self.confirm_move_plan(plan, "type folders"):
                return

            def _run(report: Callable[[int, int, str], None]) -> dict[str, Any]:
                return svc.execute_move_plan(plan, on_progress=report, create_folders=False)

            def _moved(res: dict[str, Any]) -> None:
                n = int(res.get("moved_count", 0) or 0)
                self.refresh_all()
                if n:
                    self._on_folders_notice(
                        f"Moved {n} file{'s' if n != 1 else ''} into their type folders",
                        self._undo_batches_action([str(res.get("batch_id") or "")]),
                    )

            QTimer.singleShot(0, lambda: self._run_service_action(_run, _moved, busy_text="Moving files…", pass_progress=True, finish_text="Done"))

        self._run_service_action(_work, _done, busy_text="Checking your folders…", finish_text="Checked")

    # Narrow window: below the first width the Sorting switch drops its words.
    HEADER_COMPACT_WIDTH = 1000
    HEADER_TIGHT_WIDTH = 1000
    # Short window: Home hides its "How Download Sorter Works" card, and the
    # filename tester on Custom Rules hides its step-by-step list.
    HOME_INTRO_MIN_HEIGHT = 740
    TESTER_TRACE_MIN_HEIGHT = 700

    def _fit_to_window(self) -> None:
        width, height = self.width(), self.height()
        if hasattr(self, "lbl_status_badge"):
            # The green dot and the Auto-Sort button already say whether sorting is on.
            self.lbl_status_badge.setVisible(False)
            # The widths were tuned for 100% text; bigger text needs room sooner.
            compact, tight = scaled_px(self.HEADER_COMPACT_WIDTH), scaled_px(self.HEADER_TIGHT_WIDTH)
            # A narrow window keeps the switch and drops its words.
            self.lbl_sorting.setVisible(width >= compact)
            self.btn_file_held.set_collapsed(width < tight)
            for btn in (getattr(self, "btn_detox", None),):
                if btn is not None:
                    btn.set_collapsed(width < scaled_px(1200))
        if hasattr(self, "list_test_trace"):
            show_trace = height >= self.TESTER_TRACE_MIN_HEIGHT
            if self.list_test_trace.isHidden() == show_trace:
                self.list_test_trace.setVisible(show_trace)
                _relayout_up(self.list_test_trace)
        if hasattr(self, "frm_rule_suggestion"):
            self._place_rule_suggestion()
        if hasattr(self, "instructions_widget"):
            slide_anim = getattr(self.instructions_widget, "_motion_slide", None)
            if slide_anim is None or slide_anim.state() != QAbstractAnimation.State.Running:
                show_intro = self._show_home_intro()
                if self.instructions_widget.isHidden() == show_intro:
                    self.instructions_widget.setVisible(show_intro)
                    _relayout_up(self.instructions_widget)

    def _on_appearance_changed(self) -> None:
        """Settings > General > Appearance: switch now and save."""
        from download_sorter.ui import appearance

        appearance.set_preference(str(self.combo_appearance.currentData() or "system"))
        self._autosave_settings()
        self.update()

    def paintEvent(self, event) -> None:  # noqa: ANN001
        super().paintEvent(event)
        from download_sorter.ui import appearance

        if not appearance.is_space():
            return
        p = QPainter(self)
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            appearance.draw_stars(p, self.width(), self.height())
        finally:
            p.end()

    def _show_home_intro(self) -> bool:
        return not self.service.config.tutorial_completed and self.height() >= self.HOME_INTRO_MIN_HEIGHT

    def resizeEvent(self, event) -> None:  # noqa: ANN001
        super().resizeEvent(event)
        self._fit_to_window()
        if hasattr(self, "banner") and self.banner.isVisible():
            self.banner.place()
        if hasattr(self, "_confetti") and self._confetti.isVisible():
            self._confetti.setGeometry(self.rect())
        if hasattr(self, "_sorty_stage") and self._sorty_stage.isVisible():
            self._sorty_stage.setGeometry(self.rect())

    def closeEvent(self, event) -> None:
        self._preview_toast_mgr.close_all()
        super().closeEvent(event)

    # ------------------------------------------------------------------
    # Sorting Flow Integration (v4)
    # ------------------------------------------------------------------
    def _on_sorting_switch(self, on: bool) -> None:
        """The toolbar's Sorting switch: on sorts new downloads, off pauses."""
        if on == (not self.service.paused):
            return
        self._toggle_pause()

    def _show_watch_folder(self, folder: Path) -> None:
        """Name the watched folder in the toolbar; the full path is in its tooltip."""
        name = folder.name or str(folder)
        metrics = QFontMetrics(self.btn_watch_switcher.font())
        shown = metrics.elidedText(name, Qt.TextElideMode.ElideMiddle, scaled_px(180))
        self.btn_watch_switcher.setText(f"{shown}  ▾")
        self.btn_watch_switcher.setToolTip(
            f"{folder}\nOpen it, keep another folder tidy (like Desktop), or stop watching one"
        )

    def _open_watch_switcher_menu(self) -> None:
        """List the folders the app keeps tidy, and add or stop watching one."""
        menu = QMenu(self.btn_watch_switcher)
        primary = self.service.watch_root
        menu.addAction("Open in File Explorer").triggered.connect(lambda: self._open_path(primary))
        menu.addSeparator()
        head = menu.addAction("Keeping these folders tidy, with the same rules:")
        head.setEnabled(False)
        act_primary = menu.addAction(f"{primary.name or 'Downloads'}  (main)")
        act_primary.setToolTip(str(primary))
        act_primary.triggered.connect(lambda: self._open_path(primary))
        for raw in list(self.service.config.extra_watch_folders):
            p = Path(raw).expanduser()
            sub = menu.addMenu(p.name or raw)
            sub.setToolTipsVisible(True)
            sub.addAction("Open").triggered.connect(lambda _=False, q=p: self._open_path(q))
            sub.addAction("Stop watching").triggered.connect(lambda _=False, r=raw: self._stop_watching_folder(r))
        menu.addSeparator()
        menu.addAction("Watch another folder…").triggered.connect(self._watch_another_folder)
        menu.addAction("Change the main folder…").triggered.connect(self._open_watch_folder_setting)
        menu.addSeparator()
        menu.addAction("Show the guide").triggered.connect(self.open_walkthrough)
        menu.exec(self.btn_watch_switcher.mapToGlobal(self.btn_watch_switcher.rect().bottomLeft()))

    def _open_path(self, path: Path) -> None:
        if path.exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def _watch_another_folder(self, chosen: str = "") -> None:
        if not chosen:
            chosen = QFileDialog.getExistingDirectory(self, "Choose a folder to keep tidy", str(Path.home()))
        chosen = str(chosen or "").strip()
        if not chosen:
            return
        cfg = copy.deepcopy(self.service.config)
        known = {str(Path(x).expanduser()).lower() for x in cfg.extra_watch_folders}
        known.add(str(self.service.watch_root).lower())
        if str(Path(chosen).expanduser()).lower() in known:
            self.banner.show_message(f"{Path(chosen).name} is already kept tidy.", kind="info", timeout_ms=3600)
            return
        cfg.extra_watch_folders = [*cfg.extra_watch_folders, chosen]
        self._commit_config(cfg)
        self.banner.show_message(f"Now keeping {Path(chosen).name or chosen} tidy too.", kind="success", timeout_ms=4200)

    def _stop_watching_folder(self, raw: str) -> None:
        cfg = copy.deepcopy(self.service.config)
        cfg.extra_watch_folders = [x for x in cfg.extra_watch_folders if x != raw]
        self._commit_config(cfg)
        self.banner.show_message(
            f"Stopped watching {Path(raw).name or raw}. Its files were not touched.", kind="info", timeout_ms=4200
        )

    def _open_watch_folder_setting(self) -> None:
        idx = self.tabs.indexOf(self._settings_tab)
        self.tabs.setCurrentIndex(max(0, idx))
        self.edit_watch_folder.setFocus()

    def _on_activity_trace_row(self, index) -> None:  # noqa: ANN001
        row = index.row()
        moves = self.service.db.list_active_moves(limit=150)
        if 0 <= row < len(moves):
            rec = moves[row]
            self.folders_tab.trace_from_activity(str(rec["filename"]), str(rec.get("source_url") or ""))
            self.tabs.setCurrentWidget(self.folders_tab)

    def _on_sim_trace_row(self, index) -> None:  # noqa: ANN001
        row = index.row()
        item = self.tbl_sim.item(row, 0)
        if item is None:
            return
        raw_path = item.data(Qt.ItemDataRole.UserRole)
        if raw_path:
            p = Path(str(raw_path))
            if p.is_file():
                from download_sorter.router import read_zone_url

                self.folders_tab.trace_from_activity(p.name, read_zone_url(p))
                self.tabs.setCurrentWidget(self.folders_tab)
                return
        self.folders_tab.trace_from_activity(item.text(), "")
        self.tabs.setCurrentWidget(self.folders_tab)

    def _on_flow_config_committed(self, cfg: Config) -> None:
        self._commit_config(cfg)
        if cfg.auto_align_existing and not cfg.paused and not os.environ.get("PYTEST_CURRENT_TEST"):
            QTimer.singleShot(150, self._on_sort_now)

    def _on_flow_teach_move(self, src_path: Path, dest_relpath: str) -> None:
        if not src_path.is_file():
            return
        self._on_refile([src_path], dest_relpath, "", ask=False)

    def _on_refile(self, paths: list, dest: str, from_dest: str = "", *, ask: bool = True) -> None:
        """Move files (loose or already sorted) to ``dest`` as one batch with Undo.

        After one file moves, ask whether to remember the fix as a rule.
        """
        files = [Path(p) for p in paths if p]
        if not files or not dest:
            return
        leaf = dest.replace("/", "\\").strip("\\").split("\\")[-1]
        url = ""
        if len(files) == 1:
            for rec in self.service.db.list_active_moves(limit=400):
                if str(rec.get("dest_path")) == str(files[0]):
                    url = str(rec.get("source_url") or "")
                    break

        def _done(res: dict[str, Any]) -> None:
            n = int(res.get("moved_count", 0) or 0)
            self.refresh_all()
            if hasattr(self, "folders_tab"):
                QTimer.singleShot(0, self.folders_tab.scan_disk)
            if not n:
                self.banner.show_message(
                    "That file could not be moved. It may be open in another app, or already there.", kind="warning"
                )
                return
            what = files[0].name if n == 1 and len(files) == 1 else f"{n} files"
            self._on_folders_notice(f"Moved {what} to {leaf}", self._undo_batches_action([str(res["batch_id"])]))
            if ask and len(files) == 1 and not os.environ.get("PYTEST_CURRENT_TEST"):
                QTimer.singleShot(0, lambda: self.ask_to_remember_fix(files[0].name, from_dest, dest, url))

        self._run_service_action(
            lambda report: self.service.refile(files, dest, on_progress=report),
            _done,
            busy_text="Moving…",
            pass_progress=True,
            finish_text="Moved",
        )

    def similar_recent_moves(self, opt: object, dest: str) -> list[Path]:
        """Recently sorted files the new rule matches that sit somewhere other than ``dest``."""
        from download_sorter import fixes

        root = self.service.watch_root
        parts = [x for x in dest.replace("\\", "/").split("/") if x]
        want = root.joinpath(*parts).resolve() if parts else None
        out: list[Path] = []
        seen: set[str] = set()
        for rec in self.service.db.list_active_moves(limit=400):
            path = Path(str(rec.get("dest_path") or ""))
            key = str(path).lower()
            if key in seen or not path.is_file():
                continue
            seen.add(key)
            try:
                if want is not None and path.resolve().parent == want:
                    continue
            except OSError:
                continue
            if fixes.option_matches(opt, path.name, str(rec.get("source_url") or "")):
                out.append(path)
        return out

    def ask_to_remember_fix(self, filename: str, from_dest: str, dest: str, source_url: str = "") -> None:
        from download_sorter.ui.folders.tidy_review import FixAskDialog

        found: dict[str, list[Path]] = {}

        def _similar(opt: object, d: str) -> list[str]:
            found["paths"] = [p for p in self.similar_recent_moves(opt, d) if p.name != filename]
            return [p.name for p in found["paths"]]

        dlg = FixAskDialog(
            filename,
            from_dest,
            dest,
            source_url=source_url,
            save_rule=self.folders_tab.save_fix_rule,
            find_similar=_similar,
            parent=self,
        )
        dlg.exec()
        if dlg.similar_accepted and found.get("paths"):
            QTimer.singleShot(0, lambda: self._on_refile(found["paths"], dest, ask=False))

    def _activity_move_menu(self, path: Path, from_dest: str, button: QWidget) -> None:
        from download_sorter.ui.folders.tidy_review import folder_menu

        menu = folder_menu(self, self.folders_tab.move_targets(), from_dest, lambda d: self._on_refile([path], d, from_dest))
        menu.exec(button.mapToGlobal(button.rect().bottomLeft()))

    def _on_folders_notice(self, text: str, undo: object) -> None:
        if callable(undo):
            self.banner.show_message(text, kind="success", action_text="Undo", action=undo, timeout_ms=7000)
        else:
            self.banner.show_message(text, kind="info", timeout_ms=4200)
        self.lbl_footer.setText(text)

    def _run_folder_disk_change(self, change: object) -> None:
        """Move files on disk after a folder edit, then tie the moves to that edit's Undo.

        Files are moved, never deleted, and every move is recorded. A project folder
        moves as one piece and its new settings are saved only once it has moved (or
        there was nothing on disk to move). Filling a folder is planned first and the
        plan is shown before anything moves; only the approved plan runs. All disk
        work runs off the GUI thread.
        """
        if self._action_running:
            # Another file action is still running: try again shortly instead of dropping it.
            tries = int(getattr(change, "_retries", 0) or 0)
            if tries < 40:
                try:
                    change._retries = tries + 1  # type: ignore[attr-defined]
                except Exception:
                    pass
                QTimer.singleShot(750, lambda c=change: self._run_folder_disk_change(c))
            else:
                logging.warning("Folder change on disk was skipped: another action kept running")
                self._settle_folder_op(change, [], committed=not getattr(change, "project_move", None))
                self.banner.show_message("Those files were not moved: another action kept running.", kind="warning")
            return
        moves = list(getattr(change, "disk_moves", []) or [])
        removals = list(getattr(change, "disk_removals", []) or [])
        project_move = getattr(change, "project_move", None)
        fills = list(change.all_fill_paths()) if hasattr(change, "all_fill_paths") else []
        if not fills and getattr(change, "fill_path", ""):
            fills = [str(change.fill_path)]
        fill_from = list(getattr(change, "fill_from", []) or [])
        approved = getattr(change, "approved_plan", None)
        root = self.service.watch_root
        svc = self.service

        def _work(report: Callable[[int, int, str], None]) -> dict[str, Any]:
            out: dict[str, Any] = {"batches": [], "moved": 0, "project": None, "plan": None, "error": ""}
            try:
                if project_move:
                    old, new = project_move
                    res = svc.relocate_project_folder(old, new)
                    out["project"] = res
                    if res.get("status") == "occupied":
                        parts = [x for x in str(new).replace("/", "\\").split("\\") if x]
                        target = root.joinpath(*parts)
                        try:
                            out["existing_files"] = sorted(
                                (e.name for e in target.iterdir() if e.is_file()), key=str.lower
                            )[:6]
                        except OSError:
                            out["existing_files"] = []
                        return out
                    if res.get("status") not in ("moved", "missing"):
                        return out
                    if res.get("batch_id"):
                        out["batches"].append(str(res["batch_id"]))
                for old, new in moves:
                    if not root.joinpath(*[x for x in str(old).replace("/", "\\").split("\\") if x]).is_dir():
                        continue
                    res = svc.merge_folders_on_disk(old, new, on_progress=report)
                    out["moved"] += int(res.get("moved_count", 0))
                    if res.get("batch_id"):
                        out["batches"].append(str(res["batch_id"]))
                for old, target in removals:
                    if not root.joinpath(*[x for x in str(old).replace("/", "\\").split("\\") if x]).is_dir():
                        continue
                    res = svc.evacuate_or_remove_folder_on_disk(old, target if target else "", on_progress=report)
                    out["moved"] += int(res.get("moved_count", 0))
                    if res.get("batch_id"):
                        out["batches"].append(str(res["batch_id"]))
                if fills and approved is None:
                    cfg = getattr(change, "config", None) if project_move else None
                    out["plan"] = svc.plan_fill(fills, also_from=fill_from, cfg=cfg)
            except Exception as exc:  # noqa: BLE001 - reported, and the edit's Undo stays correct
                logging.exception("Folder change on disk failed")
                out["error"] = str(exc)
            return out

        def _done(res: dict[str, Any]) -> None:
            proj = res.get("project")
            if proj is not None:
                status = str(proj.get("status") or "")
                if status not in ("moved", "missing"):
                    self._settle_folder_op(change, [], committed=False)
                    self._project_move_refused(change, status, proj, list(res.get("existing_files") or []))
                    self.refresh_all()
                    return
                # The folder moved (or there was none yet): now the settings may change.
                op_id = getattr(change, "op_id", "")
                self._commit_config(change.config)
                message = getattr(change, "message", "") or "Done"
                if hasattr(self, "folders_tab"):
                    self.folders_tab.refresh()
                    self._on_folders_notice(message, self.folders_tab.undo_for(op_id))
            if res.get("error"):
                self.banner.show_message(f"Some files were not moved: {res['error']}", kind="warning")
            plan = approved if approved is not None else res.get("plan")
            batches = list(res.get("batches") or [])
            if fills and plan is not None:
                self._settle_folder_op(change, batches, committed=True, still_pending=True)
                QTimer.singleShot(0, lambda: self._confirm_and_run_plan(change, plan, fills, batches, approved is not None))
                return
            self._settle_folder_op(change, batches, committed=True)
            self.refresh_all()
            if hasattr(self, "folders_tab"):
                QTimer.singleShot(0, self.folders_tab.scan_disk)

        busy = "Finding files that belong here…" if fills and not (moves or removals or project_move) else "Moving files…"
        self._run_service_action(_work, _done, busy_text=busy, pass_progress=True, finish_text="Done")

    def _settle_folder_op(self, change: object, batches: list[str], *, committed: bool, still_pending: bool = False) -> None:
        op_id = getattr(change, "op_id", "")
        if not op_id or not hasattr(self, "folders_tab"):
            return
        op = self.folders_tab.operation(op_id)
        if op is None:
            return
        if still_pending:
            op.batches = [b for b in batches if b]
            return
        self.folders_tab.operation_settled(op_id, batches, committed=committed)

    def _project_move_refused(self, change: object, status: str, res: dict[str, Any], files: list[str]) -> None:
        old, new = getattr(change, "project_move", ("", ""))
        leaf = str(old).replace("/", "\\").split("\\")[-1]
        if status == "occupied" and hasattr(self, "folders_tab"):
            self.folders_tab.show_archive_conflict(str(old), str(new), files)
            return
        if status == "locked":
            locked = Path(str(res.get("locked_file") or "")).name
            what = f"“{locked}”" if locked else "A file in it"
            self.banner.show_message(
                f"{leaf} did not move: {what} is open in another program. Close it and try again.", kind="warning"
            )
            return
        self.banner.show_message(f"{leaf} did not move. Nothing was changed.", kind="warning")

    def confirm_move_plan(self, plan: Any, target: str) -> bool:
        """Show the plan and return True when the person agrees. Tests replace this."""
        from download_sorter.ui.folders.move_preview import MovePreviewDialog

        dlg = MovePreviewDialog(plan, target, self, default_folder=self.service.config.default_folder)
        return dlg.exec() == QDialog.DialogCode.Accepted

    def _confirm_and_run_plan(
        self, change: object, plan: Any, fills: list[str], batches: list[str], pre_approved: bool
    ) -> None:
        """Ask about the planned moves (unless the person already approved them), then run them."""
        from download_sorter.move_plan import MovePlan

        target = fills[0] if fills else ""
        go = plan
        if plan.moves and not pre_approved:
            if not self.confirm_move_plan(plan, target):
                go = MovePlan(root=plan.root, folders=list(plan.folders))  # make the folder, move nothing
        elif not plan.moves:
            go = MovePlan(root=plan.root, folders=list(plan.folders))
        svc = self.service

        def _work(report: Callable[[int, int, str], None]) -> dict[str, Any]:
            try:
                return svc.execute_move_plan(go, on_progress=report)
            except Exception as exc:  # noqa: BLE001
                logging.exception("Planned moves failed")
                return {"moved_count": 0, "batch_id": "", "skipped": [], "error": str(exc)}

        def _done(res: dict[str, Any]) -> None:
            all_batches = [*batches, str(res.get("batch_id") or "")]
            op_id = getattr(change, "op_id", "")
            self._settle_folder_op(change, all_batches, committed=True)
            self.refresh_all()
            if hasattr(self, "folders_tab"):
                QTimer.singleShot(0, self.folders_tab.scan_disk)
            n = int(res.get("moved_count", 0) or 0)
            skipped = list(res.get("skipped") or [])
            leaf = target.replace("/", "\\").split("\\")[-1] if target else "Downloads"
            undo = self.folders_tab.undo_for(op_id) if (op_id and hasattr(self, "folders_tab")) else None
            if n:
                text = f"Moved {n} file{'s' if n != 1 else ''} into “{leaf}”"
                if len(fills) > 1:
                    text = f"Made {len(fills)} folders and moved {n} file{'s' if n != 1 else ''} into them"
                if skipped:
                    text += f". {len(skipped)} stayed where they were because they changed or went away."
                self._on_folders_notice(text, undo)
            elif skipped:
                self._on_folders_notice(
                    f"No files moved: {len(skipped)} changed or went away after the preview.", None
                )
            elif not getattr(change, "message", "") and not plan.moves:
                self._on_folders_notice(f"“{leaf}” is ready in Downloads", None)

        self._run_service_action(_work, _done, busy_text="Moving files…", pass_progress=True, finish_text="Done")

    def _undo_batches_action(self, batches: list[str], label: str = "") -> Callable[[], None]:
        """An Undo bound to exactly these move batches (nothing else is touched)."""
        fixed = [b for b in batches if b]
        return lambda: self._undo_batches(fixed, label)

    def _undo_batches(self, batches: list[str], label: str = "", on_finished: Callable[[dict[str, Any]], None] | None = None) -> None:
        from download_sorter.fs_ops import undo_batch

        todo = list(reversed([b for b in batches if b]))
        if not todo:
            return
        db = self.service.db

        def _work(report: Callable[[int, int, str], None]) -> dict[str, Any]:
            restored = 0
            remaining: list[str] = []
            locked: list[str] = []
            blocked: list[str] = []
            unreachable: list[str] = []
            for bid in todo:
                res = undo_batch(db, bid, on_progress=report)
                restored += int(res.get("restored", 0) or 0)
                locked += list(res.get("locked_files") or [])
                blocked += list(res.get("blocked") or [])
                unreachable += list(res.get("unreachable") or [])
                if int(res.get("remaining", 0) or 0):
                    remaining.append(bid)
            return {
                "restored": restored, "remaining": remaining, "locked": locked, "blocked": blocked,
                "unreachable": unreachable,
            }

        def _done(res: dict[str, Any]) -> None:
            self.refresh_all()
            if hasattr(self, "folders_tab"):
                QTimer.singleShot(0, self.folders_tab.scan_disk)
            n = int(res.get("restored", 0) or 0)
            left = list(res.get("remaining") or [])
            stuck = len(res.get("locked") or []) + len(res.get("blocked") or [])
            unplugged = unplugged_sentence(list(res.get("unreachable") or []))
            if left:
                text = f"Put back {n} item{'s' if n != 1 else ''}."
                if stuck or not unplugged:
                    text += f" {stuck or 'Some'} could not go back yet"
                    text += " (open in another program, or their old place is taken). Try again when ready."
                if unplugged:
                    text += f" {unplugged}"
                self.banner.show_message(
                    text, kind="warning", action_text="Try again", action=self._undo_batches_action(list(reversed(left)), label), timeout_ms=12000
                )
            elif n:
                self._on_folders_notice(f"Put back {n} item{'s' if n != 1 else ''}", None)
            if on_finished is not None:
                on_finished(res)

        self._run_service_action(_work, _done, busy_text="Putting files back…", pass_progress=True, finish_text="Undone")

    def _open_new_advanced_rule(self, folder_path: str) -> None:
        rule = Rule(id=f"rule_{uuid.uuid4().hex[:8]}", name=folder_path.split("\\")[-1] or "New rule", destination=folder_path)
        dlg = RuleEditorDialog(rule, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            cfg = copy.deepcopy(self.service.config)
            cfg.rules.insert(0, dlg.build_rule())
            self._commit_config(cfg)

    def _on_flow_action(self, action: str, arg: str) -> None:
        if action == "folders:undo_op":
            op = self.folders_tab.operation(arg) if hasattr(self, "folders_tab") else None
            if op is not None and op.batches:
                self._undo_batches(list(op.batches), op.message)
        elif action == "folders:new_advanced_rule" and arg:
            self._open_new_advanced_rule(arg)
        elif action == "accept_suggestion":
            sugg = self._suggestion_by_key(arg)
            if sugg is not None:
                self._accept_rule_suggestion_dict(sugg)
        elif action == "dismiss_suggestion":
            self._dismiss_rule_suggestion_dict(self._suggestion_by_key(arg))
        elif action == "open_full_rule_editor" and arg:
            for idx, r in enumerate(self.service.config.rules):
                if r.id == arg:
                    dlg = RuleEditorDialog(r, parent=self)
                    if dlg.exec() == QDialog.DialogCode.Accepted:
                        cfg = copy.deepcopy(self.service.config)
                        cfg.rules[idx] = dlg.build_rule()
                        self._commit_config(cfg)
                    break
        elif action == "open_prefs_section":
            self.tabs.setCurrentWidget(self._settings_tab)
            if hasattr(self, "select_preferences_section"):
                self.select_preferences_section(arg or "sorting")
        elif action == "tree:open_explorer" and arg:
            target = self.service.watch_root / arg.replace("/", "\\").strip("\\")
            if target.exists() and sys.platform == "win32" and hasattr(os, "startfile"):
                os.startfile(str(target))

    def create_folder(self, parent_hint: str = "", parent_widget: QWidget | None = None) -> str | None:
        """Ask for a folder name, add it, and return its path (None when cancelled)."""
        from download_sorter import folder_designer as fd
        from download_sorter.ui.folders.folders_tab import NameDialog

        arch = fd.working_architecture(self.service.config)
        where = parent_hint.split("\\")[-1] if parent_hint else "Downloads"
        dlg = NameDialog(
            "New folder",
            lambda text: fd.check_folder_name(arch, text, parent_hint),
            hint=f"It goes inside {where}.",
            parent=parent_widget or self,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return None
        try:
            change = fd.add_folder(copy.deepcopy(self.service.config), dlg.value(), parent_hint)
        except fd.DesignerError as exc:
            self.banner.show_message(str(exc), kind="warning")
            return None
        self._commit_config(change.config)
        self._run_folder_disk_change(change)
        return change.selected_path or None

