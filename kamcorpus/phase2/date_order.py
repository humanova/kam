"""A small side index that makes the text search of the base corpus fast for common words.

Finding the records that contain `bir` takes the full-text index 20 ms: there are 284,000 of them. Putting them in order
of date took seconds, because the date of every one had to be read from the 10 GB corpus file. This file keeps, for each
record, its place in that order and the few columns the search filters and counts by. It holds no texts.

It is a cache. It lives beside the corpus as `<name>.order.v<n>.sqlite`, can be deleted at any time, and is only used
while the corpus file is the one it was built from; otherwise the search reads the corpus itself, as before.
"""
from __future__ import annotations

import contextlib
import functools
import hashlib
import heapq
import os
import sqlite3
import time
from pathlib import Path

from kamcorpus import config

VERSION = "2"


def path_for(db: Path) -> Path:
    return db.with_name(f"{db.name.removesuffix('.sqlite')}.order.v{VERSION}.sqlite")


def _state(db: Path) -> str | None:
    """What the corpus file looks like from outside; None while something is being written to it."""
    log = db.with_name(db.name + "-wal")
    if not db.exists() or (log.exists() and log.stat().st_size):
        return None
    s = db.stat()
    return f"{VERSION}|{s.st_size}|{s.st_mtime_ns}"


@functools.lru_cache(maxsize=8)
def _built_from(index: Path, mtime_ns: int) -> str | None:
    try:
        with contextlib.closing(sqlite3.connect(f"file:{index}?mode=ro", uri=True)) as con:
            return con.execute("SELECT value FROM meta WHERE key = 'state'").fetchone()[0]
    except (sqlite3.Error, TypeError):
        return None


def is_current(db: Path | None = None) -> bool:
    db = db or config.corpus_db()
    index, state = path_for(db), _state(db)
    try:
        return state is not None and _built_from(index, index.stat().st_mtime_ns) == state
    except OSError:
        return False


def build(db: Path | None = None) -> Path | None:
    """Build the index for the corpus as it is now. None if there is no corpus or it was written to meanwhile."""
    db = db or config.corpus_db()
    state, out = _state(db), path_for(db)
    if state is None:
        return None
    tmp = out.with_name(f"{out.name.removesuffix('.sqlite')}.{os.getpid()}.sqlite")   # git ignores corpus/*.sqlite
    tmp.unlink(missing_ok=True)
    con = sqlite3.connect(f"file:{tmp}", uri=True)
    try:
        con.executescript("PRAGMA journal_mode = OFF; PRAGMA synchronous = OFF; PRAGMA cache_size = -200000;")
        con.execute("ATTACH ? AS c", (f"file:{db}?mode=ro",))
        con.execute("""CREATE TEMP TABLE rec AS
                       SELECT rowid AS rid, date_from, date_to, source_id, work_id, unit_type, language, script, coalesce(period, '') AS period,
                              headword, record_id NOT LIKE '%:ocr' AS not_ocr FROM c.records""")
        con.execute("CREATE TABLE names (id INTEGER PRIMARY KEY, name TEXT UNIQUE)")
        con.execute("INSERT INTO names (name) " + " UNION ".join(
            f"SELECT {c} FROM rec WHERE {c} IS NOT NULL" for c in ("source_id", "work_id", "unit_type", "language", "script", "period")))
        con.execute("""CREATE TABLE hits (
                           rid INTEGER PRIMARY KEY, place INTEGER NOT NULL, date_from INTEGER, date_to INTEGER,
                           source_id INTEGER, work_id INTEGER, unit_type INTEGER, language INTEGER, script INTEGER, period INTEGER, headword TEXT)""")
        con.execute("""INSERT INTO hits
                       SELECT r.rid, r.place, r.date_from, r.date_to, s.id, w.id, u.id, l.id, c.id, p.id, r.headword
                       FROM (SELECT *, row_number() OVER (ORDER BY date_from IS NULL, date_from, source_id, not_ocr, rid) AS place FROM rec) r
                       LEFT JOIN names s ON s.name = r.source_id LEFT JOIN names w ON w.name = r.work_id
                       LEFT JOIN names u ON u.name = r.unit_type LEFT JOIN names l ON l.name = r.language
                       LEFT JOIN names c ON c.name = r.script LEFT JOIN names p ON p.name = r.period ORDER BY r.rid""")
        con.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
        con.execute("INSERT INTO meta VALUES ('state', ?)", (state,))
        con.commit()
        con.close()
        if _state(db) != state:
            return None
        os.replace(tmp, out)
        return out
    finally:
        con.close()
        tmp.unlink(missing_ok=True)


