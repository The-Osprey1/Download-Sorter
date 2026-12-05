"""One-time repairs for setups saved by older betas.

Before 4.0.0-beta.3's fix, the first edit on the Folders screen saved a folder
tree that was missing most type subfolders (Images\\PNG, 3D Models\\CNC and
others), so those files began landing loose in the main folder. The repair puts
the missing subfolders back and moves the loose files of those types into them.

A second repair handles a type the person has their own folder for. When they
use a folder of their own for G-code (say ``Code\\G-Code``), the built-in places
for it (``3D Models`` and ``3D Models\\G-Code``) must stop listing it, or the app
keeps offering ``3D Models`` for those files.

A third repair adds file types the built-in list gained after the setup was saved
(``.ics``, ``.m``, camera raw photos). They go to a main folder the setup already
has, so no new folder is ever made.

Each repair runs once: its mark is saved in ``Config.repairs_done``. New setups
start with every mark, so they never run a repair.
"""

from __future__ import annotations

from collections.abc import Callable
import copy
from dataclasses import dataclass, field
import uuid

from download_sorter.architecture import (
    ArchNode,
    FolderArchitecture,
    apply_architecture_to_config,
    architecture_from_config,
)
from download_sorter.config import (
    DEFAULT_CATEGORY_MAP,
    REPAIR_CAD_INSIDE_3D_MODELS,
    DEFAULT_TYPE_SUBFOLDERS,
    REPAIR_LOST_SUBFOLDERS,
    REPAIR_NEW_TYPES,
    REPAIR_OWN_TYPE_FOLDERS,
    REPAIR_TYPE_SUBFOLDERS,
    TYPES_ADDED_SINCE_V3,
    Config,
)


@dataclass
class RestoredFolder:
    parent: str  # a top folder in Downloads, like "Images"
    name: str  # the type subfolder, like "PNG"
    extensions: list[str] = field(default_factory=list)

    @property
    def path(self) -> str:
        return f"{self.parent}\\{self.name}"


def needs_type_subfolder_repair(cfg: Config) -> bool:
    return REPAIR_TYPE_SUBFOLDERS not in cfg.repairs_done or REPAIR_LOST_SUBFOLDERS not in cfg.repairs_done


def needs_new_types_repair(cfg: Config) -> bool:
    return REPAIR_NEW_TYPES not in cfg.repairs_done


def needs_cad_repair(cfg: Config) -> bool:
    return REPAIR_CAD_INSIDE_3D_MODELS not in cfg.repairs_done


def needs_any_repair(cfg: Config) -> bool:
    return (
        needs_type_subfolder_repair(cfg)
        or needs_own_type_folder_repair(cfg)
        or needs_new_types_repair(cfg)
        or needs_cad_repair(cfg)
    )


def needs_own_type_folder_repair(cfg: Config) -> bool:
    return REPAIR_OWN_TYPE_FOLDERS not in cfg.repairs_done


def _plain(name: str) -> str:
    return "".join(ch for ch in name.lower() if ch.isalnum())


def _top_name(arch: FolderArchitecture, node: ArchNode) -> str:
    return arch.node_relative_path(node.id).split("\\")[0].strip().lower()


def prefer_own_type_folders(
    arch: FolderArchitecture,
    *,
    can_drop: Callable[[str], bool] | None = None,
) -> tuple[list[str], list[str]]:
    """Let the person's own type folder be the only home for its types. Edits ``arch``.

    For a type such as ``.gcode`` whose built-in home is ``3D Models``: when exactly
    one plain folder outside ``3D Models`` takes it (``Code\\G-Code``), the folders
    inside ``3D Models`` stop listing it. A built-in type folder left with nothing to
    take (``3D Models\\G-Code``) is dropped from the list when ``can_drop(path)``
    says so (for example, when it is not on disk). Returns (types, dropped paths).
    """
    moved: list[str] = []
    emptied: set[str] = set()
    for ext, sub in DEFAULT_TYPE_SUBFOLDERS.items():
        default_top = DEFAULT_CATEGORY_MAP.get(ext, "").split("\\")[0].strip().lower()
        if not default_top:
            continue
        owners = [n for n in arch.nodes if n.enabled and ext in n.extensions and not n.keywords and not n.domains]
        own = [n for n in owners if _top_name(arch, n) != default_top]
        if len(own) != 1:
            continue  # none, or the person split it on purpose
        built_in = [n for n in owners if _top_name(arch, n) == default_top]
        if not built_in:
            continue
        for n in built_in:
            n.extensions = [e for e in n.extensions if e != ext]
            if n.tier >= 2 and _plain(n.name) == _plain(sub):
                emptied.add(n.id)
        moved.append(ext)
    dropped: list[str] = []
    for node_id in sorted(emptied):
        node = arch.get_node(node_id)
        if node is None or node.extensions or node.keywords or node.domains or arch.children_of(node.id):
            continue
        path = arch.node_relative_path(node.id)
        if can_drop is not None and can_drop(path):
            arch.remove_node(node.id)
            dropped.append(path)
    return moved, dropped


