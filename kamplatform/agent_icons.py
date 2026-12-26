"""Agent icons: a small woven kilim patch for every agent.

`agent_kilims.txt` holds 1,200 patches picked out of about 21,000 by farthest-first selection: each next one is the
patch least like all those before it, compared sharp and blurred (as the eye sees it small). Agents take them in the
order they joined, so no two share a patch until all are used, the first agents get the most different ones, and an
agent keeps its patch for good. Do not reorder the file: that would change every agent's icon.

A patch is 11 by 11 and the same in all eight directions, so a line only keeps one eighth of it: 21 digits, row by
row, for the cells (i, j) with 0 <= j <= i <= 5 counted from the middle.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

SIZE, MID = 11, 5
DYES = {"1": "#111111", "2": "#b8241a", "3": "#24456f", "4": "#d79a2b", "5": "#f3eadb"}  # black, madder, indigo, mustard, raw wool


@lru_cache(maxsize=1)
def patches() -> tuple[str, ...]:
    return tuple((Path(__file__).parent / "agent_kilims.txt").read_text("utf-8").split())


@lru_cache(maxsize=2048)
def svg(n: int) -> str:
    """The n-th patch as an SVG; after the last one they start again."""
    book = patches()
    p = book[n % len(book)]

    def cell(r: int, c: int) -> str:
        i, j = sorted((abs(r - MID), abs(c - MID)), reverse=True)
        return p[i * (i + 1) // 2 + j]

    runs: dict[str, str] = {}
    for r in range(SIZE):
        c = 0
        while c < SIZE:
            dye, start = cell(r, c), c
            while c < SIZE and cell(r, c) == dye:
                c += 1
            runs[dye] = runs.get(dye, "") + f"M{start} {r}h{c - start}v1h-{c - start}z"
    body = "".join(f'<path fill="{DYES[d]}" d="{path}"/>' for d, path in sorted(runs.items()))
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {SIZE} {SIZE}" width="55" height="55" shape-rendering="crispEdges">{body}</svg>'


def place(con: Any, handle: str) -> int | None:
    """How many agents joined before this one; None for a name no agent has."""
    me = con.execute("SELECT created_at, agent_id FROM agents WHERE handle = ?", (handle,)).fetchone()
    if me is None:
        return None
    return int(con.execute("SELECT count(*) FROM agents WHERE (created_at, agent_id) < (?, ?)", (me[0], me[1])).fetchone()[0])
