"""The teams this instance holds: provisioned, playing, solved, removed.

Two locks, taken in this order. `_lifecycle` is held by whatever adds, completes or removes a team;
those are short and rare. A team's own lock guards its record and its players' boards. Neither is
held while a report is on the wire."""

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any

from game.board import Board, draw, play
from game.limits import PLAYER_BODIES, Pace
from game.log import log
from game.payload import Invalid, Provision
from game.queue import FIRST, Queue
from game.records import Record, Store
from game.report import outcome

Answer = tuple[int, dict[str, Any] | None]


class Stranger(Exception):
    """No player of a team that plays here. The text is for the log, never for the answer."""


class Unfinished(Exception):
    """A step failed for a reason that may pass: `500`."""


@dataclass
class Player:
    pace: Pace
    board: Board | None = None
    bodies: int = 0  # requests with a body in progress


@dataclass(eq=False)
class Team:
    record: Record
    players: dict[str, Player]
    lock: threading.Lock = field(default_factory=threading.Lock)
    bodies: int = 0  # of all its players
    complete: bool = False
    step: str | None = None  # the one that failed
    answered: bool = False  # the answer that won is out: the solve may be reported
    unsaved: bool = False  # the report's result is known and not stored
    told: bool = False  # the log says that the report is not delivered yet

    @property
    def removed(self) -> bool:
        return self.record.intent == "remove"

    @property
    def state(self) -> str:
        if self.step is not None:
            return "error"
        return "ready" if self.complete else "provisioning"

    @property
    def detail(self) -> dict[str, Any]:
        """Never a token or a reward (SDK contract §6)."""
        said: dict[str, Any] = {} if self.step is None else {"step": self.step}
        if self.record.solve == "refused":
            said |= {"report": "refused", "status": self.record.refusal}
        return said


