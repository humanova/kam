"""Source manifests (kam-source/1): what a source copy is, which dates it carries, and which pages are which.

One YAML file per source copy: base manifests in corpus/manifests/, a contributor's in $KAM_WORKSPACE/sources/.
They replace knowledge that used to live in code (period buckets, date-basis rules, gloss-layer roles) for the
sources they cover. Sources without a manifest keep the old code paths.

Why: every date error in the findings round was a date taken from the wrong layer. A record could carry one date, so
"the work was composed in 1310", "this copy was made c. 1900" and "this edition appeared in 2005" could not be told
apart. A manifest names the chain work -> witness (the manuscript, print or document) -> edition -> our copy, and
gives each layer its own date with what it rests on.

  schema: kam-source/1
  id: dagm1997_tt387_v2                 # unique; also the work_id of workspace records
  applies_to: {corpus: workspace}       # or {corpus: base, work_ids: [...]} / {corpus: base, source_id: ...}
                                        # / {corpus: none}: describes an edition or witness we don't hold
  bucket: Ottoman                       # timeline period (kamcorpus.phase2.timeline.BUCKETS)
  language: Ottoman Turkish
  script: Latin                         # of the stored text (a transcription of an Arabic-script register is Latin)
  work:    {id, title, author?, composed: DATE}
  witness: {id, holder, shelfmark, kind, recension?, catalogue_url?, copied: DATE}
  edition: {id, kind, title, editors?, year, of_witness: [witness ids]}
  copy:    {file?, url?, landing_url?, sha256?, pages?, retrieved?, text: {kind}, rights: {licence, redistribute,
            max_quote_chars}}
  zones:   [{pages: "41-60", role: transcription, witness?: {...}, work?: {...}}, {match: REGEX, role: ...}]
  default_role: transcription           # for records outside every zone; workspace default: unclassified
  catalogue: {WORK_ID: {title?, period?, date_text?, date_from?, date_to?, date_basis?, pdf_page_offset?}}
                                        # corrects a wrong catalogue entry where it is shown: the base corpus itself is
                                        # never edited. pdf_page_offset: PDF page = stored page number + offset

  DATE = {from: int, to: int, as_written: str, basis: BASIS, stated_in?: {record_id|page|url, quote}, day?, place?}
  BASIS: colophon | text_internal | catalogue | editor_stated | editor_estimate | hand | attribution | convention
         | unknown

The derived rule (from the 2026-12-02 review): a form in a text zone is attested within [composed.from, copied.to];
its safe date is the copy's. A claim dated by the composition while the copy is more than LATER_COPY years later (or
undated) is "composition-dated, later copy" and must say so.

  uv run python -m kamcorpus.manifest check [FILE …]        # validate manifests (all, by default)
  uv run python -m kamcorpus.manifest show RECORD_ID         # the layers a record gets
  uv run python -m kamcorpus.manifest claim RECORD_ID FROM TO [--layer composed|copied|published] [--basis B]
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import yaml

from kamcorpus import config

SCHEMA = "kam-source/1"
BASES = ("colophon", "text_internal", "catalogue", "editor_stated", "editor_estimate", "hand", "attribution",
         "convention", "unknown")
WEAK_BASES = {"editor_estimate", "hand", "attribution", "unknown"}
WITNESS_KINDS = ("manuscript", "document", "register", "print", "lithograph", "inscription", "typescript")
RECENSIONS = ("original", "modernised", "abridged", "unknown")
EDITION_KINDS = ("facsimile", "transcription", "critical", "modernised", "translation", "study", "dictionary",
                 "newspaper")
ZONE_ROLES = ("transcription", "text", "editor_prose", "translation", "apparatus", "index", "glossary",
              "front_matter", "unclassified")
TEXT_ROLES = {"transcription", "text"}
TEXT_KINDS = ("born_digital", "publisher_ocr", "third_party_ocr", "own_ocr", "typed", "none")
OCR_STATUSES = ("ok", "degraded", "missing_script", "broken", "none")
LOW_OCR_STATUSES = {"degraded", "missing_script", "broken", "none"}
REOCR_WORK_PREFIXES = ("reocr_ia:", "open_chronicles:", "open_press:")
BUCKETS = ("Old Turkic runic", "Old Uyghur", "Karakhanid", "Khwarezm/Kipchak", "Old Anatolian", "Ottoman",
           "Republican Turkish", "dictionaries", "donor-language sources")
LATER_COPY = 25            # years between composition and copy beyond which a composition date needs a caveat
PRECISE = 10               # an estimate given to within fewer years than this looks like a stated date
ROLE_TIER = {"transcription": "primary", "text": "primary", "editor_prose": "scholarship",
             "translation": "scholarship", "apparatus": "scholarship", "front_matter": "scholarship",
             "index": "lexicon", "glossary": "lexicon", "unclassified": "scholarship"}


# ---------------------------------------------------------------- loading

@dataclass
class Manifest:
    data: dict
    path: Path

    @property
    def id(self):
        return self.data.get("id")

    @property
    def corpus(self):
        return (self.data.get("applies_to") or {}).get("corpus", "base")


@lru_cache(maxsize=1)
def registry():
    """{"by_work": {work_id: Manifest}, "by_source": {source_id: Manifest}, "all": [Manifest], "errors": [...]}"""
    out = {"by_work": {}, "by_source": {}, "all": [], "errors": []}
    for d in config.manifest_dirs():
        for p in sorted(d.glob("*.yaml")):
            try:
                data = yaml.safe_load(p.read_text(encoding="utf-8"))
            except yaml.YAMLError as e:
                out["errors"].append(f"{p.name}: YAML error {e}")
                continue
            if not isinstance(data, dict) or data.get("schema") != SCHEMA:
                continue
            m = Manifest(data, p)
            out["all"].append(m)
            ap = data.get("applies_to") or {}
            wids = ap.get("work_ids") or ([m.id] if ap.get("corpus") == "workspace" else [])
            for w in wids:
                out["by_work"][w] = m
            if ap.get("source_id") and not ap.get("work_ids"):
                out["by_source"][ap["source_id"]] = m
    return out


def manifest_for(work_id, source_id=None):
    r = registry()
    return r["by_work"].get(work_id or "") or r["by_source"].get(source_id or "")


# ---------------------------------------------------------------- corrections of a wrong catalogue entry

CATALOGUE_FIELDS = ("title", "period", "date_text", "date_from", "date_to", "date_basis")


def _catalogue(work_id):
    m = registry()["by_work"].get(work_id or "")
    return ((m.data.get("catalogue") or {}).get(work_id) or {}) if m else {}


def corrected(row):
    """A works or records row with its manifest's `catalogue` corrections; the row itself when there are none."""
    if not row:
        return row
    fix = {k: v for k, v in _catalogue(row.get("work_id")).items() if k in CATALOGUE_FIELDS}
    if not fix:
        return row
    out = dict(row, **{k: v for k, v in fix.items() if k in row})
    if "title" in fix and row.get("edition"):          # a record repeats its work's title as its edition
        out["edition"] = fix["title"]
    return out


