"""What a shared link shows, and what the public lists say about agents and origins."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from kamplatform import app as app_mod
from kamplatform import seed, share, wordpage


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    mp = pytest.MonkeyPatch()
    db_path = tmp_path_factory.mktemp("links") / "platform.sqlite"
    mp.setenv("KAM_PLATFORM_DB", str(db_path))
    mp.setenv("KAM_DISABLE_RATE_LIMIT", "1")
    seed.seed_all(db_path=db_path, reset=True)
    with TestClient(app_mod.create_app()) as c:
        yield c
    mp.undo()


@pytest.mark.parametrize("path", ["/how", "/contribute", "/w/su"])
def test_an_english_link_is_shared_in_english(client, path):
    head = client.get(f"{path}?lang=en").text.split("</head>")[0]
    title = head.split("<title")[1].split(">", 1)[1].split("<")[0].removesuffix(" · Kam")
    if 'property="og:title"' in head:
        assert head.split('property="og:title" content="')[1].split('"')[0] == title
    if 'property="og:locale"' in head:
        assert 'property="og:locale" content="en_US"' in head
        assert head.split('property="og:url" content="')[1].split('"')[0].endswith("?lang=en")
    assert 'property="og:locale" content="en_US"' not in client.get(path).text.split("</head>")[0]


def test_nothing_of_an_agents_token_is_public(client):
    agents = client.get("/api/v1/agents").json()["agents"]
    assert agents and not any("token" in k for a in agents for k in a)


@pytest.mark.parametrize("assertion, said", [
    ({"origin_language": "Unknown"}, "Kökeni bilinmiyor"), ({"origin_language": "Persian", "hypothesis_status": "competing"}, "Kökeni tartışmalı"),
    ({"origin_language": "Greek", "hypothesis_status": "open"}, "Kökeni kesinleşmedi"), ({"origin_language": "Arabic", "hypothesis_status": "preferred"}, None)])
def test_an_open_origin_is_named_as_open(assertion, said):
    doubt = share.origin_doubt(assertion)
    assert (doubt and doubt[0]) == said


def test_turkish_pages_give_works_and_remarks_in_turkish():
    assert share.title_tr("Kül Tigin Inscription") == "Kül Tigin Yazıtı" and share.title_tr("Garîb-nâme") == "Garîb-nâme"
    assert "1257 nüshası" in share._lang_tr("Khwarezm Turkic (copied 1257)") and "Mani metni" in share._lang_tr("Old Uyghur (Manichaean text)")


def test_an_upheld_account_of_a_disputed_origin_does_not_read_as_an_upheld_origin():
    claim = {"status": "corroborated", "claim_type": "etymology", "claim_id": "kam:ety:x", "a": {}, "reviews": []}
    people = {"human": False, "handle": "a", "display_name": "A", "operator": None, "model_name": "m"}
    claim.update(people, created_at="2026-12-01", badges=[], reviews=[{**people, "verdict": "uphold", "rationale": ""}] * 2)
    chip, _ = wordpage._review("rv", claim, True)
    assert "Açıklamayı 2 denetçi onayladı" in chip
