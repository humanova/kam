"""What a reader sees of one line: real runes for lines typed in a runic font, plain meanings, readable Russian."""
from __future__ import annotations

import sqlite3

import pytest

from kamcorpus import font_typed, legacy_font
from kamcorpus.phase2 import search as ksearch
from kamplatform import agent_view, line_text
from kamplatform import corpus_bridge as bridge

TYPED = "Old Turkic runiform (bitig.kz font encoding)"
LINE = "bitig:oid17:27"


def test_only_text_typed_for_a_runic_font_counts_as_typed():
    assert font_typed.is_typed(TYPED, "iLGNS")
    assert not font_typed.is_typed(TYPED, "𐰽𐰣𐰍𐰞𐰃")
    assert not font_typed.is_typed("Latin transcription (editor's), legacy-font encoded (stored as given)")
    assert not font_typed.is_typed("Old Turkic runiform") and not font_typed.is_typed(None)


def test_the_last_word_of_a_row_is_not_glued_to_the_first_of_the_next():
    assert font_typed.in_rows("𐰉𐰺𐱃𐰍:𐰃𐰴", "RB / Qi GT") == "𐰉𐰺\n𐱃𐰍:𐰃𐰴"
    assert font_typed.in_rows("𐰉𐰺𐱃𐰍", "RB / GTX") == "𐰉𐰺𐱃𐰍"           # keys and signs do not pair up: left as it is
    assert font_typed.in_rows("𐰉𐰺 / 𐱃𐰍") == "𐰉𐰺\n𐱃𐰍"


def test_a_typed_line_is_given_in_runes_and_its_stored_keys_stay():
    rec = bridge.get_record(LINE)
    assert rec["fields"]["original_script"].startswith("zmtrusut")
    assert rec["decoded_fields"]["original_script"].startswith("𐰣𐰃:𐰽𐰆𐰉")
    assert rec["decoded_fields"]["transcription"] == rec["fields"]["transcription"]
    assert rec["signs"] == {"state": "converted"}
    parts = line_text.parts(rec)
    assert [p["field"] for p in parts] == ["transcription", "original_script", "translation"]
    assert (parts[2]["language"], parts[2]["by"]) == ("English", "bitig.kz")
    seen = "\n".join(agent_view.record(rec))
    assert "zmtrusut" not in seen and "𐰽𐰣𐰍𐰞𐰃" in seen


def test_keys_that_cannot_be_converted_are_not_shown():
    rec = bridge.get_record("turkicacademy:katalog:i-cilt-i-bolum:TB-36::1")
    assert rec["signs"] == {"state": "unreadable"}
    assert "original_script" not in [p["field"] for p in line_text.parts(rec)]
    assert "YT" not in "\n".join(agent_view.record(rec))


def test_neighbours_and_downloads_show_no_keys():
    ctx = {c["record_id"]: c["t"] for c in bridge.get_record("bitig:oid141:10")["context"]}
    assert font_typed._RUNE.search(ctx["bitig:oid141:11"])
    text = b"".join(bridge.iter_work_download("bitig:oid17")[1]).decode()
    assert "zmtrusut" not in text and "𐰽𐰣𐰍𐰞𐰃" in text


def test_words_are_not_found_in_the_keys_but_runes_are():
    for d in ksearch.search(["dis"], limit=60, source="bitig") + ksearch.search(["us"], limit=60, source="bitig"):
        assert d["hit_field"] != "original_script", d["record_id"]
    hits = ksearch.search(["𐰉𐰺𐰑𐰢𐰔"], limit=40, source="bitig")
    assert LINE in [d["record_id"] for d in hits]
    assert all(d["hit_field"] == "original_script" and "𐰉𐰺𐰑𐰢𐰔" in d["context"] for d in hits if d["record_id"].startswith("bitig:"))


def test_a_new_index_leaves_the_keys_out(tmp_path):
    src, out = sqlite3.connect(":memory:"), sqlite3.connect(tmp_path / "n.sqlite")
    cols = ", ".join(ksearch.FIELDS)
    src.execute(f"CREATE TABLE records (record_id, {cols}, script, extra)")
    src.execute("CREATE TABLE runic_unicode (record_id, unicode)")
    src.execute("INSERT INTO records (record_id, original_script, transcription, script) VALUES ('a', 'dis', 'edgü', ?)", (TYPED,))
    src.execute("INSERT INTO runic_unicode VALUES ('a', '𐰾𐰃𐰓')")
    out.execute(ksearch.NORM_TABLE)
    assert ksearch._index_rows(src, out) == 1
    found = [out.execute("SELECT count(*) FROM records_norm WHERE sk MATCH ?", (q,)).fetchone()[0] for q in ("dis", "edgu", '"𐰾𐰃𐰓"')]
    assert found == [0, 1, 1]


@pytest.mark.parametrize(("stored", "shown"), [
    ('[{"de": "Wehruf", "tr": "sızlanma"}, {"de": "Anruf^2", "tr": "seslenme"}]', [("German", "Wehruf; Anruf²"), ("Turkish", "sızlanma; seslenme")]),
    ('[{"meaning": "sister", "prefix": null, "lang": "English", "gloss_id": 1}, {"meaning": "sister.", "notes": null, "lang": "English"},'
     ' {"meaning": "أخت", "lang": "Arabic"}]', [("English", "sister"), ("Arabic", "أخت")]),
    ('["not to run to leaf,", "not to germinate,"]', [(None, "not to run to leaf; not to germinate")]),
    ('{"en": "[sub] “Water”.", "kk": ".", "ru": "."}', [("English", "[sub] “Water”.")]),
    ('{"en_wiktionary": ["{{lb|vec}} [[flea]]s", "{{alternative form of|tr|-ki}}"]}', [("English", "fleas; alternative form of -ki")]),
    ('{"concept": "nail", "concepticon": "FINGERNAIL"}', [(None, "nail")]),
    ('[{"de": "Wehruf", "tr": "sızlan…', [("German", "Wehruf"), ("Turkish", "sızlan…")]),      # cut short
    ("[place name]", [(None, "[place name]")]),
    ("{rage, anger} ; {гнев, ярость}", [(None, "{rage, anger} ; {гнев, ярость}")]),
])
def test_meanings_lose_the_marks_of_their_database(stored, shown):
    assert line_text.meanings(stored) == shown


def test_the_russian_of_the_old_turkic_dictionary_can_be_read():
    assert legacy_font.decode("TABANLÏȖ\x03 ɢɦɟɸɳɢɣ\x03 ɲɢɪɨɤɭɸ\x03 ɫɬɭɩɧɸ \x0bɆɄ I 499).", "dts").split() == \
        "TABANLÏγ имеющий широкую ступню (МК I 499).".split()
    assert legacy_font.decode("təmir ɑ", "latin1") == "təmir ɑ"                      # other fonts keep their letters
    assert "ступня, подошва" in line_text.parts(bridge.get_record("dts_2016:dict:TABAN:1"))[-1]["text"]


def test_a_scanned_books_running_header_reads_as_printed_text():
    rec = {"fields": {"transcription": "ñ 6 7 $ 1 % 8 / \x03 . $ ' , \x03 6 ñ & ñ / / ( 5 ñ 214 Deli Ali"}}
    assert line_text.parts(rec) == [{"field": "transcription", "text": "214 Deli Ali"}]
