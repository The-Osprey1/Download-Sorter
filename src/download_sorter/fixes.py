"""Fixing wrong sorts: the logic behind the Tidy review, Move to…, and projects.

Nothing here touches the disk or Qt. The Tidy review shows a :class:`PlanItem`
for each loose file, marks the ones the app is unsure about, and lets the person
move any of them. A move can become a rule ("Always"), which goes ahead of the
built-in sorting, and the review then offers to move the look-alike files too.

Projects are named groups with a word or two (for example "lamp"). A file whose
name holds one of the words goes to the project's folder whatever its type,
ahead of every rule. They live in ``Config.projects`` and the router checks them
first.
"""

from __future__ import annotations

import copy
import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from download_sorter import other_places
from download_sorter.config import DONE_FOLDER, PROJECTS_FOLDER, Config, Project, Rule
from download_sorter.dest import folder_name_problem
from download_sorter.router import (
    FileCandidate,
    RouteDecision,
    extract_host,
    name_has_word,
    normalize_tokens,
    rule_matches_file,
)
from download_sorter.rule_text import describe_rule_plain_english

FIX_RULE_PREFIX = "fix-"
GENERATED_PREFIX = "arch-"

# File types that often belong in more than one kind of folder. When one of these
# was sorted by its type alone, the review asks the person to check it.
AMBIGUOUS_TYPES: dict[str, str] = {
    ".nc": "CNC toolpaths or 3D printer files",
    ".tap": "CNC toolpaths or 3D printer files",
    ".ngc": "CNC toolpaths or 3D printer files",
    ".gcode": "3D printer files or CNC toolpaths",
    ".svg": "pictures or laser and vinyl cutting files",
    ".dxf": "CAD drawings or cutting files",
    ".json": "settings, data or code",
    ".xml": "settings, data or documents",
    ".csv": "spreadsheets or data exports",
    ".txt": "notes, logs or code",
    ".bin": "firmware or data",
    ".zip": "almost anything inside",
}


class FixError(ValueError):
    """Raised when a fix cannot be made. The message is shown to the person."""


def _norm(path: str) -> str:
    return "\\".join(p.strip() for p in str(path or "").replace("/", "\\").split("\\") if p.strip())


def _under(path: str, prefix: str) -> bool:
    p, q = _norm(path).lower(), _norm(prefix).lower()
    return bool(q) and (p == q or p.startswith(q + "\\"))


def leaf(path: str) -> str:
    return _norm(path).split("\\")[-1] if _norm(path) else "Downloads"


def crumb(path: str) -> str:
    return _norm(path).replace("\\", " › ") or "Downloads"


# ---------------------------------------------------------------------------
# The review plan
# ---------------------------------------------------------------------------
@dataclass
class PlanItem:
    """One loose file in the Tidy review and where it will go."""

    path: str
    filename: str
    dest: str
    source_url: str = ""
    guess: str = ""  # where the app first put it
    why: str = ""  # set when the app is unsure; says why
    checked: bool = False  # the person said it looks right, or fixed it
    fixed: bool = False  # the person moved it themselves
    by_rule: bool = False  # moved by a rule the person just made
    project: str = ""
    place: str = ""  # goes to this place outside Downloads instead: its name…
    place_path: str = ""  # …and its folder

    def send_to(self, dest: str) -> None:
        """Another folder in Downloads was picked."""
        self.dest = dest
        self.place = self.place_path = ""

    @property
    def goes_to(self) -> str:
        """Where it goes, in words."""
        return f"{self.place} (outside Downloads)" if self.place else crumb(self.dest)

    def __post_init__(self) -> None:
        self.dest = _norm(self.dest)
        self.guess = _norm(self.guess or self.dest)

    @property
    def ext(self) -> str:
        return Path(self.filename).suffix.lower()

    @property
    def host(self) -> str:
        return extract_host(self.source_url)

    @property
    def unsure(self) -> bool:
        return bool(self.why) and not self.checked


def dest_folder(dec: RouteDecision) -> str:
    if dec.action != "move" or dec.relative_dest is None:
        return ""
    return _norm(str(Path(dec.relative_dest).parent))


def _is_type_only(dec: RouteDecision, cfg: Config) -> bool:
    """True when only the file's type decided where it goes."""
    if dec.match_type in ("extension", "fallback"):
        return True
    if dec.match_type != "rule":
        return False
    rule = next((r for r in cfg.rules if r.name == dec.matched_rule), None)
    return bool(
        rule is not None
        and str(rule.id).startswith(GENERATED_PREFIX)
        and rule.extensions
        and not (rule.keywords or rule.domains)
    )


