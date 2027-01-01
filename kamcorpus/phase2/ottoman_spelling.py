"""Likely Ottoman (Arabic-script) spellings of a modern Turkish word that the lexicon does not have, and likely readings of an Arabic-script word.

`ottoman_arabic` looks a word up among attested spellings. For the rest this module works one out:

  1. Write each letter of the word by rules learned from the attested pairs (`ottoman_spelling_rules.json`): what the letter became in
     the same place of other words (`place`), in words of the same shape of vowels and consonants (`shape`, which knows that the
     a of a kātib word is written), and after the letters written so far (`run`, kept apart for Arabic and Persian, native and Western words).
  2. Add the words of the Ottoman texts that can be read as the word (`spelling_fits`).
  3. If a relative is in the lexicon, start from its attested spelling: saatçilik from ساعت.
  4. Weigh the candidates: the rules, how often the Ottoman texts print the form, whether a dictionary lists it, and against it
     if it is known as the spelling of another word.

A result is a search hint, marked `generated`. It is never evidence that the word was written so, or written at all: only a line
read in its context is. Attested spellings stay in the lexicon, and nothing here is written back to it.

`readings` goes the other way with the same rules: the words of a Latin-script list (modern dictionaries and transcribed Ottoman texts) that
have the consonants of the form, weighed by the rules and by how common each word is. It always gives several with a confidence.

The rules are learned and measured by `python -m kamcorpus.phase2.ottoman_spelling_eval`. The word lists are built from the
corpus by the same script into `corpus/derived/ottoman_words.sqlite`; without them only the rules and the lexicon speak.
"""
from __future__ import annotations

import functools
import json
import math
import re
import sqlite3
import threading
import unicodedata
import warnings
from collections.abc import Iterable, Mapping, Sequence
from itertools import product
from pathlib import Path
from typing import Any, NamedTuple

from kamcorpus.phase2 import ottoman_arabic as ota

RULES_PATH = Path(__file__).with_name("ottoman_spelling_rules.json")
WORDS_PATH = ota.LEXICON_DEFAULT_PATH.with_name("ottoman_words.sqlite")

VOWELS = frozenset("aeıioöuü")
ORIGINS = ("arabic_persian", "native", "western")
LIST_VERSION = 2                                                    # of the tables in ottoman_words.sqlite
RUN = 3                                                             # letters in a run, the written one included
_WORD_RE = re.compile("[abcçdefgğhıijklmnoöprsştuüvyz]{2,30}")
_LATIN_PLAIN = str.maketrans("âîûêôqwx", "aiueokvk")
# Spellings are compared with one kef (texts print ك for g, ğ and ñ too) and one he. Which of them a text prints is in `printed`.
_FOLD = str.maketrans({**dict.fromkeys("كگڭݣ", "ک"), **dict.fromkeys("يىے", "ی"), **dict.fromkeys("أإٱ", "ا"), **dict.fromkeys("ہەھۀةۃ", "ه"), "ں": "ن"})
_NO_HAMZA = str.maketrans("أإ", "اا")
_MARKS = re.compile("[\u064b-\u0652\u0656-\u065f\u0670\u0640\u200c]")


class Spelling(NamedTuple):
    form: str                       # with one kef: کوزلک for گوزلك
    confidence: float               # share of the weight among all candidates, 0 to 1
    uses: int                       # how often the Ottoman texts print it
    works: int
    printed: tuple[str, ...]        # the same form letter for letter as the texts print it, commonest first
    other_words: tuple[str, ...]    # lexicon words with this spelling
    from_relative: str | None       # the lexicon word it was built on
    rule_gap: float                 # how far the rules put it behind the form they like best, per letter (log): 0 is that form itself
    status: str = "generated"


class Reading(NamedTuple):
    word: str
    confidence: float               # share of the weight among all dictionary words that fit, 0 to 1
    attested: bool                  # the lexicon has this spelling for the word