def attach(con: sqlite3.Connection, db: Path | None = None) -> bool:
    """Make the index available to searches over `con`, a connection to the corpus, if it is current."""
    db = db or config.corpus_db()
    if not is_current(db):
        return False
    try:
        con.execute("ATTACH ? AS o", (f"file:{path_for(db)}?mode=ro",))
        con.execute("PRAGMA temp_store = MEMORY")
        return True
    except sqlite3.Error:
        return False


def attached(con: sqlite3.Connection) -> bool:
    return any(r[1] == "o" for r in con.execute("PRAGMA database_list"))


def _ids(con, names) -> str:
    """The ids of `names`, for an IN (…); a name the corpus does not have matches nothing."""
    names = sorted(names)
    found = [r[0] for r in con.execute(f"SELECT id FROM o.names WHERE name IN ({','.join('?' * len(names))})", names)]
    return ",".join(map(str, found)) or "NULL"


def _language(con, language: str, language_is) -> str:
    ids = [str(i) for i, name in con.execute("SELECT id, name FROM o.names") if language_is(name, language.lower())]
    return f"h.language IN ({','.join(ids) or 'NULL'})"


def _matches(con, q: str) -> tuple[str, str, list]:
    """The matches of `q` with their row in the index: FROM clause, condition and its arguments. The full-text index
    needs most of a second for `ka*`, thousands of words, so what it finds is kept for the next question on this connection."""
    if "*" not in q:
        return "FROM n.records_norm x CROSS JOIN o.hits h ON h.rid = x.rowid", "x.sk MATCH ?", [q]
    table = "found_" + hashlib.md5(q.encode()).hexdigest()
    con.execute(f"CREATE TEMP TABLE IF NOT EXISTS {table} AS SELECT rowid AS rid FROM n.records_norm x WHERE x.sk MATCH ?", [q])
    return f"FROM temp.{table} x CROSS JOIN o.hits h ON h.rid = x.rid", "1", []


def _places(con, source, work_id, exclude_sources, exclude_works, exclude_units) -> list[str]:
    out = [f"h.{col} IN ({_ids(con, [val])})" for col, val in (("source_id", source), ("work_id", work_id)) if val]
    for col, vals in (("source_id", exclude_sources), ("work_id", exclude_works), ("unit_type", exclude_units)):
        if vals and (ids := _ids(con, vals)) != "NULL":
            out.append(f"(h.{col} IS NULL OR h.{col} NOT IN ({ids}))")
    return out


