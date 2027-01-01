"""Dictionary-grade word entry curator, rights-gated scan cropper, and materialized snapshot cache.

Produces the structured `entry` contract consumed by `/api/v1/words/{lemma}` and SSR `/w/{lemma}`:
- Plain text only in every string; bilingual UI keys for periods/statuses; `{tr, en}` for agent text.
- Line excerpts as UTF-safe `segments` (`[{t, m?}]`), never byte/char offsets.
- Deterministic proper-name & court-register witness separation (`names`), deduplication per work/era,
  mojibake stripping, secondary-quote (`kaikki`) exclusion from primary history, and refuted-line blacklisting.
- Rights-gated cropped page scans (with exact PNG pixel width/height) and work download flags.
- Materialized `word_snapshots` SQLite cache (<15ms reads) with event-driven per-lemma invalidation.
"""
from __future__ import annotations

import functools
import hashlib
import json
import os
import re
import secrets
import sqlite3
import struct
import unicodedata
from pathlib import Path
from typing import Any
from urllib.parse import quote as url_quote

from kamcorpus import config as corpus_config
from kamcorpus import manifest as kmf
from kamcorpus.phase2 import ottoman_arabic as kottoman
from kamcorpus.phase2 import timeline as ktimeline
from kamcorpus.phase2.search import skeleton
from kamplatform import blocked_sources
from kamplatform import config
from kamplatform import corpus_bridge as bridge
from kamplatform import db as pdb
from kamplatform import dictionary_page
from kamplatform import hit_index
from kamplatform import example_line
from kamplatform import open_questions
from kamplatform import overlay as overlay_mod

# ---------------------------------------------------------------------------
# Period keys & chart ranges (plain keys — frontend maps keys to TR/EN labels)
# ---------------------------------------------------------------------------
PERIOD_ORDER: tuple[tuple[str, str, int, int], ...] = (
    ("Old Turkic runic", "old_turkic", 700, 900),
    ("Old Uyghur", "old_uyghur", 850, 1050),
    ("Karakhanid", "karakhanid", 1050, 1250),
    ("Khwarezm/Kipchak", "khwarezm_kipchak", 1250, 1450),
    ("Old Anatolian", "old_anatolian", 1300, 1500),
    ("Ottoman", "ottoman", 1500, 1928),
    ("Republican Turkish", "republican", 1928, 2030),
)
BUCKET_TO_KEY: dict[str, str] = {b: k for b, k, _, _ in PERIOD_ORDER}
BUCKET_TO_KEY["dictionaries"] = "dictionaries"
KEY_TO_SPAN: dict[str, tuple[int, int]] = {k: (f, t) for _, k, f, t in PERIOD_ORDER}
KEY_TO_SPAN["dictionaries"] = (1680, 2026)

# ---------------------------------------------------------------------------
# Curated work bibliographic metadata (structured pieces — never pre-joined!)
# ---------------------------------------------------------------------------
_KNOWN_WORKS: dict[str, dict[str, Any]] = {
    "arat_kb:metin1947": {
        "author": "Yûsuf Has Hâcib",
        "short_title": "Kutadgu Bilig",
        "full_title": "Kutadgu Bilig I: Metin",
        "editor": "R. R. Arat",
        "edition_year": 1947,
        "composed_from": 1069,
        "composed_to": 1070,
        "copy_from": 1350,
        "copy_to": 1439,
    },
    "oa_theses:yunus_emre_bursa": {
        "author": "Yûnus Emre",
        "short_title": "Dîvân",
        "full_title": "Yûnus Emre Dîvânı (Bursa yazması)",
        "editor": "E. Kuybu",
        "edition_year": 2015,
        "composed_from": 1307,
        "composed_to": 1320,
    },
    "ktb_ekitap:lamii_ferhad_ile_sirin": {
        "author": "Lâmiî Çelebi",
        "short_title": "Ferhâd ile Şîrîn",
        "full_title": "Lâmiî Çelebi, Ferhâd ile Şîrîn",
        "editor": "H. A. Esir",
        "edition_year": 2017,
        "composed_from": 1512,
        "composed_to": 1512,
    },
    "ktb_ekitap:muini_mesnevi_i_muradiyye": {
        "author": "Mu‘înî",
        "short_title": "Mesnevî-i Murâdiyye",
        "full_title": "Mu‘înî, Mesnevî-i Murâdiyye",
        "editor": "K. Yavuz",
        "edition_year": 2008,
        "composed_from": 1436,
        "composed_to": 1436,
    },
    "ktb_ekitap:garib_name": {
        "author": "Âşık Paşa",
        "short_title": "Garîb-nâme",
        "full_title": "Âşık Paşa, Garîb-nâme",
        "editor": "K. Yavuz",
        "edition_year": 2000,
        "composed_from": 1329,
        "composed_to": 1330,
    },
    "ktb_ekitap:iskender_name": {
        "author": "Ahmedî",
        "short_title": "İskender-nâme",
        "full_title": "Ahmedî, İskender-nâme",
        "editor": "Y. Akdoğan",
        "edition_year": None,
        "composed_from": 1390,
        "composed_to": 1413,
    },
    "oa_theses:selcukname_bakir": {
        "author": "Yazıcızâde Ali",
        "short_title": "Tevârîh-i Âl-i Selçuk",
        "full_title": "Tevârîh-i Âl-i Selçuk (Selçuknâme)",
        "editor": "A. Bakır",
        "edition_year": 2008,
        "composed_from": 1436,
        "composed_to": 1436,
        "copy_from": 1544,
        "copy_to": 1544,
    },
    "open_chronicles:asikpasazade_yavuz2003": {
        "author": "Âşıkpaşazâde",
        "short_title": "Tevârîh-i Âl-i Osmân",
        "full_title": "Âşıkpaşazâde, Osmanoğulları'nın Tarihi",
        "editor": "K. Yavuz & M. A. Y. Saraç",
        "edition_year": 2003,
        "composed_from": 1484,
        "composed_to": 1502,
    },
    "open_chronicles:nesri_cihannuma_v1": {
        "author": "Mevlânâ Mehmed Neşrî",
        "short_title": "Cihânnümâ",
        "full_title": "Kitâb-ı Cihânnümâ (Neşrî Tarihi)",
        "editor": "F. R. Unat & M. A. Köymen",
        "edition_year": 1949,
        "composed_from": 1485,
        "composed_to": 1493,
    },
    "oa_theses:mukaddime_yozgat": {
        "author": "Zemahşerî (anon. terc.)",
        "short_title": "Mukaddimetü'l-Edeb",
        "full_title": "Mukaddimetü'l-Edeb (Yozgat nüshası)",
        "editor": "S. Cihan",
        "edition_year": 2021,
        "copy_from": 1257,
        "copy_to": 1257,
    },
}

