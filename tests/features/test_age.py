"""Age and experience (P1), fitted on pairs of seasons planted by hand, and how it carries a player's
rate of last season into this one (C12)."""

from collections import defaultdict
from datetime import date
from pathlib import Path

import pytest

from swish.common import Paths
from swish.db import visit
from swish.features import Context, build_context, read_registry
from swish.features.arithmetic import Tally
from swish.features.box_rates import (
    AGE_PRIOR,
    ROLE_PRIOR,
    SIZE_PRIOR,
    SLOT_PRIOR,
    STATS,
    AgeLevels,
    aged,
    carried_of,
    rate_of,
)
from swish.features.leaks import check
from swish.features.player_profile import CARRIED_BETWEEN, DAYS_IN_A_YEAR, PRIME_AGE, AgeLine
from tests.features.helpers import (
    LAKERS,
    NUGGETS,
    add_box_line,
    add_game,
    add_player,
    add_player_season,
    add_roster_spell,
    batch,
    database,
    eastern,
    repo_registry,
)
from tests.features.test_team_strength import settings

# Tuesday 20 January 2026: the Lakers at Denver, in the season of 2025-26.
GAME, GAME_DAY = "0022500615", date(2026, 1, 20)
AFTERNOON = eastern(GAME_DAY, 17)
# On the Lakers: a player of 27, one of 21 whose last season was his first, one of 35, a rookie, and
# one who isn't on file. On the Nuggets: one whose birth date isn't on file.
PRIME, SECOND_YEAR, OLD, ROOKIE, NOT_ON_FILE, NO_BIRTHDAY = 11, 12, 13, 14, 15, 21
TEAM_OF = {PRIME: LAKERS, SECOND_YEAR: LAKERS, OLD: LAKERS, ROOKIE: LAKERS, NOT_ON_FILE: LAKERS}
TEAM_OF |= {NO_BIRTHDAY: NUGGETS}
BORN = {
    PRIME: date(1998, 6, 1),
    SECOND_YEAR: date(2004, 6, 1),
    OLD: date(1990, 6, 1),
    ROOKIE: date(2005, 6, 1),
}
# The league does half of each count a minute in every season planted.
LEAGUE_RATE = 0.5
# How the planted players' rates went from one season to the next, as multiples of the league's: the
# later is 0.1 plus the earlier times 0.9 at 27, 0.02 less for each year above it, and 0.1 more
# after a first season.
LEVEL, AT_PRIME, PER_YEAR, SECOND = 0.1, 0.9, -0.02, 0.1
# The planted players with a season in 2023-24 and one in 2024-25: the multiple of the league's rate
# in the earlier, the age in the later, and whether the earlier was a first season.
PAIRS = {
    301: (1.0, 27, False),
    302: (0.5, 22, False),
    303: (1.5, 34, False),
    304: (0.8, 21, True),
    305: (1.2, 30, False),
    306: (0.6, 24, True),
}


def carried(age: float, second: bool = False) -> float:
    return AT_PRIME + PER_YEAR * (age - PRIME_AGE) + (SECOND if second else 0.0)


class League:
    """The seasons being planted, with the minutes and counts put in each so far."""

    def __init__(self, paths: Paths) -> None:
        self.paths = paths
        self.minutes: dict[int, float] = defaultdict(float)
        self.counts: dict[int, float] = defaultdict(float)

    def season(self, player_id: int, season: int, minutes: float, multiple: float, age: float = 27) -> None:
        """One season's totals, with each count at the multiple given of the league's rate."""
        count = multiple * LEAGUE_RATE * minutes
        add_player_season(
            self.paths, player_id, season, minutes, age=age,
            points=count, rebounds=count, assists=count, threes=count, steals=count, blocks=count,
            turnovers=count,
        )  # fmt: skip
        self.minutes[season] += minutes
        self.counts[season] += count

    def fill(self) -> None:
        """One more player in each season, who plays no other, with the 20,000 minutes and the
        counts that bring the league's rate to ``LEAGUE_RATE``."""
        for season in sorted(self.minutes):
            minutes = self.minutes[season] + 20000
            add_player(self.paths, 900 + season % 100)
            self.season(
                900 + season % 100, season, 20000, (LEAGUE_RATE * minutes - self.counts[season]) / 10000
            )


