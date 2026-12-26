"""Detect pages where a vision-language OCR model stopped reading and started generating.

Two independent signs, both cheap enough to run on every page at ingest:
  1. Tandem repeats: the same unit of 1..12 tokens printed back to back at least four times ("quod quod quod ...").
     Abbreviation-dense dictionary pages ("[ع . س . ]", "p. a.") repeat units often but never back to back, so they
     do not trigger it.
  2. Fabricated strings: boilerplate or words that cannot stand on the page being read (an e-mail address or
     "vitamin", coined 1912, on a page printed in 1680).
"""
from __future__ import annotations

import re
from operator import eq
from typing import Any

MAX_UNIT = 12
MIN_REPEATS = 4
MIN_RUN_TOKENS = 8

_BOILERPLATE_RE = re.compile(r"srujanika|@gmail\.com|digitali[sz]ed by\s+\w+@", re.I)
# Coinages younger than any book this list is applied to (see PRE_1800_ANACHRONISMS use below).
_PRE_1800_ANACHRONISM_RE = re.compile(r"\b(?:vitamins?|eucalyptus|business, commerce, industry)\b", re.I)


def tandem_repeat_fraction(text: str | None) -> float:
    """Share of the page's tokens that lie inside back-to-back repeats (0.0 for any normally read page)."""
    toks = (text or "").split()
    n = len(toks)
    if n < MIN_RUN_TOKENS:
        return 0.0
    covered = bytearray(n)
    for unit in range(1, MAX_UNIT + 1):
        # same[i]: token i equals the token one unit later. A run of k ones is a repeat of k + unit tokens.
        need = max((MIN_REPEATS - 1) * unit, MIN_RUN_TOKENS - unit)
        same = bytes(map(eq, toks, toks[unit:]))
        i = same.find(b"\x01" * need)
        while i >= 0:
            j = same.find(b"\x00", i)
            j = len(same) if j < 0 else j
            # A row of leader dots or dashes is printed, not generated: the repeated unit must contain a letter.
            if any(ch.isalpha() for tok in toks[i : i + unit] for ch in tok):
                covered[i : j + unit] = b"\x01" * (j + unit - i)
            i = same.find(b"\x01" * need, j)
    return sum(covered) / n


def hallucination_report(text: str | None, *, printed_before: int | None = None) -> dict[str, Any]:
    """{"hallucinated": bool, "reasons": [...], "tandem_fraction": float} for one OCR page."""
    frac = tandem_repeat_fraction(text)
    reasons: list[str] = []
    if frac > 0:
        reasons.append("tandem_loop")
    if _BOILERPLATE_RE.search(text or ""):
        reasons.append("fabricated_boilerplate")
    if printed_before is not None and printed_before <= 1800:
        m = _PRE_1800_ANACHRONISM_RE.search(text or "")
        if m:
            reasons.append(f"anachronism:{m.group(0).lower()}")
    return {"hallucinated": bool(reasons), "reasons": reasons, "tandem_fraction": round(frac, 4)}


_WORD_RE = re.compile(r"[^\W\d_]{3,}")
_BROKEN_WORD_RE = re.compile(r"(?<=\w)[-\u00ad¬]\s*+(?=[a-zçğıöşü])")


def legible_fraction(text: str | None, vocabulary: frozenset[str]) -> float:
    """Share of the page's words (three letters or more) that occur in `vocabulary` (Turkish lower case). 0.0 without words."""
    s = _BROKEN_WORD_RE.sub("", text or "").replace("I", "ı").replace("İ", "i").lower()
    words = _WORD_RE.findall(s)
    return sum(w in vocabulary for w in words) / len(words) if words else 0.0
