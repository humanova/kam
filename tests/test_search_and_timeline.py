"""Search and timeline: nothing earlier may be lost on the way to the reader.

1. search_corpus chronological + tier-aware base+overlay merge (overlay never wipes out base hits like kilim 1257).
2. Overlay dictionary/glossary/donor tier classification (toparli_kipcak_2007, openiti_donors, rasanen_vewt -> lexicon).
3. corpus_timeline live Community Overlay integration + manifest non-text zone filtering.
4. morph_variants Turkish/Ottoman morphophonological expansion (kiremit -> kiremid*, devir -> devr/devri, etc.).
5. Manifest zone filtering (arat_kb intro, durretul_mudiyye front_matter/glossary, asikpasazade translation, dlt_uyghur, vambery).
6. verifier.py: homographs are kept apart, and earlier lines in the corpus are pointed out.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from kamcorpus import manifest as kmf
from kamcorpus.phase2 import timeline as ktimeline
from kamplatform import corpus_bridge as bridge
from kamplatform import db as pdb
from kamplatform import overlay
from kamplatform import verifier


@pytest.fixture()
def isolated_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_path = tmp_path / "platform.sqlite"
    monkeypatch.setenv("KAM_PLATFORM_DB", str(db_path))
    pdb.init_db(db_path)
    con = pdb.connect(db_path)
    yield con
    con.close()


def test_search_corpus_kilim_surfaces_1257_mukaddime_and_never_drops_base_for_overlay():
    res = bridge.search_corpus(["kilim"], limit=10)
    rids = [h["record_id"] for h in res["hits"]]
    # Must surface colophon-dated 1257 Mukaddimetü'l-Edeb Yozgat MS
    assert any(r.startswith("oa_theses:mukaddime_yozgat:") for r in rids), f"1257 mukaddime missing from top 10: {rids}"
    # Must NOT be hijacked by modern Kipchak glossary (toparli_kipcak_2007) as primary
    assert not any("toparli_kipcak_2007" in r for r in rids), f"secondary glossary hijacked top 10: {rids}"
    # Must NOT return Besim Atalay's 1939 modern Turkish translation as primary
    assert not any(r.startswith("dlt_atalay:tercume:") for r in rids), f"modern translation in primary top 10: {rids}"


def test_overlay_reference_dictionaries_and_donors_classified_as_lexicon():
    for sid, wid, exp_tier, exp_bucket in [
        ("reocr_ia", "reocr_ia:toparli_kipcak_2007", "lexicon", "dictionaries"),
        ("reocr_ia", "reocr_ia:turan_bahsayis_oguz", "lexicon", "dictionaries"),
        ("reocr_ia", "reocr_ia:rasanen_vewt_1969", "lexicon", "dictionaries"),
        ("reocr_ia", "reocr_ia:sevortyan_estja1", "lexicon", "dictionaries"),
        ("open_chronicles", "open_chronicles:redhouse_1861_en_tr", "lexicon", "dictionaries"),
        ("open_chronicles", "open_chronicles:dybo_2013_turkic_basic_etym", "lexicon", "dictionaries"),
        ("openiti_donors", "openiti_donors:firdawsi_shahnama", "lexicon", "donor-language sources"),
        ("starling_db", "starling_db:turcet", "lexicon", "dictionaries"),
        ("kadi_sicilleri", "kadi_sicilleri:usk001", "primary", "Ottoman"),
        ("open_press", "open_press:tbmm_takvim_i_vekayi_1831", "primary", "Ottoman"),
    ]:
        t, b = overlay.classify_overlay_record(sid, wid)
        assert (t, b) == (exp_tier, exp_bucket), f"Mismatch for {wid}: got {(t, b)}"

    # Live overlay get_record must also respect manifest zones (asikpasazade translation -> scholarship)
    rec_tr = bridge.get_record("open_chronicles:asikpasazade_yavuz2003:p0161", context_n=0)
    assert rec_tr is not None
    assert rec_tr["tier"] == "scholarship"
    rec_prim = bridge.get_record("open_chronicles:asikpasazade_yavuz2003:p0502", context_n=0)
    assert rec_prim is not None
    assert rec_prim["tier"] == "primary"


def test_morph_variants_recovers_voiced_inflections_and_avoids_verb_collisions():
    # kiremit -> kiremid* recovers 1350 Süheyl ü Nevbahâr 'Kiremidi altun diregi gümiş'
    kv = ktimeline.morph_variants(["kiremit"])
    assert "kiremid" in kv and "kiremid*" in kv

    # Arabic vowel syncope: devir -> devr/devri, ehil -> ehl/ehli
    dv = ktimeline.morph_variants(["devir"])
    assert "devr" in dv and "devri" in dv

    # Must NOT generate 'kilm' for 'kilim' (collides with Old Turkic verb qïl-ma)
    kmv = ktimeline.morph_variants(["kilim"])
    assert "kilm" not in kmv and "kilmi" not in kmv

    # Exact '=' terms, '*' wildcards, and infinitives untouched
    assert ktimeline.morph_variants(["=kiremit", "kiremit*", "vermek"]) == []

    # Live corpus_timeline(['kiremit']) now finds 1350 suheyl_nevbahar:499!
    tl = bridge.corpus_timeline(["kiremit"], top=3)
    oa_hits = (tl.get("buckets") or {}).get("Old Anatolian", {}).get("earliest") or []
    assert any(h["record_id"] == "oa_theses:suheyl_nevbahar:499" for h in oa_hits)


def test_corpus_timeline_merges_overlay_and_excludes_non_text_zones():
    # 'server' must include copy-dated 1391 Seyf-i Sarâyî from overlay.sqlite in Khwarezm/Kipchak
    tl_srv = bridge.corpus_timeline(["server"], top=3)
    kk_hits = (tl_srv.get("buckets") or {}).get("Khwarezm/Kipchak", {}).get("earliest") or []
    assert any(h["work_id"] == "open_chronicles:seyfi_sarayi_gulistan" and h.get("in_overlay") for h in kk_hits)

    # 'tarhana' must include archival 1513 Üsküdar Kadı Sicili from overlay.sqlite in Ottoman
    tl_tar = bridge.corpus_timeline(["tarhana"], top=3)
    ott_hits = (tl_tar.get("buckets") or {}).get("Ottoman", {}).get("earliest") or []
    assert any(h["work_id"] == "kadi_sicilleri:usk001" and h.get("in_overlay") for h in ott_hits)

    # Arat 1947 modern Turkish intro (part1:003L 'fener', part1:004R 'mensup') must NOT appear in Karakhanid
    for word, bad_rid in [
        ("fener", "arat_kb:metin1947:page:part1:003L"),
        ("mensup", "arat_kb:metin1947:page:part1:004R"),
    ]:
        tl_w = bridge.corpus_timeline([word], top=3)
        kar_hits = (tl_w.get("buckets") or {}).get("Karakhanid", {}).get("earliest") or []
        assert not any(h["record_id"] == bad_rid for h in kar_hits), f"Intro page leaked into Karakhanid: {kar_hits}"
        lay = kmf.layers_for(bad_rid, "arat_kb:metin1947", "arat_kb")
        assert lay is not None and not lay.zone_is_text and lay.tier == "scholarship"

    # Asikpasazade modern Turkish translation (p0002 'tiyatro', p0161 'posta') must NOT leak into Old Anatolian
    tl_tiy = bridge.corpus_timeline(["tiyatro"], top=3)
    oa_tiy = (tl_tiy.get("buckets") or {}).get("Old Anatolian", {}).get("earliest") or []
    assert not any("asikpasazade_yavuz2003" in h["work_id"] for h in oa_tiy)


def test_verifier_warns_on_earlier_corpus_witnesses_and_is_homograph_safe(isolated_db):
    # 1. Submitting stale 1488 kilim must warn about strictly earlier 1257 Mukaddime witness
    v_kilim = verifier.verify_claim(
        isolated_db,
        "attestation",
        {
            "lemma": "kilim",
            "record_id": "ia_cleared:akgunduz_2:p0517",
            "quote_needle": "İki yük kilim ve iki yük kavun",
            "date_from": 1488,
            "date_to": 1488,
            "date_layer": "composed",
            "holds_on": "composition_only",
            "caveats": ["later_copy"],
        },
    )
    assert v_kilim["passed"] is True
    assert any("earlier_corpus_witnesses_exist" in w for w in v_kilim["warnings"])
    cands = v_kilim["provenance"]["auto_checks"].get("earlier_corpus_candidates") or []
    assert any(c["record_id"].startswith("oa_theses:mukaddime_yozgat:") and c["date_from"] == 1257 for c in cands)

    # 2. The verifier accepts an own witness and refuses a blocked source as baseline
    v_noh = verifier.verify_claim(
        isolated_db,
        "attestation",
        {
            "lemma": "nohut",
            "record_id": "ia_cleared:akgunduz_1:p0538",
            "quote_needle": "mercimek ve nohud ve böğrülce",
            "date_from": 1451,
            "date_to": 1481,
            "date_layer": "copied",
            "holds_on": "copy",
        },
    )
    assert v_noh["passed"] is True
    # Earlier Kam corpus witness warning still works
    assert any("earlier_corpus_witnesses_exist" in w for w in v_noh["warnings"])

    # 3. A blocked source as baseline is refused in Machine CI
    v_dis = verifier.verify_claim(
        isolated_db,
        "attestation",
        {
            "lemma": "nohut",
            "record_id": "ia_cleared:akgunduz_1:p0538",
            "quote_needle": "mercimek ve nohud ve böğrülce",
            "date_from": 1451,
            "date_to": 1481,
            "date_layer": "copied",
            "holds_on": "copy",
            "baseline": {"year": 1680, "source": "Çınarşi Sözlük"},
        },
    )
    assert v_dis["passed"] is False
    assert any("baseline_source_disallowed" in e for e in v_dis["errors"])

    # 4. Submitting a claim citing a non-text manifest zone (asikpasazade modern translation p0161) must FAIL CI!
    v_tr = verifier.verify_claim(
        isolated_db,
        "attestation",
        {
            "lemma": "posta",
            "record_id": "open_chronicles:asikpasazade_yavuz2003:p0161",
            "quote_needle": "posta",
            "date_from": 1484,
            "date_to": 1502,
            "date_layer": "composed",
            "holds_on": "composition_only",
        },
    )
    assert v_tr["passed"] is False
    assert any("non_primary_tier" in e for e in v_tr["errors"])


def test_limit_starvation_null_date_manifests_unicode_and_overlay_dehyphen():
    # 1. LIMIT starvation fixed: search_corpus('şekil', tier='primary', dated_only=True) must return base corpus hits
    res_sek = bridge.search_corpus(["şekil"], tier="primary", dated_only=True, limit=10)
    assert any(not h.get("in_overlay") for h in res_sek["hits"]), "base corpus was starved by 1072 translations"
    # Kabalcı intro leaf0007 must be zoned front_matter (scholarship), not primary
    assert not any(h["record_id"] == "dlt_kabalci:divan:v:leaf0007" for h in res_sek["hits"])

    # 2. NULL-date manifested works (arat_kb couplets 1069, durretul_mudiyye 1300) hydrated and NOT dropped by dated_only=True
    res_hm = bridge.search_corpus(["haşmet"], tier="primary", dated_only=True, limit=8)
    assert any(h["record_id"] == "arat_kb:metin1947:2303:part4017R" and h["date_from"] == 1069 for h in res_hm["hits"])

    res_bib = bridge.search_corpus(["biber"], tier="primary", dated_only=True, limit=8)
    assert any(h["record_id"] == "tdk_ekitap:durretul_mudiyye:p0039" and h["date_from"] == 1300 for h in res_bib["hits"])

    # 3. Richer morph_variants: -iyet -> -iyyet (meziyet), cluster voicing sp->sb (ispat)
    res_mez = bridge.search_corpus(["meziyet"], tier="primary", dated_only=True, limit=8)
    assert any(h["record_id"] == "oa_theses:mukaddime_yozgat:25b/1" for h in res_mez["hits"])

    res_isp = bridge.search_corpus(["ispat"], tier="primary", dated_only=True, limit=8)
    assert any(h["work_id"] == "ktb_ekitap:mantikut_tayr" for h in res_isp["hits"])

    # 4. Special Turkology Unicode folding (ħ->h, ŧ->t, Ǿ/ǿ->'') works in skeleton() and live search_norm.sqlite
    res_mar = bridge.search_corpus(["maruzat*"], work_id="oa_theses:kanunname_kanuni", limit=3)
    assert res_mar["total_returned"] >= 1
    res_tat = bridge.search_corpus(["tatlu*"], work_id="ktb_ekitap:kalkandelenli_muidi_divan", limit=3)
    assert res_tat["total_returned"] >= 1
    res_bir = bridge.search_corpus(["birahmislar"], work_id="oa_theses:suheyl_nevbahar", limit=3)
    assert any(h["record_id"] == "oa_theses:suheyl_nevbahar:1917" for h in res_bir["hits"])

    # 5. Overlay fold_turkic dehyphenation & izafet split + fuzzy_search overlay support
    assert overlay.fold_turkic("pazar-\nlık") == "pazarlik"
    assert overlay.fold_turkic("misafir\u00ad\nhane") == "misafirhane"
    assert "server" in overlay._build_norm_text(["ol server-i kayinat"]).split()
    r_fz = bridge.fuzzy_search("kilim", mode="consonants", source_id="starling_db", limit=5)
    assert r_fz["count"] >= 1 and all(h["in_overlay"] for h in r_fz["hits"])

    # 6. Overlay KTB front-matter manifest blocks Nef'i intro p0025 ('tiyatro')
    tl_tiy = bridge.corpus_timeline(["tiyatro"], top=3)
    ott_tiy = (tl_tiy.get("buckets") or {}).get("Ottoman", {}).get("earliest") or []
    assert not any("ktb_nefi_divani" in h["work_id"] for h in ott_tiy)


def test_corpus_dictionary_baseline_check_is_self_contained():
    """Dictionary baseline validation uses Kam's own historical dictionary corpus only."""
    chk_dis = verifier._check_corpus_dictionary_baseline("kilim", {"year": 1900, "source": "Çınarşi"})
    assert chk_dis["checked"] is True and chk_dis["disallowed_source"] is True

    chk_ok = verifier._check_corpus_dictionary_baseline("evren", {"year": 1680, "source": "Meninski"})
    assert chk_ok["checked"] is True and not chk_ok.get("disallowed_source")


