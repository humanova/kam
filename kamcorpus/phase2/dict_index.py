"""Monotonic alphabetical page-index collation and lookup for page-scanned dictionaries.

Supports 6 collation scripts (Latin, Turkish, Ottoman Arabic, Greek, Cyrillic, Armenian),
Latin-to-Ottoman-Arabic prefix mapping for cross-script dictionary lookup, multi-volume
letter-range routing, reverse-language advisories, and piecewise-linear interpolation over
LIS-verified monotonic page anchors.
"""
from __future__ import annotations

import bisect
import json
import re
import unicodedata
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# Alphabet definitions (strict collation order per script)
# ---------------------------------------------------------------------------

ALPHABETS: dict[str, str] = {
    "latin": "abcdefghijklmnopqrstuvwxyz",
    "turkish": "abcçdefgğhıijklmnoöprsştuüvyz",
    # Standard 32-letter Ottoman Turkish alphabetical order (Meninski, Redhouse, Zenker, Pavet, Kâmûs-ı Türkî)
    "arabic": "ابپتثجچحخدذرزژسشصضطظعغفقکگلمنوهی",
    "greek": "αβγδεζηθικλμνξοπρστυφχψω",
    "cyrillic": "абвгдеёжзийклмнопрстуфхцчшщъыьэюя",
    "armenian": "աբգդեզէըթժիլխծկհձղճմյնշոչպջռսվտրցւփքօֆ",
}

_CHAR_MAPS: dict[str, dict[str, int]] = {
    script: {ch: i for i, ch in enumerate(alpha)}
    for script, alpha in ALPHABETS.items()
}

_ARABIC_VARIANTS = str.maketrans({
    "أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا", "ء": "",
    "ة": "ه", "ۀ": "ه", "ھ": "ه",
    "ك": "ک", "ݣ": "ک", "ڭ": "ک", "گ": "گ",
    "ي": "ی", "ى": "ی", "ئ": "ی", "ێ": "ی",
    "ؤ": "و", "ۆ": "و", "ۇ": "و", "ۈ": "و", "ۋ": "و",
    "ـ": "",
})

_CYRILLIC_TURKIC_FOLD = str.maketrans({
    "ә": "а", "ө": "о", "ү": "у", "ұ": "у", "ғ": "г",
    "қ": "к", "ң": "н", "һ": "х", "җ": "ж", "і": "и",
    "ї": "и", "ў": "у", "ҷ": "ч", "қ": "к",
})

_LATIN_EXTRA_FOLD = str.maketrans({
    "ı": "i", "İ": "i", "ł": "l", "ø": "o", "đ": "d",
    "ð": "d", "þ": "t", "ß": "s", "æ": "a", "œ": "o",
    "ə": "e", "ğ": "g", "ş": "s", "ç": "c", "ö": "o", "ü": "u",
    "ḳ": "k", "ṭ": "t", "ṣ": "s", "ḍ": "d", "ḥ": "h", "ẓ": "z",
    "č": "c", "š": "s", "ž": "z", "ğ": "g", "ŋ": "n", "ñ": "n",
})

_ARABIC_RE = re.compile(r"[\u0600-\u06FF]")
_GREEK_RE = re.compile(r"[\u0370-\u03FF\u1F00-\u1FFF]")
_CYRILLIC_RE = re.compile(r"[\u0400-\u04FF]")
_ARMENIAN_RE = re.compile(r"[\u0530-\u058F]")
_LATIN_RE = re.compile(r"[A-Za-zÀ-ɏ]")


def detect_script(text: str) -> str:
    """Detect dominant script of a short query/headword."""
    s = (text or "").strip()
    if _ARABIC_RE.search(s):
        return "arabic"
    if _GREEK_RE.search(s):
        return "greek"
    if _CYRILLIC_RE.search(s):
        return "cyrillic"
    if _ARMENIAN_RE.search(s):
        return "armenian"
    return "latin"


