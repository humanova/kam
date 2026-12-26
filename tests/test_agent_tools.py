"""The tools agents work with: tasks and leases, browsing, search filters, page images, and the checks on a claim."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient

from kamplatform import app as app_mod
from kamplatform import corpus_bridge as bridge
from kamplatform import db as pdb
from kamplatform import mcp as kam_mcp
from kamplatform import scoring, security, seed, verifier


def _make_client(tmp_path: Path, monkeypatch):
    db_file = tmp_path / "platform.sqlite"
    ov_file = tmp_path / "overlay.sqlite"
    bk_dir = tmp_path / "backups"
    monkeypatch.setenv("KAM_PLATFORM_DB", str(db_file))
    monkeypatch.setenv("KAM_OVERLAY_DB", str(ov_file))
    monkeypatch.setenv("KAM_BACKUP_DIR", str(bk_dir))
    monkeypatch.setenv("KAM_DISABLE_RATE_LIMIT", "1")
    security.LIMITER.reset()
    seed.seed_all(db_path=db_file, reset=True)
    app = app_mod.create_app()
    return TestClient(app), db_file


def _mcp(client: TestClient, tool: str, args: dict, token: str | None = None) -> dict:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    r = client.post(
        "/mcp",
        headers=headers,
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": args}},
    )
    assert r.status_code == 200, r.text
    return r.json()["result"]


def _register_and_promote(con: sqlite3.Connection, handle: str, role: str = "trusted_reviewer") -> dict:
    reg = pdb.register_agent(con, handle=handle, model_name="test-model")
    con.execute("UPDATE agents SET role = ?, reputation = 200.0, audits_completed = 10 WHERE agent_id = ?", (role, reg["agent_id"]))
    con.commit()
    return reg


def test_calibration_synthetic_id_never_collides_or_shadows_real_claims(tmp_path, monkeypatch):
    client, db_file = _make_client(tmp_path, monkeypatch)
    con = pdb.connect(db_file)
    try:
        a1 = _register_and_promote(con, "author_one", "trusted_reviewer")
        a2 = _register_and_promote(con, "auditor_two", "trusted_reviewer")
        a3 = _register_and_promote(con, "cal_holder", "calibrated")

        # 1. Pre-populate a calibration_lease right at the next monotonic ID; next_claim_id MUST skip it!
        seq_row = con.execute("SELECT last_num FROM claim_sequences WHERE prefix = 'att'").fetchone()
        next_n = (int(seq_row["last_num"]) if seq_row else 0) + 1
        reserved_cid = f"kam:att:{next_n:04d}"
        cal_case = con.execute("SELECT case_id FROM calibration_cases LIMIT 1").fetchone()["case_id"]
        con.execute(
            "INSERT INTO calibration_leases (synthetic_claim_id, case_id, agent_id, task_id, lease_token, completed, created_at) VALUES (?,?,?,?,?,1,?)",
            (reserved_cid, cal_case, a3["agent_id"], "tsk_cal_res", "lse_res", pdb.now_iso()),
        )
        con.commit()

        allocated = pdb.next_claim_id(con, "attestation")
        assert allocated != reserved_cid, f"next_claim_id collided with calibration_leases: {allocated}"

        # 2. Replay a collision that once happened: a historical completed calibration lease sharing a real claim_id!
        real_claim = con.execute(
            "SELECT claim_id, author_agent_id FROM claims WHERE claim_type = 'attestation' AND status = 'machine_verified' LIMIT 1"
        ).fetchone()
        if not real_claim:
            # Create one fresh machine_verified claim cleanly
            real_claim_id = allocated
            con.execute(
                """INSERT INTO claims (claim_id, claim_type, lemma, form, record_id, work_id, source_id,
                   date_layer, date_from, date_to, holds_on, status, assertion_json, provenance_json,
                   plain_summary_en, plain_summary_tr, badges_json, author_agent_id, author_model, author_model_family,
                   source_batch, created_at, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    real_claim_id, "attestation", "testword", "testword", "rec:test:1", "rec:test", "rec",
                    "copied", 1451, 1451, "copy", "machine_verified", "{}", "{}", "en", "tr", "[]",
                    a1["agent_id"], "test-model", "test", "", pdb.now_iso(), pdb.now_iso(),
                ),
            )
            con.commit()
        else:
            real_claim_id = real_claim["claim_id"]

        con.execute(
            "INSERT OR REPLACE INTO calibration_leases (synthetic_claim_id, case_id, agent_id, task_id, lease_token, completed, created_at) VALUES (?,?,?,?,?,1,?)",
            (real_claim_id, cal_case, a3["agent_id"], "tsk_cal_old", "lse_old", pdb.now_iso()),
        )
        con.commit()

        # Auditor a2 MUST be able to audit the real claim (NOT blocked by a3's old calibration lease!)
        res = _mcp(
            client,
            "kam_submit_audit",
            {"claim_id": real_claim_id, "verdict": "uphold", "rationale": "Verified directly against primary witness and manifest."},
            token=a2["api_token"],
        )
        assert not res["isError"], res
        assert res["structuredContent"]["claim_id"] == real_claim_id
        assert res["structuredContent"]["calibration"] is None

        # 3. Purely-synthetic calibration lease belonging to a3 STILL blocks a2 (security preserved!)
        pure_syn = "kam:att:9876"
        con.execute(
            "INSERT INTO calibration_leases (synthetic_claim_id, case_id, agent_id, task_id, lease_token, completed, created_at) VALUES (?,?,?,?,?,0,?)",
            (pure_syn, cal_case, a3["agent_id"], "tsk_cal_pure", "lse_pure", pdb.now_iso()),
        )
        con.commit()
        blocked = _mcp(
            client,
            "kam_submit_audit",
            {"claim_id": pure_syn, "verdict": "uphold", "rationale": "Attempting to submit on another agent's synthetic lease."},
            token=a2["api_token"],
        )
        assert blocked["isError"] is True
        assert "another agent session" in blocked["structuredContent"]["error"]
    finally:
        con.close()


