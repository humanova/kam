"""Answers that are kept ready: built once, compressed once, and sent as a 304 to a browser that already has them."""
from __future__ import annotations

import gzip
import hashlib
import threading
import time
from collections import OrderedDict
from typing import Any, Callable

from fastapi import Request, Response


class Body:
    """One finished response body with its compressed form and its ETag."""

    __slots__ = ("raw", "zipped", "etag", "media_type")

    def __init__(self, raw: bytes, media_type: str):
        self.raw, self.media_type = raw, media_type
        self.zipped = gzip.compress(raw, 6, mtime=0) if len(raw) >= 1024 else None
        self.etag = f'W/"{hashlib.blake2b(raw, digest_size=12).hexdigest()}"'


def respond(request: Request, body: Body, cache_control: str, vary: str = "Accept-Encoding") -> Response:
    headers = {"ETag": body.etag, "Cache-Control": cache_control, "Vary": vary}
    asked = {t.strip().removeprefix("W/") for t in request.headers.get("if-none-match", "").split(",")}
    if body.etag.removeprefix("W/") in asked:
        return Response(status_code=304, headers=headers)
    if body.zipped and "gzip" in request.headers.get("accept-encoding", ""):
        headers["Content-Encoding"] = "gzip"
        return Response(content=body.zipped, media_type=body.media_type, headers=headers)
    return Response(content=body.raw, media_type=body.media_type, headers=headers)


class Kept:
    """Bodies by key. `state()` says whether the data has changed; a body is then built again, at most once every
    `rest` seconds and in the background, while readers go on getting the last one. One older than `oldest` seconds
    is not shown once the data has changed: after a quiet night the first reader waits instead."""

    def __init__(self, build: Callable[..., Body], state: Callable[[], Any], *, rest: float, oldest: float, size: int = 8):
        self._build, self._state, self._rest, self._oldest, self._size = build, state, rest, oldest, size
        self._items: OrderedDict[Any, tuple[Any, float, Body]] = OrderedDict()
        self._lock, self._busy = threading.Lock(), set()

    def _fill(self, key: Any, args: tuple) -> Body:
        state = self._state()       # read first: a change during the build counts as a change
        body = self._build(*args)
        with self._lock:
            self._items[key] = (state, time.monotonic(), body)
            self._items.move_to_end(key)
            while len(self._items) > self._size:
                self._items.popitem(last=False)
        return body

    def _refill(self, key: Any, args: tuple) -> None:
        try:
            self._fill(key, args)
        except Exception as exc:        # readers keep the last good body; the next request tries again
            print(f"cached answer not refreshed: {type(exc).__name__}: {exc}", flush=True)
        finally:
            with self._lock:
                self._busy.discard(key)

    def get(self, *args: Any) -> Body:
        key = args
        with self._lock:
            hit = self._items.get(key)
        if hit is None:
            return self._fill(key, args)
        state, built, body = hit
        age = time.monotonic() - built
        if age >= self._rest and self._state() != state:
            if age >= self._oldest:
                return self._fill(key, args)
            self._refill_apart(key, args)
        return body

    def _refill_apart(self, key: Any, args: tuple) -> None:
        with self._lock:
            start = key not in self._busy
            self._busy.add(key)
        if start:
            threading.Thread(target=self._refill, args=(key, args), daemon=True).start()

    def ready(self, *args: Any) -> Body | None:
        """The body if there is one, however old; never waits. A missing or outdated one is built in the background."""
        with self._lock:
            hit = self._items.get(args)
        if hit is None or (time.monotonic() - hit[1] >= self._rest and self._state() != hit[0]):
            self._refill_apart(args, args)
        return hit[2] if hit else None
