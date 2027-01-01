"""Same folder in two places: find a folder kept twice and put the two copies together.

Read-only and Qt-free, apart from ``prune_kept_copies``. A folder kept twice is,
for example, "Carvera Tool Files" in both Documents and OneDrive › Documents. Two
folders count as the same folder only when they have the same name *and* share
many files (same path inside, same size, same quick fingerprint). A shared name
alone is never enough. Names that describe a kind of file or a place ("Images",
"Projects", "Archive", years) are never compared, and neither are code or program
folders.

Putting them together (``SorterService.combine_twin_folders``), with one Undo:

* Files only in the other copy move into the kept copy, at the same place inside.
* Files in both copies are compared by their whole contents (SHA-256). An exact
  copy is not thrown away and not sent to Downloads › Duplicates (that would fill
  the inbox again): it goes to the app's own backup space, ``Kept copies``, next
  to its settings, for ``KEPT_COPIES_DAYS`` days, then to the Recycle Bin.
* Files with the same name but different contents are **conflicts**: neither is
  chosen, both stay where they are, and the sheet lists them for the person.
* Files that are online-only in OneDrive (or another cloud folder) are never
  read, so they are never downloaded by the check; they stay where they are.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
import json
import logging
import os
from pathlib import Path
import re
import sys
import time
from typing import TYPE_CHECKING

from download_sorter.fs_ops import compute_sparse_hash, files_are_identical, is_cloud_placeholder

if TYPE_CHECKING:
    from download_sorter.config import Config

# How deep below each place to look for folders (1 = folders directly inside).
LOOK_DEPTH = 2
# Never read more than this many files from one folder while comparing.
MAX_FILES_PER_FOLDER = 5_000
MAX_FOLDERS_PER_PLACE = 3_000
# Same folder: at least this many shared files, and this share of the smaller copy.
MIN_SAME = 3
SURE_SHARE = 0.6
MAX_TWINS = 20
# Exact copies set aside by a combine stay this long in the app's backup space.
KEPT_COPIES_DAYS = 30
KEPT_COPIES_DIR = "Kept copies"
MANIFEST = "kept.json"
# Names listed on the sheet for conflicts and files left in place.
MAX_LISTED = 8

_SKIP = frozenset(
    {
        ".staging", "duplicates", "_duplicates", "$recycle.bin", "system volume information",
        "appdata", "application data", "my music", "my pictures", "my videos", KEPT_COPIES_DIR.lower(),
    }
)
# Names that say what kind of file or what sort of place, not one thing.
_GENERIC = frozenset(
    {
        "images", "image", "pictures", "photos", "screenshots", "documents", "docs", "videos", "music", "audio",
        "downloads", "desktop", "archives", "installers", "code", "3d models", "models", "school", "work",
        "personal", "camera roll", "saved pictures", "attachments", "shared", "public", "templates",
        "custom office templates", "my shapes", "zoom", "fonts", "github", "onedrive", "icloud drive", "new folder",
    }
)
# Tests point this at a temporary folder so the check never reads a real user folder.
HOME_OVERRIDE: Path | None = None
_IGNORED_FILES = frozenset({"desktop.ini", "thumbs.db", ".ds_store"})


@dataclass
class TwinFolder:
    """One folder kept in two places, as the check saw it."""

    name: str
    a: str  # full path of one copy
    b: str  # full path of the other
    a_place: str  # "Documents", "OneDrive › Documents"...
    b_place: str
    same: int  # in both, same size and fingerprint (confirmed in full when combining)
    only_a: int
    only_b: int
    conflicts: list[str] = field(default_factory=list)  # same path inside, different contents
    online_only: int = 0  # files only in the cloud: never read, never moved
    keep: str = ""  # which copy is kept (a or b) unless the person picks the other

    @property
    def other(self) -> str:
        return self.b if self.keep == self.a else self.a

    def only_in(self, path: str) -> int:
        return self.only_a if path == self.a else self.only_b

    def place_of(self, path: str) -> str:
        return self.a_place if path == self.a else self.b_place

    @property
    def total(self) -> int:
        return self.same + self.only_a + self.only_b + len(self.conflicts)


@dataclass
class TwinScan:
    twins: list[TwinFolder] = field(default_factory=list)
    places: list[str] = field(default_factory=list)
    seconds: float = 0.0


@dataclass
class CombinePlan:
    """What putting ``other`` into ``keep`` would do, read from disk just before it runs."""

    moves: list[tuple[Path, str]] = field(default_factory=list)  # (file in other, path inside keep)
    copies: list[tuple[Path, str]] = field(default_factory=list)  # exact copies of a file in keep
    conflicts: list[str] = field(default_factory=list)  # same path, different contents: both stay
    online_only: list[str] = field(default_factory=list)  # cloud-only files: stay where they are


@dataclass(frozen=True)
class _Entry:
    size: int
    online: bool


def _key(name: str) -> str:
    return " ".join(re.split(r"[\s_\-]+", name.strip().lower()))


def _is_generic(name: str) -> bool:
    from download_sorter.checkup import _is_place_name

    k = _key(name)
    return k in _GENERIC or _is_place_name(k) or _is_place_name(name) or len(k) < 3


def _is_bundle(path: Path) -> bool:
    """A code or program folder (the same test Tidy and the checkup use): never compared."""
    try:
        from download_sorter.checkup import _is_bundle as checkup_bundle

        return checkup_bundle(path)
    except OSError:
        return True


def places_to_look(cfg: Config | None, downloads: Path, *, home: Path | None = None, extra: Iterable[Path] = ()) -> list[tuple[str, Path]]:
    """(label, folder) for each place the check looks in, that is really there.

    Downloads, the person's other places, Documents, Desktop, OneDrive › Documents,
    OneDrive › Desktop, OneDrive's own top and iCloud Drive.
    """
    home = (HOME_OVERRIDE or Path.home()) if home is None else Path(home)
    cands: list[tuple[str, Path]] = [("Downloads", Path(downloads))]
    for place in getattr(cfg, "other_places", []) or []:
        cands.append((place.name, Path(place.path)))
    cands += [("Documents", home / "Documents"), ("Desktop", home / "Desktop")]
    env_od = None if HOME_OVERRIDE is not None else (os.environ.get("OneDrive") or os.environ.get("OneDriveConsumer"))
    od = Path(env_od) if env_od else home / "OneDrive"
    cands += [("OneDrive › Documents", od / "Documents"), ("OneDrive › Desktop", od / "Desktop"), ("OneDrive", od)]
    cands += [("iCloud Drive", home / "iCloudDrive")]
    cands += [(p.name, Path(p)) for p in extra]
    out: list[tuple[str, Path]] = []
    seen: set[str] = set()
    for label, p in cands:
        try:
            if not p.is_dir():
                continue
            real = p.resolve()
        except OSError:
            continue
        k = os.path.normcase(str(real))
        if k in seen:
            continue
        seen.add(k)
        out.append((label, real))
    return out


def _folders_near_top(root: Path, depth: int) -> list[Path]:
    out: list[Path] = []
    level = [root]
    for _ in range(depth):
        nxt: list[Path] = []
        for d in level:
            try:
                entries = sorted(os.scandir(d), key=lambda e: e.name.lower())
            except OSError:
                continue
            for e in entries:
                try:
                    if e.is_symlink() or not e.is_dir(follow_symlinks=False):
                        continue
                except OSError:
                    continue
                if e.name.startswith((".", "$", "~")) or e.name.lower() in _SKIP:
                    continue
                p = Path(e.path)
                out.append(p)
                if len(out) >= MAX_FOLDERS_PER_PLACE:
                    return out
                if not _is_bundle(p):
                    nxt.append(p)
        level = nxt
    return out


def _file_map(folder: Path, cap: int = MAX_FILES_PER_FOLDER) -> dict[str, _Entry] | None:
    """Path inside (lower case, forward slashes) -> size and cloud state, or None for a code or program folder."""
    out: dict[str, _Entry] = {}
    for dirpath, dirnames, filenames in os.walk(folder):
        here = Path(dirpath)
        if here != folder and _is_bundle(here) or here == folder and _is_bundle(folder):
            return None
        dirnames[:] = [
            d for d in dirnames if not d.startswith((".", "$", "~")) and d.lower() not in _SKIP and not os.path.islink(here / d)
        ]
        for n in filenames:
            if n.lower() in _IGNORED_FILES or n.startswith("~$"):
                continue
            p = here / n
            try:
                if p.is_symlink():
                    continue
                st = os.stat(p, follow_symlinks=False)
            except OSError:
                continue
            rel = p.relative_to(folder).as_posix().lower()
            out[rel] = _Entry(int(st.st_size), is_cloud_placeholder(p))
            if len(out) >= cap:
                return out
    return out


def _real_name(folder: Path, rel_lower: str) -> Path:
    """The file at ``rel_lower`` inside ``folder`` with its real spelling (the map keeps lower case)."""
    here = folder
    for part in rel_lower.split("/"):
        nxt = None
        try:
            for e in os.scandir(here):
                if e.name.lower() == part:
                    nxt = Path(e.path)
                    break
        except OSError:
            return folder.joinpath(*rel_lower.split("/"))
        if nxt is None:
            return folder.joinpath(*rel_lower.split("/"))
        here = nxt
    return here


def _quick_same(a: Path, b: Path, size: int) -> bool:
    """Same quick fingerprint (start, middle and end of the file). Confirmed in full before anything moves."""
    try:
        return compute_sparse_hash(a, size) == compute_sparse_hash(b, size)
    except OSError:
        return False


def _inside(a: Path, b: Path) -> bool:
    return a == b or b in a.parents or a in b.parents


def _inside_or_same(path: Path, folder: Path) -> bool:
    return path == folder or folder in path.parents


def _pick_keep(a: Path, b: Path, a_label: str, b_label: str, a_n: int, b_n: int) -> Path:
    """Keep the backed-up copy (OneDrive, iCloud) first, then the one outside Downloads, then the bigger one."""

    def score(p: Path, label: str, n: int) -> tuple[int, int, int]:
        s = str(p).lower()
        synced = int("onedrive" in s or "icloud" in s)
        in_downloads = int(label == "Downloads")
        return (synced, -in_downloads, n)

    return a if score(a, a_label, a_n) >= score(b, b_label, b_n) else b


def find_twins(
    cfg: Config | None,
    downloads: Path,
    *,
    home: Path | None = None,
    places: list[tuple[str, Path]] | None = None,
    depth: int = LOOK_DEPTH,
) -> TwinScan:
    """Look for folders kept in two places. Reads names, sizes and small samples; changes nothing."""
    started = time.perf_counter()
    places = places_to_look(cfg, downloads, home=home) if places is None else places
    scan = TwinScan(places=[label for label, _ in places])
    by_name: dict[str, list[tuple[str, Path, Path]]] = {}
    for label, root in places:
        for folder in _folders_near_top(root, depth):
            if _is_generic(folder.name):
                continue
            by_name.setdefault(_key(folder.name), []).append((label, root, folder))
    cache: dict[str, dict[str, _Entry] | None] = {}

    def files_of(p: Path) -> dict[str, _Entry] | None:
        k = str(p)
        if k not in cache:
            cache[k] = _file_map(p)
        return cache[k]

    used: list[Path] = []
    # Shallow folders first, so a twin's own subfolders are never offered on their own.
    for _name, hits in sorted(by_name.items(), key=lambda kv: (min(len(h[2].parts) for h in kv[1]), kv[0])):
        if len(hits) < 2:
            continue
        for i in range(len(hits)):
            for j in range(i + 1, len(hits)):
                la, ra, fa = hits[i]
                lb, rb, fb = hits[j]
                if ra == rb or _inside(fa, fb) or _inside(fa, rb) or _inside(fb, ra):
                    continue
                if any(_inside_or_same(fa, u) or _inside_or_same(fb, u) for u in used):
                    continue
                ma, mb = files_of(fa), files_of(fb)
                if not ma or not mb:
                    continue
                shared = [k for k in ma if k in mb]
                same_size = [k for k in shared if ma[k].size == mb[k].size]
                smaller = min(len(ma), len(mb))
                if len(same_size) < min(MIN_SAME, smaller) or not same_size:
                    continue
                if len(same_size) / max(1, smaller) < SURE_SHARE:
                    continue
                same = 0
                online = 0
                conflicts: list[str] = []
                for k in shared:
                    ea, eb = ma[k], mb[k]
                    if ea.online or eb.online:
                        online += 1  # never read a cloud-only file: that would download it
                    elif ea.size != eb.size:
                        conflicts.append(k)
                    elif _quick_same(_real_name(fa, k), _real_name(fb, k), ea.size):
                        same += 1
                    else:
                        conflicts.append(k)
                if same < min(MIN_SAME, smaller) or not same:
                    continue
                online += sum(1 for k, e in ma.items() if k not in mb and e.online)
                online += sum(1 for k, e in mb.items() if k not in ma and e.online)
                keep = _pick_keep(fa, fb, la, lb, len(ma), len(mb))
                scan.twins.append(
                    TwinFolder(
                        name=fa.name,
                        a=str(fa),
                        b=str(fb),
                        a_place=_where(la, ra, fa),
                        b_place=_where(lb, rb, fb),
                        same=same,
                        only_a=sum(1 for k, e in ma.items() if k not in mb and not e.online),
                        only_b=sum(1 for k, e in mb.items() if k not in ma and not e.online),
                        conflicts=sorted(conflicts),
                        online_only=online,
                        keep=str(keep),
                    )
                )
                used.extend([fa, fb])
                if len(scan.twins) >= MAX_TWINS:
                    scan.seconds = time.perf_counter() - started
                    return scan
    scan.seconds = time.perf_counter() - started
    return scan


def _where(label: str, root: Path, folder: Path) -> str:
    parent = folder.parent
    if parent == root:
        return label
    try:
        rest = parent.relative_to(root).as_posix().split("/")
    except ValueError:
        return label
    return " › ".join([label, *rest])


def plan_combine(keep: Path, other: Path) -> CombinePlan:
    """Read both copies again and say what moving ``other`` into ``keep`` would do.

    Files in both are compared by their whole contents here, just before anything
    moves. Cloud-only files are never read.
    """
    plan = CombinePlan()
    for dirpath, dirnames, filenames in os.walk(other):
        here = Path(dirpath)
        dirnames[:] = sorted(d for d in dirnames if not os.path.islink(here / d) and not d.startswith((".", "$", "~")))
        for n in sorted(filenames):
            if n.lower() in _IGNORED_FILES or n.startswith("~$"):
                continue
            src = here / n
            if os.path.islink(src):
                continue
            rel = src.relative_to(other).as_posix()
            target = keep.joinpath(*rel.split("/"))
            if is_cloud_placeholder(src):
                plan.online_only.append(rel)
                continue
            try:
                exists = target.exists() or target.is_symlink()
            except OSError:
                exists = True
            if not exists:
                plan.moves.append((src, rel))
            elif target.is_file() and not is_cloud_placeholder(target) and files_are_identical(src, target):
                plan.copies.append((src, rel))
            elif target.is_file() and is_cloud_placeholder(target):
                plan.online_only.append(rel)
            else:
                plan.conflicts.append(rel)
    return plan


def why_text(twin: TwinFolder, keep: str | None = None) -> str:
    keep = keep or twin.keep
    other = twin.b if keep == twin.a else twin.a
    only = twin.only_in(other)
    bits = [f"{twin.same} file{'s are' if twin.same != 1 else ' is'} in both"]
    if only:
        bits.append(f"{only} only in {twin.place_of(other)} move into the {twin.place_of(keep)} copy")
    bits.append(
        f"Exact copies are kept for {KEPT_COPIES_DAYS} days in the app's backup space, then go to the Recycle Bin"
    )
    return ". ".join(bits) + "."


def conflicts_text(twin: TwinFolder) -> str:
    """The Conflicts group: same name, different contents. Neither is chosen for you."""
    if not twin.conflicts:
        return ""
    names = [c.split("/")[-1] for c in twin.conflicts[:MAX_LISTED]]
    more = len(twin.conflicts) - len(names)
    listed = ", ".join(names) + (f" and {more} more" if more > 0 else "")
    n = len(twin.conflicts)
    return (
        f"{n} file{'s have' if n != 1 else ' has'} the same name but different contents ({listed}). "
        "Both copies stay where they are for you to decide."
    )


HEADS_UP = "Programs such as Carvera or SOLIDCast may still look for files in the old place."


# --- the app's backup space --------------------------------------------------


def kept_copies_root(data_dir: Path) -> Path:
    return Path(data_dir) / KEPT_COPIES_DIR


def start_kept_batch(data_dir: Path, batch_id: str, keep: Path, other: Path) -> Path:
    """Make the folder for one combine's exact copies, with a note of when and from where."""
    folder = kept_copies_root(data_dir) / batch_id
    folder.mkdir(parents=True, exist_ok=True)
    note = {"made_at": time.time(), "kept": str(keep), "from": str(other), "days": KEPT_COPIES_DAYS}
    (folder / MANIFEST).write_text(json.dumps(note, indent=2), encoding="utf-8")
    return folder


