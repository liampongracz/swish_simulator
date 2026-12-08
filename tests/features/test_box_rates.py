"""Per-minute box rates (C12), counted from box scores planted by hand."""

from datetime import date, datetime
from pathlib import Path

import numpy as np
import pytest

from swish.common import Paths
from swish.db import visit
from swish.features import Context, build_context, read_registry
from swish.features.box_rates import STATS, Spread, fit_spread, growth_of, rate_of, spread_of
from swish.features.leaks import check
from tests.features.helpers import (
    CELTICS,
    LAKERS,
    NUGGETS,
    add_box_line,
    add_game,
    add_roster_spell,
    database,
    eastern,
    repo_registry,
)
from tests.features.test_team_strength import settings

LEBRON, AUSTIN, NIKOLA = 11, 12, 21
# Tuesday 20 January 2026: the Lakers at Denver. The league's rates are as of Monday the 19th.
GAME, GAME_DAY = "0022500615", date(2026, 1, 20)
AFTERNOON = eastern(GAME_DAY, 17)
K, PRIOR_K = 30.0, 60.0


@pytest.fixture
def paths(home: Path) -> Paths:
    paths = database(home)
    add_game(paths, GAME, GAME_DAY, LAKERS, NUGGETS, status="scheduled")
    for player, team in ((LEBRON, LAKERS), (AUSTIN, LAKERS), (NIKOLA, NUGGETS)):
        add_roster_spell(paths, player, team, eastern(date(2025, 10, 1), 12))
    return paths


def build(paths: Paths, cutoff: datetime = AFTERNOON, **numbers: float | None) -> Context:
    """Tonight's context, with every game of a season counting alike unless a half-life is given."""
    changed = {"half_life_games": None, "k": K, "prior_k": PRIOR_K} | numbers
    with visit(paths) as db:
        return build_context(db, paths, read_registry(settings(C12=changed)), GAME, cutoff, cached=False)


def rate(context: Context, stat: str = "points", player_id: int = LEBRON) -> float | None:
    team_id = NUGGETS if player_id == NIKOLA else LAKERS
    return context.number("C12", rate_of(stat), team_id=team_id, player_id=player_id)


def game(paths: Paths, game_id: str, day: date, season: int = 2025, **kind: str) -> None:
    add_game(paths, game_id, day, LAKERS, NUGGETS, season=season, **kind)  # type: ignore[arg-type]


def this_season(paths: Paths) -> None:
    """Two games of January. LeBron plays 30 minutes in each, for 30 points and then 18, and Nikola
    30 in the first, for 12."""
    game(paths, "0022500540", date(2026, 1, 8))
    game(paths, "0022500550", date(2026, 1, 10))
    add_box_line(
        paths, "0022500540", LEBRON, LAKERS, 30,
        points=30, rebounds=9, assists=6, threes=3, steals=2, blocks=1, turnovers=4,
    )  # fmt: skip
    add_box_line(paths, "0022500550", LEBRON, LAKERS, 30, points=18, rebounds=3)
    add_box_line(paths, "0022500540", NIKOLA, NUGGETS, 30, points=12, rebounds=12)


def test_a_rate_is_a_players_count_over_his_minutes_pulled_toward_the_leagues(paths: Paths) -> None:
    this_season(paths)
    context = build(paths)
    # The league has scored 60 points in 90 minutes. LeBron has 48 in 60, pulled by 30 minutes.
    league = 60 / 90
    assert rate(context) == pytest.approx((48 + K * league) / (60 + K), abs=1e-6)
    assert rate(context, player_id=NIKOLA) == pytest.approx((12 + K * league) / (30 + K), abs=1e-6)
    # Each statistic has its own count, and a rebound is one at either end.
    assert rate(context, "rebounds") == pytest.approx((12 + K * 24 / 90) / (60 + K), abs=1e-6)
    counts = {"assists": 6, "threes": 3, "steals": 2, "blocks": 1, "turnovers": 4}
    for stat, count in counts.items():
        assert rate(context, stat) == pytest.approx((count + K * count / 90) / (60 + K), abs=1e-6)
    names = {value.name for value in context.of("C12") if value.player_id == LEBRON}
    assert names == {rate_of(stat) for stat in STATS}
    # Three players' rates, and the league's two numbers for the spread of each statistic.
    assert len(context.of("C12")) == 3 * len(STATS) + 2 * len(STATS)
    # The sample is the minutes behind the rate, the prior's among them.
    [points] = [v for v in context.of("C12") if v.player_id == LEBRON and v.name == rate_of("points")]
    assert points.sample == pytest.approx(60 + K)


