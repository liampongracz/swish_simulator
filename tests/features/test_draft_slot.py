"""The draft slot (P5), fitted on season totals planted by hand, and the prior it gives a rookie's
per-minute rates (C12)."""

from collections.abc import Hashable
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pytest

from swish.common import Paths
from swish.db import visit
from swish.features import Context, Value, build_context, read_registry
from swish.features.box_rates import (
    AGE_PRIOR,
    ROLE_PRIOR,
    SIZE_PRIOR,
    SLOT_PRIOR,
    STATS,
    k_of,
    rate_of,
    times_league_of,
)
from swish.features.known import Known
from swish.features.leaks import check
from swish.features.player_profile import ROOKIE_AGE, SlotCurve, age_in, drafted_at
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
# On the Lakers: one with seasons behind him, the fourth pick of the last draft, an undrafted rookie
# of 24, and one who isn't on file. On the Nuggets: the sixteenth pick, whose birth date isn't.
VETERAN, HIGH_PICK, UNDRAFTED, NOT_ON_FILE, NO_BIRTHDAY = 11, 12, 13, 14, 21
TEAM_OF = {VETERAN: LAKERS, HIGH_PICK: LAKERS, UNDRAFTED: LAKERS, NOT_ON_FILE: LAKERS, NO_BIRTHDAY: NUGGETS}
# The league does half of each count a minute in every season planted.
LEAGUE_RATE = 0.5
# What the planted rookies did, as a multiple of the league: 0.8 for a first pick of 21, 0.1 less for
# each doubling of the pick, 0.5 less for the undrafted, and 0.05 more for each year of age.
LEVEL, PER_DOUBLING, UNDRAFTED_LESS, PER_YEAR = 0.8, -0.1, -0.5, 0.05
FILLER = 300


def season_of(paths: Paths, player_id: int, season: int, minutes: float, count: float, age: float) -> None:
    """One season's totals, with the same number of each count."""
    add_player_season(
        paths, player_id, season, minutes, age=age,
        points=count, rebounds=count, assists=count, threes=count, steals=count, blocks=count,
        turnovers=count,
    )  # fmt: skip


def rookie(
    paths: Paths, player_id: int, season: int, pick: int | None, age: float, minutes: float, multiple: float
) -> float:
    """A rookie season on file that was ``multiple`` of the league's rate. Returns his counts."""
    add_player(paths, player_id, pick=pick, draft_year=season)
    count = multiple * LEAGUE_RATE * minutes
    season_of(paths, player_id, season, minutes, count, age)
    return count


def filler(paths: Paths, season: int, rookies: list[tuple[float, float]]) -> None:
    """The rest of the league in one season: 3,000 minutes with the counts that bring the league's
    rate to ``LEAGUE_RATE``, given the minutes and counts of its rookies."""
    minutes = 3000 + sum(one for one, _ in rookies)
    season_of(paths, FILLER, season, 3000, LEAGUE_RATE * minutes - sum(count for _, count in rookies), 30)


@pytest.fixture
def paths(home: Path) -> Paths:
    """Tonight's game and rosters, and three seasons of totals. 2022-23 has no rookie the table can
    tell. 2023-24 has two and 2024-25 four, each exactly on the planted curve."""
    paths = database(home)
    with batch(paths):
        add_game(paths, GAME, GAME_DAY, LAKERS, NUGGETS, status="scheduled")
        for player, team in TEAM_OF.items():
            add_roster_spell(paths, player, team, eastern(date(2025, 10, 1), 12))
        add_player(paths, VETERAN, pick=1, born=date(1995, 6, 1), draft_year=2015)
        add_player(paths, HIGH_PICK, pick=4, born=date(2004, 6, 1), draft_year=2025)
        add_player(paths, UNDRAFTED, born=date(2001, 6, 1))
        add_player(paths, NO_BIRTHDAY, pick=16, draft_year=2025)
        add_player(paths, FILLER, pick=30, born=date(1994, 6, 1), draft_year=2014)
        # The veteran's seasons are at the league's rate, so they move nothing. His first on file is the
        # table's first, which can't be told from a rookie's, so it isn't counted as one.
        season_of(paths, VETERAN, 2022, 2000, 1000, 27)
        filler(paths, 2022, [])
        filler(
            paths,
            2023,
            [
                (1000, rookie(paths, 305, 2023, 2, 23, 1000, 0.8)),
                (800, rookie(paths, 306, 2023, None, 24, 800, 0.45)),
            ],
        )
        filler(
            paths,
            2024,
            [
                (1000, rookie(paths, 301, 2024, 1, 21, 1000, 0.8)),
                (1000, rookie(paths, 302, 2024, 4, 21, 1000, 0.6)),
                (500, rookie(paths, 303, 2024, 16, 19, 500, 0.3)),
                (400, rookie(paths, 304, 2024, None, 21, 400, 0.3)),
            ],
        )
    return paths


