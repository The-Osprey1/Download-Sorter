"""Typed configuration schema, starter templates, atomic persistence, and v2 importer."""

from __future__ import annotations

import copy
from dataclasses import asdict, dataclass, field, fields
import json
import os
from pathlib import Path, PureWindowsPath
import shutil
import time
import uuid
from typing import Any

from download_sorter.dest import to_relative_dest
from download_sorter import paths as _paths
from download_sorter.paths import DEFAULT_WATCH_FOLDER, AppPaths, is_default_watch_folder

DEFAULT_IGNORE_EXTENSIONS: list[str] = [
    ".crdownload",
    ".part",
    ".partial",
    ".tmp",
    ".download",
    ".opdownload",
]

DEFAULT_IGNORE_NAMES: list[str] = [
    "desktop.ini",
    "thumbs.db",
]

DEFAULT_CATEGORY_MAP: dict[str, str] = {
    # Documents
    ".pdf": "Documents",
    ".doc": "Documents",
    ".docx": "Documents",
    ".odt": "Documents",
    ".rtf": "Documents",
    ".txt": "Documents",
    ".md": "Documents",
    ".xls": "Documents",
    ".xlsx": "Documents",
    ".xlsm": "Documents",
    ".csv": "Documents",
    ".ods": "Documents",
    ".ppt": "Documents",
    ".pptx": "Documents",
    ".odp": "Documents",
    ".key": "Documents",
    ".epub": "Documents",
    ".mobi": "Documents",
    ".tex": "Documents",
    ".bib": "Documents",
    ".pkpass": "Documents",
    ".ics": "Documents",
    # 3D Models
    ".stl": "3D Models",
    ".3mf": "3D Models",
    ".obj": "3D Models",
    ".3ds": "3D Models",
    ".fbx": "3D Models",
    ".blend": "3D Models",
    ".glb": "3D Models",
    ".gltf": "3D Models",
    ".chitubox": "3D Models",
    ".lys": "3D Models",
    ".bbsflmt": "3D Models",
    ".gcode": "3D Models",
    ".bgcode": "3D Models",
    ".nc": "3D Models",
    ".tap": "3D Models",
    ".ngc": "3D Models",
    ".cnc": "3D Models",
    ".mks": "3D Models",
    ".gco": "3D Models",
    ".g": "3D Models",
    # CAD lives inside 3D Models (3D Models\\STEP, 3D Models\\Fusion 360, ...),
    # never as its own top folder.
    ".step": "3D Models",
    ".stp": "3D Models",
    ".iges": "3D Models",
    ".igs": "3D Models",
    ".f3d": "3D Models",
    ".f3z": "3D Models",
    ".ipt": "3D Models",
    ".iam": "3D Models",
    ".sldprt": "3D Models",
    ".sldasm": "3D Models",
    ".slddrw": "3D Models",
    ".dwg": "3D Models",
    ".dxf": "3D Models",
    ".lac": "3D Models",
    ".lbrn": "3D Models",
    ".lbrn2": "3D Models",
    ".scad": "3D Models",
    ".fcstd": "3D Models",
    # Images
    ".jpg": "Images",
    ".jpeg": "Images",
    ".jfif": "Images",
    ".png": "Images",
    ".gif": "Images",
    ".webp": "Images",
    ".avif": "Images",
    ".heic": "Images",
    ".heif": "Images",
    ".svg": "Images",
    ".bmp": "Images",
    ".tif": "Images",
    ".tiff": "Images",
    ".ico": "Images",
    ".ai": "Images",
    ".eps": "Images",
    ".cdr": "Images",
    ".psd": "Images",
    # Camera raw photos
    ".dng": "Images",
    ".cr2": "Images",
    ".cr3": "Images",
    ".nef": "Images",
    ".arw": "Images",
    ".raf": "Images",
    ".orf": "Images",
    ".rw2": "Images",
    # Videos
    ".mp4": "Videos",
    ".mov": "Videos",
    ".mkv": "Videos",
    ".avi": "Videos",
    ".webm": "Videos",
    ".flv": "Videos",
    ".wmv": "Videos",
    ".m4v": "Videos",
    ".3gp": "Videos",
    ".mpg": "Videos",
    ".mpeg": "Videos",
    # Audio
    ".mp3": "Audio",
    ".wav": "Audio",
    ".flac": "Audio",
    ".m4a": "Audio",
    ".m4b": "Audio",
    ".opus": "Audio",
    ".m4r": "Audio",
    ".aac": "Audio",
    ".ogg": "Audio",
    ".aiff": "Audio",
    ".wma": "Audio",
    ".mid": "Audio",
    ".midi": "Audio",
    # Archives
    ".zip": "Archives",
    ".rar": "Archives",
    ".7z": "Archives",
    ".tar": "Archives",
    ".gz": "Archives",
    ".bz2": "Archives",
    ".xz": "Archives",
    ".tgz": "Archives",
    ".iso": "Archives",
    # Installers
    ".exe": "Installers",
    ".msi": "Installers",
    ".msix": "Installers",
    ".appx": "Installers",
    ".dmg": "Installers",
    ".pkg": "Installers",
    # Code & Data
    ".py": "Code",
    ".m": "Code",
    ".uf2": "Code",
    ".js": "Code",
    ".ts": "Code",
    ".jsx": "Code",
    ".tsx": "Code",
    ".html": "Code",
    ".css": "Code",
    ".cpp": "Code",
    ".c": "Code",
    ".h": "Code",
    ".hpp": "Code",
    ".ino": "Code",
    ".cs": "Code",
    ".java": "Code",
    ".rs": "Code",
    ".go": "Code",
    ".json": "Code",
    ".yaml": "Code",
    ".yml": "Code",
    ".toml": "Code",
    ".xml": "Code",
    ".ini": "Code",
    ".env": "Code",
    ".sql": "Code",
    ".db": "Code",
    ".sqlite": "Code",
    ".parquet": "Code",
    ".feather": "Code",
    ".log": "Code",
    ".dmp": "Code",
    ".out": "Code",
}

