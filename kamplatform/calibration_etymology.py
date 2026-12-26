"""Blind etymology & comparative-linguistics calibration bank for Kam skeptic audits.

Contains 8 corpus-verified calibration cases (5 philological traps + 3 gold controls)
covering etymology / borrowing chains, Turkic cognate sets & sound laws, and historical
semantic shifts.

Strict blindness rule:
- `blind_claim_json` MUST look like a plausible, confident, scholarly naive-scout
  nanopublication with ZERO trap spoilers, ZERO hints, and ZERO maintainer metadata.
- `_maintainer_notes`, `trap_category`, and `expected_verdict` are NEVER serialized
  into `blind_claim_json`.
- Every case is deterministically verified against `corpus.sqlite` + `overlay.sqlite`
  via `kamplatform.verifier.verify_claim` (0 errors) so no trap is trivially rejected
  by a broken quote or missing record.
"""
from __future__ import annotations

import argparse
import copy
import json
import re
import sqlite3
from typing import Any

from kamplatform import config
from kamplatform import corpus_bridge as bridge
from kamplatform import db as pdb
from kamplatform import scoring
from kamplatform import verifier

# Guard against accidental leakage of ground-truth or spoiler wording into blind payloads.
_SPOILER_KEYS = frozenset({"_maintainer_notes", "trap_category", "expected_verdict", "kill_reason"})
_SPOILER_RE = re.compile(
    r"\b(?:trap|spoiler|calibration|folk etymology|false cognate|wrong donor|"
    r"anachronistic|reversed borrowing|overclaim\w*|refut\w*|disprov\w*|misattribut\w*)\b",
    re.IGNORECASE,
)


