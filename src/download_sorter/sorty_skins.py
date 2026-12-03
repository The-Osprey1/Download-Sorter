"""Sorty's looks, one for each Easter egg. Qt-free so the rules are easy to test.

Finding a secret adds it to ``Config.found_eggs``. The first one opens the
hidden Customization section in Settings, where ``Config.sorty_skin`` picks the
look Sorty wears everywhere. Classic is always there.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Skin:
    id: str
    name: str
    egg: str  # the Easter egg that unlocks it ("" for Classic)
    how: str  # how the secret is found, shown once the look is unlocked
    hint: str  # a small clue shown while the look is still locked
    about: str


SKINS: tuple[Skin, ...] = (
    Skin("classic", "Classic", "", "Always yours", "", "Sorty with his reading glasses."),
    Skin(
        "party",
        "Party King",
        "party",
        "Click Sorty 5 times fast",
        "Sorty loves attention. Lots of it, fast.",
        "A gold crown with three jewels and pixel shades.",
    ),
    Skin(
        "captain",
        "Captain Benchy",
        "benchy",
        "Type benchy in the tester",
        "Where would a famous little test boat go?",
        "A captain's hat with a gold anchor.",
    ),
    Skin(
        "stunt",
        "Stunt Star",
        "flip",
        "↑ ↑ ↓ ↓ ← → ← → B A",
        "An old game code still works here.",
        "A red sweatband and a flowing cape.",
    ),
    Skin(
        "school",
        "School Days",
        "senpai",
        "Type senpai in the tester",
        "Who do you look up to? Type it in the tester.",
        "A sailor collar, a red neckerchief bow and a hair ribbon.",
    ),
    Skin(
        "owl",
        "Night Owl",
        "owl",
        "Click Sorty between midnight and 4 AM",
        "Sorty stays up late. Say hi when everyone else is asleep.",
        "A floppy starry nightcap with a fluffy pom-pom.",
    ),
    Skin(
        "rocket",
        "Space Cadet",
        "rocket",
        "Press and hold Sorty for 3 seconds",
        "Hold on to Sorty and don't let go.",
        "A round glass space helmet with a little antenna.",
    ),
)

SKIN_IDS: tuple[str, ...] = tuple(s.id for s in SKINS)
EGGS: tuple[str, ...] = tuple(s.egg for s in SKINS if s.egg)
DEFAULT_SKIN = "classic"


def skin(skin_id: str) -> Skin:
    for s in SKINS:
        if s.id == skin_id:
            return s
    return SKINS[0]


def skin_for_egg(egg: str) -> Skin | None:
    for s in SKINS:
        if s.egg and s.egg == egg:
            return s
    return None


def normalize_eggs(values: object) -> list[str]:
    """Known secrets only, each once, in the order they were found."""
    out: list[str] = []
    if isinstance(values, (list, tuple)):
        for v in values:
            v = str(v).strip().lower()
            if v in EGGS and v not in out:
                out.append(v)
    return out


def normalize_skin(skin_id: object, found: list[str]) -> str:
    """A look the person may wear: Classic, or one whose secret they found."""
    s = skin(str(skin_id or "").strip().lower())
    if s.egg and s.egg not in found:
        return DEFAULT_SKIN
    return s.id


def is_unlocked(skin_id: str, found: list[str]) -> bool:
    s = skin(skin_id)
    return not s.egg or s.egg in found
