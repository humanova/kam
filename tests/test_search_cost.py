"""A search must not hold the site up, and what makes it quick must not change what it finds."""
from __future__ import annotations

import itertools
import sqlite3
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from kamcorpus import db as kdb
from kamcorpus import time_limit
from kamcorpus.phase2 import date_order
from kamcorpus.phase2 import search as ksearch
from kamplatform import app as kam_app
from kamplatform import corpus_bridge as bridge
from kamplatform import security


@pytest.fixture()
def corpus(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """120 records in four works: some without a date, a work or a language, some read again (':ocr'), many sharing a year."""
    path, norm = tmp_path / "corpus.sqlite", tmp_path / "search_norm.sqlite"
    monkeypatch.setenv("KAM_DB", str(path))
    monkeypatch.setenv("KAM_NORM_DB", str(norm))
    con = kdb.connect(path)
    for s in ("b_src", "a_src"):
        kdb.upsert_source(con, source_id=s, name=s, licence="", access_method="test")
        for w in ("eski", "yeni"):
            kdb.upsert_work(con, work_id=f"{s}:{w}", source_id=s, title=w)
    for i in range(120):
        s = ("b_src", "a_src")[i % 2]
        year = None if i % 4 == 0 else 1300 + (i * 37) % 60 * 5
        kdb.upsert_record(
            con, record_id=f"{s}:{(i * 7) % 120:03}{':ocr' if i % 9 == 0 else ''}", source_id=s,
            work_id=None if i % 11 == 0 else f"{s}:{('eski', 'yeni')[i % 3 == 0]}", unit_type=("text_line", "dict_entry", "study_page")[i % 3],
            language=(None, "Turkish", "Arabic & Persian")[i % 5 % 3], period=None if i % 6 == 0 else f"dönem {i % 4}",
            headword="kitap" if i % 10 == 0 else None, transcription=f"kitap {'deniz' if i % 2 else 'dağ'} kitabı {i}",
            date_from=year, date_to=year and year + i % 7, raw_path="test")
    con.commit()
    con.close()
    with sqlite3.connect(path) as c:
        c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        c.execute("PRAGMA journal_mode = DELETE")
    c.close()
    ksearch.build(path, norm, quiet=True)
    return path


QUERIES = [dict(terms=t, **k) for t, k in itertools.product(
    (["kitap"], ["deniz", "dağ"], ["kit*"], ["yok"]),
    ({}, {"limit": 7}, {"source": "a_src"}, {"work_id": "b_src:eski"}, {"source": "yok"}, {"dated_only": True},
     {"date_from": 1350, "date_to": 1450}, {"language": "Persian"}, {"language": "Greek"}, {"undated": 3},
     {"exclude_sources": {"a_src", "yok"}}, {"exclude_works": {"b_src:yeni"}, "exclude_units": {"study_page"}},
     {"manifest_dated_works": {"b_src:eski", "a_src:eski"}, "limit": 12},
     {"headword_rank": lambda h: 0 if h == "kitap" else 5, "limit": 30}))]


def _answers() -> list:
    con = bridge._search_con()
    try:
        return [ksearch.search(con=con, **q) for q in QUERIES] + [
            ksearch.counts(q["terms"], con=con, language=q.get("language")) for q in QUERIES] + [
            ksearch.undated(q["terms"], con, source=q.get("source"), work_id=q.get("work_id"), limit=3,
                            exclude_sources=q.get("exclude_sources"), exclude_units=q.get("exclude_units"),
                            dated_elsewhere=q.get("manifest_dated_works"), keep=keep)
            for q in QUERIES for keep in (None, lambda d: d["language"] != "Turkish" and not d["headword"])]
    finally:
        con.close()


def test_date_index_gives_the_same_hits_and_counts_in_the_same_order(corpus: Path, monkeypatch: pytest.MonkeyPatch):
    assert not date_order.is_current()
    before = _answers()
    assert len(before[0]) == 40 + 10 and before[len(QUERIES)] and before[2 * len(QUERIES)][0] == 30
    assert date_order.build() == date_order.path_for(corpus) and date_order.is_current()
    used, real = [], date_order.first_rows
    monkeypatch.setattr(date_order, "first_rows", lambda *a, **k: used.append(1) or real(*a, **k))
    after = _answers()
    assert len(used) == len(QUERIES)          # every answer did come from the index
    for q, a, b in zip(QUERIES * 2 + [q for q in QUERIES for _ in range(2)], before, after):
        assert a == b, q


def test_date_index_is_not_used_once_the_corpus_has_changed(corpus: Path):
    date_order.build()
    con = kdb.connect(corpus)
    kdb.upsert_record(con, record_id="a_src:new", source_id="a_src", unit_type="text_line", transcription="yepyeni kitap", date_from=1000, raw_path="test")
    con.commit()
    assert not date_order.is_current()        # still in the write log
    con.close()
    assert not date_order.is_current()
    ksearch.build(corpus, quiet=True)
    con = bridge._search_con()
    assert ksearch.search(["kitap"], con=con)[0]["record_id"] == "a_src:new"
    con.close()


ENDLESS = "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n) SELECT count(*) FROM n"


def test_time_limit_stops_a_running_query():
    start = time.monotonic()
    with pytest.raises(time_limit.TooSlow), time_limit.seconds(0.2):
        time_limit.watch(sqlite3.connect(":memory:")).execute(ENDLESS).fetchone()
    assert time.monotonic() - start < 3


def test_a_stopped_search_is_never_taken_for_an_empty_one():
    with pytest.raises(time_limit.TooSlow), time_limit.seconds(0.1):
        try:
            time_limit.watch(sqlite3.connect(":memory:")).execute(ENDLESS).fetchone()
        except sqlite3.OperationalError:
            pass                              # as code does that treats a failed query as "nothing found"


def test_without_a_limit_nothing_is_stopped_and_other_errors_stay_what_they_are():
    con = time_limit.watch(sqlite3.connect(":memory:"))
    time_limit.check()
    assert con.execute("SELECT 1").fetchone() == (1,)
    with pytest.raises(sqlite3.OperationalError), time_limit.seconds(5):
        con.execute("SELECT * FROM missing")


@pytest.fixture()
def client(corpus: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("KAM_PLATFORM_DB", str(tmp_path / "platform.sqlite"))
    monkeypatch.setenv("KAM_OVERLAY_DB", str(tmp_path / "overlay.sqlite"))
    monkeypatch.setenv("KAM_WARM", "0")
    monkeypatch.setattr(security, "check_rate_limit", lambda *a, **k: (True, 0))
    with TestClient(kam_app.create_app()) as c:
        yield c


@pytest.mark.parametrize("path", ["/api/v1/corpus/search", "/api/v1/corpus/timeline"])
def test_the_website_asks_for_two_letters(client: TestClient, path: str):
    for q in ("a", "ş", "a*", "=a", "a b", "^.$", "*", "و"):
        r = client.get(path, params={"q": q})
        assert r.status_code == 400 and "two letters" in r.json()["detail"], q
    for q in ("ab", "at*", "o deniz", "水", "kitap"):
        assert client.get(path, params={"q": q}).status_code == 200, q


@pytest.mark.parametrize("path, limit, name", [("/api/v1/corpus/search", "SEARCH_SECONDS", "search_corpus"),
                                               ("/api/v1/corpus/timeline", "TIMELINE_SECONDS", "corpus_timeline")])
def test_a_search_that_takes_too_long_is_refused_and_not_kept(client: TestClient, monkeypatch: pytest.MonkeyPatch,
                                                              path: str, limit: str, name: str):
    with monkeypatch.context() as m:
        m.setattr(kam_app, limit, 0.1)
        m.setattr(bridge, name, lambda *a, **k: bridge._search_con().execute(ENDLESS).fetchone())
        r = client.get(path, params={"q": "kitap"})
        assert r.status_code == 400 and "too many records" in r.json()["detail"]
    assert client.get(path, params={"q": "kitap"}).status_code == 200
