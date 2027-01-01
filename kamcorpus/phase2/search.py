"""Variant-tolerant search over the corpus (phase 2 tool).

The main index (records_fts) matches characters exactly, and the sources spell the same
Old Turkic word in many ways: qapïγ, kapıġ, kapug, ḳapu, tängri/teŋri/tengri, ĳ for ŋ (Okıgu) …
`records_norm` is a derived, contentless FTS5 index over a *search skeleton* of each record
(lower-case, diacritics stripped, then a small fixed set of merges listed in SKELETON). It is
a search aid only: results are always shown from the stored, unmodified record fields.

Build (once, ~minutes):   uv run python -m kamcorpus.phase2.search --build
Refresh one source:       uv run python -m kamcorpus.phase2.search --refresh SOURCE_ID   (after re-ingesting it)
Query:                    uv run python -m kamcorpus.phase2.search 'kapug*' 'kapig*' [--limit 40] [--source wilkens]

With a workspace (KAM_WORKSPACE), every query runs on the base and on the workspace (ws.sqlite + ws_norm.sqlite) and
the results are merged; each hit carries `corpus` ("base" or "workspace"). Rowids are only unique within one file.
A query term is a skeleton prefix (write it in any spelling; it is skeletonised too).
Tokens mixing Latin with Cyrillic look-alike letters are folded to Latin first (HOMOGLYPH).
"""
from __future__ import annotations

import argparse
import functools
import json
import re
import sys
import unicodedata
from pathlib import Path

from kamcorpus import db
from kamcorpus import font_typed
from kamcorpus import legacy_font
from kamcorpus.fetch import ROOT
from kamcorpus.phase2 import date_order

# The skeleton index lives in its own file (derived, regenerable) so that rebuilding it never
# writes to corpus.sqlite while others read it. (An older copy of the table, `records_norm`
# inside corpus.sqlite, is superseded by this file.)
from kamcorpus import config


def __getattr__(name):
    if name == "NORM_DB":                 # resolved when read (KAM_NORM_DB / KAM_DB / KAM_HOME)
        return config.norm_db()
    raise AttributeError(name)


def _norm_path():
    return globals().get("NORM_DB") or config.norm_db()


def _open(corpus_path, norm_path):
    con = db.connect_ro(corpus_path, overlay=False)
    con.execute("ATTACH DATABASE ? AS n", (f"file:{norm_path}?mode=ro",))
    return con


def _con():
    """The base corpus with its skeleton index attached as `n` (read-only)."""
    return _open(None, _norm_path())


def connections():
    """[(label, connection)]: the base, then the workspace if one is set and built. Search each and merge."""
    out = [("base", _con())]
    ws, wn = config.ws_db(), config.ws_norm_db()
    if ws and ws.exists() and wn and wn.exists():
        out.append(("workspace", _open(ws, wn)))
    return out

FIELDS = ["original_script", "transliteration", "transcription", "translation", "headword", "gloss", "etymology", "body"]

# Applied after NFD + removal of combining marks + lower-case. Order matters.
SKELETON = [
    ("ĳ", "ŋ"),              # Okıgu text layer renders ŋ as ĳ
    ("ŋ", "ng"), ("ñ", "ng"),
    ("γ", "g"), ("ɣ", "g"), ("ğ", "g"),
    ("q", "k"), ("ķ", "k"),
    ("χ", "h"), ("x", "h"),
    ("ı", "i"), ("ï", "i"), ("ɨ", "i"), ("ɯ", "i"),
    ("ä", "e"), ("ә", "e"), ("ə", "e"), ("æ", "e"),
    ("β", "b"), ("δ", "d"), ("θ", "t"),
    ("ħ", "h"), ("ŧ", "t"),
    ("đ", "d"), ("ł", "l"), ("ø", "o"),
    ("ᵛ", ""),                # superscript v of Persian xᵛ (ḫᵛāb), e.g. decoded legacy-font text
]
_MARK = re.compile(r"[̀-ͯʰ-˿᪰-᫿]")


