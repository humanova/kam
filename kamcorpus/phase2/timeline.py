"""Draft the "Form through periods" table of a phase-2 entry: earliest records per period bucket.

Uses the skeleton search (kamcorpus.phase2.search, corpus/search_norm.sqlite) for TERM* …, puts every hit
into one period bucket (BUCKETS, by source / work / language), and per bucket lists
  - the earliest records, ranked by (date_from, date_basis rank): an absolute earliest that is only a
    standard date or a collection range is shown first, but labelled;
  - the earliest record with the strongest date_basis found in that bucket ("strongest basis"), and the
    dating frontier between the two (records earlier than any record with a stronger basis);
  - how many hits are undated, with a few examples.
Then it prints a draft Markdown table (one row per bucket: strongest-basis record, plus the absolute earliest
if it differs). The draft is a starting point: read every record before citing it (METHOD.md rule 6).

  uv run python -m kamcorpus.phase2.timeline 'kent' 'känt*' 'kend' [--exclude 'kendü|kentir'] [--top 5] [--json]

--exclude REGEX drops matched word forms (case-insensitive, matched against the whole form and its skeleton);
a record is dropped when all its matched forms are excluded. Forms found only in a derived layer (runic Unicode,
folded transcription, recovered Chinese) are shown as "form (derived)" and --exclude applies to them too.
Records whose match is only in a modern-language field (translation, gloss: e.g. the Turkish glosses of the DLT index,
the catalogue's Turkish translations) are set aside: not ranked, counted per bucket as "translation only".
--include-translations ranks them as before.
date_basis comes from records.date_basis (kamcorpus.date_basis); if NULL it is computed on the fly.
Terms of 5+ letters are also searched with their final consonant swapped (k/g, p/b, t/d, ç/c: firenk → fireng);
the variants are printed, and --no-variants turns this off. One argument holding several '=' terms ('=a =b', an
unquoted variable in zsh) is split, with a note. A date range of WIDE_SPAN (50) years or more ranks at its latest
year and is flagged "wide date".
"""
from __future__ import annotations

import functools
import argparse
import json
import re
import sys
import unicodedata

from kamcorpus import date_basis as DB
from kamcorpus import font_typed
from kamcorpus import legacy_font
from kamcorpus import time_limit
from kamcorpus.research import metalang
from kamcorpus.phase2 import old_forms
from kamcorpus.phase2.search import FIELDS, _APOS, connections, dehyphen, derived_text, skeleton, term

BUCKETS = ["Old Turkic runic", "Old Uyghur", "Karakhanid", "Khwarezm/Kipchak", "Old Anatolian", "Ottoman",
           "Republican Turkish", "dictionaries", "donor-language sources"]
OTHER = "other (secondary literature)"

DONOR_SOURCES = {"lane", "steingass_tb", "mw_cologne", "pts_ped", "lsj", "sophocles_tei", "ducange_graec", "boerio",
                 "sedra", "payne_smith", "kowalewski", "baxter_sagart", "cetom", "gharib_sogdian", "bailey_khotan",
                 "mackenzie_pahlavi", "kaikki_donor"}
DICT_SOURCES = {"wilkens", "kaikki", "savelyevturkic", "boeschoten_emt"}
RUNIC_SOURCES = {"bitig", "runiform", "runic_literature", "ud_old_turkish_clausal"}
OTTOMAN_SOURCES = {"otc", "histr", "akis_ottoman"}
SECONDARY_UNITS = {"book_page", "bulletin_page", "portal_item", "article_page"}
TRANSLATION_FIELDS = {"translation", "gloss"}
# Whole works whose `body` field is a modern translation of an older text (with no separate transcription field).
# Set aside like translation-only hits when include_translations is False.
TRANSLATION_WORKS = {
    "dlt_atalay:tercume",
    "dlt_chinese:cidian",
    "dlt_auezova:diwan",
    "dlt_dabirsiyaghi:divan",
}
KABALCI_WORK = "dlt_kabalci:divan"
KABALCI_DICT_LEAVES = (129, 719)  # leaves <129: intro/grammar translation; >=720: modern linguistic glossary
# Multi-layer glossaries (extra.layers): the role of each layer. A hit whose form occurs only in a non-Turkic layer
# (Arabic or Persian gloss, the editor's modern Turkish) is set aside like a translation-only hit.
LAYER_ROLES = {
    "oa_theses:mukaddime_yozgat": ["Arabic", "Persian", "Turkic"],
    "oa_theses:idrak_aldemir": ["Turkic", "analysis", "Arabic", "modern Turkish", "refs"],
}
TURKIC_LAYERS = {"Turkic", "analysis"}
MAX_READ = 3000          # full records read per bucket at most (to find the first of each basis)


def bucket(src, wid, lang, unit, script):
    lang, script, wid = lang or "", script or "", wid or ""
    if unit in SECONDARY_UNITS and src in ("turkicacademy", "runic_literature"):
        return OTHER                             # modern scholarship pages (book_page of other sources = editions)
    if src in DONOR_SOURCES:
        return "donor-language sources"
    if src in DICT_SOURCES or unit in ("dict_entry", "dict_subentry", "lexeme"):
        return "dictionaries"
    if src == "turkicacademy":
        if wid.startswith("turkicacademy:okigu"):
            return "Khwarezm/Kipchak"            # Okıgu, ms. 1333–34 (Karakhanid language, Khwarezm pages)
        if wid.startswith("turkicacademy:katalog:"):
            return "Old Turkic runic" if lang == "Old Turkic" else "donor-language sources"   # Old Mongolic, Sogdian
    if src in RUNIC_SOURCES:
        return "Old Turkic runic"
    if src == "vatec":
        return "Old Turkic runic" if "runiform" in script else "Old Uyghur"
    if src == "manichaeism_db":
        return "Old Uyghur"
    if src in ("ktb_kutadgu",):
        return "Karakhanid"
    if src == "ktb_ekitap":
        return "Old Anatolian" if lang.startswith("Old Anatolian") else "Ottoman"
    if src in OTTOMAN_SOURCES or src.startswith("ud_ottoman"):
        return "Ottoman"
    if src in ("archiveorg", "pd_turkic"):
        if "Persian" == lang:
            return "donor-language sources"
        if lang.startswith("Karakhanid"):
            return "Karakhanid"
        if lang.startswith("Cuman"):
            return "Khwarezm/Kipchak"
        if lang.startswith("Old Turkic (runiform)"):
            return "Old Turkic runic"
        if lang.startswith("Old Uyghur"):
            return "Old Uyghur"
        return "dictionaries"
    # new sources: by language label (Karakhanid before Uyghur so 'Karakhanid ..., Uyghur translation' stays Karakhanid)
    for pat, b in [("Old Turkic|runiform", "Old Turkic runic"), ("Karakhanid", "Karakhanid"),
                   ("Old Uyghur|Old Uigur|Uyghur|Uigur", "Old Uyghur"),
                   ("Khwarezm|Kipchak|Cuman|Chagatai|Middle Turkic", "Khwarezm/Kipchak"),
                   ("Old Anatolian", "Old Anatolian"), ("Ottoman|Turkish", "Ottoman")]:
        if re.search(pat, lang):
            return b
    return OTHER


def _exact_fold(s: str) -> str:
    """Lower-case NFC for '=' exact terms, folding Turkish dotted capital 'İ' to 'i' without stray U+0307."""
    return unicodedata.normalize("NFC", s or "").replace("İ", "i").lower().replace("i\u0307", "i")