def pdf_page_offset(work_id):
    """What to add to the page number stored with a record of this work to get the page of its PDF (nearly always 0)."""
    return int(_catalogue(work_id).get("pdf_page_offset") or 0)


# ---------------------------------------------------------------- layers of one record

def _page_of(record_id):
    m = re.search(r":p(\d{1,5})(?::|$)", record_id or "")
    return int(m.group(1)) if m else None


def _in_pages(spec, page):
    if page is None:
        return False
    for part in str(spec).split(","):
        part = part.strip()
        if "-" in part:
            a, b = part.split("-", 1)
            if int(a) <= page <= int(b):
                return True
        elif part and int(part) == page:
            return True
    return False


def zone_for(m, record_id):
    """The zone dict a record falls in, or None."""
    page = _page_of(record_id)
    for z in m.data.get("zones") or []:
        if "match" in z and re.search(z["match"], record_id or ""):
            return z
        if "pages" in z and _in_pages(z["pages"], page):
            return z
    return None


@dataclass
class Layers:
    manifest_id: str
    role: str
    bucket: str | None
    language: str | None
    composed: dict | None
    copied: dict | None
    published: int | None
    edition_kind: str | None
    witness: dict = field(default_factory=dict)
    text_kind: str | None = None
    ocr_status: str | None = None
    missing_scripts: list = field(default_factory=list)
    ocr_note: str | None = None
    flags: list = field(default_factory=list)

    @property
    def zone_is_text(self):
        return self.role in TEXT_ROLES

    @property
    def tier(self):
        if self.edition_kind == "dictionary" and self.role in TEXT_ROLES:
            return "lexicon"
        return ROLE_TIER.get(self.role, "scholarship")

    def safe(self):
        """(from, to, basis, layer): the date a finding is compared on — the copy's, else the edition's."""
        c = self.copied
        if (self.edition_kind == "dictionary" and (self.witness or {}).get("kind") == "print"
                and self.published is not None and c and c.get("from") == self.published):
            return self.published, self.published, "publication", "published"
        if c and c.get("to") is not None and self.edition_kind not in ("modernised", "translation"):
            return c.get("from", c["to"]), c["to"], c.get("basis"), "copied"
        if self.published is not None:
            return self.published, self.published, "publication", "published"
        return None, None, None, None

    def interval(self):
        """(from, to, basis): the attestation interval [composed.from, safe.to]; basis is that of its lower bound."""
        f, t, basis, layer = self.safe()
        c = self.composed or {}
        if c.get("from") is not None:
            return c["from"], t, to_date_basis(c.get("basis"), c.get("from"), c.get("to"))
        return f, t, to_date_basis(basis, f, t)

    def timeline_fields(self):
        """Fields that replace a timeline hit's single date. The timeline ranks on the attestation interval (from the
        composition to the copy), so a 1317 text with an undated copy still ranks at 1317; the safe date, the layers
        and the flags travel with the hit, and a finding is compared on the safe date (check_claim_date)."""
        f, t, basis, layer = self.safe()
        lo, hi, lo_basis = self.interval()
        return {"date_from": lo, "date_to": hi, "date_basis": lo_basis,
                "composed_to": (self.composed or {}).get("to"),
                "safe_date": {"from": f, "to": t, "layer": layer},
                "date_text": self.describe(), "layers": self.compact(), "date_flags": self.flags,
                "manifest": self.manifest_id, "zone_role": self.role}

    def compact(self):
        parts = []
        for name, d in (("composed", self.composed), ("copied", self.copied)):
            if d:
                parts.append(f"{name} {_span(d)} ({d.get('basis')})")
        if self.published:
            parts.append(f"published {self.published} ({self.edition_kind})")
        return "; ".join(parts)

    def describe(self):
        w = self.witness or {}
        who = " ".join(x for x in (w.get("holder"), w.get("shelfmark")) if x)
        f, t, basis, layer = self.safe()
        s = f"safe date {_span({'from': f, 'to': t})} ({layer}, {basis})"
        return f"{s}; {self.compact()}" + (f"; witness {who}" if who else "")

    def as_dict(self):
        f, t, basis, layer = self.safe()
        out = {"manifest": self.manifest_id, "role": self.role, "tier": self.tier, "bucket": self.bucket,
               "composed": self.composed, "copied": self.copied, "published": self.published,
               "edition_kind": self.edition_kind, "witness": self.witness.get("id"),
               "safe": {"from": f, "to": t, "basis": basis, "layer": layer}, "text_kind": self.text_kind,
               "flags": self.flags}
        if self.ocr_status:
            out["ocr_status"] = self.ocr_status
        if self.missing_scripts:
            out["missing_scripts"] = list(self.missing_scripts)
        if self.ocr_note:
            out["ocr_note"] = self.ocr_note
        return out