def test_a_player_with_no_game_has_the_leagues_rate_and_before_any_game_none(paths: Paths) -> None:
    before = build(paths)
    assert rate(before, player_id=AUSTIN) is None
    assert len(before.of("C12")) == 3 * len(STATS)
    this_season(paths)
    context = build(paths)
    assert rate(context, player_id=AUSTIN) == pytest.approx(60 / 90, abs=1e-6)
    [points] = [v for v in context.of("C12") if v.player_id == AUSTIN and v.name == rate_of("points")]
    assert points.sample == pytest.approx(K)


def test_last_seasons_rate_is_the_prior_and_is_itself_pulled_toward_the_leagues(paths: Paths) -> None:
    this_season(paths)
    # Last March LeBron played two games of 30 minutes for 15 points each, one of them for Boston.
    game(paths, "0022400900", date(2025, 3, 3), season=2024)
    game(paths, "0022400910", date(2025, 3, 5), season=2024)
    add_box_line(paths, "0022400900", LEBRON, LAKERS, 30, points=15)
    add_box_line(paths, "0022400910", LEBRON, CELTICS, 30, points=15)
    context = build(paths)
    # The league's rate is over both seasons: 90 points in 150 minutes.
    league = 90 / 150
    last = (30 + PRIOR_K * league) / (60 + PRIOR_K)
    assert rate(context) == pytest.approx((48 + K * last) / (60 + K), abs=1e-6)
    # Nikola has no game of last season, and is pulled straight toward the league's.
    assert rate(context, player_id=NIKOLA) == pytest.approx((12 + K * league) / (30 + K), abs=1e-6)
    # With no pull at all a rate is his own this season's.
    assert rate(build(paths, k=0.0)) == pytest.approx(48 / 60, abs=1e-6)


def test_this_seasons_newest_game_counts_most(paths: Paths) -> None:
    this_season(paths)
    # With a half-life of one game the first counts half: 15 + 18 points in 15 + 30 minutes.
    context = build(paths, half_life_games=1.0)
    assert rate(context) == pytest.approx((33 + K * 60 / 90) / (45 + K), abs=1e-6)


def test_a_line_that_lacks_a_count_and_a_preseason_game_are_left_out(paths: Paths) -> None:
    this_season(paths)
    plain = rate(build(paths))
    game(paths, "0012500010", date(2025, 10, 10), season_type="preseason")
    add_box_line(paths, "0012500010", LEBRON, LAKERS, 30, points=60)
    game(paths, "0022500560", date(2026, 1, 12))
    add_box_line(paths, "0022500560", LEBRON, LAKERS, 30, points=60, turnovers=None)
    context = build(paths)
    assert rate(context) == plain
    assert rate(context, "turnovers") == pytest.approx((4 + K * 4 / 90) / (60 + K), abs=1e-6)


