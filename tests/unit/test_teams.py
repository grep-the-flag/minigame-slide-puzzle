import copy
import json
import threading
from pathlib import Path
from typing import Any

import pytest

from game import payload
from game.board import MINIMUM, Board, Illegal, distance, draw, solvable
from game.payload import Invalid
from game.teams import Stranger, Unfinished
from tests.payloads import KEYPAIR, TOKEN, body, secrets_of
from tests.unit.fakes import LAST, Game, Stopped, loot

Sent = dict[str, Any]


@pytest.fixture
def game(tmp_path: Path) -> Game:
    return Game(tmp_path)


def legal(board: Sent) -> int:
    """A tile next to the gap."""
    gap = board["tiles"].index(0)
    return board["tiles"][gap - 4 if gap >= 4 else gap + 4]


def team_files(sent: Sent) -> dict[str, int]:
    boards = {f"boards/{sent['team_id']}/{p['user_id']}.json": 0o400 for p in sent["players"]}
    return {f"teams/{sent['team_id']}.json": 0o400, **boards}


# --- provision, status, teardown -----------------------------------------------------------------


@pytest.mark.parametrize("wired", [(), (KEYPAIR,), (TOKEN,), (KEYPAIR, TOKEN)])
def test_a_team_is_provisioned_plays_wins_and_is_removed(
    game: Game, wired: tuple[str, ...]
) -> None:
    sent = body(wired=wired)
    game.provision(sent)
    assert game.state(sent) == "ready"
    assert game.files() == team_files(sent)
    assert game.win(sent) == loot(sent)
    game.turn()
    assert game.framework.got == [(sent["callback"]["url"], sent["callback"]["token"])]
    game.teams.teardown(sent["team_id"])
    assert game.state(sent) is None
    assert game.files() == {}


def test_every_player_has_a_board_of_their_own(game: Game) -> None:
    sent = body(players=5)
    game.provision(sent)
    boards = [game.see(sent, n) for n in range(5)]
    assert len({tuple(board["tiles"]) for board in boards}) == 5
    for board in boards:
        assert board == {"solved": False, "tiles": board["tiles"], "moves": 0}
        assert solvable(board["tiles"])
        assert distance(board["tiles"]) >= MINIMUM


def test_a_repeated_provision_changes_nothing(game: Game) -> None:
    sent = body()
    game.provision(sent)
    board = game.see(sent)
    game.seat(sent).moves(0, (legal(board),))
    board = game.see(sent)
    assert board["moves"] == 1
    before = game.files()
    for _ in range(3):
        game.provision(copy.deepcopy(sent))
    assert game.see(sent) == board
    assert game.files() == before
    assert game.framework.got == []


def test_a_repeated_provision_writes_what_is_missing(game: Game) -> None:
    """A file that was lost while the server ran. The game has the position still."""
    sent = body(players=3)
    game.provision(sent)
    for player in range(3):
        game.seat(sent, player).moves(0, (legal(game.see(sent, player)),))
    positions = [game.see(sent, n) for n in range(3)]
    directory = game.root / "var/lib/game/boards" / sent["team_id"]
    kept = directory / f"{sent['players'][2]['user_id']}.json"
    before = kept.stat().st_ino
    for player in sent["players"][:2]:
        (directory / f"{player['user_id']}.json").unlink()
    game.provision(sent)
    assert game.files() == team_files(sent)
    assert kept.stat().st_ino == before, "what is there is left alone"
    game.start()
    assert [game.see(sent, n) for n in range(3)] == positions


def test_a_missing_file_that_cannot_be_written_is_owed(game: Game) -> None:
    """The team plays on meanwhile."""
    sent = body()
    game.provision(sent)
    position = game.see(sent)
    user = sent["players"][0]["user_id"]
    (game.root / "var/lib/game/boards" / sent["team_id"] / f"{user}.json").unlink()
    game.disk.fail = {f"create:{user}"}
    with pytest.raises(Unfinished, match="boards"):
        game.provision(sent)
    assert detail(game, sent) == {"step": "boards"}
    assert game.see(sent) == position
    game.disk.fail = set()
    game.turn(60)
    assert game.state(sent) == "ready"
    assert game.files() == team_files(sent)


def test_the_payload_in_hand_counts(game: Game) -> None:
    """The vault hands out the same values again; should it not, the last ones are right."""
    sent = body()
    game.provision(sent)
    board = game.see(sent)
    later = copy.deepcopy(sent)
    later["rewards"] = body(wired=(TOKEN,))["rewards"]
    later["callback"]["url"] = "http://callback.other.test/x"
    game.provision(later)
    assert game.see(sent) == board
    game.start()
    assert game.win(later) == loot(later)
    game.turn()
    assert game.framework.got == [("http://callback.other.test/x", sent["callback"]["token"])]


