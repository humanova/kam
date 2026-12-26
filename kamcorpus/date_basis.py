"""What a record's date rests on: records.date_basis (derived, re-runnable).

`date_text`/`date_from`/`date_to` say *what* date a record carries; `date_basis` says *what kind of evidence*
the date is, so that a colophon date and a dictionary's publication year are not compared as equals.
Values, best to worst (BASES, rank 0 = best):

  colophon          the manuscript's / document's own date (copy date written in it)
  text_internal     the text states its own date (dating couplet, chronogram, dated narrative line)
  editorial_year    an editor or scholar dates the text to a year or a range of <= 50 years
  editorial_century an editor or scholar dates it to a century / half-century / period (> 50 years)
  collection_range  a date for a whole collection, genre or corpus, not this text
  convention        a standard date set in code or by convention (archiveorg TEXT_DATES, "8th c." Orkhon)
  poet_lifetime     only the author's death (date_to) or lifespan bounds the text
  publication       dated by the publication year of the dictionary / edition the record comes from
  secondary_quote   a dictionary quotation (Kaikki/Wiktionary) dated by the dictionary's reference

The rules (classify()) work from fields already in the corpus: the source, the work, date_text, the numeric
range, extra.date_curation (written by kamcorpus.curation from corpus/curation/*.csv, incl. date_kind/level)
and, for Kaikki, extra.ref. Every rule has a name, returned with the basis, so a value can be traced.
Records with no date get NULL. A dated record that no rule covers gets NULL too and is counted as
"unclassified" (new sources: add a rule here).

Ingest modules overwrite rows with INSERT OR REPLACE, which resets date_basis to NULL; run this again after
any ingest or curation run (it only writes rows whose value changes, committing every BATCH rows).

Run:  uv run python -m kamcorpus.date_basis            # fill / refresh, print counts per basis and source
      uv run python -m kamcorpus.date_basis --dry-run  # counts only, no writes
"""
from __future__ import annotations

import json
import re
import sys
from collections import Counter, defaultdict

from kamcorpus import db

BASES = ["colophon", "text_internal", "editorial_year", "editorial_century", "collection_range",
         "convention", "poet_lifetime", "publication", "secondary_quote"]
RANK = {b: i for i, b in enumerate(BASES)}
UNRANKED = len(BASES)          # NULL / unclassified sorts after every basis
BATCH = 2000
SHORT_RANGE = 50               # editorial_year if the stated range is at most this many years

DICTIONARY_SOURCES = {          # a dictionary dated by its publication ("Lane 1863-93 (date of the dictionary)")
    "lane", "lsj", "mw_cologne", "pts_ped", "steingass_tb", "sophocles_tei", "kowalewski", "boerio",
    "ducange_graec", "gharib_sogdian", "bailey_khotan", "mackenzie_pahlavi", "payne_smith", "sedra",
    "cetom", "baxter_sagart", "boeschoten_emt", "wilkens",
    "yeni_tarama",              # Dilçin, Yeni Tarama Sözlüğü 1983 (no quotations: publication only)
    "bedrossian_hy", "ottoman_armenian_lugat", "acharyan_dial", "martirosyan_eda",  # armenian_dicts.py
    "kahane_tietze",            # Lingua Franca 1958: pages and entries (its quotations: secondary_quote)
}
# archiveorg works whose date is TEXT_DATES (a standard date set in archiveorg.py), not the edition year
ARCHIVEORG_TEXT_DATES = {"archiveorg:diwanlughatalturkv13", "archiveorg:codexcumanicusbi00kuunuoft",
                         "archiveorg:uigurischesprach00vmuoft"}
# Kutadgu Bilig (Kaçalın): the text states its year, 462 AH, in couplets 6495 and 6623
# ("yıl altmış iki erdi tört yüz altmış iki bile"), records ktb_kutadgu:kutadgu_bilig_kacalin:6495/6623:kacalin2008.
TEXT_INTERNAL_WORKS = {"ktb_kutadgu:kutadgu_bilig_kacalin"}

