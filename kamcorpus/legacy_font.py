"""Decode the legacy transcription font used by many Turkish editions (Kültür Bakanlığı e-books, theses).

Several editions type the scholarly transcription in an 8-bit font in which Latin-1 letters stand for
transcription letters: 'òayÀl' = ḫayāl, 'úorúmay' = ḳorḳmay, 'oàlı' = oġlı, 'saÆa' = saŋa, 'sulùÀn' = sulṭān.
The modules store the text as given (readings are never corrected) and set extra.font_encoded = true.
This module gives the decoded reading for *derived* uses only: the search index and form matching. The table
was derived from the corpus itself (2026-11-27): for each character, its most frequent words
(e.g. ù: luùf, sulùÀn, ùabìb = luṭf, sulṭān, ṭabīb; ô: naôar, NiôÀmì, ôulm = naẓar, Niẓāmī, ẓulm;
õ: õikr, keõÀ = ẕikr, keẕā; ê/ø: ÚÀêì, êarb, rÀøì = ḳāżī, żarb, rāżī; å: miåÀl, Neår = mis̱āl, nes̱r;
ï: dïst, òïş = dōst, ḫōş; ß: YßSUF = YŪSUF; ˇ/˘: òˇÀb = ḫᵛāb).
Apply only to records with extra.font_encoded (plain text may contain real à, ú, ô).
"""
from __future__ import annotations

import json
import re

MAP = {
    "À": "ā", "Á": "Ā", "à": "ġ", "á": "ġ",
    "ú": "ḳ", "Ú": "Ḳ", "ò": "ḫ", "Ò": "Ḫ", "ó": "ḥ", "Ó": "Ḥ",
    "ã": "ṣ", "Ã": "Ṣ", "ù": "ṭ", "Ù": "Ṭ", "ô": "ẓ", "Ô": "Ẓ", "ë": "ẓ",
    "õ": "ẕ", "Õ": "Ẕ", "ê": "ż", "Ê": "Ż", "ø": "ż", "Ø": "Ż", "å": "s̱", "Å": "S̱",
    "è": "ʿ", "È": "ʿ", "é": "ʾ", "ì": "ī", "Ì": "Ī", "ÿ": "ū", "ß": "Ū", "Æ": "ŋ", "ï": "ō",
    "ˇ": "ᵛ", "˘": "ᵛ",
}
# A second scheme: the 'TimesEfras' transcription font of the YEK Kâmûs tercümesi (nis_cited:kamus_yek2013),
# where symbol characters stand for the letters. Derived from that work's own text (2026-11-27): ¡ ma¡nâ = maʿnâ;
# ™ şey™ = şeyʾ; √ Mu√ammed; … ma…; § Ba§ra; † ir†âs = irṭâs; « Zema«şerî; & O&mân; ∂ Bey∂âvî; π Baπdâd;
# ≠ Mun≠ir = Münẕir; @ âfı@ = ḥâfıẓ; capitals from the chapter heads: ◊ ◊useyn, ¢ ¢ureyş, » »âlid, ~ ~ÂDİ = ṢÂD,
# ‰ ‰ufeyl, ∏ ∏AYNİ = ĠAYN, ¿ ¿evr, ± ±ÂLİ = ẔÂL, ∞ ∞ÂDİ = ŻÂD, ª ªâlim.
EFRAS = {
    "¡": "ʿ", "™": "ʾ", "√": "ḥ", "…": "ḳ", "§": "ṣ", "†": "ṭ", "«": "ḫ", "&": "s̱", "∂": "ż", "π": "ġ", "≠": "ẕ",
    "@": "ẓ", "◊": "Ḥ", "¢": "Ḳ", "»": "Ḫ", "~": "Ṣ", "‰": "Ṭ", "∏": "Ġ", "¿": "S̱", "±": "Ẕ", "∞": "Ż", "ª": "Ẓ",
}
# A third scheme: the Latin transcription of the Drevnetjurkskij slovar' PDF (dts_2016), whose font emits private
# slots for some letters. Derived from DTS headwords and text (2026-11-28): Ȗ uluȖ, qaȖan = uluγ, qaγan; ƾ täƾri,
# köƾül = täŋri, köŋül; ƽ BULAƽ = BULAŊ; þ küþ = küč; ý ABAýÏ = ABAČÏ; į boįun, aįaq = boδun, aδaq; Ȥ burȤan,
# Ȥormuzta = burχan, χormuzta; ލ niލmat = niʿmat; Ɨ nirvƗ = nirvā; ਌ sö਌, bi਌, ü਌ä = söz, biz, üzä; ҕ meҕn, teҕg =
# mẹn, tẹg (a dot below e); ҽ tҽmir, kҽþä, ҽr = temir, keča, er; ৬ janu৬, qu৬ = janut, qut.
# Not mapped (not certain without the page images): ঌ, ৢ.
# The Russian stands 0x1D6 places too low, and spaces and brackets 0x1D: ɫɬɭɩɧɹ = ступня (see _dts_russian).
DTS = {"Ȗ": "γ", "ȗ": "γ", "ƾ": "ŋ", "ƽ": "Ŋ", "þ": "č", "ý": "Č", "į": "δ", "Ȥ": "χ", "ލ": "ʿ", "Ɨ": "ā",
       "\u0a0c": "z", "ҕ": "\u0323", "ҽ": "e", "৬": "t"}
_T = {"latin1": str.maketrans(MAP), "timesefras": str.maketrans(EFRAS), "dts": str.maketrans(DTS)}
CHARS = "".join(MAP)


def _dts_russian(s: str) -> str:
    s = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", lambda m: chr(ord(m.group()) + 0x1D), s)
    return re.sub(r"\S+", lambda m: m.group() if re.search(r"[A-Za-z]", m.group()) else
                  re.sub(r"[\u023a-\u0279]", lambda c: chr(ord(c.group()) + 0x1D6), m.group()), s)


def decode(s: str | None, enc="latin1") -> str:
    if not s:
        return s or ""
    if enc == "dts":
        s = _dts_russian(s)
    return s.translate(_T.get(enc if isinstance(enc, str) else "latin1", _T["latin1"]))


def is_encoded(extra):
    """The record's legacy encoding ("latin1", "timesefras") or None. extra: JSON text or dict.
    extra.font_encoded is true for the Latin-1 table, or a string naming the font."""
    if not extra:
        return None
    if isinstance(extra, str):
        if '"font_encoded": true' in extra or '"font_encoded":true' in extra:
            return "latin1"
        if '"font_encoded": "TimesEfras' in extra:
            return "timesefras"
        if "dts_2016.derive_cyrillic" in extra:
            return "dts"
        return None
    v = extra.get("font_encoded")
    if v is True:
        return "latin1"
    if isinstance(v, str) and v.startswith("TimesEfras"):
        return "timesefras"
    if "dts_2016.derive_cyrillic" in json.dumps(extra.get("derived") or {}):
        return "dts"
    return None