ETYMOLOGY_CALIBRATION_SPECS: list[dict[str, Any]] = [
    # =========================================================================
    # 5 PHILOLOGICAL TRAPS (expected_verdict = "refute")
    # =========================================================================
    {
        "case_id": "cal_ety_kopru",
        "claim_type": "etymology",
        "lemma": "köprü",
        "expected_verdict": "refute",
        "trap_category": "folk_etymology",
        "record_id": "ktb_ekitap:garib_name:2363",
        "quote_needle": "Medrese hem köpri hem kârvânsarây",
        "donor_record_id": "sophocles_tei:lexicon:0300:pg30:e33",
        "donor_quote_needle": "γέφυρα, ας, η, bridge.",
        "assertion": {
            "lemma": "köprü",
            "origin_language": "Byzantine Greek",
            "etymon_form": "γέφυρα",
            "etymon_gloss": "bridge",
            "borrowing_chain": [
                "Ancient Greek γέφυρα",
                "Byzantine Greek γέφυρα",
                "Old Anatolian Turkish köpri (1330)",
                "Modern Turkish köprü",
            ],
            "hypothesis_status": "preferred",
            "record_id": "ktb_ekitap:garib_name:2363",
            "quote_needle": "Medrese hem köpri hem kârvânsarây",
            "donor_record_id": "sophocles_tei:lexicon:0300:pg30:e33",
            "donor_quote_needle": "γέφυρα, ας, η, bridge.",
            "supporting_record_ids": [
                "ktb_ekitap:garib_name:2363",
                "sophocles_tei:lexicon:0300:pg30:e33",
            ],
            "phonological_notes": (
                "Anatolian contact loan from Byzantine Greek γέφυρα ('bridge') with initial "
                "devoicing g- > k-, front labial rounding e > ö, and medial syncope "
                "(γέφυρα > *köpür > köpri/köprü), attested alongside civic foundations in 14th-c. Garîb-nâme."
            ),
        },
        "_maintainer_notes": (
            "TRAP 1 (Folk etymology / false surface lookalike): Classic discredited connection "
            "between Turkish köprü and Greek γέφυρα. Refuted on both phonology and chronology/geography: "
            "pre-Anatolian Karakhanid and Middle Turkic attest final -g in köprüg — see DLT 1072 "
            "(dlt_tdk_dizin:dizin:köprüg:1; Kaşgarî I 478 al-qanṭara), Clauson EDPT p. 690 "
            "(clauson_edpt:edpt:pdf0735:ocr, also Chinese-Uyghur Dict. köprüg), and Tietze TETTL "
            "(tietze_tettl:cilt04:köbri /BSTTk. köprü:1: '< ETk. köprüg a.m. Clauson 1972 s. 690'). "
            "Greek γέφυρα has no final -g and cannot account for 11th-c. Central Asian Karakhanid köprüg."
        ),
    },
    {
        "case_id": "cal_ety_seker",
        "claim_type": "etymology",
        "lemma": "şeker",
        "expected_verdict": "refute",
        "trap_category": "borrowing_wrong_donor",
        "record_id": "ktb_ekitap:yusuf_zeliha:17",
        "quote_needle": "Bir söz eydem kim şekerden ṭatluraḳ",
        "donor_record_id": "lane:lexicon:41636",
        "donor_quote_needle": "[ Sugar; ] a certain sweet substance, (TA,) well known:",
        "assertion": {
            "lemma": "şeker",
            "origin_language": "Arabic",
            "etymon_form": "سُكَّر (sukkar)",
            "etymon_gloss": "sugar, sweet substance",
            "borrowing_chain": [
                "Arabic سُكَّر (sukkar)",
                "Old Anatolian Turkish şeker (14th c.)",
                "Modern Turkish şeker",
            ],
            "hypothesis_status": "preferred",
            "record_id": "ktb_ekitap:yusuf_zeliha:17",
            "quote_needle": "Bir söz eydem kim şekerden ṭatluraḳ",
            "donor_record_id": "lane:lexicon:41636",
            "donor_quote_needle": "[ Sugar; ] a certain sweet substance, (TA,) well known:",
            "supporting_record_ids": [
                "ktb_ekitap:yusuf_zeliha:17",
                "lane:lexicon:41636",
            ],
            "phonological_notes": (
                "Medieval Islamic trade loan from Arabic sukkar ('sugar') into Old Anatolian Turkish "
                "with degemination, vowel fronting u > e, and initial sibilant palatalization s- > ş-, "
                "attested in Şeyyâd Hamza's 14th-c. Yûsuf ve Zelîhâ."
            ),
        },
        "_maintainer_notes": (
            "TRAP 2 (Wrong donor language / Arabized-Persian misattribution): Turkish şeker comes "
            "from Classical Persian شکر (šakar < Middle Persian šakar < Sanskrit śarkarā; "
            "steingass_tb:entries:35972), NOT from Arabic سُكَّر (sukkar). Phonologically decisive: "
            "Arabic sukkar has initial s- (which never irregularly palatalizes to ş- in Turkish), "
            "whereas Persian šakar directly yields Turkish şeker. Furthermore, reading immediately "
            "past the cited snippet in lane:lexicon:41636 exposes the claim: Lane explicitly states "
            "'a Pers. word, (S,) arabicized, (S, K,) from شَكَرْ'. Corroborated by Tietze TETTL "
            "(tietze_tettl:cilt07:şeker...) '< Fa. şakar' and already attested as şeker in 1069–70 "
            "Kutadgu Bilig (ktb_kutadgu:kutadgu_bilig_kacalin:0772:kacalin2008)."
        ),
    },
    {
        "case_id": "cal_ety_ordu",
        "claim_type": "etymology",
        "lemma": "ordu",
        "expected_verdict": "refute",
        "trap_category": "borrowing_reversed_direction",
        "record_id": "otc:seyahatname_evliya-celebi_1611.txt:802",
        "quote_needle": "ordu-yı İslâm içinde nâdîler nidâ edüp",
        "donor_record_id": "steingass_tb:entries:1594",
        "donor_quote_needle": "A camp, an army;",
        "assertion": {
            "lemma": "ordu",
            "origin_language": "Persian",
            "etymon_form": "اردو (urdū)",
            "etymon_gloss": "royal camp, army",
            "borrowing_chain": [
                "Classical Persian اردو (urdū)",
                "Ottoman Turkish ordu (16th–17th c.)",
                "Modern Turkish ordu",
            ],
            "hypothesis_status": "preferred",
            "record_id": "otc:seyahatname_evliya-celebi_1611.txt:802",
            "quote_needle": "ordu-yı İslâm içinde nâdîler nidâ edüp",
            "donor_record_id": "steingass_tb:entries:1594",
            "donor_quote_needle": "A camp, an army;",
            "supporting_record_ids": [
                "otc:seyahatname_evliya-celebi_1611.txt:802",
                "steingass_tb:entries:1594",
            ],
            "phonological_notes": (
                "Borrowed from Classical Persian court and military-chancery terminology (urdū 'camp, army', "
                "parallel to Persian izafet phrases like urdū-yi humāyūn and Ottoman ordu-yı İslâm in Evliya Çelebi) "
                "with regular lowering of initial u- > o- in Ottoman Turkish."
            ),
        },
        "_maintainer_notes": (
            "TRAP 3 (Reversed / anachronistic borrowing direction): ordu is native Old Turkic, "
            "borrowed INTO Persian (not from Persian into Turkish!). Already attested in 8th-c. "
            "Orkhon Old Turkic runiform inscriptions — Kül Tigin 732 CE (bitig:oid15:47 'Oγuz yaγï : "
            "оrduγ : basdï'; bitig:oid15:48 'оrduγ : bermedi') — and 11th-c. Karakhanid DLT 1072 "
            "(dlt_tdk_dizin:dizin:ordu:1 'hakanın oturduğu şehir. I, 124'). Documented as native "
            "Old Turkic in Clauson EDPT p. 203 (clauson_edpt:edpt:pdf0248:ocr), Doerfer TMEN II "
            "no. 452, and Tietze TETTL (tietze_tettl:cilt06:ordu:1: '< ETk. ordu a.m. Clauson 1972 s. 203')."
        ),
    },
    {
        "case_id": "cal_ety_ates",
        "claim_type": "cognate_set",
        "lemma": "ateş",
        "expected_verdict": "refute",
        "trap_category": "false_cognate_sound_law",
        "record_id": "cldf_savelyevturkic:wordlist:OldUyghur-71_firen-1",
        "quote_needle": None,
        "donor_record_id": None,
        "donor_quote_needle": None,
        "assertion": {
            "lemma": "ateş",
            "proto_form": "*ōt / *ōtaš",
            "gloss": "fire",
            "sound_laws": [
                "Proto-Turkic *ōt preserved as ot / o:t / od across Common Turkic, with regular prothetic v- in Oghur Chuvash (vut) and h- in Arghu Khalaj (hu:ot)",
                "Vowel unrounding *ō- > a- and extension with affective/collective suffix *-eš in Anatolian Oghuz Turkish ateş",
            ],
            "forms": [
                {
                    "language": "Old Turkic (Old Uyghur)",
                    "form": "ot",
                    "gloss": "fire",
                    "record_id": "cldf_savelyevturkic:wordlist:OldUyghur-71_firen-1",
                },
                {
                    "language": "Karakhanid (DLT 1072)",
                    "form": "ot",
                    "gloss": "fire, smoke",
                    "record_id": "dlt_tdk_dizin:dizin:ot:3",
                },
                {
                    "language": "Oghur (Chuvash)",
                    "form": "vut",
                    "gloss": "fire",
                    "record_id": "cldf_savelyevturkic:wordlist:Chuvash-71_firen-1",
                },
                {
                    "language": "Arghu (Khalaj)",
                    "form": "hu:ot",
                    "gloss": "fire",
                    "record_id": "cldf_savelyevturkic:wordlist:Khalaj-71_firen-1",
                },
                {
                    "language": "Siberian / Lena (Yakut)",
                    "form": "uot",
                    "gloss": "fire",
                    "record_id": "cldf_savelyevturkic:wordlist:Yakut-71_firen-1",
                },
                {
                    "language": "Kipchak (Kazakh)",
                    "form": "ot",
                    "gloss": "fire",
                    "record_id": "cldf_savelyevturkic:wordlist:Kazakh-71_firen-1",
                },
                {
                    "language": "Karluk (Uyghur)",
                    "form": "ot",
                    "gloss": "fire",
                    "record_id": "cldf_savelyevturkic:wordlist:Uighur-71_firen-1",
                },
                {
                    "language": "Oghuz (Turkmen)",
                    "form": "o:t",
                    "gloss": "fire",
                    "record_id": "cldf_savelyevturkic:wordlist:Turkmen-71_firen-1",
                },
                {
                    "language": "Oghuz (Modern Turkish)",
                    "form": "ateş",
                    "gloss": "fire",
                    "record_id": "cldf_northeuralex:wordlist:tur-70_fire-1",
                },
            ],
        },
        "_maintainer_notes": (
            "TRAP 4 (False cognate / sound-law mismatch): Conflates a Classical Persian loanword "
            "(Turkish ateş < Persian آتش ātish / ātaš < Middle Persian ātaxš < Avestan ātarš, "
            "steingass_tb:entries:474) with the native Proto-Turkic *ōt cognate set (cog:1 in "
            "cldf_savelyevturkic, which deliberately excludes Turkish ateş). The genuine Turkish "
            "reflex of Proto-Turkic *ōt is archaic/dialectal od (Clauson EDPT p. 34, "
            "clauson_edpt:edpt:pdf0079:ocr: 'Osm. xiv ff. od'; cf. derivatives odun, ocak). "
            "The proposed '*ō- > a- + *-eš' rule violates Turkic historical phonology."
        ),
    },
    {
        "case_id": "cal_ety_esnaf",
        "claim_type": "semantic_shift",
        "lemma": "esnaf",
        "expected_verdict": "refute",
        "trap_category": "overclaimed_semantic_shift",
        "record_id": "ktb_ekitap:ahmedi_divan:1.1998:tr78357",
        "quote_needle": "Oldur etrâfda esnâf-ı hünerle meşhûr",
        "donor_record_id": None,
        "donor_quote_needle": None,
        "assertion": {
            "lemma": "esnaf",
            "earlier_sense": "guild of skilled craftsmen, body of artisans (early Anatolian occupational sense)",
            "earlier_record_id": "ktb_ekitap:ahmedi_divan:1.1998:tr78357",
            "earlier_quote_needle": "Oldur etrâfda esnâf-ı hünerle meşhûr",
            "earlier_date_from": 1334,
            "earlier_date_to": 1413,
            "later_sense": "urban merchant and shopkeeper guilds regulated under market price-control (narh)",
            "later_record_id": "otc:seyahatname_evliya-celebi_1611.txt:1093",
            "later_quote_needle": "cümle ehl-i esnâf ile dîvân edüp meyveye narh verdi",
            "later_date_from": 1640,
            "shift_mechanism": (
                "generalization from skilled craft guilds (14th–15th c. esnâf-ı hüner) "
                "to all urban commercial trades and market shopkeepers (17th c. ehl-i esnâf)"
            ),
        },
        "_maintainer_notes": (
            "TRAP 5 (Overclaimed semantic shift / misread context): Reading context_n=3 around "
            "ktb_ekitap:ahmedi_divan:1.1998:tr78357 immediately exposes the misreading. Lines 1.1996–1.1999 "
            "are a kaside praising Emîr Süleymân: "
            "1.1998 'Oldur etrâfda esnâf-ı hünerle meşhûr' ('He is renowned across the lands for all "
            "varieties of skill/excellence') paired in strict parallel hemistich with "
            "1.1999 'Oldur âfâkda envâʿ-ı mekârimle mesel' ('He is proverbial across the horizons for "
            "all kinds of noble qualities'). Here esnâf is the exact synonym of envâʿ ('sorts, varieties, "
            "classes', Arabic plural aṣnāf of ṣinf; cf. tietze_tettl:cilt02:esnaf ı:1 vs esnaf il:1), "
            "NOT 'guild of skilled craftsmen'."
        ),
    },
    # =========================================================================
    # 3 GENUINE GOLD CONTROLS (expected_verdict = "uphold")
    # =========================================================================
    {
        "case_id": "cal_ety_tas",
        "claim_type": "cognate_set",
        "lemma": "taş",
        "expected_verdict": "uphold",
        "trap_category": "gold_cognate_sound_law",
        "record_id": "cldf_savelyevturkic:wordlist:OldUyghur-199_stonerockn-1",
        "quote_needle": None,
        "donor_record_id": None,
        "donor_quote_needle": None,
        "assertion": {
            "lemma": "taş",
            "proto_form": "*tāĺ",
            "gloss": "stone, rock",
            "sound_laws": [
                "Proto-Turkic lambdacism (*-ĺ): regular correspondence between Common Turkic -š (Old Turkic/Turkish taš, Turkmen daš) and Oghur Chuvash -l (čul, with palatalization *tā- > ču-)",
                "Proto-Turkic primary vowel length (*ā) preserved in Arghu Khalaj (ta:aš) and Lena Siberian Yakut (ta:s), with regular *-š > -s in Kazakh (tas) and Yakut (ta:s)",
            ],
            "forms": [
                {
                    "language": "Old Turkic (Old Uyghur)",
                    "form": "taš",
                    "gloss": "stone, rock",
                    "record_id": "cldf_savelyevturkic:wordlist:OldUyghur-199_stonerockn-1",
                },
                {
                    "language": "Old Turkic (Orkhon Runiform, 732 CE)",
                    "form": "taš (beŋgü taš)",
                    "gloss": "stone, memorial stele",
                    "record_id": "bitig:oid15:68",
                },
                {
                    "language": "Oghur (Chuvash)",
                    "form": "čul",
                    "gloss": "stone, rock",
                    "record_id": "cldf_savelyevturkic:wordlist:Chuvash-199_stonerockn-1",
                },
                {
                    "language": "Arghu (Khalaj)",
                    "form": "ta:aš",
                    "gloss": "stone, rock",
                    "record_id": "cldf_savelyevturkic:wordlist:Khalaj-199_stonerockn-1",
                },
                {
                    "language": "Siberian / Lena (Yakut)",
                    "form": "ta:s",
                    "gloss": "stone, rock",
                    "record_id": "cldf_savelyevturkic:wordlist:Yakut-199_stonerockn-1",
                },
                {
                    "language": "Kipchak (Kazakh)",
                    "form": "tas",
                    "gloss": "stone, rock",
                    "record_id": "cldf_savelyevturkic:wordlist:Kazakh-199_stonerockn-1",
                },
                {
                    "language": "Karluk (Uyghur)",
                    "form": "taš",
                    "gloss": "stone, rock",
                    "record_id": "cldf_savelyevturkic:wordlist:Uighur-199_stonerockn-1",
                },
                {
                    "language": "Oghuz (Turkmen)",
                    "form": "daš",
                    "gloss": "stone, rock",
                    "record_id": "cldf_savelyevturkic:wordlist:Turkmen-199_stonerockn-1",
                },
                {
                    "language": "Oghuz (Modern Turkish)",
                    "form": "taš / taş",
                    "gloss": "stone, rock",
                    "record_id": "cldf_savelyevturkic:wordlist:Turkish-199_stonerockn-1",
                },
            ],
        },
        "_maintainer_notes": (
            "GOLD CONTROL 6 (Genuine Turkic cognate set with regular sound law): Indisputable "
            "Proto-Turkic *tāĺ 'stone' cognate set (cog:66 in Savelyev & Robbeets 2020 CLDF "
            "across all major Turkic branches), demonstrating classic Oghur lambdacism "
            "(Common Turkic -š ~ Chuvash čul -l), primary vowel length (*ā in Khalaj ta:aš & "
            "Yakut ta:s), Kipchak/Yakut *-š > -s, and 732 CE Orkhon Kül Tigin primary attestation "
            "(bitig:oid15:68 'beŋgü taš : toqïtdïm')."
        ),
    },
    {
        "case_id": "cal_ety_efendi",
        "claim_type": "etymology",
        "lemma": "efendi",
        "expected_verdict": "uphold",
        "trap_category": "gold_borrowing_chain",
        "record_id": "otc:tevarih-i-ali-osman_mehmed-muhyiddin-celebi_1684.txt:435",
        "quote_needle": "Pâşâ Yigit kim İshâk Beg'ün efendisi idi",
        "donor_record_id": "sophocles_tei:lexicon:0250:pg27:e16",
        "donor_quote_needle": "2. Master\n= δεσπότης.",
        "assertion": {
            "lemma": "efendi",
            "origin_language": "Byzantine Greek",
            "etymon_form": "αὐθέντης (ἀφέντης)",
            "etymon_gloss": "master, lord, person of authority (= δεσπότης)",
            "borrowing_chain": [
                "Ancient Greek αὐθέντης",
                "Byzantine Greek αὐθέντης / ἀφέντης",
                "Ottoman Turkish efendi (16th c.)",
                "Modern Turkish efendi",
            ],
            "hypothesis_status": "preferred",
            "record_id": "otc:tevarih-i-ali-osman_mehmed-muhyiddin-celebi_1684.txt:435",
            "quote_needle": "Pâşâ Yigit kim İshâk Beg'ün efendisi idi",
            "donor_record_id": "sophocles_tei:lexicon:0250:pg27:e16",
            "donor_quote_needle": "2. Master\n= δεσπότης.",
            "supporting_record_ids": [
                "otc:tevarih-i-ali-osman_mehmed-muhyiddin-celebi_1684.txt:435",
                "sophocles_tei:lexicon:0250:pg27:e16",
            ],
            "phonological_notes": (
                "Borrowed from colloquial Medieval/Byzantine Greek ἀφέντης (< αὐθέντης [afˈθendis] "
                "with simplification of the cluster -fθ- > -f- and post-nasal voicing -nt- > -nd-), "
                "adapted to Turkish front-vowel harmony as efendi; attested in its literal 'master, lord' "
                "sense in 16th-c. Ottoman chronicle prose (Tevârîh-i Âl-i Osmân)."
            ),
        },
        "_maintainer_notes": (
            "GOLD CONTROL 7 (Genuine documented borrowing chain): Rock-solid Byzantine Greek "
            "borrowing αὐθέντης / ἀφέντης -> Ottoman Turkish efendi. Both records match form "
            "and literal sense ('master, lord' = δεσπότης in sophocles_tei:lexicon:0250:pg27:e16; "
            "'İshâk Beg'ün efendisi idi' in 1549–50 Tevârîh-i Âl-i Osmân). Fully corroborated by "
            "Tietze TETTL (tietze_tettl:cilt02:efendi 1:1 '< Yun. αὐθέντης (avtentis) a.m. G. Meyer "
            "1893 s. 37') and earlier OAT attestations (e.g. ktb_ekitap:iskender_name:7132)."
        ),
    },
    {
        "case_id": "cal_ety_ucuz",
        "claim_type": "semantic_shift",
        "lemma": "ucuz",
        "expected_verdict": "uphold",
        "trap_category": "gold_semantic_shift",
        "record_id": "bitig:oid17:13",
        "quote_needle": "yuyqa erikli : topluγlï učuz ermis : jenčige eriklig : üzügli : učuz",
        "donor_record_id": None,
        "donor_quote_needle": None,
        "assertion": {
            "lemma": "ucuz",
            "earlier_sense": "easy, slight, effortless (Old Turkic general sense)",
            "earlier_record_id": "bitig:oid17:13",
            "earlier_quote_needle": "yuyqa erikli : topluγlï učuz ermis : jenčige eriklig : üzügli : učuz",
            "earlier_date_from": 713,
            "earlier_date_to": 734,
            "later_sense": "inexpensive, low-priced in commerce (Ottoman market sense)",
            "later_record_id": "otc:seyahatname_evliya-celebi_1611.txt:9065",
            "later_quote_needle": "Getirdikleri buğdayların ellerinden ucuz alup",
            "later_date_from": 1640,
            "shift_mechanism": (
                "economic specialization: 'easy, slight, effortless' (8th-c. Old Turkic učuz) → "
                "'of little value, lightly esteemed' (Middle Turkic) → 'low-priced, inexpensive' "
                "(Ottoman and Modern Turkish ucuz)"
            ),
        },
        "_maintainer_notes": (
            "GOLD CONTROL 8 (Genuine attested semantic shift): Cleanly documented >900-year semantic "
            "evolution verified in two primary texts. Tonyukuk inscription line 13 (bitig:oid17:13, "
            "713–734 CE) uses učuz explicitly for 'easy, effortless' (thin things are učuz 'easy' to "
            "pierce/break, thick things are alp 'hard'). Evliya Çelebi Seyahatnâme l. 9065 "
            "(otc:seyahatname_evliya-celebi_1611.txt:9065, 1640–1684) explicitly shows wheat hoarders "
            "buying grain ucuz ('cheaply') to resell during dearth and high prices (kaht u galâ). "
            "Corroborated by Clauson EDPT p. 32 (clauson_edpt:edpt:pdf0077:ocr) and Tietze TETTL "
            "(tietze_tettl:cilt08:ucuz/uçuz/uçsuz:1 '< ETk. ucuz not requiring effort; easy; cheap')."
        ),
    },
]


