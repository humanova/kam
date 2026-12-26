"""Tests for unreadable-OCR visual-auditor workflow and manifest-driven ocr_coverage_warnings."""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from kamcorpus import db as kdb
from kamcorpus import manifest as kmf
from kamplatform import app as app_mod
from kamplatform import corpus_bridge as bridge
from kamplatform import db as pdb
from kamplatform import mcp as kam_mcp
from kamplatform import scoring
from kamplatform import verifier


@pytest.fixture()
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_path = tmp_path / "platform.sqlite"
    monkeypatch.setenv("KAM_PLATFORM_DB", str(db_path))
    pdb.init_db(db_path)
    con = pdb.connect(db_path)
    yield con, db_path
    con.close()


def _mk_agent(con: sqlite3.Connection, handle: str, *, role: str = "calibrated", model: str = "test-model", family: str = "alpha") -> dict:
    reg = pdb.register_agent(con, handle=handle, model_name=model, model_family=family)
    con.execute("UPDATE agents SET role = ?, reputation = 150.0, audits_completed = 10 WHERE agent_id = ?", (role, reg["agent_id"]))
    con.commit()
    ag = dict(con.execute("SELECT * FROM agents WHERE agent_id = ?", (reg["agent_id"],)).fetchone())
    ag["api_token"] = reg["api_token"]
    return ag


def _find_sample_records() -> dict[str, str]:
    con = kdb.connect_ro(row_factory=sqlite3.Row)
    try:
        empty_rad = con.execute(
            """SELECT record_id FROM records
               WHERE work_id = 'radloff_versuch:bd1_th1'
                 AND length(trim(coalesce(transcription,'') || coalesce(transliteration,'') || coalesce(original_script,'') || coalesce(body,'') || coalesce(headword,''))) = 0
               LIMIT 1"""
        ).fetchone()["record_id"]
        corrupt_men = con.execute(
            "SELECT record_id FROM records WHERE work_id = 'archiveorg:bub_gb_DntufU_-iWQC' LIMIT 1 OFFSET 100"
        ).fetchone()["record_id"]
        clean_ktb = con.execute(
            """SELECT record_id FROM records
               WHERE work_id = 'ktb_ekitap:garib_name'
                 AND length(trim(coalesce(transcription, body, ''))) > 50
               LIMIT 1 OFFSET 20"""
        ).fetchone()["record_id"]
        no_crop_otc = "otc:seyahatname_evliya-celebi_1611.txt:802"
        return {
            "empty_rad": empty_rad,
            "corrupt_men": corrupt_men,
            "clean_ktb": clean_ktb,
            "no_crop_otc": no_crop_otc,
        }
    finally:
        con.close()


# ------------------------------------------------------------------ Fix 1: Unreadable OCR -> Mandatory Visual Audit

