"""The word page (/w/<word>) drawn on the server from the `entry` data of kamplatform.word_entry.

Everything here is presentation: it prints what the entry holds and adds no reading of its own.
Text is written in both languages; the reader's choice shows one (see share._LANG_BOOT).
The order is what a reader asks: where the word comes from, whether its meaning changed, where it occurs. Who checked
what, page scans, records and citations open on request; static/word.html holds the look and the few scripts.
"""
from __future__ import annotations

import functools
import json
import re
import unicodedata
from typing import Any
from urllib.parse import quote as urlquote
from urllib.parse import urlsplit

from kamplatform import config, corpus_bridge, editions, inscriptions, origin_chain, pdfs, rights, seo, share
from kamplatform import db as pdb

_e, _both, _years = share._e, share._both, share._years
TEMPLATE = "word.html"

_PERIOD = {
    "old_turkic": ("Eski Türkçe", "Old Turkic"),
    "old_uyghur": ("Eski Uygurca", "Old Uyghur"),
    "karakhanid": ("Karahanlıca", "Karakhanid"),
    "khwarezm_kipchak": ("Harezm · Kıpçak", "Khwarezm · Kipchak"),
    "old_anatolian": ("Eski Anadolu Türkçesi", "Old Anatolian"),
    "ottoman": ("Osmanlı Türkçesi", "Ottoman"),
    "republican": ("Türkiye Türkçesi", "Modern Turkish"),
    "dictionaries": ("Sözlükler", "Dictionaries"),
}
_LOC = {
    "couplet": ("beyit", "couplet"), "page": ("sayfa", "page"), "folio": ("yaprak", "folio"),
    "line": ("satır", "line"), "entry": ("madde", "entry"),
}
_BASIS = {
    "editor_stated": ("yayıma hazırlayanın verdiği tarih", "date given by the editor"),
    "colophon": ("istinsah kaydındaki tarih", "date from the colophon"),
    "internal": ("metnin kendisinden çıkarılan tarih", "date from the text itself"),
    "author_lifetime": ("yazarın yaşadığı yıllara göre verilen tarih", "date from the author’s lifetime"),
    "catalogue": ("kütüphane kaydındaki tarih", "date from the library record"),
}
_GLOSS_LANG = {
    "tr": ("Türkçe", "Turkish"), "en": ("İngilizce", "English"), "de": ("Almanca", "German"), "fr": ("Fransızca", "French"),
    "la": ("Latince", "Latin"), "ru": ("Rusça", "Russian"), "it": ("İtalyanca", "Italian"), "ar": ("Arapça", "Arabic"),
    "fa": ("Farsça", "Persian"), "ota": ("Osmanlı Türkçesi", "Ottoman Turkish"),
}
_FLAG_REASONS = (
    ("proper_name", "Kişi ya da yer adı", "A personal or place name"),
    ("wrong_word", "Başka bir sözcük", "A different word"),
    ("ocr_noise", "Okuma yanlışı", "A misreading"),
    ("misdated", "Tarihi yanlış", "The date is wrong"),
)
_RTL = re.compile(r"[\u0590-\u08ff\ufb1d-\ufdff\ufe70-\ufefc]")


def _num(v: Any) -> tuple[str, str]:
    """A count as Turkish and English write it (1.015 and 1,015)."""
    en = f"{int(v or 0):,}"
    return en.replace(",", "."), en


def _s(n: Any) -> str:
    return "" if int(n or 0) == 1 else "s"


def _bdi(s: Any) -> str:
    """A word in the script it was written in; right-to-left scripts keep their direction."""
    text = str(s or "")
    return f'<bdi dir="rtl">{_e(text)}</bdi>' if _RTL.search(text) else _e(text)


def _byline(w: dict[str, Any] | None) -> tuple[str, str]:
    """(author, short title). The author is left out where the title already begins with the name."""
    w = w or {}
    author, title = (w.get("author") or "").strip(), (w.get("short_title") or w.get("full_title") or "").strip()
    known = {author.split(" (")[0].lower(), " ".join(author.split()[:2]).lower()} if author else set()
    return ("", title or author) if not (author and title) or any(k in title.lower() for k in known) else (author, title)


def _title_both(title: str) -> str:
    known = share.title_tr(title)
    return _both(known, title) if known != title else _e(title)


def _work(w: dict[str, Any] | None) -> str:
    """Author and short title, as one would say them."""
    author, title = _byline(w)
    return (f"<b>{_e(author)}</b>, " if author else "") + f"<i>{_title_both(title)}</i>"


def _work_plain(w: dict[str, Any] | None) -> str:
    author, title = _byline(w)
    return ", ".join(x for x in (author, share.title_tr(title)) if x)


LARGE_PDF_MB = 20       # from this size on a link says how large the file is


def _originals(work_id: str | None, line_id: str | None = None) -> str:
    """Of a line: the PDF on Kam's own file host, at its page where that is known, or else the original publication.
    In the list of works (no line): both, each in its own column."""
    pdf = pdfs.find(work_id, line_id)
    if not pdf:
        return _original(work_id)
    size = round((pdf.get("bytes") or 0) / 1e6)
    heavy = f" <small>{size} MB</small>" if size >= LARGE_PDF_MB else ""
    words = _both("PDF’de bu sayfa", "PDF page") if pdf["at_page"] else _both("PDF", "PDF") if line_id is None else _both("PDF’yi aç", "Open the PDF")
    link = f'<a class="pdf" href="{_e(pdf["url"])}" target="_blank" rel="noopener">{_icon("pdf")}<span>{words}{heavy}</span></a>'
    return link if line_id else link + _original(work_id, beside_pdf=True)


def _original(work_id: str | None, beside_pdf: bool = False) -> str:
    """Link to the publication itself: the PDF where the address leads straight to one, else the page that has it.
    Beside Kam's own PDF it is always called the publication, so that no two links read alike."""
    if page := inscriptions.page(work_id):
        other = inscriptions.page(work_id, "en")
        return "".join(f'<a class="orig" lang="{lang}" href="{_e(u)}" target="_blank" rel="noopener">{_icon("book")}{words}</a>'
                       for lang, u, words in (("tr", page, "Belgü’de aç"), ("en", other, "Open on Belgü")))
    url = _original_url(work_id) if work_id else None
    if not url:
        return ""
    pdf = urlsplit(url).path.lower().endswith(".pdf") and not beside_pdf
    words = _both("Özgün PDF", "Original PDF") if pdf else _both("Özgün yayın", "Original")
    return f'<a class="orig" href="{_e(url)}" target="_blank" rel="noopener">{_icon("book")}{words}</a>'


@functools.lru_cache(maxsize=4096)
def _original_url(work_id: str) -> str | None:
    work, _ = corpus_bridge._find_work(work_id)
    return rights.original_link(work_id, (work or {}).get("url"))


# Inscriptions, registers, decrees and fragments carry a date, but nobody "composed" them as a work.
_INSCRIPTIONS = ("bitig:", "runiform:", "turkicacademy:katalog:")
_DOCUMENTS = ("kadi_sicilleri:", "ia_cleared:akgunduz_", "vatec:")
_PRINT_ERA = 1800


def _date_kind(ln: dict[str, Any]) -> str:
    """What the main date of a line dates: "dated" (an inscription or document), "published" (a printed work) or "composed"."""
    wid, basis = str((ln.get("work") or {}).get("work_id") or ""), str(ln.get("date_basis") or "")
    start, copy = ln.get("composed_from"), ln.get("copy_from")
    if not wid or wid.startswith(_INSCRIPTIONS + _DOCUMENTS):
        return "dated"
    if basis.startswith("publication") or (start and start == copy and start >= _PRINT_ERA):
        return "published"
    if not start and (copy or 0) >= _PRINT_ERA and basis != "colophon":        # a book or a newspaper, not a manuscript
        return "published"
    if basis == "colophon" and copy in (None, start):    # the scribe's date: when the work was composed is not known
        return "dated"
    return "composed"


def _dates(ln: dict[str, Any]) -> tuple[str, str]:
    """When the work was composed and when the surviving copies were made, kept apart; one date for prints, inscriptions and documents."""
    kind = _date_kind(ln)
    start, end, cf, ct = (ln.get(k) for k in ("composed_from", "composed_to", "copy_from", "copy_to"))
    if kind != "composed":
        years = [y for y in (start, end, cf, ct) if y]
        if not years:
            return "", ""
        y = _years(min(years), max(years))
        return (f"yayımı: {y}", f"published {y}") if kind == "published" else (f"tarihi: {y}", f"dated {y}")
    tr, en = [], []
    if start:
        y = _years(start, end)
        tr.append(f"telif: {y}"); en.append(f"written {y}")
    if cf and (cf, ct) != (start, end):
        y, one = _years(cf, ct), ct in (None, cf)
        tr.append(f"eldeki {'nüsha' if one else 'nüshalar'}: {y}"); en.append(f"surviving {'copy' if one else 'copies'}: {y}")
    return " · ".join(tr), " · ".join(en)


