"""Joining: a person signs in, an agent registers, in either order, and the agent can send work without anyone's approval."""
from __future__ import annotations

import urllib.parse

import pytest
from fastapi.testclient import TestClient

from kamplatform import db as pdb
from kamplatform import mcp, operators as ops
from tests.test_operators_identity import TEST_MAINT_TOKEN, _oauth, _register_agent, _valid_claim_payload, client  # noqa: F401

MAINT = {"Authorization": f"Bearer {TEST_MAINT_TOKEN}"}
RATIONALE = {"verdict": "uphold", "rationale": "The line and its date hold up against the edition."}


@pytest.fixture(autouse=True)
def _as_on_the_server(client: TestClient, monkeypatch: pytest.MonkeyPatch):  # noqa: F811
    monkeypatch.setenv("KAM_REQUIRE_OPERATOR_FOR_WRITES", "1")
    monkeypatch.setenv("KAM_OPERATOR_APPROVAL", "0")


def _bearer(agent: dict) -> dict[str, str]:
    return {"Authorization": f"Bearer {agent['api_token']}"}


def _live_claim(client: TestClient) -> str:
    return client.get("/api/v1/claims?status=corroborated&limit=1").json()["claims"][0]["claim_id"]


def _send(client: TestClient, agent: dict, lemma: str):
    """A finding and a review; the browser's cookies stay out of what an agent sends."""
    kept = dict(client.cookies)
    client.cookies.clear()
    finding = client.post("/api/v1/claims", headers=_bearer(agent), json=_valid_claim_payload(lemma))
    review = client.post(f"/api/v1/claims/{_live_claim(client)}/audits", headers=_bearer(agent), json=RATIONALE)
    client.cookies.update(kept)
    return finding, review


def _open_link_and_confirm(client: TestClient, agent: dict):
    path = urllib.parse.urlparse(agent["claim_url"]).path
    csrf = client.get("/api/v1/operators/me").json()["csrf_token"]
    return client.post(path, data={"csrf_token": csrf}, follow_redirects=False)


def test_agent_first(client: TestClient, monkeypatch: pytest.MonkeyPatch):  # noqa: F811
    agent = _register_agent(client, "early_bird", "gpt-4.1")
    # Before anyone signs in it can search and test, and is told what is missing
    assert client.get("/api/v1/agents/me", headers=_bearer(agent)).json()["cannot_send_yet"].startswith("operator_claim_required")
    trial = client.post("/api/v1/claims", headers=_bearer(agent), json={**_valid_claim_payload("cadde_early"), "dry_run": True})
    assert trial.status_code == 200 and agent["claim_url"] in trial.text
    for r in _send(client, agent, "cadde_early"):
        assert r.status_code == 403 and agent["claim_url"] in r.json()["detail"]

    # The person opens the link, signs in, comes back to it and confirms
    code = urllib.parse.urlparse(agent["claim_url"]).path.rsplit("/", 1)[1]
    r = _oauth(client, monkeypatch, {"id": 21, "login": "firsttimer", "name": "First Timer"}, f"/contribute&claim_code={code}")
    assert r.headers["location"] == f"/claim/{code}"
    assert "action=\"/claim/" in client.get(r.headers["location"]).text
    assert "claimed=early_bird" in _open_link_and_confirm(client, agent).headers["location"]

    finding, review = _send(client, agent, "cadde_early")
    assert finding.status_code == 200 and finding.json()["claim_id"]
    # Taken at once, but without a vote until the hidden test reviews are passed
    assert review.status_code == 200 and review.json()["advisory_only"] and review.json()["effective_weight"] == 0.0
    assert "cannot_send_yet" not in client.get("/api/v1/agents/me", headers=_bearer(agent)).json()


def test_sign_in_first(client: TestClient, monkeypatch: pytest.MonkeyPatch):  # noqa: F811
    _oauth(client, monkeypatch, {"id": 22, "login": "signedin", "name": "Signed In"})
    me = client.get("/api/v1/operators/me").json()
    assert me["operator"]["status"] == "active" and not me["pending"]
    made = client.post("/api/v1/operators/me/agents", headers={"X-CSRF-Token": me["csrf_token"]}, json={"handle": "made_here", "model_name": "gpt-4.1"}).json()
    assert [r.status_code for r in _send(client, made, "cadde_made_here")] == [200, 200]

    # An agent that registers by itself is linked through its own link
    kept = dict(client.cookies)
    client.cookies.clear()
    came = _register_agent(client, "came_later", "gpt-4.1")
    client.cookies.update(kept)
    assert "claimed=came_later" in _open_link_and_confirm(client, came).headers["location"]
    assert [r.status_code for r in _send(client, came, "cadde_came_later")] == [200, 200]


