"""The page in a real browser. Runs inside the browser's container, in the proxy's network.

`Door` stands for the proxy: TLS ends there. It lets everybody in as the player it is set to, which
is the most a page of another game could hope for, and it can be shut like the framework's. The game
is `game.event.test`; `other.event.test` is another game of the same event."""

import http.client
import json
import os
import re
import ssl
import subprocess
import threading
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest
from playwright.sync_api import Browser, Page, expect, sync_playwright
from solve import solve

GAME = os.environ["GAME"]
TEAMS: list[dict[str, Any]] = json.loads(os.environ["TEAMS"])
UNHEARD = json.loads(os.environ["UNHEARD"])  # the framework answers its report with `503`
REFUSED = json.loads(os.environ["REFUSED"])  # and this one's with `409`
SHOTS = os.environ.get("SHOTS")
KEYPAIR, TOKEN = "player_ssh_keypair", "slide_puzzle_solution_flag"
AT, OTHER = "https://game.event.test", "https://other.event.test"
ARROWS = {4: "ArrowUp", -4: "ArrowDown", 1: "ArrowLeft", -1: "ArrowRight"}


def certificate() -> ssl.SSLContext:
    """For `*.event.test`, by nobody the browser knows: it is told not to mind."""
    key, cert = "/tmp/key.pem", "/tmp/cert.pem"
    asked = ["-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes", "-days", "2"]
    names = ["-subj", "/CN=event.test", "-addext", "subjectAltName=DNS:*.event.test"]
    command = ["openssl", "req", "-x509", *asked, *names, "-keyout", key, "-out", cert]
    subprocess.run(command, check=True, capture_output=True)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    return context


TLS = certificate()


class Door:
    def __init__(self, team: dict[str, Any]) -> None:
        self.team = team
        self.player = 0
        self.shut = False
        self.shut_after_the_win = False
        self.broken = False
        self.refused = 0  # requests that found it shut, and have their answer
        self.seen: list[tuple[str, str, dict[str, str]]] = []
        self.evil = ""  # the page of the other game
        self.server = ThreadingHTTPServer(("127.0.0.1", 443), self._handler())
        self.server.socket = TLS.wrap_socket(self.server.socket, server_side=True)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def who(self, player: int) -> dict[str, str]:
        user = self.team["players"][player]["user_id"]
        return {"X-Team-Id": self.team["team_id"], "X-User-Id": user}

    def ask(
        self, method: str, path: str, sent: bytes | None, headers: dict[str, str]
    ) -> tuple[int, list[tuple[str, str]], bytes]:
        connection = http.client.HTTPConnection(GAME, 8000, timeout=20)
        connection.request(method, path, sent, headers)
        answer = connection.getresponse()
        return answer.status, answer.getheaders(), answer.read()

    def state(self, player: int = 0) -> dict[str, Any]:
        """What the server holds, whatever the page shows."""
        return json.loads(self.ask("GET", "/api/state", None, self.who(player))[2])

    def move(self, *tiles: int, player: int = 0) -> dict[str, Any]:
        sent = json.dumps({"from": self.state(player)["moves"], "tiles": tiles}).encode()
        headers = {**self.who(player), "Content-Type": "application/json"}
        status, _, answer = self.ask("POST", "/api/moves", sent, headers)
        assert status == 200
        return json.loads(answer)

    def nearly(self, player: int = 0) -> int:
        """One move before the end. The tile that wins."""
        moves = solve(self.state(player)["tiles"])
        for at in range(0, len(moves) - 1, 64):
            self.move(*moves[:-1][at : at + 64], player=player)
        return moves[-1]

    def _handler(door) -> type[BaseHTTPRequestHandler]:  # noqa: N805
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def any(self) -> None:
                sent = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                if self.headers["Host"].startswith("other."):
                    return self.say(200, [("Content-Type", "text/html")], door.evil.encode())
                said = {k: v for k, v in self.headers.items() if not k.lower().startswith("x-")}
                door.seen.append((self.command, self.path, said))
                if door.broken:
                    return self.say(502, [], b"Bad Gateway")
                if door.shut:
                    problem = json.dumps({"code": "forward_auth_denied"}).encode()
                    self.say(403, [("Content-Type", "application/problem+json")], problem)
                    door.refused += 1
                    return None
                status, headers, content = door.ask(
                    self.command, self.path, sent, {**said, **door.who(door.player)}
                )
                if door.shut_after_the_win and b'"solved": true' in content:
                    door.shut = True
                return self.say(status, headers, content)

            do_GET = do_POST = do_OPTIONS = any

            def say(self, status: int, headers: list[tuple[str, str]], content: bytes) -> None:
                self.send_response(status)
                for name, value in headers:
                    if name.lower() not in ("content-length", "connection"):
                        self.send_header(name, value)
                self.send_header("Content-Length", str(len(content)))
                self.end_headers()
                self.wfile.write(content)

        return Handler