# Cyrillic letters that look like Latin ones. Some editions' text layers mix them into Latin
# transcriptions (e.g. "оrduγ" with о U+043E, "Teŋіri" with і U+0456). Folded only inside tokens
# that also contain Latin letters, so genuine Cyrillic (Russian/Kazakh) text is left alone.
HOMOGLYPH = str.maketrans({"а": "a", "е": "e", "о": "o", "р": "p", "с": "c", "у": "y", "х": "x", "і": "i", "ї": "ï",
                           "ј": "j", "к": "k", "м": "m", "н": "h", "т": "t", "в": "b", "ѕ": "s", "ԛ": "q", "ԝ": "w",
                           "А": "A", "Е": "E", "О": "O", "Р": "P", "С": "C", "У": "Y", "Х": "X", "І": "I", "Ї": "Ï",
                           "Ј": "J", "К": "K", "М": "M", "Н": "H", "Т": "T", "В": "B"})
_TOKEN = re.compile(r"\w+")
_LAT = re.compile(r"[A-Za-z\u00c0-\u024f\u1e00-\u1eff]")
_CYR = re.compile(r"[\u0400-\u04ff\u0500-\u052f]")


_APOS = "'’‘"
_APOS_WORD = re.compile(r"\w+(?:[" + _APOS + r"]\w+)+")
_BRACK_WORD = re.compile(r"\w+(?:[\[\]()<>]+\w+)+")


def joined(sk: str) -> str:
    """Apostrophised words joined up (meş'ûm -> meşum, te’essüf -> teessüf), added to the index next to the
    split tokens: unicode61 splits at ' and ’, so the stem alone was not findable."""
    return " ".join(re.sub("[" + _APOS + "]", "", m.group(0)) for m in _APOS_WORD.finditer(sk))


def debracketed(sk: str) -> str:
    """Epigraphic bracket-split words rejoined (a)nč -> anč, i)kin -> ikin, k[ö]r -> kör), added next to split tokens
    so runic/manuscript lacuna brackets never hide words from FTS5."""
    return " ".join(re.sub(r"[\[\]()<>]+", "", m.group(0)) for m in _BRACK_WORD.finditer(sk))


def _fold_mixed(m):
    t = m.group(0)
    return t.translate(HOMOGLYPH) if _LAT.search(t) and _CYR.search(t) else t


def _fold_latin_dominant_cyrillic(s: str) -> str:
    """Fold stray pure-Cyrillic homoglyph tokens (e.g. 'а', 'е', 'аt', 'оn' in bitig runic transcriptions)
    to Latin ONLY when the overall string is predominantly Latin (>= 2x more Latin than Cyrillic chars),
    leaving genuine Russian/Kazakh/Kyrgyz Cyrillic passages completely untouched."""
    if not _CYR.search(s):
        return s
    n_lat = len(_LAT.findall(s))
    n_cyr = len(_CYR.findall(s))
    if n_lat >= 2 * max(1, n_cyr) and n_lat >= 4:
        return _TOKEN.sub(lambda m: m.group(0).translate(HOMOGLYPH) if _CYR.search(m.group(0)) else m.group(0), s)
    return _TOKEN.sub(_fold_mixed, s)


# Arabic-script letters glued to Latin ones ("مُقْشَعِرmuḳşaʿirr", from PDF extraction) are split apart
_ARAB_LAT = re.compile(r"(?<=[\u0600-\u06ff\u0750-\u077f\ufb50-\ufdff\ufe70-\ufeff])(?=[A-Za-z\u00c0-\u024f\u1e00-\u1eff])|"
                       r"(?<=[A-Za-z\u00c0-\u024f\u1e00-\u1eff])(?=[\u0600-\u06ff\u0750-\u077f\ufb50-\ufdff\ufe70-\ufeff])")


_HYPHEN_BREAK = re.compile(r"(?<=\w)-[ \t]*\r?\n[ \t]*(?=\w)")


def dehyphen(s: str) -> str:
    """Rejoin words split by a typesetter's hyphen at a line break ('Tan-\nrıya' -> 'Tanrıya')."""
    return _HYPHEN_BREAK.sub("", s) if s and "-" in s else (s or "")