DEFAULT_TYPE_SUBFOLDERS: dict[str, str] = {
    ".pdf": "PDF",
    ".doc": "Word",
    ".docx": "Word",
    ".xls": "Spreadsheets",
    ".xlsx": "Spreadsheets",
    ".xlsm": "Spreadsheets",
    ".csv": "Spreadsheets",
    ".ods": "Spreadsheets",
    ".ppt": "Presentations",
    ".pptx": "Presentations",
    ".odp": "Presentations",
    ".key": "Presentations",
    ".txt": "Text",
    ".md": "Text",
    ".rtf": "Text",
    ".odt": "Text",
    ".epub": "Ebooks",
    ".mobi": "Ebooks",
    ".3mf": "3MF",
    ".stl": "STL",
    ".obj": "OBJ",
    ".gcode": "G-Code",
    ".bgcode": "G-Code",
    ".nc": "CNC",
    ".tap": "CNC",
    ".ngc": "CNC",
    ".cnc": "CNC",
    ".mks": "CNC",
    ".gco": "G-Code",
    ".g": "G-Code",
    ".blend": "Meshes",
    ".fbx": "Meshes",
    ".glb": "Meshes",
    ".gltf": "Meshes",
    ".3ds": "Meshes",
    ".step": "STEP",
    ".stp": "STEP",
    ".iges": "IGES",
    ".igs": "IGES",
    ".f3d": "Fusion 360",
    ".f3z": "Fusion 360",
    ".sldprt": "SolidWorks",
    ".sldasm": "SolidWorks",
    ".slddrw": "SolidWorks",
    ".ipt": "Inventor",
    ".iam": "Inventor",
    ".dwg": "2D Drawings",
    ".dxf": "2D Drawings",
    ".lac": "2D Drawings",
    ".lbrn": "2D Drawings",
    ".lbrn2": "2D Drawings",
    ".scad": "OpenSCAD",
    ".fcstd": "FreeCAD",
    ".jpg": "JPG",
    ".jpeg": "JPG",
    ".jfif": "JPG",
    ".png": "PNG",
    ".gif": "GIF",
    ".webp": "WEBP",
    ".avif": "WEBP",
    ".heic": "HEIC",
    ".heif": "HEIC",
    ".psd": "PSD",
    ".dng": "RAW",
    ".cr2": "RAW",
    ".cr3": "RAW",
    ".nef": "RAW",
    ".arw": "RAW",
    ".raf": "RAW",
    ".orf": "RAW",
    ".rw2": "RAW",
    ".svg": "SVG",
    ".bmp": "BMP",
    ".tif": "TIFF",
    ".tiff": "TIFF",
}


def _normalize_ext_list(values: Any) -> list[str]:
    result: list[str] = []
    for raw in values or []:
        text = str(raw).strip().lower()
        if not text:
            continue
        if not text.startswith("."):
            text = "." + text
        if text not in result:
            result.append(text)
    return result


def _normalize_str_list(values: Any) -> list[str]:
    result: list[str] = []
    for raw in values or []:
        text = str(raw).strip()
        if text and text not in result:
            result.append(text)
    return result


@dataclass
class Rule:
    """An explicit top-to-bottom sorting rule."""

    id: str
    name: str
    destination: str
    keywords: list[str] = field(default_factory=list)
    domains: list[str] = field(default_factory=list)
    extensions: list[str] = field(default_factory=list)
    content_keywords: list[str] = field(default_factory=list)
    exclude_keywords: list[str] = field(default_factory=list)
    regex_pattern: str = ""
    match_mode: str = "any"  # "any" or "all"
    min_size_mb: float = 0.0
    max_size_mb: float = 0.0
    min_age_days: int = 0
    rename_template: str = ""
    auto_unzip: bool = False
    enabled: bool = True

    def __post_init__(self) -> None:
        self.id = str(self.id or uuid.uuid4().hex[:8])
        self.name = str(self.name).strip()
        self.destination = to_relative_dest(str(self.destination))
        self.keywords = _normalize_str_list(self.keywords)
        self.domains = [d.lower() for d in _normalize_str_list(self.domains)]
        self.extensions = _normalize_ext_list(self.extensions)
        self.content_keywords = _normalize_str_list(self.content_keywords)
        self.exclude_keywords = _normalize_str_list(self.exclude_keywords)
        self.regex_pattern = str(self.regex_pattern or "").strip()
        self.match_mode = "all" if str(self.match_mode or "").strip().lower() == "all" else "any"
        self.min_size_mb = max(0.0, float(self.min_size_mb or 0.0))
        self.max_size_mb = max(0.0, float(self.max_size_mb or 0.0))
        self.min_age_days = max(0, int(self.min_age_days or 0))
        self.rename_template = str(self.rename_template or "").strip()
        self.auto_unzip = bool(self.auto_unzip)
        self.enabled = bool(self.enabled)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Rule:
        return cls(
            id=str(data.get("id") or uuid.uuid4().hex[:8]),
            name=str(data.get("name", "Untitled Rule")),
            destination=str(data.get("destination") or data.get("folder") or "Other"),
            keywords=list(data.get("keywords") if "keywords" in data else data.get("match", [])),
            domains=list(data.get("domains") if "domains" in data else data.get("sites", [])),
            extensions=list(data.get("extensions", [])),
            content_keywords=list(data.get("content_keywords", [])),
            exclude_keywords=list(data.get("exclude_keywords", [])),
            regex_pattern=str(data.get("regex_pattern", "")),
            match_mode=str(data.get("match_mode", "any")),
            min_size_mb=float(data.get("min_size_mb", 0.0) or 0.0),
            max_size_mb=float(data.get("max_size_mb", 0.0) or 0.0),
            min_age_days=int(data.get("min_age_days", 0) or 0),
            rename_template=str(data.get("rename_template", "")),
            auto_unzip=bool(data.get("auto_unzip", False)),
            enabled=bool(data.get("enabled", True)),
        )


PROJECTS_FOLDER = "Projects"
# Finished projects are put away here, inside the Projects folder.
DONE_FOLDER = "Done"
# Marks for one-time repairs that already ran on this setup (see repairs.py).
REPAIR_TYPE_SUBFOLDERS = "type-subfolders-1"
# A type the person has their own folder for (like Code\\G-Code) stops being listed
# under the built-in folder (3D Models) too.
REPAIR_OWN_TYPE_FOLDERS = "own-type-folders-1"
# The first subfolder repair could mark itself done and still leave folders out of the
# saved tree, so the next edit dropped them. This one brings those back.
REPAIR_LOST_SUBFOLDERS = "type-subfolders-2"
# File types added to the built-in list after a setup was saved.
REPAIR_NEW_TYPES = "new-types-1"
# 4.0.0-rc.2 put CAD types straight inside 3D Models (3D Models\\STEP), but only for
# new setups. Older ones kept an empty 3D Models\\CAD next to the real type folders.
REPAIR_CAD_INSIDE_3D_MODELS = "cad-inside-3d-models-1"
KNOWN_REPAIRS: tuple[str, ...] = (
    REPAIR_TYPE_SUBFOLDERS,
    REPAIR_OWN_TYPE_FOLDERS,
    REPAIR_LOST_SUBFOLDERS,
    REPAIR_NEW_TYPES,
    REPAIR_CAD_INSIDE_3D_MODELS,
)
# Types the built-in list gained between 3.0 and 4.0. Fixed on purpose: a type that is
# missing from a saved setup but not listed here was taken off by the person.
TYPES_ADDED_SINCE_V3: tuple[str, ...] = (
    ".3gp", ".appx", ".arw", ".avif", ".bbsflmt", ".chitubox", ".cnc", ".cr2", ".cr3", ".dmg",
    ".dng", ".fcstd", ".heif", ".ics", ".ino", ".jfif", ".lac", ".lbrn", ".lbrn2", ".lys",
    ".m", ".m4b", ".m4r", ".mid", ".midi", ".mks", ".mpeg", ".mpg", ".nef", ".opus",
    ".orf", ".pkg", ".psd", ".raf", ".rw2", ".scad", ".uf2",
)  # fmt: skip


