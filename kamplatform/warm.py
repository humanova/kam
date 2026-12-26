"""Keeps word pages ready, in a process of its own so that readers never wait for it.

It keeps the side index of the overlay current (see hit_index) and builds, one after another, the pages of words that
agents have worked on and that have no stored page for the corpus as it is now. The server starts it; `KAM_WARM=0`
turns it off. Only one runs per project folder, whoever starts it.
"""
from __future__ import annotations

import contextlib
import fcntl
import os
import subprocess
import sys
import threading
import time

from kamplatform import config
from kamplatform import db as pdb
from kamplatform import hit_index, word_entry


def missing(con) -> list[str]:
    """Words with claims whose stored page is absent or out of date, most reviewed first."""
    epoch = word_entry.corpus_epoch()
    have = {r[0] for r in con.execute("SELECT lemma_norm FROM word_snapshots WHERE corpus_epoch = ?", (epoch,))}
    words: dict[str, None] = {}
    for r in con.execute(
        """SELECT lemma FROM claims
           WHERE status NOT IN ('quarantined_reverted', 'superseded', 'withdrawn') AND trim(coalesce(lemma, '')) != ''
           GROUP BY lemma ORDER BY sum(status = 'corroborated') DESC, lemma"""
    ):
        key = word_entry.norm_lemma(r[0])
        if key not in have:
            words[key] = None
    return list(words)


def run(parent: int | None = None) -> None:
    lock = open(config.platform_db_path().with_name(".warm.lock"), "w")
    stop = threading.Event()

    def orphaned() -> bool:
        return parent is not None and os.getppid() != parent

    while True:     # another server's warmer may be at work; take over when it goes
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except OSError:
            if orphaned():
                return
            time.sleep(15)
    threading.Thread(target=hit_index.keep_current, args=(stop,), daemon=True).start()
    db = config.overlay_db_path()
    failed: set[str] = set()
    while not orphaned():
        # Without the side index a common word takes minutes, and an import would make every page stale again.
        if not hit_index.is_current(db):
            time.sleep(5)
            continue
        with contextlib.closing(pdb.connect()) as con:
            todo = [w for w in missing(con) if w not in failed]
            for word in todo[:50]:
                t = time.monotonic()
                try:
                    word_entry.get_word_entry(con, word)
                except Exception as exc:
                    failed.add(word)
                    print(f"page for {word!r} not prepared: {type(exc).__name__}: {exc}", flush=True)
                time.sleep(min(1.0, (time.monotonic() - t) / 2))
                if orphaned() or not hit_index.is_current(db):
                    break
        if not todo:
            time.sleep(20)
    stop.set()


def start() -> subprocess.Popen | None:
    if os.environ.get("KAM_WARM", "1") == "0":
        return None
    return subprocess.Popen([sys.executable, "-m", "kamplatform.warm", str(os.getpid())])


if __name__ == "__main__":
    os.nice(15)
    with contextlib.suppress(KeyboardInterrupt):
        run(int(sys.argv[1]) if len(sys.argv) > 1 else None)