def skeleton(s: str) -> str:
    if not s:
        return ""
    s = dehyphen(s)
    s = _ARAB_LAT.sub(" ", s)
    s = _fold_latin_dominant_cyrillic(s)
    # ä must become e before NFD would strip it to a (Turkological ä = Turkish e);
    # Ǿ/ǿ (U+01FE/U+01FF) is used for Arabic ʿayn in KTB/OA theses and would otherwise NFD-decompose to ø -> o!
    s = s.replace("Ǿ", "").replace("ǿ", "")
    s = s.lower().replace("ä", "e").replace("ä", "e")
    s = unicodedata.normalize("NFD", s)
    s = _MARK.sub("", s)
    s = unicodedata.normalize("NFC", s)
    for a, b in SKELETON:
        s = s.replace(a, b)
    return s


def derived_text(extra, runic):
    """Searchable derived layers (never shown as the reading; results display stored fields):
    Unicode Old Turkic for font-encoded runic (table runic_unicode), Latin-folded transcriptions,
    Chinese recovered from Wilkens' SimSun glyph IDs."""
    out = [runic] if runic else []
    if extra and "derived_cyrillic" in extra:          # DTS: Russian restored from the shifted font
        try:
            dc = json.loads(extra).get("derived_cyrillic")
            if isinstance(dc, str):
                out.append(dc)
        except ValueError:
            pass
    if extra and ("transcription_latin_folded" in extra or "chinese_derived" in extra):
        try:
            e = json.loads(extra)
        except ValueError:
            return out
        if isinstance(e.get("transcription_latin_folded"), str):
            out.append(e["transcription_latin_folded"])
        cd = e.get("chinese_derived")
        if isinstance(cd, dict):
            for k in ("text", "runs", "chars"):
                v = cd.get(k)
                if isinstance(v, str):
                    out.append(v)
                elif isinstance(v, list):
                    out.extend(x if isinstance(x, str) else str(x.get("text") or x.get("chars") or "") for x in v)
    return out


NORM_TABLE = ("CREATE VIRTUAL TABLE records_norm USING fts5(sk, content='', contentless_delete=1, "
              "tokenize='unicode61 remove_diacritics 0')")


def _index_rows(src, out, where="", args=()):
    has_runic = src.execute("SELECT 1 FROM sqlite_master WHERE name='runic_unicode'").fetchone()
    runic_sql = ", (SELECT u.unicode FROM runic_unicode u WHERE u.record_id = records.record_id)" if has_runic else ", NULL"
    cur = src.execute(f"SELECT rowid, {', '.join(FIELDS)}, script, extra{runic_sql} FROM records {where}", args)
    n = 0
    while True:
        rows = cur.fetchmany(5000)
        if not rows:
            break
        batch = []
        for r in rows:
            fields = dict(zip(FIELDS, r[1:]))
            if font_typed.is_typed(r[-3], fields["original_script"]):
                fields["original_script"] = None         # keys of a font; their signs come from runic_unicode below
            text = " ".join(x for x in fields.values() if x)
            enc = legacy_font.is_encoded(r[-2])
            if enc:
                text = legacy_font.decode(text, enc)     # legacy transcription font (oàlı = oġlı); derived use only
            sk = skeleton(" ".join(x for x in [text] + derived_text(r[-2], r[-1]) if x))
            j = joined(sk)
            dbk = debracketed(sk)
            extra_toks = " ".join(x for x in (j, dbk) if x)
            batch.append((r[0], sk + (" " + extra_toks if extra_toks else "")))
        out.executemany("INSERT INTO records_norm(rowid, sk) VALUES (?, ?)", batch)
        n += len(rows)
        if n % 100000 == 0:
            print(n, flush=True)
    return n


def build(corpus_path=None, norm_path=None, quiet=False):
    """Build the skeleton index of a corpus file from scratch, into a temporary file swapped in at the end (readers
    keep the old one until they reopen). Defaults: the base corpus and its index."""
    import sqlite3
    norm_path = Path(norm_path) if norm_path else _norm_path()
    tmp = norm_path.with_suffix(".building")
    tmp.unlink(missing_ok=True)
    out = sqlite3.connect(tmp)
    out.execute(NORM_TABLE)
    src = db.connect_ro(corpus_path, overlay=False)
    n = _index_rows(src, out)
    out.commit()
    out.close()
    tmp.replace(norm_path)
    if not quiet:
        print("indexed", n)
    return n


