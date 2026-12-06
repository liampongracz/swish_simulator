"""Minutes: recent minutes (B1) and starter (B2), counted from box scores planted by hand."""

from datetime import date, datetime
from pathlib import Path

import pytest

from swish.common import Paths
from swish.db import visit
from swish.features import Context, build_context, read_registry
from swish.features.leaks import check
from swish.features.minutes import high_end
from tests.features.helpers import (
    CELTICS,
    KNICKS,
    LAKERS,
    NUGGETS,
    add_game,
    add_player_game,
    add_roster_spell,
    database,
    eastern,
    repo_registry,
)
from tests.features.test_team_strength import settings

LEBRON, AUSTIN, RUI = 11, 12, 13
NIKOLA, JAMAL = 21, 22
ROSTER = {LAKERS: (LEBRON, AUSTIN, RUI), NUGGETS: (NIKOLA, JAMAL)}

# Tuesday 20 January 2026: the Lakers at Denver. The Monday the roles' minutes are as of is the 19th.
GAME, GAME_DAY = "0022500615", date(2026, 1, 20)
AFTERNOON = eastern(GAME_DAY, 17)
# Three games the Lakers played before it, on the 8th, the 10th and the 12th.
EARLIER = {"0022500540": 8, "0022500550": 10, "0022500560": 12}


@pytest.fixture
def paths(home: Path) -> Paths:
    paths = database(home)
    add_game(paths, GAME, GAME_DAY, LAKERS, NUGGETS, status="scheduled")
    for team, players in ROSTER.items():
        for player in players:
            add_roster_spell(paths, player, team, eastern(date(2025, 10, 1), 12))
    return paths


def build(paths: Paths, cutoff: datetime = AFTERNOON, **recent: float | None) -> Context:
    """Tonight's context, with B1's numbers changed. A half-life of one game makes each game count
    half as much as the one after it, and hardly any k leaves the mean as it is."""
    numbers: dict[str, float | None] = {"half_life_games": 1, "k": 1e-9, "offseason_games": 2.0}
    registry = settings(B1=numbers | recent)
    with visit(paths) as db:
        return build_context(db, paths, read_registry(registry), GAME, cutoff, cached=False)


def of(context: Context, name: str, player_id: int = LEBRON, feature: str = "B1") -> float | None:
    team_id = LAKERS if player_id < 20 else NUGGETS
    return context.number(feature, name, team_id=team_id, player_id=player_id)


def lebron_played(paths: Paths, *minutes: int | None) -> None:
    """The Lakers' earlier games, with the minutes LeBron played in each, oldest first. None is a
    game he dressed for and sat out by the coach's decision."""
    for (game_id, day), played in zip(EARLIER.items(), minutes, strict=False):
        add_game(paths, game_id, date(2026, 1, day), LAKERS, CELTICS)
        if played is None:
            add_player_game(
                paths, game_id, LEBRON, LAKERS, status="dnp_coach", reason="DNP - Coach's Decision"
            )
        else:
            add_player_game(paths, game_id, LEBRON, LAKERS, seconds=played * 60)


# B1: recent minutes.


def test_recent_minutes_are_the_mean_of_the_games_he_entered_with_the_newest_counting_most(
    paths: Paths,
) -> None:
    lebron_played(paths, 20, 30, 40)
    context = build(paths)
    # Weights of a quarter, a half and one: (5 + 15 + 40) / 1.75.
    assert of(context, "minutes") == pytest.approx(60 / 1.75, abs=1e-6)
    [value] = [one for one in context.of("B1") if one.name == "minutes" and one.player_id == LEBRON]
    # The three weigh as much as 1.75 squared over the sum of their squares would, counted evenly.
    assert value.sample == pytest.approx(1.75**2 / (0.0625 + 0.25 + 1), abs=1e-6)
    # With no half-life every game counts alike.
    assert of(build(paths, half_life_games=None), "minutes") == 30.0


