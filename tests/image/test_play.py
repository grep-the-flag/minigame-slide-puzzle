"""Whole games: what a team sees, what the framework hears, and what nobody else gets."""

import json
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.image.container import (
    URL,
    Container,
    Surroundings,
    docker,
    loot,
    new_team,
    token,
    until,
    who,
)
from tests.payloads import KEYPAIR, TOKEN, secrets_of

PAGE = ("/", "/app.js", "/texts.js", "/style.css", "/icon.svg")


@pytest.fixture(scope="module")
def keypair(tmp_path_factory: pytest.TempPathFactory) -> dict[str, str]:
    """A real one, as the framework makes them."""
    path = tmp_path_factory.mktemp("key") / "key"
    subprocess.run(
        ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "", "-f", str(path)], check=True
    )
    public = path.with_suffix(".pub").read_text().strip()
    return {"private_key": path.read_text(), "public_key": public}


def test_a_team_plays_wins_and_takes_the_key_along(
    shared: Container, around: Surroundings, keypair: dict[str, str], tmp_path: Path
) -> None:
    sent = new_team()
    sent["rewards"][KEYPAIR]["value"] = keypair
    shared.provision(sent)
    for path in PAGE:
        assert shared.call("GET", path, None, who(sent), "proxy").status == 200
    last = shared.nearly(sent)
    assert around.received(sent) == []
    answer = shared.play(sent, last)
    assert (answer.status, answer.json) == (200, loot(sent))

    found = answer.json["loot"][0]["value"]["private_key"]
    file = tmp_path / "found"
    file.write_text(found)
    file.chmod(0o600)
    said = subprocess.run(["ssh-keygen", "-y", "-f", str(file)], capture_output=True, text=True)
    assert said.returncode == 0, said.stderr
    assert said.stdout.split()[:2] == keypair["public_key"].split()

    until(lambda: around.received(sent), 5, "no report")
    assert shared.play(sent, last).json == loot(sent), "an answer that was lost"
    assert shared.win_again(sent, 1) == loot(sent), "a teammate who had not finished"
    shared.provision(sent)
    assert around.received(sent) == [
        ["POST", URL.split("/")[2], "/api/v1/callback/solved", {"token": token(sent)}]
    ]
    assert shared.status(sent) == {"state": "ready"}


def test_a_team_reaches_nothing_of_another(shared: Container, around: Surroundings) -> None:
    one, other = new_team(), new_team()
    shared.provision(one, other)
    before = [shared.play(other, player=n).content for n in range(2)]
    hidden = secrets_of(one)

    def nothing_of_one() -> None:
        answers = [shared.play(other, player=n).content for n in range(2)]
        assert answers == before
        for path in PAGE:
            answers.append(shared.call("GET", path, None, who(other), "proxy").content)
        answers.append(shared.play(other, {"from": 99, "tiles": [1]}).content)
        crossed = {**who(other), "X-Team-Id": one["team_id"]}
        for method, path in (("GET", "/api/state"), ("GET", "/"), ("POST", "/api/moves")):
            refused = shared.call(method, path, {"from": 0, "tiles": [1]}, crossed, "proxy")
            assert (refused.status, refused.content) == (403, b"")
        text = b"".join(answers).decode()
        assert not any(secret in text for secret in hidden)

    nothing_of_one()
    assert shared.win(one).json == loot(one)
    until(lambda: around.received(one), 5, "no report")
    nothing_of_one()
    assert around.received(other) == []
    assert shared.win(other).json == loot(other)
    assert shared.play(one).json == loot(one), "each has its own"


def test_a_teammate_sees_the_solve_and_the_loot_and_nothing_else(shared: Container) -> None:
    sent = new_team(3)
    shared.provision(sent)
    boards = [shared.play(sent, player=n).json for n in range(3)]
    assert len({str(board["tiles"]) for board in boards}) == 3
    shared.nearly(sent, 0)
    assert shared.play(sent, player=1).json == boards[1]
    said = shared.win(sent, 0).json
    assert set(said) == {"solved", "loot"}
    for player in (1, 2):
        assert shared.play(sent, player=player).json == said == loot(sent)
    names = [value for p in sent["players"] for value in (p["user_id"], p["handle"])]
    assert not any(name in json.dumps(said) for name in names), "not who it was"


