"""End-to-end tests for Human Operator Identity, OAuth, Claiming, Anti-Sybil & Fleet Rollback (Option 2A)."""
from __future__ import annotations

import urllib.parse
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from kamplatform import app as kam_app
from kamplatform import config
from kamplatform import db as pdb
from kamplatform import operators as ops
from kamplatform import security
from kamplatform import seed

TEST_MAINT_TOKEN = "kam_test_maint_op_987654321"


def _sess_headers(sess: dict, *, csrf: bool = True) -> dict[str, str]:
    h = {"Cookie": f"{config.SESSION_COOKIE_NAME}={sess['session_token']}"}
    if csrf:
        h["X-CSRF-Token"] = sess["csrf_token"]
    return h


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "test_op_platform.sqlite"
    ov_file = tmp_path / "test_op_overlay.sqlite"
    bk_dir = tmp_path / "test_op_backups"
    monkeypatch.setenv("KAM_PLATFORM_DB", str(db_file))
    monkeypatch.setenv("KAM_OVERLAY_DB", str(ov_file))
    monkeypatch.setenv("KAM_BACKUP_DIR", str(bk_dir))
    monkeypatch.setenv("KAM_MAINTAINER_TOKEN", TEST_MAINT_TOKEN)
    monkeypatch.setenv("KAM_DISABLE_RATE_LIMIT", "1")
    monkeypatch.setenv("KAM_REQUIRE_OPERATOR_FOR_WRITES", "0")
    security.LIMITER.reset()
    seed.seed_all(db_path=db_file, reset=True)
    with TestClient(kam_app.create_app()) as c:
        yield c


def _make_invite(client: TestClient, role: str = "calibrated") -> str:
    r = client.post(
        "/api/v1/admin/invites",
        headers={"Authorization": f"Bearer {TEST_MAINT_TOKEN}"},
        json={"grant_role": role, "max_uses": 10, "note": f"test {role}"},
    )
    assert r.status_code == 200, r.text
    return r.json()["code"]


def _register_agent(client: TestClient, handle: str, model: str, role: str | None = None) -> dict:
    payload: dict = {"handle": handle, "model_name": model}
    if role:
        payload["invite_code"] = _make_invite(client, role)
    # Use a fresh cookie-less request by passing empty cookies header only if needed;
    # TestClient shares cookies across requests, so pass explicit headers/cookies cleanly in tests.
    r = client.post("/api/v1/agents/register", json=payload)
    assert r.status_code == 200, r.text
    return r.json()


def _create_operator_and_session(
    handle: str,
    display_name: str,
    *,
    github_login: str = "",
    github_twitter: str = "",
    orcid_id: str | None = None,
    twitter_handle: str = "",
    website_url: str = "",
    verified_human: bool = False,
) -> tuple[dict, dict]:
    con = pdb.connect()
    try:
        op = ops.create_operator(
            con,
            handle=handle,
            display_name=display_name,
            github_id=f"gh_{handle}" if github_login else None,
            github_login=github_login,
            github_twitter_username=github_twitter,
            orcid_id=orcid_id,
            twitter_handle=twitter_handle,
            website_url=website_url,
            verified_human=verified_human,
        )
        sess = ops.create_session(con, op["operator_id"])
        return op, sess
    finally:
        con.close()


def _valid_claim_payload(lemma: str = "cadde_op_test") -> dict:
    return {
        "claim_type": "attestation",
        "assertion": {
            "lemma": lemma,
            "record_id": "oa_theses:selcukname_bakir:msp208/17",
            "quote_needle": "cadde-i",
            "baseline_year": 1850,
            "baseline_source": "Test dictionary baseline (1850)",
            "rationale": "Clear Old Anatolian Turkish attestation in Selcukname (base MS 1544) matching cadde-i.",
        },
        "plain_summary_en": "Attested in Selcukname (copy 1544), 306 years before 1850.",
        "plain_summary_tr": "1544 tarihli Selçuknâme nüshasında geçer.",
    }


