"""Older written forms a modern Turkish word may stand under: a short ranked list, each with the sound changes behind it.

  uv run python -m kamcorpus.phase2.old_form_finder büyük oturmak iyi

`old_forms.py` states pairs that someone read against a record. This module covers the words that table does not have.
It runs the known sound changes backwards (büyük: y < d, ü < e -> bedük) and ranks the results by
  1. how common each change is. RULES gives two counts per change, taken from 758 words whose old form a dictionary states:
     in how many words it happened, out of those where it could have;
  2. whether an old dictionary in the corpus has the form, and whether its Turkish gloss names the modern word.

A suggestion widens a search. It is not evidence for an etymology: read the record that the search finds.
"""
from __future__ import annotations

import functools
import json
import math
import re
import sqlite3
import sys
from typing import NamedTuple

from kamcorpus.phase2.search import skeleton

V = "aeıioöuü"
FRONT = set("eiöü")


class Rule(NamedTuple):
    name: str                   # "t > d": the old sound, then the modern one
    left: re.Pattern            # what stands before it in the modern word
    now: str                    # the modern letters ("" = something was lost here)
    right: re.Pattern           # what stands after it
    old: tuple[str, ...]        # the old letters; A = a/e, I = ı/i, U = u/ü by vowel harmony
    words: str                  # n = nouns and the rest, v = verbs, * = both
    seen: int                   # development words that show it
    sites: int                  # development words where it could show
    example: str                # old > modern
    record: str                 # a record of the corpus that has it


