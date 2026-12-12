"""Scoring a team's pace and how often it runs, on games held out."""

from datetime import date
from pathlib import Path

import pytest

from swish.backtest.draws import only
from swish.backtest.errors import BacktestError
from swish.backtest.scoring import PROBABILITY_FLOOR
from swish.backtest.tendencies import (
    FEATURES,
    LENGTH,
    LENGTH_BANDS,
    TRANSITION,
    TRANSITION_BANDS,
    _loss,
    band_of,
    tendencies_registry,
    walk_tendencies,
    walk_tendencies_each,
)
from swish.backtest.tune import settings_to_try
from swish.common import Paths
from swish.db import visit
from swish.features import build_context
from swish.models.tempo import Tempo, first_chance_seconds, of_the_league, runs, tempo
from tests.backtest.test_baseline import run
from tests.features.helpers import LAKERS, NUGGETS, database, eastern, repo_registry
from tests.features.test_tendencies import Played, round_robin

TONIGHT, DAY = "0022500615", date(2026, 1, 20)
# What the two teams did on the 20th: the seconds their first chances took on average, and how
# many of their possessions won in play were in transition.
LAKERS_TOOK, NUGGETS_TOOK = (4 * 10.0 + 3 * 6.0 + 20.0) / 8, (4 * 16.0 + 2 * 20.0) / 6
LAKERS_RAN, NUGGETS_RAN = (3, 4), (0, 2)


def plant(paths: Paths, year: int = 2026) -> None:
    """Three games early in January that the teams' numbers are fitted on, in which the Lakers are
    the fast team and run the most, and a game on the 20th to score. A putback and a chance the
    horn cut are in it and aren't scored."""
    round_robin(paths, year)
    game = Played(paths, f"002{(year - 1) % 100}00615", date(year, 1, 20), LAKERS, NUGGETS)
    game.add(LAKERS, 4, seconds=10.0, start_type="made_shot")
    game.add(LAKERS, 3, seconds=6.0, start_type="live_turnover")
    game.add(LAKERS, seconds=20.0, start_type="defensive_rebound")
    game.add(NUGGETS, 4, seconds=16.0, start_type="made_shot")
    game.add(NUGGETS, 2, seconds=20.0, start_type="defensive_rebound")
    game.add(LAKERS, seconds=2.0, start_type="offensive_rebound", place=2)
    game.add(NUGGETS, seconds=1.0, start_type="live_turnover", end_type="period_end")


@pytest.fixture
def paths(home: Path) -> Paths:
    paths = database(home)
    plant(paths)
    return paths


def tempo_tonight(paths: Paths) -> Tempo:
    registry = tendencies_registry(repo_registry())
    with visit(paths) as db:
        context = build_context(db, paths, registry, TONIGHT, eastern(DAY, 19, 15), stage=2, cached=False)
    given = tempo(context)
    assert given is not None
    return given


def test_only_the_two_tendencies_are_built() -> None:
    registry = tendencies_registry(repo_registry())
    assert tuple(declared.feature_id for declared in registry.at_stage(2)) == FEATURES == ("E1", "E2")
    assert registry.at_stage(1) == ()


def test_each_teams_game_is_set_against_its_own_numbers_and_the_leagues(paths: Paths) -> None:
    with visit(paths) as db:
        tended = walk_tendencies(db, DAY, DAY, "pre_tip", tendencies_registry(repo_registry()), holdout=True)
    assert (tended.games, tended.dates, tended.without_numbers, tended.without_chances) == (1, 1, 0, 0)
    given = tempo_tonight(paths)
    league = of_the_league(given)

    def losses(version: Tempo) -> dict[str, float]:
        return {
            LENGTH: abs(first_chance_seconds(version, LAKERS, NUGGETS) - LAKERS_TOOK)
            + abs(first_chance_seconds(version, NUGGETS, LAKERS) - NUGGETS_TOOK),
            TRANSITION: _loss(runs(version, LAKERS, NUGGETS), *LAKERS_RAN)
            + _loss(runs(version, NUGGETS, LAKERS), *NUGGETS_RAN),
        }

    # A row for each team's game, and a row for each possession won in play.
    for name, rows in ((LENGTH, 2), (TRANSITION, 6)):
        scored = tended.draws[name]
        assert scored.rows[DAY] == rows, name
        assert scored.players[DAY] == pytest.approx(losses(given)[name]), name
        assert scored.league[DAY] == pytest.approx(losses(league)[name]), name
        compared = scored.compared()
        assert compared is not None and compared.rows == rows
        assert compared.new == pytest.approx(losses(given)[name] / rows)
    # The Lakers were the fast team in January and were again, so their own numbers are closer.
    assert first_chance_seconds(given, LAKERS, NUGGETS) < first_chance_seconds(league, LAKERS, NUGGETS)
    assert losses(given)[LENGTH] < losses(league)[LENGTH]
    assert runs(given, LAKERS, NUGGETS) > runs(league, LAKERS, NUGGETS) > runs(given, NUGGETS, LAKERS)
    assert losses(given)[TRANSITION] < losses(league)[TRANSITION]


