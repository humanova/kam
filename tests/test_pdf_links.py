"""Links to the PDFs of the works: shown only when a file host is set, the manifest has the work and its rights allow it."""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from kamcorpus.research import ledger
from kamplatform import app as kam_app
from kamplatform import corpus_bridge as bridge
from kamplatform import db as pdb
from kamplatform import packs, pagestore, pdfs, rights, share, sourcepage, wordpage

BASE = "https://files.example.org/pdf"
WORK, SHUT = "ktb_ekitap:garib_name", "clauson_edpt:edpt"
LINE = WORK + ":1"                      # on page index 20 of its PDF


def _entry(file: str = "garib-name.pdf", **more) -> dict:
    return {"file": file, "bytes": 2_224_625, "sha256": "0" * 64, "pages": 538, "pages_match": True, **more}


@pytest.fixture()
def offer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Writes a manifest and sets the address; returns the function that does it."""
    path = tmp_path / "pdfs.json"
    monkeypatch.setenv("KAM_PDFS_MANIFEST", str(path))
    monkeypatch.delenv("KAM_PDFS_BASE_URL", raising=False)
    monkeypatch.setattr(wordpage, "_original_url", lambda work_id: "https://x.org/a.pdf")

    def write(works: dict, base: str | None = BASE) -> Path:
        path.write_text(json.dumps({"version": 1, "built_at": "2026-12-28T00:00:00Z", "pdfs": works}), encoding="utf-8")
        monkeypatch.setenv("KAM_PDFS_BASE_URL", base or "")
        return path

    return write


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("KAM_PLATFORM_DB", str(tmp_path / "platform.sqlite"))
    monkeypatch.delenv("KAM_BASE_URL", raising=False)
    with TestClient(kam_app.create_app(), base_url="https://kam.test") as c:
        yield c


# ---------------------------------------------------------------- the module
def test_a_link_names_the_page_only_when_it_is_known(offer):
    offer({WORK: _entry(), "a:1": _entry(pages_match=False), "a:2": _entry(pages_match="unsure"), "a:3": _entry(pages=None)})
    url = f"{BASE}/garib-name.pdf"
    assert pdfs.link(WORK) == url and pdfs.link(WORK, 1) == url + "#page=1" and pdfs.link(WORK, 538) == url + "#page=538"
    assert all(pdfs.link(WORK, page) == url for page in (0, -1, 539, None))
    assert all(pdfs.link(w, 5) == url for w in ("a:1", "a:2", "a:3"))
    assert pdfs.link("no:work") is None and pdfs.link(None) is None and pdfs.link("") is None


def test_nothing_is_offered_without_the_address_or_for_a_restricted_work(offer):
    offer({WORK: _entry(), SHUT: _entry("edpt.pdf")}, base="")
    assert pdfs.link(WORK) is None and pdfs.find(WORK, LINE) is None and pdfs.count() == 0 and pdfs.stamp() == ""
    offer({WORK: _entry(), SHUT: _entry("edpt.pdf")}, base=BASE + "/")
    assert rights.is_restricted(None, SHUT) and pdfs.link(SHUT) is None and pdfs.find(SHUT) is None
    assert pdfs.link(WORK) == f"{BASE}/garib-name.pdf" and pdfs.count() == 1


def test_file_names_are_checked_and_escaped(offer):
    bad = ["../a.pdf", "/a.pdf", "a/b.pdf", "a\\b.pdf", ".pdf", ".a.pdf", "a.exe", "a.pdf.exe", "a\n.pdf", "a.pdf\n", " a.pdf", "", None, 5]
    offer({f"a:{i}": _entry(name) for i, name in enumerate(bad)} | {"b:1": _entry('Türk "dili" #2 100%?.pdf'), "b:2": "x.pdf"})
    assert [pdfs.link(f"a:{i}") for i in range(len(bad))] == [None] * len(bad) and pdfs.link("b:2") is None
    assert pdfs.link("b:1", 3) == f"{BASE}/T%C3%BCrk%20%22dili%22%20%232%20100%25%3F.pdf#page=3"
    assert pdfs.count() == 1


def test_the_manifest_is_read_again_when_it_changes_and_a_broken_one_offers_nothing(offer):
    path = offer({WORK: _entry()})
    first = pdfs.stamp()
    assert pdfs.link(WORK) and first
    offer({WORK: _entry("another-name.pdf")})
    assert pdfs.link(WORK) == f"{BASE}/another-name.pdf" and pdfs.stamp() != first
    for text in ("", "{", "[]", "null", '{"pdfs": []}', '{"pdfs": 3}', '{"version": 1}', "\udcff"):
        path.write_text(text, encoding="utf-8", errors="surrogateescape")
        assert pdfs.link(WORK) is None and pdfs.count() == 0, text
    path.unlink()
    assert pdfs.link(WORK) is None and pdfs.find(WORK, LINE) is None and pdfs.count() == 0


def test_the_page_of_a_line_is_found_without_the_pdf(offer, monkeypatch):
    offer({WORK: _entry()})
    real = Path.exists
    monkeypatch.setattr(Path, "exists", lambda p, **k: ".pdf" not in p.name and real(p, **k))
    monkeypatch.setattr(ledger, "ROOT", Path("/no/such/folder"))        # nor can its first bytes be looked at
    assert pdfs.find(WORK, LINE) == {"url": f"{BASE}/garib-name.pdf#page=21", "bytes": 2_224_625, "at_page": True}
    # a record of another work, an unknown one, and a work whose pages were not confirmed: the PDF without a page
    assert pdfs.find(WORK, "ktb_ekitap:baki_divan:1")["at_page"] is False and pdfs.find(WORK, "no:such:record")["at_page"] is False
    offer({WORK: _entry(pages_match=False)})
    assert pdfs.find(WORK, LINE)["url"] == f"{BASE}/garib-name.pdf"


def _volumes(*numbers: int, **more) -> dict:
    return {"parts": [{"mark": pdfs.part_mark(f"raw/{n}.pdf"), "kind": "volume", "n": n, **_entry(f"lugat-{n}.pdf", **more)} for n in numbers]}


def test_a_line_opens_the_volume_it_was_read_from(offer, monkeypatch):
    offer({WORK: _volumes(1, 3)})
    read_from = lambda path: monkeypatch.setattr(bridge, "_resolve_pdf_page_source", lambda row: (path, 4))
    for n in (1, 3):
        read_from(f"raw/{n}.pdf")
        assert pdfs.find(WORK, LINE)["url"] == f"{BASE}/lugat-{n}.pdf#page=5"
        assert f"lugat-{n}.pdf#page=5" in wordpage._originals(WORK, LINE)
    for path in ("raw/2.pdf", None):            # a volume that is not offered, a line whose PDF is not known
        read_from(path)
        assert pdfs.find(WORK, LINE) is None and wordpage._originals(WORK, LINE) == wordpage._original(WORK)
    assert pdfs.find(WORK) is None and pdfs.link(WORK, 5) is None and pdfs.count() == 1
    assert wordpage._originals(WORK) == wordpage._original(WORK)        # the list of works shows no single volume
    offer({WORK: _volumes(1, 3, pages_match=False)})
    read_from("raw/3.pdf")
    assert pdfs.find(WORK, LINE) == {"url": f"{BASE}/lugat-3.pdf", "bytes": 2_224_625, "at_page": False}


def test_the_volumes_of_a_work_are_listed_in_order_unless_they_are_many(offer):
    offer({WORK: _volumes(1, 3), "a:1": _entry(), "a:2": _volumes(*range(1, 11)), "a:3": _volumes(*range(1, 12)), SHUT: _volumes(1, 2)})
    assert pdfs.parts(WORK) == [{"url": f"{BASE}/lugat-{n}.pdf", "bytes": 2_224_625, "kind": "volume", "n": n} for n in (1, 3)]
    assert len(pdfs.parts("a:2")) == 10 and all(pdfs.parts(w) == [] for w in ("a:1", "a:3", SHUT, "no:work", None))
    bare = [{"mark": "m", **_entry("a.pdf")}, {"mark": "m", **_entry("../b.pdf")}, _entry("c.pdf"), 7, {"mark": "n", "kind": "x", **_entry("d.pdf")}]
    offer({WORK: {"parts": bare}, "a:1": {"parts": []}, "a:2": {"parts": 3}, "a:3": {"parts": bare[1:4]}})
    assert [(x["kind"], x["n"], x["url"][-5:]) for x in pdfs.parts(WORK)] == [("part", 1, "a.pdf"), ("part", 2, "d.pdf")] and pdfs.count() == 1


def test_real_volumes_are_told_apart():
    marks = {pdfs.part_mark(pdfs._place(f"nis_cited:kamus_yek2013:v{v}:p1", "nis_cited:kamus_yek2013")[0]) for v in range(1, 7)}
    assert len(marks) == 6


def _title(work: str, tr: str = "Ad", kind: str = "texts", by: str = "") -> dict:
    return {"work": work, "kind": kind, "title": {"tr": tr, "en": tr + " (en)"}, "by": {"tr": by, "en": by.replace("haz.", "ed.")}, "year": "1330"}


def _add(path: Path, **more) -> None:
    path.write_text(json.dumps({**json.loads(path.read_text()), **more}))


def test_the_page_of_sources_lists_what_can_be_downloaded(offer, client: TestClient):
    path = offer({WORK: _entry(), SHUT: _entry("edpt.pdf"), "a:1": _volumes(1, 3)})
    _add(path, list=[_title(WORK, "Garib-nâme", by="Âşık Paşa, haz. K. Yavuz"), _title(SHUT, "Kapalı"), _title("a:1", "Lugat", "dictionaries"), _title("no:work"), 7, {"work": WORK}])
    assert [x["work"] for x in pdfs.listed()] == [WORK, "a:1"] and pdfs.count() == 2
    page = client.get("/sources").text
    assert "Âşık Paşa, Garib-nâme" in page and "haz. K. Yavuz · 1330" in page and "ed. K. Yavuz · 1330" in page and "Kapalı" not in page
    assert page.count(f'href="{BASE}/garib-name.pdf"') == 1 and all(f'href="{BASE}/lugat-{n}.pdf"' in page and f"{n}. cilt" in page for n in (1, 3))
    assert "Tüm PDF’leri indir" not in page and "/sources<" in client.get("/sitemap.xml").text


def test_volumes_that_are_works_of_their_own_share_one_row(offer):
    vol = lambda n: {"tr": f"{n}. cilt", "en": f"vol. {n}"}
    _add(offer({"a:1": _entry("x-1.pdf"), "a:2": _entry("x-2.pdf")}), list=[{**_title("a:1", "Lehce"), "works": ["a:1", "a:2"], "names": [vol(1), vol(2)]}])
    (row,) = pdfs.listed()
    assert [(f["url"], f["name"]["en"]) for f in row["files"]] == [(f"{BASE}/x-{n}.pdf", f"vol. {n}") for n in (1, 2)] and pdfs.count() == 1


def test_data_sets_come_with_their_format_licence_and_source(offer, client: TestClient):
    one = {**_title("", "Sözlük verisi", "data"), "file": "veri-x.zip", "bytes": 12_000_000, "format": "XML", "home": "https://www.x.org/a", "licence": {"name": "CC BY 4.0", "url": "https://creativecommons.org/licenses/by/4.0/"}}
    _add(offer({WORK: _entry()}), sets=[one, {**one, "file": "../y.zip"}, 3], all_sets={"file": "veri.zip", "bytes": 5_570_000_000, "files": 25})
    page = client.get("/sources").text
    assert page.count("veri-x.zip") == 1 and "XML" in page and "CC BY 4.0" in page and "x.org ↗" in page and "y.zip" not in page
    assert f'href="{BASE}/veri.zip"' in page and "5,6 GB" in page and client.get("/api/v1/packs").json()["data_sets"] == 1


def test_the_sources_held_back_are_listed_too(client: TestClient):
    page = client.get("/sources").text              # also on a server that offers no file at all
    assert all(share._e(x["title"]["tr"]) in page for x in rights.LEFT_OUT) and "download>" not in page
    assert "Leiden, 2023" in page and "&#x27;tr&#x27;" not in page
    groups = {key: works for key, _, works in sourcepage.withheld()}
    assert len(groups["text"]) == len(rights.LEFT_OUT) and {"editions", "dictionaries", "periodicals", "databases", "pending"} <= set(groups)
    for works in groups.values():
        assert all(w["title"]["tr"] and w["title"]["en"] and "|" not in str(w) and "haz." not in w["by"]["en"] and str(w["home"] or "https:").startswith("https:") for w in works)


def test_numbers_are_sorted_by_value(offer, client: TestClient):
    works = {f"a:{n}": _entry(f"x-{n}.pdf") for n in (1, 2, 10)}
    _add(offer(works), list=[_title(f"a:{n}", f"Gülistan {n}. cilt") for n in (10, 2, 1)])
    page = client.get("/sources").text
    assert page.index("x-1.pdf") < page.index("x-2.pdf") < page.index("x-10.pdf")


def test_all_pdfs_are_offered_together_only_when_each_may_be(offer, client: TestClient):
    whole = {"file": "all-pdfs.zip", "bytes": 4_660_000_000, "files": 191}
    _add(offer({WORK: _entry()}), list=[_title(WORK)], all=whole)
    page = client.get("/sources").text
    assert f'href="{BASE}/all-pdfs.zip"' in page and "4,7 GB" in page and "4.7 GB" in page and "191 PDF" in page
    _add(offer({WORK: _entry(), SHUT: _entry("edpt.pdf")}), list=[_title(WORK)], all=whole)
    assert pdfs.bundle() is None and "all-pdfs.zip" not in client.get("/sources").text
    _add(offer({WORK: _entry()}), list=[_title(WORK)], all={**whole, "file": "../x.zip"})
    assert pdfs.bundle() is None


# ---------------------------------------------------------------- the word page
def test_a_line_opens_its_pdf_and_the_list_of_works_also_the_original(offer):
    offer({WORK: _entry()})
    here, whole = wordpage._originals(WORK, LINE), wordpage._originals(WORK)
    assert "PDF’de bu sayfa" in here and "PDF page" in here and f'href="{BASE}/garib-name.pdf#page=21"' in here
    assert here.count("<a ") == 1 and "x.org" not in here
    assert f'href="{BASE}/garib-name.pdf"' in whole and "#page" not in whole
    assert 'href="https://x.org/a.pdf"' in whole and "Özgün yayın" in whole and "Özgün PDF" not in whole and whole.count("<a ") == 2
    offer({WORK: _entry()}, base="")
    assert wordpage._originals(WORK, LINE) == wordpage._original(WORK) and "Özgün PDF" in wordpage._original(WORK)
    assert wordpage._originals(None) == ""


def test_only_a_large_pdf_tells_its_size(offer):
    offer({WORK: _entry(bytes=185_400_000)})
    assert all("<small>185 MB</small>" in x for x in (wordpage._originals(WORK, LINE), wordpage._originals(WORK)))
    offer({WORK: _entry()})
    assert "MB" not in wordpage._originals(WORK, LINE)


ENTRY = {"lines": [{"line_id": LINE, "status": "reviewed", "display_year": 1330, "composed_from": 1330, "period": "old_anatolian", "reviewer_count": 2,
                    "segments": [{"t": "ol "}, {"t": "kale", "m": True}], "work": {"work_id": WORK, "short_title": "Garib-nâme"}, "locator": {}}],
         "sources": [{"work_id": WORK, "short_title": "Garib-nâme"}]}


def test_the_link_stands_under_a_line_and_in_the_list_of_works(offer):
    draw = lambda: wordpage.render({"lemma": "kale", "kind": "", "claim_id": None, "title": "kale", "say_tr": "", "say_en": "", "quote": "", "source": ""},
                                   ENTRY, "https://kam.test")
    offer({WORK: _entry()})
    page = draw()
    assert page.count(f'href="{BASE}/garib-name.pdf#page=21"') == 1 and page.count(f'href="{BASE}/garib-name.pdf"') == 1
    offer({WORK: _entry()}, base="")
    without = draw()
    offer({})
    assert draw() == without and "files.example.org" not in without


def test_a_stored_page_is_made_again_when_the_manifest_or_the_address_changes(client: TestClient, offer, monkeypatch):
    assert client.post("/api/v1/agents/register", json={"handle": "origin_writer", "model_name": "claude-sonnet-4.5"}).status_code == 200
    con = pdb.connect()
    con.execute("""INSERT INTO word_origin_briefs (brief_id, lemma_norm, lemma, origin_tr, origin_en, author_agent_id, status, created_at, updated_at)
                   SELECT 'b-1', 'zzkale', 'zzkale', 'Arapçadan alınmıştır.', 'From Arabic.', agent_id, 'reviewed', created_at, created_at FROM agents WHERE handle = 'origin_writer'""")
    con.commit()
    con.close()
    made, render = [], wordpage.render
    monkeypatch.setattr(wordpage, "render", lambda h, *a, **k: (made.append(h["lemma"]), render(h, *a, **k))[1])

    def visits() -> int:
        made.clear()
        for _ in range(3):
            assert client.get("/w/zzkale").status_code == 200
        return len(made)

    path = offer({WORK: _entry()}, base="")
    visits()
    assert visits() == 0 and pagestore.path().exists()
    offer({WORK: _entry(pages=9)}, base="")
    assert visits() == 0                    # nothing is offered, so the manifest does not matter
    offer({WORK: _entry(pages=9)})
    assert visits() == 1
    offer({WORK: _entry("new-name.pdf")})
    assert visits() == 1
    os.utime(path, (1, 1))
    assert visits() == 0                    # the same manifest copied again
    offer({WORK: _entry("new-name.pdf")}, base=BASE + "2")
    assert visits() == 1


# ---------------------------------------------------------------- the API, the menu and /how
def test_the_menu_is_told_about_the_pdf(client: TestClient, offer):
    ask = lambda **q: client.get("/api/v1/corpus/downloads", params=q).json()
    offer({WORK: _entry(), SHUT: _entry("edpt.pdf")}, base="")
    before = ask(record_id=LINE), ask(work_id=WORK), ask(work_id=SHUT)
    assert not any("pdf" in x for x in before)
    offer({WORK: _entry(), SHUT: _entry("edpt.pdf")})
    line, work, shut = ask(record_id=LINE), ask(work_id=WORK), ask(work_id=SHUT)
    assert line.pop("pdf") == {"url": f"{BASE}/garib-name.pdf#page=21", "bytes": 2_224_625, "at_page": True}
    assert work.pop("pdf")["url"] == f"{BASE}/garib-name.pdf"
    assert (line, work, shut) == before
    offer({WORK: _volumes(1, 3)})
    line, work = ask(record_id=LINE), ask(work_id=WORK)
    assert [x["n"] for x in work.pop("pdf_parts")] == [1, 3] and "pdf" not in work
    assert (line, work) == before[:2]           # the line was read from neither volume


def test_the_packs_answer_counts_the_pdfs_only_when_they_are_offered(client: TestClient, offer):
    offer({WORK: _entry(), SHUT: _entry("edpt.pdf"), "a:1": _entry("../x.pdf")}, base="")
    before = client.get("/api/v1/packs").json()
    assert "pdf_works" not in before
    offer({WORK: _entry(), SHUT: _entry("edpt.pdf"), "a:1": _entry("../x.pdf")})
    after = client.get("/api/v1/packs").json()
    assert after.pop("pdf_works") == 1 and after == before and packs.load_manifest()["pdf_works"] == 1


def test_how_gets_the_new_count_when_the_manifest_changes(client: TestClient, offer, monkeypatch):
    def held() -> dict:
        for _ in range(300):
            if got := re.search(r"<script>window\.KAM_READY=(.*?)</script>", client.get("/how").text, re.S):
                return json.loads(got.group(1))["/packs"]
            time.sleep(0.1)
        raise AssertionError("/how was never filled")

    offer({WORK: _entry()}, base="")
    assert "pdf_works" not in held()
    clock = time.monotonic
    monkeypatch.setattr("kamplatform.webcache.time.monotonic", lambda: clock() + 60)      # past the rest between two builds
    offer({WORK: _entry()})
    end = clock() + 30
    while held().get("pdf_works") != 1 and clock() < end:
        time.sleep(0.1)
    assert held()["pdf_works"] == 1


def test_the_pages_say_it_in_both_languages():
    static = Path(kam_app.__file__).parent / "static"
    how, menu = ((static / f).read_text(encoding="utf-8") for f in ("how.html", "kam-data.js"))
    text = re.search(r'orig_1p: \{ en: "(.*?)", tr: "(.*?)" \}', how)
    assert text and all("PDF" in x and "—" not in x for x in text.groups()) and "X.packs.pdf_works ?" in how
    assert re.search(r'\borig_1: \{ en: "The databases contain the text of the works, but not the scanned pages or PDFs\.', how)
    assert "PDF’yi aç" in menu and "Open the PDF" in menu
    assert all(re.search(rf'pdf_{kind}: \{{ en: "PDF, [^"]*\{{n\}}[^"]*", tr: "PDF, \{{n\}}\.', menu) for kind in ("volume", "issue", "part", "file"))
    assert all(f"pdf_{kind}: {{" in page for kind in pdfs.KINDS for page in (menu,)) and set(sourcepage._FILES) == set(pdfs.KINDS)