class _Exact:
    """An exact-character term ('=sü'): matched on the lower-cased, NFC form, not on the skeleton."""
    def __init__(self, t):
        core = _exact_fold(t[1:].rstrip("*"))
        self.rx = re.compile(r"(?<!\w)" + re.escape(core) + (r"\w*" if t.endswith("*") else r"(?!\w)"))
        self.exact = True

    def search(self, s):
        return None                    # never matches a skeleton; see forms()


def _exact_terms(terms):
    return [t for t in terms if t.startswith("=")]


# Final-consonant spelling variants. Editions differ on final devoicing (mükteseb / müktesep, Fireng / Frenk,
# murad / murat), and the skeleton keeps final consonants, so without these a search for one spelling silently
# misses the other. Added by default for terms of VARIANT_MIN letters or more (shorter ones, e.g. at / ad, would
# add a different common word); --no-variants turns this off. The variants searched are always printed.
FINAL_PAIRS = {"k": "g", "g": "k", "p": "b", "b": "p", "t": "d", "d": "t", "ç": "c", "c": "ç"}
VARIANT_MIN = 5
# A date range this wide or wider (a century, "15th c.") ranks by its latest year: it is not firmly earlier than a
# record dated inside the range. Such hits are flagged "wide date".
WIDE_SPAN = 50


def split_terms(args):
    """Split an argument that holds several '=' terms in one string ('=a =b'). That happens when a shell variable
    holding several terms is passed unquoted in zsh, which does not split words: the whole string then becomes one
    phrase and matches nothing. Returns (terms, notes)."""
    out, notes = [], []
    for a in args:
        toks = a.split()
        if len(toks) > 1 and sum(t.startswith("=") for t in toks) >= 2:
            out += toks
            notes.append(f"split one argument into {len(toks)} terms: {a!r}")
        else:
            out.append(a)
    return out, notes


def final_variants(terms, min_len=VARIANT_MIN):
    """The final-consonant variants of terms that are not already among them (prefix terms and phrases: none)."""
    have, added = set(terms), []
    for t in terms:
        if t.endswith("*") or any(ch.isspace() for ch in t):
            continue
        pre = "=" if t.startswith("=") else ""
        core = t[len(pre):]
        if len(core) < min_len or core[-1].lower() not in FINAL_PAIRS:
            continue
        v = pre + core[:-1] + FINAL_PAIRS[core[-1].lower()]
        if v not in have:
            have.add(v)
            added.append(v)
    return added


_VOICELESS_TO_VOICED = {"p": "b", "t": "d", "k": "g", "ç": "c"}
_TR_VOWELS = set("aeıioöuüâîûä")
_HIGH_VOWELS = set("iıuüîû")
_SYNC_FINALS = set("rlmnstfzbpkdhcvy")
_GEMINATE_VOICE = (("pp", "bb"), ("tt", "dd"), ("çç", "cc"))
_CLUSTER_VOICE = (("sp", "sb"), ("tp", "tb"), ("çt", "ct"), ("pt", "bt"), ("hp", "hb"))
# Productive Ottoman/Persian hyphenated prefixes & izafet codas for zero-noise FTS5 phrase matching
_OTT_PREFIX_3 = ("ber", "der", "ser", "hem", "bed", "pür", "hoş", "peş", "piş")
_OTT_PREFIX_2 = ("bi", "la", "na", "ez", "zi")
_IZAFET_CODAS = frozenset({
    "sb", "rc", "fz", "dd", "hm", "hk", "hl", "ht", "sf", "lm", "mr",
    "rb", "rf", "rk", "rm", "rn", "rs", "rt", "rz", "st", "zd", "zm", "zn", "zr",
})
# Common Turkic verb stems whose +m/+r syncopated forms collide with verbal negation/inflection (e.g. kilim -> qïl-ma)
_SYNC_VERB_COLLISIONS = {"kilm", "qilm", "bilm", "gelm", "kalm", "bolm", "turm", "durm", "yulm", "sorm", "korm", "girm", "kirm", "verr", "alir"}
# High-precision curated Old/Middle Turkic & Kipchak/Ottoman irregular reflexes for `diachronic_variants()`
_HISTORICAL_REFLEXES: dict[str, tuple[str, ...]] = {
    "iyi": ("edgü", "eyü", "eygü", "edig"),
    "eyü": ("edgü", "eygü"),
    "su": ("sub", "suw", "suv"),
    "ev": ("eb", "ew"),
    "av": ("ab", "aw"),
    "yer": ("jer", "yär", "yerde", "jerde"),
    "yeşil": ("yaşıl", "jaşıl", "yaşılı"),
    "yıl": ("jıl", "yılı"),
    "yedi": ("yeti", "jeti"),
    "oğul": ("oğlı", "oğulı", "oğulıma", "oğlan"),
    "kan": ("qan", "qanım", "qanımı"),
    "baş": ("baš", "başı", "başım"),
    "kuş": ("quš", "qušča", "kuşu"),
    "göz": ("köz", "közüm", "közi"),
    "gün": ("kün", "küni"),
    "gök": ("kök", "köki"),
    "balık": ("balıq", "balıg"),
    "it": ("ıt", "ıtka", "itig"),
    "almak": ("altı", "altım", "altımız", "alıp", "alır", "aldı"),
    "içmek": ("içip", "içipän", "içti", "içdi", "içer"),
    "ölmek": ("ölti", "öldi", "ölür", "ölüp", "ölteçi"),
    "yemek": ("yedi", "yeti", "yip", "yipän", "yemiş", "jedi"),
    "inci": ("yinçü", "yincü", "incü"),
    "ekmek": ("ötmek", "etmek"),
    "turp": ("turma", "turb", "turub"),
    "tüfek": ("tüwek", "tüvek", "tüfeng", "tüfenk"),
    "biber": ("büber", "püber", "fülfül"),
    "kuzu": ("kozı", "kozu", "kuzı"),
    "gömlek": ("könglek", "könlek", "kömlek"),
    "uyku": ("udıku", "uyhu", "uyuku", "udku"),
    "diz": ("tiz", "tizlig"),
    "direk": ("tirek", "tiregü"),
    "edik": ("etük", "etik"),
    "koru": ("korıg", "korug", "korı"),
    "ark": ("arık", "arıg"),
    "fırın": ("furn", "furun"),
    "leğen": ("lahan", "legen", "leken"),
    "karpuz": ("karbuz", "gharbusa"),
    "keten": ("hetan", "ketan"),
    "fener": ("fanar", "fenar"),
    "sucuk": ("suçuk", "sucug"),
    "bıçak": ("biçek", "pıçak", "biçak"),
    "kapı": ("kapug", "kapıg", "kapu"),
    "demir": ("temür", "demür", "temir"),
    "çekiç": ("çeküç", "çöküç"),
    "kuyruk": ("kudruk", "kuyrug"),
    "ayak": ("adak", "adag", "azag"),
    "kayın": ("kadın", "kayn"),
    "kıyı": ("kıdıg", "kıyıg"),
    "dört": ("tört", "törd"),
    "gönül": ("köngül", "könül"),
    "gümüş": ("kümüş", "kümüs"),
    "gece": ("keçe", "gice", "kice"),
    "yıldız": ("yultuz", "yılduz"),
    "ağaç": ("ıgaç", "yığaç", "agac"),
    "domuz": ("tonguz", "toñuz", "donuz"),
    "deve": ("teve", "tewe", "tevey"),
    "boynuz": ("müngüz", "müyüz", "buynuz"),
    "tavşan": ("tavışgan", "tabışgan", "tawşan"),
    "hısım": ("hısm", "ksim", "hısma"),
    "fındık": ("fenduc", "funduk", "fınduk"),
    "haç": ("ghaç", "hac"),
    "kaltak": ("haltak", "kaltag"),
    "eviç": ("evc", "evci"),
    "falan": ("fülan", "fulan"),
    "safran": ("zafaran", "zaferan"),
    "beygir": ("bargir",),
    "cephane": ("cebehane",),
    "şölen": ("şilan", "şılan"),
    "solucan": ("soğulcan", "sogulcan"),
    "kağnı": ("kanglı",),
    "maytap": ("mehtab", "mehtap"),
    "bedava": ("bad ı heva", "badıheva"),
    "elebaşı": ("il başı", "el başı"),
    "tereyağı": ("kere yağı",),
    "göçebe": ("göçer evlü",),
    "kalbur": ("galbır", "kalbır"),
    "tülbent": ("dulband", "dülbend"),
    "meremet": ("meremmet",),
    "lafazan": ("laf zen", "lafzen"),
    "afitap": ("aftab", "aftap"),
    "tambur": ("tombur", "tanbur"),
    "tıraş": ("traş", "taraş"),
    "karavaş": ("kara baş",),
    "haddizatında": ("hadd i zat*", "haddi zat*"),
    "tarumar": ("tar u mar", "tarü mar"),
    "cibinlik": ("çıbun", "çibin"),
    "yavşak": ("yangşak",),
    "evcimen": ("evcümen",),
    "lombar": ("lunbar",),
    "miço": ("muço",),
    "beyhude": ("bihude",),
    "menent": ("manend",),
    "aşifte": ("aşüfte",),
    "kehribar": ("keh ruba", "kehruba"),
    "sarnıç": ("sarinç",),
}
_OGHUZ_INIT_DEVOICE = {"d": "t", "g": "k", "v": "b", "p": "b"}
_NON_NATIVE_PREFIXES = ("mü", "mu", "te", "ist", "in", "if", "me", "ma")
_SYNC_CODA_VOICE = {"p": "b", "t": "d", "k": "g", "ç": "c"}


