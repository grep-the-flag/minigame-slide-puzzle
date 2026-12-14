"""What teams are still owed, and when it is tried again.

The framework stops asking at some point, and for a team that is playing it does not even start
to. So whatever failed is tried again here until it is done."""

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

from game.log import log

FIRST = 1.0  # seconds, doubled after every failure
LONGEST = 60.0


@dataclass
class _Entry:
    due: float
    wait: float  # after the next failure
    running: bool = False
    again: bool = False  # something new came while it ran


class Queue[T]:
    """One entry for each thing, and one worker at a time for each entry. `work` says whether
    nothing is left to do."""

    def __init__(self, work: Callable[[T], bool], clock: Callable[[], float] = time.monotonic):
        self._work = work
        self._clock = clock
        self._entries: dict[T, _Entry] = {}
        self._changed = threading.Condition()
        self._threads: list[threading.Thread] = []

    def start(self, threads: int) -> None:
        for _ in range(threads):
            thread = threading.Thread(target=self._serve, daemon=True)
            thread.start()
            self._threads.append(thread)

    def alive(self) -> bool:
        return all(thread.is_alive() for thread in self._threads)

    def add(self, thing: T, wait: float = 0.0) -> None:
        """Due after `wait` seconds: at once for what was never tried."""
        with self._changed:
            entry = self._entries.get(thing)
            if entry is None:
                self._entries[thing] = _Entry(self._clock() + wait, FIRST)
            elif entry.running:
                entry.again = True
            else:
                entry.due = min(entry.due, self._clock() + wait)
            self._changed.notify()

    def turn(self) -> bool:
        """Do one thing that is due, if there is one."""
        with self._changed:
            thing = self._next()
            if thing is None:
                return False
            entry = self._entries[thing]
            entry.running, entry.again = True, False
        try:
            done = self._work(thing)
        except Exception as error:  # its text could quote what it worked on
            log(f"the queue goes on after {type(error).__name__}")
            done = False
        with self._changed:
            entry.running = False
            if entry.again:
                entry.due = self._clock()
            elif done:
                del self._entries[thing]
            else:
                entry.due = self._clock() + entry.wait
                entry.wait = min(entry.wait * 2, LONGEST)
            self._changed.notify()
        return True

    def _next(self) -> T | None:
        waiting = [
            (entry.due, thing) for thing, entry in self._entries.items() if not entry.running
        ]
        due, thing = min(waiting, key=lambda pair: pair[0], default=(0.0, None))
        return thing if due <= self._clock() else None

    def _serve(self) -> None:
        while True:
            if not self.turn():
                with self._changed:
                    if self._next() is None:
                        self._changed.wait(self._idle())

    def _idle(self) -> float | None:
        dues = [entry.due for entry in self._entries.values() if not entry.running]
        return max(0.0, min(dues) - self._clock()) if dues else None
