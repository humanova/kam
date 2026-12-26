"""Regression tests for Backlog #1 (Dictionary A->Z page-index fallback + overlay scan crops),
#2 (CJK blank-frame cleaner + Wave 4 manifest companions), and #3 (Latin -> Ottoman Arabic search helper).
"""
from __future__ import annotations

from kamcorpus import manifest as kmf
from kamcorpus.phase2 import dict_index as di
from kamcorpus.phase2 import ottoman_arabic as ota
from kamcorpus.sources import reocr_ia
from kamplatform import corpus_bridge as bridge


def test_cjk_blank_frame_cleaner() -> None:
    assert reocr_ia.clean_ocr_page_text("24 四 四 四") == ""
    assert reocr_ia.clean_ocr_page_text("   一二三 45  ") == ""
    # Strips isolated CJK blank-tile line inside an otherwise real page
    mixed = "FERRUM — دمیر demür, تیمور temür.\n\n24 四 四 四\n\nGladius — قلج qılıç."
    cleaned = reocr_ia.clean_ocr_page_text(mixed)
    assert "四" not in cleaned
    assert "FERRUM" in cleaned and "دمیر" in cleaned and "Gladius" in cleaned
    # Never touches normal text
    normal = "Orunçlamak: Rüşvet vermek, 109 ve 126."
    assert reocr_ia.clean_ocr_page_text(normal) == normal


def test_six_script_collation_monotonicity() -> None:
    # Turkish: c < ç < d, s < ş < t
    assert di.key_to_float("cam", "turkish") < di.key_to_float("çam", "turkish") < di.key_to_float("dam", "turkish")
    assert di.key_to_float("sal", "turkish") < di.key_to_float("şal", "turkish") < di.key_to_float("tal", "turkish")
    # Ottoman Arabic 32-letter order: ب < پ < ت, ج < چ < ح, ک < گ < ل
    assert di.key_to_float("باش", "arabic") < di.key_to_float("پاشا", "arabic") < di.key_to_float("تاش", "arabic")
    assert di.key_to_float("جام", "arabic") < di.key_to_float("چام", "arabic") < di.key_to_float("حال", "arabic")
    assert di.key_to_float("کلیم", "arabic") < di.key_to_float("گمی", "arabic") < di.key_to_float("لغت", "arabic")
    # Greek: α < κ < ω (with polytonic accents folded)
    assert di.key_to_float("ἄλφα", "greek") < di.key_to_float("καστρον", "greek") < di.key_to_float("ὦμος", "greek")
    # Cyrillic: б < д < с
    assert di.key_to_float("байрам", "cyrillic") < di.key_to_float("демир", "cyrillic") < di.key_to_float("су", "cyrillic")
    # Armenian: ա < կ < ֆ
    assert di.key_to_float("արև", "armenian") < di.key_to_float("կատու", "armenian") < di.key_to_float("ֆես", "armenian")


def test_browse_page_index_fallback_and_overlay_crops() -> None:
    # Overlay Arabic dictionary (Pavet): direct Arabic lookup + overlay scan crops enabled!
    res_ar = bridge.browse_work("reocr_ia:pavet", headword_near="چاقمق", limit=5)
    assert res_ar["mode"] == "alphabetical_page_index"
    assert len(res_ar["records"]) == 5
    assert all(r["has_public_scan_crop"] for r in res_ar["records"])

    # Render an actual PNG scan crop directly from an overlay record
    rid = res_ar["records"][2]["record_id"]
    png_bytes, cur, meta = bridge.render_record_crop(rid, dpi=90, return_meta=True)
    assert cur == rid
    assert png_bytes[:8] == b"\x89PNG\r\n\x1a\n"
    assert len(png_bytes) > 4000
    assert meta["pdf_page_rendered"] >= 1

    # Cross-script Latin -> Ottoman Arabic (attested lexicon puts 'asker' under عسکر)
    res_lat = bridge.browse_work("reocr_ia:pavet", headword_near="asker", limit=5)
    assert res_lat["mode"] == "alphabetical_page_index"
    assert res_lat["page_index"]["cross_script_mapped"] is True
    assert res_lat["page_index"]["windows"][0]["lookup_key"] == "عسکر"

    # Reverse-language advisory note on Meninski Complementum (Latin A->Z)
    res_comp = bridge.browse_work("reocr_ia:meninski_comp", headword_near="ferrum", limit=5)
    assert res_comp["mode"] == "alphabetical_page_index"
    assert "LATIN" in (res_comp["page_index"].get("index_language_note") or "")
    assert all(r["has_public_scan_crop"] for r in res_comp["records"])

    # Turkish (Battal) & Cyrillic (ESTJa 3) & Armenian (Acharyan range_linear)
    res_tr = bridge.browse_work("reocr_ia:battal_ibni_muhenna_1934", headword_near="osman", limit=5)
    assert res_tr["mode"] == "alphabetical_page_index" and len(res_tr["records"]) >= 3
    res_cy = bridge.browse_work("reocr_ia:sevortyan_estja3", headword_near="демир", limit=5)
    assert res_cy["mode"] == "alphabetical_page_index" and len(res_cy["records"]) >= 3
    res_hy = bridge.browse_work("acharyan_dial:acharyan1913", headword_near="կատու", limit=5)
    assert res_hy["mode"] == "alphabetical_page_index"
    assert res_hy["page_index"]["anchor_mode"] == "range_linear"


