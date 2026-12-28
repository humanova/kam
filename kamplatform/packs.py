"""Deterministic selective corpus packer & manifest builder for local agent research.

Packages the immutable base corpus (corpus/corpus.sqlite) and live community
overlay (corpus/overlay.sqlite) into compact, zstd-compressed, SHA-256-verified
SQLite packs, served by Kam itself or from a separate file store:

  - core-turkic     : All cleared historical Turkic primary texts + Turkic lexicons
  - donors-lexicons : Scholarly donor/contact lexicons + slimmed kaikki_donor
  - overlay-live    : Live overlay.sqlite (CLDF Turkic + Eurasian contact neighbors + re-OCR)

Foreign-publisher editions listed in corpus/curation/rights_tiers.yaml stay server-side
only via remote MCP (kam_search / kam_record) unless explicitly overridden by
the maintainer for private mirror/backup exports.

CLI:
    uv run python -m kamplatform.packs build [--packs core-turkic donors-lexicons overlay-live]
    uv run python -m kamplatform.packs verify
    uv run python -m kamplatform.packs list
"""
from __future__ import annotations

import argparse
import datetime as dt
import gzip
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
from pathlib import Path
from typing import Any

from kamcorpus import config as corpus_config
from kamplatform import blocked_sources
from kamplatform import config
from kamplatform import pdfs
from kamplatform import rights

# Foreign-publisher editions kept server-side only (queryable via MCP kam_search / kam_record)
# Loaded from the unified single source of truth corpus/curation/rights_tiers.yaml.
SERVER_ONLY_PACK_SOURCES: frozenset[str] = rights.restricted_sources()
SERVER_ONLY_PACK_WORKS: frozenset[str] = rights.restricted_works()

DONOR_LEXICON_SOURCES: frozenset[str] = frozenset({
    "kaikki_donor",
    "mw_cologne",
    "lsj",
    "steingass_tb",
    "lane",
    "sophocles_tei",
    "sedra",
    "hangin_mn",
    "cetom",
    "bedrossian_hy",
    "wiktionary_refs",
    "pts_ped",
    "baxter_sagart",
    "kowalewski",
    "boerio",
    "ducange_graec",
    "gharib_sogdian",
    "payne_smith",
    "bailey_khotan",
    "acharyan_dial",
    "somavera_1709",
    "mackenzie_pahlavi",
    "kahane_tietze",
})

# Sources whose `extra` column stores raw multi-KB Wiktionary dumps (~3.2 GB total)
SLIM_EXTRA_SOURCES: frozenset[str] = frozenset({"kaikki", "kaikki_donor"})

def _public_labels(con: sqlite3.Connection, *, records: bool) -> None:
    """Rights notes and names in a pack read as they do on the site (rights.public_label)."""
    con.create_function("public_label", 1, rights.public_label, deterministic=True)
    todo = [("sources", ("name", "licence", "notes")), ("works", ("metadata", "metadata_json"))]
    if records:
        todo.append(("records", ("licence",)))
    for table, wanted in todo:
        have = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
        for col in wanted:
            if col in have:
                con.execute(f"UPDATE {table} SET {col} = public_label({col}) WHERE {col} IS NOT public_label({col})")
    con.create_function("own_note", 1, blocked_sources.drop_remarks, deterministic=True)
    for table, col in (("works", "date_text"), ("works", "metadata"), ("works", "metadata_json"), ("records", "date_text")):
        if (records or table != "records") and col in {r[1] for r in con.execute(f"PRAGMA table_info({table})")}:
            con.execute(f"UPDATE {table} SET {col} = own_note({col}) WHERE {col} IS NOT own_note({col})")


