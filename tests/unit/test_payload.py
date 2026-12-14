import copy
import json
from typing import Any

import pytest

from game import payload
from game.payload import Invalid
from tests.payloads import KEYPAIR, TOKEN, body, secrets_of

Path = tuple[str | int, ...]
MISSING = object()


def change(sent: dict[str, Any], path: Path, value: Any) -> None:
    node: Any = sent
    for part in path[:-1]:
        node = node[part]
    if value is MISSING:
        del node[path[-1]]
    else:
        node[path[-1]] = value


def test_a_whole_body_is_read() -> None:
    sent = body()
    request = payload.provision(payload.parse(json.dumps(sent).encode()))
    assert request.team_id == sent["team_id"]
    assert request.handle == sent["team_handle"]
    assert request.players == tuple((p["user_id"], p["handle"]) for p in sent["players"])
    assert request.rewards == {
        name: {"type": entry["type"], "value": entry["value"]}
        for name, entry in sent["rewards"].items()
    }
    assert request.url == sent["callback"]["url"]
    assert request.token == sent["callback"]["token"]


@pytest.mark.parametrize("wired", [(), (KEYPAIR,), (TOKEN,), (KEYPAIR, TOKEN)])
def test_any_subset_of_the_slots_may_be_wired(wired: tuple[str, ...]) -> None:
    assert tuple(payload.provision(body(wired=wired)).rewards) == wired


def test_the_rewards_are_kept_in_the_manifests_order() -> None:
    sent = body()
    sent["rewards"] = dict(reversed(sent["rewards"].items()))
    assert list(payload.provision(sent).rewards) == [KEYPAIR, TOKEN]


def test_a_team_may_have_no_players() -> None:
    assert payload.provision(body(players=0)).players == ()


def test_ids_are_compared_in_lower_case() -> None:
    sent = body()
    sent["team_id"] = sent["team_id"].upper()
    sent["players"][0]["user_id"] = sent["players"][0]["user_id"].upper()
    request = payload.provision(sent)
    assert request.team_id == sent["team_id"].lower()
    assert request.players[0][0] == sent["players"][0]["user_id"].lower()


def test_what_the_game_does_not_know_is_ignored() -> None:
    sent = body()
    expected = payload.provision(copy.deepcopy(sent))
    sent["team_name"] = sent["players"][0]["username"] = "a name"
    sent["rewards"][KEYPAIR]["extra"] = sent["callback"]["extra"] = "extra"
    sent["rewards"][KEYPAIR]["value"]["comment"] = "extra"
    assert payload.provision(sent) == expected


KEY = ("rewards", KEYPAIR)
FLAG = ("rewards", TOKEN)
PRIVATE = "-----BEGIN OPENSSH PRIVATE KEY-----\nAAAA\n-----END OPENSSH PRIVATE KEY-----"


FAULTS: list[tuple[Path, list[Any]]] = [
    (("team_id",), [MISSING, None, 1, "x", "g" * 36, "0" * 32, "{team}"]),
    (("team_handle",), [MISSING, None, "x", "Team-1", "team-A", "team-" + "x" * 24, "team-\n"]),
    (("players",), [MISSING, None, {}, "x", [1]]),
    (("players", 0, "user_id"), [MISSING, None, "x"]),
    (("players", 0, "handle"), [MISSING, None, "x", "p-A", "p-" + "x" * 27, "team-1"]),
    (("rewards",), [MISSING, None, [], "x", {"other": {}}]),
    (KEY, [None, [], "x"]),
    ((*KEY, "type"), [MISSING, None, "token", "api_key"]),
    ((*KEY, "direction"), [MISSING, None, "consumes", "both"]),
    ((*KEY, "value"), [MISSING, None, "x", {}]),
    ((*KEY, "value", "public_key"), [MISSING, None, 1, "x", "ssh-rsa AAAA", "ssh-ed25519 A\n"]),
    ((*KEY, "value", "private_key"), [MISSING, None, 1, "x", PRIVATE, f"x{PRIVATE}\n"]),
    ((*FLAG, "type"), [MISSING, "ssh_keypair"]),
    ((*FLAG, "direction"), [MISSING, "consumes"]),
    ((*FLAG, "value"), [MISSING, None, 1, {}, "", "a" * 32, "A" * 31, "A" * 33, "1" * 32]),
    (("callback",), [MISSING, None, "x", []]),
    (("callback", "token"), [MISSING, None, 1, "", "x" * 4097]),
    (
        ("callback", "url"),
        [
            MISSING,
            None,
            1,
            "",
            "/api/v1/callback/solved",
            "https://callback.event.test/x",
            "ftp://callback.event.test/x",
            "http://",
            "http:///x",
            "http://user@callback.event.test/x",
            "http://callback.event.test/x#part",
            "http://callback.event.test/a b",
            "http://callback.event.test/\r\nX: y",
            "http://callback.event.test/é",
            "http://callback.event.test:0/x",
            "http://callback.event.test:65536/x",
            "http://callback.event.test:port/x",
            "http://[::1/x",
            "http://callback.event.test/" + "x" * 2048,
        ],
    ),
]


@pytest.mark.parametrize(("path", "values"), FAULTS, ids=[".".join(map(str, p)) for p, _ in FAULTS])
def test_a_fault_is_refused_by_the_name_of_its_field(path: Path, values: list[Any]) -> None:
    for value in values:
        sent = body()
        hidden = secrets_of(sent)
        change(sent, path, value)
        with pytest.raises(Invalid) as refusal:
            payload.provision(sent)
        said = str(refusal.value)
        assert [part for part in path if isinstance(part, str)][-1] in said
        assert not any(secret in said for secret in hidden)
        if isinstance(value, str) and len(value) > 8:
            assert value not in said


@pytest.mark.parametrize("field", ["user_id", "handle"])
def test_nobody_is_on_a_roster_twice(field: str) -> None:
    sent = body()
    sent["players"][1][field] = sent["players"][0][field]
    with pytest.raises(Invalid, match=field):
        payload.provision(sent)


@pytest.mark.parametrize("raw", [b"", b"{", b"[]", b"null", b'"x"', b"\xff", b"[" * 100_000])
def test_what_is_no_object_is_no_body(raw: bytes) -> None:
    with pytest.raises(Invalid):
        payload.parse(raw)


def test_moves_are_read() -> None:
    assert payload.moves({"from": 0, "tiles": [1]}) == (0, (1,))
    assert payload.moves({"from": 12, "tiles": list(range(1, 65))})[1] == tuple(range(1, 65))
    assert payload.moves({"from": 1, "tiles": [2], "solved": True}) == (1, (2,))


@pytest.mark.parametrize(
    "sent",
    [
        {},
        {"from": 0},
        {"tiles": [1]},
        {"from": 0, "tiles": []},
        {"from": 0, "tiles": [1] * 65},
        {"from": 0, "tiles": "1"},
        {"from": 0, "tiles": {"0": 1}},
        {"from": 0, "tiles": [True]},
        {"from": 0, "tiles": [1.0]},
        {"from": 0, "tiles": ["1"]},
        {"from": 0, "tiles": [None]},
        {"from": -1, "tiles": [1]},
        {"from": True, "tiles": [1]},
        {"from": 0.0, "tiles": [1]},
        {"from": "0", "tiles": [1]},
        {"from": None, "tiles": [1]},
    ],
)
def test_moves_that_are_none(sent: dict[str, Any]) -> None:
    with pytest.raises(Invalid):
        payload.moves(sent)
