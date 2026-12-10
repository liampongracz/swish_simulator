"""Per-minute box rates (C12), counted from box scores planted by hand."""

from datetime import date, datetime
from pathlib import Path

import numpy as np
import pytest

from swish.common import Paths
from swish.db import visit
from swish.features import Context, build_context, read_registry
from swish.features.arithmetic import games_ago, layered, recency_weights, tally
from swish.features.box_rates import (
    AT_A_TIME,
    LIFT_LEAST_USUAL,
    LIFTS,
    LUMPS,
    STATS,
    Spread,
    fit_lift,
    fit_spread,
    growth_of,
    in_of,
    k_of,
    lift_of,
    past_usual,
    rate_of,
    rates_as_they_stood,
    spread_of,
    usual_minutes,
)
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
    finish_game,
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


def build(paths: Paths, cutoff: datetime = AFTERNOON, k: float = K, **numbers: float | None) -> Context:
    """Tonight's context, with every game of a season counting alike unless a half-life is given,
    every statistic pulled by the one k unless it is given its own, and neither the lift nor the
    lumps of the ranges unless they are asked for, whatever the registry has settled on."""
    changed = (
        {"half_life_games": None, "prior_k": PRIOR_K, LIFTS: 0, LUMPS: 0}
        | {k_of(stat): k for stat in STATS}
        | numbers
    )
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


def test_each_statistic_is_pulled_by_its_own_k(paths: Paths) -> None:
    this_season(paths)
    # LeBron has 48 points and 12 rebounds in 60 minutes, and the league 60 points and 24 rebounds in
    # 90. Rebounds are pulled by ten times as many minutes as points.
    context = build(paths, rebounds_k=10 * K)
    assert rate(context) == pytest.approx((48 + K * 60 / 90) / (60 + K), abs=1e-6)
    assert rate(context, "rebounds") == pytest.approx((12 + 10 * K * 24 / 90) / (60 + 10 * K), abs=1e-6)
    [rebounds] = [v for v in context.of("C12") if v.player_id == LEBRON and v.name == rate_of("rebounds")]
    assert rebounds.sample == pytest.approx(60 + 10 * K)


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


def test_a_rate_as_it_stood_is_the_rate_box_rates_gives_from_the_earlier_games_alone() -> None:
    # Four hundred made-up lines of eleven players over three seasons, oldest first, with two
    # statistics. Each line's rate as it stood is set against the same arithmetic box_rates uses,
    # done a line at a time on the player's earlier lines.
    random = np.random.default_rng(7)
    count = 400
    player = random.integers(1, 12, count).astype(float)
    season = np.sort(random.integers(2023, 2026, count)).astype(float)
    minutes = random.uniform(1.0, 40.0, count)
    counts = random.poisson(minutes[:, None] * np.array([0.5, 0.05])).astype(float)
    league = counts.sum(axis=0) / minutes.sum()
    for half_life, prior_k, ks in (
        (20.0, 30.0, (125.0, 500.0)),
        (3.0, 60.0, (0.0, 30.0)),
        (None, 0.0, (125.0, 0.0)),
    ):
        stood = rates_as_they_stood(
            player, season, minutes, counts, league, half_life=half_life, prior_k=prior_k, ks=ks
        )
        none = 0
        for line in range(count):
            his = [one for one in range(line) if player[one] == player[line]]
            last = [one for one in his if season[one] == season[line] - 1]
            this = [one for one in his if season[one] == season[line]]
            weights = recency_weights(
                games_ago([int(season[line])] * len(this), int(season[line])), half_life
            )
            for column, k in enumerate(ks):
                before = tally(list(counts[last, column]), list(minutes[last]))
                now = tally(list(counts[this, column]), list(minutes[this]), weights)
                expected = layered(float(league[column]), [(before, prior_k), (now, k)])
                if expected is None:
                    none += 1
                    assert np.isnan(stood[line, column])
                else:
                    assert stood[line, column] == pytest.approx(expected.rate, rel=1e-9)
        # Only with no pull toward the league is there a line with no rate: a first game.
        assert (none > 0) == (prior_k == 0)


