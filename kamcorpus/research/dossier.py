"""Word dossier: one call that gathers what an etymology agent otherwise collects with many lookups.

For TERM* … it returns:
  1. timeline: the phase-2 timeline (period buckets; translation-only and non-Turkic-layer hits set aside; legacy-font
     text decoded), condensed to each bucket's dating frontier (absolute earliest … earliest on the strongest basis);
  2. dictionaries: headword entries for the terms in every dictionary source (Clauson re-OCR, DTS, Boeschoten, DLT
     index, Kitâbü'l-İdrâk, Wilkens, Tietze, TMEN, Yeni Tarama, Grønbech's Codex Cumanicus index, Kaikki,
     savelyevturkic, Wiktionary page refs into Meninski/Redhouse/Radloff …), each with its gloss and its own
     etymology text, both as stored;
  3. stated etymologies: every etymology statement found in those entries, with the languages it names and whether
     it hedges ("possibly", "?", "muhtemelen" …): who says what, and how sure;
  4. homograph warnings: numbered headwords and entries with unrelated glosses.
Donor-language dictionaries are not searched with the Turkish word (spellings differ); use --donor FORM LANG-SOURCE
for those, e.g. --donor 'bītāb' steingass_tb.

Everything is read-only and shows stored fields; it is a starting point, not evidence: read each record you cite.
  uv run python -m kamcorpus.research.dossier 'kerhane' 'kârhâne' [--exclude REGEX] [--json] [--per-source 4]
"""
from __future__ import annotations

import argparse
import json
import re
import sys

from kamcorpus import legacy_font
from kamcorpus.phase2 import search, timeline as TL

DICTS = [  # (source_id, label, extra SQL condition)
    ("clauson_edpt", "Clauson, EDPT (1972), re-OCR", "r.record_id LIKE '%:ocr'"),
    ("dts_2016", "Drevnetjurkskij slovar' (2016 ed.)", None),
    ("boeschoten_emt", "Boeschoten, Dictionary of Early Middle Turkic (2023)", None),
    ("dlt_tdk_dizin", "DLT index (TDK, Atalay)", None),
    ("oa_theses", "Kitâbü'l-İdrâk (Aldemir 2020) / Atebetü'l-Hakâyık concordance",
     "r.unit_type IN ('entry','concordance_entry')"),
    ("wilkens", "Wilkens, Handwörterbuch des Altuigurischen (2021)", None),
    ("tietze_tettl", "Tietze, TETTL", "r.unit_type = 'dict_entry'"),
    ("doerfer_tmen", "Doerfer, TMEN II", "r.unit_type = 'dict_entry'"),
    ("kahane_tietze", "Kahane & Tietze, Lingua Franca in the Levant (1958), re-OCR", "r.unit_type = 'dict_entry'"),
    ("yeni_tarama", "Dilçin, Yeni Tarama Sözlüğü (1983)", "r.unit_type = 'dict_entry'"),
    ("gronbech_cc", "Grønbech, Codex Cumanicus index (1942; Turkish tr. 1992)", "r.unit_type = 'dict_entry'"),
    ("kaikki", "Wiktionary (Kaikki): Turkish, Ottoman, Old Turkic …", "r.unit_type = 'dict_entry'"),
    ("savelyevturkic", "Savelyev & Robbeets Turkic cognate sets", None),
    ("wiktionary_refs", "Wiktionary page refs into Meninski / Redhouse / Kâmûs / Radloff (scan links)", None),
]
HEDGE = re.compile(r"(?i)(?<!\w)(possibly|perhaps|probably|prob\.|maybe|doubtful|uncertain|unclear|obscure|"
                   r"vielleicht|wohl|vermutlich|unsicher|fraglich|muhtemelen|belki|olasılıkla|şüpheli|kuşkulu|"
                   r"sanırım|galiba)(?!\w)|\(\?\)")
LANGS = re.compile(r"(?i)(?<!\w)(Proto-Turkic|Old Turkic|Uyghur|Uighur|Karakhanid|Chagatai|Kipchak|Mongolian|Mongolic|"
                   r"Middle Mongol|Khitan|Arabic|Persian|Sogdian|Pahlavi|Middle Persian|Parthian|Khotanese|Sanskrit|"
                   r"Tocharian|Chinese|Greek|Latin|Italian|Venetian|Genoese|French|Armenian|Syriac|Aramaic|Hebrew|"
                   r"Slavic|Russian|Bulgarian|Hungarian|Romanian|English|German|"
                   r"Ar\.|Far\.|Fa\.|Yun\.|İt\.|Fr\.|Moğ\.|Ermeni|Arapça|Farsça|Rumca|Yunanca|İtalyanca|Fransızca|"
                   r"Moğolca|Çince|Soğdca|Sogdca|Ermenice|Süryanice|Aramice|"
                   r"arab\.|pers\.|mong\.|chin\.|griech\.|sogd\.|skr\.|l\.-w\.|loan-?word)(?!\w)")


