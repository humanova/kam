"""The entry of one word on a page of a printed dictionary.

A page read by machine holds dozens of entries. `own_entry` finds where the entry of a word begins and where the next one
starts, so that a word page never shows the neighbours, nor a passage that only happens to mention the word."""
from __future__ import annotations

import functools
import re
import sqlite3
from typing import Callable, Iterable

from kamcorpus.phase2.search import skeleton

MAX_ENTRY = 300
MIN_KNOWN_LINES = 8            # a spelling found on fewer lines of the whole corpus is taken for a misreading
MIN_LEGIBLE = 0.5
MAX_CRUMBS = 0.55

# Dictionaries by their short name on word pages.
ARABIC_FIRST = {"Meninski", "Zenker", "Redhouse", "Barbier de Meynard", "Vámbéry (1867)", "Pavet de Courteille", "Budagov", "Leiden Kıpçak Sözlüğü"}
OLD_SPELLINGS = {"Clauson", "Kâşgarî (DLT)", "Kâşgarî (DLT Dizini)", "Räsänen VEWT", "Kıpçak Türkçesi Sözlüğü", "Codex Cumanicus (Grønbech)", "Boeschoten",
                 "Bahşayiş Lûgati", "Leiden Kıpçak Sözlüğü", "İbn Mühennâ Lûgati", "ed-Dürretü'l-Mudiyye", "Yeni Tarama Sözlüğü", "Tarama Sözlüğü"}
INTO_TURKISH = {"Hindoglu", "Meninski Complementum", "Redhouse (1861)", "Lugat-i Tıbbiye (1873)"}      # their headwords are French, Latin or English
CAPITAL_HEADS = {"Meydan Larousse (1969)", "Meydan Larousse Ek 1 (1976)", "Meydan Larousse Ek 2 (1985)", "Büyük Larousse (1986)",
                 "Hayat Büyük Türk Sözlüğü (1969)", "Gövsa Ansiklopedi (1947)", "Koçu, İstanbul Ansiklopedisi"}
ONLY_SEPARATE = {"Yeni Tarama Sözlüğü", "Sevortyan ESTJa", "Räsänen VEWT"}      # whole pages of these were read too poorly; only entries stored one by one are used
SPELLING_LISTS = {"İmlâ Lûgatı (1928)", "İmlâ Kılavuzu (1941)"}
_STOP = {      # what ends an entry's text: the source marks and page numbers that follow the meaning
    "Kıpçak Türkçesi Sözlüğü": re.compile(r"\s\((?=[A-ZİĞÜŞÇÖ]{2,3}[,.)])"),
    "Bahşayiş Lûgati": re.compile(r",?\s\d+[ab]\b"),
    "ed-Dürretü'l-Mudiyye": re.compile(r"\n\w\. |\n\["),
}

_ARABIC = re.compile(r"[\u0600-\u06ff\ufb50-\ufdff\ufe70-\ufeff]+")
_MARKS = re.compile(r"[\u064b-\u065f\u0670\u0640\u200e\u200f]")
_LETTERS = re.compile(r"[^\W\d_]+")
_WORD = re.compile(r"[^\W\d_]{3,}")
_HYPHEN = re.compile(r"(?<=\w)(?:[-¬][ \t]*\n[ \t]*|\u00ad\s*)(?=[a-zçğıöşüâîû])")
_BROKEN = re.compile(r"(?<=[a-zçğıöşüâîû]{2})- (?=[a-zçğıöşüâîû]{2})")
_ROMAN = re.compile(r"[IVXLC]+\Z")
_ABBR = r"(?:i|is|s|sf|sm|f|fi|a|ad|adj|adv|n|v|vn|va|z|zf|e|ed|b|c|k|T|P|A|Ar|Far|Fr|It|İt|Yun|Rum|Osm|Tü|sub|subst|verb)"
# what stands right after a headword: a bracket, a colon, a number, the word class or the origin; a capital is a weaker sign
_AFTER = re.compile(rf"\s*(?:[(\[{{/|:;,=—–]|-\s|\.\s|{_ABBR}\s?[.,])")
_AFTER_WEAK = re.compile(r"\s*[A-ZÇĞİÖŞÜ\d]")
_PAGE_HEAD = re.compile(r"\W*\d{2,4}\W*(?:[A-ZÇĞİÖŞÜ]|\Z)")          # "Giydirmek 138 Gıbta": the top of the page
_AFTER_INLINE = re.compile(rf"\s*(?:[(\[{{/|:=—–]|-\s|{_ABBR}\s?\.|,\s*(?:-|{_ABBR}\s?\.))")
_LEAD = re.compile(r"[\s*•°†+|~'\"“”.,؟،]*(?:[TPAF]\.\s*)?")
_ENTRY_AR = re.compile(r"[\s(﴿*]*([\u0621-\u06d3]{2,})\s*[\[{(:﴾]")
_COLON_HEAD = re.compile(r"\W*(?:\w+\s+){0,3}\w+\s*:")
_FOREIGN_HEAD = re.compile(r"[A-ZÀ-Ý][\w’'-]{2,}\s*[,.]")
_INDEX_ENTRY = re.compile(r"\S+\s+(?:см\.|(?:bkz?|krş)\..{0,45}\Z)")


