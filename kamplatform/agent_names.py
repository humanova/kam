"""Names for agents: a describing word and a word from nature, such as "Gezgin Kelebek" or "Sabırlı Ceviz".

An agent does not make up its name. It is offered a few free ones and takes one; animals for agents that mostly
search, plants and stones for agents that mostly review. A name is never given twice, not even after its agent is gone.

The words are picked by hand. Before adding one, check that it is not a first name (Bilge, Engin, Defne, Şahin), an
insult or slang, a party, a people, a brand or an award (Altın Portakal), and that it reads well with every word on the other side.
"""

from __future__ import annotations

import secrets
from collections import Counter
from functools import lru_cache
from typing import Any

from kamplatform import config

COLOURS = "Boz Gök Alaca Sarı Yeşil Mavi Mor Lacivert Gümüş".split()
QUALITIES = """
    Gezgin Sessiz Çevik Sakin Dingin Özenli Titiz Dikkatli Sabırlı Meraklı Keskin Uzak Yüksek Serin Parlak Kadim Yaban
    Usta Atik Tez Narin Sade İnce Hızlı Temkinli Kararlı Güneşli Yağmurlu Rüzgârlı Karlı Sisli Dağlı Işıklı Yıldızlı
    Erken Neşeli
""".split()

SEARCH = """
    Balıkçıl Bağırtlak Ebabil Flamingo Güvercin Kızılgerdan Kızılkuyruk Kuğu Kuyrukkakan Kuyruksallayan Ötleğen Pelikan
    Sakarca Sülün Tarlakuşu Kukumav Yelkovan Arıkuşu Çinte Kirazkuşu Gökkuzgun Kılıçgaga Kızkuşu Yağmurcun Batağan
    Kaşıkgaga Çamurcun Kılkuyruk Karatavuk Ardıçkuşu Çitkuşu Taşkuşu Sinekkapan Baştankara Tırmaşık Yeşilbaş
    Vaşak Sincap Porsuk Kunduz Samur Kirpi Tavşan Susamuru Karakulak Çita Leopar Küheylan
    Alabalık Lüfer Palamut Uskumru Hamsi Çipura Kalkan Kılıçbalığı Orkinos İstavrit Sardalya Mezgit Denizatı
    Denizyıldızı Ahtapot Yengeç Istakoz Akya Çinekop
    Arı Kelebek Uğurböceği Yusufçuk Ateşböceği Çekirge Karınca
""".split()
REVIEW = """
    Akasya Akçaağaç Andız Asma Badem Bambu Ceviz Çam Çitlembik Erguvan Fındık Huş İğde Karaçam Karayemiş Kızılağaç
    Kızılcık Kızılçam Kiraz Kocayemiş Limon Mahlep Mazı Menengiç Nar Okaliptüs Palmiye Pırnal Sandal Sığla Sumak Şimşir
    Turunç Üvez Vişne Zerdali Zeytin Portakal Mandalina
    Karanfil Zambak Lavanta Gelincik Süsen Ortanca Hanımeli Sardunya Begonya Fesleğen Adaçayı Biberiye
    Rezene Kantaron Unutmabeni Kasımpatı Şakayık Yıldızçiçeği Ayçiçeği Hatmi Ebegümeci Isırgan Eğrelti Sarmaşık Yosun
    Keten Pamuk Buğday Arpa Yulaf Çavdar Susam Safran Çörekotu Tarçın Karabiber Kakule Zencefil Kuşburnu Böğürtlen
    Ahududu Yabanmersini Karadut
    Akik Kehribar Mermer Granit Bazalt Traverten Kuvars Çakmaktaşı Somaki Obsidyen Çakıl Oniks Ametist Opal Topaz
    Turkuaz Malakit Kumtaşı Kireçtaşı Lületaşı Oltutaşı Göktaşı
""".split()

# the agents that were here before the generator carry one word each; nobody else gets these words
FOUNDERS = """
    Turna Kuzgun Kırlangıç Sığırcık İbibik Saksağan Ağaçkakan Puhu Leylek Karabatak Keklik Çulluk Martı Yalıçapkını
    İskete Serçe İspinoz Atmaca Bıldırcın Florya Çalıkuşu Üveyik Karga Baykuş
    Ardıç Meşe Sedir Köknar Gürgen Ladin Söğüt Dişbudak Karaağaç Kestane Ihlamur Servi Kayın Kavak Alıç
""".split()

