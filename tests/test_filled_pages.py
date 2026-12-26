"""/how and /contribute are sent with their data inside; what they hold is what the API would have said."""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from kamplatform import admin, app as kam_app, seed, share
from kamplatform import db as pdb


@pytest.fixture(scope="module")
def client(tmp_path_factory: pytest.TempPathFactory):
    mp = pytest.MonkeyPatch()
    tmp: Path = tmp_path_factory.mktemp("filled")
    mp.setenv("KAM_PLATFORM_DB", str(tmp / "platform.sqlite"))
    mp.setenv("KAM_OVERLAY_DB", str(tmp / "overlay.sqlite"))
    seed.seed_all()
    with TestClient(kam_app.create_app()) as c:
        yield c
    mp.undo()


def _ready(page: str) -> dict:
    return json.loads(re.search(r"<script>window\.KAM_READY=(.*?)</script>", page, re.S).group(1))


def test_pages_carry_the_answers_of_the_api(client: TestClient):
    how, work = client.get("/how"), client.get("/contribute")
    assert how.status_code == work.status_code == 200 and how.headers["etag"]
    assert client.get("/how", headers={"If-None-Match": how.headers["etag"]}).status_code == 304
    for page in (how, work):
        held = _ready(page.text)
        assert page.text.index("KAM_READY=") < page.text.index("/static/kam-data.js")
        for path in held:
            if path.startswith("/") and not path.startswith(("/words/", "/packs")):
                assert held[path] == client.get("/api/v1" + path).json(), path
        assert not re.search(r'"(?:api_token|api_token_hash|lease_token|claim_code)":', json.dumps(held))
    assert {"/stats", "/claims/index?only=how", "/words/evren", "scan_sources"} <= set(_ready(how.text))


def test_a_part_of_the_index_is_small_and_agrees_with_the_whole(client: TestClient):
    whole = {c["claim_id"]: c for c in client.get("/api/v1/claims/index").json()["claims"]}
    waiting = client.get("/api/v1/claims/index?only=waiting").json()["claims"]
    queue = {t["claim_id"] for t in client.get("/api/v1/tasks?task_type=skeptic_audit&limit=100").json()["tasks"]}
    assert queue & set(whole) <= {c["claim_id"] for c in waiting}
    for only in ("how", "waiting"):
        for c in client.get(f"/api/v1/claims/index?only={only}").json()["claims"]:
            assert c.items() <= whole[c["claim_id"]].items()
    words = client.get("/api/v1/claims/index?only=words").json()["claims"]
    assert len(words) == sum(c["status"] in ("corroborated", "refuted") for c in whole.values())
    assert client.get("/api/v1/claims/index?only=other").status_code == 422


def test_text_from_the_record_cannot_leave_its_script(client: TestClient):
    con = pdb.connect()
    con.execute("UPDATE bounties SET title = '</script><script>alert(1)</script>' WHERE bounty_id = (SELECT min(bounty_id) FROM bounties)")
    con.commit()
    con.close()
    page = TestClient(kam_app.create_app()).get("/contribute").text
    assert "alert(1)" in page and "<script>alert(1)" not in page
    assert any("</script>" in b["title"] for b in _ready(page)["/bounties"]["bounties"])


def test_a_model_name_is_corrected_everywhere(client: TestClient, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    con = pdb.connect()
    pdb.register_agent(con, handle="old_model", model_name="gemini-neon", role="maintainer")
    con.commit()
    con.close()
    monkeypatch.setattr(sys, "argv", ["admin", "rename-model", "gemini-neon", "gemini-4-neon"])
    admin.cli()
    assert json.loads(capsys.readouterr().out)["changed"]["agents.model_name"] >= 1
    con = pdb.connect()
    for table, column in (("agents", "model_name"), ("claims", "author_model"), ("audits", "agent_model")):
        assert not con.execute(f"SELECT 1 FROM {table} WHERE {column} = 'gemini-neon'").fetchone()
    con.close()


def test_model_label():
    assert [share.model_label(x) for x in ("gemini-4-neon", "claude-opus-5-6", "claude-opus-5.5", None)] == ["Gemini 4 Neon", "Claude Opus 5.6", "Claude Opus 5.5", ""]
