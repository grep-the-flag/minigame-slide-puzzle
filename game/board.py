"""The puzzle: how a board is drawn, what a move is, and when it is solved.

The server keeps every board and applies every move itself. What a browser says about a board
counts for nothing."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from random import SystemRandom
from typing import cast

SIZE = 4
CELLS = SIZE * SIZE
GAP = 0
GOAL = (*range(1, CELLS), GAP)
# How far the tiles of a drawn board are from their places, all together. Boards drawn at random lie
# between 25 and 51; what lies below is a rare easy one.
MINIMUM = 25

_NEAR = tuple(
    frozenset(
        place
        for place in range(CELLS)
        if abs(place // SIZE - gap // SIZE) + abs(place % SIZE - gap % SIZE) == 1
    )
    for gap in range(CELLS)
)


class Illegal(ValueError):
    """The moves are refused, all of them."""


@dataclass(frozen=True)
class Board:
    tiles: tuple[int, ...]  # row by row, the gap is 0
    moves: int = 0

    @property
    def solved(self) -> bool:
        return self.tiles == GOAL


_shuffle = SystemRandom().shuffle


def draw(shuffle: Callable[[list[int]], object] = _shuffle) -> Board:
    """Any board that can be solved and is not easy, each as likely as the others."""
    while True:
        tiles = list(range(CELLS))
        shuffle(tiles)
        if solvable(tiles) and distance(tiles) >= MINIMUM:
            return Board(tuple(tiles))


def solvable(tiles: Sequence[int]) -> bool:
    """Every move exchanges the gap with a tile: what the order of all sixteen gains or loses in
    parity, the way of the gap to its corner gains or loses as well."""
    order = [CELLS if tile == GAP else tile for tile in tiles]
    inversions = sum(a > b for at, a in enumerate(order) for b in order[at + 1 :])
    row, column = divmod(order.index(CELLS), SIZE)
    return (inversions + (SIZE - 1 - row) + (SIZE - 1 - column)) % 2 == 0


def distance(tiles: Sequence[int]) -> int:
    """The steps the tiles are away from their places, were nothing in their way."""
    return sum(
        abs(at // SIZE - (tile - 1) // SIZE) + abs(at % SIZE - (tile - 1) % SIZE)
        for at, tile in enumerate(tiles)
        if tile != GAP
    )


def play(board: Board, tiles: Sequence[int]) -> Board:
    """The board after these tiles have moved into the gap, one after the other. All of them or
    none, and the goal is the end: nothing moves after it."""
    cells = list(board.tiles)
    for tile in tiles:
        if tuple(cells) == GOAL and board.tiles != GOAL:
            raise Illegal("tiles: the puzzle was solved before the last one")
        if tile not in range(1, CELLS):
            raise Illegal("tiles: no such tile")
        gap, place = cells.index(GAP), cells.index(tile)
        if place not in _NEAR[gap]:
            raise Illegal("tiles: not next to the gap")
        cells[gap], cells[place] = tile, GAP
    return Board(tuple(cells), board.moves + len(tiles))


def valid(tiles: object, moves: object) -> bool:
    """Whether a file holds a board."""
    if not isinstance(tiles, list) or type(moves) is not int or moves < 0:
        return False
    cells = cast(list[object], tiles)
    whole = all(type(cell) is int for cell in cells)
    return (
        whole
        and sorted(cast(list[int], cells)) == list(range(CELLS))
        and solvable(cast(list[int], cells))
    )