def build(paths: Paths, **numbers: float | None) -> Context:
    """Tonight's context, with every game of a season counting alike in the box rates, and the
    draft slot the only prior of step 1.5b in use, whatever the registry has settled on."""
    changed = {"half_life_games": None, SLOT_PRIOR: 1, SIZE_PRIOR: 0, AGE_PRIOR: 0, ROLE_PRIOR: 0} | numbers
    with visit(paths) as db:
        return build_context(db, paths, read_registry(settings(C12=changed)), GAME, AFTERNOON, cached=False)


def slot(context: Context, name: str, player_id: int) -> float | None:
    return context.number("P5", name, team_id=TEAM_OF[player_id], player_id=player_id)


def multiples(context: Context, player_id: int) -> list[float | None]:
    return [slot(context, times_league_of(stat), player_id) for stat in STATS]


def seasons_known(paths: Paths, cutoff: datetime) -> list[int]:
    with visit(paths) as db, Known(db, cutoff) as known:
        return [
            season for (season,) in known.rows("SELECT DISTINCT season FROM known_player_seasons ORDER BY 1")
        ]


# The curve.


def test_a_curve_gives_the_level_a_step_for_each_doubling_of_the_pick_and_a_step_for_each_year() -> None:
    curve = SlotCurve(level=0.8, per_doubling=-0.1, undrafted=-0.5, per_year=0.05, seasons=6)
    assert curve.at(1, ROOKIE_AGE) == pytest.approx(0.8)
    assert curve.at(8, ROOKIE_AGE) == pytest.approx(0.5)
    assert curve.at(8, ROOKIE_AGE + 2) == pytest.approx(0.6)
    # The undrafted have a level of their own, and a player with no birth date is taken for 21.
    assert curve.at(None, ROOKIE_AGE - 1) == pytest.approx(0.25)
    assert curve.at(4, None) == pytest.approx(0.6)
    # No one does less than nothing.
    assert SlotCurve(level=0.2, per_doubling=-0.1, undrafted=-0.5, per_year=0.0, seasons=6).at(None, 21) == 0


def test_a_pick_below_the_first_counts_as_none() -> None:
    assert (drafted_at(1), drafted_at(60), drafted_at(0), drafted_at(None)) == (1, 60, None, None)


def test_an_age_is_in_whole_years_on_the_first_of_february_of_the_seasons_second_year() -> None:
    assert age_in(date(2004, 2, 1), 2025) == 22
    assert age_in(date(2004, 2, 2), 2025) == 21
    assert age_in(date(2004, 12, 31), 2025) == 21
    assert age_in(None, 2025) is None


# What the feature gives.


def test_a_rookie_is_given_what_rookies_at_his_pick_and_age_did_as_a_multiple_of_the_league(
    paths: Paths,
) -> None:
    context = build(paths)
    # The fourth pick, 21 this season: two doublings below the level.
    assert multiples(context, HIGH_PICK) == [pytest.approx(LEVEL + 2 * PER_DOUBLING)] * len(STATS)
    # Undrafted and 24: the undrafted's level and three years of age.
    assert multiples(context, UNDRAFTED) == [pytest.approx(LEVEL + UNDRAFTED_LESS + 3 * PER_YEAR)] * len(
        STATS
    )
    # The sixteenth pick with no birth date is taken for 21.
    assert multiples(context, NO_BIRTHDAY) == [pytest.approx(LEVEL + 4 * PER_DOUBLING)] * len(STATS)
    # The sample is the six rookie seasons the curves were fitted on.
    given = [value for value in context.of("P5") if value.name == times_league_of("points")]
    assert {value.sample for value in given} == {6.0}


def test_every_player_on_file_has_his_pick_and_whether_he_was_undrafted(paths: Paths) -> None:
    context = build(paths)
    assert (slot(context, "overall_pick", VETERAN), slot(context, "undrafted", VETERAN)) == (1, 0)
    assert (slot(context, "overall_pick", HIGH_PICK), slot(context, "undrafted", HIGH_PICK)) == (4, 0)
    assert (slot(context, "overall_pick", UNDRAFTED), slot(context, "undrafted", UNDRAFTED)) == (None, 1)
    # A player with a season behind him has no multiple: his own seasons say more.
    assert multiples(context, VETERAN) == [None] * len(STATS)
    # One who isn't on file has nothing at all.
    assert not [value for value in context.of("P5") if value.player_id == NOT_ON_FILE]
    assert {value.player_id for value in context.of("P5")} == {VETERAN, HIGH_PICK, UNDRAFTED, NO_BIRTHDAY}


