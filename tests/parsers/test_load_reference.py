"""The reference loader: ref.players, ref.roster_pulls and ref.player_seasons from the reference files."""

import json
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from swish.common import Paths
from swish.parsers.load_reference import load_reference
from tests.helpers import FakeClock
from tests.parsers.helpers import NOW, changed, database, raw, rows, save, statuses

INDEX = "nba_stats/playerindex_some_players"
DRAFT = "nba_stats/drafthistory_some_picks"
COMBINE = "nba_stats/draftcombinestats_2024-25"
ROSTER = "nba_stats/commonteamroster_1610612747_2024-25"
DETAILS = "nba_stats/commonplayerinfo_1629029"
TOTALS = "nba_stats/leaguedashplayerstats_2026-27_some_players"

LUKA, LEBRON, SABONIS, BRADLEY, ZELLER, KNECHT, JOKIC = 1629029, 2544, 717, 76233, 202545, 1642261, 203999
# On the saved roster, and cut from the saved player index.
BRONNY, JEMISON = 1642355, 1641998

DECEMBER = datetime(2026, 12, 1, 11, tzinfo=UTC)
PLAYER = (
    "SELECT full_name, birth_date, height_in, weight_lb, wingspan_in, position, draft_year, draft_round, "
    "draft_pick, first_season, source_file_id FROM ref.players WHERE player_id = ?"
)


def save_file(paths: Paths, clock: FakeClock, name: str, content: bytes | None = None) -> int:
    content = content or raw(name)
    if name == INDEX:
        return save(paths, clock, "playerindex", content, season="2026-27")
    if name == DRAFT:
        return save(paths, clock, "drafthistory", content)
    if name == COMBINE:
        return save(paths, clock, "draftcombinestats", content, season="2024-25")
    if name == ROSTER:
        return save(paths, clock, "commonteamroster", content, season="2024-25", label="LAL")
    if name == DETAILS:
        return save(paths, clock, "commonplayerinfo", content, label="1629029")
    return save(paths, clock, "leaguedashplayerstats", content, season="2026-27")


def players(paths: Paths) -> list[tuple[Any, ...]]:
    return rows(paths, "SELECT * EXCLUDE (loaded_at) FROM ref.players ORDER BY player_id")


def test_the_players_come_from_the_leagues_lists_with_birth_dates_from_the_rosters(home: Path) -> None:
    paths, clock = database(home), FakeClock(DECEMBER)
    index, draft, combine, roster = (
        save_file(paths, clock, name) for name in (INDEX, DRAFT, COMBINE, ROSTER)
    )

    report = load_reference(paths, 1, NOW)

    assert (report.players, report.players_changed, report.with_birth_date) == (31, 31, 17)
    assert (report.files_parsed, report.files_skipped, report.failures, report.missing) == (4, 0, [], [])
    assert statuses(paths) == dict.fromkeys((index, draft, combine, roster), ("parsed", "reference", 1, None))

    # Size, position and first season from the index, the draft from the history, the birth date from
    # the roster, and the wingspan from the combine.
    assert rows(paths, PLAYER, KNECHT) == [
        ("Dalton Knecht", date(2001, 4, 19), 77, 215, 81.0, "F", 2024, 1, 17, 2024, index)
    ]
    assert rows(paths, PLAYER, LEBRON) == [
        ("LeBron James", date(1984, 12, 30), 81, 250, None, "F", 2003, 1, 1, 2003, index)
    ]
    # No roster in the archive lists him, so nothing gives his birth date.
    assert rows(paths, PLAYER, JOKIC) == [
        ("Nikola Jokić", None, 83, 284, None, "C", 2014, 2, 41, 2015, index)
    ]
    # Drafted twice: the later draft. A pick of 1965 has a year and no number. One was never drafted.
    assert rows(paths, PLAYER, SABONIS)[0][6:9] == (1986, 1, 24)
    assert rows(paths, PLAYER, BRADLEY)[0][6:9] == (1965, None, None)
    assert rows(paths, PLAYER, ZELLER)[0][6:9] == (None, None, None)

    # Two players the index doesn't list yet: all that is known of them is what the roster says, with
    # the draft history's and the combine's word where they have one.
    assert rows(paths, PLAYER, BRONNY) == [
        ("Bronny James", date(2004, 10, 6), 75, 210, 79.25, "G", 2024, 2, 55, None, roster)
    ]
    assert rows(paths, PLAYER, JEMISON) == [
        ("Trey Jemison III", date(1999, 11, 28), 83, 270, None, "C", None, None, None, None, roster)
    ]
    assert rows(paths, "SELECT DISTINCT source, parser_version, loaded_at FROM ref.players") == [
        ("nba_stats", 1, NOW)
    ]

    # Nothing is left to read, so a second run does nothing.
    again = load_reference(paths, 1, datetime(2027, 1, 1, tzinfo=UTC))
    assert (again.players, again.players_changed, again.files_parsed) == (31, 0, 0)
    assert rows(paths, "SELECT DISTINCT loaded_at FROM ref.players") == [(NOW,)]