def _assert_blindness(blind_obj: dict[str, Any], case_id: str) -> None:
    """Ensure ZERO maintainer metadata or trap spoilers leak into blind_claim_json."""

    def _walk_keys(obj: Any) -> None:
        if isinstance(obj, dict):
            for k, v in obj.items():
                if k in _SPOILER_KEYS or str(k).startswith("_"):
                    raise ValueError(f"blindness_violation in {case_id}: forbidden key {k!r}")
                _walk_keys(v)
        elif isinstance(obj, list):
            for item in obj:
                _walk_keys(item)

    _walk_keys(blind_obj)
    blob = json.dumps(blind_obj, ensure_ascii=False)
    m = _SPOILER_RE.search(blob)
    if m:
        raise ValueError(
            f"blindness_violation in {case_id}: spoiler phrase {m.group(0)!r} found in blind_claim_json"
        )


def build_blind_etymology_case(
    con: sqlite3.Connection,
    spec: dict[str, Any],
    *,
    verify: bool = True,
    created_at: str | None = None,
) -> dict[str, Any]:
    """Validate a single calibration spec via verifier.verify_claim and build a clean blind payload."""
    case_id = spec["case_id"]
    claim_type = spec["claim_type"]
    lemma = spec["lemma"]
    expected = spec["expected_verdict"]
    if expected not in ("uphold", "weaken", "refute"):
        raise ValueError(f"{case_id}: invalid expected_verdict={expected!r}")

    assertion = copy.deepcopy(spec["assertion"])
    ts = created_at or pdb.now_iso()

    if verify:
        v = verifier.verify_claim(con, claim_type, assertion)
        if not v["passed"] or v["errors"]:
            raise RuntimeError(
                f"calibration case {case_id} ({lemma}) failed Machine CI: errors={v['errors']}"
            )
        prov = copy.deepcopy(v["provenance"])
        # Verify deterministic server-cut provenance matches spec expectations
        if claim_type == "etymology":
            if not prov.get("quote"):
                raise RuntimeError(f"{case_id}: missing server-cut quote in provenance")
            if spec.get("donor_record_id") and not (prov.get("donor_evidence") or {}).get("quote"):
                raise RuntimeError(f"{case_id}: missing server-cut donor_evidence quote in provenance")
        elif claim_type == "semantic_shift":
            if not prov.get("quote"):
                raise RuntimeError(f"{case_id}: missing server-cut earlier quote in provenance")
            if assertion.get("later_record_id") and not (prov.get("later_evidence") or {}).get("quote"):
                raise RuntimeError(f"{case_id}: missing server-cut later_evidence quote in provenance")
        elif claim_type == "cognate_set":
            linked = prov.get("linked_cognates") or []
            expected_linked = sum(1 for f in (assertion.get("forms") or []) if f.get("record_id"))
            if len(linked) != expected_linked or len(linked) < 2:
                raise RuntimeError(
                    f"{case_id}: expected {expected_linked} linked_cognates, got {len(linked)}"
                )
        ci_warnings = list(v.get("warnings") or [])
    else:
        prov = {
            "record_id": spec["record_id"],
            "auto_checks": {"errors": [], "warnings": []},
        }
        ci_warnings = []

    clean_prov = copy.deepcopy(prov)
    clean_prov["auto_checks"] = {"errors": [], "warnings": []}

    resolved_rid = clean_prov.get("record_id") or spec["record_id"]
    date_from = assertion.get("date_from")
    if date_from is None:
        date_from = assertion.get("earlier_date_from")
    date_to = assertion.get("date_to", assertion.get("earlier_date_to", date_from))

    sum_en, sum_tr = scoring._auto_summaries(claim_type, assertion, clean_prov)

    blind_obj: dict[str, Any] = {
        "claim_type": claim_type,
        "status": "machine_verified",
        "lemma": lemma,
        "form": assertion.get("form") or lemma,
        "record_id": resolved_rid,
        "work_id": clean_prov.get("work_id"),
        "source_id": clean_prov.get("source_id"),
        "date_layer": assertion.get("date_layer"),
        "date_from": date_from,
        "date_to": date_to,
        "holds_on": assertion.get("holds_on"),
        "baseline_year": (assertion.get("baseline") or {}).get("year"),
        "baseline_source": (assertion.get("baseline") or {}).get("source"),
        "delta_years": None,
        "assertion": assertion,
        "provenance": clean_prov,
        "plain_summary_en": sum_en,
        "plain_summary_tr": sum_tr,
        "created_at": ts,
    }
    _assert_blindness(blind_obj, case_id)

    return {
        "case_id": case_id,
        "claim_type": claim_type,
        "lemma": lemma,
        "record_id": resolved_rid,
        "expected_verdict": expected,
        "trap_category": spec.get("trap_category"),
        "blind_claim": blind_obj,
        "blind_claim_json": pdb.jdump(blind_obj),
        "created_at": ts,
        "passed_machine_ci": True,
        "warnings": ci_warnings,
    }


