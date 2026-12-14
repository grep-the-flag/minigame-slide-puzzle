"""What one team can take from the others, and what all players together cannot take from the
framework."""

import socket
import threading
import time
from collections.abc import Callable
from contextlib import suppress
from typing import Any

import pytest

from game.limits import WORKERS
from game.server import DRAIN_SECONDS, REQUEST_SECONDS
from tests.image.container import Container, docker, loot, new_team, until, who


def slow(game: Container, sent: dict[str, Any], player: int) -> socket.socket:
    """A request with a body that does not come."""
    said = {**who(sent, player), "Content-Type": "application/json", "Content-Length": "30"}
    lines = ["POST /api/moves HTTP/1.1", *(f"{k}: {v}" for k, v in said.items()), "", ""]
    connection = game.connect()
    connection.sendall("\r\n".join(lines).encode())
    return connection


@pytest.mark.parametrize(("pids", "share"), [(256, 8), (72, 2)])
def test_a_team_at_its_limits_leaves_the_others_theirs(
    start: Callable[..., Container], pids: int, share: int, record_property: Callable[..., None]
) -> None:
    game = start(pids=pids)
    greedy, other = new_team(6), new_team()
    game.provision(greedy, other)
    ended = threading.Event()
    asked = [0] * 6

    def drips(player: int) -> None:
        while not ended.is_set():
            with suppress(OSError), slow(game, greedy, player) as connection:
                connection.settimeout(0.5)
                while not ended.is_set():
                    connection.sendall(b" ")
                    with suppress(TimeoutError):
                        if not connection.recv(1000):
                            break

    def asks(player: int) -> None:
        while not ended.is_set():
            with suppress(OSError):
                game.play(greedy, player=player)
                asked[player] += 1

    threads = [threading.Thread(target=drips, args=(n % 6,)) for n in range(share + 4)]
    threads += [threading.Thread(target=asks, args=(n,)) for n in range(6)]
    for thread in threads:
        thread.start()
    try:
        until(lambda: game.play(greedy, {"from": 9, "tiles": [1]}, 5).status == 429, 10, "no limit")
        longest, until_then = 0.0, time.monotonic() + 8
        board = game.play(other).json
        gap = board["tiles"].index(0)
        while time.monotonic() < until_then:
            tile = board["tiles"][gap - 4 if gap >= 4 else gap + 4]
            began = time.monotonic()
            answer = game.play(other, {"from": board["moves"], "tiles": [tile]})
            longest = max(longest, time.monotonic() - began)
            assert answer.status == 200
            board, gap = answer.json, answer.json["tiles"].index(0)
            time.sleep(0.15)
        assert game.win(other, 1).json == loot(other)
        assert game.framework("GET", "/internal/health")[0] == 200
    finally:
        ended.set()
        for thread in threads:
            thread.join()
    print(f"\npids {pids}: the longest answer to another team took {longest * 1000:.0f} ms")
    record_property("longest_ms", round(longest * 1000))
    assert longest < 2
    assert all(asked)
    until(lambda: game.play(greedy, {"from": 9, "tiles": [1]}, 5).status == 409, 15, "still held")


def test_the_ninth_body_of_a_team_is_refused(shared: Container) -> None:
    """Five players: four hold two requests each that do not end, and the fifth comes last."""
    sent, other = new_team(5), new_team()
    shared.provision(sent, other)
    moves = {"from": 99, "tiles": [1]}
    held = [slow(shared, sent, player) for player in (0, 0, 1, 1, 2, 2, 3)]
    try:
        time.sleep(0.5)
        assert shared.play(sent, moves, 4).status == 409, "the eighth is read"
        held.append(slow(shared, sent, 3))
        time.sleep(0.5)
        assert shared.play(sent, moves, 4).status == 429, "the ninth"
        assert shared.play(sent, player=4).status == 200
        assert shared.play(other, moves).status == 409
    finally:
        for connection in held:
            connection.close()


def test_all_players_together_leave_the_framework_its_connections(
    start: Callable[..., Container],
) -> None:
    game = start(pids=72)
    sent, other = new_team(), new_team()
    game.provision(sent)
    held = [game.connect() for _ in range(32)]
    try:
        until(
            lambda: game.call("GET", "/", None, who(sent), "proxy", quiet=True).status == 0,
            5,
            "the 33rd connection of a player is served",
        )
        assert game.framework("GET", "/internal/health")[0] == 200
        game.provision(other)
        assert game.status(other) == {"state": "ready"}
        game.teardown(other)
        began = time.monotonic()
        until(
            lambda: game.call("GET", "/", None, who(sent), "proxy", quiet=True).status == 200,
            15,
            "what says nothing is not closed",
        )
        # The limit, the second in which the server still reads, and the time it takes to ask.
        assert time.monotonic() - began < REQUEST_SECONDS + DRAIN_SECONDS + 1
    finally:
        for connection in held:
            connection.close()


def test_the_full_number_of_connections_is_served_and_no_more(game: Container) -> None:
    sent = new_team()
    game.provision(sent)

    def serving(connections: int) -> bool:
        """Each has a thread. The server's own are the main one, two that listen, and the queue's."""
        threads = int(game.run("grep", "Threads", "/proc/1/status").split()[1])
        return threads == 1 + 2 + WORKERS + connections

    until(lambda: serving(0), 5, "the provision's connection is still there")
    held = [game.connect() for _ in range(127)]
    try:
        until(lambda: serving(127), 5, "not all are served")
        assert game.call("GET", "/", None, who(sent), "proxy").status == 200, "the 128th"
        until(lambda: serving(127), 5, "its place is not given back")
        held.append(game.connect())
        until(lambda: serving(128), 5, "the 128th is not held")
        for _ in range(3):
            one_more = game.call("GET", "/", None, who(sent), "proxy", quiet=True)
            assert one_more.status == 0, "the 129th is served"
        assert game.framework("GET", "/internal/health")[0] == 200
        other = new_team()
        game.provision(other)
        game.teardown(other)
        assert game.status(other) is None
        full = game.call("GET", "/", None, who(sent), "proxy", quiet=True)
        assert full.status == 0, "they were taken all the time"
    finally:
        for connection in held:
            connection.close()


@pytest.mark.parametrize(
    "wrong", [{"pids": 71}, {"files": {"proxy-subnets": b""}}, {"files": {"proxy-subnets": b"x"}}]
)
def test_a_container_that_cannot_hold_its_promises_does_not_start(
    image: str, around: Any, wrong: dict[str, Any]
) -> None:
    game = Container(image, around, **wrong)
    game.launch()
    try:
        until(
            lambda: docker("inspect", "--format={{.State.Running}}", game.name) == "false\n",
            10,
            "it runs",
        )
        assert docker("inspect", "--format={{.State.ExitCode}}", game.name) == "1\n"
        assert game.logs().startswith("no start: ")
    finally:
        game.remove()