# A spelling is worth searching only if the texts print it and it will hardly be taken for another word. Measured by reading hits:
# of shorter forms and of those the rules do not like, most were another word (بوس for boss, موجی for emoji).
SEARCH_LETTERS, SEARCH_CONFIDENCE, SEARCH_GAP = 5, 0.6, -0.6


def worth_searching(s: Spelling) -> bool:
    return (bool(s.printed) and not s.other_words and len(s.form) >= SEARCH_LETTERS
            and s.confidence >= SEARCH_CONFIDENCE and s.rule_gap >= SEARCH_GAP)


# Of those that pass, a quarter to a third were still another word, so `Speller.hint` checks the word itself and how the form reads.
# In 80 fresh words that raised the right ones from 75% to 85% and cost 11 of 55 right ones.
HINT_READING, HINT_SPLIT = 0.6, 200
# Little words that texts run together with the next one: اوزمان is o zaman, not uzman
_LITTLE = tuple("او بو شو بر هر نه که و چوق پک دها هیچ ایکی اوچ".split())
# The he of ki writes an i, which no rule allows
_KI = {"که": "ki", "بلکه": "belki", "چونکه": "çünkü", "حالبوکه": "halbuki", "مادامکه": "mademki", "سانکه": "sanki"}


def fold(form: str) -> str:
    return _MARKS.sub("", unicodedata.normalize("NFC", form or "")).translate(_FOLD)


def plain_latin(word: str) -> str:
    word = (word or "").strip().replace("İ", "i").replace("I", "ı").lower()
    return unicodedata.normalize("NFC", word).translate(_LATIN_PLAIN)


# ---------------------------------------------------------------- contexts of the rules, the narrowest first

def place_contexts(word: str, i: int) -> list[str]:
    start, end, c = min(i, 3), min(len(word) - 1 - i, 4), word[i]
    return [f"{c}{start}{end}{word[i - 1] if i else '^'}{word[i + 1] if i + 1 < len(word) else '$'}", f"{c}{start}{end}", f"{c}{min(end, 2)}", c]


def shape_contexts(word: str, i: int) -> list[str]:
    """A consonant stands for itself, a vowel only for its place: the neighbours then tell which vowel it is."""
    shape, c = "".join(c if c in VOWELS else "C" for c in word), word[i]
    me = c if c not in VOWELS else ""
    left, right = shape[max(0, i - 2):i], shape[i:i + 5]
    return [f"{me}<{shape}{i}", f"{me}<{shape[max(0, i - 4):i]}.{right}", f"{me}<{left}.{right}", f"{me}<{left}.{shape[i:i + 3]}", c]


def _backed_off(tables: Sequence[Mapping[str, Mapping[str, float]]], contexts: Sequence[str], choice: str, p: float) -> float:
    """Chance of `choice`, from the widest context to the narrowest, each weighed by how much was seen in it (Witten-Bell)."""
    for table, context in zip(reversed(tables), reversed(contexts)):
        if seen := table.get(context):
            total, kinds = seen[" "], len(seen) - 1
            p = (seen.get(choice, 0) + kinds * p) / (total + kinds)
    return p


# ---------------------------------------------------------------- aligning a word with a spelling

@functools.lru_cache(maxsize=4096)
def _letter_cost(c: str, written: str) -> float:
    if not written:
        return 1.0 if c in VOWELS else 3.0
    if len(written) == 1:
        if c not in ota._READS.get(written, ()):
            return 4.0
        return 0.6 if c in VOWELS and written not in "اآویهئ" else 0.0
    return min((1.2 if silent in "عءئ" else 1.6 for silent, other in (written, written[::-1])
                if silent in "عءئؤاهی" and c in ota._READS.get(other, ())), default=9.0)


