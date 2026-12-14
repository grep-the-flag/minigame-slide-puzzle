"""What a request may say (SDK contract §4.3, §6). The whole body is checked before anything is
touched, and a refusal names the field and never its value. A field this game does not know is
ignored and never stored."""

import json
import re
from dataclasses import dataclass, field
from typing import Any, cast
from urllib.parse import urlsplit

UUID = re.compile(r"[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
TEAM_HANDLE = re.compile(r"team-[a-z0-9-]{0,23}")
PLAYER_HANDLE = re.compile(r"p-[a-z0-9-]{0,26}")
PUBLIC_KEY = re.compile(r"ssh-ed25519 [A-Za-z0-9+/]+={0,2}")
PRIVATE_KEY = re.compile(
    r"-----BEGIN OPENSSH PRIVATE KEY-----\n([A-Za-z0-9+/=]+\n)+-----END OPENSSH PRIVATE KEY-----\n"
)
FLAG = re.compile(r"[A-Z2-7]{32}")
URL = re.compile(r"http://[!-~]{1,2000}")
CALLBACK_TOKEN = re.compile(r".{1,4096}", re.DOTALL)

# The slots of the manifest. An event wires either, both or neither (§3.2).
REWARDS = {"player_ssh_keypair": "ssh_keypair", "slide_puzzle_solution_flag": "token"}

# How many tiles one request may move.
TILES = 64


class Invalid(ValueError):
    """The request is refused for good: `400`."""


@dataclass(frozen=True)
class Provision:
    team_id: str
    handle: str
    players: tuple[tuple[str, str], ...]  # (user_id, handle)
    rewards: dict[str, Any] = field(repr=False)  # name: {"type", "value"}
    url: str
    token: str = field(repr=False)


def parse(raw: bytes) -> dict[str, object]:
    try:
        return _object(json.loads(raw), "body")
    except Invalid:
        raise
    except ValueError, RecursionError:
        raise Invalid("body: not JSON") from None


def team_id(value: object) -> str:
    return _match(UUID, value, "team_id").lower()


def provision(body: dict[str, object]) -> Provision:
    rewards = _object(body.get("rewards"), "rewards")
    if not rewards.keys() <= REWARDS.keys():
        raise Invalid("rewards: a name this game does not declare")
    callback = _object(body.get("callback"), "callback")
    return Provision(
        team_id=team_id(body.get("team_id")),
        handle=_match(TEAM_HANDLE, body.get("team_handle"), "team_handle"),
        players=_players(body.get("players")),
        rewards={name: _reward(name, rewards[name]) for name in REWARDS if name in rewards},
        url=_url(callback.get("url")),
        token=_match(CALLBACK_TOKEN, callback.get("token"), "callback.token"),
    )


def moves(body: dict[str, object]) -> tuple[int, tuple[int, ...]]:
    """How many moves the player had made, and the tiles that move now. A number is a number:
    Python would take `true` for 1."""
    start, tiles = body.get("from"), body.get("tiles")
    if type(start) is not int or start < 0:
        raise Invalid("from: not a number of moves")
    if not isinstance(tiles, list):
        raise Invalid("tiles: not a list")
    numbers = [tile for tile in cast(list[object], tiles) if type(tile) is int]
    if len(numbers) != len(cast(list[object], tiles)) or not 1 <= len(numbers) <= TILES:
        raise Invalid(f"tiles: not 1 to {TILES} tiles")
    return start, tuple(numbers)


def _players(value: object) -> tuple[tuple[str, str], ...]:
    if not isinstance(value, list):
        raise Invalid("players: not a list")
    players: list[tuple[str, str]] = []
    for item in cast(list[object], value):
        player = _object(item, "players[]")
        user = _match(UUID, player.get("user_id"), "players[].user_id").lower()
        handle = _match(PLAYER_HANDLE, player.get("handle"), "players[].handle")
        players.append((user, handle))
    for name, values in zip(("user_id", "handle"), zip(*players, strict=True), strict=False):
        if len(set(values)) != len(values):
            raise Invalid(f"players[].{name}: not distinct")
    return tuple(players)


def _reward(name: str, value: object) -> dict[str, Any]:
    where, kind = f"rewards.{name}", REWARDS[name]
    entry = _object(value, where)
    for said, expected in (("type", kind), ("direction", "produces")):
        if entry.get(said) != expected:
            raise Invalid(f"{where}.{said}: not {expected}")
    where = f"{where}.value"
    if kind == "token":
        return {"type": kind, "value": _match(FLAG, entry.get("value"), where)}
    pair = _object(entry.get("value"), where)
    private = _match(PRIVATE_KEY, pair.get("private_key"), f"{where}.private_key")
    public = _match(PUBLIC_KEY, pair.get("public_key"), f"{where}.public_key")
    return {"type": kind, "value": {"private_key": private, "public_key": public}}


def _url(value: object) -> str:
    """Where the solve is reported: plain HTTP, as the framework hands it out (§4.3)."""
    where = "callback.url"
    url = _match(URL, value, where)
    try:
        parts = urlsplit(url)
        usable = bool(parts.hostname) and parts.port != 0
    except ValueError:
        usable, parts = False, None
    if parts is None or not usable or "@" in parts.netloc or "#" in url:
        raise Invalid(f"{where}: missing or malformed")
    return url


def _object(value: object, where: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise Invalid(f"{where}: not an object")
    return cast(dict[str, object], value)


def _match(pattern: re.Pattern[str], value: object, where: str) -> str:
    if not isinstance(value, str) or pattern.fullmatch(value) is None:
        raise Invalid(f"{where}: missing or malformed")
    return value