def test_what_was_expected_is_set_against_what_happened_by_how_far_from_the_league(paths: Paths) -> None:
    with visit(paths) as db:
        tended = walk_tendencies(db, DAY, DAY, "pre_tip", tendencies_registry(repo_registry()), holdout=True)
    given = tempo_tonight(paths)
    league = of_the_league(given)
    # With a few chances a game behind them, both teams are expected within 0.15 seconds of the
    # league's, the Lakers a little under it, so the two rows are in the middle band together.
    fast, slow = first_chance_seconds(given, LAKERS, NUGGETS), first_chance_seconds(given, NUGGETS, LAKERS)
    assert fast < given.league_seconds
    assert band_of(fast - given.league_seconds, LENGTH_BANDS) == 2
    assert band_of(slow - given.league_seconds, LENGTH_BANDS) == 2
    band = tended.by[LENGTH][2]
    assert band.rows == 2 and band.teams == pytest.approx(fast + slow)
    assert band.happened == pytest.approx(LAKERS_TOOK + NUGGETS_TOOK)
    assert band.league == pytest.approx(2 * given.league_seconds)
    assert sum(one.rows for one in tended.by[LENGTH].values()) == 2
    # The Lakers were expected to run a little more than the league's teams and Denver a little
    # less, each within a point of it, so their possessions won in play are in the middle band too.
    share, other = runs(given, LAKERS, NUGGETS), runs(given, NUGGETS, LAKERS)
    assert share > given.league_transition > other
    assert band_of(share - given.league_transition, TRANSITION_BANDS) == 2
    assert band_of(other - given.league_transition, TRANSITION_BANDS) == 2
    band = tended.by[TRANSITION][2]
    assert (band.rows, band.happened) == (6, 3)
    assert band.teams == pytest.approx(4 * share + 2 * other)
    assert band.league == pytest.approx(6 * runs(league, LAKERS, NUGGETS))
    # The bands are by how far from the league's: under the first edge, between edges, past the last.
    assert [band_of(apart, LENGTH_BANDS) for apart in (-1.0, -0.4, -0.2, 0.0, 0.15, 0.5)] == [
        0,
        1,
        1,
        2,
        3,
        4,
    ]
    # A chance of nothing is held a little off it, as every log loss holds it.
    assert _loss(0.0, 1, 2) == pytest.approx(_loss(PROBABILITY_FLOOR, 1, 2))


def test_a_game_with_no_number_behind_it_or_no_chance_is_counted_and_not_scored(paths: Paths) -> None:
    # A game on the 20th with its result and no play-by-play.
    Played(paths, "0022500617", DAY, LAKERS, NUGGETS)
    with visit(paths) as db:
        tended = walk_tendencies(
            db, date(2026, 1, 6), DAY, "pre_tip", tendencies_registry(repo_registry()), holdout=True
        )
        # Until Monday the 12th the league had no game behind it: the three of the first week.
        assert (tended.games, tended.dates, tended.without_numbers, tended.without_chances) == (5, 4, 3, 1)
        assert sum(tended.draws[LENGTH].rows.values()) == 2
        with pytest.raises(BacktestError, match="the season held back"):
            walk_tendencies(db, DAY, DAY, "pre_tip", tendencies_registry(repo_registry()))


