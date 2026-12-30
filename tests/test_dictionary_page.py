"""Which part of a dictionary page is quoted under a word: its own entry, or nothing."""
import pytest

from kamplatform import dictionary_page as d
from kamplatform import wordpage

PAGE = "KORKU 540\nkorku is. Tehlike karşısında duyulan kaygı.\nkorkunç s. Korku veren, dehşet verici: Korkunç bir ses.\nkorkuluk is. Kuşları ürkütmek için dikilen kukla.\n"


def test_the_quote_is_the_words_own_entry():
    entry = d.own_entry(PAGE, ["korkunç"])
    assert entry.startswith("korkunç s. Korku veren")
    assert "korkuluk" not in entry and "Tehlike" not in entry


def test_a_page_that_only_mentions_the_word_gives_nothing():
    assert d.own_entry("dehşet is. Korkunç bir şey karşısında duyulan korku.\n", ["korkunç"]) is None


@pytest.mark.parametrize("printed, word, same", [
    ("KORKUNÇ", "korkunç", True), ("korkunç", "korkunc", False), ("sema", "şema", False), ("hâl", "hal", True), ("süre", "şüre", False),
])
def test_other_words_are_not_taken_for_this_one(printed, word, same):
    assert bool(d._is_word(printed, " ", word)) is same


def test_a_headword_printed_as_the_word_is_written_is_known():
    assert d.same_letters("KIRMIZI", "kırmızı") and d.same_letters("hâl", "hal")
    assert not d.same_letters("menşe", "menekşe")


def test_long_entries_are_cut():
    text, cut = d.shorten("kitap is. " + "çok uzun bir açıklama " * 60)
    assert cut and len(text) <= d.MAX_ENTRY + 2


def test_a_spelling_list_is_not_quoted_as_if_it_explained_the_word():
    html = wordpage._dictionaries({"dictionaries": [{"line_id": "x:1", "headword": "korkunç", "gloss": "", "spelling_only": True, "year": 1928, "short_name": "İmlâ Lûgatı"}]})
    assert "yazımıyla yer alır" in html and "listed with this spelling" in html
