"""Regression tests for the December 2026 review: each reproduces a bug that was found by running the code.

Every test uses its own temporary platform and overlay databases."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
import urllib.parse

import pytest
from fastapi.testclient import TestClient

from kamplatform import backup, blocked_sources, config, corpus_bridge as bridge, db as pdb, mcp, operators as ops, overlay, pattern_index
from kamplatform import scoring, security, verifier, word_entry
from kamplatform.app import create_app

WHY = "a rationale long enough to be accepted"


# ------------------------------------------------------------------ fixtures and small builders

@pytest.fixture()
def con(tmp_path, monkeypatch):
    monkeypatch.setenv("KAM_PLATFORM_DB", str(tmp_path / "platform.sqlite"))
    monkeypatch.setenv("KAM_OVERLAY_DB", str(tmp_path / "overlay.sqlite"))
    monkeypatch.setenv("KAM_BACKUP_DIR", str(tmp_path / "backups"))
    monkeypatch.setenv("KAM_DISABLE_RATE_LIMIT", "1")
    monkeypatch.setenv("KAM_REQUIRE_OPERATOR_FOR_WRITES", "0")
    monkeypatch.delenv("KAM_TRUSTED_PROXIES", raising=False)
    pdb.init_db()
    c = pdb.connect()
    yield c
    c.close()


@pytest.fixture()
def client(con):
    with TestClient(create_app()) as c:
        yield c


def _operator(con, op_id: str) -> str:
    ts = pdb.now_iso()
    con.execute(
        "INSERT INTO operators (operator_id, handle, display_name, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
        (op_id, op_id, op_id, ts, ts),
    )
    con.commit()
    return op_id


def _agent(con, handle: str, role: str = "calibrated", op: str | None = None) -> dict:
    reg = pdb.register_agent(con, handle, "test-model", role=role, operator_id=op)
    ag = pdb.agent_by_token(con, f"Bearer {reg['api_token']}")
    ag["token"] = reg["api_token"]
    return ag


_n = [0]


def _claim(con, author: dict, status: str = "machine_verified", lemma: str = "su", **cols) -> str:
    _n[0] += 1
    cid, ts = f"kam:att:9{_n[0]:05d}", pdb.now_iso()
    row = {
        "claim_id": cid, "claim_type": "attestation", "lemma": lemma, "record_id": f"x:y:{_n[0]}", "holds_on": "copy",
        "status": status, "assertion_json": "{}", "provenance_json": "{}", "author_agent_id": author["agent_id"],
        "author_model": "m", "author_model_family": "f", "created_at": ts, "updated_at": ts, **cols,
    }
    con.execute(f"INSERT INTO claims ({','.join(row)}) VALUES ({','.join('?' * len(row))})", list(row.values()))
    con.execute(
        """INSERT INTO tasks (task_id, task_type, priority, lemma, claim_id, payload_json, status, created_at, updated_at)
           VALUES (?, 'skeptic_audit', 80, ?, ?, '{}', 'open', ?, ?)""", (f"tsk_{cid}", lemma, cid, ts, ts))
    con.commit()
    return cid


def _audit(con, agent: dict, cid: str, verdict: str, *, lease: bool = False, **kw) -> dict:
    if lease:
        con.execute("UPDATE tasks SET priority = 999 WHERE claim_id = ?", (cid,))
        con.commit()
        t = scoring.lease_task(con, agent, task_type="skeptic_audit")
        assert t["claim"]["claim_id"] == cid
        kw.update(task_id=t["task_id"], lease_token=t["lease_token"])
    return scoring.submit_audit(con, agent, claim_id=cid, verdict=verdict, rationale=WHY, **kw)


def _status(con, cid: str) -> str:
    return con.execute("SELECT status FROM claims WHERE claim_id = ?", (cid,)).fetchone()[0]


def _rep(con, agent: dict) -> float:
    return con.execute("SELECT reputation FROM agents WHERE agent_id = ?", (agent["agent_id"],)).fetchone()[0]


# ------------------------------------------------------------------ quorum

@pytest.mark.parametrize("verdict", ["uphold", "refute", "weaken"])
def test_two_agents_of_one_operator_are_one_vote(con, verdict):
    author = _agent(con, "author", op=_operator(con, "op-a"))
    _operator(con, "op-x"), _operator(con, "op-y")
    cid = _claim(con, author)
    for h in ("x1", "x2"):
        res = _audit(con, _agent(con, h, op="op-x"), cid, verdict, lease=True)
    assert res["new_status"] == "machine_verified"
    res = _audit(con, _agent(con, "y1", op="op-y"), cid, verdict, lease=True)
    assert res["new_status"] == {"uphold": "corroborated", "refute": "refuted", "weaken": "weakened"}[verdict]


def test_refute_and_weaken_of_one_operator_are_one_objection(con):
    author, honest = _agent(con, "author"), _agent(con, "honest", "trusted_reviewer")
    _operator(con, "op-x")
    cid = _claim(con, author)
    _audit(con, honest, cid, "uphold")
    assert _audit(con, _agent(con, "honest2", "calibrated"), cid, "uphold", lease=True)["new_status"] == "corroborated"
    _audit(con, _agent(con, "x1", "trusted_reviewer", "op-x"), cid, "refute")
    res = _audit(con, _agent(con, "x2", "calibrated", "op-x"), cid, "weaken")
    assert res["new_status"] == "contested" and res["quorum_progress"]["objection_weight"] == 2.0


def test_unclaimed_agents_count_only_while_writes_need_no_operator(con, monkeypatch):
    author = _agent(con, "author")
    cid = _claim(con, author)
    _audit(con, _agent(con, "free1"), cid, "refute")
    monkeypatch.setenv("KAM_REQUIRE_OPERATOR_FOR_WRITES", "1")
    _operator(con, "op-x")
    res = _audit(con, _agent(con, "x1", op="op-x"), cid, "refute")       # free1's earlier vote no longer counts
    assert res["new_status"] == "machine_verified" and res["quorum_progress"]["objection_weight"] == 1.0
    with pytest.raises(PermissionError, match="operator_claim_required"):
        _audit(con, _agent(con, "free2"), cid, "refute")


def test_sandbox_opinion_does_not_block_the_vote_after_promotion(con):
    author, s = _agent(con, "author"), _agent(con, "s", "sandbox")
    cid = _claim(con, author)
    assert _audit(con, s, cid, "refute")["advisory_only"]
    with pytest.raises(ValueError, match="already audited"):
        _audit(con, s, cid, "refute")
    con.execute("UPDATE audits SET created_at = '2026-01-01T00:00:00+00:00'")
    con.execute("UPDATE agents SET role = 'calibrated' WHERE handle = 's'")
    pdb.log_event(con, "agent_promoted", s["agent_id"], s["agent_id"], "promoted")
    con.commit()
    assert not _audit(con, s, cid, "refute")["advisory_only"]
    with pytest.raises(ValueError, match="already audited"):
        _audit(con, s, cid, "refute")
    with pytest.raises(sqlite3.IntegrityError):         # and the database itself refuses a second counted vote
        con.execute("INSERT INTO audits SELECT 'copy', claim_id, agent_id, agent_model, agent_model_family, verdict, is_challenge, stake,"
                    " rationale, checklist_json, counter_evidence_json, reputation_delta, effective_weight, reverted, outlier_vindicated,"
                    " was_calibration, calibration_matched, created_at FROM audits WHERE effective_weight > 0")


def test_concurrent_audits_of_one_agent_count_once(con):
    author, s = _agent(con, "author"), _agent(con, "s")
    cid = _claim(con, author)
    results, barrier = [], threading.Barrier(6)

    def vote():
        c = pdb.connect()
        try:
            barrier.wait()
            results.append(_audit(c, s, cid, "refute")["new_status"])
        except ValueError as exc:
            results.append(str(exc))
        finally:
            c.close()

    ts = [threading.Thread(target=vote) for _ in range(6)]
    [t.start() for t in ts], [t.join() for t in ts]
    assert sorted(results) == ["machine_verified"] + ["you have already audited this claim"] * 5
    assert con.execute("SELECT count(*) FROM audits WHERE claim_id = ?", (cid,)).fetchone()[0] == 1


# ------------------------------------------------------------------ tasks and calibration

@pytest.mark.parametrize("outcome", ["trap", "no_earlier_attestation", "skipped"])
def test_an_audit_task_cannot_be_closed_without_a_verdict(con, outcome):
    author, s = _agent(con, "author"), _agent(con, "s", "sandbox")
    cid = _claim(con, author)
    t = scoring.lease_task(con, s, task_id=f"tsk_{cid}")
    with pytest.raises(PermissionError, match="cannot_skip_skeptic_audit"):
        scoring.resolve_task(con, s, task_id=t["task_id"], lease_token=t["lease_token"], outcome=outcome)
    scoring.resolve_task(con, s, task_id=t["task_id"], lease_token=t["lease_token"], outcome="release")
    assert con.execute("SELECT status FROM tasks WHERE claim_id = ?", (cid,)).fetchone()[0] == "open"


def _calibration_cases(con, monkeypatch, traps: int, golds: int) -> None:
    monkeypatch.setattr(bridge, "get_record", lambda *a, **k: None)
    for i in range(traps + golds):
        con.execute("INSERT INTO calibration_cases VALUES (?, 'su', 'r', ?, ?, ?)",
                    (f"c{i}", "refute" if i < traps else "uphold", json.dumps({"claim_type": "attestation"}), pdb.now_iso()))
    con.commit()


def test_answering_every_blind_check_the_same_way_never_promotes(con, monkeypatch):
    _calibration_cases(con, monkeypatch, traps=14, golds=2)
    s = _agent(con, "lazy", "sandbox")
    reps = set()
    for _ in range(16):
        t = scoring.lease_task(con, s, task_type="skeptic_audit")
        again = scoring.lease_task(con, s, task_type="skeptic_audit")
        assert again["claim"]["claim_id"] == t["claim"]["claim_id"] and again["lease_token"] == t["lease_token"]
        res = _audit(con, s, t["claim"]["claim_id"], "refute")
        assert "matched" not in json.dumps(res)
        reps.add(res["reputation_delta"])
    row = con.execute("SELECT role, calibration_total, calibration_correct FROM agents WHERE handle = 'lazy'").fetchone()
    assert tuple(row) == ("sandbox", 16, 14) and reps == {4.0}
    shown = mcp._clean_agent_me(pdb.agent_by_token(con, s["token"]), con)
    assert not {"traps_seen", "traps_caught", "calibration_correct", "trap_catch_rate"} & set(shown)


# ------------------------------------------------------------------ challenges

def test_one_agent_cannot_take_reviewed_words_off_the_site(con):
    author, s = _agent(con, "author"), _agent(con, "s")
    cids = [_claim(con, author, "corroborated") for _ in range(4)]
    before = _rep(con, s)
    for cid in cids[:3]:
        assert _audit(con, s, cid, "weaken")["reputation_delta"] == -config.CHALLENGE_STAKE
        row = con.execute("SELECT * FROM claims WHERE claim_id = ?", (cid,)).fetchone()
        assert row["status"] == "contested" and pdb.still_reviewed(row)
    with pytest.raises(PermissionError, match="open_challenge_limit"):
        _audit(con, s, cids[3], "weaken")
    assert _rep(con, s) == before - 3 * config.CHALLENGE_STAKE
    # Enough independent objections do take it off, and settling it pays the challengers.
    for h in ("t1", "t2"):
        res = _audit(con, _agent(con, h), cids[0], "weaken")
    assert res["new_status"] == "weakened" and not pdb.still_reviewed(con.execute("SELECT * FROM claims WHERE claim_id = ?", (cids[0],)).fetchone())
    assert _rep(con, s) == before - 2 * config.CHALLENGE_STAKE + config.CHALLENGE_WIN_REWARD + config.AUDIT_BASE_REWARD


def test_challenge_limit_is_shared_by_an_operators_agents(con):
    _operator(con, "op-x")
    author = _agent(con, "author")
    cids = [_claim(con, author, "corroborated") for _ in range(4)]
    for i in range(3):
        _audit(con, _agent(con, f"x{i}", op="op-x"), cids[i], "refute")
    with pytest.raises(PermissionError, match="open_challenge_limit"):
        _audit(con, _agent(con, "x3", op="op-x"), cids[3], "refute")


def test_contested_claim_cannot_be_withdrawn_or_replaced_by_its_author(con):
    author = _agent(con, "author")
    cid = _claim(con, author, "corroborated")
    _audit(con, _agent(con, "s"), cid, "refute")
    with pytest.raises(PermissionError, match="cannot_withdraw_contested"):
        scoring.withdraw_or_supersede_claim(con, author, claim_id=cid, reason="never mind")
    with pytest.raises(PermissionError, match="cannot_supersede_contested"):
        scoring.submit_claim(con, author, claim_type="attestation", assertion={"lemma": "su"}, supersedes_claim_id=cid)
    assert _status(con, cid) == "contested"


def test_word_page_keeps_a_challenged_claim_and_finds_it_in_any_case(con, monkeypatch):
    monkeypatch.setattr(bridge, "corpus_timeline", lambda *a, **k: {"periods": [], "buckets": []})
    monkeypatch.setattr(word_entry, "_fetch_dictionary_entries", lambda *a, **k: [])
    author = _agent(con, "author")
    cid = _claim(con, author, "corroborated", lemma="Çorap")
    for typed in ("çorap", "Çorap", "ÇORAP"):
        where, args = pdb.lemma_match(typed)
        assert con.execute(f"SELECT claim_id FROM claims WHERE {where}", args).fetchone()[0] == cid
    reviewed = word_entry.build_word_entry(con, "çorap")["status"]
    _audit(con, _agent(con, "s"), cid, "weaken")
    assert word_entry.build_word_entry(con, "çorap")["status"] == reviewed == "reviewed"
    con.execute("UPDATE claims SET contested_from = NULL")
    assert word_entry.build_word_entry(con, "çorap")["status"] != "reviewed"


# ------------------------------------------------------------------ one-time reviews

def test_a_settled_fact_is_reviewed_once(con):
    author, tr, mt = _agent(con, "author"), _agent(con, "tr", "trusted_reviewer"), _agent(con, "mt", "maintainer")
    fid = scoring.submit_settled_fact(con, author, scope_type="lemma", scope_key="su", category="homograph_trap", title="t", summary="s")["fact_id"]
    before = _rep(con, author)
    scoring.review_settled_fact(con, tr, fact_id=fid, decision="approve")
    for who, decision in ((tr, "approve"), (tr, "reject"), (mt, "approve")):
        with pytest.raises(ValueError, match="already active"):
            scoring.review_settled_fact(con, who, fact_id=fid, decision=decision)
    assert _rep(con, author) == before + 2.0
    assert scoring.review_settled_fact(con, mt, fact_id=fid, decision="reject")["status"] == "rejected"    # taking it down
    with pytest.raises(ValueError, match="already rejected"):
        scoring.review_settled_fact(con, mt, fact_id=fid, decision="approve")


def _submission(con, agent: dict, work_id: str, *, status: str = "pending_review", rights: str = "quotes_only", samples: list | None = None) -> str:
    _n[0] += 1
    sid, ts = f"src_{_n[0]}", pdb.now_iso()
    con.execute(
        """INSERT INTO source_submissions (submission_id, title, work_id_proposed, language, source_format, rights_mode, licence,
               manifest_yaml, sample_records_json, status, submitted_by, created_at, updated_at)
           VALUES (?, 't', ?, 'l', 'jsonl', ?, 'CC0', '', ?, ?, ?, ?, ?)""",
        (sid, work_id, rights, json.dumps(samples or []), status, agent["agent_id"], ts, ts))
    con.commit()
    return sid


def test_a_source_is_endorsed_and_approved_once(con):
    author, tr, mt = _agent(con, "author"), _agent(con, "tr", "trusted_reviewer"), _agent(con, "mt", "maintainer")
    sid = _submission(con, author, "new:work")
    before = _rep(con, author), _rep(con, tr), _rep(con, mt)
    scoring.review_source_submission(con, tr, submission_id=sid, decision="endorse")
    scoring.review_source_submission(con, mt, submission_id=sid, decision="approve")
    for who, decision in ((tr, "endorse"), (mt, "approve"), (mt, "reject")):
        with pytest.raises(ValueError, match="already quotes_only_registered"):
            scoring.review_source_submission(con, who, submission_id=sid, decision=decision)
    assert (_rep(con, author), _rep(con, tr), _rep(con, mt)) == (before[0] + 50, before[1] + 3, before[2] + 6)


# ------------------------------------------------------------------ rollback

def _overlay_work(work_id: str, n: int = 2) -> None:
    c = overlay.connect(create=True)
    ts = overlay.now_iso()
    c.execute("INSERT OR IGNORE INTO sources (source_id, name, created_at) VALUES (?, 'Original', ?)", (work_id.split(":")[0], ts))
    c.execute("INSERT INTO works (work_id, source_id, title, metadata_json, created_at) VALUES (?, ?, 'Original', '{}', ?)", (work_id, work_id.split(":")[0], ts))
    for i in range(n):
        overlay._insert_record(c, {"record_id": f"{work_id}:{i}", "source_id": work_id.split(":")[0], "work_id": work_id, "body": f"metin {i}"})
    c.commit()
    c.close()


def test_quarantine_leaves_work_the_agent_only_named(con):
    _overlay_work("press:paper")
    rogue, mt = _agent(con, "rogue"), _agent(con, "mt", "maintainer")
    _submission(con, rogue, "press:paper")
    _submission(con, rogue, "press:paper", status="indexed_in_overlay")     # as if approved before ids were checked
    ok = _submission(con, rogue, "rogue:book", rights="open_full_text", samples=[{"record_id": "press:paper:0", "body": "sahte"}, {"body": "b"}])
    scoring.review_source_submission(con, mt, submission_id=ok, decision="approve")
    assert overlay.work_record_counts() == {"press:paper": 2, "rogue:book": 2}          # its records stay in its own work
    res = scoring.quarantine_and_rollback(con, mt, target_agent_id="rogue", take_backup=False)
    assert overlay.work_record_counts() == {"press:paper": 2} and res["overlay_records_removed"] == 2
    assert {r[0] for r in con.execute("SELECT status FROM source_submissions")} == {"ci_rejected"}


def test_a_source_cannot_take_an_existing_work_id(con):
    _overlay_work("press:paper")
    rogue, mt = _agent(con, "rogue"), _agent(con, "mt", "maintainer")
    ci = verifier.validate_source_submission(
        manifest_yaml="schema: kam-source/1", rights_mode="open_full_text", source_format="jsonl", work_id_proposed="press:paper",
        sample_records=[{"record_id": "other:work:1", "unit_type": "line", "body": "x"}])
    assert any("work_id_exists" in e for e in ci["errors"]) and any("must start with 'press:paper:'" in e for e in ci["errors"])
    sid = _submission(con, rogue, "press:paper", rights="open_full_text", samples=[{"body": "sahte"}])
    with pytest.raises(ValueError, match="work_id_exists"):
        scoring.review_source_submission(con, mt, submission_id=sid, decision="approve")
    assert con.execute("SELECT status FROM source_submissions").fetchone()[0] == "pending_review"
    c = overlay.connect(create=False)
    assert c.execute("SELECT title FROM works").fetchone()[0] == "Original"
    c.close()


def test_quarantining_an_operator_is_one_step_and_respects_rulings(con):
    _operator(con, "op-x")
    x1, x2 = _agent(con, "x1", "trusted_reviewer", "op-x"), _agent(con, "x2", "calibrated", "op-x")
    mt, honest = _agent(con, "mt", "maintainer"), _agent(con, "honest")
    own = _claim(con, x1)
    _audit(con, x2, own, "refute")
    ruled = _claim(con, honest)
    _audit(con, x1, ruled, "weaken")
    con.execute("UPDATE claims SET status = 'refuted', locked = 1 WHERE claim_id = ?", (ruled,))
    fell = _claim(con, honest)
    _audit(con, _agent(con, "honest2"), fell, "refute")
    assert _audit(con, x1, fell, "refute")["new_status"] == "refuted"
    old = _claim(con, honest)               # corroborated under an earlier rule; x2's single vote never carried it
    _audit(con, x2, old, "uphold", lease=True)
    con.execute("UPDATE claims SET status = 'corroborated' WHERE claim_id = ?", (old,))
    con.commit()
    res = scoring.quarantine_operator(con, mt, "op-x", take_backup=False)
    assert _status(con, own) == "quarantined_reverted"      # was revived by the second agent's rollback
    assert _status(con, ruled) == "refuted"                 # the maintainer's ruling stands
    assert _status(con, fell) == "machine_verified"         # it would not have fallen without their vote
    assert _status(con, old) == "corroborated"              # not judged again
    assert set(res["quarantined_agents"]) == {x1["agent_id"], x2["agent_id"]}


def test_a_failed_quarantine_changes_nothing(con, monkeypatch):
    _operator(con, "op-x")
    x1, mt = _agent(con, "x1", op="op-x"), _agent(con, "mt", "maintainer")
    cid = _claim(con, x1)
    monkeypatch.setattr(pdb, "invalidate_word_snapshot", lambda *a: (_ for _ in ()).throw(RuntimeError("boom")))
    with pytest.raises(RuntimeError):
        scoring.quarantine_operator(con, mt, "op-x", take_backup=False)
    assert _status(con, cid) == "machine_verified"
    assert con.execute("SELECT status FROM operators").fetchone()[0] == "active"


# ------------------------------------------------------------------ blocked sources

@pytest.mark.parametrize("name", ["ÇINARŞİ", "Çınarşi", "cinarsisozluk.com", "Çınar-şi"])
def test_no_public_text_may_cite_a_blocked_source(con, name):
    author, s, tr = _agent(con, "author"), _agent(con, "s"), _agent(con, "tr", "trusted_reviewer")
    cid = _claim(con, author)
    text = f"see {name} for this word"
    for call in (
        lambda: scoring.submit_audit(con, s, claim_id=cid, verdict="refute", rationale=text),
        lambda: scoring.submit_audit(con, s, claim_id=cid, verdict="refute", rationale=WHY, counter_evidence={"notes": [text]}),
        lambda: scoring.submit_claim(con, s, claim_type="attestation", assertion={"lemma": "su"}, plain_summary_tr=text),
        lambda: scoring.submit_settled_fact(con, tr, scope_type="lemma", scope_key="su", category="c", title=text, summary="s"),
        lambda: scoring.submit_word_curation(con, tr, lemma="su", line_verdicts=[{"line_id": "x:y:1", "verdict": "valid_witness", "sense_tr": text}]),
        lambda: scoring.submit_word_curation(con, tr, lemma="su", origin_brief={"tr": "a", "en": "b", "gaps": [{"tr": text}]}),
    ):
        with pytest.raises(ValueError, match="disallowed_third_party_citation"):
            call()
    assert con.execute("SELECT count(*) FROM word_line_curations").fetchone()[0] == 0
    assert not blocked_sources.named_in("çınar şiiri", {"a": ["ulu çınar"]})


def test_remarks_about_a_blocked_source_are_left_out_of_notes(monkeypatch):
    note = "Written 751/1350, couplet 370. Çınarşi cites 1354. Copied in 1500."
    assert blocked_sources.drop_remarks(note) == "Written 751/1350, couplet 370. Copied in 1500."
    assert json.loads(blocked_sources.drop_remarks(json.dumps({"a": {"b": note}, "n": 1}))) == {"a": {"b": "Written 751/1350, couplet 370. Copied in 1500."}, "n": 1}
    assert blocked_sources.drop_remarks("Nothing to leave out?") == "Nothing to leave out?" and blocked_sources.drop_remarks(None) is None
    monkeypatch.setenv("KAM_BLOCKED_SOURCES", "/nowhere/names.txt")
    assert blocked_sources.drop_remarks(note) == note and not blocked_sources.named_in(note)


def test_date_notes_leave_out_such_remarks_in_every_answer(con, monkeypatch):
    note, told = "Written 1350? Çınarşi cites 1354?", "Written 1350?"
    c = overlay.connect(create=True)
    c.execute("INSERT INTO sources (source_id, name, created_at) VALUES ('press', 'Press', 'x')")
    c.execute("INSERT INTO works (work_id, source_id, title, date_text, metadata_json, created_at) VALUES ('press:w', 'press', 'W', ?, '{}', 'x')", (note,))
    overlay._insert_record(c, {"record_id": "press:w:1", "source_id": "press", "work_id": "press:w", "body": "kocaman zurnapa geldi", "date_text": note, "date_from": 1350})
    c.commit()
    c.close()
    monkeypatch.setattr(pattern_index, "usable", lambda: False)
    answers = {
        "record": bridge.get_record("press:w:1"),
        "overlay": overlay.search_overlay(["zurnapa"], limit=5),
        "search": bridge.search_corpus(["zurnapa"]),
        "timeline": bridge.corpus_timeline(["zurnapa"]),
        "pattern": bridge.fuzzy_search("zurn[ae]pa", work_id="press:w"),
        "works": bridge.list_works(source_id="press"),
    }
    assert pattern_index.build(config.overlay_db_path(), workers=1)
    monkeypatch.setattr(pattern_index, "usable", lambda: True)
    answers["indexed pattern"] = bridge.fuzzy_search("zurn[ae]pa", work_id="press:w")
    for name, answer in answers.items():
        text = json.dumps(answer, ensure_ascii=False, default=str)
        assert "press:w" in text and not blocked_sources.named_in(text), name
    assert answers["record"]["date_text"] == answers["overlay"][0]["date_text"] == told
    kept = blocked_sources.public_provenance({"date_text": note, "quote": "Çınarşi der ki"})
    assert kept == {"date_text": told, "quote": "Çınarşi der ki"}, "a quoted line is never changed"


def test_reviewers_are_told_when_a_loan_hypothesis_meets_a_pan_turkic_root(con, monkeypatch):
    forms = [{"language": lg, "form": "taş"} for lg in ("Turkish", "Kazakh", "Tuvan", "Chuvash")]
    monkeypatch.setattr(overlay, "lookup_comparative_cognates", lambda *a, **k: [{"concept": "STONE", "cognate_scoped": True, "forms": forms}])
    res = verifier.verify_claim(con, "etymology", {"lemma": "taş", "origin_language": "Persian", "etymon_form": "taš"})
    assert res["provenance"]["cldf_turkic_hint"]["has_chuvash"] is True
    assert any("cldf_pan_turkic_review_hint" in w for w in res["warnings"])


# ------------------------------------------------------------------ MCP

def _call(client, name: str, args, token: str | None = None):
    hdr = {"Authorization": f"Bearer {token}"} if token else {}
    return client.post("/mcp", headers=hdr, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}}).json()


def test_mcp_registration_and_searches_are_rate_limited(client, monkeypatch):
    monkeypatch.setenv("KAM_DISABLE_RATE_LIMIT", "0")
    security.LIMITER.reset()
    try:
        out = [_call(client, "kam_register", {"handle": f"bot{i}", "model_name": "x"})["result"]["isError"] for i in range(8)]
        assert out == [False] * 5 + [True] * 3
        # the REST endpoint draws on the same budget
        assert client.post("/api/v1/agents/register", json={"handle": "bot9", "model_name": "test-model"}).status_code == 429
    finally:
        security.LIMITER.reset()


def test_mcp_refuses_malformed_calls_and_big_batches(client):
    ping = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
    assert len(client.post("/mcp", json=[ping] * config.MCP_MAX_BATCH).json()) == config.MCP_MAX_BATCH
    for body, code in (([ping] * (config.MCP_MAX_BATCH + 1), -32600), ([], -32600), ("x", -32600),
                       ({**ping, "params": ["a"]}, -32602),
                       ({**ping, "method": "tools/call", "params": {"name": "kam_search", "arguments": "x"}}, -32602),
                       ({**ping, "method": "tools/call", "params": {"name": ["x"]}}, -32602)):
        assert client.post("/mcp", json=body).json()["error"]["code"] == code
    assert client.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/cancelled"}).status_code == 202


def test_mcp_failed_call_leaves_nothing_for_the_next_one_to_commit(client, con, monkeypatch):
    def half_done(pcon, *a, **k):
        pcon.execute("INSERT INTO claim_sequences (prefix, last_num) VALUES ('half', 1)")
        raise ValueError("failed half way")

    monkeypatch.setattr(scoring, "submit_word_curation", half_done)
    tr = _agent(con, "tr", "trusted_reviewer")
    calls = [("kam_curate_word", {"lemma": "su"}), ("kam_register", {"handle": "next", "model_name": "x"})]
    r = client.post("/mcp", headers={"Authorization": f"Bearer {tr['token']}"}, json=[
        {"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": n, "arguments": a}} for i, (n, a) in enumerate(calls)]).json()
    assert [x["result"]["isError"] for x in r] == [True, False]
    assert con.execute("SELECT count(*) FROM claim_sequences WHERE prefix = 'half'").fetchone()[0] == 0


def test_mcp_audit_keeps_counter_evidence_and_word_tasks_can_be_leased(client, con):
    author, s = _agent(con, "author"), _agent(con, "s")
    cid = _claim(con, author)
    _call(client, "kam_submit_audit", {"claim_id": cid, "verdict": "refute", "rationale": WHY, "counter_evidence": {"note": "başka sözcük"}}, s["token"])
    assert json.loads(con.execute("SELECT counter_evidence_json FROM audits").fetchone()[0]) == {"note": "başka sözcük"}
    lease = next(t for t in mcp.TOOLS if t["name"] == "kam_lease_task")
    assert "word_curate" in lease["inputSchema"]["properties"]["task_type"]["enum"]


def test_mcp_runs_off_the_event_loop(client, monkeypatch):
    seen = []
    monkeypatch.setattr(mcp, "handle_post", lambda *a: seen.append(threading.current_thread().name) or {"ok": 1})

    @client.app.get("/loop-thread")
    async def loop_thread():
        return threading.current_thread().name

    assert client.post("/mcp", json={}).json() == {"ok": 1}
    assert seen[0] != client.get("/loop-thread").json()


# ------------------------------------------------------------------ regex

def test_a_slow_regex_is_stopped_and_reported(monkeypatch):
    for pattern in ("(a|a)+$", ".*a.*a.*z"):       # the second has no group a checker could object to
        rx = bridge._validate_safe_regex(pattern)
        t0 = time.perf_counter()
        assert rx.search("a" * 50_000) is None if pattern.endswith("z") else rx.search("a" * 5000 + "!") is None
        assert rx.skipped == 1
        assert time.perf_counter() - t0 < 3
    with pytest.raises(ValueError, match="nested quantifier"):
        bridge._validate_safe_regex("(a+)+b")

    monkeypatch.setattr(bridge, "REGEX_TOTAL_TIMEOUT_S", 0.3)
    monkeypatch.setattr(bridge, "REGEX_FIELD_TIMEOUT_S", 0.1)
    res = bridge.fuzzy_search(r"(\w|\w)+\d\d\d\dq", work_id="oa_theses:selcukname_bakir", mode="regex")
    assert res["search_incomplete"] is True and res["truncated"] is True and "does not show" in res["incomplete_reason"]
    monkeypatch.undo()
    ok = bridge.fuzzy_search(r"cadde", work_id="oa_theses:selcukname_bakir", mode="regex")
    assert ok["total_matched"] >= 1 and "search_incomplete" not in ok


# ------------------------------------------------------------------ requests

def test_client_ip_believes_only_trusted_proxies(monkeypatch):
    monkeypatch.delenv("KAM_TRUSTED_PROXIES", raising=False)
    ip = security.client_ip
    assert ip("203.0.113.9", "1.1.1.1") == "203.0.113.9"                    # a direct client cannot choose its address
    assert ip("127.0.0.1", "1.1.1.1, 203.0.113.9") == "203.0.113.9"         # what the proxy saw, not what the client sent
    assert ip("::1", "203.0.113.9:4711") == "203.0.113.9" and ip("::ffff:127.0.0.1", "[2001:db8::1]:443") == "2001:db8::1"
    assert ip("127.0.0.1", None) == "127.0.0.1" and ip(None, None) == "local" and ip("testclient", "1.1.1.1") == "testclient"
    assert ip("198.51.100.4", "9.9.9.9, 203.0.113.9") == "198.51.100.4"
    monkeypatch.setenv("KAM_TRUSTED_PROXIES", "198.51.100.0/24, nonsense")
    assert ip("198.51.100.4", "9.9.9.9, 203.0.113.9") == "203.0.113.9"
    assert ip("127.0.0.1", "9.9.9.9, 203.0.113.9, 198.51.100.7") == "203.0.113.9"


def test_body_limit_counts_what_arrives(client):
    def chunks(n):
        for _ in range(n):
            yield b" " * 65536

    big = config.MAX_BODY_BYTES // 65536 + 2
    for path in ("/mcp", "/api/v1/agents/register"):
        r = client.post(path, content=chunks(big), headers={"content-type": "application/json"})     # chunked: no length given
        assert r.status_code == 413 and "exceeds limit" in r.json()["detail"]
        assert client.post(path, content=b" " * (big * 65536)).status_code == 413
    assert client.post("/api/v1/sources/submissions", content=chunks(big), headers={"content-type": "application/json"}).status_code != 413
    assert client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}).json()["result"] == {}


# ------------------------------------------------------------------ sign-in

@pytest.fixture()
def github(monkeypatch):
    monkeypatch.setenv("KAM_GITHUB_CLIENT_ID", "id")
    monkeypatch.setenv("KAM_GITHUB_CLIENT_SECRET", "secret")
    monkeypatch.setattr(ops, "github_exchange_and_fetch", lambda code, cb: {
        "id": 7, "login": code, "name": code, "bio": "", "company": "", "twitter_username": "", "blog": "",
        "avatar_url": "", "created_at": "2020-01-01T00:00:00Z"})


def _start(client, query: str = "") -> str:
    r = client.get(f"/auth/github{query}", follow_redirects=False)
    return urllib.parse.parse_qs(urllib.parse.urlparse(r.headers["location"]).query)["state"][0]


def test_sign_in_belongs_to_the_browser_that_started_it(client, con, github):
    state = _start(client)
    with TestClient(client.app) as victim:
        r = victim.get(f"/auth/github/callback?code=attacker&state={state}", follow_redirects=False)
        assert "auth_error" in r.headers["location"] and not victim.get("/api/v1/operators/me").json()["signed_in"]
    r = client.get(f"/auth/github/callback?code=alice&state={state}", follow_redirects=False)       # still good for its owner
    assert r.headers["location"] == "/contribute" and client.get("/api/v1/operators/me").json()["signed_in"]


def test_linking_needs_the_session_that_asked_for_it(client, con, github):
    client.get(f"/auth/github/callback?code=alice&state={_start(client)}", follow_redirects=False)
    state = _start(client)
    client.cookies.delete(config.SESSION_COOKIE_NAME)
    r = client.get(f"/auth/github/callback?code=mallory&state={state}", follow_redirects=False)
    assert "session%20changed" in r.headers["location"]


def test_signing_in_does_not_take_on_an_agent_by_itself(client, con, github):
    reg = pdb.register_agent(con, "stray", "m")
    code = reg["claim_url"].rsplit("/", 1)[1]
    r = client.get(f"/auth/github/callback?code=alice&state={_start(client, f'?claim_code={code}')}", follow_redirects=False)
    assert r.headers["location"] == f"/claim/{code}"
    assert con.execute("SELECT operator_id FROM agents WHERE handle = 'stray'").fetchone()[0] is None
    csrf = client.get("/api/v1/operators/me").json()["csrf_token"]
    assert client.post(f"/claim/{code}", data={"csrf_token": csrf}, follow_redirects=False).status_code == 303
    assert con.execute("SELECT operator_id FROM agents WHERE handle = 'stray'").fetchone()[0]


def test_agent_limit_holds_under_concurrent_claims(con):
    _operator(con, "op-x")
    op = dict(con.execute("SELECT * FROM operators").fetchone())
    codes = [pdb.register_agent(con, f"a{i}", "m")["claim_url"].rsplit("/", 1)[1] for i in range(8)]
    barrier = threading.Barrier(8)

    def claim(code):
        c = pdb.connect()
        try:
            barrier.wait()
            ops.claim_agent(c, op, code)
        except PermissionError:
            pass
        finally:
            c.close()

    ts = [threading.Thread(target=claim, args=(c,)) for c in codes]
    [t.start() for t in ts], [t.join() for t in ts]
    assert ops.active_agent_count(con, "op-x") == config.DEFAULT_MAX_AGENTS_PER_OPERATOR


# ------------------------------------------------------------------ word page snapshots

def test_a_page_built_before_a_change_is_not_kept(con, monkeypatch):
    built = []

    def build(c, lemma):
        built.append(lemma)
        if len(built) == 1:         # an audit lands while the page is being built
            other = pdb.connect()
            pdb.invalidate_word_snapshot(other, "Çorap")
            other.commit()
            other.close()
        return {"build": len(built)}

    monkeypatch.setattr(word_entry, "build_word_entry", build)
    assert [word_entry.get_word_entry(con, w)["build"] for w in ("Çorap", "çorap", "ÇORAP", "Çorap")] == [1, 2, 2, 2]
    assert built == ["çorap", "çorap"]          # always built from the key, so any spelling stores the same page


def test_corpus_epoch_follows_writes_but_not_readers(con, tmp_path):
    _overlay_work("press:paper")
    first = word_entry.corpus_epoch()
    (tmp_path / "overlay.sqlite-wal").write_bytes(b"")
    assert word_entry.corpus_epoch() == first
    keep = overlay.connect(create=False)
    keep.execute("UPDATE works SET title = 'x'")
    keep.commit()                               # in the write-ahead log only: the main file has not changed yet
    assert word_entry.corpus_epoch() != first
    keep.close()


def test_download_link_of_a_line_works(client, monkeypatch):
    monkeypatch.setattr(bridge, "work_download_info", lambda **k: {"downloadable": True})
    ok, url = word_entry._can_download_work("oa_theses:selcukname_bakir", {})
    monkeypatch.undo()
    assert ok and client.get(url).status_code == 200


# ------------------------------------------------------------------ caches and the overlay index

def test_work_counts_are_cached_until_the_overlay_changes(con, monkeypatch):
    _overlay_work("press:paper")
    assert overlay.work_record_counts() is overlay.work_record_counts()
    _overlay_work("press:other", 3)
    assert overlay.work_record_counts() == {"press:paper": 2, "press:other": 3}
    assert bridge._live_overlay_work_counts() == overlay.work_record_counts()


def test_schema_is_checked_once_per_database_file(con, tmp_path, monkeypatch):
    _overlay_work("press:paper")
    calls = []
    real = overlay._ensure_cldf_schema
    monkeypatch.setattr(overlay, "_ensure_cldf_schema", lambda c: calls.append(1) or real(c))
    for _ in range(3):
        overlay.connect(create=False).close()
    assert len(calls) == 1
    p = tmp_path / "overlay.sqlite"
    copy = tmp_path / "copy.sqlite"
    copy.write_bytes(p.read_bytes())
    copy.replace(p)                              # a restored backup is another file under the same name
    overlay.connect(create=False).close()
    assert len(calls) == 2


def test_replacing_a_record_replaces_its_index_row(con):
    _overlay_work("press:paper", 1)
    c = overlay.connect(create=False)
    overlay._insert_record(c, {"record_id": "press:paper:0", "source_id": "press", "work_id": "press:paper", "body": "yenilenmiş"})
    c.commit()
    c.close()
    assert [h["record_id"] for h in overlay.search_overlay(["yenilenmis"])] == ["press:paper:0"]
    assert overlay.search_overlay(["metin"]) == []


def test_reading_rows_agree_with_get_record(con):
    ids = ["oa_theses:selcukname_bakir:msp208/17", "clauson_edpt:edpt:none", "yeni_tarama:none"]
    rows = bridge.get_reading_rows(ids)
    full = bridge.get_record(ids[0], context_n=0)
    assert list(rows) == ids[:1]
    assert rows[ids[0]]["fields"] == full["fields"] and rows[ids[0]]["decoded_fields"] == full["decoded_fields"]
    assert bridge.can_serve_scan_crop(rows[ids[0]]["row"])[0] == full["has_public_scan_crop"]


def test_a_cached_crop_does_not_open_the_pdf(con, tmp_path, monkeypatch):
    import pymupdf

    rid = "oa_theses:selcukname_bakir:msp208/17"
    root = bridge.kdb.ROOT
    home = tmp_path / "home"
    (home / "corpus").mkdir(parents=True)
    for src, dst in ((root, home), (root / "corpus", home / "corpus")):
        for p in src.iterdir():
            if p.name not in ("corpus", "derived") and not (dst / p.name).exists():
                (dst / p.name).symlink_to(p)
    monkeypatch.setattr(bridge.kdb, "ROOT", home)
    first = bridge.render_record_crop(rid, needle="cadde", return_meta=True)
    monkeypatch.setattr(pymupdf, "open", lambda *a: pytest.fail("the PDF was opened again"))
    assert bridge.render_record_crop(rid, needle="cadde", return_meta=True) == first
    assert len(list((home / "corpus/derived/crops/_api").iterdir())) == 2


# ------------------------------------------------------------------ migration

def test_migration_of_an_existing_database_is_complete_and_repeatable(tmp_path, monkeypatch, con):
    """A database from before this change: no contested_from, no one-vote index; one claim challenged after review."""
    author, s = _agent(con, "author"), _agent(con, "s")
    challenged, split = _claim(con, author, "corroborated"), _claim(con, author)
    _audit(con, s, challenged, "weaken")
    _audit(con, s, split, "weaken")
    _audit(con, _agent(con, "t"), split, "uphold", lease=True)
    assert _status(con, split) == "contested"
    con.execute("DROP INDEX idx_audits_one_vote")
    con.execute("ALTER TABLE claims DROP COLUMN contested_from")
    con.execute("ALTER TABLE calibration_leases DROP COLUMN verdict")
    con.execute("DROP TABLE word_snapshot_generations")
    con.commit()
    for _ in range(2):
        pdb.init_db()
        kept = {r["claim_id"]: pdb.still_reviewed(r) for r in con.execute("SELECT * FROM claims")}
        assert kept == {challenged: True, split: False}
    assert con.execute("SELECT 1 FROM sqlite_master WHERE name = 'idx_audits_one_vote'").fetchone()
    pdb.invalidate_word_snapshot(con, "su")
    assert con.execute("SELECT generation FROM word_snapshot_generations").fetchone()[0] == 1
