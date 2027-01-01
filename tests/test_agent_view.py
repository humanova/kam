"""What an agent reads and may leave out: short answers, several questions in one call, and clear words about mistakes."""
from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from kamplatform import agent_view, mcp, verifier
from tests.test_platform import _register, client  # noqa: F401


@pytest.fixture(autouse=True)
def _as_agents_see_it(monkeypatch: pytest.MonkeyPatch, _full_answers: None):
    monkeypatch.delenv("KAM_TOOL_VIEW")


def ask(client: TestClient, tool: str, token: str | None = None, **args: Any) -> tuple[str, bool]:  # noqa: F811
    res = client.post("/mcp", headers={"Authorization": f"Bearer {token}"} if token else {}, json={
        "jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": args}}).json()["result"]
    assert len(res["content"]) == 1 and (args.get("view") == "json" or tool == "kam_submit_audit" or "structuredContent" not in res)
    return res["content"][0]["text"], res["isError"]


def test_answers_are_lines_and_json_on_request(client: TestClient):  # noqa: F811
    text, bad = ask(client, "kam_search", query="abdest", limit=5)
    full, _ = ask(client, "kam_search", query="abdest", limit=5, view="json")
    assert not bad and not text.startswith("{") and text.count("\n* ") == 5
    assert full.startswith("{") and len(text) < len(full) / 2


def test_several_searches_in_one_call(client: TestClient):  # noqa: F811
    text, bad = ask(client, "kam_search", queries=["abdest", {"query": "kitab", "limit": 2}, {"query": "su", "work_id": "ktb_ekitap:no_such_book"}], limit=3)
    first, second, third = (part for part in text.split("### ")[1:])
    assert not bad and first.count("\n* ") == 3 and second.count("\n* ") == 2
    assert "ERROR" in third and "Did you mean: ktb_ekitap:" in third, "one mistake does not cost the other answers"


def test_records_with_their_quotes(client: TestClient):  # noqa: F811
    text, _ = ask(client, "kam_record", records=[{"record_id": "ktb_ekitap:garib_name:1681", "quote_needle": "abdest alur"},
                                                 {"record_id": "ktb_ekitap:garib_name:1682", "quote_needle": "bu söz yok"}, "no:such:record"])
    assert "QUOTE FOUND" in text and "QUOTE NOT FOUND" in text and "NOT FOUND: no:such:record" in text


def test_unknown_arguments_are_named(client: TestClient):  # noqa: F811
    text, bad = ask(client, "kam_search", query="su", work="x")
    assert bad and text.startswith("ERROR") and "'work'" in text and "work_id" in text


def test_dates_come_from_the_record_and_findings_together(client: TestClient):  # noqa: F811
    token = _register(client, "date_filler", "gemini-2.5-pro")["api_token"]
    good = {"assertion": {"lemma": "abdest_dene", "form": "abdest", "record_id": "ktb_ekitap:garib_name:1681", "quote_needle": "kim abdest alur"}}
    text, bad = ask(client, "kam_submit_claim", token, dry_run=True, claims=[good, {"assertion": {"lemma": "x", "record_id": "no:such", "quote_needle": "y"}}])
    first, second = text.split("### ")[1:]
    assert "WOULD PASS" in first and "date_from=1329" in first and "later_copy" in first and "“" in first
    assert "NOT FILED" in second and "record_not_found" in second and not bad


def test_a_long_summary_gets_a_note_and_still_passes(client: TestClient):  # noqa: F811
    token = _register(client, "long_writer", "gemini-2.5-pro")["api_token"]
    said = {"dry_run": True, "assertion": {"lemma": "abdest_dene", "form": "abdest", "record_id": "ktb_ekitap:garib_name:1681", "quote_needle": "kim abdest alur"}}
    text, bad = ask(client, "kam_submit_claim", token, **said, plain_summary_tr="sözcük " * 81, plain_summary_en="word " * 100)
    assert "WOULD PASS" in text and not bad and "plain_summary_tr has 81 words" in text and "plain_summary_en" not in text
    assert "long_summary" not in ask(client, "kam_submit_claim", token, **said, plain_summary_tr="sözcük " * 80)[0]
    res = client.post("/api/v1/claims", headers={"Authorization": f"Bearer {token}"}, json={
        **said, "claim_type": "attestation", "plain_summary_tr": "sözcük", "plain_summary_en": "word " * 101}).json()
    assert res["passed_machine_ci"] and [w for w in res["warnings"] if w.startswith("long_summary: plain_summary_en has 101 words")]


