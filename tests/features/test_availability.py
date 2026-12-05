"""Availability: injury status (A1), and the chance of playing as the league's rate by status (A2).

The rates are counted from two made-up past games whose reports and box scores are planted by hand,
so each count is one a person can add up.
"""

from datetime import date, datetime
from pathlib import Path

import pytest

from swish.common import FeaturesSettings, Paths
from swish.db import visit
from swish.features import Context, build_context, read_registry
from swish.features.availability import STATUSES
from swish.features.leaks import check
from swish.parsers.sources import box_scores, injury_reports
from tests.features.helpers import (
    LAKERS,
    NUGGETS,
    add_game,
    add_injury_row,
    add_player_game,
    add_roster_spell,
    database,
    eastern,
)
from tests.features.test_team_strength import settings

# Three players a team. The first of each is the one the reports are about.
LEBRON, AUSTIN, RUI = 11, 12, 13
NIKOLA, JAMAL, AARON = 21, 22, 23
ROSTER = {LAKERS: (LEBRON, AUSTIN, RUI), NUGGETS: (NIKOLA, JAMAL, AARON)}

# Tuesday 20 January 2026: the Lakers at Denver, tipping at 7:30 PM Eastern. The fit is as of Monday
# the 19th.
GAME, GAME_DAY = "0022500615", date(2026, 1, 20)
MORNING, AFTERNOON = eastern(GAME_DAY, 10), eastern(GAME_DAY, 17)
# The two games the rates are learned from: the Tuesday and the Thursday of the week before.
FIRST, FIRST_DAY = "0022500560", date(2026, 1, 13)
SECOND, SECOND_DAY = "0022500575", date(2026, 1, 15)
# A status's rate is pulled toward the league's by this many players in these tests.
K = 4.0
# A box score in which every player was inactive.
NOBODY: dict[int, tuple[str, str | None]] = {
    player: ("inactive", None) for players in ROSTER.values() for player in players
}


def registry(k: float = K) -> FeaturesSettings:
    return settings(A2={"k": k})


def build(paths: Paths, cutoff: datetime = AFTERNOON, game_id: str = GAME, k: float = K) -> Context:
    with visit(paths) as db:
        return build_context(db, paths, read_registry(registry(k)), game_id, cutoff, cached=False)


def statuses(context: Context) -> dict[int, str | None]:
    return {value.player_id: value.text for value in context.of("A1") if value.name == "status"}  # type: ignore[misc]


def chances(context: Context) -> dict[int, float | None]:
    return {value.player_id: value.number for value in context.of("A2") if value.name == "chance"}  # type: ignore[misc]


def box(paths: Paths, game_id: str, sat: dict[int, tuple[str, str | None]]) -> None:
    """A game's box score: every rostered player played, but for those in ``sat``, who each have a
    status and the box score's comment."""
    for team, players in ROSTER.items():
        for player in players:
            status, reason = sat.get(player, ("played", None))
            add_player_game(paths, game_id, player, team, status=status, reason=reason)


def last_week(paths: Paths) -> None:
    """Two finished games with what the reports said before them.

    Before the first, the 9:30 AM report had LeBron questionable and Austin out, and Denver hadn't
    filed. The 4:30 PM report had LeBron available, Austin out and Nikola out. LeBron played, Austin
    and Nikola were inactive, and Aaron sat by the coach's decision. No report was printed before the
    second, in which Austin was inactive and everyone else played.

    At the three cutoffs of each game that is 36 players, counted by status as:

    | Status | Players | Available |
    | --- | --- | --- |
    | out | 5 | 0 |
    | questionable | 1 | 1 |
    | available | 2 | 2 |
    | not_listed | 7 | 7 |
    | not_submitted | 3 | 2 |
    | no_report | 18 | 15 |
    | All | 36 | 27 |
    """
    add_game(paths, FIRST, FIRST_DAY, LAKERS, NUGGETS)
    early, late = eastern(FIRST_DAY, 9, 30), eastern(FIRST_DAY, 16, 30)
    add_injury_row(paths, early, FIRST, LAKERS, "James, LeBron", "questionable", player_id=LEBRON)
    add_injury_row(paths, early, FIRST, LAKERS, "Reaves, Austin", "out", player_id=AUSTIN)
    add_injury_row(paths, early, FIRST, NUGGETS, "NOT YET SUBMITTED", "not_submitted", reason_category=None)
    add_injury_row(paths, late, FIRST, LAKERS, "James, LeBron", "available", player_id=LEBRON)
    add_injury_row(paths, late, FIRST, LAKERS, "Reaves, Austin", "out", player_id=AUSTIN)
    add_injury_row(paths, late, FIRST, NUGGETS, "Jokic, Nikola", "out", player_id=NIKOLA)
    box(
        paths,
        FIRST,
        {
            AUSTIN: ("inactive", None),
            NIKOLA: ("inactive", None),
            AARON: ("dnp_coach", "DNP - Coach's Decision"),
        },
    )
    add_game(paths, SECOND, SECOND_DAY, NUGGETS, LAKERS)
    box(paths, SECOND, {AUSTIN: ("inactive", None)})