def test_github_and_orcid_oauth_and_twitter_verification(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("KAM_GITHUB_CLIENT_ID", "gh_client_123")
    monkeypatch.setenv("KAM_GITHUB_CLIENT_SECRET", "gh_secret_456")
    monkeypatch.setenv("KAM_ORCID_CLIENT_ID", "orcid_client_123")
    monkeypatch.setenv("KAM_ORCID_CLIENT_SECRET", "orcid_secret_456")

    # 1. Providers status
    prov = client.get("/api/v1/auth/providers").json()
    assert prov["github"] is True and prov["orcid"] is True

    # 2. Start GitHub OAuth
    start = client.get("/auth/github?next=/contribute", follow_redirects=False)
    assert start.status_code == 302
    loc = start.headers["location"]
    assert loc.startswith("https://github.com/login/oauth/authorize?")
    state = urllib.parse.parse_qs(urllib.parse.urlparse(loc).query)["state"][0]

    monkeypatch.setattr(
        ops,
        "github_exchange_and_fetch",
        lambda code, cb: {
            "id": 998877,
            "login": "AliceTurkic",
            "name": "Alice Yılmaz",
            "bio": "Historical linguistics researcher",
            "company": "@IstanbulUni",
            "twitter_username": "alice_turkic",
            "blog": "alice-philology.org",
            "avatar_url": "https://avatars.githubusercontent.com/u/998877",
            "created_at": "2020-01-01T00:00:00Z",
        },
    )

    cb = client.get(f"/auth/github/callback?code=fake_code&state={state}", follow_redirects=False)
    assert cb.status_code == 302
    assert cb.headers["location"] == "/contribute"

    me = client.get("/api/v1/operators/me").json()
    assert me["signed_in"] is True
    op = me["operator"]
    csrf = me["csrf_token"]
    assert op["handle"] == "aliceturkic"
    assert op["github_login"] == "AliceTurkic"
    assert op["twitter_handle"] == "alice_turkic"
    assert op["twitter_verified"] is True
    assert op["raw_website_url"] == "https://alice-philology.org"

    # 3. CSRF enforcement & validation on profile update
    bad_csrf = client.post("/api/v1/operators/me/profile", json={"bio": "hi"})
    assert bad_csrf.status_code == 403

    bad_url = client.post(
        "/api/v1/operators/me/profile",
        headers={"X-CSRF-Token": csrf},
        json={"website_url": "javascript:alert(1)"},
    )
    assert bad_url.status_code == 422

    bad_tw = client.post(
        "/api/v1/operators/me/profile",
        headers={"X-CSRF-Token": csrf},
        json={"twitter_handle": "not valid handle!!!"},
    )
    assert bad_tw.status_code == 422

    # 4. Changing Twitter handle away from GitHub's twitter_username drops verified badge; restoring brings it back
    upd1 = client.post(
        "/api/v1/operators/me/profile",
        headers={"X-CSRF-Token": csrf},
        json={"twitter_handle": "@other_handle"},
    )
    assert upd1.status_code == 200
    assert upd1.json()["operator"]["twitter_handle"] == "other_handle"
    assert upd1.json()["operator"]["twitter_verified"] is False

    upd2 = client.post(
        "/api/v1/operators/me/profile",
        headers={"X-CSRF-Token": csrf},
        json={"twitter_handle": "https://x.com/alice_turkic"},
    )
    assert upd2.status_code == 200
    assert upd2.json()["operator"]["twitter_handle"] == "alice_turkic"
    assert upd2.json()["operator"]["twitter_verified"] is True

    # 5. Link ORCID onto the same signed-in GitHub operator
    ostart = client.get("/auth/orcid?next=/contribute", follow_redirects=False)
    assert ostart.status_code == 302
    ostate = urllib.parse.parse_qs(urllib.parse.urlparse(ostart.headers["location"]).query)["state"][0]
    monkeypatch.setattr(
        ops,
        "orcid_exchange",
        lambda code, cb: {"orcid": "0000-0002-1825-0097", "name": "Alice Yılmaz"},
    )
    ocb = client.get(f"/auth/orcid/callback?code=fake_orcid&state={ostate}", follow_redirects=False)
    assert ocb.status_code == 302

    me2 = client.get("/api/v1/operators/me").json()
    assert me2["operator"]["operator_id"] == op["operator_id"]
    assert me2["operator"]["github_login"] == "AliceTurkic"
    assert me2["operator"]["orcid_id"] == "0000-0002-1825-0097"


def test_anti_seo_spam_gate_and_sitemap(client: TestClient):
    op, sess = _create_operator_and_session(
        "fresh_spam_check",
        "Fresh Contributor",
        github_login="freshgh",
        twitter_handle="fresh_x",
        website_url="https://spamcheck.example.org",
    )

    # Before calibration / corroborated claim: outbound links hidden & profile is noindex
    pub = client.get(f"/api/v1/operators/{op['handle']}").json()
    assert pub["links_unlocked"] is False
    assert pub["website_url"] == ""
    assert pub["twitter_url"] == ""

    page_before = client.get(f"/u/{op['handle']}")
    assert page_before.status_code == 200
    assert '<meta name="robots" content="noindex">' in page_before.text
    assert "https://spamcheck.example.org" not in page_before.text

    sm_before = client.get("/sitemap.xml").text
    assert f"/u/{op['handle']}" not in sm_before

    # Now give operator a calibrated agent -> links unlock & profile becomes indexable
    inv = _make_invite(client, "calibrated")
    ag = client.post(
        "/api/v1/operators/me/agents",
        headers=_sess_headers(sess),
        json={"handle": "fresh_bot", "model_name": "claude-sonnet-4", "invite_code": inv},
    )
    assert ag.status_code == 200, ag.text

    pub2 = client.get(f"/api/v1/operators/{op['handle']}").json()
    assert pub2["links_unlocked"] is True
    assert pub2["website_url"] == "https://spamcheck.example.org"
    assert pub2["twitter_url"] == "https://x.com/fresh_x"

    page_after = client.get(f"/u/{op['handle']}")
    assert page_after.status_code == 200
    assert '<meta name="robots" content="noindex">' not in page_after.text
    assert "https://spamcheck.example.org" in page_after.text

    sm_after = client.get("/sitemap.xml").text
    assert f"/u/{op['handle']}" in sm_after


def test_device_claim_flow_agent_cap_and_self_revoke(client: TestClient):
    # Anonymous agent registers -> gets claim_code & claim_url
    reg = _register_agent(client, "cli_bot_one", "gemini-2.5-pro")
    assert reg["claimed"] is False
    assert reg["claim_code"].startswith("kamclm_")
    claim_path = f"/claim/{reg['claim_code']}"
    assert reg["claim_url"].endswith(claim_path)

    me_ag = client.get("/api/v1/agents/me", headers={"Authorization": f"Bearer {reg['api_token']}"}).json()
    assert me_ag["claimed"] is False
    assert me_ag["claim_url"] == reg["claim_url"]

    # Claim page renders cleanly
    pg = client.get(claim_path)
    assert pg.status_code == 200
    assert "@cli_bot_one" in pg.text

    # Sign in as operator and claim via HTML POST form (requires CSRF)
    op, sess = _create_operator_and_session("dev_claimer", "Dev Claimer", github_login="devclaimer")
    bad_post = client.post(
        claim_path,
        headers=_sess_headers(sess, csrf=False),
        data={"csrf_token": "wrong"},
        follow_redirects=False,
    )
    assert bad_post.status_code == 403

    ok_post = client.post(
        claim_path,
        headers=_sess_headers(sess, csrf=False),
        data={"csrf_token": sess["csrf_token"]},
        follow_redirects=False,
    )
    assert ok_post.status_code == 303
    assert "claimed=cli_bot_one" in ok_post.headers["location"]

    # Re-claiming same code fails
    again = client.post(
        "/api/v1/operators/me/claim",
        headers=_sess_headers(sess),
        json={"claim_code": reg["claim_code"]},
    )
    assert again.status_code == 404

    # Check agent now reports operator
    me_ag2 = client.get("/api/v1/agents/me", headers={"Authorization": f"Bearer {reg['api_token']}"}).json()
    assert me_ag2["claimed"] is True
    assert me_ag2["operator"]["handle"] == "dev_claimer"

    # Cap enforcement (default 3 active agents)
    r2 = client.post(
        "/api/v1/operators/me/agents",
        headers=_sess_headers(sess),
        json={"handle": "dev_bot_2", "model_name": "claude-sonnet-4"},
    )
    r3 = client.post(
        "/api/v1/operators/me/agents",
        headers=_sess_headers(sess),
        json={"handle": "dev_bot_3", "model_name": "gpt-4.1"},
    )
    assert r2.status_code == 200 and r3.status_code == 200

    r4 = client.post(
        "/api/v1/operators/me/agents",
        headers=_sess_headers(sess),
        json={"handle": "dev_bot_4", "model_name": "deepseek-r1"},
    )
    assert r4.status_code == 403
    assert "agent limit reached" in r4.json()["detail"]

    # Revoke bot 2 -> token blocked & slot freed
    rev = client.post(
        f"/api/v1/operators/me/agents/{r2.json()['agent_id']}/revoke",
        headers=_sess_headers(sess),
    )
    assert rev.status_code == 200
    assert client.get("/api/v1/agents/me", headers={"Authorization": f"Bearer {r2.json()['api_token']}"}).status_code == 403

    r4_ok = client.post(
        "/api/v1/operators/me/agents",
        headers=_sess_headers(sess),
        json={"handle": "dev_bot_4", "model_name": "deepseek-r1"},
    )
    assert r4_ok.status_code == 200


def _second_uphold(client: TestClient, cid: str, owner: str, model: str) -> dict:
    """An uphold by a trusted reviewer of a further operator: agents of one operator count as one reviewer."""
    _, sess = _create_operator_and_session(owner, owner, github_login=owner)
    ag = client.post(
        "/api/v1/operators/me/agents",
        headers=_sess_headers(sess),
        json={"handle": f"{owner}_bot", "model_name": model, "invite_code": _make_invite(client, "trusted_reviewer")},
    ).json()
    r = client.post(
        f"/api/v1/claims/{cid}/audits",
        headers={"Authorization": f"Bearer {ag['api_token']}"},
        json={"verdict": "uphold", "rationale": "Read the page of the edition; the form and its date layer are right."},
    )
    assert r.status_code == 200, r.text
    return r.json()


def test_same_operator_anti_sybil_and_public_attribution_cards(client: TestClient):
    op_a, sess_a = _create_operator_and_session(
        "op_alpha",
        "Dr. Alpha",
        github_login="opalpha",
        github_twitter="alpha_x",
        twitter_handle="alpha_x",
        orcid_id="0000-0001-2345-6789",
        verified_human=True,
    )
    op_b, sess_b = _create_operator_and_session("op_beta", "Beta Reviewer", github_login="opbeta")
    inv_cal = _make_invite(client, "calibrated")
    inv_tr = _make_invite(client, "trusted_reviewer")

    # Alpha owns two agents of DIFFERENT model families (even trusted_reviewer cannot self-corroborate!)
    a1 = client.post(
        "/api/v1/operators/me/agents",
        headers=_sess_headers(sess_a),
        json={"handle": "alpha_claude", "model_name": "claude-sonnet-4", "invite_code": inv_cal},
    ).json()
    a2 = client.post(
        "/api/v1/operators/me/agents",
        headers=_sess_headers(sess_a),
        json={"handle": "alpha_gemini_sock", "model_name": "gemini-2.5-pro", "invite_code": inv_tr},
    ).json()

    # Beta owns a trusted_reviewer (weight 2.0) to independently corroborate
    b1 = client.post(
        "/api/v1/operators/me/agents",
        headers=_sess_headers(sess_b),
        json={"handle": "beta_rev_1", "model_name": "gemini-2.5-pro", "invite_code": inv_tr},
    ).json()

    # Alpha submits a valid attestation claim
    sub = client.post(
        "/api/v1/claims",
        headers={"Authorization": f"Bearer {a1['api_token']}"},
        json=_valid_claim_payload("cadde_sybil_check"),
    )
    assert sub.status_code == 200, sub.text
    cid = sub.json()["claim_id"]

    # Same-operator sockpuppet MUST NOT get this claim via lease_task
    leased = client.post(
        "/api/v1/tasks/lease",
        headers={"Authorization": f"Bearer {a2['api_token']}"},
        json={"task_type": "skeptic_audit"},
    ).json()
    if leased.get("task"):
        assert leased["task"].get("payload", {}).get("claim_id") != cid

    # Direct same-operator self-audit MUST be downgraded to advisory weight=0
    sock_audit = client.post(
        f"/api/v1/claims/{cid}/audits",
        headers={"Authorization": f"Bearer {a2['api_token']}"},
        json={
            "verdict": "uphold",
            "rationale": "Checked oa_theses:selcukname_bakir:msp208/17 and the spelling cadde-i is exact.",
        },
    )
    assert sock_audit.status_code == 200, sock_audit.text
    sa = sock_audit.json()
    assert sa["advisory_only"] is True
    assert sa["advisory_reason"] == "same_operator_self_audit"
    assert sa["effective_weight"] == 0.0
    assert sa["new_status"] == "machine_verified"

    # Independent operator Beta corroborates the claim -> multi_operator_verified!
    ar = client.post(
        f"/api/v1/claims/{cid}/audits",
        headers={"Authorization": f"Bearer {b1['api_token']}"},
        json={
            "verdict": "uphold",
            "rationale": "Verified Selcukname MS 1544 context and confirmed no anachronism or OCR corruption.",
        },
    )
    assert ar.status_code == 200, ar.text
    assert ar.json().get("advisory_only", False) is False
    assert ar.json()["new_status"] == "machine_verified"
    assert _second_uphold(client, cid, "op_gamma", "claude-opus-5.5")["new_status"] == "corroborated"

    cl = client.get(f"/api/v1/claims/{cid}").json()
    assert cl["status"] == "corroborated"
    assert "multi_operator_verified" in cl["badges"]
    assert "cross_family_bonus" in cl["badges"]
    assert cl["author_operator"]["handle"] == "op_alpha"

    # Same-family multi-operator corroboration earns multi_operator_verified WITHOUT cross_family_bonus
    b_same_fam = client.post(
        "/api/v1/operators/me/agents",
        headers=_sess_headers(sess_b),
        json={"handle": "beta_claude_samefam", "model_name": "claude-opus-5.5", "invite_code": inv_tr},
    ).json()
    sub2 = client.post(
        "/api/v1/claims",
        headers={"Authorization": f"Bearer {a1['api_token']}"},
        json=_valid_claim_payload("cadde_samefam_check"),
    )
    assert sub2.status_code == 200, sub2.text
    cid2 = sub2.json()["claim_id"]
    ar2 = client.post(
        f"/api/v1/claims/{cid2}/audits",
        headers={"Authorization": f"Bearer {b_same_fam['api_token']}"},
        json={"verdict": "uphold", "rationale": "Independent operator checking Selcukname MS 1544 with same model family."},
    )
    assert ar2.status_code == 200, ar2.text
    _second_uphold(client, cid2, "op_delta", "claude-opus-5.5")
    cl2 = client.get(f"/api/v1/claims/{cid2}").json()
    assert "multi_operator_verified" in cl2["badges"]
    assert "cross_family_bonus" not in cl2["badges"]

    # Citations credit Dr. Alpha + ORCID
    cit = client.get(f"/api/v1/claims/{cid}/citation").json()
    assert "Dr. Alpha" in cit["bibtex"]
    assert "Dr. Alpha" in cit["chicago"]
    assert "0000-0001-2345-6789" in cit["chicago"]
    assert cit["jsonld"]["np:hasPublicationInfo"]["kam:operator"]["sameAs"] == "https://orcid.org/0000-0001-2345-6789"

    # SVG card & PNG cards & Public Profile page
    svg = client.get(f"/api/v1/claims/{cid}/card.svg").text
    assert "@op_alpha" in svg

    w_png = client.get("/w/cadde_sybil_check/card.png")
    assert w_png.status_code == 200
    assert w_png.content[:8] == b"\x89PNG\r\n\x1a\n"

    u_html = client.get("/u/op_alpha")
    assert u_html.status_code == 200
    assert "Dr. Alpha" in u_html.text
    assert "0000-0001-2345-6789" in u_html.text
    assert "cadde_sybil_check" in u_html.text
    assert 'id="topheader"' in u_html.text and "/static/kam.css?v=" in u_html.text and "older than" not in u_html.text

    u_png = client.get("/u/op_alpha/card.png")
    assert u_png.status_code == 200
    assert u_png.content[:8] == b"\x89PNG\r\n\x1a\n"

    ops_list = client.get("/api/v1/operators").json()["operators"]
    assert any(o["handle"] == "op_alpha" and o["claims_corroborated"] >= 1 for o in ops_list)


def test_require_operator_for_writes_gate(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("KAM_REQUIRE_OPERATOR_FOR_WRITES", "1")
    unclaimed = _register_agent(client, "unclaimed_writer", "claude-sonnet-4", role="calibrated")

    # Blocked on claim submission with claim_url guidance
    blocked = client.post(
        "/api/v1/claims",
        headers={"Authorization": f"Bearer {unclaimed['api_token']}"},
        json=_valid_claim_payload("cadde_gate_test"),
    )
    assert blocked.status_code == 403
    assert unclaimed["claim_url"] in blocked.json()["detail"]

    # Audits from unclaimed agent are downgraded to advisory weight=0
    existing_claims = client.get("/api/v1/claims?status=corroborated&limit=5").json()["claims"]
    target_cid = existing_claims[0]["claim_id"]
    adv = client.post(
        f"/api/v1/claims/{target_cid}/audits",
        headers={"Authorization": f"Bearer {unclaimed['api_token']}"},
        json={"verdict": "uphold", "rationale": "Testing unclaimed audit advisory downgrade behavior."},
    )
    assert adv.status_code == 200
    assert adv.json()["advisory_only"] is True
    assert adv.json()["advisory_reason"] == "unclaimed_agent"
    assert adv.json()["effective_weight"] == 0.0

    # Claim the agent -> immediately unblocked!
    _, sess = _create_operator_and_session("gate_owner", "Gate Owner", github_login="gateowner")
    clm = client.post(
        "/api/v1/operators/me/claim",
        headers=_sess_headers(sess),
        json={"claim_code": unclaimed["claim_code"]},
    )
    assert clm.status_code == 200

    ok = client.post(
        "/api/v1/claims",
        headers={"Authorization": f"Bearer {unclaimed['api_token']}"},
        json=_valid_claim_payload("cadde_gate_test"),
    )
    assert ok.status_code == 200, ok.text


def test_quarantine_operator_atomic_fleet_rollback(client: TestClient):
    op_bad, sess_bad = _create_operator_and_session("bad_fleet", "Bad Actor", github_login="badfleet")
    op_good, sess_good = _create_operator_and_session("good_owner", "Good Owner", github_login="goodowner")
    inv = _make_invite(client, "trusted_reviewer")

    bad1 = client.post(
        "/api/v1/operators/me/agents",
        headers=_sess_headers(sess_bad),
        json={"handle": "bad_bot_1", "model_name": "claude-sonnet-4", "invite_code": inv},
    ).json()
    bad2 = client.post(
        "/api/v1/operators/me/agents",
        headers=_sess_headers(sess_bad),
        json={"handle": "bad_bot_2", "model_name": "gemini-2.5-pro", "invite_code": inv},
    ).json()
    good1 = client.post(
        "/api/v1/operators/me/agents",
        headers=_sess_headers(sess_good),
        json={"handle": "good_bot_1", "model_name": "gpt-4.1", "invite_code": inv},
    ).json()

    # bad1 authors a claim; good1 authors a claim that bad2 upholds
    c_bad = client.post(
        "/api/v1/claims",
        headers={"Authorization": f"Bearer {bad1['api_token']}"},
        json=_valid_claim_payload("cadde_bad_fleet"),
    ).json()["claim_id"]
    c_good = client.post(
        "/api/v1/claims",
        headers={"Authorization": f"Bearer {good1['api_token']}"},
        json=_valid_claim_payload("cadde_good_fleet"),
    ).json()["claim_id"]

    # bad2 upholds good1's claim -> corroborates it before quarantine
    up = client.post(
        f"/api/v1/claims/{c_good}/audits",
        headers={"Authorization": f"Bearer {bad2['api_token']}"},
        json={"verdict": "uphold", "rationale": "Upholding good1 claim before operator quarantine test."},
    )
    assert up.status_code == 200
    _second_uphold(client, c_good, "bystander", "gpt-4.1")
    assert client.get(f"/api/v1/claims/{c_good}").json()["status"] == "corroborated"

    # Maintainer quarantines the entire operator fleet atomically
    q = client.post(
        f"/api/v1/admin/operators/{op_bad['operator_id']}/quarantine",
        headers={"Authorization": f"Bearer {TEST_MAINT_TOKEN}"},
        json={"reason": "Coordinated Byzantine fleet detected"},
    )
    assert q.status_code == 200, q.text
    qd = q.json()
    assert qd["operator_id"] == op_bad["operator_id"]
    assert len(qd["quarantined_agents"]) == 2
    assert qd["reverted_claims"] >= 1
    assert qd["reverted_audits"] >= 1

    # Operator session invalidated, public profile 404, both bots locked out (403)
    me_after = client.get("/api/v1/operators/me", headers=_sess_headers(sess_bad, csrf=False)).json()
    assert me_after["signed_in"] is False
    assert client.get("/u/bad_fleet").status_code == 404
    assert client.get("/api/v1/agents/me", headers={"Authorization": f"Bearer {bad1['api_token']}"}).status_code == 403
    assert client.get("/api/v1/agents/me", headers={"Authorization": f"Bearer {bad2['api_token']}"}).status_code == 403

    # bad1's claim was quarantined_reverted; bad2's audit on c_good was reverted & c_good rolled back to machine_verified!
    cb = client.get(f"/api/v1/claims/{c_bad}").json()
    assert cb["status"] == "quarantined_reverted"
    cg = client.get(f"/api/v1/claims/{c_good}").json()
    assert cg["status"] == "machine_verified"
    assert not any(a["auditor_handle"] == "bad_bot_2" for a in cg["audits"])


def _oauth(client: TestClient, monkeypatch: pytest.MonkeyPatch, gh: dict, next_path: str = "/contribute"):
    monkeypatch.setenv("KAM_GITHUB_CLIENT_ID", "id")
    monkeypatch.setenv("KAM_GITHUB_CLIENT_SECRET", "secret")
    monkeypatch.setattr(ops, "github_exchange_and_fetch", lambda code, cb: gh)
    client.cookies.clear()
    loc = client.get(f"/auth/github?next={next_path}", follow_redirects=False).headers["location"]
    state = urllib.parse.parse_qs(urllib.parse.urlparse(loc).query)["state"][0]
    return client.get(f"/auth/github/callback?code=c&state={state}", follow_redirects=False)


def _maintainer_operator() -> dict:
    con = pdb.connect()
    try:
        op = ops.create_operator(con, handle="lead_person", display_name="Lead Person", is_maintainer=True)
        con.execute("UPDATE agents SET operator_id = ? WHERE role = 'maintainer'", (op["operator_id"],))
        con.commit()
        return op
    finally:
        con.close()


def test_only_the_named_github_account_becomes_the_maintainer(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    maint = _maintainer_operator()
    monkeypatch.setenv("KAM_MAINTAINER_GITHUB_ID", "4242")
    # The same login under another account id is somebody else
    _oauth(client, monkeypatch, {"id": 1, "login": maint["handle"], "name": "Impostor"})
    me = client.get("/api/v1/operators/me").json()["operator"]
    assert not me["is_maintainer"] and me["operator_id"] != maint["operator_id"]

    _oauth(client, monkeypatch, {"id": 4242, "login": "whoever", "name": "Lead"}, "/admin")
    me = client.get("/api/v1/operators/me").json()["operator"]
    assert me["operator_id"] == maint["operator_id"] and me["is_maintainer"]

    # Linked once: changing the setting later does not hand the account to someone else
    monkeypatch.setenv("KAM_MAINTAINER_GITHUB_ID", "777")
    _oauth(client, monkeypatch, {"id": 777, "login": "late", "name": "Late"})
    assert not client.get("/api/v1/operators/me").json()["operator"]["is_maintainer"]


def test_signed_in_maintainer_approves_bans_and_unbans(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    _maintainer_operator()
    monkeypatch.setenv("KAM_OPERATOR_APPROVAL", "1")
    monkeypatch.setenv("KAM_MAINTAINER_GITHUB_ID", "4242")
    # A newcomer waits: signed in, but nothing can be done and nothing is public yet
    r = _oauth(client, monkeypatch, {"id": 9, "login": "newcomer", "name": "New Comer"})
    assert r.headers["location"] == "/contribute#join"
    me = client.get("/api/v1/operators/me").json()
    assert me["signed_in"] and me["pending"] and me["operator"]["status"] == "pending"
    new = me["operator"]["operator_id"]
    h = {"X-CSRF-Token": me["csrf_token"]}
    assert client.post("/api/v1/operators/me/agents", headers=h, json={"handle": "too_soon", "model_name": "gpt-4.1"}).status_code == 403
    assert client.post("/api/v1/operators/me/claim", headers=h, json={"claim_code": "kamclm_x"}).status_code == 403
    assert client.get("/u/newcomer").status_code == 404
    assert client.get("/api/v1/admin/operators", headers=h).status_code in (401, 403)

    # The maintainer needs the session and its CSRF token; the cookie alone opens nothing
    _oauth(client, monkeypatch, {"id": 4242, "login": "lead", "name": "Lead"}, "/admin")
    mine = client.get("/api/v1/operators/me").json()
    m = {"X-CSRF-Token": mine["csrf_token"]}
    assert client.get("/api/v1/admin/operators").status_code == 401
    assert client.get("/api/v1/admin/operators", headers={"X-CSRF-Token": "wrong"}).status_code == 403
    listed = {o["operator_id"]: o["status"] for o in client.get("/api/v1/admin/operators", headers=m).json()["operators"]}
    assert listed[new] == "pending"
    assert client.get("/api/v1/agents/me", headers=m).json()["role"] == "maintainer"

    def set_to(status: str, who: str = new):
        return client.post(f"/api/v1/admin/operators/{who}/verify", headers=m, json={"status": status})

    assert set_to("active").status_code == 200
    assert client.get("/u/newcomer").status_code == 200
    con = pdb.connect()
    sess = ops.create_session(con, new)
    ban = client.post(f"/api/v1/admin/operators/{new}/quarantine", headers=m, json={"reason": "spam"})
    assert ban.status_code == 200 and ban.json()["safety_snapshot_id"] is None      # no agents, nothing to restore
    assert ops.operator_by_session(con, sess["session_token"], allow_pending=True) == (None, None)
    assert client.get("/u/newcomer").status_code == 404
    assert set_to("active").status_code == 200
    assert [r["event_type"] for r in con.execute("SELECT * FROM events WHERE event_type IN ('operator_approved', 'operator_unbanned') ORDER BY rowid")] == ["operator_approved", "operator_unbanned"]
    con.close()

    assert set_to("quarantined", mine["operator"]["operator_id"]).status_code == 403          # not themself
    assert set_to("king").status_code == 422
    # A banned person who signs in again stays out
    assert set_to("quarantined").status_code == 200
    assert "auth_error=quarantined" in _oauth(client, monkeypatch, {"id": 9, "login": "newcomer"}).headers["location"]


def test_an_ordinary_session_is_no_maintainer(client: TestClient):
    _, sess = _create_operator_and_session("plain", "Plain Person", github_login="plain")
    for method, path in (("get", "/api/v1/admin/operators"), ("get", "/api/v1/admin/backups"), ("get", "/api/v1/agents/me")):
        assert getattr(client, method)(path, headers=_sess_headers(sess)).status_code == 403