def _name_hint(filename: str, dest: str, cfg: Config) -> str:
    """A folder whose words the file's name has, when the file is going somewhere else."""
    ext = Path(filename).suffix.lower()
    for rule in cfg.rules:
        if not rule.enabled or not rule.keywords or not rule.extensions or ext in rule.extensions:
            continue
        if _under(dest, rule.destination) or _under(rule.destination, dest):
            continue
        if any(name_has_word(filename, x) for x in rule.exclude_keywords):
            continue
        word = next((k for k in rule.keywords if name_has_word(filename, k)), "")
        if word:
            return f"The name has “{word}”, which {leaf(rule.destination)} looks for, but that folder only takes other types."
    return ""


def build_plan(
    decisions: list[tuple[FileCandidate, RouteDecision]], cfg: Config, reachable: set[str] | None = None
) -> list[PlanItem]:
    """Turn routing decisions into review items, marking the ones worth a second look.

    ``reachable``: folders outside Downloads that are there right now. Files one of them
    takes right away are shown going there.

    Only the first file of each unclear type and folder is marked, so ten .nc files
    ask once, not ten times. The rest still show under their folder.
    """
    items: list[PlanItem] = []
    flagged_types: set[tuple[str, str]] = set()
    type_counts: dict[tuple[str, str], int] = {}
    for cand, dec in decisions:
        dest = dest_folder(dec)
        if dest and _is_type_only(dec, cfg):
            key = (Path(cand.filename).suffix.lower(), dest.lower())
            type_counts[key] = type_counts.get(key, 0) + 1
    for cand, dec in decisions:
        dest = dest_folder(dec)
        if not dest:
            continue
        item = PlanItem(
            path=str(cand.path or cand.filename),
            filename=cand.filename,
            dest=dest,
            source_url=cand.source_url or "",
        )
        place = other_places.place_for(
            cfg, cand.filename, source_url=cand.source_url or "", folder=dest, when=other_places.WHEN_NOW
        )
        if place is not None and place.path in (reachable or ()):
            item.place, item.place_path = place.name, place.path
            items.append(item)
            continue
        if dec.matched_rule.startswith("Project: "):
            item.project = dec.matched_rule[len("Project: ") :]
        elif _is_type_only(dec, cfg) and dec.match_type != "fallback":
            ext = item.ext
            key = (ext, dest.lower())
            if ext in AMBIGUOUS_TYPES and key not in flagged_types:
                flagged_types.add(key)
                more = type_counts.get(key, 1) - 1
                tail = (
                    f" {more} more {ext} file{'s go' if more != 1 else ' goes'} there too." if more > 0 else ""
                )
                item.why = f"{ext} files can be {AMBIGUOUS_TYPES[ext]}. Guessed {crumb(dest)}.{tail}"
            else:
                hint = _name_hint(cand.filename, dest, cfg)
                if hint:
                    item.why = f"{hint} Guessed {crumb(dest)}."
        items.append(item)
    return items


# ---------------------------------------------------------------------------
# Rules made from a fix
# ---------------------------------------------------------------------------
@dataclass
class RuleOption:
    """One way to turn a fix into a rule, in the words the review shows."""

    label: str
    keywords: list[str] = field(default_factory=list)
    extensions: list[str] = field(default_factory=list)
    domains: list[str] = field(default_factory=list)

    def rule(self, dest: str) -> Rule:
        return Rule(
            id=f"{FIX_RULE_PREFIX}{uuid.uuid4().hex[:8]}",
            name=f"{cap(self.label)} → {leaf(dest)}",
            destination=_norm(dest),
            keywords=list(self.keywords),
            extensions=list(self.extensions),
            domains=list(self.domains),
        )


def cap(text: str) -> str:
    return text[:1].upper() + text[1:]


_WORD_RE = re.compile(r"[^a-z0-9]+")


def name_words(filename: str) -> list[str]:
    """Words in a file name that are worth matching on: letters only, three or more."""
    stem = Path(filename).stem.lower()
    out: list[str] = []
    for tok in _WORD_RE.split(stem):
        if len(tok) >= 3 and tok.isalpha() and tok not in out and tok not in _STOP_WORDS:
            out.append(tok)
    return out


_STOP_WORDS = frozenset(
    {"the", "and", "for", "with", "copy", "final", "new", "file", "download", "untitled", "img", "image", "screenshot"}
)