def _span(d):
    a, b = d.get("from"), d.get("to")
    if a is None and b is None:
        return "?"
    return str(a) if a == b else f"{a if a is not None else '?'}–{b if b is not None else '?'}"


def to_date_basis(basis, f=None, t=None):
    """Map a manifest basis to kamcorpus.date_basis's scale (for ranking with the old sources)."""
    if basis in ("colophon", "text_internal", "convention"):
        return basis
    if basis == "publication":
        return "publication"
    if basis in ("catalogue", "editor_stated", "editor_estimate", "hand", "attribution"):
        width = (t - f) if (f is not None and t is not None) else 999
        return "editorial_year" if width <= 50 and basis in ("catalogue", "editor_stated") else "editorial_century"
    return None


def layers_for(record_id, work_id=None, source_id=None):
    """The Layers of a record, or None when no manifest covers it (or a base manifest's zones don't include it)."""
    if work_id is None and record_id:
        work_id = ":".join(record_id.split(":")[:2])
    m = manifest_for(work_id, source_id)
    if not m:
        return None
    d = m.data
    z = zone_for(m, record_id)
    if z is None:
        role = d.get("default_role") or ("unclassified" if m.corpus == "workspace" else None)
        if role is None:
            return None                       # a base manifest that only describes some zones
        z = {"role": role}
    work = {**(d.get("work") or {}), **(z.get("work") or {})}
    wit = {**(d.get("witness") or {}), **(z.get("witness") or {})}
    ed = d.get("edition") or {}
    text_meta = ((d.get("copy") or {}).get("text") or {})
    ocr_info = ocr_coverage_for_manifest(m, work_id=work_id)
    lay = Layers(manifest_id=m.id, role=z.get("role", "unclassified"), bucket=z.get("bucket") or d.get("bucket"),
                 language=z.get("language") or d.get("language"), composed=work.get("composed"),
                 copied=wit.get("copied"), published=ed.get("year"), edition_kind=ed.get("kind"), witness=wit,
                 text_kind=text_meta.get("kind"),
                 ocr_status=ocr_info["ocr_status"] if ocr_info else ("ok" if text_meta.get("ocr_status") == "ok" else None),
                 missing_scripts=list(ocr_info["missing_scripts"]) if ocr_info else [],
                 ocr_note=ocr_info["ocr_note"] if ocr_info else None)
    lay.flags = record_flags(lay)
    return lay


