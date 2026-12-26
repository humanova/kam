"""Zero-downtime hot SQLite backup, tamper-evident hash chain, verification, retention, and atomic restore.

Backs up mutable platform state (platform.sqlite + overlay.sqlite + portable nanopubs JSONL)
without locking readers or corrupting WAL databases, using Python's sqlite3.Connection.backup().
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import re
import shutil
import sqlite3
from pathlib import Path
from typing import Any

from kamplatform import config


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _sqlite_integrity_check(path: Path) -> bool:
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        res = con.execute("PRAGMA integrity_check").fetchone()
        return bool(res and res[0] == "ok")
    finally:
        con.close()


def _hot_backup_sqlite(src: Path, dst: Path) -> dict[str, Any]:
    """Use SQLite's online backup API for crash-safe, WAL-safe snapshots."""
    if dst.exists():
        dst.unlink()
    scon = sqlite3.connect(str(src), timeout=30.0)
    dcon = sqlite3.connect(str(dst))
    try:
        scon.backup(dcon)
        dcon.commit()
    finally:
        dcon.close()
        scon.close()
    if not _sqlite_integrity_check(dst):
        raise RuntimeError(f"backup integrity_check failed for {dst}")
    # Capture lightweight row counts for fast inspection
    con = sqlite3.connect(f"file:{dst}?mode=ro", uri=True)
    counts: dict[str, int] = {}
    try:
        tables = [
            r[0]
            for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name NOT LIKE '%_fts%'"
            )
        ]
        for tbl in tables:
            try:
                counts[tbl] = con.execute(f'SELECT count(*) FROM "{tbl}"').fetchone()[0]
            except sqlite3.Error:
                pass
    finally:
        con.close()
    return {
        "file": dst.name,
        "bytes": dst.stat().st_size,
        "sha256": _sha256_file(dst),
        "integrity_ok": True,
        "table_counts": counts,
    }


def _export_portable_jsonl(platform_db: Path, dst_jsonl: Path) -> dict[str, Any]:
    """Export claims + audits + settled_facts + source_submissions to plain portable JSONL."""
    con = sqlite3.connect(f"file:{platform_db}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    n = 0
    try:
        with dst_jsonl.open("w", encoding="utf-8") as fh:
            for tbl in ("claims", "audits", "settled_facts", "source_submissions", "bounties"):
                exists = con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (tbl,)).fetchone()
                if not exists:
                    continue
                for row in con.execute(f'SELECT * FROM "{tbl}"'):
                    fh.write(json.dumps({"_table": tbl, **dict(row)}, ensure_ascii=False) + "\n")
                    n += 1
    finally:
        con.close()
    return {
        "file": dst_jsonl.name,
        "rows": n,
        "bytes": dst_jsonl.stat().st_size,
        "sha256": _sha256_file(dst_jsonl),
    }


def _latest_manifest_hash(bdir: Path) -> str | None:
    snaps = list_backups(backup_root=bdir)
    if not snaps:
        return None
    latest = bdir / snaps[0]["snapshot_id"] / "manifest.json"
    if latest.exists():
        return _sha256_file(latest)
    return None


