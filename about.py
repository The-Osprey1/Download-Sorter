"""Single source of truth for Download Sorter's name, version, and attribution.

Every surface that shows credit (tray, status, CLI ``--version``, setup/update
scripts, packaging metadata) reads from here so the credit line can
never drift between places.
"""

from __future__ import annotations

APP_NAME = "Download Sorter"
__version__ = "4.4.0"
AUTHOR = "Devyn Fidel"
YEAR = 2026
CREDIT = f"Made by {AUTHOR} ({YEAR})"
REPO_URL = "https://github.com/The-Osprey1/Download-Sorter"
LICENSE_NAME = "MIT"