def is_reocr_work_id(work_id: str | None) -> bool:
    """True when work_id refers to an overlay re-OCR companion rather than a legacy base scan."""
    return bool(work_id and any(str(work_id).startswith(p) for p in REOCR_WORK_PREFIXES))


def ocr_coverage_for_manifest(m: Manifest, *, work_id: str | None = None) -> dict | None:
    """Return structured low-OCR coverage metadata for a manifest (or None if OCR is ok or work_id is a clean companion)."""
    d = m.data
    text_meta = (d.get("copy") or {}).get("text") or {}
    kind = text_meta.get("kind")
    ocr_status = text_meta.get("ocr_status")
    if not ocr_status and kind == "none":
        ocr_status = "none"
    if ocr_status not in LOW_OCR_STATUSES:
        return None

    ap = d.get("applies_to") or {}
    all_wids = list(ap.get("work_ids") or [])
    cov_wids = list(text_meta.get("coverage_work_ids") or [])
    explicit_reocr = [str(w) for w in (text_meta.get("reocr_work_ids") or []) if w]
    inferred_reocr = [w for w in all_wids if is_reocr_work_id(w) and w not in explicit_reocr]
    companion_wids = explicit_reocr + inferred_reocr

    base_wids = [w for w in all_wids if w not in companion_wids]
    for cw in cov_wids:
        if cw not in base_wids and cw not in companion_wids:
            base_wids.append(cw)

    # Do not flag a clean companion work itself as having the base scan's broken OCR
    if work_id and work_id in companion_wids and work_id not in base_wids:
        return None

    w_meta = d.get("work") or {}
    comp = w_meta.get("composed") or {}
    cop = (d.get("witness") or {}).get("copied") or {}
    ed = d.get("edition") or {}
    d_from = comp.get("from") or cop.get("from") or ed.get("year")
    d_to = cop.get("to") or comp.get("to") or ed.get("year") or d_from

    source_ids = sorted({w.split(":", 1)[0] for w in base_wids if ":" in w})
    if ap.get("source_id") and ap["source_id"] not in source_ids:
        source_ids.append(ap["source_id"])

    return {
        "manifest_id": m.id,
        "title": d.get("title") or w_meta.get("title") or m.id,
        "bucket": d.get("bucket"),
        "language": d.get("language"),
        "script": d.get("script"),
        "date_from": d_from,
        "date_to": d_to,
        "text_kind": kind,
        "ocr_status": ocr_status,
        "missing_scripts": [str(s) for s in (text_meta.get("missing_scripts") or []) if s],
        "ocr_note": text_meta.get("ocr_note") or d.get("notes") or "",
        "base_work_ids": base_wids,
        "source_ids": source_ids,
        "companion_work_ids": companion_wids,
    }


@lru_cache(maxsize=1)
def low_ocr_manifests() -> list[dict]:
    """Cached list of all manifests declaring low/broken/missing-script OCR coverage."""
    out: list[dict] = []
    for m in registry()["all"]:
        info = ocr_coverage_for_manifest(m)
        if info:
            out.append(info)
    return out


