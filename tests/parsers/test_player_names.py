"""The player names builder: every name on an injury report and in the prop odds gets the one player
it fits on the team, or in the game, it is printed for, and the names that fit nobody wait for review."""

from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest

from swish.common import OddsSettings, Paths
from swish.common.settings import load_settings
from swish.parsers.builders.player_names import INJURIES, ODDS, Waiting, build
from swish.parsers.load_games import Versions, load_games
from swish.parsers.load_injuries import load_injury_reports
from swish.parsers.load_odds import load_odds
from swish.parsers.names import EXACT, MANUAL, SHARED, SHORTENED, PlayerNames
from tests.helpers import FakeClock
from tests.parsers.helpers import (
    HORNETS,
    MAVERICKS,
    NOW,
    ODDS_API,
    PROPS_FIRST,
    PROPS_PRE_TIP,
    REPORT_SPURS,
    ROCKETS,
    SPURS_ROCKETS,
    SUNS,
    WIZARDS,
    SavedGame,
    changed,
    database,
    game_players,
    injury_report,
    list_in_box_score,
    list_in_lineup,
    list_players,
    log_move,
    pull_roster,
    raw,
    rows,
    save,
    save_game,
    schedule_game,
)

SIXERS, PISTONS, BULLS, SPURS = 1610612755, 1610612765, 1610612741, 1610612759
# Phoenix at Philadelphia, the same evening as San Antonio at Houston and on the same injury report.
SUNS_SIXERS = SavedGame("0022500613", 2025, date(2026, 1, 20), SUNS, SIXERS, 0, 116, 110)
# Three games of the season before, each with a player its home or away team listed that night:
# Charlotte had Mark Williams, Washington had Bub Carrington and Houston had Jalen Green.
HORNETS_PISTONS = SavedGame("0022400469", 2024, date(2025, 1, 3), HORNETS, PISTONS, 0, 94, 98)
BULLS_WIZARDS = SavedGame("0022400456", 2024, date(2025, 1, 1), BULLS, WIZARDS, 0, 107, 125)
MAVERICKS_ROCKETS = SavedGame("0022400460", 2024, date(2025, 1, 1), MAVERICKS, ROCKETS, 0, 99, 110)
MARK_WILLIAMS, BUB_CARRINGTON, JALEN_GREEN, JEFF_GREEN = 1631109, 1642267, 1630224, 201145
KEVIN_DURANT, JABARI_SMITH, JOSH_OKOGIE = 201142, 1631095, 1629006

# The nine players the saved report lists for San Antonio at Houston, as it prints them.
REPORTED = {
    "Ingram, Harrison": 1631127,
    "Jones Garcia, David": 1642357,
    "Umude, Stanley": 1630649,
    "Vassell, Devin": 1630170,
    "Adams, Steven": 203500,
    "Crawford, Isaiah": 1642384,
    "Eason, Tari": 1631106,
    "Newton, Tristen": 1641803,
    "VanVleet, Fred": 1627832,
}

FETCHED = datetime(2026, 12, 2, 5, 44, 41, tzinfo=UTC)
BOUGHT = datetime(2026, 11, 25, 3, 34, 41, tzinfo=UTC)
PRE_TIP = datetime(2026, 1, 21, 0, 45, tzinfo=UTC)
LATER = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)

INJURY_PLAYERS = "SELECT player_name_raw, player_id FROM pregame.injury_reports ORDER BY player_name_raw"
PROP_PLAYERS = (
    "SELECT DISTINCT player_name, player_id FROM market.odds WHERE player_name IS NOT NULL ORDER BY ALL"
)
ID_MAP = (
    "SELECT source_id, nba_id, suggested_nba_id, match_method, is_verified FROM ref.id_map "
    "WHERE entity_type = 'player' AND source = ? ORDER BY source_id"
)


@pytest.fixture
def paths(tmp_path: Path) -> Paths:
    return database(tmp_path)


@pytest.fixture
def rules(paths: Paths) -> OddsSettings:
    return load_settings(paths).collectors.odds


def save_spurs_rockets(paths: Paths) -> None:
    """Put San Antonio at Houston on the schedule with its files waiting, and its players in
    ref.players."""
    save_game(paths, FakeClock(datetime(2026, 1, 21, 9, tzinfo=UTC)), SPURS_ROCKETS)
    list_players(paths, game_players(SPURS_ROCKETS))


def load_the_game(paths: Paths) -> None:
    report = load_games(paths, Versions(box_scores=1, rotation=1, events=1), LATER)
    assert not report.failures


