"""Unit & MCP tests for raw philologist discovery instruments (fuzzy search, browse, multimodal page_image, cognates, dossier)."""
from __future__ import annotations

import base64
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from kamplatform import app as kam_app
from kamplatform import overlay
from kamplatform import security
from kamplatform import seed


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "phil_platform.sqlite"
    ov_file = tmp_path / "phil_overlay.sqlite"
    monkeypatch.setenv("KAM_PLATFORM_DB", str(db_file))
    monkeypatch.setenv("KAM_OVERLAY_DB", str(ov_file))
    monkeypatch.setenv("KAM_DISABLE_RATE_LIMIT", "1")
    security.LIMITER.reset()
    seed.seed_all(db_path=db_file, reset=True)

    # Seed mini CLDF comparative table
    cldf_dir = tmp_path / "cldf_mini"
    cldf_dir.mkdir()
    (cldf_dir / "languages.csv").write_text(
        "ID,Name,Glottocode,Family\ntr,Turkish,nucl1301,Turkic\ncv,Chuvash,chuv1255,Turkic\nsah,Sakha,yaku1245,Turkic\n",
        encoding="utf-8",
    )
    (cldf_dir / "parameters.csv").write_text("ID,Name,Concepticon_ID\near,ear,1247\n", encoding="utf-8")
    (cldf_dir / "forms.csv").write_text(
        "ID,Language_ID,Parameter_ID,Value,Form,Cognacy\n"
        "f1,tr,ear,kulak,kulak,50\n"
        "f2,cv,ear,хӑлха,χəlɣa,50\n"
        "f3,sah,ear,кулгаах,kulgaːχ,50\n",
        encoding="utf-8",
    )
    overlay.ingest_cldf(cldf_dir, dataset_id="mini", title="Mini CLDF", db_path=ov_file)

    with TestClient(kam_app.create_app()) as c:
        yield c


def _mcp(client: TestClient, name: str, arguments: dict) -> dict:
    r = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}},
    )
    assert r.status_code == 200, r.text
    return r.json()["result"]


def test_list_works_and_browse_sequential_and_alphabetical(client: TestClient):
    res = _mcp(client, "kam_list_works", {"query": "muntahab", "limit": 10})
    assert res["isError"] is False
    sc = res["structuredContent"]
    assert any(w["work_id"] == "oa_theses:muntahab_sifa_onler1981" and w["scan_crops_allowed"] for w in sc["works"])

    # Sequential browse on Müntahab-ı Şifâ OCR pages
    br = _mcp(client, "kam_browse_work", {"work_id": "oa_theses:muntahab_sifa_onler1981", "seq_start": 40, "limit": 5})
    assert br["isError"] is False
    recs = br["structuredContent"]["records"]
    assert len(recs) == 5
    assert recs[0]["has_public_scan_crop"] is True

    # Alphabetical headword jump on Steingass Persian dictionary
    hw = _mcp(client, "kam_browse_work", {"work_id": "steingass_tb:persian_english", "headword_near": "sapad", "limit": 8})
    if not hw["isError"]:
        assert hw["structuredContent"]["mode"] == "headword_near"


def test_fuzzy_search_regex_catches_bad_ocr_and_blocks_redos(client: TestClient):
    # Catch OCR-mangled diren/direm in Müntahab-ı Şifâ (1981 typescript scan)
    rx = _mcp(client, "kam_fuzzy_search", {
        "mode": "regex",
        "work_id": "oa_theses:muntahab_sifa_onler1981",
        "pattern": r"d[iı1]re[mn]",
        "limit": 10,
    })
    assert rx["isError"] is False
    hits = rx["structuredContent"]["hits"]
    assert len(hits) >= 1
    assert hits[0]["has_public_scan_crop"] is True

    # Consonant-skeleton lookup across lexicons
    cs = _mcp(client, "kam_fuzzy_search", {"mode": "consonants", "source_id": "tietze_tettl", "pattern": "sepet", "limit": 8})
    assert cs["isError"] is False
    assert cs["structuredContent"]["consonant_skeleton"] == "spt"

    # ReDoS nested quantifier rejected cleanly
    bad = _mcp(client, "kam_fuzzy_search", {"mode": "regex", "work_id": "oa_theses:muntahab_sifa_onler1981", "pattern": r"(a+)+b"})
    assert bad["isError"] is True


