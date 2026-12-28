"""The public pages on language change: /language-change and /language-change/<id>, drawn on the server.

Readers see each entry as a diachronic process ("artzamanlı süreç"); the study file, the code and the API call it a pattern.

Presentation only. What a pattern says, which works it cites and what matches a filter all come from
kamplatform.etymology_patterns; Turkish for the text the study holds in English comes from kamplatform.pattern_text.
Rules: `quote_display` before `quote`; the year is that of the earliest
witness cited here, never a "first use"; `later_witness` is the "other witness"; date notes and notes stand beside the
example; dictionary support is kept apart from the texts.
"""
from __future__ import annotations

import json
import re
import unicodedata
from typing import Any
from urllib.parse import quote as urlquote
from urllib.parse import urlencode

from kamplatform import config, etymology_patterns, seo, share, wordpage
from kamplatform import pattern_text as txt

_e, _both = share._e, share._both
TEMPLATE = "patterns.html"

CATEGORY = {
    "sound_law": ("Ses değişmeleri", "Sound changes",
                  "Ses değişmeleri çoğunlukla düzenlidir: Aynı ses, benzer koşullarda pek çok sözcükte aynı yönde değişir. Bir sözcüğü eski metinlerde bulabilmek için önce eski biçimini bilmek gerekir.",
                  "One sound changed in the same way across many words. Without the older form, the old records stay hidden."),
    "word_formation": ("Sözcük yapımı", "Word formation",
                       "Türkçe yeni sözcükleri ekleme ve birleştirme yoluyla kurar.",
                       "Turkish builds new words with endings and by joining words."),
    "arabic_layer": ("Arapçadan", "From Arabic",
                     "Alıntı sözcükler Türkçenin ses düzenine uymuş, kimileri Türkçede yeni anlamlar kazanmıştır.",
                     "Borrowed words were fitted to Turkish sounds, and some took on a new meaning."),
    "persian_layer": ("Farsçadan", "From Persian",
                      "Farsça, kendi sözcüklerinin yanı sıra başka dillerin sözcüklerini de taşımıştır.",
                      "Persian brought its own words and carried words from other languages."),
    "greek_italian_layer": ("Rumca ve İtalyancadan", "From Greek and Italian",
                            "Deniz, bahçe, ev ve ticaret sözcükleri.", "Words for the sea, the garden, the house and trade."),
    "european_layer": ("Fransızca ve İngilizceden", "From French and English",
                       "19. yüzyıldan bu yana Türkçeye giren sözcükler.", "Words that have come in since the 19th century."),
    "neighbour_layer": ("Öteki dillerden", "From other languages",
                        "Ermenice, Slav dilleri, Macarca, Moğolca ve İpek Yolu dilleri.",
                        "Armenian, the Slavic languages, Hungarian, Mongolian and the languages of the Silk Road."),
    "language_reform": ("Dil devrimi", "The language reform",
                        "20. yüzyılda türetilen ya da yeniden canlandırılan sözcükler; tutunamayanlarla birlikte.",
                        "Words coined or brought back in the 20th century, including those that did not last."),
    "semantics_and_traps": ("Anlam değişmesi ve tuzaklar", "Semantic change and traps",
                            "Anlamı değişen sözcükler ile araştırmacıyı yanıltan benzerlikler.",
                            "Words that changed meaning, and look-alikes that mislead researchers."),
}
ERA = {
    "before-1300": ("1300’den önce", "Before 1300"), "1300-1499": ("1300–1499", "1300–1499"), "1500-1799": ("1500–1799", "1500–1799"),
    "1800-1927": ("1800–1927", "1800–1927"), "1928-1949": ("1928–1949", "1928–1949"), "1950-on": ("1950 ve sonrası", "1950 and later"),
}
# a process that touches only a few words stands after the broad ones: it follows the one named here
_AFTER = {"initial-b-to-v": "labial-disharmony"}
# language labels that the shared list does not know, or that need plainer words
_LANG = {
    "Old Turkic (runiform)": ("Eski Türkçe (runik harfli)", "Old Turkic (runiform)"), "Arabic via Persian": ("Farsça üzerinden Arapça", "Arabic via Persian"),
    "Turkish (reform)": ("Türkçe (dil devrimi)", "Turkish (language reform)"), "Turkic": ("Türkçe (ortak miras)", "Turkish (inherited)"),
    "Ottoman Turkish on Arabic roots": ("Arapça köklerle Osmanlı Türkçesi", "Ottoman Turkish on Arabic roots"),
    "Greek": ("Rumca / Yunanca", "Greek"), "German": ("Almanca", "German"), "South Slavic": ("Güney Slav dilleri", "South Slavic"), "Mongolic": ("Moğolca", "Mongolic"),
}
# the opening: one word for each layer, taken from the pattern that uses it
SPOTLIGHT = (
    ("old-nasals", "deniz", "Türkçe köken", "Inherited Turkish"), ("final-devoicing", "kitap", "Arapçadan", "From Arabic"),
    ("greek-s-prothesis", "iskele", "Rumcadan", "From Greek"), ("french-yon", "istasyon", "Fransızcadan", "From French"),
    ("failed-coinages", "uçak", "Dil devrimi; ilk önerildiğinde “havaalanı” demekti", "Language reform; first proposed for “airfield”"),
)
# patterns about meaning or fate: "old form → new form" would leave out the point, so their cards show the whole chain
_TRAPS = {"homographs", "editorial-layer-trap"}
# this example's spelling is also another, commoner word, and that is the one the word page is about
_OTHER_WORD = {("inner-asian", "uçmak")}
# witnesses held back until the study file is corrected: this entry is koyun "bosom", not "sheep" (which is dlt_tdk_dizin:dizin:kon:1)
_HELD = {("old-nasals", "koyun", "dlt_tdk_dizin:dizin:koyun:1")}
_CHAIN_CARDS = {"failed-coinages", "pre-reform-purism", "reform-revival", "introduction-formula"}