def test_recent_minutes_are_pulled_toward_his_plain_mean_this_season_by_k_games(paths: Paths) -> None:
    lebron_played(paths, 20, 30, 40)
    # His plain mean is 30, and counts as two more games: (60 + 2 x 30) / (1.75 + 2).
    assert of(build(paths, k=2.0), "minutes") == 32.0


def test_a_game_he_sat_out_is_no_part_of_his_minutes_and_lowers_the_share_he_entered(paths: Paths) -> None:
    lebron_played(paths, 20, 30, None)
    context = build(paths)
    # Weights of a half and one over the two he entered: (10 + 30) / 1.5.
    assert of(context, "minutes") == pytest.approx(40 / 1.5, abs=1e-6)
    # He was available for three and entered the first two: (0.25 + 0.5) / 1.75.
    assert of(context, "entered_share") == pytest.approx(0.75 / 1.75, abs=1e-6)
    # A game he was inactive for is one he wasn't available for, and changes neither.
    add_game(paths, "0022500570", date(2026, 1, 14), LAKERS, CELTICS)
    add_player_game(paths, "0022500570", LEBRON, LAKERS, status="inactive")
    again = build(paths)
    assert of(again, "minutes") == of(context, "minutes")
    assert of(again, "entered_share") == of(context, "entered_share")


def test_last_seasons_games_count_with_the_offseason_between_as_extra_games(paths: Paths) -> None:
    for game_id, day, minutes in (("0022400900", 28, 24), ("0022400910", 30, 36)):
        add_game(paths, game_id, date(2025, 3, day), LAKERS, CELTICS, season=2024)
        add_player_game(paths, game_id, LEBRON, LAKERS, seconds=minutes * 60)
    # With an offseason of 2 games, last season's games are 2 and 3 games old: weights of a quarter
    # and an eighth. (0.125 x 24 + 0.25 x 36) / 0.375.
    assert of(build(paths), "minutes") == 32.0
    # Until he has entered a game this season, the prior is last season's plain mean, 30.
    assert of(build(paths, k=2.0), "minutes") == pytest.approx((12 + 60) / 2.375, abs=1e-6)
    # A game this season, of 40 minutes, ages them by one more: (40 + 4.5 + 1.5) / 1.1875. From then
    # the prior is this season's mean.
    lebron_played(paths, 40)
    assert of(build(paths), "minutes") == pytest.approx(46 / 1.1875, abs=1e-6)
    assert of(build(paths, k=2.0), "minutes") == pytest.approx((46 + 80) / 3.1875, abs=1e-6)
    # A preseason game is none of his games.
    add_game(paths, "0012500010", date(2025, 10, 10), LAKERS, CELTICS, season_type="preseason")
    add_player_game(paths, "0012500010", LEBRON, LAKERS, seconds=600)
    assert of(build(paths), "minutes") == pytest.approx(46 / 1.1875, abs=1e-6)


def test_the_spread_and_the_high_end_are_of_the_games_he_entered(paths: Paths) -> None:
    lebron_played(paths, 20, 30, 40)
    evenly = build(paths, half_life_games=None)
    assert of(evenly, "spread") == 10.0
    assert of(evenly, "high_minutes") == 40.0
    assert high_end([float(minutes) for minutes in range(1, 11)]) == 9.0
    assert high_end([7.0]) == 7.0 and high_end([]) is None


def test_a_player_with_no_game_has_every_value_and_each_is_missing(paths: Paths) -> None:
    lebron_played(paths, 20)
    context = build(paths)
    names = ("minutes", "spread", "high_minutes", "entered_share")
    assert [of(context, name, AUSTIN) for name in names] == [None] * 4
    assert {value.name for value in context.of("B1") if value.player_id == AUSTIN} == set(names)
    # One game gives a mean and no spread.
    assert [of(context, name) for name in names] == [20.0, None, 20.0, 1.0]


