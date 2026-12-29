"""The Settings tab: one page per section, a search box, and a form that saves itself.

The window builds this the first time Settings opens. Every change saves by itself, so
there is no Save button: ``_settings_form_config`` reads the controls into a config, and
``_save_settings_form`` hands it to the window.
"""

from __future__ import annotations

import copy
import os
from pathlib import Path
import sys
from typing import TYPE_CHECKING

import shiboken6
from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QStackedWidget,
    QToolButton,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from download_sorter import claude_setup
from download_sorter.about import __version__
from download_sorter.chrome_bridge import (
    EXTENSION_ID as CHROME_EXTENSION_ID,
    find_extension_dir,
    is_chrome_host_registered,
)
from download_sorter.chrome_setup import is_extension_connected
from download_sorter.config import Config, display_watch_folder, export_setup_file, stored_watch_folder
from download_sorter.quick_switcher import normalize_hotkey, parse_hotkey
from download_sorter.sorty_skins import ALL_EGGS, STAR_EGG, space_theme_unlocked
from download_sorter.ui import appearance
from download_sorter.ui.folders.places import InboxDaysSpin
from download_sorter.ui.motion import (
    InteractiveRibbonBtn,
    flash_routed_widget,
    make_badge as _make_badge,
    make_icon_tile,
    make_vector_icon,
)
from download_sorter.ui.rules_page import RulesPage
from download_sorter.ui.settings_search import SettingsEntry, match_settings
from download_sorter.ui.settings_widgets import DependentSubGroup, MacToggle, SettingCard, SettingRow
from download_sorter.ui.skin_picker import SkinPicker
from download_sorter.ui.text_scale import scaled_px
from download_sorter.ui.uninstall_dialog import UninstallDialog
from download_sorter.ui.workers import run_async
from download_sorter.store_edition import is_store_install
from download_sorter.uninstall import find_uninstaller, start_uninstaller
from download_sorter.windows_integration import (
    is_context_menu_enabled,
    is_startup_enabled,
    is_startup_turned_off_in_windows,
    set_context_menu_enabled,
    set_startup_enabled,
)

if TYPE_CHECKING:
    from download_sorter.ui.main_window import MainWindow

# Key, name, icon and icon colour of each section, in the order the sidebar lists them.
# "custom" (Customization) stays hidden until the first Easter egg is found.
SECTIONS = (
    ("general", "General", "settings", "#8E8E93"),
    ("sorting", "Sorting", "folder", "#0A84FF"),
    ("rules", "Rules and projects", "rules", "#AF52DE"),
    ("special", "ZIP and 3D files", "archive", "#C76A00"),
    ("alerts", "Alerts and shortcuts", "bell", "#E0352B"),
    ("chrome", "Chrome", "globe", "#1F9D45"),
    ("claude", "Claude connection", "bolt", "#C15F3C"),
    ("backup", "Backup and updates", "refresh", "#3A7BD5"),
    ("custom", "Customization", "star", "#FF375F"),
)


def _refresh_style(widget: QWidget) -> None:
    """Draw ``widget`` again after a property its style depends on changed."""
    widget.style().unpolish(widget)
    widget.style().polish(widget)


def _make_scroll_page(title: str, subtitle: str) -> tuple[QScrollArea, QVBoxLayout]:
    """One settings page: a title, a line under it, and room for cards that scrolls."""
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


