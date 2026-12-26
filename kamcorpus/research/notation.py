"""Notation profiles: an attested spelling -> a broad form in one comparable notation.

Every edition writes the same sounds differently. Clauson's teñri:, Tekin's täŋri, the Codex Cumanicus's tengri,
Hindoglu's French-style tchoban, Radloff's Cyrillic тäңри and a modern Turkish word all need one notation before a
sound-change path can be drawn or a change can be named. This module maps them to a *broad Turkological* notation:

  vowels      a ä e é ı i o ö u ü, long ā ē ī ō ū (loans, Clauson's ':')
  consonants  b p m f v w d t δ z s š ž č ǰ y g k ğ x h ŋ ñ n l r ʔ

Folded on purpose: q ~ k and γ ~ g (back and front allophones of one phoneme in Turkic), Arabic emphatics (ṣ ṭ ḍ ẓ ḥ)
to the plain sounds Turkish speakers made of them. Kept apart: ä/e/é, ı/i, x/h, ŋ/n, δ/d/y, and modern Turkish ğ
(it is a change, γ > ğ > length, not a spelling). ʿayn and hamza become ʔ.

The broad form is an interpretation, never the stored reading. Each result names the profile and the rules that
fired, and where a notation cannot tell two sounds apart (the Codex Cumanicus does not mark o/ö, u/ü) it says so.
These profiles are the inverse of the spelling tables in kamcorpus.research.variants.

  uv run python -m kamcorpus.research.notation FORM [FORM …] [--as PROFILE | --record RECORD_ID] [--json]
  uv run python -m kamcorpus.research.notation --list
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
import unicodedata

from kamcorpus import legacy_font

# (pattern, replacement, rule name); applied in order to the lower-cased NFC form
_COMMON_TAIL = [
    (r"[ʿʾ’‘ʼ]", "ʔ", "ʿayn/hamza -> ʔ"),
    (r"[ṣs̱ṡ]", "s", "emphatic/interdental s -> s"), (r"ṭ", "t", "ṭ -> t"), (r"ḍ", "d", "ḍ -> d"),
    (r"[ẓẕżẑ]", "z", "z-variants -> z"), (r"ḥ", "h", "ḥ -> h"),
]
PROFILES = {
    "turkish": {
        "label": "Modern Turkish orthography",
        "rules": [(r"c", "ǰ", "c -> ǰ"), (r"ç", "č", "ç -> č"), (r"ş", "š", "ş -> š"), (r"j", "ž", "j -> ž"),
                  (r"â", "ā", "â -> ā (length or palatal k/g/l)"), (r"î", "ī", "î -> ī"), (r"û", "ū", "û -> ū")],
        "caveats": ["ğ is kept as ğ: in modern Turkish it lengthens the vowel or is a glide"],
    },
    "ottoman_translit": {
        "label": "Scholarly transcription of Ottoman / Old Anatolian Turkish (TDK, theses, Tarama Sözlüğü)",
        "rules": [(r"ḳ", "k", "ḳ -> k"), (r"[ġğ]", "g", "ġ/ğ -> g (written gayın/kef)"), (r"ḫ", "x", "ḫ -> x"),
                  (r"ñ", "ŋ", "ñ -> ŋ (sağır nun)"), (r"ė", "é", "ė -> é (closed e)"), (r"c", "ǰ", "c -> ǰ"),
                  (r"ç", "č", "ç -> č"), (r"ş", "š", "ş -> š"), (r"j", "ž", "j -> ž"), (r"â", "ā", "â -> ā"),
                  (r"î", "ī", "î -> ī"), (r"û", "ū", "û -> ū"), (r"ô", "ō", "ô -> ō"), (r"[`']", "ʔ", "'/` -> ʔ")]
                 + _COMMON_TAIL,
        "caveats": ["vowels of the Arabic script are the editor's reading"],
    },
    "old_turkic": {
        "label": "Old Turkic / Old Uyghur / Karakhanid transcription (Tekin, Erdal, OTC, VATEC, DTS, Wilkens)",
        "rules": [(r"[ḏḎð]|d̠", "δ", "ḏ/ð -> δ"), (r"q", "k", "q -> k (back allophone)"), (r"[`']", "ʔ", "'/` -> ʔ"),
                  (r"[γɣğ]", "g", "γ -> g (back allophone)"), (r"ï", "ı", "ï -> ı"), (r"[χḫ]", "x", "χ -> x"),
                  (r"c", "ǰ", "c -> ǰ"), (r"ç", "č", "ç -> č"), (r"ş", "š", "ş -> š"), (r"ė", "é", "ė -> é")],
        "caveats": ["ñ is the palatal nasal here (Tekin/OTC); Clauson's ñ is ŋ: use --as clauson"],
    },
    "clauson": {
        "label": "Clauson, EDPT (ñ = ŋ, ':' = long vowel, ğ = γ)",
        "rules": [(r"([aeıiouöüä]):", lambda m: {"a": "ā", "e": "ē", "i": "ī", "ı": "ı̄", "o": "ō", "u": "ū",
                                                  "ö": "ȫ", "ü": "ǖ", "ä": "ǟ"}[m.group(1)], "V: -> long"),
                  (r"ñ", "ŋ", "ñ -> ŋ"), (r"[ḏð]|d̠", "δ", "ḏ -> δ"), (r"[ğγ]", "g", "ğ -> g"), (r"ḳ|q", "k", "ḳ -> k"),
                  (r"ç", "č", "ç -> č"), (r"ş", "š", "ş -> š"), (r"c", "ǰ", "c -> ǰ"), (r"ï", "ı", "ï -> ı")],
        "caveats": ["Clauson writes ä and e both as e; the front/back class is the word's"],
    },
    "cumanicus": {
        "label": "Codex Cumanicus and other Italian/German-scribe Latin spellings",
        "rules": [(r"sch|sc(?=[ei])", "š", "sch/sc -> š"), (r"cz|tz|ç|cç", "č", "cz/tz/ç -> č"),
                  (r"ch(?=[eiy])", "k", "ch before e/i -> k"), (r"ch", "x", "ch elsewhere -> x"),
                  (r"c(?=[eiy])", "č", "c before e/i -> č"), (r"qu|q|c|k", "k", "c/q/qu -> k"),
                  (r"gh(?=[eiy])", "g", "gh before e/i -> g"), (r"gh", "g", "gh -> g"),
                  (r"(?<![aeiouy])y(?![aeiou])", "ı", "y between consonants -> ı"),
                  (r"^[ij](?=[aeiou])", "y", "initial i/j + vowel -> y"), (r"(?<=[aeiou])j(?=[aeiou])", "y", "j -> y"),
                  (r"w", "v", "w -> v")],
        "caveats": ["o/ö and u/ü are not distinguished in the Latin spelling; read them from the word's class",
                    "s may stand for s or š, z for z or s; x is š or x (yaxsi = yaxšı)",
                    "c before a/o/u is k in the Italian part but can be č (cunchin = čünkin): check the word"],
    },
    "french": {
        "label": "French-style transcription (Hindoglu 1831/1838, other French grammars)",
        "rules": [(r"tch", "č", "tch -> č"), (r"dj", "ǰ", "dj -> ǰ"), (r"ch", "š", "ch -> š"), (r"kh", "x", "kh -> x"),
                  (r"gh", "g", "gh -> g"), (r"eu", "ö", "eu -> ö"), (r"ou", "u_", "ou -> u"),
                  (r"(?<!_)u(?!_)", "ü", "u -> ü"), (r"u_", "u", ""), (r"j", "ž", "j -> ž"), (r"[éèê]", "e", "é/è -> e"),
                  (r"ç", "s", "ç -> s")],
        "caveats": ["French 'i' covers ı and i"],
    },
    "redhouse": {
        "label": "Redhouse 1890 and other English-style transcriptions",
        "rules": [(r"sh", "š", "sh -> š"), (r"ch", "č", "ch -> č"), (r"zh", "ž", "zh -> ž"), (r"kh", "x", "kh -> x"),
                  (r"gh", "g", "gh -> g"), (r"j", "ǰ", "j -> ǰ"), (r"ñ", "ŋ", "ñ -> ŋ"), (r"[`']", "ʔ", "'/` -> ʔ"),
                  (r"[âá]", "ā", "â -> ā"), (r"[îí]", "ī", "î -> ī"), (r"[ûú]", "ū", "û -> ū")] + _COMMON_TAIL,
        "caveats": ["Redhouse's y and i, u and ü follow his own conventions: check the entry"],
    },
    "meninski": {
        "label": "Meninski 1680 (Latin with Polish/German letters)",
        "rules": [(r"dsch|dż|dz(?=[aeiou])", "ǰ", "dsch/dż -> ǰ"), (r"sch|sz", "š", "sch/sz -> š"), (r"cz|tsch", "č", "cz -> č"),
                  (r"ż", "ž", "ż -> ž"), (r"kh|ch", "x", "ch/kh -> x"), (r"gh", "g", "gh -> g"),
                  (r"j(?=[aeiouöüı])", "y", "j -> y"), (r"ů", "u", "ů -> u")] + _COMMON_TAIL,
        "caveats": ["Meninski's y often stands for ı; check against the Arabic-script spelling of the entry"],
    },
    "radloff": {
        "label": "Radloff's Cyrillic transcription (Versuch)",
        "map": {"а": "a", "ä": "ä", "ӓ": "ä", "б": "b", "в": "v", "г": "g", "ҕ": "g", "ғ": "g", "д": "d", "е": "e",
                "ё": "yo", "ж": "ž", "з": "z", "и": "i", "і": "i", "й": "y", "ј": "y", "к": "k", "қ": "k", "л": "l",
                "м": "m", "н": "n", "ң": "ŋ", "о": "o", "ӧ": "ö", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
                "ӱ": "ü", "ў": "w", "ф": "f", "х": "x", "һ": "h", "ц": "ts", "ч": "č", "ҷ": "ǰ", "џ": "ǰ", "ш": "š",
                "щ": "šč", "ъ": "", "ы": "ı", "ь": "", "э": "e", "ю": "yu", "я": "ya", "ѣ": "e", "ӹ": "ı"},
        "rules": [],
        "caveats": ["OCR of Radloff's extra letters is poor: check the scan before trusting ä/ӧ/ӱ/ң"],
    },
    "broad": {"label": "already broad (no change)", "rules": [], "caveats": []},
}

# which profile a record's forms are written in, by source (and work where needed)
SOURCE_PROFILE = {
    "otc": "old_turkic", "vatec": "old_turkic", "vatec_compiled": "old_turkic", "dts_2016": "old_turkic",
    "wilkens": "old_turkic", "bitig": "old_turkic", "runiform": "old_turkic", "runic_literature": "old_turkic",
    "manichaeism_db": "old_turkic", "turfan_tt": "old_turkic", "dlt_uyghur": "old_turkic", "ktb_kutadgu": "old_turkic",
    "arat_kb": "old_turkic", "boeschoten_emt": "old_turkic", "dlt_dankoff_kelly": "old_turkic",
    "dlt_auezova": "old_turkic", "savelyevturkic": "old_turkic",
    "clauson_edpt": "clauson", "edpt_index": "clauson",
    "oa_theses": "ottoman_translit", "ktb_ekitap": "ottoman_translit", "ktb_prose": "ottoman_translit",
    "tdk_ekitap": "ottoman_translit", "yeni_tarama": "ottoman_translit", "dlt_tdk_dizin": "ottoman_translit",
    "dlt_atalay": "ottoman_translit", "dlt_kabalci": "ottoman_translit", "ia_cleared": "ottoman_translit",
    "nis_cited": "ottoman_translit", "akis_ottoman": "ottoman_translit", "cetom": "ottoman_translit",
    "tietze_tettl": "ottoman_translit", "doerfer_tmen": "old_turkic", "kahane_tietze": "ottoman_translit", "tarama_sozlugu": "ottoman_translit",
    "gronbech_cc": "cumanicus", "radloff_versuch": "radloff",
    "kaikki": "turkish", "wiktionary_refs": "turkish", "ud_ottoman_turkish_boun": "ottoman_translit",
}
WORK_PROFILE = {"archiveorg:dictionnaireabr00hinduoft": "french", "wiktionary_refs:hindoglu_1838": "french",
                "archiveorg:redhouse-a-turkish-and-english-lexicon-1890": "redhouse",
                "wiktionary_refs:redhouse_1890": "redhouse"}
WORK_SUBSTR = [("meninski", "meninski"), ("hindoglu", "french"), ("redhouse", "redhouse"), ("codex", "cumanicus"),
               ("cuman", "cumanicus")]
_RUNIC = re.compile(r"[\U00010C00-\U00010C4F]")
TURKISH_CASE = {"turkish", "ottoman_translit"}
_ARABIC = re.compile(r"[؀-ۿ]")
_CYR = re.compile(r"[Ѐ-ӿ]")


def profile_for(source_id: str | None, work_id: str | None = None, script: str | None = None, form: str = "",
                language: str | None = None, title: str | None = None):
    if form and (_ARABIC.search(form) or _RUNIC.search(form)):
        return None
    if form and _CYR.search(form):
        return "radloff"
    w = (work_id or "")
    if w in WORK_PROFILE:
        return WORK_PROFILE[w]
    hay = f"{w} {title or ''}".lower()
    for k, p in WORK_SUBSTR:
        if k in hay:
            return p
    if script and "cuman" in script.lower():
        return "cumanicus"
    lang = (language or "").lower()
    if "ottoman" in lang or "anatolian" in lang:
        return "ottoman_translit"
    return SOURCE_PROFILE.get(source_id or "", "turkish")


def _lower(s, profile):
    if profile in TURKISH_CASE:
        s = s.replace("I", "ı").replace("İ", "i")
    return s.lower()


def broad(form: str, profile: str = "turkish"):
    """(broad form, rules applied, caveats). Returns (None, [], [why]) for Arabic script."""
    if not form:
        return None, [], ["empty form"]
    if _ARABIC.search(form) or _RUNIC.search(form):
        return None, [], ["Arabic or runic script: read the record's transcription instead, or give your own broad reading"]
    if profile not in PROFILES:
        return None, [], [f"unknown profile {profile!r}; see --list"]
    p = PROFILES[profile]
    s = _lower(unicodedata.normalize("NFC", form.strip()), profile)
    s = s.replace("ä", "ä")
    applied = []
    if "map" in p:
        out = "".join(p["map"].get(ch, ch) for ch in s)
        if out != s:
            applied.append("Cyrillic -> Latin")
        s = out
    for rx, rep, name in p["rules"]:
        t = re.sub(rx, rep, s)
        if t != s and name:
            applied.append(name)
        s = t
    s = s.replace("_", "")
    cav = list(p.get("caveats", []))
    if profile == "cumanicus" and re.search(r"c(?=[aou])", _lower(form, profile)):
        alt = re.sub(r"c(?=[aou])", "č", _lower(form, profile))
        alt2, _, _ = broad(alt, "cumanicus") if "c" not in re.sub(r"c(?=[eiyh]|z)", "", alt) else (None, [], [])
        if alt2 and alt2 != s:
            cav.insert(0, f"alternative reading with c = č: {alt2}")
    return s, applied, cav


def broad_for_record(form: str, record_id: str, con=None):
    if con is None:
        from kamcorpus import db
        con = db.connect_ro()             # base, with the workspace overlaid if one is set
    r = con.execute("SELECT r.source_id, r.work_id, r.script, r.extra, r.language, w.title FROM records r "
                    "LEFT JOIN works w ON w.work_id = r.work_id WHERE r.record_id = ?", (record_id,)).fetchone()
    if not r:
        return {"form": form, "error": f"no record {record_id}"}
    enc = legacy_font.is_encoded(r[3])
    f2 = legacy_font.decode(form, enc) if enc else form
    prof = profile_for(r[0], r[1], r[2], f2, r[4], r[5])
    if prof is None:
        return {"form": form, "record_id": record_id, "broad": None, "profile": None,
                "caveats": ["Arabic script: give your own broad reading"]}
    b, applied, cav = broad(f2, prof)
    return {"form": form, "decoded": f2 if enc else None, "record_id": record_id, "profile": prof, "broad": b,
            "rules": applied, "caveats": cav}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("forms", nargs="*")
    ap.add_argument("--as", dest="profile", choices=sorted(PROFILES))
    ap.add_argument("--record")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    if a.list:
        for k, p in PROFILES.items():
            print(f"{k:18} {p['label']}")
        return
    out = []
    for f in a.forms:
        if a.record:
            out.append(broad_for_record(f, a.record))
        else:
            prof = a.profile or ("radloff" if _CYR.search(f) else "turkish")
            b, applied, cav = broad(f, prof)
            out.append({"form": f, "profile": prof, "broad": b, "rules": applied, "caveats": cav})
    if a.json:
        print(json.dumps(out, ensure_ascii=False, indent=1))
        return
    for o in out:
        print(f"{o['form']}  ->  {o.get('broad')}   [{o.get('profile')}; {', '.join(o.get('rules') or []) or 'no change'}]")
        for c in o.get("caveats") or []:
            print(f"    note: {c}")


if __name__ == "__main__":
    sys.exit(main())