def test_multivolume_redirects_and_multipart_redhouse() -> None:
    # Meninski Vol 2 (ا..ث) queried with شکر -> redirects to Vol 3 (ج..ش) or Vol 1 (ا..ش); queried with مکتب -> Vol 4 (م..ی)
    r1 = bridge.browse_work("reocr_ia:meninski_thes2", headword_near="شکر", limit=5)
    assert r1["mode"] == "alphabetical_page_index_out_of_volume_range"
    assert r1["page_index"]["redirect_work_id"] in ("reocr_ia:meninski_thes1", "reocr_ia:meninski_thes3")

    r1b = bridge.browse_work("reocr_ia:meninski_thes2", headword_near="مکتب", limit=5)
    assert r1b["mode"] == "alphabetical_page_index_out_of_volume_range"
    assert r1b["page_index"]["redirect_work_id"] == "reocr_ia:meninski_thes4"

    # du Cange Vol 1 (Α..Ν) queried with ωμος -> redirects to Vol 2 (Ξ..Ω)
    r2 = bridge.browse_work("ducange_graec:bub_gb_IFNLAAAAcAAJ", headword_near="ωμος", limit=5)
    assert r2["mode"] == "alphabetical_page_index_out_of_volume_range"
    assert r2["page_index"]["redirect_work_id"] == "ducange_graec:bub_gb_aOhYAAAAcAAJ"

    # Redhouse base multi-part PDF separates Part 1 (ا..ز) and Part 2 (س..ی)
    rh_d = bridge.browse_work("archiveorg:redhouse-a-turkish-and-english-lexicon-1890", headword_near="دمیر", limit=5)
    rh_q = bridge.browse_work("archiveorg:redhouse-a-turkish-and-english-lexicon-1890", headword_near="قلم", limit=5)
    assert "Part%201" in (rh_d["page_index"]["windows"][0].get("raw_path") or "")
    assert "Part%202" in (rh_q["page_index"]["windows"][0].get("raw_path") or "")


def test_ottoman_arabic_search_helper_and_twins() -> None:
    # Lexicon lookup
    assert "دمیر" in ota.attested_ottoman_forms("demir")
    assert "عسکر" in ota.attested_ottoman_forms("asker")
    assert "قلعه" in ota.attested_ottoman_forms("kale")

    # Unicode twin expansion (ك/ي <-> ک/ی)
    twins = ota.expand_arabic_script_terms(["كلیم"])
    assert "کلیم" in twins and "كليم" in twins

    # Live search: Latin query on Arabic-script source auto-expands
    s1 = bridge.search_corpus(["asker"], source="reocr_ia", limit=10)
    assert s1["total_returned"] >= 5
    assert "عسکر" in (s1.get("ottoman_arabic_variants") or [])

    # General search emits hint without bloating default query
    s2 = bridge.search_corpus(["kahve"], limit=5)
    assert s2.get("ottoman_arabic_hint", {}).get("kahve") == ["قهوه"]


def test_wave4_manifests_wire_reocr_companions() -> None:
    for wid, expected_id in [
        ("reocr_ia:zenker_v1", "zenker1866_handworterbuch"),
        ("reocr_ia:zenker_v2", "zenker1866_handworterbuch"),
        ("reocr_ia:zenker_v3", "zenker1866_handworterbuch"),
        ("reocr_ia:budagov_1869", "budagov1869_sravnitelniy"),
        ("reocr_ia:vambery_1867", "vambery1867_cagataische"),
        ("reocr_ia:vambery_1870", "vambery1870_uigurische"),
    ]:
        m = kmf.manifest_for(wid)
        assert m is not None and m.id == expected_id, f"Expected {wid} -> {expected_id}, got {m}"
