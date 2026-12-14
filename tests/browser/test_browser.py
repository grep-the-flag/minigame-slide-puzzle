"""Starts the game and a container with a browser in the proxy's network, and lets the browser play.
What it checks is in `inside.py`, which runs there: nothing of a browser is needed on this machine.

    uv run pytest tests/browser"""

import json
import os
import subprocess
from pathlib import Path

from tests.image.container import ROOT, Container, Surroundings, docker, new_team

HERE = Path(__file__).parent
TEAMS = 16  # more than there are checks: each takes teams of its own


def test_the_page_in_a_browser(shared: Container, around: Surroundings) -> None:
    teams = [new_team() for _ in range(TEAMS)]
    unheard, refused = new_team(), new_team()
    around.answers(unheard, 503)
    around.answers(refused, 409)
    shared.provision(*teams, unheard, refused)
    docker("build", "--quiet", "--tag=slide-puzzle-browser:test", str(HERE))
    shots = os.environ.get("SHOTS")  # a directory for pictures of the page, for who wants to look
    command = [
        "docker",
        "run",
        "--rm",
        "--init",
        "--ipc=host",
        f"--network={shared.around.networks['proxy']}",
        f"--env=GAME={shared.name}",
        f"--env=TEAMS={json.dumps(teams)}",
        f"--env=UNHEARD={json.dumps(unheard)}",
        f"--env=REFUSED={json.dumps(refused)}",
        f"--volume={ROOT / 'ci/solve.py'}:/checks/solve.py:ro",
        *([f"--volume={shots}:/shots", "--env=SHOTS=/shots"] if shots else []),
        "slide-puzzle-browser:test",
    ]
    done = subprocess.run(command, capture_output=True, text=True)
    print(done.stdout + done.stderr)
    assert done.returncode == 0
    assert " passed" in done.stdout
    assert "skipped" not in done.stdout
    assert len(around.received(unheard)) >= 2, "it was sent again while the page was looked at"
    assert len(around.received(refused)) == 1
    detail = {"report": "refused", "status": 409}
    assert shared.status(refused) == {"state": "ready", "detail": detail}
