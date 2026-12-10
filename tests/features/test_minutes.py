"""Minutes: recent minutes (B1), starter (B2), full-strength minutes (B3), minutes when a teammate
sits (B4) and the positional minutes pool (B5), counted from box scores planted by hand."""

import math
from datetime import date, datetime
from pathlib import Path

import pytest

from swish.common import Paths
from swish.db import visit
from swish.features import Context, build_context, read_registry
from swish.features.leaks import check
from swish.features.minutes import (
    MISS_PERCENTS,
    NEW_PLAYER,
    Standing,
    deep_group,
    enters_at,
    enters_more,
    entry_band,
    entry_of,
    high_end,
    in_order,
    miss_at,
    miss_band,
    miss_names,
    more_of,
    quantile,
    standing,
    starter_of,
    starts_without,
    teammate_of,
    without,
)
from swish.features.player_profile import NO_POSITION, POSITIONS, Position, overlap
from tests.features.helpers import (
    CELTICS,
    KNICKS,
    LAKERS,
    NUGGETS,
    add_game,
    add_override,
    add_player_game,
    add_roster_spell,
    database,
    eastern,
    finish_game,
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


# B3 and B4 with every game counting alike, hardly any pull, and a prior that hands nothing out.
EVENLY: dict[str, float | None] = {"half_life_games": None, "k": 1e-9, "offseason_games": 2.0}
NO_PRIOR = EVENLY | {"prior_share": 0.0}


def build(
    paths: Paths,
    cutoff: datetime = AFTERNOON,
    *,
    full: dict[str, float | None] | None = None,
    shifts: dict[str, float | None] | None = None,
    pool: dict[str, float | None] | None = None,
    starts: dict[str, float | None] | None = None,
    **recent: float | None,
) -> Context:
    """Tonight's context, with B1's numbers changed, and B3's, B4's and B5's where given. For B1 a
    half-life of one game makes each game count half as much as the one after it, and hardly any k
    leaves the mean as it is. For B5 every game counts alike, and it is built though the registry has
    dropped it."""
    numbers: dict[str, float | None] = {"half_life_games": 1, "k": 1e-9, "offseason_games": 2.0}
    registry = settings(
        B1=numbers | recent,
        B2=starts or {},
        B3=EVENLY | (full or {}),
        B4=NO_PRIOR | (shifts or {}),
        B5={"half_life_games": None, "offseason_games": 2.0, "status": "candidate", **(pool or {})},
    )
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
    names = ("minutes", "spread", "high_minutes", "entered_share", "standing_minutes", "standing_share")
    assert [of(context, name, AUSTIN) for name in names] == [None] * 6
    assert {value.name for value in context.of("B1") if value.player_id == AUSTIN} == set(names)
    # One game gives a mean and no spread.
    assert [of(context, name) for name in names] == [20.0, None, 20.0, 1.0, 20.0, 1.0]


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


def started(paths: Paths, *games: tuple[bool | None, bool | None, bool | None], season: int = 2025) -> None:
    """Lakers games, oldest first, with whether LeBron, Austin and Rui each started. False is a game
    he came off the bench in, and None one he was inactive for."""
    for place, starts in enumerate(games):
        game_id = f"002{season % 100}00{700 + place}"
        day = date(2026, 1, DAYS[place]) if season == 2025 else date(season + 1, 3, 1 + place)
        add_game(paths, game_id, day, LAKERS, CELTICS, season=season)
        for player, start in zip((LEBRON, AUSTIN, RUI), starts, strict=True):
            if start is None:
                add_player_game(paths, game_id, player, LAKERS, status="inactive")
            else:
                add_player_game(paths, game_id, player, LAKERS, starter=start)


def test_the_share_of_games_started_is_of_the_games_he_entered_with_the_newest_counting_most(
    paths: Paths,
) -> None:
    # Austin came off the bench, sat one out, then started twice. Rui started once, three games ago.
    started(paths, (True, False, True), (True, None, None), (True, True, False), (True, True, False))
    context = build(paths, starts={"half_life_games": 1})
    # Each game counts half as much as the one after it: Austin's three count 0.25, 0.5 and 1.
    assert of(context, "started_share", LEBRON, "B2") == 1.0
    assert of(context, "started_share", AUSTIN, "B2") == pytest.approx(1.5 / 1.75)
    assert of(context, "started_share", RUI, "B2") == pytest.approx(0.25 / 1.75)
    [austin] = [v for v in context.of("B2") if v.name == "started_share" and v.player_id == AUSTIN]
    assert austin.sample == pytest.approx(1.75**2 / (1 + 0.25 + 0.0625))
    # With every game counting alike, it is two starts in three.
    evenly = build(paths, starts={"half_life_games": None})
    assert of(evenly, "started_share", AUSTIN, "B2") == pytest.approx(2 / 3)
    # A player with no game has a share, and it is missing.
    assert of(context, "started_share", NIKOLA, "B2") is None


def test_last_seasons_starts_count_with_the_offseason_between_as_extra_games(paths: Paths) -> None:
    started(paths, (True, True, True), season=2024)
    started(paths, (True, False, True))
    # Last season's start is one game and an offseason of two back: it counts an eighth of this one.
    context = build(paths, starts={"half_life_games": 1, "offseason_games": 2})
    assert of(context, "started_share", AUSTIN, "B2") == pytest.approx(0.125 / 1.125)


def stood_in(context: Context, player_id: int) -> dict[int | None, tuple[float | None, float | None]]:
    """How often a player started in each usual starter's absence, and in how many games he entered."""
    return {
        starter_of(value.name): (value.number, value.sample)
        for value in context.of("B2")
        if value.player_id == player_id and starter_of(value.name) is not None
    }


def test_starts_in_a_usual_starters_absence_are_counted_over_the_games_he_missed(paths: Paths) -> None:
    # LeBron missed three games. Rui started two of them and sat one out, and never started otherwise.
    started(
        paths,
        (True, True, False),
        (None, True, True),
        (None, True, None),
        (None, False, True),
        (True, True, False),
        (True, True, False),
    )
    context = build(paths, starts={"half_life_games": None})
    # Two starts in the five games he entered leave Rui short of a usual starter.
    assert of(context, "started_share", RUI, "B2") == pytest.approx(0.4)
    assert stood_in(context, RUI) == {LEBRON: (2.0, 2.0)}
    # Austin, a usual starter himself, started two of the three, and LeBron has none for his own absence.
    assert stood_in(context, AUSTIN) == {LEBRON: (2.0, 3.0)}
    assert stood_in(context, LEBRON) == {}
    assert starts_without(LEBRON) == "starts_without_11" and starter_of("started_share") is None


def test_only_this_seasons_games_for_this_team_count_toward_starts_in_an_absence(paths: Paths) -> None:
    # Last season Rui started when LeBron was out. This season LeBron hasn't missed a game.
    started(paths, (None, True, True), (True, True, False), season=2024)
    started(paths, (True, True, False), (True, True, False), (True, True, None))
    context = build(paths, starts={"half_life_games": None})
    assert stood_in(context, RUI) == {}
    # Rui missed the last game. He isn't a usual starter, and nobody is counted as standing in for him.
    assert all(starter_of(value.name) != RUI for value in context.of("B2"))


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


# B4: minutes when a teammate sits.

# Lakers games before tonight's, by the day of January 2026 each was played on.
DAYS = (6, 8, 10, 12, 14, 16)
SAT = "sat"


def lakers_played(
    paths: Paths, *games: tuple[int | str | None, int | str | None, int | str | None], season: int = 2025
) -> None:
    """Lakers games, oldest first, with the minutes LeBron and Austin played as starters and Rui off
    the bench. None is a game he was inactive for, and ``SAT`` one he dressed for and sat out by the
    coach's decision. Games of 2025-26 are on ``DAYS`` of January, and last season's in March."""
    for place, minutes in enumerate(games):
        game_id = f"002{season % 100}00{700 + place}"
        day = date(2026, 1, DAYS[place]) if season == 2025 else date(season + 1, 3, 1 + place)
        add_game(paths, game_id, day, LAKERS, CELTICS, season=season)
        for player, played in zip((LEBRON, AUSTIN, RUI), minutes, strict=True):
            if played is None:
                add_player_game(paths, game_id, player, LAKERS, status="inactive")
            elif played == SAT:
                add_player_game(
                    paths, game_id, player, LAKERS, status="dnp_coach", reason="DNP - Coach's Decision"
                )
            else:
                assert isinstance(played, int)
                add_player_game(paths, game_id, player, LAKERS, seconds=played * 60, starter=player != RUI)


def shift(context: Context, player_id: int, regular: int) -> float | None:
    return of(context, without(regular), player_id, "B4")


WITH_AND_WITHOUT = ((36, 30, 10), (36, 30, 10), (None, 34, 20), (None, 34, 20))


def test_a_shift_is_what_a_player_gained_in_the_games_a_regular_missed(paths: Paths) -> None:
    lakers_played(paths, *WITH_AND_WITHOUT)
    context = build(paths)
    # With LeBron out, Austin went from 30 minutes to 34 and Rui from 10 to 20.
    assert shift(context, AUSTIN, LEBRON) == pytest.approx(4.0, abs=1e-6)
    assert shift(context, RUI, LEBRON) == pytest.approx(10.0, abs=1e-6)
    # Each entered two games without him.
    samples = {(value.player_id, teammate_of(value.name)): value.sample for value in context.of("B4")}
    assert samples == {(AUSTIN, LEBRON): 2, (RUI, LEBRON): 2, (LEBRON, AUSTIN): 0, (RUI, AUSTIN): 0}
    # Austin is a regular too, and has missed no game: with a prior that hands nothing out, nobody
    # is given anything for his absence. Rui has averaged 15 minutes, and isn't a regular.
    assert shift(context, LEBRON, AUSTIN) == 0.0 and shift(context, RUI, AUSTIN) == 0.0
    assert without(LEBRON) == "without_11" and teammate_of("without_11") == LEBRON
    assert teammate_of("minutes") is None


def test_a_shift_is_pulled_toward_its_prior_by_k_games(paths: Paths) -> None:
    lakers_played(paths, *WITH_AND_WITHOUT)
    # Austin gained 4 in two games without LeBron, set against two with him. A k of 1 counts as one
    # game of each kind against two: 4 / (1 + 1/2 + 1/2).
    assert shift(build(paths, shifts={"k": 1.0}), AUSTIN, LEBRON) == pytest.approx(2.0, abs=1e-6)
    # With a great k the shift is its prior, which here hands nothing out.
    assert shift(build(paths, shifts={"k": 1e9}), AUSTIN, LEBRON) == pytest.approx(0.0, abs=1e-6)


def test_the_prior_hands_a_regulars_minutes_out_by_the_room_below_each_teammates_ceiling(
    paths: Paths,
) -> None:
    lakers_played(paths, (36, 30, 10), (36, 30, 10), (36, 30, 16))
    # Nine in ten of the starters' games were at or below 36 minutes, and of the reserves' 16. LeBron
    # plays 36 and has no room. Austin plays 30 and has 6. Rui plays 12 and has 4.
    context = build(paths, shifts={"k": 1e9, "prior_share": 0.25})
    # A quarter of LeBron's 36 minutes go to Austin and Rui as 6 to 4.
    assert shift(context, AUSTIN, LEBRON) == pytest.approx(5.4, abs=1e-6)
    assert shift(context, RUI, LEBRON) == pytest.approx(3.6, abs=1e-6)
    assert shift(context, LEBRON, AUSTIN) == pytest.approx(0.0, abs=1e-6)
    # The prior can hand out another share of them.
    eighth = build(paths, shifts={"k": 1e9, "prior_share": 0.125})
    assert shift(eighth, AUSTIN, LEBRON) == pytest.approx(2.7, abs=1e-6)


def test_the_prior_hands_no_player_more_than_his_room(paths: Paths) -> None:
    lakers_played(paths, (36, 30, 10), (36, 30, 10), (36, 30, 16))
    # All of LeBron's 36 minutes would be 21.6 for Austin and 14.4 for Rui. Austin has room for 6
    # and Rui for 4, and each is handed that.
    context = build(paths, shifts={"k": 1e9, "prior_share": 1.0})
    assert shift(context, AUSTIN, LEBRON) == pytest.approx(6.0, abs=1e-6)
    assert shift(context, RUI, LEBRON) == pytest.approx(4.0, abs=1e-6)
    # Rui is the one teammate with room for Austin's 30, and is handed his 4.
    assert shift(context, RUI, AUSTIN) == pytest.approx(4.0, abs=1e-6)


def test_the_prior_counts_a_teammates_room_by_how_often_he_enters(paths: Paths) -> None:
    lakers_played(paths, (36, 30, 10), (36, 30, 10), (36, 30, 16), (36, 30, SAT))
    context = build(paths, shifts={"k": 1e9, "prior_share": 0.125})
    # Rui enters three games in four, so his room of 4 counts as 3 of the 9 there are to fill. In a
    # game he enters, he takes his whole share of the 4.5 minutes handed out: 4.5 x 4 / 9.
    assert shift(context, AUSTIN, LEBRON) == pytest.approx(3.0, abs=1e-6)
    assert shift(context, RUI, LEBRON) == pytest.approx(2.0, abs=1e-6)


def test_a_player_who_seldom_enters_is_handed_no_more_than_his_room_or_the_regulars_minutes(
    paths: Paths,
) -> None:
    # LeBron and Rui play 32 minutes a game, which is the starters' high end, so neither has room.
    # Austin sits nine games out and enters the tenth, which LeBron misses, for 12 minutes.
    add_game(paths, "0022400900", date(2025, 3, 1), LAKERS, CELTICS, season=2024)
    add_player_game(paths, "0022400900", NIKOLA, NUGGETS, seconds=30 * 60, starter=False)
    for place in range(10):
        game_id = f"00225007{place:02d}"
        add_game(paths, game_id, date(2026, 1, 1 + place), LAKERS, CELTICS)
        last = place == 9
        if last:
            add_player_game(paths, game_id, LEBRON, LAKERS, status="inactive")
            add_player_game(paths, game_id, AUSTIN, LAKERS, seconds=12 * 60, starter=False)
        else:
            add_player_game(paths, game_id, LEBRON, LAKERS, seconds=32 * 60)
            add_player_game(
                paths, game_id, AUSTIN, LAKERS, status="dnp_coach", reason="DNP - Coach's Decision"
            )
        add_player_game(paths, game_id, RUI, LAKERS, seconds=32 * 60)
    context = build(paths, shifts={"k": 10.0, "prior_share": 1.0}, full={"half_life_games": None})
    # A reserve's high end is 30 minutes, so Austin has room for 18. He holds all the room there is
    # and enters one game in ten, so uncapped the prior would hand him ten times LeBron's 32 minutes.
    assert context.number("B2", "reserve_high_minutes") == 30.0
    assert shift(context, AUSTIN, LEBRON) == pytest.approx(18.0, abs=1e-6)
    assert shift(context, AUSTIN, RUI) == pytest.approx(18.0, abs=1e-6)
    # His full-strength minutes are his one game less the shift for LeBron, who missed it: below
    # zero, as they are for a player who plays only when a regular is out, and by no more than that.
    assert of(context, "minutes", AUSTIN, "B3") == pytest.approx(-6.0, abs=1e-5)


def test_each_season_has_its_own_level_so_a_change_of_role_isnt_taken_for_a_shift(paths: Paths) -> None:
    # Last season LeBron missed every game and Austin played 20 minutes.
    lakers_played(paths, (None, 20, 10), (None, 20, 10), season=2024)
    lakers_played(paths, *WITH_AND_WITHOUT)
    # This season's games alone say what Austin gains without him.
    assert shift(build(paths), AUSTIN, LEBRON) == pytest.approx(4.0, abs=1e-4)


def test_a_shift_is_as_of_the_latest_monday(paths: Paths) -> None:
    lakers_played(paths, *WITH_AND_WITHOUT)
    before = shift(build(paths), AUSTIN, LEBRON)
    # Monday the 19th: LeBron sits again, and Austin plays 44.
    add_game(paths, "0022500600", date(2026, 1, 19), LAKERS, CELTICS)
    add_player_game(paths, "0022500600", LEBRON, LAKERS, status="inactive")
    add_player_game(paths, "0022500600", AUSTIN, LAKERS, seconds=44 * 60)
    context = build(paths)
    assert shift(context, AUSTIN, LEBRON) == before
    # His full-strength minutes are as of the cutoff, and take the shift out of Monday's game too:
    # four games of 30 and one of 44 less 4.
    assert of(context, "minutes", AUSTIN, "B3") == pytest.approx(32.0, abs=1e-5)


def test_a_player_who_wasnt_on_the_teams_list_in_its_last_game_has_no_shift_yet(paths: Paths) -> None:
    lakers_played(paths, *WITH_AND_WITHOUT)
    add_roster_spell(paths, 14, LAKERS, eastern(date(2026, 1, 18), 12))
    context = build(paths)
    assert {value.player_id for value in context.of("B4")} == {LEBRON, AUSTIN, RUI}
    # He has full-strength minutes like anyone, and they are missing until he has entered a game.
    [value] = [one for one in context.of("B3") if one.player_id == 14]
    assert (value.name, value.number) == ("minutes", None)
    # A team with no game before the Monday has no shifts at all.
    assert build(paths, eastern(date(2026, 1, 5), 17)).of("B4") == ()


def give_counts(
    paths: Paths, player_id: int, *, assists: int, threes: int, rebounds: int, blocks: int
) -> None:
    """The counts a player's position is read from, in every game he has played: of 10 shots."""
    with visit(paths) as db:
        db.execute(
            "UPDATE core.player_games SET fga = 10, fg3a = ?, ast = ?, oreb = 0, dreb = ?, blk = ? "
            "WHERE player_id = ? AND seconds > 0",
            [threes, assists, rebounds, blocks, player_id],
        )


def position_of(context: Context, player_id: int) -> Position:
    guard, wing, big = (of(context, name, player_id, "P3") or 0.0 for name in POSITIONS)
    return Position(guard, wing, big, 0.0)


def two_guards_and_a_big(paths: Paths) -> None:
    """LeBron and Austin play like guards and Rui like a big. Two Nuggets, a big and a guard who
    each played 36 minutes of one game, give the league enough players to tell them apart."""
    add_game(paths, "0022500590", date(2026, 1, 9), NUGGETS, KNICKS)
    add_player_game(paths, "0022500590", NIKOLA, NUGGETS, seconds=36 * 60)
    add_player_game(paths, "0022500590", JAMAL, NUGGETS, seconds=36 * 60)
    give_counts(paths, LEBRON, assists=9, threes=5, rebounds=4, blocks=0)
    give_counts(paths, AUSTIN, assists=8, threes=6, rebounds=3, blocks=0)
    give_counts(paths, JAMAL, assists=7, threes=6, rebounds=3, blocks=0)
    give_counts(paths, RUI, assists=1, threes=0, rebounds=9, blocks=1)
    give_counts(paths, NIKOLA, assists=3, threes=1, rebounds=14, blocks=3)


def test_the_prior_counts_a_teammates_room_by_how_far_he_plays_the_regulars_positions(
    paths: Paths,
) -> None:
    lakers_played(paths, (36, 30, 10), (36, 30, 10), (36, 30, 16))
    two_guards_and_a_big(paths)
    context = build(paths, shifts={"k": 1e9, "prior_share": 0.125, "position_weight": 1.0})
    lebron, austin, rui = (position_of(context, player) for player in (LEBRON, AUSTIN, RUI))
    near, far = overlap(austin, lebron), overlap(rui, lebron)
    assert far < near
    # Austin's room of 6 and Rui's of 4 each count by his overlap with LeBron, for the 4.5 minutes
    # that an eighth of LeBron's 36 are.
    given = 4.5 * 6 * near / (6 * near + 4 * far)
    assert shift(context, AUSTIN, LEBRON) == pytest.approx(given, abs=1e-5)
    assert shift(context, RUI, LEBRON) == pytest.approx(4.5 - given, abs=1e-5)
    assert given > 2.7
    # With a position weight of 0 it is by room alone.
    by_room = build(paths, shifts={"k": 1e9, "prior_share": 0.125, "position_weight": 0.0})
    assert shift(by_room, AUSTIN, LEBRON) == pytest.approx(2.7, abs=1e-6)


# B5: the positional minutes pool.


def pool_of(context: Context, team_id: int = LAKERS) -> dict[str, float | None]:
    return {value.name: value.number for value in context.of("B5") if value.team_id == team_id}


def test_a_teams_share_at_a_position_is_its_players_minutes_by_their_scores(paths: Paths) -> None:
    lakers_played(paths, (36, 30, 10), (36, 30, 34))
    two_guards_and_a_big(paths)
    context = build(paths, pool={"spreads": 2.0})
    scores = {player: position_of(context, player).scores for player in (LEBRON, AUSTIN, RUI)}
    usual = pool_of(context)
    for place, position in enumerate(POSITIONS):
        by_game = [
            math.fsum(played * scores[player][place] for player, played in zip(scores, minutes, strict=True))
            / sum(minutes)
            for minutes in ((36, 30, 10), (36, 30, 34))
        ]
        share = sum(by_game) / 2
        assert usual[f"{position}_share"] == pytest.approx(share, abs=1e-6)
        # Two games are spread by their difference over the root of 2, and the range is two spreads
        # either side.
        wide = 2 * abs(by_game[0] - by_game[1]) / math.sqrt(2)
        assert usual[f"{position}_low"] == pytest.approx(max(share - wide, 0.0), abs=1e-5)
        assert usual[f"{position}_high"] == pytest.approx(min(share + wide, 1.0), abs=1e-5)
    # Rui played far more in the second game, so the bigs' share has the widest range.
    assert usual["big_high"] - usual["big_low"] > usual["wing_high"] - usual["wing_low"]  # type: ignore[operator]
    [value] = [one for one in context.of("B5") if one.name == "guard_share" and one.team_id == LAKERS]
    assert value.sample == 2.0


def test_a_team_whose_players_have_no_scores_is_shared_as_the_leagues_minutes_are(paths: Paths) -> None:
    lakers_played(paths, (36, 30, 10), (36, 30, 34))
    usual = pool_of(build(paths))
    assert tuple(usual[f"{position}_share"] for position in POSITIONS) == NO_POSITION.scores
    assert usual["guard_low"] == usual["guard_high"] == NO_POSITION.guard
    # A team with no game before the Monday has every value, and each is missing.
    nuggets = pool_of(build(paths), NUGGETS)
    assert len(nuggets) == 9 and set(nuggets.values()) == {None}


# B3: full-strength minutes.


def test_full_strength_minutes_take_the_shifts_out_of_the_games_a_regular_missed(paths: Paths) -> None:
    lakers_played(paths, *WITH_AND_WITHOUT)
    context = build(paths)
    # Austin's 34 minutes without LeBron are restated as 30, and Rui's 20 as 10.
    assert of(context, "minutes", AUSTIN, "B3") == pytest.approx(30.0, abs=1e-5)
    assert of(context, "minutes", RUI, "B3") == pytest.approx(10.0, abs=1e-5)
    assert of(context, "minutes", LEBRON, "B3") == 36.0
    # His recent minutes are of the games as they were.
    assert of(build(paths, half_life_games=None), "minutes", AUSTIN) == 32.0
    # With no shifts, the two are the same mean.
    plain = build(paths, shifts={"k": 1e9})
    assert of(plain, "minutes", AUSTIN, "B3") == pytest.approx(32.0, abs=1e-5)


def test_full_strength_minutes_are_not_pulled_toward_last_seasons(paths: Paths) -> None:
    lakers_played(paths, (36, 20, 10), season=2024)
    lakers_played(paths, (36, 30, 10), (36, 30, 10))
    # Austin's three games count alike: (20 + 30 + 30) / 3. Last season's game is only an older game,
    # and any k the registry gives is not used.
    assert of(build(paths), "minutes", AUSTIN, "B3") == pytest.approx(80 / 3, abs=1e-5)
    unpulled = build(paths, full={"k": 3.0})
    assert of(unpulled, "minutes", AUSTIN, "B3") == pytest.approx(80 / 3, abs=1e-5)
    [value] = [one for one in unpulled.of("B3") if one.player_id == AUSTIN]
    assert value.sample == pytest.approx(3.0, abs=1e-5)
    # With a half-life of one game and an offseason of two, last season's game is four games old:
    # (30 + 15 + 20 / 16) / (1 + 1/2 + 1/16).
    recent = build(paths, full={"half_life_games": 1})
    assert of(recent, "minutes", AUSTIN, "B3") == pytest.approx(46.25 / 1.5625, abs=1e-5)


def test_a_game_for_another_team_counts_as_it_was(paths: Paths) -> None:
    lakers_played(paths, *WITH_AND_WITHOUT)
    # Rui played 25 minutes for the Celtics, against the Lakers, in a game LeBron missed.
    add_game(paths, "0022500500", date(2026, 1, 2), LAKERS, CELTICS)
    add_player_game(paths, "0022500500", LEBRON, LAKERS, status="inactive")
    add_player_game(paths, "0022500500", RUI, CELTICS, seconds=25 * 60, starter=False)
    # His four Lakers games are restated as 10 each, and the Celtics game is left at 25.
    assert of(build(paths), "minutes", RUI, "B3") == pytest.approx(13.0, abs=1e-5)


# B1: who enters.


def test_a_standing_is_over_the_last_twenty_games_a_player_was_available_for() -> None:
    assert standing([]) is None
    assert standing([10.0, 0.0, 20.0]) == Standing(10.0, 2 / 3)
    # Of 25 games only the last 20 count: five he sat out, then fifteen of 12 minutes.
    assert standing([30.0] * 5 + [0.0] * 5 + [12.0] * 15) == Standing(9.0, 0.75)


def test_a_band_is_of_the_share_of_games_entered() -> None:
    assert [entry_band(Standing(5.0, share)) for share in (0.0, 0.24, 0.25, 0.5, 0.94, 0.95, 1.0)] == [
        "under_25", "under_25", "25_to_49", "50_to_74", "75_to_94", "95_or_more", "95_or_more",
    ]  # fmt: skip
    assert entry_band(None) == NEW_PLAYER
    assert (
        enters_at(3, "50_to_74") == "enters_50_to_74_at_3" and enters_at(22, NEW_PLAYER) == "enters_new_at_15"
    )
    assert entry_of("enters_50_to_74_at_3") == (3, "50_to_74") and entry_of("entered_share") is None


def test_teammates_are_ranked_by_minutes_with_a_new_player_last() -> None:
    ranked = in_order(
        [(14, None), (13, Standing(8.0, 0.5)), (12, Standing(30.0, 1.0)), (11, Standing(8.0, 1.0))]
    )
    assert [player_id for player_id, _ in ranked] == [12, 11, 13, 14]


# Six Lakers games. LeBron and Austin play 30 minutes, and Rui plays 10 or sits by the coach's decision
# in every second game. LeBron is inactive for the fifth.
ENTRY_GAMES = (
    (30, 30, 10), (30, 30, SAT), (30, 30, 10), (30, 30, SAT), (None, 30, 10), (30, 30, SAT),
)  # fmt: skip


def test_the_chance_of_entering_is_the_leagues_by_rank_and_band_pulled_by_k(paths: Paths) -> None:
    lakers_played(paths, *ENTRY_GAMES)
    context = build(paths, entry_k=2.0)
    # 17 players were available over the six games and 14 entered. At rank 3, five and two: Rui each
    # time but the fifth game, when he was second of two. With a share of a half or more behind him
    # at rank 3, three and one: the third game, the fourth and the sixth.
    league = 14 / 17
    third = (2 + 2 * league) / (5 + 2)
    assert context.number("B1", enters_at(3, "50_to_74")) == pytest.approx(
        (1 + 2 * third) / (3 + 2), abs=1e-6
    )
    # At rank 1, six and six, and five of them had always entered.
    first = (6 + 2 * league) / (6 + 2)
    assert context.number("B1", enters_at(1, "95_or_more")) == pytest.approx(
        (5 + 2 * first) / (5 + 2), abs=1e-6
    )
    # A cell nobody has been in is its rank's, and a rank nobody has been at is the league's.
    assert context.number("B1", enters_at(3, "25_to_49")) == pytest.approx(third, abs=1e-6)
    assert context.number("B1", enters_at(9, NEW_PLAYER)) == pytest.approx(league, abs=1e-6)
    [cell] = [value for value in context.of("B1") if value.name == enters_at(3, "50_to_74")]
    assert (cell.team_id, cell.player_id) == (None, None) and cell.sample == pytest.approx(5.0)


def test_a_players_standing_tonight_is_from_the_games_he_was_available_for(paths: Paths) -> None:
    lakers_played(paths, *ENTRY_GAMES)
    context = build(paths)
    # LeBron was available for five games. Rui entered three of six.
    assert (of(context, "standing_minutes"), of(context, "standing_share")) == (30.0, 1.0)
    assert (of(context, "standing_minutes", RUI), of(context, "standing_share", RUI)) == (5.0, 0.5)
    # A player with no game has a standing, and it is missing.
    assert of(context, "standing_minutes", NIKOLA) is None
    assert "standing_share" in [value.name for value in context.of("B1") if value.player_id == NIKOLA]


def test_the_chance_by_rank_is_as_of_the_latest_monday(paths: Paths) -> None:
    lakers_played(paths, *ENTRY_GAMES)
    before = build(paths, entry_k=2.0).number("B1", enters_at(3, "50_to_74"))
    # A game of Monday the 19th waits for the next Monday, though a standing counts it at once.
    add_game(paths, "0022500600", date(2026, 1, 19), LAKERS, CELTICS)
    add_player_game(paths, "0022500600", RUI, LAKERS, seconds=600, starter=False)
    after = build(paths, entry_k=2.0)
    assert after.number("B1", enters_at(3, "50_to_74")) == before
    assert of(after, "standing_share", RUI) == pytest.approx(4 / 7)


def test_the_chance_by_rank_is_left_out_when_the_registry_switches_it_off(paths: Paths) -> None:
    lakers_played(paths, *ENTRY_GAMES)
    names = {value.name for value in build(paths, enter_by_rank=0.0).of("B1")}
    assert names == {"minutes", "spread", "high_minutes", "entered_share"}


# B1: how far minutes fall from what was expected.

# A Celtic who is on neither roster tonight. His minutes go round the same five numbers.
CYCLE, SOMEONE = (20, 25, 30, 35, 40), 501


def cycled(paths: Paths, games: int, first: date = date(2025, 11, 1)) -> None:
    """Games on every other day from ``first``, in which one player's minutes go round ``CYCLE``."""
    for place in range(games):
        game_id = f"00225007{place:02d}"
        add_game(paths, game_id, date.fromordinal(first.toordinal() + 2 * place), CELTICS, KNICKS)
        add_player_game(paths, game_id, SOMEONE, CELTICS, seconds=CYCLE[place % 5] * 60)


def test_a_miss_is_how_far_minutes_fell_from_the_mean_of_the_last_five_games(paths: Paths) -> None:
    cycled(paths, 25)
    context = build(paths, miss_scale=1.0)
    # From his sixth game on the mean of his last five is 30, so he is expected to play 28 or more,
    # and his 20 misses are -10, -5, 0, 5 and 10, four times each. Their mean is none.
    at = {
        percent: context.number("B1", miss_at("28_or_more", percent)) or 0.0 for percent in range(5, 100, 5)
    }
    assert (at[5], at[25], at[50], at[75], at[95]) == (-10.0, -5.0, 0.0, 5.0, 10.0)
    # A fifth of the way up is 3.8 places into the 20, between the last -10 and the first -5.
    assert at[20] == pytest.approx(-6.0) and at[80] == pytest.approx(6.0)
    assert list(at.values()) == sorted(at.values())
    [lowest] = [value for value in context.of("B1") if value.name == miss_at("28_or_more", 5)]
    assert (lowest.sample, lowest.team_id, lowest.player_id) == (20.0, None, None)
    # His fourth and fifth games had three and four before them, whose means are 25 and 27.5. Two
    # games are too few for their band, and his first three had too few before them to count.
    names = {value.name for value in context.of("B1") if value.name.startswith("miss_")}
    # Every fifth percent from the 5th to the 95th, and each one below and above those.
    assert names == {miss_at("28_or_more", percent) for percent in MISS_PERCENTS}
    assert len(MISS_PERCENTS) == 27 and MISS_PERCENTS[:6] == (1, 2, 3, 4, 5, 10)


def test_the_misses_are_multiplied_by_the_registrys_scale_and_left_out_at_none(paths: Paths) -> None:
    cycled(paths, 25)
    halved = build(paths, miss_scale=0.5)
    assert halved.number("B1", miss_at("28_or_more", 95)) == 5.0
    assert halved.number("B1", miss_at("28_or_more", 20)) == pytest.approx(-3.0)
    off = build(paths, miss_scale=0.0)
    assert not [value for value in off.of("B1") if value.name.startswith("miss_")]


def test_a_bands_misses_are_taken_from_their_own_mean_and_are_as_of_the_latest_monday(paths: Paths) -> None:
    # With 24 games the last 19 count for the band, one short. A 25th on Monday the 19th of January
    # waits for the next Monday.
    cycled(paths, 24)
    add_game(paths, "0022500799", date(2026, 1, 19), CELTICS, KNICKS)
    add_player_game(paths, "0022500799", SOMEONE, CELTICS, seconds=45 * 60)
    assert build(paths, miss_scale=1.0).number("B1", miss_at("28_or_more", 50)) is None
    # One on Sunday the 18th counts. He plays 45 minutes where 30 were expected, so the 20 misses
    # are -10, -5, 0 and 5 four times each, 10 three times and 15. Their mean is 0.25, which is taken
    # from each.
    add_game(paths, "0022500798", date(2026, 1, 18), CELTICS, KNICKS)
    add_player_game(paths, "0022500798", SOMEONE, CELTICS, seconds=45 * 60)
    context = build(paths, miss_scale=1.0)
    assert context.number("B1", miss_at("28_or_more", 50)) == -0.25
    assert context.number("B1", miss_at("28_or_more", 5)) == -10.25
    assert context.number("B1", miss_at("28_or_more", 95)) == pytest.approx(9.75 + 0.05 * 5)
    # The first percent is still the lowest of the 20, and the 99th is most of the way to the highest.
    assert context.number("B1", miss_at("28_or_more", 1)) == -10.25
    assert context.number("B1", miss_at("28_or_more", 99)) == pytest.approx(9.75 + 0.81 * 5)


def test_the_bands_of_expected_minutes_and_the_names_of_their_values() -> None:
    assert miss_names() == ("under_12", "12_to_19", "20_to_27", "28_or_more")
    assert [miss_band(minutes) for minutes in (0.0, 11.9, 12.0, 19.9, 20.0, 27.9, 28.0, 40.0)] == [
        "under_12", "under_12", "12_to_19", "12_to_19", "20_to_27", "20_to_27", "28_or_more", "28_or_more",
    ]  # fmt: skip
    assert (
        miss_at("under_12", 5) == "miss_under_12_at_05"
        and miss_at("28_or_more", 95) == "miss_28_or_more_at_95"
    )
    assert quantile([1.0, 2.0, 4.0], 0.0) == 1.0 and quantile([1.0, 2.0, 4.0], 1.0) == 4.0
    assert quantile([1.0, 2.0, 4.0], 0.5) == 2.0 and quantile([1.0, 2.0, 4.0], 0.75) == 3.0
    assert quantile([7.0], 0.3) == 7.0


# B1: who enters, by how far apart the game ends.

# Ten Lakers. The first eight play 30 minutes every game, and the last two are the end of the bench.
DEEP_BENCH = tuple(range(101, 111))


def deep_games(paths: Paths, *games: tuple[int, tuple[int, ...]]) -> None:
    """Lakers games of January, oldest first, on every other day from the 3rd: the points the game
    ended apart, and which of the last two men entered. Those two dress for every game."""
    for place, (margin, entered) in enumerate(games):
        game_id = f"00225008{place:02d}"
        add_game(paths, game_id, date(2026, 1, 3 + 2 * place), LAKERS, CELTICS, score=(100, 100 + margin))
        for player in DEEP_BENCH:
            if player <= 108 or player in entered:
                add_player_game(paths, game_id, player, LAKERS, seconds=1800 if player <= 108 else 300)
            else:
                add_player_game(
                    paths, game_id, player, LAKERS, status="dnp_coach", reason="DNP - Coach's Decision"
                )


def test_a_deep_reserve_is_likelier_to_enter_a_game_that_ends_far_apart(paths: Paths) -> None:
    # Two close games and two that ended 25 apart. The ninth man entered one of the close ones, and
    # both of the last two entered each blowout.
    deep_games(paths, (5, (109,)), (25, (109, 110)), (5, ()), (25, (109, 110)))
    context = build(paths, entry_k=2.0)
    # The two were ninth and tenth every night: eight chances, and five entered. In the close games
    # one of four, and in the blowouts four of four, each pulled toward five in eight by 2.
    usual = 5 / 8
    close = context.number("B1", enters_more("9_to_10", "under_10"))
    assert close == pytest.approx((1 + 2 * usual) / (4 + 2) / usual, abs=1e-6)
    blowout = context.number("B1", enters_more("9_to_10", "20_to_29"))
    assert blowout == pytest.approx((4 + 2 * usual) / (4 + 2) / usual, abs=1e-6)
    # A band no game ended in is the group's own rate, and a group nobody has been in has no value.
    assert context.number("B1", enters_more("9_to_10", "30_or_more")) == 1.0
    names = {value.name for value in context.of("B1") if more_of(value.name) is not None}
    assert names == {
        enters_more("9_to_10", name) for name in ("under_10", "10_to_19", "20_to_29", "30_or_more")
    }
    [cell] = [value for value in context.of("B1") if value.name == enters_more("9_to_10", "20_to_29")]
    # It is the league's, on the four chances behind it and the pull's two.
    assert (cell.team_id, cell.player_id, cell.sample) == (None, None, 6.0)
    # It is left out where the registry switches it off, and where it has no chance by rank to move.
    for built in (build(paths, enter_by_margin=0.0), build(paths, enter_by_rank=0.0)):
        assert not [value for value in built.of("B1") if more_of(value.name) is not None]


def test_the_groups_of_deep_ranks_and_the_names_of_their_values() -> None:
    assert [deep_group(rank) for rank in (1, 8, 8.9, 9, 10.5, 11, 12, 13, 15)] == [
        None, None, None, "9_to_10", "9_to_10", "11_to_12", "11_to_12", "13_or_more", "13_or_more",
    ]  # fmt: skip
    assert enters_more("11_to_12", "30_or_more") == "likelier_11_to_12_in_30_or_more"
    assert more_of("likelier_11_to_12_in_30_or_more") == ("11_to_12", "30_or_more")
    assert more_of("enters_50_to_74_at_3") is None and entry_of("likelier_9_to_10_in_under_10") is None


def test_minutes_read_nothing_from_after_the_cutoff(paths: Paths) -> None:
    lakers_played(paths, *WITH_AND_WITHOUT)
    # Tonight's game is played, and one after it.
    finish_game(paths, GAME)
    add_player_game(paths, GAME, LEBRON, LAKERS, seconds=2880)
    add_game(paths, "0022500630", date(2026, 1, 22), LAKERS, CELTICS)
    add_player_game(paths, "0022500630", LEBRON, LAKERS, seconds=60, starter=False)
    found = check(paths, read_registry(repo_registry()), AFTERNOON)
    assert found.leaks == ()
    assert found.forgot("core.games") == 2 and found.forgot("core.player_games") == 2


# B12: manual minutes.

TIP = eastern(GAME_DAY, 19, 30)
ENTERED = eastern(GAME_DAY, 16)


def manual(context: Context) -> dict[tuple[int | None, str], float | None]:
    return {(value.player_id, value.name): value.number for value in context.of("B12")}


def test_a_minutes_override_in_force_gives_the_cap_or_the_target_the_user_entered(paths: Paths) -> None:
    assert manual(build(paths)) == {}
    add_override(paths, ENTERED, LEBRON, 24.0, game_id=GAME, expires_at=TIP, kind="minutes_cap")
    add_override(paths, ENTERED, RUI, 30.0, game_id=GAME, expires_at=TIP, kind="minutes_target")
    context = build(paths)
    assert manual(context) == {(LEBRON, "cap"): 24.0, (RUI, "target"): 30.0}
    assert {value.team_id for value in context.of("B12")} == {LAKERS}
    # A player may have one of each.
    add_override(paths, ENTERED, LEBRON, 20.0, game_id=GAME, expires_at=TIP, kind="minutes_target")
    assert manual(build(paths)) == {(LEBRON, "cap"): 24.0, (LEBRON, "target"): 20.0, (RUI, "target"): 30.0}
    # The morning run came before any was entered.
    assert manual(build(paths, eastern(GAME_DAY, 10))) == {}


def test_a_minutes_override_that_doesnt_apply_gives_nothing(paths: Paths) -> None:
    cap = "minutes_cap"
    add_override(
        paths, ENTERED, LEBRON, 24.0, game_id=GAME, expires_at=TIP, kind=cap,
        withdrawn_at=eastern(GAME_DAY, 16, 30),
    )  # fmt: skip
    add_override(paths, ENTERED, AUSTIN, 24.0, game_id=GAME, expires_at=TIP, kind=cap, draft=True)
    # An availability override is A6's, and a player on neither roster or another game is nobody's.
    add_override(paths, ENTERED, RUI, 0.5, game_id=GAME, expires_at=TIP)
    add_override(paths, ENTERED, 99, 24.0, game_id=GAME, expires_at=TIP, kind=cap)
    add_override(paths, ENTERED, NIKOLA, 24.0, game_id="0022500630", expires_at=TIP, kind=cap)
    # No minutes, or more than a game's 48, isn't a value the form saves.
    add_override(paths, ENTERED, JAMAL, 0.0, game_id=GAME, expires_at=TIP, kind=cap)
    add_override(paths, ENTERED, JAMAL, 55.0, game_id=GAME, expires_at=TIP, kind="minutes_target")
    assert manual(build(paths)) == {}
    # A run from before the withdrawal still applies the first.
    assert manual(build(paths, eastern(GAME_DAY, 16, 15))) == {(LEBRON, "cap"): 24.0}


def test_a_minutes_override_for_every_game_lasts_until_it_expires_and_the_later_of_two_stands(
    paths: Paths,
) -> None:
    sunday, cap = eastern(date(2026, 1, 18), 12), "minutes_cap"
    # LeBron is on a 24-minute limit for two weeks, and Austin was until this afternoon.
    add_override(paths, sunday, LEBRON, 24.0, expires_at=eastern(date(2026, 2, 1), 12), kind=cap)
    add_override(paths, sunday, AUSTIN, 24.0, expires_at=eastern(GAME_DAY, 18), kind=cap)
    assert manual(build(paths)) == {(LEBRON, "cap"): 24.0}
    # Word comes that tonight the limit is 28. One for this game outranks one for every game, even
    # one entered later.
    add_override(paths, eastern(GAME_DAY, 15), LEBRON, 28.0, game_id=GAME, expires_at=TIP, kind=cap)
    add_override(paths, ENTERED, LEBRON, 20.0, expires_at=eastern(date(2026, 2, 1), 12), kind=cap)
    assert manual(build(paths)) == {(LEBRON, "cap"): 28.0}
    # Of two for this game the later entry stands, and a run from before it has the earlier.
    add_override(paths, ENTERED, LEBRON, 30.0, game_id=GAME, expires_at=TIP, kind=cap)
    assert manual(build(paths)) == {(LEBRON, "cap"): 30.0}
    assert manual(build(paths, eastern(GAME_DAY, 15, 30))) == {(LEBRON, "cap"): 28.0}


def test_manual_minutes_read_nothing_from_after_the_cutoff(paths: Paths) -> None:
    lakers_played(paths, *WITH_AND_WITHOUT)
    add_override(paths, eastern(GAME_DAY, 15), LEBRON, 24.0, game_id=GAME, expires_at=TIP, kind="minutes_cap")
    # After the cutoff it is replaced, and a target is entered and another withdrawn.
    add_override(paths, eastern(GAME_DAY, 18), LEBRON, 30.0, game_id=GAME, expires_at=TIP, kind="minutes_cap")
    add_override(
        paths, eastern(GAME_DAY, 18), AUSTIN, 30.0, game_id=GAME, expires_at=TIP, kind="minutes_target"
    )
    add_override(
        paths, eastern(GAME_DAY, 15), RUI, 12.0, game_id=GAME, expires_at=TIP, kind="minutes_target",
        withdrawn_at=eastern(GAME_DAY, 18),
    )  # fmt: skip
    found = check(paths, read_registry(repo_registry()), AFTERNOON)
    assert found.leaks == () and found.forgot("model.overrides") == 3
    assert manual(build(paths)) == {(LEBRON, "cap"): 24.0, (RUI, "target"): 12.0}