# name | where (modern letters, _ = the place, # = word edge, V = vowel, C = consonant) | old letters | words | seen/sites | example | record
_TABLE = """
# --- first consonant
t > d at the start | #<d>V | t | * | 72/73 | tolu > dolu | starling_db:turcet:n33
k > g at the start | #<g>[eiöü] | k | * | 43/43 | kel- > gel- | starling_db:turcet:n17
b > v at the start | #<v>V | b | * | 3/5 | ber- > ver- | starling_db:turcet:n34
m > b before a nasal | #<b>V[bcçdfgğhjklmprsştvyz]?[nmŋ] | m | * | 5/10 | monçuk > boncuk | starling_db:turcet:n1441
b > p at the start | #<p>V | b | * | 4/4 | biş- > piş- | starling_db:turcet:n624
k > h at the start | #<h>V | k | * | 2/3 | kanı > hani | kaikki:ProtoTurkic:ka-:pron:0:L149
y lost at the start | #<0>[ıiuüe] | y | * | 4/89 | yıp > ip | starling_db:turcet:n1035
v added at the start | #<v>u | 0 | v | 2/2 | ur- > vur- | starling_db:turcet:n1083
# --- y, v, ğ, h inside the word
d > y | V<y>0 | d | * | 31/64 | bedük > büyük | wilkens:p170c0:7559
g > y | V<y>0 | g | * | 2/64 | beg > bey | wilkens:p170c0:7567
g > v | [oöuüae]<v>0 | g | * | 3/17 | ög- > öv- | starling_db:turcet:n1404
b > v inside | V<v>0 | b | * | 2/20 | ebir- > evir- | kaikki:Turkish:evirmek:verb:0:L26445
k > ğ | V<ğ>0 | k | * | 8/54 | çak > çağ | starling_db:turcet:n362
b, v lost after u | u<0>0 | b,v | * | 2/105 | sub > su | starling_db:turcet:n89
b, p, v > f | V<f>0 | p,v,b | * | 3/3 | yupka > yufka | starling_db:turcet:n125
# --- g and ğ lost
final g lost | [^#]C*[ıiuü]<0># | g | n | 33/86 | sarığ > sarı | starling_db:turcet:n95
final g lost after a, e | C[ae]<0># | g | n | 3/51 | kışlağ > kışla | kaikki:Turkish:kışla:noun:0:L25190
final k lost | V<0># | k | n | 2/137 | iyik > iyi | starling_db:turcet:n1216
g lost after a consonant | .[rlnmyzşsçcpktv]<0>V | g | * | 33/384 | yumurtğa > yumurta | starling_db:turcet:n26
k lost after a consonant | .[rlnmyzşsçcpktv]<0>V | k | * | 2/384 | batkak > batak | kaikki:ProtoTurkic:batgak:noun:0:L420
g lost between vowels | V<0>C | gA,gI,gU | * | 2/706 | tagay > dayı | starling_db:turcet:n931
-ıg lost at the end | VC<0># | Ig,Ug | n | 3/339 | elig > el | starling_db:turcet:n38
-ıg lost before a suffix | .C<0>C | Ig,Ug | * | 4/166 | kuruğsak > kursak | starling_db:turcet:n1899
g > k before a consonant | V<k>C | g | * | 2/13 | ögsüz > öksüz | kaikki:ProtoTurkic:ȫgsüz:adj:0:L793
y > ğ | V<ğ>0 | y | * | 2/54 | sıyır > sığır | kaikki:ProtoTurkic:sïgïr:noun:0:L995
d lost before r | V<0>r | d | * | 2/150 | üdre- > üre- | clauson_edpt:edpt:p68a:5:ocr
final y added | V<y># | 0 | n | 2/8 | tü > tüy | kaikki:ProtoTurkic:tǖ:noun:0:L352
# --- nasals
ŋ > yn | V<yn>V | ŋ | * | 2/3 | kaŋa- > kayna- | kaikki:Turkish:kaynamak:verb:0:L22762
n added before a consonant | V<n>C | 0 | * | 3/23 | olar > onlar | cldf_savelyevturkic:wordlist:Turkish-213_they-1
ŋ > n | .<n>0 | ŋ | * | 22/135 | tırŋak > tırnak | starling_db:turcet:n14
ŋ > m | V<m>0 | ŋ | * | 3/36 | toŋuz > domuz | starling_db:turcet:n599
# --- other consonants
t > d inside | 0<d>V | t | * | 12/92 | butak > budak | starling_db:turcet:n571
final t > d | V<d># | t | * | 3/3 | ot > od | kaikki:ProtoTurkic:ōt:noun:0:L311
t > d after a consonant | [rlnmz]<t>0 | d | * | 2/20 | kend > kent | kaikki:Turkish:kent:noun:0:L1496
final g > k | V<k># | g | * | 4/116 | alığ > alık | starling_db:turcet:n864
p > b inside | V<b>0 | p | * | 4/8 | tapan > taban | kaikki:ProtoTurkic:tāpan:noun:0:L843
b > p inside | V<p>0 | b,v | * | 2/30 | tewsi > tepsi | kaikki:Turkish:tepsi:noun:0:L3588
l lost before t | V<0>t | l | * | 2/42 | oltur- > otur- | starling_db:turcet:n71
r added | V<r>C | 0 | * | 2/49 | seçe > serçe | starling_db:turcet:n1870
kk > k | V<k>V | kk | * | 2/29 | ikkiz > ikiz | dlt_tdk_dizin:dizin:ikkiz:1
h > k before a consonant | V<k>C | h | * | 3/13 | ahsak > aksak | dlt_tdk_dizin:dizin:axsak:1
# --- vowels
u > ı | C<ı>0 | u | * | 25/119 | yulduz > yıldız | starling_db:turcet:n76
ü > i | 0<i>0 | ü | * | 23/128 | kemür- > kemir- | starling_db:turcet:n209
ı > u | C<u>0 | ı | * | 22/97 | kabık > kabuk | starling_db:turcet:n3
i > ü | C<ü>0 | i | * | 6/61 | yüri- > yürü- | starling_db:turcet:n87
e > i | 0<i>C | e | * | 16/113 | eşit- > işit- | starling_db:turcet:n40
e > ü before a lip sound | C<ü>[yvmb] | e | * | 3/11 | bedük > büyük | starling_db:turcet:n5
ö > e | 0<e>[mpvbyr] | ö | * | 3/40 | ömgekle- > emekle- | starling_db:turcet:n1254
u > o | 0<o>C | u | * | 10/86 | yunt > yont | starling_db:turcet:n343
o > u | 0<u>C | o | * | 2/92 | kozı > kuzu | starling_db:turcet:n972
o > ü | C<ü>C | o | * | 6/55 | kökre- > kükre- | kaikki:ProtoTurkic:kökrä-:verb:0:L804
u > a, e | C<a>0 | u | * | 9/233 | çoluk > çolak | starling_db:turcet:n551
ü > e | C<e>0 | ü | * | 7/137 | tikü > tike | starling_db:turcet:n1770
ı > a inside | C<a>0 | ı | * | 1/233 | yarısa > yarasa | dlt_tdk_dizin:dizin:yarısa:1
a > ı | C<ı>0 | a | * | 4/119 | karğa- > kargı- | kaikki:ProtoTurkic:karga-:verb:0:L1000
a > e | 0<e>0 | a | * | 6/159 | yaşıl > yeşil | starling_db:turcet:n36
a > i | 0<i>C | a | * | 3/113 | yana > yine | starling_db:turcet:n349
vowel lost between consonants | VC<0>CV | I,U,A | * | 4/145 | tokımak > tokmak | starling_db:turcet:n590
vowel added between consonants | VC<ı,i,u,ü>C | 0 | * | 1/135 | yumşak > yumuşak | wilkens:p339c1:16063
final vowel lost | C<0># | A,I,U | * | 5/525 | aya- > ay- | starling_db:turcet:n253
final vowel added | C<V># | 0 | n | 4/137 | yel > yele | starling_db:turcet:n148
"""

