import random

import pytest

from game.board import GOAL, MINIMUM, Board, Illegal, distance, draw, play, solvable, valid

# One move away from the goal: the gap is where 15 belongs.
LAST = (*range(1, 15), 0, 15)


def test_a_drawn_board_can_be_solved_and_is_not_easy() -> None:
    for _ in range(200):
        board = draw()
        assert sorted(board.tiles) == list(range(16))
        assert solvable(board.tiles)
        assert distance(board.tiles) >= MINIMUM
        assert board.moves == 0
        assert not board.solved


def test_how_far_away_a_board_has_to_be() -> None:
    near = [5, 3, 4, 10, 1, 2, 7, 8, 0, 9, 15, 14, 12, 13, 11, 6]  # 24 steps, and solvable
    far = [6, 2, 3, 10, 1, 7, 0, 12, 5, 9, 13, 4, 15, 8, 14, 11]  # 25
    assert (distance(near), distance(far)) == (24, 25)
    assert solvable(near)
    offered = [near, far]

    def shuffle(tiles: list[int]) -> None:
        tiles[:] = offered.pop(0)

    assert draw(shuffle).tiles == tuple(far)


def test_boards_differ() -> None:
    assert len({draw().tiles for _ in range(50)}) == 50


def test_what_cannot_be_solved_or_is_too_easy_is_drawn_again() -> None:
    swapped = [2, 1, *range(3, 16), 0]  # the known one: two tiles of the goal exchanged
    hard = list(draw().tiles)
    offered = [swapped, list(GOAL), list(LAST), hard]

    def shuffle(tiles: list[int]) -> None:
        tiles[:] = offered.pop(0)

    assert draw(shuffle).tiles == tuple(hard)
    assert offered == []


def test_parity_holds_along_every_legal_move() -> None:
    """Whatever is reached from the goal can be solved, and with two tiles exchanged it cannot."""
    dice = random.Random(1)
    tiles = list(GOAL)
    for _ in range(500):
        gap = tiles.index(0)
        row, column = divmod(gap, 4)
        near = [
            r * 4 + c
            for r, c in ((row - 1, column), (row + 1, column), (row, column - 1), (row, column + 1))
            if 0 <= r < 4 and 0 <= c < 4
        ]
        place = dice.choice(near)
        tiles[gap], tiles[place] = tiles[place], 0
        assert solvable(tuple(tiles))
        one, other = (p for p in range(16) if tiles[p] in (1, 2))
        exchanged = list(tiles)
        exchanged[one], exchanged[other] = tiles[other], tiles[one]
        assert not solvable(tuple(exchanged))


def test_distance_is_what_the_tiles_have_to_travel() -> None:
    assert distance(GOAL) == 0
    assert distance(LAST) == 1
    assert distance((0, *range(1, 16))) == 3 * 4 + 12  # a step each, four at each row's end


def test_a_tile_next_to_the_gap_moves_into_it() -> None:
    board = play(Board(GOAL), [12])
    assert board == Board((*range(1, 12), 0, 13, 14, 15, 12), 1)
    assert play(board, [11, 11, 12]) == Board(GOAL, 4)


@pytest.mark.parametrize(
    "tiles",
    [
        pytest.param([1], id="far away"),
        pytest.param([11], id="diagonal"),
        pytest.param([0], id="the gap"),
        pytest.param([16], id="no such tile"),
        pytest.param([-1], id="negative"),
        pytest.param([12, 12, 1], id="the last of several"),
        pytest.param([12, 13], id="over the edge of a row"),
    ],
)
def test_an_illegal_tile_refuses_the_whole_request(tiles: list[int]) -> None:
    board = Board(GOAL, 7)
    with pytest.raises(Illegal):
        play(board, tiles)
    assert board == Board(GOAL, 7)


def test_the_goal_on_the_last_tile_wins() -> None:
    board = play(Board(LAST, 41), [15])
    assert board.solved
    assert board == Board(GOAL, 42)


@pytest.mark.parametrize("after", [[15], [12], [1]], ids=["back", "on", "illegal"])
def test_the_goal_is_the_end_of_a_request(after: list[int]) -> None:
    with pytest.raises(Illegal):
        play(Board(LAST), [15, *after])


@pytest.mark.parametrize(
    ("tiles", "moves", "expected"),
    [
        (list(GOAL), 3, True),
        (list(LAST), 0, True),
        ([2, 1, *range(3, 16), 0], 0, False),
        (list(range(15)), 0, False),
        ([*range(15), 14], 0, False),
        ([True, *range(2, 16), 0], 0, False),
        ([1.0, *range(2, 16), 0], 0, False),
        ("x", 0, False),
        (None, 0, False),
        (list(GOAL), -1, False),
        (list(GOAL), True, False),
        (list(GOAL), None, False),
    ],
)
def test_what_is_a_board(tiles: object, moves: object, expected: bool) -> None:
    assert valid(tiles, moves) is expected
