"""The server on real sockets. `127.0.0.1` is the proxy's network here, and `::1` is everywhere
else: the framework's management network, or somebody who should not be there."""

import contextlib
import ipaddress
import json
import os
import pwd
import queue
import signal
import socket
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from game import server
from game.limits import FRAMEWORK
from game.server import (
    FILES,
    PLAYER_HEADERS,
    Server,
    StartError,
    give_up_root,
    listen,
    read_files,
    read_subnets,
    read_token,
    start,
)
from tests.payloads import body, secrets_of
from tests.unit.fakes import LAST, Game, loot
from tests.wire import Reply, reply

CREDENTIAL = "management-token-for-the-tests"
GOOD = {"Authorization": f"Bearer {CREDENTIAL}"}
JSON = {"Content-Type": "application/json"}
LIFECYCLE = [
    ("POST", "/internal/provision"),
    ("GET", "/internal/status"),
    ("POST", "/internal/teardown"),
]
PLAYER_ROUTES = [*(("GET", path) for path in FILES), ("GET", "/api/state"), ("POST", "/api/moves")]
PROXY, ELSEWHERE = "127.0.0.1", "::1"
PLAYERS = 12  # connections, in place of 128


@dataclass
class Running:
    game: Game
    http: Server
    port: int
    listeners: list[socket.socket] = field(default_factory=list[socket.socket])

    def connect(self, source: str = PROXY) -> socket.socket:
        return socket.create_connection((source, self.port), timeout=5)

    def raw(self, data: bytes, source: str = PROXY, *, close: bool = False) -> bytes:
        with self.connect(source) as connection:
            connection.sendall(data)
            if close:
                connection.shutdown(socket.SHUT_WR)
            answer = b""
            while chunk := connection.recv(65536):
                answer += chunk
            return answer

    def call(
        self,
        method: str,
        path: str,
        sent: Any = None,
        headers: dict[str, str] | list[tuple[str, str]] | None = None,
        source: str = PROXY,
    ) -> Reply:
        content = b"" if sent is None else json.dumps(sent).encode()
        said = list(headers.items()) if isinstance(headers, dict) else headers or []
        lines = [f"{method} {path} HTTP/1.1", "Host: game", f"Content-Length: {len(content)}"]
        lines += [f"{name}: {value}" for name, value in said]
        return reply(self.raw("\r\n".join([*lines, "", ""]).encode() + content, source))

    def framework(self, method: str, path: str, sent: Any = None) -> tuple[int, Any]:
        answer = self.call(method, path, sent, GOOD, ELSEWHERE)
        return answer.status, answer.json

    def play(self, sent: Any, moves: Any = None, player: int = 0, site: str | None = None) -> Reply:
        headers = who(sent, player) | ({} if site is None else {"Sec-Fetch-Site": site})
        if moves is None:
            return self.call("GET", "/api/state", None, headers)
        return self.call("POST", "/api/moves", moves, {**JSON, **headers})


def who(sent: Any, player: int = 0) -> dict[str, str]:
    return {"X-Team-Id": sent["team_id"], "X-User-Id": sent["players"][player]["user_id"]}


@pytest.fixture
def running(tmp_path: Path) -> Iterator[Running]:
    game = Game(tmp_path)
    files = {path: (f"the file {path}".encode(), kind) for path, (_, kind) in FILES.items()}
    subnets = (ipaddress.ip_network("127.0.0.1/32"),)
    http = Server(game.teams, CREDENTIAL.encode(), subnets, files, PLAYERS, game.clock)
    listeners = [
        socket.create_server((PROXY, 0)),
    ]
    port = listeners[0].getsockname()[1]
    listeners.append(socket.create_server((ELSEWHERE, port), family=socket.AF_INET6))
    http.serve(listeners, queue.SimpleQueue())
    yield Running(game, http, port, listeners)
    for listener in listeners:
        listener.close()


@pytest.fixture
def team(running: Running) -> Any:
    sent = body()
    assert running.framework("POST", "/internal/provision", sent) == (
        202,
        {"state": "provisioning"},
    )
    return sent


# --- the framework's credential ------------------------------------------------------------------


def faults() -> dict[str, list[tuple[str, str]]]:
    return {
        "none": [],
        "identity headers instead": [("X-Team-Id", "1"), ("X-User-Id", "2")],
        "empty": [("Authorization", "")],
        "scheme alone": [("Authorization", "Bearer")],
        "another scheme": [("Authorization", f"Basic {CREDENTIAL}")],
        "scheme in lower case": [("Authorization", f"bearer {CREDENTIAL}")],
        "no scheme": [("Authorization", CREDENTIAL)],
        "wrong": [("Authorization", "Bearer wrong")],
        "shorter": [("Authorization", f"Bearer {CREDENTIAL[:-1]}")],
        "longer": [("Authorization", f"Bearer {CREDENTIAL}x")],
        "two spaces": [("Authorization", f"Bearer  {CREDENTIAL}")],
        "not ascii": [("Authorization", "Bearer é€")],
        "right and wrong": [*GOOD.items(), ("Authorization", "Bearer wrong")],
        "wrong and right": [("Authorization", "Bearer wrong"), *GOOD.items()],
    }


