"""The one call the game makes: a team has solved (SDK contract §5.3)."""

import json
import re
import socket
import threading
import time
from queue import Empty, SimpleQueue
from typing import Any
from urllib.parse import urlsplit

from game.limits import LOOKUPS

# The whole exchange, however slowly the other side answers.
SECONDS = 5.0
# What is read of an answer: its status line, and no more than this if that does not end.
BYTES = 512

Address = tuple[int, int, int, Any]  # family, kind, protocol, and where
_places = threading.BoundedSemaphore(LOOKUPS)

_STATUS = re.compile(rb"HTTP/1\.[01] ([1-5][0-9]{2})(?: [^\r\n]*)?\r\n")


def send(url: str, token: str) -> int | None:
    """The status of the answer, or `None` when there was none. Nothing else of it is looked at,
    and no redirect is followed: the token goes to this address alone."""
    deadline = time.monotonic() + SECONDS
    parts = urlsplit(url)
    target = url.removeprefix("http://").removeprefix(parts.netloc)
    body = json.dumps({"token": token}).encode()
    head = (
        f"POST {target if target.startswith('/') else f'/{target}'} HTTP/1.1\r\n"
        f"Host: {parts.netloc}\r\n"
        f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n"
        "Connection: close\r\n\r\n"
    )
    try:
        with _connect(str(parts.hostname), parts.port or 80, deadline) as connection:
            connection.settimeout(_left(deadline))
            connection.sendall(head.encode("ascii") + body)
            said = b""
            while b"\r\n" not in said and len(said) < BYTES:
                connection.settimeout(_left(deadline))
                chunk = connection.recv(BYTES - len(said))
                if not chunk:
                    break
                said += chunk
    except OSError:
        return None
    status = _STATUS.match(said)
    return int(status[1]) if status else None


def outcome(status: int | None) -> str | None:
    """`reported`, `refused`, or `None`: not delivered, and sent again."""
    match (status or 0) // 100:
        case 2:
            return "reported"
        case 4:
            return "refused"
        case _:
            return None


def _connect(host: str, port: int, deadline: float) -> socket.socket:
    """To the first address that takes the call. One deadline for all of them."""
    refused: OSError = ConnectionRefusedError()
    for family, kind, protocol, address in _look_up(host, port, deadline):
        connection = socket.socket(family, kind, protocol)
        try:
            connection.settimeout(_left(deadline))
            connection.connect(address)
        except OSError as error:
            connection.close()
            refused = error
        else:
            return connection
    raise refused


def _look_up(host: str, port: int, deadline: float) -> list[Address]:
    """Nothing ends a lookup that hangs, so it has a thread of its own and is left behind there. No
    more than a few of those are: whoever comes later waits for a place, and not for long."""
    if not _places.acquire(timeout=_left(deadline)):
        raise TimeoutError
    found: SimpleQueue[list[Address]] = SimpleQueue()

    def look() -> None:
        try:
            known = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            found.put([(family, kind, protocol, at) for family, kind, protocol, _, at in known])
        except OSError, UnicodeError:
            found.put([])
        finally:
            _places.release()

    try:
        threading.Thread(target=look, daemon=True).start()
    except RuntimeError:
        _places.release()
        raise OSError("no thread for a lookup") from None
    try:
        return found.get(timeout=_left(deadline))
    except Empty:
        raise TimeoutError from None


def _left(deadline: float) -> float:
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError
    return left