# What last_week's counts make of each status, with a league rate of 27 in 36 and a k of 4.
LEAGUE = 0.75
EXPECTED = {
    "out": (0 + K * LEAGUE) / (5 + K),
    "doubtful": LEAGUE,
    "questionable": (1 + K * LEAGUE) / (1 + K),
    "probable": LEAGUE,
    "available": (2 + K * LEAGUE) / (2 + K),
    "not_listed": (7 + K * LEAGUE) / (7 + K),
    "not_submitted": (2 + K * LEAGUE) / (3 + K),
    "no_report": (15 + K * LEAGUE) / (18 + K),
}


@pytest.fixture
def paths(home: Path) -> Paths:
    paths = database(home)
    add_game(paths, GAME, GAME_DAY, LAKERS, NUGGETS, status="scheduled")
    for team, players in ROSTER.items():
        for player in players:
            add_roster_spell(paths, player, team, eastern(date(2025, 10, 1), 12))
    return paths


# A1: injury status.


def test_a_players_status_is_what_the_latest_report_before_the_cutoff_says(paths: Paths) -> None:
    add_injury_row(
        paths, eastern(GAME_DAY, 9, 30), GAME, LAKERS, "James, LeBron", "questionable", player_id=LEBRON
    )
    add_injury_row(paths, eastern(GAME_DAY, 17), GAME, LAKERS, "James, LeBron", "out", player_id=LEBRON)
    add_injury_row(
        paths, eastern(GAME_DAY, 17, 0, 1), GAME, LAKERS, "James, LeBron", "available", player_id=LEBRON
    )
    assert statuses(build(paths, MORNING))[LEBRON] == "questionable"
    # A report printed at the cutoff is used, and one a second later is not.
    afternoon = build(paths, AFTERNOON)
    assert statuses(afternoon)[LEBRON] == "out"
    assert afternoon.number("A1", "report_age_hours") == 0.0
    assert build(paths, MORNING).number("A1", "report_age_hours") == 0.5


def test_a_player_the_report_leaves_out_is_not_listed_unless_his_team_hasnt_filed(paths: Paths) -> None:
    printed = eastern(GAME_DAY, 9, 30)
    add_injury_row(paths, printed, GAME, LAKERS, "James, LeBron", "probable", player_id=LEBRON)
    add_injury_row(paths, printed, GAME, NUGGETS, "NOT YET SUBMITTED", "not_submitted", reason_category=None)
    assert statuses(build(paths, MORNING)) == {
        LEBRON: "probable",
        AUSTIN: "not_listed",
        RUI: "not_listed",
        NIKOLA: "not_submitted",
        JAMAL: "not_submitted",
        AARON: "not_submitted",
    }


def test_every_player_on_either_roster_has_a_status_and_only_a_listed_one_a_reason(paths: Paths) -> None:
    printed = eastern(GAME_DAY, 9, 30)
    add_injury_row(
        paths, printed, GAME, LAKERS, "James, LeBron", "out", player_id=LEBRON, reason_category="rest"
    )
    add_injury_row(paths, printed, GAME, LAKERS, "Hachimura, Rui", "out", player_id=RUI, reason_category=None)
    # A player who left the team before the cutoff has no status, and one who joined after it has none.
    add_roster_spell(paths, 14, LAKERS, eastern(date(2025, 10, 1), 12), eastern(GAME_DAY, 9))
    add_roster_spell(paths, 15, LAKERS, eastern(GAME_DAY, 11))
    context = build(paths, MORNING)
    assert set(statuses(context)) == {LEBRON, AUSTIN, RUI, NIKOLA, JAMAL, AARON}
    assert set(statuses(context).values()) <= set(STATUSES)
    reasons = {value.player_id: value.text for value in context.of("A1") if value.name == "reason_category"}
    # Rui's reason fit no category, so his is there and missing.
    assert reasons == {LEBRON: "rest", RUI: None}


