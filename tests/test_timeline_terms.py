"""Timeline fixes from the Selçuknâme sweep's verifier (2026-12-06):
1. several '=' terms passed as one argument (an unquoted variable in zsh) were searched as one phrase: 0 hits;
2. final-consonant spellings (Fireng / firenk, mükteseb / müktesep) were missed;
3. century-wide dates (Hakîkî Dîvânı, 1401–1500) ranked by their first year, ahead of firmly dated records.
The last test reads the corpus."""
from kamcorpus.phase2 import timeline as T


def test_split_terms():
    assert T.split_terms(["=müsvedde =müsevvede"]) == (["=müsvedde", "=müsevvede"],
                                                       ["split one argument into 2 terms: '=müsvedde =müsevvede'"])
    assert T.split_terms(["rub'-ı meskûn"])[0] == ["rub'-ı meskûn"]      # a phrase stays a phrase
    assert T.split_terms(["=a", "b*"])[0] == ["=a", "b*"]


def test_final_variants():
    assert T.final_variants(["=firenk"]) == ["=fireng"]
    assert T.final_variants(["mükteseb"]) == ["müktesep"]
    assert T.final_variants(["=mükteseb", "=müktesep"]) == []           # already there
    assert T.final_variants(["at", "ağaç*", "kelle", "rub'-ı meskûn"]) == []   # short, prefix, vowel, phrase


def test_wide_dates_rank_by_latest_year():
    assert T._sort_year({"date_from": 1401, "date_to": 1500}) == 1500
    assert T._sort_year({"date_from": 1423, "date_to": 1424}) == 1423
    assert T._sort_year({"date_from": None, "date_to": 1523}) == 1523


def test_corpus():
    out = T.timeline(["=müsvedde =müsevvede"], top=3)
    assert out["hits"] > 0
    oa = T.timeline(["=firenk"], top=3)["buckets"]["Old Anatolian"]["earliest"]
    assert any("Fireng" in f for h in oa for f in h["forms"]), oa[0]["forms"]
    ott = T.timeline(["=mükteseb"], top=5)["buckets"]["Ottoman"]["earliest"]
    hak = [h for h in ott if h["work_id"] == "ktb_ekitap:hakiki_divan"]
    assert hak and any(f.startswith("wide date") for f in hak[0]["date_flags"])


if __name__ == "__main__":
    for f in (test_split_terms, test_final_variants, test_wide_dates_rank_by_latest_year, test_corpus):
        f()
        print("ok", f.__name__)
