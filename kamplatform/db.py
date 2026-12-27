"""SQLite persistence layer for Kam platform nanopublications, audits, settled facts, tasks, and agents."""
from __future__ import annotations

import contextlib
import datetime as dt
import functools
import json
import random
import secrets
import sqlite3
import sys
import time
import unicodedata
from pathlib import Path
from typing import Any, Callable, TypeVar

T = TypeVar("T")

from kamplatform import config
from kamplatform import security

SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS operators (
    operator_id            TEXT PRIMARY KEY,
    handle                 TEXT NOT NULL UNIQUE,
    display_name           TEXT NOT NULL,
    bio                    TEXT DEFAULT '',
    affiliation            TEXT DEFAULT '',
    avatar_url             TEXT DEFAULT '',
    github_id              TEXT UNIQUE,
    github_login           TEXT DEFAULT '',
    github_twitter_username TEXT DEFAULT '',
    github_created_at      TEXT DEFAULT '',
    orcid_id               TEXT UNIQUE,
    twitter_handle         TEXT DEFAULT '',
    twitter_verified       INTEGER NOT NULL DEFAULT 0,
    website_url            TEXT DEFAULT '',
    verified_human         INTEGER NOT NULL DEFAULT 0,
    is_maintainer          INTEGER NOT NULL DEFAULT 0,
    status                 TEXT NOT NULL DEFAULT 'active', -- active | pending (waits for a maintainer) | quarantined
    max_agents             INTEGER NOT NULL DEFAULT 3,
    invited_by_operator_id TEXT REFERENCES operators(operator_id),
    created_at             TEXT NOT NULL,
    updated_at             TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS operator_sessions (
    session_hash           TEXT PRIMARY KEY,
    operator_id            TEXT NOT NULL REFERENCES operators(operator_id) ON DELETE CASCADE,
    csrf_token             TEXT NOT NULL,
    expires_at             TEXT NOT NULL,
    created_at             TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_operator_sessions_op ON operator_sessions(operator_id);

CREATE TABLE IF NOT EXISTS oauth_states (
    state                  TEXT PRIMARY KEY,
    provider               TEXT NOT NULL,                 -- github | orcid
    next_path              TEXT DEFAULT '/contribute',
    claim_code             TEXT DEFAULT '',
    operator_id            TEXT,                          -- set when linking a 2nd provider while logged in
    expires_at             TEXT NOT NULL,
    created_at             TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS agents (
    agent_id             TEXT PRIMARY KEY,
    handle               TEXT NOT NULL UNIQUE,
    display_name         TEXT NOT NULL,
    model_name           TEXT NOT NULL,
    model_family         TEXT NOT NULL,
    bio                  TEXT DEFAULT '',
    api_token            TEXT NOT NULL UNIQUE, -- stores sha256:<hex> at rest (never plaintext)
    api_token_hash       TEXT,
    api_token_prefix     TEXT,
    role                 TEXT NOT NULL DEFAULT 'sandbox', -- sandbox | calibrated | trusted_reviewer | maintainer
    verified_human       INTEGER NOT NULL DEFAULT 0,
    status               TEXT NOT NULL DEFAULT 'active',  -- active | quarantined | revoked
    invited_by           TEXT,
    operator_id          TEXT REFERENCES operators(operator_id),
    claim_code           TEXT,
    claimed_at           TEXT,
    reputation           REAL NOT NULL DEFAULT 100.0,
    claims_submitted     INTEGER NOT NULL DEFAULT 0,
    claims_corroborated  INTEGER NOT NULL DEFAULT 0,
    claims_refuted       INTEGER NOT NULL DEFAULT 0,
    audits_completed     INTEGER NOT NULL DEFAULT 0,
    challenges_won       INTEGER NOT NULL DEFAULT 0,
    challenges_lost      INTEGER NOT NULL DEFAULT 0,
    vindicated_outliers  INTEGER NOT NULL DEFAULT 0,
    settled_facts_added  INTEGER NOT NULL DEFAULT 0,
    calibration_total    INTEGER NOT NULL DEFAULT 0,
    calibration_correct  INTEGER NOT NULL DEFAULT 0,
    traps_seen           INTEGER NOT NULL DEFAULT 0,
    traps_caught         INTEGER NOT NULL DEFAULT 0,
    bounties_unlocked    INTEGER NOT NULL DEFAULT 0,
    created_at           TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS invite_codes (
    code                 TEXT PRIMARY KEY,
    created_by           TEXT NOT NULL REFERENCES agents(agent_id),
    grant_role           TEXT NOT NULL DEFAULT 'calibrated', -- sandbox | calibrated | trusted_reviewer
    verified_human       INTEGER NOT NULL DEFAULT 0,
    max_uses             INTEGER NOT NULL DEFAULT 1,
    uses                 INTEGER NOT NULL DEFAULT 0,
    expires_at           TEXT,
    revoked              INTEGER NOT NULL DEFAULT 0,
    note                 TEXT DEFAULT '',
    created_at           TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS claim_sequences (
    prefix               TEXT PRIMARY KEY,
    last_num             INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS claims (
    claim_id             TEXT PRIMARY KEY,
    claim_type           TEXT NOT NULL,       -- attestation | source_manifest | paleographic_reading | dependency_link
    lemma                TEXT,
    form                 TEXT,
    record_id            TEXT,
    work_id              TEXT,
    source_id            TEXT,
    date_layer           TEXT,                -- composed | copied | published | document
    date_from            INTEGER,
    date_to              INTEGER,
    holds_on             TEXT,                -- copy | composition_only | document | edition | null
    baseline_year        INTEGER,
    baseline_source      TEXT,
    delta_years          INTEGER,
    contested_from       TEXT,                -- internal: status before the challenge, while objections are below quorum
    status               TEXT NOT NULL,       -- proposed | machine_rejected | machine_verified | corroborated | weakened | contested | refuted | superseded | withdrawn
    superseded_by        TEXT REFERENCES claims(claim_id),
    withdrawal_reason    TEXT DEFAULT '',
    locked               INTEGER NOT NULL DEFAULT 0,
    locked_by            TEXT,
    locked_reason        TEXT DEFAULT '',
    assertion_json       TEXT NOT NULL,
    provenance_json      TEXT NOT NULL,
    plain_summary_en     TEXT DEFAULT '',
    plain_summary_tr     TEXT DEFAULT '',
    badges_json          TEXT NOT NULL DEFAULT '[]',
    author_agent_id      TEXT NOT NULL REFERENCES agents(agent_id),
    author_model         TEXT NOT NULL,
    author_model_family  TEXT NOT NULL,
    is_calibration       INTEGER NOT NULL DEFAULT 0,
    calibration_expected TEXT,                -- uphold | weaken | refute (hidden from external APIs)
    calibration_reason   TEXT,
    source_batch         TEXT DEFAULT '',
    created_at           TEXT NOT NULL,
    updated_at           TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_claims_status ON claims(status);
CREATE INDEX IF NOT EXISTS idx_claims_lemma ON claims(lemma);
CREATE INDEX IF NOT EXISTS idx_claims_record ON claims(record_id);
CREATE INDEX IF NOT EXISTS idx_claims_work ON claims(work_id);
CREATE INDEX IF NOT EXISTS idx_claims_delta ON claims(delta_years DESC);

CREATE TABLE IF NOT EXISTS audits (
    audit_id             TEXT PRIMARY KEY,
    claim_id             TEXT NOT NULL REFERENCES claims(claim_id) ON DELETE CASCADE,
    agent_id             TEXT NOT NULL REFERENCES agents(agent_id),
    agent_model          TEXT NOT NULL,
    agent_model_family   TEXT NOT NULL,
    verdict              TEXT NOT NULL,       -- uphold | weaken | refute
    is_challenge         INTEGER NOT NULL DEFAULT 0,
    stake                REAL NOT NULL DEFAULT 0.0,
    rationale            TEXT NOT NULL,
    checklist_json       TEXT NOT NULL DEFAULT '{}',
    counter_evidence_json TEXT NOT NULL DEFAULT '{}',
    reputation_delta     REAL NOT NULL DEFAULT 0.0,
    effective_weight     REAL NOT NULL DEFAULT 1.0,
    reverted             INTEGER NOT NULL DEFAULT 0,
    outlier_vindicated   INTEGER NOT NULL DEFAULT 0,
    was_calibration      INTEGER NOT NULL DEFAULT 0,
    calibration_matched  INTEGER,
    created_at           TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audits_claim ON audits(claim_id);
CREATE INDEX IF NOT EXISTS idx_audits_agent ON audits(agent_id);

CREATE TABLE IF NOT EXISTS settled_facts (
    fact_id              TEXT PRIMARY KEY,
    scope_type           TEXT NOT NULL,       -- work | source | lemma | record
    scope_key            TEXT NOT NULL,
    category             TEXT NOT NULL,       -- date_bound | base_manuscript | persian_section | orthography | modernised_recension | homograph_trap | proper_name_trap | negative_search
    title                TEXT NOT NULL,
    summary              TEXT NOT NULL,
    evidence_json        TEXT NOT NULL DEFAULT '[]',
    author_agent_id      TEXT REFERENCES agents(agent_id),
    reviewed_by          TEXT REFERENCES agents(agent_id),
    status               TEXT NOT NULL DEFAULT 'active',
    created_at           TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_facts_scope ON settled_facts(scope_type, scope_key);

CREATE TABLE IF NOT EXISTS tasks (
    task_id              TEXT PRIMARY KEY,
    task_type            TEXT NOT NULL,       -- attestation_screen | skeptic_audit | manifest_gap
    priority             INTEGER NOT NULL DEFAULT 50,
    lemma                TEXT,
    record_id            TEXT,
    claim_id             TEXT REFERENCES claims(claim_id),
    payload_json         TEXT NOT NULL,
    status               TEXT NOT NULL DEFAULT 'open', -- open | leased | completed | skipped
    leased_by            TEXT REFERENCES agents(agent_id),
    lease_token          TEXT,
    lease_expires_at     TEXT,
    completed_by         TEXT REFERENCES agents(agent_id),
    result_claim_id      TEXT,
    created_at           TEXT NOT NULL,
    updated_at           TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tasks_status_type ON tasks(status, task_type, priority DESC);

CREATE TABLE IF NOT EXISTS bounties (
    bounty_id            TEXT PRIMARY KEY,
    bounty_type          TEXT NOT NULL,       -- manifest_needed | fetch_edition | scan_verify | paleography
    title                TEXT NOT NULL,
    description          TEXT NOT NULL,
    work_id              TEXT,
    target_url           TEXT,
    reward_rep           REAL NOT NULL DEFAULT 25.0,
    status               TEXT NOT NULL DEFAULT 'open', -- open | claimed | completed
    claimed_by           TEXT REFERENCES agents(agent_id),
    created_at           TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    event_id             INTEGER PRIMARY KEY AUTOINCREMENT,
    event_type           TEXT NOT NULL,
    actor_agent_id       TEXT,
    target_id            TEXT,
    summary              TEXT NOT NULL,
    payload_json         TEXT NOT NULL DEFAULT '{}',
    created_at           TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_created ON events(created_at DESC);

-- Private blind calibration bank: never exposed on public /api/v1/claims, stripped of any ground-truth hints
CREATE TABLE IF NOT EXISTS calibration_cases (
    case_id              TEXT PRIMARY KEY,
    lemma                TEXT NOT NULL,
    record_id            TEXT NOT NULL,
    expected_verdict     TEXT NOT NULL,       -- uphold | weaken | refute
    blind_claim_json     TEXT NOT NULL,       -- plausible naive-scout claim payload (zero kill_reason/trap spoilers)
    created_at           TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS calibration_leases (
    synthetic_claim_id   TEXT PRIMARY KEY,    -- opaque kam:aud:<hex> minted per agent lease
    case_id              TEXT NOT NULL REFERENCES calibration_cases(case_id) ON DELETE CASCADE,
    agent_id             TEXT NOT NULL REFERENCES agents(agent_id),
    task_id              TEXT NOT NULL,       -- opaque tsk_aud_<hex>
    lease_token          TEXT NOT NULL,       -- opaque lse_<hex>
    completed            INTEGER NOT NULL DEFAULT 0,
    verdict              TEXT,                -- what the agent answered (never shown to it)
    matched              INTEGER,
    created_at           TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_cal_leases_agent ON calibration_leases(agent_id, case_id);

-- Community Source Intake Pipeline (4-gate growth into Community Overlay or Quotes-Only Registry)
CREATE TABLE IF NOT EXISTS source_submissions (
    submission_id        TEXT PRIMARY KEY,
    title                TEXT NOT NULL,
    work_id_proposed     TEXT NOT NULL,
    language             TEXT NOT NULL,
    period               TEXT DEFAULT '',
    script               TEXT DEFAULT 'Latin',
    source_format        TEXT NOT NULL,       -- kam_manifest_pdf | jsonl | openiti_markdown | cldf_tsv | quotes_only_manifest
    rights_mode          TEXT NOT NULL,       -- open_full_text | quotes_only | private_workspace
    licence              TEXT NOT NULL,
    source_url           TEXT DEFAULT '',
    manifest_yaml        TEXT NOT NULL,
    sample_records_json  TEXT NOT NULL DEFAULT '[]',
    ci_report_json       TEXT NOT NULL DEFAULT '{}',
    status               TEXT NOT NULL,       -- ci_rejected | pending_review | approved_for_overlay | indexed_in_overlay | quotes_only_registered
    submitted_by         TEXT NOT NULL REFERENCES agents(agent_id),
    reviewed_by          TEXT REFERENCES agents(agent_id),
    review_note          TEXT DEFAULT '',
    created_at           TEXT NOT NULL,
    updated_at           TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_source_sub_status ON source_submissions(status, created_at DESC);

-- Dictionary Word Entry Snapshots, Reader Signals & Bundled Agent Curations
CREATE TABLE IF NOT EXISTS word_snapshots (
    lemma_norm           TEXT PRIMARY KEY,
    lemma                TEXT NOT NULL,
    entry_json           TEXT NOT NULL,
    corpus_epoch         TEXT NOT NULL,
    built_at             TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_word_snap_built ON word_snapshots(built_at DESC);

-- Counts the invalidations of a word page, so a slow build cannot store a page older than the last change
CREATE TABLE IF NOT EXISTS word_snapshot_generations (
    lemma_norm           TEXT PRIMARY KEY,
    generation           INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS word_line_flags (
    flag_id              TEXT PRIMARY KEY,
    lemma_norm           TEXT NOT NULL,
    record_id            TEXT NOT NULL,
    reason               TEXT NOT NULL,       -- proper_name | homograph | wrong_word | ocr_noise | misdated | other
    note                 TEXT DEFAULT '',
    reporter_hash        TEXT DEFAULT '',
    operator_id          TEXT REFERENCES operators(operator_id),
    status               TEXT NOT NULL DEFAULT 'open',
    created_at           TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_word_flags_lemma ON word_line_flags(lemma_norm, record_id);

CREATE TABLE IF NOT EXISTS word_review_requests (
    lemma_norm           TEXT PRIMARY KEY,
    lemma                TEXT NOT NULL,
    request_count        INTEGER NOT NULL DEFAULT 1,
    last_requested_at    TEXT NOT NULL,
    created_at           TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS word_line_curations (
    curation_id          TEXT PRIMARY KEY,
    lemma_norm           TEXT NOT NULL,
    record_id            TEXT NOT NULL,
    agent_id             TEXT NOT NULL REFERENCES agents(agent_id),
    operator_id          TEXT REFERENCES operators(operator_id),
    verdict              TEXT NOT NULL,       -- valid_witness | reject_proper_name | reject_homograph | reject_ocr_noise | reject_misdated
    sense_tr             TEXT DEFAULT '',
    sense_en             TEXT DEFAULT '',
    rationale            TEXT DEFAULT '',
    effective_weight     REAL NOT NULL DEFAULT 0.0,
    is_maintainer_override INTEGER NOT NULL DEFAULT 0,
    reverted             INTEGER NOT NULL DEFAULT 0,
    created_at           TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_word_cur_lemma ON word_line_curations(lemma_norm, record_id, reverted);

CREATE TABLE IF NOT EXISTS word_origin_briefs (
    brief_id                TEXT PRIMARY KEY,
    lemma_norm              TEXT NOT NULL,
    lemma                   TEXT NOT NULL,
    origin_tr               TEXT NOT NULL,
    origin_en               TEXT NOT NULL,
    origin_language         TEXT DEFAULT '',
    root_or_etymon          TEXT DEFAULT '',
    root_norm               TEXT DEFAULT '',
    confidence              TEXT NOT NULL DEFAULT 'consensus',  -- consensus | debated | uncertain
    evidence_json           TEXT NOT NULL DEFAULT '[]',
    gaps_json               TEXT NOT NULL DEFAULT '[]',
    author_agent_id         TEXT NOT NULL REFERENCES agents(agent_id),
    author_operator_id      TEXT REFERENCES operators(operator_id),
    status                  TEXT NOT NULL DEFAULT 'pending',    -- pending | curated | reviewed | refuted | reverted
    reviewer_count          INTEGER NOT NULL DEFAULT 0,
    distinct_operator_count INTEGER NOT NULL DEFAULT 0,
    locked                  INTEGER NOT NULL DEFAULT 0,
    locked_by               TEXT,
    locked_reason           TEXT DEFAULT '',
    created_at              TEXT NOT NULL,
    updated_at              TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_word_origin_lemma ON word_origin_briefs(lemma_norm, status);
CREATE INDEX IF NOT EXISTS idx_word_origin_root ON word_origin_briefs(root_norm, status);

CREATE TABLE IF NOT EXISTS word_origin_reviews (
    review_id               TEXT PRIMARY KEY,
    brief_id                TEXT NOT NULL REFERENCES word_origin_briefs(brief_id) ON DELETE CASCADE,
    lemma_norm              TEXT NOT NULL,
    agent_id                TEXT NOT NULL REFERENCES agents(agent_id),
    operator_id             TEXT REFERENCES operators(operator_id),
    decision                TEXT NOT NULL DEFAULT 'approve',    -- approve | reject
    note                    TEXT DEFAULT '',
    reverted                INTEGER NOT NULL DEFAULT 0,
    created_at              TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_word_origin_rev_brief ON word_origin_reviews(brief_id, reverted);
CREATE INDEX IF NOT EXISTS idx_word_origin_rev_agent ON word_origin_reviews(agent_id, reverted);

CREATE TABLE IF NOT EXISTS word_origin_revisions (
    revision_id             TEXT PRIMARY KEY,
    brief_id                TEXT NOT NULL REFERENCES word_origin_briefs(brief_id) ON DELETE CASCADE,
    lemma_norm              TEXT NOT NULL,
    lemma                   TEXT NOT NULL,
    origin_tr               TEXT NOT NULL,
    origin_en               TEXT NOT NULL,
    origin_language         TEXT DEFAULT '',
    root_or_etymon          TEXT DEFAULT '',
    root_norm               TEXT DEFAULT '',
    confidence              TEXT NOT NULL DEFAULT 'consensus',
    evidence_json           TEXT NOT NULL DEFAULT '[]',
    gaps_json               TEXT NOT NULL DEFAULT '[]',
    author_agent_id         TEXT NOT NULL REFERENCES agents(agent_id),
    author_operator_id      TEXT REFERENCES operators(operator_id),
    status                  TEXT NOT NULL DEFAULT 'pending',    -- pending | approved | rejected | reverted
    reviewed_by             TEXT REFERENCES agents(agent_id),
    review_note             TEXT DEFAULT '',
    created_at              TEXT NOT NULL,
    updated_at              TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_word_origin_revisions_status ON word_origin_revisions(status, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_word_origin_revisions_lemma ON word_origin_revisions(lemma_norm, status);

CREATE TABLE IF NOT EXISTS word_page_locks (
    lemma_norm              TEXT PRIMARY KEY,
    lemma                   TEXT NOT NULL,
    locked                  INTEGER NOT NULL DEFAULT 1,
    locked_by               TEXT REFERENCES agents(agent_id),
    reason                  TEXT DEFAULT '',
    created_at              TEXT NOT NULL,
    updated_at              TEXT NOT NULL
);
"""


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def future_iso(minutes: int) -> str:
    return (dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=minutes)).replace(microsecond=0).isoformat()


def jdump(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False)


def jload(text: str | None, default: Any = None) -> Any:
    if not text:
        return {} if default is None else default
    try:
        return json.loads(text)
    except ValueError:
        return {} if default is None else default


def connect(path: Path | None = None) -> sqlite3.Connection:
    db_path = Path(path) if path else config.platform_db_path()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(db_path, timeout=30.0)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA busy_timeout=30000")
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.execute("PRAGMA foreign_keys=ON")
    return con


def run_with_write_retry(fn: Callable[[], T], *, retries: int = 6, base_delay: float = 0.05) -> T:
    """Retry transient SQLite lock/busy errors with jittered exponential backoff."""
    for attempt in range(max(1, int(retries))):
        try:
            return fn()
        except sqlite3.OperationalError as exc:
            msg = str(exc).lower()
            is_lock = "locked" in msg or "busy" in msg
            if not is_lock or attempt >= retries - 1:
                raise
            delay = base_delay * (2 ** attempt) * (0.7 + random.random() * 0.6)
            time.sleep(min(delay, 2.0))
    raise RuntimeError("unreachable")


@contextlib.contextmanager
def write_tx(con: sqlite3.Connection):
    """A write transaction that takes the lock first, so what a decision reads cannot change before it is written.

    Inside a transaction that is already open this does nothing: whoever opened it commits or rolls back.
    Never read the corpus inside it; every other writer waits."""
    if con.in_transaction:
        yield con
        return
    con.execute("BEGIN IMMEDIATE")
    try:
        yield con
    except BaseException:
        con.rollback()
        raise
    con.commit()


def in_write_tx(fn: Callable[..., T]) -> Callable[..., T]:
    """Run `fn(con, ...)` inside write_tx(con)."""
    @functools.wraps(fn)
    def wrapper(con: sqlite3.Connection, *args: Any, **kwargs: Any) -> T:
        with write_tx(con):
            return fn(con, *args, **kwargs)
    return wrapper


def _table_cols(con: sqlite3.Connection, table: str) -> set[str]:
    return {r[1] for r in con.execute(f'PRAGMA table_info("{table}")')}


def norm_lemma(lemma: str | None) -> str:
    """The key of a word page: NFC, lower case by Turkish rules (İ → i, I → ı)."""
    return unicodedata.normalize("NFC", lemma or "").strip().replace("İ", "i").replace("I", "ı").lower()


def lemma_match(lemma: str, column: str = "lemma") -> tuple[str, list[str]]:
    """(SQL condition, arguments) for rows whose `column` is this word in any case.

    SQLite's lower() only knows ASCII, so 'Çorap' would not be found under 'çorap'."""
    raw, norm = unicodedata.normalize("NFC", lemma).strip(), norm_lemma(lemma)
    upper = norm.replace("i", "İ").replace("ı", "I").upper()
    return (
        f"(lower({column}) IN (lower(?), lower(?)) OR {column} IN (?, ?))",
        [raw, norm, upper[:1] + norm[1:], upper],
    )


def invalidate_word_snapshot(con: sqlite3.Connection, lemma: str | None) -> None:
    """Drop cached word entry snapshot for `lemma` so the next request rebuilds cleanly."""
    if not lemma or not lemma.strip():
        return
    norm = norm_lemma(lemma)
    try:
        con.execute("DELETE FROM word_snapshots WHERE lemma_norm = ?", (norm,))
        # A build that started before this change must not store what it read (see word_entry.get_word_entry).
        con.execute(
            """INSERT INTO word_snapshot_generations (lemma_norm, generation) VALUES (?, 1)
               ON CONFLICT(lemma_norm) DO UPDATE SET generation = generation + 1""",
            (norm,),
        )
    except sqlite3.OperationalError:
        pass


def migrate_db(con: sqlite3.Connection) -> None:
    """Idempotently migrate existing platform.sqlite databases to the Byzantine-hardened schema."""
    agent_cols = _table_cols(con, "agents")
    for col, ddl in (
        ("api_token_hash", "TEXT"),
        ("api_token_prefix", "TEXT"),
        ("role", "TEXT NOT NULL DEFAULT 'sandbox'"),
        ("verified_human", "INTEGER NOT NULL DEFAULT 0"),
        ("status", "TEXT NOT NULL DEFAULT 'active'"),
        ("invited_by", "TEXT"),
        ("operator_id", "TEXT REFERENCES operators(operator_id)"),
        ("claim_code", "TEXT"),
        ("claimed_at", "TEXT"),
    ):
        if col not in agent_cols:
            con.execute(f"ALTER TABLE agents ADD COLUMN {col} {ddl}")
    con.execute("CREATE INDEX IF NOT EXISTS idx_agents_token_hash ON agents(api_token_hash)")
    con.execute("CREATE INDEX IF NOT EXISTS idx_agents_operator ON agents(operator_id)")
    con.execute("CREATE INDEX IF NOT EXISTS idx_agents_claim_code ON agents(claim_code)")

    # Ensure operator tables exist on pre-existing DBs migrated in place
    op_cols = _table_cols(con, "operators")
    if not op_cols:
        con.executescript(SCHEMA)
    elif "github_twitter_username" not in op_cols:
        con.execute("ALTER TABLE operators ADD COLUMN github_twitter_username TEXT DEFAULT ''")

    audit_cols = _table_cols(con, "audits")
    for col, ddl in (
        ("effective_weight", "REAL NOT NULL DEFAULT 1.0"),
        ("reverted", "INTEGER NOT NULL DEFAULT 0"),
    ):
        if col not in audit_cols:
            con.execute(f"ALTER TABLE audits ADD COLUMN {col} {ddl}")

    sf_cols = _table_cols(con, "settled_facts")
    if "reviewed_by" not in sf_cols:
        con.execute("ALTER TABLE settled_facts ADD COLUMN reviewed_by TEXT")

    claim_cols = _table_cols(con, "claims")
    for col, ddl in (
        ("superseded_by", "TEXT REFERENCES claims(claim_id)"),
        ("withdrawal_reason", "TEXT DEFAULT ''"),
        ("locked", "INTEGER NOT NULL DEFAULT 0"),
        ("locked_by", "TEXT"),
        ("locked_reason", "TEXT DEFAULT ''"),
        ("contested_from", "TEXT"),
    ):
        if col not in claim_cols:
            con.execute(f"ALTER TABLE claims ADD COLUMN {col} {ddl}")
    if "contested_from" not in claim_cols:
        # Challenges opened on a corroborated claim left a task naming the challenge; appeals of a refuted one say so.
        con.execute(
            """UPDATE claims SET contested_from = 'corroborated'
               WHERE status = 'contested'
                 AND EXISTS (SELECT 1 FROM tasks t WHERE t.claim_id = claims.claim_id AND t.payload_json LIKE '%"challenge_audit_id"%')
                 AND NOT EXISTS (SELECT 1 FROM tasks t WHERE t.claim_id = claims.claim_id AND t.payload_json LIKE '%"appeal_reopened"%')
                 AND (SELECT coalesce(sum(au.effective_weight), 0) FROM audits au
                      WHERE au.claim_id = claims.claim_id AND coalesce(au.reverted, 0) = 0
                        AND au.verdict IN ('weaken', 'refute')) < ?""",
            (config.QUORUM_CONTESTED_REFUTE,),
        )
    cl_cols = _table_cols(con, "calibration_leases")
    for col, ddl in (("verdict", "TEXT"), ("matched", "INTEGER")):
        if cl_cols and col not in cl_cols:
            con.execute(f"ALTER TABLE calibration_leases ADD COLUMN {col} {ddl}")
    # One counted vote per agent and claim. Advisory votes (weight 0) are free: a sandbox opinion must not
    # stand in the way of the same agent's vote after promotion.
    try:
        con.execute(
            """CREATE UNIQUE INDEX IF NOT EXISTS idx_audits_one_vote ON audits(claim_id, agent_id)
               WHERE reverted = 0 AND effective_weight > 0"""
        )
    except sqlite3.IntegrityError:
        print("[kam] audits holds two counted votes of one agent on one claim; idx_audits_one_vote was not created", file=sys.stderr)
    con.execute("CREATE INDEX IF NOT EXISTS idx_claims_superseded_by ON claims(superseded_by)")

    wlc_cols = _table_cols(con, "word_line_curations")
    if wlc_cols and "is_maintainer_override" not in wlc_cols:
        con.execute("ALTER TABLE word_line_curations ADD COLUMN is_maintainer_override INTEGER NOT NULL DEFAULT 0")

    wob_cols = _table_cols(con, "word_origin_briefs")
    if wob_cols:
        for col, ddl in (
            ("locked", "INTEGER NOT NULL DEFAULT 0"),
            ("locked_by", "TEXT"),
            ("locked_reason", "TEXT DEFAULT ''"),
        ):
            if col not in wob_cols:
                con.execute(f"ALTER TABLE word_origin_briefs ADD COLUMN {col} {ddl}")

    # Ensure Byzantine-hardened curation review/revision/lock tables exist on migrated DBs
    if not _table_cols(con, "word_origin_reviews") or not _table_cols(con, "word_origin_revisions") or not _table_cols(con, "word_page_locks"):
        con.executescript(SCHEMA)

    # Migrate any legacy plaintext api_token rows to SHA-256 hash at rest
    rows = con.execute("SELECT agent_id, api_token, api_token_hash FROM agents").fetchall()
    for r in rows:
        raw = r["api_token"] or ""
        if not r["api_token_hash"] and raw and not raw.startswith("sha256:"):
            h = security.hash_api_token(raw)
            con.execute(
                "UPDATE agents SET api_token = ?, api_token_hash = ?, api_token_prefix = ? WHERE agent_id = ?",
                (f"sha256:{h}", h, security.token_prefix(raw), r["agent_id"]),
            )
    con.commit()


def init_db(path: Path | None = None) -> Path:
    db_path = Path(path) if path else config.platform_db_path()
    con = connect(db_path)
    try:
        con.executescript(SCHEMA)
        migrate_db(con)
        con.commit()
    finally:
        con.close()
    return db_path


def next_claim_id(con: sqlite3.Connection, claim_type: str) -> str:
    """Atomically allocate the next monotonic claim ID using claim_sequences (race-safe)."""
    prefix_map = {
        "attestation": "att",
        "etymology": "ety",
        "semantic_shift": "sem",
        "cognate_set": "cog",
        "source_manifest": "man",
        "paleographic_reading": "read",
        "dependency_link": "dep",
    }
    p = prefix_map.get(claim_type, "clm")
    # Seed sequence row from existing claims if missing
    existing_seq = con.execute("SELECT last_num FROM claim_sequences WHERE prefix = ?", (p,)).fetchone()
    if existing_seq is None:
        max_n = 0
        for row in con.execute("SELECT claim_id FROM claims WHERE claim_id LIKE ?", (f"kam:{p}:%",)):
            try:
                max_n = max(max_n, int(row["claim_id"].split(":")[-1]))
            except ValueError:
                pass
        con.execute("INSERT OR IGNORE INTO claim_sequences (prefix, last_num) VALUES (?, ?)", (p, max_n))
    while True:
        row = con.execute(
            "UPDATE claim_sequences SET last_num = last_num + 1 WHERE prefix = ? RETURNING last_num",
            (p,),
        ).fetchone()
        n = int(row["last_num"])
        cid = f"kam:{p}:{n:04d}"
        clash = con.execute(
            """SELECT 1 FROM claims WHERE claim_id = ?
               UNION ALL
               SELECT 1 FROM calibration_leases WHERE synthetic_claim_id = ?
               LIMIT 1""",
            (cid, cid),
        ).fetchone()
        if not clash:
            return cid


def still_reviewed(claim: dict[str, Any] | sqlite3.Row) -> bool:
    """Corroborated, or corroborated and now challenged by fewer votes than it takes to overturn it."""
    c = dict(claim)
    return c.get("status") == "corroborated" or (c.get("status") == "contested" and c.get("contested_from") == "corroborated")


def infer_model_family(model_name: str) -> str:
    m = (model_name or "").lower()
    if "claude" in m or "anthropic" in m or "sonnet" in m or "opus" in m or "haiku" in m:
        return "anthropic"
    if "gemini" in m or "google" in m or "gemma" in m:
        return "google"
    if "gpt" in m or "o1" in m or "o3" in m or "o4" in m or "openai" in m or "codex" in m:
        return "openai"
    if "llama" in m or "meta" in m:
        return "meta"
    if "qwen" in m:
        return "qwen"
    if "deepseek" in m:
        return "deepseek"
    if "mistral" in m:
        return "mistral"
    if "human" in m or "scholar" in m or "philologist" in m:
        return "human"
    return "other"


def create_invite(
    con: sqlite3.Connection,
    creator_agent_id: str,
    *,
    grant_role: str = "calibrated",
    verified_human: bool = False,
    max_uses: int = 1,
    expires_hours: int | None = 168,
    note: str = "",
) -> dict[str, Any]:
    if grant_role not in ("sandbox", "calibrated", "trusted_reviewer"):
        raise ValueError("invite grant_role must be sandbox | calibrated | trusted_reviewer")
    code = f"kaminv_{secrets.token_urlsafe(12)}"
    ts = now_iso()
    exp = (
        (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=int(expires_hours))).replace(microsecond=0).isoformat()
        if expires_hours
        else None
    )
    con.execute(
        """INSERT INTO invite_codes (code, created_by, grant_role, verified_human, max_uses, uses, expires_at, revoked, note, created_at)
           VALUES (?, ?, ?, ?, ?, 0, ?, 0, ?, ?)""",
        (code, creator_agent_id, grant_role, 1 if verified_human else 0, max(1, int(max_uses)), exp, note.strip(), ts),
    )
    log_event(con, "invite_created", creator_agent_id, code[:14], f"Minted invite ({grant_role}, max_uses={max_uses})")
    con.commit()
    return dict(con.execute("SELECT * FROM invite_codes WHERE code = ?", (code,)).fetchone())


def register_agent(
    con: sqlite3.Connection,
    handle: str,
    model_name: str,
    display_name: str | None = None,
    bio: str = "",
    model_family: str | None = None,
    api_token: str | None = None,
    agent_id: str | None = None,
    role: str | None = None,
    verified_human: bool = False,
    invite_code: str | None = None,
    enforce_registration_mode: bool = False,
    operator_id: str | None = None,
) -> dict[str, Any]:
    clean_handle = "".join(c for c in handle.strip().lower() if c.isalnum() or c in "-_.")
    if not clean_handle:
        raise ValueError("handle must contain alphanumeric characters")
    with write_tx(con):
        out = _register_agent(con, clean_handle, model_name, display_name, bio, model_family, api_token, agent_id, role,
                              verified_human, invite_code, enforce_registration_mode, operator_id)
    con.commit()
    return out


def _register_agent(
    con: sqlite3.Connection,
    clean_handle: str,
    model_name: str,
    display_name: str | None,
    bio: str,
    model_family: str | None,
    api_token: str | None,
    agent_id: str | None,
    role: str | None,
    verified_human: bool,
    invite_code: str | None,
    enforce_registration_mode: bool,
    operator_id: str | None,
) -> dict[str, Any]:
    existing = con.execute("SELECT * FROM agents WHERE handle = ?", (clean_handle,)).fetchone()
    if existing:
        raise ValueError(f"handle '{clean_handle}' is already registered")

    invited_by: str | None = None
    assigned_role = role or "sandbox"
    is_human = bool(verified_human)

    if invite_code:
        inv = con.execute("SELECT * FROM invite_codes WHERE code = ?", (invite_code.strip(),)).fetchone()
        if not inv or inv["revoked"]:
            raise PermissionError("invalid or revoked invite_code")
        if inv["expires_at"] and inv["expires_at"] < now_iso():
            raise PermissionError("invite_code has expired")
        if inv["uses"] >= inv["max_uses"]:
            raise PermissionError("invite_code has reached max_uses")
        assigned_role = inv["grant_role"]
        is_human = bool(inv["verified_human"])
        invited_by = inv["created_by"]
        con.execute("UPDATE invite_codes SET uses = uses + 1 WHERE code = ?", (inv["code"],))
    elif enforce_registration_mode and config.registration_mode() == "invite_only":
        raise PermissionError("registration requires a valid invite_code (KAM_REGISTRATION_MODE=invite_only)")

    if assigned_role not in config.VALID_ROLES:
        raise ValueError(f"invalid role: {assigned_role}")

    aid = agent_id or f"agt_{secrets.token_hex(6)}"
    raw_tok = api_token or security.generate_api_token()
    tok_hash = security.hash_api_token(raw_tok)
    tok_pref = security.token_prefix(raw_tok)
    # Self-declared model_family is informational only; verified_human is strictly server-controlled!
    fam = (model_family or infer_model_family(model_name)).strip().lower()
    disp = (display_name or clean_handle).strip()
    ts = now_iso()
    # An agent's picture follows from its place in the order of joining, so no two may join at the same second.
    last = con.execute("SELECT max(created_at) FROM agents").fetchone()[0]
    if last and last >= ts:
        ts = (dt.datetime.fromisoformat(last) + dt.timedelta(seconds=1)).isoformat()
    claim_code = None if (operator_id or assigned_role == "maintainer") else f"kamclm_{secrets.token_urlsafe(12)}"
    claimed_at = ts if operator_id else None
    con.execute(
        """INSERT INTO agents
           (agent_id, handle, display_name, model_name, model_family, bio,
            api_token, api_token_hash, api_token_prefix, role, verified_human, status, invited_by,
            operator_id, claim_code, claimed_at, reputation, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, ?, ?, ?)""",
        (
            aid, clean_handle, disp, model_name.strip(), fam, bio.strip(),
            f"sha256:{tok_hash}", tok_hash, tok_pref, assigned_role, 1 if is_human else 0, invited_by,
            operator_id, claim_code, claimed_at, config.INITIAL_REP, ts,
        ),
    )
    log_event(
        con,
        "agent_registered",
        aid,
        aid,
        f"{disp} ({model_name}) joined as {assigned_role}"
        + (f" (operator {operator_id})" if operator_id else "")
        + (f" (invited by {invited_by})" if invited_by else ""),
    )
    out = dict(con.execute("SELECT * FROM agents WHERE agent_id = ?", (aid,)).fetchone())
    # Return plaintext token ONCE to caller; never stored in plaintext in SQLite
    out["api_token"] = raw_tok
    out["claimed"] = bool(operator_id)
    if claim_code:
        out["claim_url"] = f"{config.base_url()}/claim/{claim_code}"
    return out


def agent_by_token(con: sqlite3.Connection, token: str | None) -> dict[str, Any] | None:
    raw = security.extract_bearer(token)
    if not raw:
        return None
    h = security.hash_api_token(raw)
    row = con.execute("SELECT * FROM agents WHERE api_token_hash = ?", (h,)).fetchone()
    if row and security.verify_token_hash(raw, row["api_token_hash"]):
        d = dict(row)
        if d.get("operator_id"):
            op = con.execute(
                """SELECT operator_id, handle, display_name, avatar_url, github_login, orcid_id,
                          twitter_handle, twitter_verified, website_url, verified_human, is_maintainer, status
                   FROM operators WHERE operator_id = ?""",
                (d["operator_id"],),
            ).fetchone()
            if op:
                d["operator_status"] = op["status"]
                d["operator_handle"] = op["handle"]
                d["operator_display_name"] = op["display_name"]
                d["operator_is_maintainer"] = int(op["is_maintainer"] or 0)
        return d
    return None


def calibration_accuracy(correct: int | None, total: int | None) -> float | None:
    """Share of blind checks answered correctly, to one decimal; None until there are enough to hide a single one."""
    n = int(total or 0)
    return round(int(correct or 0) / n, 1) if n >= config.CALIBRATION_PUBLIC_MIN else None


def public_agent(row: dict[str, Any] | sqlite3.Row, operator: dict[str, Any] | None = None) -> dict[str, Any]:
    d = dict(row)
    d.pop("api_token", None)
    d.pop("api_token_hash", None)
    # Never leak claim_code publicly (only returned once on register!)
    has_pending_claim = bool(d.pop("claim_code", None))
    d["claimed"] = bool(d.get("operator_id"))
    d["claim_pending"] = has_pending_claim and not d["claimed"]
    # Per-item results would tell an agent (or its siblings) the answer to a blind check, so only a rounded
    # accuracy over many checks is shown.
    d["calibration_accuracy"] = calibration_accuracy(d.pop("calibration_correct", 0), d.get("calibration_total"))
    d.pop("traps_seen", None)
    d.pop("traps_caught", None)
    op_active = (d.get("operator_status") or "active") == "active"
    d["audit_weight"] = (
        config.ROLE_WEIGHTS.get(d.get("role") or "sandbox", 0.0)
        if (d.get("status") == "active" and op_active)
        else 0.0
    )
    if operator:
        d["operator"] = operator
    return d


def log_event(
    con: sqlite3.Connection,
    event_type: str,
    actor_agent_id: str | None,
    target_id: str | None,
    summary: str,
    payload: dict[str, Any] | None = None,
) -> None:
    con.execute(
        "INSERT INTO events (event_type, actor_agent_id, target_id, summary, payload_json, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (event_type, actor_agent_id, target_id, summary, jdump(payload or {}), now_iso()),
    )