def plain_arabic(text: str) -> str:
    t = _MARKS.sub("", text)
    return t.replace("ى", "ی").replace("ي", "ی").replace("ك", "ک").replace("ڭ", "ک").replace("ة", "ه").replace("أ", "ا").replace("إ", "ا")


def _keys(word: str) -> set[str]:
    s = skeleton(word)
    return {s} | ({s[:-3]} if len(s) > 4 and s.endswith(("mak", "mek")) else set())


def _is_word(printed: str, after: str, word: str) -> bool:
    """Whether a printed headword is this word. The search form of a word drops its dots and hooks; here a letter may have lost
    them (old readers and bad scans leave them out) but not gained them: şüre is not süre. A verb is also printed as its stem,
    with a hyphen or an equals sign, and a stem printed so is not a noun.
    ş and ç are never confused with s and c: that would give another word."""
    h, s = skeleton(printed), skeleton(word)
    stem = after[:1] in ("-", "=") and not after[1:2].isalpha()
    if h == s:
        if stem and not s.endswith(("mak", "mek")):
            return False
    elif not (stem and h in _keys(word)):
        return False
    p, w = _dots(printed), _dots(word)
    return all(p[c] <= w[c] for c in "öü") and all(p[c] == w[c] for c in "şç")


def _dots(word: str) -> dict[str, int]:
    w = word.lower().replace("š", "ş").replace("ś", "ş").replace("č", "ç").replace("ǖ", "ü").replace("ȫ", "ö")
    return {c: w.count(c) for c in "şçöü"}


@functools.lru_cache(maxsize=4096)
def _initial(letter: str) -> str:
    return skeleton(letter)[:1]


def _spots(text: str, initials: set[str]) -> list[tuple[int, bool, str, str, str, str]]:
    """Places where an entry can begin; only first words with one of the wanted initials are folded.
    Each is (offset, whether a line begins there, the first word folded, what follows, the line, the first word)."""
    at = {0: True}
    for m in re.finditer(r"\n+", text):
        at[m.end()] = True
    for m in re.finditer(r"(?<!\d)[.!?)/|;»”\]]\s+(?=[*\w])", text):      # "6. Kavramak" is an equivalent, not a headword
        at.setdefault(m.end(), False)
    out = []
    for i, line in sorted(at.items()):
        head = text[i:i + 120].split("\n")[0]
        plain = _ARABIC.sub(lambda m: " " * len(m.group(0)), head)
        m = _LETTERS.match(plain, _LEAD.match(plain).end())
        out.append((i, line, "" if not m else skeleton(m.group(0)) if _initial(m.group(0)[0]) in initials else "—", plain[m.end():] if m else "", head, m.group(0) if m else ""))
    return out


def own_entry(page: str, words: Iterable[str], arabic: Iterable[str] = (), *, arabic_first: bool = False,
              capitals: bool = False, stop: re.Pattern[str] | None = None) -> str | None:
    """The word's own entry on this page, or None where the page has none.

    `words` are its spellings, the first being the modern one. `arabic_first`: the dictionary prints every headword in Arabic
    letters before its reading. `capitals`: headwords are printed in capitals.
    `stop`: where the entries of this dictionary end, if a mark tells."""
    text = _HYPHEN.sub("", page or "")
    words = [w for w in words if may_open(w, text)]
    spots = _spots(text, {skeleton(w)[:1] for w in words}) if words else []
    for word in words:
        s, keys = skeleton(word), _keys(word)
        # a page of an alphabetical list has several headwords that open like the word
        if len(s) < 2 or sum(1 for _, _, h, _, _, _ in spots if h[:2] == s[:2]) < 3:
            continue
        mine = [i for i, x in enumerate(spots) if x[2] in keys and x[3].strip() and not _PAGE_HEAD.match(x[3]) and _is_word(x[5], x[3], word)
                and (not capitals or x[5].isupper())
                and not (arabic_first and not _ARABIC.match(_LEAD.sub("", x[4], count=1)))]
        begin = next((i for i in mine if (_AFTER if spots[i][1] else _AFTER_INLINE).match(spots[i][3])),
                     next((i for i in mine if spots[i][1] and _AFTER_WEAK.match(spots[i][3])), next((i for i in mine if spots[i][1]), None)))
        if begin is not None:
            return _until_next(text, spots, begin, s, keys, stop)
    return _arabic_entry(text, [plain_arabic(a) for a in arabic])


