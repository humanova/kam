"""Handbook change index: where the corpus's handbooks and grammars *state* a sound change, so a word history can cite
a record for each change (`changes[].source_for_rule`).

Method experiments C1–C4 (METHOD_EXPERIMENTS.md) found that agents see changes in the attestations but rarely find a
statement of the rule: about 0.6 of changes were both shown and sourced in every condition. This index finds such
statements in advance.

What is indexed
  - Handbooks and grammars already in the corpus: Clauson's EDPT (introduction and entries), Doerfer's TMEN, Róna-Tas
    (An Introduction to Turkology, Language and History), Boeschoten, DTS, Tietze, Grønbech's Komanisches Wörterbuch,
    Radloff's Die alttürkischen Inschriften (grammar), Vámbéry, Turfan-Texte introductions, Arat's Atabet, TDK books,
    and the Turkic Academy grammars.
  - The study chapters of the thesis editions (`study_page`, kamcorpus.sources.thesis_study). Their "Ses Bilgisi"
    sections state Old Anatolian changes with examples from the edited text.

How a statement is found (each hit says how)
  - **heading:** a short line naming the change ("t- > d- Değişmesi", "Kelime içinde tonlulaşma").
  - **arrow:** segment notation such as k- > g-, *d > y, -γ > Ø, ä/e. Hyphens give the position (k- initial, -k- medial,
    -k final). Only segment pairs that name a change in TAXONOMY count, which drops most OCR noise.
  - **term:** the change's name in Turkish, German, English or Russian (ötümlüleşme, Anlaut, voicing, озвончение …),
    with a positional word nearby where the term needs one.

Each hit keeps a window of the text, which is used to find statements that discuss a given word.

  uv run python -m kamcorpus.research.changes --build            # main session only: writes corpus/changes_index.sqlite
  uv run python -m kamcorpus.research.changes --list
  uv run python -m kamcorpus.research.changes voicing.initial.k-g [--word geç gerdek] [--top 8] [--json]
  uv run python -m kamcorpus.research.changes --pair 'kertek@cumanicus' 'gerdek@turkish' [--word gerdek]
"""
from __future__ import annotations

import argparse
import difflib
import json
import re
import sqlite3
import sys
import unicodedata
from pathlib import Path

from kamcorpus import legacy_font
from kamcorpus.phase2.search import skeleton
from kamcorpus.research import notation

from kamcorpus import config

ROOT = config.home()
DB = config.corpus_db()                                  # read-only source (KAM_DB)
OUT = config.corpus_db().parent / "changes_index.sqlite"  # derived index next to the base

# segment spellings, as handbooks write them (Latin transcriptions, Cyrillic, Turkish)
S = {
    "k": "k|ḳ|q|ķ|к|қ", "g": "g|ġ|ğ|γ|ɣ|г|ҕ|ғ", "t": "t|ṭ|т", "d": "d|ḍ|д", "p": "p|п", "b": "b|б",
    "č": "ç|č|ч|tš|cs", "ǰ": "c|ǰ|ǧ|dž|ǆ|ҷ|џ|dzs", "s": "s|с", "š": "ş|š|ш", "z": "z|з", "y": "y|j|й|ј",
    "δ": "δ|ð|ḏ|d̠|ẟ", "n": "n|н", "ŋ": "ŋ|ñ|ň|ng|ң|ŋ", "m": "m|м", "v": "v|w|в|ў", "f": "f|ф", "x": "x|χ|ḫ|ħ|х|kh",
    "h": "h|һ|ḥ", "r": "r|р", "l": "l|л", "ğ": "ğ",
    "a": "a|а", "ä": "ä|ә|ӓ|æ", "e": "e|е|ė|é|э", "i": "i|і|и", "ı": "ı|ï|ы|ɨ", "o": "o|о", "ö": "ö|ӧ|ø|ő",
    "u": "u|у", "ü": "ü|ӱ|ű", "ā": "ā|â|a:|á", "Ø": "Ø|ø|∅|0|zero|null",
}
V_BACK, V_FRONT = "aıou", "äeiöü"

