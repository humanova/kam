"""Claim ledger: the one structured argument behind a word page (corpus/ledger/<word>.json).

A word page tells one argument twice: a plain story for a general reader and a scholarly argument with quotes. Both are
rendered from this ledger, so they cannot drift apart.
A ledger is a list of claims. Each claim has a status that says what kind of evidence carries it, and evidence items
that point into the corpus by span: the quote is cut out of the stored record by this tool, never typed by an agent.

  status       what it needs                                          plain wording (step 4)
  attested     a primary record (a text of its period) supporting it  "is found in …"
  recorded     a dictionary entry (lexicon tier)                      "is listed in … (dictionary of …)"
  cited        only a quotation carried by another work               "is reported by … to appear in …; not seen by us"
  stated       an authority's statement (scholarship or lexicon tier, "… says / derives it from …"
               an etymology field, a reference file)
  inferred     other claims (depends_on)                              "this suggests / probably …"
  unattested   a recorded search with its hit count (query)           "no record shows …"

Evidence tiers (corpus/curation/references.json; dict_citation and date_basis secondary_quote are always
secondary_quote): primary, lexicon, scholarship, secondary_quote. Reading types: text (digital text), ocr (machine
OCR, uncorrected), scan (our reading of the page image, stored beside the OCR span and the page; a crop is shown on the
page when there is one).

Agents build evidence with `quote` and check the file with `check` before finishing:

  uv run python -m kamcorpus.research.ledger quote RECORD_ID 'text as it stands in the record' [--field F] [--context 3]
  uv run python -m kamcorpus.research.ledger quote RECORD_ID 'OCR as it stands' --scan 'what the scan shows'
  uv run python -m kamcorpus.research.ledger quote --file FILE.json --path entries/0/etymology 'text'
  uv run python -m kamcorpus.research.ledger context RECORD_ID [--n 15]     # neighbouring lines of the same work
  uv run python -m kamcorpus.research.ledger ref RECORD_ID                  # the scholarly reference
  uv run python -m kamcorpus.research.ledger new WORD                       # an empty ledger
  uv run python -m kamcorpus.research.ledger check [corpus/ledger/W.json …] [--rerun-gaps] [--json]

`quote` prints an evidence object (JSON) to paste into a claim; the reference and the context go to stderr. If the text
is not in the record it exits 1 and lists the closest passages, so the agent quotes what the record says (for OCR,
the OCR as it stands; a better reading goes in --scan). `check` exits 1 on any error.
"""
from __future__ import annotations

import argparse
import datetime as dt
import difflib
import json
import re
import sqlite3
import sys
import unicodedata
from functools import lru_cache
from pathlib import Path

from kamcorpus import db
from kamcorpus.fetch import ROOT

SCHEMA = "kam-ledger/1"
from kamcorpus import config as _config
# a contributor's ledgers live in their workspace (KAM_WORKSPACE/ledger); the project's in corpus/ledger
LEDGER_DIR = (_config.workspace() / "ledger") if _config.workspace() else ROOT / "corpus" / "ledger"
REFS = ROOT / "corpus" / "curation" / "references.json"

TIERS = ("primary", "lexicon", "scholarship", "secondary_quote")
READINGS = ("text", "ocr", "scan")
STATUSES = ("attested", "recorded", "cited", "stated", "inferred", "unattested")
KINDS = ("attestation", "form", "sense", "sound_change", "morphology", "donor", "origin", "chronology", "gap", "other")
ROLES = ("supports", "contradicts", "context")
HYP = ("preferred", "open", "rejected")
VERDICT = ("confirmed", "consensus", "open", "disputed")
CONFIDENCE = ("high", "medium", "low")
INDEPENDENT = ("yes", "no", "unknown")
FIELDS = ("transliteration", "transcription", "original_script", "translation", "headword", "gloss", "etymology", "body")
OCR_UNITS = {"ocr_page", "ocr_verse", "scan_page", "scan_page_derived"}
_OCR_HINT = re.compile(r"(?i)\bocr\b|tesseract|paper capture|kodak capture|scan text layer|_djvu\.txt")
_DIGITAL_HINT = re.compile(r"(?i)born-digital|no ocr")
PAGE_UNITS = {"book_page", "scan_page", "bulletin_page", "article_page", "portal_item", "study_page"}


# ---------------------------------------------------------------- corpus access

