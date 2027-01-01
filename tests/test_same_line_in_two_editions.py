"""A word page shows a line that two editions of one text share once; nothing else about the lines changes."""
from __future__ import annotations

import json

from kamplatform import config, editions, wordpage

CATALOGUE, BITIG = "turkicacademy:katalog:i-cilt-i-bolum:TB-8", "bitig:oid15"
TYPED, SCANNED = "ktb_kutadgu:kutadgu_bilig_kacalin", "arat_kb:metin1947"
F = {"claims": {}, "lines": {}}


def line(rid: str, work: str, text: str, **more) -> dict:
    return {"line_id": rid, "status": "reviewed", "display_year": 732, "segments": [{"t": text}], "work": {"work_id": work}, **more}


def test_the_list_names_each_work_once_and_puts_the_better_edition_first():
    got = json.loads((config.project_root() / "corpus" / "curation" / "editions.json").read_text(encoding="utf-8"))
    works = [w for t in got["texts"] for w in t["editions"]]
    assert len(works) == len(set(works)) and all(len(t["editions"]) > 1 and t["why"] for t in got["texts"])
    assert editions.text_of(TYPED) == editions.text_of(SCANNED) and editions.place(TYPED) < editions.place(SCANNED)
    assert editions.text_of("some:work") == "some:work" and editions.place("some:work") == 0


def test_spelling_word_breaks_and_misread_letters_do_not_make_another_line():
    assert editions.same_line("bu iki kişidin tuşar tuşsa iş\nbu iki kişiler iter itse iş", "bu iki kigidin tugar tugsa iş\nbu iki kigiler iter itse ig")
    assert editions.same_line("Umay teg: ögüm: qatun: qutuŋa: inim Kültegin: er at boltï", "Umaj teg ögüm qatunqutuŋa : inim Kültegin : erat boltï")
    assert not editions.same_line("kayusın tilese üdürgil birin", "bu kul kendü erksiz tapuğçı bolur")
    assert not editions.same_line("at", "ata") and editions.same_line("at", "at")


def test_one_line_is_shown_from_the_better_edition_and_the_other_is_kept_under_it():
    a = line("b:31", SCANNED, "kaçan erse hatun kişi edgüsi bolur", sense={"tr": "kadın"})
    b = line("k:31", TYPED, "kaçan érse hâtun kişi édgüsi bolur")
    other = line("k:90", TYPED, "tapuğçı tapuğ bilse törke tegir")
    got = wordpage._one_edition([a, other, b])
    assert sorted(x["line_id"] for x in got) == ["k:31", "k:90"]
    kept = next(x for x in got if x["line_id"] == "k:31")
    assert [x["line_id"] for x in kept["also"]] == ["b:31"] and kept["sense"] == {"tr": "kadın"}
    assert "also" not in b and "sense" not in b          # the stored entry is left as it is
    # the same words in another text, or a second time in one work, are another witness
    for work in ("some:work", SCANNED):
        assert len(wordpage._one_edition([a, line("x:1", work, a["segments"][0]["t"])])) == 2


def test_a_search_hit_that_repeats_a_read_line_is_not_listed_again():
    read, hit = line("b:31", SCANNED, "kaçan erse hatun kişi edgüsi bolur"), line("k:31", TYPED, "kaçan érse hâtun kişi édgüsi bolur", status="unreviewed")
    held, rest = wordpage._reviewed_lines({"lemma": "hatun"}, {"lines": [hit, read]}, F)
    assert [x["line_id"] for x in held] == ["b:31"] and not rest