def ocr_coverage_for_work(work_id: str | None, source_id: str | None = None) -> dict | None:
    """Lookup low-OCR coverage metadata for a specific work_id (including reference-only coverage_work_ids)."""
    wid = (work_id or "").strip()
    if wid:
        m = manifest_for(wid, source_id)
        if m:
            return ocr_coverage_for_manifest(m, work_id=wid)
        for info in low_ocr_manifests():
            if wid in info["base_work_ids"]:
                return info
    elif source_id:
        m = manifest_for("", source_id)
        if m:
            return ocr_coverage_for_manifest(m)
    return None


def record_flags(lay):
    """Static warnings about a record's dates, shown wherever the record is (timeline, quote)."""
    out = []
    c, w = lay.composed, lay.copied
    if c and w and c.get("to") is not None and w.get("to") is not None and w["to"] - c["to"] > LATER_COPY:
        out.append(f"later_copy: composed {_span(c)}, this copy {_span(w)} ({w.get('basis')}); a form dated by the "
                   f"composition needs \"later_copy\" in its caveats")
    if c and (not w or w.get("to") is None):
        out.append("copy_undated: only the composition is dated; the copy's date is unknown")
    rec = (lay.witness or {}).get("recension")
    if rec in ("modernised", "abridged"):
        out.append(f"{rec}_recension: the witness is a {rec} recension; its forms may be the reviser's, so date them "
                   f"by the copy")
    if lay.edition_kind in ("modernised", "translation"):
        out.append(f"edition_{lay.edition_kind}: the edition is {lay.edition_kind}; forms date to the edition")
    for name, d in (("composed", c), ("copied", w)):
        if d and d.get("basis") in WEAK_BASES:
            out.append(f"weak_{name}: the {name} date {_span(d)} is {d['basis']}; show it as c. or a range")
    for wid, msg in witness_conflicts().get((lay.witness or {}).get("id"), []):
        out.append(f"witness_conflict: {msg}")
    return out


@lru_cache(maxsize=1)
def witness_conflicts():
    """{witness id: [(manifest id, message)]} where manifests describe the same witness's copy date differently."""
    seen, out = {}, {}
    for m in registry()["all"]:
        wit = m.data.get("witness") or {}
        wid = wit.get("id")
        if not wid or not wit.get("copied"):
            continue
        c = wit["copied"]
        key = (c.get("from"), c.get("to"))
        detail = (c.get("day"), c.get("place"))
        if wid in seen:
            m0, key0, det0 = seen[wid]
            if key != key0:
                out.setdefault(wid, []).append((m.id, f"{m0} dates the copy {key0}, {m.id} dates it {key}"))
            elif detail != det0 and all(x for x in det0 + detail if x is not None):
                out.setdefault(wid, []).append((m.id, f"same year, but {m0} gives {det0} and {m.id} gives {detail}"))
        else:
            seen[wid] = (m.id, key, detail)
    return out


# ---------------------------------------------------------------- checking a claim's date

