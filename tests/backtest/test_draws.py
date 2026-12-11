"""Scoring the draws of a chance on chances held out."""

import math
from datetime import date
from pathlib import Path

import pytest

from swish.backtest.draws import (
    DRAWS,
    FEATURES,
    MAKE,
    TURNOVER,
    WHO,
    WITH_A_STEAL,
    WITHOUT_ONE,
    ZONE,
    Draw,
    band_of,
    registry_of,
    walk_draws,
)
from swish.backtest.errors import BacktestError
from swish.common import Paths
from swish.db import visit
from swish.features import build_context
from swish.models.draws import Offense, makes, of_the_league, offense, turnover, who_ends, zones
from tests.backtest.test_baseline import run
from tests.features.helpers import LAKERS, NUGGETS, add_roster_spell, database, eastern, repo_registry
from tests.features.test_offense import (
    ABOVE,
    AUSTIN,
    LAKERS_FIVE,
    LEBRON,
    MID,
    NEW,
    NIKOLA,
    NUGGETS_FIVE,
    PAINT,
    RIM,
    Planted,
    this_season,
)

TONIGHT, DAY = "0022500615", date(2026, 1, 20)
# A Laker on the floor whom no roster has, and a player who is on neither five.
UNLISTED, SENT_ON = 13, 99


@pytest.fixture
def paths(home: Path) -> Paths:
    """The game of 8 January that the players' rates are counted from, and a game on the 20th with
    eight chances to score."""
    paths = database(home)
    for player, team in ((LEBRON, LAKERS), (AUSTIN, LAKERS), (NEW, LAKERS), (NIKOLA, NUGGETS)):
        add_roster_spell(paths, player, team, eastern(date(2025, 10, 1), 12))
    this_season(paths)
    game = Planted(paths, TONIGHT, DAY)
    game.shots(LEBRON, MID, 1, 0)
    game.add(LEBRON, "turnover", turnover_type="live")
    game.shots(AUSTIN, ABOVE, 0, 1, start_type="live_turnover", seconds=4.0)
    game.add(NIKOLA, "made_fg", zone=PAINT, is_shooting_foul=True)
    game.add(None, "turnover", turnover_type="dead")
    game.shots(UNLISTED, RIM, 0, 1)
    game.add(LEBRON, "missed_fg", zone=ABOVE, is_heave=True)
    game.add(SENT_ON, "free_throws", is_shooting_foul=True)
    return paths


def rates_tonight(paths: Paths) -> Offense:
    registry = registry_of(repo_registry())
    with visit(paths) as db:
        context = build_context(db, paths, registry, TONIGHT, eastern(DAY, 19, 15), stage=2, cached=False)
    rates = offense(context)
    assert rates is not None
    return rates


def test_only_the_features_the_draws_read_are_built() -> None:
    registry = registry_of(repo_registry())
    assert tuple(declared.feature_id for declared in registry.at_stage(2)) == FEATURES
    assert registry.at_stage(1) == ()
    with pytest.raises(BacktestError, match="The registry has no Z9"):
        registry_of(repo_registry(), ("C1", "Z9"))


def test_each_draw_is_scored_on_the_chances_it_has_something_to_say_of(paths: Paths) -> None:
    with visit(paths) as db:
        drawn = walk_draws(db, DAY, DAY, "pre_tip", registry_of(repo_registry()), holdout=True)
    assert (drawn.games, drawn.dates, drawn.without_rates, drawn.without_chances) == (1, 1, 0, 0)
    # The heave is left out. The free throws of the player sent on are in no five.
    assert (drawn.unplaced, drawn.short_handed) == (1, 0)
    rows = {draw: sum(drawn.draws[draw].rows.values()) for draw in DRAWS}
    # Who ended it: every chance but the heave and the trip of the player sent on. Whether it was a
    # turnover: every one a player ended. The zone: the four attempts. Make or miss: the three of
    # them that drew no foul.
    assert rows == {WHO: 6, TURNOVER: 6, ZONE: 4, MAKE: 3}

    rates = rates_tonight(paths)
    league = of_the_league(rates)

    def losses(version: Offense) -> dict[str, float]:
        lakers, nuggets = who_ends(version, LAKERS_FIVE), who_ends(version, NUGGETS_FIVE)
        ended = [
            lakers[LEBRON],
            lakers[LEBRON],
            lakers[AUSTIN],
            nuggets[NIKOLA],
            nuggets[None],
            lakers[UNLISTED],
        ]
        live, dead = turnover(version, LEBRON)
        lost = [1 - live - dead, live]
        lost += [1 - sum(turnover(version, one)) for one in (AUSTIN, NIKOLA, UNLISTED, SENT_ON)]
        shot = [
            zones(version, LEBRON)[2],
            zones(version, AUSTIN, in_transition=True)[4],
            zones(version, NIKOLA)[1],
            zones(version, UNLISTED)[0],
        ]
        made = [
            makes(version, LEBRON, MID),
            1 - makes(version, AUSTIN, ABOVE),
            1 - makes(version, UNLISTED, RIM),
        ]
        chances = {WHO: ended, TURNOVER: lost, ZONE: shot, MAKE: made}
        return {draw: math.fsum(-math.log(chance) for chance in chances[draw]) for draw in DRAWS}

    for draw in DRAWS:
        assert drawn.draws[draw].players[DAY] == pytest.approx(losses(rates)[draw]), draw
        assert drawn.draws[draw].league[DAY] == pytest.approx(losses(league)[draw]), draw
        compared = drawn.draws[draw].compared()
        assert compared is not None and compared.rows == rows[draw] and compared.dates == 1
        assert compared.new == pytest.approx(losses(rates)[draw] / rows[draw])
    # LeBron ended more than his share on the 8th, so his chance of ending one is above a fifth,
    # and the players' rates are better on who ended these.
    assert who_ends(rates, LAKERS_FIVE)[LEBRON] > who_ends(league, LAKERS_FIVE)[LEBRON]
    # The player no roster has is given the league's rates, strength and all.
    assert makes(rates, UNLISTED, RIM) == makes(league, UNLISTED, RIM)


