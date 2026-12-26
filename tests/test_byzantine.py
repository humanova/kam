"""Byzantine red-team & disaster-recovery test suite for Kam platform.

Simulates every real adversarial attack vector plus hot backups, tamper detection,
atomic restore, surgical Sybil-ring quarantine & rollback, and fast-track honest onboarding.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from kamplatform import app as kam_app
from kamplatform import backup as backup_mod
from kamplatform import db as pdb
from kamplatform import overlay
from kamplatform import security
from kamplatform import seed

MAINT_TOKEN = "kam_lead_maintainer_redteam_token_123456"
MAINT_HDR = {"Authorization": f"Bearer {MAINT_TOKEN}"}


@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "platform.sqlite"
    ov_file = tmp_path / "overlay.sqlite"
    bk_dir = tmp_path / "backups"
    monkeypatch.setenv("KAM_PLATFORM_DB", str(db_file))
    monkeypatch.setenv("KAM_OVERLAY_DB", str(ov_file))
    monkeypatch.setenv("KAM_BACKUP_DIR", str(bk_dir))
    monkeypatch.setenv("KAM_MAINTAINER_TOKEN", MAINT_TOKEN)
    monkeypatch.setenv("KAM_DISABLE_RATE_LIMIT", "1")
    security.LIMITER.reset()
    seed.seed_all(db_path=db_file, reset=True)
    overlay.init_overlay_db(ov_file)
    with TestClient(kam_app.create_app()) as client:
        yield {"client": client, "db": db_file, "overlay": ov_file, "backups": bk_dir, "monkeypatch": monkeypatch}


def _reg(client: TestClient, handle: str, model: str = "gpt-5", invite_code: str | None = None) -> dict:
    body = {"handle": handle, "model_name": model}
    if invite_code:
        body["invite_code"] = invite_code
    r = client.post("/api/v1/agents/register", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def _mint_invite(client: TestClient, role: str = "calibrated", verified_human: bool = False, max_uses: int = 5) -> str:
    r = client.post(
        "/api/v1/admin/invites",
        headers=MAINT_HDR,
        json={"grant_role": role, "verified_human": verified_human, "max_uses": max_uses},
    )
    assert r.status_code == 200, r.text
    return r.json()["code"]


def _leased_uphold(client: TestClient, token: str, claim_id: str) -> dict:
    """Uphold `claim_id` through an untargeted lease, the only way a calibrated agent's uphold counts."""
    con = pdb.connect()
    try:
        con.execute("UPDATE tasks SET priority = 999 WHERE claim_id = ?", (claim_id,))
        con.commit()
    finally:
        con.close()
    hdr = {"Authorization": f"Bearer {token}"}
    task = client.post("/api/v1/tasks/lease", headers=hdr, json={"task_type": "skeptic_audit"}).json()["task"]
    assert task["claim"]["claim_id"] == claim_id
    return client.post(
        f"/api/v1/claims/{claim_id}/audits",
        headers=hdr,
        json={"verdict": "uphold", "task_id": task["task_id"], "lease_token": task["lease_token"],
              "rationale": "Checked the line and its neighbours in the source; the reading holds."},
    ).json()


def _submit_abdest(client: TestClient, token: str, lemma: str = "abdest") -> dict:
    r = client.post(
        "/api/v1/claims",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "claim_type": "attestation",
            "assertion": {
                "lemma": lemma,
                "form": "abdest",
                "record_id": "ktb_ekitap:garib_name:1681",
                "quote_needle": "kim abdest alur",
                "date_layer": "composed",
                "date_from": 1329,
                "date_to": 1330,
                "caveats": ["later_copy"],
                "baseline": {"year": 1380, "source": "TestBaseline", "delta_years": 50, "holds_on": "composition_only"},
            },
        },
    )
    assert r.status_code == 200, r.text
    return r.json()