_CLASS = {"V": f"[{V}]", "C": "[bcçdfgğhjklmnprsştvyz]"}


def _side(s: str, before: bool) -> re.Pattern:
    if s == "0":
        return re.compile("")
    edge, body, depth = "^" if before else "$", "", 0
    for c in s:
        depth += (c == "[") - (c == "]")
        body += (V if c == "V" else c) if depth and c not in "[" else edge if c == "#" else _CLASS.get(c, c)
    return re.compile(f"(?:{body})$" if before else body)


def load_rules(table: str) -> tuple[Rule, ...]:
    out = []
    for line in table.strip().splitlines():
        if line.startswith("#"):
            continue
        name, where, old, words, seen, example, record = (x.strip() for x in line.split("|"))
        left, rest = where.split("<")
        now, right = rest.split(">")
        n, m = (int(x) for x in seen.split("/"))
        for now_ in (V if now == "V" else now.split(",")):
            out.append(Rule(name, _side(left, True), "" if now_ == "0" else now_, _side(right, False),
                            tuple("" if o == "0" else o for o in old.split(",")), words, n, m, example, record))
    return tuple(out)


RULES = load_rules(_TABLE)


def cost(r: Rule) -> float:
    """How surprising the change is next to no change at all (0 = as likely as not)."""
    p = (r.seen + 0.2) / (r.sites + 2)
    return -math.log(p / (1 - p)) if p < 1 else -5.0


def _fill(old: str, before: str) -> str:
    """Vowel harmony for the letters A, I, U of a rule."""
    if not any(c in "AIU" for c in old):
        return old
    last = next((c for c in reversed(before) if c in V), "a")
    front = last in FRONT
    return old.replace("A", "e" if front else "a").replace("I", "i" if front else "ı").replace("U", "ü" if front else "u")


@functools.lru_cache(maxsize=4096)
def places(word: str, verb: bool) -> tuple[tuple[tuple[int, str, int, float], ...], ...]:
    """For each position of the modern word: the rules that could apply there as (end, old letters, rule number, cost)."""
    out: list[list[tuple[int, str, int, float]]] = [[] for _ in range(len(word) + 1)]
    kind = "v" if verb else "n"
    for n, r in enumerate(RULES):
        if r.words not in ("*", kind):
            continue
        for i in range(len(word) + 1):
            j = i + len(r.now)
            if word.startswith(r.now, i) and j <= len(word) and r.left.search(word[:i]) and r.right.match(word, j):
                out[i] += [(j, o, n, cost(r)) for o in r.old]
    return tuple(tuple(x) for x in out)


