"""Whether a side index still belongs to its database.

An index holds as long as the database file and its write log are the ones it was built from. One change is no change:
when SQLite folds the log into the file, both files change and the contents do not. The index is then kept, once,
if the contents look the same, and from then on belongs to the file as it now is.
"""
from __future__ import annotations

import contextlib
import functools
import hashlib
import sqlite3
from pathlib import Path


def _log(db: Path) -> Path:
    return db.with_name(db.name + "-wal")


def has_log(db: Path) -> bool:
    log = _log(db)
    return log.exists() and log.stat().st_size > 0


@functools.lru_cache(maxsize=8)
def _contents_at(db: Path, state: str) -> str:
    return contents(db)


def contents(db: Path) -> str:
    """How many records there are, the last one, and the state of the full-text index, which changes with every text."""
    with contextlib.closing(sqlite3.connect(f"file:{db}?mode=ro", uri=True)) as con:
        out = [con.execute("SELECT count(*), max(rowid) FROM records").fetchone()]
        with contextlib.suppress(sqlite3.Error):
            out.append(hashlib.sha256(con.execute("SELECT block FROM records_fts_data WHERE id = 10").fetchone()[0]).hexdigest())
    return repr(out)


def notes(db: Path, state: str) -> list[tuple[str, str]]:
    """What a new index writes into its `meta` table."""
    return [("state", state), *([("contents", contents(db))] if has_log(db) else [])]


def belongs(index: Path, db: Path, state: str) -> bool:
    try:
        with contextlib.closing(sqlite3.connect(f"file:{index}?mode=ro", uri=True)) as con:
            meta = dict(con.execute("SELECT key, value FROM meta WHERE key IN ('state', 'contents')"))
        if meta.get("state") == state:
            return True
        if "contents" not in meta or has_log(db) or meta["contents"] != _contents_at(db, state):
            return False
        with contextlib.closing(sqlite3.connect(index, timeout=10)) as con, con:
            con.execute("UPDATE meta SET value = ? WHERE key = 'state'", (state,))
            con.execute("DELETE FROM meta WHERE key = 'contents'")
        return True
    except sqlite3.Error:
        return False