# ------------------------------------------------------------------ small pieces

def _arrows(s: str) -> str:
    return s.replace(" > ", " → ").replace("> ", "→ ")


def _ordered(patterns: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = list(patterns)
    for pid, before in _AFTER.items():
        ids = [p["id"] for p in out]
        if pid in ids and before in ids:
            moved = out.pop(ids.index(pid))
            out.insert([p["id"] for p in out].index(before) + 1, moved)
    return out


def _title(p: dict[str, Any], lang: str) -> tuple[str, str]:
    """A title and the examples it carries in brackets, which are set apart."""
    t = txt.quotes(txt.process_tr(p)[0] if lang == "tr" else p["title_en"])
    m = re.match(r"^(.*\S)\s+\(([^()]*(?:\([^()]*\)[^()]*)*)\)([:;].*)?$", t)
    main, ex = (m.group(1) + (m.group(3) or ""), m.group(2)) if m else (t, "")
    return _keep(_arrows(main)), _keep(_arrows(ex))


def _keep(s: str) -> str:
    """No line break between a suffix and its hyphen: `-hane, -dar`."""
    return re.sub(r"(?<![\w-])-(?=\w)", "-\u2060", s)


def _title_html(p: dict[str, Any]) -> str:
    (tr, tr_ex), (en, en_ex) = _title(p, "tr"), _title(p, "en")
    return _both(tr, en) + (f"<small>{_both(tr_ex, en_ex)}</small>" if tr_ex or en_ex else "")


def _tr_or_en(tr: str | None, en: str) -> str:
    """Both languages; where no Turkish exists yet, the English shows on the Turkish page too and is marked."""
    en = txt.quotes(en)
    if tr:
        return _both(tr, en)
    return f'<span class="en-only" lang="en">{_e(en)}</span><span lang="tr"><span class="entag" title="Metin İngilizce">EN</span></span>'


def _date(d: str) -> str:
    return _both(d.replace(" or later", " ya da sonrası"), d) if " or later" in d else _e(d)


def _qualifier(x: dict[str, Any], p: dict[str, Any]) -> str:
    """What the year is, in two or three words, for places too small for the whole date note."""
    if p["id"] == "homographs":
        return _both("başka bir sözcük", "a different word")
    note = str(x.get("date_note") or "")
    if not note or _is_counter(x):
        return ""
    if "poet" in note:
        return _both("şairin yaşadığı dönem", "the poet’s lifetime")
    if "sultan" in note:
        return _both("padişahın dönemi", "the sultan’s reign")
    if "is the date of the copy" in note or note.startswith("The first part of the manuscript"):
        return _both("nüsha yılı", "year of the copy")
    return ""                             # beside the name of a work, its own year needs no label


def _is_counter(x: dict[str, Any]) -> bool:
    """An example shown because its date is wrong: an editor's sentence inside an old text."""
    return str(x.get("note") or "").startswith("Counter-example")


def word_links(lemma: str) -> list[tuple[str, str | None]]:
    """(word as shown, its page). A verb stem leads to the infinitive, which is how Kam files verbs; an ending has no page."""
    out: list[tuple[str, str | None]] = []
    for w in lemma.split(" / "):
        w = w.strip()
        if w.startswith("-") or " " in w:
            out.append((w, None))
        elif w.endswith("-"):
            vowels = [c for c in w if c in "aıoueiöüâîû"]
            out.append((w, share.word_path(w[:-1] + ("mak" if vowels and vowels[-1] in "aıouâû" else "mek"))))
        else:
            out.append((w, share.word_path(w)))
    return out


def _record_href(record_id: str, find: str = "") -> str:
    return "/search?" + urlencode({"record": record_id, **({"find": find} if find else {})}, quote_via=urlquote)


def _record_link(record_id: str, find: str = "", tr: str = "Kaydı aç", en: str = "Open the record") -> str:
    return f'<a href="{_e(_record_href(record_id, find))}">{_both(tr, en)}</a>'


_FOLD = str.maketrans({"ı": "i", "ŋ": "n", "γ": "g", "q": "k", "x": "h", "ʿ": None, "ʾ": None, "ø": "o", "ė": "e", "ə": "e", "‘": None, "’": None, "'": None})


def _fold(s: str) -> str:
    s = unicodedata.normalize("NFD", s.replace("İ", "i").replace("I", "ı").lower().translate(_FOLD))
    return "".join(c for c in s if not unicodedata.combining(c)).translate(_FOLD).replace("w", "v").replace("nb", "mb")


# old spellings too far from the forms a chain names for the rule below to find them
_SPELLED = {
    "ver-": "Virdi", "öv-": "ögümez", "hangi": "kangı", "ırak": "yırak", "yıldız": "yulduz", "susa-": "suwsatayın", "hafta": "hefte",
    "hoca": "hâce-veş", "pabuç": "papuç", "uçmak": "Uçmaga",
    "güvercin": "kögercin", "abıhayat": "âb-ı hayât",
}


def _find_word(quote: str, x: dict[str, Any]) -> tuple[int, int] | None:
    """Where the example's word stands in its quote: the token that is, or begins with, one of the written forms the chain
    names. None when no form is found, and then nothing is marked."""
    if x.get("work_id", "").startswith("idrak_aldemir"):      # square brackets hold the modern editor's words
        quote = re.sub(r"\[[^\]]*\]", lambda m: " " * len(m.group(0)), quote)
    if (s := _SPELLED.get(x["lemma"])) and (m := re.search(rf"(?<!\w){re.escape(s)}(?!\w)", quote)):
        return m.start(), m.end()
    chain = re.sub(r'"[^"]*"', " ", x["origin_chain"])
    forms = [w for w in re.findall(r"[^\s,;:/()+>~]+", chain) if not re.search(r"\d", w)] 
    words = {txt_word for name in txt._LANGS for txt_word in name.lower().split()} | _CHAIN_WORDS
    keys = {_fold(f.strip("-–")) for f in forms if f.lower() not in words and not f.startswith("-")}
    keys |= {_fold(f.strip("-–")) for f in x["lemma"].split(" / ")}
    last = _fold(x["lemma"])
    keys |= {last[:-1] + {"t": "d", "p": "b", "c": "c", "k": "g"}[last[-1]]} if last[-1:] in ("t", "p", "k") else set()
    if " + " in x["origin_chain"]:      # the base alone (üç) is not the word it builds (üçgen)
        parts = [_fold(w.strip("-–")) for w in re.sub(r"\([^)]*\)", "", txt.split_chain(x["origin_chain"])[1]).split(" + ")]
        keys = {k for k in keys if k != parts[0]} | {"".join(parts)}
    keys = {k for k in keys if len(k) >= 2}
    best: tuple[int, int, int] | None = None
    for m in re.finditer(r"[^\s,;:.!?()\[\]“”\"«»<>—=|*]+", quote):
        tok = _fold(m.group(0).strip("-–"))
        for k in keys:
            if tok == k or (len(k) >= 3 and tok.startswith(k)):
                rank = (1000 if tok == k else 0) + len(k)
                if best is None or rank > best[0]:
                    best = (rank, m.start(), m.end())
    return best[1:] if best else None


# words of explanation inside a chain, which are never a form to look for
_CHAIN_WORDS = set("""plural of beside dialect and old with a an the two orders side by in one written directly or through not from under
influence for used listed proposed revived as modern form late later replaced printed new word claimed reform before nearly three centuries
emare remz belediye reisi tercüman mebus meclis école général misafir şahit umumî millî cihanşümul mesken müselles muallim müntehip
ḥayāt perhaps on coined root ideophone sound here also singular formation cf adds comes related codex slang name assembly court register""".split())


def _quote(x: dict[str, Any], base: dict[str, Any]) -> tuple[str, str]:
    """The quote as the edition prints it, with the word marked, and the marked word for the link to the record."""
    q = x.get("quote_display") or x["quote"]
    at = _find_word(q, base)
    if not at:
        return _e(q), ""
    return f"{_e(q[:at[0]])}<mark>{_e(q[at[0]:at[1]])}</mark>{_e(q[at[1]:])}", q[at[0]:at[1]]


def _work(work_id: str, works: dict[str, str]) -> str:
    t = works.get(work_id)
    return _both(txt.quotes(txt.work_tr(t)), txt.quotes(t)) if t else ""


def _pair(x: dict[str, Any], p: dict[str, Any], word: str = "") -> str:
    """`older form → word`, or nothing when the chain is not of that kind. `word` is the word already drawn, with its link."""
    if p["category"] == "semantics_and_traps" or p["id"] in _CHAIN_CARDS:
        return ""
    _, form = txt.split_chain(x["origin_chain"])
    if not form or form == x["lemma"]:
        return ""
    return f'<span class="pair"><i>{_e(txt.quotes(form))}</i><span class="ar" role="img" aria-label=">">→</span><b>{word or _e(x["lemma"])}</b></span>'


def _chain(x: dict[str, Any], pair: bool = False) -> str:
    """The word's path. Under a heading that already says `teñiz → deniz`, a path with nothing more to tell gives only its language."""
    tr = txt.chain_tr(x["origin_chain"], x["lemma"])
    form, steps = txt.quotes(txt.split_chain(x["origin_chain"])[1]), (tr or "").split(" → ")
    if pair and form and len(steps) == 2 and steps[1] in (x["lemma"], f"Türkçe {x['lemma']}") and steps[0].endswith(f" {form}"):
        tr = steps[0][: -len(form)].strip()
    return _tr_or_en(tr, x["origin_chain"])


def _year(x: dict[str, Any], p: dict[str, Any]) -> str:
    """The year, after the name of the work; with a word or two where it is not the year of that work."""
    q = _both("gerçek tarih değil", "not a real date") if _is_counter(x) else _qualifier(x, p)
    return f'<span class="y{" not" if _is_counter(x) else ""}">{_date(x["earliest_date"])}</span>{f" ({q})" if q else ""}'


def _source(x: dict[str, Any], p: dict[str, Any], works: dict[str, str]) -> str:
    """The work and the year, once: `İkramiyeli Gazete (1909)` already has it."""
    work, year = _work(x["work_id"], works), _year(x, p)
    return work if year == f'<span class="y">{_e(x["earliest_date"])}</span>' and f"({x['earliest_date']})" in work else f"{work} · {year}"


# ------------------------------------------------------------------ the page around both views

def _head(title_tr: str, title_en: str, desc_tr: str, desc_en: str, url: str, index: bool = True) -> str:
    tags = [
        f'<title data-t="{_e(title_tr)} · Kam" data-e="{_e(title_en)} · Kam">{_e(title_tr)} · Kam</title>',
        f'<meta name="description" data-t="{_e(desc_tr)}" data-e="{_e(desc_en)}">', f'<link rel="canonical" href="{_e(url)}">',
        '<meta property="og:type" content="article">', '<meta property="og:site_name" content="Kam">', '<meta property="og:locale" content="tr_TR">',
        '<meta property="og:locale:alternate" content="en_US">', f'<meta property="og:url" content="{_e(url)}">',
        f'<meta property="og:title" content="{_e(title_tr)}">', f'<meta property="og:description" content="{_e(desc_tr)}">', share.SITE_CARD,
    ]
    if not index:
        tags.append('<meta name="robots" content="noindex">')
    return "\n".join(tags) + "\n" + share._LANG_BOOT


def _page(head: str, band: str, main: str, one: bool = False) -> str:
    path = config.static_dir() / TEMPLATE
    doc = share.stamp_assets(share._template(str(path), path.stat().st_mtime))
    wrap = "wrap one" if one else "wrap"
    for slot, html in (("<!--head-->", head), ("<!--band-->", f'<div class="{wrap}" data-ssr>{band}</div>'), ("<!--main-->", f'<main class="{wrap}" data-ssr>{main}</main>')):
        doc = doc.replace(slot, html, 1)
    return doc


# ------------------------------------------------------------------ /patterns

def _spotlight(by_id: dict[str, Any], works: dict[str, str]) -> str:
    rows = ""
    for pid, lemma, tr, en in SPOTLIGHT:
        p = by_id.get(pid)
        x = next((x for x in p["examples"] if x["lemma"] == lemma), None) if p else None
        if not x:
            continue
        _, form = txt.split_chain(x["origin_chain"])
        older = f'<i>{_e(form)}</i><span class="ar" aria-hidden="true">→</span>' if form else ""
        at = sorted(p["examples"], key=lambda e: (e["date_from"], e["date_to"])).index(x)
        rows += (
            f'<li><a class="st" href="/language-change/{_e(pid)}#e{at}"><span><span class="pair">{older}<b>{_e(lemma)}</b></span><span class="lay">{_both(tr, en)}</span></span>'
            f'<span><span class="q">{_quote(x, x)[0]}</span><span class="src">{_source(x, p, works)}</span></span></a></li>'
        )
    return f'<ol class="strata">{rows}</ol>' if rows else ""


def _card(p: dict[str, Any], shown: bool) -> str:
    k = len(p["examples"])
    return (
        f'<article class="pat" data-id="{_e(p["id"])}"{"" if shown else " hidden"}><h3><a href="/language-change/{_e(p["id"])}">{_title_html(p)}</a></h3>'
        f'<p class="sum">{_both(txt.quotes(txt.process_tr(p)[1]), txt.quotes(p["summary_en"]))}</p>'
        f'<p class="more"><span class="vh">{_both(f"{k} örnek:", f"{k} example{wordpage._s(k)}:")} </span>{_e(", ".join(x["lemma"] for x in p["examples"]))}</p></article>'
    )


def _option(value: str, tr: str, en: str, chosen: str) -> str:
    return f'<option value="{_e(value)}" data-tr="{_e(tr)}" data-en="{_e(en)}"{" selected" if value == chosen else ""}>{_e(en)}</option>'


def _lang_label(name: str) -> tuple[str, str]:
    return _LANG.get(name) or (share._lang_tr(name), name)


def render_index(base_url: str, *, category: str = "", era: str = "", language: str = "", q: str = "") -> str:
    """The catalog. Every card is on the page; those outside the filter are hidden, so the filters work with or without scripts."""
    data = etymology_patterns.load()
    doc, patterns = data["doc"], _ordered(data["doc"]["patterns"])
    category, era = (category if category in CATEGORY else ""), (era if era in ERA else "")
    langs = {n.lower(): n for p in patterns for n in p["source_languages"] if n != "any"}
    language = langs.get(language.strip().lower(), "")
    q = q.strip()[:80]
    try:
        def _hits(words: str) -> set[str]:
            return {c["id"] for c in etymology_patterns.list_patterns(category=category or None, era=era or None, language=language or None, q=words or None)["items"]}
        hits = _hits(q)
        if not hits and re.search(r"\wm[ae]k$", q.lower()):      # the study files verbs by their stem: gelmek is gel-
            hits = _hits(q[:-3] + "-")
    except ValueError:      # a category the study no longer has
        category, hits = "", {p["id"] for p in patterns}
    filtered = bool(category or era or language or q)
    n = len(patterns)

    band = (
        f'<section class="open"><h1>{_both("Sözcüklerin izinde", "How Turkish words travelled")}</h1>'
        f'<p class="sub">{_both(f"Türkçe sözcüklere bugünkü biçimini kazandıran {n} artzamanlı süreç: ses değişmeleri, alıntılama, sözcük yapımı, anlam değişmesi ve dil devrimi. Her örneğin yanında, geçtiği metinden bir satır yer alır.", f"{n} diachronic processes that made Turkish words what they are: sound change, borrowing, word formation, semantic change, language reform. Every example comes with a line from an old text.")}</p>'
        f'{_spotlight(data["by_id"], doc["works"])}'
        f'<p class="cap"><span class="yn">{_both("Yıl, burada gösterilen en eski tanığa aittir; daha eskisi bulunabilir.", "The year is that of the earliest witness cited here; an older one may exist.")} </span>{_made()}</p></section>'
    )

    counts = {c: sum(p["category"] == c for p in patterns) for c in CATEGORY}
    chips = f'<label><input type="radio" name="category" value=""{"" if category else " checked"}>{_both("Tümü", "All")}<span class="n">{n}</span></label>'
    for c, (tr, en, _, _) in CATEGORY.items():
        if counts[c]:
            chips += f'<label><input type="radio" name="category" value="{c}"{" checked" if c == category else ""}>{_both(tr, en)}<span class="n">{counts[c]}</span></label>'
    lang_opts = "".join(_option(x, *_lang_label(x), language) for x in sorted(langs.values(), key=lambda v: _fold(_lang_label(v)[1])))
    form = (
        '<form class="find" id="find" action="/language-change" method="get" role="search"><div class="row">'
        f'<label class="f"><span>{_both("Sözcük ya da konu", "Word or topic")}</span><input type="search" name="q" value="{_e(q)}" autocomplete="off" maxlength="80" data-tr="örneğin göz, iskele, ünlü" data-en="for example göz, iskele, vowel" placeholder="for example göz, iskele, vowel"></label>'
        f'<label class="f"><span>{_both("Örneklerin dönemi", "Example period")}</span><select name="era">{_option("", "Tüm dönemler", "All periods", era)}{"".join(_option(k, *v, era) for k, v in ERA.items())}</select></label>'
        f'<label class="f"><span>{_both("Kaynak dil", "Source language")}</span><select name="language">{_option("", "Tüm diller", "All languages", language)}{lang_opts}</select></label>'
        f'<button class="btn" type="submit">{_both("Göster", "Show")}</button></div>'
        f'<fieldset class="cats"><legend class="vh">{_both("Tür", "Kind")}</legend><div>{chips}</div></fieldset></form>'
    )
    k = len(hits)
    found = (
        f'<div class="found"><p role="status"><span lang="tr"><span data-count>{k}</span> süreç</span><span lang="en"><span data-count>{k}</span> process<span data-s{" hidden" if k == 1 else ""}>es</span></span></p>'
        f'<a href="/language-change" id="clear" data-clear{"" if filtered else " hidden"}>{_both("Filtreleri temizle", "Clear the filters")}</a></div>'
        f'<div class="none" id="none"{" hidden" if hits else ""}><p>{_both("Bu seçime uyan süreç yok.", "No process fits this choice.")} <a href="/language-change" data-clear>{_both("Filtreleri temizleyin", "Clear the filters")}</a></p>'
        f'<p><a id="toword" href="{_e(share.word_path(q)) if q else "/language-change"}"{"" if q else " hidden"}>{_both("Sözcüğün kendi sayfasına bakın", "See the word’s own page")}</a></p></div>'
    )
    groups = ""
    for c in [*CATEGORY, *sorted({p["category"] for p in patterns} - set(CATEGORY))]:
        ps = [p for p in patterns if p["category"] == c]
        if not ps:
            continue
        tr, en, d_tr, d_en = CATEGORY.get(c) or (c.replace("_", " "), c.replace("_", " "), "", "")
        groups += (
            f'<section class="grp" id="{_e(c)}"{"" if any(p["id"] in hits for p in ps) else " hidden"}><h2>{_both(tr, en)}</h2><p>{_both(d_tr, d_en)}</p>'
            f'<div class="pats">{"".join(_card(p, p["id"] in hits) for p in ps)}</div></section>'
        )
    head = _head(
        "Dil değişimi: sözcüklerin izinde", "Language change: how Turkish words travelled", f"Türkçenin söz varlığını biçimlendiren {n} artzamanlı süreç; örnek cümle, tarih ve kaynaklarıyla.",
        f"{n} diachronic processes that shaped the vocabulary of Turkish, with quotes, dates and sources.", f"{base_url}/language-change", index=not filtered)
    return _page(head, band, form + found + groups)


# ------------------------------------------------------------------ /language-change/<id>

def _made() -> str:
    """Who made the study. Both readers were agents, and the page says so."""
    d = etymology_patterns.load()["doc"].get("generated") or ""
    y, m, day = (d.split("-") + ["", "", ""])[:3]
    on_tr, on_en = (f"{int(day)}.{m}.{y}", f"{y}-{m}-{day}") if day else ("", "")
    return _both(f"Süreçleri yapay zekâ ajanları derlemiş, ikinci bir ajan denetlemiştir ({on_tr}). Henüz bir uzman incelemesinden geçmemiştir.",
                 f"AI agents compiled the processes and a second agent checked them ({on_en}). No human expert has reviewed them yet.")


def _notes(x: dict[str, Any]) -> str:
    out = ""
    if x.get("date_note"):
        out += f'<p class="dn">{_tr_or_en(txt.DATE_NOTE.get(x["date_note"]), x["date_note"])}</p>'
    if x.get("note"):
        out += f'<p class="nt">{_tr_or_en(txt.NOTE.get(x["note"]), txt.NOTE_EN.get(x["note"], x["note"]))}</p>'
    return out


def _line(x: dict[str, Any], base: dict[str, Any]) -> tuple[str, str]:
    """The quoted line, and the link to its record."""
    html, word = _quote(x, base)
    if len((x.get("quote_display") or x["quote"]).split()) == 1:      # an entry of a word index, not a line of text
        return f'<p class="entry">{_both("Dizindeki madde", "Entry in the index")}: <b>{html}</b></p>', _record_link(x["record_id"], word)
    return f"<blockquote>{html}</blockquote>", _record_link(x["record_id"], word)


def _witness(x: dict[str, Any], base: dict[str, Any], works: dict[str, str]) -> str:
    line, link = _line(x, base)
    return f'{line}<p class="cite">{_work(x["work_id"], works)} · {link}</p>{_notes(x)}'


def _short(quote: str) -> str:
    """The dictionary's abbreviations that a general reader would stop at."""
    known = (("a.m.", "aynı anlamda", "same meaning"), ("ETk.", "Eski Türkçe", "Old Turkic"), ("BizYun.", "Bizans Rumcası", "Byzantine Greek"), ("EOsm.", "Eski Osmanlıca", "Old Ottoman"))
    used = [k for k in known if k[0] in quote]
    return " " + _both("; ".join(f"{a} = {tr}" for a, tr, _ in used) + ".", "; ".join(f"{a} = {en}" for a, _, en in used) + ".") if used else ""


def _support(x: dict[str, Any], works: dict[str, str]) -> str:
    """Dictionaries and comparative records: they support the chain, but they are not dated texts."""
    parts = []
    if a := x.get("authority"):
        q = f'<p class="scan">{_e(a["quote"])}</p><p class="dn">{_both("Taranmış sayfadan otomatik olarak okunmuştur; harf yanlışları bulunabilir.", "Read automatically from a scanned page; some letters may be wrong.")}{_short(a["quote"])}</p>' if a.get("quote") else ""
        parts.append(f'<div><h4>{_both("Etimoloji sözlüğü", "Etymological dictionary")}</h4>{q}<p>{_work(a["work_id"], works)} · {_record_link(a["record_id"])}</p></div>')
    for key, tr, en in (("donor", "Kaynak dildeki sözcük", "The word in the source language"), ("model", "Örnek alınan ya da benzeyen yabancı sözcük", "Foreign model or look-alike"),
                        ("recipient", "Sözcüğü Türkçeden alan dil", "A language that took the word from Turkish")):
        if x.get(f"{key}_record_id"):
            word = f'<span class="q">{re.sub(r"[*]([^*]+)[*]", r"<i>\1</i>", wordpage._bdi(x[f"{key}_headword"]))}</span> · ' if x.get(f"{key}_headword") else ""
            parts.append(f'<div><h4>{_both(tr, en)}</h4><p>{word}{_record_link(x[f"{key}_record_id"], tr="Sözlük maddesini aç", en="Open the dictionary entry")}</p></div>')
    if x.get("cognate_note") and any(kin := txt.cognates(x["cognate_note"])):
        parts.append(f'<div><h4>{_both("Öteki Türk dillerinde", "In other Turkic languages")}</h4><p>{_both(_e(kin[0]), _e(kin[1]))} · {_record_link(x["cognate_record_id"])}</p></div>')
    return f'<div class="sup">{"".join(parts)}</div>' if parts else ""


def _example(i: int, x: dict[str, Any], works: dict[str, str], p: dict[str, Any]) -> str:
    names = " / ".join(f'<a href="{_e(href)}">{_e(w)}</a>' if href and (p["id"], x["lemma"]) not in _OTHER_WORD else _e(w) for w, href in word_links(x["lemma"]))
    other = ""
    if (lw := x.get("later_witness")) and (p["id"], x["lemma"], lw["record_id"]) not in _HELD:
        other = f'<div class="other"><h4>{_both("Diğer tanık", "Other witness")}<span class="y">{_date(lw["date"])}</span></h4>{_witness(lw, x, works)}</div>'
    counter = _is_counter(x)
    # the change comes first, then the line that shows it; the year stands after the name of the work, as in a footnote.
    # The record, the notes and the other witness open on request.
    # A note that says the example is not what it looks like is never folded away.
    line, link = _line(x, x)
    warn = counter or p["id"] in _TRAPS
    note = _notes(x) if warn else ""
    more = f'<p class="cite">{link}</p>{"" if warn else _notes(x)}{other}{_support(x, works)}'
    return (
        f'<li id="e{i}"{" class=no" if counter else ""}>'
        f'<article class="ex"><h3>{(pair := _pair(x, p, names)) or names}</h3><p class="chain">{_chain(x, bool(pair))}</p>{line}<p class="cite">{_source(x, p, works)}</p>{note}'
        f'<details class="fold"><summary>{_both("Kaynak ve ayrıntılar", "Source and details")}</summary><div>{more}</div></details></article></li>'
    )


def _lab(p: dict[str, Any]) -> str:
    rows = [(("Nasıl işler", "How it works"), _e(txt.quotes(p["mechanism"])))]
    if p["search_transforms"]:
        rows.append((("Aranacak eski biçim", "Older form to search"), "<br>".join(f'<code>{_e(t["modern"])}</code> → <code>{_e(t["also_search"])}</code>' for t in p["search_transforms"])))
    rows.append((("Beklenen en erken tarih", "Earliest date to expect"), _e("any date" if p["date_floor"] == "any" else p["date_floor"])))
    rows.append((("En sık görüldüğü dönem", "When it is most common"), _e(p["peak_era"])))
    steps = "".join(f'<li><code>{_e(s["do"])}</code><small>{_e(s["why"])}</small></li>' for s in p["kam_lookup_recipe"])
    rows.append((("Kam’da arama adımları", "Search steps in Kam"), f"<ol>{steps}</ol>"))
    v_tr = {"any date": "her tarih", "any": "her dönem"}
    dl = "".join(f'<dt>{_both(*k)}</dt><dd>{_both(v_tr[v], v) if v in v_tr else f"""<span class="en-only" lang="en">{v}</span>"""}</dd>' for k, v in rows)
    return (
        f'<details class="fold lab"><summary>{_both("Araştırmacılar için", "For researchers")}</summary>'
        f'<p class="dn">{_both("Ajanların bu süreci araştırırken izlediği adımlar (İngilizce).", "The steps agents follow when they look for this process.")} '
        f'<a href="/api/v1/patterns/{_e(p["id"])}">{_both("Bütün veri (JSON)", "All the data (JSON)")}</a></p><dl>{dl}</dl></details>'
    )


def render_pattern(pattern_id: str, base_url: str) -> str | None:
    p = etymology_patterns.get_pattern(pattern_id)
    if p is None:
        return None
    works = p["works"]
    examples = sorted(p["examples"], key=lambda x: (x["date_from"], x["date_to"]))
    cat = CATEGORY.get(p["category"]) or (p["category"], p["category"], "", "")
    band = (
        f'<section class="phead"><a class="back" href="/language-change?category={_e(p["category"])}">← {_both(cat[0], cat[1])}</a>'
        f'<h1>{_title_html(p)}</h1><p class="lede">{_both(txt.quotes(txt.process_tr(p)[1]), txt.quotes(p["summary_en"]))}</p></section>'
    )
    items = "".join(_example(i, x, works, p) for i, x in enumerate(examples))
    shown = " ".join(" ".join((x["origin_chain"], x.get("quote_display") or x["quote"])) for x in examples)
    letters = []
    if re.search("[γɣ]", shown):
        letters.append(_both("γ ve ɣ, ğ’nin eski ses değerini gösterir: boğazdan çıkan bir g", "γ and ɣ stand for the old sound of ğ, a g made in the throat"))
    if "ŋ" in shown:
        letters.append(_both("ŋ, genizden söylenen n’dir (nazal n)", "ŋ is the ng in “sing”"))
    if re.search("[ñň]", shown):
        letters.append(_both("ñ, yazmalarda çoğu kez aynı sesi, runik harfli metinlerdeki qoñ ve qañu gibi biçimlerde ise “ny” sesini gösterir", "ñ is mostly the same sound in manuscripts, but “ny” in runiform words such as qoñ and qañu"))
    legend = f'<p class="letters">{"; ".join(letters)}. {_both("Yazım kaynaktan kaynağa değişir.", "Each source keeps its own spelling.")}</p>' if letters else ""
    warn = "".join(f"<li>{_tr_or_en(txt.quotes(txt.PITFALL[t]) if t in txt.PITFALL else None, re.sub(r"\bpattern\b", "process", t))}</li>" for t in p["pitfalls"])
    made = f'<p class="letters">{_made()}</p>'
    main = (
        f'<section class="sec"><h2 class="vh">{_both("Tarihli örnekler", "Dated examples")}</h2><ol class="hist">{items}</ol>'
        f'<p>{_both("Yıl, burada gösterilen en eski tanığa aittir; daha eskisi bulunabilir.", "The year is that of the earliest witness cited here; an older one may exist.")}</p>{legend}</section>'
        + (f'<details class="fold mist"><summary>{_both("Sık düşülen yanlışlar", "Common mistakes")}</summary><ul class="warn">{warn}</ul></details>' if warn else "") + _lab(p) + made
    )
    patterns = _ordered(etymology_patterns.load()["doc"]["patterns"])
    at = next(i for i, r in enumerate(patterns) if r["id"] == p["id"])
    near = ""
    for j, tr, en in ((at - 1, "Önceki", "Previous"), (at + 1, "Sonraki", "Next")):
        if 0 <= j < len(patterns):
            near += f'<a href="/language-change/{_e(patterns[j]["id"])}"><small>{_both(tr, en)}</small>{_both(_title(patterns[j], "tr")[0], _title(patterns[j], "en")[0])}</a>'
    main += f'<nav class="next">{near}</nav>'
    head = _head(_arrows(txt.quotes(txt.process_tr(p)[0])), _arrows(txt.quotes(p["title_en"])), txt.quotes(txt.process_tr(p)[1]), txt.quotes(p["summary_en"]), f"{base_url}/language-change/{p['id']}")
    name = _title(p, "tr")[0]
    head += "\n" + seo.json_ld(seo.crumbs(base_url, ("Dil değişimi", "/language-change"), (name, f"/language-change/{p['id']}")))
    return _page(head, band, main, one=True)


def render_missing(base_url: str) -> str:
    """The page for an address the study does not have."""
    band = (f'<section class="phead"><h1>{_both("Böyle bir süreç yok", "There is no such process")}</h1><p class="lede">{_both("Adres değişmiş ya da yanlış yazılmış olabilir.", "The address may have changed, or be mistyped.")}</p>'
            f'<div class="jump"><a href="/language-change"><b>{_both("Bütün süreçler", "All the processes")}</b></a></div></section>')
    return _page(_head("Böyle bir süreç yok", "No such process", "", "", f"{base_url}/language-change", index=False), band, "", one=True)


def paths() -> list[str]:
    """Every public address of the study, for the sitemap. Empty when the study is not installed."""
    try:
        return ["/language-change", *(f"/language-change/{p['id']}" for p in etymology_patterns.load()["doc"]["patterns"])]
    except etymology_patterns.PatternsUnavailable:
        return []


# ------------------------------------------------------------------ the way back from a word page

def for_word(lemma: str) -> str:
    """The patterns that use this word as an example, as short links for its word page."""
    try:
        cards = etymology_patterns.patterns_for_lemma(lemma)["items"]
    except etymology_patterns.PatternsUnavailable:
        return ""
    if not cards:
        return ""
    word = lemma.strip().lower()
    trap = [c["id"] in _TRAPS or (c["id"], word) in _OTHER_WORD for c in cards]
    out = ""
    for flag, h, sub in (
        (False, ("Bu sözcüğün izlediği yol", "The path this word followed"), ("Aynı yoldan geçen başka sözcükler, tarihli örnekleriyle.", "Other words that went the same way, with dated examples.")),
        (True, ("Aynı yazılışa dikkat", "Easy to confuse with this spelling"), ("Aynı yazılan başka bir sözcük ya da metne sonradan eklenmiş bir satır araştırmacıyı yanıltabilir.", "Another word with the same spelling, or a line added to a text later, can mislead a search.")),
    ):
        out += _word_section([c for c, t in zip(cards, trap) if t is flag], h, sub, "" if not flag else "-traps")
    return out


def _word_section(cards: list[dict[str, Any]], h: tuple[str, str], sub: tuple[str, str], tail: str) -> str:
    if not cards:
        return ""
    rows = "".join(f'<a href="/language-change/{_e(c["id"])}">{_both(_title(c, "tr")[0], _title(c, "en")[0])}</a>' for c in cards)
    return (
        f'<section class="sec" id="patterns{tail}"><div class="sech"><h2>{_both(*h)}</h2></div>'
        f'<p class="secp">{_both(*sub)}</p><div class="wpats">{rows}</div></section>'
    )