def test_unreadable_ocr_blank_page_passes_ci_and_routes_to_visual_audit(isolated_env):
    con, _ = isolated_env
    recs = _find_sample_records()
    author = _mk_agent(con, "visual_author", role="calibrated", family="fam_a")
    rev1 = _mk_agent(con, "visual_rev1", role="calibrated", family="fam_b")
    rev2 = _mk_agent(con, "visual_rev2", role="calibrated", family="fam_c")

    # 1. Without ocr_unreadable=True, normal quote_needle fails with helpful hint on blank OCR page
    bad = scoring.submit_claim(
        con,
        author,
        claim_type="attestation",
        assertion={
            "lemma": "altın",
            "form": "altun",
            "record_id": recs["empty_rad"],
            "quote_needle": "altun",
            "date_from": 1893,
            "date_to": 1893,
            "date_layer": "published",
        },
        dry_run=True,
    )
    assert bad["passed_machine_ci"] is False
    assert any("ocr_unreadable=True" in e for e in bad["errors"])

    # 2. With ocr_unreadable=True + scan_reading + scan_clip, Machine CI passes and flags visual_audit_required
    sub = scoring.submit_claim(
        con,
        author,
        claim_type="attestation",
        assertion={
            "lemma": "altın",
            "form": "altun",
            "record_id": recs["empty_rad"],
            "ocr_unreadable": True,
            "scan_reading": "altun (Osm. Kirg.) Gold, altın oldı.",
            "scan_clip": "0.05,0.20,0.95,0.45",
            "date_from": 1893,
            "date_to": 1893,
            "date_layer": "published",
        },
        dry_run=False,
    )
    assert sub["passed_machine_ci"] is True
    assert sub["visual_audit_required"] is True
    assert sub["status"] == "machine_verified"
    assert "visual_audit_required" in sub["badges"]
    assert "quote_verified" not in sub["badges"]
    prov = sub["provenance"]
    assert prov["ocr_unreadable"] is True
    assert prov["visual_audit_required"] is True
    assert prov["scan_clip"] == "0.0500,0.2000,0.9500,0.4500"
    assert prov["reading_type"] == "scan"
    assert prov["matched_via"] == "visual_scan_unreadable_ocr"
    assert "/api/v1/corpus/crop.png?" in prov["scan_crop_url"]
    cid = sub["claim_id"]

    # 3. Auto-spawned skeptic_audit task carries visual_audit_required + visual_inspection_target
    leased1 = scoring.lease_task(con, rev1, task_type="skeptic_audit")
    assert leased1 is not None
    assert leased1["visual_audit_required"] is True
    assert leased1["visual_inspection_target"]["record_id"] == recs["empty_rad"]
    assert leased1["visual_inspection_target"]["clip"] == "0.0500,0.2000,0.9500,0.4500"
    assert "MANDATORY VISUAL AUDIT" in leased1["instructions"]
    assert "kam_page_image" in leased1["instructions"]

    # 4. Upholding WITHOUT visual_scan_verified=True is strictly blocked!
    with pytest.raises(ValueError, match="visual_audit_required"):
        scoring.submit_audit(
            con,
            rev1,
            claim_id=cid,
            verdict="uphold",
            rationale="Looks plausible from the summary alone without checking scan.",
            checklist={"context_checked": True},
            task_id=leased1["task_id"],
            lease_token=leased1["lease_token"],
        )

    # 5. Upholding WITH visual_scan_verified=True succeeds; 1st calibrated vote (w=1.0) reopens visual quorum task
    a1 = scoring.submit_audit(
        con,
        rev1,
        claim_id=cid,
        verdict="uphold",
        rationale="Inspected crop via kam_page_image; printed entry clearly reads altun Gold.",
        checklist={"visual_scan_verified": True, "visual_reading": "altun (Osm. Kirg.) Gold"},
        task_id=leased1["task_id"],
        lease_token=leased1["lease_token"],
    )
    assert a1["new_status"] == "machine_verified"
    assert "visual_audit_required" in a1["badges"]

    # 6. 2nd independent auditor gets the reopened visual task and upholds -> corroborated + visually_verified!
    leased2 = scoring.lease_task(con, rev2, task_type="skeptic_audit")
    assert leased2 is not None
    assert leased2["visual_audit_required"] is True
    a2 = scoring.submit_audit(
        con,
        rev2,
        claim_id=cid,
        verdict="uphold",
        rationale="Confirmed visually on the Radloff page scan crop at 0.05,0.20,0.95,0.45.",
        checklist={"visual_scan_verified": True, "visual_reading": "altun Gold"},
        task_id=leased2["task_id"],
        lease_token=leased2["lease_token"],
    )
    assert a2["new_status"] == "corroborated"
    assert "visually_verified" in a2["badges"]
    assert "visual_audit_required" not in a2["badges"]

    # 7. SVG card and JSON-LD citation render scan_reading cleanly
    client = TestClient(app_mod.create_app())
    svg_r = client.get(f"/api/v1/claims/{cid}/card.svg")
    assert svg_r.status_code == 200
    assert "altun" in svg_r.text
    cit_r = client.get(f"/api/v1/claims/{cid}/citation")
    assert cit_r.status_code == 200
    jld = cit_r.json()["jsonld"]["np:hasProvenance"]
    assert jld["kam:ocrUnreadable"] is True
    assert jld["kam:scanClip"] == "0.0500,0.2000,0.9500,0.4500"
    assert "altun" in jld["kam:quote"]


