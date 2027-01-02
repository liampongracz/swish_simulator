"""The schedule loader: core.games and core.team_games from the newest schedule of each season."""

import json
from collections import Counter
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from swish.archive import Archive, Pull, Reply, Saved, sync
from swish.common import Environment
from swish.db import load_seeds, migrate, transaction, visit
from swish.parsers import load_schedule, seeds, worklist
from swish.parsers.load_schedule import ScheduleReport, SeasonLoad, game_rows, load_schedules
from swish.parsers.sources.schedule import FILES, Schedule, ScheduledGame
from swish.parsers.worklist import ListedFile
from tests.helpers import FakeClock, repo_paths
from tests.parsers.helpers import (
    NOW,
    SCHEDULE_2023,
    SCHEDULE_2026,
    changed,
    database,
    raw,
    rows,
    save,
    statuses,
    venues,
)

LAKERS, CLIPPERS, SPURS, RAPTORS, HEAT = 1610612747, 1610612746, 1610612759, 1610612761, 1610612748
# The buildings, by their IDs in ref.venues.
CRYPTO, SCOTIABANK, FROST_BANK, MOODY, T_MOBILE = 1000069, 643, 1000118, 1000080, 606

FETCHED = datetime(2026, 11, 18, 23, 30, tzinfo=UTC)


def save_2026(paths: Any, clock: FakeClock, content: bytes | None = None, rejected: str | None = None) -> int:
    content = content or raw(SCHEDULE_2026)
    return save(
        paths, clock, "scheduleleaguev2", content, source="nba_live", season="2026-27", rejected=rejected
    )


def without(game_id: str) -> bytes:
    """The saved 2026-27 schedule with one game no longer listed."""

    def drop(whole: Any) -> None:
        for day in whole["leagueSchedule"]["gameDates"]:
            day["games"] = [game for game in day["games"] if game["gameId"] != game_id]

    return changed(raw(SCHEDULE_2026), drop)


def with_score(game_id: str, home: int, away: int) -> bytes:
    """The saved 2026-27 schedule with one game finished."""

    def finish(whole: Any) -> None:
        for day in whole["leagueSchedule"]["gameDates"]:
            for game in day["games"]:
                if game["gameId"] == game_id:
                    game.update(gameStatus=3, gameStatusText="Final")
                    game["homeTeam"]["score"], game["awayTeam"]["score"] = home, away

    return changed(raw(SCHEDULE_2026), finish)


def test_a_schedule_becomes_a_row_for_each_game_and_for_each_team_in_it(home: Path) -> None:
    paths, clock = database(home), FakeClock(FETCHED)
    file_id = save_2026(paths, clock)

    report = load_schedules(paths, 1, NOW)

    [load] = report.loads
    assert (load.season, load.file_id, load.games) == ("2026-27", file_id, 69)
    assert load.unmatched_arenas == {} and load.unmatched_preseason_games == 1
    assert report.failures == [] and report.superseded == 0
    assert statuses(paths) == {file_id: ("parsed", "schedule", 1, None)}

    [game] = rows(
        paths,
        "SELECT * EXCLUDE (extra, attendance, duration_minutes) FROM core.games WHERE game_id = '0022600253'",
    )
    assert game == (
        "0022600253",
        2026,
        "regular",
        False,
        date(2026, 11, 17),
        datetime(2026, 11, 18, 0, 30, tzinfo=UTC),
        RAPTORS,
        1610612752,
        SCOTIABANK,
        False,
        "final",
        *rows(paths, "SELECT home_score, away_score FROM core.games WHERE game_id = '0022600253'")[0],
        None,
        FETCHED,
        "none",
        "nba_live",
        file_id,
        1,
        NOW,
    )
    [(extra,)] = rows(paths, "SELECT extra FROM core.games WHERE game_id = '0022600253'")
    assert json.loads(extra)["arenaName"] == "Scotiabank Arena"

    assert rows(paths, "SELECT count(*), count(DISTINCT game_id) FROM core.team_games") == [(138, 69)]
    lines = rows(
        paths,
        "SELECT team_id, opponent_team_id, is_home, points, source, source_file_id, parser_version, "
        "loaded_at FROM core.team_games WHERE game_id = '0022600253' ORDER BY is_home DESC",
    )
    assert lines == [
        (RAPTORS, 1610612752, True, None, "nba_live", file_id, 1, NOW),
        (1610612752, RAPTORS, False, None, "nba_live", file_id, 1, NOW),
    ]

    # The preseason game in Quebec City: no building for it in ref.venues, so away from home.
    assert rows(paths, "SELECT venue_id, is_neutral_site FROM core.games WHERE game_id = '0012600009'") == [
        (None, True)
    ]
    # Nothing is left to read, so a second run does nothing.
    again = load_schedules(paths, 1, NOW)
    assert again.loads == [] and again.context_rows == 0


