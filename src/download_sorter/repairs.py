"""One-time repairs for setups saved by older betas.

Before 4.0.0-beta.3's fix, the first edit on the Folders screen saved a folder
tree that was missing most type subfolders (Images\\PNG, 3D Models\\CNC and
others), so those files began landing loose in the main folder. The repair puts
the missing subfolders back and moves the loose files of those types into them.

A second repair handles a type the person has their own folder for. When they
use a folder of their own for G-code (say ``Code\\G-Code``), the built-in places
for it (``3D Models`` and ``3D Models\\G-Code``) must stop listing it, or the app
keeps offering ``3D Models`` for those files.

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
    DEFAULT_TYPE_SUBFOLDERS,
    REPAIR_OWN_TYPE_FOLDERS,
    REPAIR_TYPE_SUBFOLDERS,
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
    return REPAIR_TYPE_SUBFOLDERS not in cfg.repairs_done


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


def restore_type_subfolders(cfg: Config) -> tuple[Config, list[RestoredFolder]]:
    """Put back type subfolders an older beta dropped. Returns the new settings and what came back.

    A subfolder comes back only when its type still goes to the same main folder
    it used to belong to (so ``.png`` files still go to ``Images``) and nothing
    else sends that type somewhere more specific. The mark is always added, so
    this runs once.
    """
    out = copy.deepcopy(cfg)
    if REPAIR_TYPE_SUBFOLDERS not in out.repairs_done:
        out.repairs_done.append(REPAIR_TYPE_SUBFOLDERS)
    saved_tree = isinstance(cfg.architecture, dict) and cfg.architecture.get("nodes")
    if not saved_tree or not cfg.use_type_subfolders:
        return out, []
    arch = architecture_from_config(cfg)
    tops = {n.name.lower(): n for n in arch.nodes_in_tier(1)}
    groups: dict[tuple[str, str], list[str]] = {}
    for ext, sub in DEFAULT_TYPE_SUBFOLDERS.items():
        if ext in cfg.type_subfolders:
            continue
        default_top = DEFAULT_CATEGORY_MAP.get(ext, "").split("\\")[0].strip()
        now = cfg.category_map.get(ext, "")
        if not default_top or now.lower() != default_top.lower():
            continue  # the type was moved to another folder on purpose
        parent = tops.get(default_top.lower())
        if parent is None or parent.keywords or parent.domains or ext not in parent.extensions:
            continue
        # A folder that already takes this type (a rule-made one, say) wins, and so
        # does a folder of the person's own with that name anywhere else.
        if any(n.id != parent.id and ext in n.extensions for n in arch.nodes):
            continue
        if any(_plain(n.name) == _plain(sub) and n.parent_id != parent.id for n in arch.nodes):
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


__all__ = [
    "RestoredFolder",
    "needs_own_type_folder_repair",
    "needs_type_subfolder_repair",
    "prefer_own_type_folders",
    "restore_type_subfolders",
    "use_own_type_folders",
]