def create_backup(
    *,
    label: str = "manual",
    platform_db: Path | None = None,
    overlay_db: Path | None = None,
    backup_root: Path | None = None,
    keep_forever: bool = False,
) -> dict[str, Any]:
    """Create a verified, hash-chained hot snapshot of platform.sqlite + overlay.sqlite + JSONL."""
    p_db = Path(platform_db) if platform_db else config.platform_db_path()
    o_db = Path(overlay_db) if overlay_db else config.overlay_db_path()
    bdir = Path(backup_root) if backup_root else config.backup_dir()
    bdir.mkdir(parents=True, exist_ok=True)

    safe_label = re.sub(r"[^a-zA-Z0-9_-]+", "_", (label or "manual").strip())[:32] or "manual"
    ts = dt.datetime.now(dt.timezone.utc)
    snap_id = f"{ts.strftime('%Y%m%dT%H%M%SZ')}_{safe_label}"
    snap_dir = bdir / snap_id
    # Guarantee unique directory name if multiple snapshots happen in the same second
    suffix = 1
    while snap_dir.exists():
        snap_id = f"{ts.strftime('%Y%m%dT%H%M%SZ')}_{safe_label}_{suffix}"
        snap_dir = bdir / snap_id
        suffix += 1
    snap_dir.mkdir(parents=True, exist_ok=False)

    prev_hash = _latest_manifest_hash(bdir)
    files_meta: dict[str, Any] = {}
    if p_db.exists():
        files_meta["platform_sqlite"] = _hot_backup_sqlite(p_db, snap_dir / "platform.sqlite")
        files_meta["portable_jsonl"] = _export_portable_jsonl(snap_dir / "platform.sqlite", snap_dir / "portable_dump.jsonl")
    # The overlay is gigabytes of texts that can be loaded again from their sources. A copy with every nightly backup and
    # every ban would fill the disk, so only a small one goes in; the manifest says when it was left out.
    skipped = None
    if o_db.exists():
        size = o_db.stat().st_size
        if size <= config.backup_overlay_max_bytes():
            files_meta["overlay_sqlite"] = _hot_backup_sqlite(o_db, snap_dir / "overlay.sqlite")
        else:
            skipped = {"file": o_db.name, "bytes": size, "reason": "larger than KAM_BACKUP_OVERLAY_MAX_MB"}

    manifest = {
        "schema": "kam-backup/1",
        "snapshot_id": snap_id,
        "label": safe_label,
        "keep_forever": bool(keep_forever),
        **({"overlay_left_out": skipped} if skipped else {}),
        "created_at": ts.replace(microsecond=0).isoformat(),
        "prev_manifest_sha256": prev_hash,
        "files": files_meta,
    }
    mpath = snap_dir / "manifest.json"
    mpath.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    manifest["manifest_sha256"] = _sha256_file(mpath)
    manifest["path"] = str(snap_dir)
    return manifest


def list_backups(*, backup_root: Path | None = None) -> list[dict[str, Any]]:
    bdir = Path(backup_root) if backup_root else config.backup_dir()
    if not bdir.exists():
        return []
    out = []
    for p in sorted(bdir.iterdir(), reverse=True):
        mpath = p / "manifest.json"
        if not p.is_dir() or not mpath.exists():
            continue
        try:
            m = json.loads(mpath.read_text(encoding="utf-8"))
            m["manifest_sha256"] = _sha256_file(mpath)
            m["path"] = str(p)
            out.append(m)
        except Exception:
            continue
    return out


def verify_backup(snapshot_id: str, *, backup_root: Path | None = None) -> dict[str, Any]:
    bdir = Path(backup_root) if backup_root else config.backup_dir()
    snap_dir = bdir / snapshot_id
    mpath = snap_dir / "manifest.json"
    if not mpath.exists():
        raise FileNotFoundError(f"Snapshot not found: {snapshot_id}")
    manifest = json.loads(mpath.read_text(encoding="utf-8"))
    errors: list[str] = []
    checked: list[str] = []
    for key, info in (manifest.get("files") or {}).items():
        fpath = snap_dir / info["file"]
        if not fpath.exists():
            errors.append(f"missing file: {info['file']}")
            continue
        actual_sha = _sha256_file(fpath)
        if actual_sha != info["sha256"]:
            errors.append(f"sha256 mismatch for {info['file']}: expected {info['sha256']}, got {actual_sha}")
            continue
        if fpath.suffix == ".sqlite" and not _sqlite_integrity_check(fpath):
            errors.append(f"sqlite integrity_check failed for {info['file']}")
            continue
        checked.append(info["file"])
    return {
        "snapshot_id": snapshot_id,
        "valid": len(errors) == 0,
        "checked_files": checked,
        "errors": errors,
        "manifest": manifest,
    }


