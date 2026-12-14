"""One port for two callers: the framework's four endpoints under `/internal/` (SDK contract §4),
and the page with its two routes for the players, who come through the proxy.

This process is the whole container. It starts as root to read what the framework has put there for
root alone, gives that up before it listens, and the container ends with it."""

import contextlib
import errno
import hmac
import io
import json
import os
import pwd
import queue
import signal
import socket
import threading
import time
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from types import FrameType
from typing import Any, NoReturn, cast
from urllib.parse import parse_qs

from game import identity, payload, report
from game.board import Illegal
from game.identity import Subnets
from game.limits import FRAMEWORK, WORKERS, limits, process_limit
from game.log import log
from game.payload import Invalid
from game.records import Store
from game.teams import Answer, Seat, Stranger, Teams, Unfinished

PORT = 8000
TOKEN = "run/gameframework/management-token"  # noqa: S105 - where it is, not what it is
USER = "game"  # who the process is once it has read that

HEALTH = "/internal/health"
PROVISION = "/internal/provision"
STATUS = "/internal/status"
TEARDOWN = "/internal/teardown"
LIFECYCLE = {HEALTH: "GET", PROVISION: "POST", STATUS: "GET", TEARDOWN: "POST"}

STATE = "/api/state"
MOVES = "/api/moves"
API = {STATE: "GET", MOVES: "POST"}
FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/texts.js": ("texts.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/icon.svg": ("icon.svg", "image/svg+xml"),
}

# Nothing is loaded, framed or sent anywhere but here, no text becomes markup, and nothing of it is
# kept by the browser: the answer may be the loot.
PLAYER_HEADERS = (
    (
        "Content-Security-Policy",
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
        "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'; "
        "require-trusted-types-for 'script'",
    ),
    ("Cache-Control", "no-store"),
    ("X-Content-Type-Options", "nosniff"),
    ("Referrer-Policy", "no-referrer"),
    ("Cross-Origin-Opener-Policy", "same-origin"),
    ("Cross-Origin-Resource-Policy", "same-origin"),
)

# A roster of about 10,000 players, and 64 moves.
LIFECYCLE_BYTES = 1024 * 1024
PLAYER_BYTES = 1024
# From the connection to the answer, however slowly it drips: the proxy passes a slow body on as it
# comes and would wait for a minute.
REQUEST_SECONDS = 10.0
# How long a closed call may go on sending, so that its answer is not lost to a reset.
DRAIN_SECONDS = 1.0
# How often the log says that requests of one kind are refused.
REFUSAL_SECONDS = 60.0


class StartError(Exception):
    """The container must not run like this."""


class _Timed(io.RawIOBase):
    """What a connection sends, until its time is up."""

    def __init__(self, connection: socket.socket, deadline: float) -> None:
        self._connection = connection
        self._deadline = deadline

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Any, /) -> int:
        self._connection.settimeout(_left(self._deadline))
        return self._connection.recv_into(buffer)


