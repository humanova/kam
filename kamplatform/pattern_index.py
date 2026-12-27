"""A side index that lets one pattern search every text at once, earliest matches first.

A regular expression has to be tried on the text itself, and the texts are 5 GB. This index says which records can
possibly match: it holds the three-letter sequences of every record, with spelling differences folded away
(ḳ/q/k, γ/ğ/g, ï/ı/i, Cyrillic look-alikes). The letters a pattern requires (`[qk]a[bp]ı[gğ]` needs `kap` or `kab`, …)
pick a few hundred candidates, and only those are read and tried with the real pattern. It never decides a match.

Records are numbered in the order of their dates, so the candidates come out earliest first and a search can stop as
soon as it has enough. The index is a cache: `<database>.patterns.<n>.sqlite` beside each database, safe to delete,
used only while the database is the one it was built from.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import sqlite3
import sys
import threading
import time
import unicodedata
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path
from typing import Any, Iterable, Iterator

from kamcorpus import legacy_font
from kamcorpus.phase2.search import HOMOGLYPH
from kamplatform import config, index_state

VERSION = "1"
BLOCK = 2000            # candidates read at a time, four times as many with each further block
PARTS = 8
FIELDS = ("transliteration", "transcription", "headword", "original_script", "gloss", "body")
_BRACKETS = re.compile(r"(?<=\w)[\[\]()<>]+(?=\w)")
_SPECIAL = {"ä": "e", "ə": "e", "ӛ": "e", "æ": "e", "ı": "i", "ɨ": "i", "ɯ": "i", "ŋ": "n", "γ": "g", "ɣ": "g", "δ": "d",
            "q": "k", "x": "h", "χ": "h", "j": "y"}


class _Fold(dict):
    """Letter -> the letter(s) it is indexed under. Coarser than every spelling rule the search itself applies."""

    def __missing__(self, code: int) -> str:
        ch = chr(code)
        ch = ch.translate(HOMOGLYPH)
        out = ""
        for c in ch.lower():
            if c in _SPECIAL:
                out += _SPECIAL[c]
                continue
            for d in unicodedata.normalize("NFKD", c).lower():
                if unicodedata.category(d) in ("Mn", "Me"):
                    continue
                d = d.translate(HOMOGLYPH)
                out += _SPECIAL.get(d, d) if d.isalnum() else " "
        self[code] = out
        return out


FOLD = _Fold()


def folded_words(texts: Iterable[str]) -> str:
    """The different words of a record, folded; the order of words is not kept."""
    words: set[str] = set()
    for t in texts:
        words.update(t.translate(FOLD).split())
        if "[" in t or "(" in t or "<" in t:      # k[ö]r is looked for as kör too
            words.update(_BRACKETS.sub("", t).translate(FOLD).split())
    return f" {' '.join(words)} "


# ---------------------------------------------------------------- which letters does a pattern require?

_MANY = 40          # more alternatives than this say too little to be worth looking up


def _cross(a: set[str], b: set[str]) -> set[str]:
    return {x + y for x in a for y in b}


def _ends(s: set[str], side: str) -> set[str]:
    """The first or last two letters of each string: all that can still form a new sequence with a neighbour."""
    out = {x[:2] if side == "pre" else x[-2:] for x in s}
    if len(out) > _MANY:
        out = {x[:1] if side == "pre" else x[-1:] for x in s}
    return out if len(out) <= _MANY else {""}


def _need(strings: set[str]) -> Any:
    """What a record must hold to contain one of `strings`. True: nothing can be said."""
    alts = set()
    for s in strings:
        grams = frozenset(s[i:i + 3] for i in range(len(s) - 2) if s[i + 1] != " ")
        if not grams:
            return True
        alts.add(grams)
    return _any([_all(sorted(g)) for g in alts])


def _all(parts: list[Any]) -> Any:
    parts = [p for p in parts if p is not True]
    return True if not parts else parts[0] if len(parts) == 1 else ("AND", parts)


def _any(parts: list[Any]) -> Any:
    if any(p is True for p in parts):
        return True
    return parts[0] if len(parts) == 1 else ("OR", parts)


class _Piece:
    """What is known of the text one part of a pattern matches: all its forms, or how it begins and ends."""

    def __init__(self, exact: set[str] | None, pre: set[str] | None = None, suf: set[str] | None = None, need: Any = True):
        if exact is not None and len(exact) > _MANY:
            pre, suf, need, exact = _ends(exact, "pre"), _ends(exact, "suf"), _all([need, _need(exact)]), None
        self.exact, self.need = exact, need
        self.pre = exact if exact is not None else pre
        self.suf = exact if exact is not None else suf

    def then(self, other: "_Piece") -> "_Piece":
        if self.exact is not None and other.exact is not None:
            return _Piece(_cross(self.exact, other.exact), need=_all([self.need, other.need]))
        need = [self.need, other.need, _need(_cross(_ends(self.suf, "suf"), _ends(other.pre, "pre")))]
        need += [_need(p.exact) for p in (self, other) if p.exact is not None]
        pre = _cross(self.exact, other.pre) if self.exact is not None else self.pre
        suf = _cross(self.suf, other.exact) if other.exact is not None else other.suf
        return _Piece(None, _ends(pre, "pre"), _ends(suf, "suf"), _all(need))

    def whole(self) -> Any:
        return _all([self.need, _need(self.exact)]) if self.exact is not None else self.need


_EMPTY, _UNKNOWN = _Piece({""}), _Piece(None, {""}, {""})


def _either(pieces: list[_Piece]) -> _Piece:
    if all(p.exact is not None and p.need is True for p in pieces):
        return _Piece(set().union(*(p.exact for p in pieces)))
    return _Piece(None, _ends(set().union(*(p.pre for p in pieces)), "pre"),
                  _ends(set().union(*(p.suf for p in pieces)), "suf"), _any([p.whole() for p in pieces]))


def _letters(items: list) -> _Piece:
    out: set[str] = set()
    for op, arg in items:
        name = str(op)
        if name == "LITERAL":
            out.add(FOLD[arg])
        elif name == "RANGE" and arg[1] - arg[0] < 64:
            out.update(FOLD[c] for c in range(arg[0], arg[1] + 1))
        else:
            return _UNKNOWN
    return _Piece(out) if len(out) <= 14 else _UNKNOWN


def _walk(seq: Any) -> _Piece:
    cur = _EMPTY
    for op, arg in seq:
        name = str(op)
        if name == "LITERAL":
            nxt = _Piece({FOLD[arg]})
        elif name == "IN":
            nxt = _letters(arg)
        elif name == "BRANCH":
            nxt = _either([_walk(a) for a in arg[1]])
        elif name == "SUBPATTERN":
            nxt = _walk(arg[3])
        elif name == "ATOMIC_GROUP":
            nxt = _walk(arg)
        elif name in ("MAX_REPEAT", "MIN_REPEAT", "POSSESSIVE_REPEAT"):
            lo, hi, sub = arg
            one = _walk(sub)
            if (lo, hi) == (0, 1):
                nxt = _either([_EMPTY, one])
            elif lo == 0:
                nxt = _UNKNOWN
            elif lo == hi and lo <= 4:
                nxt = one
                for _ in range(lo - 1):
                    nxt = nxt.then(one)
            else:
                nxt = _Piece(None, _ends(one.pre, "pre"), _ends(one.suf, "suf"), one.whole())
        elif name == "AT":
            nxt = _Piece({" "}) if str(arg) in ("AT_BOUNDARY", "AT_BEGINNING", "AT_BEGINNING_STRING", "AT_END",
                                                "AT_END_STRING") else _EMPTY
        elif name in ("ASSERT", "ASSERT_NOT"):
            nxt = _EMPTY
        else:                                       # any letter, a class such as \w, a negated set, a back-reference
            nxt = _UNKNOWN
        cur = cur.then(nxt)
    return cur


def _render(need: Any) -> str:
    if isinstance(need, str):
        return '"' + need.replace('"', '""') + '"'
    op, parts = need
    return "(" + f" {op} ".join(_render(p) for p in parts) + ")"


def required(pattern: str) -> str | None:
    """The full-text query for the records that can match `pattern`; None if it requires no three letters in a row."""
    import warnings

    if re.search(r"\{[^}]*[a-z<]", pattern) or re.search(r"\(\?[a-zA-Z]*[a-hj-z]", pattern.replace("(?P<", "(")):
        return None                                 # approximate matching and inline switches: not understood here
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = re._parser.parse(pattern, re.IGNORECASE)     # type: ignore[attr-defined]
    except (re.error, OverflowError, RecursionError):
        return None
    need = _walk(tree).whole()
    if need is True:
        return None
    q = _render(need)
    return q if len(q) < 20_000 else None


# ---------------------------------------------------------------- building

def part_path(db: Path, n: int) -> Path:
    return db.with_name(f"{db.name.removesuffix('.sqlite')}.patterns.{n}.sqlite")


def _state(db: Path) -> str:
    st = db.stat()
    wal = db.with_name(db.name + "-wal")
    log = wal.stat() if wal.exists() and wal.stat().st_size else None
    return f"{VERSION}|{PARTS}|{st.st_size}|{int(st.st_mtime)}|{(log.st_size, int(log.st_mtime)) if log else ''}"


_current: dict[str, tuple[str, bool]] = {}


def is_current(db: Path) -> bool:
    if not db.exists() or not part_path(db, PARTS - 1).exists():
        return False
    state = _state(db)
    key = f"{state}|{part_path(db, PARTS - 1).stat().st_mtime_ns}"
    hit = _current.get(str(db))
    if hit and hit[0] == key:
        return hit[1]
    ok = all(part_path(db, n).exists() and index_state.belongs(part_path(db, n), db, state) for n in range(PARTS))
    _current[str(db)] = (key, ok)
    return ok


def _build_part(job: tuple[str, str, int, list[tuple], bool]) -> int:
    db, out, first, rows, has_extra = job
    src = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    have = {r[1] for r in src.execute("PRAGMA table_info(records)")}
    cols = [f for f in FIELDS if f in have]
    con = sqlite3.connect(out)
    con.executescript("""PRAGMA journal_mode = OFF; PRAGMA synchronous = OFF; PRAGMA cache_size = -120000;
        CREATE TABLE rec (place INTEGER PRIMARY KEY, row INTEGER NOT NULL, kind INTEGER NOT NULL, date_from INTEGER, date_to INTEGER);
        CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
        CREATE VIRTUAL TABLE tri USING fts5(t, content='', detail=none, columnsize=0, tokenize='trigram case_sensitive 1');
        INSERT INTO tri(tri, rank) VALUES ('hashsize', 200000000);
        BEGIN;""")
    sql = (f"SELECT rowid, {', '.join(cols)}{', extra' if has_extra else ', NULL'} FROM records WHERE rowid IN "
           "(SELECT value FROM json_each(?))")
    for lo in range(0, len(rows), 5000):
        batch = rows[lo:lo + 5000]
        words = {}
        for r in src.execute(sql, (json.dumps([b[0] for b in batch]),)):
            texts = [t for t in r[1:-1] if t]
            enc = legacy_font.is_encoded(r[-1])
            if enc:
                with contextlib.suppress(Exception):
                    texts += [legacy_font.decode(t, enc) for t in texts]
            words[r[0]] = folded_words(texts)
        con.executemany("INSERT INTO rec VALUES (?,?,?,?,?)",
                        [(first + lo + i, *b) for i, b in enumerate(batch)])
        con.executemany("INSERT INTO tri(rowid, t) VALUES (?,?)",
                        [(first + lo + i, words.get(b[0], "")) for i, b in enumerate(batch)])
    con.execute("COMMIT")
    con.execute("CREATE INDEX rec_kind ON rec(kind, place)")
    con.commit()
    con.close()
    src.close()
    return len(rows)


_build_lock = threading.Lock()


def build(db: Path, workers: int | None = None) -> bool:
    """Build the index for `db` as it is now. False if the database was written to meanwhile."""
    with _build_lock:
        state = _state(db)
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        have = {r[1] for r in con.execute("PRAGMA table_info(records)")}
        kind_cols = ("source_id", "work_id", "unit_type", "language", "period", "script")
        kinds: dict[tuple, int] = {}
        rows = []
        sel = ", ".join(c if c in have else "NULL" for c in kind_cols)
        for r in con.execute(f"SELECT rowid, date_from, date_to, seq, {sel} FROM records"):
            rows.append((r[1] is None, r[1] or 0, r[5] or "", r[3] or 0, r[0], kinds.setdefault(r[4:], len(kinds)), r[1], r[2]))
        con.close()
        rows.sort()
        rows = [(r[4], r[5], r[6], r[7]) for r in rows]
        step = len(rows) // PARTS + 1
        tmp = [part_path(db, n).with_name(f"{part_path(db, n).name.removesuffix('.sqlite')}.{os.getpid()}.sqlite") for n in range(PARTS)]
        try:
            for t in tmp:
                t.unlink(missing_ok=True)
            jobs = [(str(db), str(tmp[n]), n * step + 1, rows[n * step:(n + 1) * step], "extra" in have) for n in range(PARTS)]
            del rows
            if workers == 1 or sum(len(j[3]) for j in jobs) < 20_000:
                for j in jobs:
                    _build_part(j)
            else:
                with ProcessPoolExecutor(workers or min(PARTS, os.cpu_count() or 1)) as pool:
                    list(pool.map(_build_part, jobs))
            notes = index_state.notes(db, state)
            for t in tmp:
                con = sqlite3.connect(t)
                con.executemany("INSERT INTO meta VALUES (?, ?)", notes)
                con.execute("INSERT INTO meta VALUES ('kinds', ?)", (json.dumps([list(k) for k in kinds], ensure_ascii=False),))
                con.commit()
                con.close()
            if _state(db) != state:
                return False
            for n, t in enumerate(tmp):
                os.replace(t, part_path(db, n))
            return True
        finally:
            for t in tmp:
                t.unlink(missing_ok=True)


# ---------------------------------------------------------------- looking up

_kinds: dict[str, tuple[str, list[dict[str, Any]]]] = {}


def kinds(db: Path) -> list[dict[str, Any]]:
    """The different (source, work, kind of record, language, period, script) in the database, by number."""
    state = _state(db)
    hit = _kinds.get(str(db))
    if not hit or hit[0] != state:
        with contextlib.closing(sqlite3.connect(f"file:{part_path(db, 0)}?mode=ro", uri=True)) as con:
            raw = json.loads(con.execute("SELECT value FROM meta WHERE key = 'kinds'").fetchone()[0])
        names = ("source_id", "work_id", "unit_type", "language", "period", "script")
        hit = _kinds[str(db)] = (state, [dict(zip(names, k)) for k in raw])
    return hit[1]


_pool = ThreadPoolExecutor(8, thread_name_prefix="patterns")


def candidates(db: Path, query: str | None, allowed: set[int] | None = None, *, date_from: int | None = None,
               date_to: int | None = None, dated: bool | None = None) -> Iterator[tuple[int, int, int | None]]:
    """(rowid, kind, date_from) of the records that can match, earliest first and undated ones last."""
    where, args = [], []
    if query is not None:
        where.append("tri MATCH ?")
        args.append(query)
    if allowed is not None:
        if not allowed:
            return
        where.append(f"{'+' if query else ''}r.kind IN ({','.join(map(str, sorted(allowed)))})")
    if dated is not None:
        where.append(f"r.date_from IS {'NOT ' if dated else ''}NULL")
    if date_from is not None:
        where.append("coalesce(r.date_to, r.date_from) >= ?")
        args.append(int(date_from))
    if date_to is not None:
        where.append("r.date_from <= ?")
        args.append(int(date_to))
    place = "tri.rowid" if query else "r.place"
    table = "tri CROSS JOIN rec r ON r.place = tri.rowid" if query else "rec r"
    # One value per block: threads that fetch row by row spend their time waiting for each other.
    sql = f"""SELECT json_group_array(json_array(place, row, kind, date_from)) FROM (
                SELECT {place} AS place, r.row AS row, r.kind AS kind, r.date_from AS date_from FROM {table}
                WHERE {' AND '.join([*where, f'{place} > ?'])} ORDER BY {place} LIMIT ?)"""

    def block(n: int, after: int, size: int) -> list[list]:
        with contextlib.closing(sqlite3.connect(f"file:{part_path(db, n)}?mode=ro", uri=True)) as con:
            return json.loads(con.execute(sql, [*args, after, size]).fetchone()[0])

    ahead = {n: _pool.submit(block, n, -1, BLOCK) for n in range(PARTS)}
    for n in range(PARTS):
        size, got = BLOCK, ahead.pop(n).result()
        while got:
            following = _pool.submit(block, n, got[-1][0], size * 4) if len(got) == size else None
            for _, row, kind, year in got:
                yield row, kind, year
            size, got = size * 4, following.result() if following else []


def databases() -> list[tuple[str, Path]]:
    from kamcorpus import config as corpus_config

    return [("base", Path(corpus_config.corpus_db())), ("overlay", config.overlay_db_path())]


def usable() -> bool:
    return all(is_current(db) for _, db in databases() if db.exists())


if __name__ == "__main__":      # an argument limits how many processes work at once
    for label, path in databases():
        if path.exists() and not is_current(path):
            t0 = time.time()
            print(label, build(path, int(sys.argv[1]) if len(sys.argv) > 1 else None), f"{time.time() - t0:.0f} s", flush=True)
