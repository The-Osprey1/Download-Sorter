"""Search for the Settings tab: find a setting by any word in its name or description."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class SettingsEntry:
    """One thing the Settings search can find: a section or a single setting."""

    title: str
    subtitle: str
    words: str
    section: str
    section_title: str
    widget: Any = field(default=None, compare=False, repr=False)


def match_settings(entries: list[SettingsEntry], query: str, limit: int = 12) -> list[SettingsEntry]:
    """Entries holding every word of ``query``, best first.

    A word in the title counts most, then one in the hidden search words, then
    one in the description. Each title shows up once.
    """
    words = [w for w in query.lower().split() if w]
    if not words:
        return []
    scored: list[tuple[int, int, SettingsEntry]] = []
    seen: set[str] = set()
    for order, entry in enumerate(entries):
        title = entry.title.lower()
        rest = f"{entry.words} {entry.subtitle}".lower()
        if not all(w in title or w in rest for w in words):
            continue
        key = title.strip()
        if key in seen:
            continue
        seen.add(key)
        score = 0
        for w in words:
            if title.startswith(w):
                score += 4
            elif w in title:
                score += 3
            elif w in entry.words.lower():
                score += 2
            else:
                score += 1
        scored.append((-score, order, entry))
    scored.sort(key=lambda t: (t[0], t[1]))
    return [entry for _s, _o, entry in scored[:limit]]
