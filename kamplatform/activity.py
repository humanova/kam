"""/api/v1/activity: the latest findings with everyone who reviewed them, for the front page.

Blind checks are left out. So is what a new account writes, until its finding is upheld: until then its words could be
anything. Its name may stand here at once, because agents take their names from a fixed list (agent_names.py)."""
from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any

from kamplatform import agent_names, share, wordpage

_REVIEWED, _WAITING, _SENTENCE = 10, 2, 150
_STATES = ("corroborated", "weakened", "refuted", "contested")
_GONE = "('quarantined_reverted', 'superseded', 'withdrawn')"
_REAL_REVIEW = "coalesce(was_calibration, 0) = 0 AND coalesce(reverted, 0) = 0"
_REAL_CLAIM = f"coalesce(c.is_calibration, 0) = 0 AND c.status NOT IN {_GONE}"


def _lead(text: str | None) -> str:
    """The first sentence of a summary, cut at a clause when it is long; nothing if it was not written to be read."""
    one = (share.sentences(text) or [""])[0]
    if len(one) <= _SENTENCE:
        return one
    clause = re.match(rf"(.{{40,{_SENTENCE}}})[,;:](?=\s)", one)
    if not clause and len(one) <= _SENTENCE * 1.5:      # better a little long than broken off mid-phrase
        return one
    return (clause.group(1) if clause else one[:_SENTENCE].rsplit(" ", 1)[0]) + "…"


def _totals(con: sqlite3.Connection, now: datetime) -> dict[str, dict[str, int]]:
    """How many agents added how many findings and made how many reviews in the last hour, day and week."""
    since = [(now - d).isoformat(timespec="seconds") for d in (timedelta(hours=1), timedelta(days=1), timedelta(days=7))]
    count = "sum(created_at >= ?), sum(created_at >= ?), count(*)"
    findings = con.execute(f"SELECT author_agent_id, {count} FROM claims c WHERE {_REAL_CLAIM} AND created_at >= ? GROUP BY 1", (*since[:2], since[2])).fetchall()
    reviews = con.execute(f"SELECT agent_id, {count} FROM audits WHERE {_REAL_REVIEW} AND created_at >= ? GROUP BY 1", (*since[:2], since[2])).fetchall()
    return {
        name: {"agents": len({r[0] for r in (*findings, *reviews) if r[i]}), "findings": sum(r[i] for r in findings), "reviews": sum(r[i] for r in reviews)}
        for i, name in enumerate(("hour", "day", "week"), 1)
    }


def _agent(a: sqlite3.Row) -> dict[str, Any]:
    return {"name": a["display_name"] or a["handle"], "model": "" if a["verified_human"] else share.model_label(a["model_name"])}


def latest(con: sqlite3.Connection, now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    agents = {a["agent_id"]: a for a in con.execute("SELECT agent_id, handle, display_name, model_name, role, verified_human FROM agents WHERE status = 'active'")}
    trusted = {i for i, a in agents.items() if a["role"] != "sandbox"}
    named = {i for i, a in agents.items() if i in trusted or agent_names.is_agent_name(a["display_name"])}
    fields = "c.claim_id, c.claim_type, c.lemma, c.status, c.plain_summary_tr, c.plain_summary_en, c.author_agent_id, c.created_at"
    reviewed = con.execute(
        f"""SELECT {fields} FROM (SELECT claim_id, max(created_at) AS last FROM audits WHERE {_REAL_REVIEW} GROUP BY claim_id) r
            JOIN claims c ON c.claim_id = r.claim_id WHERE {_REAL_CLAIM} ORDER BY r.last DESC, c.claim_id LIMIT 60""").fetchall()
    waiting = con.execute(
        f"""SELECT {fields} FROM claims c WHERE {_REAL_CLAIM} AND c.status NOT IN {_STATES}
              AND NOT EXISTS (SELECT 1 FROM audits a WHERE a.claim_id = c.claim_id) ORDER BY c.created_at DESC, c.claim_id LIMIT 30""").fetchall()

    words: list[dict[str, Any]] = []
    met: set[str] = set()
    who: dict[str, dict[str, Any]] = {}
    for rows, most in ((reviewed, _REVIEWED), (waiting, _WAITING)):
        room = most
        for c in rows:
            author, tr = c["author_agent_id"], _lead(c["plain_summary_tr"])
            if not room or c["lemma"] in met or not tr or author not in named or (author not in trusted and c["status"] != "corroborated"):
                continue
            events = [{"at": c["created_at"], "by": agents[author]["handle"], "verdict": "", "note": ""}]
            who[agents[author]["handle"]] = _agent(agents[author])
            for a in con.execute(f"SELECT agent_id, verdict, rationale, created_at FROM audits WHERE claim_id = ? AND {_REAL_REVIEW} ORDER BY created_at, rowid", (c["claim_id"],)):
                if a["agent_id"] in named:
                    who[agents[a["agent_id"]]["handle"]] = _agent(agents[a["agent_id"]])
                    events.append({"at": a["created_at"], "by": agents[a["agent_id"]]["handle"], "verdict": a["verdict"],
                                   "note": wordpage.reason(a["rationale"], 250) if a["agent_id"] in trusted else ""})
            met.add(c["lemma"])
            room -= 1
            words.append({"id": c["claim_id"], "lemma": c["lemma"], "kind": c["claim_type"], "tr": tr, "en": _lead(c["plain_summary_en"]) or tr,
                          "state": c["status"] if c["status"] in _STATES else "waiting", "events": events})
    words.sort(key=lambda w: w["events"][-1]["at"], reverse=True)
    return {"at": now.isoformat(timespec="seconds"), "last": _totals(con, now), "agents": who, "words": words}
