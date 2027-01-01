"""Tool answers as an agent reads them: plain lines instead of JSON.

The full JSON of a word or a review is mostly repetition (the same edition note under every record, empty fields, links,
checksums); agents used to write a script each to make it readable. These views keep everything one judges by: ids to
copy, the text itself, the layers of a date, doubts and warnings. `view="json"` returns the complete answer.
"""
from __future__ import annotations

import re
from typing import Any, Callable, Iterable

from kamcorpus.phase2.search import skeleton

# Said once elsewhere, or of use only to programs
_SKIP = frozenset("""
rowid requested_id raw_path raw_locator quote_sha256 corpus_url reference_registered tier_registered manifest manifest_id
font_encoded decoded_fields start end stated_in dataset_url licence text_url download_url can_download can_show_scan snippet
has_pdf_scan rights_tier in_overlay overlay_returned total_returned terms payload profile_path work source_format
truncated_start truncated_end seq is_public created_at updated_at evidence_record_ids lease_expires_at witness
quote_only gloss_script edition_kind text_kind tier_code quote_cut review_request chart sources mode pattern scan_limit_hit truncated
""".split())
_WIDE = 1500        # characters of one text before it is cut (say so, and how to read on)


def _empty(v: Any) -> bool:
    return v is None or v is False or v == "" or v == [] or v == {}


def _flat(text: Any, limit: int = _WIDE) -> str:
    s = " / ".join(p.strip() for p in str(text).splitlines() if p.strip())
    return s if len(s) <= limit * 1.15 else f"{s[:limit].rstrip()} …[{len(s) - limit} more characters]"


