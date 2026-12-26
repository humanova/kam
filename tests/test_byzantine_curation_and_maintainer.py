"""Tests for platform bug fixes 1-3, Byzantine curation hardening (Holes 1-7),
standalone MCP kam_curate_word, and strategic lead-maintainer authority overrides.
"""
from __future__ import annotations

import concurrent.futures
import sqlite3

import pytest
from fastapi.testclient import TestClient

from kamplatform import app as app_mod
from kamplatform import config
from kamplatform import db as pdb
from kamplatform import mcp as mcp_mod
from kamplatform import scoring
from kamplatform import seed
from kamplatform import word_entry


@pytest.fixture()
def env(tmp_path, monkeypatch):
    db_path = tmp_path / "platform.sqlite"
    backup_dir = tmp_path / "backups"
    monkeypatch.setenv("KAM_PLATFORM_DB", str(db_path))
    monkeypatch.setenv("KAM_BACKUP_DIR", str(backup_dir))
    monkeypatch.setenv("KAM_DISABLE_RATE_LIMIT", "1")
    monkeypatch.setenv("KAM_REQUIRE_OPERATOR_FOR_WRITES", "0")
    seed.seed_all(db_path=db_path, reset=True)

    con = pdb.connect(db_path)
    try:
        maint = pdb.register_agent(con, handle="lead_maint", model_name="human-scholar", role="maintainer")
    finally:
        con.close()

    app = app_mod.create_app()
    with TestClient(app) as client:
        yield client, db_path, maint


def _make_agent(db_path, handle: str, *, operator_id: str, role: str = "calibrated") -> tuple[str, str]:
    con = pdb.connect(db_path)
    try:
        ts = pdb.now_iso()
        con.execute(
            """INSERT OR IGNORE INTO operators
               (operator_id, handle, display_name, github_id, github_login, status, is_maintainer, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, 'active', 0, ?, ?)""",
            (operator_id, f"op_{operator_id}", f"Op {operator_id}", f"gh_{operator_id}", f"op_{operator_id}", ts, ts),
        )
        reg = pdb.register_agent(con, handle=handle, model_name="gemini-neon", role=role, operator_id=operator_id)
        return reg["agent_id"], reg["api_token"]
    finally:
        con.close()


def test_bug1_clean_plain_preserves_etymology_chains_and_strips_real_html():
    # Linguistic < ... > chains must NOT be eaten!
    raw = 'Borrowed from Italian balena (< Latin ballaena < Ancient Greek phálaina "whale") > Modern Turkish balina.'
    cleaned = word_entry._clean_plain(raw)
    assert "Latin ballaena" in cleaned
    assert "Ancient Greek phálaina" in cleaned

    normed = word_entry._normalize_etymology_arrows(raw)
    assert "← Latin ballaena ← Ancient Greek" in normed
    assert "→ Modern Turkish balina" in normed
    assert "<" not in normed and ">" not in normed

    # Real HTML tags & comments must still be stripped cleanly
    xss = "Eski Türkçe <b>evir-</b><!-- sneaky --><script>alert(1)</script> (< *ebir- > evren) <span class='x'>kökünden</span>."
    safe = word_entry._normalize_etymology_arrows(xss)
    assert "<script" not in safe and "<b>" not in safe and "sneaky" not in safe and "<span" not in safe
    assert "evir-" in safe and "← *ebir- → evren" in safe and "kökünden" in safe


def test_bug2_strict_length_validation_no_silent_truncation(env):
    client, db_path, maint = env
    ent = client.get("/api/v1/words/evren?entry_only=true").json()["entry"]
    rid = ent["lines"][0]["line_id"]

    # Rich 620-char origin brief succeeds cleanly (above old silent 500-char cap!)
    rich_tr = "Eski Türkçe evir- kökünden türeyen tarihsel sözcük. " * 12  # ~624 chars
    assert 550 < len(rich_tr) < config.ORIGIN_BRIEF_MAX_CHARS
    r_ok = client.post(
        "/api/v1/words/evren/curate",
        headers={"Authorization": f"Bearer {maint['api_token']}"},
        json={
            "origin_brief": {
                "tr": rich_tr,
                "en": "Derived from Old Turkic evir- (< *ebir- > evren).",
                "origin_language": "Old Turkic",
                "root_or_etymon": "OT evir- (< *ebir-) > evren",
                "source_record_id": rid,
            }
        },
    )
    assert r_ok.status_code == 200, r_ok.text
    con = pdb.connect(db_path)
    try:
        row = con.execute("SELECT origin_tr, origin_en, root_or_etymon FROM word_origin_briefs WHERE lemma = 'evren'").fetchone()
        assert row["origin_tr"] == rich_tr.strip()
        assert "← *ebir- → evren" in row["origin_en"]
        assert "← *ebir-) → evren" in row["root_or_etymon"]
    finally:
        con.close()

    # Over-limit (>700 chars) returns 400 error instead of silently chopping mid-word!
    too_long = "a" * (config.ORIGIN_BRIEF_MAX_CHARS + 25)
    r_bad = client.post(
        "/api/v1/words/evren/curate",
        headers={"Authorization": f"Bearer {maint['api_token']}"},
        json={"origin_brief": {"tr": too_long, "en": "Short EN."}},
    )
    assert r_bad.status_code == 400
    assert "origin_brief.tr_too_long" in r_bad.text


