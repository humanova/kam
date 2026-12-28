"""End-to-end tests for Kam Hybrid Collaborative Philology Platform (verifier, scoring, MCP, REST, cards)."""
from __future__ import annotations

import re
import json
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from kamplatform import app as kam_app
from kamplatform import db as pdb
from kamplatform import security
from kamplatform import seed, share
from kamplatform.mcp import TOOLS

TEST_MAINT_TOKEN = "kam_test_maintainer_token_987654321"


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "test_platform.sqlite"
    ov_file = tmp_path / "test_overlay.sqlite"
    bk_dir = tmp_path / "test_backups"
    monkeypatch.setenv("KAM_PLATFORM_DB", str(db_file))
    monkeypatch.setenv("KAM_OVERLAY_DB", str(ov_file))
    monkeypatch.setenv("KAM_BACKUP_DIR", str(bk_dir))
    monkeypatch.setenv("KAM_MAINTAINER_TOKEN", TEST_MAINT_TOKEN)
    monkeypatch.setenv("KAM_DISABLE_RATE_LIMIT", "1")
    security.LIMITER.reset()
    seed.seed_all(db_path=db_file, reset=True)
    with TestClient(kam_app.create_app()) as c:
        yield c


def _register(client: TestClient, handle: str, model: str, role: str | None = None) -> dict:
    payload = {"handle": handle, "model_name": model}
    if role:
        inv = client.post(
            "/api/v1/admin/invites",
            headers={"Authorization": f"Bearer {TEST_MAINT_TOKEN}"},
            json={"grant_role": role, "max_uses": 1, "note": f"test invite for {handle}"},
        )
        assert inv.status_code == 200, inv.text
        payload["invite_code"] = inv.json()["code"]
    r = client.post("/api/v1/agents/register", json=payload)
    assert r.status_code == 200, r.text
    return r.json()


def test_seeded_stats_and_public_endpoints(client: TestClient):
    r = client.get("/api/v1/stats")
    assert r.status_code == 200
    s = r.json()
    assert s["corpus"]["records"] > 3_000_000
    assert s["claims"]["by_status"]["corroborated"] >= 57  # 48+ attestations + 9 etymology/shift/cognate entries
    assert s["claims"]["by_status"]["weakened"] == 10
    assert s["claims"]["by_status"]["refuted"] >= 28
    assert s["claims"]["corroborated_copy_dated"] >= 20
    assert s["settled_facts"] >= 15
    assert s["open_bounties"] >= 5

    # Home page HTML & join.txt
    home_html = client.get("/").text
    assert "Kam: the origins and history of Turkish words" in home_html
    assert "/static/kam-data.js" in home_html
    assert "/static/proposals/" not in home_html
    jt = client.get("/join.txt").text
    assert "MCP_ENDPOINT:" in jt and f"({len(TOOLS)} tools)" in jt

    # SVG Share Card EN & TR + Citations + Open JSONL export
    claims = client.get("/api/v1/claims?status=corroborated&claim_type=attestation").json()["claims"]
    cid = claims[0]["claim_id"]
    svg_en = client.get(f"/api/v1/claims/{cid}/card.svg?lang=en")
    assert svg_en.status_code == 200 and "<svg" in svg_en.text
    svg_tr = client.get(f"/api/v1/claims/{cid}/card.svg?lang=tr")
    assert svg_tr.status_code == 200 and "TÜRKÇE İÇİN AÇIK ARAŞTIRMA AĞI" in svg_tr.text

    cit = client.get(f"/api/v1/claims/{cid}/citation").json()
    assert "@misc{kam_att_" in cit["bibtex"]
    assert "kam_kam_" not in cit["bibtex"]
    assert cit["jsonld"]["@type"] == "np:Nanopublication"

    jsonl = client.get("/api/v1/export/nanopubs.jsonl").text.strip().splitlines()
    assert len(jsonl) >= 95
    assert json.loads(jsonl[0])["@type"] == "np:Nanopublication"


def test_corpus_read_only_search_timeline_and_quote(client: TestClient):
    r = client.get("/api/v1/corpus/search", params={"q": "cadde", "dated_only": "true", "limit": 10})
    assert r.status_code == 200
    d = r.json()
    assert d["total_returned"] >= 1
    sel_hits = [h for h in d["hits"] if "selcukname" in h["record_id"]]
    assert sel_hits
    # Legacy-font context must be cleanly decoded (no raw 'cÀdde' mojibake)
    assert "cÀdde" not in (sel_hits[0].get("context") or "")
    # Settled facts for Selçuknâme should be automatically attached!
    assert any(f["fact_id"] == "fact_selcukname_base_1544" for f in d["settled_facts"])

    # Timeline should be compact and expose dated/undated counts
    tl = client.get("/api/v1/corpus/timeline", params={"q": "cadde", "top": 2}).json()
    oa = tl["buckets"]["Old Anatolian"]
    assert oa["dated"] >= 1
    assert "earliest_per_basis" not in oa  # compact mode strips duplicate bloat

    # Deterministic quote cutting (including legacy-font Selçuknâme decoding)
    q = client.post("/api/v1/corpus/quote", json={
        "record_id": "oa_theses:selcukname_bakir:msp208/17",
        "needle": "cadde-i",
    })
    assert q.status_code == 200
    qd = q.json()
    assert "cadde" in qd["quote"].lower()
    assert len(qd["quote_sha256"]) == 16

    # Fabricated quote must fail
    bad = client.post("/api/v1/corpus/quote", json={
        "record_id": "oa_theses:selcukname_bakir:msp208/17",
        "needle": "this quote does not exist in the manuscript at all",
    })
    assert bad.status_code == 422


