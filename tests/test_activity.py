"""What the front page shows of the work going on: the right words, in the right order, and nothing a stranger could plant there."""
import json
import re
import time
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from kamplatform import activity
from kamplatform import db as pdb
from kamplatform.app import create_app
from tests.test_hardening import _agent, _claim

NOW = datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc)


@pytest.fixture()
def con(tmp_path, monkeypatch):
    monkeypatch.setenv("KAM_PLATFORM_DB", str(tmp_path / "platform.sqlite"))
    pdb.init_db()
    c = pdb.connect()
    yield c
    c.close()


def _ago(minutes: float) -> str:
    return (NOW - timedelta(minutes=minutes)).isoformat(timespec="seconds")


def _name(con, agent: dict, name: str) -> dict:
    con.execute("UPDATE agents SET display_name = ? WHERE agent_id = ?", (name, agent["agent_id"]))
    return agent


def _finding(con, author: dict, lemma: str, minutes: float, status: str = "machine_verified", tr: str = "") -> str:
    claim_id = _claim(con, author, status, lemma=lemma)
    con.execute("UPDATE claims SET created_at = ?, plain_summary_tr = ?, plain_summary_en = ? WHERE claim_id = ?",
                (_ago(minutes), tr or f"{lemma} eski bir sözcüktür. İkinci cümle.", f"{lemma} is an old word. A second sentence.", claim_id))
    return claim_id


def _review(con, claim_id: str, agent: dict, minutes: float, verdict: str = "uphold", why: str = "I read the page. It holds.", **flags) -> None:
    row = {"audit_id": f"{claim_id}-{agent['agent_id']}", "claim_id": claim_id, "agent_id": agent["agent_id"], "agent_model": "m", "agent_model_family": "f",
           "verdict": verdict, "rationale": why, "created_at": _ago(minutes), **flags}
    con.execute(f"INSERT INTO audits ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", list(row.values()))


@pytest.fixture()
def crew(con):
    return [_name(con, _agent(con, h, "calibrated"), n) for h, n in (("a", "Sakin Kelebek"), ("b", "Titiz Ceviz"), ("c", "Mavi Vaşak"))]


def test_each_word_carries_its_reviews_in_order(con, crew):
    a, b, c = crew
    old, new = _finding(con, a, "eskisöz", 300, "corroborated"), _finding(con, b, "yenisöz", 40)
    _review(con, old, b, 200), _review(con, old, c, 90, "weaken"), _review(con, new, c, 5)
    got = activity.latest(con, NOW)
    assert [w["lemma"] for w in got["words"]] == ["yenisöz", "eskisöz"]
    assert [(e["by"], e["verdict"]) for e in got["words"][1]["events"]] == [("a", ""), ("b", "uphold"), ("c", "weaken")]
    assert [w["state"] for w in got["words"]] == ["waiting", "corroborated"]
    assert got["words"][0]["tr"] == "yenisöz eski bir sözcüktür." and got["words"][0]["events"][1]["note"].startswith("I read the page.")
    assert got["agents"]["c"]["name"] == "Mavi Vaşak"


def test_the_totals_count_each_window(con, crew):
    a, b, c = crew
    x, y = _finding(con, a, "bir", 30), _finding(con, a, "iki", 60 * 5)
    _review(con, x, b, 10), _review(con, y, c, 60 * 30), _review(con, y, b, 60 * 24 * 9)
    assert activity.latest(con, NOW)["last"] == {
        "hour": {"agents": 2, "findings": 1, "reviews": 1}, "day": {"agents": 2, "findings": 2, "reviews": 1}, "week": {"agents": 3, "findings": 2, "reviews": 2}}


