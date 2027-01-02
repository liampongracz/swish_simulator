"""The injury report loader: each report's rows in pregame.injury_reports, tied to a game and a team."""

from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from swish.common import Paths
from swish.db import visit
from swish.parsers import load_injuries
from swish.parsers.errors import ParserError
from swish.parsers.load_injuries import Known, known_from, load_injury_reports, resolve
from swish.parsers.sources.injury_reports import EASTERN, Entry, Report
from swish.parsers.worklist import ListedFile
from tests.helpers import FakeClock
from tests.parsers.helpers import (
    NOW,
    REPORT_2022,
    REPORT_2024,
    REPORT_2026,
    database,
    injury_report,
    injury_rows,
    rows,
    save,
    statuses,
    team_names,
)

FETCHED = datetime(2026, 12, 2, 7, 33, tzinfo=UTC)
REPORT_AT = datetime(2026, 5, 7, 18, 0, tzinfo=EASTERN)

# The four games on the saved report of 7 May 2026, with a game ID for each.
GAMES = {
    "CLE@DET": ("0042500201", date(2026, 5, 7)),
    "LAL@OKC": ("0042500211", date(2026, 5, 7)),
    "NYK@PHI": ("0042500222", date(2026, 5, 8)),
    "SAS@MIN": ("0042500232", date(2026, 5, 8)),
}

# Every team as the reports print it. All 30 were seen in the reports of six seasons.
PRINTED_TEAMS = [
    "Atlanta Hawks",
    "Boston Celtics",
    "Brooklyn Nets",
    "Charlotte Hornets",
    "Chicago Bulls",
    "Cleveland Cavaliers",
    "Dallas Mavericks",
    "Denver Nuggets",
    "Detroit Pistons",
    "Golden State Warriors",
    "Houston Rockets",
    "Indiana Pacers",
    "LA Clippers",
    "Los Angeles Lakers",
    "Memphis Grizzlies",
    "Miami Heat",
    "Milwaukee Bucks",
    "Minnesota Timberwolves",
    "New Orleans Pelicans",
    "New York Knicks",
    "Oklahoma City Thunder",
    "Orlando Magic",
    "Philadelphia 76ers",
    "Phoenix Suns",
    "Portland Trail Blazers",
    "Sacramento Kings",
    "San Antonio Spurs",
    "Toronto Raptors",
    "Utah Jazz",
    "Washington Wizards",
]


def team(paths: Paths, name: str) -> int:
    team_id = team_names(paths).team_id("nba_injury", name)
    assert team_id is not None
    return team_id


def schedule(paths: Paths, matchup: str, game_id: str, day: date, loaded_at: datetime = NOW) -> None:
    """Put a game into core.games, as the schedule parser would."""
    away, home = (team(paths, code) for code in matchup.split("@"))
    row: dict[str, Any] = {
        "game_id": game_id,
        "season": 2025,
        "season_type": "playoffs",
        "is_cup": False,
        "game_date": day,
        "home_team_id": home,
        "away_team_id": away,
        "is_neutral_site": False,
        "status": "scheduled",
        "schedule_known_at": NOW,
        "source": "nba_live",
        "source_file_id": 0,
        "parser_version": 1,
        "loaded_at": loaded_at,
    }
    marks = ", ".join("?" * len(row))
    with visit(paths) as db:
        db.execute(f"INSERT INTO core.games ({', '.join(row)}) VALUES ({marks})", list(row.values()))


def schedule_all(paths: Paths, but: str | None = None, loaded_at: datetime = NOW) -> None:
    for matchup, (game_id, day) in GAMES.items():
        if matchup != but:
            schedule(paths, matchup, game_id, day, loaded_at)


def save_report(paths: Paths, clock: FakeClock, name: str = REPORT_2026, content: bytes | None = None) -> int:
    """Save a report as the injury report collector files it. Returns its file ID."""
    day = date.fromisoformat(name.split("_")[2])
    return save(
        paths,
        clock,
        "injury_report",
        injury_report(name) if content is None else content,
        source="nba_injury",
        season="2025-26",
        label=f"report-{name.split('_')[3]}",
        params={"report": name.split("_")[3]},
        game_date=day,
        extension="pdf",
    )


