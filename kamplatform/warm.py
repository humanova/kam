"""Keeps word pages ready, in a process of its own so that readers never wait for it.

It builds the date index of the base corpus (see date_order), keeps the side index of the overlay (see hit_index) and the pattern index (see pattern_index)
current and gathers, one after another, the stored words that are older than the corpus as it is now: first those whose
page a reader has opened (see pagestore.ask), then those that agents have worked on. The server starts it; `KAM_WARM=0`
turns it off. Only one runs per project folder, whoever starts it.
"""
from __future__ import annotations

import contextlib
import fcntl
import gzip
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
from itertools import chain
from pathlib import Path

from kamcorpus import config as corpus_config
from kamcorpus.phase2 import date_order
from kamplatform import config
from kamplatform import db as pdb
from kamplatform import hit_index, pagestore, pattern_index, word_entry


def missing(con) -> list[str]:
    """Words whose stored page is absent or out of date: those with claims, most reviewed first, then those with an origin text alone."""
    epoch = word_entry.corpus_epoch()
    have = {r[0] for r in con.execute("SELECT lemma_norm FROM word_snapshots WHERE corpus_epoch = ?", (epoch,))}
    words: dict[str, None] = {}
    with_claims = """SELECT lemma FROM claims
                     WHERE status NOT IN ('quarantined_reverted', 'superseded', 'withdrawn') AND trim(coalesce(lemma, '')) != ''
                     GROUP BY lemma ORDER BY sum(status = 'corroborated') DESC, lemma"""
    with_text = "SELECT lemma FROM word_origin_briefs WHERE status IN ('reviewed', 'curated') ORDER BY status DESC, lemma"
    for r in chain(con.execute(with_claims), con.execute(with_text)):
        key = word_entry.norm_lemma(r[0])
        if key not in have:
            words[key] = None
    return list(words)


def _lock_path() -> Path:
    return config.platform_db_path().with_name(".warm.lock")


def running() -> bool:
    """Whether a warmer is at work for this project folder, whoever started it."""
    try:
        with open(_lock_path()) as f:
            fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)      # shared, so that two who look do not see each other
        return False
    except FileNotFoundError:
        return False
    except OSError:
        return True


def waiting(con) -> list[str]:
    """The words to build now, in order: what readers have opened, then what is `missing`."""
    return list(dict.fromkeys([*pagestore.asked(), *missing(con)]))


