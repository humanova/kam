"""Deterministic CI verification engine for Kam nanopublications.

Runs synchronously on every submitted claim:
1. Exact corpus record resolution & deterministic server-cut quote matching
2. Evidence tier & manifest page-zone checks (blocks editor_prose / apparatus / translation as primary)
3. Manifest multi-layer date validation (composed vs. copied vs. published, later_copy caveat, modernised recension)
4. Philological trap heuristics (Persian/Arabic clause detector, proper-name capitalization heuristic)
5. Settled-fact cross-check & known-trap guard
6. Character/token shingle overlap (lightweight text-reuse & duplicate detector)
"""
from __future__ import annotations

import functools
import json
import re
import sqlite3
from pathlib import Path
from typing import Any
from urllib.parse import quote as url_quote

from kamcorpus import manifest as kmf
from kamcorpus.phase2.search import skeleton
from kamplatform import blocked_sources
from kamplatform import config
from kamplatform import corpus_bridge as bridge
from kamplatform import db as pdb
from kamplatform import overlay as overlay_mod
from kamplatform.pattern_search import modern_voice

PERSIAN_FUNC = {
    "ez", "der", "kerd", "kerde", "bud", "bude", "est", "hest", "nist", "ra", "mi",
    "ber", "ke", "ba", "be", "zi", "cu", "ki", "in", "an", "hem", "veya", "guft",
    "goft", "sed", "shod", "sud", "mera", "mera", "to", "ma", "sema", "his", "hic",
}
ARABIC_FORMULA = {
    "qala", "kale", "allah", "sallallahu", "aleyhi", "ve", "sellem", "rasul",
    "min", "fi", "ila", "ala", "an", "huve", "haza", "ma", "salaf", "selefe",
    "la", "tahaf", "yakuna", "yekune", "bismillah", "radiyallahu",
}
TURKISH_ANCHORS = {
    # Ottoman & Old Anatolian
    "oldi", "oldu", "olur", "olmis", "olup", "olub", "kildi", "kilur", "kila", "kilmaga",
    "ider", "iderler", "itdi", "itme", "etdi", "eyler", "eyledi", "didiler", "didi", "dedi",
    "var", "yok", "degul", "degil", "icin", "icun", "ile", "bile", "gibi", "kim",
    "cunki", "eger", "ger", "kacan", "bir", "her", "iki", "yuz", "bin", "on", "bu", "su",
    "ol", "andan", "anun", "ben", "sen", "biz", "siz", "gelesin", "geldi", "gitdi", "kor",
    # Karakhanid & Middle Turkic
    "birle", "barca", "sana", "sanga", "bolur", "boldi", "bolsa", "bolmis", "bolgay",
    "erur", "erdi", "erdiler", "turur", "kut", "ay", "tengri", "kelsuni", "olsuni", "olsun",
    "sizip", "kizlep", "neluk", "yegitlik", "yigitlik", "yumgi", "beki", "sakinc", "sevinc",
    "esrukinde", "kisi", "kisiden", "sakin",
}
_TURK_SUFFIX_RE = re.compile(r"(?:ip|up|ib|ub|sun|suni|lar|ler|dik|duk|mis|mus|di|du|ti|tu|inda|inde|dan|den)$")
MODERN_TRANSLATION_WORKS = {
    "dlt_atalay:tercume",
}
PROSE_UNITS = {"ms_line", "sentence", "book_page", "scan_page", "article_page", "paragraph"}
_OCR_PRIMARY_FIELDS = ("transcription", "transliteration", "original_script", "body", "headword", "gloss")
_OCR_GARBAGE_CHARS_RE = re.compile(r"[\^~|«»<>£¥§¤°¬\ufffd\\{}■□◆]")
_OCR_CORRUPT_TOKEN_RE = re.compile(
    r"[\^~|<>£¥§¤°¬\ufffd\\{}■□◆]"
    r"|(?:[A-Za-z][0-9]+[A-Za-z]|[0-9]+[A-Za-z]{2,}[0-9]+)"
)
_CYRILLIC_OK_LANG_RE = re.compile(
    r"russian|slav|kazakh|kyrgyz|kirghiz|tatar|bashkir|chuvash|sakha|yakut|altai|khakas|tuvan|mongol|turkic dialects|turkic / russian",
    re.I,
)


def assess_ocr_unreadable(rec_full: dict[str, Any]) -> dict[str, Any]:
    """Deterministically assess whether stored OCR on a record is empty, stub, or verifiably corrupt/missing-script.

    Used as the Byzantine anti-abuse gate for assertion.ocr_unreadable=True so clean born-digital
    or readable OCR pages cannot bypass server-cut quote verification.
    """
    decoded = rec_full.get("decoded_fields") or {}
    raw_fields = rec_full.get("fields") or {}
    chunks: list[str] = []
    for fld in _OCR_PRIMARY_FIELDS:
        val = decoded.get(fld) or raw_fields.get(fld)
        if val and str(val).strip():
            chunks.append(str(val).strip())
    combined = "\n".join(chunks)
    compact = re.sub(r"\s+", "", combined)
    text_chars = len(compact)

    reasons: list[str] = []
    if text_chars < 25:
        reasons.append("empty_or_stub_ocr")

    ocr_cov = kmf.ocr_coverage_for_work(rec_full.get("work_id"), rec_full.get("source_id"))
    manifest_status = ocr_cov.get("ocr_status") if ocr_cov else None
    manifest_kind = ocr_cov.get("text_kind") if ocr_cov else None
    if ocr_cov and manifest_status in ("broken", "missing_script", "degraded", "none") and manifest_kind not in ("born_digital", "typed"):
        reasons.append(f"manifest_ocr_{manifest_status}")

    garbage_ratio = 0.0
    corrupt_token_ratio = 0.0
    if text_chars >= 25:
        garbage_n = len(_OCR_GARBAGE_CHARS_RE.findall(compact))
        garbage_ratio = garbage_n / text_chars
        if garbage_ratio >= 0.035:
            reasons.append("high_ocr_noise_symbols")

        toks = [t for t in combined.split() if len(t) >= 2]
        if len(toks) >= 8:
            corrupt_n = sum(1 for t in toks if _OCR_CORRUPT_TOKEN_RE.search(t))
            corrupt_token_ratio = corrupt_n / len(toks)
            if corrupt_token_ratio >= 0.25:
                reasons.append("high_corrupt_token_ratio")

        exp_script = " ".join(
            str(x or "") for x in (rec_full.get("script"), (ocr_cov or {}).get("script"))
        ).lower()
        lang_hint = " ".join(
            str(x or "") for x in (rec_full.get("language"), (ocr_cov or {}).get("language"))
        )
        ar_ratio = len(re.findall(r"[\u0600-\u06ff]", compact)) / text_chars
        gr_ratio = len(re.findall(r"[\u0370-\u03ff\u1f00-\u1fff]", compact)) / text_chars
        cy_ratio = len(re.findall(r"[\u0400-\u04ff]", compact)) / text_chars
        if "arabic" in exp_script and ar_ratio < 0.01:
            reasons.append("missing_expected_arabic_script")
        if "greek" in exp_script and gr_ratio < 0.01:
            reasons.append("missing_expected_greek_script")
        if "cyrillic" not in exp_script and not _CYRILLIC_OK_LANG_RE.search(lang_hint) and cy_ratio >= 0.20:
            reasons.append("spurious_cyrillic_ocr_noise")

    return {
        "unreadable": bool(reasons),
        "reasons": reasons,
        "text_chars": text_chars,
        "garbage_symbol_ratio": round(garbage_ratio, 4),
        "corrupt_token_ratio": round(corrupt_token_ratio, 4),
        "manifest_ocr_status": manifest_status,
    }


def _tr_lower(s: str) -> str:
    return (s or "").replace("İ", "i").replace("I", "ı").lower().strip()


def require_allowed_sources(field: str, *values: Any) -> None:
    """Refuse public text that cites a blocked source: Kam's pages rest on Kam's own corpus."""
    if blocked_sources.named_in(*values):
        raise ValueError(f"disallowed_third_party_citation: {field} must cite Kam's own corpus")


