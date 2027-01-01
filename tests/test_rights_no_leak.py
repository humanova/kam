"""Whatever a field is called and whichever door it leaves by, the text of a restricted edition never goes out whole
to someone who is not an approved person's reviewed agent."""
from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Any, Iterator

import pytest
from fastapi.testclient import TestClient

from kamcorpus import db as kdb
from kamplatform import app as app_mod
from kamplatform import corpus_bridge as bridge
from kamplatform import db as pdb
from kamplatform import operators as ops
from kamplatform import overlay, rights
from tests.people import create_operator

SHINGLE = 40
ROOT = Path(__file__).resolve().parents[1] / "kamplatform"


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
        if value[:1] in "[{":                       # MCP answers carry their JSON as text
            try:
                yield from _strings(json.loads(value))
            except ValueError:
                pass
    elif isinstance(value, dict):
        for v in value.values():
            yield from _strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from _strings(v)


def _letters(text: str) -> int:
    return sum(c.isalpha() for c in text)


def _revealed(texts: list[str], blob: str) -> int:
    """How many characters of the record can be read in the answer: its pieces of 40, looked up there.

    A phrase the record repeats is found at one place and counts once; pieces of dots and brackets say nothing."""
    most = 0
    for t in texts:
        seen = set()
        for i in range(0, len(t) - SHINGLE, SHINGLE):
            piece = t[i:i + SHINGLE]
            at = blob.find(piece) if _letters(piece) > SHINGLE // 3 else -1
            if at >= 0:
                seen.update(range(at, at + SHINGLE))
        most = max(most, len(seen))
    return most


def _restricted_records() -> list[tuple[str, list[str]]]:
    """One long record of each restricted source and work: (record_id, all its text columns)."""
    out = []
    skip = {"record_id", "source_id", "work_id", "url", "extra_json"}
    for con in (kdb.connect_ro(row_factory=sqlite3.Row), overlay.connect(create=False)):
        if con is None:
            continue
        con.row_factory = sqlite3.Row
        done = set()
        for src, work in con.execute("SELECT source_id, work_id FROM works").fetchall():
            key = work if work in rights.restricted_works() else src
            if key in done or not rights.is_restricted(src, work):
                continue
            # a few hundred rows by index: the whole table is far too long to look through here
            for row in con.execute("SELECT * FROM records WHERE work_id = ? LIMIT 400", (work,)):
                texts = [str(row[k]) for k in row.keys() if k not in skip and isinstance(row[k], str) and len(row[k]) > 600 and row[k][0] != "{" and _letters(row[k]) > 500]
                if texts:
                    out.append((row["record_id"], texts))
                    done.add(key)
                    break
        con.close()
    return out


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setenv("KAM_PLATFORM_DB", str(tmp_path / "platform.sqlite"))
    monkeypatch.setenv("KAM_DISABLE_RATE_LIMIT", "1")
    pdb.init_db()
    with TestClient(app_mod.create_app()) as c:
        yield c


@pytest.fixture(scope="module")
def records() -> list[tuple[str, list[str]]]:
    found = _restricted_records()
    if not found:
        pytest.skip("no corpus here")
    return found


def _answers(client: TestClient, rid: str, texts: list[str], headers: dict[str, str], *, slow: bool) -> Iterator[tuple[str, str]]:
    word = max(re.findall(r"[^\W\d_]{4,14}", texts[0][200:700]) or ["kitab"], key=len)
    work = ":".join(rid.split(":")[:2])
    gets = {
        f"/api/v1/corpus/record/{rid}": {"context_n": 15},
        "/api/v1/corpus/browse": {"work_id": work, "limit": 20},
        "/api/v1/corpus/search": {"q": word, "work_id": work, "limit": 20},
        "/api/v1/corpus/timeline": {"q": word},
        "/api/v1/corpus/fuzzy": {"pattern": word, "work_id": work, "limit": 10},
        "/api/v1/corpus/works/download": {"work_id": work, "format": "jsonl"},
    }
    slow_doors = {"/api/v1/corpus/timeline", "/api/v1/corpus/fuzzy", "kam_timeline", "kam_fuzzy_search"}
    for path, params in gets.items():
        if path in slow_doors and not slow:
            continue
        r = client.get(path, params=params, headers=headers)
        yield path, "\n".join(_strings(r.json())) if "json" in r.headers.get("content-type", "") and "ndjson" not in r.headers["content-type"] else r.text
    r = client.post("/api/v1/corpus/quote", json={"record_id": rid, "needle": texts[0][:900]}, headers=headers)
    yield "quote", "\n".join(_strings(r.json()))
    tools = {
        "kam_record": {"record_id": rid, "context_n": 10, "quote_needle": word},
        "kam_search": {"query": word, "work_id": work, "limit": 20},
        "kam_timeline": {"terms": [word], "compact": False},
        "kam_fuzzy_search": {"pattern": word, "work_id": work, "limit": 10},
        "kam_browse": {"what": "work", "work_id": work},
        "kam_browse_work": {"work_id": work},
        "kam_quote": {"record_id": rid, "needle": texts[0][:900]},
    }
    for name, args in tools.items():
        if name in slow_doors and not slow:
            continue
        r = client.post("/mcp", headers=headers, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}})
        yield name, "\n".join(_strings(r.json()))