def test_a_newer_schedule_brings_the_games_up_to_date_and_an_older_one_never_takes_them_back(
    home: Path,
) -> None:
    paths, clock = database(home), FakeClock(FETCHED)
    first = save_2026(paths, clock)
    load_schedules(paths, 1, NOW)
    # The box score parser has loaded one game since.
    with visit(paths) as db, transaction(db):
        db.execute("UPDATE core.games SET load_status = 'box_only', periods = 4 WHERE game_id = '0022600253'")
        db.execute("UPDATE core.team_games SET points = 101 WHERE game_id = '0022600253'")

    clock.advance(86400)
    second = save_2026(paths, clock, with_score("0022600256", 118, 109))
    later = datetime(2026, 11, 20, 11, 30, tzinfo=UTC)
    load_schedules(paths, 1, later)

    game = (
        "SELECT status, home_score, away_score, schedule_known_at, source_file_id, loaded_at FROM core.games"
    )
    assert rows(paths, f"{game} WHERE game_id = '0022600256'") == [
        ("final", 118, 109, clock.now(), second, later)
    ]
    # The schedule never touches what the game parsers wrote.
    assert rows(paths, "SELECT load_status, periods FROM core.games WHERE game_id = '0022600253'") == [
        ("box_only", 4)
    ]
    assert rows(paths, "SELECT DISTINCT points FROM core.team_games WHERE game_id = '0022600253'") == [(101,)]

    # A copy fetched before the one that is loaded turns up late, as after a backfill.
    clock.time = FETCHED.replace(hour=12)
    late = save_2026(paths, clock, with_score("0022600256", 1, 2))
    report = load_schedules(paths, 1, later)
    assert (report.loads, report.superseded, report.failures) == ([], 1, [])
    assert rows(paths, f"{game} WHERE game_id = '0022600256'")[0][:3] == ("final", 118, 109)
    assert rows(paths, "SELECT DISTINCT source_file_id FROM core.games") == [(second,)]
    assert statuses(paths)[first][0] == "parsed"
    assert statuses(paths)[late] == ("skipped", "schedule", 1, f"A newer schedule is loaded: file {second}.")


def switched(game_id: str) -> bytes:
    """The saved 2026-27 schedule with one game's home and away teams the other way round."""

    def switch(whole: Any) -> None:
        for day in whole["leagueSchedule"]["gameDates"]:
            for game in day["games"]:
                if game["gameId"] == game_id:
                    game["homeTeam"], game["awayTeam"] = game["awayTeam"], game["homeTeam"]

    return changed(raw(SCHEDULE_2026), switch)


def test_an_older_schedule_that_turns_up_late_brings_back_no_game_and_moves_no_team(home: Path) -> None:
    paths, clock = database(home), FakeClock(FETCHED)
    save_2026(paths, clock, without("0022600268"))
    load_schedules(paths, 1, NOW)
    tables = ("SELECT * FROM core.games ORDER BY ALL", "SELECT * FROM core.team_games ORDER BY ALL")
    before = [rows(paths, table) for table in tables]

    # It lists a game since called off, and has the teams of another the wrong way round.
    clock.time = FETCHED.replace(hour=12)
    save_2026(paths, clock, switched("0022600256"))
    report = load_schedules(paths, 1, NOW)

    assert (report.loads, report.superseded) == ([], 1)
    assert [rows(paths, table) for table in tables] == before


