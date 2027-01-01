"""What a search does for an agent before and after the corpus is asked: it understands short names of sources, looks for
a verb under the forms old texts have, shares an answer among several sources, and looks a word up everywhere at once."""
from __future__ import annotations

import functools
import re
import sqlite3
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from kamcorpus.phase2 import old_forms
from kamcorpus.phase2 import search as ksearch
from kamcorpus.phase2 import timeline as ktimeline
from kamplatform import corpus_bridge as bridge
from kamplatform import overlay

MAX_SCOPES = 8
Scope = tuple[str | None, str | None]           # (source, work)

# Short names whose letters do not lead to the source by themselves
_CALLED = {
    "tarama": ("yeni_tarama", "tarama_sozlugu"), "tarama_sozlugu": ("yeni_tarama", "tarama_sozlugu"),
    "tdk_tarama": ("yeni_tarama", "tarama_sozlugu"), "ts_tarama": ("yeni_tarama", "tarama_sozlugu"),
    "kamus_turki": ("archiveorg:kamusu-turki", "reocr_ia:kamusu_turki_1900"), "kamus_i_turki": ("archiveorg:kamusu-turki", "reocr_ia:kamusu_turki_1900"),
    "lane_lexicon": ("lane",), "vewt": ("reocr_ia:rasanen_vewt_1969",), "raesaenen": ("reocr_ia:rasanen_vewt_1969",),
    "kutadgu_bilig": ("ktb_kutadgu", "arat_kb"), "kutadgu": ("ktb_kutadgu", "arat_kb"),
}
_TOO_COMMON = {"kamus", "lugat", "turkish", "ottoman", "turkce", "divan"}      # alone these say nothing
_POINTERS = "wiktionary_refs:"                  # other people's references to a book, not the book