def load_report(paths: Paths) -> None:
    """Load the saved injury report: the rows of the games on the schedule."""
    save(
        paths,
        FakeClock(FETCHED),
        "injury_report",
        injury_report(REPORT_SPURS),
        source="nba_injury",
        season="2025-26",
        label="report-0530PM",
        params={"report": "0530PM"},
        game_date=SPURS_ROCKETS.day,
        extension="pdf",
    )
    report = load_injury_reports(paths, 1, LATER)
    assert report.loaded == 1 and not report.failures


def load_props(
    paths: Paths, rules: OddsSettings, name: str = PROPS_PRE_TIP, content: bytes | None = None
) -> None:
    """Load a saved props response, or an altered one."""
    seconds = 1 if name == PROPS_FIRST else 0
    save(
        paths,
        FakeClock(BOUGHT.replace(second=BOUGHT.second + seconds)),
        "historical_event_odds",
        raw(name) if content is None else content,
        source=ODDS_API,
        params={"date": str(PRE_TIP)},
        game_date=SPURS_ROCKETS.day,
        is_backfill=True,
        slot_at=PRE_TIP,
    )
    report = load_odds(paths, 1, rules, LATER)
    assert not report.failures


def printed_as(name: str, was: str, now: str) -> bytes:
    """A saved props response with one player's name printed another way."""

    def rename(response: Any) -> None:
        for book in response["data"]["bookmakers"]:
            for market in book["markets"]:
                for outcome in market["outcomes"]:
                    if outcome.get("description") == was:
                        outcome["description"] = now

    return changed(raw(name), rename)


def report_row(paths: Paths, game: SavedGame, team_id: int, name: str) -> None:
    """Put one row of an injury report into pregame.injury_reports, as the injury report parser would."""
    rows(
        paths,
        "INSERT INTO pregame.injury_reports (report_at, game_id, team_id, player_name_raw, status, source, "
        "source_file_id, parser_version, loaded_at) VALUES (?, ?, ?, ?, 'out', 'nba_injury', 0, 1, ?) "
        "RETURNING game_id",
        datetime.combine(game.day, datetime.min.time(), UTC),
        game.game_id,
        team_id,
        name,
        NOW,
    )


def players_of(paths: Paths, sql: str) -> dict[str, int | None]:
    return dict(rows(paths, sql))


def waiting(found: list[Waiting], name: str) -> Waiting:
    [one] = [each for each in found if each.name == name]
    return one


# The pass condition of step R7: a stored game loads with every name matched or on the review list.


def test_every_name_of_a_stored_game_gets_its_player(paths: Paths, rules: OddsSettings) -> None:
    save_spurs_rockets(paths)
    load_the_game(paths)
    load_report(paths)
    load_props(paths, rules)
    [(prices,)] = rows(paths, "SELECT count(*) FROM market.odds WHERE player_name IS NOT NULL")
    assert players_of(paths, INJURY_PLAYERS) == dict.fromkeys(REPORTED)

    built = build(paths)

    assert not built.no_players
    reports, props = built.sources[INJURIES], built.sources[ODDS]
    assert (reports.names, dict(reports.matched), reports.waiting) == (9, {EXACT: 9}, [])
    assert (reports.rows, reports.rows_without, reports.rows_changed) == (9, 0, 9)
    assert (props.names, dict(props.matched), props.waiting) == (17, {EXACT: 17}, [])
    assert (props.rows, props.rows_without, props.rows_changed) == (prices, 0, prices)

    # Each row has the player the box score and its list of inactive players give that name.
    assert players_of(paths, INJURY_PLAYERS) == REPORTED
    by_name = {name: player_id for player_id, name in game_players(SPURS_ROCKETS).items()}
    in_props = players_of(paths, PROP_PLAYERS)
    assert len(in_props) == 17
    # The books print Jabari Smith Jr. with no period, and the NBA with one.
    assert in_props.pop("Jabari Smith Jr") == JABARI_SMITH == by_name["Jabari Smith Jr."]
    assert in_props == {name: by_name[name] for name in in_props}
    assert in_props["Kevin Durant"] == KEVIN_DURANT
    # A price of a game market names no player and gets none.
    assert rows(
        paths, "SELECT count(*) FROM market.odds WHERE player_name IS NULL AND player_id IS NOT NULL"
    ) == [(0,)]

    assert rows(paths, ID_MAP, INJURIES) == [
        (name, str(player_id), None, EXACT, False) for name, player_id in sorted(REPORTED.items())
    ]
    in_map = rows(paths, ID_MAP, ODDS)
    assert len(in_map) == 17
    assert ("Jabari Smith Jr", str(JABARI_SMITH), None, EXACT, False) in in_map


