"""The text of an example line as a reader should see it: without what the edition printed around it, and only if it was read.

Used for word pages. The stored reading itself stays as it is; search and agents see all of it."""
from __future__ import annotations

import re
from typing import Callable

from kamplatform import dictionary_page

MIN_LEGIBLE = 0.62
_POOR_SCANS = {"oa_theses:muntahab_sifa_onler1981": 0.78}      # a faint typescript: whole pages of it are half misread
_LATER = {"old_anatolian", "ottoman", "republican"}      # the older texts have too many words found nowhere else
_LISTS = "kadi_sicilleri:"          # estates list their goods with a price after each
_WITH_NOTES = "arat_kb:"            # each page has the verses and, below them, the readings of the manuscripts
_NOTES = re.compile(r"\]|\|\||\[?\b[ABC]\d{1,2}\b.*\b[ABC]\d{1,2}\b|noktasız|\bbu beyit\b|\bsatır alt|\byazılmış\b|çizgisi")
_FOLIO = re.compile(r"[ \t]*(?<![\w(])(?:\d{1,3}[ \t]*)?\((?:\d{1,3}|\d{1,3}[ab](?:[/-]\d{1,2})?)\)(?=[\s.,;:]|\Z)")
_ALONE = re.compile(r"(?m)^[ \t]*\d{1,3}[ \t]*\n")
_VERSE = re.compile(r"(?m)^[ \t]*\d{1,4}\.?[ \t]+(?=[^\W\d])")
_NUMBER = re.compile(r"(?:(?<=\s)|\A)(\d{1,3})(?=\s+[^\W\d])")
_PAGE_REFERENCE = re.compile(r"\b\d{1,4}\b")
_OTHER_SCRIPT = re.compile(r"[\u0370-\u06ff]")


def _numbered_lines(text: str) -> str:
    """Take out the numbers of printed lines that ended up inside the text: 3, 4, 5 ... in their order."""
    found = list(_NUMBER.finditer(text))
    drop: set[int] = set()
    run = [0] if found else []
    for i in range(1, len(found) + 1):
        if i < len(found) and int(found[i].group(1)) == int(found[i - 1].group(1)) + 1:
            run.append(i)
            continue
        if len(run) >= 3:
            drop.update(run)
        run = [i]
    out, pos = [], 0
    for i in sorted(drop):
        out.append(text[pos:found[i].start()])
        pos = found[i].end() + 1
    return "".join(out) + text[pos:]


def clean(text: str, work_id: str) -> str:
    """The text without page, line and verse numbers and without the notes under it."""
    if work_id.startswith(_WITH_NOTES):
        lines = text.split("\n")
        below = next((i for i, ln in enumerate(lines) if _NOTES.search(ln)), len(lines))
        return _VERSE.sub("", "\n".join(lines[:below])).strip()
    return _numbered_lines(_ALONE.sub("", _FOLIO.sub("", text))).strip()


def unusable(text: str, work_id: str, period: str, known: Callable[[str], bool]) -> str | None:
    """Why a line nobody has reviewed should not be shown as an example, or None."""
    words = text.split()
    if work_id.startswith(_WITH_NOTES) and _NOTES.search(text):
        return "notes"
    numbers = _PAGE_REFERENCE.findall(text)
    if not work_id.startswith(_LISTS) and len(numbers) >= 4 and len(numbers) > 0.25 * len(words):
        return "index"
    if period in _LATER and not _OTHER_SCRIPT.search(text) and len(words) >= 10:
        if dictionary_page.legible_share(text, known) < _POOR_SCANS.get(work_id, MIN_LEGIBLE) or len(re.findall(r"[|~^_=<>{}\\£©®™§¢¥•■]", text)) >= 3:
            return "misread"
    return None
