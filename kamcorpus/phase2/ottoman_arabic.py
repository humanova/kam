"""Latin -> Ottoman Arabic query helper and Arabic-script Unicode twin expansion.

Bridges Modern Turkish Latin queries to pure Arabic-script Ottoman chronicles and
dictionaries (`Evliyâ Çelebi`, `Peçevî`, `Râşid`, `Naîmâ`, `İkdâm`, `Tercümân-ı Hakîkat`,
`Meninski`, `Zenker`, `Redhouse`, `Pavet`, `Budagov`) using:
  1. ~14,000 attested Modern Turkish -> Ottoman Turkish spellings extracted from `kaikki` and, for Western loans,
     from the dictionaries of 1873-1924 (`corpus/derived/ottoman_arabic_lexicon.json`).
  2. Arabic/Persian `ك/ي` <-> `ک/ی` Unicode twin expansion so SQLite FTS5 `unicode61`
     matches both Arabic-keyboard and Persian/Ottoman-OCR codepoints.
  3. The same word without vowel marks and tatweel (غَضَب, غـضب -> غضب): the index cuts a word at every mark, so
     a pointed query finds plain text only in this form.
"""
from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path
from typing import Any

LEXICON_DEFAULT_PATH = Path(__file__).resolve().parent.parent.parent / "corpus" / "derived" / "ottoman_arabic_lexicon.json"

_AR_RE = re.compile(r"[\u0600-\u06FF]")
_LATIN_WORD_RE = re.compile(r"^[A-Za-zÀ-ɏİıÇçĞğÖöŞşÜüâîû'-]{2,40}$")
_TO_PERSIAN_OTA = str.maketrans({"ك": "ک", "ي": "ی", "ى": "ی"})
_TO_ARABIC_STD = str.maketrans({"ک": "ك", "ی": "ي"})

# Vowel marks, superscript alef, tatweel, zero-width non-joiner. Hamza and madda (U+0653-0655) are letters once composed (NFC).
_POINTING = re.compile("[\u064b-\u0652\u0656-\u065f\u0670\u0640\u200c]")

_LEX_CACHE: dict[str, Any] = {"path": None, "mtime": None, "data": None}


def load_lexicon(path: Path | None = None) -> dict[str, list[str]]:
    p = path or LEXICON_DEFAULT_PATH
    if not p.exists():
        return {}
    mtime = p.stat().st_mtime
    if _LEX_CACHE["path"] == p and _LEX_CACHE["mtime"] == mtime and _LEX_CACHE["data"] is not None:
        return _LEX_CACHE["data"]
    data = json.loads(p.read_text(encoding="utf-8"))
    _LEX_CACHE["path"] = p
    _LEX_CACHE["mtime"] = mtime
    _LEX_CACHE["data"] = data
    return data


def _tr_lower(word: str) -> str:
    return (word or "").strip().replace("İ", "i").replace("I", "ı").lower()


def without_pointing(form: str) -> str:
    """An Arabic-script word as ordinary texts print it: no vowel marks, no tatweel."""
    return _POINTING.sub("", unicodedata.normalize("NFC", form or ""))


def arabic_script_twins(form: str) -> list[str]:
    """Return deduplicated Unicode twins (`ک/ی` Persian/Ottoman vs `ك/ي` Arabic) for an Arabic-script token, a pointed one also without its marks."""
    s = (form or "").strip()
    if not s or not _AR_RE.search(s):
        return []
    out: list[str] = []
    for base in (s, without_pointing(s)):
        ota = base.translate(_TO_PERSIAN_OTA)
        for cand in (base, ota, ota.translate(_TO_ARABIC_STD)):
            if cand and cand not in out:
                out.append(cand)
    return out


def expand_arabic_script_terms(terms: list[str]) -> list[str]:
    """Expand any Arabic-script search terms with their `ک/ی` <-> `ك/ي` twins (zero false positives)."""
    existing = {t.strip() for t in terms if t and t.strip()}
    extras: list[str] = []
    for t in terms:
        raw = (t or "").strip()
        if not raw or not _AR_RE.search(raw):
            continue
        prefix = "=" if raw.startswith("=") else ""
        suffix = "*" if raw.endswith("*") else ""
        core = raw.lstrip("=").rstrip("*")
        for twin in arabic_script_twins(core):
            if prefix and _POINTING.search(core) and not _POINTING.search(twin):
                continue                                             # "=" asks for these very marks
            cand = f"{prefix}{twin}{suffix}"
            if cand not in existing and cand not in extras:
                extras.append(cand)
    return extras


# What each Ottoman letter can stand for in modern spelling; و and ی also write the old suffix vowels (قپالو kapalı, طوغی doğu) ("" = silent there). ک is also the nasal kef (دکز deniz).
_ANY_VOWEL = tuple("aeıioöuü")
_READS: dict[str, tuple[str, ...]] = {
    "آ": ("a", "e"), "ا": (*_ANY_VOWEL, ""), "ب": ("b", "p"), "پ": ("p", "b"), "ت": ("t", "d"), "ث": ("s",), "ج": ("c", "ç", "j"), "چ": ("ç", "c", "ş"),
    "ح": ("h",), "خ": ("h", "k"), "د": ("d", "t"), "ذ": ("z", "d"), "ر": ("r",), "ز": ("z", "s"), "ژ": ("j",), "س": ("s", "z"), "ش": ("ş",),
    "ص": ("s", "z"), "ض": ("z", "d"), "ط": ("t", "d"), "ظ": ("z",), "ع": ("", *_ANY_VOWEL), "غ": ("ğ", "g", "v"), "ف": ("f", "v"), "ق": ("k", "g", "ğ"),
    "ک": ("k", "g", "ğ", "n", "y", "v"), "گ": ("g", "ğ", "k", "y", "v"), "ڭ": ("n",), "ݣ": ("n",), "ل": ("l",), "م": ("m",), "ن": ("n", "m"),
    "و": ("v", "o", "ö", "u", "ü", "ı", "i"), "ه": ("h", "e", "a", ""), "ة": ("e", "a", "t"), "ی": ("y", "i", "ı", "e", "a", "u", "ü"),
    "ئ": ("", "y", "i", "ı", "e"), "ؤ": ("", "u", "ü", "ö", "v"), "ء": ("",),
}
_LETTER_FOLD = str.maketrans({"ك": "ک", "ي": "ی", "ى": "ی", "أ": "ا", "إ": "ا", "ٱ": "ا", "ہ": "ه", "ە": "ه", "ھ": "ه", "ۀ": "ه", "ے": "ی", "ں": "ن", "ۃ": "ة"})
_LATIN_PLAIN = str.maketrans({"â": "a", "î": "i", "û": "u"})