def test_a_second_run_changes_no_row(paths: Paths, rules: OddsSettings) -> None:
    save_spurs_rockets(paths)
    load_the_game(paths)
    load_report(paths)
    load_props(paths, rules)
    build(paths)
    before = rows(paths, ID_MAP, INJURIES), rows(paths, ID_MAP, ODDS)

    built = build(paths)

    assert [found.rows_changed for found in built.sources.values()] == [0, 0]
    assert (rows(paths, ID_MAP, INJURIES), rows(paths, ID_MAP, ODDS)) == before
    assert players_of(paths, INJURY_PLAYERS) == REPORTED


def test_one_source_can_be_matched_alone(paths: Paths, rules: OddsSettings) -> None:
    save_spurs_rockets(paths)
    load_the_game(paths)
    load_report(paths)
    load_props(paths, rules)

    built = build(paths, [ODDS])

    assert list(built.sources) == [ODDS]
    assert players_of(paths, INJURY_PLAYERS) == dict.fromkeys(REPORTED)
    assert rows(paths, ID_MAP, INJURIES) == []
    assert len(rows(paths, ID_MAP, ODDS)) == 17


# A name is looked for among the players a team has listed, so it waits until a game lists him.


def test_a_name_waits_until_a_game_lists_the_player_and_then_reaches_the_rows_already_loaded(
    paths: Paths, rules: OddsSettings
) -> None:
    # The report and the props are loaded before the game is: no box score lists anyone yet.
    save_spurs_rockets(paths)
    load_report(paths)
    load_props(paths, rules)

    early = build(paths)

    reports, props = early.sources[INJURIES], early.sources[ODDS]
    assert (dict(reports.matched), len(reports.waiting), reports.rows_without) == ({}, 9, 9)
    assert (dict(props.matched), len(props.waiting), props.rows_without) == ({}, 17, props.rows)
    assert waiting(reports.waiting, "VanVleet, Fred") == Waiting(INJURIES, "VanVleet, Fred", 1, 2025, 2025)
    assert players_of(paths, INJURY_PLAYERS) == dict.fromkeys(REPORTED)
    assert rows(paths, ID_MAP, INJURIES) == [(name, None, None, None, False) for name in sorted(REPORTED)]

    load_the_game(paths)
    later = build(paths)

    assert later.sources[INJURIES].rows_changed == 9 and later.sources[INJURIES].waiting == []
    assert later.sources[ODDS].rows_changed == props.rows and later.sources[ODDS].waiting == []
    assert players_of(paths, INJURY_PLAYERS) == REPORTED


def test_a_lineup_lists_a_player_as_a_box_score_does(paths: Paths) -> None:
    save_spurs_rockets(paths)
    load_report(paths)
    list_in_lineup(paths, SPURS_ROCKETS, ROCKETS, REPORTED["VanVleet, Fred"])

    built = build(paths, [INJURIES])

    assert dict(built.sources[INJURIES].matched) == {EXACT: 1}
    assert players_of(paths, INJURY_PLAYERS)["VanVleet, Fred"] == REPORTED["VanVleet, Fred"]


def test_a_report_can_name_a_player_under_a_team_before_a_game_lists_him_there(paths: Paths) -> None:
    # Phoenix has listed nobody yet. Mark Williams was a Hornet the season before, and nobody else in
    # the two seasons has his name. The 76ers on the report are in no list at all.
    save_spurs_rockets(paths)
    schedule_game(paths, SUNS_SIXERS, venue_id=None)
    schedule_game(paths, HORNETS_PISTONS, venue_id=None)
    list_players(paths, {MARK_WILLIAMS: "Mark Williams"})
    list_in_box_score(paths, HORNETS_PISTONS, HORNETS, MARK_WILLIAMS)
    load_report(paths)

    built = build(paths, [INJURIES])

    found = players_of(paths, INJURY_PLAYERS)
    assert found["Williams, Mark"] == MARK_WILLIAMS
    assert found["Embiid, Joel"] is None
    assert dict(built.sources[INJURIES].matched) == {EXACT: 1}
    assert len(built.sources[INJURIES].waiting) == 9 + 6
    assert ("Williams, Mark", str(MARK_WILLIAMS), None, EXACT, False) in rows(paths, ID_MAP, INJURIES)