def test_what_was_expected_is_set_against_what_happened(paths: Paths) -> None:
    with visit(paths) as db:
        drawn = walk_draws(db, DAY, DAY, "pre_tip", registry_of(repo_registry()), holdout=True)
    rates = rates_tonight(paths)
    # A row for each of the five on the floor in each of the five chances a player in a five ended.
    # The turnover charged to Denver has its five in the rows, and nobody ended it.
    by_band = drawn.by[WHO]
    assert sum(band.rows for band in by_band.values()) == 6 * 5
    assert sum(band.happened for band in by_band.values()) == 5
    # LeBron, Austin and Nikola were each given 20 to 25 percent: two of them in each of the Lakers'
    # four chances and one in each of Denver's two. They ended four of the five.
    busy = by_band[band_of(who_ends(rates, LAKERS_FIVE)[LEBRON])]
    assert (busy.rows, busy.happened) == (10, 4) and busy.players > busy.league
    assert busy.league == pytest.approx(10 * who_ends(of_the_league(rates), LAKERS_FIVE)[LEBRON])
    assert band_of(0.0) == "0% to 10%" and band_of(0.2) == "20% to 25%" and band_of(0.31) == "30% or more"
    steals = drawn.by[TURNOVER][WITH_A_STEAL]
    assert (steals.rows, steals.happened, drawn.by[TURNOVER][WITHOUT_ONE].happened) == (6, 1, 0)
    assert steals.league == pytest.approx(6 * turnover(of_the_league(rates), LEBRON)[0])
    # Each of the four attempts has a row for each zone.
    assert {zone: (one.rows, one.happened) for zone, one in drawn.by[ZONE].items()} == {
        RIM: (4, 1),
        PAINT: (4, 1),
        MID: (4, 1),
        "corner_three": (4, 0),
        ABOVE: (4, 1),
    }
    assert sum(one.players for one in drawn.by[ZONE].values()) == pytest.approx(4.0)
    assert {zone: (one.rows, one.happened) for zone, one in drawn.by[MAKE].items()} == {
        MID: (1, 1),
        ABOVE: (1, 0),
        RIM: (1, 0),
    }


def test_a_game_with_no_league_rate_behind_it_or_no_chance_is_counted_and_not_scored(paths: Paths) -> None:
    # A game on the 20th with its result and no play-by-play.
    Planted(paths, "0022500617", DAY)
    with visit(paths) as db:
        drawn = walk_draws(db, date(2026, 1, 8), DAY, "pre_tip", registry_of(repo_registry()), holdout=True)
        # On the 8th the league hadn't ended a chance.
        assert (drawn.games, drawn.dates, drawn.without_rates, drawn.without_chances) == (3, 2, 1, 1)
        assert sum(drawn.draws[WHO].rows.values()) == 6
        with pytest.raises(BacktestError, match="the season held back"):
            walk_draws(db, DAY, DAY, "pre_tip", registry_of(repo_registry()))


def test_a_draw_with_no_row_has_nothing_to_compare() -> None:
    assert Draw().compared() is None


def test_the_draws_command_gives_each_draws_log_loss_and_what_was_expected(paths: Paths) -> None:
    run("db", "copy")
    lines = run("backtest", "draws", "--from", "2026-01-20", "--to", "2026-01-20", "--holdout").splitlines()
    assert lines[0] == (
        "Scored the draws of 1 games on 1 dates, 2026-01-20 to 2026-01-20, each game as known at the "
        "pre_tip run and with the five on the floor known."
    )
    assert lines[1].startswith("Log loss on each draw, with every player given the league's rates")
    scored = [line.split()[: line.split().index("scored.")] for line in lines[2:6]]
    assert scored == [
        ["who", "ends", "it", "6"],
        ["turnover", "6"],
        ["shot", "zone", "4"],
        ["make", "or", "miss", "3"],
    ]
    assert all("in 90% of resamples of the dates). Better in" in line for line in lines[2:6])
    assert lines[6] == "How often each thing was expected under each, and how often it happened:"
    assert lines[7] == " who ends it, by the chance a player on the floor was given:"
    assert lines[8].split() == ["rows", "league", "players", "happened"]
    assert [line.strip().split("  ")[0] for line in lines[9:15]] == [
        "0% to 10%",
        "10% to 15%",
        "15% to 20%",
        "20% to 25%",
        "25% to 30%",
        "30% or more",
    ]
    assert " turnover, by its kind:" in lines and " make or miss, the share made, by zone:" in lines
    assert any(line.split()[:3] == ["above", "break", "three"] for line in lines)
    assert lines[-1] == (
        "0 games had no league rate to draw from and 0 had no chance loaded. 1 chances were ended by a "
        "player who wasn't one of the five on the floor and 0 had other than five on it, and are left "
        "out of who ends it."
    )
    refused = run("backtest", "draws", "--from", "2026-01-20", "--to", "2026-01-20", code=1)
    assert "the season held back" in refused
