"""What makes the site quick must not change what it says: the side index, the kept answers and the stored word pages."""
from __future__ import annotations

import fcntl
import json
import os
import re
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from kamplatform import app as kam_app
from kamplatform import db as pdb
from kamplatform import hit_index, overlay, pagestore, security, seed, warm, webcache, word_entry


def _fill_overlay(n: int = 60) -> None:
    works = [("press", "press:paper", None), ("modern_dict", "modern_dict:sozluk", "dict_entry"), ("chron", "chron:tarih", None)]
    con = overlay.connect()
    for source, work, _ in works:
        con.execute("INSERT INTO sources (source_id, name, created_at) VALUES (?, ?, '2026')", (source, source))
        con.execute("INSERT INTO works (work_id, source_id, title, created_at) VALUES (?, ?, ?, '2026')", (work, source, work))
    for i in range(n):
        source, work, unit = works[i % 3]
        overlay._insert_record(con, {
            "record_id": f"{work}:{(i * 7) % n:03}", "source_id": source, "work_id": work, **({"unit_type": unit} if unit else {}),
            "body": f"kitap {'deniz' if i % 2 else 'dağ'} satır {i}", "headword": "kitap" if i % 5 == 0 else None,
            "language": [None, "Turkish", "Arabic & Persian"][i % 3 if i % 4 else 0],
            "date_from": None if i % 7 == 0 else 1400 + (i * 37) % 500, "date_to": None if i % 7 == 0 else 1400 + (i * 37) % 500 + i % 9,
            "date_basis": "composition_range" if i % 6 == 0 else None,
        })
    con.commit()
    con.close()