def test_a_player_of_two_seasons_before_is_not_looked_for(paths: Paths) -> None:
    save_spurs_rockets(paths)
    schedule_game(paths, SUNS_SIXERS, venue_id=None)
    schedule_game(paths, HORNETS_PISTONS, venue_id=None, season=2023)
    list_players(paths, {MARK_WILLIAMS: "Mark Williams"})
    list_in_box_score(paths, HORNETS_PISTONS, HORNETS, MARK_WILLIAMS)
    load_report(paths)

    build(paths, [INJURIES])

    assert players_of(paths, INJURY_PLAYERS)["Williams, Mark"] is None


# Who came to a team is known before a game of the team lists him.

VANVLEET = REPORTED["VanVleet, Fred"]


@pytest.mark.parametrize("kind", ["signing", "trade", "claim"])
def test_a_move_to_the_team_gives_a_players_first_night_his_name(
    paths: Paths, rules: OddsSettings, kind: str
) -> None:
    save_spurs_rockets(paths)
    load_report(paths)
    load_props(paths, rules)
    log_move(paths, ROCKETS, VANVLEET, SPURS_ROCKETS.day, kind)
    log_move(paths, ROCKETS, KEVIN_DURANT, SPURS_ROCKETS.day, kind)

    build(paths)

    found = players_of(paths, INJURY_PLAYERS)
    assert {name for name, player_id in found.items() if player_id} == {"VanVleet, Fred"}
    assert found["VanVleet, Fred"] == VANVLEET
    assert players_of(paths, PROP_PLAYERS)["Kevin Durant"] == KEVIN_DURANT


def test_a_roster_fetched_live_gives_opening_night_its_names(paths: Paths, rules: OddsSettings) -> None:
    save_spurs_rockets(paths)
    load_props(paths, rules)
    everyone = game_players(SPURS_ROCKETS)
    for player_id in everyone:
        pull_roster(paths, ROCKETS, player_id, datetime(2025, 10, 21, 10, tzinfo=UTC))

    built = build(paths, [ODDS])

    assert built.sources[ODDS].waiting == [] and built.sources[ODDS].rows_without == 0
    assert set(players_of(paths, PROP_PLAYERS).values()) <= set(everyone)


def test_a_move_of_another_season_or_one_the_log_took_back_names_nobody(paths: Paths) -> None:
    save_spurs_rockets(paths)
    load_report(paths)
    vassell, eason, adams = (REPORTED[name] for name in ("Vassell, Devin", "Eason, Tari", "Adams, Steven"))
    # A season starts on July 1, so the last day of June belongs to the one before. He came to the team
    # he is printed under then, and a player of the season before is looked for among every team's.
    log_move(paths, ROCKETS, adams, date(2024, 6, 30))
    log_move(paths, ROCKETS, eason, SPURS_ROCKETS.day, withdrawn=True)
    log_move(paths, ROCKETS, VANVLEET, SPURS_ROCKETS.day, "waiver")
    log_move(paths, ROCKETS, vassell, date(2025, 7, 1))

    build(paths, [INJURIES])

    found = players_of(paths, INJURY_PLAYERS)
    assert {name for name, player_id in found.items() if player_id} == {"Vassell, Devin"}


def test_a_player_who_came_to_the_team_never_competes_with_one_a_game_has_listed(paths: Paths) -> None:
    # Two Steven Adams: one in Houston's box score, and one who was there for a camp.
    save_spurs_rockets(paths)
    load_report(paths)
    list_players(paths, {1: "Steven Adams"})
    list_in_box_score(paths, SPURS_ROCKETS, ROCKETS, REPORTED["Adams, Steven"])
    log_move(paths, ROCKETS, 1, date(2025, 9, 20))

    build(paths, [INJURIES])

    assert players_of(paths, INJURY_PLAYERS)["Adams, Steven"] == REPORTED["Adams, Steven"]


def test_a_player_missing_from_the_nbas_lists_goes_by_his_line_and_is_named_without_one(paths: Paths) -> None:
    # David Jones Garcia has no row in ref.players here, and the seed file calls him David Jones.
    save_spurs_rockets(paths)
    load_report(paths)
    jones = REPORTED["Jones Garcia, David"]
    rows(paths, "DELETE FROM ref.players WHERE player_id = ? RETURNING player_id", jones)
    list_in_box_score(paths, SPURS_ROCKETS, SPURS, jones)
    rows(
        paths,
        "UPDATE pregame.injury_reports SET player_name_raw = 'Jones, Dave' "
        "WHERE player_name_raw = 'Jones Garcia, David' RETURNING game_id",
    )

    named = build(paths, [INJURIES])

    nearest = waiting(named.sources[INJURIES].waiting, "Jones, Dave")
    assert (nearest.suggested, nearest.suggested_name) == (jones, "David Jones")
    assert named.nameless == []

    rows(paths, "DELETE FROM ref.player_names WHERE player_id = ? RETURNING name", jones)
    unnamed = build(paths, [INJURIES])

    assert waiting(unnamed.sources[INJURIES].waiting, "Jones, Dave").suggested is None
    assert unnamed.nameless == [jones]


