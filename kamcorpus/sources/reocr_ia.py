"""Resumable open-source re-OCR pipeline for degraded Internet Archive scans.

Writes ONLY derived files under `corpus/derived/reocr_ia/` and never modifies
`raw/`, `corpus/corpus.sqlite`, `corpus/manifests/`, `site/`, or `kamplatform/`.

Two empirically benchmarked local open-source engines (Apple Silicon 32 GB):
  1. `chandra2`  — `mlx-community/chandra-ocr-2-oQ8` (Qwen3.5-based Chandra OCR 2)
     via `mlx-vlm` on Apple Silicon Metal GPU (`tools/vlm_ocr/.venv`).
     Winner on 17th–19th c. multi-script historical dictionaries:
       - Meninski Complementum 1687 (Latin + Fraktur + Italian + Ottoman Arabic + transcription)
       - Meninski Thesaurus 1680 (Ottoman Arabic + Latin + German + Italian + French + Polish)
       - du Cange Glossarium Graecitatis 1688 (polytonic Medieval Greek + Latin)
       - Pavet de Courteille 1870 (Chagatai Arabic-script headwords & verse + French)
       - Redhouse 1890 (Ottoman Arabic + phonetic transliteration + English)
       - Hindoglu 1831 (French + Ottoman Arabic + transcription)
  2. `tesseract` — Tesseract 5 (`--oem 1`) with official `tools/tessdata/best/`
     4.1.0 models, parallelized across CPU cores (`OMP_THREAD_LIMIT=1`).
     Winner on clean single-script Latin/Turkish/Italian print:
       - Tarih-i Selânikî (ed. İpşirli 1999, 536 spreads = 1,072 printed pp.)
       - Boerio 1867 / 1829 (Venetian–Italian)
  3. `qwen3vl`   — `mlx-community/Qwen3-VL-8B-Instruct-4bit` (Apache-2.0 fallback VLM).

Usage:
  # List jobs & progress:
  tools/vlm_ocr/.venv/bin/python -m kamcorpus.sources.reocr_ia status

  # Run full Tarih-i Selânikî (both volumes, 536 spreads, ~5 min on 8 cores) + export JSONL:
  tools/vlm_ocr/.venv/bin/python -m kamcorpus.sources.reocr_ia run selaniki_vol1 selaniki_vol2 --procs 8
  tools/vlm_ocr/.venv/bin/python -m kamcorpus.sources.reocr_ia export --group selaniki_ipsirli

  # Run resumable VLM-OCR batches (stop/restart any time; completed pages are skipped):
  tools/vlm_ocr/.venv/bin/python -m kamcorpus.sources.reocr_ia run meninski_comp --pages 1-1068
  tools/vlm_ocr/.venv/bin/python -m kamcorpus.sources.reocr_ia run ducange_ifnl --pages 1-699
  tools/vlm_ocr/.venv/bin/python -m kamcorpus.sources.reocr_ia run pavet --pages 1-596
  tools/vlm_ocr/.venv/bin/python -m kamcorpus.sources.reocr_ia run redhouse1 redhouse2
  tools/vlm_ocr/.venv/bin/python -m kamcorpus.sources.reocr_ia export meninski_comp
"""
from __future__ import annotations

import argparse
import html
import json
import math
import os
import re
import sqlite3
import subprocess
import sys
import time
import unicodedata
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent.parent
TESSDATA_BEST = ROOT / "tools" / "tessdata" / "best"
OUT_ROOT = ROOT / "corpus" / "derived" / "reocr_ia"
CORPUS_DB = ROOT / "corpus" / "corpus.sqlite"
LEX_CACHE = OUT_ROOT / "_bench_lex.json"

CHANDRA_MODEL = "mlx-community/chandra-ocr-2-oQ8"
QWEN3VL_MODEL = "mlx-community/Qwen3-VL-8B-Instruct-4bit"

CHANDRA_PROMPT = """OCR this image to HTML.

Only use these tags ['br', 'i', 'b', 'u', 'sup', 'sub', 'p', 'div', 'h1', 'h2', 'h3', 'small', 'strong', 'big'], and these attributes ['class', 'align'].

Guidelines:
* Formatting: Maintain consistent formatting with the image, including special characters and diacritics.
* Text: join lines together properly into paragraphs using <p>...</p> tags.
* Use the simplest possible HTML structure that accurately represents the content.
* Reading order should be correct and natural."""