def prune_kept_copies(data_dir: Path, *, now: float | None = None, recycle=None) -> int:  # noqa: ANN001
    """Send kept copies older than ``KEPT_COPIES_DAYS`` to the Recycle Bin. Returns how many batches went.

    Only folders inside the app's own ``Kept copies`` folder are touched, and files
    are never deleted outright: off Windows (no Recycle Bin call) nothing happens.
    """
    root = kept_copies_root(data_dir)
    if not root.is_dir():
        return 0
    if recycle is None:
        if sys.platform != "win32":
            return 0
        from download_sorter.fs_ops import _send_to_recycle_bin_win32 as recycle
        from download_sorter.fs_ops import has_recycle_bin

        if not has_recycle_bin(root):
            return 0
    now = time.time() if now is None else now
    gone = 0
    for batch in sorted(p for p in root.iterdir() if p.is_dir() and not p.is_symlink()):
        try:
            note = json.loads((batch / MANIFEST).read_text(encoding="utf-8"))
            made = float(note.get("made_at", 0))
        except (OSError, ValueError):
            made = batch.stat().st_mtime
        if now - made < KEPT_COPIES_DAYS * 86400:
            continue
        files = [str(p) for p in batch.rglob("*") if p.is_file() and not p.is_symlink() and p.name != MANIFEST]
        try:
            ok = recycle(files) if files else True
        except Exception as exc:  # noqa: BLE001 - try again next start
            logging.warning("Could not send kept copies in %s to the Recycle Bin: %s", batch, exc)
            continue
        if not ok:
            continue
        try:
            (batch / MANIFEST).unlink(missing_ok=True)
        except OSError:
            pass
        for dirpath, _dirs, _files in sorted(os.walk(batch), key=lambda t: -len(t[0])):
            try:
                os.rmdir(dirpath)
            except OSError:
                pass
        gone += 1
    return gone


__all__ = [
    "HEADS_UP",
    "KEPT_COPIES_DAYS",
    "CombinePlan",
    "TwinFolder",
    "TwinScan",
    "conflicts_text",
    "find_twins",
    "kept_copies_root",
    "places_to_look",
    "plan_combine",
    "prune_kept_copies",
    "start_kept_batch",
    "why_text",
]