def index_patterns() -> subprocess.Popen | None:
    """Rebuild the pattern index, if it is out of date, behind everything else the machine has to do."""
    if all(pattern_index.is_current(p) for _, p in pattern_index.databases() if p.exists()):
        return None
    workers = max(1, (os.cpu_count() or 2) // 2)
    return subprocess.Popen([sys.executable, "-m", "kamplatform.pattern_index", str(workers)], preexec_fn=lambda: os.nice(15))


def order_by_date() -> None:
    """Build the date index of the base corpus if it is missing. The base corpus does not change while Kam runs."""
    try:
        if not date_order.is_current():
            date_order.build()
    except (OSError, sqlite3.Error) as exc:
        print(f"date index not built: {exc}", flush=True)


def run(parent: int | None = None) -> None:
    lock = open(_lock_path(), "w")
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
    threading.Thread(target=order_by_date, daemon=True).start()
    db = config.overlay_db_path()
    failed: set[str] = set()
    indexing, next_try = None, 0.0
    while not orphaned():
        # Without the side index a common word takes minutes, and an import would make every page stale again.
        if not hit_index.is_current(db):
            time.sleep(5)
            continue
        if (indexing is None or indexing.poll() is not None) and time.monotonic() >= next_try:
            indexing, next_try = index_patterns(), time.monotonic() + 300      # an import may outdate it while it is built
        with contextlib.closing(pdb.connect()) as con:
            todo = [w for w in waiting(con) if w not in failed]
            for word in todo[:10]:      # then look again: a reader may have opened another page
                t = time.monotonic()
                try:
                    word_entry.get_word_entry(con, word)
                except Exception as exc:
                    failed.add(word)
                    print(f"page for {word!r} not prepared: {type(exc).__name__}: {exc}", flush=True)
                pagestore.done(word)
                time.sleep(min(1.0, (time.monotonic() - t) / 2))
                if orphaned() or not hit_index.is_current(db):
                    break
        if not todo:
            time.sleep(5)
    stop.set()
    if indexing and indexing.poll() is None:
        indexing.terminate()


def _same_data() -> dict:
    """What two copies of the corpus have in common whatever happened to the files' times on the way."""
    h = hashlib.sha256()
    for d in corpus_config.manifest_dirs():
        for p in sorted(d.glob("*.yaml")):
            h.update(p.name.encode() + b"\0" + p.read_bytes() + b"\0")
    dbs = (config.overlay_db_path(), corpus_config.corpus_db())
    return {"entry_version": f"{word_entry.ENTRY_VERSION}|{word_entry.ENTRY_RULES}", "manifests": h.hexdigest(),
            "databases": [[p.stat().st_size, int(p.stat().st_mtime)] if p.exists() else None for p in dbs]}


def export_pages(path: Path) -> int:
    """Write the prepared pages to a file, for a server that has a copy of the same corpus."""
    with contextlib.closing(pdb.connect()) as con:
        rows = con.execute("SELECT lemma_norm, lemma, entry_json, built_at FROM word_snapshots WHERE corpus_epoch = ?",
                           (word_entry.corpus_epoch(),)).fetchall()
        pages = [[*r, word_entry._snapshot_generation(con, r[0])] for r in rows]
    with gzip.open(path, "wt", encoding="utf-8") as f:
        json.dump({"data": _same_data(), "pages": pages}, f, ensure_ascii=False)
    return len(pages)


def import_pages(path: Path) -> tuple[int, int]:
    """Take over pages prepared elsewhere. Returns (taken, left out because the word has changed since)."""
    with gzip.open(path, "rt", encoding="utf-8") as f:
        got = json.load(f)
    if got["data"] != _same_data():
        raise SystemExit("These pages were prepared from other texts than the ones here; nothing was changed.")
    epoch, taken = word_entry.corpus_epoch(), 0
    with contextlib.closing(pdb.connect()) as con:
        for i in range(0, len(got["pages"]), 100):       # short writes, so a running server is not held up
            with pdb.write_tx(con):
                for norm, lemma, entry, built_at, generation in got["pages"][i:i + 100]:
                    if word_entry._snapshot_generation(con, norm) != generation:
                        continue
                    con.execute("""INSERT INTO word_snapshots (lemma_norm, lemma, entry_json, corpus_epoch, built_at)
                                   VALUES (?, ?, ?, ?, ?)
                                   ON CONFLICT(lemma_norm) DO UPDATE SET lemma = excluded.lemma, entry_json = excluded.entry_json,
                                     corpus_epoch = excluded.corpus_epoch, built_at = excluded.built_at""",
                                (norm, lemma, entry, epoch, built_at))
                    taken += 1
    return taken, len(got["pages"]) - taken


def start() -> subprocess.Popen | None:
    if os.environ.get("KAM_WARM", "1") == "0":
        return None
    return subprocess.Popen([sys.executable, "-m", "kamplatform.warm", str(os.getpid())])


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "export":
        print(f"{export_pages(Path(sys.argv[2]))} pages written")
        raise SystemExit
    if len(sys.argv) == 3 and sys.argv[1] == "import":
        print("{} pages taken over, {} left out".format(*import_pages(Path(sys.argv[2]))))
        raise SystemExit
    os.nice(15)
    with contextlib.suppress(KeyboardInterrupt):
        run(int(sys.argv[1]) if len(sys.argv) > 1 else None)