def loaded(paths: Paths) -> list[tuple[Any, ...]]:
    return rows(
        paths,
        "SELECT game_id, team_id, player_name_raw, status, reason, reason_category, source_file_id "
        "FROM pregame.injury_reports ORDER BY game_id, team_id, player_name_raw",
    )


def test_every_team_the_reports_print_is_in_the_seed_file(home: Path) -> None:
    paths = database(home)
    assert len({team(paths, name) for name in PRINTED_TEAMS}) == 30


def test_a_report_becomes_a_row_for_each_player_and_for_each_team_that_hasnt_filed(home: Path) -> None:
    paths = database(home)
    schedule_all(paths)
    file_id = save_report(paths, FakeClock(FETCHED))

    report = load_injury_reports(paths, 1, NOW)

    assert (report.files, report.loaded, report.rows) == (1, 1, 16)
    assert (report.not_submitted, report.rows_joined) == (1, 1)
    assert not report.left_out and not report.waiting and not report.uncategorized and not report.failures
    assert report.read_seconds > 0 and report.slowest_seconds > 0
    # Every row the PDF prints, tied to its game and its team.
    wanted = sorted(
        (GAMES[matchup][0], team(paths, name), player, status, reason or None)
        for _, _, matchup, name, player, status, reason in injury_rows(REPORT_2026)
    )
    assert [row[:5] for row in loaded(paths)] == wanted
    assert rows(
        paths,
        "SELECT DISTINCT report_at, player_id, source, source_file_id, parser_version, loaded_at "
        "FROM pregame.injury_reports",
    ) == [(REPORT_AT, None, "nba_injury", file_id, 1, NOW)]
    assert statuses(paths)[file_id] == ("parsed", "injury_reports", 1, None)


def test_each_reason_gets_its_category_and_a_team_that_hasnt_filed_has_none(home: Path) -> None:
    paths = database(home)
    schedule_all(paths)
    save_report(paths, FakeClock(FETCHED))
    load_injury_reports(paths, 1, NOW)
    found = {(player, category) for _, _, player, _, _, category, _ in loaded(paths)}
    assert ("Merrill, Sam", "injury") in found
    assert ("Robinson, Mitchell", "illness") in found
    assert ("", None) in found
    assert {category for _, category in found} == {"injury", "illness", None}


def test_rows_of_a_game_that_isnt_on_the_schedule_are_left_out_and_the_file_says_so(home: Path) -> None:
    paths = database(home)
    schedule_all(paths, but="SAS@MIN")
    file_id = save_report(paths, FakeClock(FETCHED))

    report = load_injury_reports(paths, 1, NOW)

    assert (report.loaded, report.rows) == (1, 12)
    assert report.left_out == {"2026-05-08 SAS@MIN": 4}
    assert not report.waiting
    assert GAMES["SAS@MIN"][0] not in {row[0] for row in loaded(paths)}
    note = "Left out, not on the schedule: 2026-05-08 SAS@MIN (4 rows)."
    assert statuses(paths)[file_id] == ("parsed", "injury_reports", 1, note)


def test_a_report_with_a_game_that_may_still_be_put_on_the_schedule_is_read_again(home: Path) -> None:
    paths = database(home)
    # The evening of 7 May: the game of 8 May is tomorrow's, and the schedule is this morning's.
    that_evening = datetime(2026, 5, 7, 18, 30, tzinfo=EASTERN)
    an_hour = timedelta(hours=1)
    schedule_all(paths, but="SAS@MIN", loaded_at=that_evening - 12 * an_hour)
    file_id = save_report(paths, FakeClock(that_evening))

    report = load_injury_reports(paths, 1, that_evening)
    assert (report.loaded, report.rows, len(report.waiting)) == (1, 12, 1)
    note = "Left out, not on the schedule: 2026-05-08 SAS@MIN (4 rows)."
    assert statuses(paths)[file_id] == ("pending", "injury_reports", 1, note)

    # No schedule has been loaded since, so the report isn't read.
    assert load_injury_reports(paths, 1, that_evening + an_hour).files == 0

    # The next morning's schedule doesn't have the game either. The report is read again, and still waits.
    next_morning = that_evening + 12 * an_hour
    rows(paths, "UPDATE core.games SET loaded_at = ? RETURNING game_id", next_morning)
    report = load_injury_reports(paths, 1, next_morning + an_hour)
    assert (report.rows, len(report.waiting)) == (12, 1)
    assert statuses(paths)[file_id][0] == "pending"
    assert load_injury_reports(paths, 1, next_morning + 2 * an_hour).files == 0

    # The one after that has it.
    schedule(paths, "SAS@MIN", *GAMES["SAS@MIN"], loaded_at=next_morning + 3 * an_hour)
    report = load_injury_reports(paths, 1, next_morning + 4 * an_hour)
    assert (report.rows, report.waiting, report.left_out) == (16, [], {})
    assert len(loaded(paths)) == 16
    assert statuses(paths)[file_id] == ("parsed", "injury_reports", 1, None)


