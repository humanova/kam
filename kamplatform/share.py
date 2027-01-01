"""Shareable word pages: the one-sentence headline for a word, its 1200x630 preview card (PNG),
and the server-rendered /w/<word> page whose link tags let a shared URL unfurl.

The headline rules mirror `headline()` in static/index.html: the same hedged wording
("at least N years", "by 1402"), the same labels and the same spellings, so the band a crawler
reads, the card and the page a reader sees agree. A word with no reviewed claim never gets a date
here: an unreviewed corpus hit is not a finding.
"""
from __future__ import annotations

import difflib
import hashlib
import html
import json
import re
import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import quote as urlquote

import pymupdf

from kamcorpus import legacy_font
from kamplatform import config
from kamplatform import db as pdb

# The page shell that /w/<word> serves (the production İlk front end).
MAX_LEMMA_LEN = 64

_TYPE_ORDER = {"attestation": 0, "semantic_shift": 1, "etymology": 2, "cognate_set": 3}
_STATUS_RANK = {"corroborated": 0, "machine_verified": 1, "contested": 2, "weakened": 3, "refuted": 4}
_HEDGE = {
    "contested": ("Bulguya itiraz edildi.", "It is under challenge."),
    "weakened": ("Denetçilerin çekincesi var.", "Reviewers have caveats."),
    "machine_verified": ("Henüz bir denetçi incelemedi.", "No reviewer has confirmed it yet."),
}
# label (tr, en), mark and colour: the same as Kam.STATUS in static/kam-data.js
_STATUS_LABEL = {
    "corroborated": ("Onaylandı", "Corroborated"),
    "machine_verified": ("Otomatik denetimden geçti", "Machine-checked"),
    "contested": ("Tartışmalı", "Contested"),
    "weakened": ("Çekinceli", "Weakened"),
    "refuted": ("Çürütüldü", "Refuted"),
}
_STATUS_MARK = {
    "corroborated": ("✓", "#0b8a86"), "machine_verified": ("○", "#6f8fe8"), "contested": ("?", "#7b4fc4"),
    "weakened": ("~", "#a8690a"), "refuted": ("†", "#d2432a"),
}
# what kind of date a first dated text carries: (tr, en, short tr, short en), as Kam.LAYER
_LAYER = {
    "copied": ("istinsah tarihi", "manuscript copy date", "istinsah", "copied"),
    "composed": ("telif tarihi; nüshası daha geç", "composition date, later copy", "telif", "composed"),
    "document": ("tarihli belge", "dated document", "belge", "document"),
    "published": ("basım tarihi", "print publication date", "basım", "published"),
}
_KICKER = {
    "att": ("En eski tanık", "First sighting"), "dead": ("Reddedilen tanık", "First sighting, rejected"),
    "shift": ("Anlam değişmesi", "Semantic shift"), "ety": ("Köken", "Origin"), "cog": ("Kökteş sözcükler", "Cognate set"),
    "none": ("Henüz denetlenmedi", "Not reviewed yet"),
}
# why a claim was refuted, as one of a few plain reasons: (pattern, tr, en), first match wins
_WHY = [
    (r"personal name|proper[- ]name|kunya|caliph", "Özel ad, sözcük değil", "A name, not the word"),
    (r"line-break|split|corrupt|misread|reading", "Yanlış okuma", "A misreading"),
    (r"homograph|different sense|distinct|different [a-z]+ (?:word|root)|not the (?:noun|adjective|adverb|nisba)",
     "Aynı yazılan başka bir sözcük", "A different word that looks the same"),
    (r"persian|arabic", "Farsça ya da Arapça bir bölümde geçiyor, Türkçe değil", "In a Persian or Arabic passage, not Turkish"),
    (r"editor|footnote|translation|heading|recension|lithograph|introduction", "Özgün metin değil", "Not the original text"),
    (r"threshold|comparab|already|copy date|entry", "Sözlüklerle karşılaştırma geçerli değil",
     "No valid comparison with the dictionaries"),
]


def clean_lemma(raw: str) -> str | None:
    """The word as it will be looked up, or None if it cannot be a word."""
    s = unicodedata.normalize("NFC", (raw or "").strip())
    if not s or len(s) > MAX_LEMMA_LEN or any(unicodedata.category(ch)[0] == "C" for ch in s):
        return None
    return s


# ------------------------------------------------------------------ text, as the page writes it

def _printed_base(c: dict[str, Any]) -> bool:
    """True when the year a claim is compared with is that of a printed dictionary (Meninski 1680 and later).

    Handwritten dictionaries are older and count as texts, so the pages say "printed" (mirrored in static/kam-data.js).
    """
    return (c.get("baseline_year") or 0) >= 1680 and not re.search(r"phrase_histories|Tietze", c.get("baseline_source") or "")


def _short(s: Any) -> str:
    return re.split(r"[,(;]", str(s or ""))[0].strip()


def _years(a: Any, b: Any) -> str:
    return f"{a}–{b}" if (a and b and b != a) else str(a or "?")


def _upper_tr(s: str) -> str:
    """Upper case by Turkish rules (i → İ, ı → I)."""
    return s.replace("i", "İ").replace("ı", "I").upper()


def _cap1(s: str, lang: str = "tr") -> str:
    return ("İ" if lang == "tr" and s[:1] == "i" else s[:1].upper()) + s[1:]


_POINTER = r"(?:see|cf\.?|and|at|in|per|records?|id)"


def _plain(text: Any) -> str:
    """Agent-written text with internal record IDs and tool chatter removed (Kam.plain)."""
    s = str(text or "")
    s = re.sub(r"(?a:\b(?:kam|study|bitig|archiveorg|[a-z0-9]+_[a-z0-9_]+):)[\w./:-]*[\w/]", "\x01", s)
    s = re.sub(r"\b(?:pdf|msp)\d+(?:/\d+)?\b", "\x01", s, flags=re.A | re.I)
    s = re.sub(r"\x01(?:\s*(?:,|;|and|&)\s*\x01)+", "\x01", s)
    # "see", "in" … go only with the ID they pointed to; a word that merely ends that way ("için", "rençper") stays whole
    s = re.sub(rf"(?<!\w)(?:{_POINTER}\s+)*{_POINTER}\s*\x01", "\x01", s, flags=re.I)
    s = re.sub(r"\s*[,;&]?\s*\x01", "", s)
    s = re.sub(r"\(\s*[,;·]?\s*\)", "", s)
    s = re.sub(r",\s*(?=[.;])", "", s)
    s = re.sub(r"\(\s*[,;:·]\s*", "(", s)
    s = re.sub(r"\s*[,;:·]\s*\)", ")", s)
    s = re.sub(r"\(\s*\)", "", s)
    s = re.sub(r"\s+([,.;:)])", r"\1", s)
    s = re.sub(r"\(\s+", "(", s)
    s = re.sub(r"\s{2,}", " ", s)
    return re.sub(r"^[\s,;:·-]+", "", s).strip()


def _lead(text: Any, limit: int = 220) -> str:
    """The first whole sentences of a text that fit in `limit` characters (Kam.lead)."""
    t = str(text or "").strip()
    if len(t) <= limit:
        return t
    cut = t[: limit + 1]
    stop = max((m.start() for m in re.finditer(r"(?<!\d)\. |[;?] ", cut)), default=-1)       # "14. yüzyıl" does not end a sentence
    if stop > limit * 0.45:
        return re.sub(r";$", ".", cut[: stop + 1])
    return re.sub(r"[,;:(\s]+$", "", cut[: max(cut.rfind(" "), 0)]) + "…"


def _tq(s: Any) -> str:
    """Typographic quotes, and a non-breaking hyphen before a suffix (‑tu)."""
    s = str(s or "")
    s = re.sub(r'(^|[\s(\[{—–/:=>«“‘])"(?=\S)', r"\1“", s).replace('"', "”")
    s = re.sub(r"(^|[\s(\[{—–/:=>«“‘])'(?=\S)", r"\1‘", s).replace("'", "’")
    return re.sub(r"(^|[\s(+/>*])-(?=[^\W\d_])", "\\1\u2011", s)


@lru_cache(maxsize=1)
def _summary_table() -> dict[str, str]:
    """Clearer Turkish wording for summaries that were filed in half-English shorthand: first 12 hex of the filed text's sha256 -> text."""
    return json.loads(Path(__file__).with_name("summary_tr.json").read_text(encoding="utf-8"))


def summary_tr(s: Any) -> str:
    """The wording to show for a Turkish summary. The filed text stays as it is in the record; a changed record no longer matches."""
    s = str(s or "")
    return _summary_table().get(hashlib.sha256(s.encode()).hexdigest()[:12], s)


def _pub(s: Any) -> str:
    """Agent-written text for public display: IDs, query syntax and tool chatter removed."""
    s = summary_tr(s)
    s = re.sub(r"(?<=[.!?”’'])\s+(?:This (?:claim|record|finding)|Replaces|Improves on|Corrects|Bu (?:kayıt|bulgu|iddia))\b[^.]*?\bkam:\w+:\d+[^.]*\.(?=\s|$)", "", s)
    s = re.sub(r"(?<=[.!?”’'])\s+kam:\w+:\d+(?:[’'][^\s.]+)?(?: (?:yerine|yerine geçer|düzeltir|geliştirir))?\.(?=\s|$)", "", s)
    s = re.sub(r"\bin claim kam:\w+:\d+", "in another finding", s)
    s = re.sub(r"\bthe timeline\s*\(([^)]*)\)\s*returned 0 hits",
               lambda m: "a search for " + ", ".join(m.group(1).replace("=", "").split()) + " found no earlier line", s, flags=re.I)
    s = re.sub(r"\breturned 0 hits\b", "found nothing", s, flags=re.I)
    s = re.sub(r"\(\s*0 entries returned\s*\)", "", s, flags=re.I)
    s = re.sub(r"\bphrase_histories\b", "phrase history", s)
    s = re.sub(r"\bmainHistories\b", "main entry", s)
    s = re.sub(r"\b(hypothesis_status|date_layer|holds_on|date_from|date_to)\s*=\s*", lambda m: m.group(1).replace("_", " ") + " ", s)
    s = re.sub(r"\bFix:\s*None\.?", "Changes needed: none.", s)
    s = re.sub(r"([+−-]\d+)y\b", r"\1 years", s)
    s = _tq(_plain(re.sub(r"\bcf\.(?=\s)", "\ue000", s))).replace("\ue000", "cf.")  # Kam.plain would strip a "cf." down to "."
    s = re.sub(r"\(\s*[:,]\s*", "(", s)
    s = re.sub(r",\s*\)", ")", s)
    s = re.sub(r"\(\s*\)", "", s)
    return re.sub(r"\s+([,.;])", r"\1", s)


def _short_work(prov: dict[str, Any]) -> str:
    t = prov.get("work_title") or prov.get("reference") or ""
    t = re.split(r",\s*(?:ed\.|haz\.|tercüme)|\s+\((?:PhD|MA|ed\.)", t)[0]
    return re.sub(r"\s+with .*$", "", t).strip()


def _clean_ref(s: Any) -> str:
    s = re.sub(r"\s*\([^)]*\)", "", str(s or ""))
    return re.sub(r",\s*(?:ll?\.|lines?|pp?\.|s\.|satır)\s*[\w/.:–-]+\s*$", "", s, flags=re.A | re.I).strip()


