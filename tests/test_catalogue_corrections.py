"""A wrong catalogue entry of the base corpus is corrected where it is shown; the base file stays as it is."""
from __future__ import annotations

import pytest

from kamcorpus import manifest as kmf
from kamplatform import corpus_bridge as bridge
from kamplatform import word_entry

BURHAN, VOL2, COPY2 = "nis_cited:burhan_1283", "archiveorg:bub_gb_lw1FAAAAYAAJ", "archiveorg:bub_gb_mq7fsjz-BhcC"
# the years in these two IDs are swapped: the volumes themselves say "Tome premier, 1835" and "Tome second, 1837"
KIEFFER_1, KIEFFER_2 = "open_chronicles:kieffer_bianchi_1837_t2", "open_chronicles:kieffer_bianchi_1835"


@pytest.mark.parametrize("wid,find,start,dates", [
    (BURHAN, "burhan", "Lugât-ı Burhân-ı Kâtı'", (1884, 1885)),
    (VOL2, "zenker", "Zenker, Dictionnaire turc-arabe-persan, vol. 2", (1876, 1876)),
    (COPY2, "zenker", "Zenker, Türkisch-arabisch-persisches Handwörterbuch, vol. 1", (1866, 1866)),
])
def test_corrected_title_and_date_everywhere(wid, find, start, dates):
    browsed = bridge.browse_work(wid, limit=1)
    rec = bridge.get_record(browsed["records"][0]["record_id"], context_n=0)
    listed = next(w for w in bridge.list_works(query=find)["works"] if w["work_id"] == wid)
    for title, row in ((browsed["title"], browsed), (rec["work_title"], rec), (listed["title"], listed)):
        assert title.startswith(start) and (row["date_from"], row["date_to"]) == dates
    assert rec["edition"].startswith(start)
    assert (rec["evidence_date"]["from"], rec["evidence_date"]["to"]) == dates


def test_works_without_a_correction_are_untouched():
    row = {"work_id": "archiveorg:bub_gb_6wxFAAAAYAAJ", "title": "x", "date_from": 1}
    assert kmf.corrected(row) is row and kmf.corrected(None) is None
    assert kmf.pdf_page_offset(row["work_id"]) == 0


def test_ahteri_page_number_leads_to_the_right_pdf_page():
    row = {"record_id": "nis_cited:ahteri_1847:p716", "work_id": "nis_cited:ahteri_1847", "locator": "ahteriyikebir00ahte p. 716"}
    pdf, index = bridge._resolve_pdf_page_source(row)
    assert pdf.endswith("ahteri_1847.pdf") and index == 714        # the 715th page


def test_newspaper_issues_carry_their_own_year():
    t = "open_press:tbmm_takvim_i_vekayi_1831"
    for rid, year in ((f"{t}:20.10.1246:p001:x", 1832), (f"{t}:20.10.1246:p005:x", 1831), (f"{t}:01.11.1246:p001:x", 1831),
                      (f"{t}:03.01.1246:p001:x", 1832), ("open_press:tbmm_basiret_1869:0072_1285_subat:p006:x", 1870)):
        assert kmf.layers_for(rid).safe()[:2] == (year, year), rid


@pytest.mark.parametrize("key,name,year", [("reocr_ia:zenker_v1", "Zenker", 1866), ("reocr_ia:zenker_v2", "Zenker", 1876),
                                          ("reocr_ia:zenker_v3", "Zenker", 1866), (COPY2, "Zenker", 1866), (VOL2, "Zenker", 1876),
                                          ("reocr_ia:burhan_1283", "Burhân-ı Katı'", 1885),
                                          (KIEFFER_1, "Kieffer & Bianchi", 1835), (KIEFFER_2, "Kieffer & Bianchi", 1837)])
def test_word_page_dictionary_table(key, name, year):
    info = next(i for pat, i in word_entry._DICT_CATALOG if pat in key)
    assert (info["short_name"], info["year"]) == (name, year)


@pytest.mark.parametrize("wid,tome,year", [(KIEFFER_1, "Tome I ", 1835), (KIEFFER_2, "Tome II ", 1837)])
def test_the_two_volumes_of_kieffer_and_bianchi(wid, tome, year):
    page = bridge.browse_work(wid, limit=1)
    rec = bridge.get_record(page["records"][0]["record_id"], context_n=0)
    assert tome in page["title"] and (page["date_from"], page["date_to"]) == (year, year)
    assert (rec["evidence_date"]["from"], rec["evidence_date"]["to"]) == (year, year)