def test_once_the_day_has_passed_a_game_that_never_came_is_left_out_for_good(home: Path) -> None:
    paths = database(home)
    # The game is on the report for 8 May, and that morning's schedule doesn't have it.
    schedule_all(paths, but="SAS@MIN", loaded_at=datetime(2026, 5, 8, 6, 0, tzinfo=EASTERN))
    file_id = save_report(paths, FakeClock(datetime(2026, 5, 7, 18, 30, tzinfo=EASTERN)))
    load_injury_reports(paths, 1, datetime(2026, 5, 8, 23, 0, tzinfo=EASTERN))
    assert statuses(paths)[file_id][0] == "pending"

    # The next morning's doesn't either, and the day has passed.
    morning = datetime(2026, 5, 9, 6, 0, tzinfo=EASTERN)
    rows(paths, "UPDATE core.games SET loaded_at = ? RETURNING game_id", morning)
    report = load_injury_reports(paths, 1, morning + timedelta(minutes=5))
    assert (report.files, report.waiting) == (1, [])
    note = "Left out, not on the schedule: 2026-05-08 SAS@MIN (4 rows)."
    assert statuses(paths)[file_id] == ("parsed", "injury_reports", 1, note)
    assert load_injury_reports(paths, 1, NOW).files == 0


def test_of_two_copies_of_a_report_the_one_fetched_last_is_loaded(home: Path) -> None:
    paths = database(home)
    schedule_all(paths)
    clock = FakeClock(FETCHED)
    first = save_report(paths, clock)
    clock.advance(60)
    second = save_report(paths, clock)

    report = load_injury_reports(paths, 1, NOW)
    assert (report.files, report.loaded, report.rows, report.older_copies) == (2, 1, 16, 1)
    assert {row[6] for row in loaded(paths)} == {second}
    assert statuses(paths)[first] == (
        "skipped",
        "injury_reports",
        1,
        f"A newer copy of this report is loaded: file {second}.",
    )
    assert statuses(paths)[second][0] == "parsed"

    # A third copy, fetched later still, takes the report over on a later run.
    clock.advance(60)
    third = save_report(paths, clock)
    report = load_injury_reports(paths, 1, NOW)
    assert (report.loaded, report.older_copies) == (1, 1)
    assert {row[6] for row in loaded(paths)} == {third}
    assert len(loaded(paths)) == 16
    assert statuses(paths)[second][0] == "skipped"

    # A copy fetched before the one that is loaded changes nothing, whenever it turns up.
    late = save_report(paths, FakeClock(FETCHED - timedelta(hours=1)))
    report = load_injury_reports(paths, 1, NOW)
    assert (report.loaded, report.older_copies) == (0, 1)
    assert {row[6] for row in loaded(paths)} == {third}
    assert statuses(paths)[late][0] == "skipped"


def meanwhile(monkeypatch: pytest.MonkeyPatch, do: Callable[[], Any]) -> None:
    """Have something happen once, while the next run reads its first report outside the database."""
    read, left = load_injuries.read_file, [do]

    def reading(content: bytes) -> load_injuries.Read:
        if left:
            left.pop()()
        return read(content)

    monkeypatch.setattr(load_injuries, "read_file", reading)


