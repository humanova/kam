"""Sources that public text may not cite: Kam's pages rest on Kam's own corpus.

The names are a private list, one per line, in corpus/curation/blocked_sources.txt (or the file KAM_BLOCKED_SOURCES names).
Without the file nothing is blocked."""
from __future__ import annotations

import functools
import json
import os
import re
from pathlib import Path
from typing import Any

from kamplatform import config
from kamplatform import overlay

_LETTERS = {"i": "iıİIîÎ", "s": "sşSŞ", "g": "gğGĞ", "c": "cçCÇ", "o": "oöOÖôÔ", "u": "uüUÜûÛ", "a": "aâAÂ"}


def _path() -> Path:
    env = os.environ.get("KAM_BLOCKED_SOURCES")
    return Path(env).expanduser() if env else config.project_root() / "corpus" / "curation" / "blocked_sources.txt"


def _names() -> tuple[str, ...]:
    p = _path()
    try:
        return _read(p, p.stat().st_mtime_ns)
    except OSError:
        return ()


@functools.lru_cache(maxsize=4)
def _read(path: Path, _stamp: int) -> tuple[str, ...]:
    lines = (ln.split("#")[0].strip() for ln in path.read_text(encoding="utf-8").splitlines())
    return tuple(sorted({overlay.fold_turkic(ln) for ln in lines if ln}))


@functools.lru_cache(maxsize=4)
def _pattern(names: tuple[str, ...]) -> re.Pattern[str]:
    """The names as they are written: with or without diacritics, in capitals, or with a hyphen inside."""
    def spelled(name: str) -> str:
        return "[-\u00ad]?".join(f"[{_LETTERS.get(ch, ch + ch.upper())}]" if ch.isalpha() else re.escape(ch) for ch in name)
    return re.compile("|".join(spelled(n) for n in names))


def named_in(*values: Any) -> bool:
    """Whether any text in `values` (strings, or nested dicts and lists of them) names a blocked source, in any spelling."""
    names = _names()
    return bool(names) and _named_in(names, values)


def _named_in(names: tuple[str, ...], values: Any) -> bool:
    for v in values:
        if isinstance(v, str):
            folded = overlay.fold_turkic(v)
            if any(n in folded for n in names):
                return True
        elif isinstance(v, dict):
            if _named_in(names, v.values()):
                return True
        elif isinstance(v, (list, tuple)) and _named_in(names, v):
            return True
    return False


def without_names(text: str) -> str:
    """A label without a blocked name in front: "NAME-cited dictionaries" is "dictionaries"."""
    names = _names()
    return re.sub(rf"(?:{_pattern(names).pattern})(?:-\w+)?\s*", "", text) if names else text


def drop_remarks(text: str | None) -> str | None:
    """A note without the sentences that only report what a blocked source says; text stored as JSON is read as JSON."""
    names = _names()
    if not text or not names:
        return text
    if text[:1] in "{[":
        try:
            stored = json.loads(text)
        except ValueError:
            pass
        else:
            cleaned = clean(stored)
            return text if cleaned == stored else json.dumps(cleaned, ensure_ascii=False)
    if not _pattern(names).search(text):
        return text
    kept = [s for s in re.split(r"(?<=[.;!?])\s+", text) if not _pattern(names).search(s)]
    return " ".join(kept)


def public_provenance(prov: Any) -> Any:
    """A finding's stored provenance as public answers show it: the date note without such remarks, quotes untouched."""
    if isinstance(prov, dict) and prov.get("date_text"):
        return {**prov, "date_text": drop_remarks(prov["date_text"])}
    return prov


def clean(value: Any) -> Any:
    """`drop_remarks` for every text inside nested dicts and lists."""
    if isinstance(value, str):
        return drop_remarks(value)
    if isinstance(value, list):
        return [clean(v) for v in value]
    if isinstance(value, dict):
        return {k: clean(v) for k, v in value.items()}
    return value
