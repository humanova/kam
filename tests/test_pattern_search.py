"""A pattern over all texts: nothing that matches may be missed, and the oldest comes first."""
from __future__ import annotations

import os
import re
import sqlite3
from pathlib import Path

import pytest

from kamplatform import corpus_bridge as bridge
from kamplatform import pattern_index, pattern_search

LINES = [
    ("a:1", 1072, "bu yapurġaq sarığ boldı"), ("a:2", 1500, "ağaç yaprağı düşdi"), ("a:3", None, "kuru yapurgak"),
    ("a:4", 1300, "teŋiz kıyısı"), ("a:5", 1700, "deniz kenarı ve yaprak"), ("a:6", 1400, "tеñizde"),        # with a Cyrillic е
    ("a:7", 1900, "k[ö]r demir kapı"), ("a:8", 1350, "temür tamga"), ("a:9", None, "nothing here"),
]
PATTERNS = [r"yap[ıu]r", r"\bya\w*r[gğ]a[kq]\b", r"[td]e[nñŋ]iz", r"d[ei]mir|tem[üu]r", r"yapra(k|ğı)", r"kör", r"(?:kuru|sarı[gğ])\s\w+", r"tamga$"]


@pytest.fixture()
def db(tmp_path: Path) -> Path:
    path = tmp_path / "texts.sqlite"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE records (record_id TEXT, source_id TEXT, work_id TEXT, unit_type TEXT, language TEXT, period TEXT, script TEXT, "
                "seq INTEGER, date_from INTEGER, date_to INTEGER, transliteration TEXT, transcription TEXT, headword TEXT, original_script TEXT, gloss TEXT, body TEXT)")
    con.executemany("INSERT INTO records (record_id, source_id, work_id, seq, date_from, date_to, body) VALUES (?, 'a', 'a:w', ?, ?, ?, ?)",
                    [(rid, i, year, year, text) for i, (rid, year, text) in enumerate(LINES)])
    con.commit()
    con.close()
    assert pattern_index.build(path, workers=1) and pattern_index.is_current(path)
    return path


@pytest.mark.parametrize("pattern", PATTERNS)
def test_every_match_is_among_the_candidates(db: Path, pattern: str):
    query = pattern_index.required(pattern)
    assert query, "these patterns all need three letters in a row"
    rows = [r for r, _, _ in pattern_index.candidates(db, query)]
    find = bridge.SpellingSearch(pattern)
    matching = [i + 1 for i, (_, _, text) in enumerate(LINES) if find(text, "a")]
    assert matching and set(matching) <= set(rows)
    years = [LINES[r - 1][1] for r in rows]
    assert years == sorted(years, key=lambda y: (y is None, y or 0)), "oldest first, undated last"


def test_short_and_inexact_patterns_are_not_guessed_at():
    for pattern in (r"\w+k", r"ab", r"(?:yaprak){e<=1}", r"yap|k", r"[a-z]{4}"):
        assert pattern_index.required(pattern) is None, pattern


def test_an_index_of_older_texts_is_not_used(db: Path):
    con = sqlite3.connect(db)
    con.executemany("INSERT INTO records (record_id, source_id, work_id, body) VALUES (?, 'a', 'a:w', ?)", [(f"b:{i}", "yeni satır " * 40) for i in range(50)])
    con.commit()
    con.close()
    assert not pattern_index.is_current(db)


def test_folding_the_write_log_into_the_file_keeps_the_index(db: Path):
    con = sqlite3.connect(db)
    con.execute("PRAGMA journal_mode = WAL")
    con.execute("INSERT INTO records (record_id, source_id, work_id, date_from, body) VALUES ('c:1', 'a', 'a:w', 1200, 'yaprak')")
    con.commit()
    assert pattern_index.build(db, workers=1) and pattern_index.is_current(db)
    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    assert pattern_index.is_current(db), "the same contents, only in one file now"
    con.execute("DELETE FROM records WHERE record_id = 'c:1'")
    con.commit()
    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    con.close()
    os.utime(db, (2e9, 2e9))                        # times count in whole seconds, so that a copied file stays the same
    assert not pattern_index.is_current(db)


@pytest.mark.parametrize("pattern", [
    r"te[nñŋ]iz", r"\bya\w*r[gğ]a[kq]\b", r"[a-k]e[^nm]iz", r"(?i)deniz", r"k[aâ]l-?a", r"x{2,3}", r"(?<!ü)rk", r"[^ş]\b", r"(\w)a\1a", r"[]a]ğ"])
def test_widened_letters_match_like_folded_texts(pattern: str, monkeypatch: pytest.MonkeyPatch):
    texts = [t for _, _, t in LINES] + ["ḳalʿa kal-a", "baba dede", "Ġaraż ve ġāyet", "xx xxx", "TÜRK türk", "a]ğ"]
    new = [bridge.SpellingSearch(pattern)(t, "a") for t in texts]
    monkeypatch.setattr(bridge, "_allow_spellings", lambda *a: None)
    assert new == [bridge.SpellingSearch(pattern)(t, "a") for t in texts]


needs_index = pytest.mark.skipif(not pattern_index.usable(), reason="the pattern index of the corpus is not built")


@needs_index
def test_all_texts_at_once_oldest_first():
    res = bridge.fuzzy_search(r"\byap[ıu]r[gğ]a[kq]\b", mode="regex", limit=10)
    years = [h["date_from"] for h in res["hits"] if h["date_from"] is not None]
    assert res["searched"] == "all texts" and years and years == sorted(years) and years[0] < 1100
    left_out = {h["source_id"] for h in res["hits"]}
    again = bridge.fuzzy_search(r"\byap[ıu]r[gğ]a[kq]\b", mode="regex", limit=10, exclude=[*left_out][:1])
    assert not {h["source_id"] for h in again["hits"]} & {[*left_out][0]}
    with pytest.raises(ValueError, match="three letters in a row"):
        bridge.fuzzy_search(r"\w+k", mode="regex")


@needs_index
def test_spellings_of_a_pattern_with_their_dates():
    res = bridge.fuzzy_search(r"\byap[ıu]r[gğ]a[kq]\b", mode="forms", limit=20, date_to=1500)
    forms = {f["form"]: f for f in res["forms"]}
    assert "yapurgak" in forms and forms["yapurgak"]["records"] >= 1 and forms["yapurgak"]["from"] < 1100
    assert all(re.search(r"yap", f, re.I) for f in forms)


def test_modern_words_are_told_apart():
    assert pattern_search.modern_voice("dlt_atalay:tercume:I:leaf0001", "dlt_atalay:tercume", "dlt_atalay", None)
