"""The referee loader: each version of the page in pregame.referee_assignments, and the crews of the
games no page lists."""

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from swish.common import EASTERN, Paths
from swish.db import visit
from swish.parsers.builders import referee_assignments
from swish.parsers.errors import ParserError
from swish.parsers.load_referees import load_referees
from swish.parsers.names import OfficialNames
from tests.helpers import FakeClock
from tests.parsers.helpers import (
    NOW,
    REFEREE_PAGE_EMPTY,
    database,
    referee_page,
    rows,
    save,
    statuses,
    team_names,
)

DAY = date(2026, 12, 2)
# The collector's polls of that morning, in UTC: before the crews were posted, and after.
EARLY = datetime(2026, 12, 2, 13, 45, 3, tzinfo=UTC)
POSTED = datetime(2026, 12, 2, 14, 45, 2, tzinfo=UTC)
# A run of the loader after the day has passed.
LATER = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)

# The 11 games of the saved page, as the page names the teams.
GAMES = [
    "Memphis @ Detroit",
    "Denver @ Philadelphia",
    "Charlotte @ Boston",
    "Orlando @ Dallas",
    "New York @ Milwaukee",
    "L.A. Lakers @ New Orleans",
    "Brooklyn @ Oklahoma City",
    "Sacramento @ Phoenix",
    "Minnesota @ LA Clippers",
    "Indiana @ Atlanta",
    "Toronto @ San Antonio",
]


def game_id(place: int) -> str:
    return f"00226003{place:02d}"


