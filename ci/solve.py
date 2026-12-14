#!/usr/bin/env python3
"""Wins the game for one player, through the routes the page uses: what the SDK's contract check
runs as its `--solve-command`, and what the tests play with.

The search is not part of the game. It looks for a short way and not for the shortest."""

import heapq
import json
import os
import sys
import time
import urllib.error
import urllib.request
from typing import Any

SIZE = 4
GOAL = (*range(1, SIZE * SIZE), 0)
WEIGHT = 3  # how much more the distance to the goal counts than the way so far
BATCH = 64


def _steps(tile: int, place: int) -> int:
    row, column = divmod(tile - 1, SIZE)
    return abs(row - place // SIZE) + abs(column - place % SIZE)


NEAR = [[p for p in range(16) if _steps(p + 1, gap) == 1] for gap in range(16)]


def solve(tiles: list[int]) -> list[int]:
    """The tiles to move, one after the other."""
    start = tuple(tiles)
    far = sum(_steps(tile, place) for place, tile in enumerate(start) if tile)
    came: dict[tuple[int, ...], tuple[tuple[int, ...], int] | None] = {start: None}
    cost = {start: 0}
    waiting = [(WEIGHT * far, 0, far, start)]
    while waiting:
        _, so_far, far, board = heapq.heappop(waiting)
        if board == GOAL:
            moved: list[int] = []
            while (step := came[board]) is not None:
                board, tile = step
                moved.append(tile)
            return moved[::-1]
        gap = board.index(0)
        for place in NEAR[gap]:
            tile = board[place]
            cells = list(board)
            cells[gap], cells[place] = tile, 0
            after = tuple(cells)
            if so_far + 1 < cost.get(after, sys.maxsize):
                cost[after] = so_far + 1
                came[after] = (board, tile)
                left = far + _steps(tile, gap) - _steps(tile, place)
                heapq.heappush(waiting, (so_far + 1 + WEIGHT * left, so_far + 1, left, after))
    raise ValueError("a board that cannot be solved")


def _call(path: str, sent: Any = None) -> dict[str, Any]:
    request = urllib.request.Request(  # noqa: S310 - the game's own address
        os.environ["GF_BASE_URL"].rstrip("/") + path,
        data=None if sent is None else json.dumps(sent).encode(),
        headers={
            "X-Team-Id": os.environ["GF_TEAM_ID"],
            "X-User-Id": os.environ["GF_USER_ID"],
            "Content-Type": "application/json",
        },
    )
    while True:
        try:
            with urllib.request.urlopen(request, timeout=10) as answer:  # noqa: S310
                return json.load(answer)
        except urllib.error.HTTPError as error:
            if error.code != 429:
                raise
            time.sleep(1)


def main() -> int:
    """`0` once the team has solved, also when it had solved before."""
    state = _call("/api/state")
    if not state["solved"]:
        moves = solve(state["tiles"])
        for at in range(0, len(moves), BATCH):
            sent = {"from": state["moves"] + at, "tiles": moves[at : at + BATCH]}
            answer = _call("/api/moves", sent)
            if answer["solved"]:
                return 0
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
