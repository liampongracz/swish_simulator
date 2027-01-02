"""The lineups loader: each team's versions in pregame.lineups, the actual lineup of a loaded game, and
the confirmed lineup recovered from its box score for a team whose own was never caught."""

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from swish.archive import ArchiveError
from swish.common import Paths
from swish.db import visit
from swish.parsers.builders import actual_lineups, recovered_lineups
from swish.parsers.builders.recovered_lineups import Recovered
from swish.parsers.errors import ParserError
from swish.parsers.load_lineups import LineupsReport, load_lineups
from swish.parsers.worklist import ListedFile, Record
from tests.helpers import FakeClock
from tests.parsers.helpers import (
    LINEUPS_ACTIVE_LIST,
    LINEUPS_CONFIRMED,
    LINEUPS_COPIES,
    LINEUPS_DAY,
    LINEUPS_EVENING,
    LINEUPS_FIRST_TIP,
    LINEUPS_LATE,
    LINEUPS_MORNING,
    changed,
    database,
    fetched_at,
    lineups_copy,
    rows,
    save,
    statuses,
)

PISTONS, MAGIC, CELTICS, WIZARDS, MAVERICKS, NUGGETS = (
    1610612765,
    1610612753,
    1610612738,
    1610612764,
    1610612742,
    1610612743,
)
PISTONS_MAGIC, CELTICS_WIZARDS, MAVERICKS_NUGGETS = "0022600052", "0022600053", "0022600054"
# The day's three games, with the tip the schedule gives each: 7, 8 and 10 PM Eastern.
GAMES = {
    PISTONS_MAGIC: (PISTONS, MAGIC, datetime(2026, 11, 25, 0, 0, tzinfo=UTC)),
    CELTICS_WIZARDS: (CELTICS, WIZARDS, datetime(2026, 11, 25, 1, 0, tzinfo=UTC)),
    MAVERICKS_NUGGETS: (MAVERICKS, NUGGETS, datetime(2026, 11, 25, 3, 0, tzinfo=UTC)),
}
# A run of the loader the morning after.
LATER = datetime(2026, 11, 25, 12, 0, tzinfo=UTC)

VERSIONS = (
    "SELECT game_id, team_id, lineup_type, known_at, count(*), count(*) FILTER (WHERE is_starter), "
    "count(*) FILTER (WHERE is_active), count(*) FILTER (WHERE NOT is_active) "
    "FROM pregame.lineups WHERE lineup_type <> 'actual' GROUP BY ALL ORDER BY team_id, known_at"
)


@pytest.fixture
def paths(tmp_path: Path) -> Paths:
    return database(tmp_path)


def schedule(
    paths: Paths, game_id: str, away: int, home: int, tip_at: datetime | None, day: date = LINEUPS_DAY
) -> None:
    """Put a game into core.games, as the schedule parser would."""
    row: dict[str, Any] = {
        "game_id": game_id,
        "season": 2026,
        "season_type": "regular",
        "is_cup": False,
        "game_date": day,
        "tip_at": tip_at,
        "home_team_id": home,
        "away_team_id": away,
        "is_neutral_site": False,
        "status": "scheduled",
        "schedule_known_at": LATER,
        "source": "nba_live",
        "source_file_id": 0,
        "parser_version": 1,
        "loaded_at": LATER,
    }
    marks = ", ".join("?" * len(row))
    with visit(paths) as db:
        db.execute(f"INSERT INTO core.games ({', '.join(row)}) VALUES ({marks})", list(row.values()))


def schedule_day(paths: Paths, *, without: str | None = None) -> None:
    for game_id, (away, home, tip_at) in GAMES.items():
        if game_id != without:
            schedule(paths, game_id, away, home, tip_at)


def save_copy(
    paths: Paths,
    stamp: str,
    content: bytes | None = None,
    *,
    at: datetime | None = None,
    day: date | None = LINEUPS_DAY,
    is_backfill: bool = False,
) -> int:
    """Save one copy of the lineups file as the collector would, at the time it was fetched."""
    return save(
        paths,
        FakeClock(at or fetched_at(stamp)),
        "daily_lineups",
        lineups_copy(stamp) if content is None else content,
        source="nba_lineups",
        season="2026-27",
        game_date=day,
        is_backfill=is_backfill,
    )


