"""One-time repairs for setups saved by older betas.

Before 4.0.0-beta.3's fix, the first edit on the Folders screen saved a folder
tree that was missing most type subfolders (Images\\PNG, 3D Models\\CNC and
others), so those files began landing loose in the main folder. The repair puts
the missing subfolders back and moves the loose files of those types into them.

Each repair runs once: its mark is saved in ``Config.repairs_done``. New setups
start with every mark, so they never run a repair.
"""

from __future__ import annotations

import copy
import uuid
from dataclasses import dataclass, field

from download_sorter.architecture import ArchNode, apply_architecture_to_config, architecture_from_config
from download_sorter.config import (
    DEFAULT_CATEGORY_MAP,
    DEFAULT_TYPE_SUBFOLDERS,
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
        # A folder that already takes this type (a rule-made one, say) wins.
        if any(n.id != parent.id and ext in n.extensions for n in arch.nodes):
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


__all__ = ["RestoredFolder", "needs_type_subfolder_repair", "restore_type_subfolders"]
