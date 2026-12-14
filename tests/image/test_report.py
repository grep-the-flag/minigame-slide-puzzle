"""The callback against a receiver that answers what the test wants (SDK contract §5.3)."""

import copy
import time
from collections.abc import Callable

import pytest

from tests.image.container import Container, Surroundings, loot, new_team, token, until


def test_a_report_is_sent_again_until_it_is_taken(shared: Container, around: Surroundings) -> None:
    busy, elsewhere = new_team(1), new_team(1)
    around.answers(busy, 503, 503, 200)
    around.answers(elsewhere, 302, 302, 200)
    shared.provision(busy, elsewhere)
    for sent in (busy, elsewhere):
        assert shared.win(sent).json == loot(sent)
    for sent in (busy, elsewhere):
        until(lambda s=sent: len(around.received(s)) == 3, 10, "after 1 s and 2 s more")
    time.sleep(4.5)  # the next one would have come after 4 s
    for sent in (busy, elsewhere):
        got = around.received(sent)
        assert len(got) == 3
        assert {(method, host, path) for method, host, path, _ in got} == {
            ("POST", "callback.event.test", "/api/v1/callback/solved")
        }, "a redirect leads nowhere"
        assert shared.status(sent) == {"state": "ready"}


def test_a_refusal_is_final_also_after_a_restart(game: Container, around: Surroundings) -> None:
    sent = new_team(1)
    around.answers(sent, 409, 200)
    game.provision(sent)
    game.win(sent)
    refused = {"state": "ready", "detail": {"report": "refused", "status": 409}}
    until(lambda: game.status(sent) == refused, 5, "the refusal is not in the status")
    time.sleep(1.5)
    game.restart()
    assert game.status(sent) == refused
    game.provision_again(sent)
    time.sleep(1.5)
    assert len(around.received(sent)) == 1
    assert game.play(sent).json == loot(sent)


def test_a_report_still_pending_at_a_restart_arrives_afterwards(
    game: Container, around: Surroundings
) -> None:
    sent = new_team(1)
    game.provision(sent)
    last = game.nearly(sent)
    around.down(True)
    try:
        assert game.play(sent, last).json == loot(sent)
        until(lambda: "sent again" in game.logs(), 8, "no first attempt")
        game.restart()
        assert game.play(sent).json == loot(sent)
        assert around.received(sent) == []
    finally:
        around.down(False)
    until(lambda: around.received(sent), 10, "the report did not arrive")
    time.sleep(1)
    game.restart()
    time.sleep(1)
    assert [got[3] for got in around.received(sent)] == [{"token": token(sent)}]


def test_another_token_is_another_attempt(shared: Container, around: Surroundings) -> None:
    sent = new_team(1)
    around.answers(sent, 503)
    shared.provision(sent)
    assert shared.win(sent).json["solved"]
    until(lambda: around.received(sent), 5, "no report")
    again = copy.deepcopy(sent)
    again["callback"]["token"] = f"{token(sent)}-2"
    shared.provision(again)
    heard = len(around.received(sent))
    board = shared.play(again).json
    assert (board["solved"], board["moves"]) == (False, 0)
    assert shared.win(again).json == loot(sent)
    until(lambda: around.received(again), 5, "no report of the second attempt")
    time.sleep(2)
    assert len(around.received(sent)) == heard, "the first attempt's is not sent any more"


@pytest.mark.parametrize("gone", ["removed", "never there"])
def test_a_removed_team_reports_nothing(
    start: Callable[..., Container], around: Surroundings, gone: str
) -> None:
    game = start()
    sent = new_team(1)
    around.answers(sent, 503)
    if gone == "removed":
        game.provision(sent)
        game.win(sent)
        until(lambda: around.received(sent), 5, "no report")
    game.teardown(sent)
    heard = len(around.received(sent))
    time.sleep(2.5)
    assert len(around.received(sent)) == heard
    assert game.status(sent) is None