def rule_options(filename: str, source_url: str = "") -> list[RuleOption]:
    """Ways to remember a fix, the most likely first."""
    ext = Path(filename).suffix.lower()
    host = extract_host(source_url)
    words = name_words(filename)
    opts: list[RuleOption] = []
    by_type = RuleOption(f"{ext} files", extensions=[ext]) if ext else None
    from_site = RuleOption(f"{ext} files from {host}", extensions=[ext], domains=[host]) if ext and host else None
    by_word = RuleOption(f"files named “{words[0]}”", keywords=[words[0]]) if words else None
    order = (by_type, from_site, by_word) if ext in AMBIGUOUS_TYPES or not by_word else (by_word, from_site, by_type)
    for opt in order:
        if opt is not None:
            opts.append(opt)
    return opts


def _same_cues(a: Rule, b: Rule) -> bool:
    def key(r: Rule) -> tuple:
        return (
            tuple(sorted(e.lower() for e in r.extensions)),
            tuple(sorted(k.lower() for k in r.keywords)),
            tuple(sorted(d.lower() for d in r.domains)),
        )

    return key(a) == key(b)


def add_fix_rule(cfg: Config, opt: RuleOption, dest: str) -> tuple[Config, Rule]:
    """Save ``opt`` as a rule sending files to ``dest``, ahead of every other rule."""
    if not _norm(dest):
        raise FixError("Pick a folder first.")
    rule = opt.rule(dest)
    out = copy.deepcopy(cfg)
    # One rule per pattern: an older fix for the same files is replaced.
    out.rules = [r for r in out.rules if not (str(r.id).startswith(FIX_RULE_PREFIX) and _same_cues(r, rule))]
    out.rules.insert(0, rule)
    return out, rule


def option_matches(opt: RuleOption, filename: str, source_url: str = "") -> bool:
    return rule_matches_file(opt.rule("x"), filename, source_url)


def similar_items(items: list[PlanItem], opt: RuleOption, dest: str, *, skip: PlanItem | None = None) -> list[PlanItem]:
    """Files in the review that the new rule also matches and that are going somewhere else."""
    out = []
    for it in items:
        if it is skip or it.fixed or it.project or _norm(it.dest).lower() == _norm(dest).lower():
            continue
        if option_matches(opt, it.filename, it.source_url):
            out.append(it)
    return out


def user_rules(cfg: Config) -> list[Rule]:
    """The rules the person made or added, not the ones the folders make."""
    return [r for r in cfg.rules if not str(r.id).startswith(GENERATED_PREFIX)]


def rule_sentence(rule: Rule) -> str:
    """A rule as one plain sentence, like “Put .nc files in 3D Models › CNC”."""
    text = describe_rule_plain_english(
        extensions=rule.extensions,
        keywords=rule.keywords,
        domains=rule.domains,
        destination=rule.destination,
        match_mode=rule.match_mode,
        exclude_keywords=rule.exclude_keywords,
        content_keywords=rule.content_keywords,
        regex_pattern=rule.regex_pattern,
        min_size_mb=rule.min_size_mb,
        max_size_mb=rule.max_size_mb,
        min_age_days=rule.min_age_days,
    )
    if text.startswith("Moves ") and " → " in text:
        body, _, where = text[len("Moves ") :].rpartition(" → ")
        text = f"Put {body} in {where}"
    if not rule.enabled:
        text += " (turned off)"
    return text


def set_rule_destination(cfg: Config, rule_id: str, dest: str) -> Config:
    out = copy.deepcopy(cfg)
    rule = next((r for r in out.rules if r.id == rule_id), None)
    if rule is None:
        raise FixError("That rule no longer exists.")
    if not _norm(dest):
        raise FixError("Pick a folder first.")
    rule.destination = _norm(dest)
    if str(rule.id).startswith(FIX_RULE_PREFIX):
        rule.name = f"{rule.name.rsplit(' → ', 1)[0]} → {leaf(dest)}"
    return out


def delete_rule(cfg: Config, rule_id: str) -> Config:
    out = copy.deepcopy(cfg)
    if not any(r.id == rule_id for r in out.rules):
        raise FixError("That rule no longer exists.")
    out.rules = [r for r in out.rules if r.id != rule_id]
    return out


# ---------------------------------------------------------------------------
# Projects
# ---------------------------------------------------------------------------
_BAD_NAME = re.compile(r'[\\/:*?"<>|]')


