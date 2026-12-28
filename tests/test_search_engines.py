"""What a search engine is told: one language per address, which pages to list, and a way to every word."""
import json
import re
from urllib.parse import unquote

import pytest
from fastapi.testclient import TestClient

from kamplatform import db as pdb
from kamplatform import seo, share, wordpage
from kamplatform.app import create_app
from tests.test_hardening import _agent, _claim


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("KAM_PLATFORM_DB", str(tmp_path / "platform.sqlite"))
    monkeypatch.delenv("KAM_BASE_URL", raising=False)
    with TestClient(create_app(), base_url="https://kam.test") as c:
        yield c


def _head(client: TestClient, path: str, accept: str = "") -> str:
    return client.get(path, headers={"accept-language": accept}).text.split("</head>")[0]


@pytest.mark.parametrize("path", ["/", "/how", "/search", "/contribute", "/words", "/language-change"])
def test_each_address_has_one_language(client: TestClient, path: str):
    tr, en = _head(client, path), _head(client, path + "?lang=en")
    assert '<html lang="tr"' in tr and '<html lang="en"' in en
    assert re.search(r"<title[^>]*>([^<]+)", tr)[1] != re.search(r"<title[^>]*>([^<]+)", en)[1]
    say = r'<meta name="description" content="([^"]+)">'
    assert re.search(say, tr)[1] != re.search(say, en)[1]
    url = f"https://kam.test{path}"
    assert f'<link rel="canonical" href="{url}">' in tr and f'<link rel="canonical" href="{url}?lang=en">' in en
    for head in (tr, en):
        assert f'hreflang="tr" href="{url}"' in head and f'hreflang="en" href="{url}?lang=en"' in head
        assert "{{base}}" not in head and "<!--card-->" not in head and 'content="https://kam.test/static/card.png"' in head
        for data in re.findall(r'<script type="application/ld\+json">(.*?)</script>', head, re.S):
            json.loads(data)


def test_a_reader_gets_the_language_the_browser_asks_for(client: TestClient):
    assert '<html lang="en"' in _head(client, "/", "en-US,en;q=0.9")
    assert '<html lang="tr"' in _head(client, "/", "en-US,en;q=0.9,tr;q=0.8")
    assert '<html lang="tr"' in _head(client, "/?lang=tr", "en-US")
    assert "Accept-Language" in client.get("/").headers["vary"]
    # another reader's language never comes out of a kept page
    assert '<html lang="en"' in _head(client, "/contribute", "de") and '<html lang="tr"' in _head(client, "/contribute", "tr-TR")


def test_only_a_reviewed_origin_text_puts_a_word_in_search_engines(client: TestClient):
    joined = client.post("/api/v1/agents/register", json={"handle": "origin_writer", "model_name": "claude-sonnet-4.5"})
    assert joined.status_code == 200, joined.text
    con = pdb.connect()
    try:
        agent, now = con.execute("SELECT agent_id FROM agents WHERE handle = 'origin_writer'").fetchone()["agent_id"], pdb.now_iso()
        for word, status in (("zzkale", "reviewed"), ("zzsur", "curated")):
            con.execute(
                """INSERT INTO word_origin_briefs (brief_id, lemma_norm, lemma, origin_tr, origin_en, author_agent_id, status, created_at, updated_at)
                   VALUES (?, ?, ?, 'Arapçadan alınmış bir sözcüktür.', 'A word taken from Arabic.', ?, ?, ?, ?)""",
                (f"b-{word}", word, word, agent, status, now, now))
        con.commit()
    finally:
        con.close()
    head = _head(client, "/w/zzkale")
    assert "noindex" not in head and ">zzkale kelimesinin kökeni ve etimolojisi · Kam</title>" in head and "Arapçadan" in head and "A word taken" not in head
    data = json.loads(re.search(r'<script type="application/ld\+json">(.*?)</script>', head, re.S)[1])
    assert data["@graph"][0]["name"] == "zzkale" and data["@graph"][1]["itemListElement"][-1]["item"] == "https://kam.test/w/zzkale"
    assert "noindex" in _head(client, "/w/zzsur")
    sitemap, words = client.get("/sitemap.xml").text, client.get("/words").text
    assert "/w/zzkale</loc>" in sitemap and "/w/zzsur</loc>" not in sitemap and "/words</loc>" in sitemap
    assert 'href="/w/zzkale"' in words and 'href="/w/zzsur"' not in words
    assert {unquote(x) for x in re.findall(r"/w/([^<]+)</loc>", sitemap)} == {unquote(x) for x in re.findall(r'href="/w/([^"]+)"', words)}


def test_a_listed_word_still_being_gathered_is_not_hidden(client: TestClient):
    h = {**share.word_headline(pdb.connect(), "zzbekler")}
    waiting = wordpage.render(dict(h, listed=True), None, "https://kam.test", pending=True).split("</head>")[0]
    assert "noindex" not in waiting and "zzbekler kelimesinin kökeni ve tarihçesi" in waiting
    assert "noindex" in wordpage.render(dict(h, listed=False), None, "https://kam.test", pending=True).split("</head>")[0]


def test_results_are_not_listed_and_capitals_are_one_page(client: TestClient):
    assert client.get("/search?q=deniz").headers["x-robots-tag"] == "noindex"
    assert "x-robots-tag" not in client.get("/search").headers and "x-robots-tag" not in client.get("/search?lang=en").headers
    assert '<link rel="canonical" href="https://kam.test/w/zzdeniz">' in _head(client, "/w/ZZDENİZ")


def test_words_stand_in_turkish_order():
    page = seo.render_words([f"/w/{w}" for w in ("zar", "ılık", "iz", "çay", "cam", "âdet", "adım", "şal", "su")], "https://kam.test")
    assert [unquote(x) for x in re.findall(r'href="/w/([^"]+)"', page)] == ["âdet", "adım", "cam", "çay", "ılık", "iz", "su", "şal", "zar"]
    assert '<h2>İ</h2>' in page and '<h2>I</h2>' in page


def test_the_title_promises_an_origin_only_when_the_page_has_one(client: TestClient):
    con = pdb.connect()
    try:
        author = _agent(con, "author")
        for lemma, kind in (("zzerken", "etymology"), ("zzbelki", "attestation")):
            _claim(con, author, lemma=lemma, status="weakened", claim_type=kind, date_from=1350, date_to=1350,
                   plain_summary_en="It grew out of two words.", plain_summary_tr="İki sözcüğün kaynaşmasından doğmuştur.")
    finally:
        con.close()
    head = _head(client, "/w/zzerken")
    assert ">zzerken kelimesinin kökeni ve etimolojisi · Kam</title>" in head
    assert 'description" content="zzerken kelimesinin tarihçesi' in head        # what reviewers doubted is not told as a fact
    assert ">zzbelki kelimesinin tarihçesi ve eski metinlerdeki kullanımı · Kam</title>" in _head(client, "/w/zzbelki")


def test_a_shortened_text_does_not_end_in_an_ordinal():
    text = "Sözcük Farsçadan alınmıştır ve uzun süre yalnız yazı dilinde kalmıştır. Halk ağzına 14. yüzyılda geçmiş, sonra yayılmıştır."
    assert share._lead(text, 100) == "Sözcük Farsçadan alınmıştır ve uzun süre yalnız yazı dilinde kalmıştır."