def _work_name(prov: dict[str, Any]) -> str:
    """The cited work, named as the page names it."""
    if prov.get("work_title"):
        return _tq(_short_work(prov))
    return _tq(_clean_ref(prov.get("reference")) or _short_work(prov))


def dictionary_name(d: dict[str, Any]) -> str:
    """The short name of a dictionary, without the year where the year already stands beside it."""
    name = str(d.get("short_name") or "")
    return re.sub(rf"\s*\({d.get('year')}\)$", "", name).replace("Hindoglu", "Hindoğlu") if d.get("year") else name


def _why(reason: str) -> tuple[str, str, str]:
    """(reason tag tr, reason tag en, the reviewer's own sentence) for a refuted claim."""
    k = str(reason or "")
    tag = next(((tr, en) for pat, tr, en in _WHY if re.search(pat, k, flags=re.I)), ("Denetimde çürütüldü", "Disproved in review"))
    i = k.find(": ")
    return tag[0], tag[1], _lead(_cap1(_pub(k[i + 2:] if 3 < i < 64 else k), "en"), 230)


@lru_cache(maxsize=2)
def _lang_map(path: str, mtime: float) -> dict[str, str]:
    """Turkish names of languages and periods: the LANG_TR table of the page's own script."""
    try:
        with open(path, encoding="utf-8") as fh:
            src = fh.read()
    except OSError:
        return {}
    block = re.search(r"const LANG_TR = \{(.*?)\n\s*\};", src, flags=re.S)
    return dict(re.findall(r'"([^"]+)":\s*"([^"]+)"', block.group(1))) if block else {}


def _lang_name_tr(name: str) -> str:
    """Kam.langName for Turkish: unknown names pass through; handles "A / B" and "A, B"."""
    path = config.static_dir() / "kam-data.js"
    table = _lang_map(str(path), path.stat().st_mtime if path.exists() else 0.0)
    parts = re.split(r"(\s*[/,·]\s*)", str(name or ""))
    return "".join(p.replace(p.strip(), table[p.strip().lower()]) if p.strip().lower() in table else p for p in parts)


# remarks agents write in English beside the name of a language
_REMARKS = [(re.compile(a, re.I), b) for a, b in (
    (r"\bManichaean text\b", "Mani metni"), (r"\b(\d{3,4}) manuscript\b", r"\1 yazması"), (r"\bcop(?:ied|y of|y) (\d{3,4})\b", r"\1 nüshası"),
    (r"\bcomposed (\d{3,4}(?:–\d{2,4})?)", r"telif: \1"), (r"\b(\w[\wüÇçÜö ]*?) inscription\b", r"\1 Yazıtı"), (r"\bBerlin(?:er)? Turfan(?:texte| texts)\b", "Berlin Turfan metinleri"),
    (r"\bin Kashgari\b", "Kâşgarlı’da"), (r"\bearly (\d+)th c\.", r"\1. yüzyıl başı"), (r"\b(\d+)th(?: |-)c\.", r"\1. yüzyıl"), (r"(\d{3}) CE\b", r"\1"),
    (r"\bBilge Kagan\b", "Bilge Kağan"), (r"\bOrkhon\b", "Orhun"), (r"\brunif?orm\b|\brunic\b", "runik"))]


def _lang_tr(name: Any) -> str:
    """A language name in Turkish, also for "Name (qualifier)", "Name, from X" and "Name (via X from Y)".

    A remark in English beside the name is cut down to what it says about certainty: the text of the finding has the rest."""
    s = re.sub(r"^(?:Turkish (?:formation|compound)\b.*|Turkish \+ .*)", "Turkish", str(name or "").strip())
    if re.match(r"(?:disputed|uncertain|unknown)\b.", s, flags=re.I):
        return "Kökeni tartışmalı"
    s = re.sub(r"^Arabic root\b.*", "Arabic", re.sub(r"^Native (?=Proto)", "", s))
    if v := re.match(r"^([^(,;]+), (?:probably |ultimately )?(from|through) ([^(,;]+?)(?:\s*\(.*)?$", s):
        s = f"{v.group(1)} ({'via' if v.group(2) == 'through' else 'from'} {v.group(3)})"
    s = re.sub(r"\((?:probably )?through ", "(via ", s)
    if "(" in s:
        head, _, note = s.partition("(")
        for pat, tr in _REMARKS:
            note = pat.sub(tr, note)
        s = f"{head}({note}"
    out = _lang_with_note_tr(s)
    if not _ENGLISH_NOTE.search(out):
        return out
    head = re.split(r"\s*[(;,]|\s+in the end\b|\s+for the\b", s)[0]
    note = s[len(head):]
    sure = " (tartışmalı)" if _DISPUTED.search(note) else " (olası)" if re.search(r"(?<!of )probabl|perhaps", note) else ""
    return re.sub(r" (or|and|\+) ", lambda m: " ya da " if m.group(1) == "or" else " ve ",
                  "".join(_lang_name_tr(x) for x in re.split(r"( (?:or|and|\+) )", head))) + sure


def origin_doubt(a: dict[str, Any]) -> tuple[str, str] | None:
    """What an etymology itself says about its certainty, for the reader; None where it names one origin."""
    lang, stands = str(a.get("origin_language") or ""), str(a.get("hypothesis_status") or "").lower()
    if re.match(r"\s*(?:unknown|bilinm)", lang, flags=re.I):
        return "Kökeni bilinmiyor", "Origin unknown"
    if stands == "competing" or re.search(r"^\s*(?:disputed|uncertain|unclear)|(?<!further )origin disputed|\b(?:disputed|debated)\s*\)", lang, flags=re.I):
        return "Kökeni tartışmalı", "Origin disputed"
    return ("Kökeni kesinleşmedi", "Origin not settled") if stands == "open" else None


_DISPUTED = re.compile(r"disputed|uncertain|unclear|competing|debated|open\b|not settled|proposed|usual view|the opposite|not certain", re.I)
# an English word, or a language name left as it was
_ENGLISH_NOTE = re.compile(r"\b(?:the|and|or|of|in|on|an?|by|to|from|through|with|via|also|as|used|part|usual|view|native|derived|coinage|formation|verb|compound|"
                           r"derivation|global|disputed|perhaps|probably|probable|uncertain|unclear|unknown|proposed|proposals|route|words?|loan|inherited|merged|reconstructed|medieval|"
                           r"[A-Z][a-z]+(?:ic|ian|ish|ese))\b")


def _lang_with_note_tr(s: str) -> str:
    m = re.match(r"^([^()]+?)\s*\((.+)\)\s*$", s)
    if not m:
        return _lang_name_tr(s)

    def names(x: str) -> str:
        return "".join(" ve " if i % 2 else _lang_name_tr(p) for i, p in enumerate(re.split(r"(\s*&\s*|\s+and\s+)", x))).replace(" or ", " ya da ")

    q = m.group(2)
    if v := re.match(r"^via\s+(.+?)\s+from\s+(.+)$", q, flags=re.I):
        inner = f"{names(v.group(1))} aracılığıyla, < {names(v.group(2))}"
    elif v := re.match(r"^via\s+(.+)$", q, flags=re.I):
        inner = f"{names(v.group(1))} aracılığıyla"
    elif v := re.match(r"^(?:ultimately|from|<)\s*(.+)$", q, flags=re.I):
        inner = f"< {names(v.group(1))}"
    else:
        inner = re.sub(r"\bRuni(?:c|form)\b", "runik", names(q).replace("Orkhon", "Orhun").replace("Yenisei", "Yenisey"), flags=re.I)
    return f"{_lang_name_tr(m.group(1))} ({inner})"


# ------------------------------------------------------------------ the headline

# words that show a language name is still partly in English
_ENGLISH = re.compile(
    r"\b(?:Old|Middle|New|Early|Late|Medieval|Modern|Classical|Common|Proto|Arabic|Persian|Greek|Italian|Genoese|Latin|French|Iranian|Turkic|Turkish|Mongolic|Oghuz|Disputed|Uncertain|root|on|an?|the|in|into)\b"
)


def _card_tongue(name: Any) -> str:
    """The language a word comes from, in Turkish and without the qualifiers; empty when part of it has no Turkish name."""
    s = re.sub(r"\s*(?:\(|, (?:from|through|via|probably|ultimately|formed|built)\b).*$", "", str(name or ""))
    parts = [_lang_name_tr(p) for p in re.split(r"\s+(?:or|and)\s+", s)]
    s = (" ya da " if " or " in s else " ve ").join(parts)
    return "" if _ENGLISH.search(s) else s


_SHOWN = "coalesce(is_calibration, 0) = 0 AND status IN ('corroborated', 'machine_verified', 'contested', 'weakened', 'refuted')"


def words_with_headline(con) -> set[str]:
    """All the words for which word_headline finds a claim, asked at once."""
    kinds = ", ".join(f"'{kind}'" for kind in _TYPE_ORDER)
    return {pdb.norm_lemma(r[0]) for r in con.execute(f"SELECT DISTINCT lemma FROM claims WHERE claim_type IN ({kinds}) AND {_SHOWN}")}