def _plain(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", unicodedata.normalize("NFKD", name.lower()).encode("ascii", "ignore").decode()).strip("_")


@functools.lru_cache(maxsize=512)
def places(name: str) -> tuple[str, ...]:
    """The sources or works an agent means by a name Kam does not have: 'sevortyan' is seven volumes. Empty if it is a guess."""
    sources, works = bridge._known_source_ids(), bridge._known_work_ids()
    if name in sources or name in works:
        return (name,)
    parts = name.split(":")
    for n in range(len(parts) - 1, 1, -1):              # the id of a record: its work
        if ":".join(parts[:n]) in works:
            return (":".join(parts[:n]),)
    said = _plain(parts[1] if len(parts) > 1 and parts[1] else parts[0])
    if said in _CALLED:
        return tuple(p for p in _CALLED[said] if p in sources or p in works)
    books = [w for w in sorted(works) if not w.startswith(_POINTERS)]
    words = said.split("_")
    for n in range(len(words), 0, -1):                  # rasanen_vewt_1970 -> rasanen_vewt -> rasanen
        stem = "_".join(words[:n])
        if len(stem) < 5 or stem in _TOO_COMMON:
            break
        found = [s for s in sorted(sources) if _plain(s) == stem or _plain(s).startswith(stem + "_")]
        found = found or [w for w in books if re.match(rf"{re.escape(stem)}(?:_|\d|$|(?<=\d)[a-z]+$)", _plain(w.split(":", 1)[-1]))]
        if found:
            return tuple(found) if len(found) <= MAX_SCOPES else ()
    if len(parts) > 1 and parts[0] in sources and sum(w.startswith(parts[0] + ":") for w in works) <= MAX_SCOPES:
        return (parts[0],)
    return ()


def scopes(source: Any, work: Any, exclude: Any = None) -> tuple[list[Scope], list[str]]:
    """Where to look, and a line for each name that was understood as something else. ValueError if a name means nothing."""
    from kamplatform.pattern_search import _as_list

    asked_s, asked_w, said = _as_list(source), _as_list(work), []
    bridge.check_scope(None, None, exclude)
    if not asked_s and not asked_w:
        return [(None, None)], []
    sources, works = bridge._known_source_ids(), bridge._known_work_ids()

    def meant(name: str, own: set[str]) -> tuple[str, ...]:
        if name in own:
            return (name,)
        found = places(name)
        if not found:
            bridge.check_scope(**{"source_id" if own is sources else "work_id": name})      # says what is near
        if found != (name,):
            said.append(f"'{name}' was read as {', '.join(found)}")
        return found

    in_s = list(dict.fromkeys(p for n in asked_s for p in meant(n, sources)))
    in_w = list(dict.fromkeys(p for n in asked_w for p in meant(n, works)))
    only_sources = [p for p in in_s if p in sources]
    out: list[Scope] = [(None, p) for p in in_s if p not in sources]
    if in_w:
        for p in in_w:
            holder = p.split(":", 1)[0]
            if p in works and (not only_sources or holder in only_sources or holder not in sources):
                out.append((None, p))
            elif p not in works and (not only_sources or p in only_sources):
                out.append((p, None))
        if not out:
            out = [(s, w) for s in only_sources for w in in_w if w in works]
    else:
        out += [(p, None) for p in only_sources]
    out = list(dict.fromkeys(out)) or [(None, None)]
    if len(out) > MAX_SCOPES:
        raise ValueError(f"at most {MAX_SCOPES} sources or works in one search")
    return out, said


# ---------------------------------------------------------------- verbs

def infinitive(word: str) -> str:
    """'yut-' as Turkish dictionaries list it: yutmak."""
    stem = word[:-1]
    last = re.findall(r"[aıouâûeiöüîäï]", stem.lower())
    return stem + ("mek" if last and last[-1] in "eiöüîä" else "mak")


def verbs(terms: list[str]) -> tuple[list[str], bool]:
    """(the terms with each stem 'yut-' as its infinitive beside it, whether there is a verb among them)"""
    out, any_verb = [], False
    for t in terms:
        if re.fullmatch(r"[^\W\d_]{2,}-", t):
            out += [infinitive(t), t]
            any_verb = True
        else:
            out.append(t)
            any_verb = any_verb or bool(re.fullmatch(r"[^\W\d_]{2,}m[ae]k", t))
    return list(dict.fromkeys(out)), any_verb


_CYRILLIC = {"a": "а", "b": "б", "c": "дж", "ç": "ч", "d": "д", "e": "е", "f": "ф", "g": "г", "ğ": "ғ", "h": "х", "ı": "ы", "i": "и",
             "j": "ж", "k": "к", "l": "л", "m": "м", "n": "н", "o": "о", "ö": "ö", "p": "п", "r": "р", "s": "с", "ş": "ш", "t": "т",
             "u": "у", "ü": "ÿ", "v": "в", "y": "й", "z": "з"}


def in_cyrillic(terms: list[str]) -> list[str]:
    """Sevortyan prints Turkic words in Cyrillic, verbs under their stem."""
    out = []
    for t in terms:
        stem = re.sub(r"(?:m[ae]k|-)$", "", t.lower()) if len(t) > 4 or t.endswith("-") else t.lower()
        if stem and all(c in _CYRILLIC for c in stem):
            out.append("".join(_CYRILLIC[c] for c in stem))
    return out


# ---------------------------------------------------------------- several sources, one answer

def name_of(scope: Scope) -> str:
    return scope[1] or scope[0] or "all texts"


def share_out(answers: list[dict[str, Any]], where: list[Scope], limit: int) -> dict[str, Any]:
    """One answer from several sources: each gives its best hit, then its second, until the answer is full. Sorting all by
    date and cutting would drop the dictionaries, which have no date."""
    picked, seen = [], set()
    shown = [0] * len(answers)
    for n in range(max((len(a["hits"]) for a in answers), default=0)):
        for i, a in enumerate(answers):
            if n < len(a["hits"]) and len(picked) < limit and a["hits"][n]["record_id"] not in seen:
                seen.add(a["hits"][n]["record_id"])
                picked.append(a["hits"][n])
                shown[i] += 1
    out = {**answers[0], "hits": sorted(picked, key=lambda h: (h.get("date_from") is None, h.get("date_from") or 0)),
           "total_returned": len(picked),
           "by_source": [{"where": name_of(w), "found": len(a["hits"]), "more": bool(a.get("more")), "shown": s}
                         for w, a, s in zip(where, answers, shown)]}
    for key in ("warnings", "ocr_coverage_warnings", "settled_facts", "ottoman_generated_variants", "old_form_suggestions"):
        both: list[Any] = []
        for a in answers:
            both += [x for x in a.get(key) or [] if x not in both]
        if both:
            out[key] = both
    out.pop("more", None)
    return out


def per_word(terms: list[str], hits: list[dict[str, Any]]) -> dict[str, int]:
    """How many of the lines shown have each of several alternative words (inflected forms count)."""
    texts = [ksearch.skeleton(" ".join(str(h.get(k) or "") for k in ("headword", "context", "entry_text"))) for h in hits]
    out = {}
    for t in terms:
        root = re.sub(r"(?:(?<=\w\w)m[ae]k|-)$", "", ksearch.skeleton(t.strip("=*")))
        out[t] = sum(bool(re.search(rf"(?<!\w){re.escape(root)}", x)) for x in texts)
    return out


_HOOKED = {"ş": "şšʃ", "ç": "çčʧ"}


def another_letter(word: str, hit: dict[str, Any]) -> bool:
    """The index writes ş as s and ç as c, so yaşlanmak also finds yaslanmak. True if the line tells the letters apart
    and every match in it has the plain one."""
    line = unicodedata.normalize("NFC", str(hit.get("context") or "")).lower()
    root = re.sub(r"(?<=\w\w)m[ae]k$|-$", "", word.lower())
    for letter, signs in _HOOKED.items():
        if letter not in root or not any(s in line for s in signs):
            continue
        found = [w for w in re.findall(r"\w+", line) if ksearch.skeleton(w).startswith(ksearch.skeleton(root))]
        if found and not any(s in w[:len(root) + 1] for w in found for s in signs):
            return True
    return False


# ---------------------------------------------------------------- one word, everywhere

_DICTIONARIES: tuple[tuple[str, Scope], ...] = (
    ("Tietze", ("tietze_tettl", None)), ("Clauson", ("clauson_edpt", None)), ("Kâşgarî", ("dlt_dankoff_kelly", None)),
    ("Boeschoten", ("boeschoten_emt", None)), ("Codex Cumanicus", ("gronbech_cc", None)), ("Wilkens", ("wilkens", None)),
    ("Doerfer", ("doerfer_tmen", None)), ("Tarama", ("yeni_tarama", None)),
    ("Toparlı, Kipchak", (None, "reocr_ia:toparli_kipcak_2007")), ("Räsänen", (None, "reocr_ia:rasanen_vewt_1969")),
)
_DONORS: tuple[tuple[str, Scope], ...] = (
    ("donor wordlists", ("kaikki_donor", None)), ("Steingass", ("steingass_tb", None)), ("Lane", ("lane", None)),
)
_SEVORTYAN = {**dict.fromkeys("аеиоуыöÿ", ("reocr_ia:sevortyan_estja1",)), "б": ("reocr_ia:sevortyan_estja2b",),
              **dict.fromkeys("вгд", ("reocr_ia:sevortyan_estja3",)), **dict.fromkeys("жй", ("reocr_ia:sevortyan_estja4zhj",)),
              "к": ("reocr_ia:sevortyan_estja5k", "open_chronicles:sevortyan_estja6"), **dict.fromkeys("лмнпс", ("open_chronicles:sevortyan_estja7",))}
_panel = ThreadPoolExecutor(6, thread_name_prefix="look-up")


def under(word: str) -> list[str]:
    """The headwords under which older dictionaries may have a word: germek, kermek; göz, köz."""
    low = word.lower()
    if re.fullmatch(r"\w{2,}m[ae]k", low):
        old = [r.old for r in old_forms.rows_for(low)]
        first = ktimeline._OGHUZ_INIT_DEVOICE.get(low[0])
        shapes = [infinitive(f) if f.endswith("-") else f for f in old if f.endswith("-") or re.search(r"m[ae]k$", f)]
        return list(dict.fromkeys([word, *shapes, *([first + low[1:]] if first and not bridge.is_loan(low) else [])]))
    return list(dict.fromkeys([word, *(f for f in bridge.older_shapes([word])[0] if not f.endswith("*"))]))[:10]


def long_vowels(words: list[str]) -> list[str]:
    """Clauson prints kö:z, ya:t-: two pieces to an index, so a word of one syllable is asked for that way as well."""
    out = []
    for w in words:
        stem = re.sub(r"(?<=\w\w)m[ae]k$", "", w)
        if one := re.fullmatch(r"([^\Waeıioöuü]*[aeıioöuü])([^\Waeıioöuü]+)", stem):
            out.append(f"{one[1]}:{one[2]}" + ("-" if stem != w else ""))
    return out


def headwords(record_ids: Any) -> dict[str, str]:
    ids, out = list(record_ids), {}
    for con in (bridge._ro_con(), overlay.connect(create=False)) if ids else ():
        if con is not None:
            try:
                out.update((r[0], r[1]) for r in con.execute(
                    f"SELECT record_id, headword FROM records WHERE headword IS NOT NULL AND record_id IN ({','.join('?' * len(ids))})", ids))
            finally:
                con.close()
    return out


def in_sevortyan(ask: list[str], common: dict[str, Any]) -> dict[str, Any]:
    """His volumes go by the first letter and are scans read page by page: the page with the word as a heading, or the one that has it most."""
    forms, pages = in_cyrillic(ask), {}
    for work in dict.fromkeys(w for f in forms for w in _SEVORTYAN.get(f[0], ())):
        letter = [f for f in forms if work in _SEVORTYAN.get(f[0], ())]
        both = letter + [f.replace("к", "қ") for f in letter if "к" in f]
        for h in bridge.search_corpus(both, work_id=work, limit=50, **common)["hits"] if work in bridge._known_work_ids() else ():
            text = bridge.get_record(h["record_id"], context_n=0, pcon=None, public_restricted=False) or {}
            page = re.sub(r"[\u0300-\u036f:]", "", " ".join(str(v) for v in (text.get("fields") or {}).values()))
            words = re.findall(r"\w+", page)
            heading = any(f.upper() in words for f in both) and page.count(". .") < 8      # the index at the end has every heading
            if count := sum(w.lower() in both for w in words):
                pages[h["record_id"]] = ((not heading, -count), h)
    best = sorted(pages.values(), key=lambda p: p[0])
    return {"name": "Sevortyan" + ("" if any(f[0] in _SEVORTYAN for f in forms) else " (Kam has no volume for this letter)"),
            "entry": False, "by_page": True, "hits": [h for _, h in best[:1 if best and not best[0][0][0] else 2]]}


def look_up(word: str, *, source_word: str | None = None, date_to: int | None = None, limit: int = 8,
            pcon: sqlite3.Connection | None = None, public_restricted: bool = True) -> dict[str, Any]:
    """The oldest lines of a word and what the historical dictionaries have under it, in one answer."""
    terms, _ = verbs([word])
    common = {"include_counts": False, "public_restricted": public_restricted}

    def entry(named: tuple[str, Scope], ask: list[str]) -> dict[str, Any]:
        name, (source, work) = named
        if source and source not in bridge._known_source_ids() or work and work not in bridge._known_work_ids():
            return {"name": name, "hits": [], "absent": True}
        if name == "Clauson":
            ask = [*ask, *long_vowels(ask)]
        hits = bridge.search_corpus(ask, source=source, work_id=work, limit=6, **common)["hits"]
        heads, rank = headwords(h["record_id"] for h in hits), ksearch.headword_ranker(ask)
        own = [h for h in hits if heads.get(h["record_id"]) and rank(heads[h["record_id"]]) <= 3]
        in_text = [h for h in hits if any(per_word(ask, [h]).values())]
        by_page = not any(heads.values())               # a scan read page by page has no headwords to look under
        return {"name": name, "entry": bool(own), "by_page": by_page, "hits": own[:2] or in_text[:1]}

    old = _panel.submit(bridge.search_corpus, terms, limit=(limit + 1) * (3 if re.search("[şç]", word) else 1), date_to=date_to, dated_only=True, historical=True,
                        set_translations_aside=True, **common)
    ask = under(terms[0])
    books = [_panel.submit(entry, d, ask) for d in _DICTIONARIES]
    books.insert(2, _panel.submit(in_sevortyan, ask, common))
    donors = [_panel.submit(entry, d, [source_word]) for d in _DONORS] if source_word else []
    lines = old.result()
    lines["hits"] = [h for h in lines["hits"] if not another_letter(word, h)]
    more = len(lines["hits"]) > limit
    lines["hits"] = lines["hits"][:limit]
    return {"word": word, "asked_as": ask, "lines": {**lines, "more": more}, "dictionaries": [b.result() for b in books],
            "donors": [d.result() for d in donors], "source_word": source_word}