# ---------------------------------------------------------------------------
# Job registry for unusable / low-quality local Internet Archive PDFs
# ---------------------------------------------------------------------------
JOBS: dict[str, dict[str, Any]] = {
    # --- Tarih-i Selânikî (ed. İpşirli 1999, 2 vols, 536 spreads = ~1,072 printed pp.) ---
    "selaniki_vol1": dict(
        work_id="nis_cited:selaniki_ipsirli",
        raw_path="raw/nis_cited/14f0cbf60b_download__selaniki-mustafa-efendi-tarih-i-selaniki-1__Selaniki%20Mustafa%20Efendi%20-%20Tarih-i%20Selaniki%201.pdf",
        default_engine="tesseract",
        tess_langs="tur",
        dpi=300,
        layout="spread",
        vert_tiles=1,
        script="Latin transcription (Ottoman Turkish)",
        score_langs=["tur", "ara", "fas", "ota_dict"],
        target_script="Latin",
        desc="Scholarly Ottoman Turkish chronicle in modern Turkish Latin script with circumflexes (â, î, û) and occasional inline Arabic words.",
    ),
    "selaniki_vol2": dict(
        work_id="nis_cited:selaniki_ipsirli",
        raw_path="raw/nis_cited/f645d177d4_download__selaniki-mustafa-efendi-tarih-i-selaniki-1__Selaniki%20Mustafa%20Efendi%20-%20Tarih-i%20Selaniki%202.pdf",
        default_engine="tesseract",
        tess_langs="tur",
        dpi=300,
        layout="spread",
        vert_tiles=1,
        script="Latin transcription (Ottoman Turkish)",
        score_langs=["tur", "ara", "fas", "ota_dict"],
        target_script="Latin",
        desc="Scholarly Ottoman Turkish chronicle in modern Turkish Latin script with circumflexes (â, î, û) and occasional inline Arabic words.",
    ),
    # --- Meninski Complementum 1687 (IA OCR is 100% Cyrillic garbage!) ---
    "meninski_comp": dict(
        work_id="archiveorg:bub_gb_DntufU_-iWQC",
        raw_path="raw/archiveorg/624b163063_download__bub_gb_DntufU_-iWQC__bub_gb_DntufU_-iWQC.pdf",
        default_engine="chandra2",
        tess_langs="lat+ita+deu+ara",
        dpi=200,
        layout="2col",
        vert_tiles=2,
        xmax_frac=1.0,
        script="Latin + German Fraktur + Italian + Arabic (Ottoman Turkish)",
        score_langs=["lat", "ita", "deu", "ara", "fas", "tur", "ota_dict"],
        target_script="Arabic",
        desc="17th-century multilingual dictionary (Latin, German Fraktur, Italian, Ottoman Turkish in Arabic script and Latin transcription).",
    ),
    # --- Meninski Thesaurus 1680 (4 volumes + grammar) ---
    "meninski_thes1": dict(
        work_id="archiveorg:bub_gb_7MBIAAAAcAAJ",
        raw_path="raw/archiveorg/791e22b68f_download__bub_gb_7MBIAAAAcAAJ__bub_gb_7MBIAAAAcAAJ.pdf",
        default_engine="chandra2",
        tess_langs="lat+ita+deu+ara",
        dpi=200,
        layout="2col",
        vert_tiles=2,
        xmax_frac=0.82,  # trims narrow facing-page bleed on right edge of this scan
        script="Arabic (Ottoman Turkish) + Latin + German + Italian + French + Polish",
        score_langs=["lat", "ita", "deu", "fra", "ara", "fas", "tur", "ota_dict"],
        target_script="Arabic",
        desc="17th-century multilingual dictionary (Ottoman Turkish in Arabic script and Latin transcription, with Latin, German, Italian, French, Polish glosses).",
    ),
    "meninski_thes2": dict(
        work_id="archiveorg:bub_gb_F8-pWoQVyNEC",
        raw_path="raw/archiveorg/0c5f0a2414_download__bub_gb_F8-pWoQVyNEC__bub_gb_F8-pWoQVyNEC.pdf",
        default_engine="chandra2",
        tess_langs="lat+ita+deu+ara",
        dpi=200,
        layout="2col",
        vert_tiles=2,
        xmax_frac=1.0,
        script="Arabic (Ottoman Turkish) + Latin + German + Italian + French + Polish",
        score_langs=["lat", "ita", "deu", "fra", "ara", "fas", "tur", "ota_dict"],
        target_script="Arabic",
        desc="17th-century multilingual dictionary (Ottoman Turkish in Arabic script and Latin transcription, with Latin, German, Italian, French, Polish glosses).",
    ),
    "meninski_thes3": dict(
        work_id="archiveorg:bub_gb_I6dIP4-vQFoC_3",
        raw_path="raw/archiveorg/6e7725c03e_download__bub_gb_I6dIP4-vQFoC_3__bub_gb_I6dIP4-vQFoC.pdf",
        default_engine="chandra2",
        tess_langs="lat+ita+deu+ara",
        dpi=200,
        layout="2col",
        vert_tiles=2,
        xmax_frac=1.0,
        script="Arabic (Ottoman Turkish) + Latin + German + Italian + French + Polish",
        score_langs=["lat", "ita", "deu", "fra", "ara", "fas", "tur", "ota_dict"],
        target_script="Arabic",
        desc="17th-century multilingual dictionary (Ottoman Turkish in Arabic script and Latin transcription, with Latin, German, Italian, French, Polish glosses).",
    ),
    "meninski_thes4": dict(
        work_id="archiveorg:bub_gb_JUTLyotW8RkC",
        raw_path="raw/archiveorg/197de8799f_download__bub_gb_JUTLyotW8RkC__bub_gb_JUTLyotW8RkC.pdf",
        default_engine="chandra2",
        tess_langs="lat+ita+deu+ara",
        dpi=200,
        layout="2col",
        vert_tiles=2,
        xmax_frac=1.0,
        script="Arabic (Ottoman Turkish) + Latin + German + Italian + French + Polish",
        score_langs=["lat", "ita", "deu", "fra", "ara", "fas", "tur", "ota_dict"],
        target_script="Arabic",
        desc="17th-century multilingual dictionary (Ottoman Turkish in Arabic script and Latin transcription, with Latin, German, Italian, French, Polish glosses).",
    ),
    "meninski_gram": dict(
        work_id="archiveorg:bub_gb_kqRERAItCz0C",
        raw_path="raw/archiveorg/ea6814d225_download__bub_gb_kqRERAItCz0C__bub_gb_kqRERAItCz0C.pdf",
        default_engine="chandra2",
        tess_langs="lat+ara",
        dpi=250,
        layout="1col",
        vert_tiles=1,
        xmax_frac=1.0,
        script="Latin + Arabic (Ottoman Turkish)",
        score_langs=["lat", "ara", "fas", "tur", "ota_dict"],
        target_script="Arabic",
        desc="17th-century Ottoman Turkish grammar in Latin with Arabic-script paradigms and transcription.",
    ),
    # --- du Cange Glossarium Graecitatis 1688 (IA OCR has 0.0% Greek!) ---
    "ducange_ifnl": dict(
        work_id="ducange_graec:bub_gb_IFNLAAAAcAAJ",
        raw_path="raw/ducange_graec/16b6a53e6e_download__bub_gb_IFNLAAAAcAAJ__bub_gb_IFNLAAAAcAAJ.pdf",
        default_engine="chandra2",
        tess_langs="grc+lat",
        dpi=300,
        layout="2col",
        vert_tiles=2,
        xmax_frac=1.0,
        script="Polytonic Greek + Latin",
        score_langs=["grc", "ell", "lat"],
        target_script="Greek",
        desc="17th-century Byzantine/Medieval Greek-Latin dictionary with polytonic Greek (all-caps headwords and citations) and Latin commentary.",
    ),
    "ducange_aohy": dict(
        work_id="ducange_graec:bub_gb_aOhYAAAAcAAJ",
        raw_path="raw/ducange_graec/9889aa7ce1_download__bub_gb_aOhYAAAAcAAJ__bub_gb_aOhYAAAAcAAJ.pdf",
        default_engine="chandra2",
        tess_langs="grc+lat",
        dpi=300,
        layout="2col",
        vert_tiles=2,
        xmax_frac=1.0,
        script="Polytonic Greek + Latin",
        score_langs=["grc", "ell", "lat"],
        target_script="Greek",
        desc="17th-century Byzantine/Medieval Greek-Latin dictionary with polytonic Greek (all-caps headwords and citations) and Latin commentary.",
    ),
    # --- Pavet de Courteille 1870 (596 pp., IA OCR has 0.0% Arabic!) ---
    "pavet": dict(
        work_id="pd_turkic:dictionnairetur00courgoog",
        raw_path="raw/pd_turkic/acf2ab8abf_download__dictionnairetur00courgoog__dictionnairetur00courgoog_text.pdf",
        default_engine="chandra2",
        tess_langs="fra+ara+fas",
        dpi=250,
        layout="1col",
        vert_tiles=1,
        xmax_frac=1.0,
        script="Arabic (Chagatai) + Latin (French)",
        score_langs=["fra", "ara", "fas", "tur", "ota_dict"],
        target_script="Arabic",
        desc="19th-century Eastern Turkic (Chagatai)-French dictionary with Arabic-script headwords and verse quotations followed by French glosses.",
    ),
    # --- Redhouse 1890 (Parts 1 & 2, 2,266 pp.; IA has 4.5% reversed Arabic) ---
    "redhouse1": dict(
        work_id="archiveorg:redhouse-a-turkish-and-english-lexicon-1890",
        raw_path="raw/archiveorg/52875a524c_download__redhouse-a-turkish-and-english-lexicon-1890__Redhouse%2C%20A%20Turkish%20and%20English%20Lexicon%20%281890%29%20-%20Part%201.pdf",
        default_engine="chandra2",
        tess_langs="eng+ara",
        dpi=250,
        layout="2col",
        vert_tiles=1,
        xmax_frac=1.0,
        script="Arabic (Ottoman Turkish) + Latin (English & phonetic transcription)",
        score_langs=["eng", "ara", "fas", "tur", "ota_dict"],
        target_script="Arabic",
        desc="19th-century Ottoman Turkish-English dictionary with Arabic-script headwords, Latin phonetic transliteration, and English definitions.",
    ),
    "redhouse2": dict(
        work_id="archiveorg:redhouse-a-turkish-and-english-lexicon-1890",
        raw_path="raw/archiveorg/0df674ddf7_download__redhouse-a-turkish-and-english-lexicon-1890__Redhouse%2C%20A%20Turkish%20and%20English%20Lexicon%20%281890%29%20-%20Part%202.pdf",
        default_engine="chandra2",
        tess_langs="eng+ara",
        dpi=250,
        layout="2col",
        vert_tiles=1,
        xmax_frac=1.0,
        script="Arabic (Ottoman Turkish) + Latin (English & phonetic transcription)",
        score_langs=["eng", "ara", "fas", "tur", "ota_dict"],
        target_script="Arabic",
        desc="19th-century Ottoman Turkish-English dictionary with Arabic-script headwords, Latin phonetic transliteration, and English definitions.",
    ),
    # --- Hindoglu 1831 (French-Turkish, 580 pp.; IA has 0.0% Arabic) ---
    "hindoglu_1831": dict(
        work_id="archiveorg:dictionnaireabr00hinduoft",
        raw_path="raw/archiveorg/f8fd733e47_download__dictionnaireabr00hinduoft__dictionnaireabr00hinduoft.pdf",
        default_engine="chandra2",
        tess_langs="fra+ara",
        dpi=250,
        layout="2col",
        vert_tiles=1,
        xmax_frac=1.0,
        script="Latin (French & transcription) + Arabic (Ottoman Turkish)",
        score_langs=["fra", "ara", "fas", "tur", "ota_dict"],
        target_script="Arabic",
        desc="19th-century French-Ottoman Turkish dictionary with French headwords, Arabic script, and French-style Turkish transcription.",
    ),
    # --- Boerio 1867 / 1829 (Venetian-Italian) ---
    "boerio_1867": dict(
        work_id="boerio:dizionariodeldi00boergoog",
        raw_path="raw/boerio/bf5757112a_download__dizionariodeldi00boergoog__dizionariodeldi00boergoog.pdf",
        default_engine="tesseract",
        tess_langs="ita",
        dpi=300,
        layout="2col",
        vert_tiles=1,
        xmax_frac=1.0,
        script="Latin (Venetian / Italian)",
        score_langs=["ita", "lat"],
        target_script="Latin",
        desc="19th-century Venetian-Italian dictionary.",
    ),
    "boerio_1829": dict(
        work_id="boerio:dizionariodeldi00bogoog",
        raw_path="raw/boerio/d00d5fe920_download__dizionariodeldi00bogoog__dizionariodeldi00bogoog_text.pdf",
        default_engine="tesseract",
        tess_langs="ita",
        dpi=300,
        layout="2col",
        vert_tiles=1,
        xmax_frac=1.0,
        script="Latin (Venetian / Italian)",
        score_langs=["ita", "lat"],
        target_script="Latin",
        desc="19th-century Venetian-Italian dictionary.",
    ),
    # --- Dede Korkut 1916 (Kilisli Rifat, Matbaa-i Amire 1332/1916, Public Domain) ---
    "dede_korkut_1916": dict(
        work_id="open_chronicles:dede_korkut_1916",
        overlay_source_id="open_chronicles",
        overlay_work_id="open_chronicles:dede_korkut_1916",
        overlay_title="Kitâb-ı Dede Korkud alâ Lisân-ı Tâife-i Oğuzân (Kilisli Rifat, Matbaa-i Âmire 1332/1916; Chandra OCR 2)",
        overlay_language="Old Anatolian Turkish",
        overlay_period="Old Anatolian",
        overlay_date_from=1400,
        overlay_date_to=1916,
        overlay_date_text="15th-c. Oghuz epic; first Ottoman-script print 1332/1916 (Public Domain)",
        overlay_url="https://archive.org/details/kitabidedekorkud00bilg",
        overlay_licence="Public Domain (1916 Matbaa-i Âmire); Archive.org",
        raw_path="corpus/staging/open_chronicles/dede_korkut_1916/kitabidedekorkud00bilg.pdf",
        default_engine="chandra2",
        tess_langs="ara",
        dpi=250,
        layout="1col",
        vert_tiles=1,
        xmax_frac=1.0,
        script="Arabic (Ottoman Turkish)",
        score_langs=["ara", "fas", "tur", "ota_dict"],
        target_script="Arabic",
        desc="1916 Ottoman-script typeset edition of the 15th-century Oghuz epic Kitab-i Dede Korkut.",
    ),
    # --- TBMM Open Access Tanzimat & Late-Ottoman Press (1831–1891, multi-PDF directories) ---
    "tbmm_takvim_1831": dict(
        work_id="open_press:tbmm_takvim_i_vekayi_1831",
        overlay_source_id="open_press",
        overlay_work_id="open_press:tbmm_takvim_i_vekayi_1831",
        overlay_title="Takvîm-i Vekâyi (TBMM Açık Erişim, 1831–1832 / 1247 H.; Chandra OCR 2)",
        overlay_language="Ottoman Turkish",
        overlay_period="Ottoman",
        overlay_date_from=1831,
        overlay_date_to=1832,
        overlay_date_text="1247 AH / 1831–1832 CE contemporary official Ottoman gazette",
        overlay_url="https://acikerisim.tbmm.gov.tr/items/3785e22a-4749-4152-8716-9c8889e1fc9b",
        overlay_licence="Public Domain (1831–1832 Ottoman print); TBMM Open Access",
        raw_dir="corpus/staging/open_chronicles/tbmm_takvim_1831",
        default_engine="chandra2",
        tess_langs="ara",
        dpi=150,
        layout="1col",
        vert_tiles=1,
        xmax_frac=1.0,
        script="Arabic (Ottoman Turkish)",
        score_langs=["ara", "fas", "tur", "ota_dict"],
        target_script="Arabic",
        desc="1831–1832 Takvim-i Vekayi official Ottoman Turkish newspaper in Arabic script (naskh print).",
    ),
    "tbmm_tercuman_1861": dict(
        work_id="open_press:tbmm_tercuman_i_ahval_1861",
        overlay_source_id="open_press",
        overlay_work_id="open_press:tbmm_tercuman_i_ahval_1861",
        overlay_title="Tercümân-ı Ahvâl (TBMM Açık Erişim, 1278 H. / 1861–1862; Chandra OCR 2)",
        overlay_language="Ottoman Turkish",
        overlay_period="Ottoman",
        overlay_date_from=1861,
        overlay_date_to=1862,
        overlay_date_text="1278 AH / 1861–1862 CE contemporary Tanzimat newspaper",
        overlay_url="https://acikerisim.tbmm.gov.tr/items/099665b0-08ef-4540-8d52-21e7b171e30a",
        overlay_licence="Public Domain (1861–1862 Ottoman print); TBMM Open Access",
        raw_dir="corpus/staging/open_chronicles/tbmm_tercuman_1861",
        default_engine="chandra2",
        tess_langs="ara",
        dpi=200,
        layout="1col",
        vert_tiles=1,
        xmax_frac=1.0,
        script="Arabic (Ottoman Turkish)",
        score_langs=["ara", "fas", "tur", "ota_dict"],
        target_script="Arabic",
        desc="1861–1862 Tercuman-i Ahval Tanzimat Ottoman Turkish newspaper in Arabic script.",
    ),
    "tbmm_tasvir_1862": dict(
        work_id="open_press:tbmm_tasvir_i_efkar_1862",
        overlay_source_id="open_press",
        overlay_work_id="open_press:tbmm_tasvir_i_efkar_1862",
        overlay_title="Tasvîr-i Efkâr (TBMM Açık Erişim, 1278–1279 H. / 1862–1863; Chandra OCR 2)",
        overlay_language="Ottoman Turkish",
        overlay_period="Ottoman",
        overlay_date_from=1862,
        overlay_date_to=1863,
        overlay_date_text="1278–1279 AH / 1862–1863 CE contemporary Tanzimat newspaper",
        overlay_url="https://acikerisim.tbmm.gov.tr/items/892b1492-2b7b-444a-84b2-f3313a450a69",
        overlay_licence="Public Domain (1862–1863 Ottoman print); TBMM Open Access",
        raw_dir="corpus/staging/open_chronicles/tbmm_tasvir_1862",
        default_engine="chandra2",
        tess_langs="ara",
        dpi=200,
        layout="1col",
        vert_tiles=1,
        xmax_frac=1.0,
        script="Arabic (Ottoman Turkish)",
        score_langs=["ara", "fas", "tur", "ota_dict"],
        target_script="Arabic",
        desc="1862–1863 Tasvir-i Efkar Tanzimat Ottoman Turkish newspaper in Arabic script.",
    ),
    "tbmm_mecmua_1862": dict(
        work_id="open_press:tbmm_mecmua_i_funun_1862",
        overlay_source_id="open_press",
        overlay_work_id="open_press:tbmm_mecmua_i_funun_1862",
        overlay_title="Mecmûa-i Fünûn (TBMM Açık Erişim, 1279 H. / 1862–1863; Chandra OCR 2)",
        overlay_language="Ottoman Turkish",
        overlay_period="Ottoman",
        overlay_date_from=1862,
        overlay_date_to=1863,
        overlay_date_text="1279 AH / 1862–1863 CE Ottoman scientific journal",
        overlay_url="https://acikerisim.tbmm.gov.tr/items/2524aee9-2ebc-437e-8e87-f6be2a2822ff",
        overlay_licence="Public Domain (1862–1863 Ottoman print); TBMM Open Access",
        raw_dir="corpus/staging/open_chronicles/tbmm_mecmua_1862",
        default_engine="chandra2",
        tess_langs="ara",
        dpi=250,
        layout="1col",
        vert_tiles=1,
        xmax_frac=1.0,
        script="Arabic (Ottoman Turkish)",
        score_langs=["ara", "fas", "tur", "ota_dict"],
        target_script="Arabic",
        desc="1862–1863 Mecmua-i Funun Ottoman scientific periodical in Arabic script.",
    ),
    "tbmm_basiret_1869": dict(
        work_id="open_press:tbmm_basiret_1869",
        overlay_source_id="open_press",
        overlay_work_id="open_press:tbmm_basiret_1869",
        overlay_title="Basîret (TBMM Açık Erişim, January–March 1870 / 1286 H.; Chandra OCR 2)",
        overlay_language="Ottoman Turkish",
        overlay_period="Ottoman",
        overlay_date_from=1870,
        overlay_date_to=1870,
        overlay_date_text="January–March 1870 contemporary Istanbul daily newspaper",
        overlay_url="https://acikerisim.tbmm.gov.tr/items/7e35dd81-e0bb-46dc-829e-27f264501867",
        overlay_licence="Public Domain (1870 Ottoman print); TBMM Open Access",
        raw_dir="corpus/staging/open_chronicles/tbmm_basiret_1869",
        default_engine="chandra2",
        tess_langs="ara",
        dpi=200,
        layout="1col",
        vert_tiles=1,
        xmax_frac=1.0,
        script="Arabic (Ottoman Turkish)",
        score_langs=["ara", "fas", "tur", "ota_dict"],
        target_script="Arabic",
        desc="1869–1870 Basiret Istanbul daily Ottoman Turkish newspaper in Arabic script.",
    ),
    "tbmm_servet_1891": dict(
        work_id="open_press:tbmm_servet_i_funun_1891",
        overlay_source_id="open_press",
        overlay_work_id="open_press:tbmm_servet_i_funun_1891",
        overlay_title="Servet-i Fünûn (TBMM Açık Erişim, 1891; Chandra OCR 2)",
        overlay_language="Ottoman Turkish",
        overlay_period="Ottoman",
        overlay_date_from=1891,
        overlay_date_to=1891,
        overlay_date_text="1891 contemporary late-Ottoman illustrated journal",
        overlay_url="https://acikerisim.tbmm.gov.tr/items/7f690eca-a788-47cf-a4ab-9f48ddb978a3",
        overlay_licence="Public Domain (1891 Ottoman print); TBMM Open Access",
        raw_dir="corpus/staging/open_chronicles/tbmm_servet_1891",
        default_engine="chandra2",
        tess_langs="ara",
        dpi=250,
        layout="1col",
        vert_tiles=1,
        xmax_frac=1.0,
        script="Arabic (Ottoman Turkish)",
        score_langs=["ara", "fas", "tur", "ota_dict"],
        target_script="Arabic",
        desc="1891 Servet-i Funun illustrated literary & scientific Ottoman Turkish journal.",
    ),
    # --- Wave 3 & Cleared Classics: Pure Latin/Cyrillic CPU Tesseract 5 Jobs ---
    "doerfer_tezcan_khalaj_1980": dict(
        work_id="reocr_ia:doerfer_tezcan_khalaj_1980",
        overlay_source_id="reocr_ia",
        overlay_work_id="reocr_ia:doerfer_tezcan_khalaj_1980",
        overlay_title="G. Doerfer & S. Tezcan (1980), Wörterbuch des Chaladsch (Dialekt von Charrab)",
        overlay_language="Khalaj / German",
        overlay_period="Modern Arghu / Khalaj Dictionary (1980)",
        overlay_date_from=1980, overlay_date_to=1980,
        overlay_date_text="1980 Khalaj dialect dictionary",
        overlay_url="https://altaica.ru/turkic_dictionaries.html",
        overlay_licence="Cleared per corpus/curation/RIGHTS.md (2026-12-15)",
        raw_path="corpus/staging/wave3_classics/doerfer_tezcan_khalaj_1980.pdf",
        default_engine="tesseract", tess_langs="deu+tur+lat", dpi=250, layout="1col",
        vert_tiles=1, xmax_frac=1.0, script="Latin", score_langs=["deu", "tur"], target_script="Latin",
        desc="Doerfer & Tezcan 1980 Khalaj dictionary.",
    ),
    "turan_bahsayis_oguz": dict(
        work_id="reocr_ia:turan_bahsayis_oguz",
        overlay_source_id="reocr_ia",
        overlay_work_id="reocr_ia:turan_bahsayis_oguz",
        overlay_title="F. Turan (haz.), Bahşâyiş Lügati (Eski Oğuzca Sözlük)",
        overlay_language="Old Anatolian Turkish",
        overlay_period="Old Anatolian / Old Oghuz Lexicon",
        overlay_date_from=1400, overlay_date_to=1550,
        overlay_date_text="Old Oghuz lexicon (Bahşâyiş Lügati)",
        overlay_url="https://altaica.ru/turkic_dictionaries.html",
        overlay_licence="Cleared per corpus/curation/RIGHTS.md (2026-12-15)",
        raw_path="corpus/staging/wave3_classics/turan_bahsayis_oguz.pdf",
        default_engine="tesseract", tess_langs="tur", dpi=250, layout="1col",
        vert_tiles=1, xmax_frac=1.0, script="Latin", score_langs=["tur"], target_script="Latin",
        desc="Old Oghuz Bahsayis Lugati dictionary.",
    ),
    "toparli_kipcak_2007": dict(
        work_id="reocr_ia:toparli_kipcak_2007",
        overlay_source_id="reocr_ia",
        overlay_work_id="reocr_ia:toparli_kipcak_2007",
        overlay_title="R. Toparlı, H. Vural & R. Karaatlı (2007), Kıpçak Türkçesi Sözlüğü (TDK)",
        overlay_language="Middle Kipchak / Turkish",
        overlay_period="Mamluk-Kipchak Historical Dictionary (13th–15th c.)",
        overlay_date_from=1250, overlay_date_to=1500,
        overlay_date_text="Compendium of 13th–15th c. Kipchak lexicons (ed. 2007)",
        overlay_url="https://altaica.ru/turkic_dictionaries.html",
        overlay_licence="Cleared per corpus/curation/RIGHTS.md (2026-12-15)",
        raw_path="corpus/staging/wave3_classics/toparli_kipcak_2007.pdf",
        default_engine="tesseract", tess_langs="tur", dpi=250, layout="1col",
        vert_tiles=1, xmax_frac=1.0, script="Latin", score_langs=["tur"], target_script="Latin",
        desc="TDK Kipchak Turkic historical dictionary.",
    ),
    "rasanen_vewt_1969": dict(
        work_id="reocr_ia:rasanen_vewt_1969",
        overlay_source_id="reocr_ia",
        overlay_work_id="reocr_ia:rasanen_vewt_1969",
        overlay_title="Martti Räsänen (1969), Versuch eines etymologischen Wörterbuchs der Türksprachen (VEWT)",
        overlay_language="Comparative Turkic / German",
        overlay_period="Comparative Turkic Etymological Dictionary (1969)",
        overlay_date_from=1969, overlay_date_to=1969,
        overlay_date_text="1969 etymological dictionary (VEWT)",
        overlay_url="https://altaica.ru/turkic_dictionaries.html",
        overlay_licence="Cleared per corpus/curation/RIGHTS.md (2026-12-15)",
        raw_path="corpus/staging/wave3_classics/rasanen_vewt_1969.pdf",
        default_engine="tesseract", tess_langs="deu+tur+lat", dpi=250, layout="1col",
        vert_tiles=1, xmax_frac=1.0, script="Latin", score_langs=["deu", "tur"], target_script="Latin",
        desc="Martti Rasanen 1969 VEWT.",
    ),
    "sevortyan_estja1": dict(
        work_id="reocr_ia:sevortyan_estja1",
        overlay_source_id="reocr_ia", overlay_work_id="reocr_ia:sevortyan_estja1",
        overlay_title="E. V. Sevortyan (1974), Etimologicheskiy slovar tyurkskikh yazykov (ESTJa Vol. 1: Vowels)",
        overlay_language="Comparative Turkic / Russian", overlay_period="ESTJa (1974)",
        overlay_date_from=1974, overlay_date_to=1974, overlay_date_text="1974 ESTJa Vol. 1",
        overlay_url="https://altaica.ru/LIBRARY/edtl.html",
        overlay_licence="Cleared per corpus/curation/RIGHTS.md (2026-12-15)",
        raw_path="corpus/staging/wave3_classics/sevortyan_estja1.pdf",
        default_engine="tesseract", tess_langs="rus+tur+lat", dpi=250, layout="1col",
        vert_tiles=1, xmax_frac=1.0, script="Cyrillic / Latin", score_langs=["tur"], target_script="Cyrillic",
        desc="Sevortyan ESTJa Vol 1 (Vowels, 1974).",
    ),
    "sevortyan_estja2b": dict(
        work_id="reocr_ia:sevortyan_estja2b",
        overlay_source_id="reocr_ia", overlay_work_id="reocr_ia:sevortyan_estja2b",
        overlay_title="E. V. Sevortyan (1978), Etimologicheskiy slovar tyurkskikh yazykov (ESTJa Vol. 2: B)",
        overlay_language="Comparative Turkic / Russian", overlay_period="ESTJa (1978)",
        overlay_date_from=1978, overlay_date_to=1978, overlay_date_text="1978 ESTJa Vol. 2",
        overlay_url="https://altaica.ru/LIBRARY/edtl.html",
        overlay_licence="Cleared per corpus/curation/RIGHTS.md (2026-12-15)",
        raw_path="corpus/staging/wave3_classics/sevortyan_estja2b.pdf",
        default_engine="tesseract", tess_langs="rus+tur+lat", dpi=250, layout="1col",
        vert_tiles=1, xmax_frac=1.0, script="Cyrillic / Latin", score_langs=["tur"], target_script="Cyrillic",
        desc="Sevortyan ESTJa Vol 2 (B, 1978).",
    ),
    "sevortyan_estja3": dict(
        work_id="reocr_ia:sevortyan_estja3",
        overlay_source_id="reocr_ia", overlay_work_id="reocr_ia:sevortyan_estja3",
        overlay_title="E. V. Sevortyan (1980), Etimologicheskiy slovar tyurkskikh yazykov (ESTJa Vol. 3: V, G, D)",
        overlay_language="Comparative Turkic / Russian", overlay_period="ESTJa (1980)",
        overlay_date_from=1980, overlay_date_to=1980, overlay_date_text="1980 ESTJa Vol. 3",
        overlay_url="https://altaica.ru/LIBRARY/edtl.html",
        overlay_licence="Cleared per corpus/curation/RIGHTS.md (2026-12-15)",
        raw_path="corpus/staging/wave3_classics/sevortyan_estja3.pdf",
        default_engine="tesseract", tess_langs="rus+tur+lat", dpi=250, layout="1col",
        vert_tiles=1, xmax_frac=1.0, script="Cyrillic / Latin", score_langs=["tur"], target_script="Cyrillic",
        desc="Sevortyan ESTJa Vol 3 (V/G/D, 1980).",
    ),
    "sevortyan_estja4zhj": dict(
        work_id="reocr_ia:sevortyan_estja4zhj",
        overlay_source_id="reocr_ia", overlay_work_id="reocr_ia:sevortyan_estja4zhj",
        overlay_title="E. V. Sevortyan & L. S. Levitskaya (1989), ESTJa Vol. 4 (J, Zh, Y)",
        overlay_language="Comparative Turkic / Russian", overlay_period="ESTJa (1989)",
        overlay_date_from=1989, overlay_date_to=1989, overlay_date_text="1989 ESTJa Vol. 4",
        overlay_url="https://altaica.ru/LIBRARY/edtl.html",
        overlay_licence="Cleared per corpus/curation/RIGHTS.md (2026-12-15)",
        raw_path="corpus/staging/wave3_classics/sevortyan_estja4zhj.pdf",
        default_engine="tesseract", tess_langs="rus+tur+lat", dpi=250, layout="1col",
        vert_tiles=1, xmax_frac=1.0, script="Cyrillic / Latin", score_langs=["tur"], target_script="Cyrillic",
        desc="Sevortyan ESTJa Vol 4 (J/Zh/Y, 1989).",
    ),
    "sevortyan_estja5k": dict(
        work_id="reocr_ia:sevortyan_estja5k",
        overlay_source_id="reocr_ia", overlay_work_id="reocr_ia:sevortyan_estja5k",
        overlay_title="L. S. Levitskaya, A. V. Dybo & V. I. Rassadin (1997), ESTJa Vol. 5 (K, Q)",
        overlay_language="Comparative Turkic / Russian", overlay_period="ESTJa (1997)",
        overlay_date_from=1997, overlay_date_to=1997, overlay_date_text="1997 ESTJa Vol. 5",
        overlay_url="https://altaica.ru/LIBRARY/edtl.html",
        overlay_licence="Cleared per corpus/curation/RIGHTS.md (2026-12-15)",
        raw_path="corpus/staging/wave3_classics/sevortyan_estja5k.pdf",
        default_engine="tesseract", tess_langs="rus+tur+lat", dpi=250, layout="1col",
        vert_tiles=1, xmax_frac=1.0, script="Cyrillic / Latin", score_langs=["tur"], target_script="Cyrillic",
        desc="Sevortyan ESTJa Vol 5 (K/Q, 1997).",
    ),
    # --- Wave 3 Ottoman/Kipchak Arabic-Script Chandra OCR 2 Queue ---
    "tbmm_ikdam_makalat": dict(
        work_id="open_press:tbmm_ikdam_makalat",
        overlay_source_id="open_press", overlay_work_id="open_press:tbmm_ikdam_makalat",
        overlay_title="Makâlât-ı Nezîhî (İkdâm Gazetesi, TBMM Açık Erişim; Chandra OCR 2)",
        overlay_language="Ottoman Turkish", overlay_period="Ottoman",
        overlay_date_from=1894, overlay_date_to=1908, overlay_date_text="1894–1908 İkdâm articles",
        overlay_url="https://acikerisim.tbmm.gov.tr/handle/11543/1369",
        overlay_licence="Public Domain (TBMM Open Access)",
        raw_path="corpus/staging/wave23/ocr_queue/ikdam_makalat.pdf",
        default_engine="chandra2", tess_langs="ara", dpi=200, layout="1col",
        vert_tiles=1, xmax_frac=1.0, script="Arabic (Ottoman Turkish)",
        score_langs=["ara", "fas", "tur", "ota_dict"], target_script="Arabic",
        desc="Ikdam newspaper essays (TBMM).",
    ),
    "tbmm_tercuman_hakikat_c1": dict(
        work_id="open_press:tbmm_tercuman_hakikat_c1",
        overlay_source_id="open_press", overlay_work_id="open_press:tbmm_tercuman_hakikat_c1",
        overlay_title="Müntehebât-ı Tercümân-ı Hakîkat Vol. 1 (TBMM Açık Erişim; Chandra OCR 2)",
        overlay_language="Ottoman Turkish", overlay_period="Ottoman",
        overlay_date_from=1878, overlay_date_to=1885, overlay_date_text="1878–1885 Tercümân-ı Hakîkat",
        overlay_url="https://acikerisim.tbmm.gov.tr/handle/11543/1094",
        overlay_licence="Public Domain (TBMM Open Access)",
        raw_path="corpus/staging/wave23/ocr_queue/tercuman_hakikat_c1.pdf",
        default_engine="chandra2", tess_langs="ara", dpi=200, layout="1col",
        vert_tiles=1, xmax_frac=1.0, script="Arabic (Ottoman Turkish)",
        score_langs=["ara", "fas", "tur", "ota_dict"], target_script="Arabic",
        desc="Tercuman-i Hakikat anthology Vol 1 (TBMM).",
    ),
    "tbmm_naima_c1": dict(
        work_id="open_chronicles:tbmm_naima_c1",
        overlay_source_id="open_chronicles", overlay_work_id="open_chronicles:tbmm_naima_c1",
        overlay_title="Mustafa Naîmâ, Târîh-i Naîmâ Vol. 1 (1734/1866 print, TBMM; Chandra OCR 2)",
        overlay_language="Ottoman Turkish", overlay_period="Ottoman",
        overlay_date_from=1702, overlay_date_to=1734, overlay_date_text="composed 1702–1716, first printed 1734 (TBMM)",
        overlay_url="https://acikerisim.tbmm.gov.tr/handle/11543/34",
        overlay_licence="Public Domain (TBMM Open Access)",
        raw_path="corpus/staging/wave23/ocr_queue/naima_c1.pdf",
        default_engine="chandra2", tess_langs="ara", dpi=200, layout="1col",
        vert_tiles=1, xmax_frac=1.0, script="Arabic (Ottoman Turkish)",
        score_langs=["ara", "fas", "tur", "ota_dict"], target_script="Arabic",
        desc="Tarih-i Naima Vol 1 (TBMM).",
    ),
    "tbmm_naima_c2": dict(
        work_id="open_chronicles:tbmm_naima_c2",
        overlay_source_id="open_chronicles", overlay_work_id="open_chronicles:tbmm_naima_c2",
        overlay_title="Mustafa Naîmâ, Târîh-i Naîmâ Vol. 2 (1734/1866 print, TBMM; Chandra OCR 2)",
        overlay_language="Ottoman Turkish", overlay_period="Ottoman",
        overlay_date_from=1702, overlay_date_to=1734, overlay_date_text="composed 1702–1716, first printed 1734 (TBMM)",
        overlay_url="https://acikerisim.tbmm.gov.tr/handle/11543/34",
        overlay_licence="Public Domain (TBMM Open Access)",
        raw_path="corpus/staging/wave23/ocr_queue/naima_c2.pdf",
        default_engine="chandra2", tess_langs="ara", dpi=200, layout="1col",
        vert_tiles=1, xmax_frac=1.0, script="Arabic (Ottoman Turkish)",
        score_langs=["ara", "fas", "tur", "ota_dict"], target_script="Arabic",
        desc="Tarih-i Naima Vol 2 (TBMM).",
    ),
    "ia_tarih_i_rasid": dict(
        work_id="open_chronicles:ia_tarih_i_rasid",
        overlay_source_id="open_chronicles", overlay_work_id="open_chronicles:ia_tarih_i_rasid",
        overlay_title="Mehmed Râşid Efendi, Târîh-i Râşid (1741 Müteferrika print, McGill/IA; Chandra OCR 2)",
        overlay_language="Ottoman Turkish", overlay_period="Ottoman",
        overlay_date_from=1714, overlay_date_to=1741, overlay_date_text="composed 1714–1722, printed 1741",
        overlay_url="https://archive.org/details/McGillLibrary-104404-359",
        overlay_licence="Public Domain (1741 Ottoman print; Archive.org)",
        raw_path="corpus/staging/wave23/ocr_queue/tarih_i_rasid_mcgill.pdf",
        default_engine="chandra2", tess_langs="ara", dpi=200, layout="1col",
        vert_tiles=1, xmax_frac=1.0, script="Arabic (Ottoman Turkish)",
        score_langs=["ara", "fas", "tur", "ota_dict"], target_script="Arabic",
        desc="Tarih-i Rasid 1741 print.",
    ),
    "ia_tarih_i_pecevi_v1": dict(
        work_id="open_chronicles:ia_tarih_i_pecevi_v1",
        overlay_source_id="open_chronicles", overlay_work_id="open_chronicles:ia_tarih_i_pecevi_v1",
        overlay_title="İbrâhim Peçevî, Târîh-i Peçevî Vol. 1 (1866 print, IA; Chandra OCR 2)",
        overlay_language="Ottoman Turkish", overlay_period="Ottoman",
        overlay_date_from=1641, overlay_date_to=1866, overlay_date_text="composed c. 1641–1649, printed 1866",
        overlay_url="https://archive.org/details/tarihipeevi01peuoft",
        overlay_licence="Public Domain (1866 Ottoman print; Archive.org)",
        raw_path="corpus/staging/wave23/ocr_queue/tarih_i_pecevi_v1.pdf",
        default_engine="chandra2", tess_langs="ara", dpi=200, layout="1col",
        vert_tiles=1, xmax_frac=1.0, script="Arabic (Ottoman Turkish)",
        score_langs=["ara", "fas", "tur", "ota_dict"], target_script="Arabic",
        desc="Tarih-i Pecevi Vol 1 (1866).",
    ),
    "ia_evliya_celebi_v1": dict(
        work_id="open_chronicles:ia_evliya_celebi_v1",
        overlay_source_id="open_chronicles", overlay_work_id="open_chronicles:ia_evliya_celebi_v1",
        overlay_title="Evliyâ Çelebi, Seyahatnâme Vol. 1 (1896 İkdâm print, IA; Chandra OCR 2)",
        overlay_language="Ottoman Turkish", overlay_period="Ottoman",
        overlay_date_from=1670, overlay_date_to=1896, overlay_date_text="composed 1670s, printed 1896",
        overlay_url="https://archive.org/details/evliyaelebisey01evliuoft",
        overlay_licence="Public Domain (1896 Ottoman print; Archive.org)",
        raw_path="corpus/staging/wave23/ocr_queue/evliya_celebi_v1_1896.pdf",
        default_engine="chandra2", tess_langs="ara", dpi=200, layout="1col",
        vert_tiles=1, xmax_frac=1.0, script="Arabic (Ottoman Turkish)",
        score_langs=["ara", "fas", "tur", "ota_dict"], target_script="Arabic",
        desc="Evliya Celebi Seyahatname Vol 1 (1896).",
    ),
    "houtsma_1894_kipchak": dict(
        work_id="reocr_ia:houtsma_1894_kipchak",
        overlay_source_id="reocr_ia", overlay_work_id="reocr_ia:houtsma_1894_kipchak",
        overlay_title="M. Th. Houtsma (1894), Ein türkisch-arabisches Glossar (Leiden MS 1245/1343; Chandra OCR 2)",
        overlay_language="Mamluk-Kipchak / Arabic / German", overlay_period="Khwarezm/Kipchak (1245–1343)",
        overlay_date_from=1245, overlay_date_to=1343, overlay_date_text="Leiden MS (1245/1343), ed. Houtsma 1894",
        overlay_url="https://altaica.ru/turkic_dictionaries.html",
        overlay_licence="Public Domain (1894 edition)",
        raw_path="corpus/staging/wave3_classics/houtsma_1894_kipchak.pdf",
        default_engine="chandra2", tess_langs="deu+ara", dpi=200, layout="1col",
        vert_tiles=1, xmax_frac=1.0, script="Latin + Arabic",
        score_langs=["deu", "ara", "tur"], target_script="Latin",
        desc="Houtsma 1894 Leiden Mamluk-Kipchak glossary.",
    ),
    "battal_ibni_muhenna_1934": dict(
        work_id="reocr_ia:battal_ibni_muhenna_1934",
        overlay_source_id="reocr_ia", overlay_work_id="reocr_ia:battal_ibni_muhenna_1934",
        overlay_title="Abdullah Battal (1934), İbnü-Mühennâ Lûgati (TDK; Chandra OCR 2)",
        overlay_language="Middle Turkic / Turkish", overlay_period="Middle Turkic (14th c.)",
        overlay_date_from=1300, overlay_date_to=1350, overlay_date_text="14th-c. Ibn Muhanna lexicon (ed. Battal 1934)",
        overlay_url="https://altaica.ru/turkic_dictionaries.html",
        overlay_licence="Cleared per corpus/curation/RIGHTS.md",
        raw_path="corpus/staging/wave3_classics/battal_ibni_muhenna_1934.pdf",
        default_engine="chandra2", tess_langs="tur+ara", dpi=200, layout="1col",
        vert_tiles=1, xmax_frac=1.0, script="Latin + Arabic",
        score_langs=["tur", "ara"], target_script="Latin",
        desc="Battal 1934 Ibnu-Muhenna Lugati.",
    ),
    # --- Wave 4 Multi-Script Historical Turkic Dictionaries (Zenker 1866, Vambery 1867/1870, Budagov 1869) ---
    "zenker_v1": dict(
        work_id="archiveorg:bub_gb_6wxFAAAAYAAJ",
        overlay_source_id="reocr_ia", overlay_work_id="reocr_ia:zenker_v1",
        overlay_title="J. Th. Zenker (1866), Türkisch-Arabisch-Persisches Handwörterbuch Vol. 1 (Chandra OCR 2)",
        overlay_language="Ottoman Turkish / Arabic / Persian / French / German", overlay_period="Ottoman (1866)",
        overlay_date_from=1866, overlay_date_to=1866, overlay_date_text="1866 Leipzig print",
        overlay_url="https://archive.org/details/bub_gb_6wxFAAAAYAAJ",
        overlay_licence="Public Domain (1866 Leipzig print; Archive.org)",
        raw_path="raw/archiveorg/cea9f61736_download__bub_gb_6wxFAAAAYAAJ__bub_gb_6wxFAAAAYAAJ.pdf",
        default_engine="chandra2", tess_langs="ara+fra+deu", dpi=220, layout="1col",
        vert_tiles=2, xmax_frac=1.0, script="Arabic + Latin (French/German)",
        score_langs=["ara", "fas", "tur", "deu", "ota_dict"], target_script="Arabic",
        desc="Zenker 1866 Turkish-Arabic-Persian dictionary Vol. 1 (3-column layout, split top/bottom).",
    ),
    "zenker_v2": dict(
        work_id="archiveorg:bub_gb_lw1FAAAAYAAJ",
        overlay_source_id="reocr_ia", overlay_work_id="reocr_ia:zenker_v2",
        overlay_title="J. Th. Zenker (1876), Türkisch-Arabisch-Persisches Handwörterbuch Vol. 2 (Chandra OCR 2)",
        overlay_language="Ottoman Turkish / Arabic / Persian / French / German", overlay_period="Ottoman (1876)",
        overlay_date_from=1876, overlay_date_to=1876, overlay_date_text="1876 Leipzig print",
        overlay_url="https://archive.org/details/bub_gb_lw1FAAAAYAAJ",
        overlay_licence="Public Domain (1876 Leipzig print; Archive.org)",
        raw_path="raw/archiveorg/a2d07c03f4_download__bub_gb_lw1FAAAAYAAJ__bub_gb_lw1FAAAAYAAJ.pdf",
        default_engine="chandra2", tess_langs="ara+fra+deu", dpi=220, layout="1col",
        vert_tiles=2, xmax_frac=1.0, script="Arabic + Latin (French/German)",
        score_langs=["ara", "fas", "tur", "deu", "ota_dict"], target_script="Arabic",
        desc="Zenker 1876 Turkish-Arabic-Persian dictionary Vol. 2 (3-column layout, split top/bottom).",
    ),
    "zenker_v3": dict(
        work_id="archiveorg:bub_gb_mq7fsjz-BhcC",
        overlay_source_id="reocr_ia", overlay_work_id="reocr_ia:zenker_v3",
        overlay_title="J. Th. Zenker (1866), Türkisch-Arabisch-Persisches Handwörterbuch Vol. 1, second copy (Chandra OCR 2)",
        overlay_language="Ottoman Turkish / Arabic / Persian / French / German", overlay_period="Ottoman (1866)",
        overlay_date_from=1866, overlay_date_to=1866, overlay_date_text="1866 Leipzig print",
        overlay_url="https://archive.org/details/bub_gb_mq7fsjz-BhcC",
        overlay_licence="Public Domain (1866 Leipzig print; Archive.org)",
        raw_path="raw/archiveorg/0c2bb6c9ad_download__bub_gb_mq7fsjz-BhcC__bub_gb_mq7fsjz-BhcC.pdf",
        default_engine="chandra2", tess_langs="ara+fra+deu", dpi=350, layout="1col",
        vert_tiles=2, xmax_frac=1.0, script="Arabic + Latin (French/German)",
        score_langs=["ara", "fas", "tur", "deu", "ota_dict"], target_script="Arabic",
        desc="Zenker Turkish-Arabic-Persian dictionary compact scan (3-column layout, 350 DPI, split top/bottom).",
    ),
    "vambery_1867": dict(
        work_id="pd_turkic:10522453bsb",
        overlay_source_id="reocr_ia", overlay_work_id="reocr_ia:vambery_1867",
        overlay_title="H. Vámbéry (1867), Ćagataische Sprachstudien (BSB/Archive.org; Chandra OCR 2)",
        overlay_language="Chagatai / German", overlay_period="Chagatai (1867)",
        overlay_date_from=1867, overlay_date_to=1867, overlay_date_text="1867 Leipzig print",
        overlay_url="https://archive.org/details/10522453bsb",
        overlay_licence="Public Domain (1867 Leipzig print; BSB/Archive.org)",
        raw_path="raw/pd_turkic/aef3db3642_download__10522453bsb__10522453bsb_text.pdf",
        default_engine="chandra2", tess_langs="deu+ara", dpi=72, layout="2col",
        vert_tiles=1, xmax_frac=1.0, script="Arabic (Chagatai) + Latin (German)",
        score_langs=["deu", "ara", "tur"], target_script="Arabic",
        desc="Vambery 1867 Cagataische Sprachstudien (high-pt BSB PDF, 72 DPI = ~1965x3035px).",
    ),
    "vambery_1870": dict(
        work_id="archiveorg:uigurischesprach00vmuoft",
        overlay_source_id="reocr_ia", overlay_work_id="reocr_ia:vambery_1870",
        overlay_title="H. Vámbéry (1870), Uigurische Sprachmonumente und das Kudatku Bilik (Chandra OCR 2)",
        overlay_language="Old Uyghur / Karakhanid / German", overlay_period="Karakhanid (1069; ed. 1870)",
        overlay_date_from=1870, overlay_date_to=1870, overlay_date_text="1870 Innsbruck print",
        overlay_url="https://archive.org/details/uigurischesprach00vmuoft",
        overlay_licence="Public Domain (1870 print; Archive.org)",
        raw_path="raw/archiveorg/230904cb2a_download__uigurischesprach00vmuoft__uigurischesprach00vmuoft.pdf",
        default_engine="chandra2", tess_langs="deu+ara", dpi=220, layout="1col",
        vert_tiles=1, xmax_frac=1.0, script="Latin + Arabic/Uyghur",
        score_langs=["deu", "tur"], target_script="Latin",
        desc="Vambery 1870 Uigurische Sprachmonumente und das Kudatku Bilik.",
    ),
    "budagov_1869": dict(
        work_id="pd_turkic:sravnitelniy-slovar-turetsko-tatarskih-nareciy",
        overlay_source_id="reocr_ia", overlay_work_id="reocr_ia:budagov_1869",
        overlay_title="L. Z. Budagov (1869), Sravnitel'nyj slovar' turecko-tatarskih narečij (Chandra OCR 2)",
        overlay_language="Comparative Turkic / Russian / Arabic script", overlay_period="Comparative Turkic (1869)",
        overlay_date_from=1869, overlay_date_to=1869, overlay_date_text="1869 St. Petersburg print",
        overlay_url="https://archive.org/details/sravnitelniy-slovar-turetsko-tatarskih-nareciy",
        overlay_licence="Public Domain (1869 St. Petersburg print; Archive.org)",
        raw_path="raw/pd_turkic/7c09b9c969_download__sravnitelniy-slovar-turetsko-tatarskih-nareciy__Sravnitel%27niy%20slovar%27%20turetsko-tatarskih%20narec%CC%A7iy_text.pdf",
        default_engine="chandra2", tess_langs="rus+ara", dpi=200, layout="spread",
        vert_tiles=1, xmax_frac=1.0, script="Arabic + Cyrillic (Russian)",
        score_langs=["ara", "tur"], target_script="Arabic",
        desc="Budagov 1869 Comparative Dictionary of Turkic-Tatar Dialects (2-page spread).",
    ),
    # --- Wave 5: Major 19th-century Ottoman Turkish dictionaries (Chandra OCR 2) ---
    "lehce_osmani_v1": dict(
        work_id="pd_turkic:lehceiosmani01ahmauoft",
        overlay_source_id="reocr_ia", overlay_work_id="reocr_ia:lehce_osmani_v1",
        overlay_title="Ahmed Vefik Paşa (1876), Lehce-i ʿOsmânî, Vol. 1 (Chandra OCR 2)",
        overlay_language="Ottoman Turkish", overlay_period="Ottoman (late 19th c., 1876)",
        overlay_date_from=1876, overlay_date_to=1876, overlay_date_text="1293/1876 Istanbul print",
        overlay_url="https://archive.org/details/lehceiosmani01ahmauoft",
        overlay_licence="Public Domain (1876 Istanbul print; Univ. of Toronto / Archive.org)",
        raw_path="raw/pd_turkic/7493a4534f_download__lehceiosmani01ahmauoft__lehceiosmani01ahmauoft.pdf",
        default_engine="chandra2", tess_langs="ara+fas", dpi=250, layout="1col",
        vert_tiles=1, xmax_frac=1.0, script="Arabic (Ottoman Turkish)",
        score_langs=["ara", "tur", "ota_dict"], target_script="Arabic",
        desc="Ahmed Vefik Pasa 1876 Lehce-i Osmani Vol. 1 (624 pages, crisp 1-column Ottoman naskh).",
    ),
    "lehce_osmani_v2": dict(
        work_id="pd_turkic:lehceiosmani02ahmauoft",
        overlay_source_id="reocr_ia", overlay_work_id="reocr_ia:lehce_osmani_v2",
        overlay_title="Ahmed Vefik Paşa (1876), Lehce-i ʿOsmânî, Vol. 2 (Chandra OCR 2)",
        overlay_language="Ottoman Turkish", overlay_period="Ottoman (late 19th c., 1876)",
        overlay_date_from=1876, overlay_date_to=1876, overlay_date_text="1293/1876 Istanbul print",
        overlay_url="https://archive.org/details/lehceiosmani02ahmauoft",
        overlay_licence="Public Domain (1876 Istanbul print; Univ. of Toronto / Archive.org)",
        raw_path="raw/pd_turkic/a49388b14c_download__lehceiosmani02ahmauoft__lehceiosmani02ahmauoft.pdf",
        default_engine="chandra2", tess_langs="ara+fas", dpi=250, layout="1col",
        vert_tiles=1, xmax_frac=1.0, script="Arabic (Ottoman Turkish)",
        score_langs=["ara", "tur", "ota_dict"], target_script="Arabic",
        desc="Ahmed Vefik Pasa 1876 Lehce-i Osmani Vol. 2 (694 pages, crisp 1-column Ottoman naskh).",
    ),
    "kamusu_turki_1900": dict(
        work_id="archiveorg:kamusu-turki",
        overlay_source_id="reocr_ia", overlay_work_id="reocr_ia:kamusu_turki_1900",
        overlay_title="Şemseddin Sâmî (1899–1900), Kâmûs-ı Türkî (Chandra OCR 2)",
        overlay_language="Ottoman Turkish", overlay_period="Ottoman (late 19th c., 1899–1900)",
        overlay_date_from=1899, overlay_date_to=1900, overlay_date_text="1317/1899–1900 İkdâm Matbaası",
        overlay_url="https://archive.org/details/kamusu-turki",
        overlay_licence="Public Domain (1899–1900 Istanbul print; Archive.org)",
        raw_path="raw/archiveorg/6d9f36c334_download__kamusu-turki__kamusu-turki_text.pdf",
        default_engine="chandra2", tess_langs="ara+fas", dpi=220, layout="3col_rtl",
        vert_tiles=1, xmax_frac=1.0, script="Arabic (Ottoman Turkish)",
        score_langs=["ara", "tur", "ota_dict"], target_script="Arabic",
        desc="Semseddin Sami 1899-1900 Kamus-i Turki (1,578 pages, 3-column RTL Ottoman print with printed vertical rules).",
    ),
    # --- Wave 6: Classic Ottoman, Comparative Turkic & Persian Donor Dictionaries (Chandra OCR 2) ---
    "vambery_1878": dict(
        work_id="archiveorg:etymologischesw00vmuoft",
        overlay_source_id="reocr_ia", overlay_work_id="reocr_ia:vambery_1878",
        overlay_title="H. Vámbéry (1878), Etymologisches Wörterbuch der Turko-Tatarischen Sprachen (Chandra OCR 2)",
        overlay_language="Comparative Turkic / German", overlay_period="Comparative Turkic (1878)",
        overlay_date_from=1878, overlay_date_to=1878, overlay_date_text="1878 Leipzig print",
        overlay_url="https://archive.org/details/etymologischesw00vmuoft",
        overlay_licence="Public Domain (1878 Leipzig print; Univ. of Toronto / Archive.org)",
        raw_path="raw/archiveorg/b37402d752_download__etymologischesw00vmuoft__etymologischesw00vmuoft.pdf",
        default_engine="chandra2", tess_langs="deu+ara", dpi=250, layout="1col",
        vert_tiles=1, xmax_frac=1.0, script="Latin (German & Turkic transcription) + Arabic",
        score_langs=["deu", "tur"], target_script="Latin",
        desc="Vambery 1878 Etymologisches Worterbuch der Turko-Tatarischen Sprachen (264 pages, crisp 1-column).",
    ),
    "burhan_1283": dict(
        work_id="nis_cited:burhan_1283",
        overlay_source_id="reocr_ia", overlay_work_id="reocr_ia:burhan_1283",
        overlay_title="Lugât-ı Burhân-ı Kâtı' (İstanbul, Matbaa-i Osmâniye 1302 H. / 1884–85; Chandra OCR 2)",
        overlay_language="Ottoman Turkish / Persian", overlay_period="Ottoman (1884–85 print)",
        overlay_date_from=1884, overlay_date_to=1885, overlay_date_text="1302/1884–85 Istanbul print (colophon, printed p. 495)",
        overlay_url="https://archive.org/details/Lugat-iBurhan-iKat",
        overlay_licence="Public Domain (1884–85 Ottoman print; TBMM / Archive.org)",
        raw_path="corpus/staging/wave6_dicts/burhan_1283.pdf",
        default_engine="chandra2", tess_langs="ara+fas", dpi=220, layout="2col_rtl",
        vert_tiles=1, xmax_frac=1.0, script="Arabic (Ottoman Turkish & Persian)",
        score_langs=["ara", "fas", "tur", "ota_dict"], target_script="Arabic",
        desc="Lugat-i Burhan-i Kati 1302 AH print (498 pages, 2-column RTL tabular layout with double central rule).",
    ),
    "ahteri_1847": dict(
        work_id="nis_cited:ahteri_1847",
        overlay_source_id="reocr_ia", overlay_work_id="reocr_ia:ahteri_1847",
        overlay_title="Ahterî Mustafa Karahisârî, Ahterî-i Kebîr (1545; 1847 / 1263 H. print; Chandra OCR 2)",
        overlay_language="Ottoman Turkish / Arabic", overlay_period="Ottoman (1545; 1847 print)",
        overlay_date_from=1545, overlay_date_to=1847, overlay_date_text="composed 1545; 1263/1847 Dâru't-Tıbâati'l-Âmire print",
        overlay_url="https://archive.org/details/ahteriyikebir00ahte",
        overlay_licence="Public Domain (1847 Istanbul print; Archive.org)",
        raw_path="corpus/staging/wave6_dicts/ahteri_1847.pdf",
        default_engine="chandra2", tess_langs="ara", dpi=150, layout="1col",
        vert_tiles=2, xmax_frac=1.0, script="Arabic (Ottoman Turkish & Arabic)",
        score_langs=["ara", "tur", "ota_dict"], target_script="Arabic",
        desc="Ahteri-i Kebir 1847 Istanbul folio (720 pages, 33-line dense 1-col Ottoman naskh, split vertically 2 tiles at 150 DPI).",
    ),
    "radloff_v3": dict(
        work_id="archiveorg:opytslovariatiu03radlgoog",
        overlay_source_id="reocr_ia", overlay_work_id="reocr_ia:radloff_v3",
        overlay_title="W. Radloff (1899), Versuch eines Wörterbuches der Türk-Dialecte, Bd. II, 2. Hälfte (Chandra OCR 2)",
        overlay_language="Comparative Turkic / Russian / German / Arabic", overlay_period="Comparative Turkic (1899)",
        overlay_date_from=1899, overlay_date_to=1899, overlay_date_text="1899 St. Petersburg print",
        overlay_url="https://archive.org/details/opytslovariatiu03radlgoog",
        overlay_licence="Public Domain (1899 St. Petersburg print; Archive.org)",
        raw_path="raw/archiveorg/2ccbec004e_download__opytslovariatiu03radlgoog__opytslovariatiu03radlgoog.pdf",
        default_engine="chandra2", tess_langs="rus+deu+ara", dpi=180, layout="2col",
        vert_tiles=1, xmax_frac=1.0, script="Cyrillic + Latin (German) + Arabic + Uyghur + Hebrew + Armenian",
        score_langs=["deu", "ara", "tur"], target_script="Latin",
        desc="Radloff Versuch Bd. II 2nd half (459 pages; ZERO OCR in base corpus; 2-column multi-script).",
    ),
    "radloff_v2": dict(
        work_id="archiveorg:opytslovariatiu02radlgoog",
        overlay_source_id="reocr_ia", overlay_work_id="reocr_ia:radloff_v2",
        overlay_title="W. Radloff (1893), Versuch eines Wörterbuches der Türk-Dialecte, Bd. I, 1. Hälfte (Chandra OCR 2)",
        overlay_language="Comparative Turkic / Russian / German / Arabic", overlay_period="Comparative Turkic (1893)",
        overlay_date_from=1893, overlay_date_to=1893, overlay_date_text="1893 St. Petersburg print",
        overlay_url="https://archive.org/details/opytslovariatiu02radlgoog",
        overlay_licence="Public Domain (1893 St. Petersburg print; Archive.org)",
        raw_path="raw/archiveorg/4fd784cd6e_download__opytslovariatiu02radlgoog__opytslovariatiu02radlgoog_text.pdf",
        default_engine="chandra2", tess_langs="rus+deu+ara", dpi=220, layout="2col",
        vert_tiles=1, xmax_frac=1.0, script="Cyrillic + Latin (German) + Arabic + Uyghur",
        score_langs=["deu", "ara", "tur"], target_script="Latin",
        desc="Radloff Versuch Bd. I 1st half (518 pages; 2-column multi-script).",
    ),
    "radloff_v0": dict(
        work_id="archiveorg:opytslovariatiu00radlgoog",
        overlay_source_id="reocr_ia", overlay_work_id="reocr_ia:radloff_v0",
        overlay_title="W. Radloff (1893), Versuch eines Wörterbuches der Türk-Dialecte, Bd. I, 2. Hälfte (Chandra OCR 2)",
        overlay_language="Comparative Turkic / Russian / German / Arabic", overlay_period="Comparative Turkic (1893)",
        overlay_date_from=1893, overlay_date_to=1893, overlay_date_text="1893 St. Petersburg print",
        overlay_url="https://archive.org/details/opytslovariatiu00radlgoog",
        overlay_licence="Public Domain (1893 St. Petersburg print; Archive.org)",
        raw_path="raw/archiveorg/dd0ba03a94_download__opytslovariatiu00radlgoog__opytslovariatiu00radlgoog_text.pdf",
        default_engine="chandra2", tess_langs="rus+deu+ara", dpi=220, layout="2col",
        vert_tiles=1, xmax_frac=1.0, script="Cyrillic + Latin (German) + Arabic + Uyghur",
        score_langs=["deu", "ara", "tur"], target_script="Latin",
        desc="Radloff Versuch Bd. I 2nd half (554 pages; 2-column multi-script).",
    ),
    "radloff_v1": dict(
        work_id="archiveorg:opytslovariatiu01radlgoog",
        overlay_source_id="reocr_ia", overlay_work_id="reocr_ia:radloff_v1",
        overlay_title="W. Radloff (1899), Versuch eines Wörterbuches der Türk-Dialecte, Bd. II, 1. Hälfte (Chandra OCR 2)",
        overlay_language="Comparative Turkic / Russian / German / Arabic", overlay_period="Comparative Turkic (1899)",
        overlay_date_from=1899, overlay_date_to=1899, overlay_date_text="1899 St. Petersburg print",
        overlay_url="https://archive.org/details/opytslovariatiu01radlgoog",
        overlay_licence="Public Domain (1899 St. Petersburg print; Archive.org)",
        raw_path="raw/archiveorg/74c6146083_download__opytslovariatiu01radlgoog__opytslovariatiu01radlgoog_text.pdf",
        default_engine="chandra2", tess_langs="rus+deu+ara", dpi=220, layout="2col",
        vert_tiles=1, xmax_frac=1.0, script="Cyrillic + Latin (German) + Arabic + Uyghur",
        score_langs=["deu", "ara", "tur"], target_script="Latin",
        desc="Radloff Versuch Bd. II 1st half (536 pages; 2-column multi-script).",
    ),
    "steingass_1892": dict(
        work_id="archiveorg:AComprehensivePersian-EnglishDictionary-FrancisJosephSteingass",
        overlay_source_id="reocr_ia", overlay_work_id="reocr_ia:steingass_1892",
        overlay_title="F. Steingass (1892), A Comprehensive Persian-English Dictionary (Chandra OCR 2)",
        overlay_language="Persian / Arabic / English", overlay_period="Donor-language lexicon (1892)",
        overlay_date_from=1892, overlay_date_to=1892, overlay_date_text="1892 London print (1963 reprint)",
        overlay_url="https://archive.org/details/AComprehensivePersian-EnglishDictionary-FrancisJosephSteingass",
        overlay_licence="Public Domain (1892 London print; Archive.org)",
        raw_path="raw/archiveorg/95fa50f378_download__AComprehensivePersian-EnglishDictionary-FrancisJosephSteingass__Francis_Joseph_Steingass_A_comprehensive_Persian-English_dictionary%2C_Inclu",
        default_engine="chandra2", tess_langs="eng+fas+ara", dpi=220, layout="2col",
        vert_tiles=1, xmax_frac=1.0, script="Arabic (Persian) + Latin (English & transliteration)",
        score_langs=["eng", "fas", "ara"], target_script="Arabic",
        desc="Steingass 1892 Comprehensive Persian-English Dictionary (1,545 pages, 2-column).",
    ),
    # --- Wave 7: Late Ottoman / Early Republican Ottoman-script dictionaries (Chandra OCR 2) ---
    "toven_1924": dict(
        work_id="modern_dict:toven_yeni_turkce_lugat_1924",
        overlay_source_id="reocr_ia", overlay_work_id="reocr_ia:toven_1924",
        overlay_title="Mehmed Bahaeddin Toven (1924), Yeni Türkçe Lûgat (Chandra OCR 2)",
        overlay_language="Ottoman Turkish / Early Republican Turkish", overlay_period="Early Republican / Late Ottoman (1924)",
        overlay_date_from=1924, overlay_date_to=1924, overlay_date_text="1340/1924 Istanbul (Evkaf-ı İslâmiye Matbaası)",
        overlay_url="https://archive.org/details/yeni-turkce-lugat",
        overlay_licence="Public Domain (1924 Istanbul print; Archive.org)",
        raw_path="corpus/staging/modern_sources/m2/yeni-turkce-lugat/Yeni Türkçe Lûgat.pdf",
        default_engine="chandra2", tess_langs="ara+fas", dpi=300, layout="4col_rtl",
        vert_tiles=1, xmax_frac=1.0, script="Arabic (Ottoman Turkish with hareke)",
        score_langs=["ara", "tur", "ota_dict"], target_script="Arabic",
        desc="M. B. Toven 1924 Yeni Turkce Lugat (414 double-spread pages, 4col RTL Ottoman with hareke).",
    ),
    "lugat_tibbiye_1873": dict(
        work_id="modern_dict:lugat_i_tibbiye_1873",
        overlay_source_id="reocr_ia", overlay_work_id="reocr_ia:lugat_tibbiye_1873",
        overlay_title="Cemiyet-i Tıbbiye-i Osmaniye (1873), Lugat-i Tıbbiye (Chandra OCR 2)",
        overlay_language="French / Ottoman Turkish", overlay_period="Ottoman (late 19th c., 1873)",
        overlay_date_from=1873, overlay_date_to=1873, overlay_date_text="1290/1873 Istanbul (Mekteb-i Tıbbiye-i Şâhâne)",
        overlay_url="https://archive.org/details/b3009396x",
        overlay_licence="Public Domain (1873 Istanbul print; Wellcome / Archive.org)",
        raw_path="corpus/staging/modern_sources/m2/b3009396x/b3009396x.pdf",
        default_engine="chandra2", tess_langs="fra+ara", dpi=240, layout="1col",
        vert_tiles=1, xmax_frac=1.0, script="Latin (French) + Arabic (Ottoman Turkish)",
        score_langs=["fra", "ara", "tur"], target_script="Arabic",
        desc="Lugat-i Tibbiye 1873 (656 pages, row-aligned bilingual French + Ottoman Arabic medical lexicon).",
    ),
}