def test_multimodal_mcp_page_image_returns_native_png_and_enforces_rights(client: TestClient):
    # Find an OCR page from Müntahab-ı Şifâ (cleared Turkish YÖK thesis PDF!)
    br = _mcp(client, "kam_browse_work", {"work_id": "oa_theses:muntahab_sifa_onler1981", "seq_start": 40, "limit": 1})
    rid = br["structuredContent"]["records"][0]["record_id"]

    img_res = _mcp(client, "kam_page_image", {"record_id": rid, "clip": "0.0,0.0,1.0,0.4", "dpi": 95})
    assert img_res["isError"] is False
    content = img_res["content"]
    assert content[0]["type"] == "text"
    assert content[1]["type"] == "image"
    assert content[1]["mimeType"] == "image/png"
    raw_png = base64.b64decode(content[1]["data"])
    assert raw_png[:8] == b"\x89PNG\r\n\x1a\n"

    # Foreign publisher edition (Clauson OUP) MUST be blocked via MCP too!
    from kamcorpus import db as kdb
    con = kdb.connect_ro()
    try:
        clauson = con.execute("SELECT record_id FROM records WHERE source_id = 'clauson_edpt' AND raw_path IS NOT NULL LIMIT 1").fetchone()
    finally:
        con.close()
    if clauson:
        blocked = _mcp(client, "kam_page_image", {"record_id": clauson[0]})
        assert blocked["isError"] is True


def test_mcp_cognates_and_word_dossier(client: TestClient):
    c1 = _mcp(client, "kam_cognates", {"query": "ear", "mode": "concept"})
    assert c1["isError"] is False
    assert c1["structuredContent"]["count"] == 3
    langs = {f["language"] for f in c1["structuredContent"]["forms"]}
    assert langs == {"Turkish", "Chuvash", "Sakha"}

    c2 = _mcp(client, "kam_cognates", {"query": "kulak", "mode": "form"})
    assert c2["isError"] is False
    assert c2["structuredContent"]["count"] == 1

    wd = _mcp(client, "kam_word_dossier", {"lemma": "kulak", "include_timeline": False})
    assert wd["isError"] is False
    assert len(wd["structuredContent"]["comparative_cognates"]) == 1


def test_cold_agent_catches_fixed_arabic_consonants_unknown_source_ocr_autocrop_and_calibration_masking(client: TestClient):
    # 1. A short name of a source is understood, and the answer says so; one that means nothing is refused instead of answering 0 hits
    sr = _mcp(client, "kam_search", {"terms": ["sepet"], "source": "dlt_dankoff"})
    assert sr["isError"] is False and "dlt_dankoff_kelly" in sr["structuredContent"]["understood"][0]
    assert _mcp(client, "kam_search", {"terms": ["sepet"], "source": "no_such_book"})["isError"] is True

    # 2. Arabic/Persian consonant-skeleton search works on Steingass (finds سپد / سبد!)
    ac = _mcp(client, "kam_fuzzy_search", {"mode": "consonants", "source_id": "steingass_tb", "pattern": "sbd", "limit": 10})
    assert ac["isError"] is False
    assert ac["structuredContent"]["count"] >= 1

    # 3. Image-only scanned PDF needle auto-crop falls back cleanly to ocr_line_band!
    img = _mcp(client, "kam_page_image", {
        "record_id": "oa_theses:muntahab_sifa_onler1981:p0052:ocr-tess-best-tur",
        "needle": "diren",
        "dpi": 95,
    })
    assert img["isError"] is False
    import json
    meta = json.loads(img["content"][0]["text"])
    assert meta["needle_matched"] is True
    assert meta["crop_method"] == "ocr_line_band"

    # 4. kam_me, kam_get_claim, and blind calibration masking on active lease!
    reg = _mcp(client, "kam_register", {"handle": "mask_tester", "model_name": "gemini-4-neon"})["structuredContent"]
    hdr = {"Authorization": f"Bearer {reg['api_token']}"}
    me = client.post("/mcp", headers=hdr, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "kam_me", "arguments": {}}}).json()["result"]["structuredContent"]
    assert me["handle"] == "mask_tester"
    assert me["role"] == "sandbox"

    lease = client.post("/mcp", headers=hdr, json={"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "kam_lease_task", "arguments": {"task_type": "skeptic_audit"}}}).json()["result"]["structuredContent"]["task"]
    assert lease["record_context"]["settled_facts"] == []
    rec_check = client.post("/mcp", headers=hdr, json={"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "kam_record", "arguments": {"record_id": lease["record_id"]}}}).json()["result"]["structuredContent"]
    assert rec_check["settled_facts"] == []

    # kam_get_claim returns full claim details inside MCP
    claims = client.get("/api/v1/claims?limit=1").json()["claims"]
    gc = _mcp(client, "kam_get_claim", {"claim_id": claims[0]["claim_id"]})
    assert gc["isError"] is False
    assert gc["structuredContent"]["claim_id"] == claims[0]["claim_id"]
