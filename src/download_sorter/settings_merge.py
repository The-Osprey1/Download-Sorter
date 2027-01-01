"""Save or undo one folder edit while keeping every folder edit made since (Qt-free).

A folder edit is made from ``before`` into ``after``. By the time it is undone, or saved
after its folder has moved, the person may have made other edits: a project, a rule, a
renamed folder. Putting ``before`` (or ``after``) back whole would silently wipe those.
So only this edit's own differences are applied to the settings as they are now: folder
by folder, rule by rule and project by project.
"""

from __future__ import annotations

from collections.abc import Callable, Hashable
import copy
import dataclasses
from typing import Any

from download_sorter.architecture import (
    ArchNode,
    FolderArchitecture,
    apply_architecture_to_config,
    architecture_from_config,
)
from download_sorter.config import FOLDER_SETTINGS, Config, Rule, keep_newer_settings

_GENERATED = "arch-"
_NODE_LISTS = ("extensions", "keywords", "exclude_keywords", "domains")
_GONE: Any = object()


class EditsOverlap(Exception):
    """A newer edit changed the same thing, so this one can't be taken back on its own."""


class _Merge:
    """``theirs`` is how one edit should leave things, starting from ``base``; ``ours`` is how they are now."""

    def __init__(self, strict: bool) -> None:
        self.strict = strict  # raise on an overlap; otherwise this edit wins

    def value(self, base: Any, ours: Any, theirs: Any) -> Any:
        if base == theirs or ours == theirs:
            return ours
        if base != ours and self.strict:
            raise EditsOverlap
        return theirs

    def words(self, base: list[str], ours: list[str], theirs: list[str]) -> list[str]:
        """Lists without an order that matters: each entry is added or taken away on its own."""
        added = [x for x in theirs if x not in base and x not in ours]
        return [x for x in ours if x in theirs or x not in base] + added

    def table(
        self,
        base: dict[Hashable, Any],
        ours: dict[Hashable, Any],
        theirs: dict[Hashable, Any],
        both: Callable[[Any, Any, Any], Any] | None = None,
        *,
        by_name: bool = False,
    ) -> dict[Hashable, Any]:
        """Merge entry by entry, in the order things are in now. What comes back goes next to its old neighbour."""
        if self.strict and by_name and any(key not in ours and key not in theirs for key in base):
            raise EditsOverlap  # what this edit made was renamed, moved or removed since
        merged: dict[Hashable, Any] = {}
        for key in [*ours, *(k for k in theirs if k not in ours)]:
            b, o, t = base.get(key, _GONE), ours.get(key, _GONE), theirs.get(key, _GONE)
            merged[key] = both(b, o, t) if both and _GONE not in (b, o, t) else self.value(b, o, t)
        order = [k for k in ours if merged[k] is not _GONE]
        earlier: Hashable = None
        for key in theirs:
            if merged[key] is _GONE:
                continue
            if key not in ours:
                order.insert(order.index(earlier) + 1 if earlier in order else 0, key)
            earlier = key
        return {key: merged[key] for key in order}


def _settings(cfg: Config) -> dict[str, Any]:
    return {name: getattr(cfg, name) for name in FOLDER_SETTINGS}


def _folders(arch: FolderArchitecture) -> dict[Hashable, ArchNode]:
    """Each folder by its whole path. The id and the parent's id say nothing about what it does."""
    out: dict[Hashable, ArchNode] = {}
    for node in sorted(arch.nodes, key=lambda n: n.tier):
        plain = copy.deepcopy(node)
        plain.id, plain.parent_id = "", None
        out.setdefault(arch.node_relative_path(node.id).lower(), plain)
    return out


def _parent(path: Hashable) -> str:
    return str(path).rpartition("\\")[0]


def _depth(path: Hashable) -> int:
    return str(path).count("\\")