def test_removing_twice_or_nobody_is_fine(game: Game) -> None:
    sent = body()
    game.teams.teardown(sent["team_id"])
    game.provision(sent)
    game.teams.teardown(sent["team_id"])
    game.teams.teardown(sent["team_id"])
    assert game.teams.all() == []


def test_a_team_without_players_comes_and_goes(game: Game) -> None:
    sent = body(players=0)
    game.provision(sent)
    assert game.state(sent) == "ready"
    game.teams.teardown(sent["team_id"])
    assert game.files() == {}


def test_a_removed_teams_secrets_go_with_the_first_write(game: Game) -> None:
    sent = body()
    game.provision(sent)
    game.disk.fail = {"clear"}
    with pytest.raises(Unfinished):
        game.teams.teardown(sent["team_id"])
    said = (game.root / f"var/lib/game/teams/{sent['team_id']}.json").read_text()
    assert json.loads(said)["intent"] == "remove"
    assert not any(secret in said for secret in secrets_of(sent))


# --- the roster ----------------------------------------------------------------------------------


def altered(sent: Sent, how: str) -> Sent:
    other = copy.deepcopy(sent)
    match how:
        case "another user":
            other["players"][0]["user_id"] = body()["players"][0]["user_id"]
        case "another player handle":
            other["players"][0]["handle"] = "p-other"
        case "handles exchanged":
            one, two = other["players"]
            one["handle"], two["handle"] = two["handle"], one["handle"]
        case "another team handle":
            other["team_handle"] = "team-other"
        case "nobody":
            other["players"] = []
        case "one more":
            other["players"].append(body()["players"][0])
        case _:
            raise AssertionError(how)
    return other


@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.parametrize(
    "how",
    [
        "another user",
        "another player handle",
        "handles exchanged",
        "another team handle",
        "nobody",
        "one more",
    ],
)
def test_another_roster_is_refused_and_touches_nothing(game: Game, how: str, restart: bool) -> None:
    sent = body()
    game.provision(sent)
    board = game.see(sent)
    if restart:
        game.start()
    other = altered(sent, how)
    for token in (sent["callback"]["token"], "another"):
        other["callback"]["token"] = token
        with pytest.raises(Invalid, match="players"):
            game.provision(other)
    assert game.see(sent) == board


@pytest.mark.parametrize("restart", [False, True])
def test_the_order_of_the_roster_does_not_count(game: Game, restart: bool) -> None:
    sent = body(players=4)
    game.provision(sent)
    board = game.see(sent)
    if restart:
        game.start()
    sent["players"].reverse()
    game.provision(sent)
    assert game.see(sent, 3) == board


@pytest.mark.parametrize("finished", [True, False])
def test_a_removed_team_binds_no_later_roster(game: Game, finished: bool) -> None:
    sent = body()
    game.provision(sent)
    if not finished:
        game.disk.fail = {"clear"}
        with pytest.raises(Unfinished):
            game.teams.teardown(sent["team_id"])
        assert game.state(sent) == "error"
        game.disk.fail = set()
    else:
        game.teams.teardown(sent["team_id"])
    other = altered(sent, "another user")
    game.provision(other)
    assert game.state(other) == "ready"
    assert game.files() == team_files(other)
    stored = game.stored()
    game.turn(300)
    assert game.stored() == stored, "the removal that was still owed is not made up for"


# --- who sees what -------------------------------------------------------------------------------


def test_a_seat_is_for_a_player_of_a_team_that_is_ready(game: Game) -> None:
    sent, other = body(), body()
    with pytest.raises(Stranger):
        game.seat(sent)
    game.provision(sent)
    game.provision(other)
    with pytest.raises(Stranger, match="roster"):
        game.teams.seat(sent["team_id"], other["players"][0]["user_id"])
    game.disk.fail = {"clear"}
    with pytest.raises(Unfinished):
        game.teams.teardown(sent["team_id"])
    with pytest.raises(Stranger, match="not ready"):
        game.seat(sent)


def test_a_seat_taken_before_the_team_was_removed_reaches_nothing(game: Game) -> None:
    sent = body()
    game.provision(sent)
    game.win(sent)
    seat = game.seat(sent)
    game.teams.teardown(sent["team_id"])
    for work in (seat.state, lambda: seat.moves(0, (1,)), seat.pace, seat.take_body):
        with pytest.raises(Stranger):
            work()