def morph_variants(terms):
    """Targeted Turkish/Ottoman morphophonological spelling & inflection variants for bare single-word queries.

    Handles the exact phenomena that otherwise hide existing corpus attestations:
    - Final stop voicing (cezp/cezb, nohut/nohud, mensup/mensub, kiremit/kiremid) + voiced inflections (kiremidi, ebcedi, derbendinde)
    - Arabic epenthetic vowel syncope (devir/devr/devri, ehil/ehl/ehli, hışım/hışm, vakit/vakt/vakti)
    - Ottoman Arabic feminine -et/-at (gıybet/gıybat, haşmet/haşmat)
    - Medial geminate voicing (cüppe/cübbe*)
    - 3sg possessive/izafet -i/-ı on consonant-final nouns >= 5 chars (biber/biberi, server/serveri)
    Exact '=' terms, prefix '*' terms, phrases, and infinitives (-mak/-mek) are left untouched.
    """
    have = {_exact_fold(t) for t in terms}
    added = []

    def _add(cand):
        c = _exact_fold(cand)
        if c and c not in have:
            have.add(c)
            added.append(c)

    for raw in terms:
        t = (raw or "").strip()
        if not t or t.startswith("=") or t.endswith("*") or any(ch.isspace() for ch in t):
            continue
        core = _exact_fold(t)
        if len(core) < 4 or core.endswith(("mak", "mek")):
            continue

        # A. Final stop voicing (len >= 4) + voiced-stem inflections
        last = core[-1]
        if last in FINAL_PAIRS:
            v = core[:-1] + FINAL_PAIRS[last]
            _add(v)
            if last in _VOICELESS_TO_VOICED:
                if len(core) >= 6 or (len(core) == 5 and last in ("p", "t", "ç")):
                    _add(v + "*")
                elif len(core) == 5:
                    for sfx in ("i", "u", "e", "a"):
                        _add(v + sfx)
                elif len(core) == 4 and last in ("p", "t", "ç"):
                    _add(v + "i")
                    _add(v + "a")

        # B. Arabic epenthetic high-vowel drop (devir -> devr/devri, fetih -> feth, hapis -> habs, nakit -> nakd)
        if (
            len(core) in (4, 5)
            and core[-2] in _HIGH_VOWELS
            and core[-1] in _SYNC_FINALS
            and core[-3] not in _TR_VOWELS
            and core[-4] in _TR_VOWELS
        ):
            sync = core[:-2] + core[-1]
            if sync not in _SYNC_VERB_COLLISIONS:
                _add(sync)
                _add(sync + "i")
                _add(sync + "e")
                # Paired coda voicing on syncopated cluster (hapis -> habs, nakit -> nakd, akit -> akd)
                if sync[-1] in _SYNC_CODA_VOICE:
                    _add(sync[:-1] + _SYNC_CODA_VOICE[sync[-1]])
                if len(sync) >= 3 and sync[-2] in _SYNC_CODA_VOICE and sync[-1] in "szlr":
                    _add(sync[:-2] + _SYNC_CODA_VOICE[sync[-2]] + sync[-1])

        # B2. Final -nk -> -ng Ottoman/Persian voicing (renk -> reng, ahenk -> aheng, denk -> deng, cenk -> ceng)
        if len(core) >= 4 and core.endswith("nk"):
            _add(core[:-2] + "ng")

        # C. Ottoman Arabic feminine -et -> -at (gıybet -> gıybat, haşmet -> haşmat)
        if len(core) >= 6 and core.endswith("et"):
            _add(core[:-2] + "at")

        # C2. Ottoman Arabic -iyet -> -iyyet gemination (meziyet -> meziyyet, cinsiyet -> cinsiyyet)
        if len(core) >= 6 and core.endswith("iyet"):
            _add(core[:-4] + "iyyet")
        elif len(core) >= 7 and core.endswith("iyyet"):
            _add(core[:-5] + "iyet")

        # D. Medial geminate & Ottoman cluster voicing (cüppe -> cübbe*, ispat -> isbat, tespit -> tesbit, içtima -> ictima)
        if len(core) >= 5:
            for vl, vd in _GEMINATE_VOICE:
                if vl in core:
                    gv = core.replace(vl, vd)
                    _add(gv)
                    _add(gv + "*")
            for cl_src, cl_dst in _CLUSTER_VOICE:
                if cl_src in core:
                    cv = core.replace(cl_src, cl_dst)
                    _add(cv)
                    if len(cv) >= 6:
                        _add(cv + "*")
                    if len(cv) >= 5 and cv[-1] in _VOICELESS_TO_VOICED:
                        _add(cv[:-1] + _VOICELESS_TO_VOICED[cv[-1]])

        # D2. Ottoman/Persian hyphenated prefix & izafet phrase splitting (exact FTS5 adjacent tokens -> near-zero noise)
        if len(core) >= 5:
            for pfx in _OTT_PREFIX_3:
                if core.startswith(pfx) and len(core) - len(pfx) >= 3:
                    rest = core[len(pfx):]
                    _add(f"{pfx} {rest}")
                    if len(rest) >= 3:
                        _add(f"{pfx} {rest}*")
                    if pfx == "peş":
                        _add(f"piş {rest}")
                        _add(f"piş {rest}*")
                    break
            else:
                for pfx in _OTT_PREFIX_2:
                    min_rest = 3 if pfx == "zi" else 4
                    if core.startswith(pfx) and len(core) - len(pfx) >= min_rest:
                        rest = core[len(pfx):]
                        _add(f"{pfx} {rest}")
                        if len(rest) >= 4:
                            _add(f"{pfx} {rest}*")
                        break

        if len(core) >= 7:
            for split_i in range(3, len(core) - 3):
                if core[split_i] in ("i", "ı", "u", "ü") and core[split_i - 2:split_i] in _IZAFET_CODAS:
                    left, v_mid, right = core[:split_i], core[split_i], core[split_i + 1:]
                    if left[-3] in _TR_VOWELS and len(right) >= 3:
                        _add(f"{left} {v_mid} {right}*")
                        break

        # E. Unambiguous long noun prefix (len >= 7, e.g. istasyon -> istasyon*) & short exact Turkish inflections
        if len(core) >= 7 and last not in _VOICELESS_TO_VOICED:
            _add(core + "*")
        elif len(core) >= 5 and last not in _TR_VOWELS and last not in _VOICELESS_TO_VOICED:
            _add(core + "i")
            if len(core) <= 6:
                _add(core + "ler")
                _add(core + "lar")
                _add(core + "den")
                _add(core + "dan")

    return added