# The seed file gives a player the other names a source prints for him.


def carrington_reported(paths: Paths) -> None:
    """The reports of 2024-25 printed Bub Carrington as Carlton. Washington listed him on 1 January."""
    schedule_game(paths, BULLS_WIZARDS, venue_id=None)
    list_players(paths, {BUB_CARRINGTON: "Bub Carrington"})
    list_in_box_score(paths, BULLS_WIZARDS, WIZARDS, BUB_CARRINGTON)
    report_row(paths, BULLS_WIZARDS, WIZARDS, "Carrington, Carlton")


def test_a_line_of_the_seed_file_matches_a_name_the_nba_doesnt_use(paths: Paths) -> None:
    carrington_reported(paths)
    assert rows(paths, "SELECT * FROM ref.player_names WHERE name = 'Carlton Carrington'") == [
        ("all", "Carlton Carrington", BUB_CARRINGTON)
    ]

    built = build(paths, [INJURIES])

    assert dict(built.sources[INJURIES].matched) == {MANUAL: 1}
    assert players_of(paths, INJURY_PLAYERS) == {"Carrington, Carlton": BUB_CARRINGTON}
    # A match made by hand counts as checked.
    assert rows(paths, ID_MAP, INJURIES) == [("Carrington, Carlton", str(BUB_CARRINGTON), None, MANUAL, True)]


def test_without_its_line_the_name_waits_with_the_nearest_player_and_is_never_matched_to_him(
    paths: Paths,
) -> None:
    carrington_reported(paths)
    rows(paths, "DELETE FROM ref.player_names WHERE name = 'Carlton Carrington' RETURNING name")

    built = build(paths, [INJURIES])

    assert built.sources[INJURIES].waiting == [
        Waiting(INJURIES, "Carrington, Carlton", 1, 2024, 2024, BUB_CARRINGTON, "Bub Carrington")
    ]
    assert players_of(paths, INJURY_PLAYERS) == {"Carrington, Carlton": None}
    assert rows(paths, ID_MAP, INJURIES) == [("Carrington, Carlton", None, str(BUB_CARRINGTON), None, False)]


def test_a_name_loses_its_player_when_its_line_is_taken_out(paths: Paths) -> None:
    carrington_reported(paths)
    build(paths, [INJURIES])
    rows(paths, "DELETE FROM ref.player_names WHERE name = 'Carlton Carrington' RETURNING name")

    built = build(paths, [INJURIES])

    assert built.sources[INJURIES].rows_changed == 1
    assert players_of(paths, INJURY_PLAYERS) == {"Carrington, Carlton": None}


def test_a_line_only_counts_where_its_player_is_on_the_team(paths: Paths) -> None:
    # The same printed name under Chicago, where Bub Carrington isn't.
    carrington_reported(paths)
    rows(paths, "DELETE FROM pregame.injury_reports RETURNING game_id")
    report_row(paths, BULLS_WIZARDS, BULLS, "Carrington, Carlton")
    rows(paths, "DELETE FROM core.player_games RETURNING game_id")
    list_in_box_score(paths, HORNETS_PISTONS, HORNETS, MARK_WILLIAMS)

    built = build(paths, [INJURIES])

    assert players_of(paths, INJURY_PLAYERS) == {"Carrington, Carlton": None}
    assert len(built.sources[INJURIES].waiting) == 1


# The books of 2023-24 printed some players with the first name cut short.


def test_a_first_name_cut_short_is_matched_when_one_player_in_the_game_fits(
    paths: Paths, rules: OddsSettings
) -> None:
    save_spurs_rockets(paths)
    load_the_game(paths)
    load_props(paths, rules, content=printed_as(PROPS_PRE_TIP, "Kevin Durant", "K. Durant"))

    built = build(paths, [ODDS])

    assert dict(built.sources[ODDS].matched) == {EXACT: 16, SHORTENED: 1}
    assert players_of(paths, PROP_PLAYERS)["K. Durant"] == KEVIN_DURANT
    assert ("K. Durant", str(KEVIN_DURANT), None, SHORTENED, False) in rows(paths, ID_MAP, ODDS)