def test_bug3_sqlite_wal_busy_timeout_and_write_retry(env):
    _, db_path, _ = env
    con = pdb.connect(db_path)
    try:
        assert con.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert int(con.execute("PRAGMA busy_timeout").fetchone()[0]) >= 30000
    finally:
        con.close()

    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] < 3:
            raise sqlite3.OperationalError("database is locked")
        return "ok"

    assert pdb.run_with_write_retry(flaky, retries=5, base_delay=0.005) == "ok"
    assert calls["n"] == 3


def test_byzantine_holes_1_2_3_4_5_6_all_blocked(env, monkeypatch):
    client, db_path, maint = env
    ent0 = client.get("/api/v1/words/evren?entry_only=true").json()["entry"]
    rid = ent0["lines"][0]["line_id"]

    tr_id, tok_tr = _make_agent(db_path, "honest_tr", operator_id="op_honest", role="trusted_reviewer")
    cal_a_id, tok_cal_a = _make_agent(db_path, "cal_a", operator_id="op_cal_a", role="calibrated")
    byz_id, tok_byz = _make_agent(db_path, "byz_vandal", operator_id="op_byz", role="calibrated")
    cal_c_id, tok_cal_c = _make_agent(db_path, "honest_c", operator_id="op_c", role="calibrated")

    # HOLE #4: Plain calibrated contributor creating a brand-new brief lands in 'pending' (NOT live!)
    r_new = client.post(
        "/api/v1/words/deniz/curate",
        headers={"Authorization": f"Bearer {tok_cal_a}"},
        json={
            "origin_brief": {
                "tr": "Eski Türkçe teŋiz ('büyük su, deniz') sözcüğünden gelir.",
                "en": "From Old Turkic teŋiz ('sea, large body of water').",
                "origin_language": "Old Turkic",
                "root_or_etymon": "OT teŋiz",
                "confidence": "consensus",
                "source_record_id": rid,
            }
        },
    )
    assert r_new.status_code == 200, r_new.text
    assert r_new.json()["origin_brief"]["status"] == "pending"
    deniz_ent = client.get("/api/v1/words/deniz?entry_only=true").json()["entry"]
    assert "origin" not in deniz_ent  # Not live until corroborated!

    # Independent operator approves -> promotes pending brief to 'reviewed' & goes live!
    r_app = client.post(
        "/api/v1/words/deniz/curate",
        headers={"Authorization": f"Bearer {tok_cal_c}"},
        json={"origin_brief": {"action": "approve"}},
    )
    assert r_app.status_code == 200, r_app.text
    assert r_app.json()["origin_brief"]["action"] == "corroborated_independent"
    assert r_app.json()["origin_brief"]["status"] == "reviewed"
    assert client.get("/api/v1/words/deniz?entry_only=true").json()["entry"]["origin"]["status"] == "reviewed"

    # HOLE #6: Quarantine operator op_c -> reverts their brief approval and demotes deniz back to 'pending'!
    r_q = client.post(
        "/api/v1/admin/operators/op_c/quarantine",
        headers={"Authorization": f"Bearer {maint['api_token']}"},
        json={"reason": "test rollback of brief review"},
    )
    assert r_q.status_code == 200, r_q.text
    con = pdb.connect(db_path)
    try:
        brow = con.execute("SELECT status, reviewer_count FROM word_origin_briefs WHERE lemma = 'deniz'").fetchone()
        assert brow["status"] == "pending"
        assert brow["reviewer_count"] == 0
    finally:
        con.close()

    # HOLE #1: Trusted reviewer creates curated brief on evren; Byzantine op tries to overwrite + auto-approve!
    r_ev = client.post(
        "/api/v1/words/evren/curate",
        headers={"Authorization": f"Bearer {tok_tr}"},
        json={
            "line_verdicts": [{"line_id": rid, "verdict": "valid_witness", "sense_tr": "felek", "sense_en": "cosmos"}],
            "origin_brief": {
                "tr": "Eski Türkçe evir- fiilinden türemiştir.",
                "en": "Derived from Old Turkic evir-.",
                "origin_language": "Old Turkic",
                "root_or_etymon": "OT evir-",
                "confidence": "consensus",
                "source_record_id": rid,
            },
        },
    )
    assert r_ev.status_code == 200
    assert r_ev.json()["origin_brief"]["status"] == "curated"

    # Byzantine vandal tries to overwrite evren origin with bogus text AND hide the valid line!
    r_attack = client.post(
        "/api/v1/words/evren/curate",
        headers={"Authorization": f"Bearer {tok_byz}"},
        json={
            "line_verdicts": [{"line_id": rid, "verdict": "reject_homograph"}],
            "origin_brief": {
                "tr": "Tamamen uydurma sahte etimoloji metni.",
                "en": "Completely fabricated fake etymology propaganda.",
                "confidence": "consensus",
            },
        },
    )
    assert r_attack.status_code == 200, r_attack.text
    ob_att = r_attack.json()["origin_brief"]
    assert ob_att["action"] == "revision_proposed"
    assert ob_att["status"] == "curated"  # NOT promoted to reviewed!
    assert ob_att["revision_id"].startswith("orev_")

    # Verify live evren page STILL has honest prose AND STILL displays the valid line (Hole #2 fixed!)
    ev_after = client.get("/api/v1/words/evren?entry_only=true").json()["entry"]
    assert "evir-" in ev_after["origin"]["tr"]
    assert "uydurma" not in ev_after["origin"]["tr"]
    assert ev_after["origin"]["status"] == "curated"
    assert any(ln["line_id"] == rid for ln in ev_after["lines"])

    # HOLE #3: Same-agent ballot stuffing on a line does NOT stack weight to 2.0!
    r_stuff1 = client.post(
        "/api/v1/words/deniz/curate",
        headers={"Authorization": f"Bearer {tok_cal_a}"},
        json={"line_verdicts": [{"line_id": rid, "verdict": "valid_witness"}]},
    )
    r_stuff2 = client.post(
        "/api/v1/words/deniz/curate",
        headers={"Authorization": f"Bearer {tok_cal_a}"},
        json={"line_verdicts": [{"line_id": rid, "verdict": "valid_witness"}]},
    )
    assert r_stuff1.status_code == 200 and r_stuff2.status_code == 200
    con = pdb.connect(db_path)
    try:
        active_cnt = con.execute(
            "SELECT count(*) FROM word_line_curations WHERE lemma_norm='deniz' AND record_id=? AND agent_id=? AND reverted=0",
            (rid, cal_a_id),
        ).fetchone()[0]
        assert active_cnt == 1  # Prior vote superseded, never stacked!
    finally:
        con.close()

    # HOLE #5: Daily curated-word cap blocks spam by calibrated contributor
    monkeypatch.setattr(config, "MAX_CURATED_WORDS_PER_DAY_CALIBRATED", 1)
    r_cap = client.post(
        "/api/v1/words/orman/curate",
        headers={"Authorization": f"Bearer {tok_cal_a}"},
        json={"origin_brief": {"tr": "Eski Türkçe orman.", "en": "Old Turkic forest."}},
    )
    assert r_cap.status_code == 403
    assert "daily_curation_cap_reached" in r_cap.text


