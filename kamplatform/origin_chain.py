"""The road of a word, drawn from the steps its reviewed finding gives: `Arabic qahwa 'coffee' > Ottoman kahve > kahve`.

Each step becomes a language and a form. Nothing is guessed: a chain with a doubtful step, a step without a readable form
or a language that has no name in Turkish is not drawn at all, and the text of the finding stands alone.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

from kamplatform import share

MOST = 6        # more steps than this do not fit on one line and are left to the text

_DOUBT = re.compile(r"\?|\b(?:uncertain|unclear|unknown|disputed|perhaps|probabl[ey]|possibl[ey]|maybe|unattested|open|or else|either|hypothe\w+)\b", re.I)
_GLOSS = re.compile(r"\([^()]*(?:\([^()]*\)[^()]*)*\)|\[[^\]]*\]|“[^”]*”|‘(?:[^’]|’(?=\w))*’|\"[^\"]*\"|(?<![\w’'])'(?:[^']|'(?=\w))*'(?!\w)")
# languages a step may name together: "Old Anatolian and Ottoman Turkish"
_TOGETHER = {
    "old anatolian and ottoman turkish": ("Eski Anadolu ve Osmanlı Türkçesi", "Old Anatolian and Ottoman Turkish"),
    "old anatolian / ottoman turkish": ("Eski Anadolu ve Osmanlı Türkçesi", "Old Anatolian and Ottoman Turkish"),
    "ottoman and modern turkish": ("Osmanlı ve Türkiye Türkçesi", "Ottoman and Modern Turkish"),
    "khwarezmian and old anatolian turkish": ("Harezm ve Eski Anadolu Türkçesi", "Khwarezm and Old Anatolian Turkish"),
    "khwarezm turkic and old anatolian turkish": ("Harezm ve Eski Anadolu Türkçesi", "Khwarezm and Old Anatolian Turkish"),
    "khwarezmian, kipchak and old anatolian turkish": ("Harezm, Kıpçak ve Eski Anadolu Türkçesi", "Khwarezm, Kipchak and Old Anatolian Turkish"),
    "khwarezmian and ottoman turkish": ("Harezm ve Osmanlı Türkçesi", "Khwarezm and Ottoman Turkish"),
    "old turkic and karakhanid": ("Eski Türkçe ve Karahanlıca", "Old Turkic and Karakhanid"),
    "turkic and ottoman": ("Türkçe", "Turkic"),
    "kipchak and old anatolian turkish": ("Kıpçakça ve Eski Anadolu Türkçesi", "Kipchak and Old Anatolian Turkish"),
    "byzantine & medieval greek": ("Bizans ve Orta Çağ Yunancası", "Byzantine and Medieval Greek"), "later greek": ("Yunanca", "Greek"),
    "oghuz": ("Oğuzca", "Oghuz"), "arabic root": ("Arapça kök", "Arabic root"),
    "early ottoman": ("Osmanlı Türkçesi", "Ottoman Turkish"), "ottoman": ("Osmanlı Türkçesi", "Ottoman Turkish"),
    "ottoman turkish": ("Osmanlı Türkçesi", "Ottoman Turkish"), "anatolian turkish": ("Anadolu Türkçesi", "Anatolian Turkish"),
    "turkic": ("Türkçe", "Turkic"), "turkish": ("Türkçe", "Turkish"), "modern turkish": ("Türkçe", "Turkish"), "native turkic": ("Türkçe", "Turkic"),
}
_HOME = {"Türkçe", "Osmanlı Türkçesi", "Osmanlı ve Türkiye Türkçesi", "Türkiye Türkçesi"}
_WORDS = re.compile(r"\b(?:the|and|or|of|in|on|an|by|to|from|through|with|via|also|as|root|verb|noun|suffix|plural|form|forms|word|borrowed|loan|loanword|derived|compound|native|earlier|later|modern|"
                    r"spelled|participle|formed|stem|base|literary|dialect\w*|century|cf|see|not|feminine|masculine|beside|late|syllable|short|long|new|old|with|between|after|before|added|reform\w*|coin\w*|name|town|letters?|use[ds]?|other|both|general|phrase|compounds?|adjective|participle|diminutive|vernacular|became|replaced|same|sense|meaning|its|is|was)\b", re.I)


def _languages() -> dict[str, str]:
    path = share.config.static_dir() / "kam-data.js"
    return share._lang_map(str(path), path.stat().st_mtime if path.exists() else 0.0)


def _language(step: str) -> tuple[tuple[str, str] | None, str]:
    """((Turkish, English) name at the start of a step, the rest of it)."""
    names, low = _languages(), step.lower()
    best = max((n for n in (*_TOGETHER, *names) if low.startswith(n) and not low[len(n):len(n) + 1].isalpha()), key=len, default="")
    if not best:
        return None, step
    rest = step[len(best):]
    label = _TOGETHER.get(best) or (names[best], step[:len(best)])
    if more := re.match(r"\s*(?:/|and|&)\s*", rest):       # "Venetian / Italian galeone": the first language stands for the pair
        second, after = _language(rest[more.end():])
        if second:
            return (label if label[0] == second[0] else (f"{label[0]} / {second[0]}", f"{label[1]} / {second[1]}")), after
    return label, rest


def _key(s: str) -> str:
    s = "".join(c for c in unicodedata.normalize("NFD", s.replace("İ", "i").replace("I", "ı").lower()) if not unicodedata.combining(c))
    return re.sub(r"[^\w]", "", s).replace("ı", "i")


def steps(assertion: dict[str, Any], lemma: str) -> list[tuple[str, str, str]]:
    """[(language in Turkish, language in English, form)], the headword last; empty when the road cannot be drawn faithfully."""
    raw = assertion.get("borrowing_chain")
    if assertion.get("hypothesis_status") not in (None, "", "preferred") or not raw:
        return []
    text = " > ".join(map(str, raw)) if isinstance(raw, list) else str(raw)
    text = re.sub(r"(?:^|(?<=[>→]))\s*\([^()>→]*(?:\([^()]*\)[^()>→]*)*\)\s*(?:>|→)", " ", text)       # a side road in brackets: "> (also Persian uṣūl) >"
    if _DOUBT.search(text) or "<" in text:
        return []
    text = re.sub(r"[\u0590-\u08ff][\u0590-\u08ff\s/]*\s*\(([^\s()‘',;]+)", r"\1 (", text)                      # قوّت (quwwat 'power') -> quwwat ('power')
    text = re.sub(r"\+ (?:the |a )?(?:\w+ )?(?:suffix|noun ending|ending) (?=-)", "+ ", text)
    out: list[tuple[str, str, str]] = []
    whole = re.split(r"\s*(?:>|→|⇒)\s*", _GLOSS.sub(lambda m: " " + "\ue000" * (m.group(0)[0] in "'‘“\""), text))
    for part in whole:
        glossed = "\ue000" in part
        part = re.sub(r"\s+", " ", part.replace("\ue000", " ")).strip(" .;,:")
        if not part and glossed and out:        # a new meaning of the same form, not a new step
            continue
        if not part:
            return []
        lang, rest = _language(re.sub(r"^(?:late|later|early|modern) (?=[A-Z])", "", part))
        if lang and glossed and out and not rest.strip(" .;,:"):
            continue
        form = re.split(r"[,;:/~=]| or ", rest.strip(" .;,:"))[0].strip(" .;,:'’‘\"“”")
        if re.search(r"[A-Za-zÀ-ʯḀ-ỿ]", form):         # Arabic letters beside their transcription
            form = re.sub(r"[\u0590-\u08ff]+\s*", "", form).strip()
        if not form or len(form) > 28 or len(form.split()) > (5 if "+" in form else 3) or _WORDS.search(form) or re.search(r"(?:^|\s)-(?:\s|$)", form) or re.search(r"\d", form):
            return []
        if re.match(r"(?:.*\s)?[A-Z][a-z]+\b", form) and not lemma[:1].isupper():       # a language this table does not know
            return []
        tr, en = lang or (out[-1][:2] if out else ("", ""))
        if not tr:
            if "+" not in form or not str(assertion.get("origin_language") or "").startswith("Turk"):
                return []
            tr, en = "Türkçe", "Turkish"
        if out and re.match(r"Arap|Klasik Arap|Farsça|Orta Farsça", tr) and any(re.search(r"Türkçe|Osmanlı|Karahanlı|Kıpçak|Uygur", x[0]) for x in out):
            return []       # not one road but two that met
        if out and out[-1] == (tr, en, form):
            continue
        out.append((tr, en, form))
    while out and (_key(out[-1][2]) == _key(lemma) and (out[-1][0] in _HOME or not out[-1][0] or out[-1][2] == lemma)):
        out.pop()
    out.append(("Türkçe", "Turkish", lemma))
    return out if 2 <= len(out) <= MOST else []
