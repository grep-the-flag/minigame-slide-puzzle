from pathlib import Path

import pytest

from game.limits import FRAMEWORK, LOOKUPS, WORKERS, LimitUnknown, Pace, limits, process_limit
from tests.unit.fakes import Clock


@pytest.mark.parametrize(
    ("pids", "players", "team"),
    [(256, 128, 8), (4096, 128, 8), (168, 128, 8), (167, 127, 7), (104, 64, 4), (72, 32, 2)],
)
def test_the_connections_follow_from_the_process_limit(pids: int, players: int, team: int) -> None:
    found = limits(pids)
    assert (found.players, found.team) == (players, team)
    # The main thread, a listener for each family, the queue, and what looks for the ingress.
    own = 1 + 2 + WORKERS + LOOKUPS
    assert found.players + FRAMEWORK + own < pids


@pytest.mark.parametrize("pids", [71, 1, 0])
def test_too_few_processes_are_no_start(pids: int) -> None:
    with pytest.raises(LimitUnknown, match="less than 72"):
        limits(pids)


@pytest.mark.parametrize("name", ["pids.max", "pids/pids.max"])
@pytest.mark.parametrize(("said", "expected"), [("256\n", 256), ("72", 72), ("max\n", 256)])
def test_the_limit_is_the_containers_own(
    tmp_path: Path, name: str, said: str, expected: int
) -> None:
    file = tmp_path / "sys/fs/cgroup" / name
    file.parent.mkdir(parents=True)
    file.write_text(said)
    assert process_limit(tmp_path) == expected


def test_a_limit_that_cannot_be_read_is_no_start(tmp_path: Path) -> None:
    with pytest.raises(LimitUnknown, match="nowhere"):
        process_limit(tmp_path)
    file = tmp_path / "sys/fs/cgroup/pids.max"
    file.mkdir(parents=True)
    with pytest.raises(LimitUnknown, match="IsADirectoryError"):
        process_limit(tmp_path)
    file.rmdir()
    file.write_text("many")
    with pytest.raises(LimitUnknown, match="no number"):
        process_limit(tmp_path)


def test_a_player_has_thirty_requests_at_once_and_ten_a_second() -> None:
    clock = Clock()
    pace = Pace(clock)
    assert [pace.take() for _ in range(31)] == [True] * 30 + [False]
    clock.now += 0.1
    assert [pace.take() for _ in range(2)] == [True, False]
    clock.now += 1
    assert [pace.take() for _ in range(11)] == [True] * 10 + [False]
    clock.now += 3600
    assert [pace.take() for _ in range(31)] == [True] * 30 + [False]