def test_nothing_of_a_solve_reaches_another_team(game: Game) -> None:
    one, other = body(), body()
    game.provision(one)
    game.provision(other)
    before = [game.see(other, n) for n in range(2)]
    game.win(one)
    game.turn()
    assert [game.see(other, n) for n in range(2)] == before
    assert game.win(other) == loot(other)
    assert game.see(one) == loot(one), "the first keeps its own"
    assert game.see(one, 1) == loot(one), "and so does who did not finish"


def test_a_teammates_board_is_nowhere(game: Game) -> None:
    sent = body()
    game.provision(sent)
    mine = game.see(sent, 0)
    for _ in range(3):
        theirs = game.see(sent, 1)
        game.seat(sent, 1).moves(theirs["moves"], (legal(theirs),))
    assert game.see(sent, 0) == mine
    assert set(mine) == {"solved", "tiles", "moves"}


# --- moves and the solve -------------------------------------------------------------------------


def test_moves_are_made_on_the_servers_board(game: Game) -> None:
    sent = body()
    game.provision(sent)
    board = game.see(sent)
    tile = legal(board)
    (status, answer), won = game.seat(sent).moves(0, (tile, tile, tile))
    assert (status, won, answer["moves"]) == (200, False, 3)
    game.start()
    assert game.see(sent) == answer


def test_a_request_that_does_not_fit_gets_the_board_and_changes_nothing(game: Game) -> None:
    sent = body()
    game.provision(sent)
    board = game.see(sent)
    for start in (1, 7):
        assert game.seat(sent).moves(start, (legal(board),)) == ((409, board), False)
    (_, after), _ = game.seat(sent).moves(0, (legal(board),))
    assert game.seat(sent).moves(0, (legal(board),)) == ((409, after), False)
    with pytest.raises(Illegal):
        game.seat(sent).moves(1, (legal(after), 0))
    assert game.see(sent) == after


def test_no_answer_before_the_solve_holds_a_reward(game: Game) -> None:
    sent = body()
    game.provision(sent)
    game.put(sent, board=Board(LAST.tiles, 0))
    said = [game.see(sent), game.seat(sent).moves(0, (11,)), game.seat(sent).moves(0, (11,))]
    team = game.teams.status(sent["team_id"])
    assert team is not None
    said.append((team.state, team.detail))
    assert not any(secret in str(said) for secret in secrets_of(sent))


def test_a_team_that_has_solved_gets_one_answer_to_everything(game: Game) -> None:
    sent = body()
    game.provision(sent)
    game.win(sent)
    for player in (0, 1):
        assert game.see(sent, player) == loot(sent)
        for start, tiles in ((LAST.moves, (15,)), (0, (1,)), (99, (0,))):
            assert game.seat(sent, player).moves(start, tiles) == ((200, loot(sent)), False)
    game.turn(300)
    assert len(game.framework.got) == 1


def test_two_winners_at_the_same_moment_are_one_solve(game: Game) -> None:
    sent = body()
    game.provision(sent)
    for player in (0, 1):
        game.put(sent, player)
    seats = [game.seat(sent, player) for player in (0, 1)]
    ready, won = threading.Barrier(2), list[bool]()

    def finish(seat: Any) -> None:
        ready.wait()
        (status, answer), has_won = seat.moves(LAST.moves, (15,))
        assert (status, answer) == (200, loot(sent))
        won.append(has_won)
        if has_won:
            game.teams.solved(seat.team)

    threads = [threading.Thread(target=finish, args=(seat,)) for seat in seats]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    game.turn(300)
    assert len(game.framework.got) == 1
    assert sorted(won) == [False, True]


def test_who_finishes_second_reports_nothing(game: Game) -> None:
    """Both were one move before the end when the first one won, and the report was taken."""
    sent = body()
    game.provision(sent)
    game.put(sent, 1)
    second = game.seat(sent, 1)
    game.win(sent, 0)
    game.turn()
    (status, answer), won = second.moves(LAST.moves, (15,))
    if won:
        game.teams.solved(second.team)
    game.turn(300)
    assert len(game.framework.got) == 1
    assert (status, answer, won) == (200, loot(sent), False)


@pytest.mark.parametrize("step", ["create", "rename"])
def test_a_solve_that_cannot_be_stored_has_not_happened(game: Game, step: str) -> None:
    sent = body()
    game.provision(sent)
    game.put(sent)
    game.disk.fail = {f"{step}:teams"}
    with pytest.raises(Unfinished):
        game.seat(sent).moves(LAST.moves, (15,))
    game.disk.fail = set()
    board = {"solved": False, "tiles": LAST.tiles, "moves": LAST.moves}
    assert game.see(sent) == board
    game.start()
    game.turn(300)
    assert game.see(sent) == board
    assert game.framework.got == []
    (status, answer), won = game.seat(sent).moves(LAST.moves, (15,))
    assert (status, answer, won) == (200, loot(sent), True)


