"""Unified Sorting Flow trace & Teach-by-Example inference engine.

Wraps :func:`download_sorter.router.evaluate` and :class:`download_sorter.service.SorterService`
hold rules so the Sorting Flow UI, CLI
``--explain``, Detox batch cleanup, and live watcher always share one source of truth.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
from typing import Any

from download_sorter.config import Rule
from download_sorter.router import (
    extract_host,
)


@dataclass(frozen=True)
class TypeBucket:
    """Visual file-type bucket shown in Step 3 of Sorting Flow."""

    id: str
    name: str
    default_folder: str
    extensions: tuple[str, ...]
    unzippable: bool = False


TYPE_BUCKETS: tuple[TypeBucket, ...] = (
    TypeBucket(
        id="t-docs",
        name="Documents",
        default_folder="Documents",
        extensions=(".pdf", ".doc", ".docx", ".xls", ".xlsx", ".csv", ".ppt", ".pptx", ".txt", ".md", ".rtf", ".epub"),
    ),
    TypeBucket(
        id="t-imgs",
        name="Images",
        default_folder="Images",
        extensions=(".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp", ".heic", ".avif", ".ico"),
    ),
    TypeBucket(
        id="t-3d",
        name="3D & CAD",
        default_folder="3D Models",
        extensions=(".3mf", ".stl", ".obj", ".gcode", ".bgcode", ".step", ".stp", ".iges", ".igs", ".f3d", ".sldprt", ".dxf"),
    ),
    TypeBucket(
        id="t-media",
        name="Video & Audio",
        default_folder="Videos",
        extensions=(".mp4", ".mkv", ".mov", ".avi", ".webm", ".mp3", ".wav", ".flac", ".m4a", ".ogg"),
    ),
    TypeBucket(
        id="t-arc",
        name="Archives",
        default_folder="Archives",
        extensions=(".zip", ".7z", ".rar", ".tar", ".gz", ".xz"),
        unzippable=True,
    ),
    TypeBucket(
        id="t-app",
        name="Installers",
        default_folder="Installers",
        extensions=(".exe", ".msi", ".msix", ".appx", ".dmg", ".pkg"),
    ),
    TypeBucket(
        id="t-code",
        name="Code",
        default_folder="Code",
        extensions=(".py", ".js", ".ts", ".html", ".css", ".json", ".yaml", ".yml", ".cpp", ".c", ".rs", ".go"),
    ),
)

_EXT_TO_BUCKET_ID: dict[str, str] = {
    ext: bucket.id for bucket in TYPE_BUCKETS for ext in bucket.extensions
}


def infer_teach_cues(filename: str, source_url: str = "") -> dict[str, Any]:
    """Infer toggleable Teach-by-Example rule cues from a dropped file and its source URL."""
    p = Path(filename)
    ext = p.suffix.lower()
    raw_tokens = [tok for tok in re.split(r"[^a-z0-9]+", p.stem.lower()) if len(tok) >= 3]
    # Prefer the first non-numeric word as the default selected keyword
    first_word_idx = next((i for i, tok in enumerate(raw_tokens) if not tok.isdigit()), -1)

    word_cues: list[dict[str, Any]] = []
    seen: set[str] = set()
    for idx, tok in enumerate(raw_tokens):
        if tok in seen:
            continue
        seen.add(tok)
        word_cues.append(
            {
                "kind": "word",
                "value": tok,
                "label": f'"{tok}"',
                "checked": idx == first_word_idx,
            }
        )
        if len(word_cues) >= 3:
            break

    host = extract_host(source_url)
    best_word = raw_tokens[first_word_idx] if first_word_idx >= 0 else (raw_tokens[0] if raw_tokens else "")
    return {
        "filename": p.name,
        "ext": ext,
        "host": host,
        "best_word": best_word,
        "word_cues": word_cues,
    }


def build_rule_from_cues(
    *,
    title: str,
    destination: str,
    words: list[str],
    extensions: list[str],
    domains: list[str],
) -> Rule:
    """Construct a validated :class:`Rule` from Teach-by-Example cues."""
    return Rule(
        id=f"teach_{abs(hash((title, destination, tuple(words), tuple(domains)))) % 10_000_000}",
        name=title.strip() or "New Rule",
        destination=destination.replace("/", "\\").strip("\\") or "Other",
        keywords=[w.strip() for w in words if w.strip()],
        domains=[d.strip() for d in domains if d.strip()],
        extensions=[e.strip().lower() for e in extensions if e.strip()],
        enabled=True,
    )