def save_day(paths: Paths) -> list[int]:
    return [save_copy(paths, stamp) for stamp in LINEUPS_COPIES]


def load(paths: Paths, now: datetime = LATER, version: int = 1) -> LineupsReport:
    return load_lineups(paths, version, now)


def versions(paths: Paths, team_id: int) -> list[tuple[Any, ...]]:
    """One team's versions: type, when known, players, starters, active and inactive."""
    return [
        (kind, known_at.astimezone(UTC), *counts)
        for _, team, kind, known_at, *counts in rows(paths, VERSIONS)
        if team == team_id
    ]


def test_a_teams_entry_is_written_each_time_it_changes(paths: Paths) -> None:
    schedule_day(paths)
    files = save_day(paths)

    report = load(paths)

    assert (report.days, report.copies, report.rows) == (1, 5, 205)
    assert report.versions == {"expected": 9, "confirmed": 7}
    assert not report.failures and not report.left_out and not report.waiting
    morning, active_list, confirmed, first_tip, late = (fetched_at(stamp) for stamp in LINEUPS_COPIES)
    # The Pistons: the expected five, the active list, the confirmed five, and a change to it at the tip.
    assert versions(paths, PISTONS) == [
        ("expected", morning, 5, 5, 0, 0),
        ("expected", active_list, 18, 5, 13, 5),
        ("confirmed", confirmed, 18, 5, 12, 6),
        ("confirmed", first_tip, 18, 5, 12, 6),
    ]
    # The Magic's entry didn't change at the tip, so it has no version from then.
    assert versions(paths, MAGIC) == [
        ("expected", morning, 5, 5, 0, 0),
        ("expected", active_list, 17, 5, 12, 5),
        ("confirmed", confirmed, 17, 5, 12, 5),
    ]
    assert versions(paths, CELTICS) == [
        ("expected", morning, 5, 5, 0, 0),
        ("expected", first_tip, 17, 5, 13, 4),
        ("confirmed", late, 17, 5, 13, 4),
    ]
    assert versions(paths, WIZARDS) == [
        ("expected", morning, 5, 5, 0, 0),
        ("confirmed", first_tip, 18, 5, 13, 5),
    ]
    assert versions(paths, NUGGETS) == [("expected", morning, 5, 5, 0, 0), ("confirmed", late, 17, 5, 14, 3)]
    # A version's rows name the first copy that shows it.
    assert rows(
        paths,
        "SELECT DISTINCT source_file_id, source, is_backfill, parser_version, loaded_at = ? "
        "FROM pregame.lineups WHERE team_id = ? ORDER BY 1",
        LATER,
        MAGIC,
    ) == [(file_id, "nba_lineups", False, 1, True) for file_id in files[:3]]
    assert all(status[:3] == ("parsed", "lineups", 1) for status in statuses(paths).values())


def test_a_row_says_whether_the_player_starts_and_whether_he_is_active(paths: Paths) -> None:
    schedule_day(paths)
    save_day(paths)
    load(paths)
    # Cade Cunningham was in the expected and the confirmed five, and Isaiah Joe started in his place.
    assert rows(
        paths,
        "SELECT player_id, lineup_type, is_starter, is_active FROM pregame.lineups "
        "WHERE team_id = ? AND player_id IN (1630595, 1630198) ORDER BY known_at, player_id",
        PISTONS,
    ) == [
        (1630595, "expected", True, None),
        (1630198, "expected", False, True),
        (1630595, "expected", True, True),
        (1630198, "confirmed", False, True),
        (1630595, "confirmed", True, True),
        (1630198, "confirmed", True, True),
        (1630595, "confirmed", False, True),
    ]


def test_a_second_run_reads_nothing_and_a_new_copy_reads_its_day_again(paths: Paths) -> None:
    schedule_day(paths)
    for stamp in LINEUPS_COPIES[:3]:
        save_copy(paths, stamp)
    first = load(paths)
    assert (first.copies, first.rows) == (3, 5 * 6 + 18 + 17 + 18 + 17)
    before = rows(paths, "SELECT * FROM pregame.lineups ORDER BY ALL")

    again = load(paths, LATER + timedelta(hours=1))
    assert (again.days, again.copies, again.rows) == (0, 0, 0)
    assert rows(paths, "SELECT * FROM pregame.lineups ORDER BY ALL") == before

    save_copy(paths, LINEUPS_FIRST_TIP)
    save_copy(paths, LINEUPS_LATE)
    more = load(paths, LATER + timedelta(hours=2))
    # Every copy of the day is read again, and the day's rows are the same as from one run.
    assert (more.days, more.copies, more.rows) == (1, 5, 205)
    assert len(rows(paths, "SELECT * FROM pregame.lineups")) == 205