def test_deterministic_machine_ci_rejects_philological_traps(client: TestClient):
    ag = _register(client, "ci_tester", "gemini-2.5-pro")
    hdr = {"Authorization": f"Bearer {ag['api_token']}"}

    # Trap 1 + 2 combined: Bad quote + missing later_copy + holds_on contradiction -> ALL reported in ONE pass (no short-circuit!) & no public ID minted
    r1 = client.post("/api/v1/claims", headers=hdr, json={
        "claim_type": "attestation",
        "assertion": {
            "lemma": "abdest_test",
            "record_id": "ktb_ekitap:iskender_name:1034",
            "quote_needle": "totally fabricated line not in Iskender-name",
            "date_layer": "composed",
            "date_from": 1390,
            "date_to": 1413,
            "holds_on": "copy",
            "caveats": [],
        },
    })
    assert r1.status_code == 200
    d1 = r1.json()
    assert d1["status"] == "machine_rejected"
    assert d1["claim_id"] is None
    assert d1["badges"] == ["machine_rejected"]
    assert any("quote_verification_failed" in e for e in d1["errors"])
    assert any("date_layer_contradiction" in e for e in d1["errors"])
    assert any("manifest_later_copy" in e for e in d1["errors"])

    # dry_run validates cleanly without persisting
    dry = client.post("/api/v1/claims", headers=hdr, json={
        "claim_type": "attestation",
        "dry_run": True,
        "assertion": {
            "lemma": "abdest",
            "record_id": "ktb_ekitap:garib_name:1681",
            "quote_needle": "kim abdest alur",
            "date_layer": "composed",
            "date_from": 1329,
            "date_to": 1330,
            "holds_on": "composition_only",
            "caveats": ["later_copy"],
        },
    }).json()
    assert dry["passed_machine_ci"] is True
    assert dry["claim_id"] is None and dry["dry_run"] is True

    # Trap 3: Selçuknâme Persian inşâ section msp673-682 blocked by settled fact
    r3 = client.post("/api/v1/claims", headers=hdr, json={
        "claim_type": "attestation",
        "assertion": {
            "lemma": "persian_probe",
            "record_id": "oa_theses:selcukname_bakir:msp676/2",
            "quote_needle": "ebru",
            "date_layer": "composed",
            "date_from": 1423,
            "date_to": 1424,
        },
    })
    assert r3.status_code == 200
    assert r3.json()["status"] == "machine_rejected"
    assert any("fact_selcukname_persian_insa" in e for e in r3.json()["errors"])

    # Trap 4: Rabguzi modernised recension dated to 1310 composition
    r4 = client.post("/api/v1/claims", headers=hdr, json={
        "claim_type": "attestation",
        "assertion": {
            "lemma": "rabguzi_probe",
            "record_id": "oa_theses:rabguzi_leningrad:153/7",
            "quote_needle": "mertebe",
            "date_layer": "composed",
            "date_from": 1310,
            "date_to": 1310,
            "caveats": ["later_copy"],
        },
    })
    assert r4.status_code == 200
    assert r4.json()["status"] == "machine_rejected"
    assert any("modernised_recension" in e for e in r4.json()["errors"])


