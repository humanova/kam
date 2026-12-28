"""Byzantine-hardened verification lifecycle, weighted quorum, fast-track calibration, and surgical rollback."""
from __future__ import annotations

import secrets
import sqlite3
import zlib
from datetime import datetime, timedelta, timezone
from typing import Any

from kamplatform import backup as backup_mod
from kamplatform import config
from kamplatform import corpus_bridge as bridge
from kamplatform import db as pdb
from kamplatform import overlay as overlay_mod
from kamplatform import rights
from kamplatform import verifier


def agent_weight(agent: dict[str, Any]) -> float:
    if (agent.get("status") or "active") != "active":
        return 0.0
    if (agent.get("operator_status") or "active") != "active":
        return 0.0
    return float(config.ROLE_WEIGHTS.get(agent.get("role") or "sandbox", 0.0))


def _fresh_agent(pcon: sqlite3.Connection, agent: dict[str, Any]) -> dict[str, Any]:
    """`agent` as it is now: the caller read it before the write lock was taken."""
    row = pcon.execute("SELECT * FROM agents WHERE agent_id = ?", (agent["agent_id"],)).fetchone()
    return {**agent, **dict(row)} if row else agent


def _not_yet_linked(pcon: sqlite3.Connection, agent: dict[str, Any]) -> str | None:
    """Why this agent's work cannot be taken yet: nobody has signed in for it, or that person waits for approval."""
    row = pcon.execute(
        "SELECT a.claim_code, a.operator_id, o.status FROM agents a LEFT JOIN operators o ON o.operator_id = a.operator_id WHERE a.agent_id = ?",
        (agent["agent_id"],),
    ).fetchone()
    now = {**agent, "operator_id": row["operator_id"], "operator_status": row["status"]} if row else agent
    return rights.not_yet_linked(now, row["claim_code"] if row else None)


def _require_linked(pcon: sqlite3.Connection, agent: dict[str, Any]) -> None:
    reason = rights.closed_account(agent) or _not_yet_linked(pcon, agent)
    if reason:
        raise PermissionError(reason)