def first_rows(con, q, *, limit, undated, source=None, work_id=None, date_from=None, date_to=None,
               exclude_sources=None, exclude_works=None, exclude_units=None, manifest_dated_works=None, manifest_limit=0,
               language=None, language_is=None, headword_rank=None) -> list[int]:
    """Rowids of what kamcorpus.phase2.search.search lists for `q`, in its order: the first dated records, the first
    of the undated ones whose works a manifest dates, and the first `undated` undated ones."""
    found, matches, args = _matches(con, q)
    where = [matches, *_places(con, source, work_id, exclude_sources, exclude_works, exclude_units)]
    if language:
        where.append(_language(con, language, language_is))
    base = " AND ".join(where)
    dates, date_args = "", []
    if date_from is not None:
        dates += " AND coalesce(h.date_to, h.date_from) >= ?"
        date_args.append(int(date_from))
    if date_to is not None:
        dates += " AND coalesce(h.date_from, h.date_to) <= ?"
        date_args.append(int(date_to))
    order = "h.place"
    if headword_rank:
        con.create_function("headword_rank", 1, headword_rank, deterministic=True)
        order = "headword_rank(h.headword), h.place"
    out = [r[0] for r in con.execute(f"SELECT h.rid {found} WHERE {base}{dates} AND h.date_from IS NOT NULL ORDER BY {order} LIMIT ?",
                                     [*args, *date_args, limit])]
    if manifest_dated_works:
        out += [r[0] for r in con.execute(
            f"SELECT h.rid {found} JOIN o.names w ON w.id = h.work_id WHERE {base} AND h.date_from IS NULL "
            f"AND h.work_id IN ({_ids(con, manifest_dated_works)}) ORDER BY w.name, h.rid LIMIT ?", [*args, manifest_limit])]
    if undated > 0:
        out += [r[0] for r in con.execute(f"SELECT h.rid {found} WHERE {base} AND h.date_from IS NULL ORDER BY {order} LIMIT ?",
                                          [*args, undated])]
    return out


def undated(con, q, *, keep, by_record, limit, source=None, work_id=None, exclude_sources=None, exclude_works=None,
            exclude_units=None) -> tuple[int, list[int]]:
    """How many undated records match `q` and pass `keep`, and the rowids of the first `limit` of them. Records alike in
    source, work, kind, language and script are judged once, except in works where `by_record(work, source)` says that
    it depends on the record."""
    found, matches, args = _matches(con, q)
    where = [matches, "h.date_from IS NULL", *_places(con, source, work_id, exclude_sources, exclude_works, exclude_units)]
    names = dict(con.execute("SELECT id, name FROM o.names"))
    cols = ("source_id", "work_id", "unit_type", "language", "script")
    alike: dict[tuple, list[int]] = {}
    for *k, rid in con.execute(f"SELECT {', '.join('h.' + c for c in cols)}, coalesce(h.headword, '') <> '', h.rid {found} "
                               f"WHERE {' AND '.join(where)}", args):
        alike.setdefault(tuple(k), []).append(rid)
    n, first = 0, []
    for (*k, headword), rids in alike.items():
        d = {**dict(zip(cols, map(names.get, k))), "headword": "…" if headword else None, "record_id": None}
        if by_record(d["work_id"], d["source_id"]):
            for i in range(0, len(rids), 500):
                part = rids[i:i + 500]
                ids = dict(con.execute(f"SELECT rowid, record_id FROM records WHERE rowid IN ({','.join('?' * len(part))})", part))
                rids[i:i + 500] = [r if keep({**d, "record_id": ids[r]}) else 0 for r in part]
            rids = [r for r in rids if r]
        elif not keep(d):
            continue
        n += len(rids)
        first += heapq.nsmallest(limit, rids)
    return n, sorted(first)[:limit]


def counts(con, q, *, language=None, language_is=None) -> list[tuple]:
    """(source, period, records, earliest year) for `q`, the earliest first."""
    found, matches, args = _matches(con, q)
    where = matches + (" AND " + _language(con, language, language_is) if language else "")
    return [tuple(r) for r in con.execute(
        f"""SELECT s.name, p.name, g.n, g.earliest
            FROM (SELECT h.source_id, h.period, count(*) AS n, min(h.date_from) AS earliest {found} WHERE {where} GROUP BY 1, 2) g
            JOIN o.names s ON s.id = g.source_id JOIN o.names p ON p.id = g.period
            ORDER BY g.earliest IS NULL, g.earliest, s.name, p.name""", args)]


if __name__ == "__main__":
    t = time.time()
    print(build(), f"{time.time() - t:.0f} s")