def diachronic_variants(terms, *, max_per_term: int = 16):
    """Disciplined Old/Middle Turkic & Ottoman historical-orthography reflexes for bare queries.

    Complements `morph_variants()` (which stays on by default for modern/Ottoman morphology) by
    generating bounded Turkological sound-law reflexes needed to hit DLT, Kutadgu Bilig, Orkhon,
    Old Uyghur, Codex Cumanicus, and Old Anatolian witnesses:
      0. Curated old forms, each tied to a corpus record (old_forms.py); a verb stem `otur-` counts as `oturmak`
      1. Curated irregular reflexes (iyi->edgü, su->sub/suw, inci->yinçü, tüfek->tüwek, koru->korıg, ...)
      2. Oghuz initial voicing reversal (d-/g-/v-/p- -> t-/k-/b-: diz->tiz, göz->köz, donuk->tonuk, var->bar)
      3. Lost Old/Middle Turkic final -g/-ġ retention on vowel-final stems (sarı->sarıg, diri->tirig, ulu->ulug)
      4. Intervocalic/coda -y- <- Old Turkic -d-/-ḏ- (ayak->adak, kuyruk->kudruk, boy->bod)
      5. Labial high-vowel shifts (-i/-ı <-> -u/-ü: kapı->kapu, demir->temür, çekiç->çeküç, edik->etük)
      6. Medial f/v -> w/b and c <-> ç / d <-> t alternation (sucuk->suçuk, deve->tewe)
      7. Historical conjugated verb forms for -mak/-mek infinitives (gelmek->keldi/kelür/kelip/geldi)
    Exact '=' terms, prefix '*' terms, and multi-word phrases are left untouched.
    """
    existing_sk = {skeleton(t.lstrip("=").rstrip("*")) for t in terms if t and t.strip()}
    have_exact = {_exact_fold(t) for t in terms if t and t.strip()}
    out: list[str] = []

    for raw in terms:
        t = (raw or "").strip()
        if not t or t.startswith("=") or t.endswith("*") or any(ch.isspace() for ch in t):
            continue
        core = _exact_fold(t)
        if core.endswith("-"):
            core = next((core[:-1] + e for e in ("mak", "mek") if old_forms.rows_for(core[:-1] + e)), core)
        if len(core) < 2:
            continue

        term_added: list[str] = []

        def _push(cand: str) -> None:
            if len(term_added) >= max_per_term:
                return
            c = _exact_fold(cand)
            if not c or c in have_exact:
                return
            sk = skeleton(c.rstrip("*"))
            if not sk or sk in existing_sk:
                return
            existing_sk.add(sk)
            have_exact.add(c)
            term_added.append(c)

        # 0. Old forms read against a corpus record
        for form in old_forms.search_forms(core):
            _push(form)

        # 1. Curated irregular & textbook Old/Middle Turkic / Codex Cumanicus reflexes
        for reflex in _HISTORICAL_REFLEXES.get(core, ()):
            _push(reflex)

        # 2. Infinitive -mak / -mek -> bounded historical conjugated forms (both modern & initial-devoiced stems!)
        #    Supports 5-char basic verbs too (almak, içmek, ölmek, yemek) so Old Turkic runic/Uyghur forms are found.
        if len(core) >= 5 and core.endswith(("mak", "mek")):
            stem = core[:-3]
            front = core.endswith("mek")
            stems = [stem]
            if stem[0] in _OGHUZ_INIT_DEVOICE and not stem.startswith(_NON_NATIVE_PREFIXES):
                stems.append(_OGHUZ_INIT_DEVOICE[stem[0]] + stem[1:])
            if stem.startswith("y") and len(stem) >= 2:
                stems.append("j" + stem[1:])
            if len(stem) >= 3 and "y" in stem[1:]:
                stems.append(stem[0] + stem[1:].replace("y", "d", 1))
            sfx_list = ("di", "ti", "tim", "timiz", "ür", "ir", "er", "ip", "üp", "ipän", "miş") if front else ("dı", "tı", "tım", "tımız", "ur", "ır", "ar", "ıp", "up", "ıpan", "mış")
            for st in stems:
                if len(st) < 2:
                    continue
                for sfx in sfx_list:
                    _push(st + sfx)
                if st != stem:
                    _push(st + ("mek" if front else "mak"))
            out.extend(term_added)
            continue

        # Short 3-char final voicing (e.g. taç->tac, bat->bad) + initial voicing reversal
        if len(core) == 3 and core[-1] in _VOICELESS_TO_VOICED:
            _push(core[:-1] + _VOICELESS_TO_VOICED[core[-1]])

        # 3. Oghuz initial voicing reversal (d->t, g->k, v->b, p->b; plus Old Anatolian t->d for len>=4; plus Turcological y->j)
        init_vars: list[str] = [core]
        if len(core) >= 3 and core[0] == "y":
            jv = "j" + core[1:]
            _push(jv)
            init_vars.append(jv)
        if len(core) >= 3 and core[0] in _OGHUZ_INIT_DEVOICE and not core.startswith(_NON_NATIVE_PREFIXES):
            iv = _OGHUZ_INIT_DEVOICE[core[0]] + core[1:]
            _push(iv)
            init_vars.append(iv)
            # Also combine with final stop voicing (dört->törd, dinç->tinc)
            if iv[-1] in _VOICELESS_TO_VOICED and len(iv) >= 4:
                _push(iv[:-1] + _VOICELESS_TO_VOICED[iv[-1]])
        elif len(core) >= 4 and core[0] == "t" and not core.startswith(_NON_NATIVE_PREFIXES):
            iv = "d" + core[1:]
            _push(iv)
            init_vars.append(iv)
            if iv[-1] in _VOICELESS_TO_VOICED:
                _push(iv[:-1] + _VOICELESS_TO_VOICED[iv[-1]])

        # 4. Lost Old/Middle Turkic final -g/-ġ retention on vowel-final words (len >= 4)
        if len(core) >= 4 and core[-1] in ("ı", "i", "u", "ü"):
            for base in init_vars:
                _push(base + "g")
                # Combined labial flip + final -g (kapı->kapug, koru->korıg, diri->tirig)
                if base[-1] in ("ı", "i"):
                    _push(base[:-1] + ("u" if base[-1] == "ı" else "ü") + "g")
                    _push(base[:-1] + ("u" if base[-1] == "ı" else "ü"))
                else:
                    _push(base[:-1] + ("ı" if base[-1] == "u" else "i") + "g")
                    _push(base[:-1] + ("ı" if base[-1] == "u" else "i"))

        # 5. Intervocalic / final -y- <- Old Turkic -d-/-ḏ- (ayak->adak, kuyruk->kudruk, boy->bod)
        if len(core) >= 3 and "y" in core[1:]:
            for base in init_vars[:2]:
                _push(base[0] + base[1:].replace("y", "d", 1))

        # 6. Labial high-vowel shift in non-initial closed syllable (demir->demür/temür, çekiç->çeküç, edik->etük)
        if len(core) >= 4 and core[-1] not in _TR_VOWELS and core[-2] in ("ı", "i", "u", "ü"):
            flip = {"ı": "u", "i": "ü", "u": "ı", "ü": "i"}[core[-2]]
            for base in init_vars:
                _push(base[:-2] + flip + base[-1])
                # Also medial d->t with labial shift (edik->etük)
                if "d" in base[1:-1]:
                    dt = base[0] + base[1:-1].replace("d", "t", 1) + base[-1]
                    _push(dt)
                    _push(dt[:-2] + flip + dt[-1])

        # 7. Intervocalic / coda -f-/-v- -> -w-/-g- (tüfek->tüwek, deve->tewe, övünç->ögünç, pavurya->pağurya) & medial c<->ç
        if len(core) >= 4:
            if "f" in core[1:-1]:
                _push(core[0] + core[1:-1].replace("f", "w", 1) + core[-1])
            if "v" in core[1:]:
                for base in init_vars[:2]:
                    _push(base[0] + base[1:].replace("v", "w", 1))
                    _push(base[0] + base[1:].replace("v", "g", 1))
            if "c" in core[1:-1]:
                _push(core[0] + core[1:-1].replace("c", "ç", 1) + core[-1])
            elif "ç" in core[1:-1]:
                _push(core[0] + core[1:-1].replace("ç", "c", 1) + core[-1])

        # 8. Ottoman/Arabic/Persian historical vowel shifts (len >= 5):
        #    Ce- -> Ci- (hesap->hisab, mesih->misih, mesaha->misaha), Ce- -> Ca- (temaşa->tamaşa, çemen->çaman, nefir->nafir),
        #    final -ah -> -eh (iştah->işteh, siftah->sifteh), Arabic participle -el -> -il (müstakbel->müstakbil).
        if len(core) >= 5:
            if core[0] not in _TR_VOWELS and core[1] == "e":
                ci = core[0] + "i" + core[2:]
                _push(ci)
                if ci[-1] in _VOICELESS_TO_VOICED:
                    _push(ci[:-1] + _VOICELESS_TO_VOICED[ci[-1]])
                # Codex Cumanicus / Persian Ce- -> Ca- (temaşa->tamaşa, çemen->çaman, nefir->nafir)
                if any(v in core[2:] for v in ("a", "e", "i")):
                    ca = core[0] + "a" + core[2:]
                    _push(ca)
                    if "e" in ca[2:]:
                        _push(ca[0] + ca[1:].replace("e", "a"))
            if core.endswith("ah"):
                _push(core[:-2] + "eh")
            if len(core) >= 7 and core.startswith(("müs", "mus", "mü", "mu")) and core.endswith("el"):
                _push(core[:-2] + "il")

        out.extend(term_added)

    return out