def clean_words(raw: str | list[str]) -> list[str]:
    parts = raw if isinstance(raw, list) else re.split(r"[,;]", str(raw or ""))
    out: list[str] = []
    for p in parts:
        w = str(p).strip().strip("\"'“”").strip()
        if w and w.lower() not in (x.lower() for x in out):
            out.append(w)
    return out


def word_strength(word: str) -> int:
    """How many letters and digits of ``word`` the matcher actually looks for.

    The matcher drops punctuation and spaces, so “a!!” is the one-letter word “a”.
    """
    return len(normalize_tokens(str(word or "")).replace(" ", ""))


def project_folder(name: str) -> str:
    return f"{PROJECTS_FOLDER}\\{name.strip()}"


def check_project(cfg: Config, name: str, words: list[str], *, ignore: str = "") -> str:
    """Return a message saying what is wrong, or ``""`` when the project can be made."""
    clean = str(name or "").strip()
    if not clean:
        return "Give the project a name."
    if _BAD_NAME.search(clean) or clean.endswith(".") or len(clean) > 60:
        return 'A project name can\'t use \\ / : * ? " < > | or end with a dot.'
    name_problem = folder_name_problem(clean)
    if name_problem:
        return name_problem
    if clean.startswith(("_", ".")):
        return "Names that start with _ or . are kept for the app. Try another name."
    if clean.lower() == DONE_FOLDER.lower():
        return f"“{DONE_FOLDER}” is where finished projects go. Pick another name."
    if any(p.name.lower() == clean.lower() and p.name.lower() != ignore.lower() for p in cfg.projects):
        return f"There is already a project called {clean}."
    if not clean_words(words):
        return "Add at least one word that appears in the file names."
    for w in clean_words(words):
        if word_strength(w) == 0:
            return f"“{w}” has no letters or numbers to look for. Use a word from the file names."
        if word_strength(w) < 3:
            return "Use words of three letters or more, so the project doesn't catch everything."
    return ""


def add_project(cfg: Config, name: str, words: list[str] | str) -> tuple[Config, Project]:
    word_list = clean_words(words)
    problem = check_project(cfg, name, word_list)
    if problem:
        raise FixError(problem)
    project = Project(name=name.strip(), keywords=word_list, folder=project_folder(name))
    out = copy.deepcopy(cfg)
    out.projects.append(project)
    return out, project


def update_project(cfg: Config, name: str, words: list[str] | str) -> Config:
    out = copy.deepcopy(cfg)
    project = next((p for p in out.projects if p.name.lower() == name.lower()), None)
    if project is None:
        raise FixError("That project no longer exists.")
    word_list = clean_words(words)
    problem = check_project(out, project.name, word_list, ignore=project.name)
    if problem:
        raise FixError(problem)
    project.keywords = word_list
    return out


def remove_project(cfg: Config, name: str) -> Config:
    out = copy.deepcopy(cfg)
    before = len(out.projects)
    out.projects = [p for p in out.projects if p.name.lower() != name.lower()]
    if len(out.projects) == before:
        raise FixError("That project no longer exists.")
    return out


def project_matches(words: list[str], filenames: list[str]) -> list[str]:
    word_list = [w for w in clean_words(words) if word_strength(w) >= 3]
    return [f for f in filenames if any(name_has_word(f, w) for w in word_list)]


def suggest_project(filename: str, others: list[str]) -> tuple[str, list[str]]:
    """A name and the word list to start a project from ``filename``.

    The word shared by the most other files is picked first.
    """
    words = name_words(filename)
    if not words:
        return "", []
    best = max(words, key=lambda w: (sum(1 for o in others if name_has_word(o, w)), -words.index(w)))
    return cap(best), words


def project_sentence(project: Project) -> str:
    words = [f"“{w}”" for w in project.keywords]
    joined = words[0] if len(words) == 1 else ", ".join(words[:-1]) + f" or {words[-1]}"
    return f"Files whose names have {joined} go in {crumb(project.folder)}, whatever type they are"


__all__ = [
    "AMBIGUOUS_TYPES",
    "FixError",
    "PlanItem",
    "RuleOption",
    "add_fix_rule",
    "add_project",
    "build_plan",
    "check_project",
    "clean_words",
    "crumb",
    "delete_rule",
    "dest_folder",
    "leaf",
    "name_words",
    "option_matches",
    "project_folder",
    "project_matches",
    "project_sentence",
    "remove_project",
    "rule_options",
    "rule_sentence",
    "set_rule_destination",
    "similar_items",
    "suggest_project",
    "update_project",
    "user_rules",
]
