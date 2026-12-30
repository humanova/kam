"""A note with a word's origin is printed on its page only if it tells a reader something about the word."""
import pytest

from kamplatform import open_questions, wordpage


@pytest.mark.parametrize("tr, shown", [
    ("Çavuş sözcüğünün nasıl kurulduğu bilinmiyor.", True),
    ("Sözün doğrudan Arapçadan mı, Farsça yoluyla mı geldiği biçiminden anlaşılmaz.", True),
    ("Bin yıllık kam ağacı sözü başka bir köktendir.", True),
    ("Arapça kadr eşyazımlıları ayıklanmıştır.", False),
    ("Kam'da birincil bir satır bulunamadı.", False),
    ("OCR ile bölünen biçimler yanlış sonuç verir.", False),
])
def test_notes_about_the_work_stay_off_the_page(tr, shown):
    assert open_questions.for_readers({"tr": tr, "en": ""}) is shown


def test_an_agent_can_mark_its_note():
    assert not open_questions.for_readers({"tr": "Çavuş sözcüğünün nasıl kurulduğu bilinmiyor.", "kind": "working_note"})


def test_the_page_prints_only_the_notes_for_readers():
    entry = {"lines": [], "names": {"count": 1}, "gaps": [{"tr": "Kökü bilinmiyor.", "en": "Its root is not known.", "kind": "", "for_readers": True},
                                   {"tr": "Eşyazımlılar ayıklandı.", "en": "Homographs left out.", "kind": "", "for_readers": False}]}
    html = wordpage._history({"lemma": "deneme"}, entry, {"claims": {}, "lines": {}}, set())
    assert "Kökü bilinmiyor." in html and "ayıklandı" not in html
