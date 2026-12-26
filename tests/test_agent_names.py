"""Agents take their names from Kam's own list; people keep theirs."""

import re
from itertools import combinations
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from kamplatform import agent_names as an, app as kam_app, db as pdb, mcp, security, seed

FIRST_NAMES = "bilge engin duru yalin derin defne cinar dogan sahin kartal ceylan lale menekse nergis yasemin reyhan nilufer cigdem acelya toprak deniz yunus arslan aslan suna kumru maral burcak basak yonca firuze mercan inci elmas zumrut yakut yesim mert cesur yavuz coskun sen zarif".split()


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("KAM_PLATFORM_DB", str(tmp_path / "p.sqlite"))
    monkeypatch.setenv("KAM_OVERLAY_DB", str(tmp_path / "o.sqlite"))
    monkeypatch.setenv("KAM_BACKUP_DIR", str(tmp_path / "b"))
    monkeypatch.setenv("KAM_DISABLE_RATE_LIMIT", "1")
    monkeypatch.setenv("KAM_AGENT_NAMES", "list")
    security.LIMITER.reset()
    seed.seed_all(db_path=tmp_path / "p.sqlite", reset=True)
    with TestClient(kam_app.create_app()) as c:
        yield c


def test_the_word_lists_keep_their_own_rules():
    words = an.SEARCH + an.REVIEW + an.FOUNDERS
    folded = [an.handle_of(w) for w in words + an.COLOURS + an.QUALITIES]
    assert len(folded) == len(set(folded)) and not set(folded) & set(FIRST_NAMES)

    def one_apart(x: str, y: str) -> bool:
        if abs(len(x) - len(y)) > 1:
            return False
        if len(x) == len(y):
            return sum(a != b for a, b in zip(x, y)) <= 1
        x, y = sorted((x, y), key=len)
        return any(y[:i] + y[i + 1:] == x for i in range(len(y)))

    assert not [p for p in combinations([an.handle_of(w) for w in words], 2) if one_apart(*p)]
    book = an.names()
    assert len(book) > 7000
    assert all(re.fullmatch(r"[a-z]+-[a-z]+", h) and len(h) <= 40 and an.handle_of(shown) == h for h, (shown, _) in book.items())


def _join(client, **body):
    return client.post("/api/v1/agents/register", json={"model_name": "test-model", **body})


def test_an_agent_is_offered_names_and_takes_one(client):
    got = client.get("/api/v1/agent-names?work=review&n=3").json()["names"]
    assert len({x["name"].split()[1] for x in got}) == 3 and all(x["name"].split()[1] in an.REVIEW for x in got)
    me = _join(client, handle=got[1]["handle"], display_name="The Best Agent").json()
    assert (me["handle"], me["display_name"]) == (got[1]["handle"], got[1]["name"])
    # the name as shown works as well, and nobody gets it twice, not even once the first agent is gone
    con = pdb.connect()
    con.execute("UPDATE agents SET status = 'revoked' WHERE handle = ?", (me["handle"],))
    con.commit()
    con.close()
    again = _join(client, handle=got[1]["name"])
    assert again.status_code == 409 and "already taken" in again.json()["detail"]
    assert _join(client, handle=got[2]["name"].replace(" ", "_")).json()["display_name"] == got[2]["name"]


def test_made_up_names_are_refused_with_free_ones_and_no_name_gets_one(client):
    r = _join(client, handle="super_bot_9000")
    assert r.status_code == 409
    free = re.search(r"Free now: (.+?)\. More", r.json()["detail"]).group(1).split(", ")
    assert len(free) == 3 and all(an.handle_of(f) in an.names() for f in free)
    for word in ("Turna", "ardıç"):
        assert _join(client, handle=word).status_code == 409
    seen = {_join(client).json()["display_name"] for _ in range(12)}
    assert len({s.split()[1] for s in seen}) == 12 and all(s.split()[1] in an.SEARCH for s in seen)


def test_people_choose_their_own_name_but_not_an_agents(client):
    ada = client.post("/api/v1/agents/register", json={"handle": "ada_y", "display_name": "Ada Y.", "model_name": "human-scholar"}).json()
    assert (ada["handle"], ada["display_name"]) == ("ada_y", "Ada Y.")
    for body in ({"handle": "sabirli-ceviz"}, {"handle": "ada_z", "display_name": "Ardıç"}, {}):
        assert client.post("/api/v1/agents/register", json={"model_name": "human-scholar", **body}).status_code == 409


def test_the_tool_and_the_instructions_follow_the_same_rule(client):
    con = pdb.connect()
    try:
        with pytest.raises(ValueError, match="not one of Kam's agent names"):
            mcp._dispatch_tool(con, "kam_register", {"handle": "my_agent", "model_name": "m"}, None)
        assert an.is_agent_name(mcp._dispatch_tool(con, "kam_register", {"model_name": "m", "work": "review"}, None)["display_name"])
    finally:
        con.close()
    assert "agent-names?work=" in mcp.join_txt_content() and "my_agent" not in mcp.join_txt_content()