def test_a_late_schedule_is_passed_over_when_the_newest_one_cant_be_read(home: Path) -> None:
    paths, clock = database(home), FakeClock(FETCHED)
    loaded = save_2026(paths, clock, without("0022600268"))
    load_schedules(paths, 1, NOW)
    clock.time = FETCHED.replace(hour=12)
    late = save_2026(paths, clock)
    clock.time = FETCHED.replace(hour=23, minute=50)
    bad = save_2026(paths, clock, b'{"leagueSchedule": {}}')

    report = load_schedules(paths, 1, NOW)

    assert (report.loads, report.superseded, len(report.failures)) == ([], 1, 1)
    assert [statuses(paths)[file_id][0] for file_id in (loaded, late, bad)] == ["parsed", "skipped", "failed"]
    assert rows(paths, "SELECT count(*) FROM core.games") == [(68,)]


def test_a_games_teams_are_never_taken_from_an_older_schedule_than_the_game(home: Path) -> None:
    paths, clock = database(home), FakeClock(FETCHED)
    save_2026(paths, clock)
    load_schedules(paths, 1, NOW)
    # As when another run has put a newer schedule's game in since this one looked.
    with visit(paths) as db, transaction(db):
        db.execute(
            "UPDATE core.games SET schedule_known_at = schedule_known_at + INTERVAL 2 DAY "
            "WHERE game_id = '0022600256'"
        )
    teams = "SELECT team_id, opponent_team_id, is_home FROM core.team_games WHERE game_id = '0022600256'"
    before = rows(paths, f"{teams} ORDER BY team_id")
    clock.advance(86400)
    save_2026(paths, clock, switched("0022600256"))
    with visit(paths) as db:
        names, known = seeds.team_names(db), seeds.venues(db)
        due = [file for file in worklist.listed(db, FILES) if file.status == worklist.PENDING]

    report, record = ScheduleReport(), worklist.Record(paths)
    load_schedule._load_season(paths, record, "2026-27", due, None, names, known, 1, NOW, report)

    assert [load.games for load in report.loads] == [69]
    assert rows(paths, f"{teams} ORDER BY team_id") == before


def test_of_several_waiting_schedules_of_a_season_only_the_newest_is_loaded(home: Path) -> None:
    paths, clock = database(home), FakeClock(FETCHED)
    older = save_2026(paths, clock, with_score("0022600256", 1, 2))
    clock.advance(86400)
    turned_down = save_2026(paths, clock, b"<html>", rejected="it isn't JSON")
    clock.advance(86400)
    newest = save_2026(paths, clock)
    other_season = save(paths, clock, "scheduleleaguev2", raw(SCHEDULE_2023), season="2023-24")

    report = load_schedules(paths, 1, NOW)

    assert [(load.season, load.file_id) for load in report.loads] == [
        ("2023-24", other_season),
        ("2026-27", newest),
    ]
    assert report.superseded == 1
    assert statuses(paths) == {
        older: ("skipped", "schedule", 1, f"A newer schedule was loaded: file {newest}."),
        # A file a collector turned down is never a parser's to read.
        turned_down: ("skipped", None, None, "it isn't JSON"),
        newest: ("parsed", "schedule", 1, None),
        other_season: ("parsed", "schedule", 1, None),
    }
    assert rows(paths, "SELECT season, count(*) FROM core.games GROUP BY ALL ORDER BY 1") == [
        (2023, 55),
        (2026, 69),
    ]
    assert rows(paths, "SELECT status FROM core.games WHERE game_id = '0022600256'") == [("scheduled",)]