def _until_next(text: str, spots: list, begin: int, s: str, keys: set[str], stop: re.Pattern[str] | None) -> str:
    at, colon, end = spots[begin][0], spots[begin][3].lstrip().startswith(":"), len(text)
    for a, line, h, rest, head, _ in spots[begin + 1:]:
        closed = text[at:a].rstrip()[-1:] in ".;)!?/|»”"
        if (len(h) >= 3 and h not in keys and h[:2] == s[:2] and (_AFTER if line else _AFTER_INLINE).match(rest)
                or line and h not in keys and h[:2] == s[:2] and _AFTER_WEAK.match(rest) and closed
                or closed and len(h) >= 4 and h > s and h[:3] == s[:3] and not any(h.startswith(k) for k in keys)
                or line and closed and _ARABIC.match(head.lstrip("*—- "))
                or line and colon and _COLON_HEAD.match(head)):
            end = a
            break
    out = text[at:end].strip()
    if stop and (m := stop.search(out, len(s))):
        out = out[:m.start()].rstrip(" ,;(")
    return out


def _arabic_entry(text: str, forms: list[str]) -> str | None:
    """For dictionaries whose headwords are printed in Arabic letters only. Short spellings fit too many words."""
    forms = [f for f in forms if len(f) >= 4]
    if not forms:
        return None
    lines = [ln.strip() for ln in text.split("\n") if ln.strip()]
    for i, ln in enumerate(lines):
        m = _ENTRY_AR.match(_MARKS.sub("", ln))
        if not m or plain_arabic(m.group(1)) not in forms:
            continue
        out = [ln]
        for nxt in lines[i + 1:]:
            if _ENTRY_AR.match(_MARKS.sub("", nxt)):
                break
            out.append(nxt)
        return "\n".join(out)
    return None


def translating_entry(page: str, word: str) -> str | None:
    """In a dictionary from another language into Turkish: the short entry that gives the word as its translation."""
    s, block = skeleton(word), []
    for ln in [*_HYPHEN.sub("", page or "").split("\n"), "Zzz,"]:
        if _FOREIGN_HEAD.match(ln.strip()):
            found = " ".join(block)
            if block and len(found) <= 160 and any(skeleton(w) == s and _is_word(w, "", word) for w in _LETTERS.findall(found)[1:]):
                return found
            block = [ln.strip()]
        elif block and ln.strip():
            block.append(ln.strip())
    return None


@functools.lru_cache(maxsize=256)
def _loose(word: str) -> re.Pattern[str]:
    """The word in any of the spellings a printed page may give it."""
    loose = {"a": "aâāäáà", "e": "eäéèẹėë", "i": "iıîīíìİIï", "ı": "ıiîīIİï", "o": "oôōöóò", "ö": "öoôō", "u": "uûūüúù", "ü": "üuûū", "c": "cçčjdǰ", "ç": "çcčt",
             "g": "gğġɣγq", "ğ": "ğgġɣγ", "k": "kḳqķcg", "h": "hḥḫẖxkq", "s": "sşšśṣ", "ş": "şsšc", "t": "tṭŧd", "d": "dḍḏt", "z": "zẓżźs", "n": "nŋñṇ", "v": "vwfu", "b": "bpv",
             "y": "yjỳı", "j": "jžzg"}
    stem = r"[-\u00ad¬\s]*".join(f"[{loose[c]}]" if c in loose else re.escape(c) for c in word.replace("İ", "i").replace("I", "ı").lower() if c.isalpha())
    return re.compile(rf"{stem}(?![^\W\d_])", re.I)


_OPENING = re.compile(r"(?:\A|\n|[.!?)/|;»”\]]\s)[^\w\n]*(?:[TPAF]\.\s*)?(?:[\u0600-\u06ff][^\n]*)?\Z")


def may_open(word: str, page: str) -> bool:
    """A quick test, wider than `own_entry`: the word stands somewhere at the beginning of a line or a sentence."""
    for m in _loose(word).finditer(page):
        at = m.start()
        if not (at and page[at - 1].isalpha()) and _OPENING.search(page[:at] if at < 50 else "x" + page[at - 50:at]):
            return True
    return False


