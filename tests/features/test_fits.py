"""What the fitted features share: the refit day, the games a fit reads, their weights and the
penalized regression. Worked examples that match by hand."""

import random
from datetime import date
from pathlib import Path

import pytest

from swish.common import Paths
from swish.db import visit
from swish.features import FeatureError
from swish.features.arithmetic import shrink, tally
from swish.features.fits import Column, Played, games_before, refit_day, ridge, sample, weights_by_game
from swish.features.known import Known
from tests.features.helpers import CELTICS, KNICKS, LAKERS, NUGGETS, add_game, database, eastern

LEAGUE: Column = ("league",)
# Both teams' possessions, for a game whose events are loaded.
COUNTED = (100, 100)
Rows = list[dict[Column, float]]


def played(season: int, home: int, away: int, number: int = 0) -> Played:
    """A game with nothing in it but its season and its two teams."""
    return Played(
        f"{number:010d}", season, "regular", date(season, 11, 1), home, away, False, 1, 4, 110, 100, 100, 100
    )


# The refit day.


def test_a_fit_is_as_of_the_latest_monday_on_or_before_the_cutoff() -> None:
    # 19 January 2026 is a Monday.
    assert refit_day(eastern(date(2026, 1, 19), 10)) == date(2026, 1, 19)
    assert refit_day(eastern(date(2026, 1, 22), 17)) == date(2026, 1, 19)
    assert refit_day(eastern(date(2026, 1, 25), 23, 59)) == date(2026, 1, 19)
    assert refit_day(eastern(date(2026, 1, 26), 0)) == date(2026, 1, 26)


# The games a fit reads.


@pytest.fixture
def paths(home: Path) -> Paths:
    paths = database(home)
    # Three seasons back, two back, last season and this one, all with possessions counted.
    add_game(paths, "0022200001", date(2022, 11, 1), LAKERS, NUGGETS, season=2022, possessions=COUNTED)
    add_game(paths, "0022300001", date(2023, 11, 1), LAKERS, NUGGETS, season=2023, possessions=COUNTED)
    add_game(paths, "0022400001", date(2024, 11, 1), LAKERS, NUGGETS, season=2024, possessions=COUNTED)
    add_game(paths, "0022500001", date(2026, 1, 14), LAKERS, NUGGETS, possessions=COUNTED)
    # A preseason game, a game whose possessions weren't counted, and one that isn't final.
    add_game(
        paths, "0012500001", date(2025, 10, 10), KNICKS, CELTICS, season_type="preseason", possessions=COUNTED
    )
    add_game(paths, "0022500002", date(2026, 1, 15), KNICKS, CELTICS)
    add_game(paths, "0022500003", date(2026, 1, 16), KNICKS, CELTICS, status="postponed", possessions=COUNTED)
    # Sunday the 18th, and Monday the 19th.
    add_game(paths, "0022500004", date(2026, 1, 18), KNICKS, CELTICS, periods=5, possessions=COUNTED)
    add_game(paths, "0022500005", date(2026, 1, 19), KNICKS, CELTICS, possessions=COUNTED)
    return paths


def read(paths: Paths, day: date, hour: int, seasons: int) -> list[str]:
    with visit(paths) as db, Known(db, eastern(day, hour)) as known:
        return [game.game_id for game in games_before(known, 2025, seasons)]


def test_a_fit_reads_the_finished_games_of_its_seasons_with_possessions_counted(paths: Paths) -> None:
    thursday = date(2026, 1, 22)
    assert read(paths, thursday, 17, 1) == ["0022500001", "0022500004"]
    assert read(paths, thursday, 17, 2) == ["0022400001", "0022500001", "0022500004"]
    assert read(paths, thursday, 17, 3) == ["0022300001", "0022400001", "0022500001", "0022500004"]
    with visit(paths) as db, Known(db, eastern(thursday, 17)) as known:
        with pytest.raises(FeatureError, match="reads 1 to 3 seasons"):
            games_before(known, 2025, 4)
        [*_, sunday] = games_before(known, 2025, 1)
    assert (sunday.minutes, sunday.possessions, sunday.is_playoff) == (53, 100, False)


def test_a_fit_reads_only_games_before_the_monday_of_the_cutoffs_week(paths: Paths) -> None:
    # Monday's game is known by Tuesday morning, and no fit uses it until the next Monday.
    for day in (date(2026, 1, 19), date(2026, 1, 20), date(2026, 1, 25)):
        assert read(paths, day, 17, 1) == ["0022500001", "0022500004"]
    assert read(paths, date(2026, 1, 26), 10, 1) == ["0022500001", "0022500004", "0022500005"]
    # Before six on Monday morning Sunday's result isn't known yet, whatever the refit day.
    assert read(paths, date(2026, 1, 19), 5, 1) == ["0022500001"]


