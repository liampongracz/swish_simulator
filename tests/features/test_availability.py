"""Availability: injury status (A1), rest on back-to-backs (A4), the chance of playing (A2), the
posted lineup (A5) and manual availability (A6).

The rates are counted from two made-up past games whose reports and box scores are planted by hand,
so each count is one a person can add up.
"""

from collections import Counter
from datetime import date, datetime
from pathlib import Path

import pytest

from swish.common import FeaturesSettings, Paths, runs
from swish.db import visit
from swish.features import Context, availability, build_context, fits, queries, read_registry
from swish.features.availability import CONFIRMED, STATUSES
from swish.features.builder import with_drafts
from swish.features.known import Known
from swish.features.leaks import check
from swish.parsers.sources import box_scores, injury_reports
from tests.features.helpers import (
    CELTICS,
    LAKERS,
    NUGGETS,
    add_game,
    add_injury_row,
    add_lineup_row,
    add_override,
    add_player_game,
    add_roster_spell,
    batch,
    database,
    eastern,
    finish_game,
    repo_registry,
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
# The two values of A1 that say what a player did in the games before.
HISTORY = ("games_missed", "played_through")
# A box score in which every player was inactive.
NOBODY: dict[int, tuple[str, str | None]] = {
    player: ("inactive", None) for players in ROSTER.values() for player in players
}


# Every group of the fit left out: the chance is then the status's rate alone.
BY_STATUS = dict.fromkeys(availability.SWITCHES, 0.0)


def registry(k: float = K, **uses: float) -> FeaturesSettings:
    return settings(A2={"k": k, "team_k": k, "player_k": k, "rest_k": k} | BY_STATUS | uses)


def build(
    paths: Paths, cutoff: datetime = AFTERNOON, game_id: str = GAME, k: float = K, **uses: float
) -> Context:
    with visit(paths) as db:
        return build_context(db, paths, read_registry(registry(k, **uses)), game_id, cutoff, cached=False)


def statuses(context: Context) -> dict[int, str | None]:
    return {value.player_id: value.text for value in context.of("A1") if value.name == "status"}  # type: ignore[misc]


def chances(context: Context) -> dict[int, float | None]:
    return {value.player_id: value.number for value in context.of("A2") if value.name == "chance"}  # type: ignore[misc]


def box(paths: Paths, game_id: str, sat: dict[int, tuple[str, str | None]]) -> None:
    """A game's box score: every rostered player played, but for those in ``sat``, who each have a
    status and the box score's comment."""
    with batch(paths):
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
    with batch(paths):
        add_game(paths, FIRST, FIRST_DAY, LAKERS, NUGGETS)
        early, late = eastern(FIRST_DAY, 9, 30), eastern(FIRST_DAY, 16, 30)
        add_injury_row(paths, early, FIRST, LAKERS, "James, LeBron", "questionable", player_id=LEBRON)
        add_injury_row(paths, early, FIRST, LAKERS, "Reaves, Austin", "out", player_id=AUSTIN)
        add_injury_row(
            paths, early, FIRST, NUGGETS, "NOT YET SUBMITTED", "not_submitted", reason_category=None
        )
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
    with batch(paths):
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


def test_a_later_cutoff_with_nothing_new_gives_a_run_the_same_inputs(paths: Paths) -> None:
    add_injury_row(
        paths, eastern(GAME_DAY, 9, 30), GAME, LAKERS, "James, LeBron", "questionable", player_id=LEBRON
    )
    at_three, at_four = build(paths, eastern(GAME_DAY, 15)), build(paths, eastern(GAME_DAY, 16))
    # The report is an hour older, and that is all that differs: the context's own name does, since
    # it names the cutoff, and the name of what it gives a run doesn't.
    assert at_three.number("A1", "report_age_hours") == 5.5
    assert at_four.number("A1", "report_age_hours") == 6.5
    assert at_three.hash != at_four.hash and at_three.inputs_hash == at_four.inputs_hash
    # The same report printed again changes nothing, and a changed status does.
    add_injury_row(
        paths, eastern(GAME_DAY, 15, 30), GAME, LAKERS, "James, LeBron", "questionable", player_id=LEBRON
    )
    assert build(paths, eastern(GAME_DAY, 16)).inputs_hash == at_four.inputs_hash
    add_injury_row(paths, eastern(GAME_DAY, 15, 45), GAME, LAKERS, "James, LeBron", "out", player_id=LEBRON)
    assert build(paths, eastern(GAME_DAY, 16)).inputs_hash != at_four.inputs_hash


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
    finish_game(paths, GAME)
    box(paths, GAME, {AUSTIN: ("inactive", None)})
    add_game(paths, "0022500630", date(2026, 1, 22), NUGGETS, LAKERS)
    box(paths, "0022500630", {RUI: ("inactive", None)})
    found = check(paths, read_registry(registry()), AFTERNOON)
    assert found.leaks == ()
    assert found.forgot("core.games") == 2 and found.forgot("core.player_games") > 0
    assert found.forgot("pregame.injury_reports") == 1
    assert statuses(build(paths))[LEBRON] == "out"


# A1: what a player did in the games before.

# The Lakers' games of the week before, oldest first, by the day of January 2026 each was played on.
EARLIER = {"0022500540": 8, "0022500550": 10, "0022500560": 12, "0022500570": 14, "0022500580": 16}


def history(paths: Paths, lebron: str, final: dict[str, str] | None = None) -> None:
    """Five Lakers games before tonight's. ``lebron`` says what LeBron did in each, oldest first: P
    played, C sat by the coach's decision, and X was inactive. ``final`` gives the status the report
    had him at an hour before a game's tip, for the games it listed him."""
    with batch(paths):
        for (game_id, day), did in zip(EARLIER.items(), lebron, strict=True):
            add_game(paths, game_id, date(2026, 1, day), LAKERS, NUGGETS)
            sat = {
                "P": ("played", None),
                "C": ("dnp_coach", "DNP - Coach's Decision"),
                "X": ("inactive", None),
            }
            box(paths, game_id, {LEBRON: sat[did]})
            if final and game_id in final:
                add_injury_row(
                    paths,
                    eastern(date(2026, 1, day), 18, 30),
                    game_id,
                    LAKERS,
                    "James, LeBron",
                    final[game_id],
                    player_id=LEBRON,
                )


def history_of(context: Context, player_id: int = LEBRON) -> tuple[float | None, float | None]:
    return (
        context.number("A1", "games_missed", team_id=LAKERS, player_id=player_id),
        context.number("A1", "played_through", team_id=LAKERS, player_id=player_id),
    )


@pytest.mark.parametrize(
    ("lebron", "missed"), [("PPPPP", 0), ("PPPPX", 1), ("PXPXX", 2), ("XXXXX", 5), ("XXXXC", 0), ("XXPCX", 1)]
)
def test_games_missed_counts_back_to_the_last_game_he_was_available_for(
    paths: Paths, lebron: str, missed: int
) -> None:
    history(paths, lebron)
    context = build(paths)
    assert history_of(context) == (missed, 0.0)
    # Austin played every one of them.
    assert history_of(context, AUSTIN) == (0.0, 0.0)


def test_games_missed_counts_only_this_seasons_games_that_arent_preseason(paths: Paths) -> None:
    history(paths, "PPPPP")
    # He was inactive for a game of last season and for a preseason game of this one.
    add_game(paths, "0022400900", date(2025, 4, 1), LAKERS, NUGGETS, season=2024)
    box(paths, "0022400900", {LEBRON: ("inactive", None)})
    add_game(paths, "0012500010", date(2026, 1, 18), LAKERS, NUGGETS, season_type="preseason")
    box(paths, "0012500010", {LEBRON: ("inactive", None)})
    assert history_of(build(paths)) == (0.0, 0.0)


def test_a_game_counts_once_its_result_is_known(paths: Paths) -> None:
    history(paths, "PPPPP")
    # He was inactive last night, the 19th. That is known from 6:00 the next morning.
    add_game(paths, "0022500610", date(2026, 1, 19), LAKERS, NUGGETS)
    box(paths, "0022500610", {LEBRON: ("inactive", None)})
    assert history_of(build(paths, eastern(GAME_DAY, 5, 59)))[0] == 0
    assert history_of(build(paths, eastern(GAME_DAY, 6)))[0] == 1


def test_he_played_through_a_listing_if_the_final_report_had_him_listed_and_he_was_available(
    paths: Paths,
) -> None:
    history(paths, "PPPPP", {"0022500580": "questionable"})
    assert history_of(build(paths)) == (0.0, 1.0)


@pytest.mark.parametrize(
    ("lebron", "final"),
    [
        # He was listed and sat.
        ("PPPPX", {"0022500580": "questionable"}),
        # He played, and the report had him as available, or didn't have him.
        ("PPPPP", {"0022500580": "available"}),
        ("PPPPP", {}),
        # He played through a listing the game before last, and wasn't listed for the last.
        ("PPPPP", {"0022500570": "questionable"}),
    ],
)
def test_he_didnt_play_through_a_listing_otherwise(paths: Paths, lebron: str, final: dict[str, str]) -> None:
    history(paths, lebron, final)
    assert history_of(build(paths))[1] == 0.0


def test_a_listing_printed_after_the_tip_or_a_game_long_ago_isnt_played_through(paths: Paths) -> None:
    # The report listed him only after the game had tipped.
    history(paths, "PPPPP")
    add_injury_row(
        paths, eastern(date(2026, 1, 16), 20), "0022500580", LAKERS, "James, LeBron", "questionable",
        player_id=LEBRON,
    )  # fmt: skip
    assert history_of(build(paths))[1] == 0.0
    # His last game was more than 30 days before, played through a listing.
    late, day = "0022500900", date(2026, 3, 1)
    add_game(paths, late, day, LAKERS, NUGGETS, status="scheduled")
    printed = eastern(GAME_DAY, 18, 30)
    add_injury_row(paths, printed, GAME, LAKERS, "James, LeBron", "questionable", player_id=LEBRON)
    box(paths, GAME, {})
    with visit(paths) as db:
        context = build_context(db, paths, read_registry(registry()), late, eastern(day, 17), cached=False)
    assert history_of(context) == (0.0, 0.0)


Group = tuple[str, str, str | None, int, int, int, str | None]


def groups_built(context: Context, band: str) -> list[Group]:
    """The group each rostered player falls in by what A1 and A4 gave of him: the wait, his status,
    his reason's category, the games he has missed, whether he played through a listing, whether it
    is a second night, and on one the band of his usual minutes."""
    found: dict[int, dict[str, str | float | None]] = {}
    for value in context.of("A1"):
        if value.player_id is not None:
            found.setdefault(value.player_id, {})[value.name] = value.text or value.number
    groups: list[Group] = []
    for value in context.of("A4"):
        if value.player_id is None:
            continue
        said = found[value.player_id]
        status, reason = said["status"], said.get("reason_category")
        assert isinstance(status, str) and (reason is None or isinstance(reason, str))
        second = bool(context.number("A4", "second_night", team_id=value.team_id))
        minutes = availability.minutes_band(value.number) if second else None
        missed, through = int(said["games_missed"] or 0), int(said["played_through"] or 0)
        groups.append((band, status, reason, missed, through, int(second), minutes))
    return groups


def built_at_each_cutoff(paths: Paths) -> Counter[Group]:
    """Tonight's game built at each of the three runs' cutoffs, as the groups its players fell in."""
    tip = eastern(GAME_DAY, 19, 30)
    built: Counter[Group] = Counter()
    for run in runs.RUNS:
        cutoff = runs.cutoff_of(run, GAME_DAY, tip)
        band = availability.ahead_of(cutoff, tip)
        assert band is not None
        built.update(groups_built(build(paths, cutoff), band))
    return built


def counted_a_week_later(paths: Paths) -> Counter[Group]:
    """Tonight's game finished, with Austin inactive, and then counted for a fit a week later, as the
    groups its players are counted in."""
    box(paths, GAME, {AUSTIN: ("inactive", None)})
    with visit(paths) as db:
        db.execute(
            "UPDATE core.games SET status = 'final', home_score = 110, away_score = 100, periods = 4 "
            "WHERE game_id = ?",
            [GAME],
        )
    later, later_day = "0022500700", date(2026, 1, 27)
    add_game(paths, later, later_day, LAKERS, NUGGETS, status="scheduled")
    game_ids: list[str] = []
    labels: list[str] = []
    moments: list[datetime] = []
    ahead: list[str] = []
    counted: Counter[Group] = Counter()
    with visit(paths) as db, Known(db, eastern(later_day, 17)) as known:
        for game_id, game_date, tip_at in known.rows(queries.GAMES_BEFORE, [2025, 2025, date(2026, 1, 26)]):
            for run in runs.RUNS:
                cutoff = runs.cutoff_of(run, game_date, tip_at)
                game_ids.append(game_id)
                labels.append(run)
                moments.append(cutoff)
                ahead.append((availability.ahead_of(cutoff, tip_at) or "") if game_id == GAME else "another")
            game_ids.append(game_id)
            labels.append("tip")
            moments.append(tip_at)
            ahead.append("")
        for row in known.rows(
            queries.WHO_PLAYED,
            [game_ids, labels, moments, ahead, availability.LOOKBACK_DAYS, 10, [24.0, 32.0]],
        ):
            band, status, reason, missed, through, second, reached, team_id, player_id, players, _ = row
            # A player in doubt is counted under his team and himself, and one whose team hasn't filed
            # for a second night under himself.
            in_doubt = status in availability.IN_DOUBT
            resting = bool(second) and status in availability.UNFILED and missed == 0
            assert (team_id is not None) == in_doubt and (player_id is not None) == (in_doubt or resting)
            if band != "another":
                minutes = (None, "24_to_31", "32_or_more")[reached]
                counted[band, status, reason, missed, int(through), int(second), minutes] += players
    return counted


def test_a_past_game_is_read_for_the_fit_exactly_as_it_was_built_on_its_day(paths: Paths) -> None:
    # The same statement answers for tonight and for the fit. Here a game is built on its day, and
    # then counted from a week later: every player must fall in the group his build put him in.
    history(paths, "PXPXP", {"0022500570": "out", "0022500580": "probable"})
    early, late = eastern(GAME_DAY, 9, 30), eastern(GAME_DAY, 16, 30)
    add_injury_row(paths, early, GAME, LAKERS, "James, LeBron", "questionable", player_id=LEBRON)
    add_injury_row(paths, early, GAME, LAKERS, "Reaves, Austin", "out", player_id=AUSTIN)
    add_injury_row(paths, late, GAME, LAKERS, "Reaves, Austin", "out", player_id=AUSTIN)
    built = built_at_each_cutoff(paths)
    # LeBron went from questionable to not listed, having played his last game through a listing.
    assert built["over_6h", "questionable", "injury", 0, 1, 0, None] == 1
    assert built["1h_to_6h", "not_listed", None, 0, 1, 0, None] == 1
    assert sum(built.values()) == 18
    assert counted_a_week_later(paths) == built


def test_a_past_second_night_is_read_for_the_fit_exactly_as_it_was_built_on_its_day(paths: Paths) -> None:
    # The Lakers and the Nuggets played each other the night before as well. LeBron played 40
    # minutes of it and Austin 26, and Rui sat by the coach's decision, so has no usual minutes.
    add_game(paths, "0022500600", date(2026, 1, 19), NUGGETS, LAKERS)
    for player, seconds in ((LEBRON, 2400), (AUSTIN, 1560), (NIKOLA, 1800), (JAMAL, 1800), (AARON, 1800)):
        add_player_game(paths, "0022500600", player, LAKERS if player < 20 else NUGGETS, seconds=seconds)
    add_player_game(paths, "0022500600", RUI, LAKERS, status="dnp_coach", reason="DNP - Coach's Decision")
    # By the morning Denver has filed, with Nikola questionable, and the Lakers haven't.
    printed = eastern(GAME_DAY, 9, 30)
    add_injury_row(paths, printed, GAME, LAKERS, "NOT YET SUBMITTED", "not_submitted", reason_category=None)
    add_injury_row(paths, printed, GAME, NUGGETS, "Jokic, Nikola", "questionable", player_id=NIKOLA)
    built = built_at_each_cutoff(paths)
    assert built["over_6h", "not_submitted", None, 0, 0, 1, "32_or_more"] == 1
    assert built["over_6h", "not_submitted", None, 0, 0, 1, "24_to_31"] == 1
    assert built["over_6h", "not_submitted", None, 0, 0, 1, None] == 1
    assert built["over_6h", "questionable", "injury", 0, 0, 1, "24_to_31"] == 1
    assert sum(built.values()) == 18
    assert counted_a_week_later(paths) == built


# A2: what the regression adds to a status's rate.


def test_with_every_group_of_terms_left_out_the_chance_is_the_statuss_rate(paths: Paths) -> None:
    last_week(paths)
    add_injury_row(paths, eastern(GAME_DAY, 16, 30), GAME, LAKERS, "James, LeBron", "out", player_id=LEBRON)
    assert chances(build(paths))[LEBRON] == round(EXPECTED["out"], 6)
    # A group in use moves it.
    assert chances(build(paths, use_hours=1.0))[LEBRON] != round(EXPECTED["out"], 6)


def test_a_player_has_the_terms_of_his_status_for_the_groups_in_use() -> None:
    standing = availability.Standing("questionable", "illness", games_missed=4, played_through=True)
    everything = dict.fromkeys(availability.SWITCHES, True)
    assert standing.terms("over_6h", everything) == [
        ("status", "questionable"),
        ("reason", "questionable", "illness"),
        ("ahead", "questionable", "over_6h"),
        ("missed", "questionable", "3_to_9"),
        ("played_through", "questionable"),
    ]
    assert standing.terms("over_6h", dict.fromkeys(everything, False)) == []
    assert standing.terms("over_6h", everything | {availability.HISTORY: False}) == [
        ("status", "questionable"),
        ("reason", "questionable", "illness"),
        ("ahead", "questionable", "over_6h"),
    ]
    # A player who isn't listed has no reason, one who has missed no game has no term for it, and a
    # game with no tip time has none for the wait. He still has the term every player of his status has.
    assert availability.Standing("not_listed").terms(None, everything) == [("status", "not_listed")]
    # On a second night he has a term for it, and one for the band of his usual minutes if he is in one.
    rested = availability.Standing("not_submitted", second_night=True, minutes="32_or_more")
    assert rested.terms(None, everything) == [
        ("status", "not_submitted"),
        ("second_night", "not_submitted"),
        ("second_night_minutes", "not_submitted", "32_or_more"),
    ]
    assert availability.Standing("no_report", second_night=True).terms(None, everything)[1:] == [
        ("second_night", "no_report")
    ]
    assert rested.terms(None, everything | {availability.REST: False}) == [("status", "not_submitted")]
    # A team's and a player's own adjustments are no terms of the regression.
    only_own = dict.fromkeys(everything, False) | {availability.TEAM: True, availability.PLAYER: True}
    assert rested.terms(None, only_own) == []


def test_the_bands_of_the_wait_and_of_the_games_missed() -> None:
    tip = eastern(GAME_DAY, 19, 30)
    assert availability.ahead_of(eastern(GAME_DAY, 10), tip) == "over_6h"
    assert availability.ahead_of(eastern(GAME_DAY, 13, 30), tip) == "over_6h"
    assert availability.ahead_of(eastern(GAME_DAY, 13, 31), tip) == "1h_to_6h"
    assert availability.ahead_of(eastern(GAME_DAY, 18, 30), tip) == "1h_to_6h"
    assert availability.ahead_of(eastern(GAME_DAY, 19, 15), tip) == "within_1h"
    assert availability.ahead_of(eastern(GAME_DAY, 10), None) is None
    assert [availability.missed_band(games) for games in (0, 1, 2, 3, 9, 10, 40)] == [
        None, "1_to_2", "1_to_2", "3_to_9", "3_to_9", "10_or_more", "10_or_more",
    ]  # fmt: skip
    assert [availability.minutes_band(minutes) for minutes in (None, 0.0, 23.9, 24.0, 31.9, 32.0, 41.0)] == [
        None, None, None, "24_to_31", "24_to_31", "32_or_more", "32_or_more",
    ]  # fmt: skip


def test_with_hardly_a_pull_a_statuss_chance_at_each_wait_is_its_own_rate(paths: Paths) -> None:
    # Five games before the Monday. In each LeBron was questionable in the morning. In the first he
    # was ruled out by the afternoon and sat, in the second he was cleared and played, and in the
    # other three he stayed questionable and played twice.
    plays = {"0022500540": "X", "0022500550": "P", "0022500560": "P", "0022500570": "X", "0022500580": "P"}
    later = {"0022500540": "out", "0022500550": "available"}
    for game_id, day in EARLIER.items():
        add_game(paths, game_id, date(2026, 1, day), LAKERS, NUGGETS)
        box(paths, game_id, {} if plays[game_id] == "P" else {LEBRON: ("inactive", None)})
        for hour, status in ((9, "questionable"), (16, later.get(game_id, "questionable"))):
            add_injury_row(
                paths, eastern(date(2026, 1, day), hour, 30), game_id, LAKERS, "James, LeBron", status,
                player_id=LEBRON,
            )  # fmt: skip
    for hour in (9, 16):
        printed = eastern(GAME_DAY, hour, 30)
        add_injury_row(paths, printed, GAME, LAKERS, "James, LeBron", "questionable", player_id=LEBRON)
    # In the morning 3 of the 5 questionable played. In the afternoon and before the tip, 2 of 3.
    hardly = 1e-6
    assert chances(build(paths, MORNING, k=hardly, use_hours=1.0))[LEBRON] == pytest.approx(3 / 5, abs=1e-5)
    assert chances(build(paths, AFTERNOON, k=hardly, use_hours=1.0))[LEBRON] == pytest.approx(2 / 3, abs=1e-5)
    # Without the wait, it is 7 of the 11 at any hour.
    assert chances(build(paths, MORNING, k=hardly))[LEBRON] == pytest.approx(7 / 11, abs=1e-5)
    # With the registry's pull, each lands between its own rate and the status's.
    morning = chances(build(paths, MORNING, k=2.0, use_hours=1.0))[LEBRON]
    by_status = chances(build(paths, MORNING, k=2.0))[LEBRON]
    assert morning is not None and by_status is not None and 3 / 5 < morning < by_status


# A4, and what a team, a player and a second night add.


def test_rest_on_back_to_backs_gives_the_second_night_and_each_players_usual_minutes(paths: Paths) -> None:
    # The Lakers played Denver on Friday and at Boston last night, so tonight is their second night
    # and not Denver's.
    add_game(paths, "0022500580", date(2026, 1, 16), LAKERS, NUGGETS)
    add_player_game(paths, "0022500580", LEBRON, LAKERS, seconds=1200)
    add_player_game(paths, "0022500580", AUSTIN, LAKERS, seconds=1800)
    add_player_game(paths, "0022500580", RUI, LAKERS, status="dnp_coach", reason="DNP - Coach's Decision")
    add_player_game(paths, "0022500580", NIKOLA, NUGGETS, seconds=2100)
    add_game(paths, "0022500600", date(2026, 1, 19), LAKERS, CELTICS)
    add_player_game(paths, "0022500600", LEBRON, LAKERS, seconds=2400)
    add_player_game(paths, "0022500600", AUSTIN, LAKERS, status="inactive")
    # A preseason game isn't one of the season's.
    add_game(paths, "0012500010", date(2025, 10, 10), LAKERS, NUGGETS, season_type="preseason")
    add_player_game(paths, "0012500010", RUI, LAKERS, seconds=600)
    context = build(paths)
    assert {value.team_id: value.number for value in context.of("A4") if value.name == "second_night"} == {
        LAKERS: 1.0,
        NUGGETS: 0.0,
    }
    usual = {value.player_id: value.number for value in context.of("A4") if value.name == "usual_minutes"}
    # LeBron averaged 20 and 40 minutes. Austin's is of the one game he played, and Rui has played none.
    assert usual == {LEBRON: 30.0, AUSTIN: 30.0, RUI: None, NIKOLA: 35.0, JAMAL: None, AARON: None}
    # Last night's game is known the morning after, and not the night it was played.
    before = build(paths, eastern(date(2026, 1, 20), 5))
    assert before.number("A4", "usual_minutes", team_id=LAKERS, player_id=LEBRON) == 20.0


def listed_every_night(paths: Paths) -> float:
    """Five games before the Monday. Each morning's report had LeBron and Nikola as questionable.
    LeBron played all five and Nikola none. Nobody else was listed, and they all played.

    At the three cutoffs of each game that is 30 questionable players, of whom 15 were available,
    and 60 not listed, who all were. It gives the rate for a questionable player with a k of 4.
    """
    with batch(paths):
        for game_id, day in EARLIER.items():
            add_game(paths, game_id, date(2026, 1, day), LAKERS, NUGGETS)
            box(paths, game_id, {NIKOLA: ("inactive", None)})
            printed = eastern(date(2026, 1, day), 9, 30)
            add_injury_row(paths, printed, game_id, LAKERS, "James, LeBron", "questionable", player_id=LEBRON)
            add_injury_row(
                paths, printed, game_id, NUGGETS, "Jokic, Nikola", "questionable", player_id=NIKOLA
            )
        return round((15 + K * 75 / 90) / (30 + K), 6)


def questionable_tonight(paths: Paths, *players: tuple[int, int, str]) -> None:
    with batch(paths):
        for team, player, name in players:
            add_injury_row(
                paths, eastern(GAME_DAY, 9, 30), GAME, team, name, "questionable", player_id=player
            )


def test_a_team_whose_listed_players_play_lifts_every_player_it_lists(paths: Paths) -> None:
    rate = listed_every_night(paths)
    # Tonight each team lists a player it hasn't listed before.
    questionable_tonight(paths, (LAKERS, AUSTIN, "Reaves, Austin"), (NUGGETS, JAMAL, "Murray, Jamal"))
    by_status = chances(build(paths))
    assert by_status[AUSTIN] == by_status[JAMAL] == rate
    # The Lakers' 15 listed all played and Denver's 15 all sat, each from the status's rate.
    start = fits.log_odds(rate)
    teams = fits.own_effects([LAKERS, NUGGETS], [15, 0], [15, 15], [start, start], K)
    with_team = chances(build(paths, use_team=1.0))
    assert with_team[AUSTIN] == pytest.approx(fits.chance_of(start + teams[LAKERS]), abs=2e-6)
    assert with_team[JAMAL] == pytest.approx(fits.chance_of(start + teams[NUGGETS]), abs=2e-6)
    assert with_team[JAMAL] < rate < with_team[AUSTIN]  # type: ignore[operator]
    # A team's adjustment is for its listings in doubt, and a player it doesn't list keeps his rate.
    assert with_team[RUI] == by_status[RUI] and with_team[AARON] == by_status[AARON]
    # A player's own adjustment doesn't move one who was never listed before.
    assert chances(build(paths, use_player=1.0))[AUSTIN] == rate


def test_a_player_who_is_listed_every_night_and_plays_is_lifted_above_his_teammates(paths: Paths) -> None:
    rate = listed_every_night(paths)
    questionable_tonight(
        paths,
        (LAKERS, LEBRON, "James, LeBron"),
        (LAKERS, AUSTIN, "Reaves, Austin"),
        (NUGGETS, NIKOLA, "Jokic, Nikola"),
    )
    start = fits.log_odds(rate)
    own = fits.own_effects([LEBRON, NIKOLA], [15, 0], [15, 15], [start, start], K)
    with_player = chances(build(paths, use_player=1.0))
    assert with_player[LEBRON] == pytest.approx(fits.chance_of(start + own[LEBRON]), abs=2e-6)
    assert with_player[NIKOLA] == pytest.approx(fits.chance_of(start + own[NIKOLA]), abs=2e-6)
    assert with_player[NIKOLA] < rate == with_player[AUSTIN] < with_player[LEBRON]  # type: ignore[operator]
    # With both in use a player's adjustment is fitted on top of his team's, so it is what the team's
    # leaves to explain: less than it was alone, and LeBron is still above his teammate.
    teams = fits.own_effects([LAKERS, NUGGETS], [15, 0], [15, 15], [start, start], K)
    left = fits.own_effects(
        [LEBRON, NIKOLA], [15, 0], [15, 15], [start + teams[LAKERS], start + teams[NUGGETS]], K
    )
    assert 0 < left[LEBRON] < own[LEBRON]
    both = chances(build(paths, use_team=1.0, use_player=1.0))
    assert both[LEBRON] == pytest.approx(fits.chance_of(start + teams[LAKERS] + left[LEBRON]), abs=2e-6)
    assert both[AUSTIN] == pytest.approx(fits.chance_of(start + teams[LAKERS]), abs=2e-6)
    assert both[AUSTIN] < both[LEBRON]  # type: ignore[operator]


def rested_on_second_nights(paths: Paths, *, tonight: bool = True) -> None:
    """Three pairs of games on nights in a row before the Monday, with no report printed for any.
    LeBron sat out the second night of each pair, and everybody else played all six.

    At the three cutoffs of each game that is 108 players with no report, of whom 99 were
    available: all 54 on the first nights, and 45 of the 54 on the second. With ``tonight`` the two
    teams also played last night, so tonight is a second night for both.
    """
    with batch(paths):
        days = {"0022500540": 8, "0022500541": 9, "0022500560": 12, "0022500561": 13, "0022500580": 16}
        for game_id, day in (days | {"0022500581": 17}).items():
            add_game(paths, game_id, date(2026, 1, day), LAKERS, NUGGETS)
            box(paths, game_id, {LEBRON: ("inactive", None)} if day in (9, 13, 17) else {})
        if tonight:
            add_game(paths, "0022500600", date(2026, 1, 19), NUGGETS, LAKERS)
            box(paths, "0022500600", {})


def test_a_player_who_sits_out_second_nights_is_less_likely_to_play_one_before_his_team_files(
    paths: Paths,
) -> None:
    rested_on_second_nights(paths)
    by_status = chances(build(paths))
    assert by_status[LEBRON] == by_status[AUSTIN] == round(99 / 108, 6)
    # With hardly a pull, each player's chance on a second night is his own rate on them.
    hardly = 1e-6
    rested = chances(build(paths, k=hardly, use_rest=1.0))
    assert rested[LEBRON] == pytest.approx(0.0, abs=1e-5) and rested[AUSTIN] == pytest.approx(1.0, abs=1e-5)
    # With the pull, LeBron is below the rate and his teammate above it.
    pulled = chances(build(paths, use_rest=1.0))
    assert pulled[LEBRON] < round(99 / 108, 6) < pulled[AUSTIN]  # type: ignore[operator]
    # Once his team has filed and left him off, his own second nights no longer count against him.
    add_injury_row(paths, eastern(GAME_DAY, 16, 30), GAME, NUGGETS, "Jokic, Nikola", "out", player_id=NIKOLA)
    filed = chances(build(paths, use_rest=1.0))
    assert statuses(build(paths))[LEBRON] == "not_listed" and filed[LEBRON] == filed[AUSTIN]


def test_rest_moves_nobody_on_a_night_that_isnt_a_second_night(paths: Paths) -> None:
    rested_on_second_nights(paths, tonight=False)
    rested = chances(build(paths, k=1e-6, use_rest=1.0))
    # On the first nights all 54 played, and that is the chance of each of them tonight.
    assert rested[LEBRON] == rested[AUSTIN] == pytest.approx(1.0, abs=1e-5)


def test_availability_with_every_group_in_use_reads_nothing_from_after_the_cutoff(paths: Paths) -> None:
    history(paths, "PXPXP", {"0022500570": "out", "0022500580": "probable"})
    add_injury_row(paths, eastern(GAME_DAY, 16, 30), GAME, LAKERS, "James, LeBron", "out", player_id=LEBRON)
    add_injury_row(
        paths, eastern(GAME_DAY, 18, 30), GAME, LAKERS, "James, LeBron", "available", player_id=LEBRON
    )
    finish_game(paths, GAME)
    box(paths, GAME, {AUSTIN: ("inactive", None)})
    add_game(paths, "0022500630", date(2026, 1, 22), NUGGETS, LAKERS)
    box(paths, "0022500630", {RUI: ("inactive", None)})
    found = check(paths, read_registry(repo_registry()), AFTERNOON)
    assert found.leaks == ()
    assert found.forgot("core.games") == 2 and found.forgot("core.player_games") > 0
    assert found.forgot("pregame.injury_reports") == 1


# A5: the posted lineup.

PRE_TIP = runs.cutoff_of(runs.PRE_TIP, GAME_DAY, eastern(GAME_DAY, 19, 30))


def posted(context: Context, name: str) -> dict[int | None, float | None]:
    return {value.player_id: value.number for value in context.of("A5") if value.name == name}


def fives(context: Context) -> dict[int | None, str | None]:
    return {value.team_id: value.text for value in context.of("A5") if value.name == "five"}


def post(
    paths: Paths,
    at: datetime,
    team: int,
    kind: str,
    five: tuple[int, ...],
    listed: dict[int, bool] | None = None,
) -> None:
    """One version of a team's entry in the lineups file: its five, and its active list where it has
    one. A confirmed starter is active, and an expected one is whatever the list says of him."""
    with batch(paths):
        listed = listed or {}
        for player in sorted(set(five) | set(listed)):
            active = listed.get(player, True if kind == CONFIRMED and player in five else None)
            add_lineup_row(paths, at, GAME, team, player, kind, starter=player in five, active=active)


def test_a_team_that_has_posted_nothing_has_no_lineup(paths: Paths) -> None:
    context = build(paths, PRE_TIP)
    assert [value.name for value in context.of("A5")] == ["active_chance"]
    assert fives(context) == {} and posted(context, "active") == {}


def test_an_expected_five_is_given_and_isnt_a_confirmed_one(paths: Paths) -> None:
    post(paths, eastern(GAME_DAY, 9), LAKERS, availability.EXPECTED, (LEBRON, AUSTIN))
    context = build(paths, MORNING)
    assert fives(context) == {LAKERS: availability.EXPECTED}
    assert posted(context, "expected_starter") == {LEBRON: 1.0, AUSTIN: 1.0}
    assert posted(context, "starter") == {} and posted(context, "active") == {}


def test_the_active_list_says_who_is_in_and_out_while_the_five_is_still_expected(paths: Paths) -> None:
    post(paths, eastern(GAME_DAY, 9), LAKERS, availability.EXPECTED, (LEBRON, AUSTIN))
    # At 6:40 PM the list comes: the expected starter Austin is out, and Rui is in.
    listed = {LEBRON: True, AUSTIN: False, RUI: True}
    post(paths, eastern(GAME_DAY, 18, 40), LAKERS, availability.EXPECTED, (LEBRON, AUSTIN), listed)
    context = build(paths, PRE_TIP)
    assert fives(context) == {LAKERS: availability.EXPECTED}
    assert posted(context, "active") == {LEBRON: 1.0, AUSTIN: 0.0, RUI: 1.0}
    assert posted(context, "expected_starter") == {LEBRON: 1.0, AUSTIN: 1.0}
    # The afternoon run came before the list.
    assert posted(build(paths, AFTERNOON), "active") == {}


def test_a_confirmed_five_names_its_starters_and_the_others_it_lists(paths: Paths) -> None:
    post(paths, eastern(GAME_DAY, 9), LAKERS, availability.EXPECTED, (LEBRON, AUSTIN))
    listed = {AUSTIN: False, RUI: True}
    post(paths, eastern(GAME_DAY, 19, 8), LAKERS, CONFIRMED, (LEBRON, RUI), listed)
    # Denver's list is up, and its five isn't confirmed yet.
    post(
        paths,
        eastern(GAME_DAY, 18, 40),
        NUGGETS,
        availability.EXPECTED,
        (NIKOLA,),
        {NIKOLA: True, JAMAL: False},
    )
    context = build(paths, PRE_TIP)
    assert fives(context) == {LAKERS: CONFIRMED, NUGGETS: availability.EXPECTED}
    assert posted(context, "starter") == {LEBRON: 1.0, AUSTIN: 0.0, RUI: 1.0}
    assert posted(context, "expected_starter") == {NIKOLA: 1.0}
    assert posted(context, "active") == {LEBRON: 1.0, AUSTIN: 0.0, RUI: 1.0, NIKOLA: 1.0, JAMAL: 0.0}


def test_a_version_posted_after_the_cutoff_or_the_box_scores_lineup_isnt_read(paths: Paths) -> None:
    post(paths, eastern(GAME_DAY, 9), LAKERS, availability.EXPECTED, (LEBRON, AUSTIN))
    # The five is confirmed a second after the pre-tip cutoff.
    post(paths, eastern(GAME_DAY, 19, 15, 1), LAKERS, CONFIRMED, (LEBRON, RUI))
    assert fives(build(paths, PRE_TIP)) == {LAKERS: availability.EXPECTED}
    # The lineup a game was played with is the box score's and is known from the tip. Were one dated
    # earlier, it still wouldn't be read as something the team posted.
    add_lineup_row(paths, eastern(GAME_DAY, 19, 20), GAME, LAKERS, AUSTIN, "actual", active=True)
    late = build(paths, eastern(GAME_DAY, 19, 29))
    assert fives(late) == {LAKERS: CONFIRMED}
    assert posted(late, "starter") == {LEBRON: 1.0, RUI: 1.0}


def test_an_entry_that_names_no_five_gives_its_active_list_alone(paths: Paths) -> None:
    add_lineup_row(paths, eastern(GAME_DAY, 19), GAME, LAKERS, LEBRON, CONFIRMED, starter=None, active=True)
    add_lineup_row(paths, eastern(GAME_DAY, 19), GAME, LAKERS, AUSTIN, CONFIRMED, starter=None, active=False)
    context = build(paths, PRE_TIP)
    assert fives(context) == {} and posted(context, "starter") == {}
    assert posted(context, "active") == {LEBRON: 1.0, AUSTIN: 0.0}


def test_an_active_players_chance_is_how_often_players_who_dressed_were_available(paths: Paths) -> None:
    assert build(paths).number("A5", "active_chance") is None
    last_week(paths)
    # Of the 12 lines of last week's two games, 3 were of inactive players. The 9 who dressed all
    # played or sat by the coach's decision.
    [chance] = [value for value in build(paths).of("A5") if value.name == "active_chance"]
    assert (chance.number, chance.sample) == (1.0, 9)
    # In a third game one player dressed and sat hurt, one sat with no reason given, and one wasn't
    # with the team: 5 more dressed, and 4 of them were available.
    add_game(paths, "0022500590", date(2026, 1, 17), LAKERS, NUGGETS)
    box(
        paths,
        "0022500590",
        {
            LEBRON: ("dnp_coach", "DNP - Injury/Illness - Left Ankle; Sprain"),
            RUI: ("dnp_coach", None),
            NIKOLA: ("not_with_team", "NWT - Personal Reasons"),
        },
    )
    [chance] = [value for value in build(paths).of("A5") if value.name == "active_chance"]
    assert (chance.number, chance.sample) == (round(13 / 14, 6), 14)
    # A game of the Monday the fit is as of changes nothing on the Tuesday.
    add_game(paths, "0022500610", date(2026, 1, 19), NUGGETS, LAKERS)
    box(paths, "0022500610", dict.fromkeys(ROSTER[LAKERS], ("dnp_coach", "DNP - Injury/Illness")))
    assert build(paths).number("A5", "active_chance") == round(13 / 14, 6)


def test_the_posted_lineup_reads_nothing_from_after_the_cutoff(paths: Paths) -> None:
    last_week(paths)
    post(paths, eastern(GAME_DAY, 9), LAKERS, availability.EXPECTED, (LEBRON, AUSTIN))
    post(paths, eastern(GAME_DAY, 19, 8), LAKERS, CONFIRMED, (LEBRON, RUI), {AUSTIN: False})
    post(paths, eastern(GAME_DAY, 19, 20), LAKERS, CONFIRMED, (LEBRON, AUSTIN), {RUI: False})
    found = check(paths, read_registry(registry()), PRE_TIP)
    assert found.leaks == () and found.forgot("pregame.lineups") > 0
    assert posted(build(paths, PRE_TIP), "starter") == {LEBRON: 1.0, AUSTIN: 0.0, RUI: 1.0}


# A6: manual availability.

TIP = eastern(GAME_DAY, 19, 30)


def overrides(context: Context) -> dict[int | None, tuple[str, float | None]]:
    return {value.player_id: (value.name, value.number) for value in context.of("A6")}


def test_an_override_in_force_gives_the_chance_the_user_entered(paths: Paths) -> None:
    assert overrides(build(paths)) == {}
    add_override(paths, eastern(GAME_DAY, 16), LEBRON, 0.0, game_id=GAME, expires_at=TIP)
    context = build(paths)
    assert overrides(context) == {LEBRON: ("chance", 0.0)}
    [value] = context.of("A6")
    assert value.team_id == LAKERS
    # The morning run came before it was entered.
    assert overrides(build(paths, MORNING)) == {}


def test_a_context_without_its_overrides_is_the_one_there_would_have_been_with_none_entered(
    paths: Paths,
) -> None:
    before = build(paths)
    add_override(paths, eastern(GAME_DAY, 16), LEBRON, 0.0, game_id=GAME, expires_at=TIP)
    add_override(paths, eastern(GAME_DAY, 16), RUI, 24.0, game_id=GAME, expires_at=TIP, kind="minutes_cap")
    entered = build(paths)
    assert entered != before and {value.player_id for value in entered.of("A6")} == {LEBRON}
    assert {value.player_id for value in entered.of("B12")} == {RUI}
    # The same feature set, values and tables, and so the same name.
    without = entered.without_overrides()
    assert without == before and without.hash == before.hash
    assert before.without_overrides() == before


def test_a_what_if_run_reads_its_own_drafts_beside_what_was_saved_by_its_cutoff(paths: Paths) -> None:
    add_override(paths, eastern(GAME_DAY, 16), LEBRON, 0.0, game_id=GAME, expires_at=TIP)
    add_override(paths, eastern(GAME_DAY, 16), RUI, 24.0, game_id=GAME, expires_at=TIP, kind="minutes_cap")
    base = build(paths)
    # Entered after the cutoff: two drafts to try, one of them of a player who has a saved word already,
    # a draft of another what-if run, one that was dropped, and an override the run came too early for.
    later = eastern(GAME_DAY, 18)
    tried = [
        add_override(paths, later, LEBRON, 0.6, game_id=GAME, expires_at=TIP, draft=True),
        add_override(
            paths, later, AUSTIN, 30.0, game_id=GAME, expires_at=TIP, kind="minutes_cap", draft=True
        ),
    ]
    add_override(paths, later, NIKOLA, 0.0, game_id=GAME, expires_at=TIP, draft=True)
    dropped = add_override(
        paths, later, NIKOLA, 0.1, game_id=GAME, expires_at=TIP, draft=True, withdrawn_at=later
    )
    add_override(paths, later, NIKOLA, 0.2, game_id=GAME, expires_at=TIP)

    with visit(paths) as db:
        context = with_drafts(db, read_registry(registry(K)), base, [*tried, dropped])

    assert overrides(base) == {LEBRON: ("chance", 0.0)}
    assert overrides(context) == {LEBRON: ("chance", 0.6)}
    assert {value.player_id: value.number for value in context.of("B12")} == {RUI: 24.0, AUSTIN: 30.0}
    # Nothing else has changed, and no other reader sees a draft, before or after.
    assert context.without_overrides() == base.without_overrides()
    assert build(paths) == base


def test_an_override_that_was_withdrawn_or_is_a_draft_or_of_another_kind_gives_nothing(paths: Paths) -> None:
    entered = eastern(GAME_DAY, 16)
    add_override(
        paths, entered, LEBRON, 0.0, game_id=GAME, expires_at=TIP, withdrawn_at=eastern(GAME_DAY, 16, 30)
    )
    add_override(paths, entered, AUSTIN, 0.0, game_id=GAME, expires_at=TIP, draft=True)
    add_override(paths, entered, RUI, 24.0, game_id=GAME, expires_at=TIP, kind="minutes_cap")
    # One for a player who is on neither roster, and one for another game.
    add_override(paths, entered, 99, 0.0, game_id=GAME, expires_at=TIP)
    add_override(paths, entered, NIKOLA, 0.0, game_id="0022500630", expires_at=TIP)
    assert overrides(build(paths)) == {}
    # A run from before the withdrawal still applies the first.
    assert overrides(build(paths, eastern(GAME_DAY, 16, 15))) == {LEBRON: ("chance", 0.0)}


def test_an_override_for_every_game_applies_until_it_expires_and_one_for_the_game_outranks_it(
    paths: Paths,
) -> None:
    entered = eastern(date(2026, 1, 18), 12)
    # LeBron is out for the week, and Austin until this afternoon, which is before the tip.
    add_override(paths, entered, LEBRON, 0.0, expires_at=eastern(date(2026, 1, 25), 12))
    add_override(paths, entered, AUSTIN, 0.0, expires_at=eastern(GAME_DAY, 18))
    assert overrides(build(paths)) == {LEBRON: ("chance", 0.0)}
    # Then word comes that LeBron will try to play tonight.
    add_override(paths, eastern(GAME_DAY, 15), LEBRON, 0.6, game_id=GAME, expires_at=TIP)
    assert overrides(build(paths)) == {LEBRON: ("chance", 0.6)}
    # A later entry for every game doesn't outrank the one for tonight.
    add_override(paths, eastern(GAME_DAY, 16), LEBRON, 0.1, expires_at=eastern(date(2026, 1, 25), 12))
    assert overrides(build(paths)) == {LEBRON: ("chance", 0.6)}


def test_of_two_overrides_alike_the_later_entry_stands(paths: Paths) -> None:
    add_override(paths, eastern(GAME_DAY, 15), LEBRON, 0.2, game_id=GAME, expires_at=TIP)
    add_override(paths, eastern(GAME_DAY, 16), LEBRON, 0.8, game_id=GAME, expires_at=TIP)
    assert overrides(build(paths)) == {LEBRON: ("chance", 0.8)}
    assert overrides(build(paths, eastern(GAME_DAY, 15, 30))) == {LEBRON: ("chance", 0.2)}


def test_a_posted_lineup_that_changes_its_word_after_the_entry_overtakes_the_override(paths: Paths) -> None:
    post(paths, eastern(GAME_DAY, 9), LAKERS, availability.EXPECTED, (LEBRON, AUSTIN))
    # At 4 PM the user has LeBron at 0.7 and Rui out. At 6:40 PM the list has LeBron out and Rui in.
    add_override(paths, eastern(GAME_DAY, 16), LEBRON, 0.7, game_id=GAME, expires_at=TIP)
    add_override(paths, eastern(GAME_DAY, 16), RUI, 0.0, game_id=GAME, expires_at=TIP)
    assert overrides(build(paths)) == {LEBRON: ("chance", 0.7), RUI: ("chance", 0.0)}
    listed = {LEBRON: False, AUSTIN: True, RUI: True}
    post(paths, eastern(GAME_DAY, 18, 40), LAKERS, availability.EXPECTED, (LEBRON, AUSTIN), listed)
    assert overrides(build(paths, PRE_TIP)) == {LEBRON: ("overtaken", 1.0), RUI: ("overtaken", 1.0)}


def test_an_override_entered_after_the_lineup_said_its_word_stands(paths: Paths) -> None:
    listed = {LEBRON: True, AUSTIN: True, RUI: True}
    post(paths, eastern(GAME_DAY, 18, 40), LAKERS, availability.EXPECTED, (LEBRON, AUSTIN), listed)
    # At 6:50 PM Rui is hurt in warmups. He is still on the list as active.
    add_override(paths, eastern(GAME_DAY, 18, 50), RUI, 0.0, game_id=GAME, expires_at=TIP)
    add_override(paths, eastern(GAME_DAY, 18, 50), LEBRON, 0.0, game_id=GAME, expires_at=TIP)
    assert overrides(build(paths, PRE_TIP)) == {LEBRON: ("chance", 0.0), RUI: ("chance", 0.0)}
    # At 7:08 PM the five is confirmed with LeBron in it. The list says of Rui what it said before.
    post(paths, eastern(GAME_DAY, 19, 8), LAKERS, CONFIRMED, (LEBRON, AUSTIN), listed)
    assert overrides(build(paths, PRE_TIP)) == {LEBRON: ("overtaken", 1.0), RUI: ("chance", 0.0)}


def starts(context: Context) -> dict[int | None, tuple[str, float | None]]:
    return {one.player_id: (one.name, one.number) for one in context.of("A6") if "starts" in one.name}


def test_who_the_user_has_starting_is_given_until_the_team_confirms_its_five(paths: Paths) -> None:
    before = build(paths, PRE_TIP)
    post(paths, eastern(GAME_DAY, 9), LAKERS, availability.EXPECTED, (LEBRON, AUSTIN))
    expected = build(paths, PRE_TIP)
    entered = eastern(GAME_DAY, 16)
    add_override(paths, entered, RUI, 1.0, game_id=GAME, expires_at=TIP, kind="starter")
    add_override(paths, entered, LEBRON, 0.0, game_id=GAME, expires_at=TIP, kind="starter")
    add_override(paths, entered, NIKOLA, 1.0, game_id=GAME, expires_at=TIP, kind="starter")
    # He may start and still be a doubt to play: each is an entry of its own.
    add_override(paths, entered, RUI, 0.5, game_id=GAME, expires_at=TIP)
    context = build(paths, PRE_TIP)
    assert starts(context) == {RUI: ("starts", 1.0), LEBRON: ("starts", 0.0), NIKOLA: ("starts", 1.0)}
    assert context.number("A6", "chance", team_id=LAKERS, player_id=RUI) == 0.5
    assert context.without_overrides() == expected != before
    # The Lakers confirm a five with neither change in it. The Nuggets haven't confirmed theirs.
    post(paths, eastern(GAME_DAY, 19, 8), LAKERS, CONFIRMED, (LEBRON, AUSTIN))
    late = build(paths, PRE_TIP)
    gone = ("starts_overtaken", 1.0)
    assert starts(late) == {RUI: gone, LEBRON: gone, NIKOLA: ("starts", 1.0)}
    # The user has seen it and says all the same that Rui starts.
    add_override(paths, eastern(GAME_DAY, 19, 10), RUI, 1.0, game_id=GAME, expires_at=TIP, kind="starter")
    assert starts(build(paths, PRE_TIP)) == {RUI: ("starts", 1.0), LEBRON: gone, NIKOLA: ("starts", 1.0)}


def test_manual_availability_reads_nothing_from_after_the_cutoff(paths: Paths) -> None:
    last_week(paths)
    add_override(paths, eastern(GAME_DAY, 15), LEBRON, 0.2, game_id=GAME, expires_at=TIP)
    # After the cutoff it is withdrawn, another is entered, and the lineup is posted.
    add_override(
        paths,
        eastern(GAME_DAY, 15),
        AUSTIN,
        0.0,
        game_id=GAME,
        expires_at=TIP,
        withdrawn_at=eastern(GAME_DAY, 18),
    )
    add_override(paths, eastern(GAME_DAY, 18), LEBRON, 0.9, game_id=GAME, expires_at=TIP)
    post(paths, eastern(GAME_DAY, 18, 40), LAKERS, availability.EXPECTED, (LEBRON,), {LEBRON: False})
    found = check(paths, read_registry(registry()), AFTERNOON)
    assert found.leaks == ()
    assert found.forgot("model.overrides") > 0 and found.forgot("pregame.lineups") > 0
    assert overrides(build(paths)) == {LEBRON: ("chance", 0.2), AUSTIN: ("chance", 0.0)}
