"""The road of a word, drawn from the steps its reviewed finding gives: `Arabic qahwa 'coffee' > Ottoman kahve > kahve`.

Each step becomes a language and a form. Nothing is guessed: a chain with a doubtful step, a step without a readable form
or a language that has no name in Turkish is not drawn at all, and the text of the finding stands alone.
"""

from __future__ import annotations

import functools
import json
import re
import unicodedata
from pathlib import Path
from typing import Any

from kamplatform import share

MOST = 6        # more steps than this do not fit on one line and are left to the text

_DOUBT = re.compile(r"\?|\b(?:uncertain|unclear|unknown|disputed|perhaps|probabl[ey]|possibl[ey]|maybe|unattested|open|or else|either|hypothe\w+)\b", re.I)
_UNSURE = re.compile(r"^(?:[\w -]+, )?(?:uncertain|unclear|unknown|disputed)\s*$", re.I)       # not "Turkic; earlier origin disputed"
_GLOSS = re.compile(r"\([^()]*(?:\([^()]*\)[^()]*)*\)|\[[^\]]*\]|“[^”]*”|‘(?:[^’]|’(?=\w))*’|\"[^\"]*\"|(?<![\w’'])'(?:[^']|'(?=\w))*'(?!\w)")
_QUOTED = re.compile(r"“[^”]*”|‘(?:[^’]|’(?=\w))*’|\"[^\"]*\"|(?<![\w’'])'(?:[^']|'(?=\w))*'(?!\w)")
# languages a step may name together: "Old Anatolian and Ottoman Turkish"
_TOGETHER = {
    "medieval latin": ("Orta Çağ Latincesi", "Medieval Latin"), "old high german": ("Eski Yüksek Almanca", "Old High German"), "old uyghur": ("Eski Uygurca", "Old Uyghur"),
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
    "oghuz": ("Oğuzca", "Oghuz"), "old oghuz": ("Eski Oğuzca", "Old Oghuz"), "early middle turkic": ("Erken Orta Türkçe", "Early Middle Turkic"),
    "eastern turkic": ("Doğu Türkçesi", "Eastern Turkic"), "turkish dialect": ("Türkçe (ağız)", "Turkish dialect"),
    "anatolian dialect": ("Anadolu ağzı", "Anatolian dialect"), "swedish": ("İsveççe", "Swedish"), "danish": ("Danca", "Danish"),
    "norwegian": ("Norveççe", "Norwegian"), "judeo-spanish": ("Yahudi İspanyolcası", "Judeo-Spanish"), "serbo-croatian": ("Sırp-Hırvatça", "Serbo-Croatian"),
    "serbian": ("Sırpça", "Serbian"), "croatian": ("Hırvatça", "Croatian"), "albanian": ("Arnavutça", "Albanian"), "polish": ("Lehçe", "Polish"),
    "ukrainian": ("Ukraynaca", "Ukrainian"), "romanian": ("Rumence", "Romanian"), "arabic root": ("Arapça kök", "Arabic root"),
    "early ottoman": ("Osmanlı Türkçesi", "Ottoman Turkish"), "ottoman": ("Osmanlı Türkçesi", "Ottoman Turkish"),
    "ottoman turkish": ("Osmanlı Türkçesi", "Ottoman Turkish"), "anatolian turkish": ("Anadolu Türkçesi", "Anatolian Turkish"),
    "turkic": ("Türkçe", "Turkic"), "turkish": ("Türkçe", "Turkish"), "modern turkish": ("Türkçe", "Turkish"), "native turkic": ("Türkçe", "Turkic"),
}
_HOME = {"Türkçe", "Osmanlı Türkçesi", "Osmanlı ve Türkiye Türkçesi", "Türkiye Türkçesi"}
_TURKISH = re.compile(r"Türkçe|Osmanlı|Karahanlı|Kıpçak|Uygur|Oğuz")
_REFORM = re.compile(r"\b19[2-9]\d\b")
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


@functools.lru_cache(maxsize=1)
def _written_out() -> dict[str, list[str]]:
    """Findings that give their steps in running prose, or only in other fields: the same steps, one language and one form each."""
    return json.loads(Path(__file__).with_name("roads.json").read_text(encoding="utf-8"))


def _plain(step: str) -> tuple[str, str, str]:
    """"Arabic šamʿ + Persian -dān" -> ("Arapça / Farsça", "Arabic / Persian", "šamʿ + -dān")"""
    names: list[tuple[str, str]] = []
    forms = []
    for part in step.split(" + "):
        lang, form = _language(part)
        if lang and lang not in names:
            names.append(lang)
        forms.append(form.strip().replace(":", ""))      # Clauson writes a long vowel a:, the text of the finding keeps it
    return " / ".join(n[0] for n in names), " / ".join(n[1] for n in names), " + ".join(forms)


def steps(assertion: dict[str, Any], lemma: str, claim_id: str = "") -> list[tuple[str, str, str]]:
    """[(language in Turkish, language in English, form)], the headword last; empty when the road cannot be drawn faithfully."""
    return read(assertion, lemma, claim_id)[0]


