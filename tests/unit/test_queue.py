import threading
import time
from collections.abc import Callable

import pytest

from game.queue import Queue
from tests.unit.fakes import Clock


def until(condition: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 5
    while not condition():
        assert time.monotonic() < deadline
        time.sleep(0.005)


def test_what_fails_is_tried_again_after_ever_longer_waits() -> None:
    clock, tried = Clock(), list[float]()

    def work(thing: str) -> bool:
        tried.append(clock.now - 1000)
        return len(tried) == 10

    queue = Queue(work, clock)
    queue.add("a")
    for _ in range(600):
        while queue.turn():
            pass
        clock.now += 1
    assert tried == [0, 1, 3, 7, 15, 31, 63, 123, 183, 243]


def test_a_thing_is_there_once_and_one_does_not_wait_for_another() -> None:
    clock, tried = Clock(), list[str]()

    def work(thing: str) -> bool:
        tried.append(thing)
        return thing != "never"

    queue = Queue(work, clock)
    queue.add("never")
    queue.add("never")
    queue.turn()
    queue.add("a")
    queue.add("b", wait=5)
    while queue.turn():
        pass
    assert tried == ["never", "a"]
    clock.now += 5
    while queue.turn():
        pass
    assert tried == ["never", "a", "never", "b"]


def test_what_comes_while_it_runs_is_done_afterwards() -> None:
    done = list[str]()

    def work(thing: str) -> bool:
        done.append(thing)
        if len(done) == 1:
            queue.add(thing)
        return True

    queue = Queue(work, Clock())
    queue.add("a")
    while queue.turn():
        pass
    assert done == ["a", "a"]


def test_something_new_does_not_wait_for_a_failure_to_be_due() -> None:
    clock, tried = Clock(), list[float]()

    def work(thing: str) -> bool:
        tried.append(clock.now - 1000)
        return False

    queue = Queue(work, clock)
    queue.add("a")
    queue.turn()
    clock.now += 0.5
    queue.add("a")
    queue.turn()
    assert tried == [0, 0.5]


def test_an_error_is_a_failure_and_its_text_is_not_said(capsys: pytest.CaptureFixture[str]) -> None:
    clock, tried = Clock(), list[str]()

    def work(thing: str) -> bool:
        tried.append(thing)
        if len(tried) == 1:
            raise RuntimeError("SECRET")
        return True

    queue = Queue(work, clock)
    queue.add("a")
    queue.turn()
    clock.now += 1
    queue.turn()
    assert tried == ["a", "a"]
    assert capsys.readouterr().out == "the queue goes on after RuntimeError\n"


def test_the_threads_do_what_is_due_when_it_is_due(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("game.queue.FIRST", 0.05)
    at, running, most = list[float](), list[str](), list[int]()
    lock = threading.Lock()

    def work(thing: str) -> bool:
        with lock:
            running.append(thing)
            most.append(len(running))
        time.sleep(0.05)
        with lock:
            running.remove(thing)
            if thing == "again":
                at.append(time.monotonic())
        return thing != "again" or len(at) == 2

    queue = Queue(work)
    queue.start(4)
    assert queue.alive()
    for thing in ("a", "b", "c", "d", "e"):
        queue.add(thing)
    queue.add("again")
    until(lambda: len(at) == 2 and not running)
    assert max(most) == 4
    queue.add("later", wait=0.1)
    until(lambda: len(most) == 8)


def test_a_queue_without_its_threads_is_not_alive(monkeypatch: pytest.MonkeyPatch) -> None:
    def work(thing: str) -> bool:
        return True

    queue = Queue(work)

    def ends() -> None:
        return

    monkeypatch.setattr(queue, "_serve", ends)
    queue.start(1)
    until(lambda: not queue.alive())
