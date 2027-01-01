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
    Skin(
        "snow",
        "Snow Day",
        "snow",
        "Type let it snow in the tester",
        "Wish for a white winter in the tester.",
        "A red knit beanie with a pom-pom and a striped scarf.",
    ),
    Skin(
        "wizard",
        "Sorty the Wise",
        "wizard",
        "Type abracadabra in the tester",
        "Every magician knows the magic word. Type it in the tester.",
        "A tall purple wizard hat with a gold star, and his reading glasses.",
    ),
    Skin(
        "ra",
        "Sorty Ra",
        "ra",
        "Type praise the sun in the tester",
        "Greet the sun god of Egypt in the tester.",
        "A red sun disk with a gold cobra, a striped headcloth, dark eye lines and a wide gold collar.",
    ),
)

SKIN_IDS: tuple[str, ...] = tuple(s.id for s in SKINS)
EGGS: tuple[str, ...] = tuple(s.egg for s in SKINS if s.egg)
DEFAULT_SKIN = "classic"

# Secrets that unlock something other than a look. "star": the tiny star that
# shows beside Space Cadet once that look is found. Clicking it unlocks the
# Space theme (Settings > General > Appearance).
STAR_EGG = "star"
THEME_EGGS: tuple[str, ...] = (STAR_EGG,)
ALL_EGGS: tuple[str, ...] = EGGS + THEME_EGGS

# Words typed in the Folders tester that are secrets, and the secret each finds.
_TESTER_WORDS = {
    "benchy": "benchy",
    "senpai": "senpai",
    "let it snow": "snow",
    "abracadabra": "wizard",
    "praise the sun": "ra",
    "hail ra": "ra",
    "sorty": "party",
    "party": "party",
}


def tester_egg(text: str) -> str | None:
    """The secret a word typed in the tester finds, or None.

    Case, extra spaces and a closing "!" or "." do not matter, so
    "Let it snow!" works as well as "let it snow".
    """
    words = " ".join(str(text or "").lower().split()).rstrip("!. ")
    return _TESTER_WORDS.get(words)


def star_shows(found: list[str]) -> bool:
    """The tiny star beside Space Cadet shows once Space Cadet is found."""
    return "rocket" in found


def space_theme_unlocked(found: list[str]) -> bool:
    return STAR_EGG in found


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
            if v in ALL_EGGS and v not in out:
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