def test_the_leagues_rate_is_as_of_the_latest_monday_and_his_own_is_up_to_the_cutoff(paths: Paths) -> None:
    this_season(paths)
    # Last night, Monday the 19th, LeBron scored 42 in 30 minutes.
    game(paths, "0022500600", date(2026, 1, 19))
    add_box_line(paths, "0022500600", LEBRON, LAKERS, 30, points=42)
    context = build(paths)
    assert rate(context) == pytest.approx((90 + K * 60 / 90) / (90 + K), abs=1e-6)
    # Nikola's own games are the same, and the league's rate waits for the next Monday.
    assert rate(context, player_id=NIKOLA) == pytest.approx((12 + K * 60 / 90) / (30 + K), abs=1e-6)


def test_a_spread_is_the_curve_of_squared_misses_against_the_counts_expected() -> None:
    # Three lines expected to be 1, 2 and 4, each missed by just what a curve of 1.5 for each count
    # expected and a quarter of its square gives: the fit finds the curve.
    expected = np.array([1.0, 2.0, 4.0])
    misses = np.sqrt(1.5 * expected + 0.25 * expected**2)
    assert fit_spread(expected, expected + misses) == Spread(1.5, 0.25, 3)
    assert fit_spread(expected, expected - misses) == Spread(1.5, 0.25, 3)
    # Misses that shrink as more is expected would bend the curve down. It is then the straight line
    # with the same total: squared misses of 4, 1 and 0 over 7 expected.
    assert fit_spread(expected, expected + np.array([2.0, 1.0, 0.0])) == Spread(round(5 / 7, 6), 0.0, 3)
    assert fit_spread(np.array([0.0]), np.array([0.0])) is None


def test_the_leagues_spread_is_fitted_on_what_each_players_other_games_say_of_each_game(paths: Paths) -> None:
    this_season(paths)
    context = build(paths)
    # The league scores 60 points in 90 minutes. For each line, the player's other games give his
    # rate, pulled by 30 minutes: LeBron's 30 points were expected to be (18 + 20) / 60 * 30 = 19,
    # his 18 to be (30 + 20) / 60 * 30 = 25, and Nikola's 12 to be 20 / 30 * 30 = 20. They missed by
    # 11, 7 and 8. The misses shrink as more is expected, so the spread is the straight line:
    # (121 + 49 + 64) / (19 + 25 + 20).
    assert context.number("C12", spread_of("points")) == pytest.approx(234 / 64, abs=1e-6)
    assert context.number("C12", growth_of("points")) == 0.0
    [value] = [value for value in context.of("C12") if value.name == spread_of("points")]
    assert (value.sample, value.team_id, value.player_id) == (3.0, None, None)
    # With no pull a player's one game has no other to go by, and he is given the league's rate.
    alone = build(paths, k=0.0)
    # LeBron's 30 were expected to be 18, his 18 to be 30, and Nikola's 12 to be 20.
    assert alone.number("C12", spread_of("points")) == pytest.approx((144 + 144 + 64) / 68, abs=1e-6)


def test_the_spreads_are_as_of_the_latest_monday_and_can_be_switched_off(paths: Paths) -> None:
    this_season(paths)
    before = build(paths).number("C12", spread_of("points"))
    game(paths, "0022500600", date(2026, 1, 19))
    add_box_line(paths, "0022500600", LEBRON, LAKERS, 30, points=42)
    assert build(paths).number("C12", spread_of("points")) == before
    off = build(paths, spreads=0.0)
    assert len(off.of("C12")) == 3 * len(STATS)
    assert off.number("C12", spread_of("points")) is None


def test_box_rates_read_nothing_from_after_the_cutoff(paths: Paths) -> None:
    this_season(paths)
    # Tonight's game is played, and one after it.
    add_box_line(paths, GAME, LEBRON, LAKERS, 40, points=50)
    game(paths, "0022500630", date(2026, 1, 22))
    add_box_line(paths, "0022500630", LEBRON, LAKERS, 40, points=50)
    found = check(paths, read_registry(repo_registry()), AFTERNOON)
    assert found.leaks == () and found.rows_forgotten > 0
    assert rate(build(paths)) == pytest.approx((48 + K * 60 / 90) / (60 + K), abs=1e-6)
