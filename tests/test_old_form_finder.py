"""The old-form finder: its rule table, the ranking by old dictionaries, and its place in the search."""
from __future__ import annotations

import sqlite3
from unittest import mock

import pytest

from kamcorpus import config
from kamcorpus.phase2 import old_form_finder as finder
from kamcorpus.phase2 import old_forms
from kamcorpus.phase2 import timeline as ktimeline
from kamplatform import corpus_bridge as bridge

needs_corpus = pytest.mark.skipif(not config.corpus_db().exists(), reason="the corpus database is not on this machine")


def forms(word: str, lex=None, limit: int = 10) -> list[str]:
    return [s.form for s in finder.suggest(word, limit, lex)]


@pytest.fixture()
def toy():
    """A dictionary of four entries: bedük 'big', tirig 'alive', adak with another meaning, oltur- 'to sit'."""
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE records (record_id, work_id, source_id, language, unit_type, headword, gloss, translation_tr, body)")
    columns = [r[1] for r in con.execute("PRAGMA table_info(records)")]
    for _, meaning, _ in finder.WORKS:
        if meaning and meaning not in columns:
            con.execute(f"ALTER TABLE records ADD COLUMN {meaning}")
            columns.append(meaning)
    work, meaning, _ = next(w for w in finder.WORKS if w[1] and not w[0].startswith("clauson"))
    for n, (head, said) in enumerate([("bedük", "büyük"), ("tirig", "diri"), ("adak", "kadeh"), ("oltur-", "oturmak")]):
        con.execute(f"INSERT INTO records (record_id, work_id, unit_type, headword, {meaning}) VALUES (?, ?, 'dict_entry', ?, ?)",
                    (f"toy:{n}", work, head, said))
    yield finder.Lexicon(con)
    con.close()


def test_every_rule_is_documented_and_makes_its_own_example():
    assert len(finder.RULES) > 50
    for r in finder.RULES:
        assert r.example and r.record and r.old and r.seen <= r.sites, r.name
        found = finder.path_to(r.example.split(">")[1].strip(), [r.example.split(">")[0].strip()])
        assert found and r.name in {finder.RULES[n].name for n in found[2]}, f"{r.name}: {r.example}"


def test_suggestions_without_a_corpus():
    assert "bedük" in forms("büyük") and "tirig" in forms("diri")
    for s in finder.suggest("büyük"):
        assert s.rules and not s.records and not s.named


def test_nothing_for_what_is_not_a_word():
    for w in ("", "x", "büyük ev", "=büyük", "büy*", "123", "wqx"):
        assert finder.suggest(w) == [], w


def test_an_old_dictionary_with_the_meaning_comes_first(toy):
    first = finder.suggest("büyük", 10, toy)[0]
    assert (first.form, first.named, first.records) == ("bedük", True, ("toy:0",)) and len(first.rules) == 2
    assert all(not s.named for s in finder.suggest("ayak", 10, toy))          # listed, but it means something else
    assert finder.suggest("oturmak", 10, toy)[0].form == "oltur-"


def test_the_list_is_short_ranked_and_without_the_word_itself(toy):
    for w in ("büyük", "diri", "oturmak", "yavuz", "kartal"):
        found = finder.suggest(w, 5, toy)
        assert len(found) <= 5 and [s.score for s in found] == sorted(s.score for s in found)
        assert finder.bones(w) not in {finder.bones(s.form) for s in found}


def test_search_terms_are_whole_words_in_vowel_harmony(toy):
    terms = finder.search_terms(finder.suggest("oturmak", 10, toy) + finder.suggest("büyük", 10, toy))
    assert {"bedük", "bedükke", "olturdı", "olturmak"} <= set(terms) and not any("*" in t or "-" in t for t in terms)
    assert {"kelmek", "keler", "keldim"} <= set(finder.written_forms("kel-")) and "kelmak" not in finder.written_forms("kel-")
    assert "kel" not in finder.written_forms("kel-")                          # a bare stem is too short and too ambiguous
    assert {"yalgayu", "yalgap"} <= set(finder.written_forms("yalga-"))
    assert "tagka" in finder.written_forms("tag") and "tagı" not in finder.written_forms("tag")