@pytest.fixture()
def ov(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db = tmp_path / "overlay.sqlite"
    monkeypatch.setenv("KAM_OVERLAY_DB", str(db))
    monkeypatch.setenv("KAM_PLATFORM_DB", str(tmp_path / "platform.sqlite"))
    _fill_overlay()
    return db


def test_side_index_returns_the_same_hits_in_the_same_order(ov: Path):
    queries = [
        (["kitap"], {}), (["kitap"], {"limit": 7}), (["deniz", "dağ"], {"primary_first": False, "limit": 100}),
        (["kitap"], {"source": "press"}), (["kitap"], {"work_id": "chron:tarih", "limit": 5}), (["kitap"], {"dated_only": True}),
        (["kitap"], {"date_from": 1500, "date_to": 1700, "limit": 50}), (["kitap"], {"language": "Turkish"}),
        (["kitap"], {"language": "arabic", "limit": 50}), (["kitap"], {"language": "greek"}), (["yok"], {}),
        (["kitap"], {"headword_rank": lambda h: 0 if h == "kitap" else 5, "limit": 30}),
    ]
    assert not hit_index.is_current(ov)
    before = [overlay.search_overlay(t, **k) for t, k in queries]
    assert hit_index.build(ov) == hit_index.path_for(ov) and hit_index.is_current(ov)
    real, used = hit_index.top_rows, []
    hit_index.top_rows = lambda *a, **k: used.append(real(*a, **k)) or used[-1]
    try:
        assert [overlay.search_overlay(t, **k) for t, k in queries] == before
    finally:
        hit_index.top_rows = real
    assert len(used) == len(queries) and None not in used        # every answer did come from the index
    assert len(before[2]) == 60


def test_side_index_is_not_used_once_the_overlay_has_changed(ov: Path):
    hit_index.build(ov)
    con = overlay.connect()
    overlay._insert_record(con, {"record_id": "press:paper:new", "source_id": "press", "work_id": "press:paper", "body": "yepyeni"})
    con.commit()
    con.close()
    assert not hit_index.is_current(ov)
    assert [h["record_id"] for h in overlay.search_overlay(["yepyeni"])] == ["press:paper:new"]


def test_kept_answers_are_refreshed_behind_the_reader_and_never_too_old():
    state, builds = {"v": 1}, []

    def build() -> webcache.Body:
        builds.append(state["v"])
        return webcache.Body(str(state["v"]).encode(), "text/plain")

    kept = webcache.Kept(build, lambda: state["v"], rest=0, oldest=1000)
    assert kept.get().raw == b"1" and kept.get().raw == b"1" and builds == [1]
    state["v"] = 2
    assert kept.get().raw == b"1"                                # this reader does not wait
    for _ in range(200):
        if kept.get().raw == b"2":
            break
        time.sleep(0.01)
    assert kept.get().raw == b"2" and builds == [1, 2]
    strict = webcache.Kept(build, lambda: state["v"], rest=0, oldest=0)
    strict.get()
    state["v"] = 3
    assert strict.get().raw == b"3"                              # too old to be shown: this reader waits


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("KAM_PLATFORM_DB", str(tmp_path / "platform.sqlite"))
    monkeypatch.setenv("KAM_OVERLAY_DB", str(tmp_path / "overlay.sqlite"))
    monkeypatch.setenv("KAM_BACKUP_DIR", str(tmp_path / "backups"))
    monkeypatch.setenv("KAM_DISABLE_RATE_LIMIT", "1")
    security.LIMITER.reset()
    seed.seed_all(db_path=tmp_path / "platform.sqlite", reset=True)
    with TestClient(kam_app.create_app()) as c:
        yield c


def test_claims_index_lists_every_claim_a_page_shows(client: TestClient):
    full, off = [], 0
    while True:
        page = client.get(f"/api/v1/claims?limit=200&offset={off}").json()
        full += page["claims"]
        off += 200
        if off >= page["total"]:
            break
    r = client.get("/api/v1/claims/index")
    index = r.json()["claims"]
    assert [c["claim_id"] for c in index] == [c["claim_id"] for c in full]
    for a, b in zip(index, full):
        for k in ("lemma", "claim_type", "status", "date_from", "delta_years", "baseline_year", "author_handle", "audit_count"):
            assert a.get(k) == b[k]
        assert a["assertion"].get("kill_reason") == (b["assertion"].get("kill_reason") or None)
        assert len(a["assertion"].get("forms", [])) == len(b["assertion"].get("forms") or [])
    assert len(r.content) < len(client.get("/api/v1/claims?limit=200&view=list").content)
    again = client.get("/api/v1/claims/index", headers={"If-None-Match": r.headers["etag"]})
    assert again.status_code == 304 and not again.content


def test_word_findings_are_the_full_claims_of_the_word(client: TestClient):
    lemma = client.get("/api/v1/claims?status=corroborated").json()["claims"][0]["lemma"]
    found = client.get(f"/api/v1/words/{lemma}/findings").json()["claims"]
    word = client.get(f"/api/v1/words/{lemma}?include_timeline=false").json()["claims"]
    assert found and [c["claim_id"] for c in found] == [c["claim_id"] for c in word]
    assert found == [client.get(f"/api/v1/claims/{c['claim_id']}").json() for c in found]


def test_pages_and_script_are_only_sent_again_when_they_have_changed(client: TestClient):
    home = client.get("/")
    assert home.headers["content-type"].startswith("text/html")
    assert client.get("/", headers={"If-None-Match": home.headers["etag"]}).status_code == 304
    script = home.text.split('src="/static/kam-data.js')[1].split('"')[0]
    assert "immutable" in client.get("/static/kam-data.js" + script).headers["cache-control"]
    for other in ("", "?v=0"):
        assert client.get("/static/kam-data.js" + other).headers["cache-control"] == "no-cache"


def test_a_corpus_change_does_not_make_readers_wait_but_a_change_to_the_word_does(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    entry = client.get("/api/v1/words/evren?entry_only=true").json()["entry"]
    assert entry["lines"]
    con = pdb.connect()
    epoch = word_entry.corpus_epoch()
    con.execute("UPDATE word_snapshots SET corpus_epoch = ?", (word_entry.ENTRY_VERSION + "|an earlier corpus",))
    con.commit()
    builds, real = [], word_entry.get_word_entry
    monkeypatch.setattr(word_entry, "get_word_entry", lambda c, w, **k: builds.append(w) or real(c, w, **k))
    assert client.get("/w/evren/ready").json() == {"ready": True}
    assert "data-pending" not in client.get("/w/evren").text
    for _ in range(300):        # and it is being built again meanwhile
        if con.execute("SELECT corpus_epoch FROM word_snapshots WHERE lemma_norm = 'evren'").fetchone()[0] == epoch:
            break
        time.sleep(0.1)
    else:
        pytest.fail("the entry was not built again")
    assert set(builds) == {"evren"}
    # an entry made by an older version of the code is not shown, nor one whose word has changed
    con.execute("UPDATE word_snapshots SET corpus_epoch = 'v0|x', entry_json = '{\"lines\": [], \"old\": 1}'")
    con.commit()
    n = len(builds)
    client.get("/w/evren")
    assert len(builds) > n
    pdb.invalidate_word_snapshot(con, "evren")
    con.commit()
    n = len(builds)
    client.get("/w/evren")
    assert len(builds) > n
    con.close()


def test_a_running_warmer_builds_the_pages_readers_open_and_the_server_does_not(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    entry = client.get("/api/v1/words/evren?entry_only=true").json()["entry"]
    con = pdb.connect()
    con.execute("UPDATE word_snapshots SET corpus_epoch = ?", (word_entry.ENTRY_VERSION + "|an earlier corpus",))
    con.commit()
    builds, real = [], word_entry.get_word_entry
    monkeypatch.setattr(word_entry, "get_word_entry", lambda c, w, **k: builds.append(w) or real(c, w, **k))
    monkeypatch.setattr(hit_index, "is_current", lambda db: True)
    monkeypatch.setattr(hit_index, "keep_current", lambda stop: None)
    monkeypatch.setattr(warm, "order_by_date", lambda: None)
    monkeypatch.setattr(warm, "index_patterns", lambda: None)
    assert not warm.running()
    with open(warm._lock_path(), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert warm.running()
        for _ in range(2):
            assert "data-pending" not in client.get("/w/evren").text      # the old page, at once
        assert client.get("/w/evren/ready").json() == {"ready": True}
        time.sleep(0.5)
        assert builds == [] and pagestore.asked() == ["evren"]
    others = warm.missing(con)
    assert warm.waiting(con) == ["evren", *(w for w in others if w != "evren")]

    parent = [os.getppid()]
    monkeypatch.setattr(warm.os, "getppid", lambda: parent[0])
    warmer = threading.Thread(target=warm.run, args=(parent[0],), daemon=True)
    warmer.start()
    for _ in range(300):
        if builds and not pagestore.asked():
            break
        time.sleep(0.1)
    parent[0] = -1
    warmer.join(30)
    assert not warmer.is_alive() and builds[0] == "evren" and pagestore.asked() == []
    row = con.execute("SELECT entry_json, corpus_epoch FROM word_snapshots WHERE lemma_norm = 'evren'").fetchone()
    assert row[1] == word_entry.corpus_epoch() and len(json.loads(row[0])["lines"]) == len(entry["lines"])
    con.close()


def test_warmer_lists_words_with_an_origin_text_alone_after_the_others(client: TestClient):
    con = pdb.connect()
    before = warm.missing(con)
    agent = con.execute("SELECT agent_id FROM agents LIMIT 1").fetchone()[0]
    with pdb.write_tx(con):
        for word, status in (("zzçörek", "curated"), ("zzpeksimet", "pending"), (before[0], "curated")):
            con.execute("""INSERT INTO word_origin_briefs (brief_id, lemma_norm, lemma, origin_tr, origin_en, author_agent_id, status, created_at, updated_at)
                           VALUES (?, ?, ?, 'x', 'x', ?, ?, '2026-01-01', '2026-01-01')""", (f"ob_{word}", pdb.norm_lemma(word), word, agent, status))
    assert warm.missing(con) == [*before, pdb.norm_lemma("zzçörek")]     # a pending text is not shown, so it needs no page
    con.close()


def test_warmer_lists_words_with_claims_that_have_no_current_page(client: TestClient):
    con = pdb.connect()
    todo = warm.missing(con)
    assert todo and len(todo) == len(set(todo))
    word_entry.get_word_entry(con, todo[0])
    assert warm.missing(con) == todo[1:]
    con.close()


def test_prepared_pages_can_move_to_a_copy_of_the_same_corpus(client: TestClient, tmp_path, monkeypatch):
    con = pdb.connect()
    first, second = warm.missing(con)[:2]
    word_entry.get_word_entry(con, first), word_entry.get_word_entry(con, second)
    f = tmp_path / "pages.json.gz"
    n = warm.export_pages(f)
    assert n >= 2
    # the copy's files have other times, so its pages all count as out of date; and one word has changed since
    monkeypatch.setattr(word_entry, "corpus_epoch", lambda: "the copy")
    with pdb.write_tx(con):
        con.execute("INSERT INTO word_snapshot_generations (lemma_norm, generation) VALUES (?, 99) "
                    "ON CONFLICT(lemma_norm) DO UPDATE SET generation = 99", (second,))
    assert first in warm.missing(con)
    assert warm.import_pages(f) == (n - 1, 1)
    assert first not in warm.missing(con) and second in warm.missing(con)
    monkeypatch.setattr(warm, "_same_data", lambda: {"databases": "others"})
    with pytest.raises(SystemExit):
        warm.import_pages(f)


def test_a_word_page_carries_what_the_card_of_each_named_agent_says(client: TestClient):
    con = pdb.connect()
    word = con.execute("SELECT c.lemma FROM claims c JOIN audits a ON a.claim_id = c.claim_id WHERE c.status = 'corroborated'").fetchone()[0]
    con.close()
    page = client.get(f"/w/{word}").text
    data = json.loads(re.search(r"window\.KAM_WORD = (\{.*?\});</script>", page).group(1))
    named = set(re.findall(r'data-agent="([^"]+)"', page))
    assert named and named <= set(data["agents"])
    assert all(a["display_name"] and a["model_name"] for a in data["agents"].values())
    assert not re.search(r"api_token|claim_code|sha256:", json.dumps(data))
