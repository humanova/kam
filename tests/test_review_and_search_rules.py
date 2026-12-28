"""Two reviewers per claim, the maintainer's exception until launch, blind checks that look like live claims, and
searches that ignore spelling differences and do not hide undated lines."""
from __future__ import annotations

import json
import sqlite3

import pytest

from kamplatform import corpus_bridge as bridge, db as pdb, scoring, seed, verifier
from tests.test_hardening import _agent, _audit, _claim, _operator, con  # noqa: F401  (con is a fixture)


def _status(con, cid):
    return con.execute("SELECT status FROM claims WHERE claim_id = ?", (cid,)).fetchone()[0]


def _badges(con, cid):
    return json.loads(con.execute("SELECT badges_json FROM claims WHERE claim_id = ?", (cid,)).fetchone()[0])


def _maintainers(con, *handles):
    _operator(con, "op-m")
    con.execute("UPDATE operators SET is_maintainer = 1, max_agents = 50 WHERE operator_id = 'op-m'")
    con.commit()
    return [_agent(con, h, "trusted_reviewer", "op-m") for h in handles]


# ------------------------------------------------------------------ two reviewers

@pytest.mark.parametrize("verdict,status", [("uphold", "corroborated"), ("refute", "refuted"), ("weaken", "weakened")])
def test_one_trusted_reviewer_does_not_settle_a_claim(con, verdict, status):
    cid = _claim(con, _agent(con, "author"))
    first = _audit(con, _agent(con, "r1", "trusted_reviewer"), cid, verdict)
    assert first["new_status"] == "machine_verified"
    assert (first["quorum_progress"]["reviewers"], first["quorum_progress"]["reviewers_needed"]) == (1, 2)
    assert con.execute("SELECT 1 FROM tasks WHERE claim_id = ? AND status = 'open'", (cid,)).fetchone()     # for the next one
    assert _audit(con, _agent(con, "r2", "trusted_reviewer"), cid, verdict)["new_status"] == status


def test_a_refute_and_a_weaken_settle_for_the_milder_one(con):
    cid = _claim(con, _agent(con, "author"))
    _audit(con, _agent(con, "r1", "trusted_reviewer"), cid, "refute")
    assert _audit(con, _agent(con, "r2", "trusted_reviewer"), cid, "weaken")["new_status"] == "weakened"


def _second_review(con):
    """A claim that one vote settled under the earlier rule, queued again; each reviewer takes it from the queue."""
    cid = _claim(con, _agent(con, "author"))
    _audit(con, _agent(con, "first", "trusted_reviewer"), cid, "uphold")
    con.execute("UPDATE claims SET status = 'corroborated' WHERE claim_id = ?", (cid,))
    con.execute("DELETE FROM tasks")
    con.commit()
    assert scoring.queue_second_reviews(con, _agent(con, "boss", "maintainer")) == [cid]
    assert scoring.one_review_claims(con) == [] and _status(con, cid) == "corroborated"
    return cid


def test_a_second_review_that_upholds_leaves_the_claim_corroborated(con):
    cid, r = _second_review(con), _agent(con, "r", "trusted_reviewer")
    task = scoring.lease_task(con, r, task_type="skeptic_audit")
    assert task["claim"]["status"] == "machine_verified" and "second_review" not in json.dumps(task)    # not told of the first
    res = _audit(con, r, cid, "uphold", task_id=task["task_id"], lease_token=task["lease_token"])
    assert res["new_status"] == "corroborated" and res["quorum_progress"]["reviewers"] == 2
    assert not con.execute("SELECT 1 FROM tasks WHERE status IN ('open', 'leased')").fetchone()