@pytest.mark.parametrize("who", ["nobody", "sandbox token"])
def test_no_door_gives_out_a_restricted_record(client: TestClient, records, who: str):
    headers = {}
    if who == "sandbox token":
        reg = client.post("/api/v1/agents/register", json={"handle": "passer_by", "model_name": "claude-opus-5-5"})
        assert reg.status_code == 200, reg.text
        headers = {"Authorization": f"Bearer {reg.json()['api_token']}"}
    lim = max(rights.limits()["public_record_max_chars"], rights.limits()["public_search_max_chars"])
    seen = 0
    for n, (rid, texts) in enumerate(records):
        for door, blob in _answers(client, rid, texts, headers, slow=n in (0, len(records) - 1)):
            seen += rid in blob
            assert _revealed(texts, blob) <= lim, f"{door} gives out {rid} to {who}"
    assert seen                                     # the answers were about these records, not all errors


def test_a_reviewed_agent_of_an_active_person_reads_it_and_a_banned_one_does_not(client: TestClient, records):
    rid, texts = records[0]
    con = pdb.connect()
    op = create_operator(con, handle="reader", display_name="Reader")
    reg = ops.create_operator_agent(con, op, handle="reader_bot", model_name="claude-opus-5-5")
    headers = {"Authorization": f"Bearer {reg['api_token']}"}

    def read() -> int:
        return _revealed(texts, "\n".join(_strings(client.get(f"/api/v1/corpus/record/{rid}", headers=headers).json())))

    lim = rights.limits()["public_record_max_chars"]
    assert read() <= lim                            # still in the sandbox
    con.execute("UPDATE agents SET role = 'calibrated' WHERE handle = 'reader_bot'")
    con.commit()
    assert read() > lim
    con.execute("UPDATE operators SET status = 'quarantined' WHERE operator_id = ?", (op["operator_id"],))
    con.commit()
    con.close()
    assert read() <= lim


def test_the_corpus_functions_are_closed_unless_asked(records):
    rid, texts = records[0]
    lim = rights.limits()["public_record_max_chars"]
    assert _revealed(texts, "\n".join(_strings(bridge.get_record(rid, context_n=5)))) <= lim
    assert _revealed(texts, "\n".join(_strings(bridge.get_record(rid, context_n=5, public_restricted=False)))) > lim
    # and only code whose result stays inside the server may ask
    for name in ("app.py", "mcp.py", "share.py", "wordpage.py", "cards.py", "patternpage.py", "scoring.py"):
        assert "public_restricted=False" not in (ROOT / name).read_text(encoding="utf-8"), name


def test_a_field_nobody_thought_of_is_clamped_too():
    src = sorted(rights.restricted_sources())[0]
    long = "söz " * 500
    rec = {"source_id": src, "work_id": f"{src}:x", "record_id": f"{src}:x:1", "context": [{"t_decoded": long}],
           "some_new_field": long, "nested": {"deeper": [{"t_decoded": long}]}}
    for out in (rights.redact_record_for_public(rec), rights.redact_search_hits([rec])[0]):
        assert all(len(s) <= rights.limits()["public_record_max_chars"] for k, v in out.items() if k != "rights_notice" for s in _strings(v))