def _pattern(terms):
    pats = []
    for t in terms:
        sk = re.sub("[" + search._APOS + "]", "", search.skeleton(t.rstrip("*"))).replace("-", "")
        for v in {sk, _DIGRAPH.sub("", sk).replace("ş", "s")}:
            pats.append(re.compile(r"^" + re.escape(v) + (r"\w*" if t.endswith("*") else r"") + r"$"))
    return pats


class _Digraph:
    """Steingass/Lane digraphs (k͟h, g͟h, s͟h …) folded to the one-letter values of other notations (ḫ, ġ, ş …)."""
    _R = re.compile(r"kh|gh|sh|zh|ch|dh|th")
    _M = {"kh": "h", "gh": "g", "sh": "s", "zh": "z", "ch": "c", "dh": "d", "th": "t"}

    def sub(self, _repl, s):
        return self._R.sub(lambda m: self._M[m.group(0)], s)


_DIGRAPH = _Digraph()


def _hw_keys(*fields, enc=None):
    """Match keys of a headword (and its transliteration): skeleton tokens without numbering, colons, brackets,
    apostrophes; hyphenated forms also joined (bī-tāb -> bitab); each also with digraphs folded."""
    keys = set()
    for hw in fields:
        if not hw:
            continue
        h = legacy_font.decode(hw, enc) if enc else hw
        h = search.skeleton(h)
        h = re.sub(r"\(.*?\)|\[.*?\]", " ", h)
        h = re.sub(r"[\d:¹²³⁴⁵*=.,;!?/|'’‘ʿʾ]+", " ", h)
        for tok in h.split():
            for k in {tok.strip("-–"), tok.replace("-", "").replace("–", "")}:
                if k and re.search(r"[^\W\d_]", k):      # any script (Cyrillic, Armenian, Georgian …), not digits only
                    keys |= {k, _DIGRAPH.sub("", k).replace("ş", "s")}
    return keys


def _match(pats, keys):
    return any(p.match(k) for p in pats for k in keys)


def _exact_match(terms, *fields):
    import unicodedata
    ex = [unicodedata.normalize("NFC", t[1:].rstrip("*")).lower() for t in terms if t.startswith("=")]
    if not ex:
        return False
    for f in fields:
        for tok in re.findall(r"[\w'’-]+", unicodedata.normalize("NFC", f or "").lower()):
            tok = tok.strip("-")
            if any(tok == e or (t.endswith("*") and tok.startswith(e)) for e, t in zip(ex, [t for t in terms if t.startswith("=")])):
                return True
    return False


def dictionaries(terms, per_source=4, con=None):
    con = con or search._con()
    sk_terms = [t for t in terms if not t.startswith("=")]
    q = " OR ".join(x for x in (search.term(t) for t in sk_terms) if x)
    fq = " OR ".join('"' + t[1:].rstrip("*").replace('"', "") + '"' + ("*" if t.endswith("*") else "")
                     for t in terms if t.startswith("="))
    pats = _pattern(sk_terms)
    out = []
    from kamcorpus.research import blind
    for src, label, cond in DICTS:
        if blind.hidden(src):
            continue
        sql = ("SELECT r.record_id, r.headword, r.gloss, r.etymology, r.body, r.transcription, r.date_text, r.extra, "
               "r.unit_type, r.transliteration FROM n.records_norm x JOIN records r ON r.rowid = x.rowid WHERE x.sk MATCH ? "
               "AND r.source_id = ?" + (f" AND {cond}" if cond else "") + " LIMIT 400")
        rows = []
        res = list(con.execute(sql, [q, src])) if q else []
        if fq:
            res += list(con.execute(sql.replace("FROM n.records_norm x JOIN records r ON r.rowid = x.rowid",
                                                "FROM records_fts x JOIN records r ON r.rowid = x.rowid")
                                       .replace("x.sk MATCH ?", "records_fts MATCH ?"), [fq, src]))
        seen = set()
        for rid, hw, gl, et, body, tr, dt, ex, ut, tl in res:
            if rid in seen:
                continue
            seen.add(rid)
            enc = legacy_font.is_encoded(ex)
            if not hw or not (_match(pats, _hw_keys(hw, tl, enc=enc)) or _exact_match(terms, hw, tl)):
                continue
            text = body or tr or ""
            if blind.hidden(src, None, ut):
                continue
            if blind.active():
                et = ""
            rows.append({"record_id": rid, "headword": hw, "gloss": (gl or "")[:300],
                         "etymology": (et or "")[:500], "text": text[:700], "unit_type": ut,
                         "scan_record": (json.loads(ex).get("ocr_record") or json.loads(ex).get("scan_record"))
                         if ex and src == "wiktionary_refs" else None})
        if rows:
            out.append({"source": src, "label": label, "n": len(rows), "entries": rows[:per_source]})
    return out


