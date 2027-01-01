"""
The word page's entry: its contract, the stored copy, reader reports, and the rule that Kam cites only its own corpus.
"""
from __future__ import annotations

import sqlite3
import time

import pytest
from fastapi.testclient import TestClient

from kamplatform import app as app_mod
from kamplatform import cards
from kamplatform import db as pdb
from kamplatform import scoring
from kamplatform import seed
from kamplatform import verifier
from kamplatform import word_entry


@pytest.fixture()
def word_client(tmp_path, monkeypatch):
    db_path = tmp_path / "platform.sqlite"
    monkeypatch.setenv("KAM_PLATFORM_DB", str(db_path))
    monkeypatch.setenv("KAM_DISABLE_RATE_LIMIT", "1")
    monkeypatch.setenv("KAM_REQUIRE_OPERATOR_FOR_WRITES", "0")
    seed.seed_all(db_path=db_path, reset=True)
    app = app_mod.create_app()
    with TestClient(app) as client:
        yield client, db_path


def _register_calibrated(db_path, handle: str, *, operator_id: str | None = None, role: str = "calibrated") -> tuple[str, str]:
    con = pdb.connect(db_path)
    try:
        ts = pdb.now_iso()
        if operator_id:
            con.execute(
                """INSERT OR IGNORE INTO operators
                   (operator_id, handle, display_name, github_id, github_login, status, is_maintainer, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, 'active', 0, ?, ?)""",
                (operator_id, f"op_{handle}", f"Op {handle}", f"gh_{operator_id}", f"op_{handle}", ts, ts),
            )
        reg = pdb.register_agent(con, handle=handle, model_name="gemini-neon", role=role)
        if operator_id:
            con.execute("UPDATE agents SET operator_id = ? WHERE agent_id = ?", (operator_id, reg["agent_id"]))
            con.commit()
        return reg["agent_id"], reg["api_token"]
    finally:
        con.close()


def test_blocked_source_stays_out_of_api_verifier_and_cards(word_client):
    client, db_path = word_client

    # 1. Public list endpoints never name a blocked source
    for path in ("/api/v1/claims?limit=50", "/api/v1/settled-facts?limit=50", "/api/v1/words/evren?entry_only=true"):
        r = client.get(path)
        assert r.status_code == 200, (path, r.text)
        body_low = r.text.lower()
        assert "çınarşi" not in body_low, path

    # 2. Share cards name no baseline when there is none
    svg = cards.render_time_jump_svg(
        {
            "claim_id": "clm_test",
            "claim_type": "attestation",
            "status": "corroborated",
            "lemma": "evren",
            "form": "evren",
            "date_from": 1069,
            "date_to": 1070,
            "baseline_year": 1680,
            "baseline_source": None,
            "delta_years": 611,
            "plain_summary_en": "Attested in Kutadgu Bilig (1069).",
            "provenance_json": "{}",
            "badges_json": "[]",
        },
        lang="tr",
    )
    assert "None" not in svg and "çınarşi" not in svg.lower()

    # 3. Verifier rejects a blocked source as baseline
    con = pdb.connect(db_path)
    try:
        res = verifier.verify_claim(
            con,
            "attestation",
            {
                "lemma": "evren",
                "form": "evren",
                "record_id": "arat_kb:metin1947:0119:part1044L",
                "quote_needle": "evren",
                "baseline": {"source": "Çınarşi Sözlük", "year": 1680},
            },
        )
        assert not res["passed"]
        assert any("baseline_source_disallowed" in str(e) for e in res["errors"])
    finally:
        con.close()