def normalize_for_script(text: str, script: str) -> str:
    """Normalize a headword or query into the exact character set of `script`."""
    s = (text or "").strip()
    if not s:
        return ""

    if script == "turkish":
        # Preserve Turkish dotted/dotless i and ç, ğ, ö, ş, ü before stripping foreign diacritics
        s = s.replace("İ", "i").replace("I", "ı").lower()
        out = []
        keep = set(ALPHABETS["turkish"])
        for ch in s:
            if ch in keep:
                out.append(ch)
            else:
                dec = unicodedata.normalize("NFKD", ch)
                base = "".join(c for c in dec if unicodedata.category(c) != "Mn")
                for b in base:
                    if b in keep:
                        out.append(b)
        return "".join(out)

    if script == "latin":
        s = s.lower().translate(_LATIN_EXTRA_FOLD)
        s = unicodedata.normalize("NFKD", s)
        s = "".join(c for c in s if unicodedata.category(c) != "Mn")
        cmap = _CHAR_MAPS["latin"]
        return "".join(c for c in s if c in cmap)

    if script == "arabic":
        s = unicodedata.normalize("NFKC", s)
        # Strip harakat/diacritics first (preserving alef/hamza variants handled below)
        s = "".join(c for c in s if not ("\u064b" <= c <= "\u065f" or c == "\u0670"))
        s = s.translate(_ARABIC_VARIANTS)
        cmap = _CHAR_MAPS["arabic"]
        return "".join(c for c in s if c in cmap)

    if script == "greek":
        s = unicodedata.normalize("NFKD", s.lower())
        s = "".join(c for c in s if unicodedata.category(c) != "Mn").replace("ς", "σ")
        cmap = _CHAR_MAPS["greek"]
        return "".join(c for c in s if c in cmap)

    if script == "cyrillic":
        s = unicodedata.normalize("NFKC", s.lower()).translate(_CYRILLIC_TURKIC_FOLD)
        cmap = _CHAR_MAPS["cyrillic"]
        return "".join(c for c in s if c in cmap)

    if script == "armenian":
        s = unicodedata.normalize("NFKC", s.lower())
        cmap = _CHAR_MAPS["armenian"]
        return "".join(c for c in s if c in cmap)

    return ""


def key_to_float(text: str, script: str, depth: int = 6) -> float | None:
    """Encode a normalized word into a strictly monotonic float in [0.0, 1.0)."""
    norm = normalize_for_script(text, script)
    if not norm:
        return None
    cmap = _CHAR_MAPS.get(script)
    if not cmap:
        return None
    base = float(len(cmap))
    val = 0.0
    scale = 1.0
    for ch in norm[:depth]:
        idx = cmap.get(ch)
        if idx is None:
            continue
        scale /= base
        val += idx * scale
    return round(val, 9)


# ---------------------------------------------------------------------------
# Latin -> Ottoman Arabic initial & prefix mapping
# ---------------------------------------------------------------------------

_BACK_VOWELS = set("aıouâû")
_FRONT_VOWELS = set("eiöüî")

# Map subsequent Latin letters inside an Ottoman word to primary Arabic skeleton letters
_INNER_LATIN_TO_AR: dict[str, str] = {
    "a": "ا", "â": "ا",
    "b": "ب", "p": "پ",
    "c": "ج", "ç": "چ",
    "d": "د",
    "e": "", "ı": "", "i": "ی", "î": "ی",
    "f": "ف",
    "g": "گ", "ğ": "غ",
    "h": "ه",
    "j": "ژ",
    "k": "ک",
    "l": "ل",
    "m": "م",
    "n": "ن",
    "o": "و", "ö": "و", "u": "و", "ü": "و", "û": "و",
    "r": "ر",
    "s": "س", "ş": "ش",
    "t": "ت",
    "v": "و", "w": "و",
    "y": "ی",
    "z": "ز",
}


def _next_vowel(word: str, start: int = 1) -> str:
    for ch in word[start:start + 3]:
        if ch in _BACK_VOWELS or ch in _FRONT_VOWELS:
            return ch
    return ""


