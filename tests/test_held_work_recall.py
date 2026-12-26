"""Recall in works Kam already holds: pointed Arabic queries, Western loans in the lexicon, old written forms."""
from __future__ import annotations

import importlib.util
import json
import re
import sqlite3
from pathlib import Path

import pytest

from kamcorpus.phase2 import old_forms
from kamcorpus.phase2 import ottoman_arabic as ota
from kamcorpus.phase2 import search as ksearch
from kamcorpus.phase2 import timeline as ktimeline
from kamplatform import corpus_bridge as bridge

ROOT = Path(__file__).resolve().parents[1]
CORPUS = ROOT / "corpus" / "corpus.sqlite"
OVERLAY = ROOT / "corpus" / "overlay.sqlite"

needs_corpus = pytest.mark.skipif(not CORPUS.exists(), reason="corpus.sqlite is not on this machine")
needs_overlay = pytest.mark.skipif(not (CORPUS.exists() and OVERLAY.exists()), reason="the overlay is not on this machine")
needs_lexicon = pytest.mark.skipif(not ota.LEXICON_DEFAULT_PATH.exists(), reason="the lexicon is not on this machine")

_BUILDER = ROOT / "tools" / "build_ottoman_arabic_lexicon.py"
if not _BUILDER.exists():
    pytest.skip("the lexicon builder is not on this machine", allow_module_level=True)
_spec = importlib.util.spec_from_file_location("build_ottoman_arabic_lexicon", _BUILDER)
assert _spec and _spec.loader
builder = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(builder)


# ---------------------------------------------------------------- 1. Pointed and stretched Arabic queries

@pytest.mark.parametrize(("pointed", "plain"), [
    ("غَضَبْ", "غضب"), ("قَلَم", "قلم"), ("كِتَابٌ", "كتاب"), ("مُدَّة", "مدة"), ("رَحْمٰن", "رحمن"), ("مـوتور", "موتور"), ("می‌خانه", "میخانه"),
])
def test_marks_and_tatweel_come_off(pointed: str, plain: str) -> None:
    assert ota.without_pointing(pointed) == plain
    twins = ota.arabic_script_twins(pointed)
    assert twins[0] == pointed and plain in twins and len(twins) == len(set(twins))


def test_letters_are_not_marks() -> None:
    # The madda and the hamza seats are letters, also when they are typed as a base letter and a combining sign
    for word in ("آب", "مؤمن", "رئیس", "أمر"):
        assert ota.without_pointing(word) == word
    assert ota.without_pointing("ا\u0653ب") == "آب" and ota.without_pointing("ي\u0654") == "ئ"


def test_plain_queries_expand_as_before() -> None:
    assert ota.arabic_script_twins("كتاب") == ["كتاب", "کتاب"]
    assert ota.arabic_script_twins("غضب") == ["غضب"]
    assert ota.arabic_script_twins("kitap") == [] and ota.arabic_script_twins("") == []


def test_exact_and_prefix_terms_keep_their_operator() -> None:
    assert "غضب" in ota.expand_arabic_script_terms(["غَضَبْ"])
    assert "غضب*" in ota.expand_arabic_script_terms(["غَضَب*"])
    exact = ota.expand_arabic_script_terms(["=كِتَاب"])
    assert exact and all(t.startswith("=") and ota.without_pointing(t) != t for t in exact)      # "=" asks for these very marks
    assert ota.expand_arabic_script_terms(["=كتاب"]) == ["=کتاب"]


@needs_corpus
@pytest.mark.parametrize(("pointed", "plain"), [("غَضَبْ", "غضب"), ("قَلَم", "قلم"), ("كِتَابٌ", "كتاب")])
def test_pointed_query_finds_the_plain_headword(pointed: str, plain: str) -> None:
    def ids(q: str) -> set[str]:
        return {h["record_id"] for h in bridge.search_corpus([q], source="steingass_tb", limit=50, include_counts=False)["hits"]}

    assert ids(plain) and ids(plain) <= ids(pointed)


# ---------------------------------------------------------------- 2. Reading loans from the printed dictionaries

@pytest.mark.parametrize(("word", "spelling"), [
    ("morfin", "مورفین"), ("protokol", "پروتوقول"), ("klinik", "قلینق"), ("striknin", "استریکنین"), ("jüri", "ژوری"), ("otokrat", "اوتوقرات"),
])
def test_loan_spelling_reads_the_printed_forms(word: str, spelling: str) -> None:
    assert builder._loan_spelling(word, full=False).fullmatch(spelling)


