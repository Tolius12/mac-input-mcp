"""One color per model family, shared by the menu-bar pill (statusbar.py) and the ghost pointer
(ghost.py), so an agent's pointer and its pill always match. Pure; no AppKit.

The owner name (T3CU_OWNER such as "claude-edit", or the T3 default "<model>·<thread>" such as
"Opus 5.5·00000000" or "Gemini 4 Neon·00000000") is matched case-insensitively: brand names
(claude, gpt, codex, gemini...) anywhere, so "claudecode" is Claude; model names (opus, sol,
luna...) only as a whole word (letter runs and CamelCase parts), so "console" is not Sol.
Families are checked in order, so the color follows the MODEL whichever app launched it (Gemini
through Cursor is still blue). Anything else is gray. A stalled agent's
pill is red whatever its family (the ghost keeps the family color: it never shows "stalled").
"""
from __future__ import annotations

import re

CLAUDE = "#D97757"   # coral
OPENAI = "#10A37F"   # green
GEMINI = "#4285F4"   # blue
OTHER = "#8E8E93"    # gray
STALLED = "#FF3B30"  # red, overrides the family color on the pill
AMBER = "#FF9F0A"    # the waiting ring

FAMILIES: list[tuple[str, tuple[str, ...], str]] = [
    ("claude", ("claude", "anthropic", "opus", "sonnet", "fable", "haiku"), CLAUDE),
    ("openai", ("gpt", "codex", "sol", "astra", "terra", "luna", "openai"), OPENAI),
    ("gemini", ("gemini", "neon", "carbon", "hydrogen", "antigravity", "google"), GEMINI),
]


BRANDS = {"claude", "anthropic", "gpt", "codex", "openai", "gemini", "antigravity", "google"}  # match anywhere

_O_SERIES = re.compile(r"(?<![a-z0-9])o[1-9](?![a-z0-9])")  # OpenAI o1, o3-mini, o4-mini


def _words(owner: str) -> set[str]:
    """Whole words, lowercase: letter runs ('GPT-6.2 Sol' -> gpt, sol; 'claude2' -> claude) plus
    CamelCase parts ('claudeAgent' -> claude, agent)."""
    return set(re.findall(r"[a-z]+", owner.lower())) | {w.lower() for w in re.findall(r"[A-Z]?[a-z]+", owner)}


def family(owner: str | None) -> str:
    o = owner or ""
    low, words = o.lower(), _words(o)
    for name, keys, _ in FAMILIES:
        if (words.intersection(keys) or any(k in low for k in keys if k in BRANDS)
                or (name == "openai" and _O_SERIES.search(low))):
            return name
    return "other"


def model_color(owner: str | None) -> str:
    """Hex color for an owner name: its family's color, else gray."""
    f = family(owner)
    return next((c for name, _, c in FAMILIES if name == f), OTHER)


def pill_color(owner: str | None, display: str) -> str:
    """The pill fill: red when stalled, else the family color."""
    return STALLED if display == "stalled" else model_color(owner)


def rgb(hex_color: str) -> tuple[float, float, float]:
    """'#D97757' -> (0.851, 0.467, 0.341)."""
    h = hex_color.lstrip("#")
    return tuple(int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4))  # type: ignore[return-value]