@pytest.mark.parametrize(("method", "path"), LIFECYCLE)
@pytest.mark.parametrize("source", [PROXY, ELSEWHERE])
def test_every_credential_fault_gets_the_same_empty_401(
    running: Running, method: str, path: str, source: str
) -> None:
    answers = {
        name: running.raw(
            "\r\n".join(
                [
                    f"{method} {path} HTTP/1.1",
                    "Content-Length: 0",
                    *(f"{k}: {v}" for k, v in said),
                    "",
                    "",
                ]
            ).encode(),
            source,
        )
        for name, said in faults().items()
    }
    assert set(answers.values()) == {
        b"HTTP/1.0 401 Unauthorized\r\nWWW-Authenticate: Bearer\r\nContent-Length: 0\r\n\r\n"
    }


def test_health_asks_for_no_credential_and_says_nothing_else(running: Running) -> None:
    for source in (PROXY, ELSEWHERE):
        answer = running.call("GET", "/internal/health", source=source)
        assert (answer.status, answer.content) == (200, b'{"status": "ok"}')
    running.game.disk.fail = {"create"}
    answer = running.call("GET", "/internal/health")
    assert (answer.status, answer.content) == (503, b"")


@pytest.mark.parametrize("where", ["teams", "boards"])
def test_health_is_about_every_place_a_provision_writes_to(running: Running, where: str) -> None:
    running.game.disk.fail = {f"create:{where}/"}
    assert running.call("GET", "/internal/health").status == 503
    running.game.disk.fail = set()
    assert running.call("GET", "/internal/health").status == 200
    running.game.start()
    assert running.game.teams.all() == [], "and what it leaves there is no team"


# --- the lifecycle -------------------------------------------------------------------------------


def test_a_team_is_provisioned_seen_and_removed(running: Running) -> None:
    sent = body()
    team = sent["team_id"]
    status = f"/internal/status?team_id={team}"
    assert running.framework("GET", status) == (404, None)
    for _ in range(2):
        answer = running.framework("POST", "/internal/provision", sent)
        assert answer == (202, {"state": "provisioning"})
    assert running.framework("GET", status) == (200, {"team_id": team, "state": "ready"})
    assert running.framework("GET", "/internal/status") == (
        200,
        {"state": "ok", "teams": [{"team_id": team, "state": "ready"}]},
    )
    for _ in range(2):
        answer = running.framework("POST", "/internal/teardown", {"team_id": team})
        assert answer == (200, {"state": "removed"})
    assert running.framework("GET", status) == (404, None)
    assert running.framework("GET", "/internal/status") == (200, {"state": "ok", "teams": []})


def test_an_id_is_echoed_as_it_was_asked_for(running: Running, team: Any) -> None:
    asked = team["team_id"].upper()
    answer = running.framework("GET", f"/internal/status?team_id={asked}")
    assert answer == (200, {"team_id": asked, "state": "ready"})


def test_a_failure_is_a_state_with_the_step_it_stopped_at(running: Running) -> None:
    sent = body()
    running.game.disk.fail = {"create:boards"}
    assert running.framework("POST", "/internal/provision", sent) == (500, {"error": "boards"})
    answer = running.framework("GET", f"/internal/status?team_id={sent['team_id']}")
    expected = {"team_id": sent["team_id"], "state": "error", "detail": {"step": "boards"}}
    assert answer == (200, expected)


def test_a_refused_report_is_in_the_status(running: Running, team: Any) -> None:
    running.game.framework.answers = [409]
    running.game.put(team)
    assert running.play(team, {"from": LAST.moves, "tiles": [15]}).status == 200
    running.game.turn()
    answer = running.framework("GET", f"/internal/status?team_id={team['team_id']}")
    detail = {"report": "refused", "status": 409}
    assert answer == (200, {"team_id": team["team_id"], "state": "ready", "detail": detail})


def test_a_refused_payload_names_the_field_and_touches_nothing(running: Running) -> None:
    sent = body()
    sent["players"][0]["user_id"] = "SECRET"
    status, answer = running.framework("POST", "/internal/provision", sent)
    assert (status, answer) == (400, {"error": "players[].user_id: missing or malformed"})
    assert running.game.files() == {}


@pytest.mark.parametrize("query", ["team_id=", "team_id=x", "team_id=1&team_id=2", "team_id"])
def test_a_status_for_what_is_not_a_uuid_is_refused(running: Running, query: str) -> None:
    assert running.framework("GET", f"/internal/status?{query}")[0] == 400


@pytest.mark.parametrize("sent", [None, [], {}, {"team_id": "x"}, {"team_id": None}])
def test_a_malformed_teardown_is_refused(running: Running, sent: Any) -> None:
    assert running.framework("POST", "/internal/teardown", sent)[0] == 400


def test_the_framework_is_never_known_by_a_players_headers(running: Running, team: Any) -> None:
    other = body()
    headers = {**GOOD, **who(team)}
    assert running.call("POST", "/internal/provision", other, headers, ELSEWHERE).status == 202
    asked = f"/internal/status?team_id={other['team_id']}"
    assert running.call("GET", asked, None, headers, ELSEWHERE).json["team_id"] == other["team_id"]
    assert len(running.call("GET", "/internal/status", None, headers, ELSEWHERE).json["teams"]) == 2
    gone = {"team_id": other["team_id"]}
    assert running.call("POST", "/internal/teardown", gone, headers, ELSEWHERE).status == 200
    assert running.game.state(team) == "ready"


