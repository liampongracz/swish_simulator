"""Scoring the player's night, on nights planted by hand."""

import math
from datetime import date
from pathlib import Path

import pytest

from swish.backtest.errors import BacktestError
from swish.backtest.swings import (
    ACCURACY,
    ALONE,
    KEPT,
    LEAGUE,
    OWN,
    PERSONAL,
    UNSURE,
    USAGE,
    Swung,
    Width,
    swings_registry,
    walk_swings,
)
from swish.common import Paths
from swish.db import visit
from swish.features import build_context
from swish.features.offense import ZONES
from swish.models.draws import offense
from tests.backtest.test_baseline import run
from tests.features.helpers import LAKERS, NUGGETS, add_roster_spell, batch, database, eastern, repo_registry
from tests.features.test_offense import ABOVE, AUSTIN, LEBRON, NIKOLA, PAINT, RIM, Planted, this_season

TONIGHT, DAY = "0022500615", date(2026, 1, 20)
# What each player made and missed tonight, and from where.
SHOT = {LEBRON: (RIM, 3, 1), AUSTIN: (ABOVE, 1, 3), NIKOLA: (PAINT, 2, 2)}


@pytest.fixture
def paths(home: Path) -> Paths:
    """Two nights of January behind tonight's game, LeBron busier and better in the second."""
    paths = database(home)
    with batch(paths):
        for player, team in ((LEBRON, LAKERS), (AUSTIN, LAKERS), (NIKOLA, NUGGETS)):
            add_roster_spell(paths, player, team, eastern(date(2025, 10, 1), 12))
        this_season(paths)
        second = this_season(paths, "0022500560", date(2026, 1, 10))
        second.shots(LEBRON, RIM, 5, 0)
    return paths


def tonight(paths: Paths) -> None:
    game = Planted(paths, TONIGHT, DAY)
    for player, (zone, made, missed) in SHOT.items():
        game.shots(player, zone, made, missed)


def test_a_width_counts_how_much_of_each_range_held_the_count() -> None:
    width = Width()
    # A squared miss of 4 is expected: half the range reaches 1.349 each side and four fifths
    # 2.563. A count 0.2 over is spread from 0.3 under to 0.7 over, inside both.
    width.add(0.2, 4.0, 1.0)
    assert (width.nights, width.ranged) == (1, 1)
    assert width.ratio == pytest.approx(0.01)
    assert width.held == pytest.approx([1.0, 1.0])
    # A count 1.2 over is spread from 0.7 to 1.7, and the middle half holds it up to 1.349.
    width.add(1.2, 4.0, 1.0)
    assert width.held == pytest.approx([1.0 + 2 * 0.6744897501960817 - 0.7, 2.0])
    # A night with too little spread for a normal curve's range is scored and not ranged.
    width.add(3.0, 4.0, 0.5)
    assert (width.nights, width.ranged) == (3, 2)
    assert width.ratio == pytest.approx(0.01 + 0.36 + 2.25)


def test_a_night_is_set_against_each_width_and_the_widths_against_each_other() -> None:
    swung = Swung("pre_tip")
    # A binomial spread of 1, to which the three widths add nothing, 1 and 3.
    swung.add(USAGE, DAY, 2.0, 1.0, [0.0, 1.0, 3.0])
    ratios = {name: width.ratio for name, width in swung.widths[USAGE].items()}
    assert ratios == pytest.approx({ALONE: 4.0, UNSURE: 4.0, LEAGUE: 2.0, OWN: 1.0})
    kept, personal = swung.draws[USAGE][KEPT], swung.draws[USAGE][PERSONAL]
    assert kept.players[DAY] == pytest.approx(0.5 * (math.log(4 * math.pi) + 2.0))
    assert kept.league[DAY] == pytest.approx(0.5 * (math.log(2 * math.pi) + 4.0))
    assert personal.players[DAY] == pytest.approx(0.5 * (math.log(8 * math.pi) + 1.0))
    assert personal.league[DAY] == kept.players[DAY]
    # A count that chance can't move says nothing.
    swung.add(ACCURACY, DAY, 0.0, 0.0, [0.0, 0.0, 0.0])
    assert swung.widths[ACCURACY][ALONE].nights == 0


def test_a_games_nights_are_scored_against_the_rates_known_before_it(paths: Paths) -> None:
    tonight(paths)
    registry = swings_registry(repo_registry())
    with visit(paths) as db:
        swung = walk_swings(db, DAY, DAY, "pre_tip", registry, holdout=True)
        with pytest.raises(BacktestError, match="held back"):
            walk_swings(db, DAY, DAY, "pre_tip", registry)
        context = build_context(db, paths, registry, TONIGHT, eastern(DAY, 19, 15), stage=2, cached=False)
    assert (swung.games, swung.dates, swung.without_rates, swung.without_chances) == (1, 1, 0, 0)
    # The three rostered players each ended a chance and took a shot.
    for count in (USAGE, ACCURACY):
        assert {width.nights for width in swung.widths[count].values()} == {3}
        assert swung.draws[count][KEPT].rows[DAY] == swung.draws[count][PERSONAL].rows[DAY] == 3
        # Each width is at least as wide as the one before, up to the league's swing.
        ratios = [swung.widths[count][name].ratio for name in (ALONE, UNSURE, LEAGUE)]
        assert ratios[0] > ratios[1] >= ratios[2] > 0
    # Under chance alone, a night's makes are set against the accuracy known before the game.
    rates = offense(context)
    assert rates is not None
    expected = 0.0
    for player, (zone, made, missed) in SHOT.items():
        accuracy = rates.of(player).accuracy[ZONES.index(zone)]
        tried = made + missed
        expected += (made - tried * accuracy) ** 2 / (tried * accuracy * (1 - accuracy))
    assert swung.widths[ACCURACY][ALONE].ratio == pytest.approx(expected)


def test_the_command_prints_each_count_under_each_width(paths: Paths) -> None:
    tonight(paths)
    run("db", "copy")
    lines = run("backtest", "swings", "--from", str(DAY), "--to", str(DAY), "--holdout").splitlines()
    assert lines[0].startswith("Scored the players' nights of 1 games on 1 dates")
    assert lines[1].startswith("Chances ended, over 3 player-games. The squared miss over the one expected")
    assert lines[3].lstrip().startswith("chance alone")
    assert lines[6].lstrip().startswith("and his own swing")
    assert lines[7].startswith("Log loss with the league's swing against the rate's uncertainty, over 3")
    assert lines[8].startswith("Log loss with his own swing against the league's swing, over 3 player-games")
    assert lines[9].startswith("Shots made, over 3 player-games")
    assert lines[-1] == "0 games had no rate or no swing yet and 0 no chance loaded."