GROUPS: dict[str, list[str]] = {
    "selaniki_ipsirli": ["selaniki_vol1", "selaniki_vol2"],
    "meninski_all": ["meninski_comp", "meninski_thes1", "meninski_thes2", "meninski_thes3", "meninski_thes4", "meninski_gram"],
    "ducange_all": ["ducange_ifnl", "ducange_aohy"],
    "redhouse_all": ["redhouse1", "redhouse2"],
    "boerio_all": ["boerio_1867", "boerio_1829"],
    "tbmm_press": [
        "tbmm_takvim_1831",
        "tbmm_tercuman_1861",
        "tbmm_tasvir_1862",
        "tbmm_mecmua_1862",
        "tbmm_basiret_1869",
        "tbmm_servet_1891",
    ],
    "chandra_dicts": [
        "pavet",
        "meninski_comp",
        "ducange_ifnl",
        "ducange_aohy",
        "meninski_thes1",
        "meninski_thes2",
        "meninski_thes3",
        "meninski_thes4",
        "meninski_gram",
    ],
    "wave3_tesseract": [
        "doerfer_tezcan_khalaj_1980",
        "turan_bahsayis_oguz",
        "toparli_kipcak_2007",
        "rasanen_vewt_1969",
        "sevortyan_estja1",
        "sevortyan_estja2b",
        "sevortyan_estja3",
        "sevortyan_estja4zhj",
        "sevortyan_estja5k",
    ],
    "wave3_chandra": [
        "tbmm_ikdam_makalat",
        "tbmm_tercuman_hakikat_c1",
        "tbmm_naima_c1",
        "tbmm_naima_c2",
        "ia_tarih_i_rasid",
        "ia_tarih_i_pecevi_v1",
        "ia_evliya_celebi_v1",
        "houtsma_1894_kipchak",
        "battal_ibni_muhenna_1934",
    ],
    "wave4_dicts": [
        "budagov_1869",
        "vambery_1867",
        "vambery_1870",
        "zenker_v1",
        "zenker_v2",
        "zenker_v3",
    ],
    "wave5_ottoman_dicts": [
        "lehce_osmani_v1",
        "lehce_osmani_v2",
        "kamusu_turki_1900",
    ],
    "wave6_classic_dicts": [
        "vambery_1878",
        "burhan_1283",
        "ahteri_1847",
        "radloff_v3",
        "radloff_v2",
        "radloff_v0",
        "radloff_v1",
    ],
    "wave6b_donor_dicts": [
        "steingass_1892",
    ],
    "wave7_modern_ottoman": [
        "toven_1924",
        "lugat_tibbiye_1873",
    ],
}


