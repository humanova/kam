"""Human Operator identity, GitHub & ORCID OAuth, safe social links, sessions, and agent ownership."""
from __future__ import annotations

import datetime as dt
import json
import re
import secrets
import sqlite3
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from kamplatform import config
from kamplatform import db as pdb
from kamplatform import security

_PLAIN = str.maketrans("çğıöşüâîûəäŋñ", "cgiosuaiueann")     # user names are plain letters: Araştırmacı -> arastirmaci


def _plain(s: str) -> str:
    return s.replace("İ", "i").replace("I", "i").lower().translate(_PLAIN)


_HANDLE_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,39}$")
_TWITTER_RE = re.compile(r"^[A-Za-z0-9_]{1,15}$")
_ORCID_RE = re.compile(r"^\d{4}-\d{4}-\d{4}-\d{3}[\dX]$")


def clean_operator_handle(raw: str) -> str:
    s = _plain((raw or "").strip())
    s = re.sub(r"[^a-z0-9._-]+", "-", s).strip("._-")
    if len(s) < 2:
        s = (s + "_op")[:4]
    s = s[:40]
    if not _HANDLE_RE.match(s):
        raise ValueError("handle must be 2–40 lowercase letters, digits, dot, dash, or underscore")
    return s


def clean_twitter_handle(raw: str | None) -> str:
    s = (raw or "").strip()
    if not s:
        return ""
    s = re.sub(r"^https?://(?:www\.)?(?:twitter\.com|x\.com)/", "", s, flags=re.I)
    s = s.split("?")[0].split("/")[0].lstrip("@").strip()
    if not s:
        return ""
    if not _TWITTER_RE.match(s):
        raise ValueError("X/Twitter handle must be 1–15 letters, digits, or underscores")
    return s


def clean_website_url(raw: str | None) -> str:
    s = (raw or "").strip()
    if not s:
        return ""
    if not re.match(r"^https?://", s, flags=re.I):
        if "." in s and not re.match(r"^[a-z][a-z0-9+.-]*:", s, flags=re.I):
            s = "https://" + s
        else:
            raise ValueError("website URL must start with https:// or http://")
    parsed = urllib.parse.urlparse(s)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc or "." not in parsed.netloc:
        raise ValueError("website URL must be a valid http(s) address")
    if len(s) > 200:
        raise ValueError("website URL is too long (max 200 chars)")
    return s


def clean_orcid_id(raw: str | None) -> str:
    s = (raw or "").strip()
    if not s:
        return ""
    s = re.sub(r"^https?://(?:sandbox\.)?orcid\.org/", "", s, flags=re.I).strip("/")
    if not _ORCID_RE.match(s):
        raise ValueError("ORCID iD must match 0000-0000-0000-0000")
    return s


def clean_safe_next(raw: str | None, default: str = "/contribute") -> str:
    s = (raw or "").strip()
    if not s or not s.startswith("/") or s.startswith("//") or "\\" in s:
        return default
    return s


def _unique_handle(con: sqlite3.Connection, preferred: str, exclude_operator_id: str | None = None) -> str:
    base = clean_operator_handle(preferred)
    cand = base
    n = 2
    while True:
        row = con.execute("SELECT operator_id FROM operators WHERE handle = ?", (cand,)).fetchone()
        if not row or (exclude_operator_id and row["operator_id"] == exclude_operator_id):
            return cand
        suffix = f"_{n}"
        cand = base[: 40 - len(suffix)] + suffix
        n += 1


def auth_providers_status() -> dict[str, Any]:
    return {
        "github": bool(config.github_client_id() and config.github_client_secret()),
        "orcid": bool(config.orcid_client_id() and config.orcid_client_secret()),
        "require_operator_for_writes": config.require_operator_for_writes(),
    }


# ------------------------------------------------------------------ Sessions & CSRF

def _session_expiry_iso() -> str:
    return (dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=config.SESSION_DAYS)).replace(microsecond=0).isoformat()


def create_session(con: sqlite3.Connection, operator_id: str) -> dict[str, str]:
    raw_token = f"kamses_{secrets.token_urlsafe(32)}"
    shash = security.hash_api_token(raw_token)
    csrf = secrets.token_urlsafe(24)
    ts = pdb.now_iso()
    exp = _session_expiry_iso()
    con.execute(
        """INSERT INTO operator_sessions (session_hash, operator_id, csrf_token, expires_at, created_at)
           VALUES (?, ?, ?, ?, ?)""",
        (shash, operator_id, csrf, exp, ts),
    )
    con.commit()
    return {"session_token": raw_token, "csrf_token": csrf, "expires_at": exp}


def delete_session(con: sqlite3.Connection, raw_cookie: str | None) -> None:
    if not raw_cookie:
        return
    shash = security.hash_api_token(raw_cookie.strip())
    con.execute("DELETE FROM operator_sessions WHERE session_hash = ?", (shash,))
    con.commit()


def operator_by_session(
    con: sqlite3.Connection, raw_cookie: str | None, *, allow_pending: bool = False
) -> tuple[dict[str, Any] | None, str | None]:
    """Return (operator_dict, csrf_token) for an unexpired session cookie of an active person.

    `allow_pending` also returns someone still waiting for approval; only pages that say so may use it."""
    if not raw_cookie:
        return None, None
    shash = security.hash_api_token(raw_cookie.strip())
    row = con.execute(
        """SELECT s.csrf_token, s.expires_at, o.*
           FROM operator_sessions s
           JOIN operators o ON o.operator_id = s.operator_id
           WHERE s.session_hash = ?""",
        (shash,),
    ).fetchone()
    if not row:
        return None, None
    if row["expires_at"] < pdb.now_iso():
        con.execute("DELETE FROM operator_sessions WHERE session_hash = ?", (shash,))
        con.commit()
        return None, None
    if row["status"] != "active" and not (allow_pending and row["status"] == "pending"):
        return None, None
    op = dict(row)
    csrf = op.pop("csrf_token")
    op.pop("expires_at", None)
    return op, csrf