def test_a_higher_version_reads_every_day_again(paths: Paths) -> None:
    schedule_day(paths)
    save_day(paths)
    load(paths)
    report = load(paths, version=2)
    assert (report.days, report.copies, report.rows) == (1, 5, 205)
    assert rows(paths, "SELECT DISTINCT parser_version FROM pregame.lineups") == [(2,)]


def test_a_copy_that_cant_be_read_is_failed_and_the_others_are_loaded(paths: Paths) -> None:
    schedule_day(paths)
    save_copy(paths, LINEUPS_MORNING)
    bad = save_copy(paths, LINEUPS_ACTIVE_LIST, b"<html>Access Denied</html>")
    save_copy(paths, LINEUPS_CONFIRMED)

    report = load(paths)

    assert (report.copies, len(report.failures)) == (2, 1)
    assert "The file isn't JSON" in report.failures[0]
    assert statuses(paths)[bad][0] == "failed"
    # The Pistons go from the morning's five to the confirmed one.
    assert [kind for kind, *_ in versions(paths, PISTONS)] == ["expected", "confirmed"]
    # The failed copy isn't read again while the parser's version stands.
    again = load(paths, LATER + timedelta(hours=1))
    assert (again.days, again.copies, again.failures) == (0, 0, [])


def test_a_game_that_isnt_on_the_schedule_is_left_out(paths: Paths) -> None:
    schedule_day(paths, without=MAVERICKS_NUGGETS)
    files = save_day(paths)

    report = load(paths)

    assert report.left_out == {MAVERICKS_NUGGETS: 5}
    assert report.waiting == 0
    assert rows(paths, "SELECT count(*) FROM pregame.lineups WHERE game_id = ?", MAVERICKS_NUGGETS) == [(0,)]
    assert report.rows == 205 - 23 - 22
    assert statuses(paths)[files[0]] == (
        "parsed",
        "lineups",
        1,
        f"Left out, not on the schedule: {MAVERICKS_NUGGETS}.",
    )


def test_a_game_of_today_that_isnt_on_the_schedule_is_waited_for(paths: Paths) -> None:
    schedule_day(paths, without=MAVERICKS_NUGGETS)
    files = save_day(paths)
    # A run on the day itself, at 10 PM Eastern.
    tonight = datetime(2026, 11, 25, 3, 0, tzinfo=UTC)

    report = load(paths, tonight)

    assert report.waiting == 5
    assert report.rows == 205 - 23 - 22
    assert all(statuses(paths)[file_id][0] == "pending" for file_id in files)

    # The schedule catches up, and the next run has the game.
    schedule(paths, MAVERICKS_NUGGETS, *GAMES[MAVERICKS_NUGGETS])
    report = load(paths, tonight + timedelta(minutes=5))
    assert (report.waiting, report.rows, report.left_out) == (0, 205, {})
    assert all(statuses(paths)[file_id][0] == "parsed" for file_id in files)


def test_a_team_that_isnt_in_the_game_fails_the_copy(paths: Paths) -> None:
    schedule(paths, PISTONS_MAGIC, PISTONS, CELTICS, GAMES[PISTONS_MAGIC][2])
    file_id = save_copy(paths, LINEUPS_MORNING)

    report = load(paths)

    assert report.rows == 0
    assert f"lists team {MAGIC} in game {PISTONS_MAGIC}" in report.failures[0]
    assert statuses(paths)[file_id][0] == "failed"


def test_a_copy_with_no_day_fails(paths: Paths) -> None:
    schedule_day(paths)
    file_id = save_copy(paths, LINEUPS_MORNING, day=None)
    report = load(paths)
    assert "doesn't say which day" in report.failures[0]
    assert statuses(paths)[file_id][0] == "failed"