def test_a_solve_counts_once_it_is_renamed(game: Game) -> None:
    sent = body()
    game.provision(sent)
    game.disk.fail = {"sync"}
    assert game.win(sent) == loot(sent)
    game.disk.fail = set()
    game.start()
    assert game.see(sent) == loot(sent)
    assert game.seat(sent).moves(LAST.moves, (15,)) == ((200, loot(sent)), False)
    game.turn()
    assert len(game.framework.got) == 1


def test_a_move_that_cannot_be_stored_has_not_happened(game: Game) -> None:
    sent = body()
    game.provision(sent)
    board = game.see(sent)
    game.disk.fail = {"create:boards"}
    with pytest.raises(Unfinished):
        game.seat(sent).moves(0, (legal(board),))
    game.disk.fail = set()
    assert game.see(sent) == board
    game.start()
    assert game.see(sent) == board


# --- the report ----------------------------------------------------------------------------------


def detail(game: Game, sent: Sent) -> Sent:
    team = game.teams.status(sent["team_id"])
    assert team is not None
    return team.detail


def test_nothing_is_reported_before_the_answer_is_out(game: Game) -> None:
    sent = body()
    game.provision(sent)
    game.put(sent)
    game.seat(sent).moves(LAST.moves, (15,))
    game.turn(300)
    assert game.framework.got == []
    team = game.teams.status(sent["team_id"])
    assert team is not None
    game.teams.solved(team)
    game.turn()
    assert len(game.framework.got) == 1


def test_nor_by_something_else_the_team_was_owed(game: Game) -> None:
    """A repair that failed is still in the queue when the team, repaired by now, wins."""
    sent = body()
    game.disk.fail = {"create:boards"}
    with pytest.raises(Unfinished):
        game.provision(sent)
    game.disk.fail = set()
    game.provision(sent)
    game.put(sent)
    game.seat(sent).moves(LAST.moves, (15,))
    game.turn(300)
    assert game.framework.got == [], "the answer is not out yet"
    team = game.teams.status(sent["team_id"])
    assert team is not None
    game.teams.solved(team)
    game.turn(300)
    assert len(game.framework.got) == 1


def test_nor_after_a_restart_that_could_not_complete_the_team(game: Game) -> None:
    """Nobody had won when the server ended, so there is no answer that could have been lost."""
    sent = body()
    game.provision(sent)
    game.disk.fail = {f"read:{sent['players'][0]['user_id']}"}
    game.start()
    assert game.state(sent) == "error"
    game.disk.fail = set()
    game.provision(sent)
    game.put(sent)
    game.seat(sent).moves(LAST.moves, (15,))
    game.turn(300)
    assert game.framework.got == [], "the answer is not out yet"
    team = game.teams.status(sent["team_id"])
    assert team is not None
    game.teams.solved(team)
    game.turn(300)
    assert len(game.framework.got) == 1


@pytest.mark.parametrize("answer", [500, 503, 302, 100, None])
def test_what_is_not_delivered_is_sent_again_and_again(
    tmp_path: Path, answer: int | None, capsys: pytest.CaptureFixture[str]
) -> None:
    game = Game(tmp_path, answer)
    sent = body()
    game.provision(sent)
    game.win(sent)
    game.turn(250)
    assert len(game.framework.got) == 10, "at 0, 1, 3, 7, 15, 31, 63, 123, 183 and 243 s"
    game.framework.answers = [200]
    game.turn(60)
    game.turn(300)
    assert len(game.framework.got) == 11
    assert len(set(game.framework.got)) == 1
    said = [line for line in capsys.readouterr().out.splitlines() if line.startswith("report")]
    assert said == [
        f"report team={sent['team_id']} status={answer or '-'}, sent again",
        f"report team={sent['team_id']} status=200 reported",
    ]


@pytest.mark.parametrize("restart", [False, True])
def test_a_refusal_is_final_and_says_so(tmp_path: Path, restart: bool) -> None:
    game = Game(tmp_path, 503, 409, 200)
    sent = body()
    game.provision(sent)
    game.win(sent)
    game.turn(5)
    if restart:
        game.start()
    game.turn(300)
    assert len(game.framework.got) == 2
    assert game.state(sent) == "ready"
    assert detail(game, sent) == {"report": "refused", "status": 409}
    assert game.see(sent) == loot(sent)


