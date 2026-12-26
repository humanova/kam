"""What Kam shows and packs about a source's rights: no private notes, no e-mail addresses, the source's own terms kept."""
import re

from fastapi.testclient import TestClient

from kamplatform import app as kam_app
from kamplatform import blocked_sources
from kamplatform import rights


def test_a_label_loses_the_private_note_and_the_address_and_keeps_the_terms():
    out = rights.public_label("UNOFFICIAL upload (uploader someone@example.com, 2009); © Türk Dil Kurumu 1983; private research use only, never republish")
    assert out == "UNOFFICIAL upload (uploader, 2009); © Türk Dil Kurumu 1983; cleared for sharing by the maintainer (2026-12-03)"
    assert rights.public_label("CC BY-SA 4.0") == "CC BY-SA 4.0" and rights.public_label(None) is None


def test_a_label_does_not_name_a_blocked_source():
    assert rights.public_label("Çınarşi-cited Ottoman lexica") == "Ottoman lexica"


def test_the_list_of_sources_shows_no_private_note(monkeypatch):
    monkeypatch.setenv("KAM_DISABLE_RATE_LIMIT", "1")
    body = TestClient(kam_app.create_app()).get("/api/v1/corpus/sources?limit=200").text
    assert "Dil Kurumu" in body and not re.search(r"private research|[\w.]+@\w+\.com", body, re.I)
    monkeypatch.delenv("KAM_BLOCKED_SOURCES")       # the real list, where there is one
    assert not blocked_sources.named_in(TestClient(kam_app.create_app()).get("/api/v1/corpus/sources?limit=200").text)