def derive(word: str, verb: bool = False, *, beam: int = 600, keep=None) -> list[tuple[float, str, tuple[int, ...]]]:
    """Possible older shapes of a modern word, cheapest first: (cost, form, rules used from left to right).
    `keep(prefix)` may cut the search (the evaluation uses it to ask how one given form is reached)."""
    at = places(word, verb)
    layers: list[dict[str, tuple[float, tuple[int, ...]]]] = [{} for _ in range(len(word) + 1)]
    layers[0][""] = (0.0, ())

    def add(layer, forms, old, c0, n):
        harmony = any(x in "AIU" for x in old)
        for form, (c, used) in forms:
            new, c = form + (_fill(old, form) if harmony else old), c + c0
            if (new not in layer or layer[new][0] > c) and (keep is None or keep(new)):
                layer[new] = (c, used if n is None else (*used, n))

    for i in range(len(word) + 1):
        layer = layers[i]
        arrived = sorted(layer.items(), key=lambda x: x[1][0])[:beam]
        for j, old, n, c0 in at[i]:
            if j == i:                              # letters lost at this place, one rule at most
                add(layer, arrived, old, c0, n)
        if i == len(word):
            break
        best = sorted(layer.items(), key=lambda x: x[1][0])[:beam]
        add(layers[i + 1], best, word[i], 0.0, None)
        for j, old, n, c0 in at[i]:
            if j > i:
                add(layers[j], best, old, c0, n)
    return sorted((c, form, used) for form, (c, used) in layers[-1].items())


def bones(s: str) -> str:
    """Skeleton in which the editions' v and w are one letter."""
    return skeleton(s).replace("w", "v")


def path_to(modern: str, old: list[str]):
    """The cheapest rules that turn the modern word into one of its stated old forms, or None."""
    best = None
    for o in old:
        want = bones(o.rstrip("-"))
        got = [d for d in derive(modern.rstrip("-"), modern.endswith("-"), keep=lambda form: want.startswith(bones(form)))
               if bones(d[1]) == want]
        if got and (best is None or got[0][0] < best[0]):
            best = got[0]
    return best


# ---------------------------------------------------------------- what the old dictionaries have

# Dictionaries of the old language: (work, column of the Turkish meaning, does the body open with an English one)
WORKS = (
    ("dlt_tdk_dizin:dizin", "translation", False),
    ("wilkens:handwoerterbuch", "gloss", False),
    ("gronbech_cc:kuman_lehcesi_1992", "gloss", False),
    ("dts_2016:dict", None, False),
    ("boeschoten_emt:dict", None, True),
    ("clauson_edpt:edpt", None, True),
    ("yeni_tarama:dilcin1983", "gloss", False),
)
_LATIN = str.maketrans({"Ï": "ı", "I": "i", "J": "y", "j": "y", "ǰ": "c", "ǯ": "c", "=": "-", "ó": "ö", "ú": "ü", "á": "a", "í": "i"})
_NOT_MEANING = re.compile(r"\([^)]*\)|\b(?:s\./bk|bkz|krş)\b.*|[\d^.·>*]+|\b[IVX]+\b")
_QUOTED = re.compile(r"[‘'\"#]([^‘’'\"]{2,90})[’'\"]")
_SMALL_WORDS = re.compile(r"\b(?:to|a|an|the|be|of|or|and|etc|something|someone|sth|sb|one|by|in|with|sp|for|at|on)\b")


class Entry(NamedTuple):
    record_id: str
    turkish: tuple[str, ...]    # its meanings in Turkish, one by one: ("oturmak", "çökmek")
    english: frozenset[str]     # its meanings in English without small words: {"sit", "sit down"}


def _meanings(text: str | None) -> tuple[str, ...]:
    if text and text.startswith("[{"):
        text = ", ".join(x.get("tr") or "" for x in json.loads(text))
    text = _NOT_MEANING.sub(" ", text or "").replace("İ", "i").replace("I", "ı").lower().replace("ô", "ö")
    return tuple(m for part in re.split(r"[,;:/]", text) if (m := " ".join(part.split())))[:12]