def use_own_type_folders(cfg: Config, can_drop: Callable[[str], bool] | None = None) -> tuple[Config, list[str]]:
    """The one-time repair: run ``prefer_own_type_folders`` on saved settings.

    Returns the new settings and the types that now go only to the person's folder.
    The mark is always added, so this runs once.
    """
    out = copy.deepcopy(cfg)
    if REPAIR_OWN_TYPE_FOLDERS not in out.repairs_done:
        out.repairs_done.append(REPAIR_OWN_TYPE_FOLDERS)
    if not (isinstance(cfg.architecture, dict) and cfg.architecture.get("nodes")):
        return out, []
    arch = architecture_from_config(cfg)
    moved, _dropped = prefer_own_type_folders(arch, can_drop=can_drop)
    if not moved:
        return out, []
    fixed = apply_architecture_to_config(arch, out)
    fixed.repairs_done = list(out.repairs_done)
    return fixed, moved


def restore_type_subfolders(
    cfg: Config,
    on_disk: Callable[[str], bool] | None = None,
) -> tuple[Config, list[RestoredFolder]]:
    """Put back type subfolders an older beta dropped. Returns the new settings and what came back.

    A subfolder comes back only when its type still goes to the same main folder
    it used to belong to (so ``.png`` files still go to ``Images``) and nothing
    else sends that type somewhere more specific. The marks are always added, so
    this runs once.

    On a setup where the first version of this repair already ran, only folders that
    are really in Downloads come back (``on_disk(path)``).
    """
    out = copy.deepcopy(cfg)
    first_time = REPAIR_TYPE_SUBFOLDERS not in cfg.repairs_done
    for mark in (REPAIR_TYPE_SUBFOLDERS, REPAIR_LOST_SUBFOLDERS):
        if mark not in out.repairs_done:
            out.repairs_done.append(mark)
    saved_tree = isinstance(cfg.architecture, dict) and cfg.architecture.get("nodes")
    if not needs_type_subfolder_repair(cfg) or not saved_tree or not cfg.use_type_subfolders:
        return out, []
    arch = architecture_from_config(cfg)
    tops = {n.name.lower(): n for n in arch.nodes_in_tier(1)}
    groups: dict[tuple[str, str], list[str]] = {}
    for ext, default_sub in DEFAULT_TYPE_SUBFOLDERS.items():
        now = cfg.category_map.get(ext, "")
        # A subfolder still in the settings but missing from the saved tree works today,
        # yet the next edit on the Folders screen would drop it. Keep it where it is.
        sub = cfg.type_subfolders.get(ext, "")
        if not sub:
            sub = default_sub
            default_top = DEFAULT_CATEGORY_MAP.get(ext, "").split("\\")[0].strip()
            if not default_top or now.lower() != default_top.lower():
                continue  # the type was moved to another folder on purpose
        parent = tops.get(now.lower())
        if parent is None or parent.keywords or parent.domains or ext not in parent.extensions:
            continue
        # A folder that already takes this type (a rule-made one, say) wins, and so
        # does a folder of the person's own with that name anywhere else.
        # A folder that sorts by name (School) only lists types to narrow its words.
        if any(n.id != parent.id and ext in n.extensions and not (n.keywords or n.domains) for n in arch.nodes):
            continue
        if any(_plain(n.name) == _plain(sub) and n.parent_id != parent.id for n in arch.nodes):
            continue
        if not first_time and not (on_disk is not None and on_disk(f"{parent.name}\\{sub}")):
            continue
        groups.setdefault((parent.name, sub), []).append(ext)
    restored: list[RestoredFolder] = []
    for (parent_name, sub), exts in sorted(groups.items()):
        parent = tops[parent_name.lower()]
        node = next((c for c in arch.children_of(parent.id) if c.name.lower() == sub.lower()), None)
        if node is None:
            node = ArchNode(
                id=f"t2-{uuid.uuid4().hex[:6]}",
                name=sub,
                tier=2,
                parent_id=parent.id,
                extensions=list(exts),
            )
            arch.nodes.append(node)
        elif node.keywords or node.domains:
            continue
        else:
            node.extensions = list(dict.fromkeys([*node.extensions, *exts]))
        restored.append(RestoredFolder(parent.name, node.name, list(exts)))
    if not restored:
        return out, []
    if arch.tier_count < 2:
        arch.tier_count = 2
    fixed = apply_architecture_to_config(arch, out)
    fixed.repairs_done = list(out.repairs_done)
    return fixed, restored