class SettingsTab(QWidget):
    """Settings, with a sidebar of sections on the left and the open one on the right."""

    # Said instead of the usual warning when this copy may not change Windows (a try-out).
    startup_problem = ""

    # Older names for sections, still used by links elsewhere in the app.
    _PREFS_SECTION_ALIASES = {
        "notifications": "alerts",
        "advanced": "backup",
        "holds": "special",
        "browser": "chrome",
    }

    def __init__(self, win: MainWindow) -> None:
        super().__init__()
        self.win = win
        self.service = win.service
        self.setObjectName("PreferencesRoot")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._prefs_titles = {key: label for key, label, _icon, _tile in SECTIONS}
        self._prefs_nav_buttons: dict[str, QPushButton] = {}
        self._settings_result_buttons: list[QPushButton] = []

        self._prefs_scrolls: dict[str, QScrollArea] = {
            "general": self._general_page(),
            "sorting": self._sorting_page(),
            "rules": self._rules_page(),
            "special": self._special_page(),
            "alerts": self._alerts_page(),
            "chrome": self._chrome_page(),
            "claude": self._claude_page(),
            "backup": self._backup_page(),
            "custom": self._custom_page(),
        }
        self._prefs_search_page = self._search_page()
        self._prefs_stack = QStackedWidget()
        for page in (*self._prefs_scrolls.values(), self._prefs_search_page):
            self._prefs_stack.addWidget(page)

        root = QHBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(14)
        root.addWidget(self._sidebar())
        root.addWidget(self._prefs_stack, 1)

        self.refresh()
        self._save_changes_as_they_happen()
        self.select_preferences_section("general")

    # ------------------------------------------------------------------
    # The sidebar: search box, one row per section, and a quiet "saved" note
    # ------------------------------------------------------------------
    def _sidebar(self) -> QFrame:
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
        for tool_btn in self.edit_settings_search.findChildren(QToolButton):
            action = tool_btn.defaultAction()
            is_clear = action is not None and action.objectName() == "_q_qlineeditclearaction"
            tool_btn.setAccessibleName("Clear search" if is_clear else "Search")
            tool_btn.setToolTip("Clear search" if is_clear else "Search settings")
        self.edit_settings_search.textChanged.connect(self._on_settings_search)
        sb_layout.addWidget(self.edit_settings_search)
        sb_layout.addSpacing(6)

        for key, label, icon_name, tile in SECTIONS:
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
        self._prefs_saved_timer.timeout.connect(lambda: self.show_saved(False))
        self.show_saved(False)
        return sidebar

    def _save_changes_as_they_happen(self) -> None:
        # Switches save on click (programmatic setChecked is unaffected).
        for sw in (
            self.chk_auto_sort,
            self.chk_auto_align_existing,
            self.chk_sort_subfolders,
            self.chk_type_subfolders,
            self.chk_zip_peek,
            self.chk_hold_3mf,
            self.chk_adobe,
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

    # ------------------------------------------------------------------
    # The pages
    # ------------------------------------------------------------------
    def _general_page(self) -> QScrollArea:
        """General: the main switch, which folders, and Windows start-up."""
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
        # Nothing to remove until a folder in the list is picked.
        btn_remove_extra.setEnabled(False)
        self.list_extra_folders.itemSelectionChanged.connect(
            lambda: btn_remove_extra.setEnabled(bool(self.list_extra_folders.selectedItems()))
        )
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
        return page_general

    def _sorting_page(self) -> QScrollArea:
        """Sorting: where files go and when they move."""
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

        card_adobe = SettingCard("Adobe projects")
        self.chk_adobe = MacToggle()
        card_adobe.add_row(
            SettingRow(
                "Leave files your projects use where they are",
                "Premiere Pro and After Effects lose a clip when it moves. Your projects are only read, never changed.",
                controls=self.chk_adobe,
                search_words="adobe premiere pro after effects video media offline missing project prproj aep",
            )
        )
        lay_sort.addWidget(card_adobe)
        lay_sort.addStretch(1)
        return page_sorting

    def _rules_page(self) -> QScrollArea:
        """Rules and projects."""
        page_rules, lay_rules = _make_scroll_page(
            "Rules and projects",
            "Projects are checked first, then your rules, then the file type.",
        )
        self.rules_page = RulesPage(
            lambda: self.service.config,
            lambda cfg, msg: self.win.folders_tab.commit(cfg, msg),
            folders=lambda: self.win.folders_tab.move_targets(),
            loose_names=lambda: [c.filename for c in getattr(self.win.folders_tab, "_loose", [])],
            open_editor=lambda rid: self.win._on_flow_action("open_full_rule_editor", rid),
        )
        lay_rules.addWidget(self.rules_page)
        lay_rules.addStretch(1)
        return page_rules

    def _special_page(self) -> QScrollArea:
        """ZIP and 3D files (all optional)."""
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
        return page_special

    def _alerts_page(self) -> QScrollArea:
        """Alerts and shortcuts."""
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
        self.btn_preview_ribbon = InteractiveRibbonBtn("Show a sample")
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
        return page_alerts

    def _chrome_page(self) -> QScrollArea:
        """Chrome."""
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
        self.btn_add_to_chrome.clicked.connect(self.win.open_chrome_setup)
        self.btn_chrome_guide = InteractiveRibbonBtn("Picture guide", make_vector_icon("help", "#69E6AD", 14))
        self.btn_chrome_guide.setToolTip("Step-by-step pictures of adding the extension by hand")
        self.btn_chrome_guide.clicked.connect(self.win.open_chrome_walkthrough)
        self.btn_open_chrome_ext = InteractiveRibbonBtn("Extension folder", make_vector_icon("folder", "#F5F5F7", 13))
        self.btn_open_chrome_ext.setObjectName("GhostButton")
        self.btn_open_chrome_ext.setToolTip("Open the folder Chrome asks for when you add the extension by hand")
        self.btn_open_chrome_ext.clicked.connect(self._on_open_chrome_extension)
        chrome_row.addWidget(self.btn_add_to_chrome)
        chrome_row.addWidget(self.btn_chrome_guide)
        chrome_row.addWidget(self.btn_open_chrome_ext)
        chrome_row.addStretch(1)
        chrome_col.addLayout(chrome_row)

        self.lbl_chrome_hint = QLabel()
        self._write_chrome_hint()
        self.lbl_chrome_hint.setObjectName("MutedText")
        self.lbl_chrome_hint.setWordWrap(True)
        self.lbl_chrome_hint.setOpenExternalLinks(False)
        self.lbl_chrome_hint.linkActivated.connect(lambda _href: self.win.open_chrome_walkthrough())
        chrome_col.addWidget(self.lbl_chrome_hint)
        card_chrome.add_row(chrome_body)
        lay_chrome.addWidget(card_chrome)
        lay_chrome.addStretch(1)
        return page_chrome

    def _claude_page(self) -> QScrollArea:
        """Claude connection (off until turned on; every change waits for an OK)."""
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
        return page_claude

    def _backup_page(self) -> QScrollArea:
        """Backup and updates."""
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
        self.btn_settings_guide.clicked.connect(self.win.open_walkthrough)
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
        if is_store_install():
            # The Store updates this copy. The controls stay built because the form reads them.
            for control in (self.btn_check_updates, self.chk_check_updates):
                control.setParent(card_updates)
                control.hide()
            card_updates.add_row(
                SettingRow(
                    "Updates come from the Microsoft Store",
                    "Windows installs new versions for you.",
                    search_words="update version store",
                )
            )
        else:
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
        self.btn_carry_over_settings.clicked.connect(self.win.open_carry_over_dialog)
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
                "This copy came from the Microsoft Store. Remove it from Installed apps in Windows Settings."
                if is_store_install()
                else "Only the installed app can uninstall itself. This copy was not set up with the installer."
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
        return page_backup

    def _custom_page(self) -> QScrollArea:
        """Customization (hidden until the first Easter egg is found)."""
        page_custom, lay_custom = _make_scroll_page(
            "Customization",
            "You found a secret, so Sorty has something new to wear.",
        )
        self.lbl_eggs_count = QLabel()
        self.lbl_eggs_count.setStyleSheet("color: #FFD60A; font-size: 12px; font-weight: 600; background: transparent;")
        card_look = SettingCard("Sorty's look", header_right_widget=self.lbl_eggs_count)
        self.skin_picker = SkinPicker()
        self.skin_picker.skin_chosen.connect(self.win._wear_sorty_skin)
        self.skin_picker.star_clicked.connect(lambda: self.win.play_sorty_egg(STAR_EGG))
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
        return page_custom

    def _search_page(self) -> QScrollArea:
        """Search results (shown while the search box has text)."""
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
        return page_search

    # ------------------------------------------------------------------
    # Which section shows
    # ------------------------------------------------------------------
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
            self.win._save_sorty_prefs(customization_seen=True)

    def current_preferences_section(self) -> str:
        """The section on screen, or "search" while search results show."""
        page = self._prefs_stack.currentWidget()
        for key, scroll in self._prefs_scrolls.items():
            if scroll is page:
                return key
        return "search"

    def refresh_customization(self) -> None:
        """Show Customization once a secret is found, with the look Sorty wears now."""
        cfg = self.service.config
        unlocked = bool(cfg.found_eggs)
        self._prefs_nav_keys = tuple(k for k in self._prefs_scrolls if k != "custom" or unlocked)
        self._prefs_nav_buttons["custom"].setVisible(unlocked)
        self.lbl_custom_new.setVisible(unlocked and not cfg.customization_seen)
        self.skin_picker.set_state(cfg.found_eggs, cfg.sorty_skin, cfg.skin_hints)
        self.chk_skin_hints.setChecked(cfg.skin_hints)
        self._offer_space_appearance(space_theme_unlocked(cfg.found_eggs))
        self.lbl_eggs_count.setText(f"{len(cfg.found_eggs)} of {len(ALL_EGGS)} secrets found")

    def _offer_space_appearance(self, unlocked: bool) -> None:
        """Settings > General > Appearance gets a Space choice once its secret is found."""
        at = self.combo_appearance.findData("space")
        if unlocked and at < 0:
            self.combo_appearance.addItem("Space", "space")
        elif not unlocked and at >= 0:
            self.combo_appearance.removeItem(at)
        want = self.combo_appearance.findData(self.service.config.appearance)
        if want >= 0 and want != self.combo_appearance.currentIndex():
            self.combo_appearance.setCurrentIndex(want)

    def _on_skin_hints_toggled(self) -> None:
        self.win._save_sorty_prefs(skin_hints=self.chk_skin_hints.isChecked())

    def _write_chrome_hint(self) -> None:
        # Colours inside a label's text don't follow light and dark by themselves.
        grey, link, faint = appearance.c("#AEAEB2"), appearance.c("#4DA3FF"), appearance.c("#8E8E93")
        self.lbl_chrome_hint.setText(
            f'<span style="color: {grey};">One click gets everything ready and opens Chrome. '
            "Chrome then asks you to turn on Developer mode and drop in the folder.</span>  "
            f'<a href="guide" style="color: {link}; text-decoration: none;"><b>Show me with pictures →</b></a>  '
            f'<span style="color: {faint};">(Extension ID: {CHROME_EXTENSION_ID})</span>'
        )

    def _on_appearance_changed(self) -> None:
        """Settings > General > Appearance: switch now and save."""
        appearance.set_preference(str(self.combo_appearance.currentData() or "system"))
        self._write_chrome_hint()
        self._autosave_settings()
        self.win.update()

    # ------------------------------------------------------------------
    # Search
    # ------------------------------------------------------------------
    def _settings_search_entries(self) -> list[SettingsEntry]:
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

    # ------------------------------------------------------------------
    # The form: show what is saved, and save what changed
    # ------------------------------------------------------------------
    def refresh(self) -> None:
        """Show what is saved now, rules and projects included."""
        self.rules_page.refresh()
        self._refresh_settings_fields()
        self._write_chrome_hint()  # its colours follow light and dark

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
        self.refresh_customization()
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
        self.chk_adobe.setChecked(cfg.protect_adobe_projects)
        self.spin_hold_days.setValue(max(1, int(cfg.hold_3mf_days)))
        self.spin_hold_days.setEnabled(cfg.hold_3mf_enabled)
        self.chk_auto_unzip_all.setChecked(bool(cfg.auto_unzip_all))
        self.chk_zip_keep_original.setChecked(bool(cfg.zip_keep_original))
        self.chk_zip_keep_original.setEnabled(bool(cfg.auto_unzip_all))
        self.chk_startup.setChecked(is_startup_enabled())
        self.chk_context_menu.setChecked(is_context_menu_enabled())
        self.refresh_chrome_status()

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
        if not shiboken6.isValid(self.chk_auto_sort):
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
        cfg.protect_adobe_projects = self.chk_adobe.isChecked()
        cfg.hold_3mf_days = int(self.spin_hold_days.value())
        cfg.auto_unzip_all = self.chk_auto_unzip_all.isChecked()
        cfg.zip_keep_original = self.chk_zip_keep_original.isChecked()
        return cfg, hotkey_note

    def _save_settings_form(self) -> None:
        cfg, hotkey_note = self._settings_form_config()
        # Saving redraws this form from what is saved, and Windows keeps these two: read them first.
        want_startup = self.chk_startup.isChecked()
        want_ctx = self.chk_context_menu.isChecked()
        self.win._preview_toast_mgr.default_duration_ms = int(cfg.ribbon_timeout_seconds * 1000)
        self.edit_qs_hotkey.setText(cfg.quick_switcher_hotkey)
        self.win._commit_config(cfg)
        if cfg.auto_align_existing and not cfg.paused and not os.environ.get("PYTEST_CURRENT_TEST"):
            QTimer.singleShot(150, self.win._on_sort_now)

        warnings: list[str] = []
        if want_startup != is_startup_enabled():
            if not set_startup_enabled(want_startup):
                warnings.append(self.startup_problem or "Windows didn't let me change whether I start when you sign in.")
            elif want_startup and is_startup_turned_off_in_windows():
                warnings.append(
                    "Download Sorter is turned off in Windows' own list of startup apps, so Windows won't start it. "
                    "Open Task Manager, choose Startup apps, and enable Download Sorter there."
                )
        if want_ctx != is_context_menu_enabled() and not set_context_menu_enabled(want_ctx):
            warnings.append(self.startup_problem or "Windows didn't let me change the right-click menu.")

        # Show what Windows really has now, also after a refusal: a switch left on would
        # bring the same warning back with every other setting.
        for switch, real in (
            (self.chk_startup, is_startup_enabled()),
            (self.chk_context_menu, is_context_menu_enabled()),
        ):
            switch.blockSignals(True)
            switch.setChecked(real)
            switch.blockSignals(False)
        if warnings:
            text = "\n".join(dict.fromkeys(warnings))
            # It says what to do next, so it stays until the person closes it.
            self.win.banner.show_message(text, kind="warning", timeout_ms=0)
            self.win.lbl_footer.setText(text)
        elif hotkey_note:
            self.win.banner.show_message(hotkey_note, kind="warning")
            self.win.lbl_footer.setText(hotkey_note)
        else:
            # Every change saves by itself, so a quiet "Saved" beats a banner each time.
            self.show_saved(True)
            self.win.lbl_footer.setText("Settings saved.")

    def show_saved(self, just_saved: bool) -> None:
        if just_saved:
            self.lbl_prefs_saved.setText('<span style="color: #30D158;">✓</span>  Saved')
            self._prefs_saved_timer.start(2500)
        else:
            self.lbl_prefs_saved.setText('<span style="color: #30D158;">✓</span>  Changes save by themselves')

    # ------------------------------------------------------------------
    # Folders to keep tidy
    # ------------------------------------------------------------------
    def _browse_watch_folder(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "Select Folder to Organize", str(self.service.watch_root))
        if chosen:
            self.edit_watch_folder.setText(chosen)
            self._autosave_settings()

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

    # ------------------------------------------------------------------
    # What the buttons do
    # ------------------------------------------------------------------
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
        self.win._preview_toast_mgr.default_duration_ms = timeout_ms
        self.win._preview_toast_mgr.show_moves("preview-ribbon", sample, duration_ms=timeout_ms)
        self.win.lbl_footer.setText(
            f"Previewing top-right Side Ribbon ({int(self.spin_ribbon_timeout.value())}s timer, hover to pause)."
        )

    def _on_close_all_ribbons(self) -> None:
        self.win._preview_toast_mgr.close_all()
        self.win.lbl_footer.setText("Closed active Side Ribbon notifications.")

    def refresh_chrome_status(self) -> None:
        self.btn_open_chrome_ext.setEnabled(find_extension_dir() is not None)
        data_dir = self.service.paths.data_dir

        def _check() -> tuple[bool, bool]:
            return is_chrome_host_registered(data_dir), is_extension_connected(data_dir)

        run_async(_check, self._apply_chrome_status, lambda _msg: None, parent=self)

    def _apply_chrome_status(self, status: tuple[bool, bool]) -> None:
        if not shiboken6.isValid(self.lbl_chrome_status):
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

    def _on_open_chrome_extension(self) -> None:
        ext_dir = find_extension_dir()
        if ext_dir is None:
            QMessageBox.warning(self, "Chrome Extension", "Could not find the chrome_extension folder.")
            return
        if sys.platform == "win32" and hasattr(os, "startfile"):
            os.startfile(str(ext_dir))

    def _refresh_claude_setup(self) -> None:
        """Show whether Download Sorter is in the Claude app's settings (read off the GUI thread)."""
        run_async(claude_setup.is_added, self._apply_claude_status, lambda _msg: None, parent=self)

    def _apply_claude_status(self, added: object) -> None:
        if not shiboken6.isValid(self.lbl_claude_status):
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
        if not self.chk_claude.isChecked():
            # Adding it means they want it: turn the connection on too.
            self.chk_claude.setChecked(True)
            self._save_settings_form()
        outcome = claude_setup.add_to_claude(self.service.paths.data_dir)
        self.win.banner.show_message(outcome.message, kind="success" if outcome.ok else "warning")
        self._refresh_claude_setup()

    def _on_remove_from_claude(self) -> None:
        outcome = claude_setup.remove_from_claude()
        self.win.banner.show_message(outcome.message, kind="info")
        self._refresh_claude_setup()

    def _on_copy_claude_code(self) -> None:
        QApplication.clipboard().setText(claude_setup.claude_code_command(self.service.paths.data_dir))
        self.win.banner.show_message("Copied. Paste it in a terminal where Claude Code is installed.", kind="success")

    def _on_check_updates_now(self) -> None:
        self.win.lbl_footer.setText("Checking GitHub for updates...")
        self.win.check_for_updates(force=True, announce_up_to_date=True)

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
            self.win.banner.show_message(msg, kind="success")
            self.win.lbl_footer.setText(msg)
        except Exception as exc:
            QMessageBox.critical(self, "Export Failed", str(exc))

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
        self.win.uninstall_started.emit()
