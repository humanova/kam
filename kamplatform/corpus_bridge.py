"""Thread-safe read-only bridge to kamcorpus (corpus.sqlite, search_norm.sqlite, manifests, ledger)."""
from __future__ import annotations

import functools
import hashlib
import json
import os
import re
import sqlite3
import threading
import time
import unicodedata
from pathlib import Path
from typing import Any

import regex

from kamcorpus import date_basis as kdb_basis
from kamcorpus import db as kdb
from kamcorpus import font_typed
from kamcorpus import legacy_font
from kamcorpus import manifest as kmf
from kamcorpus import time_limit
from kamcorpus.phase2 import date_order
from kamcorpus.phase2 import dict_index as kdict_index
from kamcorpus.phase2 import old_form_finder, old_forms
from kamcorpus.phase2 import ottoman_arabic as kottoman
from kamcorpus.phase2 import ottoman_spelling
from kamcorpus.phase2 import search as ksearch
from kamcorpus.phase2 import timeline as ktimeline
from kamcorpus.research import ledger as kledger
from kamplatform import blocked_sources
from kamplatform import config
from kamplatform import db as pdb
from kamplatform import overlay
from kamplatform import pattern_index, pattern_search
from kamplatform import rights

# Rights gating per corpus/curation/RIGHTS.md:
# Turkish authors/unis/TDK cleared (2026-12-03) + public-domain scans allowed;
# foreign institutional scans (BBAW/DTA, Gallica, Princeton, OUP, Harvard) blocked from public serving.
CLEARED_CROP_SOURCES = {
    "ktb_ekitap", "oa_theses", "tdk_ekitap", "nis_cited", "ia_cleared",
    "yeni_tarama", "tarama_ekler", "dlt_atalay", "dlt_tdk_dizin", "arat_kb",
    "ktb_kutadgu", "ktb_prose", "pd_turkic", "radloff_versuch", "archiveorg",
    "ducange_graec", "boerio", "kowalewski", "armenian_dicts",
    "reocr_ia", "open_press", "open_chronicles",
}
BLOCKED_CROP_SOURCES = {
    "bbaw_dta", "gallica", "clauson_edpt", "dlt_dankoff_kelly", "boeschoten_emt",
    "doerfer_tmen", "bailey_khotan", "mackenzie_pahlavi", "gharib_sogdian",
    "kahane_tietze", "gronbech_cc", "turfan_tt",
}
_FOREIGN_PATH_HINTS = ("gallica", "bbaw", "princeton", "harvard", "clauson", "dankoff")


def _ro_con() -> sqlite3.Connection:
    return kdb.connect_ro(row_factory=sqlite3.Row)


def _search_con() -> sqlite3.Connection:
    con = kdb.connect_ro(overlay=False)
    con.execute("ATTACH DATABASE ? AS n", (f"file:{ksearch._norm_path()}?mode=ro",))
    date_order.attach(con)
    return time_limit.watch(con)


@functools.lru_cache(maxsize=1)
def _base_corpus_stats() -> dict[str, int]:
    """Cached summary of the base read-only corpus (fast after first call)."""
    con = _ro_con()
    try:
        sources = con.execute("SELECT count(*) FROM sources").fetchone()[0]
        works = con.execute("SELECT count(*) FROM works").fetchone()[0]
        records = con.execute("SELECT count(*) FROM records").fetchone()[0]
        return {"sources": sources, "works": works, "records": records}
    finally:
        con.close()


def corpus_stats() -> dict[str, Any]:
    """Combined summary of immutable base corpus + live Community Overlay."""
    base = _base_corpus_stats()
    ov = overlay.overlay_stats()
    manifests = len(kmf.registry()["all"])
    return {
        "sources": base["sources"] + ov["sources"],
        "works": base["works"] + ov["works"],
        "records": base["records"] + ov["records"],
        "base_sources": base["sources"],
        "base_works": base["works"],
        "base_records": base["records"],
        "overlay_sources": ov["sources"],
        "overlay_works": ov["works"],
        "overlay_records": ov["records"],
        "overlay_cldf_forms": ov["cldf_forms"],
        "overlay_cldf_languages": ov["cldf_languages"],
        "manifests": manifests,
    }


def decode_display_text(row: dict[str, Any], text: str | None) -> str:
    if not text:
        return ""
    enc = legacy_font.is_encoded(row.get("extra"))
    if enc:
        try:
            return legacy_font.decode(text, enc)
        except Exception:
            return text
    return text


def _typed_context(con: sqlite3.Connection, ctx: list[dict[str, Any]]) -> None:
    """Neighbouring lines that would show the bare keys of a runic font get their signs, or no text."""
    ids = [c["record_id"] for c in ctx]
    for r in con.execute(f"""SELECT record_id, script, original_script FROM records WHERE record_id IN ({','.join('?' * len(ids))})
                             AND coalesce(transliteration, transcription) IS NULL AND original_script IS NOT NULL""", ids):
        if font_typed.is_typed(r["script"], r["original_script"]):
            found = font_typed.signs(con, r["record_id"], r["original_script"])
            next(c for c in ctx if c["record_id"] == r["record_id"])["t"] = found.text.replace("\n", " / ") if found else ""


