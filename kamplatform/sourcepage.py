"""/sources: what the corpus was made from. The raw files that can be had, one by one or all at once, and the sources whose files are held back."""
from __future__ import annotations

import functools
import re
from typing import Any
from urllib.parse import urlparse

import yaml

from kamplatform import config, pdfs, rights, seo, share

PATH = "/sources"
KINDS = {"texts": ("Metinler", "Texts"), "dictionaries": ("Sözlükler", "Dictionaries"),
         "periodicals": ("Gazete ve dergiler", "Newspapers and journals"), "studies": ("İncelemeler", "Studies"), "data": ("Veri kümeleri", "Data sets")}
WITHHELD = ("İndirmeye sunulmayanlar", "Not offered for download")
_FILES = {"volume": ("{n}. cilt", "vol. {n}"), "issue": ("{n}. sayı", "no. {n}"), "part": ("{n}. bölüm", "part {n}"),
          "latest": ("PDF", "PDF"), "earlier": ("önceki sürüm", "earlier version"), "file": ("{n}. dosya", "file {n}")}
_NOTES = {"text": ("Bu yayınların hak sahipleri yurt dışındadır; metinleri de indirilebilir veri tabanlarına alınmamıştır.",
                   "The rights holders of these works are outside Turkey; their text is kept out of the downloadable databases as well."),
          "pending": ("Bu kaynakların eksiksiz ve denetlenmiş bir dosyası henüz eklenmemiştir.", "No complete, checked file of these sources has been added yet.")}
_ROLE = r"(?:haz|ed|çev|tr)\. "
_e, _both = share._e, share._both

_CSS = """
.all { display: flex; flex-wrap: wrap; gap: 1rem 2.4rem; margin-top: 1.6rem; } .all p { display: grid; gap: 0.4rem; justify-items: start; } .all small { color: var(--ink-2); font-size: 1.125rem; }
.also { margin-top: 1.2rem; max-width: 46rem; font-size: 1.1875rem; line-height: 1.45; color: var(--ink-2); }
.pick { max-width: 56rem; margin-top: 2.4rem; } .pick .look input { flex: 1; min-width: 0; font: inherit; font-size: 1.375rem; border: 0; background: none; color: inherit; min-height: 3rem; outline: 0; }
.jump { display: flex; flex-wrap: wrap; gap: 0 1.6rem; margin-top: 0.8rem; } .jump[hidden] { display: none; } .jump a { min-height: 2.75rem; display: inline-flex; align-items: center; }
.kind { max-width: 56rem; margin-top: 2.4rem; scroll-margin-top: 1rem; } .kind h2 small, .kind summary small { color: var(--ink-2); font-size: 1.25rem; font-weight: 400; } .kind > p, .kind details > p { margin-top: 0.6rem; max-width: 46rem; font-size: 1.1875rem; line-height: 1.45; color: var(--ink-2); }
.srcs { margin-top: 0.8rem; border-top: 1px solid var(--ink); } .srcs li { display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: 0.2rem 1.4rem; align-items: center; border-bottom: 1px solid var(--line); padding: 0.5rem 0; line-height: 1.3; }
.srcs li[hidden] { display: none; } .srcs b { font-weight: 500; overflow-wrap: anywhere; } .srcs .by { display: block; color: var(--ink-2); font-size: 1.0625rem; } .srcs .web i { font-style: normal; } .srcs .by a { color: inherit; display: inline-block; padding: 0.2rem 0; }
.srcs .fs { display: flex; flex-wrap: wrap; justify-content: flex-end; gap: 0 1.2rem; } .srcs .fs a { display: inline-flex; align-items: center; gap: 0.35rem; min-height: 2.75rem; font-size: 1.125rem; white-space: nowrap; } .srcs .fs small { color: var(--ink-2); font-size: 1.0625rem; }
.srcs .many, .srcs .bare { grid-template-columns: minmax(0, 1fr); } .srcs .many .fs { justify-content: flex-start; } .none { margin-top: 1.6rem; }
.kind details { border-bottom: 1px solid var(--line); } .kind details:first-of-type { border-top: 1px solid var(--ink); margin-top: 1.2rem; } .kind summary { cursor: pointer; min-height: 3rem; display: flex; align-items: center; gap: 0.6rem; font-size: 1.25rem; list-style: none; } .kind summary::-webkit-details-marker { display: none; } .kind summary::after { content: "+"; color: var(--ink-2); } .kind details[open] summary::after { content: "−"; } .kind details[open] { padding-bottom: 1.4rem; } .kind details[hidden] { display: none; }
@media (max-width: 700px) { .srcs .web { display: block; } .srcs .web i { display: none; } .srcs .by a { padding: 0.45rem 0; } .srcs .data { grid-template-columns: minmax(0, 1fr); } .srcs .data .fs { justify-content: flex-start; } .all .btn { white-space: normal; } }
"""


