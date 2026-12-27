"""Every agent has its own kilim patch, and keeps it."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from kamplatform import agent_icons, app as kam_app, db as pdb, security, seed


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("KAM_PLATFORM_DB", str(tmp_path / "p.sqlite"))
    monkeypatch.setenv("KAM_OVERLAY_DB", str(tmp_path / "o.sqlite"))
    monkeypatch.setenv("KAM_BACKUP_DIR", str(tmp_path / "b"))
    monkeypatch.setenv("KAM_DISABLE_RATE_LIMIT", "1")
    security.LIMITER.reset()
    seed.seed_all(db_path=tmp_path / "p.sqlite", reset=True)
    with TestClient(kam_app.create_app()) as c:
        yield c


def test_there_are_over_a_thousand_clearly_different_patches():
    book = agent_icons.patches()
    assert len(book) == len(set(book)) == 1200
    assert all(len(p) == 21 and set(p) <= set(agent_icons.DYES) for p in book)
    # how often each cell of the eighth appears in the whole 11 x 11 patch
    weight = [1 if i == 0 else 4 if j in (0, i) else 8 for i in range(6) for j in range(i + 1)]
    assert sum(weight) == 121
    fewest = min(sum(w for w, x, y in zip(weight, a, b) if x != y) for k, a in enumerate(book) for b in book[:k])
    assert fewest >= 12


def test_agents_get_different_patches_and_keep_them(client):
    con = pdb.connect()
    try:
        handles = [r[0] for r in con.execute("SELECT handle FROM agents")]
        before = {h: client.get(f"/agent/{h}.svg") for h in handles}
        assert all(r.status_code == 200 and r.headers["content-type"].startswith("image/svg+xml") for r in before.values())
        assert len({r.text for r in before.values()}) == len(handles) > 1
        con.execute("UPDATE agents SET display_name = 'Turna', role = 'calibrated', status = 'quarantined' WHERE handle = ?", (handles[-1],))
        con.commit()
        pdb.register_agent(con, "newcomer", "some-model")
        assert all(client.get(f"/agent/{h}.svg").text == r.text for h, r in before.items())
        assert client.get("/agent/newcomer.svg").text not in {r.text for r in before.values()}
    finally:
        con.close()


def test_agents_who_join_together_keep_their_order(client):
    con = pdb.connect()
    try:
        names = [f"together{n}" for n in range(6)]
        places = []
        for name in names:
            pdb.register_agent(con, name, "some-model")
            places.append(agent_icons.place(con, name))
        assert places == [agent_icons.place(con, n) for n in names] == list(range(places[0], places[0] + 6))
    finally:
        con.close()


def test_a_name_no_agent_has_gives_no_picture(client):
    assert client.get("/agent/nobody_here.svg").status_code == 404
