"""The text of one line as a reader sees it: each part under its own name, without the marks of the database it came from.

Dictionaries store their meanings as JSON, some with one meaning in several languages, and some records carry wiki markup or
the running header of a scanned book in its font's own codes. The record itself keeps all that; this is only for display.
"""
from __future__ import annotations

import json
import re
from typing import Any

# What can be read comes first, the original script after it
ORDER = ("headword", "transcription", "original_script", "transliteration", "body", "translation", "gloss", "etymology")

LANGUAGES = {
    "ar": "Arabic", "de": "German", "en": "English", "fr": "French", "hu": "Hungarian", "kk": "Kazakh", "la": "Latin",
    "ru": "Russian", "tr": "Turkish", "zh": "Chinese",
}
_BY_LANGUAGE = {**LANGUAGES, "en_wiktionary": "English"}
_TEXT_KEYS = ("meaning", "source_word", "concept", "text")

# "İSTANBUL KADI SİCİLLERİ" as the header font of one register volume left it
_HEADER = re.compile(r"\s?".join(map(re.escape, "ñ67$1%8/\x03.$',\x036ñ&ñ//(5ñ")) + r"\s*")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_TEMPLATE = re.compile(r"\{\{([^{}]*)\}\}")
_BARE_MARK = re.compile(r"^[ \t]*[#*:]+[ \t]*$\n?", re.M)
_LINK = re.compile(r"\[\[(?:[^\[\]|]*\|)?([^\[\]|]*)\]\]")
_PIECE = re.compile(r'(?:"(\w+)"\s*:\s*)?"((?:[^"\\]|\\.)*)(?:"|$)')
_SUPERSCRIPT = str.maketrans("0123456789", "⁰¹²³⁴⁵⁶⁷⁸⁹")


def _template(m: re.Match[str]) -> str:
    """The words a Wiktionary template prints: {{ng|a suffix}} = a suffix, {{alternative form of|tr|-ki}} = alternative
    form of -ki, {{m|fa|xar}} = xar. Labels and references print none."""
    name, *rest = (x.strip() for x in m.group(1).split("|"))
    words = [x for x in rest if "=" not in x]
    if name.endswith(" of") and len(words) > 1:
        return f"{name} {words[1]}"
    if name in ("ng", "n-g", "non-gloss", "gloss", "gl", "q", "qualifier") and words:
        return words[0]
    if name in ("l", "m", "link", "mention") and len(words) > 1:
        return words[1]
    return ""


def _no_wiki(text: str) -> str:
    if "{{" in text or "[[" in text:
        text = _LINK.sub(r"\1", text)
        while (less := _TEMPLATE.sub(_template, text)) != text:
            text = less
        text = _BARE_MARK.sub("", text.replace("'''", "").replace("''", ""))
    return text


def _tidy(text: str) -> str:
    text = _CONTROL.sub(" ", _no_wiki(_HEADER.sub("", text)))
    return re.sub(r"[ \t]+", " ", text).strip()


def _meaning(value: Any) -> str:
    text = re.sub(r"\^(\d+)", lambda m: m.group(1).translate(_SUPERSCRIPT), _tidy(str(value)).replace("\u200f", ""))
    return "" if re.fullmatch(r"[\W_]*", text) else text.rstrip(" ,;")


def _add(out: dict[str | None, list[str]], language: str | None, value: Any) -> None:
    for x in value if isinstance(value, list) else [value]:
        text = _meaning(x) if isinstance(x, (str, int)) else ""
        have = out.setdefault(language, [])
        if text and text.rstrip(".").lower() not in {h.rstrip(".").lower() for h in have}:
            have.append(text)


def _collect(value: Any, out: dict[str | None, list[str]]) -> None:
    if isinstance(value, list):
        for x in value:
            _collect(x, out)
    elif isinstance(value, dict):
        named = next((k for k in _TEXT_KEYS if value.get(k)), None)
        if named:
            whole = " ".join(str(value[k]).strip() for k in ("prefix", named, "postfix") if value.get(k))
            _add(out, value.get("lang") or None, f"{whole} ({value['notes']})" if value.get("notes") else whole)
            return
        for k, x in value.items():
            if k in _BY_LANGUAGE:
                _add(out, _BY_LANGUAGE[k], x)
    elif value is not None:
        _add(out, None, value)


def meanings(text: str) -> list[tuple[str | None, str]]:
    """[(language or None, its meanings)] of a stored meaning. Plain text comes back as it is."""
    if not re.match(r'\s*(?:\[\s*[\["{\]]|\{\s*")', text):
        return [(None, _tidy(text))] if text.strip() else []
    out: dict[str | None, list[str]] = {}
    try:
        _collect(json.loads(text), out)
    except ValueError:                          # cut short, as records of restricted books are
        for key, value in _PIECE.findall(text):
            if not key or key in _TEXT_KEYS or key in _BY_LANGUAGE:
                _add(out, _BY_LANGUAGE.get(key), value.replace('\\"', '"'))
    return [(language, "; ".join(found)) for language, found in out.items() if found]


def parts(record: dict[str, Any]) -> list[dict[str, Any]]:
    """[{field, text, language?, by?}] of a record as the API gives it, in reading order, no text twice."""
    fields = {**(record.get("fields") or {}), **(record.get("decoded_fields") or {})}
    if (record.get("signs") or {}).get("state") == "unreadable":
        fields.pop("original_script", None)
    out: list[dict[str, Any]] = []
    seen: set[str] = set()

    def put(field: str, text: str, language: str | None = None, **more: Any) -> None:
        if text and text not in seen:
            seen.add(text)
            out.append({"field": field, "text": text, **({"language": language} if language else {}), **more})

    for field in ORDER:
        text = fields.get(field)
        if not isinstance(text, str) or not text.strip():
            continue
        if field in ("gloss", "etymology"):
            for language, found in meanings(text):
                put(field, found, language)
        elif field == "translation":
            code = record.get("translation_lang") or ""
            site = re.search(r"\(([\w-]+(?:\.[\w-]+)*\.[a-z]{2,})\)", record.get("edition") or "")
            put(field, _tidy(text), LANGUAGES.get(code), **({"by": site.group(1)} if site else {}))
        else:
            put(field, _tidy(text))
    return out