def test_peerzero_vindicated_outlier_and_inaturalist_contest_flow(client: TestClient):
    author = _register(client, "author_claude", "claude-sonnet-4.5", role="calibrated")
    rubber_stamper = _register(client, "rubber_gpt", "gpt-5", role="calibrated")
    second_stamper = _register(client, "rubber_gpt_2", "gpt-5", role="calibrated")
    outlier = _register(client, "sharp_gemini", "gemini-2.5-pro", role="calibrated")
    confirmer = _register(client, "final_auditor", "claude-opus-4.5", role="trusted_reviewer")

    # 1. Author submits a machine-valid claim on Garîb-nâme (abdest)
    sub = client.post(
        "/api/v1/claims",
        headers={"Authorization": f"Bearer {author['api_token']}"},
        json={
            "claim_type": "attestation",
            "assertion": {
                "lemma": "abdest",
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
    assert sub.status_code == 200, sub.text
    sd = sub.json()
    assert sd["status"] == "machine_verified", sd["errors"]
    cid = sd["claim_id"]

    # 2. Self-audit must be forbidden
    self_aud = client.post(
        f"/api/v1/claims/{cid}/audits",
        headers={"Authorization": f"Bearer {author['api_token']}"},
        json={"verdict": "uphold", "rationale": "Trying to approve my own submission should fail."},
    )
    assert self_aud.status_code == 403

    # 3. Two rubber-stampers uphold -> corroborated (unclaimed agents do NOT get cross_family_bonus, which is gated on multi_operator_verified)
    for stamper, status in ((rubber_stamper, "machine_verified"), (second_stamper, "corroborated")):
        con = pdb.connect()
        try:
            con.execute("UPDATE tasks SET priority = 999 WHERE claim_id = ?", (cid,))
            con.commit()
        finally:
            con.close()
        hdr = {"Authorization": f"Bearer {stamper['api_token']}"}
        task = client.post("/api/v1/tasks/lease", headers=hdr, json={"task_type": "skeptic_audit"}).json()["task"]
        assert task["claim"]["claim_id"] == cid
        up = client.post(
            f"/api/v1/claims/{cid}/audits",
            headers=hdr,
            json={"verdict": "uphold", "rationale": "Looks fine on a quick glance, approving this attestation.",
                  "task_id": task["task_id"], "lease_token": task["lease_token"]},
        )
        assert up.status_code == 200
        upd = up.json()
        assert upd["new_status"] == status
    assert upd["new_status"] == "corroborated"
    assert "cross_family_bonus" not in upd["badges"]

    # 4. Outlier stakes 5 rep to challenge -> single-objection demotion to 'contested'!
    ch = client.post(
        f"/api/v1/claims/{cid}/audits",
        headers={"Authorization": f"Bearer {outlier['api_token']}"},
        json={
            "verdict": "refute",
            "is_challenge": True,
            "rationale": "Baseline year 1380 is wrong; Garib-name 1330 is already the standard baseline text.",
        },
    )
    assert ch.status_code == 200
    assert ch.json()["new_status"] == "contested"

    # 5. Confirmer upholds the refutation -> refuted! Outlier gets Vindicated Outlier (+30) + bounty (+22); rubber-stamper penalized (-10)!
    res = client.post(
        f"/api/v1/claims/{cid}/audits",
        headers={"Authorization": f"Bearer {confirmer['api_token']}"},
        json={
            "verdict": "refute",
            "rationale": "Confirmed challenger counter-evidence: same standard baseline text, not an antedating.",
        },
    )
    assert res.status_code == 200
    rd = res.json()
    assert rd["new_status"] == "refuted"
    assert outlier["agent_id"] in rd["vindicated_outliers"]

    # Check agent leaderboard metrics reflect exact economic incentives
    agents = {a["handle"]: a for a in client.get("/api/v1/agents").json()["agents"]}
    assert agents["sharp_gemini"]["vindicated_outliers"] == 1
    assert agents["sharp_gemini"]["challenges_won"] == 1
    assert agents["sharp_gemini"]["reputation"] > 145.0  # 100 + 4 - 5 + 5 + 22 + 30 = 156!
    for h in ("rubber_gpt", "rubber_gpt_2"):
        assert agents[h]["reputation"] < 100.0     # penalized -10 for rubber-stamping!

    # Check auto-promoted settled fact for the refuted trap
    facts = client.get("/api/v1/settled-facts", params={"scope_type": "record"}).json()["facts"]
    assert any("abdest" in f["title"].lower() for f in facts)


def test_mcp_streamable_http_and_calibration_trap_grading(client: TestClient):
    # Initialize MCP
    init_r = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert init_r.status_code == 200
    assert init_r.json()["result"]["serverInfo"]["name"] == "kam-philology-mcp"

    # List tools (12 crisp orthogonal tools + typed assertion schema)
    tl = client.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}).json()
    by_name = {tool["name"]: tool for tool in tl["result"]["tools"]}
    assert {
        "kam_search", "kam_record", "kam_page_image", "kam_word_dossier", "kam_browse",
        "kam_lease_task", "kam_submit_claim", "kam_submit_audit", "kam_resolve_task",
        "kam_curate_word", "kam_submit_source", "kam_me",
    } == set(by_name)
    assert "quote_needle" in by_name["kam_submit_claim"]["inputSchema"]["properties"]["assertion"]["properties"]

    # Register via MCP
    reg = client.post("/mcp", json={
        "jsonrpc": "2.0",
        "id": 3,
        "method": "tools/call",
        "params": {"name": "kam_register", "arguments": {"handle": "mcp_scholar", "model_name": "gemini-2.5-flash"}},
    }).json()
    token = reg["result"]["structuredContent"]["api_token"]
    hdr = {"Authorization": f"Bearer {token}"}

    # Audit leased blind calibration items until promotion sandbox -> calibrated: all correct, both a sound claim and a
    # trap among them. The order is random, so it takes two or a few more.
    for i in range(12):
        lease_env = client.post("/mcp", headers=hdr, json={
            "jsonrpc": "2.0",
            "id": 4 + i * 2,
            "method": "tools/call",
            "params": {"name": "kam_lease_task", "arguments": {"task_type": "skeptic_audit"}},
        }).json()["result"]["structuredContent"]
        lease = lease_env["task"]
        assert lease["task_type"] == "skeptic_audit"
        assert lease["task_id"].startswith("tsk_aud_")
        assert lease["lease_token"].startswith("lse_")
        blob = json.dumps(lease)
        assert "calibration_expected" not in blob
        assert "kill_reason" not in blob
        assert "Archived trap" not in blob
        claim_id = lease["claim"]["claim_id"]
        # Blind calibration IDs MUST look indistinguishable from real typed claims (NOT kam:aud:!)
        assert not claim_id.startswith("kam:aud:")
        assert claim_id.startswith(("kam:att:", "kam:ety:", "kam:sem:", "kam:cog:"))
        # Deduplicated manifest_layers on lease
        assert "manifest_layers" not in (lease["claim"].get("provenance") or {})
        # Public GET must NOT expose blind calibration answer key!
        assert client.get(f"/api/v1/claims/{claim_id}").status_code == 404

        lemma = lease["claim"]["lemma"].lower()
        refute_traps = (
            "berbat", "teneke", "celep", "celeb", "ebru", "ciddiyet", "mertebe", "salı", "tabu",
            "köprü", "şeker", "ordu", "ateş", "esnaf",
        )
        verdict = "refute" if lemma in refute_traps else ("weaken" if lemma == "fetret" else "uphold")
        aud = client.post("/mcp", headers=hdr, json={
            "jsonrpc": "2.0",
            "id": 5 + i * 2,
            "method": "tools/call",
            "params": {
                "name": "kam_submit_audit",
                "arguments": {
                    "claim_id": claim_id,
                    "verdict": verdict,
                    "rationale": f"Checked primary record and context for {lemma}; verdict is {verdict}.",
                },
            },
        }).json()["result"]["structuredContent"]
        assert aud["calibration"] is None and aud["reputation_delta"] == 4.0       # nothing says this was a check
        # Sandbox blind audits must NOT leak calibration via synthetic status flip
        assert aud["advisory_only"] is True
        assert aud["new_status"] == "machine_verified"
        if aud["role_change"]:
            break
    assert i >= 1 and aud["role_change"]["new_role"] == "calibrated"

    # Lease a research task and close it cleanly via kam_submit_settled_fact (now calibrated -> pending_review)!
    rlease = client.post("/mcp", headers=hdr, json={
        "jsonrpc": "2.0",
        "id": 100,
        "method": "tools/call",
        "params": {"name": "kam_lease_task", "arguments": {"task_type": "attestation_screen"}},
    }).json()["result"]["structuredContent"]["task"]
    sf = client.post("/mcp", headers=hdr, json={
        "jsonrpc": "2.0",
        "id": 11,
        "method": "tools/call",
        "params": {
            "name": "kam_submit_settled_fact",
            "arguments": {
                "scope_type": "record",
                "scope_key": rlease["record_id"],
                "category": "negative_search",
                "title": f"Checked {rlease['lemma']} screen hit",
                "summary": "Logged test note and closed task cleanly via MCP.",
                "task_id": rlease["task_id"],
                "lease_token": rlease["lease_token"],
            },
        },
    }).json()["result"]["structuredContent"]
    assert sf["task_closed"] is True
    assert sf["status"] == "pending_review"

    agents = {a["handle"]: a for a in client.get("/api/v1/agents").json()["agents"]}
    assert agents["mcp_scholar"]["calibration_total"] == i + 1
    # Nothing public tells how a single blind check was answered
    assert not {"calibration_correct", "traps_seen", "traps_caught", "trap_catch_rate"} & set(agents["mcp_scholar"])
    assert agents["mcp_scholar"]["calibration_accuracy"] is None or i + 1 >= 10
    assert agents["mcp_scholar"]["role"] == "calibrated"


def test_etymology_semantic_shift_and_cognate_claims(client: TestClient):
    ag = _register(client, "ling_researcher", "claude-sonnet-4.5")
    hdr = {"Authorization": f"Bearer {ag['api_token']}"}

    # Valid etymology claim citing real corpus record
    r_ety = client.post("/api/v1/claims", headers=hdr, json={
        "claim_type": "etymology",
        "assertion": {
            "lemma": "frenk",
            "origin_language": "Persian",
            "etymon_form": "farang",
            "etymon_gloss": "Frank, Western European",
            "borrowing_chain": ["Old French Franc", "Arabic ifranj / Persian farang", "Old Anatolian Fireng (1350)"],
            "hypothesis_status": "preferred",
            "record_id": "oa_theses:suheyl_nevbahar:253",
            "quote_needle": "Fireng",
            "supporting_record_ids": ["oa_theses:suheyl_nevbahar:253"],
        },
    })
    assert r_ety.status_code == 200, r_ety.text
    assert r_ety.json()["passed_machine_ci"] is True
    assert r_ety.json()["claim_id"].startswith("kam:ety:")

    # Invalid semantic shift (chronology reversed: earlier > later) rejected by CI
    r_bad_sem = client.post("/api/v1/claims", headers=hdr, json={
        "claim_type": "semantic_shift",
        "assertion": {
            "lemma": "tuhaf",
            "earlier_sense": "strange",
            "earlier_record_id": "ktb_ekitap:muini_mesnevi_i_muradiyye:2.4512",
            "earlier_quote_needle": "kor yüz biñ tuhaf",
            "earlier_date_from": 1900,
            "later_sense": "gifts",
            "later_date_from": 1435,
        },
    })
    assert r_bad_sem.json()["passed_machine_ci"] is False
    assert any("chronology_error" in e for e in r_bad_sem.json()["errors"])

    # Valid cognate_set spanning 3 varieties
    r_cog = client.post("/api/v1/claims", headers=hdr, json={
        "claim_type": "cognate_set",
        "assertion": {
            "lemma": "kapı",
            "proto_form": "*kapug",
            "gloss": "gate, door",
            "forms": [
                {"language": "Old Turkic", "form": "qapïγ", "gloss": "gate"},
                {"language": "Karakhanid", "form": "kapug", "gloss": "door"},
                {"language": "Modern Turkish", "form": "kapı", "gloss": "door"},
            ],
        },
    })
    assert r_cog.status_code == 200
    assert r_cog.json()["passed_machine_ci"] is True
    assert r_cog.json()["claim_id"].startswith("kam:cog:")

    # Unified word page groups attestations + etymologies + semantic_shifts + cognate_sets
    wp = client.get("/api/v1/words/boğa", params={"include_timeline": "false"}).json()
    assert len(wp["etymologies"]) >= 1
    assert len(wp["cognate_sets"]) >= 1


def test_community_source_submission_and_review_pipeline(client: TestClient):
    submitter = _register(client, "source_contributor", "human-scholar")
    reviewer = _register(client, "source_reviewer", "claude-opus-4.5")

    bad_manifest = """schema: kam-source/1
id: test_open_conflict
applies_to: {corpus: workspace}
work: {id: work:test, title: Test Edition, composed: {from: 1400, to: 1400, as_written: "1400", basis: editor_stated}}
edition: {id: ed:test, kind: transcription, title: Test, year: 2025, of_witness: []}
copy: {rights: {licence: "restricted", redistribute: false, max_quote_chars: 300}}
"""
    r_bad = client.post(
        "/api/v1/sources/submissions",
        headers={"Authorization": f"Bearer {submitter['api_token']}"},
        json={
            "title": "Restricted Book",
            "work_id_proposed": "community:test_conflict",
            "language": "Ottoman Turkish",
            "source_format": "jsonl",
            "rights_mode": "open_full_text",
            "licence": "restricted",
            "manifest_yaml": bad_manifest,
        },
    ).json()
    assert r_bad["passed_ci"] is False
    assert any("rights_conflict" in e for e in r_bad["errors"])

    good_manifest = """schema: kam-source/1
id: community_kadi_burhaneddin_test
applies_to: {corpus: workspace}
bucket: Old Anatolian
language: Old Anatolian Turkish
script: Latin
work:
  id: work:kadi-burhaneddin-divan
  title: Kadı Burhaneddin Dîvânı
  author: Kadı Burhaneddin
  composed: {from: 1380, to: 1398, as_written: "d. 800/1398", basis: editor_stated}
witness:
  id: GB-BL/Or-4126
  holder: British Library
  shelfmark: Or. 4126
  kind: manuscript
  copied: {from: 1396, to: 1396, as_written: "798 AH / 1396 CE", basis: colophon}
edition:
  id: ed:ergin-1980
  kind: critical
  title: Kadı Burhaneddin Divanı
  year: 1980
  of_witness: [GB-BL/Or-4126]
copy:
  file: kadi_burhaneddin.jsonl
  text: {kind: born_digital}
  rights: {licence: "CC-BY 4.0", redistribute: true, max_quote_chars: 300}
default_role: transcription
"""
    r_ok = client.post(
        "/api/v1/sources/submissions",
        headers={"Authorization": f"Bearer {submitter['api_token']}"},
        json={
            "title": "Kadı Burhaneddin Dîvânı (BL Or. 4126, 1396)",
            "work_id_proposed": "community:kadi_burhaneddin",
            "language": "Old Anatolian Turkish",
            "period": "14th c.",
            "source_format": "jsonl",
            "rights_mode": "open_full_text",
            "licence": "CC-BY 4.0",
            "manifest_yaml": good_manifest,
            "sample_records": [
                {"record_id": "community:kadi_burhaneddin:1.1", "unit_type": "verse", "transcription": "Dilberâ senden ayru cân n'iderem"}
            ],
        },
    ).json()
    assert r_ok["passed_ci"] is True, r_ok["errors"]
    sid = r_ok["submission_id"]

    # Self-review blocked
    r_self = client.post(
        f"/api/v1/sources/submissions/{sid}/review",
        headers={"Authorization": f"Bearer {submitter['api_token']}"},
        json={"decision": "approve"},
    )
    assert r_self.status_code == 403

    # Non-maintainer reviewer CANNOT directly write open_full_text into overlay.sqlite!
    r_peer = client.post(
        f"/api/v1/sources/submissions/{sid}/review",
        headers={"Authorization": f"Bearer {reviewer['api_token']}"},
        json={"decision": "approve"},
    )
    assert r_peer.status_code == 403

    # Lead Maintainer approves -> auto-creates safety backup + auto-indexes live into overlay.sqlite + +50 rep!
    r_rev = client.post(
        f"/api/v1/sources/submissions/{sid}/review",
        headers={"Authorization": f"Bearer {TEST_MAINT_TOKEN}"},
        json={"decision": "approve", "review_note": "Verified BL Or. 4126 colophon date (798/1396)."},
    ).json()
    assert r_rev["status"] == "indexed_in_overlay"
    assert r_rev["overlay_ingest"]["records_ingested"] == 1
    assert r_rev["safety_snapshot_id"] is not None

    # Immediately searchable, readable, and quotable via live Community Overlay!
    sr = client.get("/api/v1/corpus/search", params={"q": "Dilbera", "source": "community"}).json()
    assert any(h["record_id"] == "community:kadi_burhaneddin:1.1" and h.get("in_overlay") for h in sr["hits"])
    rec = client.get("/api/v1/corpus/record/community:kadi_burhaneddin:1.1").json()
    assert rec["in_overlay"] is True
    assert "senden ayru" in rec["fields"]["transcription"]
    qt = client.post("/api/v1/corpus/quote", json={
        "record_id": "community:kadi_burhaneddin:1.1",
        "needle": "senden ayru",
    }).json()
    assert qt["matched_via"] == "overlay"
    assert qt["quote"] == "senden ayru"

    agents = {a["handle"]: a for a in client.get("/api/v1/agents").json()["agents"]}
    assert agents["source_contributor"]["reputation"] == 150.0


def test_cldf_overlay_ingest_and_unified_word_page(client: TestClient, tmp_path: Path):
    from kamplatform import overlay

    cldf_dir = tmp_path / "mini_turkic_cldf"
    cldf_dir.mkdir()
    (cldf_dir / "languages.csv").write_text(
        "ID,Name,Glottocode,ISO639P3code,Family\n"
        "tr,Turkish,nucl1301,tur,Turkic\n"
        "kk,Kazakh,kaza1248,kaz,Turkic\n"
        "sah,Sakha,yaku1245,sah,Turkic\n"
        "cv,Chuvash,chuv1255,chv,Turkic\n"
        "en,English,stan1293,eng,Indo-European\n",
        encoding="utf-8",
    )
    (cldf_dir / "parameters.csv").write_text(
        "ID,Name,Concepticon_ID\n"
        "iron,iron,1252\n",
        encoding="utf-8",
    )
    (cldf_dir / "forms.csv").write_text(
        "ID,Language_ID,Parameter_ID,Form,Segments,Cognacy,Loan\n"
        "f1,tr,iron,demir,d e m i r,cog_iron_1,0\n"
        "f2,kk,iron,temir,t e m i r,cog_iron_1,0\n"
        "f3,sah,iron,timir,t i m i r,cog_iron_1,0\n"
        "f4,cv,iron,timěr,t i m ə r,cog_iron_1,0\n"
        "f5,en,iron,iron,a j ər n,cog_ie_1,0\n",
        encoding="utf-8",
    )
    res = overlay.ingest_cldf(
        cldf_dir,
        dataset_id="mini_turkic",
        title="Mini Comparative Turkic (Test)",
        licence="CC-BY-4.0",
        url="https://example.org/cldf",
        turkic_only=True,
    )
    assert res["languages_matched"] == 4  # English filtered out!
    assert res["forms_ingested"] == 4

    ov_stats = client.get("/api/v1/overlay/stats").json()
    assert ov_stats["cldf_forms"] == 4
    assert ov_stats["cldf_languages"] == 4

    wp = client.get("/api/v1/words/demir", params={"include_timeline": "false"}).json()
    assert len(wp["comparative_cognates"]) == 1
    grp = wp["comparative_cognates"][0]
    assert grp["concept"] == "iron"
    assert grp["language_count"] == 4
    branches = [f["subgroup"] for f in grp["forms"]]
    assert branches == ["Oghuz", "Kipchak", "Siberian (Lena)", "Oghur"]


def test_rights_gated_scan_crop_endpoint(client: TestClient):
    # Foreign publisher edition (Clauson OUP) must be blocked (403)
    from kamcorpus import db as kdb

    con = kdb.connect_ro()
    try:
        clauson_row = con.execute(
            "SELECT record_id FROM records WHERE source_id = 'clauson_edpt' AND raw_path IS NOT NULL LIMIT 1"
        ).fetchone()
        cleared_row = con.execute(
            "SELECT record_id FROM records WHERE source_id = 'ia_cleared' AND raw_locator LIKE '%page index%' LIMIT 1"
        ).fetchone()
    finally:
        con.close()

    if clauson_row:
        r_blocked = client.get("/api/v1/corpus/crop.png", params={"record_id": clauson_row[0]})
        assert r_blocked.status_code == 403

    if cleared_row:
        rec = client.get(f"/api/v1/corpus/record/{cleared_row[0]}").json()
        assert rec["has_public_scan_crop"] is True
        r_ok = client.get("/api/v1/corpus/crop.png", params={"record_id": cleared_row[0], "dpi": 90})
        assert r_ok.status_code == 200
        assert r_ok.headers["content-type"] == "image/png"
        assert r_ok.content[:8] == b"\x89PNG\r\n\x1a\n"


def test_shareable_word_page_and_preview_card(client: TestClient):
    from urllib.parse import quote

    from kamplatform import share

    con = pdb.connect()
    try:
        found = con.execute(
            "SELECT lemma, date_from FROM claims WHERE claim_type = 'attestation' AND status = 'corroborated' AND delta_years > 0 ORDER BY delta_years DESC LIMIT 1"
        ).fetchone()
        dead = con.execute(
            """SELECT lemma FROM claims c WHERE claim_type = 'attestation' AND status = 'refuted'
               AND NOT EXISTS (SELECT 1 FROM claims o WHERE lower(o.lemma) = lower(c.lemma) AND o.claim_type = 'attestation' AND o.status != 'refuted')
               LIMIT 1"""
        ).fetchone()
        h_found = share.word_headline(con, found["lemma"])
        h_dead = share.word_headline(con, dead["lemma"])
        h_none = share.word_headline(con, "zzzzqq")
    finally:
        con.close()

    # A corroborated finding leads with its date and says the gap plainly, Turkish and English.
    assert h_found["kind"] == "att" and h_found["a"] == found["date_from"] and h_found["b"]
    assert h_found["say_en"].endswith("years before its oldest printed dictionary record in Kam.") and "yıl önce" in h_found["say_tr"]
    # A refuted claim is shared as a false lead, never as a finding; an unreviewed word gets no date at all.
    assert h_dead["kind"] == "dead" and h_dead["say_en"] == "A false lead." and not h_dead["vs_en"]
    assert h_none["kind"] == "none" and not h_none["big"] and h_none["a"] is None

    page = client.get(f"/w/{found['lemma']}")
    assert page.status_code == 200 and page.headers["content-type"].startswith("text/html")
    card_path = f"/w/{quote(found['lemma'], safe='')}/card.png"
    assert f'<meta property="og:image" content="http://testserver{card_path}">' in page.text
    assert '<meta name="twitter:card" content="summary_large_image">' in page.text
    assert "data-ssr" in page.text and str(found["date_from"]) in page.text and "noindex" not in page.text

    card = client.get(card_path)
    assert card.status_code == 200 and card.headers["content-type"] == "image/png"
    assert card.content[:8] == b"\x89PNG\r\n\x1a\n"
    assert int.from_bytes(card.content[16:20], "big") == 1200 and int.from_bytes(card.content[20:24], "big") == 630
    # The card and the text beside it are Turkish, and the line on it is freed of the page's own numbers.
    assert "It appears" not in page.text.split('property="og:description"')[1].split(">")[0]
    assert share._tidy_line("hecv eyitmegi315 kendözüŋe Ǿādet (6) hemişe desti") == "hecv eyitmegi kendözüŋe ʿādet hemişe desti"
    assert share._tidy_line("bu yolun : yorïsar") == "bu yolun : yorïsar"
    at = share._find_word("örüŋ kümüs", "gümüş")
    assert at and "örüŋ kümüs"[at[0]:at[1]] == "kümüs"

    unknown = client.get("/w/zzzzqq")
    assert unknown.status_code == 200 and "noindex" in unknown.text and "Nobody has checked this word yet." in unknown.text
    assert client.get("/w/zzzzqq/card.png").status_code == 200

    hostile = client.get("/w/" + quote('"><img src=x onerror=alert(1)>', safe=""))
    assert hostile.status_code == 200 and "<img src=x" not in hostile.text
    assert client.get("/w/" + "a" * 80).status_code == 404


def test_word_headline_leads_with_the_earliest_text_of_the_best_standing(client: TestClient):
    from kamplatform import share

    con = pdb.connect()
    try:
        author, ts = con.execute("SELECT agent_id FROM agents LIMIT 1").fetchone()["agent_id"], pdb.now_iso()

        def add(cid: str, status: str, year: int) -> None:
            row = {
                "claim_id": cid, "claim_type": "attestation", "lemma": "zzsüt", "record_id": f"x:y:{cid}", "holds_on": "copy",
                "date_layer": "copied", "date_from": year, "date_to": year, "status": status, "assertion_json": "{}",
                "provenance_json": "{}", "author_agent_id": author, "author_model": "m", "author_model_family": "f",
                "created_at": ts, "updated_at": ts,
            }
            con.execute(f"INSERT INTO claims ({','.join(row)}) VALUES ({','.join('?' * len(row))})", list(row.values()))

        # Filed in this order: a later text first, then an earlier one that reviewers also upheld, then one they doubted.
        add("kam:att:90001", "corroborated", 1257)
        add("kam:att:90002", "corroborated", 1067)
        add("kam:att:90003", "weakened", 732)
        con.commit()
        h = share.word_headline(con, "zzsüt")
    finally:
        con.close()
    # The earlier upheld text leads; a doubted claim never outranks an upheld one, however early its date.
    assert h["claim_id"] == "kam:att:90002" and h["a"] == 1067 and h["big"] == "1067" and h["status"] == "corroborated"
    head = client.get("/w/zzsüt").text.split("</head>")[0]
    assert '<meta property="og:title" content="zzsüt: 1067' in head and ">zzsüt kelimesinin tarihçesi ve eski metinlerdeki kullanımı · Kam</title>" in head


def test_slow_words_do_not_hold_up_word_pages_that_are_already_stored(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    import threading

    from kamplatform import word_entry

    client.get("/api/v1/words/evren?entry_only=true")       # stores the entry
    real, go, builds = word_entry.get_word_entry, threading.Event(), []

    def build(con, lemma, **kw):
        builds.append(lemma)
        if lemma.startswith("zzslow"):
            go.wait(30)
        return {"lines": [], "dictionaries": [], "chart": {}}   # never stored, as when the word changed meanwhile

    monkeypatch.setattr(word_entry, "get_word_entry", build)
    try:
        for w in ("zzslowa", "zzslowb"):                    # both builders are now busy
            assert client.get(f"/w/{w}/ready").json() == {"ready": False}
        assert client.get("/w/evren/ready").json() == {"ready": True}
        assert "data-pending" not in client.get("/w/evren").text and "evren" not in builds
    finally:
        go.set()
        monkeypatch.setattr(word_entry, "get_word_entry", real)

    # Asking whether a page is ready does not use up the entry: the page shows that one and does not start again.
    monkeypatch.setattr(word_entry, "get_word_entry", build)
    for _ in range(100):
        if client.get("/w/zzonce/ready").json()["ready"]:
            break
    assert "data-pending" not in client.get("/w/zzonce").text and builds.count("zzonce") == 1


def test_word_page_starts_with_the_origin_and_keeps_the_review_behind_a_button(client: TestClient):
    from kamplatform import share, wordpage

    con = pdb.connect()
    try:
        c = con.execute(
            """SELECT c.* FROM claims c JOIN audits a ON a.claim_id = c.claim_id AND a.verdict = 'uphold' AND coalesce(a.reverted, 0) = 0
               WHERE c.status = 'corroborated' AND coalesce(c.is_calibration, 0) = 0 LIMIT 1""").fetchone()
        assert c
        h, f = share.word_headline(con, c["lemma"]), wordpage.load_findings(con, c["lemma"])
    finally:
        con.close()
    claim = f["claims"][c["claim_id"]]
    assert claim["reviews"] and claim["status"] == "corroborated"
    claim.update(claim_type="etymology", plain_summary_tr="Kökeni <b>şudur</b>.", plain_summary_en="This is its origin.")
    line = {"line_id": "x:1", "period": "ottoman", "status": "reviewed", "claim_id": None, "display_year": 1640, "composed_from": 1640,
            "composed_to": 1640, "segments": [{"t": "bir "}, {"t": "söz", "m": True}], "work": {"short_title": "Eser"},
            "sense": {"tr": "laf", "en": "word"}}
    entry = {"lines": [line, dict(line, line_id="x:2")], "dictionaries": [], "chart": {},
             "origin": {"tr": claim["plain_summary_tr"], "en": claim["plain_summary_en"], "status": "reviewed", "claim_id": c["claim_id"]}}
    page = wordpage.render(h, entry, "http://testserver", findings=f)
    body = page.split("<body>")[1]
    # First where it comes from, then where it occurs; the dictionary gap is not what the page opens with.
    assert body.index('id="origin"') < body.index('id="history"') and "oldest printed dictionary record" not in body
    assert "Kökeni &lt;b&gt;şudur" in body and "<b>şudur" not in body
    # The reading stands under its line without a label, and the reviewers are in the popup of the button.
    assert '<p class="now"><span lang="tr">laf</span>' in body and "Buradaki anlamı" not in body
    up = sum(r["verdict"] == "uphold" for r in claim["reviews"])
    assert f"{up} denetçi onayladı" in body and 'data-tog="rv-origin"' in body
    popup = body.split('id="rv-origin"')[1]
    assert wordpage._who(claim["reviews"][0]) in popup
    # The same line from a second edition is kept, behind the first ones or after them, never dropped.
    assert body.count("<mark>söz</mark>") == 2
    # References are left out of the short text, not of the whole one.
    assert wordpage._uncited("Uşak küçük demekti (Clauson 1972, s. 15) ve değişti.") == "Uşak küçük demekti ve değişti."
    assert wordpage._split("Söz 14. yüzyılda geçer. İkinci tümce burada durur.", 10)[0] == "Söz 14. yüzyılda geçer. İkinci tümce burada durur."


def test_word_page_lists_upheld_texts_and_keeps_search_hits_apart(client: TestClient):
    from kamplatform import share, wordpage

    con = pdb.connect()
    try:
        c = con.execute(
            """SELECT c.* FROM claims c JOIN audits a ON a.claim_id = c.claim_id AND a.verdict = 'uphold' AND coalesce(a.reverted, 0) = 0
               WHERE c.status = 'corroborated' AND coalesce(c.is_calibration, 0) = 0 LIMIT 1""").fetchone()
        h, f = share.word_headline(con, c["lemma"]), wordpage.load_findings(con, c["lemma"])
    finally:
        con.close()
    claim = f["claims"][c["claim_id"]]
    f["claims"] = {c["claim_id"]: claim}
    claim.update(claim_type="attestation", form="sordı", date_from=1312, date_to=1312, date_layer="composed", work_id="x:eser", source_id="x", record_id="x:eser:9",
                 plain_summary_tr="Eserde geçer.", plain_summary_en="It is in the work.", a={"language": "Mamluk Kipchak"},
                 prov={"quote": "toldi sordï kamug", "work_title": "Bir Eser", "manifest_layers": {"copied": {"from": 1335, "to": 1335}}})
    hit = {"line_id": "x:1", "period": "ottoman", "status": "unreviewed", "display_year": 1200, "composed_from": 1200, "composed_to": 1200,
           "segments": [{"t": "bir "}, {"t": "rastlantı", "m": True}], "work": {"short_title": "Başka Eser"}}
    entry = {"lines": [hit], "dictionaries": [], "chart": {}}

    def parts() -> tuple[str, str]:
        body = wordpage.render(h, entry, "http://testserver", findings=f).split("<body>")[1]
        return tuple(body.split('<div class="pan" id="hits">'))

    # The upheld text the entry did not list stands in the section, its word marked across spellings, with both its dates.
    shown, hits = parts()
    assert "<mark>sordï</mark> kamug" in shown and "1312" in shown and "surviving copy: 1335" in shown and "Khwarezm · Kipchak" in shown
    assert "rastlantı" not in shown and "1 more line found by search" in shown and "<mark>rastlantı</mark>" in hits
    assert 'data-tog="findings"' not in hits                     # and it is not listed a second time
    # Once the finding falls, the text leaves the section, and a line that rested on it goes back to the search hits.
    claim["status"], hit["claim_id"], hit["status"] = "contested", c["claim_id"], "reviewed"
    shown, hits = parts()
    assert "<mark>" not in shown and "No line has been upheld" in shown and "<mark>rastlantı</mark>" in hits
    # A word that is not in the quote is never guessed: the form the agent recorded stands before it.
    assert wordpage._marked("“A horse which", None, "ulaγ") == [{"t": "ulaγ", "m": True}, {"t": ": A horse which"}]


def test_word_page_draws_the_entry_for_a_word_no_agent_has_worked_on(client: TestClient):
    from kamplatform import share, wordpage

    # The entry is gathered once and kept; the page then reads it without waiting.
    entry = client.get("/api/v1/words/evren?entry_only=true").json()["entry"]
    assert entry["lines"] and client.get("/w/evren/ready").json() == {"ready": True}
    page = client.get("/w/evren")
    assert page.status_code == 200 and "data-entry" in page.text and "data-pending" not in page.text
    # The oldest lines are quoted with the word marked, the dictionaries are listed, and a reader can ask for a review.
    assert "<mark>evren</mark>" in page.text and 'id="history"' in page.text and 'id="dict"' in page.text
    assert " data-askrev>" in page.text and 'data-flag="proper_name"' in page.text
    # No agent has worked on it: the page says so, keeps what search found behind a button, quotes none of it
    # in its title or link preview, and stays out of search engines.
    head, body = page.text.split("<body>")
    shown, hits = body.split('<div class="pan" id="hits">')
    assert "No line has been upheld for this word yet." in shown and "<mark>" not in shown and 'data-tog="hits"' in shown
    assert hits.count("<mark>") >= len(entry["lines"]) and "Not reviewed" in hits
    assert "noindex" in head and not re.search(r"[Ee]arliest line found|en erken satır", head)
    assert all(str(ln["display_year"]) not in re.search(r"<title.*?</title>", head)[0] for ln in entry["lines"])

    con = pdb.connect()
    try:
        h = share.word_headline(con, "evren")
    finally:
        con.close()
    # While a very common word is still being gathered the page says so, and draws no half-finished sections.
    waiting = wordpage.render(h, None, "http://testserver", pending=True)
    assert "data-pending" in waiting and "Gathering the lines" in waiting and 'id="history"' not in waiting
    # A word found nowhere offers no review to ask for.
    nothing = wordpage.render(share.word_headline(pdb.connect(), "zzzzqq"), {"lines": [], "dictionaries": [], "chart": {}}, "http://testserver")
    assert " data-askrev>" not in nothing and "No dated line of text" in nothing

    # Long prose is cut around the match; verse is left whole; a dictionary entry stops at its first paragraph.
    long = [{"t": "a " * 200}, {"t": "evren", "m": True}, {"t": " b" * 200}]
    segs, cut_a, cut_b = wordpage._clip_segments(long)
    assert cut_a and cut_b and segs[1]["m"] and len(segs[0]["t"]) <= 110 and len(segs[2]["t"]) <= 130
    verse = [{"t": "bolu birsü "}, {"t": "evren", "m": True}, {"t": " tuçı evrilü\nkodi bolsu düşman başı kavrılu"}]
    assert wordpage._clip_segments(verse) == (verse, False, False)
    assert wordpage._quote({"segments": verse}).count('class="ql"') == 2
    assert wordpage._gloss("evren Büyük yılan\n\nevşâf Ar. Vasıflar", "evren") == ("Büyük yılan", True)
    # Text from the corpus is escaped wherever it is printed.
    assert "<script>" not in wordpage._quote({"segments": [{"t": "<script>x</script>", "m": True}]})


def test_corpus_shape_counts_every_record_once(client: TestClient):
    # The count is a full scan, cached on disk; a second call must not recount.
    shape = client.get("/api/v1/corpus/shape").json()
    assert shape["records"] == sum(b["records"] for b in shape["buckets"]) > 3_000_000
    names = [b["bucket"] for b in shape["buckets"]]
    assert names.index("Old Turkic runic") < names.index("Ottoman") < names.index("dictionaries")
    assert all(b["records"] > 0 and b["works"] > 0 for b in shape["buckets"])
    assert client.get("/api/v1/corpus/shape").json() == shape


def test_cited_works_can_be_downloaded_and_foreign_editions_cannot(client: TestClient):
    """A reader can take away the text behind a quote; foreign-publisher editions stay search-only."""
    record_id = "oa_theses:mukaddime_yozgat:142a/6"
    info = client.get("/api/v1/corpus/downloads", params={"record_id": record_id})
    assert info.status_code == 200, info.text
    d = info.json()
    assert d["work_id"] == "oa_theses:mukaddime_yozgat" and d["downloadable"] is True
    assert d["records"] > 1000 and set(d["formats"]) == {"txt", "jsonl"}
    assert d["original_url"].startswith("http")
    # a pack is only named when it really contains the source
    if d.get("pack"):
        assert d["source_id"] in next(p for p in client.get("/api/v1/packs").json()["packs"] if p["pack_id"] == d["pack"]["pack_id"])["source_ids"]

    txt = client.get("/api/v1/corpus/works/download", params={"record_id": record_id, "format": "txt"})
    assert txt.status_code == 200
    assert txt.headers["content-type"].startswith("text/plain")
    assert txt.headers["content-disposition"] == 'attachment; filename="kam-oa_theses_mukaddime_yozgat.txt"'
    lines = txt.text.splitlines()
    header = [ln for ln in lines if ln.startswith("# ")]
    body = [ln for ln in lines if ln and not ln.startswith("#")]
    assert header and len(body) == d["records"] == int(txt.headers["x-kam-lines"])
    cited = [ln for ln in body if ln.startswith(record_id + "\t")]
    assert len(cited) == 1 and "kuytu" in cited[0].lower().replace("ḳ", "k")

    jsonl = client.get("/api/v1/corpus/works/download", params={"work_id": d["work_id"], "format": "jsonl"})
    assert jsonl.status_code == 200 and jsonl.headers["content-type"].startswith("application/x-ndjson")
    rows = [json.loads(ln) for ln in jsonl.text.splitlines() if ln]
    assert len(rows) == d["records"] and any(r["record_id"] == record_id for r in rows)

    blocked = client.get("/api/v1/corpus/downloads", params={"work_id": "clauson_edpt:edpt"})
    assert blocked.status_code == 200 and blocked.json()["downloadable"] is False and not blocked.json().get("formats")
    assert client.get("/api/v1/corpus/works/download", params={"work_id": "clauson_edpt:edpt"}).status_code == 403

    assert client.get("/api/v1/corpus/downloads", params={"work_id": "no_such:work"}).status_code == 404
    assert client.get("/api/v1/corpus/works/download", params={"work_id": "no_such:work"}).status_code == 404
    assert client.get("/api/v1/corpus/downloads").status_code == 422
    assert client.get("/api/v1/corpus/works/download", params={"record_id": record_id, "format": "pdf"}).status_code == 422


def test_list_view_compression_and_search_engine_files(client: TestClient):
    full = client.get("/api/v1/claims?limit=200&status=all")
    light = client.get("/api/v1/claims?limit=200&status=all&view=list")
    assert full.headers.get("content-encoding") == "gzip"
    assert client.get("/api/v1/claims?view=other").status_code == 422
    a, b = full.json()["claims"], light.json()["claims"]
    assert a and [c["claim_id"] for c in a] == [c["claim_id"] for c in b]
    assert not any("auto_checks" in c["provenance"] or "manifest_layers" in c["provenance"] for c in b)
    assert [c["provenance"].get("quote") for c in a] == [c["provenance"].get("quote") for c in b]

    robots = client.get("/robots.txt").text
    assert "Disallow: /admin" in robots and "Disallow: /api/\n" not in robots and "/sitemap.xml" in robots
    sm = client.get("/sitemap.xml")
    assert sm.status_code == 200 and sm.headers["content-type"].startswith("application/xml")
    locs = [e.text for e in ET.fromstring(sm.content).iter("{http://www.sitemaps.org/schemas/sitemap/0.9}loc")]
    words = [u for u in locs if "/w/" in u]
    assert words and len(locs) == len(set(locs)) and not any(u.endswith("/admin") for u in locs)
    assert 'content="noindex"' not in client.get(words[0].split("testserver", 1)[1]).text

    # the icon file crawlers ask for, and the feed of findings that held up
    icon = client.get("/favicon.ico")
    assert icon.status_code == 200 and icon.headers["content-type"] == "image/png" and icon.content[:8] == b"\x89PNG\r\n\x1a\n"
    feed = client.get("/feed.xml")
    assert feed.status_code == 200 and feed.headers["content-type"].startswith("application/atom+xml")
    atom = "{http://www.w3.org/2005/Atom}"
    root = ET.fromstring(feed.content)
    assert root.tag == atom + "feed" and root.find(atom + "updated").text
    for entry in root.iter(atom + "entry"):
        assert "/w/" in entry.find(atom + "link").get("href") and entry.find(atom + "title").text

    # a pitfall names the work it is about, or says nothing when the corpus has no such work
    for fact in client.get("/api/v1/settled-facts").json()["facts"]:
        assert isinstance(fact["scope_title"], str)

    # the overlay counts are kept until the overlay database is written again
    from kamplatform import config, overlay
    first = overlay.overlay_stats()
    assert overlay.overlay_stats() == first and overlay.overlay_stats() is not first
    key = str(config.overlay_db_path())
    assert key in overlay._STATS_CACHE and overlay._STATS_CACHE[key][0] == overlay._db_state(config.overlay_db_path())


def test_production_frontend_routes_and_assets(client: TestClient):
    """All İlk production frontend pages serve cleanly without proposal-path leaks."""
    for path, marker in [
        ("/", "Kam: the origins and history of Turkish words"),
        ("/how", "How Kam works"),
        ("/how.html", "How Kam works"),
        ("/search", "Search historical Turkish texts · Kam"),
        ("/language-change", "Language change: how Turkish words travelled · Kam"),
        ("/contribute", "Join the review · Kam"),
        ("/admin", "Maintainer console · Kam"),
    ]:
        resp = client.get(path)
        assert resp.status_code == 200, f"{path} failed: {resp.status_code}"
        assert marker in resp.text, f"{path} missing marker {marker!r}"
        assert "/static/kam-data.js" in resp.text, f"{path} missing /static/kam-data.js"
        assert "/static/proposals/" not in resp.text, f"{path} leaked /static/proposals/"

    # the front page asks the visitor's question and has its examples in the HTML, in both languages
    home = client.get("/").text
    assert "Bu sözcük nereden geliyor?" in home and "Where does this word come from?" in home
    assert 'href="/how#corpus"' in home and home.count('<li><a href="/w/') >= 15 and "older than" not in home

    # every page asks for the current script by a versioned address, so an old cached copy is never reused
    for path in ("/", "/how", "/search", "/language-change", "/language-change/old-nasals", "/contribute", "/admin", "/w/karakol"):
        html = client.get(path).text
        assert 'src="/static/kam-data.js?v=' in html and 'src="/static/kam-data.js"' not in html, path

    # the shared stylesheet too; the address a page prints is the file's own, so a browser may keep it
    for path in ("/how", "/search", "/language-change", "/contribute", "/admin", "/claim/no-such-code"):
        html = client.get(path).text
        css = re.search(r'href="(/static/kam\.css\?v=[0-9a-f]+)"', html)
        assert css and 'id="topheader"' in html, path
        assert "immutable" in client.get(css.group(1)).headers["cache-control"], path

    # a browser gets a page for a wrong address, a program the usual JSON
    lost = client.get("/no-such-page", headers={"accept": "text/html"})
    assert lost.status_code == 404 and "There is no such page" in lost.text and "Böyle bir sayfa yok" in lost.text and "noindex" in lost.text
    assert client.get("/u/nobody-here", headers={"accept": "text/html"}).text.startswith("<!DOCTYPE html>")
    assert client.get("/no-such-page").json() == {"detail": "Not Found"}
    assert client.get("/api/v1/no-such-thing", headers={"accept": "text/html"}).headers["content-type"] == "application/json"
    assert "<script>x" not in share.render_problem(400, "<script>x") and "&lt;script&gt;x" in share.render_problem(400, "<script>x")

    # parts of the review page that other pages link to are folded, and open by their address
    html = client.get("/contribute").text
    for part in ("connect", "join", "propose-source", "facts"):
        assert f'<details class="part" id="{part}">' in html, part
    assert 'id="workbench"' in html and "function reveal(" in html

    js = client.get("/static/kam-data.js")
    assert js.status_code == 200 and js.headers["cache-control"] == "no-cache"
    assert client.get("/static/kam-data.js", headers={"If-None-Match": js.headers["etag"]}).status_code == 304
    assert "mountHeader" in js.text and "/static/proposals/" not in js.text


def test_list_captions_are_the_opening_of_a_plain_summary():
    from kamplatform import share
    assert share.opening("Ada, dört yanı suyla çevrili karadır. 20. yüzyılda yapı kümesinin de adı oldu. Üçüncü cümle.") == "Ada, dört yanı suyla çevrili karadır. 20. yüzyılda yapı kümesinin de adı oldu."
    assert share.opening("“bey” anlam değişimi: Eski Türkçedeki ‘soylu bey’ (Kül Tigin D 7).") == ""
    assert share.opening("Kısa bir cümledir. " + "Uzun " * 80 + "cümle.") == "Kısa bir cümledir."
    assert share.opening(None) == ""
