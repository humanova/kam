"""The PDFs of the works, for readers to open: they lie on a separate file host, and a manifest says which work has one.

Without the address of that host (KAM_PDFS_BASE_URL) none is offered. The page of a line comes from its own record and
from the small notes beside machine-read pages, never from the PDF, so a server that has no PDFs can name it too."""
from __future__ import annotations

import functools
import hashlib
import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import quote

from kamplatform import config, rights

_NAME = re.compile(r"[^\s./\\][^/\\\x00-\x1f\x7f]*\.pdf")
KINDS = ("volume", "issue", "part", "file")      # what one PDF of a work that has several is; "file" where they do not follow one another
MAX_LISTED = 10


def part_mark(path: str) -> str:
    """Names one PDF of a work that was read from several, without telling where the file was kept."""
    return hashlib.sha256(path.encode()).hexdigest()[:16]


def _sound(x: Any) -> bool:
    return isinstance(x, dict) and isinstance(x.get("file"), str) and bool(_NAME.fullmatch(x["file"]))


def _sound_entry(x: Any) -> dict[str, Any] | None:
    """The entry of a work: one file, or `parts` with a file for each volume that can be opened."""
    if isinstance(x, dict) and "parts" in x:
        parts = [p for p in x["parts"] if _sound(p) and isinstance(p.get("mark"), str)] if isinstance(x["parts"], list) else []
        return {"parts": parts} if parts else None
    return x if _sound(x) else None


@functools.lru_cache(maxsize=4)
def _read(path: Path, _changed: int, _size: int) -> tuple[dict[str, dict[str, Any]], str]:
    """(the sound entries of the manifest by work, a fingerprint of the file)."""
    try:
        raw = path.read_bytes()
        listed = json.loads(raw)["pdfs"].items()
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}, ""
    works = {w: sound for w, x in listed if (sound := _sound_entry(x))}
    return works, hashlib.blake2b(raw, digest_size=12).hexdigest()


def _manifest() -> tuple[dict[str, dict[str, Any]], str]:
    path = config.pdfs_manifest()
    try:
        st = path.stat()
    except OSError:
        return {}, ""
    return _read(path, st.st_mtime_ns, st.st_size)


def _entry(work_id: str | None) -> dict[str, Any] | None:
    if not work_id or not config.pdfs_base_url() or rights.is_restricted(None, work_id):
        return None
    return _manifest()[0].get(work_id)


def count() -> int:
    """How many works can be opened as a PDF."""
    return sum(1 for w in _manifest()[0] if _entry(w))


def stamp() -> str:
    """Changes whenever a link may have changed; empty while no PDF is offered."""
    base = config.pdfs_base_url()
    return f"{base} {_manifest()[1]}" if base else ""


def _address(x: dict[str, Any], page: int | None = None) -> str:
    pages = x.get("pages")
    known = x.get("pages_match") is True and isinstance(page, int) and isinstance(pages, int) and 1 <= page <= pages
    return f"{config.pdfs_base_url()}/{quote(x['file'], safe='')}" + (f"#page={page}" if known else "")


def link(work_id: str | None, page: int | None = None) -> str | None:
    """Address of the PDF of a work, at `page` (counted from 1) if the pages of the file are known to agree with Kam's.
    None for a work in several PDFs: find() and parts() say which one."""
    x = _entry(work_id)
    return _address(x, page) if x and "parts" not in x else None


def _place(record_id: str, work_id: str) -> tuple[str | None, int | None]:
    """(the PDF a record was read from, its page counted from 1), as far as they are known."""
    from kamplatform import corpus_bridge as bridge      # loaded late: the packs command needs only the count
    from kamplatform import overlay

    con = bridge._ro_con()
    try:
        row = bridge.kledger.record(con, record_id)[1]
    finally:
        con.close()
    if not row and (con := overlay.connect(create=False)) is not None:
        try:
            row = con.execute("SELECT * FROM records WHERE record_id = ?", (record_id,)).fetchone()
        finally:
            con.close()
    if not row or row["work_id"] != work_id:
        return None, None
    pdf, index = bridge._resolve_pdf_page_source(dict(row))
    return pdf, None if index is None else index + 1


def find(work_id: str | None, record_id: str | None = None) -> dict[str, Any] | None:
    """What a page needs to link to the PDF of a work, or of one line of it.

    Of a work in several PDFs a line opens the one it was read from; if that one is not offered, or no line is given, none."""
    x = _entry(work_id)
    if not x:
        return None
    pdf, page = _place(record_id, work_id) if record_id and ("parts" in x or x.get("pages_match") is True) else (None, None)
    if "parts" in x:
        x = next((p for p in x["parts"] if pdf and p["mark"] == part_mark(pdf)), None)
        if not x:
            return None
    url = _address(x, page)
    return {"url": url, "bytes": x.get("bytes"), "at_page": "#page=" in url}


def parts(work_id: str | None) -> list[dict[str, Any]]:
    """The PDFs of a work that has several, in the order its lines use them; empty where they are too many to list."""
    listed = (_entry(work_id) or {}).get("parts") or []
    if len(listed) > MAX_LISTED:
        return []
    return [{"url": _address(p), "bytes": p.get("bytes"), "kind": p["kind"] if p.get("kind") in KINDS else "part",
             "n": p["n"] if isinstance(p.get("n"), int) else i} for i, p in enumerate(listed, 1)]
