"""X's weighted post length (twitter-text v3 rules, simplified to err on the long side)."""

from __future__ import annotations

import re

LIMIT = 280
URL_WEIGHT = 23
URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
# Code point ranges that count as one; everything else (CJK, emoji) counts as two.
LIGHT = ((0x0000, 0x10FF), (0x2000, 0x200D), (0x2010, 0x201F), (0x2032, 0x2037))


def _char_weight(ch: str) -> int:
    cp = ord(ch)
    return 1 if any(lo <= cp <= hi for lo, hi in LIGHT) else 2


def weighted_length(text: str) -> int:
    total = 0
    pos = 0
    for m in URL_RE.finditer(text):
        total += sum(_char_weight(c) for c in text[pos : m.start()])
        total += URL_WEIGHT
        pos = m.end()
    total += sum(_char_weight(c) for c in text[pos:])
    return total


def fits(text: str, limit: int = LIMIT) -> bool:
    return 0 < weighted_length(text) <= limit


def trim(text: str, limit: int = LIMIT) -> str:
    """Cut at a word boundary with an ellipsis when a draft runs over."""
    if weighted_length(text) <= limit:
        return text
    words = text.split(" ")
    while words and weighted_length(" ".join(words) + "…") > limit:
        words.pop()
    return (" ".join(words) + "…") if words else text[: limit - 1] + "…"