def test_a_report_that_is_pending_survives_a_restart(tmp_path: Path) -> None:
    game = Game(tmp_path, None)
    sent = body()
    game.provision(sent)
    game.win(sent)
    game.turn(2)
    game.start()
    game.framework.answers = [200]
    game.framework.got.clear()
    game.turn()
    assert game.framework.got == [(sent["callback"]["url"], sent["callback"]["token"])]
    game.start()
    game.turn(300)
    assert len(game.framework.got) == 1


@pytest.mark.parametrize(("answer", "solve"), [(200, "reported"), (409, "refused")])
def test_a_result_that_cannot_be_stored_holds_all_the_same(
    tmp_path: Path, answer: int, solve: str
) -> None:
    game = Game(tmp_path, answer)
    sent = body()
    game.provision(sent)
    game.win(sent)
    game.disk.fail = {"create:teams"}
    game.turn(20)
    assert len(game.framework.got) == 1, "nothing is sent again"
    expected = {"report": "refused", "status": 409} if answer == 409 else {}
    assert detail(game, sent) == expected
    assert next(iter(game.store.load())).solve == "pending"
    game.disk.fail = set()
    game.turn(20)
    assert next(iter(game.store.load())).solve == solve
    game.start()
    game.turn(300)
    assert len(game.framework.got) == 1
    assert detail(game, sent) == expected


@pytest.mark.parametrize("answer", [200, 409])
def test_a_result_that_was_lost_is_asked_for_once_more(tmp_path: Path, answer: int) -> None:
    game = Game(tmp_path, answer)
    sent = body()
    game.provision(sent)
    game.win(sent)
    game.disk.stop_before = game.disk.steps + 1
    with pytest.raises(Stopped):
        game.turn()
    assert len(game.framework.got) == 1
    game.start()
    game.turn(300)
    assert len(game.framework.got) == 2


def test_a_result_that_comes_too_late_is_nobodys(tmp_path: Path) -> None:
    """The team was removed and provisioned again while its report was on the wire."""
    game = Game(tmp_path)
    sent = body()
    game.provision(sent)
    again = copy.deepcopy(sent)
    again["callback"]["token"] = "another"

    def meanwhile(url: str, token: str) -> int:
        game.framework.got.append((url, token))
        game.teams.teardown(sent["team_id"])
        game.provision(again)
        return 409

    game.teams._send = meanwhile  # type: ignore[reportPrivateUsage]
    game.win(sent)
    game.turn(300)
    assert len(game.framework.got) == 1
    assert detail(game, sent) == {}
    record = next(iter(game.store.load()))
    assert (record.solve, record.token) == ("none", "another")
    assert game.see(sent)["solved"] is False


@pytest.mark.parametrize(
    ("answer", "solve"), [(200, "reported"), (409, "refused"), (503, "pending")]
)
def test_a_repair_while_the_report_is_on_the_wire_changes_nothing(
    tmp_path: Path, answer: int, solve: str
) -> None:
    game = Game(tmp_path)
    sent = body()
    game.provision(sent)

    def meanwhile(url: str, token: str) -> int:
        game.framework.got.append((url, token))
        game.provision(sent)
        return answer

    game.teams._send = meanwhile  # type: ignore[reportPrivateUsage]
    game.win(sent)
    game.turn()
    assert len(game.framework.got) == 1
    game.start()
    assert next(iter(game.store.load())).solve == solve
    assert game.see(sent) == loot(sent)


@pytest.mark.parametrize("answer", [200, 409, 503])
def test_another_attempt_while_the_report_is_on_the_wire_is_untouched(
    tmp_path: Path, answer: int
) -> None:
    game = Game(tmp_path)
    sent = body()
    game.provision(sent)
    again = copy.deepcopy(sent)
    again["callback"]["token"] = "another"

    def meanwhile(url: str, token: str) -> int:
        game.framework.got.append((url, token))
        game.provision(again)
        return answer

    game.teams._send = meanwhile  # type: ignore[reportPrivateUsage]
    game.win(sent)
    game.turn()
    stored, board = game.stored(), game.see(sent)
    game.turn(300)
    assert len(game.framework.got) == 1
    assert game.stored() == stored
    game.start()
    assert next(iter(game.store.load())).solve == "none"
    assert game.see(sent)["tiles"] == board["tiles"]
    assert (board["solved"], board["moves"]) == (False, 0)


# --- attempts ------------------------------------------------------------------------------------


