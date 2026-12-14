"""Who a player's request is from, and from where it was sent.

The proxy has checked the session and says who it is in two headers. Anybody else who reaches this
port can write the same two headers, so they count from the proxy's network alone."""

import ipaddress
from email.message import Message
from pathlib import Path

from game.payload import UUID

PROXY_SUBNETS = "run/gameframework/proxy-subnets"

Subnets = tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]


def read_subnets(root: Path) -> Subnets:
    """One network a line. `ValueError` for anything else: a game that cannot tell the proxy from
    others must not serve."""
    subnets = tuple(
        ipaddress.ip_network(line.strip())
        for line in (root / PROXY_SUBNETS).read_text("ascii").rstrip().splitlines()
    )
    if not subnets:
        raise ValueError("no network")
    return subnets


def from_proxy(address: str, subnets: Subnets) -> bool:
    source = ipaddress.ip_address(address.partition("%")[0])
    return any(source in subnet for subnet in subnets)


def player(headers: Message) -> tuple[str, str] | None:
    """The team and the user, each said exactly once."""
    said = [headers.get_all(name, []) for name in ("X-Team-Id", "X-User-Id")]
    if any(len(values) != 1 or UUID.fullmatch(values[0]) is None for values in said):
        return None
    return said[0][0].lower(), said[1][0].lower()


def from_own_page(headers: Message) -> bool:
    """A page of another game of the event is the same site: the player's browser sends the session
    along with whatever it asks for, and the proxy lets it through. A browser says where a request
    comes from; an old one that does not is still held off by `is_json` (SDK contract §4.1)."""
    return headers.get_all("Sec-Fetch-Site", []) in ([], ["same-origin"])


def opens_the_page(headers: Message) -> bool:
    """Somebody goes there: by its address or by a link, and not from within another page."""
    return headers.get_all("Sec-Fetch-Dest", []) == ["document"]


def is_json(headers: Message) -> bool:
    """The one content type a page of another origin cannot send without asking first, and this game
    answers no such question."""
    kinds = headers.get_all("Content-Type", [])
    return len(kinds) == 1 and kinds[0].partition(";")[0].strip().lower() == "application/json"