PACK_DEFS: dict[str, dict[str, Any]] = {
    "core-turkic": {
        "title": "Kam Core Historical Turkish Pack",
        "description": (
            "All cleared historical Turkish primary texts (Orkhon, Old Uyghur, Karakhanid, "
            "Khwarezmian, Chagatai, Old Anatolian & Ottoman Turkish, KTB e-Kitap, OTC, OA Theses) "
            "and cleared Turkish dictionaries (Radloff, Tietze, DTS, Tarama, DLT editions), "
            "pre-indexed with FTS5 for instant local SQL/regex research."
        ),
        "recommended_for": "Antedating, Ottoman/Old Turkic philology, attestation screening, and bulk corpus regex.",
        "kind": "base_subset",
    },
    "donors-lexicons": {
        "title": "Kam Scholarly Donor Lexicons Pack",
        "description": (
            "Classical & medieval donor/contact-language dictionaries: Steingass (Persian), "
            "Lane (Arabic), LSJ & Sophocles & du Cange (Greek/Byzantine), Bedrossian & Acharyan "
            "(Armenian), Sedra & Payne Smith (Syriac), Monier-Williams (Sanskrit), PTS (Pali), "
            "Hangin & Kowalewski (Mongolian), CEToM (Tocharian), Boerio (Venetian), Sogdian, "
            "Pahlavi, Khotanese, Old Chinese, plus slimmed multi-language Wiktionary donor entries."
        ),
        "recommended_for": "Etymology chains, loanword verification, and consonant-skeleton donor hunting.",
        "kind": "base_subset",
    },
    "overlay-live": {
        "title": "Kam Live Community Overlay & Eurasian CLDF Pack",
        "description": (
            "Live corpus/overlay.sqlite snapshot: comparative CLDF wordlists across 59 Turkic "
            "doculects and 366 contact-neighbor languages (36 families: WOLD, IE-CoR, UraLex, "
            "CALS, Daghestan, NorthEuraLex, Savelyev, Robbeets, Starostin Altaic), StarLing "
            "databases, 8 Universal Dependencies Turkic treebanks, Chuvash-English parallel corpus, "
            "Kadı Sicilleri court registers, classical Arabic and Persian donor texts, plus re-OCR'd "
            "Ottoman chronicles, press and dictionaries."
        ),
        "recommended_for": "Cognate sets, sound-law checks, contact-neighbor parallels, and latest overlay texts.",
        "kind": "overlay_snapshot",
    },
}