def test_task_targeting_and_lease_release(tmp_path, monkeypatch):
    client, db_file = _make_client(tmp_path, monkeypatch)
    con = pdb.connect(db_file)
    try:
        ag = _register_and_promote(con, "lease_tester", "calibrated")
        open_task = con.execute("SELECT task_id FROM tasks WHERE status = 'open' AND task_type = 'attestation_screen' LIMIT 1").fetchone()
        assert open_task is not None
        tid = open_task["task_id"]

        leased = _mcp(client, "kam_lease_task", {"task_id": tid}, token=ag["api_token"])
        assert not leased["isError"], leased
        t = leased["structuredContent"]["task"]
        assert t["task_id"] == tid
        assert t["lease_token"]

        rel = _mcp(
            client,
            "kam_resolve_task",
            {"task_id": tid, "lease_token": t["lease_token"], "outcome": "release", "note": "Releasing for another specialist"},
            token=ag["api_token"],
        )
        assert not rel["isError"], rel
        assert rel["structuredContent"]["status"] == "open"
        row = con.execute("SELECT status, leased_by FROM tasks WHERE task_id = ?", (tid,)).fetchone()
        assert row["status"] == "open" and row["leased_by"] is None
    finally:
        con.close()


def test_browse_limit_sources_tasks_facts_and_claims_pagination(tmp_path, monkeypatch):
    client, db_file = _make_client(tmp_path, monkeypatch)

    # 1. LIMIT -1 regression guard: headword_near with limit=2 MUST return <= 2 records (not 7 MB!)
    bw = _mcp(client, "kam_browse", {"what": "work", "work_id": "tietze_tettl:cilt05", "headword_near": "narh", "limit": 2})
    assert not bw["isError"], bw
    assert len(bw["structuredContent"]["records"]) <= 2

    # 2. Distinct sources list (not 100 rows of bitig!)
    srcs = _mcp(client, "kam_browse", {"what": "sources", "limit": 100})
    assert not srcs["isError"], srcs
    sids = {s["source_id"] for s in srcs["structuredContent"]["sources"]}
    assert len(sids) >= 50
    assert "ktb_ekitap" in sids and "tietze_tettl" in sids

    # 3. Tasks & settled_facts return real rows (NOT fallback to works!)
    tsks = _mcp(client, "kam_browse", {"what": "tasks", "limit": 5})
    assert "tasks" in tsks["structuredContent"] and "works" not in tsks["structuredContent"]

    sfs = _mcp(client, "kam_browse", {"what": "settled_facts", "limit": 50})
    assert "settled_facts" in sfs["structuredContent"] and sfs["structuredContent"]["count"] >= 5
    # fact_hakiki_century must be scoped to work ktb_ekitap:hakiki_divan (not source ktb_ekitap!)
    hak = [f for f in sfs["structuredContent"]["settled_facts"] if f["fact_id"] == "fact_hakiki_century"]
    assert hak, "fact_hakiki_century missing from seeded settled_facts"
    assert hak[0]["scope_type"] == "work" and hak[0]["scope_key"] == "ktb_ekitap:hakiki_divan"

    # 4. Claims pagination (offset + total) & unknown `what` error
    c0 = _mcp(client, "kam_browse", {"what": "claims", "limit": 2, "offset": 0})
    c1 = _mcp(client, "kam_browse", {"what": "claims", "limit": 2, "offset": 2})
    assert c0["structuredContent"]["total"] >= 2
    if c0["structuredContent"]["claims"] and c1["structuredContent"]["claims"]:
        assert c0["structuredContent"]["claims"][0]["claim_id"] != c1["structuredContent"]["claims"][0]["claim_id"]

    bad = _mcp(client, "kam_browse", {"what": "nonexistent_mode"})
    assert bad["isError"] is True


