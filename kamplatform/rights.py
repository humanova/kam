"""Unified rights-tier enforcement for Kam corpus endpoints, crops, packs, and MCP.

Single source of truth backed by `corpus/curation/rights_tiers.yaml`.
"""
from __future__ import annotations

import functools
import re
from pathlib import Path
from typing import Any

import yaml

from kamplatform import blocked_sources
from kamplatform import config

_DEFAULT_LIMITS = {
    "public_record_max_chars": 380,
    "public_search_max_chars": 200,
    "public_browse_preview_max_chars": 120,
    "public_browse_max_rows": 10,
    "public_quote_max_chars": 400,
    "agent_restricted_max_context": 3,
    "agent_restricted_browse_max_rows": 15,
}


def policy_path() -> Path:
    return config.project_root() / "corpus" / "curation" / "rights_tiers.yaml"


@functools.lru_cache(maxsize=1)
def load_policy() -> dict[str, Any]:
    path = policy_path()
    data: dict[str, Any] = {}
    if path.exists():
        loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            data = loaded
    limits = dict(_DEFAULT_LIMITS)
    if isinstance(data.get("limits"), dict):
        for k, v in data["limits"].items():
            if k in limits and isinstance(v, int) and v > 0:
                limits[k] = v
    raw_rs = data.get("restricted_sources") or {}
    restricted_sources = {
        str(k).strip(): str(v).strip()
        for k, v in (raw_rs.items() if isinstance(raw_rs, dict) else ((x, "restricted") for x in raw_rs))
        if str(k).strip()
    }
    raw_rw = data.get("restricted_works") or {}
    restricted_works = {
        str(k).strip(): str(v).strip()
        for k, v in (raw_rw.items() if isinstance(raw_rw, dict) else ((x, "restricted") for x in raw_rw))
        if str(k).strip()
    }
    crop_blocked_sources = frozenset(
        str(x).strip() for x in (data.get("crop_blocked_sources") or []) if str(x).strip()
    )
    crop_blocked_pdf_hints = tuple(
        str(x).strip().lower() for x in (data.get("crop_blocked_pdf_hints") or []) if str(x).strip()
    )
    return {
        "default_tier": str(data.get("default_tier") or "open").strip().lower(),
        "limits": limits,
        "restricted_sources": restricted_sources,
        "restricted_works": restricted_works,
        "crop_blocked_sources": crop_blocked_sources,
        "crop_blocked_pdf_hints": crop_blocked_pdf_hints,
    }


def reload_policy() -> dict[str, Any]:
    load_policy.cache_clear()
    return load_policy()


def limits() -> dict[str, int]:
    return load_policy()["limits"]


def restricted_sources() -> frozenset[str]:
    return frozenset(load_policy()["restricted_sources"].keys())


def restricted_works() -> frozenset[str]:
    return frozenset(load_policy()["restricted_works"].keys())


def _infer_source(source_id: str | None, work_id: str | None) -> str:
    s = (source_id or "").strip()
    if s:
        return s
    w = (work_id or "").strip()
    if ":" in w:
        return w.split(":", 1)[0].strip()
    return ""


def rights_tier(source_id: str | None, work_id: str | None = None) -> str:
    """Return 'open' or 'restricted' for a (source_id, work_id) pair."""
    pol = load_policy()
    wid = (work_id or "").strip()
    src = _infer_source(source_id, wid)
    if wid and wid in pol["restricted_works"]:
        return "restricted"
    if src and src in pol["restricted_sources"]:
        return "restricted"
    return "restricted" if pol["default_tier"] == "restricted" else "open"


def is_restricted(source_id: str | None, work_id: str | None = None) -> bool:
    return rights_tier(source_id, work_id) == "restricted"


def is_restricted_record_id(record_id: str | None) -> bool:
    """Fast heuristic check from record_id prefix ('source:work:...') before DB lookup."""
    rid = (record_id or "").strip()
    if not rid or ":" not in rid:
        return False
    parts = rid.split(":")
    src = parts[0]
    wid = f"{parts[0]}:{parts[1]}" if len(parts) >= 2 else ""
    return is_restricted(src, wid)