def schedule(paths: Paths, matchup: str, new_id: str, day: date = DAY, loaded_at: datetime = NOW) -> None:
    """Put a game into core.games, as the schedule parser would."""
    names = team_names(paths)
    away, home = (names.team_id("nba_officials", name) for name in matchup.split(" @ "))
    assert away is not None and home is not None
    row: dict[str, Any] = {
        "game_id": new_id,
        "season": 2026,
        "season_type": "regular",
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


def schedule_all(paths: Paths, but: str | None = None) -> None:
    for place, matchup in enumerate(GAMES):
        if matchup != but:
            schedule(paths, matchup, game_id(place))


def official(paths: Paths, official_id: int, name: str, number: int | None) -> None:
    """Put an official into ref.officials, as the officials builder would."""
    with visit(paths) as db:
        db.execute(
            "INSERT INTO ref.officials VALUES (?, ?, ?, 2021, 'nba_stats', 0, 1, ?)",
            [official_id, name, number, NOW],
        )


def worked(paths: Paths, game: str, official_id: int, name: str, number: int) -> None:
    """Put an official into a game's box score, as the games loader would."""
    with visit(paths) as db:
        db.execute(
            "INSERT INTO core.game_officials (game_id, official_id, full_name, jersey_num, source, "
            "source_file_id, parser_version, loaded_at) VALUES (?, ?, ?, ?, 'nba_stats', 77, 1, ?)",
            [game, official_id, name, number, NOW],
        )


def save_page(paths: Paths, fetched: datetime, content: bytes | None = None) -> int:
    return save(
        paths,
        FakeClock(fetched),
        "referee_assignments",
        referee_page() if content is None else content,
        source="nba_officials",
        season="2026-27",
        game_date=DAY,
        extension="html",
    )


def loaded(paths: Paths, where: str = "NOT is_backfill") -> list[tuple[Any, ...]]:
    return rows(
        paths,
        "SELECT game_id, official_name_raw, jersey_num, role, official_id, known_at "
        f"FROM pregame.referee_assignments WHERE {where} ORDER BY game_id, role, official_name_raw",
    )


def test_a_page_becomes_a_row_for_each_official_of_each_game(home: Path) -> None:
    paths = database(home)
    schedule_all(paths)
    official(paths, 1830, "Scott Foster", 48)
    file_id = save_page(paths, POSTED)

    report = load_referees(paths, 1, LATER)

    assert (report.pages, report.with_crews, report.rows) == (1, 1, 33)
    assert not report.left_out and not report.waiting and not report.failures
    found = loaded(paths)
    assert len(found) == 33
    assert found[:3] == [
        (game_id(0), "Scott Foster", 48, "crew_chief", 1830, POSTED),
        (game_id(0), "Ray Acosta", 54, "referee", None, POSTED),
        (game_id(0), "Nate Cearley", 84, "umpire", None, POSTED),
    ]
    # The Lakers at New Orleans and Minnesota at the Clippers, by the names the page uses.
    assert {name for game, name, *_ in found if game == game_id(5)} == {
        "Josh Tiven",
        "Jonathan Sterling",
        "JD Ralls",
    }
    assert {name for game, name, *_ in found if game == game_id(8)} == {
        "Tre Maddox",
        "Mousa Dagher",
        "Phenizee Ransom",
    }
    assert rows(
        paths,
        "SELECT DISTINCT is_backfill, source, source_file_id, parser_version, loaded_at "
        "FROM pregame.referee_assignments",
    ) == [(False, "nba_officials", file_id, 1, LATER)]
    assert statuses(paths)[file_id] == ("parsed", "referees", 1, None)
    assert report.built is not None
    assert len(report.built.unmatched) == 32


def test_every_saved_version_is_loaded_and_one_from_before_the_crews_has_no_rows(home: Path) -> None:
    paths = database(home)
    schedule_all(paths)
    early = save_page(paths, EARLY, referee_page(REFEREE_PAGE_EMPTY))
    first = save_page(paths, POSTED)
    second = save_page(paths, POSTED + timedelta(hours=3))

    report = load_referees(paths, 1, LATER)

    assert (report.pages, report.with_crews, report.rows) == (3, 2, 66)
    assert rows(
        paths,
        "SELECT source_file_id, known_at, count(*) FROM pregame.referee_assignments GROUP BY ALL ORDER BY 1",
    ) == [(first, POSTED, 33), (second, POSTED + timedelta(hours=3), 33)]
    assert [statuses(paths)[file_id][0] for file_id in (early, first, second)] == ["parsed"] * 3
    assert load_referees(paths, 1, LATER).pages == 0


def test_a_game_that_isnt_on_the_schedule_is_left_out_and_the_file_says_so(home: Path) -> None:
    paths = database(home)
    schedule_all(paths, but="Toronto @ San Antonio")
    file_id = save_page(paths, POSTED)

    report = load_referees(paths, 1, LATER)

    assert report.rows == 30
    assert report.left_out == {"2026-12-02 Toronto @ San Antonio": 1}
    assert not report.waiting
    note = "Left out, not on the schedule: 2026-12-02 Toronto @ San Antonio."
    assert statuses(paths)[file_id] == ("parsed", "referees", 1, note)


def test_on_the_day_itself_a_page_with_a_game_that_isnt_on_the_schedule_is_read_again(home: Path) -> None:
    paths = database(home)
    schedule_all(paths, but="Toronto @ San Antonio")
    file_id = save_page(paths, POSTED)
    that_morning = datetime(2026, 12, 2, 10, 0, tzinfo=EASTERN)

    report = load_referees(paths, 1, that_morning)
    assert (report.rows, len(report.waiting)) == (30, 1)
    assert statuses(paths)[file_id][0] == "pending"

    # A minute later nothing has changed, and the page isn't read.
    a_minute = timedelta(minutes=1)
    assert load_referees(paths, 1, that_morning + a_minute).pages == 0
    assert len(loaded(paths)) == 30

    schedule(paths, "Toronto @ San Antonio", game_id(10), loaded_at=that_morning + 2 * a_minute)
    report = load_referees(paths, 1, that_morning + 3 * a_minute)
    assert (report.rows, report.waiting) == (33, [])
    assert len(loaded(paths)) == 33
    assert statuses(paths)[file_id] == ("parsed", "referees", 1, None)


def test_a_team_the_seed_file_doesnt_know_fails_the_page(home: Path) -> None:
    paths = database(home)
    schedule_all(paths)
    file_id = save_page(paths, POSTED, referee_page().replace(b"Memphis @ Detroit", b"Memphis @ Motown"))

    report = load_referees(paths, 1, LATER)

    assert report.pages == 0 and loaded(paths) == []
    [failure] = report.failures
    assert '"Motown" has no line in database/seeds/ref.team_names.csv' in failure
    assert statuses(paths)[file_id][0] == "failed"


def test_a_page_that_cant_be_read_keeps_the_rows_it_had_and_the_others_load(home: Path) -> None:
    paths = database(home)
    schedule_all(paths)
    good = save_page(paths, POSTED)
    load_referees(paths, 1, LATER)
    bad = save_page(paths, POSTED + timedelta(hours=1), b"<html>Service unavailable</html>")

    report = load_referees(paths, 1, LATER)

    assert len(report.failures) == 1 and "no section headed" in report.failures[0]
    assert statuses(paths)[bad][0] == "failed"
    assert len(loaded(paths)) == 33
    assert {row[5] for row in loaded(paths)} == {POSTED}
    assert statuses(paths)[good][0] == "parsed"


def test_raising_the_version_reads_every_page_again(home: Path) -> None:
    paths = database(home)
    schedule_all(paths)
    save_page(paths, POSTED)
    load_referees(paths, 1, LATER)
    report = load_referees(paths, 2, LATER + timedelta(days=1))
    assert (report.pages, report.rows) == (1, 33)
    assert rows(paths, "SELECT DISTINCT parser_version FROM pregame.referee_assignments") == [(2,)]
    assert len(loaded(paths)) == 33


def test_with_no_schedule_loaded_no_page_is_read(home: Path) -> None:
    paths = database(home)
    file_id = save_page(paths, POSTED)
    with pytest.raises(ParserError, match=r"core\.games is empty"):
        load_referees(paths, 1, LATER)
    assert statuses(paths)[file_id][0] == "pending"


# --- matching officials


def test_an_official_is_matched_by_name_whatever_number_he_wears_now() -> None:
    officials = OfficialNames.of([(1830, "Scott Foster", 48), (2530, "Ed Malloy", 14)])
    assert officials.official_id("Scott Foster", 48) == 1830
    assert officials.official_id("scott  foster", None) == 1830
    # The page shows this season's number, and ref.officials has the one from his newest game.
    assert officials.official_id("Ed Malloy", 7) == 2530
    assert officials.official_id("Ed Molloy", 14) is None


def test_two_officials_with_one_name_are_told_apart_by_number_or_not_at_all() -> None:
    officials = OfficialNames.of([(1, "Michael Smith", 38), (2, "Michael Smith", 91), (3, "Mike Smith", 38)])
    assert officials.official_id("Michael Smith", 91) == 2
    assert officials.official_id("Michael Smith", 38) == 1
    assert officials.official_id("Michael Smith", 12) is None
    assert officials.official_id("Michael Smith", None) is None


def test_an_official_named_before_his_first_game_gets_his_id_once_he_has_worked_one(home: Path) -> None:
    paths = database(home)
    schedule_all(paths)
    save_page(paths, POSTED)
    report = load_referees(paths, 1, LATER)
    assert report.built is not None and "Nate Cearley (#84)" in report.built.unmatched

    official(paths, 1631000, "Nate Cearley", 84)
    built = referee_assignments.build(paths, 1, LATER)

    assert built.matched == 1 and "Nate Cearley (#84)" not in built.unmatched
    assert rows(
        paths,
        "SELECT DISTINCT official_id FROM pregame.referee_assignments "
        "WHERE official_name_raw = 'Nate Cearley'",
    ) == [(1631000,)]


# --- the crews of the games no page lists


def test_a_game_no_page_lists_gets_its_crew_from_the_box_score(home: Path) -> None:
    paths = database(home)
    schedule_all(paths)
    schedule(paths, "Boston @ New York", "0022100005", date(2021, 10, 20))
    worked(paths, "0022100005", 1830, "Scott Foster", 48)
    worked(paths, "0022100005", 2530, "Ed Malloy", 14)
    # A game the page does list has a box score too, once it is played.
    worked(paths, game_id(0), 1830, "Scott Foster", 48)
    save_page(paths, POSTED)

    report = load_referees(paths, 1, LATER)

    assert report.built is not None
    assert (report.built.backfilled_games, report.built.backfilled_rows) == (1, 2)
    nine = datetime(2021, 10, 20, 9, 0, tzinfo=EASTERN)
    assert loaded(paths, "is_backfill") == [
        ("0022100005", "Ed Malloy", 14, None, 2530, nine),
        ("0022100005", "Scott Foster", 48, None, 1830, nine),
    ]
    assert rows(
        paths,
        "SELECT DISTINCT source, source_file_id, parser_version, loaded_at FROM pregame.referee_assignments "
        "WHERE is_backfill",
    ) == [("nba_stats", 77, 1, LATER)]
    assert len(loaded(paths)) == 33

    # Running it again changes nothing.
    again = load_referees(paths, 1, LATER + timedelta(hours=1))
    assert again.built is not None and again.built.backfilled_rows == 2
    assert len(loaded(paths, "is_backfill")) == 2


def test_a_backfilled_crew_gives_way_once_a_page_lists_the_game(home: Path) -> None:
    paths = database(home)
    schedule_all(paths)
    worked(paths, game_id(0), 1830, "Scott Foster", 48)
    assert referee_assignments.build(paths, 1, LATER).backfilled_rows == 1

    save_page(paths, POSTED)
    report = load_referees(paths, 1, LATER)

    assert report.built is not None and report.built.backfilled_rows == 0
    assert loaded(paths, "is_backfill") == []
