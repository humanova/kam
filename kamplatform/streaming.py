"""Sending a long answer piece by piece."""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Generator
from concurrent.futures import ThreadPoolExecutor
from typing import TypeVar

T = TypeVar("T")
_END = object()


async def in_one_thread(pieces: Generator[T, None, None]) -> AsyncIterator[T]:
    """Run a generator from start to end in one thread of its own, so that it may keep a SQLite connection open.

    Left to itself, the web server takes each piece in whichever thread is free, and SQLite refuses that."""
    loop = asyncio.get_running_loop()
    thread = ThreadPoolExecutor(1, thread_name_prefix="kam-stream")
    try:
        while (piece := await loop.run_in_executor(thread, next, pieces, _END)) is not _END:
            yield piece
    finally:        # also when the reader leaves half-way: the generator closes its connection
        thread.submit(pieces.close)
        thread.shutdown(wait=False)
