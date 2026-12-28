"""The raw files of the sources, for readers to open or keep: PDFs of the works and ZIP files of the data sets. They lie on
a separate file host, and a manifest says which work has one.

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
_BUNDLE = re.compile(r"[\w-]+\.zip")
KINDS = ("volume", "issue", "part", "latest", "earlier", "file")      # what one PDF of a work that has several is; "file" where nothing better is known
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
def _read(path: Path, _changed: int, _size: int) -> tuple[dict[str, dict[str, Any]], str, dict[str, Any]]:
    """(the sound entries of the manifest by work, a fingerprint of the file, all it says)."""
    try:
        raw = path.read_bytes()
        data = json.loads(raw)
        entries = data["pdfs"].items()
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}, "", {}
    return {w: sound for w, x in entries if (sound := _sound_entry(x))}, hashlib.blake2b(raw, digest_size=12).hexdigest(), data


def _manifest() -> tuple[dict[str, dict[str, Any]], str, dict[str, Any]]:
    path = config.pdfs_manifest()
    try:
        st = path.stat()
    except OSError:
        return {}, "", {}
    return _read(path, st.st_mtime_ns, st.st_size)


def _titled(key: str) -> list[dict[str, Any]]:
    """The entries of one list of the manifest that have a title."""
    rows = _manifest()[2].get(key)
    return [x for x in rows if isinstance(x, dict) and isinstance(x.get("title"), dict)] if isinstance(rows, list) else []


def _entry(work_id: str | None) -> dict[str, Any] | None:
    if not work_id or not config.pdfs_base_url() or rights.is_restricted(None, work_id):
        return None
    return _manifest()[0].get(work_id)


def count() -> int:
    """How many works can be opened as a PDF: as the list counts them, where there is one."""
    return len(listed()) or sum(1 for w in _manifest()[0] if _entry(w))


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


def listed() -> list[dict[str, Any]]:
    """Every work on offer once, with a title a reader can look for, and its PDFs: the volumes of a work may be works of their own in the corpus."""
    out = []
    for x in _titled("list"):
        files: list[dict[str, Any]] = []
        for w in x.get("works") or [x.get("work")]:
            entry = _entry(w)
            files += [{"url": _address(entry), "bytes": entry.get("bytes")}] if entry and "parts" not in entry else parts(w)
        names = x.get("names")
        if names and len(names) == len(files):
            files = [{**f, "name": n} for f, n in zip(files, names)]
        if files:
            out.append({**x, "files": files})
    return out


def sets() -> list[dict[str, Any]]:
    """The data sets on offer, each in one ZIP file."""
    base = config.pdfs_base_url()
    return [{**x, "files": [{"url": f"{base}/{x['file']}", "bytes": x.get("bytes")}]} for x in _titled("sets") if _BUNDLE.fullmatch(str(x.get("file")))] if base else []


def bundle(key: str = "all") -> dict[str, Any] | None:
    """All the PDFs ("all") or all the data sets ("all_sets") in one ZIP file. For the PDFs none, unless every work in it may be given out."""
    works, _, data = _manifest()
    x = data.get(key)
    if not config.pdfs_base_url() or not isinstance(x, dict) or not _BUNDLE.fullmatch(str(x.get("file"))) or (key == "all" and not all(_entry(w) for w in works)):
        return None
    return {"url": f"{config.pdfs_base_url()}/{x['file']}", "bytes": x.get("bytes"), "files": x.get("files")}
