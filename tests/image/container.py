"""The game's container as the framework runs it: the runtime profile, the manifest's limits, the
management token put there as root's, and networks that lead nowhere else.

It is on two of them. `proxy` is the one the file `proxy-subnets` names. Everybody else is on
`elsewhere`: the framework, whoever should not be there, and the receiver that plays the callback
ingress. A relay on each lets a test speak from there, byte by byte."""

import io
import json
import secrets
import socket
import subprocess
import tarfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from ci.solve import solve
from game.limits import WORKERS
from tests.payloads import body
from tests.wire import Reply, reply

ROOT = Path(__file__).parents[2]
PROFILE = [
    "--cap-drop=ALL",
    *(f"--cap-add={name}" for name in ("CHOWN", "SETUID", "SETGID", "SYS_CHROOT")),
    "--security-opt=no-new-privileges",
]
INGRESS = "callback.event.test"
URL = f"http://{INGRESS}/api/v1/callback/solved"
Sent = dict[str, Any]


def docker(*arguments: str, data: bytes | None = None) -> str:
    done = subprocess.run(["docker", *arguments], input=data, capture_output=True)
    assert done.returncode == 0, f"docker {arguments[0]}: {done.stderr.decode()}"
    return done.stdout.decode()


def manifest() -> dict[str, Any]:
    return yaml.safe_load(ROOT.joinpath("minigame.yaml").read_text())


def until(condition: Callable[[], Any], seconds: float, what: str) -> Any:
    deadline = time.monotonic() + seconds
    while not (result := condition()):
        assert time.monotonic() < deadline, f"after {seconds} s: {what}"
        time.sleep(0.05)
    return result


def port(container: str, inside: int) -> int:
    return int(docker("port", container, f"{inside}/tcp").splitlines()[0].rpartition(":")[2])


class Surroundings:
    """What is there before the game, once for all tests."""

    def __init__(self, image: str) -> None:
        self.tag = f"slide-puzzle-{secrets.token_hex(4)}"
        self.containers: list[str] = []
        self.networks = {name: f"{self.tag}-{name}" for name in ("proxy", "elsewhere")}
        for network in self.networks.values():
            docker("network", "create", "--internal", network)
        self.relays = {
            name: self._helper(image, "relay.py", network)
            for name, network in self.networks.items()
        }
        receiver = self._helper(image, "receiver.py", self.networks["elsewhere"], INGRESS)
        self._receiver = ("127.0.0.1", port(receiver, 9000))
        self.ports = {name: port(relay, 9000) for name, relay in self.relays.items()}
        until(self._up, 20, "the helpers do not answer")

    def _up(self) -> bool:
        try:
            self.received()
            return all(
                socket.create_connection(("127.0.0.1", one), timeout=1).close() is None
                for one in self.ports.values()
            )
        except OSError, ValueError, IndexError:
            return False

    def _helper(self, image: str, script: str, network: str, alias: str = "") -> str:
        """Published to this machine from the default network, and a member of the other one."""
        options = ["--detach", "--user=0", "--publish=127.0.0.1::9000"]
        code = Path(__file__).with_name(script).read_text()
        name = docker("run", *options, image, "python3", "-I", "-c", code).strip()
        self.containers.append(name)
        docker("network", "connect", *([f"--alias={alias}"] if alias else []), network, name)
        return name

    def subnet(self, network: str) -> str:
        line = "{{range .IPAM.Config}}{{.Subnet}}\n{{end}}"
        return docker("network", "inspect", f"--format={line}", self.networks[network]).strip()

    # --- the receiver -------------------------------------------------------------------------

    def _control(self, method: str, sent: Any = None) -> Any:
        content = b"" if sent is None else json.dumps(sent).encode()
        with socket.create_connection(self._receiver, timeout=5) as connection:
            head = f"{method} / HTTP/1.0\r\nContent-Length: {len(content)}\r\n\r\n"
            connection.sendall(head.encode() + content)
            return reply(read(connection)).json

    def received(self, sent: Sent | None = None) -> list[Any]:
        """Every request that arrived, or those with a team's token."""
        got: list[Any] = self._control("GET")
        return got if sent is None else [g for g in got if g[3]["token"] == token(sent)]

    def answers(self, sent: Sent, *statuses: int) -> None:
        self._control("POST", {"answers": {token(sent): statuses}})

    def down(self, is_down: bool) -> None:
        """Whether the ingress refuses the connection."""
        self._control("POST", {"down": is_down})

    def remove(self) -> None:
        for name in self.containers:
            docker("rm", "--force", "--volumes", name)
        for network in self.networks.values():
            docker("network", "rm", network)