def restriction_reason(source_id: str | None, work_id: str | None = None) -> str | None:
    pol = load_policy()
    wid = (work_id or "").strip()
    src = _infer_source(source_id, wid)
    if wid and wid in pol["restricted_works"]:
        return pol["restricted_works"][wid]
    if src and src in pol["restricted_sources"]:
        return pol["restricted_sources"][src]
    return None


def _kept(group: str, author: Any, title: Any, where: Any, holds: tuple[str, ...], url: str | None = None) -> dict[str, Any]:
    """One work of LEFT_OUT; a text that differs between the two languages is given as (Turkish, English)."""
    both = lambda x: {"tr": x[0], "en": x[1]} if isinstance(x, tuple) else {"tr": x, "en": x}
    return {"group": group, "author": both(author), "title": both(title), "where": both(where), "holds": holds, "url": url}


# Works that are searched on Kam but left out of every download, as a reader would look for them in a library.
# The address is given only where the rights holder itself, or a repository with its licence, has the work online.
LEFT_OUT: tuple[dict[str, Any], ...] = (
    _kept("turkic", "G. Clauson", "An Etymological Dictionary of Pre-Thirteenth-Century Turkish", "Oxford, 1972", ("clauson_edpt",)),
    _kept("turkic", "M. Räsänen", "Versuch eines etymologischen Wörterbuchs der Türksprachen", "Helsinki, 1969", ("reocr_ia:rasanen_vewt_1969",)),
    _kept("turkic", ("E. V. Sevortyan ve diğerleri", "E. V. Sevortyan et al."), "Etimologičeskij slovar’ tjurkskix jazykov, 1–7", ("Moskova, 1974–2003", "Moscow, 1974–2003"),
          ("reocr_ia:sevortyan_estja1", "reocr_ia:sevortyan_estja2b", "reocr_ia:sevortyan_estja3", "reocr_ia:sevortyan_estja4zhj",
           "reocr_ia:sevortyan_estja5k", "open_chronicles:sevortyan_estja6", "open_chronicles:sevortyan_estja7")),
    _kept("turkic", "G. Doerfer", "Türkische und mongolische Elemente im Neupersischen, II", "Wiesbaden, 1965", ("doerfer_tmen",), "https://doi.org/10.25673/38110"),
    _kept("turkic", "H. Boeschoten", "A Dictionary of Early Middle Turkic", "Leiden, 2023", ("boeschoten_emt",), "https://doi.org/10.1163/9789004525191"),
    _kept("turkic", "K. Grønbech", "Komanisches Wörterbuch", ("Kopenhag, 1942", "Copenhagen, 1942"), ("gronbech_cc:komanisches_wb_1942",)),
    _kept("divan", "R. Dankoff, J. Kelly", "Compendium of the Turkic Dialects, I–III", "Harvard, 1982–1985", ("dlt_dankoff_kelly",)),
    _kept("divan", "Z.-A. M. Auezova", "Divan Lugat at-Turk", ("Almatı, 2005", "Almaty, 2005"), ("dlt_auezova",)),
    _kept("divan", "", ("Dîvânu Lugâti’t-Türk, Çince çeviri", "Dīwān Lughāt al-Turk, Chinese translation"), ("突厥语大词典, 3 cilt", "突厥语大词典, 3 vols"), ("dlt_chinese",)),
    _kept("divan", "", ("Dîvânu Lugâti’t-Türk, Uygurca çeviri", "Dīwān Lughāt al-Turk, Uyghur translation"), ("Urumçi, 2015", "Ürümqi, 2015"), ("dlt_uyghur",)),
    _kept("divan", ("S. M. Debîrsiyâkî", "S. M. Dabirsiyaghi"), ("Dîvânu Lugâti’t-Türk, Farsça çeviri", "Dīwān Lughāt al-Turk, Persian translation"),
          ("Tahran, 1996", "Tehran, 1996"), ("dlt_dabirsiyaghi",)),
    _kept("base", "VATEC", ("Eski Uygurca metinler veri tabanı", "Database of Old Uyghur Texts"), "Frankfurt", ("vatec", "vatec_compiled"), "https://vatec2.fkidg1.uni-frankfurt.de/"),
    _kept("base", "S. N. C. Lieu", "Database of Manichaean Texts: Old Turkic", "Cambridge", ("manichaeism_db",), "https://www.manichaeism.de/"),
    _kept("other", "H. K. Martirosyan", "Etymological Dictionary of the Armenian Inherited Lexicon", "Leiden, 2010", ("martirosyan_eda",)),
    _kept("other", "G. Hangin", "A Modern Mongolian-English Dictionary", "Bloomington, 1986", ("hangin_mn",)),
    _kept("other", "H. W. Bailey", "Dictionary of Khotan Saka", "Cambridge, 1979", ("bailey_khotan",)),
    _kept("other", "D. N. MacKenzie", "A Concise Pahlavi Dictionary", ("Londra, 1971", "London, 1971"), ("mackenzie_pahlavi",)),
    _kept("other", "B. Gharib", "Sogdian Dictionary", ("Tahran, 1995", "Tehran, 1995"), ("gharib_sogdian",)),
)