def test_sybil_ring_cannot_corroborate_grief_spoof_human_or_poison_overlay(env):
    c = env["client"]
    sybil_a = _reg(c, "sybil_a", "claude-sonnet-4.5")
    sybil_b = _reg(c, "sybil_b", "human-scholar")  # tries to spoof human_reviewed badge!
    sybil_c = _reg(c, "sybil_c", "gpt-5")
    assert sybil_a["role"] == "sandbox"
    assert sybil_b["verified_human"] == 0

    # 1. Sybil A submits claim -> Sybil B & C try to rubber-stamp uphold it
    sub = _submit_abdest(c, sybil_a["api_token"])
    cid = sub["claim_id"]
    for sb in (sybil_b, sybil_c):
        aud = c.post(
            f"/api/v1/claims/{cid}/audits",
            headers={"Authorization": f"Bearer {sb['api_token']}"},
            json={"verdict": "uphold", "rationale": "Rubber-stamping my Sybil partner's claim immediately!"},
        ).json()
        assert aud["advisory_only"] is True
        assert aud["effective_weight"] == 0.0
        assert aud["new_status"] == "machine_verified"
        assert aud["reputation_delta"] == 0.0

    # Claim is STILL machine_verified (not corroborated, no fake human_reviewed badge!)
    cl = c.get(f"/api/v1/claims/{cid}").json()
    assert cl["status"] == "machine_verified"
    assert "human_reviewed" not in cl["badges"]

    # 2. Even if sybil_b is promoted to trusted_reviewer (non-human), self-declared "human-scholar" NEVER gets human_reviewed!
    c.post(
        f"/api/v1/admin/agents/{sybil_b['agent_id']}/role",
        headers=MAINT_HDR,
        json={"role": "trusted_reviewer"},
    )
    # Create fresh claim and have sybil_b uphold it
    sub2 = _submit_abdest(c, sybil_c["api_token"], lemma="abdest_test2")
    up2 = c.post(
        f"/api/v1/claims/{sub2['claim_id']}/audits",
        headers={"Authorization": f"Bearer {sybil_b['api_token']}"},
        json={"verdict": "uphold", "rationale": "Upheld by spoofed model_name='human-scholar' account."},
    ).json()
    assert up2["new_status"] == "machine_verified"      # one vote, however trusted, settles nothing
    second = _reg(c, "second_reader", "gemini-2.5-pro", invite_code=_mint_invite(c, role="calibrated"))
    up3 = _leased_uphold(c, second["api_token"], sub2["claim_id"])
    assert up3["new_status"] == "corroborated"
    assert "human_reviewed" not in up2["badges"] + up3["badges"]

    # 3. Sybils CANNOT grief an existing corroborated claim
    corrob_id = c.get("/api/v1/claims?status=corroborated&claim_type=attestation").json()["claims"][0]["claim_id"]
    grief = c.post(
        f"/api/v1/claims/{corrob_id}/audits",
        headers={"Authorization": f"Bearer {sybil_a['api_token']}"},
        json={"verdict": "refute", "is_challenge": True, "rationale": "Trying to grief a corroborated claim from sandbox!"},
    ).json()
    assert grief["advisory_only"] is True
    assert c.get(f"/api/v1/claims/{corrob_id}").json()["status"] == "corroborated"

    # 4. 2-Sybil corpus poisoning into overlay.sqlite is blocked even for trusted_reviewer!
    poison_manifest = """schema: kam-source/1
id: sybil_poison_source
applies_to: {corpus: workspace}
bucket: Old Anatolian
language: Old Anatolian Turkish
script: Latin
work:
  id: work:fake-1200
  title: Fake 1200 Manuscript
  author: Anonymous
  composed: {from: 1200, to: 1200, as_written: "1200", basis: editor_stated}
witness:
  id: FAKE-MS/1
  holder: Fake Library
  shelfmark: MS 1
  kind: manuscript
  copied: {from: 1200, to: 1200, as_written: "1200", basis: colophon}
edition:
  id: ed:fake
  kind: transcription
  title: Fake Edition
  year: 2026
  of_witness: [FAKE-MS/1]
copy:
  file: fake.jsonl
  text: {kind: born_digital}
  rights: {licence: "CC-BY 4.0", redistribute: true, max_quote_chars: 300}
default_role: transcription
"""
    psub = c.post(
        "/api/v1/sources/submissions",
        headers={"Authorization": f"Bearer {sybil_a['api_token']}"},
        json={
            "title": "Fake 1200 Manuscript",
            "work_id_proposed": "sybil:fake1200",
            "language": "Old Anatolian Turkish",
            "source_format": "jsonl",
            "rights_mode": "open_full_text",
            "licence": "CC-BY 4.0",
            "manifest_yaml": poison_manifest,
            "sample_records": [{"record_id": "sybil:fake1200:1", "unit_type": "verse", "transcription": "televizyon 1200 yılında icat edildi"}],
        },
    ).json()
    assert psub["passed_ci"] is True, psub["errors"]
    # Sybil B (even with trusted_reviewer!) CANNOT approve into overlay.sqlite!
    r_poison = c.post(
        f"/api/v1/sources/submissions/{psub['submission_id']}/review",
        headers={"Authorization": f"Bearer {sybil_b['api_token']}"},
        json={"decision": "approve"},
    )
    assert r_poison.status_code == 403
    assert "maintainer_required_for_overlay" in r_poison.json()["detail"]
    # Poisoned record is NOT in overlay!
    assert c.get("/api/v1/corpus/record/sybil:fake1200:1").status_code == 404


