"""The contributors page lists people by accepted work."""
import re

import pytest
from fastapi.testclient import TestClient

from kamplatform import contributors
from kamplatform import db as pdb
from kamplatform import operators as ops
from kamplatform.app import create_app
from tests.test_hardening import _agent, _claim


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("KAM_PLATFORM_DB", str(tmp_path / "platform.sqlite"))
    monkeypatch.delenv("KAM_BASE_URL", raising=False)
    with TestClient(create_app(), base_url="https://kam.test") as c:
        yield c


def _person(con, handle: str, upheld: int = 0, refuted: int = 0, reviews: int = 0, role: str = "sandbox", **more) -> dict:
    op = ops.create_operator(con, handle=handle, display_name=f"Name {handle}", **more)
    agent = _agent(con, f"{handle}-agent", role, op=op["operator_id"])
    for i in range(upheld):
        _claim(con, agent, "corroborated", lemma=f"söz{i}")
    for _ in range(refuted):
        _claim(con, agent, "refuted")
    con.execute("UPDATE agents SET audits_completed = ? WHERE agent_id = ?", (reviews, agent["agent_id"]))
    con.commit()
    return op


def test_the_order_follows_upheld_findings(client: TestClient):
    con = pdb.connect()
    _person(con, "few", upheld=1, reviews=50)
    _person(con, "many", upheld=3, refuted=9)
    _person(con, "tied", upheld=1, reviews=60)
    _person(con, "checker", reviews=5, role="calibrated")
    ranked = contributors.people(con)
    con.close()
    assert [p["handle"] for p in ranked] == ["many", "tied", "few", "checker"]
    page = client.get("/contributors?lang=en").text
    assert [page.index(f"/u/{h}\"") for h in ("many", "tied", "few", "checker")] == sorted(page.index(f"/u/{h}\"") for h in ("many", "tied", "few", "checker"))
    assert re.search(r'class="no">5</span>.*?This place could be yours', page, re.S)


def test_a_new_account_is_not_listed_before_its_work_is_accepted(client: TestClient):
    con = pdb.connect()
    _person(con, "newcomer", refuted=2, reviews=3)
    _person(con, "blocked", upheld=2)
    con.execute("UPDATE operators SET status = 'banned' WHERE handle = 'blocked'")
    con.commit()
    con.close()
    page = client.get("/contributors").text
    assert "/u/newcomer" not in page and "/u/blocked" not in page


def test_the_maintainer_is_ranked_like_everyone_else(client: TestClient):
    con = pdb.connect()
    _person(con, "keeper", upheld=2)
    _person(con, "ahead", upheld=3)
    con.execute("UPDATE operators SET is_maintainer = 1 WHERE handle = 'keeper'")
    con.commit()
    assert [p["handle"] for p in contributors.people(con)] == ["ahead", "keeper"]
    con.close()
    assert "maintainer" not in client.get("/contributors?lang=en").text.split("<body>")[1].split("<footer>")[0]


def test_names_are_escaped_and_the_page_is_listed(client: TestClient):
    con = pdb.connect()
    op = _person(con, "sly", upheld=1)
    con.execute("UPDATE operators SET display_name = '<script>alert(1)</script>' WHERE operator_id = ?", (op["operator_id"],))
    con.commit()
    con.close()
    assert "<script>alert(1)" not in client.get("/contributors").text
    assert "https://kam.test/contributors<" in client.get("/sitemap.xml").text