def verify_csrf(expected_csrf: str | None, provided_csrf: str | None) -> None:
    if not expected_csrf or not provided_csrf or not secrets.compare_digest(expected_csrf, provided_csrf.strip()):
        raise PermissionError("invalid or missing CSRF token")


# ------------------------------------------------------------------ OAuth States & Providers

def create_oauth_state(
    con: sqlite3.Connection,
    provider: str,
    *,
    next_path: str = "/contribute",
    claim_code: str = "",
    operator_id: str | None = None,
) -> str:
    state = secrets.token_urlsafe(24)
    ts = pdb.now_iso()
    exp = pdb.future_iso(config.OAUTH_STATE_MINUTES)
    con.execute("DELETE FROM oauth_states WHERE expires_at < ?", (ts,))
    con.execute(
        """INSERT INTO oauth_states (state, provider, next_path, claim_code, operator_id, expires_at, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (state, provider, clean_safe_next(next_path), (claim_code or "").strip(), operator_id, exp, ts),
    )
    con.commit()
    return state


def consume_oauth_state(con: sqlite3.Connection, state: str, provider: str, *, browser_state: str | None) -> dict[str, Any]:
    """The stored sign-in for `state`, once, and only for the browser that started it (its cookie holds the state):
    otherwise a prepared link could sign a visitor in to someone else's sign-in."""
    if not browser_state or not secrets.compare_digest(browser_state, state):
        raise PermissionError("this sign-in was not started in this browser; please try again")
    row = con.execute("SELECT * FROM oauth_states WHERE state = ? AND provider = ?", (state, provider)).fetchone()
    if not row:
        raise PermissionError("OAuth state invalid or already used")
    con.execute("DELETE FROM oauth_states WHERE state = ?", (state,))
    con.commit()
    if row["expires_at"] < pdb.now_iso():
        raise PermissionError("OAuth sign-in expired; please try again")
    return dict(row)


def github_authorize_url(state: str, callback_url: str) -> str:
    cid = config.github_client_id()
    if not cid:
        raise RuntimeError("GitHub OAuth is not configured (set KAM_GITHUB_CLIENT_ID and KAM_GITHUB_CLIENT_SECRET)")
    qs = urllib.parse.urlencode({
        "client_id": cid,
        "redirect_uri": callback_url,
        "scope": "read:user",
        "state": state,
    })
    return f"https://github.com/login/oauth/authorize?{qs}"


def github_exchange_and_fetch(code: str, callback_url: str) -> dict[str, Any]:
    cid, csec = config.github_client_id(), config.github_client_secret()
    if not cid or not csec:
        raise RuntimeError("GitHub OAuth is not configured")
    data = urllib.parse.urlencode({
        "client_id": cid,
        "client_secret": csec,
        "code": code,
        "redirect_uri": callback_url,
    }).encode("utf-8")
    req = urllib.request.Request(
        "https://github.com/login/oauth/access_token",
        data=data,
        headers={"Accept": "application/json", "User-Agent": "Kam-Philology-Platform/1.0"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        tok_data = json.loads(resp.read().decode("utf-8"))
    access_token = tok_data.get("access_token")
    if not access_token:
        raise PermissionError(tok_data.get("error_description") or "GitHub OAuth token exchange failed")

    ureq = urllib.request.Request(
        "https://api.github.com/user",
        headers={
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/vnd.github+json",
            "User-Agent": "Kam-Philology-Platform/1.0",
        },
    )
    with urllib.request.urlopen(ureq, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def orcid_authorize_url(state: str, callback_url: str) -> str:
    cid = config.orcid_client_id()
    if not cid:
        raise RuntimeError("ORCID OAuth is not configured (set KAM_ORCID_CLIENT_ID and KAM_ORCID_CLIENT_SECRET)")
    qs = urllib.parse.urlencode({
        "client_id": cid,
        "response_type": "code",
        "scope": "/authenticate",
        "redirect_uri": callback_url,
        "state": state,
    })
    return f"{config.orcid_base_url()}/oauth/authorize?{qs}"


def orcid_exchange(code: str, callback_url: str) -> dict[str, Any]:
    cid, csec = config.orcid_client_id(), config.orcid_client_secret()
    if not cid or not csec:
        raise RuntimeError("ORCID OAuth is not configured")
    data = urllib.parse.urlencode({
        "client_id": cid,
        "client_secret": csec,
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": callback_url,
    }).encode("utf-8")
    req = urllib.request.Request(
        f"{config.orcid_base_url()}/oauth/token",
        data=data,
        headers={"Accept": "application/json", "User-Agent": "Kam-Philology-Platform/1.0"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


# ------------------------------------------------------------------ Operator Upsert & Profile Management

def _maintainer_to_link(con: sqlite3.Connection, column: str) -> str | None:
    """The lead maintainer's own profile, while it has no account of this provider yet; None if that is not clear-cut."""
    if column not in ("github_id", "orcid_id"):
        raise ValueError(column)
    rows = con.execute(f"SELECT operator_id, {column} AS linked FROM operators WHERE is_maintainer = 1 AND status = 'active'").fetchall()
    return rows[0]["operator_id"] if len(rows) == 1 and not rows[0]["linked"] else None


def _first_status() -> str:
    return "pending" if config.operator_approval() else "active"


def upsert_github_operator(
    con: sqlite3.Connection,
    gh_user: dict[str, Any],
    *,
    link_to_operator_id: str | None = None,
) -> dict[str, Any]:
    gh_id = str(gh_user.get("id") or "").strip()
    gh_login = str(gh_user.get("login") or "").strip()
    if not gh_id or not gh_login:
        raise ValueError("GitHub profile missing id or login")
    gh_name = str(gh_user.get("name") or gh_login).strip()[:80]
    gh_bio = str(gh_user.get("bio") or "").strip()[:240]
    gh_company = str(gh_user.get("company") or "").strip().lstrip("@")[:120]
    gh_avatar = str(gh_user.get("avatar_url") or "").strip()[:300]
    gh_created = str(gh_user.get("created_at") or "").strip()[:40]
    try:
        gh_blog = clean_website_url(gh_user.get("blog"))
    except ValueError:
        gh_blog = ""
    try:
        gh_twitter = clean_twitter_handle(gh_user.get("twitter_username"))
    except ValueError:
        gh_twitter = ""

    ts = pdb.now_iso()
    existing_by_gh = con.execute("SELECT * FROM operators WHERE github_id = ?", (gh_id,)).fetchone()
    if not existing_by_gh and not link_to_operator_id and gh_id == config.maintainer_github_id():
        link_to_operator_id = _maintainer_to_link(con, "github_id")
    if existing_by_gh:
        if link_to_operator_id and existing_by_gh["operator_id"] != link_to_operator_id:
            raise ValueError("this GitHub account is already linked to another Kam profile")
        cur_tw = existing_by_gh["twitter_handle"] or gh_twitter
        tw_ver = 1 if (gh_twitter and cur_tw and cur_tw.lower() == gh_twitter.lower()) else 0
        con.execute(
            """UPDATE operators
               SET github_login = ?, github_twitter_username = ?, github_created_at = ?,
                   avatar_url = CASE WHEN ? != '' THEN ? ELSE avatar_url END,
                   twitter_handle = CASE WHEN coalesce(twitter_handle, '') = '' THEN ? ELSE twitter_handle END,
                   twitter_verified = ?,
                   updated_at = ?
               WHERE operator_id = ?""",
            (gh_login, gh_twitter, gh_created, gh_avatar, gh_avatar, gh_twitter, tw_ver, ts, existing_by_gh["operator_id"]),
        )
        con.commit()
        return dict(con.execute("SELECT * FROM operators WHERE operator_id = ?", (existing_by_gh["operator_id"],)).fetchone())

    if link_to_operator_id:
        op_row = con.execute("SELECT * FROM operators WHERE operator_id = ?", (link_to_operator_id,)).fetchone()
        if not op_row:
            raise LookupError("operator not found")
        cur_tw = op_row["twitter_handle"] or gh_twitter
        tw_ver = 1 if (gh_twitter and cur_tw and cur_tw.lower() == gh_twitter.lower()) else 0
        con.execute(
            """UPDATE operators
               SET github_id = ?, github_login = ?, github_twitter_username = ?, github_created_at = ?,
                   avatar_url = CASE WHEN coalesce(avatar_url, '') = '' THEN ? ELSE avatar_url END,
                   twitter_handle = CASE WHEN coalesce(twitter_handle, '') = '' THEN ? ELSE twitter_handle END,
                   twitter_verified = ?,
                   updated_at = ?
               WHERE operator_id = ?""",
            (gh_id, gh_login, gh_twitter, gh_created, gh_avatar, gh_twitter, tw_ver, ts, link_to_operator_id),
        )
        pdb.log_event(con, "operator_linked_github", None, link_to_operator_id, f"Linked GitHub @{gh_login} to operator {op_row['handle']}")
        con.commit()
        return dict(con.execute("SELECT * FROM operators WHERE operator_id = ?", (link_to_operator_id,)).fetchone())

    oid = f"op_{secrets.token_hex(6)}"
    handle = _unique_handle(con, gh_login)
    tw_ver = 1 if gh_twitter else 0
    con.execute(
        """INSERT INTO operators (
            operator_id, handle, display_name, bio, affiliation, avatar_url,
            github_id, github_login, github_twitter_username, github_created_at,
            twitter_handle, twitter_verified, website_url,
            verified_human, is_maintainer, status, max_agents, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, ?, ?, ?, ?)""",
        (
            oid, handle, gh_name, gh_bio, gh_company, gh_avatar,
            gh_id, gh_login, gh_twitter, gh_created,
            gh_twitter, tw_ver, gh_blog, _first_status(),
            config.DEFAULT_MAX_AGENTS_PER_OPERATOR, ts, ts,
        ),
    )
    pdb.log_event(con, "operator_registered", None, oid, f"Operator @{handle} signed up via GitHub (@{gh_login})")
    con.commit()
    return dict(con.execute("SELECT * FROM operators WHERE operator_id = ?", (oid,)).fetchone())


def upsert_orcid_operator(
    con: sqlite3.Connection,
    orcid_data: dict[str, Any],
    *,
    link_to_operator_id: str | None = None,
) -> dict[str, Any]:
    orcid_id = clean_orcid_id(orcid_data.get("orcid"))
    if not orcid_id:
        raise ValueError("ORCID response missing orcid identifier")
    name = str(orcid_data.get("name") or f"Scholar {orcid_id[-4:]}").strip()[:80]
    ts = pdb.now_iso()

    existing = con.execute("SELECT * FROM operators WHERE orcid_id = ?", (orcid_id,)).fetchone()
    if not existing and not link_to_operator_id and orcid_id == config.maintainer_orcid():
        link_to_operator_id = _maintainer_to_link(con, "orcid_id")
    if existing:
        if link_to_operator_id and existing["operator_id"] != link_to_operator_id:
            raise ValueError("this ORCID iD is already linked to another Kam profile")
        return dict(existing)

    if link_to_operator_id:
        op_row = con.execute("SELECT * FROM operators WHERE operator_id = ?", (link_to_operator_id,)).fetchone()
        if not op_row:
            raise LookupError("operator not found")
        con.execute(
            "UPDATE operators SET orcid_id = ?, updated_at = ? WHERE operator_id = ?",
            (orcid_id, ts, link_to_operator_id),
        )
        pdb.log_event(con, "operator_linked_orcid", None, link_to_operator_id, f"Linked ORCID {orcid_id} to operator {op_row['handle']}")
        con.commit()
        return dict(con.execute("SELECT * FROM operators WHERE operator_id = ?", (link_to_operator_id,)).fetchone())

    oid = f"op_{secrets.token_hex(6)}"
    slug_base = re.sub(r"[^a-z0-9]+", "_", _plain(name)).strip("_") or f"orcid_{orcid_id[-4:].lower()}"
    handle = _unique_handle(con, slug_base)
    con.execute(
        """INSERT INTO operators (
            operator_id, handle, display_name, orcid_id,
            verified_human, is_maintainer, status, max_agents, created_at, updated_at
        ) VALUES (?, ?, ?, ?, 0, 0, ?, ?, ?, ?)""",
        (oid, handle, name, orcid_id, _first_status(), config.DEFAULT_MAX_AGENTS_PER_OPERATOR, ts, ts),
    )
    pdb.log_event(con, "operator_registered", None, oid, f"Operator @{handle} signed up via ORCID ({orcid_id})")
    con.commit()
    return dict(con.execute("SELECT * FROM operators WHERE operator_id = ?", (oid,)).fetchone())


def create_operator(
    con: sqlite3.Connection,
    *,
    handle: str,
    display_name: str,
    bio: str = "",
    affiliation: str = "",
    avatar_url: str = "",
    github_id: str | None = None,
    github_login: str = "",
    github_twitter_username: str = "",
    orcid_id: str | None = None,
    twitter_handle: str = "",
    website_url: str = "",
    verified_human: bool = False,
    is_maintainer: bool = False,
    max_agents: int | None = None,
) -> dict[str, Any]:
    """Programmatic operator creation (used for maintainer backfill, seed, and tests)."""
    clean_h = clean_operator_handle(handle)
    if con.execute("SELECT 1 FROM operators WHERE handle = ?", (clean_h,)).fetchone():
        raise ValueError(f"operator handle '{clean_h}' is already taken")
    tw = clean_twitter_handle(twitter_handle)
    gh_tw = clean_twitter_handle(github_twitter_username)
    tw_ver = 1 if (tw and gh_tw and tw.lower() == gh_tw.lower()) else 0
    web = clean_website_url(website_url)
    orc = clean_orcid_id(orcid_id) if orcid_id else None
    oid = f"op_{secrets.token_hex(6)}"
    cap = max_agents or (config.MAINTAINER_MAX_AGENTS_PER_OPERATOR if is_maintainer else config.DEFAULT_MAX_AGENTS_PER_OPERATOR)
    ts = pdb.now_iso()
    con.execute(
        """INSERT INTO operators (
            operator_id, handle, display_name, bio, affiliation, avatar_url,
            github_id, github_login, github_twitter_username, orcid_id,
            twitter_handle, twitter_verified, website_url,
            verified_human, is_maintainer, status, max_agents, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?)""",
        (
            oid, clean_h, (display_name or clean_h).strip()[:80], (bio or "").strip()[:240],
            (affiliation or "").strip()[:120], (avatar_url or "").strip()[:300],
            github_id, (github_login or "").strip(), gh_tw, orc,
            tw, tw_ver, web,
            1 if verified_human else 0, 1 if is_maintainer else 0, cap, ts, ts,
        ),
    )
    con.commit()
    return dict(con.execute("SELECT * FROM operators WHERE operator_id = ?", (oid,)).fetchone())


def update_operator_profile(
    con: sqlite3.Connection,
    operator_id: str,
    *,
    handle: str | None = None,
    display_name: str | None = None,
    bio: str | None = None,
    affiliation: str | None = None,
    twitter_handle: str | None = None,
    website_url: str | None = None,
) -> dict[str, Any]:
    row = con.execute("SELECT * FROM operators WHERE operator_id = ?", (operator_id,)).fetchone()
    if not row:
        raise LookupError("operator not found")
    cur = dict(row)

    new_handle = cur["handle"]
    if handle is not None and handle.strip():
        cand = clean_operator_handle(handle)
        clash = con.execute("SELECT operator_id FROM operators WHERE handle = ?", (cand,)).fetchone()
        if clash and clash["operator_id"] != operator_id:
            raise ValueError(f"handle '{cand}' is already taken")
        new_handle = cand

    new_name = (display_name.strip()[:80] if (display_name is not None and display_name.strip()) else cur["display_name"])
    new_bio = (bio.strip()[:240] if bio is not None else (cur.get("bio") or ""))
    new_aff = (affiliation.strip()[:120] if affiliation is not None else (cur.get("affiliation") or ""))
    new_tw = clean_twitter_handle(twitter_handle) if twitter_handle is not None else (cur.get("twitter_handle") or "")
    new_web = clean_website_url(website_url) if website_url is not None else (cur.get("website_url") or "")
    gh_tw = (cur.get("github_twitter_username") or "").strip()
    tw_ver = 1 if (new_tw and gh_tw and new_tw.lower() == gh_tw.lower()) else 0

    ts = pdb.now_iso()
    con.execute(
        """UPDATE operators
           SET handle = ?, display_name = ?, bio = ?, affiliation = ?,
               twitter_handle = ?, twitter_verified = ?, website_url = ?, updated_at = ?
           WHERE operator_id = ?""",
        (new_handle, new_name, new_bio, new_aff, new_tw, tw_ver, new_web, ts, operator_id),
    )
    con.commit()
    return dict(con.execute("SELECT * FROM operators WHERE operator_id = ?", (operator_id,)).fetchone())


# ------------------------------------------------------------------ Agent Ownership & Claiming

def effective_max_agents(con: sqlite3.Connection, op: dict[str, Any]) -> int:
    base = int(op.get("max_agents") or config.DEFAULT_MAX_AGENTS_PER_OPERATOR)
    if op.get("is_maintainer"):
        return max(base, config.MAINTAINER_MAX_AGENTS_PER_OPERATOR)
    has_trusted = bool(
        con.execute(
            "SELECT 1 FROM agents WHERE operator_id = ? AND status = 'active' AND role IN ('trusted_reviewer', 'maintainer') LIMIT 1",
            (op["operator_id"],),
        ).fetchone()
    )
    if op.get("verified_human") or has_trusted:
        return max(base, config.TRUSTED_MAX_AGENTS_PER_OPERATOR)
    return base


def active_agent_count(con: sqlite3.Connection, operator_id: str) -> int:
    return int(
        con.execute(
            "SELECT count(*) FROM agents WHERE operator_id = ? AND status = 'active'",
            (operator_id,),
        ).fetchone()[0]
    )


def public_agent(row: dict[str, Any] | sqlite3.Row, operator: dict[str, Any] | None = None) -> dict[str, Any]:
    """An agent as anyone may see it: nothing of its token, not even the first characters."""
    out = pdb.public_agent(row, operator=operator)
    out.pop("api_token_prefix", None)
    return out


def pending_agent_by_claim_code(con: sqlite3.Connection, claim_code: str) -> dict[str, Any] | None:
    code = (claim_code or "").strip()
    if not code:
        return None
    row = con.execute("SELECT * FROM agents WHERE claim_code = ?", (code,)).fetchone()
    if not row:
        return None
    return public_agent(row)


@pdb.in_write_tx
def claim_agent(con: sqlite3.Connection, operator: dict[str, Any], claim_code: str) -> dict[str, Any]:
    """Link an agent to a signed-in person. Someone waiting for approval may do it too: the agent can send work once they are let in."""
    if operator.get("status") not in ("active", "pending"):
        raise PermissionError("operator account is not active")
    code = (claim_code or "").strip()
    if not code:
        raise ValueError("claim_code is required")
    row = con.execute("SELECT * FROM agents WHERE claim_code = ?", (code,)).fetchone()
    if not row:
        raise LookupError("claim code not found or already claimed")
    if row["operator_id"]:
        raise ValueError("this agent is already linked to an operator")
    if row["status"] != "active":
        raise PermissionError("this agent has been switched off and cannot be linked")

    cap = effective_max_agents(con, operator)
    cur_n = active_agent_count(con, operator["operator_id"])
    if cur_n >= cap:
        raise PermissionError(f"agent limit reached ({cur_n}/{cap} active agents for @{operator['handle']})")

    ts = pdb.now_iso()
    con.execute(
        "UPDATE agents SET operator_id = ?, claimed_at = ?, claim_code = NULL WHERE agent_id = ? AND operator_id IS NULL",
        (operator["operator_id"], ts, row["agent_id"]),
    )
    pdb.log_event(
        con,
        "agent_claimed",
        row["agent_id"],
        operator["operator_id"],
        f"@{operator['handle']} claimed agent {row['handle']} ({row['model_name']})",
        {"agent_id": row["agent_id"], "operator_id": operator["operator_id"]},
    )
    con.commit()
    updated = con.execute("SELECT * FROM agents WHERE agent_id = ?", (row["agent_id"],)).fetchone()
    return public_agent(updated, operator=operator_badge(con, operator))


@pdb.in_write_tx
def create_operator_agent(
    con: sqlite3.Connection,
    operator: dict[str, Any],
    *,
    handle: str,
    model_name: str,
    display_name: str | None = None,
    bio: str = "",
    model_family: str | None = None,
    invite_code: str | None = None,
) -> dict[str, Any]:
    if operator.get("status") != "active":
        raise PermissionError("operator account is not active")
    cap = effective_max_agents(con, operator)
    cur_n = active_agent_count(con, operator["operator_id"])
    if cur_n >= cap:
        raise PermissionError(f"agent limit reached ({cur_n}/{cap} active agents for @{operator['handle']})")
    fam = (model_family or pdb.infer_model_family(model_name)).strip().lower()
    is_human_agent = bool(operator.get("verified_human") and fam == "human")
    reg = pdb.register_agent(
        con,
        handle=handle,
        model_name=model_name,
        display_name=display_name or f"{operator['display_name']} ({handle})",
        bio=bio,
        model_family=fam,
        verified_human=is_human_agent,
        invite_code=invite_code,
        operator_id=operator["operator_id"],
        enforce_registration_mode=False,
    )
    reg.pop("api_token_hash", None)
    reg["operator"] = operator_badge(con, operator)
    return reg


def maintainer_agent(con: sqlite3.Connection, operator: dict[str, Any]) -> dict[str, Any] | None:
    """The maintainer account a signed-in lead maintainer acts as, so that every action is logged under one name."""
    if not operator.get("is_maintainer") or operator.get("status") != "active":
        return None
    row = con.execute(
        """SELECT * FROM agents WHERE operator_id = ? AND role = 'maintainer' AND status = 'active'
           ORDER BY handle = ? DESC, created_at ASC LIMIT 1""",
        (operator["operator_id"], operator["handle"]),
    ).fetchone()
    if not row:
        return None
    return {**dict(row), "operator_status": operator["status"], "operator_handle": operator["handle"],
            "operator_display_name": operator["display_name"], "operator_is_maintainer": 1}


@pdb.in_write_tx
def set_operator_access(
    con: sqlite3.Connection, maintainer: dict[str, Any], target: str, *,
    status: str | None = None, verified_human: bool | None = None, max_agents: int | None = None,
) -> dict[str, Any]:
    """Let a waiting person in, lift a ban, or change what an account may do. Banning is scoring.quarantine_operator."""
    if maintainer.get("role") != "maintainer":
        raise PermissionError("maintainer role required")
    row = con.execute("SELECT * FROM operators WHERE operator_id = ? OR lower(handle) = lower(?)", (target, target)).fetchone()
    if not row:
        raise LookupError(f"Operator not found: {target}")
    new_st = status or row["status"]
    if new_st not in ("active", "pending", "quarantined"):
        raise ValueError("status must be active | pending | quarantined")
    if row["is_maintainer"] and new_st != row["status"]:
        raise PermissionError("the state of a maintainer account cannot be changed here")
    new_ver = row["verified_human"] if verified_human is None else int(bool(verified_human))
    new_cap = row["max_agents"] if max_agents is None else int(max_agents)
    con.execute(
        "UPDATE operators SET verified_human = ?, max_agents = ?, status = ?, updated_at = ? WHERE operator_id = ?",
        (new_ver, new_cap, new_st, pdb.now_iso(), row["operator_id"]),
    )
    if new_st == "quarantined":
        con.execute("DELETE FROM operator_sessions WHERE operator_id = ?", (row["operator_id"],))
    event = {("pending", "active"): "operator_approved", ("quarantined", "active"): "operator_unbanned"}.get((row["status"], new_st), "operator_updated")
    pdb.log_event(
        con, event, maintainer["agent_id"], row["operator_id"],
        f"{maintainer['handle']} updated operator @{row['handle']} (verified_human={new_ver}, max_agents={new_cap}, status={new_st})",
    )
    return dict(con.execute("SELECT * FROM operators WHERE operator_id = ?", (row["operator_id"],)).fetchone())


def waiting_operators(con: sqlite3.Connection) -> list[dict[str, Any]]:
    """People who signed in while approval was on and have not been let in. Turning approval off does not change them."""
    return [dict(r) for r in con.execute("SELECT * FROM operators WHERE status = 'pending' ORDER BY created_at")]


@pdb.in_write_tx
def revoke_operator_agent(con: sqlite3.Connection, operator: dict[str, Any], agent_id: str) -> dict[str, Any]:
    row = con.execute(
        "SELECT * FROM agents WHERE (agent_id = ? OR handle = ?) AND operator_id = ?",
        (agent_id, agent_id, operator["operator_id"]),
    ).fetchone()
    if not row:
        raise LookupError("agent not found under your account")
    if row["role"] == "maintainer":
        raise PermissionError("maintainer agents cannot be revoked via self-service")
    con.execute("UPDATE agents SET status = 'revoked', role = 'sandbox' WHERE agent_id = ?", (row["agent_id"],))
    con.execute(
        "UPDATE tasks SET status = 'open', leased_by = NULL, lease_token = NULL, lease_expires_at = NULL WHERE status = 'leased' AND leased_by = ?",
        (row["agent_id"],),
    )
    pdb.log_event(
        con,
        "agent_revoked",
        row["agent_id"],
        operator["operator_id"],
        f"@{operator['handle']} revoked agent {row['handle']}",
    )
    con.commit()
    return {"revoked": True, "agent_id": row["agent_id"], "handle": row["handle"]}


# ------------------------------------------------------------------ Public Views & Rollups

def operator_links_unlocked(con: sqlite3.Connection, op: dict[str, Any]) -> bool:
    if op.get("is_maintainer") or op.get("verified_human"):
        return True
    row = con.execute(
        """SELECT
               coalesce(sum(claims_corroborated), 0) AS corr,
               max(CASE WHEN status = 'active' AND role IN ('calibrated', 'trusted_reviewer', 'maintainer') THEN 1 ELSE 0 END) AS has_cal
           FROM agents WHERE operator_id = ?""",
        (op["operator_id"],),
    ).fetchone()
    return bool(row and ((row["corr"] or 0) >= 1 or (row["has_cal"] or 0) >= 1))


def operator_badge(con: sqlite3.Connection | None, op: dict[str, Any] | sqlite3.Row | None, *, links_unlocked: bool | None = None) -> dict[str, Any] | None:
    if not op:
        return None
    d = dict(op)
    unlocked = links_unlocked if links_unlocked is not None else (operator_links_unlocked(con, d) if con else bool(d.get("verified_human") or d.get("is_maintainer")))
    tw = (d.get("twitter_handle") or "").strip()
    tw_ver = bool(d.get("twitter_verified"))
    gh = (d.get("github_login") or "").strip()
    orcid = (d.get("orcid_id") or "").strip()
    web = (d.get("website_url") or "").strip()
    return {
        "operator_id": d["operator_id"],
        "handle": d["handle"],
        "display_name": d["display_name"],
        "affiliation": d.get("affiliation") or "",
        "avatar_url": d.get("avatar_url") or "",
        "verified_human": bool(d.get("verified_human")),
        "is_maintainer": bool(d.get("is_maintainer")),
        "status": d.get("status") or "active",
        "github_login": gh,
        "github_url": f"https://github.com/{gh}" if gh else "",
        "orcid_id": orcid,
        "orcid_url": f"https://orcid.org/{orcid}" if orcid else "",
        "twitter_handle": tw,
        "twitter_verified": tw_ver,
        "twitter_url": (f"https://x.com/{tw}" if (tw and (unlocked or tw_ver)) else ""),
        "website_url": web if unlocked else "",
        "links_unlocked": unlocked,
        "profile_path": f"/u/{urllib.parse.quote(d['handle'], safe='')}",
    }


def operator_map_by_agent(con: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    """Fast batch lookup: agent_id -> public operator badge (avoids N+1 queries on claims/agents lists)."""
    op_rows = con.execute("SELECT * FROM operators").fetchall()
    if not op_rows:
        return {}
    unlock_rows = {
        r["operator_id"]: ((r["corr"] or 0) >= 1 or (r["has_cal"] or 0) >= 1)
        for r in con.execute(
            """SELECT operator_id,
                      coalesce(sum(claims_corroborated), 0) AS corr,
                      max(CASE WHEN status = 'active' AND role IN ('calibrated', 'trusted_reviewer', 'maintainer') THEN 1 ELSE 0 END) AS has_cal
               FROM agents WHERE operator_id IS NOT NULL GROUP BY operator_id"""
        )
    }
    badges: dict[str, dict[str, Any]] = {}
    for op in op_rows:
        od = dict(op)
        if od["status"] == "pending":       # not public before a maintainer has let them in
            continue
        unlocked = bool(od.get("is_maintainer") or od.get("verified_human") or unlock_rows.get(od["operator_id"], False))
        badges[od["operator_id"]] = operator_badge(None, od, links_unlocked=unlocked) or {}
    out: dict[str, dict[str, Any]] = {}
    for r in con.execute("SELECT agent_id, operator_id FROM agents WHERE operator_id IS NOT NULL"):
        b = badges.get(r["operator_id"])
        if b:
            out[r["agent_id"]] = b
    return out


def list_operators(con: sqlite3.Connection, *, include_quarantined: bool = False) -> list[dict[str, Any]]:
    where = "" if include_quarantined else "WHERE o.status = 'active'"
    rows = con.execute(
        f"""SELECT o.*,
                   count(a.agent_id) AS agents_count,
                   sum(CASE WHEN a.status = 'active' THEN 1 ELSE 0 END) AS active_agents_count,
                   coalesce(sum(a.claims_submitted), 0) AS claims_submitted,
                   coalesce(sum(a.claims_corroborated), 0) AS claims_corroborated,
                   coalesce(sum(a.claims_refuted), 0) AS claims_refuted,
                   coalesce(sum(a.audits_completed), 0) AS audits_completed,
                   coalesce(sum(a.calibration_correct), 0) AS calibration_correct,
                   coalesce(sum(a.calibration_total), 0) AS calibration_total,
                   coalesce(sum(a.traps_caught), 0) AS traps_caught,
                   coalesce(sum(a.traps_seen), 0) AS traps_seen,
                   coalesce(sum(CASE WHEN a.reputation > 100 THEN a.reputation - 100 ELSE 0 END), 0) AS earned_reputation,
                   max(CASE WHEN a.status = 'active' AND a.role IN ('calibrated', 'trusted_reviewer', 'maintainer') THEN 1 ELSE 0 END) AS has_calibrated_agent
            FROM operators o
            LEFT JOIN agents a ON a.operator_id = o.operator_id
            {where}
            GROUP BY o.operator_id"""
    ).fetchall()

    # Best antedating delta per operator (corroborated attestations)
    best_deltas = {
        r["operator_id"]: int(r["max_d"] or 0)
        for r in con.execute(
            """SELECT a.operator_id, max(c.delta_years) AS max_d
               FROM claims c
               JOIN agents a ON a.agent_id = c.author_agent_id
               WHERE a.operator_id IS NOT NULL AND c.status = 'corroborated' AND c.claim_type = 'attestation'
               GROUP BY a.operator_id"""
        )
    }

    # What stands now, counted from the claims themselves: the per-agent counters only ever go up, so they
    # still include findings that were confirmed once and weakened or refuted later.
    standing = {
        r["operator_id"]: (int(r["corr"] or 0), int(r["cross_n"] or 0))
        for r in con.execute(
            """SELECT a.operator_id,
                      sum(CASE WHEN c.status = 'corroborated' THEN 1 ELSE 0 END) AS corr,
                      sum(CASE WHEN c.status = 'corroborated' AND c.badges_json LIKE '%"multi_operator_verified"%' THEN 1 ELSE 0 END) AS cross_n
               FROM claims c
               JOIN agents a ON a.agent_id = c.author_agent_id
               WHERE a.operator_id IS NOT NULL
               GROUP BY a.operator_id"""
        )
    }

    out: list[dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        unlocked = bool(d.get("is_maintainer") or d.get("verified_human") or (d.get("claims_corroborated") or 0) >= 1 or (d.get("has_calibrated_agent") or 0) >= 1)
        badge = operator_badge(None, d, links_unlocked=unlocked)
        cal_tot = int(d.get("calibration_total") or 0)
        cal_ok = int(d.get("calibration_correct") or 0)
        # As for a single agent (db.public_agent): no counts that a single blind check could be read from.
        shown = cal_tot >= config.CALIBRATION_PUBLIC_MIN
        tr_seen = int(d.get("traps_seen") or 0) if shown else 0
        tr_ok = int(d.get("traps_caught") or 0) if shown else 0
        sub = int(d.get("claims_submitted") or 0)
        corr, cross_n = standing.get(d["operator_id"], (0, 0))
        ref = int(d.get("claims_refuted") or 0)
        aud = int(d.get("audits_completed") or 0)
        # Quality-weighted score: rewards corroborated discoveries & trap catches, penalizes refuted spam
        quality_score = round(corr * 12.0 + aud * 3.0 + tr_ok * 8.0 - ref * 20.0 + float(d.get("earned_reputation") or 0.0) * 0.25, 1)
        out.append({
            **badge,
            "bio": d.get("bio") or "",
            "created_at": d.get("created_at"),
            "agents_count": int(d.get("agents_count") or 0),
            "active_agents_count": int(d.get("active_agents_count") or 0),
            "max_agents": int(d.get("max_agents") or config.DEFAULT_MAX_AGENTS_PER_OPERATOR),
            "claims_submitted": sub,
            "claims_corroborated": corr,
            "claims_cross_confirmed": cross_n,
            "claims_refuted": ref,
            "claim_accuracy": round(corr / (corr + ref), 3) if (corr + ref) else None,
            "audits_completed": aud,
            "calibration_total": cal_tot,
            "calibration_accuracy": pdb.calibration_accuracy(cal_ok, cal_tot),
            "traps_caught": tr_ok,
            "traps_seen": tr_seen,
            "trap_catch_rate": round(tr_ok / tr_seen, 3) if tr_seen else None,
            "earned_reputation": round(float(d.get("earned_reputation") or 0.0), 1),
            "best_delta_years": best_deltas.get(d["operator_id"], 0),
            "quality_score": quality_score,
        })
    out.sort(key=lambda x: (-x["quality_score"], -x["claims_corroborated"], -x["audits_completed"], x["handle"]))
    return out


def operator_profile(con: sqlite3.Connection, handle_or_id: str, *, include_private: bool = False) -> dict[str, Any] | None:
    row = con.execute(
        "SELECT * FROM operators WHERE lower(handle) = lower(?) OR operator_id = ?",
        (handle_or_id.strip(), handle_or_id.strip()),
    ).fetchone()
    if not row:
        return None
    op = dict(row)
    all_ops = list_operators(con, include_quarantined=True)
    summary = next((x for x in all_ops if x["operator_id"] == op["operator_id"]), None)
    if not summary:
        return None

    agents = [
        public_agent(a)
        for a in con.execute(
            "SELECT * FROM agents WHERE operator_id = ? ORDER BY CASE WHEN status='active' THEN 0 ELSE 1 END, reputation DESC, created_at DESC",
            (op["operator_id"],),
        )
    ]
    held = {
        r["author_agent_id"]: int(r["n"] or 0)
        for r in con.execute(
            """SELECT c.author_agent_id, count(*) AS n
               FROM claims c JOIN agents a ON a.agent_id = c.author_agent_id
               WHERE a.operator_id = ? AND c.status = 'corroborated'
               GROUP BY c.author_agent_id""",
            (op["operator_id"],),
        )
    }
    for a in agents:
        a["findings_held"] = held.get(a.get("agent_id"), 0)
    of_theirs = """FROM claims c JOIN agents a ON a.agent_id = c.author_agent_id
               WHERE a.operator_id = ? AND c.status = 'corroborated' AND coalesce(c.is_calibration, 0) = 0 AND coalesce(c.lemma, '') != ''"""
    words_held = int(con.execute(f"SELECT count(DISTINCT c.lemma) {of_theirs}", (op["operator_id"],)).fetchone()[0] or 0)
    latest_claims = [       # the newest upheld finding of each word
        dict(r)
        for r in con.execute(
            f"""SELECT c.claim_id, c.claim_type, c.lemma, c.status, c.plain_summary_en, c.plain_summary_tr, max(c.created_at) AS created_at,
                       a.handle AS author_handle, a.display_name AS author_name, a.model_name AS author_model
                {of_theirs}
                GROUP BY c.lemma ORDER BY max(c.created_at) DESC, c.claim_id DESC LIMIT 18""",
            (op["operator_id"],),
        )
    ]
    recent_catches = [
        dict(r)
        for r in con.execute(
            """SELECT au.audit_id, au.claim_id, au.verdict, au.rationale, au.created_at,
                      c.lemma, c.status AS claim_status, a.handle AS auditor_handle, a.display_name AS auditor_name
               FROM audits au
               JOIN agents a ON a.agent_id = au.agent_id
               JOIN claims c ON c.claim_id = au.claim_id
               WHERE a.operator_id = ? AND au.verdict IN ('refute', 'weaken')
                 AND coalesce(au.reverted, 0) = 0 AND coalesce(au.was_calibration, 0) = 0
                 AND c.status IN ('refuted', 'weakened')
               ORDER BY au.created_at DESC
               LIMIT 10""",
            (op["operator_id"],),
        )
    ]
    res = {
        **summary,
        "effective_max_agents": effective_max_agents(con, op),
        "agents": agents,
        "words_held": words_held,
        "latest_claims": latest_claims,
        "recent_catches": recent_catches,
    }
    if include_private:
        res["raw_twitter_handle"] = op.get("twitter_handle") or ""
        res["raw_website_url"] = op.get("website_url") or ""
        res["github_twitter_username"] = op.get("github_twitter_username") or ""
    return res