# Texts from theses and later editions: one stated date per work, basis decided from the edition's wording
# (date_text of each work quotes it). Copy dates of a dated manuscript = colophon; the author's own completion
# date stated in the text = text_internal; an editor's composition date for a later copy = editorial_year.
WORK_BASIS = {
    "oa_theses:ferec_budapest": ("colophon", "oa_theses:ms-copied-855AH"),          # Budapest ms. copied 855/1451
    "oa_theses:mukaddime_yozgat": ("colophon", "oa_theses:ms-copied-1257"),         # Yozgat ms. copied 1257
    "oa_theses:rabguzi_leningrad": ("editorial_year", "oa_theses:composed-710AH"),  # Leningrad copy is 1697
    "ktb_prose:latifi_tezkire": ("text_internal", "ktb_prose:hatime-953AH"),        # Hâtime: completed 953
    # second round (YÖK theses, 2026-11-27); other oa_theses works fall to the oa_theses:thesis-dating rule
    "oa_theses:suheyl_nevbahar": ("text_internal", "oa_theses:dating-couplet-751AH"),  # couplet 370: 751
    "oa_theses:idrak_aldemir": ("text_internal", "oa_theses:completed-712AH"),  # author's completion date (copies)
    "oa_theses:selcukname_bakir": ("text_internal", "oa_theses:chronogram-827AH"),  # ebced verse = 827
    "oa_theses:gulistan_manyas_1b_100b": ("text_internal", "oa_theses:dating-couplet-833AH"),  # f. 8b/6-7
    # Ottoman lexica and a chronicle: a dictionary carries its own date (completed
    # or first printed, as the edition or a reference work states it) = publication; Selânikî = the years the
    # edition's title gives for the chronicle (971-1003/1563-1595) = editorial_year
    "nis_cited:halimi_uzun2005": ("publication", "nis_cited:dictionary-presented-882AH"),
    "nis_cited:ahteri_1847": ("publication", "nis_cited:dictionary-written-952AH"),
    "nis_cited:burhan_1283": ("publication", "nis_cited:translation-1205-1212AH"),
    "nis_cited:okyanus_1305": ("publication", "nis_cited:first-print-1230-1233AH"),
    "nis_cited:kamus_yek2013": ("publication", "nis_cited:first-print-1230-1233AH"),
    "nis_cited:selaniki_ipsirli": ("editorial_year", "nis_cited:edition-title-971-1003AH"),
    # Türkische Turfan-Texte (kamcorpus.sources.turfan_tt): manuscripts undated; the edition's publication year
    **{f"turfan_tt:{k}": ("publication", "turfan_tt:edition-year")
       for k in [f"tt{n:02d}" for n in range(1, 11)] + ["spaw1929_tt1", "spaw1929_tt2"]},
}

# OTC files whose curated "OTC file line …" quote is a modern compiler's sentence, not a dated line of the text
# (tasviriefkar line 1011: "Bizim çalışmamız Yeni Tasvir-i Efkâr gazetesinin … 451 sayının incelenmesinden oluşmaktadır")
OTC_EDITOR_LINES = {"tasviriefkar_namik-kemal_UNK.txt"}

_CENTURY_WORDS = re.compile(r"\b[IVX]+\b\.?|\d{1,2}\s*(?:st|nd|rd|th)\b|\d{1,2}\.\s*(?:yüzyıl|yy|asır)|"
                            r"yüzyıl|asır|asrın|yy\.|century|centuries|Jh\.", re.I)
_YEAR = re.compile(r"(?<![\d.])\d{3,4}(?![\d])")
_DEATH = re.compile(r"poet's death|\(ö\.|\[ö\.|öl\.|vefat|öldüğü", re.I)
_TEXT_INTERNAL = re.compile(r"tarih mısraı|beyitlerinde anlatmıştır|beyitte .* tarihini verir|dating couplet|"
                            r"chronogram", re.I)


_OTC = None


def _otc_rows():
    """otc_dates.csv rows by OTC file name (cached)."""
    global _OTC
    if _OTC is None:
        import csv
        p = db.ROOT / "corpus" / "curation" / "otc_dates.csv"
        _OTC = {r["file"]: r for r in csv.DictReader(open(p, encoding="utf-8"))} if p.exists() else {}
    return _OTC


def _span(d0, d1):
    if d0 is None or d1 is None:
        return None
    return d1 - d0


