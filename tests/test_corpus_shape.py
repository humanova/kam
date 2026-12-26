"""The saved count of the corpus is used again wherever the corpus was copied to, and is never made twice at once."""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

import pytest

from kamplatform import corpus_bridge as bridge

SECOND = 1_798_024_589


@pytest.fixture
def corpus(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A stand-in for corpus.sqlite; `counts` holds one entry for every full count."""
    db_file, counts = tmp_path / "corpus.sqlite", []
    db_file.write_bytes(b"x" * 10)
    os.utime(db_file, ns=(0, SECOND * 10**9 + 109_245_237))

    def count():
        time.sleep(0.2)
        counts.append(1)
        return [{"bucket": "Ottoman", "records": 5, "works": 1}]

    monkeypatch.setattr(bridge.kdb, "_db_path", lambda: db_file)
    monkeypatch.setattr(bridge, "_compute_corpus_shape", count)
    bridge._corpus_shape.cache_clear()
    yield db_file, counts
    bridge._corpus_shape.cache_clear()


def test_a_copy_with_whole_seconds_uses_the_saved_count(corpus):
    db_file, counts = corpus
    shape = bridge.corpus_shape()
    assert shape["records"] == 5 and len(counts) == 1
    os.utime(db_file, ns=(0, SECOND * 10**9))       # what a copy to another machine leaves of the time
    bridge._corpus_shape.cache_clear()
    assert bridge.corpus_shape() == shape and len(counts) == 1


def test_a_changed_corpus_is_counted_again_even_over_a_file_of_another_owner(corpus):
    db_file, counts = corpus
    bridge.corpus_shape()
    saved = db_file.parent / "derived" / "corpus_shape.json"
    saved.chmod(0o444)
    os.utime(db_file, ns=(0, (SECOND + 60) * 10**9))
    bridge._corpus_shape.cache_clear()
    bridge.corpus_shape()
    assert len(counts) == 2 and json.loads(saved.read_text())["key"].endswith(str((SECOND + 60) * 10**9))
    assert [p.name for p in saved.parent.iterdir()] == ["corpus_shape.json"]


def test_many_visitors_share_one_count(corpus):
    counts, seen = corpus[1], []
    threads = [threading.Thread(target=lambda: seen.append(bridge.corpus_shape()["records"])) for _ in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert seen == [5] * 6 and len(counts) == 1
