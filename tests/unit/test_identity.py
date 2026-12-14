import uuid
from email.message import Message
from pathlib import Path

import pytest

from game.identity import (
    from_own_page,
    from_proxy,
    is_json,
    opens_the_page,
    player,
    read_subnets,
)

TEAM, USER = str(uuid.uuid4()), str(uuid.uuid4())


def headers(*said: tuple[str, str]) -> Message:
    message = Message()
    for name, value in said:
        message[name] = value
    return message


def subnets(root: Path, content: str) -> Path:
    directory = root / "run/gameframework"
    directory.mkdir(parents=True)
    (directory / "proxy-subnets").write_text(content)
    return root


def test_the_proxys_networks(tmp_path: Path) -> None:
    found = read_subnets(subnets(tmp_path, "172.30.0.0/16\nfd00:1::/64\n"))
    assert from_proxy("172.30.4.1", found)
    assert from_proxy("fd00:1::5", found)
    assert from_proxy("fd00:1::5%eth0", found)
    assert not from_proxy("172.31.0.1", found)
    assert not from_proxy("127.0.0.1", found)
    assert not from_proxy("::1", found)
    assert not from_proxy("fd00:2::5", found)


@pytest.mark.parametrize(
    "content", ["", "\n", "x", "172.30.0.0/16\n\n172.31.0.0/16", "172.30.0.0/33", "172.30.0.1/16"]
)
def test_what_is_no_network_is_refused(tmp_path: Path, content: str) -> None:
    with pytest.raises(ValueError):
        read_subnets(subnets(tmp_path, content))


def test_a_player_is_named_by_two_headers() -> None:
    assert player(headers(("X-Team-Id", TEAM), ("X-User-Id", USER))) == (TEAM, USER)
    assert player(headers(("x-team-id", TEAM.upper()), ("x-user-id", USER))) == (TEAM, USER)


@pytest.mark.parametrize(
    "said",
    [
        (),
        (("X-Team-Id", TEAM),),
        (("X-User-Id", USER),),
        (("X-Team-Id", TEAM), ("X-Team-Id", TEAM), ("X-User-Id", USER)),
        (("X-Team-Id", TEAM), ("X-User-Id", USER), ("X-User-Id", TEAM)),
        (("X-Team-Id", ""), ("X-User-Id", USER)),
        (("X-Team-Id", f"{TEAM},{TEAM}"), ("X-User-Id", USER)),
        (("X-Team-Id", "../x"), ("X-User-Id", USER)),
        (("X-Team-Id", TEAM), ("X-User-Id", "1")),
    ],
)
def test_anything_else_names_nobody(said: tuple[tuple[str, str], ...]) -> None:
    assert player(headers(*said)) is None


def test_where_a_request_comes_from() -> None:
    assert from_own_page(headers(("Sec-Fetch-Site", "same-origin")))
    assert from_own_page(headers())
    for said in ("same-site", "cross-site", "none", "", "same-origin, same-origin"):
        assert not from_own_page(headers(("Sec-Fetch-Site", said)))
    twice = headers(("Sec-Fetch-Site", "same-origin"), ("Sec-Fetch-Site", "cross-site"))
    assert not from_own_page(twice)


def test_who_opens_the_page() -> None:
    assert opens_the_page(headers(("Sec-Fetch-Dest", "document")))
    for said in ("iframe", "empty", "script", "", "document, document"):
        assert not opens_the_page(headers(("Sec-Fetch-Dest", said)))
    assert not opens_the_page(headers())


def test_what_is_json() -> None:
    for said in ("application/json", "Application/JSON; charset=utf-8"):
        assert is_json(headers(("Content-Type", said)))
    for said in ("text/plain", "application/x-www-form-urlencoded", "multipart/form-data", ""):
        assert not is_json(headers(("Content-Type", said)))
    for odd in ("text/plain; application/json", "application/jsonx", "text/json"):
        assert not is_json(headers(("Content-Type", odd)))
    assert not is_json(headers())
    assert not is_json(headers(("Content-Type", "application/json"), ("Content-Type", "a/b")))
