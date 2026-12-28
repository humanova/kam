"""Inscriptions link to their page on belgu.org, in the reader's language."""
from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from kamplatform import app as kam_app
from kamplatform import inscriptions, wordpage

STONE = "bitig:oid17"


def test_only_inscriptions_have_a_page():
    assert inscriptions.page(STONE) == "https://belgu.org/tr/f/tb-12/" and inscriptions.page(STONE, "en") == "https://belgu.org/en/f/tb-12/"
    assert inscriptions.page("turkicacademy:katalog:i-cilt-i-bolum:TB-107").startswith("https://belgu.org/tr/f/")
    assert all(inscriptions.page(w) is None for w in ("bitig:oid0", "bitig:oid17:6", "ktb_ekitap:garib_name", "", None))


def test_the_word_page_links_to_it_in_both_languages():
    for shown in (wordpage._originals(STONE), wordpage._originals(STONE, STONE + ":6")):
        assert '<a class="orig" lang="tr" href="https://belgu.org/tr/f/tb-12/"' in shown and "Belgü’de aç" in shown
        assert '<a class="orig" lang="en" href="https://belgu.org/en/f/tb-12/"' in shown and "Open on Belgü" in shown
        assert "bitig.kz" not in shown and shown.count("<a ") == 2


@pytest.mark.parametrize("ask", [{"work_id": STONE}, {"record_id": STONE + ":6"}])
def test_the_source_menu_links_to_it(ask, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("KAM_PLATFORM_DB", str(tmp_path / "platform.sqlite"))
    with TestClient(kam_app.create_app(), base_url="https://kam.test") as client:
        info = client.get("/api/v1/corpus/downloads", params=ask).json()
        other = client.get("/api/v1/corpus/downloads", params={"work_id": "ktb_ekitap:garib_name"}).json()
    assert info["original_url"] == "https://belgu.org/tr/f/tb-12/" and info["original_url_en"] == "https://belgu.org/en/f/tb-12/"
    assert "original_url_en" not in other
