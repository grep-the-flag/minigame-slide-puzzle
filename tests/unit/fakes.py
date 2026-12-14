"""A clock the test moves, a disk that fails or stops where the test says, and a framework that
answers what the test wants."""

from pathlib import Path
from typing import Any

from game import payload
from game.board import Board
from game.limits import PIDS, limits
from game.records import Disk, Store
from game.teams import Teams

SHARE = limits(PIDS).team  # the game's own, as shipped
LAST = Board((*range(1, 15), 0, 15), 40)  # 15 wins


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class Stopped(BaseException):
    """The process has ended here."""


class FakeDisk(Disk):
    """A real disk below a temporary directory. `fail` names steps that fail while they are in it,
    as `step` or `step:part of the path`. `stop` ends the process around the n-th step."""

    def __init__(self) -> None:
        self.fail: set[str] = set()
        self.stop_before: int | None = None
        self.stop_after: int | None = None
        self.steps = 0

    def _around(self, step: str, path: Path, work: Any) -> Any:
        if any(
            named.partition(":")[0] == step and named.partition(":")[2] in str(path)
            for named in self.fail
        ):
            raise OSError(5, "SECRET in an error's text")
        self.steps += 1
        if self.steps == self.stop_before:
            raise Stopped
        last = self.steps == self.stop_after
        try:
            done = work()
        except OSError:
            if last:
                raise Stopped from None
            raise
        if last:
            raise Stopped
        return done

    def create(self, path: Path, data: bytes, *, sync: bool) -> None:
        self._around("create", path, lambda: super(FakeDisk, self).create(path, data, sync=sync))

    def rename(self, old: Path, new: Path) -> None:
        self._around("rename", new, lambda: super(FakeDisk, self).rename(old, new))

    def sync(self, directory: Path) -> None:
        self._around("sync", directory, lambda: super(FakeDisk, self).sync(directory))

    def unlink(self, path: Path) -> None:
        self._around("unlink", path, lambda: super(FakeDisk, self).unlink(path))

    def make(self, directory: Path) -> None:
        self._around("make", directory, lambda: super(FakeDisk, self).make(directory))

    def clear(self, directory: Path) -> None:
        self._around("clear", directory, lambda: super(FakeDisk, self).clear(directory))

    def list(self, directory: Path) -> list[Path]:
        return self._around("list", directory, lambda: super(FakeDisk, self).list(directory))

    def read(self, path: Path) -> bytes:
        return self._around("read", path, lambda: super(FakeDisk, self).read(path))


class Framework:
    """Answers reports with what is next, and then with the last."""

    def __init__(self, *answers: int | None) -> None:
        self.answers: list[int | None] = list(answers) or [200]
        self.got: list[tuple[str, str]] = []

    def __call__(self, url: str, token: str) -> int | None:
        self.got.append((url, token))
        return self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]


class Game:
    """The teams without the server and without threads: the test turns the queue."""

    def __init__(self, root: Path, *answers: int | None) -> None:
        (root / "var/lib/game").mkdir(parents=True, exist_ok=True)
        self.root = root
        self.clock = Clock()
        self.disk = FakeDisk()
        self.framework = Framework(*answers)
        self.start()

    def start(self) -> None:
        """Also again: what was in memory is gone, what is on the disk is read."""
        self.disk.stop_before = self.disk.stop_after = None
        self.store = Store(self.root, self.disk)
        self.teams = Teams(self.store, self.framework, SHARE, self.clock)
        self.teams.load()

    def provision(self, sent: dict[str, Any]) -> None:
        self.teams.provision(payload.provision(sent))

    def state(self, sent: dict[str, Any]) -> str | None:
        team = self.teams.status(sent["team_id"])
        return None if team is None else team.state

    def seat(self, sent: dict[str, Any], player: int = 0) -> Any:
        return self.teams.seat(sent["team_id"], sent["players"][player]["user_id"])

    def see(self, sent: dict[str, Any], player: int = 0) -> dict[str, Any]:
        status, answer = self.seat(sent, player).state()
        assert status == 200
        return answer

    def put(self, sent: dict[str, Any], player: int = 0, board: Board = LAST) -> None:
        """A board one move before the end, in memory and on the disk."""
        user = sent["players"][player]["user_id"]
        self.store.save_board(sent["team_id"], user, board)
        team = self.teams.status(sent["team_id"])
        assert team is not None
        team.players[user].board = board

    def win(self, sent: dict[str, Any], player: int = 0) -> dict[str, Any]:
        """The last move, and what the server does once its answer is out."""
        self.put(sent, player)
        (status, answer), won = self.seat(sent, player).moves(LAST.moves, (15,))
        assert (status, won) == (200, True)
        self.teams.solved(self.teams.status(sent["team_id"]))  # type: ignore[arg-type]
        return answer

    def turn(self, seconds: float = 0.0) -> None:
        """Everything that is due until then, at its time."""
        end = self.clock.now + seconds
        while True:
            while self.teams.queue.turn():
                pass
            if self.clock.now >= end:
                return
            self.clock.now = min(end, self.clock.now + 0.5)

    def stored(self) -> dict[str, bytes]:
        """Every file of the state and what is in it."""
        base = self.root / "var/lib/game"
        return {name: (base / name).read_bytes() for name in self.files()}

    def files(self) -> dict[str, int]:
        """Every file of the state and its mode, without the probe of health."""
        base = self.root / "var/lib/game"
        return {
            str(path.relative_to(base)): path.stat().st_mode & 0o777
            for path in sorted(base.rglob("*"))
            if path.is_file() and path.name != "health"
        }


def loot(sent: dict[str, Any]) -> dict[str, Any]:
    """What a team that has solved is shown."""
    return {
        "solved": True,
        "loot": [
            {"name": name, "type": entry["type"], "value": entry["value"]}
            for name, entry in sent["rewards"].items()
        ],
    }