def size(count: int | None, lang: str) -> str:
    """4.7 GB, 12 MB or 640 kB."""
    b = count or 0
    if b >= 1e9:
        return f"{b / 1e9:.1f} GB".replace(".", "," if lang == "tr" else ".")
    return f"{round(b / 1e6)} MB" if b >= 1e6 else f"{max(1, round(b / 1e3))} kB"


def _names(work: dict[str, Any], lang: str) -> tuple[str, str]:
    """(author and title, the small line below): an editor or translator stands with the year, an author before the title."""
    by = [x for x in re.split(rf"(?:^|, )(?={_ROLE})", (work.get("by") or {}).get(lang) or "") if x]
    author = by.pop(0) if by and not re.match(_ROLE, by[0]) else ""
    title = work["title"].get(lang) or work["title"].get("tr") or ""
    year = year[lang] if isinstance(year := work.get("year"), dict) else year      # or "Leiden, 2023"
    data = work.get("kind") == "data"      # of a data set the name comes first, then who made it
    return title if data else ", ".join(x for x in (author, title) if x), " · ".join(x for x in (author if data else "", *by, str(year or "")) if x)


def _order(work: dict[str, Any]) -> list[Any]:
    """Turkish alphabet, numbers by their value: volume 2 before volume 10."""
    name = re.sub(r"[‘’“”ʿʾ'().,:«»-]", "", _names(work, "tr")[0]).replace("İ", "i").replace("I", "ı").lower()
    return [(0, int(x), "") if x.isdigit() else (1, 0, seo._sort_key(x)) for x in re.split(r"(\d+)", name) if x.strip()]


def _row(work: dict[str, Any]) -> str:
    (tr, small_tr), (en, small_en) = _names(work, "tr"), _names(work, "en")
    files, links = work.get("files") or [], ""
    for f in files:
        name = (f["name"]["tr"], f["name"]["en"]) if f.get("name") else tuple(x.format(n=f.get("n")) for x in _FILES.get(f.get("kind"), (work.get("format") or "PDF",) * 2))
        links += f'<a href="{_e(f["url"])}" target="_blank" rel="noopener"><span class="vh">{_both(tr + ":", en + ":")} </span>{_both(*name)} <small>{_both(size(f.get("bytes"), "tr"), size(f.get("bytes"), "en"))}</small></a>'
    small, web = _both(small_tr, small_en) if small_tr else "", []
    if (lic := work.get("licence")) and str(lic.get("url")).startswith("https://"):
        web.append(f'<a href="{_e(lic["url"])}" target="_blank" rel="noopener license">{_e(lic["name"])}</a>')
    if (home := str(work.get("home") or "")).startswith(("https://", "http://")):
        web.append(f'<a href="{_e(home)}" target="_blank" rel="noopener"><span class="vh">{_both("Kaynağı:", "Source:")} </span>{_e(re.sub(r"^www[.]", "", urlparse(home).hostname or ""))} ↗</a>')
    line = small + (f'<span class="web">{"<i> · </i>" if small else ""}{" · ".join(web)}</span>' if web else "")      # a line of its own on a phone
    kind = "bare" if not files else "many" if len(files) > 1 else "data" if work.get("kind") == "data" else ""
    return (f'<li{f" class={kind}" if kind else ""}><div><b>{_both(tr, en)}</b>{f'<span class="by">{line}</span>' if line else ""}</div>'
            + (f'<span class="fs">{links}</span>' if files else "") + "</li>")


def _two(text: str) -> dict[str, str]:
    """"Turkish => English", or one text for both."""
    tr, _, en = text.partition(" => ")
    return {"tr": tr.strip(), "en": (en or tr).strip()}


