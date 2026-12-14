"""Stands in one of the game's networks and passes on what a test says, byte by byte. The first
line names the container to speak to. Runs in a container of its own."""

import contextlib
import socket
import threading


def pump(source: socket.socket, target: socket.socket) -> None:
    with contextlib.suppress(OSError):
        while chunk := source.recv(65536):
            target.sendall(chunk)
    for one, how in ((target, socket.SHUT_WR), (source, socket.SHUT_RD)):
        with contextlib.suppress(OSError):
            one.shutdown(how)


def serve(test: socket.socket) -> None:
    with test, contextlib.suppress(OSError):
        name = b""
        while not name.endswith(b"\n"):
            one = test.recv(1)
            if not one:
                return
            name += one
        with socket.create_connection((name.decode().strip(), 8000), timeout=5) as game:
            game.settimeout(None)
            there = threading.Thread(target=pump, args=(test, game), daemon=True)
            there.start()
            pump(game, test)
            there.join(5)


if __name__ == "__main__":
    listener = socket.create_server(("0.0.0.0", 9000), backlog=512)
    while True:
        threading.Thread(target=serve, args=(listener.accept()[0],), daemon=True).start()