def test_a_game_counts_from_the_morning_after_it(paths: Paths) -> None:
    lebron_played(paths, 20, 30)
    add_game(paths, "0022500600", date(2026, 1, 19), LAKERS, CELTICS)
    add_player_game(paths, "0022500600", LEBRON, LAKERS, seconds=2400)
    assert of(build(paths, eastern(GAME_DAY, 5)), "high_minutes") == 30.0
    assert of(build(paths, eastern(GAME_DAY, 6)), "high_minutes") == 40.0


# B2: starter.


def test_a_player_started_last_if_he_started_the_last_game_he_entered(paths: Paths) -> None:
    add_game(paths, "0022500540", date(2026, 1, 8), LAKERS, CELTICS)
    add_player_game(paths, "0022500540", LEBRON, LAKERS)
    add_player_game(paths, "0022500540", AUSTIN, LAKERS, starter=False)
    add_game(paths, "0022500550", date(2026, 1, 10), LAKERS, CELTICS)
    add_player_game(paths, "0022500550", LEBRON, LAKERS, status="inactive")
    add_player_game(paths, "0022500550", AUSTIN, LAKERS)
    context = build(paths)
    # LeBron started the last game he entered, two games ago. Austin came off the bench and then started.
    assert [of(context, "started_last", player, "B2") for player in (LEBRON, AUSTIN, RUI)] == [1.0, 1.0, None]
    add_game(paths, "0022500560", date(2026, 1, 12), LAKERS, CELTICS)
    add_player_game(paths, "0022500560", AUSTIN, LAKERS, starter=False)
    assert of(build(paths), "started_last", AUSTIN, "B2") == 0.0


def test_a_roles_high_end_is_the_leagues_as_of_the_latest_monday(paths: Paths) -> None:
    # Six starters' games and three reserves' before Monday the 19th, here and elsewhere in the league.
    for game_id, day, lebron, nikola, austin in (
        ("0022500540", 8, 20, 36, 10),
        ("0022500550", 10, 30, 36, 12),
        ("0022500560", 12, 40, 36, 14),
    ):
        add_game(paths, game_id, date(2026, 1, day), LAKERS, NUGGETS)
        add_player_game(paths, game_id, LEBRON, LAKERS, seconds=lebron * 60)
        add_player_game(paths, game_id, NIKOLA, NUGGETS, seconds=nikola * 60)
        add_player_game(paths, game_id, AUSTIN, LAKERS, seconds=austin * 60, starter=False)
    add_game(paths, "0022500565", date(2026, 1, 13), KNICKS, CELTICS)
    add_player_game(paths, "0022500565", 31, KNICKS, seconds=39 * 60)
    context = build(paths)
    # Nine in ten of the starters' seven games were at or below 40 minutes, and of the reserves' three, 14.
    [starters] = [value for value in context.of("B2") if value.name == "starter_high_minutes"]
    [reserves] = [value for value in context.of("B2") if value.name == "reserve_high_minutes"]
    assert (starters.number, starters.sample) == (40.0, 7)
    assert (reserves.number, reserves.sample) == (14.0, 3)
    # A game of Monday itself waits for the next Monday.
    add_game(paths, "0022500600", date(2026, 1, 19), KNICKS, CELTICS)
    add_player_game(paths, "0022500600", 31, KNICKS, seconds=47 * 60)
    assert build(paths).number("B2", "starter_high_minutes") == 40.0
    # With no game before the Monday, a role has no high end.
    assert build(paths, eastern(date(2026, 1, 6), 17)).number("B2", "starter_high_minutes") is None


def test_minutes_read_nothing_from_after_the_cutoff(paths: Paths) -> None:
    lebron_played(paths, 20, 30, 40)
    # Tonight's game is played, and one after it.
    add_player_game(paths, GAME, LEBRON, LAKERS, seconds=2880)
    add_game(paths, "0022500630", date(2026, 1, 22), LAKERS, CELTICS)
    add_player_game(paths, "0022500630", LEBRON, LAKERS, seconds=60, starter=False)
    found = check(paths, read_registry(repo_registry()), AFTERNOON)
    assert found.leaks == () and found.rows_forgotten > 0
