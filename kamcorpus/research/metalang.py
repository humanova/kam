"""Is the text around a hit historical Turkic, or modern metalanguage (an editor's Turkish, French/German/English)?

The corpus stores whole edition pages and records in which an editor's glossary, introduction, translation or
commentary sits next to the edited text: Kabusnâme glossary pages, the Kitâbü'l-İdrâk '[= …]' layer, Atalay's DLT
translation, Akgündüz's commentary, Arat's introduction, the French of Thomsen's Orkhon edition. A hit there is not
an attestation. This module classifies a short window around a hit with plain markers (derived from the false hits
found in the phase-3 pilot, 2026-11-28):
  modern Turkish: editorial vocabulary (anlamında, bk., krş., yüzyıl, beyit, nüsha, tarafından …) and modern-only
                  morphology (-mıştır, -maktadır, -iyor, participles -diği/-duğu …);
  historical:     transcription letters (ā ī ū ḳ ġ ḫ ṣ ṭ ż ẓ ẕ ŋ ʿ ʾ, legacy-font letters already decoded) or old
                  forms (degül, içün, ol-, idi, itdi, -dur after a vowel …);
  european:       function words of French, German, English, Russian, Italian.
It is a heuristic: it returns a label and the markers it saw, and callers set such hits aside (counted), never
delete them.
"""
from __future__ import annotations

import re

MODERN_WORDS = set("""
olarak anlamında anlamına anlamıyla anlamında anlamları bk bkz krş karş yüzyıl yüzyılda yy beyit beyitte beyitler
mısra mısrada metin metinde metni nüsha nüshada nüshası eser eserin eserde tarafından hakkında yapılmış yapılan
yazılmış yazılmıştır yazılan kelime kelimesi kelimesinin sözcük sözcüğü sözcüğün kullanılmış kullanılan geçen
bulunan bulunmaktadır şeklinde şekilde olduğu olduğunu olduğuna olmuştur edilmiştir edilir edilen denilen denir
istediği gibi yani örneğin bkz. sayfa sayfada dipnot açıklama sözlük sözlükte dizin giriş inceleme yazar yazarın
şair şairin divan divanında tarih tarihinde tarihli tarihi tahmin tahmini muhtemelen göre için daha çok önemli
bilinmektedir görülmektedir anlaşılmaktadır belirtilmiştir verilmiştir vermiştir yer almaktadır ait olan ile
""".split())
MODERN_SUFFIX = re.compile(r"\w+(mıştır|miştir|muştur|müştür|maktadır|mektedir|maktaydı|mekteydi|ıyor|iyor|uyor|üyor|"
                           r"ıyordu|iyordu|dığı|diği|duğu|düğü|tığı|tiği|tuğu|tüğü|dığını|diğini|duğunu|düğünü|"
                           r"abilir|ebilir|ılmıştır|ilmiştir|ulmuştur|ülmüştür)\b")
HIST_LETTERS = re.compile(r"[āīūēōḳġḫḥṣṭżẓẕŋñʿʾḏṯčšγδχäïÀàúòÆèìÿãùôõêåé]")
HIST_WORDS = set("""degül degil içün idi itdi idüp ider iderdi ol olur olup olsun eyle eyledi eyler kim kimesne
ne nite nitekim bigi gibi-y yine yine-y dahı daḫı daḫi hem hemān andan anda bunda şöyle böyle ki-y iy ey
dur dür durur dürür turur erdi ermiş bolur boldı bolup qïl qıl kıldı ḳıldı ḳılur
""".split())
EUROPEAN = set("""
le la les des du de et est une un dans pour que qui sur par avec ce cette sont pas au aux
der die das und ist mit von den dem nicht auch ein eine einer eines zu im auf als wird werden bei
the of and is in to with which that this was are by from as an or be
il lo gli della delle degli che per con non una sono
и в не на что с по как это из к от он для
""".split())
_TOK = re.compile(r"[^\W\d_]+(?:['’][^\W\d_]+)?", re.U)


def classify(window: str) -> tuple[str, list[str]]:
    """'historical' | 'modern_tr' | 'european' | 'unknown', with the markers seen."""
    w = window or ""
    toks = [t.lower() for t in _TOK.findall(w)]
    if not toks:
        return "unknown", []
    eu = [t for t in toks if t in EUROPEAN]
    mod = [t for t in toks if t.strip(".") in MODERN_WORDS] + [m.group(0) for m in MODERN_SUFFIX.finditer(w.lower())]
    hist = [m.group(0) for m in HIST_LETTERS.finditer(w)] + [t for t in toks if t in HIST_WORDS]
    n = len(toks)
    if len(eu) >= 3 and len(eu) >= 0.2 * n:
        return "european", eu[:6]
    if len(mod) >= 2 and len(mod) > len(hist):
        return "modern_tr", mod[:6]
    if hist:
        return "historical", hist[:6]
    return ("modern_tr", mod[:6]) if mod else ("unknown", [])


# Sources whose records may mix an editor's language with the edited text. Running-text corpora (OTC, histr, akis,
# VATEC, bitig …) are not filtered: there the surrounding text is the historical text itself.
EDITION_SOURCES = {"ktb_ekitap", "ktb_prose", "tdk_ekitap", "ia_cleared", "oa_theses", "nis_cited", "arat_kb",
                   "dlt_atalay", "dlt_kabalci", "dlt_dankoff_kelly", "dlt_auezova", "dlt_uyghur", "dlt_chinese",
                   "dlt_dabirsiyaghi", "turkicacademy", "pd_turkic", "archiveorg", "runic_literature", "turfan_tt",
                   "gronbech_cc", "yeni_tarama", "radloff_versuch"}


def is_metalanguage(source_id: str, window: str) -> tuple[bool, str, list[str]]:
    lab, marks = classify(window)
    if lab == "european":
        return True, lab, marks                   # anywhere: a French/German gloss is never a Turkic attestation
    if lab == "modern_tr" and source_id in EDITION_SOURCES:
        return True, lab, marks
    return False, lab, marks


_GLOSS_LINE = re.compile(r"^\W{0,3}(?:[^:\n]{1,60}:|[^\s.:\n]{1,30}(?:,\s*[^\s.:\n]{1,30})?\.)\s")


def hit_is_metalanguage(source_id: str, text: str, start: int, end: int, width: int = 60):
    """Classify the hit text[start:end] in its record: structural gloss positions first (inside '[= …]', or after the
    colon of a glossary-style line 'headword: gloss'), then the window around the hit."""
    if not text:
        return False, "unknown", []
    if source_id in EDITION_SOURCES:
        lb = text.rfind("[", 0, start)
        if lb >= 0 and text.find("]", lb) >= end and "=" in text[lb:start + 1][:4]:
            return True, "modern_tr", ["[= …] gloss"]
        ls = text.rfind("\n", 0, start) + 1
        line = text[ls:text.find("\n", end) if text.find("\n", end) >= 0 else len(text)]
        m = _GLOSS_LINE.match(line)
        if m and start - ls >= m.end():
            after = line[m.end():]
            lab, marks = classify(after)
            if lab in ("modern_tr", "unknown") and not HIST_LETTERS.search(after):
                return True, "modern_tr", ["glossary line"] + marks
    a, b = max(0, start - width), min(len(text), end + width)
    return is_metalanguage(source_id, text[a:b])