@pytest.mark.parametrize("name_the_task", [True, False])
def test_an_objection_in_a_second_review_costs_nothing(con, name_the_task):
    cid, r = _second_review(con), _agent(con, "r", "trusted_reviewer")
    task = scoring.lease_task(con, r, task_type="skeptic_audit")
    kw = {"task_id": task["task_id"], "lease_token": task["lease_token"]} if name_the_task else {}
    res = _audit(con, r, cid, "refute", is_challenge=True, **kw)
    assert res["new_status"] == "contested" and res["reputation_delta"] > 0
    assert con.execute("SELECT sum(stake) FROM audits").fetchone()[0] == 0
    left = con.execute("SELECT payload_json FROM tasks WHERE status IN ('open', 'leased')").fetchall()
    assert len(left) == 1 and json.loads(left[0][0])["contested"]


def test_an_objection_outside_the_queue_is_still_a_staked_challenge(con):
    cid = _second_review(con)
    res = _audit(con, _agent(con, "r", "trusted_reviewer"), cid, "refute")
    assert res["new_status"] == "contested" and res["reputation_delta"] < 0
    left = con.execute("SELECT payload_json FROM tasks WHERE status = 'open'").fetchall()
    assert [json.loads(x[0]).get("contested") for x in left] == [True]


def test_three_calibrated_accounts_do_not_overturn_two(con):
    cid = _claim(con, _agent(con, "author"))
    for h in ("u1", "u2"):
        up = _audit(con, _agent(con, h), cid, "uphold", lease=True)
    assert up["new_status"] == "corroborated" and up["quorum_progress"]["uphold_weight"] == 2.0
    for h in ("d1", "d2", "d3"):
        assert _audit(con, _agent(con, h), cid, "refute", is_challenge=True)["new_status"] == "contested"


# ------------------------------------------------------------------ the maintainer's exception

def test_the_maintainers_agents_review_each_other_only_while_the_setting_is_on(con, monkeypatch):
    author, r1, r2 = _maintainers(con, "m0", "m1", "m2")
    cid = _claim(con, author)
    monkeypatch.delenv("KAM_MAINTAINER_SELF_REVIEW", raising=False)
    assert _audit(con, r1, cid, "uphold")["advisory_reason"] == "same_operator_self_audit"
    assert scoring.lease_task(con, r2, task_type="skeptic_audit") is None

    monkeypatch.setenv("KAM_MAINTAINER_SELF_REVIEW", "1")
    cid = _claim(con, author)
    assert scoring.lease_task(con, _agent(con, "m3", "trusted_reviewer", "op-m"), task_type="skeptic_audit")
    assert _audit(con, r1, cid, "uphold")["new_status"] == "machine_verified"
    assert _audit(con, r2, cid, "uphold")["new_status"] == "corroborated"
    assert "maintainer_agents_review" in _badges(con, cid) and "independent_audit" not in _badges(con, cid)


def test_nobody_else_gets_the_exception(con, monkeypatch):
    monkeypatch.setenv("KAM_MAINTAINER_SELF_REVIEW", "1")
    _operator(con, "op-x")
    author, r1 = (_agent(con, h, "trusted_reviewer", "op-x") for h in ("x0", "x1"))
    assert _audit(con, r1, _claim(con, author), "uphold")["advisory_reason"] == "same_operator_self_audit"


def test_at_launch_self_reviewed_claims_go_back_for_outside_review(con, monkeypatch):
    monkeypatch.setenv("KAM_MAINTAINER_SELF_REVIEW", "1")
    author, r1, r2 = _maintainers(con, "m0", "m1", "m2")
    own, outside = _claim(con, author), _claim(con, author)
    for cid, reviewers in ((own, (r1, r2)), (outside, (r1, _agent(con, "o1", "trusted_reviewer")))):
        for r in reviewers:
            _audit(con, r, cid, "uphold")
    assert [c["claim_id"] for c in scoring.self_reviewed_claims(con)] == [own]

    monkeypatch.setenv("KAM_MAINTAINER_SELF_REVIEW", "0")
    boss = _agent(con, "boss", "maintainer")
    assert scoring.reopen_self_reviewed_claims(con, boss) == [own]
    assert _status(con, own) == "machine_verified" and _status(con, outside) == "corroborated"
    assert _audit(con, _agent(con, "o2", "trusted_reviewer"), own, "uphold")["new_status"] == "machine_verified"    # starts anew
    assert _audit(con, _agent(con, "o3", "trusted_reviewer"), own, "uphold")["new_status"] == "corroborated"
    with pytest.raises(PermissionError):
        scoring.reopen_self_reviewed_claims(con, r1)