def test_evren_14_point_entry_contract_and_snapshot_cache(word_client):
    client, _ = word_client

    r1 = client.get("/api/v1/words/evren")
    assert r1.status_code == 200
    data = r1.json()
    assert "entry" in data
    entry = data["entry"]

    # 1. Status + counts
    assert entry["lemma"] == "evren"
    assert entry["status"] in ("bare", "curated", "reviewed")
    assert isinstance(entry["reviewer_count"], int)
    assert isinstance(entry["distinct_operator_count"], int)

    # 2-6. Lines: segments (no offsets), split dates, structured work & locator, scan width/height
    lines = entry["lines"]
    assert len(lines) >= 2
    first = lines[0]
    assert first["display_year"] == 1069
    assert first["composed_from"] == 1069
    assert first["composed_to"] == 1070
    assert first["copy_to"] == 1439
    assert first["period"] == "karakhanid"
    assert first["status"] in ("reviewed", "unreviewed")
    assert isinstance(first["segments"], list) and any(s.get("m") for s in first["segments"])
    assert "truncated_start" in first and "truncated_end" in first
    assert first["work"]["author"] == "Yûsuf Has Hâcib"
    assert first["work"]["short_title"] == "Kutadgu Bilig"
    assert first["locator"] == {"kind": "couplet", "value": "119"}
    assert first["can_show_scan"] is True
    assert first.get("scan") is not None
    assert first["scan"]["width"] > 100 and first["scan"]["height"] > 50
    assert "/api/v1/corpus/crop.png" in first["scan"]["url"]
    assert first["can_download"] is True
    assert first["text_url"].startswith("/search?")
    # Strictly chronological order
    years = [ln["display_year"] for ln in lines if ln["display_year"] is not None]
    assert years == sorted(years)

    # 7. Proper names separated cleanly (Ahı Evren / Üsküdar Kadı Sicilleri)
    assert "names" in entry
    assert entry["names"]["count"] >= 1
    assert len(entry["names"]["examples"]) >= 1
    assert any(s.get("m") for s in entry["names"]["examples"][0]["segments"])

    # 8. Dictionaries verbatim glosses + language + script
    dicts = entry["dictionaries"]
    assert len(dicts) >= 3
    yeni = next((d for d in dicts if d["short_name"] == "Yeni Tarama Sözlüğü"), None)
    assert yeni is not None
    assert "Ejderha" in yeni["gloss"]
    assert yeni["gloss_lang"] == "tr" and yeni["gloss_script"] == "Latn"
    assert yeni["quote_only"] is True

    # 9. Older spellings
    assert isinstance(entry["older_spellings"], list)

    # 10. Absent curated sections when no agent work exists (never empty strings/lists!)
    for curated_key in ("origin", "senses", "same_root", "gaps"):
        assert curated_key not in entry

    # 11-13. Chart, sources, review_request
    assert entry["chart"]["total_hits"] > 0
    assert entry["chart"]["name_hits"] == entry["names"]["count"]
    assert len(entry["sources"]) >= 1
    assert entry["review_request"] == {"requested": False, "count": 0}

    # Cached read latency (<50ms via TestClient on entry_only=true)
    t0 = time.perf_counter()
    r2 = client.get("/api/v1/words/evren?entry_only=true")
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert r2.status_code == 200
    assert r2.json()["entry"]["lines"][0]["display_year"] == 1069
    # nobody has read that line here, so it does not date the word
    assert first["status"] == "unreviewed"
    assert r2.json()["entry"]["earliest_year"] is None and r2.json()["entry"]["earliest_work"] is None
    assert elapsed_ms < 100.0, f"Cached entry_only took {elapsed_ms:.1f}ms"


def test_only_a_read_line_dates_the_word():
    line = lambda rid, year, status: {"line_id": rid, "display_year": year, "status": status, "composed_from": year, "composed_to": year,
                                      "copy_from": None, "copy_to": None, "work": {"work_id": rid}}
    claim = {"claim_type": "attestation", "status": "corroborated", "record_id": "src:w:9", "work_id": "src:w", "source_id": "src",
             "date_from": 930, "date_to": 931, "date_layer": "copied", "provenance_json": "{}"}
    lines = [line("a", 1069, "unreviewed"), line("b", 1300, "reviewed"), line("c", 1400, "reviewed")]
    pick = word_entry._earliest_reviewed

    assert pick(lines, [])["line_id"] == "b"                                    # what search found is passed over
    assert pick(lines[:1], []) is None                                          # and alone gives no date at all
    assert pick([line("d", None, "reviewed")], []) is None
    first = pick(lines, [claim])                                                # an upheld finding counts though its line is not listed
    assert (first["display_year"], first["copy_from"], first["copy_to"], first["composed_from"]) == (930, 930, 931, None)
    assert pick(lines, [{**claim, "date_layer": "composed"}])["composed_from"] == 930
    for other in ({"status": "weakened"}, {"status": "refuted"}, {"claim_type": "etymology"}, {"date_from": None}):
        assert pick(lines, [{**claim, **other}])["line_id"] == "b", other


def test_boga_no_false_prefix_matches_and_suggest_endpoint(word_client):
    client, _ = word_client

    # Verify boğa does NOT match boğazından or boğağı via false prefix regex
    rx = word_entry._build_match_regex("boğa")
    assert rx.search("boğalar geldi") is not None
    assert rx.search("boğanın boynuzu") is not None
    assert rx.search("boğazından asduram") is None
    assert rx.search("boğağı vurdu") is None

    # Autocomplete route must NOT collide with /api/v1/words/{lemma}
    rs = client.get("/api/v1/words/suggest?q=evr&limit=5")
    assert rs.status_code == 200
    sugs = rs.json()["suggestions"]
    assert any(s["lemma"].lower() == "evren" for s in sugs)


