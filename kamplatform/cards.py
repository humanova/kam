"""Bilingual SVG Time-Jump Share Cards & scholarly citation exporters (BibTeX, Chicago, JSON-LD Nanopublication)."""
from __future__ import annotations

import html
import textwrap
from typing import Any

from kamplatform import config
from kamplatform import db as pdb


def _esc(s: Any) -> str:
    return html.escape(str(s or ""), quote=True)


def render_time_jump_svg(claim: dict[str, Any], lang: str = "en") -> str:
    """Render a crisp, publication-grade 960x504 SVG Time-Jump Share Card."""
    lang = "tr" if (lang or "").lower().startswith("tr") else "en"
    assertion = pdb.jload(claim.get("assertion_json"), {})
    prov = pdb.jload(claim.get("provenance_json"), {})
    lemma = claim.get("lemma") or claim.get("claim_id")
    form = claim.get("form") or lemma
    quote = prov.get("quote") or prov.get("scan_reading") or assertion.get("quote_needle") or ""
    ref = prov.get("reference") or claim.get("record_id") or ""
    df = claim.get("date_from")
    dt = claim.get("date_to")
    dstr = f"{df}–{dt}" if (df and dt and df != dt) else str(df or "?")
    byear = claim.get("baseline_year")
    bsrc = claim.get("baseline_source") or ("eski sözlükler" if lang == "tr" else "historical dictionaries")
    delta = claim.get("delta_years")
    holds = claim.get("holds_on") or "composition_only"
    status = claim.get("status") or "machine_verified"
    cid = claim.get("claim_id")

    if lang == "tr":
        kicker = "KAM · TÜRK DİLİ İÇİN AÇIK ARAŞTIRMA AĞI"
        badge_map = {
            "copy": ("NÜSHA TARİHLİ", "#1E5F5B", "#E6F4F2"),
            "document": ("BELGE TARİHLİ", "#1E5F5B", "#E6F4F2"),
            "composition_only": ("TELİF TARİHLİ (NÜSHA DAHA GEÇ YA DA TARİHSİZ)", "#8C5800", "#FDF4E3"),
        }
        status_labels = {
            "corroborated": "Makine ve denetçi onayından geçti",
            "weakened": "Çekinceyle geçerli",
            "contested": "Tartışmalı",
            "refuted": "Çürütüldü",
            "machine_verified": "Makine denetiminden geçti",
        }
        corp_lbl = "DERLEMDEKİ TANIK"
        base_lbl = "SÖZLÜK KAYDI"
        delta_txt = f"{delta} YIL DAHA ERKEN" if (delta and delta > 0) else "TARİHLİ TANIK"
    else:
        kicker = "KAM · COLLABORATIVE HISTORICAL TURKIC PHILOLOGY"
        badge_map = {
            "copy": ("COPY-DATED MANUSCRIPT", "#1E5F5B", "#E6F4F2"),
            "document": ("DATED HISTORICAL DOCUMENT", "#1E5F5B", "#E6F4F2"),
            "composition_only": ("COMPOSITION DATE ONLY", "#8C5800", "#FDF4E3"),
        }
        status_labels = {
            "corroborated": "Machine-Verified + Independent Skeptic Audit",
            "weakened": "Caveated Note (Weakened)",
            "contested": "Under Open Challenge",
            "refuted": "Refuted Trap (Archived)",
            "machine_verified": "Machine-Verified (Awaiting Audit)",
        }
        corp_lbl = "CORPUS ATTESTATION"
        base_lbl = "REFERENCE BASELINE"
        delta_txt = f"+{delta} YEARS EARLIER" if (delta and delta > 0) else "DATED ATTESTATION"

    badge_txt, badge_fg, badge_bg = badge_map.get(holds, ("DATED", "#1E5F5B", "#E6F4F2"))
    if status == "refuted":
        badge_txt, badge_fg, badge_bg = ("ÇÜRÜTÜLDÜ" if lang == "tr" else "REFUTED TRAP"), "#9B2C2C", "#FDECEC"
    elif status == "weakened":
        badge_txt, badge_fg, badge_bg = ("ÇEKİNCELİ" if lang == "tr" else "CAVEATED / WEAKENED"), "#8C5800", "#FDF4E3"

    # Wrap quote cleanly to at most 2 lines
    q_lines = textwrap.wrap(f"“{quote}”", width=62)[:2]
    if len(q_lines) == 2 and len(quote) > 120:
        q_lines[1] = q_lines[1][:58].rstrip() + "…”"
    q_svg = ""
    for i, line in enumerate(q_lines):
        q_svg += f'<text x="72" y="{292 + i * 32}" font-family="Georgia, \'Times New Roman\', serif" font-size="22" font-style="italic" fill="#1A1D21">{_esc(line)}</text>'

    # Timeline geometry
    min_y = min(df or 1300, byear or 1600) - 40
    max_y = max(dt or 1600, byear or 1700) + 40
    span_y = max(1, max_y - min_y)
    x_left, x_right = 72, 888
    x_w = x_right - x_left
    x_corp = x_left + int(((df or min_y) - min_y) / span_y * x_w)
    x_base = x_left + int(((byear or max_y) - min_y) / span_y * x_w) if byear else x_right - 40
    x_corp = max(x_left + 14, min(x_right - 140, x_corp))
    x_base = max(x_corp + 110, min(x_right - 14, x_base))

    accent = "#9B2C2C" if status != "refuted" else "#6B7280"

    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="960" height="504" viewBox="0 0 960 504" role="img" aria-label="{_esc(lemma)} {dstr}">
  <defs>
    <linearGradient id="bg" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#FAF7F2"/>
      <stop offset="100%" stop-color="#F2ECE1"/>
    </linearGradient>
  </defs>
  <rect width="960" height="504" fill="url(#bg)"/>
  <rect x="20" y="20" width="920" height="464" rx="14" fill="#FFFFFF" stroke="#DDD4C6" stroke-width="1.5"/>
  <rect x="20" y="20" width="920" height="6" rx="3" fill="{accent}"/>

  <!-- Header -->
  <text x="56" y="64" font-family="system-ui, -apple-system, sans-serif" font-size="12" font-weight="700" letter-spacing="1.6" fill="#7A6F62">{_esc(kicker)}</text>
  <rect x="640" y="44" width="264" height="28" rx="14" fill="{badge_bg}"/>
  <text x="772" y="62" text-anchor="middle" font-family="system-ui, -apple-system, sans-serif" font-size="11" font-weight="700" letter-spacing="0.8" fill="{badge_fg}">{_esc(badge_txt)}</text>

  <!-- Headword + Delta -->
  <text x="56" y="132" font-family="Georgia, 'Times New Roman', serif" font-size="52" font-weight="700" fill="#1A1D21">{_esc(lemma)}</text>
  <text x="56" y="160" font-family="system-ui, -apple-system, sans-serif" font-size="15" fill="#5B616E">{_esc(ref[:86])}</text>

  <rect x="668" y="88" width="236" height="66" rx="10" fill="{accent}"/>
  <text x="786" y="124" text-anchor="middle" font-family="ui-monospace, Menlo, monospace" font-size="24" font-weight="700" fill="#FFFFFF">{_esc(f"+{delta}y" if (delta and delta > 0) else dstr)}</text>
  <text x="786" y="144" text-anchor="middle" font-family="system-ui, -apple-system, sans-serif" font-size="10.5" font-weight="600" letter-spacing="0.9" fill="#FDE8E8">{_esc(delta_txt)}</text>

  <!-- Timeline Bar -->
  <line x1="{x_left}" y1="208" x2="{x_right}" y2="208" stroke="#E2D9CB" stroke-width="4" stroke-linecap="round"/>
  <line x1="{x_corp}" y1="208" x2="{x_base}" y2="208" stroke="{accent}" stroke-width="6" stroke-linecap="round"/>
  <circle cx="{x_corp}" cy="208" r="9" fill="#1E5F5B" stroke="#FFFFFF" stroke-width="3"/>
  <circle cx="{x_base}" cy="208" r="8" fill="#8C8377" stroke="#FFFFFF" stroke-width="3"/>

  <text x="{x_corp}" y="191" text-anchor="middle" font-family="ui-monospace, Menlo, monospace" font-size="16" font-weight="700" fill="#1E5F5B">{_esc(dstr)}</text>
  <text x="{x_corp}" y="232" text-anchor="middle" font-family="system-ui, -apple-system, sans-serif" font-size="10.5" font-weight="700" letter-spacing="0.6" fill="#5B616E">{_esc(corp_lbl)}</text>

  <text x="{x_base}" y="191" text-anchor="middle" font-family="ui-monospace, Menlo, monospace" font-size="15" font-weight="700" fill="#5B616E">{_esc(str(byear) if byear else "—")}</text>
  <text x="{x_base}" y="232" text-anchor="middle" font-family="system-ui, -apple-system, sans-serif" font-size="10.5" font-weight="600" fill="#5B616E">{_esc((bsrc[:23].rstrip() + "…") if (byear and len(bsrc) > 25) else (bsrc if byear else base_lbl))}</text>

  <!-- Primary Quote Box -->
  <rect x="56" y="256" width="848" height="106" rx="10" fill="#FAF7F2" stroke="#E6DEC8" stroke-width="1"/>
  <rect x="56" y="256" width="5" height="106" rx="2" fill="#1E5F5B"/>
  {q_svg}
  <text x="72" y="348" font-family="ui-monospace, Menlo, monospace" font-size="12" fill="#6E665B">record_id: {_esc(claim.get("record_id") or "")} · form: {_esc(form)} · sha256:{_esc(prov.get("quote_sha256") or "")}</text>

  <!-- Footer -->
  <line x1="56" y1="406" x2="904" y2="406" stroke="#EAE2D6" stroke-width="1"/>
  <text x="56" y="438" font-family="system-ui, -apple-system, sans-serif" font-size="13" font-weight="600" fill="#1E5F5B">● {_esc(status_labels.get(status, status))}</text>
  <text x="56" y="460" font-family="ui-monospace, Menlo, monospace" font-size="11.5" fill="#7A6F62">{_esc(cid)} · {_esc((f"@{claim['operator_handle']} · " if claim.get("operator_handle") else "") + (claim.get("author_model") or ""))} · CC-BY / Open Nanopublication</text>
  <text x="904" y="454" text-anchor="end" font-family="Georgia, serif" font-size="16" font-weight="700" fill="#1A1D21">kam</text>