class Handler(BaseHTTPRequestHandler):
    """One request. The answers to the framework and to the players share the way they are read and
    written, and nothing else."""

    def __init__(
        self, connection: socket.socket, peer: tuple[Any, ...], server: Server, proxied: bool
    ) -> None:
        self._game = server
        self._proxied = proxied
        self._deadline = time.monotonic() + REQUEST_SECONDS
        self._extra: tuple[tuple[str, str], ...] = ()
        super().__init__(connection, peer, cast(Any, None))

    def setup(self) -> None:
        super().setup()
        self.rfile = io.BufferedReader(_Timed(self.connection, self._deadline))

    def _call(self) -> None:
        path, _, query = self.path.partition("?")
        if path == "/internal" or path.startswith("/internal/"):
            return self._lifecycle(path, query)
        self._extra = PLAYER_HEADERS
        return self._player(path)

    do_GET = do_POST = do_HEAD = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = _call

    # --- the framework ------------------------------------------------------------------------

    def _lifecycle(self, path: str, query: str) -> None:
        if path not in LIFECYCLE:
            return self._answer(404)
        if self.command != LIFECYCLE[path]:
            return self._answer(405)
        if path == HEALTH:
            healthy = self._game.teams.healthy()
            return self._answer(200, {"status": "ok"}) if healthy else self._answer(503)
        team = "-"
        if not self._authorized():
            status, body = 401, None
        else:
            try:
                team, work = self._asked(path, query)
                status, body = work()
            except Invalid as refusal:
                status, body = 400, {"error": str(refusal)}
            except Unfinished as failure:
                status, body = 500, {"error": str(failure)}
            except TimeoutError:
                raise  # the connection's, while its body was read: it is closed
            except Exception as error:
                # Its text could quote the request.
                log(f"failed {path} team={team} {type(error).__name__}")
                status, body = 500, None
        log(f"lifecycle {path} team={team} status={status}")
        return self._answer(status, body)

    def _authorized(self) -> bool:
        """The whole value is compared, in constant time. Nothing else in the request counts."""
        presented = self.headers.get_all("Authorization", [])
        value = presented[0].encode("utf-8", "replace") if len(presented) == 1 else b""
        return hmac.compare_digest(value, self._game.credential)

    def _asked(self, path: str, query: str) -> tuple[str, Callable[[], Answer]]:
        """What is asked for, checked; the team it is about, and the work."""
        if path == STATUS:
            asked = parse_qs(query, keep_blank_values=True).get("team_id")
            if asked is None:
                return "-", self._game.summary
            team = payload.team_id(asked[0] if len(asked) == 1 else None)
            return team, lambda: self._game.status(team, asked[0])
        body = payload.parse(self._body(LIFECYCLE_BYTES))
        if path == TEARDOWN:
            team = payload.team_id(body.get("team_id"))
            return team, lambda: self._game.teardown(team)
        request = payload.provision(body)
        return request.team_id, lambda: self._game.provision(request)

    # --- the players --------------------------------------------------------------------------

    def _player(self, path: str) -> None:
        won = None
        try:
            seat = self._seat()
            # Before anything is counted: another game's page must not use up the player's pace.
            opened = path == "/" and identity.opens_the_page(self.headers)
            if not opened and not identity.from_own_page(self.headers):
                return self._answer(403)
            if not seat.pace():
                return self._busy()
            if path in FILES:
                return self._file(path) if self.command == "GET" else self._answer(405)
            if path not in API:
                return self._answer(404)
            if self.command != API[path]:
                return self._answer(405)
            if path == STATE:
                return self._answer(*seat.state())
            if not identity.is_json(self.headers):
                return self._answer(403)
            if not seat.take_body():
                return self._busy()
            try:
                body = payload.parse(self._body(PLAYER_BYTES))
                if seat.has_solved():  # whatever it asks for: there is one answer now
                    return self._answer(*seat.state())
                start, tiles = payload.moves(body)
                answer, has_won = seat.moves(start, tiles)
                won = seat.team if has_won else None
                return self._answer(*answer)
            finally:
                seat.give_body()
        except Stranger as stranger:
            self._game.refused(str(stranger))
            return self._answer(403)
        except (Invalid, Illegal) as refusal:
            return self._answer(400, {"error": str(refusal)})
        except Unfinished:
            return self._answer(500)
        except OSError:
            raise  # the connection's: it is closed
        except Exception as error:
            log(f"failed a player's request {type(error).__name__}")
            return self._answer(500)
        finally:
            # After the answer, or after its connection has failed: access ends with the report.
            if won is not None:
                self._game.teams.solved(won)

    def _seat(self) -> Seat:
        if not self._proxied:
            raise Stranger("a source outside the proxy's networks")
        said = identity.player(self.headers)
        if said is None:
            raise Stranger("no single team and user in the headers")
        return self._game.teams.seat(*said)

    def _busy(self) -> None:
        self._extra = (*self._extra, ("Retry-After", "1"))
        return self._answer(429)

    def _file(self, path: str) -> None:
        content, kind = self._game.files[path]
        return self._send(200, content, kind)

    # --- both ---------------------------------------------------------------------------------

    def _body(self, most: int) -> bytes:
        lengths = self.headers.get_all("Content-Length", [])
        if len(lengths) != 1 or "Transfer-Encoding" in self.headers:
            raise Invalid("body: exactly one Content-Length")
        length = lengths[0].strip()
        if not (length.isascii() and length.isdigit() and len(length) <= len(str(most))):
            raise Invalid("body: no such length")
        if int(length) > most:
            raise Invalid("body: too large")
        body = self.rfile.read(int(length))
        if len(body) != int(length):
            raise Invalid("body: ended early")
        return body

    def _answer(self, status: int, body: dict[str, Any] | None = None) -> None:
        """Every `401` is this same one, and every `403` this same other: nothing in them varies."""
        content = b"" if body is None else json.dumps(body).encode()
        self._send(status, content, "application/json" if content else None)

    def _send(self, status: int, content: bytes, kind: str | None) -> None:
        self.send_response_only(status)
        if status == 401:
            self.send_header("WWW-Authenticate", "Bearer")
        if kind is not None:
            self.send_header("Content-Type", kind)
        for name, value in self._extra:
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(content)))
        self.connection.settimeout(_left(self._deadline))
        self.end_headers()
        self.wfile.write(content)

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        """The base class refuses what is not HTTP, and would quote it."""
        self.close_connection = True
        self._answer(code)

    def log_message(self, format: str, *args: Any) -> None:
        """The base class logs requests and their faults, and quotes them too."""