@dataclass
class Project:
    """A named project: files whose names hold one of its words go to its folder, whatever their type.

    Projects are checked before every rule and before the file-type folders.
    Inside a project, files go into the same type folders as the rest of Downloads
    (``by_type``). A project marked ``done`` is put away in ``Projects\\Done`` and
    stops catching new files.
    """

    name: str
    keywords: list[str] = field(default_factory=list)
    folder: str = ""
    enabled: bool = True
    done: bool = False
    # New projects sort their files into type folders inside. Projects saved by
    # 4.0.0-beta.4 load with this off, so nothing about them changes on its own.
    by_type: bool = True

    def __post_init__(self) -> None:
        self.name = str(self.name or "").strip()
        self.keywords = _normalize_str_list(self.keywords)
        raw = str(self.folder or "").strip() or f"{PROJECTS_FOLDER}\\{self.name}"
        self.folder = to_relative_dest(raw, fallback=f"{PROJECTS_FOLDER}\\{self.name or 'Project'}")
        self.enabled = bool(self.enabled)
        self.done = bool(self.done)
        self.by_type = bool(self.by_type)

    @property
    def catches_files(self) -> bool:
        """True when new downloads with its words go to this project."""
        return self.enabled and not self.done

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Project:
        return cls(
            name=str(data.get("name", "")),
            keywords=list(data.get("keywords") or []),
            folder=str(data.get("folder", "")),
            enabled=bool(data.get("enabled", True)),
            done=bool(data.get("done", False)),
            by_type=bool(data.get("by_type", False)),
        )


STARTER_TEMPLATES: dict[str, list[Rule]] = {
    "school": [
        Rule(
            id="tpl-school-sites",
            name="School websites",
            destination=r"Documents\School",
            domains=[
                "instructure.com",
                "blackboard.com",
                "brightspace.com",
                "d2l.com",
                "classroom.google.com",
                "gradescope.com",
                "piazza.com",
                "schoology.com",
                "moodlecloud.com",
            ],
            extensions=[".pdf", ".doc", ".docx", ".ppt", ".pptx", ".xls", ".xlsx", ".txt", ".zip", ".ipynb", ".py"],
        ),
        Rule(
            id="tpl-school-keywords",
            name="School coursework",
            destination=r"Documents\School",
            keywords=[
                "syllabus",
                "lecture",
                "lecture_notes",
                "class_notes",
                "homework",
                "assignment",
                "lab_report",
                "problem_set",
                "study_guide",
                "midterm",
                "final_exam",
            ],
            extensions=[".pdf", ".doc", ".docx", ".ppt", ".pptx", ".xlsx", ".txt"],
        ),
    ],
    "career": [
        Rule(
            id="tpl-career-keywords",
            name="Resumes & Career",
            destination=r"Documents\Career",
            keywords=[
                "resume",
                "cv",
                "cover_letter",
                "offer_letter",
                "job_application",
                "career_statement",
                "goals_statement",
                "scholarship",
            ],
            extensions=[".pdf", ".doc", ".docx"],
        ),
    ],
    "3d_printing": [
        Rule(
            id="tpl-makerworld",
            name="MakerWorld Downloads",
            destination=r"3D Models\MakerWorld",
            domains=["makerworld.com"],
            extensions=[".3mf", ".stl", ".step", ".stp", ".zip"],
        ),
        Rule(
            id="tpl-3d-sites",
            name="Printables & Thingiverse",
            destination=r"3D Models\Downloaded Models",
            domains=["printables.com", "thingiverse.com", "thangs.com"],
            extensions=[".3mf", ".stl", ".step", ".stp"],
        ),
    ],
    "finance": [
        Rule(
            id="tpl-finance-keywords",
            name="Bills & Receipts",
            destination=r"Documents\Bills & Receipts",
            keywords=[
                "invoice",
                "receipt",
                "bank statement",
                "account statement",
                "credit card statement",
                "estatement",
                "utility bill",
                "phone bill",
                "electric bill",
                "tax return",
                "tax",
                "w2",
                "1099",
                "paystub",
                "pay stub",
                "payslip",
                # The same words in other languages.
                "rechnung",
                "quittung",
                "factura",
                "facture",
                "fattura",
                "recibo",
                "reçu",
                "счёт",
                "счет",
                "請求書",
                "領収書",
                "发票",
            ],
            extensions=[".pdf", ".jpg", ".jpeg", ".png", ".heic", ".doc", ".docx", ".xls", ".xlsx", ".csv"],
        ),
    ],
    "travel": [
        Rule(
            id="tpl-travel-keywords",
            name="Travel documents",
            destination=r"Documents\Travel",
            keywords=[
                "boarding pass",
                "itinerary",
                "eticket",
                "e ticket",
                "booking confirmation",
                "reservation",
                "travel insurance",
            ],
            extensions=[".pdf", ".pkpass", ".jpg", ".jpeg", ".png"],
        ),
        Rule(
            id="tpl-travel-sites",
            name="Travel websites",
            destination=r"Documents\Travel",
            domains=[
                "booking.com",
                "expedia.com",
                "airbnb.com",
                "hotels.com",
                "kayak.com",
                "trainline.com",
            ],
            extensions=[".pdf", ".pkpass"],
        ),
    ],
    "contracts": [
        Rule(
            id="tpl-contracts-keywords",
            name="Contracts & Agreements",
            destination=r"Documents\Contracts",
            keywords=["contract", "agreement", "lease", "nda", "non disclosure", "signed", "vertrag", "contrato", "contrat"],
            domains=["docusign.net", "docusign.com", "echosign.com", "hellosign.com"],
            extensions=[".pdf", ".doc", ".docx"],
        ),
    ],
}