# key: (label, type, [(from_seg, to_seg, position or None)], [term regexes], term-context regex or None)
# positions: initial | medial | final | None (any). Pairs are directional (from > to); '/' and '~' match either order.
TAXONOMY = {
    "voicing.initial.k-g": ("initial k- > g- (Oghuz, Anatolian)", "sound", [("k", "g", "initial")],
                            [r"(?:söz|kelime)\s*başı(?:nda(?:ki)?)?\s+[kḳ]\W", r"Anlaut(?:s|end)?\w*\s+[kq]\b"], None),
    "voicing.initial.t-d": ("initial t- > d- (Oghuz, Anatolian)", "sound", [("t", "d", "initial")],
                            [r"(?:söz|kelime)\s*başı(?:nda(?:ki)?)?\s+t\W", r"Anlaut(?:s|end)?\w*\s+t\b"], None),
    "voicing.initial.p-b": ("initial p- > b-", "sound", [("p", "b", "initial")], [], None),
    "voicing.initial.č-ǰ": ("initial č- > ǰ- (ç- > c-)", "sound", [("č", "ǰ", "initial")], [], None),
    "voicing.initial": ("voicing of initial consonants (general)", "sound", [],
                        [r"ötümlüleş\w*|tonlulaş\w*|Anlautsonor\w*|Sonorisierung|voicing|озвончени\w*"],
                        r"söz\s*başı|kelime\s*başı|ilk\s*ses|ön\s*ses|Anlaut|initial|начал\w+|анлаут"),
    "voicing.medial": ("voicing inside the word, between vowels or after n/l/r (k > g/ğ, t > d, p > b, ç > c)", "sound",
                       [("k", "g", "medial"), ("k", "ğ", "medial"), ("t", "d", "medial"), ("p", "b", "medial"),
                        ("č", "ǰ", "medial")],
                       [r"ötümlüleş\w*|tonlulaş\w*|voicing|Sonorisierung|озвончени\w*"],
                       r"iki\s*ünlü\s*arası|ünlüler\s*arası|kelime\s*içi|intervocalic|Inlaut|zwischen\s*Vokal|интервокал"),
    "devoicing.final": ("final devoicing (-g > -k, -d > -t, -b > -p)", "sound",
                        [("g", "k", "final"), ("d", "t", "final"), ("b", "p", "final")],
                        [r"ötümsüzleş\w*|tonsuzlaş\w*|devoic\w*|Auslautverhärtung|оглушени\w*"],
                        r"söz\s*sonu|kelime\s*sonu|son\s*ses|Auslaut|final|конц\w+|ауслаут"),
    "devoicing.medial": ("devoicing inside the word (-d- > -t-, -g- > -k-, next to a voiceless consonant)", "sound",
                         [("d", "t", "medial"), ("g", "k", "medial"), ("b", "p", "medial"), ("ǰ", "č", "medial")],
                         [r"ötümsüzleş\w*|tonsuzlaş\w*|devoic\w*|оглушени\w*"],
                         r"kelime\s*içi|ünsüz\w*\s+(?:önce|sonra)|medial|Inlaut|intervocal|next\s+to"),
    "gemination": ("gemination (a consonant doubled: yedi > yeddi)", "sound", [],
                   [r"ünsüz\w*\s+ikizleş\w*|ikizleşme\w*|geminat\w*|Geminat\w*|Konsonantenverdopplung|удвоени\w+\s+соглас\w*"],
                   None),
    "degemination": ("degemination (a double consonant simplified: Ar. -ss- > -s-)", "sound", [],
                     [r"ikiz\s*ünsüz\w*\s+(?:tekleş|teke\s+in)\w*|tekleşme\w*|degeminat\w*|Vereinfachung\s+der\s+Geminat\w*"],
                     None),
    "devoicing.initial": ("initial devoicing (c- > ç-, g- > k-, loans)", "sound",
                          [("ǰ", "č", "initial"), ("g", "k", "initial"), ("b", "p", "initial"), ("d", "t", "initial")],
                          [r"ötümsüzleş\w*|tonsuzlaş\w*|devoic\w*|оглушени\w*"],
                          r"söz\s*başı|kelime\s*başı|ilk\s*ses|ön\s*ses|Anlaut|initial"),
    "loss.final-g": ("loss of final -g/-γ after a vowel (qapïγ > kapı)", "sound",
                     [("g", "Ø", "final"), ("k", "Ø", "final")],
                     [r"[gğγ]\W{0,3}\s*(?:ünsüzünün\s*)?düşme\w*", r"Schwund\s+des\s+(?:auslautenden\s+)?[-–]?[gγ]",
                      r"loss\s+of\s+(?:the\s+)?(?:final\s+)?[-–]?[gγğ]\b", r"выпадени\w*\s+[-–]?[гγ]"], None),
    "loss.medial-g": ("γ/g > ğ > length (dağ, ağız)", "sound", [("g", "ğ", None), ("ğ", "Ø", None)],
                      [r"ğ\W{0,3}\s*(?:ünsüzünün\s*)?(?:erime|düşme)\w*", r"yumuşak\s*g"], None),
    "d-y": ("δ/d > y (adaq > ayak)", "sound", [("δ", "y", None), ("d", "y", "medial"), ("d", "y", "final")],
            [r"\bd[/~]y\b|\bδ\b|y-(?:dili|languages?|Sprachen)|ayak\s+grubu"], None),
    "d-z": ("δ/d > z (z-languages)", "sound", [("δ", "z", None), ("d", "z", "medial"), ("d", "z", "final")], [], None),
    "ŋ-n": ("ŋ > n (sağır n > n)", "sound", [("ŋ", "n", None)],
            [r"sağır\s*(?:n|nun|nazal)\w*", r"nazal\s*n\w*", r"velar\s+nasal"], None),
    "ŋ-y": ("ŋ > y / ğ", "sound", [("ŋ", "y", None), ("ŋ", "g", None)], [], None),
    "b-m": ("b- > m- before a nasal (ben/men, bin/min)", "sound", [("b", "m", "initial"), ("m", "b", "initial")],
            [r"\bb[-–]?\s*[/~]\s*m[-–]?\b"], None),
    "b-v": ("b > v (eb > ev, ab > av)", "sound", [("b", "v", None)], [], None),
    "ä-e": ("ä > e (open e merges with e)", "sound", [("ä", "e", None)], [r"açık\s*e\b|offenes\s+e|open\s+e\b"], None),
    "e-i": ("e/é > i (closed e)", "sound", [("e", "i", None), ("é", "i", None), ("ä", "i", None)],
            [r"kapalı\s*e\b|geschlossenes\s+e|closed\s+e\b|i\s*/\s*e\s*(?:değiş|mesele)|e\s*/\s*i\s*(?:değiş|mesele)"],
            None),
    "i-e": ("i > e (opening)", "sound", [("i", "e", None)], [], None),
    "lowering": ("lowering of a rounded vowel (u > o, ü > ö)", "sound", [("u", "o", None), ("ü", "ö", None)],
                 [r"ünlü\w*\s+genişle\w*|genişleme(?:si)?\b|Senkung|lowering\b"], r"ünlü|vowel|Vokal|[uüoö]\s*>"),
    "raising": ("raising of a rounded vowel (o > u, ö > ü)", "sound", [("o", "u", None), ("ö", "ü", None)],
                [r"ünlü\w*\s+daral\w*|daralma(?:sı)?\b|Hebung|raising\b"], r"ünlü|vowel|Vokal|[uüoö]\s*>"),
    "sense.widening": ("sense widening (anlam genişlemesi)", "sense", [],
                       [r"anlam\w*\s+genişle\w*|anlamca\s+genişle\w*|Bedeutungserweiterung|semantic\s+(?:extension|widening|broadening)|"
                        r"расширени\w+\s+значени\w*"], None),
    "sense.narrowing": ("sense narrowing (anlam daralması)", "sense", [],
                        [r"anlam\w*\s+daral\w*|Bedeutungsverengung|semantic\s+narrowing|сужени\w+\s+значени\w*"], None),
    "sense.shift": ("sense shift (anlam kayması / değişmesi)", "sense", [],
                    [r"anlam\w*\s+(?:kayma|değişme|değişikliğ|aktarma)\w*|Bedeutungs(?:wandel|verschiebung|übertragung)|"
                     r"semantic\s+(?:shift|change|development)|sense\s+development|перенос\w*\s+значени\w*"], None),
    "sense.pejoration": ("pejoration / amelioration (anlam kötüleşmesi / iyileşmesi)", "sense", [],
                         [r"anlam\w*\s+(?:kötüleş|iyileş|yüksel|alçal)\w*|pejorat\w*|meliorat\w*|Bedeutungsverschlechterung"],
                         None),
    "rounding": ("rounding of a vowel (ı > u, i > ü; labial harmony)", "sound",
                 [("ı", "u", None), ("i", "ü", None), ("a", "o", None), ("e", "ö", None)],
                 [r"yuvarlaklaş\w*|dudak\s*uyumu|küçük\s*ünlü\s*uyumu|labial\w*\s+(?:harmony|attraction)|"
                  r"Labialisierung|Labialharmonie|labialisiert\w*|губн\w+\s+гармони\w*|огублени\w*"], None),
    "unrounding": ("unrounding of a vowel (u > ı, ü > i)", "sound",
                   [("u", "ı", None), ("ü", "i", None), ("o", "a", None), ("ö", "e", None)],
                   [r"düzleş\w*|delabiali\w*|Delabialisierung|unrounding|делабиализ\w*"], None),
    "backing": ("backing of a vowel (ö > o, ü > u, i > ı, e > a)", "sound",
                [("ö", "o", None), ("ü", "u", None), ("i", "ı", None), ("e", "a", None)],
                [r"\bkalınlaşma(?:sı|sıyla)?\b|velari[sz]\w*|Velarisierung|backing\b"], None),
    "fronting": ("fronting of a vowel (o > ö, u > ü, ı > i, a > e)", "sound",
                 [("o", "ö", None), ("u", "ü", None), ("ı", "i", None), ("a", "e", None)],
                 [r"\bincelme(?:si|siyle)?\b|palatali[sz]\w*|Palatalisierung|fronting\b"], None),
    "harmony.palatal": ("palatal (front/back) vowel harmony", "sound", [],
                        [r"büyük\s*ünlü\s*uyumu|kalınlık[-\s]*incelik\s*uyumu|damak\s*uyumu|palatal\s+harmony|"
                         r"vowel\s+harmony|Vokalharmonie|Gaumenharmonie|сингармонизм\w*|ünlü\s*uyumu"], None),
    "syncope": ("syncope (loss of a medial vowel: ḫazīne > hazne, oğul > oğlu)", "sound", [],
                [r"ünlü\s*düşme\w*|orta\s*hece\s*ünlüsü\w*\s*düş\w*|hece\s*düşme\w*|syncop\w*|Synkop\w*|"
                 r"Vokalschwund|синкоп\w*"], None),
    "epenthesis": ("epenthesis (a vowel or consonant inserted: fikr > fikir)", "sound", [],
                   [r"ünlü\s*türeme\w*|ünsüz\s*türeme\w*|epenthe\w*|anaptyx\w*|Sproßvokal\w*|Sprossvokal\w*|"
                    r"Einschub\w*|эпентез\w*"], None),
    "prothesis": ("prothesis (a vowel before initial r-, l-: Rum > Urum)", "sound", [],
                  [r"ön\s*seste\s*ünlü\s*türeme\w*|prothe\w*|Prothese|Vorschlag\s*vokal\w*|протез\w*"], None),
    "metathesis": ("metathesis (sounds swap places: toprak/torpak)", "sound", [],
                   [r"göçüşme\w*|yer\s*değiştirme\w*|metathe\w*|Metathese|метатез\w*"], None),
    "assimilation": ("assimilation (nl > nn, nd > nn …)", "sound", [],
                     [r"benzeşme(?!z)\w*|assimilat\w*|Assimilation|ассимиляц\w*"], None),
    "dissimilation": ("dissimilation", "sound", [], [r"aykırılaşma\w*|benzeşmezlik\w*|dissimilat\w*|Dissimilation|диссимиляц\w*"], None),
    "h.prothesis": ("h- added before an initial vowel (h türemesi)", "sound", [("Ø", "h", "initial")],
                    [r"h\W{0,3}\s*(?:ünsüzünün\s*)?türeme\w*|prothetic\s+h|h-Vorschlag"], None),
    "h.loss": ("loss of h (h düşmesi)", "sound", [("h", "Ø", None)], [r"h\W{0,3}\s*(?:ünsüzünün\s*)?düşme\w*"], None),
    "x-h": ("x/ḫ > h", "sound", [("x", "h", None)], [], None),
    "x-k": ("x/ḫ > k/q (Kipchak, loans)", "sound", [("x", "k", None)], [], None),
    "y-ǰ": ("y- > ǰ- (Kipchak, Kazakh)", "sound", [("y", "ǰ", "initial")], [r"\by[-–]?\s*[/~]\s*[cǰǧ][-–]?\b"], None),
    "č-š": ("č > š", "sound", [("č", "š", None)], [], None),
    "k-x": ("k > x (Chagatai, Turkmen …)", "sound", [("k", "x", None)], [], None),
    "loan.f-p": ("loan adaptation f > p (Persian/Arabic f)", "loan_adaptation", [("f", "p", None)], [], None),
    "loan.long-vowel": ("loan adaptation: long vowels shortened (ā > a)", "loan_adaptation", [("ā", "a", None)],
                       [r"uzun\s*ünlü\w*\s*(?:kısal|kısa)\w*|ünlü\s*kısalma\w*|vowel\s+shortening|Vokalkürzung"],
                       None),
    "loan.ayn": ("loan adaptation: ʿayn and hamza lost", "loan_adaptation", [],
                 [r"ayın\w*\s*düş\w*|hemze\w*\s*düş\w*|ʿayn\w*|[ʿ‘]ayn\b"], None),
}