# Contemporary historical dictionaries (1680–1900) held directly in Kam's base + overlay corpus.
# Excludes 20th/21st-c. modern Turkish glossaries (Toparlı 2007, DLT TDK Dizin 1943, etc.) whose
# modern Turkish glosses would falsely match modern Turkish headwords at medieval dates.
_HISTORICAL_DICT_WORK_INFO: tuple[tuple[str, int, str], ...] = (
    ("reocr_ia:meninski_thes", 1680, "Meninski, Thesaurus (1680)"),
    ("archiveorg:bub_gb_7MBIAAAAcAAJ", 1680, "Meninski, Thesaurus (1680)"),
    ("archiveorg:bub_gb_F8-pWoQVyNEC", 1680, "Meninski, Thesaurus (1680)"),
    ("archiveorg:bub_gb_I6dIP4-vQFoC_3", 1680, "Meninski, Thesaurus (1680)"),
    ("archiveorg:bub_gb_JUTLyotW8RkC", 1680, "Meninski, Thesaurus (1680)"),
    ("reocr_ia:meninski_comp", 1687, "Meninski, Complementum (1687)"),
    ("archiveorg:bub_gb_DntufU_-iWQC", 1687, "Meninski, Complementum (1687)"),
    ("reocr_ia:hindoglu_1831", 1831, "Hindoglu, Dictionnaire (1831)"),
    ("archiveorg:dictionnaireabr00hinduoft", 1831, "Hindoglu, Dictionnaire (1831)"),
    ("kieffer_bianchi_1837_t2", 1835, "Kieffer & Bianchi, Dictionnaire I (1835)"),
    ("kieffer_bianchi_1835", 1837, "Kieffer & Bianchi, Dictionnaire II (1837)"),
    ("ahteri_1847", 1847, "Ahterî-i Kebîr (1847)"),
    ("reocr_ia:zenker_v1", 1866, "Zenker, Handwörterbuch (1866)"),
    ("archiveorg:bub_gb_6wxFAAAAYAAJ", 1866, "Zenker, Handwörterbuch (1866)"),
    ("burhan_1283", 1885, "Lugât-ı Burhân-ı Kâtı' (1302/1884–85)"),
    ("reocr_ia:vambery_1867", 1867, "Vámbéry, Ćagataische Sprachstudien (1867)"),
    ("reocr_ia:budagov_1869", 1869, "Budagov, Sravnitel'nyj slovar' (1869)"),
    ("reocr_ia:pavet", 1870, "Pavet de Courteille, Dictionnaire (1870)"),
    ("pd_turkic:dictionnairetur00courgoog", 1870, "Pavet de Courteille, Dictionnaire (1870)"),
    ("reocr_ia:zenker_v2", 1876, "Zenker, Handwörterbuch II (1876)"),
    ("reocr_ia:zenker_v3", 1866, "Zenker, Handwörterbuch (1866)"),
    ("lehce_osmani", 1876, "Ahmed Vefik Paşa, Lehce-i Osmânî (1876)"),
    ("lehceiosmani", 1876, "Ahmed Vefik Paşa, Lehce-i Osmânî (1876)"),
    ("vambery_1878", 1878, "Vámbéry, Etymologisches Wörterbuch (1878)"),
    ("etymologischesw00vmuoft", 1878, "Vámbéry, Etymologisches Wörterbuch (1878)"),
    ("barbier_meynard", 1881, "Barbier de Meynard, Dictionnaire (1881)"),
    ("reocr_ia:redhouse", 1890, "Redhouse, Turkish-English Lexicon (1890)"),
    ("archiveorg:redhouse-a-turkish-and-english-lexicon-1890", 1890, "Redhouse, Turkish-English Lexicon (1890)"),
    ("radloff_", 1893, "Radloff, Versuch eines Wörterbuches (1893)"),
    ("opytslovariatiu", 1893, "Radloff, Versuch eines Wörterbuches (1893)"),
    ("kamusu_turki", 1900, "Şemseddin Sâmî, Kâmûs-ı Türkî (1900)"),
    ("kamusu-turki", 1900, "Şemseddin Sâmî, Kâmûs-ı Türkî (1900)"),
    ("kamus_yek2013", 1900, "Şemseddin Sâmî, Kâmûs-ı Türkî (1900)"),
    ("bub_gb_7MBIAAAAcAAJ", 1680, "Meninski, Thesaurus (1680)"),
    ("bub_gb_mq7fsjz-BhcC", 1866, "Zenker, Handwörterbuch (1866)"),
    ("bub_gb_6wxFAAAAYAAJ", 1866, "Zenker, Handwörterbuch (1866)"),
    ("bub_gb_lw1FAAAAYAAJ", 1876, "Zenker, Handwörterbuch II (1876)"),
    ("dictionnaireabr00hinduoft", 1831, "Hindoglu, Dictionnaire (1831)"),
    ("sravnitelniy-slovar", 1869, "Budagov, Sravnitel'nyj slovar' (1869)"),
    ("radloff_versuch", 1893, "Radloff, Versuch eines Wörterbuches (1893)"),
)


def _match_hist_dict_work(work_id: str) -> tuple[int, str] | None:
    wid = (work_id or "").strip()
    for pat, yr, label in _HISTORICAL_DICT_WORK_INFO:
        if pat in wid:
            return yr, label
    return None


@functools.lru_cache(maxsize=4096)
def _earliest_corpus_dictionary_entry_cached(lemma: str, overlay_key: str) -> dict[str, Any] | None:
    """Find the earliest contemporary historical dictionary record (1680–1900) for `lemma` inside Kam's own corpus."""
    _ = overlay_key
    clean = (lemma or "").strip()
    if len(clean) < 2:
        return None
    try:
        from kamcorpus.phase2 import ottoman_arabic as kottoman
        from kamplatform import overlay as overlay_mod

        terms = [clean]
        # Also include Ottoman Arabic headword variants so Meninski/Redhouse/Lehce/Kâmûs match cleanly
        try:
            ara_vars = kottoman.ottoman_arabic_search_variants([clean], max_per_term=2, include_twins=True)[:4]
            terms.extend(ara_vars)
        except Exception:
            pass
        best: dict[str, Any] | None = None

        # 1. Fast overlay FTS lookup restricted to 1680+ historical dictionaries (Meninski, Hindoglu, Zenker, Pavet, Redhouse, Lehce, Kâmûs)
        ov_hits = overlay_mod.search_overlay(
            terms, source="reocr_ia", date_from=1680, limit=30, dated_only=True, primary_first=False
        )
        for h in ov_hits:
            m = _match_hist_dict_work(str(h.get("work_id") or ""))
            if not m:
                continue
            yr, label = m
            if best is None or yr < best["year"]:
                best = {"year": yr, "record_id": str(h.get("record_id") or ""), "work_id": str(h.get("work_id") or ""), "title": label}

        # 2. Check Kieffer-Bianchi / Barbier-Meynard in overlay (open_chronicles) if nothing <= 1835 yet
        if best is None or best["year"] > 1835:
            ov2 = overlay_mod.search_overlay(terms, date_from=1830, limit=25, dated_only=True, primary_first=False)
            for h in ov2:
                m = _match_hist_dict_work(str(h.get("work_id") or ""))
                if not m:
                    continue
                yr, label = m
                if best is None or yr < best["year"]:
                    best = {"year": yr, "record_id": str(h.get("record_id") or ""), "work_id": str(h.get("work_id") or ""), "title": label}

        # 3. Base corpus lexicon fallback (dated_only=False because archiveorg/pd_turkic dictionary rows inherit year from _HISTORICAL_DICT_WORK_INFO)
        if best is None:
            res = bridge.search_corpus(terms, tier="lexicon", dated_only=False, limit=30, public_restricted=False)
            for h in res.get("hits") or []:
                m = _match_hist_dict_work(str(h.get("work_id") or ""))
                if not m:
                    continue
                yr, label = m
                if best is None or yr < best["year"]:
                    best = {"year": yr, "record_id": str(h.get("record_id") or ""), "work_id": str(h.get("work_id") or ""), "title": label}
        return best
    except Exception:
        return None


def _earliest_corpus_dictionary_entry(lemma: str) -> dict[str, Any] | None:
    ovp = config.overlay_db_path()
    try:
        st = ovp.stat()
        ov_sig = f"{st.st_size}:{int(st.st_mtime)}" if st.st_size > 16384 else "empty"
    except OSError:
        ov_sig = "empty"
    return _earliest_corpus_dictionary_entry_cached((lemma or "").strip(), ov_sig)


def _check_corpus_dictionary_baseline(
    lemma: str,
    baseline: dict[str, Any] | None,
) -> dict[str, Any]:
    """Validate a claimed dictionary baseline strictly against Kam's own historical dictionary corpus.
    A source on the blocked list is refused.
    """
    if not lemma or not isinstance(baseline, dict):
        return {"checked": False}

    bsrc = str(baseline.get("source") or "").strip()
    if blocked_sources.named_in(bsrc):
        return {
            "checked": True,
            "disallowed_source": True,
            "claimed_source": bsrc,
            "inflated": False,
        }

    if baseline.get("year") is None:
        return {"checked": False}
    try:
        byear_int = int(baseline["year"])
    except (TypeError, ValueError):
        return {"checked": False}

    corp_dict = _earliest_corpus_dictionary_entry(lemma)
    if not corp_dict:
        return {"checked": True, "corpus_dict_earliest": None, "claimed_year": byear_int, "inflated": False}

    inflated = byear_int > (corp_dict["year"] + config.BASELINE_INFLATION_TOLERANCE_YEARS)
    return {
        "checked": True,
        "corpus_dict_earliest": corp_dict["year"],
        "corpus_dict_source": corp_dict["title"],
        "corpus_dict_record_id": corp_dict["record_id"],
        "claimed_year": byear_int,
        "inflated": inflated,
        "disallowed_source": False,
    }