def read(assertion: dict[str, Any], lemma: str, claim_id: str = "") -> tuple[list[tuple[str, str, str]], str]:
    """(the steps, why there are none). The reason is empty too where none are expected: no chain given, or several views."""
    raw = assertion.get("borrowing_chain")
    if assertion.get("hypothesis_status") not in (None, "", "preferred"):
        return [], ""
    if claim_id in _written_out():
        return _close([_plain(s) for s in _written_out()[claim_id]], lemma), ""
    if not raw:
        return [], ""
    if _UNSURE.search(str(assertion.get("origin_language") or "")):
        return [], "origin_language calls the origin uncertain, so hypothesis_status should be 'competing' or 'open'"
    text = " > ".join(map(str, raw)) if isinstance(raw, list) else str(raw)
    text = re.sub(r"(?:^|(?<=[>→]))\s*\([^()>→]*(?:\([^()]*\)[^()>→]*)*\)\s*(?:>|→)", " ", text)       # a side road in brackets: "> (also Persian uṣūl) >"
    if _DOUBT.search(_QUOTED.sub(" ", text)) or "<" in text:       # 'to open' is a meaning, "(open)" a doubt
        return [], "a step is marked as doubtful"
    text = re.sub(r"[\u0590-\u08ff][\u0590-\u08ff\s/]*\s*\(([^\s()‘',;]+)", r"\1 (", text)                      # قوّت (quwwat 'power') -> quwwat ('power')
    text = re.sub(r"\+ (?:the |a )?(?:\w+ )?(?:suffix|noun ending|ending) (?=-)", "+ ", text)
    out: list[tuple[str, str, str]] = []
    whole = re.split(r"\s*(?:>|→|⇒)\s*", _GLOSS.sub(lambda m: " " + "\ue000" * (m.group(0)[0] in "'‘“\"") + "\ue001" * bool(_REFORM.search(m.group(0))), text))
    for part in whole:
        glossed, reform = "\ue000" in part, "\ue001" in part
        part = re.sub(r"\s+", " ", re.sub("[\ue000\ue001]", " ", part)).strip(" .;,:")
        part = re.sub(r"^(?:spoken|everyday) (?=\w)", "", part)
        if not part and glossed and out:        # a new meaning of the same form, not a new step
            continue
        if not part:
            return [], "a step is empty"
        lang, rest = _language(re.sub(r"^(?:late|later|early|modern) (?=[A-Z])", "", part))
        if lang and glossed and out and not rest.strip(" .;,:"):
            continue
        form = re.split(r"[,;:/~=]| or ", rest.strip(" .;,:"))[0].strip(" .;,:'’‘\"“”")
        if re.search(r"[A-Za-zÀ-ʯḀ-ỿ]", form):         # Arabic letters beside their transcription
            form = re.sub(r"[\u0590-\u08ff]+\s*", "", form).strip()
        bare = re.sub(r"(?<!\w)-\w+|\w+-(?!\w)", "", form)        # a suffix, or a stem: "as-" is no English word
        if (not form or len(form) > 28 or len(form.split()) > (5 if "+" in form else 3) or re.search(r"(?:^|\s)-(?:\s|$)", form) or re.search(r"\d", form)
                or _key(form) != _key(lemma) and _WORDS.search(bare)):
            return [], f"step '{part}' must be one language and one form"
        if re.match(r"(?:.*\s)?[A-Z][a-z]+\b", form) and not lemma[:1].isupper() and (not lang or len(form.split()) > 1):       # a language this table does not know
            return [], f"step '{part}': its language is not known here"
        tr, en = lang or (("Türkçe", "Turkish") if reform else out[-1][:2] if out else ("", ""))        # a coinage of the 1930s is no Old Turkic
        if not tr:
            if "+" not in form or not str(assertion.get("origin_language") or "").startswith("Turk"):
                return [], f"step '{part}' does not begin with a language"
            tr, en = "Türkçe", "Turkish"
        if out and re.match(r"Arap|Klasik Arap|Farsça|Orta Farsça", tr) and any(re.search(r"^Türkçe|Osmanlı|Anadolu|Türkiye", x[0]) for x in out):
            return [], "Arabic or Persian stands after Turkish: two roads that met, not one"        # Old Turkic > Persian > Turkish is one
        if out and out[-1] == (tr, en, form):
            continue
        out.append((tr, en, form))
    done = _close(out, lemma)
    return done, "" if done else f"between 2 and {MOST} steps can be drawn, the word itself included"


def _close(out: list[tuple[str, str, str]], lemma: str) -> list[tuple[str, str, str]]:
    """The steps with the headword as the last one."""
    same = {_key(lemma), re.sub(r"m[ae]k$", "", _key(lemma)) if re.search(r"m[ae]k$", lemma) and out and out[-1][2].endswith("-") else _key(lemma)}
    while out and "+" not in out[-1][2] and (len(out) > 1 or out[-1][2][:1].isupper() == lemma[:1].isupper()) and _key(out[-1][2]) in same and (out[-1][0] in _HOME or len(out) > 1 and out[-1][2] == lemma and _TURKISH.search(out[-1][0])):
        out.pop()           # the same form in a younger stage says nothing new; the oldest stage stays: Old Turkic yıl > yıl
    out.append(("Türkçe", "Turkish", lemma))
    return out if 2 <= len(out) <= MOST else []