def test_a_schedule_that_cannot_be_read_is_marked_failed_and_the_one_before_it_is_loaded(home: Path) -> None:
    paths, clock = database(home), FakeClock(FETCHED)
    good = save_2026(paths, clock)
    clock.advance(86400)
    bad = save_2026(paths, clock, b'{"leagueSchedule": {}}')
    clock.advance(86400)
    misfiled = save_2026(paths, clock, raw(SCHEDULE_2023))

    report = load_schedules(paths, 1, NOW)

    assert [load.file_id for load in report.loads] == [good]
    assert len(report.failures) == 2 and report.failures[0].endswith(
        "The file is filed under 2026-27 and holds the schedule of 2023."
    )
    marks = statuses(paths)
    assert marks[good] == ("parsed", "schedule", 1, None)
    assert marks[bad][:3] == ("failed", "schedule", 1) and "isn't a season's schedule" in marks[bad][3]
    assert marks[misfiled][0] == "failed"
    assert rows(paths, "SELECT DISTINCT season FROM core.games") == [(2026,)]
    # A failed file isn't tried again by the version that failed on it.
    assert load_schedules(paths, 1, NOW).failures == []


def test_a_game_the_schedule_no_longer_lists_is_removed_unless_it_has_rows_loaded(home: Path) -> None:
    paths, clock = database(home), FakeClock(FETCHED)
    save_2026(paths, clock)
    load_schedules(paths, 1, NOW)
    with visit(paths) as db, transaction(db):
        db.execute("UPDATE core.games SET load_status = 'full' WHERE game_id = '0022600253'")

    def drop_two(whole: Any) -> None:
        for day in whole["leagueSchedule"]["gameDates"]:
            day["games"] = [
                game for game in day["games"] if game["gameId"] not in ("0022600253", "0022600268")
            ]

    clock.advance(86400)
    save_2026(paths, clock, changed(raw(SCHEDULE_2026), drop_two))
    report = load_schedules(paths, 1, NOW)

    [load] = report.loads
    assert (load.games, load.removed, load.gone_but_loaded) == (67, 1, ["0022600253"])
    assert rows(paths, "SELECT count(*) FROM core.games") == [(68,)]
    assert rows(paths, "SELECT count(*) FROM core.games WHERE game_id = '0022600268'") == [(0,)]
    # Its two team rows went with it.
    assert rows(paths, "SELECT count(*), count(DISTINCT game_id) FROM core.team_games") == [(136, 68)]


def test_raising_the_version_reads_the_newest_schedule_again(home: Path) -> None:
    paths, clock = database(home), FakeClock(FETCHED)
    older = save_2026(paths, clock, without("0022600268"))
    clock.advance(86400)
    newest = save_2026(paths, clock)
    load_schedules(paths, 1, NOW)

    later = datetime(2026, 12, 1, tzinfo=UTC)
    report = load_schedules(paths, 2, later)

    assert [load.file_id for load in report.loads] == [newest] and report.superseded == 1
    assert statuses(paths)[newest] == ("parsed", "schedule", 2, None)
    assert statuses(paths)[older][:3] == ("skipped", "schedule", 2)
    assert rows(paths, "SELECT DISTINCT parser_version, loaded_at FROM core.games") == [(2, later)]
    assert load_schedules(paths, 2, later).loads == []


def a_game(game_id: str, home_team: int, arena: tuple[str, str], **change: Any) -> ScheduledGame:
    fields: dict[str, Any] = {
        "game_id": game_id,
        "season": 2023,
        "season_type": "regular",
        "is_cup": False,
        "game_date": date(2023, 11, 1),
        "tip_at": None,
        "home_team_id": home_team,
        "away_team_id": HEAT,
        "arena_name": arena[0],
        "arena_city": arena[1],
        "listed_neutral": False,
        "status": "scheduled",
        "home_score": None,
        "away_score": None,
        "extra": {},
    }
    return ScheduledGame(**(fields | change))


