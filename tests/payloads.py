"""Provision bodies as the framework sends them (SDK contract §4.3), for every test suite."""

import base64
import secrets
import uuid
from typing import Any

KEYPAIR = "player_ssh_keypair"
TOKEN = "slide_puzzle_solution_flag"


def public_key() -> str:
    blob = b"\0\0\0\x0bssh-ed25519\0\0\0\x20" + secrets.token_bytes(32)
    return "ssh-ed25519 " + base64.b64encode(blob).decode()


def private_key() -> str:
    """Shaped like OpenSSH's; nothing here reads what is inside."""
    lines = base64.encodebytes(secrets.token_bytes(240)).decode()
    return f"-----BEGIN OPENSSH PRIVATE KEY-----\n{lines}-----END OPENSSH PRIVATE KEY-----\n"


def flag() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode()


def reward(name: str) -> dict[str, Any]:
    if name == KEYPAIR:
        value: Any = {"private_key": private_key(), "public_key": public_key()}
        return {"type": "ssh_keypair", "direction": "produces", "value": value}
    return {"type": "token", "direction": "produces", "value": flag()}


def body(
    players: int = 2,
    *,
    wired: tuple[str, ...] = (KEYPAIR, TOKEN),
    url: str = "http://callback.event.test/api/v1/callback/solved",
) -> dict[str, Any]:
    tag = secrets.token_hex(3)
    return {
        "team_id": str(uuid.uuid4()),
        "team_handle": f"team-{tag}",
        "players": [
            {"user_id": str(uuid.uuid4()), "handle": f"p-{tag}{n}"} for n in range(players)
        ],
        "rewards": {name: reward(name) for name in wired},
        "callback": {"url": url, "token": f"token.{secrets.token_urlsafe(32)}"},
    }


def secrets_of(sent: dict[str, Any]) -> list[str]:
    """Every string of a body that may be shown to nobody but the team that has solved."""
    found = [sent["callback"]["token"]]
    for entry in sent["rewards"].values():
        value = entry["value"]
        found += [value] if isinstance(value, str) else value["private_key"].splitlines()[1:-1]
    return found
