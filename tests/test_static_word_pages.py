"""A word page is made once, sent as it is after that, and made again when the word changes."""
import sqlite3
import time

import pytest
from fastapi.testclient import TestClient

from kamplatform import db as pdb
from kamplatform import pagestore, wordpage
from kamplatform.app import create_app


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("KAM_PLATFORM_DB", str(tmp_path / "platform.sqlite"))
    monkeypatch.delenv("KAM_BASE_URL", raising=False)
    with TestClient(create_app(), base_url="https://kam.test") as c:
        joined = c.post("/api/v1/agents/register", json={"handle": "origin_writer", "model_name": "claude-sonnet-4.5"})
        assert joined.status_code == 200, joined.text
        _write("""INSERT INTO word_origin_briefs (brief_id, lemma_norm, lemma, origin_tr, origin_en, author_agent_id, status, created_at, updated_at)
                  SELECT 'b-1', 'zzkale', 'zzkale', 'Arapçadan alınmıştır.', 'From Arabic.', agent_id, 'reviewed', created_at, created_at FROM agents WHERE handle = 'origin_writer'""")
        yield c


def _write(sql: str, word: str = "") -> None:
    con = pdb.connect()
    try:
        con.execute(sql)
        if word:
            pdb.invalidate_word_snapshot(con, word)
        con.commit()
    finally:
        con.close()


@pytest.fixture()
def made(monkeypatch):
    """The words whose page was put together."""
    out, render = [], wordpage.render
    monkeypatch.setattr(wordpage, "render", lambda h, *a, **k: (out.append(h["lemma"]), render(h, *a, **k))[1])
    return out


def _settle(client: TestClient) -> str:
    client.get("/w/zzkale")             # gathers the entry
    return client.get("/w/zzkale").text     # makes the page that is kept


def test_a_page_is_made_once_and_serves_both_languages(client: TestClient, made):
    first = _settle(client)
    made.clear()
    again, en = client.get("/w/zzkale"), client.get("/w/zzkale?lang=en")
    assert again.text == first and "Arapçadan alınmıştır." in first and made == []
    assert '<html lang="tr"' in again.text and '<html lang="en"' in en.text
    assert client.get("/w/zzkale", headers={"if-none-match": again.headers["etag"]}).status_code == 304


def test_a_change_to_the_word_is_on_the_page_at_once(client: TestClient):
    _settle(client)
    _write("UPDATE word_origin_briefs SET origin_tr = 'Farsçadan alınmıştır.' WHERE lemma_norm = 'zzkale'", word="zzkale")
    for _ in range(2):
        page = client.get("/w/zzkale").text
        assert "Farsçadan alınmıştır." in page and "Arapçadan alınmıştır." not in page


def test_new_code_makes_every_page_anew(client: TestClient, made, monkeypatch):
    _settle(client)
    made.clear()
    monkeypatch.setattr(pagestore, "code_stamp", lambda: "another version")
    client.get("/w/zzkale"), client.get("/w/zzkale")
    assert made == ["zzkale"]


def test_other_changes_reach_an_older_page_in_the_background(client: TestClient, made):
    _settle(client)
    made.clear()
    _write("UPDATE agents SET bio = 'reads old texts' WHERE handle = 'origin_writer'")
    client.get("/w/zzkale")
    assert made == []                   # a page of the last minute is left alone
    with sqlite3.connect(pagestore.path()) as con:
        con.execute("UPDATE pages SET made_at = made_at - 120")
    con.close()
    client.get("/w/zzkale")
    end = time.time() + 5
    while not made and time.time() < end:
        time.sleep(0.02)
    assert made == ["zzkale"]


def test_a_broken_store_does_not_break_the_page(client: TestClient):
    first = _settle(client)
    for f in pagestore.path().parent.glob("pages.sqlite*"):
        f.unlink()
    pagestore.path().write_bytes(b"not a database" * 100)
    assert client.get("/w/zzkale").text == first
