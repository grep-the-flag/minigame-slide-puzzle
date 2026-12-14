import os
from collections.abc import Callable, Iterator

import pytest

from tests.image.container import ROOT, Container, Surroundings, docker


@pytest.fixture(scope="session")
def image() -> str:
    """`GAME_IMAGE`, or the working tree's."""
    name = os.environ.get("GAME_IMAGE")
    if name is None:
        name = "slide-puzzle:test"
        docker("build", "--quiet", f"--tag={name}", str(ROOT))
    return name


@pytest.fixture(scope="session")
def around(image: str) -> Iterator[Surroundings]:
    one = Surroundings(image)
    yield one
    one.remove()


@pytest.fixture
def start(image: str, around: Surroundings) -> Iterator[Callable[..., Container]]:
    """Containers of a test's own."""
    started: list[Container] = []

    def one(**more: object) -> Container:
        container = Container(image, around, **more)  # type: ignore[arg-type]
        started.append(container)
        container.start()
        return container

    yield one
    for container in started:
        container.remove()


@pytest.fixture
def game(start: Callable[..., Container]) -> Container:
    return start()


@pytest.fixture(scope="session")
def shared(image: str, around: Surroundings) -> Iterator[Container]:
    """One container for every test that brings its own teams and leaves the others alone."""
    container = Container(image, around)
    container.start()
    yield container
    container.remove()