def test_with_no_report_for_the_games_date_every_player_has_no_report(paths: Paths) -> None:
    # A report of the day before that lists only that day's games doesn't cover tonight.
    add_game(paths, "0022500610", date(2026, 1, 19), NUGGETS, LAKERS)
    add_injury_row(
        paths, eastern(date(2026, 1, 19), 16, 30), "0022500610", LAKERS, "James, LeBron", player_id=LEBRON
    )
    context = build(paths, MORNING)
    assert set(statuses(context).values()) == {"no_report"}
    [age] = [value for value in context.of("A1") if value.name == "report_age_hours"]
    assert age.number is None and age.text is None


def test_the_latest_report_is_the_one_that_lists_any_game_of_the_date(paths: Paths) -> None:
    # The morning's report had LeBron questionable. The afternoon's lists another game of tonight
    # and nobody of this one, as it does when both teams have nobody to list: he was taken off.
    other = "0022500616"
    add_game(paths, other, GAME_DAY, 1610612752, 1610612738, status="scheduled")
    add_injury_row(
        paths, eastern(GAME_DAY, 9, 30), GAME, LAKERS, "James, LeBron", "questionable", player_id=LEBRON
    )
    add_injury_row(paths, eastern(GAME_DAY, 16, 30), other, 1610612752, "Brunson, Jalen", player_id=31)
    assert statuses(build(paths, MORNING))[LEBRON] == "questionable"
    assert statuses(build(paths, AFTERNOON))[LEBRON] == "not_listed"


def test_a_row_whose_name_matched_no_player_is_passed_over(paths: Paths) -> None:
    add_injury_row(paths, eastern(GAME_DAY, 9, 30), GAME, LAKERS, "Somebody, New", "out")
    assert set(statuses(build(paths, MORNING)).values()) == {"not_listed"}


def test_the_statuses_are_the_reports_own_and_three_for_a_player_it_doesnt_list() -> None:
    assert set(STATUSES) == {*injury_reports.STATUSES.values(), "not_listed", "not_submitted", "no_report"}
    assert injury_reports.NOT_SUBMITTED == "not_submitted"


# A2: the chance of playing.


def test_a_players_chance_is_how_often_players_with_his_status_were_available(paths: Paths) -> None:
    last_week(paths)
    printed = eastern(GAME_DAY, 16, 30)
    add_injury_row(paths, printed, GAME, LAKERS, "James, LeBron", "out", player_id=LEBRON)
    add_injury_row(paths, printed, GAME, LAKERS, "Reaves, Austin", "questionable", player_id=AUSTIN)
    add_injury_row(paths, printed, GAME, NUGGETS, "Jokic, Nikola", "available", player_id=NIKOLA)
    context = build(paths)
    assert context.number("A2", "league_chance") == LEAGUE
    assert chances(context) == {
        LEBRON: round(EXPECTED["out"], 6),
        AUSTIN: round(EXPECTED["questionable"], 6),
        RUI: round(EXPECTED["not_listed"], 6),
        NIKOLA: round(EXPECTED["available"], 6),
        JAMAL: round(EXPECTED["not_listed"], 6),
        AARON: round(EXPECTED["not_listed"], 6),
    }
    # In the morning nothing has been printed for tonight, and a team that hasn't filed has a rate
    # of its own.
    assert set(chances(build(paths, MORNING)).values()) == {round(EXPECTED["no_report"], 6)}
    add_injury_row(
        paths, eastern(GAME_DAY, 9), GAME, NUGGETS, "NOT YET SUBMITTED", "not_submitted", reason_category=None
    )
    morning = chances(build(paths, MORNING))
    assert morning[NIKOLA] == round(EXPECTED["not_submitted"], 6)
    assert morning[LEBRON] == round(EXPECTED["not_listed"], 6)