def test_ktb_editor_prose_and_glossary_zones():
    """Modern prefaces, summaries, translations, and glossaries in KTB e-books must not be tier=primary."""
    from kamcorpus import manifest as kmf

    cases = [
        ("ktb_ekitap:garib_name:after 5641:text_line87", "ktb_ekitap:garib_name", "editor_prose", False),
        ("ktb_ekitap:garib_name:10586", "ktb_ekitap:garib_name", "transcription", True),
        ("ktb_ekitap:aski_heft_peyker:4.29:tr191380", "ktb_ekitap:aski_heft_peyker", "editor_prose", False),
        ("ktb_ekitap:aski_heft_peyker:7.1:tr191380", "ktb_ekitap:aski_heft_peyker", "transcription", True),
        ("ktb_ekitap:ahmed_i_ridvan_ridvaniyye:1.1723:tr78416", "ktb_ekitap:ahmed_i_ridvan_ridvaniyye", "transcription", True),
        ("ktb_ekitap:ahmed_i_ridvan_ridvaniyye:1.1730:tr78416", "ktb_ekitap:ahmed_i_ridvan_ridvaniyye", "editor_prose", False),
        ("ktb_ekitap:ahmed_i_ridvan_ridvaniyye:1.3714:tr78416", "ktb_ekitap:ahmed_i_ridvan_ridvaniyye", "glossary", False),
        ("ktb_ekitap:seyfulmuluk_ile_bediulcemal:3.150:tr272166", "ktb_ekitap:seyfulmuluk_ile_bediulcemal", "transcription", True),
        ("ktb_ekitap:seyfulmuluk_ile_bediulcemal:4.77:tr272166", "ktb_ekitap:seyfulmuluk_ile_bediulcemal", "translation", False),
        ("ktb_ekitap:mesihi_divan:336.2:tr272452", "ktb_ekitap:mesihi_divan", "transcription", True),
        ("ktb_ekitap:mesihi_divan:336.20:tr272452", "ktb_ekitap:mesihi_divan", "translation", False),
        ("ktb_ekitap:dede_omer_ruseni_divan:109.16:tr78365", "ktb_ekitap:dede_omer_ruseni_divan", "editor_prose", False),
        ("ktb_ekitap:dede_omer_ruseni_divan:10.1:tr78365", "ktb_ekitap:dede_omer_ruseni_divan", "transcription", True),
    ]
    for rid, wid, exp_role, exp_primary in cases:
        lay = kmf.layers_for(rid, wid, "ktb_ekitap")
        assert lay is not None and lay.role == exp_role, f"{rid}: got {lay.role if lay else None}"
        assert (lay.tier == "primary") is exp_primary


