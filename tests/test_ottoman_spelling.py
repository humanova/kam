"""Generated Ottoman spellings: a small lexicon and word list of our own, so nothing here needs the corpus."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from kamcorpus import config
from kamcorpus.phase2 import dict_index
from kamcorpus.phase2 import ottoman_arabic as ota
from kamcorpus.phase2 import ottoman_spelling as spell
from kamcorpus.phase2 import ottoman_spelling_eval as study
from kamplatform import agent_view, corpus_bridge, mcp

LEXICON = {"saat": ["ساعت"], "sevmek": ["سومک"], "kitap": ["کتاب"], "kulak": ["قولاق"], "tane": ["دانه"]}
# word: uses, listed, coined
LATIN = {"göz": (90, 1, 0), "güz": (20, 1, 0), "bunların": (300, 0, 0), "bunalarak": (1, 0, 0), "kalem": (40, 1, 0), "kulak": (30, 1, 0),
         "ikindi": (30, 1, 0), "ke": (1, 1, 0), "uzman": (3, 1, 0), "gemisi": (400, 0, 0), "kimisi": (1, 1, 0)}
PRINTED = {"ایکندی": ("ikindi", 39, 12, "ایکندی ايكندى"), "اوزمان": ("uzman", 57, 10, "اوزمان"), "زمان": ("zaman", 9000, 50, "زمان"),
           "کمیسی": ("kimisi", 25, 11, "كميسى"), "دانه": ("dane", 674, 20, "دانه")}


@pytest.fixture(scope="module")
def rules() -> dict:
    return json.loads(spell.RULES_PATH.read_text(encoding="utf-8"))


@pytest.fixture
def words(tmp_path: Path) -> spell.Words:
    path = tmp_path / "words.sqlite"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE words(form TEXT PRIMARY KEY, key TEXT, uses INT, works INT, arabic INT, kamus INT, toven INT, redhouse INT, turkish INT, printed TEXT)")
    con.executemany("INSERT INTO words VALUES(?,?,?,?,0,1,1,1,1,?)", [(f, ota.consonant_key(f), n, w, p) for f, (_, n, w, p) in PRINTED.items()])
    con.execute("CREATE TABLE modern(word TEXT PRIMARY KEY, key TEXT, uses INT, listed INT, coined INT)")
    con.executemany("INSERT INTO modern VALUES(?,?,?,?,?)", [(w, ota.consonant_key(w), *n) for w, n in LATIN.items()])
    con.execute(f"PRAGMA user_version = {spell.LIST_VERSION}")
    con.commit()
    con.close()
    return spell.Words(path)


@pytest.fixture
def speller(rules: dict, words: spell.Words) -> spell.Speller:
    return spell.Speller(rules, LEXICON, words)


def forms(found: list[spell.Spelling]) -> list[str]:
    return [s.form for s in found]


@pytest.mark.parametrize(("word", "form"), [("bulmak", "بولمق"), ("güzellik", "کوزللک"), ("yolcu", "یولجی"), ("kuşluk", "قوشلق"), ("gazete", "غزته")])
def test_rules_alone_write_common_words(rules: dict, tmp_path: Path, word: str, form: str) -> None:
    bare = spell.Speller(rules, {}, spell.Words(tmp_path / "none.sqlite"))
    assert form in forms(bare.suggest(word, 5))


def test_every_suggestion_is_marked_generated_and_can_be_read_as_the_word(speller: spell.Speller) -> None:
    found = speller.suggest("ikindi", 5)
    assert found and all(s.status == "generated" and 0 <= s.confidence <= 1 for s in found)
    assert [s.confidence for s in found] == sorted((s.confidence for s in found), reverse=True)
    assert ota.spelling_fits("ikindi", found[0].form)


def test_a_form_that_the_texts_print_comes_first_with_its_printed_shapes(speller: spell.Speller) -> None:
    best = speller.suggest("ikindi")[0]
    assert (best.form, best.uses, best.printed) == ("ایکندی", 39, ("ایکندی", "ايكندى"))


def test_a_relative_lends_its_attested_spelling(speller: spell.Speller) -> None:
    best = speller.suggest("saatlik")[0]
    assert best.form.startswith("ساعت") and best.from_relative == "saat"


def test_only_a_printed_unambiguous_form_is_worth_searching(speller: spell.Speller) -> None:
    good = speller.suggest("ikindi")[0]
    assert spell.worth_searching(good)
    for change in ({"printed": ()}, {"other_words": ("ekinti",)}, {"form": "کند"}, {"confidence": 0.4}, {"rule_gap": -2.0}):
        assert not spell.worth_searching(good._replace(**change))


def test_the_spelling_of_another_word_says_so(speller: spell.Speller) -> None:
    """dana (calf) can be read from دانه, which is tane: a search for it would bring grains, not calves."""
    shared = [s for s in speller.suggest("dana", 5) if s.form == "دانه"]
    assert shared and shared[0].other_words == ("tane",)


def test_spellings_of_one_word_are_not_other_words() -> None:
    assert spell.same_word("kitab", "kitap") and spell.same_word("bahr", "bahir")
    assert not spell.same_word("dana", "tane") and not spell.same_word("kale", "kalem")


def test_nothing_for_what_is_not_a_word(speller: spell.Speller) -> None:
    for text in ("", "a", "iki söz", "قلم", "x1", "k" * 60):
        assert speller.suggest(text) == []


def test_circumflex_and_capitals_do_not_matter(speller: spell.Speller) -> None:
    assert speller.suggest("İKİNDİ") == speller.suggest("ikindi") and speller.suggest("kâtip") == speller.suggest("katip")


@pytest.mark.parametrize(("word", "form", "ways"), [
    ("kalem", "قلم", ("ق", "", "ل", "", "م")), ("dükkan", "دکان", ("د", "", "ک", "", "ا", "ن")),
])
def test_alignment(word: str, form: str, ways: tuple[str, ...]) -> None:
    found = spell.align(word, form)
    assert found == ways


def test_attested_look_up_is_untouched() -> None:
    """Generated forms never leak into the attested functions."""
    assert ota.attested_ottoman_forms("zzyokböylekelime") == []


def test_families_and_split_keep_relatives_together() -> None:
    lexicon = {"kitap": ["کتاب"], "kitapçı": ["کتابجی"], "kitab": ["کتاب"], "göz": ["کوز"], "gözlük": ["کوزلک"]}
    family = study.families(lexicon, {"gözlük": "From göz (“eye”) + -lük."})
    assert family["kitap"] == family["kitapçı"] == family["kitab"] != family["göz"] == family["gözlük"]
    splits = [study.split_of(f"family{i}") for i in range(2000)]
    assert set(splits) == {"locked", *map(str, range(study.FOLDS))} and 0.17 < splits.count("locked") / 2000 < 0.23


def test_rules_are_learned_from_the_given_words_only() -> None:
    items = [("kar", ["قار"], "native", "0"), ("kara", ["قاره"], "native", "0"), ("karlı", ["قارلی"], "native", "1")]
    learned = study.learn_rules(items)
    assert set(learned["letters"]) == set("karlı") and learned["letters"]["k"] == {"ق": 3}


def test_locked_words_need_an_explicit_final(capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    (tmp_path / "lexicon.json").write_text(json.dumps(LEXICON), encoding="utf-8")
    monkeypatch.setattr(study, "lexicon_path", lambda: tmp_path / "lexicon.json")
    monkeypatch.setattr(study, "etymologies", dict)
    monkeypatch.setattr("sys.argv", ["eval", "test"])
    assert study.main() == 0
    assert "--final" in capsys.readouterr().out


def test_reading_gives_several_words_with_a_confidence(speller: spell.Speller) -> None:
    found = speller.read("كوز")
    assert {r.word for r in found} == {"göz", "güz"}
    assert found[0].word == "göz" and found[0].confidence > found[1].confidence > 0 and not found[0].attested


def test_kef_is_also_read_as_the_nasal_n(speller: spell.Speller) -> None:
    assert speller.read("بونلرك")[0].word == "bunların"


def test_reading_knows_the_lexicon_and_says_so(speller: spell.Speller) -> None:
    assert [(r.word, r.attested) for r in speller.read("قولاق")] == [("kulak", True)]
    assert [(r.word, r.attested) for r in speller.read("دانه")] == [("tane", True)]                     # not in the Latin list


def test_no_reading_where_no_word_fits(speller: spell.Speller, rules: dict, tmp_path: Path) -> None:
    assert speller.read("شپشپ") == [] and speller.read("") == []
    assert spell.Speller(rules, {}, spell.Words(tmp_path / "none.sqlite")).read("كوز") == []


@pytest.fixture
def hints(speller: spell.Speller, monkeypatch: pytest.MonkeyPatch) -> spell.Speller:
    monkeypatch.setattr(ota, "attested_ottoman_forms", lambda term, **_: LEXICON.get(term, []))
    monkeypatch.setattr(spell, "speller", lambda: speller)
    spell._hint.cache_clear()
    yield speller
    spell._hint.cache_clear()


def test_search_hint_is_for_single_words_without_an_attested_spelling(hints: spell.Speller) -> None:
    assert spell.search_hint(["ikindi", "saat", "ikindi vakti", "ikindi*", "ایکندی"]) == {"ikindi": ["ایکندی", "ايكندى"]}


def _change(speller: spell.Speller, sql: str) -> None:
    con = sqlite3.connect(speller.words.path)
    con.execute(sql)
    con.commit()
    con.close()


@pytest.mark.parametrize("sql", ["UPDATE modern SET coined = 1 WHERE word = 'ikindi'",
                                 "UPDATE modern SET uses = 0 WHERE word = 'ikindi'"])
def test_no_hint_for_a_coinage_or_a_word_that_no_ottoman_source_has(hints: spell.Speller, sql: str) -> None:
    _change(hints, "UPDATE words SET kamus = 0, toven = 0, redhouse = 0")
    assert hints.hint("ikindi")
    _change(hints, sql)
    assert not hints.hint("ikindi")


def test_no_hint_for_two_words_run_together_or_a_likelier_reading(hints: spell.Speller, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(spell, "worth_searching", lambda s: bool(s.printed) and s.confidence > 0.2)
    assert "اوزمان" in forms(hints.suggest("uzman")) and not hints.hint("uzman")                        # o zaman
    _change(hints, "UPDATE words SET uses = 5 WHERE form = 'زمان'")
    assert hints.hint("uzman")
    assert "کمیسی" in forms(hints.suggest("kimisi")) and not hints.hint("kimisi")                       # gemisi


def test_shapes_that_differ_in_a_hamza_are_one(hints: spell.Speller) -> None:
    _change(hints, "UPDATE words SET printed = 'إیکندی ایکندی' WHERE form = 'ایکندی'")
    assert spell.search_hint(["ikindi"]) == {"ikindi": ["ایکندی"]}


def test_ki_is_read_although_its_he_writes_an_i(speller: spell.Speller) -> None:
    assert [speller.read(f)[0].word for f in ("كه", "بلکه", "چونكه")] == ["ki", "belki", "çünkü"]


def test_a_word_list_of_another_version_is_not_used(words: spell.Words) -> None:
    con = sqlite3.connect(words.path)
    con.execute("PRAGMA user_version = 1")
    con.close()
    with pytest.warns(UserWarning, match="ottoman_spelling_eval words"):
        assert not spell.Words(words.path).known


def test_only_a_caller_that_asks_gets_guessed_spellings(monkeypatch: pytest.MonkeyPatch) -> None:
    if not config.corpus_db().exists():
        pytest.skip("needs the corpus")
    monkeypatch.setattr(spell, "search_hint", lambda terms: {t: ["یوارلاق"] for t in terms})
    for scope in ({}, {"source": "open_press"}):
        plain = corpus_bridge.search_corpus(["yuvarlak"], limit=3, include_counts=False, **scope)
        assert "ottoman_generated_hint" not in plain and "ottoman_generated_variants" not in plain
        asked = corpus_bridge.search_corpus(["yuvarlak"], limit=3, include_counts=False, guessed_spellings=True, **scope)
        assert asked["ottoman_generated_variants" if scope else "ottoman_generated_hint"]


def test_the_agents_search_asks_for_guessed_spellings(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[dict] = []
    monkeypatch.setattr(corpus_bridge, "check_scope", lambda *a: None)
    monkeypatch.setattr(corpus_bridge, "search_corpus", lambda terms, **k: asked.append(k) or {"hits": [{"record_id": "a"}]})
    monkeypatch.setattr(mcp.rights, "may_see_restricted", lambda agent: False)
    mcp._search(None, {"query": "yuvarlak"}, None)
    assert asked[0]["guessed_spellings"] is True


def test_agents_are_told_that_a_spelling_is_not_attested() -> None:
    (hint,) = agent_view._search_notes({"ottoman_generated_hint": {"ikindi": ["ایکندی"]}})
    (ran,) = agent_view._search_notes({"ottoman_generated_variants": ["ایکندی"]})
    assert "not attested" in hint and "ikindi ایکندی" in hint and "not attested" in ran


def test_dictionary_page_look_up_says_that_the_spelling_is_a_guess(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ota, "attested_ottoman_forms", lambda term, **_: [])
    index = {"works": {"w": {"script": "arabic", "body_start_seq": 1, "body_end_seq": 900, "range_start_pos": 0.0, "range_end_pos": 1.0}}}
    seen: list[str] = []
    monkeypatch.setattr(dict_index, "latin_to_arabic_candidates", lambda *a, **k: seen.append("letter table") or [])
    found = dict_index.lookup_dictionary_pages("w", "kuşluk", index_data=index)
    assert found and not seen and all("not attested" in w["mapping_note"] for w in found["windows"])