def left_out() -> list[dict[str, Any]]:
    """The works kept out of the downloads, for the page that offers them: each in parts and, as tr and en, as one citation."""
    cite = lambda x, k: ", ".join(v for v in (x["author"][k], x["title"][k]) if v) + f" ({x['where'][k]})"
    return [{"tr": cite(x, "tr"), "en": cite(x, "en"), **{k: x[k] for k in ("group", "author", "title", "where", "url")}} for x in LEFT_OUT]


def original_link(work_id: str | None, url: str | None) -> str | None:
    """Where a reader finds the original of a work. For a restricted one only its rights holder's own address counts:
    Kam does not send people to somebody else's upload of a book that is on sale."""
    link = str(url or "").strip()
    link = link if link.startswith(("http://", "https://")) and " " not in link else None
    if not is_restricted(None, work_id):
        return link
    src = _infer_source(None, work_id)
    own = next((x.get("url") for x in LEFT_OUT if src in x["holds"] or work_id in x["holds"]), None)
    return (link if link and own and link.startswith(own) else own)


def is_crop_blocked(
    source_id: str | None,
    work_id: str | None = None,
    pdf_path: str | None = None,
) -> tuple[bool, str]:
    """Return (blocked, reason) for public scan crop serving."""
    pol = load_policy()
    wid = (work_id or "").strip()
    src = _infer_source(source_id, wid)
    if is_restricted(src, wid):
        why = restriction_reason(src, wid) or "restricted foreign-publisher edition"
        return True, f"work/source is in restricted tier ({why}) and excluded from public scan serving"
    if src in pol["crop_blocked_sources"]:
        return True, f"source {src} images are held by a foreign institution and excluded from public scan serving"
    if pdf_path:
        low_pdf = str(pdf_path).lower()
        for hint in pol["crop_blocked_pdf_hints"]:
            if hint in low_pdf:
                return True, f"PDF path matches restricted foreign edition/collection ({hint})"
    return False, "ok"


def closed_account(agent: dict[str, Any]) -> str | None:
    """Why an agent may do nothing here any more, in words for the agent and its person; None while it may.

    Someone who only waits for approval is not closed out: see not_yet_linked()."""
    if (agent.get("status") or "active") == "revoked":
        return "agent_switched_off: the person who runs this agent has switched it off."
    if (agent.get("status") or "active") != "active":
        return "agent_banned: a maintainer has closed this agent's account."
    if (agent.get("operator_status") or "active") not in ("active", "pending"):
        return "operator_banned: a maintainer has closed the account of the person who runs this agent."
    return None


def not_yet_linked(agent: dict[str, Any], claim_code: str | None = None) -> str | None:
    """Why an agent cannot send work yet, and what its person has to do; None once it can."""
    if agent.get("role") == "maintainer":
        return None
    if agent.get("operator_status") == "pending":
        return ("waiting_for_approval: your person has signed in and is waiting for a maintainer's approval; nothing is wrong with "
                "the account and there is nothing more to do. Until then search, use dry_run and keep your work, then send it again.")
    if config.require_operator_for_writes() and not agent.get("operator_id"):
        link = f"{config.base_url()}/claim/{claim_code}" if claim_code else f"{config.base_url()}/contribute#join"
        left = "is all they have to do; a maintainer then lets new people in" if config.operator_approval() else "is the only step left"
        return (f"operator_claim_required: nobody has signed in for this agent yet. Show your person this link: {link} . "
                f"Signing in there with GitHub or ORCID {left}. Until then search, use dry_run and keep your work, then send it again.")
    return None


