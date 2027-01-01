"""Pattern search over every text at once, earliest matches first (see pattern_index for how candidates are found).

Words of a modern editor or translator that stand in an old text's record are not old evidence. Unless they are asked
for, they are counted and named in `set_aside` instead of taking the places of the old lines.
"""
from __future__ import annotations

import collections
import functools
import heapq
import itertools
import json
import re
import threading
import time
import unicodedata
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Iterator

from kamcorpus import font_typed
from kamcorpus import legacy_font
from kamcorpus import manifest as kmf
from kamcorpus.phase2 import timeline as ktimeline
from kamplatform import blocked_sources
from kamplatform import pattern_index

FIELDS = ("transliteration", "transcription", "headword", "original_script", "gloss", "body")
SECONDS = 9.0           # one search; what is left over is reported, with the place to go on from
COUNT_SECONDS = 1.5     # once the page is full, go on this long to be able to say how many there are
EXAMPLES = 5
THREADS = 4
_pool = ThreadPoolExecutor(THREADS, thread_name_prefix="matching")
MODERN_ROLES = {"translation": "translation", "editor_prose": "editor's prose", "apparatus": "editor's apparatus",
                "front_matter": "front matter", "index": "index"}


def _as_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        value = value.split(",") if "," in value else [value]
    return [str(v).strip() for v in value if v and str(v).strip()]


@functools.lru_cache(maxsize=4096)
def _work_voice(work_id: str | None, unit_type: str | None) -> str | None:
    if work_id in ktimeline.TRANSLATION_WORKS or unit_type == "translation_block":
        return "translation"
    return "study" if unit_type == "study_page" else None


def modern_voice(record_id: str, work_id: str | None, source_id: str | None, unit_type: str | None) -> str | None:
    """Whose modern words these are ("translation", "editor's prose", …), or None for the text itself."""
    lay = kmf.layers_for(record_id, work_id, source_id)
    if lay:
        return MODERN_ROLES.get(lay.role)
    return _work_voice(work_id, unit_type)


# What stands on the imprint page of a modern edition. One of these can be a footer under old text; two kinds together are not.
_IMPRINT = [re.compile(x, re.I) for x in (
    r"\b(?:tele(?:fon|faks)|tel|faks|fax)\b\s*[.:)]*\s*[(+]?\d", r"\bwww\.|https?://", r"\be-?\s?(?:posta|mail)\b|\w@\w", r"\bISBN\b",
    r"\b(?:Mahallesi|Mah\.|Caddesi|Cad\.|Sokak|Sok\.|Bulvarı)[^\n]{0,40}\bNo\b", r"\bGenel Müdürlüğü\b", r"\bYayınevi\b|\bYayın(?:lar[ıi])? No\b",
    r"\b(?:Matbaa Sertifika|Sertifika No|Baskı ve Cilt|Kapak Tasarım)")]
IMPRINT_BEFORE = 1900       # a newspaper of 1930 has telephone numbers of its own
_CITED = re.compile(r"\W{1,3}(?:18[5-9]\d|19\d\d|20[0-2]\d)\)?\s*,\s*(?:ss?|sh|[cC])\.\s*\d")      # the match is the place in "Ankara 2006, s. 477"
_EDITOR_GLOSS = re.compile(r"\[\s*=[^\]]*(?:\]|$)")


def modern_words(hit: dict[str, Any], terms: list[str], body: Any = None) -> str | None:
    """Like modern_voice, for one match inside a record that holds old and modern words side by side: the Turkish half of
    a page of Kâşgarî, an editor's [= meaning], the imprint of the edition. `body()` gives the record's whole text."""
    context = str(hit.get("context") or "")
    if (hit.get("date_from") or 9999) < IMPRINT_BEFORE and sum(bool(r.search(context)) for r in _IMPRINT) >= 2:
        return "front matter"
    stems = [t for t in (str(x).lstrip("=").rstrip("*").lower() for x in terms) if t]
    if not stems:
        return None
    word = re.compile(r"(?<!\w)(?:" + "|".join(map(re.escape, stems)) + r")\w*", re.I)
    if hit.get("work_id") == ktimeline.KABALCI_WORK and body is not None:
        text = ktimeline.dehyphen(body() or "")
        found = sorted({m.group(0) for m in word.finditer(text)})
        if found and ktimeline._all_kabalci_translation(hit.get("record_id") or "", {"body": text}, ["body"], found):
            return "translation"
        return None
    at = [m.span() for m in word.finditer(context)]
    if at and "[" in context:
        glosses = [m.span() for m in _EDITOR_GLOSS.finditer(context)]
        if all(any(a <= i < b for a, b in glosses) for i, _ in at):
            return "translation"
    if at and (hit.get("date_from") or 9999) < 1850 and all(_CITED.match(context, end) for _, end in at):
        return "editor's prose"
    return None