def plant(league: League) -> None:
    """Three seasons in which every pair of a planted player's seasons is exactly on the planted
    line. One whose 2023-24 wasn't his first also played 2022-23, the table's first season."""
    for player, (earlier, age, second) in PAIRS.items():
        add_player(league.paths, player)
        league.season(player, 2024, 1500, LEVEL + earlier * carried(age, second), age)
        league.season(player, 2023, 1500, earlier, age - 1)
        if not second:
            league.season(player, 2022, 1500, (earlier - LEVEL) / carried(age - 1), age - 2)


@pytest.fixture
def paths(home: Path) -> Paths:
    """Tonight's game and rosters, and the planted seasons. Tonight's veterans played 2022-23 and
    2024-25 and not the season between, so none of their seasons is one of a pair."""
    paths = database(home)
    with batch(paths):
        add_game(paths, GAME, GAME_DAY, LAKERS, NUGGETS, status="scheduled")
        for player, team in TEAM_OF.items():
            add_roster_spell(paths, player, team, eastern(date(2025, 10, 1), 12))
        league = League(paths)
        for player in (PRIME, SECOND_YEAR, OLD, ROOKIE, NO_BIRTHDAY):
            add_player(paths, player, born=BORN.get(player))
        for player in (PRIME, OLD, NO_BIRTHDAY):
            league.season(player, 2022, 1000, 1.0)
            league.season(player, 2024, 1000, 1.0)
        league.season(SECOND_YEAR, 2024, 1000, 1.0)
        plant(league)
        league.fill()
    return paths


def build(paths: Paths, **numbers: float | None) -> Context:
    """Tonight's context, with every game of a season counting alike in the box rates, and age the
    only prior of step 1.5b in use, whatever the registry has settled on."""
    changed = {"half_life_games": None, SLOT_PRIOR: 0, SIZE_PRIOR: 0, AGE_PRIOR: 1, ROLE_PRIOR: 0} | numbers
    with visit(paths) as db:
        return build_context(db, paths, read_registry(settings(C12=changed)), GAME, AFTERNOON, cached=False)


def age(context: Context, name: str, player_id: int) -> float | None:
    return context.number("P1", name, team_id=TEAM_OF[player_id], player_id=player_id)


def shares(context: Context, player_id: int) -> list[float | None]:
    return [age(context, carried_of(stat), player_id) for stat in STATS]


# The line.


def test_a_line_carries_more_of_a_young_players_rate_and_most_after_his_first_season() -> None:
    line = AgeLine(level=0.1, at_prime=0.9, per_year=-0.02, second_year=0.1, pairs=10)
    assert line.carried(27, False) == pytest.approx(0.9)
    assert line.carried(22, False) == pytest.approx(1.0)
    assert line.carried(22, True) == pytest.approx(1.1)
    assert line.carried(35, False) == pytest.approx(0.74)
    # A player with no birth date is taken for 27.
    assert line.carried(None, False) == pytest.approx(0.9)
    # The share is held between a half and one and a half.
    steep = AgeLine(level=0.0, at_prime=1.0, per_year=-0.2, second_year=0.0, pairs=10)
    assert (steep.carried(40, False), steep.carried(19, False)) == CARRIED_BETWEEN


def test_last_seasons_tally_is_carried_as_a_start_plus_a_share_of_what_it_was() -> None:
    last = Tally(60.0, 30.0, 30.0)
    assert aged(last, 0.5, 0.2) == Tally(0.5 * 60 + 0.2 * 30, 30.0, 30.0)
    # With nothing behind him there is nothing to carry, and no count goes below none.
    assert aged(Tally(0.0, 0.0, 0.0), 0.9, 0.1) == Tally(0.0, 0.0, 0.0)
    assert aged(last, 0.5, -2.0) == Tally(0.0, 30.0, 30.0)


# What the feature gives.


def test_a_player_is_given_the_share_players_of_his_age_carried_and_the_league_its_level(
    paths: Paths,
) -> None:
    context = build(paths)
    many = len(STATS)
    levels = context.table("P1", AgeLevels)
    assert levels is not None and list(levels.by_stat) == list(STATS)
    assert [levels.by_stat[stat].level for stat in STATS] == [pytest.approx(LEVEL)] * many
    assert shares(context, PRIME) == [pytest.approx(carried(27))] * many
    assert shares(context, OLD) == [pytest.approx(carried(35))] * many
    # The one of 21 played his first season last season.
    assert shares(context, SECOND_YEAR) == [pytest.approx(carried(21, True))] * many
    # One with no birth date is taken for 27.
    assert shares(context, NO_BIRTHDAY) == [pytest.approx(carried(27))] * many
    # The sample is the pairs of seasons the lines were fitted on: two of each of the four planted
    # players whose 2023-24 wasn't a first season, and one of each of the other two.
    assert {value.sample for value in context.of("P1") if value.sample is not None} == {10.0}
    assert {level.pairs for level in levels.by_stat.values()} == {10}