SOURCES = {   # source_id: (authority rank, record filter)
    "clauson_edpt": (1, None), "doerfer_tmen": (1, None), "ronatas_szeged": (1, None), "ronatas_real": (1, None),
    "boeschoten_emt": (1, None), "dts_2016": (1, "unit_type='book_page'"), "tietze_tettl": (1, None),
    "kahane_tietze": (1, "unit_type='dict_entry'"),
    "gronbech_cc": (1, "unit_type='scan_page'"), "turfan_tt": (2, "unit_type='scan_page'"),
    "oa_theses": (2, "unit_type='study_page'"), "ia_cleared": (2, "work_id='ia_cleared:arat_atabet' AND unit_type='scan_page'"),
    "pd_turkic": (3, "work_id IN ('pd_turkic:bub_gb_sVVDAQAAMAAJ','pd_turkic:10522453bsb')"),
    "archiveorg": (3, "work_id IN ('archiveorg:etymologischesw00vmuoft','archiveorg:uigurischesprach00vmuoft')"),
    "tdk_ekitap": (2, None), "dlt_dankoff_kelly": (2, None), "dlt_kabalci": (2, "unit_type='book_page'"),
    "turkicacademy": (3, "work_id IN ('turkicacademy:book:tatar-grammatikasy-i-tom','turkicacademy:book:tatar-grammatikasy-ii-tom',"
                         "'turkicacademy:book:musaev-km-grammatika-karaimskogo-yazyka',"
                         "'turkicacademy:book:dzhusupov-m-saparova-k-tyurkskaya-fonostilistika',"
                         "'turkicacademy:book:turk-dillerinin-dil-bilimi-terimleri-sozlugu-dictionary-linguistic-terms-turkic-languages')"),
}
FIELDS = ["transcription", "transliteration", "body", "etymology", "gloss", "translation", "headword"]
WIN = 320
NEAR = 140      # 'about the word' needs the word within this many characters of the change statement

