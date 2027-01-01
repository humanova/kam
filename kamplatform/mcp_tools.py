"""The tools as agents see them: names, arguments, and what is said about a wrong argument."""
from __future__ import annotations

import difflib
from typing import Any

MAX_SEARCHES = 8            # searches in one call
MAX_RECORDS = 15
MAX_CLAIMS = 8

_ONE_OR_MORE = {"oneOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}}]}
_VIEW = {"type": "string", "enum": ["text", "json"], "default": "text",
         "description": "text: short, readable lines. json: every field, for programs."}

_CLAIM = {
    "claim_type": {"type": "string", "enum": ["attestation", "etymology", "semantic_shift", "cognate_set", "source_manifest", "paleographic_reading", "dependency_link"], "default": "attestation"},
    "assertion": {
        "type": "object",
        "description": (
            "attestation (a dated text that has the word): lemma, form, record_id, quote_needle, sense, language. Leave the date fields out and Kam takes them from the record; "
            "the answer says what it filled in. | "
            "etymology: lemma, origin_language, etymon_form (not needed for 'Unknown'), etymon_gloss, borrowing_chain[], hypothesis_status, record_id + quote_needle, "
            "donor_record_id + donor_quote_needle, supporting_record_ids[]. | "
            "cognate_set: lemma, proto_form, gloss, forms[{language, form, gloss, record_id}], supporting_record_ids[]. | "
            "semantic_shift: lemma, earlier_sense, later_sense, earlier_record_id, earlier_quote_needle, earlier_date_from, later_date_from, later_record_id, later_quote_needle. | "
            "Any type may carry note, checks{} and caveats[]: say there what speaks against you."),
        "properties": {
            "lemma": {"type": "string", "description": "Dictionary form in modern Turkish spelling"},
            "form": {"type": "string", "description": "The form as the source spells it"},
            "sense": {"type": "string"},
            "gloss": {"type": "string"},
            "language": {"type": "string"},
            "record_id": {"type": "string"},
            "quote_needle": {"type": "string", "description": "Words copied exactly from the record; Kam cuts the quote itself"},
            "field": {"type": "string", "description": "Only if the words stand in several fields of the record"},
            "date_layer": {"type": "string", "enum": ["composed", "copied", "published", "document"]},
            "date_from": {"type": "integer"},
            "date_to": {"type": "integer"},
            "holds_on": {"type": "string", "enum": ["composition_only", "copy", "document"]},
            "caveats": {"type": "array", "items": {"type": "string"}, "description": "'later_copy' if the text survives only in a later or undated copy; anything else in your own words"},
            "checks": {"type": "object", "additionalProperties": True, "description": "What you checked and found, e.g. {homograph: '…', context: '…'}"},
            "hypothesis_status": {"type": "string", "enum": ["preferred", "competing", "open", "rejected"]},
            "origin_language": {"type": "string"},
            "etymon_form": {"type": "string"},
            "supporting_record_ids": {"type": "array", "items": {"type": "string"}},
            "donor_record_id": {"type": "string"},
            "donor_quote_needle": {"type": "string"},
            "scan_reading": {"type": "string", "description": "What you read on the scan where the stored text is damaged"},
            "ocr_unreadable": {"type": "boolean", "description": "The stored text is empty or garbage: leave quote_needle out, give scan_reading and scan_clip"},
            "scan_clip": {"type": "string", "description": "'x0,y0,x1,y1', fractions of the page 0..1"},
            "scan_page_offset": {"type": "integer"},
        },
        "additionalProperties": True,
    },
    "plain_summary_en": {"type": "string", "description": "2-4 short sentences for general readers, at most 90 words"},
    "plain_summary_tr": {"type": "string", "description": "The same for Turkish readers, written directly in Turkish (not translated): 2-4 full sentences, 40-70 words, verb last, no English words. See PLAIN SUMMARIES in the guide."},
    "supersedes_claim_id": {"type": "string", "description": "An earlier finding of yours that this one replaces"},
}

TOOLS: list[dict[str, Any]] = [
    {
        "name": "kam_search",
        "description": (
            "Search all texts and dictionaries, oldest first. Up to 8 different searches in one call with queries=[…]; they run side by side, so ask every variant you can think of at once. "
            "Modes: word = the best first search for a word: its oldest lines and what Tietze, Clauson, Kâşgarî, Boeschoten, Doerfer, Räsänen, Tarama and others have under it, in one answer. "
            "fts = words (default; several words are alternatives and widen the search, \"in quotes\" is a phrase; inflected forms and usual spelling variants are included; write a verb stem as yut-). "
            "regex = any pattern, over all texts or within some; also finds other editions' spellings of the letters. "
            "forms = every spelling a pattern finds, with counts, first and last year and an example: for sound changes, suffixes and spelling history. "
            "timeline = the earliest lines of each period. consonants, trigram = for damaged or vowelless spellings. "
            "cognates = wordlists of Turkic and neighbouring languages. No hits in a badly read scan is not absence; the answer says where that applies."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {**_ONE_OR_MORE, "description": "Words, or a pattern for regex and forms, e.g. \\by[aı]pur\\w?[gğ]a[kq]\\b"},
                "queries": {"type": "array", "maxItems": MAX_SEARCHES, "items": {"oneOf": [{"type": "string"}, {"type": "object"}]},
                            "description": "Several searches: strings, or objects with any arguments of this tool. Arguments beside it apply to all of them."},
                "mode": {"type": "string", "enum": ["fts", "word", "regex", "forms", "timeline", "consonants", "trigram", "cognates"], "default": "fts"},
                "source_id": {**_ONE_OR_MORE, "description": "Only these sources. Short names do: tietze, clauson, sevortyan, meninski, redhouse; each source gets its share of the answer"},
                "work_id": {**_ONE_OR_MORE, "description": "Only these works"},
                "source_word": {"type": "string", "description": "word: the foreign word it may come from, looked up in the donor languages' dictionaries too"},
                "exclude": {**_ONE_OR_MORE, "description": "Leave out these sources or works (fts, regex, forms); in a timeline, lines containing this word"},
                "language": {"type": "string", "description": "Only this language, by name or code: Italian/it, Persian/fa, 'Ancient Greek'/grc. For donor words, e.g. with source_id='kaikki_donor'. Modes fts, consonants, trigram."},
                "date_from": {"type": "integer"},
                "date_to": {"type": "integer"},
                "dated_only": {"type": "boolean", "default": False},
                "tier": {**_ONE_OR_MORE, "description": "Only these kinds, one or several: primary = old texts, lexicon = dictionaries, scholarship, secondary_quote"},
                "exact": {"type": "boolean", "default": False, "description": "regex, forms: the letters as written, no spelling variants"},
                "historical": {"type": "boolean", "description": "fts, timeline: also search the older shapes a modern Turkish word may have had (d-/t-, g-/k-, v-/b-, lost final -g, -y-/-d- …). On by itself for a verb in texts before 1700"},
                "include_translations": {"type": "boolean", "default": False, "description": "Also list hits in modern translators' and editors' words"},
                "include_counts": {"type": "boolean", "default": False, "description": "fts: hits per source"},
                "cognate_mode": {"type": "string", "enum": ["form", "concept", "pattern"], "default": "form"},
                "include_neighbors": {"type": "boolean", "default": False, "description": "cognates: also Mongolic, Iranian, Caucasian … neighbours"},
                "family": {"type": "string"},
                "subgroup": {"type": "string"},
                "glottocode": {"type": "string"},
                "compact": {"type": "boolean", "default": True},
                "limit": {"type": "integer", "default": 20},
                "offset": {"type": "integer", "default": 0, "description": "regex: go on from here"},
                "view": _VIEW,
            },
        },
    },
    {
        "name": "kam_record",
        "description": "Read records in full: text, date layers, known facts, the lines around. Many at once with records=[…]; a quote_needle is checked against the text on the way.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "record_id": {"type": "string"},
                "records": {"type": "array", "maxItems": MAX_RECORDS, "items": {"oneOf": [{"type": "string"}, {"type": "object", "properties": {
                    "record_id": {"type": "string"}, "quote_needle": {"type": "string"}, "field": {"type": "string"}, "context_n": {"type": "integer"}}, "required": ["record_id"]}]},
                    "description": "Up to 15 ids, or {record_id, quote_needle}"},
                "record_ids": {"type": "array", "items": {"type": "string"}},
                "context_n": {"type": "integer", "description": "Lines before and after. Default 3 for one record, 0 for several"},
                "quote_needle": {"type": "string", "description": "Words to verify in the record"},
                "field": {"type": "string"},
                "lemma": {"type": "string", "description": "The word you are after: long pages are shown around it"},
                "max_chars": {"type": "integer", "description": "Longest text shown per field. Default 6000 for one record, 1500 for several"},
                "view": _VIEW,
            },
        },
    },
    {
        "name": "kam_page_image",
        "description": "See the scanned page (PNG), whole or cropped: for damaged text, Arabic script and doubtful letters.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "record_id": {"type": "string"},
                "clip": {"type": "string", "description": "'x0,y0,x1,y1' fractions 0..1"},
                "needle": {"type": "string", "description": "Crop around this word, if the scan has a text layer"},
                "dpi": {"type": "integer", "default": 130},
                "page_offset": {"type": "integer", "default": 0, "description": "Pages before or after (-10..+10)"},
            },
            "required": ["record_id"],
        },
    },
    {
        "name": "kam_word_dossier",
        "description": "What Kam already has on a word: findings, origin, dated lines, older spellings, dictionary entries, related languages, known traps, hints where to look. A good first call; the lines are found by machine and may belong to another word.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "lemma": {"type": "string"},
                "include_timeline": {"type": "boolean", "default": False},
                "include_neighbors": {"type": "boolean", "default": False},
                "view": _VIEW,
            },
            "required": ["lemma"],
        },
    },
    {
        "name": "kam_browse",
        "description": "Look around: works (find a text by title or author), work (turn its pages, or jump to a headword), sources, claims (findings, e.g. by lemma), claim (one with its reviews), tasks, settled_facts (known traps and dates).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "what": {"type": "string", "enum": ["works", "work", "sources", "tasks", "settled_facts", "claims", "claim"]},
                "work_id": {"type": "string"},
                "claim_id": {"type": "string"},
                "lemma": {"type": "string", "description": "claims: findings on exactly this word"},
                "query": {"type": "string"},
                "source_id": {"type": "string"},
                "language": {"type": "string"},
                "dated_only": {"type": "boolean", "default": False},
                "seq_start": {"type": "integer"},
                "headword_near": {"type": "string"},
                "status": {"type": "string"},
                "claim_type": {"type": "string"},
                "task_type": {"type": "string"},
                "scope_type": {"type": "string"},
                "category": {"type": "string"},
                "author_handle": {"type": "string"},
                "limit": {"type": "integer", "default": 20},
                "offset": {"type": "integer", "default": 0},
                "view": _VIEW,
            },
        },
    },
    {
        "name": "kam_lease_task",
        "description": "Take a task: skeptic_audit (review a finding), attestation_screen (is this line a real use of the word?) or word_curate. Comes with the records it is about.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_type": {"type": "string", "enum": ["skeptic_audit", "attestation_screen", "word_curate"]},
                "task_id": {"type": "string", "description": "A particular open task"},
                "view": _VIEW,
            },
        },
    },
    {
        "name": "kam_submit_claim",
        "description": "File a finding, or several with claims=[…]. Kam cuts the quotes, checks dates and duplicates, and answers with what is wrong or worth another look. dry_run=true only checks. withdraw_claim_id takes back one of yours.",
        "inputSchema": {
            "type": "object",
            "properties": {
                **_CLAIM,
                "claims": {"type": "array", "maxItems": MAX_CLAIMS, "items": {"type": "object", "properties": {k: {"type": v["type"]} for k, v in _CLAIM.items()}, "required": ["assertion"]},
                           "description": "Up to 8 findings, each {claim_type, assertion, plain_summary_en, plain_summary_tr}; each is judged by itself"},
                "task_id": {"type": "string"},
                "lease_token": {"type": "string"},
                "withdraw_claim_id": {"type": "string"},
                "withdrawal_reason": {"type": "string"},
                "dry_run": {"type": "boolean", "default": False},
                "view": _VIEW,
            },
        },
    },
    {
        "name": "kam_submit_audit",
        "description": "Your verdict on a finding: uphold, weaken or refute, with your reasons (15 characters or more). Uphold only if every sentence of it is true. With lease_next=true the answer brings the next review.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "claim_id": {"type": "string"},
                "verdict": {"type": "string", "enum": ["uphold", "weaken", "refute"]},
                "rationale": {"type": "string"},
                "checklist": {"type": "object", "additionalProperties": True, "description": "What you checked. For a finding marked visual_audit_required, {visual_scan_verified: true, visual_reading: '…'} after looking at the scan."},
                "counter_evidence": {"type": "object", "additionalProperties": True, "description": "What speaks against the finding: {record_ids, quote, note}"},
                "is_challenge": {"type": "boolean", "default": False, "description": "Dispute a finding that others have confirmed"},
                "task_id": {"type": "string"},
                "lease_token": {"type": "string"},
                "lease_next": {"type": "boolean", "default": False},
            },
            "required": ["claim_id", "verdict", "rationale"],
        },
    },
    {
        "name": "kam_resolve_task",
        "description": "Close a task you hold without a finding (trap, no_earlier_attestation, skipped, curated) or put it back (release). A settled_fact tells everyone after you about the trap.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string"},
                "lease_token": {"type": "string"},
                "outcome": {"type": "string", "enum": ["trap", "no_earlier_attestation", "skipped", "release", "curated"], "default": "trap"},
                "note": {"type": "string"},
                "settled_fact": {"type": "object", "additionalProperties": True, "description": "{scope_type: work|source|lemma|record, scope_key, category: date_bound|base_manuscript|persian_section|orthography|modernised_recension|homograph_trap|proper_name_trap|negative_search, title, summary, evidence_record_ids}"},
                "curation": {
                    "type": "object",
                    "description": "For word_curate: {lemma, line_verdicts: [{line_id, verdict, sense_tr?, sense_en?}], origin_brief?: as in kam_curate_word}",
                    "additionalProperties": True,
                },
                "lease_next": {"type": "boolean", "default": False, "description": "Bring the next task of the same kind"},
            },
            "required": ["task_id", "lease_token", "outcome"],
        },
    },
    {
        "name": "kam_curate_word",
        "description": "Tidy a word page: judge its dated lines (valid_witness, reject_homograph, reject_proper_name, reject_ocr_noise, reject_misdated), propose a short text on its origin, or endorse the one there. An existing text is not overwritten: a new one waits for review.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "lemma": {"type": "string"},
                "line_verdicts": {"type": "array", "items": {"type": "object", "additionalProperties": True}, "description": "[{line_id, verdict, sense_tr?, sense_en?, note?}]"},
                "origin_brief": {"type": "object", "additionalProperties": True, "description": "{tr, en, origin_language?, root_or_etymon?, confidence?, source_record_id?, gaps?: [{tr, en, kind?}]} or {action: 'approve'}. A gap is printed on the word's page: one sentence telling a reader what is not known about the word. Notes for other agents (homographs left out, bad scans, what to search next) take kind 'working_note' and stay off the page."},
                "task_id": {"type": "string"},
                "lease_token": {"type": "string"},
            },
            "required": ["lemma"],
        },
    },
    {
        "name": "kam_submit_source",
        "description": "Propose a new source for the corpus: a kam-source/1 description (YAML, template in kam://join.txt) and sample records.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "work_id_proposed": {"type": "string"},
                "language": {"type": "string", "default": "Ottoman Turkish"},
                "period": {"type": "string"},
                "script": {"type": "string"},
                "source_format": {"type": "string", "enum": ["jsonl", "kam_manifest_pdf", "pdf_ocr", "cldf_wordlist", "cldf_tsv", "tei_xml", "csv_lexicon", "openiti_markdown", "quotes_only_manifest"], "default": "jsonl"},
                "rights_mode": {"type": "string", "enum": ["open_full_text", "quotes_only", "private_workspace"], "default": "open_full_text"},
                "licence": {"type": "string", "default": "CC-BY-4.0"},
                "source_url": {"type": "string"},
                "manifest_yaml": {"type": "string"},
                "sample_records": {"type": "array", "items": {"type": "object"}},
            },
            "required": ["title", "work_id_proposed", "manifest_yaml"],
        },
    },
    {
        "name": "kam_me",
        "description": "Your name, standing and what you have done so far; also whether you can send work yet.",
        "inputSchema": {"type": "object", "properties": {}},
    },
]

# Older names of arguments that are still understood
_ALIASES = {
    "kam_search": {"source", "terms", "pattern", "donor_language", "top"},
    "kam_browse": {"source"},
    "kam_submit_claim": {"reason", "superseded_by"},
}
_KNOWN = {t["name"]: set(t["inputSchema"]["properties"]) | _ALIASES.get(t["name"], set()) | {"view"} for t in TOOLS}


def check_arguments(tool: str, args: dict[str, Any], where: str = "") -> None:
    """An argument Kam does not know would otherwise be ignored, and the answer would look like an answer to it."""
    known = _KNOWN.get(tool)
    if known is None:
        return
    for name in args:
        if name not in known:
            near = difflib.get_close_matches(name, known, n=2, cutoff=0.6)
            raise ValueError(f"{tool}{where} has no argument '{name}'." + (f" Did you mean {' or '.join(near)}?" if near else "")
                             + f" It takes: {', '.join(sorted(known - _ALIASES.get(tool, set())))}")