def add_new_types(cfg: Config) -> tuple[Config, list[str]]:
    """Give types the built-in list gained later a home in this setup. Runs once.

    A type is added only when nothing takes it yet and its usual main folder is in
    this setup. It joins a type subfolder that is already there (``.heif`` joins
    ``Images\\HEIC``), otherwise the main folder itself.
    """
    out = copy.deepcopy(cfg)
    if REPAIR_NEW_TYPES not in out.repairs_done:
        out.repairs_done.append(REPAIR_NEW_TYPES)
    if not needs_new_types_repair(cfg):
        return out, []
    missing = [e for e in TYPES_ADDED_SINCE_V3 if e not in cfg.category_map]
    added: list[str] = []
    if not (isinstance(cfg.architecture, dict) and cfg.architecture.get("nodes")):
        tops = {d.lower(): d for d in cfg.category_map.values()}
        for ext in missing:
            top = tops.get(DEFAULT_CATEGORY_MAP.get(ext, "").lower())
            if top:
                out.category_map[ext] = top
                added.append(ext)
        return out, added
    arch = architecture_from_config(cfg)
    by_name = {n.name.lower(): n for n in arch.nodes_in_tier(1) if n.enabled}
    for ext in missing:
        parent = by_name.get(DEFAULT_CATEGORY_MAP.get(ext, "").lower())
        if parent is None or not parent.extensions or parent.keywords or parent.domains:
            continue
        if any(ext in n.extensions and not (n.keywords or n.domains) for n in arch.nodes):
            continue
        parent.extensions.append(ext)
        sub = _plain(DEFAULT_TYPE_SUBFOLDERS.get(ext, ""))
        child = next((c for c in arch.children_of(parent.id) if sub and _plain(c.name) == sub), None)
        if child is not None and child.enabled and child.extensions and not (child.keywords or child.domains):
            child.extensions.append(ext)
        added.append(ext)
    if not added:
        return out, []
    fixed = apply_architecture_to_config(arch, out)
    fixed.repairs_done = list(out.repairs_done)
    return fixed, added


def put_cad_inside_3d_models(
    cfg: Config,
    has_files: Callable[[str], bool] | None = None,
) -> tuple[Config, list[str]]:
    """Fold an unused ``3D Models\\CAD`` into ``3D Models``. Settings only; runs once.

    4.0.0-rc.2 made new setups keep CAD types straight inside 3D Models
    (``3D Models\\STEP``, ``3D Models\\Fusion 360``). Setups saved before that kept
    ``3D Models\\CAD\\STEP`` and friends, so the Folders screen showed an empty CAD
    tree next to the person's real STEP, Fusion 360 and SolidWorks folders.

    Each folder inside CAD joins the 3D Models folder of the same name (or moves up
    into 3D Models when there is none), and CAD itself is dropped from the settings.
    Nothing happens when CAD (or anything inside it) holds files (``has_files(path)``),
    or sorts by name or website: then the person uses it. No file or folder on disk is
    touched. Returns the new settings and the paths that were folded.
    """
    out = copy.deepcopy(cfg)
    if REPAIR_CAD_INSIDE_3D_MODELS not in out.repairs_done:
        out.repairs_done.append(REPAIR_CAD_INSIDE_3D_MODELS)
    if not needs_cad_repair(cfg) or not (isinstance(cfg.architecture, dict) and cfg.architecture.get("nodes")):
        return out, []
    arch = architecture_from_config(cfg)
    models = next((n for n in arch.nodes_in_tier(1) if _plain(n.name) == _plain("3D Models")), None)
    if models is None:
        return out, []
    cad = next((c for c in arch.children_of(models.id) if _plain(c.name) == "cad"), None)
    if cad is None or cad.keywords or cad.domains:
        return out, []
    subtree = [cad, *(n for n in arch.nodes if arch.is_descendant_of(n.id, cad.id))]
    if any(n.keywords or n.domains for n in subtree):
        return out, []
    if has_files is not None and any(has_files(arch.node_relative_path(n.id)) for n in subtree):
        return out, []
    folded: list[str] = []
    for child in list(arch.children_of(cad.id)):
        path = arch.node_relative_path(child.id)
        twin = next(
            (c for c in arch.children_of(models.id) if c.id != cad.id and _plain(c.name) == _plain(child.name)),
            None,
        )
        if twin is None:
            if not arch.reparent_node(child.id, models.id):
                return out, []
        else:
            if arch.children_of(child.id):
                return out, []  # a deeper tree: leave it for the person to sort out
            twin.extensions = list(dict.fromkeys([*twin.extensions, *child.extensions]))
            arch.remove_node(child.id)
        folded.append(path)
    # Types listed on CAD itself go to whichever folder already takes them, or to 3D Models.
    for ext in cad.extensions:
        if not any(n.id != cad.id and ext in n.extensions for n in arch.nodes):
            models.extensions.append(ext)
    folded.append(arch.node_relative_path(cad.id))
    arch.remove_node(cad.id)
    fixed = apply_architecture_to_config(arch, out)
    fixed.repairs_done = list(out.repairs_done)
    return fixed, folded


__all__ = [
    "RestoredFolder",
    "add_new_types",
    "needs_any_repair",
    "needs_cad_repair",
    "needs_new_types_repair",
    "needs_own_type_folder_repair",
    "needs_type_subfolder_repair",
    "prefer_own_type_folders",
    "put_cad_inside_3d_models",
    "restore_type_subfolders",
    "use_own_type_folders",
]
