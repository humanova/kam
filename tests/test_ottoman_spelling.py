"""Generated Ottoman spellings: a small lexicon and word list of our own, so nothing here needs the corpus."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from kamcorpus.phase2 import dict_index
from kamcorpus.phase2 import ottoman_arabic as ota
from kamcorpus.phase2 import ottoman_spelling as spell
from kamcorpus.phase2 import ottoman_spelling_eval as study
from kamplatform import agent_view

LEXICON = {"saat": ["ساعت"], "sevmek": ["سومک"], "kitap": ["کتاب"], "kulak": ["قولاق"], "tane": ["دانه"]}
LATIN = {"göz": (90, 1), "güz": (20, 1), "bunların": (300, 0), "bunalarak": (1, 0), "kalem": (40, 1), "kulak": (30, 1)}
PRINTED = {"ایکندی": ("ikindi", 39, 12, "ایکندی ايكندى"), "دانه": ("dane", 674, 20, "دانه")}


@pytest.fixture(scope="module")
def rules() -> dict:
    return json.loads(spell.RULES_PATH.read_text(encoding="utf-8"))


@pytest.fixture
def words(tmp_path: Path) -> spell.Words:
    path = tmp_path / "words.sqlite"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE words(form TEXT PRIMARY KEY, key TEXT, uses INT, works INT, arabic INT, kamus INT, toven INT, redhouse INT, turkish INT, printed TEXT)")
    con.executemany("INSERT INTO words VALUES(?,?,?,?,0,1,1,1,1,?)", [(f, ota.consonant_key(f), n, w, p) for f, (_, n, w, p) in PRINTED.items()])
    con.execute("CREATE TABLE modern(word TEXT PRIMARY KEY, key TEXT, uses INT, listed INT)")
    con.executemany("INSERT INTO modern VALUES(?,?,?,?)", [(w, ota.consonant_key(w), *n) for w, n in LATIN.items()])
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


def test_search_hint_is_for_single_words_without_an_attested_spelling(speller: spell.Speller, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ota, "attested_ottoman_forms", lambda term, **_: LEXICON.get(term, []))
    monkeypatch.setattr(spell, "generated_ottoman_forms", lambda word, n=3: tuple(speller.suggest(word, n)))
    assert spell.search_hint(["ikindi", "saat", "ikindi vakti", "ikindi*", "ایکندی"]) == {"ikindi": ["ایکندی", "ايكندى"]}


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