def unwritten_vowels(latin: str, arabic: str) -> int | None:
    """How many vowels of the modern word `latin` the Ottoman spelling `arabic` leaves out; None if it cannot spell the word.

    Every Arabic letter must stand for something in the word and every consonant of the word must be written. Vowels inside a word
    may be missing; a final vowel never is, which is what tells تعريف (tarif) from tarife."""
    word = _tr_lower(latin).translate(_LATIN_PLAIN)
    letters = re.sub("[\u064b-\u065f\u0670\u0640\u200c]", "", arabic or "").translate(_LETTER_FOLD)
    if letters.endswith("ا") and word.endswith(("en", "an")):          # the adverb ending: ذاتا zaten, تقریبا takriben
        word, letters = word[:-2], letters[:-1]
        letters = letters[:-1] + "ت" if letters.endswith("ة") else letters
    if not word or not letters or any(c not in _READS for c in letters):
        return None
    # best[j]: fewest unwritten vowels with which the letters so far spell word[:j]
    n, no = len(word), 99

    def skip(best: list[int]) -> list[int]:
        for j in range(1, n + 1):
            if word[j - 1] in _ANY_VOWEL and j < n:
                best[j] = min(best[j], best[j - 1] + 1)
            elif j > 1 and word[j - 1] == word[j - 2]:                 # a doubled consonant is written once
                best[j] = min(best[j], best[j - 1])
        return best

    best = skip([0] + [no] * n)
    for c in letters:
        step = [no] * (n + 1)
        for j in range(n + 1):
            for r in _READS[c]:
                if not r:
                    step[j] = min(step[j], best[j])
                elif j and word[j - 1] == r:
                    step[j] = min(step[j], best[j - 1])
        best = skip(step)
    return best[n] if best[n] <= n else None


def spelling_fits(latin: str, arabic: str) -> bool:
    """Can `arabic` be the Ottoman spelling of the modern word `latin`?"""
    return unwritten_vowels(latin, arabic) is not None


_SKELETON = str.maketrans({
    **dict.fromkeys("bpبپ", "P"), **dict.fromkeys("tdتدط", "T"), **dict.fromkeys("szثسصزذضظ", "S"), **dict.fromkeys("kgğقکگغ", "K"),
    **dict.fromkeys("cçjجچژ", "C"), "ş": "Ş", "ش": "Ş", "f": "F", "ف": "F", "l": "L", "ل": "L", "m": "M", "م": "M", "n": "N", "ن": "N", "r": "R", "ر": "R",
})


def consonant_key(word: str) -> str:
    """The consonants of a Latin or Arabic-script word as classes (b/p, t/d ...). Words that fit usually share it, so it finds
    candidates for spelling_fits() without trying every pair."""
    s = re.sub("[\u064b-\u065f\u0670\u0640\u200c]", "", _tr_lower(word)).translate(_LETTER_FOLD).translate(_SKELETON)
    return re.sub(r"(.)\1+", r"\1", re.sub("[^PTSKCŞFLMNR]", "", s))


def attested_ottoman_forms(term: str, *, max_forms: int = 4, path: Path | None = None) -> list[str]:
    """Look up attested Ottoman Turkish Arabic-script spellings for a Modern Turkish lemma."""
    raw = (term or "").strip().lstrip("=").rstrip("*")
    if not raw or not _LATIN_WORD_RE.match(raw):
        return []
    key = _tr_lower(raw)
    lex = load_lexicon(path)
    return list(lex.get(key, ())[:max_forms])


def ottoman_arabic_search_variants(
    terms: list[str],
    *,
    max_per_term: int = 3,
    include_twins: bool = True,
    path: Path | None = None,
) -> list[str]:
    """Return bounded Ottoman Arabic search variants for Latin Turkish terms (from attested lexicon)."""
    out: list[str] = []
    seen: set[str] = set()
    for t in terms:
        raw = (t or "").strip()
        if not raw or _AR_RE.search(raw) or " " in raw:
            continue
        forms = attested_ottoman_forms(raw, max_forms=max_per_term, path=path)
        for f in forms:
            cands = arabic_script_twins(f) if include_twins else [f]
            for c in cands:
                if c not in seen:
                    seen.add(c)
                    out.append(c)
    return out


def build_ottoman_arabic_hint(terms: list[str], *, path: Path | None = None) -> dict[str, list[str]]:
    """Build compact `{lemma: [ottoman_arabic_forms]}` hint for Latin Turkish queries."""
    hints: dict[str, list[str]] = {}
    for t in terms:
        raw = (t or "").strip().lstrip("=").rstrip("*")
        if not raw or _AR_RE.search(raw) or " " in raw:
            continue
        forms = attested_ottoman_forms(raw, max_forms=4, path=path)
        if forms:
            hints[raw] = forms
    return hints
