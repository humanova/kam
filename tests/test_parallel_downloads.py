"""Downloads that are sent piece by piece, for one reader and for many at once."""
import json
from concurrent.futures import ThreadPoolExecutor

from tests.test_hardening import _agent, _audit, _claim, _overlay_work, client, con  # noqa: F401  (con and client are fixtures)


def _many(client, url):
    def read(_):
        r = client.get(url)
        assert r.status_code == 200
        return r.text

    alone = read(0)
    with ThreadPoolExecutor(8) as pool:
        assert set(pool.map(read, range(24))) == {alone}
    return alone.splitlines()


def test_many_readers_can_download_the_findings_at_once(client, con):
    author = _agent(con, "author")
    ids = [_claim(con, author) for _ in range(230)]
    _claim(con, author, status="machine_rejected")
    _audit(con, _agent(con, "r1", "trusted_reviewer"), ids[1], "uphold")
    lines = _many(client, "/api/v1/export/nanopubs.jsonl")
    assert len(lines) == len(ids) and all(cid in json.dumps(json.loads(line)) for cid, line in zip(ids, lines))
    assert ['"kam:auditCount": 1' in line for line in lines[:3]] == [False, True, False]


def test_many_readers_can_download_a_text_at_once(client, con):
    _overlay_work("ov:download", 5)
    assert len(_many(client, "/api/v1/corpus/works/download?work_id=ov:download&format=jsonl")) == 5
