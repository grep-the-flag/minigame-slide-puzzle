import json
import threading
from dataclasses import replace
from pathlib import Path

import pytest

from game.board import GOAL, Board, draw
from game.records import Record, Store
from tests.payloads import body
from tests.unit.fakes import FakeDisk


def record() -> Record:
    sent = body()
    return Record(
        team_id=sent["team_id"],
        handle=sent["team_handle"],
        players=tuple((p["user_id"], p["handle"]) for p in sent["players"]),
        rewards={name: {"value": e["value"]} for name, e in sent["rewards"].items()},
        url=sent["callback"]["url"],
        token=sent["callback"]["token"],
    )


@pytest.fixture
def disk() -> FakeDisk:
    return FakeDisk()


@pytest.fixture
def store(tmp_path: Path, disk: FakeDisk) -> Store:
    (tmp_path / "var/lib/game").mkdir(parents=True)
    return Store(tmp_path, disk)


def test_a_record_comes_back_as_it_was(store: Store, tmp_path: Path) -> None:
    one, other = record(), replace(record(), intent="remove", solve="refused", refusal=409)
    store.save(one)
    store.save(other)
    assert {r.team_id: r for r in Store(tmp_path).load()} == {
        one.team_id: one,
        other.team_id: other,
    }


def test_only_the_game_can_read_what_it_stores(store: Store, tmp_path: Path) -> None:
    one = record()
    store.save(one)
    store.save_board(one.team_id, "user", draw())
    modes = {p.name: p.stat().st_mode & 0o777 for p in (tmp_path / "var/lib/game").rglob("*")}
    assert modes == {
        "teams": 0o700,
        "boards": 0o700,
        one.team_id: 0o700,
        f"{one.team_id}.json": 0o400,
        "user.json": 0o400,
    }


def test_a_record_does_not_show_its_secrets(store: Store) -> None:
    one = record()
    assert one.token not in repr(one)
    assert "PRIVATE KEY" not in repr(one)


def test_what_fails_before_the_rename_has_changed_nothing(store: Store, disk: FakeDisk) -> None:
    one = record()
    store.save(one)
    for step in ("create", "rename"):
        disk.fail = {step}
        with pytest.raises(OSError):
            store.save(replace(one, solve="pending"))
        disk.fail = set()
        assert list(store.load()) == [one]


def test_the_rename_counts_even_if_the_directory_cannot_be_synced(
    store: Store, disk: FakeDisk, capsys: pytest.CaptureFixture[str]
) -> None:
    one = record()
    disk.fail = {"sync"}
    store.save(one)
    assert list(store.load()) == [one]
    assert capsys.readouterr().out == "a change is not known to be on the disk yet: OSError\n"


def test_what_a_write_was_stopped_at_is_cleared(store: Store, tmp_path: Path) -> None:
    one = record()
    left = tmp_path / f"var/lib/game/teams/.{one.team_id}.json.new"
    left.write_text("{")
    left.chmod(0o400)
    store.save(one)
    left.write_text("{")
    assert list(store.load()) == [one]
    assert not left.exists()


@pytest.mark.parametrize("content", ["", "{", "[]", "{}", '{"players": 1}'])
def test_a_record_that_cannot_be_read_stops_the_start(
    store: Store, tmp_path: Path, content: str
) -> None:
    (tmp_path / "var/lib/game/teams/x.json").write_text(content)
    with pytest.raises(ValueError, match=r"^record x\.json: [A-Za-z]+$"):
        list(store.load())


def test_so_does_one_that_the_disk_does_not_give(store: Store, disk: FakeDisk) -> None:
    store.save(record())
    disk.fail = {"read"}
    with pytest.raises(ValueError, match="OSError"):
        list(store.load())


def test_a_deleted_record_is_gone(store: Store) -> None:
    one = record()
    store.save(one)
    store.delete(one.team_id)
    store.delete(one.team_id)
    assert list(store.load()) == []


def test_a_board_comes_back_as_it_was(store: Store) -> None:
    board = Board(draw().tiles, 17)
    store.save_board("team", "user", board)
    assert store.board("team", "user") == board
    assert store.board("team", "other") is None
    assert store.board("other", "user") is None


@pytest.mark.parametrize(
    "content",
    [
        "",
        "{",
        "[]",
        "{}",
        json.dumps({"tiles": [2, 1, *range(3, 16), 0], "moves": 0}),
        json.dumps({"tiles": GOAL, "moves": -1}),
        json.dumps({"tiles": [1], "moves": 0}),
    ],
)
def test_a_file_that_holds_no_position_is_no_board(
    store: Store, tmp_path: Path, content: str, capsys: pytest.CaptureFixture[str]
) -> None:
    directory = tmp_path / "var/lib/game/boards/team"
    directory.mkdir()
    (directory / "user.json").write_text(content)
    assert store.board("team", "user") is None
    assert "drawn anew" in capsys.readouterr().out


def test_a_board_that_cannot_be_read_now_is_not_gone(store: Store, disk: FakeDisk) -> None:
    board = draw()
    store.save_board("team", "user", board)
    disk.fail = {"read"}
    with pytest.raises(OSError):
        store.board("team", "user")
    disk.fail = set()
    assert store.board("team", "user") == board


def test_the_boards_of_one_team_are_deleted(store: Store, tmp_path: Path) -> None:
    for team in ("one", "other"):
        store.save_board(team, "user", draw())
    store.delete_boards("one")
    store.delete_boards("one")
    assert [p.name for p in (tmp_path / "var/lib/game/boards").iterdir()] == ["other"]


def test_asking_at_the_same_moment_is_no_fault(store: Store) -> None:
    said = list[bool]()
    together = threading.Barrier(8)

    def ask() -> None:
        together.wait()
        said.extend(store.writable() for _ in range(50))

    threads = [threading.Thread(target=ask) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert said == [True] * 400


def test_whether_the_state_can_be_written(store: Store, disk: FakeDisk) -> None:
    assert store.writable()
    assert store.writable()
    disk.fail = {"create"}
    assert not store.writable()