# A date known only as a span: the text can be as late as its end, so it ranks there.
RANGE_BASES = ("publication_range", "composition_range")


def _rank_span(h):
    a, b = h.get("date_from"), h.get("date_to")
    if (h.get("manifest") and (h.get("safe_date") or {}).get("layer") == "published"
            and h.get("composed_to") is not None):
        b = h["composed_to"]
    return a, b


def _is_wide_date(h):
    a, b = _rank_span(h)
    if a is None or b is None:
        return False
    return (b - a >= WIDE_SPAN) or (h.get("date_basis") in ("editorial_century", *RANGE_BASES) and b > a)


def _sort_year(h):
    a, b = _rank_span(h)
    if _is_wide_date(h):
        return b
    return a if a is not None else b


def _patterns(terms):
    out = [_Exact(t) for t in _exact_terms(terms)]
    for t in terms:
        if t.startswith("="):
            continue
        sk = re.sub("[" + _APOS + "]", "", skeleton(t.rstrip("*"))).strip()
        if not sk:
            continue
        if " " in sk:
            body = r"[\s\-]+".join(re.escape(part) for part in sk.split())
        else:
            body = re.escape(sk)
        out.append(re.compile(r"(?<!\w)" + body + (r"\w*" if t.endswith("*") else r"(?!\w)")))
    return out


_word_skeleton = functools.lru_cache(maxsize=1 << 17)(skeleton)     # the same words come up in page after page


def forms(row, pats, exclude, fields_hit=None, encoded=False):
    """Matched word forms in the given fields: ([kept forms], [excluded forms]). fields_hit (a set), if given,
    collects the fields in which a kept form was found."""
    kept, dropped = [], []
    for f in row:
        v = row.get(f)
        if not v:
            continue
        v = dehyphen(v)
        mark = ""
        if encoded == "timesefras":         # symbol characters are not word characters: split after decoding
            v, encoded_here, mark = legacy_font.decode(v, encoded), None, " [decoded]"
        else:
            encoded_here = encoded
        for m in re.finditer(r"[\ẁ-ͯ'’ʼˇ˘-]+", v):
            w = m.group(0).strip("-")              # keep apostrophes: kend’ (= kendü) vs kend
            w = re.sub(r"^[\u0600-\u06ff\u0750-\u077f\ufb50-\ufdff\ufe70-\ufeff]+(?=[A-Za-zÀ-ɏḀ-ỿ])", "", w)
            dec_w = legacy_font.decode(w, encoded_here) if encoded_here else w
            sk = _word_skeleton(dec_w) if len(dec_w) <= 48 else skeleton(dec_w)   # form reported as stored
            skj = re.sub("[" + _APOS + "]", "", sk)  # meş’ûm matches the term meşum
            wl = _exact_fold(dec_w)
            if not any(p.search(sk) or p.search(skj) or (getattr(p, "exact", False) and p.rx.search(wl)) for p in pats):
                # multi-word / phrase terms: fall back to the skeleton of the whole field
                continue
            if exclude and (exclude.search(w) or exclude.search(sk)):
                dropped.append(w + mark)
            else:
                kept.append(w + mark)
                if fields_hit is not None:
                    fields_hit.add(f)
    if not kept and not dropped:
        for f in row:
            sk = skeleton(legacy_font.decode(row.get(f), encoded) if encoded else (row.get(f) or ""))
            if any(p.search(sk) for p in pats):      # phrase term: report the phrase itself
                kept.append("(phrase)")
                if fields_hit is not None:
                    fields_hit.add(f)
    return list(dict.fromkeys(kept)), list(dict.fromkeys(dropped))


def _context(row, form, width=70):
    for f in FIELDS:
        v = row.get(f) or ""
        i = v.find(form) if form and not form.startswith("(") else -1
        if i >= 0:
            return f, v[max(0, i - width):i + len(form) + width].replace("\n", " / ")
    for f in FIELDS:
        if row.get(f):
            return f, row[f][:2 * width].replace("\n", " / ")
    return None, ""


def _sort_key(h):
    d = _sort_year(h)
    return (d is None, d if d is not None else 0, DB.rank(h["date_basis"]), h["source_id"], h.get("seq") or 0, h["record_id"])


def _all_meta(src, row, fields, kept):
    """True if every occurrence of every kept form (in the fields where it was found) is modern metalanguage."""
    seen = False
    for f in fields:
        v = dehyphen(row.get(f) or "")
        for form in kept:
            k = form.replace(" [decoded]", "").replace(" (derived)", "")
            if not k or k.startswith("("):
                return False
            i = v.find(k)
            while i >= 0:
                seen = True
                if not metalang.hit_is_metalanguage(src, v, i, i + len(k))[0]:
                    return False
                i = v.find(k, i + 1)
    return seen