_SEG_ALT = "|".join(sorted({x for v in S.values() for x in v.split("|")}, key=len, reverse=True))
_ARROW = re.compile(
    r"(?<![\w*])(\*?)([-–]?)(" + _SEG_ALT + r")([-–]?)\s{0,2}(>|→|->|⟩|＞|<|←|/|~)\s{0,2}\*?([-–]?)(" + _SEG_ALT
    + r")([-–]?)(?![\w])")
_SEG_OF = {}
for k, v in S.items():
    for x in v.split("|"):
        _SEG_OF.setdefault(x, k)
_PAIRS = {}
for key, (_, _, pairs, _, _) in TAXONOMY.items():
    for a, b, pos in pairs:
        _PAIRS.setdefault((a, b), []).append((key, pos))
_TERMS = [(key, re.compile(t, re.I), re.compile(ctx, re.I) if ctx else None)
          for key, (_, _, _, terms, ctx) in TAXONOMY.items() for t in terms]
_NAMING = re.compile(r"değişme|düşme|türeme|ötümlüleşme|ötümsüzleşme|tonlulaşma|tonsuzlaşma|uyumu|yuvarlaklaşma|"
                     r"düzleşme|göçüşme|benzeşme|aykırılaşma|Wandel|Wechsel|change|Übergang|переход", re.I)


