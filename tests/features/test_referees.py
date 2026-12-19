"""The referee crew (G5), fitted on made-up games with the answer planted in them."""

from datetime import date, timedelta
from pathlib import Path

import pytest

from swish.common import Paths
from swish.db import visit
from swish.features import Context, build_context, read_registry
from swish.features.tendencies import A_GAME_OF_TRIES
from tests.features.helpers import (
    CELTICS,
    LAKERS,
    NUGGETS,
    add_foul,
    add_game,
    add_referee,
    batch,
    database,
    eastern,
)
from tests.features.test_team_strength import BARELY, settings
from tests.features.test_tendencies import AFTERNOON, FIVES, GAME, GAME_DAY, Played

# What is planted: a fifth of the league's tries draw a shooting foul and a fifth of its chances
# have a foul not on a shot. One crew calls a tenth more of the first and a tenth fewer of the
# second, and the other crew the other way about.
FOULED, MORE, TRIES = 0.2, 0.1, 20
WHISTLING, LENIENT = (1, 2, 3), (4, 5, 6)
PAIRS = ((LAKERS, NUGGETS), (NUGGETS, CELTICS), (CELTICS, LAKERS))
# A tenth more of a fifth, in log odds at a fifth. Each defense's first player is charged with
# every foul, a fifth of the tries he defended over both crews, so his five's rates leave over
# exactly what the crew added.
A_TENTH = MORE / (FOULED * (1 - FOULED))
MORNING = eastern(GAME_DAY, 9)


@pytest.fixture
def paths(home: Path) -> Paths:
    paths = database(home)
    add_game(paths, GAME, GAME_DAY, LAKERS, NUGGETS, status="scheduled")
    return paths


def build(paths: Paths, **change: float | None) -> Context:
    numbers: dict[str, float | None] = {"k": BARELY}
    registry = read_registry(settings(G5=numbers | change))
    with visit(paths) as db:
        return build_context(db, paths, registry, GAME, AFTERNOON, stage=2, cached=False)


def two_crews(paths: Paths) -> None:
    """Each of three teams at each of the others, once under each crew, every team with 20 tries
    a game. The crews are those of the box scores."""
    with batch(paths):
        for round_, (crew, extra) in enumerate(((WHISTLING, MORE), (LENIENT, -MORE))):
            for place, (away, home) in enumerate(PAIRS):
                day = date(2026, 1, 2 + 2 * place + 6 * round_)
                game = Played(paths, f"00225005{round_}{place}", day, away, home)
                for official in crew:
                    add_referee(paths, eastern(day, 9), game.game_id, official, None, backfill=True)
                number = 0
                for team, opponent in ((away, home), (home, away)):
                    fouler = FIVES[opponent][0]
                    shooting, others = round(TRIES * (FOULED + extra)), round(TRIES * (FOULED - extra))
                    for chance in range(TRIES):
                        if chance < shooting:
                            game.add(team, end_type="made_fg", is_shooting_foul=True, fouler=fouler)
                        else:
                            game.add(team)
                        if chance < others:
                            number += 1
                            add_foul(
                                paths, game.game_id, number, opponent, fouler, 30.0 * number,
                                possession=game.seq, stint=1,
                            )  # fmt: skip


def test_the_crews_value_is_the_sum_of_what_its_officials_call_beyond_the_teams(paths: Paths) -> None:
    two_crews(paths)
    # Tonight: two of the crew that calls more and one of the other, with an alternate, an
    # official nobody has seen, and one with no ID yet.
    for official, role in (
        (1, "crew_chief"),
        (2, "referee"),
        (4, "umpire"),
        (5, "alternate"),
        (99, "umpire"),
    ):
        add_referee(paths, MORNING, GAME, official, role)
    add_referee(paths, MORNING, GAME, None, "referee", name="A. Rookie")
    context = build(paths)
    assert context.number("G5", "weight") == 1.0
    assert context.number("G5", "officials") == 5.0
    # The three of a crew can't be told apart, so each has a third of what the crew added. Two of
    # one and one of the other leave a third.
    assert context.number("G5", "crew_shooting_fouls") == pytest.approx(A_TENTH / 3, abs=2e-3)
    assert context.number("G5", "crew_other_fouls") == pytest.approx(-A_TENTH / 3, abs=2e-3)
    # Each of the three worked three games, with 20 tries for each of its two teams.
    [shooting] = [value for value in context.of("G5") if value.name == "crew_shooting_fouls"]
    assert shooting.sample == pytest.approx(3 * 6 * TRIES / A_GAME_OF_TRIES, abs=1e-3)
    # Pulled hard toward nothing, no official adds anything.
    held = build(paths, k=1e9)
    assert held.number("G5", "crew_shooting_fouls") == pytest.approx(0.0, abs=1e-3)


def test_the_crew_is_the_latest_one_posted_by_the_cutoff(paths: Paths) -> None:
    two_crews(paths)
    for official in WHISTLING:
        add_referee(paths, MORNING, GAME, official)
    assert build(paths).number("G5", "crew_shooting_fouls") == pytest.approx(A_TENTH, abs=2e-3)
    # A change posted at noon stands in for the morning's crew, and one posted after the cutoff
    # is not read.
    for official in LENIENT:
        add_referee(paths, MORNING + timedelta(hours=3), GAME, official)
    for official in WHISTLING:
        add_referee(paths, AFTERNOON + timedelta(hours=1), GAME, official)
    context = build(paths)
    assert context.number("G5", "crew_shooting_fouls") == pytest.approx(-A_TENTH, abs=2e-3)
    assert context.number("G5", "officials") == 3.0


def test_a_game_with_no_crew_posted_has_only_the_weight(paths: Paths) -> None:
    two_crews(paths)
    given = {value.name: value.number for value in build(paths).of("G5")}
    assert given == {"weight": 1.0, "officials": None, "crew_shooting_fouls": None, "crew_other_fouls": None}


def test_before_a_game_with_a_crew_has_had_a_foul_the_crew_adds_nothing_known(paths: Paths) -> None:
    for official in WHISTLING:
        add_referee(paths, MORNING, GAME, official)
    given = {value.name: value.number for value in build(paths).of("G5")}
    assert given == {"weight": 1.0, "officials": 3.0, "crew_shooting_fouls": None, "crew_other_fouls": None}
