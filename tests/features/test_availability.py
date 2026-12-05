"""Availability: injury status (A1), and the chance of playing as the league's rate by status (A2).

The rates are counted from two made-up past games whose reports and box scores are planted by hand,
so each count is one a person can add up.
"""

from collections import Counter
from datetime import date, datetime
from pathlib import Path

import pytest

from swish.common import FeaturesSettings, Paths, runs
from swish.db import visit
from swish.features import Context, availability, build_context, queries, read_registry
from swish.features.availability import STATUSES
from swish.features.known import Known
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


# The regression's three groups of terms, all left out: the chance is then the status's rate alone.
BY_STATUS = {"use_reason": 0.0, "use_hours": 0.0, "use_history": 0.0}


def registry(k: float = K, **uses: float) -> FeaturesSettings:
    return settings(A2={"k": k} | BY_STATUS | uses)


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


# A1: what a player did in the games before.

# The Lakers' games of the week before, oldest first, by the day of January 2026 each was played on.
EARLIER = {"0022500540": 8, "0022500550": 10, "0022500560": 12, "0022500570": 14, "0022500580": 16}


def history(paths: Paths, lebron: str, final: dict[str, str] | None = None) -> None:
    """Five Lakers games before tonight's. ``lebron`` says what LeBron did in each, oldest first: P
    played, C sat by the coach's decision, and X was inactive. ``final`` gives the status the report
    had him at an hour before a game's tip, for the games it listed him."""
    for (game_id, day), did in zip(EARLIER.items(), lebron, strict=True):
        add_game(paths, game_id, date(2026, 1, day), LAKERS, NUGGETS)
        sat = {"P": ("played", None), "C": ("dnp_coach", "DNP - Coach's Decision"), "X": ("inactive", None)}
        box(paths, game_id, {LEBRON: sat[did]})
        if final and game_id in final:
            add_injury_row(
                paths, eastern(date(2026, 1, day), 18, 30), game_id, LAKERS, "James, LeBron", final[game_id],
                player_id=LEBRON,
            )  # fmt: skip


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


Group = tuple[str, str, str | None, int, int]


def groups_built(context: Context, band: str) -> list[Group]:
    """The group each rostered player falls in by what A1 gave of him: the wait, his status, his
    reason's category, the games he has missed and whether he played through a listing."""
    found: dict[int, dict[str, str | float | None]] = {}
    for value in context.of("A1"):
        if value.player_id is not None:
            found.setdefault(value.player_id, {})[value.name] = value.text or value.number
    groups: list[Group] = []
    for said in found.values():
        status, reason = said["status"], said.get("reason_category")
        assert isinstance(status, str) and (reason is None or isinstance(reason, str))
        groups.append(
            (band, status, reason, int(said["games_missed"] or 0), int(said["played_through"] or 0))
        )
    return groups


def test_a_past_game_is_read_for_the_fit_exactly_as_it_was_built_on_its_day(paths: Paths) -> None:
    # The same statement answers for tonight and for the fit. Here a game is built on its day, and
    # then counted from a week later: every player must fall in the group his build put him in.
    history(paths, "PXPXP", {"0022500570": "out", "0022500580": "probable"})
    early, late = eastern(GAME_DAY, 9, 30), eastern(GAME_DAY, 16, 30)
    add_injury_row(paths, early, GAME, LAKERS, "James, LeBron", "questionable", player_id=LEBRON)
    add_injury_row(paths, early, GAME, LAKERS, "Reaves, Austin", "out", player_id=AUSTIN)
    add_injury_row(paths, late, GAME, LAKERS, "Reaves, Austin", "out", player_id=AUSTIN)
    tip = eastern(GAME_DAY, 19, 30)
    built: Counter[Group] = Counter()
    for run in runs.RUNS:
        cutoff = runs.cutoff_of(run, GAME_DAY, tip)
        band = availability.ahead_of(cutoff, tip)
        assert band is not None
        built.update(groups_built(build(paths, cutoff), band))
    # LeBron went from questionable to not listed, having played his last game through a listing.
    assert built["over_6h", "questionable", "injury", 0, 1] == 1
    assert built["1h_to_6h", "not_listed", None, 0, 1] == 1
    assert sum(built.values()) == 18

    # Tonight's game is played, and a week passes.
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
        counted = {
            (band, status, reason, missed, int(through)): players
            for band, status, reason, missed, through, players, _ in known.rows(
                queries.WHO_PLAYED, [game_ids, labels, moments, ahead, availability.LOOKBACK_DAYS, 10]
            )
            if band != "another"
        }
    assert counted == dict(built)


# A2: what the regression adds to a status's rate.


def test_with_every_group_of_terms_left_out_the_chance_is_the_statuss_rate(paths: Paths) -> None:
    last_week(paths)
    add_injury_row(paths, eastern(GAME_DAY, 16, 30), GAME, LAKERS, "James, LeBron", "out", player_id=LEBRON)
    assert chances(build(paths))[LEBRON] == round(EXPECTED["out"], 6)
    # A group in use moves it.
    assert chances(build(paths, use_hours=1.0))[LEBRON] != round(EXPECTED["out"], 6)


def test_a_player_has_the_terms_of_his_status_for_the_groups_in_use() -> None:
    standing = availability.Standing("questionable", "illness", games_missed=4, played_through=True)
    everything = {availability.REASON: True, availability.HOURS: True, availability.HISTORY: True}
    assert standing.terms("over_6h", everything) == [
        ("reason", "questionable", "illness"),
        ("ahead", "questionable", "over_6h"),
        ("missed", "questionable", "3_to_9"),
        ("played_through", "questionable"),
    ]
    assert standing.terms("over_6h", dict.fromkeys(everything, False)) == []
    assert standing.terms("over_6h", everything | {availability.HISTORY: False}) == [
        ("reason", "questionable", "illness"),
        ("ahead", "questionable", "over_6h"),
    ]
    # A player who isn't listed has no reason, one who has missed no game has no term for it, and a
    # game with no tip time has none for the wait.
    assert availability.Standing("not_listed").terms(None, everything) == []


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


def test_availability_with_every_group_in_use_reads_nothing_from_after_the_cutoff(paths: Paths) -> None:
    history(paths, "PXPXP", {"0022500570": "out", "0022500580": "probable"})
    add_injury_row(paths, eastern(GAME_DAY, 16, 30), GAME, LAKERS, "James, LeBron", "out", player_id=LEBRON)
    add_injury_row(
        paths, eastern(GAME_DAY, 18, 30), GAME, LAKERS, "James, LeBron", "available", player_id=LEBRON
    )
    box(paths, GAME, {AUSTIN: ("inactive", None)})
    add_game(paths, "0022500630", date(2026, 1, 22), NUGGETS, LAKERS)
    box(paths, "0022500630", {RUI: ("inactive", None)})
    found = check(paths, read_registry(repo_registry()), AFTERNOON)
    assert found.leaks == () and found.rows_forgotten > 0