def _con():
    """Read-only; with a workspace (KAM_WORKSPACE) its records are overlaid on the base (db.connect_ro)."""
    return db.connect_ro(row_factory=sqlite3.Row)


def _layers(row):
    from kamcorpus import manifest
    return manifest.layers_for(row.get("record_id"), row.get("work_id"), row.get("source_id"))


def record(c, rid):
    """(current record_id, row as dict) following record_aliases; (None, None) if it resolves to nothing."""
    cur = db.resolve(rid, c)
    if not cur:
        return None, None
    return cur, dict(c.execute("SELECT * FROM records WHERE record_id = ?", (cur,)).fetchone())


@lru_cache(None)
def refs():
    reg = json.loads(REFS.read_text(encoding="utf-8"))
    own = REFS.with_name("references.local.json")       # files that exist on this computer only
    if own.exists():
        for part, entries in json.loads(own.read_text(encoding="utf-8")).items():
            reg.setdefault(part, {}).update(entries)
    return reg


def _extra(row):
    try:
        return json.loads(row.get("extra") or "{}") or {}
    except ValueError:
        return {}


def tier_of(row):
    """(tier, from_registry). dict_citation / secondary_quote dates are always secondary_quote."""
    if row["unit_type"] == "dict_citation" or row.get("date_basis") == "secondary_quote":
        return "secondary_quote", True
    lay = _layers(row)
    if lay:                                    # a source manifest's zone decides (editor's prose is not primary)
        return lay.tier, True
    w = refs()["works"].get(row.get("work_id") or "", {})
    s = refs()["sources"].get(row["source_id"], {})
    t = w.get("tier") or s.get("unit_types", {}).get(row["unit_type"]) or s.get("tier")
    if t:
        return t, True
    # unregistered: a dictionary entry is lexicon; a page of a book is not a primary text unless a manifest or the
    # registry says so (an edition's introduction would otherwise pass as an attestation)
    if row.get("headword"):
        return "lexicon", False
    return ("scholarship" if row["unit_type"] in PAGE_UNITS else "primary"), False


def reading_of(row):
    lay = _layers(row)
    if lay and lay.text_kind:                  # declared in the source manifest
        return "text" if lay.text_kind in ("born_digital", "typed") else "ocr"
    layer = str(_extra(row).get("text_layer") or "")
    if layer and _DIGITAL_HINT.search(layer) and not _OCR_HINT.search(layer):
        return "text"
    if row["unit_type"] in OCR_UNITS or "OCR" in (row.get("script") or "") or "ocr" in (row.get("record_id") or ""):
        return "ocr"
    if layer and layer not in ("0", "none"):
        return "ocr"                           # a PDF text layer of unknown kind: treat as OCR until measured
    if _OCR_HINT.search(row.get("extra") or "") or _OCR_HINT.search(row.get("edition") or ""):
        return "ocr"
    return "text"


def evidence_date(row):
    """The date evidence carries: the manifest's safe date (with its layers) if one covers the record, else the
    record's own date."""
    lay = _layers(row)
    if lay:
        f, t, basis, layer = lay.safe()
        from kamcorpus import manifest
        return {"from": f, "to": t, "basis": manifest.to_date_basis(basis, f, t), "layer": layer}
    return {"from": row.get("date_from"), "to": row.get("date_to"), "basis": row.get("date_basis")}


def _loc(spec, loc):
    if spec and loc:
        return re.sub(spec[0], spec[1], loc)
    return loc


def reference(c, row):
    """(reference string, from_registry): 'Short title, locator'."""
    w = refs()["works"].get(row.get("work_id") or "", {})
    s = refs()["sources"].get(row["source_id"], {})
    short = w.get("short") or s.get("short")
    known = bool(short)
    if not short:
        t = c.execute("SELECT title FROM works WHERE work_id = ?", (row.get("work_id"),)).fetchone()
        short = (t["title"] if t and t["title"] not in (None, "", "-", "Unknown") else None) or row.get("edition") \
            or row.get("work_id") or row["source_id"]
    loc = _loc(w.get("locator") or s.get("locator"), row.get("locator"))
    ex = _extra(row)
    if ex.get("printed_page") and "p." not in (loc or ""):
        loc = f"{loc} (p. {ex['printed_page']})"
    return f"{short}, {loc}" if loc else short, known


def _file_reg(path):
    for pre, v in refs()["files"].items():
        if str(path).startswith(pre):
            return v
    return None