def latin_to_arabic_candidates(term: str, max_candidates: int = 3) -> list[dict[str, str]]:
    """Map a Modern Turkish / Latin lemma to ranked Ottoman Arabic lookup prefixes.

    Returns a list of ``{"arabic": ..., "initial": ..., "note": ...}`` dicts ordered
    by Ottoman orthographic plausibility (e.g. back-vowel k -> ق primary, ک secondary).
    """
    raw = (term or "").strip().replace("İ", "i").replace("I", "ı").lower()
    raw = re.sub(r"[^a-zçğıöşüâîû]", "", raw)
    if not raw:
        return []

    c0 = raw[0]
    nv = _next_vowel(raw, 1)
    is_back = nv in _BACK_VOWELS

    # Build tail skeleton (next 2-3 letters for much tighter page targeting than initial-only)
    tail_chars: list[str] = []
    for idx, ch in enumerate(raw[1:5]):
        # Skip short internal vowels on position 1 unless long/rounded
        if ch in ("e", "ı") and idx == 0:
            continue
        if ch == "a" and idx == 0 and len(raw) >= 4 and raw[1] == "a":
            # Keep 'a' (alef) only when likely plene, or keep consonant next
            ar = "ا"
        elif ch == "k":
            ar = "ق" if (_next_vowel(raw, idx + 1) in _BACK_VOWELS or is_back) else "ک"
        else:
            ar = _INNER_LATIN_TO_AR.get(ch, "")
        if ar:
            tail_chars.append(ar)
        if len(tail_chars) >= 2:
            break
    tail = "".join(tail_chars)

    # Initial-letter candidates (primary first, common Ottoman alternates second)
    initials: list[tuple[str, str]] = []
    if c0 in _BACK_VOWELS or c0 in _FRONT_VOWELS:
        initials.append(("ا", f"initial vowel '{c0}' -> ا (alif)"))
        if c0 in ("a", "â", "i", "ı", "u", "ö", "ü"):
            initials.append(("ع", f"Arabic-origin initial '{c0}' -> ع (ayn)"))
    elif c0 == "k":
        if is_back:
            initials.append(("ق", "back-vowel 'k' -> ق (qaf)"))
            initials.append(("ک", "front/loan 'k' -> ک (kef)"))
        else:
            initials.append(("ک", "front-vowel 'k' -> ک (kef)"))
            initials.append(("ق", "alternate 'k' -> ق (qaf)"))
    elif c0 == "t":
        if is_back:
            initials.append(("ط", "back-vowel 't' -> ط (ta)"))
            initials.append(("ت", "alternate 't' -> ت (te)"))
        else:
            initials.append(("ت", "front-vowel 't' -> ت (te)"))
            initials.append(("ط", "alternate 't' -> ط (ta)"))
    elif c0 == "d":
        initials.append(("د", "initial 'd' -> د (dal)"))
        if is_back:
            initials.append(("ط", "Ottoman emphatic 'd/t' -> ط (ta)"))
        else:
            initials.append(("ت", "Old/Ottoman unvoiced 'd/t' -> ت (te)"))
    elif c0 == "s":
        if is_back:
            initials.append(("ص", "back-vowel 's' -> ص (sad)"))
            initials.append(("س", "alternate 's' -> س (sin)"))
        else:
            initials.append(("س", "front-vowel 's' -> س (sin)"))
            initials.append(("ص", "alternate 's' -> ص (sad)"))
    elif c0 == "h":
        initials.append(("ح", "initial 'h' -> ح (ha)"))
        initials.append(("خ", "initial 'h' -> خ (hı)"))
        initials.append(("ه", "initial 'h' -> ه (he)"))
    elif c0 == "z":
        initials.append(("ز", "initial 'z' -> ز (ze)"))
        initials.append(("ذ", "Arabic-origin 'z' -> ذ (zel)"))
        initials.append(("ظ", "Arabic-origin 'z' -> ظ (zı)"))
    elif c0 == "p":
        initials.append(("پ", "initial 'p' -> پ (pe)"))
        initials.append(("ب", "alternate 'p/b' -> ب (be)"))
    elif c0 == "ç":
        initials.append(("چ", "initial 'ç' -> چ (çim)"))
        initials.append(("ج", "alternate 'ç/c' -> ج (cim)"))
    elif c0 == "g":
        initials.append(("گ", "initial 'g' -> گ (gef)"))
        initials.append(("ک", "older Ottoman 'g/k' -> ک (kef)"))
        initials.append(("غ", "initial 'g' -> غ (gayn)"))
    elif c0 == "ş":
        initials.append(("ش", "initial 'ş' -> ش (şın)"))
    elif c0 == "c":
        initials.append(("ج", "initial 'c' -> ج (cim)"))
    elif c0 == "b":
        initials.append(("ب", "initial 'b' -> ب (be)"))
    elif c0 == "f":
        initials.append(("ف", "initial 'f' -> ف (fe)"))
    elif c0 == "j":
        initials.append(("ژ", "initial 'j' -> ژ (je)"))
    elif c0 == "l":
        initials.append(("ل", "initial 'l' -> ل (lam)"))
    elif c0 == "m":
        initials.append(("م", "initial 'm' -> م (mim)"))
    elif c0 == "n":
        initials.append(("ن", "initial 'n' -> ن (nun)"))
    elif c0 == "r":
        initials.append(("ر", "initial 'r' -> ر (re)"))
    elif c0 == "v":
        initials.append(("و", "initial 'v' -> و (vav)"))
    elif c0 == "y":
        initials.append(("ی", "initial 'y' -> ی (ye)"))

    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for init_ch, note in initials[:max_candidates]:
        prefix = init_ch + tail
        if prefix in seen:
            continue
        seen.add(prefix)
        out.append({"arabic": prefix, "initial": init_ch, "note": note})
    return out