def test_a_chance_has_the_players_behind_it_and_a_status_nobody_had_is_at_the_leagues_rate(
    paths: Paths,
) -> None:
    last_week(paths)
    printed = eastern(GAME_DAY, 16, 30)
    add_injury_row(paths, printed, GAME, LAKERS, "James, LeBron", "out", player_id=LEBRON)
    add_injury_row(paths, printed, GAME, LAKERS, "Reaves, Austin", "doubtful", player_id=AUSTIN)
    context = build(paths)
    behind = {value.player_id: value.sample for value in context.of("A2") if value.name == "chance"}
    # Five players were out, and nobody was doubtful: the prior's k is the whole sample.
    assert behind[LEBRON] == 5 + K and behind[AUSTIN] == K
    assert chances(context)[AUSTIN] == LEAGUE
    [league] = [value for value in context.of("A2") if value.name == "league_chance"]
    assert league.sample == 36


def test_a_player_who_dressed_and_sat_for_an_injury_wasnt_available(paths: Paths) -> None:
    last_week(paths)
    before = build(paths).number("A2", "league_chance")
    # A third game, with no report: one player dressed and sat hurt, one sat with no reason given,
    # and one wasn't with the team.
    third = "0022500590"
    add_game(paths, third, date(2026, 1, 17), LAKERS, NUGGETS)
    box(
        paths,
        third,
        {
            LEBRON: ("dnp_coach", "DNP - Injury/Illness - Left Ankle; Sprain"),
            RUI: ("dnp_coach", None),
            NIKOLA: ("not_with_team", "NWT - Personal Reasons"),
        },
    )
    # Of its 6 players at 3 cutoffs, 4 were available each time.
    assert before == LEAGUE
    assert build(paths).number("A2", "league_chance") == round((27 + 12) / (36 + 18), 6)
    assert {box_scores.PLAYED, box_scores.DID_NOT_PLAY} == {"played", "dnp_coach"}


def test_the_rates_are_learned_from_the_games_before_the_monday(paths: Paths) -> None:
    last_week(paths)
    before = chances(build(paths))
    # A game of Monday the 19th, in which nobody was available, changes nothing on Tuesday.
    add_game(paths, "0022500610", date(2026, 1, 19), NUGGETS, LAKERS)
    box(
        paths, "0022500610", {player: ("inactive", None) for players in ROSTER.values() for player in players}
    )
    assert chances(build(paths)) == before
    # A preseason game doesn't count either.
    add_game(paths, "0012500010", date(2026, 1, 10), NUGGETS, LAKERS, season_type="preseason")
    box(
        paths, "0012500010", {player: ("inactive", None) for players in ROSTER.values() for player in players}
    )
    assert chances(build(paths)) == before


def test_with_no_game_to_learn_from_a_chance_is_missing(paths: Paths) -> None:
    context = build(paths)
    assert set(chances(context)) == {LEBRON, AUSTIN, RUI, NIKOLA, JAMAL, AARON}
    assert set(chances(context).values()) == {None}
    assert context.number("A2", "league_chance") is None


def test_a_larger_k_pulls_a_status_further_toward_the_league(paths: Paths) -> None:
    last_week(paths)
    add_injury_row(paths, eastern(GAME_DAY, 16, 30), GAME, LAKERS, "James, LeBron", "out", player_id=LEBRON)
    loose, tight = chances(build(paths, k=1.0))[LEBRON], chances(build(paths, k=100.0))[LEBRON]
    assert loose is not None and tight is not None
    assert loose < chances(build(paths))[LEBRON] < tight < LEAGUE  # type: ignore[operator]


def test_availability_reads_nothing_from_after_the_cutoff_or_from_the_market(paths: Paths) -> None:
    last_week(paths)
    add_injury_row(paths, eastern(GAME_DAY, 16, 30), GAME, LAKERS, "James, LeBron", "out", player_id=LEBRON)
    # What a past day's database also holds: tonight's later report, its box score, and a later game.
    add_injury_row(
        paths, eastern(GAME_DAY, 18, 30), GAME, LAKERS, "James, LeBron", "available", player_id=LEBRON
    )
    box(paths, GAME, {AUSTIN: ("inactive", None)})
    add_game(paths, "0022500630", date(2026, 1, 22), NUGGETS, LAKERS)
    box(paths, "0022500630", {RUI: ("inactive", None)})
    found = check(paths, read_registry(registry()), AFTERNOON)
    assert found.leaks == () and found.rows_forgotten > 0
    assert statuses(build(paths))[LEBRON] == "out"