@pytest.fixture(scope="session")
def browser() -> Iterator[Browser]:
    with sync_playwright() as playwright:
        one = playwright.chromium.launch(args=["--host-resolver-rules=MAP *.event.test 127.0.0.1"])
        yield one
        one.close()


@pytest.fixture
def door(request: pytest.FixtureRequest) -> Iterator[Door]:
    """For a team of its own, or for the one a check names."""
    one = Door(getattr(request, "param", None) or TEAMS.pop())
    yield one
    one.server.shutdown()
    one.server.server_close()


def opened(browser: Browser, door: Door, **more: Any) -> Page:
    """The page, with what the browser complains about kept in `page.complaints`."""
    context = browser.new_context(
        locale=more.pop("locale", "en-US"), ignore_https_errors=True, **more
    )
    page = context.new_page()
    page.complaints = []  # type: ignore[attr-defined]
    page.on("pageerror", lambda error: page.complaints.append(str(error)))
    page.on(
        "console",
        lambda said: (
            page.complaints.append(said.text)
            if said.type == "error" and "Failed to load resource" not in said.text
            else None
        ),
    )
    return page


@pytest.fixture
def page(browser: Browser, door: Door) -> Iterator[Page]:
    one = opened(browser, door)
    one.goto(AT)
    expect(one.locator("#game")).to_be_visible()
    yield one
    assert one.complaints == []  # type: ignore[attr-defined]
    one.context.close()


def until(page: Page, condition: Callable[[], bool], what: str) -> None:
    """For what happens at the door and cannot be seen on the page."""
    for _ in range(200):
        if condition():
            return
        page.wait_for_timeout(50)
    raise AssertionError(f"after 10 s: {what}")


def tile(page: Page, number: int) -> Any:
    return page.locator("#board").get_by_text(str(number), exact=True)


def fields(page: Page) -> list[str]:
    return [one.input_value() for one in page.locator("#loot textarea").all()]


def rewards(door: Door) -> list[str]:
    pair = door.team["rewards"][KEYPAIR]["value"]
    return [pair["private_key"], pair["public_key"], door.team["rewards"][TOKEN]["value"]]


def picture(page: Page, name: str) -> None:
    if SHOTS:
        page.screenshot(path=f"{SHOTS}/{name}.png", full_page=True)


# --- playing ------------------------------------------------------------------------------------


def test_it_is_played_to_the_win_with_the_mouse(page: Page, door: Door) -> None:
    picture(page, "board")
    moves = solve(door.state()["tiles"])
    for number in moves:
        tile(page, number).click()
    expect(page.locator("#won")).to_be_visible()
    expect(page.locator("#game")).to_be_hidden()
    assert fields(page) == rewards(door)
    picture(page, "won")


def test_it_is_played_to_the_win_with_the_keyboard(page: Page, door: Door) -> None:
    cells = door.state()["tiles"]
    for number in solve(cells):
        gap, at = cells.index(0), cells.index(number)
        page.keyboard.press(ARROWS[at - gap])
        cells[gap], cells[at] = number, 0
    expect(page.locator("#won")).to_be_visible()
    expect(page.locator("#won h2")).to_be_focused()


def test_a_tile_that_cannot_move_does_not(page: Page, door: Door) -> None:
    board = door.state()
    stuck = page.locator("#board button[aria-disabled=true]")
    assert stuck.count() >= 11
    stuck.first.click(force=True)
    expect(page.locator("#moves")).to_have_text("0")
    assert door.state() == board