_PRIMARY_TIMELINE_BUCKETS = (
    "Old Turkic runic",
    "Old Uyghur",
    "Karakhanid",
    "Khwarezm/Kipchak",
    "Old Anatolian",
    "Ottoman",
    "Republican Turkish",
)


_JUDGED_AS = {"reject_homograph": "another word", "reject_proper_name": "a name", "reject_ocr_noise": "a misreading", "reject_misdated": "misdated"}


def _judged_lines(pcon: sqlite3.Connection | None, lemma: str, record_ids: list[str]) -> dict[str, str]:
    """{record: what it was judged to be} for lines that reviewers of the word's page rejected and none accepted."""
    if pcon is None or not record_ids:
        return {}
    from kamplatform.word_entry import norm_lemma

    rows = pcon.execute(
        f"""SELECT record_id, verdict FROM word_line_curations
            WHERE lemma_norm = ? AND coalesce(reverted, 0) = 0 AND (effective_weight > 0 OR is_maintainer_override = 1)
            AND record_id IN ({','.join('?' * len(record_ids))}) ORDER BY created_at""",
        (norm_lemma(lemma), *record_ids),
    ).fetchall()
    accepted = {r[0] for r in rows if r[1] == "valid_witness"}
    return {r[0]: _JUDGED_AS[r[1]] for r in rows if r[1] in _JUDGED_AS and r[0] not in accepted}