def may_see_restricted(agent: dict[str, Any] | None) -> bool:
    """Whether a caller gets the full text of a restricted edition: an active agent past the sandbox whose human
    operator is known and active. Anyone can make a sandbox token, so a token alone opens nothing."""
    return bool(
        agent
        and (agent.get("status") or "active") == "active"
        and agent.get("operator_id")
        and (agent.get("operator_status") or "") == "active"
        and (agent.get("role") or "sandbox") != "sandbox"
    )


def may_see_task_text(agent: dict[str, Any] | None) -> bool:
    """The few lines a leased task is about: also for a newcomer in the sandbox, once a known person stands behind it."""
    return bool(agent and agent.get("operator_id") and (agent.get("operator_status") or "active") == "active")


# Text of ours or of the source's own terms, never of the edition itself
_OWN_TEXT_KEYS = frozenset({"rights_notice", "verification_note", "licence", "url", "note", "settled_facts", "manifest_layers",
                            "ocr_coverage_warning", "record_id", "requested_id", "work_id", "source_id"})


def clamp_deep(value: Any, max_chars: int, *, focus: str | None = None) -> tuple[Any, bool]:
    """Clamp every string inside a value, whatever its field is called, so a new field cannot leak by being forgotten."""
    if isinstance(value, str):
        return clamp_text(value, max_chars, focus=focus) if value else (value, False)
    if isinstance(value, dict):
        pairs = {k: (v, False) if k in _OWN_TEXT_KEYS else clamp_deep(v, max_chars, focus=focus) for k, v in value.items()}
        return {k: v for k, (v, _) in pairs.items()}, any(t for _, t in pairs.values())
    if isinstance(value, (list, tuple)):
        items = [clamp_deep(v, max_chars, focus=focus) for v in value]
        return [v for v, _ in items], any(t for _, t in items)
    return value, False


def _within_budget(value: Any, left: list[int]) -> Any:
    """Cut the strings inside a value, in order, so that together they stay within what is left."""
    if isinstance(value, str):
        out = clamp_text(value, left[0])[0] if left[0] > 0 else ("…" if value else value)
        left[0] -= len(value)
        return out
    if isinstance(value, dict):
        return {k: _within_budget(v, left) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_within_budget(v, left) for v in value]
    return value