def test_a_rookie_season_counts_by_its_minutes(home: Path) -> None:
    paths = database(home)
    add_game(paths, GAME, GAME_DAY, LAKERS, NUGGETS, status="scheduled")
    add_roster_spell(paths, HIGH_PICK, LAKERS, eastern(date(2025, 10, 1), 12))
    add_player(paths, HIGH_PICK, pick=1, born=date(2004, 6, 1), draft_year=2025)
    add_player(paths, FILLER, pick=30, draft_year=2014)
    # Two first picks of 21: one at 0.6 of the league over 300 minutes, one at 1.2 over 100.
    filler(
        paths,
        2024,
        [(300, rookie(paths, 301, 2024, 1, 21, 300, 0.6)), (100, rookie(paths, 302, 2024, 1, 21, 100, 1.2))],
    )
    assert multiples(build(paths), HIGH_PICK) == [pytest.approx(0.75)] * len(STATS)


def test_with_no_rookie_season_on_file_a_rookie_has_only_his_pick(home: Path) -> None:
    paths = database(home)
    add_game(paths, GAME, GAME_DAY, LAKERS, NUGGETS, status="scheduled")
    add_roster_spell(paths, HIGH_PICK, LAKERS, eastern(date(2025, 10, 1), 12))
    add_player(paths, HIGH_PICK, pick=4, born=date(2004, 6, 1), draft_year=2025)
    context = build(paths)
    assert slot(context, "overall_pick", HIGH_PICK) == 4
    assert multiples(context, HIGH_PICK) == [None] * len(STATS)


# Only seasons that were over.


def test_a_seasons_totals_are_known_once_the_season_is_over(paths: Paths) -> None:
    # 2024-25 is over on 1 July 2025, and its results are known the day after.
    assert seasons_known(paths, eastern(date(2025, 7, 1), 17)) == [2022, 2023]
    assert seasons_known(paths, eastern(date(2025, 7, 2), 17)) == [2022, 2023, 2024]
    # Nor while one of its regular season games is still to be played, as in the summer of 2020.
    add_game(paths, "0022401230", date(2025, 8, 10), LAKERS, NUGGETS, season=2024, status="scheduled")
    assert seasons_known(paths, eastern(date(2025, 8, 10), 17)) == [2022, 2023]
    assert seasons_known(paths, eastern(date(2025, 8, 11), 17)) == [2022, 2023, 2024]


def test_the_season_being_played_is_neither_fitted_on_nor_makes_a_rookie_a_veteran(paths: Paths) -> None:
    before = build(paths)
    # Long after, the database has this season's totals: the rookie's own, and a first pick far off
    # the curve.
    season_of(paths, HIGH_PICK, 2025, 1500, 900, 21)
    rookie(paths, 307, 2025, 1, 21, 2000, 3.0)
    after = build(paths)
    assert multiples(after, HIGH_PICK) == multiples(before, HIGH_PICK)
    assert after.of("P5") == before.of("P5")
    # A year on they are known: he has a season behind him, and so no multiple.
    add_game(paths, "0022600615", date(2027, 1, 20), LAKERS, NUGGETS, season=2026, status="scheduled")
    with visit(paths) as db:
        later = build_context(
            db,
            paths,
            read_registry(repo_registry()),
            "0022600615",
            eastern(date(2027, 1, 20), 17),
            cached=False,
        )
    assert later.number("P5", times_league_of("points"), team_id=LAKERS, player_id=HIGH_PICK) is None
    assert later.number("P5", "overall_pick", team_id=LAKERS, player_id=HIGH_PICK) == 4