def _is_heading(text, s, e, unit_type):
    """A short line of a study or book page that names the change (not a dictionary entry's short OCR line)."""
    if unit_type in ("dict_entry", "dict_subentry", "dict_note", "concordance_entry"):
        return False
    ls = text.rfind("\n", 0, s) + 1
    le = text.find("\n", e)
    line = text[ls:le if le >= 0 else len(text)].strip()
    return 3 <= len(line) <= 70 and bool(_NAMING.search(line))


def _pos(h1, h2, h3, h4):
    """Position from hyphens on either side of either segment: k- initial, -k- medial, -k final."""
    pre, post = bool(h1 or h3), bool(h2 or h4)
    if pre and post:
        return "medial"
    if post:
        return "initial"
    if pre:
        return "final"
    return None


_POS_WORDS = [("initial", re.compile(r"(?:kelime|söz)\s*başı|ilk\s*ses|ön\s*ses|initial|Anlaut|начал", re.I)),
              ("final", re.compile(r"(?:kelime|söz)\s*sonu|son\s*ses|final|Auslaut|конц", re.I)),
              ("medial", re.compile(r"(?:kelime|söz)\s*(?:içi|ortası)|iki\s*ünlü|ünlüler\s*arası|intervocal|medial|Inlaut|"
                                    r"zwischen", re.I))]


def _pos_from_words(text, e):
    """Position named in the words right after a bare 'k > g' (a thesis heading's first sentence)."""
    found = {p for p, rx in _POS_WORDS if rx.search(text[e:e + 160])}
    return found.pop() if len(found) == 1 else None


