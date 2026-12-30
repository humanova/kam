"""Notes agents leave with a word's origin: some tell a reader what is not known, others are about the work itself.

A word page prints the first kind. Agents see both, in the word's data and in the agent view."""
from __future__ import annotations

import re

WORKING_NOTE = "working_note"

# search, scans and record keeping: nothing of this is about the word
_ABOUT_THE_WORK = re.compile(
    r"\bocr\b|\bKam(?:[’'][a-zçğıöşü]+)?\b(?! ağac)|\bcorpus\b|\bkorpus|\bderlem(?:de|in|i|imiz|den|e|deki)?\b|\bindeks|\bindex|\bdizinlen|\bsorgu|\bquer(?:y|ies)\b"
    r"|\bhomogra(?:f|ph)|\beş ?yazım|\btuza[kğ]|\btraps?\b|\bfiltre|\bfilter|\bayıkla|\belen(?:di|miş|meli|ir)|\bfalse (?:hit|positive|match)|\bnoise\b|\bgürültü"
    r"|\b(?:search|raw|automatic|machine|unreviewed|token|string) (?:hits?|match(?:es)?|results?|lines?)\b|\bhits?\b|\barama (?:sonu|isabet)|\bisabet|\beşleşme"
    r"|\bmisread|\byanlış oku|\btarama(?:da|dan|sı|ları|larda)?\b|\bscan(?:s|ned|ning)?\b|\bsayfa taran|\blemma|\bmadde başı|\bword page|\bsözcük sayfa|\bkelime sayfa"
    r"|\b(?:record|line|page)[_ ]?ids?\b|\bkayıt (?:no|numara|kimli)|\bagents?\b(?! noun)|\bajan(?:lar|ın)?\b|\breviewers?\b|\bdenetçi"
    r"|\bshould be (?:checked|verified|searched|re-?read|added|excluded|separated|curated)|\bneeds? (?:to be )?(?:check|verif|review|search|curat|a new|more search)"
    r"|\b(?:aranmalı|denetlenmeli|doğrulanmalı|taranmalı|ayrılmalı|eklenmeli|kontrol edilmeli|bakılmalı|incelenmeli)\w*|\bnot (?:yet )?(?:searched|checked|indexed|ingested|curated)"
    r"|\bhenüz (?:aranma|taranma|denetlenme|eklenme|incelenme)|\w+:\w+:\w+|\bbucket\b|\botomatik\b|\bautomatic|\baday (?:kayıt|satır)|\bcandidate (?:line|record|hit)|\byenileme sonrası|\bzaman çizelge|\btimeline|\beklenebilir|\b(?:could|can|may) be added|\byüzeyde\b|\bsurfaced?\b|\bmetadata|\büst ?veri",
    re.I,
)


def for_readers(note: dict) -> bool:
    """Whether a note belongs on the word's page."""
    if str(note.get("kind") or "") == WORKING_NOTE:
        return False
    return not any(_ABOUT_THE_WORK.search(str(note.get(lang) or "")) for lang in ("tr", "en"))