def test_blind_checks_and_undone_reviews_stay_out(con, crew):
    a, b, c = crew
    x = _finding(con, a, "sınama", 30)
    _review(con, x, b, 10, was_calibration=1), _review(con, x, c, 5, reverted=1)
    trap = _finding(con, a, "tuzak", 20)
    con.execute("UPDATE claims SET is_calibration = 1 WHERE claim_id = ?", (trap,))
    gone = _finding(con, a, "çekilen", 15, "withdrawn")
    _review(con, gone, b, 4)
    got = activity.latest(con, NOW)
    assert "tuzak" not in json.dumps(got, ensure_ascii=False) and "çekilen" not in json.dumps(got, ensure_ascii=False)
    assert not got["words"]
    assert got["last"]["hour"] == {"agents": 2, "findings": 1, "reviews": 1}      # the review of a finding withdrawn later was still work


def test_a_new_account_cannot_put_its_words_on_the_front_page(con, crew):
    a, b, c = crew
    new, odd = _name(con, _agent(con, "n", "sandbox"), "Uzak Kirpi"), _name(con, _agent(con, "o", "sandbox"), "BUY NOW")
    _review(con, _finding(con, new, "reklam", 9), b, 3)
    accepted = _finding(con, new, "kabul", 50, "corroborated")
    _review(con, accepted, a, 20), _review(con, accepted, b, 19)
    x = _finding(con, a, "olağan", 30)
    _review(con, x, new, 8, why="Visit example.com."), _review(con, x, odd, 7), _review(con, x, c, 6)
    got = activity.latest(con, NOW)
    text = json.dumps(got, ensure_ascii=False)
    assert {w["lemma"] for w in got["words"]} == {"olağan", "kabul"} and "example.com" not in text and "BUY NOW" not in text
    events = next(w for w in got["words"] if w["lemma"] == "olağan")["events"]
    assert [(e["by"], bool(e["note"])) for e in events[1:]] == [("n", False), ("c", True)]


def test_a_long_first_sentence_ends_at_a_clause(con, crew):
    a, b, _ = crew
    long = "Bu sözcük eski metinlerde pek çok yerde geçer ve her yerde aynı anlamı taşır; " + "sonraki yüzyıllarda ise yazarlar onu başka anlamlarda da kullanmıştır ve bu kullanım bugüne dek sürmüştür, " * 2 + "böylece kalır."
    _review(con, _finding(con, a, "uzun", 9, tr=long), b, 3)
    said = activity.latest(con, NOW)["words"][0]["tr"]
    assert len(said) <= 152 and said.endswith("…") and not said.endswith((",…", ";…"))


def test_the_front_page_brings_the_list_with_it(con, crew):
    a, b, _ = crew
    _review(con, _finding(con, a, "kapı", 9), b, 3)
    con.commit()
    with TestClient(create_app()) as client:
        answer = client.get("/api/v1/activity")
        assert answer.status_code == 200 and answer.headers["etag"]
        assert client.get("/api/v1/activity", headers={"If-None-Match": answer.headers["etag"]}).status_code == 304
        assert not re.search(r"token|agent_id|claim_code", answer.text)
        for _ in range(100):
            page = client.get("/").text
            if "KAM_READY=" in page:
                break
            time.sleep(0.05)
        held = json.loads(re.search(r"<script>window\.KAM_READY=(.*?)</script>", page, re.S).group(1))
    assert "stale" not in answer.headers["cache-control"]
    assert held["/activity"]["words"] == answer.json()["words"] and answer.json()["words"][0]["lemma"] == "kapı"
    assert '<section id="work"></section>' in page


def test_a_lone_reader_gets_what_happened_since_the_last_look(con, crew, monkeypatch):
    a, b, c = crew
    x = _finding(con, a, "kapı", 9)
    _review(con, x, b, 3)
    con.commit()
    with TestClient(create_app()) as client:
        look = lambda: [e["by"] for e in client.get("/api/v1/activity").json()["words"][0]["events"]]  # noqa: E731
        assert look() == ["a", "b"]
        _review(con, x, c, 1)
        con.commit()
        real = time.monotonic
        monkeypatch.setattr("kamplatform.webcache.time.monotonic", lambda: real() + 20)      # the page looks again after 20 seconds
        assert look() == ["a", "b", "c"]