def _IN_WORD(ch: str) -> bool:
    return ch.isalnum() or ch in "'’ʾʿ-:" or unicodedata.combining(ch) > 0


def forms(find: Any, pattern: str, *, limit: int = 60, **scope: Any) -> dict[str, Any]:
    """Every word a pattern finds, as spelled, with how many records have it, from when to when, and one record each.

    One record counts once, by its first match."""
    got = search(find, pattern, limit=100_000, whole_words=True, **scope)
    rows: dict[str, dict[str, Any]] = {}
    for h in got.pop("hits"):
        word = (h.get("word") or h["matched"]).lower()
        r = rows.setdefault(word, {"form": word, "records": 0, "from": None, "to": None, "works": set(), "example": h["record_id"]})
        r["records"] += 1
        r["works"].add(h["work_id"])
        if h["date_from"] is not None:
            r["from"] = h["date_from"] if r["from"] is None else min(r["from"], h["date_from"])
            last = h["date_to"] or h["date_from"]
            r["to"] = last if r["to"] is None else max(r["to"], last)
    order = sorted(rows.values(), key=lambda r: (-r["records"], r["form"]))
    shown = sorted(order[:limit], key=lambda r: (r["from"] is None, r["from"] or 0, -r["records"]))
    for r in shown:
        r["works"] = len(r["works"])
    keep = ("pattern", "searched", "tried", "total_matched", "total_is_minimum", "set_aside", "undated_matches")
    out = {"mode": "forms", **{k: got[k] for k in keep if k in got}, "distinct_forms": len(rows), "forms": shown}
    if got.get("search_incomplete") or got.get("total_is_minimum"):
        out["incomplete_reason"] = got.get("incomplete_reason") or "not every record was read in the time allowed; narrow the dates or works for full counts"
    return out


def _read(con: Any, columns: str, batch: list[tuple]) -> Iterator[tuple[dict[str, Any], tuple]]:
    rows = {r["_row"]: dict(r) for r in con.execute(
        f"SELECT rowid AS _row, {columns} FROM records WHERE rowid IN (SELECT value FROM json_each(?))",
        (json.dumps([b[0] for b in batch]),))}
    for b in batch:
        if b[0] in rows:
            yield rows[b[0]], b


