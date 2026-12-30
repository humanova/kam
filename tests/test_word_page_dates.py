"""What a word page calls the date of a line, and that it offers no plain-text file."""
import pytest

from kamplatform import wordpage


def _line(work_id, basis=None, composed=(None, None), copy=(None, None)):
    return {"work": {"work_id": work_id}, "date_basis": basis, "composed_from": composed[0], "composed_to": composed[1],
            "copy_from": copy[0], "copy_to": copy[1]}


@pytest.mark.parametrize("line, tr, en", [
    (_line("arat_kb:metin1947", "editor_stated", (1069, 1070), (1200, 1439)), "telif: 1069–1070 · eldeki nüshalar: 1200–1439", "written 1069–1070 · surviving copies: 1200–1439"),
    (_line("oa_theses:mukaddime", "colophon", copy=(1257, 1257)), "eldeki nüsha: 1257", "surviving copy: 1257"),
    (_line("modern_press:iu_cumhuriyet", "publication_date", (1929, 1929)), "yayımı: 1929", "published 1929"),
    (_line("otc:novel", "editor_stated", (1875, 1875), (1875, 1875)), "yayımı: 1875", "published 1875"),
    (_line("bitig:oid15", "colophon", (732, 732), (732, 732)), "tarihi: 732", "dated 732"),
    (_line("bitig:oid22", None, copy=(716, 728)), "tarihi: 716–728", "dated 716–728"),
    (_line("kadi_sicilleri:uskudar_1", "court_register_dated", copy=(1513, 1521)), "tarihi: 1513–1521", "dated 1513–1521"),
    (_line("open_chronicles:irsad", "colophon", (1387, 1387)), "tarihi: 1387", "dated 1387"),
    (_line("ktb_ekitap:divan"), "", ""),
])
def test_the_date_is_named_after_what_it_dates(line, tr, en):
    assert wordpage._dates(line) == (tr, en)