def align(word: str, form: str, letters: Mapping[str, Mapping[str, float]] | None = None) -> tuple[str, ...] | None:
    """What each letter of `word` became in `form`: nothing, a letter or two. `letters`: how often each letter became what, so far."""
    n, m = len(word), len(form)
    best: list[dict[int, tuple[float, int]]] = [{0: (0.0, 0)}]
    for i, c in enumerate(word):
        row: dict[int, tuple[float, int]] = {}
        seen = letters.get(c, {}) if letters is not None else {}
        total = sum(v for k, v in seen.items() if k != " ")
        for j, (cost, _) in best[i].items():
            for size in (0, 1, 2):
                if j + size > m:
                    break
                written = form[j:j + size]
                step = 0.3 if not size and i and word[i - 1] == c else _letter_cost(c, written)
                if letters is not None:
                    step = 0.5 * step - math.log((seen.get(written, 0) + 0.05) / (total + 5))
                if j + size not in row or cost + step < row[j + size][0]:
                    row[j + size] = (cost + step, size)
        best.append(row)
    if m not in best[n]:
        return None
    out, j = [], m
    for i in range(n, 0, -1):
        size = best[i][j][1]
        out.append(form[j - size:j])
        j -= size
    return tuple(reversed(out))


# ---------------------------------------------------------------- relatives in the lexicon

_AFTER_NOUN = re.compile(
    "(?:l[ıiuü]|s[ıiuü]z|[cç][ıiuü]|l[ıiuü][kğ]|[cç][ae]|l[ae]r|[cç][ıiuü][kğ]|[dt][ae]ş|hane|name|dar|kar|l[ae](?:n|ş|t|ş?t[ıi]r)?(?:m[ae]k?|y?[ıiuü]ş|y?[ıiuü]c[ıiuü]))+")
_AFTER_VERB = re.compile(
    "(?:[ıiuü]?[lnşrt]|[dt][ıiuü]r|m[ae])*(?:m[ae]k?|y?[ıiuü]ş|y?[ıiuü]c[ıiuü]|[ıiuü]?[nl]t[ıiuü]|[gk][ıiuü]n|y?[ae]n|m[ae]z|m[ıiuü]ş|[ıiuü]k)(?:l[ıiuü]k?|s[ıiuü]z|c[ıiuü])*")
_SOFT = {"ق": "غ", "پ": "ب", "ت": "د", "چ": "ج"}
_HARD_LATIN = {"ğ": "k", "b": "p", "d": "t", "c": "ç"}


def relatives(word: str, lexicon: Mapping[str, Sequence[str]]) -> list[tuple[str, str, str, str]]:
    """(the part of `word` that is the relative, lexicon word, its spelling without -mak, ending of the word), the longest part first."""
    out = []
    for n in range(len(word) - 1, 2, -1):
        part, rest = word[:n], word[n:]
        hard = part[:-1] + _HARD_LATIN.get(part[-1], part[-1])
        nouns = (part, hard) if _AFTER_NOUN.fullmatch(rest) else ()
        verbs = (part + "mak", part + "mek") if _AFTER_VERB.fullmatch(rest) else ()
        for key in dict.fromkeys((*nouns, *verbs)):
            for raw in lexicon.get(key, ()):
                form = fold(raw)
                if len(key) > n and key[:n] == part:
                    if form[-2:] not in ("مق", "مک"):
                        continue
                    form = form[:-2]
                elif hard != part and key == hard:
                    form = form[:-1] + _SOFT.get(form[-1], form[-1])
                if len(form) > 1:
                    out.append((part, key, form, rest))
        if out:
            break
    return out


def same_word(a: str, b: str) -> bool:
    """Two modern spellings of one word: kitab and kitap, bahr and bahir."""
    def bare(w: str) -> str:
        return re.sub(r"(.)\1", r"\1", re.sub("[ıiuü]", "", plain_latin(w)).translate(str.maketrans("bdcgğ", "ptçkk")))
    return bare(a) == bare(b)


# ---------------------------------------------------------------- the speller

FEATURES = ("place", "shape", "run", "run_by_origin", "uses", "works", "in_texts", "in_arabic_texts", "other_word", "dictionary", "turkish_entry",
            "kamus", "toven", "works_if_arabic", "no_fit", "unwritten", "one_letter", "no_fit_in_texts", "hamza", "rare_letter", "relative")