def check_claim_date(record_id, claim, work_id=None, source_id=None):
    """Problems with a claim's date against the record's layers: [(level, code, message)]; level is error|warn.
    claim = {from, to, basis?, layer?: composed|copied|published, caveat?: "later_copy"}. Returns None if no manifest
    covers the record (the caller falls back to the single-date check)."""
    lay = layers_for(record_id, work_id, source_id)
    if lay is None:
        return None
    out = []
    f, t = claim.get("from"), claim.get("to")
    layer = claim.get("layer")
    layers = {"composed": lay.composed, "copied": lay.copied,
              "published": {"from": lay.published, "to": lay.published, "basis": "publication"}
              if lay.published else None}
    sf, st, sbasis, slayer = lay.safe()
    two = lay.composed and lay.copied and (lay.composed.get("from"), lay.composed.get("to")) != \
        (lay.copied.get("from"), lay.copied.get("to"))
    if not lay.zone_is_text:
        out.append(("error", "not_text", f"the record is in a {lay.role} zone, not the text: it cannot attest a form"))
    if layer is None:
        if two:
            out.append(("error", "layer_unnamed", f"the record has two dated layers ({lay.compact()}): the claim "
                                                   f"must say which it uses (layer: composed|copied|published)"))
        match = next((n for n, d in layers.items() if d and (d.get("from"), d.get("to")) == (f, t)), None)
        layer = match
    d = layers.get(layer) if layer else None
    if layer and not d:
        out.append(("error", "layer_missing", f"the manifest gives no {layer} date for this record"))
    elif d and (d.get("from"), d.get("to")) != (f, t):
        out.append(("error", "date_mismatch", f"claim says {_span({'from': f, 'to': t})}, the {layer} date is {_span(d)}"))
    if layer is None and (f, t) != (sf, st):
        out.append(("error", "date_mismatch", f"claim {_span({'from': f, 'to': t})} matches no layer ({lay.compact()})"))
    if layer == "composed":
        c, w = lay.composed or {}, lay.copied or {}
        late = w.get("to") is not None and c.get("to") is not None and w["to"] - c["to"] > LATER_COPY
        undated = not w or w.get("to") is None
        if (late or undated) and claim.get("caveat") != "later_copy":
            out.append(("error", "later_copy",
                        f"dated by the composition ({_span(c)}) but the copy is "
                        + ("undated" if undated else f"{_span(w)}") +
                        ": add \"later_copy\" to caveats[], or date it by the copy"))
        elif w.get("to") is not None and c.get("to") is not None and w["to"] != c["to"]:
            out.append(("warn", "copy_later", f"the copy is {_span(w)}: the safe date is {_span({'from': sf, 'to': st})}"))
    if d and d.get("basis") in WEAK_BASES and f is not None and t is not None and t - f < PRECISE:
        out.append(("warn", "estimate_precise", f"the {layer} date rests on {d['basis']}; {_span(d)} looks more exact "
                                                 f"than it is: show it as c. or a range"))
    rec = (lay.witness or {}).get("recension")
    if rec in ("modernised", "abridged") and layer in ("composed", None):
        out.append(("error", f"{rec}_recension", f"the witness is a {rec} recension (copy {_span(lay.copied or {})}): "
                                                  f"a form in it cannot be dated by the composition"))
    if lay.edition_kind in ("modernised", "translation"):
        out.append(("error", f"edition_{lay.edition_kind}", f"the edition is {lay.edition_kind}: its forms date to "
                                                             f"{lay.published}"))
    for wid, msg in witness_conflicts().get((lay.witness or {}).get("id"), []):
        out.append(("warn", "witness_conflict", msg))
    return out


# ---------------------------------------------------------------- validating manifests

AH_RE = re.compile(r"\b(\d{3,4})\s*(?:AH|H\.|/\s*(\d{4}))")


def _ah_to_ce(ah):
    return ah * 0.970229 + 621.5643          # the year in which AH year `ah` begins (approx.)


def _check_date(where, d, errs, warns):
    if d is None:
        return
    if not isinstance(d, dict):
        errs.append(f"{where}: must be a mapping {{from, to, as_written, basis}}")
        return
    if d.get("basis") not in BASES:
        errs.append(f"{where}.basis: {d.get('basis')!r} not in {BASES}")
    f, t = d.get("from"), d.get("to")
    if f is not None and t is not None and f > t:
        errs.append(f"{where}: from {f} > to {t}")
    if not d.get("as_written"):
        warns.append(f"{where}: no as_written (the date as the source writes it)")
    si = d.get("stated_in") or {}
    if not si and d.get("basis") not in ("unknown", "convention"):
        warns.append(f"{where}: no stated_in (where the date is stated: a record id, page or catalogue URL, with a quote)")
    if si.get("record_id") and si.get("quote"):
        ok = _quote_in_record(si["record_id"], si["quote"])
        if ok is False:
            errs.append(f"{where}.stated_in: quote not found in {si['record_id']}")
        elif ok is None:
            warns.append(f"{where}.stated_in: record {si['record_id']} not found")
    for m in AH_RE.finditer(str(d.get("as_written") or "")):
        ah, ce = int(m.group(1)), m.group(2)
        if ce and 500 < ah < 1500 and 560 < int(ce) - ah < 650:      # an AH/CE pair, not a CE range (1477/1478)
            lo = _ah_to_ce(ah)
            if not (int(lo) - 1 <= int(ce) <= int(lo) + 2):
                errs.append(f"{where}: {ah} AH begins in {lo:.0f} CE, not {ce}")


def _norm_ws(s):
    import unicodedata
    return re.sub(r"\s+", " ", unicodedata.normalize("NFC", s or "")).strip()