def file_reference(path, jpath):
    reg = _file_reg(path) or {}
    word = Path(path).stem
    loc = (reg.get("locator") or "{word}").format(word=word, path=jpath)
    return f"{reg.get('short') or path}, {loc}", bool(reg)


def _jget(obj, jpath):
    for k in [p for p in jpath.split("/") if p]:
        obj = obj[int(k)] if isinstance(obj, list) else obj[k]
    return obj


def file_text(path, jpath):
    v = _jget(json.loads((ROOT / path).read_text(encoding="utf-8")), jpath)
    return v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)


# ---------------------------------------------------------------- finding a span

def _normalised(s):
    """(normalised string, map from normalised index to raw index): NFC per character, lower-case where that keeps the
    length, whitespace runs folded to one space, typographic quotes/apostrophes folded."""
    out, idx = [], []
    fold = {"’": "'", "‘": "'", "ʼ": "'", "“": '"', "”": '"', "«": '"', "»": '"', "‎": "", "‏": "", "­": "",
            "–": "-", "—": "-", "‐": "-", "‑": "-"}
    prev_space = False
    for i, ch in enumerate(s):
        ch = fold.get(ch, ch)
        if not ch:
            continue
        if ch.isspace():
            j = i + 1
            while j < len(s) and s[j].isspace():
                j += 1
            if prev_space or (j < len(s) and s[j] in ",.;:)"):      # OCR's "Angra ," = "Angra,"
                continue
            ch, prev_space = " ", True
        else:
            prev_space = False
        n = unicodedata.normalize("NFC", ch)
        lo = n.lower()
        n = lo if len(lo) == len(n) else n
        for x in n:
            out.append(x)
            idx.append(i)
    return "".join(out), idx


def find(text, needle):
    """Raw spans (start, end) of needle in text: exact matches, else normalised matches mapped back."""
    if not text or not needle:
        return []
    hits = [(m.start(), m.start() + len(needle)) for m in re.finditer(re.escape(needle), text)]
    if hits:
        return hits
    nt, idx = _normalised(text)
    nn, _ = _normalised(needle.strip())
    if not nn:
        return []
    return [(idx[m.start()], idx[m.start() + len(nn) - 1] + 1) for m in re.finditer(re.escape(nn), nt)]