def test_a_name_that_fits_two_players_in_the_game_waits_and_names_them(
    paths: Paths, rules: OddsSettings
) -> None:
    # Jeff Green was a Rocket that night. Were Jalen Green one too, as he was until 2025, J. Green
    # would fit both.
    save_spurs_rockets(paths)
    load_the_game(paths)
    list_players(paths, {JALEN_GREEN: "Jalen Green"})
    list_in_lineup(paths, SPURS_ROCKETS, ROCKETS, JALEN_GREEN)
    load_props(paths, rules, content=printed_as(PROPS_PRE_TIP, "Josh Okogie", "J. Green"))

    built = build(paths, [ODDS])

    [one] = built.sources[ODDS].waiting
    assert (one.name, one.suggested, one.fits) == ("J. Green", None, ("Jalen Green", "Jeff Green"))
    assert one.rows == built.sources[ODDS].rows_without > 0
    assert players_of(paths, PROP_PLAYERS)["J. Green"] is None
    assert ("J. Green", None, None, None, False) in rows(paths, ID_MAP, ODDS)


def test_a_name_that_means_one_player_in_one_game_and_another_elsewhere_is_shared(
    paths: Paths, rules: OddsSettings
) -> None:
    # J. Green is Jeff Green in Houston's game, and Jalen Green in Phoenix's the same evening.
    save_spurs_rockets(paths)
    load_the_game(paths)
    schedule_game(paths, SUNS_SIXERS, venue_id=None)
    list_players(paths, {JALEN_GREEN: "Jalen Green"})
    list_in_lineup(paths, SUNS_SIXERS, SUNS, JALEN_GREEN)
    load_props(paths, rules, content=printed_as(PROPS_PRE_TIP, "Josh Okogie", "J. Green"))
    load_props(paths, rules, PROPS_FIRST, printed_as(PROPS_FIRST, "Jalen Green", "J. Green"))

    built = build(paths, [ODDS])

    assert built.sources[ODDS].matched[SHARED] == 1
    assert rows(
        paths,
        "SELECT DISTINCT snapshot.game_id, odds.player_id FROM market.odds AS odds "
        "JOIN market.odds_snapshots AS snapshot USING (snapshot_id) WHERE odds.player_name = 'J. Green' "
        "ORDER BY ALL",
    ) == [(SUNS_SIXERS.game_id, JALEN_GREEN), (SPURS_ROCKETS.game_id, JEFF_GREEN)]
    assert ("J. Green", None, None, SHARED, False) in rows(paths, ID_MAP, ODDS)
    assert "J. Green" not in [each.name for each in built.sources[ODDS].waiting]


def test_a_player_a_book_lists_in_the_wrong_game_gets_no_player_there(
    paths: Paths, rules: OddsSettings
) -> None:
    # Jalen Green is a Sun. A book that lists him under San Antonio at Houston has made a mistake, as
    # books did four times in 2023-24.
    save_spurs_rockets(paths)
    load_the_game(paths)
    schedule_game(paths, SUNS_SIXERS, venue_id=None)
    list_players(paths, {JALEN_GREEN: "Jalen Green"})
    list_in_lineup(paths, SUNS_SIXERS, SUNS, JALEN_GREEN)
    load_props(paths, rules, content=printed_as(PROPS_PRE_TIP, "Josh Okogie", "Jalen Green"))
    load_props(paths, rules, PROPS_FIRST)

    built = build(paths, [ODDS])

    assert rows(
        paths,
        "SELECT DISTINCT snapshot.game_id, odds.player_id FROM market.odds AS odds "
        "JOIN market.odds_snapshots AS snapshot USING (snapshot_id) WHERE odds.player_name = 'Jalen Green' "
        "ORDER BY ALL",
    ) == [(SUNS_SIXERS.game_id, JALEN_GREEN), (SPURS_ROCKETS.game_id, None)]
    # The name is matched, so it isn't on the review list. Its rows in the wrong game are counted.
    assert ("Jalen Green", str(JALEN_GREEN), None, EXACT, False) in rows(paths, ID_MAP, ODDS)
    assert "Jalen Green" not in [each.name for each in built.sources[ODDS].waiting]
    [(wrong,)] = rows(
        paths,
        "SELECT count(*) FROM market.odds AS odds JOIN market.odds_snapshots AS snapshot USING (snapshot_id) "
        "WHERE odds.player_name = 'Jalen Green' AND snapshot.game_id = ?",
        SPURS_ROCKETS.game_id,
    )
    others = sum(each.rows for each in built.sources[ODDS].waiting)
    assert wrong > 0 and built.sources[ODDS].rows_without == wrong + others