def _seg(x):
    x = x.lower()
    return _SEG_OF.get(x) or _SEG_OF.get(unicodedata.normalize("NFC", x))


_ARCHI = re.compile(r"/([A-ZÇĞŞÄÖÜ])(-?)/")
_COMPOSITE = re.compile(r"(?<![\w])([-–]?)(" + _SEG_ALT + r")\s?/\s?(" + _SEG_ALT + r")([-–]?)\s{0,2}(>|→)\s{0,2}([-–]?)("
                        + _SEG_ALT + r")\s?/\s?(" + _SEG_ALT + r")([-–]?)(?![\w])")


def _prep(text):
    """NFC, and archiphoneme notation /T-/ > /D-/ written as plain lower-case segments of the same length."""
    text = unicodedata.normalize("NFC", text)
    return _ARCHI.sub(lambda m: " " + m.group(1).lower() + m.group(2) + " ", text)


def find(text, unit_type=None):
    """[(key, kind, start, end, detail)] for one (prepared) text."""
    out = []
    spans = []
    for m in _COMPOSITE.finditer(text):          # 'ı/i > u/ü': two parallel changes, not an alternation
        h1, a1, a2, h2, op, h3, b1, b2, h4 = m.groups()
        pos = _pos(h1, h2, h3, h4) or _pos_from_words(text, m.end())
        spans.append((m.start(), m.end()))
        for a, b in ((a1, b1), (a2, b2)):
            sa, sb = _seg(a), _seg(b)
            for key, kpos in _PAIRS.get((sa, sb), []):
                if kpos and pos and kpos != pos:
                    continue
                kind = "heading" if _is_heading(text, m.start(), m.end(), unit_type) else "arrow"
                out.append((key, kind, m.start(), m.end(), f"{m.group(0).strip()} [{pos or 'any'}]"))
    for m in _ARROW.finditer(text):
        if any(a <= m.start() < b for a, b in spans):
            continue
        star, h1, a, h2, op, h3, b, h4 = m.groups()
        if a != a.lower() or b != b.lower() or a.isdigit():
            continue
        sa, sb = _seg(a), _seg(b)
        if not sa or not sb or sa == sb:
            continue
        if op in ("<", "←"):
            sa, sb = sb, sa
        cands = _PAIRS.get((sa, sb), []) + (_PAIRS.get((sb, sa), []) if op in ("/", "~") else [])
        pos = _pos(h1, h2, h3, h4) or _pos_from_words(text, m.end())
        for key, kpos in cands:
            if kpos and pos and kpos != pos:
                continue
            if kpos and not pos and op in ("/", "~"):
                continue            # bare 'd/y' is too ambiguous without hyphens unless the pair is positionless
            kind = "heading" if _is_heading(text, m.start(), m.end(), unit_type) else "arrow"
            out.append((key, kind, m.start(), m.end(), f"{m.group(0).strip()} [{pos or 'any'}]"))
    for key, rx, ctx in _TERMS:
        for m in rx.finditer(text):
            if ctx and not ctx.search(text[max(0, m.start() - 120): m.end() + 120]):
                continue
            kind = "heading" if _is_heading(text, m.start(), m.end(), unit_type) else "term"
            out.append((key, kind, m.start(), m.end(), m.group(0)))
    return out