def _english(text: str) -> frozenset[str]:
    text = re.sub(r"\([^)]*\)", " ", text.lower())
    return frozenset(m for part in re.split(r"[,;:/]", text)
                     if len(m := " ".join(re.findall("[a-z]+", _SMALL_WORDS.sub(" ", part)))) > 2)


class Lexicon:
    """Headwords of the old dictionaries: (skeleton, is it a verb) -> entries; and the English meanings of modern words."""

    def __init__(self, con: sqlite3.Connection):
        self.con = con
        self.entries: dict[tuple[str, bool], list[Entry]] = {}
        for work, meaning, english in WORKS:
            for rid, head, said, body in con.execute(
                    f"SELECT record_id, headword, {meaning or 'NULL'}, {'substr(body, 1, 260)' if english else 'NULL'} FROM records "
                    "WHERE work_id = ? AND headword IS NOT NULL AND unit_type = 'dict_entry'", (work,)):
                if work.startswith("clauson") and not rid.endswith(":ocr"):
                    continue
                if work.startswith("yeni_tarama"):              # its meanings end in full stops; "-> x" only sends to another entry
                    if not said or "->" in said or not re.fullmatch(r"[a-zçğıöşüâîûñ]+", head):
                        continue
                    said = said.replace(".", ",")
                quoted = _QUOTED.search(body) if body else None
                entry = Entry(rid, _meanings(said), _english(quoted[1]) if quoted else frozenset())
                for h in re.split(r"[~/;,]| or ", re.sub(r"\([^)]*\)|:", "", head)):
                    h = h.strip().translate(_LATIN)
                    if len(h) < 2 or " " in h:
                        continue
                    self._add(bones(h.strip("-")), h.endswith("-"), entry)
                    if work.startswith(("dlt", "yeni_tarama")) and re.search("m[ae]k$", h) and len(h) > 4:
                        self._add(bones(h[:-3]), True, entry)

    def _add(self, key: str, verb: bool, entry: Entry) -> None:
        self.entries.setdefault((key, verb), []).append(entry)

    def get(self, form: str, verb: bool) -> list[Entry]:
        return self.entries.get((bones(form), verb), [])

    @functools.lru_cache(maxsize=4096)
    def kinds(self, word: str) -> frozenset[str]:
        """The parts of speech that Wiktionary gives a modern Turkish word; they stand in its record ids."""
        return frozenset(r.split(":")[3] for (r,) in self.con.execute(
            "SELECT record_id FROM records WHERE headword = ? AND source_id = 'kaikki' AND language = 'Turkish'", (word,))
            if r.startswith("kaikki:Turkish:") and r.count(":") > 3)

    @functools.lru_cache(maxsize=4096)
    def english(self, word: str) -> frozenset[str]:
        """What Wiktionary says a modern Turkish word means."""
        out: set[str] = set()
        for (g,) in self.con.execute("SELECT gloss FROM records WHERE headword = ? AND source_id = 'kaikki' AND language = 'Turkish' "
                                     "AND gloss IS NOT NULL", (word,)):
            try:
                out |= {m for x in json.loads(g) for m in _english(x)}
            except (ValueError, TypeError):
                pass
        return frozenset(out)


def names(entry: Entry, word: str, english: frozenset[str]) -> int:
    """How plainly an old entry gives the modern word as its meaning: 3 first of all, 2 as one of its meanings or by the same
    English word, 1 inside a phrase of two or three words (serçe kuşu), 0 not at all."""
    if word in entry.turkish:
        return 3 if entry.turkish[0] == word else 2
    if english & entry.english:
        return 2
    return int(any(word in m.split() for m in entry.turkish if m.count(" ") < 3))