def test_with_no_players_loaded_nothing_is_matched_or_changed(paths: Paths) -> None:
    schedule_game(paths, BULLS_WIZARDS, venue_id=None)
    report_row(paths, BULLS_WIZARDS, WIZARDS, "Carrington, Carlton")

    built = build(paths)

    assert built.no_players and built.sources == {}
    assert rows(paths, "SELECT count(*) FROM ref.id_map") == [(0,)]


# A parser asks for the names of the games it has just loaded rows of, and no others are looked at.


def two_games(paths: Paths, rules: OddsSettings) -> None:
    """San Antonio at Houston and Phoenix at Philadelphia, each with its props. The first game's players
    are listed, and of the second's only Jalen Green. "J. Green" is printed in both."""
    save_spurs_rockets(paths)
    load_the_game(paths)
    schedule_game(paths, SUNS_SIXERS, venue_id=None)
    list_players(paths, {JALEN_GREEN: "Jalen Green"})
    list_in_lineup(paths, SUNS_SIXERS, SUNS, JALEN_GREEN)
    load_props(paths, rules, content=printed_as(PROPS_PRE_TIP, "Josh Okogie", "J. Green"))
    load_props(paths, rules, PROPS_FIRST, printed_as(PROPS_FIRST, "Jalen Green", "J. Green"))


def matched_in(paths: Paths, game: SavedGame) -> dict[str, int]:
    """The players of the names priced in a game that have one."""
    return dict(
        rows(
            paths,
            "SELECT DISTINCT odds.player_name, odds.player_id FROM market.odds AS odds "
            "JOIN market.odds_snapshots AS snapshot USING (snapshot_id) "
            "WHERE snapshot.game_id = ? AND odds.player_id IS NOT NULL",
            game.game_id,
        )
    )


def test_with_games_given_only_the_names_printed_for_them_are_matched(
    paths: Paths, rules: OddsSettings
) -> None:
    two_games(paths, rules)

    built = build(paths, [ODDS], {SPURS_ROCKETS.game_id})

    assert built.sources[ODDS].names == 17 and built.sources[ODDS].waiting == []
    assert len(matched_in(paths, SPURS_ROCKETS)) == 17
    assert matched_in(paths, SPURS_ROCKETS)["J. Green"] == JEFF_GREEN
    assert matched_in(paths, SUNS_SIXERS) == {}
    assert len(rows(paths, ID_MAP, ODDS)) == 17

    # The other game's names join them, and the one that means somebody else there is shared from then on.
    built = build(paths, [ODDS], {SUNS_SIXERS.game_id})

    assert matched_in(paths, SUNS_SIXERS) == {"J. Green": JALEN_GREEN}
    assert ("J. Green", None, None, SHARED, False) in rows(paths, ID_MAP, ODDS)
    assert ("Kevin Durant", str(KEVIN_DURANT), None, EXACT, False) in rows(paths, ID_MAP, ODDS)
    assert "J. Green" not in [each.name for each in built.sources[ODDS].waiting]


def test_games_matched_one_by_one_leave_what_one_run_over_every_game_would(
    paths: Paths, rules: OddsSettings
) -> None:
    two_games(paths, rules)
    load_report(paths)
    for game in (SUNS_SIXERS, SPURS_ROCKETS, SUNS_SIXERS):
        build(paths, games=[game.game_id])
    after = rows(paths, ID_MAP, INJURIES), rows(paths, ID_MAP, ODDS)

    built = build(paths)

    assert [found.rows_changed for found in built.sources.values()] == [0, 0]
    assert (rows(paths, ID_MAP, INJURIES), rows(paths, ID_MAP, ODDS)) == after


def test_a_game_loaded_again_has_its_earlier_rows_matched_as_well(paths: Paths) -> None:
    # A report names him before his team lists him. The next report of the game finds him listed.
    save_spurs_rockets(paths)
    load_report(paths)
    build(paths, [INJURIES], [SPURS_ROCKETS.game_id])
    assert players_of(paths, INJURY_PLAYERS) == dict.fromkeys(REPORTED)
    assert ("VanVleet, Fred", None, None, None, False) in rows(paths, ID_MAP, INJURIES)
    list_in_lineup(paths, SPURS_ROCKETS, ROCKETS, REPORTED["VanVleet, Fred"])

    built = build(paths, [INJURIES], [SPURS_ROCKETS.game_id])

    assert built.sources[INJURIES].rows_changed == 1
    assert players_of(paths, INJURY_PLAYERS)["VanVleet, Fred"] == REPORTED["VanVleet, Fred"]
    fred = ("VanVleet, Fred", str(REPORTED["VanVleet, Fred"]), None, EXACT, False)
    assert fred in rows(paths, ID_MAP, INJURIES)


