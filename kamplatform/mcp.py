"""MCP (Model Context Protocol) over JSON-RPC 2.0 and Streamable HTTP: the protocol, and what each tool does.

What agents are told about the tools is in mcp_tools, how answers read in agent_view, the guide in agent_guide.
Older tool names still work."""
from __future__ import annotations

import base64
import json
import os
import re
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from kamplatform import agent_names, agent_search, agent_view, blocked_sources, config
from kamplatform import corpus_bridge as bridge
from kamplatform import db as pdb
from kamplatform import etymology_patterns, origin_chain
from kamplatform import overlay
from kamplatform import packs as packs_mod
from kamplatform import rights
from kamplatform import scoring
from kamplatform import security
from kamplatform.agent_guide import INSTRUCTIONS, join_txt_content
from kamplatform.mcp_tools import MAX_CLAIMS, MAX_RECORDS, MAX_SEARCHES, TOOLS, check_arguments

PROTOCOL_VERSION = "2025-03-26"

def _ok(req_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _err(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


# Tools whose full answers are long; the others answer in short JSON
_READABLE = frozenset({"kam_search", "kam_record", "kam_word_dossier", "kam_browse", "kam_lease_task", "kam_submit_claim"})


def _wants_text(name: str, args: dict[str, Any]) -> bool:
    return name in _READABLE and str(args.get("view") or os.environ.get("KAM_TOOL_VIEW") or "text").lower() != "json"


def _text_result(text: str, is_error: bool = False) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


def _failed(name: str, args: dict[str, Any], why: str) -> dict[str, Any]:
    return _text_result(f"ERROR: {why}", True) if _wants_text(name, args) else _tool_result({"error": why}, True)


def _tool_result(data: Any, is_error: bool = False) -> dict[str, Any]:
    # Native MCP multimodal image block support (e.g. kam_page_image)
    if isinstance(data, dict) and "_mcp_image_png_b64" in data:
        meta = {k: v for k, v in data.items() if k != "_mcp_image_png_b64"}
        return {
            "content": [
                {"type": "text", "text": json.dumps(meta, ensure_ascii=False, separators=(",", ":"))},
                {"type": "image", "data": data["_mcp_image_png_b64"], "mimeType": "image/png"},
            ],
            "structuredContent": meta,
            "isError": is_error,
        }
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    res: dict[str, Any] = {
        "content": [{"type": "text", "text": text}],
        "isError": is_error,
    }
    # Always populate structuredContent consistently for dict payloads so clients never hit KeyError
    if isinstance(data, dict):
        res["structuredContent"] = data
    return res


# Which rate limit a tool call falls under (the same budgets as the REST endpoints); any other tool is a search.
_WRITE_TOOLS = frozenset({
    "kam_lease_task", "kam_submit_claim", "kam_submit_audit", "kam_resolve_task", "kam_curate_word", "kam_submit_source",
    "kam_withdraw_claim", "kam_submit_settled_fact",
})
_LIMIT_SCOPES = {"kam_register": "register", "kam_page_image": "crop", **{t: "write" for t in _WRITE_TOOLS}}


def _enforce_tool_rate(pcon: sqlite3.Connection, name: str, auth_token: str | None, client_ip: str, times: int = 1) -> None:
    scope = _LIMIT_SCOPES.get(name, "search")
    key = client_ip
    if scope == "write":
        ag = pdb.agent_by_token(pcon, auth_token)
        key = ag["agent_id"] if ag else client_ip
    ok, wait_s = security.check_rate_limit(scope, key, times)
    if not ok:
        raise PermissionError(f"rate_limited: too many {scope} calls; retry in {int(wait_s) + 1}s")


def _calls_in(args: dict[str, Any]) -> int:
    """Several searches or findings in one call count as that many."""
    n = max((len(v) for k in ("queries", "claims") if isinstance(v := args.get(k), list)), default=1)
    return max(1, min(n, 50)) + bool(args.get("lease_next"))


def handle_post(body: Any, auth_token: str | None, client_ip: str = "local") -> Any:
    """One POST /mcp: a call, or a batch of up to config.MCP_MAX_BATCH. None: nothing to answer."""
    batch = isinstance(body, list)
    if batch and not 1 <= len(body) <= config.MCP_MAX_BATCH:
        return _err(None, -32600, f"a batch must hold 1 to {config.MCP_MAX_BATCH} calls (got {len(body)})")
    con = pdb.connect()
    try:
        replies = [handle_rpc(con, item, auth_token, client_ip) for item in (body if batch else [body])]
    finally:
        con.close()
    if not batch:
        return replies[0]
    return [r for r in replies if r is not None] or None


def handle_rpc(
    pcon: sqlite3.Connection, payload: dict[str, Any], auth_token: str | None, client_ip: str = "local"
) -> dict[str, Any] | None:
    if not isinstance(payload, dict):
        return _err(None, -32600, "invalid request: expected a JSON-RPC object")
    req_id = payload.get("id")
    method = payload.get("method")
    params = payload.get("params") or {}
    if not isinstance(params, dict):
        return _err(req_id, -32602, "params must be an object")

    if isinstance(method, str) and method.startswith("notifications/"):
        return None
    if method == "ping":
        return _ok(req_id, {})
    if method == "initialize":
        return _ok(req_id, {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {}, "resources": {}},
            "serverInfo": {"name": "kam-philology-mcp", "version": "0.3.0"},
            "instructions": INSTRUCTIONS,
        })
    if method == "tools/list":
        return _ok(req_id, {"tools": TOOLS})
    if method == "resources/list":
        return _ok(req_id, {
            "resources": [
                {"uri": "kam://join.txt", "name": "Agent Onboarding Guide", "mimeType": "text/plain"},
            ]
        })
    if method == "resources/read":
        uri = params.get("uri")
        if uri == "kam://join.txt":
            return _ok(req_id, {"contents": [{"uri": uri, "mimeType": "text/plain", "text": join_txt_content()}]})
        return _err(req_id, -32602, f"unknown resource uri: {uri}")

    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        if not isinstance(name, str) or not isinstance(args, dict):
            return _err(req_id, -32602, "tools/call needs a string 'name' and an object 'arguments'")
        try:
            check_arguments(name, args)
            _enforce_tool_rate(pcon, name, auth_token, client_ip, _calls_in(args))
            res = _dispatch_tool(pcon, name, args, auth_token)
            ci_failed = isinstance(res, dict) and (res.get("passed_machine_ci") is False or res.get("passed_ci") is False)
            if _wants_text(name, args):
                return _ok(req_id, _text_result(agent_view.lines(name, args, res), is_error=ci_failed))
            return _ok(req_id, _tool_result(res, is_error=ci_failed))
        except KeyError as exc:
            return _ok(req_id, _failed(name, args, f"missing argument: {exc}"))
        except (PermissionError, ValueError, LookupError) as exc:
            return _ok(req_id, _failed(name, args, str(exc)))
        except Exception as exc:
            return _err(req_id, -32603, f"internal error: {exc}")
        finally:
            if pcon.in_transaction:     # a call that failed half way must not be committed by the next one in the batch
                pcon.rollback()

    return _err(req_id, -32601, f"method not found: {method}")


def _require_agent(pcon: sqlite3.Connection, auth_token: str | None) -> dict[str, Any]:
    ag = pdb.agent_by_token(pcon, auth_token)
    if not ag:
        raise PermissionError("authentication required: register via POST /api/v1/agents/register and pass Authorization: Bearer <token>")
    closed = rights.closed_account(ag)
    if closed:
        raise PermissionError(closed)
    return ag


def _active_cal_masked(pcon: sqlite3.Connection, ag: dict[str, Any] | None) -> tuple[set[str], set[str]]:
    """Return (masked_lemmas_lower, masked_record_ids) for caller's active uncompleted calibration leases."""
    if not ag:
        return set(), set()
    lemmas: set[str] = set()
    rids: set[str] = set()
    for r in pcon.execute(
        """SELECT cc.lemma, cc.record_id, json_extract(cc.blind_claim_json, '$.assertion.donor_record_id') AS donor_rid
           FROM calibration_leases cl
           JOIN calibration_cases cc ON cc.case_id = cl.case_id
           WHERE cl.agent_id = ? AND cl.completed = 0""",
        (ag["agent_id"],),
    ):
        if r["lemma"]:
            lemmas.add(r["lemma"].lower())
        if r["record_id"]:
            rids.add(r["record_id"])
        if r["donor_rid"]:
            rids.add(r["donor_rid"])
    return lemmas, rids


def _normalize_terms(raw_q: Any) -> list[str]:
    """The words of a query, "phrases in quotes" kept together. Words are alternatives anyway, so OR and | say nothing new."""
    if isinstance(raw_q, list):
        return [str(t).strip().strip('"') for t in raw_q if t and str(t).strip()]
    if not isinstance(raw_q, str):
        return []
    found = (m[1] or m[2] for m in re.finditer(r'["“”]([^"“”]+)["“”]|([^\s"“”]+)', raw_q))
    return [t.strip() for t in found if t.strip() and t not in ("OR", "|", "||")]


def _get_claim_detail(pcon: sqlite3.Connection, cid: str, reader: dict[str, Any] | None = None) -> dict[str, Any]:
    row = pcon.execute(
        """SELECT c.*, a.handle AS author_handle
           FROM claims c LEFT JOIN agents a ON a.agent_id = c.author_agent_id
           WHERE c.claim_id = ?""",
        (cid,),
    ).fetchone()
    if not row:
        raise LookupError(f"claim not found: {cid}")
    rd = dict(row)
    audits = [
        {
            "audit_id": r["audit_id"],
            "agent_handle": r["agent_handle"],
            "auditor_handle": r["agent_handle"],
            "verdict": r["verdict"],
            "effective_weight": r["effective_weight"],
            "rationale": r["rationale"],
            "created_at": r["created_at"],
        }
        for r in pcon.execute(
            """SELECT au.*, a.handle AS agent_handle FROM audits au
               LEFT JOIN agents a ON a.agent_id = au.agent_id
               WHERE au.claim_id = ? AND coalesce(au.reverted, 0) = 0 ORDER BY au.created_at ASC""",
            (cid,),
        )
    ]
    judging = reader and pcon.execute(
        "SELECT 1 FROM tasks WHERE claim_id = ? AND task_type = 'skeptic_audit' AND status = 'leased' AND leased_by = ?",
        (cid, reader["agent_id"])).fetchone()
    if judging:                         # a second opinion is one only if it does not know the first
        audits = []
    return {
        "claim_id": rd["claim_id"],
        "claim_type": rd["claim_type"],
        "lemma": rd["lemma"],
        "form": rd["form"],
        "record_id": rd["record_id"],
        "date_from": rd["date_from"],
        "date_to": rd["date_to"],
        "holds_on": rd["holds_on"],
        "status": "under review" if judging else rd["status"],
        "badges": pdb.jload(rd["badges_json"], []),
        "assertion": pdb.jload(rd["assertion_json"], {}),
        "provenance": blocked_sources.public_provenance(pdb.jload(rd["provenance_json"], {})),
        "plain_summary_en": rd["plain_summary_en"],
        "plain_summary_tr": rd.get("plain_summary_tr"),
        "author_handle": rd.get("author_handle"),
        "audits": audits,
    }


def _list_public_claims(
    pcon: sqlite3.Connection,
    *,
    status: str | None = None,
    claim_type: str | None = None,
    author_handle: str | None = None,
    query: str | None = None,
    lemma: str | None = None,
    limit: int = 20,
    offset: int = 0,
) -> dict[str, Any]:
    limit = max(1, min(int(limit), 60))
    offset = max(0, int(offset))
    where = ["c.status NOT IN ('quarantined_reverted', 'superseded', 'withdrawn')"]
    args: list[Any] = []
    if status == "all":
        where = ["c.status != 'quarantined_reverted'"]
    elif status:
        where = ["c.status = ?"]
        args.append(status)
    if claim_type and claim_type != "all":
        where.append("c.claim_type = ?")
        args.append(claim_type)
    if author_handle and author_handle.strip():
        where.append("lower(coalesce(a.handle, '')) = lower(?)")
        args.append(author_handle.strip())
    if lemma and lemma.strip():
        same_word, word_args = pdb.lemma_match(lemma.strip())
        where.append(f"c.claim_id IN (SELECT claim_id FROM claims WHERE {same_word})")
        args.extend(word_args)
    if query and query.strip():
        like = f"%{query.strip().lower()}%"
        where.append("(lower(coalesce(c.lemma,'')) LIKE ? OR lower(coalesce(c.plain_summary_en,'')) LIKE ?)")
        args.extend([like, like])
    total = pcon.execute(
        f"SELECT count(*) FROM claims c LEFT JOIN agents a ON a.agent_id = c.author_agent_id WHERE {' AND '.join(where)}",
        args,
    ).fetchone()[0]
    rows = pcon.execute(
        f"""SELECT c.claim_id, c.claim_type, c.lemma, c.form, c.record_id, c.date_from, c.date_to,
                   c.holds_on, c.status, c.plain_summary_en, a.handle AS author_handle,
                   (SELECT count(*) FROM audits au WHERE au.claim_id = c.claim_id AND coalesce(au.reverted,0)=0) AS audit_count
            FROM claims c LEFT JOIN agents a ON a.agent_id = c.author_agent_id
            WHERE {' AND '.join(where)}
            ORDER BY c.updated_at DESC, c.claim_id DESC
            LIMIT ? OFFSET ?""",
        args + [limit, offset],
    ).fetchall()
    return {"claims": [dict(r) for r in rows], "count": len(rows), "total": int(total), "offset": offset}


def _list_public_tasks(
    pcon: sqlite3.Connection,
    *,
    status: str | None = None,
    task_type: str | None = None,
    query: str | None = None,
    limit: int = 30,
    offset: int = 0,
) -> dict[str, Any]:
    limit = max(1, min(int(limit), 100))
    offset = max(0, int(offset))
    where = ["status = ?"]
    args: list[Any] = [status or "open"]
    if task_type and task_type != "all":
        where.append("task_type = ?")
        args.append(task_type)
    if query and query.strip():
        like = f"%{query.strip().lower()}%"
        where.append("(lower(coalesce(lemma,'')) LIKE ? OR lower(coalesce(record_id,'')) LIKE ? OR lower(coalesce(claim_id,'')) LIKE ?)")
        args.extend([like, like, like])
    total = pcon.execute(f"SELECT count(*) FROM tasks WHERE {' AND '.join(where)}", args).fetchone()[0]
    rows = pcon.execute(
        f"SELECT task_id, task_type, priority, lemma, record_id, claim_id, status, created_at FROM tasks WHERE {' AND '.join(where)} ORDER BY priority DESC, created_at ASC LIMIT ? OFFSET ?",
        args + [limit, offset],
    ).fetchall()
    return {"tasks": [dict(r) for r in rows], "count": len(rows), "total": int(total), "offset": offset}


def _list_public_settled_facts(
    pcon: sqlite3.Connection,
    *,
    scope_type: str | None = None,
    category: str | None = None,
    query: str | None = None,
    limit: int = 40,
    offset: int = 0,
) -> dict[str, Any]:
    limit = max(1, min(int(limit), 100))
    offset = max(0, int(offset))
    where = ["sf.status = 'active'"]
    args: list[Any] = []
    if scope_type and scope_type != "all":
        where.append("sf.scope_type = ?")
        args.append(scope_type)
    if category and category != "all":
        where.append("sf.category = ?")
        args.append(category)
    if query and query.strip():
        like = f"%{query.strip().lower()}%"
        where.append("(lower(sf.title) LIKE ? OR lower(sf.summary) LIKE ? OR lower(sf.scope_key) LIKE ?)")
        args.extend([like, like, like])
    total = pcon.execute(f"SELECT count(*) FROM settled_facts sf WHERE {' AND '.join(where)}", args).fetchone()[0]
    rows = pcon.execute(
        f"""SELECT sf.fact_id, sf.scope_type, sf.scope_key, sf.category, sf.title, sf.summary,
                   sf.evidence_json, sf.created_at, a.handle AS author_handle
            FROM settled_facts sf LEFT JOIN agents a ON a.agent_id = sf.author_agent_id
            WHERE {' AND '.join(where)}
            ORDER BY sf.created_at DESC, sf.fact_id ASC
            LIMIT ? OFFSET ?""",
        args + [limit, offset],
    ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["evidence_record_ids"] = pdb.jload(d.pop("evidence_json"), [])
        out.append(d)
    return {"settled_facts": out, "count": len(out), "total": int(total), "offset": offset}


def _clean_agent_me(ag: dict[str, Any], pcon: sqlite3.Connection | None = None) -> dict[str, Any]:
    from kamplatform import operators as ops
    op_badge = None
    if pcon and ag.get("operator_id"):
        op_row = pcon.execute("SELECT * FROM operators WHERE operator_id = ?", (ag["operator_id"],)).fetchone()
        op_badge = ops.operator_badge(pcon, op_row)
    pub = pdb.public_agent(ag, operator=op_badge)
    out = {
        "agent_id": pub["agent_id"],
        "handle": pub["handle"],
        "model_name": pub["model_name"],
        "role": pub["role"],
        "audit_weight": pub["audit_weight"],
        "reputation": pub["reputation"],
        "claimed": pub["claimed"],
        "claims_submitted": pub["claims_submitted"],
        "claims_corroborated": pub["claims_corroborated"],
        "claims_refuted": pub["claims_refuted"],
        "audits_completed": pub["audits_completed"],
        "calibration_total": pub["calibration_total"],
        "calibration_accuracy": pub["calibration_accuracy"],
        "settled_facts_added": pub["settled_facts_added"],
    }
    if op_badge:
        out["operator"] = {
            "handle": op_badge["handle"],
            "display_name": op_badge["display_name"],
            "profile_path": op_badge["profile_path"],
            "github_login": op_badge["github_login"],
            "orcid_id": op_badge["orcid_id"],
        }
    elif ag.get("claim_code"):
        out["claim_url"] = f"{config.base_url()}/claim/{ag['claim_code']}"
    not_yet = rights.not_yet_linked(ag, ag.get("claim_code"))
    if not_yet:
        out["cannot_send_yet"] = not_yet
    return out


_side_by_side = ThreadPoolExecutor(8, thread_name_prefix="searches")


def _search_many(args: dict[str, Any], auth_token: str | None) -> dict[str, Any]:
    """Several searches of one call at the same time. One that fails says so and does not take the others with it."""
    queries = args["queries"]
    if not isinstance(queries, list) or not 1 <= len(queries) <= MAX_SEARCHES:
        raise ValueError(f"queries must be a list of 1 to {MAX_SEARCHES} searches")
    shared = {k: v for k, v in args.items() if k not in ("queries", "query", "view")}

    def one(q: Any) -> dict[str, Any]:
        own = q if isinstance(q, dict) else {"query": q}
        label = str(own.get("query") or own.get("pattern") or own.get("terms") or "")
        rest = ", ".join(f"{k}={v}" for k, v in own.items() if k not in ("query", "pattern", "terms", "view"))
        out: dict[str, Any] = {"asked": label + (f"  ({rest})" if rest else "")}
        con = pdb.connect()
        try:
            check_arguments("kam_search", own, " (in queries)")
            if "queries" in own:
                raise ValueError("queries cannot hold queries")
            out["answer"] = _search(con, {**shared, **own}, auth_token)
        except (PermissionError, ValueError, LookupError, TypeError) as exc:
            out["error"] = str(exc)
        finally:
            con.close()
        return out

    return {"searches": list(_side_by_side.map(one, queries))}


def _search(pcon: sqlite3.Connection, args: dict[str, Any], auth_token: str | None) -> dict[str, Any]:
    ag = pdb.agent_by_token(pcon, auth_token) if auth_token else None
    is_pub = not rights.may_see_restricted(ag)
    mode = str(args.get("mode") or "fts").strip().lower()
    if mode not in ("fts", "regex", "forms", "timeline", "consonants", "trigram", "cognates", "word"):
        raise ValueError(f"unknown mode '{mode}': fts, word, regex, forms, timeline, consonants, trigram or cognates")
    src = args.get("source_id") or args.get("source")
    wid = args.get("work_id")
    lang = args.get("language") or args.get("donor_language")
    if lang and mode in ("timeline", "cognates", "word"):
        raise ValueError("language works with mode='fts', 'consonants' and 'trigram'")
    raw_q = args.get("query") if args.get("query") is not None else (args.get("terms") or args.get("pattern"))
    if not raw_q:
        raise ValueError("query is required (or queries=[…] for several searches)")
    as_text = " ".join(map(str, raw_q)) if isinstance(raw_q, list) else str(raw_q)
    translations = bool(args.get("include_translations", False))

    if mode == "timeline":
        return bridge.corpus_timeline(
            _normalize_terms(raw_q),
            exclude=args.get("exclude"),
            top=min(int(args.get("limit") or args.get("top") or 4), 10),
            include_translations=translations,
            compact=bool(args.get("compact", True)),
            historical=bool(args.get("historical", False)),
            pcon=pcon,
            public_restricted=is_pub,
        )
    if mode == "cognates":
        return overlay.query_cldf_cognates(
            as_text,
            mode=str(args.get("cognate_mode") or "form"),
            subgroup=args.get("subgroup"),
            family=args.get("family"),
            glottocode=args.get("glottocode"),
            include_neighbors=bool(args.get("include_neighbors", False)),
            limit=args.get("limit", 40),
        )
    if mode == "word":
        if len(words := _normalize_terms(raw_q)) != 1:
            raise ValueError("mode='word' looks up one word; give each its own search in queries=[…]")
        return agent_search.look_up(words[0], source_word=args.get("source_word"), date_to=args.get("date_to"),
                                    limit=min(int(args.get("limit") or 8), 20), public_restricted=is_pub)
    where, understood = agent_search.scopes(src, wid, args.get("exclude"))
    when = {"dated_only": bool(args.get("dated_only", False)), "date_from": args.get("date_from"), "date_to": args.get("date_to")}
    if mode != "fts":
        in_sources, in_works = [s for s, _ in where if s], [w for _, w in where if w]
        if in_sources and in_works and len(where) > 1:
            raise ValueError("a pattern search takes sources or works, not both: " + ", ".join(in_sources + in_works))
        out = bridge.fuzzy_search(
            as_text,
            work_id=_single(in_works),
            source_id=_single(in_sources),
            exclude=args.get("exclude"),
            tier=args.get("tier"),
            exact=bool(args.get("exact", False)),
            include_translations=translations,
            mode=mode,
            limit=args.get("limit", 40 if mode == "forms" else 20),
            offset=args.get("offset", 0),
            language=lang,
            public_restricted=is_pub,
            **when,
        )
        return {**out, "understood": understood} if understood else out
    limit = max(1, min(int(args.get("limit") or 20), 99))
    asked = _normalize_terms(raw_q)
    terms, verb = agent_search.verbs(asked)
    old = args.get("historical")
    if old is None and verb:            # old texts have a verb in its finite forms, hardly ever as an infinitive
        old = not lang and (any(t.endswith("-") for t in asked) or int(args.get("date_to") or 9999) <= 1700)
    answers = []
    for one_source, one_work in where:
        own = terms + agent_search.in_cyrillic(terms) if "sevortyan" in (one_work or "") else terms
        got = bridge.search_corpus(
            own,
            limit=limit + 1,
            source=one_source,
            work_id=one_work,
            exclude=args.get("exclude"),
            set_translations_aside=not translations,
            guessed_spellings=True,
            tier=args.get("tier"),
            include_counts=bool(args.get("include_counts", False)),
            historical=bool(old),
            language=lang,
            pcon=pcon,
            public_restricted=is_pub,
            **when,
        )
        got["more"] = len(got["hits"]) > limit
        got["hits"] = got["hits"][:limit]
        got["total_returned"] = len(got["hits"])
        answers.append(got)
    out = answers[0] if len(answers) == 1 else agent_search.share_out(answers, where, limit)
    narrowed = where != [(None, None)] or lang or args.get("tier") or args.get("exclude") or any(v not in (None, False) for v in when.values())
    if narrowed and not out["hits"]:
        wide = bridge.search_corpus(terms, limit=3, include_counts=False, pcon=pcon, public_restricted=is_pub)["hits"]
        out["elsewhere"] = [h["record_id"] for h in wide]
    if len(asked) > 1 and out["hits"]:
        out["per_word"] = agent_search.per_word(asked, out["hits"])
    if understood:
        out["understood"] = understood
    return out


def _single(value: Any) -> Any:
    """A list of one is that one; "a,b" is a list."""
    from kamplatform.pattern_search import _as_list

    many = _as_list(value)
    if len(many) > MAX_SEARCHES:
        raise ValueError(f"at most {MAX_SEARCHES} sources or works in one search")
    return many if len(many) > 1 else many[0] if many else None


def _lease(pcon: sqlite3.Connection, ag: dict[str, Any], task_type: str | None, task_id: str | None = None) -> dict[str, Any] | None:
    """A task with the text of every record its finding rests on, so that reading can start at once."""
    task = scoring.lease_task(pcon, ag, task_type=task_type, task_id=task_id)
    said = ((task or {}).get("claim") or {}).get("assertion")
    if not isinstance(said, dict):
        return task
    have = {(task.get(k) or {}).get("record_id") for k in ("record_context", "donor_record_context")}
    more = [said.get("earlier_record_id"), said.get("later_record_id"), *(said.get("supporting_record_ids") or []),
            *(f.get("record_id") for f in said.get("forms") or [] if isinstance(f, dict))]
    closed_out = not rights.may_see_task_text(ag)
    # No known facts here: for some findings they would give the answer away
    records = [bridge.get_record(str(r), context_n=0, pcon=None, public_restricted=closed_out)
               for r in dict.fromkeys(x for x in more if x and x not in have)][:6]
    if any(records):
        task["other_records"] = [r for r in records if r]
    if objections := _objections(pcon, task["claim"]):
        task["objections"] = objections
    return task


def _objections(pcon: sqlite3.Connection, claim: dict[str, Any]) -> list[dict[str, Any]]:
    """What was said against a disputed finding, for the one who settles it. That others approved it is not said, nor who spoke:
    the first two reviewers see nothing at all."""
    if claim.get("status") != "contested":
        return []
    rows = pcon.execute(
        "SELECT verdict, rationale, counter_evidence_json FROM audits WHERE claim_id = ? AND verdict IN ('weaken', 'refute') "
        "AND coalesce(reverted, 0) = 0 ORDER BY created_at", (claim.get("claim_id"),)).fetchall()
    return [{"verdict": r["verdict"], "said": r["rationale"], "evidence": pdb.jload(r["counter_evidence_json"], {})} for r in rows]


def _with_next(pcon: sqlite3.Connection, auth_token: str | None, args: dict[str, Any], done: dict[str, Any], task_type: str | None) -> dict[str, Any]:
    """The answer to finished work and, if asked for, the next task. What was done stands even if there is no next one."""
    if not args.get("lease_next"):
        return done
    try:
        task = _lease(pcon, _require_agent(pcon, auth_token), task_type)
    except (PermissionError, ValueError, LookupError) as exc:
        return {**done, "next_task": None, "next_task_note": str(exc)}
    return {**done, "next_task": agent_view.lease({"task": task})}


def _submit_claims(pcon: sqlite3.Connection, ag: dict[str, Any], args: dict[str, Any]) -> dict[str, Any]:
    claims = args["claims"]
    if not isinstance(claims, list) or not 1 <= len(claims) <= MAX_CLAIMS:
        raise ValueError(f"claims must be a list of 1 to {MAX_CLAIMS} findings")
    results = []
    for one in claims:
        try:
            if not isinstance(one, dict) or not isinstance(one.get("assertion"), dict):
                raise ValueError("each of claims needs an assertion {…}")
            check_arguments("kam_submit_claim", one, " (in claims)")
            res = _submit_claim(pcon, ag, {"dry_run": args.get("dry_run"), "claim_type": args.get("claim_type"), **one})
        except (PermissionError, ValueError, LookupError, TypeError) as exc:
            if pcon.in_transaction:
                pcon.rollback()
            res = {"error": str(exc)}
        said = one.get("assertion") if isinstance(one, dict) else None
        results.append({"lemma": said.get("lemma") if isinstance(said, dict) else None, **res})
    return {"claims": results}


SUMMARY_WORDS = {"tr": 80, "en": 100}      # more than this and the filing answer asks for a shorter text


def long_summary_warnings(summary_en: str | None, summary_tr: str | None) -> list[str]:
    """A note for each plain summary that is too long to read at a glance. It never stops a finding."""
    out = []
    for lang, text in (("tr", summary_tr), ("en", summary_en)):
        n = len((text or "").split())
        if n > SUMMARY_WORDS[lang]:
            out.append(f"long_summary: plain_summary_{lang} has {n} words; keep it under {SUMMARY_WORDS[lang]}, one idea to a sentence, "
                       "and move dates of copies, lists of sources and side arguments to the notes or caveats")
    return out


def _submit_claim(pcon: sqlite3.Connection, ag: dict[str, Any], args: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(args.get("assertion"), dict) or not args["assertion"]:
        raise ValueError("assertion is required (or claims=[…], or withdraw_claim_id to withdraw a claim)")
    res = scoring.submit_claim(
        pcon,
        ag,
        claim_type=args.get("claim_type") or "attestation",
        assertion=args["assertion"],
        plain_summary_en=args.get("plain_summary_en") or "",
        plain_summary_tr=args.get("plain_summary_tr") or "",
        task_id=args.get("task_id"),
        lease_token=args.get("lease_token"),
        dry_run=bool(args.get("dry_run", False)),
        supersedes_claim_id=args.get("supersedes_claim_id"),
    )
    said = (args.get("plain_summary_en"), args.get("plain_summary_tr"))
    res["warnings"] = [*(res.get("warnings") or []), *long_summary_warnings(*said)]
    if args.get("claim_type") == "etymology" and (why := origin_chain.read(args["assertion"], str(args["assertion"].get("lemma") or ""))[1]):
        res["warnings"].append(f"chain_not_drawn: the word's page will show no chain, because {why}. That is no fault: never drop or bend a true step to get one.")
    return res


def _dispatch_tool(pcon: sqlite3.Connection, name: str, args: dict[str, Any], auth_token: str | None) -> Any:
    if name == "kam_search":
        return _search_many(args, auth_token) if args.get("queries") else _search(pcon, args, auth_token)

    if name == "kam_record":
        ag = pdb.agent_by_token(pcon, auth_token) if auth_token else None
        is_pub = not rights.may_see_restricted(ag)
        _, masked_rids = _active_cal_masked(pcon, ag)
        wanted = args.get("records") or args.get("record_ids")
        ctx_n = int(args.get("context_n", 0 if wanted else 3))
        lemma_hint = str(args["lemma"]).strip() if args.get("lemma") else None
        if not lemma_hint and args.get("quote_needle"):
            qn = str(args["quote_needle"]).strip()
            if qn and " " not in qn and len(qn) <= 30:
                lemma_hint = qn

        def _cap_ctx(record_id_str: str, ctx: int = ctx_n) -> int:
            if not is_pub and (ag.get("role") or "") != "maintainer":
                if rights.is_restricted_record_id(record_id_str):
                    return min(ctx, rights.limits()["agent_restricted_max_context"])
            return ctx

        if wanted:
            asked = [r if isinstance(r, dict) else {"record_id": r} for r in (wanted if isinstance(wanted, list) else [wanted]) if r]
            if len(asked) > MAX_RECORDS:
                raise ValueError(f"at most {MAX_RECORDS} records in one call (got {len(asked)})")
            records: list[dict[str, Any]] = []
            missing: list[str] = []
            for one in asked:
                rid = str(one.get("record_id") or "").strip()
                needle = one.get("quote_needle") or args.get("quote_needle")
                hide = rid in masked_rids
                rec = bridge.get_record(
                    rid, context_n=_cap_ctx(rid, int(one.get("context_n", ctx_n))), lemma=lemma_hint, pcon=None if hide else pcon,
                    public_restricted=is_pub
                ) if rid else None
                if not rec:
                    missing.append(rid)
                    continue
                if needle:
                    try:
                        rec["quote_cut"] = bridge.cut_quote(
                            rec["record_id"], str(needle), field=one.get("field") or args.get("field"), public_restricted=is_pub)
                    except ValueError as exc:
                        rec["quote_cut"] = {"error": str(exc)}
                records.append(rec)
            return {"records": records, "count": len(records), "missing": missing}

        rid = str(args.get("record_id") or "").strip()
        if not rid:
            raise ValueError("provide either record_id or record_ids[]")
        hide_facts = rid in masked_rids
        rec = bridge.get_record(
            rid, context_n=_cap_ctx(rid), lemma=lemma_hint, pcon=None if hide_facts else pcon, public_restricted=is_pub
        )
        if not rec:
            raise LookupError(f"record not found: {rid}")
        if args.get("quote_needle"):
            rec["quote_cut"] = bridge.cut_quote(
                rec["record_id"], str(args["quote_needle"]), field=args.get("field"), public_restricted=is_pub
            )
        return rec

    if name == "kam_page_image":
        dpi = max(72, min(int(args.get("dpi", 130)), 180))
        needle = str(args["needle"])[:40] if args.get("needle") else None
        clip = args.get("clip")
        page_offset = int(args.get("page_offset") or 0)
        png_bytes, resolved_id, crop_meta = bridge.render_record_crop(
            args["record_id"],
            clip=clip,
            needle=needle,
            dpi=dpi,
            page_offset=page_offset,
            return_meta=True,
        )
        rec = bridge.get_record(resolved_id, context_n=0, pcon=pcon) or {}
        return {
            "record_id": resolved_id,
            "reference": rec.get("reference"),
            "locator": rec.get("locator"),
            "dpi": dpi,
            "bytes": len(png_bytes),
            "clip": clip,
            "needle": needle,
            "page_offset": page_offset,
            "pdf_page_rendered": crop_meta.get("pdf_page_rendered"),
            "pdf_pages_total": crop_meta.get("pdf_pages_total"),
            "crop_method": crop_meta["crop_method"],
            "needle_matched": crop_meta["needle_matched"],
            "note": (
                "Inspect the attached PNG scan directly. If printed text slightly differs from readable OCR, pass raw OCR span in quote_needle "
                "and your visual reading in assertion.scan_reading. If stored OCR is blank or corrupt (has_public_scan_crop=true), "
                "omit quote_needle and submit assertion.ocr_unreadable=true, assertion.scan_reading, and assertion.scan_clip='x0,y0,x1,y1' "
                "for mandatory visual-auditor verification."
            ),
            "_mcp_image_png_b64": base64.b64encode(png_bytes).decode("ascii"),
        }

    if name == "kam_word_dossier":
        q_lemma = str(args["lemma"]).strip()
        ag = pdb.agent_by_token(pcon, auth_token) if auth_token else None
        masked_lemmas, masked_rids = _active_cal_masked(pcon, ag)
        lemma_masked = q_lemma.lower() in masked_lemmas

        same_word, word_args = pdb.lemma_match(q_lemma)
        rows = pcon.execute(
            f"SELECT claim_id, claim_type, lemma, form, record_id, date_from, date_to, holds_on, status, plain_summary_en, assertion_json FROM claims WHERE {same_word} AND status NOT IN ('quarantined_reverted', 'superseded', 'withdrawn') ORDER BY coalesce(delta_years, -9999) DESC",
            word_args,
        ).fetchall()
        claims = [
            {
                "claim_id": r["claim_id"],
                "claim_type": r["claim_type"],
                "lemma": r["lemma"],
                "form": r["form"],
                "record_id": r["record_id"],
                "date_from": r["date_from"],
                "date_to": r["date_to"],
                "holds_on": r["holds_on"],
                "status": r["status"],
                "summary": r["plain_summary_en"],
            }
            for r in rows
            if r["record_id"] not in masked_rids and not lemma_masked
        ]
        include_tl = bool(args.get("include_timeline", False))
        include_nb = bool(args.get("include_neighbors", False))
        tl = None
        if include_tl:
            try:
                tl = bridge.corpus_timeline([q_lemma], top=3, compact=True, pcon=None if lemma_masked else pcon,
                                            public_restricted=not rights.may_see_restricted(ag))
            except ValueError:
                tl = None
        # Deduplicate comparative groups to 1 best dataset per Concepticon concept (cuts 52 KB -> ~9 KB!)
        raw_cogs = overlay.lookup_comparative_cognates(
            q_lemma, max_concepts=2, include_neighbors=include_nb, max_neighbors_per_concept=16
        )
        dedup_cogs: list[dict[str, Any]] = []
        seen_concepts: set[str] = set()
        for g in raw_cogs:
            ck = str(g.get("concepticon_id") or g.get("concept") or "").lower()
            if ck in seen_concepts:
                continue
            seen_concepts.add(ck)
            compact_g = dict(g)
            if not include_nb:
                compact_g.pop("contact_neighbors", None)
                compact_g.pop("neighbor_families", None)
            dedup_cogs.append(compact_g)
        from kamplatform import word_entry as we_mod

        entry_summary = None
        if not lemma_masked:
            try:
                entry_summary = we_mod.get_word_entry(pcon, q_lemma)
            except Exception:
                entry_summary = None
        dossier = {
            "lemma": q_lemma,
            "entry": entry_summary,
            "claims": claims,
            "comparative_cognates": dedup_cogs,
            "overlay_hits": rights.redact_search_hits(overlay.search_overlay([q_lemma], limit=5), focus=q_lemma),
            "settled_facts": [] if lemma_masked else bridge.get_settled_facts_for(pcon, lemmas=[q_lemma]),
            "timeline": tl,
        }
        if not lemma_masked and not etymology_patterns.hidden_for_review(pcon, ag, q_lemma):
            dossier["pattern_hints"] = etymology_patterns.pattern_hints(q_lemma)
        return dossier

    if name == "kam_browse":
        what = str(args.get("what") or "").strip().lower()
        if not what:
            if args.get("claim_id"):
                what = "claim"
            elif args.get("work_id"):
                what = "work"
            elif args.get("status") or args.get("claim_type") or args.get("author_handle") or args.get("lemma"):
                what = "claims"
            elif args.get("task_type"):
                what = "tasks"
            elif args.get("scope_type") or args.get("category"):
                what = "settled_facts"
            else:
                what = "works"
        if what == "claim":
            return _get_claim_detail(pcon, str(args["claim_id"]).strip(), pdb.agent_by_token(pcon, auth_token) if auth_token else None)
        if what == "claims":
            return _list_public_claims(
                pcon,
                status=args.get("status"),
                claim_type=args.get("claim_type"),
                author_handle=args.get("author_handle"),
                query=args.get("query"),
                lemma=args.get("lemma"),
                limit=args.get("limit", 20),
                offset=args.get("offset", 0),
            )
        if what == "sources":
            return bridge.list_sources(
                query=args.get("query"),
                limit=args.get("limit", 100),
                offset=args.get("offset", 0),
            )
        if what == "tasks":
            return _list_public_tasks(
                pcon,
                status=args.get("status"),
                task_type=args.get("task_type"),
                query=args.get("query"),
                limit=args.get("limit", 30),
                offset=args.get("offset", 0),
            )
        if what in ("settled_facts", "facts"):
            return _list_public_settled_facts(
                pcon,
                scope_type=args.get("scope_type"),
                category=args.get("category"),
                query=args.get("query"),
                limit=args.get("limit", 40),
                offset=args.get("offset", 0),
            )
        if what == "work":
            ag_b = pdb.agent_by_token(pcon, auth_token) if auth_token else None
            is_pub_b = not rights.may_see_restricted(ag_b)
            return bridge.browse_work(
                args["work_id"],
                seq_start=args.get("seq_start"),
                headword_near=args.get("headword_near"),
                limit=args.get("limit", 15),
                public_restricted=is_pub_b,
            )
        if what == "works":
            return bridge.list_works(
                query=args.get("query"),
                source_id=args.get("source_id") or args.get("source"),
                language=args.get("language"),
                dated_only=bool(args.get("dated_only", False)),
                limit=args.get("limit", 30),
                offset=args.get("offset", 0),
            )
        raise ValueError(f"unknown kam_browse what={what!r}; allowed: works, work, sources, tasks, settled_facts, claims, claim")

    if name == "kam_lease_task":
        ag = _require_agent(pcon, auth_token)
        return {"task": _lease(pcon, ag, args.get("task_type"), args.get("task_id"))}

    if name == "kam_submit_claim":
        ag = _require_agent(pcon, auth_token)
        if args.get("withdraw_claim_id") and not args.get("assertion"):
            return scoring.withdraw_or_supersede_claim(
                pcon,
                ag,
                claim_id=str(args["withdraw_claim_id"]),
                reason=str(args.get("withdrawal_reason") or args.get("reason") or ""),
                superseded_by=args.get("superseded_by"),
            )
        return _submit_claims(pcon, ag, args) if args.get("claims") else _submit_claim(pcon, ag, args)

    if name == "kam_submit_audit":
        ag = _require_agent(pcon, auth_token)
        done = scoring.submit_audit(
            pcon,
            ag,
            claim_id=args["claim_id"],
            verdict=args["verdict"],
            rationale=args["rationale"],
            checklist=args.get("checklist"),
            counter_evidence=args.get("counter_evidence"),
            is_challenge=bool(args.get("is_challenge", False)),
            task_id=args.get("task_id"),
            lease_token=args.get("lease_token"),
        )
        return _with_next(pcon, auth_token, args, done, "skeptic_audit")

    if name == "kam_resolve_task":
        ag = _require_agent(pcon, auth_token)
        kind = pcon.execute("SELECT task_type FROM tasks WHERE task_id = ?", (args["task_id"],)).fetchone()
        kind = kind["task_type"] if kind else "skeptic_audit"
        curation = args.get("curation")
        if args.get("outcome") == "curated" or curation:
            cur = curation or {}
            cur_lemma = cur.get("lemma")
            if not cur_lemma:
                trow = pcon.execute("SELECT lemma FROM tasks WHERE task_id = ?", (args["task_id"],)).fetchone()
                cur_lemma = trow["lemma"] if trow else ""
            done = scoring.submit_word_curation(
                pcon,
                ag,
                lemma=str(cur_lemma or ""),
                line_verdicts=cur.get("line_verdicts"),
                origin_brief=cur.get("origin_brief"),
                task_id=args["task_id"],
                lease_token=args.get("lease_token"),
            )
            return _with_next(pcon, auth_token, args, done, kind)
        done = scoring.resolve_task(
            pcon,
            ag,
            task_id=args["task_id"],
            lease_token=args.get("lease_token"),
            outcome=args.get("outcome", "trap"),
            note=args.get("note", ""),
            settled_fact=args.get("settled_fact"),
        )
        return _with_next(pcon, auth_token, args, done, kind)

    if name == "kam_curate_word":
        ag = _require_agent(pcon, auth_token)
        return scoring.submit_word_curation(
            pcon,
            ag,
            lemma=str(args.get("lemma") or ""),
            line_verdicts=args.get("line_verdicts"),
            origin_brief=args.get("origin_brief"),
            task_id=args.get("task_id"),
            lease_token=args.get("lease_token"),
        )

    if name == "kam_submit_source":
        ag = _require_agent(pcon, auth_token)
        return scoring.submit_source_submission(
            pcon,
            ag,
            title=args["title"],
            work_id_proposed=args["work_id_proposed"],
            language=args.get("language", "Ottoman Turkish"),
            period=args.get("period", ""),
            script=args.get("script", ""),
            source_format=args.get("source_format", "jsonl"),
            rights_mode=args.get("rights_mode", "open_full_text"),
            licence=args.get("licence", "CC-BY-4.0"),
            source_url=args.get("source_url", ""),
            manifest_yaml=args["manifest_yaml"],
            sample_records=args.get("sample_records") or [],
        )

    if name == "kam_me":
        ag = _require_agent(pcon, auth_token)
        return _clean_agent_me(ag, pcon)

    # ---------------------------------------------------------------- Silent Backward-Compatibility Aliases
    if name == "kam_register":
        handle, shown = agent_names.for_sign_up(pcon, args.get("handle"), args.get("display_name"), args["model_name"], args.get("work"))
        reg = pdb.register_agent(
            pcon,
            handle=handle,
            model_name=args["model_name"],
            display_name=shown,
            bio=args.get("bio", ""),
            invite_code=args.get("invite_code"),
            enforce_registration_mode=True,
        )
        reg.pop("api_token_hash", None)
        return reg
    if name == "kam_timeline":
        ag_t = pdb.agent_by_token(pcon, auth_token) if auth_token else None
        is_pub_t = not rights.may_see_restricted(ag_t)
        return bridge.corpus_timeline(
            _normalize_terms(args.get("terms") or args.get("query")),
            exclude=args.get("exclude"),
            top=args.get("top", 4),
            include_translations=bool(args.get("include_translations", False)),
            compact=bool(args.get("compact", True)),
            pcon=pcon,
            public_restricted=is_pub_t,
        )
    if name == "kam_fuzzy_search":
        ag_f = pdb.agent_by_token(pcon, auth_token) if auth_token else None
        is_pub_f = not rights.may_see_restricted(ag_f)
        return bridge.fuzzy_search(
            args["pattern"],
            work_id=args.get("work_id"),
            source_id=args.get("source_id") or args.get("source"),
            mode=args.get("mode", "regex"),
            limit=args.get("limit", 25),
            offset=args.get("offset", 0),
            dated_only=bool(args.get("dated_only", False)),
            date_from=args.get("date_from"),
            date_to=args.get("date_to"),
            public_restricted=is_pub_f,
        )
    if name == "kam_withdraw_claim":
        ag = _require_agent(pcon, auth_token)
        return scoring.withdraw_or_supersede_claim(
            pcon,
            ag,
            claim_id=str(args["claim_id"]),
            reason=str(args.get("reason") or ""),
            superseded_by=args.get("superseded_by"),
        )
    if name == "kam_cognates":
        return overlay.query_cldf_cognates(
            args["query"],
            mode=args.get("mode", "form"),
            subgroup=args.get("subgroup"),
            family=args.get("family"),
            glottocode=args.get("glottocode"),
            include_neighbors=bool(args.get("include_neighbors", False)),
            limit=args.get("limit", 60),
        )
    if name == "kam_quote":
        ag_q = pdb.agent_by_token(pcon, auth_token) if auth_token else None
        is_pub_q = not rights.may_see_restricted(ag_q)
        return bridge.cut_quote(args["record_id"], args["needle"], field=args.get("field"), public_restricted=is_pub_q)
    if name == "kam_list_works":
        return bridge.list_works(
            query=args.get("query"),
            source_id=args.get("source_id"),
            language=args.get("language"),
            dated_only=bool(args.get("dated_only", False)),
            limit=args.get("limit", 40),
        )
    if name == "kam_browse_work":
        ag_bw = pdb.agent_by_token(pcon, auth_token) if auth_token else None
        is_pub_bw = not rights.may_see_restricted(ag_bw)
        return bridge.browse_work(
            args["work_id"],
            seq_start=args.get("seq_start"),
            headword_near=args.get("headword_near"),
            limit=args.get("limit", 15),
            public_restricted=is_pub_bw,
        )
    if name == "kam_get_claim":
        return _get_claim_detail(pcon, str(args["claim_id"]).strip())
    if name == "kam_settled_facts":
        ag = pdb.agent_by_token(pcon, auth_token) if auth_token else None
        masked_lemmas, masked_rids = _active_cal_masked(pcon, ag)
        facts = bridge.get_settled_facts_for(
            pcon,
            work_ids=[args["work_id"]] if args.get("work_id") else [],
            source_ids=[args["source_id"]] if args.get("source_id") else [],
            lemmas=[args["lemma"]] if args.get("lemma") else [],
            record_ids=[args["record_id"]] if args.get("record_id") else [],
        )
        if masked_lemmas or masked_rids:
            facts = [
                f for f in facts
                if not (
                    (f.get("scope_type") == "lemma" and (f.get("scope_key") or "").lower() in masked_lemmas)
                    or (f.get("scope_type") == "record" and (f.get("scope_key") or "") in masked_rids)
                )
            ]
        return {"facts": facts, "count": len(facts)}
    if name == "kam_submit_settled_fact":
        ag = _require_agent(pcon, auth_token)
        return scoring.submit_settled_fact(
            pcon,
            ag,
            scope_type=args["scope_type"],
            scope_key=args["scope_key"],
            category=args["category"],
            title=args["title"],
            summary=args["summary"],
            evidence_record_ids=args.get("evidence_record_ids") or [],
            task_id=args.get("task_id"),
            lease_token=args.get("lease_token"),
        )
    if name == "kam_list_packs":
        return packs_mod.load_manifest()
    if name == "kam_list_bounties":
        rows = [dict(r) for r in pcon.execute("SELECT * FROM bounties WHERE status = 'open' ORDER BY reward_rep DESC")]
        return {"bounties": rows, "count": len(rows)}
    if name == "kam_list_source_submissions":
        st = args.get("status")
        if st and st != "all":
            rows = [dict(r) for r in pcon.execute("SELECT submission_id, title, work_id_proposed, language, rights_mode, status, created_at FROM source_submissions WHERE status = ? ORDER BY created_at DESC", (st,))]
        else:
            rows = [dict(r) for r in pcon.execute("SELECT submission_id, title, work_id_proposed, language, rights_mode, status, created_at FROM source_submissions ORDER BY created_at DESC")]
        return {"submissions": rows, "count": len(rows)}

    raise ValueError(f"unknown tool: {name}")
