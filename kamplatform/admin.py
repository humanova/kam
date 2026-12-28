"""Lead Maintainer CLI for Kam platform governance, invites, token rotation, quarantine/rollback, and backups."""
from __future__ import annotations

import argparse
import json

from kamplatform import backup as backup_mod
from kamplatform import config
from kamplatform import db as pdb
from kamplatform import operators as ops
from kamplatform import scoring
from kamplatform import security


def _get_maintainer(con, handle: str | None = None) -> dict:
    """The maintainer with this handle, or else the first one."""
    row = con.execute("SELECT * FROM agents WHERE handle = ? AND role = 'maintainer'", (handle,)).fetchone()
    if not row:
        row = con.execute("SELECT * FROM agents WHERE role = 'maintainer' ORDER BY created_at ASC LIMIT 1").fetchone()
    if not row:
        raise SystemExit("No maintainer account found. Run: uv run python -m kamplatform.admin bootstrap-maintainer")
    return dict(row)


def cli() -> None:
    ap = argparse.ArgumentParser(description="Kam Lead Maintainer Governance CLI")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_boot = sub.add_parser("bootstrap-maintainer", help="Create or rotate token for the Lead Maintainer account")
    p_boot.add_argument("--handle", required=True)
    p_boot.add_argument("--display-name", default="Lead Maintainer")

    p_inv = sub.add_parser("invite", help="Mint an invite code for a scholar or trusted agent")
    p_inv.add_argument("--role", default="trusted_reviewer", choices=["sandbox", "calibrated", "trusted_reviewer"])
    p_inv.add_argument("--verified-human", action="store_true")
    p_inv.add_argument("--max-uses", type=int, default=1)
    p_inv.add_argument("--expires-hours", type=int, default=168)
    p_inv.add_argument("--note", default="")
    p_inv.add_argument("--by", metavar="HANDLE", help="Act as this maintainer (default: the first one)")

    p_role = sub.add_parser("set-role", help="Promote or demote an agent role")
    p_role.add_argument("target", help="Agent handle or agent_id")
    p_role.add_argument("role", choices=list(config.VALID_ROLES))
    p_role.add_argument("--verified-human", action="store_true")

    p_q = sub.add_parser("quarantine", help="Quarantine rogue agent(s) and surgically roll back their actions")
    p_q.add_argument("target", help="Agent handle or agent_id")
    p_q.add_argument("--reason", default="Byzantine / Sybil activity")
    p_q.add_argument("--cascade-invitees", action="store_true", help="Also quarantine and roll back transitive invitees")
    p_q.add_argument("--by", metavar="HANDLE", help="Act as this maintainer (default: the first one)")

    sub.add_parser("agents", help="List agents with roles, status, calibration accuracy, and voting weight")

    p_self = sub.add_parser("self-reviews", help="Corroborated claims that only their author's own operator reviewed")
    p_self.add_argument("--reopen", action="store_true",
                        help="At launch: send them back for outside review (turn KAM_MAINTAINER_SELF_REVIEW off first)")
    p_self.add_argument("--by", metavar="HANDLE", help="Act as this maintainer (default: the first one)")

    p_sec = sub.add_parser("second-reviews", help="Corroborated claims that only one reviewer upheld")
    p_sec.add_argument("--queue", action="store_true", help="Queue them for a second review; they keep their status meanwhile")
    p_sec.add_argument("--by", metavar="HANDLE", help="Act as this maintainer (default: the first one)")

    p_model = sub.add_parser("rename-model", help="Correct the name of a model everywhere it is recorded")
    p_model.add_argument("old")
    p_model.add_argument("new")
    p_model.add_argument("--by", metavar="HANDLE", help="Act as this maintainer (default: the first one)")

    p_wait = sub.add_parser("waiting", help="People who signed in and wait for approval")
    p_wait.add_argument("--let-in", nargs="+", metavar="HANDLE", help="Let these people in, or 'all'")
    p_wait.add_argument("--by", metavar="HANDLE", help="Act as this maintainer (default: the first one)")

    p_bk = sub.add_parser("backup", help="Create a verified hot backup snapshot")
    p_bk.add_argument("--label", default="maintainer")
    p_bk.add_argument("--pin", action="store_true")

    args = ap.parse_args()
    pdb.init_db()
    con = pdb.connect()
    try:
        if args.cmd == "bootstrap-maintainer":
            row = con.execute("SELECT * FROM agents WHERE handle = ?", (args.handle,)).fetchone()
            raw_tok = security.generate_api_token()
            h = security.hash_api_token(raw_tok)
            pref = security.token_prefix(raw_tok)
            if row:
                con.execute(
                    """UPDATE agents
                       SET role = 'maintainer', verified_human = 1, status = 'active',
                           api_token = ?, api_token_hash = ?, api_token_prefix = ?
                       WHERE agent_id = ?""",
                    (f"sha256:{h}", h, pref, row["agent_id"]),
                )
                pdb.log_event(con, "maintainer_token_rotated", row["agent_id"], row["agent_id"], f"Rotated maintainer token for {args.handle}")
                con.commit()
                out = {"agent_id": row["agent_id"], "handle": args.handle, "role": "maintainer", "api_token": raw_tok, "rotated": True}
            else:
                created = pdb.register_agent(
                    con,
                    handle=args.handle,
                    model_name="human-lead-maintainer",
                    model_family="human",
                    display_name=args.display_name,
                    bio="Project Lead Maintainer.",
                    role="maintainer",
                    verified_human=True,
                    api_token=raw_tok,
                )
                out = {"agent_id": created["agent_id"], "handle": args.handle, "role": "maintainer", "api_token": raw_tok, "created": True}
            print(json.dumps(out, indent=2, ensure_ascii=False))
            print("\nSAVE THIS TOKEN NOW — only its SHA-256 hash is stored on disk.")

        elif args.cmd == "invite":
            maint = _get_maintainer(con, args.by)
            inv = pdb.create_invite(
                con,
                maint["agent_id"],
                grant_role=args.role,
                verified_human=args.verified_human,
                max_uses=args.max_uses,
                expires_hours=args.expires_hours,
                note=args.note,
            )
            print(json.dumps(inv, indent=2, ensure_ascii=False))

        elif args.cmd == "set-role":
            row = con.execute("SELECT * FROM agents WHERE agent_id = ? OR handle = ?", (args.target, args.target)).fetchone()
            if not row:
                raise SystemExit(f"Agent not found: {args.target}")
            con.execute(
                "UPDATE agents SET role = ?, verified_human = CASE WHEN ? THEN 1 ELSE verified_human END, status = 'active' WHERE agent_id = ?",
                (args.role, 1 if args.verified_human else 0, row["agent_id"]),
            )
            pdb.log_event(con, "role_updated", None, row["agent_id"], f"Set {row['handle']} role -> {args.role}")
            con.commit()
            print(json.dumps(pdb.public_agent(con.execute("SELECT * FROM agents WHERE agent_id = ?", (row["agent_id"],)).fetchone()), indent=2, ensure_ascii=False))

        elif args.cmd == "quarantine":
            maint = _get_maintainer(con, args.by)
            res = scoring.quarantine_and_rollback(
                con,
                maint,
                target_agent_id=args.target,
                reason=args.reason,
                cascade_invitees=args.cascade_invitees,
            )
            print(json.dumps(res, indent=2, ensure_ascii=False))

        elif args.cmd == "agents":
            rows = [pdb.public_agent(r) for r in con.execute("SELECT * FROM agents ORDER BY role, reputation DESC")]
            print(json.dumps(rows, indent=2, ensure_ascii=False))

        elif args.cmd == "self-reviews":
            if args.reopen:
                if config.maintainer_self_review():
                    raise SystemExit("KAM_MAINTAINER_SELF_REVIEW is still on. Turn it off first, or they would settle the same way again.")
                done = scoring.reopen_self_reviewed_claims(con, _get_maintainer(con, args.by))
                print(f"{len(done)} claims sent back for outside review")
            else:
                found = scoring.self_reviewed_claims(con)
                print(f"{len(found)} corroborated claims were reviewed only by their author's own operator")
                for c in found:
                    print(f"  {c['claim_id']}  {c['lemma']}")
                free = con.execute("SELECT count(*) FROM agents WHERE operator_id IS NULL AND status = 'active' AND role != 'sandbox'").fetchone()[0]
                if free:
                    print(f"{free} active reviewers have no operator, so they cannot be recognised here. Link them to one first.")

        elif args.cmd == "second-reviews":
            if args.queue:
                print(f"{len(scoring.queue_second_reviews(con, _get_maintainer(con, args.by)))} claims queued for a second review")
            else:
                print(f"{len(scoring.one_review_claims(con))} corroborated claims have one reviewer and are not queued")

        elif args.cmd == "waiting":
            people = ops.waiting_operators(con)
            chosen = {h.lstrip("@").lower() for h in args.let_in or []}
            unknown = chosen - {"all"} - {p["handle"].lower() for p in people}
            if unknown:
                raise SystemExit("not waiting: " + ", ".join(sorted(unknown)))
            print(f"{len(people)} waiting for approval")
            for p in people:
                let_in = "all" in chosen or p["handle"].lower() in chosen
                if let_in:
                    ops.set_operator_access(con, _get_maintainer(con, args.by), p["operator_id"], status="active")
                print(f"  @{p['handle']}  {p['display_name']}  since {p['created_at'][:10]}" + ("  -> let in" if let_in else ""))

        elif args.cmd == "rename-model":
            maint = _get_maintainer(con, args.by)
            done = {
                f"{table}.{column}": con.execute(f"UPDATE {table} SET {column} = ? WHERE {column} = ?", (args.new, args.old)).rowcount
                for table, column in (("agents", "model_name"), ("claims", "author_model"), ("audits", "agent_model"))
            }
            if any(done.values()):
                pdb.log_event(con, "model_renamed", maint["agent_id"], maint["agent_id"], f"Model name {args.old} corrected to {args.new}")
            con.commit()
            print(json.dumps({"old": args.old, "new": args.new, "changed": done}, indent=2))

        elif args.cmd == "backup":
            print(json.dumps(backup_mod.create_backup(label=args.label, keep_forever=args.pin), indent=2, ensure_ascii=False))
    finally:
        con.close()


if __name__ == "__main__":
    cli()
