"""The page of an Old Turkic inscription on belgu.org, where its photographs, readings and literature are kept together."""
from __future__ import annotations

import functools
import json
import re

from kamplatform import config

_BITIG = re.compile(r"bitig:oid(\d+)")
_CATALOGUE = re.compile(r"turkicacademy:katalog:.*:TB-(\w+)")


@functools.lru_cache(maxsize=1)
def _pages() -> dict:
    try:
        return json.loads((config.project_root() / "corpus" / "curation" / "inscription_pages.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def name(work_id: str | None) -> str | None:
    """The inscription's name in that list: the same for every edition of it."""
    for pattern, key in ((_BITIG, "oid"), (_CATALOGUE, "tb")):
        if m := pattern.fullmatch(work_id or ""):
            return _pages().get(key, {}).get(m[1])
    return None


def page(work_id: str | None, lang: str = "tr") -> str | None:
    """Address of the inscription's page in the reader's language; None for any other work."""
    slug = name(work_id)
    return f"{_pages()['base']}/{'en' if lang == 'en' else 'tr'}/f/{slug}/" if slug else None
