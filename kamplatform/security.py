"""Security primitives: API token hashing, constant-time verification, and in-memory rate limiting."""
from __future__ import annotations

import functools
import hashlib
import hmac
import ipaddress
import json
import secrets
import sys
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable

from kamplatform import config


def generate_api_token() -> str:
    return f"kam_{secrets.token_urlsafe(24)}"


def hash_api_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def token_prefix(raw_token: str) -> str:
    return raw_token[:12]


def verify_token_hash(raw_token: str, stored_hash: str | None) -> bool:
    if not raw_token or not stored_hash:
        return False
    return hmac.compare_digest(hash_api_token(raw_token), stored_hash)


def extract_bearer(authorization: str | None) -> str | None:
    if not authorization:
        return None
    tok = authorization.strip()
    if tok.lower().startswith("bearer "):
        tok = tok[7:].strip()
    return tok or None


@dataclass
class _Bucket:
    tokens: float
    last_refill: float


class RateLimiter:
    """Thread-safe in-memory token-bucket rate limiter keyed by (scope, client_key)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._buckets: dict[tuple[str, str], _Bucket] = {}
        self._last_gc = time.monotonic()

    def allow(self, scope: str, key: str, *, capacity: float, refill_per_sec: float, cost: float = 1.0) -> tuple[bool, float]:
        if not config.rate_limiting_enabled():
            return True, 0.0
        now = time.monotonic()
        with self._lock:
            if now - self._last_gc > 300.0 and len(self._buckets) > 2000:
                cutoff = now - 3600.0
                self._buckets = {k: b for k, b in self._buckets.items() if b.last_refill >= cutoff}
                self._last_gc = now

            bk = self._buckets.get((scope, key))
            if bk is None:
                bk = _Bucket(tokens=capacity, last_refill=now)
                self._buckets[(scope, key)] = bk
            else:
                elapsed = max(0.0, now - bk.last_refill)
                bk.tokens = min(capacity, bk.tokens + elapsed * refill_per_sec)
                bk.last_refill = now

            if bk.tokens >= cost:
                bk.tokens -= cost
                return True, 0.0
            wait_sec = (cost - bk.tokens) / max(refill_per_sec, 1e-6)
            return False, wait_sec

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()


# Singleton rate limiter used by FastAPI routes
LIMITER = RateLimiter()

# Preset limits: (capacity, refill_per_sec)
LIMIT_PRESETS: dict[str, tuple[float, float]] = {
    "register": (5.0, 5.0 / 3600.0),      # 5 registrations / hour / IP
    "write": (40.0, 40.0 / 60.0),         # 40 writes / min / actor (fast for real agents, stops floods)
    "crop": (25.0, 25.0 / 60.0),          # 25 scan crops / min / IP
    "search": (120.0, 120.0 / 60.0),      # 120 searches / min / IP
    "sign_in": (20.0, 20.0 / 600.0),      # 20 sign-in attempts / 10 min / IP
    "admin": (60.0, 60.0 / 60.0),         # 60 admin ops / min
    "download": (20.0, 20.0 / 60.0),      # 20 whole-work downloads / min / IP
    "reader_action": (15.0, 15.0 / 3600.0),  # 15 public line flags / review requests / hour / IP
}


def check_rate_limit(scope: str, key: str, times: int = 1) -> tuple[bool, float]:
    """`times`: a call that does the work of several. It is let through whole or not at all, and a refused one costs nothing."""
    cap, rate = LIMIT_PRESETS.get(scope, (60.0, 1.0))
    return LIMITER.allow(scope, key, capacity=cap, refill_per_sec=rate, cost=min(float(times), cap))


# ------------------------------------------------------------------ who is asking, and how much they send

@functools.lru_cache(maxsize=8)
def _networks(entries: tuple[str, ...]) -> list[Any]:
    out = []
    for e in entries:
        try:
            out.append(ipaddress.ip_network(e, strict=False))
        except ValueError:
            print(f"[kam] KAM_TRUSTED_PROXIES: ignoring {e!r}, not an IP address or network", file=sys.stderr)
    return out


def _parse_ip(host: str) -> Any | None:
    h = host.strip()
    if h.startswith("["):                       # [2001:db8::1]:443
        h = h[1:].split("]", 1)[0]
    elif h.count(":") == 1:                     # 203.0.113.7:51000
        h = h.split(":", 1)[0]
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        return None
    return getattr(ip, "ipv4_mapped", None) or ip


def client_ip(peer: str | None, forwarded_for: str | None) -> str:
    """The client's address: the right-most hop that is not a proxy we trust.

    Every proxy appends the address it was called from, so only the entries added by trusted proxies can be believed;
    whatever stands left of the first untrusted one is the client's own claim."""
    nets = _networks(config.trusted_proxies())
    hops = [h for h in (forwarded_for or "").split(",") if h.strip()]
    host = (peer or "local").strip()
    while hops:
        ip = _parse_ip(host)
        if ip is None or not any(ip.version == n.version and ip in n for n in nets):
            break
        host = hops.pop().strip()
    return str(_parse_ip(host) or host[:64])


class _BodyTooLarge(Exception):
    pass


class BodySizeLimit:
    """ASGI middleware: refuse a request body over the limit for its path, counted as it arrives (Content-Length can
    be missing or wrong)."""

    def __init__(self, app: Any, limit_for: Callable[[str], int]) -> None:
        self.app = app
        self.limit_for = limit_for

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limit = self.limit_for(scope["path"])

        async def refuse() -> None:
            body = json.dumps({"detail": f"Request payload exceeds limit ({limit} bytes)"}).encode()
            await send({"type": "http.response.start", "status": 413, "headers": [
                (b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()), (b"connection", b"close")]})
            await send({"type": "http.response.body", "body": body})

        declared = dict(scope["headers"]).get(b"content-length", b"")
        if declared.isdigit() and int(declared) > limit:
            await refuse()
            return

        seen = 0
        too_large = started = refused = False

        async def counted_receive() -> dict[str, Any]:
            nonlocal seen, too_large
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body") or b"")
                if seen > limit:
                    too_large = True
                    raise _BodyTooLarge
            return message

        async def guarded_send(message: dict[str, Any]) -> None:
            # The app may turn the interrupted read into an answer of its own ("invalid JSON"): ours goes out instead.
            nonlocal started, refused
            if too_large and not started:
                if not refused:
                    refused = True
                    await refuse()
                return
            started = True
            await send(message)

        try:
            await self.app(scope, counted_receive, guarded_send)
        except _BodyTooLarge:
            if not started and not refused:
                await refuse()