def bring_to(game: Game, sent: Sent, solve: str) -> None:
    game.provision(sent)
    if solve != "none":
        game.framework.answers = [{"pending": 503, "reported": 200, "refused": 409}[solve]]
        game.win(sent)
        game.turn()
    assert next(iter(game.store.load())).solve == solve


SOLVES = ["none", "pending", "reported", "refused"]


@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.parametrize("solve", SOLVES)
def test_the_same_token_repairs_the_same_attempt(game: Game, solve: str, restart: bool) -> None:
    sent = body()
    bring_to(game, sent, solve)
    before, files = game.see(sent), game.files()
    if restart:
        game.start()
    game.provision(sent)
    assert game.see(sent) == before
    assert game.files() == files
    assert next(iter(game.store.load())).solve == solve
    game.framework.answers = [200]
    game.framework.got.clear()
    game.turn(300)
    assert len(game.framework.got) == (1 if solve == "pending" else 0)


@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.parametrize("solve", SOLVES)
def test_another_token_starts_another_attempt(game: Game, solve: str, restart: bool) -> None:
    sent = body()
    bring_to(game, sent, solve)
    before = game.see(sent)
    if restart:
        game.start()
    again = copy.deepcopy(sent)
    again["callback"]["token"] = "another"
    game.provision(again)
    after, stored = game.see(sent), game.stored()
    game.framework.answers = [200]
    game.framework.got.clear()
    game.turn(300)
    assert game.framework.got == [], "the old report is dropped"
    assert game.stored() == stored, "and what was owed to the old attempt touches nothing"
    game.start()
    assert game.see(sent)["tiles"] == after["tiles"]
    assert after["solved"] is False
    assert after["moves"] == 0
    assert after != before
    assert detail(game, sent) == {}
    game.win(again)
    game.turn()
    assert game.framework.got == [(sent["callback"]["url"], "another")]


# --- what stops and what fails -------------------------------------------------------------------


def provision(game: Game, sent: Sent) -> None:
    game.provision(sent)


def teardown(game: Game, sent: Sent) -> None:
    game.teams.teardown(sent["team_id"])


def steps_of(tmp_path: Path, prepare: Any, work: Any) -> int:
    """How many steps the work takes."""
    game, sent = Game(tmp_path / "count"), body()
    prepare(game, sent)
    before = game.disk.steps
    work(game, sent)
    return game.disk.steps - before


def stopped_everywhere(tmp_path: Path, prepare: Any, work: Any) -> Any:
    """The work, ended before and after each of its steps, then started again."""
    for step in range(1, steps_of(tmp_path, prepare, work) + 1):
        for where in ("stop_before", "stop_after"):
            game, sent = Game(tmp_path / f"{where}-{step}"), body()
            prepare(game, sent)
            boards = [copy.deepcopy(game.see(sent, n)) for n in range(2)] if game.files() else []
            setattr(game.disk, where, game.disk.steps + step)
            with pytest.raises(Stopped):
                work(game, sent)
            game.start()
            yield game, sent, boards


def nothing(game: Game, sent: Sent) -> None:
    return


def test_a_provision_stopped_anywhere_is_completed_by_the_start(tmp_path: Path) -> None:
    completed = 0
    for game, sent, _ in stopped_everywhere(tmp_path, nothing, provision):
        if game.state(sent) is None:  # before the record was there: the framework asks again
            assert game.files() == {}
            game.provision(sent)
        else:
            completed += 1
        assert game.state(sent) == "ready"
        assert {f: m for f, m in game.files().items() if ".new" not in f} == team_files(sent)
    assert completed >= 8


def test_a_teardown_stopped_anywhere_leaves_the_team_whole_or_gone(tmp_path: Path) -> None:
    gone = 0
    for game, sent, boards in stopped_everywhere(tmp_path, provision, teardown):
        if next(game.store.load(), None) is None:
            gone += 1
        else:
            assert game.state(sent) == "ready", "nothing is left half removed"
        if game.state(sent) is None:
            assert game.files() == {}
        else:  # before the intent was there
            assert [game.see(sent, n) for n in range(2)] == boards
        game.teams.teardown(sent["team_id"])
        assert game.files() == {}
    assert gone >= 8


def test_a_new_attempt_stopped_anywhere_is_never_the_old_one_again(tmp_path: Path) -> None:
    def solved(game: Game, sent: Sent) -> None:
        bring_to(game, sent, "pending")

    def again(game: Game, sent: Sent) -> None:
        other = copy.deepcopy(sent)
        other["callback"]["token"] = "another"
        game.provision(other)

    for game, sent, _ in stopped_everywhere(tmp_path, solved, again):
        again(game, sent)
        assert game.see(sent)["solved"] is False
        game.framework.got.clear()
        game.turn(300)
        assert game.framework.got == []