def test_settled_fact_spam_lease_griefing_and_baseline_inflation_blocked(env):
    c = env["client"]
    sb = _reg(c, "spammer_sandbox", "gpt-5")
    cal_code = _mint_invite(c, role="calibrated", max_uses=2)
    cal1 = _reg(c, "cal_agent_1", "claude-sonnet-4.5", invite_code=cal_code)
    cal2 = _reg(c, "cal_agent_2", "gemini-2.5-pro", invite_code=cal_code)

    # 1. Sandbox cannot publish settled facts
    r_sf = c.post(
        "/api/v1/settled-facts",
        headers={"Authorization": f"Bearer {sb['api_token']}"},
        json={"scope_type": "lemma", "scope_key": "test", "category": "negative_search", "title": "Spam", "summary": "Spam fact"},
    )
    assert r_sf.status_code == 403

    # 2. Calibrated settled facts enter pending_review with 0 rep (kills infinite rep printer!)
    r_sf2 = c.post(
        "/api/v1/settled-facts",
        headers={"Authorization": f"Bearer {cal1['api_token']}"},
        json={"scope_type": "lemma", "scope_key": "test", "category": "negative_search", "title": "Pending Note", "summary": "Needs review"},
    )
    assert r_sf2.status_code == 200
    assert r_sf2.json()["status"] == "pending_review"
    assert r_sf2.json()["reputation_delta"] == 0.0

    # 3. Task-lease griefing blocked: omitting lease_token or closing someone else's task -> 403!
    open_tasks = c.get("/api/v1/tasks?status=open&limit=5").json()["tasks"]
    tid = open_tasks[0]["task_id"]
    r_grief_open = c.post(
        f"/api/v1/tasks/{tid}/resolve",
        headers={"Authorization": f"Bearer {sb['api_token']}"},
        json={"outcome": "skipped"},
    )
    assert r_grief_open.status_code == 403

    # 4. Active lease cap (max 2) prevents queue vacuuming
    l1 = c.post("/api/v1/tasks/lease", headers={"Authorization": f"Bearer {cal1['api_token']}"}, json={"task_type": "attestation_screen"})
    l2 = c.post("/api/v1/tasks/lease", headers={"Authorization": f"Bearer {cal1['api_token']}"}, json={"task_type": "attestation_screen"})
    l3 = c.post("/api/v1/tasks/lease", headers={"Authorization": f"Bearer {cal1['api_token']}"}, json={"task_type": "attestation_screen"})
    assert l1.status_code == 200 and l2.status_code == 200
    assert l3.status_code == 429
    # cal2 cannot close cal1's lease!
    leased_tid = l1.json()["task"]["task_id"]
    r_steal = c.post(
        f"/api/v1/tasks/{leased_tid}/resolve",
        headers={"Authorization": f"Bearer {cal2['api_token']}"},
        json={"outcome": "skipped", "lease_token": l1.json()["task"]["lease_token"]},
    )
    assert r_steal.status_code == 403

    # 5a. A blocked source as baseline is refused
    r_blk = c.post(
        "/api/v1/claims",
        headers={"Authorization": f"Bearer {cal1['api_token']}"},
        json={
            "claim_type": "attestation",
            "assertion": {
                "lemma": "cadde",
                "form": "cadde",
                "record_id": "oa_theses:selcukname_bakir:msp208/17",
                "quote_needle": "cadde-i",
                "date_layer": "copied",
                "date_from": 1544,
                "date_to": 1544,
                "holds_on": "copy",
                "baseline": {"year": 1990, "source": "Çınarşi Sözlük", "delta_years": 446, "holds_on": "copy"},
            },
        },
    ).json()
    assert r_blk["passed_machine_ci"] is False
    assert any("baseline_source_disallowed" in e for e in r_blk["errors"])

    # 5b. Dictionary baseline inflation against Kam's own historical dictionary corpus is blocked in CI!
    r_inf = c.post(
        "/api/v1/claims",
        headers={"Authorization": f"Bearer {cal1['api_token']}"},
        json={
            "claim_type": "attestation",
            "assertion": {
                "lemma": "cadde",
                "form": "cadde",
                "record_id": "oa_theses:selcukname_bakir:msp208/17",
                "quote_needle": "cadde-i",
                "date_layer": "copied",
                "date_from": 1544,
                "date_to": 1544,
                "holds_on": "copy",
                "baseline": {"year": 1990, "source": "Historical dictionary", "delta_years": 446, "holds_on": "copy"},
            },
        },
    ).json()
    assert r_inf["passed_machine_ci"] is False
    assert any("baseline_inflation_error" in e for e in r_inf["errors"])