# Dictionary work metadata (pattern -> info)
# `arabic_headwords=True` marks dictionaries that genuinely print Ottoman/Turkic headwords in Arabic script.
_DICT_CATALOG: tuple[tuple[str, dict[str, Any]], ...] = (
    ("dlt_dankoff_kelly", dict(short_name="Kâşgarî (DLT)", full_title="Mahmûd al-Kāšġarī, Dīvān Luġāt at-Turk (ed. Dankoff & Kelly)", year=1982, covers_from=1072, covers_to=1077, lang="en", script="Latn", quote_only=True, arabic_headwords=False)),
    ("dlt_tdk_dizin", dict(short_name="Kâşgarî (DLT Dizini)", full_title="Mahmûd al-Kāšġarī, Dîvânü Lûgat-it-Türk Dizini (haz. B. Atalay)", year=1943, covers_from=1072, covers_to=1077, lang="tr", script="Latn", quote_only=True, arabic_headwords=False)),
    ("houtsma_1894_kipchak", dict(short_name="Leiden Kıpçak Sözlüğü", full_title="M. Th. Houtsma, Ein türkisch-arabisches Glossar (Leiden MS)", year=1894, covers_from=1245, covers_to=1343, lang="de", script="Latn", quote_only=False, arabic_headwords=False)),
    ("toparli_kipcak_2007", dict(short_name="Kıpçak Türkçesi Sözlüğü", full_title="R. Toparlı, H. Vural & R. Karaatlı, Kıpçak Türkçesi Sözlüğü", year=2007, covers_from=1250, covers_to=1500, lang="tr", script="Latn", quote_only=True, arabic_headwords=False)),
    ("battal_ibni_muhenna", dict(short_name="İbn Mühennâ Lûgati", full_title="A. Battal, İbnü-Mühennâ Lûgati (14. yy)", year=1934, covers_from=1300, covers_to=1350, lang="tr", script="Latn", quote_only=False, arabic_headwords=False)),
    ("gronbech_cc", dict(short_name="Codex Cumanicus (Grønbech)", full_title="K. Grønbech, Kuman Lehçesi Sözlüğü", year=1992, covers_from=1303, covers_to=1330, lang="tr", script="Latn", quote_only=True, arabic_headwords=False)),
    ("turan_bahsayis_oguz", dict(short_name="Bahşayiş Lûgati", full_title="F. Turan, Eski Oğuzca Sözlük (Bahşayiş Lûgati)", year=2001, covers_from=1400, covers_to=1450, lang="tr", script="Latn", quote_only=True, arabic_headwords=False)),
    ("durretul_mudiyye", dict(short_name="ed-Dürretü'l-Mudiyye", full_title="ed-Dürretü'l-Mudiyye fi'l-Lügati't-Türkiyye (haz. R. Toparlı)", year=2003, covers_from=1350, covers_to=1450, lang="tr", script="Latn", quote_only=True, arabic_headwords=False)),
    ("lugat_i_halimi", dict(short_name="Halîmî", full_title="Lütfullah Halîmî, Lügat-i Halîmî (haz. A. Uzun)", year=1478, covers_from=1477, covers_to=1478, lang="ota", script="Latn", quote_only=True, arabic_headwords=False)),
    ("meninski_thes", dict(short_name="Meninski", full_title="F. à Mesgnien Meninski, Thesaurus Linguarum Orientalium", year=1680, covers_from=1680, covers_to=1680, lang="la", script="Latn", quote_only=False, arabic_headwords=True)),
    ("bub_gb_7MBIAAAAcAAJ", dict(short_name="Meninski", full_title="F. à Mesgnien Meninski, Thesaurus Linguarum Orientalium", year=1680, covers_from=1680, covers_to=1680, lang="la", script="Latn", quote_only=False, arabic_headwords=True)),
    ("meninski_comp", dict(short_name="Meninski Complementum", full_title="F. à Mesgnien Meninski, Complementum Thesauri", year=1687, covers_from=1687, covers_to=1687, lang="la", script="Latn", quote_only=False, arabic_headwords=True)),
    ("hindoglu_1831", dict(short_name="Hindoglu", full_title="A. Hindoglu, Dictionnaire abrégé français-turc", year=1831, covers_from=1831, covers_to=1831, lang="fr", script="Latn", quote_only=False, arabic_headwords=True)),
    ("dictionnaireabr00hinduoft", dict(short_name="Hindoglu", full_title="A. Hindoglu, Dictionnaire abrégé français-turc", year=1831, covers_from=1831, covers_to=1831, lang="fr", script="Latn", quote_only=False, arabic_headwords=True)),
    ("kieffer_bianchi_1837_t2", dict(short_name="Kieffer & Bianchi", full_title="J. D. Kieffer & T. X. Bianchi, Dictionnaire turc-français, I", year=1835, covers_from=1835, covers_to=1835, lang="fr", script="Latn", quote_only=False, arabic_headwords=True)),
    ("kieffer_bianchi_1835", dict(short_name="Kieffer & Bianchi", full_title="J. D. Kieffer & T. X. Bianchi, Dictionnaire turc-français, II", year=1837, covers_from=1837, covers_to=1837, lang="fr", script="Latn", quote_only=False, arabic_headwords=True)),
    ("ahteri_1847", dict(short_name="Ahterî-i Kebîr", full_title="Ahterî Mustafa Karahisârî, Ahterî-i Kebîr", year=1847, covers_from=1545, covers_to=1847, lang="ota", script="Arab", quote_only=False, arabic_headwords=True)),
    ("redhouse_1861", dict(short_name="Redhouse (1861)", full_title="J. W. Redhouse, A Lexicon, English and Turkish", year=1861, covers_from=1861, covers_to=1861, lang="en", script="Latn", quote_only=False, arabic_headwords=True)),
    ("burhan_1283", dict(short_name="Burhân-ı Katı'", full_title="Lugât-ı Burhân-ı Kâtı' (İstanbul, Matbaa-i Osmâniye 1302)", year=1885, covers_from=1884, covers_to=1885, lang="ota", script="Arab", quote_only=False, arabic_headwords=True)),
    ("zenker_v2", dict(short_name="Zenker", full_title="J. Th. Zenker, Türkisch-Arabisch-Persisches Handwörterbuch, II", year=1876, covers_from=1876, covers_to=1876, lang="de", script="Latn", quote_only=False, arabic_headwords=True)),
    ("zenker_v", dict(short_name="Zenker", full_title="J. Th. Zenker, Türkisch-Arabisch-Persisches Handwörterbuch, I", year=1866, covers_from=1866, covers_to=1866, lang="de", script="Latn", quote_only=False, arabic_headwords=True)),
    ("bub_gb_6wxFAAAAYAAJ", dict(short_name="Zenker", full_title="J. Th. Zenker, Türkisch-Arabisch-Persisches Handwörterbuch, I", year=1866, covers_from=1866, covers_to=1866, lang="de", script="Latn", quote_only=False, arabic_headwords=True)),
    ("bub_gb_mq7fsjz-BhcC", dict(short_name="Zenker", full_title="J. Th. Zenker, Türkisch-Arabisch-Persisches Handwörterbuch, I", year=1866, covers_from=1866, covers_to=1866, lang="de", script="Latn", quote_only=False, arabic_headwords=True)),
    ("bub_gb_lw1FAAAAYAAJ", dict(short_name="Zenker", full_title="J. Th. Zenker, Türkisch-Arabisch-Persisches Handwörterbuch, II", year=1876, covers_from=1876, covers_to=1876, lang="de", script="Latn", quote_only=False, arabic_headwords=True)),
    ("vambery_1867", dict(short_name="Vámbéry (1867)", full_title="H. Vámbéry, Ćagataische Sprachstudien", year=1867, covers_from=1867, covers_to=1867, lang="de", script="Latn", quote_only=False, arabic_headwords=True)),
    ("budagov_1869", dict(short_name="Budagov", full_title="L. Z. Budagov, Sravnitel'nyj slovar' turecko-tatarskih narečij", year=1869, covers_from=1869, covers_to=1871, lang="ru", script="Cyrl", quote_only=False, arabic_headwords=True)),
    ("sravnitelniy-slovar", dict(short_name="Budagov", full_title="L. Z. Budagov, Sravnitel'nyj slovar' turecko-tatarskih narečij", year=1869, covers_from=1869, covers_to=1871, lang="ru", script="Cyrl", quote_only=False, arabic_headwords=True)),
    ("reocr_ia:pavet", dict(short_name="Pavet de Courteille", full_title="A. Pavet de Courteille, Dictionnaire turk-oriental", year=1870, covers_from=1870, covers_to=1870, lang="fr", script="Latn", quote_only=False, arabic_headwords=True)),
    ("dictionnairetur00courgoog", dict(short_name="Pavet de Courteille", full_title="A. Pavet de Courteille, Dictionnaire turk-oriental", year=1870, covers_from=1870, covers_to=1870, lang="fr", script="Latn", quote_only=False, arabic_headwords=True)),
    ("lehceiosmani", dict(short_name="Lehce-i Osmânî", full_title="Ahmed Vefik Paşa, Lehce-i Osmânî", year=1876, covers_from=1876, covers_to=1876, lang="ota", script="Arab", quote_only=False, arabic_headwords=True)),
    ("lehce_osmani", dict(short_name="Lehce-i Osmânî", full_title="Ahmed Vefik Paşa, Lehce-i Osmânî", year=1876, covers_from=1876, covers_to=1876, lang="ota", script="Arab", quote_only=False, arabic_headwords=True)),
    ("etymologischesw00vmuoft", dict(short_name="Vámbéry (1878)", full_title="H. Vámbéry, Etymologisches Wörterbuch", year=1878, covers_from=1878, covers_to=1878, lang="de", script="Latn", quote_only=False, arabic_headwords=False)),
    ("vambery_1878", dict(short_name="Vámbéry (1878)", full_title="H. Vámbéry, Etymologisches Wörterbuch", year=1878, covers_from=1878, covers_to=1878, lang="de", script="Latn", quote_only=False, arabic_headwords=False)),
    ("barbier_meynard", dict(short_name="Barbier de Meynard", full_title="A. C. Barbier de Meynard, Dictionnaire turc-français", year=1881, covers_from=1881, covers_to=1886, lang="fr", script="Latn", quote_only=False, arabic_headwords=True)),
    ("redhouse", dict(short_name="Redhouse", full_title="J. W. Redhouse, A Turkish and English Lexicon", year=1890, covers_from=1890, covers_to=1890, lang="en", script="Latn", quote_only=False, arabic_headwords=True)),
    ("opytslovariatiu", dict(short_name="Radloff", full_title="W. Radloff, Versuch eines Wörterbuches der Türk-Dialecte", year=1893, covers_from=1893, covers_to=1911, lang="de", script="Cyrl", quote_only=False, arabic_headwords=False)),
    ("radloff_versuch", dict(short_name="Radloff", full_title="W. Radloff, Versuch eines Wörterbuches der Türk-Dialecte", year=1893, covers_from=1893, covers_to=1911, lang="de", script="Cyrl", quote_only=False, arabic_headwords=False)),
    ("radloff_", dict(short_name="Radloff", full_title="W. Radloff, Versuch eines Wörterbuches der Türk-Dialecte", year=1893, covers_from=1893, covers_to=1911, lang="de", script="Cyrl", quote_only=False, arabic_headwords=False)),
    ("kamusu-turki", dict(short_name="Kâmûs-ı Türkî", full_title="Şemseddin Sâmî, Kâmûs-ı Türkî", year=1900, covers_from=1899, covers_to=1900, lang="ota", script="Arab", quote_only=False, arabic_headwords=True)),
    ("kamusu_turki", dict(short_name="Kâmûs-ı Türkî", full_title="Şemseddin Sâmî, Kâmûs-ı Türkî", year=1900, covers_from=1899, covers_to=1900, lang="ota", script="Arab", quote_only=False, arabic_headwords=True)),
    ("kamus_yek2013", dict(short_name="Kâmûs-ı Türkî", full_title="Şemseddin Sâmî, Kâmûs-ı Türkî", year=1900, covers_from=1899, covers_to=1900, lang="ota", script="Arab", quote_only=True, arabic_headwords=True)),
    ("clauson_edpt", dict(short_name="Clauson", full_title="G. Clauson, An Etymological Dictionary of Pre-Thirteenth-Century Turkish", year=1972, covers_from=700, covers_to=1250, lang="en", script="Latn", quote_only=True, arabic_headwords=False)),
    ("rasanen_vewt", dict(short_name="Räsänen VEWT", full_title="M. Räsänen, Versuch eines etymologischen Wörterbuchs der Türksprachen", year=1969, covers_from=700, covers_to=1900, lang="de", script="Latn", quote_only=True, arabic_headwords=False)),
    ("sevortyan_estja", dict(short_name="Sevortyan ESTJa", full_title="E. V. Sevortyan, Etimologičeskij slovar' tjurkskih jazykov", year=1974, covers_from=700, covers_to=1900, lang="ru", script="Cyrl", quote_only=True, arabic_headwords=False)),
    ("yeni_tarama", dict(short_name="Yeni Tarama Sözlüğü", full_title="C. Dilçin, Yeni Tarama Sözlüğü (TDK)", year=1983, covers_from=1300, covers_to=1900, lang="tr", script="Latn", quote_only=True, arabic_headwords=False)),
    ("tarama_sozlugu", dict(short_name="Tarama Sözlüğü", full_title="TDK, Tarama Sözlüğü", year=1963, covers_from=1200, covers_to=1900, lang="tr", script="Latn", quote_only=True, arabic_headwords=False)),
    ("boeschoten_emt", dict(short_name="Boeschoten", full_title="H. Boeschoten, A Dictionary of Early Middle Turkic", year=2022, covers_from=1050, covers_to=1350, lang="en", script="Latn", quote_only=True, arabic_headwords=False)),
    ("toven_1924", dict(short_name="Toven (1924)", full_title="Mehmed Bahaeddin (Toven), Yeni Türkçe Lûgat (1924)", year=1924, covers_from=1924, covers_to=1924, lang="ota", script="Arab", quote_only=False, arabic_headwords=True)),
    # Modern Republican Turkish reference dictionaries (1928–1985)
    ("kemal_turkce_sozluk_1934", dict(short_name="Türkçe Sözlük (1934)", full_title="Türkçe Sözlük (1934)", year=1934, covers_from=1934, covers_to=1934, lang="tr", script="Latn", quote_only=True, arabic_headwords=False)),
    ("yabanci_kelimeler_1939", dict(short_name="Yabancı Kelimeler Lûgatı (1939)", full_title="Yabancı Kelimeler Lûgatı (1939)", year=1939, covers_from=1939, covers_to=1939, lang="tr", script="Latn", quote_only=True, arabic_headwords=False)),
    ("mecazlar_sozlugu_1949", dict(short_name="Mecazlar Sözlüğü (1949)", full_title="Türkçede Mecazlar Sözlüğü (1949)", year=1949, covers_from=1949, covers_to=1949, lang="tr", script="Latn", quote_only=True, arabic_headwords=False)),
    ("ozon_osmanlica_turkce_1952", dict(short_name="Özön (1952)", full_title="Mustafa Nihat Özön, Osmanlıca-Türkçe Sözlük (1952)", year=1952, covers_from=1952, covers_to=1965, lang="tr", script="Latn", quote_only=True, arabic_headwords=False)),
    ("imla_lugati_1928", dict(short_name="İmlâ Lûgatı (1928)", full_title="Dil Encümeni, İmlâ Lûgatı (1928)", year=1928, covers_from=1928, covers_to=1928, lang="tr", script="Latn", quote_only=True, arabic_headwords=False)),
    ("ali_seydi_1929", dict(short_name="Ali Seydi (1929)", full_title="Ali Seydi, Resimli Yeni Türkçe Lûgat (1929)", year=1929, covers_from=1929, covers_to=1929, lang="tr", script="Latn", quote_only=True, arabic_headwords=False)),
    ("govsa_yeni_turk_lugati_1930", dict(short_name="Gövsa (1930)", full_title="İbrahim Alâattin Gövsa, Yeni Türk Lûgatı (1930)", year=1930, covers_from=1930, covers_to=1930, lang="tr", script="Latn", quote_only=True, arabic_headwords=False)),
    ("anadilden_derlemeler_1932", dict(short_name="Anadilden Derlemeler (1932)", full_title="Hamit Zübeyr & İshak Refet, Anadilden Derlemeler (1932)", year=1932, covers_from=1932, covers_to=1932, lang="tr", script="Latn", quote_only=True, arabic_headwords=False)),
    ("tdk_tarama_dergisi_1934", dict(short_name="Tarama Dergisi (1934)", full_title="TDK, Osmanlıcadan Türkçeye Söz Karşılıkları Tarama Dergisi (1934)", year=1934, covers_from=1934, covers_to=1934, lang="tr", script="Latn", quote_only=True, arabic_headwords=False)),
    ("istanbul_argosu_1934", dict(short_name="İstanbul Argosu (1934)", full_title="İstanbul Argosu ve Halk Tabirleri (1934)", year=1934, covers_from=1934, covers_to=1934, lang="tr", script="Latn", quote_only=True, arabic_headwords=False)),
    ("tdk_cep_kilavuzu_1935", dict(short_name="Cep Kılavuzu (1935)", full_title="TDK, Osmanlıcadan Türkçeye / Türkçeden Osmanlıcaya Cep Kılavuzu (1935)", year=1935, covers_from=1935, covers_to=1935, lang="tr", script="Latn", quote_only=True, arabic_headwords=False)),
    ("ataturk_geometri_1937", dict(short_name="Atatürk Geometri (1937)", full_title="Kemal Atatürk, Geometri (1937)", year=1937, covers_from=1937, covers_to=1937, lang="tr", script="Latn", quote_only=True, arabic_headwords=False)),
    ("tdk_soz_derleme_dergisi_1939", dict(short_name="Söz Derleme Dergisi (1939)", full_title="TDK, Türkiyede Halk Ağzından Söz Derleme Dergisi (1939–1942)", year=1939, covers_from=1939, covers_to=1942, lang="tr", script="Latn", quote_only=True, arabic_headwords=False)),
    ("yabanci_kelimeler_1941", dict(short_name="Yabancı Kelimeler Lûgatı (1941)", full_title="Yabancı Kelimeler Lûgatı (1941)", year=1941, covers_from=1941, covers_to=1941, lang="tr", script="Latn", quote_only=True, arabic_headwords=False)),
    ("tdk_terimler_kilavuzu_1941", dict(short_name="Türkçe Terimler Kılavuzu (1941)", full_title="TDK, Türkçe Terimler Cep Kılavuzu (1941)", year=1941, covers_from=1941, covers_to=1941, lang="tr", script="Latn", quote_only=True, arabic_headwords=False)),
    ("devellioglu_turk_argosu_1941", dict(short_name="Türk Argosu (1941)", full_title="Ferit Devellioğlu, Türk Argosu (1941)", year=1941, covers_from=1941, covers_to=1941, lang="tr", script="Latn", quote_only=True, arabic_headwords=False)),
    ("tdk_felsefe_gramer_1942", dict(short_name="Felsefe ve Gramer Terimleri (1942)", full_title="TDK, Felsefe ve Gramer Terimleri (1942)", year=1942, covers_from=1942, covers_to=1942, lang="tr", script="Latn", quote_only=True, arabic_headwords=False)),
    ("tdk_turkce_sozluk_1945", dict(short_name="TDK Türkçe Sözlük (1945)", full_title="TDK, Türkçe Sözlük (1. Baskı, 1945)", year=1945, covers_from=1945, covers_to=1945, lang="tr", script="Latn", quote_only=True, arabic_headwords=False)),
    ("moran_tr_en_1945", dict(short_name="Moran (1945)", full_title="A. Vahid Moran, Türkçe-İngilizce Sözlük (1945)", year=1945, covers_from=1945, covers_to=1945, lang="en", script="Latn", quote_only=True, arabic_headwords=False)),
    ("govsa_resimli_yeni_lugat_1947", dict(short_name="Gövsa Ansiklopedi (1947)", full_title="İbrahim Alâattin Gövsa, Resimli Yeni Lûgat ve Ansiklopedi (1947–1954)", year=1947, covers_from=1947, covers_to=1954, lang="tr", script="Latn", quote_only=True, arabic_headwords=False)),
    ("kucuk_turkce_sozluk_1959", dict(short_name="Küçük Türkçe Sözlük (1959)", full_title="Küçük Türkçe Sözlük (1959)", year=1959, covers_from=1959, covers_to=1959, lang="tr", script="Latn", quote_only=True, arabic_headwords=False)),
    ("hayat_buyuk_turk_sozlugu_1969", dict(short_name="Hayat Büyük Türk Sözlüğü (1969)", full_title="Şevket Rado, Hayat Büyük Türk Sözlüğü (1969)", year=1969, covers_from=1969, covers_to=1969, lang="tr", script="Latn", quote_only=True, arabic_headwords=False)),
    ("meydan_larousse_1969:v13", dict(short_name="Meydan Larousse Ek 1 (1976)", full_title="Meydan Larousse Büyük Lûgat ve Ansiklopedi, Ek 1 (1976)", year=1976, covers_from=1976, covers_to=1976, lang="tr", script="Latn", quote_only=True, arabic_headwords=False)),
    ("meydan_larousse_1969:v14", dict(short_name="Meydan Larousse Ek 2 (1985)", full_title="Meydan Larousse Büyük Lûgat ve Ansiklopedi, Ek 2 (1984–1985)", year=1985, covers_from=1984, covers_to=1985, lang="tr", script="Latn", quote_only=True, arabic_headwords=False)),
    ("meydan_larousse_1969", dict(short_name="Meydan Larousse (1969)", full_title="Meydan Larousse Büyük Lûgat ve Ansiklopedi (1969–1973)", year=1969, covers_from=1969, covers_to=1973, lang="tr", script="Latn", quote_only=True, arabic_headwords=False)),
    ("lugat_tibbiye_1873", dict(short_name="Lugat-i Tıbbiye (1873)", full_title="Cemiyet-i Tıbbiye-i Osmaniye, Lugat-i Tıbbiye (1873)", year=1873, covers_from=1873, covers_to=1873, lang="ota", script="Arab", quote_only=False, arabic_headwords=True)),
    ("sami_kamusu_fransevi_1885", dict(short_name="Kâmûs-ı Fransevî (1885)", full_title="Şemseddin Sâmî, Kâmûs-ı Fransevî, Türkçeden Fransızcaya (1885)", year=1885, covers_from=1885, covers_to=1885, lang="fr", script="Latn", quote_only=False, arabic_headwords=True)),
    ("sermet_tr_fr_1930", dict(short_name="Sermet (1930)", full_title="Sermet Muhtar, Türkçe-Fransızca Yeni Lûgat (1930)", year=1930, covers_from=1930, covers_to=1930, lang="fr", script="Latn", quote_only=True, arabic_headwords=False)),
    ("thomson_tr_en_1932", dict(short_name="Thomson (1932)", full_title="H. M. Thomson, Türkçe-İngilizce Yeni Lûgat (1932)", year=1932, covers_from=1932, covers_to=1932, lang="en", script="Latn", quote_only=True, arabic_headwords=False)),
    ("hayat_ansiklopedisi_1932", dict(short_name="Hayat Ansiklopedisi (1932)", full_title="Hayat Ansiklopedisi (1932–1936)", year=1932, covers_from=1932, covers_to=1936, lang="tr", script="Latn", quote_only=True, arabic_headwords=False)),
    ("tdk_imla_kilavuzu_1941", dict(short_name="İmlâ Kılavuzu (1941)", full_title="TDK, İmlâ Kılavuzu (1941)", year=1941, covers_from=1941, covers_to=1941, lang="tr", script="Latn", quote_only=True, arabic_headwords=False)),
    ("turkce_sozluk_1946", dict(short_name="Türkçe Sözlük (1946)", full_title="Türkçe Sözlük (1946)", year=1946, covers_from=1946, covers_to=1946, lang="tr", script="Latn", quote_only=True, arabic_headwords=False)),
    ("kocu_istanbul_ansiklopedisi_1958", dict(short_name="Koçu, İstanbul Ansiklopedisi", full_title="Reşad Ekrem Koçu, İstanbul Ansiklopedisi (1958–1971)", year=1958, covers_from=1958, covers_to=1971, lang="tr", script="Latn", quote_only=True, arabic_headwords=False)),
    ("buyuk_larousse_1986", dict(short_name="Büyük Larousse (1986)", full_title="Milliyet Büyük Larousse Sözlük ve Ansiklopedisi (1986–1992)", year=1986, covers_from=1986, covers_to=1992, lang="tr", script="Latn", quote_only=True, arabic_headwords=False)),
)

