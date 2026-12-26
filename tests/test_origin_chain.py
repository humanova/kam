"""The chain under the origin heading shows only what the reviewed finding says, or nothing."""

from kamplatform import origin_chain, share


def _forms(chain, lemma, **more):
    return [(tr, form) for tr, _, form in origin_chain.steps({"borrowing_chain": chain, **more}, lemma)]


def test_languages_and_forms_come_out_of_the_steps():
    want = [("Orta Farsça", "nāzuk"), ("Farsça", "nāzuk"), ("Türkçe", "nâzük"), ("Türkçe", "nazik")]
    assert _forms("Middle Persian nāzuk 'tender' > Persian nāzuk > Turkish nâzük > nazik 'delicate; polite'", "nazik") == want
    assert _forms(["Arabic qahwa 'coffee, once wine'", "Old Anatolian and Ottoman Turkish kahve", "Turkish kahve"], "kahve") == [
        ("Arapça", "qahwa"), ("Türkçe", "kahve")]       # the same form is not written twice before the headword


def test_a_new_meaning_is_not_a_new_step_and_a_side_road_is_left_out():
    assert _forms("Arabic sabab 'rope' > 'cause, reason' > Turkish sebep", "sebep") == [("Arapça", "sabab"), ("Türkçe", "sebep")]
    assert _forms("Arabic uṣūl > (also Persian uṣūl) > Turkish usul", "usul") == [("Arapça", "uṣūl"), ("Türkçe", "usul")]


def test_nothing_is_drawn_when_a_step_is_doubtful_or_unreadable():
    assert not _forms("Persian x (uncertain) > Turkish y", "y")
    assert not _forms("Persian tapāncha > Turkish tabanca", "tabanca", hypothesis_status="competing")
    assert not _forms("Galați, port on the Danube > Turkish kalas", "kalas")
    assert not _forms("Persian farākh > Ottoman ferâh > Arabic faraḥ > ferah", "ferah")
    assert not _forms([], "kuş")


def test_shown_summaries_carry_no_internal_numbers():
    assert share._pub("Sözcük 732'de geçer. kam:att:0345'in yerine.") == "Sözcük 732’de geçer."
    assert share._pub("The word is in a text of 732. Improves on kam:ety:0116.") == "The word is in a text of 732."
    assert all("kam:" not in t and "köken hipotezi" not in t for t in share._summary_table().values())


def test_language_names_with_english_remarks_are_shown_in_turkish():
    assert share._lang_tr("Arabic, through Persian") == "Arapça (Farsça aracılığıyla)"
    assert share._lang_tr("Greek (usual view; Doerfer thinks a Turkic origin possible)") == "Yunanca (tartışmalı)"
    assert share._lang_tr("Arabic or Persian") == "Arapça ya da Farsça"