def _quote_in_record(record_id, quote):
    """True if the quote is in the record's text (whitespace-normalised), False if not, None if no such record."""
    try:
        from kamcorpus import db
        con = db.connect_ro()
        row = con.execute("SELECT coalesce(body,'') || ' ' || coalesce(transcription,'') || ' ' || "
                          "coalesce(transliteration,'') || ' ' || coalesce(translation,'') || ' ' || coalesce(etymology,'') "
                          "FROM records WHERE record_id = ?", (record_id,)).fetchone()
    except Exception:
        return None
    if not row:
        return None
    return _norm_ws(quote) in _norm_ws(row[0])


def allowlist():
    p = config.home() / "corpus" / "manifests" / "ALLOWLIST.yaml"
    if not p.exists():
        return []
    return (yaml.safe_load(p.read_text(encoding="utf-8")) or {}).get("hosts", [])


def validate(m: Manifest, check_files=True):
    """(errors, warnings) for one manifest. Mechanical checks only; what needs a person is listed in REVIEW."""
    d, errs, warns = m.data, [], []
    for k in ("id", "work", "edition"):
        if not d.get(k):
            errs.append(f"missing {k}")
    ap = d.get("applies_to") or {}
    if ap.get("corpus", "base") not in ("base", "workspace", "none"):
        errs.append("applies_to.corpus must be base, workspace or none (a reference description of an edition we don't hold)")
    if ap.get("corpus", "base") == "base" and not (ap.get("work_ids") or ap.get("source_id")):
        errs.append("a base manifest needs applies_to.work_ids or applies_to.source_id")
    if d.get("bucket") and d["bucket"] not in BUCKETS:
        errs.append(f"bucket {d['bucket']!r} not in {BUCKETS}")
    w, wit, ed = d.get("work") or {}, d.get("witness") or {}, d.get("edition") or {}
    _check_date("work.composed", w.get("composed"), errs, warns)
    _check_date("witness.copied", wit.get("copied"), errs, warns)
    if wit and wit.get("kind") not in WITNESS_KINDS:
        errs.append(f"witness.kind {wit.get('kind')!r} not in {WITNESS_KINDS}")
    if wit.get("recension") and wit["recension"] not in RECENSIONS:
        errs.append(f"witness.recension {wit['recension']!r} not in {RECENSIONS}")
    if ed and ed.get("kind") not in EDITION_KINDS:
        errs.append(f"edition.kind {ed.get('kind')!r} not in {EDITION_KINDS}")
    c, cp = (w.get("composed") or {}), (wit.get("copied") or {})
    if c.get("from") is not None and cp.get("to") is not None and c["from"] > cp["to"]:
        errs.append(f"composed from {c['from']} is after the copy ({cp['to']})")
    if cp.get("from") is not None and ed.get("year") and cp["from"] > ed["year"]:
        errs.append(f"the copy ({cp['from']}) is after the edition ({ed['year']})")
    for i, z in enumerate(d.get("zones") or []):
        if z.get("role") not in ZONE_ROLES:
            errs.append(f"zones[{i}].role {z.get('role')!r} not in {ZONE_ROLES}")
        if not ("pages" in z or "match" in z):
            errs.append(f"zones[{i}]: needs pages or match")
        if "match" in z:
            try:
                re.compile(z["match"])
            except re.error as e:
                errs.append(f"zones[{i}].match: {e}")
        _check_date(f"zones[{i}].work.composed", (z.get("work") or {}).get("composed"), errs, warns)
        _check_date(f"zones[{i}].witness.copied", (z.get("witness") or {}).get("copied"), errs, warns)
    for wid, fix in (d.get("catalogue") or {}).items():
        if wid not in (ap.get("work_ids") or []):
            errs.append(f"catalogue: {wid} is not in applies_to.work_ids")
        if unknown := set(fix) - set(CATALOGUE_FIELDS) - {"pdf_page_offset"}:
            errs.append(f"catalogue.{wid}: unknown field(s) {', '.join(sorted(unknown))}")
    if d.get("default_role") and d["default_role"] not in ZONE_ROLES:
        errs.append(f"default_role {d['default_role']!r} not in {ZONE_ROLES}")
    cpy = d.get("copy") or {}
    text_obj = cpy.get("text") or {}
    kind = text_obj.get("kind")
    if kind and kind not in TEXT_KINDS:
        errs.append(f"copy.text.kind {kind!r} not in {TEXT_KINDS}")
    ocr_st = text_obj.get("ocr_status")
    if ocr_st and ocr_st not in OCR_STATUSES:
        errs.append(f"copy.text.ocr_status {ocr_st!r} not in {OCR_STATUSES}")
    miss_sc = text_obj.get("missing_scripts")
    if miss_sc is not None and (not isinstance(miss_sc, list) or not all(isinstance(s, str) for s in miss_sc)):
        errs.append("copy.text.missing_scripts must be a list of script names")
    if cpy.get("url"):
        host = re.sub(r"^https?://", "", cpy["url"]).split("/")[0].lower()
        if not any(host == h or host.endswith("." + h) for h in allowlist()):
            warns.append(f"copy.url host {host} is not on the allowlist (corpus/manifests/ALLOWLIST.yaml): the owner "
                         f"must approve this source")
    if m.corpus == "workspace":
        if not cpy.get("file"):
            errs.append("a workspace manifest needs copy.file")
        elif check_files:
            f = (m.path.parent.parent / cpy["file"])
            if not f.exists():
                errs.append(f"copy.file {cpy['file']} not found in the workspace")
            elif cpy.get("sha256"):
                import hashlib
                h = hashlib.sha256(f.read_bytes()).hexdigest()
                if h != cpy["sha256"]:
                    errs.append(f"copy.sha256 does not match the file ({h[:12]}…)")
        if not (cpy.get("rights") or {}).get("licence"):
            errs.append("copy.rights.licence is required (and redistribute, max_quote_chars)")
    for wid, msgs in witness_conflicts().items():
        if wid == wit.get("id"):
            warns += [f"witness_conflict: {msg}" for _, msg in msgs]
    return errs, warns