def _clip_segments(segs: list[dict[str, Any]], before: int = 110, after: int = 130) -> tuple[list[dict[str, Any]], bool, bool]:
    """Prose with no line breaks can run long; keep the words around the first match. Verse is left whole."""
    text = "".join(s.get("t") or "" for s in segs)
    if "\n" in text or len(text) <= before + after + 60:
        return segs, False, False
    i = next((k for k, s in enumerate(segs) if s.get("m")), None)
    if i is None:
        return [{"t": text[: before + after].rsplit(" ", 1)[0]}], False, True
    head, tail = "".join(s.get("t") or "" for s in segs[:i]), "".join(s.get("t") or "" for s in segs[i + 1:])
    cut_a = len(head) > before
    if cut_a:
        head = head[-before:]
        head = head[head.find(" ") + 1:] if " " in head else head
    cut_b = len(tail) > after
    if cut_b:
        tail = tail[:after]
        tail = tail[: tail.rfind(" ")] if " " in tail else tail
    return [{"t": head}, segs[i], {"t": tail}], cut_a, cut_b


def _quote(ln: dict[str, Any]) -> str:
    """The line as printed, the word marked. Each line of verse stays on its own line."""
    segs, cut_a, cut_b = _clip_segments(ln.get("segments") or [])
    rows: list[list[str]] = [[]]
    for s in segs:
        for k, piece in enumerate(str(s.get("t") or "").split("\n")):
            if k:
                rows.append([])
            if piece:
                rows[-1].append(f"<mark>{_e(piece)}</mark>" if s.get("m") else _e(piece))
    rows = [r for r in rows if "".join(r).strip()]
    if not rows:
        return ""
    if cut_a or ln.get("truncated_start"):
        rows[0].insert(0, "… ")
    if cut_b or ln.get("truncated_end"):
        rows[-1].append(" …")
    return "<blockquote>" + "".join(f'<span class="ql">{"".join(r)}</span>' for r in rows) + "</blockquote>"


def _flag_menu(line_id: str) -> str:
    opts = "".join(f'<button type="button" data-flag="{r}">{_both(tr, en)}</button>' for r, tr, en in _FLAG_REASONS)
    return (
        f'<details class="flag" data-line="{_e(line_id)}"><summary>{_icon("flag")}{_both("Bu satırı bildir", "Report this line")}</summary>'
        f'<div class="flagm"><p>{_both("Bu satırdaki yanlış nedir?", "What is wrong with this line?")}</p>{opts}</div></details>'
    )


def _search_href(lemma: str, **params: Any) -> str:
    q = "&".join(f"{k}={urlquote(str(v), safe='')}" for k, v in params.items() if v not in (None, ""))
    return "/search?q=" + urlquote(lemma, safe="") + ("&" + q if q else "")


def share_period_span(entry: dict[str, Any], key: str | None) -> tuple[int, int] | None:
    for p in (entry.get("chart") or {}).get("periods") or []:
        if p.get("key") == key and p.get("from") and p.get("to"):
            return int(p["from"]), int(p["to"])
    return None


def _gloss(text: Any, headword: Any, limit: int = 210) -> tuple[str, bool]:
    """The entry as printed, kept to its first paragraph and a readable length."""
    raw = str(text or "").replace("\r", "")
    first = re.split(r"\n\s*\n", raw.strip(), maxsplit=1)[0]
    cut = first.strip() != raw.strip()
    s = re.sub(r"\s+", " ", first).strip()
    hw = str(headword or "").strip()
    if hw and s.lower().startswith(hw.lower()):
        s = s[len(hw):].lstrip(" :,.-–")
    if len(s) > limit:
        s, cut = s[:limit].rsplit(" ", 1)[0], True
    return s, cut


# ------------------------------------------------------------------ small parts

_ICON = {
    "share": '<path d="M12 15V4M8 7.500l4-4 4 4M5 12.500V20h14v-7.500"/>',
    "cite": '<path d="M10 7H5v6h4c0 2.500-1 3.800-3.500 4.500M19 7h-5v6h4c0 2.500-1 3.800-3.500 4.500"/>',
    "card": '<path d="M3.500 5.500h17v13h-17zM4 16l5-5 4 4 3-3 4.500 4.500"/>',
    "find": '<path d="M4 6h16M4 11h7M4 16h5M20.500 20.500l-3-3"/><circle cx="15" cy="15" r="3.300"/>',
    "lines": '<path d="M4 6h16M4 12h16M4 18h10"/>',
    "book": '<path d="M12 6.500C9.500 5 6.500 4.800 3.500 5.500v13c3-.700 6-.500 8.500 1 2.500-1.500 5.500-1.700 8.500-1v-13c-3-.700-6-.500-8.500 1zM12 6.500v13"/>',
    "pdf": '<path d="M6 3.500h8l4 4v13H6zM14 3.500v4h4M9 12h6M9 16h6"/>',
    "flag": '<path d="M6 21V4M6 4.500h12l-2.500 4 2.500 4H6"/>',
}
_CHIP = {      # status of a finding: mark, colour class, words
    "corroborated": ("✓", "ok", "Onaylandı", "Upheld"),
    "machine_verified": ("○", "wait", "Denetçi bekliyor", "Waiting for a reviewer"),
    "contested": ("?", "wait", "Tartışmalı", "Contested"),
    "weakened": ("~", "wait", "Çekinceli", "Weakened"),
    "refuted": ("†", "bad", "Çürütüldü", "Refuted"),
}
_VERDICT = {
    "uphold": ("✓", "ok", "onayladı", "upheld it"),
    "weaken": ("~", "wait", "çekince bildirdi", "found it weak"),
    "refute": ("✗", "bad", "çürüttü", "refuted it"),
}
_KIND = {
    "attestation": ("Tarihli metin", "Dated text"), "etymology": ("Köken", "Origin"),
    "semantic_shift": ("Anlam değişmesi", "Change of meaning"), "cognate_set": ("Kökteş sözcükler", "Relatives"),
}
_LIVE = ("corroborated", "machine_verified", "contested", "weakened")


def _icon(name: str) -> str:
    return (f'<svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" '
            f'stroke-linejoin="round">{_ICON[name]}</svg>')


def _only_en(text: Any) -> str:
    """Text that exists in English only: shown on both pages, and marked on the Turkish one."""
    return f'<bdi class="en-only" lang="en">{_e(text)}</bdi><span lang="tr"> <span class="entag" title="Metin İngilizce">EN</span></span>'


def _tr_en(tr: Any, en: Any) -> str:
    tr, en = str(tr or "").strip(), str(en or "").strip()
    if tr and tr != en:
        return _both(tr, en or tr)
    return _only_en(en) if " " in en else _e(en)


def _clean(s: Any) -> str:
    return share._tq(share._pub(s)).strip()


def _split(text: str, limit: int) -> tuple[str, str]:
    """The first whole sentences that fit, and the rest. Never cuts after a number, an abbreviation or inside brackets."""
    if len(text) <= limit + 90:
        return text, ""
    stop = depth = 0
    for i, ch in enumerate(text[:limit]):
        depth += (ch in "([") - (ch in ")]" and depth > 0)
        if ch in ".?!" and text[i + 1:i + 2] == " " and depth == 0:
            before, after = re.split(r"[\s(]", text[:i])[-1], text[i + 2:i + 3]
            if (ch != "." or (len(before) > 2 and not before[-1].isdigit())) and (after.isupper() or after in "“‘"):
                stop = i + 1
    return (text[:stop], text[stop:].strip()) if stop > limit * 0.3 else (text, "")


def _toggle(target: str, inner: str, cls: str = "lnk", extra: str = "") -> str:
    return f'<button type="button" class="{cls}" data-tog="{target}" aria-controls="{target}" aria-expanded="false"{extra}>{inner}</button>'


def _uncited(text: str) -> str:
    """The same text without its references: brackets that hold numbers or run long. The whole text stays one click away."""
    out, depth, start, i = "", 0, 0, 0
    for i, ch in enumerate(text):
        if ch == "(":
            if not depth:
                start = i
            depth += 1
        elif ch == ")" and depth:
            depth -= 1
            if not depth and not (re.search(r"\d", text[start:i]) or i - start > 45):
                out += text[start:i + 1]
        elif not depth:
            out += ch
    if depth:
        return text
    out = re.sub(r"\s+([,.;:)’”])", r"\1", re.sub(r"\s{2,}", " ", out)).strip()
    out = re.sub(r"^(?:(?:the )?semantic (?:shift|change) (?:in|of) [“‘\"]?[^”’\":]{1,30}[”’\"]?|[“‘]?[^”’:]{1,30}[”’]? (?:sözcüğünde |sözcüğünün )?anlam (?:değişimi|değişmesi|kayması)):\s*", "", out, flags=re.I)
    return share._cap1(out, "tr" if re.search("[ışğİ]", out) else "en")