def test_files_read_a_few_at_a_time_give_the_same_players_as_all_of_them_at_once(
    home: Path, tmp_path: Path
) -> None:
    def with_bronny(whole: Any) -> None:
        # A later index that lists him, a little heavier than the roster had him.
        table = whole["resultSets"][0]
        row = list(table["rowSet"][0])
        for column, value in (
            ("PERSON_ID", BRONNY),
            ("PLAYER_FIRST_NAME", "Bronny"),
            ("PLAYER_LAST_NAME", "James"),
            ("HEIGHT", "6-3"),
            ("WEIGHT", "215"),
            ("POSITION", None),
            ("FROM_YEAR", "2024"),
        ):
            row[table["headers"].index(column)] = value
        table["rowSet"].append(row)

    def a_year_older(whole: Any) -> None:
        # A later roster that corrects one birth date.
        table = whole["resultSets"][0]
        for row in table["rowSet"]:
            if row[table["headers"].index("PLAYER_ID")] == LEBRON:
                row[table["headers"].index("BIRTH_DATE")] = "DEC 30, 1983"

    steps: list[list[tuple[str, bytes | None]]] = [
        [(ROSTER, None)],
        [(INDEX, None), (DRAFT, None)],
        [(DETAILS, None), (COMBINE, None)],
        [(ROSTER, changed(raw(ROSTER), a_year_older))],
        [(INDEX, changed(raw(INDEX), with_bronny))],
    ]

    def run(home: Path, one_step_at_a_time: bool) -> list[tuple[Any, ...]]:
        paths, clock = database(home), FakeClock(DECEMBER)
        for step in steps:
            for name, content in step:
                clock.advance(3600)
                save_file(paths, clock, name, content)
            if one_step_at_a_time:
                assert load_reference(paths, 1, NOW).failures == []
        assert load_reference(paths, 1, NOW).failures == []
        return players(paths)

    step_by_step = run(home, one_step_at_a_time=True)
    at_once = run(tmp_path / "second" / "NBA_SIM", one_step_at_a_time=False)

    assert step_by_step == at_once and len(at_once) == 31
    by_id = {row[0]: row for row in at_once}
    # The newest roster's birth date, and the index's word once it lists a player the roster named first.
    assert by_id[LEBRON][2] == date(1983, 12, 30)
    assert by_id[BRONNY][1:11] == ("Bronny James", date(2004, 10, 6), 75, 215, 79.25, None, 2024, 2, 55, 2024)
    assert by_id[LUKA][2] == date(1999, 2, 28)


def test_an_older_copy_of_a_league_list_is_skipped_and_one_that_cannot_be_read_is_passed_over(
    home: Path,
) -> None:
    paths, clock = database(home), FakeClock(DECEMBER)
    old = save_file(paths, clock, INDEX)
    clock.advance(7 * 86400)
    good = save_file(paths, clock, INDEX)
    turned_down = save(paths, clock, "playerindex", b"{}", season="2026-27", rejected="it lists no players")
    clock.advance(7 * 86400)
    bad = save_file(paths, clock, INDEX, b'{"resultSets": []}')

    report = load_reference(paths, 1, NOW)

    assert (
        report.players == 29
        and len(report.failures) == 1
        and "has no PlayerIndex table" in report.failures[0]
    )
    assert report.missing == ["the draft history"]
    marks = statuses(paths)
    assert marks[good] == ("parsed", "reference", 1, None)
    assert marks[old] == ("skipped", "reference", 1, f"A newer player index was read: file {good}.")
    assert marks[bad][:3] == ("failed", "reference", 1)
    assert marks[turned_down] == ("skipped", None, None, "it lists no players")
    assert rows(paths, "SELECT DISTINCT source_file_id FROM ref.players") == [(good,)]
    # With no draft history, the index's own draft columns stand.
    assert rows(paths, PLAYER, LEBRON)[0][6:9] == (2003, 1, 1)

    # Raising the version reads the files again, the failed one too.
    report = load_reference(paths, 2, NOW)
    assert len(report.failures) == 1 and report.players_changed == 29
    assert statuses(paths)[good] == ("parsed", "reference", 2, None)
    assert rows(paths, "SELECT DISTINCT parser_version FROM ref.players") == [(2,)]