# ---------------------------------------------------------------------------
# Monotonic anchor interpolation & multi-volume lookup
# ---------------------------------------------------------------------------

INDEX_DEFAULT_PATH = Path(__file__).resolve().parent.parent.parent / "corpus" / "derived" / "dict_page_index.json"

_INDEX_CACHE: dict[str, Any] = {"path": None, "mtime": None, "data": None}


def load_page_index(path: Path | None = None) -> dict[str, Any]:
    """Load `corpus/derived/dict_page_index.json` with mtime-based hot reload."""
    p = path or INDEX_DEFAULT_PATH
    if not p.exists():
        return {"works": {}, "volume_groups": {}}
    mtime = p.stat().st_mtime
    if _INDEX_CACHE["path"] == p and _INDEX_CACHE["mtime"] == mtime and _INDEX_CACHE["data"] is not None:
        return _INDEX_CACHE["data"]
    data = json.loads(p.read_text(encoding="utf-8"))
    _INDEX_CACHE["path"] = p
    _INDEX_CACHE["mtime"] = mtime
    _INDEX_CACHE["data"] = data
    return data


def _interpolate_seq(entry: dict[str, Any], target_pos: float) -> dict[str, Any]:
    """Interpolate a page `seq` from an entry's monotonic anchors or linear range."""
    anchors = entry.get("anchors") or []
    body_lo = int(entry.get("body_start_seq") or 1)
    body_hi = int(entry.get("body_end_seq") or body_lo)

    if len(anchors) >= 2:
        positions = [float(a["pos"]) for a in anchors]
        idx = bisect.bisect_left(positions, target_pos)
        if idx <= 0:
            a0 = anchors[0]
            return {
                "target_seq": int(a0["seq"]),
                "raw_path": a0.get("raw_path"),
                "anchor_before": None,
                "anchor_after": a0,
                "method": entry.get("anchor_mode") or "lis_anchors",
            }
        if idx >= len(anchors):
            a_last = anchors[-1]
            return {
                "target_seq": int(a_last["seq"]),
                "raw_path": a_last.get("raw_path"),
                "anchor_before": a_last,
                "anchor_after": None,
                "method": entry.get("anchor_mode") or "lis_anchors",
            }
        lo = anchors[idx - 1]
        hi = anchors[idx]
        p_lo, p_hi = float(lo["pos"]), float(hi["pos"])
        s_lo, s_hi = int(lo["seq"]), int(hi["seq"])
        if lo.get("raw_path") != hi.get("raw_path"):
            # Boundary between two PDF parts (e.g. Redhouse Part 1 -> Part 2): snap to closer part!
            pick = lo if abs(target_pos - p_lo) <= abs(p_hi - target_pos) else hi
            return {
                "target_seq": int(pick["seq"]),
                "raw_path": pick.get("raw_path"),
                "anchor_before": lo,
                "anchor_after": hi,
                "method": entry.get("anchor_mode") or "lis_anchors",
            }
        frac = (target_pos - p_lo) / (p_hi - p_lo) if p_hi > p_lo else 0.0
        pred = int(round(s_lo + frac * (s_hi - s_lo)))
        if not lo.get("raw_path"):
            pred = max(body_lo, min(body_hi, pred))
        else:
            pred = max(1, pred)
        return {
            "target_seq": pred,
            "raw_path": lo.get("raw_path"),
            "anchor_before": lo,
            "anchor_after": hi,
            "method": entry.get("anchor_mode") or "lis_anchors",
        }

    # Range-linear fallback
    r_lo = float(entry.get("range_start_pos") or 0.0)
    r_hi = float(entry.get("range_end_pos") or 1.0)
    frac = (target_pos - r_lo) / (r_hi - r_lo) if r_hi > r_lo else 0.0
    frac = max(0.0, min(1.0, frac))
    pred = int(round(body_lo + frac * (body_hi - body_lo)))
    return {
        "target_seq": pred,
        "anchor_before": None,
        "anchor_after": None,
        "method": "range_linear",
    }


