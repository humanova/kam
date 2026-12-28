"""The chain under the origin heading shows only what the reviewed finding says, or nothing."""

from kamplatform import origin_chain, share


def _forms(chain, lemma, **more):
    return [(tr, form) for tr, _, form in origin_chain.steps({"borrowing_chain": chain, **more}, lemma)]


def test_languages_and_forms_come_out_of_the_steps():
    want = [("Orta Farsça", "nāzuk"), ("Farsça", "nāzuk"), ("Türkçe", "nâzük"), ("Türkçe", "nazik")]
    assert _forms("Middle Persian nāzuk 'tender' > Persian nāzuk > Turkish nâzük > nazik 'delicate; polite'", "nazik") == want
    assert _forms(["Arabic qahwa 'coffee, once wine'", "Old Anatolian and Ottoman Turkish kahve", "Turkish kahve"], "kahve") == [
        ("Arapça", "qahwa"), ("Türkçe", "kahve")]       # the same form is not written twice before the headword


def test_a_word_that_never_changed_keeps_its_oldest_step():
    assert _forms(["Old Turkic yıl 'year'", "Turkish yıl"], "yıl") == [("Eski Türkçe", "yıl"), ("Türkçe", "yıl")]
    assert _forms("Old Turkic at > Karakhanid at > Turkish at", "at") == [("Eski Türkçe", "at"), ("Türkçe", "at")]
    assert not _forms("Ottoman Turkish okul > okul", "okul")


def test_base_and_ending_stay_and_a_bare_verb_stem_is_not_repeated():
    assert _forms(["Turkish yor- 'to tire' + -gun"], "yorgun") == [("Türkçe", "yor- + -gun"), ("Türkçe", "yorgun")]
    assert _forms(["Old Turkic tik- 'to set up'", "Turkish dik-"], "dikmek") == [("Eski Türkçe", "tik-"), ("Türkçe", "dikmek")]


def test_a_meaning_or_an_ending_is_not_taken_for_a_remark():
    assert _forms(["Old Turkic aç- 'to open'", "Turkish açmak"], "açmak") == [("Eski Türkçe", "aç-"), ("Türkçe", "açmak")]
    assert _forms(["Turkish bak- 'to look' + -an"], "bakan") == [("Türkçe", "bak- + -an"), ("Türkçe", "bakan")]
    assert not _forms("Greek x 'ship' (origin open) > Turkish y", "y")


def test_steps_written_out_beside_the_finding_belong_to_it():
    roads = origin_chain._written_out()
    assert roads and all(k.startswith("kam:ety:") and v for k, v in roads.items())
    assert all(origin_chain._language(part)[0] for v in roads.values() for step in v for part in step.split(" + ")[:1])
    one = next(k for k, v in roads.items() if v == ["Arabic šamʿ + Persian -dān", "Persian šamʿdān", "Old Anatolian and Ottoman Turkish şem'dân"])
    assert origin_chain.steps({}, "şamdan", one)[0] == ("Arapça / Farsça", "Arabic / Persian", "šamʿ + -dān")
    assert not origin_chain.steps({"hypothesis_status": "competing"}, "şamdan", one)


def test_a_coinage_is_not_put_under_the_old_language_before_it():
    assert _forms(["Old Turkic igid- 'to feed'", "eğitmek 'to educate' (1934)", "eğitim (1935)"], "eğitim") == [
        ("Eski Türkçe", "igid-"), ("Türkçe", "eğitmek"), ("Türkçe", "eğitim")]
    assert _forms("Persian sabzavāt > Ottoman sebzevât > spoken zarzavat > Turkish zerzevat", "zerzevat")[2] == ("Osmanlı Türkçesi", "zarzavat")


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


def test_only_words_that_pointed_to_a_record_go_with_it():
    assert share._plain("Eski metinlerde tavşana saldıran doğan için, sonra insan için.") == "Eski metinlerde tavşana saldıran doğan için, sonra insan için."
    assert share._plain("Rençper, Farsça bir sözdür.") == "Rençper, Farsça bir sözdür."
    assert share._plain("The state a thing is in; the road they rode in.") == "The state a thing is in; the road they rode in."
    assert share._plain("The word is old (see kam:ety:0116 and tietze_tettl:cilt01:başıbozuk:1), as in clauson_edpt:edpt:p1.") == "The word is old, as."
    assert share._plain("Bunun için kam:ety:0116 okunmalı.") == "Bunun için okunmalı."


def test_language_names_with_english_remarks_are_shown_in_turkish():
    assert share._lang_tr("Arabic, through Persian") == "Arapça (Farsça aracılığıyla)"
    assert share._lang_tr("Greek (usual view; Doerfer thinks a Turkic origin possible)") == "Yunanca (tartışmalı)"
    assert share._lang_tr("Arabic or Persian") == "Arapça ya da Farsça"