def test_a_roster_that_cannot_be_read_fails_alone(home: Path) -> None:
    paths, clock = database(home), FakeClock(DECEMBER)
    index = save_file(paths, clock, INDEX)
    bad = save_file(paths, clock, ROSTER, b"not JSON")
    clock.advance(60)
    good = save_file(paths, clock, ROSTER)

    report = load_reference(paths, 1, NOW)

    assert len(report.failures) == 1 and report.with_birth_date == 17
    marks = statuses(paths)
    assert (marks[index][0], marks[good][0], marks[bad][0]) == ("parsed", "parsed", "failed")


def test_a_roster_fetched_live_is_kept_with_its_fetch_time_and_one_fetched_long_after_isnt(
    home: Path,
) -> None:
    paths, clock = database(home), FakeClock(DECEMBER)
    # A past season's roster, fetched by the backfill: it shows the team at the season's end.
    save(paths, clock, "commonteamroster", raw(ROSTER), season="2024-25", label="LAL", is_backfill=True)
    clock.advance(3600)
    live = save_file(paths, clock, ROSTER)
    fetched = clock.now()

    def without_bronny(whole: Any) -> None:
        table = whole["resultSets"][0]
        column = table["headers"].index("PLAYER_ID")
        table["rowSet"] = [row for row in table["rowSet"] if row[column] != BRONNY]

    clock.advance(86400)
    next_day = save_file(paths, clock, ROSTER, changed(raw(ROSTER), without_bronny))

    report = load_reference(paths, 1, NOW)

    assert (report.roster_pulls, report.roster_pull_rows, report.failures) == (2, 33, [])
    pulls = (
        "SELECT source_file_id, known_at, count(*), bool_or(player_id = ?) FROM ref.roster_pulls GROUP BY ALL"
    )
    assert sorted(rows(paths, pulls, BRONNY)) == [
        (live, fetched, 17, True),
        (next_day, clock.now(), 16, False),
    ]
    assert rows(
        paths, "SELECT DISTINCT team_id, source, parser_version, loaded_at FROM ref.roster_pulls"
    ) == [(1610612747, "nba_stats", 1, NOW)]

    # Reading the rosters again, as after the parser's version is raised, gives the same rows.
    before = rows(paths, "SELECT * EXCLUDE (parser_version, loaded_at) FROM ref.roster_pulls ORDER BY ALL")
    again = load_reference(paths, 2, NOW)
    assert (again.roster_pulls, again.roster_pull_rows) == (2, 33)
    assert (
        rows(paths, "SELECT * EXCLUDE (parser_version, loaded_at) FROM ref.roster_pulls ORDER BY ALL")
        == before
    )
    assert rows(paths, "SELECT DISTINCT parser_version FROM ref.roster_pulls") == [(2,)]


def test_a_roster_with_no_players_between_seasons_is_read_and_leaves_no_row(home: Path) -> None:
    paths, clock = database(home), FakeClock(datetime(2027, 7, 1, 11, tzinfo=UTC))
    index = save_file(paths, clock, INDEX)
    empty = changed(raw(ROSTER), lambda whole: whole["resultSets"][0]["rowSet"].clear())
    roster = save_file(paths, clock, ROSTER, empty)

    report = load_reference(paths, 1, NOW)

    assert (report.failures, report.roster_pulls, report.roster_pull_rows) == ([], 1, 0)
    assert {mark[0] for mark in statuses(paths).values()} == {"parsed"} and len(statuses(paths)) == 2
    assert {index, roster} == set(statuses(paths))
    assert rows(paths, "SELECT count(*) FROM ref.roster_pulls") == [(0,)]