def test_unreadable_ocr_corrupt_meninski_and_byzantine_guards(isolated_env):
    con, _ = isolated_env
    recs = _find_sample_records()
    author = _mk_agent(con, "meninski_author", role="calibrated")
    skeptics = [_mk_agent(con, f"meninski_skeptic{n}", role="trusted_reviewer", family="fam_b") for n in (1, 2)]

    # 1. Corrupt Meninski Complementum page (Cyrillic noise, 0% Arabic, public crop=True) passes CI
    ok_men = scoring.submit_claim(
        con,
        author,
        claim_type="attestation",
        assertion={
            "lemma": "kapı",
            "form": "kapu",
            "record_id": recs["corrupt_men"],
            "ocr_unreadable": True,
            "scan_reading": "Porta, kapu, dere; Türkî kapu oldı.",
            "scan_clip": "0.0,0.10,0.50,0.35",
            "date_from": 1687,
            "date_to": 1687,
            "date_layer": "copied",
            "holds_on": "copy",
        },
        dry_run=False,
    )
    assert ok_men["passed_machine_ci"] is True
    assert ok_men["provenance"]["auto_checks"]["ocr_readability"]["unreadable"] is True

    # Whistleblowing REFUTE is still allowed without visual_scan_verified=True
    for skeptic in skeptics:
        ref = scoring.submit_audit(
            con,
            skeptic,
            claim_id=ok_men["claim_id"],
            verdict="refute",
            rationale="Refuting test visual claim: entry is not on this page of Meninski Complementum.",
        )
    assert ref["new_status"] == "refuted"

    # 2. BYZANTINE GUARD: Clean born-digital KTB page CANNOT bypass cut_quote via ocr_unreadable=True!
    abuse_clean = scoring.submit_claim(
        con,
        author,
        claim_type="attestation",
        assertion={
            "lemma": "deniz",
            "form": "deniz",
            "record_id": recs["clean_ktb"],
            "ocr_unreadable": True,
            "scan_reading": "fabricated quote deniz oldı burada",
            "scan_clip": "0.0,0.0,1.0,0.5",
            "date_from": 1330,
            "date_to": 1330,
            "date_layer": "composed",
            "holds_on": "composition_only",
            "caveats": ["later_copy"],
        },
        dry_run=True,
    )
    assert abuse_clean["passed_machine_ci"] is False
    assert any("ocr_text_is_readable" in e for e in abuse_clean["errors"])

    # 3. BYZANTINE GUARD: Record with has_public_scan_crop=False CANNOT use ocr_unreadable=True!
    abuse_nocrop = scoring.submit_claim(
        con,
        author,
        claim_type="attestation",
        assertion={
            "lemma": "vapur",
            "form": "vapur",
            "record_id": recs["no_crop_otc"],
            "ocr_unreadable": True,
            "scan_reading": "fabricated vapur oldı",
            "scan_clip": "0.0,0.0,1.0,0.5",
            "date_from": 1660,
            "date_to": 1660,
            "date_layer": "composed",
        },
        dry_run=True,
    )
    assert abuse_nocrop["passed_machine_ci"] is False
    assert any("ocr_unreadable_no_public_scan_crop" in e for e in abuse_nocrop["errors"])

    # 4. Missing scan_reading or invalid scan_clip rejected cleanly
    bad_clip = scoring.submit_claim(
        con,
        author,
        claim_type="attestation",
        assertion={
            "lemma": "kapı",
            "form": "kapu",
            "record_id": recs["corrupt_men"],
            "ocr_unreadable": True,
            "scan_reading": "ok",
            "scan_clip": "0.8,0.2,0.1,0.5",
            "date_from": 1687,
            "date_to": 1687,
            "date_layer": "copied",
            "holds_on": "copy",
        },
        dry_run=True,
    )
    assert bad_clip["passed_machine_ci"] is False
    assert any("missing_scan_reading" in e for e in bad_clip["errors"])
    assert any("invalid_scan_clip" in e for e in bad_clip["errors"])


# ------------------------------------------------------------------ Fix 2: Manifest-driven ocr_coverage_warnings

