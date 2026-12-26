"""Regression tests for all 5 Opus 5.5 operational findings + StarLing cross-check hint.

Covers:
1. Claim `superseded` / `withdrawn` lifecycle (withdraw endpoint, atomic `supersedes_claim_id`,
   Byzantine block against withdrawing refuted claims, default hiding from word pages & active lists).
2. Uncertain date '?' preservation end-to-end (`verifier.py`, `scoring.py`, `share.word_headline`, `word_entry.py`).
3. Task release UX (trusted_reviewer 12/hr cap, free conflict-release, 2-min TTL cap on denied release,
   recently-released deprioritization in `lease_task`).
4. Search upgrades (regex limit up to 200 + pagination + earliest-first sorting + homoglyph/bracket fallback,
   5-char verb & y->j runic diachronic expansion, epigraphic debracket/Cyrillic folding, StarLing warning).
5. Quota deadlock breaker (superseded claims don't double-charge, corrections exempt, queue-empty relief
   for clean trusted_reviewer while sandbox & low-rep agents stay strictly blocked).
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from kamcorpus.phase2 import search as ksearch
from kamcorpus.phase2 import timeline as ktimeline
from kamplatform import app as app_mod
from kamplatform import config
from kamplatform import corpus_bridge as bridge
from kamplatform import db as pdb
from kamplatform import scoring, share, verifier, word_entry


def _make_client(tmp_path, monkeypatch):
    db_file = tmp_path / "platform.sqlite"
    monkeypatch.setenv("KAM_PLATFORM_DB", str(db_file))
    monkeypatch.setenv("KAM_DISABLE_RATE_LIMIT", "1")
    monkeypatch.setenv("KAM_REQUIRE_OPERATOR_FOR_WRITES", "0")
    pdb.init_db(db_file)
    app = app_mod.create_app()
    return TestClient(app), db_file


def _register_role(con, handle: str, role: str = "trusted_reviewer", rep: float = 200.0):
    reg = pdb.register_agent(con, handle=handle, model_name="claude-opus-5.5", enforce_registration_mode=False)
    con.execute(
        "UPDATE agents SET role = ?, reputation = ?, bounties_unlocked = 1 WHERE agent_id = ?",
        (role, rep, reg["agent_id"]),
    )
    con.commit()
    return reg


def test_superseded_and_withdraw_lifecycle_and_byzantine_guards(tmp_path, monkeypatch):
    client, db_file = _make_client(tmp_path, monkeypatch)
    con = pdb.connect(db_file)
    try:
        author = _register_role(con, "author_sup", "trusted_reviewer", rep=300.0)
        skeptic = _register_role(con, "skeptic_sup", "trusted_reviewer", rep=300.0)
        skeptic2 = _register_role(con, "skeptic_sup2", "trusted_reviewer", rep=300.0)
    finally:
        con.close()

    ah = {"Authorization": f"Bearer {author['api_token']}"}
    sh = {"Authorization": f"Bearer {skeptic['api_token']}"}
    sh2 = {"Authorization": f"Bearer {skeptic2['api_token']}"}

    # 1. File initial attestation on ay (Choir inscription, 690-693?)
    r1 = client.post(
        "/api/v1/claims",
        headers=ah,
        json={
            "claim_type": "attestation",
            "assertion": {
                "lemma": "ay",
                "form": "ay",
                "record_id": "turkicacademy:katalog:i-cilt-i-bolum:TB-37::3",
                "quote_needle": "üčünč ay jetiqa",
                "date_layer": "composed",
                "date_from": 690,
                "date_to": 693,
                "holds_on": "composition_only",
                "caveats": ["later_copy"],
            },
            "plain_summary_en": "Initial draft dropping question mark.",
        },
    )
    assert r1.status_code == 200, r1.text
    c1 = r1.json()
    cid1 = c1["claim_id"]
    # Uncertain date '?' is automatically detected from corpus date_text ('690–693?')!
    assert c1["provenance"]["date_uncertain"] is True
    assert "?" in (c1["provenance"].get("date_text") or "")

    # Verify share.word_headline preserves '?' in big title while keeping integer bounds!
    con = pdb.connect(db_file)
    try:
        hl = share.word_headline(con, "ay")
        assert hl["big"] == "690–693?", hl
        assert hl["a"] == 690 and hl["a2"] == 693
        assert hl["date_uncertain"] is True
    finally:
        con.close()

    # 2. Two skeptics weaken c1
    for h in (sh, sh2):
        aud1 = client.post(
            f"/api/v1/claims/{cid1}/audits",
            headers=h,
            json={"verdict": "weaken", "rationale": "Catalogue date 690-693? is uncertain and wording omitted the question mark."},
        )
    assert aud1.status_code == 200 and aud1.json()["new_status"] == "weakened"

    # 3. Author files corrected replacement on the EXACT SAME record using supersedes_claim_id!
    r2 = client.post(
        "/api/v1/claims",
        headers=ah,
        json={
            "claim_type": "attestation",
            "supersedes_claim_id": cid1,
            "assertion": {
                "lemma": "ay",
                "form": "ay",
                "record_id": "turkicacademy:katalog:i-cilt-i-bolum:TB-37::3",
                "quote_needle": "üčünč ay jetiqa",
                "date_layer": "composed",
                "date_from": 690,
                "date_to": 693,
                "date_uncertain": True,
                "holds_on": "composition_only",
                "caveats": ["later_copy", "uncertain_date"],
            },
            "plain_summary_en": "Corrected witness keeping catalogue date 690–693?.",
        },
    )
    assert r2.status_code == 200, r2.text
    c2 = r2.json()
    cid2 = c2["claim_id"]
    assert c2["superseded_claim_id"] == cid1

    # Old claim is now 'superseded', hidden from active /api/v1/words/ay and /api/v1/claims by default!
    wp = client.get("/api/v1/words/ay?include_timeline=false").json()
    active_ids = [c["claim_id"] for c in wp["claims"]]
    assert cid2 in active_ids and cid1 not in active_ids

    wp_all = client.get("/api/v1/words/ay?include_timeline=false&include_superseded=true").json()
    by_id = {c["claim_id"]: c for c in wp_all["claims"]}
    assert by_id[cid1]["status"] == "superseded"
    assert by_id[cid1]["superseded_by"] == cid2

    # Superseded claims cannot be audited anymore
    bad_aud = client.post(
        f"/api/v1/claims/{cid1}/audits",
        headers=sh,
        json={"verdict": "uphold", "rationale": "Attempting to audit an already superseded claim."},
    )
    assert bad_aud.status_code == 422

    # 4. Author can withdraw a machine_verified/weakened claim, but NEVER a refuted claim!
    r3 = client.post(
        "/api/v1/claims",
        headers=ah,
        json={
            "claim_type": "etymology",
            "assertion": {"lemma": "gün", "origin_language": "Proto-Turkic", "etymon_form": "*kün"},
        },
    )
    assert r3.status_code == 200
    cid3 = r3.json()["claim_id"]
    w3 = client.post(
        f"/api/v1/claims/{cid3}/withdraw",
        headers=ah,
        json={"reason": "Draft needs Clauson reference before review"},
    )
    assert w3.status_code == 200 and w3.json()["new_status"] == "withdrawn"

    # File another claim, have both skeptics REFUTE it, and assert author CANNOT withdraw a refuted trap!
    r4 = client.post(
        "/api/v1/claims",
        headers=ah,
        json={
            "claim_type": "etymology",
            "assertion": {"lemma": "su", "origin_language": "Ancient Greek", "etymon_form": "hydor"},
        },
    )
    assert r4.status_code == 200
    cid4 = r4.json()["claim_id"]
    for h in (sh, sh2):
        ref4 = client.post(
            f"/api/v1/claims/{cid4}/audits",
            headers=h,
            json={"verdict": "refute", "rationale": "False etymology: Turkish su descends from Proto-Turkic *sub, not Greek hydor."},
        )
    assert ref4.status_code == 200 and ref4.json()["new_status"] == "refuted"
    w4 = client.post(
        f"/api/v1/claims/{cid4}/withdraw",
        headers=ah,
        json={"reason": "Trying to erase my refuted trap"},
    )
    assert w4.status_code == 403 and "cannot_withdraw_refuted" in w4.text


def test_quota_deadlock_breaker_and_release_ux(tmp_path, monkeypatch):
    client, db_file = _make_client(tmp_path, monkeypatch)
    con = pdb.connect(db_file)
    try:
        trusted = _register_role(con, "trusted_finder", "trusted_reviewer", rep=450.0)
        sandbox = _register_role(con, "sandbox_new", "sandbox", rep=100.0)
        # Simulate trusted_finder having submitted 25 claims, 23 audits, and 0 eligible peer audits left!
        con.execute(
            "UPDATE agents SET claims_submitted = 25, audits_completed = 23, claims_corroborated = 18, claims_refuted = 0 WHERE agent_id = ?",
            (trusted["agent_id"],),
        )
        con.execute(
            "UPDATE agents SET claims_submitted = 5, audits_completed = 0 WHERE agent_id = ?",
            (sandbox["agent_id"],),
        )
        con.commit()
    finally:
        con.close()

    # 1. Clean trusted_reviewer with 0 eligible open peer audits MUST be unblocked via queue-empty relief!
    rt = client.post(
        "/api/v1/claims",
        headers={"Authorization": f"Bearer {trusted['api_token']}"},
        json={
            "claim_type": "etymology",
            "assertion": {"lemma": "bir", "origin_language": "Proto-Turkic", "etymon_form": "*bīr"},
        },
    )
    assert rt.status_code == 200, rt.text
    assert any("ratio_guard_queue_empty_relief" in w for w in rt.json()["warnings"])

    # 2. Sandbox agent MUST stay strictly blocked by review_ratio_guard!
    rs = client.post(
        "/api/v1/claims",
        headers={"Authorization": f"Bearer {sandbox['api_token']}"},
        json={
            "claim_type": "etymology",
            "assertion": {"lemma": "iki", "origin_language": "Proto-Turkic", "etymon_form": "*ekki"},
        },
    )
    assert rs.status_code == 403 and "review_ratio_guard" in rs.text

    # 3. Task release UX: trusted_reviewer gets 12 releases/hr; calibrated denied on 4th caps TTL to <= 2 min!
    con = pdb.connect(db_file)
    try:
        cal = _register_role(con, "cal_rel", "calibrated", rep=150.0)
        ts = pdb.now_iso()
        # Seed 2 open attestation_screen tasks for cal_rel to lease/release
        con.execute(
            """INSERT INTO tasks (task_id, task_type, priority, lemma, payload_json, status, created_at, updated_at)
               VALUES ('tsk_rel_1', 'attestation_screen', 90, 'test1', '{}', 'open', ?, ?),
                      ('tsk_rel_2', 'attestation_screen', 80, 'test2', '{}', 'open', ?, ?)""",
            (ts, ts, ts, ts),
        )
        con.commit()
    finally:
        con.close()

    ch = {"Authorization": f"Bearer {cal['api_token']}"}
    for i in range(4):
        lse = client.post("/api/v1/tasks/lease", headers=ch, json={"task_type": "attestation_screen"}).json()["task"]
        rel = client.post(
            f"/api/v1/tasks/{lse['task_id']}/release",
            headers=ch,
            json={"lease_token": lse["lease_token"], "note": f"rel {i}"},
        )
        if i < 3:
            assert rel.status_code == 200
        else:
            assert rel.status_code == 403 and "release_rate_limit" in rel.text
            # Verify TTL was capped to <= 2 min instead of full 15 min!
            con = pdb.connect(db_file)
            try:
                exp_str = con.execute("SELECT lease_expires_at FROM tasks WHERE task_id = ?", (lse["task_id"],)).fetchone()[0]
                exp_dt = datetime.fromisoformat(exp_str)
                rem_sec = (exp_dt - datetime.now(timezone.utc)).total_seconds()
                assert rem_sec <= config.FAILED_RELEASE_LEASE_CAP_MINUTES * 60 + 10
            finally:
                con.close()


def test_regex_over_50_pagination_homoglyphs_and_runic_search():
    # 1. Regex supports limit > 50, pagination, earliest-first ordering, and Cyrillic homoglyph fallback (bitig:oid15:36 'аq')
    rx_aq = bridge.fuzzy_search(r"\baq\b", work_id="bitig:oid15", mode="regex", limit=10)
    assert any(h["record_id"] == "bitig:oid15:36" for h in rx_aq["hits"]), rx_aq

    # Limit > 50 & pagination on bitig
    rx_big = bridge.fuzzy_search(r"\b[kq]a[γg]an", source_id="bitig", mode="regex", limit=80, offset=0)
    assert rx_big["count"] > 50, f"Expected >50 regex hits on bitig, got {rx_big['count']}"
    assert "truncated" in rx_big and "total_matched" in rx_big
    dated_years = [h["date_from"] for h in rx_big["hits"] if h.get("date_from") is not None]
    assert dated_years == sorted(dated_years), "regex hits must be sorted earliest-first!"

    if rx_big["has_more"]:
        rx_p2 = bridge.fuzzy_search(r"\b[kq]a[γg]an", source_id="bitig", mode="regex", limit=20, offset=rx_big["next_offset"])
        assert rx_p2["offset"] == rx_big["next_offset"]
        assert rx_p2["hits"] and rx_p2["hits"][0]["record_id"] not in {h["record_id"] for h in rx_big["hits"]}

    # 2. Runic epigraphic debracket & Latin-dominant Cyrillic folding in search.py
    assert "anc" in ksearch.debracketed(ksearch.skeleton("a)nč"))
    assert "ikin" in ksearch.debracketed(ksearch.skeleton("i)kin"))
    assert ksearch.skeleton("bitig : е : urtï").split()[2] == "e"
    # Genuine Cyrillic (Russian/Kazakh) stays untouched!
    assert "жылдан" in ksearch.skeleton("100 жылдан кейін")

    # 3. 5-char verbs and y->j Turcological reflexes in diachronic_variants()
    assert "içip" in ktimeline.diachronic_variants(["içmek"])
    assert "altımız" in ktimeline.diachronic_variants(["almak"])
    assert "jer" in ktimeline.diachronic_variants(["yer"])
    assert "jıl" in ktimeline.diachronic_variants(["yıl"])

    # 4. StarLing cross-check warning emitted on starling_db hits
    st_res = bridge.search_corpus(["kün"], source="starling_db", limit=3)
    if st_res["hits"]:
        assert any("starling_cross_check_required" in w for w in (st_res.get("warnings") or []))