def test_an_empty_schedule_stops_the_run(paths: Paths) -> None:
    save_copy(paths, LINEUPS_MORNING)
    with pytest.raises(ParserError, match="swish parse schedule"):
        load(paths)
    # With nothing to read there is nothing to stop.
    assert load(database(paths.home / "another")).days == 0


def test_a_backfilled_copy_is_known_from_20_minutes_before_the_tip(paths: Paths) -> None:
    schedule_day(paths)
    # Fetched a week later: the file as the day left it.
    file_id = save_copy(paths, LINEUPS_LATE, at=datetime(2026, 12, 1, 9, 0, tzinfo=UTC), is_backfill=True)

    report = load(paths)

    assert report.versions == {"confirmed": 6}
    assert versions(paths, PISTONS) == [
        ("confirmed", GAMES[PISTONS_MAGIC][2] - timedelta(minutes=20), 18, 5, 12, 6)
    ]
    assert versions(paths, NUGGETS) == [
        ("confirmed", GAMES[MAVERICKS_NUGGETS][2] - timedelta(minutes=20), 17, 5, 14, 3)
    ]
    assert rows(paths, "SELECT DISTINCT is_backfill, source_file_id FROM pregame.lineups") == [
        (True, file_id)
    ]


def test_a_backfilled_copy_fills_only_what_the_days_own_copies_missed(paths: Paths) -> None:
    schedule_day(paths)
    # The collector caught the first game's confirmed fives and then stopped.
    for stamp in (LINEUPS_MORNING, LINEUPS_ACTIVE_LIST, LINEUPS_CONFIRMED):
        save_copy(paths, stamp)
    save_copy(paths, LINEUPS_LATE, at=datetime(2026, 12, 1, 9, 0, tzinfo=UTC), is_backfill=True)

    load(paths)

    confirmed = fetched_at(LINEUPS_CONFIRMED)
    assert [(kind, known_at) for kind, known_at, *_ in versions(paths, PISTONS)][2:] == [
        ("confirmed", confirmed)
    ]
    assert rows(
        paths,
        "SELECT game_id, count(DISTINCT team_id) FROM pregame.lineups WHERE is_backfill "
        "GROUP BY ALL ORDER BY 1",
    ) == [(CELTICS_WIZARDS, 2), (MAVERICKS_NUGGETS, 2)]
    assert versions(paths, CELTICS)[-1] == (
        "confirmed",
        GAMES[CELTICS_WIZARDS][2] - timedelta(minutes=20),
        17,
        5,
        13,
        4,
    )


@pytest.mark.parametrize("starters", [0, 4])
def test_a_backfilled_copy_with_no_confirmed_five_leaves_the_team_to_the_box_score(
    paths: Paths, starters: int
) -> None:
    schedule_day(paths)

    def fewer(whole: Any) -> None:
        [game] = [game for game in whole["games"] if game["gameId"] == PISTONS_MAGIC]
        starting = [one for one in game["awayTeam"]["players"] if one["position"]]
        for one in starting[starters:]:
            one["position"] = ""

    at = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
    save_copy(paths, LINEUPS_LATE, changed(lineups_copy(LINEUPS_LATE), fewer), at=at, is_backfill=True)
    [(listed,)] = rows(paths, "SELECT count(*) FROM pregame.lineups")
    for player_id in (1, 2, 3):
        player_game(paths, PISTONS_MAGIC, PISTONS, player_id, True, "played", LATER)

    report = load(paths)

    assert listed == 0
    assert report.versions == {"confirmed": 5} and report.recovered == Recovered(1, 3)
    before = GAMES[PISTONS_MAGIC][2] - timedelta(minutes=20)
    assert versions(paths, PISTONS) == [("confirmed", before, 3, 3, 3, 0)]
    assert load(paths).recovered == Recovered(0, 0)


def unreadable(monkeypatch: pytest.MonkeyPatch, *file_ids: int) -> None:
    """Have the archive give every copy but these."""
    content = Record.content

    def reading(self: Record, file: ListedFile) -> bytes:
        if file.file_id in file_ids:
            raise ArchiveError("The file can't be opened.")
        return content(self, file)

    monkeypatch.setattr(Record, "content", reading)


EVERYTHING = "SELECT * FROM pregame.lineups ORDER BY ALL"


