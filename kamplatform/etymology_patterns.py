"""The study of Turkish etymology patterns (corpus/derived/turkish_etymology_patterns.json): word hints and API views.

A pure reader of one static file: no model, no network, no database write. The file is read once and read again only
when it changes. A hint says where to look for a word. It never states an origin and is never evidence.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from kamcorpus.fetch import ROOT
from kamcorpus.phase2 import old_forms
from kamplatform import config
from kamplatform import db as pdb

PATTERNS_PATH = Path(ROOT) / "corpus" / "derived" / "turkish_etymology_patterns.json"
ERAS = ("before-1300", "1300-1499", "1500-1799", "1800-1927", "1928-1949", "1950-on")
MAX_HINTS = 3
HINT_NOTE = "Where to look, not evidence. Do not cite a hint; open the records and judge the word yourself."

_lock = threading.Lock()
_cache: dict[str, Any] = {"key": None, "data": None}


class PatternsUnavailable(RuntimeError):
    """The patterns file is missing or unreadable and no earlier copy is loaded."""


def load(path: Path | None = None) -> dict[str, Any]:
    """The parsed file with `etag` and `by_id`. While a new version is half written or broken, the last good copy
    of the same file is served."""
    path = Path(path or PATTERNS_PATH)
    try:
        st = path.stat()
    except OSError as exc:
        raise PatternsUnavailable("the etymology patterns file is not installed on this server") from exc
    key = (str(path), st.st_mtime_ns, st.st_size)
    with _lock:
        if _cache["key"] == key:
            return _cache["data"]
        try:
            raw = path.read_bytes()
            doc = json.loads(raw)
            data = {
                "doc": doc,
                "etag": f'"{hashlib.sha256(raw).hexdigest()[:20]}"',
                "by_id": {p["id"]: p for p in doc["patterns"]},
                "by_lemma": {_norm(k): v for k, v in doc["lemma_index"].items()},
                "cues": [(re.compile(c["regex"]), p) for p in doc["patterns"] for c in p["surface_cues"]
                         if c["strength"] == "strong"],
            }
        except (OSError, ValueError, KeyError, TypeError, re.error) as exc:
            if _cache["data"] is not None and _cache["key"][0] == str(path):
                return _cache["data"]
            raise PatternsUnavailable("the etymology patterns file cannot be read") from exc
        _cache.update(key=key, data=data)
        return data


def _norm(lemma: str) -> str:
    return pdb.norm_lemma(lemma).translate(str.maketrans("âîû", "aiu"))


def _fold(text: str) -> str:
    """For the text filter, which searches English and Turkish alike: i and ı count as one letter."""
    return _norm(text).replace("ı", "i")


def _keys(lemma: str) -> list[str]:
    """How a word may be keyed: as written, and a verb both as infinitive and as stem (gelmek, gel-)."""
    w = _norm(lemma)
    if len(w) >= 5 and w.endswith(("mak", "mek")):
        return [w, w[:-3] + "-"]
    if w.endswith("-"):
        return [w, w[:-1] + "mak", w[:-1] + "mek"]
    return [w]


# ---------------------------------------------------------------- API views

def _card(p: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": p["id"],
        "category": p["category"],
        "title_tr": p["title_tr"],
        "title_en": p["title_en"],
        "summary_tr": p["summary_tr"],
        "summary_en": p["summary_en"],
        "filter_eras": p["filter_eras"],
        "source_languages": p["source_languages"],
        "example_count": len(p["examples"]),
        "preview": [{k: x[k] for k in ("lemma", "origin_chain", "earliest_date", "record_id")} for x in p["examples"][:2]],
    }


def _cards(doc: dict[str, Any], patterns: list[dict[str, Any]]) -> dict[str, Any]:
    return {"schema_version": doc["schema_version"], "total": len(patterns), "items": [_card(p) for p in patterns]}


def list_patterns(*, category: str | None = None, era: str | None = None, language: str | None = None,
                  q: str | None = None) -> dict[str, Any]:
    """Cards of the patterns that pass every given filter. ValueError for an era or category that does not exist."""
    doc = load()["doc"]
    categories = sorted({p["category"] for p in doc["patterns"]})
    if category and category not in categories:
        raise ValueError(f"unknown category '{category}'; one of: {', '.join(categories)}")
    if era and era not in ERAS:
        raise ValueError(f"unknown era '{era}'; one of: {', '.join(ERAS)}")
    lang, needle = (language or "").strip().lower(), _fold(q or "")

    def keep(p: dict[str, Any]) -> bool:
        if category and p["category"] != category or era and era not in p["filter_eras"]:
            return False
        if lang and lang not in (x.lower() for x in p["source_languages"]):
            return False
        return not needle or any(needle in _fold(t) for t in (
            p["title_tr"], p["title_en"], p["summary_tr"], p["summary_en"], *(x["lemma"] for x in p["examples"])))

    return _cards(doc, [p for p in doc["patterns"] if keep(p)])


def get_pattern(pattern_id: str) -> dict[str, Any] | None:
    """The full pattern, plus `works`: the title of each work it quotes, so that every quote can be shown with its source."""
    data = load()
    p = data["by_id"].get(pattern_id)
    if p is None:
        return None
    titles = data["doc"].get("works", {})
    cited = (c for x in p["examples"] for c in (x, x.get("later_witness"), x.get("authority")) if c)
    return {**p, "works": {c["work_id"]: titles[c["work_id"]] for c in cited if c["work_id"] in titles}}


def patterns_for_lemma(lemma: str) -> dict[str, Any]:
    """Cards of the patterns that use this word as an example."""
    data = load()
    ids = dict.fromkeys(i for k in _keys(lemma) for i in data["by_lemma"].get(k, ()))
    return _cards(data["doc"], [data["by_id"][i] for i in ids])


def etag_matches(if_none_match: str | None, etag: str) -> bool:
    tags = [t.strip().removeprefix("W/") for t in (if_none_match or "").split(",")]
    return "*" in tags or etag in tags


# ---------------------------------------------------------------- Hints for the word dossier

def _hint(p: dict[str, Any], basis: str, why: str, lemma: str, example: dict[str, Any] | None = None) -> dict[str, Any]:
    steps = [s["do"].replace("<lemma>", lemma) for s in p["kam_lookup_recipe"] if "<" in s["do"]]
    steps.sort(key=lambda s: "<" in s)          # ready to run first, then those with a form to fill in
    works = [example["work_id"]] if example else [w for w, _ in Counter(x["work_id"] for x in p["examples"]).most_common(2)]
    out = {
        "pattern_id": p["id"],
        "title": p["title_en"],
        "basis": basis,
        "why": why,
        "date_floor": p["date_floor"] if p["date_floor"] != "any" else None,
        "search_tips": [f"{t['modern']} → {t['also_search']}" for t in p["search_transforms"][:2]],
        "works": works,
        "next": steps[:2],
        "trap": p["pitfalls"][0],
    }
    # The examples of the trap patterns are often false witnesses (an editor's sentence, a homograph): no date from them
    if example and p["category"] != "semantics_and_traps":
        out["witness"] = {"record_id": example["record_id"], "date": example["earliest_date"]}
    return {k: v for k, v in out.items() if v}


def _room_for_base(m: re.Match[str]) -> bool:
    """An ending needs a base before it: göl-lük and istas-yon, but not gölük or kör."""
    return m.re.pattern.startswith("^") or m.start() >= 3 or (m.start() == 0 and len(m.string) >= 5)


def pattern_hints(lemma: str) -> dict[str, Any]:
    """Up to three look-up hints for a word. Order: the word is an example in the study; Kam's old-form table has it;
    its spelling fits a strong cue. Weaker cues are left out: too many words fit them by accident."""
    out: dict[str, Any] = {"lemma": lemma, "hints": [], "note": HINT_NOTE}
    keys = _keys(lemma)
    rows = [r for k in keys for r in old_forms.rows_for(k)]
    if rows:
        out["old_forms"] = [{"form": r.old, "record_id": r.record_id} for r in rows]
        out["old_forms_search"] = f"kam_search(query='{rows[0].modern}', historical=true)"
    try:
        data = load()
    except PatternsUnavailable:
        return out
    hints: dict[str, dict[str, Any]] = {}
    for pid in dict.fromkeys(i for k in keys for i in data["by_lemma"].get(k, ())):
        p = data["by_id"][pid]
        ex = next((x for x in p["examples"] if not {_norm(w) for w in x["lemma"].split(" / ")}.isdisjoint(keys)), None)
        hints[pid] = _hint(p, "example", "the study cites this word", lemma, ex)
    for r in rows:
        if r.pattern_id in data["by_id"] and r.pattern_id not in hints:
            hints[r.pattern_id] = _hint(data["by_id"][r.pattern_id], "old_form", f"older written form {r.old}", lemma)
    for rx, p in data["cues"]:
        m = rx.search(keys[0])
        if m and p["id"] not in hints and _room_for_base(m):
            hints[p["id"]] = _hint(p, "spelling", f"the spelling fits ({m.group(0)}); not checked for this word", lemma)
    out["hints"] = list(hints.values())[:MAX_HINTS]
    return out


def hidden_for_review(pcon: Any, agent: dict[str, Any] | None, lemma: str) -> bool:
    """True if hints must stay hidden from this caller, so that a reviewer judges a claim without them.

    Hints go to signed-in agents only. While an agent holds an open review, they are hidden for every word, not just
    the reviewed one: a gap for one word would point at it. After the lease time, the words of reviews the agent never
    finished stay hidden. Real audits and calibration cases follow the same rule and cannot be told apart by it."""
    if not agent:
        return True
    now = datetime.now(timezone.utc)
    since = (now - timedelta(minutes=config.LEASE_MINUTES)).replace(microsecond=0).isoformat()
    rows = pcon.execute(
        """SELECT coalesce(c.lemma, t.lemma) AS lemma, t.lease_expires_at > ? AS open
             FROM tasks t LEFT JOIN claims c ON c.claim_id = t.claim_id
            WHERE t.task_type = 'skeptic_audit' AND t.status = 'leased' AND t.leased_by = ?
           UNION ALL
           SELECT cc.lemma, cl.created_at > ? AS open
             FROM calibration_leases cl JOIN calibration_cases cc ON cc.case_id = cl.case_id
            WHERE cl.agent_id = ? AND cl.completed = 0""",
        (now.replace(microsecond=0).isoformat(), agent["agent_id"], since, agent["agent_id"]),
    ).fetchall()
    keys = set(_keys(lemma))
    return any(r["open"] or not keys.isdisjoint(_keys(r["lemma"] or "")) for r in rows)