# ------------------------------------------------------------------ leases and blind checks

def test_no_review_is_handed_out_that_would_not_count(con):
    a, b = _agent(con, "a", "trusted_reviewer"), _agent(con, "b", "trusted_reviewer")
    for x, y in ((a, b), (b, a)):
        for _ in range(3):
            cid = _claim(con, y, "corroborated")
            con.execute("DELETE FROM tasks WHERE claim_id = ?", (cid,))
            con.execute(
                """INSERT INTO audits (audit_id, claim_id, agent_id, agent_model, agent_model_family, verdict, rationale,
                                       effective_weight, created_at) VALUES (?, ?, ?, 'm', 'f', 'uphold', 'r', 2, ?)""",
                (f"aud_{cid}", cid, x["agent_id"], pdb.now_iso()))
    con.commit()
    _claim(con, a)
    assert scoring.lease_task(con, b, task_type="skeptic_audit") is None
    assert scoring._count_eligible_live_audits(con, b) == 0
    theirs = _claim(con, _agent(con, "c"))
    assert scoring.lease_task(con, b, task_type="skeptic_audit")["claim"]["claim_id"] == theirs


def test_a_blind_check_is_answered_like_a_first_review(con):
    reviewer = _agent(con, "r", "trusted_reviewer")
    live = _audit(con, reviewer, _claim(con, _agent(con, "author")), "uphold")
    con.execute("INSERT INTO calibration_cases VALUES ('k', 'su', 'x:y:1', 'refute', ?, ?)",
                (json.dumps({"claim_type": "attestation", "holds_on": "copy", "assertion": {}}), pdb.now_iso()))
    con.execute(
        """INSERT INTO calibration_leases (synthetic_claim_id, case_id, agent_id, task_id, lease_token, completed, created_at)
           VALUES ('kam:att:7777', 'k', ?, 't', 'l', 0, ?)""", (reviewer["agent_id"], pdb.now_iso()))
    con.commit()
    check = _audit(con, reviewer, "kam:att:7777", "uphold")
    same = lambda r: {k: v for k, v in r.items() if k not in ("audit_id", "claim_id")}
    assert same(check) == same(live)


def test_a_blind_check_is_handed_out_like_a_live_claim(con):
    claim = {"claim_type": "attestation", "created_at": "2026-01-01T00:00:00+00:00", "provenance": {},
             "assertion": {"lemma": "salı", "form": "salı", "sense": "Tuesday"}}
    case = {"case_id": "k", "lemma": "salı", "record_id": None, "blind_claim_json": json.dumps(claim)}
    task = scoring._calibration_task(case, "kam:att:7777", "t", "l", "2026-12-20T12:00:00+00:00")
    assert "2026-12-19" <= task["claim"]["created_at"] < "2026-12-20T12:00"         # not the second all cases were stored in
    assert task == scoring._calibration_task(case, "kam:att:7777", "t", "l", "2026-12-20T12:00:00+00:00")
    assert "calibration" not in json.dumps(task)


def test_blind_checks_do_not_share_a_stock_sentence():
    words = [w for w in seed.CALIBRATION_MAP if w != "celeb"]
    assert set(words) == set(seed.BLIND_SENSES)
    for w in words:
        d = seed.blind_wording(w, w, f"bir {w} dahi")
        assert "roposed" not in json.dumps(d) and d["sense"] == seed.BLIND_SENSES[w]


# ------------------------------------------------------------------ search

