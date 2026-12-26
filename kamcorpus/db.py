"""SQLite corpus: one normalised row per text unit, with full provenance.

Tables
  sources   one row per source (licence, access method, notes)
  works     one row per text/inscription/dictionary (title, date, place)
  records   one row per text unit (inscription line, dictionary entry, sentence)
            -- the same unit read differently by two editions = two rows that
               share work_id + locator and differ in `edition`. Readings are
               stored as given; nothing is "corrected".
  records_fts  FTS5 external-content index over `records` (rebuild with rebuild_fts)
  record_aliases  old record_id -> new record_id when a re-parse changed ids (resolve() follows it)

`records.date_basis` (kamcorpus.date_basis) says what a record's date rests on, from colophon down to
secondary_quote; it is derived. upsert_record keeps a record's rowid (the skeleton index is keyed by it) and keeps its
date_basis unless the record's date changed, in which case it is reset to NULL: re-run date_basis after ingest.

Paths come from kamcorpus.config at call time (KAM_HOME, KAM_DB, KAM_WORKSPACE). connect() is for ingest (writable,
runs the schema); research tools use connect_ro(), which never writes and, when a workspace is set, overlays the
workspace's records, works, sources and aliases on the base (workspace rows first).

Dates: `date_text` keeps the source's wording ("8th c.", "Unknown", "1453");
`date_from`/`date_to` are integer years (CE; negative = BCE) only when the source
states a date or range. They are never guessed.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from kamcorpus import config

ROOT = config.home()


def __getattr__(name):
    # DB_PATH is resolved when it is read (KAM_DB / KAM_HOME), unless a caller assigned it.
    if name == "DB_PATH":
        return config.corpus_db()
    raise AttributeError(name)

SCHEMA = """
CREATE TABLE IF NOT EXISTS sources (
  source_id     TEXT PRIMARY KEY,
  name          TEXT NOT NULL,
  url           TEXT,
  licence       TEXT,
  licence_url   TEXT,
  access_method TEXT,
  notes         TEXT
);
CREATE TABLE IF NOT EXISTS works (
  work_id     TEXT PRIMARY KEY,          -- <source_id>:<local id>
  source_id   TEXT NOT NULL REFERENCES sources(source_id),
  title       TEXT,
  alt_names   TEXT,
  language    TEXT,                      -- e.g. 'Old Turkic', 'Old Uyghur', 'Ottoman Turkish'
  period      TEXT,                      -- e.g. 'Old Turkic (runiform)', 'Ottoman 16th c.'
  script      TEXT,                      -- e.g. 'Old Turkic runiform', 'Arabic', 'Uyghur', 'Latin'
  date_text   TEXT,
  date_from   INTEGER,
  date_to     INTEGER,
  place       TEXT,
  url         TEXT,
  raw_path    TEXT,
  metadata    TEXT                       -- JSON
);
CREATE TABLE IF NOT EXISTS records (
  record_id        TEXT PRIMARY KEY,     -- <work_id>:<locator>:<edition slug>
  source_id        TEXT NOT NULL REFERENCES sources(source_id),
  work_id          TEXT REFERENCES works(work_id),
  unit_type        TEXT NOT NULL,        -- inscription_line | dict_entry | sentence | ...
  locator          TEXT,                 -- line number, page:entry, sentence id
  seq              INTEGER,              -- order within the work
  edition          TEXT,                 -- whose reading this is (citation)
  language         TEXT,
  period           TEXT,
  script           TEXT,
  date_text        TEXT,
  date_from        INTEGER,
  date_to          INTEGER,
  original_script  TEXT,                 -- text in the original script (or glyph-id sequence)
  transliteration  TEXT,
  transcription    TEXT,
  translation      TEXT,
  translation_lang TEXT,
  headword         TEXT,                 -- dictionaries only
  gloss            TEXT,                 -- dictionaries only (JSON if several languages)
  etymology        TEXT,                 -- dictionaries only, as printed
  body             TEXT,                 -- free running text (book page, article), as extracted
  url              TEXT,
  licence          TEXT,
  retrieved_at     TEXT,
  raw_path         TEXT NOT NULL,        -- pointer back to raw/<source>/...
  raw_locator      TEXT,                 -- where inside the raw file (CSS path, page no.)
  extra            TEXT                  -- JSON
);
CREATE INDEX IF NOT EXISTS records_work ON records(work_id, seq);
CREATE INDEX IF NOT EXISTS records_headword ON records(headword);
CREATE INDEX IF NOT EXISTS records_date ON records(date_from);
-- Old record_id -> current record_id, for ids that changed on a re-parse (see corpus/curation/RECORD_IDS.md).
-- Filled by kamcorpus.record_aliases from logs/*record_id_map*.tsv and Wilkens' extra.merged_from;
-- modules that change ids add rows with add_alias(). resolve() follows it.
CREATE TABLE IF NOT EXISTS record_aliases (
  old_id      TEXT PRIMARY KEY,
  new_id      TEXT NOT NULL,
  changed_at  TEXT,                      -- date of the change (ISO)
  reason      TEXT                       -- which module / log, and why
);
CREATE VIRTUAL TABLE IF NOT EXISTS records_fts USING fts5(
  original_script, transliteration, transcription,
  translation, headword, gloss, etymology, body,
  content = 'records', content_rowid = 'rowid',
  tokenize = "unicode61 remove_diacritics 0"
);
"""

TEXT_FIELDS = ["original_script", "transliteration", "transcription",
               "translation", "headword", "gloss", "etymology", "body"]
RECORD_COLS = ["record_id", "source_id", "work_id", "unit_type", "locator", "seq",
               "edition", "language", "period", "script", "date_text", "date_from",
               "date_to", "original_script", "transliteration", "transcription",
               "translation", "translation_lang", "headword", "gloss", "etymology", "body",
               "url", "licence", "retrieved_at", "raw_path", "raw_locator", "extra"]
WORK_COLS = ["work_id", "source_id", "title", "alt_names", "language", "period",
             "script", "date_text", "date_from", "date_to", "place", "url",
             "raw_path", "metadata"]


def _db_path():
    return globals().get("DB_PATH") or config.corpus_db()


def connect(path: Path | None = None) -> sqlite3.Connection:
    """Writable connection for ingest: creates the schema and migrates. Research tools use connect_ro()."""
    path = Path(path) if path else _db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, timeout=300)
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript(SCHEMA)
    _migrate(con)
    return con


def _migrate(con):
    cols = {r[1] for r in con.execute("PRAGMA table_info(records)")}
    if "body" not in cols:
        con.execute("ALTER TABLE records ADD COLUMN body TEXT")
    if "date_basis" not in cols:
        # what the date rests on (colophon … secondary_quote); derived, filled by kamcorpus.date_basis
        con.execute("ALTER TABLE records ADD COLUMN date_basis TEXT")
        con.commit()
    fts_cols = {r[1] for r in con.execute("PRAGMA table_info(records_fts)")}
    if "body" not in fts_cols:
        con.execute("DROP TABLE records_fts")
        con.executescript(SCHEMA)
        rebuild_fts(con)


OVERLAY_TABLES = {"records": RECORD_COLS + ["date_basis"], "works": WORK_COLS,
                  "sources": ["source_id", "name", "url", "licence", "licence_url", "access_method", "notes"],
                  "record_aliases": ["old_id", "new_id", "changed_at", "reason"]}


def connect_ro(path: Path | None = None, overlay: bool = True, row_factory=None) -> sqlite3.Connection:
    """Read-only connection to the base corpus. Never writes, migrates or switches the journal mode.

    With a workspace (KAM_WORKSPACE) whose ws.sqlite exists and overlay=True, the workspace is attached as `ws` and
    TEMP views named records/works/sources/record_aliases shadow the base tables, listing workspace rows first. Use
    this for lookups by id (ledger, cite checks). Full-text search must not go through the views (rowids collide
    across files): search and timeline query each database separately (kamcorpus.phase2.search.connections)."""
    path = Path(path) if path else _db_path()
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=300)
    if row_factory:
        con.row_factory = row_factory
    ws = config.ws_db()
    if overlay and ws and ws.exists():
        con.execute("ATTACH DATABASE ? AS ws", (f"file:{ws}?mode=ro",))
        for tab, cols in OVERLAY_TABLES.items():
            have = {r[1] for r in con.execute(f"PRAGMA ws.table_info({tab})")}
            base_have = {r[1] for r in con.execute(f"PRAGMA main.table_info({tab})")}
            if not have or not base_have:
                continue
            cl = ", ".join(c if c in have else f"NULL AS {c}" for c in cols)
            cb = ", ".join(c if c in base_have else f"NULL AS {c}" for c in cols)
            con.execute(f"CREATE TEMP VIEW {tab} AS SELECT {cl} FROM ws.{tab} UNION ALL SELECT {cb} FROM main.{tab}")
    return con


def _j(v):
    return json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v


def upsert_source(con, **kw):
    cols = ["source_id", "name", "url", "licence", "licence_url", "access_method", "notes"]
    con.execute(f"INSERT OR REPLACE INTO sources ({','.join(cols)}) VALUES ({','.join('?'*len(cols))})",
                [kw.get(c) for c in cols])


def upsert_work(con, **kw):
    con.execute(f"INSERT OR REPLACE INTO works ({','.join(WORK_COLS)}) VALUES ({','.join('?'*len(WORK_COLS))})",
                [_j(kw.get(c)) for c in WORK_COLS])


_UPSERT_SQL = None


def upsert_record(con, **kw):
    """Insert or update a record by record_id (idempotent). An existing record keeps its rowid, so the skeleton index
    (keyed by rowid) still points at it; its date_basis is kept unless its date changed. Call rebuild_fts() after a
    batch, and `search --refresh SOURCE` (or a full --build) if the text changed."""
    global _UPSERT_SQL
    if _UPSERT_SQL is None:
        upd = ", ".join(f"{c} = excluded.{c}" for c in RECORD_COLS if c != "record_id")
        same = " AND ".join(f"records.{c} IS excluded.{c}" for c in ("date_text", "date_from", "date_to"))
        _UPSERT_SQL = (f"INSERT INTO records ({','.join(RECORD_COLS)}) VALUES ({','.join('?' * len(RECORD_COLS))}) "
                       f"ON CONFLICT(record_id) DO UPDATE SET {upd}, "
                       f"date_basis = CASE WHEN {same} THEN records.date_basis ELSE NULL END")
    con.execute(_UPSERT_SQL, [_j(kw.get(c)) for c in RECORD_COLS])


def add_alias(con, old_id, new_id, reason, changed_at=None):
    """Log that record `old_id` is now `new_id` (call this whenever a re-parse changes record ids)."""
    if old_id and new_id and old_id != new_id:
        con.execute("INSERT OR REPLACE INTO record_aliases (old_id, new_id, changed_at, reason) VALUES (?,?,?,?)",
                    (old_id, new_id, changed_at, reason))


def resolve(record_id, con=None):
    """The current record_id for `record_id`: itself if the record exists, else the end of its alias chain
    if that exists; None if it resolves to nothing."""
    con = con or connect()
    seen = set()
    rid = record_id
    while rid and rid not in seen:
        if con.execute("SELECT 1 FROM records WHERE record_id = ?", (rid,)).fetchone():
            return rid
        seen.add(rid)
        row = con.execute("SELECT new_id FROM record_aliases WHERE old_id = ?", (rid,)).fetchone()
        rid = row[0] if row else None
    return None


def rebuild_fts(con):
    """records_fts is an external-content index over `records`; rebuild it in one pass."""
    con.execute("INSERT INTO records_fts(records_fts) VALUES('rebuild')")
    con.commit()
