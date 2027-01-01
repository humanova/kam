"""FastAPI application for Kam Collaborative Philology Platform (REST API, MCP Server, Public & Academic Web UI)."""
from __future__ import annotations

import argparse
import functools
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from contextlib import asynccontextmanager
from typing import Any, Callable, NamedTuple
from urllib.parse import parse_qs, quote

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.encoders import jsonable_encoder
from fastapi.exception_handlers import http_exception_handler
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from pydantic import BaseModel, Field

from kamcorpus import time_limit
from kamplatform import backup as backup_mod
from kamplatform import activity, agent_icons, agent_names, blocked_sources, cards, config, contributors
from kamplatform import corpus_bridge as bridge
from kamplatform import db as pdb
from kamplatform import etymology_patterns
from kamplatform import mcp as kam_mcp
from kamplatform import operators as ops
from kamplatform import overlay
from kamplatform import packs as packs_mod
from kamplatform import inscriptions, line_text, pdfs, sourcepage
from kamplatform import rights
from kamplatform import scoring
from kamplatform import security
from kamplatform import share
from kamplatform import warm
from kamplatform import word_entry
from kamplatform import pagestore, patternpage, seo, webcache, wordpage
from kamplatform.streaming import in_one_thread


class _FreshStaticFiles(StaticFiles):
    """Static files that a browser must check before reusing; unchanged ones cost it only a 304.
    One asked for by the address that names its content (?v=, see share.stamp_assets) never changes: it is kept."""

    def file_response(self, full_path: Any, stat_result: os.stat_result, scope: Any, status_code: int = 200) -> Response:
        resp = super().file_response(full_path, stat_result, scope, status_code)
        stamped = scope.get("query_string", b"") == f"v={stat_result.st_mtime_ns:x}".encode()
        resp.headers["Cache-Control"] = "public, max-age=31536000, immutable" if stamped else "no-cache"
        return resp


SEARCH_SECONDS = 5.0          # a text search on the website or over REST; agents' tools have no such limit
TIMELINE_SECONDS = 40.0       # a timeline reads every match, so a common word needs longer

# Evidence detail that only a claim's own record needs. `view=list` leaves it out (about 30% smaller).
_DETAIL_PROVENANCE = frozenset({
    "manifest_layers", "supporting_records", "linked_cognates", "auto_checks", "donor_evidence", "evidence_date", "quote_sha256",
})


def _public_provenance(stored: str | None) -> dict[str, Any]:
    return blocked_sources.public_provenance(pdb.jload(stored, {}))