def test_after_the_winning_answer_nothing_more_is_needed(page: Page, door: Door) -> None:
    """Access ends with the accepted report, which can be at once."""
    last = door.nearly()
    page.reload()
    page.context.grant_permissions(["clipboard-read", "clipboard-write"], origin=AT)
    door.shut_after_the_win = True
    tile(page, last).click()
    expect(page.locator("#won")).to_be_visible()
    seen = len(door.seen)
    assert fields(page) == rewards(door)
    with page.expect_download() as download:
        page.get_by_role("button", name="Save as file").click()
    assert download.value.suggested_filename == KEYPAIR
    with open(download.value.path(), "rb") as file:
        assert file.read() == rewards(door)[0].encode()
    page.locator("#language").click()
    expect(page.locator("#won h2")).to_have_text("Dein Team hat das Puzzle gelöst")
    assert fields(page) == rewards(door)
    page.wait_for_timeout(16_000)  # longer than it waits before it looks again
    expect(page.locator("#won")).to_be_visible()
    expect(page.locator("#closed")).to_be_hidden()
    assert door.seen[seen:] == []


@pytest.mark.parametrize("door", [None, UNHEARD, REFUSED], indirect=True, ids=["", "503", "409"])
def test_the_loot_promises_no_more_than_is_true(page: Page, door: Door) -> None:
    """Whether the framework has taken the report, has not yet, or never will."""
    last = door.nearly()
    page.reload()
    tile(page, last).click()
    expect(page.locator("#won")).to_be_visible()
    page.wait_for_timeout(2_000)  # it is reported meanwhile, and once more where that failed
    expect(page.locator("#won")).to_be_visible()
    assert fields(page) == rewards(door)
    with page.expect_download() as download:
        page.get_by_role("button", name="Save as file").click()
    with open(download.value.path(), "rb") as file:
        assert file.read() == rewards(door)[0].encode()
    said = page.locator("#won").inner_text()
    assert "Save it now" in said
    assert "Once the event has recorded the solve, and while it runs" in said
    assert "nothing to enter" in said


# --- the server has the last word ---------------------------------------------------------------


def test_moves_made_elsewhere_are_taken_over(page: Page, door: Door) -> None:
    board = door.state()
    gap = board["tiles"].index(0)
    near = board["tiles"][gap - 4 if gap >= 4 else gap + 4]
    after = door.move(near, near, near)  # another tab of the same player
    tile(page, near).click()
    expect(page.locator("#moves")).to_have_text(str(after["moves"]))
    expect(tile(page, near)).to_have_attribute("aria-disabled", "false")
    assert door.state() == after


def test_moves_wait_for_the_connection(page: Page, door: Door) -> None:
    moves = solve(door.state()["tiles"])[:6]
    door.broken = True
    for number in moves:
        tile(page, number).click()
    expect(page.locator("#moves")).to_have_text("6")
    expect(page.locator("#trouble")).to_have_text(re.compile("No connection"), timeout=10_000)
    assert door.state()["moves"] == 0
    door.broken = False
    expect(page.locator("#trouble")).to_have_text("", timeout=10_000)
    assert door.state()["moves"] == 6


def test_a_teammates_win_is_seen_while_the_door_is_open(page: Page, door: Door) -> None:
    door.move(door.nearly(1), player=1)
    expect(page.locator("#won")).to_be_visible(timeout=20_000)
    assert fields(page) == rewards(door)


# --- the closed door ----------------------------------------------------------------------------


def test_a_closed_door_says_what_may_be_and_promises_nothing(page: Page, door: Door) -> None:
    last = door.nearly(1)
    door.shut = True  # first: the page must not look in between
    assert door.move(last, player=1)["solved"] is True
    page.keyboard.press("ArrowUp")
    page.keyboard.press("ArrowDown")
    expect(page.locator("#closed")).to_be_visible(timeout=20_000)
    said = page.locator("main").inner_text()
    assert "may have finished it, or the event is paused" in said
    assert "key" not in said.lower()
    assert page.locator("#loot textarea").count() == 0
    picture(page, "closed")


def test_after_a_pause_it_goes_on_where_it_was(page: Page, door: Door) -> None:
    board = door.state()
    door.shut = True
    number = solve(board["tiles"])[0]
    tile(page, number).click()
    expect(page.locator("#closed")).to_be_visible()
    page.get_by_role("button", name="Try again").click()
    until(page, lambda: door.refused == 2, "the second request has not been refused")
    expect(page.locator("#closed")).to_be_visible()
    door.shut = False
    page.get_by_role("button", name="Try again").click()
    expect(page.locator("#game")).to_be_visible()
    assert door.state() == board
    tile(page, number).click()
    expect(page.locator("#moves")).to_have_text("1")