def test_pattern_search_ignores_the_spelling_of_the_edition_but_says_so():
    hit = next(h for h in bridge.fuzzy_search(r"\bqïsγa", source_id="bitig")["hits"] if h["record_id"] == "bitig:oid27:10")
    assert hit["matched"] == "qïšγa" and hit["matched_via"] == "spelling_folded"        # quoted as the edition has it
    exact = bridge.fuzzy_search(r"\bqïšγa", source_id="bitig")["hits"][0]
    assert "matched_via" not in exact


@pytest.mark.parametrize("pattern,text,found", [
    (r"\bkagan\b", "türk qaγan", "qaγan"),
    (r"\bqa[γg]an\b", "türk kağan", "kağan"),
    (r"\bbaş\b", "bas geldi", None),                  # outside the runic editions ş and s are different letters
    (r"[^a]su\b", "ol asu", None),
    (r"\bt[ae]ŋri", "ten[gri] teŋri", "teŋri"),
])
def test_spelling_search(pattern, text, found):
    got = bridge.SpellingSearch(pattern)(text, "oa_theses")
    assert (got and got[0]) == found


def test_a_date_filter_reports_the_undated_lines_it_leaves_out():
    und = bridge.search_corpus(["at"], date_to=1000, limit=5)["undated_matches"]
    assert und["count"] >= 5 and any(e["record_id"].startswith("bitig:oid80:") for e in und["examples"])    # the Irk Bitig
    assert "undated_matches" not in bridge.search_corpus(["at"], limit=5)
    rx = bridge.fuzzy_search(r"\bat\b", source_id="bitig", date_to=800)
    assert rx["undated_matches"]["count"] >= 1 and all(h["date_from"] for h in rx["hits"])


def test_a_failed_search_for_earlier_lines_does_not_read_as_none(monkeypatch):
    def broken(*a, **k):
        raise RuntimeError("index missing")
    monkeypatch.setattr(verifier.bridge, "corpus_timeline", broken)
    out = verifier._find_earlier_corpus_candidates("su", 900)
    assert "index missing" in out["error"] and out["earlier"] == []


def test_earlier_lines_count_however_small_the_gap(monkeypatch):
    line = {"record_id": "a:b:1", "work_id": "a:b", "date_from": 1067, "context": "su"}
    late = {"undated": 4, "undated_examples": [{"record_id": "o:1"}], "earliest": []}
    monkeypatch.setattr(verifier.bridge, "corpus_timeline", lambda *a, **k: {"buckets": {
        "Old Uyghur": {"earliest": [line], "undated": 2, "undated_examples": [{"record_id": "u:1"}]}, "Ottoman": late}})
    out = verifier._find_earlier_corpus_candidates("su", 1069)
    assert [c["record_id"] for c in out["earlier"]] == ["a:b:1"]
    assert out["undated"] == 2                          # an undated Ottoman line cannot be older than 1069


def test_lines_already_judged_are_not_offered_again(monkeypatch):
    lines = [{"record_id": f"a:{w}:1", "work_id": f"a:{w}", "date_from": 1400, "context": "korsaŋ"} for w in ("b", "c", "d")]
    monkeypatch.setattr(verifier.bridge, "corpus_timeline", lambda *a, **k: {"buckets": {"Ottoman": {"earliest": lines}}})
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE word_line_curations (lemma_norm, record_id, verdict, reverted, effective_weight, is_maintainer_override, created_at)")
    for rid, verdict, weight in (("a:b:1", "reject_homograph", 2), ("a:c:1", "reject_homograph", 2), ("a:c:1", "valid_witness", 2), ("a:d:1", "reject_homograph", 0)):
        con.execute("INSERT INTO word_line_curations VALUES ('korsan', ?, ?, 0, ?, 0, '')", (rid, verdict, weight))
    out = verifier._find_earlier_corpus_candidates("korsan", 1520, pcon=con)
    assert [(c["record_id"], c["verdict"]) for c in out["judged"]] == [("a:b:1", "another word")]
    assert [c["record_id"] for c in out["earlier"]] == ["a:c:1", "a:d:1"]      # disputed, or judged by someone without a vote yet