def test_one_vague_english_word_is_not_enough():
    entry = finder.Entry("x:1", (), frozenset({"great", "big"}))
    assert finder.surely(entry, "ünlü", frozenset({"great", "famous"}), 1.0)
    assert not finder.surely(entry, "ünlü", frozenset({"great", "famous"}), 2.4)
    assert finder.surely(entry, "büyük", frozenset({"great", "big"}), 9.0)
    assert not finder.surely(finder.Entry("x:2", ("bir şey",), frozenset()), "bir", frozenset(), -3.0)


# What the timelines and the word pages searched for these words before the finder came
_SHAPES = {
    "çapak": [],
    "denk": ["tenk", "teng"],
    "evet": ["ewet", "eget"],
    "güve": ["küve", "güwe", "güge", "küwe", "küge"],
    "ile": [],
    "kağnı": ["kanglı", "kağnıg", "kağnug", "kağnu"],
    "karanlık": ["karanluk"],
    "komşu": ["koşnı", "komşug", "komşıg", "komşı"],
    "kuşak": [],
    "pekmez": ["bekmez", "pikmez", "pakmez", "pakmaz"],
    "sakız": ["sakuz"],
    "şimdi": ["imdi", "amtı", "şimdig", "şimdüg", "şimdü"],
    "turna": ["durna"],
    "yonca": ["yorınçga", "jonca"],
}


@needs_corpus
def test_timelines_and_word_pages_do_not_see_the_search_only_forms():
    assert {r.modern for r in old_forms.SEARCH_ONLY} <= set(_SHAPES)
    for word, shapes in _SHAPES.items():
        assert bridge.older_shapes([word])[0] == shapes, word


@needs_corpus
def test_a_historical_timeline_does_not_ask_the_finder():
    with mock.patch.object(bridge, "old_forms_found", side_effect=AssertionError), \
            mock.patch.object(ktimeline, "timeline", wraps=ktimeline.timeline) as asked:
        bridge.corpus_timeline(["ile"], historical=True)
    assert not any("birle" in t for t in asked.call_args.args[0])


@needs_corpus
def test_search_only_forms_have_their_record_and_are_searched():
    con = sqlite3.connect(f"file:{config.corpus_db()}?mode=ro", uri=True)
    for r in old_forms.SEARCH_ONLY:
        head = con.execute("SELECT headword FROM records WHERE record_id = ?", (r.record_id,)).fetchone()
        assert head and finder.skeleton(r.old) in finder.skeleton(head[0]), r
        assert _searched(r.modern)[r.old], r
    con.close()


@needs_corpus
def test_the_hint_is_only_for_callers_that_ask():
    with mock.patch.object(bridge, "old_forms_found", side_effect=AssertionError):
        assert "old_form_suggestions" not in bridge.search_corpus(["büyük"], limit=3, tier="lexicon")
    hint = bridge.search_corpus(["büyük"], limit=3, tier="lexicon", guessed_spellings=True)["old_form_suggestions"]
    assert "bedük" in [x["form"] for x in hint] and not any(x["searched"] for x in hint)


def _searched(word: str) -> dict[str, tuple[str, ...]]:
    return {s.form: spellings for s, spellings in bridge.old_forms_found([word])}


@needs_corpus
def test_search_adds_confirmed_forms_and_says_by_which_rule():
    assert "uduz" in _searched("uyuz")["uduz"]
    assert bridge.old_forms_found(["=uyuz", "uyuz*", "uyuz ol", "incir", "mühür"]) == []        # the last two are loans
    res = bridge.search_corpus(["uyuz"], limit=5, historical=True)
    shown = next(x for x in res["old_form_suggestions"] if x["form"] == "uduz")
    assert shown["rules"] == ["d > y"] and shown["searched"] and "uyuz" in shown["meaning"] and ":" in shown["record_id"]


@needs_corpus
def test_too_common_spellings_are_shown_but_not_searched():
    for word, form in (("yeni", "yani"), ("dış", "taş"), ("elma", "alma"), ("ulu", "ulug"), ("kuyu", "kudug"),
                       ("sığ", "sık"), ("yine", "yana"), ("vermek", "bar-")):
        assert _searched(word)[form] == (), word
    for word, form in (("bir", "bar"), ("iyi", "ayi"), ("bulmak", "bol-"), ("ünlü", "ülüg"), ("yüksek", "yüksük"), ("sen", "seni")):
        assert form not in _searched(word), word


@needs_corpus
def test_nouns_that_look_like_infinitives():
    assert "tamgak" in _searched("damak")
    assert [s.form for s in finder.suggest("görmek", 3, finder.lexicon())][0] == "kör-"