def test_every_player_on_file_has_his_age_on_the_day_and_his_seasons(paths: Paths) -> None:
    context = build(paths)
    assert age(context, "age", PRIME) == pytest.approx((GAME_DAY - BORN[PRIME]).days / DAYS_IN_A_YEAR)
    assert 27.6 < (age(context, "age", PRIME) or 0) < 27.7
    assert age(context, "age", NO_BIRTHDAY) is None
    assert [age(context, "seasons", player) for player in (PRIME, SECOND_YEAR, ROOKIE)] == [2, 1, 0]
    # One who isn't on file has nothing at all.
    assert {value.player_id for value in context.of("P1")} == {
        PRIME, SECOND_YEAR, OLD, ROOKIE, NO_BIRTHDAY,
    }  # fmt: skip


def test_with_no_pair_of_seasons_on_file_a_player_has_only_his_age_and_seasons(home: Path) -> None:
    paths = database(home)
    add_game(paths, GAME, GAME_DAY, LAKERS, NUGGETS, status="scheduled")
    add_roster_spell(paths, PRIME, LAKERS, eastern(date(2025, 10, 1), 12))
    add_player(paths, PRIME, born=BORN[PRIME])
    League(paths).season(PRIME, 2024, 1000, 1.0)
    context = build(paths)
    assert {value.name for value in context.of("P1")} == {"age", "seasons"}


def test_the_season_being_played_is_not_fitted_on(paths: Paths) -> None:
    before = build(paths)
    # Long after, the database has this season's totals, in which every planted player did nothing.
    league = League(paths)
    for player in PAIRS:
        league.season(player, 2025, 1500, 0.0)
    league.season(SECOND_YEAR, 2025, 1500, 0.0)
    after = build(paths)
    assert after.of("P1") == before.of("P1")
    assert after.table("P1", AgeLevels) == before.table("P1", AgeLevels) is not None


def test_age_reads_nothing_from_after_the_cutoff(paths: Paths) -> None:
    League(paths).season(301, 2025, 1500, 0.0)
    found = check(paths, read_registry(repo_registry()), AFTERNOON)
    assert found.leaks == () and found.forgot("ref.player_seasons") > 0


# How a rate is carried.


def rate(context: Context, player_id: int, stat: str = "points") -> float | None:
    return context.number("C12", rate_of(stat), team_id=TEAM_OF[player_id], player_id=player_id)


def test_a_players_rate_last_season_is_carried_by_his_age_before_it_is_pulled_anywhere(paths: Paths) -> None:
    # A game of each of the last two seasons. The one with no birth date scores a point a minute in
    # both, and the player of 35 scored two a minute last season.
    add_game(paths, "0022400900", date(2025, 3, 5), LAKERS, NUGGETS, season=2024)
    add_game(paths, "0022500540", date(2026, 1, 8), LAKERS, NUGGETS)
    for game_id in ("0022400900", "0022500540"):
        add_box_line(paths, game_id, NO_BIRTHDAY, NUGGETS, 30, points=30)
    add_box_line(paths, "0022400900", OLD, LAKERS, 30, points=60)
    # The league scored 120 points in 90 minutes over the two seasons.
    league = 120 / 90
    context = build(paths, prior_k=30.0)
    # He carries 0.74 of his 60 points, on top of the level's tenth of the league's rate for each of
    # his 30 minutes.
    counts = carried(35) * 60 + LEVEL * league * 30
    assert rate(context, OLD) == pytest.approx((counts + 30 * league) / (30 + 30))
    off = build(paths, prior_k=30.0, **{AGE_PRIOR: 0})
    assert rate(off, OLD) == pytest.approx((60 + 30 * league) / (30 + 30))
    # A player with no game of last season has nothing to carry.
    assert rate(context, ROOKIE) == rate(off, ROOKIE)
    # Age's own values and its table are the same either way.
    assert off.of("P1") == context.of("P1")
    assert off.table("P1", AgeLevels) == context.table("P1", AgeLevels)
