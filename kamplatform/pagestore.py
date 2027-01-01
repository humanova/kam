"""Finished pages on disk: written when somebody first asks for one, and sent as they are from then on.

They lie in a small database of their own next to platform.sqlite. It can be deleted at any time; the pages then come
back one by one. A page is good for as long as its `stamp` is, which names everything it was made from.
"""
from __future__ import annotations

import functools
import hashlib
import sqlite3
import time
import zlib
from contextlib import closing, suppress
from pathlib import Path
from typing import NamedTuple

from kamplatform import config, editions, rights


class Page(NamedTuple):
    text: str
    state: str          # the state of platform.sqlite when the page was made
    age: float          # seconds


@functools.lru_cache(maxsize=1)
def code_stamp() -> str:
    """The code and the small data files beside it, as this process loaded them."""
    h = hashlib.blake2b(digest_size=12)
    here = Path(__file__).parent
    for p in sorted([*here.glob("*.py"), *here.glob("*.json"), rights.policy_path(), editions.list_path()]):
        if p.exists():
            h.update(p.name.encode() + b"\0" + p.read_bytes())
    return h.hexdigest()


def path() -> Path:
    return config.platform_db_path().with_name("pages.sqlite")


def _connect() -> sqlite3.Connection:
    con = sqlite3.connect(path(), timeout=5)
    try:
        con.execute("PRAGMA journal_mode = WAL")
        con.execute("PRAGMA synchronous = OFF")        # nothing here is worth waiting for the disk
        con.execute("""CREATE TABLE IF NOT EXISTS pages (
                           address TEXT PRIMARY KEY, stamp TEXT NOT NULL, state TEXT NOT NULL, made_at REAL NOT NULL, body BLOB NOT NULL)""")
        con.execute("CREATE TABLE IF NOT EXISTS asked (word TEXT PRIMARY KEY, at REAL NOT NULL)")
    except sqlite3.Error:
        con.close()
        raise
    return con


def load(address: str, stamp: str) -> Page | None:
    """The kept page, if it was made from what `stamp` names. Trouble with the store never keeps a page from its reader."""
    try:
        with closing(_connect()) as con:
            row = con.execute("SELECT body, state, made_at FROM pages WHERE address = ? AND stamp = ?", (address, stamp)).fetchone()
        return Page(zlib.decompress(row[0]).decode(), row[1], time.time() - row[2]) if row else None
    except (sqlite3.Error, zlib.error):
        return None


def save(address: str, stamp: str, state: str, text: str) -> None:
    try:
        with closing(_connect()) as con, con:
            con.execute("INSERT OR REPLACE INTO pages (address, stamp, state, made_at, body) VALUES (?, ?, ?, ?, ?)",
                        (address, stamp, state, time.time(), zlib.compress(text.encode(), 6)))
    except sqlite3.Error as exc:
        print(f"page not kept: {address}: {exc}", flush=True)


def ask(word: str) -> None:
    """Note that a reader was shown an entry older than the corpus, so that the warmer (see warm) builds it before others."""
    try:
        with closing(_connect()) as con, con:
            con.execute("INSERT OR IGNORE INTO asked (word, at) VALUES (?, ?)", (word, time.time()))
    except sqlite3.Error as exc:
        print(f"not noted for building: {word}: {exc}", flush=True)


def asked() -> list[str]:
    """The words noted by `ask`, the one that has waited longest first."""
    try:
        with closing(_connect()) as con:
            return [r[0] for r in con.execute("SELECT word FROM asked ORDER BY at, word")]
    except sqlite3.Error:
        return []


def done(word: str) -> None:
    with suppress(sqlite3.Error), closing(_connect()) as con, con:
        con.execute("DELETE FROM asked WHERE word = ?", (word,))