# What the welcome and the Rules page call each pack, in the order they are offered.
STARTER_PACK_LABELS: dict[str, tuple[str, str]] = {
    "school": ("School", "Syllabi, lecture notes, homework and files from class websites"),
    "career": ("Job hunting", "Résumés, cover letters and offer letters"),
    "finance": ("Bills & receipts", "Invoices, receipts, bank statements and tax forms"),
    "travel": ("Travel", "Boarding passes, itineraries and bookings"),
    "contracts": ("Contracts", "Agreements, leases and signed documents"),
    "3d_printing": ("3D printing", "Models from MakerWorld, Printables and Thingiverse"),
}

# Rule packs a new install starts with. None: files are sorted by type until the
# person picks packs in the welcome or on the Rules page.
NEW_INSTALL_TEMPLATES: tuple[str, ...] = ()

# File holds (.3mf) and project burst grouping are strictly opt-in on a new install.
NEW_INSTALL_HOLD_3MF = False


@dataclass
class Config:
    """Validated Download Sorter v3 configuration."""

    schema_version: int = 3
    watch_folder: str = DEFAULT_WATCH_FOLDER
    # More folders to tidy (Desktop, Screenshots...), each sorted into folders inside itself.
    extra_watch_folders: list[str] = field(default_factory=list)
    settle_seconds: float = 3.0
    fallback_mode: str = "other"  # "other" or "leave"
    default_folder: str = "Other"
    use_type_subfolders: bool = True
    notifications_enabled: bool = True
    ribbon_timeout_seconds: float = 6.0
    hold_3mf_enabled: bool = True
    hold_3mf_days: int = 7
    # Files a Premiere Pro or After Effects project uses stay where the project looks for them.
    protect_adobe_projects: bool = True
    auto_align_existing: bool = False
    # Also sort brand-new files that land in a folder inside Downloads (for example a
    # STEP file Fusion saved into Images). Files you move yourself are never touched.
    sort_new_files_in_subfolders: bool = True
    auto_unzip_all: bool = False
    zip_keep_original: bool = True
    zip_peek_enabled: bool = False
    quick_switcher_enabled: bool = True
    quick_switcher_timeout_seconds: float = 300.0
    quick_switcher_3d_timeout_hours: float = 12.0
    quick_switcher_hotkey: str = "Ctrl+G"
    quick_switcher_hotkey_all: str = "Ctrl+Shift+G"
    quick_switcher_hotkey_copy: str = "Ctrl+Shift+C"
    paused: bool = False
    tutorial_completed: bool = False
    check_for_updates: bool = True
    # Lets Claude (through the Claude app on this PC) look at the folders and ask
    # to move files or change folders. Off until turned on; every change waits
    # for the person's approval in the app.
    claude_connection_enabled: bool = False
    # Sorty's short opening animation when the app is opened by hand.
    startup_animation: bool = True
    # Light or dark: "system" follows Windows, or "light" / "dark".
    appearance: str = "system"
    # Sorty's Easter eggs found so far, the look Sorty wears, and the hidden
    # Customization section (opens after the first secret).
    found_eggs: list[str] = field(default_factory=list)
    sorty_skin: str = "classic"
    customization_seen: bool = False
    # The Folders screen's drag hint shows once, then never again.
    folder_tip_seen: bool = False
    skin_hints: bool = True
    # Folder Architecture and Sort Lower Tiers. Setups saved before this existed keep them.
    rules: list[Rule] = field(default_factory=list)
    # Projects come first: a file whose name holds a project word goes to that project.
    projects: list[Project] = field(default_factory=list)
    # Folders outside Downloads that some files are sent to (other_places.OtherPlace).
    # Each one already existed when the person picked it; the app never makes one.
    other_places: list[Any] = field(default_factory=list)
    # Downloads as an inbox: files with a place outside Downloads are offered a move
    # there once they have been in Downloads this many days. Off until turned on.
    inbox_enabled: bool = False
    inbox_days: int = 30
    # Files the person chose to keep in Downloads: never offered a move on.
    inbox_keep: list[str] = field(default_factory=list)
    # "Not now": the files listed then aren't offered again until this time (new ones are).
    inbox_snooze_until: float = 0.0
    inbox_snoozed: list[str] = field(default_factory=list)
    # One-time repairs that already ran (or were never needed) for this setup.
    repairs_done: list[str] = field(default_factory=list)
    # Type folders the person chose to keep sorting by name or website too, so the
    # Folders screen stops offering to make them sort by file type only.
    kept_name_folders: list[str] = field(default_factory=list)
    category_map: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_CATEGORY_MAP))
    type_subfolders: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_TYPE_SUBFOLDERS))
    ignore_extensions: list[str] = field(default_factory=lambda: list(DEFAULT_IGNORE_EXTENSIONS))
    ignore_names: list[str] = field(default_factory=lambda: list(DEFAULT_IGNORE_NAMES))
    architecture: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.schema_version = 3
        self.watch_folder = str(self.watch_folder or DEFAULT_WATCH_FOLDER)
        self.extra_watch_folders = _normalize_str_list(self.extra_watch_folders)
        self.settle_seconds = max(0.0, float(self.settle_seconds))
        self.fallback_mode = self.fallback_mode if self.fallback_mode in ("other", "leave") else "other"
        self.default_folder = str(self.default_folder or "Other").strip().strip("\\") or "Other"
        self.use_type_subfolders = bool(self.use_type_subfolders)
        self.notifications_enabled = bool(self.notifications_enabled)
        self.ribbon_timeout_seconds = max(1.0, min(60.0, float(self.ribbon_timeout_seconds)))
        self.hold_3mf_enabled = bool(self.hold_3mf_enabled)
        self.protect_adobe_projects = bool(self.protect_adobe_projects)
        self.hold_3mf_days = max(1, int(self.hold_3mf_days))
        self.zip_peek_enabled = bool(self.zip_peek_enabled)
        self.quick_switcher_enabled = bool(self.quick_switcher_enabled)
        self.quick_switcher_timeout_seconds = max(5.0, float(self.quick_switcher_timeout_seconds))
        self.quick_switcher_3d_timeout_hours = max(0.1, float(self.quick_switcher_3d_timeout_hours))
        from download_sorter.quick_switcher import normalize_hotkey

        self.quick_switcher_hotkey = normalize_hotkey(self.quick_switcher_hotkey, "Ctrl+G")
        self.quick_switcher_hotkey_all = normalize_hotkey(self.quick_switcher_hotkey_all, "Ctrl+Shift+G")
        self.quick_switcher_hotkey_copy = normalize_hotkey(self.quick_switcher_hotkey_copy, "Ctrl+Shift+C")
        self.paused = bool(self.paused)
        self.tutorial_completed = bool(self.tutorial_completed)
        self.check_for_updates = bool(self.check_for_updates)
        self.startup_animation = bool(self.startup_animation)
        from download_sorter.sorty_skins import normalize_eggs, normalize_skin, space_theme_unlocked

        self.found_eggs = normalize_eggs(self.found_eggs)
        if self.appearance == "space" and not space_theme_unlocked(self.found_eggs):
            self.appearance = "system"
        if self.appearance not in ("system", "light", "dark", "space"):
            self.appearance = "system"
        self.sorty_skin = normalize_skin(self.sorty_skin, self.found_eggs)
        self.customization_seen = bool(self.customization_seen)
        self.folder_tip_seen = bool(self.folder_tip_seen)
        self.skin_hints = bool(self.skin_hints)
        self.rules = [r if isinstance(r, Rule) else Rule.from_dict(r) for r in self.rules]
        projects = [p if isinstance(p, Project) else Project.from_dict(p) for p in (self.projects or [])]
        self.projects = [p for p in projects if p.name and p.keywords]
        from download_sorter.other_places import MAX_INBOX_DAYS, MIN_INBOX_DAYS, OtherPlace

        places = [p if isinstance(p, OtherPlace) else OtherPlace.from_dict(p) for p in (self.other_places or []) if isinstance(p, (OtherPlace, dict))]
        seen_places: set[str] = set()
        self.other_places = []
        for place in places:
            key = place.path.replace("/", "\\").rstrip("\\").lower()
            if place.path and key not in seen_places:
                seen_places.add(key)
                self.other_places.append(place)
        self.inbox_enabled = bool(self.inbox_enabled)
        try:
            days = int(self.inbox_days)
        except (TypeError, ValueError):
            days = 30
        self.inbox_days = max(MIN_INBOX_DAYS, min(MAX_INBOX_DAYS, days))
        self.inbox_keep = _normalize_str_list(self.inbox_keep)[-2000:]
        self.inbox_snoozed = _normalize_str_list(self.inbox_snoozed)[-2000:]
        try:
            self.inbox_snooze_until = max(0.0, float(self.inbox_snooze_until or 0.0))
        except (TypeError, ValueError):
            self.inbox_snooze_until = 0.0
        self.repairs_done = _normalize_str_list(self.repairs_done)
        self.kept_name_folders = _normalize_str_list(self.kept_name_folders)
        self.category_map = {
            (k if k.startswith(".") else "." + k).lower(): str(v).strip().replace("/", "\\").strip("\\")
            for k, v in (self.category_map or DEFAULT_CATEGORY_MAP).items()
            if str(k).strip() and str(v).strip()
        }
        raw_type_subs = DEFAULT_TYPE_SUBFOLDERS if self.type_subfolders is None else self.type_subfolders
        self.type_subfolders = {
            (k if k.startswith(".") else "." + k).lower(): str(v).strip().replace("/", "\\").strip("\\")
            for k, v in raw_type_subs.items()
            if str(k).strip() and str(v).strip()
        }
        self._keep_destinations_inside_watch_folder()
        self.ignore_extensions = _normalize_ext_list(self.ignore_extensions or DEFAULT_IGNORE_EXTENSIONS)
        self.ignore_names = [n.lower() for n in _normalize_str_list(self.ignore_names or DEFAULT_IGNORE_NAMES)]
        self.architecture = dict(self.architecture) if isinstance(self.architecture, dict) else {}

    def _keep_destinations_inside_watch_folder(self) -> None:
        """Make every destination a safe path relative to the watched folder.

        Settings carried over from 2.x can name full paths or ``%USERPROFILE%``;
        joined onto the watched folder those would escape it or create a folder
        literally called ``${USERPROFILE}`` (see ``dest.to_relative_dest``).
        """
        try:
            root: Path | None = self.resolved_watch_folder()
        except (OSError, ValueError):
            root = None
        self.default_folder = to_relative_dest(self.default_folder, watch_root=root)
        for rule in self.rules:
            rule.destination = to_relative_dest(rule.destination, watch_root=root)
        self.category_map = {
            ext: to_relative_dest(folder, watch_root=root) for ext, folder in self.category_map.items()
        }
        subs: dict[str, str] = {}
        for ext, name in self.type_subfolders.items():
            clean = to_relative_dest(name, watch_root=root, fallback="")
            if clean:
                subs[ext] = clean
        self.type_subfolders = subs

    @classmethod
    def with_starter_defaults(cls, templates: tuple[str, ...] = ("school", "career", "3d_printing")) -> Config:
        rules: list[Rule] = []
        for key in templates:
            for tpl in STARTER_TEMPLATES.get(key, ()):
                rules.append(Rule.from_dict(tpl.to_dict()))
        return cls(rules=rules)

    @classmethod
    def new_install(cls) -> Config:
        """The settings a new install (or Return to Defaults) starts from."""
        cfg = cls.with_starter_defaults(NEW_INSTALL_TEMPLATES)
        cfg.hold_3mf_enabled = NEW_INSTALL_HOLD_3MF
        # A new setup has nothing to repair.
        cfg.repairs_done = list(KNOWN_REPAIRS)
        return cfg

    def resolved_watch_folder(self, paths: AppPaths | None = None) -> Path:
        if paths is not None and paths.downloads_dir is not None:
            return paths.downloads_dir.resolve()
        if is_default_watch_folder(self.watch_folder):
            known = _paths.known_downloads_dir()
            if known is not None:
                return known.resolve()
        expanded = os.path.expandvars(os.path.expanduser(self.watch_folder))
        return Path(expanded).resolve()

    def resolved_extra_folders(self) -> list[Path]:
        """The extra folders as full paths (``${USERPROFILE}`` and the like expanded)."""
        out: list[Path] = []
        for text in self.extra_watch_folders:
            try:
                home = str(Path.home())
                expanded = text.replace("${USERPROFILE}", home).replace("%USERPROFILE%", home)
                out.append(Path(os.path.expandvars(os.path.expanduser(expanded))).resolve())
            except (OSError, ValueError):
                continue
        return out

    def apply_template(self, template_key: str) -> int:
        """Append rules from ``STARTER_TEMPLATES`` if not already present by name. Returns count added."""
        existing_names = {r.name.lower() for r in self.rules}
        added = 0
        for tpl in STARTER_TEMPLATES.get(template_key, ()):
            if tpl.name.lower() not in existing_names:
                self.rules.append(Rule.from_dict(tpl.to_dict()))
                existing_names.add(tpl.name.lower())
                added += 1
        return added

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "watch_folder": self.watch_folder,
            "extra_watch_folders": list(self.extra_watch_folders),
            "settle_seconds": self.settle_seconds,
            "fallback_mode": self.fallback_mode,
            "default_folder": self.default_folder,
            "use_type_subfolders": self.use_type_subfolders,
            "notifications_enabled": self.notifications_enabled,
            "ribbon_timeout_seconds": self.ribbon_timeout_seconds,
            "hold_3mf_enabled": self.hold_3mf_enabled,
            "protect_adobe_projects": self.protect_adobe_projects,
            "hold_3mf_days": self.hold_3mf_days,
            "auto_align_existing": self.auto_align_existing,
            "sort_new_files_in_subfolders": self.sort_new_files_in_subfolders,
            "auto_unzip_all": self.auto_unzip_all,
            "zip_keep_original": self.zip_keep_original,
            "zip_peek_enabled": self.zip_peek_enabled,
            "quick_switcher_enabled": self.quick_switcher_enabled,
            "quick_switcher_timeout_seconds": self.quick_switcher_timeout_seconds,
            "quick_switcher_3d_timeout_hours": self.quick_switcher_3d_timeout_hours,
            "quick_switcher_hotkey": self.quick_switcher_hotkey,
            "quick_switcher_hotkey_all": self.quick_switcher_hotkey_all,
            "quick_switcher_hotkey_copy": self.quick_switcher_hotkey_copy,
            "paused": self.paused,
            "tutorial_completed": self.tutorial_completed,
            "check_for_updates": self.check_for_updates,
            "claude_connection_enabled": self.claude_connection_enabled,
            "startup_animation": self.startup_animation,
            "appearance": self.appearance,
            "found_eggs": list(self.found_eggs),
            "sorty_skin": self.sorty_skin,
            "customization_seen": self.customization_seen,
            "folder_tip_seen": self.folder_tip_seen,
            "skin_hints": self.skin_hints,
            "rules": [r.to_dict() for r in self.rules],
            "projects": [p.to_dict() for p in self.projects],
            "other_places": [p.to_dict() for p in self.other_places],
            "inbox_enabled": self.inbox_enabled,
            "inbox_days": self.inbox_days,
            "inbox_keep": list(self.inbox_keep),
            "inbox_snooze_until": self.inbox_snooze_until,
            "inbox_snoozed": list(self.inbox_snoozed),
            "repairs_done": list(self.repairs_done),
            "kept_name_folders": list(self.kept_name_folders),
            "category_map": dict(self.category_map),
            "type_subfolders": dict(self.type_subfolders),
            "ignore_extensions": list(self.ignore_extensions),
            "ignore_names": list(self.ignore_names),
            "architecture": dict(self.architecture),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Config:
        if not isinstance(data, dict):
            raise TypeError("Config payload must be a JSON object")
        return cls(
            watch_folder=data.get("watch_folder", DEFAULT_WATCH_FOLDER),
            extra_watch_folders=list(data.get("extra_watch_folders") or []),
            settle_seconds=data.get("settle_seconds", 3.0),
            fallback_mode=data.get("fallback_mode", "other"),
            default_folder=data.get("default_folder", "Other"),
            use_type_subfolders=data.get("use_type_subfolders", True),
            notifications_enabled=data.get("notifications_enabled", True),
            ribbon_timeout_seconds=data.get("ribbon_timeout_seconds", 6.0),
            hold_3mf_enabled=data.get("hold_3mf_enabled", True),
            protect_adobe_projects=bool(data.get("protect_adobe_projects", True)),
            hold_3mf_days=data.get("hold_3mf_days", 7),
            auto_align_existing=bool(data.get("auto_align_existing", False)),
            sort_new_files_in_subfolders=bool(data.get("sort_new_files_in_subfolders", True)),
            auto_unzip_all=bool(data.get("auto_unzip_all", False)),
            zip_keep_original=bool(data.get("zip_keep_original", True)),
            zip_peek_enabled=bool(data.get("zip_peek_enabled", False)),
            quick_switcher_enabled=data.get("quick_switcher_enabled", True),
            quick_switcher_timeout_seconds=data.get("quick_switcher_timeout_seconds", 300.0),
            quick_switcher_3d_timeout_hours=data.get("quick_switcher_3d_timeout_hours", 12.0),
            quick_switcher_hotkey=data.get("quick_switcher_hotkey", "Ctrl+G"),
            quick_switcher_hotkey_all=data.get("quick_switcher_hotkey_all", "Ctrl+Shift+G"),
            quick_switcher_hotkey_copy=data.get("quick_switcher_hotkey_copy", "Ctrl+Shift+C"),
            paused=data.get("paused", False),
            tutorial_completed=data.get("tutorial_completed", False),
            check_for_updates=data.get("check_for_updates", True),
            claude_connection_enabled=bool(data.get("claude_connection_enabled", False)),
            startup_animation=bool(data.get("startup_animation", True)),
            appearance=str(data.get("appearance") or "system"),
            found_eggs=list(data.get("found_eggs") or []),
            sorty_skin=str(data.get("sorty_skin") or "classic"),
            customization_seen=bool(data.get("customization_seen", False)),
            folder_tip_seen=bool(data.get("folder_tip_seen", False)),
            skin_hints=bool(data.get("skin_hints", True)),
            rules=[Rule.from_dict(item) for item in data.get("rules", []) if isinstance(item, dict)],
            projects=[Project.from_dict(item) for item in data.get("projects") or [] if isinstance(item, dict)],
            other_places=[item for item in data.get("other_places") or [] if isinstance(item, dict)],
            inbox_enabled=bool(data.get("inbox_enabled", False)),
            inbox_days=data.get("inbox_days", 30),
            inbox_keep=list(data.get("inbox_keep") or []),
            inbox_snooze_until=data.get("inbox_snooze_until", 0.0),
            inbox_snoozed=list(data.get("inbox_snoozed") or []),
            repairs_done=list(data.get("repairs_done") or []),
            kept_name_folders=list(data.get("kept_name_folders") or []),
            category_map=data.get("category_map") or dict(DEFAULT_CATEGORY_MAP),
            type_subfolders=(
                dict(DEFAULT_TYPE_SUBFOLDERS)
                if data.get("type_subfolders") is None
                else data.get("type_subfolders")
            ),
            ignore_extensions=data.get("ignore_extensions") or list(DEFAULT_IGNORE_EXTENSIONS),
            ignore_names=data.get("ignore_names") or list(DEFAULT_IGNORE_NAMES),
            architecture=data.get("architecture") or {},
        )