def read_entry(short_name: str, page: str, words: list[str], arabic: Iterable[str] = (), *, well_read: bool = False) -> str | None:
    """The text a dictionary has under this word, whatever way it is laid out; None where this page has no such entry.

    `well_read`: the page was read again with a model that knows Arabic letters."""
    if short_name in ONLY_SEPARATE:
        return None
    if short_name in INTO_TURKISH:
        return translating_entry(page, words[0])
    old = short_name in OLD_SPELLINGS
    out = own_entry(page, words if old else words[:1], arabic, arabic_first=well_read and short_name in ARABIC_FIRST,
                    capitals=short_name in CAPITAL_HEADS, stop=_STOP.get(short_name))
    # Where two columns were read as one line, words broken at the line's end are still in two pieces; in the older books "gönder-" is a stem
    return out if old or not out else _BROKEN.sub("", out)


def same_letters(printed: str, word: str) -> bool:
    """Whether the headword is printed just as the word is written today, but for capitals and circumflexes."""
    fold = str.maketrans("âîû", "aiu")
    return printed.replace("I", "ı").replace("İ", "i").lower().translate(fold) == word.replace("I", "ı").replace("İ", "i").lower().translate(fold)


def marked(entry: str, words: Iterable[str]) -> bool:
    """Whether a bracket, a colon or the word class follows the headword, as in most dictionaries."""
    head = printed_headword(entry, words)
    return bool(head) and _AFTER_INLINE.match(entry, entry.index(head) + len(head)) is not None


def same_headword(headword: str, words: Iterable[str]) -> bool:
    """Whether an entry with its own headword field is the word's: "korkunç (I)" is, "korkunç bir" is not."""
    bare = re.sub(r"\(.*?\)|\[.*?\]|\d+|[IVX]+\Z", " ", headword)
    for part in re.split(r"[,/]| ~ ", bare):
        found = list(_LETTERS.finditer(part))
        if len(found) == 1 and any(_is_word(found[0].group(0), part[found[0].end():], w) for w in words):
            return True
    return False


def readable(entry: str, word: str, known: Callable[[str], bool]) -> bool:
    return says_something(entry, word) and crumbs(entry) <= MAX_CRUMBS and legible_share(entry, known) >= MIN_LEGIBLE


def printed_headword(entry: str, words: Iterable[str]) -> str | None:
    """The word as the entry spells it."""
    keys = set().union(*map(_keys, words))
    return next((m.group(0) for m in _LETTERS.finditer(entry) if skeleton(m.group(0)) in keys), None)


def listed_spelling(page: str, word: str) -> str | None:
    """How a spelling list prints the word; its other columns are not read as text."""
    for m in _LETTERS.finditer(_HYPHEN.sub("", page or "")):
        if m.group(0).replace("I", "ı").replace("İ", "i").lower() == word.replace("I", "ı").replace("İ", "i").lower():
            return m.group(0)
    return None


def shorten(entry: str, limit: int = MAX_ENTRY) -> tuple[str, bool]:
    """(the entry, at most `limit` characters and ended at a sentence where possible; whether something was left out)."""
    if len(entry) <= limit:
        return entry, False
    cut = entry[:limit]
    ends = [m.end() for m in re.finditer(r"[.;!?](?=\s)", cut) if m.end() > limit * 0.55]
    return (cut[:ends[-1]] if ends else cut.rsplit(" ", 1)[0]).strip(), True


def says_something(entry: str, word: str) -> bool:
    """False for a bare headword and for an index entry that only refers elsewhere or lists page numbers."""
    s = skeleton(word)
    words = [w for w in _WORD.findall(entry) if skeleton(w) != s and not _ROMAN.match(w)]
    return bool(words) and len(re.findall(r"\d+", entry)) <= 2 * len(words) + 2 and not _INDEX_ENTRY.match(entry)


def crumbs(text: str) -> float:
    """Share of the text's pieces that are only one or two characters long: high where the letters were not made out."""
    parts = [p for p in _LETTERS.findall(text)]
    return sum(len(p) <= 2 for p in parts) / len(parts) if len(parts) >= 10 else 0.0


def legible_share(text: str, known: Callable[[str], bool]) -> float:
    """Share of the words of three letters or more that the corpus knows; 1.0 where there are too few to judge."""
    words = _WORD.findall(skeleton(_HYPHEN.sub("", text or "")))
    return sum(map(known, words)) / len(words) if len(words) >= 3 else 1.0


def known_words(con: sqlite3.Connection, table: str) -> Callable[[str], bool]:
    """Whether a spelling (as the search index folds it) stands on enough lines of the corpus to be a real word."""
    @functools.lru_cache(maxsize=200_000)
    def known(word: str) -> bool:
        try:
            return con.execute(f"SELECT 1 FROM {table} WHERE {table} MATCH ? LIMIT 1 OFFSET ?", (f'"{word}"', MIN_KNOWN_LINES - 1)).fetchone() is not None
        except sqlite3.OperationalError:
            return True
    return known