class Teams:
    def __init__(
        self,
        store: Store,
        send: Callable[[str, str], int | None],
        share: int,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._store = store
        self._send = send
        self._share = share
        self._clock = clock
        self._teams: dict[str, Team] = {}
        self._lifecycle = threading.Lock()
        self.queue: Queue[Team] = Queue(self._settle, clock)

    # --- the framework ------------------------------------------------------------------------

    def load(self) -> None:
        """What a stop interrupted is done before anybody is heard. What cannot be done now is
        tried again by the queue, and stops nobody else."""
        for record in self._store.load():
            team = self._team(record)
            # The answer that won is out, or its connection ended with the process. A team that has
            # not solved yet has no such answer: its time comes with `solved`.
            team.answered = record.solve == "pending"
            self._teams[record.team_id] = team
            if not self._settled_at_start(team):
                self.queue.add(team, FIRST)
            elif record.solve == "pending":
                self.queue.add(team)

    def _settled_at_start(self, team: Team) -> bool:
        try:
            with self._lifecycle:
                if team.removed:
                    self._remove(team)
                else:
                    self._complete(team)
        except Unfinished:
            return False
        return True

    def provision(self, asked: Provision) -> None:
        """Converge on what the payload names. The same callback token is the same attempt, and
        repairs it; another one is another attempt, and starts the team anew (SDK contract §5.3)."""
        with self._lifecycle:
            team = self._teams.get(asked.team_id)
            if team is not None and team.removed:
                self._or_later(team, self._remove)
                team = None
            if team is not None:
                _same_team(team.record, asked)
                if team.record.token != asked.token:
                    self._or_later(team, self._remove)
                    team = None
            if team is None:
                team = self._begin(asked)
            else:
                self._renew(team, asked)
            self._or_later(team, self._complete)

    def teardown(self, team_id: str) -> None:
        with self._lifecycle:
            team = self._teams.get(team_id)
            if team is not None:
                self._or_later(team, self._remove)

    def status(self, team_id: str) -> Team | None:
        return self._teams.get(team_id)

    def all(self) -> list[Team]:
        return list(self._teams.values())

    def healthy(self) -> bool:
        return self.queue.alive() and self._store.writable()

    def _or_later(self, team: Team, work: Callable[[Team], None]) -> None:
        """What fails here is said to the framework, and done by the queue if it does not ask
        again."""
        try:
            work(team)
        except Unfinished:
            self.queue.add(team, FIRST)
            raise

    # --- the steps, with `_lifecycle` held ----------------------------------------------------

    def _begin(self, asked: Provision) -> Team:
        record = Record(
            team_id=asked.team_id,
            handle=asked.handle,
            players=asked.players,
            rewards=asked.rewards,
            url=asked.url,
            token=asked.token,
        )
        try:
            self._store.delete_boards(asked.team_id)  # of a removal the machine forgot in a crash
            self._store.save(record)
        except OSError as error:
            raise _failed(asked.team_id, "record", error) from None
        team = self._team(record)
        self._teams[asked.team_id] = team
        return team

    def _renew(self, team: Team, asked: Provision) -> None:
        with team.lock:
            record = replace(team.record, rewards=asked.rewards, url=asked.url)
            if record != team.record:
                self._save(team, record)

    def _complete(self, team: Team) -> None:
        """Every player has a board, and every board its file. The ones there are stay."""
        with team.lock:
            team_id = team.record.team_id
            try:
                if team.record.solve == "none":  # nobody is shown a board after the win
                    stored = self._store.players(team_id)
                    for user, player in team.players.items():
                        if player.board is None:
                            player.board = self._board(team_id, user)
                        elif user not in stored:  # lost while the server ran
                            self._store.save_board(team_id, user, player.board)
            except OSError as error:
                team.step = "boards"
                raise _failed(team_id, "boards", error) from None
            team.complete, team.step = True, None

    def _board(self, team_id: str, user: str) -> Board:
        board = self._store.board(team_id, user)
        if board is None:
            board = draw()
            self._store.save_board(team_id, user, board)
        return board

    def _remove(self, team: Team) -> None:
        """From the stored intent on nobody of the team gets an answer and no report starts. Its
        secrets go with the first write."""
        with team.lock:
            team_id = team.record.team_id
            if not team.removed:
                self._save(team, replace(team.record, intent="remove", rewards={}, token=""))
            try:
                self._store.delete_boards(team_id)
                self._store.delete(team_id)
            except OSError as error:
                team.step = "remove"
                raise _failed(team_id, "remove", error) from None
        del self._teams[team_id]

    def _save(self, team: Team, record: Record) -> None:
        """With the team's lock held. What cannot be stored does not count."""
        try:
            self._store.save(record)
        except OSError as error:
            raise _failed(record.team_id, "record", error) from None
        team.record, team.unsaved = record, False

    def _team(self, record: Record) -> Team:
        return Team(record, {user: Player(Pace(self._clock)) for user, _ in record.players})

    # --- what a team is still owed ------------------------------------------------------------

    def _settle(self, team: Team) -> bool:
        """The queue's work. Whether nothing is left. The team may have been removed meanwhile, or
        have started anew as another one under the same id: what is stored is that one's then."""
        try:
            with self._lifecycle:
                if self._teams.get(team.record.team_id) is not team:
                    return True
                if team.removed:
                    self._remove(team)
                    return True
                self._complete(team)
            return self._report(team)
        except Unfinished:
            return False

    def _report(self, team: Team) -> bool:
        with team.lock:
            record = team.record
            owed = record.solve == "pending" and team.answered and not team.removed
        if owed:
            status = self._send(record.url, record.token)
            result = outcome(status)
            with team.lock:
                if team.removed:
                    return True  # an attempt that is over: its result is nobody's
                if result is None:
                    if not team.told:
                        log(f"report team={record.team_id} status={status or '-'}, sent again")
                        team.told = True
                    return False
                log(f"report team={record.team_id} status={status} {result}")
                refusal = status if result == "refused" else None
                team.record = replace(team.record, solve=result, refusal=refusal)
                team.unsaved = True  # it holds from here on: nothing is sent again
        with team.lock:
            if team.unsaved and not team.removed:
                self._save(team, team.record)
        return True

    # --- the players --------------------------------------------------------------------------

    def seat(self, team_id: str, user_id: str) -> Seat:
        team = self._teams.get(team_id)
        if team is None:
            raise Stranger("a team that is not here")
        seat = Seat(team, user_id, self._share, self._store)
        with team.lock:
            seat.player()
        return seat

    def solved(self, team: Team) -> None:
        """The answer that won is out: now the framework is told."""
        with team.lock:
            team.answered = True
        self.queue.add(team)


class Seat:
    """One player of one team, for one request. It reaches nothing else."""

    def __init__(self, team: Team, user_id: str, share: int, store: Store) -> None:
        self.team = team
        self._user = user_id
        self._share = share
        self._store = store

    def player(self) -> Player:
        """With the team's lock held. The team may have been removed since the last look."""
        if self.team.removed or not self.team.complete:
            raise Stranger("a team that is not ready")
        player = self.team.players.get(self._user)
        if player is None:
            raise Stranger("a user who is not on the team's roster")
        return player

    def pace(self) -> bool:
        with self.team.lock:
            return self.player().pace.take()

    def take_body(self) -> bool:
        """Whether one more request with a body may be in progress, for the player and the team."""
        with self.team.lock:
            player = self.player()
            if player.bodies >= PLAYER_BODIES or self.team.bodies >= self._share:
                return False
            player.bodies += 1
            self.team.bodies += 1
            return True

    def give_body(self) -> None:
        with self.team.lock:
            self.team.players[self._user].bodies -= 1
            self.team.bodies -= 1

    def has_solved(self) -> bool:
        with self.team.lock:
            self.player()
            return self.team.record.solve != "none"

    def state(self) -> Answer:
        with self.team.lock:
            player = self.player()
            return 200, self._state(player)

    def moves(self, start: int, tiles: tuple[int, ...]) -> tuple[Answer, bool]:
        """The answer, and whether this request has won. The solve is stored before anybody hears
        of it."""
        with self.team.lock:
            player = self.player()
            record = self.team.record
            if record.solve != "none":
                return (200, self._state(player)), False
            board = _board_of(player)
            if start != board.moves:
                return (409, self._state(player)), False
            board = play(board, tiles)
            step = "record" if board.solved else "board"
            try:
                if board.solved:
                    self._store.save(replace(record, solve="pending"))
                    self.team.record = replace(record, solve="pending")
                else:
                    self._store.save_board(record.team_id, self._user, board)
            except OSError as error:
                raise _failed(record.team_id, step, error) from None
            player.board = board
            if board.solved:
                log(f"solved team={record.team_id}")
            return (200, self._state(player)), board.solved

    def _state(self, player: Player) -> dict[str, Any]:
        """One's own board, or the team's loot once the team's own record says that it has
        solved. Never both, and nothing of a teammate."""
        record = self.team.record
        if record.solve != "none":
            loot = [{"name": name, **reward} for name, reward in record.rewards.items()]
            return {"solved": True, "loot": loot}
        board = _board_of(player)
        return {"solved": False, "tiles": board.tiles, "moves": board.moves}


def _board_of(player: Player) -> Board:
    if player.board is None:  # a complete team that has not solved has one for everybody
        raise Stranger("a player without a board")
    return player.board


def _same_team(record: Record, asked: Provision) -> None:
    """The roster is frozen for the run (§4.3)."""
    if record.handle != asked.handle or set(record.players) != set(asked.players):
        raise Invalid("players: not the roster this team was provisioned with")


def _failed(team_id: str, step: str, error: OSError) -> Unfinished:
    log(f"failed team={team_id} step={step} {type(error).__name__}")
    return Unfinished(step)