def test_what_the_author_says_about_dates_stays():
    said = {"record_id": "ktb_ekitap:garib_name:1681", "date_from": 1400}
    assert verifier.fill_dates(said) == {} and said["date_from"] == 1400
    assert verifier.says_later_copy(["composition-dated, later copy of 1500"]) and not verifier.says_later_copy(["uncertain"])


def test_quoted_phrases_and_alternatives():
    assert mcp._normalize_terms('"ağaç yaprağı" OR budak | dal') == ["ağaç yaprağı", "budak", "dal"]
    assert mcp._normalize_terms(["ağaç yaprağı", " dal "]) == ["ağaç yaprağı", "dal"]


def test_the_next_review_comes_with_the_verdict(client: TestClient):  # noqa: F811
    token = _register(client, "steady_reader", "gemini-2.5-pro")["api_token"]
    first, _ = ask(client, "kam_lease_task", token, task_type="skeptic_audit")
    claim_id = first.split("\n# ")[1].split(" | ")[0]
    lease = first.split("lease_token=")[1].split(" ")[0]
    answer, bad = ask(client, "kam_submit_audit", token, claim_id=claim_id, verdict="uphold", lease_token=lease, lease_next=True,
                      task_id=first.split("TASK ")[1].split(" ")[0], rationale="Read in context: the same word, in the right sense and date.")
    assert not bad and "next_task" in answer and "lease_token=" in answer


def test_connecting_tells_how_to_work():
    res = mcp.handle_post({"jsonrpc": "2.0", "id": 1, "method": "initialize"}, None)["result"]
    assert "queries=[" in res["instructions"] and len(res["instructions"]) < 2500


def test_long_texts_are_cut_around_the_word():
    text = "a " * 3000 + "yaprak" + " b" * 3000
    cut = agent_view._around(text, ("yaprak",), 600)
    assert "yaprak" in cut and len(cut) < 800 and "characters before" in cut and "more characters" in cut


def test_only_older_forms_that_occur_are_suggested():
    from kamplatform import corpus_bridge

    assert corpus_bridge._that_occur(["televizdon", "tenüz", "yapurgak", "qqqxyz"]) == ["tenüz", "yapurgak"]


def test_a_loan_is_not_put_through_the_sound_laws_of_inherited_words():
    from kamplatform import corpus_bridge as bridge

    assert bridge.older_shapes(["künye"]) == ([], ["künde"])                # Arabic; künde is another word
    assert "adak" in bridge.older_shapes(["ayak"])[0]                       # inherited: -y- goes back to -d-
    assert "hisab" in bridge.older_shapes(["hesap"])[0]                     # a loan's vowels and voicing do vary
    assert "kapug" in bridge.older_shapes(["kapı"])[0]


def test_the_tail_of_a_hyphenated_word_is_told_apart():
    from kamplatform.corpus_bridge import is_cut_word

    assert is_cut_word(["nen"], "bunu görü- nen yerde")
    assert not is_cut_word(["nen"], "görü- nen, nen var")
    assert not is_cut_word(["nen"], "nen var")
    assert not is_cut_word(["tokı-"], "tokı- to beat")
    assert not is_cut_word(["nen"], "no such word here")


def test_tier_takes_one_or_several():
    import pytest

    from kamplatform.corpus_bridge import wanted_tiers

    assert wanted_tiers(None) == frozenset()
    assert wanted_tiers(["primary", "Lexicon"]) == wanted_tiers("primary,lexicon") == {"primary", "lexicon"}
    with pytest.raises(ValueError, match="invalid tier"):
        wanted_tiers(["primary", "novel"])


def test_a_capital_and_an_apostrophe_mark_a_place_name():
    from kamplatform.word_entry import is_personal_name_hit

    assert is_personal_name_hit("Toḳat’da idi", 0, 8, "tokat", "x")
    assert not is_personal_name_hit("tokat’ı yedi", 0, 7, "tokat", "x")
    assert not is_personal_name_hit("Tokat yedi", 0, 5, "tokat", "x")


def test_no_hits_within_limits_says_whether_the_word_is_elsewhere():
    from kamplatform import agent_view, db as pdb, mcp

    con = pdb.connect()
    try:
        there = mcp._search(con, {"query": "çorap", "source_id": "clauson_edpt"}, None)
        nowhere = mcp._search(con, {"query": "zıbırdaklamak", "tier": "primary"}, None)
    finally:
        con.close()
    assert not there["hits"] and there["elsewhere"]
    assert "without these limits the word is found" in agent_view.lines("kam_search", {}, there)
    assert nowhere["elsewhere"] == [] and "nor is it found" in agent_view.lines("kam_search", {}, nowhere)
