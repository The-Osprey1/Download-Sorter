"""Build the Microsoft Store package (.msix) for Download Sorter.

Why a Store package: Windows' Smart App Control blocks unsigned apps, and a
signing certificate costs money. The Microsoft Store signs an .msix package for
free when it accepts it, and Smart App Control trusts apps from the Store.

Run after the app stage of ``build_release.py``::

    python build_release.py --stage app
    python build_store_package.py

It copies ``dist/DownloadSorter`` into ``dist/store-layout`` (leaving out the
classic uninstaller, which the Store copy does not use), draws the tile pictures
from ``DownloadSorter.ico``, writes ``AppxManifest.xml`` from
``packaging/store/AppxManifest.xml.in``, and, on Windows with the Windows SDK,
packs ``dist/DownloadSorter-v<version>-store-x64.msix`` for upload to Partner Center.

The package is not signed here: the Store signs it. To try the layout on your own
PC first, turn on Developer Mode and run (PowerShell)::

    Add-AppxPackage -Register dist\\store-layout\\AppxManifest.xml
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parent
APP_DIR = ROOT / "dist" / "DownloadSorter"
LAYOUT_DIR = ROOT / "dist" / "store-layout"
STORE_DIR = ROOT / "packaging" / "store"
TEMPLATE = STORE_DIR / "AppxManifest.xml.in"
IDENTITY_FILE = STORE_DIR / "identity.json"
ICON = ROOT / "DownloadSorter.ico"

DESCRIPTION = "Sorts new downloads into the folders you design."

# Files that belong to the classic installer only. Windows removes a Store app itself.
CLASSIC_ONLY = re.compile(r"^(uninstall.*\.(ps1|bat)|unins\d{3}\.(exe|dat)|DownloadSorter\.cmd)$", re.IGNORECASE)

# Tile pictures the manifest names: file name -> (width, height).
TILES: dict[str, tuple[int, int]] = {
    "StoreLogo.png": (50, 50),
    "Square44x44Logo.png": (44, 44),
    "Square150x150Logo.png": (150, 150),
    "Wide310x150Logo.png": (310, 150),
}

# Values used with --test-identity, for trying the package on your own PC only.
TEST_IDENTITY = {
    "identity_name": "DownloadSorter.LocalTest",
    "publisher": "CN=DownloadSorterLocalTest",
    "publisher_display_name": "Download Sorter (local test)",
}


class StoreBuildError(Exception):
    """A problem the person building must fix; the message says how."""


def store_version(version: str) -> str:
    """``4.0.1`` or ``4.0.1-rc.2`` -> ``4.0.1.0``. The Store keeps the last number for itself."""
    numbers = re.match(r"^\s*v?(\d+)\.(\d+)\.(\d+)", version or "")
    if not numbers:
        raise StoreBuildError(f"Can't turn the app version {version!r} into a Store version.")
    major, minor, build = (int(n) for n in numbers.groups())
    if major > 65535 or minor > 65535 or build > 65535:
        raise StoreBuildError(f"Store version parts must be 65535 or less, got {version!r}.")
    return f"{major}.{minor}.{build}.0"


def load_identity(path: Path = IDENTITY_FILE) -> dict[str, str]:
    """The three Partner Center values from ``identity.json``; raises when any is missing."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise StoreBuildError(f"Can't read {path}: {exc}") from exc
    identity = {key: str(data.get(key, "")).strip() for key in TEST_IDENTITY}
    missing = [key for key, value in identity.items() if not value]
    if missing:
        raise StoreBuildError(
            f"{path.name} is missing {', '.join(missing)}. Copy them from Partner Center > "
            "your app > Product management > Product identity, or use --test-identity to try "
            "the package on this PC."
        )
    if not identity["publisher"].startswith("CN="):
        raise StoreBuildError(f"The publisher in {path.name} should start with CN= (copy it exactly).")
    return identity


def render_manifest(identity: dict[str, str], version: str, template: Path = TEMPLATE) -> str:
    """Fill ``AppxManifest.xml.in`` with the identity, version and description."""
    text = template.read_text(encoding="utf-8")
    values = {
        "identity_name": identity["identity_name"],
        "publisher": identity["publisher"],
        "publisher_display_name": identity["publisher_display_name"],
        "version": store_version(version),
        "description": DESCRIPTION,
    }
    for key, value in values.items():
        text = text.replace("{" + key + "}", escape(value, {'"': "&quot;"}))
    leftover = re.findall(r"\{[a-z_]+\}", text)
    if leftover:
        raise StoreBuildError(f"The manifest template still has {', '.join(sorted(set(leftover)))}.")
    return text