_KAB_LEAF = re.compile(r":leaf(\d+)$")
_KAB_HEAD_GLOSS = re.compile(
    r"^\W{0,3}[a-zâîûöüğıçşğqŋw][^\s.:\n]{0,34}(?:\s+[a-zâîûöüğıçşğqŋw(][^\s.:\n]{0,24}){0,2}\.\s+(?=\S)"
)
_KAB_MODERN_CUE = re.compile(r"\b(?:sözcük\w*|anlam\w*|kullanılır|kullanılan|demektir|denir|ifade\w*|biçim\w*)\b", re.I)
_KAB_ONLY_HEAD = re.compile(r"^\W{0,2}[a-zâîûöüğıçşğqŋw'. -]{2,35}\.\s*$")
_KAB_VERB_FORMS = re.compile(r"^[a-zâîûöüğıçşğqŋw' -]+,\s*[a-zâîûöüğıçşğqŋw' -]+\.?\s*$")
_KAB_VERSE_INTRO = re.compile(r"Şu\s+(?:dizelerde|dörtlükte|parçada|atasözünde|beyitte)", re.I)
_KAB_KARAKHANID_MARK = re.compile(r"[qŋwâîû]")


_KAB_SENT_END = re.compile(r"[.!?…\"”)\]]\s*$")


def _kabalci_line_is_tr_prose(line: str) -> bool:
    s = line.strip()
    if not s:
        return False
    if ":" in s:
        return True
    if _KAB_HEAD_GLOSS.match(s):
        return True
    if s[0].isupper() or s[0] in '“"([‘':
        return True
    return False


def _kabalci_in_tr_continuation(prev_lines: list[str]) -> bool:
    """True if the line immediately following `prev_lines` continues a modern Turkish gloss/translation paragraph."""
    for idx in range(len(prev_lines) - 1, max(-1, len(prev_lines) - 8), -1):
        p = prev_lines[idx]
        if _KAB_VERSE_INTRO.search(p):
            return False
        if _KAB_ONLY_HEAD.match(p) or _KAB_VERB_FORMS.match(p):
            return False
        if _kabalci_line_is_tr_prose(p):
            return True
    return False


def _kabalci_hit_is_translation(text: str, start: int, end: int) -> bool:
    """True if text[start:end] in dlt_kabalci:divan sits in a modern Turkish translation/gloss rather than a
    Karakhanid headword, example phrase, or Karakhanid verse line."""
    ls = text.rfind("\n", 0, start) + 1
    le = text.find("\n", end)
    if le < 0:
        le = len(text)
    line = text[ls:le]
    col = start - ls
    prev_lines = [ln.strip() for ln in text[:ls].splitlines() if ln.strip()]
    prev = prev_lines[-1] if prev_lines else ""
    # 0. Unfinished modern Turkish gloss/translation sentence wrapping from the immediately preceding line
    #    (e.g. "yüt. Kışın ... öldüren\nfelaket." or "... anlat-\nmak için de bu sözcük kullanılır - ...: ...").
    if prev and not _KAB_VERSE_INTRO.search(prev) and not _KAB_SENT_END.search(prev):
        if _kabalci_line_is_tr_prose(prev) or _kabalci_in_tr_continuation(prev_lines):
            return True
    # 1. Right side of 'karakhanid example: Modern Turkish translation'
    colon = line.find(":")
    if colon >= 0 and col > colon:
        return True
    # 2. Inside parenthetical/bracketed/quoted modern Turkish translation (even spanning lines)
    ctx_before = text[max(0, start - 200):start]
    for op, cl in (("(", ")"), ("[", "]"), ("“", "”")):
        p_op = ctx_before.rfind(op)
        if p_op >= 0 and ctx_before.find(cl, p_op) < 0:
            return True
    # 3. After 'headword. Modern Turkish gloss'
    mg = _KAB_HEAD_GLOSS.match(line)
    if mg and col >= mg.end():
        return True
    if mg and col < mg.end():
        return False
    # 4. Left side of ':' is Karakhanid ONLY if it looks like an example phrase (no preceding Turkish sentence/quote)
    if colon >= 0 and col < colon:
        left = line[:colon].lstrip()
        if left and left[0] not in '“"([‘' and ". " not in left and " - " not in left and not _KAB_HEAD_GLOSS.match(left):
            return False
        return True
    # 5. Standalone Karakhanid headword or 'aorist, infinitive.' line
    s = line.strip()
    if _KAB_ONLY_HEAD.match(s) or _KAB_VERB_FORMS.match(s):
        return False
    # 6. Capitalized Turkish prose / translation line (e.g. 'Burada ima edilen şey', 'Dedim ona aldanma')
    if s and (s[0].isupper() or s[0] in '“"([‘'):
        return True
    # 7. Lowercase continuation line inside a multi-line gloss/translation paragraph (or wrapped from previous page)
    if _kabalci_in_tr_continuation(prev_lines):
        return True
    if _KAB_MODERN_CUE.search(line):
        return True
    # 8. Fallback to metalanguage classifier around the hit
    if metalang.hit_is_metalanguage("dlt_kabalci", text, start, end)[0]:
        return True
    return False


def _all_kabalci_translation(record_id: str, row: dict, fields: list[str], kept: list[str]) -> bool:
    """True if every occurrence of every kept form in a dlt_kabalci:divan record is modern Turkish translation/gloss."""
    m = _KAB_LEAF.search(record_id or "")
    if m:
        leaf = int(m.group(1))
        lo, hi = KABALCI_DICT_LEAVES
        if leaf < lo or leaf > hi:
            return True
    seen = False
    for f in fields:
        v = dehyphen(row.get(f) or "")
        for form in kept:
            k = form.replace(" [decoded]", "").replace(" (derived)", "")
            if not k or k.startswith("("):
                return False
            i = v.find(k)
            while i >= 0:
                seen = True
                if not _kabalci_hit_is_translation(v, i, i + len(k)):
                    return False
                i = v.find(k, i + 1)
    return seen


def _exact_fts_query(exact_terms: list[str]) -> str:
    """FTS5 query for '=' exact terms, adding Turkish 'İ'-initial variants because unicode61 remove_diacritics 0
    does not fold U+0130 ('İ') to 'i'."""
    parts, seen = [], set()
    for t in exact_terms:
        star = "*" if t.endswith("*") else ""
        raw = t[1:].rstrip("*").replace('"', "")
        if not raw:
            continue
        cands = [raw]
        folded = _exact_fold(raw)
        if folded != raw:
            cands.append(folded)
        if folded.startswith("i"):
            cands.append("İ" + folded[1:])
        for c in cands:
            tok = f'"{c}"{star}'
            if tok not in seen:
                seen.add(tok)
                parts.append(tok)
    return " OR ".join(parts)


METALANG_BUCKETS = {"Old Turkic runic", "Old Uyghur", "Karakhanid", "Khwarezm/Kipchak", "Old Anatolian", "Ottoman"}