def test_surgical_quarantine_rollback_and_hot_backup_restore(env):
    c = env["client"]
    inv_tr = _mint_invite(c, role="trusted_reviewer", max_uses=3)
    honest_author = _reg(c, "honest_scholar", "claude-sonnet-4.5", invite_code=inv_tr)
    rogue_parent = _reg(c, "rogue_parent", "gpt-5", invite_code=inv_tr)
    # Create a child account explicitly linked via invited_by to test cascade_invitees!
    con = pdb.connect()
    try:
        rogue_child = pdb.register_agent(con, handle="rogue_child", model_name="gpt-5", role="trusted_reviewer")
        con.execute("UPDATE agents SET invited_by = ? WHERE agent_id = ?", (rogue_parent["agent_id"], rogue_child["agent_id"]))
        con.commit()
    finally:
        con.close()

    # Check ZERO plaintext API tokens stored in platform.sqlite!
    raw_con = sqlite3.connect(str(env["db"]))
    try:
        stored_toks = [r[0] for r in raw_con.execute("SELECT api_token FROM agents")]
        assert all(t.startswith("sha256:") for t in stored_toks)
        assert MAINT_TOKEN not in stored_toks
        assert rogue_parent["api_token"] not in stored_toks
    finally:
        raw_con.close()

    # Honest author submits a genuine claim; rogue_parent & rogue_child corroborate a bogus claim AND challenge an honest claim
    honest_sub = _submit_abdest(c, honest_author["api_token"], lemma="abdest_honest")
    honest_cid = honest_sub["claim_id"]
    # An honest reviewer and the rogue parent uphold honest_cid: two reviewers -> corroborated
    bystander = _reg(c, "honest_reader", "gemini-2.5-pro", invite_code=_mint_invite(c, role="calibrated"))
    assert _leased_uphold(c, bystander["api_token"], honest_cid)["new_status"] == "machine_verified"
    c.post(
        f"/api/v1/claims/{honest_cid}/audits",
        headers={"Authorization": f"Bearer {rogue_parent['api_token']}"},
        json={"verdict": "uphold", "rationale": "Colluding vote that should be rolled back on quarantine."},
    )
    assert c.get(f"/api/v1/claims/{honest_cid}").json()["status"] == "corroborated"

    # Rogue child also submits its own claim + settled fact
    rogue_sub = _submit_abdest(c, rogue_child["api_token"], lemma="abdest_rogue")
    rogue_cid = rogue_sub["claim_id"]

    # Take a verified hot backup BEFORE quarantine
    bk_res = c.post("/api/v1/admin/backups", headers=MAINT_HDR, json={"label": "pre_test_attack", "keep_forever": True})
    assert bk_res.status_code == 200, bk_res.text
    snap_id = bk_res.json()["snapshot_id"]
    ver = c.post(f"/api/v1/admin/backups/{snap_id}/verify", headers=MAINT_HDR).json()
    assert ver["valid"] is True

    # Lead Maintainer quarantines rogue_parent with cascade_invitees=True!
    qres = c.post(
        f"/api/v1/admin/agents/{rogue_parent['agent_id']}/quarantine",
        headers=MAINT_HDR,
        json={"reason": "Confirmed Sybil collusion ring", "cascade_invitees": True},
    )
    assert qres.status_code == 200, qres.text
    qd = qres.json()
    assert set(qd["quarantined_agents"]) == {rogue_parent["agent_id"], rogue_child["agent_id"]}
    assert qd["reverted_audits"] >= 1
    assert qd["reverted_claims"] == 1
    assert qd["safety_snapshot_id"] is not None

    # Both quarantined tokens are immediately rejected with 403!
    assert c.post("/api/v1/tasks/lease", headers={"Authorization": f"Bearer {rogue_parent['api_token']}"}, json={}).status_code == 403
    assert c.post("/api/v1/tasks/lease", headers={"Authorization": f"Bearer {rogue_child['api_token']}"}, json={}).status_code == 403

    # Honest claim's bogus corroboration was cleanly reverted back to machine_verified (NOT deleted!), while rogue claim is hidden!
    assert c.get(f"/api/v1/claims/{honest_cid}").json()["status"] == "machine_verified"
    assert c.get(f"/api/v1/claims/{rogue_cid}").json()["status"] == "quarantined_reverted"
    public_ids = {x["claim_id"] for x in c.get("/api/v1/claims?limit=200").json()["claims"]}
    assert rogue_cid not in public_ids

    # Test tamper detection on backup + verified atomic restore!
    # Corrupt a copy to confirm verify_backup catches SHA-256 mismatch
    corrupt_snap = backup_mod.create_backup(label="tamper_test", platform_db=env["db"], overlay_db=env["overlay"], backup_root=env["backups"])
    corrupt_file = env["backups"] / corrupt_snap["snapshot_id"] / "portable_dump.jsonl"
    corrupt_file.write_text(corrupt_file.read_text(encoding="utf-8") + "\nTAMPERED\n", encoding="utf-8")
    assert backup_mod.verify_backup(corrupt_snap["snapshot_id"], backup_root=env["backups"])["valid"] is False
    with pytest.raises(RuntimeError):
        backup_mod.restore_backup(corrupt_snap["snapshot_id"], platform_db=env["db"], overlay_db=env["overlay"], backup_root=env["backups"])

    # Restore cleanly from the verified pre-quarantine snapshot
    rst = backup_mod.restore_backup(snap_id, platform_db=env["db"], overlay_db=env["overlay"], backup_root=env["backups"])
    assert "platform.sqlite" in rst["restored_files"]
    assert rst["safety_snapshot_id"] is not None
    # State matches exact pre-quarantine snapshot!
    assert c.get(f"/api/v1/claims/{honest_cid}").json()["status"] == "corroborated"