def test_diachronic_variants_and_historical_search():
    """Upgraded morph_variants + diachronic_variants must generate bounded Old/Middle Turkic reflexes and unlock earlier hits."""
    from kamcorpus.phase2 import timeline as ktimeline

    # Zero-noise morph_variants upgrades
    assert "feth" in ktimeline.morph_variants(["fetih"])
    assert "habs" in ktimeline.morph_variants(["hapis"])
    assert "reng" in ktimeline.morph_variants(["renk"])
    assert "bend" in ktimeline.morph_variants(["bent"])
    assert "abad" in ktimeline.morph_variants(["abat"])

    # Disciplined diachronic_variants reflexes (bounded <= 16 per term)
    assert "edgü" in ktimeline.diachronic_variants(["iyi"])
    assert "tüwek" in ktimeline.diachronic_variants(["tüfek"])
    assert "korıg" in ktimeline.diachronic_variants(["koru"])
    assert "kapug" in ktimeline.diachronic_variants(["kapı"])
    assert "temür" in ktimeline.diachronic_variants(["demir"])
    assert "tiz" in ktimeline.diachronic_variants(["diz"])
    assert "adak" in ktimeline.diachronic_variants(["ayak"])
    gel_vars = ktimeline.diachronic_variants(["gelmek"])
    assert "keldi" in gel_vars and "kelür" in gel_vars
    assert len(gel_vars) <= 16
    # Exact '=' and prefix '*' queries stay untouched
    assert ktimeline.diachronic_variants(["=demir", "kap*"]) == []

    # Live search_corpus(historical=True) unlocks earlier Old/Middle Turkic witnesses (e.g. 'demir' -> 'temür' in Orkhon/Old Uyghur!)
    res_hist = bridge.search_corpus(["demir"], dated_only=True, tier="primary", historical=True, limit=10)
    assert res_hist.get("historical_variants")
    assert any((h.get("date_from") or 9999) <= 1072 for h in res_hist["hits"])

    # Live corpus_timeline(historical=True) reports historical_variants
    tl_hist = bridge.corpus_timeline(["kapı"], top=3, historical=True)
    assert "kapug" in (tl_hist.get("historical_variants") or [])