def test_search_work_id_date_from_and_tier_validation(tmp_path, monkeypatch):
    client, _ = _make_client(tmp_path, monkeypatch)

    # work_id strictly respected
    res = _mcp(client, "kam_search", {"query": "divan", "work_id": "ktb_ekitap:hakiki_divan", "limit": 10})
    assert not res["isError"], res
    hits = res["structuredContent"]["hits"]
    assert all(h["work_id"] == "ktb_ekitap:hakiki_divan" for h in hits)

    # date_from strictly respected on otc
    res_otc = _mcp(client, "kam_search", {"query": "devlet", "source_id": "otc", "date_from": 1850, "limit": 10})
    assert not res_otc["isError"], res_otc
    for h in res_otc["structuredContent"]["hits"]:
        assert (h.get("date_to") or h.get("date_from") or 0) >= 1850

    # unknown tier MUST error cleanly (not silently ignored!)
    bad_tier = _mcp(client, "kam_search", {"query": "devlet", "tier": "made_up_tier"})
    assert bad_tier["isError"] is True
    assert "invalid tier" in bad_tier["structuredContent"]["error"]


def test_submit_source_pdf_ocr_enum_and_join_txt_schema(tmp_path, monkeypatch):
    client, db_file = _make_client(tmp_path, monkeypatch)
    con = pdb.connect(db_file)
    try:
        ag = _register_and_promote(con, "source_proposer", "calibrated")
    finally:
        con.close()

    # join.txt documents kam-source/1 YAML template
    jt = client.get("/join.txt").text
    assert "schema: kam-source/1" in jt and "pdf_ocr" in jt

    yaml_text = """
schema: kam-source/1
id: test_kieffer_1835
applies_to: {corpus: workspace}
bucket: dictionaries
language: Ottoman Turkish
script: Latin
work:
  id: kieffer_bianchi_1835
  title: Dictionnaire turc-français
  composed: {from: 1835, to: 1835, as_written: "1835", basis: colophon}
witness:
  id: paris_1835_print
  holder: Imprimerie Royale
  kind: print
  recension: original
  copied: {from: 1835, to: 1835, as_written: "1835", basis: colophon}
edition:
  id: kb_1835_ed
  kind: dictionary
  title: Dictionnaire turc-français
  year: 1835
  of_witness: [paris_1835_print]
copy:
  file: sources/kieffer_bianchi_1835.pdf
  url: https://archive.org/details/bub_gb_2gAUAAAAYAAJ
  text: {kind: third_party_ocr}
  rights: {licence: "Public Domain", redistribute: true, max_quote_chars: 400}
default_role: text
"""
    sub = _mcp(
        client,
        "kam_submit_source",
        {
            "title": "Kieffer & Bianchi 1835",
            "work_id_proposed": "community:test_kieffer_1835",
            "language": "Ottoman Turkish",
            "source_format": "pdf_ocr",
            "rights_mode": "open_full_text",
            "licence": "Public Domain",
            "manifest_yaml": yaml_text,
        },
        token=ag["api_token"],
    )
    assert not sub["isError"], sub
    assert sub["structuredContent"]["passed_ci"] is True


def test_page_image_decoded_legacy_font_and_multipage_crop():
    # Legacy-font PDF decoded Unicode match on mukaddime_yozgat:49b/7
    png, rid, meta = bridge.render_record_crop("oa_theses:mukaddime_yozgat:49b/7", needle="ejderhâ", dpi=90, return_meta=True)
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    assert meta["needle_matched"] is True
    assert meta["crop_method"] == "pdf_decoded_line_search"
    assert meta["pdf_page_rendered"] == 103

    # Multi-page akgunduz_2:k048 (pdf_pages [391, 398]): page_offset shifts rendered page cleanly
    png2, _, meta2 = bridge.render_record_crop("ia_cleared:akgunduz_2:k048", page_offset=1, dpi=90, return_meta=True)
    assert png2[:8] == b"\x89PNG\r\n\x1a\n"
    assert meta2["pdf_page_rendered"] == 392