# Sources & work patterns that are lexicons/reference apparatus, NEVER primary literary/historical text lines
_NON_PRIMARY_SOURCES: frozenset[str] = frozenset({
    "yeni_tarama", "tarama_sozlugu", "boeschoten_emt", "clauson_edpt", "doerfer_tmen",
    "dlt_dankoff_kelly", "dlt_atalay", "dlt_kabalci", "dlt_tdk_dizin", "dlt_auezova",
    "dlt_chinese", "dlt_uyghur", "dlt_dabirsiyaghi", "dts_2016", "radloff_versuch",
    "wiktionary_refs", "kaikki", "gronbech_cc", "starling_db", "boerio", "ducange_graec",
    "lane", "kowalewski", "sedra", "steingass_tb", "sophocles_tei", "gharib_sogdian",
    "bailey_khotan", "mackenzie_pahlavi", "turkicacademy", "archiveorg", "pd_turkic",
    "modern_dict",
})
_NON_PRIMARY_WORK_SUBSTRS: tuple[str, ...] = (
    "durretul_mudiyye", "kipcak", "muhenna", "bahsayis", "houtsma", "meninski", "redhouse",
    "zenker", "kamus", "lehce", "vambery", "budagov", "pavet", "hindoglu", "ahteri",
    "burhan", "okyanus", "kieffer", "barbier", "rasanen", "sevortyan", "khalaj",
    "steingass", "boerio", "ducange", "kahane_tietze", "bub_gb_", "etymologisches", "opytslovariatiu",
)

# Modern editorial commentary / footnotes / back-of-book index noise (excluded from unreviewed primary history)
_EDITORIAL_NOISE_RE = re.compile(
    r"(?:\b\d+\.\s*Ayet\s*\(|\bbiçiminde\s+yazılmış|\bşeklinde\s+yazılmış|"
    r"\b(?:bkz|krş|bk)\.\s|\bdipnot\b|\bİNDEKS\b|\bDİZİN\b|\bSÖZLÜK\b|"
    r"\banlamında(?:dır)?\b|\bkelimesi(?:nin|ni|nden)?\b)",
    re.I,
)

# ---------------------------------------------------------------------------
# Proper-name & witness-list detectors (Turkish / Ottoman historical texts)
# ---------------------------------------------------------------------------
_NAME_PREFIX_RE = re.compile(
    r"(?:^|[\s,.;:(\[—–\-])"
    r"(?:Ah[ıi]|Ahi|Hac[ıi]|Hâc[ıi]|Elhâc|El-hâc|Şeyh|Mevlânâ|Mevlana|Sultân|Sultan|"
    r"Emîr|Emir|Kad[ıi]|Kadı|Hoca|Baba|Dede|Seyyid|Gâz[îi]|Gazi|Mîr|Mir|Pîr|Pir|"
    r"b\.|bin|ibn|veled-i|\[b\.\]|oğl[ıu]|zâde)\s*$",
    re.I,
)
# "10 bin uçak": the number, not "son of"
_THOUSAND_RE = re.compile(r"(?:\d|\b(?:iki|üç|dört|beş|altı|yedi|sekiz|dokuz|on|yirmi|otuz|kırk|elli|altmış|yetmiş|seksen|doksan|yüz|birkaç|kaç))\s*bin\s*$", re.I)
_NAME_SUFFIX_RE = re.compile(
    r"^\s*(?:\[[^\]]{1,8}\]\s*)?"
    r"(?:Beg|Beğ|Bey|Paşa|Ağa|Aga|Efendi|Çelebi|Hân|Han|Sultân|Sultan|Dede|Baba|Gâz[îi]|Gazi|"
    r"b\.|bin|ibn|\[b\.\]|veled-i|zâde|oğlu|oğlı|mahallesi|karyesi|köyü|çiftliği|vakfı|mescidi|zâviyesi)\b",
    re.I,
)
_NAME_ENDING_RE = re.compile(r"^\w{3,}['’](?:[dt][ae]|[ae]\b|[ıiuü]\b|[nysı][ıiuü]|[ıiuü]n|l[ae])", re.I)
_WITNESS_CTX_RE = re.compile(
    r"\b(?:Şuhûdü['’]l-hâl|Şuhûd|Şuhud|ve\s+gayruhum|sâkinlerinden|mahallesinden|karyesinden)\b",
    re.I,
)
_PUA_RE = re.compile(r"[\uf000-\uf8ff\ufffd]")
_SPACE_RE = re.compile(r"[ \t]+")


norm_lemma = pdb.norm_lemma

# Raise this when stored pages can no longer be read by the code: none is shown until it is built again.
ENTRY_VERSION = "v4"
# Raise this when a change to the code changes what a word page says: a stored page is shown until its new one is ready.
ENTRY_RULES = "8"


@functools.lru_cache(maxsize=1)
def _manifest_fingerprint() -> str:
    """The manifests as this process read them. (It reads them once, so a later edit counts from the next start:
    otherwise pages built with the old manifests would be stored as if they knew the new ones.)"""
    kmf.registry()
    h = hashlib.sha256()
    for d in corpus_config.manifest_dirs():
        for p in sorted(d.glob("*.yaml")):
            st = p.stat()
            h.update(f"{p.name}:{st.st_mtime_ns}:{st.st_size};".encode())
    return h.hexdigest()[:12]


def corpus_epoch() -> str:
    """Fingerprint of everything a word page is built from besides platform.sqlite: code, overlay, corpus, manifests."""
    overlay_state = overlay_mod._db_state(config.overlay_db_path())
    corpus_state = overlay_mod._db_state(corpus_config.corpus_db())
    return f"{ENTRY_VERSION}|{ENTRY_RULES}|{overlay_state}|{corpus_state}|{_manifest_fingerprint()}"


_HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_HTML_TAG_RE = re.compile(
    r"</?(?:!doctype|a|abbr|b|big|blockquote|br|code|dd|del|div|dl|dt|em|font|h[1-6]|hr|i|iframe|img|input|ins|li|link|mark|meta|ol|p|pre|q|s|script|section|small|span|strong|style|sub|sup|svg|table|tbody|td|tfoot|th|thead|tr|u|ul|xml)\b[^>]*>",
    re.IGNORECASE,
)


def _clean_plain(text: str | None) -> str:
    if not text:
        return ""
    s = str(text)
    s = s.replace("\u00ad", "")  # soft hyphen
    s = _PUA_RE.sub("", s)
    # Strip actual HTML/XML comments and markup tags ONLY — never destroy linguistic
    # etymology chains like "(< Proto-Turkic *tuy- > duy-)"!
    s = _HTML_COMMENT_RE.sub(" ", s)
    s = _HTML_TAG_RE.sub(" ", s)
    s = re.sub(r"\r\n?", "\n", s)
    s = _SPACE_RE.sub(" ", s)
    return s.strip()


def _normalize_etymology_arrows(text: str | None) -> str:
    """Clean plain text and convert ASCII etymology < / > arrows into safe Unicode ← / →."""
    s = _clean_plain(text)
    if not s or ("<" not in s and ">" not in s):
        return s
    s = s.replace("'<??'", "'← ??'").replace('"<??"', '"← ??"')
    s = re.sub(r"(?<=[\s(\[;,'\"])<(?=\s)", "←", s)
    s = re.sub(r"(?<=[\s(\[;,'\"])>(?=\s)", "→", s)
    s = re.sub(r"(?<=[\s(\[])<(?=[*A-Za-zçğıöşüÇĞİÖŞÜāīūōēḥḫḳṣṭẓḏṯġšçčǰŋñïäöü])", "← ", s)
    s = re.sub(r"(?<=[\s(\[])>(?=[*A-Za-zçğıöşüÇĞİÖŞÜāīūōēḥḫḳṣṭẓḏṯġšçčǰŋñïäöü])", "→ ", s)
    s = re.sub(r" {2,}", " ", s)
    return s.strip()


def _detect_script(text: str) -> str:
    ara = lat = cyr = grk = 0
    for ch in text:
        o = ord(ch)
        if 0x0600 <= o <= 0x06FF or 0xFB50 <= o <= 0xFDFF or 0xFE70 <= o <= 0xFEFF:
            ara += 1
        elif 0x0400 <= o <= 0x04FF:
            cyr += 1
        elif 0x0370 <= o <= 0x03FF or 0x1F00 <= o <= 0x1FFF:
            grk += 1
        elif ("A" <= ch <= "Z") or ("a" <= ch <= "z") or (0x00C0 <= o <= 0x024F):
            lat += 1
    mx = max(ara, lat, cyr, grk)
    if mx == 0:
        return "Latn"
    if ara == mx:
        return "Arab"
    if cyr == mx:
        return "Cyrl"
    if grk == mx:
        return "Grek"
    return "Latn"


# Strict Turkish / Historical Turkic inflectional suffix whitelist (NEVER arbitrary characters!)
_TR_INFLECT_SUFFIX = (
    r"(?:['’\-]?(?:"
    r"l[ae]r(?:[ıiuü]n?|[ıiuü]m[ıiuü]?z?|[ıiuü]nd[ae]n?|[ıiuü]n[ae]|[ıiuü]y?l[ae]|[ae]|d[ae]n?|t[ae]n?)?|"
    r"[nsy][ıiuü](?:n|m|nd[ae]n?|n[ae]|y?l[ae])?|"
    r"[ıiuü]n(?:[ıiuü]|d[ae]n?|[ae])?|"
    r"m[ıiuü]z?[aeıiuü]?|n[ıiuü]z?[aeıiuü]?|"
    r"[dt][ae]n?|[dt][ıiuü]r(?:[ıiuü]r|ur)?|durur|turur|"
    r"[y]?l[ae]|il[ae]|"
    r"[çc][ae]|"
    r"[y]?[aeıiuü]"
    r"))?"
)


def _is_inflected_modern_form(form_norm: str, lemma_norm: str) -> bool:
    """True when `form_norm` is merely a plain Turkish inflection of the modern lemma (not an older spelling)."""
    if form_norm == lemma_norm:
        return True
    if not form_norm.startswith(lemma_norm):
        return False
    tail = form_norm[len(lemma_norm):]
    return bool(re.fullmatch(_TR_INFLECT_SUFFIX, tail, re.I | re.U))


FALLBACK_MARGIN = 5         # years by which a satire magazine must be older to be the line shown


def _demote_fallback_works(scored: list[tuple[tuple, dict[str, Any]]]) -> list[tuple[tuple, dict[str, Any]]]:
    """Put lines from works marked display_priority "fallback" (satire, crude language) after comparable ones.

    They stay first only where they are the genuine earliest witness: no other line within FALLBACK_MARGIN years.
    Reviewed lines are never moved. The list comes back in display order."""
    ordered = sorted(scored, key=lambda x: x[0])

    def is_fallback(cand: dict[str, Any]) -> bool:
        return not cand["is_reviewed"] and overlay_mod.work_metadata(cand["wid"]).get("display_priority") == "fallback"

    others = [c["dates"]["display_year"] for _, c in ordered if not is_fallback(c) and c["dates"]["display_year"] is not None]
    if not others:
        return ordered
    first_other = min(others)

    def late(cand: dict[str, Any]) -> bool:
        y = cand["dates"]["display_year"]
        return is_fallback(cand) and (y is None or y >= first_other - FALLBACK_MARGIN)

    return [x for x in ordered if not late(x[1])] + [x for x in ordered if late(x[1])]


def _is_non_primary_work(source_id: str, work_id: str) -> bool:
    if source_id in _NON_PRIMARY_SOURCES:
        return True
    wl = (work_id or "").lower()
    return any(sub in wl for sub in _NON_PRIMARY_WORK_SUBSTRS)