def surely(entry: Entry, word: str, english: frozenset[str], cost: float) -> bool:
    """Does the entry mean the modern word, so that its spelling may be searched? The word itself must stand among the Turkish
    meanings; English words are vaguer (ülüg and ünlü are both "great"), so one alone counts only beside a common sound change."""
    shared = len(english & entry.english)
    return word in entry.turkish or shared > 1 or (shared == 1 and cost <= ONE_ENGLISH_WORD)


@functools.lru_cache(maxsize=2)
def _lexicon_of(path: str) -> Lexicon | None:
    try:
        return Lexicon(sqlite3.connect(f"file:{path}?mode=ro", uri=True, check_same_thread=False))
    except sqlite3.Error:
        return None


def lexicon() -> Lexicon | None:
    """The old dictionaries of this corpus, read once per process (a second or two, about 50 MB); None without a corpus."""
    from kamcorpus import config
    path = config.corpus_db()
    return _lexicon_of(str(path)) if path.exists() else None


# ---------------------------------------------------------------- ranking

BEAM = 150
LISTED = 3.0                # taken off the cost of the sound changes when an old dictionary has the form,
NAMES = (0.0, 2.0, 4.0, 5.0)        # and again when it gives the modern word as its meaning (see names())

# A form that no old dictionary connects with the modern word is suggested only if its sound changes are common: the sum of
# their costs must stay under a limit, which is higher for long forms, because these are seldom another word by chance.
LIMIT_NO_MEANING = 1.0      # a dictionary has the form, and no meaning is at hand to compare
LIMIT_OTHER_MEANING = 0.0   # a dictionary has the form with another meaning (butur- beside oturmak)
LIMIT_UNLISTED = 1.5        # no dictionary has it
LIMIT_BESIDE = -1.0         # any of these, when another form is connected by its meaning
MOST_UNLISTED = 3           # at most so many forms that no dictionary has
LIMIT = 0.0                 # no form is suggested with a final score above this
PER_LETTER = 2.0            # added for each letter after the fourth (LIMIT_BESIDE: half of it)
ONE_ENGLISH_WORD = 2.0      # highest cost of the sound changes when one English word is all that joins the meanings


class Suggestion(NamedTuple):
    form: str                       # a verb stem ends in "-"
    score: float                    # lower is better
    rules: tuple[str, ...]          # the sound changes behind it, from left to right, "old > new"
    records: tuple[str, ...]        # dictionary records that list the form, those with the meaning first
    meaning: str                    # what the first of them says it means, in a few words
    named: bool                     # a record surely gives the modern word, or its meaning, for the form


def infinitive(stem: str) -> str:
    last = next((c for c in reversed(stem) if c in V), "a")
    return stem + ("mek" if last in FRONT else "mak")


def split_word(word: str) -> tuple[str, bool]:
    w = word.strip().lower()
    if w.endswith("-"):
        return w[:-1], True
    return (w[:-3], True) if re.search("m[ae]k$", w) and len(w) > 4 else (w, False)


def suggest(word: str, limit: int = 10, lex: Lexicon | None = None) -> list[Suggestion]:
    """The likeliest older written forms of a modern Turkish word (verbs as infinitives: gelmek), best first, at most `limit`.
    The modern spelling itself is not listed. An empty list means that no form is likely enough."""
    stem, verb = split_word(word)
    kinds = lex.kinds(word.strip().lower()) if lex and verb and not word.strip().endswith("-") else set()
    if "noun" not in kinds:
        return _suggest(stem, verb, limit, lex)
    out = _suggest(word.strip().lower(), False, limit, lex)         # damak, ekmek: a noun that looks like an infinitive
    if "verb" in kinds:                                             # yemek is both
        out = sorted([s for s in out if s.records] + _suggest(stem, True, limit, lex), key=lambda s: s.score)[:limit]
    return out