def restore_backup(
    snapshot_id: str,
    *,
    platform_db: Path | None = None,
    overlay_db: Path | None = None,
    backup_root: Path | None = None,
    take_safety_snapshot: bool = True,
) -> dict[str, Any]:
    """Verify snapshot checksums & SQLite integrity, take safety snapshot, and restore atomically."""
    p_db = Path(platform_db) if platform_db else config.platform_db_path()
    o_db = Path(overlay_db) if overlay_db else config.overlay_db_path()
    bdir = Path(backup_root) if backup_root else config.backup_dir()

    v = verify_backup(snapshot_id, backup_root=bdir)
    if not v["valid"]:
        raise RuntimeError(f"Refusing to restore corrupt snapshot {snapshot_id}: {v['errors']}")

    safety = None
    if take_safety_snapshot and (p_db.exists() or o_db.exists()):
        safety = create_backup(
            label="pre_restore",
            platform_db=p_db,
            overlay_db=o_db,
            backup_root=bdir,
            keep_forever=True,
        )

    snap_dir = bdir / snapshot_id
    restored: list[str] = []

    def _replace_db(src_snap: Path, dst_live: Path) -> None:
        dst_live.parent.mkdir(parents=True, exist_ok=True)
        # Remove stale WAL/SHM sidecars before swapping cleanly via online backup into tmp file
        tmp_dst = dst_live.with_suffix(".sqlite.restoring")
        _hot_backup_sqlite(src_snap, tmp_dst)
        for sidecar in (Path(f"{dst_live}-wal"), Path(f"{dst_live}-shm")):
            if sidecar.exists():
                sidecar.unlink()
        tmp_dst.replace(dst_live)

    if (snap_dir / "platform.sqlite").exists():
        _replace_db(snap_dir / "platform.sqlite", p_db)
        restored.append("platform.sqlite")
    if (snap_dir / "overlay.sqlite").exists():
        _replace_db(snap_dir / "overlay.sqlite", o_db)
        restored.append("overlay.sqlite")

    return {
        "restored_from": snapshot_id,
        "restored_files": restored,
        "safety_snapshot_id": safety["snapshot_id"] if safety else None,
    }


def prune_backups(*, keep_recent: int = 30, backup_root: Path | None = None) -> dict[str, Any]:
    """Keep the newest N snapshots + every keep_forever/pre_restore/pre_quarantine milestone."""
    bdir = Path(backup_root) if backup_root else config.backup_dir()
    snaps = list_backups(backup_root=bdir)
    kept: list[str] = []
    removed: list[str] = []
    recent_count = 0
    for s in snaps:
        sid = s["snapshot_id"]
        pinned = bool(s.get("keep_forever")) or str(s.get("label") or "").startswith("pre_")
        if pinned or recent_count < keep_recent:
            kept.append(sid)
            if not pinned:
                recent_count += 1
        else:
            shutil.rmtree(bdir / sid, ignore_errors=True)
            removed.append(sid)
    return {"kept": len(kept), "removed": len(removed), "removed_ids": removed}


def cli() -> None:
    ap = argparse.ArgumentParser(description="Kam Hot Backup & Recovery CLI")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_c = sub.add_parser("create", help="Create a verified hot backup snapshot")
    p_c.add_argument("--label", default="manual")
    p_c.add_argument("--pin", action="store_true", help="Pin snapshot (keep_forever)")

    sub.add_parser("list", help="List available backup snapshots")

    p_v = sub.add_parser("verify", help="Verify SHA-256 hashes & SQLite integrity of a snapshot")
    p_v.add_argument("snapshot_id")

    p_r = sub.add_parser("restore", help="Verify and atomically restore a snapshot")
    p_r.add_argument("snapshot_id")

    p_p = sub.add_parser("prune", help="Prune old unpinned snapshots")
    p_p.add_argument("--keep", type=int, default=30)

    args = ap.parse_args()
    if args.cmd == "create":
        print(json.dumps(create_backup(label=args.label, keep_forever=args.pin), indent=2, ensure_ascii=False))
    elif args.cmd == "list":
        print(json.dumps(list_backups(), indent=2, ensure_ascii=False))
    elif args.cmd == "verify":
        print(json.dumps(verify_backup(args.snapshot_id), indent=2, ensure_ascii=False))
    elif args.cmd == "restore":
        print(json.dumps(restore_backup(args.snapshot_id), indent=2, ensure_ascii=False))
    elif args.cmd == "prune":
        print(json.dumps(prune_backups(keep_recent=args.keep), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    cli()