# --- language and shape -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("locale", "title"),
    [("de-CH", "Schiebepuzzle"), ("en-GB", "Slide Puzzle"), ("fr", "Slide Puzzle")],
)
def test_the_browsers_language_is_taken_until_another_is_chosen(
    browser: Browser, door: Door, locale: str, title: str
) -> None:
    page = opened(browser, door, locale=locale)
    page.goto(AT)
    expect(page.locator("h1")).to_have_text(title)
    expect(page.locator("html")).to_have_attribute("lang", "de" if locale == "de-CH" else "en")
    page.locator("#language").click()
    other = {"Schiebepuzzle": "Slide Puzzle", "Slide Puzzle": "Schiebepuzzle"}[title]
    expect(page.locator("h1")).to_have_text(other)
    page.reload()
    expect(page.locator("h1")).to_have_text(other)
    assert page.context.cookies() == []
    assert page.complaints == []  # type: ignore[attr-defined]
    page.context.close()


def test_it_fits_a_phone(browser: Browser, door: Door) -> None:
    page = opened(browser, door, viewport={"width": 360, "height": 640}, locale="de-CH")
    page.goto(AT)
    expect(page.locator("#game")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth") <= 360
    assert tile(page, 1).bounding_box()["width"] >= 44
    picture(page, "phone")
    page.context.close()


# --- another game of the event ------------------------------------------------------------------

EVIL = """<!doctype html><script>
const win = JSON.stringify({from: FROM, tiles: [LAST]});
const game = "GAME";
const got = [];
async function attack() {
  const ways = {
    plain: () => fetch(game + "/api/moves", {method: "POST", mode: "no-cors",
      credentials: "include", headers: {"Content-Type": "text/plain"}, body: win}),
    blob: () => fetch(game + "/api/moves", {method: "POST", mode: "no-cors",
      credentials: "include", body: new Blob([win])}),
    json: () => fetch(game + "/api/moves", {method: "POST", credentials: "include",
      headers: {"Content-Type": "application/json"}, body: win}),
    look: () => fetch(game + "/api/state", {credentials: "include"}),
    blind: () => fetch(game + "/api/state", {mode: "no-cors", credentials: "include"}),
  };
  for (const [name, way] of Object.entries(ways)) {
    try { const r = await way(); got.push([name, r.type, await r.text()]); }
    catch (e) { got.push([name, "refused", ""]); }
  }
  navigator.sendBeacon(game + "/api/moves", new Blob([win], {type: "text/plain"}));
  const form = document.createElement("form");
  form.method = "POST"; form.action = game + "/api/moves"; form.enctype = "text/plain";
  form.target = "frame";
  const input = document.createElement("input");
  input.name = win.slice(0, -1) + ',"x":"'; input.value = '"}';
  form.append(input); document.body.append(form); form.submit();
  for (const path of ["/api/state", "/app.js"]) {
    const script = document.createElement("script");
    script.src = game + path; document.body.append(script);
  }
  await new Promise(r => setTimeout(r, 800));
  return got;
}
</script><body><iframe name="frame"></iframe><iframe id="page" src="GAME/"></iframe>"""


def test_a_page_of_another_game_moves_nothing_and_reads_nothing(
    browser: Browser, door: Door
) -> None:
    last = door.nearly()
    before = door.state()
    assert before["solved"] is False
    door.evil = (
        EVIL.replace("FROM", str(before["moves"])).replace("LAST", str(last)).replace("GAME", AT)
    )
    page = browser.new_context(ignore_https_errors=True).new_page()
    page.goto(OTHER)
    got = page.evaluate("attack()")
    asked: list[tuple[str, str]] = []

    def arrived() -> bool:
        asked[:] = [(m, p) for m, p, _ in door.seen]
        return asked.count(("POST", "/api/moves")) >= 4

    until(page, arrived, "the requests did not all arrive")
    sites = {h.get("Sec-Fetch-Site") for _, p, h in door.seen if p.startswith("/api/")}
    assert sites == {"same-site"}, "why `SameSite` does not stop them"
    assert ("OPTIONS", "/api/moves") in asked
    assert ("GET", "/api/state") in asked
    assert door.state() == before
    assert len(got) == 5
    for _, kind, text in got:
        assert kind in ("opaque", "refused")
        assert text == ""
    frame = next(f for f in page.frames if f != page.main_frame and f.name != "frame")
    assert "game.event.test" not in frame.url or frame.locator("#board").count() == 0
    page.context.close()