def _suggest(stem: str, verb: bool, limit: int, lex: Lexicon | None) -> list[Suggestion]:
    stem = stem.translate(str.maketrans("âîû", "aiu"))
    if not re.fullmatch("[a-zçğıöşü]{2,}", stem):
        return []
    plain = infinitive(stem) if verb else stem
    me, english = bones(stem), lex.english(plain) if lex else frozenset()
    seen, out = {me}, []
    for c, form, used in derive(stem, verb, beam=BEAM):             # cheapest first, so the first of each spelling counts
        key = bones(form)
        if key in seen or len(form) < 2:
            continue
        seen.add(key)
        found = sorted(((names(e, plain, english), e) for e in lex.get(form, verb)), key=lambda x: -x[0]) if lex else []
        level = found[0][0] if found else 0
        found.sort(key=lambda x: (not surely(x[1], plain, english, c), -x[0]))
        longer = max(0, len(key) - 4)
        if not level:
            limit_ = (LIMIT_UNLISTED if not found else
                      LIMIT_OTHER_MEANING if any(e.turkish or e.english for _, e in found) else LIMIT_NO_MEANING)
            if c > limit_ + PER_LETTER * longer or (len(key) < 3 and c > 0):
                continue
        score = c - (LISTED if found else 0) - NAMES[level]
        if score <= (LIMIT if level else 99):
            out.append((score, form, used, found, level, c, longer))
    if any(x[4] for x in out):
        out = [x for x in out if x[4] or x[5] <= LIMIT_BESIDE + PER_LETTER / 2 * x[6]]
    out.sort(key=lambda x: (x[0], x[1]))
    unlisted = [x for x in out if not x[3]][MOST_UNLISTED:]
    return [Suggestion(form + ("-" if verb else ""), round(score, 2), tuple(RULES[n].name for n in used),
                       tuple(dict.fromkeys(e.record_id for _, e in found))[:3],
                       ", ".join(found[0][1].turkish[:3] or sorted(found[0][1].english)[:3]) if found else "",
                       bool(found) and surely(found[0][1], plain, english, c))
            for score, form, used, found, _, c, _ in [x for x in out if x not in unlisted][:limit]]


# Endings of the old texts, by what the stem ends in; A = a/e, I = ı/i, U = u/ü by vowel harmony. Forms with them are searched
# as whole words, which finds what a search by the beginning of the word would, without the other words that begin so.
VERB_ENDINGS = {
    "consonant": "dI tI dIm tIm dImIz tImIz dIlAr tIlAr Ip Up Ur Ar mIş mAk gAy sA AlIm IŋlAr mAz mAdI gAlI gUçI gIl sAr",
    "vowel": "dI dIm dImIz dIlAr p r yUr yU mIş mAk gAy sA yIn mAz mAdI gAlI gUçI gIl sAr",
}
NOUN_ENDINGS = {
    "consonant": "kA gA tIn dIn nI nIŋ IntA IŋA tA dA dAn I In Im Iŋ lAr lArI ImIz",
    "vowel": "kA gA tIn dIn nI nIŋ sIntA sIŋA tA dA dAn sI sIn lAr lArI mIz",
}
OLD_ENDINGS = 8             # a noun of three letters takes only the first so many: with the others it is too often another word


def written_forms(form: str) -> list[str]:
    """A suggested form as the old texts may write it, the bare form first; a verb stem only with its endings."""
    stem, verb = form.rstrip("-"), form.endswith("-")
    endings = (VERB_ENDINGS if verb else NOUN_ENDINGS)["vowel" if stem[-1] in V else "consonant"].split()
    if not verb:
        endings = endings[:0 if len(stem) < 3 else OLD_ENDINGS if len(stem) == 3 else None]
    return ([] if verb else [stem]) + list(dict.fromkeys(stem + _fill(e, stem) for e in endings))


def search_terms(suggestions: list[Suggestion]) -> list[str]:
    """The words to search for the suggestions, each whole (never as a prefix)."""
    return list(dict.fromkeys(t for s in suggestions for t in written_forms(s.form)))


def main() -> None:
    for word in sys.argv[1:]:
        print(word)
        for s in suggest(word, lex=lexicon()):
            print(f"  {s.form:14} {s.score:6.2f}  {', '.join(s.rules) or '-'}  {'= ' if s.named else ''}{' '.join(s.records)}")


if __name__ == "__main__":
    main()
