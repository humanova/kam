"""Polite, resumable fetcher.

- Checks robots.txt for every URL (urllib.robotparser) and refuses disallowed URLs.
- Rate-limits per host (default 1.1 s between requests).
- Identifies itself with a fixed User-Agent.
- Stores every response body untouched under raw/<source>/ and appends one line
  per fetch to raw/<source>/_manifest.jsonl. A URL already in the manifest is
  not fetched again, so every scraper is resumable and re-runnable.
- Stops (raises Blocked) on 401/403/407/429/451 or a login redirect, so a block
  is reported instead of being worked around.
"""
from __future__ import annotations

import hashlib
import json
import time
import urllib.parse
import urllib.robotparser
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import requests

from kamcorpus import config  # noqa: E402

ROOT = config.home()                 # KAM_HOME, else this checkout
RAW = ROOT / "raw"
USER_AGENT = "kam-corpus-research-bot/0.1 (private non-commercial research; 1 req/s)"
BLOCK_CODES = {401, 403, 407, 429, 451}


class Blocked(RuntimeError):
    pass


class RobotsDisallowed(RuntimeError):
    pass


@dataclass
class Fetched:
    url: str
    path: Path          # absolute path of the raw file
    rel: str            # path relative to project root (stored in the DB)
    status: int
    content_type: str
    retrieved_at: str
    sha256: str
    from_cache: bool

    def text(self, encoding: str = "utf-8") -> str:
        return self.path.read_bytes().decode(encoding, "replace")


def _safe_name(url: str, ext_hint: str) -> str:
    p = urllib.parse.urlsplit(url)
    stem = (p.path.strip("/").replace("/", "__") or "index")
    if p.query:
        stem += "__" + p.query
    stem = "".join(c if c.isalnum() or c in "-_.%" else "_" for c in stem)[:150]
    h = hashlib.sha1(url.encode()).hexdigest()[:10]
    if not Path(stem).suffix and ext_hint:
        stem += ext_hint
    return f"{h}_{stem}"


class Fetcher:
    def __init__(self, source: str, delay: float = 1.1, respect_robots: bool = True,
                 timeout: int = 60):
        self.source = source
        self.dir = RAW / source
        self.dir.mkdir(parents=True, exist_ok=True)
        self.manifest_path = self.dir / "_manifest.jsonl"
        self.delay = delay
        self.respect_robots = respect_robots
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers["User-Agent"] = USER_AGENT
        self._last: dict[str, float] = {}
        self._robots: dict[str, urllib.robotparser.RobotFileParser] = {}
        self.manifest: dict[str, dict] = {}
        if self.manifest_path.exists():
            for line in self.manifest_path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    rec = json.loads(line)
                    self.manifest[rec["url"]] = rec

    # -- politeness -------------------------------------------------------
    def _wait(self, host: str) -> None:
        last = self._last.get(host)
        if last is not None:
            gap = time.monotonic() - last
            if gap < self.delay:
                time.sleep(self.delay - gap)
        self._last[host] = time.monotonic()

    def allowed(self, url: str) -> bool:
        if not self.respect_robots:
            return True
        p = urllib.parse.urlsplit(url)
        base = f"{p.scheme}://{p.netloc}"
        rp = self._robots.get(base)
        if rp is None:
            rp = urllib.robotparser.RobotFileParser()
            self._wait(p.netloc)
            try:
                r = self.session.get(base + "/robots.txt", timeout=self.timeout)
                rp.parse(r.text.splitlines() if r.status_code == 200 else [])
            except requests.RequestException:
                rp.parse([])
            self._robots[base] = rp
        return rp.can_fetch(USER_AGENT, url)

    # -- main entry -------------------------------------------------------
    def get(self, url: str, ext_hint: str = ".html", refresh: bool = False) -> Fetched:
        if not refresh and url in self.manifest:
            m = self.manifest[url]
            path = ROOT / m["path"]
            if path.exists():
                return Fetched(url, path, m["path"], m["status"], m["content_type"],
                               m["retrieved_at"], m["sha256"], True)
        if not self.allowed(url):
            raise RobotsDisallowed(url)
        host = urllib.parse.urlsplit(url).netloc
        self._wait(host)
        r = self.session.get(url, timeout=self.timeout, allow_redirects=True)
        if r.status_code in BLOCK_CODES or "login" in urllib.parse.urlsplit(r.url).path.lower():
            raise Blocked(f"{url} -> HTTP {r.status_code} ({r.url})")
        body = r.content
        name = _safe_name(url, ext_hint)
        path = self.dir / name
        path.write_bytes(body)
        rec = {
            "url": url,
            "final_url": r.url,
            "path": str(path.relative_to(ROOT)),
            "status": r.status_code,
            "content_type": r.headers.get("Content-Type", ""),
            "retrieved_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "sha256": hashlib.sha256(body).hexdigest(),
            "bytes": len(body),
        }
        with self.manifest_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        self.manifest[url] = rec
        return Fetched(url, path, rec["path"], rec["status"], rec["content_type"],
                       rec["retrieved_at"], rec["sha256"], False)
