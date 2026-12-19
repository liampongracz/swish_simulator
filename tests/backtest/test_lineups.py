"""Scoring the five on offense, on a game planted by hand."""

import math
from datetime import date
from pathlib import Path

import numpy as np
import pytest

from swish.backtest.errors import BacktestError
from swish.backtest.lineups import (
    BOTH,
    LOAD,
    NO_SHARES,
    SPACING,
    VERSIONS,
    Beside,
    far_band,
    far_bands,
    lineups_registry,
    walk_lineups,
)
from swish.common import Paths
from swish.db import visit
from swish.features import build_context
from swish.features.lineups import OTHER_MAKE, OUTCOMES, RIM_MAKE, THREE, TURNOVER
from swish.features.lineups import RIM as RIM_OF_TWOS
from swish.models import against, laid_out
from swish.models.draws import offense
from swish.models.lineups import lineups_of, shifts
from tests.backtest.test_baseline import run
from tests.features.helpers import LAKERS, NUGGETS, add_roster_spell, batch, database, eastern, repo_registry
from tests.features.test_lineups import SECOND_FIVE, TwoFives, this_season
from tests.features.test_offense import ABOVE, AUSTIN, LAKERS_FIVE, LEBRON, NEW, NIKOLA, NUGGETS_FIVE, RIM
from tests.features.test_offense import this_season as a_whole_night

TONIGHT, DAY = "0022500615", date(2026, 1, 20)


@pytest.fixture
def paths(home: Path) -> Paths:
    """Three nights of January behind tonight's game, two with the Lakers in two fives."""
    paths = database(home)
    with batch(paths):
        for player, team in ((LEBRON, LAKERS), (AUSTIN, LAKERS), (NEW, LAKERS), (NIKOLA, NUGGETS)):
            add_roster_spell(paths, player, team, eastern(date(2025, 10, 1), 12))
        # A night that gives the league every rate the draws read, free throws and fouls among them.
        a_whole_night(paths, "0022500520", date(2026, 1, 6))
        this_season(paths)
        this_season(paths, "0022500560", date(2026, 1, 10))
    return paths


def tonight(paths: Paths) -> None:
    """Beside the usual five LeBron makes 1 of 2 at the rim. Beside the new player he makes 2 of
    2 there and loses the ball once, and Austin makes 1 of 3 from above the break."""
    game = TwoFives(paths, TONIGHT, DAY)
    game.shots(1, LEBRON, RIM, 1, 1)
    game.shots(2, LEBRON, RIM, 2, 0)
    game.add(2, LEBRON, "turnover", 1, turnover_type="dead")
    game.shots(2, AUSTIN, ABOVE, 1, 2)


def test_a_distance_from_the_usual_falls_in_a_band() -> None:
    assert far_bands() == (
        "0.06 or more below",
        "0.02 to 0.06 below",
        "within 0.02",
        "0.02 to 0.06 above",
        "0.06 or more above",
    )
    assert [far_band(apart) for apart in (-0.2, -0.03, 0.0, 0.02, 0.06)] == list(far_bands())