def _para(pid: str, tr: str, en: str, limit: int = 430, brief: bool = False) -> str:
    """A paragraph of prose: the first sentences, and the rest on request. `brief` leaves the references for that too."""
    def half(text: str) -> str:
        if brief:
            a = _split(_uncited(text), limit)[0]
            return _e(a) if a == text else f'<span class="brief">{_e(a)}</span><span class="rest">{_e(text)}</span>'
        a, b = _split(text, limit)
        return _e(a) + (f'<span class="rest"> {_e(b)}</span>' if b else "")
    same = not tr or tr == en
    body = f'<span class="en-only" lang="en">{half(en)}</span><span lang="tr"> <span class="entag" title="Metin İngilizce">EN</span></span>' if same else (
        f'<span lang="tr">{half(tr)}</span><span lang="en">{half(en or tr)}</span>')
    more = _toggle(pid, _both("devamı", "more"), "lnk more") if 'class="rest"' in body else ""
    return f'<p class="cut" id="{pid}">{body} {more}</p>'


# ------------------------------------------------------------------ findings and who checked them

def load_findings(con: Any, lemma: str, entry: dict[str, Any] | None = None) -> dict[str, Any]:
    """The findings on a word with their reviews, and the agents who read single lines or the origin note."""
    from kamplatform import db as pdb

    people = ("coalesce(a.handle, '') AS handle, coalesce(a.display_name, '') AS name, coalesce(a.verified_human, 0) AS human, a.operator_id AS op, "
              "(SELECT o.handle FROM operators o WHERE o.operator_id = a.operator_id AND o.status = 'active') AS owner")
    same_word, args = pdb.lemma_match(lemma, "c.lemma")
    claims: dict[str, dict[str, Any]] = {}
    for r in con.execute(
        f"""SELECT c.*, {people} FROM claims c LEFT JOIN agents a ON a.agent_id = c.author_agent_id
            WHERE {same_word} AND coalesce(c.is_calibration, 0) = 0
              AND c.status IN ('corroborated', 'machine_verified', 'contested', 'weakened', 'refuted') ORDER BY c.created_at""", args):
        c = dict(r)
        if pdb.still_reviewed(r):
            c["status"] = "corroborated"
        c["a"], c["prov"], c["reviews"] = pdb.jload(c.get("assertion_json"), {}), pdb.jload(c.get("provenance_json"), {}), []
        c["badges"] = pdb.jload(c.get("badges_json"), [])
        claims[c["claim_id"]] = c
    if claims:
        for r in con.execute(
            f"""SELECT au.claim_id, au.verdict, au.rationale, au.created_at, {people}
                FROM audits au LEFT JOIN agents a ON a.agent_id = au.agent_id
                WHERE au.claim_id IN ({','.join('?' * len(claims))}) AND coalesce(au.reverted, 0) = 0 ORDER BY au.created_at""", list(claims)):
            claims[r["claim_id"]]["reviews"].append(dict(r))
    lines: dict[str, list[dict[str, Any]]] = {}
    ids = [ln["line_id"] for ln in (entry or {}).get("lines") or [] if ln.get("line_id") and ln.get("status") == "reviewed" and not ln.get("claim_id")]
    norm = pdb.norm_lemma(lemma)
    if ids:
        for r in con.execute(
            f"""SELECT w.record_id, w.rationale, w.created_at, {people}
                FROM word_line_curations w LEFT JOIN agents a ON a.agent_id = w.agent_id
                WHERE w.lemma_norm = ? AND w.verdict = 'valid_witness' AND w.reverted = 0
                  AND w.record_id IN ({','.join('?' * len(ids))}) ORDER BY w.created_at""", [norm, *ids]):
            lines.setdefault(r["record_id"], []).append(dict(r))
    origin = [dict(r) for r in con.execute(
        f"""SELECT v.decision, v.note AS rationale, v.created_at, {people}
            FROM word_origin_reviews v JOIN word_origin_briefs b ON b.brief_id = v.brief_id LEFT JOIN agents a ON a.agent_id = v.agent_id
            WHERE v.lemma_norm = ? AND v.reverted = 0 AND b.status IN ('reviewed', 'curated') ORDER BY v.created_at""", (norm,))]
    seen = {p["handle"] for p in [*claims.values(), *(r for c in claims.values() for r in c["reviews"]), *(r for rs in lines.values() for r in rs), *origin]}
    return {"claims": claims, "lines": lines, "origin": origin, "agents": _agents(con, seen - {""})}


def _agents(con: Any, handles: set[str]) -> dict[str, dict[str, Any]]:
    """What the card of each agent named on the page says."""
    if not handles:
        return {}
    return {r["handle"]: {k: r[k] for k in r.keys() if r[k] not in (None, "")} for r in con.execute(
        f"""SELECT a.handle, a.display_name, a.model_name, a.role, a.verified_human, a.status, a.bio, a.audits_completed,
                   coalesce(n.held, 0) AS findings_held,
                   o.handle AS owner, o.display_name AS owner_name
            FROM agents a LEFT JOIN operators o ON o.operator_id = a.operator_id AND o.status = 'active'
            LEFT JOIN (SELECT author_agent_id, count(*) AS held FROM claims WHERE status = 'corroborated' GROUP BY author_agent_id) n ON n.author_agent_id = a.agent_id
            WHERE a.handle IN ({','.join('?' * len(handles))})""", sorted(handles))}


def _who(p: dict[str, Any]) -> str:
    name = (re.sub(r"\s*\([^)]*\)\s*$", "", p.get("name") or "") or str(p.get("handle") or "?")).replace("_", " ")
    return name[:1].upper() + name[1:]


def _mark(p: dict[str, Any]) -> str:
    """The agent's kilim patch; people and unnamed readers have none."""
    if p.get("human") or not p.get("handle"):
        return ""
    return f'<img class="kl" src="/agent/{urlquote(p["handle"], safe="")}.svg" alt="" width="22" height="22" loading="lazy">'


def _by(p: dict[str, Any]) -> str:
    """Icon and name. A click opens the agent's card (Kam.agentCard); without the script it leads to the owner's page."""
    face = _mark(p) + _e(_who(p))
    if not p.get("handle"):
        return face
    data = f'data-agent="{_e(p["handle"])}"'
    if p.get("owner"):
        return f'<a class="ag" {data} href="/u/{urlquote(p["owner"], safe="")}#{urlquote("a-" + p["handle"], safe="")}">{face}</a>'
    return f'<button type="button" class="ag" {data}>{face}</button>'


_INSIDE = [(re.compile(a), b) for a, b in (       # names that mean something only to those who work on Kam
    (r"\bthe corpus(?:\s*(?:and|,|/|\+|&)\s*the corpus)+", "the corpus"), (r"\b(?:Gemini Neon|DB) (?=verification)", ""), (r"\bcilt0?(\d+)\b", r"vol. \1"),
    (r"\s*\(?\bb\.m\.:\d+\)?", ""), (r"\b[a-z][a-z0-9_]{5,}:p0*(\d+)\b", r"p. \1"))]


def reason(text: Any, limit: int = 170) -> str:
    """One or two sentences of an agent's reason."""
    s = re.sub(r"\b(?:corpus|overlay)\.sqlite(?:\s*(?:and|,|/|\+|&)\s*(?:corpus|overlay)\.sqlite)?", "the corpus", _clean(text))
    for pat, plain in _INSIDE:
        s = pat.sub(plain, s)
    if not s:
        return ""
    lead, rest = _split(s, limit)
    if not rest and len(lead) > limit + 90:
        lead = lead[:limit].rsplit(" ", 1)[0].rstrip(",;:(") + "…"
    return lead


def _why(text: Any) -> str:
    """The reason, small; agents write these in English."""
    lead = reason(text)
    return f"<small>{_only_en(lead)}</small>" if lead else ""


def _pop(pid: str, title: tuple[str, str], body: str) -> str:
    return (f'<div class="pop" id="{pid}" role="group" aria-labelledby="{pid}-h"><div class="poph"><b id="{pid}-h">{_both(*title)}</b>'
            f'<button type="button" class="x" data-close="{pid}"><span aria-hidden="true">×</span><span class="vh">{_both("Kapat", "Close")}</span></button></div>{body}</div>')