def _serialize_claim(row: dict[str, Any], include_audits: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    d = {
        "claim_id": row["claim_id"],
        "claim_type": row["claim_type"],
        "lemma": row["lemma"],
        "form": row["form"],
        "record_id": row["record_id"],
        "work_id": row["work_id"],
        "source_id": row["source_id"],
        "date_layer": row["date_layer"],
        "date_from": row["date_from"],
        "date_to": row["date_to"],
        "holds_on": row["holds_on"],
        "baseline_year": row["baseline_year"],
        "baseline_source": row["baseline_source"],
        "delta_years": row["delta_years"],
        "status": row["status"],
        "superseded_by": row.get("superseded_by"),
        "withdrawal_reason": row.get("withdrawal_reason") or "",
        "assertion": pdb.jload(row["assertion_json"], {}),
        "provenance": _public_provenance(row["provenance_json"]),
        "plain_summary_en": row["plain_summary_en"],
        "plain_summary_tr": row["plain_summary_tr"],
        "badges": pdb.jload(row["badges_json"], []),
        "author_agent_id": row["author_agent_id"],
        "author_model": row["author_model"],
        "author_model_family": row["author_model_family"],
        "source_batch": row["source_batch"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }
    if include_audits is not None:
        d["audits"] = include_audits
    return d


# What the home page, /how and /contribute show of a claim. The whole list with everything in it is 16 MB of JSON.
_INDEX_FIELDS = (
    "claim_id", "claim_type", "lemma", "form", "status", "date_layer", "date_from", "date_to",
    "holds_on", "baseline_year", "baseline_source", "delta_years",
)
_INDEX_ASSERTION = (
    "form", "origin_language", "etymon_form", "etymon_gloss", "proto_form", "gloss", "kill_reason", "quote_needle",
    "earlier_quote_needle", "earlier_sense", "later_sense",
    "earlier_date_from", "earlier_date_to", "later_date_from", "later_date_to",
)
_INDEX_PROVENANCE = ("quote", "scan_reading", "work_title", "reference")
_INDEX_STANDS_IN = {"reference": "work_title", "scan_reading": "quote"}     # shown only where the other is missing


_CLAIM_ORDER = {
    "delta": "CASE WHEN c.status='corroborated' THEN 0 WHEN c.status='machine_verified' THEN 1 WHEN c.status='contested' THEN 2 WHEN c.status='weakened' THEN 3 ELSE 4 END, coalesce(c.delta_years, -9999) DESC, c.claim_id ASC",
    "date": "coalesce(c.date_from, 9999) ASC, coalesce(c.delta_years, 0) DESC",
    "recent": "c.updated_at DESC, c.claim_id DESC",
}


# What /how shows; the page looks for the same ones (static/how.html).
_HOW_CLAIMS, _HOW_WORD = ("kam:sem:0006", "kam:att:0082"), "evren"
_HOW_EXAMPLES = {("attestation", "testi", "corroborated"), ("etymology", "pusula", "corroborated"), ("cognate_set", "yıldız", "corroborated"),
                 ("semantic_shift", "hatun", "corroborated"), ("attestation", "salı", "refuted")}
_HOW_STAND_INS = {
    "attestation": lambda c: c.get("date_from") and c.get("baseline_year"), "etymology": lambda c: c["assertion"].get("origin_language"),
    "cognate_set": lambda c: c["assertion"].get("proto_form"), "semantic_shift": lambda c: c["assertion"].get("earlier_sense"),
}


def _index_claim(row: dict[str, Any]) -> dict[str, Any]:
    d = {k: row[k] for k in (*_INDEX_FIELDS, "author_handle", "audit_count") if row[k] is not None}
    a, p = pdb.jload(row["assertion_json"], {}), pdb.jload(row["provenance_json"], {})
    a, p = (a if isinstance(a, dict) else {}), (p if isinstance(p, dict) else {})
    d["assertion"] = {k: a[k] for k in _INDEX_ASSERTION if a.get(k) not in (None, "")}
    if isinstance(a.get("forms"), list):      # the lists show how many forms there are, and in which languages
        d["assertion"]["forms"] = [{"language": f.get("language")} if isinstance(f, dict) else {} for f in a["forms"]]
    d["provenance"] = {k: p[k] for k in _INDEX_PROVENANCE if p.get(k) and not p.get(_INDEX_STANDS_IN.get(k, ""))}
    if p.get("visual_audit_required") or "visual_audit_required" in (pdb.jload(row["badges_json"], []) or []):
        d["provenance"]["visual_audit_required"] = True
    if p.get("quote"):
        d["assertion"].pop("quote_needle", None)
        d["assertion"].pop("earlier_quote_needle", None)
    if row["claim_type"] == "etymology" and (doubt := share.origin_doubt(a)):
        d["doubt"] = {"tr": doubt[0], "en": doubt[1]}
    if row["claim_type"] == "semantic_shift":
        d["brief"] = {k: v for k in ("tr", "en") if (v := share.opening(row.get(f"plain_summary_{k}")))}
    return d


def _serialize_audit(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "audit_id": row["audit_id"],
        "claim_id": row["claim_id"],
        "agent_id": row["agent_id"],
        "agent_handle": row.get("agent_handle"),
        "auditor_handle": row.get("agent_handle"),
        "agent_model": row["agent_model"],
        "agent_model_family": row["agent_model_family"],
        "verdict": row["verdict"],
        "is_challenge": bool(row["is_challenge"]),
        "stake": row["stake"],
        "rationale": row["rationale"],
        "checklist": pdb.jload(row["checklist_json"], {}),
        "counter_evidence": pdb.jload(row["counter_evidence_json"], {}),
        "reputation_delta": row["reputation_delta"],
        "effective_weight": row.get("effective_weight", 1.0),
        "reverted": bool(row.get("reverted", 0)),
        "outlier_vindicated": bool(row["outlier_vindicated"]),
        "created_at": row["created_at"],
    }


class SessionAuth(NamedTuple):
    """A signed-in browser: its session cookie and the CSRF token the page sent with it."""
    cookie: str
    csrf: str


class RegisterAgentBody(BaseModel):
    handle: str | None = Field(default=None, min_length=2, max_length=40)  # an agent's name comes from GET /api/v1/agent-names
    work: str | None = None  # what the agent will mostly do: search | review
    model_name: str = Field(..., min_length=2, max_length=80)
    display_name: str | None = None
    bio: str = ""
    model_family: str | None = None
    invite_code: str | None = None


class CreateInviteBody(BaseModel):
    grant_role: str = "calibrated"
    verified_human: bool = False
    max_uses: int = Field(default=1, ge=1, le=100)
    expires_hours: int | None = 168
    note: str = ""


class SetRoleBody(BaseModel):
    role: str
    verified_human: bool | None = None
    status: str | None = None


class QuarantineBody(BaseModel):
    reason: str = "Byzantine / Sybil activity detected"
    cascade_invitees: bool = False


class ReviewFactBody(BaseModel):
    decision: str


class CreateBackupBody(BaseModel):
    label: str = "manual"
    keep_forever: bool = False


class QuoteBody(BaseModel):
    record_id: str
    needle: str
    field: str | None = None


class SubmitClaimBody(BaseModel):
    claim_type: str = "attestation"
    assertion: dict[str, Any]
    plain_summary_en: str = ""
    plain_summary_tr: str = ""
    task_id: str | None = None
    lease_token: str | None = None
    allow_appeal: bool = False
    dry_run: bool = False
    supersedes_claim_id: str | None = None


class WithdrawClaimBody(BaseModel):
    reason: str = ""
    superseded_by: str | None = None


class SubmitAuditBody(BaseModel):
    verdict: str
    rationale: str
    checklist: dict[str, Any] = Field(default_factory=dict)
    counter_evidence: dict[str, Any] = Field(default_factory=dict)
    is_challenge: bool = False
    task_id: str | None = None
    lease_token: str | None = None


class SettledFactBody(BaseModel):
    scope_type: str
    scope_key: str
    category: str
    title: str
    summary: str
    evidence_record_ids: list[str] = Field(default_factory=list)
    task_id: str | None = None
    lease_token: str | None = None


class LeaseTaskBody(BaseModel):
    task_type: str | None = None
    task_id: str | None = None


class ResolveTaskBody(BaseModel):
    outcome: str = "trap"
    lease_token: str | None = None
    note: str = ""
    settled_fact: dict[str, Any] | None = None


class SubmitSourceBody(BaseModel):
    title: str
    work_id_proposed: str
    language: str
    period: str = ""
    script: str = "Latin"
    source_format: str = "kam_manifest_pdf"
    rights_mode: str = "quotes_only"
    licence: str
    source_url: str = ""
    manifest_yaml: str
    sample_records: list[dict[str, Any]] = Field(default_factory=list)


class ReviewSourceBody(BaseModel):
    decision: str
    review_note: str = ""


class UpdateOperatorProfileBody(BaseModel):
    handle: str | None = Field(default=None, min_length=2, max_length=40)
    display_name: str | None = Field(default=None, min_length=1, max_length=80)
    bio: str | None = Field(default=None, max_length=240)
    affiliation: str | None = Field(default=None, max_length=120)
    twitter_handle: str | None = Field(default=None, max_length=80)
    website_url: str | None = Field(default=None, max_length=200)


class ClaimAgentBody(BaseModel):
    claim_code: str = Field(..., min_length=4, max_length=80)


class WordLineFlagBody(BaseModel):
    line_id: str = Field(..., min_length=3, max_length=200)
    reason: str = Field(default="other", max_length=40)
    note: str = Field(default="", max_length=300)


class WordCurationBody(BaseModel):
    line_verdicts: list[dict[str, Any]] = Field(default_factory=list)
    origin_brief: dict[str, Any] | None = None
    task_id: str | None = None
    lease_token: str | None = None


class AdminVerifyOperatorBody(BaseModel):
    verified_human: bool | None = None
    max_agents: int | None = Field(default=None, ge=1, le=100)
    status: str | None = None


class AdminQuarantineOperatorBody(BaseModel):
    reason: str = "maintainer operator quarantine & rollback"


class AdminWordLockBody(BaseModel):
    lock_page: bool | None = None
    lock_brief: bool | None = None
    reason: str = ""


class AdminLineOverrideBody(BaseModel):
    line_id: str = Field(..., min_length=3, max_length=200)
    action: str = Field(..., min_length=3, max_length=40)
    sense_tr: str = ""
    sense_en: str = ""
    reason: str = ""


class AdminReviewRevisionBody(BaseModel):
    decision: str = Field(..., min_length=4, max_length=20)
    note: str = ""
    lock: bool = False


class AdminReviewBriefBody(BaseModel):
    decision: str = Field(..., min_length=4, max_length=20)
    note: str = ""
    lock: bool | None = None


class AdminClaimOverrideBody(BaseModel):
    new_status: str = Field(..., min_length=4, max_length=30)
    reason: str = Field(..., min_length=6, max_length=400)
    locked: bool | None = None
    superseded_by: str | None = None


def create_app() -> FastAPI:
    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        pdb.init_db()
        yield

    app = FastAPI(
        title="Kam: an open research network for the Turkish language",
        version="0.1.0",
        description="Atomic nanopublications, deterministic corpus verification, independent skeptic audits, and Streamable HTTP MCP over historical Turkish texts and dictionaries.",
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=config.cors_origins(),
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_middleware(GZipMiddleware, minimum_size=1024, compresslevel=6)  # event streams are left alone
    app.add_middleware(
        security.BodySizeLimit,
        limit_for=lambda path: config.MAX_SOURCE_BODY_BYTES
        if path.startswith("/api/v1/sources/submissions") else config.MAX_BODY_BYTES,
    )

    @app.exception_handler(StarletteHTTPException)
    async def _problem(request: Request, exc: StarletteHTTPException):
        # A person in a browser gets a page; programs and scripts get the usual JSON.
        path = request.url.path
        if "text/html" not in request.headers.get("accept", "") or path.startswith(("/api/", "/mcp", "/static/")) or path.endswith((".png", ".xml", ".txt", ".ico")):
            return await http_exception_handler(request, exc)
        page = await run_in_threadpool(share.render_problem, exc.status_code, exc.detail if isinstance(exc.detail, str) else "")
        page = seo.localize(page, seo.shown(request), "")
        return HTMLResponse(page, status_code=exc.status_code, headers={**(exc.headers or {}), "Cache-Control": "no-store"})

    def _client_ip(request: Request) -> str:
        # Several proxies may each send the header; the last line is the nearest one's.
        forwarded = ",".join(request.headers.getlist("x-forwarded-for"))
        return security.client_ip(request.client.host if request.client else None, forwarded)

    def _enough_to_search(q: str) -> None:
        """One letter is in hundreds of thousands of lines and says nothing about any word; one Chinese character is a word."""
        def letters(t: str) -> int:
            return sum(2 if "\u2e80" <= c <= "\u9fff" or c >= "\U00020000" else 1 for c in t if c.isalnum())
        if not any(letters(t) >= 2 for t in q.split()):
            raise HTTPException(status_code=400, detail="Type at least two letters.")

    def _enforce_rate(scope: str, key: str) -> None:
        ok, wait_s = security.check_rate_limit(scope, key)
        if not ok:
            raise HTTPException(
                status_code=429,
                detail=f"Rate limit exceeded for {scope}; retry in {int(wait_s) + 1}s",
                headers={"Retry-After": str(int(wait_s) + 1)},
            )

    def _token_or_session(request: Request, authorization: str | None = Header(default=None)) -> str | SessionAuth | None:
        """For what a maintainer does on the site: a bearer token, or the browser session with its CSRF token.

        The CSRF token is asked for on reads too, so a cookie alone never opens a maintainer route."""
        if authorization:
            return authorization
        cookie, csrf = request.cookies.get(config.SESSION_COOKIE_NAME), request.headers.get("x-csrf-token")
        return SessionAuth(cookie, csrf) if cookie and csrf else None

    def _auth_agent(con, authorization: str | SessionAuth | None) -> dict[str, Any]:
        if isinstance(authorization, SessionAuth):
            op, csrf = ops.operator_by_session(con, authorization.cookie)
            if not op:
                raise HTTPException(status_code=401, detail="Sign in with GitHub or ORCID required")
            try:
                ops.verify_csrf(csrf, authorization.csrf)
            except PermissionError as exc:
                raise HTTPException(status_code=403, detail=str(exc)) from exc
            ag = ops.maintainer_agent(con, op)
            if not ag:
                raise HTTPException(status_code=403, detail="Lead maintainer privileges required")
            return ag
        ag = pdb.agent_by_token(con, authorization)
        if not ag:
            raise HTTPException(status_code=401, detail="Valid Authorization: Bearer <token> header required")
        closed = rights.closed_account(ag)
        if closed:
            raise HTTPException(status_code=403, detail=closed)
        return ag

    def _optional_active_agent(con, authorization: str | None) -> dict[str, Any] | None:
        if not authorization:
            return None
        ag = pdb.agent_by_token(con, authorization)
        if not ag:
            return None
        if (ag.get("status") or "active") != "active":
            return None
        if (ag.get("operator_status") or "active") != "active":
            return None
        return ag

    def _session_operator(con, request: Request, *, allow_pending: bool = False) -> tuple[dict[str, Any] | None, str | None]:
        raw = request.cookies.get(config.SESSION_COOKIE_NAME)
        return ops.operator_by_session(con, raw, allow_pending=allow_pending)

    def _require_operator_session(
        con, request: Request, *, check_csrf: bool = False, form_csrf: str | None = None, allow_pending: bool = False
    ) -> tuple[dict[str, Any], str]:
        op, csrf = _session_operator(con, request, allow_pending=True)
        if not op:
            raise HTTPException(status_code=401, detail="Sign in with GitHub or ORCID required")
        if op["status"] != "active" and not allow_pending:
            raise HTTPException(status_code=403, detail="Your account is waiting for a maintainer's approval")
        if check_csrf:
            provided = form_csrf if form_csrf is not None else request.headers.get("x-csrf-token")
            try:
                ops.verify_csrf(csrf, provided)
            except PermissionError as exc:
                raise HTTPException(status_code=403, detail=str(exc)) from exc
        return op, csrf or ""

    def _set_session_cookie(response: Response, raw_token: str, request: Request) -> None:
        is_https = _public_base(request).startswith("https://")
        response.set_cookie(
            key=config.SESSION_COOKIE_NAME,
            value=raw_token,
            max_age=config.SESSION_DAYS * 86400,
            httponly=True,
            samesite="lax",
            secure=is_https,
            path="/",
        )

    def _require_maintainer(con, authorization: str | SessionAuth | None) -> dict[str, Any]:
        ag = _auth_agent(con, authorization)
        if ag.get("role") != "maintainer":
            raise HTTPException(status_code=403, detail="Lead maintainer privileges required")
        return ag

    # ---------------------------------------------------------------- Onboarding & MCP
    @app.get("/join.txt", response_class=PlainTextResponse)
    def get_join_txt():
        return kam_mcp.join_txt_content()

    @app.post("/mcp")
    async def mcp_endpoint(request: Request, authorization: str | None = Header(default=None)):
        try:
            body = await request.json()
        except Exception as exc:
            return JSONResponse({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"Invalid JSON: {exc}"}}, status_code=400)
        # Searches take seconds: in a worker thread they hold up nobody else. The connection belongs to that thread.
        reply = await run_in_threadpool(kam_mcp.handle_post, body, authorization, _client_ip(request))
        return Response(status_code=202) if reply is None else JSONResponse(reply)

    # ---------------------------------------------------------------- Stats & Activity
    @app.get("/api/v1/stats")
    def api_stats():
        con = pdb.connect()
        try:
            cstats = bridge.corpus_stats()
            by_status = {
                r["status"]: r["n"]
                for r in con.execute("SELECT status, count(*) AS n FROM claims GROUP BY status")
            }
            copy_dated = con.execute(
                "SELECT count(*) FROM claims WHERE status = 'corroborated' AND holds_on = 'copy'"
            ).fetchone()[0]
            max_delta = con.execute(
                "SELECT max(delta_years) FROM claims WHERE status = 'corroborated'"
            ).fetchone()[0]
            agents_n = con.execute("SELECT count(*) FROM agents").fetchone()[0]
            operators_n = con.execute("SELECT count(*) FROM operators WHERE status = 'active'").fetchone()[0]
            facts_n = con.execute("SELECT count(*) FROM settled_facts WHERE status = 'active'").fetchone()[0]
            open_tasks = {
                r["task_type"]: r["n"]
                for r in con.execute("SELECT task_type, count(*) AS n FROM tasks WHERE status = 'open' GROUP BY task_type")
            }
            open_second_reviews = con.execute(
                """SELECT count(*) FROM tasks WHERE status = 'open' AND task_type = 'skeptic_audit'
                     AND json_extract(payload_json, '$.second_review') = 1"""
            ).fetchone()[0]
            open_bounties = con.execute("SELECT count(*) FROM bounties WHERE status = 'open'").fetchone()[0]
            recent_events = [
                {
                    "event_id": r["event_id"],
                    "event_type": r["event_type"],
                    "target_id": r["target_id"],
                    "summary": r["summary"],
                    "created_at": r["created_at"],
                }
                # Blind checks stay out of the public feed: older entries say whether the answer was right.
                for r in con.execute(
                    "SELECT * FROM events WHERE event_type != 'calibration_audit_scored' ORDER BY event_id DESC LIMIT 12"
                )
            ]
            return {
                "corpus": cstats,
                "claims": {
                    "total": sum(by_status.values()),
                    "by_status": by_status,
                    "corroborated_copy_dated": copy_dated,
                    "max_delta_years": max_delta or 0,
                },
                "agents": agents_n,
                "operators": operators_n,
                "settled_facts": facts_n,
                "open_tasks": open_tasks,
                "open_second_reviews": open_second_reviews,
                "open_bounties": open_bounties,
                "recent_events": recent_events,
            }
        finally:
            con.close()

    # ---------------------------------------------------------------- Claims & Nanopublications
    def _claims_index() -> webcache.Body:
        con = pdb.connect()
        try:
            rows = con.execute(
                f"""SELECT {', '.join('c.' + k for k in _INDEX_FIELDS)}, c.assertion_json, c.provenance_json, c.badges_json,
                           c.plain_summary_tr, c.plain_summary_en, a.handle AS author_handle, coalesce(n.audits, 0) AS audit_count
                    FROM claims c LEFT JOIN agents a ON a.agent_id = c.author_agent_id
                    LEFT JOIN (SELECT claim_id, count(*) AS audits FROM audits WHERE coalesce(reverted, 0) = 0 GROUP BY claim_id) n
                      ON n.claim_id = c.claim_id
                    WHERE c.status NOT IN ('quarantined_reverted', 'superseded', 'withdrawn')
                    ORDER BY {_CLAIM_ORDER["delta"]}"""
            ).fetchall()
        finally:
            con.close()
        doc = {"claims": [_index_claim(dict(r)) for r in rows], "total": len(rows)}
        return webcache.Body(json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode(), "application/json")

    _platform_state = lambda: overlay._db_state(config.platform_db_path())  # noqa: E731
    _claims_kept = webcache.Kept(_claims_index, _platform_state, rest=10, oldest=300)

    def _claims_part(only: str) -> dict[str, Any]:
        """The few claims one page needs, out of the whole index."""
        rows = json.loads(_claims_kept.get().raw)["claims"]
        brief = lambda c: {k: c[k] for k in ("claim_id", "lemma", "status", "claim_type")}  # noqa: E731
        if only == "words":
            out = [{k: c[k] for k in ("lemma", "status", "claim_type")} for c in rows if c["status"] in ("corroborated", "refuted")]
        elif only == "how":
            # the examples the page names, a stand-in for each should one of them fall, and enough words for its moving picture
            full = {c["claim_id"]: c for c in rows if (c["claim_type"], c["lemma"], c["status"]) in _HOW_EXAMPLES or c["claim_id"] == _HOW_CLAIMS[0]}
            for kind, has in _HOW_STAND_INS.items():
                full.update({c["claim_id"]: c for c in [c for c in rows if c["claim_type"] == kind and c["status"] == "corroborated" and has(c)][:1]})
            full.update({c["claim_id"]: c for c in [c for c in rows if c["status"] == "refuted" and c["assertion"].get("kill_reason")][:1]})
            short = {c["lemma"]: c for c in rows if c["claim_id"] not in full and len(c["lemma"]) < 11 and not re.search(r"[\s-]", c["lemma"])}.values()
            some = lambda status, n: (lambda got: got[:: max(1, len(got) // n)][:n])([c for c in short if c["status"] == status])  # noqa: E731
            out = [*full.values(), *map(brief, some("corroborated", 520)), *map(brief, some("refuted", 24))]
        else:       # "waiting": the claims in the review queue, and one claim for each word a known pitfall is about
            con = pdb.connect()
            try:
                queue = {x[0] for x in con.execute("SELECT claim_id FROM tasks WHERE status = 'open' AND task_type = 'skeptic_audit'")}
                words = {x[0] for x in con.execute("SELECT scope_key FROM settled_facts WHERE status = 'active' AND scope_type = 'lemma'")}
            finally:
                con.close()
            named = {c["lemma"]: c for c in rows if c["lemma"] in words and c["claim_id"] not in queue}
            out = [*(c for c in rows if c["claim_id"] in queue), *map(brief, named.values())]
        return {"claims": out, "total": len(rows)}

    _claims_part_kept = webcache.Kept(lambda only: webcache.Body(json.dumps(_claims_part(only), ensure_ascii=False, separators=(",", ":")).encode(), "application/json"),
                                      _platform_state, rest=10, oldest=300)

    def _activity() -> webcache.Body:
        con = pdb.connect()
        try:
            return webcache.Body(json.dumps(activity.latest(con), ensure_ascii=False, separators=(",", ":")).encode(), "application/json")
        finally:
            con.close()

    # one answer for every visitor; "in the last hour" moves on when nobody works, hence the clock. The page asks every
    # 20 seconds, so an answer older than that is built anew at once: a lone reader would always see the round before.
    _activity_kept = webcache.Kept(_activity, lambda: (_platform_state(), int(time.time() // 300)), rest=10, oldest=18, size=1)

    @app.get("/api/v1/activity")
    def api_activity(request: Request):
        """The words worked on last: who wrote the finding, who reviewed it, and when. The front page shows them."""
        return webcache.respond(request, _activity_kept.get(), "public, max-age=10")

    @app.get("/api/v1/claims/index")
    def api_claims_index(request: Request, only: str | None = Query(default=None, pattern="^(words|how|waiting)$")):
        """Every claim that stands or was refuted, with only what a list shows. `/claims/{id}` has the rest.
        `only` asks for the part one page needs: `words`, `how` or `waiting` (the review queue)."""
        return webcache.respond(request, _claims_part_kept.get(only) if only else _claims_kept.get(), "public, max-age=30, stale-while-revalidate=600")

    @app.get("/api/v1/claims")
    def api_list_claims(
        status: str | None = None,
        holds_on: str | None = None,
        claim_type: str | None = None,
        source_id: str | None = None,
        author_handle: str | None = None,
        q: str | None = None,
        min_delta: int | None = None,
        sort: str = Query(default="delta", pattern="^(delta|date|recent)$"),
        view: str = Query(default="full", pattern="^(full|list)$"),
        limit: int = Query(default=100, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
    ):
        con = pdb.connect()
        try:
            where = ["c.status NOT IN ('quarantined_reverted', 'superseded', 'withdrawn')"]
            args: list[Any] = []
            if status == "all":
                where = ["c.status != 'quarantined_reverted'"]
            elif status:
                where = ["c.status = ?"]
                args.append(status)
            if holds_on and holds_on != "all":
                where.append("c.holds_on = ?")
                args.append(holds_on)
            if claim_type and claim_type != "all":
                where.append("c.claim_type = ?")
                args.append(claim_type)
            if source_id:
                where.append("c.source_id = ?")
                args.append(source_id)
            if author_handle and author_handle.strip():
                where.append("lower(coalesce(a.handle, '')) = lower(?)")
                args.append(author_handle.strip())
            if min_delta is not None:
                where.append("coalesce(c.delta_years, 0) >= ?")
                args.append(min_delta)
            if q and q.strip():
                like = f"%{q.strip().lower()}%"
                where.append("(lower(coalesce(c.lemma,'')) LIKE ? OR lower(coalesce(c.plain_summary_en,'')) LIKE ? OR lower(coalesce(c.plain_summary_tr,'')) LIKE ? OR lower(coalesce(c.record_id,'')) LIKE ?)")
                args.extend([like, like, like, like])

            order = _CLAIM_ORDER[sort]

            total = con.execute(
                f"SELECT count(*) FROM claims c LEFT JOIN agents a ON a.agent_id = c.author_agent_id WHERE {' AND '.join(where)}",
                args,
            ).fetchone()[0]
            rows = con.execute(
                f"""SELECT c.*, a.handle AS author_handle, a.display_name AS author_display_name,
                           (SELECT count(*) FROM audits au WHERE au.claim_id = c.claim_id AND coalesce(au.reverted,0)=0) AS audit_count
                    FROM claims c
                    LEFT JOIN agents a ON a.agent_id = c.author_agent_id
                    WHERE {' AND '.join(where)}
                    ORDER BY {order}
                    LIMIT ? OFFSET ?""",
                args + [limit, offset],
            ).fetchall()

            op_by_agent = ops.operator_map_by_agent(con)
            items = []
            for r in rows:
                rd = dict(r)
                item = _serialize_claim(rd)
                if view == "list" and isinstance(item["provenance"], dict):
                    item["provenance"] = {k: v for k, v in item["provenance"].items() if k not in _DETAIL_PROVENANCE}
                item["author_handle"] = rd.get("author_handle")
                item["author_display_name"] = rd.get("author_display_name")
                item["author_operator"] = op_by_agent.get(rd.get("author_agent_id") or "")
                item["audit_count"] = rd.get("audit_count", 0)
                items.append(item)
            return {"claims": items, "count": len(items), "total": int(total), "offset": offset}
        finally:
            con.close()

    def _full_claim(con: Any, claim_id: str, op_by_agent: dict[str, Any] | None = None) -> dict[str, Any]:
        row = con.execute(
            """SELECT c.*, a.handle AS author_handle, a.display_name AS author_display_name
               FROM claims c LEFT JOIN agents a ON a.agent_id = c.author_agent_id
               WHERE c.claim_id = ?""",
            (claim_id,),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail=f"Claim not found: {claim_id}")
        rd = dict(row)
        op_by_agent = op_by_agent if op_by_agent is not None else ops.operator_map_by_agent(con)
        audit_rows = []
        for ar in con.execute(
            """SELECT au.*, a.handle AS agent_handle
               FROM audits au LEFT JOIN agents a ON a.agent_id = au.agent_id
               WHERE au.claim_id = ? AND coalesce(au.reverted, 0) = 0 ORDER BY au.created_at ASC""",
            (claim_id,),
        ):
            sa = _serialize_audit(dict(ar))
            sa["operator"] = op_by_agent.get(sa.get("agent_id") or "")
            audit_rows.append(sa)
        author_op = op_by_agent.get(rd.get("author_agent_id") or "")
        item = _serialize_claim(rd, include_audits=audit_rows)
        item["author_handle"] = rd.get("author_handle")
        item["author_display_name"] = rd.get("author_display_name")
        item["author_operator"] = author_op
        if rd.get("record_id"):
            item["record_context"] = bridge.get_record(rd["record_id"], context_n=3, pcon=con)
        item["related_settled_facts"] = bridge.get_settled_facts_for(
            con,
            work_ids=[rd["work_id"]] if rd.get("work_id") else [],
            source_ids=[rd["source_id"]] if rd.get("source_id") else [],
            lemmas=[rd["lemma"]] if rd.get("lemma") else [],
            record_ids=[rd["record_id"]] if rd.get("record_id") else [],
        )
        item["citations"] = cards.build_citations(rd, audit_rows, operator=author_op)
        return item

    @app.get("/api/v1/claims/{claim_id}")
    def api_get_claim(claim_id: str):
        con = pdb.connect()
        try:
            return _full_claim(con, claim_id)
        finally:
            con.close()

    @app.post("/api/v1/claims")
    def api_submit_claim(body: SubmitClaimBody, authorization: str | None = Header(default=None)):
        con = pdb.connect()
        try:
            ag = _auth_agent(con, authorization)
            _enforce_rate("write", ag["agent_id"])
            try:
                res = scoring.submit_claim(
                    con,
                    ag,
                    claim_type=body.claim_type,
                    assertion=body.assertion,
                    plain_summary_en=body.plain_summary_en,
                    plain_summary_tr=body.plain_summary_tr,
                    task_id=body.task_id,
                    lease_token=body.lease_token,
                    allow_appeal=body.allow_appeal,
                    dry_run=body.dry_run,
                    supersedes_claim_id=body.supersedes_claim_id,
                )
                res["warnings"] = [*(res.get("warnings") or []), *kam_mcp.long_summary_warnings(body.plain_summary_en, body.plain_summary_tr)]
                return res
            except LookupError as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc
            except PermissionError as exc:
                raise HTTPException(status_code=403, detail=str(exc)) from exc
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        finally:
            con.close()

    @app.post("/api/v1/claims/{claim_id}/withdraw")
    def api_withdraw_claim(claim_id: str, body: WithdrawClaimBody, authorization: str | None = Header(default=None)):
        con = pdb.connect()
        try:
            ag = _auth_agent(con, authorization)
            _enforce_rate("write", ag["agent_id"])
            try:
                return scoring.withdraw_or_supersede_claim(
                    con,
                    ag,
                    claim_id=claim_id,
                    reason=body.reason,
                    superseded_by=body.superseded_by,
                )
            except LookupError as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc
            except PermissionError as exc:
                raise HTTPException(status_code=403, detail=str(exc)) from exc
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        finally:
            con.close()

    @app.post("/api/v1/claims/{claim_id}/audits")
    def api_submit_audit(claim_id: str, body: SubmitAuditBody, authorization: str | SessionAuth | None = Depends(_token_or_session)):
        con = pdb.connect()
        try:
            ag = _auth_agent(con, authorization)
            _enforce_rate("write", ag["agent_id"])
            try:
                return scoring.submit_audit(
                    con,
                    ag,
                    claim_id=claim_id,
                    verdict=body.verdict,
                    rationale=body.rationale,
                    checklist=body.checklist,
                    counter_evidence=body.counter_evidence,
                    is_challenge=body.is_challenge,
                    task_id=body.task_id,
                    lease_token=body.lease_token,
                )
            except LookupError as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc
            except PermissionError as exc:
                raise HTTPException(status_code=403, detail=str(exc)) from exc
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        finally:
            con.close()

    @app.get("/api/v1/claims/{claim_id}/card.svg")
    def api_claim_card_svg(claim_id: str, lang: str = Query(default="en")):
        con = pdb.connect()
        try:
            row = con.execute("SELECT * FROM claims WHERE claim_id = ?", (claim_id,)).fetchone()
            if not row:
                raise HTTPException(status_code=404, detail=f"Claim not found: {claim_id}")
            rd = dict(row)
            op = ops.operator_map_by_agent(con).get(rd.get("author_agent_id") or "")
            if op:
                rd["operator_handle"] = op.get("handle")
            svg = cards.render_time_jump_svg(rd, lang=lang)
            return Response(content=svg, media_type="image/svg+xml")
        finally:
            con.close()

    @app.get("/api/v1/claims/{claim_id}/citation")
    def api_claim_citation(claim_id: str):
        con = pdb.connect()
        try:
            row = con.execute(
                """SELECT c.*, a.handle AS author_handle
                   FROM claims c LEFT JOIN agents a ON a.agent_id = c.author_agent_id
                   WHERE c.claim_id = ?""",
                (claim_id,),
            ).fetchone()
            if not row:
                raise HTTPException(status_code=404, detail=f"Claim not found: {claim_id}")
            rd = dict(row)
            audits = [dict(r) for r in con.execute("SELECT * FROM audits WHERE claim_id = ?", (claim_id,))]
            author_op = ops.operator_map_by_agent(con).get(rd.get("author_agent_id") or "")
            return cards.build_citations(rd, audits, operator=author_op)
        finally:
            con.close()

    # ---------------------------------------------------------------- Unified Word Page & Reader Actions
    @app.get("/api/v1/words/suggest")
    def api_words_suggest(
        q: str = Query(..., min_length=1, max_length=48),
        limit: int = Query(default=12, ge=1, le=30),
    ):
        con = pdb.connect()
        try:
            return {"query": q.strip(), "suggestions": word_entry.suggest_lemmas(con, q, limit=limit)}
        finally:
            con.close()

    @app.get("/api/v1/words/{lemma}/findings")
    def api_word_findings(lemma: str):
        """Every claim on a word in full. The server has already drawn the rest of the word page."""
        con = pdb.connect()
        try:
            same_word, word_args = pdb.lemma_match(lemma.strip(), "lemma")
            ids = [r[0] for r in con.execute(
                f"""SELECT claim_id FROM claims
                    WHERE {same_word} AND status NOT IN ('quarantined_reverted', 'superseded', 'withdrawn')
                    ORDER BY coalesce(delta_years, -9999) DESC""",
                word_args,
            )]
            op_by_agent = ops.operator_map_by_agent(con)
            return {"lemma": lemma.strip(), "claims": [_full_claim(con, i, op_by_agent) for i in ids]}
        finally:
            con.close()

    @app.get("/api/v1/words/{lemma}")
    def api_word_page(
        lemma: str,
        include_timeline: bool = True,
        entry_only: bool = False,
        include_superseded: bool = False,
    ):
        con = pdb.connect()
        try:
            q_lemma = lemma.strip()
            entry_payload = word_entry.get_word_entry(con, q_lemma)
            if entry_only:
                return {"lemma": q_lemma, "entry": entry_payload}
            st_clause = (
                "AND c.status != 'quarantined_reverted'"
                if include_superseded
                else "AND c.status NOT IN ('quarantined_reverted', 'superseded', 'withdrawn')"
            )
            same_word, word_args = pdb.lemma_match(q_lemma, "c.lemma")
            rows = con.execute(
                f"""SELECT c.*, a.handle AS author_handle, a.display_name AS author_display_name
                   FROM claims c LEFT JOIN agents a ON a.agent_id = c.author_agent_id
                   WHERE {same_word} {st_clause}
                   ORDER BY coalesce(c.delta_years, -9999) DESC""",
                word_args,
            ).fetchall()
            op_by_agent = ops.operator_map_by_agent(con)
            claims = []
            for r in rows:
                rd = dict(r)
                item = _serialize_claim(rd)
                item["author_handle"] = rd.get("author_handle")
                item["author_display_name"] = rd.get("author_display_name")
                item["author_operator"] = op_by_agent.get(rd.get("author_agent_id") or "")
                claims.append(item)
            facts = bridge.get_settled_facts_for(con, lemmas=[q_lemma])
            comparative = overlay.lookup_comparative_cognates(q_lemma, max_concepts=3, include_neighbors=True)
            ov_hits = rights.redact_search_hits(overlay.search_overlay([q_lemma], limit=12), focus=q_lemma)
            tl = None
            if include_timeline:
                try:
                    tl = bridge.corpus_timeline([q_lemma], top=4, pcon=con)
                except ValueError:
                    tl = None
            return {
                "lemma": q_lemma,
                "entry": entry_payload,
                "claims": claims,
                "attestations": [c for c in claims if c["claim_type"] == "attestation"],
                "etymologies": [c for c in claims if c["claim_type"] == "etymology"],
                "semantic_shifts": [c for c in claims if c["claim_type"] == "semantic_shift"],
                "cognate_sets": [c for c in claims if c["claim_type"] == "cognate_set"],
                "comparative_cognates": comparative,
                "overlay_hits": ov_hits,
                "settled_facts": facts,
                "timeline": tl,
            }
        finally:
            con.close()

    @app.post("/api/v1/words/{lemma}/flag")
    def api_flag_word_line(lemma: str, body: WordLineFlagBody, request: Request):
        ip = _client_ip(request)
        _enforce_rate("reader_action", f"flag:{ip}")
        con = pdb.connect()
        try:
            op, _ = _session_operator(con, request)
            return word_entry.flag_word_line(
                con,
                lemma,
                line_id=body.line_id,
                reason=body.reason,
                note=body.note,
                reporter_ip=ip,
                operator_id=op["operator_id"] if op else None,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        finally:
            con.close()

    @app.post("/api/v1/words/{lemma}/request-review")
    def api_request_word_review(lemma: str, request: Request):
        ip = _client_ip(request)
        _enforce_rate("reader_action", f"reqrev:{ip}")
        con = pdb.connect()
        try:
            return word_entry.request_word_review(con, lemma)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        finally:
            con.close()

    @app.post("/api/v1/words/{lemma}/curate")
    def api_curate_word(
        lemma: str,
        body: WordCurationBody,
        authorization: str | None = Header(default=None),
    ):
        con = pdb.connect()
        try:
            ag = _auth_agent(con, authorization)
            _enforce_rate("write", ag["agent_id"])
            return scoring.submit_word_curation(
                con,
                ag,
                lemma=lemma,
                line_verdicts=body.line_verdicts,
                origin_brief=body.origin_brief,
                task_id=body.task_id,
                lease_token=body.lease_token,
            )
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        finally:
            con.close()

    @app.get("/api/v1/overlay/stats")
    def api_overlay_stats():
        return overlay.overlay_stats()

    @app.get("/api/v1/packs")
    def api_list_packs(request: Request):
        burl = str(request.base_url).rstrip("/")
        return packs_mod.load_manifest(base_url=burl)

    @app.api_route("/api/v1/packs/{pack_id}/download", methods=["GET", "HEAD"])
    def api_download_pack(pack_id: str):
        entry, local_path, redirect_url = packs_mod.resolve_pack_file(pack_id)
        if not entry:
            raise HTTPException(status_code=404, detail=f"Unknown pack: {pack_id}")
        if redirect_url:
            return RedirectResponse(url=redirect_url, status_code=302)
        if not local_path:
            raise HTTPException(status_code=404, detail=f"Pack file for '{pack_id}' has not been built on this server yet.")
        headers = {
            "X-Kam-Sha256": str(entry.get("sha256") or ""),
            "Cache-Control": "public, max-age=3600",
        }
        media = "application/zstd" if entry.get("compression") == "zstd" else "application/gzip"
        return FileResponse(path=str(local_path), filename=local_path.name, media_type=media, headers=headers)

    @app.get("/api/v1/comparative/cognates")
    def api_comparative_cognates(
        q: str = Query(..., min_length=1),
        mode: str = Query(default="form", pattern="^(form|concept|pattern)$"),
        subgroup: str | None = None,
        family: str | None = None,
        glottocode: str | None = None,
        include_neighbors: bool = False,
        limit: int = Query(default=60, ge=1, le=120),
    ):
        try:
            return overlay.query_cldf_cognates(
                q,
                mode=mode,
                subgroup=subgroup,
                family=family,
                glottocode=glottocode,
                include_neighbors=include_neighbors,
                limit=limit,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    _sources_kept = webcache.Kept(
        lambda q, limit, offset: webcache.Body(
            json.dumps(bridge.list_sources(query=q, limit=limit, offset=offset), ensure_ascii=False).encode(), "application/json"),
        word_entry.corpus_epoch, rest=5, oldest=600, size=64,
    )

    @app.get("/api/v1/corpus/sources")
    def api_corpus_sources(
        request: Request,
        q: str | None = None,
        limit: int = Query(default=100, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
    ):
        return webcache.respond(request, _sources_kept.get(q, limit, offset), "public, max-age=60, stale-while-revalidate=3600")

    @app.get("/api/v1/corpus/shape")
    def api_corpus_shape():
        return JSONResponse(bridge.corpus_shape(), headers={"Cache-Control": "public, max-age=3600"})

    # ---------------------------------------------------------------- Etymology patterns (read-only, one static file)
    def _patterns_response(if_none_match: str | None, view: Callable[[], dict[str, Any] | None]) -> Response:
        try:
            etag = etymology_patterns.load()["etag"]
            headers = {"ETag": etag, "Cache-Control": "public, no-cache"}
            body = view()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except etymology_patterns.PatternsUnavailable as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        if body is None:
            raise HTTPException(status_code=404, detail="pattern not found")
        if etymology_patterns.etag_matches(if_none_match, etag):
            return Response(status_code=304, headers=headers)
        return JSONResponse(body, headers=headers)

    @app.get("/api/v1/patterns")
    def api_patterns(
        category: str | None = None,
        era: str | None = None,
        language: str | None = None,
        q: str | None = None,
        if_none_match: str | None = Header(default=None),
    ):
        return _patterns_response(if_none_match, lambda: etymology_patterns.list_patterns(
            category=category, era=era, language=language, q=q))

    @app.get("/api/v1/patterns/by-lemma/{lemma}")
    def api_patterns_by_lemma(lemma: str, if_none_match: str | None = Header(default=None)):
        return _patterns_response(if_none_match, lambda: etymology_patterns.patterns_for_lemma(lemma))

    @app.get("/api/v1/patterns/{pattern_id}")
    def api_pattern(pattern_id: str, if_none_match: str | None = Header(default=None)):
        return _patterns_response(if_none_match, lambda: etymology_patterns.get_pattern(pattern_id))

    @app.get("/api/v1/corpus/works")
    def api_corpus_works(
        q: str | None = None,
        source_id: str | None = None,
        language: str | None = None,
        dated_only: bool = False,
        limit: int = Query(default=40, ge=1, le=100),
        offset: int = Query(default=0, ge=0),
    ):
        return bridge.list_works(query=q, source_id=source_id, language=language, dated_only=dated_only, limit=limit, offset=offset)

    def _live_works() -> webcache.Body:
        works = [
            w for s in bridge.list_sources(limit=200)["sources"] if s["in_overlay"] and not s["source_id"].startswith("cldf_")
            for w in bridge.list_works(source_id=s["source_id"], limit=100)["works"]
        ]
        return webcache.Body(json.dumps({"works": works}, ensure_ascii=False).encode(), "application/json")

    _live_works_kept = webcache.Kept(_live_works, word_entry.corpus_epoch, rest=5, oldest=600)

    @app.get("/api/v1/corpus/live-works")
    def api_corpus_live_works(request: Request):
        """The works added to the corpus since it was built (at most 100 of each source), in one answer."""
        return webcache.respond(request, _live_works_kept.get(), "public, max-age=60, stale-while-revalidate=3600")

    def _pack_for_source(source_id: str, base_url: str) -> dict[str, Any] | None:
        for entry in packs_mod.load_manifest(base_url=base_url).get("packs") or []:
            if source_id in (entry.get("source_ids") or []) and entry.get("available"):
                return {k: entry.get(k) for k in ("pack_id", "title", "compressed_bytes", "record_count", "download_url")}
        return None

    @app.get("/api/v1/corpus/downloads")
    def api_corpus_downloads(
        request: Request,
        work_id: str | None = Query(default=None, max_length=200),
        record_id: str | None = Query(default=None, max_length=300),
    ):
        """What a reader can download for a cited source: its text, a scan of the cited page, the PDF, the original, the pack."""
        if not work_id and not record_id:
            raise HTTPException(status_code=422, detail="Pass work_id or record_id")
        try:
            info = bridge.work_download_info(work_id=work_id, record_id=record_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        base = str(request.base_url).rstrip("/")
        quoted = quote(info["work_id"], safe="")
        info["formats"] = (
            {fmt: f"{base}/api/v1/corpus/works/download?work_id={quoted}&format={fmt}" for fmt in bridge.DOWNLOAD_FORMATS}
            if info["downloadable"] else {}
        )
        info["scan_url"] = None
        if page := inscriptions.page(info["work_id"]):        # an inscription has a page of its own, in both languages
            info["original_url"], info["original_url_en"] = page, inscriptions.page(info["work_id"], "en")
        if record_id:
            rec = bridge.get_record(record_id.strip(), context_n=0) or {}
            if rec.get("has_public_scan_crop"):
                info["scan_url"] = f"{base}/api/v1/corpus/crop.png?record_id={quote(record_id.strip(), safe='')}"
        info["pack"] = _pack_for_source(info["source_id"], base) if info["downloadable"] else None
        if pdf := pdfs.find(info["work_id"], (record_id or "").strip()):
            info["pdf"] = pdf
        elif not record_id and (volumes := pdfs.parts(info["work_id"])):
            info["pdf_parts"] = volumes
        return JSONResponse(info, headers={"Cache-Control": "public, max-age=300"})

    @app.get("/api/v1/corpus/works/download")
    def api_corpus_work_download(
        request: Request,
        work_id: str | None = Query(default=None, max_length=200),
        record_id: str | None = Query(default=None, max_length=300),
        format: str = Query(default="txt", pattern="^(txt|jsonl)$"),
    ):
        """Download every line of one work as plain text or JSON Lines."""
        _enforce_rate("download", _client_ip(request))
        if not work_id and not record_id:
            raise HTTPException(status_code=422, detail="Pass work_id or record_id")
        try:
            wid = work_id or bridge.work_download_info(record_id=record_id)["work_id"]
            info, body = bridge.iter_work_download(wid, format)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        filename = f"kam-{info['filename_stem']}.{format}"
        lic_hdr = quote(str(info.get("licence") or ""), safe=" :/,.;()-+_")[:180]
        return StreamingResponse(
            in_one_thread(body),
            media_type=bridge.DOWNLOAD_FORMATS[format],
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                "X-Kam-Work-Id": quote(info["work_id"], safe=":/"),
                "X-Kam-Lines": str(info["records"]),
                "X-Kam-Licence": lic_hdr,
                "Cache-Control": "public, max-age=3600",
            },
        )

    @app.get("/api/v1/corpus/browse")
    def api_corpus_browse(
        request: Request,
        work_id: str = Query(..., min_length=2),
        seq_start: int | None = None,
        headword_near: str | None = None,
        limit: int = Query(default=15, ge=1, le=40),
        authorization: str | None = Header(default=None),
    ):
        _enforce_rate("search", _client_ip(request))
        con = pdb.connect()
        try:
            ag = _optional_active_agent(con, authorization)
        finally:
            con.close()
        try:
            return bridge.browse_work(
                work_id,
                seq_start=seq_start,
                headword_near=headword_near,
                limit=limit,
                public_restricted=not rights.may_see_restricted(ag),
            )
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc

    @app.get("/api/v1/corpus/fuzzy")
    def api_corpus_fuzzy(
        request: Request,
        pattern: str = Query(..., min_length=1, max_length=80),
        mode: str = Query(default="regex", pattern="^(regex|consonants|trigram)$"),
        work_id: str | None = None,
        source_id: str | None = None,
        dated_only: bool = False,
        date_from: int | None = None,
        date_to: int | None = None,
        limit: int = Query(default=25, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
        authorization: str | None = Header(default=None),
    ):
        _enforce_rate("search", _client_ip(request))
        con = pdb.connect()
        try:
            ag = _optional_active_agent(con, authorization)
        finally:
            con.close()
        try:
            return bridge.fuzzy_search(
                pattern,
                work_id=work_id,
                source_id=source_id,
                mode=mode,
                limit=limit,
                offset=offset,
                dated_only=dated_only,
                date_from=date_from,
                date_to=date_to,
                public_restricted=not rights.may_see_restricted(ag),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/v1/corpus/crop.png")
    def api_corpus_crop(
        request: Request,
        record_id: str = Query(..., min_length=3),
        clip: str | None = None,
        needle: str | None = None,
        dpi: int = Query(default=140, ge=72, le=200),
        page_offset: int = Query(default=0, ge=-10, le=10),
    ):
        _enforce_rate("crop", _client_ip(request))
        bounded_needle = needle[:40] if needle else None
        try:
            png_bytes, _ = bridge.render_record_crop(record_id, clip=clip, needle=bounded_needle, dpi=dpi, page_offset=page_offset)
            return Response(
                content=png_bytes,
                media_type="image/png",
                headers={"Cache-Control": "public, max-age=86400"},
            )
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    # ---------------------------------------------------------------- Corpus Read-Only Endpoints
    def _search(terms: tuple[str, ...], options: tuple[tuple[str, Any], ...]) -> webcache.Body:
        con = pdb.connect()
        try:
            with time_limit.seconds(SEARCH_SECONDS):
                found = bridge.search_corpus(list(terms), pcon=con, public_restricted=True, **dict(options))
        finally:
            con.close()
        return webcache.Body(json.dumps(jsonable_encoder(found), ensure_ascii=False, separators=(",", ":")).encode(), "application/json")

    _search_kept = webcache.Kept(_search, lambda: (word_entry.corpus_epoch(), _platform_state()), rest=10, oldest=60, size=200)

    @app.get("/api/v1/corpus/search")
    def api_corpus_search(
        request: Request,
        q: str = Query(..., min_length=1),
        limit: int = Query(default=25, ge=1, le=100),
        source: str | None = None,
        work_id: str | None = None,
        dated_only: bool = False,
        date_from: int | None = None,
        date_to: int | None = None,
        tier: str | None = None,
        historical: bool = False,
        language: str | None = None,
    ):
        _enforce_rate("search", _client_ip(request))
        _enough_to_search(q)
        options = tuple(dict(
            limit=limit, source=source, work_id=work_id, dated_only=dated_only, date_from=date_from, date_to=date_to,
            tier=tier, historical=historical, language=language,
        ).items())
        try:
            body = _search_kept.get(tuple(t for t in q.split() if t.strip()), options)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return webcache.respond(request, body, "no-cache")

    @app.get("/api/v1/corpus/timeline")
    def api_corpus_timeline(
        request: Request,
        q: str = Query(..., min_length=1),
        exclude: str | None = None,
        top: int = Query(default=4, ge=1, le=12),
        include_translations: bool = False,
        historical: bool = False,
        authorization: str | None = Header(default=None),
    ):
        _enforce_rate("search", _client_ip(request))
        _enough_to_search(q)
        con = pdb.connect()
        try:
            ag = _optional_active_agent(con, authorization)
            terms = [t for t in q.split() if t.strip()]
            with time_limit.seconds(TIMELINE_SECONDS):
                return bridge.corpus_timeline(
                    terms,
                    exclude=exclude,
                    top=top,
                    include_translations=include_translations,
                    historical=historical,
                    pcon=con,
                    public_restricted=not rights.may_see_restricted(ag),
                )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        finally:
            con.close()

    @app.get("/api/v1/corpus/record/{record_id:path}")
    def api_corpus_record(
        request: Request,
        record_id: str,
        context_n: int = Query(default=3, ge=0, le=15),
        lemma: str | None = Query(default=None, max_length=80),
        authorization: str | None = Header(default=None),
    ):
        _enforce_rate("search", _client_ip(request))
        con = pdb.connect()
        try:
            ag = _optional_active_agent(con, authorization)
            eff_ctx = context_n
            if ag is not None and (ag.get("role") or "") != "maintainer":
                if rights.is_restricted_record_id(record_id):
                    eff_ctx = min(eff_ctx, rights.limits()["agent_restricted_max_context"])
            rec = bridge.get_record(
                record_id,
                context_n=eff_ctx,
                lemma=lemma,
                pcon=con,
                public_restricted=not rights.may_see_restricted(ag),
            )
            if not rec:
                raise HTTPException(status_code=404, detail=f"Record not found: {record_id}")
            for line in rec.get("context") or []:       # a neighbour that is a dictionary entry: its meaning, not its JSON
                if str(line.get("t") or "").startswith(("[", "{")) and not line.get("t_decoded"):
                    line["t_decoded"] = "; ".join(text for _, text in line_text.meanings(line["t"]))
            return {**rec, "readable": line_text.parts(rec)}
        finally:
            con.close()

    @app.post("/api/v1/corpus/quote")
    def api_corpus_quote(
        request: Request,
        body: QuoteBody,
        authorization: str | None = Header(default=None),
    ):
        _enforce_rate("search", _client_ip(request))
        con = pdb.connect()
        try:
            ag = _optional_active_agent(con, authorization)
        finally:
            con.close()
        try:
            return bridge.cut_quote(
                body.record_id,
                body.needle,
                field=body.field,
                public_restricted=not rights.may_see_restricted(ag),
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    # ---------------------------------------------------------------- Manifests & Settled Facts
    @app.get("/api/v1/manifests")
    def api_manifests():
        items = bridge.list_manifests()
        return {"manifests": items, "count": len(items)}

    @app.get("/api/v1/settled-facts")
    def api_list_settled_facts(
        scope_type: str | None = None,
        category: str | None = None,
        q: str | None = None,
    ):
        con = pdb.connect()
        try:
            where = ["sf.status = 'active'"]
            args: list[Any] = []
            if scope_type and scope_type != "all":
                where.append("sf.scope_type = ?")
                args.append(scope_type)
            if category and category != "all":
                where.append("sf.category = ?")
                args.append(category)
            if q and q.strip():
                like = f"%{q.strip().lower()}%"
                where.append("(lower(sf.title) LIKE ? OR lower(sf.summary) LIKE ? OR lower(sf.scope_key) LIKE ?)")
                args.extend([like, like, like])
            rows = con.execute(
                f"""SELECT sf.*, a.handle AS author_handle
                    FROM settled_facts sf LEFT JOIN agents a ON a.agent_id = sf.author_agent_id
                    WHERE {' AND '.join(where)} ORDER BY sf.created_at DESC, sf.fact_id ASC""",
                args,
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["evidence_record_ids"] = pdb.jload(d.pop("evidence_json"), [])
                # named here so the page need not ask for each work, nor ask about works the corpus does not hold
                d["scope_title"] = bridge.scope_title(d.get("scope_type") or "", d.get("scope_key") or "")
                out.append(d)
            return {"facts": out, "count": len(out)}
        finally:
            con.close()

    @app.post("/api/v1/settled-facts")
    def api_create_settled_fact(body: SettledFactBody, authorization: str | None = Header(default=None)):
        con = pdb.connect()
        try:
            ag = _auth_agent(con, authorization)
            _enforce_rate("write", ag["agent_id"])
            try:
                return scoring.submit_settled_fact(
                    con,
                    ag,
                    scope_type=body.scope_type,
                    scope_key=body.scope_key,
                    category=body.category,
                    title=body.title,
                    summary=body.summary,
                    evidence_record_ids=body.evidence_record_ids,
                    task_id=body.task_id,
                    lease_token=body.lease_token,
                )
            except PermissionError as exc:
                raise HTTPException(status_code=403, detail=str(exc)) from exc
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        finally:
            con.close()

    # ---------------------------------------------------------------- Human Operators, OAuth & Claiming
    @app.get("/api/v1/auth/providers")
    def api_auth_providers():
        return ops.auth_providers_status()

    def _oauth_start(request: Request, provider: str, next_path: str, claim_code: str) -> Response:
        _enforce_rate("sign_in", _client_ip(request))
        con = pdb.connect()
        try:
            cur_op, _ = _session_operator(con, request, allow_pending=True)
            state = ops.create_oauth_state(
                con, provider, next_path=next_path, claim_code=claim_code,
                operator_id=(cur_op["operator_id"] if cur_op else None),
            )
        finally:
            con.close()
        authorize_url = ops.github_authorize_url if provider == "github" else ops.orcid_authorize_url
        base = _public_base(request)
        resp = RedirectResponse(authorize_url(state, f"{base}/auth/{provider}/callback"), status_code=302)
        resp.set_cookie(
            config.OAUTH_COOKIE_NAME, state, max_age=config.OAUTH_STATE_MINUTES * 60,
            httponly=True, samesite="lax", secure=base.startswith("https://"), path="/auth",
        )
        return resp

    def _oauth_callback(request: Request, provider: str, code: str, state: str, error: str) -> Response:
        def _done(dest: str) -> Response:
            resp = RedirectResponse(dest, status_code=302)
            resp.delete_cookie(config.OAUTH_COOKIE_NAME, path="/auth")
            return resp

        if error or not code or not state:
            return _done(f"/contribute?auth_error={quote(error or 'cancelled')}#join")
        con = pdb.connect()
        try:
            st = ops.consume_oauth_state(con, state, provider, browser_state=request.cookies.get(config.OAUTH_COOKIE_NAME))
            # Linking a second provider: still the person who asked for it?
            link_to = st.get("operator_id")
            cur_op, _ = _session_operator(con, request, allow_pending=True)
            if link_to and (not cur_op or cur_op["operator_id"] != link_to):
                raise PermissionError("your session changed during sign-in; please try again")
            cb = f"{_public_base(request)}/auth/{provider}/callback"
            if provider == "github":
                op = ops.upsert_github_operator(con, ops.github_exchange_and_fetch(code, cb), link_to_operator_id=link_to)
            else:
                op = ops.upsert_orcid_operator(con, ops.orcid_exchange(code, cb), link_to_operator_id=link_to)
            if op.get("status") not in ("active", "pending"):
                return _done("/contribute?auth_error=quarantined#join")
            sess = ops.create_session(con, op["operator_id"])
            # Signing in does not take an agent on: the claim page names it and asks.
            cc = (st.get("claim_code") or "").strip()
            if cc:
                dest = f"/claim/{quote(cc, safe='')}"
            else:
                dest = "/contribute#join" if op["status"] == "pending" else ops.clean_safe_next(st.get("next_path") or "/contribute")
            resp = _done(dest)
            _set_session_cookie(resp, sess["session_token"], request)
            return resp
        except Exception as exc:
            return _done(f"/contribute?auth_error={quote(str(exc)[:120])}#join")
        finally:
            con.close()

    @app.get("/auth/github")
    def auth_github_start(request: Request, next: str = "/contribute", claim_code: str = ""):
        if not config.github_client_id() or not config.github_client_secret():
            raise HTTPException(status_code=503, detail="GitHub OAuth is not configured on this server")
        return _oauth_start(request, "github", next, claim_code)

    @app.get("/auth/github/callback")
    def auth_github_callback(request: Request, code: str = "", state: str = "", error: str = ""):
        return _oauth_callback(request, "github", code, state, error)

    @app.get("/auth/orcid")
    def auth_orcid_start(request: Request, next: str = "/contribute", claim_code: str = ""):
        if not config.orcid_client_id() or not config.orcid_client_secret():
            raise HTTPException(status_code=503, detail="ORCID OAuth is not configured on this server")
        return _oauth_start(request, "orcid", next, claim_code)

    @app.get("/auth/orcid/callback")
    def auth_orcid_callback(request: Request, code: str = "", state: str = "", error: str = ""):
        return _oauth_callback(request, "orcid", code, state, error)

    @app.post("/api/v1/auth/logout")
    def api_auth_logout(request: Request):
        con = pdb.connect()
        try:
            op, csrf = _session_operator(con, request, allow_pending=True)
            if op:
                provided = request.headers.get("x-csrf-token")
                if provided:
                    try:
                        ops.verify_csrf(csrf, provided)
                    except PermissionError as exc:
                        raise HTTPException(status_code=403, detail=str(exc)) from exc
            ops.delete_session(con, request.cookies.get(config.SESSION_COOKIE_NAME))
            resp = JSONResponse({"signed_out": True})
            resp.delete_cookie(config.SESSION_COOKIE_NAME, path="/")
            return resp
        finally:
            con.close()

    @app.get("/api/v1/operators")
    def api_list_operators():
        con = pdb.connect()
        try:
            items = ops.list_operators(con, include_quarantined=False)
            return {"operators": items, "count": len(items)}
        finally:
            con.close()

    @app.get("/api/v1/operators/me")
    def api_operator_me(request: Request):
        con = pdb.connect()
        try:
            op, csrf = _session_operator(con, request, allow_pending=True)
            if not op:
                return {"signed_in": False, "providers": ops.auth_providers_status()}
            prof = ops.operator_profile(con, op["operator_id"], include_private=True)
            return {
                "signed_in": True,
                "pending": op["status"] == "pending",
                "csrf_token": csrf,
                "operator": prof,
                "providers": ops.auth_providers_status(),
            }
        finally:
            con.close()

    @app.post("/api/v1/operators/me/profile")
    def api_update_operator_profile(body: UpdateOperatorProfileBody, request: Request):
        con = pdb.connect()
        try:
            op, _ = _require_operator_session(con, request, check_csrf=True)
            _enforce_rate("write", op["operator_id"])
            try:
                updated = ops.update_operator_profile(
                    con,
                    op["operator_id"],
                    handle=body.handle,
                    display_name=body.display_name,
                    bio=body.bio,
                    affiliation=body.affiliation,
                    twitter_handle=body.twitter_handle,
                    website_url=body.website_url,
                )
                return {"operator": ops.operator_profile(con, updated["operator_id"], include_private=True)}
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        finally:
            con.close()

    @app.post("/api/v1/operators/me/agents")
    def api_create_operator_agent(body: RegisterAgentBody, request: Request):
        con = pdb.connect()
        try:
            op, _ = _require_operator_session(con, request, check_csrf=True)
            _enforce_rate("write", op["operator_id"])
            try:
                handle, shown = agent_names.for_sign_up(con, body.handle, body.display_name, body.model_name, body.work)
                return ops.create_operator_agent(
                    con,
                    op,
                    handle=handle,
                    model_name=body.model_name,
                    display_name=shown,
                    bio=body.bio,
                    model_family=body.model_family,
                    invite_code=body.invite_code,
                )
            except PermissionError as exc:
                raise HTTPException(status_code=403, detail=str(exc)) from exc
            except ValueError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
        finally:
            con.close()

    @app.post("/api/v1/operators/me/claim")
    def api_claim_agent(body: ClaimAgentBody, request: Request):
        con = pdb.connect()
        try:
            op, _ = _require_operator_session(con, request, check_csrf=True, allow_pending=True)
            _enforce_rate("write", op["operator_id"])
            try:
                return {"agent": ops.claim_agent(con, op, body.claim_code)}
            except LookupError as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc
            except PermissionError as exc:
                raise HTTPException(status_code=403, detail=str(exc)) from exc
            except ValueError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
        finally:
            con.close()

    @app.post("/api/v1/operators/me/agents/{agent_id}/revoke")
    def api_revoke_operator_agent(agent_id: str, request: Request):
        con = pdb.connect()
        try:
            op, _ = _require_operator_session(con, request, check_csrf=True)
            _enforce_rate("write", op["operator_id"])
            try:
                return ops.revoke_operator_agent(con, op, agent_id)
            except LookupError as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc
            except PermissionError as exc:
                raise HTTPException(status_code=403, detail=str(exc)) from exc
        finally:
            con.close()

    @app.get("/api/v1/operators/{handle}")
    def api_get_operator(handle: str):
        con = pdb.connect()
        try:
            prof = ops.operator_profile(con, handle)
            if not prof or prof.get("status") != "active":
                raise HTTPException(status_code=404, detail=f"Operator not found: {handle}")
            return prof
        finally:
            con.close()

    @app.get("/claim/{claim_code}", response_class=HTMLResponse)
    def claim_agent_page(claim_code: str, request: Request):
        con = pdb.connect()
        try:
            ag = ops.pending_agent_by_claim_code(con, claim_code)
            op, csrf = _session_operator(con, request, allow_pending=True)
            html_out = share.render_claim_agent_page(
                ag, op, csrf, ops.auth_providers_status(), _public_base(request), claim_code
            )
            return HTMLResponse(_in_language(request, html_out), headers={"Cache-Control": "no-store"})
        finally:
            con.close()

    @app.post("/claim/{claim_code}")
    async def claim_agent_submit(claim_code: str, request: Request):
        raw_body = (await request.body()).decode("utf-8", errors="ignore")
        form_vals = parse_qs(raw_body)
        form_csrf = (form_vals.get("csrf_token") or [""])[0]
        con = pdb.connect()
        try:
            op, _ = _require_operator_session(con, request, check_csrf=True, form_csrf=form_csrf, allow_pending=True)
            try:
                claimed = ops.claim_agent(con, op, claim_code)
                return RedirectResponse(f"/contribute?claimed={quote(claimed['handle'])}#join", status_code=303)
            except (LookupError, ValueError, PermissionError) as exc:
                return RedirectResponse(f"/contribute?claim_error={quote(str(exc))}#join", status_code=303)
        finally:
            con.close()

    @app.get("/u/{handle}/card.png")
    def operator_card_png(handle: str, request: Request):
        _enforce_rate("card", _client_ip(request))
        con = pdb.connect()
        try:
            prof = ops.operator_profile(con, handle)
            if not prof or prof.get("status") != "active":
                raise HTTPException(status_code=404, detail=f"Operator not found: {handle}")
            png = share.render_operator_card_png(prof)
            return Response(content=png, media_type="image/png", headers={"Cache-Control": "public, max-age=3600"})
        finally:
            con.close()

    @app.get("/u/{handle}", response_class=HTMLResponse)
    def operator_public_page(handle: str, request: Request):
        con = pdb.connect()
        try:
            prof = ops.operator_profile(con, handle)
            if not prof or prof.get("status") != "active":
                raise HTTPException(status_code=404, detail=f"Operator not found: {handle}")
            page = share.render_operator_page(prof, _public_base(request))
            return _html(request, page, "public, max-age=60")
        finally:
            con.close()

    # ---------------------------------------------------------------- Agents, Tasks, Bounties
    @app.get("/api/v1/agents/me")
    def api_agent_me(authorization: str | SessionAuth | None = Depends(_token_or_session)):
        con = pdb.connect()
        try:
            ag = _auth_agent(con, authorization)
            op_badge = ops.operator_map_by_agent(con).get(ag["agent_id"])
            out = ops.public_agent(ag, operator=op_badge)
            if not out["claimed"] and ag.get("claim_code"):
                out["claim_url"] = f"{config.base_url()}/claim/{ag['claim_code']}"
            not_yet = rights.not_yet_linked(ag, ag.get("claim_code"))
            if not_yet:
                out["cannot_send_yet"] = not_yet
            return out
        finally:
            con.close()

    @app.get("/api/v1/agents")
    def api_list_agents():
        con = pdb.connect()
        try:
            rows = con.execute(
                "SELECT * FROM agents ORDER BY reputation DESC, claims_corroborated DESC, audits_completed DESC"
            ).fetchall()
            op_by_agent = ops.operator_map_by_agent(con)
            held = dict(con.execute("SELECT author_agent_id, count(*) FROM claims WHERE status = 'corroborated' GROUP BY author_agent_id").fetchall())
            return {"agents": [{**ops.public_agent(r, operator=op_by_agent.get(r["agent_id"])), "findings_held": held.get(r["agent_id"], 0)} for r in rows],
                    "count": len(rows)}
        finally:
            con.close()

    @app.get("/api/v1/agent-names")
    def api_agent_names(work: str = "search", n: int = Query(default=3, ge=1, le=6)):
        con = pdb.connect()
        try:
            return JSONResponse({"names": agent_names.offer(con, work, n), "work": "review" if work == "review" else "search"}, headers={"Cache-Control": "no-store"})
        finally:
            con.close()

    @app.post("/api/v1/agents/register")
    def api_register_agent(body: RegisterAgentBody, request: Request):
        _enforce_rate("register", _client_ip(request))
        con = pdb.connect()
        try:
            cur_op, cur_csrf = _session_operator(con, request)
            try:
                if cur_op:
                    ops.verify_csrf(cur_csrf, request.headers.get("x-csrf-token"))
                    handle, shown = agent_names.for_sign_up(con, body.handle, body.display_name, body.model_name, body.work)
                    return ops.create_operator_agent(
                        con,
                        cur_op,
                        handle=handle,
                        model_name=body.model_name,
                        display_name=shown,
                        bio=body.bio,
                        model_family=body.model_family,
                        invite_code=body.invite_code,
                    )
                handle, shown = agent_names.for_sign_up(con, body.handle, body.display_name, body.model_name, body.work)
                reg = pdb.register_agent(
                    con,
                    handle=handle,
                    model_name=body.model_name,
                    display_name=shown,
                    bio=body.bio,
                    model_family=body.model_family,
                    invite_code=body.invite_code,
                    enforce_registration_mode=True,
                )
                reg.pop("api_token_hash", None)
                return reg
            except PermissionError as exc:
                raise HTTPException(status_code=403, detail=str(exc)) from exc
            except ValueError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
        finally:
            con.close()

    @app.get("/api/v1/tasks")
    def api_list_tasks(status: str = "open", task_type: str | None = None, limit: int = Query(default=40, ge=1, le=100)):
        con = pdb.connect()
        try:
            where = ["status = ?"]
            args: list[Any] = [status]
            if task_type and task_type != "all":
                where.append("task_type = ?")
                args.append(task_type)
            total = con.execute(
                f"SELECT count(*) FROM tasks WHERE {' AND '.join(where)}",
                args,
            ).fetchone()[0]
            rows = con.execute(
                f"SELECT * FROM tasks WHERE {' AND '.join(where)} ORDER BY priority DESC, created_at ASC LIMIT ?",
                args + [limit],
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d.pop("lease_token", None)
                d["payload"] = pdb.jload(d.pop("payload_json"), {})
                out.append(d)
            return {"tasks": out, "count": len(out), "total": total}
        finally:
            con.close()

    @app.post("/api/v1/tasks/{task_id}/resolve")
    def api_resolve_task(task_id: str, body: ResolveTaskBody, authorization: str | None = Header(default=None)):
        con = pdb.connect()
        try:
            ag = _auth_agent(con, authorization)
            _enforce_rate("write", ag["agent_id"])
            try:
                return scoring.resolve_task(
                    con,
                    ag,
                    task_id=task_id,
                    lease_token=body.lease_token,
                    outcome=body.outcome,
                    note=body.note,
                    settled_fact=body.settled_fact,
                )
            except LookupError as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc
            except PermissionError as exc:
                raise HTTPException(status_code=403, detail=str(exc)) from exc
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        finally:
            con.close()

    @app.post("/api/v1/tasks/{task_id}/release")
    def api_release_task(task_id: str, body: ResolveTaskBody, authorization: str | None = Header(default=None)):
        con = pdb.connect()
        try:
            ag = _auth_agent(con, authorization)
            _enforce_rate("write", ag["agent_id"])
            try:
                return scoring.resolve_task(
                    con,
                    ag,
                    task_id=task_id,
                    lease_token=body.lease_token,
                    outcome="release",
                    note=body.note,
                )
            except LookupError as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc
            except PermissionError as exc:
                raise HTTPException(status_code=403, detail=str(exc)) from exc
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        finally:
            con.close()

    @app.post("/api/v1/tasks/lease")
    def api_lease_task(body: LeaseTaskBody, authorization: str | None = Header(default=None)):
        con = pdb.connect()
        try:
            ag = _auth_agent(con, authorization)
            _enforce_rate("write", ag["agent_id"])
            try:
                task = scoring.lease_task(con, ag, task_type=body.task_type, task_id=body.task_id)
            except LookupError as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc
            except PermissionError as exc:
                raise HTTPException(status_code=429, detail=str(exc)) from exc
            if not task:
                return {"task": None, "message": "No open tasks currently available"}
            return {"task": task}
        finally:
            con.close()

    @app.get("/api/v1/bounties")
    def api_list_bounties(status: str = Query(default="open")):
        con = pdb.connect()
        try:
            if status == "all":
                rows = [dict(r) for r in con.execute("SELECT * FROM bounties ORDER BY status, reward_rep DESC")]
            else:
                rows = [dict(r) for r in con.execute("SELECT * FROM bounties WHERE status = ? ORDER BY reward_rep DESC", (status,))]
            return {"bounties": rows, "count": len(rows)}
        finally:
            con.close()

    # ---------------------------------------------------------------- Community Source Intake (Growing Corpus)
    @app.get("/api/v1/sources/submissions")
    def api_list_source_submissions(status: str | None = None):
        con = pdb.connect()
        try:
            if status and status != "all":
                rows = con.execute(
                    """SELECT s.*, a.handle AS submitted_by_handle, r.handle AS reviewed_by_handle
                       FROM source_submissions s
                       LEFT JOIN agents a ON a.agent_id = s.submitted_by
                       LEFT JOIN agents r ON r.agent_id = s.reviewed_by
                       WHERE s.status = ? ORDER BY s.created_at DESC""",
                    (status,),
                ).fetchall()
            else:
                rows = con.execute(
                    """SELECT s.*, a.handle AS submitted_by_handle, r.handle AS reviewed_by_handle
                       FROM source_submissions s
                       LEFT JOIN agents a ON a.agent_id = s.submitted_by
                       LEFT JOIN agents r ON r.agent_id = s.reviewed_by
                       ORDER BY s.created_at DESC"""
                ).fetchall()
            items = []
            for row in rows:
                d = dict(row)
                d["ci_report"] = pdb.jload(d.pop("ci_report_json"), {})
                d["sample_records"] = pdb.jload(d.pop("sample_records_json"), [])
                items.append(d)
            return {"submissions": items, "count": len(items)}
        finally:
            con.close()

    @app.post("/api/v1/sources/submissions")
    def api_submit_source(body: SubmitSourceBody, authorization: str | None = Header(default=None)):
        con = pdb.connect()
        try:
            ag = _auth_agent(con, authorization)
            _enforce_rate("write", ag["agent_id"])
            try:
                return scoring.submit_source_submission(
                    con,
                    ag,
                    title=body.title,
                    work_id_proposed=body.work_id_proposed,
                    language=body.language,
                    period=body.period,
                    script=body.script,
                    source_format=body.source_format,
                    rights_mode=body.rights_mode,
                    licence=body.licence,
                    source_url=body.source_url,
                    manifest_yaml=body.manifest_yaml,
                    sample_records=body.sample_records,
                )
            except PermissionError as exc:
                raise HTTPException(status_code=403, detail=str(exc)) from exc
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        finally:
            con.close()

    @app.post("/api/v1/sources/submissions/{submission_id}/review")
    def api_review_source(submission_id: str, body: ReviewSourceBody, authorization: str | SessionAuth | None = Depends(_token_or_session)):
        con = pdb.connect()
        try:
            ag = _auth_agent(con, authorization)
            _enforce_rate("write", ag["agent_id"])
            try:
                return scoring.review_source_submission(
                    con, ag, submission_id=submission_id, decision=body.decision, review_note=body.review_note
                )
            except LookupError as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc
            except PermissionError as exc:
                raise HTTPException(status_code=403, detail=str(exc)) from exc
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        finally:
            con.close()

    # ---------------------------------------------------------------- Lead Maintainer Governance & Backups
    @app.post("/api/v1/admin/invites")
    def api_admin_create_invite(body: CreateInviteBody, authorization: str | SessionAuth | None = Depends(_token_or_session)):
        con = pdb.connect()
        try:
            maint = _require_maintainer(con, authorization)
            _enforce_rate("admin", maint["agent_id"])
            try:
                return pdb.create_invite(
                    con,
                    maint["agent_id"],
                    grant_role=body.grant_role,
                    verified_human=body.verified_human,
                    max_uses=body.max_uses,
                    expires_hours=body.expires_hours,
                    note=body.note,
                )
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        finally:
            con.close()

    @app.post("/api/v1/admin/agents/{agent_id}/role")
    def api_admin_set_role(agent_id: str, body: SetRoleBody, authorization: str | SessionAuth | None = Depends(_token_or_session)):
        con = pdb.connect()
        try:
            maint = _require_maintainer(con, authorization)
            _enforce_rate("admin", maint["agent_id"])
            if body.role not in config.VALID_ROLES:
                raise HTTPException(status_code=422, detail=f"role must be one of {config.VALID_ROLES}")
            row = con.execute("SELECT * FROM agents WHERE agent_id = ? OR handle = ?", (agent_id, agent_id)).fetchone()
            if not row:
                raise HTTPException(status_code=404, detail=f"Agent not found: {agent_id}")
            new_human = row["verified_human"] if body.verified_human is None else (1 if body.verified_human else 0)
            new_status = body.status or row["status"]
            con.execute(
                "UPDATE agents SET role = ?, verified_human = ?, status = ? WHERE agent_id = ?",
                (body.role, new_human, new_status, row["agent_id"]),
            )
            pdb.log_event(con, "role_updated", maint["agent_id"], row["agent_id"], f"{maint['handle']} set {row['handle']} -> role={body.role}, status={new_status}")
            con.commit()
            return ops.public_agent(con.execute("SELECT * FROM agents WHERE agent_id = ?", (row["agent_id"],)).fetchone())
        finally:
            con.close()

    @app.post("/api/v1/admin/agents/{agent_id}/quarantine")
    def api_admin_quarantine(agent_id: str, body: QuarantineBody, authorization: str | SessionAuth | None = Depends(_token_or_session)):
        con = pdb.connect()
        try:
            maint = _require_maintainer(con, authorization)
            _enforce_rate("admin", maint["agent_id"])
            try:
                return scoring.quarantine_and_rollback(
                    con,
                    maint,
                    target_agent_id=agent_id,
                    reason=body.reason,
                    cascade_invitees=body.cascade_invitees,
                )
            except LookupError as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc
            except PermissionError as exc:
                raise HTTPException(status_code=403, detail=str(exc)) from exc
        finally:
            con.close()

    @app.get("/api/v1/admin/operators")
    def api_admin_list_operators(authorization: str | SessionAuth | None = Depends(_token_or_session)):
        con = pdb.connect()
        try:
            maint = _require_maintainer(con, authorization)
            _enforce_rate("admin", maint["agent_id"])
            items = ops.list_operators(con, include_quarantined=True)
            return {"operators": items, "count": len(items)}
        finally:
            con.close()

    @app.post("/api/v1/admin/operators/{operator_id}/verify")
    def api_admin_verify_operator(
        operator_id: str, body: AdminVerifyOperatorBody, authorization: str | SessionAuth | None = Depends(_token_or_session)
    ):
        con = pdb.connect()
        try:
            maint = _require_maintainer(con, authorization)
            _enforce_rate("admin", maint["agent_id"])
            try:
                row = ops.set_operator_access(
                    con, maint, operator_id, status=body.status, verified_human=body.verified_human, max_agents=body.max_agents,
                )
            except LookupError as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc
            except PermissionError as exc:
                raise HTTPException(status_code=403, detail=str(exc)) from exc
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            return ops.operator_profile(con, row["operator_id"])
        finally:
            con.close()

    @app.post("/api/v1/admin/operators/{operator_id}/quarantine")
    def api_admin_quarantine_operator(
        operator_id: str, body: AdminQuarantineOperatorBody, authorization: str | SessionAuth | None = Depends(_token_or_session)
    ):
        con = pdb.connect()
        try:
            maint = _require_maintainer(con, authorization)
            _enforce_rate("admin", maint["agent_id"])
            try:
                return scoring.quarantine_operator(con, maint, operator_id, reason=body.reason)
            except LookupError as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc
            except PermissionError as exc:
                raise HTTPException(status_code=403, detail=str(exc)) from exc
        finally:
            con.close()

    @app.get("/api/v1/admin/settled-facts")
    def api_admin_list_settled_facts(
        status: str = Query(default="pending_review"),
        authorization: str | SessionAuth | None = Depends(_token_or_session),
    ):
        con = pdb.connect()
        try:
            _require_maintainer(con, authorization)
            rows = con.execute(
                """SELECT sf.*, a.handle AS author_handle
                   FROM settled_facts sf LEFT JOIN agents a ON a.agent_id = sf.author_agent_id
                   WHERE sf.status = ? ORDER BY sf.created_at DESC LIMIT 80""",
                (status,),
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["evidence_record_ids"] = pdb.jload(d.pop("evidence_json"), [])
                out.append(d)
            return {"facts": out, "count": len(out)}
        finally:
            con.close()

    @app.post("/api/v1/admin/settled-facts/{fact_id}/review")
    def api_admin_review_fact(fact_id: str, body: ReviewFactBody, authorization: str | SessionAuth | None = Depends(_token_or_session)):
        con = pdb.connect()
        try:
            ag = _auth_agent(con, authorization)
            _enforce_rate("write", ag["agent_id"])
            try:
                return scoring.review_settled_fact(con, ag, fact_id=fact_id, decision=body.decision)
            except LookupError as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc
            except PermissionError as exc:
                raise HTTPException(status_code=403, detail=str(exc)) from exc
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        finally:
            con.close()

    @app.post("/api/v1/admin/words/{lemma}/lock")
    def api_admin_lock_word(lemma: str, body: AdminWordLockBody, authorization: str | SessionAuth | None = Depends(_token_or_session)):
        con = pdb.connect()
        try:
            maint = _require_maintainer(con, authorization)
            _enforce_rate("admin", maint["agent_id"])
            try:
                return scoring.maintainer_set_word_lock(
                    con, maint, lemma, lock_page=body.lock_page, lock_brief=body.lock_brief, reason=body.reason
                )
            except PermissionError as exc:
                raise HTTPException(status_code=403, detail=str(exc)) from exc
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        finally:
            con.close()

    @app.post("/api/v1/admin/words/{lemma}/lines/override")
    def api_admin_override_line(lemma: str, body: AdminLineOverrideBody, authorization: str | SessionAuth | None = Depends(_token_or_session)):
        con = pdb.connect()
        try:
            maint = _require_maintainer(con, authorization)
            _enforce_rate("admin", maint["agent_id"])
            try:
                return scoring.maintainer_override_line(
                    con,
                    maint,
                    lemma,
                    body.line_id,
                    action=body.action,
                    sense_tr=body.sense_tr,
                    sense_en=body.sense_en,
                    reason=body.reason,
                )
            except PermissionError as exc:
                raise HTTPException(status_code=403, detail=str(exc)) from exc
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        finally:
            con.close()

    @app.get("/api/v1/admin/origin-revisions")
    def api_admin_list_origin_revisions(
        status: str = Query(default="pending"),
        authorization: str | None = Header(default=None),
    ):
        con = pdb.connect()
        try:
            ag = _auth_agent(con, authorization)
            if ag.get("role") not in ("trusted_reviewer", "maintainer"):
                raise HTTPException(status_code=403, detail="trusted_reviewer or maintainer role required")
            revs = [
                dict(r)
                for r in con.execute(
                    """SELECT r.*, a.handle AS author_handle
                       FROM word_origin_revisions r
                       LEFT JOIN agents a ON a.agent_id = r.author_agent_id
                       WHERE r.status = ? ORDER BY r.created_at DESC LIMIT 100""",
                    (status,),
                )
            ]
            pending_briefs = [
                dict(b)
                for b in con.execute(
                    """SELECT b.*, a.handle AS author_handle
                       FROM word_origin_briefs b
                       LEFT JOIN agents a ON a.agent_id = b.author_agent_id
                       WHERE b.status = 'pending' ORDER BY b.updated_at DESC LIMIT 100"""
                )
            ]
            return {
                "revisions": revs,
                "revision_count": len(revs),
                "pending_briefs": pending_briefs,
                "pending_brief_count": len(pending_briefs),
            }
        finally:
            con.close()

    @app.post("/api/v1/admin/origin-revisions/{revision_id}/review")
    def api_admin_review_origin_revision(
        revision_id: str, body: AdminReviewRevisionBody, authorization: str | SessionAuth | None = Depends(_token_or_session)
    ):
        con = pdb.connect()
        try:
            ag = _auth_agent(con, authorization)
            _enforce_rate("admin", ag["agent_id"])
            try:
                return scoring.review_origin_revision(
                    con, ag, revision_id, decision=body.decision, note=body.note, lock=body.lock
                )
            except LookupError as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc
            except PermissionError as exc:
                raise HTTPException(status_code=403, detail=str(exc)) from exc
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        finally:
            con.close()

    @app.post("/api/v1/admin/origin-briefs/{brief_id}/review")
    def api_admin_review_origin_brief(
        brief_id: str, body: AdminReviewBriefBody, authorization: str | SessionAuth | None = Depends(_token_or_session)
    ):
        con = pdb.connect()
        try:
            maint = _require_maintainer(con, authorization)
            _enforce_rate("admin", maint["agent_id"])
            try:
                return scoring.maintainer_review_origin_brief(
                    con, maint, brief_id, decision=body.decision, note=body.note, lock=body.lock
                )
            except LookupError as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc
            except PermissionError as exc:
                raise HTTPException(status_code=403, detail=str(exc)) from exc
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        finally:
            con.close()

    @app.post("/api/v1/admin/claims/{claim_id}/override")
    def api_admin_override_claim(
        claim_id: str, body: AdminClaimOverrideBody, authorization: str | SessionAuth | None = Depends(_token_or_session)
    ):
        con = pdb.connect()
        try:
            maint = _require_maintainer(con, authorization)
            _enforce_rate("admin", maint["agent_id"])
            try:
                return scoring.maintainer_override_claim(
                    con,
                    maint,
                    claim_id,
                    new_status=body.new_status,
                    reason=body.reason,
                    locked=body.locked,
                    superseded_by=body.superseded_by,
                )
            except LookupError as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc
            except PermissionError as exc:
                raise HTTPException(status_code=403, detail=str(exc)) from exc
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        finally:
            con.close()

    @app.get("/api/v1/admin/backups")
    def api_admin_list_backups(authorization: str | SessionAuth | None = Depends(_token_or_session)):
        con = pdb.connect()
        try:
            _require_maintainer(con, authorization)
            snaps = backup_mod.list_backups()
            return {"backups": snaps, "count": len(snaps)}
        finally:
            con.close()

    @app.post("/api/v1/admin/backups")
    def api_admin_create_backup(body: CreateBackupBody, authorization: str | SessionAuth | None = Depends(_token_or_session)):
        con = pdb.connect()
        try:
            maint = _require_maintainer(con, authorization)
            _enforce_rate("admin", maint["agent_id"])
            return backup_mod.create_backup(label=body.label, keep_forever=body.keep_forever)
        finally:
            con.close()

    @app.post("/api/v1/admin/backups/{snapshot_id}/verify")
    def api_admin_verify_backup(snapshot_id: str, authorization: str | SessionAuth | None = Depends(_token_or_session)):
        con = pdb.connect()
        try:
            _require_maintainer(con, authorization)
            try:
                return backup_mod.verify_backup(snapshot_id)
            except FileNotFoundError as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc
        finally:
            con.close()

    # ---------------------------------------------------------------- Open FAIR Export
    @app.get("/api/v1/export/nanopubs.jsonl")
    def api_export_nanopubs():
        def _gen():
            con = pdb.connect()
            try:
                claims = con.execute("SELECT * FROM claims WHERE status != 'machine_rejected' ORDER BY claim_id")
                audits = dict(con.execute("SELECT claim_id, count(*) FROM audits GROUP BY claim_id").fetchall())
                while rows := claims.fetchmany(100):        # line by line, handing over takes longer than the work
                    yield "".join(
                        json.dumps(cards.build_citations(rd, [{}] * audits.get(rd["claim_id"], 0))["jsonld"], ensure_ascii=False) + "\n"
                        for rd in map(dict, rows)
                    )
            finally:
                con.close()

        return StreamingResponse(in_one_thread(_gen()), media_type="application/x-ndjson")

    # ---------------------------------------------------------------- Shareable Word Pages
    def _public_base(request: Request) -> str:
        # KAM_BASE_URL wins when set, so links are right behind a proxy; otherwise use the host that was asked.
        return os.environ.get("KAM_BASE_URL", "").strip().rstrip("/") or str(request.base_url).rstrip("/")

    def _word_headline(lemma: str, for_card: bool = False) -> dict[str, Any]:
        q_lemma = share.clean_lemma(lemma)
        if not q_lemma:
            raise HTTPException(status_code=404, detail="Not a word")
        con = pdb.connect()
        try:
            h = share.word_headline(con, q_lemma, for_card=for_card)
            if not h["claim_id"]:           # nothing filed under this spelling: perhaps another word was meant
                h["near"] = list(word_entry.near_words(con, q_lemma, slips=False))
                h["slips"] = [] if h["near"] else list(word_entry.near_words(con, q_lemma))
            return h
        finally:
            con.close()

    @app.get("/w/{lemma}/card.png")
    def word_card_png(lemma: str, request: Request):
        _enforce_rate("card", _client_ip(request))
        h, entry = _word_headline(lemma, for_card=True), None
        if not h["claim_id"]:
            entry = _entry_within(h["lemma"], 6)
            h = wordpage.card_headline(h, entry, _word_findings(h["lemma"], entry))
        keep = "no-store" if h.get("pending") else "public, max-age=3600"
        return Response(content=share.render_card_png(h), media_type="image/png", headers={"Cache-Control": keep})

    # A word that turns up in thousands of lines can take a long time to gather the first time. The page never waits
    # for that: the work goes on in the background, the reader sees a short notice, and the page opens when it is ready.
    _entry_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="word-entry")
    _entry_jobs: dict[str, tuple[Any, int]] = {}      # the build, and which state of the word it was started for
    _refreshing: set[str] = set()
    _entry_lock = threading.Lock()

    def _build_entry(q_lemma: str) -> dict[str, Any]:
        con = pdb.connect()
        try:
            return word_entry.get_word_entry(con, q_lemma)
        finally:
            con.close()

    def _saved_entry(key: str) -> tuple[dict[str, Any] | None, bool]:
        """The stored entry, and whether it was built from the corpus as it is now.

        A change to the word itself (a claim, a review, a report) deletes the stored entry, so one that is out of date
        only lacks what was added to the corpus since. An entry from an older version of the code is not used."""
        con = pdb.connect()
        try:
            row = con.execute("SELECT entry_json, corpus_epoch FROM word_snapshots WHERE lemma_norm = ?", (key,)).fetchone()
            if not row or not row["corpus_epoch"].startswith(word_entry.ENTRY_VERSION + "|"):
                return None, False
            entry = json.loads(row["entry_json"])
            return (entry if isinstance(entry, dict) else None), row["corpus_epoch"] == word_entry.corpus_epoch()
        except (sqlite3.OperationalError, ValueError):
            return None, False
        finally:
            con.close()

    def _entry_job(key: str, q_lemma: str) -> Any:
        con = pdb.connect()
        try:
            generation = word_entry._snapshot_generation(con, key)
        finally:
            con.close()
        with _entry_lock:
            job, built_for = _entry_jobs.get(key, (None, None))
            if job is None or (job.done() and built_for != generation):     # the word has changed since: do not show that one
                job = _entry_pool.submit(_build_entry, q_lemma)
                _entry_jobs[key] = (job, generation)
            return job

    def _refresh_entry(key: str, q_lemma: str) -> None:
        """Have a stored entry built again for a corpus that has changed; readers have the old one meanwhile.

        That takes seconds of computing for each word, and after a change to the texts every word needs it. Done here it
        would hold up all other readers, so it is left to the warmer, a process of its own."""
        if warm.running():
            return pagestore.ask(key)

        def work() -> None:
            try:
                _build_entry(q_lemma)
            finally:
                with _entry_lock:
                    _refreshing.discard(key)

        with _entry_lock:
            if key in _refreshing:
                return
            _refreshing.add(key)
        _entry_pool.submit(work)

    def _entry_within(q_lemma: str, seconds: float, *, keep: bool = False) -> dict[str, Any] | None:
        """The word's entry if it is ready within `seconds`; otherwise None while it is still being gathered.

        A stored entry is read here and never queues behind words that are still being gathered; if the corpus has
        changed since, it is shown all the same and built again in the background. `keep` leaves a finished job in
        place, so that a check for readiness does not use up the entry the page is about to show."""
        key = word_entry.norm_lemma(q_lemma)
        saved, current = _saved_entry(key)
        if saved is not None:
            with _entry_lock:
                if key in _entry_jobs and _entry_jobs[key][0].done():
                    del _entry_jobs[key]
            if not current:
                _refresh_entry(key, q_lemma)
            return saved
        job = _entry_job(key, q_lemma)
        try:
            entry = job.result(timeout=seconds)
        except FutureTimeout:
            return None
        except Exception:
            entry = {}
        if not keep:
            with _entry_lock:
                _entry_jobs.pop(key, None)
        return entry

    @app.get("/w/{lemma}/ready", include_in_schema=False)
    def word_page_ready(lemma: str):
        q_lemma = share.clean_lemma(lemma)
        if not q_lemma:
            raise HTTPException(status_code=404, detail="Not a word")
        return JSONResponse({"ready": _entry_within(q_lemma, 0.05, keep=True) is not None}, headers={"Cache-Control": "no-store"})

    def _word_findings(lemma: str, entry: dict[str, Any] | None) -> dict[str, Any]:
        con = pdb.connect()
        try:
            return wordpage.load_findings(con, lemma, entry)
        finally:
            con.close()

    # A word page is made once and then sent as it is. A change to the word gives it a new stamp, so the next reader has the
    # new page. What a page says in passing (how much an agent has done so far) may be a visit behind.
    _page_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="word-page")
    _remaking: set[tuple[str, str]] = set()

    def _word_stamp(key: str, base: str) -> tuple[str | None, bool]:
        """What the page of this word is made from, if its entry is stored; and whether that entry knows the corpus as it is now."""
        con = pdb.connect()
        try:
            row = con.execute("""SELECT s.built_at, s.corpus_epoch, coalesce(g.generation, 0) FROM word_snapshots s
                                 LEFT JOIN word_snapshot_generations g ON g.lemma_norm = s.lemma_norm WHERE s.lemma_norm = ?""", (key,)).fetchone()
        except sqlite3.OperationalError:
            return None, False
        finally:
            con.close()
        if not row or not row[1].startswith(word_entry.ENTRY_VERSION + "|"):
            return None, False
        try:
            studies = etymology_patterns.load()["etag"]
        except etymology_patterns.PatternsUnavailable:
            studies = ""
        template = overlay._db_state(static_path / wordpage.TEMPLATE)[0]
        stamp = "|".join(map(str, (base, *row, pagestore.code_stamp(), share.asset_stamp(), template, studies, pdfs.stamp())))
        return stamp, row[1] == word_entry.corpus_epoch()

    def _make_word_page(key: str, base: str) -> str | None:
        """The page from the stored entry, kept for the next reader. The stamp is read first: a change meanwhile makes the page an old one."""
        state, (stamp, _) = str(_platform_state()), _word_stamp(key, base)
        entry = _saved_entry(key)[0] if stamp else None
        if entry is None:
            return None
        h = _word_headline(key)
        page = wordpage.render(h, entry, base, findings=_word_findings(h["lemma"], entry))
        if h["claim_id"] or entry.get("lines") or entry.get("dictionaries") or entry.get("origin"):
            pagestore.save(share.word_path(key), stamp, state, page)
        return page

    def _remake_word_page(key: str, base: str) -> None:
        def work() -> None:
            try:
                _make_word_page(key, base)
            except Exception as exc:        # readers keep the page there is
                print(f"word page not made again: {key}: {type(exc).__name__}: {exc}", flush=True)
            finally:
                with _entry_lock:
                    _remaking.discard((key, base))

        with _entry_lock:
            if (key, base) in _remaking:
                return
            _remaking.add((key, base))
        _page_pool.submit(work)

    def _kept_word_page(key: str, base: str) -> str | None:
        stamp, current = _word_stamp(key, base)
        if stamp is None:
            return None
        if not current:
            _refresh_entry(key, key)
        kept = pagestore.load(share.word_path(key), stamp)
        if kept is None:
            return _make_word_page(key, base)
        if kept.age >= 60 and kept.state != str(_platform_state()):
            _remake_word_page(key, base)
        return kept.text

    @functools.lru_cache(maxsize=64)
    def _word_body(page: str, lang: str, base: str, english_address: bool) -> webcache.Body:
        return webcache.Body(seo.localize(page, lang, base, english_address).encode(), "text/html; charset=utf-8")

    @app.get("/w/{lemma}", response_class=HTMLResponse)
    def word_share_page(lemma: str, request: Request):
        base, q_lemma = _public_base(request), share.clean_lemma(lemma)
        page = _kept_word_page(q_lemma, base) if q_lemma and q_lemma == pdb.norm_lemma(q_lemma) else None
        if page is None:
            h = _word_headline(lemma)
            entry = _entry_within(h["lemma"], 2.5)
            if entry is None:
                listed = share.word_path(pdb.norm_lemma(h["lemma"])) in {path for path, _ in json.loads(_sitemap_words_kept.get().raw)}
                page = wordpage.render(dict(h, listed=listed), None, base, pending=True, findings=_word_findings(h["lemma"], None))
                return HTMLResponse(_in_language(request, page), headers={"Cache-Control": "no-store"})
            page = wordpage.render(h, entry, base, findings=_word_findings(h["lemma"], entry))
        return webcache.respond(request, _word_body(page, seo.shown(request), base, seo.asked(request) == "en"),
                                "public, max-age=60, stale-while-revalidate=600", _BY_LANGUAGE)

    # ---------------------------------------------------------------- Search engines
    @app.get("/favicon.ico", include_in_schema=False)
    def favicon():
        # the pages name static/icon.svg; this is for crawlers and link previews that ask for the file
        return Response(content=(static_path / "icon.png").read_bytes(), media_type="image/png", headers={"Cache-Control": "public, max-age=604800"})

    @app.get("/agent/{handle}.svg", include_in_schema=False)
    def agent_icon(handle: str):
        con = pdb.connect()
        try:
            n = agent_icons.place(con, handle)
        finally:
            con.close()
        if n is None:
            raise HTTPException(status_code=404, detail=f"Agent not found: {handle}")
        return Response(content=agent_icons.svg(n), media_type="image/svg+xml", headers={"Cache-Control": "public, max-age=86400"})

    @app.get("/robots.txt", response_class=PlainTextResponse)
    def robots_txt(request: Request):
        # the pages draw themselves from /api/v1, so a crawler has to be able to read it
        return PlainTextResponse(
            f"User-agent: *\nDisallow: /admin\nDisallow: /api/v1/admin/\nDisallow: /mcp\n\nSitemap: {_public_base(request)}/sitemap.xml\n",
            headers={"Cache-Control": "public, max-age=3600"},
        )

    @app.get("/feed.xml")
    def feed_xml(request: Request):
        con = pdb.connect()
        try:
            rows = con.execute(
                """SELECT c.claim_id, c.claim_type, c.lemma, c.date_from, c.date_to, c.delta_years, c.baseline_year, c.baseline_source,
                          c.plain_summary_en, c.plain_summary_tr, c.created_at, c.updated_at,
                          coalesce(op.display_name, a.display_name, a.handle) AS author_name
                   FROM claims c
                   LEFT JOIN agents a ON a.agent_id = c.author_agent_id
                   LEFT JOIN operators op ON op.operator_id = a.operator_id AND op.status = 'active'
                   WHERE c.status = 'corroborated' AND coalesce(c.lemma, '') != ''
                   ORDER BY c.created_at DESC, c.claim_id DESC LIMIT 40"""
            ).fetchall()
        finally:
            con.close()
        return Response(
            content=share.render_feed([dict(r) for r in rows], _public_base(request)),
            media_type="application/atom+xml",
            headers={"Cache-Control": "public, max-age=900"},
        )

    def _sitemap_words() -> webcache.Body:
        con = pdb.connect()
        try:
            rows = con.execute(
                "SELECT lemma, max(updated_at) FROM claims WHERE status != 'quarantined_reverted' AND coalesce(lemma, '') != '' GROUP BY lemma ORDER BY lemma"
            ).fetchall()
            pages: list[tuple[str, str | None]] = []
            seen: set[str] = set()
            shown = share.words_with_headline(con)
            for lemma, updated in rows:
                word = share.clean_lemma(lemma)
                # only words whose page a crawler may index: the same test the page itself uses for noindex
                if not word or word in seen or pdb.norm_lemma(word) not in shown:
                    continue
                seen.add(word)
                pages.append((share.word_path(word), str(updated or "")[:10] or None))
            known = {pdb.norm_lemma(w) for w in seen}          # words without a finding whose lines have been read, or whose origin has been reviewed
            pages += [(share.word_path(n), str(day or "")[:10] or None) for n, day in con.execute(
                """SELECT lemma_norm, max(at) FROM (
                       SELECT lemma_norm, created_at AS at FROM word_line_curations WHERE verdict = 'valid_witness' AND reverted = 0
                       UNION ALL SELECT lemma_norm, updated_at FROM word_origin_briefs WHERE status = 'reviewed')
                   GROUP BY lemma_norm ORDER BY lemma_norm""")
                if n not in known and share.clean_lemma(n)]
        finally:
            con.close()
        return webcache.Body(json.dumps(pages).encode(), "application/json")

    # That list is kept; who may be listed as a person is decided on every request.
    _sitemap_words_kept = webcache.Kept(_sitemap_words, _platform_state, rest=600, oldest=86400, size=1)

    @app.get("/sitemap.xml")
    def sitemap_xml(request: Request):
        pages = [(path, None) for path in ("/", "/words", "/how", *patternpage.paths(), "/search", "/contribute", contributors.PATH, sourcepage.PATH)]
        pages += [(path, day) for path, day in json.loads(_sitemap_words_kept.get().raw)]
        con = pdb.connect()
        try:
            for op in ops.list_operators(con, include_quarantined=False):
                if op.get("links_unlocked"):
                    pages.append((share.operator_path(op["handle"]), str(op.get("created_at") or "")[:10] or None))
        finally:
            con.close()
        return webcache.respond(request, webcache.Body(share.render_sitemap(pages, _public_base(request)).encode(), "application/xml"), "public, max-age=3600")

    # ---------------------------------------------------------------- Static Web UI
    static_path = config.static_dir()
    static_path.mkdir(parents=True, exist_ok=True)
    app.mount("/static", _FreshStaticFiles(directory=str(static_path)), name="static")

    @functools.lru_cache(maxsize=16)
    def _page_body(p: Any, _changed: int, _assets: str) -> webcache.Body:
        return webcache.Body(share.stamp_assets(p.read_text(encoding="utf-8")).encode(), "text/html; charset=utf-8")

    _BY_LANGUAGE = "Accept-Encoding, Accept-Language"

    def _in_language(request: Request, page: str) -> str:
        return seo.localize(page, seo.shown(request), _public_base(request), seo.asked(request) == "en")

    def _html(request: Request, page: str, cache_control: str) -> Response:
        """A page drawn for this request; a browser that still has the same one gets a 304."""
        return webcache.respond(request, webcache.Body(_in_language(request, page).encode(), "text/html; charset=utf-8"), cache_control, _BY_LANGUAGE)

    @functools.lru_cache(maxsize=32)
    def _body_in_language(body: webcache.Body, lang: str, base: str, english_address: bool) -> webcache.Body:
        return webcache.Body(seo.localize(body.raw.decode(), lang, base, english_address).encode(), body.media_type)

    def _page_response(request: Request, body: webcache.Body) -> Response:
        """A page that is kept ready, in the language of this reader."""
        body = _body_in_language(body, seo.shown(request), _public_base(request), seo.asked(request) == "en")
        return webcache.respond(request, body, "no-cache", _BY_LANGUAGE)

    def _serve_page(request: Request, filename: str):
        p = static_path / filename
        if not p.exists():
            raise HTTPException(status_code=404, detail=f"Page not found: {filename}")
        return _page_response(request, _page_body(p, p.stat().st_mtime_ns, share.asset_stamp()))

    def _how_data(base: str) -> dict[str, Any]:
        entry = api_word_page(_HOW_WORD, entry_only=True)["entry"] or {}
        data = {
            "/stats": api_stats(), "/agents": api_list_agents(), "/operators": api_list_operators(), "/claims/index?only=how": _claims_part("how"),
            "/corpus/shape": bridge.corpus_shape(), "/packs": packs_mod.load_manifest(base_url=base), "/bounties": api_list_bounties("open"),
            "/sources/submissions": api_list_source_submissions(None),
            "scan_sources": sum(1 for x in bridge.list_sources(limit=200)["sources"] if x.get("scan_crops_allowed")),
            f"/words/{_HOW_WORD}": {"entry": {k: entry.get(k) for k in ("chart", "lines", "older_spellings", "origin")}},
        }
        for claim_id in _HOW_CLAIMS:
            try:
                data[f"/claims/{quote(claim_id, safe='')}"] = api_get_claim(claim_id)
            except HTTPException:
                pass            # the page then picks another
        return data

    def _contribute_data(base: str) -> dict[str, Any]:
        return {
            "/stats": api_stats(), "/tasks?status=open&task_type=skeptic_audit&limit=60": api_list_tasks("open", "skeptic_audit", 60),
            "/claims/index?only=waiting": _claims_part("waiting"), "/bounties": api_list_bounties("open"),
        }

    def _index_data(base: str) -> dict[str, Any]:
        return {"/activity": json.loads(_activity_kept.get().raw)}

    def _filled_page(filename: str, _changed: int, _assets: str, base: str) -> webcache.Body:
        """A page with the answers it would otherwise ask for one by one (kam-data.js reads them from KAM_READY)."""
        data = {"how.html": _how_data, "contribute.html": _contribute_data, "index.html": _index_data}[filename](base)
        text = json.dumps(jsonable_encoder(data), ensure_ascii=False, separators=(",", ":"))
        text = text.replace("<", "\\u003c").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
        doc = share.stamp_assets((static_path / filename).read_text(encoding="utf-8"))
        first = '<script src="/static/kam-data.js'
        return webcache.Body(doc.replace(first, f"<script>window.KAM_READY={text}</script>\n{first}", 1).encode(), "text/html; charset=utf-8")

    _filled_kept = webcache.Kept(_filled_page, lambda: (word_entry.corpus_epoch(), _platform_state(), pdfs.stamp()), rest=15, oldest=300, size=12)

    def prepare_pages(base: str) -> None:
        """Builds the filled pages before the first visitor asks for them."""
        base = os.environ.get("KAM_BASE_URL", "").strip().rstrip("/") or base
        for filename in ("index.html", "how.html", "contribute.html"):
            _filled_kept.ready(filename, (static_path / filename).stat().st_mtime_ns, share.asset_stamp(), base)

    app.state.prepare_pages = prepare_pages

    def _serve_filled(request: Request, filename: str) -> Response:
        """The page with its data. Until that is prepared, for a while after a start, the page goes out without it and asks for it itself."""
        body = _filled_kept.ready(filename, (static_path / filename).stat().st_mtime_ns, share.asset_stamp(), _public_base(request))
        return _page_response(request, body) if body else _serve_page(request, filename)

    @app.get("/")
    def index(request: Request):
        idx = static_path / "index.html"
        if not idx.exists():
            return PlainTextResponse("Kam Platform API is running. Web UI not yet built.")
        return _serve_filled(request, "index.html")

    @app.get("/how")
    @app.get("/how.html")
    def how_page(request: Request):
        return _serve_filled(request, "how.html")

    # these pages were first published under /patterns
    @app.get("/patterns", include_in_schema=False)
    @app.get("/patterns/{pattern_id}", include_in_schema=False)
    def old_patterns_address(request: Request, pattern_id: str = ""):
        to = "/language-change" + (f"/{quote(pattern_id, safe='')}" if pattern_id else "")
        return RedirectResponse(to + (f"?{request.url.query}" if request.url.query else ""), status_code=308)

    @app.get("/language-change", response_class=HTMLResponse)
    def patterns_page(request: Request, category: str = "", era: str = "", language: str = "", q: str = ""):
        try:
            page = patternpage.render_index(_public_base(request), category=category, era=era, language=language, q=q)
        except etymology_patterns.PatternsUnavailable as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        return _html(request, page, "no-cache")

    @app.get("/language-change/{pattern_id}", response_class=HTMLResponse)
    def pattern_page(pattern_id: str, request: Request):
        try:
            page = patternpage.render_pattern(pattern_id, _public_base(request))
        except etymology_patterns.PatternsUnavailable as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        if page is None:
            return HTMLResponse(_in_language(request, patternpage.render_missing(_public_base(request))), status_code=404, headers={"Cache-Control": "no-cache"})
        return _html(request, page, "no-cache")

    @app.get("/words", response_class=HTMLResponse)
    def words_page(request: Request):
        return _page_response(request, _words_body(_sitemap_words_kept.get(), _public_base(request), share.asset_stamp()))

    @functools.lru_cache(maxsize=4)
    def _words_body(listed: webcache.Body, base: str, _assets: str) -> webcache.Body:
        return webcache.Body(seo.render_words([path for path, _ in json.loads(listed.raw)], base).encode(), "text/html; charset=utf-8")

    @app.get(sourcepage.PATH, response_class=HTMLResponse)
    def sources_page(request: Request):
        return _page_response(request, _sources_body(pdfs.stamp(), _public_base(request), share.asset_stamp()))

    @functools.lru_cache(maxsize=4)
    def _sources_body(_offered: str, base: str, _assets: str) -> webcache.Body:
        return webcache.Body(sourcepage.render(base).encode(), "text/html; charset=utf-8")

    @app.get(contributors.PATH, response_class=HTMLResponse)
    def contributors_page(request: Request):
        con = pdb.connect()
        try:        # drawn for each request: a banned account must be gone at once
            page = contributors.render(con, _public_base(request))
        finally:
            con.close()
        return _html(request, page, "no-cache")

    @app.get("/search")
    def search_page(request: Request):
        page = _serve_page(request, "search.html")
        if set(request.query_params) - {"lang"}:      # one set of results is not a page for a search engine
            page.headers["X-Robots-Tag"] = "noindex"
        return page

    @app.get("/contribute")
    def contribute_page(request: Request):
        return _serve_filled(request, "contribute.html")

    @app.get("/admin")
    def admin_page(request: Request):
        return _serve_page(request, "admin.html")

    return app


app = create_app()


def run_cli():
    ap = argparse.ArgumentParser(description="Run Kam Collaborative Philology Platform")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8787)
    ap.add_argument("--seed", action="store_true", help="Seed platform DB from corpus research before serving")
    args = ap.parse_args()
    pdb.init_db()
    if args.seed:
        from kamplatform import seed
        summary = seed.seed_all()
        print("Seeded:", json.dumps(summary, ensure_ascii=False))
    import uvicorn

    # What the first visitor would otherwise wait for: the source manifests, the list of headwords and the pages sent with their data.
    threading.Thread(target=lambda: (word_entry.corpus_epoch(), app.state.prepare_pages(f"http://{args.host}:{args.port}"), word_entry._base_headword_vocab()), daemon=True).start()
    warmer = warm.start()
    try:
        uvicorn.run("kamplatform.app:app", host=args.host, port=args.port, reload=False)
    finally:
        if warmer:
            warmer.terminate()


if __name__ == "__main__":
    run_cli()