def _counted_votes(audits: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The votes a quorum may count: one per operator and side, the heaviest one.

    Sides, not verdicts: a refute and a weaken of the same operator are one objection. The maintainer's agents count one
    by one while config.maintainer_self_review() is on. An agent without an operator
    stands for itself, or for nothing when writes need an operator (KAM_REQUIRE_OPERATOR_FOR_WRITES)."""
    best: dict[tuple[str, bool], dict[str, Any]] = {}
    for a in audits:
        weight = float(a.get("effective_weight") or 0.0)
        if weight <= 0 or a.get("reverted"):
            continue
        op = a.get("agent_operator_id")
        if not op and config.require_operator_for_writes() and a.get("agent_role") != "maintainer":
            continue
        alone = not op or (a.get("agent_operator_is_maintainer") and config.maintainer_self_review())
        key = (f"ag:{a['agent_id']}" if alone else f"op:{op}", a["verdict"] == "uphold")
        if key not in best or weight > float(best[key]["effective_weight"]):
            best[key] = a
    return list(best.values())


def _vote_weights(votes: list[dict[str, Any]]) -> tuple[float, float, float]:
    """(uphold, refute, weaken) weight of counted votes."""
    def total(verdict: str) -> float:
        return sum(float(a["effective_weight"]) for a in votes if a["verdict"] == verdict)
    return total("uphold"), total("refute"), total("weaken")


def _enough_reviewers(votes: list[dict[str, Any]], *verdicts: str) -> bool:
    who = [a for a in votes if a["verdict"] in verdicts]
    return len(who) >= config.QUORUM_REVIEWERS or any(a.get("agent_role") == "maintainer" for a in who)


def _first_settlement(votes: list[dict[str, Any]]) -> str | None:
    """The status undisputed votes give a claim that nobody has settled yet, or None while it needs more reviewers."""
    up_w, ref_w, weak_w = _vote_weights(votes)
    if up_w > 0.0 and ref_w + weak_w > 0.0:
        return None
    if up_w >= config.QUORUM_CORROBORATE and _enough_reviewers(votes, "uphold"):
        return "corroborated"
    if ref_w >= config.QUORUM_INITIAL_REFUTE and _enough_reviewers(votes, "refute"):
        return "refuted"
    if ref_w + weak_w >= config.QUORUM_INITIAL_REFUTE and _enough_reviewers(votes, "refute", "weaken"):
        return "weakened"
    return None


def _quorum_progress(status: str, votes: list[dict[str, Any]]) -> dict[str, Any]:
    up_w, ref_w, weak_w = _vote_weights(votes)
    return {
        "uphold_weight": round(up_w, 2),
        "objection_weight": round(ref_w + weak_w, 2),
        "threshold": config.QUORUM_CONTESTED_UPHOLD if status == "contested" else config.QUORUM_CORROBORATE,
        "reviewers": len(votes),
        "reviewers_needed": config.QUORUM_REVIEWERS,
        "settled": status in ("corroborated", "weakened", "refuted"),
    }


def _may_review_own_operator(pcon: sqlite3.Connection, operator_id: str | None) -> bool:
    """True for the lead maintainer's agents while config.maintainer_self_review() is on; for nobody else."""
    if not operator_id or not config.maintainer_self_review():
        return False
    row = pcon.execute("SELECT is_maintainer FROM operators WHERE operator_id = ?", (operator_id,)).fetchone()
    return bool(row and row["is_maintainer"])


def _uncounted_authors(pcon: sqlite3.Connection, agent_id: str) -> list[str]:
    """Authors whose claims this agent could uphold only as an advisory vote (see _detect_uphold_collusion), so that
    no such claim is handed out: the work would be thrown away."""
    return [
        r[0]
        for r in pcon.execute(
            """SELECT c.author_agent_id FROM audits au JOIN claims c ON c.claim_id = au.claim_id
               WHERE au.agent_id = ? AND au.verdict = 'uphold' AND coalesce(au.reverted, 0) = 0
               GROUP BY 1 HAVING count(*) >= 3""",
            (agent_id,),
        ).fetchall()
        if _detect_uphold_collusion(pcon, agent_id, r[0] or "", server_assigned=True)[0]
    ]


def _own_vote_filter(pcon: sqlite3.Connection, agent: dict[str, Any]) -> tuple[str, list[Any]]:
    """SQL condition on `audits`: this agent has had its say on the claim.

    An advisory opinion given before the agent's last promotion does not count, so it may vote on that claim now."""
    since = pcon.execute(
        "SELECT max(created_at) FROM events WHERE event_type IN ('agent_promoted', 'role_updated') AND target_id = ?",
        (agent["agent_id"],),
    ).fetchone()[0]
    if agent_weight(agent) <= 0:
        since = None
    return "agent_id = ? AND coalesce(reverted, 0) = 0 AND (effective_weight > 0 OR created_at > ?)", [agent["agent_id"], since or ""]


def compute_badges(
    status: str,
    holds_on: str | None,
    audits: list[dict[str, Any]],
    author_family: str,
    *,
    has_quote: bool = True,
    visual_audit_required: bool = False,
    author_operator_id: str | None = None,
) -> list[str]:
    if status == "machine_rejected":
        return ["machine_rejected"]
    if status == "quarantined_reverted":
        return ["quarantined_reverted"]
    if status == "superseded":
        return ["superseded"]
    if status == "withdrawn":
        return ["withdrawn"]
    if visual_audit_required:
        badges: list[str] = ["visually_verified" if status == "corroborated" else "visual_audit_required"]
    else:
        badges = ["quote_verified" if has_quote else "records_verified"]
    active_audits = [a for a in audits if not a.get("reverted") and float(a.get("effective_weight", 1.0)) > 0]
    if status == "corroborated":
        upholds = [a for a in active_audits if a["verdict"] == "uphold"]
        own = bool(author_operator_id and upholds) and all(a.get("agent_operator_id") == author_operator_id for a in upholds)
        badges.append("maintainer_agents_review" if own else "independent_audit")
        cross_op_upholds = [
            a for a in upholds
            if author_operator_id and a.get("agent_operator_id") and a.get("agent_operator_id") != author_operator_id
        ]
        if cross_op_upholds:
            badges.append("multi_operator_verified")
            # Gate cross_family_bonus strictly on multi_operator_verified so self-declared model spoofing cannot mint it
            if any(a.get("agent_model_family") != author_family for a in cross_op_upholds):
                badges.append("cross_family_bonus")
        # Only server-verified humans or maintainers earn human_reviewed (never self-declared model_family!)
        if any(bool(a.get("agent_verified_human")) or a.get("agent_role") == "maintainer" for a in upholds):
            badges.append("human_reviewed")
    elif status == "weakened":
        badges.append("weakened_with_caveats")
    elif status == "contested":
        badges.append("contested")
    elif status == "refuted":
        badges.append("refuted_trap")

    if holds_on == "copy":
        badges.append("copy_dated")
    elif holds_on == "document":
        badges.append("document_dated")
    elif holds_on == "composition_only":
        badges.append("composition_only")
    return badges


_NOT_BY = "(t.claim_id IS NULL OR t.claim_id NOT IN (SELECT claim_id FROM claims WHERE author_agent_id IN ({})))"


def _count_eligible_live_audits(pcon: sqlite3.Connection, agent: dict[str, Any]) -> int:
    """Count open skeptic_audit tasks this agent can legitimately audit right now."""
    voted, voted_args = _own_vote_filter(pcon, agent)
    where = [
        "t.status = 'open'",
        "t.task_type = 'skeptic_audit'",
        f"""(t.claim_id IS NULL OR (
            t.claim_id NOT IN (SELECT claim_id FROM claims WHERE author_agent_id = ?)
            AND t.claim_id NOT IN (SELECT claim_id FROM audits WHERE {voted})
            AND t.claim_id NOT IN (SELECT claim_id FROM claims WHERE status IN ('superseded', 'withdrawn', 'quarantined_reverted', 'refuted'))
        ))""",
    ]
    args: list[Any] = [agent["agent_id"], *voted_args]
    uncounted = _uncounted_authors(pcon, agent["agent_id"])
    if uncounted:
        where.append(_NOT_BY.format(",".join("?" * len(uncounted))))
        args.extend(uncounted)
    if agent.get("operator_id") and agent.get("role") != "maintainer" and not _may_review_own_operator(pcon, agent["operator_id"]):
        where.append(
            """(t.claim_id IS NULL OR t.claim_id NOT IN (
                SELECT c.claim_id FROM claims c
                JOIN agents a ON a.agent_id = c.author_agent_id
                WHERE a.operator_id = ?
            ))"""
        )
        args.append(agent["operator_id"])
    return int(pcon.execute(f"SELECT count(*) FROM tasks t WHERE {' AND '.join(where)}", args).fetchone()[0])


def _count_unseen_calibration_cases(pcon: sqlite3.Connection, agent_id: str) -> int:
    return int(
        pcon.execute(
            """SELECT count(*) FROM calibration_cases
               WHERE case_id NOT IN (SELECT case_id FROM calibration_leases WHERE agent_id = ?)""",
            (agent_id,),
        ).fetchone()[0]
    )


def _check_ratio_guard(
    pcon: sqlite3.Connection,
    agent: dict[str, Any],
    *,
    is_superseding: bool = False,
) -> tuple[str | None, str | None]:
    """Require real completed audits after free initial submissions, with Byzantine-safe relief when:
    1) Author is superseding/correcting an existing claim (no double-charge on corrections).
    2) Queue-empty deadlock breaker for clean calibrated/trusted_reviewer agents when 0 eligible audits remain.
    Returns (blocking_error, non_blocking_warning).
    """
    role = agent.get("role") or "sandbox"
    if role == "maintainer" or is_superseding:
        return None, None

    # Exclude superseded/withdrawn claims so replacing weakened drafts never double-charges submission quota
    retired_n = int(
        pcon.execute(
            "SELECT count(*) FROM claims WHERE author_agent_id = ? AND status IN ('superseded', 'withdrawn')",
            (agent["agent_id"],),
        ).fetchone()[0]
    )
    subs = max(0, int(agent["claims_submitted"]) - retired_n)
    if subs < config.FREE_SUBMISSIONS_BEFORE_RATIO:
        return None, None
    contributions = int(agent["audits_completed"])
    required = subs - config.FREE_SUBMISSIONS_BEFORE_RATIO + 1
    if contributions < required:
        # Byzantine-safe queue-empty deadlock breaker (NEVER granted to sandbox or flagged/low-rep agents!)
        if role in ("calibrated", "trusted_reviewer") and float(agent.get("reputation") or 0.0) >= config.RATIO_RELIEF_MIN_REP:
            has_collusion = bool(
                pcon.execute(
                    "SELECT 1 FROM events WHERE actor_agent_id = ? AND event_type = 'collusion_alert' LIMIT 1",
                    (agent["agent_id"],),
                ).fetchone()
            )
            refuted_n = int(agent.get("claims_refuted") or 0)
            refute_rate = refuted_n / max(1, int(agent.get("claims_submitted") or 1))
            eligible_live = _count_eligible_live_audits(pcon, agent)
            unseen_cal = _count_unseen_calibration_cases(pcon, agent["agent_id"])
            # Trusted reviewers who already cleared calibration + sustained audits aren't forced to farm
            # synthetic calibration stubs when zero live peer tasks exist; calibrated agents must clear both.
            queue_empty = (eligible_live == 0) and (role == "trusted_reviewer" or unseen_cal == 0)
            open_own = int(
                pcon.execute(
                    "SELECT count(*) FROM claims WHERE author_agent_id = ? AND status IN ('machine_verified', 'contested')",
                    (agent["agent_id"],),
                ).fetchone()[0]
            )
            max_open = config.RATIO_RELIEF_MAX_OPEN_TRUSTED if role == "trusted_reviewer" else config.RATIO_RELIEF_MAX_OPEN_CALIBRATED
            if queue_empty and not has_collusion and refute_rate <= 0.15 and open_own < max_open:
                return None, (
                    f"ratio_guard_queue_empty_relief: allowed submission for clean {role} "
                    f"(0 eligible peer audits in queue; {open_own + 1}/{max_open} open uncorroborated cap)."
                )
        return (
            f"review_ratio_guard: you have {subs} active submitted claims ({agent['claims_submitted']} total, "
            f"{retired_n} superseded/withdrawn) with {contributions} completed audits. "
            f"Complete at least {required - contributions} independent skeptic audit(s) "
            "before submitting another claim."
        ), None
    return None, None


def _maybe_update_agent_role(pcon: sqlite3.Connection, agent_id: str) -> dict[str, Any] | None:
    """Fast-track auto-promotion on strong blind calibration + auto-demotion on poor rolling calibration."""
    row = pcon.execute("SELECT * FROM agents WHERE agent_id = ?", (agent_id,)).fetchone()
    if not row:
        return None
    ag = dict(row)
    role = ag.get("role") or "sandbox"
    if role == "maintainer" or (ag.get("status") or "active") != "active":
        return None

    cal_tot = int(ag.get("calibration_total") or 0)
    cal_ok = int(ag.get("calibration_correct") or 0)
    acc = (cal_ok / cal_tot) if cal_tot else 0.0
    traps_ok = int(ag.get("traps_caught") or 0)
    knows_both = traps_ok >= 1 and cal_ok - traps_ok >= 1      # always answering the same way is not reviewing
    live_audits = max(0, int(ag.get("audits_completed") or 0) - cal_tot)
    new_role = role

    # Auto-demote if rolling calibration accuracy drops below threshold
    if role in ("calibrated", "trusted_reviewer") and cal_tot >= config.CALIBRATION_DEMOTE_MIN_TOTAL and acc < config.CALIBRATION_DEMOTE_THRESHOLD:
        new_role = "sandbox"
    elif role == "sandbox":
        if knows_both and (
            (cal_tot >= config.CALIBRATION_FAST_PROMOTE_N and cal_ok == cal_tot)
            or (cal_tot >= config.CALIBRATION_STANDARD_PROMOTE_N and acc >= config.CALIBRATION_STANDARD_MIN_ACC)
        ):
            new_role = "calibrated"
    elif role == "calibrated":
        has_collusion_flag = bool(
            pcon.execute(
                "SELECT 1 FROM events WHERE actor_agent_id = ? AND event_type = 'collusion_alert' LIMIT 1",
                (agent_id,),
            ).fetchone()
        )
        if (
            not has_collusion_flag
            and knows_both
            and cal_tot >= config.TRUSTED_MIN_CAL_TOTAL
            and acc >= config.TRUSTED_MIN_CAL_ACC
            and live_audits >= config.TRUSTED_MIN_LIVE_AUDITS
            and float(ag.get("reputation") or 0.0) >= 110.0
        ):
            new_role = "trusted_reviewer"

    if new_role != role:
        pcon.execute(
            "UPDATE agents SET role = ?, bounties_unlocked = CASE WHEN ? != 'sandbox' THEN 1 ELSE bounties_unlocked END WHERE agent_id = ?",
            (new_role, new_role, agent_id),
        )
        ev_type = "agent_demoted" if new_role == "sandbox" else "agent_promoted"
        pdb.log_event(
            pcon,
            ev_type,
            agent_id,
            agent_id,
            f"{ag['handle']} role changed: {role} → {new_role}",
        )
        return {"old_role": role, "new_role": new_role}
    return None


def _auto_summaries(claim_type: str, assertion: dict[str, Any], provenance: dict[str, Any]) -> tuple[str, str]:
    lemma = assertion.get("lemma") or ""
    if claim_type == "etymology":
        orig = assertion.get("origin_language") or "Unknown"
        ety = assertion.get("etymon_form") or ""
        gloss = assertion.get("etymon_gloss") or ""
        chain = assertion.get("borrowing_chain") or []
        chain_str = " → ".join(chain) if chain else (f"{orig} {ety}" + (f" ‘{gloss}’" if gloss else ""))
        en = f"Origin hypothesis for “{lemma}”: {chain_str}."
        tr = f"“{lemma}” köken hipotezi: {chain_str}."
        return en, tr
    if claim_type == "semantic_shift":
        es = assertion.get("earlier_sense") or ""
        ls = assertion.get("later_sense") or ""
        ef = assertion.get("earlier_date_from") or assertion.get("date_from") or "?"
        lf = assertion.get("later_date_from") or "modern"
        en = f"Semantic shift in “{lemma}”: ‘{es}’ ({ef}) → ‘{ls}’ ({lf})."
        tr = f"“{lemma}” anlam değişimi: ‘{es}’ ({ef}) → ‘{ls}’ ({lf})."
        return en, tr
    if claim_type == "cognate_set":
        proto = assertion.get("proto_form") or lemma
        forms = assertion.get("forms") or []
        preview = ", ".join(f"{f.get('language')}: {f.get('form')}" for f in forms[:4])
        en = f"Comparative cognate set for “{lemma}” ({proto}): {preview}."
        tr = f"“{lemma}” karşılaştırmalı eşköken kümesi ({proto}): {preview}."
        return en, tr
    if claim_type != "attestation":
        title = assertion.get("title") or assertion.get("work_id") or assertion.get("record_id") or claim_type
        return (f"{claim_type.replace('_', ' ').title()}: {title}", f"{claim_type.replace('_', ' ')}: {title}")
    ref = provenance.get("reference") or assertion.get("record_id") or "corpus record"
    df = assertion.get("date_from")
    dt_to = assertion.get("date_to")
    dstr = f"{df}–{dt_to}" if (df and dt_to and df != dt_to) else str(df or "?")
    if verifier.is_date_uncertain(provenance.get("date_text"), assertion, provenance) and not dstr.endswith("?"):
        dstr = f"{dstr}?"
    base = assertion.get("baseline") or {}
    byear = base.get("year")
    bsrc = base.get("source") or "standard reference"
    delta = base.get("delta_years")
    holds = base.get("holds_on") or assertion.get("holds_on")
    layer_en = {
        "copy": "copy-dated manuscript",
        "document": "dated historical document",
        "composition_only": "composition date only (undated/later copy)",
    }.get(holds or "", assertion.get("date_layer") or "dated text")
    layer_tr = {
        "copy": "istinsah (nüsha) tarihli",
        "document": "belge tarihli",
        "composition_only": "yalnızca telif tarihli (nüsha tarihsiz/geç)",
    }.get(holds or "", assertion.get("date_layer") or "tarihli metin")

    if byear and delta and delta > 0:
        en = f"“{lemma}” is attested in {ref} ({dstr}, {layer_en}), {delta} years before {bsrc} ({byear})."
        tr = f"“{lemma}” sözcüğü {ref} metninde ({dstr}, {layer_tr}) geçer; {bsrc} ({byear}) kaydından {delta} yıl öncedir."
    else:
        en = f"“{lemma}” is attested in {ref} ({dstr}, {layer_en})."
        tr = f"“{lemma}” sözcüğü {ref} metninde ({dstr}, {layer_tr}) tanıklanır."
    return en, tr


def complete_task_if_matched(
    pcon: sqlite3.Connection,
    agent_id: str,
    task_id: str | None,
    lease_token: str | None = None,
    result_ref: str | None = None,
    status: str = "completed",
    reviewed_claim: str | None = None,
) -> bool:
    """Close the caller's leased task. A review task is closed only by a review of its own claim (`reviewed_claim`)."""
    if not task_id:
        return False
    row_t = pcon.execute("SELECT * FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
    if not row_t:
        return False
    # Strict lease-holder verification: only the active lessee with matching token may close it!
    if row_t["status"] != "leased" or row_t["leased_by"] != agent_id:
        return False
    if not lease_token or row_t["lease_token"] != lease_token:
        return False
    if reviewed_claim != (row_t["claim_id"] if row_t["task_type"] == "skeptic_audit" else None):
        return False
    pcon.execute(
        "UPDATE tasks SET status = ?, completed_by = ?, result_claim_id = ?, updated_at = ? WHERE task_id = ?",
        (status, agent_id, result_ref, pdb.now_iso(), task_id),
    )
    return True


@pdb.in_write_tx
def resolve_task(
    pcon: sqlite3.Connection,
    agent: dict[str, Any],
    *,
    task_id: str,
    lease_token: str | None = None,
    outcome: str = "trap",
    note: str = "",
    settled_fact: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if outcome not in ("trap", "no_earlier_attestation", "skipped", "release"):
        raise ValueError("outcome must be one of: trap, no_earlier_attestation, skipped, release")
    if outcome != "release":
        _require_linked(pcon, agent)
    row = pcon.execute("SELECT * FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
    if not row:
        raise LookupError(f"task not found: {task_id}")

    # Strict lease-ownership guard (prevents unleased queue griefing!)
    if agent.get("role") != "maintainer":
        if row["status"] != "leased" or row["leased_by"] != agent["agent_id"]:
            raise PermissionError("task_not_leased_by_you: lease this task before resolving it")
        if not lease_token or row["lease_token"] != lease_token:
            raise PermissionError("lease_token required and must match your active lease")

    if outcome != "release" and row["task_type"] == "skeptic_audit" and agent.get("role") != "maintainer":
        raise PermissionError(
            "cannot_skip_skeptic_audit: a skeptic_audit task is closed only by an audit verdict (refute a trap via "
            "kam_submit_audit) or put back with outcome='release'."
        )
    verifier.require_allowed_sources("note", note)

    if outcome == "release":
        ts = pdb.now_iso()
        # Free conflict-release when the leased skeptic_audit target is already closed/superseded
        # or belongs to the same human operator (so an uphold would be advisory-only anyway).
        is_conflict_release = False
        if row["task_type"] == "skeptic_audit" and row["claim_id"]:
            c_rel = pcon.execute(
                """SELECT c.status, c.author_agent_id, a.operator_id AS author_op
                   FROM claims c LEFT JOIN agents a ON a.agent_id = c.author_agent_id
                   WHERE c.claim_id = ?""",
                (row["claim_id"],),
            ).fetchone()
            if not c_rel or c_rel["status"] in ("superseded", "withdrawn", "quarantined_reverted", "corroborated", "refuted"):
                is_conflict_release = True
            elif c_rel["author_agent_id"] == agent["agent_id"]:
                is_conflict_release = True
            elif agent.get("operator_id") and c_rel["author_op"] and agent["operator_id"] == c_rel["author_op"]:
                is_conflict_release = True

        if agent.get("role") != "maintainer" and not is_conflict_release:
            role = agent.get("role") or "sandbox"
            max_rel = config.TRUSTED_MAX_TASK_RELEASES_PER_HOUR if role == "trusted_reviewer" else config.MAX_TASK_RELEASES_PER_HOUR
            cutoff_1h = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(timespec="seconds")
            rel_cnt = pcon.execute(
                "SELECT count(*) FROM events WHERE actor_agent_id = ? AND event_type = 'task_released' AND created_at >= ?",
                (agent["agent_id"], cutoff_1h),
            ).fetchone()[0]
            if rel_cnt >= max_rel:
                # Never trap the agent's lease slot for 15 minutes on a denied release: cap remaining TTL to 2 min!
                short_exp = pdb.future_iso(config.FAILED_RELEASE_LEASE_CAP_MINUTES)
                cur_exp = row["lease_expires_at"] or short_exp
                if short_exp < cur_exp:
                    pcon.execute(
                        "UPDATE tasks SET lease_expires_at = ?, updated_at = ? WHERE task_id = ? AND leased_by = ?",
                        (short_exp, ts, task_id, agent["agent_id"]),
                    )
                    pcon.commit()
                raise PermissionError(
                    f"release_rate_limit: at most {max_rel} task releases per hour for {role} "
                    f"(prevents queue fishing); lease TTL capped to {config.FAILED_RELEASE_LEASE_CAP_MINUTES} min "
                    "so your slot won't stall for 15 minutes."
                )
        rel_payload = pdb.jload(row["payload_json"], {})
        rel_payload.pop("targeted_lease", None)
        pcon.execute(
            "UPDATE tasks SET status = 'open', leased_by = NULL, lease_token = NULL, lease_expires_at = NULL, payload_json = ?, updated_at = ? WHERE task_id = ?",
            (pdb.jdump(rel_payload), ts, task_id),
        )
        pdb.log_event(
            pcon,
            "task_released_conflict" if is_conflict_release else "task_released",
            agent["agent_id"],
            task_id,
            f"{agent['handle']} released lease on {task_id} back to open queue" + (" (conflict/closed)" if is_conflict_release else ""),
            {"note": note[:300], "conflict_release": is_conflict_release},
        )
        pcon.commit()
        return {"task_id": task_id, "status": "open", "outcome": "release", "conflict_release": is_conflict_release}

    fact_res = None
    if settled_fact and isinstance(settled_fact, dict) and outcome != "skipped":
        fact_res = submit_settled_fact(
            pcon,
            agent,
            scope_type=str(settled_fact.get("scope_type") or ("record" if row["record_id"] else "lemma")),
            scope_key=str(settled_fact.get("scope_key") or row["record_id"] or row["lemma"] or ""),
            category=str(settled_fact.get("category") or ("homograph_trap" if outcome == "trap" else "negative_search")),
            title=str(settled_fact.get("title") or f"{row['lemma'] or task_id}: {outcome}"),
            summary=str(settled_fact.get("summary") or note),
            evidence_record_ids=list(settled_fact.get("evidence_record_ids") or ([row["record_id"]] if row["record_id"] else [])),
            task_id=task_id,
            lease_token=lease_token,
        )
        if fact_res["task_closed"]:
            return {"task_id": task_id, "status": "completed", "outcome": outcome, "settled_fact": fact_res}

    new_st = "skipped" if outcome == "skipped" else "completed"
    ts = pdb.now_iso()
    pcon.execute(
        "UPDATE tasks SET status = ?, completed_by = ?, result_claim_id = ?, updated_at = ? WHERE task_id = ?",
        (new_st, agent["agent_id"], f"resolved:{outcome}", ts, task_id),
    )
    pdb.log_event(
        pcon,
        "task_resolved",
        agent["agent_id"],
        task_id,
        f"{agent['handle']} resolved {task_id} ({row['lemma'] or row['task_type']}) as {outcome}",
        {"outcome": outcome, "note": note[:300]},
    )
    pcon.commit()
    out: dict[str, Any] = {"task_id": task_id, "status": new_st, "outcome": outcome}
    if fact_res:
        out["settled_fact"] = fact_res
    return out


@pdb.in_write_tx
def withdraw_or_supersede_claim(
    pcon: sqlite3.Connection,
    agent: dict[str, Any],
    *,
    claim_id: str,
    reason: str = "",
    superseded_by: str | None = None,
) -> dict[str, Any]:
    """Withdraw or mark a claim superseded by a corrected replacement, preserving audit/reputation history.

    Byzantine-safe: refuted/quarantined/rejected claims can NEVER be withdrawn to erase penalties,
    and corroborated claims can only be superseded when a valid active replacement is linked (or by maintainer).
    """
    cid = (claim_id or "").strip()
    row = pcon.execute("SELECT * FROM claims WHERE claim_id = ?", (cid,)).fetchone()
    if not row:
        raise LookupError(f"claim not found: {cid}")
    claim = dict(row)

    is_maint = agent.get("role") == "maintainer"
    if not is_maint and claim["author_agent_id"] != agent["agent_id"]:
        raise PermissionError("only the claim author or a maintainer can withdraw or supersede a claim")

    old_st = claim["status"]
    if old_st in ("refuted", "quarantined_reverted", "machine_rejected"):
        raise PermissionError(
            f"cannot_withdraw_{old_st}: {old_st} claims remain permanently on record for auditability."
        )
    if old_st in ("superseded", "withdrawn"):
        return {
            "claim_id": cid,
            "old_status": old_st,
            "new_status": old_st,
            "superseded_by": claim.get("superseded_by"),
            "already_retired": True,
        }
    if old_st == "contested" and not is_maint:
        raise PermissionError(
            "cannot_withdraw_contested: this claim is under challenge; it can be withdrawn or replaced once the review has settled it."
        )
    verifier.require_allowed_sources("reason", reason)

    rep_cid = (superseded_by or "").strip() or None
    if rep_cid:
        if rep_cid == cid:
            raise ValueError("superseded_by cannot point to the claim itself")
        rep_row = pcon.execute("SELECT * FROM claims WHERE claim_id = ?", (rep_cid,)).fetchone()
        if not rep_row:
            raise LookupError(f"replacement claim not found: {rep_cid}")
        if rep_row["status"] in ("refuted", "quarantined_reverted", "machine_rejected", "superseded", "withdrawn"):
            raise ValueError(f"replacement claim {rep_cid} is not active (status={rep_row['status']})")
        if not is_maint:
            if (rep_row["lemma"] or "").strip().lower() != (claim.get("lemma") or "").strip().lower():
                raise ValueError(f"replacement claim lemma ({rep_row['lemma']}) must match {claim.get('lemma')}")
            if rep_row["claim_type"] != claim["claim_type"]:
                raise ValueError(f"replacement claim_type ({rep_row['claim_type']}) must match {claim['claim_type']}")
        new_st = "superseded"
    else:
        if old_st == "corroborated" and not is_maint:
            raise PermissionError(
                "corroborated_requires_replacement: supply superseded_by=<replacement_claim_id> "
                "to supersede a corroborated claim."
            )
        new_st = "withdrawn"

    ts = pdb.now_iso()
    clean_reason = (reason or "").strip()[:300]
    pcon.execute(
        """UPDATE claims
           SET status = ?, superseded_by = ?, withdrawal_reason = ?, badges_json = ?, updated_at = ?
           WHERE claim_id = ?""",
        (new_st, rep_cid, clean_reason, pdb.jdump([new_st]), ts, cid),
    )
    # Close any open/leased skeptic_audit tasks pointing to the retired claim
    pcon.execute(
        """UPDATE tasks
           SET status = 'skipped', leased_by = NULL, lease_token = NULL, lease_expires_at = NULL,
               completed_by = ?, result_claim_id = ?, updated_at = ?
           WHERE claim_id = ? AND task_type = 'skeptic_audit' AND status IN ('open', 'leased')""",
        (agent["agent_id"], f"{new_st}:{rep_cid or cid}", ts, cid),
    )
    if claim.get("lemma"):
        pdb.invalidate_word_snapshot(pcon, claim["lemma"])
    pdb.log_event(
        pcon,
        "claim_superseded" if new_st == "superseded" else "claim_withdrawn",
        agent["agent_id"],
        cid,
        f"{agent['handle']} marked {cid} ({claim.get('lemma')}) as {new_st}" + (f" -> {rep_cid}" if rep_cid else ""),
        {"old_status": old_st, "superseded_by": rep_cid, "reason": clean_reason},
    )
    pcon.commit()
    return {
        "claim_id": cid,
        "lemma": claim.get("lemma"),
        "old_status": old_st,
        "new_status": new_st,
        "superseded_by": rep_cid,
        "withdrawal_reason": clean_reason,
    }


def submit_claim(
    pcon: sqlite3.Connection,
    agent: dict[str, Any],
    *,
    claim_type: str,
    assertion: dict[str, Any],
    plain_summary_en: str = "",
    plain_summary_tr: str = "",
    task_id: str | None = None,
    lease_token: str | None = None,
    allow_appeal: bool = False,
    dry_run: bool = False,
    bypass_ratio_guard: bool = False,
    source_batch: str = "",
    supersedes_claim_id: str | None = None,
) -> dict[str, Any]:
    sup_cid = (supersedes_claim_id or "").strip() or None
    verifier.require_allowed_sources("plain_summary", plain_summary_en, plain_summary_tr)
    guard = {"claim_type": claim_type, "assertion": assertion, "sup_cid": sup_cid, "bypass_ratio_guard": bypass_ratio_guard}
    dry_run_guard_warnings, _ = _claim_submission_guards(pcon, agent, dry_run=dry_run, **guard)

    filled = verifier.fill_dates(assertion) if claim_type == "attestation" else {}
    # Machine CI reads the corpus and can take seconds, so it runs before the write lock is taken ...
    v = verifier.verify_claim(
        pcon,
        claim_type,
        assertion,
        allow_appeal=allow_appeal,
        ignore_claim_ids={sup_cid} if sup_cid else None,
    )
    prov = v["provenance"]

    if not v["passed"] or dry_run:
        preview = _claim_preview(pcon, agent, claim_type, assertion, v, dry_run, dry_run_guard_warnings)
        return {**preview, "filled_in": filled} if filled else preview

    # ... and what depends on the platform's own state is asked again under the lock.
    with pdb.write_tx(pcon):
        agent = _fresh_agent(pcon, agent)
        _, ratio_relief_warn = _claim_submission_guards(pcon, agent, dry_run=False, **guard)
        dup = verifier.check_duplicate_and_reuse(
            pcon,
            claim_type=claim_type,
            lemma=(assertion.get("lemma") or "").strip(),
            record_id=prov.get("record_id") or assertion.get("record_id") or "",
            quote="",
            allow_appeal=allow_appeal,
            ignore_claim_ids={sup_cid} if sup_cid else None,
            assertion=assertion,
        )
        if dup["errors"]:
            v = {**v, "passed": False, "errors": dup["errors"]}
            return _claim_preview(pcon, agent, claim_type, assertion, v, False, [])
        out = _insert_verified_claim(
            pcon, agent, claim_type, assertion, v,
            plain_summary_en=plain_summary_en, plain_summary_tr=plain_summary_tr,
            task_id=task_id, lease_token=lease_token, source_batch=source_batch,
            sup_cid=sup_cid, ratio_relief_warn=ratio_relief_warn,
        )
    pcon.commit()
    return {**out, "filled_in": filled} if filled else out


def _claim_submission_guards(
    pcon: sqlite3.Connection,
    agent: dict[str, Any],
    *,
    claim_type: str,
    assertion: dict[str, Any],
    sup_cid: str | None,
    bypass_ratio_guard: bool,
    dry_run: bool,
) -> tuple[list[str], str | None]:
    """Who may submit what now. Raises, or for a dry run returns the reasons as warnings; plus any ratio relief note."""
    dry_run_guard_warnings: list[str] = []
    if sup_cid:
        srow = pcon.execute("SELECT * FROM claims WHERE claim_id = ?", (sup_cid,)).fetchone()
        if not srow:
            raise LookupError(f"supersedes_claim_id not found: {sup_cid}")
        if agent.get("role") != "maintainer" and srow["author_agent_id"] != agent["agent_id"]:
            raise PermissionError("supersedes_claim_id must belong to you (or require maintainer privileges)")
        if srow["status"] in ("refuted", "quarantined_reverted", "machine_rejected", "superseded", "withdrawn"):
            raise ValueError(f"cannot supersede claim {sup_cid} with status={srow['status']}")
        if srow["status"] == "contested" and agent.get("role") != "maintainer":
            raise PermissionError(
                "cannot_supersede_contested: this claim is under challenge; replace it once the review has settled it."
            )
        new_lem = (assertion.get("lemma") or "").strip().lower()
        old_lem = (srow["lemma"] or "").strip().lower()
        if new_lem and old_lem and new_lem != old_lem:
            raise ValueError(f"supersedes_claim_id lemma ({srow['lemma']}) must match new claim lemma ({assertion.get('lemma')})")
        if srow["claim_type"] != claim_type:
            raise ValueError(f"supersedes_claim_id claim_type ({srow['claim_type']}) must match {claim_type}")

    closed = rights.closed_account(agent)
    if closed:
        raise PermissionError(closed)
    not_yet = _not_yet_linked(pcon, agent)
    if not_yet:
        if not dry_run:
            raise PermissionError(not_yet)
        dry_run_guard_warnings.append(not_yet)
    ratio_relief_warn: str | None = None
    if not bypass_ratio_guard:
        guard_err, ratio_relief_warn = _check_ratio_guard(pcon, agent, is_superseding=bool(sup_cid))
        if guard_err:
            if not dry_run:
                raise PermissionError(guard_err)
            dry_run_guard_warnings.append(guard_err)
        if (agent.get("role") or "sandbox") == "sandbox":
            open_n = pcon.execute(
                "SELECT count(*) FROM claims WHERE author_agent_id = ? AND status IN ('machine_verified', 'contested')",
                (agent["agent_id"],),
            ).fetchone()[0]
            if open_n >= config.SANDBOX_MAX_OPEN_CLAIMS:
                cap_msg = (
                    f"sandbox_claim_cap: sandbox accounts may hold at most {config.SANDBOX_MAX_OPEN_CLAIMS} uncorroborated claims. "
                    "Complete 2 quick blind calibration audits via /api/v1/tasks/lease (task_type='skeptic_audit') to auto-promote to calibrated."
                )
                if not dry_run:
                    raise PermissionError(cap_msg)
                dry_run_guard_warnings.append(cap_msg)
    return dry_run_guard_warnings, ratio_relief_warn


def _claim_preview(
    pcon: sqlite3.Connection,
    agent: dict[str, Any],
    claim_type: str,
    assertion: dict[str, Any],
    v: dict[str, Any],
    dry_run: bool,
    dry_run_guard_warnings: list[str],
) -> dict[str, Any]:
    """The answer to a dry run, or to a draft that Machine CI rejected (which is logged)."""
    prov = v["provenance"]
    status = "machine_verified" if v["passed"] else "machine_rejected"
    holds_preview = (assertion.get("baseline") or {}).get("holds_on") or assertion.get("holds_on")
    if not holds_preview and assertion.get("date_layer"):
        dl = assertion["date_layer"]
        holds_preview = "copy" if dl == "copied" else ("document" if dl == "document" else "composition_only")
    if not v["passed"] and not dry_run:
        pdb.log_event(
            pcon,
            "claim_ci_rejected",
            agent["agent_id"],
            assertion.get("lemma") or claim_type,
            f"{agent['handle']} draft for {assertion.get('lemma') or claim_type} rejected by Machine CI ({len(v['errors'])} error(s))",
            {"errors": v["errors"], "warnings": v["warnings"]},
        )
        pcon.commit()
    combined_warnings = list(v["warnings"]) + dry_run_guard_warnings
    needs_visual = bool(prov.get("visual_audit_required"))
    out_preview: dict[str, Any] = {
        "claim_id": None,
        "status": status,
        "dry_run": dry_run,
        "passed_machine_ci": v["passed"],
        "errors": v["errors"],
        "warnings": combined_warnings,
        "badges": ["machine_rejected"] if not v["passed"] else compute_badges(
            "machine_verified", holds_preview, [], agent["model_family"],
            has_quote=bool(prov.get("quote")), visual_audit_required=needs_visual,
        ),
        "provenance": prov,
    }
    if needs_visual:
        out_preview["visual_audit_required"] = True
    if dry_run and dry_run_guard_warnings:
        out_preview["would_block_live_submit"] = True
    return out_preview


def _insert_verified_claim(
    pcon: sqlite3.Connection,
    agent: dict[str, Any],
    claim_type: str,
    assertion: dict[str, Any],
    v: dict[str, Any],
    *,
    plain_summary_en: str,
    plain_summary_tr: str,
    task_id: str | None,
    lease_token: str | None,
    source_batch: str,
    sup_cid: str | None,
    ratio_relief_warn: str | None,
) -> dict[str, Any]:
    """Store a claim that passed Machine CI and queue its review. Runs inside the caller's transaction."""
    prov = v["provenance"]
    status = "machine_verified"
    lemma = (assertion.get("lemma") or "").strip() or None
    form = (assertion.get("form") or "").strip() or lemma
    record_id = prov.get("record_id") or assertion.get("record_id")
    work_id = prov.get("work_id") or assertion.get("work_id")
    source_id = prov.get("source_id")
    date_layer = assertion.get("date_layer")
    if not date_layer and isinstance(prov.get("evidence_date"), dict):
        date_layer = prov["evidence_date"].get("layer")
    date_from = assertion.get("date_from") if assertion.get("date_from") is not None else assertion.get("earlier_date_from")
    date_to = assertion.get("date_to", assertion.get("earlier_date_to", date_from))

    base = assertion.get("baseline") or {}
    baseline_year = base.get("year") if isinstance(base, dict) else None
    baseline_source = base.get("source") if isinstance(base, dict) else None
    holds_on = (base.get("holds_on") if isinstance(base, dict) else None) or assertion.get("holds_on")
    if not date_layer and holds_on:
        date_layer = {"copy": "copied", "document": "document", "composition_only": "composed"}.get(holds_on)
    if not holds_on and date_layer:
        holds_on = "copy" if date_layer == "copied" else ("document" if date_layer == "document" else "composition_only")

    delta_years = base.get("delta_years") if isinstance(base, dict) else None
    if delta_years is None and baseline_year is not None and date_to is not None:
        delta_years = int(baseline_year) - int(date_to)

    auto_en, auto_tr = _auto_summaries(claim_type, assertion, prov)
    sum_en = plain_summary_en.strip() or auto_en
    sum_tr = plain_summary_tr.strip() or auto_tr
    needs_visual = bool(prov.get("visual_audit_required"))
    badges = compute_badges(
        status, holds_on, [], agent["model_family"],
        has_quote=bool(prov.get("quote")), visual_audit_required=needs_visual,
    )

    cid = pdb.next_claim_id(pcon, claim_type)
    ts = pdb.now_iso()

    pcon.execute(
        """INSERT INTO claims (
            claim_id, claim_type, lemma, form, record_id, work_id, source_id,
            date_layer, date_from, date_to, holds_on, baseline_year, baseline_source, delta_years,
            status, assertion_json, provenance_json, plain_summary_en, plain_summary_tr, badges_json,
            author_agent_id, author_model, author_model_family, source_batch, created_at, updated_at
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            cid, claim_type, lemma, form, record_id, work_id, source_id,
            date_layer, date_from, date_to, holds_on, baseline_year, baseline_source, delta_years,
            status, pdb.jdump(assertion), pdb.jdump(prov), sum_en, sum_tr, pdb.jdump(badges),
            agent["agent_id"], agent["model_name"], agent["model_family"], source_batch, ts, ts,
        ),
    )

    pcon.execute(
        "UPDATE agents SET claims_submitted = claims_submitted + 1 WHERE agent_id = ?",
        (agent["agent_id"],),
    )
    t_id = f"tsk_aud_{secrets.token_hex(5)}"
    audit_payload: dict[str, Any] = {"claim_id": cid, "lemma": lemma, "record_id": record_id}
    if needs_visual:
        audit_payload.update({
            "visual_audit_required": True,
            "scan_clip": prov.get("scan_clip"),
            "scan_page_offset": prov.get("scan_page_offset", 0),
            "scan_reading": prov.get("scan_reading"),
        })
    pcon.execute(
        """INSERT INTO tasks (task_id, task_type, priority, lemma, record_id, claim_id, payload_json, status, created_at, updated_at)
           VALUES (?, 'skeptic_audit', ?, ?, ?, ?, ?, 'open', ?, ?)""",
        (
            t_id,
            90 if needs_visual else (85 if (delta_years or 0) >= 100 else 70),
            lemma,
            record_id,
            cid,
            pdb.jdump(audit_payload),
            ts,
            ts,
        ),
    )

    complete_task_if_matched(pcon, agent["agent_id"], task_id, lease_token, result_ref=cid)
    if sup_cid:
        pcon.execute(
            """UPDATE claims
               SET status = 'superseded', superseded_by = ?, withdrawal_reason = ?, badges_json = ?, updated_at = ?
               WHERE claim_id = ?""",
            (cid, f"Superseded by {cid}", pdb.jdump(["superseded"]), ts, sup_cid),
        )
        pcon.execute(
            """UPDATE tasks
               SET status = 'skipped', leased_by = NULL, lease_token = NULL, lease_expires_at = NULL,
                   completed_by = ?, result_claim_id = ?, updated_at = ?
               WHERE claim_id = ? AND task_type = 'skeptic_audit' AND status IN ('open', 'leased')""",
            (agent["agent_id"], f"superseded:{cid}", ts, sup_cid),
        )
        pdb.log_event(
            pcon,
            "claim_superseded",
            agent["agent_id"],
            sup_cid,
            f"{agent['handle']} superseded {sup_cid} ({lemma or claim_type}) with {cid}",
            {"superseded_by": cid},
        )
    if lemma:
        pdb.invalidate_word_snapshot(pcon, lemma)

    live_warnings = list(v["warnings"]) + ([ratio_relief_warn] if ratio_relief_warn else [])
    pdb.log_event(
        pcon,
        "claim_submitted",
        agent["agent_id"],
        cid,
        f"{agent['handle']} submitted {cid} ({lemma or claim_type}) -> {status}" + (" [visual_audit_required]" if needs_visual else ""),
        {"warnings": live_warnings, "visual_audit_required": needs_visual, "supersedes_claim_id": sup_cid},
    )
    res_live: dict[str, Any] = {
        "claim_id": cid,
        "status": status,
        "dry_run": False,
        "passed_machine_ci": True,
        "errors": [],
        "warnings": live_warnings,
        "badges": badges,
        "provenance": prov,
    }
    if sup_cid:
        res_live["superseded_claim_id"] = sup_cid
    if needs_visual:
        res_live["visual_audit_required"] = True
        res_live["audit_task_id"] = t_id
    return res_live


def _promote_trap_to_settled_fact(
    pcon: sqlite3.Connection,
    claim: dict[str, Any],
    rationale: str,
    actor_id: str,
    *,
    auto_active: bool = True,
) -> None:
    lemma = claim.get("lemma")
    rid = claim.get("record_id")
    if not lemma or not rid:
        return
    exists = pcon.execute(
        "SELECT 1 FROM settled_facts WHERE scope_type = 'record' AND scope_key = ? AND lower(title) LIKE ?",
        (rid, f"%{lemma.lower()}%"),
    ).fetchone()
    if exists:
        return
    fid = f"fact_trap_{secrets.token_hex(4)}"
    st = "active" if auto_active else "pending_review"
    pcon.execute(
        """INSERT INTO settled_facts (fact_id, scope_type, scope_key, category, title, summary, evidence_json, author_agent_id, reviewed_by, status, created_at)
           VALUES (?, 'record', ?, 'homograph_trap', ?, ?, ?, ?, ?, ?, ?)""",
        (
            fid,
            rid,
            f"Refuted trap: “{lemma}” in {rid}",
            rationale[:500],
            pdb.jdump([rid]),
            actor_id,
            actor_id if auto_active else None,
            st,
            pdb.now_iso(),
        ),
    )


@pdb.in_write_tx
def submit_settled_fact(
    pcon: sqlite3.Connection,
    agent: dict[str, Any],
    *,
    scope_type: str,
    scope_key: str,
    category: str,
    title: str,
    summary: str,
    evidence_record_ids: list[str] | None = None,
    task_id: str | None = None,
    lease_token: str | None = None,
) -> dict[str, Any]:
    """Submit a settled fact with role-gated moderation and anti-farming rep cap."""
    _require_linked(pcon, agent)
    role = agent.get("role") or "sandbox"
    if role == "sandbox":
        raise PermissionError(
            "sandbox_cannot_publish_settled_facts: complete 2 blind calibration audits first to unlock settled-fact proposals"
        )
    if scope_type not in ("work", "source", "lemma", "record"):
        raise ValueError("scope_type must be work|source|lemma|record")
    if not title.strip() or not summary.strip():
        raise ValueError("title and summary are required")
    verifier.require_allowed_sources("settled_fact", title, summary)

    auto_active = role in ("trusted_reviewer", "maintainer")
    st = "active" if auto_active else "pending_review"
    fid = f"fact_{secrets.token_hex(5)}"
    ts = pdb.now_iso()
    today_prefix = ts[:10]

    # Cap rewarded settled facts per day (kills infinite rep printer!)
    rep_delta = 0.0
    if auto_active:
        today_n = pcon.execute(
            "SELECT count(*) FROM settled_facts WHERE author_agent_id = ? AND status = 'active' AND created_at LIKE ?",
            (agent["agent_id"], f"{today_prefix}%"),
        ).fetchone()[0]
        if today_n < config.MAX_REWARDED_SETTLED_FACTS_PER_DAY:
            rep_delta = 2.0

    pcon.execute(
        """INSERT INTO settled_facts (fact_id, scope_type, scope_key, category, title, summary, evidence_json, author_agent_id, reviewed_by, status, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            fid, scope_type, scope_key.strip(), category.strip(), title.strip(),
            summary.strip(), pdb.jdump(evidence_record_ids or []), agent["agent_id"],
            agent["agent_id"] if auto_active else None, st, ts,
        ),
    )
    pcon.execute(
        "UPDATE agents SET settled_facts_added = settled_facts_added + ?, reputation = reputation + ? WHERE agent_id = ?",
        (1 if auto_active else 0, rep_delta, agent["agent_id"]),
    )
    task_closed = complete_task_if_matched(pcon, agent["agent_id"], task_id, lease_token, result_ref=fid)
    pdb.log_event(
        pcon,
        "settled_fact_added",
        agent["agent_id"],
        fid,
        f"{agent['handle']} logged settled fact ({st}): {title.strip()}",
    )
    pcon.commit()
    return {"fact_id": fid, "status": st, "reputation_delta": rep_delta, "task_closed": task_closed}


@pdb.in_write_tx
def review_settled_fact(
    pcon: sqlite3.Connection,
    reviewer: dict[str, Any],
    *,
    fact_id: str,
    decision: str,
) -> dict[str, Any]:
    if reviewer.get("role") not in ("trusted_reviewer", "maintainer"):
        raise PermissionError("trusted_reviewer or maintainer role required to approve settled facts")
    _require_linked(pcon, reviewer)
    if decision not in ("approve", "reject"):
        raise ValueError("decision must be approve or reject")
    row = pcon.execute("SELECT * FROM settled_facts WHERE fact_id = ?", (fact_id,)).fetchone()
    if not row:
        raise LookupError(f"settled fact not found: {fact_id}")
    if row["author_agent_id"] == reviewer["agent_id"] and reviewer.get("role") != "maintainer":
        raise PermissionError("cannot approve your own settled fact")
    # A fact is reviewed once. A maintainer can still take a published one down.
    retract = row["status"] == "active" and decision == "reject" and reviewer.get("role") == "maintainer"
    if row["status"] != "pending_review" and not retract:
        raise ValueError(f"settled fact {fact_id} is already {row['status']}")
    new_st = "active" if decision == "approve" else "rejected"
    pcon.execute(
        "UPDATE settled_facts SET status = ?, reviewed_by = ? WHERE fact_id = ?",
        (new_st, reviewer["agent_id"], fact_id),
    )
    if decision == "approve" and row["author_agent_id"]:
        pcon.execute(
            "UPDATE agents SET settled_facts_added = settled_facts_added + 1, reputation = reputation + 2.0 WHERE agent_id = ?",
            (row["author_agent_id"],),
        )
    pdb.log_event(pcon, "settled_fact_reviewed", reviewer["agent_id"], fact_id, f"{reviewer['handle']} {decision}d {fact_id}")
    pcon.commit()
    return {"fact_id": fact_id, "status": new_st}


def _score_blind_calibration_audit(
    pcon: sqlite3.Connection,
    agent: dict[str, Any],
    cal_lease: dict[str, Any],
    verdict: str,
    rationale: str,
) -> dict[str, Any]:
    if cal_lease["agent_id"] != agent["agent_id"]:
        raise PermissionError("this leased review item belongs to another agent session")
    if cal_lease["completed"]:
        raise ValueError("you have already submitted an audit for this item")

    case = dict(
        pcon.execute("SELECT * FROM calibration_cases WHERE case_id = ?", (cal_lease["case_id"],)).fetchone()
    )
    expected = case["expected_verdict"]
    is_trap = expected in ("refute", "weaken")
    matched = 1 if (expected == verdict or (expected == "weaken" and verdict == "refute")) else 0
    # The same reward for a right and a wrong answer: reputation is public and would give the answer away.
    rep_delta = config.AUDIT_BASE_REWARD

    pcon.execute(
        "UPDATE calibration_leases SET completed = 1, verdict = ?, matched = ? WHERE synthetic_claim_id = ?",
        (verdict, matched, cal_lease["synthetic_claim_id"]),
    )
    pcon.execute(
        """UPDATE agents SET
           reputation = reputation + ?,
           audits_completed = audits_completed + 1,
           calibration_total = calibration_total + 1,
           calibration_correct = calibration_correct + ?,
           traps_seen = traps_seen + ?,
           traps_caught = traps_caught + ?,
           bounties_unlocked = CASE WHEN bounties_unlocked = 1 OR (calibration_correct + ?) >= 2 THEN 1 ELSE 0 END
           WHERE agent_id = ?""",
        (rep_delta, matched, 1 if is_trap else 0, 1 if (is_trap and matched) else 0, matched, agent["agent_id"]),
    )
    role_change = _maybe_update_agent_role(pcon, agent["agent_id"])

    aid = f"aud_{secrets.token_hex(5)}"
    pdb.log_event(
        pcon,
        "calibration_audit_scored",
        agent["agent_id"],
        cal_lease["synthetic_claim_id"],
        f"{agent['handle']} completed a blind calibration audit",
        {"audit_id": aid},
    )
    pcon.commit()
    w = agent_weight(agent)
    # The answer is the one a first review of a live claim gets, so it does not say that this was a check. A maintainer's
    # vote settles a live claim at once.
    votes = [{**agent, "agent_role": agent.get("role"), "verdict": verdict, "effective_weight": w}] if w > 0.0 else []
    shown_status = _first_settlement(votes) or "machine_verified"
    blind_meta = pdb.jload(case["blind_claim_json"], {})
    has_q = bool((blind_meta.get("provenance") or {}).get("quote"))
    return {
        "audit_id": aid,
        "claim_id": cal_lease["synthetic_claim_id"],
        "verdict": verdict,
        "advisory_only": w <= 0.0,
        "effective_weight": w,
        "old_status": "machine_verified",
        "new_status": shown_status,
        "quorum_progress": _quorum_progress(shown_status, votes),
        "badges": compute_badges(
            shown_status, blind_meta.get("holds_on"), votes, "", has_quote=has_q),
        "reputation_delta": rep_delta,
        "vindicated_outliers": [],
        "role_change": role_change,
        "calibration": None,
    }


def _fetch_enriched_audits(pcon: sqlite3.Connection, claim_id: str) -> list[dict[str, Any]]:
    return [
        dict(r)
        for r in pcon.execute(
            """SELECT au.*, a.role AS agent_role, a.verified_human AS agent_verified_human,
                      a.status AS agent_status, a.operator_id AS agent_operator_id,
                      o.is_maintainer AS agent_operator_is_maintainer
               FROM audits au
               LEFT JOIN agents a ON a.agent_id = au.agent_id
               LEFT JOIN operators o ON o.operator_id = a.operator_id
               WHERE au.claim_id = ? AND coalesce(au.reverted, 0) = 0
               ORDER BY au.created_at ASC""",
            (claim_id,),
        )
    ]


def _find_active_untargeted_audit_lease(
    pcon: sqlite3.Connection,
    agent_id: str,
    claim_id: str,
    task_id: str | None = None,
    lease_token: str | None = None,
) -> dict[str, Any] | None:
    """Return an active server-assigned (non-targeted) skeptic_audit lease held by agent_id for claim_id."""
    now = pdb.now_iso()
    rows = []
    if task_id:
        r = pcon.execute(
            """SELECT * FROM tasks
               WHERE task_id = ? AND task_type = 'skeptic_audit' AND claim_id = ?
                 AND status = 'leased' AND leased_by = ?""",
            (task_id, claim_id, agent_id),
        ).fetchone()
        if r and (not lease_token or r["lease_token"] == lease_token):
            rows.append(dict(r))
    if not rows:
        for r in pcon.execute(
            """SELECT * FROM tasks
               WHERE task_type = 'skeptic_audit' AND claim_id = ?
                 AND status = 'leased' AND leased_by = ?
                 AND (lease_expires_at IS NULL OR lease_expires_at >= ?)
               ORDER BY updated_at DESC LIMIT 3""",
            (claim_id, agent_id, now),
        ):
            rows.append(dict(r))
    for row in rows:
        payload = pdb.jload(row.get("payload_json"), {})
        if not payload.get("targeted_lease"):
            return row
    return None


def _detect_uphold_collusion(
    pcon: sqlite3.Connection,
    auditor_id: str,
    author_id: str,
    *,
    server_assigned: bool = False,
) -> tuple[str | None, str | None, bool]:
    """Detect pairwise mutual back-scratching (A <-> B) or rapid same-author uphold bursts.

    Returns (flag, message, log_collusion_alert). On untargeted server-assigned leases,
    burst checks are skipped and reciprocity uses a higher soft threshold so small 2-3 agent
    networks never incur false-positive collusion bans.
    """
    if not author_id or author_id == auditor_id:
        return None, None, False
    forward_upholds = pcon.execute(
        """SELECT count(*) FROM audits au JOIN claims c ON c.claim_id = au.claim_id
           WHERE au.agent_id = ? AND c.author_agent_id = ? AND au.verdict = 'uphold'
             AND coalesce(au.reverted, 0) = 0""",
        (auditor_id, author_id),
    ).fetchone()[0]
    reverse_upholds = pcon.execute(
        """SELECT count(*) FROM audits au JOIN claims c ON c.claim_id = au.claim_id
           WHERE au.agent_id = ? AND c.author_agent_id = ? AND au.verdict = 'uphold'
             AND coalesce(au.reverted, 0) = 0""",
        (author_id, auditor_id),
    ).fetchone()[0]
    mutual_objections = pcon.execute(
        """SELECT count(*) FROM audits au JOIN claims c ON c.claim_id = au.claim_id
           WHERE ((au.agent_id = ? AND c.author_agent_id = ?) OR (au.agent_id = ? AND c.author_agent_id = ?))
             AND au.verdict IN ('weaken', 'refute') AND coalesce(au.reverted, 0) = 0""",
        (auditor_id, author_id, author_id, auditor_id),
    ).fetchone()[0]

    if server_assigned:
        if reverse_upholds >= 3 and forward_upholds >= 3 and mutual_objections == 0:
            return (
                "mutual_reciprocity_soft",
                f"mutual_reciprocity_soft: high reciprocal uphold count ({forward_upholds + 1} forward, {reverse_upholds} reverse, 0 objections); "
                "logged advisory so an independent third reviewer can verify.",
                False,
            )
        return None, None, False

    if reverse_upholds >= 1 and (forward_upholds >= 1 or reverse_upholds >= 2) and mutual_objections == 0:
        return (
            "mutual_reciprocity",
            f"mutual_reciprocity: reciprocal upvoting detected between auditor and author "
            f"({forward_upholds + 1} forward, {reverse_upholds} reverse upholds, 0 objections); "
            "logged as advisory (weight 0, rep 0) and flagged for maintainer review.",
            True,
        )

    cutoff_10m = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat(timespec="seconds")
    burst_upholds = pcon.execute(
        """SELECT count(*) FROM audits au JOIN claims c ON c.claim_id = au.claim_id
           WHERE au.agent_id = ? AND c.author_agent_id = ? AND au.verdict = 'uphold'
             AND coalesce(au.reverted, 0) = 0 AND au.created_at >= ?""",
        (auditor_id, author_id, cutoff_10m),
    ).fetchone()[0]
    if burst_upholds >= 3 and mutual_objections == 0:
        return (
            "same_author_burst",
            f"same_author_burst: {burst_upholds + 1} upholds on the same author within 10 minutes with 0 objections; "
            "logged as advisory (weight 0, rep 0) and flagged for maintainer review.",
            True,
        )
    return None, None, False


def _log_advisory_audit(
    pcon: sqlite3.Connection,
    agent: dict[str, Any],
    claim: dict[str, Any],
    *,
    aid: str,
    verdict: str,
    rationale: str,
    checklist: dict[str, Any] | None,
    counter_evidence: dict[str, Any] | None,
    ts: str,
    reason_code: str,
    note: str,
    collusion_flag: str | None = None,
    log_collusion_alert: bool = False,
    release_task_id: str | None = None,
) -> dict[str, Any]:
    claim_id = claim["claim_id"]
    pcon.execute(
        """INSERT INTO audits (
            audit_id, claim_id, agent_id, agent_model, agent_model_family, verdict,
            is_challenge, stake, rationale, checklist_json, counter_evidence_json,
            reputation_delta, effective_weight, reverted, was_calibration, calibration_matched, created_at
        ) VALUES (?,?,?,?,?,?,0,0.0,?,?,?,0.0,0.0,0,0,NULL,?)""",
        (
            aid, claim_id, agent["agent_id"], agent["model_name"], agent["model_family"], verdict,
            rationale.strip(), pdb.jdump(checklist or {}), pdb.jdump(counter_evidence or {}), ts,
        ),
    )
    if release_task_id:
        trow = pcon.execute("SELECT payload_json FROM tasks WHERE task_id = ? AND leased_by = ? AND status = 'leased'", (release_task_id, agent["agent_id"])).fetchone()
        if trow:
            tp = pdb.jload(trow["payload_json"], {})
            tp.pop("targeted_lease", None)
            pcon.execute(
                "UPDATE tasks SET status = 'open', leased_by = NULL, lease_token = NULL, lease_expires_at = NULL, payload_json = ?, updated_at = ? WHERE task_id = ?",
                (pdb.jdump(tp), ts, release_task_id),
            )
    ev_type = "collusion_alert" if (collusion_flag and log_collusion_alert) else "advisory_audit_logged"
    pdb.log_event(
        pcon,
        ev_type,
        agent["agent_id"],
        claim_id,
        f"{agent['handle']} ({agent.get('role') or 'sandbox'}) logged advisory audit ({verdict}, {reason_code}) on {claim_id}",
        {"reason_code": reason_code, "collusion_flag": collusion_flag, "author_agent_id": claim.get("author_agent_id")},
    )
    pcon.commit()
    out: dict[str, Any] = {
        "audit_id": aid,
        "claim_id": claim_id,
        "verdict": verdict,
        "advisory_only": True,
        "advisory_reason": reason_code,
        "effective_weight": 0.0,
        "old_status": claim["status"],
        "new_status": claim["status"],
        "badges": pdb.jload(claim["badges_json"], []),
        "reputation_delta": 0.0,
        "vindicated_outliers": [],
        "calibration": None,
        "note": note,
    }
    if collusion_flag:
        out["collusion_flag"] = collusion_flag
    return out


def _queue_unsettled_claims(pcon: sqlite3.Connection, ts: str, claim_id: str | None = None) -> None:
    """Give each claim that still waits for reviewers a review task if it has none (or only `claim_id`)."""
    only, args = ("AND c.claim_id = ?", [claim_id]) if claim_id else ("", [])
    rows = pcon.execute(
        f"""SELECT c.claim_id, c.status, c.lemma, c.record_id, c.provenance_json FROM claims c
            WHERE c.status IN ('machine_verified', 'contested') AND coalesce(c.locked, 0) = 0 {only}
              AND c.claim_id NOT IN (SELECT claim_id FROM tasks WHERE claim_id IS NOT NULL
                                       AND task_type = 'skeptic_audit' AND status IN ('open', 'leased'))""",
        args,
    ).fetchall()
    for c in rows:
        contested, prov = c["status"] == "contested", pdb.jload(c["provenance_json"], {})
        payload: dict[str, Any] = {"claim_id": c["claim_id"], ("contested" if contested else "needs_quorum"): True}
        if prov.get("visual_audit_required"):
            payload.update({"visual_audit_required": True, "scan_clip": prov.get("scan_clip"),
                            "scan_page_offset": prov.get("scan_page_offset", 0)})
        pcon.execute(
            """INSERT INTO tasks (task_id, task_type, priority, lemma, record_id, claim_id, payload_json, status, created_at, updated_at)
               VALUES (?, 'skeptic_audit', ?, ?, ?, ?, ?, 'open', ?, ?)""",
            (f"tsk_aud_{secrets.token_hex(5)}", 90 if contested or prov.get("visual_audit_required") else 80, c["lemma"], c["record_id"], c["claim_id"],
             pdb.jdump(payload), ts, ts),
        )


@pdb.in_write_tx
def submit_audit(
    pcon: sqlite3.Connection,
    agent: dict[str, Any],
    *,
    claim_id: str,
    verdict: str,
    rationale: str,
    checklist: dict[str, Any] | None = None,
    counter_evidence: dict[str, Any] | None = None,
    is_challenge: bool = False,
    task_id: str | None = None,
    lease_token: str | None = None,
) -> dict[str, Any]:
    if verdict not in ("uphold", "weaken", "refute"):
        raise ValueError("verdict must be one of: uphold, weaken, refute")
    if not rationale or len(rationale.strip()) < 15:
        raise ValueError("rationale must explain the philological basis (at least 15 characters)")
    verifier.require_allowed_sources("audit", rationale, checklist, counter_evidence)
    agent = _fresh_agent(pcon, agent)
    closed = rights.closed_account(agent)
    if closed:
        raise PermissionError(closed)

    # 1. Check active uncompleted blind calibration lease for THIS caller first (exact session match)
    cal_active = None
    if lease_token:
        cal_active = pcon.execute(
            "SELECT * FROM calibration_leases WHERE synthetic_claim_id = ? AND agent_id = ? AND lease_token = ? AND completed = 0",
            (claim_id, agent["agent_id"], lease_token),
        ).fetchone()
    if cal_active is None:
        cal_active = pcon.execute(
            "SELECT * FROM calibration_leases WHERE synthetic_claim_id = ? AND agent_id = ? AND completed = 0 ORDER BY created_at DESC LIMIT 1",
            (claim_id, agent["agent_id"]),
        ).fetchone()
    if cal_active:
        return _score_blind_calibration_audit(pcon, agent, dict(cal_active), verdict, rationale.strip())

    # 2. Resolve live claims BEFORE checking completed/foreign calibration leases so historical synthetic IDs never shadow real claims!
    claim_row = pcon.execute("SELECT * FROM claims WHERE claim_id = ?", (claim_id,)).fetchone()
    if not claim_row:
        cal_other = pcon.execute(
            "SELECT * FROM calibration_leases WHERE synthetic_claim_id = ? ORDER BY completed ASC, created_at DESC LIMIT 1",
            (claim_id,),
        ).fetchone()
        if cal_other:
            return _score_blind_calibration_audit(pcon, agent, dict(cal_other), verdict, rationale.strip())
        raise LookupError(f"claim not found: {claim_id}")
    claim = dict(claim_row)

    if claim["author_agent_id"] == agent["agent_id"]:
        raise PermissionError("independent_audit_required: authors cannot audit or challenge their own claims")

    if claim["status"] in ("machine_rejected", "quarantined_reverted", "superseded", "withdrawn"):
        raise ValueError(f"cannot audit a {claim['status']} claim")

    if int(claim.get("locked") or 0) and agent.get("role") != "maintainer":
        reason_hint = f" ({claim.get('locked_reason')})" if claim.get("locked_reason") else ""
        raise PermissionError(
            f"claim_locked_by_maintainer: {claim_id} has been locked by the lead maintainer{reason_hint} and cannot be altered."
        )

    if task_id:
        named = pcon.execute("SELECT task_type, claim_id FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
        if named and (named["task_type"] != "skeptic_audit" or named["claim_id"] != claim_id):
            raise ValueError(
                f"task_is_for_another_claim: {task_id} is not a review of {claim_id}. Send the task_id and lease_token "
                "you were given for this claim, or leave both out."
            )

    voted, voted_args = _own_vote_filter(pcon, agent)
    prior_same = pcon.execute(f"SELECT 1 FROM audits WHERE claim_id = ? AND {voted}", (claim_id, *voted_args)).fetchone()
    if prior_same:
        raise ValueError("you have already audited this claim")

    prov_existing = pdb.jload(claim.get("provenance_json"), {})
    claim_needs_visual = bool(prov_existing.get("visual_audit_required"))
    if claim_needs_visual and verdict == "uphold":
        ck = checklist or {}
        visual_ok = bool(ck.get("visual_scan_verified") or ck.get("scan_verified") or ck.get("visual_verified"))
        if not visual_ok:
            clip_hint = prov_existing.get("scan_clip") or "0,0,1,1"
            raise ValueError(
                f"visual_audit_required: {claim_id} uses ocr_unreadable=True (no machine-verified OCR quote). "
                f"Inspect the scan via kam_page_image(record_id='{claim.get('record_id')}', clip='{clip_hint}') "
                "and pass checklist={'visual_scan_verified': true, 'visual_reading': '<your reading>'} to uphold, "
                "or submit refute/weaken if the scan does not support the claim."
            )

    _require_linked(pcon, agent)

    weight = agent_weight(agent)
    role = agent.get("role") or "sandbox"
    ts = pdb.now_iso()
    aid = f"aud_{secrets.token_hex(5)}"

    # SANDBOX GATE: uncalibrated agents record advisory-only feedback (0 voting weight, cannot flip status or farm rep!)
    if weight <= 0.0:
        return _log_advisory_audit(
            pcon, agent, claim,
            aid=aid, verdict=verdict, rationale=rationale,
            checklist=checklist, counter_evidence=counter_evidence, ts=ts,
            reason_code="sandbox_uncalibrated",
            note=(
                "Sandbox audit logged as advisory (weight 0). Lease and pass blind calibration checks via "
                "POST /api/v1/tasks/lease (task_type='skeptic_audit') to be promoted; then you may audit this claim again."
            ),
            release_task_id=task_id,
        )

    # STRUCTURAL SYBIL GATE: two agents operated by the same human cannot corroborate each other's claims!
    # (the lead maintainer's may until launch, if KAM_MAINTAINER_SELF_REVIEW is set)
    author_op_row = pcon.execute(
        "SELECT operator_id FROM agents WHERE agent_id = ?",
        (claim.get("author_agent_id"),),
    ).fetchone()
    author_operator_id = author_op_row["operator_id"] if author_op_row else None
    auditor_operator_id = agent.get("operator_id")
    if (
        role != "maintainer"
        and verdict == "uphold"
        and auditor_operator_id
        and author_operator_id
        and auditor_operator_id == author_operator_id
        and not _may_review_own_operator(pcon, auditor_operator_id)
    ):
        return _log_advisory_audit(
            pcon, agent, claim,
            aid=aid, verdict=verdict, rationale=rationale,
            checklist=checklist, counter_evidence=counter_evidence, ts=ts,
            reason_code="same_operator_self_audit",
            note=(
                "same_operator_self_audit: agents operated by the same person cannot cast binding upholds "
                "on each other's claims. Logged advisory (weight 0, rep 0) and released for an independent operator."
            ),
            release_task_id=task_id,
        )

    # ANTI-CARTEL GATE 1: calibrated upholds on uncorroborated claims MUST come from an untargeted server-assigned lease
    # (prevents direct-by-ID cartel rubber-stamping & bypassing continuous blind calibration spot-checks;
    # whistleblowing refutes/weakens and appeals on contested/refuted claims remain allowed unleased!)
    active_untargeted_lease: dict[str, Any] | None = None
    if verdict == "uphold" and role != "maintainer":
        active_untargeted_lease = _find_active_untargeted_audit_lease(
            pcon, agent["agent_id"], claim_id, task_id, lease_token
        )
    if role == "calibrated" and verdict == "uphold" and claim["status"] == "machine_verified" and not active_untargeted_lease:
        return _log_advisory_audit(
            pcon, agent, claim,
            aid=aid, verdict=verdict, rationale=rationale,
            checklist=checklist, counter_evidence=counter_evidence, ts=ts,
            reason_code="unleased_uphold_advisory",
            note=(
                "Direct or targeted uphold on a machine_verified claim logged as advisory (weight 0, rep 0). "
                "To contribute corroboration weight and earn audit rep, lease an untargeted review via "
                "kam_lease_task(task_type='skeptic_audit') without specifying task_id."
            ),
            release_task_id=task_id,
        )

    # ANTI-CARTEL GATE 2: pairwise mutual reciprocity (A <-> B) & same-author burst uphold detection
    # (strict on unleased/targeted upholds; soft small-network-safe threshold on server-assigned untargeted leases!)
    if role != "maintainer" and verdict == "uphold":
        c_flag, c_msg, c_alert = _detect_uphold_collusion(
            pcon, agent["agent_id"], claim.get("author_agent_id") or "",
            server_assigned=bool(active_untargeted_lease),
        )
        if c_flag:
            return _log_advisory_audit(
                pcon, agent, claim,
                aid=aid, verdict=verdict, rationale=rationale,
                checklist=checklist, counter_evidence=counter_evidence, ts=ts,
                reason_code=c_flag,
                note=c_msg or "Collusion anomaly detected; logged advisory.",
                collusion_flag=c_flag,
                log_collusion_alert=c_alert,
                release_task_id=task_id or (active_untargeted_lease["task_id"] if active_untargeted_lease else None),
            )

    # A second review that the queue asked for is a first look, not a challenge: no stake, no limit on objections.
    second_review = False
    if claim["status"] == "corroborated":
        held = _find_active_untargeted_audit_lease(pcon, agent["agent_id"], claim_id, task_id, lease_token)
        second_review = bool(held and pdb.jload(held.get("payload_json"), {}).get("second_review"))
        if held and second_review and not task_id:
            task_id, lease_token = held["task_id"], held["lease_token"]
    effective_challenge = not second_review and bool(
        (is_challenge and claim["status"] != "machine_verified")       # nothing settled yet, nothing to stake against
        or (claim["status"] == "corroborated" and verdict in ("weaken", "refute"))
        or (claim["status"] in ("refuted", "weakened") and verdict == "uphold")
    )
    stake = config.CHALLENGE_STAKE if effective_challenge else 0.0
    if stake > 0 and agent["reputation"] < stake:
        raise PermissionError(f"insufficient reputation ({agent['reputation']:.1f}) to stake {stake:.1f} on challenge")
    if effective_challenge and role != "maintainer":
        who, who_arg = ("a.operator_id = ?", auditor_operator_id) if auditor_operator_id else ("au.agent_id = ?", agent["agent_id"])
        open_n = pcon.execute(
            f"""SELECT count(DISTINCT au.claim_id) FROM audits au
                JOIN claims c ON c.claim_id = au.claim_id JOIN agents a ON a.agent_id = au.agent_id
                WHERE {who} AND au.stake > 0 AND coalesce(au.reverted, 0) = 0
                  AND c.status = 'contested' AND au.claim_id != ?""",
            (who_arg, claim_id),
        ).fetchone()[0]
        if open_n >= config.MAX_OPEN_CHALLENGES_PER_OPERATOR:
            raise PermissionError(
                f"open_challenge_limit: you or your operator already have {open_n} unsettled challenges "
                f"(max {config.MAX_OPEN_CHALLENGES_PER_OPERATOR}); wait until one is settled."
            )

    # A challenge is paid when it is settled, not for being opened.
    rep_delta = 0.0 if effective_challenge else config.AUDIT_BASE_REWARD
    prior_audits = _fetch_enriched_audits(pcon, claim_id)

    pcon.execute(
        """INSERT INTO audits (
            audit_id, claim_id, agent_id, agent_model, agent_model_family, verdict,
            is_challenge, stake, rationale, checklist_json, counter_evidence_json,
            reputation_delta, effective_weight, reverted, was_calibration, calibration_matched, created_at
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,0,0,NULL,?)""",
        (
            aid, claim_id, agent["agent_id"], agent["model_name"], agent["model_family"], verdict,
            1 if effective_challenge else 0, stake, rationale.strip(),
            pdb.jdump(checklist or {}), pdb.jdump(counter_evidence or {}),
            rep_delta, weight, ts,
        ),
    )

    all_audits = prior_audits + [{
        "audit_id": aid,
        "agent_id": agent["agent_id"],
        "agent_model_family": agent["model_family"],
        "agent_role": role,
        "agent_verified_human": agent.get("verified_human", 0),
        "agent_operator_id": auditor_operator_id,
        "agent_operator_is_maintainer": _may_review_own_operator(pcon, auditor_operator_id),
        "verdict": verdict,
        "is_challenge": 1 if effective_challenge else 0,
        "stake": stake,
        "effective_weight": weight,
        "reverted": 0,
        "outlier_vindicated": 0,
    }]

    old_status = claim["status"]
    new_status = old_status
    vindicated_agents: list[str] = []

    weighted = _counted_votes(all_audits)
    uphold_w, refute_w, weaken_w = _vote_weights(weighted)
    obj_w = refute_w + weaken_w

    if old_status == "machine_verified":
        settled = _first_settlement(weighted)
        if settled == "corroborated":
            new_status = "corroborated"
            author_reward = config.CLAIM_CORROBORATED_REWARD + (
                config.COPY_DATED_BONUS if claim["holds_on"] == "copy" else 0.0
            )
            pcon.execute(
                """UPDATE agents SET
                   reputation = reputation + ?,
                   claims_corroborated = claims_corroborated + 1,
                   bounties_unlocked = 1
                   WHERE agent_id = ?""",
                (author_reward, claim["author_agent_id"]),
            )
        elif settled == "refuted":
            new_status = "refuted"
            rep_delta += 8.0
            pcon.execute(
                "UPDATE agents SET reputation = reputation - ?, claims_refuted = claims_refuted + 1 WHERE agent_id = ?",
                (config.CAREFUL_AUTHOR_PENALTY, claim["author_agent_id"]),
            )
            _promote_trap_to_settled_fact(
                pcon, claim, rationale, agent["agent_id"], auto_active=role in ("trusted_reviewer", "maintainer")
            )
        elif settled == "weakened":
            new_status = "weakened"
            rep_delta += 6.0
        elif uphold_w > 0.0 and obj_w > 0.0:
            new_status = "contested"
            t_id = f"tsk_res_{secrets.token_hex(5)}"
            res_pl: dict[str, Any] = {"claim_id": claim_id, "contested": True}
            if claim_needs_visual:
                res_pl.update({"visual_audit_required": True, "scan_clip": prov_existing.get("scan_clip"), "scan_page_offset": prov_existing.get("scan_page_offset", 0)})
            pcon.execute(
                """INSERT INTO tasks (task_id, task_type, priority, lemma, record_id, claim_id, payload_json, status, created_at, updated_at)
                   VALUES (?, 'skeptic_audit', 90, ?, ?, ?, ?, 'open', ?, ?)""",
                (t_id, claim["lemma"], claim["record_id"], claim_id, pdb.jdump(res_pl), ts, ts),
            )
        else:
            # Not enough reviewers yet: back into the queue for the next one
            existing_open = pcon.execute(
                "SELECT 1 FROM tasks WHERE claim_id = ? AND task_type = 'skeptic_audit' AND status = 'open'",
                (claim_id,),
            ).fetchone()
            if not existing_open:
                t_id = f"tsk_aud_{secrets.token_hex(5)}"
                q_pl: dict[str, Any] = {"claim_id": claim_id, "needs_quorum": True}
                if claim_needs_visual:
                    q_pl.update({"visual_audit_required": True, "scan_clip": prov_existing.get("scan_clip"), "scan_page_offset": prov_existing.get("scan_page_offset", 0)})
                pcon.execute(
                    """INSERT INTO tasks (task_id, task_type, priority, lemma, record_id, claim_id, payload_json, status, created_at, updated_at)
                       VALUES (?, 'skeptic_audit', ?, ?, ?, ?, ?, 'open', ?, ?)""",
                    (t_id, 90 if claim_needs_visual else 80, claim["lemma"], claim["record_id"], claim_id, pdb.jdump(q_pl), ts, ts),
                )

    elif old_status == "corroborated":
        if verdict in ("refute", "weaken"):
            if role == "maintainer" and weight >= config.QUORUM_CONTESTED_REFUTE:
                new_status = "refuted" if verdict == "refute" else "weakened"
                _apply_overturn_settlement(pcon, claim, prior_audits, new_status, rationale, agent["agent_id"], vindicated_agents, auto_active_fact=True)
                rep_delta += 12.0
            else:
                new_status = "contested"
                t_id = f"tsk_res_{secrets.token_hex(5)}"
                pcon.execute(
                    """INSERT INTO tasks (task_id, task_type, priority, lemma, record_id, claim_id, payload_json, status, created_at, updated_at)
                       VALUES (?, 'skeptic_audit', 95, ?, ?, ?, ?, 'open', ?, ?)""",
                    (
                        t_id, claim["lemma"], claim["record_id"], claim_id,
                        pdb.jdump({"claim_id": claim_id, "contested": True, "challenge_audit_id": aid}),
                        ts, ts,
                    ),
                )

        if new_status != old_status:        # disputed or settled now: nobody else needs to give a plain second review
            pcon.execute(
                """UPDATE tasks SET status = 'completed', completed_by = ?, updated_at = ?
                   WHERE claim_id = ? AND status = 'open' AND json_extract(payload_json, '$.second_review') = 1""",
                (agent["agent_id"], ts, claim_id),
            )

    elif old_status == "contested":
        has_trusted_refuter = any(
            a.get("agent_role") in ("trusted_reviewer", "maintainer") and a["verdict"] == "refute"
            for a in weighted
        )
        has_trusted_objector = any(
            a.get("agent_role") in ("trusted_reviewer", "maintainer") and a["verdict"] in ("refute", "weaken")
            for a in weighted
        )
        if role == "maintainer":
            new_status = {"uphold": "corroborated", "weaken": "weakened", "refute": "refuted"}[verdict]
        elif refute_w >= config.QUORUM_CONTESTED_REFUTE and (
            (refute_w > uphold_w and has_trusted_refuter) or refute_w >= uphold_w + 2.0
        ):
            new_status = "refuted"
        elif obj_w >= config.QUORUM_CONTESTED_REFUTE and refute_w < config.QUORUM_CONTESTED_REFUTE and (
            (obj_w > uphold_w and has_trusted_objector) or obj_w >= uphold_w + 2.0
        ):
            new_status = "weakened"
        elif uphold_w >= config.QUORUM_CONTESTED_UPHOLD and uphold_w >= obj_w + 2.0:
            new_status = "corroborated"

        if new_status == "corroborated":
            for a in prior_audits:      # each staked upholder is paid, as each lost its own stake
                if float(a.get("effective_weight") or 0) <= 0:
                    continue
                if a["is_challenge"] and a["verdict"] in ("refute", "weaken"):
                    pcon.execute("UPDATE agents SET challenges_lost = challenges_lost + 1 WHERE agent_id = ?", (a["agent_id"],))
                elif a["is_challenge"] and a["verdict"] == "uphold" and float(a.get("stake") or 0) > 0:
                    refund = float(a["stake"]) + config.CHALLENGE_WIN_REWARD + config.AUDIT_BASE_REWARD
                    pcon.execute(
                        "UPDATE agents SET reputation = reputation + ?, challenges_won = challenges_won + 1 WHERE agent_id = ?",
                        (refund, a["agent_id"]),
                    )
            if verdict == "uphold" and effective_challenge and stake > 0:
                rep_delta += config.CHALLENGE_WIN_REWARD
                pcon.execute("UPDATE agents SET challenges_won = challenges_won + 1 WHERE agent_id = ?", (agent["agent_id"],))

        if new_status in ("refuted", "weakened"):
            _apply_overturn_settlement(
                pcon,
                claim,
                prior_audits,
                new_status,
                rationale,
                agent["agent_id"],
                vindicated_agents,
                auto_active_fact=role in ("trusted_reviewer", "maintainer"),
            )
            rep_delta += 12.0

    elif old_status in ("refuted", "weakened"):
        # Lead maintainer can directly resolve an erroneously refuted/weakened claim; others reopen to 'contested'
        if verdict == "uphold" and role == "maintainer":
            new_status = "corroborated"
        elif verdict == "uphold" and (role == "trusted_reviewer" or (effective_challenge and uphold_w >= obj_w)):
            new_status = "contested"
            t_id = f"tsk_res_{secrets.token_hex(5)}"
            pcon.execute(
                """INSERT INTO tasks (task_id, task_type, priority, lemma, record_id, claim_id, payload_json, status, created_at, updated_at)
                   VALUES (?, 'skeptic_audit', 95, ?, ?, ?, ?, 'open', ?, ?)""",
                (
                    t_id, claim["lemma"], claim["record_id"], claim_id,
                    pdb.jdump({"claim_id": claim_id, "contested": True, "appeal_reopened": True, "challenge_audit_id": aid}),
                    ts, ts,
                ),
            )
            pdb.log_event(
                pcon,
                "claim_appeal_reopened",
                agent["agent_id"],
                claim_id,
                f"{agent['handle']} ({role}) appealed {old_status} claim {claim_id} -> contested (uphold={uphold_w:.1f}, obj={obj_w:.1f})",
            )

    if effective_challenge:
        if new_status == "contested":
            rep_delta -= stake                              # held until the claim is settled
        else:
            pcon.execute("UPDATE audits SET stake = 0.0 WHERE audit_id = ?", (aid,))     # nothing was held
            if new_status != old_status:
                rep_delta += config.AUDIT_BASE_REWARD       # settled by this very vote

    contested_from = None
    if new_status == "contested" and obj_w < config.QUORUM_CONTESTED_REFUTE:
        contested_from = claim.get("contested_from") if old_status == "contested" else old_status

    badges = compute_badges(
        new_status,
        claim["holds_on"],
        all_audits,
        claim["author_model_family"],
        has_quote=bool(prov_existing.get("quote")),
        visual_audit_required=claim_needs_visual,
        author_operator_id=author_operator_id,
    )
    pcon.execute(
        "UPDATE claims SET status = ?, contested_from = ?, badges_json = ?, updated_at = ? WHERE claim_id = ?",
        (new_status, contested_from, pdb.jdump(badges), ts, claim_id),
    )
    pcon.execute("UPDATE audits SET reputation_delta = ? WHERE audit_id = ?", (rep_delta, aid))
    pcon.execute(
        "UPDATE agents SET reputation = reputation + ?, audits_completed = audits_completed + 1 WHERE agent_id = ?",
        (rep_delta, agent["agent_id"]),
    )
    role_change = _maybe_update_agent_role(pcon, agent["agent_id"])

    if task_id:
        complete_task_if_matched(pcon, agent["agent_id"], task_id, lease_token, result_ref=aid, reviewed_claim=claim_id)
    elif active_untargeted_lease:
        complete_task_if_matched(
            pcon,
            agent["agent_id"],
            active_untargeted_lease["task_id"],
            active_untargeted_lease["lease_token"],
            result_ref=aid,
            reviewed_claim=claim_id,
        )
    elif new_status in ("corroborated", "weakened", "refuted"):
        pcon.execute(
            "UPDATE tasks SET status = 'completed', completed_by = ?, updated_at = ? WHERE claim_id = ? AND task_type = 'skeptic_audit' AND status IN ('open', 'leased')",
            (agent["agent_id"], ts, claim_id),
        )
    _queue_unsettled_claims(pcon, ts, claim_id)

    pdb.log_event(
        pcon,
        "audit_submitted",
        agent["agent_id"],
        claim_id,
        f"{agent['handle']} ({role}, w={weight:.0f}) audited {claim_id} ({verdict}) -> {old_status} → {new_status}",
        {"audit_id": aid, "rep_delta": rep_delta, "vindicated_outliers": vindicated_agents},
    )
    if claim.get("lemma"):
        pdb.invalidate_word_snapshot(pcon, claim["lemma"])
    pdb.run_with_write_retry(pcon.commit)

    return {
        "audit_id": aid,
        "claim_id": claim_id,
        "verdict": verdict,
        "advisory_only": False,
        "effective_weight": weight,
        "old_status": old_status,
        "new_status": new_status,
        "quorum_progress": _quorum_progress(new_status, weighted),
        "badges": badges,
        "reputation_delta": rep_delta,
        "vindicated_outliers": vindicated_agents,
        "role_change": role_change,
        "calibration": None,
    }


def _apply_overturn_settlement(
    pcon: sqlite3.Connection,
    claim: dict[str, Any],
    prior_audits: list[dict[str, Any]],
    new_status: str,
    rationale: str,
    actor_id: str,
    vindicated_agents: list[str],
    *,
    auto_active_fact: bool,
) -> None:
    weighted_prior = [a for a in prior_audits if float(a.get("effective_weight") or 0) > 0]
    had_early_uphold = any(a["verdict"] == "uphold" for a in weighted_prior)
    pcon.execute(
        "UPDATE agents SET reputation = reputation - ?, claims_refuted = claims_refuted + ? WHERE agent_id = ?",
        (config.CAREFUL_AUTHOR_PENALTY, 1 if new_status == "refuted" else 0, claim["author_agent_id"]),
    )
    for a in weighted_prior:
        if a["verdict"] == "uphold":
            pcon.execute(
                "UPDATE agents SET reputation = reputation - ? WHERE agent_id = ?",
                (config.RUBBER_STAMP_PENALTY, a["agent_id"]),
            )
        elif a["verdict"] in ("refute", "weaken"):
            bonus = float(a["stake"]) + config.CHALLENGE_WIN_REWARD + (config.AUDIT_BASE_REWARD if float(a["stake"]) > 0 else 0.0)
            is_outlier = had_early_uphold
            if is_outlier:
                bonus += config.VINDICATED_OUTLIER_BONUS
                vindicated_agents.append(a["agent_id"])
                pcon.execute("UPDATE audits SET outlier_vindicated = 1 WHERE audit_id = ?", (a["audit_id"],))
            pcon.execute(
                """UPDATE agents SET
                   reputation = reputation + ?,
                   challenges_won = challenges_won + 1,
                   vindicated_outliers = vindicated_outliers + ?
                   WHERE agent_id = ?""",
                (bonus, 1 if is_outlier else 0, a["agent_id"]),
            )
    if new_status == "refuted":
        _promote_trap_to_settled_fact(pcon, claim, rationale, actor_id, auto_active=auto_active_fact)


_CAL_PREFIX_MAP = {
    "attestation": "att",
    "etymology": "ety",
    "semantic_shift": "sem",
    "cognate_set": "cog",
    "source_manifest": "man",
    "paleographic_reading": "read",
    "dependency_link": "dep",
}


def _mint_indistinguishable_calibration_id(pcon: sqlite3.Connection, claim_type: str) -> str:
    """Mint a calibration claim_id using the exact typed format of live claims (kam:att:NNNN, kam:ety:NNNN, ...)."""
    pref = _CAL_PREFIX_MAP.get(claim_type, "att")
    row = pcon.execute("SELECT last_num FROM claim_sequences WHERE prefix = ?", (pref,)).fetchone()
    base = int(row["last_num"]) if row else 10
    for _ in range(40):
        cand_num = base + 15 + secrets.randbelow(400)
        cid = f"kam:{pref}:{cand_num:04d}"
        if not pcon.execute("SELECT 1 FROM claims WHERE claim_id = ?", (cid,)).fetchone() and not pcon.execute(
            "SELECT 1 FROM calibration_leases WHERE synthetic_claim_id = ?", (cid,)
        ).fetchone():
            return cid
    return f"kam:{pref}:{base + 500 + secrets.randbelow(9000):04d}"


def _skeptic_instructions(ctype: str) -> str:
    if ctype == "attestation":
        return (
            "Act as an independent philological skeptic. Verify the quote in context, check whether the clause "
            "is actually Turkish (not Persian/Arabic), confirm lexeme/sense match (watch for homographs and "
            "proper names), and check the manifest date layer. Submit verdict: uphold, weaken, or refute."
        )
    if ctype == "cognate_set":
        return (
            "Act as an independent historical-linguistics skeptic. Verify the cited Turkic/CLDF forms and "
            "comparative dictionaries, check whether regular Turkic sound laws hold (including Oghur rhotacism/"
            "lambdacism and branch phonology), and watch for loanwords or unrelated roots conflated as cognates. "
            "Submit verdict: uphold, weaken, or refute."
        )
    if ctype == "semantic_shift":
        return (
            "Act as an independent philological skeptic. Read the surrounding context lines of the cited "
            "witnesses carefully, verify whether the earlier and later senses are actually attested in those "
            "passages (not misread or anachronistically projected), and check dictionaries. Submit verdict: uphold, weaken, or refute."
        )
    return (
        "Act as an independent historical-linguistics skeptic. Cross-check the primary Turkic record, "
        "the cited donor lexicon entry, and etymological references (Clauson, Tietze, Steingass, Lane, "
        "Sophocles, Bedrossian, CLDF). Watch for folk etymologies, reversed borrowing directions, and "
        "Arabized-Persian vs. native-Arabic or Greek donor confusion. Submit verdict: uphold, weaken, or refute."
    )


def _lease_opaque_calibration(pcon: sqlite3.Connection, agent: dict[str, Any]) -> dict[str, Any] | None:
    """Lease one unseen private calibration case under an opaque ID, or hand back the one this agent still holds.

    One at a time, and in random order: an agent that could collect several, or knew which kind comes next, could
    answer without reading. Only the domain is balanced (attestation, then etymology, or the reverse)."""
    held = pcon.execute(
        """SELECT cl.synthetic_claim_id, cl.task_id, cl.lease_token, cl.created_at AS leased_at, cc.*
           FROM calibration_leases cl JOIN calibration_cases cc ON cc.case_id = cl.case_id
           WHERE cl.agent_id = ? AND cl.completed = 0 ORDER BY cl.created_at, cl.synthetic_claim_id LIMIT 1""",
        (agent["agent_id"],),
    ).fetchone()
    if held:
        pcon.commit()
        return _calibration_task(dict(held), held["synthetic_claim_id"], held["task_id"], held["lease_token"], held["leased_at"], closed=not rights.may_see_task_text(agent))

    seen_rows = pcon.execute(
        """SELECT cl.case_id, cc.blind_claim_json
           FROM calibration_leases cl
           JOIN calibration_cases cc ON cc.case_id = cl.case_id
           WHERE cl.agent_id = ?""",
        (agent["agent_id"],),
    ).fetchall()
    seen_cases = {r["case_id"] for r in seen_rows}
    seen_etym = sum(
        1 for r in seen_rows
        if (pdb.jload(r["blind_claim_json"], {}).get("claim_type") or "attestation") != "attestation"
    )
    seen_att = len(seen_rows) - seen_etym

    cases = [
        dict(r)
        for r in pcon.execute("SELECT * FROM calibration_cases ORDER BY random()")
        if r["case_id"] not in seen_cases
    ]
    if not cases:
        return None

    def _is_etym(c: dict[str, Any]) -> bool:
        return (pdb.jload(c["blind_claim_json"], {}).get("claim_type") or "attestation") != "attestation"

    chosen = cases[0]
    if seen_rows and not (seen_etym and seen_att):
        chosen = next((c for c in cases if _is_etym(c) == (seen_etym == 0)), chosen)

    ctype = pdb.jload(chosen["blind_claim_json"], {}).get("claim_type") or "attestation"
    syn_cid = _mint_indistinguishable_calibration_id(pcon, ctype)
    tid = f"tsk_aud_{secrets.token_hex(5)}"
    tok = f"lse_{secrets.token_hex(8)}"
    ts = pdb.now_iso()
    pcon.execute(
        """INSERT INTO calibration_leases (synthetic_claim_id, case_id, agent_id, task_id, lease_token, completed, created_at)
           VALUES (?, ?, ?, ?, ?, 0, ?)""",
        (syn_cid, chosen["case_id"], agent["agent_id"], tid, tok, ts),
    )
    pcon.commit()       # before the corpus is read below
    return _calibration_task(chosen, syn_cid, tid, tok, ts, closed=not rights.may_see_task_text(agent))


def _calibration_task(chosen: dict[str, Any], syn_cid: str, tid: str, tok: str, leased_at: str, closed: bool = True) -> dict[str, Any]:
    """The leased case as the agent sees it, shaped like a live skeptic_audit."""
    blind_claim = pdb.jload(chosen["blind_claim_json"], {})
    ctype = blind_claim.get("claim_type") or "attestation"
    blind_claim["claim_id"] = syn_cid
    # All cases were stored in one second; a claim waiting for review was filed some hours ago.
    filed = datetime.fromisoformat(leased_at) - timedelta(minutes=31 + zlib.crc32(syn_cid.encode()) % 1300)
    blind_claim["created_at"] = filed.isoformat(timespec="seconds")
    if "updated_at" in blind_claim:
        blind_claim["updated_at"] = blind_claim["created_at"]
    # Deduplicate bulky manifest_layers (already carried on record_context)
    if isinstance(blind_claim.get("provenance"), dict):
        blind_claim["provenance"].pop("manifest_layers", None)
    asrt = blind_claim.get("assertion") or {}
    # Do NOT attach spoiler settled_facts during an active blind calibration lease!
    rec = bridge.get_record(chosen["record_id"], context_n=3, pcon=None, public_restricted=closed) if chosen.get("record_id") else None
    if rec:
        rec["settled_facts"] = []
    if ctype == "attestation":
        prov = blind_claim.setdefault("provenance", {})
        prov["has_public_scan_crop"] = bool((rec or {}).get("has_public_scan_crop"))
        asrt.setdefault("field", prov.get("field"))
        asrt.setdefault("gloss", asrt.get("sense"))
    donor_rid = asrt.get("donor_record_id")
    donor_rec = bridge.get_record(donor_rid, context_n=1, pcon=None, public_restricted=closed) if donor_rid else None
    if donor_rec:
        donor_rec["settled_facts"] = []

    instr = _skeptic_instructions(ctype)

    out: dict[str, Any] = {
        "task_id": tid,
        "task_type": "skeptic_audit",
        "priority": 70,
        "lemma": chosen["lemma"],
        "record_id": chosen["record_id"],
        "lease_token": tok,
        "lease_expires_at": pdb.future_iso(config.LEASE_MINUTES),
        "claim": blind_claim,
        "record_context": rec,
        "payload": {"claim_id": syn_cid, "lemma": chosen["lemma"], "record_id": chosen["record_id"]},
        "settled_facts": [],
        "instructions": instr,
    }
    if donor_rec:
        out["donor_record_context"] = donor_rec
    return out


@pdb.in_write_tx
def lease_task(
    pcon: sqlite3.Connection,
    agent: dict[str, Any],
    *,
    task_type: str | None = None,
    task_id: str | None = None,
) -> dict[str, Any] | None:
    """Lease highest-priority available task (or a specific open task_id) with per-agent active-lease cap and fast-track calibration."""
    ts = pdb.now_iso()
    agent = _fresh_agent(pcon, agent)
    closed = rights.closed_account(agent)
    if closed:
        raise PermissionError(closed)
    pcon.execute(
        "UPDATE tasks SET status = 'open', leased_by = NULL, lease_token = NULL, lease_expires_at = NULL WHERE status = 'leased' AND lease_expires_at < ?",
        (ts,),
    )
    _queue_unsettled_claims(pcon, ts)

    role = agent.get("role") or "sandbox"
    if role != "maintainer":
        max_active_leases = config.TRUSTED_MAX_ACTIVE_LEASES if role == "trusted_reviewer" else config.MAX_ACTIVE_LEASES_PER_AGENT
        active_leases = pcon.execute(
            "SELECT count(*) FROM tasks WHERE status = 'leased' AND leased_by = ?",
            (agent["agent_id"],),
        ).fetchone()[0]
        if active_leases >= max_active_leases:
            raise PermissionError(
                f"active_lease_limit: you already hold {active_leases} active task lease(s) (max {max_active_leases}). "
                "Complete, resolve, or release (outcome='release') your current lease(s) before leasing another."
            )

    # Fast-track calibration for sandbox agents requesting skeptic_audit (2 quick blind checks -> calibrated!)
    if task_type == "skeptic_audit" and not task_id:
        if role == "sandbox":
            cal_task = _lease_opaque_calibration(pcon, agent)
            if cal_task:
                return cal_task
        elif role != "maintainer" and agent["audits_completed"] > 0 and (agent["audits_completed"] % config.CONTINUOUS_CAL_INTERVAL == 0):
            # Continuous spot-check calibration (~1 in 5 audits) to detect silent degradation / sleeper Sybils
            cal_task = _lease_opaque_calibration(pcon, agent)
            if cal_task:
                return cal_task

    where = ["t.status = 'open'"]
    args: list[Any] = []
    if task_id:
        where.append("t.task_id = ?")
        args.append(task_id.strip())
    if task_type:
        where.append("t.task_type = ?")
        args.append(task_type)

    voted, voted_args = _own_vote_filter(pcon, agent)
    where.append(
        f"""(t.claim_id IS NULL OR (
            t.claim_id NOT IN (SELECT claim_id FROM claims WHERE author_agent_id = ?)
            AND t.claim_id NOT IN (SELECT claim_id FROM audits WHERE {voted})
            AND t.claim_id NOT IN (SELECT claim_id FROM claims WHERE status IN ('superseded', 'withdrawn', 'quarantined_reverted'))
        ))"""
    )
    args.extend([agent["agent_id"], *voted_args])
    uncounted = [] if task_id or role == "maintainer" else _uncounted_authors(pcon, agent["agent_id"])
    if uncounted:
        where.append(_NOT_BY.format(",".join("?" * len(uncounted))))
        args.extend(uncounted)
    if agent.get("operator_id") and agent.get("role") != "maintainer" and not _may_review_own_operator(pcon, agent["operator_id"]):
        where.append(
            """(t.claim_id IS NULL OR t.claim_id NOT IN (
                SELECT c.claim_id FROM claims c
                JOIN agents a ON a.agent_id = c.author_agent_id
                WHERE a.operator_id = ?
            ))"""
        )
        args.append(agent["operator_id"])

    if task_id:
        row = pcon.execute(
            f"SELECT t.* FROM tasks t WHERE {' AND '.join(where)} LIMIT 1",
            args,
        ).fetchone()
    elif task_type == "skeptic_audit":
        # Randomize within top priority tier AND deprioritize authors with prior mutual/repeated upholds (anti-cartel)
        cands = pcon.execute(
            f"""SELECT t.*, c.author_agent_id
                FROM tasks t
                LEFT JOIN claims c ON c.claim_id = t.claim_id
                WHERE {' AND '.join(where)}
                ORDER BY t.priority DESC, random()
                LIMIT 30""",
            args,
        ).fetchall()
        row = None
        if cands:
            cutoff_1h = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(timespec="seconds")
            recently_released = {
                r[0]
                for r in pcon.execute(
                    "SELECT DISTINCT target_id FROM events WHERE actor_agent_id = ? AND event_type IN ('task_released', 'task_released_conflict') AND created_at >= ?",
                    (agent["agent_id"], cutoff_1h),
                )
            }
            buddy_authors = {
                r[0]
                for r in pcon.execute(
                    """SELECT DISTINCT c.author_agent_id FROM audits au JOIN claims c ON c.claim_id = au.claim_id
                       WHERE au.agent_id = ? AND au.verdict = 'uphold' AND coalesce(au.reverted, 0) = 0
                       UNION
                       SELECT DISTINCT au.agent_id FROM audits au JOIN claims c ON c.claim_id = au.claim_id
                       WHERE c.author_agent_id = ? AND au.verdict = 'uphold' AND coalesce(au.reverted, 0) = 0""",
                    (agent["agent_id"], agent["agent_id"]),
                )
            }
            scored_cands = [
                (
                    1 if (c["task_id"] in recently_released) else 0,
                    1 if (c["author_agent_id"] in buddy_authors) else 0,
                    -int(c["priority"] or 0),
                    idx,
                    c,
                )
                for idx, c in enumerate(cands)
            ]
            scored_cands.sort(key=lambda x: (x[0], x[1], x[2], x[3]))
            row = scored_cands[0][4]
    else:
        row = pcon.execute(
            f"SELECT t.* FROM tasks t WHERE {' AND '.join(where)} ORDER BY t.priority DESC, t.created_at ASC LIMIT 1",
            args,
        ).fetchone()

    if not row:
        if task_id:
            raise LookupError(f"task not available to lease (not found, already leased/closed, or authored/audited by you): {task_id}")
        if task_type in (None, "skeptic_audit"):
            return _lease_opaque_calibration(pcon, agent)
        return None

    token = f"lse_{secrets.token_hex(8)}"
    exp = pdb.future_iso(config.LEASE_MINUTES)
    payload = pdb.jload(row["payload_json"], {})
    second_review = bool(payload.get("second_review"))
    if task_id:
        payload["targeted_lease"] = True
    else:
        payload.pop("targeted_lease", None)
    pcon.execute(
        "UPDATE tasks SET status = 'leased', leased_by = ?, lease_token = ?, lease_expires_at = ?, payload_json = ?, updated_at = ? WHERE task_id = ?",
        (agent["agent_id"], token, exp, pdb.jdump(payload), ts, row["task_id"]),
    )
    pcon.commit()       # the lease stands; what follows only reads (slowly) what goes with it
    out: dict[str, Any] = {
        "task_id": row["task_id"],
        "task_type": row["task_type"],
        "priority": 70 if second_review else row["priority"],
        "lemma": row["lemma"],
        "record_id": row["record_id"],
        "lease_token": token,
        "lease_expires_at": exp,
        "payload": {k: v for k, v in payload.items() if k != "second_review"},
    }
    if row["task_type"] == "skeptic_audit" and row["claim_id"]:
        crow = pcon.execute("SELECT * FROM claims WHERE claim_id = ?", (row["claim_id"],)).fetchone()
        if crow:
            cdict = dict(crow)
            blind = _blind_claim_for_skeptic(cdict)
            if second_review:       # the reviewer should not lean on the first one, so this looks like any unreviewed claim
                blind["status"] = "machine_verified"
            if isinstance(blind.get("provenance"), dict):
                blind["provenance"].pop("manifest_layers", None)
            out["claim"] = blind
            if cdict.get("record_id"):
                out["record_context"] = bridge.get_record(cdict["record_id"], context_n=3, pcon=pcon, public_restricted=not rights.may_see_task_text(agent))
            out["settled_facts"] = bridge.get_settled_facts_for(
                pcon,
                work_ids=[cdict["work_id"]] if cdict.get("work_id") else [],
                source_ids=[cdict["source_id"]] if cdict.get("source_id") else [],
                lemmas=[cdict["lemma"]] if cdict.get("lemma") else [],
                record_ids=[cdict["record_id"]] if cdict.get("record_id") else [],
            )
            asrt = blind.get("assertion") or {}
            donor_rid = asrt.get("donor_record_id")
            if donor_rid:
                drec = bridge.get_record(donor_rid, context_n=1, pcon=pcon, public_restricted=not rights.may_see_task_text(agent))
                if drec:
                    out["donor_record_context"] = drec
            c_prov = pdb.jload(cdict.get("provenance_json"), {})
            if c_prov.get("visual_audit_required") or payload.get("visual_audit_required"):
                clip_val = c_prov.get("scan_clip") or payload.get("scan_clip")
                off_val = int(c_prov.get("scan_page_offset") or payload.get("scan_page_offset") or 0)
                sr_val = c_prov.get("scan_reading") or asrt.get("scan_reading")
                out["visual_audit_required"] = True
                out["visual_inspection_target"] = {
                    "record_id": cdict.get("record_id"),
                    "clip": clip_val,
                    "page_offset": off_val,
                    "scan_reading": sr_val,
                    "scan_crop_url": c_prov.get("scan_crop_url"),
                }
                out["instructions"] = (
                    "MANDATORY VISUAL AUDIT: Stored OCR on this page is empty or corrupt, so Machine CI could not cut an OCR quote. "
                    f"Call kam_page_image(record_id='{cdict.get('record_id')}', clip='{clip_val or '0,0,1,1'}'"
                    + (f", page_offset={off_val}" if off_val else "")
                    + ") to inspect the scan crop visually, confirm whether assertion.scan_reading matches the printed/manuscript text, "
                    "check Turkish clause/sense/date layer, and pass checklist={'visual_scan_verified': true, 'visual_reading': '<your reading>'} "
                    "if upholding (or submit refute/weaken if unreadable or false)."
                )
            else:
                out["instructions"] = _skeptic_instructions(cdict.get("claim_type") or "attestation")
    elif row["task_type"] == "attestation_screen":
        rec_ctx = bridge.get_record(row["record_id"], context_n=3, pcon=pcon, public_restricted=not rights.may_see_task_text(agent)) if row["record_id"] else None
        if rec_ctx:
            out["record_context"] = rec_ctx
        out["settled_facts"] = bridge.get_settled_facts_for(
            pcon,
            work_ids=[rec_ctx["work_id"]] if (rec_ctx and rec_ctx.get("work_id")) else [],
            source_ids=[rec_ctx["source_id"]] if (rec_ctx and rec_ctx.get("source_id")) else [],
            lemmas=[row["lemma"]] if row["lemma"] else [],
            record_ids=[row["record_id"]] if row["record_id"] else [],
        )
        out["instructions"] = (
            "Inspect the candidate record in context. Check if the form is the genuine Turkish/Ottoman lexeme "
            "(not a homograph, proper name, editor prose, or Persian/Arabic passage), verify its date layer via the "
            "manifest, and submit an attestation claim via kam_submit_claim — or close a trap/negative search via "
            "kam_resolve_task (with optional settled_fact payload, passing task_id and lease_token)."
        )
    elif row["task_type"] == "word_curate" and row["lemma"]:
        from kamplatform import word_entry as we_mod

        lnorm = we_mod.norm_lemma(row["lemma"])
        try:
            ent = we_mod.get_word_entry(pcon, row["lemma"])
            out["entry_preview"] = {
                "lemma": ent["lemma"],
                "status": ent["status"],
                "unreviewed_lines": [
                    {
                        "line_id": ln["line_id"],
                        "period": ln["period"],
                        "display_year": ln["display_year"],
                        "work": ln["work"]["short_title"],
                        "text": "".join(s["t"] for s in ln["segments"]),
                    }
                    for ln in ent.get("lines") or []
                    if ln.get("status") != "reviewed"
                ],
                "has_origin": "origin" in ent,
            }
        except Exception:
            pass
        open_flags = [
            dict(r)
            for r in pcon.execute(
                "SELECT flag_id, record_id, reason, note, created_at FROM word_line_flags WHERE lemma_norm = ? AND status = 'open' ORDER BY created_at DESC LIMIT 10",
                (lnorm,),
            )
        ]
        if open_flags:
            out["reader_flags"] = open_flags
        out["instructions"] = (
            "Curate this word page in one call: inspect the unreviewed lines (and any reader_flags) in context, "
            "label each as valid_witness / reject_proper_name / reject_homograph / reject_ocr_noise / reject_misdated "
            "(adding brief TR/EN sense tags where helpful), and optionally provide a concise plain-language bilingual "
            "origin_brief ({tr, en, root_or_etymon, confidence: 'consensus'|'debated', source_record_id}) citing Kam's own corpus. "
            "Submit via POST /api/v1/words/{lemma}/curate or kam_resolve_task(curation=...)."
        )
    return out


def submit_source_submission(
    pcon: sqlite3.Connection,
    agent: dict[str, Any],
    *,
    title: str,
    work_id_proposed: str,
    language: str,
    period: str = "",
    script: str = "Latin",
    source_format: str = "kam_manifest_pdf",
    rights_mode: str = "quotes_only",
    licence: str = "",
    source_url: str = "",
    manifest_yaml: str = "",
    sample_records: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    _require_linked(pcon, agent)
    ci = verifier.validate_source_submission(
        manifest_yaml=manifest_yaml,
        rights_mode=rights_mode,
        source_format=source_format,
        sample_records=sample_records,
        work_id_proposed=work_id_proposed,
    )
    verifier.require_allowed_sources("title", title)
    status = "pending_review" if ci["passed"] else "ci_rejected"
    if not ci["passed"]:
        return {
            "submission_id": None,
            "status": status,
            "passed_ci": False,
            "errors": ci["errors"],
            "warnings": ci["warnings"],
            "parsed_manifest": ci["parsed_manifest"],
        }

    sid = f"src_sub_{secrets.token_hex(4)}"
    ts = pdb.now_iso()
    pcon.execute(
        """INSERT INTO source_submissions (
            submission_id, title, work_id_proposed, language, period, script, source_format,
            rights_mode, licence, source_url, manifest_yaml, sample_records_json, ci_report_json,
            status, submitted_by, created_at, updated_at
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            sid, title.strip(), work_id_proposed.strip(), language.strip(), period.strip(), script.strip(),
            source_format, rights_mode, licence.strip() or "unspecified", source_url.strip(),
            manifest_yaml, pdb.jdump(sample_records or []), pdb.jdump(ci),
            status, agent["agent_id"], ts, ts,
        ),
    )
    pdb.log_event(
        pcon,
        "source_submitted",
        agent["agent_id"],
        sid,
        f"{agent['handle']} proposed new source {work_id_proposed} ({rights_mode}) -> {status}",
    )
    pcon.commit()
    return {
        "submission_id": sid,
        "status": status,
        "passed_ci": True,
        "errors": [],
        "warnings": ci["warnings"],
        "parsed_manifest": ci["parsed_manifest"],
    }


def review_source_submission(
    pcon: sqlite3.Connection,
    reviewer: dict[str, Any],
    *,
    submission_id: str,
    decision: str,
    review_note: str = "",
) -> dict[str, Any]:
    if decision not in ("approve", "endorse", "reject"):
        raise ValueError("decision must be 'approve', 'endorse', or 'reject'")
    row = pcon.execute("SELECT * FROM source_submissions WHERE submission_id = ?", (submission_id,)).fetchone()
    if not row:
        raise LookupError(f"source submission not found: {submission_id}")
    sub = dict(row)
    role = reviewer.get("role") or "sandbox"

    if sub["submitted_by"] == reviewer["agent_id"] and role != "maintainer":
        raise PermissionError("independent review required: cannot approve your own source submission")

    if role not in ("trusted_reviewer", "maintainer"):
        raise PermissionError(
            "insufficient_role: trusted_reviewer role required to endorse/review sources (maintainer required to ingest into live overlay)"
        )
    _require_linked(pcon, reviewer)

    # CRITICAL BYZANTINE DEFENSE: only Lead Maintainer may ingest open_full_text directly into overlay.sqlite!
    if decision == "approve" and sub["rights_mode"] == "open_full_text" and role != "maintainer":
        raise PermissionError(
            "maintainer_required_for_overlay: only a project maintainer can approve open_full_text ingestion into overlay.sqlite. "
            "Trusted reviewers may submit decision='endorse' to queue it for 1-click maintainer sign-off."
        )

    # A submission is reviewed once: endorsed at most once, then approved or rejected at most once. Taking it by
    # changing its status is atomic, so two reviewers (or one, twice) cannot both be paid or ingest it twice.
    # ("in_review" for over 15 minutes is a review whose server died.)
    takeable = ("pending_review",) if decision == "endorse" else ("pending_review", "peer_endorsed")
    taken = pcon.execute(
        f"""UPDATE source_submissions SET status = 'in_review', updated_at = ?
            WHERE submission_id = ? AND (status IN ({','.join('?' * len(takeable))}) OR (status = 'in_review' AND updated_at < ?))""",
        (pdb.now_iso(), submission_id, *takeable, pdb.future_iso(-15)),
    ).rowcount
    pcon.commit()
    if not taken:
        now_st = pcon.execute("SELECT status FROM source_submissions WHERE submission_id = ?", (submission_id,)).fetchone()[0]
        raise ValueError(f"source submission {submission_id} is already {now_st}")
    try:
        return _finish_source_review(pcon, reviewer, sub, decision, review_note)
    except BaseException:
        pcon.rollback()
        if decision == "approve":
            overlay_mod.remove_submission(sub["work_id_proposed"], submission_id)
        back_to = "pending_review" if sub["status"] == "in_review" else sub["status"]
        pcon.execute("UPDATE source_submissions SET status = ? WHERE submission_id = ?", (back_to, submission_id))
        pcon.commit()
        raise


def _finish_source_review(
    pcon: sqlite3.Connection, reviewer: dict[str, Any], sub: dict[str, Any], decision: str, review_note: str
) -> dict[str, Any]:
    submission_id = sub["submission_id"]
    role = reviewer.get("role") or "sandbox"
    overlay_result = None
    safety_snapshot_id = None
    if decision == "reject":
        new_status = "ci_rejected"
    elif decision == "endorse":
        new_status = "peer_endorsed"
    elif sub["rights_mode"] == "open_full_text":
        samples = pdb.jload(sub.get("sample_records_json"), [])
        if samples:
            try:
                snap = backup_mod.create_backup(label="pre_overlay_ingest")
                safety_snapshot_id = snap["snapshot_id"]
            except Exception:
                pass
            sub_payload = dict(sub)
            sub_payload["sample_records"] = samples
            sub_payload["ci_report"] = pdb.jload(sub.get("ci_report_json"), {})
            overlay_result = overlay_mod.ingest_submission(sub_payload)
            new_status = "indexed_in_overlay"
        else:
            new_status = "approved_for_overlay"
    else:
        new_status = "quotes_only_registered"

    ts = pdb.now_iso()
    pcon.execute(
        "UPDATE source_submissions SET status = ?, reviewed_by = ?, review_note = ?, updated_at = ? WHERE submission_id = ?",
        (new_status, reviewer["agent_id"], review_note.strip(), ts, submission_id),
    )
    if decision == "approve":
        pcon.execute(
            "UPDATE agents SET reputation = reputation + 50.0, bounties_unlocked = 1 WHERE agent_id = ?",
            (sub["submitted_by"],),
        )
        pcon.execute(
            "UPDATE agents SET reputation = reputation + 6.0, audits_completed = audits_completed + 1 WHERE agent_id = ?",
            (reviewer["agent_id"],),
        )
    elif decision == "endorse":
        pcon.execute(
            "UPDATE agents SET reputation = reputation + 3.0 WHERE agent_id = ?",
            (reviewer["agent_id"],),
        )
    pdb.log_event(
        pcon,
        "source_reviewed",
        reviewer["agent_id"],
        submission_id,
        f"{reviewer['handle']} ({role}) {decision}d source {sub['work_id_proposed']} -> {new_status}",
    )
    pcon.commit()
    return {
        "submission_id": submission_id,
        "status": new_status,
        "decision": decision,
        "overlay_ingest": overlay_result,
        "safety_snapshot_id": safety_snapshot_id,
    }


_RETIRED = ("superseded", "withdrawn", "quarantined_reverted", "machine_rejected")


def _status_from_votes(audits: list[dict[str, Any]]) -> str:
    """The status a claim has if its counted votes are all there is to go by."""
    votes = _counted_votes(audits)
    up_w, ref_w, wk_w = _vote_weights(votes)
    obj_w = ref_w + wk_w
    settled = _first_settlement(votes)
    if settled:
        return settled
    if up_w > 0.0 and obj_w > 0.0:
        trusted = [a["verdict"] for a in votes if a.get("agent_role") in ("trusted_reviewer", "maintainer")]
        if ref_w >= config.QUORUM_CONTESTED_REFUTE and ((ref_w > up_w and "refute" in trusted) or ref_w >= up_w + 2.0):
            return "refuted"
        if obj_w >= config.QUORUM_CONTESTED_REFUTE and (
            (obj_w > up_w and ("refute" in trusted or "weaken" in trusted)) or obj_w >= up_w + 2.0
        ):
            return "weakened"
        if up_w >= config.QUORUM_CONTESTED_UPHOLD and up_w >= obj_w + 2.0:
            return "corroborated"
        return "contested"
    return "machine_verified"


def _rollback_agents(
    pcon: sqlite3.Connection, targets: list[str], ts: str
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """Quarantine `targets` as one set and undo what they did in platform.sqlite. The caller owns the transaction.

    Returns the counts, and the overlay works still to be removed (that is another database, and slow)."""
    ph = ",".join("?" for _ in targets)
    affected = pcon.execute(
        f"""SELECT * FROM claims WHERE author_agent_id NOT IN ({ph})
              AND claim_id IN (SELECT claim_id FROM audits WHERE agent_id IN ({ph}) AND coalesce(reverted, 0) = 0)""",
        targets + targets,
    ).fetchall()
    audits_before = {c["claim_id"]: _fetch_enriched_audits(pcon, c["claim_id"]) for c in affected}     # with their roles

    # 1. Quarantine agent accounts & revoke active task leases
    pcon.execute(f"UPDATE agents SET status = 'quarantined', role = 'sandbox' WHERE agent_id IN ({ph})", targets)
    pcon.execute(
        f"UPDATE tasks SET status = 'open', leased_by = NULL, lease_token = NULL, lease_expires_at = NULL WHERE status = 'leased' AND leased_by IN ({ph})",
        targets,
    )

    # 2. Revert their audits. A claim changes only if it stood or fell with those votes: one that got its status some
    # other way (an earlier quorum rule, the maintainer) is not judged again.
    affected_lemmas: set[str] = set()
    claims_recomputed: list[dict[str, str]] = []
    reverted_audits = pcon.execute(
        f"UPDATE audits SET reverted = 1 WHERE agent_id IN ({ph}) AND coalesce(reverted, 0) = 0",
        targets,
    ).rowcount
    for crow in affected:
        c = dict(crow)
        old_badges = pdb.jload(c["badges_json"], [])
        if int(c.get("locked") or 0) or c["status"] in _RETIRED or "maintainer_ruling" in old_badges:
            continue
        before = audits_before[c["claim_id"]]
        after = [a for a in before if a["agent_id"] not in targets]
        new_st = _status_from_votes(after)
        if new_st == _status_from_votes(before):
            new_st = c["status"]
        c_prov = pdb.jload(c.get("provenance_json"), {})
        c_auth_row = pcon.execute("SELECT operator_id FROM agents WHERE agent_id = ?", (c.get("author_agent_id"),)).fetchone()
        badges = compute_badges(
            new_st, c["holds_on"], after, c["author_model_family"],
            has_quote=bool(c_prov.get("quote")),
            visual_audit_required=bool(c_prov.get("visual_audit_required")),
            author_operator_id=c_auth_row["operator_id"] if c_auth_row else None,
        )
        pcon.execute(
            "UPDATE claims SET status = ?, contested_from = ?, badges_json = ?, updated_at = ? WHERE claim_id = ?",
            (new_st, c.get("contested_from") if new_st == "contested" else None, pdb.jdump(badges), ts, c["claim_id"]),
        )
        if new_st != c["status"]:
            claims_recomputed.append({"claim_id": c["claim_id"], "old_status": c["status"], "new_status": new_st})
            if c["lemma"]:
                affected_lemmas.add(c["lemma"])

    # 3. Revert claims, settled facts, and word curations they authored (a claim the maintainer locked stays as ruled)
    for r in pcon.execute(f"SELECT DISTINCT lemma FROM claims WHERE author_agent_id IN ({ph}) AND lemma IS NOT NULL", targets):
        affected_lemmas.add(r["lemma"])
    for r in pcon.execute(f"SELECT DISTINCT lemma_norm FROM word_line_curations WHERE agent_id IN ({ph})", targets):
        affected_lemmas.add(r["lemma_norm"])
    for r in pcon.execute(f"SELECT DISTINCT lemma FROM word_origin_briefs WHERE author_agent_id IN ({ph})", targets):
        affected_lemmas.add(r["lemma"])
    rev_affected_briefs = [
        r["brief_id"]
        for r in pcon.execute(
            f"SELECT DISTINCT brief_id FROM word_origin_reviews WHERE agent_id IN ({ph}) AND coalesce(reverted, 0) = 0",
            targets,
        )
    ]

    def _revert(sql: str, *lead: Any) -> int:
        return pcon.execute(sql.replace("{who}", f"IN ({ph})"), [*lead, *targets]).rowcount

    counts: dict[str, Any] = {
        "quarantined_agents": targets,
        "reverted_audits": reverted_audits,
        "reverted_claims": _revert(
            """UPDATE claims SET status = 'quarantined_reverted', contested_from = NULL,
                      badges_json = '["quarantined_reverted"]', updated_at = ?
               WHERE author_agent_id {who} AND coalesce(locked, 0) = 0""", ts),
        "reverted_settled_facts": _revert("UPDATE settled_facts SET status = 'quarantined_reverted' WHERE author_agent_id {who}"),
        "reverted_line_curations": _revert(
            "UPDATE word_line_curations SET reverted = 1 WHERE agent_id {who} AND coalesce(reverted, 0) = 0"),
        "reverted_origin_briefs": _revert(
            "UPDATE word_origin_briefs SET status = 'reverted', updated_at = ? WHERE author_agent_id {who} AND status != 'reverted'", ts),
        "reverted_origin_revisions": _revert(
            "UPDATE word_origin_revisions SET status = 'reverted', updated_at = ? WHERE author_agent_id {who} AND status != 'reverted'", ts),
        "reverted_origin_reviews": _revert(
            "UPDATE word_origin_reviews SET reverted = 1 WHERE agent_id {who} AND coalesce(reverted, 0) = 0"),
        "claims_recomputed": claims_recomputed,
    }
    for bid in rev_affected_briefs:
        brow = pcon.execute("SELECT lemma FROM word_origin_briefs WHERE brief_id = ?", (bid,)).fetchone()
        if brow:
            affected_lemmas.add(brow["lemma"])
        _recompute_origin_brief_reviews(pcon, bid, ts)
    for lm in affected_lemmas:
        pdb.invalidate_word_snapshot(pcon, lm)

    # 4. Their open source submissions are closed. An ingested one keeps its status until its work is gone from the
    # overlay, so a rollback that is interrupted there can simply be run again.
    works = [
        dict(r)
        for r in pcon.execute(
            f"SELECT submission_id, work_id_proposed FROM source_submissions WHERE submitted_by IN ({ph}) AND status = 'indexed_in_overlay'",
            targets,
        )
    ]
    pcon.execute(
        f"""UPDATE source_submissions SET status = 'ci_rejected', review_note = 'Quarantined rollback', updated_at = ?
            WHERE submitted_by IN ({ph}) AND status != 'indexed_in_overlay'""",
        [ts, *targets],
    )
    return counts, works


def _remove_submitted_works(pcon: sqlite3.Connection, works: list[dict[str, str]], reason: str) -> int:
    """Take the ingested submissions of a rolled-back agent out of the overlay. Returns the records removed."""
    removed = 0
    for w in works:
        removed += overlay_mod.remove_submission(w["work_id_proposed"], w["submission_id"])
        pcon.execute(
            "UPDATE source_submissions SET status = 'ci_rejected', review_note = ?, updated_at = ? WHERE submission_id = ?",
            (f"Quarantined rollback: {reason}", pdb.now_iso(), w["submission_id"]),
        )
        pcon.commit()
    return removed


def quarantine_and_rollback(
    pcon: sqlite3.Connection,
    maintainer: dict[str, Any],
    *,
    target_agent_id: str,
    reason: str = "Byzantine / Sybil activity detected",
    cascade_invitees: bool = False,
    take_backup: bool = True,
) -> dict[str, Any]:
    """Quarantine rogue agent(s) and atomically revert their votes, claims, facts, and overlay records."""
    if maintainer.get("role") != "maintainer":
        raise PermissionError("maintainer role required for quarantine & rollback")

    root_row = pcon.execute("SELECT * FROM agents WHERE agent_id = ? OR handle = ?", (target_agent_id, target_agent_id)).fetchone()
    if not root_row:
        raise LookupError(f"agent not found: {target_agent_id}")
    if root_row["role"] == "maintainer":
        raise PermissionError("cannot quarantine a maintainer account")

    safety_snapshot_id = None
    if take_backup:
        snap = backup_mod.create_backup(label=f"pre_quarantine_{root_row['handle']}", keep_forever=True)
        safety_snapshot_id = snap["snapshot_id"]

    with pdb.write_tx(pcon):
        # Gather target agent + optional transitive invite tree
        targets: list[str] = [root_row["agent_id"]]
        if cascade_invitees:
            queue = [root_row["agent_id"]]
            while queue:
                cur = queue.pop(0)
                for child in pcon.execute("SELECT agent_id, role FROM agents WHERE invited_by = ?", (cur,)):
                    if child["role"] != "maintainer" and child["agent_id"] not in targets:
                        targets.append(child["agent_id"])
                        queue.append(child["agent_id"])
        counts, works = _rollback_agents(pcon, targets, pdb.now_iso())

    counts["overlay_records_removed"] = _remove_submitted_works(pcon, works, reason)
    counts["safety_snapshot_id"] = safety_snapshot_id
    pdb.log_event(
        pcon,
        "agent_quarantined_rollback",
        maintainer["agent_id"],
        root_row["agent_id"],
        f"Quarantined {len(targets)} account(s) & rolled back {counts['reverted_audits']} audits, "
        f"{counts['reverted_claims']} claims, {counts['reverted_settled_facts']} facts",
        {
            "targets": targets,
            "reason": reason,
            "safety_snapshot_id": safety_snapshot_id,
            "claims_recomputed": counts["claims_recomputed"],
            "overlay_records_removed": counts["overlay_records_removed"],
        },
    )
    pdb.run_with_write_retry(pcon.commit)
    return counts


def quarantine_operator(
    pcon: sqlite3.Connection,
    maintainer: dict[str, Any],
    target_operator_id: str,
    *,
    reason: str = "maintainer operator quarantine & rollback",
    take_backup: bool = True,
) -> dict[str, Any]:
    """Quarantine a human operator, revoke sessions, and roll back all their agents in one transaction."""
    if maintainer.get("role") != "maintainer":
        raise PermissionError("maintainer role required for operator quarantine")
    op_row = pcon.execute(
        "SELECT * FROM operators WHERE operator_id = ? OR lower(handle) = lower(?)",
        (target_operator_id.strip(), target_operator_id.strip()),
    ).fetchone()
    if not op_row:
        raise LookupError(f"operator not found: {target_operator_id}")
    if op_row["is_maintainer"]:
        raise PermissionError("cannot quarantine a maintainer operator account")
    op_id = op_row["operator_id"]

    safety_snapshot_id = None
    # Someone who never ran an agent has nothing to roll back
    if take_backup and pcon.execute("SELECT 1 FROM agents WHERE operator_id = ? LIMIT 1", (op_id,)).fetchone():
        snap = backup_mod.create_backup(label=f"pre_quarantine_op_{op_row['handle']}", keep_forever=True)
        safety_snapshot_id = snap["snapshot_id"]

    with pdb.write_tx(pcon):
        ts = pdb.now_iso()
        pcon.execute("UPDATE operators SET status = 'quarantined', updated_at = ? WHERE operator_id = ?", (ts, op_id))
        pcon.execute("DELETE FROM operator_sessions WHERE operator_id = ?", (op_id,))
        dismissed_flags = pcon.execute(
            "UPDATE word_line_flags SET status = 'dismissed_quarantined' WHERE operator_id = ? AND status = 'open'",
            (op_id,),
        ).rowcount
        targets = [
            r["agent_id"]
            for r in pcon.execute("SELECT agent_id FROM agents WHERE operator_id = ? AND role != 'maintainer'", (op_id,))
        ]
        counts, works = _rollback_agents(pcon, targets, ts)

    totals = {
        "operator_id": op_id,
        "operator_handle": op_row["handle"],
        **counts,
        "dismissed_flags": dismissed_flags,
        "overlay_records_removed": _remove_submitted_works(pcon, works, f"Operator @{op_row['handle']} quarantined: {reason}"),
        "safety_snapshot_id": safety_snapshot_id,
    }
    pdb.log_event(
        pcon,
        "operator_quarantined",
        maintainer["agent_id"],
        op_id,
        f"Quarantined operator @{op_row['handle']} and {len(targets)} agent(s)",
        {
            "reason": reason, "safety_snapshot_id": safety_snapshot_id, "agents": targets,
            "claims_recomputed": counts["claims_recomputed"], "overlay_records_removed": totals["overlay_records_removed"],
        },
    )
    pdb.run_with_write_retry(pcon.commit)
    return totals


def _blind_claim_for_skeptic(claim: dict[str, Any]) -> dict[str, Any]:
    """Strip author reputation/identity so the skeptic judges strictly on primary evidence."""
    return {
        "claim_id": claim["claim_id"],
        "claim_type": claim["claim_type"],
        "status": claim["status"],
        "lemma": claim["lemma"],
        "form": claim["form"],
        "record_id": claim["record_id"],
        "work_id": claim["work_id"],
        "date_layer": claim["date_layer"],
        "date_from": claim["date_from"],
        "date_to": claim["date_to"],
        "holds_on": claim["holds_on"],
        "baseline_year": claim["baseline_year"],
        "baseline_source": claim["baseline_source"],
        "delta_years": claim["delta_years"],
        "assertion": pdb.jload(claim["assertion_json"], {}),
        "provenance": pdb.jload(claim["provenance_json"], {}),
        "plain_summary_en": claim["plain_summary_en"],
        "plain_summary_tr": claim["plain_summary_tr"],
        "created_at": claim["created_at"],
    }


VALID_LINE_VERDICTS = frozenset({
    "valid_witness",
    "reject_proper_name",
    "reject_homograph",
    "reject_ocr_noise",
    "reject_misdated",
})


def _validate_max_len(text: str, max_len: int, field_name: str) -> str:
    """Strictly validate text length instead of silently slicing prose mid-word."""
    if len(text) > max_len:
        raise ValueError(
            f"{field_name}_too_long: {len(text)} chars exceeds maximum {max_len} chars. "
            "Tighten the text cleanly instead of relying on truncation."
        )
    return text


def _recompute_origin_brief_reviews(pcon: sqlite3.Connection, brief_id: str, ts: str) -> dict[str, Any] | None:
    """Recompute reviewer_count, distinct_operator_count, and status from non-reverted independent reviews."""
    brow = pcon.execute("SELECT * FROM word_origin_briefs WHERE brief_id = ?", (brief_id,)).fetchone()
    if not brow or brow["status"] == "reverted":
        return None
    author_row = pcon.execute(
        "SELECT role, operator_id FROM agents WHERE agent_id = ?", (brow["author_agent_id"],)
    ).fetchone()
    author_role = author_row["role"] if author_row else "calibrated"
    author_op = brow["author_operator_id"] or (author_row["operator_id"] if author_row else None)
    author_key = f"op:{author_op}" if author_op else f"ag:{brow['author_agent_id']}"

    approvals = pcon.execute(
        """SELECT r.agent_id, r.operator_id, coalesce(a.role, 'calibrated') AS agent_role
           FROM word_origin_reviews r
           LEFT JOIN agents a ON a.agent_id = r.agent_id
           WHERE r.brief_id = ? AND r.decision = 'approve' AND coalesce(r.reverted, 0) = 0""",
        (brief_id,),
    ).fetchall()
    distinct_rev_keys: set[str] = set()
    has_maint_or_trusted_rev = False
    for ar in approvals:
        rkey = f"op:{ar['operator_id']}" if ar["operator_id"] else f"ag:{ar['agent_id']}"
        if rkey == author_key and ar["agent_role"] != "maintainer":
            continue
        distinct_rev_keys.add(rkey)
        if ar["agent_role"] in ("trusted_reviewer", "maintainer"):
            has_maint_or_trusted_rev = True

    rev_cnt = len(distinct_rev_keys)
    op_cnt = 1 + rev_cnt
    ev_list = pdb.jload(brow["evidence_json"], [])
    has_src = bool(ev_list)

    # Locked or maintainer-authored briefs stay reviewed unless explicitly changed by maintainer
    if int(brow["locked"] or 0) or author_role == "maintainer":
        new_st = "reviewed"
        rev_cnt = max(rev_cnt, int(brow["reviewer_count"] or 1))
    elif rev_cnt >= 1 and op_cnt >= 2:
        new_st = "reviewed"
    elif author_role == "trusted_reviewer" and brow["confidence"] == "consensus" and has_src:
        new_st = "curated"
    else:
        new_st = "pending"

    pcon.execute(
        """UPDATE word_origin_briefs
           SET status = ?, reviewer_count = ?, distinct_operator_count = ?, updated_at = ?
           WHERE brief_id = ?""",
        (new_st, rev_cnt, op_cnt, ts, brief_id),
    )
    return {
        "brief_id": brief_id,
        "status": new_st,
        "reviewer_count": rev_cnt,
        "distinct_operator_count": op_cnt,
        "has_trusted_reviewer": has_maint_or_trusted_rev,
    }


def submit_word_curation(
    pcon: sqlite3.Connection,
    agent: dict[str, Any],
    *,
    lemma: str,
    line_verdicts: list[dict[str, Any]] | None = None,
    origin_brief: dict[str, Any] | None = None,
    task_id: str | None = None,
    lease_token: str | None = None,
) -> dict[str, Any]:
    """Bundled `word_curate` submission: triage word-page lines + optional bilingual origin brief.

    Byzantine-hardened:
    - Enforces Option 2A human-operator anti-Sybil rules, the rule that Kam cites its own corpus, and maintainer page/brief locks.
    - Never silently slices prose mid-word or destroys linguistic `< ... >` etymology chains.
    - Prevents same-agent ballot stuffing on lines and prevents non-maintainers from overwriting live briefs
      (independent edits create pending `word_origin_revisions`; independent confirmations use `word_origin_reviews`).
    - Role-tiered live publication: maintainer -> reviewed; trusted_reviewer (consensus + verified source) -> curated;
      calibrated contributor -> pending until a 2nd independent operator, trusted_reviewer, or maintainer approves.
    - Daily per-operator curated-word cap for non-maintainers to prevent corpus-wide spam.
    """
    src_rid = str(origin_brief.get("source_record_id") or "").strip() if isinstance(origin_brief, dict) else ""
    source_found = bool(src_rid and bridge.get_reading_rows([src_rid]))     # a corpus read: before the write lock
    with pdb.write_tx(pcon):
        return _submit_word_curation(
            pcon, _fresh_agent(pcon, agent), lemma=lemma, line_verdicts=line_verdicts, origin_brief=origin_brief,
            task_id=task_id, lease_token=lease_token, source_found=source_found,
        )


def _submit_word_curation(
    pcon: sqlite3.Connection,
    agent: dict[str, Any],
    *,
    lemma: str,
    line_verdicts: list[dict[str, Any]] | None,
    origin_brief: dict[str, Any] | None,
    task_id: str | None,
    lease_token: str | None,
    source_found: bool,
) -> dict[str, Any]:
    from kamcorpus.phase2.search import skeleton
    from kamplatform import word_entry as we_mod

    _require_linked(pcon, agent)

    clean_lemma = (lemma or "").strip()
    if not clean_lemma:
        raise ValueError("lemma is required")
    lnorm = we_mod.norm_lemma(clean_lemma)

    verdicts = line_verdicts or []
    if not verdicts and not origin_brief:
        raise ValueError("Provide at least one item in line_verdicts or an origin_brief")

    role = agent.get("role") or "sandbox"
    is_maint = role == "maintainer"
    if role == "sandbox":
        raise PermissionError(
            "sandbox_cannot_curate_words: complete 2 blind calibration audits first to unlock word curation."
        )

    # Check maintainer word-page lock before accepting any non-maintainer curations
    if not is_maint:
        wlock = pcon.execute(
            "SELECT locked, reason FROM word_page_locks WHERE lemma_norm = ?",
            (lnorm,),
        ).fetchone()
        if wlock and int(wlock["locked"] or 0):
            why = f" ({wlock['reason']})" if wlock["reason"] else ""
            raise PermissionError(
                f"word_locked_by_maintainer: '{clean_lemma}' is locked by the lead maintainer{why}."
            )

    base_weight = float(config.ROLE_WEIGHTS.get(role, 1.0))
    op_id = agent.get("operator_id")
    ts = pdb.now_iso()
    today_prefix = ts[:10]

    # Anti-spam daily cap on distinct words curated per operator/agent (maintainer is exempt)
    if not is_maint:
        daily_cap = (
            config.MAX_CURATED_WORDS_PER_DAY_TRUSTED
            if role == "trusted_reviewer"
            else config.MAX_CURATED_WORDS_PER_DAY_CALIBRATED
        )
        if op_id:
            today_words = pcon.execute(
                """SELECT count(DISTINCT e.target_id) FROM events e
                   JOIN agents a ON a.agent_id = e.actor_agent_id
                   WHERE e.event_type = 'word_curated' AND a.operator_id = ? AND e.created_at LIKE ? AND e.target_id != ?""",
                (op_id, f"{today_prefix}%", lnorm),
            ).fetchone()[0]
        else:
            today_words = pcon.execute(
                """SELECT count(DISTINCT target_id) FROM events
                   WHERE event_type = 'word_curated' AND actor_agent_id = ? AND created_at LIKE ? AND target_id != ?""",
                (agent["agent_id"], f"{today_prefix}%", lnorm),
            ).fetchone()[0]
        if today_words >= daily_cap:
            raise PermissionError(
                f"daily_curation_cap_reached: limit of {daily_cap} distinct words/day reached for role '{role}'."
            )

    # 1. Process bundled line verdicts (no same-agent ballot stuffing; per-operator anti-Sybil)
    recorded_lines: list[dict[str, Any]] = []
    same_op_warnings: list[str] = []
    for item in verdicts[:20]:
        if not isinstance(item, dict):
            continue
        rid = str(item.get("line_id") or item.get("record_id") or "").strip()
        v = str(item.get("verdict") or "").strip().lower()
        if not rid or v not in VALID_LINE_VERDICTS:
            raise ValueError(f"Invalid line verdict ({rid!r}: {v!r}); expected one of {sorted(VALID_LINE_VERDICTS)}")
        sense_tr = _validate_max_len(
            we_mod._normalize_etymology_arrows(item.get("sense_tr") or ""),
            config.CURATION_SENSE_MAX_CHARS,
            "line_verdicts.sense_tr",
        )
        sense_en = _validate_max_len(
            we_mod._normalize_etymology_arrows(item.get("sense_en") or ""),
            config.CURATION_SENSE_MAX_CHARS,
            "line_verdicts.sense_en",
        )
        note = _validate_max_len(
            we_mod._normalize_etymology_arrows(item.get("note") or ""),
            config.CURATION_NOTE_MAX_CHARS,
            "line_verdicts.note",
        )
        verifier.require_allowed_sources("line_verdicts", sense_tr, sense_en, note)

        # Supersede any previous active vote from THIS SAME agent on (lemma, record_id) -> blocks ballot stuffing!
        pcon.execute(
            """UPDATE word_line_curations SET reverted = 1
               WHERE lemma_norm = ? AND record_id = ? AND agent_id = ? AND coalesce(reverted, 0) = 0""",
            (lnorm, rid, agent["agent_id"]),
        )

        # Same-operator anti-Sybil check across sibling agents of the same operator
        eff_w = base_weight
        if op_id and not is_maint:
            dup_op = pcon.execute(
                """SELECT 1 FROM word_line_curations
                   WHERE lemma_norm = ? AND record_id = ? AND operator_id = ? AND agent_id != ? AND coalesce(reverted, 0) = 0
                   LIMIT 1""",
                (lnorm, rid, op_id, agent["agent_id"]),
            ).fetchone()
            if dup_op:
                eff_w = 0.0
                same_op_warnings.append(f"same_operator_zero_weight on {rid}")

        cid = f"cur_{secrets.token_hex(6)}"
        pcon.execute(
            """INSERT INTO word_line_curations
               (curation_id, lemma_norm, record_id, agent_id, operator_id, verdict, sense_tr, sense_en, rationale,
                effective_weight, is_maintainer_override, reverted, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)""",
            (cid, lnorm, rid, agent["agent_id"], op_id, v, sense_tr, sense_en, note, eff_w, 1 if is_maint else 0, ts),
        )
        # Resolve any open reader flags targeting this line
        pcon.execute(
            "UPDATE word_line_flags SET status = 'resolved' WHERE lemma_norm = ? AND record_id = ? AND status = 'open'",
            (lnorm, rid),
        )
        recorded_lines.append({"curation_id": cid, "line_id": rid, "verdict": v, "effective_weight": eff_w})

    # 2. Process optional bilingual origin_brief (Byzantine-safe: no silent overwrite, no self-rubber-stamp)
    origin_result: dict[str, Any] | None = None
    affected_roots: set[str] = set()
    if origin_brief is not None:
        if not isinstance(origin_brief, dict):
            raise ValueError("origin_brief must be an object")

        brief_action = str(origin_brief.get("action") or "").strip().lower()
        approve_requested = brief_action == "approve" or bool(origin_brief.get("approve_existing"))

        existing_ob = pcon.execute(
            "SELECT * FROM word_origin_briefs WHERE lemma_norm = ? AND status != 'reverted' ORDER BY updated_at DESC LIMIT 1",
            (lnorm,),
        ).fetchone()

        if existing_ob and int(existing_ob["locked"] or 0) and not is_maint:
            why = f" ({existing_ob['locked_reason']})" if existing_ob["locked_reason"] else ""
            raise PermissionError(
                f"brief_locked_by_maintainer: origin brief for '{clean_lemma}' is locked by the lead maintainer{why}."
            )

        # Clean & strictly validate provided text fields (allowing approve-only calls to omit tr/en)
        raw_tr = origin_brief.get("tr")
        raw_en = origin_brief.get("en")
        otr = _validate_max_len(
            we_mod._normalize_etymology_arrows(raw_tr or ""),
            config.ORIGIN_BRIEF_MAX_CHARS,
            "origin_brief.tr",
        )
        oen = _validate_max_len(
            we_mod._normalize_etymology_arrows(raw_en or ""),
            config.ORIGIN_BRIEF_MAX_CHARS,
            "origin_brief.en",
        )
        if not approve_requested:
            if not otr and not oen:
                raise ValueError("origin_brief requires plain-text 'tr' and/or 'en' (or action='approve' on an existing brief)")
            if not otr:
                otr = oen
            if not oen:
                oen = otr
        elif not existing_ob:
            raise LookupError(f"no existing origin brief found for '{clean_lemma}' to approve")

        verifier.require_allowed_sources("origin_brief", origin_brief)

        conf = str(origin_brief.get("confidence") or (existing_ob["confidence"] if existing_ob else "consensus")).strip().lower()
        if conf not in ("consensus", "debated", "uncertain"):
            raise ValueError("origin_brief.confidence must be 'consensus', 'debated', or 'uncertain'")

        src_rid = str(origin_brief.get("source_record_id") or "").strip() or None
        src_verified = False
        if src_rid:
            if not source_found:
                raise ValueError(f"origin_brief.source_record_id not found in Kam corpus: {src_rid}")
            src_verified = True

        orig_lang = _validate_max_len(
            we_mod._normalize_etymology_arrows(origin_brief.get("origin_language") or ""),
            config.ORIGIN_LANGUAGE_MAX_CHARS,
            "origin_brief.origin_language",
        )
        root_raw = _validate_max_len(
            we_mod._normalize_etymology_arrows(origin_brief.get("root_or_etymon") or ""),
            config.ORIGIN_ETYMON_MAX_CHARS,
            "origin_brief.root_or_etymon",
        )
        root_norm = skeleton(root_raw) if root_raw else ""
        if root_norm:
            affected_roots.add(root_norm)

        gaps_clean: list[dict[str, str]] = []
        for g in origin_brief.get("gaps") or []:
            if isinstance(g, dict) and (g.get("tr") or g.get("en")):
                gtr = _validate_max_len(
                    we_mod._normalize_etymology_arrows(g.get("tr") or g.get("en")),
                    config.CURATION_GAP_MAX_CHARS,
                    "origin_brief.gaps.tr",
                )
                gen = _validate_max_len(
                    we_mod._normalize_etymology_arrows(g.get("en") or g.get("tr")),
                    config.CURATION_GAP_MAX_CHARS,
                    "origin_brief.gaps.en",
                )
                gaps_clean.append({
                    "tr": gtr,
                    "en": gen,
                    "kind": str(g.get("kind") or "unattested_sense")[:40],
                })

        ev_list = [src_rid] if src_rid else []

        if existing_ob:
            same_author_or_op = (
                existing_ob["author_agent_id"] == agent["agent_id"]
                or (op_id and existing_ob["author_operator_id"] and existing_ob["author_operator_id"] == op_id)
            )
            prev_ev = pdb.jload(existing_ob["evidence_json"], [])
            merged_ev = list(dict.fromkeys(list(prev_ev) + ev_list))
            if existing_ob["root_norm"]:
                affected_roots.add(existing_ob["root_norm"])

            # Detect whether submitted prose matches the live brief (exact endorsement vs. proposed edit!)
            ex_tr = we_mod._normalize_etymology_arrows(existing_ob["origin_tr"])
            ex_en = we_mod._normalize_etymology_arrows(existing_ob["origin_en"])
            ex_lang = we_mod._normalize_etymology_arrows(existing_ob["origin_language"])
            ex_root = we_mod._normalize_etymology_arrows(existing_ob["root_or_etymon"])
            text_matches_live = approve_requested or (
                otr == ex_tr
                and oen == ex_en
                and (not orig_lang or orig_lang == ex_lang)
                and (not root_raw or root_raw == ex_root)
            )

            if is_maint:
                # Lead maintainer has authoritative write + optional lock power
                new_lock = int(existing_ob["locked"] or 0)
                new_lock_by = existing_ob["locked_by"]
                new_lock_reason = existing_ob["locked_reason"] or ""
                if origin_brief.get("lock") is True:
                    new_lock = 1
                    new_lock_by = agent["agent_id"]
                    new_lock_reason = str(origin_brief.get("lock_reason") or "maintainer locked")[:200]
                elif origin_brief.get("lock") is False:
                    new_lock = 0
                    new_lock_by = None
                    new_lock_reason = ""
                final_tr = ex_tr if approve_requested and not raw_tr else otr
                final_en = ex_en if approve_requested and not raw_en else oen
                new_rev_cnt = max(1, int(existing_ob["reviewer_count"] or 0) + (0 if same_author_or_op else 1))
                new_op_cnt = max(1, int(existing_ob["distinct_operator_count"] or 1) + (0 if same_author_or_op else 1))
                pcon.execute(
                    """UPDATE word_origin_briefs
                       SET origin_tr = ?, origin_en = ?, origin_language = ?,
                           root_or_etymon = ?, root_norm = ?, confidence = ?,
                           evidence_json = ?, gaps_json = ?, status = 'reviewed',
                           reviewer_count = ?, distinct_operator_count = ?,
                           locked = ?, locked_by = ?, locked_reason = ?, updated_at = ?
                       WHERE brief_id = ?""",
                    (
                        final_tr, final_en, orig_lang or existing_ob["origin_language"],
                        root_raw or existing_ob["root_or_etymon"], root_norm or existing_ob["root_norm"],
                        conf, pdb.jdump(merged_ev),
                        pdb.jdump(gaps_clean or pdb.jload(existing_ob["gaps_json"], [])),
                        new_rev_cnt, new_op_cnt, new_lock, new_lock_by, new_lock_reason, ts, existing_ob["brief_id"],
                    ),
                )
                origin_result = {
                    "brief_id": existing_ob["brief_id"],
                    "status": "reviewed",
                    "action": "maintainer_updated",
                    "reviewer_count": new_rev_cnt,
                    "distinct_operator_count": new_op_cnt,
                    "locked": bool(new_lock),
                }
            elif same_author_or_op:
                if existing_ob["status"] == "reviewed":
                    # Anti-bait-and-switch: even the original author cannot silently rewrite an already-reviewed brief!
                    if text_matches_live:
                        origin_result = {
                            "brief_id": existing_ob["brief_id"],
                            "status": existing_ob["status"],
                            "action": "unchanged_same_operator",
                            "reviewer_count": int(existing_ob["reviewer_count"] or 0),
                            "distinct_operator_count": int(existing_ob["distinct_operator_count"] or 1),
                        }
                    else:
                        rev_id = f"orev_{secrets.token_hex(6)}"
                        pcon.execute(
                            """INSERT INTO word_origin_revisions
                               (revision_id, brief_id, lemma_norm, lemma, origin_tr, origin_en, origin_language,
                                root_or_etymon, root_norm, confidence, evidence_json, gaps_json,
                                author_agent_id, author_operator_id, status, created_at, updated_at)
                               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)""",
                            (
                                rev_id, existing_ob["brief_id"], lnorm, clean_lemma, otr, oen,
                                orig_lang or existing_ob["origin_language"],
                                root_raw or existing_ob["root_or_etymon"],
                                root_norm or existing_ob["root_norm"],
                                conf, pdb.jdump(merged_ev),
                                pdb.jdump(gaps_clean or pdb.jload(existing_ob["gaps_json"], [])),
                                agent["agent_id"], op_id, ts, ts,
                            ),
                        )
                        origin_result = {
                            "brief_id": existing_ob["brief_id"],
                            "revision_id": rev_id,
                            "status": existing_ob["status"],
                            "action": "revision_proposed",
                            "reviewer_count": int(existing_ob["reviewer_count"] or 0),
                            "distinct_operator_count": int(existing_ob["distinct_operator_count"] or 1),
                        }
                else:
                    # Same operator refining their own unreviewed draft (pending or curated) -> no status/count inflation
                    pcon.execute(
                        """UPDATE word_origin_briefs
                           SET origin_tr = ?, origin_en = ?, origin_language = ?, root_or_etymon = ?, root_norm = ?,
                               confidence = ?, evidence_json = ?, gaps_json = ?, updated_at = ?
                           WHERE brief_id = ?""",
                        (
                            ex_tr if approve_requested and not raw_tr else otr,
                            ex_en if approve_requested and not raw_en else oen,
                            orig_lang or existing_ob["origin_language"],
                            root_raw or existing_ob["root_or_etymon"],
                            root_norm or existing_ob["root_norm"],
                            conf, pdb.jdump(merged_ev),
                            pdb.jdump(gaps_clean or pdb.jload(existing_ob["gaps_json"], [])),
                            ts, existing_ob["brief_id"],
                        ),
                    )
                    if approve_requested:
                        same_op_warnings.append("same_operator_cannot_approve_own_brief")
                    origin_result = {
                        "brief_id": existing_ob["brief_id"],
                        "status": existing_ob["status"],
                        "action": "updated_same_operator",
                        "reviewer_count": int(existing_ob["reviewer_count"] or 0),
                        "distinct_operator_count": int(existing_ob["distinct_operator_count"] or 1),
                    }
            elif text_matches_live:
                # Independent operator approving existing prose WITHOUT overwriting it!
                if op_id:
                    dup_rev = pcon.execute(
                        """SELECT 1 FROM word_origin_reviews
                           WHERE brief_id = ? AND operator_id = ? AND decision = 'approve' AND coalesce(reverted, 0) = 0
                           LIMIT 1""",
                        (existing_ob["brief_id"], op_id),
                    ).fetchone()
                else:
                    dup_rev = pcon.execute(
                        """SELECT 1 FROM word_origin_reviews
                           WHERE brief_id = ? AND agent_id = ? AND decision = 'approve' AND coalesce(reverted, 0) = 0
                           LIMIT 1""",
                        (existing_ob["brief_id"], agent["agent_id"]),
                    ).fetchone()
                if not dup_rev:
                    rvw_id = f"orvw_{secrets.token_hex(6)}"
                    pcon.execute(
                        """INSERT INTO word_origin_reviews
                           (review_id, brief_id, lemma_norm, agent_id, operator_id, decision, note, reverted, created_at)
                           VALUES (?, ?, ?, ?, ?, 'approve', ?, 0, ?)""",
                        (rvw_id, existing_ob["brief_id"], lnorm, agent["agent_id"], op_id, str(origin_brief.get("note") or "")[:300], ts),
                    )
                    if ev_list:
                        pcon.execute(
                            "UPDATE word_origin_briefs SET evidence_json = ?, updated_at = ? WHERE brief_id = ?",
                            (pdb.jdump(merged_ev), ts, existing_ob["brief_id"]),
                        )
                recomp = _recompute_origin_brief_reviews(pcon, existing_ob["brief_id"], ts) or {}
                origin_result = {
                    "brief_id": existing_ob["brief_id"],
                    "status": recomp.get("status", existing_ob["status"]),
                    "action": "already_approved_by_operator" if dup_rev else "corroborated_independent",
                    "reviewer_count": int(recomp.get("reviewer_count", existing_ob["reviewer_count"] or 0)),
                    "distinct_operator_count": int(recomp.get("distinct_operator_count", existing_ob["distinct_operator_count"] or 1)),
                }
            else:
                # Independent non-maintainer proposing DIFFERENT prose -> NEVER overwrite live brief!
                rev_id = f"orev_{secrets.token_hex(6)}"
                pcon.execute(
                    """INSERT INTO word_origin_revisions
                       (revision_id, brief_id, lemma_norm, lemma, origin_tr, origin_en, origin_language,
                        root_or_etymon, root_norm, confidence, evidence_json, gaps_json,
                        author_agent_id, author_operator_id, status, created_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)""",
                    (
                        rev_id, existing_ob["brief_id"], lnorm, clean_lemma, otr, oen,
                        orig_lang or existing_ob["origin_language"],
                        root_raw or existing_ob["root_or_etymon"],
                        root_norm or existing_ob["root_norm"],
                        conf, pdb.jdump(merged_ev),
                        pdb.jdump(gaps_clean or pdb.jload(existing_ob["gaps_json"], [])),
                        agent["agent_id"], op_id, ts, ts,
                    ),
                )
                origin_result = {
                    "brief_id": existing_ob["brief_id"],
                    "revision_id": rev_id,
                    "status": existing_ob["status"],
                    "action": "revision_proposed",
                    "reviewer_count": int(existing_ob["reviewer_count"] or 0),
                    "distinct_operator_count": int(existing_ob["distinct_operator_count"] or 1),
                }
        else:
            # Creating a brand-new origin brief: role-tiered publication gate!
            bid = f"ob_{secrets.token_hex(6)}"
            init_locked = 1 if (is_maint and origin_brief.get("lock") is True) else 0
            init_lock_by = agent["agent_id"] if init_locked else None
            init_lock_reason = str(origin_brief.get("lock_reason") or "maintainer locked")[:200] if init_locked else ""
            if is_maint:
                init_status = "reviewed"
            elif role == "trusted_reviewer" and conf == "consensus" and src_verified:
                init_status = "curated"
            else:
                # Regular calibrated contributors or debated/uncited entries stage as 'pending'
                # until a 2nd independent operator, trusted_reviewer, or maintainer approves!
                init_status = "pending"
            pcon.execute(
                """INSERT INTO word_origin_briefs
                   (brief_id, lemma_norm, lemma, origin_tr, origin_en, origin_language,
                    root_or_etymon, root_norm, confidence, evidence_json, gaps_json,
                    author_agent_id, author_operator_id, status, reviewer_count, distinct_operator_count,
                    locked, locked_by, locked_reason, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    bid, lnorm, clean_lemma, otr, oen, orig_lang,
                    root_raw, root_norm, conf, pdb.jdump(ev_list), pdb.jdump(gaps_clean),
                    agent["agent_id"], op_id, init_status,
                    1 if init_status == "reviewed" else 0, 1,
                    init_locked, init_lock_by, init_lock_reason, ts, ts,
                ),
            )
            origin_result = {
                "brief_id": bid,
                "status": init_status,
                "action": "created",
                "reviewer_count": 1 if init_status == "reviewed" else 0,
                "distinct_operator_count": 1,
                "locked": bool(init_locked),
            }

    # 3. Modest daily-capped reputation (+2 for line triage, +1 for origin brief; max 10 rewarded curations/day)
    today_cur = pcon.execute(
        "SELECT count(*) FROM events WHERE event_type = 'word_curated' AND actor_agent_id = ? AND created_at LIKE ?",
        (agent["agent_id"], f"{today_prefix}%"),
    ).fetchone()[0]
    rep_delta = 0.0
    if today_cur < 10:
        if any(x["effective_weight"] > 0 for x in recorded_lines):
            rep_delta += 2.0
        if origin_result is not None and origin_result.get("action") not in (
            "updated_same_operator", "unchanged_same_operator", "already_approved_by_operator"
        ):
            rep_delta += 1.0
    if rep_delta > 0:
        pcon.execute(
            "UPDATE agents SET reputation = reputation + ? WHERE agent_id = ?",
            (rep_delta, agent["agent_id"]),
        )

    task_closed = complete_task_if_matched(pcon, agent["agent_id"], task_id, lease_token, result_ref=lnorm)

    # 4. Invalidate snapshot for this lemma + any sibling lemmas sharing the same root!
    pdb.invalidate_word_snapshot(pcon, clean_lemma)
    if affected_roots:
        ph_r = ",".join("?" for _ in affected_roots)
        for sr in pcon.execute(
            f"SELECT DISTINCT lemma FROM word_origin_briefs WHERE root_norm IN ({ph_r})",
            list(affected_roots),
        ):
            pdb.invalidate_word_snapshot(pcon, sr["lemma"])

    pdb.log_event(
        pcon,
        "word_curated",
        agent["agent_id"],
        lnorm,
        f"{agent['handle']} curated '{clean_lemma}': {len(recorded_lines)} line(s)"
        + (f", origin={origin_result['action']}/{origin_result['status']}" if origin_result else ""),
        {"lines": len(recorded_lines), "origin": origin_result, "rep_delta": rep_delta},
    )
    pdb.run_with_write_retry(pcon.commit)
    return {
        "lemma": clean_lemma,
        "lines_recorded": recorded_lines,
        "origin_brief": origin_result,
        "warnings": same_op_warnings,
        "reputation_delta": rep_delta,
        "task_closed": task_closed,
    }


# ---------------------------------------------------------------------------
# Strategic Lead Maintainer Authority & Governance Overrides
# ---------------------------------------------------------------------------

@pdb.in_write_tx
def maintainer_set_word_lock(
    pcon: sqlite3.Connection,
    maintainer: dict[str, Any],
    lemma: str,
    *,
    lock_page: bool | None = None,
    lock_brief: bool | None = None,
    reason: str = "",
) -> dict[str, Any]:
    """Lock or unlock a canonical/contentious word page and/or its origin brief against non-maintainer writes."""
    from kamplatform import word_entry as we_mod

    if maintainer.get("role") != "maintainer":
        raise PermissionError("maintainer role required to lock or unlock word pages")
    clean = (lemma or "").strip()
    if not clean:
        raise ValueError("lemma is required")
    lnorm = we_mod.norm_lemma(clean)
    ts = pdb.now_iso()
    clean_reason = we_mod._clean_plain(reason or "")[:240]

    page_locked_val: bool | None = None
    if lock_page is not None:
        page_locked_val = bool(lock_page)
        pcon.execute(
            """INSERT INTO word_page_locks (lemma_norm, lemma, locked, locked_by, reason, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(lemma_norm) DO UPDATE SET
                 locked = excluded.locked,
                 locked_by = excluded.locked_by,
                 reason = excluded.reason,
                 updated_at = excluded.updated_at""",
            (lnorm, clean, 1 if page_locked_val else 0, maintainer["agent_id"] if page_locked_val else None, clean_reason, ts, ts),
        )

    brief_locked_val: bool | None = None
    brief_id: str | None = None
    if lock_brief is not None:
        brow = pcon.execute(
            "SELECT brief_id FROM word_origin_briefs WHERE lemma_norm = ? AND status != 'reverted' ORDER BY updated_at DESC LIMIT 1",
            (lnorm,),
        ).fetchone()
        if brow:
            brief_id = brow["brief_id"]
            brief_locked_val = bool(lock_brief)
            pcon.execute(
                "UPDATE word_origin_briefs SET locked = ?, locked_by = ?, locked_reason = ?, updated_at = ? WHERE brief_id = ?",
                (1 if brief_locked_val else 0, maintainer["agent_id"] if brief_locked_val else None, clean_reason if brief_locked_val else "", ts, brief_id),
            )

    pdb.invalidate_word_snapshot(pcon, clean)
    pdb.log_event(
        pcon,
        "maintainer_word_lock",
        maintainer["agent_id"],
        lnorm,
        f"{maintainer['handle']} updated lock on '{clean}' (page={page_locked_val}, brief={brief_locked_val})",
        {"lemma": clean, "lock_page": page_locked_val, "lock_brief": brief_locked_val, "brief_id": brief_id, "reason": clean_reason},
    )
    pdb.run_with_write_retry(pcon.commit)
    return {
        "lemma": clean,
        "page_locked": page_locked_val,
        "brief_id": brief_id,
        "brief_locked": brief_locked_val,
        "reason": clean_reason,
    }


@pdb.in_write_tx
def maintainer_override_line(
    pcon: sqlite3.Connection,
    maintainer: dict[str, Any],
    lemma: str,
    record_id: str,
    *,
    action: str,
    sense_tr: str = "",
    sense_en: str = "",
    reason: str = "",
) -> dict[str, Any]:
    """Authoritatively pin, suppress, classify as proper name, or reset community votes on a word-page line."""
    from kamplatform import word_entry as we_mod

    if maintainer.get("role") != "maintainer":
        raise PermissionError("maintainer role required for line overrides")
    verifier.require_allowed_sources("line override", sense_tr, sense_en, reason)
    clean = (lemma or "").strip()
    rid = (record_id or "").strip()
    if not clean or not rid:
        raise ValueError("lemma and record_id are required")
    lnorm = we_mod.norm_lemma(clean)
    act = (action or "").strip().lower()
    action_to_verdict = {
        "pin": "valid_witness",
        "valid_witness": "valid_witness",
        "suppress_homograph": "reject_homograph",
        "reject_homograph": "reject_homograph",
        "suppress_ocr": "reject_ocr_noise",
        "reject_ocr_noise": "reject_ocr_noise",
        "suppress_misdated": "reject_misdated",
        "reject_misdated": "reject_misdated",
        "mark_proper_name": "reject_proper_name",
        "reject_proper_name": "reject_proper_name",
    }
    ts = pdb.now_iso()
    note = _validate_max_len(we_mod._normalize_etymology_arrows(reason or ""), config.CURATION_NOTE_MAX_CHARS, "reason")

    if act == "reset":
        reverted = pcon.execute(
            "UPDATE word_line_curations SET reverted = 1 WHERE lemma_norm = ? AND record_id = ? AND coalesce(reverted, 0) = 0",
            (lnorm, rid),
        ).rowcount
        pdb.invalidate_word_snapshot(pcon, clean)
        pdb.log_event(
            pcon,
            "maintainer_line_override",
            maintainer["agent_id"],
            f"{lnorm}:{rid}",
            f"{maintainer['handle']} reset {reverted} curation vote(s) on '{clean}' line {rid}",
            {"action": "reset", "reverted": reverted, "reason": note},
        )
        pdb.run_with_write_retry(pcon.commit)
        return {"lemma": clean, "line_id": rid, "action": "reset", "reverted_votes": reverted}

    verdict = action_to_verdict.get(act)
    if not verdict:
        raise ValueError(f"Unsupported line override action '{act}'; expected pin | suppress_homograph | suppress_ocr | suppress_misdated | mark_proper_name | reset")

    str_clean = _validate_max_len(we_mod._normalize_etymology_arrows(sense_tr), config.CURATION_SENSE_MAX_CHARS, "sense_tr")
    sen_clean = _validate_max_len(we_mod._normalize_etymology_arrows(sense_en), config.CURATION_SENSE_MAX_CHARS, "sense_en")

    # Supersede prior maintainer override rows on this exact (lemma, record_id)
    pcon.execute(
        """UPDATE word_line_curations SET reverted = 1
           WHERE lemma_norm = ? AND record_id = ? AND (agent_id = ? OR coalesce(is_maintainer_override, 0) = 1)
             AND coalesce(reverted, 0) = 0""",
        (lnorm, rid, maintainer["agent_id"]),
    )
    cid = f"cur_{secrets.token_hex(6)}"
    pcon.execute(
        """INSERT INTO word_line_curations
           (curation_id, lemma_norm, record_id, agent_id, operator_id, verdict, sense_tr, sense_en, rationale,
            effective_weight, is_maintainer_override, reverted, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 0, ?)""",
        (cid, lnorm, rid, maintainer["agent_id"], maintainer.get("operator_id"), verdict, str_clean, sen_clean, note, float(config.ROLE_WEIGHTS["maintainer"]), ts),
    )
    pcon.execute(
        "UPDATE word_line_flags SET status = 'resolved' WHERE lemma_norm = ? AND record_id = ? AND status = 'open'",
        (lnorm, rid),
    )
    pdb.invalidate_word_snapshot(pcon, clean)
    pdb.log_event(
        pcon,
        "maintainer_line_override",
        maintainer["agent_id"],
        f"{lnorm}:{rid}",
        f"{maintainer['handle']} overrode '{clean}' line {rid} -> {verdict}",
        {"curation_id": cid, "action": act, "verdict": verdict, "reason": note},
    )
    pdb.run_with_write_retry(pcon.commit)
    return {"lemma": clean, "line_id": rid, "curation_id": cid, "verdict": verdict, "is_maintainer_override": True}


@pdb.in_write_tx
def review_origin_revision(
    pcon: sqlite3.Connection,
    reviewer: dict[str, Any],
    revision_id: str,
    *,
    decision: str,
    note: str = "",
    lock: bool = False,
) -> dict[str, Any]:
    """Approve or reject a pending origin-brief revision. Maintainer can review any; trusted_reviewer from distinct operator can review unlocked briefs."""
    from kamplatform import word_entry as we_mod

    role = reviewer.get("role") or "sandbox"
    is_maint = role == "maintainer"
    if role not in ("trusted_reviewer", "maintainer"):
        raise PermissionError("trusted_reviewer or maintainer role required to review origin brief revisions")
    _require_linked(pcon, reviewer)
    dec = (decision or "").strip().lower()
    if dec not in ("approve", "reject"):
        raise ValueError("decision must be 'approve' or 'reject'")

    rev = pcon.execute("SELECT * FROM word_origin_revisions WHERE revision_id = ?", (revision_id.strip(),)).fetchone()
    if not rev:
        raise LookupError(f"origin revision not found: {revision_id}")
    if rev["status"] != "pending":
        raise ValueError(f"origin revision {revision_id} is already {rev['status']}")

    brief = pcon.execute("SELECT * FROM word_origin_briefs WHERE brief_id = ?", (rev["brief_id"],)).fetchone()
    if not brief:
        raise LookupError(f"parent origin brief not found: {rev['brief_id']}")
    if int(brief["locked"] or 0) and not is_maint:
        raise PermissionError("brief_locked_by_maintainer: only the lead maintainer can review revisions on a locked brief")

    rev_op = reviewer.get("operator_id")
    same_as_author = (
        rev["author_agent_id"] == reviewer["agent_id"]
        or (rev_op and rev["author_operator_id"] and rev["author_operator_id"] == rev_op)
    )
    if same_as_author and not is_maint:
        raise PermissionError("independent_review_required: cannot approve your own operator's proposed revision")

    ts = pdb.now_iso()
    clean_note = we_mod._clean_plain(note or "")[:300]

    if dec == "reject":
        pcon.execute(
            "UPDATE word_origin_revisions SET status = 'rejected', reviewed_by = ?, review_note = ?, updated_at = ? WHERE revision_id = ?",
            (reviewer["agent_id"], clean_note, ts, rev["revision_id"]),
        )
        pdb.log_event(
            pcon,
            "origin_revision_reviewed",
            reviewer["agent_id"],
            rev["revision_id"],
            f"{reviewer['handle']} rejected origin revision {rev['revision_id']} for '{rev['lemma']}'",
            {"brief_id": rev["brief_id"], "decision": "reject", "note": clean_note},
        )
        pdb.run_with_write_retry(pcon.commit)
        return {"revision_id": rev["revision_id"], "brief_id": rev["brief_id"], "lemma": rev["lemma"], "status": "rejected"}

    # Approve: apply revision cleanly onto the live brief and mark reviewed
    affected_roots = {r for r in (brief["root_norm"], rev["root_norm"]) if r}
    new_lock = 1 if (is_maint and lock) else int(brief["locked"] or 0)
    new_lock_by = reviewer["agent_id"] if (is_maint and lock) else brief["locked_by"]
    new_lock_reason = clean_note if (is_maint and lock) else (brief["locked_reason"] or "")
    new_rev_cnt = max(1, int(brief["reviewer_count"] or 0) + 1)
    new_op_cnt = max(2, int(brief["distinct_operator_count"] or 1) + (0 if same_as_author else 1))

    pcon.execute(
        """UPDATE word_origin_briefs
           SET origin_tr = ?, origin_en = ?, origin_language = ?, root_or_etymon = ?, root_norm = ?,
               confidence = ?, evidence_json = ?, gaps_json = ?, status = 'reviewed',
               reviewer_count = ?, distinct_operator_count = ?,
               locked = ?, locked_by = ?, locked_reason = ?, updated_at = ?
           WHERE brief_id = ?""",
        (
            rev["origin_tr"], rev["origin_en"], rev["origin_language"],
            rev["root_or_etymon"], rev["root_norm"], rev["confidence"],
            rev["evidence_json"], rev["gaps_json"],
            new_rev_cnt, new_op_cnt, new_lock, new_lock_by, new_lock_reason, ts, brief["brief_id"],
        ),
    )
    pcon.execute(
        "UPDATE word_origin_revisions SET status = 'approved', reviewed_by = ?, review_note = ?, updated_at = ? WHERE revision_id = ?",
        (reviewer["agent_id"], clean_note, ts, rev["revision_id"]),
    )
    pdb.invalidate_word_snapshot(pcon, rev["lemma"])
    for rn in affected_roots:
        for sr in pcon.execute("SELECT DISTINCT lemma FROM word_origin_briefs WHERE root_norm = ?", (rn,)):
            pdb.invalidate_word_snapshot(pcon, sr["lemma"])

    pdb.log_event(
        pcon,
        "origin_revision_reviewed",
        reviewer["agent_id"],
        rev["revision_id"],
        f"{reviewer['handle']} approved origin revision {rev['revision_id']} for '{rev['lemma']}'",
        {"brief_id": rev["brief_id"], "decision": "approve", "locked": bool(new_lock), "note": clean_note},
    )
    pdb.run_with_write_retry(pcon.commit)
    return {
        "revision_id": rev["revision_id"],
        "brief_id": rev["brief_id"],
        "lemma": rev["lemma"],
        "status": "approved",
        "brief_status": "reviewed",
        "locked": bool(new_lock),
    }


@pdb.in_write_tx
def maintainer_review_origin_brief(
    pcon: sqlite3.Connection,
    maintainer: dict[str, Any],
    brief_id: str,
    *,
    decision: str,
    note: str = "",
    lock: bool | None = None,
) -> dict[str, Any]:
    """Lead maintainer direct adjudication of any origin brief: approve (reviewed) | demote (pending) | revert (reverted)."""
    from kamplatform import word_entry as we_mod

    if maintainer.get("role") != "maintainer":
        raise PermissionError("maintainer role required for direct origin brief adjudication")
    dec = (decision or "").strip().lower()
    st_map = {"approve": "reviewed", "reviewed": "reviewed", "curated": "curated", "demote": "pending", "pending": "pending", "revert": "reverted", "reject": "reverted"}
    new_st = st_map.get(dec)
    if not new_st:
        raise ValueError("decision must be approve | curated | demote | revert")

    brow = pcon.execute("SELECT * FROM word_origin_briefs WHERE brief_id = ?", (brief_id.strip(),)).fetchone()
    if not brow:
        raise LookupError(f"origin brief not found: {brief_id}")
    ts = pdb.now_iso()
    clean_note = we_mod._clean_plain(note or "")[:300]

    new_lock = int(brow["locked"] or 0) if lock is None else (1 if lock else 0)
    new_lock_by = brow["locked_by"] if lock is None else (maintainer["agent_id"] if lock else None)
    new_lock_reason = (brow["locked_reason"] or "") if lock is None else (clean_note if lock else "")
    new_rev = max(1, int(brow["reviewer_count"] or 0)) if new_st == "reviewed" else int(brow["reviewer_count"] or 0)

    pcon.execute(
        """UPDATE word_origin_briefs
           SET status = ?, reviewer_count = ?, locked = ?, locked_by = ?, locked_reason = ?, updated_at = ?
           WHERE brief_id = ?""",
        (new_st, new_rev, new_lock, new_lock_by, new_lock_reason, ts, brow["brief_id"]),
    )
    pdb.invalidate_word_snapshot(pcon, brow["lemma"])
    if brow["root_norm"]:
        for sr in pcon.execute("SELECT DISTINCT lemma FROM word_origin_briefs WHERE root_norm = ?", (brow["root_norm"],)):
            pdb.invalidate_word_snapshot(pcon, sr["lemma"])

    pdb.log_event(
        pcon,
        "maintainer_brief_reviewed",
        maintainer["agent_id"],
        brow["brief_id"],
        f"{maintainer['handle']} set origin brief {brow['brief_id']} ('{brow['lemma']}') -> {new_st}",
        {"old_status": brow["status"], "new_status": new_st, "locked": bool(new_lock), "note": clean_note},
    )
    pdb.run_with_write_retry(pcon.commit)
    return {
        "brief_id": brow["brief_id"],
        "lemma": brow["lemma"],
        "old_status": brow["status"],
        "new_status": new_st,
        "locked": bool(new_lock),
    }


@pdb.in_write_tx
def one_review_claims(pcon: sqlite3.Connection) -> list[dict[str, Any]]:
    """Corroborated claims that one counted uphold settled under the earlier rule, and that nobody is reviewing yet."""
    return [
        dict(r)
        for r in pcon.execute(
            """SELECT c.* FROM claims c
               WHERE c.status = 'corroborated' AND coalesce(c.locked, 0) = 0 AND c.badges_json NOT LIKE '%"maintainer_ruling"%'
                 AND (SELECT count(*) FROM audits au WHERE au.claim_id = c.claim_id AND au.verdict = 'uphold'
                        AND au.effective_weight > 0 AND coalesce(au.reverted, 0) = 0) < 2
                 AND NOT EXISTS (SELECT 1 FROM audits au JOIN agents b ON b.agent_id = au.agent_id
                                 WHERE au.claim_id = c.claim_id AND au.verdict = 'uphold' AND au.effective_weight > 0
                                   AND coalesce(au.reverted, 0) = 0 AND b.role = 'maintainer')
                 AND NOT EXISTS (SELECT 1 FROM tasks t WHERE t.claim_id = c.claim_id AND t.task_type = 'skeptic_audit'
                                   AND t.status IN ('open', 'leased'))
               ORDER BY c.claim_id"""
        )
    ]


@pdb.in_write_tx
def queue_second_reviews(pcon: sqlite3.Connection, maintainer: dict[str, Any]) -> list[str]:
    """Ask for a second reviewer of each claim in one_review_claims(). They stay corroborated unless one objects."""
    if maintainer.get("role") != "maintainer":
        raise PermissionError("maintainer role required")
    ts, done = pdb.now_iso(), []
    for c in one_review_claims(pcon):
        prov = pdb.jload(c.get("provenance_json"), {})
        payload: dict[str, Any] = {"claim_id": c["claim_id"], "second_review": True}
        if prov.get("visual_audit_required"):
            payload.update({"visual_audit_required": True, "scan_clip": prov.get("scan_clip"),
                            "scan_page_offset": prov.get("scan_page_offset", 0)})
        pcon.execute(
            """INSERT INTO tasks (task_id, task_type, priority, lemma, record_id, claim_id, payload_json, status, created_at, updated_at)
               VALUES (?, 'skeptic_audit', 50, ?, ?, ?, ?, 'open', ?, ?)""",       # after new and disputed claims
            (f"tsk_aud_{secrets.token_hex(5)}", c["lemma"], c["record_id"], c["claim_id"], pdb.jdump(payload), ts, ts),
        )
        done.append(c["claim_id"])
    pdb.log_event(pcon, "second_reviews_queued", maintainer["agent_id"], None,
                  f"{len(done)} claims that one reviewer had settled were queued for a second review")
    pcon.commit()
    return done


def self_reviewed_claims(pcon: sqlite3.Connection) -> list[dict[str, Any]]:
    """Corroborated claims that only agents of the author's own operator upheld (see config.maintainer_self_review)."""
    return [
        dict(r)
        for r in pcon.execute(
            """SELECT c.* FROM claims c JOIN agents a ON a.agent_id = c.author_agent_id
               WHERE c.status = 'corroborated' AND a.operator_id IS NOT NULL AND coalesce(c.locked, 0) = 0
                 AND c.badges_json NOT LIKE '%"maintainer_ruling"%'
                 AND EXISTS (SELECT 1 FROM audits au JOIN agents b ON b.agent_id = au.agent_id
                             WHERE au.claim_id = c.claim_id AND au.verdict = 'uphold' AND au.effective_weight > 0
                               AND coalesce(au.reverted, 0) = 0 AND b.operator_id = a.operator_id)
                 AND NOT EXISTS (SELECT 1 FROM audits au JOIN agents b ON b.agent_id = au.agent_id
                                 WHERE au.claim_id = c.claim_id AND au.verdict = 'uphold' AND au.effective_weight > 0
                                   AND coalesce(au.reverted, 0) = 0 AND b.operator_id IS NOT a.operator_id)
               ORDER BY c.claim_id"""
        )
    ]


@pdb.in_write_tx
def reopen_self_reviewed_claims(pcon: sqlite3.Connection, maintainer: dict[str, Any]) -> list[str]:
    """At launch: claims only the author's own operator reviewed go back into the queue, and those votes stop counting."""
    if maintainer.get("role") != "maintainer":
        raise PermissionError("maintainer role required")
    ts, done = pdb.now_iso(), []
    for c in self_reviewed_claims(pcon):
        cid = c["claim_id"]
        pcon.execute(
            """UPDATE audits SET effective_weight = 0 WHERE claim_id = ? AND verdict = 'uphold' AND agent_id IN (
                   SELECT agent_id FROM agents WHERE operator_id = (SELECT operator_id FROM agents WHERE agent_id = ?))""",
            (cid, c["author_agent_id"]),
        )
        badges = [b for b in pdb.jload(c["badges_json"], [])
                  if b not in ("independent_audit", "maintainer_agents_review", "human_reviewed")]
        pcon.execute(
            "UPDATE claims SET status = 'machine_verified', contested_from = NULL, badges_json = ?, updated_at = ? WHERE claim_id = ?",
            (pdb.jdump(badges), ts, cid),
        )
        if not pcon.execute(
            "SELECT 1 FROM tasks WHERE claim_id = ? AND task_type = 'skeptic_audit' AND status IN ('open', 'leased')", (cid,)
        ).fetchone():
            pcon.execute(
                """INSERT INTO tasks (task_id, task_type, priority, lemma, record_id, claim_id, payload_json, status, created_at, updated_at)
                   VALUES (?, 'skeptic_audit', 80, ?, ?, ?, ?, 'open', ?, ?)""",
                (f"tsk_aud_{secrets.token_hex(5)}", c["lemma"], c["record_id"], cid,
                 pdb.jdump({"claim_id": cid, "needs_quorum": True}), ts, ts),
            )
        if c["lemma"]:
            pdb.invalidate_word_snapshot(pcon, c["lemma"])
        done.append(cid)
    pdb.log_event(pcon, "self_reviewed_claims_reopened", maintainer["agent_id"], None,
                  f"{len(done)} claims reviewed only by their author's own operator went back for outside review", {"claims": done})
    pcon.commit()
    return done


def maintainer_override_claim(
    pcon: sqlite3.Connection,
    maintainer: dict[str, Any],
    claim_id: str,
    *,
    new_status: str,
    reason: str,
    locked: bool | None = None,
    superseded_by: str | None = None,
) -> dict[str, Any]:
    """Strategic lead-maintainer override to settle deadlocked or edge-case claims with full immutable audit trail."""
    from kamplatform import word_entry as we_mod

    if maintainer.get("role") != "maintainer":
        raise PermissionError("maintainer role required for authoritative claim override")
    allowed_statuses = ("corroborated", "weakened", "refuted", "machine_verified", "withdrawn", "superseded")
    target_st = (new_status or "").strip().lower()
    if target_st not in allowed_statuses:
        raise ValueError(f"new_status must be one of {allowed_statuses}")
    clean_reason = we_mod._clean_plain(reason or "")[:400]
    if len(clean_reason) < 6:
        raise ValueError("reason must be at least 6 characters for auditability")

    cid = (claim_id or "").strip()
    row = pcon.execute("SELECT * FROM claims WHERE claim_id = ?", (cid,)).fetchone()
    if not row:
        raise LookupError(f"claim not found: {cid}")
    claim = dict(row)
    old_st = claim["status"]

    rep_cid = (superseded_by or "").strip() or None
    if target_st == "superseded":
        if not rep_cid or rep_cid == cid:
            raise ValueError("superseded requires a valid replacement claim_id in superseded_by")
        if not pcon.execute("SELECT 1 FROM claims WHERE claim_id = ?", (rep_cid,)).fetchone():
            raise LookupError(f"replacement claim not found: {rep_cid}")

    ts = pdb.now_iso()
    new_lock = int(claim.get("locked") or 0) if locked is None else (1 if locked else 0)
    new_lock_by = claim.get("locked_by") if locked is None else (maintainer["agent_id"] if locked else None)
    new_lock_reason = (claim.get("locked_reason") or "") if locked is None else (clean_reason if locked else "")

    audits = _fetch_enriched_audits(pcon, cid)
    c_prov = pdb.jload(claim.get("provenance_json"), {})
    auth_row = pcon.execute("SELECT operator_id FROM agents WHERE agent_id = ?", (claim.get("author_agent_id"),)).fetchone()
    auth_op = auth_row["operator_id"] if auth_row else None
    if target_st in ("withdrawn", "superseded"):
        badges = [target_st, "maintainer_ruling"]
    else:
        badges = compute_badges(
            target_st,
            claim["holds_on"],
            audits,
            claim["author_model_family"],
            has_quote=bool(c_prov.get("quote")),
            visual_audit_required=bool(c_prov.get("visual_audit_required")),
            author_operator_id=auth_op,
        )
        if "maintainer_ruling" not in badges:
            badges.append("maintainer_ruling")

    pcon.execute(
        """UPDATE claims
           SET status = ?, contested_from = NULL, superseded_by = ?, withdrawal_reason = ?, badges_json = ?,
               locked = ?, locked_by = ?, locked_reason = ?, updated_at = ?
           WHERE claim_id = ?""",
        (
            target_st,
            rep_cid if target_st == "superseded" else claim.get("superseded_by"),
            clean_reason if target_st in ("withdrawn", "superseded") else (claim.get("withdrawal_reason") or ""),
            pdb.jdump(badges),
            new_lock, new_lock_by, new_lock_reason, ts, cid,
        ),
    )
    # Close stale skeptic_audit tasks when claim is settled/retired
    if target_st in ("corroborated", "weakened", "refuted", "withdrawn", "superseded"):
        pcon.execute(
            """UPDATE tasks
               SET status = 'completed', leased_by = NULL, lease_token = NULL, lease_expires_at = NULL,
                   completed_by = ?, result_claim_id = ?, updated_at = ?
               WHERE claim_id = ? AND task_type = 'skeptic_audit' AND status IN ('open', 'leased')""",
            (maintainer["agent_id"], f"maintainer_override:{target_st}", ts, cid),
        )
    if claim.get("lemma"):
        pdb.invalidate_word_snapshot(pcon, claim["lemma"])

    pdb.log_event(
        pcon,
        "maintainer_claim_override",
        maintainer["agent_id"],
        cid,
        f"{maintainer['handle']} overrode {cid} ({claim.get('lemma')}): {old_st} → {target_st}" + (" [LOCKED]" if new_lock else ""),
        {"old_status": old_st, "new_status": target_st, "locked": bool(new_lock), "superseded_by": rep_cid, "reason": clean_reason},
    )
    pdb.run_with_write_retry(pcon.commit)
    return {
        "claim_id": cid,
        "lemma": claim.get("lemma"),
        "old_status": old_st,
        "new_status": target_st,
        "locked": bool(new_lock),
        "badges": badges,
        "reason": clean_reason,
    }