def _find_sibling_volume(
    work_id: str,
    entry: dict[str, Any],
    target_pos: float,
    index_data: dict[str, Any],
) -> str | None:
    """If `target_pos` falls outside this volume's letter span, locate the matching sibling volume."""
    vg = entry.get("volume_group")
    if not vg:
        return None
    works = index_data.get("works") or {}
    siblings = (index_data.get("volume_groups") or {}).get(vg) or []
    want_overlay = work_id.startswith(("reocr_ia:", "open_chronicles:"))

    # Prefer sibling in the same layer (overlay vs base) first, then any sibling
    candidates: list[tuple[int, float, str]] = []
    for swid in siblings:
        if swid == work_id or swid not in works:
            continue
        se = works[swid]
        lo = float(se.get("range_start_pos", 0.0))
        hi = float(se.get("range_end_pos", 1.0))
        if lo - 1e-6 <= target_pos <= hi + 1e-6:
            same_layer = 0 if (swid.startswith(("reocr_ia:", "open_chronicles:")) == want_overlay) else 1
            # Prefer tighter range or LIS-anchored volume
            has_lis = 0 if se.get("anchor_mode") == "lis_anchors" else 1
            candidates.append((same_layer, has_lis, swid))
    if not candidates:
        return None
    candidates.sort()
    return candidates[0][2]


