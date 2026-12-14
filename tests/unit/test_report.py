"""The report against a real socket: what is sent, what of the answer is looked at, and for how
long."""

import json
import socket
import threading
import time
from collections.abc import Iterator
from typing import Any

import pytest

from game import report
from game.report import outcome, send


class Ingress:
    """Takes one call and answers with these bytes, each after its pause."""

    def __init__(self) -> None:
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.port = self.listener.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}/api/v1/callback/solved"
        self.got = b""
        self.calls = 0
        self.answer: list[tuple[float, bytes]] = []
        self.ended = threading.Event()
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self) -> None:
        while True:
            try:
                connection, _ = self.listener.accept()
            except OSError:
                return
            self.calls += 1
            with connection:
                self.got = connection.recv(65536)
                try:
                    for pause, said in self.answer:
                        time.sleep(pause)
                        connection.sendall(said)
                    connection.shutdown(socket.SHUT_WR)
                    connection.recv(1)
                except OSError:
                    pass
            self.ended.set()


@pytest.fixture
def ingress() -> Iterator[Ingress]:
    one = Ingress()
    yield one
    one.listener.close()


def test_what_is_sent_is_the_url_and_the_token_as_they_came(
    ingress: Ingress, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("http_proxy", "HTTP_PROXY", "all_proxy"):
        monkeypatch.setenv(name, "http://127.0.0.1:1")
    ingress.answer = [(0, b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n{}")]
    token = 'odd "token"\né'
    assert send(ingress.url, token) == 200
    head, _, body = ingress.got.partition(b"\r\n\r\n")
    assert head.decode().splitlines() == [
        "POST /api/v1/callback/solved HTTP/1.1",
        f"Host: 127.0.0.1:{ingress.port}",
        "Content-Type: application/json",
        f"Content-Length: {len(body)}",
        "Connection: close",
    ]
    assert json.loads(body) == {"token": token}


@pytest.mark.parametrize(
    ("rest", "target"),
    [("", "/"), ("/", "/"), ("//a/../b?c=%2F", "//a/../b?c=%2F"), ("?x=1", "/?x=1")],
)
def test_the_address_is_not_tidied_up(ingress: Ingress, rest: str, target: str) -> None:
    ingress.answer = [(0, b"HTTP/1.1 204 No Content\r\n\r\n")]
    assert send(f"http://127.0.0.1:{ingress.port}{rest}", "t") == 204
    assert ingress.got.startswith(f"POST {target} HTTP/1.1\r\n".encode())


@pytest.mark.parametrize(
    ("said", "status"),
    [
        (b"HTTP/1.1 200 OK\r\n", 200),
        (b"HTTP/1.0 503\r\n\r\n", 503),
        (b"HTTP/1.1 409 Conflict\r\nX: y\r\n\r\n{}", 409),
        (b"HTTP/1.1 302 Found\r\nLocation: /elsewhere\r\n\r\n", 302),
        (b"", None),
        (b"HTTP/1.1 200 OK", None),
        (b"HTTP/1.1 2000 OK\r\n", None),
        (b"HTTP/2 200\r\n", None),
        (b"nonsense\r\n", None),
        (b"HTTP/1.1 200 " + b"x" * 600 + b"\r\n", None),
    ],
)
def test_the_status_is_all_that_counts(ingress: Ingress, said: bytes, status: int | None) -> None:
    ingress.answer = [(0, said)]
    assert send(ingress.url, "t") == status
    time.sleep(0.02)
    assert ingress.calls == 1, "a redirect is not followed"


def test_no_more_than_a_little_of_the_answer_is_read(ingress: Ingress) -> None:
    """An endless answer costs nothing once the status is known."""
    ingress.answer = [(0, b"HTTP/1.1 200 OK\r\n\r\n"), *[(0, b"x" * 1_000_000)] * 50]
    began = time.monotonic()
    assert send(ingress.url, "t") == 200
    assert time.monotonic() - began < 1
    assert ingress.ended.wait(3), "the connection was closed, not read to the end"


def test_an_answer_that_drips_has_so_much_time_and_no_more(
    ingress: Ingress, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert report.SECONDS == 5
    monkeypatch.setattr(report, "SECONDS", 0.3)
    ingress.answer = [(0.1, bytes([one])) for one in b"HTTP/1.1 200 OK\r\n"]
    began = time.monotonic()
    assert send(ingress.url, "t") is None
    assert time.monotonic() - began < 0.6


def test_a_name_that_is_not_found_in_time_is_no_answer(
    ingress: Ingress, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing can end a lookup. It goes on without whoever asked, and only so many do."""
    ended, looking = threading.Event(), list[int]()

    def hangs(*_: Any, **__: Any) -> Any:
        looking.append(1)
        ended.wait(10)
        raise OSError

    def no_thread(*_: Any, **__: Any) -> Any:
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(report, "SECONDS", 0.2)
    with monkeypatch.context() as patch:
        patch.setattr(report.threading, "Thread", no_thread)
        assert [send(ingress.url, "t") for _ in range(6)] == [None] * 6, "and takes no place"
    with monkeypatch.context() as patch:
        patch.setattr(socket, "getaddrinfo", hangs)
        began = time.monotonic()
        for _ in range(6):
            assert send(ingress.url, "t") is None
        assert time.monotonic() - began < 2
        assert len(looking) == 4
        ended.set()
    ingress.answer = [(0, b"HTTP/1.1 200 OK\r\n")]
    deadline = time.monotonic() + 5
    while send(ingress.url, "t") != 200:
        assert time.monotonic() < deadline, "the places are free again"


def test_nobody_there_is_no_answer(ingress: Ingress, monkeypatch: pytest.MonkeyPatch) -> None:
    ingress.listener.close()
    assert send(ingress.url, "t") is None
    assert send("http://name.invalid/x", "t") is None
    monkeypatch.setattr(report, "SECONDS", 0.0)
    assert send(ingress.url, "t") is None


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (200, "reported"),
        (204, "reported"),
        (400, "refused"),
        (401, "refused"),
        (404, "refused"),
        (409, "refused"),
        (499, "refused"),
        (100, None),
        (301, None),
        (500, None),
        (503, None),
        (None, None),
    ],
)
def test_what_an_answer_means(status: int | None, expected: str | None) -> None:
    assert outcome(status) == expected