def test_the_leagues_spread_is_fitted_on_each_players_rate_as_it_stood_before_each_game(paths: Paths) -> None:
    this_season(paths)
    context = build(paths)
    # The league scores 60 points in 90 minutes. Before his first game a player has the league's
    # rate, so LeBron's 30 points and Nikola's 12 were each expected to be 20. Before his second
    # LeBron had 30 points in 30 minutes, pulled by 30 minutes: (30 + 20) / 60 * 30 = 25, and he
    # scored 18. They missed by 10, 8 and 7. The misses shrink as more is expected, so the spread is
    # the straight line: (100 + 64 + 49) / (20 + 20 + 25).
    assert context.number("C12", spread_of("points")) == pytest.approx(213 / 65, abs=1e-6)
    assert context.number("C12", growth_of("points")) == 0.0
    [value] = [value for value in context.of("C12") if value.name == spread_of("points")]
    assert (value.sample, value.team_id, value.player_id) == (3.0, None, None)
    # With no pull LeBron's second game was expected to go as his first did: 30, and he missed by 12.
    # Squared misses of 100, 64 and 144 against 20, 20 and 30 expected are a curve that bends up.
    alone = build(paths, k=0.0)
    assert alone.number("C12", spread_of("points")) == pytest.approx(2.7, abs=1e-6)
    assert alone.number("C12", growth_of("points")) == pytest.approx(0.07, abs=1e-6)


def test_the_season_before_last_is_what_last_seasons_lines_are_set_against_and_is_not_fitted_on(
    paths: Paths,
) -> None:
    this_season(paths)
    # Two seasons ago LeBron scored 60 in 30 minutes, and last season 15 in 30.
    game(paths, "0022300900", date(2024, 3, 3), season=2023)
    game(paths, "0022400900", date(2025, 3, 3), season=2024)
    add_box_line(paths, "0022300900", LEBRON, LAKERS, 30, points=60)
    add_box_line(paths, "0022400900", LEBRON, LAKERS, 30, points=15)
    context = build(paths)
    # The league's rate is over this season and last: 75 points in 120 minutes. Last season's line
    # was expected to be what the season before said, pulled toward the league's by 60 minutes:
    # (60 + 37.5) / 90 * 30 = 32.5. This season LeBron's first game was expected to be
    # (15 + 37.5) / 90 * 30 = 17.5, Nikola's 18.75, and LeBron's second (30 + 17.5) / 60 * 30 = 23.75.
    fitted = fit_spread(np.array([32.5, 17.5, 18.75, 23.75]), np.array([15.0, 30.0, 12.0, 18.0]))
    assert fitted is not None
    assert context.number("C12", spread_of("points")) == pytest.approx(fitted.per_count, abs=1e-6)
    assert context.number("C12", growth_of("points")) == pytest.approx(fitted.growth, abs=1e-6)
    [value] = [value for value in context.of("C12") if value.name == spread_of("points")]
    # Four lines are fitted on, and the one of two seasons ago is not among them.
    assert value.sample == 4.0


def test_the_spreads_are_as_of_the_latest_monday_and_can_be_switched_off(paths: Paths) -> None:
    this_season(paths)
    before = build(paths).number("C12", spread_of("points"))
    game(paths, "0022500600", date(2026, 1, 19))
    add_box_line(paths, "0022500600", LEBRON, LAKERS, 30, points=42)
    assert build(paths).number("C12", spread_of("points")) == before
    off = build(paths, spreads=0.0)
    assert len(off.of("C12")) == 3 * len(STATS)
    assert off.number("C12", spread_of("points")) is None


def test_a_lift_is_how_much_faster_than_the_minutes_a_count_grows() -> None:
    # Minutes of half, the same and twice the usual, as the logarithm of one over the other.
    assert past_usual(np.array([10.0, 20.0, 40.0]), 20.0) == pytest.approx([-np.log(2), 0.0, np.log(2)])
    # Under a minute counts as a minute, played or usual.
    assert past_usual(np.array([0.2, 3.0]), np.array([3.0, 0.5])) == pytest.approx([-np.log(3), np.log(3)])
    # Counts that grow as the minutes to the power of 1.3: the lift is 0.3.
    usual = np.full(6, 20.0)
    minutes = np.array([5.0, 10.0, 20.0, 20.0, 30.0, 40.0])
    apart = past_usual(minutes, usual)
    expected = 0.5 * minutes
    assert fit_lift(expected, expected * np.exp(0.3 * apart), apart) == pytest.approx(0.3, abs=1e-6)
    assert fit_lift(expected, expected * np.exp(-0.2 * apart), apart) == pytest.approx(-0.2, abs=1e-6)
    assert fit_lift(expected, expected, apart) == 0.0
    # It is held within one of none, and there is none where nobody was apart from his usual.
    assert fit_lift(expected, expected * np.exp(3 * apart), apart) == 1.0
    assert fit_lift(expected, expected, np.zeros(6)) is None