def timeline(terms, exclude=None, top=5, undated_examples=3, con=None, include_translations=False,
             include_metalang=False, variants=True):
    cons = [("base", con)] if con is not None else connections()
    terms, notes = split_terms(list(terms))
    added = final_variants(terms) if variants else []
    asked, terms = terms, terms + added
    q = " OR ".join(x for x in (term(t) for t in terms if not t.startswith("=")) if x)
    exact = _exact_terms(terms)
    if not q and not exact:
        raise SystemExit("no usable search term")
    ex = re.compile(exclude, re.I) if exclude else None
    pats = _patterns(terms)
    cols = ["rowid", "record_id", "source_id", "work_id", "title", "locator", "seq", "unit_type", "language", "script",
            "date_text", "date_from", "date_to", "date_basis", "extra_cur", "ref"]
    sql = ("SELECT r.rowid, r.record_id, r.source_id, r.work_id, w.title, r.locator, r.seq, r.unit_type, r.language, "
           "r.script, r.date_text, r.date_from, r.date_to, r.date_basis, "
           "CASE WHEN r.date_basis IS NULL AND (r.date_from IS NOT NULL OR r.date_to IS NOT NULL) "
           "     THEN json_extract(r.extra, '$.date_curation') END, "
           "CASE WHEN r.date_basis IS NULL AND r.source_id IN ('kaikki','kaikki_donor') THEN json_extract(r.extra, '$.ref') END "
           "FROM n.records_norm x JOIN records r ON r.rowid = x.rowid LEFT JOIN works w ON w.work_id = r.work_id "
           "WHERE x.sk MATCH ?")
    hits = []
    for ci, (label, c) in enumerate(cons):     # each corpus file separately: rowids are unique only within a file
        hs = [dict(zip(cols, r), _ci=ci, corpus=label) for r in c.execute(sql, [q])] if q else []
        if exact:                          # exact-character terms through records_fts (remove_diacritics 0)
            fq = _exact_fts_query(exact)
            seen = {h["rowid"] for h in hs}
            xsql = sql.replace("FROM n.records_norm x JOIN records r ON r.rowid = x.rowid",
                               "FROM records_fts x JOIN records r ON r.rowid = x.rowid").replace("x.sk MATCH ?", "records_fts MATCH ?")
            for r in c.execute(xsql, [fq]):
                h = dict(zip(cols, r), _ci=ci, corpus=label)
                if h["rowid"] not in seen:
                    seen.add(h["rowid"])
                    hs.append(h)
            # Legacy-font records are indexed decoded only in records_norm, never in records_fts; pull candidates
            # from records_norm restricted to font-encoded records so forms() can exact-match the decoded text.
            eq = " OR ".join(x for x in (term(t[1:]) for t in exact) if x)
            if eq:
                fe_sql = sql + " AND (r.extra LIKE '%font_encoded%' OR r.extra LIKE '%dts_2016.derive_cyrillic%')"
                for r in c.execute(fe_sql, [eq]):
                    h = dict(zip(cols, r), _ci=ci, corpus=label)
                    if h["rowid"] not in seen:
                        seen.add(h["rowid"])
                        hs.append(h)
        hits += hs
    from kamcorpus.research import blind
    hits = [h for h in hits if not blind.hidden(h["source_id"], h["work_id"], h["unit_type"])]
    from kamcorpus import manifest as MF
    by = {b: [] for b in BUCKETS + [OTHER]}
    zone_set_aside = {}
    translation_only = {}
    for i, h in enumerate(hits):
        if i % 1000 == 0:
            time_limit.check()
        lay = MF.layers_for(h["record_id"], h["work_id"], h["source_id"])   # a source manifest, if one covers it
        if lay:
            if not lay.zone_is_text:                       # editor's prose, index, apparatus: not an attestation
                b0 = lay.bucket or bucket(h["source_id"], h["work_id"], h["language"], h["unit_type"], h["script"])
                zone_set_aside[b0] = zone_set_aside.get(b0, 0) + 1
                continue
            h.update(lay.timeline_fields())
        elif h["date_basis"] is None and (h["date_from"] is not None or h["date_to"] is not None):
            h["date_basis"], _ = DB.classify(dict(h, cur=h["extra_cur"]))
            h["date_basis_computed"] = True
        b = (lay.bucket if lay and lay.bucket else
             bucket(h["source_id"], h["work_id"], h["language"], h["unit_type"], h["script"]))
        if not include_translations and h.get("work_id") in TRANSLATION_WORKS:
            translation_only[b] = translation_only.get(b, 0) + 1
            continue
        by[b].append(h)

    fcols = ", ".join(FIELDS)
    runic_sqls = []
    for _, c in cons:
        has_runic = c.execute("SELECT 1 FROM sqlite_master WHERE name='runic_unicode'").fetchone()
        runic_sqls.append("(SELECT u.unicode FROM runic_unicode u WHERE u.record_id = records.record_id)" if has_runic
                          else "NULL")
    meta_set_aside = {}

    def full(h, b=None):
        """The record with its matched forms, or None if it is a false hit (all forms excluded, or the form occurs
        only in a translation/gloss field and include_translations is off)."""
        ci = h["_ci"]
        r = cons[ci][1].execute(f"SELECT {fcols}, extra, {runic_sqls[ci]} FROM records WHERE rowid = ?",
                                (h["rowid"],)).fetchone()
        row = dict(zip(FIELDS, r[:len(FIELDS)]))
        if blind.active() and "etymology" in row:
            row["etymology"] = None                  # blind mode: never match or show etymology fields
        if font_typed.is_typed(h["script"], row["original_script"]):
            row["original_script"] = None            # keys of a font, no words; the signs are matched as a derived layer
        fh = set()
        enc = legacy_font.is_encoded(r[-2])
        kept, dropped = forms(row, pats, ex, fh, encoded=enc)
        if not kept and not dropped:
            der = " ".join(derived_text(r[-2], r[-1]))
            if der.strip():
                kept, dropped = forms({"derived": der}, pats, ex, fh)
                kept = [k + " (derived)" for k in kept] or ([] if (dropped or not q) else ["(derived layer)"])
        h = {k: v for k, v in h.items() if k not in ("rowid", "extra_cur", "ref", "_ci")}
        h["forms"], h["excluded_forms"], h["match_fields"] = kept, dropped, sorted(fh)
        a0, b0 = _rank_span(h)
        if _is_wide_date(h):
            h["date_flags"] = list(h.get("date_flags") or []) + [
                f"wide date {a0}–{b0}: ranked at {b0}, not firmly earlier than records dated inside the range"]
        if enc:
            h["font_encoded"] = enc
        h["hit_field"], h["context"] = _context(row, kept[0] if kept else (dropped[0] if dropped else ""))
        if kept and fh and fh <= TRANSLATION_FIELDS and not include_translations:
            translation_only[b] = translation_only.get(b, 0) + 1
            return None
        if (kept and not include_translations and h.get("work_id") == KABALCI_WORK
                and _all_kabalci_translation(h["record_id"], row, sorted(fh), kept)):
            translation_only[b] = translation_only.get(b, 0) + 1
            return None
        if kept and not include_metalang and h.get("unit_type") == "study_page":
            meta_set_aside[b] = meta_set_aside.get(b, 0) + 1     # a thesis's study chapter quoting its text
            return None
        if (kept and not include_metalang and b in METALANG_BUCKETS and fh and not (fh & {"derived"})
                and _all_meta(h["source_id"], row, sorted(fh), kept)):
            meta_set_aside[b] = meta_set_aside.get(b, 0) + 1     # editor's Turkish / European metalanguage
            return None
        roles = LAYER_ROLES.get(h.get("work_id") or "")
        if kept and roles and r[-2]:
            try:
                layers = json.loads(r[-2]).get("layers") or []
            except ValueError:
                layers = []
            hit = set()
            for i, lay in enumerate(layers):
                if i < len(roles) and isinstance(lay, str):
                    k2, _ = forms({"layer": lay}, pats, ex, None, encoded=enc)
                    if k2:
                        hit.add(roles[i])
            h["layers_matched"] = sorted(hit)
            if hit and not hit & TURKIC_LAYERS and not include_translations:
                translation_only[b] = translation_only.get(b, 0) + 1     # counted with translation-only hits
                return None
        return h if kept else None

    out = {"terms": asked, "variants": added, "notes": notes, "exclude": exclude, "query": q,
           "exact_query": " OR ".join(t[1:] for t in exact), "hits": len(hits), "buckets": {}}
    if not hits and any(any(ch.isspace() for ch in t) for t in asked):
        notes.append("no hits, and a term contains a space, so it was searched as one phrase. "
                     "Pass each form as its own argument (quote a shell variable's words separately).")
    for b, hs in by.items():
        dated = sorted((h for h in hs if h["date_from"] is not None or h["date_to"] is not None), key=_sort_key)
        undated = [h for h in hs if h["date_from"] is None and h["date_to"] is None]
        earliest, checked, dropped_n = [], 0, 0
        per_basis = {}
        bases_present = {h["date_basis"] for h in dated}
        for h in dated:                                   # walk in date order, reading only what is still needed
            if len(earliest) >= top and h["date_basis"] in per_basis:
                continue
            if checked >= MAX_READ:
                break
            f = full(h, b)
            checked += 1
            if f is None:
                dropped_n += 1
                continue
            if len(earliest) < top:
                earliest.append(f)
            per_basis.setdefault(f["date_basis"], f)
            if len(earliest) >= top and set(per_basis) >= bases_present:
                break
        # dating frontier: walking forward in time, each record whose basis is stronger than every earlier one
        # (first = absolute earliest, last = earliest record with the strongest basis in the bucket)
        frontier = []
        for f in sorted(per_basis.values(), key=_sort_key):
            if not frontier or DB.rank(f["date_basis"]) < DB.rank(frontier[-1]["date_basis"]):
                frontier.append(f)
        strongest = frontier[-1] if frontier else None
        ud = []
        for h in sorted(undated, key=lambda x: (x["source_id"], x["work_id"] or "", x["seq"] or 0)):
            if len(ud) >= undated_examples:
                break
            f = full(h, b)
            if f:
                ud.append(f)
        if not hs:
            continue
        out["buckets"][b] = {"hits": len(hs), "dated": len(dated), "undated": len(undated),
                             "excluded_among_checked": dropped_n, "translation_only": translation_only.get(b, 0),
                             "metalanguage": meta_set_aside.get(b, 0),
                             "non_text_zone": zone_set_aside.get(b, 0),
                             "earliest": earliest, "strongest_basis": strongest,
                             "frontier": frontier,
                             "earliest_per_basis": dict(sorted(per_basis.items(), key=lambda kv: DB.rank(kv[0]))),
                             "undated_examples": ud}
    return out