def stated_etymologies(dicts):
    from kamcorpus.research import blind
    if blind.active():
        return []
    out = []
    for d in dicts:
        for e in d["entries"]:
            txt = " ".join(x for x in (e["etymology"], e["text"] if d["source"] in
                                       ("clauson_edpt", "tietze_tettl", "doerfer_tmen", "wilkens", "oa_theses", "kahane_tietze") else "")
                           if x)
            if not txt:
                continue
            langs = sorted({m.group(1) for m in LANGS.finditer(txt)})
            if not langs and not e["etymology"]:
                continue
            hedges = sorted({(m.group(1) or m.group(0)).lower() for m in HEDGE.finditer(txt)})
            out.append({"source": d["source"], "record_id": e["record_id"], "headword": e["headword"],
                        "languages_named": langs, "hedged": bool(hedges), "hedge_words": hedges,
                        "excerpt": (e["etymology"] or e["text"])[:400]})
    return out


def homographs(dicts):
    warn = []
    for d in dicts:
        hws = [e["headword"] for e in d["entries"]]
        if any(re.search(r"\d|[¹²³⁴]|\bI+\b", h or "") for h in hws) or (d["n"] > 1 and d["source"] in
                                                                       ("tietze_tettl", "clauson_edpt", "kaikki", "wilkens")):
            warn.append({"source": d["source"], "headwords": hws[:6],
                         "glosses": [(e["gloss"] or e["text"])[:80] for e in d["entries"][:6]]})
    return warn


def condensed_timeline(terms, exclude=None, con=None):
    t = TL.timeline(terms, exclude, top=3, con=con)
    out = {"hits": t["hits"], "buckets": {}}
    if t.get("variants"):
        out["variants_searched"] = t["variants"]
    for b, d in t["buckets"].items():
        if b == TL.OTHER:
            out["buckets"][b] = {"hits": d["hits"]}
            continue
        fr = [{"record_id": h["record_id"], "date": TL._date(h), "basis": h["date_basis"], "forms": h["forms"][:3],
               "work": (h.get("title") or h["work_id"] or "")[:70], "context": h["context"][:160],
               **({"font_encoded": True} if h.get("font_encoded") else {})} for h in d["frontier"]]
        out["buckets"][b] = {"hits": d["hits"], "dated": d["dated"], "undated": d["undated"],
                             "set_aside": d.get("translation_only", 0) + d.get("excluded_among_checked", 0),
                             "frontier": fr,
                             "undated_examples": [{"record_id": h["record_id"], "forms": h["forms"][:3],
                                                   "context": h["context"][:120]} for h in d["undated_examples"][:2]]}
    return out


_ARABIC = re.compile(r"[؀-ۿݐ-ݿﭐ-﷿ﹰ-﻿]")
_AR_MARKS = re.compile(r"[ً-ٰٟۖ-ۭـ]")
_DONOR_CACHE: dict = {}


def _ar_key(s):
    """Arabic/Persian headword key: no vowel marks, hamza seats and letter variants folded, no spaces/ZWNJ."""
    s = _AR_MARKS.sub("", s or "")
    s = s.translate(str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا", "ى": "ي", "ی": "ي", "ئ": "ي", "ؤ": "و",
                                   "ک": "ك", "ة": "ه", "ۀ": "ه", "ء": None, "\u200c": None, " ": None}))
    return "".join(_ARABIC.findall(s))