READING_FEATURES = ("place", "shape", "run", "run_by_origin", "unwritten", "uses", "listed", "attested", "letters")


class Words:
    """The Ottoman words of the corpus, or an empty list where the file is missing."""

    COLUMNS = "form, uses, works, arabic, kamus, toven, redhouse, turkish, printed"

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or WORDS_PATH
        self._own = threading.local()                               # one connection for each thread
        self.known = self.path.exists()
        if self.known and self._rows("1", (), "*", "pragma_user_version") != {LIST_VERSION: ()}:
            warnings.warn(f"{self.path.name} is from another version and is not used: run `python -m kamcorpus.phase2.ottoman_spelling_eval words`", stacklevel=2)
            self.known = False

    def _rows(self, where: str, args: Sequence[str], columns: str = COLUMNS, table: str = "words") -> dict[str, tuple[Any, ...]]:
        if not self.known:
            return {}
        con = getattr(self._own, "con", None)
        if con is None:
            con = self._own.con = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True)
        return {r[0]: r[1:] for r in con.execute(f"SELECT {columns} FROM {table} WHERE {where}", args)}

    def like(self, word: str) -> dict[str, tuple[Any, ...]]:
        """Every form with the consonants of the word."""
        return self._rows("key = ?", (ota.consonant_key(word),))

    def rows(self, forms: Iterable[str]) -> dict[str, tuple[Any, ...]]:
        asked = list(dict.fromkeys(forms))
        return self._rows(f"form IN ({','.join('?' * len(asked))})", asked) if asked else {}

    def latin(self, word: str) -> tuple[int, int, int] | None:
        """(uses in transcribed Ottoman texts, 1 if a dictionary lists it, 1 if it was coined in the Republic) of a word in Latin letters"""
        return self._rows("word = ?", (word,), "word, uses, listed, coined", "modern").get(word)      # type: ignore[return-value]

    def modern(self, form: str) -> dict[str, tuple[int, int]]:
        """{word in Latin letters with the consonants of an Arabic-script form: (uses in transcribed Ottoman texts, 1 if a dictionary lists it)}"""
        # After the first letter kef also writes the nasal n (بونلرک bunların) and a sound that is now y or v (بک bey).
        first, *rest = re.split("ک", form[1:])
        ways = product((form[:1] + first,), *(("ک" + r, "ن" + r, r) if i < 3 else ("ک" + r,) for i, r in enumerate(rest)))
        keys = list(dict.fromkeys(ota.consonant_key("".join(w)) for w in ways))
        return self._rows(f"key IN ({','.join('?' * len(keys))})", keys, "word, uses, listed", "modern")      # type: ignore[return-value]


_NO_ROW = (0, 0, 0, 0, 0, 0, 0, "")