@pytest.mark.parametrize(("word", "spelling"), [
    ("bilet", "پیلیت"),             # a misread letter
    ("morfin", "مرفین"),            # a rounded vowel is always written
    ("fino", "فین"),                # so is a last vowel
    ("klorit", "قلورات"),           # chlorate
    ("metal", "مطالع"),
])
def test_loan_spelling_refuses_other_words(word: str, spelling: str) -> None:
    assert not builder._loan_spelling(word, full=False).fullmatch(spelling)


def test_loan_spelling_can_ask_for_every_vowel() -> None:
    assert builder._loan_spelling("silikat", full=False).fullmatch("سلیکات")
    assert not builder._loan_spelling("silikat", full=True).fullmatch("سلیکات")


def test_a_miscounted_dot_makes_another_word() -> None:
    same = builder._undotted
    # A page of Takvim-i Vekayi prints chlorine and the OCR reads فلور; in the Lehce its فورغون is the kuzgun of a flower name
    assert same("فلور") == same("قلور") and same("فورغون") == same("قوزغون") and same("غریپ") == same("غریب")
    assert same("تانن") != same("یاین") and same("باریت") != same("یارین")
    base, over = _toy_databases()
    lex = {"murkin": ["مورقین"]}
    assert builder.add_western_loans(lex, base, over) == []


def test_a_loan_sounds_like_its_source() -> None:
    for word, european in (("enflasyon", "inflation"), ("fizyonomi", "physionomie"), ("morfin", "morphine"), ("kondüktör", "conducteur")):
        assert builder._sounds_like(word, builder._bare(european)) >= 0.78, word
    for word, european in (("ordu", "armée"), ("göz", "oculaire")):
        assert builder._sounds_like(word, builder._bare(european)) < 0.78, word


def _toy_databases() -> tuple[sqlite3.Connection, sqlite3.Connection]:
    base, over = sqlite3.connect(":memory:"), sqlite3.connect(":memory:")
    base.execute("CREATE TABLE records (record_id, source_id, language, headword, etymology, body, original_script)")
    over.execute("CREATE TABLE records (record_id, source_id, work_id, seq, body, original_script)")
    for word, etymology in (("morfin", "Borrowed from French morphine."), ("klorit", "From French chlorite."), ("dijital", "From English digital."),
                            ("atropin", "From French atropine."), ("grip", "From French grippe.")):
        base.execute("INSERT INTO records VALUES (?, 'kaikki', 'Turkish', ?, ?, '', '')", (word, word, etymology))
    base.execute("INSERT INTO records VALUES ('lane:1', 'lane', 'Arabic', 'x', '', 'غریپ', '')")
    page = "Morphine s. f. مورفین\n\nChlorate s. m. قلوریت\n\nDigital adj. دیژیتال\n\nAtropine s. f. بر نوع زهر\n\nGrippe s. f. غریپ\n"
    over.execute("INSERT INTO records VALUES ('tib:1', 'reocr_ia', ?, 1, ?, '')", (builder._MEDICAL, page))
    return base, over


def test_only_the_same_european_word_makes_a_pair() -> None:
    base, over = _toy_databases()
    lex: dict[str, list[str]] = {"kalem": ["قلم"]}
    added = builder.add_western_loans(lex, base, over)
    assert added == [("morfin", "مورفین", builder._bare("morphine"), "tib:1")]
    # chlorate is not klorit, digital is the plant here, atropine is only explained, and غریپ also stands in Lane
    assert lex == {"kalem": ["قلم"], "morfin": ["مورفین"]}


def test_a_spelling_with_an_owner_is_not_shared() -> None:
    base, over = _toy_databases()
    lex = {"marfin": ["مورفین"]}
    assert builder.add_western_loans(lex, base, over) == [] and lex == {"marfin": ["مورفین"]}


# ---------------------------------------------------------------- 3. The shipped lexicon

@needs_lexicon
def test_lexicon_has_the_new_loans_and_not_the_traps() -> None:
    lex = json.loads(ota.LEXICON_DEFAULT_PATH.read_text(encoding="utf-8"))
    for word, form in (("morfin", "مورفین"), ("protokol", "پروتوقول"), ("kaptan", "قاپتان"), ("otomatik", "اوتوماتیک"), ("apandisit", "آپاندیسیت")):
        assert form in lex[word], word
    assert "دیژیتال" not in lex.get("dijital", []) and "نوروز" not in lex.get("nevroz", [])
    assert "پیلیت" not in lex.get("bilet", []) and {("dijital", "digital"), ("spor", "spor")} <= builder._OTHER_WORD
    for word in ("flor", "furgon", "grip", "kamelya", "buji"):
        assert word not in lex, word
    assert lex["kalem"] and lex["kitap"]                                     # the older entries are still there
    assert all(0 < len(forms) == len(set(forms)) for forms in lex.values())