_GREEK = re.compile(r"[\u0370-\u03ff\u1f00-\u1fff]")


def _gr_key(s):
    import unicodedata
    s = unicodedata.normalize("NFD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c)).lower().replace("ς", "σ")
    return "".join(_GREEK.findall(s))


def donor_lookup(form, source, per_source=6, con=None):
    """Headword lookup in a donor dictionary: scans the source's headwords (and transliterations) directly, since
    hyphenated romanisations (bī-tāb) and Arabic-script headwords don't match a skeleton query. FORM may be Latin
    (any romanisation; k͟h/kh = ḫ) or Arabic script (matched without vowel marks)."""
    con = con or search._con()
    if source not in _DONOR_CACHE:
        src, _, lang = source.partition(":")      # 'kaikki_donor:Armenian' restricts to one language
        sql = ("SELECT record_id, headword, transliteration, gloss, etymology, body FROM records "
               "WHERE source_id = ? AND headword IS NOT NULL AND unit_type = 'dict_entry'" if src == "kaikki_donor" else
               "SELECT record_id, headword, transliteration, gloss, etymology, body FROM records "
               "WHERE source_id = ? AND headword IS NOT NULL")
        args = [src]
        if lang:
            sql += " AND language = ?"
            args.append(lang)
        _DONOR_CACHE[source] = con.execute(sql, args).fetchall()
    keep = []
    if _ARABIC.search(form):
        k = _ar_key(form)
        hits = [r for r in _DONOR_CACHE[source] if k and _ar_key(r[1]) == k]
        if not hits:     # Lane lists derived forms inside root entries: fall back to headwords containing the key
            hits = [r for r in _DONOR_CACHE[source] if k and len(k) >= 3 and k in _ar_key(r[1])][:per_source]
    elif _GREEK.search(form):
        k = _gr_key(form)
        hits = [r for r in _DONOR_CACHE[source] if k and _gr_key(r[1]) == k]
    else:
        pats = _pattern([form])
        hits = [r for r in _DONOR_CACHE[source] if _match(pats, _hw_keys(r[1], r[2]))]
    from kamcorpus.research import blind
    for rid, hw, tl, gl, et, body in hits[:per_source]:
        g = blind.strip_descendants(gl or body or "")
        keep.append({"record_id": rid, "headword": hw, "gloss": g[:300],
                     "etymology": "" if blind.active() else (et or "")[:400], "context": ""})
    return keep


_XREF = re.compile(r"(?:^|[\s,;(])(?:b\.|bk\.|bkz\.|→|->|<|see|s\.|vgl\.)\s*([A-Za-zçğıöşüâîûÇĞİÖŞÜ:’'-]{3,30})")


def cross_refs(dic, terms):
    """Headwords that Tietze / Yeni Tarama / Kaikki entries point to ('kerhane, b. karhane', '< badıhava')."""
    have = {search.skeleton(t.strip("=*")) for t in terms}
    out = []
    for d in dic:
        if d["source"] not in ("tietze_tettl", "yeni_tarama", "kaikki", "boeschoten_emt"):
            continue
        for e in d["entries"]:
            for m in _XREF.finditer((e["text"] or "")[:300] + " " + (e["etymology"] or "")[:200]):
                w = m.group(1).replace(":", "").strip("-’'")
                if len(w) >= 3 and search.skeleton(w) not in have and w not in out:
                    out.append(w)
    return out[:4]


def variant_hits(word, con=None, max_n=60):
    """For each spelling variant of WORD (kamcorpus.research.variants): skeleton hits, dated hits and the earliest
    date_from, so the agent sees which notations' spellings actually occur. Counts only, not checked hits."""
    from kamcorpus.research import variants as VAR
    con = con or search._con()
    out = []
    for t, notation, rules in VAR.variants(word, max_n)["variants"]:
        q = search.term(t)
        if not q:
            continue
        n, nd, mn = con.execute("SELECT count(*), count(r.date_from), min(r.date_from) FROM n.records_norm x "
                                "JOIN records r ON r.rowid = x.rowid WHERE x.sk MATCH ?", [q]).fetchone()
        if n:
            out.append({"term": t, "notation": notation, "rules": rules, "hits": n, "dated": nd, "earliest": mn})
    return out


def dossier(terms, exclude=None, per_source=4, donors=(), follow=True, variants_of=None):
    con = search._con()
    dic = dictionaries(terms, per_source, con)
    xr = cross_refs(dic, terms) if follow else []
    if xr:
        extra = dictionaries(xr, per_source, con)
        for d in extra:
            d["label"] += f" (via cross-reference: {', '.join(xr)})"
        dic += extra
    vh = variant_hits(variants_of, con) if variants_of else []
    return {"terms": terms, "exclude": exclude, "cross_references_followed": xr, "variant_hits": vh,
            "timeline": condensed_timeline(terms, exclude, con),
            "dictionaries": dic,
            "stated_etymologies": stated_etymologies(dic),
            "homograph_warnings": homographs(dic),
            "donor_entries": [{"form": f, "source": s, "entries": donor_lookup(f, s, con=con)} for f, s in donors],
            "note": "Starting point only: read every record you cite (METHOD.md rule 6)."}


def render(d):
    L = [f"# dossier: {' '.join(d['terms'])}" + (f" (exclude /{d['exclude']}/)" if d["exclude"] else ""), ""]
    L.append(f"## Timeline ({d['timeline']['hits']} skeleton hits)")
    for b, v in d["timeline"]["buckets"].items():
        if "frontier" not in v:
            L.append(f"- {b}: {v['hits']} hits (secondary, not ranked)")
            continue
        L.append(f"- **{b}**: {v['hits']} hits, {v['dated']} dated, {v['undated']} undated, {v['set_aside']} set aside")
        for h in v["frontier"]:
            L.append(f"  - {h['date']} {h['basis']} `{h['record_id']}` {', '.join(h['forms'])}"
                     f"{' [legacy font]' if h.get('font_encoded') else ''}: {h['context'][:140]}")
        for h in v["undated_examples"]:
            L.append(f"  - undated `{h['record_id']}` {', '.join(h['forms'])}: {h['context'][:100]}")
    if d.get("variant_hits"):
        L += ["", "## Spelling variants that occur (counts only; run the timeline on the promising ones)"]
        for v in sorted(d["variant_hits"], key=lambda v: (v["earliest"] is None, v["earliest"] or 0)):
            L.append(f"- `{v['term']}` ({v['notation']}: {', '.join(v['rules']) or 'modern'}): {v['hits']} hits, "
                     f"{v['dated']} dated, earliest date_from {v['earliest']}")
    L += ["", "## Dictionaries"]
    for s in d["dictionaries"]:
        L.append(f"- **{s['label']}** ({s['n']} matching headwords)")
        for e in s["entries"]:
            body = e["gloss"] or e["text"]
            L.append(f"  - `{e['record_id']}` **{e['headword']}**: {body[:260].replace(chr(10), ' ')}"
                     + (f" | etym: {e['etymology'][:200]}" if e["etymology"] else "")
                     + (f" | scan: `{e['scan_record']}`" if e.get("scan_record") else ""))
    L += ["", "## Stated etymologies (who says what, how sure)"]
    for s in d["stated_etymologies"]:
        L.append(f"- `{s['record_id']}` ({s['source']}): names {', '.join(s['languages_named']) or '-'}"
                 f"{'; HEDGED: ' + ', '.join(s['hedge_words']) if s['hedged'] else ''}: {s['excerpt'][:220].replace(chr(10), ' ')}")
    if d["homograph_warnings"]:
        L += ["", "## Homograph warnings"]
        for w in d["homograph_warnings"]:
            L.append(f"- {w['source']}: {' | '.join(w['headwords'])}")
    for x in d["donor_entries"]:
        L += ["", f"## Donor lookup {x['form']} in {x['source']}"]
        for e in x["entries"]:
            L.append(f"- `{e['record_id']}` **{e['headword']}**: {(e['gloss'] or e['context'])[:240]}")
    from kamcorpus.research import blind
    L += ["", d["note"]] + ([blind.NOTE] if blind.active() else [])
    return "\n".join(L)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("terms", nargs="+")
    ap.add_argument("--exclude")
    ap.add_argument("--per-source", type=int, default=4)
    ap.add_argument("--donor", nargs=2, action="append", metavar=("FORM", "SOURCE"), default=[])
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--variants", metavar="WORD", help="also count hits of WORD's spelling variants (research.variants)")
    a = ap.parse_args()
    d = dossier(a.terms, a.exclude, a.per_source, [tuple(x) for x in a.donor], variants_of=a.variants)
    print(json.dumps(d, ensure_ascii=False, indent=1) if a.json else render(d))


if __name__ == "__main__":
    sys.exit(main())
