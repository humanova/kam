"""What a search engine reads: the language of a page, its two addresses, and the list of all the words.

Every page holds Turkish and English together and shows one of them. An address without ?lang= is the Turkish page for a
crawler, which names no language; ?lang=en is the English one. A browser that does not ask for Turkish gets English shown
at either address.
"""
from __future__ import annotations

import html
import json
import re
import unicodedata
from typing import Any
from urllib.parse import unquote

from fastapi import Request

from kamplatform import share

_ALPHABET = "abcçdefgğhıijklmnoöpqrsştuüvwxyz"
_ORDER = {c: n for n, c in enumerate(_ALPHABET)}
_FOOT = '<div class="wrap" id="foot"></div>'


def asked(request: Request) -> str:
    """The language named in the address, or nothing."""
    lang = request.query_params.get("lang", "")
    return lang if lang in ("tr", "en") else ""


def shown(request: Request) -> str:
    """The language to open the page in. The reader's own earlier choice, kept in the browser, still comes first."""
    if lang := asked(request):
        return lang
    wants = [w.split(";")[0].strip().lower() for w in request.headers.get("accept-language", "").split(",") if w.strip()]
    return "tr" if not wants or any(w == "*" or w.split("-")[0] == "tr" for w in wants) else "en"


def localize(doc: str, lang: str, base_url: str, english_address: bool = False) -> str:
    """Puts one language into the head of a page that has both, and names the two addresses of the page."""
    head, end, body = doc.partition("</head>")
    head = head.replace("<!--card-->", share.SITE_CARD).replace("{{base}}", html.escape(base_url, quote=True))
    head = re.sub(r'<html lang="\w+"', f'<html lang="{lang}" data-lang="{lang}"', head, count=1)
    pick = 1 if lang == "tr" else 2
    if english_address:             # a link with ?lang=en is shared in English
        head = _share_in_english(head)
    head = re.sub(r'<title data-t="([^"]*)" data-e="([^"]*)">[^<]*', lambda m: f'<title data-t="{m[1]}" data-e="{m[2]}">{m[pick]}', head, count=1)
    head = re.sub(r'<meta name="description" data-t="([^"]*)" data-e="([^"]*)">', lambda m: f'<meta name="description" content="{m[pick]}">', head, count=1)
    if 'name="robots" content="noindex"' not in head:
        def addresses(m: re.Match) -> str:
            tr, en = m[1], f"{m[1]}?lang=en"
            return (f'<link rel="canonical" href="{en if english_address else tr}">\n<link rel="alternate" hreflang="tr" href="{tr}">\n'
                    f'<link rel="alternate" hreflang="en" href="{en}">\n<link rel="alternate" hreflang="x-default" href="{tr}">')
        head = re.sub(r'<link rel="canonical" href="([^"]*)">', addresses, head, count=1)
    return head + end + body.replace(_FOOT, _FOOT.replace("></div>", f">{_foot(lang)}</div>"), 1)


def _share_in_english(head: str) -> str:
    """Gives the link preview the English title and description of the page, and its English address."""
    title = re.search(r'<title data-t="[^"]*" data-e="([^"]*?)(?: · Kam)?">', head)
    desc = re.search(r'<meta name="description" data-t="[^"]*" data-e="([^"]*)">', head)
    for name, found in (("title", title), ("description", desc)):
        if found:
            head = re.sub(rf'(<meta (?:property="og|name="twitter):{name}" content=")[^"]*', lambda m: m[1] + found[1], head)
    head = re.sub(r'(<meta property="og:url" content="[^"?]*)"', r'\1?lang=en"', head)
    return head.replace('property="og:locale" content="tr_TR"', 'property="og:locale" content="en_US"').replace(
        'property="og:locale:alternate" content="en_US"', 'property="og:locale:alternate" content="tr_TR"')


def _foot(lang: str) -> str:
    """The main links, for readers without scripts; kam-data.js draws the full footer over them."""
    links = (("/words", "Sözcükler", "Words"), ("/language-change", "Dil değişimi", "Language change"), ("/how", "Nasıl çalışır", "How it works"),
             ("/contribute", "Denetime katıl", "Join the review"))
    return '<span class="footlinks">' + "".join(f'<a href="{to}">{tr if lang == "tr" else en}</a>' for to, tr, en in links) + "</span>"


def json_ld(*things: dict[str, Any]) -> str:
    data = {"@context": "https://schema.org", "@graph": list(things)}
    return f'<script type="application/ld+json">{json.dumps(data, ensure_ascii=False).replace("<", chr(92) + "u003c")}</script>'


def crumbs(base_url: str, *steps: tuple[str, str]) -> dict[str, Any]:
    """The way from the front page to this one, as (name, path)."""
    return {"@type": "BreadcrumbList", "itemListElement": [
        {"@type": "ListItem", "position": n, "name": name, "item": base_url + path} for n, (name, path) in enumerate((("Kam", "/"), *steps), 1)]}