def _date(h):
    a, b = h["date_from"], h["date_to"]
    return f"{a if a is not None else '?'}–{b if b is not None else '?'}" if a != b else str(a)


def _line(h, w=90):
    t = (h.get("title") or h["work_id"] or "")[:60]
    lay = h.get("layers")
    lay_line = (f"{'':12}layers: {lay}\n" if lay else "")
    flags = "".join(f"{'':12}! {f}\n" for f in h.get("date_flags") or [])
    return (f"{_date(h):>11} {h['date_basis'] or '-':17} `{h['record_id']}`"
            + (" [workspace]" if h.get("corpus") == "workspace" else "") + "\n"
            f"{'':12}{(h['date_text'] or '')[:w]}\n" + lay_line + flags +
            f"{'':12}{t} | {h['locator']} | form {', '.join(h['forms'])}\n"
            f"{'':12}> {h['context'][:2 * w]}")


def render(out):
    shown = " ".join(repr(t) if any(ch.isspace() for ch in t) else t for t in out["terms"])
    lines = [f"# timeline: {shown}" + (f"  (exclude /{out['exclude']}/)" if out['exclude'] else "")]
    if out.get("variants"):
        lines.append(f"also searched (final-consonant variants; --no-variants to turn off): {' '.join(out['variants'])}")
    lines += [f"note: {n}" for n in out.get("notes") or []]
    qs = "; ".join(x for x in (out["query"] and f"skeleton {out['query']}",
                               out.get("exact_query") and f"exact {out['exact_query']}") if x)
    lines += [f"{out['hits']} hits ({qs})", ""]
    rows = []
    for b in BUCKETS + [OTHER]:
        d = out["buckets"].get(b)
        if not d:
            if b != OTHER:
                lines += [f"## {b}: no hits", ""]
            continue
        lines.append(f"## {b}: {d['hits']} hits, {d['dated']} dated, {d['undated']} undated"
                     + (f"; {d['excluded_among_checked']} dropped among those read" if d['excluded_among_checked'] else "")
                     + (f" ({d['translation_only']} matched only in a translation/gloss or a non-Turkic layer)" if d.get('translation_only') else "")
                     + (f" ({d['metalanguage']} only in an editor's Turkish or a European language)" if d.get('metalanguage') else "")
                     + (f" ({d['non_text_zone']} in an editor's introduction, index or apparatus, by manifest)" if d.get('non_text_zone') else ""))
        if b == OTHER:
            lines += ["(secondary literature / unbucketed; not ranked)", ""]
            continue
        if d["earliest"]:
            lines.append("earliest (date_from, then basis rank):")
            lines += [f"{i:>2}. " + _line(h) for i, h in enumerate(d["earliest"], 1)]
        s = d["strongest_basis"]
        if s:
            same = d["earliest"] and s["record_id"] == d["earliest"][0]["record_id"]
            lines.append(f"strongest basis ({s['date_basis']}){' = the absolute earliest' if same else ''}:")
            if not same:
                lines.append("    " + _line(s))
        fr = d["frontier"]
        if len(fr) > 2:
            lines.append("dating frontier (each earlier than any stronger-basis record): "
                         + "; ".join(f"{_date(v)} {v['date_basis']} `{v['record_id']}`" for v in fr))
        pb = d["earliest_per_basis"]
        if len(pb) > 1:
            lines.append("earliest per basis: " + "; ".join(f"{k} {_date(v)} `{v['record_id']}`" for k, v in pb.items()))
        for h in d["undated_examples"]:
            lines.append(f"    undated: `{h['record_id']}` | {(h.get('title') or h['work_id'] or '')[:50]} | "
                         f"form {', '.join(h['forms'])} | > {h['context'][:100]}")
        lines.append("")
        for i, h in enumerate(fr):
            note = ("absolute earliest = strongest basis" if len(fr) == 1 else
                    "absolute earliest (weaker basis)" if i == 0 else
                    "strongest basis" if i == len(fr) - 1 else "earlier than any stronger-basis record")
            rows.append((b, h, note))
    lines += ["## Draft: Form through periods", "| Period | Form | Record | Date | Basis | Note |", "|---|---|---|---|---|---|"]
    for b, h, note in rows:
        lines.append(f"| {b} | {', '.join(h['forms'][:4])} | {h['record_id'].replace('|', chr(92) + '|')} | "
                     f"{(h['date_text'] or '')[:60].replace('|', '/')} ({_date(h)}) | {h['date_basis']} | {note} |")
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("terms", nargs="+")
    ap.add_argument("--exclude", help="regex of word forms to drop (e.g. 'kendü|kentir')")
    ap.add_argument("--top", type=int, default=5)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--include-translations", action="store_true",
                    help="rank records whose form occurs only in a translation/gloss field")
    ap.add_argument("--include-metalang", action="store_true",
                    help="rank hits that occur only in an editor's modern Turkish or in French/German/English text")
    ap.add_argument("--no-variants", action="store_true",
                    help=f"don't add final-consonant variants (k/g, p/b, t/d, ç/c) of terms of {VARIANT_MIN}+ letters")
    a = ap.parse_args()
    out = timeline(a.terms, a.exclude, a.top, include_translations=a.include_translations,
                   include_metalang=a.include_metalang, variants=not a.no_variants)
    print(json.dumps(out, ensure_ascii=False, indent=1) if a.json else render(out))


if __name__ == "__main__":
    sys.exit(main())