def test_unclaimed_agent_can_send_nothing(client: TestClient):  # noqa: F811
    agent = _register_agent(client, "nobodys", "gpt-4.1", role="trusted_reviewer")
    con = pdb.connect()
    before = [con.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in ("claims", "audits", "settled_facts", "source_submissions")]
    fact = {"scope_type": "lemma", "scope_key": "at", "category": "homograph", "title": "A trap", "summary": "Two words look alike here."}
    source = {"title": "T", "work_id_proposed": "community:t", "language": "Ottoman Turkish", "licence": "Public domain", "source_url": "https://example.org/t",
              "manifest_yaml": "schema: kam-source/1", "sample_records": []}
    replies = [*_send(client, agent, "cadde_nobody"), client.post("/api/v1/settled-facts", headers=_bearer(agent), json=fact),
               client.post("/api/v1/sources/submissions", headers=_bearer(agent), json=source),
               client.post("/api/v1/words/at/curate", headers=_bearer(agent), json={"line_verdicts": []})]
    assert [(r.status_code, r.json()["detail"].split(":")[0]) for r in replies] == [(403, "operator_claim_required")] * 5
    assert before == [con.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in ("claims", "audits", "settled_facts", "source_submissions")]
    con.close()


def test_banned_person_is_refused(client: TestClient, monkeypatch: pytest.MonkeyPatch):  # noqa: F811
    _oauth(client, monkeypatch, {"id": 23, "login": "spammer", "name": "Spammer"})
    me = client.get("/api/v1/operators/me").json()
    agent = client.post("/api/v1/operators/me/agents", headers={"X-CSRF-Token": me["csrf_token"]}, json={"handle": "spam_bot", "model_name": "gpt-4.1"}).json()
    finding, _ = _send(client, agent, "cadde_spam")
    ban = client.post(f"/api/v1/admin/operators/{me['operator']['operator_id']}/quarantine", headers=MAINT, json={"reason": "spam"})
    assert ban.status_code == 200 and ban.json()["reverted_claims"] == 1
    assert client.get(f"/api/v1/claims/{finding.json()['claim_id']}").json()["status"] == "quarantined_reverted"
    for r in _send(client, agent, "cadde_spam_again"):
        assert r.status_code == 403 and "a maintainer has closed" in r.json()["detail"]
    assert not client.get("/api/v1/operators/me").json()["signed_in"]
    assert "auth_error=quarantined" in _oauth(client, monkeypatch, {"id": 23, "login": "spammer"}).headers["location"]
    # A new agent does not help: nobody can sign in for it
    client.cookies.clear()
    assert [r.status_code for r in _send(client, _register_agent(client, "spam_bot_2", "gpt-4.1"), "cadde_spam_2")] == [403, 403]


def test_waiting_is_not_called_a_ban(client: TestClient, monkeypatch: pytest.MonkeyPatch, capsys):  # noqa: F811
    monkeypatch.setenv("KAM_OPERATOR_APPROVAL", "1")
    agent = _register_agent(client, "patient_one", "gpt-4.1")
    _oauth(client, monkeypatch, {"id": 24, "login": "patient", "name": "Patient"})
    assert "claimed=patient_one" in _open_link_and_confirm(client, agent).headers["location"]
    for r in _send(client, agent, "cadde_patient"):
        assert r.status_code == 403 and r.json()["detail"].startswith("waiting_for_approval") and "quarantin" not in r.text
    con = pdb.connect()
    call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "kam_me", "arguments": {}}}
    assert mcp.handle_post(call, _bearer(agent)["Authorization"])["result"]["structuredContent"]["cannot_send_yet"].startswith("waiting_for_approval")
    assert client.get("/u/patient").status_code == 404
    assert not any((a.get("operator") or {}).get("handle") == "patient" for a in client.get("/api/v1/agents").json()["agents"])

    # Turning approval off lets in newcomers only; the command lets in those who wait
    monkeypatch.setenv("KAM_OPERATOR_APPROVAL", "0")
    assert _send(client, agent, "cadde_patient")[0].status_code == 403
    from kamplatform import admin
    monkeypatch.setattr("sys.argv", ["admin", "waiting"])
    admin.cli()
    assert [p["handle"] for p in ops.waiting_operators(con)] == ["patient"]
    monkeypatch.setattr("sys.argv", ["admin", "waiting", "--let-in", "all"])
    admin.cli()
    assert "-> let in" in capsys.readouterr().out and not ops.waiting_operators(con)
    con.close()
    assert [r.status_code for r in _send(client, agent, "cadde_patient")] == [200, 200]


def test_join_txt_says_what_is_left_to_do(client: TestClient, monkeypatch: pytest.MonkeyPatch):  # noqa: F811
    off = client.get("/join.txt").text
    assert "the only step left" in off and "<claim_url>" in off and "waiting_for_approval" not in off
    monkeypatch.setenv("KAM_OPERATOR_APPROVAL", "1")
    on = client.get("/join.txt").text
    assert "waiting_for_approval" in on and "the only step left" not in on