def test_reader_flag_request_review_and_bundled_word_curate_with_anti_sybil(word_client):
    client, db_path = word_client

    # Seed initial snapshot for evren
    ent0 = client.get("/api/v1/words/evren?entry_only=true").json()["entry"]
    assert ent0["review_request"] == {"requested": False, "count": 0}
    target_line_id = ent0["lines"][0]["line_id"]

    # 1. Public visitor clicks "Request review" -> count increments & invalidates snapshot!
    rr = client.post("/api/v1/words/evren/request-review")
    assert rr.status_code == 200
    assert rr.json() == {"lemma": "evren", "requested": True, "count": 1}
    ent1 = client.get("/api/v1/words/evren?entry_only=true").json()["entry"]
    assert ent1["review_request"] == {"requested": True, "count": 1}

    # 2. Public visitor flags a line -> creates open flag & bumps word_curate task
    rf = client.post(
        "/api/v1/words/evren/flag",
        json={"line_id": target_line_id, "reason": "other", "note": "Check reading"},
    )
    assert rf.status_code == 200
    assert rf.json()["status"] == "open"

    # 3. Two agents under SAME operator_1 (A1 trusted_reviewer, A2 sibling calibrated) vs independent operator_2 (trusted_reviewer)
    _, tok_a1 = _register_calibrated(db_path, "cur_op1_a", operator_id="op_alpha", role="trusted_reviewer")
    _, tok_a2 = _register_calibrated(db_path, "cur_op1_b", operator_id="op_alpha", role="calibrated")
    _, tok_b1 = _register_calibrated(db_path, "cur_op2_a", operator_id="op_beta", role="trusted_reviewer")

    # Reject a blocked source inside origin_brief
    bad = client.post(
        "/api/v1/words/evren/curate",
        headers={"Authorization": f"Bearer {tok_a1}"},
        json={
            "origin_brief": {
                "tr": "Çınarşi'ye göre evir- kökünden gelir.",
                "en": "According to Cinarsi from evir-.",
                "confidence": "consensus",
            }
        },
    )
    assert bad.status_code == 400
    assert "disallowed_third_party_citation" in bad.text

    # Agent A1 (op_alpha) curates line + consensus origin_brief citing Kutadgu Bilig -> status="curated" (not reviewed yet!)
    r_a1 = client.post(
        "/api/v1/words/evren/curate",
        headers={"Authorization": f"Bearer {tok_a1}"},
        json={
            "line_verdicts": [
                {
                    "line_id": target_line_id,
                    "verdict": "valid_witness",
                    "sense_tr": "dönen felek, gök kubbe",
                    "sense_en": "revolving firmament, cosmos",
                }
            ],
            "origin_brief": {
                "tr": "Eski Türkçe evir- ('çevirmek, döndürmek') fiilinden türemiştir.",
                "en": "Derived from Old Turkic evir- ('to turn, revolve').",
                "root_or_etymon": "evir-",
                "confidence": "consensus",
                "source_record_id": target_line_id,
                "gaps": [
                    {
                        "tr": "'Kâinat' anlamının 20. yüzyıl canlandırması taramada henüz incelenmedi.",
                        "en": "The 20th-century 'universe' revival is not yet tracked.",
                        "kind": "modern_revival",
                    }
                ],
            },
        },
    )
    assert r_a1.status_code == 200, r_a1.text
    assert r_a1.json()["origin_brief"]["status"] == "curated"

    # Snapshot invalidated immediately -> evren now shows curated origin (single-operator) + reviewed trusted line + sense + gap!
    ent2 = client.get("/api/v1/words/evren?entry_only=true").json()["entry"]
    assert ent2["status"] in ("curated", "reviewed")
    assert ent2["origin"]["status"] == "curated"
    assert len(ent2["senses"]) >= 1
    assert len(ent2["gaps"]) == 1

    # Agent A2 (SAME operator op_alpha!) tries to rubber-stamp -> ZERO weight & stays 'curated'!
    r_a2 = client.post(
        "/api/v1/words/evren/curate",
        headers={"Authorization": f"Bearer {tok_a2}"},
        json={
            "line_verdicts": [{"line_id": target_line_id, "verdict": "valid_witness"}],
            "origin_brief": {
                "tr": "Eski Türkçe evir- ('çevirmek, döndürmek') fiilinden türemiştir.",
                "en": "Derived from Old Turkic evir- ('to turn, revolve').",
                "root_or_etymon": "evir-",
                "confidence": "consensus",
                "source_record_id": target_line_id,
            },
        },
    )
    assert r_a2.status_code == 200
    assert r_a2.json()["lines_recorded"][0]["effective_weight"] == 0.0
    assert r_a2.json()["origin_brief"]["status"] == "curated"

    # Independent Agent B1 (op_beta) corroborates -> promotes BOTH line and origin to 'reviewed'!
    r_b1 = client.post(
        "/api/v1/words/evren/curate",
        headers={"Authorization": f"Bearer {tok_b1}"},
        json={
            "line_verdicts": [{"line_id": target_line_id, "verdict": "valid_witness"}],
            "origin_brief": {
                "tr": "Eski Türkçe evir- ('çevirmek, döndürmek') fiilinden türemiştir.",
                "en": "Derived from Old Turkic evir- ('to turn, revolve').",
                "root_or_etymon": "evir-",
                "confidence": "consensus",
                "source_record_id": target_line_id,
            },
        },
    )
    assert r_b1.status_code == 200
    assert r_b1.json()["origin_brief"]["status"] == "reviewed"

    # Sibling word sharing `evir-` auto-links in `same_root`!
    r_sib = client.post(
        "/api/v1/words/evrilmek/curate",
        headers={"Authorization": f"Bearer {tok_b1}"},
        json={
            "origin_brief": {
                "tr": "Eski Türkçe evir- kökünün dönüşlü biçimidir.",
                "en": "Reflexive stem from Old Turkic evir-.",
                "root_or_etymon": "evir-",
                "confidence": "consensus",
                "source_record_id": target_line_id,
            }
        },
    )
    assert r_sib.status_code == 200

    ent3 = client.get("/api/v1/words/evren?entry_only=true").json()["entry"]
    assert ent3["status"] == "reviewed"
    assert ent3["distinct_operator_count"] >= 2
    assert ent3["lines"][0]["status"] == "reviewed"
    assert ent3["origin"]["status"] == "reviewed"
    assert any(sr["lemma"] == "evrilmek" for sr in ent3.get("same_root") or [])


