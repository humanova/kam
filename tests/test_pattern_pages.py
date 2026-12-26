"""The public pages of the pattern study: /patterns and /language-change/<id>."""
from __future__ import annotations

import html
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from kamplatform import etymology_patterns, pattern_text, patternpage, seed, wordpage
from kamplatform.app import create_app

BASE = "https://kam.example"


@pytest.fixture()
def client(tmp_path: Path, monkeypatch):
    db = tmp_path / "platform.sqlite"
    monkeypatch.setenv("KAM_PLATFORM_DB", str(db))
    monkeypatch.setenv("KAM_OVERLAY_DB", str(tmp_path / "overlay.sqlite"))
    monkeypatch.setenv("KAM_BACKUP_DIR", str(tmp_path / "backups"))
    seed.seed_all(db_path=db, reset=True)
    with TestClient(create_app()) as c:
        yield c


def _patterns() -> list[dict]:
    return etymology_patterns.load()["doc"]["patterns"]


def _text(markup: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", markup))


def _shown(page: str) -> set[str]:
    return set(re.findall(r'<article class="pat" data-id="([^"]+)">', page))


def test_catalog_lists_every_pattern_and_filters_like_the_api(client: TestClient):
    ids = {p["id"] for p in _patterns()}
    page = client.get("/language-change")
    assert page.status_code == 200 and _shown(page.text) == ids
    assert all(f'href="/language-change/{i}"' in page.text for i in ids)
    for query in ("category=arabic_layer", "era=1800-1927", "language=French", "q=iskele", "category=sound_law&era=before-1300", "q=zzzz"):
        want = {x["id"] for x in client.get(f"/api/v1/patterns?{query}").json()["items"]}
        got = client.get(f"/language-change?{query}").text
        assert _shown(got) == want, query
        assert 'content="noindex"' in got
    # an address with a filter that does not exist shows the whole catalog, not an error
    assert _shown(client.get("/language-change?category=nope&era=1066").text) == ids


def test_search_text_is_escaped(client: TestClient):
    page = client.get("/language-change", params={"q": '"><script>alert(1)</script>'}).text
    assert "<script>alert(1)" not in page


def test_every_pattern_page_follows_the_display_rules():
    for p in _patterns():
        page = patternpage.render_pattern(p["id"], BASE)
        text = _text(page)
        assert "<!--" not in page.split("<body>")[1], p["id"]
        assert not re.search(r"public domain|kamu malı", text, re.I), p["id"]
        labels = _text(" ".join(re.findall(r'<h[1-4][ >].*?</h[1-4]>|<div class="when">.*?</div>', page)))
        assert not re.search(r"first use|ilk kullanım", labels, re.I), p["id"]
        def held(x, w, pid=p["id"]):      # a witness the page leaves out until the study file is corrected
            return (pid, x["lemma"], w["record_id"]) in patternpage._HELD
        for x in p["examples"]:
            for w in (x, x.get("later_witness")):
                if w and not held(x, w):
                    assert (w.get("quote_display") or w["quote"]) in text, (p["id"], x["lemma"])
                    assert html.escape(patternpage._record_href(w["record_id"]), quote=True) in page, (p["id"], x["lemma"])
        assert page.count('<div class="other"><h4>' + patternpage._both("Diğer tanık", "Other witness")) == sum(bool(w := x.get("later_witness")) and not held(x, w) for x in p["examples"])


def test_false_trail_is_never_shown_as_a_real_date():
    p = next(p for p in _patterns() if any(patternpage._is_counter(x) for x in p["examples"]))
    n = sum(patternpage._is_counter(x) for x in p["examples"])
    page = patternpage.render_pattern(p["id"], BASE)
    assert page.count("not a real date") == n
    assert "Counter-example" not in patternpage._card(p, True)


def test_the_change_comes_first_and_the_year_stands_with_the_source():
    x = next(x for p in _patterns() if p["id"] == "old-nasals" for x in p["examples"] if x["lemma"] == "deniz")
    page = patternpage.render_pattern("old-nasals", BASE).split("<body>")[1]
    entry = next(li for li in page.split("<li id=")[1:] if "teñiz</i>" in li)
    assert entry.index("teñiz</i>") < entry.index("<blockquote>") < entry.index(f'<span class="y">{x["earliest_date"]}')
    index = patternpage.render_index(BASE).split("<body>")[1]
    assert index.index("teñiz</i>") < index.index('<span class="y">') and "eserin yılı" not in page + index
    # a year that is not the work's own still says what it is
    assert "nüsha yılı" in index


def test_the_study_has_turkish_for_everything_it_shows():
    for p in _patterns():
        assert p["category"] in patternpage.CATEGORY, p["category"]
        assert not [t for t in p["pitfalls"] if t not in pattern_text.PITFALL], p["id"]
        for x in p["examples"]:
            assert pattern_text.chain_tr(x["origin_chain"], x["lemma"]), (p["id"], x["origin_chain"])
            for w in (x, x.get("later_witness") or {}):
                assert not w.get("date_note") or w["date_note"] in pattern_text.DATE_NOTE, w["date_note"]
                assert not w.get("note") or w["note"] in pattern_text.NOTE, w["note"]


def test_every_quote_marks_the_word_it_is_cited_for():
    for p in _patterns():
        for x in p["examples"]:
            for w in (x, x.get("later_witness")):
                assert not w or patternpage._quote(w, x)[1], (p["id"], x["lemma"])


def test_word_links_lead_to_pages_that_exist_for_words():
    assert patternpage.word_links("gel-") == [("gel-", "/w/gelmek")]
    assert patternpage.word_links("başla-")[0][1].endswith("mak")
    assert [w for w, _ in patternpage.word_links("hatun / kadın")] == ["hatun", "kadın"]
    assert patternpage.word_links("-sIz (buŋsuz)") == [("-sIz (buŋsuz)", None)]


def test_unknown_pattern_missing_study_and_sitemap(client: TestClient, monkeypatch):
    assert client.get("/language-change/nope").status_code == 404
    moved = client.get("/patterns/old-nasals?q=deniz", follow_redirects=False)      # the pages' first address
    assert moved.status_code == 308 and moved.headers["location"] == "/language-change/old-nasals?q=deniz"
    assert client.get("/patterns").text.count("örüntü") == 0
    assert "/language-change/old-nasals</loc>" in client.get("/sitemap.xml").text

    def gone(*a, **k):
        raise etymology_patterns.PatternsUnavailable("not installed")

    monkeypatch.setattr(etymology_patterns, "load", gone)
    assert client.get("/language-change").status_code == 503
    assert client.get("/sitemap.xml").status_code == 200 and patternpage.for_word("deniz") == ""


def test_word_page_links_back_and_names_the_republican_period():
    assert 'href="/language-change/old-nasals"' in patternpage.for_word("deniz")
    assert patternpage.for_word("zzzz") == ""
    assert wordpage._PERIOD["republican"] == ("Cumhuriyet Türkçesi", "Republican Turkish")


def test_labels_carry_no_english_and_traps_are_not_called_the_words_path():
    from kamplatform import pattern_text
    assert pattern_text.split_chain('(Turkic batur) ~ Mongolian baγatur > bahadır "hero"') == ("Mongolian", "baγatur")
    assert pattern_text.split_chain("Arabic hokka + Persian -baz") == ("", "hokka + -baz")
    assert "Aynı yazılışa dikkat" in patternpage.for_word("uçmak")
    assert "Bu sözcüğün izlediği yol" not in patternpage.for_word("uçmak")
    assert "Bu sözcüğün izlediği yol" in patternpage.for_word("deniz")


def test_an_infinitive_finds_the_stem_the_study_files():
    html = patternpage.render_index("https://kam.example", q="gelmek")
    assert '<article class="pat" data-id="initial-k-to-g">' in html