def _merge_folders(merge: _Merge, base: Config, ours: Config, theirs: Config) -> FolderArchitecture:
    archs = [architecture_from_config(c) for c in (base, ours, theirs)]
    b_all, o_all, t_all = (_folders(a) for a in archs)

    def both(b: ArchNode, o: ArchNode, t: ArchNode) -> ArchNode:
        out = copy.deepcopy(o)
        for f in dataclasses.fields(ArchNode):
            mix = merge.words if f.name in _NODE_LISTS else merge.value
            setattr(out, f.name, mix(getattr(b, f.name), getattr(o, f.name), getattr(t, f.name)))
        return out

    folders = merge.table(b_all, o_all, t_all, both, by_name=True)
    ids = {path: node.id for arch in (archs[2], archs[1]) for node in arch.nodes if (path := arch.node_relative_path(node.id).lower())}
    for path in list(folders):
        parent = _parent(path)
        while parent and parent not in folders:
            if merge.strict:
                raise EditsOverlap  # a newer edit put a folder inside one that would go
            folders[parent] = o_all.get(parent) or t_all[parent]
            parent = _parent(parent)
    nodes: list[ArchNode] = []
    for path in sorted(folders, key=_depth):
        parent = _parent(path)
        node = copy.deepcopy(folders[path])
        node.id, node.parent_id, node.tier = ids[path], ids.get(parent) if parent else None, _depth(path) + 1
        nodes.append(node)
    # Folders made since may sit deeper than this edit's settings reach.
    deepest = min(archs[1].tier_count, max((n.tier for n in nodes), default=1))
    return FolderArchitecture(max(deepest, merge.value(*(a.tier_count for a in archs))), nodes)


def _check_destinations(cfg: Config, arch: FolderArchitecture, ours: Config) -> None:
    """Something made since must not be left pointing at a folder this undo takes away."""
    there = set(_folders(arch))
    went = [p for p in _folders(architecture_from_config(ours)) if p not in there]
    for dest in [r.destination for r in cfg.rules if not r.id.startswith(_GENERATED)] + [p.folder for p in cfg.projects]:
        low = dest.replace("/", "\\").strip("\\").lower()
        if any(low == p or low.startswith(f"{p}\\") for p in went):
            raise EditsOverlap


def _merged(base: Config, ours: Config, theirs: Config, *, strict: bool) -> Config:
    """``ours`` with the change from ``base`` to ``theirs`` made in its folder settings."""
    out = copy.deepcopy(ours)
    now, was, wanted = _settings(ours), _settings(base), _settings(theirs)
    if now == was:
        for name, value in wanted.items():
            setattr(out, name, copy.deepcopy(value))
        return out
    merge = _Merge(strict)

    def own(cfg: Config) -> dict[Hashable, Rule]:
        return {r.id: r for r in cfg.rules if not r.id.startswith(_GENERATED)}

    def projects(cfg: Config) -> dict[Hashable, Any]:
        return {p.name.lower(): p for p in cfg.projects}

    rules = merge.table(own(base), own(ours), own(theirs))
    out.rules = copy.deepcopy([*rules.values(), *(r for r in ours.rules if r.id.startswith(_GENERATED))])
    out.projects = copy.deepcopy(list(merge.table(projects(base), projects(ours), projects(theirs), by_name=True).values()))
    out.kept_name_folders = merge.words(base.kept_name_folders, ours.kept_name_folders, theirs.kept_name_folders)
    out.default_folder = merge.value(base.default_folder, ours.default_folder, theirs.default_folder)
    out.use_type_subfolders = merge.value(base.use_type_subfolders, ours.use_type_subfolders, theirs.use_type_subfolders)
    drawn = any(c.architecture.get("nodes") for c in (base, ours, theirs))
    # The two tables follow from the folders once those were ever edited.
    tables = _Merge(strict and not drawn)
    out.category_map = tables.table(base.category_map, ours.category_map, theirs.category_map)
    out.type_subfolders = tables.table(base.type_subfolders, ours.type_subfolders, theirs.type_subfolders)
    if not drawn:
        return out
    arch = _merge_folders(merge, base, ours, theirs)
    if strict:
        _check_destinations(out, arch, ours)
    return apply_architecture_to_config(arch, out)


def undone(before: Config, after: Config, current: Config) -> Config | None:
    """The settings now, without the edit that made ``before`` into ``after``.

    None when a newer edit depends on it: then that one has to be undone first.
    """
    rest = keep_newer_settings(before, after, before, current)
    try:
        folders = _merged(after, current, before, strict=True)
    except EditsOverlap:
        return None
    return _with_folders_of(rest, folders)


def saved(before: Config, after: Config, current: Config) -> Config:
    """The settings now, with the edit that made ``before`` into ``after``."""
    return _with_folders_of(keep_newer_settings(after, before, after, current), _merged(before, current, after, strict=False))


def _with_folders_of(rest: Config, folders: Config) -> Config:
    for name in FOLDER_SETTINGS:
        setattr(rest, name, copy.deepcopy(getattr(folders, name)))
    return rest
