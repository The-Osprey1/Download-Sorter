"""Pure logic behind the one-screen Folders designer.

Every edit made on the Folders screen goes through this module. Each function
takes the current ``Config``, returns a new ``Config`` (never mutating the one it
was given) and refuses changes that cannot work, so the screen never has to
guess. Nothing here touches the disk; folder moves on disk are returned as a
list of ``(old_rel, new_rel)`` pairs for the caller to run off the GUI thread.
"""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field

from download_sorter.architecture import (
    ArchNode,
    FolderArchitecture,
    apply_architecture_to_config,
    architecture_from_config,
)
from download_sorter.config import DONE_FOLDER, PROJECTS_FOLDER, Config, Project, Rule
from download_sorter.dest import folder_name_problem
from download_sorter.pipeline import TYPE_BUCKETS

MANUAL_KEY = "__manual__"
GENERATED_PREFIX = "arch-"

# Plain-language file types shown in the sentence editor, in display order.
TYPE_CHOICES: tuple[tuple[str, tuple[str, ...]], ...] = tuple(
    (bucket.name, tuple(bucket.extensions)) for bucket in TYPE_BUCKETS
)

_BAD_CHARS = re.compile(r'[\\/:*?"<>|]')
_RESERVED = {
    "con",
    "prn",
    "aux",
    "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}
MAX_NAME_LEN = 60


class DesignerError(ValueError):
    """Raised when an edit would break the folder layout. The message is user-facing."""


@dataclass
class FolderCues:
    """What sends files to one folder, in the words the screen shows."""

    extensions: list[str] = field(default_factory=list)
    keywords: list[str] = field(default_factory=list)
    domains: list[str] = field(default_factory=list)
    skip_words: list[str] = field(default_factory=list)

    @property
    def is_empty(self) -> bool:
        return not (self.extensions or self.keywords or self.domains)


@dataclass
class Change:
    """Result of one edit: the new settings plus any folder moves to run on disk."""

    config: Config
    message: str
    disk_moves: list[tuple[str, str]] = field(default_factory=list)
    disk_removals: list[tuple[str, str | None]] = field(default_factory=list)
    selected_path: str = ""
    # A folder to create on disk and fill with the loose files that now belong in it.
    fill_path: str = ""
    # More folders to create and fill the same way (for example new project folders).
    fill_paths: list[str] = field(default_factory=list)
    # Folders (besides the top of Downloads) to pull matching files from when filling.
    fill_from: list[str] = field(default_factory=list)
    # A project folder that moves as one piece: ``(old, new)``. Unlike ``disk_moves``
    # it never merges into an existing folder, and the new settings may only be
    # saved once the folder has moved (or there was no folder to move).
    project_move: tuple[str, str] | None = None
    # A plan the person already approved (the New folder or New project sheet); run instead of planning again.
    approved_plan: object | None = None
    # Set by the Folders screen: which edit this is, so its Undo touches only its own moves.
    op_id: str = ""
    # Adobe projects that use files in the folders that move, which the person was told about.
    uses_agreed: list[str] = field(default_factory=list)

    def all_fill_paths(self) -> list[str]:
        out = [self.fill_path] if self.fill_path else []
        out += [p for p in self.fill_paths if p and p not in out]
        return out


def folders_moved_by(change: Change) -> list[str]:
    """Folders whose files get a new location when ``change`` runs."""
    out = [old for old, _new in change.disk_moves] + [old for old, _target in change.disk_removals]
    return [*out, change.project_move[0]] if change.project_move else out


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------
def norm_path(path: str) -> str:
    return "\\".join(p.strip() for p in str(path or "").replace("/", "\\").split("\\") if p.strip())


def _same(a: str, b: str) -> bool:
    return norm_path(a).lower() == norm_path(b).lower()


def _under(path: str, prefix: str) -> bool:
    p, q = norm_path(path).lower(), norm_path(prefix).lower()
    return bool(q) and (p == q or p.startswith(q + "\\"))


def working_architecture(cfg: Config) -> FolderArchitecture:
    """Return the folder tree for ``cfg``, with a folder for every rule destination."""
    arch = architecture_from_config(cfg)
    dests = [rule.destination for rule in cfg.rules] + [p.folder for p in getattr(cfg, "projects", [])]
    for raw in dests:
        dest = norm_path(raw)
        if dest and find_node(arch, dest) is None:
            arch.ensure_path_chain(dest, is_custom=True)
    return arch


def find_node(arch: FolderArchitecture, path: str) -> ArchNode | None:
    target = norm_path(path).lower()
    if not target:
        return None
    name = target.rpartition("\\")[2]
    for node in arch.nodes:
        # Working out a whole path is slow, so do it only for folders with the right name.
        if not norm_path(node.name).lower().endswith(name):
            continue
        if norm_path(arch.node_relative_path(node.id)).lower() == target:
            return node
    return None


def path_of(arch: FolderArchitecture, node: ArchNode) -> str:
    return norm_path(arch.node_relative_path(node.id))


def is_plain_rule(rule: Rule) -> bool:
    """True when a user rule has nothing the sentence editor cannot show."""
    return not (
        rule.regex_pattern
        or rule.content_keywords
        or rule.rename_template
        or rule.min_size_mb
        or rule.max_size_mb
        or rule.min_age_days
        or rule.auto_unzip
        or str(getattr(rule, "match_mode", "any") or "any").lower() not in ("any", "")
    )


def _user_rules_for(cfg: Config, path: str) -> list[Rule]:
    return [r for r in cfg.rules if not str(r.id).startswith(GENERATED_PREFIX) and _same(r.destination, path)]


def _covered(rule: Rule, node: ArchNode | None) -> bool:
    """True when a plain rule only repeats what the folder itself already says."""
    if node is None or not is_plain_rule(rule):
        return False
    return (
        {e.lower() for e in rule.extensions} <= {e.lower() for e in node.extensions}
        and {k.lower() for k in rule.keywords} <= {k.lower() for k in node.keywords}
        and {d.lower() for d in rule.domains} <= {d.lower() for d in node.domains}
    )


def extra_rules_for(cfg: Config, path: str, arch: FolderArchitecture | None = None) -> list[Rule]:
    """The user's own rules that also send files to ``path``, beyond the folder's sentence."""
    arch = arch or working_architecture(cfg)
    node = find_node(arch, path)
    return [r for r in _user_rules_for(cfg, path) if not _covered(r, node)]


def advanced_rules_for(cfg: Config, path: str) -> list[Rule]:
    """User rules for ``path`` that use options beyond types, words and websites."""
    return [r for r in _user_rules_for(cfg, path) if not is_plain_rule(r)]


def _dedupe(values: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for v in values:
        key = v.lower()
        if v and key not in seen:
            seen.add(key)
            out.append(v)
    return out


def folder_cues(cfg: Config, path: str, arch: FolderArchitecture | None = None) -> FolderCues:
    """Return the types, words and websites the folder's own sentence says."""
    arch = arch or working_architecture(cfg)
    node = find_node(arch, path)
    if node is None:
        return FolderCues()
    return FolderCues(
        _dedupe(list(node.extensions)),
        _dedupe(list(node.keywords)),
        _dedupe(list(node.domains)),
        _dedupe(list(node.exclude_keywords)),
    )


def rule_cues(rule: Rule) -> FolderCues:
    return FolderCues(list(rule.extensions), list(rule.keywords), list(rule.domains), list(rule.exclude_keywords))


def is_manual(cfg: Config, path: str, arch: FolderArchitecture | None = None) -> bool:
    arch = arch or working_architecture(cfg)
    node = find_node(arch, path)
    if node is None:
        return False
    return folder_cues(cfg, path, arch).is_empty and not any(r.enabled for r in extra_rules_for(cfg, path, arch))


def remove_rule(cfg: Config, rule_id: str) -> Change:
    out = copy.deepcopy(cfg)
    gone = [r for r in out.rules if r.id == rule_id]
    if not gone:
        raise DesignerError("That rule no longer exists.")
    out.rules = [r for r in out.rules if r.id != rule_id]
    return Change(out, f"Removed the rule “{gone[0].name}”", selected_path=norm_path(gone[0].destination))


def teach(cfg: Config, dest: str, filename: str, source_url: str = "") -> Change:
    """Learn from one file: files with the same words or website go to ``dest`` from now on."""
    from download_sorter.pipeline import build_rule_from_cues, infer_teach_cues

    arch = working_architecture(cfg)
    if find_node(arch, dest) is None:
        raise DesignerError("That folder no longer exists.")
    info = infer_teach_cues(filename, source_url)
    words = [c["value"] for c in info.get("word_cues", []) if c.get("checked")]
    domains = [info["host"]] if info.get("host") else []
    ext = str(info.get("ext") or "")
    if not words and not domains:
        if not ext:
            raise DesignerError("That file has nothing to learn from.")
        exts = [ext]
    else:
        exts = [ext] if ext and words and not domains else []
    leaf = dest.split("\\")[-1]
    rule = build_rule_from_cues(
        title=f"{leaf}: {' '.join(words) or ', '.join(domains) or ext}",
        destination=dest,
        words=words,
        extensions=exts,
        domains=domains,
    )
    out = copy.deepcopy(cfg)
    out.rules = [r for r in out.rules if r.id != rule.id]
    out.rules.insert(0, rule)
    what = describe_cues(rule_cues(rule))
    return Change(out, f"Learned: {what} go to “{leaf}”", selected_path=norm_path(dest))


def type_names_for(extensions: list[str]) -> tuple[list[str], list[str]]:
    """Split ``extensions`` into whole type names and leftover single extensions."""
    have = {e.lower() for e in extensions}
    names: list[str] = []
    covered: set[str] = set()
    for name, exts in TYPE_CHOICES:
        if exts and set(exts) <= have:
            names.append(name)
            covered |= set(exts)
    leftovers = [e for e in extensions if e.lower() not in covered]
    return names, leftovers


def describe_cues(cues: FolderCues) -> str:
    """One plain sentence for a folder's cues, used in lists and toasts."""
    if cues.is_empty:
        return "Only files you put here yourself"
    names, extra = type_names_for(cues.extensions)
    parts = names + extra
    what = ", ".join(parts) if parts else "Files"
    bits = [what]
    if cues.keywords:
        bits.append("named " + " or ".join(f"“{k}”" for k in cues.keywords[:3]) + ("…" if len(cues.keywords) > 3 else ""))
    if cues.domains:
        bits.append("from " + " or ".join(cues.domains[:2]) + ("…" if len(cues.domains) > 2 else ""))
    return " ".join(bits)


# ---------------------------------------------------------------------------
# Names
# ---------------------------------------------------------------------------
def clean_name(raw: str) -> str:
    name = _BAD_CHARS.sub("", str(raw or ""))
    name = " ".join(name.split())
    return name.strip().rstrip(".").strip()[:MAX_NAME_LEN]


def check_folder_name(
    arch: FolderArchitecture,
    raw: str,
    parent_path: str = "",
    *,
    ignore_path: str = "",
) -> tuple[str, str]:
    """Return ``(clean_name, problem)``. ``problem`` is empty when the name is fine."""
    name = clean_name(raw)
    if not name:
        return "", "Give the folder a name."
    shared = folder_name_problem(name)
    if shared:
        return name, shared
    if name.startswith("_") or name.startswith("."):
        return name, "Names that start with _ or . are kept for the app. Try another name."
    if not parent_path and name.lower() == PROJECTS_FOLDER.lower():
        return name, "Projects is kept for your projects. Pick another name."
    parent = find_node(arch, parent_path) if parent_path else None
    parent_id = parent.id if parent else None
    for sib in arch.children_of(parent_id) if parent_id else arch.nodes_in_tier(1):
        if sib.name.lower() == name.lower() and not (ignore_path and _same(path_of(arch, sib), ignore_path)):
            where = parent.name if parent else "Downloads"
            return name, f"{where} already has a folder called “{sib.name}”."
    return name, ""


# ---------------------------------------------------------------------------
# Compiling
# ---------------------------------------------------------------------------
def _rewrite(path_val: str, old: str, new: str) -> str:
    norm = norm_path(path_val)
    if norm.lower() == old.lower():
        return new
    if norm.lower().startswith(old.lower() + "\\"):
        return new + norm[len(old) :]
    return path_val


def _compile(arch: FolderArchitecture, cfg: Config) -> Config:
    """Turn the edited tree into settings, keeping the user's own rules."""
    base = copy.deepcopy(cfg)
    out = apply_architecture_to_config(arch, base)
    # Extensions that no folder claims any more must stop going to their old place.
    claimed = {e for n in arch.nodes if n.enabled for e in n.extensions if not (n.keywords or n.domains)}
    out.category_map = {ext: dest for ext, dest in out.category_map.items() if ext in claimed or _owned_elsewhere(arch, dest)}
    return out


def _owned_elsewhere(arch: FolderArchitecture, dest: str) -> bool:
    # A category destination with no folder in the tree came from settings the
    # designer does not model (for example the starter map); keep it.
    return find_node(arch, dest) is None


def _drop_covered_rules(cfg: Config, arch: FolderArchitecture, node: ArchNode) -> Config:
    """Drop plain user rules that only repeat the folder's sentence, so editing it is the whole truth."""
    path = path_of(arch, node)
    out = copy.deepcopy(cfg)
    out.rules = [
        r
        for r in out.rules
        if str(r.id).startswith(GENERATED_PREFIX) or not (_same(r.destination, path) and _covered(r, node))
    ]
    return out


# ---------------------------------------------------------------------------
# Edits
# ---------------------------------------------------------------------------
def add_folder(cfg: Config, name: str, parent_path: str = "", cues: FolderCues | None = None) -> Change:
    arch = working_architecture(cfg)
    parent = find_node(arch, parent_path) if parent_path else None
    if parent_path and parent is None:
        raise DesignerError("That folder no longer exists.")
    clean, problem = check_folder_name(arch, name, parent_path)
    if problem:
        raise DesignerError(problem)
    tier = parent.tier + 1 if parent else 1
    if tier > FolderArchitecture.MAX_TIERS:
        raise DesignerError(f"Folders can go {FolderArchitecture.MAX_TIERS} levels deep. Put this one higher up.")
    node = arch.add_custom_node(name=clean, tier=tier, parent_id=parent.id if parent else None)
    node.premade_key = MANUAL_KEY
    change_cfg = _compile(arch, cfg)
    path = path_of(arch, node)
    if cues is not None and not cues.is_empty:
        result = set_cues(change_cfg, path, cues)
        result.message = f"Added “{clean}”"
        result.selected_path = path
        return result
    return Change(change_cfg, f"Added “{clean}”", selected_path=path, fill_path=path)


def set_cues(cfg: Config, path: str, cues: FolderCues) -> Change:
    """Replace what sends files to ``path``. Empty cues make it a manual folder."""
    arch = working_architecture(cfg)
    node = find_node(arch, path)
    if node is None:
        raise DesignerError("That folder no longer exists.")
    work = _drop_covered_rules(cfg, arch, node)
    exts = _dedupe([e.lower() if e.startswith(".") else f".{e.lower()}" for e in cues.extensions if e.strip(". ")])
    node.extensions = exts
    node.keywords = _dedupe([k.strip() for k in cues.keywords if k.strip()])
    node.domains = _dedupe([d.strip().lower() for d in cues.domains if d.strip()])
    node.exclude_keywords = _dedupe([s.strip() for s in cues.skip_words if s.strip()])
    node.premade_key = MANUAL_KEY if (not exts and not node.keywords and not node.domains) else (
        "" if node.premade_key == MANUAL_KEY else node.premade_key
    )
    released: list[str] = []
    disk_moves: list[tuple[str, str]] = []
    if exts and not (node.keywords or node.domains):
        # Each type lives in one place. Take it from any other type-only folder.
        want = set(exts)
        followers = []
        for other in list(arch.nodes):
            if other.id == node.id or other.keywords or other.domains:
                continue
            if arch.is_descendant_of(other.id, node.id):
                # A folder inside this one (CAD\\STL inside CAD) keeps its types: the
                # more specific folder still wins, so nothing needs to move.
                continue
            lost = [e for e in other.extensions if e in want]
            if not lost:
                continue
            if _is_type_subfolder_of_types(arch, other, node, want):
                followers.append(other)
                continue
            other.extensions = [e for e in other.extensions if e not in want]
            released.append(other.name)
        # A type folder (like STEP) whose every type now belongs here never stays
        # behind next to a new copy of itself. Taking one such folder's types makes
        # this folder its replacement: its files move straight in. Taking several
        # (STEP, SolidWorks and Fusion 360 for a CAD folder) brings them along inside.
        if len(followers) == 1:
            other = followers[0]
            old_path = path_of(arch, other)
            released.append(arch.get_node(other.parent_id).name if other.parent_id else "Downloads")
            arch.remove_node(other.id)
            disk_moves.append((old_path, path_of(arch, node)))
            followers = []
        for other in followers:
            old_path = path_of(arch, other)
            parent_name = arch.get_node(other.parent_id).name if other.parent_id else "Downloads"
            same = next((c for c in arch.children_of(node.id) if c.name.lower() == other.name.lower()), None)
            if same is not None:
                if not arch.merge_nodes(other.id, same.id):
                    continue
                new_path = path_of(arch, same)
            else:
                if not arch.reparent_node(other.id, node.id):
                    other.extensions = [e for e in other.extensions if e not in want]
                    released.append(other.name)
                    continue
                new_path = path_of(arch, other)
            released.append(parent_name)
            disk_moves.append((old_path, new_path))
    msg = f"Updated “{node.name}”"
    if released:
        msg += " (moved those types here from " + ", ".join(dict.fromkeys(released)) + ")"
    node_path = path_of(arch, node)
    return Change(
        _compile(arch, work), msg, disk_moves=disk_moves, selected_path=node_path, fill_path=node_path
    )


def _is_type_subfolder_of_types(arch: FolderArchitecture, other: ArchNode, node: ArchNode, want: set[str]) -> bool:
    """True for a folder like ``CAD\\STEP`` that only holds types now taken by ``node``.

    Such a folder should move along under ``node`` rather than stay behind, empty of
    types, next to a new copy of itself.
    """
    if not other.extensions or not set(other.extensions) <= want:
        return False
    if other.premade_key == MANUAL_KEY or not other.parent_id:
        return False
    if arch.children_of(other.id):
        return False
    # Never move a folder that holds ``node`` itself, or one already inside ``node``.
    if arch.is_descendant_of(node.id, other.id) or arch.is_descendant_of(other.id, node.id):
        return False
    return not in_projects_area(path_of(arch, other))


def rename_folder(cfg: Config, path: str, new_name: str) -> Change:
    arch = working_architecture(cfg)
    node = find_node(arch, path)
    if node is None:
        raise DesignerError("That folder no longer exists.")
    old_path = path_of(arch, node)
    if is_fixed_projects_folder(old_path) and project_at(cfg, old_path) is None:
        raise DesignerError(_FIXED_NAME)
    parent_path = path_of(arch, arch.get_node(node.parent_id)) if node.parent_id else ""
    clean, problem = check_folder_name(arch, new_name, parent_path, ignore_path=old_path)
    if problem:
        raise DesignerError(problem)
    if clean == node.name:
        return Change(copy.deepcopy(cfg), "No change", selected_path=old_path)
    project = project_at(cfg, old_path)
    if project is not None:
        from download_sorter.fixes import check_project

        problem = check_project(cfg, clean, project.keywords, ignore=project.name)
        if problem:
            raise DesignerError(problem)
    old_name = node.name
    node.name = clean
    new_path = path_of(arch, node)
    work = _retarget(cfg, old_path, new_path)
    if project is not None:
        for p in work.projects:
            if _same(p.folder, new_path):
                p.name = clean
    if project is not None:
        # A project folder moves as one piece and never merges into another folder.
        return Change(
            _compile(arch, work),
            f"Renamed “{old_name}” to “{clean}”",
            project_move=(old_path, new_path),
            selected_path=new_path,
        )
    return Change(
        _compile(arch, work),
        f"Renamed “{old_name}” to “{clean}”",
        disk_moves=[(old_path, new_path)],
        selected_path=new_path,
    )


def valid_move_targets(cfg: Config, path: str) -> list[str]:
    """Folders ``path`` can move into. ``""`` means the top of Downloads."""
    arch = working_architecture(cfg)
    node = find_node(arch, path)
    if node is None:
        return []
    out: list[str] = []
    current_parent = node.parent_id
    if current_parent is not None and arch.can_reparent(node.id, None) and not _name_taken(arch, node, None):
        out.append("")
    for other in arch.nodes:
        if other.id in (node.id, current_parent):
            continue
        if arch.can_reparent(node.id, other.id) and not _name_taken(arch, node, other.id):
            out.append(path_of(arch, other))
    return sorted(out, key=str.lower)


def _name_taken(arch: FolderArchitecture, node: ArchNode, parent_id: str | None) -> bool:
    siblings = arch.children_of(parent_id) if parent_id else arch.nodes_in_tier(1)
    return any(s.id != node.id and s.name.lower() == node.name.lower() for s in siblings)


def why_cannot_move(cfg: Config, path: str, target_path: str) -> str:
    arch = working_architecture(cfg)
    node = find_node(arch, path)
    if node is None:
        return "That folder no longer exists."
    if in_projects_area(path):
        if is_fixed_projects_folder(path):
            return "The Projects folder stays at the top, so every project is in one place."
        return "Projects stay in the Projects folder. Use Mark done to put one away."
    if target_path and in_projects_area(target_path):
        return "Only projects go in the Projects folder. Make one with New folder."
    target = find_node(arch, target_path) if target_path else None
    if target_path and target is None:
        return "That folder no longer exists."
    if target is not None and (target.id == node.id or arch.is_descendant_of(target.id, node.id)):
        return "A folder can't go inside itself."
    if (target is not None and target.id == node.parent_id) or (target is None and node.parent_id is None):
        return f"“{node.name}” is already there."
    if _name_taken(arch, node, target.id if target else None):
        where = target.name if target else "Downloads"
        return f"{where} already has a folder called “{node.name}”."
    if not arch.can_reparent(node.id, target.id if target else None):
        return f"Folders can go {FolderArchitecture.MAX_TIERS} levels deep. That would go deeper."
    return ""


def move_folder(cfg: Config, path: str, target_path: str) -> Change:
    problem = why_cannot_move(cfg, path, target_path)
    if problem:
        raise DesignerError(problem)
    arch = working_architecture(cfg)
    node = find_node(arch, path)
    target = find_node(arch, target_path) if target_path else None
    assert node is not None
    old_path = path_of(arch, node)
    arch.reparent_node(node.id, target.id if target else None)
    new_path = path_of(arch, node)
    work = _retarget(cfg, old_path, new_path)
    where = target.name if target else "Downloads"
    return Change(
        _compile(arch, work),
        f"Moved “{node.name}” into {where}",
        disk_moves=[(old_path, new_path)],
        selected_path=new_path,
    )


def merge_targets(cfg: Config, path: str) -> list[str]:
    arch = working_architecture(cfg)
    node = find_node(arch, path)
    if node is None or in_projects_area(path):
        return []
    return sorted(
        (
            path_of(arch, n)
            for n in arch.nodes
            if n.id != node.id and arch.can_merge(node.id, n.id) and not in_projects_area(path_of(arch, n))
        ),
        key=str.lower,
    )


def merge_folder(cfg: Config, path: str, target_path: str) -> Change:
    arch = working_architecture(cfg)
    node = find_node(arch, path)
    target = find_node(arch, target_path)
    if node is None or target is None:
        raise DesignerError("That folder no longer exists.")
    if in_projects_area(path) or in_projects_area(target_path):
        raise DesignerError("Projects can't be combined with other folders.")
    if not arch.can_merge(node.id, target.id):
        raise DesignerError("Those two folders can't be combined: one is inside the other.")
    old_path = path_of(arch, node)
    tgt_path = path_of(arch, target)
    name = node.name
    arch.merge_nodes(node.id, target.id)
    work = _retarget(cfg, old_path, tgt_path)
    return Change(
        _compile(arch, work),
        f"Combined “{name}” into “{target.name}”",
        disk_moves=[(old_path, tgt_path)],
        selected_path=tgt_path,
    )


def removal_summary(cfg: Config, path: str) -> dict:
    """What removing ``path`` would affect, for the confirm sheet."""
    arch = working_architecture(cfg)
    node = find_node(arch, path)
    if node is None:
        return {"subfolders": 0, "rules": 0, "parent": ""}
    sub = len(arch.descendants_of(node.id))
    rules = [r for r in cfg.rules if not str(r.id).startswith(GENERATED_PREFIX) and _under(r.destination, path)]
    parent = path_of(arch, arch.get_node(node.parent_id)) if node.parent_id else ""
    return {"subfolders": sub, "rules": len(rules), "parent": parent, "name": node.name}


def remove_folder(cfg: Config, path: str) -> Change:
    """Remove ``path`` and its subfolders. Files inside go up to the parent folder."""
    arch = working_architecture(cfg)
    node = find_node(arch, path)
    if node is None:
        raise DesignerError("That folder no longer exists.")
    old_path = path_of(arch, node)
    if is_fixed_projects_folder(old_path) and _same(old_path, DONE_PATH):
        raise DesignerError("Done holds your finished projects. Bring a project back or remove it instead.")
    parent_path = path_of(arch, arch.get_node(node.parent_id)) if node.parent_id else ""
    name = node.name
    arch.remove_node(node.id)
    work = copy.deepcopy(cfg)
    work.rules = [
        r for r in work.rules if str(r.id).startswith(GENERATED_PREFIX) or not _under(r.destination, old_path)
    ]
    work.projects = [p for p in work.projects if not _under(p.folder, old_path)]
    out = _compile(arch, work)
    out.category_map = {e: d for e, d in out.category_map.items() if not _under(d, old_path)}
    where = parent_path.split("\\")[-1] if parent_path else "Downloads"
    return Change(
        out,
        f"Removed “{name}”. Files inside will go to {where}",
        disk_removals=[(old_path, parent_path or None)],
        selected_path=parent_path,
    )


def add_project_folders(cfg: Config, parent_path: str, projects: list[tuple[str, list[str], list[str]]]) -> Change:
    """Add one folder per found project inside ``parent_path`` and fill each with its files.

    ``projects`` holds ``(name, keywords, extensions)``. A name already used is skipped.
    """
    added: list[str] = []
    for name, keywords, extensions in projects:
        try:
            step = add_folder(cfg, name, parent_path, FolderCues(extensions=list(extensions), keywords=list(keywords)))
        except DesignerError:
            continue
        cfg = step.config
        added.append(step.selected_path)
    if not added:
        return Change(cfg, "No change")
    leaf = norm_path(parent_path).split("\\")[-1] or "Downloads"
    noun = "folder" if len(added) == 1 else "folders"
    return Change(cfg, f"Added {len(added)} project {noun} in “{leaf}”", selected_path=parent_path, fill_paths=added)


def new_folders_in(cfg: Config, scanned: FolderArchitecture) -> list[str]:
    """Paths in ``scanned`` (folders found on disk) that the settings do not list yet."""
    have = {path_of(a, n).lower() for a in [working_architecture(cfg)] for n in a.nodes}
    out: list[str] = []
    for node in sorted(scanned.nodes, key=lambda n: (n.tier, scanned.node_relative_path(n.id).lower())):
        path = norm_path(scanned.node_relative_path(node.id))
        # Folders inside Projects belong to the projects (their type folders), not the list.
        if path and _under(path, PROJECTS_FOLDER):
            continue
        if path and path.lower() not in have:
            out.append(path)
    return out


def use_kind_folders(cfg: Config, on_disk: list[str]) -> Config:
    """Settings that use the person's own folder for a kind of file, such as Pictures for Images.

    ``on_disk`` is the names of the folders at the top of Downloads. Only a name that says
    the kind counts: a Taxes folder full of PDFs must not start to take every PDF.
    Changes settings only; nothing on disk is made, moved or renamed.
    """
    from download_sorter.checkup import _PLACE_WORDS, name_key

    def key(name: str) -> str:
        found = name_key(name)
        return "image" if found == "photo" else found

    there = {name.lower() for name in on_disk}
    arch = working_architecture(cfg)
    listed = {n.name.lower() for n in arch.nodes_in_tier(1)}
    own: dict[str, str] = {}
    for name in sorted(on_disk, key=lambda n: (name_key(n) == "photo", n.lower())):
        if name.lower() not in listed and name.lower() not in _PLACE_WORDS:
            own.setdefault(key(name), name)
    for built_in in [n.name for n in arch.nodes_in_tier(1) if n.name.lower() not in there]:
        name = own.pop(key(built_in), "")
        if not name:
            continue
        try:
            cfg = rename_folder(cfg, built_in, name).config
        except DesignerError:
            continue  # that folder's name can't be used: the built-in one stays
    return cfg


def adopt_existing_folders(cfg: Config, scanned: FolderArchitecture, chosen: list[str]) -> Change:
    """Add the chosen folders found on disk (and the folders above them) to the settings."""
    from download_sorter.architecture import merge_architectures

    wanted = {norm_path(p).lower() for p in chosen if p}
    keep: set[str] = set()
    for node in scanned.nodes:
        path = norm_path(scanned.node_relative_path(node.id)).lower()
        if any(path == w or w.startswith(path + "\\") for w in wanted):
            keep.add(node.id)
    picked = scanned.clone()
    picked.nodes = [n for n in picked.nodes if n.id in keep]
    if not picked.nodes:
        return Change(cfg, "No change")
    count = len(new_folders_in(cfg, picked))
    if not count:
        return Change(cfg, "No change")
    merged = merge_architectures(working_architecture(cfg), picked)
    # A type folder of the person's own (Code\\G-Code) becomes the only home for its
    # types, so the built-in place (3D Models) stops offering them.
    from download_sorter.repairs import prefer_own_type_folders

    prefer_own_type_folders(merged)
    noun = "folder" if count == 1 else "folders"
    return Change(_compile(merged, cfg), f"Added {count} {noun} from your Downloads")


# ---------------------------------------------------------------------------
# Type folders and project folders
# ---------------------------------------------------------------------------
# Two kinds of top folders: type folders catch files by kind (Images, CNC), and
# projects catch every file with one of their words in the name, whatever the
# type. All projects live in one Projects folder; finished ones in Projects\\Done.
DONE_PATH = f"{PROJECTS_FOLDER}\\{DONE_FOLDER}"
_FIXED_NAME = "Projects and Done keep their names, so every project stays in one place."


def in_projects_area(path: str) -> bool:
    """True for the Projects folder and everything inside it."""
    return _under(path, PROJECTS_FOLDER)


def is_fixed_projects_folder(path: str) -> bool:
    return _same(path, PROJECTS_FOLDER) or _same(path, DONE_PATH)


def project_at(cfg: Config, path: str) -> Project | None:
    """The project whose folder is ``path``, if any."""
    return next((p for p in getattr(cfg, "projects", []) if _same(p.folder, path)), None)


def leftover_folders(cfg: Config) -> set[str]:
    """Lower-case paths of folders that catch nothing and were not made on purpose.

    These are left behind when their types moved to another folder in older
    versions (for example an empty ``CAD\\STEP`` after STEP files went elsewhere).
    They must never be made in Downloads in bulk, or the same folder would sit in
    two places.
    """
    arch = working_architecture(cfg)
    project_paths = {norm_path(p.folder).lower() for p in getattr(cfg, "projects", [])}
    out: set[str] = set()
    for node in arch.nodes:
        path = path_of(arch, node)
        if node.premade_key == MANUAL_KEY or node.extensions or node.keywords or node.domains:
            continue
        if arch.children_of(node.id) or path.lower() in project_paths or in_projects_area(path):
            continue
        out.add(path.lower())
    return out


def folder_kind(cfg: Config, path: str) -> str:
    """``"project"``, ``"projects"`` (the Projects or Done folder, or a loose folder in it) or ``"type"``."""
    if project_at(cfg, path) is not None:
        return "project"
    if in_projects_area(path):
        return "projects"
    return "type"


def active_projects(cfg: Config) -> list[Project]:
    return sorted((p for p in cfg.projects if not p.done), key=lambda p: p.name.lower())


def done_projects(cfg: Config) -> list[Project]:
    return sorted((p for p in cfg.projects if p.done), key=lambda p: p.name.lower())


def add_project(cfg: Config, name: str, words: list[str] | str) -> Change:
    """Make a project in the Projects folder and move in the loose files that have its words."""
    from download_sorter.fixes import FixError
    from download_sorter.fixes import add_project as _add

    clean = clean_name(name)
    try:
        out, project = _add(copy.deepcopy(cfg), clean or str(name or ""), words)
    except FixError as exc:
        raise DesignerError(str(exc)) from exc
    arch = working_architecture(cfg)
    taken = find_node(arch, project.folder)
    if taken is not None:
        raise DesignerError(f"Projects already has a folder called “{taken.name}”.")
    path = norm_path(project.folder)
    return Change(out, f"Made the {project.name} project", selected_path=path, fill_path=path)


def add_projects_from(cfg: Config, folder_path: str, found: list[tuple[str, list[str]]]) -> Change:
    """Make a project for each ``(name, words)`` found in ``folder_path`` and move its files in.

    The files move out of ``folder_path`` into ``Projects\\<name>``, sorted by type
    inside, as one step that can be undone. A name already used is skipped.
    """
    added: list[str] = []
    work = cfg
    for name, words in found:
        try:
            step = add_project(work, name, [w for w in words if len(w) >= 3])
        except DesignerError:
            continue
        work = step.config
        added.append(step.selected_path)
    if not added:
        return Change(copy.deepcopy(cfg), "No change")
    noun = "project" if len(added) == 1 else "projects"
    return Change(
        work,
        f"Made {len(added)} {noun} in Projects",
        selected_path=added[0],
        fill_paths=added,
        fill_from=[norm_path(folder_path)] if folder_path else [],
    )


def set_project_words(cfg: Config, path: str, words: list[str]) -> Change:
    from download_sorter.fixes import FixError, update_project

    project = project_at(cfg, path)
    if project is None:
        raise DesignerError("That project no longer exists.")
    try:
        out = update_project(cfg, project.name, words)
    except FixError as exc:
        raise DesignerError(str(exc)) from exc
    return Change(out, f"Updated “{project.name}”", selected_path=norm_path(path), fill_path=norm_path(path))


def set_project_by_type(cfg: Config, path: str, on: bool) -> Change:
    out = copy.deepcopy(cfg)
    project = project_at(out, path)
    if project is None:
        raise DesignerError("That project no longer exists.")
    project.by_type = bool(on)
    how = "into type folders inside" if on else "loose inside"
    return Change(out, f"New files for “{project.name}” now go {how}", selected_path=norm_path(path))


def set_project_done(cfg: Config, path: str, done: bool) -> Change:
    """Put a finished project away in Projects\\Done, or bring it back.

    A done project stops catching new files. Its folder moves with it on disk, and
    the move can be undone.
    """
    project = project_at(cfg, path)
    if project is None:
        raise DesignerError("That project no longer exists.")
    if bool(project.done) == bool(done):
        return Change(copy.deepcopy(cfg), "No change", selected_path=norm_path(path))
    arch = working_architecture(cfg)
    node = find_node(arch, path)
    if node is None:
        raise DesignerError("That project no longer exists.")
    parent_path = DONE_PATH if done else PROJECTS_FOLDER
    parent = arch.ensure_path_chain(parent_path, is_custom=True)
    if parent is None:
        raise DesignerError("That project can't be moved right now.")
    blocker = project_at(cfg, DONE_PATH)
    if done and blocker is not None:
        raise DesignerError(
            f"Your project “{blocker.name}” uses the Projects › Done folder. Rename it first, "
            "so finished projects have a place to go."
        )
    if any(c.id != node.id and c.name.lower() == node.name.lower() for c in arch.children_of(parent.id)):
        where = DONE_FOLDER if done else PROJECTS_FOLDER
        raise DesignerError(f"{where} already has a folder called “{node.name}”. Rename one first.")
    old_path = path_of(arch, node)
    if not arch.reparent_node(node.id, parent.id):
        raise DesignerError("That project can't be moved right now.")
    new_path = path_of(arch, node)
    work = _retarget(cfg, old_path, new_path)
    for p in work.projects:
        if _same(p.folder, new_path):
            p.done = bool(done)
    if done:
        msg = f"{project.name} moved to Projects › Done. It stops catching new files."
    else:
        msg = f"{project.name} is active again."
    return Change(_compile(arch, work), msg, project_move=(old_path, new_path), selected_path=new_path)


def can_become_project(cfg: Config, path: str) -> bool:
    """True for any folder outside Projects that isn't one the app keeps for itself.

    It may be one of your folders or a real folder in Downloads the settings don't list.
    """
    clean = norm_path(path)
    if not clean or in_projects_area(clean):
        return False
    from download_sorter.fs_ops import DUPLICATES_DIR

    top = clean.split("\\")[0]
    if _same(top, DUPLICATES_DIR) or top.startswith((".", "$", "~")):
        return False
    if _same(clean, cfg.default_folder):
        return False
    return True


def make_project(cfg: Config, path: str) -> Change:
    """Turn a folder into a project in the Projects folder.

    The whole folder moves to ``Projects\\<name>`` on disk, with its files and the
    folders inside, and the move can be undone. The project catches new files by the
    words the folder already sorted by, or else by the folder's own name. Folders
    inside it keep only what is in them: they stop catching file types of their own.
    """
    from download_sorter.fixes import FixError
    from download_sorter.fixes import add_project as _add
    from download_sorter.fixes import word_strength

    if not can_become_project(cfg, path):
        raise DesignerError("This folder can't become a project.")
    arch = working_architecture(cfg)
    node = find_node(arch, path)
    old_path = path_of(arch, node) if node is not None else norm_path(path)
    name = old_path.split("\\")[-1]
    words = [w for w in (node.keywords if node is not None else []) if word_strength(w) >= 3]
    if not words:
        if word_strength(name) < 3:
            raise DesignerError(
                f"“{name}” is too short to find files by. Rename it to three letters or more first."
            )
        words = [name]
    try:
        work, project = _add(copy.deepcopy(cfg), name, words)
    except FixError as exc:
        raise DesignerError(str(exc)) from exc
    # Files already inside keep their place in the project, without type folders.
    work.projects[-1].by_type = False
    if find_node(arch, project.folder) is not None:
        raise DesignerError(f"Projects already has a folder called “{name}”.")
    new_path = norm_path(project.folder)
    word_set = {w.lower() for w in words}
    kept: list[Rule] = []
    for r in work.rules:
        if str(r.id).startswith(GENERATED_PREFIX) or not _under(r.destination, old_path):
            kept.append(r)
            continue
        if _same(r.destination, old_path) and _represented_by_project(r, word_set):
            continue  # the project's words already say exactly this
        # Its own rule (a site, a rename, an unzip, other words): keep it, pointed at the project.
        r.destination = _rewrite(r.destination, old_path, new_path)
        kept.append(r)
    work.rules = kept
    for p in work.projects[:-1]:
        p.folder = _rewrite(p.folder, old_path, new_path)
    work.kept_name_folders = [_rewrite(k, old_path, new_path) for k in work.kept_name_folders]
    inside = arch.children_of(node.id) if node is not None else []
    if node is not None and inside:
        # Bring the folders inside along: the project keeps them, as plain folders.
        for sub in arch.descendants_of(node.id):
            sub.extensions, sub.keywords, sub.domains, sub.exclude_keywords = [], [], [], []
            sub.premade_key = MANUAL_KEY
        node.extensions, node.keywords, node.domains, node.exclude_keywords = [], [], [], []
        node.premade_key = ""
        home = arch.ensure_path_chain(PROJECTS_FOLDER, is_custom=True)
        if home is None or not arch.reparent_node(node.id, home.id):
            raise DesignerError(f"“{name}” has too many folders inside to fit in Projects.")
    else:
        if node is not None:
            arch.remove_node(node.id)
        arch.ensure_path_chain(project.folder, is_custom=True)
    message = f"“{project.name}” is now a project"
    if inside:
        message += ", with its folders inside"
    return Change(
        _compile(arch, work),
        message,
        project_move=(old_path, new_path),
        selected_path=new_path,
    )


def _represented_by_project(rule: Rule, words: set[str]) -> bool:
    """True when a rule only says "files with these words go here", which the project now says."""
    return bool(
        is_plain_rule(rule)
        and rule.keywords
        and not rule.domains
        and not rule.exclude_keywords
        and {k.lower() for k in rule.keywords} <= words
    )


def _retarget(cfg: Config, old_path: str, new_path: str) -> Config:
    out = copy.deepcopy(cfg)
    for rule in out.rules:
        rule.destination = _rewrite(rule.destination, old_path, new_path)
    for project in out.projects:
        project.folder = _rewrite(project.folder, old_path, new_path)
    out.category_map = {e: _rewrite(d, old_path, new_path) for e, d in out.category_map.items()}
    out.kept_name_folders = [_rewrite(p, old_path, new_path) for p in out.kept_name_folders]
    return out


# ---------------------------------------------------------------------------
# Type folders sort by file type
# ---------------------------------------------------------------------------
# A folder outside Projects is a type folder: it should catch files by their type
# alone. One that also (or only) catches files by words in their names or by the
# website they came from is pointed out, and the person can fix it, make a
# project of it, or keep it. Nothing changes until they pick.
KIND_MIXED = "mixed"  # file types plus words or websites
KIND_WORDS = "words"  # words in the name (any type), no file types of its own
KIND_SITES = "sites"  # websites only


@dataclass
class NameCheck:
    """A type folder that sorts by more than file type, and what a fix would change."""

    path: str
    name: str
    kind: str
    words: list[str] = field(default_factory=list)
    sites: list[str] = field(default_factory=list)
    # The person's own rules that send files here by words, websites or advanced matching.
    rule_ids: list[str] = field(default_factory=list)
    # File endings the folder sorts by (kept when it sorts by type only).
    types: list[str] = field(default_factory=list)
    can_be_project: bool = False

    @property
    def leaf(self) -> str:
        return self.path.split("\\")[-1]


def _sorts_by_more_than_type(rule: Rule) -> bool:
    return bool(rule.keywords or rule.domains or rule.regex_pattern or rule.content_keywords)


def _taken_elsewhere(arch: FolderArchitecture, node: ArchNode, ext: str) -> bool:
    """True when a type-only folder outside ``node`` (and its folders inside) takes ``ext``.

    A folder like ``3D Models\\MakerWorld`` lists .3mf only to narrow its website
    match; the type itself belongs to ``3D Models``. Its own folders inside (like
    ``Images\\JPG`` under Images) don't count: they are part of the same type folder.
    """
    inside = {node.id} | {d.id for d in arch.descendants_of(node.id)}
    return any(
        n.id not in inside and n.enabled and ext in n.extensions and not (n.keywords or n.domains)
        for n in arch.nodes
    )


def name_check(cfg: Config, path: str, arch: FolderArchitecture | None = None) -> NameCheck | None:
    """What makes ``path`` sort by more than file type, or ``None`` when it sorts by type only.

    Folders in the Projects area are projects, not type folders, and are never checked.
    """
    if in_projects_area(path):
        return None
    arch = arch or working_architecture(cfg)
    node = find_node(arch, path)
    if node is None or not node.enabled:
        return None
    path = path_of(arch, node)
    rules = [r for r in _user_rules_for(cfg, path) if r.enabled and _sorts_by_more_than_type(r)]
    words = _dedupe(list(node.keywords) + [k for r in rules for k in r.keywords])
    sites = _dedupe(list(node.domains) + [d for r in rules for d in r.domains])
    advanced = any(r.regex_pattern or r.content_keywords for r in rules)
    if not (words or sites or advanced):
        return None
    types = [e for e in node.extensions if not _taken_elsewhere(arch, node, e)]
    if types:
        kind = KIND_MIXED
    elif words or advanced:
        kind = KIND_WORDS
    else:
        kind = KIND_SITES
    return NameCheck(
        path=path,
        name=node.name,
        kind=kind,
        words=words,
        sites=sites,
        rule_ids=[r.id for r in rules],
        types=types,
        can_be_project=kind == KIND_WORDS and not sites and not advanced and can_become_project(cfg, path),
    )


def type_folder_checks(cfg: Config) -> list[NameCheck]:
    """Every type folder that also sorts by name or website, except ones the person kept."""
    arch = working_architecture(cfg)
    kept = {norm_path(p).lower() for p in getattr(cfg, "kept_name_folders", [])}
    out: list[NameCheck] = []
    for node in arch.nodes:
        path = path_of(arch, node)
        if path.lower() in kept:
            continue
        check = name_check(cfg, path, arch)
        if check is not None:
            out.append(check)
    return sorted(out, key=lambda c: c.path.lower())


def sort_by_type_only(cfg: Config, path: str) -> Change:
    """Make ``path`` sort by file type alone: drop its words, websites and the person's name rules.

    A folder with file types keeps exactly those types, so every file of them lands
    here (or in its folders inside) again, and files of them waiting in Other move
    back in. A folder with no file types of its own gets nothing new; files go to
    their type folder instead. No other folder's types change.
    """
    check = name_check(cfg, path)
    if check is None:
        return Change(copy.deepcopy(cfg), "No change", selected_path=norm_path(path))
    arch = working_architecture(cfg)
    node = find_node(arch, check.path)
    assert node is not None
    work = _drop_covered_rules(cfg, arch, node)
    gone = set(check.rule_ids)
    work.rules = [r for r in work.rules if r.id not in gone]
    node.keywords = []
    node.domains = []
    # File types it only listed to narrow a word or website match stay with their type folder.
    node.extensions = list(check.types)
    if not node.extensions:
        node.premade_key = MANUAL_KEY
    change = Change(_compile(arch, work), "", selected_path=check.path, fill_path=check.path if node.extensions else "")
    if check.kind == KIND_MIXED:
        change.message = f"“{check.name}” now sorts by type only"
    elif check.kind == KIND_SITES:
        change.message = f"“{check.name}” no longer sorts by website. New files go to their type folder."
    else:
        change.message = f"“{check.name}” no longer sorts by name. New files go to their type folder."
    return change


def keep_sorting_by_name(cfg: Config, path: str) -> Change:
    """Remember that the person wants ``path`` to keep its words or websites. Nothing else changes."""
    clean = norm_path(path)
    out = copy.deepcopy(cfg)
    if clean.lower() not in {p.lower() for p in out.kept_name_folders}:
        out.kept_name_folders.append(clean)
    leaf = clean.split("\\")[-1]
    return Change(out, f"“{leaf}” stays as it is. You won’t be asked about it again.", selected_path=clean)


def project_from_folder_words(cfg: Config, path: str, name: str, words: list[str] | str) -> Change:
    """Make a project from words a type folder had, and set that folder back to sorting by type only.

    Both folders are filled: the project with the files that carry its words, and the
    type folder with files of its types waiting in Other. The New project sheet shows
    that plan first and hands over only what the person ticked.
    """
    fixed = sort_by_type_only(cfg, path)
    made = add_project(fixed.config, name, words)
    leaf = norm_path(path).split("\\")[-1]
    return Change(
        made.config,
        f"Made {made.selected_path.split(chr(92))[-1]}. “{leaf}” now sorts by type only",
        selected_path=made.selected_path,
        fill_path=made.selected_path,
        fill_paths=[fixed.fill_path] if fixed.fill_path else [],
    )


def apply_layout(cfg: Config, arch: FolderArchitecture) -> Config:
    """Compile a whole layout (for example a restored snapshot) into settings."""
    return _compile(arch.clone(), cfg)


__all__ = [
    "KIND_MIXED",
    "KIND_SITES",
    "KIND_WORDS",
    "NameCheck",
    "keep_sorting_by_name",
    "name_check",
    "project_from_folder_words",
    "sort_by_type_only",
    "type_folder_checks",
    "DONE_PATH",
    "active_projects",
    "add_project",
    "add_projects_from",
    "can_become_project",
    "done_projects",
    "folder_kind",
    "in_projects_area",
    "is_fixed_projects_folder",
    "make_project",
    "project_at",
    "set_project_by_type",
    "set_project_done",
    "set_project_words",
    "Change",
    "DesignerError",
    "FolderCues",
    "MANUAL_KEY",
    "TYPE_CHOICES",
    "add_folder",
    "add_project_folders",
    "adopt_existing_folders",
    "use_kind_folders",
    "new_folders_in",
    "advanced_rules_for",
    "extra_rules_for",
    "remove_rule",
    "rule_cues",
    "teach",
    "apply_layout",
    "check_folder_name",
    "clean_name",
    "describe_cues",
    "find_node",
    "folder_cues",
    "is_manual",
    "merge_folder",
    "merge_targets",
    "move_folder",
    "norm_path",
    "path_of",
    "remove_folder",
    "removal_summary",
    "rename_folder",
    "set_cues",
    "type_names_for",
    "valid_move_targets",
    "why_cannot_move",
    "working_architecture",
]