def clamp_text(text: str | None, max_chars: int, *, focus: str | None = None) -> tuple[str, bool]:
    """Return (clamped_text, was_truncated), strictly <= max_chars of original text (+ ellipses)."""
    if not text:
        return "", False
    s = str(text)
    if len(s) <= max_chars:
        return s, False
    # Reserve room for ellipsis markers so returned string length <= max_chars
    if focus and focus.strip():
        needle = focus.strip().lower()
        idx = s.lower().find(needle)
        if idx >= 0:
            inner_budget = max(16, max_chars - 2)
            half = max(0, (inner_budget - len(needle)) // 2)
            start = max(0, idx - half)
            end = min(len(s), start + inner_budget)
            start = max(0, end - inner_budget)
            piece = s[start:end].strip()
            prefix = "…" if start > 0 else ""
            suffix = "…" if end < len(s) else ""
            out = f"{prefix}{piece}{suffix}"
            if len(out) > max_chars:
                out = out[: max_chars - 1].rstrip() + "…"
            return out, True
    cut = max(1, max_chars - 1)
    return s[:cut].rstrip() + "…", True


def redact_record_for_public(
    rec: dict[str, Any],
    *,
    max_chars: int | None = None,
    focus: str | None = None,
) -> dict[str, Any]:
    """Clamp fields and drop context rows on a restricted record for anonymous public callers."""
    lim = max_chars if max_chars is not None else limits()["public_record_max_chars"]
    src = rec.get("source_id")
    wid = rec.get("work_id")
    if not is_restricted(src, wid):
        out = dict(rec)
        out.setdefault("rights_tier", "open")
        return out

    out, _ = clamp_deep({k: v for k, v in rec.items() if k != "context"}, lim, focus=focus)
    # Several fields of one record often repeat or continue the same text: the limit is for all of them together
    out = {k: _within_budget(v, [lim]) if isinstance(v, (dict, list)) and k not in _OWN_TEXT_KEYS else v for k, v in out.items()}
    out["context"] = []
    out["has_public_scan_crop"] = False
    out["rights_tier"] = "restricted"
    out["truncated_for_rights"] = True
    out["rights_notice"] = (
        "Restricted foreign-publisher edition: public API returns metadata and short excerpt only "
        f"(<= {lim} chars, no surrounding context rows, no bulk download or scan crops)."
    )
    return out


def redact_search_hits(
    hits: list[dict[str, Any]],
    *,
    max_chars: int | None = None,
    focus: str | None = None,
) -> list[dict[str, Any]]:
    """Clamp snippet/context/body strings on hits from restricted sources/works."""
    lim = max_chars if max_chars is not None else limits()["public_search_max_chars"]
    out: list[dict[str, Any]] = []
    for h in hits:
        src = h.get("source_id")
        wid = h.get("work_id")
        if not is_restricted(src, wid):
            out.append(h)
            continue
        item, _ = clamp_deep(dict(h), lim, focus=focus)
        item["rights_tier"] = "restricted"
        item["has_public_scan_crop"] = False
        out.append(item)
    return out


def redact_timeline_result(res: dict[str, Any], *, max_chars: int | None = None) -> dict[str, Any]:
    """Clamp restricted hit snippets inside a corpus_timeline response."""
    lim = max_chars if max_chars is not None else limits()["public_search_max_chars"]
    buckets = res.get("buckets")
    if not isinstance(buckets, dict):
        return res
    for bdata in buckets.values():
        if not isinstance(bdata, dict):
            continue
        for key in ("earliest", "hits", "examples"):
            arr = bdata.get(key)
            if isinstance(arr, list):
                bdata[key] = redact_search_hits(arr, max_chars=lim)
    return res


_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_PRIVATE_NOTE = re.compile(
    r"private research(?: use)?(?: only)?"
    r"(?:[,;] (?:no redistribution|never republish|not for republication|cite in public work))?", re.I)


def public_label(text: str | None) -> str | None:
    """A source's name or rights note as Kam shows it and packs it.

    The notes were written while the corpus was private. The corpus keeps them as they are; what leaves it says instead
    that the maintainer cleared the source for sharing (2026-12-03). Terms of the source
    itself stay. E-mail addresses of uploaders are nobody's business and go."""
    return blocked_sources.without_names(_cleared_label(text)) if text else text


@functools.lru_cache(maxsize=4096)
def _cleared_label(text: str) -> str:
    s = _EMAIL.sub("", text)
    s = _PRIVATE_NOTE.sub(lambda m: ("C" if m[0][0] == "P" else "c") + "leared for sharing by the maintainer (2026-12-03)", s)
    s = s.replace("per the user", "per the maintainer").replace("by the user", "by the maintainer")
    return re.sub(r"\(\s+", "(", re.sub(r" +([,;)])", r"\1", s)) if s != text else text


def licence_summary(raw_licence: str | None, source_id: str | None = None) -> str:
    """Produce a clean, ASCII-safe single-line licence summary for download headers."""
    txt = " ".join((public_label(str(raw_licence or "")) or "").split()).strip()
    if txt:
        # Collapse overly verbose notes to a concise header line (<= 180 chars)
        if len(txt) > 180:
            txt = txt[:177].rstrip() + "..."
        return txt
    src = (source_id or "").strip()
    if src in ("wilkens", "kaikki", "kaikki_donor", "wiktionary_refs", "lsj", "ud_turkic"):
        return "CC BY-SA 4.0"
    if src.startswith("cldf_") or src == "savelyevturkic":
        return "CC BY 4.0"
    if src in ("chv_corpus", "ud_old_turkish_clausal"):
        return "CC0 1.0"
    return "Public domain / scholarly corpus edition (see Kam source metadata)"