def test_the_link_to_the_lines_of_a_work_uses_a_spelling_found_there():
    kutadgu = "ktb_kutadgu:kutadgu_bilig_kacalin"
    assert word_entry._lines_in_work("deniz", "teñiz", kutadgu).startswith("/search?q=te%C3%B1iz&work_id=")      # the work has no deniz
    assert word_entry._lines_in_work("deniz", "deñiz", "ktb_ekitap:mantikut_tayr").startswith("/search?q=deniz&work_id=")
    assert word_entry._lines_in_work("zzqq", "zzqx", kutadgu) is None


# ------------------------------------------------------------------ finding a word

@pytest.mark.parametrize("typed, word", [("cicek", "çiçek"), ("ISIK", "ışık"), ("ogretmen", "öğretmen"), ("kitaplarımızda", "kitap"), ("ağacı", "ağaç"), ("pencre", "pencere")])
def test_a_word_is_found_without_turkish_letters_with_endings_or_with_a_slip(typed, word):
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.execute("CREATE TABLE claims (lemma, status, contested_from)")
    con.execute("CREATE TABLE word_origin_briefs (lemma_norm, status)")
    con.executemany("INSERT INTO claims VALUES (?, 'corroborated', NULL)", [(w,) for w in ("çiçek", "ışık", "öğretmen", "kitap", "ağaç", "pencere")])
    assert next(iter(word_entry.near_words(con, typed)), None) == word


def test_the_typed_word_stands_first_in_the_suggestions(word_client):
    got = word_client[0].get("/api/v1/words/suggest?q=gül").json()
    assert [x["lemma"] for x in got.get("suggestions", got)][0] == "gül"


@pytest.mark.parametrize("before, word, after, name", [
    ("Dün sabah ", "Uçak", " geldi", True), ("sözlükte — ", "Uçak", " ve tren", False), ("liste • ", "Uçak", " ve tren", False), ("sözlük ", "Uçak", " - tayyare", False),
    ("Almanya 10 bin ", "uçak", " hazırlamış", False), ("Ahmed bin ", "uçak", " nâm kimse", True)])
def test_a_capital_in_a_list_and_a_number_before_the_word_do_not_make_a_name(before, word, after, name):
    text = before + word + after
    assert bool(word_entry.is_personal_name_hit(text, len(before), len(before + word), "uçak", "open_press")) is name
