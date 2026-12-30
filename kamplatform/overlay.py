"""Live Community Overlay database (corpus/overlay.sqlite) & ingest worker.

Supports growing the searchable Kam corpus without modifying the immutable base
corpus.sqlite:
  1. Approved community source submissions (JSONL / kam-source/1 manifests)
  2. Re-OCR'd historical dictionary JSONL batches
  3. Open CC-BY CLDF / Lexibank comparative Turkic & Eurasian contact-neighbor
     wordlists (languages.csv, parameters.csv, forms.csv, cognates.csv) with
     structured Cross-Turkic cognate + Eurasian areal parallel lookup for
     Unified Word Pages.
"""
from __future__ import annotations

import argparse
import copy
import csv
import datetime as dt
import functools
import json
import re
import sqlite3
import unicodedata
from pathlib import Path
from typing import Any, Callable

from kamcorpus import time_limit
from kamcorpus.phase2.search import language_is
from kamplatform import blocked_sources
from kamplatform import config, hit_index

SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS sources (
    source_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    url TEXT,
    licence TEXT,
    source_format TEXT,
    rights_mode TEXT DEFAULT 'open_full_text',
    notes TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS works (
    work_id TEXT PRIMARY KEY,
    source_id TEXT NOT NULL REFERENCES sources(source_id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    language TEXT,
    period TEXT,
    script TEXT,
    date_from INTEGER,
    date_to INTEGER,
    date_text TEXT,
    url TEXT,
    metadata_json TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS records (
    record_id TEXT PRIMARY KEY,
    source_id TEXT NOT NULL,
    work_id TEXT NOT NULL,
    unit_type TEXT NOT NULL DEFAULT 'overlay_record',
    locator TEXT,
    seq INTEGER,
    edition TEXT,
    language TEXT,
    period TEXT,
    script TEXT,
    date_text TEXT,
    date_from INTEGER,
    date_to INTEGER,
    date_basis TEXT,
    headword TEXT,
    transliteration TEXT,
    transcription TEXT,
    original_script TEXT,
    translation TEXT,
    gloss TEXT,
    etymology TEXT,
    body TEXT,
    url TEXT,
    extra_json TEXT,
    norm_text TEXT
);

CREATE INDEX IF NOT EXISTS idx_ov_rec_work ON records(work_id, unit_type, seq);
CREATE INDEX IF NOT EXISTS idx_ov_rec_source ON records(source_id);
CREATE INDEX IF NOT EXISTS idx_ov_rec_headword ON records(headword);

CREATE VIRTUAL TABLE IF NOT EXISTS records_fts USING fts5(
    record_id UNINDEXED,
    source_id UNINDEXED,
    work_id UNINDEXED,
    headword,
    norm_text,
    gloss,
    tokenize = 'unicode61 remove_diacritics 0'
);

CREATE TABLE IF NOT EXISTS quarantined_records (
    record_id TEXT PRIMARY KEY,
    work_id TEXT NOT NULL,
    reason TEXT NOT NULL,
    metrics_json TEXT,
    row_json TEXT NOT NULL,
    quarantined_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cldf_forms (
    form_id TEXT PRIMARY KEY,
    dataset_id TEXT NOT NULL,
    language_id TEXT,
    language_name TEXT NOT NULL,
    glottocode TEXT,
    iso639p3 TEXT,
    family TEXT,
    is_turkic INTEGER NOT NULL DEFAULT 1,
    subgroup TEXT,
    concept TEXT NOT NULL,
    concepticon_id TEXT,
    form TEXT NOT NULL,
    form_norm TEXT NOT NULL,
    ipa_or_segments TEXT,
    cognacy_id TEXT,
    loan INTEGER DEFAULT 0,
    source_ref TEXT,
    record_id TEXT
);

CREATE INDEX IF NOT EXISTS idx_cldf_form_norm ON cldf_forms(form_norm);
CREATE INDEX IF NOT EXISTS idx_cldf_concept ON cldf_forms(concept);
CREATE INDEX IF NOT EXISTS idx_cldf_cognacy ON cldf_forms(dataset_id, cognacy_id);
CREATE INDEX IF NOT EXISTS idx_cldf_lang ON cldf_forms(glottocode);
"""

CLDF_POST_MIGRATE_INDEX_SQL = """
CREATE INDEX IF NOT EXISTS idx_cldf_concepticon ON cldf_forms(concepticon_id, is_turkic);
CREATE INDEX IF NOT EXISTS idx_cldf_family ON cldf_forms(family, is_turkic);
CREATE INDEX IF NOT EXISTS idx_cldf_record_id ON cldf_forms(record_id);
"""

# Canonical Turkic branch classification by Glottocode / language-name keywords
TURKIC_SUBGROUP_BY_GLOTTO = {
    # Oghur
    "chuv1255": "Oghur",
    # Oghuz
    "nucl1301": "Oghuz",  # Turkish
    "anat1259": "Oghuz",  # Turkish (Savelyev)
    "nort2697": "Oghuz",  # North Azerbaijani
    "sout2697": "Oghuz",  # South Azerbaijani
    "azer1255": "Oghuz",  # Azerbaijani
    "turk1304": "Oghuz",  # Turkmen
    "gaga1249": "Oghuz",  # Gagauz
    "khor1269": "Oghuz",  # Khorasani Turkic
    "qash1240": "Oghuz",  # Qashqai
    "sala1264": "Oghuz",  # Salar
    "otto1234": "Oghuz",  # Ottoman Turkish
    # Kipchak
    "kaza1248": "Kipchak",  # Kazakh
    "kirg1245": "Kipchak",  # Kyrgyz
    "tata1255": "Kipchak",  # Tatar
    "kaza1250": "Kipchak",  # Kazan Tatar
    "midd1325": "Kipchak",  # Kazan Tatar (Savelyev)
    "bash1264": "Kipchak",  # Bashkir
    "kara1467": "Kipchak",  # Karakalpak
    "noga1249": "Kipchak",  # Nogai
    "kumu1244": "Kipchak",  # Kumyk
    "kumy1244": "Kipchak",  # Kumyk
    "kara1465": "Kipchak",  # Karachay-Balkar
    "crim1257": "Kipchak",  # Crimean Tatar
    "crim1256": "Kipchak",  # Crimean Tatar (Robbeets)
    "kara1464": "Kipchak",  # Karaim
    "sibe1250": "Kipchak",  # Siberian Tatar
    "bara1273": "Kipchak",  # Baraba Tatar
    "kipc1239": "Kipchak",  # Codex Cumanicus / Middle Kipchak
    # Karluk
    "nort2690": "Karluk",  # Northern Uzbek
    "sout2696": "Karluk",  # Southern Uzbek
    "uzbe1247": "Karluk",  # Uzbek
    "uigh1240": "Karluk",  # Uyghur
    "chag1247": "Karluk",  # Chagatai
    "west2406": "Karluk",  # Western Yugur
    # Siberian
    "yaku1245": "Siberian (Lena)",  # Sakha / Yakut
    "dolg1241": "Siberian (Lena)",  # Dolgan
    "tuvi1240": "Siberian (Sayan)",  # Tuvan
    "kara1466": "Siberian (Sayan)",  # Tofa / Karagas
    "tofa1248": "Siberian (Sayan)",  # Tofa
    "khak1248": "Siberian (Yenisei)",  # Khakas
    "shor1247": "Siberian (Yenisei)",  # Shor
    "chul1246": "Siberian (Yenisei)",  # Chulym
    "midd1324": "Siberian (Yenisei)",  # Middle Chulym
    "sout2694": "Siberian (Altai)",  # Southern Altai
    "nort2695": "Siberian (Altai)",  # Northern Altai
    "nort2686": "Siberian (Altai)",  # North Altay
    "west2402": "Siberian",  # Western Yugur / Saryg Yugur
    "oldk1249": "Old Turkic",
    "oldu1238": "Old Turkic",
    # Arghu
    "turk1303": "Arghu",  # Khalaj
    "khal1270": "Arghu",  # Khalaj (Robbeets)
}

TURKIC_NAME_SUBGROUPS = [
    ("chuvash", "Oghur"),
    ("turkish", "Oghuz"),
    ("ottoman", "Oghuz"),
    ("azerbaijani", "Oghuz"),
    ("azerbaidzhan", "Oghuz"),
    ("azeri", "Oghuz"),
    ("turkmen", "Oghuz"),
    ("gagauz", "Oghuz"),
    ("khorasani", "Oghuz"),
    ("qashqai", "Oghuz"),
    ("salar", "Oghuz"),
    ("kazakh", "Kipchak"),
    ("kyrgyz", "Kipchak"),
    ("kirghiz", "Kipchak"),
    ("tatar", "Kipchak"),
    ("bashkir", "Kipchak"),
    ("karakalpak", "Kipchak"),
    ("nogai", "Kipchak"),
    ("noghai", "Kipchak"),
    ("kumyk", "Kipchak"),
    ("karachay", "Kipchak"),
    ("balkar", "Kipchak"),
    ("baraba", "Kipchak"),
    ("karaim", "Kipchak"),
    ("cuman", "Kipchak"),
    ("kipchak", "Kipchak"),
    ("uzbek", "Karluk"),
    ("uyghur", "Karluk"),
    ("uighur", "Karluk"),
    ("chagatai", "Karluk"),
    ("karakhanid", "Old Turkic"),
    ("old turkic", "Old Turkic"),
    ("old_turkic", "Old Turkic"),
    ("oldturkic", "Old Turkic"),
    ("old uighur", "Old Turkic"),
    ("old uyghur", "Old Turkic"),
    ("yakut", "Siberian (Lena)"),
    ("sakha", "Siberian (Lena)"),
    ("dolgan", "Siberian (Lena)"),
    ("tuvan", "Siberian (Sayan)"),
    ("tuvin", "Siberian (Sayan)"),
    ("tuva", "Siberian (Sayan)"),
    ("tofa", "Siberian (Sayan)"),
    ("khakas", "Siberian (Yenisei)"),
    ("khankassian", "Siberian (Yenisei)"),
    ("shor", "Siberian (Yenisei)"),
    ("chulym", "Siberian (Yenisei)"),
    ("altai", "Siberian (Altai)"),
    ("altay", "Siberian (Altai)"),
    ("teleut", "Siberian (Altai)"),
    ("tubalar", "Siberian (Altai)"),
    ("kumandy", "Siberian (Altai)"),
    ("yugur", "Siberian"),
    ("yughur", "Siberian"),
    ("yellow uyghur", "Siberian"),
    ("khalaj", "Arghu"),
]

BRANCH_ORDER = {
    "Old Turkic": 0,
    "Oghuz": 1,
    "Kipchak": 2,
    "Karluk": 3,
    "Siberian (Altai)": 4,
    "Siberian (Yenisei)": 5,
    "Siberian (Sayan)": 6,
    "Siberian (Lena)": 7,
    "Siberian": 8,
    "Arghu": 9,
    "Oghur": 10,
    "Turkic": 11,
}

# Historical & areal priority ordering of Eurasian contact families around Turkic
CONTACT_FAMILY_ORDER: dict[str, int] = {
    "Mongolic": 0,
    "Mongolic-Khitan": 0,
    "Tungusic": 1,
    "Indo-European": 2,
    "Uralic": 3,
    "Kartvelian": 4,
    "Nakh-Daghestanian": 5,
    "Afro-Asiatic": 6,
    "Abkhaz-Adyge": 7,
    "Koreanic": 8,
    "Japonic": 9,
    "Sino-Tibetan": 10,
    "Yeniseian": 11,
    "Yukaghir": 12,
    "Dravidian": 13,
    "Burushaski": 14,
    "Nivkh": 15,
    "Chukotko-Kamchatkan": 16,
    "Ainu": 17,
    "Basque": 18,
    "Eskimo-Aleut": 19,
}

# Target balanced slots (sum = 24) across core Turkic contact families
CORE_CONTACT_QUOTAS: list[tuple[str, int]] = [
    ("Mongolic", 4),
    ("Indo-European", 6),
    ("Uralic", 5),
    ("Tungusic", 2),
    ("Kartvelian", 1),
    ("Nakh-Daghestanian", 1),
    ("Afro-Asiatic", 1),
    ("Koreanic", 1),
    ("Japonic", 1),
    ("Sino-Tibetan", 1),
    ("Yeniseian", 1),
]

# High-value contact languages ranked inside each macro-family bucket
CONTACT_LANG_PRIORITY: dict[str, dict[str, int]] = {
    "Mongolic": {
        "khalkha mongolian": 0,
        "khalkha": 1,
        "middle mongolian (secret history)": 2,
        "buryat": 3,
        "buriat": 4,
        "kalmyk": 5,
        "middle mongolian (muqaddimat al-adab)": 6,
        "kalmyck": 7,
        "oirat": 8,
        "dagur": 9,
        "moghol": 10,
        "shira-yughur": 11,
        "khamnigan": 12,
    },
    "Tungusic": {
        "manchu": 0,
        "evenki": 1,
        "jurchen": 2,
        "nanai": 3,
        "even": 4,
        "oroqen": 5,
        "solon": 6,
        "xibe": 7,
    },
    "Indo-European": {
        # Interleaved across Iranian, Armenic, Greek, Slavic so top 6 span all major contact branches
        "western farsi": 0,
        "armenian": 1,
        "modern greek": 2,
        "russian": 3,
        "ossetian": 4,
        "bulgarian": 5,
        "northern kurdish": 6,
        "romanian": 7,
        "ukrainian": 8,
        "standard albanian": 9,
        "northern pashto": 10,
        "polish": 11,
        "croatian": 12,
        "belarusian": 13,
        "hindi": 14,
        "latin": 15,
        "german": 16,
        "english": 17,
    },
    "Uralic": {
        "hungarian": 0,
        "meadow mari": 1,
        "udmurt": 2,
        "finnish": 3,
        "northern khanty": 4,
        "komi-zyrian": 5,
        "northern mansi": 6,
        "hill mari": 7,
        "erzya": 8,
        "moksha": 9,
        "tundra nenets": 10,
        "estonian": 11,
        "northern selkup": 12,
        "komi-permyak": 13,
    },
    "Kartvelian": {
        "georgian": 0,
    },
    "Nakh-Daghestanian": {
        "avar": 0,
        "lezgian": 1,
        "chechen": 2,
        "dargwa": 3,
        "lak": 4,
        "tsez": 5,
    },
    "Afro-Asiatic": {
        "standard arabic": 0,
        "modern hebrew": 1,
    },
    "Abkhaz-Adyge": {
        "adyghe": 0,
        "abkhaz": 1,
    },
    "Koreanic": {
        "korean": 0,
        "(late) middle korean": 1,
        "jeju": 2,
    },
    "Japonic": {
        "japanese": 0,
        "old japanese": 1,
    },
    "Sino-Tibetan": {
        "mandarin chinese": 0,
    },
    "Yeniseian": {
        "ket": 0,
    },
    "Yukaghir": {
        "northern yukaghir": 0,
        "southern yukaghir": 1,
    },
}

CONTACT_SUBGROUP_PRIORITY: dict[str, int] = {
    "iranian": 20,
    "armenic": 21,
    "graeco-phrygian": 22,
    "balto-slavic": 24,
    "albanian": 26,
    "italic": 28,
    "indo-aryan": 30,
    "germanic": 34,
    "celtic": 38,
    "hungarian": 20,
    "mari": 21,
    "permian": 22,
    "khantyic": 23,
    "mansic": 24,
    "finnic": 25,
    "mordvin": 26,
    "samoyedic": 27,
    "saami": 32,
}


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


_OV_HYPHEN_BREAK = re.compile(r"(?<=\w)[-\u00ad][ \t]*\r?\n[ \t]*(?=\w)")
# Possessive, and only from the start of a word: a printed form line ("______" x 1000) must not be retried from every position.
_OV_INLINE_HYPHEN = re.compile(r"(?<!\w)\w++(?:-\w++)+")


# The OCR model often prints Ottoman ه, ی and ن with the letters Urdu uses for them; the reader sees the same word.
_URDU_LETTERS = str.maketrans({"ہ": "ه", "ھ": "ه", "ە": "ه", "ۀ": "ه", "ۂ": "ه", "ۃ": "ة", "ے": "ی", "ۓ": "ی", "ں": "ن"})


def fold_turkic(text: str | None) -> str:
    """Fold Turkic/Turkish orthography & IPA-like diacritics for robust cross-script matching."""
    if not text:
        return ""
    # Searches fold the same words tens of thousands of times; whole pages are folded once and not worth keeping.
    return _fold_word(text) if len(text) <= 48 else _fold(text)


def _fold(text: str) -> str:
    s = _OV_HYPHEN_BREAK.sub("", text)
    s = s.replace("\u00ad", "").replace("Ǿ", "").replace("ǿ", "")
    s = s.replace("İ", "i").replace("I", "ı").lower()
    # Map common Turkological & Cyrillic/IPA look-alikes before stripping combining marks
    repl = {
        "ı": "i",
        "ï": "i",
        "ä": "e",
        "ğ": "g",
        "ɣ": "g",
        "ʁ": "g",
        "ɡ": "g",
        "ɟ": "g",
        "q": "k",
        "ḳ": "k",
        "ķ": "k",
        "χ": "h",
        "x": "h",
        "ħ": "h",
        "ŧ": "t",
        "ŋ": "ng",
        "ñ": "ng",
        "ş": "s",
        "š": "s",
        "ʃ": "s",
        "ç": "c",
        "č": "c",
        "ǰ": "c",
        "ʥ": "c",
        "tʃ": "c",
        "dʒ": "c",
        "ʒ": "j",
        "ž": "j",
        "ö": "o",
        "ø": "o",
        "ɵ": "o",
        "œ": "o",
        "ɔ": "o",
        "ü": "u",
        "y": "y",
        "ə": "e",
        "æ": "e",
        "ɛ": "e",
        "ɯ": "i",
        "ɨ": "i",
        "ɾ": "r",
        "ʋ": "v",
        "ɑ": "a",
        "ː": "",
        "ˈ": "",
        "ˌ": "",
        "ʼ": "",
        "’": "",
        "'": "",
        "ʿ": "",
        "ʾ": "",
        "-": "",
    }
    for k, v in repl.items():
        s = s.replace(k, v)
    s = s.translate(_URDU_LETTERS)
    s = unicodedata.normalize("NFKD", s)
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")
    s = re.sub(r"[^\w\s]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


_fold_word = functools.lru_cache(maxsize=1 << 17)(_fold)


def _build_norm_text(fields: list[Any]) -> str:
    """Build FTS norm_text: dehyphenated folded text + split izafet/compound hyphen parts (e.g. server-i -> server)."""
    raw = " ".join(str(x) for x in fields if x)
    if not raw:
        return ""
    dehyph = _OV_HYPHEN_BREAK.sub("", raw).replace("\u00ad", "")
    base = fold_turkic(dehyph)
    # Also emit space-split tokens for inline Ottoman izafet/compounds (server-i -> server, bî-hıcâb -> hicab)
    if "-" in dehyph:
        split_parts: list[str] = []
        for m in _OV_INLINE_HYPHEN.finditer(dehyph):
            parts = [fold_turkic(p) for p in m.group(0).split("-")]
            split_parts.extend(p for p in parts if len(p) >= 2)
        if split_parts:
            return base + " " + " ".join(dict.fromkeys(split_parts))
    return base


def refold_records(changed_by: str, *, batch: int = 400, db_path: Path | None = None) -> int:
    """Bring the index in line after a change to fold_turkic(): records whose stored text holds one of the characters in
    `changed_by`. Reads first and writes in short transactions, so other writers and readers are not held up."""
    con = connect(db_path, create=False)
    if con is None:
        return 0
    try:
        con.execute("PRAGMA busy_timeout = 30000")
        like = " OR ".join("norm_text LIKE ?" for _ in changed_by)
        ids = {r[0] for r in con.execute(f"SELECT record_id FROM records WHERE {like}", [f"%{c}%" for c in changed_by])}
        rowids = {rid: rowid for rowid, rid in con.execute("SELECT rowid, record_id FROM records_fts") if rid in ids}
        n = 0
        todo = sorted(rowids)
        for i in range(0, len(todo), batch):
            part = todo[i : i + batch]
            rows = con.execute(
                f"""SELECT record_id, headword, transliteration, transcription, original_script, translation, gloss, etymology, body, norm_text
                    FROM records WHERE record_id IN ({','.join('?' * len(part))})""", part).fetchall()
            new = [(_build_norm_text([r[c] for c in ("headword", "transliteration", "transcription", "original_script", "translation", "gloss",
                                                     "etymology", "body")]), r["record_id"], r["norm_text"]) for r in rows]
            new = [(text, rid) for text, rid, old in new if text != old]
            con.execute("BEGIN IMMEDIATE")
            con.executemany("UPDATE records SET norm_text = ? WHERE record_id = ?", new)
            con.executemany("UPDATE records_fts SET norm_text = ? WHERE rowid = ?", [(text, rowids[rid]) for text, rid in new])
            con.commit()
            n += len(new)
        return n
    finally:
        con.close()


def rebuild_overlay_fts(db_path: Path | None = None) -> dict[str, int]:
    """Rebuild norm_text and records_fts across overlay.sqlite (fixes hyphen-broken & izafet-hyphenated lines)."""
    con = connect(db_path, create=False)
    if con is None:
        return {"updated": 0}
    try:
        con.execute("DELETE FROM records_fts")
        cur = con.execute(
            """SELECT record_id, source_id, work_id, headword, transliteration, transcription,
                      original_script, translation, gloss, etymology, body
               FROM records"""
        )
        n = 0
        while True:
            rows = cur.fetchmany(2000)
            if not rows:
                break
            upd_batch = []
            fts_batch = []
            for r in rows:
                nt = _build_norm_text([
                    r["headword"], r["transliteration"], r["transcription"],
                    r["original_script"], r["translation"], r["gloss"],
                    r["etymology"], r["body"],
                ])
                upd_batch.append((nt, r["record_id"]))
                fts_batch.append((
                    r["record_id"],
                    r["source_id"],
                    r["work_id"],
                    fold_turkic(r["headword"]),
                    nt,
                    fold_turkic(r["gloss"] or r["translation"]),
                ))
            con.executemany("UPDATE records SET norm_text = ? WHERE record_id = ?", upd_batch)
            con.executemany(
                "INSERT INTO records_fts (record_id, source_id, work_id, headword, norm_text, gloss) VALUES (?,?,?,?,?,?)",
                fts_batch,
            )
            n += len(rows)
        con.commit()
        return {"updated": n}
    finally:
        con.close()


def _ensure_cldf_schema(con: sqlite3.Connection) -> bool:
    """Safely migrate legacy cldf_forms tables (adding family/is_turkic) and create indexes. False: no such table yet."""
    tbl = con.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'cldf_forms'"
    ).fetchone()
    if not tbl:
        return False
    cols = {r[1] for r in con.execute("PRAGMA table_info(cldf_forms)").fetchall()}
    existing_idx = {
        r[0]
        for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = 'cldf_forms'"
        ).fetchall()
    }
    needed_idx = {"idx_cldf_concepticon", "idx_cldf_family", "idx_cldf_record_id", "idx_cldf_concept_lower"}
    mutated = False
    if "family" not in cols:
        con.execute("ALTER TABLE cldf_forms ADD COLUMN family TEXT")
        mutated = True
    if "is_turkic" not in cols:
        con.execute("ALTER TABLE cldf_forms ADD COLUMN is_turkic INTEGER NOT NULL DEFAULT 1")
        mutated = True
    if mutated or con.execute("SELECT 1 FROM cldf_forms WHERE family IS NULL LIMIT 1").fetchone():
        con.execute("UPDATE cldf_forms SET family = 'Turkic', is_turkic = 1 WHERE family IS NULL")
        mutated = True
    if con.execute("SELECT 1 FROM cldf_forms WHERE family = 'Mongolic-Khitan' LIMIT 1").fetchone():
        con.execute("UPDATE cldf_forms SET family = 'Mongolic' WHERE family = 'Mongolic-Khitan'")
        mutated = True
    if not needed_idx.issubset(existing_idx):
        for stmt in CLDF_POST_MIGRATE_INDEX_SQL.strip().split(";"):
            stmt = stmt.strip()
            if stmt:
                con.execute(stmt)
        con.execute("CREATE INDEX IF NOT EXISTS idx_cldf_concept_lower ON cldf_forms(lower(concept))")
        mutated = True
    if mutated:
        con.commit()
    return True


# Database files (path, inode) whose CLDF schema this process has checked. A restored backup is a new file.
_SCHEMA_CHECKED: set[tuple[str, int]] = set()


def connect(db_path: Path | None = None, *, create: bool = True) -> sqlite3.Connection | None:
    path = db_path or config.overlay_db_path()
    if not create and not path.exists():
        return None
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path), timeout=30.0)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    if create:
        con.executescript(SCHEMA_SQL)
        _ensure_cldf_schema(con)
    else:
        key = (str(path), path.stat().st_ino)
        if key not in _SCHEMA_CHECKED:
            try:
                if _ensure_cldf_schema(con):
                    _SCHEMA_CHECKED.add(key)
            except sqlite3.OperationalError:
                pass
    return con


def init_overlay_db(db_path: Path | None = None) -> Path:
    path = db_path or config.overlay_db_path()
    con = connect(path, create=True)
    assert con is not None
    con.close()
    return path


def remove_work(work_id: str, *, db_path: Path | None = None) -> int:
    """Cleanly remove a work and its FTS/CLDF rows from overlay.sqlite (used during quarantine rollback)."""
    con = connect(db_path, create=False)
    if con is None:
        return 0
    try:
        n = con.execute("SELECT count(*) FROM records WHERE work_id = ?", (work_id,)).fetchone()[0]
        if n:       # records_fts has no index on work_id: this reads the whole table
            con.execute("DELETE FROM records_fts WHERE work_id = ?", (work_id,))
        con.execute("DELETE FROM records WHERE work_id = ?", (work_id,))
        con.execute("DELETE FROM works WHERE work_id = ?", (work_id,))
        con.commit()
        return int(n)
    finally:
        con.close()


def remove_submission(work_id: str, submission_id: str, *, db_path: Path | None = None) -> int:
    """Remove the work that this submission was ingested as; a work of the same name from anywhere else is left alone."""
    con = connect(db_path, create=False)
    if con is None:
        return 0
    try:
        row = con.execute("SELECT metadata_json FROM works WHERE work_id = ?", (work_id,)).fetchone()
    finally:
        con.close()
    try:
        owner = json.loads(row["metadata_json"] or "{}").get("submission_id") if row else None
    except (ValueError, AttributeError):
        owner = None
    return remove_work(work_id, db_path=db_path) if owner and owner == submission_id else 0


_QUARANTINE_SQL = SCHEMA_SQL[SCHEMA_SQL.index("CREATE TABLE IF NOT EXISTS quarantined_records"):].split(";", 1)[0]


def quarantine_records(
    items: dict[str, dict[str, Any]],
    *,
    db_path: Path | None = None,
) -> int:
    """Take records out of `records` and the search index, keeping each full row in `quarantined_records`.

    `items` maps record_id -> {"reason": str, "metrics": {...}}. One transaction; undo with restore_quarantined()."""
    con = connect(db_path, create=False)
    if con is None or not items:
        return 0
    try:
        con.execute(_QUARANTINE_SQL)
        rows = []
        for rid in items:
            r = con.execute("SELECT * FROM records WHERE record_id = ?", (rid,)).fetchone()
            if r:
                rows.append(dict(r))
        if not rows:
            return 0
        # record_id is not indexed in the FTS table: read its rowids once per work, then delete by rowid.
        want = {r["record_id"] for r in rows}
        fts_rowids: list[tuple[int]] = []
        for wid in sorted({r["work_id"] for r in rows}):
            fts_rowids += [
                (x[0],) for x in con.execute("SELECT rowid, record_id FROM records_fts WHERE work_id = ?", (wid,))
                if x[1] in want
            ]
        ts = now_iso()
        con.executemany(
            """INSERT OR REPLACE INTO quarantined_records
               (record_id, work_id, reason, metrics_json, row_json, quarantined_at) VALUES (?,?,?,?,?,?)""",
            [
                (
                    r["record_id"], r["work_id"], str(items[r["record_id"]].get("reason") or "unspecified"),
                    json.dumps(items[r["record_id"]].get("metrics") or {}, ensure_ascii=False),
                    json.dumps(r, ensure_ascii=False), ts,
                )
                for r in rows
            ],
        )
        con.executemany("DELETE FROM records_fts WHERE rowid = ?", fts_rowids)
        con.executemany("DELETE FROM records WHERE record_id = ?", [(rid,) for rid in want])
        con.commit()
        return len(rows)
    finally:
        con.close()


def upsert_records(
    records: list[dict[str, Any]],
    *,
    work: dict[str, Any] | None = None,
    db_path: Path | None = None,
) -> int:
    """Add or replace single records, leaving the rest of their works alone (a page re-read, a batch of a long OCR run).

    `work` creates the work (and its source) if it is missing and never changes an existing one. The slow part, finding the old
    index rows, happens before the write lock is taken, so other writers wait only for the inserts themselves."""
    con = connect(db_path, create=False)
    if con is None or not records:
        return 0
    try:
        ids = {str(r["record_id"]) for r in records}
        old: set[str] = set()
        for wid in {str(r["work_id"]) for r in records}:
            old |= {x[0] for x in con.execute("SELECT record_id FROM records WHERE work_id = ?", (wid,))} & ids
        fts_rowids: list[tuple[int]] = []
        if old:      # record_id is not indexed in the FTS table: this reads all of it
            works = {str(r["work_id"]) for r in records if str(r["record_id"]) in old}
            for wid in works:
                fts_rowids += [(x[0],) for x in con.execute("SELECT rowid, record_id FROM records_fts WHERE work_id = ?", (wid,)) if x[1] in old]
        ts = now_iso()
        con.execute("BEGIN IMMEDIATE")
        if work:
            con.execute(
                """INSERT OR IGNORE INTO sources (source_id, name, url, licence, source_format, rights_mode, notes, created_at)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (work["source_id"], work.get("source_name") or work["source_id"], work.get("url"), work.get("licence"), "jsonl_records", "open_full_text", "", ts),
            )
            con.execute(
                """INSERT OR IGNORE INTO works (work_id, source_id, title, language, period, script, date_from, date_to, date_text, url,
                   metadata_json, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (work["work_id"], work["source_id"], work.get("title") or work["work_id"], work.get("language"), work.get("period"), work.get("script"),
                 work.get("date_from"), work.get("date_to"), work.get("date_text"), work.get("url"), json.dumps(work.get("metadata") or {}, ensure_ascii=False), ts),
            )
        con.executemany("DELETE FROM records_fts WHERE rowid = ?", fts_rowids)
        for r in records:
            _insert_record(con, r, replace_fts=False)
        con.commit()
        return len(records)
    finally:
        con.close()


def restore_quarantined(record_ids: list[str], *, db_path: Path | None = None) -> int:
    """Put quarantined records back into `records` and the search index exactly as they were.

    A record that has been read anew since keeps its new reading, and the old one stays in quarantine."""
    con = connect(db_path, create=False)
    if con is None:
        return 0
    try:
        con.execute(_QUARANTINE_SQL)
        n = 0
        for rid in record_ids:
            q = con.execute("SELECT row_json FROM quarantined_records WHERE record_id = ?", (rid,)).fetchone()
            if not q or con.execute("SELECT 1 FROM records WHERE record_id = ?", (rid,)).fetchone():
                continue
            row = json.loads(q["row_json"])
            row["extra"] = row.pop("extra_json", None)
            _insert_record(con, row)
            con.execute("DELETE FROM quarantined_records WHERE record_id = ?", (rid,))
            n += 1
        con.commit()
        return n
    finally:
        con.close()


def _quarantined_bodies(con: sqlite3.Connection, work_id: str) -> dict[str, str]:
    """{record_id: body} of a work's quarantined records (empty in databases without the table)."""
    try:
        return {
            r["record_id"]: json.loads(r["row_json"]).get("body") or ""
            for r in con.execute("SELECT record_id, row_json FROM quarantined_records WHERE work_id = ?", (work_id,))
        }
    except sqlite3.OperationalError:
        return {}


_STATS_CACHE: dict[str, tuple[tuple, dict[str, Any]]] = {}


def read_again(record_ids: list[str]) -> set[str]:
    """Of these old scan pages, those that have been read again since: the new reading stands beside the old one."""
    old = [r for r in record_ids if ":reocr" not in r and not r.startswith(("modern_dict:", "open_chronicles:"))]
    con = connect(create=False) if old else None
    if con is None:
        return set()
    try:
        return {r for r in old if con.execute("SELECT 1 FROM records WHERE record_id >= ? AND record_id < ? LIMIT 1", (f"{r}:reocr", f"{r}:reocs")).fetchone()}
    except sqlite3.OperationalError:
        return set()
    finally:
        con.close()


def _db_state(path: Path) -> tuple:
    """What changes whenever the database file is written: size and time of the file and of its write-ahead log.
    An empty log counts as none: a reader creates one without writing anything."""
    out = []
    for f in (path, path.with_name(path.name + "-wal")):
        try:
            st = f.stat()
            out.append((st.st_mtime_ns, st.st_size) if st.st_size else None)
        except OSError:
            out.append(None)
    return tuple(out)


def overlay_stats(db_path: Path | None = None) -> dict[str, Any]:
    """Counts over the whole overlay. They take about a second, and every page asks for them, so the answer
    is kept until the database file changes."""
    path = db_path or config.overlay_db_path()
    key, state = str(path), _db_state(path)
    hit = _STATS_CACHE.get(key)
    if hit and hit[0] == state and state[0] is not None:
        return copy.deepcopy(hit[1])
    stats = _overlay_stats_now(path)
    _STATS_CACHE[key] = (state, stats)
    return copy.deepcopy(stats)


_WORK_COUNTS: dict[str, tuple[tuple, dict[str, int]]] = {}


_WORK_META: dict[str, tuple[tuple, dict[str, dict[str, Any]]]] = {}


def work_metadata(work_id: str | None, *, db_path: Path | None = None) -> dict[str, Any]:
    """What works.metadata_json says about a work, e.g. {"content_advisory": ..., "display_priority": "fallback"}."""
    path = db_path or config.overlay_db_path()
    state = _db_state(path)
    cached = _WORK_META.get(str(path))
    if cached is None or cached[0] != state:
        found: dict[str, dict[str, Any]] = {}
        con = connect(path, create=False)
        if con is not None:
            try:
                for r in con.execute("SELECT work_id, metadata_json FROM works WHERE metadata_json LIKE '%display_priority%' OR metadata_json LIKE '%content_advisory%'"):
                    try:
                        found[r["work_id"]] = json.loads(r["metadata_json"])
                    except ValueError:
                        continue
            except sqlite3.OperationalError:
                pass
            finally:
                con.close()
        cached = _WORK_META[str(path)] = (state, found)
    return cached[1].get(work_id or "", {})


def work_record_counts(db_path: Path | None = None) -> dict[str, int]:
    """Records per work_id, kept until the database file changes (a full count takes ~30 ms and a word page needs
    it about a hundred times). Read-only: callers share the dict."""
    path = db_path or config.overlay_db_path()
    key, state = str(path), _db_state(path)
    hit = _WORK_COUNTS.get(key)
    if hit and hit[0] == state and state[0] is not None:
        return hit[1]
    con = connect(path, create=False)
    if con is None:
        return {}
    try:
        counts = {r[0]: int(r[1]) for r in con.execute("SELECT work_id, count(*) FROM records GROUP BY work_id")}
    finally:
        con.close()
    _WORK_COUNTS[key] = (state, counts)
    return counts


def _overlay_stats_now(db_path: Path | None = None) -> dict[str, Any]:
    con = connect(db_path, create=False)
    if con is None:
        return {
            "sources": 0,
            "works": 0,
            "records": 0,
            "records_fts": 0,
            "cldf_forms": 0,
            "turkic_forms": 0,
            "neighbor_forms": 0,
            "cldf_languages": 0,
            "language_count": 0,
            "turkic_languages": 0,
            "neighbor_languages": 0,
            "cldf_families": 0,
            "families": {},
            "datasets": {},
            "source_list": [],
        }
    try:
        lang_expr = "coalesce(nullif(glottocode, ''), language_name)"
        total_forms = con.execute("SELECT count(*) FROM cldf_forms").fetchone()[0]
        turkic_forms = con.execute("SELECT count(*) FROM cldf_forms WHERE is_turkic = 1").fetchone()[0]
        neighbor_forms = con.execute("SELECT count(*) FROM cldf_forms WHERE is_turkic = 0").fetchone()[0]
        total_langs = con.execute(f"SELECT count(DISTINCT {lang_expr}) FROM cldf_forms").fetchone()[0]
        turkic_langs = con.execute(
            f"SELECT count(DISTINCT {lang_expr}) FROM cldf_forms WHERE is_turkic = 1"
        ).fetchone()[0]
        neighbor_langs = con.execute(
            f"SELECT count(DISTINCT {lang_expr}) FROM cldf_forms WHERE is_turkic = 0"
        ).fetchone()[0]
        families_rows = con.execute(
            f"""SELECT coalesce(nullif(family, ''), 'Other') AS fam,
                       count(*) AS forms,
                       count(DISTINCT {lang_expr}) AS languages
                FROM cldf_forms
                GROUP BY fam
                ORDER BY forms DESC, fam ASC"""
        ).fetchall()
        families = {
            r["fam"]: {"forms": int(r["forms"]), "languages": int(r["languages"])}
            for r in families_rows
        }
        ds_rows = con.execute(
            f"""SELECT dataset_id,
                       count(*) AS forms,
                       sum(CASE WHEN is_turkic = 1 THEN 1 ELSE 0 END) AS turkic_forms,
                       sum(CASE WHEN is_turkic = 0 THEN 1 ELSE 0 END) AS neighbor_forms,
                       count(DISTINCT {lang_expr}) AS languages,
                       count(DISTINCT CASE WHEN is_turkic = 1 THEN {lang_expr} END) AS turkic_languages,
                       count(DISTINCT CASE WHEN is_turkic = 0 THEN {lang_expr} END) AS neighbor_languages
                FROM cldf_forms
                GROUP BY dataset_id
                ORDER BY dataset_id"""
        ).fetchall()
        datasets = {
            r["dataset_id"]: {
                "forms": int(r["forms"]),
                "turkic_forms": int(r["turkic_forms"] or 0),
                "neighbor_forms": int(r["neighbor_forms"] or 0),
                "languages": int(r["languages"]),
                "turkic_languages": int(r["turkic_languages"] or 0),
                "neighbor_languages": int(r["neighbor_languages"] or 0),
            }
            for r in ds_rows
        }
        src_rows = con.execute(
            "SELECT source_id, name, licence, source_format, url FROM sources ORDER BY source_id"
        ).fetchall()
        return {
            "sources": len(src_rows),
            "works": con.execute("SELECT count(*) FROM works").fetchone()[0],
            "records": con.execute("SELECT count(*) FROM records").fetchone()[0],
            # One small row per indexed record. count(*) on records_fts itself reads every stored text: half a minute at 10 GB.
            "records_fts": con.execute("SELECT count(*) FROM records_fts_docsize").fetchone()[0],
            "cldf_forms": total_forms,
            "turkic_forms": turkic_forms,
            "neighbor_forms": neighbor_forms,
            "cldf_languages": total_langs,
            "language_count": total_langs,
            "turkic_languages": turkic_langs,
            "neighbor_languages": neighbor_langs,
            "cldf_families": len(families),
            "families": families,
            "datasets": datasets,
            "source_list": [dict(r) for r in src_rows],
        }
    finally:
        con.close()


def _insert_record(con: sqlite3.Connection, rec: dict[str, Any], *, replace_fts: bool = True) -> None:
    fields = [
        rec.get("headword"),
        rec.get("transliteration"),
        rec.get("transcription"),
        rec.get("original_script"),
        rec.get("translation"),
        rec.get("gloss"),
        rec.get("etymology"),
        rec.get("body"),
    ]
    norm_text = _build_norm_text(fields)
    extra = rec.get("extra")
    if isinstance(extra, (dict, list)):
        extra_json = json.dumps(extra, ensure_ascii=False)
    elif isinstance(extra, str):
        extra_json = extra
    else:
        extra_json = "{}"

    rid = str(rec["record_id"])
    # The FTS delete reads the whole table (record_id is not indexed there), so only for a record that exists.
    if replace_fts and con.execute("SELECT 1 FROM records WHERE record_id = ?", (rid,)).fetchone():
        con.execute("DELETE FROM records_fts WHERE record_id = ?", (rid,))
    con.execute(
        """INSERT OR REPLACE INTO records (
            record_id, source_id, work_id, unit_type, locator, seq, edition,
            language, period, script, date_text, date_from, date_to, date_basis,
            headword, transliteration, transcription, original_script,
            translation, gloss, etymology, body, url, extra_json, norm_text
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            rid,
            str(rec["source_id"]),
            str(rec["work_id"]),
            str(rec.get("unit_type") or "overlay_record"),
            rec.get("locator"),
            rec.get("seq"),
            rec.get("edition"),
            rec.get("language"),
            rec.get("period"),
            rec.get("script"),
            rec.get("date_text"),
            rec.get("date_from"),
            rec.get("date_to"),
            rec.get("date_basis"),
            rec.get("headword"),
            rec.get("transliteration"),
            rec.get("transcription"),
            rec.get("original_script"),
            rec.get("translation"),
            rec.get("gloss"),
            rec.get("etymology"),
            rec.get("body"),
            rec.get("url"),
            extra_json,
            norm_text,
        ),
    )
    con.execute(
        "INSERT INTO records_fts (record_id, source_id, work_id, headword, norm_text, gloss) VALUES (?,?,?,?,?,?)",
        (
            rid,
            str(rec["source_id"]),
            str(rec["work_id"]),
            fold_turkic(rec.get("headword")),
            norm_text,
            fold_turkic(rec.get("gloss") or rec.get("translation")),
        ),
    )


def ingest_submission(
    submission: dict[str, Any],
    *,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Ingest an approved open_full_text source submission into overlay.sqlite as a new work."""
    con = connect(db_path, create=True)
    assert con is not None
    try:
        work_id = str(submission["work_id_proposed"]).strip()
        if con.execute("SELECT 1 FROM works WHERE work_id = ?", (work_id,)).fetchone():
            raise ValueError(f"work_id_exists: {work_id} is already in the overlay")
        source_id = work_id.split(":", 1)[0] if ":" in work_id else "community_overlay"
        ts = now_iso()
        con.execute(
            """INSERT INTO sources (source_id, name, url, licence, source_format, rights_mode, notes, created_at)
               VALUES (?,?,?,?,?,?,?,?)
               ON CONFLICT(source_id) DO NOTHING""",
            (
                source_id,
                f"Community Overlay ({source_id})",
                submission.get("source_url") or "",
                submission.get("licence") or "unspecified",
                submission.get("source_format") or "jsonl_records",
                submission.get("rights_mode") or "open_full_text",
                f"Approved submission {submission.get('submission_id')}",
                ts,
            ),
        )
        ci = submission.get("ci_report")
        if isinstance(ci, str):
            ci = json.loads(ci) if ci else {}
        pm = (ci or {}).get("parsed_manifest") or {}
        comp = pm.get("composed") or {}
        wit = pm.get("witness") or {}
        copied = wit.get("copied") or {}
        date_from = copied.get("from") or comp.get("from")
        date_to = copied.get("to") or comp.get("to") or date_from

        con.execute(
            """INSERT OR REPLACE INTO works (
                work_id, source_id, title, language, period, script,
                date_from, date_to, date_text, url, metadata_json, created_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                work_id,
                source_id,
                submission.get("title") or work_id,
                submission.get("language") or "Turkic",
                submission.get("period") or "",
                submission.get("script") or "Latin",
                date_from,
                date_to,
                f"{date_from}–{date_to}" if date_from and date_to and date_from != date_to else (str(date_from) if date_from else ""),
                submission.get("source_url") or "",
                json.dumps({"submission_id": submission.get("submission_id"), "manifest": pm}, ensure_ascii=False),
                ts,
            ),
        )
        samples = submission.get("sample_records")
        if isinstance(samples, str):
            samples = json.loads(samples) if samples else []
        n = 0
        for idx, rec in enumerate(samples or [], start=1):
            if not isinstance(rec, dict):
                continue
            row = dict(rec)
            rid = str(row.get("record_id") or f"r{idx:05d}").strip()
            row["record_id"] = rid if rid.startswith(f"{work_id}:") else f"{work_id}:{rid}"
            row["source_id"] = source_id
            row["work_id"] = work_id
            row.setdefault("seq", idx)
            row.setdefault("language", submission.get("language"))
            row.setdefault("period", submission.get("period"))
            row.setdefault("script", submission.get("script"))
            row.setdefault("date_from", date_from)
            row.setdefault("date_to", date_to)
            row.setdefault("date_basis", "manuscript_copy" if copied.get("from") else ("composition" if comp.get("from") else "overlay"))
            row.setdefault("edition", submission.get("title"))
            row.setdefault("url", submission.get("source_url"))
            _insert_record(con, row)
            n += 1
        con.commit()
        return {"source_id": source_id, "work_id": work_id, "records_ingested": n}
    finally:
        con.close()


def ingest_jsonl(
    jsonl_path: Path,
    *,
    source_id: str,
    work_id: str,
    title: str,
    language: str = "Turkish",
    period: str = "",
    script: str = "Latin",
    licence: str = "CC-BY-4.0",
    url: str = "",
    date_from: int | None = None,
    date_to: int | None = None,
    date_text: str = "",
    source_format: str = "jsonl_records",
    source_name: str | None = None,
    keep_metadata: bool = False,
    metadata: dict[str, Any] | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Ingest a JSONL file of records into overlay.sqlite, replacing the work's records in one transaction.

    With keep_metadata, a source or work that already exists keeps its own title, licence and dates (a re-OCR changes
    the readings, not the edition)."""
    con = connect(db_path, create=True)
    assert con is not None
    try:
        ts = now_iso()
        on_source = "DO NOTHING" if keep_metadata else """DO UPDATE SET
                   name = COALESCE(NULLIF(excluded.name, ''), sources.name),
                   licence = COALESCE(NULLIF(excluded.licence, ''), sources.licence),
                   source_format = excluded.source_format,
                   notes = excluded.notes"""
        con.execute(
            f"""INSERT INTO sources (source_id, name, url, licence, source_format, rights_mode, notes, created_at)
               VALUES (?,?,?,?,?,?,?,?)
               ON CONFLICT(source_id) {on_source}""",
            (source_id, source_name or title, url, licence, source_format, "open_full_text", f"Ingested from {jsonl_path.name}", ts),
        )
        con.execute(
            f"""INSERT OR {'IGNORE' if keep_metadata else 'REPLACE'} INTO works (
                work_id, source_id, title, language, period, script,
                date_from, date_to, date_text, url, metadata_json, created_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (work_id, source_id, title, language, period, script, date_from, date_to, date_text, url,
             json.dumps(metadata or {}, ensure_ascii=False), ts),
        )
        if con.execute("SELECT 1 FROM records WHERE work_id = ? LIMIT 1", (work_id,)).fetchone():     # else a needless full scan
            con.execute("DELETE FROM records_fts WHERE work_id = ?", (work_id,))
        con.execute("DELETE FROM records WHERE work_id = ?", (work_id,))
        # A page quarantined as an OCR hallucination stays out unless the file brings a different reading of it.
        held = _quarantined_bodies(con, work_id)
        n = n_held = 0
        with jsonl_path.open("r", encoding="utf-8") as fh:
            for idx, line in enumerate(fh, start=1):
                line = line.strip()
                if not line:
                    continue
                rec = json.loads(line)
                rec.setdefault("record_id", f"{work_id}:r{idx:05d}")
                if held and held.get(str(rec["record_id"])) == (rec.get("body") or ""):
                    n_held += 1
                    continue
                rec["source_id"] = source_id
                rec["work_id"] = work_id
                rec.setdefault("seq", idx)
                rec.setdefault("language", language)
                rec.setdefault("period", period)
                rec.setdefault("script", script)
                rec.setdefault("date_from", date_from)
                rec.setdefault("date_to", date_to)
                rec.setdefault("date_text", date_text)
                rec.setdefault("edition", title)
                rec.setdefault("url", url)
                _insert_record(con, rec, replace_fts=False)
                n += 1
        con.commit()
        return {"source_id": source_id, "work_id": work_id, "records_ingested": n,
                **({"records_kept_quarantined": n_held} if n_held else {})}
    finally:
        con.close()


def _normalize_family(raw_family: str | None, *, is_turkic: bool = False) -> str:
    if is_turkic:
        return "Turkic"
    raw = (raw_family or "").strip()
    if not raw:
        return "Other"
    low = raw.lower()
    aliases = {
        "mongolia": "Mongolic",
        "mongolian": "Mongolic",
        "mongolic": "Mongolic",
        "mongolic-khitan": "Mongolic",
        "mongolic_khitan": "Mongolic",
        "turk": "Turkic",
        "turkic": "Turkic",
        "indo-european": "Indo-European",
        "indoeuropean": "Indo-European",
        "afro-asiatic": "Afro-Asiatic",
        "afroasiatic": "Afro-Asiatic",
        "sino-tibetan": "Sino-Tibetan",
        "sinotibetan": "Sino-Tibetan",
        "nakh-daghestanian": "Nakh-Daghestanian",
        "nakh-dagestanian": "Nakh-Daghestanian",
        "east-caucasian": "Nakh-Daghestanian",
        "east caucasian": "Nakh-Daghestanian",
        "saami": "Uralic",
        "ugric": "Uralic",
        "unknown": "Other",
        "none": "Other",
        "other": "Other",
    }
    return aliases.get(low, raw)


def _contact_family_bucket(family: str | None) -> str:
    fam = (family or "Other").strip() or "Other"
    if fam.lower() in ("mongolic", "mongolic-khitan"):
        return "Mongolic"
    return fam


def _classify_turkic_subgroup(name: str, glottocode: str | None, family: str | None = None) -> str | None:
    if family and family.strip():
        fl = family.strip().lower()
        if "turkic" not in fl and "altaic" not in fl:
            return None
    g = (glottocode or "").strip().lower()
    if g in TURKIC_SUBGROUP_BY_GLOTTO:
        return TURKIC_SUBGROUP_BY_GLOTTO[g]
    low = (name or "").lower()
    for kw, branch in TURKIC_NAME_SUBGROUPS:
        if kw in low:
            return branch
    if family and "turkic" in family.lower():
        return "Turkic"
    return None


def ingest_cldf(
    cldf_dir: Path,
    *,
    dataset_id: str,
    title: str,
    licence: str = "CC-BY-4.0",
    url: str = "",
    turkic_only: bool = True,
    include_neighbors: bool | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Ingest a standard CLDF Wordlist directory (languages.csv, parameters.csv, forms.csv, optional cognates.csv).

    When ``turkic_only=False`` (or ``include_neighbors=True``), all languages in the dataset are
    loaded into ``cldf_forms`` with ``family`` and ``is_turkic``, while ONLY ``is_turkic = 1`` rows
    are indexed into ``records`` and ``records_fts`` so full-text search remains Turkic-clean.
    Non-Turkic neighbor ``record_id``s remain deterministically resolvable via ``get_overlay_record``.
    """
    if include_neighbors is not None:
        turkic_only = not bool(include_neighbors)

    cldf_dir = Path(cldf_dir)
    if (cldf_dir / "cldf" / "forms.csv").exists():
        cldf_dir = cldf_dir / "cldf"
    forms_path = cldf_dir / "forms.csv"
    langs_path = cldf_dir / "languages.csv"
    params_path = cldf_dir / "parameters.csv"
    cog_path = cldf_dir / "cognates.csv"
    borrow_path = cldf_dir / "borrowings.csv"
    loans_path = cldf_dir / "loans.csv"
    if not (forms_path.exists() and langs_path.exists() and params_path.exists()):
        raise FileNotFoundError(f"Missing required CLDF CSVs in {cldf_dir}")

    # Load languages
    langs: dict[str, dict[str, Any]] = {}
    with langs_path.open("r", encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh):
            lid = row.get("ID") or row.get("id") or ""
            name = (row.get("Name") or row.get("name") or lid).strip()
            glotto = (row.get("Glottocode") or row.get("glottocode") or "").strip() or None
            iso = (row.get("ISO639P3code") or row.get("ISO_Code") or "").strip() or None
            raw_fam = (row.get("Family") or row.get("family") or "").strip()
            raw_subfam = (
                row.get("Subfamily")
                or row.get("subfamily")
                or row.get("SubGroup")
                or row.get("Subgroup")
                or row.get("subgroup")
                or row.get("Clade")
                or ""
            ).strip()
            if not raw_fam and ("uralic" in name.lower() or "uralic" in raw_subfam.lower()):
                raw_fam = "Uralic"
            fam_hint = raw_fam or (raw_subfam if "turkic" in raw_subfam.lower() else "")
            turkic_branch = _classify_turkic_subgroup(name, glotto, fam_hint)
            is_turkic = 1 if turkic_branch is not None else 0
            if turkic_only and not is_turkic:
                continue
            family = _normalize_family(raw_fam or raw_subfam, is_turkic=bool(is_turkic))
            subgroup = turkic_branch if is_turkic else (raw_subfam or family)
            langs[lid] = {
                "id": lid,
                "name": name,
                "glottocode": glotto,
                "iso": iso,
                "family": family,
                "is_turkic": is_turkic,
                "subgroup": subgroup,
            }

    n_turkic_langs = sum(1 for l in langs.values() if l["is_turkic"] == 1)
    n_neighbor_langs = len(langs) - n_turkic_langs

    # Load parameters (concepts)
    params: dict[str, dict[str, Any]] = {}
    with params_path.open("r", encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh):
            pid = row.get("ID") or row.get("id") or ""
            params[pid] = {
                "id": pid,
                "name": (row.get("Name") or row.get("Concepticon_Gloss") or pid).strip(),
                "concepticon_id": (row.get("Concepticon_ID") or "").strip() or None,
                "concepticon_gloss": (row.get("Concepticon_Gloss") or "").strip() or None,
            }

    # Load optional cognates.csv mapping Form_ID -> Cognateset_ID
    cog_by_form: dict[str, str] = {}
    if cog_path.exists():
        with cog_path.open("r", encoding="utf-8-sig", newline="") as fh:
            for row in csv.DictReader(fh):
                fid = (row.get("Form_ID") or "").strip()
                cid = (row.get("Cognateset_ID") or row.get("Cognacy") or "").strip()
                if fid and cid and fid not in cog_by_form:
                    cog_by_form[fid] = cid

    # Load optional borrowings.csv (WOLD, UraLex) mapping Target_Form_ID -> donor note
    borrow_by_form: dict[str, str] = {}
    if borrow_path.exists():
        with borrow_path.open("r", encoding="utf-8-sig", newline="") as fh:
            for row in csv.DictReader(fh):
                tfid = (row.get("Target_Form_ID") or "").strip()
                if not tfid or tfid in borrow_by_form:
                    continue
                lik = (row.get("Likelihood") or "").strip().lower()
                if lik in ("unlikely", "no", "false"):
                    continue
                donor_lang = (row.get("Source_languoid") or row.get("SourceLanguoid") or "").strip()
                donor_word = (row.get("Source_word") or row.get("Source_form") or "").strip()
                note = " ".join(x for x in (donor_lang, donor_word) if x).strip()
                borrow_by_form[tfid] = f"← {note}" if note else "borrowed"

    # Load optional loans.csv (IE-CoR) mapping Cognateset_ID -> donor note
    loan_by_cog: dict[str, str] = {}
    if loans_path.exists():
        with loans_path.open("r", encoding="utf-8-sig", newline="") as fh:
            for row in csv.DictReader(fh):
                cid = (row.get("Cognateset_ID") or "").strip()
                if not cid or cid in loan_by_cog:
                    continue
                donor_lang = (row.get("Source_languoid") or "").strip()
                donor_form = (row.get("Source_form") or "").strip()
                note = " ".join(x for x in (donor_lang, donor_form) if x).strip()
                loan_by_cog[cid] = f"← {note}" if note else "loan"

    con = connect(db_path, create=True)
    assert con is not None
    try:
        source_id = f"cldf_{dataset_id}"
        work_id = f"{source_id}:wordlist"
        ts = now_iso()
        work_lang = "Turkic & Eurasian (comparative)" if n_neighbor_langs > 0 else "Turkic (comparative)"
        work_date = (
            "Modern & comparative Eurasian wordlist"
            if n_neighbor_langs > 0
            else "Modern & comparative Turkic wordlist"
        )
        con.execute(
            """INSERT INTO sources (source_id, name, url, licence, source_format, rights_mode, notes, created_at)
               VALUES (?,?,?,?,?,?,?,?)
               ON CONFLICT(source_id) DO UPDATE SET
                   name = excluded.name,
                   url = excluded.url,
                   licence = excluded.licence,
                   notes = excluded.notes""",
            (source_id, title, url, licence, "cldf_wordlist", "open_full_text", f"CLDF Wordlist from {cldf_dir.name}", ts),
        )
        con.execute(
            """INSERT OR REPLACE INTO works (
                work_id, source_id, title, language, period, script,
                date_from, date_to, date_text, url, metadata_json, created_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                work_id, source_id, title, work_lang, "Comparative wordlist (CLDF)", "Latin / IPA",
                None, None, work_date, url,
                json.dumps(
                    {
                        "dataset_id": dataset_id,
                        "languages": len(langs),
                        "turkic_languages": n_turkic_langs,
                        "neighbor_languages": n_neighbor_langs,
                    },
                    ensure_ascii=False,
                ),
                ts,
            ),
        )
        con.execute("DELETE FROM cldf_forms WHERE dataset_id = ?", (dataset_id,))
        con.execute("DELETE FROM records_fts WHERE source_id = ?", (source_id,))
        con.execute("DELETE FROM records WHERE source_id = ?", (source_id,))

        n_forms = 0
        n_turkic_forms = 0
        n_neighbor_forms = 0
        seen_indexed_rids: set[str] = set()
        with forms_path.open("r", encoding="utf-8-sig", newline="") as fh:
            for idx, row in enumerate(csv.DictReader(fh), start=1):
                lid = (row.get("Language_ID") or "").strip()
                lang = langs.get(lid)
                if not lang:
                    continue
                pid = (row.get("Parameter_ID") or "").strip()
                param = params.get(pid) or {"name": pid, "concepticon_id": None, "concepticon_gloss": None}
                val_str = (row.get("Value") or "").strip()
                form_str = (row.get("Form") or "").strip()
                raw_form = val_str or form_str
                if not raw_form or raw_form in ("-", "?", "NA"):
                    continue
                orig_fid = (row.get("ID") or f"{idx}").strip()
                fid = f"{dataset_id}:{orig_fid}"
                rid = f"{work_id}:{orig_fid}"
                cognacy = (
                    cog_by_form.get(orig_fid)
                    or (row.get("Cognacy") or "").strip()
                    or (row.get("CogID") or "").strip()
                    or None
                )
                ipa_val = form_str if (val_str and form_str and form_str != val_str) else ""
                segments = ipa_val or (row.get("Segments") or row.get("IPA") or "").strip() or None
                loan_raw = str(row.get("Loan") or row.get("Borrowing") or "").strip().lower()
                b_note = borrow_by_form.get(orig_fid) or (loan_by_cog.get(cognacy) if cognacy else None)
                is_loan = (
                    1
                    if (
                        loan_raw in ("1", "true", "yes", "loan")
                        or bool(b_note)
                        or raw_form.lower().endswith(" bor")
                        or form_str.lower().endswith("_bor")
                    )
                    else 0
                )
                raw_src_ref = (row.get("Source") or "").strip()
                if b_note and b_note not in raw_src_ref:
                    src_ref = f"{b_note} ({raw_src_ref})" if raw_src_ref else b_note
                else:
                    src_ref = raw_src_ref or None
                # Primary folded form (strip parenthetical notes, trailing ' bor' marker, take first comma variant)
                primary_for_norm = re.sub(r"\([^)]*\)", "", raw_form.split(",", 1)[0]).strip()
                primary_for_norm = re.sub(r"\s+bor$", "", primary_for_norm, flags=re.IGNORECASE).strip()
                fnorm = fold_turkic(primary_for_norm)
                concept_label = param["name"]

                con.execute(
                    """INSERT OR REPLACE INTO cldf_forms (
                        form_id, dataset_id, language_id, language_name, glottocode, iso639p3,
                        family, is_turkic, subgroup, concept, concepticon_id, form, form_norm,
                        ipa_or_segments, cognacy_id, loan, source_ref, record_id
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        fid, dataset_id, lid, lang["name"], lang["glottocode"], lang["iso"],
                        lang["family"], lang["is_turkic"], lang["subgroup"], concept_label,
                        param["concepticon_id"], raw_form, fnorm, segments, cognacy, is_loan,
                        src_ref, rid,
                    ),
                )
                n_forms += 1

                # ONLY index Turkic rows into records & records_fts (keeps kam_search fast & Turkic-clean)
                if lang["is_turkic"] == 1:
                    gloss_str = f"{concept_label} ({lang['name']} · {lang['subgroup']})"
                    if cognacy:
                        gloss_str += f" [cog:{cognacy}]"
                    _insert_record(
                        con,
                        {
                            "record_id": rid,
                            "source_id": source_id,
                            "work_id": work_id,
                            "unit_type": "wordlist_form",
                            "locator": f"{lang['name']} · {concept_label}",
                            "seq": idx,
                            "edition": title,
                            "language": lang["name"],
                            "period": f"Comparative ({lang['subgroup']})",
                            "script": "Latin / IPA",
                            "date_basis": "comparative_wordlist",
                            "headword": raw_form,
                            "transcription": raw_form,
                            "gloss": gloss_str,
                            "body": f"{lang['name']} ({lang['glottocode'] or '—'}): {raw_form} — ‘{concept_label}’"
                                    + (f" /{segments}/" if segments else ""),
                            "url": url,
                            "extra": {
                                "dataset_id": dataset_id,
                                "glottocode": lang["glottocode"],
                                "family": lang["family"],
                                "is_turkic": True,
                                "subgroup": lang["subgroup"],
                                "concept": concept_label,
                                "concepticon_id": param["concepticon_id"],
                                "cognacy_id": cognacy,
                                "loan": bool(is_loan),
                                "segments": segments,
                            },
                        },
                        replace_fts=(rid in seen_indexed_rids),
                    )
                    seen_indexed_rids.add(rid)
                    n_turkic_forms += 1
                else:
                    n_neighbor_forms += 1
        con.commit()
        return {
            "dataset_id": dataset_id,
            "source_id": source_id,
            "work_id": work_id,
            "languages_matched": len(langs),
            "turkic_languages": n_turkic_langs,
            "neighbor_languages": n_neighbor_langs,
            "forms_ingested": n_forms,
            "turkic_forms": n_turkic_forms,
            "neighbor_forms": n_neighbor_forms,
            "records_indexed": n_turkic_forms,
        }
    finally:
        con.close()


# Overlay works that are secondary reference dictionaries, etymological dictionaries, glossaries, or donor texts
# (used whenever no kam-source/1 manifest covers the work_id so they are never misclassified as tier="primary").
_OVERLAY_LEXICON_WORK_SUBSTRS = (
    "toparli_kipcak",
    "turan_bahsayis",
    "rasanen_vewt",
    "sevortyan_estja",
    "doerfer_tezcan",
    "meninski",
    "pavet",
    "kieffer_bianchi",
    "redhouse",
    "zenker",
    "hindoglu",
    "vambery",
    "budagov",
    "houtsma",
    "battal_ibni_muhenna",
    "lehce_osmani",
    "kamusu_turki",
    "burhan_1283",
    "ahteri_1847",
    "radloff_",
    "toven_1924",
    "lugat_tibbiye",
    "barbier_meynard",
    "miklosich_",
    "dybo_2013",
    "lugat_i_halimi",
)
_OVERLAY_DONOR_WORK_SUBSTRS = (
    "boerio_",
    "ducange",
    "steingass",
)
_OVERLAY_SCHOLARSHIP_WORK_SUBSTRS = (
    "oruc_beg_atsiz",
    "piri_reis_bahriye",
    "baburnama_beveridge",
    "dede_korkut_ergin",
    "ziya_gokalp_turkculugun_esaslari_1923",    # this copy is a modernised rewrite ("sosyal", "gizil"), not Gökalp's 1923 wording
    "huseyin_rahmi_gurpinar_novels",            # modernised reprints ("öğrenci", "komutan"), not Gürpınar's wording
)
REPUBLICAN_BUCKET = "Republican Turkish"
REPUBLICAN_FROM = 1928                          # Latin alphabet law (Nov. 1928); the Ottoman period ends here on word pages
_OVERLAY_NON_PRIMARY_SOURCES = ("cldf_", "starling_db", "openiti_donors")


def classify_overlay_record(
    source_id: str | None,
    work_id: str | None,
    unit_type: str | None = None,
    *,
    language: str | None = None,
    period: str | None = None,
    date_from: int | None = None,
) -> tuple[str, str]:
    """Return (tier, timeline_bucket) for an unmanifested overlay.sqlite record."""
    sid = (source_id or "").strip()
    wid = (work_id or "").strip()
    ut = (unit_type or "").strip()
    lang = (language or "").strip()

    if sid.startswith("cldf_") or sid == "starling_db" or ut in ("wordlist_form", "dict_entry", "dict_subentry", "lexeme"):
        return "lexicon", "dictionaries"
    if sid == "openiti_donors" or any(s in wid for s in _OVERLAY_DONOR_WORK_SUBSTRS):
        return "lexicon", "donor-language sources"
    if any(s in wid for s in _OVERLAY_LEXICON_WORK_SUBSTRS):
        return "lexicon", "dictionaries"
    if ut == "study_page" or any(s in wid for s in _OVERLAY_SCHOLARSHIP_WORK_SUBSTRS):
        return "scholarship", "other (secondary literature)"
    if sid == "chv_corpus":
        return "primary", "other (secondary literature)"
    if sid == "ud_turkic":
        if "old_turkish" in wid:
            return "primary", "Old Turkic runic"
        return "primary", "other (secondary literature)"
    # Twentieth-century texts are not Ottoman: the date decides, and the period label only where no date is known.
    is_republican = (
        int(date_from) >= REPUBLICAN_FROM if date_from is not None
        else bool(re.search(r"Republican|Cumhuriyet|Modern Turkish", period or "", re.I)) or sid == "modern_press"
    )
    if is_republican:
        if lang and not re.search(r"Turkish|Türkçe", lang, re.I):
            return "primary", "other (secondary literature)"
        return "primary", REPUBLICAN_BUCKET
    if sid in ("kadi_sicilleri", "open_press"):
        return "primary", "Ottoman"
    # Remaining primary historical texts in open_chronicles / reocr_ia / community submissions
    if re.search(r"Old Turkic|runiform", lang, re.I):
        return "primary", "Old Turkic runic"
    if re.search(r"Karakhanid", lang, re.I):
        return "primary", "Karakhanid"
    if re.search(r"Old Uyghur|Old Uigur", lang, re.I):
        return "primary", "Old Uyghur"
    if re.search(r"Khwarezm|Kipchak|Cuman|Chagatai|Middle Turkic", lang, re.I):
        return "primary", "Khwarezm/Kipchak"
    if re.search(r"Old Anatolian", lang, re.I):
        return "primary", "Old Anatolian"
    if date_from is not None and date_from < 1500 and sid == "open_chronicles":
        return "primary", "Old Anatolian"
    return "primary", "Ottoman"


def _is_primary_overlay_work(source_id: str | None, work_id: str | None, unit_type: str | None = None) -> bool:
    tier, bucket = classify_overlay_record(source_id, work_id, unit_type)
    return tier == "primary" and bucket != "other (secondary literature)"


def _fts_query(terms: list[str]) -> str:
    parts = []
    seen = set()
    for raw in terms:
        t = raw.strip()
        prefix = t.endswith("*")
        t_clean = fold_turkic(t.lstrip("=").rstrip("*"))
        if not t_clean:
            continue
        toks = [re.sub(r"[^\w]", "", tok) for tok in t_clean.split()]
        toks = [tok for tok in toks if tok]
        if not toks:
            continue
        if len(toks) > 1:
            phrase = " ".join(toks)
            item = f'"{phrase}"*' if prefix else f'"{phrase}"'
        else:
            item = f"{toks[0]}*" if prefix else f'"{toks[0]}"'
        if item not in seen:
            seen.add(item)
            parts.append(item)
    return " OR ".join(parts)


def undated_matches(
    terms: list[str], *, source: str | None = None, work_id: str | None = None, date_to: int | None = None,
    limit: int = 5, language: str | None = None, db_path: Path | None = None,
) -> tuple[int, list[dict[str, Any]]]:
    """(number of overlay lines that match and have no date, the first `limit` of them). Without a work or source, only
    old texts count; and with `date_to`, only those whose period reaches back that far."""
    from kamplatform.corpus_bridge import PERIOD_BEGINS
    con = connect(db_path, create=False)
    q = _fts_query(terms)
    if con is None or not q:
        return 0, []
    time_limit.watch(con)

    def counts(r: Any) -> bool:
        if language and not language_is(r["language"], language.lower()):
            return False
        tier, period = classify_overlay_record(r["source_id"], r["work_id"], r["unit_type"], language=r["language"],
                                               period=r["period"], date_from=None)
        return bool(source or work_id or tier == "primary") and (date_to is None or PERIOD_BEGINS.get(period, 0) <= int(date_to))

    def example(r: Any) -> dict[str, Any]:
        return {"record_id": r["record_id"], "source_id": r["source_id"], "work_id": r["work_id"], "locator": r["locator"],
                "context": (r["text"] or r["headword"] or "")[:260].replace("\n", " "), "in_overlay": True}

    columns = ("r.record_id, r.source_id, r.work_id, r.unit_type, r.language, r.period, r.locator, r.headword, "
               "coalesce(r.transcription, r.transliteration, r.body, r.gloss) AS text")
    groups = hit_index.undated_groups(con, db_path or config.overlay_db_path(), q, source=source, work_id=work_id, sample=limit)
    if groups is not None:
        try:
            groups = [g for g in groups if counts(g)]
            first = [row for g in groups for row in g["rows"]][:limit]
            found = con.execute(f"SELECT {columns} FROM records r WHERE r.rowid IN ({','.join('?' * len(first))})", first).fetchall()
            return sum(g["count"] for g in groups), [example(r) for r in found]
        finally:
            con.close()

    where, args = ["records_fts MATCH ?"], [q]
    for col, val in (("source_id", source), ("work_id", work_id)):
        if val:
            where.append(f"{col} = ?")
            args.append(val)
    try:
        rows = con.execute(
            f"""WITH f AS MATERIALIZED (SELECT record_id FROM records_fts WHERE {' AND '.join(where)})
                SELECT {columns}
                FROM f JOIN records r ON r.record_id = f.record_id WHERE r.date_from IS NULL""", args).fetchall()
    except sqlite3.OperationalError:
        return 0, []
    finally:
        con.close()
    kept = [r for r in rows if counts(r)]
    return len(kept), [example(r) for r in kept[:limit]]


# A volume known only to fall somewhere in a span ("publication_range") sorts by the span's end, so a word is never
# shown as older than its volume can prove.
_SAFE_YEAR_SQL = (
    "CASE WHEN r.date_basis IN ('publication_range', 'composition_range') "
    "THEN coalesce(r.date_to, r.date_from) ELSE r.date_from END"
)


PLAIN_ORDER_SQL = f"CASE WHEN r.date_from IS NULL THEN 1 ELSE 0 END ASC, {_SAFE_YEAR_SQL} ASC, r.record_id ASC"


def primary_order_sql() -> str:
    """1 for dictionaries, glossaries, donor texts and wordlists, 0 for historical texts, which are shown first."""
    non_prim_like = " OR ".join(
        f"r.work_id LIKE '%{sub}%'"
        for sub in (_OVERLAY_LEXICON_WORK_SUBSTRS + _OVERLAY_DONOR_WORK_SUBSTRS + _OVERLAY_SCHOLARSHIP_WORK_SUBSTRS)
    )
    return (
        "CASE WHEN r.source_id LIKE 'cldf_%' OR r.source_id IN ('starling_db', 'openiti_donors', 'chv_corpus') "
        f"OR r.unit_type IN ('wordlist_form', 'dict_entry', 'dict_subentry', 'lexeme') OR ({non_prim_like}) "
        "THEN 1 ELSE 0 END ASC"
    )


def search_overlay(
    terms: list[str],
    *,
    limit: int = 20,
    source: str | None = None,
    work_id: str | None = None,
    dated_only: bool = False,
    date_from: int | None = None,
    date_to: int | None = None,
    primary_first: bool = True,
    language: str | None = None,
    headword_rank: Callable[[str | None], int] | None = None,
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    con = connect(db_path, create=False)
    if con is None:
        return []
    time_limit.watch(con)
    try:
        q = _fts_query(terms)
        if not q:
            return []
        # Nothing of this source or work here: say so at once, without reading every line that has the word
        for col, value in (("source_id", source), ("work_id", work_id)):
            if value and not con.execute(f"SELECT 1 FROM records WHERE {col} = ? LIMIT 1", (value,)).fetchone():
                return []
        fts_where = ["records_fts MATCH ?"]
        fts_args: list[Any] = [q]
        if source:
            fts_where.append("source_id = ?")
            fts_args.append(source)
        if work_id:
            fts_where.append("work_id = ?")
            fts_args.append(work_id)
        where = ["1=1"]
        args: list[Any] = []
        if date_from is not None:
            where.append("coalesce(r.date_to, r.date_from) >= ?")
            args.append(int(date_from))
            dated_only = True
        if date_to is not None:
            where.append("coalesce(r.date_from, r.date_to) <= ?")
            args.append(int(date_to))
            dated_only = True
        if dated_only:
            where.append("r.date_from IS NOT NULL")
        if language:
            con.create_function("language_is", 2, language_is, deterministic=True)
            where.append("language_is(r.language, ?)")
            args.append(language.lower())
        # When searching across the whole overlay (no explicit source/work filter), order historical primary
        # works BEFORE secondary dictionaries/glossaries/donors so reference glossaries like toparli_kipcak_2007
        # (1250-1500) or openiti_donors (977-1415) never crowd out primary historical witnesses (1391-1891).
        primary = bool(primary_first and not source and not work_id)
        order_sql = f"{primary_order_sql()}, {PLAIN_ORDER_SQL}" if primary else PLAIN_ORDER_SQL
        if headword_rank:
            con.create_function("headword_rank", 1, headword_rank, deterministic=True)
            order_sql = f"headword_rank(r.headword) ASC, {order_sql}"
        # Force FTS5 virtual table as outer loop (prevents O(N_source * FTS) nested scans!)
        sql = f"""
            WITH fts_hits AS MATERIALIZED (
                SELECT record_id FROM records_fts
                WHERE {' AND '.join(fts_where)}
            )
            SELECT r.*, w.title AS work_title
            FROM fts_hits f
            JOIN records r ON r.record_id = f.record_id
            LEFT JOIN works w ON w.work_id = r.work_id
            WHERE {' AND '.join(where)}
            ORDER BY {order_sql}
            LIMIT ?
        """
        path = db_path or config.overlay_db_path()
        places = hit_index.top_rows(
            con, path, q, limit=limit, primary=primary, source=source, work_id=work_id, dated_only=dated_only,
            date_from=date_from, date_to=date_to, language=language.lower() if language else None,
            language_is=language_is, headword_rank=headword_rank,
        )
        if places is None:      # no side index for this state of the overlay: read the overlay itself
            rows = con.execute(sql, fts_args + args + [limit]).fetchall()
        else:
            found = {
                r["_place"]: r
                for r in con.execute(
                    f"""SELECT r.rowid AS _place, r.*, w.title AS work_title
                        FROM records r LEFT JOIN works w ON w.work_id = r.work_id
                        WHERE r.rowid IN ({','.join('?' * len(places))})""",
                    places,
                )
            }
            rows = [found[p] for p in places if p in found]
        needles = [fold_turkic(t.lstrip("=").rstrip("*")) for t in terms if fold_turkic(t.lstrip("=").rstrip("*"))]
        out = []
        for row in rows:
            d = dict(row)
            full_ctx = (d.get("transcription") or d.get("transliteration") or d.get("body") or d.get("gloss") or d.get("headword") or "").replace("\n", " ").strip()
            # Build KWIC snippet centered on matched term instead of always showing chars 0..260 of full-page OCR
            ctx = full_ctx[:260]
            if len(full_ctx) > 260 and needles:
                words_m = list(re.finditer(r"\S+", full_ctx))
                for m in words_m:
                    fw = fold_turkic(m.group(0))
                    if any(nd in fw for nd in needles):
                        lo = max(0, m.start() - 90)
                        hi = min(len(full_ctx), m.end() + 150)
                        prefix = "…" if lo > 0 else ""
                        suffix = "…" if hi < len(full_ctx) else ""
                        ctx = f"{prefix}{full_ctx[lo:hi].strip()}{suffix}"
                        break
            ov_tier, ov_bucket = classify_overlay_record(
                d["source_id"],
                d["work_id"],
                d["unit_type"],
                language=d.get("language"),
                period=d.get("period"),
                date_from=d.get("date_from"),
            )
            out.append({
                "record_id": d["record_id"],
                "source_id": d["source_id"],
                "work_id": d["work_id"],
                "title": d.get("work_title") or d.get("edition") or d["work_id"],
                "unit_type": d["unit_type"],
                "locator": d.get("locator"),
                "language": d.get("language"),
                "period": d.get("period"),
                "date_from": d.get("date_from"),
                "date_to": d.get("date_to"),
                "date_text": blocked_sources.drop_remarks(d.get("date_text")),
                "date_basis": d.get("date_basis"),
                "tier": ov_tier,
                "bucket": ov_bucket,
                "context": ctx,
                "in_overlay": True,
                "manifest_layers": None,
            })
            if headword_rank:
                out[-1]["headword_rank"] = headword_rank(d.get("headword"))
            advisory = work_metadata(d["work_id"], db_path=db_path).get("content_advisory")
            if advisory:
                out[-1]["content_advisory"] = advisory
        return out
    except sqlite3.OperationalError:
        return []
    finally:
        con.close()


def _synthesize_cldf_record(
    con: sqlite3.Connection, cf_row: sqlite3.Row, requested_id: str
) -> dict[str, Any]:
    """Synthesize a full Kam overlay record dict from a cldf_forms row (e.g. Eurasian contact neighbors)."""
    cf = dict(cf_row)
    dataset_id = cf["dataset_id"]
    source_id = f"cldf_{dataset_id}"
    work_id = f"{source_id}:wordlist"
    w = con.execute("SELECT * FROM works WHERE work_id = ?", (work_id,)).fetchone()
    w_dict = dict(w) if w else {}
    title = w_dict.get("title") or dataset_id
    lang_name = cf["language_name"]
    is_turkic = bool(cf.get("is_turkic", 1))
    family = cf.get("family") or ("Turkic" if is_turkic else "Other")
    subgroup = cf.get("subgroup") or family
    concept = cf["concept"]
    raw_form = cf["form"]
    segments = cf.get("ipa_or_segments")
    cognacy = cf.get("cognacy_id")
    glotto = cf.get("glottocode")
    locator = f"{lang_name} · {concept}"
    fam_tag = subgroup if subgroup == family else f"{family} / {subgroup}"
    gloss_str = f"{concept} ({lang_name} · {fam_tag})"
    if cognacy:
        gloss_str += f" [cog:{cognacy}]"
    body_str = (
        f"{lang_name} ({glotto or '—'}, {fam_tag}): {raw_form} — ‘{concept}’"
        + (f" /{segments}/" if segments else "")
    )
    fields = {
        "headword": raw_form,
        "transcription": raw_form,
        "gloss": gloss_str,
        "body": body_str,
    }
    return {
        "record_id": cf["record_id"],
        "requested_id": requested_id,
        "source_id": source_id,
        "work_id": work_id,
        "work_title": title,
        "unit_type": "wordlist_form",
        "locator": locator,
        "seq": None,
        "edition": title,
        "language": lang_name,
        "family": family,
        "subgroup": subgroup,
        "is_turkic": is_turkic,
        "period": f"Comparative ({fam_tag})",
        "script": "Latin / IPA",
        "date_text": blocked_sources.drop_remarks(w_dict.get("date_text")),
        "date_from": None,
        "date_to": None,
        "date_basis": "comparative_wordlist",
        "reference": f"{title}, {locator}",
        "reference_registered": True,
        "tier": "lexicon",
        "tier_registered": True,
        "reading_type": "text",
        "evidence_date": {"from": None, "to": None, "basis": "comparative_wordlist"},
        "font_encoded": False,
        "fields": fields,
        "decoded_fields": {},
        "manifest_layers": None,
        "context": [],
        "has_pdf_scan": False,
        "has_public_scan_crop": False,
        "in_overlay": True,
        "settled_facts": [],
    }


def get_overlay_record(record_id: str, *, context_n: int = 3, db_path: Path | None = None) -> dict[str, Any] | None:
    con = connect(db_path, create=False)
    if con is None:
        return None
    try:
        row = con.execute("SELECT * FROM records WHERE record_id = ?", (record_id,)).fetchone()
        if not row:
            cf = con.execute("SELECT * FROM cldf_forms WHERE record_id = ?", (record_id,)).fetchone()
            if cf:
                return _synthesize_cldf_record(con, cf, record_id)
            return None
        d = dict(row)
        w = con.execute("SELECT * FROM works WHERE work_id = ?", (d["work_id"],)).fetchone()
        ctx = []
        if context_n > 0 and d.get("seq") is not None:
            seq = int(d["seq"])
            ctx = [
                dict(r)
                for r in con.execute(
                    """SELECT record_id, seq, locator,
                              coalesce(transliteration, transcription, original_script, body, gloss) AS t
                       FROM records
                       WHERE work_id = ? AND unit_type = ? AND seq BETWEEN ? AND ?
                       ORDER BY seq""",
                    (d["work_id"], d["unit_type"], seq - context_n, seq + context_n),
                )
            ]
        fields = {
            k: d[k]
            for k in ("transliteration", "transcription", "original_script", "translation", "headword", "gloss", "etymology", "body")
            if d.get(k)
        }
        return {
            "record_id": d["record_id"],
            "requested_id": record_id,
            "source_id": d["source_id"],
            "work_id": d["work_id"],
            "work_title": (dict(w).get("title") if w else None) or d.get("edition"),
            "unit_type": d["unit_type"],
            "locator": d.get("locator"),
            "seq": d.get("seq"),
            "edition": d.get("edition"),
            "language": d.get("language"),
            "period": d.get("period"),
            "script": d.get("script"),
            "date_text": blocked_sources.drop_remarks(d.get("date_text")),
            "date_from": d.get("date_from"),
            "date_to": d.get("date_to"),
            "date_basis": d.get("date_basis"),
            "reference": f"{(dict(w).get('title') if w else d.get('edition') or d['work_id'])}, {d.get('locator') or d['record_id']}",
            "reference_registered": True,
            "tier": classify_overlay_record(
                d["source_id"],
                d["work_id"],
                d["unit_type"],
                language=d.get("language"),
                period=d.get("period"),
                date_from=d.get("date_from"),
            )[0],
            "tier_registered": True,
            "reading_type": "ocr" if "ocr" in (d["unit_type"] or "") else "text",
            "evidence_date": {"from": d.get("date_from"), "to": d.get("date_to"), "basis": d.get("date_basis")},
            "font_encoded": False,
            "fields": fields,
            "decoded_fields": {},
            "manifest_layers": None,
            "context": ctx,
            "has_pdf_scan": False,
            "has_public_scan_crop": False,
            "in_overlay": True,
            "settled_facts": [],
        }
    finally:
        con.close()


def _neighbor_lang_rank(bucket: str, item: dict[str, Any]) -> int:
    lang_low = (item.get("language") or "").strip().lower()
    pri_map = CONTACT_LANG_PRIORITY.get(bucket)
    if pri_map and lang_low in pri_map:
        return pri_map[lang_low]
    sg_low = (item.get("subgroup") or "").strip().lower()
    if sg_low in CONTACT_SUBGROUP_PRIORITY:
        return CONTACT_SUBGROUP_PRIORITY[sg_low]
    return 50


def _neighbor_dataset_rank(dataset_id: str | None) -> int:
    if dataset_id == "northeuralex":
        return 0
    if dataset_id == "robbeetstriangulation":
        return 1
    return 2


def _neighbor_form_order(record_id: str | None) -> int:
    """Prefer primary wordlist entry (-1) over secondary synonyms (-2, -3) in CLDF IDs."""
    if not record_id:
        return 999
    m = re.search(r"-(\d+)$", record_id)
    return int(m.group(1)) if m else 999


def _fetch_contact_neighbors(
    con: sqlite3.Connection,
    *,
    concepticon_id: str | None,
    concept: str,
    max_neighbors: int = 24,
    family_filter: str | None = None,
    subgroup_filter: str | None = None,
    glottocode_filter: str | None = None,
) -> tuple[list[dict[str, Any]], int, list[str]]:
    """Query non-Turkic Eurasian contact neighbors for a concept and return a balanced sample."""
    cap = max(0, int(max_neighbors))
    if cap == 0:
        return [], 0, []

    extra_where: list[str] = []
    extra_args: list[Any] = []
    fam_clean = family_filter.strip() if family_filter and family_filter.strip() else None
    if fam_clean:
        extra_where.append("lower(family) LIKE ?")
        extra_args.append(f"%{fam_clean.lower()}%")
    if subgroup_filter and subgroup_filter.strip():
        extra_where.append("lower(subgroup) LIKE ?")
        extra_args.append(f"%{subgroup_filter.strip().lower()}%")
    if glottocode_filter and glottocode_filter.strip():
        extra_where.append("lower(glottocode) = ?")
        extra_args.append(glottocode_filter.strip().lower())
    extra_sql = (" AND " + " AND ".join(extra_where)) if extra_where else ""

    rows: list[sqlite3.Row] = []
    if concepticon_id:
        rows = con.execute(
            f"SELECT * FROM cldf_forms WHERE is_turkic = 0 AND concepticon_id = ?{extra_sql}",
            [concepticon_id] + extra_args,
        ).fetchall()
    if not rows and concept:
        c_low = concept.strip().lower()
        rows = con.execute(
            f"SELECT * FROM cldf_forms WHERE is_turkic = 0 AND lower(concept) = ?{extra_sql}",
            [c_low] + extra_args,
        ).fetchall()
        if not rows:
            c_base = re.sub(r"\s*\([^)]*\)\s*$", "", c_low).strip()
            if c_base and c_base != c_low:
                rows = con.execute(
                    f"SELECT * FROM cldf_forms WHERE is_turkic = 0 AND lower(concept) = ?{extra_sql}",
                    [c_base] + extra_args,
                ).fetchall()

    if not rows:
        return [], 0, []

    # Deduplicate by (language_name, form), preferring rows with IPA/segments and northeuralex
    by_lf: dict[tuple[str, str], dict[str, Any]] = {}
    for r in rows:
        fam = r["family"] or "Other"
        item = {
            "dataset_id": r["dataset_id"],
            "language": r["language_name"],
            "glottocode": r["glottocode"],
            "family": fam,
            "subgroup": r["subgroup"] or fam,
            "is_turkic": False,
            "form": r["form"],
            "ipa_or_segments": r["ipa_or_segments"],
            "cognacy_id": r["cognacy_id"],
            "loan": bool(r["loan"]),
            "record_id": r["record_id"],
        }
        lf = (item["language"], item["form"])
        prev = by_lf.get(lf)
        if prev is None:
            by_lf[lf] = item
        else:
            prev_key = (_neighbor_dataset_rank(prev["dataset_id"]), 0 if prev["ipa_or_segments"] else 1)
            new_key = (_neighbor_dataset_rank(item["dataset_id"]), 0 if item["ipa_or_segments"] else 1)
            if new_key < prev_key:
                by_lf[lf] = item

    deduped = list(by_lf.values())
    total_neighbor_forms = len(deduped)
    neighbor_families = sorted(
        {d["family"] for d in deduped},
        key=lambda f: (CONTACT_FAMILY_ORDER.get(f, 99), f),
    )

    # Group by macro-family bucket and split into primary (1 per distinct language) + secondary forms
    buckets_raw: dict[str, list[dict[str, Any]]] = {}
    for d in deduped:
        b = _contact_family_bucket(d["family"])
        buckets_raw.setdefault(b, []).append(d)

    primary_q: dict[str, list[dict[str, Any]]] = {}
    secondary_q: dict[str, list[dict[str, Any]]] = {}
    for b, items in buckets_raw.items():
        items.sort(
            key=lambda x: (
                _neighbor_lang_rank(b, x),
                _neighbor_dataset_rank(x["dataset_id"]),
                _neighbor_form_order(x["record_id"]),
                0 if x["ipa_or_segments"] else 1,
                x["language"],
                x["form"],
            )
        )
        seen_lang_keys: set[str] = set()
        prim: list[dict[str, Any]] = []
        sec: list[dict[str, Any]] = []
        for it in items:
            lkey = (it["glottocode"] or it["language"]).strip().lower()
            if lkey not in seen_lang_keys:
                seen_lang_keys.add(lkey)
                prim.append(it)
            else:
                sec.append(it)
        primary_q[b] = prim
        secondary_q[b] = sec

    selected: list[dict[str, Any]] = []
    if fam_clean:
        # User asked for a specific family: fill with all distinct languages first, then secondary variants
        ordered_b = sorted(buckets_raw.keys(), key=lambda b: (CONTACT_FAMILY_ORDER.get(b, 99), b))
        for q_map in (primary_q, secondary_q):
            for b in ordered_b:
                while q_map[b] and len(selected) < cap:
                    selected.append(q_map[b].pop(0))
                if len(selected) >= cap:
                    break
            if len(selected) >= cap:
                break
    else:
        # Phase 1: Interleaved waves across core Turkic-contact families by quota
        max_wave = max(q for _, q in CORE_CONTACT_QUOTAS)
        for wave in range(1, max_wave + 1):
            for b, quota in CORE_CONTACT_QUOTAS:
                if quota < wave:
                    continue
                if primary_q.get(b):
                    selected.append(primary_q[b].pop(0))
                    if len(selected) >= cap:
                        break
            if len(selected) >= cap:
                break

        # Phase 2: Overflow distinct languages (core families first, then peripheral families)
        core_set = {b for b, _ in CORE_CONTACT_QUOTAS}
        all_buckets = sorted(
            buckets_raw.keys(),
            key=lambda b: (0 if b in core_set else 1, CONTACT_FAMILY_ORDER.get(b, 99), b),
        )
        while len(selected) < cap:
            progressed = False
            for b in all_buckets:
                if primary_q.get(b):
                    selected.append(primary_q[b].pop(0))
                    progressed = True
                    if len(selected) >= cap:
                        break
            if not progressed:
                break

        # Phase 3: Secondary variants of already-seen languages if capacity remains
        while len(selected) < cap:
            progressed = False
            for b in all_buckets:
                if secondary_q.get(b):
                    selected.append(secondary_q[b].pop(0))
                    progressed = True
                    if len(selected) >= cap:
                        break
            if not progressed:
                break

    selected.sort(
        key=lambda x: (
            CONTACT_FAMILY_ORDER.get(x["family"], 99),
            _neighbor_lang_rank(_contact_family_bucket(x["family"]), x),
            x["language"],
            x["form"],
        )
    )
    return selected, total_neighbor_forms, neighbor_families


def lookup_comparative_cognates(
    lemma: str,
    *,
    max_concepts: int = 3,
    include_neighbors: bool = True,
    max_neighbors_per_concept: int = 24,
    neighbor_family: str | None = None,
    neighbor_subgroup: str | None = None,
    neighbor_glottocode: str | None = None,
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    """Find cross-Turkic comparative cognate sets (and optional Eurasian contact neighbors) in CLDF overlay."""
    norm = fold_turkic(lemma)
    if not norm or len(norm) < 2:
        return []
    con = connect(db_path, create=False)
    if con is None:
        return []
    try:
        # Step 1 (Turkic cognates): restrict seed & sibling queries to is_turkic = 1
        raw_low = lemma.replace("İ", "i").replace("I", "ı").lower().strip()
        seeds = con.execute(
            """SELECT dataset_id, concept, concepticon_id, cognacy_id, language_name, glottocode, form
               FROM cldf_forms
               WHERE is_turkic = 1 AND form_norm = ?
               ORDER BY CASE WHEN lower(form) = ? THEN 0 ELSE 1 END,
                        CASE WHEN cognacy_id IS NOT NULL THEN 0 ELSE 1 END,
                        CASE
                            WHEN glottocode = 'nucl1301' OR lower(language_name) LIKE '%turkish%' THEN 0
                            WHEN subgroup = 'Oghuz' THEN 1
                            WHEN subgroup = 'Old Turkic' THEN 2
                            ELSE 3
                        END,
                        CASE dataset_id
                            WHEN 'savelyevturkic' THEN 0
                            WHEN 'northeuralex' THEN 1
                            WHEN 'robbeetstriangulation' THEN 2
                            ELSE 3
                        END,
                        dataset_id""",
            (norm, raw_low),
        ).fetchall()

        # Fallback: form starts with norm (handles infinitive -mak/-mek or slight orthographic suffix)
        if not seeds and len(norm) >= 3:
            seeds = con.execute(
                """SELECT dataset_id, concept, concepticon_id, cognacy_id, language_name, glottocode, form
                   FROM cldf_forms
                   WHERE is_turkic = 1
                     AND (form_norm LIKE ? OR form_norm LIKE ?)
                     AND (glottocode = 'nucl1301' OR lower(language_name) LIKE '%turkish%' OR subgroup IN ('Oghuz', 'Old Turkic'))
                   LIMIT 12""",
                (f"{norm}%", f"% {norm}"),
            ).fetchall()

        if not seeds:
            return []

        groups: list[dict[str, Any]] = []
        seen_keys: set[tuple[str, str, str | None]] = set()
        neighbor_cache: dict[tuple[str | None, str], tuple[list[dict[str, Any]], int, list[str]]] = {}
        for s in seeds:
            key = (s["dataset_id"], s["concept"], s["cognacy_id"])
            if key in seen_keys:
                continue
            seen_keys.add(key)

            # Pull Turkic sibling forms in the same cognate set (if cognacy_id present), else same concept
            if s["cognacy_id"]:
                sibs = con.execute(
                    """SELECT * FROM cldf_forms
                       WHERE dataset_id = ? AND concept = ? AND cognacy_id = ? AND is_turkic = 1""",
                    (s["dataset_id"], s["concept"], s["cognacy_id"]),
                ).fetchall()
            else:
                sibs = con.execute(
                    """SELECT * FROM cldf_forms
                       WHERE dataset_id = ? AND concept = ? AND is_turkic = 1""",
                    (s["dataset_id"], s["concept"]),
                ).fetchall()

            forms_list = []
            seen_lang_form: set[tuple[str, str]] = set()
            for r in sibs:
                lf = (r["language_name"], r["form"])
                if lf in seen_lang_form:
                    continue
                seen_lang_form.add(lf)
                forms_list.append({
                    "language": r["language_name"],
                    "glottocode": r["glottocode"],
                    "family": r["family"] or "Turkic",
                    "subgroup": r["subgroup"] or "Turkic",
                    "is_turkic": True,
                    "form": r["form"],
                    "ipa_or_segments": r["ipa_or_segments"],
                    "cognacy_id": r["cognacy_id"],
                    "loan": bool(r["loan"]),
                    "record_id": r["record_id"],
                })
            forms_list.sort(key=lambda x: (BRANCH_ORDER.get(x["subgroup"], 99), x["language"]))

            # Step 2 (Eurasian Contact Neighbors)
            contact_neighbors: list[dict[str, Any]] = []
            total_neighbor_forms = 0
            neighbor_families: list[str] = []
            if include_neighbors:
                nc_key = (s["concepticon_id"], s["concept"].strip().lower())
                if nc_key not in neighbor_cache:
                    neighbor_cache[nc_key] = _fetch_contact_neighbors(
                        con,
                        concepticon_id=s["concepticon_id"],
                        concept=s["concept"],
                        max_neighbors=max_neighbors_per_concept,
                        family_filter=neighbor_family,
                        subgroup_filter=neighbor_subgroup,
                        glottocode_filter=neighbor_glottocode,
                    )
                cached_list, total_neighbor_forms, cached_fams = neighbor_cache[nc_key]
                contact_neighbors = [dict(x) for x in cached_list]
                neighbor_families = list(cached_fams)

            src_row = con.execute(
                "SELECT name, url, licence FROM sources WHERE source_id = ?",
                (f"cldf_{s['dataset_id']}",),
            ).fetchone()
            groups.append({
                "dataset_id": s["dataset_id"],
                "dataset_title": src_row["name"] if src_row else s["dataset_id"],
                "dataset_url": src_row["url"] if src_row else "",
                "licence": src_row["licence"] if src_row else "CC-BY-4.0",
                "concept": s["concept"],
                "concepticon_id": s["concepticon_id"],
                "cognacy_id": s["cognacy_id"],
                "matched_language": s["language_name"],
                "matched_form": s["form"],
                "cognate_scoped": bool(s["cognacy_id"]),
                "language_count": len({f["language"] for f in forms_list}),
                "forms": forms_list,
                "contact_neighbors": contact_neighbors,
                "total_neighbor_forms": total_neighbor_forms,
                "neighbor_families": neighbor_families,
            })
            if len(groups) >= max_concepts:
                break
        return groups
    finally:
        con.close()


def query_cldf_cognates(
    query: str,
    *,
    mode: str = "form",
    subgroup: str | None = None,
    family: str | None = None,
    glottocode: str | None = None,
    include_neighbors: bool = False,
    limit: int = 60,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Comparative query over CLDF Turkic & Eurasian contact-neighbor wordlists by form, concept, or pattern."""
    limit = max(1, min(int(limit), 120))
    mode = (mode or "form").strip().lower()
    if mode not in ("form", "concept", "pattern"):
        raise ValueError("mode must be form | concept | pattern")

    fam_clean = family.strip() if family and family.strip() else None
    fam_low = fam_clean.lower() if fam_clean else None
    non_turkic_family = bool(fam_low and fam_low != "turkic")
    want_neighbors = bool(include_neighbors) or non_turkic_family

    if mode == "form":
        nb_cap = min(limit, 40) if non_turkic_family else min(limit, 24)
        groups = lookup_comparative_cognates(
            query,
            max_concepts=4,
            include_neighbors=want_neighbors and fam_low != "turkic",
            max_neighbors_per_concept=nb_cap,
            neighbor_family=fam_clean if non_turkic_family else None,
            neighbor_subgroup=subgroup,
            neighbor_glottocode=glottocode,
            db_path=db_path,
        )
        # Fallback: if user queried a non-Turkic neighbor form (e.g. 'tenger', 'dalay') with neighbors enabled
        if not groups and want_neighbors and fam_low != "turkic":
            con = connect(db_path, create=False)
            if con is not None:
                try:
                    norm = fold_turkic(query)
                    if norm and len(norm) >= 2:
                        nb_where = ["is_turkic = 0", "form_norm = ?"]
                        nb_args: list[Any] = [norm]
                        if non_turkic_family:
                            nb_where.append("lower(family) LIKE ?")
                            nb_args.append(f"%{fam_low}%")
                        if subgroup:
                            nb_where.append("lower(subgroup) LIKE ?")
                            nb_args.append(f"%{subgroup.strip().lower()}%")
                        if glottocode:
                            nb_where.append("lower(glottocode) = ?")
                            nb_args.append(glottocode.strip().lower())
                        nb_seeds = con.execute(
                            f"""SELECT dataset_id, concept, concepticon_id, cognacy_id,
                                       language_name, glottocode, family, form
                                FROM cldf_forms
                                WHERE {' AND '.join(nb_where)}
                                LIMIT 12""",
                            nb_args,
                        ).fetchall()
                        seen_concepts: set[tuple[str | None, str]] = set()
                        for s in nb_seeds:
                            ck = (s["concepticon_id"], s["concept"].strip().lower())
                            if ck in seen_concepts:
                                continue
                            seen_concepts.add(ck)
                            if s["concepticon_id"]:
                                t_rows = con.execute(
                                    "SELECT * FROM cldf_forms WHERE is_turkic = 1 AND concepticon_id = ?",
                                    (s["concepticon_id"],),
                                ).fetchall()
                            else:
                                t_rows = con.execute(
                                    "SELECT * FROM cldf_forms WHERE is_turkic = 1 AND lower(concept) = ?",
                                    (s["concept"].strip().lower(),),
                                ).fetchall()
                            forms_list = []
                            seen_lf: set[tuple[str, str]] = set()
                            for r in t_rows:
                                lf = (r["language_name"], r["form"])
                                if lf in seen_lf:
                                    continue
                                seen_lf.add(lf)
                                forms_list.append({
                                    "language": r["language_name"],
                                    "glottocode": r["glottocode"],
                                    "family": r["family"] or "Turkic",
                                    "subgroup": r["subgroup"] or "Turkic",
                                    "is_turkic": True,
                                    "form": r["form"],
                                    "ipa_or_segments": r["ipa_or_segments"],
                                    "cognacy_id": r["cognacy_id"],
                                    "loan": bool(r["loan"]),
                                    "record_id": r["record_id"],
                                })
                            forms_list.sort(key=lambda x: (BRANCH_ORDER.get(x["subgroup"], 99), x["language"]))
                            nb_list, nb_total, nb_fams = _fetch_contact_neighbors(
                                con,
                                concepticon_id=s["concepticon_id"],
                                concept=s["concept"],
                                max_neighbors=nb_cap,
                                family_filter=fam_clean if non_turkic_family else None,
                                subgroup_filter=subgroup,
                                glottocode_filter=glottocode,
                            )
                            src_row = con.execute(
                                "SELECT name, url, licence FROM sources WHERE source_id = ?",
                                (f"cldf_{s['dataset_id']}",),
                            ).fetchone()
                            groups.append({
                                "dataset_id": s["dataset_id"],
                                "dataset_title": src_row["name"] if src_row else s["dataset_id"],
                                "dataset_url": src_row["url"] if src_row else "",
                                "licence": src_row["licence"] if src_row else "CC-BY-4.0",
                                "concept": s["concept"],
                                "concepticon_id": s["concepticon_id"],
                                "cognacy_id": s["cognacy_id"],
                                "matched_language": s["language_name"],
                                "matched_form": s["form"],
                                "cognate_scoped": False,
                                "language_count": len({f["language"] for f in forms_list}),
                                "forms": forms_list,
                                "contact_neighbors": nb_list,
                                "total_neighbor_forms": nb_total,
                                "neighbor_families": nb_fams,
                            })
                            if len(groups) >= 4:
                                break
                finally:
                    con.close()

        if subgroup and not non_turkic_family:
            sg_low = subgroup.strip().lower()
            for g in groups:
                g["forms"] = [f for f in g["forms"] if sg_low in (f["subgroup"] or "").lower()]
        if glottocode and not non_turkic_family:
            gc_low = glottocode.strip().lower()
            for g in groups:
                g["forms"] = [f for f in g["forms"] if (f["glottocode"] or "").lower() == gc_low]
        # Deduplicate flat forms summary alongside groups so callers get consistent `forms` across all modes
        flat_forms: list[dict[str, Any]] = []
        seen_f: set[tuple[str, str, str]] = set()
        for g in groups:
            for f in g.get("forms") or []:
                fk = (g["concept"], f["language"], f["form"])
                if fk not in seen_f:
                    seen_f.add(fk)
                    flat_forms.append({"concept": g["concept"], "family": "Turkic", "is_turkic": True, **f})
            if want_neighbors:
                for nb in g.get("contact_neighbors") or []:
                    nk = (g["concept"], nb["language"], nb["form"])
                    if nk not in seen_f:
                        seen_f.add(nk)
                        flat_forms.append({"concept": g["concept"], "is_turkic": False, **nb})
        return {
            "mode": "form",
            "query": query,
            "groups": groups,
            "forms": flat_forms[:limit],
            "count": len(groups),
        }

    con = connect(db_path, create=False)
    if con is None:
        return {"mode": mode, "query": query, "forms": [], "count": 0}
    try:
        where = ["1=1"]
        args: list[Any] = []
        if mode == "concept":
            where.append("lower(concept) LIKE ?")
            args.append(f"%{query.strip().lower()}%")
        else:
            norm = fold_turkic(query)
            if not norm:
                return {"mode": "pattern", "query": query, "forms": [], "count": 0}
            where.append("form_norm LIKE ?")
            args.append(f"%{norm}%")

        if fam_low:
            if fam_low == "turkic":
                where.append("is_turkic = 1")
            else:
                where.append("lower(family) LIKE ?")
                args.append(f"%{fam_low}%")
        elif not include_neighbors:
            where.append("is_turkic = 1")

        if subgroup:
            where.append("lower(subgroup) LIKE ?")
            args.append(f"%{subgroup.strip().lower()}%")
        if glottocode:
            where.append("lower(glottocode) = ?")
            args.append(glottocode.strip().lower())

        exact_q = query.strip().lower()
        rows = con.execute(
            f"""SELECT dataset_id, language_name, glottocode, family, is_turkic, subgroup,
                       concept, concepticon_id, form, ipa_or_segments, cognacy_id, loan, record_id
                FROM cldf_forms
                WHERE {' AND '.join(where)}
                ORDER BY CASE WHEN lower(concept) = ? THEN 0 ELSE 1 END,
                         is_turkic DESC,
                         CASE WHEN dataset_id = 'savelyevturkic' THEN 0 WHEN dataset_id = 'robbeetstriangulation' THEN 1 ELSE 2 END,
                         concept,
                         CASE
                             WHEN family = 'Turkic' THEN 0
                             WHEN family IN ('Mongolic', 'Mongolic-Khitan') THEN 1
                             WHEN family = 'Tungusic' THEN 2
                             WHEN family = 'Indo-European' THEN 3
                             WHEN family = 'Uralic' THEN 4
                             WHEN family = 'Kartvelian' THEN 5
                             WHEN family = 'Nakh-Daghestanian' THEN 6
                             WHEN family = 'Afro-Asiatic' THEN 7
                             ELSE 8
                         END,
                         language_name
                LIMIT ?""",
            args + [exact_q, limit],
        ).fetchall()
        forms = [
            {
                "dataset_id": r["dataset_id"],
                "language": r["language_name"],
                "glottocode": r["glottocode"],
                "family": r["family"] or ("Turkic" if r["is_turkic"] else "Other"),
                "is_turkic": bool(r["is_turkic"]),
                "subgroup": r["subgroup"] or (r["family"] or "Turkic"),
                "concept": r["concept"],
                "concepticon_id": r["concepticon_id"],
                "form": r["form"],
                "ipa_or_segments": r["ipa_or_segments"],
                "cognacy_id": r["cognacy_id"],
                "loan": bool(r["loan"]),
                "record_id": r["record_id"],
            }
            for r in rows
        ]
        forms.sort(
            key=lambda x: (
                x["concept"],
                0 if x["is_turkic"] else 1,
                BRANCH_ORDER.get(x["subgroup"], 99)
                if x["is_turkic"]
                else CONTACT_FAMILY_ORDER.get(x["family"], 99),
                x["language"],
            )
        )
        return {"mode": mode, "query": query, "forms": forms, "count": len(forms)}
    finally:
        con.close()


def cli() -> None:
    ap = argparse.ArgumentParser(description="Kam Community Overlay CLI (ingest CLDF / JSONL into corpus/overlay.sqlite)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_st = sub.add_parser("stats", help="Show overlay DB statistics")
    p_st.set_defaults(func=lambda _a: print(json.dumps(overlay_stats(), indent=2, ensure_ascii=False)))

    p_cldf = sub.add_parser("ingest-cldf", help="Ingest a CLDF Wordlist directory")
    p_cldf.add_argument("cldf_dir", type=Path)
    p_cldf.add_argument("--dataset-id", required=True)
    p_cldf.add_argument("--title", required=True)
    p_cldf.add_argument("--licence", default="CC-BY-4.0")
    p_cldf.add_argument("--url", default="")
    p_cldf.add_argument(
        "--all-languages",
        "--include-neighbors",
        dest="all_languages",
        action="store_true",
        help="Include non-Turkic Eurasian contact-neighbor languages in cldf_forms (records_fts remains Turkic-only)",
    )

    p_jl = sub.add_parser("ingest-jsonl", help="Ingest a JSONL file into overlay.sqlite")
    p_jl.add_argument("jsonl_path", type=Path)
    p_jl.add_argument("--source-id", required=True)
    p_jl.add_argument("--work-id", required=True)
    p_jl.add_argument("--title", required=True)
    p_jl.add_argument("--source-name", default=None)
    p_jl.add_argument("--language", default="Turkish")
    p_jl.add_argument("--period", default="")
    p_jl.add_argument("--script", default="Latin")
    p_jl.add_argument("--licence", default="CC-BY-4.0")
    p_jl.add_argument("--url", default="")
    p_jl.add_argument("--date-from", type=int, default=None)
    p_jl.add_argument("--date-to", type=int, default=None)
    p_jl.add_argument("--date-text", default="")

    args = ap.parse_args()
    if args.cmd == "stats":
        args.func(args)
    elif args.cmd == "ingest-cldf":
        res = ingest_cldf(
            args.cldf_dir,
            dataset_id=args.dataset_id,
            title=args.title,
            licence=args.licence,
            url=args.url,
            turkic_only=not args.all_languages,
        )
        print(json.dumps(res, indent=2, ensure_ascii=False))
    elif args.cmd == "ingest-jsonl":
        res = ingest_jsonl(
            args.jsonl_path,
            source_id=args.source_id,
            work_id=args.work_id,
            title=args.title,
            source_name=args.source_name,
            language=args.language,
            period=args.period,
            script=args.script,
            licence=args.licence,
            url=args.url,
            date_from=args.date_from,
            date_to=args.date_to,
            date_text=args.date_text,
        )
        print(json.dumps(res, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    cli()