def build():
    src = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    if OUT.exists():
        OUT.unlink()
    o = sqlite3.connect(OUT)
    o.executescript("""
    CREATE TABLE stmt (id INTEGER PRIMARY KEY, key TEXT, record_id TEXT, source_id TEXT, work_id TEXT,
                       unit_type TEXT, rank INTEGER, kind TEXT, detail TEXT, snippet TEXT, off INTEGER,
                       date_from INTEGER);
    CREATE INDEX stmt_key ON stmt(key);
    CREATE VIRTUAL TABLE stmt_words USING fts5(sk, tokenize = "unicode61 remove_diacritics 0");
    """)
    n = 0
    stats = {}
    for sid, (rank, filt) in SOURCES.items():
        q = (f"SELECT record_id, work_id, unit_type, date_from, extra, {', '.join(FIELDS)} FROM records "
             f"WHERE source_id = ?" + (f" AND {filt}" if filt else ""))
        for row in src.execute(q, (sid,)):
            rid, wid, ut, df, extra = row[:5]
            text = "\n".join(x for x in row[5:] if x)
            if not text:
                continue
            enc = legacy_font.is_encoded(extra)
            if enc:
                text = legacy_font.decode(text, enc)
            text = _prep(text)
            seen = set()
            for key, kind, s, e, detail in find(text, ut):
                bucket = (key, s // 200)
                if bucket in seen:
                    continue
                seen.add(bucket)
                a, b = max(0, s - WIN), min(len(text), e + WIN)
                snip = text[a:b]
                cur = o.execute("INSERT INTO stmt (key, record_id, source_id, work_id, unit_type, rank, kind, detail, "
                                "snippet, off, date_from) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                                (key, rid, sid, wid, ut, rank, kind, detail, snip, s - a, df))
                near = text[max(0, s - NEAR): min(len(text), e + NEAR)]   # the word must be close to the statement
                o.execute("INSERT INTO stmt_words (rowid, sk) VALUES (?, ?)", (cur.lastrowid, skeleton(near)))
                n += 1
                stats[sid] = stats.get(sid, 0) + 1
    o.commit()
    by_key = dict(o.execute("SELECT key, count(*) FROM stmt GROUP BY key").fetchall())
    return {"statements": n, "by_source": stats, "by_key": by_key}


KIND_RANK = {"heading": 0, "arrow": 1, "term": 2}


def _order(h):
    """Headings, then arrows, then terms; within those an explicit position before '[any]', a directed '>' before
    an alternation '/' or '~', handbooks before theses."""
    d = h.get("detail") or ""
    return (KIND_RANK.get(h["kind"], 3), "[any]" in d, bool(re.search(r"\S\s*[/~]\s*\S", d.split(" [")[0])),
            h["rank"], h["record_id"])


def lookup(key, words=(), top=8, con=None):
    """Statements of one change (a key or a key prefix): first those whose window names one of `words`, then the
    best general statements (headings and arrows first, handbooks before theses, at most two per work)."""
    con = con or sqlite3.connect(f"file:{OUT}?mode=ro", uri=True)
    keys = [k for k in TAXONOMY if k == key or k.startswith(key + ".")] or [key]
    ph = ",".join("?" * len(keys))
    cols = ["id", "key", "record_id", "source_id", "work_id", "unit_type", "rank", "kind", "detail", "snippet", "off"]
    from kamcorpus.research import blind
    word_hits = []
    if words and not blind.active():          # blind mode: no statements about the word itself
        terms = []
        for w in words:
            sk = skeleton(re.sub(r"(mak|mek)$", "", w.lower()))
            if sk:
                terms.append('"' + sk.replace('"', "") + '"' + ("*" if len(sk) >= 3 else ""))
        if terms:
            q = (f"SELECT {', '.join('s.' + c for c in cols)} FROM stmt_words w JOIN stmt s ON s.id = w.rowid "
                 f"WHERE stmt_words MATCH ? AND s.key IN ({ph})")
            word_hits = sorted((dict(zip(cols, r)) for r in con.execute(q, [" OR ".join(terms)] + keys)), key=_order)
    gen = [dict(zip(cols, r)) for r in con.execute(
        f"SELECT {', '.join(cols)} FROM stmt WHERE key IN ({ph})", keys)]
    gen.sort(key=_order)
    picked, per_work, seen = [], {}, {h["record_id"] for h in word_hits}
    for h in gen:
        if h["record_id"] in seen or per_work.get(h["work_id"], 0) >= 2:
            continue
        if blind.active() and h["source_id"] in blind.HIDDEN_SOURCES:
            continue
        per_work[h["work_id"]] = per_work.get(h["work_id"], 0) + 1
        seen.add(h["record_id"])
        picked.append(h)
        if len(picked) >= top:
            break
    dedup, rs = [], set()
    for h in word_hits:
        if h["record_id"] not in rs:
            rs.add(h["record_id"])
            dedup.append(h)
    total = con.execute(f"SELECT count(*) FROM stmt WHERE key IN ({ph})", keys).fetchone()[0]
    return {"key": key, "keys": keys, "label": TAXONOMY[keys[0]][0] if keys[0] in TAXONOMY else None,
            "statements_total": total, "about_the_word": dedup[:top], "general": picked}


# ---- aligning two forms to name the changes between them -------------------------------------------------------
_VOW = set("aäeéıiouöüāēīōū")


def _parse_form(s):
    f, _, prof = s.partition("@")
    prof = prof or ("radloff" if notation._CYR.search(f) else "turkish")
    b, _, _ = notation.broad(f, prof)
    return (b or f).strip("-*"), prof


def _base(c):
    return unicodedata.normalize("NFD", c)[0] if c not in "ŋğıδšžčǰ" else c


def align(a, b):
    """Changes between broad forms a and b: [(key or None, from, to, position)]."""
    out = []
    sm = difflib.SequenceMatcher(a=a, b=b, autojunk=False)
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == "equal":
            continue
        x, y = a[i1:i2], b[j1:j2]
        pos = "initial" if i1 == 0 else ("final" if i2 == len(a) else "medial")
        if op == "replace" and len(x) == len(y):
            for k, (c1, c2) in enumerate(zip(x, y)):
                p = "initial" if i1 + k == 0 else ("final" if i1 + k == len(a) - 1 else "medial")
                out.append((c1, c2, p))
        else:
            out.append((x or "Ø", y or "Ø", pos))
    res = []
    for c1, c2, p in out:
        s1 = "ā" if c1 in "āēīōū" else ("Ø" if c1 == "Ø" else _base(c1) if c1 not in S else c1)
        s2 = "ā" if c2 in "āēīōū" else ("Ø" if c2 == "Ø" else _base(c2) if c2 not in S else c2)
        if c1 in "āēīōū" and c2 == _base(c1):
            s1, s2 = "ā", "a"
        keys = [k for k, kp in _PAIRS.get((s1, s2), []) if not kp or kp == p]
        if not keys and s1 != "Ø" and s2 == "Ø" and s1 in _VOW and p == "medial":
            keys = ["syncope"]
        if not keys and s1 == "Ø" and s2 in _VOW:
            keys = ["prothesis"] if p == "initial" else ["epenthesis"]
        if not keys and s1 == "ʔ" and s2 == "Ø":
            keys = ["loan.ayn"]
        res.append({"from": c1, "to": c2, "position": p, "keys": keys})
    return res


def pair(fa, fb, words=(), top=4):
    a, pa = _parse_form(fa)
    b, pb = _parse_form(fb)
    steps = align(a, b)
    for st in steps:
        st["statements"] = {k: lookup(k, words, top) for k in st["keys"]}
    return {"from": fa, "to": fb, "broad": [a, b], "profiles": [pa, pb], "steps": steps,
            "note": "Alignment is mechanical: decide for each step whether it is a sound change, a spelling "
                    "difference or a different suffix. Cite a statement only after reading its record."}


def _show(h, n):
    return re.sub(r"\s+", " ", h["snippet"][max(0, (h.get("off") or 0) - 60):])[:n]


def _print_lookup(r, indent=""):
    print(f"{indent}# {r['key']}: {r['label']} ({r['statements_total']} statements indexed)")
    if r["about_the_word"]:
        print(f"{indent}  about the word:")
        for h in r["about_the_word"]:
            print(f"{indent}   - {h['record_id']} [{h['kind']}: {h['detail']}]")
            print(f"{indent}     " + _show(h, 320))
    print(f"{indent}  general:")
    for h in r["general"]:
        print(f"{indent}   - {h['record_id']} [{h['kind']}: {h['detail']}]")
        print(f"{indent}     " + _show(h, 260))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("key", nargs="?")
    ap.add_argument("--build", action="store_true")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--word", nargs="*", default=[])
    ap.add_argument("--pair", nargs=2, metavar=("FROM[@profile]", "TO[@profile]"))
    ap.add_argument("--top", type=int, default=6)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    if a.build:
        print(json.dumps(build(), ensure_ascii=False, indent=1))
        return
    if a.list:
        con = sqlite3.connect(f"file:{OUT}?mode=ro", uri=True) if OUT.exists() else None
        counts = dict(con.execute("SELECT key, count(*) FROM stmt GROUP BY key").fetchall()) if con else {}
        for k, v in TAXONOMY.items():
            print(f"{k:22} {counts.get(k, 0):6}  {v[0]}")
        return
    if a.pair:
        r = pair(a.pair[0], a.pair[1], a.word, a.top)
        if a.json:
            print(json.dumps(r, ensure_ascii=False, indent=1))
            return
        print(f"{a.pair[0]} -> {a.pair[1]}: broad {r['broad'][0]} -> {r['broad'][1]} ({' / '.join(r['profiles'])})")
        for st in r["steps"]:
            print(f"* {st['from']} > {st['to']} ({st['position']}): {', '.join(st['keys']) or 'no change type known'}")
            for k, lr in st["statements"].items():
                _print_lookup(lr, "    ")
        print("note: " + r["note"])
        return
    if not a.key:
        ap.error("give a change key (see --list), --pair or --build")
    r = lookup(a.key, a.word, a.top)
    if a.json:
        print(json.dumps(r, ensure_ascii=False, indent=1))
        return
    _print_lookup(r)


if __name__ == "__main__":
    sys.exit(main())