@pytest.mark.parametrize(
    ("method", "path", "status"),
    [
        ("GET", "/internal", 404),
        ("GET", "/internal/", 404),
        ("GET", "/internal/other", 404),
        ("GET", "/internal/health/", 404),
        ("POST", "/internal/health", 405),
        ("GET", "/internal/provision", 405),
        ("POST", "/internal/status", 405),
        ("DELETE", "/internal/teardown", 405),
    ],
)
def test_there_is_nothing_else_under_internal(
    running: Running, method: str, path: str, status: int
) -> None:
    for source in (PROXY, ELSEWHERE):
        answer = running.call(method, path, headers=GOOD, source=source)
        assert (answer.status, answer.content) == (status, b"")


@dataclass
class Framing:
    headers: list[str]
    content: bytes = b""
    close: bool = field(default=False)


FRAMINGS = [
    Framing([]),
    Framing(["Content-Length: x"]),
    Framing(["Content-Length: -1"]),
    Framing(["Content-Length: +2"], b"{}"),
    Framing(["Content-Length: 2", "Content-Length: 2"], b"{}"),
    Framing([f"Content-Length: {1024 * 1024 + 1}"]),
    Framing([f"Content-Length: {'9' * 5000}"]),
    Framing(["Transfer-Encoding: chunked"], b"2\r\n{}\r\n0\r\n\r\n"),
    Framing(["Content-Length: 2", "Transfer-Encoding: chunked"], b"{}"),
    Framing(["Content-Length: 50"], b"{", close=True),
]


@pytest.mark.parametrize("framing", FRAMINGS)
def test_a_body_without_one_honest_length_is_refused(
    running: Running, team: Any, framing: Framing
) -> None:
    player = [f"{name}: {value}" for name, value in {**JSON, **who(team)}.items()]
    for path, said in (
        ("/internal/teardown", [f"Authorization: {GOOD['Authorization']}"]),
        ("/api/moves", player),
    ):
        head = [f"POST {path} HTTP/1.1", *said, *framing.headers, "", ""]
        data = "\r\n".join(head).encode() + framing.content
        assert reply(running.raw(data, close=framing.close)).status == 400


def test_how_large_a_body_may_be(running: Running, team: Any) -> None:
    sent = {"team_id": body()["team_id"], "filler": ""}
    sent["filler"] = "x" * (1024 * 1024 - len(json.dumps(sent)))
    assert len(json.dumps(sent)) == 1024 * 1024
    assert running.framework("POST", "/internal/teardown", sent)[0] == 200
    moves = {"from": 7, "tiles": [1], "filler": ""}
    moves["filler"] = "x" * (1024 - len(json.dumps(moves)))
    assert running.play(team, moves).status == 409
    moves["filler"] += "x"
    assert running.play(team, moves).status == 400