def refresh(source_id, corpus_path=None, norm_path=None):
    """Re-index one source's records in place, and drop index rows whose record is gone (after a re-ingest).
    Needs an index built with contentless_delete=1 (any --build since 2026-12-03)."""
    import sqlite3
    norm_path = Path(norm_path) if norm_path else _norm_path()
    out = sqlite3.connect(norm_path, timeout=300)
    ddl = out.execute("SELECT sql FROM sqlite_master WHERE name='records_norm'").fetchone()[0]
    if "contentless_delete" not in ddl:
        raise SystemExit("this skeleton index predates contentless_delete: run --build once")
    out.execute("ATTACH DATABASE ? AS c", (f"file:{Path(corpus_path) if corpus_path else db.DB_PATH}?mode=ro",))
    gone = out.execute("DELETE FROM records_norm WHERE rowid NOT IN (SELECT rowid FROM c.records)").rowcount
    mine = [r[0] for r in out.execute("SELECT rowid FROM c.records WHERE source_id = ?", (source_id,))]
    out.executemany("DELETE FROM records_norm WHERE rowid = ?", [(r,) for r in mine])
    src = db.connect_ro(corpus_path, overlay=False)
    n = _index_rows(src, out, "WHERE source_id = ?", (source_id,))
    out.commit()
    out.close()
    return {"source_id": source_id, "reindexed": n, "orphans_dropped": gone}


def term(t: str) -> str:
    star = t.endswith("*")
    sk = re.sub("[" + _APOS + "]", "", skeleton(t.rstrip("*")))
    toks = re.findall(r"\w+", sk)
    if not toks:
        return ""
    q = " ".join(f'"{x}"' for x in toks)
    if len(toks) > 1:
        q = f'"{" ".join(toks)}"'          # phrase
    return q + ("*" if star else "")


def _term_pattern(t: str) -> re.Pattern:
    """The words of a term as term() looks them up: 'yut-' finds yut, so the line shown must be looked for the same way."""
    sk = re.sub("[" + _APOS + "]", "", skeleton(t.rstrip("*")))
    body = r"[\W_]+".join(re.escape(part) for part in re.findall(r"\w+", sk))
    return re.compile(r"\b" + body + (r"\w*" if t.endswith("*") else r"\b"))


def _typed_signs(con, d: dict, script: str | None, terms) -> bool:
    """For a line typed in a runic font: put its signs in the place of the keys. False if only the keys matched."""
    keys = d["original_script"]
    if not keys or not font_typed.is_typed(script, keys):
        return True
    found = font_typed.signs(con, d["record_id"])
    d["original_script"] = found.text if found else None
    return bool(snippet(d, terms)[0]) or not snippet({"original_script": keys}, terms)[0]


def snippet(row: dict, terms, width=90, encoded=False):
    pats = [_term_pattern(t) for t in terms if re.search(r"\w", skeleton(t))]
    for f in FIELDS:
        v = row.get(f)
        if not v:
            continue
        sk = re.sub("(?<=\\w)[" + _APOS + "](?=\\w)", "", skeleton(legacy_font.decode(v, encoded) if encoded else v))
        # skeleton() is length-preserving except for a few merges (ŋ->ng); map back approximately
        for p in pats:
            m = p.search(sk)
            if m:
                ratio = len(v) / max(1, len(sk))
                a = max(0, int(m.start() * ratio) - width)
                b = min(len(v), int(m.end() * ratio) + width)
                return f, v[a:b].replace("\n", " ")
    return None, ""