def editorial(date_text, d0, d1, rule):
    """editorial_year if the statement names explicit years and the range is short, else editorial_century."""
    sp = _span(d0, d1)
    has_year = bool(_YEAR.search(date_text or ""))
    if sp is not None and sp >= 49 and _CENTURY_WORDS.search(date_text or ""):
        return "editorial_century", rule + ":century"      # 'first half of the 14th c.' (1301–1350)
    if has_year and (sp is None or sp <= SHORT_RANGE):      # sp None: one-sided ('began writing in 1577')
        return "editorial_year", rule + ":year"
    if sp is not None and sp <= 1:                         # a single year (or year pair) is never a century
        return "editorial_year", rule + ":year"
    return "editorial_century", rule + ":century"


def _catalogue(dt, d0, d1, rule):
    """Turkic Academy catalogue date ('MS 732 yılı', '713–734 yıllar', 'VIII–IX. asırlar', 'Koço Uygur Devleti (850–1250)')."""
    return editorial(dt, d0, d1, rule)


def classify(r: dict):
    """(basis, rule) for one record dict with keys source_id, work_id, unit_type, language, date_text,
    date_from, date_to, cur (extra.date_curation JSON text or dict), ref (Kaikki extra.ref). None if undated."""
    d0, d1 = r.get("date_from"), r.get("date_to")
    if d0 is None and d1 is None:
        return None, "undated"
    src, wid = r.get("source_id") or "", r.get("work_id") or ""
    dt = r.get("date_text") or ""
    cur = r.get("cur")
    if isinstance(cur, str):
        try:
            cur = json.loads(cur)
        except ValueError:
            cur = None
    cur = cur or {}
    table = cur.get("table")
    if r.get("unit_type") == "study_page":
        return "publication", "thesis_study:publication-year-of-the-study"

    # ---- curated tables (kamcorpus.curation) --------------------------------------------------------
    if table == "vatec_dates.csv":
        kind, level = cur.get("date_kind") or "", cur.get("level") or ""
        if kind == "colophon":
            return "colophon", "vatec:colophon"
        if kind == "manuscript" and level == "text-specific" and re.search(r"\bdated\b", dt):
            # Maitrisimit (Hami): 'dated 1067 ce' = the manuscript's own date (Laut 2013, colophon not quoted)
            return "colophon", "vatec:manuscript-dated"
        if level.startswith("collection"):
            return "collection_range", "vatec:collection-level"
        return editorial(dt, d0, d1, "vatec:" + (kind or "work"))
    if table == "otc_dates.csv":
        # records carry only {"table": ...}; date_kind and source are in the CSV row of the work's file
        row = _otc_rows().get(wid[len("otc:"):], {}) if wid.startswith("otc:") else {}
        kind = cur.get("date_kind") or row.get("date_kind") or ""
        csrc = cur.get("source") or row.get("source") or ""
        if kind == "author_lifespan" or kind == "memoir_written" and d0 is None:
            return "poet_lifetime", f"otc:{kind}"
        if wid[len("otc:"):] in OTC_EDITOR_LINES:
            return editorial(dt, d0, d1, f"otc:{kind}:modern-editor-line-in-file")
        if kind in ("issue_range", "terminus_post_quem") and csrc.startswith("OTC file line"):
            return "text_internal", f"otc:{kind}:dated-line-in-file"
        if kind == "unknown":
            return None, "otc:unknown"
        return editorial(dt, d0, d1, f"otc:{kind}")
    if table == "ud_dudu_text_codes.csv":
        if re.search(r"\b\d{4} edition\b|\bprinted\b", dt) and "edition" in dt:
            return "publication", "ud_dudu:edition"
        return editorial(dt, d0, d1, "ud_dudu")
    if table == "codex_cumanicus_parts.csv":
        part = cur.get("part") or ""
        if part.startswith("edition_"):
            return "publication", "cc:kuun-edition-pages"
        if re.search(r"\bms\.? part I dated\b|MCCCIII", dt):
            return "colophon", "cc:part-I-dated-fol1r"
        return editorial(dt, d0, d1, "cc:undated-part")
    if table == "ktb_ekitap_dates.csv" and cur.get("date_kind") in RANK:
        return cur["date_kind"], "ktb_ekitap_dates:" + cur["date_kind"]     # e.g. İskender-nâme dating couplet
    if table == "crosslink_dates.csv":
        return _catalogue(dt.replace("via Turkic Academy catalogue", ""), d0, d1, "crosslink:catalogue")

    # ---- per source ------------------------------------------------------------------------------------
    if wid in WORK_BASIS:
        return WORK_BASIS[wid]
    if src == "oa_theses" and "poet alive" in dt:
        return "poet_lifetime", "oa_theses:poet-alive-707AH"  # Yunus Emre poems (Bursa ms.)
    if src == "oa_theses":
        # YÖK theses: the thesis's own dating (a kanunnâme's stated year, a reign, a century), quoted in date_text
        return editorial(dt, d0, d1, "oa_theses:thesis-dating")
    if src == "ia_cleared":
        # rights-cleared archive.org uploads: Arat's dating of the composition (century), Akgündüz's dated
        # kanunnâme headings / section openings, else the volume's reign
        if wid == "ia_cleared:arat_atabet":
            return "editorial_century", "ia_cleared:arat-composition-13th-c"
        if dt.startswith("editor's dated heading"):
            return "editorial_year", "ia_cleared:akgunduz-dated-heading"
        if dt.startswith("first AH/CE date"):
            return "editorial_year", "ia_cleared:akgunduz-section-opening-date"
        return editorial(dt, d0, d1, "ia_cleared:akgunduz-reign")   # as oa_theses kanunnâmes (reign years)
    if src == "turkicacademy":
        if wid.startswith("turkicacademy:katalog:"):
            return _catalogue(dt, d0, d1, "ta:catalogue")
        if wid.startswith("turkicacademy:okigu"):
            # 'Okıgu, 734/1333-34'te istinsah edilmiş' (editor, PDF p. 11): the manuscript's copy date
            return "colophon", "ta:okigu-ms-copied-734AH"
        return editorial(dt, d0, d1, "ta:other")
    if src in ("bitig", "runiform"):
        if dt.startswith("via Turkic Academy catalogue"):
            return _catalogue(dt.replace("via Turkic Academy catalogue", ""), d0, d1, "crosslink:catalogue")
    if src == "archiveorg":
        if wid in ARCHIVEORG_TEXT_DATES and "standard dating" in dt:
            return "convention", "archiveorg:TEXT_DATES"
        if re.match(r"edition \d{4}", dt):
            return "publication", "archiveorg:edition-year"
    if src == "pd_turkic":
        if "standard dating" in dt:
            return "convention", "pd_turkic:standard-dating"
        if re.search(r"publication year|edition \d{4}", dt):
            return "publication", "pd_turkic:edition-year"
    if src == "ktb_kutadgu" or wid in TEXT_INTERNAL_WORKS:
        return "text_internal", "ktb_kutadgu:462AH-couplet"
    if src in ("ktb_ekitap", "tdk_ekitap"):           # editions dated from their introductions / title pages
        if d0 is None or _DEATH.search(dt) or re.search(r"\(\w+ \d{4}\s*-\s*\w+ \d{4}\)", dt):
            return "poet_lifetime", f"{src}:poet-death"
        if _TEXT_INTERNAL.search(dt) and _span(d0, d1) is not None and _span(d0, d1) <= 2:
            return "text_internal", f"{src}:dating-verse"
        return editorial(dt, d0, d1, f"{src}:introduction")
    if src in ("kaikki", "kaikki_donor"):
        if r.get("language") == "Old Turkic" and _CENTURY_WORDS.search(dt) and not _YEAR.search(dt):
            return "convention", "kaikki:generic-century-for-runic"
        return "secondary_quote", f"{src}:quotation-ref"
    if src == "tarama_sozlugu":
        # Tarama Sözlüğü quotations: the century the editors give for the quoted source text; pages/entries: 1974
        if r.get("unit_type") == "dict_citation":
            return "editorial_century", "tarama:source-century"
        return "publication", "tarama:printing-1974"
    if src == "derleme_shakalin":
        # Derleme Sözlüğü entries: the whole collection's span (1932-1976); dialect-study entries: the study's year
        if r.get("unit_type") == "dict_citation":
            return "publication", "derleme:dialect-study-publication-year"
        return "collection_range", "derleme:collected-1932-1976"
    if src == "kahane_tietze" and r.get("unit_type") == "dict_citation":
        # an old record quoted in Kahane & Tietze 1958, dated by the year or century the book gives for it
        return "secondary_quote", "kahane_tietze:quotation-date"
    if src in DICTIONARY_SOURCES:
        return "publication", "dictionary:publication-year"
    if src.startswith("ud_") and re.search(r"treebank-level|README", dt):
        return "collection_range", "ud:treebank-level"

    # ---- generic fallbacks (new sources): by wording --------------------------------------------------
    if re.search(r"colophon", dt, re.I):
        return "colophon", "fallback:colophon-word"
    if re.search(r"standard dating", dt, re.I):
        return "convention", "fallback:standard-dating"
    if re.search(r"date of the (dictionary|lexicon)|publication year|^published \d|^edition \d{4}", dt, re.I):
        return "publication", "fallback:publication"
    if re.search(r"treebank-level|dataset level|collection|generic", dt, re.I):
        return "collection_range", "fallback:collection"
    return None, "unclassified"