class Server:
    def __init__(
        self,
        teams: Teams,
        token: bytes,
        subnets: Subnets,
        files: dict[str, tuple[bytes, str]],
        players: int,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.teams = teams
        self.credential = b"Bearer " + token
        self.files = files
        self._subnets = subnets
        self._players = threading.Semaphore(players)
        self._framework = threading.Semaphore(FRAMEWORK)
        self._clock = clock
        self._told: dict[str, float] = {}

    def provision(self, request: payload.Provision) -> Answer:
        self.teams.provision(request)
        return 202, {"state": "provisioning"}

    def teardown(self, team: str) -> Answer:
        self.teams.teardown(team)
        return 200, {"state": "removed"}

    def status(self, team_id: str, asked: str) -> Answer:
        team = self.teams.status(team_id)
        if team is None:
            return 404, None
        detail = {"detail": team.detail} if team.detail else {}
        return 200, {"team_id": asked, "state": team.state, **detail}

    def summary(self) -> Answer:
        teams = [{"team_id": t.record.team_id, "state": t.state} for t in self.teams.all()]
        return 200, {"state": "ok", "teams": teams}

    def refused(self, reason: str) -> None:
        """For the operator: with a wrong network every player is refused, and nothing else would
        say why. One line a minute for each of the few reasons there are."""
        now = self._clock()
        if now - self._told.get(reason, -REFUSAL_SECONDS) >= REFUSAL_SECONDS:
            self._told[reason] = now
            log(f"refused a player's request: {reason}")

    def serve(self, listeners: list[socket.socket], ended: queue.SimpleQueue[str]) -> None:
        for listener in listeners:
            threading.Thread(target=self._listen, args=(listener, ended), daemon=True).start()

    def _listen(self, listener: socket.socket, ended: queue.SimpleQueue[str]) -> None:
        try:
            while listener.fileno() != -1:
                try:
                    self._admit(*listener.accept())
                except OSError:
                    time.sleep(0.05)  # out of descriptors, or a connection that is gone already
        finally:
            ended.put("the server")

    def _admit(self, connection: socket.socket, peer: tuple[Any, ...]) -> None:
        """The players' connections are counted apart from the framework's."""
        proxied = identity.from_proxy(peer[0], self._subnets)
        places = self._players if proxied else self._framework
        if not places.acquire(blocking=False):
            connection.close()
            return
        try:
            threading.Thread(
                target=self._handle, args=(connection, peer, proxied, places), daemon=True
            ).start()
        except RuntimeError:
            connection.close()
            places.release()

    def _handle(
        self,
        connection: socket.socket,
        peer: tuple[Any, ...],
        proxied: bool,
        places: threading.Semaphore,
    ) -> None:
        try:
            with connection, contextlib.suppress(OSError):
                Handler(connection, peer, self, proxied)
                _drain(connection)
        finally:
            places.release()


def _left(deadline: float) -> float:
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError
    return left


def _drain(connection: socket.socket) -> None:
    """Read what the caller is still sending — a refused call's body — without looking at it."""
    connection.shutdown(socket.SHUT_WR)
    deadline = time.monotonic() + DRAIN_SECONDS
    while True:
        connection.settimeout(_left(deadline))
        if not connection.recv(65536):
            return


def listen(port: int) -> list[socket.socket]:
    """The port, on every address of both families."""
    listeners: list[socket.socket] = []
    for family, address in ((socket.AF_INET, "0.0.0.0"), (socket.AF_INET6, "::")):  # noqa: S104
        try:
            listener = socket.socket(family, socket.SOCK_STREAM)
        except OSError as error:
            if family == socket.AF_INET6 and error.errno == errno.EAFNOSUPPORT:
                continue  # the machine has no IPv6
            raise
        if family == socket.AF_INET6:
            listener.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        listener.bind((address, port))
        listener.listen(128)
        listeners.append(listener)
    return listeners


def read_token(root: Path) -> bytes:
    try:
        token = (root / TOKEN).read_bytes().rstrip()
    except OSError as error:
        raise StartError(f"no management token: {type(error).__name__}") from None
    if not token:
        raise StartError("the management token is empty")
    return token


def read_subnets(root: Path) -> Subnets:
    try:
        return identity.read_subnets(root)
    except (OSError, ValueError) as error:
        raise StartError(f"no networks of the proxy: {type(error).__name__}") from None


def read_files(directory: Path) -> dict[str, tuple[bytes, str]]:
    """The page, as it lies in the repository. No path of a request ever names a file."""
    return {path: ((directory / name).read_bytes(), kind) for path, (name, kind) in FILES.items()}


def give_up_root(root: Path) -> None:
    """Root is needed for one thing, the files that root alone may read. From here on this is a user
    that owns the game's state and nothing else, and without a capability: whoever finds a fault in
    how a request is read gets that and no more."""
    for mount in ("dev/shm", "dev/mqueue"):  # noqa: S108 - closed here, not used
        (root / mount).chmod(0o755)
    user = pwd.getpwnam(USER)
    os.setgroups([])
    os.setresgid(user.pw_gid, user.pw_gid, user.pw_gid)
    os.setresuid(user.pw_uid, user.pw_uid, user.pw_uid)
    if os.getresuid() != (user.pw_uid,) * 3 or os.getresgid() != (user.pw_gid,) * 3:
        raise StartError("still not the game's own user")


def start(root: Path, web: Path) -> queue.SimpleQueue[str]:
    """Bring the container up. The port comes last: until then there is nothing to say."""
    token = read_token(root)
    subnets = read_subnets(root)
    bounds = limits(process_limit(root))
    give_up_root(root)
    teams = Teams(Store(root), report.send, bounds.team)
    teams.load()
    teams.queue.start(WORKERS)
    http = Server(teams, token, subnets, read_files(web), bounds.players)
    ended: queue.SimpleQueue[str] = queue.SimpleQueue()
    http.serve(listen(PORT), ended)
    log(f"serving, {bounds.players} connections for players, {bounds.team} bodies for a team")
    return ended


def _stop(number: int, frame: FrameType | None) -> NoReturn:
    """Nothing has to be brought to an end: whatever counts is stored before it is said."""
    os._exit(0)


def main() -> NoReturn:
    os.umask(0o077)
    signal.signal(signal.SIGTERM, _stop)
    try:
        ended = start(Path("/"), Path(__file__).parents[1] / "web")
        log(f"{ended.get()} ended, and the container ends with it")
    except Exception as error:
        log(f"no start: {type(error).__name__}: {error}")
    finally:
        os._exit(1)
