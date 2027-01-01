"""Automated copyright & rights-tier leak test suite across HTTP, MCP, crops, and packs."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from kamcorpus import db as kdb
from kamplatform import app as app_mod
from kamplatform import corpus_bridge as bridge
from kamplatform import db as pdb
from kamplatform import overlay
from kamplatform import packs
from kamplatform import rights


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    db_file = tmp_path / "platform.sqlite"
    monkeypatch.setenv("KAM_PLATFORM_DB", str(db_file))
    monkeypatch.setenv("KAM_RATE_LIMIT", "0")
    monkeypatch.setenv("KAM_REQUIRE_OPERATOR_FOR_WRITES", "0")
    pdb.init_db()
    application = app_mod.create_app()
    return TestClient(application)


def _mcp(client: TestClient, tool_name: str, args: dict, token: str | None = None) -> dict:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    resp = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": tool_name, "arguments": args},
        },
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def _pick_long_record(source_id: str | None = None, work_id: str | None = None, *, in_overlay: bool = False) -> str | None:
    con = overlay.connect(create=False) if in_overlay else kdb.connect_ro(row_factory=sqlite3.Row)
    if con is None:
        return None
    try:
        if work_id:
            row = con.execute(
                "SELECT record_id FROM records WHERE work_id = ? AND length(coalesce(body, gloss, transliteration, transcription, '')) > 500 LIMIT 1",
                (work_id,),
            ).fetchone()
            if not row:
                row = con.execute("SELECT record_id FROM records WHERE work_id = ? LIMIT 1", (work_id,)).fetchone()
        else:
            row = con.execute(
                "SELECT record_id FROM records WHERE source_id = ? AND length(coalesce(body, gloss, transliteration, transcription, '')) > 500 LIMIT 1",
                (source_id,),
            ).fetchone()
            if not row:
                row = con.execute("SELECT record_id FROM records WHERE source_id = ? LIMIT 1", (source_id,)).fetchone()
        return row[0] if row else None
    finally:
        con.close()


def test_policy_tiers_minimal_and_accurate():
    """Verify unambiguous foreign copyrighted works are restricted and open/uncertain works remain open."""
    rights.load_policy.cache_clear()
    for src, wid in [
        ("clauson_edpt", "clauson_edpt:edpt"),
        ("dlt_dankoff_kelly", "dlt_dankoff_kelly:compendium"),
        ("boeschoten_emt", "boeschoten_emt:dict"),
        ("martirosyan_eda", "martirosyan_eda:eda"),
        ("doerfer_tmen", "doerfer_tmen:tmen"),
        ("bailey_khotan", "bailey_khotan:dictionary-of-khotan-saka"),
        ("mackenzie_pahlavi", "mackenzie_pahlavi:cpd"),
        ("gharib_sogdian", "gharib_sogdian:SogdianDictionary"),
        ("hangin_mn", "hangin_mn:dict"),
        ("kahane_tietze", None),
        ("vatec", "vatec:Maitrisimit 0-2"),
        ("vatec_compiled", None),
        ("manichaeism_db", "manichaeism_db:doctrinal"),
        ("dlt_auezova", None),
        ("dlt_chinese", None),
        ("dlt_dabirsiyaghi", None),
        ("dlt_uyghur", None),
        ("gronbech_cc", "gronbech_cc:komanisches_wb_1942"),
        ("reocr_ia", "reocr_ia:rasanen_vewt_1969"),
        ("reocr_ia", "reocr_ia:sevortyan_estja1"),
        ("reocr_ia", "reocr_ia:sevortyan_estja5k"),
        ("open_chronicles", "open_chronicles:sevortyan_estja6"),
        ("open_chronicles", "open_chronicles:sevortyan_estja7"),
    ]:
        assert rights.rights_tier(src, wid) == "restricted", f"Expected restricted for {(src, wid)}"

    # Minimal-restriction check: Turkish-cleared, OA repositories, PD, CC, and uncertain legacy works remain open
    for src, wid in [
        ("tietze_tettl", "tietze_tettl:cilt01"),
        ("gronbech_cc", "gronbech_cc:kuman_lehcesi_1992"),
        ("reocr_ia", "reocr_ia:meninski_thes2"),
        ("reocr_ia", "reocr_ia:ahteri_1847"),
        ("reocr_ia", "reocr_ia:doerfer_tezcan_khalaj_1980"),
        ("open_chronicles", "open_chronicles:dybo_2013_turkic_basic_etym"),
        ("wilkens", None),
        ("turkicacademy", None),
        ("dts_2016", None),
        ("starling_db", "starling_db:turcet"),
        ("ronatas_szeged", "ronatas_szeged:sua01"),
        ("cetom", None),
        ("baxter_sagart", None),
        ("bitig", None),
        ("steingass_tb", None),
    ]:
        assert rights.rights_tier(src, wid) == "open", f"Expected open for {(src, wid)}"

    # BBAW / Turfan images stay crop-blocked even when text is open
    assert rights.is_crop_blocked("turfan_tt")[0] is True
    assert rights.is_crop_blocked("reocr_ia", "reocr_ia:rasanen_vewt_1969")[0] is True
    assert rights.is_crop_blocked("reocr_ia", "reocr_ia:sevortyan_estja1")[0] is True
    assert rights.is_crop_blocked("reocr_ia", "reocr_ia:meninski_thes2")[0] is False


@pytest.mark.parametrize(
    "work_id,in_overlay",
    [
        ("clauson_edpt:edpt", False),
        ("boeschoten_emt:dict", False),
        ("gronbech_cc:komanisches_wb_1942", False),
        ("reocr_ia:rasanen_vewt_1969", True),
        ("reocr_ia:sevortyan_estja1", True),
        ("open_chronicles:sevortyan_estja6", True),
    ],
)
def test_anonymous_http_leak_guard(client: TestClient, work_id: str, in_overlay: bool):
    """No anonymous HTTP endpoint may leak full text, bulk downloads, sequential pages, or crops of restricted works."""
    rec_id = _pick_long_record(work_id=work_id, in_overlay=in_overlay)
    if not rec_id:
        pytest.skip(f"Work not present in local DB: {work_id}")

    lim_rec = rights.limits()["public_record_max_chars"]
    lim_br = rights.limits()["public_browse_preview_max_chars"]

    # 1. Bulk download -> 403 and downloads metadata says downloadable=False
    dl_meta = client.get("/api/v1/corpus/downloads", params={"work_id": work_id})
    assert dl_meta.status_code == 200
    assert dl_meta.json()["downloadable"] is False
    assert dl_meta.json()["rights_tier"] == "restricted"

    dl_txt = client.get("/api/v1/corpus/works/download", params={"work_id": work_id, "format": "txt"})
    assert dl_txt.status_code == 403
    dl_jsonl = client.get("/api/v1/corpus/works/download", params={"work_id": work_id, "format": "jsonl"})
    assert dl_jsonl.status_code == 403

    # 2. Scan crop -> 403
    crop = client.get("/api/v1/corpus/crop.png", params={"record_id": rec_id})
    assert crop.status_code == 403

    # 3. Record fetch -> metadata + clamped <= 380 chars, 0 context rows
    rec_resp = client.get(f"/api/v1/corpus/record/{rec_id}", params={"context_n": 10})
    assert rec_resp.status_code == 200
    rec = rec_resp.json()
    assert rec["rights_tier"] == "restricted"
    assert rec["truncated_for_rights"] is True
    assert rec["context"] == []
    assert rec["has_public_scan_crop"] is False
    for fk, fv in (rec.get("fields") or {}).items():
        if isinstance(fv, str):
            assert len(fv) <= lim_rec, f"{work_id} field {fk} leaked {len(fv)} > {lim_rec} chars"

    # 4. Sequential browse -> 403; headword_near -> previews <= 120 chars
    br_seq = client.get("/api/v1/corpus/browse", params={"work_id": work_id, "seq_start": 1, "limit": 10})
    assert br_seq.status_code == 403

    br_hw = client.get("/api/v1/corpus/browse", params={"work_id": work_id, "headword_near": "at", "limit": 20})
    assert br_hw.status_code == 200
    bdata = br_hw.json()
    assert bdata["rights_tier"] == "restricted"
    assert len(bdata["records"]) <= rights.limits()["public_browse_max_rows"]
    for row in bdata["records"]:
        assert len(row.get("preview") or "") <= lim_br
        assert row.get("has_public_scan_crop") is False


def test_anonymous_search_and_quote_and_mcp_leak_guard(client: TestClient):
    """Search, fuzzy, quote, and unauthenticated MCP all enforce restricted excerpt caps."""
    lim_s = rights.limits()["public_search_max_chars"]
    lim_rec = rights.limits()["public_record_max_chars"]

    # Public HTTP search on a restricted work clamps snippets <= 200 chars
    sr = client.get("/api/v1/corpus/search", params={"q": "at", "work_id": "reocr_ia:rasanen_vewt_1969", "limit": 5})
    assert sr.status_code == 200
    for h in sr.json().get("hits") or []:
        for fld in ("snippet", "context", "body"):
            val = h.get(fld)
            if isinstance(val, str):
                assert len(val) <= lim_s, f"Search leaked {len(val)} > {lim_s} chars"
        assert h.get("has_public_scan_crop") is False

    # Unauthenticated MCP kam_record & kam_browse enforce the exact same caps
    rid = _pick_long_record(work_id="reocr_ia:rasanen_vewt_1969", in_overlay=True)
    assert rid is not None
    mcp_rec_env = _mcp(client, "kam_record", {"record_id": rid, "context_n": 5})
    mcp_rec = json.loads(mcp_rec_env["result"]["content"][0]["text"])
    assert mcp_rec["rights_tier"] == "restricted"
    assert mcp_rec["context"] == []
    for fv in (mcp_rec.get("fields") or {}).values():
        if isinstance(fv, str):
            assert len(fv) <= lim_rec

    mcp_br_env = _mcp(client, "kam_browse", {"what": "work", "work_id": "reocr_ia:rasanen_vewt_1969", "seq_start": 1, "limit": 5})
    assert mcp_br_env["result"].get("isError") is True

    # kam_page_image is blocked on restricted reocr_ia works even if called
    mcp_img_env = _mcp(client, "kam_page_image", {"record_id": rid})
    assert mcp_img_env["result"].get("isError") is True

    # Quote > 400 chars on a restricted record -> 403
    full_rec = bridge.get_record(rid, context_n=0, public_restricted=False)
    assert full_rec is not None
    body_txt = (full_rec.get("fields") or {}).get("body") or ""
    if len(body_txt) > 450:
        long_needle = body_txt[:430]
        q_resp = client.post("/api/v1/corpus/quote", json={"record_id": rid, "needle": long_needle})
        assert q_resp.status_code == 403


def test_open_works_stay_downloadable_with_licence_headers(client: TestClient):
    """Cleared Turkish, OA repository, PD, and CC BY-SA works remain downloadable with licence attribution."""
    # Find Wilkens work_id dynamically
    con = kdb.connect_ro(row_factory=sqlite3.Row)
    try:
        wilkens_wid = con.execute("SELECT work_id FROM works WHERE source_id = 'wilkens' LIMIT 1").fetchone()[0]
    finally:
        con.close()

    for wid in [
        "gronbech_cc:kuman_lehcesi_1992",
        "reocr_ia:doerfer_tezcan_khalaj_1980",
        "reocr_ia:meninski_thes2",
        "tietze_tettl:cilt01",
        wilkens_wid,
    ]:
        meta = client.get("/api/v1/corpus/downloads", params={"work_id": wid})
        assert meta.status_code == 200, f"Meta failed for {wid}: {meta.text}"
        mj = meta.json()
        assert mj["downloadable"] is True, f"Should remain downloadable: {wid}"
        assert mj["rights_tier"] == "open"
        assert mj.get("licence")

    # Verify Wilkens CC BY-SA 4.0 header in download response and .txt body
    dl = client.get("/api/v1/corpus/works/download", params={"work_id": wilkens_wid, "format": "txt"})
    assert dl.status_code == 200
    assert "CC BY-SA" in dl.headers.get("X-Kam-Licence", "")
    first_chunk = dl.text[:600]
    assert "# Licence:" in first_chunk
    assert "CC BY-SA" in first_chunk


def test_packs_exclude_restricted_sources_and_works():
    """Pack selection excludes restricted sources and tracks restricted work_ids from rights_tiers.yaml."""
    con = kdb.connect_ro(row_factory=sqlite3.Row)
    try:
        core_srcs = set(packs._select_sources_for_pack(con, "core-turkic"))
        donor_srcs = set(packs._select_sources_for_pack(con, "donors-lexicons"))
    finally:
        con.close()
    all_selected = core_srcs | donor_srcs
    for rs in ("clauson_edpt", "dlt_dankoff_kelly", "boeschoten_emt", "martirosyan_eda", "doerfer_tmen", "bailey_khotan", "mackenzie_pahlavi", "gharib_sogdian", "hangin_mn", "vatec", "manichaeism_db"):
        assert rs not in all_selected, f"Restricted source leaked into pack selection: {rs}"
    # Open works stay in packs
    assert "tietze_tettl" in all_selected
    assert "wilkens" in all_selected
    assert "reocr_ia:rasanen_vewt_1969" in rights.restricted_works()
    assert "reocr_ia:sevortyan_estja1" in rights.restricted_works()
    assert "open_chronicles:sevortyan_estja6" in rights.restricted_works()
    assert "gronbech_cc:komanisches_wb_1942" in rights.restricted_works()