def _review(pid: str, c: dict[str, Any], doubt: bool = False) -> tuple[str, str]:
    """The small button that says how a finding stands, and the popup with who checked it and why.
    `doubt`: the finding says that the origin is not settled, so the reviewers upheld the account of it, not an origin."""
    rs = c["reviews"]
    up, down, no = (sum(t(r["verdict"]) for r in rs) for t in (lambda v: v == "uphold", lambda v: v != "uphold", lambda v: v == "refute"))
    mark, cls, tr, en = _CHIP[c["status"]]
    if c["status"] == "corroborated" and up:
        tr, en = f"{up} denetçi onayladı", f"Upheld by {up} reviewer{_s(up)}"
        if doubt:
            tr, en = f"Açıklamayı {tr}", f"Account u{en[1:]}"
        if down:
            tr = f"{tr}, {down} {'itiraz' if no == down else 'çekince'}"
            en = f"{en}, {down} {'objection' if no == down else 'reservation'}{_s(down)}"
    chip = _toggle(pid, f'<i class="{cls}">{mark}</i> <span class="u">{_both(tr, en)}</span>', "chip")
    kind = lambda p: _both("araştırmacı", "scholar") if p["human"] else _both("yapay zekâ ajanı", "AI agent")
    body = f'<p class="by">{_both("Bulguyu sunan", "Found by")}: {_by(c)}, {kind(c)}, <span class="nw">{_e(".".join(reversed(str(c["created_at"])[:10].split("-"))))}</span></p>'
    if c["status"] != "corroborated":
        body += f'<p><b>{_both(*_CHIP[c["status"]][2:])}</b></p>'
    if c["status"] == "refuted" and c["a"].get("kill_reason"):
        tag_tr, tag_en, why = share._why(c["a"]["kill_reason"])
        body += f"<p>{_both(tag_tr, tag_en)}. {_only_en(_clean(why)) if why else ''}</p>"
    for r in rs:
        m, vc, vtr, ven = _VERDICT.get(r["verdict"], ("·", "wait", str(r["verdict"]), str(r["verdict"])))
        body += f'<p class="v"><i class="{vc}">{m}</i> <b>{_by(r)}</b> {_both(vtr, ven)}{_why(r["rationale"])}</p>'
    notes_tr, notes_en = [], []
    if "quote_verified" in c["badges"]:
        notes_tr.append("Alıntı, kaynağıyla otomatik olarak karşılaştırıldı."); notes_en.append("A machine compared the quote with the source.")
    if not rs:
        notes_tr.append("Henüz bir denetçi incelemedi."); notes_en.append("No reviewer has looked at it yet.")
    how = f'<a href="/how">{_both("Denetim nasıl yapılıyor?", "How does review work?")}</a>'
    return chip, _pop(pid, ("Kim denetledi?", "Who checked this?"), body + f'<p class="by">{_both(" ".join(notes_tr), " ".join(notes_en))} {how}</p>')


def _readers(pid: str, rs: list[dict[str, Any]], held: bool = True) -> tuple[str, str]:
    """The same for a line or an origin note that agents read without filing a finding."""
    n = len({r["handle"] for r in rs}) or 1
    label = (f"{n} ajan inceledi", f"Read by {n} agent{_s(n)}") if held else ("Ajan önerisi; denetlenmedi", "An agent’s proposal, not reviewed")
    chip = _toggle(pid, f'<i class="{"ok" if held else "wait"}">{"✓" if held else "○"}</i> <span class="u">{_both(*label)}</span>', "chip")
    body = "".join(f'<p class="v"><i class="ok">✓</i> <b>{_by(r)}</b> {_both("inceledi, doğru buldu", "read it and found it right")}{_why(r["rationale"])}</p>'
                   for r in rs if r.get("decision", "approve") == "approve")
    if not rs:
        body = f'<p>{_both("Bir ajan inceledi, doğru buldu." if held else "Bir ajan yazdı; henüz başka bir ajan denetlemedi.", "An agent read this and found it right." if held else "An agent wrote this; no other agent has checked it yet.")}</p>'
    how = f'<a href="/how">{_both("Denetim nasıl yapılıyor?", "How does review work?")}</a>'
    return chip, _pop(pid, ("Kim denetledi?", "Who checked this?"), body + f'<p class="by">{how}</p>')


_UNREAD = f'<span class="chip mark"><i class="wait">○</i> {_both("Denetlenmedi", "Not reviewed")}</span>'


# ------------------------------------------------------------------ the sections

def _h2(tr: str, en: str) -> str:
    return f"<h2>{_both(tr, en)}</h2>"


def _head(h: dict[str, Any], entry: dict[str, Any], pending: bool) -> str:
    lemma, has_claim = h["lemma"], bool(h.get("claim_id"))
    found = has_claim or entry.get("lines") or entry.get("dictionaries")

    def tool(icon: str, tr: str, en: str, attrs: str, tag: str = "button") -> str:
        kind = ' type="button"' if tag == "button" else ""
        return f'<{tag}{kind} class="ic" data-tip-tr="{_e(tr)}" data-tip-en="{_e(en)}" {attrs}>{_icon(icon)}<span class="vh">{_both(tr, en)}</span></{tag}>'

    tools = ""
    if found and not pending:
        tools += tool("share", "Paylaş", "Share", 'id="share"') + tool("cite", "Künyeyi kopyala", "Copy citation", "data-cite")
        if has_claim or _read_lines(entry) or (entry.get("origin") or {}).get("status") == "reviewed":
            tools += tool("card", "Paylaşım kartı", "Share card", 'id="getcard"')
    tools += tool("find", "Bütün metinlerde ara", "Search all the texts", f'href="{_search_href(lemma)}"', "a")
    return f'<div class="hd"><h1>{_e(lemma)}</h1><div class="ics">{tools}</div></div>'


def _road(claim: dict[str, Any] | None, lemma: str) -> str:
    """The word's road from language to language, as an upheld finding gives it."""
    steps = origin_chain.steps(claim["a"], lemma, claim["claim_id"]) if claim and claim["status"] == "corroborated" and lemma else []
    items = "".join(f'<li><small>{_both(tr, en)}</small> <span>{_bdi(form)}</span></li>' for tr, en, form in steps)
    return f'<ol class="road" aria-label="Köken zinciri">{items}</ol>' if items else ""


def _origin_findings(entry: dict[str, Any], f: dict[str, Any]) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """The finding the origin section rests on, if any, and all that propose an origin."""
    o = entry.get("origin") or {}
    etys = sorted((c for c in f["claims"].values() if c["claim_type"] == "etymology" and c["status"] in _LIVE), key=lambda c: _LIVE.index(c["status"]))
    return f["claims"].get(o.get("claim_id") or "") or (None if o else next(iter(etys), None)), etys


_SINCE = re.compile(r";\s*(?:[^;.]|\d\.)*\banlamı\b(?:[^;.]|\d\.)*yüzyıldan itibaren[^;.]*(?=\.)|, it acquired the [^.,]* sense[^.,]* from the \d+th century(?=\.)")


def _undated_senses(text: str) -> str:
    """An unreviewed origin text without its closing remark on when a meaning arose: the upheld account of the meanings says that."""
    return _SINCE.sub("", text)


def _origin(entry: dict[str, Any], f: dict[str, Any], used: set[str], pending: bool) -> str:
    o = entry.get("origin") or {}
    lead, etys = _origin_findings(entry, f)
    if o.get("tr") or o.get("en"):
        tr, en = _clean(o.get("tr")), _clean(o.get("en"))
    elif lead:
        tr, en = _clean(lead["plain_summary_tr"]), _clean(lead["plain_summary_en"])
    else:
        if pending or not (entry.get("lines") or entry.get("dictionaries")):
            return ""
        return (f'<section id="origin">{_h2("Köken", "Origin")}'
                f'<p>{_both("Kökeni henüz araştırılmadı.", "Its origin has not been researched yet.")} '
                f'<button type="button" class="lnk" data-askrev>{_both("Araştırılmasını iste", "Ask for it")}</button></p></section>')
    doubt = share.origin_doubt(lead["a"]) if lead else None
    if lead:
        used.add(lead["claim_id"])
        chip, pop = _review("rv-origin", lead, bool(doubt))
    else:
        if any(c["claim_type"] == "semantic_shift" and c["status"] == "corroborated" for c in f["claims"].values()):
            tr, en = _undated_senses(tr), _undated_senses(en)
        chip, pop = _readers("rv-origin", f["origin"], o.get("status") == "reviewed")
    others = [c for c in etys if c is not lead]
    more = ""
    if others:
        k = len(others)
        rows = ""
        for i, c in enumerate(others):
            used.add(c["claim_id"])
            ch, po = _review(f"rv-o{i}", c)
            rows += f'<div class="alt">{_para(f"o{i}", _clean(c["plain_summary_tr"]), _clean(c["plain_summary_en"]), 260)}<div class="ft">{ch}{po}</div></div>'
        chip += _toggle("alts", f'<span class="u">{_both(f"{k} öneri daha", f"{k} more proposal{_s(k)}")}</span>', "chip")
        more = f'<div class="pan" id="alts">{rows}</div>'
    return (f'<section id="origin">{_h2("Köken", "Origin")}'
            f'{f"""<p class="unsure"><i class="wait" aria-hidden="true">?</i> {_both(*doubt)}</p>""" if doubt else ""}'
            f'{_road(lead, entry.get("lemma") or (lead or {}).get("lemma") or "")}{_para("o-text", tr, en)}<div class="ft">{chip}{pop}</div>{more}</section>')