REVIEW = ["that the edition really transcribes that witness", "that a codex is not composite (dated by another text in it)",
          "that a colophon is the copyist's, not the author's", "the zone ranges"]


def check_all(paths=None):
    reg = registry()
    ms = reg["all"] if not paths else [m for m in reg["all"] if str(m.path) in {str(Path(p).resolve()) for p in paths}]
    report = {"errors": list(reg["errors"]), "manifests": {}}
    ids, shas = {}, {}
    for m in ms:
        e, w = validate(m)
        if m.id in ids:
            e.append(f"duplicate id (also {ids[m.id]})")
        ids[m.id] = m.path.name
        sha = (m.data.get("copy") or {}).get("sha256")
        if sha:
            if sha in shas:
                w.append(f"same file as {shas[sha]} (same sha256)")
            shas[sha] = m.id
        report["manifests"][m.id or m.path.name] = {"file": m.path.name, "errors": e, "warnings": w}
    return report


def main(argv=None):
    ap = argparse.ArgumentParser(prog="kam manifest")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("files", nargs="*")
    c.add_argument("--json", action="store_true")
    s = sub.add_parser("show")
    s.add_argument("record_id")
    k = sub.add_parser("claim")
    k.add_argument("record_id")
    k.add_argument("date_from", type=int)
    k.add_argument("date_to", type=int)
    k.add_argument("--layer", choices=["composed", "copied", "published"])
    k.add_argument("--basis")
    k.add_argument("--caveat", choices=["later_copy"])
    a = ap.parse_args(argv)
    if a.cmd == "check":
        rep = check_all(a.files)
        if a.json:
            print(json.dumps(rep, ensure_ascii=False, indent=1))
        else:
            for e in rep["errors"]:
                print("error", e)
            for mid, r in rep["manifests"].items():
                print(f"{mid} ({r['file']}): {len(r['errors'])} errors, {len(r['warnings'])} warnings")
                for e in r["errors"]:
                    print("  error", e)
                for w in r["warnings"]:
                    print("  warning", w)
            print("needs a person:", "; ".join(REVIEW))
        return 1 if rep["errors"] or any(r["errors"] for r in rep["manifests"].values()) else 0
    if a.cmd == "show":
        lay = layers_for(a.record_id)
        print(json.dumps(lay.as_dict() if lay else None, ensure_ascii=False, indent=1))
        return 0
    if a.cmd == "claim":
        claim = {"from": a.date_from, "to": a.date_to, "basis": a.basis, "layer": a.layer, "caveat": a.caveat}
        res = check_claim_date(a.record_id, claim)
        print(json.dumps(res if res is None else [dict(zip(("level", "code", "message"), r)) for r in res],
                         ensure_ascii=False, indent=1))
        return 1 if res and any(r[0] == "error" for r in res) else 0


if __name__ == "__main__":
    sys.exit(main())