def resolve_job_pages(job: str) -> list[tuple[Path, int, str]]:
    """Return 1-indexed list of (pdf_path, 1-based page_in_pdf, rel_pdf_path) for single-PDF or multi-PDF jobs."""
    import pymupdf

    j = JOBS[job]
    out: list[tuple[Path, int, str]] = []
    if j.get("raw_dir"):
        d = ROOT / j["raw_dir"]
        if not d.exists():
            return out
        for pdf in sorted(d.glob("*.pdf")):
            rel = str(pdf.relative_to(ROOT))
            doc = pymupdf.open(pdf)
            n = doc.page_count
            doc.close()
            for p in range(1, n + 1):
                out.append((pdf, p, rel))
    elif j.get("raw_path"):
        pdf = ROOT / j["raw_path"]
        if pdf.exists():
            doc = pymupdf.open(pdf)
            n = doc.page_count
            doc.close()
            for p in range(1, n + 1):
                out.append((pdf, p, j["raw_path"]))
    return out


# ---------------------------------------------------------------------------
# Helpers: page parsing, image layout splitting, HTML -> plain text
# ---------------------------------------------------------------------------
def parse_pages(spec: str | None, total: int) -> list[int]:
    """Parse '1-20', '50,100,150', or '1-5,10,20-25' into sorted 1-based page numbers."""
    if not spec:
        return list(range(1, total + 1))
    out: set[int] = set()
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            lo, hi = part.split("-", 1)
            for p in range(max(1, int(lo)), min(total, int(hi)) + 1):
                out.add(p)
        else:
            p = int(part)
            if 1 <= p <= total:
                out.add(p)
    return sorted(out)