def test_a_roster_that_names_two_teams_fails(home: Path) -> None:
    paths, clock = database(home), FakeClock(DECEMBER)

    def two_teams(whole: Any) -> None:
        table = whole["resultSets"][0]
        table["rowSet"][0][table["headers"].index("TeamID")] = 1610612738

    bad = save_file(paths, clock, ROSTER, changed(raw(ROSTER), two_teams))

    report = load_reference(paths, 1, NOW)

    assert report.roster_pulls == 0
    assert statuses(paths)[bad][:3] == ("failed", "reference", 1)
    assert rows(paths, "SELECT count(*) FROM ref.roster_pulls") == [(0,)]


def test_only_a_season_that_was_over_when_its_totals_were_fetched_is_loaded(home: Path) -> None:
    paths, clock = database(home), FakeClock(DECEMBER)
    during = save_file(paths, clock, TOTALS)

    report = load_reference(paths, 1, NOW)
    assert report.seasons_loaded == [] and report.files_skipped == 1
    assert statuses(paths)[during] == (
        "skipped",
        "reference",
        1,
        "The 2026-27 season wasn't over when this was fetched.",
    )
    assert rows(paths, "SELECT count(*) FROM ref.player_seasons") == [(0,)]

    def more_games(whole: Any) -> None:
        table = whole["resultSets"][0]
        for row in table["rowSet"]:
            row[table["headers"].index("GP")] = 70

    # The same file again once the season has ended, twice, the second with its final numbers.
    clock.time = datetime(2027, 7, 1, 11, tzinfo=UTC)
    after = save_file(paths, clock, TOTALS)
    clock.advance(7 * 86400)
    final = save_file(paths, clock, TOTALS, changed(raw(TOTALS), more_games))
    later = datetime(2027, 7, 9, tzinfo=UTC)

    report = load_reference(paths, 1, later)

    assert (report.seasons_loaded, report.season_rows) == ([2026], 10)
    marks = statuses(paths)
    assert marks[final] == ("parsed", "reference", 1, None)
    assert marks[after] == (
        "skipped",
        "reference",
        1,
        f"A newer copy of the 2026-27 totals was read: file {final}.",
    )
    [line] = rows(paths, "SELECT * FROM ref.player_seasons WHERE player_id = ?", LUKA)
    assert line[:5] == (LUKA, 2026, 27.0, 70, line[4]) and round(line[4], 1) == 690.7
    assert json.loads(line[5])["pts"] == 681 and len(json.loads(line[5])) == 16
    assert line[6:] == ("nba_stats", final, 1, later)
    assert rows(paths, "SELECT count(*), count(DISTINCT player_id) FROM ref.player_seasons") == [(10, 10)]

    # A file filed under one season that holds another is refused, and the season's rows stay.
    clock.advance(86400)
    misfiled = save_file(
        paths, clock, TOTALS, changed(raw(TOTALS), lambda whole: whole["parameters"].update(Season="2025-26"))
    )
    report = load_reference(paths, 1, later)
    assert report.seasons_loaded == [] and "holds the totals of 2025" in report.failures[0]
    assert statuses(paths)[misfiled][0] == "failed"
    assert rows(paths, "SELECT count(*) FROM ref.player_seasons WHERE season = 2026") == [(10,)]


def test_when_the_newest_totals_hold_another_season_the_copy_before_them_is_loaded(home: Path) -> None:
    paths, clock = database(home), FakeClock(datetime(2027, 7, 1, 11, tzinfo=UTC))
    oldest = save_file(paths, clock, TOTALS)
    clock.advance(86400)
    good = save_file(paths, clock, TOTALS)
    clock.advance(86400)
    misfiled = save_file(
        paths, clock, TOTALS, changed(raw(TOTALS), lambda whole: whole["parameters"].update(Season="2025-26"))
    )

    report = load_reference(paths, 1, clock.now())

    assert (report.seasons_loaded, report.season_rows, len(report.failures)) == ([2026], 10, 1)
    assert {file_id: mark[0] for file_id, mark in statuses(paths).items()} == {
        oldest: "skipped",
        good: "parsed",
        misfiled: "failed",
    }
    assert rows(paths, "SELECT DISTINCT season, source_file_id FROM ref.player_seasons") == [(2026, good)]