def search(find: Any, pattern: str, *, works: Any = None, sources: Any = None, exclude: Any = None, limit: int = 25,
           offset: int = 0, dated_only: bool = False, date_from: int | None = None, date_to: int | None = None,
           tier: Any = None, translations: bool = False, whole_words: bool = False) -> dict[str, Any]:
    """`find(text, source_id)` tries the real pattern; `whole_words` adds the word it stands in to each hit. ValueError if the pattern cannot be looked up in the index."""
    from kamplatform import corpus_bridge as bridge, overlay

    works, sources, exclude = _as_list(works), _as_list(sources), set(_as_list(exclude))
    tiers = bridge.wanted_tiers(tier)
    query = pattern_index.required(pattern)
    if query is None and not works and not sources:
        raise ValueError(
            "this pattern has no three letters in a row that every match must contain, so it cannot be looked up in all "
            "texts at once; lengthen it, or name a source_id or work_id (one, or a list)")
    wide = not works and not sources
    by_date = dated_only or date_from is not None or date_to is not None
    t0 = time.monotonic()
    found: list[dict[str, Any]] = []
    aside: Counter[str] = Counter()
    aside_ids: list[str] = []
    undated: list[dict[str, Any]] = []
    undated_more = False
    stopped = False
    tried = 0
    spent = tried_all = False
    over = threading.Event()
    find.exact.allowance *= THREADS                     # the threads' time added up; the clock below ends the search
    cons = {"base": bridge._ro_con(), "overlay": overlay.connect(create=False)}
    columns = {}
    for label, con in cons.items():
        if con is not None:
            have = {r[1] for r in con.execute("PRAGMA table_info(records)")}
            want = ("record_id", "source_id", "work_id", "unit_type", "locator", "date_text", "date_from", "date_to",
                    "language", "script", "period", "date_basis", "extra", "raw_path", "raw_locator", *FIELDS)
            columns[label] = ", ".join(c if c in have else f"NULL AS {c}" for c in want)

    def allowed(label: str, db: Path) -> tuple[set[int], set[int]]:
        """(records to try, those whose date is known only to their manifest)"""
        some, by_manifest = set(), set()
        dated_works = bridge._manifest_dated_primary_works()
        for i, k in enumerate(pattern_index.kinds(db)):
            if works and k["work_id"] not in works or sources and k["source_id"] not in sources:
                continue
            if exclude & {k["source_id"], k["work_id"]}:
                continue
            if tiers and _tier(label, k) not in tiers:
                continue
            some.add(i)
            if label == "base" and k["work_id"] in dated_works:
                by_manifest.add(i)
        return some, by_manifest

    def check(label: str, batch: list[tuple]) -> list[dict[str, Any]]:
        """The hits among these candidates, in order. Runs in several threads: reading and matching both let others work."""
        out = []
        con = bridge._ro_con() if label == "base" else overlay.connect(create=False)
        try:
            for row, _ in _read(con, columns[label], batch):
                enc = legacy_font.is_encoded(row["extra"]) if label == "base" else None
                for field in FIELDS:
                    text = row[field]
                    if not text:
                        continue
                    if field == "original_script" and font_typed.is_typed(row["script"], text):
                        signs = font_typed.signs(con, row["record_id"], text)
                        if not signs:
                            continue
                        text = signs.text
                    text = bridge.decode_display_text(row, text) if enc else text
                    hit = find(text, row["source_id"])
                    if hit:
                        out.append(_hit(row, field, text, hit, label))
                        break
                if over.is_set():
                    break
        finally:
            con.close()
        return out

    def matches(label: str, db: Path, kinds: set[int] | None, **dates: Any) -> Iterator[dict[str, Any]]:
        nonlocal tried
        stream = pattern_index.candidates(db, query, kinds, **dates)
        size, ahead = 24, collections.deque()
        while True:
            while len(ahead) < THREADS and (batch := list(itertools.islice(stream, size))):
                size = min(200, size * 2)
                ahead.append((len(batch), _pool.submit(check, label, batch)))
            if not ahead:
                return
            n, job = ahead.popleft()
            hits = job.result()
            tried += n
            yield from hits
            yield {}                                    # a sign of life, so that the clock is looked at

    def _hit(row: dict[str, Any], field: str, text: str, hit: tuple, label: str) -> dict[str, Any]:
        matched, start, end, how = hit
        snip = text[max(0, start - 65): end + 95].replace("\n", " ").strip()
        out = {"record_id": row["record_id"], "source_id": row["source_id"], "work_id": row["work_id"],
               "locator": row["locator"], "unit_type": row["unit_type"], "field": field, "matched": matched,
               "context": snip, "snippet": snip, "date_from": row["date_from"], "date_to": row["date_to"],
               "has_public_scan_crop": label == "base" and bridge.can_serve_scan_crop(row)[0], "in_overlay": label == "overlay"}
        if row["date_text"] and "?" in str(row["date_text"]):
            out.update(date_text=blocked_sources.drop_remarks(str(row["date_text"]))[:120], date_uncertain=True)
        if how != "raw":
            out["matched_via"] = how
        if whole_words:
            a, b = start, max(end, start + 1)
            while a > 0 and _IN_WORD(text[a - 1]):
                a -= 1
            while b < len(text) and _IN_WORD(text[b]):
                b += 1
            out["word"] = text[a:b].strip(" -'’:")
        return out

    def in_date_order() -> Iterator[dict[str, Any]]:
        streams = []
        for label, db in pattern_index.databases():
            if cons.get(label) is None:
                continue
            some, by_manifest = allowed(label, db)
            streams.append(matches(label, db, some, date_from=date_from, date_to=date_to, dated=True))
            if by_manifest:
                streams.append(iter(_from_manifest(matches(label, db, by_manifest, dated=False))))
        yield from heapq.merge(*map(_timed, streams), key=lambda h: h["_year"])

    def _timed(stream: Iterator[dict[str, Any]]) -> Iterator[dict[str, Any]]:
        year = -999999                                  # signs of life carry the date reached so far
        for h in stream:
            if h:
                year = max(year, int(h["date_from"])) if h["date_from"] is not None else year
            h["_year"] = year
            yield h

    def _from_manifest(stream: Iterator[dict[str, Any]]) -> list[dict[str, Any]]:
        out = []
        for h in stream:
            if not h or time.monotonic() - t0 > SECONDS:
                continue
            lay = kmf.layers_for(h["record_id"], h["work_id"], h["source_id"])
            when = lay.timeline_fields() if lay else {}
            lo, hi = when.get("date_from"), when.get("date_to") or when.get("date_from")
            if lo is None or date_from is not None and hi < date_from or date_to is not None and lo > date_to:
                continue
            h.update(date_from=lo, date_to=hi, date_basis=when.get("date_basis"))
            out.append(h)
        return sorted(out, key=lambda h: h["date_from"])

    def take(h: dict[str, Any], into: list[dict[str, Any]]) -> None:
        voice = modern_voice(h["record_id"], h["work_id"], h["source_id"], h["unit_type"])
        if voice and wide and not translations:
            aside[voice] += 1
            if len(aside_ids) < EXAMPLES:
                aside_ids.append(h["record_id"])
            return
        if voice:
            h["words_of"] = voice
        into.append(h)

    def out_of_time(full: bool) -> bool:
        return time.monotonic() - t0 > (COUNT_SECONDS if full else SECONDS)

    need = offset + limit
    try:
        for h in in_date_order():
            h.pop("_year", None)
            if h:
                take(h, found)
            if out_of_time(len(found) > need):
                stopped = True
                break
        for label, db in pattern_index.databases():
            if stopped or cons.get(label) is None:
                continue
            some, by_manifest = allowed(label, db)
            if by_date and wide:                    # only undated lines of old texts could be older
                some = {i for i in some if _can_be_old(pattern_index.kinds(db)[i], label, date_to)}
            for h in matches(label, db, some - by_manifest, dated=False):
                if h:
                    take(h, undated if by_date else found)
                if out_of_time(len(undated) >= EXAMPLES if by_date else len(found) > need):
                    stopped = undated_more = True
                    break
        tried_all = not stopped
    except bridge.RegexBudgetSpent:
        spent = True
    finally:
        over.set()                                      # what was read ahead is not needed any more
        for con in cons.values():
            if con is not None:
                con.close()
    page = found[offset: offset + limit]
    more = len(found) > offset + len(page) or (len(page) == limit and not tried_all)
    out: dict[str, Any] = {
        "mode": "regex", "pattern": pattern, "searched": "all texts" if not works and not sources else ", ".join(works or sources),
        "tried": tried, "total_matched": len(found), "offset": offset, "count": len(page), "has_more": more,
        "next_offset": offset + len(page) if more else None,
        "truncated": more or spent or find.exact.skipped > 0 or not tried_all, "scan_limit_hit": False, "hits": page,
    }
    if not tried_all or spent:
        out["total_is_minimum"] = True
        if len(page) < limit:
            last = next((h["date_from"] for h in reversed(found) if h["date_from"] is not None), None)
            out["search_incomplete"] = True
            out["incomplete_reason"] = (
                f"stopped after {time.monotonic() - t0:.0f} s and {tried} candidate records"
                + (f"; everything dated up to {last} was read" if last is not None else "")
                + ". A page that ends here does not show that nothing follows: narrow the dates or the works, or make the pattern more specific.")
    if aside:
        out["set_aside"] = {
            "count": sum(aside.values()), "whose": dict(aside), "examples": aside_ids,
            "note": "Matches in the words of modern translators and editors, not in the old text. "
                    "Pass include_translations=true to see them."}
    if by_date and undated:
        out["undated_matches"] = bridge._undated_note(len(undated), undated[:EXAMPLES])
        if undated_more:
            out["undated_matches"]["count_is_minimum"] = True
    return out


@functools.lru_cache(maxsize=65536)
def _tier_of(label: str, source: str, work: str | None, unit: str | None, language: str | None, period: str | None) -> str:
    from kamcorpus.research import ledger
    from kamplatform import overlay

    if label == "overlay":
        return overlay.classify_overlay_record(source, work, unit, language=language, period=period, date_from=None)[0]
    return ledger.tier_of({"source_id": source, "work_id": work, "unit_type": unit, "language": language, "period": period,
                           "headword": "x" if unit and unit.startswith(("dict", "lex")) else None})[0]


def _tier(label: str, k: dict[str, Any]) -> str:
    return _tier_of(label, k["source_id"], k["work_id"], k["unit_type"], k["language"], k["period"])


def _can_be_old(k: dict[str, Any], label: str, date_to: int | None) -> bool:
    from kamplatform import corpus_bridge as bridge

    if k["unit_type"] in bridge._NOT_OLD_TEXT_UNITS or _tier(label, k) != "primary":
        return False
    if date_to is None:
        return True
    bucket = ktimeline.bucket(k["source_id"], k["work_id"], k["language"], k["unit_type"], k["script"]) if label == "base" else k["period"]
    return bridge.PERIOD_BEGINS.get(bucket, 0) <= int(date_to)