def test_a_report_another_run_loads_from_a_newer_copy_meanwhile_is_left_to_it(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = database(home)
    schedule_all(paths)
    clock = FakeClock(FETCHED)
    first = save_report(paths, clock)
    clock.advance(60)
    newer: list[int] = []

    def react_lane() -> None:
        newer.append(save_report(paths, clock))
        load_injury_reports(paths, 1, NOW)

    meanwhile(monkeypatch, react_lane)
    report = load_injury_reports(paths, 1, NOW + timedelta(minutes=5))

    assert (report.files, report.loaded, report.rows, report.games) == (1, 0, 0, set())
    assert {row[6] for row in loaded(paths)} == set(newer) and len(loaded(paths)) == 16
    assert {file_id: mark[0] for file_id, mark in statuses(paths).items()} == {
        first: "skipped",
        newer[0]: "parsed",
    }


def test_a_newer_copy_loaded_meanwhile_is_not_replaced_by_an_older_one_that_is_still_to_read(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = database(home)
    schedule_all(paths)
    clock = FakeClock(FETCHED)
    first = save_report(paths, clock)
    load_injury_reports(paths, 1, NOW)
    clock.advance(60)
    newer: list[int] = []

    def react_lane_before_the_deploy() -> None:
        newer.append(save_report(paths, clock))
        load_injury_reports(paths, 1, NOW)

    # The first copy is read again, by a newer version of the parser than the other run has.
    meanwhile(monkeypatch, react_lane_before_the_deploy)
    report = load_injury_reports(paths, 2, NOW)

    assert (report.loaded, report.older_copies) == (0, 1)
    assert {row[6] for row in loaded(paths)} == set(newer) and len(loaded(paths)) == 16
    why = f"A newer copy of this report is loaded: file {newer[0]}."
    assert statuses(paths)[first] == ("skipped", "injury_reports", 2, why)
    assert statuses(paths)[newer[0]] == ("parsed", "injury_reports", 1, None)


def test_a_file_that_cant_be_read_is_marked_failed_and_the_others_are_loaded(home: Path) -> None:
    paths = database(home)
    schedule_all(paths)
    clock = FakeClock(FETCHED)
    bad = save_report(paths, clock, content=b"<html>Not found</html>")
    clock.advance(60)
    good = save_report(paths, clock)

    report = load_injury_reports(paths, 1, NOW)

    assert (report.files, report.loaded, report.rows) == (2, 1, 16)
    [failure] = report.failures
    assert failure.endswith("The report can't be opened as a PDF: No /Root object! - Is this really a PDF?.")
    status, parser, version, note = statuses(paths)[bad]
    assert (status, parser, version) == ("failed", "injury_reports", 1)
    assert note.startswith("The report can't be opened as a PDF")
    assert statuses(paths)[good][0] == "parsed"
    # A failed file isn't tried again until the parser's version is raised.
    assert load_injury_reports(paths, 1, NOW).files == 0
    assert load_injury_reports(paths, 2, NOW).files == 2


def test_raising_the_version_reads_every_report_again(home: Path) -> None:
    paths = database(home)
    schedule_all(paths)
    save_report(paths, FakeClock(FETCHED))
    load_injury_reports(paths, 1, NOW)
    assert load_injury_reports(paths, 1, NOW).files == 0

    later = NOW + timedelta(days=1)
    report = load_injury_reports(paths, 2, later)
    assert (report.loaded, report.rows) == (1, 16)
    assert rows(paths, "SELECT DISTINCT parser_version, loaded_at FROM pregame.injury_reports") == [
        (2, later)
    ]


def test_a_limit_reads_the_oldest_reports_first_and_says_how_many_are_left(home: Path) -> None:
    paths = database(home)
    schedule_all(paths)
    clock = FakeClock(FETCHED)
    saved = []
    for name in (REPORT_2022, REPORT_2024, REPORT_2026):
        saved.append(save_report(paths, clock, name))
        clock.advance(60)

    report = load_injury_reports(paths, 1, NOW, limit=2)
    assert (report.files, report.left, report.rows) == (2, 1, 0)
    # The two older reports are of games this database doesn't have, so every row is left out.
    assert sum(report.left_out.values()) == 25 + 19
    assert [statuses(paths)[file_id][0] for file_id in saved] == ["parsed", "parsed", "pending"]

    report = load_injury_reports(paths, 1, NOW, limit=2)
    assert (report.files, report.left, report.rows) == (1, 0, 16)


def test_a_long_work_list_is_read_by_several_processes(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(load_injuries, "POOL_FROM", 2)
    paths = database(home)
    schedule_all(paths)
    clock = FakeClock(FETCHED)
    for name in (REPORT_2022, REPORT_2024, REPORT_2026):
        save_report(paths, clock, name)
        clock.advance(60)

    report = load_injury_reports(paths, 1, NOW, workers=2)

    assert (report.files, report.loaded, report.rows) == (3, 3, 16)
    assert len(loaded(paths)) == 16


def test_with_no_schedule_loaded_nothing_is_read(home: Path) -> None:
    paths = database(home)
    file_id = save_report(paths, FakeClock(FETCHED))
    with pytest.raises(ParserError, match=r"core\.games is empty\. Run `swish parse schedule` first\."):
        load_injury_reports(paths, 1, NOW)
    assert statuses(paths)[file_id][0] == "pending"


# --- tying a report's rows to games and teams

FILE = ListedFile(
    7, "nba_injury", "injury_report", "nba_injury/injury_report/x.pdf", FETCHED, "pending", None, None
)


def entry(**change: Any) -> Entry:
    whole: dict[str, Any] = {
        "game_date": date(2026, 5, 7),
        "game_time": "07:00 (ET)",
        "away_code": "CLE",
        "home_code": "DET",
        "team_name": "Cleveland Cavaliers",
        "player_name": "Merrill, Sam",
        "status": "out",
        "reason": "Rest",
    }
    return Entry(**(whole | change))


def known(home: Path) -> Known:
    paths = database(home)
    schedule_all(paths)
    with visit(paths) as db:
        return known_from(db)


def a_report(*entries: Entry) -> Report:
    return Report(report_at=REPORT_AT, layout="gembox", pages=1, entries=entries)


def test_a_team_that_isnt_one_of_the_games_two_fails_the_report(home: Path) -> None:
    with pytest.raises(ParserError, match='lists the team "Boston Celtics" under CLE@DET on 2026-05-07'):
        resolve(a_report(entry(team_name="Boston Celtics")), known(home), FILE, 1, NOW)


def test_a_team_name_the_seed_file_doesnt_know_fails_the_report(home: Path) -> None:
    with pytest.raises(ParserError, match='lists the team "Cleveland Cadavers" under CLE@DET'):
        resolve(a_report(entry(team_name="Cleveland Cadavers")), known(home), FILE, 1, NOW)


def test_a_team_code_the_seed_file_doesnt_know_fails_the_report(home: Path) -> None:
    with pytest.raises(ParserError, match=r'"XYZ" has no line in database/seeds/ref\.team_names\.csv'):
        resolve(a_report(entry(away_code="XYZ")), known(home), FILE, 1, NOW)


def test_a_player_listed_twice_for_a_team_fails_the_report(home: Path) -> None:
    with pytest.raises(ParserError, match='lists "Merrill, Sam" twice for CLE@DET on 2026-05-07'):
        resolve(a_report(entry(), entry(status="questionable")), known(home), FILE, 1, NOW)


def test_a_game_between_sides_that_arent_nba_teams_is_left_out_and_never_waited_for(home: Path) -> None:
    all_star = entry(
        game_date=date(2027, 2, 14),
        away_code="UNK",
        home_code="UNK",
        team_name="Non-NBA Team",
        player_name="",
    )
    found = resolve(a_report(all_star, all_star, entry()), known(home), FILE, 1, NOW)
    assert len(found.rows) == 1
    assert found.left_out == {"2027-02-14 UNK@UNK": 2}
    assert not found.may_come


def test_the_two_teams_must_be_the_right_way_round(home: Path) -> None:
    turned = entry(away_code="DET", home_code="CLE")
    found = resolve(a_report(turned), known(home), FILE, 1, NOW)
    assert found.rows == []
    assert found.left_out == {"2026-05-07 DET@CLE": 1}


def test_a_reason_no_keyword_fits_is_kept_with_no_category_and_counted(home: Path) -> None:
    entries = (
        entry(reason="Jury Duty"),
        entry(player_name="Mobley, Evan", reason="-"),
        entry(player_name="Allen, Jarrett", reason=None),
    )
    found = resolve(a_report(*entries), known(home), FILE, 1, NOW)
    assert [(row[6], row[7]) for row in found.rows] == [("Jury Duty", None), ("-", None), (None, None)]
    assert found.uncategorized == {"Jury Duty": 1}