@needs_overlay
@needs_lexicon
@pytest.mark.parametrize(("word", "work", "spelling"), [
    ("protokol", "reocr_ia:toven_1924", "پروتوقول"),
    ("otomatik", "reocr_ia:toven_1924", "اوتوماتیک"),
    ("morfin", "reocr_ia:lugat_tibbiye_1873", "مورفین"),
])
def test_a_latin_query_opens_the_ottoman_page(word: str, work: str, spelling: str) -> None:
    hits = bridge.search_corpus([word], work_id=work, historical=True, limit=20, include_counts=False)["hits"]
    assert hits and all(h["work_id"] == work for h in hits)
    with sqlite3.connect(f"file:{OVERLAY}?mode=ro", uri=True) as con:
        pages = [con.execute("SELECT body FROM records WHERE record_id = ?", (h["record_id"],)).fetchone()[0] for h in hits]
    assert any(spelling in p for p in pages)


# ---------------------------------------------------------------- 4. Old written forms

NEW_FORMS = {
    "argaç": "arkag", "bağırtlak": "bagırlak", "belli": "belgülüg", "cümbüş": "cünbiş", "dirsek": "tirsgek", "eye": "eyegü", "hakan": "kagan",
    "hatun": "katun", "ikiz": "ikkiz", "kavga": "gavga", "susak": "susgak", "tuğra": "tugrag", "yaya": "yadag",
}


def test_new_old_forms_widen_the_search() -> None:
    for modern, old in NEW_FORMS.items():
        assert old in old_forms.search_forms(modern) and old in ktimeline.diachronic_variants([modern]), modern


def test_forms_that_meet_another_word_stay_out() -> None:
    """Each of these had more than about 2% of its hits in another word when it was tried on the whole corpus."""
    kept = {ksearch.skeleton(f) for r in old_forms.ROWS for f in r.search}
    for form, other in {"törü": "toru", "töpü": "topu", "aşru": "asru", "ortuk": "örtük", "devat": "devata", "bürge": "German Bürge",
                        "kurşag": "kursag 'crop'", "topulgak": "'colic'", "seksün": "şeksun", "munar": "munār", "cüft": "Latin cuft-"}.items():
        assert ksearch.skeleton(form) not in kept, f"{form} is also {other}"
    # katun* would bring katuñda "in thy presence"
    assert {"katun", "yadag", "arkag"} <= old_forms.WHOLE_WORD_ONLY


@needs_corpus
@pytest.mark.parametrize(("modern", "where", "pattern"), [
    ("susak", {"work_id": "dlt_tdk_dizin:dizin"}, r"susgak"),
    ("dirsek", {"work_id": "dlt_tdk_dizin:dizin"}, r"tirsgek"),
    ("bağırtlak", {"work_id": "dlt_tdk_dizin:dizin"}, r"bagırlak"),
    ("tuğra", {"work_id": "dlt_tdk_dizin:dizin"}, r"tugrag"),
    ("belli", {"work_id": "ktb_kutadgu:kutadgu_bilig_kacalin"}, r"belgülüg"),
    ("yaya", {"work_id": "ktb_kutadgu:kutadgu_bilig_kacalin"}, r"yada[gğ]"),
    ("cümbüş", {"work_id": "ktb_ekitap:garib_name"}, r"cünbiş"),
    ("hakan", {"source": "bitig"}, r"[qk]a[γğg]an"),
])
def test_modern_word_finds_the_old_form_in_a_held_work(modern: str, where: dict[str, str], pattern: str) -> None:
    hits = bridge.search_corpus([modern], historical=True, limit=20, include_counts=False, **where)["hits"]
    assert hits, modern
    with sqlite3.connect(f"file:{CORPUS}?mode=ro", uri=True) as con:
        rows = [con.execute("SELECT headword, transcription, body, gloss FROM records WHERE record_id = ?", (h["record_id"],)).fetchone() for h in hits]
    assert any(re.search(pattern, " ".join(x for x in r if x), re.I) for r in rows if r), modern