def _by(text: str) -> dict[str, str]:
    x = _two(text)
    for a, b in (("haz. ", "ed. "), ("çev. ", "tr. "), (" ve diğerleri", " et al."), (" ve ", " and ")):
        x["en"] = x["en"].replace(a, b)
    return x


@functools.lru_cache(maxsize=1)
def withheld() -> list[tuple[str, tuple[str, str], list[dict[str, Any]]]]:
    """(key, its name in both languages, the sources) for each group of sources whose raw files are held back."""
    kept = [{"title": x["title"], "by": x["author"], "year": x["where"], "home": x["url"]} for x in rights.LEFT_OUT]
    groups = [("text", ("Metni de sunulmayan yayınlar", "Works whose text is held back too"),
               kept)]
    listed = yaml.safe_load((config.project_root() / "corpus" / "curation" / "withheld_sources.yaml").read_text(encoding="utf-8"))
    for key, group in listed.items():
        works = []
        for line in group["works"]:
            title, by, year, home = ([x.strip() for x in line.split(" |")] + [""] * 3)[:4]
            works.append({"title": _two(title), "by": _by(by), "year": year, "home": home})
        name = _two(group["name"])
        groups.append((key, (name["tr"], name["en"]), works))
    return groups


def render(base_url: str) -> str:
    works = sorted([*pdfs.listed(), *pdfs.sets()], key=_order)
    groups = [(k, ws) for k in KINDS if (ws := [w for w in works if w.get("kind") == k])]
    held = [(k, name, sorted(ws, key=_order)) for k, name, ws in withheld()]
    n_held, n_sets = sum(len(ws) for *_, ws in held), sum(len(ws) for k, ws in groups if k == "data")
    n = len(works) - n_sets
    title = ("Derlemin kaynakları", "Sources of the corpus")
    if works:
        desc = (f"Kam derleminin dayandığı kaynaklar: {n} eserin PDF’si ve {n_sets} veri kümesi tek tek ya da topluca indirilebilir. Ham dosyası sunulmayan kaynaklar da listelenmiştir.",
                f"What the Kam corpus was made from: PDFs of {n} works and {n_sets} data sets, one by one or all at once. The sources whose raw files are not offered are listed too.")
        lead = (f"Kam derlemi aşağıdaki kaynaklara dayanır. {n} eserin PDF’sini ve {n_sets} veri kümesini tek tek ya da topluca indirebilirsiniz.",
                f"The Kam corpus was made from the sources below. You can download the PDFs of {n} works and {n_sets} data sets, one by one or all at once.")
    else:
        desc = lead = ("Kam derleminin dayandığı, ham dosyası sunulmayan kaynaklar.", "Sources of the Kam corpus whose raw files are not offered.")
    buttons = ""
    for key, name, unit in (("all", ("Tüm PDF’leri indir", "Download all PDFs"), ("PDF, tek ZIP dosyasında", "PDFs in one ZIP file")),
                            ("all_sets", ("Tüm veri kümelerini indir", "Download all data sets"), ("veri kümesi, tek ZIP dosyasında", "data sets in one ZIP file"))):
        if x := pdfs.bundle(key):
            buttons += (f'<p><a class="btn primary" href="{_e(x["url"])}" download>{_both(*name)} · {_both(size(x["bytes"], "tr"), size(x["bytes"], "en"))}</a>'
                        f'<small>{_both(*(f"""{x["files"]} {u}""" for u in unit))}</small></p>')
    also = '<span lang="tr">{}</span><span lang="en">{}</span>'.format('Her ZIP dosyasında eserlerin kaynağını ve belirtilmişse lisansını gösteren bir liste bulunur. Derlemin işlenmiş metinleri ayrıca <a href="/how#get">veri tabanı olarak</a> indirilebilir.',
                 'Each ZIP file holds a list with the source of every item and its licence where one is stated. The processed texts of the corpus can be downloaded <a href="/how#get">as databases</a>.') if buttons else ""
    jump = "".join(f'<a href="#{k}">{_both(*KINDS[k])}</a>' for k, _ in groups) + f'<a href="#withheld">{_both(*WITHHELD)}</a>'
    parts = "".join(f'<section class="kind" id="{k}"><h2>{_both(*KINDS[k])} <small>{len(ws)}</small></h2><ul class="srcs">{"".join(map(_row, ws))}</ul></section>' for k, ws in groups)
    parts += (f'<section class="kind" id="withheld"><h2>{_both(*WITHHELD)} <small>{n_held}</small></h2><p>'
              + _both("Bu kaynaklar Kam’da aranabilir, ancak ham dosyaları sunulmaz. Önemli bir bölümünün telif hakkı sürmektedir; diğerlerinin hak durumu belirlenmemiş ya da eksiksiz dosyası henüz eklenmemiştir. Çevrim içi erişilebilen kaynakların adresi yanlarında verilmiştir.",
                      "You can search these sources on Kam, but their raw files are not offered. Many are still in copyright; for the others, the rights are not settled or a complete file has not been added yet. Where a source is available online, its address is given.") + "</p>"
              + "".join(f'<details><summary><span>{_both(*name)} <small>{len(ws)}</small></span></summary>{f"<p>{_both(*_NOTES[k])}</p>" if k in _NOTES else ""}<ul class="srcs">{"".join(map(_row, ws))}</ul></details>' for k, name, ws in held)
              + "</section>")
    return share.stamp_assets(f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title data-t="{title[0]} · Kam" data-e="{title[1]} · Kam">{title[0]} · Kam</title>
<meta name="description" data-t="{_e(desc[0])}" data-e="{_e(desc[1])}">
<link rel="canonical" href="{_e(base_url + PATH)}">
<meta property="og:type" content="website">
<meta property="og:site_name" content="Kam">
<meta property="og:url" content="{_e(base_url + PATH)}">
<meta property="og:title" content="Kam: {title[0]}">
<meta property="og:description" content="{_e(desc[0])}">
{share.SITE_CARD}
{seo.json_ld(seo.crumbs(base_url, ("Nasıl çalışır", "/how"), (title[0], PATH)))}
{share._site_head()}
{share._LANG_BOOT}
<style>{_CSS}</style>
</head>
<body>
<header id="topheader"></header>
<main class="wrap" data-ssr>
<h1>{_both(*title)}</h1>
<p class="lead">{_both(*lead)}</p>
{f'<div class="all">{buttons}</div><p class="also">{also}</p>' if buttons else ""}
<div class="pick"><div class="look"><input id="q" type="search" autocomplete="off" spellcheck="false"></div><nav class="jump">{jump}</nav></div>
{parts}
<p class="none" role="status" hidden>{_both("Bu adla eşleşen kaynak bulunamadı.", "No source matches this name.")}</p>
</main>
<footer><div class="wrap" id="foot"></div></footer>
<script src="/static/kam-data.js"></script>
<script>(() => {{
  const q = document.getElementById("q"), none = document.querySelector(".none"), kinds = [...document.querySelectorAll(".kind")];
  const plain = (s) => s.toLocaleLowerCase("tr").normalize("NFD").replace(/[\\u0300-\\u036f‘’ʿʾ'.]/g, "").replace(/ı/g, "i");
  // a box is a list of its own: a kind of source, or one of the folds with the sources held back
  const boxes = kinds.map((k) => {{ const folds = [...k.querySelectorAll("details")]; return (folds.length ? folds : [k]).map((b) => [b, [...b.querySelectorAll("li")].map((li) => [li, plain(li.firstElementChild.textContent)])]); }});
  const sift = () => {{
    const words = plain(q.value).split(/\\s+/).filter(Boolean); let left = 0;
    boxes.forEach((list, i) => {{
      let all = 0;
      for (const [box, rows] of list) {{ let here = 0; for (const [li, s] of rows) here += !(li.hidden = !words.every((w) => s.includes(w))); box.hidden = !here; if (box.tagName === "DETAILS") {{ box.open = words.length > 0; box.querySelector("small").textContent = here; }} all += here; }}
      kinds[i].hidden = !all; kinds[i].querySelector("h2 small").textContent = all; left += all;
    }});
    none.hidden = left > 0; document.querySelector(".jump").hidden = words.length > 0;
  }};
  const draw = () => {{ Kam.mountHeader(document.getElementById("topheader"), "how"); document.getElementById("foot").innerHTML = Kam.footHtml(); q.placeholder = Kam.t({{ tr: "Kaynak ya da yazar adı", en: "Source or author" }}); q.setAttribute("aria-label", q.placeholder); }};
  q.addEventListener("input", sift); draw(); Kam.onLang(draw); if (q.value) sift();
}})();</script>
</body>
</html>""")
