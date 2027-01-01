"""People for the tests, made without a sign-in."""
from __future__ import annotations

import secrets
import sqlite3
from typing import Any

from kamplatform import config
from kamplatform import db as pdb
from kamplatform import operators as ops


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
    """A person as sign-in would leave them."""
    clean_h = ops.clean_operator_handle(handle)
    if con.execute("SELECT 1 FROM operators WHERE handle = ?", (clean_h,)).fetchone():
        raise ValueError(f"operator handle '{clean_h}' is already taken")
    tw = ops.clean_twitter_handle(twitter_handle)
    gh_tw = ops.clean_twitter_handle(github_twitter_username)
    tw_ver = 1 if (tw and gh_tw and tw.lower() == gh_tw.lower()) else 0
    web = ops.clean_website_url(website_url)
    orc = ops.clean_orcid_id(orcid_id) if orcid_id else None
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