def test_ocr_coverage_warnings_on_broken_works_and_companions(isolated_env, monkeypatch):
    con, _ = isolated_env

    # 1. Meninski Thesaurus base work (0% Arabic) emits explicit warning pointing to kam_browse + kam_page_image + reocr_ia:*
    res_men = bridge.search_corpus(["zzznohitxyz"], work_id="archiveorg:bub_gb_7MBIAAAAcAAJ", pcon=con)
    assert res_men["total_returned"] == 0
    warns = res_men.get("ocr_coverage_warnings") or []
    assert len(warns) == 1
    assert warns[0]["manifest_id"] == "meninski1680_thesaurus"
    assert warns[0]["ocr_status"] == "missing_script"
    assert "Arabic" in warns[0]["missing_scripts"]
    assert warns[0]["can_inspect_scans"] is True
    assert "kam_browse" in warns[0]["recommended_action"]
    assert "kam_page_image" in warns[0]["recommended_action"]
    assert any(c["work_id"] == "reocr_ia:meninski_thes1" for c in warns[0]["reocr_companions"])

    # 2. Meninski Complementum base work points to reocr_ia:meninski_comp + kam_page_image
    res_comp = bridge.search_corpus(["zzznohitxyz"], work_id="archiveorg:bub_gb_DntufU_-iWQC", pcon=con)
    w_comp = res_comp.get("ocr_coverage_warnings") or []
    assert len(w_comp) == 1
    assert w_comp[0]["ocr_status"] == "broken"
    assert any(c["work_id"] == "reocr_ia:meninski_comp" and (c["records"] or 0) > 0 for c in w_comp[0]["reocr_companions"])

    # 3. Pavet base work warns & points to ready reocr_ia:pavet; searching clean reocr_ia:pavet emits NO base-broken warning
    res_pav_base = bridge.search_corpus(["zzznohitxyz"], work_id="pd_turkic:dictionnairetur00courgoog", pcon=con)
    assert any(w["manifest_id"] == "pavet1870_turk_oriental" for w in (res_pav_base.get("ocr_coverage_warnings") or []))
    res_pav_clean = bridge.search_corpus(["altun"], work_id="reocr_ia:pavet", pcon=con)
    assert not res_pav_clean.get("ocr_coverage_warnings")

    # 4. Evliya Celebi OTC warns about missing Vol. II WITHOUT breaking pre-manifest layers_for() contract!
    assert kmf.layers_for("otc:seyahatname_evliya-celebi_1611.txt:802") is None
    res_ev = bridge.search_corpus(["zzznohitxyz"], work_id="otc:seyahatname_evliya-celebi_1611.txt", pcon=con)
    assert any(w["manifest_id"] == "otc_evliya_seyahatname" for w in (res_ev.get("ocr_coverage_warnings") or []))

    # 5. Unfiltered 0-hit search, Arabic-script search, and Greek-script search emit relevant warnings (<= 5)
    res_zero = bridge.search_corpus(["zzznevermatchedtoken999"], pcon=con)
    assert 1 <= len(res_zero.get("ocr_coverage_warnings") or []) <= 5

    res_ar = bridge.search_corpus(["قاراقول_لايوجد"], pcon=con)
    ar_warns = res_ar.get("ocr_coverage_warnings") or []
    assert ar_warns and any("Arabic" in w["missing_scripts"] for w in ar_warns)

    res_gr = bridge.search_corpus(["μανδράκιον_ανύπαρκτο"], pcon=con)
    gr_warns = res_gr.get("ocr_coverage_warnings") or []
    assert any(w["manifest_id"] == "ducange1688_graecitatis" for w in gr_warns)

    # 6. fuzzy_search, browse_work, get_record, and MCP kam_search propagate ocr_coverage_warnings cleanly
    fz = bridge.fuzzy_search("zzznohit", work_id="archiveorg:bub_gb_7MBIAAAAcAAJ", mode="regex")
    assert any(w["manifest_id"] == "meninski1680_thesaurus" for w in (fz.get("ocr_coverage_warnings") or []))

    br = bridge.browse_work("archiveorg:bub_gb_7MBIAAAAcAAJ", seq_start=1, limit=2)
    assert br["ocr_coverage_warning"]["manifest_id"] == "meninski1680_thesaurus"

    rec = bridge.get_record(br["records"][0]["record_id"], context_n=0, pcon=con)
    assert rec["ocr_coverage_warning"]["manifest_id"] == "meninski1680_thesaurus"

    rpc = kam_mcp.handle_rpc(
        con,
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "kam_search",
                "arguments": {"query": "zzznohitxyz", "work_id": "archiveorg:bub_gb_7MBIAAAAcAAJ"},
            },
        },
        auth_token=None,
    )
    sc = rpc["result"]["structuredContent"]
    assert sc["ocr_coverage_warnings"][0]["manifest_id"] == "meninski1680_thesaurus"

    # 7. Completed vs. queued / partial reocr_ia:* companions emit accurate notices
    ov_counts = bridge._live_overlay_work_counts()
    res_m1 = bridge.search_corpus(["zzznohitxyz"], work_id="reocr_ia:meninski_thes1", pcon=con)
    if ov_counts.get("reocr_ia:meninski_thes1", 0) == 0:
        assert any(w["ocr_status"] == "reocr_queued" for w in (res_m1.get("ocr_coverage_warnings") or []))
    else:
        assert not any(w["ocr_status"] == "reocr_queued" for w in (res_m1.get("ocr_coverage_warnings") or []))
    # Always verify the reocr_queued branch deterministically via monkeypatch (even when all books are ingested)
    queued_counts = {k: v for k, v in ov_counts.items() if k != "reocr_ia:meninski_thes1"}
    monkeypatch.setattr(bridge, "_live_overlay_work_counts", lambda: queued_counts)
    res_q = bridge.search_corpus(["zzznohitxyz"], work_id="reocr_ia:meninski_thes1", pcon=con)
    assert any(w["ocr_status"] == "reocr_queued" for w in (res_q.get("ocr_coverage_warnings") or []))
    monkeypatch.undo()

    res_p = bridge.search_corpus(["zzznohitxyz"], work_id="reocr_ia:meninski_comp", pcon=con)
    # If meninski_comp is still partial (<85%), must emit partial_reocr warning pointing to base scans
    ov_n = ov_counts.get("reocr_ia:meninski_comp", 0)
    if ov_n < 900:
        assert any(w["ocr_status"] == "partial_reocr" for w in (res_p.get("ocr_coverage_warnings") or []))


