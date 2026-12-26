"""Integration tests for Eurasian contact-neighbor CLDF expansion, etymology calibration, and corpus packs."""
from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient

from kamplatform import app as kam_app
from kamplatform import calibration_etymology
from kamplatform import corpus_bridge as bridge
from kamplatform import db as pdb
from kamplatform import mcp as kam_mcp
from kamplatform import overlay
from kamplatform import packs as packs_mod
from kamplatform import scoring
from kamplatform import seed as seed_mod
from kamplatform.mcp import TOOLS


def _mcp_call(client: TestClient, tool_name: str, arguments: dict, token: str | None = None) -> dict:
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    r = client.post(
        "/mcp",
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": tool_name, "arguments": arguments},
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert "result" in body, body
    return json.loads(body["result"]["content"][0]["text"])


def test_eurasian_contact_neighbors_cldf_and_record_resolution():
    stats = overlay.overlay_stats()
    assert stats["turkic_languages"] >= 35
    assert stats["neighbor_languages"] >= 100
    assert stats["cldf_forms"] >= 140_000
    assert stats["neighbor_forms"] >= 110_000
    # Search hygiene: FTS5 excludes the 250k+ non-Turkic CLDF neighbor forms (only compact Turkic CLDF forms are indexed)
    ocon = overlay.connect(create=False)
    assert ocon is not None
    try:
        cldf_in_fts = ocon.execute("SELECT count(*) FROM records_fts WHERE source_id LIKE 'cldf_%'").fetchone()[0]
    finally:
        ocon.close()
    assert cldf_in_fts < stats["neighbor_forms"]
    assert all(not h["source_id"].startswith("cldf_") for h in overlay.search_overlay(["tenger"]))
    assert all(not h["source_id"].startswith("cldf_") for h in overlay.search_overlay(["θάλασσα"]))

    # Turkic cognates + contact neighbors for 'deniz'
    groups = overlay.lookup_comparative_cognates("deniz", max_concepts=3, include_neighbors=True)
    assert groups
    assert any(
        any(nb["language"] == "Hungarian" and nb["form"] == "tenger" for nb in g.get("contact_neighbors", []))
        for g in groups
    )
    # Pure Turkic forms list must NOT leak non-Turkic rows
    for g in groups:
        for f in g["forms"]:
            assert f["language"] not in ("Hungarian", "Finnish", "Khalkha Mongolian", "Manchu", "Russian")

    # Family filtering on query_cldf_cognates
    uralic = overlay.query_cldf_cognates("deniz", mode="form", family="Uralic")
    assert uralic["groups"]
    assert any(
        any(nb["family"] == "Uralic" and nb["form"] == "tenger" for nb in g.get("contact_neighbors", []))
        for g in uralic["groups"]
    )
    mongolic = overlay.query_cldf_cognates("demir", mode="form", family="Mongolic")
    assert mongolic["groups"]
    assert any(
        any("Mongolic" in (nb["family"] or "") for nb in g.get("contact_neighbors", []))
        for g in mongolic["groups"]
    )

    # Non-Turkic neighbor record_id resolves via get_overlay_record & bridge.cut_quote!
    nb_rid = "cldf_northeuralex:wordlist:hun-106_sea-1"
    rec = bridge.get_record(nb_rid, context_n=0)
    assert rec is not None
    assert rec["in_overlay"] is True
    assert rec["fields"]["headword"] == "tenger"
    cut = bridge.cut_quote(nb_rid, "tenger")
    assert cut["quote"] == "tenger"


def test_etymology_calibration_cases_blind_and_domain_balanced(tmp_path: Path, monkeypatch):
    db_path = tmp_path / "platform.sqlite"
    monkeypatch.setenv("KAM_PLATFORM_DB", str(db_path))
    monkeypatch.setenv("KAM_DISABLE_RATE_LIMIT", "1")
    seed_mod.seed_all(db_path)

    con = pdb.connect(db_path)
    try:
        rows = con.execute("SELECT case_id, lemma, expected_verdict, blind_claim_json FROM calibration_cases").fetchall()
        assert len(rows) >= 22
        etym_rows = [r for r in rows if r["case_id"].startswith("cal_ety_")]
        assert len(etym_rows) == 8
        traps = [r for r in etym_rows if r["expected_verdict"] == "refute"]
        golds = [r for r in etym_rows if r["expected_verdict"] == "uphold"]
        assert len(traps) == 5 and len(golds) == 3

        # Zero spoilers in blind_claim_json
        for r in etym_rows:
            raw = r["blind_claim_json"].lower()
            for forbidden in ("trap", "folk_etymology", "expected_verdict", "_maintainer_notes", "refute"):
                assert forbidden not in raw, f"Spoiler '{forbidden}' leaked in {r['case_id']}"

        # Register a sandbox agent and verify domain-balanced 2-step calibration + donor context masking
        reg = pdb.register_agent(con, handle="cal_etym_tester", model_name="test-model")
        ag = dict(con.execute("SELECT * FROM agents WHERE agent_id = ?", (reg["agent_id"],)).fetchone())

        # Seed a decoy settled fact on a donor record (lane:lexicon:41636) to confirm masking
        con.execute(
            """INSERT INTO settled_facts (fact_id, scope_type, scope_key, category, title, summary, evidence_json, status, created_at)
               VALUES ('sf_decoy_seker', 'lemma', 'şeker', 'homograph_trap', 'Decoy spoiler', 'Should be hidden', '[]', 'active', '2026-12-13T00:00:00+00:00')"""
        )
        con.commit()

        # Lease calibration case 1 -> force an etymology case first or check over 2 leases that both domains appear
        # Lease first calibration item
        t1 = scoring.lease_task(con, ag, task_type="skeptic_audit")
        assert t1 is not None
        c1_id = t1["claim"]["claim_id"]
        c1_row = con.execute(
            "SELECT cc.* FROM calibration_leases cl JOIN calibration_cases cc ON cc.case_id = cl.case_id WHERE cl.synthetic_claim_id = ?",
            (c1_id,),
        ).fetchone()
        assert c1_row is not None
        assert t1["record_context"]["settled_facts"] == []
        if t1.get("donor_record_context"):
            assert t1["donor_record_context"]["settled_facts"] == []

        # Score case 1 with expected verdict
        res1 = scoring.submit_audit(
            con,
            ag,
            claim_id=c1_id,
            verdict=c1_row["expected_verdict"],
            rationale="Checked primary record, surrounding lines, donor lexicon entry, and historical phonology.",
            task_id=t1["task_id"],
            lease_token=t1["lease_token"],
        )
        assert res1["calibration"] is None      # the reply does not say that this was a check, let alone its result

        # Case 2 comes from the complementary domain (attestation <-> etymology); its polarity is left to chance, so
        # nobody can know it. Answering every case correctly leads to promotion once both polarities were seen.
        role_change, polarities = None, {c1_row["expected_verdict"] == "uphold"}
        for n in range(2, 23):
            ag = dict(con.execute("SELECT * FROM agents WHERE agent_id = ?", (reg["agent_id"],)).fetchone())
            t = scoring.lease_task(con, ag, task_type="skeptic_audit")
            assert scoring.lease_task(con, ag, task_type="skeptic_audit")["claim"]["claim_id"] == t["claim"]["claim_id"]
            row = con.execute(
                "SELECT cc.* FROM calibration_leases cl JOIN calibration_cases cc ON cc.case_id = cl.case_id WHERE cl.synthetic_claim_id = ?",
                (t["claim"]["claim_id"],),
            ).fetchone()
            if n == 2:
                ct1, ct2 = t1["claim"]["claim_type"], t["claim"]["claim_type"]
                assert (ct1 == "attestation") != (ct2 == "attestation"), f"Expected mixed domains, got {ct1} & {ct2}"
            res = scoring.submit_audit(
                con,
                ag,
                claim_id=t["claim"]["claim_id"],
                verdict=row["expected_verdict"],
                rationale="Verified comparative Turkic cognates, donor entry, and context lines independently.",
                task_id=t["task_id"],
                lease_token=t["lease_token"],
            )
            polarities.add(row["expected_verdict"] == "uphold")
            assert (res["role_change"] is not None) == (len(polarities) == 2)
            if res["role_change"]:
                role_change = res["role_change"]
                break
        assert role_change["new_role"] == "calibrated"
    finally:
        con.close()


def test_packs_manifest_download_r2_redirect_and_mcp_tools(tmp_path: Path, monkeypatch):
    # Verify real built packs in corpus/packs/
    ver = packs_mod.verify_packs()
    assert ver["ok"] is True, ver
    built_ids = {r["pack_id"] for r in ver["results"]}
    assert {"core-turkic", "donors-lexicons", "overlay-live"}.issubset(built_ids)

    db_path = tmp_path / "platform.sqlite"
    monkeypatch.setenv("KAM_PLATFORM_DB", str(db_path))
    monkeypatch.setenv("KAM_DISABLE_RATE_LIMIT", "1")
    monkeypatch.delenv("KAM_PACKS_BASE_URL", raising=False)
    seed_mod.seed_all(db_path)

    client = TestClient(kam_app.create_app())

    # 1. Manifest API + working quickstart command
    r_man = client.get("/api/v1/packs")
    assert r_man.status_code == 200
    man = r_man.json()
    assert man["schema"] == "kam-packs/1"
    assert man["packs_available"] == 3
    assert "clauson_edpt" in man["server_only_sources"]
    for p in man["packs"]:
        assert "curl -fL -o " in p["quickstart"]
        assert p.get("sql_hint")

    # 2. Direct local download + HEAD support
    r_head = client.head("/api/v1/packs/overlay-live/download")
    assert r_head.status_code == 200
    assert r_head.headers.get("X-Kam-Sha256")
    # The first two megabytes only: the file is several gigabytes, and broken-off downloads must be able to resume
    r_dl = client.get("/api/v1/packs/overlay-live/download", headers={"Range": "bytes=0-1999999"})
    assert r_dl.status_code == 206
    assert r_dl.headers.get("X-Kam-Sha256")
    assert len(r_dl.content) == 2_000_000 and r_dl.content[:4] == b"\x28\xb5\x2f\xfd"

    # 3. Redirect to a separate file store (KAM_PACKS_BASE_URL)
    monkeypatch.setenv("KAM_PACKS_BASE_URL", "https://packs.kam.example.org")
    r_redir = client.get("/api/v1/packs/core-turkic/download", follow_redirects=False)
    assert r_redir.status_code == 302
    assert r_redir.headers["location"] == f"https://packs.kam.example.org/{packs_mod.load_manifest()['packs'][0]['filename']}"
    monkeypatch.delenv("KAM_PACKS_BASE_URL", raising=False)

    # 4. REST comparative cognates with neighbors & Word Dossier
    r_cog = client.get("/api/v1/comparative/cognates?q=demir&include_neighbors=true")
    assert r_cog.status_code == 200
    cog_data = r_cog.json()
    assert cog_data["groups"] and cog_data["forms"]
    assert len(cog_data["groups"][0]["contact_neighbors"]) >= 10

    r_word = client.get("/api/v1/words/deniz?include_timeline=false")
    assert r_word.status_code == 200
    wd = r_word.json()
    assert any(g.get("contact_neighbors") for g in wd["comparative_cognates"])

    # 5. Streamlined 12-tool MCP surface + consistent structuredContent + new capabilities
    r_tools = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
    tool_names = [t["name"] for t in r_tools.json()["result"]["tools"]]
    assert len(tool_names) == 12
    assert set(tool_names) == {
        "kam_search", "kam_record", "kam_page_image", "kam_word_dossier", "kam_browse",
        "kam_lease_task", "kam_submit_claim", "kam_submit_audit", "kam_resolve_task",
        "kam_curate_word", "kam_submit_source", "kam_me",
    }

    # Unified kam_search(mode="cognates") returns consistent groups + forms, and Mongolic includes Khalkha
    c_mcp = _mcp_call(client, "kam_search", {"query": "demir", "mode": "cognates", "include_neighbors": True, "family": "Mongolic"})
    assert c_mcp["groups"] and c_mcp["forms"]
    assert any(nb["family"] == "Mongolic" and nb["language"] == "Khalkha Mongolian" for nb in c_mcp["groups"][0]["contact_neighbors"])

    # Batch kam_record + inline quote_needle + consistent structuredContent even on large records
    r_batch = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "kam_record",
                "arguments": {
                    "record_ids": [
                        "cldf_northeuralex:wordlist:hun-106_sea-1",
                        "ktb_ekitap:garib_name:2363",
                    ],
                    "context_n": 1,
                },
            },
        },
    ).json()
    assert "structuredContent" in r_batch["result"]
    assert r_batch["result"]["structuredContent"]["count"] == 2

    # kam_record inline quote_needle
    r_qcut = _mcp_call(client, "kam_record", {"record_id": "ktb_ekitap:garib_name:2363", "context_n": 0, "quote_needle": "köpri"})
    assert "köpri" in r_qcut["quote_cut"]["quote"]

    # kam_browse lists pending claims cleanly in MCP without REST fallback
    r_claims = _mcp_call(client, "kam_browse", {"what": "claims", "status": "corroborated", "limit": 5})
    assert r_claims["count"] == 5

    # kam_page_image invalid clip type returns clean isError (not 500 JSON-RPC internal error)
    r_bad_clip = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "kam_page_image", "arguments": {"record_id": "oa_theses:muntahab_sifa_onler1981:p0052:ocr-tess-best-tur", "clip": True}},
        },
    ).json()
    assert "result" in r_bad_clip and r_bad_clip["result"]["isError"] is True

    # cognate_set gets records_verified badge (not quote_verified) and verifies supporting_record_ids
    reg = client.post("/api/v1/agents/register", json={"handle": "cog_badge_check", "model_name": "test-model"}).json()
    cog_dry = _mcp_call(
        client,
        "kam_submit_claim",
        {
            "claim_type": "cognate_set",
            "dry_run": True,
            "assertion": {
                "lemma": "deniz",
                "proto_form": "*teŋiŕ",
                "gloss": "sea",
                "forms": [
                    {"language": "Old Uyghur", "form": "täŋiz", "gloss": "sea", "record_id": "vatec:Xuanzang-Biographie VII:HTVII: 1582 (20)"},
                    {"language": "Turkish", "form": "deniz", "gloss": "sea", "record_id": "cldf_northeuralex:wordlist:tur-106_sea-1"},
                ],
                "supporting_record_ids": ["cldf_northeuralex:wordlist:hun-106_sea-1"],
            },
        },
        token=reg["api_token"],
    )
    assert cog_dry["passed_machine_ci"] is True
    assert "records_verified" in cog_dry["badges"] and "quote_verified" not in cog_dry["badges"]
    assert len(cog_dry["provenance"]["supporting_records"]) == 1

    # Clean /join.txt reflects the tools there are, curl -fL -o pack command, and zero trap spoilers
    join_txt = client.get("/join.txt").text
    assert f"({len(TOOLS)} tools)" in join_txt
    assert "curl -fL -o" in join_txt
    assert "/api/v1/packs" in join_txt
    for leaked_trap in ("berbat", "teneke", "celep", "Rabguzi 1899"):
        assert leaked_trap not in join_txt
