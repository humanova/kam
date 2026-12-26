"""Etymology-blind mode for the research tools (set KAM_BLIND=1).

In the blind step of the origin experiment (corpus/eval/briefs/BLIND.md) an agent must reconstruct a word's
origin from primary evidence only: attestations, bilingual glosses, donor-language dictionaries, historical
dictionaries and sound rules. It must not see what the etymological authorities conclude about that word.

With KAM_BLIND=1:
  - search, timeline and dossier drop records of the authority sources (HIDDEN_SOURCES, HIDDEN_WORKS, thesis
    study pages), and hits found only in an `etymology` field;
  - dossier shows no stated etymologies, no etymology fields, and strips "descendants" lines (which state
    borrowings into Turkic) from donor-dictionary entries;
  - the change index shows only general rule statements, never statements about the word, and none from the
    hidden sources.

What stays visible, and why. Historical and donor dictionaries (Meninski, Redhouse, Kâmûs, Lehce-i ʿOsmânî,
Steingass, Lane, LSJ …) and medieval testimony (Kāšγarī's "this is Persian", Ebū Ḥayyān's "Turkicised from
Arabic") are evidence of their time, not modern etymological conclusions. Their language labels may be cited, as
evidence.
"""
from __future__ import annotations

import os
import re

HIDDEN_SOURCES = {
    "tietze_tettl", "clauson_edpt", "edpt_index", "doerfer_tmen", "kaikki", "wiktionary_refs", "savelyevturkic",
    "ronatas_szeged", "ronatas_real", "kahane_tietze",
}
HIDDEN_WORKS = {"archiveorg:etymologischesw00vmuoft"}       # Vámbéry's Etymologisches Wörterbuch (1878)
HIDDEN_UNITS = {"study_page"}                              # thesis glossaries label origins (Ar., Far.)
_DESC = re.compile(r"(?im)^.*\b(descendants?|borrowed\s+(?:in|into)|→|turkish|ottoman|turkic|azerbaijani|uzbek|"
                   r"kazakh|tatar|turkmen|türkçe|osmanlıca)\b.*$")


def active() -> bool:
    return os.environ.get("KAM_BLIND") == "1"


def hidden(source_id, work_id=None, unit_type=None) -> bool:
    return active() and (source_id in HIDDEN_SOURCES or (work_id or "") in HIDDEN_WORKS
                         or (unit_type or "") in HIDDEN_UNITS)


def strip_descendants(text: str) -> str:
    return _DESC.sub("[…]", text or "") if active() else text


NOTE = ("BLIND MODE: authority sources (Tietze, Clauson, TMEN, Kaikki, Róna-Tas, Vámbéry EtWb, thesis study pages) "
        "and all etymology fields are hidden.")