def test_a_game_is_at_a_neutral_site_when_it_is_away_from_the_home_teams_arena_of_that_season(
    home: Path,
) -> None:
    known = venues(database(home))
    crypto, frost_bank, moody = (
        ("Crypto.com Arena", "Los Angeles"),
        ("Frost Bank Center", "San Antonio"),
        ("Moody Center", "Austin"),
    )
    games = [
        # In 2023-24 the Clippers still shared the Lakers' building, whatever ref.teams says of today.
        a_game("0022300001", CLIPPERS, crypto),
        a_game("0022300002", CLIPPERS, crypto),
        a_game("0022300003", LAKERS, crypto),
        # The Spurs play two home games a season in Austin.
        a_game("0022300004", SPURS, frost_bank),
        a_game("0022300005", SPURS, frost_bank),
        a_game("0022300006", SPURS, frost_bank),
        a_game("0022300007", SPURS, moody),
        a_game("0022300008", SPURS, ("AT&T Center", "San Antonio")),
        # The schedule says so itself, from 2024-25.
        a_game("0022300009", LAKERS, crypto, listed_neutral=True),
        a_game("0062300001", LAKERS, ("T-Mobile Arena", "Las Vegas"), season_type="cup_final"),
        # A preseason game at home, one at a site ref.venues doesn't have, and a game with no arena yet.
        a_game("0012300001", SPURS, frost_bank, season_type="preseason"),
        a_game("0012300002", SPURS, ("Rogers Arena", "Vancouver"), season_type="preseason"),
        a_game("0022300010", SPURS, ("", "")),
        a_game("0022300011", SPURS, ("A New Dome", "San Antonio")),
        # A team with one listed home game at each of two arenas has its arena from ref.teams.
        a_game("0022300012", RAPTORS, ("T-Mobile Arena", "Las Vegas")),
        a_game("0022300013", RAPTORS, ("Scotiabank Arena", "Toronto")),
    ]
    file = ListedFile(7, "nba_stats", "scheduleleaguev2", "archive/x.json.gz", FETCHED, "pending", None, None)
    load = SeasonLoad(season="2023-24", file_id=7)

    made = game_rows(Schedule(2023, games), known, file, 1, NOW, load)

    assert {row[0]: (row[8], row[9]) for row in made} == {
        "0022300001": (CRYPTO, False),
        "0022300002": (CRYPTO, False),
        "0022300003": (CRYPTO, False),
        "0022300004": (FROST_BANK, False),
        "0022300005": (FROST_BANK, False),
        "0022300006": (FROST_BANK, False),
        "0022300007": (MOODY, True),
        # The same building under the name it had before.
        "0022300008": (FROST_BANK, False),
        "0022300009": (CRYPTO, True),
        "0062300001": (T_MOBILE, True),
        "0012300001": (FROST_BANK, False),
        "0012300002": (None, True),
        "0022300010": (None, False),
        "0022300011": (None, True),
        "0022300012": (T_MOBILE, True),
        "0022300013": (SCOTIABANK, False),
    }
    # An arena with no line is reported, apart from the preseason's sites, which are only counted.
    assert load.unmatched_arenas == Counter({"A New Dome, San Antonio": 1})
    assert load.unmatched_preseason_games == 1
    assert {row[13:] for row in made} == {(FETCHED, "{}", "nba_stats", 7, 1, NOW)}


def test_in_dev_the_schedule_is_read_from_the_live_archive_and_loaded_into_devs_database(home: Path) -> None:
    live = repo_paths(home, Environment.LIVE)
    kept = Archive(live, FakeClock(FETCHED)).save(
        Pull(source="nba_live", endpoint="scheduleleaguev2", season="2026-27"),
        Reply(content=raw(SCHEDULE_2026), extension="json"),
    )
    assert isinstance(kept, Saved)
    before = sorted((file.name, file.stat().st_mtime) for file in live.archive.rglob("*") if file.is_file())
    dev = repo_paths(home, Environment.DEV)
    migrate(dev)
    load_seeds(dev)
    assert sync(dev).added == 1

    report = load_schedules(dev, 1, NOW)

    assert [(load.file_id, load.games) for load in report.loads] == [(kept.companion.file_id, 69)]
    assert rows(dev, "SELECT count(*) FROM core.games") == [(69,)]
    assert statuses(dev) == {kept.companion.file_id: ("parsed", "schedule", 1, None)}
    # Nothing in the live folder was written, and live has no database at all.
    assert before == sorted(
        (file.name, file.stat().st_mtime) for file in live.archive.rglob("*") if file.is_file()
    )
    assert not live.database_file.exists()