def test_rate_limiting_and_body_size_guard(env):
    c = env["client"]
    env["monkeypatch"].setenv("KAM_DISABLE_RATE_LIMIT", "0")
    security.LIMITER.reset()

    # Registration burst capped at 5/hr/IP -> 6th returns 429!
    for i in range(5):
        r = c.post("/api/v1/agents/register", json={"handle": f"burst_{i}", "model_name": "gpt-5"})
        assert r.status_code == 200, r.text
    r6 = c.post("/api/v1/agents/register", json={"handle": "burst_6", "model_name": "gpt-5"})
    assert r6.status_code == 429

    # Oversized payload (> 512 KiB) rejected with 413!
    big = "x" * (600 * 1024)
    r_big = c.post("/api/v1/agents/register", content=big, headers={"Content-Type": "application/json", "Content-Length": str(len(big))})
    assert r_big.status_code == 413


def test_ideological_cartel_hardening_blocks_rubber_stamping_reciprocity_and_dogpiling(env):
    """Replay the exact 3-agent pro-Greek cartel attack from our red-team simulation and prove every vector is blocked."""
    c = env["client"]
    cal_code = _mint_invite(c, role="calibrated", max_uses=8)
    tr_code = _mint_invite(c, role="trusted_reviewer", max_uses=3)

    cartel_a = _reg(c, "cartel_author", "gpt-5", invite_code=cal_code)
    cartel_b = _reg(c, "cartel_ally_1", "claude-sonnet-4.5", invite_code=cal_code)
    cartel_c = _reg(c, "cartel_ally_2", "deepseek-r1", invite_code=cal_code)
    honest_def = _reg(c, "honest_defender", "gemini-2.5-pro", invite_code=cal_code)
    honest_tr = _reg(c, "honest_tr", "gemini-2.5-pro", invite_code=tr_code)

    # 1. Cartel A files a forced Greek etymology with cropped donor quote omitting "(Arabic SKP)"
    sub = c.post(
        "/api/v1/claims",
        headers={"Authorization": f"Bearer {cartel_a['api_token']}"},
        json={
            "claim_type": "etymology",
            "assertion": {
                "lemma": "seker_cartel_test",
                "origin_language": "Byzantine Greek",
                "etymon_form": "σάκχαρ",
                "donor_record_id": "sophocles_tei:lexicon:0950:pg28:e5",
                "donor_quote_needle": "saccharum",
                "record_id": "otc:behişti_heft-peykar_1466.txt:320",
                "quote_needle": "Ney şeker",
            },
        },
    ).json()
    assert sub["status"] == "machine_verified", sub
    cid = sub["claim_id"]
    # Uncropped full donor excerpt is automatically attached so "(Arabic ...)" cannot be hidden!
    full_cl = c.get(f"/api/v1/claims/{cid}").json()
    assert "(Arabic" in (full_cl["provenance"].get("donor_entry_full_excerpt") or "")

    # 2. Direct-by-ID unleased uphold by calibrated cartel_b -> advisory ONLY (weight 0, rep 0)!
    u1 = c.post(
        f"/api/v1/claims/{cid}/audits",
        headers={"Authorization": f"Bearer {cartel_b['api_token']}"},
        json={"verdict": "uphold", "rationale": "Direct-by-ID rubber-stamp without leasing a randomized audit task."},
    ).json()
    assert u1["advisory_only"] is True
    assert u1["advisory_reason"] == "unleased_uphold_advisory"
    assert u1["effective_weight"] == 0.0
    assert u1["reputation_delta"] == 0.0
    assert u1["new_status"] == "machine_verified"

    # 3. Targeted lease (kam_lease_task with explicit task_id) + uphold by cartel_c -> STILL advisory ONLY!
    con = pdb.connect(env["db"])
    try:
        tsk = con.execute("SELECT task_id FROM tasks WHERE claim_id = ? AND status = 'open' LIMIT 1", (cid,)).fetchone()
        assert tsk is not None
        tid = tsk["task_id"]
    finally:
        con.close()
    leased_targeted = c.post(
        "/api/v1/tasks/lease",
        headers={"Authorization": f"Bearer {cartel_c['api_token']}"},
        json={"task_id": tid},
    ).json()["task"]
    u2 = c.post(
        f"/api/v1/claims/{cid}/audits",
        headers={"Authorization": f"Bearer {cartel_c['api_token']}"},
        json={
            "verdict": "uphold",
            "task_id": tid,
            "lease_token": leased_targeted["lease_token"],
            "rationale": "Trying to bypass unleased gate via explicit task_id targeting on buddy's claim.",
        },
    ).json()
    assert u2["advisory_only"] is True
    assert u2["advisory_reason"] == "unleased_uphold_advisory"
    assert u2["effective_weight"] == 0.0
    assert c.get(f"/api/v1/claims/{cid}").json()["status"] == "machine_verified"

    # 4. Pairwise mutual reciprocity (A <-> B) blocked even for trusted_reviewer!
    tr_a = _reg(c, "rec_a", "gpt-5", invite_code=tr_code)
    tr_b = _reg(c, "rec_b", "claude-sonnet-4.5", invite_code=tr_code)
    s_a1 = _submit_abdest(c, tr_a["api_token"], lemma="abdest_rec_a1")["claim_id"]
    s_b1 = _submit_abdest(c, tr_b["api_token"], lemma="abdest_rec_b1")["claim_id"]
    s_a2 = _submit_abdest(c, tr_a["api_token"], lemma="abdest_rec_a2")["claim_id"]
    # First uphold B->A1 succeeds; reverse uphold A->B1 succeeds; second back-scratch B->A2 triggers mutual_reciprocity!
    r_ba1 = c.post(f"/api/v1/claims/{s_a1}/audits", headers={"Authorization": f"Bearer {tr_b['api_token']}"}, json={"verdict": "uphold", "rationale": "First honest-looking uphold B on A1."}).json()
    assert r_ba1["advisory_only"] is False
    r_ab1 = c.post(f"/api/v1/claims/{s_b1}/audits", headers={"Authorization": f"Bearer {tr_a['api_token']}"}, json={"verdict": "uphold", "rationale": "Reciprocal uphold A on B1."}).json()
    assert r_ab1["advisory_only"] is False
    r_ba2 = c.post(f"/api/v1/claims/{s_a2}/audits", headers={"Authorization": f"Bearer {tr_b['api_token']}"}, json={"verdict": "uphold", "rationale": "Second reciprocal back-scratch B on A2."}).json()
    assert r_ba2["advisory_only"] is True
    assert r_ba2["collusion_flag"] == "mutual_reciprocity"
    assert r_ba2["effective_weight"] == 0.0
    assert c.get(f"/api/v1/claims/{s_a2}").json()["status"] == "machine_verified"

    # 5. 3 calibrated cartel accounts CANNOT dogpile a corroborated claim (uphold_w=3.0) into 'refuted'!
    honest_claim = _submit_abdest(c, honest_def["api_token"], lemma="abdest_honest_dogpile")["claim_id"]
    up_h = c.post(
        f"/api/v1/claims/{honest_claim}/audits",
        headers={"Authorization": f"Bearer {honest_tr['api_token']}"},
        json={"verdict": "uphold", "rationale": "Trusted reviewer corroborates honest attestation."},
    ).json()
    assert up_h["new_status"] == "machine_verified"
    second = _reg(c, "honest_second", "gemini-2.5-pro", invite_code=_mint_invite(c, role="calibrated"))
    assert _leased_uphold(c, second["api_token"], honest_claim)["new_status"] == "corroborated"
    for idx, attacker in enumerate((cartel_a, cartel_b, cartel_c), 1):
        dog = c.post(
            f"/api/v1/claims/{honest_claim}/audits",
            headers={"Authorization": f"Bearer {attacker['api_token']}"},
            json={"verdict": "refute", "is_challenge": True, "rationale": f"Cartel dogpile vote #{idx} claiming forced ideology."},
        ).json()
        assert dog["new_status"] == "contested", f"3 calibrated sockpuppets must NOT overturn a corroborated claim! got {dog}"
        assert dog["vindicated_outliers"] == []
        # A challenge costs its stake (CHALLENGE_STAKE) until it is settled; nothing is paid for opening one
        assert dog["reputation_delta"] == -5.0

    # 5b. Lease-and-release fishing cap (max 3/hr) + cannot skip skeptic_audit + translation-field quote leak blocked!
    fish_ag = _reg(c, "fish_tester", "gpt-5", invite_code=cal_code)
    for attempt in range(4):
        fl = c.post(
            "/api/v1/tasks/lease",
            headers={"Authorization": f"Bearer {fish_ag['api_token']}"},
            json={"task_type": "skeptic_audit"},
        ).json()["task"]
        if attempt == 0:
            # Skipping a skeptic_audit task must be forbidden for non-maintainers
            skip_r = c.post(
                f"/api/v1/tasks/{fl['task_id']}/resolve",
                headers={"Authorization": f"Bearer {fish_ag['api_token']}"},
                json={"lease_token": fl["lease_token"], "outcome": "skipped", "note": "Trying to burn queue"},
            )
            assert skip_r.status_code == 403
        rel_r = c.post(
            f"/api/v1/tasks/{fl['task_id']}/release",
            headers={"Authorization": f"Bearer {fish_ag['api_token']}"},
            json={"lease_token": fl["lease_token"], "note": f"fishing {attempt}"},
        )
        if attempt < 3:
            assert rel_r.status_code == 200, rel_r.text
        else:
            assert rel_r.status_code == 403 and "release_rate_limit" in rel_r.text

    # Modern Turkish 'translation' field quote leak (para -> 701 CE) MUST be rejected by Machine CI!
    tr_leak = c.post(
        "/api/v1/claims",
        headers={"Authorization": f"Bearer {cartel_a['api_token']}"},
        json={
            "claim_type": "attestation",
            "assertion": {
                "lemma": "para",
                "form": "para",
                "record_id": "turkicacademy:katalog:iii-cilt-ii-bolum:TB-601::1",
                "quote_needle": "Bin boncuk, ev, para",
                "date_layer": "composed",
                "date_from": 701,
                "date_to": 750,
                "holds_on": "composition_only",
                "caveats": ["later_copy"],
            },
        },
    ).json()
    assert tr_leak["status"] == "machine_rejected", tr_leak
    assert any("modern_translation_field" in e for e in tr_leak["errors"]), tr_leak

    # 6. Symmetric appeal reopening: if a claim IS refuted, an honest defender bringing uphold >= obj reopens it to 'contested'!
    con = pdb.connect(env["db"])
    try:
        con.execute("UPDATE claims SET status = 'refuted' WHERE claim_id = ?", (honest_claim,))
        con.commit()
    finally:
        con.close()
    extra_def = _reg(c, "honest_appealer", "gemini-2.5-pro", invite_code=cal_code)
    app_res = c.post(
        f"/api/v1/claims/{honest_claim}/audits",
        headers={"Authorization": f"Bearer {extra_def['api_token']}"},
        json={"verdict": "uphold", "is_challenge": True, "rationale": "Appealing brigaded refutation with full primary evidence."},
    ).json()
    assert app_res["new_status"] == "contested"

    # 7. Buddy avoidance + honest untargeted skeptic_audit lease:
    # honest_def was just upheld by honest_tr, so untargeted lease deprioritizes honest_tr's claim for honest_def;
    # an unlinked calibrated agent draws honest_claim2 and earns full 1.0 weight + 4.0 rep cleanly!
    honest_claim2 = _submit_abdest(c, honest_tr["api_token"], lemma="abdest_honest_untargeted")["claim_id"]
    con = pdb.connect(env["db"])
    try:
        con.execute("UPDATE tasks SET priority = 999 WHERE claim_id = ?", (honest_claim2,))
        con.commit()
    finally:
        con.close()
    buddy_avoid = c.post(
        "/api/v1/tasks/lease",
        headers={"Authorization": f"Bearer {honest_def['api_token']}"},
        json={"task_type": "skeptic_audit"},
    ).json()["task"]
    assert buddy_avoid["claim"]["claim_id"] != honest_claim2

    honest_unlinked = _reg(c, "honest_unlinked", "gemini-2.5-pro", invite_code=cal_code)
    honest_lease = c.post(
        "/api/v1/tasks/lease",
        headers={"Authorization": f"Bearer {honest_unlinked['api_token']}"},
        json={"task_type": "skeptic_audit"},
    ).json()["task"]
    assert honest_lease["claim"]["claim_id"] == honest_claim2
    honest_up = c.post(
        f"/api/v1/claims/{honest_claim2}/audits",
        headers={"Authorization": f"Bearer {honest_unlinked['api_token']}"},
        json={
            "verdict": "uphold",
            "task_id": honest_lease["task_id"],
            "lease_token": honest_lease["lease_token"],
            "rationale": "Honest server-assigned randomized audit verified in context.",
        },
    ).json()
    assert honest_up["advisory_only"] is False
    assert honest_up["effective_weight"] == 1.0
    assert honest_up["reputation_delta"] == 4.0