def test_a_day_whose_copies_cant_be_read_again_keeps_its_rows(
    paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    schedule_day(paths)
    copies = save_day(paths)
    load(paths)
    before, marks = rows(paths, EVERYTHING), statuses(paths)

    with monkeypatch.context() as broken:
        unreadable(broken, *copies)
        report = load(paths, version=2)

    assert (report.copies, report.rows, len(report.failures)) == (0, 0, 5)
    assert (rows(paths, EVERYTHING), statuses(paths)) == (before, marks)
    # They are still to read by the new version, and the next run does.
    assert load(paths, version=2).copies == 5
    assert rows(paths, "SELECT DISTINCT parser_version FROM pregame.lineups") == [(2,)]


def test_a_copy_that_cant_be_read_again_keeps_the_versions_it_showed_first(
    paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    schedule_day(paths)
    first, *_, last = [save_copy(paths, stamp) for stamp in LINEUPS_COPIES[:-1]]
    load(paths)
    of_first = f"SELECT * FROM pregame.lineups WHERE source_file_id = {first} ORDER BY ALL"
    before, kinds = rows(paths, of_first), [one[:2] for one in versions(paths, PISTONS)]
    assert before
    new = save_copy(paths, LINEUPS_COPIES[-1])

    with monkeypatch.context() as broken:
        unreadable(broken, first)
        report = load(paths)

    assert len(report.failures) == 1
    assert rows(paths, of_first) == before
    assert {statuses(paths)[file_id][0] for file_id in (first, last, new)} == {"parsed"}
    # Each version is still known from the copy that showed it first.
    assert set(kinds) <= {one[:2] for one in versions(paths, PISTONS)}


def test_an_older_backfilled_copy_that_cant_be_read_again_gives_way_to_a_newer_one(
    paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    schedule_day(paths)
    at = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
    older = save_copy(paths, LINEUPS_LATE, at=at, is_backfill=True)
    load(paths)
    newer = save_copy(paths, LINEUPS_LATE, at=at + timedelta(days=1), is_backfill=True)

    unreadable(monkeypatch, older)
    load(paths)

    # Both date a team's five 20 minutes before the tip.
    assert rows(paths, "SELECT DISTINCT source_file_id FROM pregame.lineups") == [(newer,)]


def test_a_backfilled_copy_of_a_game_with_no_tip_time_is_left(paths: Paths) -> None:
    schedule(paths, PISTONS_MAGIC, PISTONS, MAGIC, None)
    save_copy(paths, LINEUPS_LATE, at=datetime(2026, 12, 1, 9, 0, tzinfo=UTC), is_backfill=True)
    report = load(paths)
    assert report.rows == 0 and report.left_out == {CELTICS_WIZARDS: 1, MAVERICKS_NUGGETS: 1}


def test_a_changed_copy_of_another_day_leaves_this_days_rows_alone(paths: Paths) -> None:
    schedule_day(paths)
    save_day(paths)
    schedule(
        paths,
        "0022600253",
        1610612752,
        1610612761,
        datetime(2026, 11, 18, 0, 30, tzinfo=UTC),
        date(2026, 11, 17),
    )
    load(paths)

    def one_game(whole: Any) -> None:
        whole["games"] = whole["games"][:1]

    save_copy(
        paths,
        LINEUPS_EVENING,
        changed(lineups_copy(LINEUPS_EVENING), one_game),
        at=datetime(2026, 11, 18, 0, 10, tzinfo=UTC),
        day=date(2026, 11, 17),
    )
    report = load(paths, LATER + timedelta(hours=1))
    assert (report.days, report.copies, report.rows) == (1, 1, 34)
    assert rows(paths, "SELECT count(*) FROM pregame.lineups") == [(205 + 34,)]


def player_game(
    paths: Paths, game_id: str, team_id: int, player_id: int, starter: bool, status: str, at: datetime
) -> None:
    rows(
        paths,
        "INSERT INTO core.player_games (game_id, player_id, team_id, is_starter, status, source, "
        "source_file_id, parser_version, loaded_at) VALUES (?, ?, ?, ?, ?, 'nba_stats', 77, 1, ?) "
        "RETURNING 1",
        game_id,
        player_id,
        team_id,
        starter,
        status,
        at,
    )


ACTUAL = (
    "SELECT player_id, team_id, is_starter, is_active, known_at, is_backfill, source, source_file_id "
    "FROM pregame.lineups WHERE lineup_type = 'actual' AND game_id = ? ORDER BY player_id"
)


def test_a_loaded_game_gets_its_actual_lineup_from_the_box_score(paths: Paths) -> None:
    schedule_day(paths)
    tip = GAMES[PISTONS_MAGIC][2]
    for player_id, team_id, starter, status in (
        (1, PISTONS, True, "played"),
        (2, PISTONS, False, "played"),
        (3, PISTONS, False, "dnp_coach"),
        (4, PISTONS, False, "inactive"),
        (5, MAGIC, True, "played"),
        (6, MAGIC, False, "not_with_team"),
    ):
        player_game(paths, PISTONS_MAGIC, team_id, player_id, starter, status, LATER)

    report = load(paths)

    assert report.built == actual_lineups.Built(1, 6)
    assert [(*row[:4], row[4].astimezone(UTC), *row[5:]) for row in rows(paths, ACTUAL, PISTONS_MAGIC)] == [
        (1, PISTONS, True, True, tip, False, "nba_stats", 77),
        (2, PISTONS, False, True, tip, False, "nba_stats", 77),
        (3, PISTONS, False, True, tip, False, "nba_stats", 77),
        (4, PISTONS, False, False, tip, False, "nba_stats", 77),
        (5, MAGIC, True, True, tip, False, "nba_stats", 77),
        (6, MAGIC, False, False, tip, False, "nba_stats", 77),
    ]
    # Nothing is written again until the box score is.
    assert actual_lineups.build(paths, 1, LATER + timedelta(hours=1)) == actual_lineups.Built(0, 0)


def test_the_actual_lineup_follows_the_box_score(paths: Paths) -> None:
    schedule_day(paths)
    player_game(paths, PISTONS_MAGIC, PISTONS, 1, True, "played", LATER)
    player_game(paths, CELTICS_WIZARDS, CELTICS, 9, True, "played", LATER)
    actual_lineups.build(paths, 1, LATER)

    # The first game is loaded again with another starter, and the second is no longer loaded.
    rows(paths, "DELETE FROM core.player_games RETURNING 1")
    player_game(paths, PISTONS_MAGIC, PISTONS, 2, True, "played", LATER + timedelta(hours=2))
    built = actual_lineups.build(paths, 1, LATER + timedelta(hours=3))

    assert built == actual_lineups.Built(1, 1)
    assert rows(paths, "SELECT game_id, player_id FROM pregame.lineups") == [(PISTONS_MAGIC, 2)]


def test_an_actual_lineup_with_no_tip_time_is_known_from_the_end_of_the_day(paths: Paths) -> None:
    schedule(paths, PISTONS_MAGIC, PISTONS, MAGIC, None)
    player_game(paths, PISTONS_MAGIC, PISTONS, 1, True, "played", LATER)
    actual_lineups.build(paths, 1, LATER)
    [(known_at,)] = rows(paths, "SELECT known_at FROM pregame.lineups")
    # Midnight Eastern at the end of 24 November.
    assert known_at.astimezone(UTC) == datetime(2026, 11, 25, 5, 0, tzinfo=UTC)


def test_the_file_and_the_box_score_sit_side_by_side(paths: Paths) -> None:
    schedule_day(paths)
    save_day(paths)
    player_game(paths, PISTONS_MAGIC, PISTONS, 1630198, True, "played", LATER)
    load(paths)
    # Loading the day again leaves the actual lineup in place, by the new version of the parser.
    load(paths, version=2)
    assert rows(
        paths,
        "SELECT lineup_type, parser_version, count(*) FROM pregame.lineups WHERE player_id = 1630198 "
        "GROUP BY ALL ORDER BY 1",
    ) == [("actual", 2, 1), ("confirmed", 2, 2), ("expected", 2, 1)]


# The confirmed lineup recovered from the box score.

RECOVERED = (
    "SELECT team_id, player_id, is_starter, is_active, known_at, is_backfill, source, source_file_id "
    "FROM pregame.lineups WHERE lineup_type = 'confirmed' AND source <> 'nba_lineups' AND game_id = ? "
    "ORDER BY team_id, player_id"
)
RECOVERED_FOR = (
    "SELECT DISTINCT game_id, team_id FROM pregame.lineups "
    "WHERE lineup_type = 'confirmed' AND source <> 'nba_lineups' ORDER BY ALL"
)


def test_a_team_whose_five_the_file_never_had_gets_one_from_the_box_score(paths: Paths) -> None:
    schedule_day(paths)
    for player_id, team_id, starter, status in (
        (1, PISTONS, True, "played"),
        (2, PISTONS, False, "played"),
        (3, PISTONS, False, "dnp_coach"),
        (4, PISTONS, False, "inactive"),
        (5, MAGIC, True, "played"),
        (6, MAGIC, False, "not_with_team"),
    ):
        player_game(paths, PISTONS_MAGIC, team_id, player_id, starter, status, LATER)

    report = load(paths)

    assert report.recovered == Recovered(2, 6)
    # It is dated 20 minutes before the tip and marked as a backfill. Who dressed is active.
    before = GAMES[PISTONS_MAGIC][2] - timedelta(minutes=20)
    found = [(*row[:4], row[4].astimezone(UTC), *row[5:]) for row in rows(paths, RECOVERED, PISTONS_MAGIC)]
    assert found == [
        (MAGIC, 5, True, True, before, True, "nba_stats", 77),
        (MAGIC, 6, False, False, before, True, "nba_stats", 77),
        (PISTONS, 1, True, True, before, True, "nba_stats", 77),
        (PISTONS, 2, False, True, before, True, "nba_stats", 77),
        (PISTONS, 3, False, True, before, True, "nba_stats", 77),
        (PISTONS, 4, False, False, before, True, "nba_stats", 77),
    ]
    # Nothing is written again until the box score is.
    assert recovered_lineups.build(paths, 1, LATER + timedelta(hours=1)) == Recovered(0, 0)
    assert load(paths, LATER + timedelta(hours=2)).recovered == Recovered(0, 0)


def test_a_five_the_file_had_before_the_tip_isnt_recovered(paths: Paths) -> None:
    schedule_day(paths)
    # The collector caught the first game's confirmed fives and then stopped.
    for stamp in (LINEUPS_MORNING, LINEUPS_ACTIVE_LIST, LINEUPS_CONFIRMED):
        save_copy(paths, stamp)
    player_game(paths, PISTONS_MAGIC, PISTONS, 1, True, "played", LATER)
    player_game(paths, CELTICS_WIZARDS, CELTICS, 9, True, "played", LATER)

    report = load(paths)

    assert report.recovered == Recovered(1, 1)
    assert rows(paths, RECOVERED_FOR) == [(CELTICS_WIZARDS, CELTICS)]


def test_a_five_the_file_first_showed_after_the_tip_is_recovered(paths: Paths) -> None:
    schedule_day(paths)
    # The collector ran in the morning, and again 17 minutes before the last game's tip: the first
    # two games had tipped by then, and the third's fives were confirmed in time.
    for stamp in (LINEUPS_MORNING, LINEUPS_LATE):
        save_copy(paths, stamp)
    for game_id, team_id in (
        (PISTONS_MAGIC, PISTONS),
        (CELTICS_WIZARDS, CELTICS),
        (MAVERICKS_NUGGETS, NUGGETS),
    ):
        player_game(paths, game_id, team_id, 1, True, "played", LATER)

    load(paths)

    assert rows(paths, RECOVERED_FOR) == [(PISTONS_MAGIC, PISTONS), (CELTICS_WIZARDS, CELTICS)]
    # The file's own late version stays beside it, with the time it was really seen.
    late = [known_at for kind, known_at, *_ in versions(paths, PISTONS) if kind == "confirmed"]
    assert late == [GAMES[PISTONS_MAGIC][2] - timedelta(minutes=20), fetched_at(LINEUPS_LATE)]


def test_a_recovered_lineup_follows_the_box_score(paths: Paths) -> None:
    schedule_day(paths)
    player_game(paths, PISTONS_MAGIC, PISTONS, 1, True, "played", LATER)
    player_game(paths, CELTICS_WIZARDS, CELTICS, 9, True, "played", LATER)
    assert recovered_lineups.build(paths, 1, LATER) == Recovered(2, 2)

    # The first game is loaded again with another starter, and the second is no longer loaded.
    rows(paths, "DELETE FROM core.player_games RETURNING 1")
    player_game(paths, PISTONS_MAGIC, PISTONS, 2, True, "played", LATER + timedelta(hours=2))
    built = recovered_lineups.build(paths, 1, LATER + timedelta(hours=3))

    assert built == Recovered(1, 1)
    assert rows(paths, "SELECT game_id, player_id FROM pregame.lineups") == [(PISTONS_MAGIC, 2)]


def moved(paths: Paths, game_id: str, tip_at: datetime | None) -> None:
    rows(paths, "UPDATE core.games SET tip_at = ? WHERE game_id = ? RETURNING 1", tip_at, game_id)


def test_raising_the_version_writes_the_lineups_from_the_box_score_again(paths: Paths) -> None:
    schedule_day(paths)
    player_game(paths, PISTONS_MAGIC, PISTONS, 1, True, "played", LATER)
    load(paths)

    report = load(paths, version=2)

    assert (report.built, report.recovered) == (actual_lineups.Built(1, 1), Recovered(1, 1))
    assert rows(paths, "SELECT DISTINCT parser_version FROM pregame.lineups") == [(2,)]
    report = load(paths, version=2)
    assert (report.built, report.recovered) == (actual_lineups.Built(0, 0), Recovered(0, 0))


def test_the_lineups_from_the_box_score_follow_the_games_tip(paths: Paths) -> None:
    schedule_day(paths)
    player_game(paths, PISTONS_MAGIC, PISTONS, 1, True, "played", LATER)
    player_game(paths, CELTICS_WIZARDS, CELTICS, 9, True, "played", LATER)
    load(paths)
    dated = "SELECT lineup_type, known_at FROM pregame.lineups WHERE game_id = ? ORDER BY 1"

    tip = GAMES[PISTONS_MAGIC][2] + timedelta(minutes=30)
    moved(paths, PISTONS_MAGIC, tip)
    report = load(paths)
    assert (report.built, report.recovered) == (actual_lineups.Built(1, 1), Recovered(1, 1))
    assert [(kind, at.astimezone(UTC)) for kind, at in rows(paths, dated, PISTONS_MAGIC)] == [
        ("actual", tip),
        ("confirmed", tip - timedelta(minutes=20)),
    ]

    # With no tip time a game has no moment to date a recovered lineup by.
    moved(paths, PISTONS_MAGIC, None)
    report = load(paths)
    assert (report.built, report.recovered) == (actual_lineups.Built(1, 1), Recovered(0, 0))
    assert [(kind, at.astimezone(UTC)) for kind, at in rows(paths, dated, PISTONS_MAGIC)] == [
        ("actual", datetime(2026, 11, 25, 5, 0, tzinfo=UTC))
    ]
    report = load(paths)
    assert (report.built, report.recovered) == (actual_lineups.Built(0, 0), Recovered(0, 0))


def test_a_game_with_no_tip_time_has_no_recovered_lineup(paths: Paths) -> None:
    schedule(paths, PISTONS_MAGIC, PISTONS, MAGIC, None)
    player_game(paths, PISTONS_MAGIC, PISTONS, 1, True, "played", LATER)
    assert recovered_lineups.build(paths, 1, LATER) == Recovered(0, 0)
    assert rows(paths, "SELECT count(*) FROM pregame.lineups") == [(0,)]


def test_a_backfilled_copy_of_the_file_takes_the_place_of_a_recovered_lineup(paths: Paths) -> None:
    schedule_day(paths)
    player_game(paths, PISTONS_MAGIC, PISTONS, 1, True, "played", LATER)
    assert load(paths).recovered == Recovered(1, 1)
    # A week later the file for the day is fetched, as the day left it. Its rows are dated the same.
    save_copy(paths, LINEUPS_LATE, at=datetime(2026, 12, 1, 9, 0, tzinfo=UTC), is_backfill=True)

    report = load(paths, datetime(2026, 12, 1, 12, 0, tzinfo=UTC))

    assert report.recovered == Recovered(0, 0)
    assert rows(paths, RECOVERED_FOR) == []
    assert versions(paths, PISTONS) == [
        ("confirmed", GAMES[PISTONS_MAGIC][2] - timedelta(minutes=20), 18, 5, 12, 6)
    ]
