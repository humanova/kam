"""Spelling variants of a Turkish word as the corpus's notations write it: search terms for the skeleton index.

The skeleton (kamcorpus.phase2.search.skeleton) already folds many notation differences (ä/e, ï/ı/i, ö/o, ü/u, γ/ğ/g,
q/k, č/ç/c, š/ş/s, χ/x/h). The variants an agent still misses (scored runs C1/C2, 2026-11-28) come from
correspondences it does not fold:
  - Old Turkic / Karakhanid / Uyghur vs Oghuz:  initial k- ~ g-, t- ~ d-, j- ~ y-; medial and final t ~ d, k ~ g;
    medial δ/d ~ y (boδun ~ boyun); final vowel + γ in Old Turkic (qapïγ ~ kapı); final -ü ~ -i (çünkü ~ çünki);
  - Codex Cumanicus and other Latin-script spellings (Italian/German/Hungarian scribes, Argenti, Meninski):
    k ~ c/ch/q, g ~ gh, ç ~ c/ch/cz, ş ~ s/sc/sch/x, y ~ i/j, -i/-in/-n endings;
  - French transcription (Hindoglu 1831/1838): ş ~ ch, ç ~ tch, c ~ dj, ö ~ eu, u ~ ou, ü ~ u;
  - inflection: a stem wildcard (şevket* finds şevketde, erken* finds erkenin).
Each variant is tagged with the notation it is meant for and the rules applied, so an agent can say why it searched
it. These rule tables are also the first draft of the notation profiles for the pronunciation layer (the inverse
mapping: attested spelling -> broad form).

  uv run python -m kamcorpus.research.variants gerdek çünkü yormak [--max 30] [--json]
"""
from __future__ import annotations

import argparse
import json
import re
import sys

from kamcorpus.phase2.search import skeleton

V = "aeiou"
# (name, notation, regex on the skeleton, replacement)
RULES = [
    ("k->g initial", "old_turkic", r"^g", "k"),
    ("t->d initial", "old_turkic", r"^d", "t"),
    ("j->y initial", "old_turkic", r"^y", "j"),
    ("y initial lost", "old_turkic", r"^y(?=[aeiou])", ""),
    ("medial d/t", "old_turkic", r"(?<=[aeiourlnm])d(?=[aeiou])", "t"),
    ("medial t/d", "old_turkic", r"(?<=[aeiourlnm])t(?=[aeiou])", "d"),
    ("medial y < d (δ)", "old_turkic", r"(?<=[aeiou])y(?=[aeiou])", "d"),
    ("medial v < b", "old_turkic", r"(?<=[aeiou])v(?=[aeiou])", "b"),
    ("k/g medial", "old_turkic", r"(?<=[aeiourln])k(?=[aeiou])", "g"),
    ("g/k medial", "old_turkic", r"(?<=[aeiourln])g(?=[aeiou])", "k"),
    ("final d/t", "old_turkic", r"d$", "t"),
    ("final g/k", "old_turkic", r"k$", "g"),
    ("final k/g", "old_turkic", r"g$", "k"),
    ("final vowel + g", "old_turkic", r"([aeiou])$", r"\1g"),
    ("final u ~ i", "anatolian", r"u$", "i"),
    ("final i ~ u", "anatolian", r"i$", "u"),
    ("k -> ch", "latin_script", r"k(?=[ei])", "ch"),
    ("k -> c", "latin_script", r"k(?=[aou])", "c"),
    ("k -> ch (any)", "latin_script", r"k(?!h)", "ch"),
    ("g -> gh", "latin_script", r"g(?=[ei])", "gh"),
    ("c(ç) -> ch", "latin_script", r"(?<![st])c(?![hz])", "ch"),
    ("c(ç) -> cz", "latin_script", r"(?<![st])c(?![hz])", "cz"),
    ("s(ş) -> sc", "latin_script", r"s(?=[ei])", "sc"),
    ("s(ş) -> x", "latin_script", r"s(?!c)", "x"),
    ("y -> i", "latin_script", r"y", "i"),
    ("y -> j", "latin_script", r"y", "j"),
    ("final -i/-in", "latin_script", r"([aeiou])$", r"\1n"),
    ("s(ş) -> ch", "french", r"s(?![ch])", "ch"),
    ("c(ç) -> tch", "french", r"(?<![td])c(?!h)", "tch"),
    ("c -> dj", "french", r"(?<![td])c(?!h)", "dj"),
    ("u -> ou", "french", r"(?<!o)u", "ou"),
]
VERB = re.compile(r"(mak|mek)$")


def variants(word: str, max_n: int = 30):
    """[(term, notation, [rules])] for one word: the skeleton, a stem wildcard, then one- and two-rule variants."""
    w = word.strip().lower()
    stem = VERB.sub("", w)
    is_verb = stem != w
    base = skeleton(stem)
    out = {base: ("modern", []), base + "*": ("inflection", ["stem wildcard"])}
    frontier = [(base, None, [])]
    for depth in (1, 2):
        nxt = []
        for s, note, rules in frontier:
            for name, notation, rx, rep in RULES:
                if note and notation != note and {note, notation} not in ({"old_turkic", "latin_script"},
                                                                         {"old_turkic", "anatolian"}):
                    continue                 # combine only notations that co-occur in one spelling tradition
                t = re.sub(rx, rep, s, count=1)
                if t == s or len(t) < 2 or t in out:
                    continue
                n2 = note or notation
                out[t] = (n2, rules + [name])
                out[t + "*"] = (n2, rules + [name, "stem wildcard"]) if len(t) >= 3 else (n2, rules + [name])
                nxt.append((t, n2, rules + [name]))
        frontier = nxt
    # truncated wildcards reach three-rule spellings (cunchu -> cunch* finds cunchin; kertek -> kerte* finds kerteg)
    for t, (n, r) in list(out.items()):
        if not t.endswith("*") and len(t) >= 5 and n in ("old_turkic", "latin_script", "anatolian"):
            tr = t[:-1] + "*"
            if tr not in out:
                out[tr] = (n, r + ["truncated wildcard"])
    items = [(t, n, r) for t, (n, r) in out.items()]
    # order: modern, inflection, then by notation and number of rules; wildcards of very short stems are noisy
    order = {"modern": 0, "inflection": 1, "old_turkic": 2, "anatolian": 3, "latin_script": 4, "french": 5}
    items.sort(key=lambda x: (order.get(x[1], 9), len(x[2]), x[0]))
    items = [x for x in items if not (x[0].endswith("*") and len(x[0]) <= 3)]
    return {"word": word, "stem": stem, "verb": is_verb, "skeleton": base, "variants": items[:max_n],
            "note": "Search terms for timeline/dossier (skeleton matching). Short wildcards collide: read every hit."}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("words", nargs="+")
    ap.add_argument("--max", type=int, default=30)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    res = [variants(w, a.max) for w in a.words]
    if a.json:
        print(json.dumps(res, ensure_ascii=False, indent=1))
        return
    for r in res:
        print(f"# {r['word']} (skeleton {r['skeleton']}{', verb stem' if r['verb'] else ''})")
        by = {}
        for t, n, rules in r["variants"]:
            by.setdefault(n, []).append(t)
        for n, ts in by.items():
            print(f"  {n}: {' '.join(ts)}")
        print("  terms: " + " ".join(f"'{t}'" for t, _, _ in r["variants"]))


if __name__ == "__main__":
    sys.exit(main())