def test_a_winning_move_stopped_anywhere_is_a_solve_or_none(tmp_path: Path) -> None:
    def ready(game: Game, sent: Sent) -> None:
        game.provision(sent)
        game.put(sent)

    def finish(game: Game, sent: Sent) -> None:
        game.seat(sent).moves(LAST.moves, (15,))

    solves = 0
    for game, sent, boards in stopped_everywhere(tmp_path, ready, finish):
        seen = game.see(sent)
        game.turn(300)
        if seen["solved"]:
            solves += 1
            assert seen == loot(sent)
            assert len(game.framework.got) == 1
        else:
            assert seen == boards[0]
            assert game.framework.got == []
    assert solves >= 2


def test_a_repair_stopped_anywhere_leaves_the_team_playing(tmp_path: Path) -> None:
    def playing(game: Game, sent: Sent) -> None:
        game.provision(sent)
        game.seat(sent).moves(0, (legal(game.see(sent)),))

    def repair(game: Game, sent: Sent) -> None:
        later = copy.deepcopy(sent)
        later["callback"]["url"] = "http://callback.other.test/x"
        game.provision(later)

    stops = 0
    for game, sent, boards in stopped_everywhere(tmp_path, playing, repair):
        stops += 1
        assert game.state(sent) == "ready", "without another provision"
        assert [game.see(sent, n) for n in range(2)] == boards
    assert stops >= 8


@pytest.mark.parametrize("step", ["create", "rename"])
def test_a_first_write_that_fails_leaves_nothing(game: Game, step: str) -> None:
    sent = body()
    game.disk.fail = {f"{step}:teams"}
    with pytest.raises(Unfinished, match="record"):
        game.provision(sent)
    assert game.state(sent) is None
    game.disk.fail = set()
    game.turn(300)
    game.start()
    assert game.state(sent) is None
    game.provision(sent)
    assert game.state(sent) == "ready"


def test_an_intent_that_cannot_be_stored_leaves_the_team_playing(game: Game) -> None:
    sent = body()
    game.provision(sent)
    board = game.see(sent)
    game.disk.fail = {"create:teams"}
    with pytest.raises(Unfinished, match="record"):
        game.teams.teardown(sent["team_id"])
    assert game.state(sent) == "ready"
    assert game.see(sent) == board
    game.disk.fail = set()
    game.turn(300)
    game.start()
    assert game.see(sent) == board, "nobody took the removal up: the framework asks again"
    game.teams.teardown(sent["team_id"])
    assert game.files() == {}


def test_a_provision_that_failed_is_completed_without_being_asked(game: Game) -> None:
    sent = body()
    game.disk.fail = {f"create:{sent['players'][1]['user_id']}"}
    with pytest.raises(Unfinished, match="boards"):
        game.provision(sent)
    assert game.state(sent) == "error"
    assert detail(game, sent) == {"step": "boards"}
    with pytest.raises(Stranger):
        game.seat(sent)
    game.turn(10)
    assert game.state(sent) == "error"
    game.disk.fail = set()
    game.turn(60)
    assert game.state(sent) == "ready"
    assert detail(game, sent) == {}
    assert game.files() == team_files(sent)


def test_one_team_that_cannot_be_completed_at_the_start_stops_nobody_else(game: Game) -> None:
    one, other = body(), body()
    for sent in (one, other):
        game.provision(sent)
        game.seat(sent).moves(0, (legal(game.see(sent)),))
    boards = [game.see(one), game.see(other)]
    game.disk.fail = {f"read:{one['players'][0]['user_id']}"}
    game.start()
    assert (game.state(one), game.state(other)) == ("error", "ready")
    assert game.see(other) == boards[1]
    game.turn(10)
    assert game.state(one) == "error"
    game.disk.fail = set()
    game.turn(60)
    assert game.state(one) == "ready", "no provision, no restart"
    assert game.see(one) == boards[0], "a board that could not be read was never replaced"


def test_a_team_that_solved_needs_no_boards_to_start(tmp_path: Path) -> None:
    game = Game(tmp_path, None)
    sent = body()
    game.provision(sent)
    game.win(sent)
    game.disk.fail = {"read:boards"}
    game.start()
    assert game.see(sent) == loot(sent)
    game.framework.answers = [200]
    game.turn(60)
    assert next(iter(game.store.load())).solve == "reported"


