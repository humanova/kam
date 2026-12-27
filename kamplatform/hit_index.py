"""A small side index that makes overlay search fast for common words.

Finding the lines that contain `su` takes the full-text index about 10 ms: there are 360,000 of them. Putting them in
order took half a minute, because the sort key of every hit had to be read from the 16 GB overlay file, one by one.
This file keeps those sort keys together: for each full-text row, its place in the two orders that
`overlay.search_overlay` uses, and the few columns it filters by. It also answers how many undated lines match, which
otherwise means reading every matching page.

It is a cache. It lives beside the overlay as `<name>.hits.v<n>.sqlite`, can be deleted at any time, and is only used while
the overlay is byte for byte the one it was built from; otherwise the search reads the overlay itself, as before.
"""
from __future__ import annotations

import contextlib
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Callable

from kamplatform import config, index_state

VERSION = "2"
SETTLE_SECONDS = 60      # an import writes for a long time: wait until the overlay has been still this long
_build_lock = threading.Lock()


def path_for(overlay_db: Path) -> Path:
    # the version is in the name: an older and a newer server running side by side must not replace each other's file
    return overlay_db.with_name(f"{overlay_db.name.removesuffix('.sqlite')}.hits.v{VERSION}.sqlite")


def _state(overlay_db: Path) -> str:
    from kamplatform import overlay

    return f"{VERSION}|{overlay._db_state(overlay_db)}|{overlay.primary_order_sql()}"


def is_current(overlay_db: Path) -> bool:
    p = path_for(overlay_db)
    return p.exists() and index_state.belongs(p, overlay_db, _state(overlay_db))


def build(overlay_db: Path | None = None) -> Path | None:
    """Build the index for the overlay as it is now. None if the overlay was written to meanwhile."""
    from kamplatform import overlay

    db = overlay_db or config.overlay_db_path()
    if not db.exists():
        return None
    with _build_lock:
        state, out = _state(db), path_for(db)
        tmp = out.with_name(f"{out.name.removesuffix(".sqlite")}.{os.getpid()}.sqlite")   # git ignores corpus/*.sqlite
        tmp.unlink(missing_ok=True)
        con = sqlite3.connect(str(tmp), timeout=30.0)
        try:
            con.executescript("PRAGMA journal_mode = OFF; PRAGMA synchronous = OFF; PRAGMA cache_size = -200000;")
            con.execute("ATTACH ? AS ov", (f"{db}",))
            con.execute("BEGIN")
            con.execute(
                f"""CREATE TEMP TABLE rec AS
                    SELECT r.record_id, r.rowid AS rec_rowid, r.date_from, r.date_to, r.language, r.headword, r.unit_type, r.period,
                           row_number() OVER (ORDER BY {overlay.primary_order_sql()}, {overlay.PLAIN_ORDER_SQL}) AS primary_place,
                           row_number() OVER (ORDER BY {overlay.PLAIN_ORDER_SQL}) AS plain_place
                    FROM ov.records r"""
            )
            con.execute("CREATE UNIQUE INDEX temp.rec_id ON rec(record_id)")
            con.execute(
                """CREATE TABLE hits (
                       fts_rowid INTEGER PRIMARY KEY, rec_rowid INTEGER NOT NULL,
                       primary_place INTEGER NOT NULL, plain_place INTEGER NOT NULL,
                       date_from INTEGER, date_to INTEGER, source_id INTEGER, work_id INTEGER, language INTEGER, headword TEXT,
                       unit_type INTEGER, period INTEGER)"""
            )
            con.execute("CREATE TABLE names (id INTEGER PRIMARY KEY, name TEXT UNIQUE)")
            con.execute("CREATE TEMP TABLE fts AS SELECT rowid AS fts_rowid, record_id, source_id, work_id FROM ov.records_fts")
            con.execute(
                """INSERT OR IGNORE INTO names (name)
                   SELECT source_id FROM fts UNION SELECT work_id FROM fts UNION SELECT language FROM rec WHERE language IS NOT NULL
                   UNION SELECT unit_type FROM rec WHERE unit_type IS NOT NULL UNION SELECT period FROM rec WHERE period IS NOT NULL"""
            )
            con.execute(
                """INSERT INTO hits
                   SELECT f.fts_rowid, r.rec_rowid, r.primary_place, r.plain_place, r.date_from, r.date_to, s.id, w.id, l.id, r.headword, u.id, p.id
                   FROM fts f JOIN rec r ON r.record_id = f.record_id
                   LEFT JOIN names s ON s.name = f.source_id LEFT JOIN names w ON w.name = f.work_id
                   LEFT JOIN names l ON l.name = r.language
                   LEFT JOIN names u ON u.name = r.unit_type LEFT JOIN names p ON p.name = r.period
                   ORDER BY f.fts_rowid"""
            )
            con.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
            con.executemany("INSERT INTO meta VALUES (?, ?)", index_state.notes(db, state))
            con.execute("COMMIT")
            con.close()
            if _state(db) != state:
                return None
            os.replace(tmp, out)
            return out
        finally:
            con.close()
            tmp.unlink(missing_ok=True)