def test_several_registries_are_scored_in_one_walk_as_each_is_alone(paths: Paths) -> None:
    settings = settings_to_try(only(repo_registry(), FEATURES), "E1", {"k": [0.5]})
    assert [dict(setting.numbers)["k"] for setting in settings] == [0.5, 5.0]
    registries = [one.registry for one in settings]
    with visit(paths) as db:
        both = walk_tendencies_each(db, DAY, DAY, "pre_tip", registries, holdout=True)
        alone = [walk_tendencies(db, DAY, DAY, "pre_tip", one, holdout=True) for one in registries]
    for together, apart in zip(both, alone, strict=True):
        for name in (LENGTH, TRANSITION):
            assert together.draws[name].players == apart.draws[name].players, name
    # A smaller k leaves the Lakers' own games with more say on the length, and none on transition.
    assert both[0].draws[LENGTH].players[DAY] < both[1].draws[LENGTH].players[DAY]
    assert both[0].draws[TRANSITION].players == both[1].draws[TRANSITION].players


def test_the_tendencies_command_gives_each_score_and_what_was_expected(paths: Paths) -> None:
    run("db", "copy")
    lines = run(
        "backtest", "tendencies", "--from", "2026-01-20", "--to", "2026-01-20", "--holdout"
    ).splitlines()
    assert lines[0] == (
        "Scored the tendencies of 1 games on 1 dates, 2026-01-20 to 2026-01-20, each game as known at "
        "the pre_tip run."
    )
    assert lines[1].startswith("chance length is the seconds a team's possessions took")
    assert lines[2].split()[:4] == ["chance", "length", "2", "scored."]
    assert lines[3].split()[:3] == ["transition", "6", "scored."]
    assert all("in 90% of resamples of the dates). Better in 100.0% of them." in line for line in lines[2:4])
    assert lines[4].startswith("What was expected under each and what happened")
    assert lines[5] == " chance length, in seconds, a row a team in a game:"
    assert lines[6].split() == ["rows", "league", "teams", "happened"]
    assert [line[2:28].strip() for line in lines[7:12]] == [
        "0.4 seconds or more faster",
        "0.15 to 0.4 seconds faster",
        "within 0.15 seconds",
        "0.15 to 0.4 seconds slower",
        "0.4 seconds or more slower",
    ]
    assert lines[12] == " transition, the share in transition, a row a possession won in play:"
    assert [line[2:28].strip() for line in lines[14:19]] == [
        "3 points or more below",
        "1 to 3 points below",
        "within 1 points",
        "1 to 3 points above",
        "3 points or more above",
    ]
    assert lines[-1] == "0 games had no league number to start from and 0 had no chance loaded."
    assert "the season held back" in run(
        "backtest", "tendencies", "--from", "2026-01-20", "--to", "2026-01-20", code=1
    )


def test_the_tune_command_scores_a_tendency(home: Path) -> None:
    plant(database(home), 2025)
    run("db", "copy")
    asked = ("backtest", "tune", "E1", "--from", "2025-01-20", "--to", "2025-01-20")
    lines = run(*asked, "--draw", "length", "--k", "0.5,50").splitlines()
    assert lines[0] == (
        "Tried 3 settings of E1 over 2025-01-20 to 2025-01-20 at the pre-tip cutoff: 1 games on 1 dates."
    )
    assert lines[1] == (
        "Absolute error in seconds on chance length with each team given its own numbers, on 2 scored "
        "under each, the best first:"
    )
    assert lines[2].split() == ["k", "error"]
    assert [line.split()[0] for line in lines[3:6]] == ["0.5", "5", "50"]
    assert lines[6] == "The best is k 0.5."
    transition = run(
        "backtest", "tune", "E2", "--from", "2025-01-20", "--to", "2025-01-20", "--draw", "transition",
        "--k", "1",
    ).splitlines()  # fmt: skip
    assert transition[1].startswith(
        "Log loss on transition with each team given its own numbers, on 6 scored"
    )
    refused = run(*asked, "--draw", "transition", "--k", "5", code=1)
    assert "The draw of transition is scored from E2, and E1 isn't one of them" in refused