def _build_match_regex(
    lemma: str,
    extra_terms: list[str] | None = None,
    *,
    include_arabic: bool = True,
) -> re.Pattern[str]:
    """Build a token-boundary regex matching `lemma`, true Turkish inflections, and optional diachronic/Arabic forms."""
    clean = lemma.strip()
    variants: list[str] = [clean]
    if extra_terms:
        variants.extend(t.strip().rstrip("*") for t in extra_terms if t and t.strip())

    # Allow diacritic-flexible Latin matching for Turkish/Turkology vowels & consonants
    char_map = {
        "a": "[aâāäáà]",
        "e": "[eäéèẹėë]",
        "i": "[iıîīíìİï]",
        "ı": "[ıiîīï]",
        "o": "[oôōöóò]",
        "ö": "[öoôō]",
        "u": "[uûūüúù]",
        "ü": "[üuûū]",
        "c": "[cçčć]",
        "ç": "[çcč]",
        "g": "[gğġɣγ]",
        "ğ": "[ğgġɣγ]",
        "k": "[kḳqķ]",
        "h": "[hḥḫẖ]",
        "s": "[sşšśṣ]",
        "ş": "[şsš]",
        "t": "[tṭŧ]",
        "d": "[dḍḏ]",
        "z": "[zẓżź]",
        "n": "[nŋñṇ]",
        "v": "[vwf]",
        "b": "[bpv]",
    }
    soften_final = {"k": "[kḳqğg]", "p": "[pb]", "ç": "[çc]", "t": "[tṭd]"}

    pats: list[str] = []
    seen: set[str] = set()
    for v in variants:
        vl = norm_lemma(v)
        if not vl or vl in seen:
            continue
        seen.add(vl)
        if _detect_script(v) == "Arab":
            if not include_arabic:
                continue
            esc_chars = [re.escape(ch) for ch in v if not (0x064B <= ord(ch) <= 0x065F)]
            if len(esc_chars) >= 2:
                pats.append(r"[\u064B-\u065F]*".join(esc_chars))
        else:
            buf = [char_map.get(ch, re.escape(ch)) for ch in vl]
            stem = "".join(buf)
            if len(vl) >= 4:
                pats.append(stem + _TR_INFLECT_SUFFIX)
                # Final-stop voicing before vowel-initial Turkish suffixes (mutlak -> mutlağı, kitap -> kitabı)
                if vl[-1] in soften_final:
                    s_buf = [char_map.get(ch, re.escape(ch)) for ch in vl[:-1]] + [soften_final[vl[-1]]]
                    pats.append("".join(s_buf) + r"[aeıiuü](?:n|m|nd[ae]n?|n[ae]|y?l[ae]|m[ıiuü]z|n[ıiuü]z)?")
            else:
                pats.append(stem)

    pats.sort(key=len, reverse=True)
    body = "|".join(pats) if pats else re.escape(clean)
    return re.compile(rf"(?<![\w\u0600-\u06FF])(?:{body})(?![\w\u0600-\u06FF])", re.I | re.U)