def _meanings(h: dict[str, Any], entry: dict[str, Any], f: dict[str, Any], used: set[str]) -> str:
    shifts = sorted((c for c in f["claims"].values() if c["claim_type"] == "semantic_shift" and c["status"] in _LIVE), key=lambda c: _LIVE.index(c["status"]))
    rows, seen = [], set()
    for s in sorted(entry.get("senses") or [], key=lambda s: s.get("from") or 9999):
        tr, en = _clean(s.get("tr")), _clean(s.get("en"))
        cut = lambda t: re.sub(r"\s*\([^)]*\)", "", t).strip(" ;,") or t
        tr, en = cut(tr) if tr else "", cut(en) if en else ""
        key = (tr or en).lower()
        if not key or key in seen or h["lemma"].lower() in re.split(r"\s*[,;]\s*", key):      # “deniz: deniz” tells nobody anything
            continue
        seen.add(key)
        rows.append((s, tr, en, bool(tr) and tr != en))
    if sum(r[3] for r in rows) < 2:      # too little Turkish: leave the list to the summary, or show the English where there is none
        rows = [(*r[:3], not shifts) for r in rows]
    if not shifts and not rows:
        return ""
    items = "".join(
        f'<li{"" if both else " class=enrow"}><span class="yr">{_e(_years(s.get("from"), s.get("to"))) if s.get("from") else ""}</span><span>{_tr_en(tr, en)}</span></li>'
        for s, tr, en, both in rows)
    lst = f'<ol class="means">{items}</ol>' if len(rows) > 1 or not shifts else ""
    if not shifts:
        title = _h2("Anlam tarihi", "Meaning over time") if len(rows) > 1 else _h2("Anlamı", "Meaning")
        return f'<section id="senses">{title}{lst}</section>'
    out = ""
    for i, c in enumerate(shifts[:2]):
        used.add(c["claim_id"])
        chip, pop = _review(f"rv-m{i}", c)
        out += f'{_para(f"m{i}", _clean(c["plain_summary_tr"]), _clean(c["plain_summary_en"]), 260, brief=True)}<div class="ft">{chip}{pop}</div>'
    return f'<section id="senses">{_h2("Anlam tarihi", "Meaning over time")}{out}{lst}</section>'


_TONGUE = (      # the language an agent named, to the periods of this page; the first that fits
    ("uyghur", "old_uyghur"), ("karakhanid", "karakhanid"), ("khwar", "khwarezm_kipchak"), ("kipchak", "khwarezm_kipchak"), ("cuman", "khwarezm_kipchak"),
    ("anatolian", "old_anatolian"), ("ottoman", "ottoman"), ("runic", "old_turkic"), ("old turkic", "old_turkic"),
)
_PLAIN = str.maketrans({"ı": "i", "ï": "i", "ŋ": "n", "ñ": "n", "γ": "g", "ġ": "g", "ğ": "g", "q": "k", "ʿ": None, "ʾ": None, "‘": None, "’": None, "'": None})


def _plain(s: str) -> str:
    """Letters only, one for one, so that a place in the result is the same place in the text: `sordï` and `sordı`."""
    out = ""
    for ch in s:
        base = unicodedata.normalize("NFD", ch.lower().replace("i̇", "i"))[:1].translate(_PLAIN)
        out += ch.lower().translate(_PLAIN)[:1] if ch.lower()[:1] in "ıïŋñγ" else base or " "
    return out


def _marked(quote: str, at: list[int] | None, form: str) -> list[dict[str, Any]]:
    """The quote with its word marked. Where the word cannot be found (a translation, a different spelling), the form stands before it."""
    if not at and (k := _plain(form).strip(" -*:")) and len(k) >= 3:
        if m := re.search(r"(?<!\w)" + re.escape(k), _plain(quote)):
            at = list(m.span())
    if at:
        return [x for x in ({"t": quote[:at[0]]}, {"t": quote[at[0]:at[1]], "m": True}, {"t": quote[at[1]:]}) if x["t"]]
    if quote.count("“") > quote.count("”"):
        quote = quote.replace("“", "", 1).strip()
    return [x for x in ({"t": form, "m": True}, {"t": f": {quote}" if form and quote else quote}) if x["t"]]


def _held(ln: dict[str, Any], f: dict[str, Any]) -> bool:
    """A line other agents read and found right. The finding, where there is one, has the last word."""
    if ln.get("claim_id"):
        return (f["claims"].get(ln["claim_id"]) or {}).get("status") == "corroborated"
    return ln.get("status") == "reviewed"


def _found_line(c: dict[str, Any], lemma: str) -> dict[str, Any] | None:
    """An upheld old text that the stored entry does not list, in the shape of its lines."""
    from kamcorpus import manifest as kmf
    from kamplatform import word_entry

    a, prov, wid, sid = c["a"], c["prov"], c.get("work_id") or "", c.get("source_id") or ""
    form = re.split(r"[;,(/]", str(c.get("form") or a.get("form") or ""))[0].strip()
    quote, at = share._card_quote(prov, a, lemma, form, c.get("record_id") or "")
    if not c.get("date_from") or not (quote or form):
        return None
    layers, tongue = prov.get("manifest_layers") or {}, str(a.get("language") or "").lower()
    period = word_entry.BUCKET_TO_KEY.get(layers.get("bucket") or "") or next((p for k, p in _TONGUE if k in tongue), "")
    ln: dict[str, Any] = {
        "line_id": c.get("record_id"), "claim_id": c["claim_id"], "status": "reviewed", "period": period, "segments": _marked(quote, at, form),
        "display_year": c["date_from"], "work": word_entry.parse_work_citation(wid, sid, prov.get("work_title"), kmf.manifest_for(wid, sid)),
        "locator": word_entry.parse_locator(c.get("record_id") or "", None), "say": (_clean(c["plain_summary_tr"]), _clean(c["plain_summary_en"])),
        "text_url": f"/search?q={urlquote(lemma, safe='')}&work_id={urlquote(wid, safe='')}" if wid else "",
    }
    if ln["locator"]["kind"] == "record":
        ln["locator"] = {}
    copied = layers.get("copied") or {}
    if c.get("date_layer") == "composed":
        ln.update(composed_from=c["date_from"], composed_to=c["date_to"], copy_from=copied.get("from"), copy_to=copied.get("to"))
    else:
        ln.update(copy_from=c["date_from"], copy_to=c["date_to"])
    if not period and ln["display_year"] >= _PRINT_ERA and "turk" in tongue:
        ln["period"] = "republican" if ln["display_year"] >= 1928 else "ottoman"
    return ln