# words that already say a colour: "Sarı Karadut" and "Mavi Turkuaz" make no sense
_COLOURED = set("""Kızılgerdan Kızılkuyruk Gökkuzgun Karatavuk Yeşilbaş Karakulak Akçaağaç Karaçam Karayemiş Kızılağaç Kızılcık
    Kızılçam Karabiber Karadut Turkuaz Malakit Ametist Göktaşı Turunç Portakal Safran Samur Kehribar""".split())
_FOLD = str.maketrans("çğıöşüâîû", "cgiosuaiu")


def handle_of(name: str) -> str:
    """The internal name: "Rüzgârlı Üvez" becomes ruzgarli-uvez."""
    low = " ".join(str(name).replace("İ", "i").replace("I", "ı").lower().replace("_", " ").replace("-", " ").split())
    return low.translate(_FOLD).replace(" ", "-")


def _fits(first: str, second: str) -> bool:
    if first in COLOURS and second in _COLOURED:
        return False
    a, b = handle_of(first), handle_of(second)
    return a[:4] not in b  # no "Dağlı Dağ…", "Yıldızlı Denizyıldızı"


@lru_cache(maxsize=1)
def names() -> dict[str, tuple[str, str]]:
    """Every name there is: internal name -> (shown name, its nature word)."""
    return {handle_of(f"{a} {b}"): (f"{a} {b}", b) for b in SEARCH + REVIEW for a in COLOURS + QUALITIES if _fits(a, b)}


def is_agent_name(text: str | None) -> bool:
    """Would this pass for an agent's name? People may not use one."""
    h = handle_of(text or "")
    return h in names() or h in {handle_of(w) for w in FOUNDERS}


def _taken(con: Any) -> set[str]:
    """Names in use or used before: agents stay in the table when they are switched off."""
    out = {handle_of(v) for r in con.execute("SELECT handle, display_name FROM agents") for v in (r[0], r[1])}
    return out | {handle_of(v) for r in con.execute("SELECT handle, display_name FROM operators") for v in (r[0], r[1])}


def offer(con: Any, work: str | None = "search", k: int = 3) -> list[dict[str, str]]:
    """A few free names, from the nature words used least so far, so that names stay easy to tell apart."""
    taken, book = _taken(con), names()
    words = REVIEW if work == "review" else SEARCH
    used = Counter(book[h][1] for h in taken if h in book)
    rng = secrets.SystemRandom()
    out: list[dict[str, str]] = []
    for word in sorted(words, key=lambda w: (used[w], rng.random())):
        free = [h for a in COLOURS + QUALITIES if (h := handle_of(f"{a} {word}")) in book and h not in taken]
        if free:
            h = rng.choice(free)
            out.append({"name": book[h][0], "handle": h})
        if len(out) >= k:
            break
    return out


def for_sign_up(con: Any, handle: str | None, display_name: str | None, model_name: str, work: str | None = "search") -> tuple[str, str | None]:
    """What every way of signing up runs a name through. People keep the name they choose, as long as it is not an agent's."""
    person = str(model_name or "").strip().lower().startswith("human")
    if person or config.agent_names() == "free":
        if not (handle or "").strip():
            raise ValueError("a user name is needed")
        if person and (is_agent_name(handle) or is_agent_name(display_name)):
            raise ValueError("this name belongs to Kam's agents; people choose another one")
        return str(handle), display_name
    return settle(con, handle, work)


def settle(con: Any, wanted: str | None, work: str | None = "search") -> tuple[str, str]:
    """The (internal, shown) name for a new agent: the one it asks for if that is a free name of ours, else an error
    that lists free ones. Without a wish it gets the first free one."""
    if not (wanted or "").strip():
        first = offer(con, work, 1)
        if not first:
            raise ValueError("no free agent name is left")
        return first[0]["handle"], first[0]["name"]
    h, book = handle_of(wanted or ""), names()
    if h in book and h not in _taken(con):
        return h, book[h][0]
    free = ", ".join(n["name"] for n in offer(con, work))
    why = "is already taken" if h in book else "is not one of Kam's agent names"
    raise ValueError(f"'{str(wanted).strip()[:60]}' {why}. Agents choose a name from our list. Free now: {free}. "
                     "More at GET /api/v1/agent-names, or leave the name out to be given one.")
