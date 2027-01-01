"""What agents' searches, filings and reviews do around the corpus and the scoring."""

import pytest

from kamcorpus.phase2 import search as ksearch
from kamplatform import agent_search, agent_view, mcp, origin_chain, security


def test_a_short_name_finds_the_source_and_says_so():
    assert agent_search.places("tietze") == ("tietze_tettl",)
    assert len(agent_search.places("sevortyan")) > 3 and all("sevortyan" in p for p in agent_search.places("sevortyan"))
    assert agent_search.places("open_chronicles:sevortyan_estja5") == ("reocr_ia:sevortyan_estja5k",)
    assert set(agent_search.places("tarama")) == {"yeni_tarama", "tarama_sozlugu"}
    assert not agent_search.places("kamus") and not agent_search.places("no_such_book_at_all")
    where, said = agent_search.scopes(["clauson", "reocr_ia:rasanen_vewt_1969"], None)
    assert set(where) == {("clauson_edpt", None), (None, "reocr_ia:rasanen_vewt_1969")} and len(said) == 1
    with pytest.raises(ValueError, match="there is no source"):
        agent_search.scopes("no_such_book_at_all", None)


def test_a_stem_with_a_hyphen_is_a_verb():
    assert agent_search.verbs(["yut-"]) == (["yutmak", "yut-"], True)
    assert agent_search.infinitive("öv-") == "övmek" and agent_search.infinitive("yıka-") == "yıkamak"
    assert agent_search.verbs(["kara"]) == (["kara"], False)
    assert ksearch.snippet({"body": "bir lokma yut dedi"}, ["yut-"])[1]
    assert ksearch.headword_segments("kö:z") == ["köz"] and ksearch.headword_segments("yalga:-") == ["yalga-"]


def test_every_source_gets_its_share():
    dated = {"hits": [{"record_id": f"a:{n}", "date_from": 1300 + n} for n in range(9)], "more": True}
    plain = {"hits": [{"record_id": "b:1", "date_from": None}]}
    out = agent_search.share_out([dated, plain, {"hits": []}], [("a", None), ("b", None), ("c", None)], 4)
    assert [h["record_id"] for h in out["hits"]] == ["a:0", "a:1", "a:2", "b:1"]
    text = "\n".join(agent_view.search(out))
    assert "a 9+ (3 shown) · b 1 · c 0" in text and "there are more" in text


def test_guessed_spellings_are_named_whichever_source_used_them():
    latin = {"hits": [{"record_id": "a:1", "date_from": 1300}]}
    arabic = {"hits": [{"record_id": "b:1", "date_from": 1900}], "ottoman_generated_variants": ["قاوورمه"]}
    for answers in ([latin, arabic], [arabic, latin]):
        text = "\n".join(agent_view.search(agent_search.share_out(answers, [("a", None), ("b", None)], 4)))
        assert "قاوورمه" in text and "not attested" in text


def test_words_beside_each_other_are_counted_apart():
    assert agent_search.per_word(["koku", "smell"], [{"context": "a smell"}, {"context": "smells of"}]) == {"koku": 0, "smell": 2}


def test_a_batch_passes_whole_or_costs_nothing(monkeypatch):
    monkeypatch.setattr(security.config, "rate_limiting_enabled", lambda: True)
    now = [1000.0]
    monkeypatch.setattr(security.time, "monotonic", lambda: now[0])
    who = "batch-test"
    for _ in range(15):
        assert security.check_rate_limit("search", who, 8)[0]
    ok, wait = security.check_rate_limit("search", who, 8)
    assert not ok and 3 < wait <= 4
    now[0] += 2
    assert not security.check_rate_limit("search", who, 8)[0]       # a refused try does not eat what has grown back
    now[0] += 2
    assert security.check_rate_limit("search", who, 8)[0]


def test_the_sources_are_listed():
    text = "\n".join(agent_view.browse({"count": 1, "total": 1, "sources": [{"source_id": "tietze_tettl", "name": "Tietze", "work_count": 1}]}))
    assert "tietze_tettl" in text and "Tietze" in text



def test_sevortyan_is_asked_in_the_volume_of_the_letter(monkeypatch):
    pages = {"a": "1 КАРА 'чёрный' карга", "b": "2 Қ̮АРҒА 'ворона' карга", "c": ". . . . . . . . . . . . . . . . . . КАРГА 302", "d": "нет"}
    asked = []
    monkeypatch.setattr(agent_search.bridge, "_known_work_ids", lambda: {"reocr_ia:sevortyan_estja5k"})
    monkeypatch.setattr(agent_search.bridge, "search_corpus", lambda f, work_id, **k: asked.append(work_id) or {"hits": [{"record_id": i} for i in pages]})
    monkeypatch.setattr(agent_search.bridge, "get_record", lambda i, **k: {"fields": {"body": pages[i].replace("Ғ", "Г")}})
    got = agent_search.in_sevortyan(["karga"], {})
    assert [h["record_id"] for h in got["hits"]] == ["b"] and asked == ["reocr_ia:sevortyan_estja5k"]
    assert "no volume" in agent_search.in_sevortyan(["tutmak"], {})["name"]


def test_a_line_with_another_letter_is_another_word():
    other = agent_search.another_letter
    assert other("yaşlanmak", {"context": "otlıḳ örtinüp ṭaş yaṣlanurdı"}) and other("yaşlanmak", {"context": "dîvâra yaslanmış"}) and not other("yaşlanmak", {"context": "insân yaşlandıkça"})
    assert not other("yaşlanmak", {"context": "insan yaslandikca"})          # a text that never writes ş
    assert not other("kaslanmak", {"context": "taş kaslandı"}) and not other("aç-", {"context": "kapu ačdï"})



def test_true_chains_are_drawn():
    def forms(chain, lemma, **more):
        return [f for _, _, f in origin_chain.steps({"borrowing_chain": chain, **more}, lemma)]
    assert forms("French note > Turkish not", "not") == ["note", "not"]
    assert forms("Old Turkic as- > Turkish asmak", "asmak") == ["as-", "asmak"]
    assert forms("German Schablone > Turkish şablon", "şablon") == ["Schablone", "şablon"]
    assert forms("Swedish dynamit > French dynamite > Turkish dinamit", "dinamit") == ["dynamit", "dynamite", "dinamit"]
    assert forms("Old Turkic qaɣan > Persian xāqān > Turkish hakan", "hakan") == ["qaɣan", "xāqān", "hakan"]
    assert forms("Turkish Tire > Turkish tire", "tire") == ["Tire", "tire"]
    assert not forms("Old Turkic verb 'to hang' > Turkish asmak", "asmak")
    assert not forms("Karakhanid tokı- > Turkish tokat", "tokat", origin_language="Turkic, uncertain")
    assert forms("Old Turkic arpa > Turkish arpa", "arpa", origin_language="Turkic (Old Turkic; earlier source disputed)")



def test_who_settles_a_dispute_reads_the_objection():
    task = {"task_id": "t", "claim": {"claim_id": "c", "status": "contested", "assertion": {}},
            "objections": [{"verdict": "weaken", "said": "Clauson has it in 1069.", "evidence": {}}]}
    text = "\n".join(agent_view.lease({"task": task}))
    assert "Clauson has it in 1069." in text