def top_rows(
    con: sqlite3.Connection,
    overlay_db: Path,
    fts_query: str,
    *,
    limit: int,
    primary: bool,
    source: str | None = None,
    work_id: str | None = None,
    dated_only: bool = False,
    date_from: int | None = None,
    date_to: int | None = None,
    language: str | None = None,
    language_is: Callable[[str | None, str], Any] | None = None,
    headword_rank: Callable[[str | None], int] | None = None,
) -> list[int] | None:
    """Rowids in `records` of the first `limit` hits, in order; None if there is no index for this overlay.

    `con` is an open connection to the overlay."""
    if not is_current(overlay_db):
        return None
    try:
        con.execute("ATTACH ? AS side", (str(path_for(overlay_db)),))
    except sqlite3.Error:
        return None
    try:
        where, args = ["records_fts MATCH ?"], [fts_query]
        for col, value in (("source_id", source), ("work_id", work_id)):
            if value:
                where.append(f"h.{col} = (SELECT id FROM side.names WHERE name = ?)")
                args.append(value)
        if date_from is not None:
            where.append("coalesce(h.date_to, h.date_from) >= ?")
            args.append(int(date_from))
        if date_to is not None:
            where.append("coalesce(h.date_from, h.date_to) <= ?")
            args.append(int(date_to))
        if dated_only:
            where.append("h.date_from IS NOT NULL")
        if language and language_is:
            # a hit without a language is judged too, as in the full search
            ids = [i for i, name in con.execute("SELECT id, name FROM side.names WHERE id IN (SELECT DISTINCT language FROM side.hits)")
                   if language_is(name, language)]
            cond = f"h.language IN ({','.join(map(str, ids)) or 'NULL'})"
            where.append(f"({cond} OR h.language IS NULL)" if language_is(None, language) else cond)
        order = "h.primary_place" if primary else "h.plain_place"
        if headword_rank:
            con.create_function("headword_rank", 1, headword_rank, deterministic=True)
            order = f"headword_rank(h.headword), {order}"
        rows = con.execute(
            f"""SELECT h.rec_rowid FROM records_fts CROSS JOIN side.hits h ON h.fts_rowid = records_fts.rowid
                WHERE {' AND '.join(where)} ORDER BY {order} LIMIT ?""",
            [*args, limit],
        ).fetchall()
        return [r[0] for r in rows] if is_current(overlay_db) else None
    except sqlite3.OperationalError:
        return None
    finally:
        with contextlib.suppress(sqlite3.Error):
            con.execute("DETACH side")


def undated_groups(con: sqlite3.Connection, overlay_db: Path, fts_query: str, *, source: str | None = None,
                   work_id: str | None = None, sample: int = 5) -> list[dict[str, Any]] | None:
    """Undated hits per work and kind of record: how many, and the rowids of the first few. None without an index."""
    if not is_current(overlay_db):
        return None
    try:
        con.execute("ATTACH ? AS side", (str(path_for(overlay_db)),))
    except sqlite3.Error:
        return None
    try:
        where, args = ["records_fts MATCH ?", "h.date_from IS NULL"], [fts_query]
        for col, value in (("source_id", source), ("work_id", work_id)):
            if value:
                where.append(f"h.{col} = (SELECT id FROM side.names WHERE name = ?)")
                args.append(value)
        names = dict(con.execute("SELECT id, name FROM side.names"))
        keys = ("source_id", "work_id", "unit_type", "language", "period")
        groups: dict[tuple, dict[str, Any]] = {}
        for *k, row in con.execute(
                f"""SELECT {', '.join('h.' + c for c in keys)}, h.rec_rowid
                    FROM records_fts CROSS JOIN side.hits h ON h.fts_rowid = records_fts.rowid
                    WHERE {' AND '.join(where)}""", args):
            g = groups.setdefault(tuple(k), {**{c: names.get(i) for c, i in zip(keys, k)}, "count": 0, "rows": []})
            g["count"] += 1
            if len(g["rows"]) < sample:
                g["rows"].append(row)
        return list(groups.values()) if is_current(overlay_db) else None
    except sqlite3.OperationalError:
        return None
    finally:
        with contextlib.suppress(sqlite3.Error):
            con.execute("DETACH side")


def keep_current(stop: threading.Event, every: float = 20.0) -> None:
    """Rebuild the index whenever the overlay has changed and has then been left alone for a minute."""
    db = config.overlay_db_path()
    seen, since = None, 0.0
    while not stop.is_set():
        try:
            state = _state(db) if db.exists() else None
            if state != seen:
                seen, since = state, time.monotonic()
                wal = db.with_name(db.name + "-wal")
                written = max((f.stat().st_mtime for f in (db, wal) if f.exists()), default=0.0)
                since -= max(0.0, time.time() - written)
            if state and time.monotonic() - since >= SETTLE_SECONDS and not is_current(db):
                build(db)
        except (OSError, sqlite3.Error) as exc:
            print(f"search index not rebuilt: {exc}", flush=True)
        stop.wait(every)


if __name__ == "__main__":
    t = time.time()
    print(build(), f"{time.time() - t:.0f} s")
