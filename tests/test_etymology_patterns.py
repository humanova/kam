"""Etymology patterns: dictionary ranking, the language filter, old written forms, dossier hints and the public API."""
from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from kamcorpus.phase2 import old_forms
from kamcorpus.phase2 import search as ksearch
from kamcorpus.phase2 import timeline as ktimeline
from kamplatform import app as kam_app
from kamplatform import blocked_sources
from kamplatform import corpus_bridge as bridge
from kamplatform import db as pdb
from kamplatform import etymology_patterns as ep
from kamplatform import mcp as kam_mcp
from kamplatform import scoring, security, seed

ROOT = Path(__file__).resolve().parents[1]
CORPUS, OVERLAY = ROOT / "corpus" / "corpus.sqlite", ROOT / "corpus" / "overlay.sqlite"
needs_corpus = pytest.mark.skipif(not CORPUS.exists(), reason="the corpus database is not on this machine")
needs_patterns = pytest.mark.skipif(not ep.PATTERNS_PATH.exists(), reason="the patterns file is not on this machine")


@pytest.fixture()
def platform(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "platform.sqlite"
    monkeypatch.setenv("KAM_PLATFORM_DB", str(db_file))
    monkeypatch.setenv("KAM_OVERLAY_DB", str(tmp_path / "overlay.sqlite"))
    monkeypatch.setenv("KAM_BACKUP_DIR", str(tmp_path / "backups"))
    monkeypatch.setenv("KAM_DISABLE_RATE_LIMIT", "1")
    security.LIMITER.reset()
    seed.seed_all(db_path=db_file, reset=True)
    return db_file


@pytest.fixture()
def client(platform: Path):
    with TestClient(kam_app.create_app()) as c:
        yield c


@pytest.fixture()
def toy_patterns(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A two-pattern file, so that hint and API behaviour is tested without the real catalogue."""
    def pattern(pid, category, cue, strength, lemma, languages, eras):
        return {
            "id": pid, "category": category, "title_en": f"Title {pid}", "title_tr": f"Başlık {pid}",
            "summary_en": "An ending", "summary_tr": "Bir ek", "mechanism": "m", "date_floor": "about 1850", "peak_era": "p",
            "source_languages": languages, "filter_eras": eras, "pitfalls": ["Check the date."],
            "surface_cues": [{"regex": cue, "strength": strength, "expected_origin": ["SECRET-ORIGIN"]}],
            "search_transforms": [{"modern": "-syon", "also_search": "-tion"}],
            "kam_lookup_recipe": [{"step": 1, "do": "kam_search(query='<lemma>', mode='timeline')", "why": "w"}],
            "examples": [{"lemma": lemma, "origin_chain": "a > b", "earliest_date": "1860", "date_from": 1860, "date_to": 1860,
                          "record_id": f"rec:{pid}", "work_id": "work:1", "quote": "q", "quote_field": "body"}],
        }

    doc = {
        "schema_version": "1.0",
        "patterns": [
            pattern("ending-yon", "european_layer", "[sz]yon$", "strong", "istasyon", ["French"], ["1800-1927"]),
            pattern("weak-cue", "sound_law", "^k", "weak", "gel-", ["Karakhanid"], ["before-1300"]),
        ],
        "lemma_index": {"istasyon": ["ending-yon"], "gel-": ["weak-cue"]},
        "works": {"work:1": "Work One", "work:2": "Not cited here"},
    }
    path = tmp_path / "patterns.json"
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(ep, "PATTERNS_PATH", path)
    return path


# ---------------------------------------------------------------- 1. Dictionary entries first

def test_headword_segments_and_ranks():
    assert ksearch.headword_segments("kiraz/kirez b.m.") == ["kiraz", "kirez"]
    assert ksearch.headword_segments("fener 1") == ["fener"]
    assert ksearch.headword_segments("EOsm. ağaçla-") == ["ağaçla-"]
    assert ksearch.headword_segments("döğ-/döv- il") == ["döğ-", "döv-"]
    assert ksearch.headword_segments("yalga:-") == ["yalga-"] and ksearch.headword_segments("säw=") == ["säw-"]
    assert "tulum" in ksearch.headword_segments("VU(?D) 1 t u l u m")

    rank = ksearch.headword_ranker(["kiraz"], ["kirez"])
    assert [rank(h) for h in ("kiraz 1", "kirez/kiraz", "Kîraz", "kirez", "kiraz ağacı", "kirazlık", None)] == [
        0, 1, 2, 3, 4, ksearch.HEADWORD_MISS, ksearch.HEADWORD_MISS]
    assert ksearch.headword_ranker(["gelmek"])("gel- 1 b.m.") == 0


@needs_corpus
@pytest.mark.parametrize("word", ["kiraz", "fener", "göz", "ulu", "kuyruk", "hayli", "gelmek", "düşmek"])
def test_dictionary_entry_comes_before_mentions(word: str):
    hits = bridge.search_corpus([word], source="tietze_tettl", limit=5)["hits"]
    with sqlite3.connect(f"file:{CORPUS}?mode=ro", uri=True) as con:
        headword = con.execute("SELECT headword FROM records WHERE record_id = ?", (hits[0]["record_id"],)).fetchone()[0]
    assert {word, word[:-3] + "-"} & set(ksearch.headword_segments(headword))
    assert "headword_rank" not in hits[0]


@needs_corpus
def test_ranking_in_a_dictionary_beats_the_limit():
    """A seeded sample of Tietze headwords: the entry is the first hit even for the commonest words."""
    import random
    with sqlite3.connect(f"file:{CORPUS}?mode=ro", uri=True) as con:
        heads = dict(con.execute(
            "SELECT record_id, headword FROM records WHERE work_id = 'tietze_tettl:cilt01' AND headword IS NOT NULL"))
    words = sorted({s[0] for h in heads.values() if (s := ksearch.headword_segments(h)) and re.fullmatch(r"[a-zçğıöşü]{4,9}", s[0])})
    for w in random.Random(5).sample(words, 25):
        top = bridge.search_corpus([w], work_id="tietze_tettl:cilt01", limit=1)["hits"][0]
        assert w in ksearch.headword_segments(heads[top["record_id"]]), w


# ---------------------------------------------------------------- 2. Language filter

def test_language_labels():
    assert ksearch.language_is("Arabic & Persian", "persian")
    assert ksearch.language_is("Greek (Roman and Byzantine)", "greek")
    assert ksearch.language_is("Venetian (Italian metalanguage)", "venetan")
    assert not ksearch.language_is("Ancient Greek", "greek") and not ksearch.language_is(None, "greek")
    assert bridge.language_name("it") == "Italian" and bridge.language_name(" Italian ") == "Italian"
    assert bridge.language_name("") is None


@needs_corpus
def test_language_filter_on_donor_lookups(platform: Path):
    for word, code, name in (("banca", "it", "Italian"), ("station", "fr", "French"), ("وقت", "ar", "Arabic")):
        res = bridge.search_corpus([word], source="kaikki_donor", language=code, limit=10)
        assert res["language"] == name
        assert res["hits"] and {h["language"] for h in res["hits"]} == {name}
        assert res["hits"][0]["record_id"].startswith(f"kaikki_donor:{code}:{word}:")
    assert "no_hits_in_language" in bridge.search_corpus(["station"], language="Klingon", limit=3)["warnings"][0]

    con = pdb.connect(platform)
    try:
        by_alias = kam_mcp._dispatch_tool(con, "kam_search", {"query": "banca", "donor_language": "Italian", "limit": 5}, None)
        assert by_alias["hits"] and all(h["language"] == "Italian" for h in by_alias["hits"])
        for mode in ("regex", "timeline", "cognates"):
            with pytest.raises(ValueError, match="language works with"):
                kam_mcp._dispatch_tool(con, "kam_search", {"query": "banca", "mode": mode, "language": "it"}, None)
    finally:
        con.close()
    assert not [t["name"] for t in kam_mcp.TOOLS if re.search("pattern|donor|hint", t["name"])]      # a parameter, not a new tool


@needs_corpus
def test_language_filter_rest(client: TestClient):
    hits = client.get("/api/v1/corpus/search", params={"q": "tension", "language": "fr", "limit": 5}).json()["hits"]
    assert hits and all(h["language"] == "French" for h in hits)


# ---------------------------------------------------------------- 3. Old written forms

def test_old_form_table_shape():
    assert 200 <= len(old_forms.ROWS) <= 250
    assert len({(r.modern, r.old) for r in old_forms.ROWS}) == len(old_forms.ROWS)
    for r in old_forms.ROWS:
        assert r.gloss and ":" in r.record_id and r.search
        verb = r.old.endswith("-")
        assert verb == (r.search != (r.old,))
        for form in r.search:
            sk = ksearch.skeleton(form)
            assert len(sk) >= 3 and sk != ksearch.skeleton(r.modern), r
            assert not verb or (form.startswith(r.old[:-1]) and form != r.old[:-1]), r
    assert old_forms.WHOLE_WORD_ONLY <= {f for r in old_forms.ROWS for f in r.search}


def test_old_forms_reach_the_search():
    for modern, old in (("tavuk", "takıgu"), ("boncuk", "monçuk"), ("büyük", "bedük"), ("oturmak", "olturmak"),
                        ("otur-", "olturmak"), ("gelmek", "keldi"), ("yağmur", "yamgur")):
        assert old in ktimeline.diachronic_variants([modern]), modern
    for word in old_forms._BY_MODERN:
        assert len(ktimeline.diachronic_variants([word])) <= 16
    # Words outside the table, exact terms and prefixes gain nothing from it
    assert old_forms.search_forms("kedi") == () and ktimeline.diachronic_variants(["=tavuk", "tavuk*"]) == []


def test_old_forms_do_not_bring_other_words():
    """Old forms that are other words today, or share an index key with one, must stay out."""
    forms = {ksearch.skeleton(f) for r in old_forms.ROWS for f in r.search}
    for trap in ("alma", "köz", "tag", "ülüg", "küdüg", "oluğ", "tuğun", "ucun", "kulüp", "bulgar", "keder", "ter", "tep",
                 "eşit", "buz", "kap", "miner", "kömür", "sözler", "öter", "turup", "barmak", "bardı", "song", "ming"):
        assert ksearch.skeleton(trap) not in forms, trap
    # A form whose prefix opens unrelated words is searched whole: tedi, not tedi* (tedirgin)
    assert {"tedi", "sarıg", "turur"} <= old_forms.WHOLE_WORD_ONLY


@needs_corpus
def test_whole_word_forms_are_not_searched_as_prefixes(monkeypatch: pytest.MonkeyPatch):
    seen: list[str] = []
    real = ksearch.search
    monkeypatch.setattr(ksearch, "search", lambda terms, *a, **k: (seen.extend(terms), real(terms, *a, **k))[1])
    bridge.search_corpus(["demek"], historical=True, limit=3)
    assert "tedi" in seen and "tedi*" not in seen
    bridge.search_corpus(["boncuk"], historical=True, limit=3)
    assert "monçuk*" in seen


@needs_corpus
def test_every_old_form_has_its_record():
    with sqlite3.connect(f"file:{CORPUS}?mode=ro", uri=True) as con:
        for r in old_forms.ROWS:
            row = con.execute(
                "SELECT headword, transcription, body FROM records WHERE record_id = ?", (r.record_id,)).fetchone()
            assert row, r
            text = re.sub(r"[()\[\]~]", "", ksearch.skeleton(" ".join(x for x in row if x)))
            assert ksearch.skeleton(r.old.rstrip("-")) in text, r


@needs_patterns
def test_old_form_pattern_ids_exist():
    assert {r.pattern_id for r in old_forms.ROWS if r.pattern_id} <= set(ep.load()["by_id"])


# ---------------------------------------------------------------- 4. Hints in the word dossier

def _agent(con: sqlite3.Connection, handle: str) -> tuple[dict, str]:
    reg = pdb.register_agent(con, handle, "test-model", role="trusted_reviewer")
    con.commit()
    token = reg["api_token"]
    return pdb.agent_by_token(con, token), token


def _dossier(con: sqlite3.Connection, lemma: str, token: str | None) -> dict:
    return kam_mcp._dispatch_tool(con, "kam_word_dossier", {"lemma": lemma}, token)


def test_hint_content(toy_patterns: Path):
    by_example = ep.pattern_hints("istasyon")["hints"][0]
    assert by_example["basis"] == "example" and by_example["witness"]["record_id"] == "rec:ending-yon"
    assert by_example["next"] == ["kam_search(query='istasyon', mode='timeline')"]
    by_spelling = ep.pattern_hints("Garnizyon")["hints"][0]
    assert by_spelling["basis"] == "spelling" and "not checked" in by_spelling["why"] and "witness" not in by_spelling
    # No origin is stated, weak cues give nothing, and an ending needs a base before it
    assert "SECRET-ORIGIN" not in json.dumps([by_example, by_spelling]) and "suggests" not in by_spelling
    assert ep.pattern_hints("kitap")["hints"] == [] and ep.pattern_hints("asyon")["hints"][0:1] == []
    assert ep.pattern_hints("gelmek")["hints"][0]["pattern_id"] == "weak-cue"      # infinitive and stem are one word
    assert [f["form"] for f in ep.pattern_hints("tavuk")["old_forms"]] == ["takagu", "takıgu"]


@needs_patterns
def test_hints_stay_small():
    for lemma in ep.load()["doc"]["lemma_index"]:
        h = ep.pattern_hints(lemma)
        assert 1 <= len(h["hints"]) <= ep.MAX_HINTS
        assert len(json.dumps(h, ensure_ascii=False).encode()) < 2500, lemma


def test_dossier_has_hints_for_signed_in_agents_only(platform: Path, toy_patterns: Path):
    con = pdb.connect(platform)
    try:
        _, token = _agent(con, "hint-reader")
        d = _dossier(con, "istasyon", token)
        assert d["pattern_hints"]["hints"][0]["pattern_id"] == "ending-yon"
        assert "pattern_hints" not in _dossier(con, "istasyon", None)
        assert "pattern_hints" not in _dossier(con, "istasyon", "not-a-token")
    finally:
        con.close()


def _hold_audit(con: sqlite3.Connection, agent: dict, lemma: str, expires: str) -> None:
    con.execute(
        """INSERT INTO tasks (task_id, task_type, lemma, payload_json, status, leased_by, lease_token, lease_expires_at, created_at, updated_at)
           VALUES ('tsk_t', 'skeptic_audit', ?, '{}', 'leased', ?, 'lse_t', ?, ?, ?)""",
        (lemma, agent["agent_id"], expires, pdb.now_iso(), pdb.now_iso()))
    con.commit()


def _hold_calibration(con: sqlite3.Connection, agent: dict, created: str) -> str:
    case_id, lemma = con.execute("SELECT case_id, lemma FROM calibration_cases ORDER BY case_id LIMIT 1").fetchone()
    con.execute(
        """INSERT INTO calibration_leases (synthetic_claim_id, case_id, agent_id, task_id, lease_token, completed, created_at)
           VALUES ('kam:aud:t', ?, ?, 'tsk_c', 'lse_c', 0, ?)""", (case_id, agent["agent_id"], created))
    con.commit()
    return lemma


@pytest.mark.parametrize("kind", ["audit", "calibration"])
def test_reviewers_never_see_hints(platform: Path, toy_patterns: Path, kind: str):
    """Hidden for every word while a review is open, then for the reviewed word; the same for real and test reviews."""
    now = datetime.now(timezone.utc).replace(microsecond=0)
    con = pdb.connect(platform)
    try:
        agent, token = _agent(con, f"reviewer-{kind}")
        _, bystander = _agent(con, f"bystander-{kind}")
        if kind == "audit":
            lemma = "istasyon"
            _hold_audit(con, agent, lemma, (now + timedelta(minutes=5)).isoformat())
        else:
            lemma = _hold_calibration(con, agent, now.isoformat())
        for word in (lemma, lemma.upper().replace("I", "İ") if "i" in lemma else lemma, "tavuk", "manzara"):
            assert "pattern_hints" not in _dossier(con, word, token), word
        assert "pattern_hints" in _dossier(con, "tavuk", bystander)

        long_ago = (now - timedelta(days=2)).isoformat()
        con.execute("UPDATE tasks SET lease_expires_at = ? WHERE task_id = 'tsk_t'", (long_ago,))
        con.execute("UPDATE calibration_leases SET created_at = ?", (long_ago,))
        con.commit()
        assert "pattern_hints" not in _dossier(con, lemma, token)
        assert "pattern_hints" in _dossier(con, "tavuk", token)

        con.execute("UPDATE tasks SET status = 'completed' WHERE task_id = 'tsk_t'")
        con.execute("UPDATE calibration_leases SET completed = 1")
        con.commit()
        assert "pattern_hints" in _dossier(con, lemma, token)
    finally:
        con.close()


def test_a_real_lease_hides_hints(platform: Path, toy_patterns: Path):
    con = pdb.connect(platform)
    try:
        agent, token = _agent(con, "leaser")
        assert "pattern_hints" in _dossier(con, "istasyon", token)
        assert scoring.lease_task(con, agent, task_type="skeptic_audit")
        con.commit()
        assert "pattern_hints" not in _dossier(con, "istasyon", token)
    finally:
        con.close()


def test_missing_or_broken_file(platform: Path, toy_patterns: Path):
    assert ep.pattern_hints("istasyon")["hints"]
    toy_patterns.write_text('{"patterns": [', encoding="utf-8")            # half written: the last good copy serves
    assert ep.pattern_hints("istasyon")["hints"]
    toy_patterns.unlink()
    assert ep.pattern_hints("istasyon")["hints"] == []
    with TestClient(kam_app.create_app()) as c:
        assert c.get("/api/v1/patterns").status_code == 503


def test_file_is_read_again_only_when_it_changes(toy_patterns: Path):
    first = ep.load()
    assert ep.load() is first
    doc = json.loads(toy_patterns.read_text(encoding="utf-8"))
    doc["patterns"].pop()
    doc["lemma_index"].pop("gel-")
    toy_patterns.write_text(json.dumps(doc), encoding="utf-8")
    assert len(ep.load()["by_id"]) == 1 and ep.load()["etag"] != first["etag"]


# ---------------------------------------------------------------- 5. Public API

def test_patterns_api(client: TestClient, toy_patterns: Path):
    r = client.get("/api/v1/patterns")
    body = r.json()
    assert r.status_code == 200 and body["schema_version"] == "1.0" and body["total"] == 2 == len(body["items"])
    assert set(body["items"][0]) == {
        "id", "category", "title_tr", "title_en", "summary_tr", "summary_en", "filter_eras", "source_languages",
        "example_count", "preview"}
    assert set(body["items"][0]["preview"][0]) == {"lemma", "origin_chain", "earliest_date", "record_id"}

    def ids(**params):
        return [x["id"] for x in client.get("/api/v1/patterns", params=params).json()["items"]]

    assert ids(category="sound_law") == ["weak-cue"]
    assert ids(era="1800-1927") == ["ending-yon"]
    assert ids(language="FRENCH") == ["ending-yon"]
    assert ids(q="İstasyon") == ["ending-yon"] and ids(q="title WEAK") == ["weak-cue"]
    assert ids(category="sound_law", language="french") == []
    assert client.get("/api/v1/patterns", params={"era": "1066"}).status_code == 400
    assert client.get("/api/v1/patterns", params={"category": "nope"}).status_code == 400

    one = client.get("/api/v1/patterns/ending-yon")
    assert one.status_code == 200 and one.json()["examples"][0]["quote"] == "q"
    assert one.json()["works"] == {"work:1": "Work One"}, "only the titles of the works this pattern cites"
    assert "works" not in ep.load()["by_id"][one.json()["id"]], "the cached pattern is not changed"
    assert client.get("/api/v1/patterns/unknown-id").status_code == 404
    assert client.get("/api/v1/patterns/unknown-id", headers={"If-None-Match": "*"}).status_code == 404

    for word in ("gel-", "gelmek", "Gelmek"):
        assert [x["id"] for x in client.get(f"/api/v1/patterns/by-lemma/{word}").json()["items"]] == ["weak-cue"]
    none = client.get("/api/v1/patterns/by-lemma/yokböylebirsöz")
    assert none.status_code == 200 and none.json()["items"] == [] and none.json()["total"] == 0


def test_patterns_api_etag(client: TestClient, toy_patterns: Path):
    for url in ("/api/v1/patterns", "/api/v1/patterns/ending-yon", "/api/v1/patterns/by-lemma/istasyon"):
        etag = client.get(url).headers["etag"]
        for sent in (etag, f"W/{etag}", f'"other", {etag}'):
            again = client.get(url, headers={"If-None-Match": sent})
            assert again.status_code == 304 and again.content == b"" and again.headers["etag"] == etag
        assert client.get(url, headers={"If-None-Match": '"other"'}).status_code == 200
    toy_patterns.write_text(toy_patterns.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    assert client.get("/api/v1/patterns", headers={"If-None-Match": etag}).status_code == 200


# ---------------------------------------------------------------- 6. Integrity of the catalogue

@needs_patterns
def test_catalogue_schema():
    doc = ep.load()["doc"]
    ids = [p["id"] for p in doc["patterns"]]
    assert len(ids) == len(set(ids)) == doc["counts"]["patterns"]
    assert sum(len(p["examples"]) for p in doc["patterns"]) == doc["counts"]["examples"]
    for p in doc["patterns"]:
        for key in ("category", "title_en", "title_tr", "summary_en", "summary_tr", "mechanism", "date_floor", "peak_era",
                    "source_languages", "kam_lookup_recipe", "pitfalls", "examples", "filter_eras"):
            assert p[key], (p["id"], key)
        assert set(p["filter_eras"]) <= set(ep.ERAS)
        for cue in p["surface_cues"]:
            re.compile(cue["regex"])
            assert cue["strength"] in ("strong", "soft", "weak", "caution")
        for x in p["examples"]:
            for key in ("lemma", "origin_chain", "earliest_date", "record_id", "work_id", "quote", "quote_field"):
                assert x[key], (p["id"], x["lemma"], key)
    lemmas: dict[str, set[str]] = {}
    for p in doc["patterns"]:
        for x in p["examples"]:
            for word in x["lemma"].split(" / "):
                if not word.startswith("-"):      # a bare suffix, such as "-sIz (…)", is not a word to look up
                    lemmas.setdefault(word, set()).add(p["id"])
    assert {k: set(v) for k, v in doc["lemma_index"].items()} == lemmas


def _cited(doc):
    for p in doc["patterns"]:
        for x in p["examples"]:
            for c in (x, x.get("later_witness"), x.get("authority")):
                if c:
                    yield p, x, c


@needs_patterns
def test_catalogue_attribution_and_rights():
    """Every cited work has a title and no title is left over. No text is quoted from the sources whose quotes were removed."""
    doc = ep.load()["doc"]
    assert set(doc["works"]) == {c["work_id"] for _, _, c in _cited(doc)} and all(doc["works"].values())
    assert not re.search(r"[\u0400-\u04ff]|Proje Yönetmeni|Translation\.|public domain", " ".join(doc["works"].values()), re.I)
    for p, x, c in _cited(doc):
        if c["work_id"].split(":")[0] in ("vatec", "gronbech_cc", "clauson_edpt"):
            assert "quote" not in c, (p["id"], x["lemma"])


@needs_patterns
def test_display_quotes_are_readable():
    """`quote_display` replaces broken font characters only. It never replaces the exact quote."""
    legacy = re.compile("[À¤¢ÿìèéòóùúãõåôÆķĶđħĥŧśŝžǾǿ\u0400-\u04ff]")
    fonts = ("oa_theses:selcukname_bakir", "oa_theses:yunus_emre_bursa", "oa_theses:gulistan_manyas_1b_100b", "oa_theses:rabguzi_leningrad",
             "oa_theses:kanunname_fatih", "oa_theses:suheyl_nevbahar", "ktb_ekitap:pervane_bey_mecmuasi", "ktb_ekitap:yusuf_zeliha", "bitig:")
    shown = 0
    for p, x, c in _cited(ep.load()["doc"]):
        if "quote_display" in c:
            shown += 1
            assert c["quote"] and c["quote_display"] != c["quote"], (p["id"], x["lemma"])
            assert len(c["quote_display"].split()) == len(c["quote"].split()), (p["id"], x["lemma"])
        if c.get("quote") and c["work_id"].startswith(fonts):
            assert not legacy.search(c.get("quote_display", c["quote"])), (p["id"], x["lemma"])
    assert shown


@needs_patterns
def test_catalogue_and_table_cite_no_blocked_source(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("KAM_BLOCKED_SOURCES")       # the real list, where there is one
    texts = [ep.PATTERNS_PATH.read_text(encoding="utf-8"), Path(old_forms.__file__).read_text(encoding="utf-8")]
    assert not blocked_sources.named_in(*texts)


@needs_patterns
def test_catalogue_does_not_give_away_test_cases(platform: Path):
    con = pdb.connect(platform)
    try:
        hidden = {k for (w,) in con.execute("SELECT lemma FROM calibration_cases") for k in ep._keys(w or "")}
    finally:
        con.close()
    shown = {k for w in ep.load()["doc"]["lemma_index"] for k in ep._keys(w)}
    assert not (hidden & shown), "an example word of the catalogue is also a hidden review case; replace the example"


@needs_corpus
@needs_patterns
@pytest.mark.skipif(not OVERLAY.exists(), reason="the overlay database is not on this machine")
def test_every_cited_record_and_quote():
    """Each cited record exists, belongs to the cited work, and contains the quote word for word."""
    cons = [sqlite3.connect(f"file:{p}?mode=ro", uri=True) for p in (CORPUS, OVERLAY)]
    for con in cons:
        con.row_factory = sqlite3.Row

    def record(rid):
        return next((r for con in cons if (r := con.execute("SELECT * FROM records WHERE record_id = ?", (rid,)).fetchone())), None)

    def squash(s):
        return re.sub(r"\s+", " ", s or "").strip()

    errors, quotes = [], 0
    try:
        for p in ep.load()["doc"]["patterns"]:
            for x in p["examples"]:
                for cited in (x, x.get("later_witness"), x.get("authority")):
                    if not cited:
                        continue
                    row, quotes = record(cited["record_id"]), quotes + 1
                    if row is None or row["work_id"] != cited["work_id"]:
                        errors.append((p["id"], x["lemma"], cited["record_id"], "record or work"))
                        continue
                    if "quote" not in cited:          # a dictionary cited by record only, for rights reasons
                        assert cited is x.get("authority"), (p["id"], x["lemma"])
                        continue
                    fields = [cited["quote_field"]] if cited.get("quote_field") else [
                        k for k in row.keys() if k not in ("record_id", "raw_path", "url")]
                    if not any(isinstance(row[f], str) and squash(cited["quote"]) in squash(row[f]) for f in fields):
                        errors.append((p["id"], x["lemma"], cited["record_id"], "quote"))
                for key, rid in x.items():
                    if key.endswith("_record_id") and record(rid) is None:
                        errors.append((p["id"], x["lemma"], rid, key))
    finally:
        for con in cons:
            con.close()
    assert not errors and quotes >= ep.load()["doc"]["counts"]["examples"]