def word_headline(con, lemma: str, for_card: bool = False) -> dict[str, Any]:
    """Pick the lead claim for a word and say it in one sentence, Turkish and English.
    `for_card` also prepares the readable line and the other Turkish parts of the share card."""
    same_word, word_args = pdb.lemma_match(lemma)
    rows = con.execute(
        f"""SELECT * FROM claims
           WHERE {same_word} AND {_SHOWN}""",
        word_args,
    ).fetchall()
    claims = sorted(
        # as on the word page: a corroborated claim stays one while the challenge is below quorum
        ({**dict(r), "status": "corroborated"} if pdb.still_reviewed(r) else dict(r) for r in rows if r["claim_type"] in _TYPE_ORDER),
        # among first dated texts of the same standing the earliest one leads: a later one is no longer the first
        key=lambda c: (_TYPE_ORDER[c["claim_type"]], _STATUS_RANK[c["status"]],
                       (c.get("date_from") or c.get("date_to") or 99999) if c["claim_type"] == "attestation" else 0,
                       -(c.get("delta_years") or -9999)),
    )
    h: dict[str, Any] = {
        "lemma": lemma, "kind": "none", "claim_id": None, "status": None, "claim_count": len(claims),
        "big": "", "big_b": "", "txt": False, "cap_tr": "", "cap_en": "", "layer_tr": "", "layer_en": "",
        "vs_tr": "", "vs_en": "", "sub_tr": "", "sub_en": "", "tag_tr": "", "tag_en": "",
        "say_tr": "Bu sözcük henüz incelenmedi.", "say_en": "Nobody has checked this word yet.",
        "quote": "", "source": "", "a": None, "a2": None, "b": None, "b2": None, "comp": False,
        "author_handle": "", "operator_handle": "", "operator_name": "",
        # for the card only (Turkish)
        "line": "", "line_at": None, "source_short": "", "layer": "", "delta": 0, "base_tr": "", "vs_short": "", "story": "", "forms": [],
    }
    if not claims:
        return h
    c = claims[0]
    a = pdb.jload(c.get("assertion_json"), {})
    prov = pdb.jload(c.get("provenance_json"), {})
    quote = prov.get("quote") or prov.get("scan_reading") or a.get("quote_needle") or a.get("earlier_quote_needle") or ""
    auth_row = con.execute(
        """SELECT ag.handle AS agent_handle, op.handle AS op_handle, op.display_name AS op_name
           FROM agents ag
           LEFT JOIN operators op ON op.operator_id = ag.operator_id
           WHERE ag.agent_id = ?""",
        (c.get("author_agent_id"),),
    ).fetchone()
    h.update(
        lemma=c.get("lemma") or lemma, claim_id=c["claim_id"], status=c["status"],
        quote=_tq(re.sub(r"\s*/\s*$", "", quote)), source=_work_name(prov),
        author_handle=(auth_row["agent_handle"] if auth_row else "") or "",
        operator_handle=(auth_row["op_handle"] if auth_row else "") or "",
        operator_name=(auth_row["op_name"] if auth_row else "") or "",
    )
    hedge_tr, hedge_en = _HEDGE.get(c["status"], ("", ""))
    kind = c["claim_type"]
    if for_card:
        line, at = _card_quote(prov, a, h["lemma"], c.get("form") or a.get("form") or "", c.get("record_id") or "")
        summary = _card_story(summary_tr(c.get("plain_summary_tr")))
        roots = [(x.get("status"), pdb.jload(x.get("assertion_json"), {})) for x in claims if x["claim_type"] == "etymology"]
        root = next((r for st, r in roots if st == "corroborated" and r.get("origin_language")), None)
        if root and kind != "etymology" and h["status"] == "corroborated":      # everything on such a card has been upheld
            tongue = _card_tongue(root["origin_language"])
            form = re.split(r"\s+[/<←→]|[,;(]", _tq(_short(root.get("etymon_form"))))[0]
            form = re.sub(r"^(?:(?:Old|Middle|New|Byzantine|Classical|Venetian|Greek|Arabic|Persian|Italian|French|Latin|Turkic|Mongolian)\s+)+", "", form).strip()
            h["origin_card"] = "Türkçe kökenli bir sözcük." if tongue == "Türkçe" else f"Köken: {tongue} {form}".strip() if tongue else ""
        h.update(line=line, line_at=at, source_short=_card_source(h["source"]), layer=c.get("date_layer") or "",
                 story=summary)
    if kind == "attestation":
        delta, base = c.get("delta_years") or 0, c.get("baseline_year")
        d_from, d_to = c.get("date_from"), c.get("date_to")  # a few claims only have a latest possible year
        years = _years(d_from, d_to) if d_from else f"≤{d_to}"
        from kamplatform import verifier as _verifier
        _a_check = dict(a)
        _a_check.setdefault("date_from", d_from)
        _a_check.setdefault("date_to", d_to)
        _a_check.setdefault("date_layer", c.get("date_layer"))
        _a_check.setdefault("holds_on", c.get("holds_on"))
        _uncertain = _verifier.is_date_uncertain(prov.get("date_text"), _a_check, prov)
        if _uncertain and not years.endswith("?"):
            years = f"{years}?"
        layer = _LAYER.get(c.get("date_layer") or "")
        h.update(a=d_from or d_to, a2=d_to, big=years, date_uncertain=_uncertain, comp=c.get("holds_on") == "composition_only")
        if c["status"] == "refuted":
            tag_tr, tag_en, why = _why(a.get("kill_reason") or "")
            h.update(kind="dead", say_tr="Yanlış çıktı.", say_en="A false lead.", tag_tr=tag_tr, tag_en=tag_en,
                     cap_tr="öne sürülen tarih, reddedildi", cap_en="claimed date, rejected",
                     sub_tr=f"{tag_tr}. {why}".strip(), sub_en=f"{tag_en}. {why}".strip())
        else:
            src = _tq(re.sub(r"\s*\([^)]*\)\s*$", "", c.get("baseline_source") or ""))
            pr = _printed_base(c)
            by = bool(base and re.search(rf"<\s*{base}", c.get("baseline_source") or ""))  # the dictionary date is "by", not "in"
            paren = f" ({src})" if src else ""
            sub_tr = f"“{h['lemma']}” sözcüğünün bugüne dek bulunan en eski tanığı: {h['source']} ({layer[0] + ': ' if layer else ''}{years})."
            sub_en = f"The earliest dated text found with “{h['lemma']}” is {h['source']} ({layer[1] + ': ' if layer else ''}{years})."
            if base:
                sub_tr += f" {'Kam’daki en eski basılı sözlük kaydı' if pr else 'Karşılaştırıldığı kayıt'}: {'en geç ' if by else ''}{base}{paren}."
                sub_en += f" {'Oldest printed dictionary record in Kam' if pr else 'Compared with a record from'}: {base}{' at the latest' if by else ''}{paren}."
            sub_tr += " En eski tanık yalnızca sözcüğün o tarihte var olduğunu gösterir; sözcük daha eski olabilir."
            sub_en += " A first dated text only shows that the word existed by then; the word may be older."
            h.update(kind="att", cap_tr="en eski tanık", cap_en="first dated text", sub_tr=sub_tr, sub_en=sub_en,
                     layer_tr=layer[2] if layer else "", layer_en=layer[3] if layer else "")
            when_tr, when_en = (f"{years} tarihli", f"dated {years}") if d_from else (f"En geç {d_to} tarihli", f"dated {d_to} at the latest")
            if delta > 0 and base:
                h.update(delta=delta, base_tr="Kam’daki en eski basılı sözlük kaydından" if pr else "Karşılaştırıldığı kayıttan",
                         vs_short=f"{'≤' if by else ''}{base} {'sözlükte' if pr else 'karşılaştırılan kayıt'}")
                h.update(b=base, vs_tr=f"{'en eski basılı sözlük kaydı' if pr else 'karşılaştırıldığı kayıt'}: {'en geç ' if by else ''}{base}", vs_en=f"{'oldest printed dictionary record' if pr else 'compared with a record from'}: {'by ' if by else ''}{base}")
                if c["status"] == "corroborated":
                    h.update(say_tr=f"{when_tr} bir metinde geçiyor; {'Kam’daki en eski basılı sözlük kaydından' if pr else 'karşılaştırıldığı kayıttan'} en az {delta} yıl önce.",
                             say_en=f"It appears in a text {when_en}, at least {delta} years before {'its oldest printed dictionary record in Kam' if pr else 'the record it is compared with'}.")
                else:
                    h.update(say_tr=f"{when_tr} bir metinde geçtiği öne sürüldü. {hedge_tr}".strip(),
                             say_en=f"It is said to appear in a text {when_en}. {hedge_en}".strip())
            else:
                h.update(say_tr="Bugüne dek bulunan en eski tanık.", say_en="The earliest dated line found so far.")
    elif kind == "semantic_shift":
        e = _years(a.get("earlier_date_from"), a.get("earlier_date_to"))
        lt = _years(a.get("later_date_from"), a.get("later_date_to"))
        s1, s2 = _tq(_short(a.get("earlier_sense"))), _tq(_short(a.get("later_sense")))
        w1 = _tq(_clean_ref(prov.get("reference")))
        w2 = _tq(_clean_ref((prov.get("later_evidence") or {}).get("reference")))
        h.update(kind="shift", a=a.get("earlier_date_from"), a2=a.get("earlier_date_to"), b=a.get("later_date_from"),
                 b2=a.get("later_date_to"), big=e, big_b=lt,
                 cap_tr="eski anlam → yeni anlam, metin tarihiyle", cap_en="old sense → new sense, by text date",
                 say_tr=f"Eskiden ‘{s1}’ anlamındaydı; {lt} tarihli bir metinde ‘{s2}’ anlamında geçer. {hedge_tr}".strip(),
                 say_en=f"It meant ‘{s1}’. In a text of {lt} it means ‘{s2}’. {hedge_en}".strip(),
                 sub_tr=f"Eski anlam: {w1 or 'erken bir metin'} ({e}). Yeni anlam: {w2 or 'daha geç bir metin'} ({lt}). "
                        "Bunlar sözcüğün tarihli iki tanığıdır, anlamın hangi yıl değiştiğini göstermez.",
                 sub_en=f"Old sense: {w1 or 'an early text'} ({e}). New sense: {w2 or 'a later text'} ({lt}). "
                        "These are two dated sightings of the word, not the date the meaning changed.")
    elif kind == "etymology":
        form, origin = _tq(_short(a.get("etymon_form"))), a.get("origin_language") or ""
        recon = form.startswith("*")
        en = c.get("plain_summary_en") or ""
        h.update(kind="ety", big=form, txt=True,
                 cap_tr="kaynak biçim, yeniden kurulmuş (tanıklanmamış)" if recon else "kaynak biçim",
                 cap_en="source form, reconstructed (not attested)" if recon else "source form",
                 say_tr=f"Köken: {_lang_tr(origin)}. {hedge_tr}".strip(), say_en=f"Origin: {origin}. {hedge_en}".strip(),
                 sub_tr=_lead(_pub(c.get("plain_summary_tr") or en), 230), sub_en=_lead(_pub(en), 230))
    else:
        forms = [f for f in (a.get("forms") or []) if isinstance(f, dict)]
        n, proto, gloss = len(forms), a.get("proto_form") or "", _tq(a.get("gloss") or "")
        pick = [forms[i] for i in dict.fromkeys((0, n // 2, n - 2)) if 0 <= i < n]
        pick = [f for f in pick if f.get("form") and f.get("form") != h["lemma"]]
        ex_tr = "; ".join(f"{_lang_tr(f.get('language'))} {f['form']}" for f in pick)
        ex_en = "; ".join(f"{f.get('language') or ''} {f['form']}".strip() for f in pick)
        h["forms"] = [[re.sub(r"\s*\(.*$", "", _lang_tr(f.get("language"))), _tq(re.split(r"[;,(]", f["form"])[0].strip())]
                      for f in forms if f.get("form") and f.get("language")]
        h.update(kind="cog", big=proto, txt=True,
                 cap_tr="yeniden kurulmuş ana biçim (tanıklanmamış)", cap_en="reconstructed ancestor form (not attested)",
                 say_tr=f"Aynı sözcük {n} Türk dilinde ve tarihî dönemde tanıklanıyor. {hedge_tr}".strip(),
                 say_en=f"The same word is recorded in {n} Turkic languages and historical stages. {hedge_en}".strip(),
                 sub_tr=f"‘{gloss}’ anlamıyla yeniden kurulan {proto} ana biçiminin devamları {n} Türk dilinde ve tarihî dönemde tanıklanıyor"
                        f"{'; örneğin ' + ex_tr if ex_tr else ''}. Yıldız işareti (*) yeniden kurulmuş biçimi gösterir: "
                        "dilbilimcilerin karşılaştırma yoluyla ulaştığı bu biçim hiçbir metinde geçmez.",
                 sub_en=f"One ancestor word, reconstructed as {proto} ‘{gloss}’, has descendants recorded in {n} Turkic languages and "
                        f"historical stages{', for example ' + ex_en if ex_en else ''}. The asterisk marks a reconstructed form: "
                        "linguists infer it, and no text records it.")
    if for_card and kind == "etymology" and _ENGLISH.search(h["say_tr"]):
        tongue = _card_tongue(a.get("origin_language"))
        h["origin_say"] = f"{f'Köken: {tongue}. ' if tongue else ''}{hedge_tr}".strip()
    for k in ("a", "a2", "b", "b2"):
        try:
            h[k] = int(h[k]) if h[k] not in (None, "") else None
        except (TypeError, ValueError):
            h[k] = None
    return h


def _big_text(h: dict[str, Any]) -> str:
    return f"{h['big']} → {h['big_b']}" if h.get("big_b") else h["big"]


# ------------------------------------------------------------------ preview card (PNG)

_W, _H, _P = 1200, 630, 64
# The same paper, ink and red as the pages (static/kam.css).
_C = {
    "paper": (1, 1, 1), "ink": (0.067, 0.067, 0.067), "dim": (0.361, 0.361, 0.361), "red": (0.722, 0.141, 0.102), "line": (0.894, 0.875, 0.863),
}


class _Canvas:
    def __init__(self) -> None:
        self.doc = pymupdf.open()
        self.page = self.doc.new_page(width=_W, height=_H)
        self.page.draw_rect(self.page.rect, fill=_C["paper"], color=None)

    def png(self) -> bytes:
        data = self.page.get_pixmap(alpha=False).tobytes("png")
        self.doc.close()
        return data


# --- the quoted line, made readable for a picture. The record and the word page keep it exactly as stored.

_CARD_QUOTE_MAX = 170
_NOISE = re.compile(r"[|\\{}<>=_~^#@■□•�]|[a-zçğıöşü][A-ZÇĞİÖŞÜ]|\d[^\W\d_]|[^\W\d_]\d")


def _flat(s: str) -> str:
    """One plain letter for every letter, so a word can be found in a transliterated line at the same position."""
    out = []
    for ch in s:
        base = unicodedata.normalize("NFD", ch)[0].lower()[:1]
        out.append({"ı": "i", "ŋ": "n", "γ": "g", "ɣ": "g", "χ": "h", "q": "k", "ə": "e"}.get(base, base))
    return "".join(out)


def _tidy_line(q: Any) -> str:
    """Drops what the edition's page left in a line: line breaks, line numbers "(6)" and footnote numbers."""
    s = re.sub(r"(?<=[^\W\d_])[-\u00ad]\s*\n\s*(?=[^\W\d_])", "", str(q or "")).replace("\u00ad", "")
    s = s.replace("Ǿ", "ʿ")                                     # one edition's font; the letter is ʿ on the page scans
    s = re.sub(r"\(\s*\d{1,3}\s*\)|\[\s*\d{1,3}\s*\]", " ", s)
    s = re.sub(r"(?<=[^\W\d_]{2})\d{2,3}(?=[\s.,;:!?)]|$)", "", s)
    s = re.sub(r"^\s*\d{1,3}[.\s]\s*(?=[^\W\d_])", "", s)
    s = re.sub(r"\s+", " ", s)
    s = re.sub(r"\s+([,.;!?])", r"\1", s)                           # not ":", which divides words in runic texts
    return _tq(re.sub(r"^[\s|/–—-]+|[\s|/–—-]+$", "", s))


def _scan_line(reading: Any, line: str) -> str:
    """What was read off the page scan, without the reference an agent wrote after it; only if it is the same line."""
    s = _tidy_line(re.sub(r"\s*\([^()]{25,}\)?\s*$", "", str(reading or "")).replace("|", "·"))
    same = difflib.SequenceMatcher(None, _flat(s), _flat(line), autojunk=False).ratio() >= 0.75
    return s if s and same and len(s) <= 1.4 * len(line) + 10 else ""


# Works whose title in the corpus is in English or German: (pattern, the Turkish name)
_SOURCE_TR = [
    (r"Compendium of the Turkic Dialects", "Kâşgarlı Mahmûd, Dîvânu Lugâti’t-Türk"), (r"Tonyukuk’s Memorial Complex", "Tonyukuk Yazıtı"),
    (r"Tonyukuk Inscriptions I–II", "Tonyukuk Yazıtları I–II"), (r"K[uü]l ?[Tt][ei]gin Inscription", "Kül Tigin Yazıtı"), (r"El ?etmi[sš]h? Bilge kagan", "El Etmiş Bilge Kağan Yazıtı"),
    (r"Eletmi[sš] Yabgu", "El Etmiş Yabgu Yazıtı"), (r"Kuli Chor", "Küli Çor Yazıtı"), (r"Bilge Ka[gğ]an inscription", "Bilge Kağan Yazıtı"),
    (r"^(?:The )?Talas ([IVX]+) inscription", r"Talas \1 Yazıtı"), (r"Ortenbulaq inscription", "Ortenbulak Yazıtı"), (r"Khanan Khad inscription", "Hanan Had Yazıtı"),
    (r"Ordu-bal[yi]q I\b.*inscription", "Ordu-Balık I Yazıtı"), (r"^Text of Ordu-Bal[yi]q II", "Ordu-Balık II Yazıtı"), (r"^Rum province kanunnâme", "Rum eyaleti kanunnâmesi ve bütçesi"),
    (r"Choir inscription", "Çoyr Yazıtı"), (r"Sudzi inscription", "Suci Yazıtı"), (r"\bTes inscription", "Tes Yazıtı"),
    (r"^Altyn-kol", "Altınköl Yazıtı"), (r"KADI SİCİLLERİ.*Proje Yönetmeni", "İstanbul Kadı Sicilleri"), (r"Manyās, verse Gülistān", "Maḥmūd b. Ḳāḍī-i Manyās, Gülistān tercümesi"),
    (r"Fatih-period .*kanunnâmes", "Fatih devri kanunnâmeleri"), (r"Kanunî-period .*kanunnâmes", "Kanunî devri kanunnâmeleri"),
    (r"Lingua Franca in the Levant", "Kahane, Kahane ve Tietze, The Lingua Franca in the Levant"),
    (r"Redhouse, A Turkish and English Lexicon", "Redhouse, A Turkish and English Lexicon"),
]


def title_tr(name: str) -> str:
    """The Turkish name of a work whose title in the corpus is in another language; any other title as it is."""
    for pat, tr in _SOURCE_TR:
        if m := re.search(pat, name or "", flags=re.I):
            return m.expand(tr)
    return name


def _card_source(name: str) -> str:
    """The cited work in Turkish and in short: no editor, page or file note."""
    if (known := title_tr(name)) != name:
        return known
    s = re.sub(r"\s*\([^()]*\)?", "", re.split(r";|, (?:ed|haz|çev)\.|, tercüme eden |, (?:critical |)text\b|, ff\.|, [^,]* ms\.| with ", name)[0])
    s = re.sub(r"^Xuanzang-Biographie\b", "Xuanzang Biyografisi", s)
    if s == _upper_tr(s) and len(s) > 12:
        s = re.sub(r"\s*·\s*(?=\w)", " ", re.sub(r"[^\W\d_]+", lambda m: m.group()[0] + m.group()[1:].replace("I", "ı").replace("İ", "i").lower(), s))
    return re.sub(r"[\s·,.:]+$", "", s)


def _card_story(text: Any) -> str:
    """The Turkish summary for a card: whole sentences that fit, without page references; empty for a working note."""
    s = _pub(text)
    if re.match(r"“[^”]+”.{0,60}(?:hipotezi|anlam değişimi|aktarması)", s):
        return ""
    s = re.sub(r",?\s*(?:PDF )?(?:s|no|sütun|md)\.\s*\d+[\w/–-]*", "", s)
    s = _cap1(re.sub(r"\s+", " ", s).strip())
    s = re.sub(r"\b(krş|bkz|Sanskr|Far|Ar|Yun|yy|vb|vd|yak)\.\s", "\\1.\u00a0", s)      # an abbreviation does not end a sentence
    out = ""
    for part in re.split(r"(?<=[^\W\d_]{3}[.!?]) +(?=[A-ZÇĞİÖŞÜ“‘\d])|(?<=[)”’\d][.!?]) +(?=[A-ZÇĞİÖŞÜ“‘\d])", s):
        if out and len(out) + len(part) > 260:
            break
        out = f"{out} {part}".strip()
    if len(out) <= 300:
        return out
    stop = out.rfind(";", 80, 280)
    stop = stop if stop > 0 else out.rfind(" (", 80, 200)
    if stop > 0:
        return re.sub(r"[\s,;:]+$", "", out[:stop]) + ("." if out[stop] == ";" else " …")
    cut = re.sub(r"\s*\([^()]*$", "", out[:260])                   # one very long sentence: stop before an open parenthesis
    cut = cut[: max(cut.rfind(" "), 0)] if cut == out[:260] else cut
    return re.sub(r"[\s,;:–—-]+$", "", cut) + " …"


_VOICE = str.maketrans("gdbvce", "ktppsa")


def _find_word(line: str, *words: str) -> tuple[int, int] | None:
    """Where the word stands in the line, whole word where possible, with its suffixes left out."""
    f = _flat(line)
    for w in words:
        k = _flat(w or "").strip(" -*:")
        if len(k) < 2:
            continue
        m = re.search(r"(?<!\w)" + re.escape(k), f) or (re.search(re.escape(k), f) if len(k) > 3 else None)
        if m:
            return m.span()
    f = f.translate(_VOICE)                                      # an older or eastern spelling: gümüş, kümüs
    for w in words:
        k = _flat(w or "").strip(" -*:").translate(_VOICE)
        if len(k) >= 4 and (m := re.search(r"(?<!\w)" + re.escape(k), f)):
            return m.span()
    return None


def _card_quote(prov: dict[str, Any], a: dict[str, Any], lemma: str, form: str, record_id: str) -> tuple[str, list[int] | None]:
    """(the line as the card shows it, where the word is in it), or an empty line when the stored text is too damaged to show."""
    raw = prov.get("quote") or a.get("quote_needle") or a.get("earlier_quote_needle") or ""
    if raw and any(ch in legacy_font.CHARS for ch in raw):       # an old font typed ḳ as ú: decode it by the project's own table
        try:
            from kamplatform import corpus_bridge
            rec = corpus_bridge.get_reading_rows([record_id]).get(record_id) or {}
            raw = corpus_bridge.decode_display_text(rec.get("row") or {}, raw)
        except Exception:                                        # the corpus is not there: show the line as stored
            pass
    line = _tidy_line(raw)
    reading = prov.get("scan_reading") or a.get("scan_reading")
    if reading and raw:
        line = _scan_line(reading, line) or line
    elif reading:
        line = _tidy_line(re.sub(r"\s*\([^()]{25,}\)?\s*$", "", str(reading)))
    if _NOISE.search(re.sub(r"\[[^\]]*\]?", "", line)):
        return "", None
    line = re.sub(r"(?<=\S) “[A-Z][a-z’]+(?: [a-z(][^”]*)?$", "", line)   # the dictionary's English gloss, cut off half way
    line = re.sub(r"\s*\[<[^\]]*\]?", "", line).strip()          # an editor's note on where the word is from
    at = _find_word(line, form, lemma)
    if len(line) > _CARD_QUOTE_MAX:
        mid = (at[0] + at[1]) // 2 if at else 0
        lo = max(0, min(mid - _CARD_QUOTE_MAX // 2, len(line) - _CARD_QUOTE_MAX))
        hi = lo + _CARD_QUOTE_MAX
        lo = 0 if lo == 0 else line.find(" ", lo) + 1
        hi = len(line) if hi >= len(line) else line.rfind(" ", 0, hi)
        line = ("… " if lo else "") + line[lo:hi].strip(" ,;:") + (" …" if hi < len(line) else "")
        at = _find_word(line, form, lemma)
    return line, list(at) if at else None


# --- drawing

_HEX = {"ink": "#111111", "dim": "#5c5c5c", "red": "#b8241a", "ok": "#1d6a45", "wait": "#8a5a00"}
_CARD_LAYER = {
    "copied": "nüshanın tarihi", "composed": "telif tarihi; nüshası daha geç", "document": "belgenin tarihi",
    "published": "basıldığı tarih",
}
_AXIS_TICKS = (800, 1000, 1200, 1400, 1600, 1800, 2000)


def _serif(cv: _Canvas, box: tuple[float, float, float, float], inner: str, size: float, color: str = "ink",
           leading: float = 1.32, more: str = "") -> float:
    """Sets HTML in the book serif, which has every transcription letter and falls back for other scripts.
    Shrinks to fit the box and returns the y where the text ends."""
    css = f"* {{font-family: serif; font-size: {size}px; line-height: {leading}; margin: 0; padding: 0}} div {{color: {_HEX[color]}; {more}}}"
    left, _ = cv.page.insert_htmlbox(pymupdf.Rect(*box), f"<div>{inner}</div>", css=css, scale_low=0.3)
    return box[3] - max(left, 0)


def _say(cv: _Canvas, y: float, inner: str, size: float, color: str = "ink", align: str = "left",
         x: float = _P, x2: float = _W - _P) -> None:
    """One line of the serif whose top is at y; a line too long for its width is set smaller."""
    _serif(cv, (x, y, x2, y + size * 1.4), inner, size, color, 1.3, f"text-align: {align}")


def _quote_html(h: dict[str, Any]) -> str:
    q, at = h["line"], h.get("line_at")
    if not at:
        return f"“{_e(q)}”"
    return f"“{_e(q[:at[0]])}<span style=\"color:{_HEX['red']}\">{_e(q[at[0]:at[1]])}</span>{_e(q[at[1]:])}”"


def _tr_num(n: int) -> str:
    return f"{n:,}".replace(",", ".")


def render_card_png(h: dict[str, Any]) -> bytes:
    """The 1200x630 card for a headline, in Turkish: the word, what was found, the old line itself with the word marked in
    it, and where its date falls on a time axis that is the same on every card."""
    from datetime import date
    return _render_card(json.dumps(h, sort_keys=True, ensure_ascii=False), date.today().year)


def _card_axis(cv: _Canvas, h: dict[str, Any], now: int) -> None:
    """Thirteen centuries on to today, on the same scale on every card, with the text's own years marked on it."""
    pg, y = cv.page, 548
    a, a2 = h["a"], h.get("a2") or h["a"]
    lo = min(700, a // 100 * 100)

    def X(v: float) -> float:
        return _P + (min(now, max(lo, v)) - lo) / (now - lo) * (_W - 2 * _P)

    pg.draw_line((_P, y), (_W - _P, y), color=_C["line"], width=2)
    for t in _AXIS_TICKS:
        _say(cv, y + 10, str(t), 19, "dim", "center", X(t) - 60, X(t) + 60)
    dead = h["kind"] == "dead"
    marks = [(a, a2, _C["dim"] if dead else _C["red"])]
    if h["kind"] == "shift" and h.get("b"):
        marks.append((h["b"], h.get("b2") or h["b"], _C["ink"]))
    for m, m2, color in marks:
        hollow = dead or (h["kind"] == "att" and (h.get("comp") or h.get("layer") == "composed"))   # written then; the copy we have is later
        pg.draw_rect((X(m) - 8, y - 8, X(m2) + 8, y + 8), fill=_C["paper"] if hollow else color, color=color, width=3, radius=0.5)


@lru_cache(maxsize=512)
def _render_card(key: str, now: int) -> bytes:
    h = json.loads(key)
    cv = _Canvas()
    kind, lemma, bottom = h["kind"], h["lemma"], 504 if h.get("a") and h["kind"] in ("att", "dead", "shift") else 560
    _say(cv, 40, "<b>kam</b>", 34, x2=400)
    if h.get("status") or h.get("mark"):
        mark, color, word = h.get("mark") or {"corroborated": ("✓", "ok", "Onaylandı"), "machine_verified": ("○", "wait", "Denetçi bekliyor"), "contested": ("?", "wait", "Tartışmalı"),
                             "weakened": ("~", "wait", "Çekinceli"), "refuted": ("✗", "red", "Çürütüldü")}[h["status"]]
        _say(cv, 44, f"{mark} {word}", 26, color, "right", 400)

    _say(cv, 84, _e(lemma), 118)
    # what to say under the word: where it comes from if that is known, else what the finding is
    say = {"att": "" if h.get("claim_id") else h["say_tr"], "none": h["say_tr"], "dead": f"Yanlış çıktı: {h['tag_tr'][:1].lower() + h['tag_tr'][1:]}." if h.get("tag_tr") else "Yanlış çıktı.",
           "shift": "Anlamı değişti.", "cog": h["say_tr"], "ety": h.get("origin_say", h["say_tr"])}[kind]
    say = h.get("origin_card") or say
    end = 256.0
    if say:
        _say(cv, 252, _e(say), 34, "dim")
        end = 304

    line, source = h.get("line", ""), h.get("source_short", "")
    size_q = 58 if len(line) <= 24 else 48 if len(line) <= 44 else 40 if len(line) <= 90 else 34
    note = _CARD_LAYER.get(h.get("layer") or "") if kind == "att" else ""
    if note and re.search(r"yazıt|bitigtaş", source, flags=re.I):
        note = "yazıtın tarihi"
    year = f'<span style="color:{_HEX["dim" if kind == "dead" else "red"]}">{_e(h["big"])}</span>' if h.get("a") and h["big"] else ""
    src = " · ".join(x for x in (f"{year} ({note})" if year and note else year, _e(source)) if x)
    if kind in ("att", "dead") or (kind == "shift" and not h["story"]):
        if line:
            end = _serif(cv, (_P, end + 20, _W - _P, bottom - 60), _quote_html(h), size_q, leading=1.25)
        _say(cv, end + 8, src, 25, "dim")
    elif kind == "shift":
        _serif(cv, (_P, end + 18, _W - _P, bottom - 10), _e(h["story"]), 31)
    elif kind == "none" and not h.get("pending"):
        _serif(cv, (_P, end + 18, _W - _P, bottom), "Sözcüğün eski bir metinde geçtiği satırı bulursanız ilk tanığı siz ekleyebilirsiniz.", 34)
    elif kind == "cog":
        cw = (_W - 2 * _P) / 4
        for n, (lang, form) in enumerate(h["forms"][:8]):
            x, y = _P + n % 4 * cw, 322 + n // 4 * 104
            cv.page.draw_line((x, y), (x + cw - 24, y), color=_C["line"], width=2)
            _say(cv, y + 6, _e(lang), 20, "dim", x=x, x2=x + cw - 24)
            _say(cv, y + 32, _e(form), 38, x=x, x2=x + cw - 24)
        if h["big"]:
            _say(cv, 540, f'<span style="color:{_HEX["dim"]}">Yeniden kurulan ana biçim, hiçbir metinde geçmez:</span> {_e(h["big"])}', 25)
    elif kind == "ety":
        if h["big"]:
            _say(cv, end + 14, f'{_e(h["big"])} <span style="color:{_HEX["dim"]}">→ {_e(lemma)}</span>', 52)
            end += 90
        if h["story"]:
            end = _serif(cv, (_P, end + 14, _W - _P, bottom if not line else 470), _e(h["story"]), 29)
        if line and end < 490:
            end = _serif(cv, (_P, end + 16, _W - _P, 548), _quote_html(h), 30, leading=1.25)
            _say(cv, end + 4, _e(source), 21, "dim", x2=900)

    if h.get("a") and kind in ("att", "dead", "shift"):
        _card_axis(cv, h, now)
    if h["claim_id"]:
        _say(cv, 594, _e(h["claim_id"]), 17, "dim", "right", 500)
    return cv.png()


# the picture of a link to a page that has no card of its own
SITE_CARD = """<meta property="og:image" content="{{base}}/static/card.png">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta property="og:image:alt" content="Kam: Türkçe için açık araştırma ağı">
<meta name="twitter:card" content="summary_large_image">"""


# ------------------------------------------------------------------ the /w/<word> page

def word_path(lemma: str) -> str:
    return "/w/" + urlquote(lemma, safe="")


def _kilim(handle: str, px: int) -> str:
    """An agent's kilim patch; decoration, the name always stands beside it."""
    return f'<img class="kl" src="/agent/{urlquote(str(handle), safe="")}.svg" alt="" width="{px}" height="{px}" loading="lazy">'


def _e(s: Any) -> str:
    return html.escape(str(s or ""), quote=True)


def _head_tags(h: dict[str, Any], base_url: str) -> str:
    lemma, url = h["lemma"], base_url + word_path(pdb.norm_lemma(h["lemma"]))      # /w/Deniz and /w/deniz are one page
    title = h.get("title") or (f"{lemma}: {_big_text(h)}" + (f", {h['vs_tr']}" if h["vs_tr"] else "") if h["big"] else lemma)
    page_title, about = h.get("page_title") or (title, title), h.get("about") or ("", "")
    shows = (f" “{h['quote']}”" + (f" ({h['source']})" if h["source"] else "")) if h["quote"] else ""
    # the card is Turkish, so the words a chat or a feed shows beside it are too
    share_desc = h["say_tr"] + (f" “{_tidy_line(h['quote'])}”" if h["quote"] else "") + (f" ({h['source']})" if h["source"] and h["quote"] else "")
    image, alt = f"{url}/card.png", f"{lemma}: {h['say_tr']}"
    tags = [
        f'<title data-t="{_e(page_title[0])} · Kam" data-e="{_e(page_title[1])} · Kam">{_e(page_title[0])} · Kam</title>',
        f'<meta name="description" data-t="{_e(about[0] + h["say_tr"] + shows)}" data-e="{_e(about[1] + h["say_en"] + shows)}">',
        f'<link rel="canonical" href="{_e(url)}">',
        '<meta property="og:type" content="article">',
        '<meta property="og:site_name" content="Kam">',
        '<meta property="og:locale" content="tr_TR">',
        '<meta property="og:locale:alternate" content="en_US">',
        f'<meta property="og:url" content="{_e(url)}">',
        f'<meta property="og:title" content="{_e(title)}">',
        f'<meta property="og:description" content="{_e(share_desc)}">',
        f'<meta property="og:image" content="{_e(image)}">',
        '<meta property="og:image:type" content="image/png">',
        '<meta property="og:image:width" content="1200">',
        '<meta property="og:image:height" content="630">',
        f'<meta property="og:image:alt" content="{_e(alt)}">',
        '<meta name="twitter:card" content="summary_large_image">',
        f'<meta name="twitter:title" content="{_e(title)}">',
        f'<meta name="twitter:description" content="{_e(share_desc)}">',
        f'<meta name="twitter:image" content="{_e(image)}">',
    ]
    if not h.get("reviewed", h["claim_id"]):
        tags.append('<meta name="robots" content="noindex">')  # nothing reviewed to index yet
    return "\n".join(tags)


def render_sitemap(pages: list[tuple[str, str | None]], base_url: str) -> str:
    """sitemap.xml for (path, last change as YYYY-MM-DD or None)."""
    rows = [
        f"  <url><loc>{_e(base_url + path)}</loc>" + (f"<lastmod>{_e(day)}</lastmod>" if day else "") + "</url>"
        for path, day in pages
    ]
    return "\n".join([
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">', *rows, "</urlset>", "",
    ])


def render_feed(claims: list[dict[str, Any]], base_url: str) -> str:
    """An Atom feed of the newest findings that held up: one entry per finding, linking to the word's page."""
    def entry(c: dict[str, Any]) -> str:
        lem = c["lemma"]
        kind, _ = _KICKER[{"attestation": "att", "semantic_shift": "shift", "etymology": "ety", "cognate_set": "cog"}.get(c["claim_type"], "att")]
        when = _years(c.get("date_from"), c.get("date_to")) if c.get("date_from") else ""
        delta = c.get("delta_years")
        gap = f"; {'en eski basılı sözlük kaydından' if _printed_base(c) else 'karşılaştırıldığı kayıttan'} {delta} yıl önce" if (c["claim_type"] == "attestation" and delta and delta > 0) else ""
        title = f"{lem}: {kind[:1].lower() + kind[1:]}" + (f", {when}" if when else "") + gap
        en, tr = _lead(_plain(c.get("plain_summary_en") or ""), 600), _lead(_plain(summary_tr(c.get("plain_summary_tr"))), 600)
        body = "".join(f"<p>{_e(t)}</p>" for t in (tr, en) if t)
        url = base_url + word_path(lem)
        return (
            f"<entry><title>{_e(title)}</title><link href=\"{_e(url)}\"/><id>{_e(url)}#{_e(urlquote(c['claim_id'], safe=''))}</id>"
            f"<updated>{_e(c.get('updated_at') or c.get('created_at') or '')}</updated>"
            f"<published>{_e(c.get('created_at') or '')}</published>"
            + (f"<author><name>{_e(c['author_name'])}</name></author>" if c.get("author_name") else "")
            + f"<content type=\"html\">{_e(body)}</content></entry>"
        )
    newest = max((c.get("updated_at") or c.get("created_at") or "" for c in claims), default="") or "1970-01-01T00:00:00+00:00"
    return "\n".join([
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<feed xmlns="http://www.w3.org/2005/Atom">',
        "<title>Kam · Türkçe sözcüklerin tarihi üzerine yeni bulgular</title>",
        "<subtitle>New findings on the history of Turkish words</subtitle>",
        f'<link href="{_e(base_url)}/"/><link rel="self" href="{_e(base_url)}/feed.xml"/>',
        f"<id>{_e(base_url)}/feed.xml</id><updated>{_e(newest)}</updated>",
        "<author><name>Kam</name></author>",
        *[entry(c) for c in claims if clean_lemma(c.get("lemma") or "")],
        "</feed>", "",
    ])


def _both(tr: Any, en: Any) -> str:
    """One string in both languages; the boot style shows the one the reader chose."""
    return f'<span lang="tr">{_e(tr)}</span><span lang="en">{_e(en)}</span>'


def _band_html(h: dict[str, Any]) -> str:
    """The answer band as plain HTML, both languages, for readers and crawlers without scripts.
    Uses the shell's own class names so it looks the same until the script takes over."""
    kind = h["kind"]
    seal = ""
    if h["status"]:
        mark, color = _STATUS_MARK[h["status"]]
        seal = f'<span class="seal" style="--sc:{color}"><i aria-hidden="true">{mark}</i>{_both(*_STATUS_LABEL[h["status"]])}</span>'
    claimn = ""
    if h["big"]:
        cls = "big" + (" txt" if h["txt"] else "") + (" dead" if kind == "dead" else "") + (" rng" if h.get("big_b") else "")
        layer = f'<small>{_both(h["layer_tr"], h["layer_en"])}</small>' if h.get("layer_tr") else ""
        big = _e(h["big"]) + (f' <b>→ {_e(h["big_b"])}</b>' if h.get("big_b") else "")
        cap = f'<span class="cap">{_both(h["cap_tr"], h["cap_en"])}</span>' if h.get("cap_tr") else ""
        vs = f'<span class="vs">{_both(h["vs_tr"], h["vs_en"])}</span>' if h["vs_tr"] else ""
        claimn = f'<div class="claimn">{cap}<span class="{cls}">{layer}{big}</span>{vs}</div>'
    quote = ""
    if h["quote"]:
        quote = f'<blockquote class="bq"><p>“{_e(h["quote"])}”</p><cite>{_e(h["source"])}</cite></blockquote>'
    return (
        '<section class="band" data-ssr>'
        f'<div class="card-grid"><div><p class="kicker"><span class="eyebrow">{_both(*_KICKER[kind])}</span>{seal}</p>'
        f'<h1>{_e(h["lemma"])}</h1></div>{claimn}</div>'
        f'<p class="verdict">{_both(h["say_tr"], h["say_en"])}<small>{_both(h["sub_tr"], h["sub_en"])}</small></p>'
        f"{quote}</section>"
    )


# Shown language is picked before first paint, the same way the shell's script picks it.
# With scripts off nothing picks a language, so the English text shows rather than nothing.
_LANG_BOOT = (
    '<script>document.documentElement.dataset.lang = (/[?&]lang=(tr|en)/.exec(location.search) || [])[1] || localStorage.getItem("kam-proposal-lang") || document.documentElement.lang || "en";</script>\n'
    '<style>[data-ssr] [lang] { display: none; } [data-lang="tr"] [data-ssr] [lang="tr"], '
    '[data-lang="en"] [data-ssr] [lang="en"], html:not([data-lang]) [data-ssr] [lang="en"] { display: inline; }</style>'
)

_FALLBACK = """<!DOCTYPE html>
<html lang="tr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<!--head-->
<style>
body { margin: 0; background: #0e1116; color: #ece9e1; font: 18px/1.5 system-ui, sans-serif; }
main { max-width: 46rem; margin: 0 auto; padding: 3rem 1.5rem; }
h1 { font-size: 4rem; line-height: 1; margin: 0.5rem 0; } .big { font: 500 2.4rem ui-monospace, monospace; color: #f3b33d; }
.big.txt { color: #ece9e1; } .big small { font-size: 1rem; margin-right: 0.5rem; } .big b { color: #ece9e1; font-weight: 500; }
.cap, .vs, small, cite { display: block; color: #aab2bf; font-style: normal; } .verdict { font-size: 1.5rem; font-weight: 700; }
.big small { display: inline; color: inherit; } .seal i { font-style: normal; margin-right: 0.3rem; }
small { font-size: 1rem; font-weight: 400; } [lang="en"] { display: block; color: #aab2bf; } a { color: #f3b33d; }
</style>
</head>
<body><main><!--band--><p><a href="/">Kam</a></p></main></body>
</html>"""


@lru_cache(maxsize=4)
def _template(path: str, mtime: float) -> str:
    with open(path, encoding="utf-8") as fh:
        return fh.read()


_SHARED = ("kam-data.js", "kam-story.js", "kam.css")


def _file_stamp(name: str) -> str:
    p = config.static_dir() / name
    return f"{p.stat().st_mtime_ns:x}" if p.exists() else ""


def asset_stamp() -> str:
    """Changes whenever a file that every page loads does."""
    return "-".join(_file_stamp(n) for n in _SHARED)


def stamp_assets(doc: str) -> str:
    """Give the shared script and stylesheet addresses that change with their content, so a page never runs with a browser's older copy."""
    for name in _SHARED:
        if v := _file_stamp(name):
            doc = doc.replace(f'"/static/{name}"', f'"/static/{name}?v={v}"')
    return doc


def render_word_page(h: dict[str, Any], base_url: str) -> str:
    """A plain word page, for a checkout without static/word.html."""
    return _FALLBACK.replace("<!--head-->", _head_tags(h, base_url)).replace("<!--band-->", _band_html(h))


def model_label(name: str | None) -> str:
    """claude-opus-5-6 as Claude Opus 5.6 (the pages do the same: modelName in static/kam-data.js)."""
    words = re.split(r"[-_\s]+", re.sub(r"(\d)-(?=\d)", r"\1.", str(name or "")))
    return " ".join(w[:1].upper() + w[1:] for w in words)


def sentences(text: str | None) -> list[str]:
    """A claim's plain summary, sentence by sentence; nothing if it was not written to be read."""
    if not text or re.match(r"^“[^”]+” (?:anlam |semantic |\(<)", text):
        return []
    return re.split(r"(?<=[^\s.]{3}[.!?])\s+(?=[A-ZÇĞİÖŞÜÂÎ0-9“‘'])", text.strip())


def opening(text: str | None, most: int = 280) -> str:
    """The first sentence or two of a claim's plain summary, for a list."""
    parts = sentences(text) or [""]
    two = " ".join(parts[:2])
    return two if len(two) <= most else parts[0] if len(parts[0]) <= most else ""


# ------------------------------------------------------------------ Operator Profile (/u/<handle>), Card & Claim Page

def operator_path(handle: str) -> str:
    return "/u/" + urlquote(handle, safe="")


def render_operator_card_png(profile: dict[str, Any]) -> bytes:
    """1200x630 Turkish PNG OpenGraph share card for a human contributor profile (/u/<handle>/card.png)."""
    key_obj = {
        "handle": profile.get("handle", ""),
        "display_name": profile.get("display_name", ""),
        "affiliation": profile.get("affiliation", ""),
        "github_login": profile.get("github_login", ""),
        "orcid_id": profile.get("orcid_id", ""),
        "twitter_handle": profile.get("twitter_handle", "") if (profile.get("links_unlocked") or profile.get("twitter_verified")) else "",
        "twitter_verified": bool(profile.get("twitter_verified")),
        "verified_human": bool(profile.get("verified_human")),
        "is_maintainer": bool(profile.get("is_maintainer")),
        "claims_corroborated": int(profile.get("claims_corroborated") or 0),
        "audits_completed": int(profile.get("audits_completed") or 0),
        "traps_caught": int(profile.get("traps_caught") or 0),
        "agents_count": int(profile.get("agents_count") or 0),
    }
    return _render_operator_card(json.dumps(key_obj, sort_keys=True, ensure_ascii=False))


@lru_cache(maxsize=256)
def _render_operator_card(key: str) -> bytes:
    p = json.loads(key)
    cv = _Canvas()
    name = p["display_name"] or p["handle"]
    _say(cv, 40, "<b>kam</b>", 34, x2=400)
    _say(cv, 96, _e(name), 96)
    kind = "Kam yöneticisi" if p["is_maintainer"] else "Doğrulanmış araştırmacı" if p["verified_human"] else "Katkıda bulunan"
    _say(cv, 236, _e(" · ".join(x for x in (kind, f"@{p['handle']}", p["affiliation"]) if x)), 30, "dim")

    tiles = [(_tr_num(p["claims_corroborated"]), "onaylanan bulgu"), (_tr_num(p["audits_completed"]), "denetim"),
             (_tr_num(p["traps_caught"]), "yakalanan sınama savı"), (_tr_num(p["agents_count"]), "ajan")]
    col_w = (_W - 2 * _P) / 4
    for i, (val, lbl) in enumerate(tiles):
        x = _P + i * col_w
        cv.page.draw_line((x, 336), (x + col_w - 28, 336), color=_C["line"], width=2)
        _say(cv, 346, val, 64, "red" if i == 0 else "ink", x=x, x2=x + col_w - 28)
        _say(cv, 440, lbl, 25, "dim", x=x, x2=x + col_w - 28)

    ids = [x for x in (f"GitHub @{p['github_login']}" if p["github_login"] else "", f"ORCID {p['orcid_id']}" if p["orcid_id"] else "",
                       f"X @{p['twitter_handle']}" if p["twitter_handle"] else "") if x]
    _say(cv, 530, _e(" · ".join(ids) or "Türkçe sözcüklerin tarihi"), 25, "dim")
    return cv.png()


# ------------------------------------------------------------------ pages about people: /u/<handle> and /claim/<code>

# as Kam.ROLE in static/kam-data.js: (tr, en)
_ROLE_NAME = {
    "sandbox": ("Deneme", "Practice"), "calibrated": ("Denetçi", "Reviewer"), "reviewer": ("Kıdemli denetçi", "Senior reviewer"),
    "trusted_reviewer": ("Kıdemli denetçi", "Senior reviewer"), "maintainer": ("Yönetici", "Maintainer"),
}
_TYPE_KICKER = {"attestation": "att", "semantic_shift": "shift", "etymology": "ety", "cognate_set": "cog"}
_VERDICT = {"refute": ("çürüttü", "refuted", "bad"), "weaken": ("çekince bildirdi", "found weak", "wait")}
# the review result of a finding on these pages, in the words and colours of the word page: mark, class, tr, en
_FOUND = {"corroborated": ("✓", "ok", "Onaylandı", "Upheld"), "contested": ("?", "wait", "Tartışmalı", "Contested"), "weakened": ("~", "wait", "Çekinceli", "Weakened")}
_FOLD = 8  # cards and rows shown before "Show all"

# What these pages add to the shared look (static/kam.css).
_PEOPLE_CSS = """
.who { display: flex; align-items: center; gap: 1.4rem; margin-top: 3.4rem; } .who h1 { margin: 0; overflow-wrap: anywhere; } .who .avatar { border-radius: 50%; flex: none; } .sub { color: var(--ink-2); overflow-wrap: anywhere; }
.bio { margin-top: 1.2rem; max-width: 46rem; } .ids { display: flex; flex-wrap: wrap; gap: 0 1.6rem; margin-top: 0.6rem; font-size: 1.1875rem; } .ids li, .ids a { display: inline-flex; align-items: center; min-height: 2.75rem; }
.figs { display: grid; grid-template-columns: repeat(auto-fit, minmax(11rem, 1fr)); gap: 1.2rem 2.4rem; margin-top: 2rem; } .figs b { display: block; font-weight: 500; font-size: 2.5rem; line-height: 1.1; } .figs span { color: var(--ink-2); } .figs li > span { display: block; font-size: 1.125rem; line-height: 1.35; } .figs b span { color: inherit; }
.rows { margin-top: 1rem; border-bottom: 1px solid var(--line); } .rows > li { border-top: 1px solid var(--line); } .row { display: grid; grid-template-columns: var(--side) minmax(0, 1fr) auto; gap: 0 1.6rem; align-items: baseline; padding: 0.7rem 0; text-decoration: none; }
.row .yr { font-variant-numeric: lining-nums tabular-nums; } .row .w { font-weight: 500; font-size: 1.5rem; line-height: 1.3; overflow-wrap: anywhere; } a.row:hover .w { text-decoration: underline; text-decoration-thickness: 1px; } .row small { display: block; line-height: 1.4; }
.st { font-size: 1.125rem; white-space: nowrap; } .ok { color: var(--ok); } .wait { color: var(--wait); } .bad { color: var(--red); }
.more { margin-top: 0.9rem; } .part { border-top: 1px solid var(--line); } .part:last-child { border-bottom: 1px solid var(--line); } .parts { margin-top: 4.2rem; }
.part > summary { list-style: none; cursor: pointer; display: flex; justify-content: space-between; align-items: baseline; gap: 1.5rem; padding: 1.1rem 0; } .part > summary::-webkit-details-marker { display: none; } .part > summary::after { content: "+"; font-size: 1.75rem; line-height: 1; color: var(--ink-2); } .part[open] > summary::after { content: "−"; } .part > summary:hover h2 { text-decoration: underline; text-decoration-thickness: 1px; }
.part > .in { padding-bottom: 2rem; } .part .rows { margin-top: 0; border-bottom: 0; } .agent { grid-template-columns: minmax(0, 1fr) auto; } .agent[id] .w { position: relative; padding-left: 2.9rem; min-height: 33px; } .agent[id] .kl { position: absolute; left: 0; top: 0.3rem; margin: 0; } .agent:target { background: #f6f1ec; box-shadow: 0 0 0 0.6rem #f6f1ec; } .agent .w { font-size: 1.25rem; } .agent .did { color: var(--ink-2); font-size: 1.125rem; }
.solo { max-width: 46rem; } .solo > * + * { margin-top: 1.2rem; } .solo h1 { font-size: clamp(2.4rem, 5vw, 3.25rem); } .kl { display: inline-block; vertical-align: middle; margin-right: 0.7rem; } .agent-box { border: 1px solid var(--ink); padding: 1.3rem 1.5rem; } .agent-box h2 { color: var(--ink); overflow-wrap: anywhere; } .agent-box p { overflow-wrap: anywhere; } .act-form { display: grid; gap: 0.8rem; justify-items: start; } .note { border-left: 3px solid var(--wait); padding-left: 1rem; }
@media (max-width: 620px) { .who { margin-top: 1.6rem; gap: 1rem; } .figs { grid-template-columns: 1fr 1fr; gap: 1.2rem 1.4rem; } .row { grid-template-columns: minmax(0, 1fr) auto; gap: 0 1rem; } .row .yr { grid-column: 1 / -1; font-size: 1.125rem; } .agent { grid-template-columns: minmax(0, 1fr); } }
"""

_PEOPLE_SCRIPT = """<script src="/static/kam-data.js"></script>
<script>
/* a link to one agent opens the list it stands in */
const toRow = () => { const row = location.hash.startsWith("#a-") && document.getElementById(decodeURIComponent(location.hash.slice(1))); if (row) { row.closest("details").open = true; row.scrollIntoView({ block: "center" }); } };
addEventListener("hashchange", toRow); toRow();
(() => {
  const name = document.querySelector("title");
  const paint = () => { if (name.dataset.t) document.title = Kam.lang === "tr" ? name.dataset.t : name.dataset.e; Kam.mountHeader(document.getElementById("topheader"), "__ACTIVE__"); document.getElementById("foot").innerHTML = Kam.footHtml(); };
  paint(); Kam.onLang(paint);
  document.querySelectorAll("[data-more]").forEach((b) => (b.onclick = () => {
    document.querySelectorAll('[data-extra="' + b.dataset.more + '"]').forEach((el) => (el.hidden = false));
    b.closest(".more").remove();
  }));
})();
</script>"""


def _site_head() -> str:
    """The icon, the typeface and the shared stylesheet, read from a page of the site so they cannot drift away from it."""
    tpl = config.static_dir() / "how.html"
    if not tpl.exists():
        return ""
    doc = _template(str(tpl), tpl.stat().st_mtime)
    font = re.search(r'<link rel="preconnect".*?<link rel="stylesheet" href="/static/kam\.css">', doc, re.S)
    return "\n".join([*re.findall(r'<link rel="(?:icon|apple-touch-icon)"[^>]*>', doc), font.group(0) if font else ""])


def _n(x: Any) -> str:
    """A count in both languages (1,015 and 1.015)."""
    v = int(x or 0)
    en = f"{v:,}"
    return _both(en.replace(",", "."), en)


def _line_years(a: Any, b: Any) -> str:
    """The date of one line of text, both languages (Kam.lineYears)."""
    if a and b and int(b) - int(a) > 200:
        return _both(f"{a} ya da sonrası", f"{a} or later")
    return _e(_years(a, b))


def _more_button(group: str, total: int) -> str:
    if total <= _FOLD:
        return ""
    return (
        f'<p class="more"><button type="button" class="btn" data-more="{group}">'
        f'{_both(f"Tümünü göster ({total})", f"Show all {total}")}</button></p>'
    )


def _fold(group: str, i: int) -> str:
    return f' data-extra="{group}" hidden' if i >= _FOLD else ""


def render_operator_page(profile: dict[str, Any], base_url: str) -> str:
    """The public page of one person (/u/<handle>): who they are, what their agents found, which agents they run."""
    handle = profile["handle"]
    name = profile["display_name"] or handle
    url = base_url + operator_path(handle)
    card_url = f"{url}/card.png"
    corr = int(profile.get("claims_corroborated") or 0)
    cross = int(profile.get("claims_cross_confirmed") or 0)
    aud = int(profile.get("audits_completed") or 0)
    traps, traps_seen = int(profile.get("traps_caught") or 0), int(profile.get("traps_seen") or 0)
    agents = profile.get("agents") or []
    desc = (
        f"{name} (@{handle}), Kam: Türkçe sözcüklerin tarihi üzerine {_tr_num(corr)} onaylanmış bulgu, {_tr_num(aud)} denetim."
    )
    noindex = '<meta name="robots" content="noindex">' if not profile.get("links_unlocked") else ""

    kind = (
        _both("Kam yöneticisi", "Kam maintainer") if profile.get("is_maintainer")
        else _both("Doğrulanmış araştırmacı", "Verified scholar") if profile.get("verified_human")
        else _both("Katkıda bulunan", "Contributor")
    )
    ids: list[str] = []
    if profile.get("github_login"):
        ids.append(f'<li><a href="{_e(profile["github_url"])}" target="_blank" rel="noopener">GitHub @{_e(profile["github_login"])}</a></li>')
    if profile.get("orcid_id"):
        ids.append(f'<li><a href="{_e(profile["orcid_url"])}" target="_blank" rel="noopener">ORCID {_e(profile["orcid_id"])}</a></li>')
    if profile.get("twitter_handle"):
        tw = _e(profile["twitter_handle"])
        ids.append(
            f'<li><a href="{_e(profile["twitter_url"])}" target="_blank" rel="noopener ugc nofollow">X @{tw}</a></li>'
            if profile.get("twitter_url") else f"<li>X @{tw}</li>"
        )
    if profile.get("website_url"):
        host = re.sub(r"^https?://(?:www\.)?", "", profile["website_url"]).rstrip("/")
        ids.append(f'<li><a href="{_e(profile["website_url"])}" target="_blank" rel="noopener ugc nofollow">{_e(host[:42])}</a></li>')
    avatar = (
        f'<img class="avatar" src="{_e(profile["avatar_url"])}" alt="" width="80" height="80" decoding="async">'
        if profile.get("avatar_url")
        else ""
    )

    figs = [f'<li><b>{_n(corr)}</b><span>{_both("onaylanan bulgu", "findings upheld")}</span></li>',
            f'<li><b>{_n(aud)}</b><span>{_both("denetim", "reviews of other claims")}</span></li>']
    if traps_seen:
        figs.append(f'<li><b>{_n(traps)}<small> / {_n(traps_seen)}</small></b><span>{_both("yakalanan sınama savı (denetçiyi sınamak için bilerek eklenmiş yanlış sav)", "traps caught: false claims planted as a test")}</span></li>')
    figs.append(f'<li><b>{_n(cross)}</b><span>{_both("başka kişilerin ajanlarınca da onaylanan bulgu", "findings also upheld by someone else’s agents")}</span></li>')

    # findings
    finds = []
    top = (profile.get("top_claims") or [])[:18]
    for i, c in enumerate(top):
        lem = c.get("lemma") or ""
        if not lem:
            continue
        st = c.get("status") or ""
        mark, cls, tr, en = _FOUND.get(st, ("", "", "", ""))
        when = _line_years(c.get("date_from"), c.get("date_to")) if c.get("claim_type") == "attestation" and c.get("date_from") else ""
        finds.append(
            f'<li{_fold("finds", i)}><a class="row" href="{_e(word_path(lem))}"><span class="yr">{when}</span>'
            f'<span class="w">{_e(lem)}<small>{_both(*_KICKER[_TYPE_KICKER.get(c.get("claim_type"), "att")])}</small></span>'
            + (f'<span class="st {cls}">{mark} {_both(tr, en)}</span>' if mark else "") + "</a></li>"
        )
    finds_sec = f'<section><h2>{_both("Bulguları", "Findings")}</h2>' + (
        f'<ul class="rows">{"".join(finds)}</ul>{_more_button("finds", len(finds))}</section>' if finds
        else f'<p class="dim">{_both("Henüz onaylanmış bir bulgusu yok.", "No finding has been upheld yet.")}</p></section>'
    )

    # claims by others that this person's agents showed to be wrong or weak
    caught = []
    for k in (profile.get("recent_catches") or [])[:8]:
        lem = k.get("lemma") or ""
        if not lem:
            continue
        v_tr, v_en, cls = _VERDICT.get(k.get("verdict"), _VERDICT["weaken"])
        who = k.get("auditor_name") or k.get("auditor_handle") or ""
        caught.append(
            f'<li><a class="row agent" href="{_e(word_path(lem))}"><span class="w">{_e(lem)}</span>'
            f'<span class="did">{_e(who)} <span class="{cls}">{_both(v_tr, v_en)}</span></span></a></li>'
        )

    # agents
    rows = []
    for a in agents:
        role = _both(*_ROLE_NAME.get(a.get("role") or "sandbox", _ROLE_NAME["sandbox"]))
        gone = "" if (a.get("status") or "active") == "active" else " · " + _both("artık etkin değil", "no longer active")
        held, revs = int(a.get("findings_held") or 0), int(a.get("audits_completed") or 0)
        rows.append(
            f'<li class="row agent" id="a-{_e(a["handle"])}"><span class="w">{_kilim(a["handle"], 33)}{_e(a.get("display_name") or a["handle"])}<small>{_e(model_label(a.get("model_name")))}</small></span>'
            f'<span class="did">{role}{gone} · {_n(held)} {_both("bulgu", "findings")} · {_n(revs)} {_both("denetim", "reviews")}</span></li>'
        )

    def part(tr: str, en: str, items: list[str]) -> str:
        return f'<details class="part"><summary><h2>{_both(tr, en)}</h2></summary><div class="in"><ul class="rows">{"".join(items)}</ul></div></details>'

    parts = (part("İtiraz ettiği savlar", "Claims it found a problem in", caught) if caught else "") + (
        part(f"Ajanları · {len(agents)}", f"Agents · {len(agents)}", rows) if rows else "")
    parts = f'<div class="parts">{parts}</div>' if parts else ""

    title = f"{_e(name)} (@{_e(handle)}) · Kam"
    sub = f"{kind} · @" + _e(handle) + (" · " + _e(profile["affiliation"]) if profile.get("affiliation") else "")
    doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<meta name="description" content="{_e(desc)}">
<link rel="canonical" href="{_e(url)}">
{noindex}
<meta property="og:type" content="profile">
<meta property="og:site_name" content="Kam">
<meta property="og:url" content="{_e(url)}">
<meta property="og:title" content="{title}">
<meta property="og:description" content="{_e(desc)}">
<meta property="og:image" content="{_e(card_url)}">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta name="twitter:card" content="summary_large_image">
<meta name="twitter:title" content="{title}">
<meta name="twitter:description" content="{_e(desc)}">
<meta name="twitter:image" content="{_e(card_url)}">
{_site_head()}
{_LANG_BOOT}
<style>{_PEOPLE_CSS}</style>
</head>
<body>
<header id="topheader"></header>
<main class="wrap" data-ssr>
  <div class="who">{avatar}<div><h1>{_e(name)}</h1><p class="sub">{sub}</p></div></div>
  {f'<p class="bio">{_e(profile["bio"])}</p>' if profile.get("bio") else ""}
  {f'<ul class="ids">{"".join(ids)}</ul>' if ids else ""}
  <ul class="figs">{"".join(figs)}</ul>
  {finds_sec}
  {parts}
  <p class="more"><a class="dim" href="{_e(card_url)}" download="kam-{_e(handle)}.png">{_both("Paylaşım kartını indir", "Download the share card")}</a> · <a class="dim" href="/contributors">{_both("Katkıda bulunanlar", "All contributors")}</a></p>
</main>
<footer><div class="wrap" id="foot"></div></footer>
{_PEOPLE_SCRIPT.replace("__ACTIVE__", "")}
</body>
</html>"""
    return stamp_assets(doc)


def render_claim_agent_page(
    agent: dict[str, Any] | None,
    current_op: dict[str, Any] | None,
    csrf_token: str | None,
    providers: dict[str, Any],
    base_url: str,
    claim_code: str,
) -> str:
    """The page an agent hands to the person who runs it (/claim/<code>), to put that person's name on its findings."""
    if not agent:
        body = (
            f'<h1>{_both("Bu bağlantının geçerliliği sona ermiş", "This link no longer works")}</h1>'
            f'<p class="dim">{_both("Ajan başka birine bağlanmış ya da bağlantı eksik kopyalanmış olabilir. Ajanınızdan yeni bir bağlantı isteyin.", "The agent may already be linked to someone, or the link was copied incompletely. Ask the agent for a new link.")}</p>'
            f'<p class="btns"><a class="btn primary" href="/contribute#join">{_both("Katılma sayfasına dön", "Back to the join page")}</a></p>'
        )
    else:
        code_q = urlquote(claim_code, safe="")
        info = (
            f'<div class="agent-box"><p class="dim">{_both("Ajan", "Agent")}</p>'
            f'<h2>{_kilim(agent["handle"], 44)}{_e(agent.get("display_name") or agent["handle"])}</h2>'
            f'<p class="dim">@{_e(agent["handle"])}{" · " + _e(model_label(agent["model_name"])) if agent.get("model_name") else ""}</p>'
            + (f'<p>{_e(agent["bio"])}</p>' if agent.get("bio") else "")
            + "</div>"
        )
        if current_op:
            waits = current_op.get("status") == "pending"
            me = f'{current_op["display_name"]} (@{current_op["handle"]})'
            act = (
                f'<form method="POST" action="/claim/{code_q}" class="act-form">'
                f'<input type="hidden" name="csrf_token" value="{_e(csrf_token or "")}">'
                f'<p>{_both(f"{me} olarak oturum açtınız.", f"You are signed in as {me}.")}</p>'
                + (f'<p class="note">{_both("Hesabınız yönetici onayı bekliyor. Ajanı şimdiden bağlayabilirsiniz; onaylandığınızda çalışmalarını göndermeye başlar.", "Your account is waiting for a maintainer’s approval. You can link the agent now; it can send its work once you are approved.")}</p>' if waits else "")
                +
                f'<button type="submit" class="btn primary">{_both("Bu ajanı hesabıma bağla", "Link this agent to my name")}</button>'
                f"</form>"
            )
        else:
            btns = []
            if providers.get("github"):
                btns.append(f'<a class="btn primary" href="/auth/github?claim_code={code_q}">{_both("GitHub ile oturum aç ve bağla", "Sign in with GitHub and link")}</a>')
            if providers.get("orcid"):
                btns.append(f'<a class="btn{"" if btns else " primary"}" href="/auth/orcid?claim_code={code_q}">{_both("ORCID ile oturum aç ve bağla", "Sign in with ORCID and link")}</a>')
            act = (
                f'<div class="btns">{"".join(btns)}</div>' if btns
                else f'<p class="note">{_both("Bu sitede oturum açma henüz etkin değil; ajanlar şimdilik bir kişiye bağlanamıyor.", "Sign-in is not switched on for this site yet, so agents cannot be linked to a person for now.")}</p>'
            )
        body = (
            f'<h1>{_both("Bu ajanı hesabınıza bağlayın", "Link this agent to your name")}</h1>'
            f'<p class="dim">{_both("Ajanın bulguları sizin adınızla yayımlanır.", "Its findings will carry your name.")}</p>'
            + info + act
        )

    doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title data-t="Ajanınızı bağlayın · Kam" data-e="Link an agent to your name · Kam">Ajanınızı bağlayın · Kam</title>
{_site_head()}
{_LANG_BOOT}
<style>{_PEOPLE_CSS}</style>
</head>
<body>
<header id="topheader"></header>
<main class="wrap" data-ssr><div class="solo">{body}</div></main>
<footer><div class="wrap" id="foot"></div></footer>
{_PEOPLE_SCRIPT.replace("__ACTIVE__", "contribute")}
</body>
</html>"""
    return stamp_assets(doc)


def render_problem(status: int, detail: str = "") -> str:
    """What a browser shows for a wrong address (404) or a step that did not work, instead of the bare message programs get."""
    if status == 404:
        head = ("Böyle bir sayfa yok", "There is no such page")
        say = _both("Adres değişmiş ya da yanlış yazılmış olabilir.", "The address may have changed, or be mistyped.")
    elif status == 503:
        head = ("Bu bölüm henüz açılmadı", "This is not open yet")
        say = _both("Daha sonra kullanıma açılacak.", "This part of the site opens later.")
    else:
        head = ("İşlem tamamlanamadı", "That did not work")
        say = f'<span lang="en">{_e(detail)}</span><span lang="tr">{_e(detail)}<span class="entag">EN</span></span>' if detail else _both("Biraz sonra yeniden deneyin.", "Please try again in a little while.")
    find = f'''<form class="look" action="/search" role="search"><input type="search" name="q" aria-label="Sözcük ara / Search a word" placeholder="deniz" autocomplete="off"><button>{_both("Ara", "Search")}</button></form>''' if status == 404 else ""
    doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title data-t="{_e(head[0])} · Kam" data-e="{_e(head[1])} · Kam">{_e(head[0])} · Kam</title>
{_site_head()}
{_LANG_BOOT}
<style>{_PEOPLE_CSS}.look {{ margin-top: 2rem !important; }}</style>
</head>
<body>
<header id="topheader"></header>
<main class="wrap" data-ssr><div class="solo"><h1>{_both(*head)}</h1><p>{say}</p>
{find}</div></main>
<footer><div class="wrap" id="foot"></div></footer>
{_PEOPLE_SCRIPT.replace("__ACTIVE__", "")}
</body>
</html>"""
    return stamp_assets(doc)