# ------------------------------------------------------------------ every open question stays in the queue

def _open_reviews(con, cid):
    return con.execute(
        "SELECT payload_json FROM tasks WHERE claim_id = ? AND task_type = 'skeptic_audit' AND status = 'open'", (cid,)
    ).fetchall()


def _disputed(con, **cols):
    """A claim with one uphold and one refute, taken from the queue."""
    cid = _claim(con, _agent(con, "author"), **cols)
    _audit(con, _agent(con, "u1"), cid, "uphold", lease=True)
    assert _audit(con, _agent(con, "d1", "trusted_reviewer"), cid, "refute", lease=True)["new_status"] == "contested"
    return cid


def test_a_disputed_claim_stays_in_the_queue_until_it_is_settled(con):
    cid = _disputed(con)
    for h in ("u2", "u3"):
        r = _agent(con, h, "trusted_reviewer")
        task = scoring.lease_task(con, r, task_type="skeptic_audit")
        res = _audit(con, r, cid, "uphold", task_id=task["task_id"], lease_token=task["lease_token"])
        assert len(_open_reviews(con, cid)) == (1 if res["new_status"] == "contested" else 0)
    assert res["new_status"] == "corroborated"


def test_a_disputed_claim_that_dropped_out_of_the_queue_comes_back(con):
    cid = _disputed(con)
    con.execute("UPDATE claims SET provenance_json = ? WHERE claim_id = ?",
                (json.dumps({"visual_audit_required": True, "scan_clip": "0,0,1,1"}), cid))
    locked = _claim(con, _agent(con, "author2"), status="contested", locked=1)
    con.execute("DELETE FROM tasks")
    con.commit()
    task = scoring.lease_task(con, _agent(con, "r", "trusted_reviewer"), task_type="skeptic_audit")
    assert con.execute("SELECT claim_id FROM tasks").fetchall()[0][0] == cid and task["payload"]["scan_clip"] == "0,0,1,1"
    scoring.lease_task(con, _agent(con, "r2", "trusted_reviewer"), task_type="skeptic_audit")
    assert con.execute("SELECT count(*) FROM tasks").fetchone()[0] == 1 and not _open_reviews(con, locked)


def test_a_review_task_is_closed_only_by_a_review_of_its_claim(con):
    author, r = _agent(con, "author"), _agent(con, "r", "trusted_reviewer")
    a, b = _claim(con, author), _claim(con, author)
    task = scoring.lease_task(con, r, task_id=f"tsk_{a}")
    held = {"task_id": task["task_id"], "lease_token": task["lease_token"]}
    with pytest.raises(ValueError, match="task_is_for_another_claim"):
        _audit(con, r, b, "uphold", **held)
    assert not con.execute("SELECT 1 FROM audits").fetchone()
    assert not scoring.complete_task_if_matched(con, r["agent_id"], held["task_id"], held["lease_token"])     # nor by a new claim
    assert con.execute("SELECT status FROM tasks WHERE task_id = ?", (held["task_id"],)).fetchone()[0] == "leased"
    _audit(con, r, a, "uphold", **held)
    assert con.execute("SELECT status FROM tasks WHERE task_id = ?", (held["task_id"],)).fetchone()[0] == "completed"


def test_undoing_an_operators_votes_puts_the_claim_back_in_the_queue(con):
    _operator(con, "op-bad")
    cid = _claim(con, _agent(con, "author"))
    for h, op in (("good", None), ("bad", "op-bad")):
        _audit(con, _agent(con, h, "trusted_reviewer", op), cid, "uphold", lease=True)
    assert _status(con, cid) == "corroborated" and not _open_reviews(con, cid)
    scoring.quarantine_operator(con, _agent(con, "boss", "maintainer"), "op-bad")
    assert _status(con, cid) == "machine_verified"
    assert scoring.lease_task(con, _agent(con, "r", "trusted_reviewer"), task_type="skeptic_audit")["claim"]["claim_id"] == cid