def test_ottoman_phrases_cluster_voicing_sound_laws_and_precision_guards():
    """Search recall upgrades must recover hyphenated Ottoman forms, cluster voicing, and OT sound laws without noise."""
    # 1. Ottoman/Persian hyphenated prefix & izafet phrase expansion + overlay phrase parity
    assert "bi haber" in ktimeline.morph_variants(["bihaber"])
    assert "ber taraf" in ktimeline.morph_variants(["bertaraf"])
    assert "zi şan" in ktimeline.morph_variants(["zişan"])
    assert "piş rev*" in ktimeline.morph_variants(["peşrev"])
    assert "hasb i hal*" in ktimeline.morph_variants(["hasbihal"])
    assert overlay._fts_query(["bi haber"]) == '"bi haber"'
    assert overlay._fts_query(["hasb i hal*"]) == '"hasb i hal"*'

    # 2. Cluster voicing (pt->bt, hp->hb) & 5-char voiced prefix (hesap->hesab*)
    assert "ibtila*" in ktimeline.morph_variants(["iptila"])
    assert "mahbus*" in ktimeline.morph_variants(["mahpus"])
    assert "hesab*" in ktimeline.morph_variants(["hesap"])
    assert "sulbi" in ktimeline.morph_variants(["sulp"])

    # 3. Old Turkic -v- -> -g-, Old Anatolian t- -> d-, and Ottoman vowel shifts (historical=True only)
    assert "ögünç" in ktimeline.diachronic_variants(["övünç"])
    assert "dutarık" in ktimeline.diachronic_variants(["tutarık"])
    assert "hisab" in ktimeline.diachronic_variants(["hesap"])
    assert "müstakbil" in ktimeline.diachronic_variants(["müstakbel"])
    assert "işteh" in ktimeline.diachronic_variants(["iştah"])

    # 4. Precision guardrails: no false syncope/split collisions
    assert "harç" not in ktimeline.morph_variants(["hariç"])
    assert "bi ber" not in ktimeline.morph_variants(["biber"])
    assert ktimeline.morph_variants(["=bihaber", "bihaber*"]) == []

    # 5. End-to-end live corpus recovery via search_corpus & corpus_timeline (including hyphenated text!)
    r_bi = bridge.search_corpus(["bihaber"], work_id="ktb_ekitap:garib_name", limit=5)
    assert r_bi["total_returned"] >= 1
    r_bt = bridge.search_corpus(["bertaraf"], work_id="ktb_prose:latifi_tezkire", limit=5)
    assert r_bt["total_returned"] >= 1
    r_hh = bridge.search_corpus(["hasbihal"], work_id="ktb_prose:latifi_tezkire", limit=5)
    assert r_hh["total_returned"] >= 1
    r_ov = bridge.search_corpus(["övünç"], work_id="ktb_kutadgu:kutadgu_bilig_kacalin", historical=True, limit=5)
    assert r_ov["total_returned"] >= 1
    tl_bi = bridge.corpus_timeline(["bihaber"], top=3)
    oa_bi = (tl_bi.get("buckets") or {}).get("Old Anatolian", {}).get("earliest") or []
    assert any(h["work_id"] == "ktb_ekitap:mantikut_tayr" and (h.get("date_from") or 9999) <= 1317 for h in oa_bi)





def test_modern_words_beside_an_old_text_do_not_take_its_date():
    from kamplatform.pattern_search import modern_words
    imprint = {"date_from": 1330, "context": "Basım Yeri: Matbaacılık, Tel: 0312 000 00 00 Sertifika No: 12345 ISBN 978"}
    assert modern_words(imprint, ["tel"]) == "front matter"
    assert modern_words({**imprint, "date_from": 1935}, ["basım"]) is None                       # a printed page of its own time
    assert modern_words({"date_from": 1330, "context": "tamu kapusı [= cehennem kapısı] açıldı"}, ["kapısı"]) == "translation"
    assert modern_words({"date_from": 1330, "context": "tamu kapusı [= cehennem kapısı] açıldı"}, ["kapusı"]) is None
    assert modern_words({"date_from": 1387, "context": "bkz. Yılmaz, Ankara 2006, s. 477"}, ["ankara"]) == "editor's prose"