def word_data(lemma: str, about: str, path: str, base_url: str) -> str:
    return json_ld(
        {"@type": "DefinedTerm", "name": lemma, "description": about, "inLanguage": "tr", "url": base_url + path,
         "inDefinedTermSet": {"@type": "DefinedTermSet", "name": "Kam", "url": f"{base_url}/words"}},
        crumbs(base_url, ("Sözcükler", "/words"), (lemma, path)),
    )


# ------------------------------------------------------------------ /words

def _plain(ch: str) -> str:
    """The letter a word is filed under: â with a, but ç, ğ, ö, ş and ü on their own."""
    return ch if ch in _ORDER else unicodedata.normalize("NFD", ch)[:1]


def _sort_key(word: str) -> tuple[list[int], str]:
    return [_ORDER.get(_plain(c), 99) for c in word if c.isalpha()], word


_CSS = """
.abc { display: flex; flex-wrap: wrap; gap: 0 0.3rem; margin: 1.4rem 0 0 -0.6rem; } .abc a { min-width: 2.75rem; min-height: 2.75rem; display: inline-flex; align-items: center; justify-content: center; font-size: 1.375rem; text-decoration: none; }
.abc a:hover { text-decoration: underline; } .let { margin-top: 2.2rem; } .let ul { columns: 5 10rem; column-gap: 1.6rem; margin-top: 0.4rem; } .let li a { display: block; padding: 0.28rem 0; text-decoration: none; overflow-wrap: anywhere; }
.let li a:hover { text-decoration: underline; } @media (max-width: 620px) { .let ul { columns: 2; } .let li a { padding: 0.5rem 0; } }
"""


def render_words(paths: list[str], base_url: str) -> str:
    """Every word that has something reviewed or filed on it, from A to Z."""
    both, e = share._both, share._e
    letters: dict[str, list[str]] = {}
    for word in sorted({unquote(p.removeprefix("/w/")) for p in paths}, key=_sort_key):
        first = _plain(word[0])
        letters.setdefault(first if first in _ORDER else "…", []).append(word)
    upper = {"i": "İ", "ı": "I"}
    name = lambda c: upper.get(c, c.upper())
    n = sum(map(len, letters.values()))
    title = ("A’dan Z’ye Türkçe sözcüklerin kökeni ve tarihçesi", "Turkish words from A to Z: origins and history")
    desc = (f"Kam’da araştırılan {share._tr_num(n)} Türkçe sözcüğün alfabetik listesi. Sözcük sayfalarında köken bilgileri, anlam tarihi ve eski metinlerden tarihli tanıklar yer alır.",
            f"An alphabetical list of the {n:,} Turkish words researched on Kam. Their pages give origins, changes of meaning and dated lines from old texts.")
    nav = "".join(f'<a href="#{e(c)}">{e(name(c))}</a>' for c in letters)
    parts = "".join(
        f'<section class="let" id="{e(c)}"><h2>{e(name(c))}</h2><ul>' + "".join(f'<li><a href="{e(share.word_path(w))}">{e(w)}</a></li>' for w in words) + "</ul></section>"
        for c, words in letters.items())
    return share.stamp_assets(f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title data-t="{e(title[0])} · Kam" data-e="{e(title[1])} · Kam">{e(title[0])} · Kam</title>
<meta name="description" data-t="{e(desc[0])}" data-e="{e(desc[1])}">
<link rel="canonical" href="{e(base_url)}/words">
<meta property="og:type" content="website">
<meta property="og:site_name" content="Kam">
<meta property="og:url" content="{e(base_url)}/words">
<meta property="og:title" content="{e(title[0])}">
<meta property="og:description" content="{e(desc[0])}">
{share.SITE_CARD}
{json_ld(crumbs(base_url, ("Sözcükler", "/words")))}
{share._site_head()}
{share._LANG_BOOT}
<style>{_CSS}</style>
</head>
<body>
<header id="topheader"></header>
<main class="wrap" data-ssr>
<h1>{both("A’dan Z’ye sözcükler", "Words from A to Z")}</h1>
<p class="lead">{both(f"Kam’da araştırılan {share._tr_num(n)} sözcük.", f"{n:,} words researched on Kam.")}</p>
<nav class="abc" aria-label="A–Z">{nav}</nav>
{parts}
</main>
<footer><div class="wrap" id="foot"></div></footer>
<script src="/static/kam-data.js"></script>
<script>(() => {{ const draw = () => {{ Kam.mountHeader(document.getElementById("topheader"), ""); document.getElementById("foot").innerHTML = Kam.footHtml(); }}; draw(); Kam.onLang(draw); }})();</script>
</body>
</html>""")