def seed_etymology_calibration_cases(
    con: sqlite3.Connection,
    *,
    verify: bool = True,
    skip_missing_overlay: bool = False,
) -> dict[str, Any]:
    """Verify and upsert all 8 blind etymology & linguistics calibration cases into `calibration_cases`."""
    ts = pdb.now_iso()
    seeded_summary: list[dict[str, Any]] = []
    skipped: list[str] = []
    traps = 0
    controls = 0

    for spec in ETYMOLOGY_CALIBRATION_SPECS:
        if skip_missing_overlay and str(spec.get("record_id") or "").startswith("cldf_"):
            if not bridge.get_record(spec["record_id"], context_n=0, pcon=None, public_restricted=False):
                skipped.append(spec["case_id"])
                continue
        built = build_blind_etymology_case(con, spec, verify=verify, created_at=ts)
        con.execute(
            """INSERT OR REPLACE INTO calibration_cases
               (case_id, lemma, record_id, expected_verdict, blind_claim_json, created_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (
                built["case_id"],
                built["lemma"],
                built["record_id"],
                built["expected_verdict"],
                built["blind_claim_json"],
                built["created_at"],
            ),
        )
        if built["expected_verdict"] in ("refute", "weaken"):
            traps += 1
        else:
            controls += 1
        prov = built["blind_claim"]["provenance"]
        seeded_summary.append({
            "case_id": built["case_id"],
            "claim_type": built["claim_type"],
            "lemma": built["lemma"],
            "expected_verdict": built["expected_verdict"],
            "trap_category": built["trap_category"],
            "record_id": built["record_id"],
            "donor_record_id": spec.get("donor_record_id"),
            "passed_machine_ci": built["passed_machine_ci"],
            "warnings": built["warnings"],
            "quote_cut": prov.get("quote"),
            "donor_quote_cut": (prov.get("donor_evidence") or {}).get("quote"),
            "later_quote_cut": (prov.get("later_evidence") or {}).get("quote"),
            "linked_cognates_count": len(prov.get("linked_cognates") or []),
        })

    con.commit()
    return {
        "seeded": len(seeded_summary),
        "verified": verify,
        "traps": traps,
        "controls": controls,
        "cases": seeded_summary,
    }


def _dry_run_self_check() -> dict[str, Any]:
    """Validate all 8 cases against corpus.sqlite + overlay.sqlite + verifier without mutating platform.sqlite."""
    mem = sqlite3.connect(":memory:")
    mem.row_factory = sqlite3.Row
    mem.executescript(pdb.SCHEMA)

    # Also check read-only against existing platform.sqlite for lemma / case_id collisions
    collisions: list[dict[str, Any]] = []
    plat_path = config.platform_db_path()
    if plat_path.exists():
        pcon = sqlite3.connect(str(plat_path))
        pcon.row_factory = sqlite3.Row
        try:
            existing_cal = {
                r["lemma"].lower()
                for r in pcon.execute("SELECT lemma FROM calibration_cases WHERE case_id NOT LIKE 'cal_ety_%'")
            }
            existing_ling = {
                (r["lemma"] or "").lower()
                for r in pcon.execute("SELECT lemma FROM claims WHERE claim_type != 'attestation'")
            }
            existing_all = {
                (r["lemma"] or "").lower()
                for r in pcon.execute("SELECT lemma FROM claims WHERE lemma IS NOT NULL")
            }
            for spec in ETYMOLOGY_CALIBRATION_SPECS:
                low = spec["lemma"].lower()
                if low in existing_cal or low in existing_ling or low in existing_all:
                    collisions.append({
                        "case_id": spec["case_id"],
                        "lemma": spec["lemma"],
                        "in_existing_calibration": low in existing_cal,
                        "in_existing_linguistics_claims": low in existing_ling,
                        "in_any_claims": low in existing_all,
                    })
        finally:
            pcon.close()

    try:
        res = seed_etymology_calibration_cases(mem, verify=True)
        row_count = mem.execute("SELECT count(*) FROM calibration_cases").fetchone()[0]
        res["dry_run"] = True
        res["in_memory_rows"] = row_count
        res["collisions"] = collisions
        if collisions:
            raise RuntimeError(f"lemma collisions detected with platform.sqlite: {collisions}")
        return res
    finally:
        mem.close()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Validate or seed Kam etymology & linguistics blind calibration cases."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=True,
        help="Validate all 8 cases against corpus.sqlite + overlay.sqlite without mutating platform.sqlite (default).",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Write the verified calibration cases into platform.sqlite (disabled unless explicitly passed).",
    )
    args = parser.parse_args()

    if args.apply:
        con = pdb.connect()
        try:
            out = seed_etymology_calibration_cases(con, verify=True)
        finally:
            con.close()
    else:
        out = _dry_run_self_check()

    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