def test_a_games_chances_are_scored_with_the_five_in_and_without(paths: Paths) -> None:
    tonight(paths)
    registry = lineups_registry(repo_registry())
    with visit(paths) as db:
        scored = walk_lineups(db, DAY, DAY, "pre_tip", registry, holdout=True)
        with pytest.raises(BacktestError, match="held back"):
            walk_lineups(db, DAY, DAY, "pre_tip", registry)
        context = build_context(db, paths, registry, TONIGHT, eastern(DAY, 19, 15), stage=2, cached=False)
    assert (scored.games, scored.dates, scored.without_rates, scored.without_chances) == (1, 1, 0, 0)
    assert (scored.unplaced, scored.sloped) == (0, 1)
    # Eight chances, seven of them shots in the half court: four twos, all at the rim, and three
    # threes.
    rows = {outcome: scored.draws[outcome, BOTH].rows[DAY] for outcome in OUTCOMES}
    assert rows == {THREE: 7, RIM_OF_TWOS: 4, RIM_MAKE: 4, OTHER_MAKE: 3, TURNOVER: 8}
    for outcome in OUTCOMES:
        # Each version is scored on the same chances against the same reference.
        assert len({scored.draws[outcome, version].league[DAY] for version in VERSIONS}) == 1
        for part in (LOAD, SPACING):
            assert sum(cell.rows for cell in scored.by[outcome, part].values()) == rows[outcome]

    # The usual five had ended 68 chances together before tonight and the second five 32, so only
    # the second stint's chances are those of a five that has seldom played together.
    seldom = {outcome: scored.seldom[outcome, BOTH].rows[DAY] for outcome in OUTCOMES}
    assert seldom == {THREE: 5, RIM_OF_TWOS: 2, RIM_MAKE: 2, OTHER_MAKE: 3, TURNOVER: 6}

    # The turnover, by hand: LeBron ended five chances and lost one, in the second five.
    players = sorted({*LAKERS_FIVE, *SECOND_FIVE, *NUGGETS_FIVE})
    place_of = {player: place for place, player in enumerate(players)}
    rates = offense(context)
    assert rates is not None
    laid = laid_out.of(rates, NO_SHARES, against.defense(context), players)
    given = lineups_of(context, players)
    assert given.load.any()
    assert scored.load_slopes == pytest.approx(given.load)
    assert scored.room_slopes == pytest.approx(given.room)
    fives = {1: LAKERS_FIVE, 2: SECOND_FIVE}
    # Each chance: the stint, who ended it, and whether he lost it.
    chances = [
        *[(1, LEBRON, False)] * 2,
        *[(2, LEBRON, False)] * 2,
        (2, LEBRON, True),
        *[(2, AUSTIN, False)] * 3,
    ]
    shooter = np.array([place_of[player] for _, player, _ in chances])
    five = np.array([[place_of[one] for one in fives[stint]] for stint, _, _ in chances])
    defenders = np.tile([place_of[one] for one in NUGGETS_FIVE], (len(chances), 1))
    lost = np.array([happened for _, _, happened in chances])
    for version, beside in ((None, None), (BOTH, shifts(given, shooter, five))):
        chance = laid_out.turnover(laid, shooter, defenders, beside).sum(axis=1)
        loss = sum(
            -math.log(one if happened else 1 - one) for one, happened in zip(chance, lost, strict=True)
        )
        draw = scored.draws[TURNOVER, BOTH]
        assert (draw.league if version is None else draw.players)[DAY] == pytest.approx(loss)
    # The five moved something: the two versions of the turnover aren't one.
    assert scored.draws[TURNOVER, LOAD].players[DAY] != scored.draws[TURNOVER, LOAD].league[DAY]


def test_a_game_with_nothing_to_lay_out_is_counted(paths: Paths) -> None:
    scored = Beside("pre_tip")
    assert (scored.games, scored.sloped, scored.load_slopes.tolist()) == (0, 0, [0.0] * len(OUTCOMES))
    assert all(draw.compared() is None for draw in scored.draws.values())


def test_the_command_prints_each_outcome_under_each_version(paths: Paths) -> None:
    tonight(paths)
    run("db", "copy")
    lines = run("backtest", "lineups", "--from", str(DAY), "--to", str(DAY), "--holdout").splitlines()
    assert lines[0].startswith("Scored the five on offense on the chances of 1 games on 1 dates")
    assert lines[1].startswith("The slopes the possession model used, averaged over 1 games")
    assert lines[3].lstrip().startswith("a three, of the attempts in the half court")
    assert lines[8].startswith("Whether it was a three, of the attempts in the half court, over 7 of them.")
    assert [line.strip().split(":")[0] for line in lines[9:12]] == [
        "with the usage load",
        "with spacing",
        "with both",
    ]
    assert lines[12].startswith(" on the fives with fewer than 50 earlier chances together, over 5 of them")
    assert lines[13].lstrip().startswith("with the usage load")
    assert lines[16] == " by how far the usage load was from the player's usual:"
    assert lines[18].lstrip().startswith("0.06 or more below")
    assert lines[-1] == (
        "0 games had no rate for the offense and 0 no chance loaded. 0 chances were left out for who was "
        "on the floor."
    )