def test_a_name_that_fits_nobody_in_these_games_keeps_the_player_it_has_elsewhere(
    paths: Paths, rules: OddsSettings
) -> None:
    # A book lists Jalen Green, a Sun, under San Antonio at Houston too.
    save_spurs_rockets(paths)
    load_the_game(paths)
    schedule_game(paths, SUNS_SIXERS, venue_id=None)
    list_players(paths, {JALEN_GREEN: "Jalen Green"})
    list_in_lineup(paths, SUNS_SIXERS, SUNS, JALEN_GREEN)
    load_props(paths, rules, content=printed_as(PROPS_PRE_TIP, "Josh Okogie", "Jalen Green"))
    load_props(paths, rules, PROPS_FIRST)
    build(paths, [ODDS], [SUNS_SIXERS.game_id])

    built = build(paths, [ODDS], [SPURS_ROCKETS.game_id])

    props = built.sources[ODDS]
    assert (props.names, dict(props.matched), props.waiting) == (17, {EXACT: 17}, [])
    assert props.rows_without > 0 and "Jalen Green" not in matched_in(paths, SPURS_ROCKETS)
    assert ("Jalen Green", str(JALEN_GREEN), None, EXACT, False) in rows(paths, ID_MAP, ODDS)


def test_a_name_keeps_the_strongest_way_it_was_matched(paths: Paths, rules: OddsSettings) -> None:
    save_spurs_rockets(paths)
    load_the_game(paths)
    load_props(paths, rules, content=printed_as(PROPS_PRE_TIP, "Kevin Durant", "K. Durant"))
    build(paths, [ODDS], [SPURS_ROCKETS.game_id])
    assert ("K. Durant", str(KEVIN_DURANT), None, SHORTENED, False) in rows(paths, ID_MAP, ODDS)
    rows(paths, "INSERT INTO ref.player_names VALUES ('all', 'K. Durant', ?) RETURNING name", KEVIN_DURANT)

    build(paths, [ODDS], [SPURS_ROCKETS.game_id])

    assert ("K. Durant", str(KEVIN_DURANT), None, MANUAL, True) in rows(paths, ID_MAP, ODDS)


def test_games_with_no_props_have_no_name_to_match(paths: Paths, rules: OddsSettings) -> None:
    save_spurs_rockets(paths)
    load_the_game(paths)

    built = build(paths, games=[SPURS_ROCKETS.game_id])

    assert [found.names for found in built.sources.values()] == [0, 0]


# The names are read from a copy, so every other program can use the database meanwhile.


def test_the_database_is_held_only_to_write_the_rows_that_differ(
    paths: Paths, rules: OddsSettings, monkeypatch: pytest.MonkeyPatch
) -> None:
    save_spurs_rockets(paths)
    load_the_game(paths)
    load_report(paths)
    load_props(paths, rules)
    build(paths)

    def held(paths: Paths) -> None:
        raise AssertionError("The database was held, with nothing to write.")

    monkeypatch.setattr("swish.parsers.builders.player_names.visit", held)
    for games in (None, [SPURS_ROCKETS.game_id]):
        built = build(paths, games=games)
        assert [found.rows_changed for found in built.sources.values()] == [0, 0]


def test_what_another_program_writes_while_the_names_are_read_is_kept(
    paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    # While the morning's run works the names out, the load of a minute matches one of them itself, from a
    # lineup the morning's copy of the database doesn't have, and brings a new name.
    save_spurs_rockets(paths)
    list_in_lineup(paths, SPURS_ROCKETS, ROCKETS, REPORTED["Adams, Steven"])
    load_report(paths)
    fred = REPORTED["VanVleet, Fred"]
    minutes = [fred]
    original = PlayerNames.of

    def meanwhile(*given: Any) -> PlayerNames:
        if minutes:
            list_in_lineup(paths, SPURS_ROCKETS, ROCKETS, minutes.pop())
            report_row(paths, SPURS_ROCKETS, ROCKETS, "Nobody, New")
            build(paths, [INJURIES], [SPURS_ROCKETS.game_id])
        return original(*given)

    monkeypatch.setattr(PlayerNames, "of", meanwhile)
    build(paths, [INJURIES])

    found = players_of(paths, INJURY_PLAYERS)
    assert found["VanVleet, Fred"] == fred and found["Adams, Steven"] == REPORTED["Adams, Steven"]
    in_map = rows(paths, ID_MAP, INJURIES)
    assert ("VanVleet, Fred", str(fred), None, EXACT, False) in in_map
    assert ("Nobody, New", None, None, None, False) in in_map