def near(text, needle, k=3):
    """The k passages of text most like needle (for a failed quote)."""
    nt, idx = _normalised(text or "")
    nn, _ = _normalised(needle)
    if not nt or not nn:
        return []
    L, step = len(nn), max(1, len(nn) // 4)
    sm = difflib.SequenceMatcher(autojunk=False)
    sm.set_seq2(nn)
    cands = []
    for i in range(0, max(1, len(nt) - L + 1), step):
        sm.set_seq1(nt[i:i + L])
        if sm.real_quick_ratio() < 0.5 or sm.quick_ratio() < 0.5:
            continue
        cands.append((sm.ratio(), i))
    cands.sort(reverse=True)
    out, used = [], []
    for r, i in cands:
        if r < 0.5 or any(abs(i - j) < L for j in used):
            continue
        used.append(i)
        a, b = idx[i], idx[min(i + L, len(idx)) - 1] + 1
        while a > 0 and not text[a - 1].isspace():           # widen to whole words
            a -= 1
        while b < len(text) and not text[b].isspace():
            b += 1
        out.append((round(r, 2), text[a:b]))
        if len(out) == k:
            break
    return out


def context_rows(c, row, n=3):
    if row.get("seq") is None or not row.get("work_id"):
        return []
    seq = int(row["seq"])
    return [dict(r) for r in c.execute(
        "SELECT record_id, seq, locator, coalesce(transliteration, transcription, original_script, body, gloss) AS t "
        "FROM records WHERE work_id = ? AND unit_type = ? AND CAST(seq AS INTEGER) BETWEEN ? AND ? "
        "ORDER BY CAST(seq AS INTEGER)", (row["work_id"], row["unit_type"], seq - n, seq + n))]


# ---------------------------------------------------------------- building evidence

def evidence(c, rid, needle, field=None, scan=None):
    cur, row = record(c, rid)
    if not row:
        raise SystemExit(f"no record {rid!r} (nor an alias of one)")
    fields = [field] if field else [f for f in FIELDS if row.get(f)]
    for f in fields:
        spans = find(row.get(f) or "", needle)
        if spans:
            a, b = spans[0]
            ev = {"record_id": cur, "field": f, "start": a, "end": b, "quote": row[f][a:b],
                  "tier": tier_of(row)[0], "reading_type": reading_of(row),
                  "date": evidence_date(row), "role": "supports"}
            lay = _layers(row)
            if lay:
                ev["layers"] = {"manifest": lay.manifest_id, "zone": lay.role, "composed": lay.composed,
                                "copied": lay.copied, "published": lay.published}
                if lay.flags:
                    ev["date_flags"] = lay.flags
            if len(spans) > 1:
                ev["note"] = f"{len(spans)} occurrences in this field; the first is used"
            if scan is not None:
                pdf, idx = page_source(row)
                ev["reading_type"] = "scan"
                ev["reading"] = scan
                ev["scan"] = {"pdf": pdf, "page": idx + 1 if idx is not None else None, "crop": None}
                ev["read_on"] = dt.date.today().isoformat()
            return ev, row
    msg = [f"{needle!r} is not in {cur} ({', '.join(fields)}). Closest passages:"]
    for f in fields:
        for r, t in near(row.get(f) or "", needle):
            msg.append(f"  {f} ({r}): {t!r}")
    raise SystemExit("\n".join(msg))


def file_evidence(path, jpath, needle):
    text = file_text(path, jpath)
    spans = find(text, needle)
    if not spans:
        msg = [f"{needle!r} is not in {path} {jpath}. Closest passages:"]
        msg += [f"  ({r}): {t!r}" for r, t in near(text, needle)]
        raise SystemExit("\n".join(msg))
    a, b = spans[0]
    return {"file": path, "path": jpath, "start": a, "end": b, "quote": text[a:b],
            "tier": file_tier(path, jpath), "reading_type": "text", "role": "supports"}


def file_tier(path, jpath):
    """A file's own statement is its registry tier; a quotation it carries (path under quote_paths) is secondary."""
    reg = _file_reg(path) or {}
    if any(re.search(p, jpath) for p in reg.get("quote_paths", [])):
        return "secondary_quote"
    return reg.get("tier", "scholarship")


def _is_pdf(rel):
    """raw paths are cut to 150 characters on fetch, which can drop the .pdf: look at the file's first bytes."""
    if not rel:
        return False
    if rel.endswith(".pdf"):
        return True
    try:
        with open(ROOT / rel, "rb") as f:
            return f.read(5) == b"%PDF-"
    except OSError:
        return False


def page_source(row):
    """(pdf path relative to ROOT, 0-based page index) for a record that comes from a PDF page, or (None, None)."""
    ex = _extra(row)
    said = "pdf page index" in (row.get("raw_locator") or "")       # then the file is a PDF, also where only the texts are kept
    pdf = ex.get("pdf") or (row["raw_path"] if said or _is_pdf(row.get("raw_path")) else None)
    derived = ex.get("derived")
    pdf = pdf or (derived.get("pdf") if isinstance(derived, dict) else None)
    if not pdf:
        return None, None
    m = re.search(r"(?:pdf )?page index (\d+)", row.get("raw_locator") or "")
    if m:
        return pdf, int(m.group(1))
    if ex.get("pdf_page"):
        return pdf, int(ex["pdf_page"]) - 1
    return pdf, None


def page_image(row, clip=None, dpi=150, save=None):
    """Render the record's page (or a part of it) to PNG; returns the path. Used to read a scan and to keep a crop."""
    import pymupdf
    pdf, idx = page_source(row)
    if pdf is None or idx is None:
        raise SystemExit(f"{row['record_id']}: no PDF page known (raw_path {row.get('raw_path')}, raw_locator "
                         f"{row.get('raw_locator')})")
    page = pymupdf.open(ROOT / pdf)[idx]
    r = page.rect
    box = None
    if clip:
        x0, y0, x1, y1 = (float(v) for v in clip.split(","))
        box = pymupdf.Rect(r.x0 + x0 * r.width, r.y0 + y0 * r.height, r.x0 + x1 * r.width, r.y0 + y1 * r.height)
    if save:
        out = ROOT / "corpus" / "derived" / "crops" / f"{save}.png"
    else:
        safe = re.sub(r"[^\w.-]+", "_", row["record_id"])[:120]
        out = ROOT / "corpus" / "derived" / "crops" / "_view" / f"{safe}{'_' + clip.replace(',', '_') if clip else ''}.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    page.get_pixmap(dpi=dpi, clip=box).save(out)
    return str(out.relative_to(ROOT))


# ---------------------------------------------------------------- checking a ledger

class Report:
    def __init__(self, name):
        self.name, self.items = name, []

    def err(self, where, msg):
        self.items.append(("error", where, msg))

    def warn(self, where, msg):
        self.items.append(("warning", where, msg))

    @property
    def errors(self):
        return [i for i in self.items if i[0] == "error"]


def _enum(rep, where, obj, key, allowed, required=True):
    v = obj.get(key)
    if v is None:
        if required:
            rep.err(where, f"missing {key}")
    elif v not in allowed:
        rep.err(where, f"{key}={v!r}; allowed: {', '.join(allowed)}")
    return v


def check_evidence(c, rep, where, ev):
    """Verifies the span and recomputes tier and reading type. Returns the evidence's record row (or None)."""
    _enum(rep, where, ev, "role", ROLES)
    if "file" in ev:
        try:
            text = file_text(ev["file"], ev.get("path", ""))
        except (OSError, KeyError, IndexError, ValueError) as e:
            rep.err(where, f"cannot read {ev['file']} {ev.get('path')}: {e}")
            return None
        _span(rep, where, text, ev)
        if not _file_reg(ev["file"]):
            rep.warn(where, f"{ev['file']}: no entry in references.json files")
        t = file_tier(ev["file"], ev.get("path", ""))
        if ev.get("tier") != t and not ev.get("tier_override"):
            rep.err(where, f"tier is {t}, not {ev.get('tier')!r}")
        return None
    cur, row = record(c, ev.get("record_id", ""))
    if not row:
        rep.err(where, f"no record {ev.get('record_id')!r}")
        return None
    if cur != ev["record_id"]:
        rep.err(where, f"{ev['record_id']} is an old id; current id {cur}")
    if ev.get("todo") and not ev.get("quote"):
        rep.err(where, f"no quote yet: {ev['todo']}")
        return row
    f = ev.get("field")
    if f not in FIELDS:
        rep.err(where, f"field={f!r}")
        return row
    _span(rep, where, row.get(f) or "", ev)
    t, known = tier_of(row)
    if not known:
        rep.warn(where, f"{row['source_id']}: tier not in references.json (guessed {t})")
    if ev.get("tier") != t:
        if ev.get("tier_override"):
            rep.warn(where, f"tier {ev.get('tier')} overrides {t}: {ev['tier_override']}")
        else:
            rep.err(where, f"tier is {t}, not {ev.get('tier')!r} (set tier_override with a reason to change it)")
    rt = reading_of(row)
    got = ev.get("reading_type")
    if got == "scan":
        if rt != "ocr":
            rep.warn(where, "scan reading of a record that is digital text")
        if not ev.get("reading"):
            rep.err(where, "scan reading without 'reading'")
        sc = ev.get("scan") or {}
        if not sc.get("pdf") or not sc.get("page"):
            rep.err(where, "scan reading without scan.pdf and scan.page")
        elif not (ROOT / sc["pdf"]).exists():
            rep.err(where, f"scan.pdf {sc['pdf']} not on disk")
        if not sc.get("crop"):
            rep.warn(where, "scan reading has no crop yet (shown as page link only)")
        elif not (ROOT / sc["crop"]).exists():
            rep.err(where, f"crop {sc['crop']} not on disk")
    elif got != rt:
        rep.err(where, f"reading_type is {rt}, not {got!r}")
    d = ev.get("date")
    want = evidence_date(row)
    if d is not None:
        cmp_keys = [
            k for k in want
            if not (k == "layer" and d.get("layer") is None and want.get("layer") == "published" and d.get("basis") == "publication")
        ]
        if {k: d.get(k) for k in cmp_keys} != {k: want[k] for k in cmp_keys}:
            rep.err(where, f"date {d} differs from the record's {want}")
    return row


def _span(rep, where, text, ev):
    a, b, q = ev.get("start"), ev.get("end"), ev.get("quote")
    if not isinstance(a, int) or not isinstance(b, int) or not q:
        rep.err(where, "evidence needs start, end and quote (use `ledger quote`)"
                + (f"; {ev['todo']}" if ev.get("todo") else ""))
        return
    if unicodedata.normalize("NFC", text[a:b]) == unicodedata.normalize("NFC", q):
        return
    spans = find(text, q)
    if spans:
        rep.err(where, f"quote moved: now at {spans[0][0]}-{spans[0][1]} (record re-ingested?); fix start/end")
    else:
        rep.err(where, f"quote {q[:60]!r} is not in the record (stored text at {a}-{b}: {text[a:b][:60]!r})")


def _date(cl):
    d = cl.get("date") or {}
    return d.get("from")


def check(c, led, rerun=False):
    rep = Report(led.get("word", "?"))
    if led.get("schema") != SCHEMA:
        rep.err("ledger", f"schema must be {SCHEMA!r}")
    claims = {}
    for i, cl in enumerate(led.get("claims", [])):
        cid = cl.get("id") or f"#{i}"
        if cid in claims:
            rep.err(cid, "duplicate claim id")
        claims[cid] = cl
    tiers_of = {}
    for cid, cl in claims.items():
        _enum(rep, cid, cl, "kind", KINDS)
        st = _enum(rep, cid, cl, "status", STATUSES)
        if not cl.get("text"):
            rep.err(cid, "missing text (one technical sentence)")
        evs = cl.get("evidence") or []
        tiers, fields, rows = set(), set(), []
        for j, ev in enumerate(evs):
            row = check_evidence(c, rep, f"{cid}.evidence[{j}]", ev)
            if ev.get("role") == "supports":
                tiers.add(ev.get("tier"))
                fields.add(ev.get("field") or ("file" if "file" in ev else None))
                if row:
                    rows.append(row)
        tiers_of[cid] = tiers
        for dep in cl.get("depends_on") or []:
            if dep not in claims:
                rep.err(cid, f"depends_on {dep}: no such claim")
        if st == "attested" and "primary" not in tiers:
            rep.err(cid, "attested needs a supporting primary record")
        if st == "recorded":
            if "lexicon" not in tiers:
                rep.err(cid, "recorded needs a supporting lexicon entry")
            if "primary" in tiers:
                rep.warn(cid, "has primary evidence: status could be attested")
        if st == "cited":
            if "secondary_quote" not in tiers:
                rep.err(cid, "cited needs a supporting secondary_quote")
            if tiers & {"primary"}:
                rep.err(cid, "cited claim has primary evidence: use attested")
        if st == "stated" and not (tiers & {"scholarship", "lexicon"} or "etymology" in fields or "file" in fields):
            rep.err(cid, "stated needs an authority's statement (scholarship or lexicon tier, an etymology field or a file)")
        if st == "inferred" and not cl.get("depends_on"):
            rep.err(cid, "inferred needs depends_on")
        if st == "unattested":
            q = cl.get("query") or {}
            if not q.get("terms") or q.get("hits") is None or not q.get("run_on"):
                rep.err(cid, "unattested needs query {terms, source?, hits, run_on}")
            elif rerun:
                from kamcorpus.phase2 import search
                n = sum(r[2] for r in search.counts(q["terms"]) if not q.get("source") or r[0] == q["source"])
                if n != q["hits"]:
                    rep.warn(cid, f"query now gives {n} hits, ledger says {q['hits']}: re-read the gap")
        managed = []
        if cl.get("date") is not None and st in ("attested", "recorded", "cited"):
            from kamcorpus import manifest
            for r in rows:                         # records under a source manifest: check the date layer
                res = manifest.check_claim_date(r.get("record_id"), cl["date"], r.get("work_id"), r.get("source_id"))
                if res is not None:
                    managed.append(r)
                    for level, code, msg in res:
                        (rep.err if level == "error" else rep.warn)(cid, f"{code}: {msg}")
        if cl.get("date") is not None and st in ("attested", "recorded", "cited") and not managed:
            want = [{"from": r.get("date_from"), "to": r.get("date_to"), "basis": r.get("date_basis")} for r in rows]
            if not rows and "file" in fields:
                rep.warn(cid, "date taken from a quotation in a file: no corpus record to check it against")
            elif cl["date"] not in want:
                rep.err(cid, f"date {cl['date']} is not the date of any supporting record ({want})")
        if st in ("attested", "recorded", "cited") and cl.get("kind") in ("attestation", "form", "sense", "donor") \
                and cl.get("date") is None and any(r.get("date_from") for r in rows):
            rep.err(cid, "dated evidence but no claim date")
        for ev in evs:
            if ev.get("reading_type") == "ocr" and ev.get("role") == "supports" and cl.get("kind") in ("attestation", "form", "donor"):
                rep.warn(cid, f"rests on uncorrected OCR ({ev.get('record_id')}): check the scan (--scan)")
    for x in led.get("conflicts") or []:
        r = x.get("resolution") or {}
        if not r.get("decision") or not r.get("why"):
            rep.err(x.get("id", "conflict"), f"open conflict ({x.get('type')}): {x.get('summary', '')[:120]}")
    for t in led.get("todo") or []:
        rep.err("todo", (t.get("item") if isinstance(t, dict) else str(t))[:160])
    _check_verdict(rep, led.get("verdict") or {}, claims)
    _check_hyp(rep, led, claims)
    _check_auth(c, rep, led.get("authorities") or [])
    return rep


def _check_verdict(rep, v, claims):
    if not v:
        rep.err("verdict", "missing verdict")
        return
    for k in ("origin", "summary"):
        if not v.get(k):
            rep.err("verdict", f"missing {k}")
    _enum(rep, "verdict", v, "assessment", VERDICT)
    _enum(rep, "verdict", v, "confidence", CONFIDENCE)
    for k in ("claims", "unknowns"):
        for cid in v.get(k) or []:
            if cid not in claims:
                rep.err("verdict", f"{k}: no claim {cid}")
    for key, st in (("earliest_primary", "attested"), ("earliest_lexicon", "recorded"), ("earliest_cited", "cited")):
        cid = v.get(key)
        same = [c for c in claims.values() if c.get("status") == st and _date(c) is not None
                and c.get("kind") in ("attestation", "form", "sense")]
        if not cid:
            if same:
                rep.err("verdict", f"{key} missing although {len(same)} {st} claims are dated")
            continue
        cl = claims.get(cid)
        if not cl:
            rep.err("verdict", f"{key}: no claim {cid}")
            continue
        if cl.get("status") != st:
            rep.err("verdict", f"{key} {cid} has status {cl.get('status')}, needs {st}")
        if _date(cl) is None:
            rep.err("verdict", f"{key} {cid} has no date")
            continue
        earlier = [c["id"] for c in same if _date(c) < _date(cl)]
        if earlier:
            rep.err("verdict", f"{key} {cid} ({_date(cl)}) is not the earliest: {', '.join(earlier)}")
    if not v.get("unknowns"):
        rep.warn("verdict", "no unknowns listed (every page says what is not known)")


def _check_hyp(rep, led, claims):
    hyps = led.get("hypotheses") or []
    if len(hyps) < 2:
        rep.warn("hypotheses", "fewer than two hypotheses")
    pref = 0
    for h in hyps:
        where = h.get("id", "hypothesis")
        a = _enum(rep, where, h, "assessment", HYP)
        if not h.get("origin"):
            rep.err(where, "missing origin")
        for k in ("for", "against"):
            for cid in h.get(k) or []:
                if cid not in claims:
                    rep.err(where, f"{k}: no claim {cid}")
        if a == "preferred":
            pref += 1
            if not h.get("for"):
                rep.err(where, "preferred hypothesis with no claims for it")
        if a == "rejected" and not (h.get("against") and h.get("falsifier")):
            rep.err(where, "a rejected hypothesis needs claims against it and a falsifier (what refutes it)")
    if pref > 1:
        rep.err("hypotheses", f"{pref} preferred hypotheses")
    if pref == 0 and (led.get("verdict") or {}).get("assessment") in ("confirmed", "consensus"):
        rep.err("hypotheses", "verdict is settled but no hypothesis is preferred")


def _check_auth(c, rep, auths):
    ids = {a.get("id") for a in auths}
    for a in auths:
        where = a.get("id", "authority")
        ind = _enum(rep, where, a, "independent", INDEPENDENT)
        if not a.get("says"):
            rep.err(where, "missing says (evidence of what it states)")
        for j, ev in enumerate((a.get("says") or []) + (a.get("cites") or [])):
            check_evidence(c, rep, f"{where}.evidence[{j}]", ev)
        draws = a.get("draws_on") or []
        for d in draws:
            if d not in ids and not str(d).startswith("ext:"):
                rep.err(where, f"draws_on {d!r}: not an authority id (prefix outside works with 'ext:')")
        if draws and ind != "no":
            rep.err(where, f"draws on {', '.join(draws)}, so independent must be 'no'")
        if not draws and not a.get("cites") and ind != "unknown":
            rep.err(where, "states no source, so independent must be 'unknown'")


# ---------------------------------------------------------------- CLI

def skeleton(word):
    return {"schema": SCHEMA, "word": word, "updated": dt.date.today().isoformat(), "runs": [],
            "verdict": {"origin": "", "summary": "", "assessment": "open", "confidence": "low", "claims": [],
                        "earliest_primary": None, "earliest_lexicon": None, "earliest_cited": None, "unknowns": []},
            "claims": [], "hypotheses": [], "authorities": []}


def _print_report(rep, as_json=False):
    if as_json:
        return {"word": rep.name, "items": [dict(zip(("level", "where", "message"), i)) for i in rep.items]}
    print(f"{rep.name}: {len(rep.errors)} errors, {len(rep.items) - len(rep.errors)} warnings")
    for lvl, where, msg in rep.items:
        print(f"  {lvl:7} {where}: {msg}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    q = sub.add_parser("quote")
    q.add_argument("args", nargs="+", help="RECORD_ID TEXT, or TEXT with --file/--path")
    q.add_argument("--field")
    q.add_argument("--scan")
    q.add_argument("--file")
    q.add_argument("--path", default="")
    q.add_argument("--context", type=int, default=0)
    cx = sub.add_parser("context")
    cx.add_argument("record_id")
    cx.add_argument("--n", type=int, default=15)
    rf = sub.add_parser("ref")
    rf.add_argument("record_id")
    pg = sub.add_parser("page")
    pg.add_argument("record_id")
    pg.add_argument("--clip", help="x0,y0,x1,y1 as fractions of the page (0-1), e.g. 0.5,0.6,1,0.75")
    pg.add_argument("--dpi", type=int, default=150)
    pg.add_argument("--save", help="WORD/NAME: keep the image as evidence in corpus/derived/crops/WORD/NAME.png")
    nw = sub.add_parser("new")
    nw.add_argument("word")
    ck = sub.add_parser("check")
    ck.add_argument("files", nargs="*")
    ck.add_argument("--rerun-gaps", action="store_true")
    ck.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    c = _con()
    if a.cmd == "quote":
        if a.file:
            ev = file_evidence(a.file, a.path, " ".join(a.args))
            print(file_reference(a.file, a.path)[0], file=sys.stderr)
        else:
            if len(a.args) != 2:
                ap.error("quote RECORD_ID TEXT")
            ev, row = evidence(c, a.args[0], a.args[1], a.field, a.scan)
            print(reference(c, row)[0], file=sys.stderr)
            for r in context_rows(c, row, a.context) if a.context else []:
                print(f"  {'>' if r['record_id'] == row['record_id'] else ' '} {r['locator']}: {(r['t'] or '')[:200]}",
                      file=sys.stderr)
        print(json.dumps(ev, ensure_ascii=False, indent=1))
    elif a.cmd == "context":
        cur, row = record(c, a.record_id)
        if not row:
            sys.exit(f"no record {a.record_id!r}")
        for r in context_rows(c, row, a.n):
            print(f"{'>' if r['record_id'] == cur else ' '} {r['locator']}: {r['t']}")
    elif a.cmd == "ref":
        cur, row = record(c, a.record_id)
        if not row:
            sys.exit(f"no record {a.record_id!r}")
        ref, known = reference(c, row)
        t, tk = tier_of(row)
        print(f"{ref}\n  tier: {t}{'' if tk else ' (guessed)'}; reading: {reading_of(row)}; "
              f"date: {row.get('date_from')}–{row.get('date_to')} ({row.get('date_basis')})"
              + ("" if known else "\n  (no short reference in references.json: title from works)"))
    elif a.cmd == "page":
        cur, row = record(c, a.record_id)
        if not row:
            sys.exit(f"no record {a.record_id!r}")
        print(page_image(row, a.clip, a.dpi, a.save))
    elif a.cmd == "new":
        p = LEDGER_DIR / f"{a.word}.json"
        if p.exists():
            sys.exit(f"{p} exists")
        LEDGER_DIR.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(skeleton(a.word), ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        print(p)
    elif a.cmd == "check":
        files = [Path(f) for f in a.files] or [
            f for f in sorted(LEDGER_DIR.glob("*.json"))      # skip findings.json and other non-ledger files
            if f'"schema": "{SCHEMA}"' in f.read_text(encoding="utf-8")[:400]]
        bad, out = 0, []
        for f in files:
            rep = check(c, json.loads(Path(f).read_text(encoding="utf-8")), a.rerun_gaps)
            bad += bool(rep.errors)
            r = _print_report(rep, a.json)
            if a.json:
                out.append(r)
        if a.json:
            print(json.dumps(out, ensure_ascii=False, indent=1))
        return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