def _around(text: Any, marks: Iterable[Any], limit: int) -> str:
    """A long text cut to the part one is after."""
    s = _flat(text, 10 ** 9)
    if len(s) <= limit:
        return s
    low, at = s.lower(), -1
    for mark in marks:
        if mark and (at := low.find(_flat(mark, 200).lower())) >= 0:
            break
    start = max(0, at - limit // 3)
    end = min(len(s), start + limit)
    return ("" if start == 0 else f"[{start} characters before]… ") + s[start:end] + (
        "" if end == len(s) else f" …[{len(s) - end} more characters; max_chars shows more]")


def _years(d: dict[str, Any] | None) -> str:
    if not d:
        return ""
    lo, hi = d.get("from"), d.get("to")
    if lo is None and hi is None:
        return ""
    return str(lo) if lo == hi or hi is None else str(hi) if lo is None else f"{lo}–{hi}"


def when(item: dict[str, Any]) -> str:
    """'composed 1069–1070, copy 1200–1439' or the record's own years; '?' stays."""
    lay = item.get("manifest_layers") or item.get("layers")
    if isinstance(lay, dict):
        if _years(lay.get("composed")) and _years(lay.get("composed")) == _years(lay.get("copied")):
            return _years(lay["composed"])
        parts = [f"{word} {y}" for key, word in (("composed", "composed"), ("copied", "copy")) if (y := _years(lay.get(key)))]
        if (lay.get("composed") or {}).get("from") is not None and "copied" in lay and not _years(lay.get("copied")):
            parts.append("copy undated")
        if lay.get("published") and (not parts or "undated" in parts[-1]):
            parts.append(f"published {lay['published']}")
        if parts:
            return ", ".join(parts)
    own = _years({"from": item.get("date_from"), "to": item.get("date_to")})
    if not own:
        return "undated"
    basis = item.get("date_basis")
    return own + ("?" if item.get("date_uncertain") else "") + (f" ({basis})" if basis else "")


def tidy(value: Any, indent: int = 0, skip: Iterable[str] = ()) -> list[str]:
    """Any answer as an indented outline, without empty fields and boilerplate."""
    pad, out = "  " * indent, []
    skip = set(skip)
    if isinstance(value, dict):
        for k, v in value.items():
            if _empty(v) or k in _SKIP or k in skip:
                continue
            if isinstance(v, dict):
                inner = tidy(v, indent + 1, skip)
                if len(inner) == 1 or sum(map(len, inner)) < 140:
                    out.append(f"{pad}{k}: " + "; ".join(x.strip() for x in inner))
                elif inner:
                    out += [f"{pad}{k}:", *inner]
            elif isinstance(v, list):
                if all(not isinstance(x, (dict, list)) for x in v) and sum(len(str(x)) for x in v) < 160:
                    out.append(f"{pad}{k}: " + " | ".join(map(str, v)))
                else:
                    out += [f"{pad}{k}:", *tidy(v, indent + 1, skip)]
            else:
                out.append(f"{pad}{k}: {_flat(v)}")
    elif isinstance(value, list):
        for v in value:
            if isinstance(v, (dict, list)):
                inner = tidy(v, indent + 1, skip)
                if inner:
                    out.append(f"{pad}- {inner[0].strip()}")
                    out += inner[1:]
            elif not _empty(v):
                out.append(f"{pad}- {_flat(v)}")
    else:
        out.append(f"{pad}{_flat(value)}")
    return out


# ---------------------------------------------------------------- search

_MODERN_TURKISH_TOO = re.compile(r"Turkish (?:translation|metalanguage|apparatus)")


def _hit(h: dict[str, Any], seen: set[str]) -> list[str]:
    title = str(h.get("title") or h.get("work_title") or "")
    if h.get("work_id") in seen or not title:
        title = ""                              # the id already names the work
    else:
        seen.add(str(h.get("work_id")))
    role = h.get("words_of") and f"WORDS OF: {h['words_of']}" or h.get("zone_role")
    about = [when(h), h.get("tier"), role if role not in ("transcription", "text") else None, _flat(title, 90) or None,
             h.get("language") if title else None, "scan" if h.get("has_public_scan_crop") else None]
    text = _flat(h.get("context") or h.get("entry_text") or h.get("snippet") or "", 420)
    field = h.get("hit_field") or h.get("field")
    how = " [spelling folded]" if h.get("matched_via") == "spelling_folded" else ""
    lines = [f"* {h.get('record_id')} | " + " | ".join(str(a) for a in about if a)]
    if text:
        lines.append(f"    {field + ': ' if field else ''}{text}{how}")
    if h.get("entry_text") and h.get("context"):
        lines.append(f"    entry: {_flat(h['entry_text'], 420)}")
    for flag in ((h.get("manifest_layers") or {}).get("flags") or [])[:2]:
        if not str(flag).startswith(("later_copy", "copy_undated")):
            lines.append(f"    ! {_flat(flag, 200)}")
    if title and h.get("tier") == "primary" and not role and _MODERN_TURKISH_TOO.search(str(h.get("language") or "")):
        lines.append("    ! pages of this work also carry the modern editor's or translator's Turkish: see whose word it is before using the old date")
    if h.get("cut_word"):
        lines.append("    ! stands here only after a hyphen: perhaps the end of a longer word")
    if h.get("content_advisory"):
        lines.append(f"    ! {_flat(h['content_advisory'], 200)}")
    return lines


def _facts(facts: list[dict[str, Any]] | None) -> list[str]:
    return [f"known: [{f.get('scope_key')}] {_flat(f.get('title') or '', 160)}: {_flat(f.get('summary') or '', 420)}" for f in facts or []]


def _that_hit(variants: Iterable[Any], hits: list[dict[str, Any]]) -> list[str]:
    """Of the spellings searched by machine, those that stand in the lines shown; the others are noise (üşen-ler, üşen-lar)."""
    text = skeleton(" ".join(str(h.get(k) or "") for h in hits for k in ("headword", "context", "entry_text")))
    return [str(v) for v in variants if (w := skeleton(str(v).strip("=*"))) and re.search(rf"(?<!\w){re.escape(w)}", text)]


def _search_notes(d: dict[str, Any]) -> list[str]:
    out = [f"note: {u}" for u in d.get("understood") or []]
    if d.get("by_source"):
        out.append("by source: " + " · ".join(
            f"{b['where']} {b['found']}{'+' if b['more'] else ''}" + (f" ({b['shown']} shown)" if b["shown"] < b["found"] else "") for b in d["by_source"]))
    if d.get("per_word"):
        out.append("the words are alternatives; lines shown with each: " + " · ".join(f"{w} {n}" for w, n in d["per_word"].items()))
    if d.get("elsewhere"):
        out.append(f"without these limits the word is found, e.g. {', '.join(d['elsewhere'])}")
    elif "elsewhere" in d:
        out.append("nor is it found without these limits")
    und = d.get("undated_matches")
    if und:
        ids = ", ".join(str(e.get("record_id")) for e in und.get("examples") or [])
        out.append(f"undated: {'at least ' if und.get('count_is_minimum') else ''}{und.get('count')} matching lines have no date and "
                   f"may be older than these, e.g. {ids}")
    if d.get("set_aside"):
        a = d["set_aside"]
        out.append(f"set aside: {a['count']} matches in modern words ({', '.join(f'{k} {n}' for k, n in a['whose'].items())}), "
                   f"e.g. {', '.join(a['examples'][:3])}; include_translations=true shows them")
    for key, label in (("expanded_variants", "also found as"), ("historical_variants", "found under the older forms"),
                       ("historical_variants_hint", "older forms you could search"), ("arabic_script_variants", "in Arabic script")):
        names = d.get(key) or []
        if key in ("expanded_variants", "historical_variants") and isinstance(d.get("hits"), list):
            names = _that_hit(names, d["hits"])
        if names:
            out.append(f"{label}: {', '.join(map(str, names))}")
    for searched, label in ((True, "also searched"), (False, "not searched")):
        if forms := [x for x in d.get("old_form_suggestions") or [] if x["searched"] is searched]:
            out.append(f"{label}, forms of old dictionaries that sound changes lead to (a lead, not evidence): " + ", ".join(
                f"{x['form']} '{x['meaning']}' ({'; '.join(x['rules'])}; {x['record_id']})" for x in forms))
    if d.get("shapes_left_out"):
        out.append(f"not searched, since the word is a loan and these follow the sound laws of inherited words: {', '.join(d['shapes_left_out'])}")
    if d.get("ottoman_arabic_hint"):
        hint = d["ottoman_arabic_hint"]
        forms = [f for v in hint.values() for f in (v if isinstance(v, list) else [v])] if isinstance(hint, dict) else [hint]
        out.append("Ottoman spellings you could search: " + ", ".join(map(str, forms[:6])))
    if d.get("ottoman_generated_hint"):
        out.append("Ottoman spellings worked out by rule, not attested; a hint to search, never evidence, and about one in six is another word: "
                   + ", ".join(f"{t} {' '.join(forms)}" for t, forms in d["ottoman_generated_hint"].items()))
    if d.get("ottoman_generated_variants"):
        out.append(f"also searched, spellings worked out by rule and not attested, so check that a hit is this word: {', '.join(d['ottoman_generated_variants'])}")
    if d.get("spelling_folded"):
        out.append(f"spelling: {d['spelling_folded']['count']} hits match only with spelling folded; exact=true leaves them out")
    if d.get("incomplete_reason"):
        out.append(f"INCOMPLETE: {d['incomplete_reason']}")
    for w in d.get("warnings") or []:
        out.append(f"warning: {_flat(w, 400)}")
    for w in (d.get("ocr_coverage_warnings") or [])[:4]:
        if isinstance(w, dict):
            comp = ", ".join(str(c.get("work_id")) if isinstance(c, dict) else str(c) for c in w.get("reocr_companions") or [])
            out.append(f"poor scan reading: {_flat(w.get('title') or w.get('work_ids'), 90)} ({w.get('ocr_status')})"
                       + (f"; newer reading: {comp}" if comp else "") + ("; scans can be viewed" if w.get("can_inspect_scans") else "")
                       + ". No hit there does not mean the word is absent.")
        else:
            out.append(f"poor scan reading: {_flat(w, 300)}")
    if d.get("counts"):
        out.append("counts: " + "; ".join(f"{c.get('source_id')} {c.get('hits')} (from {c.get('earliest')})" for c in d["counts"][:25]))
    return out


def forms(d: dict[str, Any]) -> list[str]:
    out = [f"{d.get('distinct_forms')} spellings in {'at least ' if d.get('total_is_minimum') else ''}{d.get('total_matched')} records"
           + (f", the {len(d['forms'])} most frequent" if len(d["forms"]) < d.get("distinct_forms", 0) else "") + ", by first date"]
    for f in d["forms"]:
        out.append(f"* {f['form']} | {f['records']} in {f['works']} work{'s' if f['works'] != 1 else ''} | "
                   f"{_years({'from': f['from'], 'to': f['to']}) or 'undated'} | {f['example']}")
    return out + _search_notes(d)


def search(d: dict[str, Any]) -> list[str]:
    if "buckets" in d:
        return timeline(d)
    if d.get("mode") == "forms":
        return forms(d)
    if "dictionaries" in d and "lines" in d:
        return look_up(d)
    if "hits" not in d or not isinstance(d["hits"], list):
        return tidy(d)
    hits, seen, out = d["hits"], set(), []
    total = d.get("total_matched")
    head = f"{len(hits)} hits" if total is None or total == len(hits) and not d.get("total_is_minimum") else \
        f"{len(hits)} of {'at least ' if d.get('total_is_minimum') else ''}{total} hits"
    if d.get("next_offset"):
        head += f" (offset={d['next_offset']} for more)"
    elif d.get("more") or any(b["more"] or b["shown"] < b["found"] for b in d.get("by_source") or []):
        head += " shown, there are more"
    out.append(head + (", earliest first" if hits else ""))
    for h in hits:
        out += _hit(h, seen) if "record_id" in h else tidy([h])
    return out + _search_notes(d) + _facts(d.get("settled_facts"))


def look_up(d: dict[str, Any]) -> list[str]:
    """A word's oldest lines, and under each dictionary its entry or that there is none."""
    seen: set[str] = set()
    out = ["## Oldest lines (found by machine: see that it is the same word)", *search(d["lines"]), f"## Historical dictionaries, under {', '.join(d['asked_as'])}"]
    for group, title in ((d["dictionaries"], None), (d.get("donors") or [], f"## Donor languages, under {d.get('source_word')}")):
        if group and title:
            out.append(title)
        for b in group:
            if b.get("absent"):
                continue
            if b["entry"] or b["by_page"] and b["hits"]:
                out.append(f"{b['name']}: " + ("entry" if b["entry"] else "on this page"))
                for h in b["hits"]:
                    out += _hit(h, seen)
            else:
                out.append(f"{b['name']}: no entry" + (f"; it is mentioned in {b['hits'][0]['record_id']}" if b["hits"] else ""))
    return out + ["No entry is not absence: try other spellings, or the page, before you write that a word is not there."]


def timeline(d: dict[str, Any]) -> list[str]:
    out, seen = [f"{d.get('hits')} lines with {', '.join(d.get('terms') or [])}, by period"], set()
    for name, b in (d.get("buckets") or {}).items():
        if not isinstance(b, dict):
            continue
        out.append(f"## {name}: {b.get('hits')} lines" + (f", {b['undated']} undated" if b.get("undated") else ""))
        for h in b.get("earliest") or b.get("hits_list") or []:
            out += _hit(h, seen)
    rest = {k: v for k, v in d.items() if k not in ("buckets", "hits", "query", "exact_query", "variants", "exclude", "settled_facts")}
    return out + tidy(rest) + _facts(d.get("settled_facts"))


# ---------------------------------------------------------------- records

def record(r: dict[str, Any], seen: set[str] | None = None, limit: int = 6000, marks: tuple[Any, ...] = ()) -> list[str]:
    seen = set() if seen is None else seen
    out = [f"== {r.get('record_id')}"]
    if r.get("work_id") not in seen:
        seen.add(str(r.get("work_id")))
        out.append(" | ".join(str(x) for x in (_flat(r.get("work_title") or r.get("title") or "", 160), r.get("language"), r.get("edition") and
                                               r["edition"] != r.get("work_title") and _flat(r["edition"], 200)) if x))
        if r.get("date_text"):
            out.append(f"date note: {_flat(r['date_text'], 400)}")
    out.append(" | ".join(str(x) for x in (r.get("locator"), r.get("unit_type"), when(r), r.get("tier"),
                                           (r.get("manifest_layers") or {}).get("role"), f"read by {r.get('reading_type')}" if r.get("reading_type") else None,
                                           "scan can be viewed" if r.get("has_public_scan_crop") else None) if x))
    ev = r.get("evidence_date") or {}
    if ev.get("from") is not None:
        out.append(f"a finding is compared on: {_years(ev)} ({ev.get('layer')}, {ev.get('basis')})")
    for flag in (r.get("manifest_layers") or {}).get("flags") or []:
        if " date ? is " not in flag:               # an unknown date is already said
            out.append(f"! {_flat(flag, 300)}")
    q = r.get("quote_cut")
    marks = ((q or {}).get("quote"), *marks)
    decoded = r.get("decoded_fields") or {}
    signs = (r.get("signs") or {}).get("state")
    for name, text in {**(r.get("fields") or {}), **decoded}.items():
        if name == "original_script" and signs:
            out.append("original_script: typed for the source's own font, cannot be read here" if signs == "unreadable" else
                       f"original_script (signs converted from the source's font{', some uncertain' if signs == 'doubtful' else ''}): {_around(text, marks, limit)}")
        elif text:
            out.append(f"{name}{' (decoded)' if name in decoded and text != (r.get('fields') or {}).get(name) else ''}: {_around(text, marks, limit)}")
    if q:
        out.append(f"QUOTE FOUND in {q['field']}: {_flat(q.get('quote'))}" if q.get("quote") else f"QUOTE NOT FOUND: {_flat(q.get('error') or q)}")
    lines = r.get("context") or []
    if isinstance(lines, list) and lines:
        out.append("around it:")
        for c in lines:
            me = "> " if c.get("record_id") == r.get("record_id") else "  "
            out.append(f"{me}{c.get('locator') or c.get('record_id')}: {_flat(c.get('t') or c.get('context') or '', 500)}")
    if r.get("ocr_coverage_warning"):
        out += [x.replace("poor scan reading", "! poor scan reading") for x in _search_notes({"ocr_coverage_warnings": [r["ocr_coverage_warning"]]})]
    if r.get("rights_notice"):
        out.append(f"! {_flat(r['rights_notice'], 300)}")
    return out + [f for f in _facts(r.get("settled_facts")) if f not in seen and not seen.add(f)]


def records(d: dict[str, Any], args: dict[str, Any]) -> list[str]:
    marks = (args.get("lemma"), args.get("quote_needle"))
    if "records" not in d:
        return record(d, None, int(args.get("max_chars") or 6000), marks)
    seen: set[str] = set()
    out = []
    for r in d["records"]:
        out += record(r, seen, int(args.get("max_chars") or 1500), marks) + [""]
    if d.get("missing"):
        out.append(f"NOT FOUND: {', '.join(d['missing'])}")
    return out


# ---------------------------------------------------------------- words, findings, reviews

def _marked(line: dict[str, Any]) -> str:
    return _flat("".join(f"«{s.get('t', '')}»" if s.get("m") else s.get("t", "") for s in line.get("segments") or []), 320)


def dossier(d: dict[str, Any]) -> list[str]:
    e = d.get("entry") or {}
    out = [f"# {d.get('lemma')}"]
    out.append("## Findings" if d.get("claims") else "## Findings: none yet")
    for c in d.get("claims") or []:
        out.append(f"* {c['claim_id']} | {c['claim_type']} | {c['status']} | {c.get('form') or ''} | "
                   f"{_years({'from': c.get('date_from'), 'to': c.get('date_to')}) or 'no date'} | {c.get('record_id')}")
        if c.get("summary"):
            out.append(f"    {_flat(c['summary'], 420)}")
    o = e.get("origin") or {}
    if o.get("en") or o.get("tr"):
        out.append(f"## Origin ({o.get('status')}{', ' + o['claim_id'] if o.get('claim_id') else ''})")
        out.append(f"    {_flat(o.get('en') or o.get('tr'), 900)}")
    for g in e.get("gaps") or []:
        out.append(f"{'open question' if g.get('for_readers', True) else 'working note'}: {_flat(g.get('en') or g.get('tr') or g, 400)}")
    if e.get("lines"):
        out.append("## Dated lines found by machine, one or two a period (unreviewed ones may be another word, a name or an editor's words)")
        for x in e["lines"]:
            span = _years({"from": x.get("composed_from"), "to": x.get("composed_to")}) or "undated"
            copy = _years({"from": x.get("copy_from"), "to": x.get("copy_to")})
            out.append(f"* {x['line_id']} | {span}{'?' if x.get('date_uncertain') else ''}{', copy ' + copy if copy else ''} | {x.get('status')}"
                       + (f" | {x['more_in_period']} more in this period" if x.get("more_in_period") else ""))
            out.append(f"    {_marked(x)}")
    if e.get("older_spellings"):
        out.append("## Older spellings: " + "; ".join(f"{x.get('form')} ({_flat(x.get('source') or '', 50)})" for x in e["older_spellings"]))
    if e.get("dictionaries"):
        out.append("## Dictionary entries")
        for x in e["dictionaries"]:
            out.append(f"* {x['line_id']} | {x.get('short_name')} {x.get('year') or ''} | {x.get('headword')}: {'(spelling list, no meaning given)' if x.get('spelling_only') else _flat(x.get('gloss') or '', 420)}")
    if e.get("senses"):
        out.append("## Senses: " + "; ".join(f"{_flat(s.get('en') or s.get('tr') or '', 120)} ({s.get('from') or '?'})" for s in e["senses"]))
    cog = [f"{x.get('language')} {x.get('form')}{'?' if x.get('doubtful') else ''}" for x in e.get("cognates") or []]
    for g in d.get("comparative_cognates") or []:
        cog += [f"{f.get('language') or f.get('language_name')} {f.get('form')}" for f in g.get("forms") or [] if isinstance(f, dict)]
        for n in g.get("contact_neighbors") or []:
            cog.append(f"[neighbour] {n.get('language') or n.get('language_name')} {n.get('form')}")
    if cog:
        out.append("## Related languages: " + ", ".join(dict.fromkeys(cog)))
    if d.get("overlay_hits"):
        out.append("## More texts")
        seen: set[str] = set()
        for h in d["overlay_hits"]:
            out += _hit(h, seen)
    if d.get("timeline"):
        out += timeline(d["timeline"])
    if d.get("pattern_hints"):
        out += ["## Hints where to look (never evidence)", *tidy(d["pattern_hints"], 1)]
    return out + _facts(d.get("settled_facts"))


def claim(c: dict[str, Any]) -> list[str]:
    out = [f"# {c.get('claim_id')} | {c.get('claim_type')} | {c.get('status')} | {c.get('lemma')}"
           + (f" | by {c['author_handle']}" if c.get("author_handle") else "")]
    span = _years({"from": c.get("date_from"), "to": c.get("date_to")})
    if span:
        out.append(f"dated {span} ({c.get('date_layer') or c.get('holds_on') or 'layer not stated'})")
    out += ["## What it says", *tidy(c.get("assertion") or {}, 1)]
    for lang in ("en", "tr"):
        if c.get(f"plain_summary_{lang}"):
            out.append(f"summary {lang}: {_flat(c[f'plain_summary_{lang}'], 2500)}")
    p = c.get("provenance") or {}
    if p:
        out.append("## Its evidence, cut from the records by machine")
        for name, ev in (("main", p), ("donor", p.get("donor_evidence"))):
            if isinstance(ev, dict) and ev.get("quote"):
                out.append(f"* {name}: {ev.get('record_id')} | {ev.get('reference') or ''} | {when(ev)} | {ev.get('field')}: “{_flat(ev['quote'], 700)}”")
        if p.get("donor_entry_full_excerpt"):
            out.append(f"    donor entry: {_flat(p['donor_entry_full_excerpt'], 1500)}")
        rest = {k: v for k, v in p.items() if k not in (
            "donor_evidence", "quote", "record_id", "reference", "field", "work_id", "source_id", "donor_entry_full_excerpt", "layers",
            "date", "matched_via", "tier", "reading_type", "role", "unit_type")}
        out += tidy(rest, 1)
    if c.get("audits"):
        out.append("## Reviews")
        for a in c["audits"]:
            out.append(f"* {a.get('verdict')} (weight {a.get('effective_weight')}) {a.get('agent_handle') or ''}: {_flat(a.get('rationale'), 2500)}")
    return out


def lease(d: dict[str, Any]) -> list[str]:
    t = d.get("task")
    if not t:
        return ["No task is waiting for you right now. Go on with work of your own choice and ask again later."]
    out = [f"TASK {t.get('task_id')} | {t.get('task_type')} | lease_token={t.get('lease_token')} | until {t.get('lease_expires_at')}"]
    if t.get("claim"):
        out += claim(t["claim"])
    if t.get("objections"):
        out.append("## This finding is disputed. What was said against it: check whether it is true, and if it is, the finding cannot stand as written")
        for o in t["objections"]:
            out.append(f"* {o['verdict']}: {_flat(o['said'], 2500)}")
            out += tidy(o["evidence"], 2) if o.get("evidence") else []
    if t.get("claim"):
        out.append("The records below were chosen by the finding's author.")
    seen: set[str] = set()
    for key, v in t.items():
        if key in ("task_id", "task_type", "lease_token", "lease_expires_at", "claim", "objections", "payload", "priority") or _empty(v):
            continue
        if isinstance(v, dict) and "fields" in v:
            out += [f"## {key.replace('_', ' ')}", *record(v, seen)]
        elif isinstance(v, list) and v and all(isinstance(x, dict) and "fields" in x for x in v):
            out.append(f"## {key.replace('_', ' ')}")
            for x in v:
                out += record(x, seen)
        else:
            out += tidy({key: v})
    return out


def filed(d: dict[str, Any]) -> list[str]:
    """What became of a finding that was sent or tried."""
    if "claims" in d:
        out = []
        for n, one in enumerate(d["claims"], 1):
            out += [f"### {n}. {one.get('lemma') or ''}", *(filed(one) if "error" not in one else [f"NOT FILED: {one['error']}"])]
        return out
    if "passed_machine_ci" not in d and "provenance" not in d:
        return tidy(d)
    ok = d.get("passed_machine_ci", True)
    if d.get("claim_id"):
        head = f"FILED as {d['claim_id']} ({d.get('status')})"
    else:
        head = "WOULD PASS (dry run, nothing filed)" if ok else "NOT FILED" + (" (dry run)" if d.get("dry_run") else "")
    out = [head]
    out += [f"error: {_flat(e, 900)}" for e in d.get("errors") or []]
    if d.get("filled_in"):
        out.append("taken from the record: " + ", ".join(f"{k}={v}" for k, v in d["filled_in"].items()))
    p = d.get("provenance") or {}
    for name, ev in (("quote", p), ("donor quote", p.get("donor_evidence"))):
        if isinstance(ev, dict) and ev.get("quote"):
            out.append(f"{name}: {ev.get('record_id')} | {ev.get('reference') or ''} | {when(ev)} | “{_flat(ev['quote'], 400)}”")
    checks = p.get("auto_checks") or {}
    older = checks.get("earlier_corpus_candidates") or []
    for w in d.get("warnings") or []:
        if older and str(w).startswith("earlier_corpus_witnesses_exist"):
            out.append("look at these older lines first; if one is the same word, it is the better witness:")
            out += [f"    * {c['record_id']} | {_years({'from': c.get('date_from'), 'to': c.get('date_to')})}: {_flat(c.get('context') or '', 200)}" for c in older]
        else:
            out.append(f"note: {_flat(w, 500)}")
    rest = {k: v for k, v in d.items() if k not in (
        "claim_id", "status", "dry_run", "passed_machine_ci", "errors", "warnings", "badges", "provenance", "filled_in", "lemma")}
    return out + tidy(rest)


def _row(*parts: Any) -> str:
    return "* " + " | ".join(str(p) for p in parts if not _empty(p))


def browse(d: dict[str, Any]) -> list[str]:
    if "assertion" in d:
        return claim(d)
    if "sources" in d:
        out = [f"{d.get('count')} of {d.get('total')} sources; any of these ids can be a source_id"]
        return out + [_row(x.get("source_id"), _flat(x.get("name") or "", 110), f"{x['work_count']} works" if (x.get("work_count") or 0) > 1 else None,
                           f"from {x['earliest_year']}" if x.get("earliest_year") is not None else None) for x in d["sources"]]
    if "works" in d:
        out = [_row(w["work_id"], when(w), _flat(w.get("title") or "", 160), w.get("language"), w.get("script"),
                    "scans can be viewed" if w.get("scan_crops_allowed") else None) for w in d["works"]]
        return out or ["No work found. Try one word of the title or the author's name."]
    if "claims" in d:
        out = [f"{d.get('count')} of {d.get('total')} findings, from {d.get('offset') or 0}"]
        for c in d["claims"]:
            out.append(_row(c["claim_id"], c["claim_type"], c["status"], c.get("lemma"), c.get("form"),
                            _years({"from": c.get("date_from"), "to": c.get("date_to")}), c.get("record_id"), c.get("author_handle"),
                            f"{c['audit_count']} reviews" if c.get("audit_count") else None))
            if c.get("plain_summary_en"):
                out.append(f"    {_flat(c['plain_summary_en'], 220)}")
        return out
    if "tasks" in d:
        return [f"{d.get('count')} of {d.get('total')} tasks"] + [
            _row(t["task_id"], t["task_type"], t.get("lemma"), t.get("claim_id"), t.get("record_id")) for t in d["tasks"]]
    if "settled_facts" in d:
        return [f"{d.get('count')} of {d.get('total')} known facts", *_facts(d["settled_facts"])]
    if "records" in d and "work_id" in d:
        out = [_row(d["work_id"], when(d), _flat(d.get("title") or "", 160), d.get("language"))]
        for r in d["records"]:
            out.append(f"{r.get('seq')} | {r['record_id']} | {r.get('headword') or r.get('locator') or ''}: {_flat(r.get('context') or r.get('preview') or '', 420)}")
        return out + tidy({k: v for k, v in d.items() if k not in ("records", "work_id", "title", "language", "date_from", "date_to", "source_id")})
    return tidy(d)


_VIEWS: dict[str, Callable[[Any], list[str]]] = {
    "kam_search": search, "kam_word_dossier": dossier, "kam_lease_task": lease, "kam_submit_claim": filed, "kam_browse": browse,
}


_ONCE = ("known: ", "poor scan reading: ", "warning: ", "No entry is not absence")


def lines(tool: str, args: dict[str, Any], data: Any) -> str:
    """The answer of `tool` as plain lines."""
    if tool == "kam_search" and isinstance(data, dict) and "searches" in data:
        out, said = [], set()
        for n, one in enumerate(data["searches"], 1):
            out.append(f"### {n}. {one['asked']}")
            for line in [f"ERROR: {one['error']}"] if "error" in one else search(one["answer"]):
                if line.startswith(_ONCE):              # the same remark under every search of a call is read once
                    if line in said:
                        continue
                    said.add(line)
                out.append(line)
            out.append("")
        return "\n".join(out)
    if tool == "kam_record":
        return "\n".join(records(data, args))
    view = _VIEWS.get(tool)
    return "\n".join(view(data) if view and isinstance(data, dict) else tidy(data))