def save_config(config: Config, paths: AppPaths) -> None:
    """Validate and atomically persist ``config`` to ``paths.config_file``."""
    paths.ensure_dirs()
    payload = json.dumps(config.to_dict(), indent=2, ensure_ascii=False) + "\n"
    target = paths.config_file
    tmp = target.parent / f"{target.name}.tmp.{uuid.uuid4().hex}"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
    except OSError:
        if tmp.exists():
            tmp.unlink(missing_ok=True)
        raise

    if target.exists():
        try:
            shutil.copy2(target, paths.backup_config_file)
        except OSError:
            pass

    last_err: OSError | None = None
    for attempt in range(5):
        try:
            os.replace(tmp, target)
            return
        except OSError as exc:
            last_err = exc
            time.sleep(0.05 * (attempt + 1))
    if tmp.exists():
        tmp.unlink(missing_ok=True)
    assert last_err is not None
    raise last_err


def load_config(paths: AppPaths) -> Config:
    """Load config from disk (falling back to `.bak`, or importing v2 defaults on first start)."""
    for candidate in (paths.config_file, paths.backup_config_file):
        if not candidate.exists():
            continue
        try:
            raw = json.loads(candidate.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return Config.from_dict(raw)
        except (OSError, ValueError, TypeError):
            continue
    v2_path = AppPaths.v2_config_file()
    if paths == AppPaths.default() and v2_path.exists():
        try:
            cfg = import_v2_config(v2_path)
            for tpl in ("school", "career", "3d_printing"):
                cfg.apply_template(tpl)
        except Exception:
            cfg = Config.new_install()
    else:
        cfg = Config.new_install()
    save_config(cfg, paths)
    return cfg


def _normalize_profile_vars(text: str) -> str:
    return text.replace("%USERPROFILE%", "${USERPROFILE}").replace("%userprofile%", "${USERPROFILE}")


def _portable_path_str(text: str) -> str:
    norm = _normalize_profile_vars(text)
    home = str(Path.home())
    if home and norm.lower().startswith(home.lower()):
        return "${USERPROFILE}" + norm[len(home):]
    return norm


def portable_path(text: str) -> str:
    """A folder path as stored in settings: the profile folder becomes ``${USERPROFILE}``."""
    return _portable_path_str(str(PureWindowsPath(str(text).strip())))


def readable_path(text: str) -> str:
    """A stored folder path as people expect to see it (``${USERPROFILE}`` expanded)."""
    home = str(Path.home())
    expanded = str(text).replace("${USERPROFILE}", home).replace("%USERPROFILE%", home)
    return str(PureWindowsPath(os.path.expandvars(expanded)))


def display_watch_folder(stored: str) -> str:
    """The watched folder as Settings shows it: the real Downloads folder for the default."""
    if is_default_watch_folder(stored):
        known = _paths.known_downloads_dir()
        if known is not None:
            return str(known)
    return readable_path(stored)


def stored_watch_folder(typed: str) -> str:
    """What Settings saves for a typed folder.

    Leaving the field empty, or leaving it on the real Downloads folder, saves the
    default, so the app keeps following Downloads if Windows moves it later.
    """
    text = str(typed or "").strip()
    if not text or is_default_watch_folder(text):
        return DEFAULT_WATCH_FOLDER
    known = _paths.known_downloads_dir()
    if known is not None:
        try:
            if Path(text).resolve() == known.resolve():
                return DEFAULT_WATCH_FOLDER
        except (OSError, ValueError):
            pass
    return portable_path(text)


def import_v2_config(v2_path: Path) -> Config:
    """Convert a Download Sorter v2.x (or v3/exported) ``config.json`` into a complete v3 ``Config``."""
    raw = json.loads(Path(v2_path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Invalid config at {v2_path}: expected JSON object")

    schema_ver = int(raw.get("schema_version") or 2)
    if schema_ver >= 3:
        fixed = copy.deepcopy(raw)
        if "watch_folder" in fixed:
            fixed["watch_folder"] = _normalize_profile_vars(str(fixed["watch_folder"]))
        cfg = Config.from_dict(fixed)
        if not cfg.architecture:
            from download_sorter.architecture import architecture_from_config

            cfg.architecture = architecture_from_config(cfg).to_dict()
        return cfg

    watch_block = raw.get("watch") if isinstance(raw.get("watch"), dict) else {}
    watch_folder = _normalize_profile_vars(
        str(watch_block.get("folder") or raw.get("downloads_dir") or DEFAULT_WATCH_FOLDER)
    )
    settle_seconds = float(watch_block.get("settle_seconds", 3.0))
    type_folders = raw.get("type_folders") if isinstance(raw.get("type_folders"), dict) else {}
    use_type_subfolders = bool(type_folders.get("enabled", True))
    hold_block = raw.get("hold") if isinstance(raw.get("hold"), dict) else {}
    hold_3mf_enabled = bool(hold_block.get("enabled", True))
    hold_3mf_days = max(1, int(hold_block.get("hold_days", 7)))

    rules: list[Rule] = []
    for idx, item in enumerate(raw.get("keyword_rules", []), start=1):
        if not isinstance(item, dict) or not item.get("name"):
            continue
        dest = _normalize_profile_vars(str(item.get("folder") or item.get("destination") or "Other"))
        rules.append(
            Rule(
                id=f"v2-kw-{idx}",
                name=str(item["name"]),
                destination=dest,
                keywords=list(item.get("match") if "match" in item else item.get("keywords", [])),
                domains=list(item.get("sites") if "sites" in item else item.get("domains", [])),
                extensions=list(item.get("extensions", [])),
                enabled=bool(item.get("enabled", True)),
            )
        )

    cat_map = dict(DEFAULT_CATEGORY_MAP)
    disabled_exts: set[str] = set()
    enabled_override_exts: set[str] = set()
    for item in raw.get("extension_rules", []):
        if not isinstance(item, dict):
            continue
        folder = str(item.get("folder", "")).strip()
        exts = _normalize_ext_list(item.get("extensions", []))
        if not item.get("enabled", True):
            disabled_exts.update(exts)
            continue
        if not folder:
            continue
        for ext in exts:
            cat_map[ext] = folder
            enabled_override_exts.add(ext)
    for ext in disabled_exts - enabled_override_exts:
        cat_map.pop(ext, None)

    gcode_dest = str(raw.get("gcode_destination") or "").strip()
    if gcode_dest:
        for ext in (".gcode", ".bgcode", ".gco", ".g"):
            cat_map[ext] = gcode_dest
    haas_dest = str(raw.get("haas_destination") or "").strip()
    if haas_dest:
        for ext in (".nc", ".tap", ".ngc"):
            cat_map[ext] = haas_dest

    mw_dest = str(raw.get("makerworld_destination") or "").strip()
    if mw_dest:
        has_mw = any(d.lower() == "makerworld.com" for r in rules for d in r.domains)
        if not has_mw:
            rules.append(
                Rule(
                    id="v2-makerworld",
                    name="MakerWorld Downloads",
                    destination=mw_dest,
                    domains=["makerworld.com"],
                    extensions=[".3mf", ".stl", ".step", ".stp", ".zip"],
                    enabled=True,
                )
            )

    type_subs = dict(DEFAULT_TYPE_SUBFOLDERS)
    custom_names = type_folders.get("names") if isinstance(type_folders.get("names"), dict) else {}
    for ext, name in custom_names.items():
        norm_ext = (ext if str(ext).startswith(".") else "." + str(ext)).lower()
        name_str = str(name).strip()
        if name_str:
            type_subs[norm_ext] = name_str
        else:
            type_subs.pop(norm_ext, None)

    cfg = Config(
        watch_folder=watch_folder,
        settle_seconds=settle_seconds,
        default_folder=str(raw.get("default_folder") or "Other"),
        use_type_subfolders=use_type_subfolders,
        notifications_enabled=bool(raw.get("notifications_enabled", raw.get("notifications", True))),
        ribbon_timeout_seconds=float(
            raw.get("ribbon_timeout_seconds") or raw.get("notification_timeout_seconds") or 6.0
        ),
        hold_3mf_enabled=hold_3mf_enabled,
        hold_3mf_days=hold_3mf_days,
        quick_switcher_enabled=bool(raw.get("quick_switcher_enabled", raw.get("batch_handoff", {}).get("enabled", True) if isinstance(raw.get("batch_handoff"), dict) else True)),
        quick_switcher_timeout_seconds=float(raw.get("quick_switcher_timeout_seconds", raw.get("batch_handoff", {}).get("timeout_seconds", 300.0) if isinstance(raw.get("batch_handoff"), dict) else 300.0)),
        quick_switcher_3d_timeout_hours=float(raw.get("quick_switcher_3d_timeout_hours", raw.get("batch_handoff", {}).get("3d_timeout_hours", 12.0) if isinstance(raw.get("batch_handoff"), dict) else 12.0)),
        quick_switcher_hotkey=str(raw.get("quick_switcher_hotkey", raw.get("batch_handoff", {}).get("hotkey_latest", "Ctrl+G") if isinstance(raw.get("batch_handoff"), dict) else "Ctrl+G")),
        quick_switcher_hotkey_all=str(raw.get("quick_switcher_hotkey_all", raw.get("batch_handoff", {}).get("hotkey_all", "Ctrl+Shift+G") if isinstance(raw.get("batch_handoff"), dict) else "Ctrl+Shift+G")),
        quick_switcher_hotkey_copy=str(raw.get("quick_switcher_hotkey_copy", raw.get("batch_handoff", {}).get("hotkey_copy", "Ctrl+Shift+C") if isinstance(raw.get("batch_handoff"), dict) else "Ctrl+Shift+C")),
        rules=rules,
        category_map=cat_map,
        type_subfolders=type_subs,
        ignore_extensions=list(raw.get("ignore_extensions") or DEFAULT_IGNORE_EXTENSIONS),
        ignore_names=list(raw.get("ignore_names") or DEFAULT_IGNORE_NAMES),
    )
    from download_sorter.architecture import architecture_from_config

    cfg.architecture = architecture_from_config(cfg).to_dict()
    return cfg


def carry_over_setup(
    source_path: Path,
    current_config: Config | None = None,
    *,
    merge_rules_only: bool = False,
) -> tuple[Config, dict[str, Any]]:
    """Carry over an existing v2.x/v3 setup & rules cleanly and rebuild Folder Architecture.

    Returns ``(new_config, summary_dict)``.
    """
    from download_sorter.architecture import architecture_from_config

    raw = json.loads(Path(source_path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Invalid setup file at {source_path}: expected JSON object")

    source_schema = int(raw.get("schema_version") or 2)
    imported = import_v2_config(source_path)

    if merge_rules_only and current_config is not None:
        merged = copy.deepcopy(current_config)
        existing_keys = {(r.name.lower(), r.destination.lower()) for r in merged.rules}
        added_rules = 0
        for rule in imported.rules:
            key = (rule.name.lower(), rule.destination.lower())
            if key not in existing_keys:
                merged.rules.append(Rule.from_dict(rule.to_dict()))
                existing_keys.add(key)
                added_rules += 1
        merged.category_map.update(imported.category_map)
        merged.type_subfolders.update(imported.type_subfolders)
        arch = architecture_from_config(merged)
        merged.architecture = arch.to_dict()
        summary = {
            "source_schema": source_schema,
            "mode": "merge_rules",
            "rules_imported": added_rules,
            "total_rules": len(merged.rules),
            "categories_imported": len(merged.category_map),
            "subfolders_imported": len(merged.type_subfolders),
            "hold_3mf_enabled": merged.hold_3mf_enabled,
            "hold_3mf_days": merged.hold_3mf_days,
            "watch_folder": merged.watch_folder,
            "tier_count": arch.tier_count,
            "arch_nodes": len(arch.nodes),
        }
        return merged, summary

    if current_config is not None:
        imported.tutorial_completed = current_config.tutorial_completed
        # A setup file never turns the Claude connection on or off: that stays this PC's choice.
        imported.claude_connection_enabled = current_config.claude_connection_enabled
    arch = architecture_from_config(imported)
    imported.architecture = arch.to_dict()
    summary = {
        "source_schema": source_schema,
        "mode": "full_carry_over",
        "rules_imported": len(imported.rules),
        "total_rules": len(imported.rules),
        "categories_imported": len(imported.category_map),
        "subfolders_imported": len(imported.type_subfolders),
        "hold_3mf_enabled": imported.hold_3mf_enabled,
        "hold_3mf_days": imported.hold_3mf_days,
        "watch_folder": imported.watch_folder,
        "tier_count": arch.tier_count,
        "arch_nodes": len(arch.nodes),
    }
    return imported, summary


def export_setup_file(config: Config, dest_path: Path) -> Path:
    """Export the full setup, rules, and Folder Architecture as a portable JSON file."""
    data = config.to_dict()
    data["watch_folder"] = _portable_path_str(config.watch_folder)
    data["exported_from"] = "Download Sorter v3"
    target = Path(dest_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return target


# What an edit on the Folders screen may change. These belong together, so they are
# always put back or saved as one.
_FOLDER_SETTINGS = frozenset(
    {"rules", "projects", "category_map", "type_subfolders", "use_type_subfolders", "architecture", "default_folder",
     "kept_name_folders"}
)


def keep_newer_settings(target: Config, before: Config, after: Config, current: Config) -> Config:
    """``target`` with every other setting as it is now.

    For a folder edit saved (or undone) some time after it was made from ``before``
    into ``after``: pausing, or anything else changed in Settings since, stays changed.
    """
    out = copy.deepcopy(target)
    for f in fields(Config):
        if f.name not in _FOLDER_SETTINGS and getattr(before, f.name) == getattr(after, f.name):
            setattr(out, f.name, copy.deepcopy(getattr(current, f.name)))
    return out