_HW_SPLIT = re.compile(r"[/,;|()\[\]{}<>«»\"*:~]+")
_HW_ABBR = re.compile(r"(?:[^\W\d_]+\.)+")              # a register or grammar label: b.m., il., EOsm.
_HW_HOMOGRAPH = {"ı", "l", "i", "il", "ll", "ıı", "ii", "iii"}
_HW_VERB = re.compile(r":-|=(?=[\s/,;)]|$)")            # verb marks: Clauson 'yalga:-', Boeschoten 'säw='
_LONG_VOWEL = re.compile(r"(?<=[aeıioöuüäïë]):(?=[^\W\d_])")       # Clauson 'kö:z' is one word
_SPACED_WORD = re.compile(r"(?<!\w)[^\W\d_](?: [^\W\d_]){2,}(?!\w)")   # "t u l u m", letter-spaced in print
HEADWORD_MISS = 9


def headword_segments(headword: str) -> list[str]:
    """The words a dictionary headword stands for, without labels and homograph numbers:
    'kiraz/kirez b.m.' -> kiraz, kirez; 'fener 1' -> fener; 'EOsm. ağaçla-' -> ağaçla-."""
    h = unicodedata.normalize("NFC", headword).replace("İ", "i").lower().replace("i\u0307", "i")
    h = _HW_VERB.sub("-", h)
    h = _LONG_VOWEL.sub("", h)
    h = _SPACED_WORD.sub(lambda m: m.group(0).replace(" ", ""), h)
    out = []
    for seg in _HW_SPLIT.split(h):
        words = [w for w in seg.split() if not _HW_ABBR.fullmatch(w) and not w.isdigit()]
        while len(words) > 1 and words[-1] in _HW_HOMOGRAPH:
            words.pop()
        w = " ".join(words).strip(" .?!=†")
        if w:
            out.append(w)
    return out


def verb_stems(terms) -> list[str]:
    """The stems under which dictionaries list verbs: gelmek -> gel."""
    return [t[:-3] for t in terms if len(t) >= 5 and t.endswith(("mak", "mek")) and " " not in t]


def headword_ranker(terms, variants=()):
    """A function headword -> rank for dictionary look-ups: 0 the entry for a query term, 1 the term is a later
    spelling in the headword, 2 the same word but for diacritics, 3 the entry for a search variant,
    4 a multi-word entry that contains the term, HEADWORD_MISS anything else."""
    def clean(t):
        return unicodedata.normalize("NFC", t.strip().lstrip("=").rstrip("*")).replace("İ", "i").lower()

    exact = {clean(t) for t in terms} - {""}
    exact |= {s + "-" for s in verb_stems(exact)}
    folded = {skeleton(t) for t in exact}
    single = {t for t in folded if " " not in t and not t.endswith("-")}
    other = {skeleton(clean(v)) for v in variants if v and not v.endswith("*")} - {""}

    def rank(headword):
        if not headword:
            return HEADWORD_MISS
        best = HEADWORD_MISS
        for i, seg in enumerate(headword_segments(headword)):
            if seg in exact:
                return min(best, 0 if i == 0 else 1)
            sk = skeleton(seg)
            if sk in folded:
                best = min(best, 2)
            elif sk in other:
                best = min(best, 3)
            elif " " in sk and not single.isdisjoint(sk.split()):
                best = min(best, 4)
        return best
    return rank


_LANG_SPLIT = re.compile(r"\s*(?:&|/|,|;|\(|\)|\band\b)\s*")


@functools.lru_cache(maxsize=4096)
def language_is(label, wanted):
    """True if a record's language label names `wanted` (lower case): 'Arabic & Persian' is Arabic and Persian,
    but 'Ancient Greek' is not Greek."""
    label = (label or "").lower().replace("venetian", "venetan")     # Boerio / Wiktionary names for one language
    wanted = wanted.replace("venetian", "venetan")
    return label == wanted or wanted in _LANG_SPLIT.split(label)