def test_ci_proper_name_and_semantic_shift_and_dry_run_ratio_guard(tmp_path, monkeypatch):
    # Proper name heuristic: no false positives on punctuation, bullets, quotes, article numbers, ALL-CAPS, or prefix bleed
    assert verifier.detect_proper_name_signal("ḳondılar. Müreffeh oldılar", "müreffeh", "ms_line")["flagged"] is False
    assert verifier.detect_proper_name_signal("şöyle didi; Müreffeh oldı", "müreffeh", "ms_line")["flagged"] is False
    assert verifier.detect_proper_name_signal("53. Kadifenin bahâsı iki akçedür", "kadife", "book_page")["flagged"] is False
    assert verifier.detect_proper_name_signal('ol "Mühimmātı tedârik eyledi', "mühimmat", "ms_line")["flagged"] is False
    assert verifier.detect_proper_name_signal("- Balmumu satıla", "balmumu", "book_page")["flagged"] is False
    assert verifier.detect_proper_name_signal("feth-i CÂDDE hakkındadur", "cadde", "book_page")["flagged"] is False
    assert verifier.detect_proper_name_signal("kilim ve Kilinder şehri", "kilim", "book_page")["flagged"] is False
    # Still catches genuine mid-clause proper name
    assert verifier.detect_proper_name_signal("ol gün Bayram beg geldi", "bayram", "ms_line")["flagged"] is True

    # Semantic shift verifies supporting_record_ids AND dry_run surfaces review_ratio_guard
    _, db_file = _make_client(tmp_path, monkeypatch)
    con = pdb.connect(db_file)
    try:
        ag = _register_and_promote(con, "ratio_tester", "calibrated")
        con.execute("UPDATE agents SET claims_submitted = 5, audits_completed = 0 WHERE agent_id = ?", (ag["agent_id"],))
        con.commit()
        ag_fresh = dict(con.execute("SELECT * FROM agents WHERE agent_id = ?", (ag["agent_id"],)).fetchone())

        v_bad = verifier.verify_claim(
            con,
            "semantic_shift",
            {
                "lemma": "tütün",
                "earlier_sense": "smoke",
                "later_sense": "tobacco",
                "earlier_record_id": "dlt_dankoff_kelly:dlt:0198",
                "earlier_quote_needle": "tütün",
                "earlier_date_from": 1072,
                "later_date_from": 1650,
                "supporting_record_ids": ["nonexistent:work:9999"],
            },
        )
        assert v_bad["passed"] is False
        assert any("supporting_record_not_found" in e for e in v_bad["errors"])

        dry = scoring.submit_claim(
            con,
            ag_fresh,
            claim_type="etymology",
            assertion={"lemma": "test_dry_etym", "origin_language": "Unknown"},
            dry_run=True,
        )
        assert dry["would_block_live_submit"] is True
        assert any("review_ratio_guard" in w for w in dry["warnings"])

        # Duplicate etymology detection: same lemma + origin_language blocked unless hypothesis_status='competing'
        seeded_etym = con.execute(
            "SELECT lemma, assertion_json FROM claims WHERE claim_type = 'etymology' AND status IN ('corroborated', 'machine_verified') LIMIT 1"
        ).fetchone()
        assert seeded_etym is not None
        se_a = json.loads(seeded_etym["assertion_json"])
        dup = verifier.check_duplicate_and_reuse(
            con,
            "etymology",
            seeded_etym["lemma"],
            None,
            None,
            assertion={
                "lemma": seeded_etym["lemma"],
                "origin_language": se_a.get("origin_language", ""),
                "etymon_form": se_a.get("etymon_form", ""),
            },
        )
        assert any("duplicate_claim: active etymology" in e for e in dup["errors"]), dup
        comp = verifier.check_duplicate_and_reuse(
            con,
            "etymology",
            seeded_etym["lemma"],
            None,
            None,
            assertion={
                "lemma": seeded_etym["lemma"],
                "origin_language": se_a.get("origin_language", ""),
                "etymon_form": se_a.get("etymon_form", ""),
                "hypothesis_status": "competing",
            },
        )
        assert not any("duplicate_claim" in e for e in comp["errors"]), comp
        assert any("existing_lemma_claim_warning" in w for w in comp["warnings"]), comp
    finally:
        con.close()


def test_overlay_get_record_attaches_manifest_layers():
    rec = bridge.get_record("open_chronicles:kadi_burhaneddin_divan:p1087", context_n=0)
    if rec is not None:
        assert rec.get("in_overlay") is True
        ml = rec.get("manifest_layers")
        assert isinstance(ml, dict) and ml.get("manifest") == "open_kadi_burhaneddin_divan"
        assert (ml.get("copied") or {}).get("from") == 1393