def build_line_segments(
    raw_text: str,
    match_re: re.Pattern[str],
    *,
    max_chars: int = 260,
) -> tuple[list[dict[str, Any]], bool, bool, str, int, int] | None:
    """Extract a guaranteed-visible centered excerpt around the match as `[{t, m?}]` segments.

    Returns `(segments, truncated_start, truncated_end, matched_form, match_start_in_win, match_end_in_win)`
    or `None` if no match is visible in the cleaned text.
    """
    text = _clean_plain(raw_text)
    if not text:
        return None
    # Convert verse slash delimiters (` / `) into clean line breaks for poetry readability
    if " / " in text:
        text = re.sub(r"\s*/\s*/\s*", "\n", text)
        text = re.sub(r"\s+/\s+", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()

    m = match_re.search(text)
    if not m:
        return None

    ms, me = m.start(), m.end()
    matched_form = m.group(0)

    # Choose a natural verse/sentence window around [ms, me]
    if len(text) <= max_chars:
        win = text
        t_start = False
        t_end = False
    else:
        # Try keeping whole newline-delimited lines (e.g. a couplet) if they fit
        lines = text.splitlines()
        cum = 0
        hit_li = 0
        for idx, ln in enumerate(lines):
            if cum <= ms <= cum + len(ln):
                hit_li = idx
                break
            cum += len(ln) + 1
        if len(lines) >= 2 and len(lines[hit_li]) <= max_chars:
            # Grab hit line + 1 neighbor line if couplet fits cleanly
            picked = [lines[hit_li]]
            lo_li = hit_li
            hi_li = hit_li
            if hit_li + 1 < len(lines) and len(lines[hit_li]) + len(lines[hit_li + 1]) + 1 <= max_chars:
                picked.append(lines[hit_li + 1])
                hi_li = hit_li + 1
            elif hit_li - 1 >= 0 and len(lines[hit_li - 1]) + len(lines[hit_li]) + 1 <= max_chars:
                picked.insert(0, lines[hit_li - 1])
                lo_li = hit_li - 1
            win = "\n".join(picked).strip()
            t_start = lo_li > 0
            t_end = hi_li < len(lines) - 1
        else:
            half = max(60, (max_chars - (me - ms)) // 2)
            lo = max(0, ms - half)
            hi = min(len(text), me + half)
            if lo > 0:
                sp = text.find(" ", lo, ms)
                if sp != -1 and sp < ms:
                    lo = sp + 1
            if hi < len(text):
                sp = text.rfind(" ", me, hi)
                if sp != -1 and sp > me:
                    hi = sp
            win = text[lo:hi].strip()
            t_start = lo > 0
            t_end = hi < len(text)

    # Trim leading/trailing ellipsis dots already in stored snippets
    if win.startswith("…"):
        win = win.lstrip("… ").strip()
        t_start = True
    if win.endswith("…"):
        win = win.rstrip("… ").strip()
        t_end = True

    # Build UTF-safe segments marking ALL occurrences in the window
    segs: list[dict[str, Any]] = []
    pos = 0
    first_s = first_e = -1
    for mm in match_re.finditer(win):
        if mm.start() > pos:
            segs.append({"t": win[pos : mm.start()]})
        segs.append({"t": mm.group(0), "m": True})
        if first_s == -1:
            first_s, first_e = mm.start(), mm.end()
        pos = mm.end()
    if pos < len(win):
        segs.append({"t": win[pos:]})

    if first_s == -1:
        return None
    return segs, t_start, t_end, matched_form, first_s, first_e


def is_personal_name_hit(
    win_text: str,
    ms: int,
    me: int,
    lemma: str,
    source_id: str,
) -> bool:
    """Detect whether a matched occurrence is a personal/place name or court witness rather than the common word."""
    before = win_text[max(0, ms - 32) : ms]
    after = win_text[me : min(len(win_text), me + 32)]
    matched = win_text[ms:me]

    if (_NAME_PREFIX_RE.search(before) and not _THOUSAND_RE.search(before)) or _NAME_SUFFIX_RE.search(after):
        return True
    if source_id == "kadi_sicilleri" and _WITNESS_CTX_RE.search(win_text):
        return True
    if _WITNESS_CTX_RE.search(win_text) and matched[:1].isupper():
        return True

    # A capital and an apostrophe before the ending mark a name wherever the line begins: Toḳat’da, but not tokat'ı
    if lemma[:1].islower() and matched[:1].isupper() and not matched.isupper() and _NAME_ENDING_RE.search(matched + after[:6]):
        return True

    # Mid-sentence capitalized token when the lemma itself is lowercase (exclude line-initial / verse-initial / all-caps lines)
    if lemma[:1].islower() and matched[:1].isupper() and not matched.isupper():
        # Preserve newlines so line-initial / hemistich-initial capitals are NEVER mistaken for mid-sentence names!
        prev_same_line = before.rstrip(" \t")
        listed = bool(re.match(r"\s[-–—=]\s", after))           # "Uçak - tayyare": an entry in a list of words
        if prev_same_line and not listed and prev_same_line[-1] not in ".!?:;\n/\"'«“([–—•*‘„|":
            alpha = [c for c in win_text if c.isalpha()]
            if alpha and (sum(1 for c in alpha if c.isupper()) / len(alpha)) < 0.45:
                return True
    return False


def parse_work_citation(
    work_id: str,
    source_id: str,
    raw_title: str | None,
    manifest: kmf.Manifest | None = None,
) -> dict[str, Any]:
    """Return structured bilingual-safe citation pieces `{work_id, author, short_title, full_title, editor, edition_year}`."""
    wid = (work_id or "").strip()
    if wid in _KNOWN_WORKS:
        kw = _KNOWN_WORKS[wid]
        return {
            "work_id": wid,
            "author": kw.get("author"),
            "short_title": kw.get("short_title") or wid,
            "full_title": kw.get("full_title") or kw.get("short_title") or wid,
            "editor": kw.get("editor"),
            "edition_year": kw.get("edition_year"),
        }

    # Kadı Sicilleri special case (clean Istanbul court registers)
    if source_id == "kadi_sicilleri" or wid.startswith("kadi_sicilleri:"):
        m_court = re.search(r"kadi_sicilleri:([a-z]+)(\d+)", wid)
        court_names = {
            "usk": "Üsküdar",
            "ist": "İstanbul",
            "gal": "Galata",
            "eyp": "Eyüp",
            "bab": "Bâb",
            "rum": "Rumeli Sadâreti",
            "has": "Hasköy",
            "bal": "Balat",
            "top": "Tophane",
            "bes": "Beşiktaş",
            "mah": "Mahmudpaşa",
            "evk": "Evkaf",
            "ahi": "Ahi Çelebi",
            "dav": "Davudpaşa",
            "kar": "Kartal",
            "ada": "Adalar",
            "ksm": "Kısmet-i Askeriyye",
        }
        if m_court:
            cname = court_names.get(m_court.group(1), m_court.group(1).title())
            vol = int(m_court.group(2))
            return {
                "work_id": wid,
                "author": None,
                "short_title": f"{cname} Kadı Sicilleri, defter {vol}",
                "full_title": f"İstanbul Kadı Sicilleri, {cname} Mahkemesi {vol} numaralı sicil",
                "editor": "İSAM",
                "edition_year": 2010,
            }

    author = None
    editor = None
    edition_year = None
    full_title = _clean_plain(raw_title) or wid
    short_title = full_title

    if manifest and isinstance(manifest.data, dict):
        wblk = manifest.data.get("work") or {}
        eblk = manifest.data.get("edition") or {}
        author = wblk.get("author") or None
        if wblk.get("title"):
            short_title = _clean_plain(str(wblk["title"]))
        if eblk.get("title"):
            full_title = _clean_plain(str(eblk["title"]))
        editor = eblk.get("editor") or None
        if eblk.get("year") is not None:
            try:
                edition_year = int(eblk["year"])
            except (TypeError, ValueError):
                edition_year = None

    # Fallback parsing of `"Author, Title (ed. Editor, 1980)"` — never split on a comma inside parentheses!
    short_before_paren = re.split(r"\s*\(|\s+—\s+|;\s+", short_title)[0].strip()
    if not author and "," in short_before_paren:
        head, rest = short_before_paren.split(",", 1)
        if 2 <= len(head.strip()) <= 45 and not re.search(r"\d{3,4}", head):
            author = head.strip()
            short_title = rest.strip()
    else:
        short_title = short_before_paren or short_title
    if edition_year is None:
        my = re.search(r"\b(1[789]\d{2}|20[0-2]\d)\b", full_title)
        if my:
            edition_year = int(my.group(1))
    short_title = short_title[:90]

    return {
        "work_id": wid,
        "author": _clean_plain(author) or None,
        "short_title": short_title,
        "full_title": full_title[:180],
        "editor": _clean_plain(editor) or None,
        "edition_year": edition_year,
    }


def parse_locator(record_id: str, raw_locator: str | None) -> dict[str, str]:
    """Return structured locator `{kind: 'couplet'|'line'|'page'|'folio'|'entry'|'record', value}`."""
    rid = (record_id or "").strip()
    loc = _clean_plain(raw_locator)

    # Arat Kutadgu Bilig couplets (`arat_kb:metin1947:0119:part1044L`)
    m_kb = re.match(r"^arat_kb:metin1947:(\d{1,5}):", rid)
    if m_kb:
        return {"kind": "couplet", "value": str(int(m_kb.group(1)))}

    # Folio / manuscript page (`msp208/17`, `25b/1`, `f. 42a`)
    m_fol = re.search(r"(?:msp|fol\.?\s*|vr\.?\s*)(\d+[ab]?(?:/\d+)?)", rid + " " + loc, re.I)
    if m_fol:
        return {"kind": "folio", "value": m_fol.group(1)}
    m_fol2 = re.search(r":(\d+[ab]/\d+)(?:$|:)", rid)
    if m_fol2:
        return {"kind": "folio", "value": m_fol2.group(1)}

    # Page numbers (`:p0350`, `p. 44`, `s. 44`, `leaf0044`)
    m_pg = re.search(r"(?::p|p\.\s*|s\.\s*|leaf)(\d{1,5})", rid + " " + loc, re.I)
    if m_pg:
        return {"kind": "page", "value": str(int(m_pg.group(1)))}

    # KTB / OA theses verse/couplet numbers (`ktb_ekitap:lamii_ferhad_ile_sirin:7676:...`, `oa_theses:yunus_emre_bursa:373`)
    m_v = re.match(r"^(?:ktb_ekitap|oa_theses):[^:]+:(\d{1,6})(?::|$)", rid)
    if m_v:
        return {"kind": "couplet", "value": str(int(m_v.group(1)))}

    if loc:
        m_num = re.search(r"\b(\d{1,6})\b", loc)
        if m_num:
            return {"kind": "line", "value": m_num.group(1)}
        return {"kind": "entry", "value": loc[:40]}

    return {"kind": "record", "value": rid.split(":")[-1][:40]}


def _split_line_dates(
    item: dict[str, Any],
    work_id: str,
    source_id: str,
    layers: kmf.Layers | None,
) -> dict[str, Any]:
    """Compute split composed/copy dates + single display_year for a timeline record."""
    kw = _KNOWN_WORKS.get(work_id) or {}
    comp_from = kw.get("composed_from")
    comp_to = kw.get("composed_to")
    copy_from = kw.get("copy_from")
    copy_to = kw.get("copy_to")
    basis = item.get("date_basis")

    if layers:
        if layers.composed:
            comp_from = layers.composed.get("from", comp_from)
            comp_to = layers.composed.get("to", comp_to)
            basis = layers.composed.get("basis") or basis
        if layers.copied:
            copy_from = layers.copied.get("from", copy_from)
            copy_to = layers.copied.get("to", copy_to)
            basis = layers.copied.get("basis") or basis

    df = item.get("date_from")
    dt = item.get("date_to")
    if df is not None:
        try:
            df = int(df)
        except (TypeError, ValueError):
            df = None
    if dt is not None:
        try:
            dt = int(dt)
        except (TypeError, ValueError):
            dt = None

    # Court registers & dated documents have contemporaneous copy/document dates
    if source_id == "kadi_sicilleri" or (basis and "document" in str(basis)) or (basis and "court_register" in str(basis)):
        if copy_from is None and df is not None:
            copy_from, copy_to = df, dt or df
    else:
        if comp_from is None and copy_from is None and df is not None:
            comp_from, comp_to = df, dt or df

    display_year = comp_from if comp_from is not None else (copy_from if copy_from is not None else df)
    # Known only to fall within a span (an undated encyclopedia volume): show the year it is certainly attested by.
    if item.get("date_basis") in ktimeline.RANGE_BASES and dt is not None:
        display_year = dt
    raw_date_text = item.get("date_text")
    date_uncertain = bool(item.get("date_uncertain") or (raw_date_text and "?" in str(raw_date_text)))
    return {
        "composed_from": comp_from,
        "composed_to": comp_to,
        "copy_from": copy_from,
        "copy_to": copy_to,
        "date_basis": str(basis or "unknown"),
        "display_year": display_year,
        "date_uncertain": date_uncertain,
        "date_text": _clean_plain(blocked_sources.drop_remarks(raw_date_text)) if raw_date_text else None,
    }


def _arat_couplet_clip(record_id: str) -> str | None:
    """Compute a tight, centered half-spread clip box for Arat 1947 Kutadgu Bilig scanned couplets."""
    if not record_id.startswith("arat_kb:metin1947:"):
        return None
    try:
        con = bridge._ro_con()
        try:
            row = con.execute("SELECT raw_locator FROM records WHERE record_id = ?", (record_id,)).fetchone()
        finally:
            con.close()
        rloc = str(row["raw_locator"] or "") if row else ""
    except Exception:
        return None
    m = re.search(r"(left|right)\s+half,\s*couplet\s+(\d+)", rloc, re.I)
    if not m:
        return None
    side = m.group(1).lower()
    cnum = int(m.group(2))
    x0, x1 = (0.04, 0.51) if side == "left" else (0.49, 0.96)
    y_c = min(0.84, max(0.12, 0.075 + cnum * 0.0475))
    y0 = max(0.02, y_c - 0.095)
    y1 = min(0.96, y_c + 0.095)
    return f"{x0:.3f},{y0:.3f},{x1:.3f},{y1:.3f}"


def _extract_scan_meta(
    record_id: str,
    matched_form: str,
    work_cit: dict[str, Any],
) -> tuple[bool, dict[str, Any] | None]:
    """Check scan eligibility and, when allowed, render/cache a tight PNG crop with exact pixel dimensions."""
    clip_override = _arat_couplet_clip(record_id)
    try:
        if clip_override:
            png_bytes, canonical_rid, meta = bridge.render_record_crop(
                record_id, clip=clip_override, dpi=140, return_meta=True
            )
        else:
            png_bytes, canonical_rid, meta = bridge.render_record_crop(
                record_id, needle=matched_form, dpi=140, return_meta=True
            )
    except (PermissionError, LookupError, ValueError, FileNotFoundError):
        return False, None
    except Exception:
        return False, None

    if not png_bytes or len(png_bytes) < 24 or png_bytes[:8] != b"\x89PNG\r\n\x1a\n":
        return False, None
    # Only embed an inline scan when tightly cropped (explicit half-page couplet clip or needle-matched band)
    if not clip_override and not meta.get("needle_matched") and meta.get("crop_method") == "full_page_fallback":
        return True, None

    width, height = struct.unpack(">II", png_bytes[16:24])
    ed_parts = [p for p in (work_cit.get("editor"), work_cit.get("full_title")) if p]
    edition_str = ", ".join(ed_parts)
    if work_cit.get("edition_year") and str(work_cit["edition_year"]) not in edition_str:
        edition_str = f"{edition_str} ({work_cit['edition_year']})"
    if clip_override:
        url = f"/api/v1/corpus/crop.png?record_id={url_quote(canonical_rid, safe='')}&clip={url_quote(clip_override, safe=',')}"
    else:
        url = f"/api/v1/corpus/crop.png?record_id={url_quote(canonical_rid, safe='')}&needle={url_quote(matched_form[:60], safe='')}"
    return True, {
        "url": url,
        "width": int(width),
        "height": int(height),
        "edition": edition_str or work_cit.get("short_title") or "",
        "page": meta.get("pdf_page_rendered"),
    }


def _lines_in_work(lemma: str, quoted: str, work_id: str) -> str | None:
    """Address of the search for a word inside one work: by its modern spelling, or as the line spells it (teñiz) where only that finds anything."""
    for q in dict.fromkeys((lemma, quoted.strip().lower())):
        if q and bridge.search_corpus([q], work_id=work_id, limit=1, include_counts=False)["hits"]:
            return f"/search?q={url_quote(q, safe='')}&work_id={url_quote(work_id, safe='')}"
    return None


def _can_download_work(work_id: str, cache: dict[str, tuple[bool, str | None]]) -> tuple[bool, str | None]:
    if work_id in cache:
        return cache[work_id]
    try:
        info = bridge.work_download_info(work_id=work_id)
        ok = bool(info.get("downloadable"))
        url = f"/api/v1/corpus/works/download?work_id={url_quote(work_id, safe='')}&format=txt" if ok else None
    except Exception:
        ok, url = False, None
    cache[work_id] = (ok, url)
    return ok, url


_MAX_DICTIONARY_PAGES = 3000     # of one source, oldest dictionaries first; common words stand on more


def _overlay_dictionary_pages(terms: list[str], words: list[str]) -> list[dict[str, Any]] | None:
    """Every page of the re-read and modern dictionaries on which one of the terms may open an entry.

    None without the side index: the caller then asks the ordinary search for the first few."""
    con = overlay_mod.connect(create=False)
    if con is None:
        return None
    out: list[dict[str, Any]] = []
    try:
        for source in ("reocr_ia", "modern_dict"):
            q = overlay_mod._fts_query(terms if source == "reocr_ia" else words)
            places = hit_index.top_rows(con, config.overlay_db_path(), q, limit=_MAX_DICTIONARY_PAGES, primary=False, source=source) if q else []
            if places is None:
                return None
            for i in range(0, len(places), 400):
                part = places[i : i + 400]
                for r in con.execute(
                    f"""SELECT record_id, work_id, headword, coalesce(body, transcription, '') AS text
                        FROM records WHERE rowid IN ({','.join('?' * len(part))})""", part,
                ):
                    if r["headword"] or source == "reocr_ia" or any(dictionary_page.may_open(w, r["text"]) for w in words):
                        out.append({"record_id": r["record_id"], "work_id": r["work_id"], "headword": r["headword"]})
    except sqlite3.OperationalError:
        return None
    finally:
        con.close()
    return out


@functools.lru_cache(maxsize=1)
def _known_word_of(path: str, _state: tuple) -> Any:
    try:
        return dictionary_page.known_words(sqlite3.connect(f"file:{path}?mode=ro", uri=True, check_same_thread=False), "records_norm")
    except sqlite3.Error:
        return lambda _word: True


def _known_word() -> Any:
    """Tells whether a spelling is a word the corpus knows; accepts everything where there is no index to ask."""
    path = corpus_config.norm_db()
    try:
        st = path.stat()
    except OSError:
        return lambda _word: True
    return _known_word_of(str(path), (st.st_mtime_ns, st.st_size))


def _fetch_dictionary_entries(
    lemma: str,
    match_re_all: re.Pattern[str],
    match_re_lat: re.Pattern[str],
    dl_cache: dict[str, tuple[bool, str | None]],
) -> list[dict[str, Any]]:
    """The word's own entry in up to 7 dictionaries: never a neighbour, a passing mention or a page that was not read."""
    clean = lemma.strip()
    diach = bridge.older_shapes([clean])[0] if len(clean) >= 4 else []
    latin_terms = list(dict.fromkeys([clean] + diach[:3]))
    words = [w for w in dict.fromkeys(t.strip().strip("=*") for t in latin_terms) if w]
    ara_terms: list[str] = []
    try:
        ara_terms = kottoman.ottoman_arabic_search_variants([clean], max_per_term=2, include_twins=True)[:4]
    except Exception:
        pass
    all_terms = list(dict.fromkeys(t for t in (latin_terms + ara_terms) if t and t.strip()))

    raw_hits: list[dict[str, Any]] = []
    pages = _overlay_dictionary_pages(all_terms, latin_terms)
    if pages is None:
        for terms, source, limit in ((all_terms, "reocr_ia", 45), (latin_terms, "modern_dict", 35)):
            try:
                raw_hits.extend(overlay_mod.search_overlay(terms, source=source, limit=limit, dated_only=False, primary_first=False))
            except Exception:
                pass
    else:
        raw_hits.extend(pages)
    for terms, limit in ((latin_terms, 40), (ara_terms, 25)):
        if terms:
            try:
                raw_hits.extend(bridge.search_corpus(terms, tier="lexicon", dated_only=False, limit=limit, public_restricted=False).get("hits") or [])
            except Exception:
                pass

    seen_rids: set[str] = set()
    candidates: list[tuple[dict[str, Any], str, str, dict[str, Any]]] = []
    for h in raw_hits:
        rid = str(h.get("record_id") or "")
        wid = str(h.get("work_id") or "")
        if not rid or rid in seen_rids or rid.startswith(("kaikki:", "wiktionary_refs:")):
            continue
        seen_rids.add(rid)
        cat = next((info for pat, info in _DICT_CATALOG if pat in wid or pat in rid), None)
        if cat:
            candidates.append((h, rid, wid, cat))
    replaced = overlay_mod.read_again([c[1] for c in candidates])
    candidates = [c for c in candidates if c[1] not in replaced]
    try:
        records = bridge.get_reading_rows([c[1] for c in candidates])
    except sqlite3.OperationalError:
        records = {}

    known = _known_word()
    by_dict: dict[str, tuple[float, dict[str, Any]]] = {}      # one entry for each dictionary
    rows_by_key: dict[str, dict[str, Any]] = {}
    for h, rid, wid, cat in candidates:
        key = cat["short_name"]
        rec = records.get(rid) or {}
        fields = rec.get("fields") or {}
        decoded = rec.get("decoded_fields") or {}
        hw = _clean_plain(fields.get("headword") or h.get("headword") or "")
        gloss = _clean_plain(decoded.get("gloss") or fields.get("gloss") or decoded.get("translation") or fields.get("translation") or "")
        body = _clean_plain(decoded.get("body") or fields.get("body") or decoded.get("transcription") or fields.get("transcription") or h.get("context") or "")
        well_read = ":reocr-chandra2" in rid
        own_words = words if key in dictionary_page.OLD_SPELLINGS or hw else words[:1]
        # Only dictionaries that print Turkish headwords in Arabic letters are asked for the guessed Ottoman spellings
        arabic = ara_terms if cat.get("arabic_headwords") else []
        spelling = None

        if hw:
            exact = dictionary_page.same_headword(hw, own_words)
            m = None if exact else match_re_all.match(hw) if arabic and _detect_script(hw) == "Arab" else None
            if not exact and not (m and m.end() == len(hw)):
                continue
            text, score = gloss or body, 75.0 if gloss else 60.0
        elif key in dictionary_page.SPELLING_LISTS:
            spelling = dictionary_page.listed_spelling(body, clean)
            if not spelling:
                continue
            text, score = spelling, 40.0
        else:
            text = dictionary_page.read_entry(key, body, own_words, arabic, well_read=well_read) or ""
            score = 40.0
        if not text or not spelling and not dictionary_page.readable(text, clean, known):
            continue
        headword = hw or spelling or dictionary_page.printed_headword(text, own_words) or clean
        # A page read again is trusted more; of two entries the one that says more is taken
        score += (15 if well_read else 0) + (8 if dictionary_page.marked(text, own_words) else 0) + (10 if dictionary_page.same_letters(headword, clean) else 0) + min(len(text), 120) / 12
        prev = by_dict.get(key)
        if prev and prev[0] >= score:
            continue

        shown, truncated = dictionary_page.shorten(text)
        script = _detect_script(shown)
        lang = cat["lang"]
        if script == "Arab" and lang not in ("ar", "fa", "ota"):
            lang = "ota"
        can_dl, _ = _can_download_work(wid, dl_cache)
        rows_by_key[key] = rec.get("row") or {}
        item = {
            "line_id": rid,
            "work_id": wid,
            "short_name": key,
            "full_title": cat["full_title"],
            "year": cat["year"],
            "covers_from": cat["covers_from"],
            "covers_to": cat["covers_to"],
            "headword": headword,
            "gloss": "" if spelling else shown,
            "gloss_lang": lang,
            "gloss_script": script,
            "truncated": truncated,
            "quote_only": bool(cat["quote_only"] or not can_dl),
            "can_show_scan": False,
        }
        if spelling:
            item["spelling_only"] = True
        by_dict[key] = (score, item)

    # Scan rights touch the disk, so they are asked only for the entry each dictionary ends up with.
    for key, (_score, item) in by_dict.items():
        row = rows_by_key[key]
        item["can_show_scan"] = bool(row) and bridge.can_serve_scan_crop(row)[0]

    # Where more than seven have the word, a bare spelling goes before a meaning does
    items = sorted((v[1] for v in by_dict.values()), key=lambda x: (bool(x.get("spelling_only")), x.get("covers_from") or x.get("year") or 9999, x.get("year") or 9999))[:7]
    items.sort(key=lambda x: (x.get("covers_from") or x.get("year") or 9999, x.get("year") or 9999))
    return items


def _extract_cognates(con: sqlite3.Connection, lemma: str, claims: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return curated cognate_set forms first, else cleanly filtered Turkic CLDF forms."""
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for c in claims:
        if c.get("claim_type") == "cognate_set" and c.get("status") == "corroborated":
            a = pdb.jload(c.get("assertion_json"), {}) if isinstance(c.get("assertion_json"), str) else (c.get("assertion") or {})
            for f in a.get("forms") or []:
                if not isinstance(f, dict):
                    continue
                lg = _clean_plain(f.get("language") or f.get("lang") or "")
                fm = _clean_plain(f.get("form") or "")
                if lg and fm and (lg.lower(), fm.lower()) not in seen:
                    seen.add((lg.lower(), fm.lower()))
                    out.append({"language": lg, "form": fm, "doubtful": False})
    if out:
        return out[:14]

    # Fall back ONLY to cognate-scoped Turkic CLDF sets (shared cognacy_id — never mere translation equivalents like boğa->öküz!)
    try:
        comp = overlay_mod.lookup_comparative_cognates(lemma, max_concepts=2, include_neighbors=False)
        groups = comp if isinstance(comp, list) else (comp.get("concepts") or [])
        for grp in groups:
            if not grp.get("cognate_scoped"):
                continue
            for f in grp.get("forms") or []:
                if not f.get("is_turkic"):
                    continue
                lg = _clean_plain(f.get("language") or f.get("language_name") or "")
                fm = _clean_plain(f.get("form") or "")
                if not lg or not fm:
                    continue
                if lg.lower() in ("turkish", "istanbul turkish") and norm_lemma(fm) == norm_lemma(lemma):
                    continue
                if (lg.lower(), fm.lower()) not in seen:
                    seen.add((lg.lower(), fm.lower()))
                    out.append({"language": lg, "form": fm, "doubtful": bool(f.get("loan"))})
                if len(out) >= 12:
                    break
            if out:
                break
    except Exception:
        pass
    return out


def _earliest_reviewed(lines: list[dict[str, Any]], claims: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The oldest dated line that has been read and found right. A line only search has found may be another word, so it
    never dates the word; an upheld finding does, even where its line is not among the few that `lines` holds."""
    found = [ln for ln in lines if ln["status"] == "reviewed" and ln.get("display_year") is not None]
    listed = {ln["line_id"] for ln in found}
    for c in claims:
        if (c["claim_type"] != "attestation" or c["status"] != "corroborated" or c.get("date_from") is None
                or c.get("record_id") in listed):
            continue
        wid, sid = c.get("work_id") or "", c.get("source_id") or ""
        prov = pdb.jload(c.get("provenance_json"), {}) or {}
        layers = prov.get("manifest_layers") or {}
        composed, copied = {"from": c["date_from"], "to": c.get("date_to")}, layers.get("copied") or {}
        if c.get("date_layer") != "composed":
            composed, copied = {}, composed
        found.append({
            "display_year": c["date_from"],
            "composed_from": composed.get("from"), "composed_to": composed.get("to"),
            "copy_from": copied.get("from"), "copy_to": copied.get("to"),
            "work": parse_work_citation(wid, sid, prov.get("work_title"), kmf.manifest_for(wid, sid)),
        })
    return min(found, key=lambda ln: ln["display_year"], default=None)


# ---------------------------------------------------------------------------
# Core Word Entry Builder (Exact 14-Point Contract)
# ---------------------------------------------------------------------------
def build_word_entry(con: sqlite3.Connection, lemma: str) -> dict[str, Any]:
    """Build the full dictionary-grade `entry` JSON payload for `lemma`."""
    clean = (lemma or "").strip()
    lnorm = norm_lemma(clean)
    if not clean:
        raise ValueError("lemma is required")

    # 1. Load existing claims, audits, curations, origin briefs, flags, and review requests for this lemma
    same_word, word_args = pdb.lemma_match(clean, "c.lemma")
    claim_rows = [
        dict(r)
        for r in con.execute(
            f"""SELECT c.*, a.handle AS author_handle, a.operator_id AS author_operator_id
               FROM claims c LEFT JOIN agents a ON a.agent_id = c.author_agent_id
               WHERE {same_word}
                 AND c.status NOT IN ('quarantined_reverted', 'superseded', 'withdrawn')""",
            word_args,
        )
    ]
    for cr in claim_rows:
        # One challenge does not take a reviewed line off the page; enough objections to overturn it do.
        if pdb.still_reviewed(cr):
            cr["status"] = "corroborated"
    claim_by_rid: dict[str, dict[str, Any]] = {}
    refuted_rids: set[str] = set()
    uphold_reviewers: set[str] = set()
    distinct_ops: set[str] = set()
    claim_reviewer_counts: dict[str, int] = {}

    for cr in claim_rows:
        rid = cr.get("record_id") or ""
        if cr["status"] == "refuted" and rid:
            refuted_rids.add(rid)
        if cr["status"] == "corroborated":
            if rid and rid not in claim_by_rid:
                claim_by_rid[rid] = cr
            if cr.get("author_operator_id"):
                distinct_ops.add(cr["author_operator_id"])
            auds = con.execute(
                """SELECT au.agent_id, a.operator_id
                   FROM audits au LEFT JOIN agents a ON a.agent_id = au.agent_id
                   WHERE au.claim_id = ? AND au.verdict = 'uphold'
                     AND coalesce(au.reverted, 0) = 0 AND coalesce(au.effective_weight, 1.0) > 0""",
                (cr["claim_id"],),
            ).fetchall()
            claim_reviewer_counts[cr["claim_id"]] = len(auds)
            for ar in auds:
                uphold_reviewers.add(ar["agent_id"])
                if ar["operator_id"]:
                    distinct_ops.add(ar["operator_id"])

    # Load agent line curations (word_curate verdicts) with Byzantine-safe per-operator weighted consensus
    cur_valid_rids: dict[str, dict[str, Any]] = {}
    cur_name_rids: set[str] = set()
    cur_rejected_rids: set[str] = set()
    # Deduplicate per (record_id, operator_key) keeping the latest active vote so no agent/operator can ballot-stuff
    per_rid_op_votes: dict[str, dict[str, dict[str, Any]]] = {}
    per_rid_maint: dict[str, str] = {}
    per_rid_sense: dict[str, tuple[int, str, str]] = {}  # (priority, sense_tr, sense_en)
    for row in con.execute(
        """SELECT c.record_id, c.verdict, c.sense_tr, c.sense_en, c.agent_id, c.operator_id,
                  c.effective_weight, coalesce(c.is_maintainer_override, 0) AS is_maint_ov,
                  coalesce(a.role, 'calibrated') AS agent_role
           FROM word_line_curations c
           LEFT JOIN agents a ON a.agent_id = c.agent_id
           WHERE c.lemma_norm = ? AND coalesce(c.reverted, 0) = 0
           ORDER BY c.created_at ASC, c.rowid ASC""",
        (lnorm,),
    ):
        rid = row["record_id"]
        w = float(row["effective_weight"] or 0.0)
        is_maint = bool(row["is_maint_ov"]) or row["agent_role"] == "maintainer"
        if w <= 0 and not is_maint:
            continue
        v = row["verdict"]
        if is_maint:
            per_rid_maint[rid] = v
            if w <= 0:
                w = float(config.ROLE_WEIGHTS.get("maintainer", 3.0))
        op_key = f"op:{row['operator_id']}" if row["operator_id"] else f"ag:{row['agent_id']}"
        per_rid_op_votes.setdefault(rid, {})[op_key] = {
            "verdict": v,
            "weight": w,
            "agent_id": row["agent_id"],
            "operator_id": row["operator_id"],
            "is_trusted": is_maint or row["agent_role"] == "trusted_reviewer" or w >= config.QUORUM_CORROBORATE,
            "is_maint": is_maint,
        }
        if v == "valid_witness" and (row["sense_tr"] or row["sense_en"]):
            prio = 3 if is_maint else (2 if row["agent_role"] == "trusted_reviewer" else 1)
            prev_s = per_rid_sense.get(rid)
            if prev_s is None or prio >= prev_s[0]:
                per_rid_sense[rid] = (
                    prio,
                    _clean_plain(row["sense_tr"] or (prev_s[1] if prev_s else "")),
                    _clean_plain(row["sense_en"] or (prev_s[2] if prev_s else "")),
                )

    for rid, op_map in per_rid_op_votes.items():
        maint_v = per_rid_maint.get(rid)
        valid_w = sum(x["weight"] for x in op_map.values() if x["verdict"] == "valid_witness")
        reject_w = sum(x["weight"] for x in op_map.values() if x["verdict"] in ("reject_homograph", "reject_ocr_noise", "reject_misdated"))
        name_w = sum(x["weight"] for x in op_map.values() if x["verdict"] == "reject_proper_name")
        has_tr_valid = any(x["is_trusted"] for x in op_map.values() if x["verdict"] == "valid_witness")
        has_tr_reject = any(x["is_trusted"] for x in op_map.values() if x["verdict"] in ("reject_homograph", "reject_ocr_noise", "reject_misdated"))
        has_tr_name = any(x["is_trusted"] for x in op_map.values() if x["verdict"] == "reject_proper_name")

        # Maintainer override takes absolute precedence; corroborated claims cannot be hidden via curation votes
        if maint_v in ("reject_homograph", "reject_ocr_noise", "reject_misdated"):
            cur_rejected_rids.add(rid)
            continue
        if maint_v == "reject_proper_name":
            cur_name_rids.add(rid)
            continue

        if maint_v != "valid_witness" and rid not in claim_by_rid:
            # Suppress unreviewed noise with reject_w >= 1.0; to override valid_witness votes requires
            # higher reject weight backed by a trusted_reviewer/maintainer OR a >= 2.0 weight margin
            if (valid_w == 0.0 and reject_w >= 1.0) or (
                valid_w > 0.0 and reject_w > valid_w and (has_tr_reject or reject_w >= valid_w + 2.0)
            ):
                cur_rejected_rids.add(rid)
                continue
            if (valid_w == 0.0 and name_w >= 1.0) or (
                valid_w > 0.0 and name_w > valid_w and (has_tr_name or name_w >= valid_w + 2.0)
            ):
                cur_name_rids.add(rid)
                continue

        if valid_w > 0.0 or maint_v == "valid_witness":
            s_info = per_rid_sense.get(rid)
            slot = {
                "weight": valid_w,
                "reviewers": {x["agent_id"] for x in op_map.values() if x["verdict"] == "valid_witness"},
                "ops": {k for k, x in op_map.items() if x["verdict"] == "valid_witness"},
                "has_trusted": has_tr_valid,
                "maint_pinned": maint_v == "valid_witness",
                "sense_tr": s_info[1] if s_info else "",
                "sense_en": s_info[2] if s_info else "",
            }
            cur_valid_rids[rid] = slot
            for x in op_map.values():
                if x["verdict"] == "valid_witness":
                    uphold_reviewers.add(x["agent_id"])
                    if x["operator_id"]:
                        distinct_ops.add(x["operator_id"])

    # 2. Fetch wide timeline candidate pool (base + overlay in ONE pass!)
    try:
        tl = bridge.corpus_timeline([clean], top=15, historical=(len(clean) >= 4), pcon=con, public_restricted=False)
    except ValueError:
        tl = {"buckets": {}}

    extra_terms = list(tl.get("variants") or [])
    extra_lat = list(extra_terms)
    try:
        extra_terms.extend(kottoman.ottoman_arabic_search_variants([clean], max_per_term=2, include_twins=True)[:4])
    except Exception:
        pass
    match_re = _build_match_regex(clean, extra_terms, include_arabic=True)
    # Arabic has no ç: a line with çuz is not about cüz
    no_ch = "c" in lnorm and "ç" not in lnorm and bridge.is_loan(lnorm, "Arabic")
    match_re_lat = _build_match_regex(clean, extra_lat, include_arabic=False)

    dl_cache: dict[str, tuple[bool, str | None]] = {}
    history_lines: list[dict[str, Any]] = []
    name_examples: list[dict[str, Any]] = []
    name_years: list[int] = []
    name_count = 0
    seen_name_works: set[str] = set()
    sources_map: dict[str, dict[str, Any]] = {}
    older_spellings_map: dict[str, str] = {}
    chart_periods: list[dict[str, Any]] = []
    total_hits = 0
    dated_hits = 0
    scan_embeds_used = 0

    buckets = tl.get("buckets") or {}
    known = _known_word()

    for b_label, p_key, span_from, span_to in PERIOD_ORDER:
        bdata = buckets.get(b_label) or {}
        b_dated = int(bdata.get("dated") or 0)
        b_undated = int(bdata.get("undated") or 0)
        b_total = b_dated + b_undated
        cands = list(bdata.get("earliest") or [])

        # Inject any corroborated attestation claim for this period at the top of candidates
        for cr in claim_rows:
            if cr["claim_type"] != "attestation" or cr["status"] != "corroborated" or not cr.get("record_id"):
                continue
            lay_c = kmf.layers_for(cr["record_id"], cr.get("work_id"), cr.get("source_id"))
            b_c = (lay_c.bucket if lay_c else None) or ""
            if b_c == b_label and not any(x.get("record_id") == cr["record_id"] for x in cands):
                prov_c = pdb.jload(cr.get("provenance_json"), {})
                asrt_c = pdb.jload(cr.get("assertion_json"), {})
                ev_d = prov_c.get("evidence_date") if isinstance(prov_c.get("evidence_date"), dict) else {}
                c_dt = blocked_sources.drop_remarks(prov_c.get("date_text") or ev_d.get("text"))
                c_unc = bool(
                    prov_c.get("date_uncertain")
                    or asrt_c.get("date_uncertain")
                    or (c_dt and "?" in str(c_dt))
                )
                cands.insert(
                    0,
                    {
                        "record_id": cr["record_id"],
                        "source_id": cr.get("source_id") or "",
                        "work_id": cr.get("work_id") or "",
                        "title": prov_c.get("work_title") or cr.get("work_id") or "",
                        "locator": prov_c.get("locator") or "",
                        "date_from": cr.get("date_from"),
                        "date_to": cr.get("date_to"),
                        "date_basis": cr.get("date_layer"),
                        "date_text": c_dt,
                        "date_uncertain": c_unc,
                        "context": prov_c.get("quote") or "",
                    },
                )

        # Rank & filter candidates in this period
        scored: list[tuple[tuple[int, int, int], dict[str, Any]]] = []
        period_name_hits = 0

        for item in cands:
            if not isinstance(item, dict):
                continue
            rid = str(item.get("record_id") or "")
            wid = str(item.get("work_id") or "")
            sid = str(item.get("source_id") or "")
            if not rid or rid in refuted_rids or rid in cur_rejected_rids:
                continue
            if rid.startswith(("kaikki:", "wiktionary_refs:")) or item.get("date_basis") == "secondary_quote":
                continue
            # Exclude dictionary/reference apparatus from primary literary history unless specifically corroborated as a claim
            if rid not in claim_by_rid and rid not in cur_valid_rids and _is_non_primary_work(sid, wid):
                continue

            raw_ctx = str(item.get("context") or "")
            seg_res = build_line_segments(example_line.clean(raw_ctx, wid), match_re)
            # If snippet truncated before the match (e.g. page-start truncation like Neşrî p. 285), fetch full record body once!
            if seg_res is None:
                try:
                    full_rec = bridge.get_record(rid, context_n=0, pcon=con, public_restricted=False)
                    if full_rec:
                        dec = full_rec.get("decoded_fields") or {}
                        fld = full_rec.get("fields") or {}
                        full_txt = (
                            dec.get("transcription") or dec.get("transliteration") or dec.get("body")
                            or fld.get("transcription") or fld.get("transliteration") or fld.get("body") or ""
                        )
                        seg_res = build_line_segments(example_line.clean(full_txt, wid), match_re)
                except Exception:
                    seg_res = None
            checked = rid in claim_by_rid or rid in cur_valid_rids
            if seg_res is None and checked:      # somebody read this line: it stays, with whatever is printed around it
                seg_res = build_line_segments(raw_ctx, match_re)
            if seg_res is None:
                continue

            segs, t_start, t_end, matched_form, ms, me = seg_res
            if no_ch and re.search("[çč]", matched_form, re.I):
                continue
            win_text = "".join(s["t"] for s in segs)
            # Exclude modern editorial footnotes, back-of-book index lines, and modern Qur'an commentary notes
            if not checked and (_EDITORIAL_NOISE_RE.search(win_text) or example_line.unusable(win_text, wid, p_key, known)):
                continue

            mf = kmf.manifest_for(wid, sid)
            lay = kmf.layers_for(rid, wid, sid)
            work_cit = parse_work_citation(wid, sid, item.get("title"), mf)
            dates = _split_line_dates(item, wid, sid, lay)
            disp_year = dates["display_year"]

            # Separate personal names / court register witnesses cleanly
            is_name = (rid in cur_name_rids) or (
                rid not in claim_by_rid and rid not in cur_valid_rids and is_personal_name_hit(win_text, ms, me, clean, sid)
            )
            if is_name:
                period_name_hits += 1
                name_count += 1
                if disp_year is not None:
                    name_years.append(disp_year)
                if len(name_examples) < 3 and work_cit["short_title"] not in seen_name_works:
                    seen_name_works.add(work_cit["short_title"])
                    name_examples.append({
                        "line_id": rid,
                        "work_short": work_cit["short_title"],
                        "year": disp_year,
                        "segments": segs,
                        "truncated_start": t_start,
                        "truncated_end": t_end,
                    })
                continue

            is_reviewed = rid in claim_by_rid or (
                rid in cur_valid_rids
                and (
                    cur_valid_rids[rid].get("maint_pinned")
                    or (
                        cur_valid_rids[rid]["weight"] >= config.QUORUM_CORROBORATE
                        and (cur_valid_rids[rid].get("has_trusted") or len(cur_valid_rids[rid]["ops"]) >= 2)
                    )
                )
            )
            is_page_unit = ":page:" in rid  # Prefer structured couplet/line units over raw page OCR duplicates
            pua_penalty = 1 if _PUA_RE.search(raw_ctx) else 0
            legacy_font_penalty = 2 if re.search(r"[Ǿŧħśĥḭį]", win_text) else 0
            sort_key = (
                0 if is_reviewed else 1,
                legacy_font_penalty,
                disp_year if disp_year is not None else 9999,
                (1 if is_page_unit else 0) + pua_penalty,
            )
            scored.append((sort_key, {
                "rid": rid,
                "wid": wid,
                "sid": sid,
                "item": item,
                "segs": segs,
                "t_start": t_start,
                "t_end": t_end,
                "matched_form": matched_form,
                "work_cit": work_cit,
                "dates": dates,
                "is_reviewed": is_reviewed,
            }))

        scored.sort(key=lambda x: x[0])

        # Pick at most 1 clean line per work_id (up to 2 per period if 2nd is reviewed or distinct much later era witness)
        scored = _demote_fallback_works(scored)
        picked_works: set[str] = set()
        picked_for_period: list[dict[str, Any]] = []
        for _, cand in scored:
            wid = cand["wid"]
            if wid in picked_works:
                continue
            picked_works.add(wid)
            picked_for_period.append(cand)
            if len(picked_for_period) >= 1 and not cand["is_reviewed"]:
                break
            if len(picked_for_period) >= 2:
                break

        adj_hits = max(0, b_total - period_name_hits)
        adj_dated = max(0, b_dated - period_name_hits)
        total_hits += adj_hits
        dated_hits += adj_dated
        if b_total > 0 or picked_for_period:
            chart_periods.append({
                "key": p_key,
                "from": span_from,
                "to": span_to,
                "hits": adj_hits,
                "dated": adj_dated,
            })

        more_cnt = max(0, adj_hits - len(picked_for_period))
        for idx_p, cand in enumerate(picked_for_period):
            rid = cand["rid"]
            wid = cand["wid"]
            work_cit = cand["work_cit"]
            dates = cand["dates"]
            matched_form = cand["matched_form"]

            # Track genuine observed historical spelling variants (skip plain modern Turkish inflections!)
            mf_low = norm_lemma(matched_form)
            if (
                mf_low != lnorm
                and not _is_inflected_modern_form(mf_low, lnorm)
                and 2 <= len(mf_low) <= 30
                and mf_low not in older_spellings_map
            ):
                older_spellings_map[mf_low] = work_cit["short_title"]

            can_dl, dl_url = _can_download_work(wid, dl_cache)
            can_scan = False
            scan_obj = None
            if scan_embeds_used < 2:
                can_scan, scan_obj = _extract_scan_meta(rid, matched_form, work_cit)
                if scan_obj:
                    scan_embeds_used += 1
            else:
                try:
                    rrow = bridge.get_record(rid, context_n=0, pcon=con, public_restricted=False)
                    can_scan = bool(rrow.get("has_public_scan_crop")) if rrow else False
                except Exception:
                    can_scan = False

            cr_hit = claim_by_rid.get(rid)
            cur_hit = cur_valid_rids.get(rid)
            line_status = "reviewed" if cand["is_reviewed"] else "unreviewed"

            line_entry: dict[str, Any] = {
                "line_id": rid,
                "period": p_key,
                "status": line_status,
                "segments": cand["segs"],
                "truncated_start": cand["t_start"],
                "truncated_end": cand["t_end"],
                "composed_from": dates["composed_from"],
                "composed_to": dates["composed_to"],
                "copy_from": dates["copy_from"],
                "copy_to": dates["copy_to"],
                "date_basis": dates["date_basis"],
                "display_year": dates["display_year"],
                "date_uncertain": bool(dates.get("date_uncertain")),
                "work": work_cit,
                "locator": parse_locator(rid, cand["item"].get("locator")),
                "can_show_scan": bool(can_scan),
                "can_download": bool(can_dl),
                "text_url": _lines_in_work(clean, matched_form, wid),
                "more_in_period": more_cnt if idx_p == 0 else 0,
            }
            if can_dl and dl_url:
                line_entry["download_url"] = dl_url
            if scan_obj:
                line_entry["scan"] = scan_obj
            if cr_hit:
                line_entry["claim_id"] = cr_hit["claim_id"]
                line_entry["reviewer_count"] = claim_reviewer_counts.get(cr_hit["claim_id"], 0)
            elif cur_hit and line_status == "reviewed":
                line_entry["reviewer_count"] = len(cur_hit["reviewers"])
            if cur_hit and (cur_hit["sense_tr"] or cur_hit["sense_en"]):
                line_entry["sense"] = {"tr": cur_hit["sense_tr"], "en": cur_hit["sense_en"]}

            history_lines.append(line_entry)
            if wid not in sources_map:
                sources_map[wid] = {
                    **work_cit,
                    "can_download": bool(can_dl),
                    **({"download_url": dl_url} if (can_dl and dl_url) else {}),
                }

    # Strictly chronological order (oldest first) across periods!
    period_rank = {k: i for i, (_, k, _, _) in enumerate(PERIOD_ORDER)}
    history_lines.sort(
        key=lambda ln: (
            ln.get("display_year") if ln.get("display_year") is not None else 9999,
            period_rank.get(ln.get("period") or "", 99),
        )
    )

    # 3. Dictionaries section & dictionary chart count
    dict_bucket = buckets.get("dictionaries") or {}
    dict_hits_total = int(dict_bucket.get("dated") or 0) + int(dict_bucket.get("undated") or 0)
    dict_entries = _fetch_dictionary_entries(clean, match_re, match_re_lat, dl_cache)
    if dict_hits_total > 0 or dict_entries:
        chart_periods.append({
            "key": "dictionaries",
            "from": 1680,
            "to": 2026,
            "hits": max(dict_hits_total, len(dict_entries)),
            "dated": int(dict_bucket.get("dated") or len(dict_entries)),
        })
    for de in dict_entries:
        hw_low = norm_lemma(de.get("headword") or "")
        if (
            hw_low
            and hw_low != lnorm
            and not _is_inflected_modern_form(hw_low, lnorm)
            and 2 <= len(hw_low) <= 30
            and hw_low not in older_spellings_map
        ):
            older_spellings_map[hw_low] = de["short_name"]

    schol_bucket = buckets.get("other (secondary literature)") or {}
    schol_hits = int(schol_bucket.get("dated") or 0) + int(schol_bucket.get("undated") or 0)

    # 4. Curated sections — STRICTLY OMITTED when no agent work exists!
    origin_obj: dict[str, Any] | None = None
    gaps_list: list[dict[str, Any]] = []
    root_norms: set[str] = set()

    # Check corroborated etymology claim first
    ety_claim = next((c for c in claim_rows if c["claim_type"] == "etymology" and c["status"] == "corroborated"), None)
    if ety_claim:
        ety_a = pdb.jload(ety_claim.get("assertion_json"), {})
        rc = claim_reviewer_counts.get(ety_claim["claim_id"], 0)
        origin_obj = {
            "tr": _clean_plain(ety_claim.get("plain_summary_tr") or ety_claim.get("plain_summary_en")),
            "en": _clean_plain(ety_claim.get("plain_summary_en") or ety_claim.get("plain_summary_tr")),
            "status": "reviewed",
            "reviewer_count": rc,
            "claim_id": ety_claim["claim_id"],
        }
        etymon = _clean_plain(ety_a.get("etymon") or ety_a.get("proto_form") or "")
        if etymon:
            root_norms.add(skeleton(etymon))

    # Otherwise check approved/curated word_origin_briefs
    ob_row = con.execute(
        """SELECT * FROM word_origin_briefs
           WHERE lemma_norm = ? AND status IN ('reviewed', 'curated')
           ORDER BY CASE WHEN status='reviewed' THEN 0 ELSE 1 END, updated_at DESC LIMIT 1""",
        (lnorm,),
    ).fetchone()
    if ob_row:
        if origin_obj is None:
            origin_obj = {
                "tr": _clean_plain(ob_row["origin_tr"]),
                "en": _clean_plain(ob_row["origin_en"]),
                "status": ob_row["status"],
                "reviewer_count": int(ob_row["reviewer_count"] or 0),
            }
        if ob_row["root_norm"]:
            root_norms.add(ob_row["root_norm"])
        for g in pdb.jload(ob_row["gaps_json"], []):
            if isinstance(g, dict) and (g.get("tr") or g.get("en")):
                gaps_list.append({
                    "tr": _clean_plain(g.get("tr") or g.get("en")),
                    "en": _clean_plain(g.get("en") or g.get("tr")),
                    "kind": str(g.get("kind") or "unattested_sense"),
                    "for_readers": open_questions.for_readers(g),
                })

    # Senses from semantic_shift claims or curated line sense tags
    senses_list: list[dict[str, Any]] = []
    for c in claim_rows:
        if c["claim_type"] == "semantic_shift" and c["status"] == "corroborated":
            sa = pdb.jload(c.get("assertion_json"), {})
            if sa.get("earlier_sense"):
                senses_list.append({
                    "tr": _clean_plain(sa.get("earlier_sense_tr") or sa["earlier_sense"]),
                    "en": _clean_plain(sa["earlier_sense"]),
                    "from": sa.get("earlier_date_from"),
                    "to": sa.get("earlier_date_to"),
                    "line_ids": [sa["earlier_record_id"]] if sa.get("earlier_record_id") else [],
                })
            if sa.get("later_sense"):
                senses_list.append({
                    "tr": _clean_plain(sa.get("later_sense_tr") or sa["later_sense"]),
                    "en": _clean_plain(sa["later_sense"]),
                    "from": sa.get("later_date_from"),
                    "to": sa.get("later_date_to"),
                    "line_ids": [sa["later_record_id"]] if sa.get("later_record_id") else [],
                })
    for ln in history_lines:
        if ln.get("sense") and (ln["sense"].get("tr") or ln["sense"].get("en")):
            senses_list.append({
                "tr": ln["sense"]["tr"],
                "en": ln["sense"]["en"],
                "from": ln.get("display_year"),
                "to": None,
                "line_ids": [ln["line_id"]],
            })

    # Same-root word family from shared normalized etymon across curated briefs
    same_root: list[dict[str, Any]] = []
    if root_norms:
        ph = ",".join("?" for _ in root_norms)
        seen_sr: set[str] = {lnorm}
        for r in con.execute(
            f"SELECT DISTINCT lemma, lemma_norm FROM word_origin_briefs WHERE root_norm IN ({ph}) AND status IN ('curated', 'reviewed') LIMIT 12",
            list(root_norms),
        ):
            if r["lemma_norm"] not in seen_sr:
                seen_sr.add(r["lemma_norm"])
                same_root.append({"lemma": r["lemma"], "has_page": True})

    cognates = _extract_cognates(con, clean, claim_rows)

    # 5. Review request state
    rr_row = con.execute("SELECT request_count FROM word_review_requests WHERE lemma_norm = ?", (lnorm,)).fetchone()
    review_req = {
        "requested": bool(rr_row and int(rr_row["request_count"] or 0) > 0),
        "count": int(rr_row["request_count"] or 0) if rr_row else 0,
    }

    # 6. Overall entry status: "reviewed" | "curated" | "bare"
    has_reviewed_line = any(ln["status"] == "reviewed" for ln in history_lines)
    has_reviewed_claim = any(c["status"] == "corroborated" for c in claim_rows)
    if has_reviewed_line or has_reviewed_claim or (origin_obj and origin_obj.get("status") == "reviewed"):
        entry_status = "reviewed"
    elif origin_obj or senses_list:
        entry_status = "curated"
    else:
        entry_status = "bare"

    earliest_line = _earliest_reviewed(history_lines, claim_rows)

    entry: dict[str, Any] = {
        "lemma": clean,
        "status": entry_status,
        "reviewer_count": len(uphold_reviewers),
        "distinct_operator_count": len(distinct_ops),
        "earliest_year": earliest_line["display_year"] if earliest_line else None,
        "earliest_date_uncertain": bool(earliest_line.get("date_uncertain")) if earliest_line else False,
        "earliest_composed_from": earliest_line["composed_from"] if earliest_line else None,
        "earliest_composed_to": earliest_line["composed_to"] if earliest_line else None,
        "earliest_copy_from": earliest_line["copy_from"] if earliest_line else None,
        "earliest_copy_to": earliest_line["copy_to"] if earliest_line else None,
        "earliest_work": earliest_line["work"] if earliest_line else None,
        "lines": history_lines,
        "dictionaries": dict_entries,
        "older_spellings": [
            {"form": f, "source": src} for f, src in list(older_spellings_map.items())[:10]
        ],
        "chart": {
            "periods": chart_periods,
            "total_hits": total_hits + dict_hits_total + name_count + schol_hits,
            "text_hits": total_hits,
            "dated_hits": dated_hits,
            "name_hits": name_count,
            "dictionary_hits": dict_hits_total,
            "scholarship_hits": schol_hits,
        },
        "sources": list(sources_map.values()),
        "review_request": review_req,
    }

    # Optional / curated sections: strictly ABSENT when empty (never empty strings!)
    if name_count > 0:
        entry["names"] = {
            "count": name_count,
            "year_from": min(name_years) if name_years else None,
            "year_to": max(name_years) if name_years else None,
            "examples": name_examples,
        }
    if senses_list:
        entry["senses"] = senses_list[:6]
    if origin_obj:
        entry["origin"] = origin_obj
    if same_root:
        entry["same_root"] = same_root
    if cognates:
        entry["cognates"] = cognates
    if gaps_list:
        entry["gaps"] = gaps_list

    return entry


# ---------------------------------------------------------------------------
# Materialized Snapshot Read-Through Cache (<15ms reads)
# ---------------------------------------------------------------------------
def _snapshot_generation(con: sqlite3.Connection, lnorm: str) -> int:
    """How often the page of this word has been invalidated."""
    try:
        row = con.execute("SELECT generation FROM word_snapshot_generations WHERE lemma_norm = ?", (lnorm,)).fetchone()
    except sqlite3.OperationalError:
        return 0
    return int(row[0]) if row else 0


def get_word_entry(con: sqlite3.Connection, lemma: str, *, force_refresh: bool = False) -> dict[str, Any]:
    clean = (lemma or "").strip()
    lnorm = norm_lemma(clean)
    epoch = corpus_epoch()

    if not force_refresh:
        try:
            row = con.execute(
                "SELECT entry_json, corpus_epoch FROM word_snapshots WHERE lemma_norm = ?",
                (lnorm,),
            ).fetchone()
            if row and row["corpus_epoch"] == epoch:
                cached = json.loads(row["entry_json"])
                if isinstance(cached, dict):
                    return cached
        except (sqlite3.OperationalError, ValueError):
            pass

    # Built from the key, not from what was typed: whoever comes first, `Çorap` and `çorap` are one page.
    generation = _snapshot_generation(con, lnorm)
    entry = build_word_entry(con, lnorm)
    try:
        with pdb.write_tx(con):
            if _snapshot_generation(con, lnorm) != generation:
                return entry        # the word changed while this was being built: serve it once, do not keep it
            con.execute(
                """INSERT INTO word_snapshots (lemma_norm, lemma, entry_json, corpus_epoch, built_at)
                   VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(lemma_norm) DO UPDATE SET
                     lemma = excluded.lemma,
                     entry_json = excluded.entry_json,
                     corpus_epoch = excluded.corpus_epoch,
                     built_at = excluded.built_at""",
                (lnorm, clean, pdb.jdump(entry), epoch, pdb.now_iso()),
            )
    except sqlite3.OperationalError:
        pass
    return entry


# ---------------------------------------------------------------------------
# Reader Interactions: Report This Line & Request Review
# ---------------------------------------------------------------------------
VALID_FLAG_REASONS = frozenset({"proper_name", "homograph", "wrong_word", "ocr_noise", "misdated", "other"})


def flag_word_line(
    con: sqlite3.Connection,
    lemma: str,
    *,
    line_id: str,
    reason: str = "other",
    note: str = "",
    reporter_ip: str = "",
    operator_id: str | None = None,
) -> dict[str, Any]:
    clean = (lemma or "").strip()
    lnorm = norm_lemma(clean)
    rid = (line_id or "").strip()
    rsn = (reason or "other").strip().lower()
    if not clean or not rid:
        raise ValueError("lemma and line_id are required")
    if rsn not in VALID_FLAG_REASONS:
        raise ValueError(f"reason must be one of: {', '.join(sorted(VALID_FLAG_REASONS))}")

    fid = f"flg_{secrets.token_hex(6)}"
    rhash = hashlib.sha256((reporter_ip or "anon").encode("utf-8")).hexdigest()[:16]
    ts = pdb.now_iso()
    con.execute(
        """INSERT INTO word_line_flags (flag_id, lemma_norm, record_id, reason, note, reporter_hash, operator_id, status, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, 'open', ?)""",
        (fid, lnorm, rid, rsn, _clean_plain(note)[:300], rhash, operator_id, ts),
    )
    # Auto-enqueue or bump a word_curate task so agents check flagged words promptly
    _ensure_word_curate_task(con, clean, priority_bump=15, extra_note=f"Reader flagged {rid} ({rsn})")
    con.commit()
    return {"flag_id": fid, "lemma": clean, "line_id": rid, "reason": rsn, "status": "open"}


def request_word_review(con: sqlite3.Connection, lemma: str) -> dict[str, Any]:
    clean = (lemma or "").strip()
    lnorm = norm_lemma(clean)
    if not clean:
        raise ValueError("lemma is required")
    ts = pdb.now_iso()
    con.execute(
        """INSERT INTO word_review_requests (lemma_norm, lemma, request_count, last_requested_at, created_at)
           VALUES (?, ?, 1, ?, ?)
           ON CONFLICT(lemma_norm) DO UPDATE SET
             request_count = request_count + 1,
             last_requested_at = excluded.last_requested_at""",
        (lnorm, clean, ts, ts),
    )
    cnt = int(con.execute("SELECT request_count FROM word_review_requests WHERE lemma_norm = ?", (lnorm,)).fetchone()[0])
    _ensure_word_curate_task(con, clean, priority_bump=20, extra_note=f"Visitor requested review (#{cnt})")
    pdb.invalidate_word_snapshot(con, clean)
    con.commit()
    return {"lemma": clean, "requested": True, "count": cnt}


def _ensure_word_curate_task(con: sqlite3.Connection, lemma: str, *, priority_bump: int = 10, extra_note: str = "") -> None:
    lnorm = norm_lemma(lemma)
    existing = con.execute(
        "SELECT task_id, priority FROM tasks WHERE task_type = 'word_curate' AND lower(lemma) = lower(?) AND status = 'open' LIMIT 1",
        (lemma,),
    ).fetchone()
    ts = pdb.now_iso()
    if existing:
        new_p = min(100, int(existing["priority"] or 50) + priority_bump)
        con.execute("UPDATE tasks SET priority = ?, updated_at = ? WHERE task_id = ?", (new_p, ts, existing["task_id"]))
        return
    tid = f"tsk_cur_{skeleton(lnorm)[:14]}_{secrets.token_hex(3)}"
    con.execute(
        """INSERT OR IGNORE INTO tasks
           (task_id, task_type, priority, lemma, record_id, claim_id, payload_json, status, created_at, updated_at)
           VALUES (?, 'word_curate', ?, ?, NULL, NULL, ?, 'open', ?, ?)""",
        (tid, min(95, 55 + priority_bump), lemma, pdb.jdump({"lemma": lemma, "note": extra_note}), ts, ts),
    )


# ---------------------------------------------------------------------------
# Fast Headword Autocomplete (/api/v1/words/suggest)
# ---------------------------------------------------------------------------
@functools.lru_cache(maxsize=1)
def _base_headword_vocab() -> tuple[tuple[str, str], ...]:
    """Load Turkish headword vocabulary strictly from Kam's own corpus lexicons + CLDF."""
    words: dict[str, str] = {}
    # 1. Structured headwords in Kam's base corpus via indexed work_id (4ms!)
    try:
        bcon = bridge._ro_con()
        try:
            for r in bcon.execute(
                """SELECT DISTINCT headword FROM records
                   WHERE work_id IN ('yeni_tarama:dilcin1983', 'dlt_tdk_dizin:dizin', 'boeschoten_emt:dict')
                     AND headword IS NOT NULL AND length(headword) BETWEEN 2 AND 28 LIMIT 18000"""
            ):
                hw = _clean_plain(r[0]).split(",")[0].split("(")[0].strip()
                if hw and " " not in hw and 2 <= len(hw) <= 28 and hw[0].isalpha():
                    words.setdefault(norm_lemma(hw), hw)
        finally:
            bcon.close()
    except Exception:
        pass
    # 2. Turkish CLDF forms in overlay
    try:
        ocon = overlay_mod.connect(create=False)
        if ocon is not None:
            try:
                for r in ocon.execute(
                    "SELECT DISTINCT form FROM cldf_forms WHERE lower(language_name) = 'turkish' AND length(form) BETWEEN 2 AND 28 LIMIT 10000"
                ):
                    f = (r[0] or "").strip()
                    if f and " " not in f and f[0].isalpha():
                        words.setdefault(norm_lemma(f), f)
            finally:
                ocon.close()
    except Exception:
        pass
    return tuple(sorted(words.items(), key=lambda x: x[0]))


_LOOSE = str.maketrans({"ı": "i", "â": "a", "î": "i", "û": "u", "ʿ": None, "ʾ": None, "’": None, "'": None, "-": None})
_LOOSE_ENDINGS = _TR_INFLECT_SUFFIX.removesuffix("?") + "{1,2}"
_SOFTENED = {"b": "p", "c": "ç", "d": "t", "ğ": "k"}        # kitabı → kitap, ağacı → ağaç


def loose(word: str) -> str:
    """The word as typed on a keyboard without Turkish letters: çiçek → cicek."""
    return "".join(c for c in unicodedata.normalize("NFD", norm_lemma(word).translate(_LOOSE)) if not unicodedata.combining(c))


def _one_slip(a: str, b: str) -> bool:
    """True when one letter was added, left out, mistyped or swapped with its neighbour."""
    if a == b or abs(len(a) - len(b)) > 1:
        return False
    i = next((k for k, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
    x, y = a[i:], b[i:]
    return x[1:] == y[1:] or x[1:] == y or x == y[1:] or (x[:2] == y[1::-1] and x[2:] == y[2:])


def _known_words(con: sqlite3.Connection) -> dict[str, dict[str, bool]]:
    """The words with a finding on them by their loose spelling, and whether one of the findings has been upheld."""
    out: dict[str, dict[str, bool]] = {}
    for w, held in con.execute(
            """SELECT lemma, max(status = 'corroborated' OR (status = 'contested' AND contested_from = 'corroborated')) FROM claims
               WHERE status NOT IN ('quarantined_reverted', 'superseded', 'withdrawn', 'refuted') GROUP BY lemma ORDER BY lemma"""):
        same = out.setdefault(loose(w), {})
        same[norm_lemma(w)] = bool(held) or same.get(norm_lemma(w), False)
    return out


@functools.lru_cache(maxsize=1)
def _vocab_by_loose() -> dict[str, tuple[str, ...]]:
    out: dict[str, list[str]] = {}
    for norm, _ in _base_headword_vocab():
        if re.fullmatch("[a-zçğıöşüâîû]+", norm):           # not the transliterations of old forms
            out.setdefault(loose(norm), []).append(norm)
    return {k: tuple(v) for k, v in out.items()}


def near_words(con: sqlite3.Connection, query: str, limit: int = 3, *, begins: bool = False, slips: bool = True) -> dict[str, bool]:
    """Words a reader may have meant, and whether each has an upheld finding: the same word without Turkish letters, the word
    without its endings, and, if there is neither, researched words one letter away. `begins` adds words that begin with what was typed."""
    q, typed = loose(query), norm_lemma(query)
    if len(q) < 2:
        return {}
    known = _known_words(con)
    out = dict(known.get(q) or {})
    if not out and (listed := _vocab_by_loose().get(q, ())):
        pages = {r[0] for r in con.execute("SELECT lemma_norm FROM word_origin_briefs WHERE lemma_norm IN (SELECT value FROM json_each(?))", (json.dumps(listed),))}
        out = dict.fromkeys((w for w in listed if w in pages or not pages), False)
    if begins:
        for _, w, held in sorted((len(w), w, held) for k, ws in known.items() if k != q and k.startswith(q) for w, held in ws.items())[:limit]:
            out[w] = held
    if not out:
        for cut in range(len(q) - 1, 2, -1):
            hard = _SOFTENED.get(typed[cut - 1:cut])
            head = known.get(q[:cut]) or (known.get(loose(typed[:cut - 1] + hard)) if hard else None)
            if head and re.fullmatch(_LOOSE_ENDINGS, q[cut:]):
                out = dict(head)
                break
    if not out and slips and len(q) >= 4:       # a letter left out is the commonest slip, and the first letter is mostly right
        for _, _, w, held in sorted((k[0] != q[0], len(k) != len(q) + 1, w, held)
                                    for k, ws in known.items() if len(k) >= 4 and _one_slip(q, k) for w, held in ws.items()):
            out[w] = held
    out.pop(typed, None)
    return dict(list(out.items())[:limit])


def suggest_lemmas(con: sqlite3.Connection, query: str, limit: int = 12) -> list[dict[str, Any]]:
    q = norm_lemma(query)
    if not q:
        return []
    limit = max(1, min(int(limit), 30))

    # Prioritize reviewed/claimed lemmas in platform.sqlite first!
    claimed: dict[str, dict[str, Any]] = {}
    for r in con.execute(
        """SELECT lemma,
                  max(CASE WHEN status = 'corroborated' OR (status = 'contested' AND contested_from = 'corroborated') THEN 1 ELSE 0 END) AS has_rev,
                  min(CASE WHEN claim_type = 'attestation'
                            AND (status = 'corroborated' OR (status = 'contested' AND contested_from = 'corroborated')) THEN date_from END) AS earliest_year
           FROM claims WHERE lower(lemma) LIKE ? GROUP BY lower(lemma) ORDER BY lower(lemma) = ? DESC, has_rev DESC, length(lemma) ASC LIMIT ?""",
        (f"{q}%", q, limit),
    ):
        claimed[norm_lemma(r["lemma"])] = {
            "lemma": r["lemma"],
            "status": "reviewed" if r["has_rev"] else "bare",
            "earliest_year": r["earliest_year"],
        }

    out = list(claimed.values())
    for w, held in near_words(con, query, limit - len(out), begins=True, slips=False).items() if len(out) < limit else ():
        if w not in claimed:
            claimed[w] = {"lemma": w, "status": "reviewed" if held else "bare", "earliest_year": None}
            out.append(claimed[w])
    if len(out) < limit:
        for lnorm, orig in _base_headword_vocab():
            if lnorm in claimed:
                continue
            if lnorm.startswith(q):
                out.append({"lemma": orig, "status": "bare", "earliest_year": None})
                if len(out) >= limit:
                    break
    if not out:
        out = [{"lemma": w, "status": "reviewed" if held else "bare", "earliest_year": None} for w, held in near_words(con, query, 3).items()]
    out.sort(key=lambda x: norm_lemma(x["lemma"]) != q)           # the word as typed stands first
    return out[:limit]
