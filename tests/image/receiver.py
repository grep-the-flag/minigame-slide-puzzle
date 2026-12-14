"""Plays the framework's callback ingress. It answers a report with what the test has laid out for
its token, and then with the last of that. Runs in a container of its own."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

got: list[list[Any]] = []
answers: dict[str, list[int]] = {}
state = {"down": False}
lock = threading.Lock()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        return

    def sent(self) -> Any:
        return json.loads(self.rfile.read(int(self.headers["Content-Length"])))

    def say(self, status: int, said: Any = None) -> None:
        content = json.dumps(said).encode()
        self.send_response(status)
        if status == 302:
            self.send_header("Location", f"http://{self.headers['Host']}/elsewhere")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)


class Ingress(Handler):
    def do_POST(self) -> None:
        sent = self.sent()
        with lock:
            if state["down"]:
                self.close_connection = True
                return None
            got.append([self.command, self.headers["Host"], self.path, sent])
            laid = answers.get(sent["token"], [200])
            status = laid.pop(0) if len(laid) > 1 else laid[0]
        return self.say(status)


class Control(Handler):
    """For the test."""

    def do_GET(self) -> None:
        with lock:
            self.say(200, got)

    def do_POST(self) -> None:
        sent = self.sent()
        with lock:
            answers.update(sent.get("answers", {}))
            state["down"] = sent.get("down", state["down"])
        self.say(200)


if __name__ == "__main__":
    control = ThreadingHTTPServer(("0.0.0.0", 9000), Control)
    threading.Thread(target=control.serve_forever, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", 80), Ingress).serve_forever()
