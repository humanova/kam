"""Example lines on word pages: numbers printed around the text are left out, and lines nobody can read are not shown."""
import pytest

from kamcorpus.phase2.search import skeleton
from kamplatform import example_line

KNOWN = set(skeleton("bir gün padişah sarayda oturur iken vezir geldi ve selam verdi dedi ki tencere bakraç çırak tabak sandık").split())


@pytest.mark.parametrize("work, stored, shown", [
    ("ktb_ekitap:muini", "Zergere şeh ol kızı kıldı nikâh\nKara göginde aña irdi sabâh (209)", "Zergere şeh ol kızı kıldı nikâh\nKara göginde aña irdi sabâh"),
    ("open_chronicles:irsad", "revâ bolmas hâcilerge (8) vakfağa turmak", "revâ bolmas hâcilerge vakfağa turmak"),
    ("open_chronicles:x", "ol ir aytti 10 hatunmda bar idi 11 yitsem bir etek 12 ketürgey-men", "ol ir aytti hatunmda bar idi yitsem bir etek ketürgey-men"),
    ("arat_kb:metin1947", "6082 bilig kimde bolsa\nukuş kimde bolsa\n6082 yinit ] A35 yengit || B12 k. yinçge", "bilig kimde bolsa\nukuş kimde bolsa"),
])
def test_page_and_line_numbers_are_left_out(work, stored, shown):
    assert example_line.clean(stored, work) == shown


@pytest.mark.parametrize("text", ["1571 yılında 3 gemi ve 40 top gönderildi", "Bu yıl 1929 senesidir", "13. yüzyılda yazıldı (1240)"])
def test_numbers_that_belong_to_the_text_stay(text):
    assert example_line.clean(text, "open_chronicles:x") == text


def test_what_is_not_shown():
    reason = lambda text, work="open_chronicles:x", period="ottoman": example_line.unusable(text, work, period, KNOWN.__contains__)
    good = "bir gün padişah sarayda oturur iken vezir geldi ve selam verdi"
    assert reason(good) is None
    assert reason("bır gıın padışalı sarnyda otıırıır ıken vczir gcldi vc sclam vcrdi") == "misread"
    assert reason("bır gıın padışalı sarnyda otıırıır ıken vczir gcldi vc sclam vcrdi", period="old_uyghur") is None      # its words are rare, not misread
    assert reason("liman 801 manar 410 limba 375 manavela 388 limbe 375") == "index"
    assert reason("tencere 22 bakraç 13 çırak 6 tabak 2 sandık 20", "kadi_sicilleri:usk001") is None                        # an estate and its prices
    assert reason("yinit ] A35 yengit || B12 k. yinçge", "arat_kb:metin1947") == "notes"