class Speller:
    def __init__(self, rules: Mapping[str, Any], lexicon: Mapping[str, Sequence[str]], words: Words) -> None:
        self.letters: dict[str, dict[str, float]] = rules["letters"]
        self.place, self.shape, self.runs = rules["place"], rules["shape"], rules["runs"]
        self.by_origin, self.origin_letters, self.origin_words = rules["runs_by_origin"], rules["origin_letters"], rules["origin_words"]
        self.weights = [rules["weights"].get(f, 0.0) for f in FEATURES]
        self.reading_weights = [rules.get("reading_weights", {}).get(f, 0.0) for f in READING_FEATURES]
        self.lexicon, self.words = lexicon, words
        self.owners: dict[str, list[str]] = {}
        for w, forms in lexicon.items():
            for f in forms:
                self.owners.setdefault(fold(f), []).append(w)
        self._run_memo: dict[tuple[str, str, str], float] = {}

    def origin(self, word: str) -> dict[str, float]:
        """How much the letters of the word look Arabic or Persian, native, or Western."""
        framed, scores = f"^^{word}$$", []
        for o in ORIGINS:
            seen = self.origin_letters[o]
            total = seen[" "]
            score = math.log(self.origin_words[o])
            for i in range(len(framed) - 2):
                t = framed[i:i + 3]
                score += 0.6 * math.log((seen.get(t, 0) + 2 * (seen.get(t[1:], 0) + 0.5) / (total + 400)) / (seen.get(t[:2], 0) + 2))
            scores.append(score)
        top = max(scores)
        shares = [math.exp(s - top) for s in scores]
        return {o: s / sum(shares) for o, s in zip(ORIGINS, shares)}

    def _run(self, origin: str, before: str, item: str) -> float:
        """Log chance of `item` ("k=ق") after the items before it, in the words of one origin or ("") of all."""
        key = (origin, before, item)
        found = self._run_memo.get(key)
        if found is None:
            tables = self.by_origin[origin] if origin else self.runs
            p, parts = 1e-5, before.split(" ")
            for n in range(RUN):
                seen = tables[n].get(" ".join(parts[len(parts) - n:]))
                if not seen:
                    break
                p = (seen.get(item, 0) + (len(seen) - 1) * p) / (seen[" "] + len(seen) - 1)
            found = math.log(p)
            if len(self._run_memo) < 400_000:
                self._run_memo[key] = found
        return found

    def _local(self, word: str) -> list[dict[str, tuple[float, float]]]:
        out = []
        for i, c in enumerate(word):
            options = [o for o in self.letters[c] if o != " "]
            p, place, shape = 1 / len(options), place_contexts(word, i), shape_contexts(word, i)
            out.append({o: (math.log(_backed_off(self.place, place, o, p)), math.log(_backed_off(self.shape, shape, o, p))) for o in options})
        return out

    def _write(self, word: str, local: list[dict[str, tuple[float, float]]], start: tuple[str, ...] = (), width: int = 80) -> list[tuple[str, ...]]:
        """The likeliest ways to write the word, letter by letter; `start` fixes the first ones."""
        before = " ".join([*["^"] * (RUN - 1), *(f"{c}={o}" for c, o in zip(word, start))][-(RUN - 1):])
        beam: list[tuple[float, tuple[str, ...], str]] = [(0.0, start, before)]
        for i in range(len(start), len(word)):
            c, step = word[i], []
            options = [(o, 0.45 * (a + b)) for o, (a, b) in local[i].items() if a + b > -13]
            for score, written, before in beam:
                tail = before[before.index(" ") + 1:]
                for o, s in options:
                    item = f"{c}={o}"
                    step.append((score + s + 0.6 * self._run("", before, item), (*written, o), f"{tail} {item}"))
            step.sort(key=lambda t: -t[0])
            beam = step[:width]
        return [written for _, written, _ in beam]

    def _rules(self, word: str, written: Sequence[str], local: list[dict[str, tuple[float, float]]], origin: Mapping[str, float]) -> list[float]:
        """How well each kind of rule likes this way of writing the word (log chances): the first four of `FEATURES`."""
        place = shape = run = 0.0
        runs, before = [0.0] * len(ORIGINS), " ".join(["^"] * (RUN - 1))
        for i, (c, o) in enumerate(zip([*word, "$"], [*written, ""])):
            if c != "$":
                a, b = local[i].get(o, (-9.0, -9.0))
                place, shape = place + a, shape + b
            item = f"{c}={o}" if c != "$" else "$"
            run += self._run("", before, item)
            for k, name in enumerate(ORIGINS):
                runs[k] += self._run(name, before, item)
            before = f"{before[before.index(' ') + 1:]} {item}"
        top = max(runs)
        return [place, shape, run, top + math.log(sum(origin[o] * math.exp(r - top) for o, r in zip(ORIGINS, runs)) + 1e-12)]

    def features(self, word: str, *, among: Mapping[str, Sequence[str]] | None = None) -> dict[str, tuple[list[float], str | None, tuple[Any, ...], tuple[str, ...]]]:
        """{candidate: (its features, the relative it is built on, its row in the word list, other words it spells)}"""
        if not _WORD_RE.fullmatch(word) or any(c not in self.letters for c in word):
            return {}
        local, built_on = self._local(word), {}
        ways: dict[str, tuple[str, ...]] = {}
        for part, key, form, _ in relatives(word, self.lexicon if among is None else among):
            if start := align(part, form, self.letters):
                start = tuple(o if o in local[i] else "" for i, o in enumerate(start)) if any(o not in local[i] for i, o in enumerate(start)) else start
                if "".join(start) == form:
                    for written in self._write(word, local, start, 12)[:6]:
                        ways.setdefault("".join(written), written)
                        built_on.setdefault("".join(written), key)
        for written in self._write(word, local):
            form = "".join(written)
            if form and len(ways) < 70:
                ways.setdefault(form, written)
        rows = {f: r for f, r in self.words.like(word).items() if f in ways or ota.spelling_fits(word, f)}
        for form in rows:
            if form not in ways and (written := align(word, form, self.letters)):
                ways[form] = written
        rows |= self.words.rows(f for f in ways if f not in rows)
        origin, vowels, out = self.origin(word), sum(c in VOWELS for c in word), {}
        for form, written in ways.items():
            rules = self._rules(word, written, local, origin)
            row = rows.get(form, _NO_ROW)
            uses, works, arabic, kamus, toven, redhouse, turkish, _ = row
            others = tuple(w for w in self.owners.get(form, ()) if not same_word(w, word) and built_on.get(form) != w)
            unwritten = ota.unwritten_vowels(word, form)
            no_fit = unwritten is None
            out[form] = ([*rules, math.log1p(uses), math.log1p(works), float(uses > 0), math.log1p(arabic), float(bool(others)),
                          float(kamus or toven or redhouse), turkish * origin["native"], float(kamus), float(toven), math.log1p(works) * origin["arabic_persian"],
                          float(no_fit), (unwritten or 0) / max(1, vowels), float(len(form) == 1), float(no_fit and uses > 0),
                          float(any(c in "ءئؤ" for c in form)), float(sum(c in "ظثذضژ" for c in form)), float(form in built_on)],
                         built_on.get(form), row, others)
        return out

    def reading_features(self, form: str, *, unknown: frozenset[str] = frozenset()) -> dict[str, list[float]]:
        """{modern word: the features of reading `form` as it}. `unknown`: words whose attested spellings are not to be used (for measuring)."""
        owners = {plain_latin(w) for w in self.owners.get(form, ()) if w not in unknown}
        out = {}
        for word, (uses, listed) in ({w: (0, 1) for w in owners} | self.words.modern(form)).items():
            if not _WORD_RE.fullmatch(word) or any(c not in self.letters for c in word):
                continue
            unwritten = ota.unwritten_vowels(word, form)
            if (unwritten is None and word not in owners) or not (written := align(word, form, self.letters)):
                continue
            out[word] = [*self._rules(word, written, self._local(word), self.origin(word)), float(unwritten or 0),
                         math.log1p(uses), float(listed), float(word in owners), float(len(word))]
        return out

    def read(self, form: str, n: int = 5) -> list[Reading]:
        """The `n` likeliest modern words behind an Arabic-script word, best first. Short vowels are not written, so there are
        usually several; an empty list means that no dictionary word fits."""
        found, fixed = self.reading_features(fold(form)), _KI.get(fold(form))
        if not found:
            return [Reading(fixed, 1.0, False)] if fixed else []
        scores = {w: sum(a * b for a, b in zip(self.reading_weights, x)) for w, x in found.items()}
        top = max(scores.values())
        if fixed:
            found.setdefault(fixed, [0.0] * len(READING_FEATURES))
            top = scores[fixed] = top + 3
        total = sum(math.exp(s - top) for s in scores.values())
        return [Reading(w, round(math.exp(scores[w] - top) / total, 3), bool(found[w][READING_FEATURES.index("attested")])) for w in sorted(scores, key=lambda w: (-scores[w], w))[:n]]

    def suggest(self, word: str, n: int = 3) -> list[Spelling]:
        """The `n` likeliest Ottoman spellings of a modern word, best first. An empty list: it has letters that no rule knows."""
        found = self.features(plain_latin(word))
        if not found:
            return []
        scores = {form: sum(w * x for w, x in zip(self.weights, f[0])) for form, f in found.items()}
        top = max(scores.values())
        total = sum(math.exp(s - top) for s in scores.values())
        by_rule = {form: sum(f[0][:3]) for form, f in found.items()}
        liked, out = max(by_rule.values()), []
        for form in sorted(scores, key=lambda f: (-scores[f], f))[:n]:
            _, relative, row, others = found[form]
            out.append(Spelling(form, round(math.exp(scores[form] - top) / total, 3), row[0], row[1], tuple(row[-1].split()), others, relative,
                                round((by_rule[form] - liked) / len(word), 2)))
        return out

    def hint(self, word: str) -> list[Spelling]:
        """The spellings of `word` that are worth a search. None for a word of the Republic, or for one that neither the transcribed Ottoman
        texts nor, in this spelling, a dictionary has; and no spelling that is likelier read as another word or as two."""
        word = plain_latin(word)
        uses, _, coined = self.words.latin(word) or (0, 0, 0)
        out = []
        for s in self.suggest(word) if not coined else ():
            if not worth_searching(s):
                continue
            kamus, toven, redhouse = self.words.rows([s.form])[s.form][3:6]
            if not (uses or kamus or toven or redhouse):
                continue
            rest = [s.form[len(w):] for w in _LITTLE if s.form.startswith(w) and len(s.form) - len(w) > 2]
            if any(row[0] >= HINT_SPLIT for row in self.words.rows(rest).values()):
                continue
            if sum(r.confidence for r in self.read(s.form, 50) if r.word == word or same_word(r.word, word)) >= HINT_READING:
                out.append(s)
        return out