def get_settled_facts_for(
    pcon: sqlite3.Connection | None,
    *,
    work_ids: list[str] | None = None,
    source_ids: list[str] | None = None,
    lemmas: list[str] | None = None,
    record_ids: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Fetch active settled facts matching any of the supplied scopes."""
    if pcon is None:
        return []
    clauses: list[str] = []
    args: list[Any] = []
    for scope_type, values in (
        ("work", work_ids or []),
        ("source", source_ids or []),
        ("lemma", lemmas or []),
        ("record", record_ids or []),
    ):
        clean = sorted({v for v in values if v})
        if clean:
            ph = ",".join("?" for _ in clean)
            clauses.append(f"(scope_type = ? AND lower(scope_key) IN ({ph}))")
            args.append(scope_type)
            args.extend(v.lower() for v in clean)
    if not clauses:
        return []
    sql = (
        "SELECT fact_id, scope_type, scope_key, category, title, summary, evidence_json, status, created_at "
        f"FROM settled_facts WHERE status = 'active' AND ({' OR '.join(clauses)}) "
        "ORDER BY scope_type, fact_id"
    )
    out = []
    for r in pcon.execute(sql, args):
        d = dict(r)
        d["evidence_record_ids"] = pdb.jload(d.pop("evidence_json"), [])
        out.append(d)
    return out


@functools.lru_cache(maxsize=1)
def _base_source_ids() -> set[str]:
    con = _ro_con()
    try:
        return {r[0] for r in con.execute("SELECT source_id FROM sources")}
    finally:
        con.close()


def _known_source_ids() -> set[str]:
    sids = set(_base_source_ids())
    ocon = overlay.connect(create=False)
    if ocon is not None:
        try:
            sids.update(r[0] for r in ocon.execute("SELECT source_id FROM sources"))
        finally:
            ocon.close()
    return sids


def check_scope(source_id: Any = None, work_id: Any = None, exclude: Any = None) -> None:
    """ValueError for a source or work Kam does not have: without it a typing error reads like "not found in this book"."""
    import difflib

    def wrong(given: Any, known: set[str], what: str) -> None:
        for one in pattern_search._as_list(given):
            if one not in known:
                tail = one.rsplit(":", 1)[-1].lower()
                near = difflib.get_close_matches(one, known, n=4, cutoff=0.6) or [k for k in sorted(known) if tail and tail in k.lower()][:4]
                raise ValueError(f"there is no {what} '{one}'." + (f" Did you mean: {', '.join(near)}?" if near else
                                 f" kam_browse(what='{what}s', query=…) lists them."))

    if source_id:
        wrong(source_id, _known_source_ids(), "source")
    if work_id:
        wrong(work_id, _known_work_ids(), "work")
    if exclude:
        wrong(exclude, _known_source_ids() | _known_work_ids(), "source")


@functools.lru_cache(maxsize=1)
def _base_work_ids() -> frozenset[str]:
    con = _ro_con()
    try:
        return frozenset(r[0] for r in con.execute("SELECT work_id FROM works"))
    finally:
        con.close()


def _known_work_ids() -> set[str]:
    return set(_base_work_ids()) | set(overlay.work_record_counts())


def _add_entry_text(hits: list[dict[str, Any]]) -> None:
    """A dictionary hit on the headword shows only the headword; add the beginning of the entry, so that it can be judged
    without fetching the record."""
    bare = [h for h in hits if h.get("tier") == "lexicon" and len(h.get("context") or "") < 80 and h.get("record_id")]
    for in_overlay in (False, True):
        ids = [h["record_id"] for h in bare if bool(h.get("in_overlay")) == in_overlay]
        con = (overlay.connect(create=False) if in_overlay else _ro_con()) if ids else None
        if con is None:
            continue
        try:
            text = {r[0]: r for r in con.execute(
                f"SELECT record_id, gloss, body{', NULL' if in_overlay else ', extra'} FROM records WHERE record_id IN ({','.join('?' * len(ids))})", ids)}
        finally:
            con.close()
        for h in bare:
            r = text.get(h["record_id"])
            entry = max((decode_display_text({"extra": r[3]}, x) for x in (r[1], r[2]) if x), key=len, default="") if r else ""
            if len(entry) > len(h.get("context") or ""):
                h["entry_text"] = entry[:420]


def _base_work_counts() -> dict[str, int]:
    """Cached record counts per work_id for base works that appear in low-OCR manifests."""
    wids = sorted({w for info in kmf.low_ocr_manifests() for w in info.get("base_work_ids") or []})
    if not wids:
        return {}
    con = _ro_con()
    try:
        ph = ",".join("?" for _ in wids)
        return {
            r[0]: int(r[1])
            for r in con.execute(f"SELECT work_id, count(*) FROM records WHERE work_id IN ({ph}) GROUP BY work_id", wids)
        }
    finally:
        con.close()


@functools.lru_cache(maxsize=1)
def _cached_base_work_counts() -> dict[str, int]:
    return _base_work_counts()


def _live_overlay_work_counts() -> dict[str, int]:
    """Live per-work record counts from overlay.sqlite (cached until the file changes)."""
    return overlay.work_record_counts()


def _detect_query_scripts(terms: list[str] | None) -> set[str]:
    joined = " ".join(str(t or "") for t in (terms or []))
    out: set[str] = set()
    if re.search(r"[\u0600-\u06ff]", joined):
        out.add("Arabic")
    if re.search(r"[\u0370-\u03ff\u1f00-\u1fff]", joined):
        out.add("Greek")
    if re.search(r"[\u0400-\u04ff]", joined):
        out.add("Cyrillic")
    return out


def _format_ocr_warning(
    info: dict[str, Any],
    *,
    ov_counts: dict[str, int],
    base_counts: dict[str, int],
    focus_work_id: str | None = None,
) -> dict[str, Any]:
    base_wids = list(info.get("base_work_ids") or [])
    if focus_work_id and focus_work_id in base_wids:
        shown_wids = [focus_work_id] + [w for w in base_wids if w != focus_work_id][:3]
    else:
        shown_wids = base_wids[:4]
    primary_base = shown_wids[0] if shown_wids else ""
    primary_base_n = base_counts.get(primary_base, 0)
    total_base_n = sum(base_counts.get(w, 0) for w in base_wids)

    companions: list[dict[str, Any]] = []
    ready_comps: list[str] = []
    partial_comps: list[str] = []
    for cw in info.get("companion_work_ids") or []:
        if cw.startswith(("reocr_ia:", "open_chronicles:", "open_press:")):
            n_rec = ov_counts.get(cw, 0)
            if n_rec <= 0:
                c_stat = "queued"
            else:
                # Compare against expected base volume size if single-volume or per-job ratio
                ref_n = primary_base_n if len(info.get("companion_work_ids") or []) == 1 else (
                    total_base_n // max(1, len(info.get("companion_work_ids") or []))
                )
                if ref_n >= 50 and n_rec < int(ref_n * 0.85):
                    c_stat = "partial"
                    partial_comps.append(f"{cw} ({n_rec}/{ref_n} pp.)")
                else:
                    c_stat = "ready"
                    ready_comps.append(cw)
            companions.append({"work_id": cw, "records": n_rec, "status": c_stat})
        else:
            # Base-corpus clean companion (e.g. steingass_tb:entries or radloff_versuch:*)
            companions.append({"work_id": cw, "records": None, "status": "ready"})
            ready_comps.append(cw)

    can_scans = any((w.split(":", 1)[0] in CLEARED_CROP_SOURCES) for w in base_wids if ":" in w)
    clauses: list[str] = []
    if ready_comps:
        clauses.append(f"Search clean companion {', '.join(ready_comps[:3])}")
    if partial_comps:
        clauses.append(f"Search in-progress companion {', '.join(partial_comps[:2])}")
    if can_scans and primary_base:
        prefix = "or inspect" if clauses else "Inspect"
        clauses.append(
            f"{prefix} scans directly via kam_browse(what='work', work_id='{primary_base}') + kam_page_image"
        )
    elif not clauses:
        clauses.append("Verify externally before making negative claims")
    recommended_action = "0 hits does not prove absence. " + (" ".join(clauses)) + "."

    return {
        "manifest_id": info["manifest_id"],
        "title": info["title"],
        "work_ids": shown_wids,
        "ocr_status": info["ocr_status"],
        "missing_scripts": list(info.get("missing_scripts") or []),
        "note": info.get("ocr_note") or "",
        "reocr_companions": companions[:6],
        "can_inspect_scans": can_scans,
        "recommended_action": recommended_action,
    }


def build_ocr_coverage_warnings(
    *,
    terms: list[str] | None = None,
    source_id: str | None = None,
    work_id: str | None = None,
    date_from: int | None = None,
    date_to: int | None = None,
    returned_work_ids: list[str] | None = None,
    total_hits: int = 0,
    max_warnings: int = 5,
) -> list[dict[str, Any]]:
    """Emit manifest-driven low-OCR warnings so 0 hits on broken OCR never causes silent false negatives."""
    low_mfs = kmf.low_ocr_manifests()
    if not low_mfs:
        return []
    ov_counts = _live_overlay_work_counts()
    base_counts = _cached_base_work_counts()
    wid_clean = (work_id or "").strip()
    src_clean = (source_id or "").strip()
    q_scripts = _detect_query_scripts(terms)

    warnings: list[dict[str, Any]] = []
    seen_mids: set[str] = set()

    def _add(info: dict[str, Any], focus_wid: str | None = None) -> None:
        mid = info["manifest_id"]
        if mid in seen_mids:
            return
        seen_mids.add(mid)
        warnings.append(_format_ocr_warning(info, ov_counts=ov_counts, base_counts=base_counts, focus_work_id=focus_wid))

    # 1. Explicit work_id filter: either a low-OCR base work OR a partial/queued reocr_ia:* companion
    if wid_clean:
        info = kmf.ocr_coverage_for_work(wid_clean, src_clean or None)
        if info:
            _add(info, focus_wid=wid_clean)
        else:
            # Check if wid_clean is a partial or queued companion of a low-OCR manifest
            for mf_info in low_mfs:
                if wid_clean in (mf_info.get("companion_work_ids") or []) and kmf.is_reocr_work_id(wid_clean):
                    n_rec = ov_counts.get(wid_clean, 0)
                    base_wids = mf_info.get("base_work_ids") or []
                    ref_base = base_wids[0] if base_wids else ""
                    total_base_n = sum(base_counts.get(w, 0) for w in base_wids)
                    ref_n = base_counts.get(ref_base, 0) if len(mf_info.get("companion_work_ids") or []) == 1 else (
                        total_base_n // max(1, len(mf_info.get("companion_work_ids") or []))
                    )
                    if n_rec <= 0:
                        warnings.append({
                            "manifest_id": mf_info["manifest_id"],
                            "title": mf_info["title"],
                            "work_ids": [wid_clean],
                            "ocr_status": "reocr_queued",
                            "missing_scripts": list(mf_info.get("missing_scripts") or []),
                            "note": f"Companion {wid_clean} has 0 records ingested yet (Chandra OCR 2 queued).",
                            "reocr_companions": [{"work_id": wid_clean, "records": 0, "status": "queued"}],
                            "can_inspect_scans": bool(ref_base and ref_base.split(":", 1)[0] in CLEARED_CROP_SOURCES),
                            "recommended_action": (
                                f"0 hits does not prove absence. Inspect base scans via "
                                f"kam_browse(what='work', work_id='{ref_base}') + kam_page_image."
                            ) if ref_base else "0 hits does not prove absence; re-OCR is still queued.",
                        })
                    elif ref_n >= 50 and n_rec < int(ref_n * 0.85):
                        warnings.append({
                            "manifest_id": mf_info["manifest_id"],
                            "title": mf_info["title"],
                            "work_ids": [wid_clean],
                            "ocr_status": "partial_reocr",
                            "missing_scripts": [],
                            "note": f"Companion {wid_clean} is partially ingested ({n_rec} of ~{ref_n} pages live so far).",
                            "reocr_companions": [{"work_id": wid_clean, "records": n_rec, "status": "partial"}],
                            "can_inspect_scans": bool(ref_base and ref_base.split(":", 1)[0] in CLEARED_CROP_SOURCES),
                            "recommended_action": (
                                f"0 hits does not prove absence on pages not yet re-OCR'd. Inspect remaining pages via "
                                f"kam_browse(what='work', work_id='{ref_base}') + kam_page_image."
                            ) if ref_base else "0 hits does not prove absence; re-OCR is still in progress.",
                        })
                    break
        return warnings[:max_warnings]

    # 2. Explicit source_id filter
    if src_clean:
        sev_rank = {"broken": 0, "none": 0, "missing_script": 1, "degraded": 2}
        matching = [m for m in low_mfs if src_clean in (m.get("source_ids") or [])]
        matching.sort(key=lambda m: (
            0 if (q_scripts and (q_scripts & set(m.get("missing_scripts") or []))) else 1,
            sev_rank.get(m["ocr_status"], 3),
            m["manifest_id"],
        ))
        for m in matching[:max_warnings]:
            _add(m)
        return warnings[:max_warnings]

    # 3. Returned hits themselves include a low-OCR base work
    for rwid in (returned_work_ids or []):
        info = kmf.ocr_coverage_for_work(rwid)
        if info:
            _add(info, focus_wid=rwid)
            if len(warnings) >= max_warnings:
                return warnings

    # 4. Silent false negative protection: 0 hits OR non-Latin (Arabic/Greek) script search with low hits
    if total_hits == 0 or (q_scripts and total_hits < 5):
        sev_rank = {"broken": 0, "none": 0, "missing_script": 1, "degraded": 2}
        scored: list[tuple[int, int, int, str, dict[str, Any]]] = []
        for m in low_mfs:
            if m["manifest_id"] in seen_mids:
                continue
            # Check date-range overlap when date bounds were specified
            mf_lo = m.get("date_from")
            mf_hi = m.get("date_to") or mf_lo
            if date_from is not None and mf_hi is not None and mf_hi < date_from:
                continue
            if date_to is not None and mf_lo is not None and mf_lo > date_to:
                continue
            miss = set(m.get("missing_scripts") or [])
            script_hit = 0 if (q_scripts and (q_scripts & miss)) else 1
            if q_scripts and total_hits > 0 and script_hit != 0:
                continue
            # Prefer works without a 100%-ready overlay companion (highest blind-spot risk!)
            comps = m.get("companion_work_ids") or []
            all_ready = bool(comps) and all(
                (not kmf.is_reocr_work_id(c)) or (ov_counts.get(c, 0) > 0 and ov_counts.get(c, 0) >= int(sum(base_counts.get(w, 0) for w in m.get("base_work_ids") or []) * 0.85 / max(1, len(comps))))
                for c in comps
            )
            blind_rank = 1 if all_ready else 0
            scored.append((script_hit, blind_rank, sev_rank.get(m["ocr_status"], 3), m["manifest_id"], m))
        scored.sort(key=lambda x: (x[0], x[1], x[2], x[3]))
        for _, _, _, _, m in scored:
            _add(m)
            if len(warnings) >= max_warnings:
                break

    return warnings[:max_warnings]


def validate_scan_clip(clip: Any) -> str:
    """Validate and normalize a scan crop rectangle 'x0,y0,x1,y1' with fractions in 0..1."""
    if clip is None or clip == "":
        raise ValueError("scan_clip must be a comma-separated string 'x0,y0,x1,y1' (e.g. '0.0,0.0,1.0,0.5')")
    if isinstance(clip, (list, tuple)) and len(clip) == 4:
        parts = [float(v) for v in clip]
    elif isinstance(clip, str):
        raw_parts = [p.strip() for p in clip.split(",")]
        if len(raw_parts) != 4:
            raise ValueError("scan_clip must be 4 comma-separated fractions: 'x0,y0,x1,y1'")
        try:
            parts = [float(v) for v in raw_parts]
        except ValueError as exc:
            raise ValueError("scan_clip coordinates must be numeric fractions in 0..1") from exc
    else:
        raise ValueError("scan_clip must be a comma-separated string 'x0,y0,x1,y1' (e.g. '0.0,0.0,1.0,0.5')")
    x0, y0, x1, y1 = parts
    if not (0.0 <= x0 < x1 <= 1.0 and 0.0 <= y0 < y1 <= 1.0):
        raise ValueError("scan_clip fractions must satisfy 0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1")
    if (x1 - x0) < 0.02 or (y1 - y0) < 0.02:
        raise ValueError("scan_clip region is too narrow (width and height must each be >= 0.02)")
    return f"{x0:.4f},{y0:.4f},{x1:.4f},{y1:.4f}"


VALID_TIERS = ("primary", "lexicon", "scholarship", "secondary_quote")


def wanted_tiers(tier: str | list[str] | None) -> frozenset[str]:
    """One tier, several, or "a,b". Empty means all of them."""
    wanted = frozenset(t.lower() for t in pattern_search._as_list(tier))
    unknown = sorted(wanted - set(VALID_TIERS))
    if unknown:
        raise ValueError(f"invalid tier={', '.join(unknown)!r}; allowed: {', '.join(VALID_TIERS)}")
    return wanted

# Non-primary modern translations / Wiktionary / DLT index works dated <=1072 in base corpus.sqlite
# that otherwise starve ORDER BY date_from LIMIT before 1257-1550 primary witnesses are even fetched.
_PRIMARY_PASS_EXCL_SOURCES = frozenset({
    "kaikki", "kaikki_donor", "dlt_tdk_dizin", "dlt_uyghur",
    "dlt_chinese", "dlt_auezova", "dlt_dabirsiyaghi",
})
_PRIMARY_PASS_EXCL_WORKS = frozenset({
    "dlt_atalay:tercume",
    "archiveorg:uigurischesprach00vmuoft",
})
_PRIMARY_PASS_EXCL_UNITS = frozenset({
    "study_page", "dict_entry", "dict_subentry", "lexeme",
})


@functools.lru_cache(maxsize=1)
def _manifest_dated_primary_works() -> frozenset[str]:
    """Base primary works whose kam-source/1 manifest dates them even though SQL records.date_from IS NULL."""
    out: set[str] = set()
    reg = kmf.registry()
    for wid, m in reg["by_work"].items():
        if m.corpus != "base" or wid.startswith(("open_chronicles:", "reocr_ia:", "open_press:", "kadi_sicilleri:")):
            continue
        ed_kind = ((m.data.get("edition") or {}).get("kind") or "").lower()
        def_role = (m.data.get("default_role") or "").lower()
        if ed_kind in ("dictionary", "study", "translation") or def_role not in ("", "transcription", "text"):
            continue
        comp = ((m.data.get("work") or {}).get("composed") or {}).get("from")
        cop = ((m.data.get("witness") or {}).get("copied") or {}).get("from")
        if comp is not None or cop is not None:
            out.add(wid)
    return frozenset(out)


UNDATED_EXAMPLES = 5
# Records without a date that are no old text: pages of modern books, dictionary entries, translations
_NOT_OLD_TEXT_UNITS = frozenset(kledger.PAGE_UNITS) | _PRIMARY_PASS_EXCL_UNITS | {
    "book_page", "bulletin_page", "portal_item", "translation_block", "heading",
}


# The year each period's texts begin: a line without a date can be this old, but not older.
PERIOD_BEGINS = {
    "Old Turkic runic": 680, "Old Uyghur": 750, "Karakhanid": 1000, "Khwarezm/Kipchak": 1200,
    "Old Anatolian": 1230, "Ottoman": 1450, "Republican Turkish": 1923,
}


def _undated_note(count: int, examples: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "count": count,
        "examples": examples,
        "note": "Matching lines without a date, left out by the date filter. They may be older than the hits: "
                "look at them before saying that nothing earlier exists.",
    }


# Short codes for the `language` filter -> the name used in the records' language labels
_LANGUAGE_CODES = {
    "ar": "Arabic", "fa": "Persian", "it": "Italian", "vec": "Venetan", "lij": "Ligurian", "fr": "French",
    "es": "Spanish", "la": "Latin", "ro": "Romanian", "el": "Greek", "grc": "Ancient Greek", "hy": "Armenian",
    "xcl": "Old Armenian", "axm": "Middle Armenian", "ka": "Georgian", "bg": "Bulgarian", "sh": "Serbo-Croatian",
    "sq": "Albanian", "kmr": "Northern Kurdish", "ckb": "Central Kurdish", "pal": "Middle Persian", "xpr": "Parthian",
    "sog": "Sogdian", "kho": "Khotanese", "xbc": "Bactrian", "zh": "Chinese", "mn": "Mongolian",
    "cmg": "Classical Mongolian", "xng": "Middle Mongol", "bua": "Buryat", "xal": "Kalmyk",
    "txb": "Tocharian B", "xto": "Tocharian A", "tr": "Turkish",
}


def language_name(language: str | None) -> str | None:
    """'it' / 'italian' / 'Italian' -> 'Italian'; other names pass through and are matched as given."""
    lang = " ".join(str(language or "").split())
    return _LANGUAGE_CODES.get(lang.lower(), lang) or None


def _undated_matches(
    terms: list[str], source: str | None, work_id: str | None, manifest_dated: frozenset[str] | None,
    exclude: dict[str, Any], tiers: frozenset[str], date_to: int | None, language: str | None = None,
) -> dict[str, Any] | None:
    """How many lines of old texts match `terms` but have no date, with a few of them."""
    if not work_id:
        exclude = {**exclude, "exclude_units": _NOT_OLD_TEXT_UNITS}
    want = tiers or (None if work_id else {"primary"})

    def keep(h: dict[str, Any]) -> bool:
        if language and not ksearch.language_is(h["language"], language.lower()):
            return False
        if date_to is not None:
            period = ktimeline.bucket(h["source_id"], h["work_id"], h["language"], h["unit_type"], h["script"])
            if PERIOD_BEGINS.get(period, 0) > int(date_to):
                return False
        return not want or kledger.tier_of(h)[0] in want

    con = _search_con()
    try:
        n, base = ksearch.undated(terms, con, source=source, work_id=work_id, limit=UNDATED_EXAMPLES,
                                  dated_elsewhere=manifest_dated,
                                  keep=keep, **exclude)
    finally:
        con.close()
    n_ov, extra = overlay.undated_matches(terms, source=source, work_id=work_id, date_to=date_to, limit=UNDATED_EXAMPLES,
                                          language=language)
    if not n + n_ov:
        return None
    examples = []
    for h in base:
        if (enc := h.pop("font_encoded", None)) and h.get("context"):
            h["context"] = legacy_font.decode(h["context"], enc)
        examples.append({k: h.get(k) for k in ("record_id", "source_id", "work_id", "title", "locator", "context")})
    return _undated_note(n + n_ov, (examples + extra)[:UNDATED_EXAMPLES])


# Sound laws of inherited words say nothing about a word borrowed from these languages.
_LENDERS = re.compile(r"\b(?:Arabic|Persian|French|Italian|Venetian|Greek|Latin|English|German|Russian|Armenian|Spanish|Hungarian)\b")
_INHERITED = re.compile(r"\b(?:Proto|Common|Old|Middle|Oghuz|Kipchak)[- ]Turkic\b|Karakhanid")
_SAME_CONSONANT = str.maketrans({"b": "p", "d": "t", "g": "k", "c": "ç", "ğ": "k", "q": "k"})


@functools.lru_cache(maxsize=4096)
def _said_of_origin(word: str) -> tuple[str, ...]:
    con = _ro_con()
    try:
        return tuple(r[0] for r in con.execute(
            "SELECT etymology FROM records WHERE headword = ? AND source_id = 'kaikki' AND language = 'Turkish' AND etymology <> ''", (word,)))
    except sqlite3.Error:
        return ()
    finally:
        con.close()


def is_loan(word: str, lender: str = "") -> bool:
    """True if the dictionary derives every Turkish word of this spelling from a language that is not Turkic
    (and, if `lender` is given, names that language)."""
    said = _said_of_origin(word)
    return all(lender in s for s in said) and bool(said) and all(_LENDERS.search(s) and not _INHERITED.search(s) for s in said)


def older_shapes(terms: list[str]) -> tuple[list[str], list[str]]:
    """(older shapes to search, shapes made by rule that are left out). A loan can change its vowels and its voicing
    (hesap, hisab), but not by the laws of inherited words: künye has no older *künde, which is another word."""
    keep, drop = [], []
    for shape in ktimeline.diachronic_variants(terms):
        keep.append(shape)
    loans = {t for t in terms if is_loan(t.strip().lower())}
    if not loans or len(loans) < len([t for t in terms if t.strip()]):
        return keep, drop                   # whose shape is whose is not known when words are mixed
    read = {f for t in loans for f in (*old_forms.search_forms(t.lower()), *ktimeline._HISTORICAL_REFLEXES.get(t.lower(), ()))}
    bones = {_bones(t) for t in loans}
    for shape in list(keep):
        if shape not in read and _bones(shape) not in bones:
            keep.remove(shape)
            drop.append(shape)
    return keep, drop


def _line_counts(words: set[str]) -> dict[str, int]:
    """Skeleton -> number of lines of the main corpus that have the word; a few milliseconds each."""
    (_, con), *others = ksearch.connections()
    try:
        con.execute("CREATE VIRTUAL TABLE temp.old_form_words USING fts5vocab('n', 'records_norm', 'row')")
        return {w: row[0] for w in words if (row := con.execute("SELECT doc FROM temp.old_form_words WHERE term = ?", (w,)).fetchone())}
    finally:
        for c in (con, *(c for _, c in others)):
            c.close()


MUCH_RARER = 0.25           # an old form that is also a modern word is searched only below this share of the modern word's lines


@functools.lru_cache(maxsize=4096)
def _old_forms_of(word: str) -> tuple[tuple[old_form_finder.Suggestion, tuple[str, ...]], ...]:
    lex = old_form_finder.lexicon()
    found = [old_form_finder.Suggestion(r.old, 0.0, ("irregular, listed by hand",), (r.record_id,), r.gloss, True)
             for r in old_forms.SEARCH_ONLY if r.modern == word]
    listed = {ksearch.skeleton(s.form) for s in found}
    if lex and not is_loan(word):
        found += [s for s in old_form_finder.suggest(word, lex=lex) if s.named and ksearch.skeleton(s.form) not in listed]
    if not found:
        return ()
    spelled = {s: {t: ksearch.skeleton(t) for t in old_form_finder.written_forms(s.form)} for s in found}
    own = ksearch.skeleton(word)
    lines = _line_counts({own, *(k for forms in spelled.values() for k in forms.values())})
    most = max(lines.get(own, 0), 50)

    def too_common(s: old_form_finder.Suggestion) -> bool:
        if s.form.endswith("-"):
            return (word, s.form) in old_forms.LEFT_OUT_PAIRS
        here = lines.get(ksearch.skeleton(s.form), 0)
        today = lex is not None and bool(lex.kinds(s.form.replace("ŋ", "n")) - {"name"})       # also a word of modern Turkish: yana, sık
        return ksearch.skeleton(s.form) in kept_out or here > most * (MUCH_RARER if today else 1)

    kept_out = {ksearch.skeleton(f) for f in old_forms.LEFT_OUT}
    out = []
    for s, forms in spelled.items():
        fit = () if too_common(s) else tuple(t for t, k in forms.items() if k not in kept_out and (
            0 < lines.get(k, 0) <= most or k not in lines and t == s.form))
        out.append((s, fit))
    return tuple(out)


def old_forms_found(terms: list[str]) -> list[tuple[old_form_finder.Suggestion, tuple[str, ...]]]:
    """Older forms that a sound change gives and that an old dictionary has with the meaning of the word, each with the
    spellings to search. A spelling that stands in more lines than the modern word itself is mostly another word (yeni, yañı:
    yani), and so is one that is a modern word too (sığ, sık), so these are not searched. The forms widen a search; they are no evidence for an origin."""
    return [x for t in terms for x in _old_forms_of(t.strip().lower())]


def _shown(found: list[tuple[old_form_finder.Suggestion, tuple[str, ...]]], searched: bool = True) -> list[dict[str, Any]]:
    return [{"form": s.form, "rules": list(s.rules), "record_id": s.records[0], "meaning": s.meaning, "searched": searched and bool(spellings)}
            for s, spellings in found]


def _bones(word: str) -> str:
    return re.sub(r"[aâeıîioöuûü]", "", word.lower().strip("=*")).translate(_SAME_CONSONANT)


_CUT_WORD = re.compile(r"\w[-¬]\s*$")


def is_cut_word(terms: list[str], context: str | None) -> bool:
    """True if the term stands in the line only as the tail of a hyphenated word: `nen` in "görü- nen"."""
    text = ksearch.skeleton(context or "")
    seen = False
    for t in terms:
        t = ksearch.skeleton(t.strip("=* "))
        if not t or " " in t:
            return False
        for m in re.finditer(rf"(?<!\w){re.escape(t)}(?!\w)", text):
            if not _CUT_WORD.search(text[max(0, m.start() - 4):m.start()]):
                return False
            seen = True
    return seen


def _that_occur(forms: list[str]) -> list[str]:
    """Those of the forms that the corpus really has, so that nobody goes looking for a spelling made up by rule."""
    if not forms:
        return []
    try:
        cons = [c for _, c in ksearch.connections()]
        try:
            return [f for f in forms if (q := ksearch.term(f)) and any(
                c.execute("SELECT 1 FROM n.records_norm x WHERE x.sk MATCH ? LIMIT 1", (q,)).fetchone() for c in cons)]
        finally:
            for c in cons:
                c.close()
    except sqlite3.Error:
        return forms


def _mark_modern_words(hits: list[dict[str, Any]], terms: list[str]) -> None:
    """Set `modern_words` ("translation", "front matter") on each hit that matches only an editor's or translator's words."""
    con = None
    try:
        for h in hits:
            def body(rid: str = h.get("record_id") or "") -> str:
                nonlocal con
                con = con or _ro_con()
                row = con.execute("SELECT body FROM records WHERE record_id = ?", (rid,)).fetchone()
                return (row["body"] if row else "") or ""
            if voice := pattern_search.modern_words(h, terms, body):
                h["modern_words"] = voice
    finally:
        if con is not None:
            con.close()


def search_corpus(
    terms: list[str],
    *,
    limit: int = 30,
    source: str | None = None,
    work_id: str | None = None,
    dated_only: bool = False,
    date_from: int | None = None,
    date_to: int | None = None,
    tier: str | list[str] | None = None,
    include_counts: bool = True,
    historical: bool = False,
    language: str | None = None,
    pcon: sqlite3.Connection | None = None,
    public_restricted: bool = True,
    exclude: str | list[str] | None = None,
    set_translations_aside: bool = False,
    guessed_spellings: bool = False,
) -> dict[str, Any]:
    """`set_translations_aside`: count hits in a modern translator's or editor's words instead of listing them among the
    old lines (searches over all texts only). `guessed_spellings`: name Ottoman spellings worked out by rule, and search them inside
    an Arabic-script work. They may be another word, so only a caller that says so to its reader asks for them."""
    import difflib

    language = language_name(language)
    left_out = set(pattern_search._as_list(exclude))
    clean_terms = list(dict.fromkeys(t.strip() for t in terms if t and t.strip()))
    if not clean_terms:
        raise ValueError("at least one non-empty search term is required")
    limit = max(1, min(int(limit), 100))

    tiers = wanted_tiers(tier)
    only_old_texts = tiers <= {"primary"}               # true too when no tier is asked for

    warnings: list[str] = []
    src_clean = source.strip() if (source and source.strip()) else None
    wid_clean = work_id.strip() if (work_id and work_id.strip()) else None
    if src_clean:
        known = _known_source_ids()
        if src_clean not in known:
            close = difflib.get_close_matches(src_clean, sorted(known), n=4, cutoff=0.45)
            hint = f" Did you mean: {', '.join(close)}?" if close else ""
            warnings.append(f"unknown_source_id: '{src_clean}' is not a registered source_id.{hint}")

    # Expand bare single-word terms with targeted Turkish/Ottoman morphophonological variants
    # (final stop voicing, voiced inflections like kiremit->kiremid*, Arabic vowel syncope devir->devr, etc.)
    expanded_variants = ktimeline.morph_variants(clean_terms)
    arabic_twin_variants = kottoman.expand_arabic_script_terms(clean_terms)
    historical_variants, shapes_left_out = older_shapes(clean_terms) if historical else ([], [])
    # Allow inflectional suffixes on historical stems (e.g. oğul->oğul*, ögünç->ögünçke, hisab->hisabda): from 4 letters if
    # the form was read in a source, from 5 if a rule made it, since short made-up shapes begin too many other words
    read = {f for t in clean_terms for f in (*old_forms.search_forms(t.lower()), *ktimeline._HISTORICAL_REFLEXES.get(t.lower(), ()))}
    historical_search_terms = list(historical_variants)
    for hv in historical_variants:
        if (hv and not hv.startswith("=") and not hv.endswith("*") and " " not in hv and len(hv) >= (4 if hv in read else 5)
                and hv not in old_forms.WHOLE_WORD_ONLY):
            historical_search_terms.append(hv + "*")
    suggested = old_forms_found(clean_terms) if historical else []
    historical_search_terms += [t for _, spellings in suggested for t in spellings]

    # Check if caller is explicitly targeting an Arabic-script work/source with a Latin Turkish query
    arabic_target_work = False
    if src_clean in ("open_press", "reocr_ia"):
        arabic_target_work = True
    elif wid_clean:
        if wid_clean.startswith((
            "open_press:",
            "reocr_ia:meninski_thes",
            "reocr_ia:pavet",
            "reocr_ia:zenker",
            "reocr_ia:redhouse",
            "reocr_ia:budagov",
            "reocr_ia:hindoglu",
            "reocr_ia:vambery_1867",
            "reocr_ia:lehce_osmani",
            "reocr_ia:kamusu_turki",
            "reocr_ia:burhan_",
            "reocr_ia:ahteri_",
            "reocr_ia:radloff_",
            "reocr_ia:steingass",
            "reocr_ia:toven_1924",
            "reocr_ia:lugat_tibbiye",
            "reocr_ia:ia_",
            "reocr_ia:tbmm_",
            "open_chronicles:ia_",
            "open_chronicles:tbmm_",
            "pd_turkic:lehceiosmani",
            "archiveorg:kamusu-turki",
            "nis_cited:burhan_",
            "nis_cited:ahteri_",
        )):
            arabic_target_work = True
        else:
            _wcon = _ro_con()
            try:
                _wsc = _wcon.execute("SELECT script FROM works WHERE work_id = ?", (wid_clean,)).fetchone()
                if _wsc and _wsc["script"] and "arabic" in str(_wsc["script"]).lower():
                    arabic_target_work = True
            finally:
                _wcon.close()

    ottoman_arabic_hint = kottoman.build_ottoman_arabic_hint(clean_terms)
    ottoman_arabic_variants: list[str] = []
    if (historical or arabic_target_work) and ottoman_arabic_hint:
        ottoman_arabic_variants = kottoman.ottoman_arabic_search_variants(clean_terms, max_per_term=2, include_twins=True)[:6]
    generated_hint = (ottoman_spelling.search_hint(clean_terms)
                      if guessed_spellings and (arabic_target_work or not (src_clean or wid_clean or language)) else {})
    generated_variants = [f for forms in generated_hint.values() for f in forms][:4] if arabic_target_work else []

    search_terms = list(dict.fromkeys(
        clean_terms + expanded_variants + arabic_twin_variants + historical_search_terms + ottoman_arabic_variants + generated_variants
    ))

    fetch_limit = min(100, max(limit * 3, 30))
    manifest_dated = _manifest_dated_primary_works() if not wid_clean else None
    # A look-up in one source, work or language: the entry for the word itself comes first, then mentions of it
    scoped = bool(src_clean or wid_clean or language)
    old_heads = [r.old for t in clean_terms for r in old_forms.rows_for(t.lower())] if historical else []
    headword_rank = ksearch.headword_ranker(
        clean_terms, expanded_variants + arabic_twin_variants + historical_variants + old_heads) if scoped else None
    # Dictionaries list a verb under its stem (gel-), which a search for gelmek does not reach
    stems = ksearch.verb_stems(t.lower() for t in clean_terms) + [h[:-1] for h in old_heads if h.endswith("-")]
    use_primary_exclusions = (not scoped) and only_old_texts
    set_translations_aside = set_translations_aside and not scoped and only_old_texts
    if left_out or set_translations_aside:
        fetch_limit = min(400, fetch_limit * 4)         # what is left out must not leave the page empty
    con = _search_con()
    try:
        skip_base = False
        if src_clean:
            if not con.execute("SELECT 1 FROM sources WHERE source_id = ? LIMIT 1", (src_clean,)).fetchone():
                skip_base = True
        if not skip_base and wid_clean:
            if not con.execute("SELECT 1 FROM works WHERE work_id = ? LIMIT 1", (wid_clean,)).fetchone():
                skip_base = True

        if skip_base:
            hits = []
            cnts = []
        else:
            hits = ksearch.search(
                search_terms,
                limit=fetch_limit,
                source=src_clean,
                work_id=wid_clean,
                dated_only=dated_only,
                date_from=date_from,
                date_to=date_to,
                exclude_sources=_PRIMARY_PASS_EXCL_SOURCES if use_primary_exclusions else None,
                exclude_works=_PRIMARY_PASS_EXCL_WORKS if use_primary_exclusions else None,
                exclude_units=_PRIMARY_PASS_EXCL_UNITS if use_primary_exclusions else None,
                manifest_dated_works=manifest_dated,
                language=language,
                headword_rank=headword_rank,
                con=con,
            )
            if scoped and stems:
                verb_entries = ksearch.search(
                    stems, limit=10, source=src_clean, work_id=wid_clean, dated_only=dated_only, date_from=date_from,
                    date_to=date_to, language=language, headword_rank=headword_rank, con=con)
                hits = [h for h in verb_entries if h["headword_rank"] <= 3] + hits
            # If caller did not restrict tier and primary-filtered pass returned fewer than limit,
            # top up from unfiltered search so lexicon/dictionary/Wiktionary queries still return results.
            if use_primary_exclusions and not tiers and len(hits) < limit:
                extra_unfilt = ksearch.search(
                    search_terms,
                    limit=limit,
                    source=src_clean,
                    work_id=wid_clean,
                    dated_only=dated_only,
                    date_from=date_from,
                    date_to=date_to,
                    con=con,
                )
                seen_r = {x.get("record_id") for x in hits}
                hits.extend(x for x in extra_unfilt if x.get("record_id") not in seen_r)
            if include_counts:
                raw_cnts = [
                    {"source_id": r[0], "period": r[1], "hits": r[2], "earliest": r[3]}
                    for r in ksearch.counts(search_terms, con=con, language=language)
                ]
                cnts = [c for c in raw_cnts if c["source_id"] == src_clean] if src_clean else raw_cnts
            else:
                cnts = []
    except SystemExit as exc:
        raise ValueError(str(exc)) from exc
    finally:
        con.close()

    # Attach manifest layer previews, populate manifest dates when SQL date_from is NULL, decode legacy-font snippets
    work_ids = []
    source_ids = []
    base_hits: list[dict[str, Any]] = []
    for h in map(kmf.corrected, hits):
        if h.get("font_encoded") and h.get("context"):
            try:
                h["context"] = legacy_font.decode(h["context"], h["font_encoded"])
                h["context_decoded"] = h["font_encoded"] = True
            except Exception:
                pass
        lay = kmf.layers_for(h.get("record_id"), h.get("work_id"), h.get("source_id"))
        if lay:
            h["manifest_layers"] = lay.as_dict()
            h_tier = lay.tier
            h["zone_role"] = lay.role
            if h.get("date_from") is None:
                tf = lay.timeline_fields()
                if tf.get("date_from") is not None:
                    h["date_from"] = tf["date_from"]
                    h["date_to"] = tf.get("date_to")
                    if not h.get("date_basis"):
                        h["date_basis"] = tf.get("date_basis")
        elif h.get("work_id") in ktimeline.TRANSLATION_WORKS or h.get("unit_type") == "study_page":
            h_tier = "scholarship"
            h["zone_role"] = "translation" if h.get("work_id") in ktimeline.TRANSLATION_WORKS else "editor_prose"
        else:
            h_tier = kledger.tier_of(h)[0]
        h["tier"] = h_tier
        # Enforce date bounds after manifest date hydration
        if dated_only and h.get("date_from") is None:
            continue
        if date_from is not None and (h.get("date_to") or h.get("date_from") or -999999) < int(date_from):
            continue
        if date_to is not None and (h.get("date_from") or h.get("date_to") or 999999) > int(date_to):
            continue
        if tiers and h_tier not in tiers:
            continue
        base_hits.append(h)

    # Merge live Community Overlay hits (never touches immutable corpus.sqlite)
    ov_hits = overlay.search_overlay(
        search_terms,
        limit=min(fetch_limit, 50),
        source=src_clean,
        work_id=wid_clean,
        dated_only=dated_only,
        date_from=date_from,
        date_to=date_to,
        primary_first=only_old_texts,
        language=language,
        headword_rank=headword_rank,
    )
    ov_filtered: list[dict[str, Any]] = []
    for oh in ov_hits:
        lay = kmf.layers_for(oh.get("record_id"), oh.get("work_id"), oh.get("source_id"))
        if lay:
            oh["manifest_layers"] = lay.as_dict()
            oh_tier = lay.tier
            oh["zone_role"] = lay.role
        else:
            oh_tier = oh.get("tier") or overlay.classify_overlay_record(
                oh.get("source_id"),
                oh.get("work_id"),
                oh.get("unit_type"),
                language=oh.get("language"),
                period=oh.get("period"),
                date_from=oh.get("date_from"),
            )[0]
        oh["tier"] = oh_tier
        if tiers and oh_tier not in tiers:
            continue
        ov_filtered.append(oh)
    ov_hits = ov_filtered

    if ov_hits and include_counts:
        ov_by_src: dict[str, list[dict[str, Any]]] = {}
        for oh in ov_hits:
            ov_by_src.setdefault(oh["source_id"], []).append(oh)
        for sid, grp in ov_by_src.items():
            earliest = min((g["date_from"] for g in grp if g.get("date_from") is not None), default=None)
            cnts.append({"source_id": sid, "period": grp[0].get("period") or "Community Overlay", "hits": len(grp), "earliest": earliest})

    # Chronological, tier-aware merge across immutable base corpus + live Community Overlay.
    # Never drops base hits when overlay returns many results, and prevents any single work from crowding out earlier works.
    _tier_rank = {"primary": 0, "secondary_quote": 1, "lexicon": 2, "scholarship": 3}
    combined: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for item in base_hits + ov_hits:
        rid = item.get("record_id")
        if not rid or rid in seen_ids:
            continue
        seen_ids.add(rid)
        combined.append(item)

    if not wid_clean:                                   # the old reading of a page gives way to the new one
        replaced = overlay.read_again([h["record_id"] for h in combined])
        combined = [h for h in combined if h["record_id"] not in replaced]

    _mark_modern_words(combined, search_terms)

    def _hit_sort_key(item: dict[str, Any]) -> tuple[Any, ...]:
        df = item.get("date_from")
        tr = _tier_rank.get(item.get("tier") or "scholarship", 3)
        # Demote manifest non-text zones (front_matter / translation / glossary) even if dated early
        ml = item.get("manifest_layers") or {}
        role = item.get("zone_role") or ml.get("role")
        non_text = 1 if item.get("modern_words") or (role and role not in kmf.TEXT_ROLES) else 0
        # For broad corpus-wide queries, sort primary texts chronologically (earliest first) across base + overlay
        return (
            tr if len(tiers) != 1 else 0,
            non_text,
            1 if item.get("cut_word") else 0,
            item.get("headword_rank", 0),
            0 if df is not None else 1,
            int(df) if df is not None else 999999,
            1 if item.get("in_overlay") else 0,
            item.get("record_id") or "",
        )

    aside: dict[str, int] = {}
    aside_ids: list[str] = []
    if left_out:
        combined = [h for h in combined if not left_out & {h.get("source_id"), h.get("work_id")}]
    if set_translations_aside:
        kept = []
        for h in combined:
            voice = h.get("modern_words") or pattern_search.modern_voice(h["record_id"], h.get("work_id"), h.get("source_id"), h.get("unit_type")) or (
                "translation" if h.get("hit_field") == "translation" else None)
            if voice:
                aside[voice] = aside.get(voice, 0) + 1
                aside_ids.append(h["record_id"])
            else:
                kept.append(h)
        combined = kept

    for item in combined:
        if is_cut_word(clean_terms, item.get("context")):
            item["cut_word"] = True
    combined.sort(key=_hit_sort_key)

    for item in combined:
        item.pop("headword_rank", None)

    if scoped:
        hits = combined[:limit]
    else:
        # Enforce gentle per-work diversity on corpus-wide queries so one dense glossary/chronicle
        # cannot occupy all slots and bury earlier distinct works (e.g. mukaddime_yozgat 1257 vs toparli_kipcak).
        per_work_cap = max(2, limit // 4)
        selected: list[dict[str, Any]] = []
        overflow: list[dict[str, Any]] = []
        work_seen: dict[str, int] = {}
        for item in combined:
            wkey = item.get("work_id") or item.get("source_id") or ""
            n_w = work_seen.get(wkey, 0)
            if n_w < per_work_cap and len(selected) < limit:
                selected.append(item)
                work_seen[wkey] = n_w + 1
            else:
                overflow.append(item)
        if len(selected) < limit:
            selected.extend(overflow[: limit - len(selected)])
        hits = selected[:limit]

    for h in hits:
        if h.get("date_text"):
            h["date_text"] = blocked_sources.drop_remarks(str(h["date_text"]))
            if "?" in h["date_text"]:
                h["date_uncertain"] = True
        if h.get("work_id"):
            work_ids.append(h["work_id"])
        if h.get("source_id"):
            source_ids.append(h["source_id"])

    if any(h.get("source_id") == "starling_db" for h in hits):
        warnings.append(
            "starling_cross_check_required: StarLing (EDAL/Turcet) entries occasionally merge distinct roots or "
            "list unverified daughter-language forms; cross-check against Clauson EDPT (clauson_edpt_1972), "
            "Räsänen/Sevortyan, and primary witnesses before citing in an etymology claim."
        )

    # Check if manifest links this work_id to a re-OCR companion (e.g. nis_cited:selaniki_ipsirli <-> reocr_ia:selaniki_ipsirli)
    companion_wids: list[str] = []
    if wid_clean:
        m = kmf.manifest_for(wid_clean)
        if m:
            companion_wids = [w for w in ((m.data.get("applies_to") or {}).get("work_ids") or []) if w != wid_clean]

    lemmas = [t.lstrip("=").rstrip("*") for t in clean_terms]
    facts = get_settled_facts_for(pcon, work_ids=work_ids, source_ids=source_ids, lemmas=lemmas)
    ocr_warns = build_ocr_coverage_warnings(
        terms=clean_terms,
        source_id=src_clean,
        work_id=wid_clean,
        date_from=date_from,
        date_to=date_to,
        returned_work_ids=work_ids,
        total_hits=len(hits),
    )
    out: dict[str, Any] = {
        "terms": clean_terms,
        "total_returned": len(hits),
        "overlay_returned": sum(1 for h in hits if h.get("in_overlay")),
        "hits": hits,
        "settled_facts": facts,
    }
    if aside:
        out["set_aside"] = {
            "count": sum(aside.values()), "whose": aside, "examples": aside_ids[:5],
            "note": "Matches in the words of modern translators and editors, not in the old text. "
                    "Pass include_translations=true to see them."}
    if dated_only or date_from is not None or date_to is not None:
        und = _undated_matches(
            search_terms, src_clean, wid_clean, manifest_dated or _manifest_dated_primary_works(),
            {"exclude_sources": _PRIMARY_PASS_EXCL_SOURCES, "exclude_works": _PRIMARY_PASS_EXCL_WORKS,
             "exclude_units": _PRIMARY_PASS_EXCL_UNITS} if use_primary_exclusions else {},
            tiers, date_to, language,
        )
        if und:
            out["undated_matches"] = und
    if expanded_variants:
        out["expanded_variants"] = expanded_variants
    if arabic_twin_variants:
        out["arabic_script_variants"] = arabic_twin_variants
    if ottoman_arabic_variants:
        out["ottoman_arabic_variants"] = ottoman_arabic_variants
    elif ottoman_arabic_hint:
        out["ottoman_arabic_hint"] = ottoman_arabic_hint
    if generated_hint:
        out["ottoman_generated_variants" if generated_variants else "ottoman_generated_hint"] = generated_variants or generated_hint
    if historical_variants:
        out["historical_variants"] = historical_variants
    elif not historical:
        # Lightweight hint nudging agents to try historical=True when Old/Middle Turkic reflexes exist
        dated_prim_years = [
            int(h["date_from"]) for h in hits
            if h.get("tier") == "primary" and h.get("date_from") is not None
        ]
        if not dated_prim_years or min(dated_prim_years) > 1350:
            hint_vars = _that_occur(older_shapes(clean_terms)[0])
            if hint_vars:
                out["historical_variants_hint"] = hint_vars[:8]
            # Older forms found by sound change may be another word: named only to a caller that says so to its reader
            if guessed_spellings and (found := old_forms_found(clean_terms)):
                out["old_form_suggestions"] = _shown(found, searched=False)
    if suggested:
        out["old_form_suggestions"] = _shown(suggested)
    if shapes_left_out:
        out["shapes_left_out"] = shapes_left_out
    if companion_wids:
        out["manifest_companion_work_ids"] = companion_wids
    if ocr_warns:
        out["ocr_coverage_warnings"] = ocr_warns
    if include_counts:
        out["counts"] = cnts[:40]
    if language:
        out["language"] = language
        if not hits:
            warnings.append(
                f"no_hits_in_language: no record labelled '{language}' matches. Labels are names such as Italian, Venetan, "
                "Persian, Greek or Ancient Greek; a missing entry does not show that the word is absent from the language.")
    if warnings:
        out["warnings"] = warnings
    _add_entry_text(out["hits"])
    if public_restricted:
        focus_term = clean_terms[0].lstrip("=").rstrip("*") if clean_terms else None
        out["hits"] = rights.redact_search_hits(out["hits"], focus=focus_term)
        if isinstance(out.get("undated_matches"), dict) and isinstance(out["undated_matches"].get("examples"), list):
            out["undated_matches"]["examples"] = rights.redact_search_hits(
                out["undated_matches"]["examples"], focus=focus_term
            )
    return out


def _clean_timeline_hit(item: dict[str, Any], compact: bool) -> dict[str, Any]:
    if not isinstance(item, dict):
        return item
    d = dict(item)
    if d.get("font_encoded") and d.get("context"):
        try:
            d["context"] = legacy_font.decode(d["context"], d["font_encoded"])
            d["context_decoded"] = d["font_encoded"] = True
        except Exception:
            pass
    if compact:
        ctx = (d.get("context") or "").replace("\n", " ").strip()
        if len(ctx) > 220:
            ctx = ctx[:217].rstrip() + "…"
        title = (d.get("title") or "").strip()
        if len(title) > 100:
            title = title[:97].rstrip() + "…"
        out_item = {
            "record_id": d.get("record_id"),
            "source_id": d.get("source_id"),
            "work_id": d.get("work_id"),
            "title": title,
            "locator": d.get("locator"),
            "date_from": d.get("date_from"),
            "date_to": d.get("date_to"),
            "date_basis": d.get("date_basis"),
            "context": ctx,
        }
        if d.get("date_text") and "?" in str(d.get("date_text")):
            out_item["date_text"] = blocked_sources.drop_remarks(str(d["date_text"]))[:120]
            out_item["date_uncertain"] = True
        if d.get("in_overlay"):
            out_item["in_overlay"] = True
        return out_item
    return d


def corpus_timeline(
    terms: list[str],
    *,
    exclude: str | None = None,
    top: int = 5,
    include_translations: bool = False,
    compact: bool = True,
    historical: bool = False,
    pcon: sqlite3.Connection | None = None,
    public_restricted: bool = True,
) -> dict[str, Any]:
    clean_terms = list(dict.fromkeys(t.strip() for t in terms if t and t.strip()))
    if not clean_terms:
        raise ValueError("at least one non-empty search term is required")
    top = max(1, min(int(top), 15))
    morph_added = ktimeline.morph_variants(clean_terms)
    hist_added, shapes_left_out = older_shapes(clean_terms) if historical else ([], [])
    hist_search_terms = list(hist_added)
    for hv in hist_added:
        if hv and not hv.startswith("=") and not hv.endswith("*") and " " not in hv and len(hv) >= 5 and hv not in old_forms.WHOLE_WORD_ONLY:
            hist_search_terms.append(hv + "*")
    tl_terms = list(dict.fromkeys(clean_terms + morph_added + hist_search_terms))

    con = _search_con()
    try:
        res = ktimeline.timeline(
            tl_terms,
            exclude=exclude or None,
            top=top,
            con=con,
            include_translations=include_translations,
        )
    except SystemExit as exc:
        raise ValueError(str(exc)) from exc
    finally:
        con.close()

    if morph_added or hist_added:
        res["terms"] = clean_terms
        existing_vars = list(res.get("variants") or [])
        res["variants"] = list(dict.fromkeys(morph_added + hist_added + existing_vars))
    if hist_added:
        res["historical_variants"] = hist_added
    if shapes_left_out:
        res["shapes_left_out"] = shapes_left_out

    # Merge primary & dictionary hits from live Community Overlay (kadi_sicilleri, open_chronicles, open_press, reocr_ia, etc.)
    ex_re = re.compile(exclude, re.I) if exclude else None
    ov_hits = overlay.search_overlay(tl_terms, limit=80, dated_only=False, primary_first=True)
    ov_merged_count = 0
    buckets_raw = dict(res.get("buckets") or {})

    for oh in ov_hits:
        ctx_str = oh.get("context") or ""
        if ex_re and ex_re.search(ctx_str):
            continue
        if not include_translations and pattern_search.modern_words(oh, tl_terms):
            continue
        lay = kmf.layers_for(oh.get("record_id"), oh.get("work_id"), oh.get("source_id"))
        if lay:
            if not lay.zone_is_text:
                b0 = lay.bucket or oh.get("bucket") or ktimeline.OTHER
                if b0 in buckets_raw and isinstance(buckets_raw[b0], dict):
                    buckets_raw[b0]["non_text_zone"] = int(buckets_raw[b0].get("non_text_zone") or 0) + 1
                continue
            oh.update(lay.timeline_fields())
            bname = lay.bucket or oh.get("bucket") or ktimeline.OTHER
        else:
            ov_tier, bname = overlay.classify_overlay_record(
                oh.get("source_id"),
                oh.get("work_id"),
                oh.get("unit_type"),
                language=oh.get("language"),
                period=oh.get("period"),
                date_from=oh.get("date_from"),
            )
            if ov_tier == "scholarship":
                bname = ktimeline.OTHER
        if bname == ktimeline.OTHER:
            continue

        oh_item = {
            "record_id": oh["record_id"],
            "source_id": oh["source_id"],
            "work_id": oh["work_id"],
            "title": oh.get("title") or oh["work_id"],
            "locator": oh.get("locator"),
            "date_from": oh.get("date_from"),
            "date_to": oh.get("date_to"),
            "date_basis": oh.get("date_basis"),
            "date_text": blocked_sources.drop_remarks(oh.get("date_text")),
            "composed_to": oh.get("composed_to"),
            "safe_date": oh.get("safe_date"),
            "manifest": oh.get("manifest"),
            "context": ctx_str,
            "in_overlay": True,
        }
        bdict = buckets_raw.get(bname)
        if bdict is None:
            bdict = {
                "hits": 0,
                "dated": 0,
                "undated": 0,
                "excluded_among_checked": 0,
                "translation_only": 0,
                "metalanguage": 0,
                "non_text_zone": 0,
                "earliest": [],
                "strongest_basis": None,
                "frontier": [],
                "earliest_per_basis": {},
                "undated_examples": [],
            }
            buckets_raw[bname] = bdict

        existing_rids = {x.get("record_id") for x in (bdict.get("earliest") or []) if isinstance(x, dict)}
        if oh_item["record_id"] in existing_rids:
            continue
        ov_merged_count += 1
        bdict["hits"] = int(bdict.get("hits") or 0) + 1
        if oh_item["date_from"] is not None or oh_item["date_to"] is not None:
            bdict["dated"] = int(bdict.get("dated") or 0) + 1
            cand_list = list(bdict.get("earliest") or []) + [oh_item]
            cand_list.sort(
                key=lambda h: (
                    ktimeline._sort_year(h) is None,
                    ktimeline._sort_year(h) if ktimeline._sort_year(h) is not None else 999999,
                    kdb_basis.rank(h.get("date_basis")),
                    h.get("record_id") or "",
                )
            )
            bdict["earliest"] = cand_list[:top]
            cur_sb = bdict.get("strongest_basis")
            if cur_sb is None or (
                kdb_basis.rank(oh_item.get("date_basis")) < kdb_basis.rank(cur_sb.get("date_basis"))
                or (
                    kdb_basis.rank(oh_item.get("date_basis")) == kdb_basis.rank(cur_sb.get("date_basis"))
                    and (ktimeline._sort_year(oh_item) or 999999) < (ktimeline._sort_year(cur_sb) or 999999)
                )
            ):
                bdict["strongest_basis"] = oh_item
        else:
            bdict["undated"] = int(bdict.get("undated") or 0) + 1
            if len(bdict.get("undated_examples") or []) < 3:
                bdict.setdefault("undated_examples", []).append(oh_item)

    if ov_merged_count:
        res["hits"] = int(res.get("hits") or 0) + ov_merged_count
        res["overlay_hits"] = ov_merged_count

    work_ids: list[str] = []
    source_ids: list[str] = []
    cleaned_buckets: dict[str, Any] = {}
    ordered_bnames = [b for b in ktimeline.BUCKETS if b in buckets_raw] + [
        b for b in buckets_raw if b not in ktimeline.BUCKETS
    ]
    for bname in ordered_bnames:
        bdata = buckets_raw.get(bname)
        if not isinstance(bdata, dict):
            continue
        bd = dict(bdata)
        for key in ("earliest", "frontier", "undated_examples"):
            if isinstance(bd.get(key), list):
                bd[key] = [_clean_timeline_hit(item, compact) for item in bd[key]]
                for item in bd[key]:
                    if isinstance(item, dict):
                        if item.get("work_id"):
                            work_ids.append(item["work_id"])
                        if item.get("source_id"):
                            source_ids.append(item["source_id"])
        if isinstance(bd.get("strongest_basis"), dict):
            bd["strongest_basis"] = _clean_timeline_hit(bd["strongest_basis"], compact)
        if compact:
            # Truly compact timeline (<6 KB): drop bulky duplicate lists, keep counts + earliest + strongest_basis
            bd.pop("earliest_per_basis", None)
            bd.pop("frontier", None)
            bd.pop("undated_examples", None)
            if not bd.get("earliest") and not bd.get("undated"):
                continue
        cleaned_buckets[bname] = bd
    res["buckets"] = cleaned_buckets
    lemmas = [t.lstrip("=").rstrip("*") for t in clean_terms]
    res["settled_facts"] = get_settled_facts_for(pcon, work_ids=work_ids, source_ids=source_ids, lemmas=lemmas)
    ocr_warns = build_ocr_coverage_warnings(
        terms=clean_terms,
        returned_work_ids=work_ids,
        total_hits=int(res.get("hits") or 0),
    )
    if ocr_warns:
        res["ocr_coverage_warnings"] = ocr_warns
    if public_restricted:
        rights.redact_timeline_result(res)
    return res


_REOCR_WORK_PDF_CACHE: dict[str, str] | None = None


def _reocr_work_pdf_map() -> dict[str, str]:
    """Cached map from overlay work_id -> local raw_path for reocr_ia / open_press / open_chronicles jobs."""
    global _REOCR_WORK_PDF_CACHE
    if _REOCR_WORK_PDF_CACHE is not None:
        return _REOCR_WORK_PDF_CACHE
    mapping: dict[str, str] = {}
    try:
        from kamcorpus.sources import reocr_ia as _reocr_ia

        for job, j in _reocr_ia.JOBS.items():
            rp = j.get("raw_path")
            if not rp:
                continue
            ov_wid = j.get("overlay_work_id") or f"reocr_ia:{job}"
            mapping[ov_wid] = rp
            mapping[f"reocr_ia:{job}"] = rp
            if j.get("work_id") and j["work_id"] not in mapping:
                mapping[j["work_id"]] = rp
    except Exception:
        pass
    _REOCR_WORK_PDF_CACHE = mapping
    return mapping


def _resolve_pdf_page_source(row: dict[str, Any]) -> tuple[str | None, int | None]:
    """Resolve (relative_pdf_path, 0_based_page_idx) for both base corpus.sqlite and overlay.sqlite rows."""
    import json

    pdf, page_idx = kledger.page_source(row)
    if pdf is not None and page_idx is not None:
        return pdf, page_idx

    # Overlay records (reocr_ia:*, open_press:*, open_chronicles:*) store derived metadata or map via reocr_ia.JOBS
    raw_extra = row.get("extra") or row.get("extra_json")
    ex: dict[str, Any] = {}
    if isinstance(raw_extra, str) and raw_extra.strip():
        try:
            ex = json.loads(raw_extra)
        except Exception:
            ex = {}
    elif isinstance(raw_extra, dict):
        ex = raw_extra

    derived = ex.get("derived") if isinstance(ex.get("derived"), dict) else {}
    text_file = derived.get("text_file")
    pdf_rel: str | None = None
    pdf_pg: int | None = None

    if isinstance(text_file, str) and text_file.strip():
        meta_p = (kdb.ROOT / text_file).with_suffix(".json")
        if meta_p.exists():
            try:
                pmeta = json.loads(meta_p.read_text(encoding="utf-8"))
                if pmeta.get("pdf_file"):
                    pdf_rel = str(pmeta["pdf_file"])
                if pmeta.get("pdf_page") is not None:
                    pdf_pg = int(pmeta["pdf_page"])
            except Exception:
                pass
        if pdf_pg is None:
            m_tf = re.search(r"p(\d+)\.txt$", text_file)
            if m_tf:
                pdf_pg = int(m_tf.group(1))

    wid = (row.get("work_id") or "").strip()
    if not pdf_rel and wid:
        pdf_rel = _reocr_work_pdf_map().get(wid)

    if pdf_pg is None:
        loc = str(row.get("locator") or "")
        m_loc = re.search(r"\bp\.\s*(\d+)\b", loc)
        if m_loc:
            pdf_pg = int(m_loc.group(1))
        else:
            m_rid = re.search(r":p(\d+)(?::|$)", str(row.get("record_id") or ""))
            if m_rid:
                pdf_pg = int(m_rid.group(1))
            elif row.get("seq") is not None:
                try:
                    sv = int(row["seq"])
                    if sv >= 1:
                        pdf_pg = sv
                except (TypeError, ValueError):
                    pass

    if pdf_pg is not None:
        pdf_pg += kmf.pdf_page_offset(wid)
    if pdf_rel and pdf_pg is not None and pdf_pg >= 1:
        return pdf_rel, pdf_pg - 1
    return None, None


def can_serve_scan_crop(row: dict[str, Any]) -> tuple[bool, str]:
    """Check whether a record's PDF page image can be served publicly per corpus/curation/rights_tiers.yaml."""
    src = (row.get("source_id") or "").strip()
    wid = (row.get("work_id") or "").strip()
    blocked, reason = rights.is_crop_blocked(src, wid)
    if blocked:
        return False, reason
    if src in BLOCKED_CROP_SOURCES:
        return False, f"source {src} is held by a foreign institution/publisher and excluded from public scan serving"
    if src not in CLEARED_CROP_SOURCES:
        return False, f"source {src} is not in the cleared scan-crop allowlist"
    pdf, page_idx = _resolve_pdf_page_source(row)
    if pdf is None or page_idx is None:
        return False, "record has no linked PDF page"
    blocked_pdf, reason_pdf = rights.is_crop_blocked(src, wid, str(pdf))
    if blocked_pdf:
        return False, reason_pdf
    low_pdf = str(pdf).lower()
    if any(h in low_pdf for h in _FOREIGN_PATH_HINTS):
        return False, "PDF path belongs to a foreign institutional collection"
    full_path = kdb.ROOT / pdf
    if not full_path.exists():
        return False, "local PDF file not found on disk"
    return True, "ok"


# MuPDF must not be used from two threads at once, and requests run in a thread pool.
_PDF_LOCK = threading.Lock()


def _evict_crop_cache(cache_dir: Path) -> None:
    """Keep /crop.png disk cache bounded by LRU mtime (prevents unauthenticated disk-fill DoS)."""
    if not cache_dir.exists():
        return
    files = [p for p in cache_dir.iterdir() if p.is_file() and p.suffix == ".png"]
    if len(files) <= config.CROP_CACHE_MAX_FILES:
        total_b = sum(p.stat().st_size for p in files)
        if total_b <= config.CROP_CACHE_MAX_BYTES:
            return
    # Sort oldest mtime first and evict down to 80% of limits
    files.sort(key=lambda p: p.stat().st_mtime)
    total_b = sum(p.stat().st_size for p in files)
    target_n = int(config.CROP_CACHE_MAX_FILES * 0.8)
    target_b = int(config.CROP_CACHE_MAX_BYTES * 0.8)
    while files and (len(files) > target_n or total_b > target_b):
        victim = files.pop(0)
        try:
            sz = victim.stat().st_size
            victim.unlink()
            total_b -= sz
        except OSError:
            pass
    # A request note is useless once its image is gone.
    kept = {p.name for p in files}
    for note in cache_dir.glob("*.json"):
        try:
            if json.loads(note.read_text(encoding="utf-8")).get("png") not in kept:
                note.unlink()
        except (OSError, ValueError):
            pass


def _candidate_pdf_pages(row: dict[str, Any], base_idx: int, total_pages: int) -> list[int]:
    """Return all 0-based PDF page indices covered by a single- or multi-page record."""
    import json

    pages: list[int] = []
    raw_extra = row.get("extra")
    ex = json.loads(raw_extra) if isinstance(raw_extra, str) and raw_extra.strip() else (raw_extra if isinstance(raw_extra, dict) else {})
    pdf_pages = ex.get("pdf_pages")
    if isinstance(pdf_pages, list) and len(pdf_pages) == 2 and all(isinstance(x, int) for x in pdf_pages):
        lo, hi = max(0, pdf_pages[0] - 1), min(total_pages - 1, pdf_pages[1] - 1)
        if lo <= hi:
            pages = list(range(lo, min(hi + 1, lo + 25)))
    if not pages:
        m = re.search(r"(?:pdf )?page index (\d+).*?\bto\s+(\d+)", row.get("raw_locator") or "")
        if m:
            lo, hi = max(0, int(m.group(1))), min(total_pages - 1, int(m.group(2)))
            if lo <= hi:
                pages = list(range(lo, min(hi + 1, lo + 25)))
    if not pages:
        pages = [base_idx]
    elif base_idx not in pages and 0 <= base_idx < total_pages:
        pages.insert(0, base_idx)
    return pages


def _find_needle_rect_on_page(page: Any, needle: str, enc: str | None) -> tuple[Any | None, str | None]:
    """Locate needle bounding box on a PDF page via raw text search OR decoded legacy-font skeleton matching."""
    import pymupdf

    q_terms = [needle]
    words = [w for w in re.split(r"\s+", needle) if len(w) >= 4]
    if len(words) > 2:
        q_terms.append(" ".join(words[:3]))
        q_terms.append(words[0])
    for qt in q_terms:
        rects = page.search_for(qt)
        if rects:
            return rects[0], "pdf_text_search"

    # Decoded legacy-font / diacritic-normalized PDF line bounding box search
    sk_full = ksearch.skeleton(needle)
    sk_words = [ksearch.skeleton(w) for w in words if len(ksearch.skeleton(w)) >= 3]
    if not sk_full and not sk_words:
        return None, None
    try:
        blocks = page.get_text("dict").get("blocks") or []
    except Exception:
        return None, None
    for b in blocks:
        for ln in b.get("lines") or []:
            lt = "".join(sp.get("text") or "" for sp in ln.get("spans") or [])
            if not lt.strip():
                continue
            dlt = legacy_font.decode(lt, enc) if enc else lt
            sk_line = ksearch.skeleton(dlt)
            if (sk_full and sk_full in sk_line) or (len(sk_words) >= 2 and all(w in sk_line for w in sk_words[:3])):
                bbox = ln.get("bbox")
                if bbox and len(bbox) == 4:
                    return pymupdf.Rect(*bbox), "pdf_decoded_line_search" if enc else "pdf_skeleton_line_search"
    return None, None


def render_record_crop(
    record_id: str,
    *,
    clip: str | None = None,
    needle: str | None = None,
    dpi: int = 140,
    page_offset: int = 0,
    return_meta: bool = False,
) -> Any:
    """Render a rights-gated PNG crop (or full page) of a record's source PDF."""
    import pymupdf

    dpi = max(72, min(int(dpi), 200))
    page_offset = max(-10, min(int(page_offset or 0), 10))
    con = _ro_con()
    try:
        cur, row = kledger.record(con, record_id)
    finally:
        con.close()

    if not row:
        ocon = overlay.connect(create=False)
        if ocon is not None:
            try:
                orow = ocon.execute("SELECT * FROM records WHERE record_id = ?", (record_id.strip(),)).fetchone()
                if orow:
                    row = dict(orow)
                    cur = row["record_id"]
            finally:
                ocon.close()
    if not row:
        raise LookupError(f"Record not found: {record_id}")

    ok, reason = can_serve_scan_crop(row)
    if not ok:
        raise PermissionError(reason)

    pdf, page_idx = _resolve_pdf_page_source(row)
    assert pdf is not None and page_idx is not None
    enc = legacy_font.is_encoded(row.get("extra") or row.get("extra_json"))

    # Finding the needle means opening the PDF and reading its text, so what a request led to is remembered beside the
    # image. The key holds everything the search depends on: the file, and the record's own text and metadata.
    cache_dir = kdb.ROOT / "corpus" / "derived" / "crops" / "_api"
    request_key = json.dumps(
        [cur, pdf, (kdb.ROOT / pdf).stat().st_mtime_ns, page_idx, page_offset, clip or "", needle or "", dpi,
         [row.get(k) for k in ("transcription", "body", "transliteration", "extra", "extra_json", "raw_locator")]],
        ensure_ascii=False,
    )
    note_path = cache_dir / (hashlib.sha256(request_key.encode("utf-8")).hexdigest()[:24] + ".json")
    try:
        note = json.loads(note_path.read_text(encoding="utf-8"))
        cached_png = cache_dir / note["png"]
        png_bytes = cached_png.read_bytes()
        cached_png.touch()
        return (png_bytes, cur, note["meta"]) if return_meta else (png_bytes, cur)
    except (OSError, ValueError, KeyError, TypeError):
        pass
    with _PDF_LOCK:
        doc = pymupdf.open(str(kdb.ROOT / pdf))
        try:
            target_idx = page_idx + page_offset
            if target_idx < 0 or target_idx >= len(doc):
                raise LookupError(f"PDF page index {target_idx} out of range (0..{len(doc) - 1})")
            rendered_idx = target_idx
            page = doc[rendered_idx]
            r = page.rect
            box = None
            crop_method = "full_page"
            needle_matched = False

            if clip is not None and clip != "":
                norm_clip = validate_scan_clip(clip)
                x0, y0, x1, y1 = (float(v) for v in norm_clip.split(","))
                box = pymupdf.Rect(r.x0 + x0 * r.width, r.y0 + y0 * r.height, r.x0 + x1 * r.width, r.y0 + y1 * r.height)
                crop_method = "explicit_clip"
            elif needle and needle.strip():
                clean_needle = needle.strip()
                if page_offset != 0:
                    cand_pages = [target_idx]
                else:
                    cand_pages = _candidate_pdf_pages(row, page_idx, len(doc))
                    if len(cand_pages) == 1:
                        # Single-page folio/line records can straddle an adjacent page boundary (+1 / -1)
                        for nb in (page_idx + 1, page_idx - 1):
                            if 0 <= nb < len(doc) and nb not in cand_pages:
                                cand_pages.append(nb)

                for cp in cand_pages:
                    hit_rect, hit_method = _find_needle_rect_on_page(doc[cp], clean_needle, enc)
                    if hit_rect is not None and hit_method:
                        rendered_idx = cp
                        page = doc[rendered_idx]
                        r = page.rect
                        pad_y = max(90.0, r.height * 0.14)
                        y0_pt = max(r.y0, hit_rect.y0 - pad_y)
                        y1_pt = min(r.y1, hit_rect.y1 + pad_y)
                        box = pymupdf.Rect(r.x0, y0_pt, r.x1, y1_pt)
                        crop_method = hit_method
                        needle_matched = True
                        break

                if not needle_matched:
                    # Image-only scanned PDF fallback: only band-crop when the record represents a full page / multi-page block (>=6 lines)
                    raw_ocr_txt = row.get("transcription") or row.get("body") or row.get("transliteration") or ""
                    ocr_txt = decode_display_text(row, raw_ocr_txt) if enc else raw_ocr_txt
                    lines = [ln for ln in ocr_txt.splitlines() if ln.strip()]
                    span_pages = _candidate_pdf_pages(row, page_idx, len(doc)) if page_offset == 0 else [target_idx]
                    if len(lines) >= 6:
                        sk_n = ksearch.skeleton(clean_needle)
                        hit_idx = next(
                            (i for i, ln in enumerate(lines) if clean_needle.lower() in ln.lower() or (sk_n and sk_n in ksearch.skeleton(ln))),
                            None,
                        )
                        if hit_idx is not None:
                            overall_frac = (hit_idx + 0.5) / len(lines)
                            if len(span_pages) > 1:
                                scaled = overall_frac * len(span_pages)
                                sp_i = min(len(span_pages) - 1, int(scaled))
                                rendered_idx = span_pages[sp_i]
                                page = doc[rendered_idx]
                                r = page.rect
                                frac = scaled - sp_i
                            else:
                                frac = overall_frac
                            y0_f = max(0.0, frac - 0.22)
                            y1_f = min(1.0, frac + 0.22)
                            box = pymupdf.Rect(r.x0, r.y0 + y0_f * r.height, r.x1, r.y0 + y1_f * r.height)
                            crop_method = "ocr_line_band"
                            needle_matched = True
                    else:
                        # Short line/folio record with no PDF text match: return full page honestly instead of blindly cropping middle
                        crop_method = "full_page_fallback"
                        needle_matched = False

            key_raw = f"{cur}|{pdf}|{rendered_idx}|{clip or ''}|{needle or ''}|{crop_method}|{dpi}"
            cache_name = hashlib.sha256(key_raw.encode("utf-8")).hexdigest()[:24] + ".png"
            cache_path = cache_dir / cache_name
            if cache_path.exists():
                try:
                    cache_path.touch()
                except OSError:
                    pass
                png_bytes = cache_path.read_bytes()
            else:
                cache_path.parent.mkdir(parents=True, exist_ok=True)
                pix = page.get_pixmap(dpi=dpi, clip=box)
                png_bytes = pix.tobytes("png")
                cache_path.write_bytes(png_bytes)
                _evict_crop_cache(cache_path.parent)
            meta = {
                "crop_method": crop_method,
                "needle_matched": needle_matched,
                "pdf_page_rendered": rendered_idx + 1,
                "pdf_pages_total": len(doc),
            }
            try:
                note_path.write_text(json.dumps({"png": cache_name, "meta": meta}), encoding="utf-8")
            except OSError:
                pass
            return (png_bytes, cur, meta) if return_meta else (png_bytes, cur)
        finally:
            doc.close()


def get_record(
    record_id: str,
    *,
    context_n: int = 3,
    lemma: str | None = None,
    pcon: sqlite3.Connection | None = None,
    public_restricted: bool = True,
) -> dict[str, Any] | None:
    context_n = max(0, min(int(context_n), 15))
    con = _ro_con()
    try:
        cur, row = kledger.record(con, record_id)
        if not row:
            ov_rec = overlay.get_overlay_record(record_id, context_n=0 if public_restricted else context_n)
            if ov_rec:
                is_ov_res = rights.is_restricted(ov_rec.get("source_id"), ov_rec.get("work_id"))
                if not is_ov_res and public_restricted and context_n > 0:
                    ov_rec = overlay.get_overlay_record(record_id, context_n=context_n) or ov_rec
                # Re-evaluate scan-crop availability for reocr_ia / open_press / open_chronicles PDFs
                ocon_crop = overlay.connect(create=False)
                if ocon_crop is not None:
                    try:
                        raw_ov = ocon_crop.execute("SELECT * FROM records WHERE record_id = ?", (ov_rec["record_id"],)).fetchone()
                        if raw_ov:
                            raw_ov_d = dict(raw_ov)
                            ov_pdf, ov_pidx = _resolve_pdf_page_source(raw_ov_d)
                            ov_can_crop, _ = can_serve_scan_crop(raw_ov_d)
                            ov_rec["has_pdf_scan"] = ov_pdf is not None and ov_pidx is not None
                            ov_rec["has_public_scan_crop"] = ov_can_crop
                    finally:
                        ocon_crop.close()
                lay = kmf.layers_for(ov_rec["record_id"], ov_rec.get("work_id"), ov_rec.get("source_id"))
                if lay:
                    ov_rec["manifest_layers"] = lay.as_dict()
                    ov_rec["tier"] = lay.tier
                if pcon is not None:
                    ov_rec["settled_facts"] = get_settled_facts_for(
                        pcon,
                        work_ids=[ov_rec["work_id"]] if ov_rec.get("work_id") else [],
                        source_ids=[ov_rec["source_id"]] if ov_rec.get("source_id") else [],
                        lemmas=[lemma] if lemma else [],
                        record_ids=[ov_rec["record_id"]],
                    )
                ov_warns = build_ocr_coverage_warnings(work_id=ov_rec.get("work_id"), source_id=ov_rec.get("source_id"), max_warnings=1)
                if ov_warns:
                    ov_rec["ocr_coverage_warning"] = ov_warns[0]
                if ov_rec.get("source_id") == "starling_db":
                    ov_rec["verification_note"] = (
                        "StarLing entries can conflate distinct roots or cite unverified daughter forms; "
                        "cross-check against Clauson EDPT (clauson_edpt_1972) and primary corpus texts."
                    )
                ov_rec["rights_tier"] = rights.rights_tier(ov_rec.get("source_id"), ov_rec.get("work_id"))
                if public_restricted and is_ov_res:
                    return rights.redact_record_for_public(ov_rec, focus=lemma)
            return ov_rec
        row = kmf.corrected(row)
        is_base_res = rights.is_restricted(row.get("source_id"), row.get("work_id"))
        eff_ctx_n = 0 if (public_restricted and is_base_res) else context_n
        ref_str, ref_known = kledger.reference(con, row)
        tier, tier_known = kledger.tier_of(row)
        reading = kledger.reading_of(row)
        ev_date = kledger.evidence_date(row)
        lay = kmf.layers_for(cur, row.get("work_id"), row.get("source_id"))
        if lay:
            tier = lay.tier
            tier_known = True
        ctx = kledger.context_rows(con, row, n=eff_ctx_n) if eff_ctx_n > 0 else []
        work_row = None
        if row.get("work_id"):
            wr = con.execute("SELECT * FROM works WHERE work_id = ?", (row["work_id"],)).fetchone()
            if wr:
                work_row = kmf.corrected(dict(wr))
        enc = legacy_font.is_encoded(row.get("extra"))
        fields: dict[str, str] = {}
        decoded_fields: dict[str, str] = {}
        for f in kledger.FIELDS:
            val = row.get(f)
            if val:
                fields[f] = val
                if enc:
                    decoded_fields[f] = decode_display_text(row, val)
        signs = None
        if font_typed.is_typed(row.get("script"), row.get("original_script")) and row.get("original_script"):
            found = font_typed.signs(con, cur, row["original_script"])
            signs = {"state": ("converted" if found.sure else "doubtful") if found else "unreadable"}
            decoded_fields = {**fields, **decoded_fields}
            decoded_fields.pop("original_script")
            if found:
                decoded_fields["original_script"] = found.text
        if ctx:
            _typed_context(con, ctx)
        for c_item in ctx:
            if enc and c_item.get("t"):
                c_item["t_decoded"] = decode_display_text(row, c_item["t"])
        pdf, page_idx = kledger.page_source(row)
        can_crop, _ = can_serve_scan_crop(row)
        facts = get_settled_facts_for(
            pcon,
            work_ids=[row.get("work_id")] if row.get("work_id") else [],
            source_ids=[row.get("source_id")] if row.get("source_id") else [],
            lemmas=[lemma] if lemma else [],
            record_ids=[cur],
        )
        ocr_warns = build_ocr_coverage_warnings(work_id=row.get("work_id"), source_id=row.get("source_id"), max_warnings=1)
        out_rec: dict[str, Any] = {
            "record_id": cur,
            "requested_id": record_id,
            "source_id": row.get("source_id"),
            "work_id": row.get("work_id"),
            "work_title": (work_row or {}).get("title"),
            "unit_type": row.get("unit_type"),
            "locator": row.get("locator"),
            "seq": row.get("seq"),
            "edition": row.get("edition"),
            "language": row.get("language"),
            "period": row.get("period"),
            "script": row.get("script"),
            "date_text": blocked_sources.drop_remarks(row.get("date_text")),
            "date_from": row.get("date_from"),
            "date_to": row.get("date_to"),
            "date_basis": row.get("date_basis"),
            "reference": ref_str,
            "reference_registered": ref_known,
            "tier": tier,
            "tier_registered": tier_known,
            "reading_type": reading,
            "evidence_date": ev_date,
            "font_encoded": bool(enc or signs),
            "fields": fields,
            "decoded_fields": decoded_fields,
            "translation_lang": row.get("translation_lang"),
            "manifest_layers": lay.as_dict() if lay else None,
            "context": ctx,
            "has_pdf_scan": pdf is not None and page_idx is not None,
            "has_public_scan_crop": can_crop,
            "in_overlay": False,
            "rights_tier": "restricted" if is_base_res else "open",
            "settled_facts": facts,
        }
        if signs:
            out_rec["signs"] = signs
        if ocr_warns:
            out_rec["ocr_coverage_warning"] = ocr_warns[0]
        if public_restricted and is_base_res:
            return rights.redact_record_for_public(out_rec, focus=lemma)
        return out_rec
    finally:
        con.close()


def work_exists(work_id: str) -> bool:
    """Whether the base corpus or the overlay has this work."""
    for con in (_ro_con(), overlay.connect(create=False)):
        if con is None:
            continue
        try:
            if con.execute("SELECT 1 FROM works WHERE work_id = ? UNION ALL SELECT 1 FROM records WHERE work_id = ? LIMIT 1",
                           (work_id, work_id)).fetchone():
                return True
        finally:
            con.close()
    return False


def get_reading_rows(record_ids: list[str]) -> dict[str, dict[str, Any]]:
    """{record_id: {"row", "fields", "decoded_fields"}} for many records, in one query per database.

    The text part of get_record, without context, facts, warnings and scan checks (use can_serve_scan_crop(row))."""
    ids = list(dict.fromkeys(record_ids))
    rows: dict[str, dict[str, Any]] = {}

    def _load(con: sqlite3.Connection) -> None:
        todo = [r for r in ids if r not in rows]
        for i in range(0, len(todo), 400):
            part = todo[i : i + 400]
            for r in con.execute(f"SELECT * FROM records WHERE record_id IN ({','.join('?' * len(part))})", part):
                rows.setdefault(r["record_id"], dict(r))

    con = _ro_con()
    try:
        _load(con)
        for rid in [r for r in ids if r not in rows]:       # ids renamed by a re-parse
            cur, row = kledger.record(con, rid)
            if cur:
                rows[rid] = row
    finally:
        con.close()
    if len(rows) < len(ids):
        ocon = overlay.connect(create=False)
        if ocon is not None:
            try:
                _load(ocon)
            finally:
                ocon.close()

    out: dict[str, dict[str, Any]] = {}
    for rid, row in rows.items():
        fields = {f: row[f] for f in kledger.FIELDS if row.get(f)}
        enc = legacy_font.is_encoded(row.get("extra"))
        out[rid] = {
            "row": row,
            "fields": fields,
            "decoded_fields": {f: decode_display_text(row, v) for f, v in fields.items()} if enc else {},
        }
    return out


def get_records_batch(
    record_ids: list[str],
    *,
    context_n: int = 2,
    pcon: sqlite3.Connection | None = None,
    public_restricted: bool = True,
) -> dict[str, Any]:
    """Fetch up to 15 records in a single call to eliminate multi-witness round-trips."""
    clean_ids = [str(r).strip() for r in record_ids if r and str(r).strip()][:15]
    records: list[dict[str, Any]] = []
    missing: list[str] = []
    for rid in clean_ids:
        rec = get_record(rid, context_n=context_n, pcon=pcon, public_restricted=public_restricted)
        if rec:
            records.append(rec)
        else:
            missing.append(rid)
    return {"records": records, "count": len(records), "missing": missing}


def cut_quote(
    record_id: str,
    needle: str,
    *,
    field: str | None = None,
    scan: str | None = None,
    public_restricted: bool = True,
) -> dict[str, Any]:
    """Deterministically cut a quote from corpus.sqlite or overlay.sqlite, with decoded-legacy fallback."""
    if not record_id or not needle or not needle.strip():
        raise ValueError("record_id and non-empty needle are required")
    con = _ro_con()
    try:
        cur, row = kledger.record(con, record_id)
        if not row:
            ov = overlay.get_overlay_record(record_id, context_n=0)
            if not ov:
                raise ValueError(f"record not found: {record_id!r}")
            ov_lay = kmf.layers_for(ov["record_id"], ov.get("work_id"), ov.get("source_id"))
            ov_tier = ov_lay.tier if ov_lay else ov["tier"]
            fields = [field] if field else list(ov["fields"].keys())
            for f in fields:
                text = ov["fields"].get(f) or ""
                spans = kledger.find(text, needle)
                if spans:
                    a, b = spans[0]
                    quote = text[a:b]
                    max_q = rights.limits()["public_quote_max_chars"]
                    if public_restricted and rights.is_restricted(ov.get("source_id"), ov.get("work_id")) and len(quote) > max_q:
                        raise PermissionError(
                            f"restricted_quote_too_long: quotes from restricted work {ov.get('work_id')} are capped at {max_q} characters"
                        )
                    return {
                        "record_id": ov["record_id"],
                        "field": f,
                        "start": a,
                        "end": b,
                        "quote": quote,
                        "quote_sha256": hashlib.sha256(quote.encode("utf-8")).hexdigest()[:16],
                        "tier": ov_tier,
                        "reading_type": ov["reading_type"],
                        "date": ov["evidence_date"],
                        "role": "supports",
                        "matched_via": "overlay",
                        "reference": ov["reference"],
                        "work_id": ov["work_id"],
                        "source_id": ov["source_id"],
                        "unit_type": ov["unit_type"],
                    }
            raise ValueError(f"{needle!r} is not in overlay record {record_id!r}")
        try:
            ev, _ = kledger.evidence(con, cur, needle, field=field, scan=scan)
            ev["quote_sha256"] = hashlib.sha256(ev["quote"].encode("utf-8")).hexdigest()[:16]
            ev["matched_via"] = "raw"
        except SystemExit as raw_err:
            # If the record uses a legacy font encoding, also try matching against decoded text
            enc = legacy_font.is_encoded(row.get("extra"))
            if not enc:
                raise ValueError(str(raw_err)) from raw_err
            fields = [field] if field else [f for f in kledger.FIELDS if row.get(f)]
            matched = None
            for f in fields:
                dec = decode_display_text(row, row.get(f))
                spans = kledger.find(dec, needle)
                if spans:
                    a, b = spans[0]
                    quote = dec[a:b]
                    matched = {
                        "record_id": cur,
                        "field": f,
                        "start": a,
                        "end": b,
                        "quote": quote,
                        "quote_sha256": hashlib.sha256(quote.encode("utf-8")).hexdigest()[:16],
                        "tier": kledger.tier_of(row)[0],
                        "reading_type": kledger.reading_of(row),
                        "date": kledger.evidence_date(row),
                        "role": "supports",
                        "matched_via": f"decoded:{enc}",
                    }
                    lay = kmf.layers_for(cur, row.get("work_id"), row.get("source_id"))
                    if lay:
                        matched["layers"] = {
                            "manifest": lay.manifest_id,
                            "zone": lay.role,
                            "composed": lay.composed,
                            "copied": lay.copied,
                            "published": lay.published,
                        }
                        if lay.flags:
                            matched["date_flags"] = lay.flags
                    break
            if not matched:
                raise ValueError(str(raw_err)) from raw_err
            ev = matched
        base_lay = kmf.layers_for(cur, row.get("work_id"), row.get("source_id"))
        if base_lay:
            ev["tier"] = base_lay.tier
        ref_str, _ = kledger.reference(con, row)
        ev["reference"] = ref_str
        ev["work_id"] = row.get("work_id")
        ev["source_id"] = row.get("source_id")
        ev["unit_type"] = row.get("unit_type")
        max_q = rights.limits()["public_quote_max_chars"]
        if public_restricted and rights.is_restricted(ev.get("source_id"), ev.get("work_id")) and len(ev.get("quote") or "") > max_q:
            raise PermissionError(
                f"restricted_quote_too_long: quotes from restricted work {ev.get('work_id')} are capped at {max_q} characters"
            )
        return ev
    finally:
        con.close()


_ARAB_PERS_CONS = str.maketrans({
    "ب": "b", "پ": "p", "ت": "t", "ث": "s", "ج": "c", "چ": "c", "ح": "h", "خ": "h",
    "د": "d", "ذ": "z", "ر": "r", "ز": "z", "ژ": "j", "س": "s", "ش": "s", "ص": "s",
    "ض": "z", "ط": "t", "ظ": "z", "ع": "", "غ": "g", "ف": "f", "ق": "k", "ك": "k",
    "ک": "k", "گ": "g", "ل": "l", "م": "m", "ن": "n", "ه": "h", "ة": "t", "و": "v",
    "ي": "y", "ی": "y", "ى": "y", "ا": "", "أ": "", "إ": "", "آ": "", "ء": "",
})


def _consonant_skeleton(text: str | None) -> str:
    """Fold Latin OR Arabic/Persian script to consonant skeleton for OCR-tolerant & Semitic/Turkic matching."""
    if not text:
        return ""
    # Fold Arabic/Persian letters to Latin consonant approximations first (so Lane/Steingass match!)
    if re.search(r"[\u0600-\u06ff]", text):
        # Strip harakat/tatweel then map consonants
        ar = re.sub(r"[\u064b-\u065f\u0670\u0640]", "", text)
        mapped = ar.translate(_ARAB_PERS_CONS)
        sk = re.sub(r"[^a-z]", "", mapped.lower())
        cons = re.sub(r"[aeiouy]", "", sk)
        return re.sub(r"(.)\1+", r"\1", cons)
    sk = ksearch.skeleton(text)
    sk = re.sub(r"[^a-z]", "", sk)
    cons = re.sub(r"[aeiouy]", "", sk)
    return re.sub(r"(.)\1+", r"\1", cons)


def _trigrams(s: str) -> set[str]:
    pad = f"  {s} "
    return {pad[i : i + 3] for i in range(max(0, len(pad) - 2))}


REGEX_FIELD_TIMEOUT_S = 0.5     # one text
REGEX_TOTAL_TIMEOUT_S = 8.0     # one request
MAX_PATTERN = 300


class RegexBudgetSpent(Exception):
    """A request used up REGEX_TOTAL_TIMEOUT_S."""


class BoundedRegex:
    """A user's pattern that cannot hold the server: `regex` stops a match at its timeout and lets go of the GIL.

    `skipped` counts the texts given up on. They were not searched, so the answer must say it is incomplete."""

    def __init__(self, pattern: regex.Pattern[str], shares_with: BoundedRegex | None = None) -> None:
        self._rx = pattern
        self._clock = shares_with or self           # two patterns of one request use up one time allowance
        self._spent = 0.0
        self.allowance = REGEX_TOTAL_TIMEOUT_S
        self.skipped = 0

    def search(self, text: str) -> regex.Match[str] | None:
        left = self._clock.allowance - self._clock._spent
        if left <= 0:
            raise RegexBudgetSpent
        t0 = time.perf_counter()
        try:
            return self._rx.search(text, timeout=min(left, REGEX_FIELD_TIMEOUT_S))
        except TimeoutError:
            self._clock.skipped += 1
            return None
        finally:
            self._clock._spent += time.perf_counter() - t0


def _validate_safe_regex(pattern: str) -> BoundedRegex:
    if not pattern or len(pattern) > MAX_PATTERN:
        raise ValueError(f"regex pattern must be 1..{MAX_PATTERN} characters")
    # The clearest catastrophic patterns (nested quantifiers) are refused at once; the timeout deals with the rest.
    if re.search(r"\([^)]*[+*][^)]*\)[+*?{]", pattern):
        raise ValueError("nested quantifier regex rejected for safety; simplify your pattern")
    try:
        return BoundedRegex(regex.compile(pattern, regex.IGNORECASE | regex.UNICODE))
    except regex.error as exc:
        raise ValueError(f"invalid regex: {exc}") from exc


def _compute_corpus_shape() -> list[dict[str, Any]]:
    con = _ro_con()
    try:
        rows = con.execute(
            "SELECT source_id, work_id, language, unit_type, script, count(*) AS n FROM records GROUP BY work_id, language, unit_type, script"
        ).fetchall()
    finally:
        con.close()
    records: dict[str, int] = {}
    works: dict[str, set[str]] = {}
    for r in rows:
        b = ktimeline.bucket(r["source_id"], r["work_id"], r["language"], r["unit_type"], r["script"])
        records[b] = records.get(b, 0) + r["n"]
        works.setdefault(b, set()).add(r["work_id"])
    order = [*kmf.BUCKETS, ktimeline.OTHER]
    return [{"bucket": b, "records": records[b], "works": len(works[b])} for b in order if b in records]


_shape_lock = threading.Lock()


def _shape_key(key: Any) -> tuple[str, ...]:
    """A saved key with its time in whole seconds: a copy of the corpus on another machine may have lost the rest."""
    name, _, ns = str(key or "").rpartition(":")
    return (name, ns[:-9]) if name and ns.isdigit() else ()


def corpus_shape() -> dict[str, Any]:
    """How many base-corpus records and works fall in each timeline period (by source, work and language).

    Counting is a full scan of the records table (15 s, or minutes on a busy server), so the result is kept on disk next to
    the other derived files and counted again only when corpus.sqlite itself changes; one count at a time, however many ask."""
    with _shape_lock:
        return _corpus_shape()


@functools.lru_cache(maxsize=1)
def _corpus_shape() -> dict[str, Any]:
    db_file = Path(kdb._db_path())
    st = db_file.stat()
    key = f"{db_file.name}:{st.st_size}:{st.st_mtime_ns}"
    cache = db_file.parent / "derived" / "corpus_shape.json"
    try:
        saved = json.loads(cache.read_text(encoding="utf-8"))
        if _shape_key(saved.get("key")) == _shape_key(key):
            return saved["shape"]
    except (OSError, ValueError, KeyError, AttributeError):
        pass
    buckets = _compute_corpus_shape()
    shape = {"records": sum(b["records"] for b in buckets), "buckets": buckets}
    fresh = cache.with_name(f".{cache.name}.{os.getpid()}")
    try:
        cache.parent.mkdir(parents=True, exist_ok=True)
        fresh.write_text(json.dumps({"key": key, "shape": shape}, ensure_ascii=False), encoding="utf-8")
        fresh.replace(cache)        # the old file may belong to whoever copied the corpus here
    except OSError:
        pass  # a read-only deployment still serves the count, it just recounts after a restart
    return shape


# ------------------------------------------------------------------ per-work downloads
DOWNLOAD_FORMATS = {"txt": "text/plain; charset=utf-8", "jsonl": "application/x-ndjson"}
_DOWNLOAD_TEXT_FIELDS = (
    "headword", "original_script", "transliteration", "transcription",
    "translation", "gloss", "etymology", "body",
)
_DOWNLOAD_META_FIELDS = ("record_id", "locator", "seq", "unit_type", "date_from", "date_to", "date_basis")


def _download_blocked_sources() -> frozenset[str]:
    # Unified single source of truth from corpus/curation/rights_tiers.yaml.
    return rights.restricted_sources()


def _first_http_url(*candidates: Any) -> str | None:
    for raw in candidates:
        val = str(raw or "").strip()
        if val.startswith(("http://", "https://")) and " " not in val:
            return val
    return None


def _find_work(work_id: str) -> tuple[dict[str, Any] | None, bool]:
    """Return (work row, in_overlay) for a work in the base corpus or the live overlay."""
    wid = (work_id or "").strip()
    if not wid:
        return None, False
    con = _ro_con()
    try:
        row = con.execute("SELECT * FROM works WHERE work_id = ?", (wid,)).fetchone()
        if row:
            return kmf.corrected(dict(row)), False
    finally:
        con.close()
    ov = overlay.connect(create=False)
    if ov is None:
        return None, False
    try:
        row = ov.execute("SELECT * FROM works WHERE work_id = ?", (wid,)).fetchone()
        return (dict(row), True) if row else (None, False)
    finally:
        ov.close()


def scope_title(scope_type: str, scope_key: str) -> str:
    """The title of the work a pitfall is about (given the work or one of its records), or "" when the corpus has no such work."""
    wid = (scope_key or "").strip()
    if scope_type == "record":
        wid = (get_record(wid, context_n=0) or {}).get("work_id") or ""
    elif scope_type != "work":
        return ""
    work, _ = _find_work(wid)
    return (work or {}).get("title") or ""


def work_download_info(*, work_id: str | None = None, record_id: str | None = None) -> dict[str, Any]:
    """Describe what can be downloaded for one work, found by its ID or by any of its records."""
    wid = (work_id or "").strip()
    if not wid and record_id:
        rec = get_record(record_id.strip(), context_n=0)
        if not rec:
            raise LookupError(f"Unknown record: {record_id}")
        wid = rec.get("work_id") or ""
    work, in_ov = _find_work(wid)
    if not work:
        raise LookupError(f"Unknown work: {wid or work_id or record_id}")
    src_id = work.get("source_id") or ""
    con = overlay.connect(create=False) if in_ov else _ro_con()
    try:
        n_records = con.execute("SELECT COUNT(*) FROM records WHERE work_id = ?", (wid,)).fetchone()[0]
        src = con.execute("SELECT name, url, licence FROM sources WHERE source_id = ?", (src_id,)).fetchone()
        rec_url = con.execute(
            "SELECT url FROM records WHERE work_id = ? AND url IS NOT NULL AND url != '' LIMIT 1", (wid,)
        ).fetchone()
    finally:
        con.close()
    blocked = rights.is_restricted(src_id, wid)
    licence_str = rights.licence_summary(src["licence"] if src else None, src_id)
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", wid).strip("_")[:80] or "work"
    return {
        "work_id": wid,
        "source_id": src_id,
        "source_name": src["name"] if src else None,
        "licence": licence_str,
        "rights_tier": rights.rights_tier(src_id, wid),
        "title": work.get("title"),
        "language": work.get("language"),
        "date_from": work.get("date_from"),
        "date_to": work.get("date_to"),
        "records": int(n_records or 0),
        "in_overlay": in_ov,
        "downloadable": not blocked and bool(n_records),
        "blocked_reason": (
            "This edition belongs to a foreign publisher. It can be searched and quoted here, "
            "but it is not offered as a bulk download."
        ) if blocked else None,
        "original_url": _first_http_url(work.get("url"), rec_url[0] if rec_url else None, src["url"] if src else None),
        "filename_stem": stem,
    }


def _download_line_text(row: dict[str, Any], in_ov: bool, con: sqlite3.Connection) -> dict[str, str]:
    out: dict[str, str] = {}
    if font_typed.is_typed(row.get("script"), row.get("original_script")):
        signs = font_typed.signs(con, row["record_id"], row.get("original_script"))
        row = {**row, "original_script": signs.text if signs else None}
    for field in _DOWNLOAD_TEXT_FIELDS:
        val = row.get(field)
        if not val:
            continue
        txt = str(val) if in_ov else decode_display_text(row, str(val))
        txt = txt.strip()
        if txt:
            out[field] = txt
    return out


def iter_work_download(work_id: str, fmt: str = "txt"):
    """Yield one work's lines as a plain-text or JSON Lines file, in reading order."""
    if fmt not in DOWNLOAD_FORMATS:
        raise ValueError(f"format must be one of {sorted(DOWNLOAD_FORMATS)}")
    info = work_download_info(work_id=work_id)
    if not info["downloadable"]:
        raise PermissionError(info["blocked_reason"] or "This work has no lines to download.")
    in_ov = info["in_overlay"]

    def _gen():
        if fmt == "txt":
            head = [
                f"# {info['title'] or info['work_id']}",
                f"# Work ID: {info['work_id']}",
                f"# Source: {info['source_name'] or info['source_id']}",
                f"# Licence: {info.get('licence') or 'See Kam source metadata'}",
            ]
            if info["original_url"]:
                head.append(f"# Original: {info['original_url']}")
            head += [
                f"# Lines: {info['records']}",
                "# From the Kam corpus. Each line starts with its record ID; cite lines by that ID.",
                "",
                "",
            ]
            yield "\n".join(head).encode("utf-8")
        con = overlay.connect(create=False) if in_ov else _ro_con()
        try:
            cur = con.execute("SELECT * FROM records WHERE work_id = ? ORDER BY seq, rowid", (info["work_id"],))
            while True:
                rows = cur.fetchmany(2000)
                if not rows:
                    break
                chunk: list[str] = []
                for raw in rows:
                    row = dict(raw)
                    if in_ov and "extra" not in row:
                        row["extra"] = row.get("extra_json")
                    texts = _download_line_text(row, in_ov, con)
                    if fmt == "jsonl":
                        obj = {k: row.get(k) for k in _DOWNLOAD_META_FIELDS if row.get(k) not in (None, "")}
                        obj.update(texts)
                        # escape the Unicode line breaks json.dumps leaves raw, so one record is one line for every reader
                        line = json.dumps(obj, ensure_ascii=False)
                        chunk.append(line.replace("\u2028", "\\u2028").replace("\u2029", "\\u2029").replace("\x85", "\\u0085"))
                    else:
                        seen: list[str] = []
                        for val in texts.values():
                            flat = " ".join(val.split())
                            if flat and flat not in seen:
                                seen.append(flat)
                        chunk.append(f"{row.get('record_id')}\t{' | '.join(seen)}")
                yield ("\n".join(chunk) + "\n").encode("utf-8")
        finally:
            con.close()

    return info, _gen()


def list_sources(
    *,
    query: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> dict[str, Any]:
    """List distinct sources (base corpus + live overlay) with work counts, never truncated by bitig/turkicacademy works."""
    limit = max(1, min(int(limit), 200))
    offset = max(0, int(offset))
    items: list[dict[str, Any]] = []
    con = _ro_con()
    try:
        rows = con.execute(
            """SELECT s.source_id, s.name, s.licence,
                      (SELECT count(*) FROM works w WHERE w.source_id = s.source_id) AS work_count,
                      (SELECT min(w.date_from) FROM works w WHERE w.source_id = s.source_id AND w.date_from IS NOT NULL) AS earliest_year
               FROM sources s
               ORDER BY s.source_id ASC"""
        ).fetchall()
        for r in rows:
            d = dict(r)
            d["name"], d["licence"] = rights.public_label(d["name"]), rights.public_label(d["licence"])
            d["in_overlay"] = False
            d["rights_tier"] = rights.rights_tier(d["source_id"])
            d["scan_crops_allowed"] = (d["source_id"] in CLEARED_CROP_SOURCES) and not rights.is_crop_blocked(d["source_id"])[0]
            items.append(d)
    finally:
        con.close()

    ocon = overlay.connect(create=False)
    if ocon is not None:
        try:
            for r in ocon.execute(
                """SELECT s.source_id, s.name, s.licence,
                          (SELECT count(*) FROM works w WHERE w.source_id = s.source_id) AS work_count,
                          (SELECT min(w.date_from) FROM works w WHERE w.source_id = s.source_id AND w.date_from IS NOT NULL) AS earliest_year
                   FROM sources s
                   ORDER BY s.source_id ASC"""
            ):
                d = dict(r)
                d["name"], d["licence"] = rights.public_label(d["name"]), rights.public_label(d["licence"])
                d["in_overlay"] = True
                d["rights_tier"] = rights.rights_tier(d["source_id"])
                d["scan_crops_allowed"] = (d["source_id"] in CLEARED_CROP_SOURCES) and not rights.is_crop_blocked(d["source_id"])[0]
                items.append(d)
        finally:
            ocon.close()

    if query and query.strip():
        qlow = query.strip().lower()
        items = [x for x in items if qlow in (x["source_id"] or "").lower() or qlow in (x.get("name") or "").lower()]
    total = len(items)
    page_items = items[offset : offset + limit]
    return {"sources": page_items, "count": len(page_items), "total": total, "offset": offset}


def list_works(
    *,
    query: str | None = None,
    source_id: str | None = None,
    language: str | None = None,
    dated_only: bool = False,
    limit: int = 40,
    offset: int = 0,
) -> dict[str, Any]:
    """List works across immutable base corpus.sqlite and live overlay.sqlite."""
    limit = max(1, min(int(limit), 100))
    offset = max(0, int(offset))
    reg_wids = set()
    for m in kmf.registry()["all"]:
        ap = m.data.get("applies_to") or {}
        for wid in ap.get("work_ids") or []:
            reg_wids.add(wid)

    def plain(text: str | None) -> str:
        letters = unicodedata.normalize("NFKD", overlay.fold_turkic(text or ""))
        return "".join(ch for ch in letters if not unicodedata.combining(ch))

    wanted = plain(query).split()
    items: list[dict[str, Any]] = []
    con = _ro_con()
    con.create_function("has_words", 1, lambda t: all(w in t for t in [plain(t)] for w in wanted), deterministic=True)
    try:
        where = ["1=1"]
        args: list[Any] = []
        if source_id:
            where.append("w.source_id = ?")
            args.append(source_id.strip())
        if language:
            where.append("lower(coalesce(w.language, '')) LIKE ?")
            args.append(f"%{language.strip().lower()}%")
        if dated_only:
            where.append("(w.date_from IS NOT NULL OR w.date_to IS NOT NULL)")
        if query and query.strip():
            where.append("has_words(coalesce(w.title,'') || ' ' || w.work_id || ' ' || coalesce(w.alt_names,'') || ' ' || coalesce(w.period,''))")
        rows = con.execute(
            f"""SELECT w.work_id, w.source_id, w.title, w.language, w.period, w.script,
                       w.date_from, w.date_to, w.date_text
                FROM works w
                WHERE {' AND '.join(where)}
                ORDER BY CASE WHEN w.date_from IS NULL THEN 1 ELSE 0 END, w.date_from ASC, w.work_id ASC
                LIMIT ?""",
            args + [offset + limit],
        ).fetchall()
        for r in rows:
            d = kmf.corrected(dict(r))
            d["has_manifest"] = d["work_id"] in reg_wids
            d["date_text"] = blocked_sources.drop_remarks(d["date_text"])
            d["rights_tier"] = rights.rights_tier(d["source_id"], d["work_id"])
            d["scan_crops_allowed"] = (d["source_id"] in CLEARED_CROP_SOURCES) and not rights.is_crop_blocked(d["source_id"], d["work_id"])[0]
            d["in_overlay"] = False
            items.append(d)
    finally:
        con.close()

    # Include live overlay works too
    ocon = overlay.connect(create=False)
    if ocon is not None:
        try:
            owhere = ["1=1"]
            oargs: list[Any] = []
            if source_id:
                owhere.append("source_id = ?")
                oargs.append(source_id.strip())
            if language:
                owhere.append("lower(coalesce(language, '')) LIKE ?")
                oargs.append(f"%{language.strip().lower()}%")
            if dated_only:
                owhere.append("(date_from IS NOT NULL OR date_to IS NOT NULL)")
            if query and query.strip():
                ocon.create_function(
                    "has_words", 1, lambda t: all(w in t for t in [plain(t)] for w in wanted), deterministic=True)
                owhere.append("has_words(coalesce(title,'') || ' ' || work_id || ' ' || coalesce(period,''))")
            for r in ocon.execute(
                f"""SELECT work_id, source_id, title, language, period, script, date_from, date_to, date_text
                    FROM works WHERE {' AND '.join(owhere)}
                    ORDER BY date_from IS NULL, date_from, work_id LIMIT ?""",
                oargs + [offset + limit],
            ):
                d = dict(r)
                d["has_manifest"] = d["work_id"] in reg_wids
                d["date_text"] = blocked_sources.drop_remarks(d["date_text"])
                d["rights_tier"] = rights.rights_tier(d["source_id"], d["work_id"])
                d["scan_crops_allowed"] = (d["source_id"] in CLEARED_CROP_SOURCES) and not rights.is_crop_blocked(d["source_id"], d["work_id"])[0]
                d["in_overlay"] = True
                items.append(d)
        finally:
            ocon.close()

    items.sort(key=lambda d: (d["date_from"] is None, d["date_from"] or 0, d["work_id"]))
    page = items[offset: offset + limit]
    if not page and offset == 0 and any(len(w) > 5 for w in wanted):        # Kâşgarî, Kaşgarlı: try without the ending
        shorter = " ".join(w[:-2] if len(w) > 6 else w[:-1] if len(w) > 5 else w for w in wanted)
        return list_works(query=shorter, source_id=source_id, language=language, dated_only=dated_only, limit=limit)
    return {"works": page, "count": len(page), "offset": offset}


def browse_work(
    work_id: str,
    *,
    seq_start: int | None = None,
    headword_near: str | None = None,
    limit: int = 15,
    public_restricted: bool = True,
) -> dict[str, Any]:
    """Flip sequentially through pages/lines of a work OR jump to an alphabetical headword neighborhood."""
    limit = max(1, min(int(limit), 40))
    wid = work_id.strip()

    def _format_row(row: dict[str, Any], in_ov: bool, *, max_preview: int = 260) -> dict[str, Any]:
        enc = legacy_font.is_encoded(row.get("extra") or row.get("extra_json"))
        original = row.get("original_script")
        if original and font_typed.is_typed(row.get("script"), original):
            signs = font_typed.signs(con, row["record_id"], original)
            original = signs.text if signs else None
        raw_txt = (
            row.get("transliteration")
            or row.get("transcription")
            or original
            or row.get("gloss")
            or row.get("body")
            or ""
        )
        txt = decode_display_text(row, raw_txt) if (enc and not in_ov) else raw_txt
        can_crop, _ = can_serve_scan_crop(row)
        preview_txt, _ = rights.clamp_text(txt.strip(), max_preview)
        return {
            "record_id": row["record_id"],
            "seq": row.get("seq"),
            "locator": row.get("locator"),
            "unit_type": row.get("unit_type"),
            "headword": row.get("headword"),
            "date_from": row.get("date_from"),
            "date_to": row.get("date_to"),
            "context": preview_txt,
            "preview": preview_txt,
            "has_public_scan_crop": can_crop,
            "in_overlay": in_ov,
        }

    def _browse_page_index_fallback(
        db_con: sqlite3.Connection,
        target_wid: str,
        hw_query: str,
        max_rows: int,
        in_ov: bool,
    ) -> tuple[list[Any], str, dict[str, Any]] | None:
        """Fallback for page-scanned dictionaries (headword IS NULL) using dict_page_index.json."""
        idx_res = kdict_index.lookup_dictionary_pages(target_wid, hw_query, window_radius=2)
        if not idx_res:
            return None
        status = idx_res.get("status")
        if status != "ok":
            return [], f"alphabetical_page_index_{status}", idx_res

        collected: list[Any] = []
        seen_rids: set[str] = set()
        # Cap to top 2 candidate windows (e.g. back/front vowel Arabic initials ق/ک) so output stays compact
        for win in (idx_res.get("windows") or [])[:2]:
            s_lo = int(win["seq_start"])
            s_hi = int(win["seq_end"])
            rp = win.get("raw_path")
            if rp and not in_ov:
                w_rows = db_con.execute(
                    """SELECT * FROM records
                       WHERE work_id = ? AND raw_path = ?
                         AND CAST(seq AS INTEGER) >= ? AND CAST(seq AS INTEGER) <= ?
                       ORDER BY CAST(seq AS INTEGER) ASC, record_id ASC LIMIT ?""",
                    (target_wid, rp, s_lo, s_hi, max_rows),
                ).fetchall()
            elif in_ov:
                w_rows = db_con.execute(
                    """SELECT * FROM records
                       WHERE work_id = ? AND coalesce(seq, 0) >= ? AND coalesce(seq, 0) <= ?
                       ORDER BY seq ASC, record_id ASC LIMIT ?""",
                    (target_wid, s_lo, s_hi, max_rows),
                ).fetchall()
            else:
                w_rows = db_con.execute(
                    """SELECT * FROM records
                       WHERE work_id = ? AND CAST(seq AS INTEGER) >= ? AND CAST(seq AS INTEGER) <= ?
                       ORDER BY CAST(seq AS INTEGER) ASC, record_id ASC LIMIT ?""",
                    (target_wid, s_lo, s_hi, max_rows),
                ).fetchall()
            for r in w_rows:
                rid = r["record_id"]
                if rid in seen_rids:
                    continue
                seen_rids.add(rid)
                collected.append(r)
                if len(collected) >= max_rows:
                    break
            if len(collected) >= max_rows:
                break
        return collected, "alphabetical_page_index", idx_res

    # Check base corpus first, then overlay
    con = _ro_con()
    try:
        wrow = con.execute("SELECT * FROM works WHERE work_id = ?", (wid,)).fetchone()
        if wrow:
            wrow = kmf.corrected(dict(wrow))
            is_res = rights.is_restricted(wrow["source_id"], wid)
            if is_res:
                if public_restricted and not (headword_near and headword_near.strip()):
                    raise PermissionError(
                        f"restricted_work_browse_disabled: sequential browsing of restricted work {wid} "
                        "is disabled for unauthenticated callers; use headword_near or search."
                    )
                limit = min(
                    limit,
                    rights.limits()["public_browse_max_rows"] if public_restricted else rights.limits()["agent_restricted_browse_max_rows"],
                )
            max_prev = rights.limits()["public_browse_preview_max_chars"] if (is_res and public_restricted) else 260
            page_index_meta: dict[str, Any] | None = None
            if headword_near and headword_near.strip():
                hw = headword_near.strip()
                # Check if work uses structured headwords at all
                sample_hw = con.execute(
                    "SELECT headword FROM records WHERE work_id = ? AND headword IS NOT NULL AND headword != '' LIMIT 1",
                    (wid,),
                ).fetchone()
                if not sample_hw:
                    fb = _browse_page_index_fallback(con, wid, hw, limit, False)
                    if fb is not None:
                        rows, mode, page_index_meta = fb
                    else:
                        rows = []
                        mode = "headword_near"
                else:
                    non_latin_hw = bool(re.search(r"[\u0600-\u06ff\u0530-\u058f\u0370-\u03ff]", sample_hw["headword"] or ""))
                    ascii_query = bool(re.fullmatch(r"[A-Za-z0-9\s\-']+", hw))
                    if non_latin_hw and ascii_query:
                        # Match Latin transliteration / gloss or consonant skeleton instead of broken ASCII < Arabic sort!
                        like = f"%{hw.lower()}%"
                        rows = con.execute(
                            """SELECT * FROM records
                               WHERE work_id = ? AND (lower(coalesce(transliteration,'')) LIKE ? OR lower(coalesce(gloss,'')) LIKE ?)
                               ORDER BY CAST(seq AS INTEGER) ASC LIMIT ?""",
                            (wid, like, like, limit),
                        ).fetchall()
                        mode = "headword_translit_match"
                    else:
                        before_n = min(max(1, limit // 3), max(0, limit - 1)) if limit > 1 else 0
                        after_n = max(1, limit - before_n)
                        before = (
                            list(
                                reversed(
                                    con.execute(
                                        """SELECT * FROM records
                                           WHERE work_id = ? AND headword IS NOT NULL AND lower(headword) < lower(?)
                                           ORDER BY lower(headword) DESC LIMIT ?""",
                                        (wid, hw, before_n),
                                    ).fetchall()
                                )
                            )
                            if before_n > 0
                            else []
                        )
                        after = con.execute(
                            """SELECT * FROM records
                               WHERE work_id = ? AND headword IS NOT NULL AND lower(headword) >= lower(?)
                               ORDER BY lower(headword) ASC LIMIT ?""",
                            (wid, hw, after_n),
                        ).fetchall()
                        rows = (before + after)[:limit]
                        mode = "headword_near"
            else:
                start = int(seq_start) if seq_start is not None else 0
                rows = con.execute(
                    """SELECT * FROM records
                       WHERE work_id = ? AND coalesce(CAST(seq AS INTEGER), 0) >= ?
                       ORDER BY CAST(seq AS INTEGER) ASC, record_id ASC LIMIT ?""",
                    (wid, start, limit),
                ).fetchall()
                mode = "sequential"
            out_browse: dict[str, Any] = {
                "work_id": wid,
                "title": wrow["title"],
                "source_id": wrow["source_id"],
                "rights_tier": "restricted" if is_res else "open",
                "language": wrow["language"],
                "date_from": wrow["date_from"],
                "date_to": wrow["date_to"],
                "mode": mode,
                "records": [_format_row(kmf.corrected(dict(r)), False, max_preview=max_prev) for r in rows],
            }
            if page_index_meta is not None:
                out_browse["page_index"] = page_index_meta
            bw = build_ocr_coverage_warnings(work_id=wid, source_id=wrow["source_id"], max_warnings=1)
            if bw:
                out_browse["ocr_coverage_warning"] = bw[0]
            return out_browse
    finally:
        con.close()

    # Fallback to overlay.sqlite
    ocon = overlay.connect(create=False)
    if ocon is not None:
        try:
            wrow = ocon.execute("SELECT * FROM works WHERE work_id = ?", (wid,)).fetchone()
            if wrow:
                is_ov_res = rights.is_restricted(wrow["source_id"], wid)
                if is_ov_res:
                    if public_restricted and not (headword_near and headword_near.strip()):
                        raise PermissionError(
                            f"restricted_work_browse_disabled: sequential browsing of restricted work {wid} "
                            "is disabled for unauthenticated callers; use headword_near or search."
                        )
                    limit = min(
                        limit,
                        rights.limits()["public_browse_max_rows"] if public_restricted else rights.limits()["agent_restricted_browse_max_rows"],
                    )
                ov_max_prev = rights.limits()["public_browse_preview_max_chars"] if (is_ov_res and public_restricted) else 260
                ov_page_index_meta: dict[str, Any] | None = None
                if headword_near and headword_near.strip():
                    hw = headword_near.strip()
                    sample_hw = ocon.execute(
                        "SELECT headword FROM records WHERE work_id = ? AND headword IS NOT NULL AND headword != '' LIMIT 1",
                        (wid,),
                    ).fetchone()
                    if not sample_hw:
                        fb = _browse_page_index_fallback(ocon, wid, hw, limit, True)
                        if fb is not None:
                            rows, mode, ov_page_index_meta = fb
                        else:
                            rows = []
                            mode = "headword_near"
                    else:
                        before_n = min(max(1, limit // 3), max(0, limit - 1)) if limit > 1 else 0
                        after_n = max(1, limit - before_n)
                        before = (
                            list(
                                reversed(
                                    ocon.execute(
                                        """SELECT * FROM records
                                           WHERE work_id = ? AND headword IS NOT NULL AND lower(headword) < lower(?)
                                           ORDER BY lower(headword) DESC LIMIT ?""",
                                        (wid, hw, before_n),
                                    ).fetchall()
                                )
                            )
                            if before_n > 0
                            else []
                        )
                        after = ocon.execute(
                            """SELECT * FROM records
                               WHERE work_id = ? AND headword IS NOT NULL AND lower(headword) >= lower(?)
                               ORDER BY lower(headword) ASC LIMIT ?""",
                            (wid, hw, after_n),
                        ).fetchall()
                        rows = (before + after)[:limit]
                        mode = "headword_near"
                else:
                    start = int(seq_start) if seq_start is not None else 0
                    rows = ocon.execute(
                        """SELECT * FROM records
                           WHERE work_id = ? AND coalesce(seq, 0) >= ?
                           ORDER BY seq ASC, record_id ASC LIMIT ?""",
                        (wid, start, limit),
                    ).fetchall()
                    mode = "sequential"
                out_ov_browse: dict[str, Any] = {
                    "work_id": wid,
                    "title": wrow["title"],
                    "source_id": wrow["source_id"],
                    "rights_tier": "restricted" if is_ov_res else "open",
                    "language": wrow["language"],
                    "date_from": wrow["date_from"],
                    "date_to": wrow["date_to"],
                    "mode": mode,
                    "records": [_format_row(dict(r), True, max_preview=ov_max_prev) for r in rows],
                }
                if ov_page_index_meta is not None:
                    out_ov_browse["page_index"] = ov_page_index_meta
                bw = build_ocr_coverage_warnings(work_id=wid, source_id=wrow["source_id"], max_warnings=1)
                if bw:
                    out_ov_browse["ocr_coverage_warning"] = bw[0]
                return out_ov_browse
        finally:
            ocon.close()
    raise LookupError(f"work not found: {wid}")


def _fold_regex_text(text: str) -> str:
    """Fold mixed Cyrillic-in-Latin homoglyphs and strip intra-word epigraphic brackets for fallback regex matching."""
    if _CYRILLIC.search(text):
        text = ksearch._fold_latin_dominant_cyrillic(text)
    return _INNER_BRACKETS.sub("", text)


_CYRILLIC = re.compile("[\u0370-\u052f]")
_INNER_BRACKETS = re.compile(r"[\[\]()<>](?<=\w.)[\[\]()<>]*(?=\w)")    # the bracket first: found many times faster


def _fold_table(groups: dict[str, str]) -> dict[int, str]:
    return str.maketrans({ch: to for to, chars in groups.items() for ch in chars})


# Letters that editions of the same text write differently. One letter for one letter, so positions stay the same.
_SPELLING = {
    "g": "γɣğġǧΓƔĞĠǦ", "k": "qķḳQĶḲ", "i": "ıïɨɯîīİÏÎĪ", "n": "ŋñŊÑ", "e": "äəәæÄƏӘÆ", "a": "âāÂĀ", "u": "ûūÛŪ",
    "h": "ḥḫχxḤḪΧX", "s": "ṣṢ", "z": "żẓẕŻẒẔ", "t": "ṭṬ", "d": "ḍδḌΔ", "ş": "šŠŞ", "ç": "čČÇ",
}
_FOLD_SPELLING = _fold_table(_SPELLING)
# Runes often do not tell s from š, and one edition writes j for y.
RUNIC_EDITIONS = frozenset({"bitig", "turkicacademy", "runiform"})
_FOLD_RUNIC = _fold_table({**_SPELLING, "s": _SPELLING["s"] + "şŞšŠ", "ş": "", "y": "jJ"})
_PATTERN_PIECE = re.compile(r"\\[pPN]\{[^}]*\}|\\.|\(\?P?<\w+>|.", re.S)


def _letter_groups(table: dict[int, str]) -> dict[str, str]:
    """For each letter, all letters that count as the same one."""
    groups: dict[str, set[str]] = {}
    for ch, to in table.items():
        groups.setdefault(to, {to}).add(chr(ch))
    return {ch: "".join(sorted(g)) for g in groups.values() for ch in g}


_PIECES = re.compile(r"""
    (?P<never>\\[1-9] | \\g< | \(\?P= | \(\?\(| \[\[: | [&|~-]{2}(?=[^\]]*\]))   # repeated groups, conditions, POSIX classes, set operations
  | (?P<keep>\\[pPN]\{[^}]*\} | \\. | \(\?(?:P?<\w+> | <[=!] | [=!:>|] | [a-zA-Z0-9-]*[:)]) | \{[^}]*\})
  | (?P<range>[^\W_]-[^\W_]) | (?P<letter>.)""", re.S | re.X)


def _allow_spellings(pattern: str, table: dict[int, str]) -> str | None:
    """The pattern with every letter widened to all letters it may be written with, so that a text can be searched as it
    is: a copy of each text with its letters folded takes many times longer than the search. None: cannot be put this way."""
    groups = _letter_groups(table)
    out: list[str] = []
    in_class = False
    for m in _PIECES.finditer(pattern):
        piece = m[0]
        if m["never"]:
            return None
        if m["range"] and in_class:
            if not piece.isascii():
                return None
            lo, hi = piece[0], piece[2]
            out.append(piece + "".join(chr(ch) for ch, to in table.items() if lo <= to <= hi))
        elif m["range"]:                            # outside [ ] a hyphen is a hyphen
            out += [f"[{groups[c]}]" if c in groups else c for c in piece]
        elif m["keep"]:
            out.append(re.escape(piece) if in_class and piece[0] == "{" else piece)
        elif in_class:
            in_class = piece != "]" or out[-1] in ("[", "[^")
            if piece == "^" and out[-1] == "[":
                out[-1] = "[^"
            else:
                out.append(groups.get(piece, piece))
        else:
            in_class = piece == "["
            out.append(f"[{groups[piece]}]" if piece in groups else piece)
    return "".join(out)


class SpellingSearch:
    """A pattern searched as written and, failing that, with the spelling differences between editions ignored."""

    def __init__(self, pattern: str, exact: bool = False) -> None:
        self.exact = _validate_safe_regex(pattern)
        self._folded = {}
        self._folded_covers_exact = False
        if exact:                                   # the letters as written, nothing folded
            return
        for runic, table in ((False, _FOLD_SPELLING), (True, _FOLD_RUNIC)):
            pat = _allow_spellings(pattern, table)
            if pat is not None:
                table = None                        # the text can stay as it is
            else:
                pat = _PATTERN_PIECE.sub(lambda m: m[0] if len(m[0]) > 1 else m[0].translate(table), pattern)
            try:
                rx = regex.compile(pat, regex.IGNORECASE | regex.UNICODE)
            except regex.error:                     # e.g. a range such as [a-ŋ] that no longer runs upwards
                continue
            self._folded[runic] = (BoundedRegex(rx, shares_with=self.exact), table)
        # Without these, a text the folded pattern does not match cannot match the exact one either.
        self._folded_covers_exact = not re.search(r"\[\^|\(\?|\\[\[\]()<>\d]|[<>\u0400-\u04ff]|[^\\]-[^\]]*\]", pattern)

    def __call__(self, text: str, source_id: str | None) -> tuple[str, int, int, str] | None:
        """(matched text, start, end, how it matched); positions are those of `text`, estimated if brackets were cut."""
        plain = _fold_regex_text(text)
        m = None
        entry = self._folded.get(source_id in RUNIC_EDITIONS)
        if entry:
            rx, table = entry
            m = rx.search(plain.translate(table) if table else plain)
            if m is None and self._folded_covers_exact and len(plain) == len(text):
                return None
        raw = self.exact.search(text)
        if raw:
            return raw.group(0), raw.start(), raw.end(), "raw"
        how = "spelling_folded"
        if plain != text:
            m0 = self.exact.search(plain)
            if m0:
                m, how = m0, "homoglyph_or_bracket_folded"
        if m is None:
            return None
        if len(plain) == len(text):
            return text[m.start():m.end()], m.start(), m.end(), how
        ratio = len(text) / max(1, len(plain))
        return plain[m.start():m.end()], int(m.start() * ratio), int(m.end() * ratio), how


def _finish_pattern_answer(out: dict[str, Any], pattern: str, source_id: Any, work_id: Any, public_restricted: bool) -> dict[str, Any]:
    """Notes on spelling and scan quality, and the limits on what may be shown."""
    hits = out["hits"]
    n_folded = sum(1 for h in hits if h.get("matched_via") == "spelling_folded")
    if n_folded:
        out["spelling_folded"] = {
            "count": n_folded,
            "note": "These match only when spelling differences between editions (γ/ğ/g, q/k, ï/ı/i, š/ş, in runic "
                    "texts also š/s and j/y) are ignored. Check each one: some are other words. exact=true leaves them out.",
        }
    warns = build_ocr_coverage_warnings(
        terms=[pattern],
        source_id=source_id if isinstance(source_id, str) else None,
        work_id=work_id if isinstance(work_id, str) else None,
        returned_work_ids=[h["work_id"] for h in hits if h.get("work_id")],
        total_hits=len(hits),
    )
    if warns:
        out["ocr_coverage_warnings"] = warns
    if public_restricted:
        out["hits"] = rights.redact_search_hits(hits)
        und = out.get("undated_matches")
        if isinstance(und, dict) and isinstance(und.get("examples"), list):
            und["examples"] = rights.redact_search_hits(und["examples"])
    return out


def fuzzy_search(
    pattern: str,
    *,
    work_id: str | list[str] | None = None,
    source_id: str | list[str] | None = None,
    exclude: str | list[str] | None = None,
    tier: str | list[str] | None = None,
    exact: bool = False,
    include_translations: bool = False,
    mode: str = "regex",
    limit: int = 25,
    offset: int = 0,
    dated_only: bool = False,
    date_from: int | None = None,
    date_to: int | None = None,
    language: str | None = None,
    public_restricted: bool = True,
) -> dict[str, Any]:
    """OCR-tolerant and morphology-tolerant search (regex in work/source, consonant-skeleton, or headword trigram)."""
    import difflib

    limit = max(1, min(int(limit), 200))
    offset = max(0, int(offset))
    mode = (mode or "regex").strip().lower()
    if mode not in ("regex", "consonants", "trigram", "forms"):
        raise ValueError("mode must be regex | forms | consonants | trigram")
    if not pattern or not pattern.strip():
        raise ValueError("non-empty pattern/query is required")
    language = language_name(language)
    if language and mode in ("regex", "forms"):
        raise ValueError("language works with mode='fts', 'consonants' and 'trigram'; for regex pick a work_id")

    MAX_SCAN = 60_000
    hits: list[dict[str, Any]] = []
    scanned = 0
    scan_limit_hit = False

    if mode == "forms":
        if not pattern_index.usable():
            raise ValueError("mode='forms' needs the pattern index, which is being rebuilt; try again later")
        return pattern_search.forms(
            SpellingSearch(pattern.strip(), exact), pattern.strip(), works=work_id, sources=source_id, exclude=exclude,
            limit=limit, dated_only=dated_only, date_from=date_from, date_to=date_to, tier=tier, translations=include_translations)
    if mode == "regex" and pattern_index.usable():
        out_all = pattern_search.search(
            SpellingSearch(pattern.strip(), exact), pattern.strip(), works=work_id, sources=source_id, exclude=exclude,
            limit=limit, offset=offset, dated_only=dated_only, date_from=date_from, date_to=date_to, tier=tier,
            translations=include_translations)
        return _finish_pattern_answer(out_all, pattern, source_id, work_id, public_restricted)
    if isinstance(work_id, (list, tuple)) or isinstance(source_id, (list, tuple)):
        if len([*(work_id or ()), *(source_id or ())] if not isinstance(work_id, str) and not isinstance(source_id, str) else "ab") > 1:
            raise ValueError("several works or sources in one search need the pattern index, which is being rebuilt; name one for now")
        work_id = work_id[0] if isinstance(work_id, (list, tuple)) and work_id else work_id or None
        source_id = source_id[0] if isinstance(source_id, (list, tuple)) and source_id else source_id or None

    if mode == "regex":
        if not work_id and not source_id:
            raise ValueError("the index for searching all texts at once is being rebuilt; until it is ready mode='regex' "
                             "needs a source_id or work_id")
        find = SpellingSearch(pattern.strip(), exact)
        rx = find.exact
        budget_spent = False
        by_date = dated_only or date_from is not None or date_to is not None
        undated: list[dict[str, Any]] = []          # matching lines a date filter would hide
        con = _ro_con()
        try:
            # Resolve source_id -> work_ids ordered earliest-first so early inscriptions/texts are NEVER truncated
            # behind undated or 20th/21st-century modern books inside the same source (e.g. turkicacademy)!
            if work_id:
                target_wids = [work_id.strip()]
            else:
                w_where = ["source_id = ?"]
                w_args: list[Any] = [source_id.strip()]
                if dated_only or date_from is not None or date_to is not None:
                    # Keep works with NULL work-level date only if records themselves might carry dates
                    if date_from is not None:
                        w_where.append("(coalesce(date_to, date_from) IS NULL OR coalesce(date_to, date_from) >= ?)")
                        w_args.append(int(date_from))
                    if date_to is not None:
                        w_where.append("(coalesce(date_from, date_to) IS NULL OR coalesce(date_from, date_to) <= ?)")
                        w_args.append(int(date_to))
                target_wids = [
                    w[0]
                    for w in con.execute(
                        f"""SELECT work_id FROM works WHERE {' AND '.join(w_where)}
                            ORDER BY CASE WHEN date_from IS NULL THEN 1 ELSE 0 END, date_from ASC, work_id ASC""",
                        w_args,
                    )
                ]
            if target_wids:
                # Iterate works in chronological batches so earliest works are scanned first (and fast!)
                for wid_cur in target_wids:
                    if scanned >= MAX_SCAN:
                        scan_limit_hit = True
                        break
                    rem_scan = MAX_SCAN - scanned
                    r_where = ["work_id = ?"]
                    r_args: list[Any] = [wid_cur]
                    if date_from is not None:
                        r_where.append("(date_from IS NULL OR coalesce(date_to, date_from) >= ?)")
                        r_args.append(int(date_from))
                    if date_to is not None:
                        r_where.append("(date_from IS NULL OR date_from <= ?)")
                        r_args.append(int(date_to))
                    if by_date and not work_id:
                        r_where.append(
                            f"(date_from IS NOT NULL OR unit_type NOT IN ({','.join('?' * len(_NOT_OLD_TEXT_UNITS))}))")
                        r_args.extend(sorted(_NOT_OLD_TEXT_UNITS))
                    sql = f"""SELECT record_id, source_id, work_id, unit_type, locator, seq, date_text, date_from, date_to,
                                     headword, transliteration, transcription, original_script, gloss, body, script, extra, raw_path, raw_locator
                              FROM records WHERE {' AND '.join(r_where)}
                              ORDER BY CASE WHEN date_from IS NULL THEN 1 ELSE 0 END, date_from ASC, seq ASC, rowid ASC
                              LIMIT ?"""
                    cursor = con.execute(sql, (*r_args, rem_scan))
                    for r in cursor:
                        scanned += 1
                        row = dict(r)
                        enc = legacy_font.is_encoded(row.get("extra"))
                        for fld in ("transliteration", "transcription", "headword", "original_script", "gloss", "body"):
                            txt = row.get(fld)
                            if not txt:
                                continue
                            if fld == "original_script" and font_typed.is_typed(row["script"], txt):
                                signs = font_typed.signs(con, row["record_id"], txt)
                                if not signs:
                                    continue
                                txt = signs.text
                            search_txt = decode_display_text(row, txt) if enc else txt
                            found = find(search_txt, row["source_id"])
                            if found:
                                matched, m_start, m_end, matched_via = found
                                # Keep snippet from raw search_txt so quotes remain 100% verbatim for Machine CI
                                snip = search_txt[max(0, m_start - 65) : m_end + 95].replace("\n", " ").strip()
                                can_crop, _ = can_serve_scan_crop(row)
                                dt_raw = row.get("date_text")
                                hit_obj: dict[str, Any] = {
                                    "record_id": row["record_id"],
                                    "source_id": row["source_id"],
                                    "work_id": row["work_id"],
                                    "locator": row.get("locator"),
                                    "field": fld,
                                    "matched": matched,
                                    "context": snip,
                                    "snippet": snip,
                                    "date_from": row.get("date_from"),
                                    "date_to": row.get("date_to"),
                                    "has_public_scan_crop": can_crop,
                                    "in_overlay": False,
                                }
                                if dt_raw and "?" in str(dt_raw):
                                    hit_obj["date_text"] = blocked_sources.drop_remarks(str(dt_raw))[:120]
                                    hit_obj["date_uncertain"] = True
                                if matched_via != "raw":
                                    hit_obj["matched_via"] = matched_via
                                (undated if by_date and row.get("date_from") is None else hits).append(hit_obj)
                                break
        except RegexBudgetSpent:
            budget_spent = True
        finally:
            con.close()

        # Also scan overlay.sqlite if matching source/work lives there
        if scanned < MAX_SCAN and not budget_spent:
            ocon = overlay.connect(create=False)
            if ocon is not None:
                try:
                    owhere = ["work_id = ?" if work_id else "source_id = ?"]
                    oargs: list[Any] = [(work_id or source_id or "").strip()]
                    if date_from is not None:
                        owhere.append("(date_from IS NULL OR coalesce(date_to, date_from) >= ?)")
                        oargs.append(int(date_from))
                    if date_to is not None:
                        owhere.append("(date_from IS NULL OR date_from <= ?)")
                        oargs.append(int(date_to))
                    rem_scan = MAX_SCAN - scanned
                    for r in ocon.execute(
                        f"""SELECT record_id, source_id, work_id, locator, date_text, date_from, date_to,
                                   headword, transliteration, transcription, gloss, body
                            FROM records WHERE {' AND '.join(owhere)}
                            ORDER BY CASE WHEN date_from IS NULL THEN 1 ELSE 0 END, date_from ASC, seq ASC, rowid ASC
                            LIMIT ?""",
                        (*oargs, rem_scan),
                    ):
                        scanned += 1
                        row = dict(r)
                        for fld in ("transliteration", "transcription", "headword", "gloss", "body"):
                            txt = row.get(fld)
                            if not txt:
                                continue
                            found = find(txt, row["source_id"])
                            if found:
                                matched, m_start, m_end, matched_via = found
                                snip = txt[max(0, m_start - 65) : m_end + 95].replace("\n", " ").strip()
                                dt_raw = row.get("date_text")
                                hit_obj = {
                                    "record_id": row["record_id"],
                                    "source_id": row["source_id"],
                                    "work_id": row["work_id"],
                                    "locator": row.get("locator"),
                                    "field": fld,
                                    "matched": matched,
                                    "context": snip,
                                    "snippet": snip,
                                    "date_from": row.get("date_from"),
                                    "date_to": row.get("date_to"),
                                    "has_public_scan_crop": False,
                                    "in_overlay": True,
                                }
                                if dt_raw and "?" in str(dt_raw):
                                    hit_obj["date_text"] = blocked_sources.drop_remarks(str(dt_raw))[:120]
                                    hit_obj["date_uncertain"] = True
                                if matched_via != "raw":
                                    hit_obj["matched_via"] = matched_via
                                (undated if by_date and row.get("date_from") is None else hits).append(hit_obj)
                                break
                    if scanned >= MAX_SCAN:
                        scan_limit_hit = True
                except RegexBudgetSpent:
                    budget_spent = True
                finally:
                    ocon.close()

        # Sort chronologically (earliest first!) across base + overlay before pagination
        hits.sort(
            key=lambda h: (
                h.get("date_from") is None,
                int(h["date_from"]) if h.get("date_from") is not None else 999999,
                h.get("record_id") or "",
            )
        )
        total_matched = len(hits)
        page_hits = hits[offset : offset + limit]
        has_more = (offset + len(page_hits)) < total_matched
        out_rx: dict[str, Any] = {
            "mode": "regex",
            "pattern": pattern,
            "scanned": scanned,
            "total_matched": total_matched,
            "offset": offset,
            "count": len(page_hits),
            "has_more": has_more,
            "next_offset": (offset + len(page_hits)) if has_more else None,
            "truncated": has_more or scan_limit_hit or budget_spent or rx.skipped > 0,
            "scan_limit_hit": scan_limit_hit,
            "hits": page_hits,
        }
        if by_date and undated:
            out_rx["undated_matches"] = _undated_note(len(undated), undated[:UNDATED_EXAMPLES])
        if budget_spent or rx.skipped:
            out_rx["search_incomplete"] = True
            out_rx["incomplete_reason"] = (
                f"regex_timeout: the pattern was too slow on {rx.skipped} text(s)"
                + (f" and the search stopped after {scanned} records" if budget_spent else "")
                + ". This does not show that the form is absent; simplify the pattern (fewer '*' and '+', no '(a|b)+') or narrow it to one work."
            )
        return _finish_pattern_answer(out_rx, pattern, source_id, work_id, public_restricted)

    # Headword fuzzy search (consonants or trigram) across target lexicon(s)
    DEFAULT_LEXICONS = (
        "tietze_tettl", "clauson_edpt", "kahane_tietze", "yeni_tarama", "wilkens",
        "steingass_tb", "lane", "sophocles_tei", "martirosyan_eda", "bedrossian_hy",
        "hangin_mn", "gronbech_cc", "doerfer_tmen",
    )
    target_sk = ksearch.skeleton(pattern.strip())
    target_cons = _consonant_skeleton(pattern.strip())
    target_tri = _trigrams(target_sk)
    if mode == "consonants" and len(target_cons) < 2:
        raise ValueError("consonants mode needs at least 2 consonant letters")

    HEADWORD_MAX_SCAN = 120_000
    lang_sql, lang_args = (" AND language_is(language, ?)", [language.lower()]) if language else ("", [])
    con = _ro_con()
    con.create_function("language_is", 2, ksearch.language_is, deterministic=True)
    scored: list[tuple[float, dict[str, Any]]] = []
    try:
        if work_id:
            target_wids = [work_id.strip()]
        elif source_id:
            target_wids = [w[0] for w in con.execute("SELECT work_id FROM works WHERE source_id = ?", (source_id.strip(),))]
        else:
            ph_s = ",".join("?" for _ in DEFAULT_LEXICONS)
            target_wids = [w[0] for w in con.execute(f"SELECT work_id FROM works WHERE source_id IN ({ph_s})", DEFAULT_LEXICONS)]
        if target_wids:
            ph = ",".join("?" for _ in target_wids)
            sql = f"SELECT record_id, source_id, work_id, locator, headword, gloss, date_from, date_to FROM records WHERE work_id IN ({ph}) AND headword IS NOT NULL{lang_sql} LIMIT ?"
            rows = con.execute(sql, (*target_wids, *lang_args, HEADWORD_MAX_SCAN)).fetchall()
        else:
            rows = []

        for r in rows:
            scanned += 1
            hw = r["headword"] or ""
            if not hw:
                continue
            if mode == "consonants":
                # Check per-token so multi-script/variant headwords like 'سبد *sabad, sabud*' or 'sepet/seped' match cleanly!
                tokens = [tok for tok in re.split(r"[\s,;/*|()]+", hw) if len(tok) >= 2] or [hw]
                sc = 0.0
                for tok in tokens:
                    hc = _consonant_skeleton(tok)
                    if not hc:
                        continue
                    if hc == target_cons:
                        sc = 1.0
                        break
                    if target_cons in hc and abs(len(hc) - len(target_cons)) <= 2:
                        sc = max(sc, 0.85)
                if sc == 0.0:
                    continue
            else:
                hsk = ksearch.skeleton(hw)
                if not hsk or abs(len(hsk) - len(target_sk)) > max(3, len(target_sk) // 2):
                    continue
                htri = _trigrams(hsk)
                union = len(target_tri | htri)
                jac = (len(target_tri & htri) / union) if union else 0.0
                if jac < 0.25:
                    continue
                sc = round(0.5 * jac + 0.5 * difflib.SequenceMatcher(None, target_sk, hsk).ratio(), 3)
                if sc < 0.62:
                    continue
            gloss_txt = (r["gloss"] or "")[:200]
            scored.append((
                sc,
                {
                    "record_id": r["record_id"],
                    "source_id": r["source_id"],
                    "work_id": r["work_id"],
                    "locator": r["locator"],
                    "headword": hw,
                    "context": f"{hw} — {gloss_txt}" if gloss_txt else hw,
                    "gloss": gloss_txt,
                    "date_from": r["date_from"],
                    "date_to": r["date_to"],
                    "score": sc,
                    "in_overlay": False,
                },
            ))
    finally:
        con.close()

    # Also scan overlay.sqlite headwords (starling_db, cldf_*, reocr_ia, etc.) when filtered to an overlay source/work
    # or when base lexicons returned fewer than `limit` matches.
    if (work_id or source_id or len(scored) < limit):
        ocon = overlay.connect(create=False)
        if ocon is not None:
            ocon.create_function("language_is", 2, ksearch.language_is, deterministic=True)
            try:
                ov_rows = []
                if work_id:
                    ov_rows = ocon.execute(
                        f"SELECT record_id, source_id, work_id, locator, headword, gloss, date_from, date_to FROM records WHERE work_id = ? AND headword IS NOT NULL{lang_sql} LIMIT ?",
                        (work_id.strip(), *lang_args, HEADWORD_MAX_SCAN),
                    ).fetchall()
                elif source_id:
                    ov_rows = ocon.execute(
                        f"SELECT record_id, source_id, work_id, locator, headword, gloss, date_from, date_to FROM records WHERE source_id = ? AND headword IS NOT NULL{lang_sql} LIMIT ?",
                        (source_id.strip(), *lang_args, HEADWORD_MAX_SCAN),
                    ).fetchall()
                elif len(scored) < limit:
                    ov_rows = ocon.execute(
                        f"SELECT record_id, source_id, work_id, locator, headword, gloss, date_from, date_to FROM records WHERE source_id = 'starling_db' AND headword IS NOT NULL{lang_sql} LIMIT ?",
                        (*lang_args, 40_000),
                    ).fetchall()
                for r in ov_rows:
                    scanned += 1
                    hw = r["headword"] or ""
                    if not hw:
                        continue
                    if mode == "consonants":
                        tokens = [tok for tok in re.split(r"[\s,;/*|()]+", hw) if len(tok) >= 2] or [hw]
                        sc = 0.0
                        for tok in tokens:
                            hc = _consonant_skeleton(tok)
                            if not hc:
                                continue
                            if hc == target_cons:
                                sc = 1.0
                                break
                            if target_cons in hc and abs(len(hc) - len(target_cons)) <= 2:
                                sc = max(sc, 0.85)
                        if sc == 0.0:
                            continue
                    else:
                        hsk = ksearch.skeleton(hw)
                        if not hsk or abs(len(hsk) - len(target_sk)) > max(3, len(target_sk) // 2):
                            continue
                        htri = _trigrams(hsk)
                        union = len(target_tri | htri)
                        jac = (len(target_tri & htri) / union) if union else 0.0
                        if jac < 0.25:
                            continue
                        sc = round(0.5 * jac + 0.5 * difflib.SequenceMatcher(None, target_sk, hsk).ratio(), 3)
                        if sc < 0.62:
                            continue
                    gloss_txt = (r["gloss"] or "")[:200]
                    scored.append((
                        sc,
                        {
                            "record_id": r["record_id"],
                            "source_id": r["source_id"],
                            "work_id": r["work_id"],
                            "locator": r["locator"],
                            "headword": hw,
                            "context": f"{hw} — {gloss_txt}" if gloss_txt else hw,
                            "gloss": gloss_txt,
                            "date_from": r["date_from"],
                            "date_to": r["date_to"],
                            "score": sc,
                            "in_overlay": True,
                        },
                    ))
            finally:
                ocon.close()

    scored.sort(key=lambda x: (-x[0], x[1]["source_id"], x[1]["headword"]))
    hits = [x[1] for x in scored[:limit]]
    out_fz: dict[str, Any] = {
        "mode": mode,
        "pattern": pattern,
        "consonant_skeleton": target_cons if mode == "consonants" else None,
        "scanned": scanned,
        "count": len(hits),
        "hits": hits,
    }
    fz_warns = build_ocr_coverage_warnings(
        terms=[pattern],
        source_id=source_id,
        work_id=work_id,
        returned_work_ids=[h["work_id"] for h in hits if h.get("work_id")],
        total_hits=len(hits),
    )
    if fz_warns:
        out_fz["ocr_coverage_warnings"] = fz_warns
    if public_restricted:
        out_fz["hits"] = rights.redact_search_hits(out_fz["hits"])
    return out_fz


def list_manifests() -> list[dict[str, Any]]:
    reg = kmf.registry()
    out = []
    for m in reg["all"]:
        d = m.data
        ap = d.get("applies_to") or {}
        work = d.get("work") or {}
        wit = d.get("witness") or {}
        ed = d.get("edition") or {}
        copy = d.get("copy") or {}
        out.append({
            "id": m.id,
            "corpus": m.corpus,
            "bucket": d.get("bucket"),
            "language": d.get("language"),
            "script": d.get("script"),
            "work_ids": ap.get("work_ids") or [],
            "source_id": ap.get("source_id"),
            "work_title": work.get("title"),
            "author": work.get("author"),
            "composed": work.get("composed"),
            "witness": {
                "id": wit.get("id"),
                "holder": wit.get("holder"),
                "shelfmark": wit.get("shelfmark"),
                "kind": wit.get("kind"),
                "recension": wit.get("recension"),
                "copied": wit.get("copied"),
            } if wit else None,
            "edition": {
                "title": ed.get("title"),
                "editors": ed.get("editors"),
                "year": ed.get("year"),
                "kind": ed.get("kind"),
            } if ed else None,
            "text_kind": (copy.get("text") or {}).get("kind"),
            "ocr_status": (copy.get("text") or {}).get("ocr_status"),
            "missing_scripts": (copy.get("text") or {}).get("missing_scripts") or [],
            "ocr_note": (copy.get("text") or {}).get("ocr_note"),
            "zones_count": len(d.get("zones") or []),
            "default_role": d.get("default_role"),
            "path": str(m.path.relative_to(kdb.ROOT)),
        })
    return out
