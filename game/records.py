"""What survives a stop: a record for every team, and a board for every player.

A record is written before the first step of a provision and deleted after the last of a teardown,
so that a stop between any two steps leaves a team that can be completed or removed.

The rename is the commit point. What fails before it has changed nothing and is an error. If only
the directory cannot be synced afterwards, the change counts: a restart would read it."""

import contextlib
import json
import os
import threading
from collections.abc import Iterator
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from game.board import Board, valid
from game.log import log

STATE = "var/lib/game"


@dataclass(frozen=True)
class Record:
    team_id: str
    handle: str
    players: tuple[tuple[str, str], ...]  # (user_id, handle)
    rewards: dict[str, Any] = field(repr=False)
    url: str
    token: str = field(repr=False)
    intent: str = "provision"  # or `remove`, which never changes back
    solve: str = "none"  # then `pending`, then `reported` or `refused`
    refusal: int | None = None  # the status that refused the report


class Disk:
    """Every step that changes a file, one by one: the tests stop between any two of them."""

    def create(self, path: Path, data: bytes, *, sync: bool) -> None:
        file = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o400)
        try:
            with open(file, "wb", closefd=False) as out:
                out.write(data)
            if sync:
                os.fsync(file)
        finally:
            os.close(file)

    def rename(self, old: Path, new: Path) -> None:
        old.rename(new)

    def sync(self, directory: Path) -> None:
        handle = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(handle)
        finally:
            os.close(handle)

    def unlink(self, path: Path) -> None:
        path.unlink(missing_ok=True)

    def make(self, directory: Path) -> None:
        directory.mkdir(mode=0o700, exist_ok=True)

    def clear(self, directory: Path) -> None:
        """The empty directory itself."""
        with contextlib.suppress(FileNotFoundError):
            directory.rmdir()

    def list(self, directory: Path) -> list[Path]:
        return sorted(directory.iterdir())

    def read(self, path: Path) -> bytes:
        return path.read_bytes()


class Store:
    def __init__(self, root: Path, disk: Disk | None = None) -> None:
        self._disk = disk or Disk()
        self._state = root / STATE
        self._teams = self._state / "teams"
        self._boards = self._state / "boards"
        self._probing = threading.Lock()
        for directory in (self._teams, self._boards):
            self._disk.make(directory)

    # --- records ------------------------------------------------------------------------------

    def load(self) -> Iterator[Record]:
        """Every record. One that cannot be read stops the start: it names a team that may be
        playing, or one that was to be removed. Nothing else does."""
        for path in sorted(self._teams.iterdir()):
            if path.suffix != ".json":  # what a write was interrupted at, or health's probe
                self._tidy(path)
                continue
            try:
                yield _record(json.loads(self._disk.read(path)))
            except (OSError, ValueError, KeyError, TypeError) as error:
                raise ValueError(f"record {path.name}: {type(error).__name__}") from None

    def _tidy(self, path: Path) -> None:
        """Away with it, if the directory can be written. Health says whether it can."""
        try:
            self._disk.unlink(path)
        except OSError as error:
            log(f"left in place: teams/{path.name} ({type(error).__name__})")

    def save(self, record: Record) -> None:
        path = self._teams / f"{record.team_id}.json"
        self._write(path, json.dumps(asdict(record)).encode(), sync=True)

    def delete(self, team: str) -> None:
        self._disk.unlink(self._teams / f"{team}.json")
        self._settle(self._teams)

    # --- boards -------------------------------------------------------------------------------

    def board(self, team: str, user: str) -> Board | None:
        """The player's board, or `None` where the file is missing or holds none. A file that
        cannot be read now is an `OSError`, and stays."""
        path = self._boards / team / f"{user}.json"
        try:
            fields: Any = json.loads(self._disk.read(path))
            if valid(fields["tiles"], fields["moves"]):
                return Board(tuple(fields["tiles"]), fields["moves"])
        except FileNotFoundError:
            return None
        except ValueError, KeyError, TypeError:
            pass
        log(f"a board of team={team} held no position and is drawn anew")
        return None

    def save_board(self, team: str, user: str, board: Board) -> None:
        """Not synced: what a crash of the machine takes back is a player's last moves."""
        directory = self._boards / team
        self._disk.make(directory)
        content = json.dumps({"tiles": board.tiles, "moves": board.moves}).encode()
        self._write(directory / f"{user}.json", content, sync=False)

    def players(self, team: str) -> set[str]:
        """Whose boards have a file."""
        try:
            return {path.stem for path in self._disk.list(self._boards / team)}
        except FileNotFoundError:
            return set()

    def delete_boards(self, team: str) -> None:
        directory = self._boards / team
        try:
            found = self._disk.list(directory)
        except FileNotFoundError:
            return
        for path in found:
            self._disk.unlink(path)
        self._disk.clear(directory)

    # --- both ---------------------------------------------------------------------------------

    def writable(self) -> bool:
        """Every directory a provision writes to. The probe beside the records is none of them, and
        `load` takes it for what a write was stopped at."""
        with self._probing:  # the same files for whoever asks at the same moment
            try:
                for directory in (self._state, self._teams, self._boards):
                    self._write(directory / "health", b"ok", sync=False)
            except OSError:
                return False
            return True

    def _write(self, path: Path, data: bytes, *, sync: bool) -> None:
        """Whole or not at all."""
        new = path.with_name(f".{path.name}.new")
        self._disk.unlink(new)
        self._disk.create(new, data, sync=sync)
        self._disk.rename(new, path)
        if sync:
            self._settle(path.parent)

    def _settle(self, directory: Path) -> None:
        try:
            self._disk.sync(directory)
        except OSError as error:
            log(f"a change is not known to be on the disk yet: {type(error).__name__}")


def _record(fields: dict[str, Any]) -> Record:
    players = tuple((user, handle) for user, handle in fields.pop("players"))
    return Record(players=players, **fields)