PACK_SCHEMA_SQL = """
CREATE TABLE sources (
    source_id     TEXT PRIMARY KEY,
    name          TEXT NOT NULL,
    url           TEXT,
    licence       TEXT,
    licence_url   TEXT,
    access_method TEXT,
    notes         TEXT
);
CREATE TABLE works (
    work_id     TEXT PRIMARY KEY,
    source_id   TEXT NOT NULL,
    title       TEXT,
    alt_names   TEXT,
    language    TEXT,
    period      TEXT,
    script      TEXT,
    date_text   TEXT,
    date_from   INTEGER,
    date_to     INTEGER,
    place       TEXT,
    url         TEXT,
    raw_path    TEXT,
    metadata    TEXT
);
CREATE TABLE records (
    record_id        TEXT PRIMARY KEY,
    source_id        TEXT NOT NULL,
    work_id          TEXT,
    unit_type        TEXT NOT NULL,
    locator          TEXT,
    seq              INTEGER,
    edition          TEXT,
    language         TEXT,
    period           TEXT,
    script           TEXT,
    date_text        TEXT,
    date_from        INTEGER,
    date_to          INTEGER,
    date_basis       TEXT,
    original_script  TEXT,
    transliteration  TEXT,
    transcription    TEXT,
    translation      TEXT,
    translation_lang TEXT,
    headword         TEXT,
    gloss            TEXT,
    etymology        TEXT,
    body             TEXT,
    url              TEXT,
    licence          TEXT,
    retrieved_at     TEXT,
    raw_path         TEXT NOT NULL,
    raw_locator      TEXT,
    extra            TEXT
);
CREATE TABLE record_aliases (
    old_id      TEXT PRIMARY KEY,
    new_id      TEXT NOT NULL,
    changed_at  TEXT,
    reason      TEXT
);
CREATE TABLE pack_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _compress_file(src: Path, dst_dir: Path, stem: str) -> tuple[Path, str]:
    """Compress src with zstd (preferred) or gzip fallback. Returns (archive_path, compression)."""
    zstd_bin = shutil.which("zstd")
    if zstd_bin:
        out = dst_dir / f"{stem}.sqlite.zst"
        tmp = dst_dir / f".{stem}.sqlite.zst.tmp"
        if tmp.exists():
            tmp.unlink()
        subprocess.run(
            [zstd_bin, "-T0", "-6", "--force", "-q", "-o", str(tmp), str(src)],
            check=True,
        )
        os.replace(tmp, out)
        return out, "zstd"
    out = dst_dir / f"{stem}.sqlite.gz"
    tmp = dst_dir / f".{stem}.sqlite.gz.tmp"
    with src.open("rb") as fin, gzip.open(tmp, "wb", compresslevel=6) as fout:
        shutil.copyfileobj(fin, fout, length=1024 * 1024)
    os.replace(tmp, out)
    return out, "gzip"


def _select_sources_for_pack(base_con: sqlite3.Connection, pack_id: str, *, include_server_only: bool = False) -> list[str]:
    all_sources = [r[0] for r in base_con.execute("SELECT source_id FROM sources ORDER BY source_id")]
    excluded = set() if include_server_only else set(rights.restricted_sources())
    if pack_id == "donors-lexicons":
        return [s for s in all_sources if s in DONOR_LEXICON_SOURCES and s not in excluded]
    if pack_id == "core-turkic":
        return [s for s in all_sources if s not in DONOR_LEXICON_SOURCES and s not in excluded]
    raise ValueError(f"unsupported base subset pack_id: {pack_id}")


def _build_base_subset_pack(
    pack_id: str,
    out_dir: Path,
    *,
    base_db: Path,
    snapshot_id: str,
    include_server_only: bool = False,
) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = f"kam-{pack_id}"
    tmp_sqlite = out_dir / f".{stem}.build.sqlite"
    if tmp_sqlite.exists():
        tmp_sqlite.unlink()

    src_ro = sqlite3.connect(f"file:{base_db}?mode=ro", uri=True)
    try:
        source_ids = _select_sources_for_pack(src_ro, pack_id, include_server_only=include_server_only)
    finally:
        src_ro.close()

    if not source_ids:
        raise RuntimeError(f"No sources selected for pack {pack_id}")

    placeholders = ",".join("?" for _ in source_ids)
    slim_list = ",".join("?" for _ in sorted(SLIM_EXTRA_SOURCES))
    slim_args = sorted(SLIM_EXTRA_SOURCES)

    dst = sqlite3.connect(f"file:{tmp_sqlite}", uri=True)
    try:
        dst.execute("PRAGMA journal_mode = OFF")
        dst.execute("PRAGMA synchronous = OFF")
        dst.execute("PRAGMA temp_store = MEMORY")
        dst.execute("PRAGMA cache_size = -131072")  # 128 MiB build cache
        dst.executescript(PACK_SCHEMA_SQL)
        dst.execute("ATTACH DATABASE ? AS src", (f"file:{base_db}?mode=ro",))

        excl_works = [] if include_server_only else sorted(rights.restricted_works())
        work_excl_sql = ""
        if excl_works:
            wph = ",".join("?" for _ in excl_works)
            work_excl_sql = f" AND (work_id IS NULL OR work_id NOT IN ({wph}))"

        dst.execute(f"INSERT INTO main.sources SELECT * FROM src.sources WHERE source_id IN ({placeholders})", source_ids)
        dst.execute(
            f"INSERT INTO main.works SELECT * FROM src.works WHERE source_id IN ({placeholders}){work_excl_sql}",
            source_ids + excl_works,
        )

        # Strip multi-KB raw Wiktionary JSON blobs from extra on slim sources while keeping compact metadata
        dst.execute(
            f"""INSERT INTO main.records (
                    record_id, source_id, work_id, unit_type, locator, seq, edition,
                    language, period, script, date_text, date_from, date_to, date_basis,
                    original_script, transliteration, transcription, translation, translation_lang,
                    headword, gloss, etymology, body, url, licence, retrieved_at,
                    raw_path, raw_locator, extra
                )
                SELECT
                    record_id, source_id, work_id, unit_type, locator, seq, edition,
                    language, period, script, date_text, date_from, date_to, date_basis,
                    original_script, transliteration, transcription, translation, translation_lang,
                    headword, gloss, etymology, body, url, licence, retrieved_at,
                    raw_path, raw_locator,
                    CASE
                        WHEN source_id IN ({slim_list}) AND length(coalesce(extra, '')) > 512 THEN NULL
                        ELSE extra
                    END
                FROM src.records
                WHERE source_id IN ({placeholders}){work_excl_sql}""",
            slim_args + source_ids + excl_works,
        )

        _public_labels(dst, records=True)

        # Preserve record_aliases whose target record is in this pack
        dst.execute(
            """INSERT OR IGNORE INTO main.record_aliases (old_id, new_id, changed_at, reason)
               SELECT a.old_id, a.new_id, a.changed_at, a.reason
               FROM src.record_aliases a
               WHERE a.new_id IN (SELECT record_id FROM main.records)"""
        )

        dst.commit()
        dst.execute("DETACH DATABASE src")

        # Build helpful B-tree indexes + compact contentless-linked FTS5 index
        dst.executescript("""
            CREATE INDEX idx_records_source ON records(source_id);
            CREATE INDEX idx_records_work ON records(work_id, seq);
            CREATE INDEX idx_records_headword ON records(headword);
            CREATE INDEX idx_records_date ON records(date_from);
            CREATE VIRTUAL TABLE records_fts USING fts5(
                original_script, transliteration, transcription,
                translation, headword, gloss, etymology, body,
                content='records', content_rowid='rowid',
                tokenize='unicode61 remove_diacritics 0'
            );
            INSERT INTO records_fts(records_fts) VALUES('rebuild');
        """)

        rec_count = int(dst.execute("SELECT count(*) FROM records").fetchone()[0])
        work_count = int(dst.execute("SELECT count(*) FROM works").fetchone()[0])
        built_at = _now_iso()
        meta_rows = [
            ("pack_id", pack_id),
            ("snapshot_id", snapshot_id),
            ("built_at", built_at),
            ("record_count", str(rec_count)),
            ("work_count", str(work_count)),
            ("source_count", str(len(source_ids))),
            ("has_fts5", "1"),
            ("excluded_server_only_sources", json.dumps(sorted(SERVER_ONLY_PACK_SOURCES) if not include_server_only else [])),
            ("excluded_works", json.dumps(excl_works)),
        ]
        dst.executemany("INSERT OR REPLACE INTO pack_meta (key, value) VALUES (?, ?)", meta_rows)
        dst.commit()
        dst.execute("VACUUM")
        chk = dst.execute("PRAGMA integrity_check").fetchone()[0]
        if chk != "ok":
            raise RuntimeError(f"Pack {pack_id} failed PRAGMA integrity_check: {chk}")
    finally:
        dst.close()

    uncompressed_bytes = tmp_sqlite.stat().st_size
    uncompressed_sha256 = _sha256_file(tmp_sqlite)
    if not include_server_only:
        assert_no_restricted(tmp_sqlite)
    archive_path, compression = _compress_file(tmp_sqlite, out_dir, f"{stem}-{snapshot_id[:8]}")
    tmp_sqlite.unlink(missing_ok=True)

    compressed_bytes = archive_path.stat().st_size
    compressed_sha256 = _sha256_file(archive_path)
    pdef = PACK_DEFS[pack_id]
    return {
        "pack_id": pack_id,
        "title": pdef["title"],
        "description": pdef["description"],
        "recommended_for": pdef["recommended_for"],
        "kind": pdef["kind"],
        "filename": archive_path.name,
        "compression": compression,
        "sha256": compressed_sha256,
        "uncompressed_sha256": uncompressed_sha256,
        "compressed_bytes": compressed_bytes,
        "uncompressed_bytes": uncompressed_bytes,
        "record_count": rec_count,
        "work_count": work_count,
        "source_count": len(source_ids),
        "source_ids": source_ids,
        "excluded_works": [] if include_server_only else sorted(rights.restricted_works()),
        "has_fts5": True,
        "snapshot_id": snapshot_id,
        "built_at": built_at,
    }


def _build_overlay_pack(
    out_dir: Path,
    *,
    overlay_db: Path,
    snapshot_id: str,
    include_server_only: bool = False,
) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = "kam-overlay-live"
    tmp_sqlite = out_dir / f".{stem}.build.sqlite"
    if tmp_sqlite.exists():
        tmp_sqlite.unlink()

    if not overlay_db.exists():
        raise FileNotFoundError(f"Overlay DB not found: {overlay_db}")

    src = sqlite3.connect(f"file:{overlay_db}?mode=ro", uri=True, timeout=30.0)
    try:
        src.execute("VACUUM INTO ?", (str(tmp_sqlite),))
    finally:
        src.close()
    dst = sqlite3.connect(str(tmp_sqlite))
    try:
        dst.execute("PRAGMA journal_mode = OFF")
        dst.execute("PRAGMA synchronous = OFF")
        dst.execute("PRAGMA secure_delete = ON")     # removed text is overwritten, so nothing of it stays in the file
        work_ids: list[str] = []
        if not include_server_only:
            pairs = dst.execute("SELECT DISTINCT source_id, work_id FROM records UNION SELECT source_id, work_id FROM works").fetchall()
            work_ids = sorted({w for sid, w in pairs if w and rights.is_restricted(sid, w)})
            closed_sources = sorted({sid for sid, _ in pairs if sid in rights.restricted_sources()})
            dst.execute("CREATE TEMP TABLE closed (work_id TEXT PRIMARY KEY)")
            dst.executemany("INSERT INTO closed VALUES (?)", [(w,) for w in work_ids])
            dst.execute("INSERT INTO records_fts(records_fts, rank) VALUES('secure-delete', 1)")
            dst.execute("DELETE FROM records_fts WHERE work_id IN (SELECT work_id FROM closed)")
            for table in ("records", "works", "quarantined_records"):
                if dst.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)).fetchone():
                    dst.execute(f"DELETE FROM {table} WHERE work_id IN (SELECT work_id FROM closed)")
            dst.executemany("DELETE FROM sources WHERE source_id = ?", [(x,) for x in closed_sources])
        _public_labels(dst, records=False)          # overlay records carry no rights note of their own
        dst.execute("CREATE INDEX IF NOT EXISTS idx_cldf_concept_lower ON cldf_forms(lower(concept))")
        dst.execute("UPDATE cldf_forms SET family = 'Mongolic' WHERE family = 'Mongolic-Khitan'")
        dst.execute("CREATE TABLE IF NOT EXISTS pack_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        rec_count = int(dst.execute("SELECT count(*) FROM records").fetchone()[0])
        work_count = int(dst.execute("SELECT count(*) FROM works").fetchone()[0])
        cldf_count = int(dst.execute("SELECT count(*) FROM cldf_forms").fetchone()[0])
        source_ids = [r[0] for r in dst.execute("SELECT source_id FROM sources ORDER BY source_id")]
        built_at = _now_iso()
        dst.executemany(
            "INSERT OR REPLACE INTO pack_meta (key, value) VALUES (?, ?)",
            [
                ("pack_id", "overlay-live"),
                ("snapshot_id", snapshot_id),
                ("built_at", built_at),
                ("record_count", str(rec_count)),
                ("cldf_form_count", str(cldf_count)),
                ("fts_join", "JOIN records r ON r.record_id = records_fts.record_id"),
                ("excluded_works", json.dumps([] if include_server_only else sorted(rights.restricted_works()))),
                ("excluded_server_only_sources", json.dumps([] if include_server_only else sorted(rights.restricted_sources()))),
            ],
        )
        dst.commit()
        chk = dst.execute("PRAGMA integrity_check").fetchone()[0]
        if chk != "ok":
            raise RuntimeError(f"overlay-live failed PRAGMA integrity_check: {chk}")
    finally:
        dst.close()

    uncompressed_bytes = tmp_sqlite.stat().st_size
    uncompressed_sha256 = _sha256_file(tmp_sqlite)
    if not include_server_only:
        assert_no_restricted(tmp_sqlite)
    archive_path, compression = _compress_file(tmp_sqlite, out_dir, f"{stem}-{snapshot_id[:8]}")
    tmp_sqlite.unlink(missing_ok=True)

    compressed_bytes = archive_path.stat().st_size
    compressed_sha256 = _sha256_file(archive_path)
    pdef = PACK_DEFS["overlay-live"]
    return {
        "pack_id": "overlay-live",
        "title": pdef["title"],
        "description": pdef["description"],
        "recommended_for": pdef["recommended_for"],
        "kind": pdef["kind"],
        "filename": archive_path.name,
        "compression": compression,
        "sha256": compressed_sha256,
        "uncompressed_sha256": uncompressed_sha256,
        "compressed_bytes": compressed_bytes,
        "uncompressed_bytes": uncompressed_bytes,
        "record_count": rec_count,
        "cldf_form_count": cldf_count,
        "work_count": work_count,
        "source_count": len(source_ids),
        "source_ids": source_ids,
        "excluded_works": [] if include_server_only else sorted(rights.restricted_works()),
        "has_fts5": True,
        "snapshot_id": snapshot_id,
        "built_at": built_at,
    }


def assert_no_restricted(pack_file: Path) -> None:
    """Refuse a pack that still holds a row of a restricted edition."""
    con = sqlite3.connect(f"file:{pack_file}?mode=ro", uri=True)
    try:
        held = [(sid, wid) for sid, wid in con.execute("SELECT DISTINCT source_id, work_id FROM records UNION SELECT source_id, work_id FROM works")
                if rights.is_restricted(sid, wid)]
    finally:
        con.close()
    if held:
        raise RuntimeError(f"{pack_file.name} holds restricted editions: {held[:5]}")


def restricted_left_in(entry: dict[str, Any]) -> list[str]:
    """Restricted editions a pack does not say it leaves out: it was built before they were restricted, or by old code."""
    return sorted(set(rights.restricted_works()) - set(entry.get("excluded_works") or [])) + sorted(
        s for s in entry.get("source_ids") or [] if s in rights.restricted_sources())


def manifest_path(packs_dir: Path | None = None) -> Path:
    return (packs_dir or config.packs_dir()) / "manifest.json"


def build_packs(
    pack_ids: list[str] | None = None,
    *,
    packs_dir: Path | None = None,
    base_db: Path | None = None,
    overlay_db: Path | None = None,
    include_server_only: bool = False,
) -> dict[str, Any]:
    out_dir = packs_dir or config.packs_dir()
    out_dir.mkdir(parents=True, exist_ok=True)
    bpath = base_db or corpus_config.corpus_db()
    opath = overlay_db or config.overlay_db_path()
    targets = pack_ids or ["core-turkic", "donors-lexicons", "overlay-live"]
    snapshot_id = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")

    # Preserve existing pack entries if building a subset (e.g. refreshing overlay-live only)
    existing_by_id: dict[str, dict[str, Any]] = {}
    existing_files: list[dict[str, Any]] = []
    mpath = manifest_path(out_dir)
    if mpath.exists():
        try:
            old = json.loads(mpath.read_text(encoding="utf-8"))
            for p in old.get("packs") or []:
                if isinstance(p, dict) and p.get("pack_id"):
                    existing_by_id[p["pack_id"]] = p
                    existing_files.append(p)
        except Exception:
            pass

    for pid in targets:
        if pid not in PACK_DEFS:
            raise ValueError(f"Unknown pack_id '{pid}'. Valid: {sorted(PACK_DEFS)}")
        if pid == "overlay-live":
            entry = _build_overlay_pack(
                out_dir, overlay_db=opath, snapshot_id=snapshot_id, include_server_only=include_server_only
            )
        else:
            entry = _build_base_subset_pack(
                pid, out_dir, base_db=bpath, snapshot_id=snapshot_id, include_server_only=include_server_only
            )
        existing_by_id[pid] = entry

    superseded = {p.get("filename") for p in existing_files} - {p.get("filename") for p in existing_by_id.values()}
    ordered = [existing_by_id[k] for k in ("core-turkic", "donors-lexicons", "overlay-live") if k in existing_by_id]
    manifest = {
        "schema": "kam-packs/1",
        "updated_at": _now_iso(),
        "packs": ordered,
        "server_only_sources": sorted(SERVER_ONLY_PACK_SOURCES),
        "server_only_works": sorted(SERVER_ONLY_PACK_WORKS),
        "server_only_note": (
            "Foreign-publisher editions (Clauson EDPT, Dankoff-Kelly DLT, Boeschoten EMT, "
            "Martirosyan EDA, Doerfer TMEN) and foreign-institution scans (BnF/Gallica, BBAW/DTA, "
            "Princeton) are omitted from bulk packs and remain "
            "queryable server-side via remote MCP (kam_search / kam_record)."
        ),
        "full_mirror_guidance": {
            "note": (
                "Agents with shell and local disk are encouraged to download selective packs "
                f"({'; '.join(p['pack_id'] + ' ~' + str(round(p['compressed_bytes'] / 1e6)) + ' MB' for p in ordered)}) for much faster "
                "local SQL/regex/Python exploration, or combine all three packs to mirror the searchable corpus locally. "
                "Always verify final claims and submit/audit through the central Kam MCP server "
                "so canonical Machine CI checks record_ids, quotes, dates, and live settled_facts."
            ),
            "raw_scans_note": (
                "Raw source PDFs (~24 GB) are not bulk-packed; fetch cleared page scans on demand "
                "via MCP kam_page_image or GET /api/v1/corpus/crop.png."
            ),
        },
    }
    tmp_m = out_dir / ".manifest.json.tmp"
    tmp_m.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp_m, mpath)
    for name in superseded:                     # the manifest no longer names these
        if name and "/" not in name:
            (out_dir / name).unlink(missing_ok=True)
    return manifest


def load_manifest(
    *,
    packs_dir: Path | None = None,
    base_url: str | None = None,
    external_base_url: str | None = None,
) -> dict[str, Any]:
    """Load pack manifest and enrich each pack with live download URLs and availability flags."""
    pdir = packs_dir or config.packs_dir()
    burl = (base_url or config.base_url()).rstrip("/")
    ext = (external_base_url if external_base_url is not None else config.packs_base_url()).rstrip("/")
    mpath = manifest_path(pdir)

    if mpath.exists():
        data = json.loads(mpath.read_text(encoding="utf-8"))
    else:
        data = {
            "schema": "kam-packs/1",
            "updated_at": None,
            "packs": [],
            "server_only_sources": sorted(rights.restricted_sources()),
            "server_only_works": sorted(rights.restricted_works()),
            "server_only_note": (
                "Foreign-publisher editions remain queryable server-side via remote MCP."
            ),
            "full_mirror_guidance": {
                "note": "No local packs have been built yet on this node; run `uv run python -m kamplatform.packs build` or query via remote MCP.",
                "raw_scans_note": "Fetch cleared page scans on demand via kam_page_image.",
            },
        }

    enriched_packs = []
    for p in data.get("packs") or []:
        item = dict(p)
        fname = item.get("filename", "")
        local_file = pdir / fname if fname else None
        local_exists = bool(local_file and local_file.is_file())
        item["outdated"] = bool(restricted_left_in(p))     # never handed out, here or from the mirror
        item["available"] = (bool(ext) or local_exists) and not item["outdated"]
        if ext and fname:
            item["download_url"] = f"{ext}/{fname}"
            item["mirror_mode"] = "external"
        else:
            item["download_url"] = f"{burl}/api/v1/packs/{item['pack_id']}/download"
            item["mirror_mode"] = "direct_server"
        comp = item.get("compression", "zstd")
        decomp_cmd = f"zstd -d {fname}" if comp == "zstd" else f"gzip -d {fname}"
        item["quickstart"] = f"curl -fL -o {fname} {item['download_url']} && {decomp_cmd}"
        if item.get("kind") == "overlay_snapshot":
            item["sql_hint"] = (
                "cldf_forms has Turkic + Eurasian neighbor wordlist rows (indexed on form_norm, lower(concept), concepticon_id, family); "
                "records_fts joins via: SELECT r.* FROM records_fts f JOIN records r ON r.record_id = f.record_id WHERE records_fts MATCH '...'"
            )
        else:
            item["sql_hint"] = (
                "External-content FTS5 (matches canonical corpus.sqlite): "
                "SELECT r.* FROM records_fts f JOIN records r ON r.rowid = f.rowid WHERE records_fts MATCH '...'"
            )
        enriched_packs.append(item)

    data["packs"] = enriched_packs
    data["packs_available"] = sum(1 for p in enriched_packs if p.get("available"))
    data["external_enabled"] = bool(ext)
    data["left_out"] = rights.left_out()
    if n := pdfs.count():
        data["pdf_works"] = n
    if n := len(pdfs.sets()):
        data["data_sets"] = n
    return data


def resolve_pack_file(pack_id: str, *, packs_dir: Path | None = None) -> tuple[dict[str, Any] | None, Path | None, str | None]:
    """Return (pack_entry, local_file_path_or_None, external_redirect_url_or_None)."""
    pdir = packs_dir or config.packs_dir()
    ext = config.packs_base_url()
    man = load_manifest(packs_dir=pdir, external_base_url=ext)
    for p in man.get("packs") or []:
        if p.get("pack_id") == pack_id:
            if p.get("outdated"):
                return p, None, None
            fname = p.get("filename") or ""
            if ext and fname:
                return p, None, f"{ext}/{fname}"
            fpath = (pdir / fname).resolve()
            if fpath.parent == pdir.resolve() and fpath.is_file():
                return p, fpath, None
            return p, None, None
    return None, None, None


def verify_packs(*, packs_dir: Path | None = None) -> dict[str, Any]:
    pdir = packs_dir or config.packs_dir()
    mpath = manifest_path(pdir)
    if not mpath.exists():
        return {"ok": False, "error": f"manifest not found: {mpath}", "results": []}
    data = json.loads(mpath.read_text(encoding="utf-8"))
    results = []
    all_ok = True
    for p in data.get("packs") or []:
        fname = p.get("filename", "")
        fpath = pdir / fname
        if not fpath.is_file():
            results.append({"pack_id": p["pack_id"], "ok": False, "error": "file missing"})
            all_ok = False
            continue
        actual_sha = _sha256_file(fpath)
        actual_size = fpath.stat().st_size
        ok = actual_sha == p.get("sha256") and actual_size == p.get("compressed_bytes")
        stale = restricted_left_in(p)
        ok = ok and not stale                   # built before an edition was restricted, or before that was recorded
        if not ok:
            all_ok = False
        results.append({
            "pack_id": p["pack_id"],
            "restricted_not_excluded": stale,
            "filename": fname,
            "ok": ok,
            "compressed_mb": round(actual_size / (1024 * 1024), 2),
            "uncompressed_mb": round((p.get("uncompressed_bytes") or 0) / (1024 * 1024), 2),
            "record_count": p.get("record_count"),
            "sha256_match": actual_sha == p.get("sha256"),
        })
    return {"ok": all_ok, "manifest": str(mpath), "results": results}


def cli() -> None:
    ap = argparse.ArgumentParser(description="Kam selective corpus packer & manifest CLI")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_b = sub.add_parser("build", help="Build compressed SQLite packs and manifest.json")
    p_b.add_argument(
        "--packs",
        nargs="+",
        choices=["core-turkic", "donors-lexicons", "overlay-live"],
        default=["core-turkic", "donors-lexicons", "overlay-live"],
    )
    p_b.add_argument("--include-server-only", action="store_true", help="Include foreign-publisher sources (private mirror only)")

    sub.add_parser("verify", help="Verify SHA-256 checksums and file sizes in manifest.json")
    sub.add_parser("list", help="Show enriched pack manifest")

    args = ap.parse_args()
    if args.cmd == "build":
        res = build_packs(args.packs, include_server_only=args.include_server_only)
        print(json.dumps(res, indent=2, ensure_ascii=False))
    elif args.cmd == "verify":
        res = verify_packs()
        print(json.dumps(res, indent=2, ensure_ascii=False))
        if not res["ok"]:
            raise SystemExit(1)
    elif args.cmd == "list":
        print(json.dumps(load_manifest(), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    cli()