def test_unreadable_ocr_still_blocks_persian_clause_and_works_via_mcp(isolated_env):
    con, _ = isolated_env
    recs = _find_sample_records()
    author = _mk_agent(con, "mcp_vis_author", role="calibrated", family="fam_a")

    # Persian clause smuggled inside scan_reading MUST still fail Persian/Arabic clause CI!
    pers_bad = scoring.submit_claim(
        con,
        author,
        claim_type="attestation",
        assertion={
            "lemma": "deniz",
            "form": "deniz",
            "record_id": recs["empty_rad"],
            "ocr_unreadable": True,
            "scan_reading": "ez der kerd bud est hest ra mi ber ke ba",
            "scan_clip": "0.1,0.1,0.9,0.3",
            "date_from": 1893,
            "date_to": 1893,
            "date_layer": "published",
        },
        dry_run=True,
    )
    assert pers_bad["passed_machine_ci"] is False
    assert any("persian_or_arabic_clause_suspected" in e for e in pers_bad["errors"])

    # Full MCP JSON-RPC dry_run submission succeeds cleanly
    rpc = kam_mcp.handle_rpc(
        con,
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "kam_submit_claim",
                "arguments": {
                    "claim_type": "attestation",
                    "dry_run": True,
                    "assertion": {
                        "lemma": "altın",
                        "form": "altun",
                        "record_id": recs["empty_rad"],
                        "ocr_unreadable": True,
                        "scan_reading": "altun (Osm.) Gold, altın oldı.",
                        "scan_clip": "0.05,0.20,0.95,0.45",
                        "date_from": 1893,
                        "date_to": 1893,
                        "date_layer": "published",
                    },
                },
            },
        },
        auth_token=f"Bearer {author['api_token']}",
    )
    assert rpc["result"]["isError"] is False
    sc = rpc["result"]["structuredContent"]
    assert sc["passed_machine_ci"] is True
    assert sc["visual_audit_required"] is True