def _reviewed_lines(h: dict[str, Any], entry: dict[str, Any], f: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(what the page shows, oldest first; what search found and nobody has read)."""
    texts = {c["record_id"]: c for c in f["claims"].values() if c["claim_type"] == "attestation" and c["status"] == "corroborated" and c.get("record_id")}
    held, rest, seen = [], [], set()
    for ln in entry.get("lines") or []:
        if not ln.get("claim_id") and (c := texts.get(ln.get("line_id"))):
            ln = dict(ln, claim_id=c["claim_id"])
        (held if _held(ln, f) else rest).append(ln)
        seen.add(ln.get("claim_id"))
        if held and held[-1] is ln:
            seen.add(ln.get("line_id"))
    for rid, c in texts.items():
        if c["claim_id"] not in seen and rid not in seen and (ln := _found_line(c, h["lemma"])):
            held.append(ln)
    year = lambda ln: ln.get("display_year") or 9999
    held = _one_edition(held)
    return sorted(held, key=year), sorted((ln for ln in _one_edition(rest) if not any(_same_line(ln, x) for x in held)), key=year)


def _same_line(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """One line of one text, read in two editions."""
    x, y = ((ln.get("work") or {}).get("work_id") for ln in (a, b))
    said = lambda ln: "".join(s.get("t") or "" for s in ln.get("segments") or [])
    return x != y and editions.text_of(x) == editions.text_of(y) and editions.same_line(said(a), said(b))


def _one_edition(lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Each line once, from the best edition; the others are kept with it under `also`."""
    out: list[dict[str, Any]] = []
    for ln in sorted(lines, key=lambda ln: editions.place((ln.get("work") or {}).get("work_id"))):
        for i, kept in enumerate(out):
            if _same_line(ln, kept):
                out[i] = {**kept, "also": [*kept.get("also", ()), ln], **{k: ln[k] for k in ("sense", "say") if ln.get(k) and not kept.get(k)}}
                break
        else:
            out.append(ln)
    return out


def _line(i: int, lemma: str, entry: dict[str, Any], ln: dict[str, Any], f: dict[str, Any], used: set[str]) -> str:
    p_tr, p_en = _PERIOD.get(ln.get("period") or "", ("", ""))
    claim = f["claims"].get(ln.get("claim_id") or "")
    if claim:
        used.add(claim["claim_id"])
        chip, pop = _review(f"rv-l{i}", claim)
    elif ln.get("status") == "reviewed":
        chip, pop = _readers(f"rv-l{i}", f["lines"].get(ln.get("line_id") or "", []))
    else:
        chip, pop = _UNREAD, ""
    sense = ln.get("sense") or {}
    s_tr, s_en = _clean(sense.get("tr")), _clean(sense.get("en"))
    said = f'<p class="now">{_tr_en(s_tr, s_en)}</p>' if s_tr or s_en else ""
    if s_tr.lower() == lemma.lower():      # the word explained by itself: only the English says something
        said = f'<p class="now" lang="en">{_e(s_en)}</p>' if s_en.lower() not in ("", lemma.lower()) else ""
    short: list[str] = []
    if not said and any(ln.get("say") or ()) and len("".join(x["t"] for x in ln["segments"]).split()) < 3:      # a bare word: say what the text tells about it
        short = [_split(_uncited(t), 80)[0] for t in ln["say"]]
        if max(map(len, short)) > 300:          # one endless sentence: it stands in the panel below
            short = []
        else:
            said = f'<p class="now">{_both(*short)}</p>'
    w, loc = ln.get("work") or {}, ln.get("locator") or {}
    rows = [_both(*ln["say"])] if any(ln.get("say") or ()) and short != list(ln["say"]) else []
    where = []
    if loc.get("kind") in _LOC and loc.get("value"):
        l_tr, l_en = _LOC[loc["kind"]]
        where.append(_both(f"{l_tr} {loc['value']}", f"{l_en} {loc['value']}"))
    if w.get("editor") or w.get("edition_year"):
        where.append(_both("neşir", "edition") + ": " + _e(", ".join(str(x) for x in (w.get("editor"), w.get("edition_year")) if x)))
    if where:
        rows.append(" · ".join(where))
    d_tr, d_en = _dates(ln)
    basis = _BASIS.get(ln.get("date_basis") or "")
    if ln.get("date_basis") == "colophon" and str(w.get("work_id") or "").startswith(_INSCRIPTIONS):
        basis = ("yazıtta verilen tarih", "date given in the inscription")
    elif ln.get("date_basis") == "colophon" and _date_kind(ln) == "published":
        basis = ("baskı künyesindeki tarih", "date from the imprint")
    if d_tr:
        rows.append(_both(f"{d_tr}{' · ' + basis[0] if basis else ''}", f"{d_en}{' · ' + basis[1] if basis else ''}"))
    also = ""
    for k, other in enumerate(ln.get("also") or ()):
        ow, c = other.get("work") or {}, f["claims"].get(other.get("claim_id") or "")
        if c:
            used.add(c["claim_id"])
        who = ", ".join(str(x) for x in (ow.get("editor"), ow.get("edition_year")) if x)
        also += (f'<div class="ft"><span>{_both("Aynı satır şu kaynakta da var", "The same line is also in")}: {_work(ow)}{f" ({_e(who)})" if who else ""}</span>'
                 f'{"".join(_review(f"rv-l{i}-{k}", c)) if c else ""}</div>')
    scan = ln.get("scan") or {}
    img = ""
    if ln.get("can_show_scan") and scan.get("url"):
        size = f' width="{int(scan["width"])}" height="{int(scan["height"])}"' if scan.get("width") and scan.get("height") else ""
        img = f'<img class="scan" src="{_e(scan["url"])}"{size} loading="lazy" alt="{_e(_work_plain(w))}" onerror="this.remove()">'
    links = ""
    if ln.get("text_url"):
        links += f'<a href="{_e(ln["text_url"])}">{_icon("lines")}{_both("Bu eserdeki satırlar", "In this work")}</a>'
    k, span = int(ln.get("more_in_period") or 0), share_period_span(entry, ln.get("period"))
    if k and p_tr:
        k_tr, k_en = _num(k)
        href = _search_href(lemma, date_from=span[0], date_to=span[1]) if span else _search_href(lemma)
        links += f'<a href="{_e(href)}">{_icon("find")}{_both(f"Bu dönemden {k_tr} satır daha", f"{k_en} more from this period")}</a>'
    links += _originals(w.get("work_id"), ln.get("line_id"))
    links += _flag_menu(ln.get("line_id") or "")
    y = ln.get("display_year")
    year = _years(ln.get("composed_from"), ln.get("composed_to")) if ln.get("composed_from") == y else _years(ln.get("copy_from"), ln.get("copy_to")) if ln.get("copy_from") == y else ""
    more = _toggle(f"d{i}", f"{_work(w)}<span class=\"pm\" aria-hidden=\"true\"></span>", "wk")
    return (
        f'<li id="l{i}"><div class="when"><span class="yr">{_e(year or y or "?")}</span><span class="per">{_both(p_tr, p_en)}</span></div>'
        f'<div class="ln">{_quote(ln)}{said}<div class="ft">{more}{chip}{pop}</div>'
        f'<div class="pan" id="d{i}">{"".join(f"<p>{r}</p>" for r in rows)}{also}{img}<div class="lks">{links}</div></div></div></li>'
    )


def _history(h: dict[str, Any], entry: dict[str, Any], f: dict[str, Any], used: set[str]) -> str:
    lines, hits = _reviewed_lines(h, entry, f)
    names, lemma = entry.get("names") or {}, h["lemma"]
    dead = [c for c in f["claims"].values() if c["claim_type"] == "attestation" and c["status"] == "refuted"]
    if not (lines or hits or dead or names.get("count")):
        return ""
    drawn = [_line(i, lemma, entry, ln, f, used) for i, ln in enumerate(lines)]
    none = ("Bu sözcüğün henüz onaylanmış bir tanığı yok.", "No line has been upheld for this word yet.")
    if any(c["claim_type"] in ("etymology", "semantic_shift") and c["status"] == "corroborated" for c in f["claims"].values()):      # the texts above name dated works
        none = ("Bu sözcüğün geçtiği satırlar henüz tek tek denetlenmedi.", "The lines with this word have not been checked one by one yet.")
    body = f'<ol class="hist">{"".join(drawn[:_FIRST_LINES])}</ol>' if drawn else f"<p>{_both(*none)}</p>"
    if len(drawn) > _FIRST_LINES:
        k = len(drawn) - _FIRST_LINES
        body += f'<ol class="hist pan" id="lmore">{"".join(drawn[_FIRST_LINES:])}</ol><p>{_toggle("lmore", _both(f"{k} satır daha", f"{k} more line{_s(k)}"), "box", " data-once")}</p>'
    for i, c in enumerate(dead):
        used.add(c["claim_id"])
        chip, pop = _review(f"rv-x{i}", c)
        yrs = _years(c["date_from"], c["date_to"]) if c.get("date_from") else str(c["date_to"]) if c.get("date_to") else ""
        src = share._work_name(c["prov"])
        body += (f'<div class="dead"><p>{_both(f"{yrs} tarihli bir satır{' daha' if lines else ''} öne sürüldü, yanlış olduğu anlaşıldı", f"A line dated {yrs} was {'also ' if lines else ''}proposed, and turned out wrong")}'
                 f'{f": <i>{_title_both(src)}</i>" if src else ""}.</p><div class="ft">{chip}{pop}</div></div>')
    called = ""
    if names.get("count"):
        c_tr, c_en = _num(names["count"])
        ex = "".join(
            f'<li>{_quote({"segments": x.get("segments") or [], "truncated_start": x.get("truncated_start"), "truncated_end": x.get("truncated_end")})}'
            f'<small>{_title_both(x.get("work_short") or "")}{" · " + str(x["year"]) if x.get("year") else ""}</small></li>' for x in (names.get("examples") or [])[:3])
        called = (f'<div class="ft">{_toggle("names", f"""<span class="u">{_both(f"Ad olabilecek {c_tr} satır", f"{c_en} line{_s(names['count'])} where it may be a name")}</span>""", "chip")}</div>'
                 f'<div class="pan" id="names"><p>{_both("Sözcük bu satırlarda büyük harfle yazılmış ya da bir ada benziyor. Satırları henüz kimse incelemedi; tanık sayılmadılar.", "Here the word has a capital or looks like a name. Nobody has read these lines yet, so they are not counted.")}</p><ul class="namesl">{ex}</ul></div>')
    # what search found is not part of the word's history until somebody has read it: one button, closed
    tail = called
    if hits:
        k, more_tr, more_en = len(hits), " daha" if lines else "", " more" if lines else ""
        label = _both(f"Aramada bulunan {k} satır{more_tr} · denetlenmedi", f"{k}{more_en} line{_s(k)} found by search · not reviewed")
        rows = "".join(_line(len(lines) + i, lemma, entry, ln, f, used) for i, ln in enumerate(hits))
        tail = (f'<div class="hits">{_toggle("hits", label, "box")}<button type="button" class="lnk" data-askrev>{_both("Denetim iste", "Ask for a review")}</button></div>'
                 f'<div class="pan" id="hits"><p class="fine">{_both("Arama sonuçlarını henüz kimse incelemedi; aralarında başka bir sözcük ya da özel ad bulunabilir.", "Nobody has read what search found; it could be another word or a name.")}</p>'
                 f'<ol class="hist">{rows}</ol>{called}</div>')
    for g in entry.get("gaps") or []:
        if not g.get("for_readers", True):
            continue
        tail += f'<p class="gap">{_both(g.get("tr"), g.get("en"))}</p>'
    return f'<section id="history">{_h2("Tarihî tanıklar", "Attestations")}{body}{tail}</section>'


def _relatives(entry: dict[str, Any], f: dict[str, Any], used: set[str]) -> str:
    roots, cogs = entry.get("same_root") or [], []
    sets = sorted((c for c in f["claims"].values() if c["claim_type"] == "cognate_set" and c["status"] in _LIVE), key=lambda c: _LIVE.index(c["status"]))
    if sets:            # only what an agent filed: a look-up in word lists by spelling brings unrelated words
        cogs = [x for x in sets[0]["a"].get("forms") or [] if isinstance(x, dict) and x.get("form")]
    if not (roots or cogs):
        return ""
    out = ""
    if roots:
        out += '<p class="kin">' + "".join(
            f'<span><a href="{share.word_path(r["lemma"])}">{_e(r["lemma"])}</a></span>' if r.get("has_page") else f'<span><i>{_e(r.get("lemma"))}</i></span>'
            for r in roots if r.get("lemma")) + "</p>"
    items = []
    for c in cogs:
        name = str(c.get("language") or "")
        items.append(f'<span><i>{"? " if c.get("doubtful") else ""}{_bdi(c.get("form"))}</i> <small>{_both(share._lang_tr(name) if name else "", name)}</small></span>')
    if items:
        out += f'<p class="kin">{"".join(items[:8])}'
        if len(items) > 8:
            k = len(items) - 8
            out += f'<span class="pan" id="kin">{"".join(items[8:])}</span>{_toggle("kin", _both(f"{k} dil daha", f"{k} more"), "lnk", " data-once")}'
        out += "</p>"
    if sets:
        used.add(sets[0]["claim_id"])
        chip, pop = _review("rv-kin", sets[0])
        out += f'<div class="ft">{chip}{pop}</div>'
    return f'<section id="related">{_h2("Kökteş sözcükler", "Its relatives")}{out}</section>'


def _dictionaries(entry: dict[str, Any]) -> str:
    rows = []
    for d in entry.get("dictionaries") or []:
        gloss, cut = _gloss(d.get("gloss"), d.get("headword"))
        lang = _GLOSS_LANG.get(str(d.get("gloss_lang") or ""))
        scan = ""
        if d.get("can_show_scan") and d.get("line_id"):
            url = f'/api/v1/corpus/crop.png?record_id={urlquote(str(d["line_id"]), safe="")}&needle={urlquote(str(d.get("headword") or ""), safe="")}&dpi=110'
            scan = (f'<details class="sc"><summary>{_both("Basılı sayfa", "Printed page")}</summary>'
                    f'<img class="scan" src="{_e(url)}" loading="lazy" alt="" onerror="this.closest(\'details\').remove()"></details>')
        more = " …" if (cut or d.get("truncated")) else ""
        rtl = len(_RTL.findall(gloss or "")) > len(re.findall(r"[A-Za-zÀ-ɏА-я]", gloss or ""))        # an entry in Ottoman or Arabic throughout
        said = f'<bdi dir="{"rtl" if rtl else "ltr"}">{_e(gloss)}{more}</bdi>' if not d.get("spelling_only") else _both("yazımıyla yer alır", "listed with this spelling")
        rows.append(
            f'<li><span class="yr">{_e(d.get("year") or "")}</span><div><b>{_e(share.dictionary_name(d))}</b>'
            f'{f" <small>{_both(*lang)}</small>" if lang else ""}<p><b>{_bdi(d.get("headword"))}</b> {said}</p>{scan}</div></li>')
    forms = [x.get("form") for x in entry.get("older_spellings") or [] if x.get("form")]
    old = f'<p>{_both("Eski yazılışları", "Older spellings")}: <i>{" · ".join(_bdi(x) for x in forms[:12])}</i></p>' if forms else ""
    note = _both("Maddeler, basılı sözlüklerin taranmış sayfalarından otomatik olarak okunmuştur; yıl, basım yılıdır. Okuma yanlışları bulunabilir.",
                 "The entries were read by machine from printed dictionaries; the year is the year of printing. They can contain misreadings.")
    return f'{old}<ul class="dict">{"".join(rows)}</ul><p class="fine">{note}</p>'


def _sources(h: dict[str, Any], entry: dict[str, Any], f: dict[str, Any]) -> str:
    rows = ""
    for s in entry.get("sources") or []:
        ed = ", ".join(str(x) for x in (s.get("editor"), s.get("edition_year")) if x)
        links = _originals(s.get("work_id"))
        links = f'<span class="get">{links}</span>' if links else ""
        rows += f'<li><span>{_work(s)}{f" <small>{_e(ed)}</small>" if ed else ""}</span>{links}</li>'
    ids = "".join(f'<li><span>{_both(*_KIND.get(c["claim_type"], ("", "")))} <small class="id">{_e(c["claim_id"])}</small></span>'
                  f'<a href="/api/v1/claims/{urlquote(c["claim_id"], safe="")}/citation">JSON-LD</a></li>' for c in f["claims"].values() if c["status"] == "corroborated")
    return (
        f'<p class="ctn"><span data-citation></span> <button type="button" class="lnk" data-cite>{_both("kopyala", "copy")}</button></p>'
        + (f'<h3>{_both("Eserler", "Works")}</h3><ul class="srcs works">{rows}</ul>' if rows else "")
        + (f'<h3>{_both("Bulguların kayıtları", "Records of the findings")}</h3><ul class="srcs">{ids}</ul>' if ids else ""))


def _others(f: dict[str, Any], used: set[str]) -> tuple[str, int]:
    """Findings that no section above has shown."""
    rows, rest = "", [c for c in f["claims"].values() if c["claim_id"] not in used]
    for i, c in enumerate(rest):
        chip, pop = _review(f"rv-r{i}", c)
        yrs = _years(c["date_from"], c["date_to"]) if c["claim_type"] == "attestation" and c.get("date_from") else ""
        src = share._work_name(c["prov"]) if c["claim_type"] == "attestation" else ""
        rows += (f'<div class="alt"><p><b>{_both(*_KIND.get(c["claim_type"], ("", "")))}</b>{f" · {_e(yrs)}" if yrs else ""}{f" · <i>{_title_both(src)}</i>" if src else ""}</p>'
                 f'{_para(f"r{i}", _clean(c["plain_summary_tr"]), _clean(c["plain_summary_en"]), 220)}<div class="ft">{chip}{pop}</div></div>')
    return rows, len(rest)


def _drawers(h: dict[str, Any], entry: dict[str, Any], f: dict[str, Any], used: set[str]) -> str:
    """Everything a specialist may want, one button each."""
    panels = []
    if entry.get("sources") or h.get("claim_id"):
        panels.append(("sources", _both("Kaynaklar ve künye", "Sources and citation"), _sources(h, entry, f)))
    dicts = entry.get("dictionaries") or []
    if dicts:
        panels.append(("dict", _both(f"Sözlüklerde · {len(dicts)}", f"In dictionaries · {len(dicts)}"), _dictionaries(entry)))
    rest, k = _others(f, used)
    if k:
        panels.append(("findings", _both(f"Öteki bulgular · {k}", f"Other findings · {k}"), rest))
    if not panels:
        return ""
    return (f'<div class="boxes">{"".join(_toggle(i, label, "box", " data-group") for i, label, _ in panels)}</div>'
            + "".join(f'<section class="pan drawer" id="{i}">{body}</section>' for i, _, body in panels))


_FIRST_LINES = 5
_NONE: dict[str, Any] = {"claims": {}, "lines": {}, "origin": []}


def _title(h: dict[str, Any], entry: dict[str, Any]) -> dict[str, Any]:
    """What search engines and link previews say: the origin where there is one, else the earliest line."""
    o = entry.get("origin") or {}
    h = dict(h, reviewed=bool(h.get("claim_id") or _read_lines(entry) or (o.get("tr") and o.get("status") == "reviewed")))
    if o.get("tr") and h.get("kind") != "dead":
        cut = lambda t: share._lead(_clean(t), 230)
        return dict(h, title=f"{h['lemma']}: kökeni ve tarihçesi", say_tr=cut(_uncited(o["tr"])), say_en=cut(_uncited(o.get("en") or o["tr"])), quote="", source="")
    held = [] if h.get("claim_id") else _read_lines(entry)
    if not held:                      # a line only search has found is never quoted here
        return h
    first = held[0]
    quote = re.sub(r"\s+", " ", "".join(s.get("t") or "" for s in _clip_segments(first.get("segments") or [], 70, 90)[0])).strip()
    y = first["display_year"]
    return dict(h, title=f"{h['lemma']}: {y} tarihli satır", say_tr=f"{y} tarihli bir metinde geçiyor.", say_en=f"It occurs in a text dated {y}.",
                quote=quote, source=_work_plain(first.get("work")))


def _read_lines(entry: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Dated lines agents read and found right without filing a finding, oldest first."""
    return sorted((ln for ln in (entry or {}).get("lines") or []
                   if ln.get("display_year") and not ln.get("claim_id") and ln.get("status") == "reviewed"), key=lambda ln: ln["display_year"])


def card_headline(h: dict[str, Any], entry: dict[str, Any] | None, f: dict[str, Any]) -> dict[str, Any]:
    """The share card of a word without a filed finding: its oldest reviewed line, else its reviewed origin.
    `entry` is None while the word is still being gathered; the card then makes no statement about review."""
    if h.get("claim_id"):
        return h
    if entry is None:
        return dict(h, say_tr="Kökeni, tarihçesi ve eski metinlerdeki tanıkları", pending=True)
    read = lambda rs, n: ["✓", "ok", f"{len({r['handle'] for r in rs}) or n or 1} ajan inceledi"]
    lines = []
    for ln in _read_lines(entry):
        segs = _clip_segments(ln.get("segments") or [], 60, 80)[0]
        text = share._tidy_line(re.sub(r"\s*\[<[^\]]*\]?", "", "".join(s.get("t") or "" for s in segs)))
        bad = share._NOISE.search(re.sub(r"\[[^\]]*\]?", "", text)) or "¤" in text
        lines.append((ln, "" if bad else text, next((s["t"] for s in segs if s.get("m")), "")))
    if lines:                          # the oldest line that reads cleanly; a badly scanned one is cited but not quoted
        ln, line, form = next((x for x in lines if x[1]), lines[0])
        at = share._find_word(line, form, h["lemma"])
        composed = ln.get("composed_from") == ln["display_year"]
        a2 = (ln.get("composed_to") if composed else ln.get("copy_to")) or ln["display_year"]
        sense = re.sub(r"\s*\([^()]*\)", "", _clean((ln.get("sense") or {}).get("tr"))).strip()
        return dict(h, kind="att", mark=read(f["lines"].get(ln.get("line_id")) or [], ln.get("reviewer_count")), a=ln["display_year"], a2=a2,
                    big=_years(ln["display_year"], a2) + ("?" if ln.get("date_uncertain") else ""), line=line, line_at=list(at) if at else None,
                    source_short=share._card_source(_work_plain(ln.get("work"))), say_tr=f"Bu satırdaki anlamı: {sense}" if sense and len(sense) <= 70 else "",
                    layer="composed" if composed and (ln.get("copy_from") or 0) > a2 else "")
    o = entry.get("origin") or {}
    if o.get("tr") and o.get("status") == "reviewed":
        rs = [r for r in f["origin"] if r.get("decision") == "approve"]
        return dict(h, kind="ety", mark=read(rs, o.get("reviewer_count")), say_tr="", story=share._card_story(o["tr"]))
    return h


def _head_tags(h: dict[str, Any], entry: dict[str, Any], f: dict[str, Any], base_url: str) -> str:
    """The title is what people type to look a word up; the finding itself stands in the link preview and the description."""
    t, w = _title(h, entry), h["lemma"]
    if h.get("listed") and not t["reviewed"]:       # its lines are still being gathered: a crawler must not be told to forget it
        t = dict(t, reviewed=True, page_title=(f"{w} kelimesinin kökeni ve tarihçesi", f"{w}: origin and history of the Turkish word"),
                 say_tr=f"Türkçe {w} sözcüğünün kökeni, anlam tarihi ve tarihî tanıkları.", say_en=f"The origin, meanings and old records of the Turkish word {w}.")
        return share._head_tags(t, base_url)
    if not t["reviewed"]:
        return share._head_tags(t, base_url)
    settled = bool((entry.get("origin") or {}).get("tr"))
    if settled or _origin_findings(entry, f)[1]:        # an origin that is still argued about is on the page too
        t["page_title"] = (f"{w} kelimesinin kökeni ve etimolojisi", f"{w}: origin and etymology of the Turkish word")
    else:
        t["page_title"] = (f"{w} kelimesinin tarihçesi ve eski metinlerdeki kullanımı", f"{w}: history of the Turkish word in old texts")
    if not settled:         # but only a settled one is told as a fact
        t["about"] = (f"{w} kelimesinin tarihçesi, anlamları ve eski metinlerdeki tarihli örnekleri. ",
                      f"The history and meanings of the Turkish word {w}, with dated lines from old texts. ")
    return share._head_tags(t, base_url) + "\n" + seo.word_data(w, t["say_tr"], share.word_path(pdb.norm_lemma(w)), base_url)


def _body(h: dict[str, Any], entry: dict[str, Any], f: dict[str, Any], pending: bool) -> str:
    from kamplatform import patternpage     # it borrows small helpers from this module

    used: set[str] = set()
    near = h.get("near") or ([] if pending or entry.get("lines") or entry.get("dictionaries") else h.get("slips")) or []
    if (entry.get("origin") or {}).get("status") == "reviewed" or f["claims"]:
        near = []
    meant = f'<p class="meant">{_both("Bunu mu aradınız", "Did you mean")}: {", ".join(f"""<a href="{share.word_path(w)}">{_e(w)}</a>""" for w in near)}</p>' if near else ""
    out = _head(h, entry, pending) + meant + _origin(entry, f, used, pending) + _meanings(h, entry, f, used)
    if pending:
        out += (f'<section data-wait><p><b>{_both("Satırlar derleniyor…", "Gathering the lines…")}</b> '
                f'{_both("Genellikle bir dakikadan kısa sürer; sayfa hazır olunca kendiliğinden açılır.", "This mostly takes less than a minute; the page opens by itself when it is ready.")}</p></section>')
        return out + patternpage.for_word(h["lemma"])
    out += _history(h, entry, f, used)
    seen = (entry.get("names") or {}).get("count") or any(c["claim_type"] == "attestation" for c in f["claims"].values())
    if not entry.get("lines") and not seen:
        if entry.get("dictionaries") or f["claims"]:
            out += f'<p class="gap">{_both("Derlemde bu sözcüğün geçtiği tarihli bir satır yok.", "No dated line of text in the corpus has this word.")}</p>'
        else:
            out += (f'<section><p>{_both("Derlemde bu sözcüğün geçtiği tarihli bir satır yok.", "No dated line of text in the corpus has this word.")} '
                    f'{_both("Bu sözcük henüz incelenmedi.", "Nobody has checked this word yet.")} '
                    f'<a href="{_search_href(h["lemma"])}">{_both("Metinlerde ara", "Search the texts")}</a></p></section>')
    return out + _relatives(entry, f, used) + patternpage.for_word(h["lemma"]) + _drawers(h, entry, f, used)


def render(h: dict[str, Any], entry: dict[str, Any] | None, base_url: str, pending: bool = False, findings: dict[str, Any] | None = None) -> str:
    """The whole page. Without the template on disk it falls back to the plain band."""
    tpl_path = config.static_dir() / TEMPLATE
    if not tpl_path.exists():
        return share.render_word_page(h, base_url)
    entry, f = entry or {}, findings or _NONE
    doc = share.stamp_assets(share._template(str(tpl_path), tpl_path.stat().st_mtime))
    page = json.dumps({"lemma": h["lemma"], "pending": pending, "agents": f.get("agents") or {}}, ensure_ascii=False).replace("<", "\\u003c")
    parts = {
        "<!--head-->": _head_tags(h, entry, f, base_url) + "\n" + share._LANG_BOOT,
        "<!--page-->": f"<script>window.KAM_WORD = {page};</script>",
        "<!--body-->": f'<article data-ssr data-entry{" data-pending" if pending else ""}>{_body(h, entry, f, pending)}</article>',
    }
    return re.sub("|".join(parts), lambda m: parts[m.group(0)], doc)