def html_to_text(s: str) -> str:
    s = re.sub(r"<br\s*/?>", "\n", s, flags=re.I)
    s = re.sub(r"</(p|div|li|h[1-6]|tr)>", "\n", s, flags=re.I)
    s = re.sub(r"<[^>]+>", "", s)
    s = html.unescape(s)
    s = re.sub(r"[ \t]+\n", "\n", s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()


def find_gutter_x(img, lo_frac: float = 0.42, hi_frac: float = 0.58) -> int:
    """Find the vertical gutter (minimum ink density) near the horizontal center."""
    import numpy as np

    g = np.asarray(img.convert("L"), dtype=np.float32)
    h, w = g.shape
    x0, x1 = int(w * lo_frac), int(w * hi_frac)
    band = g[int(h * 0.12):int(h * 0.88), x0:x1]
    thr = float(np.percentile(band, 50)) - 25.0
    ink = (band < thr).mean(axis=0)
    k = min(9, max(3, len(ink) // 20))
    sm = np.convolve(ink, np.ones(k) / k, mode="same")
    return x0 + int(np.argmin(sm))


def find_split_y(col_img, lo_frac: float = 0.42, hi_frac: float = 0.58) -> int:
    """Find an inter-line horizontal white valley near the vertical middle of a column."""
    import numpy as np

    g = np.asarray(col_img.convert("L"), dtype=np.float32)
    h, w = g.shape
    y0, y1 = int(h * lo_frac), int(h * hi_frac)
    band = g[y0:y1, int(w * 0.05):int(w * 0.95)]
    thr = float(np.percentile(band, 50)) - 25.0
    ink = (band < thr).mean(axis=1)
    sm = np.convolve(ink, np.ones(7) / 7, mode="same")
    return y0 + int(np.argmin(sm))


def split_2col_rtl(img, lo_frac: float = 0.42, hi_frac: float = 0.58) -> tuple[list[Any], dict[str, Any]]:
    """Detect the central printed vertical rule (single or double) of a 2-column RTL Ottoman
    dictionary/lithograph page, lightly deskew if tilted, and return [right_col, left_col] in RTL order.
    Falls back to single-column [img] on title/preface pages lacking a central rule.
    """
    import numpy as np
    from PIL import Image

    g = np.asarray(img.convert("L"))
    h, w = g.shape
    y0, y1 = int(h * 0.12), int(h * 0.88)
    dark = g[y0:y1, :] < 180
    bh, bw = dark.shape
    dark_sub = dark[::2, :]
    ys_sub = (np.arange(len(dark_sub)) - len(dark_sub) / 2.0) / max(1.0, len(dark_sub) / 2.0)
    d3 = dark_sub.copy()
    d3[:, 1:] |= dark_sub[:, :-1]
    d3[:, :-1] |= dark_sub[:, 1:]
    row_idx = np.arange(len(ys_sub))[:, None]

    lo, hi = int(bw * lo_frac), int(bw * hi_frac)
    xs = np.arange(lo, hi)
    best = (-1.0, (lo + hi) // 2, 0)
    for dx in range(-22, 23, 2):
        shifts = np.round(ys_sub * (dx / 2.0)).astype(int)
        cols = np.clip(xs[None, :] + shifts[:, None], 0, bw - 1)
        scores = d3[row_idx, cols].mean(axis=0)
        i = int(np.argmax(scores))
        sc = float(scores[i])
        if sc > best[0]:
            best = (sc, int(xs[i]), dx)
    sc, xc, dxc = best
    if sc < 0.45:
        return [img], {"rtl_2col_fallback": "1col", "rule_score": round(sc, 3)}

    angle_deg = 0.0
    if abs(dxc) >= 4:
        angle_deg = -math.degrees(math.atan2(dxc, bh))
        arr = np.asarray(img.convert("RGB"))
        bg = tuple(int(np.median(arr[::10, ::10, c])) for c in range(3))
        img = img.rotate(angle_deg, resample=Image.Resampling.BICUBIC, fillcolor=bg)
        g2 = np.asarray(img.convert("L"))[y0:y1, :]
        d2 = g2 < 180
        d2w = d2.copy()
        d2w[:, 1:] |= d2[:, :-1]
        d2w[:, :-1] |= d2[:, 1:]
        proj = d2w.mean(axis=0)
        xc = lo + int(np.argmax(proj[lo:hi]))
        sc = float(proj[xc])

    # Center between double printed rule if present (within +-16 px)
    g3 = np.asarray(img.convert("L"))[y0:y1, :]
    p3 = (g3 < 180).mean(axis=0)
    win_lo, win_hi = max(lo, xc - 16), min(hi, xc + 17)
    rule_xs = [x for x in range(win_lo, win_hi) if p3[x] >= 0.35]
    if len(rule_xs) >= 2:
        xc = (rule_xs[0] + rule_xs[-1]) // 2

    pad = 2
    cols = [
        img.crop((max(0, xc - pad), 0, w, h)),  # Right half (RTL col 0)
        img.crop((0, 0, min(w, xc + pad), h)),  # Left half  (RTL col 1)
    ]
    return cols, {"rule_x": xc, "rule_score": round(sc, 3), "deskew_deg": round(angle_deg, 2)}


def split_3col_rtl(img) -> tuple[list[Any], dict[str, Any]]:
    """Detect the 2 vertical printed rules of a 3-column RTL Ottoman dictionary page,
    lightly deskew if tilted, and return [right_col, center_col, left_col] in RTL order.
    Falls back to single-column [img] on title/preface pages that lack printed column rules.
    """
    import numpy as np
    from PIL import Image

    g = np.asarray(img.convert("L"))
    h, w = g.shape
    y0, y1 = int(h * 0.14), int(h * 0.88)
    dark = g[y0:y1, :] < 180
    bh, bw = dark.shape
    dark_sub = dark[::2, :]
    ys_sub = (np.arange(len(dark_sub)) - len(dark_sub) / 2.0) / max(1.0, len(dark_sub) / 2.0)
    d3 = dark_sub.copy()
    d3[:, 1:] |= dark_sub[:, :-1]
    d3[:, :-1] |= dark_sub[:, 1:]
    row_idx = np.arange(len(ys_sub))[:, None]

    def _find_rule(lo_frac: float, hi_frac: float) -> tuple[float, int, int]:
        lo, hi = int(bw * lo_frac), int(bw * hi_frac)
        best = (-1.0, (lo + hi) // 2, 0)
        xs = np.arange(lo, hi)
        for dx in range(-22, 23, 2):
            shifts = np.round(ys_sub * (dx / 2.0)).astype(int)
            cols = np.clip(xs[None, :] + shifts[:, None], 0, bw - 1)
            scores = d3[row_idx, cols].mean(axis=0)
            i = int(np.argmax(scores))
            sc = float(scores[i])
            if sc > best[0]:
                best = (sc, int(xs[i]), dx)
        return best

    s1, x1, dx1 = _find_rule(0.28, 0.44)
    s2, x2, dx2 = _find_rule(0.57, 0.74)
    if s1 < 0.45 and s2 < 0.45:
        return [img], {"rtl_3col_fallback": "1col", "rule_scores": [round(s1, 3), round(s2, 3)]}

    avg_dx = (dx1 + dx2) / 2.0 if (s1 >= 0.45 and s2 >= 0.45) else (dx1 if s1 >= 0.45 else dx2)
    angle_deg = 0.0
    if abs(avg_dx) >= 4:
        angle_deg = -math.degrees(math.atan2(avg_dx, bh))
        arr = np.asarray(img.convert("RGB"))
        bg = tuple(int(np.median(arr[::10, ::10, c])) for c in range(3))
        img = img.rotate(angle_deg, resample=Image.Resampling.BICUBIC, fillcolor=bg)
        g2 = np.asarray(img.convert("L"))[y0:y1, :]
        d2 = g2 < 180
        d2w = d2.copy()
        d2w[:, 1:] |= d2[:, :-1]
        d2w[:, :-1] |= d2[:, 1:]
        proj = d2w.mean(axis=0)
        lo1, hi1 = int(w * 0.28), int(w * 0.44)
        lo2, hi2 = int(w * 0.57), int(w * 0.74)
        x1 = lo1 + int(np.argmax(proj[lo1:hi1]))
        x2 = lo2 + int(np.argmax(proj[lo2:hi2]))
        s1, s2 = float(proj[x1]), float(proj[x2])

    if s1 < 0.45:
        x1 = int(w * 0.34)
    if s2 < 0.45:
        x2 = int(w * 0.66)
    pad = 4
    cols = [
        img.crop((max(0, x2 - pad), 0, w, h)),             # Rightmost column (RTL col 0)
        img.crop((max(0, x1 - pad), 0, min(w, x2 + pad), h)),  # Center column (RTL col 1)
        img.crop((0, 0, min(w, x1 + pad), h)),             # Leftmost column (RTL col 2)
    ]
    return cols, {"rules_x": [x1, x2], "rule_scores": [round(s1, 3), round(s2, 3)], "deskew_deg": round(angle_deg, 2)}


def split_page_images(img, layout: str, xmax_frac: float = 1.0, vert_tiles: int = 1,
                      max_side: int | None = None) -> tuple[list[tuple[int, Any]], dict]:
    """Return list of (col_idx, PIL.Image) tiles and layout metadata."""
    from PIL import Image

    w, h = img.size
    if xmax_frac < 1.0:
        img = img.crop((0, 0, int(w * xmax_frac), h))
        w, h = img.size

    meta: dict[str, Any] = {"size": [w, h], "layout": layout, "vert_tiles": vert_tiles}

    if layout == "spread":
        # Only split landscape spreads; portrait pages (covers/titles) stay single-column
        if w > h * 1.05:
            gx = find_gutter_x(img, 0.44, 0.56)
            meta["gutter_x"] = gx
            cols = [img.crop((0, 0, gx, h)), img.crop((gx, 0, w, h))]
        else:
            meta["spread_portrait_single"] = True
            cols = [img]
    elif layout == "2col":
        gx = find_gutter_x(img, 0.40, 0.60)
        pad = max(8, w // 150)
        meta["gutter_x"] = gx
        cols = [
            img.crop((0, 0, min(w, gx + pad), h)),
            img.crop((max(0, gx - pad), 0, w, h)),
        ]
    elif layout == "2col_rtl":
        cols, rmeta = split_2col_rtl(img)
        meta.update(rmeta)
    elif layout == "3col":
        g1 = find_gutter_x(img, 0.27, 0.42)
        g2 = find_gutter_x(img, 0.58, 0.73)
        pad = max(8, w // 150)
        meta["gutters_x"] = [g1, g2]
        cols = [
            img.crop((0, 0, min(w, g1 + pad), h)),
            img.crop((max(0, g1 - pad), 0, min(w, g2 + pad), h)),
            img.crop((max(0, g2 - pad), 0, w, h)),
        ]
    elif layout == "3col_rtl":
        cols, rmeta = split_3col_rtl(img)
        meta.update(rmeta)
    elif layout == "4col":                # a double spread of two-column pages, left page first (e.g. Budagov)
        halves = [img]
        if w > h * 1.05:
            gx = find_gutter_x(img, 0.44, 0.56)
            meta["gutter_x"] = gx
            halves = [img.crop((0, 0, gx, h)), img.crop((gx, 0, w, h))]
        cols = []
        for half in halves:
            hw, hh = half.size
            sub_g = find_gutter_x(half, 0.40, 0.60)
            pad = max(6, hw // 150)
            cols += [half.crop((0, 0, min(hw, sub_g + pad), hh)), half.crop((max(0, sub_g - pad), 0, hw, hh))]
            meta.setdefault("sub_gutters_x", []).append(sub_g)
    elif layout == "4col_rtl":            # a double spread of two-column pages, right page first
        halves = [img]
        if w > h * 1.05:
            gx = find_gutter_x(img, 0.44, 0.56)
            meta["gutter_x"] = gx
            halves = [img.crop((gx, 0, w, h)), img.crop((0, 0, gx, h))]
        cols = []
        for half in halves:               # the rule stands off the middle: the outer margins are wider
            got, rmeta = split_2col_rtl(half, 0.34, 0.66)
            cols += got
            meta.setdefault("pages", []).append(rmeta)
    elif layout in ("1col", None):
        cols = [img]
    else:
        raise ValueError(f"unknown page layout {layout!r}")

    tiles: list[tuple[int, Any]] = []
    for ci, col in enumerate(cols):
        cw, ch = col.size
        if vert_tiles == 2:
            sy = find_split_y(col)
            sub = [col.crop((0, 0, cw, sy)), col.crop((0, sy, cw, ch))]
        else:
            sub = [col]
        for tile in sub:
            if max_side:
                tw, th = tile.size
                sc = min(1.0, max_side / max(tw, th))
                if sc < 1.0:
                    tile = tile.resize((int(tw * sc), int(th * sc)), Image.Resampling.LANCZOS)
            tiles.append((ci, tile))
    return tiles, meta


def job_out_dir(job: str, engine: str) -> Path:
    return OUT_ROOT / engine / job


def engine_slug(job: str, engine: str) -> tuple[str, str]:
    j = JOBS[job]
    if engine == "chandra2":
        return "reocr-chandra2-oq8", f"Chandra OCR 2 MLX ({CHANDRA_MODEL}, derived)"
    if engine == "qwen3vl":
        return "reocr-qwen3vl-8b-4bit", f"Qwen3-VL-8B-Instruct 4-bit MLX ({QWEN3VL_MODEL}, derived)"
    if engine == "tesseract":
        lg = j["tess_langs"].replace("+", "-")
        return f"reocr-tess-best-{lg}", f"Tesseract 5 re-OCR (derived), tessdata_best 4.1.0 {j['tess_langs']}"
    raise ValueError(f"Unknown engine: {engine}")


# ---------------------------------------------------------------------------
# Engine 1: Tesseract 5 tessdata_best (multi-process CPU)
# ---------------------------------------------------------------------------
_PDF_CACHE: dict[str, Any] = {}


def _tess_bytes(png_bytes: bytes, langs: str, psm: int = 4) -> str:
    env = dict(os.environ, OMP_THREAD_LIMIT="1")
    p = subprocess.run(
        [
            "tesseract",
            "stdin",
            "stdout",
            "--tessdata-dir",
            str(TESSDATA_BEST),
            "-l",
            langs,
            "--oem",
            "1",
            "--psm",
            str(psm),
        ],
        input=png_bytes,
        capture_output=True,
        env=env,
    )
    if p.returncode != 0:
        raise RuntimeError(p.stderr.decode(errors="replace")[-400:])
    return p.stdout.decode("utf-8", errors="replace").strip()


def _tess_worker(args: tuple) -> tuple[int, float, int]:
    import io
    import pymupdf
    from PIL import Image

    pdf_str, pg, out_dir_str, langs, dpi, layout, xmax_frac = args
    doc = _PDF_CACHE.get(pdf_str)
    if doc is None:
        doc = _PDF_CACHE[pdf_str] = pymupdf.open(pdf_str)

    t0 = time.time()
    pix = doc[pg - 1].get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY)
    img = Image.frombytes("L", (pix.width, pix.height), pix.samples)
    tiles, lmeta = split_page_images(img, layout=layout, xmax_frac=xmax_frac, vert_tiles=1)

    col_parts: dict[int, list[str]] = {}
    for ci, tile in tiles:
        buf = io.BytesIO()
        tile.save(buf, format="PNG")
        txt = _tess_bytes(buf.getvalue(), langs, psm=4)
        col_parts.setdefault(ci, []).append(txt)

    if len(col_parts) == 2:
        full_txt = ("\n\n".join(col_parts[0]).strip() + "\n\n" + "\n\n".join(col_parts[1]).strip()).strip()
    else:
        full_txt = "\n\n".join(col_parts.get(0, [])).strip()

    dt = time.time() - t0
    out_dir = Path(out_dir_str)
    tmp_txt = out_dir / f"p{pg:05d}.txt.part"
    tmp_txt.write_text(full_txt + ("\n" if full_txt else ""), encoding="utf-8")
    meta = {
        "page": pg,
        "engine": "tesseract",
        "langs": langs,
        "dpi": dpi,
        "seconds": round(dt, 2),
        "chars": len(full_txt),
        "layout": lmeta,
    }
    (out_dir / f"p{pg:05d}.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp_txt, out_dir / f"p{pg:05d}.txt")
    return pg, dt, len(full_txt)


def run_tesseract(job: str, pages: list[int], procs: int = 8, dpi_override: int | None = None) -> dict:
    j = JOBS[job]
    pdf = ROOT / j["raw_path"]
    dpi = dpi_override or j["dpi"]
    out_dir = job_out_dir(job, "tesseract")
    out_dir.mkdir(parents=True, exist_ok=True)
    todo = [pg for pg in pages if not (out_dir / f"p{pg:05d}.txt").exists()]
    (out_dir / "_job.json").write_text(
        json.dumps(
            {
                "job": job,
                "work_id": j["work_id"],
                "raw_path": j["raw_path"],
                "engine": "tesseract",
                "langs": j["tess_langs"],
                "dpi": dpi,
                "layout": j["layout"],
                "tessdata": str(TESSDATA_BEST.relative_to(ROOT)),
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"[tesseract] {job}: {len(pages)} requested, {len(todo)} todo ({procs} procs, {dpi} dpi, {j['tess_langs']})", flush=True)
    if not todo:
        return {"job": job, "engine": "tesseract", "done": 0, "seconds": 0.0}

    t0 = time.time()
    done = 0
    tasks = [(str(pdf), pg, str(out_dir), j["tess_langs"], dpi, j["layout"], j.get("xmax_frac", 1.0)) for pg in todo]
    with ProcessPoolExecutor(max_workers=procs) as ex:
        futs = [ex.submit(_tess_worker, t) for t in tasks]
        for fu in as_completed(futs):
            pg, dt, nch = fu.result()
            done += 1
            if done % 25 == 0 or done == len(todo):
                wall = time.time() - t0
                print(f"  {job}: {done}/{len(todo)} ({wall/done:.2f}s/pg wall, last p{pg} {nch} chars)", flush=True)
    wall = round(time.time() - t0, 2)
    return {"job": job, "engine": "tesseract", "done": done, "seconds": wall}


# ---------------------------------------------------------------------------
# Engine 2 & 3: MLX VLM OCR (`chandra2` / `qwen3vl`) on Apple Silicon Metal GPU
# ---------------------------------------------------------------------------
def run_mlx_vlm(job: str, engine: str, pages: list[int], dpi_override: int | None = None,
                max_side: int = 1400, max_tokens: int = 1600, repetition_penalty: float = 1.12,
                save_html: bool = False, loaded_model: tuple[Any, Any] | None = None) -> dict:
    import gc
    import tempfile
    import mlx.core as mx
    import pymupdf
    from PIL import Image
    from mlx_vlm import generate, load
    from mlx_vlm.prompt_utils import apply_chat_template

    j = JOBS[job]
    page_index = resolve_job_pages(job)
    dpi = dpi_override or j["dpi"]
    out_dir = job_out_dir(job, engine)
    out_dir.mkdir(parents=True, exist_ok=True)
    todo = [pg for pg in pages if 1 <= pg <= len(page_index) and not (out_dir / f"p{pg:05d}.txt").exists()]

    model_id = CHANDRA_MODEL if engine == "chandra2" else QWEN3VL_MODEL
    (out_dir / "_job.json").write_text(
        json.dumps(
            {
                "job": job,
                "work_id": j["work_id"],
                "raw_path": j.get("raw_path") or j.get("raw_dir"),
                "engine": engine,
                "model": model_id,
                "dpi": dpi,
                "layout": j["layout"],
                "vert_tiles": j.get("vert_tiles", 1),
                "xmax_frac": j.get("xmax_frac", 1.0),
                "max_side": max_side,
                "repetition_penalty": repetition_penalty,
                "total_pages": len(page_index),
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"[{engine}] {job}: {len(pages)} requested, {len(todo)} todo (model={model_id}, dpi={dpi}, tiles={j.get('vert_tiles',1)})", flush=True)
    if not todo:
        return {"job": job, "engine": engine, "done": 0, "seconds": 0.0}

    owns_model = loaded_model is None
    if loaded_model is None:
        t_load = time.time()
        model, processor = load(model_id)
        print(f"  Loaded {model_id} in {time.time() - t_load:.1f}s", flush=True)
    else:
        model, processor = loaded_model
    cfg = model.config

    if engine == "chandra2":
        prompt_text = CHANDRA_PROMPT
        strip_html = True
    else:
        prompt_text = (
            f"Transcribe all printed text in this page region verbatim from top to bottom. "
            f"Context: {j['desc']} "
            f"Preserve all original scripts (Arabic/Ottoman, polytonic Greek, Latin, German, French, Italian, Turkish) "
            f"and diacritics accurately. Modernize long-s (ſ) to s. Do not translate, summarize, or add commentary. Output plain text only."
        )
        strip_html = False

    open_docs: dict[Path, Any] = {}
    t00 = time.time()
    done = 0
    try:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            for pg in todo:
                pdf_path, pdf_pg, pdf_rel = page_index[pg - 1]
                doc = open_docs.get(pdf_path)
                if doc is None:
                    doc = open_docs[pdf_path] = pymupdf.open(pdf_path)
                t0 = time.time()
                pix = doc[pdf_pg - 1].get_pixmap(dpi=dpi, colorspace=pymupdf.csRGB)
                img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
                tiles, lmeta = split_page_images(
                    img,
                    layout=j["layout"],
                    xmax_frac=j.get("xmax_frac", 1.0),
                    vert_tiles=j.get("vert_tiles", 1),
                    max_side=max_side,
                )
                col_txt: dict[int, list[str]] = {}
                col_raw: dict[int, list[str]] = {}
                for ti, (ci, tile) in enumerate(tiles):
                    tp = td_path / f"p{pg}_t{ti}.png"
                    tile.save(tp)
                    formatted = apply_chat_template(processor, cfg, prompt_text, num_images=1)
                    res = generate(
                        model,
                        processor,
                        formatted,
                        [str(tp)],
                        max_tokens=max_tokens,
                        temperature=0.0,
                        repetition_penalty=repetition_penalty,
                        verbose=False,
                    )
                    raw = res.text if hasattr(res, "text") else str(res)
                    col_raw.setdefault(ci, []).append(raw)
                    col_txt.setdefault(ci, []).append(html_to_text(raw) if strip_html else raw.strip())
                    tp.unlink(missing_ok=True)

                parts = ["\n\n".join(col_txt[ci]).strip() for ci in sorted(col_txt)]
                full_txt = "\n\n".join(p for p in parts if p).strip()
                dt = time.time() - t0

                tmp_txt = out_dir / f"p{pg:05d}.txt.part"
                tmp_txt.write_text(full_txt + ("\n" if full_txt else ""), encoding="utf-8")
                if save_html and strip_html:
                    raw_join = "\n\n<!-- COL -->\n\n".join("\n".join(col_raw[ci]) for ci in sorted(col_raw))
                    (out_dir / f"p{pg:05d}.html").write_text(raw_join, encoding="utf-8")
                meta = {
                    "page": pg,
                    "pdf_file": pdf_rel,
                    "pdf_page": pdf_pg,
                    "engine": engine,
                    "model": model_id,
                    "dpi": dpi,
                    "seconds": round(dt, 2),
                    "chars": len(full_txt),
                    "tiles": len(tiles),
                    "layout": lmeta,
                }
                (out_dir / f"p{pg:05d}.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
                os.replace(tmp_txt, out_dir / f"p{pg:05d}.txt")

                done += 1
                print(f"  {job} p{pg} ({Path(pdf_rel).name}#p{pdf_pg}): {done}/{len(todo)} ({dt:.1f}s, {len(full_txt)} chars)", flush=True)
                if done % 10 == 0:
                    mx.clear_cache()
    finally:
        for d in open_docs.values():
            d.close()
        if owns_model:
            del model, processor
            gc.collect()
            mx.clear_cache()
    return {"job": job, "engine": engine, "done": done, "seconds": round(time.time() - t00, 2)}


# ---------------------------------------------------------------------------
# Export overlay-ready JSONL (strictly read-only against corpus.sqlite)
# ---------------------------------------------------------------------------
def _ro_connect() -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{CORPUS_DB}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


_CJK_RE = re.compile(r"[\u3000-\u303F\u3040-\u30FF\u3400-\u4DBF\u4E00-\u9FFF\uF900-\uFAFF]")
_NON_CJK_WORD_RE = re.compile(r"[A-Za-zÀ-ɏ\u0370-\u03FF\u0400-\u04FF\u0530-\u058F\u0600-\u06FF]{2,}")
_VLM_BLANK_CAPTION_RE = re.compile(
    r"^(?:this is (?:a |an )?(?:completely |nearly )?(?:blank|empty|plain|white|aged|scan of a (?:blank|plain|white))|"
    r"the image (?:is |shows |displays )(?:a )?(?:completely |nearly )?(?:blank|empty|highly detailed texture|plain|white)|"
    r"a small,\s*faint google logo is located)",
    re.I,
)


def clean_ocr_page_text(text: str) -> str:
    """Strip Chandra OCR 2 blank-frame CJK hallucinations and VLM blank-page captions without touching real text."""
    s = (text or "").strip()
    if not s:
        return ""
    if len(s) < 60 and _CJK_RE.search(s):
        return ""
    # Strip individual blank-frame VLM captions or short CJK-only artifact lines
    kept: list[str] = []
    for ln in s.splitlines():
        ls = ln.strip()
        if ls and len(ls) < 60 and _CJK_RE.search(ls) and not _NON_CJK_WORD_RE.search(ls):
            continue
        if ls and _VLM_BLANK_CAPTION_RE.match(ls):
            continue
        kept.append(ln)
    s = "\n".join(kept).strip()
    if len(s) < 60 and _CJK_RE.search(s):
        return ""
    return s


def export_jsonl(jobs: list[str], engine_override: str | None, out_path: Path) -> dict:
    con = _ro_connect()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_out = out_path.with_suffix(".jsonl.part")
    written = 0
    missing_scan = 0

    with tmp_out.open("w", encoding="utf-8") as fh:
        for job in jobs:
            j = JOBS[job]
            eng = engine_override or j["default_engine"]
            out_dir = job_out_dir(job, eng)
            if not out_dir.exists():
                print(f"WARN: {out_dir} does not exist, skipping {job}")
                continue
            slug, ed_label = engine_slug(job, eng)
            job_meta = json.loads((out_dir / "_job.json").read_text()) if (out_dir / "_job.json").exists() else {}

            # Map raw_locator ("pdf page index N") -> scan_page row
            scan_map: dict[str, dict] = {}
            if j.get("raw_path"):
                for r in con.execute(
                    "SELECT * FROM records WHERE work_id=? AND unit_type='scan_page' AND raw_path=?",
                    (j["work_id"], j["raw_path"]),
                ):
                    d = dict(r)
                    scan_map[d["raw_locator"]] = d

            # Fallback work row if a page had no scan_page (e.g. blank front page or staged open press PDF)
            wrow = con.execute("SELECT * FROM works WHERE work_id=?", (j["work_id"],)).fetchone()
            wdict = dict(wrow) if wrow else {}
            pdf_name = Path(j["raw_path"]).name if j.get("raw_path") else job

            for txt_path in sorted(out_dir.glob("p*.txt")):
                pg = int(txt_path.stem[1:])
                body = clean_ocr_page_text(txt_path.read_text(encoding="utf-8", errors="replace"))
                if not body:
                    continue
                pmeta_path = txt_path.with_suffix(".json")
                pmeta = json.loads(pmeta_path.read_text()) if pmeta_path.exists() else {}
                pdf_rel = pmeta.get("pdf_file") or j.get("raw_path") or j.get("raw_dir") or ""
                pdf_pg = int(pmeta.get("pdf_page") or pg)
                raw_loc = f"pdf page index {pdf_pg - 1}"
                s = scan_map.get(raw_loc) if not j.get("raw_dir") else None

                if s:
                    rec_id = f"{s['record_id']}:{slug}"
                    src_id = s["source_id"]
                    locator = s["locator"]
                    seq = s["seq"]
                    edition = f"{s['edition']}; {ed_label}"
                    language = s["language"]
                    period = s["period"]
                    date_text = s["date_text"]
                    date_from = s["date_from"]
                    date_to = s["date_to"]
                    url = s["url"]
                    licence = s["licence"]
                    retrieved_at = s["retrieved_at"]
                    from_record = s["record_id"]
                else:
                    missing_scan += 1
                    if j.get("raw_dir") and pdf_rel:
                        stem = Path(pdf_rel).stem
                        rec_id = f"{j['work_id']}:{stem}:p{pdf_pg:03d}:{slug}"
                        locator = f"{stem} p. {pdf_pg}"
                    else:
                        rec_id = f"{j['work_id']}:{job}:p{pg}:{slug}"
                        locator = f"{pdf_name} p. {pg}"
                    src_id = j.get("overlay_source_id") or wdict.get("source_id") or j["work_id"].split(":", 1)[0]
                    seq = pg
                    edition = j.get("overlay_title") or f"{wdict.get('title', job)}; {ed_label}"
                    language = j.get("overlay_language") or wdict.get("language")
                    period = j.get("overlay_period") or wdict.get("period")
                    date_text = j.get("overlay_date_text") or wdict.get("date_text")
                    date_from = j.get("overlay_date_from") if j.get("overlay_date_from") is not None else wdict.get("date_from")
                    date_to = j.get("overlay_date_to") if j.get("overlay_date_to") is not None else wdict.get("date_to")
                    url = j.get("overlay_url") or wdict.get("url")
                    licence = j.get("overlay_licence")
                    retrieved_at = None
                    from_record = None

                extra = {
                    "derived": {
                        "from_record": from_record,
                        "engine": eng,
                        "model": job_meta.get("model") or job_meta.get("langs"),
                        "dpi": pmeta.get("dpi", job_meta.get("dpi")),
                        "layout": pmeta.get("layout"),
                        "seconds": pmeta.get("seconds"),
                        "text_file": str(txt_path.relative_to(ROOT)),
                    },
                    "note": "Uncorrected open-source re-OCR (derived) ready for overlay.sqlite ingest; original scan_page unchanged.",
                }
                row = {
                    "record_id": rec_id,
                    "source_id": src_id,
                    "work_id": j["work_id"],
                    "unit_type": "ocr_page",
                    "locator": locator,
                    "seq": seq,
                    "edition": edition,
                    "language": language,
                    "period": period,
                    "script": j["script"],
                    "date_text": date_text,
                    "date_from": date_from,
                    "date_to": date_to,
                    "original_script": None,
                    "transliteration": None,
                    "transcription": None,
                    "translation": None,
                    "translation_lang": None,
                    "headword": None,
                    "gloss": None,
                    "etymology": None,
                    "body": body,
                    "url": url,
                    "licence": licence,
                    "retrieved_at": retrieved_at,
                    "raw_path": pdf_rel,
                    "raw_locator": raw_loc,
                    "extra": extra,
                }
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
                written += 1

    con.close()
    os.replace(tmp_out, out_path)
    print(f"Exported {written} records -> {out_path.relative_to(ROOT)} (unmatched scan_pages: {missing_scan})")
    return {"out": str(out_path), "records": written, "unmatched_scan_pages": missing_scan}


# ---------------------------------------------------------------------------
# Quantitative Scoring (matches corpus/curation/OCR_QUALITY.md methodology)
# ---------------------------------------------------------------------------
_AR_RE = re.compile(r"[\u0600-\u06FF\u0750-\u077F\uFB50-\uFDFF\uFE70-\uFEFF]")
_GR_RE = re.compile(r"[\u0370-\u03FF\u1F00-\u1FFF]")
_LA_RE = re.compile(r"[A-Za-zÀ-ɏ]")
_CY_RE = re.compile(r"[\u0400-\u04FF]")
_DIG_RE = re.compile(r"[0-9]")


def _fold(w: str) -> str:
    w = unicodedata.normalize("NFKD", w.lower())
    w = "".join(c for c in w if unicodedata.category(c) != "Mn")
    w = (
        w.replace("ـ", "")
        .replace("ى", "ي")
        .replace("ة", "ه")
        .replace("ک", "ك")
        .replace("گ", "ك")
        .replace("پ", "ب")
        .replace("چ", "ج")
        .replace("ژ", "ز")
    )
    return re.sub(r"^[^\w]+|[^\w]+$", "", w)


def score_texts(texts: list[str], langs: list[str], target_script: str, lex: dict[str, set[str]]) -> dict:
    union: set[str] = set()
    for lg in langs:
        union |= lex.get(lg, set())
    toks: list[str] = []
    for t in texts:
        toks.extend(tok for tok in re.split(r"\s+", t) if len(re.findall(r"[^\W\d_]", tok)) >= 2)
    if not toks:
        return dict(pages=len(texts), tokens=0, words_pct=0.0, script_pct=0.0, garbage_pct=0.0)
    words, scr, garb = 0, 0, 0
    for tok in toks:
        f = _fold(tok)
        has_ar = bool(_AR_RE.search(tok))
        has_gr = bool(_GR_RE.search(tok))
        has_la = bool(_LA_RE.search(tok))
        has_cy = bool(_CY_RE.search(tok))
        if f in union or (has_ar and f[::-1] in union):
            words += 1
        if target_script == "Arabic" and has_ar:
            scr += 1
        elif target_script == "Greek" and has_gr:
            scr += 1
        elif target_script == "Latin" and has_la and not has_cy:
            scr += 1
        nsc = sum([has_ar, has_gr, has_la, has_cy])
        if nsc > 1 or (_DIG_RE.search(tok) and nsc >= 1):
            garb += 1
    n = len(toks)
    return dict(
        pages=len(texts),
        tokens=n,
        words_pct=round(100.0 * words / n, 1),
        script_pct=round(100.0 * scr / n, 1),
        garbage_pct=round(100.0 * garb / n, 1),
    )


def cmd_score(jobs: list[str], engine_override: str | None) -> None:
    if not LEX_CACHE.exists():
        raise SystemExit(f"Lexicon cache not found at {LEX_CACHE}")
    lex = {k: set(v) for k, v in json.loads(LEX_CACHE.read_text()).items()}
    con = _ro_connect()
    print(f"{'Job':16s} | {'Layer':14s} | {'Pages':>5s} | {'Toks':>7s} | {'Words%':>6s} | {'Script%':>7s} | {'Garb%':>5s} | {'Avg s/pg':>8s}")
    print("-" * 88)
    for job in jobs:
        j = JOBS[job]
        eng = engine_override or j["default_engine"]
        out_dir = job_out_dir(job, eng)
        txts = sorted(out_dir.glob("p*.txt")) if out_dir.exists() else []
        if not txts:
            continue
        new_texts, ia_texts, secs = [], [], []
        for tp in txts:
            pg = int(tp.stem[1:])
            new_texts.append(tp.read_text(encoding="utf-8", errors="replace"))
            jm = tp.with_suffix(".json")
            if jm.exists():
                s = json.loads(jm.read_text()).get("seconds")
                if s is not None:
                    secs.append(float(s))
            row = con.execute(
                "SELECT body FROM records WHERE work_id=? AND unit_type='scan_page' AND raw_path=? AND raw_locator=?",
                (j["work_id"], j["raw_path"], f"pdf page index {pg - 1}"),
            ).fetchone()
            if row and row[0]:
                ia_texts.append(row[0])
        sc_ia = score_texts(ia_texts, j["score_langs"], j["target_script"], lex)
        sc_new = score_texts(new_texts, j["score_langs"], j["target_script"], lex)
        avg_s = f"{sum(secs)/len(secs):.2f}" if secs else "-"
        print(f"{job:16s} | {'IA original':14s} | {sc_ia['pages']:5d} | {sc_ia['tokens']:7d} | {sc_ia['words_pct']:6.1f} | {sc_ia['script_pct']:7.1f} | {sc_ia['garbage_pct']:5.1f} | {'-':>8s}")
        print(f"{job:16s} | {eng:14s} | {sc_new['pages']:5d} | {sc_new['tokens']:7d} | {sc_new['words_pct']:6.1f} | {sc_new['script_pct']:7.1f} | {sc_new['garbage_pct']:5.1f} | {avg_s:>8s}")
    con.close()


def ingest_job_to_overlay(job: str, engine_override: str | None = None) -> dict:
    """Export completed pages of a job and ingest into corpus/overlay.sqlite via uv."""
    j = JOBS[job]
    eng = engine_override or j["default_engine"]
    out_jsonl = OUT_ROOT / f"{job}.jsonl"
    exp = export_jsonl([job], eng, out_jsonl)
    if exp["records"] == 0:
        return {"job": job, "records_ingested": 0, "skipped": True}

    con = _ro_connect()
    wrow = con.execute("SELECT * FROM works WHERE work_id=?", (j["work_id"],)).fetchone()
    wdict = dict(wrow) if wrow else {}
    con.close()

    _, ed_label = engine_slug(job, eng)
    source_id = j.get("overlay_source_id") or "reocr_ia"
    source_name = (
        "Open Tanzimat & Ottoman Press (TBMM Açık Erişim, Chandra OCR 2)"
        if source_id == "open_press"
        else ("Open Chronicles, Classics & Historical Editions" if source_id == "open_chronicles" else "Re-OCR'd Historical Dictionaries & Chronicles (Chandra OCR 2 / Tesseract 5)")
    )
    work_id = j.get("overlay_work_id") or f"reocr_ia:{job}"
    title = j.get("overlay_title") or f"{wdict.get('title') or job} ({ed_label})"
    language = j.get("overlay_language") or wdict.get("language") or "Ottoman Turkish"
    period = j.get("overlay_period") or wdict.get("period") or "dictionaries"
    licence = j.get("overlay_licence") or "Public Domain / Cleared per corpus/curation/RIGHTS.md"
    url = j.get("overlay_url") or wdict.get("url") or ""
    d_from = j.get("overlay_date_from") if j.get("overlay_date_from") is not None else wdict.get("date_from")
    d_to = j.get("overlay_date_to") if j.get("overlay_date_to") is not None else wdict.get("date_to")
    d_text = j.get("overlay_date_text") or wdict.get("date_text") or ""

    cmd = [
        "uv", "run", "python", "-m", "kamplatform.overlay", "ingest-jsonl",
        str(out_jsonl),
        "--source-id", source_id,
        "--source-name", source_name,
        "--work-id", work_id,
        "--title", title,
        "--language", language,
        "--period", period,
        "--script", j["script"],
        "--licence", licence,
        "--url", url,
        "--date-text", d_text,
    ]
    if d_from is not None:
        cmd += ["--date-from", str(d_from)]
    if d_to is not None:
        cmd += ["--date-to", str(d_to)]
    p = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True)
    if p.returncode != 0:
        raise RuntimeError(f"overlay ingest failed for {job}: {p.stderr[-500:]}")
    res = json.loads(p.stdout)
    print(f"Ingested {job} -> overlay.sqlite ({res.get('records_ingested')} records, work_id={work_id})", flush=True)
    return res


def cmd_status() -> None:
    print(f"{'Job':18s} | {'Engine':10s} | {'Pages':>5s} | {'Done':>5s} | {'Pct':>5s} | {'Layout':6s} | {'Work ID'}")
    print("-" * 108)
    for name, j in JOBS.items():
        n = len(resolve_job_pages(name))
        eng = j["default_engine"]
        out_dir = job_out_dir(name, eng)
        done = len(list(out_dir.glob("p*.txt"))) if out_dir.exists() else 0
        pct = f"{100.0*done/n:4.1f}%" if n else "  -  "
        print(f"{name:18s} | {eng:10s} | {n:5d} | {done:5d} | {pct:>5s} | {j['layout']:6s} | {j['work_id']}")


def run_queue(jobs: list[str], engine_override: str | None = None, chunk_pages: int = 20,
              max_side: int = 1400, repetition_penalty: float = 1.12, do_ingest: bool = True,
              max_pages_per_job: int | None = None) -> None:
    """Resumable batch queue: loads VLM once, runs chunks, auto-exports & ingests after every chunk."""
    import gc
    import mlx.core as mx
    from mlx_vlm import load

    status_file = OUT_ROOT / "_queue_status.json"
    loaded: dict[str, tuple[Any, Any]] = {}

    def write_status(state: str, current_job: str | None = None) -> None:
        summary = {}
        for jn in jobs:
            eng = JOBS[jn]["default_engine"] if not engine_override else engine_override
            n = len(resolve_job_pages(jn))
            od = job_out_dir(jn, eng)
            d = len(list(od.glob("p*.txt"))) if od.exists() else 0
            summary[jn] = {"engine": eng, "done": d, "total": n, "pct": round(100.0 * d / n, 1) if n else 0.0}
        status_file.parent.mkdir(parents=True, exist_ok=True)
        status_file.write_text(
            json.dumps(
                {"state": state, "current_job": current_job, "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "jobs": summary},
                indent=2,
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

    try:
        for job in jobs:
            j = JOBS[job]
            eng = j["default_engine"] if not engine_override else engine_override
            total = len(resolve_job_pages(job))
            if total == 0:
                print(f"[queue] SKIP {job}: 0 pages found", flush=True)
                continue
            out_dir = job_out_dir(job, eng)
            out_dir.mkdir(parents=True, exist_ok=True)
            remaining = [pg for pg in range(1, total + 1) if not (out_dir / f"p{pg:05d}.txt").exists()]
            if max_pages_per_job is not None:
                remaining = remaining[:max_pages_per_job]
            if not remaining:
                print(f"[queue] {job}: already {total}/{total} complete", flush=True)
                if do_ingest:
                    ingest_job_to_overlay(job, eng)
                continue

            if eng in ("chandra2", "qwen3vl") and eng not in loaded:
                mid = CHANDRA_MODEL if eng == "chandra2" else QWEN3VL_MODEL
                t0 = time.time()
                print(f"[queue] Loading {mid}...", flush=True)
                loaded[eng] = load(mid)
                print(f"[queue] Loaded {mid} in {time.time() - t0:.1f}s", flush=True)

            write_status("running", job)
            for i in range(0, len(remaining), chunk_pages):
                chunk = remaining[i : i + chunk_pages]
                if eng == "tesseract":
                    res = run_tesseract(job, chunk, procs=8)
                else:
                    res = run_mlx_vlm(
                        job,
                        eng,
                        chunk,
                        max_side=max_side,
                        repetition_penalty=repetition_penalty,
                        loaded_model=loaded[eng],
                    )
                print(f"[queue] chunk done: {json.dumps(res)}", flush=True)
                if do_ingest:
                    ingest_job_to_overlay(job, eng)
                write_status("running", job)
        write_status("complete", None)
    finally:
        loaded.clear()
        gc.collect()
        mx.clear_cache()


def main() -> None:
    ap = argparse.ArgumentParser(description="Resumable open-source IA scan re-OCR pipeline")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="Show all configured jobs and progress")

    p_run = sub.add_parser("run", help="Run OCR on one or more jobs (resumable)")
    p_run.add_argument("jobs", nargs="+", choices=sorted(list(JOBS) + list(GROUPS)))
    p_run.add_argument("--engine", choices=["auto", "chandra2", "qwen3vl", "tesseract"], default="auto")
    p_run.add_argument("--pages", default=None, help="1-based page spec, e.g. 1-20 or 50,100,150")
    p_run.add_argument("--procs", type=int, default=8, help="Parallel workers for tesseract")
    p_run.add_argument("--dpi", type=int, default=None, help="Override render DPI")
    p_run.add_argument("--max-side", type=int, default=1400, help="Max tile edge px for VLM")
    p_run.add_argument("--rep-penalty", type=float, default=1.12, help="VLM repetition penalty")
    p_run.add_argument("--export", action="store_true", help="Also export overlay-ready JSONL after run")
    p_run.add_argument("--ingest", action="store_true", help="Also export and ingest into corpus/overlay.sqlite")

    p_exp = sub.add_parser("export", help="Export completed OCR pages to overlay-ready JSONL")
    p_exp.add_argument("jobs", nargs="*", choices=sorted(list(JOBS) + list(GROUPS)))
    p_exp.add_argument("--group", choices=sorted(GROUPS), default=None)
    p_exp.add_argument("--engine", choices=["auto", "chandra2", "qwen3vl", "tesseract"], default="auto")
    p_exp.add_argument("--out", default=None, help="Output JSONL path")

    p_ing = sub.add_parser("ingest", help="Export and ingest completed OCR jobs into corpus/overlay.sqlite")
    p_ing.add_argument("jobs", nargs="+", choices=sorted(list(JOBS) + list(GROUPS)))
    p_ing.add_argument("--engine", choices=["auto", "chandra2", "qwen3vl", "tesseract"], default="auto")

    p_q = sub.add_parser("queue", help="Resumable multi-job queue with single model load and per-chunk overlay ingest")
    p_q.add_argument("jobs", nargs="+", choices=sorted(list(JOBS) + list(GROUPS)))
    p_q.add_argument("--engine", choices=["auto", "chandra2", "qwen3vl", "tesseract"], default="auto")
    p_q.add_argument("--chunk-pages", type=int, default=20, help="Export & ingest every N pages")
    p_q.add_argument("--max-pages-per-job", type=int, default=None, help="Cap new pages per job (optional)")
    p_q.add_argument("--max-side", type=int, default=1400, help="Max tile edge px for VLM")
    p_q.add_argument("--rep-penalty", type=float, default=1.12, help="VLM repetition penalty")
    p_q.add_argument("--no-ingest", action="store_true", help="Skip overlay ingest after chunks")

    p_sc = sub.add_parser("score", help="Score completed OCR outputs vs IA original")
    p_sc.add_argument("jobs", nargs="+", choices=sorted(list(JOBS) + list(GROUPS)))
    p_sc.add_argument("--engine", choices=["auto", "chandra2", "qwen3vl", "tesseract"], default="auto")

    args = ap.parse_args()

    def expand(names: list[str]) -> list[str]:
        out: list[str] = []
        for n in names:
            if n in GROUPS:
                out.extend(GROUPS[n])
            else:
                out.append(n)
        return out

    if args.cmd == "status":
        cmd_status()
    elif args.cmd == "run":
        job_list = expand(args.jobs)
        for job in job_list:
            j = JOBS[job]
            eng = j["default_engine"] if args.engine == "auto" else args.engine
            total = len(resolve_job_pages(job))
            pages = parse_pages(args.pages, total)
            if eng == "tesseract":
                res = run_tesseract(job, pages, procs=args.procs, dpi_override=args.dpi)
            else:
                res = run_mlx_vlm(
                    job,
                    eng,
                    pages,
                    dpi_override=args.dpi,
                    max_side=args.max_side,
                    repetition_penalty=args.rep_penalty,
                )
            print("DONE:", json.dumps(res), flush=True)
            if args.ingest:
                ingest_job_to_overlay(job, eng)
            elif args.export:
                export_jsonl([job], eng, OUT_ROOT / f"{job}.jsonl")
    elif args.cmd == "export":
        eng = None if args.engine == "auto" else args.engine
        if args.group:
            jlist = GROUPS[args.group]
            out_p = Path(args.out) if args.out else OUT_ROOT / f"{args.group}.jsonl"
        else:
            jlist = expand(args.jobs)
            if not jlist:
                raise SystemExit("Provide at least one job or --group")
            out_p = Path(args.out) if args.out else OUT_ROOT / f"{jlist[0]}.jsonl"
        export_jsonl(jlist, eng, out_p)
    elif args.cmd == "ingest":
        eng = None if args.engine == "auto" else args.engine
        for job in expand(args.jobs):
            ingest_job_to_overlay(job, eng)
    elif args.cmd == "queue":
        eng = None if args.engine == "auto" else args.engine
        run_queue(
            expand(args.jobs),
            engine_override=eng,
            chunk_pages=args.chunk_pages,
            max_side=args.max_side,
            repetition_penalty=args.rep_penalty,
            do_ingest=not args.no_ingest,
            max_pages_per_job=args.max_pages_per_job,
        )
    elif args.cmd == "score":
        eng = None if args.engine == "auto" else args.engine
        cmd_score(expand(args.jobs), eng)


if __name__ == "__main__":
    main()