def test_a_call_that_breaks_is_a_500_and_the_server_goes_on(
    running: Running, team: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken(*_: Any) -> None:
        raise RuntimeError("SECRET in an error's text")

    sent = {"team_id": body()["team_id"]}
    with monkeypatch.context() as patch:
        patch.setattr(running.game.teams, "teardown", broken)
        patch.setattr(running.game.teams, "seat", broken)
        assert running.framework("POST", "/internal/teardown", sent) == (500, None)
        answer = running.play(team)
        assert (answer.status, answer.content) == (500, b"")
    assert running.framework("POST", "/internal/teardown", sent)[0] == 200
    assert running.play(team).status == 200
    said = capsys.readouterr()
    assert "RuntimeError" in said.out
    assert "SECRET" not in said.out + said.err


# --- who a player is -----------------------------------------------------------------------------


def test_a_player_gets_the_page_and_a_board(running: Running, team: Any) -> None:
    for path, (_, kind) in FILES.items():
        answer = running.call("GET", path, headers=who(team))
        assert (answer.status, answer.content) == (200, f"the file {path}".encode())
        assert answer.header("Content-Type") == kind
    answer = running.play(team)
    assert (answer.status, answer.header("Content-Type")) == (200, "application/json")
    assert answer.json == {"solved": False, "tiles": answer.json["tiles"], "moves": 0}


@pytest.mark.parametrize(("method", "path"), [*PLAYER_ROUTES, ("GET", "/other"), ("PUT", "/")])
def test_everybody_else_gets_the_same_empty_403(
    running: Running, team: Any, method: str, path: str
) -> None:
    other = body()
    running.framework("POST", "/internal/provision", other)
    unready = body()
    running.game.disk.fail = {"create:boards"}
    running.framework("POST", "/internal/provision", unready)
    running.game.disk.fail = set()
    good, strange = who(team), body()
    moves = {"from": 0, "tiles": [1]}

    def ask(headers: dict[str, str] | list[tuple[str, str]], source: str = PROXY) -> Reply:
        said = list(headers.items()) if isinstance(headers, dict) else headers
        return running.call(method, path, moves, [*JSON.items(), *said], source)

    answers = {
        "from elsewhere": ask(good, ELSEWHERE),
        "no headers": ask({}),
        "the framework's credential": ask(GOOD),
        "no team": ask({"X-User-Id": good["X-User-Id"]}),
        "no user": ask({"X-Team-Id": good["X-Team-Id"]}),
        "two teams": ask([*good.items(), ("X-Team-Id", other["team_id"])]),
        "two users": ask([*good.items(), ("X-User-Id", good["X-User-Id"])]),
        "no uuid": ask({**good, "X-Team-Id": "x"}),
        "a team nobody knows": ask(who(strange)),
        "a team that is not ready": ask(who(unready)),
        "another team's player": ask({**good, "X-User-Id": who(other)["X-User-Id"]}),
        "a user nobody knows": ask({**good, "X-User-Id": who(strange)["X-User-Id"]}),
    }
    expected = [*PLAYER_HEADERS, ("Content-Length", "0")]
    assert {name: (a.status, a.headers, a.content) for name, a in answers.items()} == dict.fromkeys(
        answers, (403, expected, b"")
    )


def test_why_players_are_refused_is_said_once_a_minute(
    running: Running, team: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    capsys.readouterr()

    def ask() -> None:
        for _ in range(3):
            running.call("GET", "/", headers=who(team), source=ELSEWHERE)
            running.call("GET", "/")
            running.call("GET", "/", headers=who(body()))

    ask()
    said = [
        "refused a player's request: a source outside the proxy's networks",
        "refused a player's request: no single team and user in the headers",
        "refused a player's request: a team that is not here",
    ]
    assert capsys.readouterr().out.splitlines() == said
    running.game.clock.now += 59
    ask()
    assert capsys.readouterr().out == ""
    running.game.clock.now += 1
    ask()
    assert capsys.readouterr().out.splitlines() == said


def test_there_is_nothing_else_for_a_player(running: Running, team: Any) -> None:
    for path in ("/index.html", "/app.js/", "/../game/server.py", "/%2e%2e/x", "/api", "/health"):
        assert running.call("GET", path, headers=who(team)).status == 404
    for method, path in (
        ("POST", "/"),
        ("PUT", "/app.js"),
        ("HEAD", "/"),
        ("POST", "/api/state"),
        ("GET", "/api/moves"),
        ("OPTIONS", "/api/moves"),
        ("DELETE", "/api/state"),
    ):
        answer = running.call(method, path, headers=who(team))
        assert (answer.status, answer.content) == (405, b"")


def test_every_answer_to_a_player_has_the_same_headers(running: Running, team: Any) -> None:
    good = {**JSON, **who(team)}
    answers = [
        running.call("GET", "/", headers=good),
        running.play(team),
        running.play(team, {"from": 9, "tiles": [1]}),
        running.play(team, {"from": 0, "tiles": [0]}),
        running.call("GET", "/other", headers=good),
        running.call("POST", "/", headers=good),
        running.call("GET", "/"),
    ]
    running.game.put(team)
    answers += [running.play(team, {"from": LAST.moves, "tiles": [15]}), running.play(team)]
    assert [a.status for a in answers] == [200, 200, 409, 400, 404, 405, 403, 200, 200]
    for answer in answers:
        assert answer.header("Cache-Control") == "no-store"
        for name, value in PLAYER_HEADERS:
            assert answer.header(name) == value
        for name, _ in answer.headers:
            assert not name.lower().startswith(("set-cookie", "access-control", "server"))
    policy = dict(PLAYER_HEADERS)["Content-Security-Policy"]
    assert "unsafe" not in policy
    assert "default-src 'none'" in policy
    assert "frame-ancestors 'none'" in policy


# --- another game's page -------------------------------------------------------------------------


@pytest.mark.parametrize("site", ["same-site", "cross-site", "none", "x"])
def test_a_page_of_another_game_is_not_the_player(running: Running, team: Any, site: str) -> None:
    running.game.put(team)
    before = running.play(team).json
    win = {"from": LAST.moves, "tiles": [15]}
    answer = running.play(team, win, site=site)
    assert (answer.status, answer.content) == (403, b"")
    answer = running.play(team, None, site=site)
    assert (answer.status, answer.content) == (403, b"")
    assert running.play(team, None, site="same-origin").json == before
    assert running.play(team, win, site="same-origin").json == loot(team)


def test_nor_does_it_use_up_what_the_player_may_ask(running: Running, team: Any) -> None:
    """Otherwise thirty requests of another game's page would shut the player out of this one."""
    foreign = {**who(team), "Sec-Fetch-Site": "same-site"}
    for path in (*FILES, "/api/state", "/api/moves", "/other"):
        for dest in ("empty", "iframe", "script", "image"):
            asked = {**foreign, "Sec-Fetch-Dest": dest}
            for method in ("GET", "POST"):
                answer = running.call(method, path, None, asked)
                assert (answer.status, answer.content) == (403, b"")
    own = {**who(team), "Sec-Fetch-Site": "same-origin"}
    assert [running.call("GET", "/app.js", None, own).status for _ in range(30)] == [200] * 30


@pytest.mark.parametrize("site", ["none", "same-site", "cross-site"])
def test_the_page_itself_is_opened_from_anywhere(running: Running, team: Any, site: str) -> None:
    """By its address, or by a link in the framework's own pages."""
    asked = {**who(team), "Sec-Fetch-Site": site, "Sec-Fetch-Dest": "document"}
    assert running.call("GET", "/", None, asked).status == 200
    assert running.call("GET", "/app.js", None, asked).status == 403


@pytest.mark.parametrize(
    "kind", ["text/plain", "application/x-www-form-urlencoded", "multipart/form-data", ""]
)
def test_nor_is_what_a_form_can_send(running: Running, team: Any, kind: str) -> None:
    running.game.put(team)
    win = {"from": LAST.moves, "tiles": [15]}
    answer = running.call("POST", "/api/moves", win, {**who(team), "Content-Type": kind})
    assert (answer.status, answer.content) == (403, b"")
    assert running.play(team).json["solved"] is False


# --- playing -------------------------------------------------------------------------------------


def test_the_answer_that_wins_carries_the_loot_and_the_report_follows_it(
    running: Running, team: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    order = list[str]()
    solved, send = running.game.teams.solved, server.Handler._send  # type: ignore[reportPrivateUsage]

    def reports(of: Any) -> None:
        order.append("report")
        solved(of)

    def answers(self: Any, status: int, content: bytes, kind: str | None) -> None:
        send(self, status, content, kind)
        order.append("answer")

    monkeypatch.setattr(running.game.teams, "solved", reports)
    monkeypatch.setattr(server.Handler, "_send", answers)
    running.game.put(team)
    answer = running.play(team, {"from": LAST.moves, "tiles": [15]})
    assert (answer.status, answer.json) == (200, loot(team))
    until(lambda: len(order) == 2)
    assert order == ["answer", "report"]
    running.game.turn()
    assert len(running.game.framework.got) == 1


def test_a_winner_who_is_gone_before_the_answer_has_won_all_the_same(
    running: Running, team: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    def gone(self: Any, status: int, content: bytes, kind: str | None) -> None:
        raise BrokenPipeError

    running.game.put(team)
    with monkeypatch.context() as patch:
        patch.setattr(server.Handler, "_send", gone)
        with contextlib.suppress(Exception):
            running.play(team, {"from": LAST.moves, "tiles": [15]})
    until(running.game.teams.queue.turn)
    assert len(running.game.framework.got) == 1
    assert running.play(team).json == loot(team)


def test_a_solve_that_cannot_be_stored_gives_no_loot(running: Running, team: Any) -> None:
    running.game.put(team)
    running.game.disk.fail = {"create:teams"}
    answer = running.play(team, {"from": LAST.moves, "tiles": [15]})
    assert (answer.status, answer.content) == (500, b"")
    running.game.disk.fail = set()
    running.game.turn(300)
    assert running.game.framework.got == []
    assert running.play(team).json["solved"] is False


def test_an_illegal_move_is_refused_and_changes_nothing(running: Running, team: Any) -> None:
    before = running.play(team).json
    tiles = before["tiles"]
    gap = tiles.index(0)
    near = {gap - 4, gap + 4} | {p for p in (gap - 1, gap + 1) if p // 4 == gap // 4}
    far = [tile for place, tile in enumerate(tiles) if place not in near and tile]
    legal = next(tiles[place] for place in near if 0 <= place < 16)
    for moves in ([far[0]], [far[-1]], [legal, legal, far[0]]):
        answer = running.play(team, {"from": 0, "tiles": moves})
        assert (answer.status, answer.json) == (400, {"error": "tiles: not next to the gap"})
        assert running.play(team).json == before


@pytest.mark.parametrize("after", [15, 12, 1], ids=["back", "on", "illegal"])
def test_moves_after_the_goal_are_refused_and_win_nothing(
    running: Running, team: Any, after: int
) -> None:
    running.game.put(team)
    before = running.play(team).json
    answer = running.play(team, {"from": LAST.moves, "tiles": [15, after]})
    assert answer.status == 400
    assert running.play(team).json == before
    running.game.turn(300)
    assert running.game.framework.got == []


def test_after_the_solve_it_does_not_matter_what_is_sent(running: Running, team: Any) -> None:
    """A page that is behind gets the loot, whatever it asks for."""
    wrongs: list[Any] = [{}, {"from": "x"}, {"from": -1, "tiles": []}, {"from": 0, "tiles": [99]}]
    assert [running.play(team, wrong).status for wrong in wrongs] == [400] * 4
    running.game.put(team)
    running.play(team, {"from": LAST.moves, "tiles": [15]})
    for wrong in wrongs:
        answer = running.play(team, wrong)
        assert (answer.status, answer.json) == (200, loot(team))
    until(running.game.teams.queue.turn)
    running.game.turn(300)
    assert len(running.game.framework.got) == 1


def test_what_moves_are_answered_with(running: Running, team: Any) -> None:
    board = running.play(team).json
    gap = board["tiles"].index(0)
    tile = board["tiles"][gap - 4 if gap >= 4 else gap + 4]
    moved = running.play(team, {"from": 0, "tiles": [tile]})
    assert (moved.status, moved.json["moves"]) == (200, 1)
    late = running.play(team, {"from": 0, "tiles": [tile]})
    assert (late.status, late.json) == (409, moved.json)
    wrongs: list[Any] = [{"from": 1, "tiles": [0]}, {"from": 1, "tiles": []}, {}, [], "x"]
    for wrong in wrongs:
        answer = running.play(team, wrong)
        assert (answer.status, list(answer.json)) == (400, ["error"])
    assert running.play(team).json == moved.json


# --- limits --------------------------------------------------------------------------------------


def until(condition: Callable[[], Any]) -> None:
    deadline = time.monotonic() + 5
    while not condition():
        assert time.monotonic() < deadline
        time.sleep(0.005)


def test_a_player_who_asks_too_often_waits(running: Running, team: Any) -> None:
    assert [running.play(team).status for _ in range(31)] == [200] * 30 + [429]
    answer = running.call("GET", "/", headers=who(team))
    assert (answer.status, answer.content, answer.header("Retry-After")) == (429, b"", "1")
    assert answer.header("Cache-Control") == "no-store"
    assert running.play(team, player=1).status == 200, "a teammate has a pace of their own"
    running.game.clock.now += 0.1
    assert running.play(team).status == 200


def slow(running: Running, sent: Any, player: int) -> socket.socket:
    """A request whose body does not come."""
    head = {**JSON, **who(sent, player), "Content-Length": "30"}
    connection = running.connect()
    lines = ["POST /api/moves HTTP/1.1", *(f"{k}: {v}" for k, v in head.items()), "", ""]
    connection.sendall("\r\n".join(lines).encode())
    return connection


def test_a_team_holds_so_many_bodies_and_no_more(running: Running) -> None:
    sent, other = body(players=5), body()
    for one in (sent, other):
        running.framework("POST", "/internal/provision", one)
    held = [slow(running, sent, player) for player in (0, 0)]
    team = running.game.teams.status(sent["team_id"])
    assert team is not None
    until(lambda: team.bodies == 2)
    try:
        answer = running.play(sent, {"from": 9, "tiles": [1]})
        assert (answer.status, answer.header("Retry-After")) == (429, "1"), "the player's third"
        held += [slow(running, sent, player) for player in (1, 1, 2, 2, 3, 3)]
        until(lambda: team.bodies == 8)
        assert running.play(sent, {"from": 9, "tiles": [1]}, player=4).status == 429, "the ninth"
        assert running.play(sent, player=4).status == 200, "looking needs no body"
        assert running.play(other, {"from": 9, "tiles": [1]}).status == 409
        held.pop().close()
        until(lambda: team.bodies == 7)
        assert running.play(sent, {"from": 9, "tiles": [1]}, player=4).status == 409
    finally:
        for connection in held:
            connection.close()
    until(lambda: team.bodies == 0)


@pytest.mark.parametrize(
    ("source", "cap", "other"), [(PROXY, PLAYERS, ELSEWHERE), (ELSEWHERE, FRAMEWORK, PROXY)]
)
def test_players_and_framework_have_connections_of_their_own(
    running: Running, team: Any, source: str, cap: int, other: str
) -> None:
    held = [running.connect(source) for _ in range(cap)]
    places = running.http._players if source == PROXY else running.http._framework  # type: ignore[reportPrivateUsage]
    until(lambda: places._value == 0)
    try:
        with running.connect(source) as connection:
            assert connection.recv(1) == b"", "one more than the cap is closed at once"
        assert running.call("GET", "/internal/health", source=other).status == 200
    finally:
        for connection in held:
            connection.close()
    until(lambda: places._value == cap)
    assert running.call("GET", "/internal/health", source=source).status == 200


@pytest.mark.parametrize("part", ["nothing", "head", "body"])
def test_a_request_has_so_much_time_however_it_drips(
    running: Running, team: Any, monkeypatch: pytest.MonkeyPatch, part: str
) -> None:
    assert server.REQUEST_SECONDS == 10
    monkeypatch.setattr(server, "REQUEST_SECONDS", 0.4)
    began = time.monotonic()
    connection = slow(running, team, 0) if part == "body" else running.connect()
    with connection:
        connection.settimeout(0.05)
        said = b""
        while time.monotonic() - began < 3:
            with contextlib.suppress(TimeoutError):
                if part != "nothing":
                    connection.sendall(b"X")
                said = connection.recv(100)
                break
    assert said == b""
    assert 0.3 < time.monotonic() - began < 1.5


def test_a_connection_that_cannot_be_served_ends_nothing(
    running: Running, team: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(*_: Any, **__: Any) -> Any:
        raise RuntimeError("can't start new thread")

    with monkeypatch.context() as patch:
        patch.setattr(server.threading, "Thread", full)
        with running.connect() as connection:
            assert connection.recv(1) == b""
    assert running.play(team).status == 200


# --- the log -------------------------------------------------------------------------------------


def test_what_is_logged(running: Running, capsys: pytest.CaptureFixture[str]) -> None:
    sent = body()
    team = sent["team_id"]
    running.framework("POST", "/internal/provision", sent)
    running.framework("GET", f"/internal/status?team_id={team}")
    board = running.play(sent).json
    running.call("GET", "/", headers=who(sent))
    running.play(sent, {"from": 5, "tiles": [1]})
    running.game.put(sent)
    running.play(sent, {"from": LAST.moves, "tiles": [15]})
    until(running.game.teams.queue.turn)
    running.framework("POST", "/internal/teardown", {"team_id": team})
    running.call("GET", "/internal/status", headers={"Authorization": "Bearer guess"})
    running.call("GET", "/internal/health")
    running.raw(b"GET /" + CREDENTIAL.encode() + b" HTTP/1.1\r\n\r\n")
    running.raw(CREDENTIAL.encode() + b"\r\n\r\n")
    running.raw(b"TRACE / HTTP/1.1\r\n\r\n")
    said = capsys.readouterr()
    assert said.out.splitlines() == [
        f"lifecycle /internal/provision team={team} status=202",
        f"lifecycle /internal/status team={team} status=200",
        f"solved team={team}",
        f"report team={team} status=200 reported",
        f"lifecycle /internal/teardown team={team} status=200",
        "lifecycle /internal/status team=- status=401",
        "refused a player's request: no single team and user in the headers",
    ]
    assert said.err == ""
    assert not any(secret in said.out for secret in secrets_of(sent))
    assert str(board["tiles"]) not in said.out


# --- the start -----------------------------------------------------------------------------------


def machine(root: Path) -> Path:
    """What a container's file system has before the game starts."""
    for directory in ("run/gameframework", "sys/fs/cgroup", "dev/shm", "dev/mqueue"):
        (root / directory).mkdir(parents=True)
    (root / "var/lib/game").mkdir(parents=True, exist_ok=True)
    (root / server.TOKEN).write_text(f"{CREDENTIAL}\n")
    (root / "run/gameframework/proxy-subnets").write_text("127.0.0.1/32\n")
    (root / "sys/fs/cgroup/pids.max").write_text("256\n")
    web = root / "web"
    web.mkdir()
    for name, _ in FILES.values():
        (web / name).write_text(name)
    return root


@pytest.fixture
def root(tmp_path: Path) -> Path:
    return machine(tmp_path / "root")


@pytest.fixture
def ids(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, ...]]:
    """Nobody here is root: what would be asked of the system, in its order."""
    asked = list[tuple[Any, ...]]()

    def named(name: str) -> Any:
        return SimpleNamespace(pw_uid=990, pw_gid=991) if name == "game" else None

    monkeypatch.setattr(pwd, "getpwnam", named)
    for name in ("setgroups", "setresgid", "setresuid"):

        def ask(*said: Any, name: str = name) -> None:
            asked.append((name, *said))

        monkeypatch.setattr(os, name, ask, raising=False)
    monkeypatch.setattr(os, "getresuid", lambda: (990,) * 3, raising=False)
    monkeypatch.setattr(os, "getresgid", lambda: (991,) * 3, raising=False)
    return asked


def test_root_is_given_up_for_good(root: Path, ids: list[tuple[Any, ...]]) -> None:
    give_up_root(root)
    assert ids == [("setgroups", []), ("setresgid", 991, 991, 991), ("setresuid", 990, 990, 990)]
    assert [(root / d).stat().st_mode & 0o777 for d in ("dev/shm", "dev/mqueue")] == [0o755] * 2


def test_who_is_still_root_does_not_serve(
    root: Path, ids: list[tuple[Any, ...]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(os, "getresuid", lambda: (990, 990, 0), raising=False)
    with pytest.raises(StartError, match="own user"):
        give_up_root(root)


def test_the_port_comes_last_and_root_goes_before_anything_is_served(
    root: Path, ids: list[tuple[Any, ...]], monkeypatch: pytest.MonkeyPatch
) -> None:
    game = Game(root)
    sent = body()
    game.provision(sent)
    order = list[str]()

    def noted(name: str, work: Callable[..., Any]) -> Callable[..., Any]:
        def note(*said: Any) -> Any:
            order.append(name)
            return work(*said)

        return note

    def anywhere(port: int) -> list[socket.socket]:
        assert port == 8000
        return listeners

    listeners = [socket.create_server((PROXY, 0))]
    monkeypatch.setattr(server, "read_token", noted("token", read_token))
    monkeypatch.setattr(server, "read_subnets", noted("subnets", read_subnets))
    monkeypatch.setattr(server, "give_up_root", noted("root", give_up_root))
    monkeypatch.setattr(server.Teams, "load", noted("teams", server.Teams.load))
    monkeypatch.setattr(server, "listen", noted("listen", anywhere))
    ended = start(root, root / "web")
    assert order == ["token", "subnets", "root", "teams", "listen"]
    running = Running(game, None, listeners[0].getsockname()[1])  # type: ignore[arg-type]
    assert running.call("GET", "/internal/health").status == 200
    assert running.play(sent).json["tiles"] == list(game.see(sent)["tiles"])
    assert running.call("GET", "/app.js", headers=who(sent)).content == b"app.js"
    listeners[0].close()
    with contextlib.suppress(OSError):
        running.connect().close()
    del ended


@pytest.mark.parametrize(
    ("name", "content"),
    [
        (server.TOKEN, None),
        (server.TOKEN, " \n"),
        ("run/gameframework/proxy-subnets", None),
        ("run/gameframework/proxy-subnets", ""),
        ("run/gameframework/proxy-subnets", "x\n"),
        ("sys/fs/cgroup/pids.max", None),
        ("sys/fs/cgroup/pids.max", "71"),
        ("var/lib/game/teams/x.json", "{"),
        ("web/app.js", None),
    ],
)
def test_there_is_no_start_without(
    root: Path,
    ids: list[tuple[Any, ...]],
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    content: str | None,
) -> None:
    def never(port: int) -> Any:
        raise AssertionError("it listens")

    monkeypatch.setattr(server, "listen", never)
    if content is None:
        (root / name).unlink()
    else:
        (root / name).parent.mkdir(exist_ok=True)
        (root / name).write_text(content)
    with pytest.raises(Exception, match=".") as refusal:
        start(root, root / "web")
    assert not isinstance(refusal.value, AssertionError)


def test_a_directory_that_cannot_be_written_is_a_503_and_no_stop(
    root: Path,
    ids: list[tuple[Any, ...]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Readable and not writable, with what the start would tidy away in it: it stays, the log says
    so, and health is about the directory."""
    game = Game(root)
    sent = body()
    game.provision(sent)
    teams = root / "var/lib/game/teams"
    interrupted = teams / f".{sent['team_id']}.json.new"
    (teams / "health").write_bytes(b"ok")
    interrupted.write_bytes(b"{")
    listener = socket.create_server((PROXY, 0))

    def anywhere(port: int) -> list[socket.socket]:
        return [listener]

    monkeypatch.setattr(server, "listen", anywhere)
    teams.chmod(0o500)
    try:
        start(root, root / "web")
        running = Running(game, None, listener.getsockname()[1])  # type: ignore[arg-type]
        assert running.call("GET", "/internal/health").status == 503
        asked = f"/internal/status?team_id={sent['team_id']}"
        assert running.call("GET", asked, headers=GOOD).json["state"] == "ready"
        assert (teams / "health").exists() and interrupted.exists()
        said = capsys.readouterr().out.splitlines()
        for name in ("health", interrupted.name):
            assert f"left in place: teams/{name} (PermissionError)" in said
    finally:
        teams.chmod(0o700)
        listener.close()
    game.start()
    assert not (teams / "health").exists() and not interrupted.exists(), "tidied once it can be"


def test_whitespace_after_the_token_is_not_part_of_it(root: Path) -> None:
    (root / server.TOKEN).write_bytes(b"token \r\n\n")
    assert read_token(root) == b"token"


def test_the_page_is_the_one_of_the_repository() -> None:
    web = Path(__file__).parents[2] / "web"
    files = read_files(web)
    assert set(files) == set(FILES)
    assert {name for name, _ in FILES.values()} == {path.name for path in web.iterdir()}
    for path, (name, kind) in FILES.items():
        assert files[path] == ((web / name).read_bytes(), kind)
    assert sum(len(content) for content, _ in files.values()) < 64 * 1024


def test_the_port_is_bound_on_both_families() -> None:
    listeners = listen(0)
    try:
        assert [one.family for one in listeners] == [socket.AF_INET, socket.AF_INET6]
    finally:
        for one in listeners:
            one.close()


def test_a_machine_without_ipv6_listens_on_ipv4(monkeypatch: pytest.MonkeyPatch) -> None:
    real = socket.socket

    def without(family: int = -1, *more: Any) -> socket.socket:
        if family == socket.AF_INET6:
            raise OSError(97, "not supported") if os.uname().sysname == "Linux" else OSError(47, "")
        return real(family, *more)

    monkeypatch.setattr(socket, "socket", without)
    listeners = listen(0)
    monkeypatch.undo()
    assert [one.family for one in listeners] == [socket.AF_INET]
    listeners[0].close()


def test_the_end_of_the_server_is_the_end_of_the_container(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    class Exit(Exception):
        pass

    def leave(status: int) -> None:
        raise Exit(status)

    def ends(*_: Any) -> queue.SimpleQueue[str]:
        said = queue.SimpleQueue[str]()
        said.put("the server")
        return said

    def fails(*_: Any) -> Any:
        raise StartError("no management token: FileNotFoundError")

    monkeypatch.setattr(os, "_exit", leave)
    monkeypatch.setattr(signal, "signal", lambda *_: None)  # type: ignore[reportUnknownLambdaType]
    for begins in (ends, fails):
        monkeypatch.setattr(server, "start", begins)
        with pytest.raises(Exit, match="1"):
            server.main()
    assert capsys.readouterr().out.splitlines() == [
        "the server ended, and the container ends with it",
        "no start: StartError: no management token: FileNotFoundError",
    ]
    with pytest.raises(Exit, match="0"):
        server._stop(signal.SIGTERM, None)  # type: ignore[reportPrivateUsage]


def test_a_listener_that_ends_says_so(running: Running) -> None:
    ended = queue.SimpleQueue[str]()
    listener = socket.create_server((PROXY, 0))
    running.http.serve([listener], ended)
    address = listener.getsockname()
    listener.close()
    with contextlib.suppress(OSError):
        socket.create_connection(address, timeout=1).close()
    assert ended.get(timeout=5) == "the server"


def test_the_shape_of_a_body_does_not_matter_to_whoever_has_no_credential(running: Running) -> None:
    """Refused before it is read."""
    head = b"POST /internal/provision HTTP/1.1\r\nContent-Length: 1000000\r\n\r\n"
    began = time.monotonic()
    assert reply(running.raw(head, ELSEWHERE)).status == 401
    assert time.monotonic() - began < 3