@functools.lru_cache(maxsize=1)
def _speller(stamps: tuple[Any, ...]) -> Speller:
    return Speller(json.loads(RULES_PATH.read_text(encoding="utf-8")), ota.load_lexicon(), Words())


def _stamps() -> tuple[float | None, ...]:
    return tuple(p.stat().st_mtime if p.exists() else None for p in (RULES_PATH, ota.LEXICON_DEFAULT_PATH, WORDS_PATH))


def speller() -> Speller:
    """The speller over this machine's lexicon and word list, read again when one of them changes."""
    return _speller(_stamps())


@functools.lru_cache(maxsize=4096)
def _suggestions(word: str, n: int, stamps: tuple[Any, ...]) -> tuple[Spelling, ...]:
    return tuple(speller().suggest(word, n))


def generated_ottoman_forms(word: str, n: int = 3) -> tuple[Spelling, ...]:
    return _suggestions(plain_latin(word), n, _stamps())


@functools.lru_cache(maxsize=4096)
def _hint(word: str, stamps: tuple[Any, ...]) -> tuple[str, ...]:
    """As the texts print them, two shapes at most. Search reads أ and إ as ا, so a shape that differs in that only is left out."""
    shapes = [dict.fromkeys(p.translate(_NO_HAMZA) for p in s.printed) for s in speller().hint(word)]
    return tuple(p for each in shapes for p in list(each)[:2])


def search_hint(terms: Iterable[str], *, words: int = 4) -> dict[str, list[str]]:
    """{search term: spellings worth a search, as the texts print them} for single modern words that have no attested spelling"""
    asked = [t for t in dict.fromkeys(terms) if _WORD_RE.fullmatch(plain_latin(t)) and not ota.attested_ottoman_forms(t)][:words]
    return {t: list(found) for t in asked if (found := _hint(plain_latin(t), _stamps()))}


def readings(form: str, n: int = 5) -> list[Reading]:
    """What an Ottoman word in Arabic script may be in modern letters, best first: بونلرك bunların. A reading aid, never evidence:
    the sentence decides. Empty if no listed word fits, which is common for misprints and rare inflected forms."""
    return speller().read(form, n)
