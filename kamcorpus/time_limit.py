"""A time limit for one search: `with seconds(5): …` stops the database queries made inside it when the time is up.

Connections take part by `watch(con)`; loops over many rows by `check()`. Without a limit both do nothing.
"""
from __future__ import annotations

import contextlib
import sqlite3
import time
from contextvars import ContextVar


class TooSlow(ValueError):
    def __init__(self):
        super().__init__("This search matches too many records to finish in time. Use a longer or less common word.")


class _Limit:
    def __init__(self, n: float):
        self.end, self.stopped = time.monotonic() + n, False

    def passed(self) -> bool:
        self.stopped = self.stopped or time.monotonic() > self.end
        return self.stopped


_limit: ContextVar[_Limit | None] = ContextVar("limit", default=None)


@contextlib.contextmanager
def seconds(n: float):
    """TooSlow if anything inside was stopped, also when the code in between took the stop for an empty answer."""
    limit = _Limit(n)
    token = _limit.set(limit)
    try:
        yield
    except sqlite3.OperationalError as exc:
        if limit.stopped:
            raise TooSlow from exc
        raise
    finally:
        _limit.reset(token)
    if limit.stopped:
        raise TooSlow


def watch(con: sqlite3.Connection) -> sqlite3.Connection:
    if limit := _limit.get():
        con.set_progress_handler(limit.passed, 10_000)
    return con


def check() -> None:
    if (limit := _limit.get()) and limit.passed():
        raise TooSlow
