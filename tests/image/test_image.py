"""What is in the image, and what the process in it may do."""

import json

import pytest

from tests.image.container import ROOT, Container, docker

NOBODY = "0000000000000000"


def status(game: Container) -> dict[str, list[str]]:
    lines = game.run("cat", "/proc/1/status").splitlines()
    return {name: rest.split() for name, _, rest in (line.partition(":") for line in lines)}


def test_the_server_is_not_root_and_holds_no_capability(shared: Container) -> None:
    """It starts as root to read the management token, and gives that up before it listens."""
    said = status(shared)
    assert said["Uid"] == said["Gid"] == ["990"] * 4
    assert said["Groups"] == []
    assert [said[f"Cap{kind}"] for kind in ("Inh", "Prm", "Eff", "Amb")] == [[NOBODY]] * 4
    assert said["NoNewPrivs"] == ["1"]
    threads = shared.python(
        "import os\n"
        "for t in os.listdir('/proc/1/task'):\n"
        "    print(*[l.split()[1] for l in open(f'/proc/1/task/{t}/status')"
        " if l.startswith(('Uid', 'CapPrm'))])"
    )
    assert set(threads.splitlines()) == {f"990 {NOBODY}"}
    assert len(threads.splitlines()) >= 7


def test_the_server_is_the_containers_one_process(shared: Container) -> None:
    pids = shared.python(
        "import os\n"
        "print([p for p in os.listdir('/proc') if p.isdigit() and int(p) != os.getpid()])"
    )
    assert pids == "['1']"
    command = shared.run("cat", "/proc/1/cmdline").replace("\0", " ").strip()
    assert command == "/usr/local/bin/python3 -I /opt/game"


def test_the_servers_user_can_write_its_state_and_nothing_else(shared: Container) -> None:
    found = shared.python(
        """
import os
for at, names, files in os.walk("/"):
    if at in ("/proc", "/sys"):
        names.clear()
        continue
    for path in [at, *(os.path.join(at, n) for n in files)]:
        if not os.path.islink(path) and os.access(path, os.W_OK):
            print(path)
"""
    ).splitlines()
    state = [path for path in found if path.startswith("/var/lib/game")]
    assert "/var/lib/game" in state
    others = [path for path in found if path not in state and not path.startswith("/dev/")]
    assert others == []
    devices = {"/dev/null", "/dev/zero", "/dev/full", "/dev/random", "/dev/urandom", "/dev/tty"}
    assert {p for p in found if p.startswith("/dev/")} <= devices | {"/dev/ptmx", "/dev/pts/ptmx"}


def test_the_servers_user_cannot_read_the_credential(shared: Container) -> None:
    said = shared.python(
        "import os\n"
        "try: open('/run/gameframework/management-token')\n"
        "except PermissionError: print('closed')"
    )
    assert said == "closed"


@pytest.fixture(scope="module")
def inside(image: str) -> str:
    """Every file of the image."""
    return docker("run", "--rm", "--network=none", image, "find", "/", "-xdev", "-type", "f")


def test_the_image_carries_no_installer(image: str, inside: str) -> None:
    names = [path.rpartition("/")[2] for path in inside.splitlines()]
    assert not [n for n in names if n.startswith("pip") or n.endswith(".whl")]
    assert "ensurepip" not in inside
    for module in ("pip", "ensurepip"):
        said = docker(
            "run",
            "--rm",
            "--network=none",
            image,
            "python3",
            "-c",
            f"try: import {module}\nexcept ModuleNotFoundError as e: print(e.name)",
        )
        assert said == f"{module}\n"


def test_no_program_lends_its_owners_rights(image: str) -> None:
    command = ["find", "/", "-xdev", "(", "-perm", "-4000", "-o", "-perm", "-2000", ")"]
    assert docker("run", "--rm", "--network=none", image, *command) == ""


def test_the_image_holds_the_game_and_nothing_of_the_repository(inside: str) -> None:
    ours = {path for path in inside.splitlines() if path.startswith("/opt/")}
    code = {path for path in ours if "__pycache__" not in path}
    expected = {f"/opt/game/game/{path.name}" for path in (ROOT / "game").glob("*.py")}
    expected |= {f"/opt/game/web/{path.name}" for path in (ROOT / "web").iterdir()}
    assert code == expected | {"/opt/game/__main__.py"}
    assert not [p for p in inside.splitlines() if p.endswith((".md", "node", "package.json"))]


def test_how_the_image_is_started(image: str) -> None:
    config = json.loads(docker("image", "inspect", "--format={{json .Config}}", image))
    assert config["Cmd"] == ["/usr/local/bin/python3", "-I", "/opt/game"]
    assert not config.get("Entrypoint")
    assert not config.get("User"), "it needs root for one moment"
    assert list(config["ExposedPorts"]) == ["8000/tcp"]
    assert "Healthcheck" not in config
    names = {variable.partition("=")[0] for variable in config["Env"]}
    assert names <= {"PATH", "LANG", "GPG_KEY", "PYTHON_VERSION", "PYTHON_SHA256"}


def test_the_container_ends_with_the_server(game: Container) -> None:
    docker("kill", "--signal=KILL", game.name)
    assert docker("inspect", "--format={{.State.Running}}", game.name) == "false\n"