def test_a_players_usual_minutes_are_those_of_his_earlier_games() -> None:
    # One player's three games of last season and three of this, and another's one game.
    player = np.array([1.0, 1.0, 1.0, 2.0, 1.0, 1.0, 1.0])
    season = np.array([2024.0, 2024.0, 2024.0, 2025.0, 2025.0, 2025.0, 2025.0])
    minutes = np.array([10.0, 20.0, 30.0, 12.0, 30.0, 20.0, 34.0])
    usual = usual_minutes(player, season, minutes, half_life=None)
    # Nothing before his first game ever. Then the mean of his earlier games of the season, and
    # before his first of a season the mean of the season before.
    assert np.isnan(usual[0]) and np.isnan(usual[3])
    assert usual[[1, 2, 4, 5, 6]] == pytest.approx([10.0, 15.0, 20.0, 30.0, 25.0])
    # With a half-life of one game the game before counts twice the one before that.
    assert usual_minutes(player, season, minutes, half_life=1.0)[6] == pytest.approx((20 + 30 / 2) / 1.5)


@pytest.mark.parametrize("half_life", [0.5, 1.0, 2.0, 20.0, None])
def test_a_short_half_life_loses_no_digits_however_many_players_come_before(
    half_life: float | None,
) -> None:
    # Five hundred players who each play 82 games of 30 minutes and score 15, a game a day. Summed
    # in one run over every player, a half-life of one game left the last player with usual minutes
    # of none before his second game, and a half-life of two games with 32.
    players, games = 500, 82
    player = np.tile(np.arange(1.0, players + 1), games)
    season = np.full(players * games, 2025.0)
    minutes = np.full(players * games, 30.0)
    usual = usual_minutes(player, season, minutes, half_life=half_life)
    assert np.isnan(usual[:players]).all()
    assert usual[players:] == pytest.approx(30.0, rel=1e-12)
    points = np.full((players * games, 1), 15.0)
    stood = rates_as_they_stood(
        player, season, minutes, points, np.array([0.5]), half_life=half_life, prior_k=0.0, ks=(0.0,)
    )
    assert stood[players:, 0] == pytest.approx(0.5, rel=1e-12)


def test_the_leagues_lift_is_fitted_first_and_the_spread_around_it(paths: Paths) -> None:
    this_season(paths)
    # LeBron's third game is 15 minutes, half his usual 30, and he scores 7.
    game(paths, "0022500560", date(2026, 1, 12))
    add_box_line(paths, "0022500560", LEBRON, LAKERS, 15, points=7)
    plain, lifted = build(paths), build(paths, lifts=1.0)
    assert plain.number("C12", lift_of("points")) is None
    # The league scores 67 points in 105 minutes. His first two games were his usual 30 minutes, or
    # his first ever, as Nikola's was, so only the third says anything of the lift. He stood at
    # (48 + 30 * 67 / 105) / 90 a minute, which is 11.19 points in 15 minutes, and scored 7: the
    # lift is what has 11.19 * (1 / 2) ** lift come to 7, about 0.68.
    stood = (48 + K * 67 / 105) / 90 * 15
    lift = np.log(stood / 7) / np.log(2)
    assert lifted.number("C12", lift_of("points")) == pytest.approx(lift, abs=1e-5)
    [value] = [value for value in lifted.of("C12") if value.name == lift_of("points")]
    assert (value.sample, value.team_id, value.player_id) == (4.0, None, None)
    # The spread is then of the misses from the counts expected with the lift, so the third game
    # misses by nothing and the spread is smaller than it was.
    first = 67 / 105 * 30
    second = (30 + K * 67 / 105) / 60 * 30
    expected, counts = np.array([first, first, second, 7.0]), np.array([30.0, 12.0, 18.0, 7.0])
    fitted = fit_spread(expected, counts)
    assert fitted is not None
    assert lifted.number("C12", spread_of("points")) == pytest.approx(fitted.per_count, abs=1e-4)
    assert fitted.per_count < (plain.number("C12", spread_of("points")) or 0.0)
    # Rebounds have a lift of their own. A statistic nobody has a count of has a lift of none.
    assert lifted.number("C12", lift_of("rebounds")) != lifted.number("C12", lift_of("points"))
    # With the spreads off there is no lift either.
    assert build(paths, lifts=1.0, spreads=0.0).number("C12", lift_of("points")) is None