def copy_app(app_dir: Path = APP_DIR, layout_dir: Path = LAYOUT_DIR) -> list[str]:
    """Copy the built app into a fresh layout folder; returns the names left out."""
    for exe in ("DownloadSorter.exe", "DownloadSorter-cli.exe"):
        if not (app_dir / exe).is_file():
            raise StoreBuildError(f"{app_dir / exe} is missing. Run: python build_release.py --stage app")
    if layout_dir.exists():
        shutil.rmtree(layout_dir)
    left_out: list[str] = []

    def _ignore(_folder: str, names: list[str]) -> list[str]:
        skipped = [name for name in names if CLASSIC_ONLY.match(name)]
        left_out.extend(skipped)
        return skipped

    shutil.copytree(app_dir, layout_dir, ignore=_ignore)
    return sorted(left_out)


def draw_tiles(assets_dir: Path, icon: Path = ICON) -> list[Path]:
    """Draw the Store tile pictures from the app icon, centred on a clear background."""
    from PIL import Image

    assets_dir.mkdir(parents=True, exist_ok=True)
    with Image.open(icon) as ico:
        sizes = sorted(ico.info.get("sizes", {ico.size}), key=lambda s: s[0] * s[1])
        ico.size = sizes[-1]  # the largest picture in the .ico
        source = ico.convert("RGBA")
    written: list[Path] = []
    for name, (width, height) in TILES.items():
        canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        side = min(width, height)
        # Small icons fill their square; larger tiles leave a little room around the icon.
        side = side if side <= 50 else int(side * 0.66)
        picture = source.resize((side, side), Image.Resampling.LANCZOS)
        canvas.alpha_composite(picture, ((width - side) // 2, (height - side) // 2))
        out = assets_dir / name
        canvas.save(out, format="PNG")
        written.append(out)
    return written


def find_makeappx(env: dict[str, str] | None = None) -> Path | None:
    """The newest ``makeappx.exe`` from the Windows SDK, or None."""
    env = dict(os.environ if env is None else env)
    on_path = shutil.which("makeappx.exe", path=env.get("PATH"))
    if on_path:
        return Path(on_path)
    kits = Path(env.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Windows Kits" / "10" / "bin"
    found = sorted(kits.glob(r"*/x64/makeappx.exe"), key=lambda p: [int(x) for x in re.findall(r"\d+", p.parent.parent.name)])
    return found[-1] if found else None


def build(*, test_identity: bool = False, if_ready: bool = False, pack: bool = True) -> int:
    sys.path.insert(0, str(ROOT))
    import about

    try:
        identity = dict(TEST_IDENTITY) if test_identity else load_identity()
    except StoreBuildError as exc:
        if if_ready:
            print(f"[SKIP] Store package not built: {exc}")
            return 0
        raise
    version = about.__version__
    left_out = copy_app()
    if left_out:
        print(f"[*] Left out (classic installer only): {', '.join(left_out)}")
    draw_tiles(LAYOUT_DIR / "Assets")
    (LAYOUT_DIR / "AppxManifest.xml").write_text(render_manifest(identity, version), encoding="utf-8")
    print(f"[OK] Store layout ready at {LAYOUT_DIR} (version {store_version(version)})")
    if not pack:
        return 0
    makeappx = find_makeappx()
    if makeappx is None:
        print("[WARNING] makeappx.exe (Windows SDK) not found; the layout was made but not packed.")
        return 0 if sys.platform != "win32" else 1
    suffix = "-local-test" if test_identity else ""
    out = ROOT / "dist" / f"DownloadSorter-v{version}-store-x64{suffix}.msix"
    res = subprocess.run([str(makeappx), "pack", "/d", str(LAYOUT_DIR), "/p", str(out), "/o"], check=False)
    if res.returncode != 0:
        print(f"[ERROR] makeappx failed with exit code {res.returncode}")
        return res.returncode
    print(f"[OK] Store package: {out}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--test-identity", action="store_true", help="Use a made-up identity to try it on this PC.")
    parser.add_argument("--if-ready", action="store_true", help="Skip quietly when identity.json is not filled in.")
    parser.add_argument("--layout-only", action="store_true", help="Make dist/store-layout but don't pack it.")
    args = parser.parse_args(argv)
    try:
        return build(test_identity=args.test_identity, if_ready=args.if_ready, pack=not args.layout_only)
    except StoreBuildError as exc:
        print(f"[ERROR] {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