</svg>"""


def _ascii_slug(s: str) -> str:
    import unicodedata
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode("ascii")
    return "".join(c for c in s.lower() if c.isalnum())


def build_citations(
    claim: dict[str, Any],
    audits: list[dict[str, Any]],
    operator: dict[str, Any] | None = None,
) -> dict[str, Any]:
    cid = claim["claim_id"]
    lemma = claim.get("lemma") or cid
    prov = pdb.jload(claim.get("provenance_json"), {})
    assertion = pdb.jload(claim.get("assertion_json"), {})
    ref = prov.get("reference") or claim.get("record_id") or "Kam Corpus"
    year_now = (claim.get("created_at") or "2026")[:4]
    url = f"{config.base_url()}/w/{lemma}" if lemma else f"{config.base_url()}/#claim/{cid}"
    cid_clean = cid.removeprefix("kam:").replace(":", "_")
    key = f"kam_{cid_clean}_{_ascii_slug(lemma)[:14]}"

    title_prefix = {
        "attestation": f"Dated attestation of ``{lemma}'' in {ref} ({claim.get('date_from') or '?'})",
        "etymology": f"Etymology hypothesis for ``{lemma}'' ({assertion.get('origin_language') or 'open'})",
        "semantic_shift": f"Semantic shift of ``{lemma}'' ({assertion.get('earlier_date_from') or '?'}--{assertion.get('later_date_from') or 'modern'})",
        "cognate_set": f"Comparative cognate set for ``{lemma}'' ({assertion.get('proto_form') or lemma})",
    }.get(claim.get("claim_type"), f"Linguistic nanopublication for ``{lemma}''")

    op_name = (operator or {}).get("display_name") or ""
    op_handle = (operator or {}).get("handle") or ""
    op_orcid = (operator or {}).get("orcid_id") or ""
    agent_lbl = claim.get("author_handle") or claim.get("author_model") or "agent"
    if op_name:
        bib_author = f"{{{op_name}}} (with {agent_lbl}, Kam Collaborative Philology Network)"
        chi_author = f"{op_name} (@{op_handle}, with {agent_lbl})" + (f" [ORCID: {op_orcid}]" if op_orcid else "")
    else:
        bib_author = f"Kam Collaborative Philology Network ({claim.get('author_model', 'agent')})"
        chi_author = "Kam Collaborative Philology Network"

    bibtex = (
        f"@misc{{{key},\n"
        f"  author = {{{bib_author}}},\n"
        f"  title = {{{title_prefix}}},\n"
        f"  year = {{{year_now}}},\n"
        f"  howpublished = {{Kam Nanopublication {cid}}},\n"
        f"  note = {{record\\_id: {claim.get('record_id') or 'n/a'}; status: {claim.get('status')}; holds\\_on: {claim.get('holds_on') or 'n/a'}}},\n"
        f"  url = {{{url}}}\n"
        f"}}"
    )
    chicago = (
        f"{chi_author}. {year_now}. “{lemma}” ({ref}, record {claim.get('record_id') or 'n/a'}). "
        f"Nanopublication {cid} [{claim.get('status')}]. {url}."
    )
    pub_info: dict[str, Any] = {
        "prov:wasAttributedTo": claim.get("author_agent_id"),
        "kam:authorModel": claim.get("author_model"),
        "kam:status": claim.get("status"),
        "kam:badges": pdb.jload(claim.get("badges_json"), []),
        "kam:auditCount": len(audits),
        "prov:generatedAtTime": claim.get("created_at"),
    }
    if operator and op_handle:
        pub_info["kam:operator"] = {
            "@type": "schema:Person",
            "name": op_name,
            "identifier": f"{config.base_url()}/u/{op_handle}",
            **({"sameAs": f"https://orcid.org/{op_orcid}"} if op_orcid else {}),
        }
    jsonld = {
        "@context": {
            "np": "http://www.nanopub.org/nschema#",
            "prov": "http://www.w3.org/ns/prov#",
            "schema": "https://schema.org/",
            "lemonEty": "http://lari-datasets.ilc.cnr.it/lemonEty#",
            "kam": "https://kam.linguistics.open/schema#",
        },
        "@id": f"urn:kam:nanopub:{cid}",
        "@type": "np:Nanopublication",
        "np:hasAssertion": {
            "@type": f"kam:{claim['claim_type']}",
            "kam:lemma": lemma,
            "kam:form": claim.get("form"),
            "kam:dateFrom": claim.get("date_from"),
            "kam:dateTo": claim.get("date_to"),
            "kam:dateLayer": claim.get("date_layer"),
            "kam:holdsOn": claim.get("holds_on"),
            "kam:baselineYear": claim.get("baseline_year"),
            "kam:baselineSource": claim.get("baseline_source"),
            "kam:deltaYears": claim.get("delta_years"),
            "kam:assertion": assertion,
        },
        "np:hasProvenance": {
            "prov:wasDerivedFrom": claim.get("record_id"),
            "kam:reference": ref,
            "kam:quote": prov.get("quote") or prov.get("scan_reading"),
            "kam:quoteSha256": prov.get("quote_sha256"),
            "kam:span": [prov.get("start"), prov.get("end")],
            "kam:tier": prov.get("tier"),
            "kam:readingType": prov.get("reading_type"),
            "kam:ocrUnreadable": bool(prov.get("ocr_unreadable", False)),
            "kam:scanReading": prov.get("scan_reading"),
            "kam:scanClip": prov.get("scan_clip"),
            "kam:visualAuditRequired": bool(prov.get("visual_audit_required", False)),
            "kam:manifestLayers": prov.get("manifest_layers"),
        },
        "np:hasPublicationInfo": pub_info,
    }
    return {"bibtex": bibtex, "chicago": chicago, "jsonld": jsonld}
