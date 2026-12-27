"""Where readers are sent for the original of a work, and the list of works kept out of the downloads."""
from pathlib import Path

from kamplatform import packs, rights, wordpage


def test_the_list_names_every_restricted_work_once():
    held = [h for x in rights.LEFT_OUT for h in x["holds"]]
    assert len(held) == len(set(held))
    # kahane_tietze is closed in the policy but has no work in the corpus
    assert set(held) == (set(rights.restricted_sources()) | set(rights.restricted_works())) - {"kahane_tietze"}


def test_the_list_comes_with_the_packs(tmp_path):
    listed = packs.load_manifest(packs_dir=tmp_path)["left_out"]
    assert len(listed) == len(rights.LEFT_OUT) and all(x["tr"] and x["en"] for x in listed)
    assert listed[0]["tr"] == "G. Clauson, An Etymological Dictionary of Pre-Thirteenth-Century Turkish (Oxford, 1972)"


def test_every_work_on_the_list_has_a_heading_on_the_page():
    text = (Path(rights.__file__).parent / "static" / "how.html").read_text(encoding="utf-8")
    assert all(f"out_{x['group']}:" in text and x["title"]["tr"] and x["where"]["tr"] for x in rights.left_out())


def test_an_open_work_links_to_its_original_and_a_closed_one_only_to_its_rights_holder():
    pdf = "https://ekitap.ktb.gov.tr/x.pdf"
    assert rights.original_link("ktb_ekitap:garib_name", pdf) == pdf
    assert rights.original_link("ktb_ekitap:garib_name", "see the shelf") is None
    assert rights.original_link("bailey_khotan:dictionary-of-khotan-saka", "https://archive.org/details/x") is None
    assert rights.original_link("reocr_ia:sevortyan_estja1", "https://altaica.ru/LIBRARY/edtl.html") is None
    page = "https://vatec2.fkidg1.uni-frankfurt.de/vatecasp/Irk.htm"
    assert rights.original_link("vatec:Irk Bitig", page) == page
    assert rights.original_link("doerfer_tmen:tmen2", None) == "https://doi.org/10.25673/38110"


def test_the_word_page_says_whether_the_link_is_a_pdf(monkeypatch):
    urls = {"a:1": "https://x.org/a.PDF?dl=1", "a:2": "https://x.org/a", "a:3": None}
    monkeypatch.setattr(wordpage, "_original_url", urls.get)
    assert "Özgün PDF" in wordpage._original("a:1") and "Özgün yayın" in wordpage._original("a:2")
    assert wordpage._original("a:3") == "" and wordpage._original(None) == ""