def test_a_player_of_few_usual_minutes_says_nothing_of_the_lift(paths: Paths) -> None:
    this_season(paths)
    # Austin plays 6 minutes and then 24, four times his usual, and scores far more for each of them.
    add_box_line(paths, "0022500540", AUSTIN, LAKERS, 6, points=1)
    add_box_line(paths, "0022500550", AUSTIN, LAKERS, 24, points=20)
    # His is the only line apart from its player's usual minutes, and 6 is under the 12 a lift is
    # fitted from, so there is no lift. The spread is still of his lines with the rest.
    lifted = build(paths, lifts=1.0)
    assert LIFT_LEAST_USUAL == 12.0 and lifted.number("C12", lift_of("points")) == 0.0
    [value] = [value for value in lifted.of("C12") if value.name == spread_of("points")]
    assert value.sample == 5.0
    assert lifted.number("C12", spread_of("points")) == build(paths).number("C12", spread_of("points"))


def test_the_shares_of_the_leagues_makes_are_given_for_the_points(paths: Paths) -> None:
    this_season(paths)
    # The box scores above don't say how a point was made, so there are no shares.
    assert build(paths, lumps=1.0).number("C12", in_of("points", "ones")) is None
    # Two more lines that do: 4 free throws, 10 field goals of which 3 are threes, and then 6 free
    # throws and 5 field goals of which 2 are threes. That is 10 ones, 10 twos and 5 threes.
    game(paths, "0022500560", date(2026, 1, 12))
    add_box_line(paths, "0022500560", LEBRON, LAKERS, 30, points=27, threes=3, field_goals=10, free_throws=4)
    add_box_line(paths, "0022500560", NIKOLA, NUGGETS, 30, points=18, threes=2, field_goals=5, free_throws=6)
    context = build(paths, lumps=1.0)
    shares = [context.number("C12", in_of("points", size)) for size in AT_A_TIME]
    assert shares == [0.4, 0.4, 0.2]
    # They are the league's, and only the points have them.
    names = {value.name for value in context.of("C12") if value.player_id is None}
    assert names == {spread_of(stat) for stat in STATS} | {growth_of(stat) for stat in STATS} | {
        in_of("points", size) for size in AT_A_TIME
    }
    # A game of the Monday of the week is not read yet, and the switch leaves them out.
    game(paths, "0022500600", date(2026, 1, 19))
    add_box_line(paths, "0022500600", LEBRON, LAKERS, 30, points=9, threes=3, field_goals=3, free_throws=0)
    assert build(paths, lumps=1.0).number("C12", in_of("points", "threes")) == 0.2
    assert build(paths).number("C12", in_of("points", "ones")) is None
    assert build(paths, lumps=1.0, spreads=0.0).number("C12", in_of("points", "ones")) is None


def test_box_rates_read_nothing_from_after_the_cutoff(paths: Paths) -> None:
    this_season(paths)
    # Tonight's game is played, and one after it.
    finish_game(paths, GAME)
    add_box_line(paths, GAME, LEBRON, LAKERS, 40, points=50)
    game(paths, "0022500630", date(2026, 1, 22))
    add_box_line(paths, "0022500630", LEBRON, LAKERS, 40, points=50)
    found = check(paths, read_registry(repo_registry()), AFTERNOON)
    assert found.leaks == ()
    assert found.forgot("core.games") == 2 and found.forgot("core.player_games") == 2
    assert rate(build(paths)) == pytest.approx((48 + K * 60 / 90) / (60 + K), abs=1e-6)