@pytest.mark.parametrize("wired", [(), (TOKEN,), (KEYPAIR,)])
def test_an_event_wires_what_it_needs(
    shared: Container, around: Surroundings, wired: tuple[str, ...]
) -> None:
    sent = new_team(1, wired=wired)
    shared.provision(sent)
    assert shared.win(sent).json == loot(sent)
    assert [one["name"] for one in loot(sent)["loot"]] == list(wired)
    until(lambda: around.received(sent), 5, "no report")


def test_a_player_is_who_the_proxy_says_and_nobody_else(shared: Container) -> None:
    """The right headers from anywhere but the proxy's network are worth nothing."""
    sent = new_team()
    shared.provision(sent)
    last = shared.nearly(sent)
    for method, path, moves in (
        *(("GET", path, None) for path in PAGE),
        ("GET", "/api/state", None),
        ("POST", "/api/moves", last),
    ):
        headers = {**who(sent), "Content-Type": "application/json"}
        forged = shared.call(method, path, moves, headers, "elsewhere")
        assert (forged.status, forged.content) == (403, b""), path
        nobody = shared.call(method, path, moves, None, "proxy")
        assert (nobody.status, nobody.content) == (403, b""), path
    assert shared.play(sent).json["solved"] is False
    assert shared.play(sent, last).json["solved"] is True


def test_players_get_no_answer_from_the_lifecycle(shared: Container) -> None:
    sent = new_team()
    shared.provision(sent)
    for method, path in (
        ("POST", "/internal/provision"),
        ("GET", "/internal/status"),
        ("POST", "/internal/teardown"),
    ):
        answer = shared.call(method, path, {"team_id": sent["team_id"]}, who(sent), "proxy")
        assert (answer.status, answer.content) == (401, b"")
    assert shared.status(sent) == {"state": "ready"}


def test_another_games_page_moves_nothing(shared: Container) -> None:
    sent = new_team()
    shared.provision(sent)
    last = shared.nearly(sent)
    before = shared.play(sent).json
    for more in (
        {"Sec-Fetch-Site": "same-site"},
        {"Sec-Fetch-Site": "cross-site"},
        {"Content-Type": "text/plain"},
    ):
        assert shared.play(sent, last, more=more).status == 403
    asked = {**who(sent), "Origin": "https://other.event.test"}
    asked |= {"Access-Control-Request-Method": "POST"}
    preflight = shared.call("OPTIONS", "/api/moves", None, asked, "proxy")
    assert preflight.status == 405
    assert not [name for name, _ in preflight.headers if name.lower().startswith("access-")]
    assert shared.play(sent).json == before


def test_no_secret_is_in_the_log_the_environment_or_a_command_line(
    start: Callable[..., Container], around: Surroundings
) -> None:
    game = start()
    sent = new_team()
    around.answers(sent, 503, 409)
    game.provision(sent)
    game.win(sent)
    until(lambda: "refused" in game.logs(), 10, "no refusal")
    assert game.status(sent) == {"state": "ready", "detail": {"report": "refused", "status": 409}}
    game.teardown(sent)
    command = game.run("cat", "/proc/1/cmdline")
    said = game.logs() + command + docker("inspect", "--format={{json .Config}}", game.name)
    hidden = [*secrets_of(sent), game.credential, *(p["user_id"] for p in sent["players"])]
    assert not any(secret in said for secret in hidden)
    assert game.logs().splitlines() == [
        "serving, 128 connections for players, 8 bodies for a team",
        f"lifecycle /internal/provision team={sent['team_id']} status=202",
        f"lifecycle /internal/status team={sent['team_id']} status=200",
        f"solved team={sent['team_id']}",
        f"report team={sent['team_id']} status=503, sent again",
        f"report team={sent['team_id']} status=409 refused",
        f"lifecycle /internal/status team={sent['team_id']} status=200",
        f"lifecycle /internal/teardown team={sent['team_id']} status=200",
    ]
