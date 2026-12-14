"""What one player, one team and all of them together may hold of the server.

Every connection is a thread, and the container's process limit counts threads. The README states
the arithmetic."""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

PIDS_MAX = ("sys/fs/cgroup/pids.max", "sys/fs/cgroup/pids/pids.max")
PIDS = 256  # the manifest's, where the container has no limit

FRAMEWORK = 16  # connections that do not come from the proxy
WORKERS = 4  # of the queue
LOOKUPS = 4  # of the ingress's name, each a thread that may hang
OWN = 28  # what is no player's connection: the three above and the server's own three
RESERVE = 12
MOST = 128
FEWEST = 32

PLAYER_BODIES = 2
PACE = 10.0  # requests per second and player
BURST = 30.0


class LimitUnknown(Exception):
    """The container must not run without knowing how many threads it may start."""


@dataclass(frozen=True)
class Limits:
    players: int  # connections from the proxy, all teams together
    team: int  # of those, requests with a body that one team may have in progress


def limits(pids: int) -> Limits:
    players = min(MOST, pids - OWN - RESERVE)
    if players < FEWEST:
        raise LimitUnknown(f"a process limit of {pids} is less than {FEWEST + OWN + RESERVE}")
    return Limits(players, max(2, players // 16))


def process_limit(root: Path) -> int:
    """The limit the container runs under, from cgroup v2 or else v1."""
    for name in PIDS_MAX:
        try:
            value = (root / name).read_bytes().strip()
        except FileNotFoundError:
            continue
        except OSError as error:
            raise LimitUnknown(f"{name}: {type(error).__name__}") from None
        if value == b"max":
            return PIDS
        if not value.isdigit():
            raise LimitUnknown(f"{name} holds no number")
        return int(value)
    raise LimitUnknown("the container's process limit is nowhere to be read")


class Pace:
    """A player's requests: so many a second, and some more at once after a pause."""

    def __init__(self, clock: Callable[[], float]) -> None:
        self._clock = clock
        self._left = BURST
        self._at = clock()

    def take(self) -> bool:
        now = self._clock()
        self._left = min(BURST, self._left + (now - self._at) * PACE)
        self._at = now
        if self._left < 1:
            return False
        self._left -= 1
        return True