def test_a_weeks_fits_are_the_same_whichever_day_of_it_asks_first(paths: Paths) -> None:
    # The week of Monday 30 June 2025. The totals of 2024-25 are known from 6:00 AM on 2 July, so
    # Wednesday's reader sees a season that Monday's didn't. P5, P2 and P1 each keep their fit for
    # the week, and it has to be the same fit whichever day works it out.
    monday, wednesday, next_monday = date(2025, 6, 30), date(2025, 7, 2), date(2025, 7, 7)
    games = {day: f"00225000{day.day:02d}" for day in (monday, wednesday, next_monday)}
    for day, game_id in games.items():
        add_game(paths, game_id, day, LAKERS, NUGGETS, status="scheduled")
    add_player(paths, 15, pick=4, born=date(2004, 6, 1), draft_year=2025, height=78, weight=210)
    add_roster_spell(paths, 15, LAKERS, eastern(date(2025, 6, 1), 12))
    assert seasons_known(paths, eastern(monday, 17)) == [2022, 2023]
    assert seasons_known(paths, eastern(wednesday, 17)) == [2022, 2023, 2024]
    registry = read_registry(repo_registry())

    def fitted(days: tuple[date, ...], kept: dict[Hashable, Any] | None) -> list[tuple[Value, ...]]:
        """The three features of each day's game, built in this order through one place for fits."""
        found = []
        with visit(paths) as db:
            for day in days:
                context = build_context(
                    db, paths, registry, games[day], eastern(day, 17), cached=False, fits=kept
                )
                found.append(tuple(value for name in ("P1", "P2", "P5") for value in context.of(name)))
        return found

    [alone_monday], [alone_wednesday] = fitted((monday,), None), fitted((wednesday,), None)
    assert fitted((monday, wednesday), {}) == [alone_monday, alone_wednesday]
    assert fitted((wednesday, monday), {}) == [alone_wednesday, alone_monday]
    # Neither day's fit has the season that ended in the week. The next Monday's has it: the
    # rookie's multiple is fitted on the four rookies of 2024-25 too.
    seasons = {
        day: next(value.sample for value in values if value.name == times_league_of("points"))
        for day, [values] in ((day, fitted((day,), None)) for day in games)
    }
    assert seasons == {monday: 2.0, wednesday: 2.0, next_monday: 6.0}


def test_the_draft_slot_reads_nothing_from_after_the_cutoff(paths: Paths) -> None:
    season_of(paths, HIGH_PICK, 2025, 1500, 900, 21)
    found = check(paths, read_registry(repo_registry()), AFTERNOON)
    assert found.leaks == () and found.forgot("ref.player_seasons") > 0


# The prior of a rookie's rates.


def league_plays(paths: Paths) -> None:
    """A game of each of the last two seasons in which the veteran scores a point a minute, so the
    league's rate is 1 point a minute."""
    with batch(paths):
        add_game(paths, "0022400900", date(2025, 3, 5), LAKERS, NUGGETS, season=2024)
        add_game(paths, "0022500540", date(2026, 1, 8), LAKERS, NUGGETS)
        for game_id in ("0022400900", "0022500540"):
            add_box_line(paths, game_id, VETERAN, LAKERS, 30, points=30, rebounds=30)


def rate(context: Context, player_id: int, stat: str = "points") -> float | None:
    return context.number("C12", rate_of(stat), team_id=TEAM_OF[player_id], player_id=player_id)


def test_a_rookie_with_no_game_is_projected_at_the_leagues_rate_times_his_slots_multiple(
    paths: Paths,
) -> None:
    league_plays(paths)
    context = build(paths)
    assert rate(context, HIGH_PICK) == pytest.approx(0.6)
    assert rate(context, UNDRAFTED) == pytest.approx(0.45)
    assert rate(context, HIGH_PICK, "rebounds") == pytest.approx(0.6)
    # One who isn't on file is pulled toward the league's rate, as before.
    assert rate(context, NOT_ON_FILE) == pytest.approx(1.0)
    # And so is every rookie where the registry has the slot prior switched off.
    off = build(paths, **{SLOT_PRIOR: 0})
    assert rate(off, HIGH_PICK) == pytest.approx(1.0) and rate(off, UNDRAFTED) == pytest.approx(1.0)
    # The draft slot's own values are the same either way.
    assert off.of("P5") == context.of("P5")


def test_a_rookies_own_minutes_pull_him_from_his_slots_rate_by_the_statistics_k(paths: Paths) -> None:
    league_plays(paths)
    # He plays 30 minutes of the game this season and scores 30.
    add_box_line(paths, "0022500540", HIGH_PICK, LAKERS, 30, points=30)
    # The league's rate is still 1: 90 points in 90 minutes.
    context = build(paths, **{k_of("points"): 90.0})
    assert rate(context, HIGH_PICK) == pytest.approx((30 + 90 * 0.6) / (30 + 90))
    off = build(paths, **{k_of("points"): 90.0, SLOT_PRIOR: 0})
    assert rate(off, HIGH_PICK) == pytest.approx(1.0)


def test_a_player_with_a_game_of_last_season_is_pulled_toward_that_and_the_leagues_rate(paths: Paths) -> None:
    league_plays(paths)
    # The undrafted player has no season's totals on file, so the draft slot gives him a multiple,
    # but he played a game of last season, which says more.
    add_box_line(paths, "0022400900", UNDRAFTED, LAKERS, 30, points=15)
    context = build(paths, prior_k=30.0)
    assert slot(context, times_league_of("points"), UNDRAFTED) == pytest.approx(0.45)
    # The league did 45 points in 60 minutes last season and 30 in 30 this, 75 in 90.
    league = 75 / 90
    assert rate(context, UNDRAFTED) == pytest.approx((15 + 30 * league) / (30 + 30))
