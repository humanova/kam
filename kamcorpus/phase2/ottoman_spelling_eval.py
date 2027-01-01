"""Learn the rules of `ottoman_spelling` from the attested lexicon, and measure them in both directions.

  python -m kamcorpus.phase2.ottoman_spelling_eval words              # corpus/derived/ottoman_words.sqlite, from the overlay (read only)
  python -m kamcorpus.phase2.ottoman_spelling_eval status             # when that list was built, and whether texts were added since
  python -m kamcorpus.phase2.ottoman_spelling_eval tune               # five-fold check on the tuning words
  python -m kamcorpus.phase2.ottoman_spelling_eval learn              # write ottoman_spelling_rules.json from the tuning words
  python -m kamcorpus.phase2.ottoman_spelling_eval test --final       # the locked words; meant to be run once
  python -m kamcorpus.phase2.ottoman_spelling_eval treebank           # words of the UD Ottoman treebank that the rules never saw
  python -m kamcorpus.phase2.ottoman_spelling_eval learn-reading      # only the weights for reading Arabic script; the spelling rules stay
  python -m kamcorpus.phase2.ottoman_spelling_eval reading            # reading: a check on the tuning words, and the running text of the treebank
  python -m kamcorpus.phase2.ottoman_spelling_eval reading --final    # reading the spellings of the locked words; meant to be run once

The split is by word family (shared stem, root or spelling), so that kitapçı cannot teach kitap. One family in five is locked: neither the
rules nor the weights see it. The lexicon was itself filtered by `spelling_fits`, which flatters any program that uses it, so the
treebank is the independent check.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from datetime import date
from multiprocessing import Pool
from pathlib import Path
from typing import Any

from kamcorpus import config
from kamcorpus.phase2 import ottoman_arabic as ota
from kamcorpus.phase2 import ottoman_spelling as spell

FOLDS = 5
PROCESSES = 3
ENOUGH = 3                                                          # a context seen less often is left to the next wider one
KS = (1, 3, 5)
_ARABIC_WORD = re.compile(r"[\u0621-\u064A\u064B-\u065F\u0670\u0640\u067E\u0686\u0698\u06A9\u06AD\u0763\u06AF\u06BA\u06BE\u06C0-\u06C3\u06CC\u06D2\u06D5\u200c]+")
_HEADWORD = re.compile(r"(?m)^\W{0,4}([\u0621-\u06d5]+)\s*(?=[{\[(:،.])")
_REDHOUSE = re.compile(r"(?m)^\W{0,3}([ATP])\.\s*([\u0621-\u06d5]+)\s+[^\W\d_]")


def overlay_path() -> Path:
    return Path(os.environ.get("KAM_OVERLAY_DB") or config.corpus_db().with_name("overlay.sqlite"))


def lexicon_path() -> Path:
    return config.corpus_db().parent / "derived" / "ottoman_arabic_lexicon.json"


def _read_only(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{path}?immutable=1", uri=True)


def _of(source: str) -> str:
    """The records of a source by their ids: source_id has no index, and reading the whole table takes minutes on a busy disk."""
    return f"record_id > '{source}:' AND record_id < '{source};'"


# ---------------------------------------------------------------- the Ottoman words of the corpus

def _arabic_works(con: sqlite3.Connection) -> list[str]:
    return [w for w, script in con.execute("SELECT work_id, script FROM works") if "arab" in (script or "").lower() and not w.startswith("ud_")]


def words_status(path: Path) -> str:
    """When the word list was built and whether the overlay has grown since"""
    if not path.exists():
        return f"{path} is missing: run the step `words`"
    day, works = _read_only(path).execute("SELECT day, works FROM built").fetchone()
    now = len(_arabic_works(_read_only(overlay_path())))
    return f"{path.name}: built {day} from {works:,} Arabic-script works; the overlay has {now:,} now" + ("" if now == works else ", so build it again")


def build_words(out: Path) -> int:
    """Count the Arabic-script words of the Ottoman works; kept are those printed three times or listed by a dictionary."""
    uses, works, arabic, printed = Counter(), Counter(), Counter(), defaultdict(Counter)
    heads: dict[str, set[str]] = defaultdict(set)
    con = _read_only(overlay_path())
    wanted = _arabic_works(con)
    counted = len(wanted)
    for work in wanted:
        seen: Counter[str] = Counter()
        for (body,) in con.execute("SELECT coalesce(body, original_script) FROM records WHERE work_id = ?", (work,)):
            seen.update(_ARABIC_WORD.findall(body or ""))
            if work in ("reocr_ia:kamusu_turki_1900", "reocr_ia:toven_1924"):
                heads[work[9:14]].update(map(spell.fold, _HEADWORD.findall(body or "")))
            elif work.startswith("reocr_ia:redhouse"):
                for origin, word in _REDHOUSE.findall(body or ""):
                    heads["redhouse"].add(spell.fold(word))
                    if origin == "T":
                        heads["turkish"].add(spell.fold(word))
        here: Counter[str] = Counter()
        for raw, n in seen.items():
            form = spell.fold(raw)
            here[form] += n
            if not work.startswith("openiti") and ota.without_pointing(raw) == raw:
                printed[form][raw] += n
        if work.startswith("openiti"):
            arabic.update(here)
        else:
            uses.update(here)
            works.update(here.keys())
    con.close()
    listed = set().union(*heads.values())
    out.parent.mkdir(parents=True, exist_ok=True)
    part = out.with_suffix(".part")
    part.unlink(missing_ok=True)
    db = sqlite3.connect(part)
    db.execute("CREATE TABLE words(form TEXT PRIMARY KEY, key TEXT, uses INT, works INT, arabic INT, kamus INT, toven INT, redhouse INT, turkish INT, printed TEXT) WITHOUT ROWID")
    db.executemany("INSERT INTO words VALUES(?,?,?,?,?,?,?,?,?,?)", (
        (f, ota.consonant_key(f), n, works[f], arabic[f], f in heads["kamus"], f in heads["toven"], f in heads["redhouse"], f in heads["turkish"],
         " ".join(w for w, _ in printed[f].most_common(4)))
        for f, n in uses.items() if len(f) > 1 and (n >= 3 or f in listed)))
    db.execute("CREATE INDEX words_key ON words(key)")
    db.execute("CREATE TABLE modern(word TEXT PRIMARY KEY, key TEXT, uses INT, listed INT, coined INT) WITHOUT ROWID")
    db.executemany("INSERT INTO modern VALUES(?,?,?,?,?)", ((w, ota.consonant_key(w), *n) for w, n in modern_words().items()))
    db.execute("CREATE INDEX modern_key ON modern(key)")
    db.execute("CREATE TABLE built(day TEXT, works INT)")
    db.execute("INSERT INTO built VALUES(?,?)", (date.today().isoformat(), counted))
    db.execute(f"PRAGMA user_version = {spell.LIST_VERSION}")
    db.commit()
    (size,) = db.execute("SELECT count(*) FROM words").fetchone()
    db.close()
    part.replace(out)
    return size


# "Coined" alone also stands in entries of Ottoman coinages from Arabic (matbaa, mefkure): those do not count
_REPUBLIC = re.compile(r"[Ll]anguage [Rr]eform|Turkish Language (?:Association|Institution)|[Nn]eologism|\b[Cc]oin(?:ed|age)\b[^.]*\b(?:192[89]|19[3-9]\d|20\d\d)\b")
_COINED = re.compile(r"\b[Cc]oin(?:ed|age)\b")


def republican_coinages(words: Iterable[str]) -> set[str]:
    """Words that Wiktionary calls coinages of the Republic, and those of `words` that are derived from them (uzman, uzmanlık)"""
    texts = etymologies()
    coined = {w for w, t in texts.items() if _REPUBLIC.search(t) or (_COINED.search(t) and not re.search("Ottoman|Arabic|Persian", t))}
    return coined | {w for w in words if any(w[:i] in coined and (spell._AFTER_NOUN.fullmatch(w[i:]) or spell._AFTER_VERB.fullmatch(w[i:])) for i in range(4, len(w)))}


def modern_words() -> dict[str, tuple[int, int, int]]:
    """{word in Latin letters: (uses in the transcribed Ottoman texts, 1 if it heads a dictionary entry, 1 if coined in the Republic)}"""
    base = sqlite3.connect(f"file:{config.corpus_db()}?mode=ro", uri=True)
    heads = {spell.plain_latin(w.strip("-")) for (w,) in base.execute(
        f"SELECT headword FROM records WHERE {_of('kaikki')} AND language = 'Turkish' AND headword IS NOT NULL UNION "
        f"SELECT headword FROM records WHERE {_of('tietze_tettl')} AND headword IS NOT NULL") if not w[:1].isupper()}
    printed: Counter[str] = Counter()
    for (text,) in base.execute(f"SELECT transliteration FROM records WHERE {_of('otc')}"):
        printed.update(re.findall(r"[^\W\d_]+", text or ""))
    base.close()
    uses: Counter[str] = Counter()
    for w, n in printed.items():
        uses[spell.plain_latin(w)] += n
    coined = republican_coinages(heads)
    return {w: (uses[w], int(w in heads), int(w in coined)) for w in heads | {w for w, n in uses.items() if n >= ENOUGH} if spell._WORD_RE.fullmatch(w)}


# ---------------------------------------------------------------- families, origins and the split

_WESTERN = re.compile(r"\b(?:French|Italian|English|German|Greek|Latin|Venetian|Spanish|Russian|Armenian|Hungarian|Serbo-Croatian|Bulgarian|Slavic|Romanian|Portuguese|Catalan|Genoese|Dutch|Albanian|Polish)\b")
_ARABIC_PERSIAN = re.compile(r"\b(?:Arabic|Persian)\b(?! script)")
_NATIVE = re.compile(r"Proto-Turkic|Old Turkic|Karakhanid|Proto-Common Turkic|onomatop|Old Anatolian", re.I)
_BASE = re.compile(r"\bFrom ([a-zçğıöşüâîû]{2,})-?\b.{0,120}?\+")


def etymologies() -> dict[str, str]:
    """{modern word: what Wiktionary says of its origin}"""
    con = sqlite3.connect(f"file:{config.corpus_db()}?mode=ro", uri=True)
    turkish: dict[str, str] = defaultdict(str)
    ottoman: dict[str, str] = defaultdict(str)
    for lang, word, latin, text in con.execute(
            f"SELECT language, headword, transliteration, etymology FROM records WHERE {_of('kaikki')} AND language IN ('Turkish', 'Ottoman Turkish') AND etymology IS NOT NULL"):
        if lang == "Turkish":
            turkish[spell.plain_latin(word)] += " " + text
        else:
            for part in re.split("[,;/]", latin or ""):
                ottoman[spell.plain_latin(part)] += " " + text
    con.close()
    return {**ottoman, **turkish}


def origin_of(word: str, etymology: Mapping[str, str], depth: int = 0) -> str:
    """The origin of the word or, for a derived one, of its base; "" if nothing states it."""
    text = re.sub(r"cognate.*|[Cc]ompare.*", "", etymology.get(word, ""))
    hits = sorted((m.start(), o) for o, rx in zip(spell.ORIGINS, (_ARABIC_PERSIAN, _NATIVE, _WESTERN)) if (m := rx.search(text)))
    base = _BASE.search(text)
    if base and depth < 4 and base[1] != word and (not hits or base.start() < hits[0][0]):
        return next((o for s in ("", "mak", "mek") if (o := origin_of(base[1] + s, etymology, depth + 1))), "native" if not hits else hits[0][1])
    if hits:
        return hits[0][1]
    return next((origin_of(word[:n], etymology, 4) for n in range(len(word) - 2, 2, -1) if depth < 4 and etymology.get(word[:n])), "")


def families(lexicon: Mapping[str, Sequence[str]], etymology: Mapping[str, str]) -> dict[str, str]:
    """{word: a name for its family}. Related are words with one stem in both scripts, a stated base or root, or the same spelling."""
    parent = {w: w for w in lexicon}

    def find(w: str) -> str:
        while parent[w] != w:
            parent[w] = parent[parent[w]]
            w = parent[w]
        return w

    def join(group: Iterable[str]) -> None:
        first, *rest = group
        for w in rest:
            parent[find(w)] = find(first)

    def stem(w: str) -> str:
        return re.sub("m[ae]k$", "", w) if len(w) > 5 else w

    stems, same = defaultdict(list), defaultdict(list)
    for w in lexicon:
        stems[stem(w)].append(w)
        for f in lexicon[w]:
            same["form " + spell.fold(f)].append(w)
        for m in re.finditer(r"root ([ء-ي][ـ\s-]+[ء-ي][ـ\s-]+[ء-ي])\b", etymology.get(spell.plain_latin(w), "")):
            same["root " + re.sub("[^ء-ي]", "", m[1])].append(w)
    for group in (*stems.values(), *same.values()):
        join(group)
    hard = {"b": "p", "c": "ç", "d": "t", "ğ": "k", "g": "k"}
    for w in lexicon:
        s, form = stem(w), lexicon[w][0]
        for n in range(4, len(s)):
            for part in {s[:n], s[:n - 1] + hard.get(s[n - 1], s[n - 1])} & stems.keys():
                other = lexicon[stems[part][0]][0]
                keep = max(2, len(other) - 2)
                if other[:keep] == form[:keep]:
                    join((w, stems[part][0]))
        if base := _BASE.search(etymology.get(spell.plain_latin(w), "")):
            join([w, *(base[1] + s for s in ("", "mak", "mek") if base[1] + s in lexicon)])
    members = defaultdict(list)
    for w in lexicon:
        members[find(w)].append(w)
    return {w: min(ws) for ws in members.values() for w in ws}


def split_of(family: str) -> str:
    """"locked" for a fifth of the families, else the number of a fold."""
    h = int(hashlib.sha256(f"kam-ota-1|{family}".encode()).hexdigest(), 16) % 100
    return "locked" if h < 20 else str(h % FOLDS)


Item = tuple[str, list[str], str, str]                               # word, its attested spellings, origin, split


def load_items(lexicon: Mapping[str, Sequence[str]]) -> list[Item]:
    etymology = etymologies()
    family = families(lexicon, etymology)
    return [(spell.plain_latin(w), sorted({spell.fold(f) for f in lexicon[w]}), origin_of(spell.plain_latin(w), etymology), split_of(family[w])) for w in lexicon]


# ---------------------------------------------------------------- learning

def learn_rules(items: Sequence[Item], weights: Mapping[str, float] | None = None) -> dict[str, Any]:
    """Count what every letter became in which context. Contexts seen less than `ENOUGH` times are left out."""
    pairs = [(w, f, o) for w, forms, o, _ in items for f in forms if re.fullmatch(spell._WORD_RE, w)]
    letters: dict[str, dict[str, float]] | None = None
    aligned: list[tuple[str, tuple[str, ...], str]] = []
    for _ in range(3):
        aligned = [(w, a, o) for w, f, o in pairs if (a := spell.align(w, f, letters))]
        counts: dict[str, Counter[str]] = defaultdict(Counter)
        for w, a, _ in aligned:
            for c, o in zip(w, a):
                counts[c][o] += 1
        letters = {c: dict(n) for c, n in counts.items()}
    assert letters is not None
    place, shape = [defaultdict(Counter) for _ in range(4)], [defaultdict(Counter) for _ in range(5)]
    runs = {o: [defaultdict(Counter) for _ in range(spell.RUN)] for o in ("", *spell.ORIGINS)}
    origin_letters, origin_words, seen = {o: Counter() for o in spell.ORIGINS}, Counter(), set()
    for w, a, origin in aligned:
        for i, o in enumerate(a):
            for tables, contexts in ((place, spell.place_contexts(w, i)), (shape, spell.shape_contexts(w, i))):
                for table, context in zip(tables, contexts):
                    table[context][o] += 1
        line = ["^"] * (spell.RUN - 1) + [f"{c}={o}" for c, o in zip(w, a)] + ["$"]
        for name in {"", origin} & runs.keys():
            for i in range(spell.RUN - 1, len(line)):
                for n in range(spell.RUN):
                    runs[name][n][" ".join(line[i - n:i])][line[i]] += 1
        if origin and w not in seen:
            seen.add(w)
            origin_words[origin] += 1
            framed = f"^^{w}$$"
            for n in (1, 2, 3):
                origin_letters[origin].update(framed[i:i + n] for i in range(len(framed) - n + 1))
            origin_letters[origin][" "] += len(framed) - 2

    def packed(tables: Sequence[Mapping[str, Counter[str]]]) -> list[dict[str, dict[str, int]]]:
        return [{k: {" ": sum(v.values()), **v} for k, v in t.items() if sum(v.values()) >= ENOUGH} for t in tables]

    return {
        "letters": {c: {o: n for o, n in sorted(t.items(), key=lambda x: -x[1]) if n >= 2 or n > 0.01 * sum(t.values())} for c, t in sorted(letters.items())},
        "place": packed(place), "shape": packed(shape), "runs": packed(runs[""]), "runs_by_origin": {o: packed(runs[o]) for o in spell.ORIGINS},
        "origin_letters": {o: dict(c) for o, c in origin_letters.items()}, "origin_words": dict(origin_words), "weights": dict(weights or {}),
    }


Row = tuple[Item, list[str], list[list[float]]]


def _candidates(job: tuple[Any, ...]) -> list[Row]:
    """Candidates with their features for the items of one fold, by rules learned from the others. Every other lexicon word is known as an owner of its spellings."""
    train, held, lexicon, among, words = job
    s = spell.Speller(learn_rules(train), lexicon, spell.Words(words))
    out = []
    for item in held:
        found = s.features(item[0], among=_Without(among, item[0]))
        out.append((item, list(found), [f[0] for f in found.values()]))
    return out


class _Without(dict):
    """A lexicon that does not know one word."""

    def __init__(self, lexicon: Mapping[str, Sequence[str]], word: str) -> None:
        self.lexicon, self.word = lexicon, word

    def get(self, key: str, default: Any = None) -> Any:
        return default if key == self.word else self.lexicon.get(key, default)


def fit_weights(rows: Sequence[Row], fixed: Mapping[str, float] | None = None, rounds: int = 200, names: Sequence[str] = spell.FEATURES) -> dict[str, float]:
    """Weights that give the attested spellings the largest share (a log-linear fit). With `fixed`, only the others are fitted."""
    import numpy as np

    use = [(forms, x) for item, forms, x in rows if set(item[1]) & set(forms)]
    good = np.concatenate([[f in set(item[1]) for f in forms] for item, forms, _ in rows if set(item[1]) & set(forms)]).astype(float)
    x = np.array([f for _, fs in use for f in fs])
    size = np.array([len(forms) for forms, _ in use])
    start = np.r_[0, np.cumsum(size)[:-1]]
    scale = x.std(0) + 1e-9
    x = x / scale
    w = np.array([(fixed or {}).get(f, 0.0) for f in names]) * scale
    free = np.array([f not in (fixed or {}) for f in names], float)
    m, v = np.zeros_like(w), np.zeros_like(w)
    for t in range(1, rounds + 1):
        s = x @ w
        e = np.exp(s - np.repeat(np.maximum.reduceat(s, start), size))
        all_, right = np.add.reduceat(e, start), np.add.reduceat(e * good, start)
        g = ((e / np.repeat(all_, size) - e * good / np.repeat(right + 1e-300, size)) @ x / len(size) + 1e-4 * w) * free
        m, v = 0.9 * m + 0.1 * g, 0.99 * v + 0.01 * g * g
        w -= 0.1 * (m / (1 - 0.9 ** t)) / (np.sqrt(v / (1 - 0.99 ** t)) + 1e-8)
    return {f: round(float(k), 3) for f, k in zip(names, w / scale)}


# ---------------------------------------------------------------- measuring

def ranked(row: Row, weights: Mapping[str, float], names: Sequence[str] = spell.FEATURES) -> list[str]:
    w = [weights.get(f, 0.0) for f in names]
    score = {form: sum(a * b for a, b in zip(w, x)) for form, x in zip(row[1], row[2])}
    return sorted(score, key=lambda f: (-score[f], f))


Result = tuple[Item, Sequence[str]]


def report(title: str, results: Sequence[Result], words: Path | None = None, lexicon: Mapping[str, Sequence[str]] | None = None) -> None:
    """Right in the first 1, 3, 5 by origin; and how many of the first 3 are wrong but spell another dictionary word."""
    table: dict[str, list[int]] = defaultdict(lambda: [0] * (1 + len(KS)))
    for (_, forms, origin, _), got in results:
        for group in (origin or "not stated", "all"):
            table[group][0] += 1
            for k, top in enumerate(KS):
                table[group][k + 1] += bool(set(forms) & set(got[:top]))
    print(f"\n{title}")
    for group, (n, *right) in sorted(table.items(), key=lambda t: (t[0] == "all", t[0])):
        print(f"  {group:15s} {n:6,d}  " + "  ".join(f"top {k}: {100 * r / n:5.1f}%" for k, r in zip(KS, right)))
    if words is None or lexicon is None:
        return
    owners = defaultdict(set)
    for w, forms in lexicon.items():
        for f in forms:
            owners[spell.fold(f)].add(w)
    offers = [(item[0], f) for item, got in results for f in got[:3] if f not in item[1]]
    known = sum(any(not spell.same_word(w, o) for o in owners.get(f, ())) for w, f in offers)
    forms, rows = sorted({f for _, f in offers}), {}
    for i in range(0, len(forms), 900):
        rows |= spell.Words(words).rows(forms[i:i + 900])
    listed = sum(any(rows.get(f, spell._NO_ROW)[3:6]) or f in owners for _, f in offers)
    total = sum(len(got[:3]) for _, got in results)
    print(f"  of {total:,} suggestions in the first 3, {100 * known / total:.1f}% are the known spelling of another word; "
          f"{100 * listed / total:.1f}% are wrong here but stand in some dictionary (at most: variants of the word itself count too)")


def cross_check(items: Sequence[Item], lexicon: Mapping[str, Sequence[str]], words: Path, *, every: int = 1, with_relatives: bool = False) -> list[Row]:
    """Rows for the tuning words, each fold by the rules of the other four. `with_relatives`: a word may lean on its family, as it does in use."""
    tuning = [i for i in items if i[3] != "locked"]
    jobs = []
    for f in map(str, range(FOLDS)):
        train = [i for i in tuning if i[3] != f]
        known = {i[0] for i in (tuning if with_relatives else train)}
        held = [i for i in tuning if i[3] == f][::every]
        jobs += [(train, held[k::2], lexicon, {w: v for w, v in lexicon.items() if spell.plain_latin(w) in known}, words) for k in range(2)]
    with Pool(PROCESSES) as pool:
        return [row for rows in pool.map(_candidates, jobs, chunksize=1) for row in rows]


def letter_by_letter(rules: Mapping[str, Any], word: str, n: int = 5) -> list[str]:
    """The baseline: every letter as it is most often written, whatever stands beside it."""
    ways = {"": 1.0}
    for c in word:
        seen = {o: k for o, k in rules["letters"].get(c, {}).items() if o != " "}
        ways = dict(sorted(((w + o, p * k / sum(seen.values())) for w, p in ways.items() for o, k in seen.items()), key=lambda t: -t[1])[:40])
    return list(ways)[:n]


def learn(items: Sequence[Item], lexicon: Mapping[str, Sequence[str]], words: Path) -> dict[str, Any]:
    """The rules from all tuning words, with weights fitted where the word was held out; the weight of a relative where its family was known."""
    weights = fit_weights(cross_check(items, lexicon, words, every=2))
    del weights["relative"]
    weights = fit_weights(cross_check(items, lexicon, words, every=4, with_relatives=True), fixed=weights)
    return learn_rules([i for i in items if i[3] != "locked"], weights)


def treebank_tokens() -> list[tuple[str, str, str, str]]:
    """(part of speech, word, dictionary form, Arabic-script spelling) for the words of the UD Ottoman treebank"""
    con = sqlite3.connect(f"file:{config.corpus_db()}?mode=ro", uri=True)
    out = []
    for (extra,) in con.execute(f"SELECT extra FROM records WHERE {_of('ud_ottoman_turkish_boun')}"):
        for t in json.loads(extra).get("tokens", []):
            word, form = spell.plain_latin(t["form"]), spell.fold(re.sub(r"^.*[=|][\d:]*(?=[\u0600-\u06ff])", "", t["misc"]))
            if spell._WORD_RE.fullmatch(word) and re.fullmatch("[\u0621-\u06cc]{2,}", form):
                out.append((t["upos"], word, spell.plain_latin(t["lemma"]), form))
    con.close()
    return out


def treebank_items(lexicon: Mapping[str, Sequence[str]]) -> tuple[list[Item], list[Item]]:
    """(dictionary forms, inflected forms) of the UD Ottoman treebank that the lexicon does not have."""
    found: dict[str, dict[str, set[str]]] = {"base": defaultdict(set), "inflected": defaultdict(set)}
    have = {spell.plain_latin(w) for w in lexicon}
    for upos, word, lemma, form in treebank_tokens():
        if upos not in ("PUNCT", "PROPN", "NUM", "X", "SYM", "AUX") and len(word) > 2 and word not in have:
            found["base" if word in (lemma, lemma + "mak", lemma + "mek") else "inflected"][word].add(form)
    return tuple([(w, sorted(f), "", "treebank") for w, f in sorted(found[k].items())] for k in ("base", "inflected"))      # type: ignore[return-value]


def _suggest(job: tuple[Any, ...]) -> list[Row]:
    rules, held, lexicon, among, words = job
    s = spell.Speller(rules, lexicon, spell.Words(words))
    return [(item, list(found), [f[0] for f in found.values()]) for item in held for found in (s.features(item[0], among=_Without(among, item[0])),)]


def rows_for(items: Sequence[Item], rules: Mapping[str, Any], lexicon: Mapping[str, Sequence[str]], among: Mapping[str, Sequence[str]], words: Path) -> list[Row]:
    with Pool(PROCESSES) as pool:
        return [r for rows in pool.map(_suggest, [(rules, items[k::PROCESSES], lexicon, among, words) for k in range(PROCESSES)]) for r in rows]


def _read(job: tuple[Any, ...]) -> list[Row]:
    """The other way round: every attested spelling of the held words, with the modern words it could be."""
    train, held, lexicon, words = job
    s = spell.Speller(train if isinstance(train, dict) else learn_rules(train), lexicon, spell.Words(words))
    out = []
    for word, forms, origin, split in held:
        for form in forms:
            found = s.reading_features(form, unknown=frozenset((word,)))
            right = [w for w in found if w == word or spell.same_word(w, word)] or [word]
            out.append(((form, right, origin, split), list(found), list(found.values())))
    return out


def reading_rows(jobs: Sequence[tuple[Any, ...]]) -> list[Row]:
    with Pool(PROCESSES) as pool:
        return [r for rows in pool.map(_read, jobs, chunksize=1) for r in rows]


def reading_report(title: str, rows: Sequence[Row], weights: Mapping[str, float]) -> None:
    report(title, [(r[0], ranked(r, weights, spell.READING_FEATURES)) for r in rows])
    print(f"  the word is in the word list for {100 * sum(bool(set(r[0][1]) & set(r[1])) for r in rows) / max(1, len(rows)):.1f}%; "
          f"{sum(len(r[1]) for r in rows) / max(1, len(rows)):.1f} words fit a spelling on average")


def _read_tokens(job: tuple[Any, ...]) -> list[tuple[bool, int, float]]:
    rules, tokens, lexicon, words = job
    s, out = spell.Speller(rules, lexicon, spell.Words(words)), []
    for word, form in tokens:
        found = s.read(form, max(KS))
        right = [r.word == word or spell.same_word(r.word, word) for r in found]
        known = any(w == word or spell.same_word(w, word) for w in s.owners.get(form, ()))
        out.append((known, right.index(True) if True in right else 99, found[0].confidence if found else 0.0))
    return out


def running_text_report(rules: Mapping[str, Any], lexicon: Mapping[str, Sequence[str]], words: Path) -> None:
    """Every word of the treebank but names and numbers, in any inflected form, as an agent meets it in a text."""
    tokens = [(word, form) for upos, word, _, form in treebank_tokens() if upos not in ("PUNCT", "PROPN", "NUM", "X", "SYM")][::2]
    with Pool(PROCESSES) as pool:
        found = [x for xs in pool.map(_read_tokens, [(rules, tokens[k::PROCESSES], lexicon, words) for k in range(PROCESSES)]) for x in xs]
    print(f"\nRunning text of the treebank, {len(found):,} words: the lexicon has {100 * sum(k for k, _, _ in found) / len(found):.1f}% of them, read right "
          + ", ".join(f"top {k}: {100 * sum(at < k for _, at, _ in found) / len(found):.1f}%" for k in KS))
    for low in (0.5, 0.7, 0.9):
        sure = [at for _, at, c in found if c >= low]
        print(f"  first reading with confidence {low} or more: {100 * len(sure) / len(found):.0f}% of the words, {100 * sure.count(0) / max(1, len(sure)):.1f}% right")


def _gate(job: tuple[Any, ...]) -> list[tuple[bool, bool]]:
    rules, held, lexicon, words = job
    s = spell.Speller(rules, lexicon, spell.Words(words))
    out = []
    for word, forms, _, _ in held:
        kept = s.hint(word)
        out.append((bool(kept), any(x.form in forms for x in kept)))
    return out


def gate_report(items: Sequence[Item], rules: Mapping[str, Any], lexicon: Mapping[str, Sequence[str]], words: Path) -> None:
    with Pool(PROCESSES) as pool:
        found = [x for xs in pool.map(_gate, [(rules, items[k::PROCESSES], lexicon, words) for k in range(PROCESSES)]) for x in xs]
    kept, right = sum(k for k, _ in found), sum(r for _, r in found)
    print(f"\nWorth searching: {kept:,} of {len(found):,} words get such a spelling; it is an attested one of the word for {100 * right / max(1, kept):.1f}% of them")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("step", choices=("words", "status", "tune", "learn", "test", "treebank", "learn-reading", "reading"))
    ap.add_argument("--final", action="store_true", help="open the locked words")
    ap.add_argument("--words", type=Path, default=spell.WORDS_PATH, help="the list of Ottoman words")
    args = ap.parse_args()
    if args.step == "words":
        print(f"{build_words(args.words):,} words in {args.words}")
        return 0
    if args.step == "status":
        print(words_status(args.words))
        return 0
    lexicon = json.loads(lexicon_path().read_text(encoding="utf-8"))
    if args.step == "treebank":
        rules = json.loads(spell.RULES_PATH.read_text(encoding="utf-8"))
        base, inflected = treebank_items(lexicon)
        for name, items in (("dictionary forms", base), ("a sample of inflected forms", inflected[::6])):
            rows = rows_for(items, rules, lexicon, lexicon, args.words)
            report(f"Treebank, {name} that are not in the lexicon", [(r[0], ranked(r, rules["weights"])) for r in rows], args.words, lexicon)
            report("  the same words letter by letter", [(i, letter_by_letter(rules, i[0])) for i in items])
        return 0
    items = load_items(lexicon)
    if args.step == "learn":
        rules = learn(items, lexicon, args.words) | {"reading_weights": json.loads(spell.RULES_PATH.read_text(encoding="utf-8")).get("reading_weights", {})}
        spell.RULES_PATH.write_text(json.dumps(rules, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
        print(f"{spell.RULES_PATH.name}: {spell.RULES_PATH.stat().st_size / 1e6:.1f} MB", rules["weights"])
    elif args.step in ("learn-reading", "reading"):
        rules = json.loads(spell.RULES_PATH.read_text(encoding="utf-8"))
        if args.final:
            locked = [i for i in items if i[3] == "locked"]
            rows = reading_rows([(rules, locked[k::PROCESSES], lexicon, args.words) for k in range(PROCESSES)])
            reading_report("Reading the spellings of the locked words", rows, rules["reading_weights"])
            return 0
        tuning = [i for i in items if i[3] != "locked"]
        rows = reading_rows([([i for i in tuning if i[3] != f], [i for i in tuning if i[3] == f][::8], lexicon, args.words) for f in map(str, range(FOLDS))])
        if args.step == "learn-reading":
            # The held word's own attestation is hidden here, so its weight cannot be fitted: 1 puts a known spelling ahead of an equal guess.
            rules["reading_weights"] = fit_weights(rows, {"attested": 1.0}, names=spell.READING_FEATURES)
            spell.RULES_PATH.write_text(json.dumps(rules, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
            print(rules["reading_weights"])
        reading_report("Reading the spellings of a part of the tuning words", rows, rules["reading_weights"])
        running_text_report(rules, lexicon, args.words)
    elif args.step == "tune":
        weights = json.loads(spell.RULES_PATH.read_text(encoding="utf-8"))["weights"]
        rows = cross_check(items, lexicon, args.words, every=3)
        report("Five-fold check on a third of the tuning words", [(r[0], ranked(r, weights)) for r in rows], args.words, lexicon)
    elif not args.final:
        print("The locked words are for one final test. Use `tune` while working on the rules, `test --final` at the end.")
    else:
        rules = json.loads(spell.RULES_PATH.read_text(encoding="utf-8"))
        locked = [i for i in items if i[3] == "locked"]
        tuning = {w: f for w, f in lexicon.items() if spell.plain_latin(w) in {i[0] for i in items if i[3] != "locked"}}
        report("Locked words, letter by letter", [(i, letter_by_letter(rules, i[0])) for i in locked], args.words, lexicon)
        for title, among in (("Locked words, no relative known", tuning), ("Locked words, their relatives known (as in use)", lexicon)):
            report(title, [(r[0], ranked(r, rules["weights"])) for r in rows_for(locked, rules, lexicon, among, args.words)], args.words, lexicon)
        gate_report(locked, rules, lexicon, args.words)
    return 0


if __name__ == "__main__":
    sys.exit(main())
