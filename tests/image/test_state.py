"""What is on the disk, what a stop leaves, and what a teardown does not."""

from collections.abc import Callable

from tests.image.container import Container, Surroundings, docker, loot, new_team, until


def expected(*teams: dict[str, object]) -> dict[str, str]:
    files = {".": "0o700 990:990", "teams": "0o700 990:990", "boards": "0o700 990:990"}
    for sent in teams:
        files[f"teams/{sent['team_id']}.json"] = "0o400 990:990"
        files[f"boards/{sent['team_id']}"] = "0o700 990:990"
        for player in sent["players"]:  # type: ignore[attr-defined]
            files[f"boards/{sent['team_id']}/{player['user_id']}.json"] = "0o400 990:990"
    return files


def test_a_teardown_removes_one_team_and_leaves_the_other(
    game: Container, around: Surroundings
) -> None:
    one, other = new_team(3), new_team()
    game.provision(one, other)
    assert game.files_of_state() == expected(one, other)
    board = game.play(other).json
    game.win(one)
    until(lambda: around.received(one), 5, "no report")
    assert game.files_of_state() == expected(one, other)
    for _ in range(2):
        game.teardown(one)
        assert game.files_of_state() == expected(other)
    assert game.status(one) is None
    assert game.play(one).status == 403
    assert game.play(other).json == board


def test_everything_is_there_after_a_restart(game: Container, around: Surroundings) -> None:
    solved, playing = new_team(), new_team()
    game.provision(solved, playing)
    game.win(solved)
    until(lambda: around.received(solved), 5, "no report")
    game.nearly(playing)
    boards = [game.play(playing, player=n).json for n in range(2)]
    assert boards[0]["moves"] > 20
    for kill in (True, False):
        game.restart(kill=kill)
        assert [game.play(playing, player=n).json for n in range(2)] == boards
        assert game.play(solved).json == loot(solved)
        assert game.files_of_state() == expected(solved, playing)
    assert len(around.received(solved)) == 1


def test_a_provision_that_was_cut_off_is_completed_by_the_start(game: Container) -> None:
    sent = new_team(3)
    game.provision(sent)
    boards = [game.play(sent, player=n).json for n in range(3)]
    path = f"/var/lib/game/boards/{sent['team_id']}/{sent['players'][1]['user_id']}.json"
    game.run("rm", "-f", path)
    game.restart()
    assert game.status(sent) == {"state": "ready"}
    after = [game.play(sent, player=n).json for n in range(3)]
    assert (after[0], after[2]) == (boards[0], boards[2])
    assert after[1] != boards[1]
    assert game.files_of_state() == expected(sent)


def test_a_removal_that_was_cut_off_is_finished_by_the_start(game: Container) -> None:
    one, other = new_team(), new_team()
    game.provision(one, other)
    path = f"/var/lib/game/teams/{one['team_id']}.json"
    game.python(
        f"import json, os; p = {path!r}; r = json.load(open(p)); r['intent'] = 'remove'; "
        "open(p + 'x', 'w').write(json.dumps(r)); os.rename(p + 'x', p)"
    )
    game.restart()
    assert game.status(one) is None
    assert game.files_of_state() == expected(other)


def test_a_new_container_knows_nobody(start: Callable[..., Container]) -> None:
    old = start()
    sent = new_team()
    old.provision(sent)
    old.win(sent)
    new = start()
    assert new.status(sent) is None
    assert new.play(sent).status == 403
    assert new.framework("GET", "/internal/status") == (200, {"state": "ok", "teams": []})
    new.provision(sent)
    board = new.play(sent).json
    assert (board["solved"], board["moves"]) == (False, 0)


def test_the_image_declares_no_volume_and_needs_no_hook(image: str) -> None:
    config = docker("image", "inspect", "--format={{json .Config}}", image)
    assert '"Volumes"' not in config or '"Volumes":null' in config
    assert "StopSignal" not in config