# The weights.


def test_a_game_is_as_old_as_the_average_of_its_two_teams_ages() -> None:
    games = [
        played(2024, LAKERS, NUGGETS, 1),
        played(2025, LAKERS, KNICKS, 2),
        played(2025, NUGGETS, KNICKS, 3),
    ]
    # With a summer worth 10 games, the first game is 11 games old for both of its teams. The second
    # is the Lakers' newest and one back for the Knicks, so half a game old. The third is the newest
    # for both.
    assert weights_by_game(games, 2025, 10, 10) == [0.5**1.1, 0.5**0.05, 1.0]
    assert weights_by_game(games, 2025, None, 10) == [1.0, 1.0, 1.0]
    assert weights_by_game([], 2025, 10, 10) == []


# The regression.


def test_with_no_penalty_the_regression_is_plain_least_squares() -> None:
    rows: Rows = [{LEAGUE: 1.0, ("team", 1): 1.0}, {LEAGUE: 1.0, ("team", 2): 1.0}, {LEAGUE: 1.0}]
    assert ridge(rows, [13.0, 8.0, 10.0], [1.0, 1.0, 1.0], {}) == {
        LEAGUE: 10.0,
        ("team", 1): 3.0,
        ("team", 2): -2.0,
    }
    # A weighted average: 10 three times over and 20 once.
    assert ridge([{LEAGUE: 1.0}, {LEAGUE: 1.0}], [10.0, 20.0], [3.0, 1.0], {}) == {LEAGUE: 12.5}
    assert ridge([], [], [], {}) == {}


def test_a_penalty_of_k_pulls_an_effect_toward_zero_as_k_games_at_zero_would() -> None:
    # Four games at 10 and a penalty of 4: (40 + 4 x 0) / (4 + 4).
    rows: Rows = [{("team", 1): 1.0}] * 4
    assert ridge(rows, [10.0] * 4, [1.0] * 4, {"team": 4.0}) == {("team", 1): 5.0}
    # It is the shrinkage every rate uses, with the prior at zero.
    shrunk = shrink(tally([10.0] * 4, [1.0] * 4), 0.0, 4.0)
    assert shrunk is not None and shrunk.rate == 5.0
    # A kind with no penalty isn't pulled.
    assert ridge(rows, [10.0] * 4, [1.0] * 4, {"venue": 4.0}) == {("team", 1): 10.0}


def test_effects_the_rows_cannot_tell_apart_come_out_as_the_smallest_that_fit() -> None:
    rows: Rows = [{("team", 1): 1.0, ("team", 2): 1.0}] * 2
    assert ridge(rows, [10.0, 10.0], [1.0, 1.0], {}) == {("team", 1): 5.0, ("team", 2): 5.0}


def test_the_regression_gives_the_same_numbers_whatever_order_the_games_come_in() -> None:
    chance = random.Random(11)
    rows: Rows = []
    outcomes: list[float] = []
    for _ in range(300):
        home, away = chance.sample(range(30), 2)
        rows.append({LEAGUE: 1.0, ("offense", home): 1.0, ("defense", away): 1.0})
        outcomes.append(chance.gauss(110, 12))
    weights = [chance.random() for _ in rows]
    penalties = {"offense": 15.0, "defense": 15.0}
    first = ridge(rows, outcomes, weights, penalties)
    order = list(range(300))
    chance.shuffle(order)
    again = ridge(
        [rows[i] for i in order], [outcomes[i] for i in order], [weights[i] for i in order], penalties
    )
    assert first == again and len(first) == 61


def test_the_regression_refuses_what_cannot_be_a_fit() -> None:
    with pytest.raises(FeatureError, match="one of each for each observation"):
        ridge([{LEAGUE: 1.0}], [1.0, 2.0], [1.0], {})
    with pytest.raises(FeatureError, match="below 0"):
        ridge([{LEAGUE: 1.0}], [1.0], [-1.0], {})
    with pytest.raises(FeatureError, match="below 0"):
        ridge([{LEAGUE: 1.0}], [1.0], [1.0], {"league": -1.0})


def test_the_sample_behind_an_effect_counts_the_penalty_as_k_games() -> None:
    assert sample([1.0] * 10, 5.0) == 15.0
    assert sample([], 5.0) == 5.0
    # Uneven weights say less than even ones, as for every rate.
    weights = [1.0, 0.5, 0.25]
    shrunk = shrink(tally([0.0] * 3, [1.0] * 3, weights), 0.0, 5.0)
    assert shrunk is not None and sample(weights, 5.0) == round(shrunk.sample, 6) < 8.0