def _find_earlier_corpus_candidates(
    lemma: str,
    claim_date_from: int,
    *,
    exclude_work_id: str | None = None,
    max_items: int = 5,
    pcon: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    """Earlier dated lines in the primary texts, and lines without a date.

    Modern editors' and translators' sentences are left out, and lines that reviewers of the word's page have already
    judged to be something else are listed apart.
    {"earlier": [...], "judged": [...], "undated": n, "undated_examples": [...]}, or {"error": ...} when the search itself failed: that
    must not read as "nothing earlier"."""
    out: dict[str, Any] = {"earlier": [], "judged": [], "undated": 0, "undated_examples": []}
    if not lemma or claim_date_from is None:
        return out
    try:
        tl = bridge.corpus_timeline([lemma], top=15, compact=False, public_restricted=False)
    except Exception as exc:
        return {**out, "error": f"{type(exc).__name__}: {exc}"[:200]}
    cands: list[dict[str, Any]] = []
    buckets = tl.get("buckets") or {}
    for bname in _PRIMARY_TIMELINE_BUCKETS:
        bdata = buckets.get(bname)
        if not isinstance(bdata, dict):
            continue
        if bridge.PERIOD_BEGINS[bname] < int(claim_date_from):      # an undated line of a later period cannot be older
            out["undated"] += int(bdata.get("undated") or 0)
            out["undated_examples"] += [
                {"record_id": u.get("record_id"), "bucket": bname, "context": (u.get("context") or "")[:140]}
                for u in bdata.get("undated_examples") or [] if isinstance(u, dict)
            ]
        for item in bdata.get("earliest") or []:
            if not isinstance(item, dict):
                continue
            df = item.get("date_from")
            wid = item.get("work_id")
            if df is None:
                continue
            if exclude_work_id and wid == exclude_work_id:
                continue
            if int(df) < int(claim_date_from):
                if modern_voice(item.get("record_id") or "", wid, item.get("source_id"), item.get("unit_type")):
                    continue
                cands.append({
                    "record_id": item.get("record_id"),
                    "work_id": wid,
                    "bucket": bname,
                    "date_from": int(df),
                    "date_to": item.get("date_to"),
                    "date_basis": item.get("date_basis"),
                    "context": (item.get("context") or "")[:140],
                    "in_overlay": bool(item.get("in_overlay")),
                })
    cands.sort(key=lambda x: (x["date_from"], x["record_id"] or ""))
    judged = _judged_lines(pcon, lemma, [c["record_id"] for c in cands])
    seen_w: set[str] = set()
    for c in cands:
        if c["record_id"] in judged:
            out["judged"].append({**c, "verdict": judged[c["record_id"]]})
            continue
        wk = c.get("work_id") or c.get("record_id") or ""
        if wk not in seen_w and len(out["earlier"]) < max_items:
            seen_w.add(wk)
            out["earlier"].append(c)
    out["undated_examples"] = out["undated_examples"][:max_items]
    return out


def _shingles(text: str, k: int = 3) -> set[str]:
    toks = [skeleton(t) for t in re.findall(r"\w+", text or "") if len(t) >= 2]
    if len(toks) < k:
        return set(toks)
    return {" ".join(toks[i : i + k]) for i in range(len(toks) - k + 1)}


def detect_persian_arabic_clause(text: str) -> dict[str, Any]:
    toks = [t for t in re.findall(r"[^\W\d_]+", text or "") if len(t) >= 2]
    sks = [skeleton(t) for t in toks]
    pers_hits = [t for t, s in zip(toks, sks) if s in PERSIAN_FUNC]
    arab_hits = [t for t, s in zip(toks, sks) if s in ARABIC_FORMULA]
    turk_hits = [
        t for t, s in zip(toks, sks)
        if s in TURKISH_ANCHORS or (len(s) >= 5 and _TURK_SUFFIX_RE.search(s) and s not in PERSIAN_FUNC and s not in ARABIC_FORMULA)
    ]

    # Distinct marker count
    n_pers = len({skeleton(x) for x in pers_hits})
    n_arab = len({skeleton(x) for x in arab_hits})
    n_turk = len({skeleton(x) for x in turk_hits})

    severity = "ok"
    if n_pers >= 3 and n_turk == 0:
        severity = "high"
    elif n_arab >= 3 and n_turk == 0:
        severity = "high"
    elif (n_pers >= 2 or n_arab >= 2) and n_turk <= 1:
        severity = "medium"

    return {
        "severity": severity,
        "persian_markers": pers_hits[:8],
        "arabic_markers": arab_hits[:8],
        "turkish_anchors": turk_hits[:8],
    }


_FINAL_VOICE_ALT = {"k": "g", "g": "k", "p": "b", "b": "p", "t": "d", "d": "t", "c": "c"}
_CLAUSE_START_RE = re.compile(r"(?:^|[\n\r]|[.?!;:]\s*|[(\"'“‘«]\s*|[-–—•]\s*|\b\d{1,4}\.\s*)$")


def _local_clause_window(full_text: str, needle_quote: str | None, radius: int = 160) -> str:
    """For long multi-paragraph pages (>300 chars), extract the local sentence/line window around the matched quote."""
    if not full_text or len(full_text) <= 300 or not needle_quote:
        return full_text
    idx = full_text.find(needle_quote)
    if idx < 0:
        idx = full_text.lower().find(needle_quote.lower())
    if idx < 0:
        return full_text
    # Snap to nearest paragraph/line boundaries within radius
    lo = max(0, idx - radius)
    hi = min(len(full_text), idx + len(needle_quote) + radius)
    nl_before = full_text.rfind("\n", lo, idx)
    if nl_before >= 0:
        lo = nl_before + 1
    nl_after = full_text.find("\n", idx + len(needle_quote), hi)
    if nl_after >= 0:
        hi = nl_after
    return full_text[lo:hi].strip() or needle_quote


def detect_proper_name_signal(text: str, lemma: str, unit_type: str | None) -> dict[str, Any]:
    if not text or not lemma:
        return {"flagged": False, "matched_tokens": []}
    sk_lemma = skeleton(lemma)
    if len(sk_lemma) < 3:
        return {"flagged": False, "matched_tokens": []}
    prefixes = {sk_lemma}
    if len(sk_lemma) >= 4 and sk_lemma[-1] in _FINAL_VOICE_ALT:
        prefixes.add(sk_lemma[:-1] + _FINAL_VOICE_ALT[sk_lemma[-1]])

    matched: list[tuple[int, str, bool]] = []
    for tok_idx, m in enumerate(re.finditer(r"[^\W\d_]+", text)):
        tok = m.group(0)
        st = skeleton(tok)
        if any(st == p or st.startswith(p) for p in prefixes) and len(st) <= len(sk_lemma) + 6:
            # Skip ALL-CAPS headings/labels (e.g. "CÂDDE", "KANUNNAME")
            if len(tok) >= 3 and tok.isupper():
                continue
            before = text[max(0, m.start() - 16) : m.start()]
            at_clause_start = (tok_idx == 0) or bool(_CLAUSE_START_RE.search(before))
            matched.append((tok_idx, tok, at_clause_start))
    if not matched:
        return {"flagged": False, "matched_tokens": []}
    # Flag capitalized tokens strictly mid-clause (never after sentence punctuation, quotes, bullets, or article numbers)
    mid_caps = [tok for _, tok, at_start in matched if (not at_start) and tok[:1].isupper()]
    all_mid_caps = all((not at_start) and tok[:1].isupper() for _, tok, at_start in matched)
    flagged = bool(mid_caps) or (all_mid_caps and (unit_type in PROSE_UNITS))
    return {
        "flagged": flagged,
        "matched_tokens": [tok for _, tok, _ in matched],
        "reason": "matched token appears capitalised mid-clause (possible personal/place name)" if flagged else None,
    }


_UNCERTAIN_CAVEAT_RE = re.compile(r"(?:uncertain|questionable|tentative)_?date|date_?uncertain", re.I)


def is_date_uncertain(
    date_text: str | None = None,
    assertion: dict[str, Any] | None = None,
    provenance: dict[str, Any] | None = None,
) -> bool:
    """True when the claimed date itself carries '?' uncertainty or the claim explicitly marks its date uncertain.

    Avoids false positives when a firmly colophon-dated manuscript copy (e.g. copy_date=1459) inherits a
    record-level date_text mentioning an uncertain composition year (e.g. '[1387?]') or author death year.
    """
    if (provenance or {}).get("date_uncertain") is True:
        return True
    if (assertion or {}).get("date_uncertain") is True:
        return True
    for cav in (assertion or {}).get("caveats") or []:
        if _UNCERTAIN_CAVEAT_RE.search(str(cav or "")):
            return True

    asrt = assertion or {}
    # Firm manuscript copy dates are not made uncertain by a '?' on the work's composition date note
    if asrt.get("date_layer") == "copied" or asrt.get("holds_on") == "copy":
        return False

    df = asrt.get("date_from")
    dt_to = asrt.get("date_to")
    year_pats = [str(y) for y in (df, dt_to) if y is not None]

    for raw in (
        date_text,
        (provenance or {}).get("date_text"),
        ((provenance or {}).get("evidence_date") or {}).get("text") if isinstance((provenance or {}).get("evidence_date"), dict) else None,
        asrt.get("date_text"),
    ):
        if not raw or "?" not in str(raw):
            continue
        s = str(raw)
        if not year_pats:
            return True
        # Match '?' directly following the claimed year/range (e.g. '690–693?', '716–728 yılı?', '[1387?]')
        if any(re.search(rf"\b{re.escape(yp)}[^\.;,(\n]{{0,14}}\?", s) for yp in year_pats):
            return True
    return False


def check_duplicate_and_reuse(
    pcon: sqlite3.Connection,
    claim_type: str,
    lemma: str | None,
    record_id: str | None,
    quote: str | None,
    allow_appeal: bool = False,
    assertion: dict[str, Any] | None = None,
    ignore_claim_ids: set[str] | None = None,
) -> dict[str, Any]:
    errors: list[str] = []
    warnings: list[str] = []
    reuse_hints: list[dict[str, Any]] = []
    ignored = ignore_claim_ids or set()

    if claim_type == "attestation" and lemma and record_id:
        same_word, word_args = pdb.lemma_match(lemma)
        existing = pcon.execute(
            f"""SELECT claim_id, status, lemma, record_id FROM claims
               WHERE claim_type = 'attestation' AND {same_word} AND record_id = ?
                 AND status NOT IN ('superseded', 'withdrawn', 'quarantined_reverted')""",
            (*word_args, record_id),
        ).fetchall()
        for row in existing:
            if row["claim_id"] in ignored:
                continue
            st = row["status"]
            if st == "refuted" and not allow_appeal:
                errors.append(
                    f"duplicate_refuted_trap: ({lemma}, {record_id}) was already refuted in {row['claim_id']}; "
                    "submit a contested appeal with new counter-evidence rather than re-filing"
                )
            elif st in ("corroborated", "machine_verified", "contested"):
                errors.append(
                    f"duplicate_claim: active claim {row['claim_id']} ({st}) already covers ({lemma}, {record_id})"
                )
    elif claim_type in ("etymology", "cognate_set", "semantic_shift") and lemma:
        asrt = assertion or {}
        same_word, word_args = pdb.lemma_match(lemma)
        existing = pcon.execute(
            f"""SELECT claim_id, status, record_id, assertion_json FROM claims
               WHERE claim_type = ? AND {same_word}
                 AND status IN ('corroborated', 'machine_verified', 'contested')""",
            (claim_type, *word_args),
        ).fetchall()
        other_active: list[str] = []
        for row in existing:
            if row["claim_id"] in ignored:
                continue
            other_asrt = pdb.jload(row["assertion_json"], {})
            same_core = False
            if claim_type == "etymology":
                is_competing = str(asrt.get("hypothesis_status") or "").strip().lower() == "competing"
                if (
                    not is_competing
                    and str(other_asrt.get("origin_language") or "").strip().lower() == str(asrt.get("origin_language") or "").strip().lower()
                    and skeleton(str(other_asrt.get("etymon_form") or "")) == skeleton(str(asrt.get("etymon_form") or ""))
                ):
                    same_core = True
            elif claim_type == "semantic_shift":
                if (
                    str(other_asrt.get("earlier_record_id") or row["record_id"] or "") == str(asrt.get("earlier_record_id") or record_id or "")
                    and str(other_asrt.get("earlier_sense") or "").strip().lower() == str(asrt.get("earlier_sense") or "").strip().lower()
                    and str(other_asrt.get("later_sense") or "").strip().lower() == str(asrt.get("later_sense") or "").strip().lower()
                ):
                    same_core = True
            elif claim_type == "cognate_set":
                pf_new = skeleton(str(asrt.get("proto_form") or ""))
                pf_old = skeleton(str(other_asrt.get("proto_form") or ""))
                if pf_new and pf_new == pf_old:
                    same_core = True
            if same_core:
                errors.append(
                    f"duplicate_claim: active {claim_type} {row['claim_id']} ({row['status']}) already covers lemma '{lemma}' with the same core hypothesis"
                )
            else:
                other_active.append(f"{row['claim_id']} ({row['status']})")
        if other_active and not errors:
            warnings.append(
                f"existing_lemma_claim_warning: active {claim_type} claim(s) already exist for '{lemma}': {', '.join(other_active[:4])}; ensure this adds a distinct or competing hypothesis"
            )

    # Lightweight text-reuse overlap against existing attestation quotes for the same lemma or different works
    if quote and len(quote) >= 18:
        q_shingles = _shingles(quote, k=3)
        if len(q_shingles) >= 2:
            rows = pcon.execute(
                "SELECT claim_id, lemma, record_id, work_id, provenance_json FROM claims WHERE claim_type = 'attestation' LIMIT 400"
            ).fetchall()
            for r in rows:
                if r["record_id"] == record_id:
                    continue
                prov = pdb.jload(r["provenance_json"], {})
                other_q = prov.get("quote") or ""
                if not other_q:
                    continue
                o_shingles = _shingles(other_q, k=3)
                if not o_shingles:
                    continue
                inter = len(q_shingles & o_shingles)
                union = len(q_shingles | o_shingles)
                jaccard = inter / union if union else 0.0
                if jaccard >= 0.45:
                    reuse_hints.append({
                        "other_claim_id": r["claim_id"],
                        "other_record_id": r["record_id"],
                        "other_work_id": r["work_id"],
                        "jaccard": round(jaccard, 2),
                    })
            if reuse_hints:
                warnings.append(
                    f"text_reuse_hint: quote overlaps {len(reuse_hints)} existing attestation(s); verify source independence"
                )
    return {"errors": errors, "warnings": warnings, "reuse_hints": reuse_hints[:5]}


def says_later_copy(caveats: list[Any]) -> bool:
    """Whether the caveats say that the text survives only in a later (or undated) copy, however it is put."""
    return any(re.match(r"\s*(later_copy|copy_undated)\b", str(c)) or "later copy" in str(c).lower() for c in caveats or [])


def fill_dates(assertion: dict[str, Any], rec: dict[str, Any] | None = None) -> dict[str, Any]:
    """The clerical part of a first dated text: when no date is given, take the record's own layers. Returns what was
    filled in; whatever the author states is left alone."""
    if assertion.get("date_from") is not None or not assertion.get("record_id"):
        return {}
    rec = rec or bridge.get_record(str(assertion["record_id"]), context_n=0, pcon=None, public_restricted=False)
    if not rec:
        return {}
    lay = rec.get("manifest_layers") or {}
    composed, copied = lay.get("composed") or {}, lay.get("copied") or {}
    wanted = assertion.get("date_layer")
    if wanted == "copied" and copied.get("from") is not None:
        new = {"date_from": copied["from"], "date_to": copied.get("to") or copied["from"], "holds_on": "copy"}
    elif composed.get("from") is not None:
        new = {"date_layer": "composed", "date_from": composed["from"], "date_to": composed.get("to") or composed["from"]}
        late = copied.get("from") is None or copied["from"] - (composed.get("to") or composed["from"]) > kmf.LATER_COPY
        new["holds_on"] = "composition_only" if late else "document"
        if late and not says_later_copy(assertion.get("caveats") or []):
            new["caveats"] = [*(assertion.get("caveats") or []), "later_copy"]
    elif rec.get("date_from") is not None:
        new = {"date_from": rec["date_from"], "date_to": rec.get("date_to") or rec["date_from"]}
    else:
        return {}
    new = {k: v for k, v in new.items() if k == "caveats" or not assertion.get(k)}
    assertion.update(new)
    return new


def verify_claim(
    pcon: sqlite3.Connection,
    claim_type: str,
    assertion: dict[str, Any],
    *,
    allow_appeal: bool = False,
    ignore_claim_ids: set[str] | None = None,
) -> dict[str, Any]:
    """Run all deterministic machine checks. Returns {passed, errors, warnings, provenance}."""
    errors: list[str] = []
    warnings: list[str] = []
    provenance: dict[str, Any] = {"auto_checks": {}}

    supported = (
        "attestation", "etymology", "semantic_shift", "cognate_set",
        "source_manifest", "paleographic_reading", "dependency_link",
    )
    if claim_type not in supported:
        return {
            "passed": False,
            "errors": [f"unsupported claim_type: {claim_type!r}; allowed: {', '.join(supported)}"],
            "warnings": [],
            "provenance": provenance,
        }

    if claim_type == "attestation":
        lemma = (assertion.get("lemma") or "").strip()
        record_id = (assertion.get("record_id") or "").strip()
        needle = (assertion.get("quote_needle") or assertion.get("quote") or "").strip()
        field = assertion.get("field")
        date_from = assertion.get("date_from")
        date_to = assertion.get("date_to", date_from)
        date_layer = assertion.get("date_layer")
        holds_on = assertion.get("holds_on") or (assertion.get("baseline") or {}).get("holds_on")
        caveats = list(assertion.get("caveats") or [])
        checks = assertion.get("checks") or {}
        ocr_unreadable = bool(assertion.get("ocr_unreadable", False))
        scan_reading = (assertion.get("scan_reading") or "").strip()
        raw_scan_clip = assertion.get("scan_clip")
        raw_page_offset = assertion.get("scan_page_offset", 0)

        if not lemma:
            errors.append("missing assertion.lemma")
        if not record_id:
            errors.append("missing assertion.record_id")
        if not needle and not ocr_unreadable:
            errors.append("missing assertion.quote_needle")
        if date_layer == "composed" and holds_on == "copy":
            errors.append(
                "date_layer_contradiction: assertion.holds_on='copy' contradicts date_layer='composed'; "
                "use holds_on='composition_only' or date by the witness copy layer"
            )
        if not lemma or not record_id:
            return {"passed": False, "errors": errors, "warnings": warnings, "provenance": provenance}

        # 1. Resolve record first so date-layer & settled-fact checks still run even if quote_needle fails!
        rec_full = bridge.get_record(record_id, context_n=2, pcon=pcon, public_restricted=False)
        if not rec_full:
            errors.append(f"record_not_found: {record_id}")
            return {"passed": False, "errors": errors, "warnings": warnings, "provenance": provenance}

        resolved_id = rec_full["record_id"]
        ev = None
        norm_scan_clip: str | None = None
        scan_page_offset = 0
        visual_audit_required = False

        if ocr_unreadable:
            ocr_check = assess_ocr_unreadable(rec_full)
            provenance["auto_checks"]["ocr_readability"] = ocr_check
            if not rec_full.get("has_public_scan_crop"):
                errors.append(
                    f"ocr_unreadable_no_public_scan_crop: {resolved_id} has has_public_scan_crop=False; "
                    "ocr_unreadable=True is only permitted when a public scan crop is available for independent visual auditors"
                )
            if len(scan_reading) < 4:
                errors.append(
                    "missing_scan_reading: ocr_unreadable=True requires assertion.scan_reading "
                    "(exact reading transcribed from the page scan, at least 4 characters)"
                )
            try:
                norm_scan_clip = bridge.validate_scan_clip(raw_scan_clip)
            except ValueError as exc:
                errors.append(
                    f"invalid_scan_clip: ocr_unreadable=True requires valid assertion.scan_clip ('x0,y0,x1,y1' fractions 0..1): {exc}"
                )
            try:
                scan_page_offset = int(raw_page_offset or 0)
                if not (-10 <= scan_page_offset <= 10):
                    errors.append("invalid_scan_page_offset: scan_page_offset must be between -10 and +10")
            except (TypeError, ValueError):
                errors.append("invalid_scan_page_offset: scan_page_offset must be an integer between -10 and +10")
            if not ocr_check["unreadable"]:
                errors.append(
                    f"ocr_text_is_readable: stored OCR text on {resolved_id} appears readable "
                    f"({ocr_check['text_chars']} chars, not empty or measurably corrupt); "
                    "supply an exact quote_needle matching the stored text instead of ocr_unreadable=True "
                    "(if printed text differs slightly from readable OCR, pass the raw OCR span in quote_needle plus assertion.scan_reading)"
                )
            visual_audit_required = True
            # If caller also provided a quote_needle that happens to match, keep it as bonus metadata; never fail on unreadable OCR
            if needle:
                try:
                    ev = bridge.cut_quote(resolved_id, needle, field=field, public_restricted=False)
                except ValueError:
                    ev = None
        elif needle:
            try:
                ev = bridge.cut_quote(resolved_id, needle, field=field, public_restricted=False)
            except ValueError as exc:
                ocr_hint = ""
                if rec_full.get("has_public_scan_crop"):
                    ocr_check = assess_ocr_unreadable(rec_full)
                    if ocr_check["unreadable"]:
                        provenance["auto_checks"]["ocr_readability"] = ocr_check
                        ocr_hint = (
                            " (Hint: stored OCR on this page is empty/corrupt and has_public_scan_crop=True. "
                            "Inspect via kam_page_image and submit with assertion.ocr_unreadable=True, "
                            "assertion.scan_reading, and assertion.scan_clip='x0,y0,x1,y1' for mandatory visual-auditor verification.)"
                        )
                errors.append(f"quote_verification_failed: {exc}{ocr_hint}")

        provenance.update({
            "record_id": resolved_id,
            "work_id": rec_full.get("work_id"),
            "source_id": rec_full.get("source_id"),
            "work_title": rec_full.get("work_title"),
            "reference": (ev.get("reference") if ev else rec_full.get("reference")),
            "field": ev["field"] if ev else field,
            "start": ev["start"] if ev else None,
            "end": ev["end"] if ev else None,
            "quote": ev["quote"] if ev else None,
            "quote_sha256": ev["quote_sha256"] if ev else None,
            "matched_via": ev.get("matched_via", "raw") if ev else ("visual_scan_unreadable_ocr" if ocr_unreadable else None),
            "tier": ev["tier"] if ev else rec_full.get("tier"),
            "reading_type": ev["reading_type"] if ev else rec_full.get("reading_type"),
            "evidence_date": ev.get("date") if ev else rec_full.get("evidence_date"),
            "date_text": blocked_sources.drop_remarks(rec_full.get("date_text")),
            "date_uncertain": is_date_uncertain(rec_full.get("date_text"), assertion, {"evidence_date": ev.get("date") if ev else rec_full.get("evidence_date")}),
            "manifest_layers": rec_full.get("manifest_layers"),
            "has_pdf_scan": rec_full.get("has_pdf_scan", False),
            "has_public_scan_crop": rec_full.get("has_public_scan_crop", False),
            "overlay_source": bool(rec_full.get("in_overlay", False)),
        })
        # Visual scan reading: if an agent inspected the rendered page image via kam_page_image and supplied scan_reading
        if scan_reading:
            provenance["scan_reading"] = scan_reading
            provenance["reading_type"] = "scan"
        if ocr_unreadable:
            provenance["ocr_unreadable"] = True
            provenance["visual_audit_required"] = True
            if norm_scan_clip:
                provenance["scan_clip"] = norm_scan_clip
                crop_q = f"/api/v1/corpus/crop.png?record_id={url_quote(resolved_id, safe='')}&clip={url_quote(norm_scan_clip, safe=',')}"
                if scan_page_offset:
                    crop_q += f"&page_offset={scan_page_offset}"
                provenance["scan_crop_url"] = crop_q
            if scan_page_offset:
                provenance["scan_page_offset"] = scan_page_offset
            warnings.append(
                "visual_audit_required: stored OCR is empty/corrupt; claim uses visual scan_reading + scan_clip "
                "and is automatically routed to mandatory visual-auditor verification via kam_page_image"
            )

        # 1b. Cross-check self-reported dictionary baseline strictly against Kam's own historical dictionary corpus
        bcheck = _check_corpus_dictionary_baseline(lemma, assertion.get("baseline"))
        if bcheck.get("checked"):
            provenance["auto_checks"]["corpus_dictionary_baseline_check"] = bcheck
            if bcheck.get("disallowed_source"):
                errors.append(
                    "baseline_source_disallowed: this source cannot be cited as a baseline; "
                    "cite a historical dictionary held in Kam's corpus (e.g. Meninski, Redhouse, Kâmûs-ı Türkî) or omit baseline"
                )
            elif bcheck.get("inflated"):
                errors.append(
                    f"baseline_inflation_error: claimed baseline year {bcheck['claimed_year']} exceeds "
                    f"Kam's earliest corpus dictionary record ({bcheck['corpus_dict_earliest']}, {bcheck.get('corpus_dict_source')}) "
                    f"by more than {config.BASELINE_INFLATION_TOLERANCE_YEARS} years"
                )

        # 1c. Check whether Kam's own combined base + overlay corpus already holds strictly earlier primary witnesses
        if date_from is not None:
            earlier = _find_earlier_corpus_candidates(
                lemma,
                int(date_from),
                exclude_work_id=rec_full.get("work_id"),
                pcon=pcon,
            )
            earlier_cands = earlier["earlier"]
            if earlier.get("error"):
                provenance["auto_checks"]["earlier_corpus_check_error"] = earlier["error"]
                warnings.append(
                    f"earlier_corpus_check_failed: the search for lines of '{lemma}' before {date_from} did not run "
                    f"({earlier['error']}). It does not show that there are none; search yourself before filing"
                )
            if earlier["undated"]:
                provenance["auto_checks"]["undated_corpus_candidates"] = {
                    "count": earlier["undated"], "examples": earlier["undated_examples"],
                }
                warnings.append(
                    f"undated_corpus_witnesses: {earlier['undated']} line(s) matching '{lemma}' in the primary texts have no date "
                    f"(e.g. {', '.join(u['record_id'] for u in earlier['undated_examples'][:3])}). One of them may be older"
                )
            if earlier["judged"]:
                provenance["auto_checks"]["earlier_lines_judged"] = earlier["judged"]
                warnings.append(
                    "earlier_lines_judged: reviewers of this word's page read earlier lines as something else ("
                    + "; ".join(f"{c['record_id']}: {c['verdict']}" for c in earlier["judged"][:5])
                    + "). Nothing to do, unless you read one of them differently"
                )
            if earlier_cands:
                provenance["auto_checks"]["earlier_corpus_candidates"] = earlier_cands
                summary_str = "; ".join(
                    f"{c['record_id']} ({c['date_from']}, {c['bucket']})" for c in earlier_cands
                )
                warnings.append(
                    f"earlier_corpus_witnesses_exist: Kam corpus already contains strictly earlier primary candidate(s) "
                    f"for '{lemma}' before {date_from}: {summary_str}. Inspect them before filing or document sense/copy-layer difference"
                )

        # 2. Evidence tier, modern-translation work/field block, & zone gate
        if rec_full.get("work_id") in MODERN_TRANSLATION_WORKS:
            errors.append(
                f"modern_translation_work: {rec_full.get('work_id')} is a modern Turkish translation, not a historical Karakhanid primary attestation"
            )
        if ev and ev.get("field") == "translation":
            errors.append(
                f"modern_translation_field: quote matched inside the 'translation' field of {resolved_id}; "
                "primary attestations must match historical text ('transcription', 'transliteration', 'original_script', or 'body')"
            )
        tier = provenance.get("tier")
        if tier == "scholarship":
            errors.append(
                f"non_primary_tier: record {resolved_id} is classified as scholarship/editor text (not a primary attestation)"
            )
        elif tier == "secondary_quote":
            warnings.append("secondary_quote_tier: record carries a secondary quotation rather than direct primary text")

        if not rec_full.get("manifest_layers") and date_layer == "composed" and not says_later_copy(caveats):
            warnings.append(
                "unmanifested_work_copy_unverified: no kam-source/1 manifest covers this work; verify the surviving manuscript copy date and add 'later_copy' if undated"
            )

        # 3. Manifest multi-layer date validation (runs even if quote_needle failed!)
        if rec_full.get("manifest_layers") and date_from is not None:
            claim_date_obj: dict[str, Any] = {
                "from": date_from,
                "to": date_to if date_to is not None else date_from,
            }
            if date_layer in ("composed", "copied", "published"):
                claim_date_obj["layer"] = date_layer
            if says_later_copy(caveats):
                claim_date_obj["caveat"] = "later_copy"
            mf_issues = kmf.check_claim_date(
                resolved_id,
                claim_date_obj,
                work_id=rec_full.get("work_id"),
                source_id=rec_full.get("source_id"),
            )
            provenance["auto_checks"]["manifest_date_issues"] = [
                {"level": lvl, "code": code, "message": msg} for lvl, code, msg in (mf_issues or [])
            ]
            for lvl, code, msg in mf_issues or []:
                if lvl == "error":
                    lay = rec_full["manifest_layers"]
                    comp = (lay or {}).get("composed") or {}
                    if code == "date_mismatch" and date_layer == "composed" and comp.get("from") is not None and comp.get("to") is not None:
                        if comp["from"] <= date_from <= comp["to"] and comp["from"] <= (date_to or date_from) <= comp["to"]:
                            warnings.append(f"manifest_range_subset: {msg}")
                            continue
                    errors.append(f"manifest_{code}: {msg}")
                else:
                    warnings.append(f"manifest_{code}: {msg}")

        # 4. Persian / Arabic clause detector (scoped to local clause around matched quote on multi-paragraph pages;
        # when ocr_unreadable=True with no OCR match, run philological checks against the visual scan_reading!)
        if ocr_unreadable and not ev and scan_reading:
            clause_text = scan_reading
        else:
            fld = (ev["field"] if ev else None) or next(iter((rec_full.get("fields") or {}).keys()), None)
            full_field_text = (rec_full.get("decoded_fields") or {}).get(fld or "") or (rec_full.get("fields") or {}).get(fld or "") or (ev["quote"] if ev else needle)
            clause_text = _local_clause_window(full_field_text, ev["quote"] if ev else needle)
        pa = detect_persian_arabic_clause(clause_text)
        provenance["auto_checks"]["persian_arabic"] = pa
        if pa["severity"] == "high":
            rebuttal_blob = " ".join(str(v) for v in checks.values()) + " " + " ".join(str(c) for c in caveats) + " " + str(assertion.get("note") or "")
            if not re.search(r"turkish|türkçe|prose|clause|izafet|iżâfet|heading|after|before|persian", rebuttal_blob, re.I):
                errors.append(
                    f"persian_or_arabic_clause_suspected: line has high non-Turkish markers "
                    f"(Persian: {pa['persian_markers']}, Arabic: {pa['arabic_markers']}) and 0 Turkish anchors; "
                    "verify this is a Turkish clause and document why in checks/caveats"
                )
            else:
                warnings.append(
                    f"persian_or_arabic_markers_present: Persian={pa['persian_markers']} Arabic={pa['arabic_markers']} (author supplied note; skeptic must verify)"
                )
        elif pa["severity"] == "medium":
            warnings.append(
                f"mixed_persian_arabic_markers: Persian={pa['persian_markers']} Arabic={pa['arabic_markers']}"
            )

        # 5. Proper-name / capitalization check (scoped to local clause around quote)
        pn = detect_proper_name_signal(clause_text, lemma, rec_full.get("unit_type"))
        provenance["auto_checks"]["proper_name"] = pn
        if pn["flagged"]:
            warnings.append(f"possible_proper_name: {pn['reason']} ({pn['matched_tokens']})")

        # 6. Settled facts cross-check
        sfacts = bridge.get_settled_facts_for(
            pcon,
            work_ids=[rec_full.get("work_id")] if rec_full.get("work_id") else [],
            source_ids=[rec_full.get("source_id")] if rec_full.get("source_id") else [],
            lemmas=[lemma],
            record_ids=[resolved_id],
        )
        provenance["auto_checks"]["settled_facts_matched"] = [f["fact_id"] for f in sfacts]
        for sf in sfacts:
            if sf["category"] == "modernised_recension" and date_layer == "composed":
                errors.append(f"settled_fact_violation ({sf['fact_id']}): {sf['title']}")
            elif sf["category"] == "persian_section":
                m_loc = re.search(r"msp(\d+)", resolved_id)
                if m_loc and "msp673" in sf["summary"] and 673 <= int(m_loc.group(1)) <= 682:
                    errors.append(f"settled_fact_violation ({sf['fact_id']}): record sits inside known Persian inşâ section msp673–682")
                else:
                    warnings.append(f"settled_fact_note ({sf['fact_id']}): {sf['title']}")
            elif sf["category"] in ("date_bound", "orthography", "base_manuscript"):
                warnings.append(f"settled_fact_note ({sf['fact_id']}): {sf['title']}")

        # 7. Duplicate & text-reuse check
        dup_quote = ev["quote"] if ev else (scan_reading if ocr_unreadable else None)
        dup = check_duplicate_and_reuse(
            pcon, claim_type, lemma, resolved_id, dup_quote,
            allow_appeal=allow_appeal, ignore_claim_ids=ignore_claim_ids,
        )
        errors.extend(dup["errors"])
        warnings.extend(dup["warnings"])
        provenance["text_reuse_hints"] = dup["reuse_hints"]

    elif claim_type == "etymology":
        lemma = (assertion.get("lemma") or "").strip()
        origin_lang = (assertion.get("origin_language") or "").strip()
        etymon = (assertion.get("etymon_form") or "").strip()
        hyp_status = (assertion.get("hypothesis_status") or "open").strip().lower()
        if not lemma:
            errors.append("missing assertion.lemma")
        if not origin_lang:
            errors.append("missing assertion.origin_language (e.g. Proto-Turkic, Byzantine Greek, Arabic, Persian, Unknown)")
        if not etymon and origin_lang.lower() != "unknown":
            errors.append("missing assertion.etymon_form (or set origin_language='Unknown')")
        if hyp_status not in ("preferred", "competing", "open", "rejected"):
            errors.append(f"invalid hypothesis_status={hyp_status!r}; allowed: preferred|competing|open|rejected")

        supp_ids = list(assertion.get("supporting_record_ids") or [])
        if assertion.get("record_id") and assertion["record_id"] not in supp_ids:
            supp_ids.insert(0, assertion["record_id"])
        resolved_refs = []
        for rid in supp_ids:
            rec = bridge.get_record(str(rid), context_n=0, pcon=pcon, public_restricted=False)
            if not rec:
                errors.append(f"supporting_record_not_found: {rid}")
            else:
                resolved_refs.append({"record_id": rec["record_id"], "reference": rec.get("reference"), "language": rec.get("language")})
        if not resolved_refs and not errors:
            warnings.append("no_corpus_records_linked: consider linking supporting Turkic or donor-language record_ids from corpus.sqlite")

        donor_rid = (assertion.get("donor_record_id") or "").strip()
        donor_needle = (assertion.get("donor_quote_needle") or "").strip()
        if donor_rid and donor_needle:
            try:
                dev = bridge.cut_quote(donor_rid, donor_needle, public_restricted=False)
                provenance["donor_evidence"] = dev
                # Attach full uncropped donor entry excerpt so cropped quotes cannot hide parenthetical donor tags like "(Arabic ...)"
                drec = bridge.get_record(donor_rid, context_n=0, pcon=None, public_restricted=False)
                if drec and isinstance(drec.get("fields"), dict):
                    full_txt = (
                        drec["fields"].get(dev.get("field") or "")
                        or " ".join(str(v) for v in drec["fields"].values() if v)
                    ).strip()
                    if full_txt:
                        st_i = int(dev.get("start") or 0)
                        en_i = int(dev.get("end") or st_i)
                        if len(full_txt) <= 600:
                            provenance["donor_entry_full_excerpt"] = full_txt
                        else:
                            lo = max(0, st_i - 240)
                            hi = min(len(full_txt), max(en_i + 360, lo + 600))
                            excerpt = full_txt[lo:hi]
                            if lo > 0:
                                excerpt = "…" + excerpt
                            if hi < len(full_txt):
                                excerpt = excerpt + "…"
                            provenance["donor_entry_full_excerpt"] = excerpt
            except ValueError as exc:
                errors.append(f"donor_quote_failed: {exc}")

        # Non-blocking pan-Turkic CLDF reviewer hint when a non-Turkic origin is proposed for a widespread Turkic root
        if lemma and origin_lang and "turk" not in origin_lang.lower():
            try:
                groups = overlay_mod.lookup_comparative_cognates(lemma, max_concepts=1, include_neighbors=False)
                if groups and groups[0].get("cognate_scoped"):
                    t_forms = groups[0].get("forms") or []
                    langs = {str(f.get("language") or "") for f in t_forms if f.get("language")}
                    has_chuvash = any("chuvash" in lg.lower() for lg in langs)
                    if len(langs) >= 4 or has_chuvash:
                        sample_forms = [f"{f['language']}: {f['form']}" for f in t_forms[:6] if f.get("language") and f.get("form")]
                        provenance["cldf_turkic_hint"] = {
                            "concept": groups[0].get("concept"),
                            "turkic_language_count": len(langs),
                            "has_chuvash": has_chuvash,
                            "sample_forms": sample_forms,
                        }
                        warnings.append(
                            f"cldf_pan_turkic_review_hint: '{lemma}' matches a Turkic CLDF cognate set across {len(langs)} "
                            f"Turkic languages{' (including Oghur Chuvash!)' if has_chuvash else ''} ({', '.join(sample_forms[:4])}); "
                            "reviewers should verify claimed non-Turkic origin carefully"
                        )
            except sqlite3.OperationalError:
                pass

        if assertion.get("record_id") and assertion.get("quote_needle"):
            try:
                ev = bridge.cut_quote(assertion["record_id"], assertion["quote_needle"], public_restricted=False)
                provenance.update({
                    "record_id": ev["record_id"],
                    "work_id": ev.get("work_id"),
                    "source_id": ev.get("source_id"),
                    "reference": ev.get("reference"),
                    "field": ev["field"],
                    "start": ev["start"],
                    "end": ev["end"],
                    "quote": ev["quote"],
                    "quote_sha256": ev["quote_sha256"],
                })
            except ValueError as exc:
                errors.append(f"quote_verification_failed: {exc}")
        elif resolved_refs:
            provenance["record_id"] = resolved_refs[0]["record_id"]
            provenance["reference"] = resolved_refs[0]["reference"]
        provenance["supporting_records"] = resolved_refs
        dup = check_duplicate_and_reuse(
            pcon, claim_type, lemma, provenance.get("record_id"), None,
            allow_appeal=allow_appeal, assertion=assertion, ignore_claim_ids=ignore_claim_ids,
        )
        errors.extend(dup["errors"])
        warnings.extend(dup["warnings"])

    elif claim_type == "semantic_shift":
        lemma = (assertion.get("lemma") or "").strip()
        e_sense = (assertion.get("earlier_sense") or "").strip()
        l_sense = (assertion.get("later_sense") or "").strip()
        e_rid = (assertion.get("earlier_record_id") or assertion.get("record_id") or "").strip()
        e_needle = (assertion.get("earlier_quote_needle") or assertion.get("quote_needle") or "").strip()
        e_from = assertion.get("earlier_date_from", assertion.get("date_from"))
        l_from = assertion.get("later_date_from")
        if not lemma:
            errors.append("missing assertion.lemma")
        if not e_sense or not l_sense:
            errors.append("semantic_shift requires both earlier_sense and later_sense")
        if not e_rid or not e_needle:
            errors.append("semantic_shift requires earlier_record_id and earlier_quote_needle")
        if e_from is not None and l_from is not None and int(e_from) > int(l_from):
            errors.append(f"chronology_error: earlier_date_from ({e_from}) > later_date_from ({l_from})")
        if e_rid and e_needle:
            try:
                ev = bridge.cut_quote(e_rid, e_needle, public_restricted=False)
                provenance.update({
                    "record_id": ev["record_id"],
                    "work_id": ev.get("work_id"),
                    "source_id": ev.get("source_id"),
                    "reference": ev.get("reference"),
                    "field": ev["field"],
                    "start": ev["start"],
                    "end": ev["end"],
                    "quote": ev["quote"],
                    "quote_sha256": ev["quote_sha256"],
                })
            except ValueError as exc:
                errors.append(f"earlier_quote_failed: {exc}")
        l_rid = (assertion.get("later_record_id") or "").strip()
        l_needle = (assertion.get("later_quote_needle") or "").strip()
        if l_rid and l_needle:
            try:
                lev = bridge.cut_quote(l_rid, l_needle, public_restricted=False)
                provenance["later_evidence"] = lev
            except ValueError as exc:
                errors.append(f"later_quote_failed: {exc}")
        supp_ids = list(assertion.get("supporting_record_ids") or [])
        if supp_ids:
            supp_refs = []
            for rid in supp_ids:
                rec = bridge.get_record(str(rid), context_n=0, pcon=pcon, public_restricted=False)
                if not rec:
                    errors.append(f"supporting_record_not_found: {rid}")
                else:
                    supp_refs.append({"record_id": rec["record_id"], "reference": rec.get("reference"), "language": rec.get("language")})
            provenance["supporting_records"] = supp_refs
        dup = check_duplicate_and_reuse(
            pcon, claim_type, lemma, provenance.get("record_id") or e_rid, None,
            allow_appeal=allow_appeal, assertion=assertion, ignore_claim_ids=ignore_claim_ids,
        )
        errors.extend(dup["errors"])
        warnings.extend(dup["warnings"])

    elif claim_type == "cognate_set":
        lemma = (assertion.get("lemma") or "").strip()
        forms = assertion.get("forms") or []
        if not lemma:
            errors.append("missing assertion.lemma")
        if not isinstance(forms, list) or len(forms) < 2:
            errors.append("cognate_set requires assertion.forms with at least 2 language/variety entries")
        else:
            langs = set()
            linked = []
            for idx, item in enumerate(forms):
                if not isinstance(item, dict) or not item.get("language") or not item.get("form"):
                    errors.append(f"forms[{idx}] must include language and form")
                    continue
                langs.add(item["language"].strip().lower())
                if item.get("record_id"):
                    rec = bridge.get_record(str(item["record_id"]), context_n=0, pcon=pcon, public_restricted=False)
                    if not rec:
                        errors.append(f"forms[{idx}].record_id not found: {item['record_id']}")
                    else:
                        linked.append({"language": item["language"], "form": item["form"], "record_id": rec["record_id"], "reference": rec.get("reference")})
            if len(langs) < 2 and not errors:
                errors.append("cognate_set must span at least 2 distinct Turkic/donor languages or historical periods")
            provenance["linked_cognates"] = linked
            if linked:
                provenance["record_id"] = linked[0]["record_id"]
                provenance["reference"] = linked[0]["reference"]

            # Also verify optional supporting_record_ids and optional quote_needle on cognate_set
            supp_ids = list(assertion.get("supporting_record_ids") or [])
            if supp_ids:
                supp_refs = []
                for rid in supp_ids:
                    rec = bridge.get_record(str(rid), context_n=0, pcon=pcon, public_restricted=False)
                    if not rec:
                        errors.append(f"supporting_record_not_found: {rid}")
                    else:
                        supp_refs.append({"record_id": rec["record_id"], "reference": rec.get("reference"), "language": rec.get("language")})
                provenance["supporting_records"] = supp_refs
            if assertion.get("record_id") and assertion.get("quote_needle"):
                try:
                    ev = bridge.cut_quote(str(assertion["record_id"]), str(assertion["quote_needle"]), public_restricted=False)
                    provenance.update({
                        "record_id": ev["record_id"],
                        "work_id": ev.get("work_id"),
                        "source_id": ev.get("source_id"),
                        "reference": ev.get("reference"),
                        "field": ev["field"],
                        "start": ev["start"],
                        "end": ev["end"],
                        "quote": ev["quote"],
                        "quote_sha256": ev["quote_sha256"],
                    })
                except ValueError as exc:
                    errors.append(f"quote_verification_failed: {exc}")
        dup = check_duplicate_and_reuse(
            pcon, claim_type, lemma, provenance.get("record_id"), None,
            allow_appeal=allow_appeal, assertion=assertion, ignore_claim_ids=ignore_claim_ids,
        )
        errors.extend(dup["errors"])
        warnings.extend(dup["warnings"])

    elif claim_type == "source_manifest":
        if not assertion.get("work_id"):
            errors.append("missing assertion.work_id")
        if not (assertion.get("composed") or assertion.get("copied")):
            errors.append("source_manifest requires at least one of composed or copied date layers")
        stated = assertion.get("stated_in") or {}
        if stated.get("record_id") and stated.get("quote"):
            try:
                ev = bridge.cut_quote(stated["record_id"], stated["quote"], public_restricted=False)
                provenance["stated_in_verified"] = ev
            except ValueError as exc:
                errors.append(f"stated_in_quote_failed: {exc}")
        provenance["work_id"] = assertion.get("work_id")

    elif claim_type == "paleographic_reading":
        rid = (assertion.get("record_id") or "").strip()
        if not rid or not assertion.get("scan_reading"):
            errors.append("paleographic_reading requires record_id and scan_reading")
        else:
            rec_full = bridge.get_record(rid, context_n=1, pcon=pcon, public_restricted=False)
            if not rec_full:
                errors.append(f"record_not_found: {rid}")
            else:
                provenance.update({
                    "record_id": rec_full["record_id"],
                    "work_id": rec_full.get("work_id"),
                    "source_id": rec_full.get("source_id"),
                    "reference": rec_full.get("reference"),
                    "reading_type": "scan",
                    "has_pdf_scan": rec_full.get("has_pdf_scan", False),
                })

    elif claim_type == "dependency_link":
        src = (assertion.get("source_record_id") or "").strip()
        tgt = (assertion.get("target_record_id") or "").strip()
        if not src or not tgt or src == tgt:
            errors.append("dependency_link requires two distinct record_ids (source_record_id, target_record_id)")
        else:
            r1 = bridge.get_record(src, context_n=0, pcon=pcon, public_restricted=False)
            r2 = bridge.get_record(tgt, context_n=0, pcon=pcon, public_restricted=False)
            if not r1:
                errors.append(f"source_record_not_found: {src}")
            if not r2:
                errors.append(f"target_record_not_found: {tgt}")
            if r1 and r2:
                t1 = " ".join((r1.get("fields") or {}).values())
                t2 = " ".join((r2.get("fields") or {}).values())
                s1, s2 = _shingles(t1, 3), _shingles(t2, 3)
                overlap = (len(s1 & s2) / len(s1 | s2)) if (s1 and s2) else 0.0
                provenance.update({
                    "source_record_id": r1["record_id"],
                    "target_record_id": r2["record_id"],
                    "source_ref": r1.get("reference"),
                    "target_ref": r2.get("reference"),
                    "computed_shingle_overlap": round(overlap, 3),
                })

    provenance["auto_checks"]["errors"] = errors
    provenance["auto_checks"]["warnings"] = warnings
    return {
        "passed": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "provenance": provenance,
    }


def validate_source_submission(
    *,
    manifest_yaml: str,
    rights_mode: str,
    source_format: str,
    sample_records: list[dict[str, Any]] | None = None,
    work_id_proposed: str = "",
) -> dict[str, Any]:
    """Run Gate 1–3 deterministic CI on a community-proposed source manifest & sample records."""
    import tempfile
    from pathlib import Path
    import yaml

    errors: list[str] = []
    warnings: list[str] = []
    parsed: dict[str, Any] = {}

    if rights_mode not in ("open_full_text", "quotes_only", "private_workspace"):
        errors.append(f"invalid rights_mode={rights_mode!r}; allowed: open_full_text|quotes_only|private_workspace")
    allowed_formats = (
        "jsonl", "kam_manifest_pdf", "pdf_ocr", "cldf_wordlist", "cldf_tsv",
        "tei_xml", "csv_lexicon", "openiti_markdown", "quotes_only_manifest",
    )
    if source_format not in allowed_formats:
        errors.append(f"invalid source_format={source_format!r}; allowed: {', '.join(allowed_formats)}")

    try:
        data = yaml.safe_load(manifest_yaml or "")
    except yaml.YAMLError as exc:
        return {"passed": False, "errors": [f"YAML parse error: {exc}"], "warnings": [], "parsed_manifest": {}}

    if not isinstance(data, dict):
        return {"passed": False, "errors": ["manifest_yaml must be a YAML mapping"], "warnings": [], "parsed_manifest": {}}
    if data.get("schema") != kmf.SCHEMA:
        errors.append(f"manifest schema must be {kmf.SCHEMA!r} (got {data.get('schema')!r})")

    parsed = data
    # Validate with the real kamcorpus.manifest.validate() engine
    try:
        mf_obj = kmf.Manifest(data=data, path=Path(tempfile.gettempdir()) / "submitted_manifest.yaml")
        m_errs, m_warns = kmf.validate(mf_obj, check_files=False)
        errors.extend(m_errs)
        warnings.extend(m_warns)
    except Exception as exc:
        errors.append(f"manifest validator exception: {exc}")

    # Gate 1 rights consistency check
    rights = ((data.get("copy") or {}).get("rights") or {})
    if rights_mode == "open_full_text" and rights.get("redistribute") is False:
        errors.append(
            "rights_conflict: rights_mode='open_full_text' requires copy.rights.redistribute != false "
            "(use rights_mode='quotes_only' or 'private_workspace' for non-redistributable editions)"
        )

    # A full text becomes a work of its own: it may not take the id of one Kam already has, nor put records in it.
    wid = (work_id_proposed or "").strip()
    if wid and rights_mode == "open_full_text":
        if ":" not in wid:
            errors.append("work_id_proposed must follow '<source>:<work>' format")
        elif bridge.work_exists(wid):
            errors.append(f"work_id_exists: {wid} is already in Kam's corpus; propose a new work_id")

    # Gate 2 sample records validation (if supplied)
    samples = sample_records or []
    seen_ids: set[str] = set()
    for idx, rec in enumerate(samples):
        if not isinstance(rec, dict):
            errors.append(f"sample_records[{idx}] must be an object")
            continue
        rid = (rec.get("record_id") or "").strip()
        if not rid or ":" not in rid:
            errors.append(f"sample_records[{idx}].record_id must follow '<source>:<work>:<locator>' format")
        elif wid and rights_mode == "open_full_text" and not rid.startswith(wid + ":"):
            errors.append(f"sample_records[{idx}].record_id must start with '{wid}:' (got {rid})")
        elif rid in seen_ids:
            errors.append(f"duplicate sample record_id: {rid}")
        else:
            seen_ids.add(rid)
        if not rec.get("unit_type"):
            errors.append(f"sample_records[{idx}] missing unit_type")
        if not any(rec.get(f) for f in ("transcription", "transliteration", "original_script", "body", "headword")):
            errors.append(f"sample_records[{idx}] has no text content field")

    return {
        "passed": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "parsed_manifest": {
            "id": parsed.get("id"),
            "title": parsed.get("title"),
            "bucket": parsed.get("bucket"),
            "language": parsed.get("language"),
            "work_title": (parsed.get("work") or {}).get("title"),
            "composed": (parsed.get("work") or {}).get("composed"),
            "copied": (parsed.get("witness") or {}).get("copied"),
            "zones_count": len(parsed.get("zones") or []),
            "samples_checked": len(samples),
        },
    }