def search(terms, limit=40, source=None, dated_only=False, con=None, undated=None,
           work_id=None, date_from=None, date_to=None,
           exclude_sources=None, exclude_works=None, exclude_units=None, manifest_dated_works=None,
           language=None, headword_rank=None):
    """Hits ranked by date. Undated hits sort last, so with a LIMIT they would vanish behind any common word's dated
    hits: up to `undated` of them (default limit // 4) are always added after the dated ones.
    `headword_rank` (see headword_ranker) puts the entries for the word first, before the limit is applied; each hit
    then carries `headword_rank`. `language` keeps records whose language label names it."""
    if con is None:
        out = []
        for label, c in connections():
            for d in search(terms, limit, source, dated_only, con=c, undated=undated,
                            work_id=work_id, date_from=date_from, date_to=date_to,
                            exclude_sources=exclude_sources, exclude_works=exclude_works,
                            exclude_units=exclude_units, manifest_dated_works=manifest_dated_works,
                            language=language, headword_rank=headword_rank):
                d["corpus"] = label
                out.append(d)
        key = lambda d: (d.get("headword_rank", 0), d["date_from"] is None, d["date_from"] if d["date_from"] is not None else 0, d["corpus"] != "workspace")
        dated = sorted((d for d in out if d["date_from"] is not None), key=key)[:limit]
        n_und_outer = 0 if dated_only else (limit if (undated is None and (work_id or source or language)) else (max(1, limit // 4) if undated is None else undated))
        und = [d for d in out if d["date_from"] is None][:n_und_outer]
        return dated + und
    q = " OR ".join(x for x in (term(t) for t in terms) if x)
    if not q:
        raise SystemExit("no usable search term")
    sql = (f"SELECT r.rowid, r.record_id, r.source_id, r.work_id, w.title, r.locator, r.unit_type, r.language, r.period, "
           f"r.date_text, r.date_from, r.date_to, r.date_basis, r.edition, r.raw_path, r.extra, r.script, "
           f"{', '.join('r.' + f for f in FIELDS)} FROM records r LEFT JOIN works w ON w.work_id = r.work_id")
    row_sql = sql
    sql = sql.replace("FROM records r", "FROM n.records_norm x JOIN records r ON r.rowid = x.rowid") + " WHERE x.sk MATCH ?"
    args = [q]
    if source:
        sql += " AND r.source_id = ?"
        args.append(source)
    if work_id:
        sql += " AND r.work_id = ?"
        args.append(work_id)
    if exclude_sources:
        es = sorted(exclude_sources)
        sql += f" AND r.source_id NOT IN ({','.join('?' * len(es))})"
        args.extend(es)
    if exclude_works:
        ew = sorted(exclude_works)
        sql += f" AND coalesce(r.work_id, '') NOT IN ({','.join('?' * len(ew))})"
        args.extend(ew)
    if exclude_units:
        eu = sorted(exclude_units)
        sql += f" AND coalesce(r.unit_type, '') NOT IN ({','.join('?' * len(eu))})"
        args.extend(eu)

    if language:
        con.create_function("language_is", 2, language_is, deterministic=True)
        sql += " AND language_is(r.language, ?)"
        args.append(language.lower())

    # Save unfiltered-by-date base SQL so manifest-dated works whose SQL records.date_from IS NULL
    # (e.g. arat_kb:metin1947 couplets, tdk_ekitap:durretul_mudiyye) are never silently dropped!
    base_sql, base_args = sql, list(args)
    if date_from is not None:
        sql += " AND coalesce(r.date_to, r.date_from) >= ?"
        args.append(int(date_from))
        dated_only = True
    if date_to is not None:
        sql += " AND coalesce(r.date_from, r.date_to) <= ?"
        args.append(int(date_to))
        dated_only = True
    if dated_only:
        sql += " AND r.date_from IS NOT NULL"
    # re-OCR records (Clauson ':ocr') before the older text layer of the same entry
    first = ""
    if headword_rank:
        con.create_function("headword_rank", 1, headword_rank, deterministic=True)
        first = "headword_rank(r.headword), "
    order = f" ORDER BY {first}r.date_from, r.source_id, r.record_id NOT LIKE '%:ocr', r.rowid LIMIT ?"
    n_und = 0 if dated_only else (limit if (undated is None and (work_id or source or language)) else (max(1, limit // 4) if undated is None else undated))
    branches = [f"SELECT * FROM ({sql} AND r.date_from IS NOT NULL{order})"]
    full_args = args + [limit]
    mw_limit = max(8, min(limit, 25))
    if manifest_dated_works:
        mw = sorted(manifest_dated_works)
        mw_ph = ",".join("?" * len(mw))
        branches.append(
            f"SELECT * FROM ({base_sql} AND r.date_from IS NULL AND r.work_id IN ({mw_ph}) ORDER BY r.work_id, r.rowid LIMIT ?)"
        )
        full_args += base_args + mw + [mw_limit]
    if n_und > 0:
        branches.append(f"SELECT * FROM ({sql} AND r.date_from IS NULL{order})")
        full_args += args + [n_und]
    sql = " UNION ALL ".join(branches)
    args = full_args
    cols = ["rowid", "record_id", "source_id", "work_id", "title", "locator", "unit_type", "language", "period",
            "date_text", "date_from", "date_to", "date_basis", "edition", "raw_path", "extra", "script"] + FIELDS
    out = []
    from kamcorpus.research import blind
    if date_order.attached(con):       # the same rows in the same order, without reading every match to sort them
        ids = date_order.first_rows(
            con, q, limit=limit, undated=n_und, source=source, work_id=work_id, date_from=date_from, date_to=date_to,
            exclude_sources=exclude_sources, exclude_works=exclude_works, exclude_units=exclude_units,
            manifest_dated_works=manifest_dated_works, manifest_limit=mw_limit, language=language, language_is=language_is,
            headword_rank=headword_rank)
        found = {r[0]: r for r in con.execute(
            f"{row_sql} WHERE r.rowid IN ({','.join('?' * len(set(ids)))})", list(set(ids)))}
        rows = [found[i] for i in ids]
    else:
        rows = con.execute(sql, args)
    for r in rows:
        d = dict(zip(cols, r))
        if blind.hidden(d["source_id"], d["work_id"], d["unit_type"]):
            continue
        if blind.active():
            d["etymology"] = None
        if not _typed_signs(con, d, d.pop("script"), terms):
            continue
        enc = legacy_font.is_encoded(d.pop("extra"))
        d["hit_field"], d["context"] = snippet(d, terms, encoded=enc)
        if headword_rank:
            d["headword_rank"] = headword_rank(d["headword"])
        if enc:
            d["font_encoded"] = enc                  # context shown as stored; matched via the decoded reading
        for f in FIELDS:
            d.pop(f)
        out.append(d)
    return out


def undated(terms, con, source=None, work_id=None, exclude_sources=None, exclude_works=None, exclude_units=None,
            dated_elsewhere=None, keep=None, limit=5):
    """(number of matching records without a date, the first `limit` of them). `dated_elsewhere`: works whose manifest
    dates them although their records have no date. `keep`: a test each record must pass to be counted; it may look at
    the record's id, source, work, unit type, language, script and whether it has a headword."""
    from kamcorpus.research import blind
    q = " OR ".join(x for x in (term(t) for t in terms) if x)
    if not q:
        return 0, []
    where, args = "x.sk MATCH ? AND r.date_from IS NULL", [q]
    for col, val in (("source_id", source), ("work_id", work_id)):
        if val:
            where += f" AND r.{col} = ?"
            args.append(val)
    for col, vals in (("source_id", exclude_sources), ("work_id", set(exclude_works or ()) | set(dated_elsewhere or ())),
                      ("unit_type", exclude_units)):
        if vals:
            where += f" AND coalesce(r.{col}, '') NOT IN ({','.join('?' * len(vals))})"
            args += sorted(vals)
    cols = ["record_id", "source_id", "work_id", "title", "locator", "unit_type", "language", "period", "script", "extra"] + FIELDS
    n, out = 0, []
    row_sql = (f"SELECT r.record_id, r.source_id, r.work_id, w.title, r.locator, r.unit_type, r.language, r.period, r.script, r.extra, "
               f"{', '.join('r.' + f for f in FIELDS)} FROM records r LEFT JOIN works w ON w.work_id = r.work_id")
    total = None
    if date_order.attached(con) and not blind.active():
        from kamcorpus import manifest
        total, first = date_order.undated(
            con, q, keep=keep or (lambda d: True), by_record=lambda w, s: w is None or manifest.manifest_for(w, s) is not None, limit=limit,
            source=source, work_id=work_id, exclude_sources=exclude_sources,
            exclude_works=set(exclude_works or ()) | set(dated_elsewhere or ()), exclude_units=exclude_units)
        rows = con.execute(f"{row_sql} WHERE r.rowid IN ({','.join('?' * len(first))}) ORDER BY r.rowid", first)
    else:
        rows = con.execute(row_sql.replace("FROM records r", "FROM n.records_norm x JOIN records r ON r.rowid = x.rowid")
                           + f" WHERE {where}", args)
    for r in rows:
        d = dict(zip(cols, r))
        if blind.hidden(d["source_id"], d["work_id"], d["unit_type"]) or (keep and not keep(d)):
            continue
        if not _typed_signs(con, d, d["script"], terms):
            continue
        n += 1
        if len(out) < limit:
            enc = legacy_font.is_encoded(d.pop("extra"))
            d["hit_field"], d["context"] = snippet(d, terms, encoded=enc)
            if enc:
                d["font_encoded"] = enc
            for f in FIELDS:
                d.pop(f)
            out.append(d)
    return n if total is None else total, out


def counts(terms, con=None, language=None):
    """Hits per source and period (to see the spread before reading records). Without `con`: base and workspace
    together (a source present in both is counted in each)."""
    if con is None:
        return [r for _, c in connections() for r in counts(terms, con=c, language=language)]
    from kamcorpus.research import blind
    q = " OR ".join(x for x in (term(t) for t in terms) if x)
    if date_order.attached(con) and not blind.active():
        return date_order.counts(con, q, language=language, language_is=language_is)
    where, args = "x.sk MATCH ?", [q]
    if language:
        con.create_function("language_is", 2, language_is, deterministic=True)
        where += " AND language_is(r.language, ?)"
        args.append(language.lower())
    if blind.active():          # blind mode: the authority sources must not show up even as counts
        hs, hw, hu = sorted(blind.HIDDEN_SOURCES), sorted(blind.HIDDEN_WORKS), sorted(blind.HIDDEN_UNITS)
        where += (f" AND r.source_id NOT IN ({','.join('?' * len(hs))}) AND coalesce(r.work_id,'') NOT IN "
                  f"({','.join('?' * len(hw))}) AND coalesce(r.unit_type,'') NOT IN ({','.join('?' * len(hu))})")
        args += hs + hw + hu
    return con.execute("SELECT r.source_id, coalesce(r.period,''), count(*), min(r.date_from) FROM n.records_norm x "
                       f"JOIN records r ON r.rowid=x.rowid WHERE {where} GROUP BY 1,2 "
                       "ORDER BY min(r.date_from) IS NULL, min(r.date_from), 1, 2", args).fetchall()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("terms", nargs="*")
    ap.add_argument("--build", action="store_true")
    ap.add_argument("--refresh", metavar="SOURCE_ID", help="re-index one source after re-ingesting it")
    ap.add_argument("--limit", type=int, default=40)
    ap.add_argument("--source")
    ap.add_argument("--dated", action="store_true")
    ap.add_argument("--counts", action="store_true")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    if a.build:
        build()
        sys.exit()
    if a.refresh:
        print(json.dumps(refresh(a.refresh), ensure_ascii=False))
        sys.exit()
    if a.counts:
        rows = counts(a.terms)
        if a.json:
            print(json.dumps([dict(zip(["source_id", "period", "hits", "earliest"], r)) for r in rows], ensure_ascii=False))
        else:
            for row in rows:
                print(*row, sep=" | ")
        sys.exit()
    res = search(a.terms, a.limit, a.source, a.dated)
    if a.json:
        print(json.dumps(res, ensure_ascii=False, indent=1))
    else:
        for d in res:
            print(f"[{d['record_id']}] {d['date_from'] or '-'} {d['date_basis'] or ''} | {d['date_text'] or ''} | {d['title'] or d['work_id']} | {d['locator']}")
            print(f"     {d['hit_field']}: {d['context']}")