def token(sent: Sent) -> str:
    return sent["callback"]["token"]


def read(connection: socket.socket) -> bytes:
    answer = b""
    while chunk := connection.recv(65536):
        answer += chunk
    return answer


def new_team(players: int = 2, **more: Any) -> Sent:
    return body(players, url=URL, **more)


@dataclass
class Container:
    image: str
    around: Surroundings
    pids: int | None = None
    files: dict[str, bytes] = field(default_factory=dict[str, bytes])
    credential: str = field(default_factory=lambda: secrets.token_hex(32))
    name: str = ""

    def start(self) -> None:
        self.launch()
        self.wait()

    def launch(self) -> None:
        """Started, and not waited for."""
        asked = manifest()["resources"]
        networks = self.around.networks
        self.name = docker(
            "create",
            *PROFILE,
            f"--cpus={asked['cpu']}",
            f"--memory={asked['memory']}",
            f"--pids-limit={self.pids or asked['pids']}",
            f"--network={networks['proxy']}",
            self.image,
        ).strip()[:12]
        docker("network", "connect", networks["elsewhere"], self.name)
        files = {
            "management-token": (self.credential.encode() + b"\n", 0o400),
            "proxy-subnets": (self.around.subnet("proxy").encode() + b"\n", 0o444),
            **{name: (content, 0o444) for name, content in self.files.items()},
        }
        docker("cp", "-", f"{self.name}:/", data=archive(files))
        docker("start", self.name)

    def wait(self) -> None:
        until(lambda: self.call("GET", "/internal/health", quiet=True).status == 200, 30, "health")

    def restart(self, *, kill: bool = True) -> None:
        docker("restart", "-t0" if kill else "-t10", self.name)
        self.wait()

    def remove(self) -> None:
        docker("rm", "--force", "--volumes", self.name)

    def logs(self) -> str:
        done = subprocess.run(["docker", "logs", self.name], capture_output=True, text=True)
        return done.stdout + done.stderr

    # --- over the network ---------------------------------------------------------------------

    def connect(self, source: str = "proxy") -> socket.socket:
        connection = socket.create_connection(("127.0.0.1", self.around.ports[source]), timeout=30)
        connection.sendall(f"{self.name}\n".encode())
        return connection

    def serves(self, connections: int) -> bool:
        """Each has a thread. The server's own are the main one, two that listen, the queue's."""
        threads = int(self.run("grep", "Threads", "/proc/1/status").split()[1])
        return threads == 1 + 2 + WORKERS + connections

    def settled(self, connections: int) -> None:
        """A place is given back a moment after its answer, and taken a moment after the call. Who
        counts places has to wait for that."""
        until(lambda: self.serves(connections), 10, f"not {connections} connections are served")

    def hold(self, count: int) -> list[socket.socket]:
        """So many connections of players that say nothing, all of them served."""
        self.settled(0)
        held = [self.connect() for _ in range(count)]
        self.settled(count)
        return held

    def call(
        self,
        method: str,
        path: str,
        sent: Any = None,
        headers: dict[str, str] | None = None,
        source: str = "elsewhere",
        quiet: bool = False,
    ) -> Reply:
        """`quiet`: an answer that does not come is status 0."""
        content = b"" if sent is None else json.dumps(sent).encode()
        said = {"Host": "game", "Content-Length": str(len(content)), **(headers or {})}
        lines = [f"{method} {path} HTTP/1.1", *(f"{k}: {v}" for k, v in said.items()), "", ""]
        with self.connect(source) as connection:
            connection.sendall("\r\n".join(lines).encode() + content)
            try:
                answer = read(connection)
            except OSError:
                answer = b""
        if quiet and not answer:
            return Reply(0, [], b"")
        return reply(answer)

    # --- the framework ------------------------------------------------------------------------

    def framework(self, method: str, path: str, sent: Any = None) -> tuple[int, Any]:
        answer = self.call(method, path, sent, {"Authorization": f"Bearer {self.credential}"})
        return answer.status, answer.json

    def status(self, sent: Sent) -> dict[str, Any] | None:
        """`None` for a team the instance does not know, which is `404` and nothing else."""
        status, answer = self.framework("GET", f"/internal/status?team_id={sent['team_id']}")
        if status == 404:
            return None
        assert status == 200, f"status answered {status}"
        assert answer.pop("team_id") == sent["team_id"]
        return answer

    def provision(self, *teams: Sent) -> None:
        for sent in teams:
            answer = self.framework("POST", "/internal/provision", sent)
            assert answer == (202, {"state": "provisioning"}), self.logs()
            assert self.status(sent) == {"state": "ready"}, self.logs()

    def provision_again(self, sent: Sent) -> None:
        """Whatever its status says."""
        answer = self.framework("POST", "/internal/provision", sent)
        assert answer == (202, {"state": "provisioning"}), self.logs()

    def teardown(self, sent: Sent) -> None:
        answer = self.framework("POST", "/internal/teardown", {"team_id": sent["team_id"]})
        assert answer == (200, {"state": "removed"}), self.logs()

    # --- players ------------------------------------------------------------------------------

    def play(
        self,
        sent: Sent,
        moves: Any = None,
        player: int = 0,
        *,
        source: str = "proxy",
        more: dict[str, str] | None = None,
    ) -> Reply:
        headers = {**who(sent, player), "Content-Type": "application/json", **(more or {})}
        if moves is None:
            return self.call("GET", "/api/state", None, headers, source)
        return self.call("POST", "/api/moves", moves, headers, source)

    def nearly(self, sent: Sent, player: int = 0) -> dict[str, Any]:
        """Played to one move before the end. The request that wins."""
        board = self.play(sent, player=player).json
        tiles = solve(board["tiles"])
        at = board["moves"]
        for start in range(0, len(tiles) - 1, 64):
            part = tiles[:-1][start : start + 64]
            answer = self.play(sent, {"from": at, "tiles": part}, player)
            assert answer.status == 200
            at += len(part)
        return {"from": at, "tiles": tiles[-1:]}

    def win(self, sent: Sent, player: int = 0) -> Reply:
        return self.play(sent, self.nearly(sent, player), player)

    def win_again(self, sent: Sent, player: int) -> Any:
        """Somebody goes on who does not know yet that the team has solved."""
        return self.play(sent, {"from": 0, "tiles": [1]}, player).json

    # --- inside -------------------------------------------------------------------------------

    def run(self, *argv: str, user: str = "990:990") -> str:
        """Beside the server, as its own user unless told otherwise."""
        done = subprocess.run(
            ["docker", "exec", f"--user={user}", self.name, *argv], capture_output=True, text=True
        )
        assert done.returncode == 0, f"{argv}: {done.stdout}{done.stderr}"
        return done.stdout.strip()

    def python(self, code: str, user: str = "990:990") -> str:
        return self.run("python3", "-I", "-c", code, user=user)

    def files_of_state(self) -> dict[str, str]:
        """Every file below the state: its mode and owner."""
        code = """
import os
for at, _, names in os.walk("/var/lib/game"):
    for path in [at, *(os.path.join(at, n) for n in names)]:
        s = os.stat(path)
        name = os.path.relpath(path, "/var/lib/game")
        print(name, oct(s.st_mode & 0o7777), f"{s.st_uid}:{s.st_gid}")
"""
        lines = [line.split(" ", 1) for line in self.python(code).splitlines()]
        return {name: rest for name, rest in lines if not name.endswith("health")}


def who(sent: Sent, player: int = 0) -> dict[str, str]:
    return {"X-Team-Id": sent["team_id"], "X-User-Id": sent["players"][player]["user_id"]}


def loot(sent: Sent) -> dict[str, Any]:
    wired = sent["rewards"].items()
    entries = [{"name": n, "type": e["type"], "value": e["value"]} for n, e in wired]
    return {"solved": True, "loot": entries}


def archive(files: dict[str, tuple[bytes, int]]) -> bytes:
    """Below `/run/gameframework`, as root's: what the framework's agent copies into a container."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        directory = tarfile.TarInfo("run/gameframework")
        directory.type, directory.mode = tarfile.DIRTYPE, 0o755
        tar.addfile(directory)
        for name, (content, mode) in files.items():
            entry = tarfile.TarInfo(f"run/gameframework/{name}")
            entry.size, entry.mode = len(content), mode
            tar.addfile(entry, io.BytesIO(content))
    return buffer.getvalue()