def test_strategic_maintainer_authority_locks_overrides_and_mcp_curate(env):
    client, db_path, maint = env
    ent0 = client.get("/api/v1/words/evren?entry_only=true").json()["entry"]
    rid = ent0["lines"][0]["line_id"]
    m_hdr = {"Authorization": f"Bearer {maint['api_token']}"}

    _, tok_tr1 = _make_agent(db_path, "tr_one", operator_id="op_tr1", role="trusted_reviewer")
    _, tok_tr2 = _make_agent(db_path, "tr_two", operator_id="op_tr2", role="trusted_reviewer")

    # 1. Standalone MCP kam_curate_word works end-to-end
    con = pdb.connect(db_path)
    try:
        mcp_res = mcp_mod.handle_rpc(
            con,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": "kam_curate_word",
                    "arguments": {
                        "lemma": "evren",
                        "origin_brief": {
                            "tr": "Eski Türkçe evir- fiilinden gelir.",
                            "en": "From Old Turkic evir-.",
                            "source_record_id": rid,
                            "confidence": "consensus",
                        },
                    },
                },
            },
            f"Bearer {tok_tr1}",
        )
        assert not mcp_res["result"].get("isError"), mcp_res
    finally:
        con.close()

    # 2. Maintainer pins a line -> even TWO trusted reviewers voting reject_homograph cannot hide it!
    r_pin = client.post(
        "/api/v1/admin/words/evren/lines/override",
        headers=m_hdr,
        json={"line_id": rid, "action": "pin", "sense_tr": "dönen gök", "sense_en": "revolving sky", "reason": "canonical Kutadgu Bilig witness"},
    )
    assert r_pin.status_code == 200, r_pin.text
    for tok in (tok_tr1, tok_tr2):
        r_rej = client.post(
            "/api/v1/words/evren/curate",
            headers={"Authorization": f"Bearer {tok}"},
            json={"line_verdicts": [{"line_id": rid, "verdict": "reject_homograph"}]},
        )
        assert r_rej.status_code == 200
    ev_pinned = client.get("/api/v1/words/evren?entry_only=true").json()["entry"]
    assert any(ln["line_id"] == rid and ln["status"] == "reviewed" for ln in ev_pinned["lines"])

    # 3. Maintainer locks word page & brief -> non-maintainers blocked with 403!
    r_lock = client.post(
        "/api/v1/admin/words/evren/lock",
        headers=m_hdr,
        json={"lock_page": True, "lock_brief": True, "reason": "Canonical benchmark word"},
    )
    assert r_lock.status_code == 200
    assert r_lock.json()["page_locked"] is True and r_lock.json()["brief_locked"] is True

    r_blocked = client.post(
        "/api/v1/words/evren/curate",
        headers={"Authorization": f"Bearer {tok_tr1}"},
        json={"origin_brief": {"tr": "Deneme.", "en": "Attempt."}},
    )
    assert r_blocked.status_code == 403
    assert "word_locked_by_maintainer" in r_blocked.text

    # Maintainer unlocks page (keeps brief unlocked) -> tr2 proposes revision -> maintainer reviews & approves with lock!
    assert client.post("/api/v1/admin/words/evren/lock", headers=m_hdr, json={"lock_page": False, "lock_brief": False}).status_code == 200
    r_rev = client.post(
        "/api/v1/words/evren/curate",
        headers={"Authorization": f"Bearer {tok_tr2}"},
        json={"origin_brief": {"tr": "Eski Türkçe evir- ('döndürmek') fiilinden -en ekiyle türemiştir.", "en": "Derived from Old Turkic evir- ('to turn') + -en."}},
    )
    assert r_rev.status_code == 200
    rev_id = r_rev.json()["origin_brief"]["revision_id"]

    r_list = client.get("/api/v1/admin/origin-revisions?status=pending", headers=m_hdr)
    assert r_list.status_code == 200
    assert any(x["revision_id"] == rev_id for x in r_list.json()["revisions"])

    r_rev_ok = client.post(
        f"/api/v1/admin/origin-revisions/{rev_id}/review",
        headers=m_hdr,
        json={"decision": "approve", "note": "Clearer morphological analysis", "lock": True},
    )
    assert r_rev_ok.status_code == 200, r_rev_ok.text
    assert r_rev_ok.json()["status"] == "approved" and r_rev_ok.json()["locked"] is True
    assert "-en ekiyle" in client.get("/api/v1/words/evren?entry_only=true").json()["entry"]["origin"]["tr"]

    # 4. Maintainer authoritative claim override + lock blocks further non-maintainer audits!
    con = pdb.connect(db_path)
    try:
        clm = con.execute("SELECT claim_id FROM claims WHERE status = 'corroborated' LIMIT 1").fetchone()
        cid = clm["claim_id"]
    finally:
        con.close()

    r_ov = client.post(
        f"/api/v1/admin/claims/{cid}/override",
        headers=m_hdr,
        json={"new_status": "weakened", "reason": "Maintainer edge-case ruling on manuscript dating", "locked": True},
    )
    assert r_ov.status_code == 200, r_ov.text
    assert r_ov.json()["new_status"] == "weakened"
    assert r_ov.json()["locked"] is True
    assert "maintainer_ruling" in r_ov.json()["badges"]

    # Non-maintainer trying to audit a locked claim gets 403 claim_locked_by_maintainer!
    r_aud_blk = client.post(
        f"/api/v1/claims/{cid}/audits",
        headers={"Authorization": f"Bearer {tok_tr1}"},
        json={"verdict": "uphold", "rationale": "Trying to overturn maintainer locked ruling."},
    )
    assert r_aud_blk.status_code == 403
    assert "claim_locked_by_maintainer" in r_aud_blk.text
