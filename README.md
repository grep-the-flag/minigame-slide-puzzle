# Slide Puzzle

A minigame for the [Gameframework](https://github.com/grep-the-flag/gameframework): a 4×4 sliding
puzzle in the browser, one for every player. The first of a team to finish it wins for the team, and
the team takes the reward along.

> This file gives the game away. It is for the people who run an event.

## How it is played

The page shows fifteen tiles and a gap. A tile next to the gap moves into it, by click, touch or arrow
key. The puzzle is solved when the tiles are in order with the gap at the bottom right. Every player has
a board of their own, drawn at random, always solvable and never an easy one. One player's solution is of
no use to another.

The server keeps every board and makes every move itself, so nothing a browser claims can win the game.
**What it cannot tell is who or what found the moves.** A player may let a program solve the board; that
counts like any other solution.

There is no hint and no "new board" in the game: no position is a dead end. A team that is stuck gets help
from the framework, where the event offers it.

## Using it in an event

The game needs nothing from other challenges. It offers two rewards, and an event wires **either, both or
none**:

```yaml
  - id: entry
    order: 1
    title: {en: Break In, de: Der Einbruch}
    text:
      en: The captain keeps a book in his cabin.
      de: Der Kapitän verwahrt ein Buch in seiner Kajüte.
    minigame: {id: slide-puzzle, version: ">=1.0,<2.0", host_label: ahab}
    points: 100
    rewards:
      produces: [{name: player_ssh_keypair, type: ssh_keypair}]
```

- `player_ssh_keypair` is an SSH key pair for a later challenge that consumes it.
- `slide_puzzle_solution_flag` is a secret word for a later challenge that consumes it. **It is not
  submitted anywhere**: this game reports the solve by itself, and the framework refuses the word as a
  flag. The page says so.
- With nothing wired the page says that the team has finished, and that is all.
- The address is `https://<host_label>.<event domain>/`. The framework shows players no link, so the
  **story has to give the label away**. Without a `host_label` it is `slide-puzzle`.
- The page itself tells no story: it shows its name, the rule and the closing lines, in English or
  German. It takes the browser's language and has a button for the other one, because the framework does
  not tell a game which language a player has chosen.

## After the win

The page shows the reward at once, with buttons to copy it and to save the key as a file. It shows it to
the whole team as long as the game is open for them, and to nobody else. It never says who finished.

**The game closes for the team as soon as the framework has accepted the solve**, usually within a second.
A page that shows the reward goes on showing it and needs nothing more. Everybody else of the team finds
the reward in the framework, **once the solve is recorded there and while the event runs**. The solve that
ends the event ends that too: what the last challenge of an event yields is in the winner's browser only.

If the framework does not answer, or the event is paused, the game goes on reporting until it does. If it
refuses the report for good, the team's status carries `"report": "refused"` with the status code, and the
log says so.

## How much it takes

Everybody plays in one container. `P` is its process limit (`resources.pids`, 256 as shipped). It is read
once at the start; a container that cannot read it, or has fewer than 72, does not start.

| What | Limit |
|---|---|
| Connections of all players together | `min(128, P - 40)`: 128 as shipped |
| Requests with a body in progress, for one team | a sixteenth of that, at least 2: **8** as shipped |
| The same for one player | 2 |
| Requests of one player | 10 a second, 30 at once after a pause |
| Time for one request | 10 seconds, however slowly it comes; its connection is gone a second later |

A team at play needs a handful of those eight. The framework has 16 connections of its own, which players
cannot take.

Measured in a container with the limits as shipped, on a fast desktop processor:

| | CPU | Memory |
|---|---|---|
| 100 players, 2 moves a second each | 0.26 | under 32 MiB |
| 100 players at their limit, 1000 moves a second | 0.58 | under 32 MiB |

The manifest's `resources` follow from that. `cpu` is `1.0`, because a slower machine needs more of a core
for the same load. `memory` is `256M`, eight times what was used. An operator with many more players than
these can raise both; the number of connections depends on `pids` alone.

While one team used everything it may have, the longest another team waited for an answer was 13 ms, and
33 ms with the smallest process limit.

## Known limits

- **Enough teams together can close the game for everybody.** It takes about fifteen that do nothing but
  hold requests open at their limit. One team cannot.
- **Nothing bounds the CPU that all teams use together** but the container's own limit.
- **Nothing bounds the container's log** on the host. The game writes a line for every call of the
  framework, every solve and every report, and none for a player's request.
- **A crash of the whole machine can take back a player's last moves.** A solve is stored before the player
  is told of it.
- **A stop at the wrong moment repeats a report.** If the game ends between the framework's answer and its
  own note of it, it reports once more when it starts. The framework counts a solve once.
- **Rewards and tokens lie unencrypted in the container**, readable by the game's own user alone. They go
  with the team's removal, and with the container.

## When the container stops

After a restart of the same container everything is as it was: boards, solves, and reports that are still
owed. What was interrupted is finished before the game answers again.

A new container knows nobody. The framework provisions the teams again by itself, and the players get new
boards. A solve that was not reported yet is lost with the old container and has to be played again.

The container ends when its server ends. Nothing inside restarts it. At the end of an event nothing has to
be called: everything the game knows is in the container.

## Development

```sh
uv run pytest                 # unit tests
uv run pytest tests/image     # the real container with the framework's limits; needs Docker
uv run pytest tests/browser   # the page in a real browser, which runs in a container as well
```

A released image is one reference for `linux/amd64` and `linux/arm64`, and CI runs the image tests
on both.

The page in `web/` is served as it lies there: no framework, no build. TypeScript checks its JavaScript:

```sh
docker build -t web-check tests/web && docker run --rm -v "$PWD/web:/web:ro" web-check
```

`ci/solve.py` wins a game through the page's own routes. The SDK's contract check runs it, and the tests
play with it. The contract with the framework is in the
[SDK](https://github.com/grep-the-flag/gameframework-sdk).

## Licence

Apache-2.0. That includes everything the page shows: its texts, its colours and its icon were made for this
repository.
