"""Lines whose original script was typed for one printed font.

bitig.kz and the Turkic Academy catalogue typed their runes on an ordinary keyboard, in a font that draws the keys as
runes. Without that font `original_script` holds the bare keys, last letter first: "iLGNS" for 𐰽𐰣𐰍𐰞𐰃. It stays stored as
given, but is no text to read, search or match words against ("dis" would be found in it). The table `runic_unicode`
holds the same lines in Unicode; a few lines, and the Manichaean ones, have no such version.
"""
from __future__ import annotations

import re
import sqlite3
from typing import NamedTuple

_LABEL = re.compile(r"(?<!legacy-)\bfont[- ]encod", re.I)
_RUNE = re.compile(r"[\U00010c00-\U00010c4f]")
_SURE = {"high", "shape"}      # "shape": the sign is certain, only its sound value is disputed


class Signs(NamedTuple):
    text: str           # in reading order, one printed row a line
    sure: bool          # False: some signs could not be told apart in the font


def is_typed(script: str | None, original: str | None = None) -> bool:
    """Whether a record's `script` label says that its original script is keys of a font, not text."""
    return bool(script and _LABEL.search(script)) and not _RUNE.search(original or "")


def signs(con: sqlite3.Connection, record_id: str, original: str | None = None) -> Signs | None:
    try:
        row = con.execute("SELECT unicode, confidence FROM runic_unicode WHERE record_id = ?", (record_id,)).fetchone()
    except sqlite3.OperationalError:            # a corpus file without the table
        return None
    if not row or not _RUNE.search(row[0] or ""):
        return None
    return Signs(in_rows(row[0], original), row[1] in _SURE)


def in_rows(text: str, original: str | None = None) -> str:
    """The signs with a line break wherever a printed row ends. The table joins the rows of bitig.kz lines, and with them
    the last word of a row and the first of the next; the stored keys still say where each row ended (" / ")."""
    if " / " in text:
        return "\n".join(p.strip() for p in text.split(" / "))
    rows = (original or "").split(" / ")
    sizes = [sum(ch not in " :" for ch in r) for r in rows]
    if len(rows) < 2 or sum(sizes) != sum(ch not in " :" for ch in text):
        return text
    out, at = [], 0
    for size in sizes[:-1]:
        end, seen = at, 0
        while seen < size:
            seen += text[end] not in " :"
            end += 1
        out.append(text[at:end])
        at = end
    return "\n".join(p.strip(": ") for p in [*out, text[at:]] if p.strip(": "))
