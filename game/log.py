"""What the operator reads. No line ever holds a token, a reward, a board or a player's id."""

import sys


def log(line: str) -> None:
    sys.stdout.write(f"{line}\n")  # one write: the threads' lines do not mix
    sys.stdout.flush()