# ------------------------------------------------------------------------------------------------------
SELECT = ("SELECT rowid, source_id, work_id, unit_type, language, date_text, date_from, date_to, date_basis, "
          "json_extract(extra, '$.date_curation'), "
          "CASE WHEN source_id IN ('kaikki','kaikki_donor') THEN json_extract(extra, '$.ref') END "
          "FROM records WHERE (date_from IS NOT NULL OR date_to IS NOT NULL)")


def run(con, dry_run=False, source=None):
    """Fill records.date_basis for every dated record; clear it on records that lost their date."""
    sql = SELECT + (" AND source_id = ?" if source else "")
    memo, pending = {}, []
    per_basis, per_source, per_rule = Counter(), defaultdict(Counter), Counter()
    changed = 0
    rows = con.execute(sql, [source] if source else []).fetchall()
    for rowid, src, wid, ut, lang, dt, d0, d1, old, cur, ref in rows:
        key = (src, wid, lang, dt, d0, d1, cur, ref if src in ("kaikki", "kaikki_donor") and lang == "Old Turkic" else None)
        if key not in memo:
            memo[key] = classify(dict(source_id=src, work_id=wid, unit_type=ut, language=lang, date_text=dt,
                                      date_from=d0, date_to=d1, cur=cur, ref=ref))
        basis, rule = memo[key]
        per_basis[basis or "unclassified"] += 1
        per_source[src][basis or "unclassified"] += 1
        per_rule[rule] += 1
        if basis != old:
            pending.append((basis, rowid))
    if not dry_run:
        for i in range(0, len(pending), BATCH):
            con.executemany("UPDATE records SET date_basis = ? WHERE rowid = ?", pending[i:i + BATCH])
            con.commit()
            changed += len(pending[i:i + BATCH])
        # undated records must not keep a stale basis
        while True:
            ids = [r[0] for r in con.execute("SELECT rowid FROM records WHERE date_basis IS NOT NULL AND "
                                              "date_from IS NULL AND date_to IS NULL LIMIT ?", (BATCH,))]
            if not ids:
                break
            con.executemany("UPDATE records SET date_basis = NULL WHERE rowid = ?", [(i,) for i in ids])
            con.commit()
            changed += len(ids)
    return {"dated_records": len(rows), "written": changed if not dry_run else len(pending),
            "per_basis": dict(sorted(per_basis.items(), key=lambda kv: RANK.get(kv[0], UNRANKED))),
            "per_source": {s: dict(c) for s, c in sorted(per_source.items())},
            "per_rule": dict(per_rule.most_common())}


# Overlay ingests name the same evidence more precisely (issue date, year, or only the series' span).
ALIASES = {"publication_date": "publication", "publication_year": "publication", "publication_range": "publication"}


def rank(basis):
    return RANK.get(ALIASES.get(basis, basis), UNRANKED)


if __name__ == "__main__":
    a = sys.argv[1:]
    con = db.connect()
    src = a[a.index("--source") + 1] if "--source" in a else None
    print(json.dumps(run(con, dry_run="--dry-run" in a, source=src), ensure_ascii=False, indent=1))