def test_a_completion_that_fails_holds_back_no_report(tmp_path: Path) -> None:
    """A removal in between ends whatever was still owed."""
    game = Game(tmp_path)
    sent = body()
    game.disk.fail = {"create:boards"}
    with pytest.raises(Unfinished):
        game.provision(sent)
    game.disk.fail = set()
    game.teams.teardown(sent["team_id"])
    game.turn(300)
    assert game.state(sent) is None
    assert game.files() == {}


def test_boards_that_cannot_be_looked_at_are_not_taken_for_gone(game: Game) -> None:
    sent = body()
    game.provision(sent)
    game.disk.fail = {"list"}
    with pytest.raises(Unfinished, match="remove"):
        game.teams.teardown(sent["team_id"])
    assert game.state(sent) == "error"
    assert next(iter(game.store.load())).intent == "remove"
    game.disk.fail = set()
    game.turn(60)
    assert game.state(sent) is None
    assert list((game.root / "var/lib/game/boards").iterdir()) == []


@pytest.mark.parametrize("restart", [False, True])
def test_a_removal_that_failed_is_finished_without_being_asked(game: Game, restart: bool) -> None:
    sent = body()
    game.provision(sent)
    game.disk.fail = {"clear"}
    with pytest.raises(Unfinished, match="remove"):
        game.teams.teardown(sent["team_id"])
    assert game.state(sent) == "error"
    assert detail(game, sent) == {"step": "remove"}
    if restart:
        game.start()
        assert game.state(sent) == "error"
    game.disk.fail = set()
    game.turn(60)
    assert game.state(sent) is None
    assert game.files() == {}


def test_boards_that_are_missing_or_broken_are_drawn_anew(game: Game) -> None:
    sent = body(players=3)
    game.provision(sent)
    kept = game.see(sent, 2)
    directory = game.root / "var/lib/game/boards" / sent["team_id"]
    missing, broken = (directory / f"{p['user_id']}.json" for p in sent["players"][:2])
    missing.unlink()
    broken.unlink()
    broken.write_text('{"tiles": [1, 2], "moves": 0}')
    game.start()
    assert game.state(sent) == "ready"
    for player in (0, 1):
        assert solvable(game.see(sent, player)["tiles"])
        assert game.see(sent, player)["moves"] == 0
    assert game.see(sent, 2) == kept
    assert game.files() == team_files(sent)


def test_boards_a_crash_brought_back_are_not_a_new_teams(game: Game) -> None:
    sent = body()
    user = sent["players"][0]["user_id"]
    (game.root / "var/lib/game").mkdir(parents=True, exist_ok=True)
    old = Board(draw().tiles, 99)
    game.store.save_board(sent["team_id"], user, old)
    game.provision(sent)
    assert game.see(sent)["moves"] == 0


# --- limits, health, the log ---------------------------------------------------------------------


def test_a_player_has_two_bodies_in_progress_and_a_team_eight(game: Game) -> None:
    sent, other = body(players=5), body()
    game.provision(sent)
    game.provision(other)
    seats = [game.seat(sent, n) for n in range(5)]
    assert [seats[0].take_body() for _ in range(3)] == [True, True, False]
    assert [seat.take_body() for seat in seats[1:4] for _ in range(2)] == [True] * 6
    assert not seats[4].take_body(), "the team's ninth"
    assert game.seat(other).take_body(), "another team has its own share"
    seats[0].give_body()
    assert seats[4].take_body()


def test_a_players_pace_is_their_own(game: Game) -> None:
    sent = body()
    game.provision(sent)
    assert [game.seat(sent).pace() for _ in range(31)] == [True] * 30 + [False]
    assert game.seat(sent, 1).pace()
    game.clock.now += 0.1
    assert game.seat(sent).pace()


def test_what_is_healthy(game: Game) -> None:
    assert game.teams.healthy()
    game.disk.fail = {"create"}
    assert not game.teams.healthy()


def test_the_log_of_a_whole_game_names_the_team_and_nothing_else(
    game: Game, capsys: pytest.CaptureFixture[str]
) -> None:
    sent = body()
    game.provision(sent)
    game.seat(sent).moves(0, (legal(game.see(sent)),))
    game.win(sent)
    game.turn()
    game.disk.fail = {"clear"}
    with pytest.raises(Unfinished):
        game.teams.teardown(sent["team_id"])
    team = sent["team_id"]
    assert capsys.readouterr().out.splitlines() == [
        f"solved team={team}",
        f"report team={team} status=200 reported",
        f"failed team={team} step=remove OSError",
    ]


def test_a_request_is_shown_without_its_secrets() -> None:
    sent = body()
    shown = repr(payload.provision(sent))
    assert not any(secret in shown for secret in secrets_of(sent))
