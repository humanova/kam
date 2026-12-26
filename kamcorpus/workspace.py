"""A contributor's workspace: their own source copies, searched together with the shared base.

  kam workspace init DIR          # create DIR/{sources,files,ledger} and kam.toml (pins the base it was made against)
  kam source add MANIFEST.yaml    # validate, hash the file, load its pages into ws.sqlite, index them
  kam source list                 # the workspace's sources and their record counts
  (set KAM_WORKSPACE=DIR for every tool to see the workspace; see kamcorpus.config)

Each page of a PDF becomes one `book_page` record with id `<manifest id>:pNNNN`. Its date is the manifest's safe
date (the copy's, else the edition's); its zone role, the text kind and the manifest id go in `extra`. Pages outside
every zone are 'unclassified' and never rank as attestations (fail closed). Re-adding a source updates its records in
place (same rowids) and rebuilds the workspace's small indexes.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import sys
from pathlib import Path

from kamcorpus import config, db, manifest as M


def base_pin(path=None):
    """What identifies the base a workspace was made against: cheap to compute on a 10 GB file."""
    import sqlite3
    path = Path(path) if path else config.corpus_db()
    c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    n, mx = c.execute("SELECT count(*), max(rowid) FROM records").fetchone()
    st = path.stat()
    return {"path": str(path), "bytes": st.st_size, "mtime": dt.datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds"),
            "records": n, "max_rowid": mx}


def init(d):
    d = Path(d).expanduser().resolve()
    for sub in ("sources", "files", "ledger"):
        (d / sub).mkdir(parents=True, exist_ok=True)
    pin = base_pin()
    (d / "kam.toml").write_text(
        "# kam workspace (kamcorpus.workspace). files/, ws.sqlite and ws_norm.sqlite are derived or private: do not commit them.\n"
        "[base]\n" + "".join(f'{k} = {json.dumps(v, ensure_ascii=False)}\n' for k, v in pin.items()), encoding="utf-8")
    (d / ".gitignore").write_text("files/\nws.sqlite*\nws_norm.sqlite*\n", encoding="utf-8")
    return {"workspace": str(d), "base": pin}


def _ws():
    w = config.workspace()
    if not w:
        raise SystemExit("set KAM_WORKSPACE to the workspace folder (kam workspace init DIR creates one)")
    return w


def add(manifest_path):
    import pymupdf
    w = _ws()
    mp = Path(manifest_path).resolve()
    if mp.parent != (w / "sources").resolve():
        raise SystemExit(f"put the manifest in {w / 'sources'} (it is found there by every tool)")
    M.registry.cache_clear()
    M.witness_conflicts.cache_clear()
    m = next((x for x in M.registry()["all"] if x.path.resolve() == mp), None)
    if m is None:
        raise SystemExit(f"{mp.name}: not a kam-source/1 manifest")
    if m.corpus != "workspace":
        raise SystemExit(f"{mp.name}: applies_to.corpus must be workspace")
    errs, warns = M.validate(m)
    if errs:
        raise SystemExit("manifest errors:\n  " + "\n  ".join(errs))
    d = m.data
    cpy = d["copy"]
    f = w / cpy["file"]
    sha = hashlib.sha256(f.read_bytes()).hexdigest()
    doc = pymupdf.open(f)
    src = (d.get("applies_to") or {}).get("source_id") or "workspace"
    wid = m.id
    con = db.connect(w / "ws.sqlite")
    db.upsert_source(con, source_id=src, name="contributor workspace sources", licence="see each work's manifest",
                     access_method="kam source add")
    ed, wk = d.get("edition") or {}, d.get("work") or {}
    db.upsert_work(con, work_id=wid, source_id=src, title=ed.get("title") or wk.get("title"),
                   language=d.get("language"), period=d.get("bucket"), script=d.get("script"),
                   url=cpy.get("url"), raw_path=str(cpy["file"]),
                   metadata={"manifest": mp.name, "sha256": sha, "edition": ed.get("id"), "work": wk.get("id")})
    keep, n_role = set(), {}
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    for i in range(doc.page_count):
        txt = doc[i].get_text()
        if not txt.strip():
            continue
        rid = f"{wid}:p{i + 1:04d}"
        lay = M.layers_for(rid, wid, src)
        f0, t0, basis, layer = lay.safe()
        n_role[lay.role] = n_role.get(lay.role, 0) + 1
        db.upsert_record(con, record_id=rid, source_id=src, work_id=wid, unit_type="book_page",
                         locator=f"PDF p. {i + 1}", seq=i + 1, edition=ed.get("title"),
                         language=lay.language, period=lay.bucket, script=d.get("script"), body=txt,
                         date_text=lay.describe(), date_from=f0, date_to=t0, url=cpy.get("url"),
                         licence=(cpy.get("rights") or {}).get("licence"), retrieved_at=cpy.get("retrieved") or now,
                         raw_path=str(cpy["file"]), raw_locator=f"pdf page index {i}",
                         extra={"pdf_page": i + 1, "zone": lay.role, "text_layer": (cpy.get("text") or {}).get("kind"),
                                "manifest": m.id, "sha256": sha})
        con.execute("UPDATE records SET date_basis = ? WHERE record_id = ?", (M.to_date_basis(basis, f0, t0), rid))
        keep.add(rid)
    stale = [r for (r,) in con.execute("SELECT record_id FROM records WHERE work_id = ?", (wid,)) if r not in keep]
    con.executemany("DELETE FROM records WHERE record_id = ?", [(r,) for r in stale])
    con.commit()
    db.rebuild_fts(con)
    con.close()
    from kamcorpus.phase2 import search
    search.build(w / "ws.sqlite", w / "ws_norm.sqlite", quiet=True)
    out = {"source": m.id, "pages": len(keep), "zones": n_role, "removed": len(stale), "sha256": sha,
           "warnings": warns}
    if cpy.get("sha256") and cpy["sha256"] != sha:
        out["warnings"].append("the file's sha256 differs from the manifest's")
    elif not cpy.get("sha256"):
        out["warnings"].append(f"add copy.sha256: {sha} to the manifest")
    return out


def list_sources():
    w = _ws()
    p = w / "ws.sqlite"
    if not p.exists():
        return []
    import sqlite3
    c = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
    return [{"work_id": r[0], "title": r[1], "records": r[2]} for r in c.execute(
        "SELECT w.work_id, w.title, count(r.record_id) FROM works w LEFT JOIN records r USING(work_id) GROUP BY 1")]


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(prog="kam")
    sub = ap.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("init")
    i.add_argument("dir")
    a_ = sub.add_parser("add")
    a_.add_argument("manifest")
    sub.add_parser("list")
    a = ap.parse_args(argv)
    res = init(a.dir) if a.cmd == "init" else add(a.manifest) if a.cmd == "add" else list_sources()
    print(json.dumps(res, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
