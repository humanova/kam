"""Texts the corpus holds in more than one edition, and which edition is the better one.

Kutadgu Bilig is here as typed text and as a machine reading of another print; most inscriptions are here from the
Türk Bitig catalogue and from bitig.kz. A word page shows a line that two of them share once, from the better one.
The order is a judgement about the copies, kept in corpus/curation/editions.json. Only the drawing of the page uses it:
search, the stored entries and what agents read hold every edition."""
from __future__ import annotations

import functools
import json
import re
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from kamcorpus.phase2.search import skeleton
from kamplatform import config, inscriptions

_ALIKE = 0.7    # share of the consonants that two editions of one line have in common, at least
_FEWEST = 8     # consonants: a shorter piece is the same line only if it is equal


def list_path() -> Path:
    return config.project_root() / "corpus" / "curation" / "editions.json"


@functools.lru_cache(maxsize=1)
def _list() -> dict[str, Any]:
    try:
        return json.loads(list_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"texts": [], "inscriptions": {"sources": [], "works": {}}}


@functools.lru_cache(maxsize=1)
def _books() -> dict[str, tuple[str, int]]:
    return {w: (t["title"], i) for t in _list()["texts"] for i, w in enumerate(t["editions"])}


def _edition(work_id: str | None) -> tuple[str, int]:
    """(the text, this work's place among its editions); a work that is here once is its own text."""
    work, ins = work_id or "", _list()["inscriptions"]
    if stone := ins["works"].get(work) or inscriptions.name(work):
        source = work.split(":")[0]
        return f"inscription {stone}", ins["sources"].index(source) if source in ins["sources"] else len(ins["sources"])
    return _books().get(work, (work, 0))


def text_of(work_id: str | None) -> str:
    return _edition(work_id)[0]


def place(work_id: str | None) -> int:
    """0 for the best edition."""
    return _edition(work_id)[1]


def _letters(text: str) -> str:
    """The consonants alone: editors differ in vowels, accents, word breaks and in y or j."""
    return re.sub(r"[^a-z]|[aeiouyj]", "", skeleton(text or "").replace("ng", "n"))


def alike(a: str, b: str) -> float:
    """How much of the shorter piece stands in the other one, in the same order (0 to 1)."""
    x, y = sorted((_letters(a), _letters(b)), key=len)
    if len(x) < _FEWEST:
        return float(bool(x) and skeleton(a) == skeleton(b))
    return sum(m.size for m in SequenceMatcher(None, x, y, autojunk=False).get_matching_blocks() if m.size > 2) / len(x)


def same_line(a: str, b: str) -> bool:
    return alike(a, b) >= _ALIKE