def lookup_dictionary_pages(
    work_id: str,
    query: str,
    *,
    index_data: dict[str, Any] | None = None,
    window_radius: int = 2,
) -> dict[str, Any] | None:
    """Resolve an alphabetical `headword_near` query against `dict_page_index.json`.

    Returns ``None`` if `work_id` is not an indexed alphabetical dictionary.
    Otherwise returns predicted page window(s), multi-volume redirect if out of range,
    reverse-language advisory if applicable, and mapped Arabic prefixes for Latin queries.
    """
    data = index_data if index_data is not None else load_page_index()
    entry = (data.get("works") or {}).get(work_id)
    if not entry:
        return None

    script = entry["script"]
    q_clean = (query or "").strip()
    if not q_clean:
        return None

    q_script = detect_script(q_clean)
    index_lang = entry.get("index_language") or ""
    lang_note = entry.get("index_language_note")
    r_lo = float(entry.get("range_start_pos", 0.0))
    r_hi = float(entry.get("range_end_pos", 1.0))

    # Build lookup targets: direct script OR Latin -> Ottoman Arabic candidates
    targets: list[dict[str, Any]] = []
    cross_script_mapped = False

    if script == "arabic" and q_script == "latin":
        cross_script_mapped = True
        # Prefer attested Ottoman Turkish Arabic spellings from our 12k+ kaikki lexicon first
        try:
            from kamcorpus.phase2 import ottoman_arabic as _ota_ar

            attested = _ota_ar.attested_ottoman_forms(q_clean, max_forms=3)
        except Exception:
            attested = []
        seen_ar: set[str] = set()
        for af in attested:
            norm_af = normalize_for_script(af, "arabic")
            pos = key_to_float(norm_af, "arabic")
            if pos is not None and norm_af not in seen_ar:
                seen_ar.add(norm_af)
                targets.append({
                    "lookup_key": norm_af,
                    "initial": norm_af[:1],
                    "mapping_note": f"attested Ottoman spelling ({af})",
                    "pos": pos,
                })
        if not targets:                                             # a dictionary page needs the first letters only, which the rules mostly get right
            from kamcorpus.phase2.ottoman_spelling import generated_ottoman_forms

            for spelling in generated_ottoman_forms(q_clean):
                norm_af = normalize_for_script(spelling.form, "arabic")
                pos = key_to_float(norm_af, "arabic")
                if pos is not None and norm_af not in seen_ar:
                    seen_ar.add(norm_af)
                    targets.append({
                        "lookup_key": norm_af,
                        "initial": norm_af[:1],
                        "mapping_note": f"spelling worked out by rule, not attested ({spelling.form})",
                        "pos": pos,
                    })
        if not targets:
            for cand in latin_to_arabic_candidates(q_clean, max_candidates=3):
                pos = key_to_float(cand["arabic"], "arabic")
                if pos is not None and cand["arabic"] not in seen_ar:
                    seen_ar.add(cand["arabic"])
                    targets.append({
                        "lookup_key": cand["arabic"],
                        "initial": cand["initial"],
                        "mapping_note": cand["note"],
                        "pos": pos,
                    })
    else:
        pos = key_to_float(q_clean, script)
        if pos is None:
            return {
                "work_id": work_id,
                "script": script,
                "index_language": index_lang,
                "index_language_note": lang_note,
                "status": "script_mismatch",
                "message": (
                    f"{work_id} is alphabetized in {script} ({index_lang}), "
                    f"which cannot index query {q_clean!r} ({q_script})."
                ),
                "windows": [],
            }
        targets.append({
            "lookup_key": normalize_for_script(q_clean, script),
            "initial": normalize_for_script(q_clean, script)[:1],
            "mapping_note": None,
            "pos": pos,
        })

    if not targets:
        return None

    body_lo = int(entry.get("body_start_seq") or 1)
    body_hi = int(entry.get("body_end_seq") or body_lo)
    windows: list[dict[str, Any]] = []
    redirects: list[dict[str, Any]] = []

    for tgt in targets:
        pos = tgt["pos"]
        in_range = (r_lo - 1e-4 <= pos <= r_hi + 1e-4)
        if not in_range:
            sib = _find_sibling_volume(work_id, entry, pos, data)
            redirects.append({
                "lookup_key": tgt["lookup_key"],
                "mapping_note": tgt["mapping_note"],
                "redirect_work_id": sib,
                "volume_range": f"{entry.get('range_start')}..{entry.get('range_end')}",
            })
            continue

        interp = _interpolate_seq(entry, pos)
        t_seq = interp["target_seq"]
        rp = interp.get("raw_path")
        w_lo = max(1 if rp else body_lo, t_seq - window_radius)
        w_hi = (t_seq + window_radius) if rp else min(body_hi, t_seq + window_radius)
        win: dict[str, Any] = {
            "lookup_key": tgt["lookup_key"],
            "initial": tgt["initial"],
            "mapping_note": tgt["mapping_note"],
            "target_seq": t_seq,
            "seq_start": w_lo,
            "seq_end": w_hi,
            "method": interp["method"],
            "anchor_before": interp["anchor_before"],
            "anchor_after": interp["anchor_after"],
        }
        if rp:
            win["raw_path"] = rp
        windows.append(win)

    status = "ok" if windows else "out_of_volume_range"
    out: dict[str, Any] = {
        "work_id": work_id,
        "script": script,
        "index_language": index_lang,
        "index_language_note": lang_note,
        "volume_range": f"{entry.get('range_start')}..{entry.get('range_end')}",
        "anchor_mode": entry.get("anchor_mode"),
        "anchor_count": len(entry.get("anchors") or []),
        "cross_script_mapped": cross_script_mapped,
        "status": status,
        "windows": windows,
    }
    if redirects:
        out["redirects"] = redirects
        if not windows:
            first_sib = next((r["redirect_work_id"] for r in redirects if r.get("redirect_work_id")), None)
            out["redirect_work_id"] = first_sib
            out["message"] = (
                f"Query {q_clean!r} falls outside {work_id}'s letter span "
                f"({entry.get('range_start')}..{entry.get('range_end')})."
                + (f" Try sibling volume '{first_sib}' instead." if first_sib else "")
            )
    return out
