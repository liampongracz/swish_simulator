"""The list of known gaps: the repository's own list reads cleanly, a bad row is named, and the part
swish keeps by itself is read with it."""

import collections
import json
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from swish.collectors import CollectorError, gaps
from swish.collectors.gaps import Gap, Kind
from swish.collectors.sources import games
from swish.common import Environment
from swish.db import migrate, visit
from swish.db.seeds import load_seeds
from tests.helpers import make_paths, repo_paths, scratch_paths

HEADER = "source,endpoint,game_id,game_date,game,kind,reason,checked_on\n"
ROW = "nba_stats,boxscorematchupsv3,0022100132,2021-11-05,CHA at SAC,unavailable,Nothing there.,2026-11-22\n"


def load(home: Path, text: str) -> gaps.Gaps:
    return gaps.load(scratch_paths(home, seeds={gaps.SEED_FILE: text}))


def test_the_repositorys_list_reads_cleanly_and_names_only_game_files(home: Path) -> None:
    known = gaps.load(repo_paths(home))

    assert known.rows, "the list is empty"
    eight = {(file.source, file.endpoint) for file in games.FILES}
    assert {(gap.source, gap.endpoint) for gap in known.rows} <= eight
    for gap in known.rows:
        assert gap.game_id.isdigit() and len(gap.game_id) == 10
        assert gap.reason.endswith(".") and " at " in gap.game
    # The files found on 22 November 2026: three matchup and three summary box scores the NBA doesn't
    # have, twenty tracking box scores of zeros, and three files with an error in them. And those found
    # on 23 November, once the audit read all eight files: a tracking box score with next to nothing in
    # it, four files measured for part of the game, and 58 with an error in them, most of them rotations.
    # And those found on 1 December in the 2026-27 games: ten files the NBA doesn't have, a hustle box
    # score of zeros, five files measured for part of the game, and two summaries with no duration.
    # And those found on 1 January 2027 in past seasons, once the audit looked at each part of a tracking
    # and a hustle box score: five with a part that wasn't measured.
    kinds = collections.Counter(gap.kind for gap in known.rows)
    assert kinds == {Kind.UNAVAILABLE: 16, Kind.HOLLOW: 22, Kind.PARTIAL: 9, Kind.FLAWED: 66}
    assert known.unavailable("nba_stats", "boxscorematchupsv3", "0022100132")
    assert not known.unavailable("nba_stats", "boxscoreplayertrackv3", "0022100132")
    assert not known.unavailable("nba_stats", "boxscorematchupsv3", "0022100133")
    hollow = known.of("nba_stats", "boxscoreplayertrackv3", "0022100132")
    assert hollow is not None and hollow.kind is Kind.HOLLOW and hollow.game == "CHA at SAC"


def test_a_summary_listed_as_unavailable_has_a_stand_in(home: Path) -> None:
    summaries = [
        gap
        for gap in gaps.load(repo_paths(home)).rows
        if gap.endpoint == "boxscoresummaryv3" and gap.kind is Kind.UNAVAILABLE
    ]
    assert len(summaries) == 3
    assert all((gap.source, gap.endpoint) in games.STAND_INS for gap in summaries)


def test_a_checkout_without_the_file_has_an_empty_list(home: Path) -> None:
    assert gaps.load(scratch_paths(home)).rows == ()


def test_a_good_list_is_read_row_by_row(home: Path) -> None:
    known = load(home, HEADER + ROW)
    (gap,) = known.rows
    assert gap.file == ("nba_stats", "boxscorematchupsv3", "0022100132")
    assert (gap.game_date.isoformat(), gap.checked_on.isoformat()) == ("2021-11-05", "2026-11-22")
    assert gap.kind is Kind.UNAVAILABLE and gap.reason == "Nothing there."


@pytest.mark.parametrize(
    ("text", "message"),
    [
        (HEADER.replace(",kind", "") + ROW.replace(",unavailable", ""), "needs a column named kind"),
        (HEADER + ROW.replace("unavailable", "missing"), "line 2: 'missing' is not a valid Kind"),
        (HEADER + ROW.replace("2021-11-05", "5 Nov 2021"), "line 2: Invalid isoformat string"),
        (HEADER + ROW.replace("Nothing there.", ""), "line 2: reason is empty"),
        (HEADER + ROW + ROW, "line 3: this file of game 0022100132 is listed twice"),
    ],
)
def test_a_bad_list_is_refused_with_the_line_that_is_wrong(home: Path, text: str, message: str) -> None:
    with pytest.raises(CollectorError, match=message):
        load(home, text)


# The part of the list swish keeps by itself.

NOON = datetime(2026, 11, 19, 17, 0, tzinfo=UTC)
HOLLOW = Gap(
    source="nba_stats",
    endpoint="boxscorehustlev2",
    game_id="0022600227",
    game_date=date(2026, 11, 12),
    game="TOR at PHI",
    kind=Kind.HOLLOW,
    reason="Every hustle statistic is zero. Listed by swish.",
    checked_on=date(2026, 11, 19),
)
ASKED_ON = [date(2026, 11, 13), date(2026, 11, 14)]


def test_a_file_swish_lists_joins_the_list_and_leaves_it_when_it_is_taken_off(home: Path) -> None:
    paths = scratch_paths(home, seeds={gaps.SEED_FILE: HEADER + ROW})
    assert gaps.listed(paths) == () and len(gaps.load(paths).rows) == 1

    listed = gaps.list_automatically(paths, HOLLOW, ASKED_ON, NOON)
    assert listed == replace(HOLLOW, automatic=True)
    # The row a person listed comes first, and the one swish listed after it.
    assert [gap.automatic for gap in gaps.load(paths).rows] == [False, True]
    assert gaps.load(paths).of(*HOLLOW.file) == listed
    assert gaps.load_seed(paths).of(*HOLLOW.file) is None
    assert gaps.listed_since(paths, NOON) == [(listed, NOON)]
    assert gaps.listed_since(paths, NOON + timedelta(seconds=1)) == []
    # The file keeps the days the file was asked for, as the grounds for listing it.
    (line,) = paths.archive_listed_gaps_file.read_text().splitlines()
    assert json.loads(line)["asked_on"] == ["2026-11-13", "2026-11-14"]

    gaps.withdraw(paths, listed, "the audit finds nothing wrong with it", NOON + timedelta(days=1))
    assert gaps.listed(paths) == () and gaps.load(paths).of(*HOLLOW.file) is None
    # Nothing is ever taken out of the file: it says what was listed, and when it was taken off.
    lines = [json.loads(line) for line in paths.archive_listed_gaps_file.read_text().splitlines()]
    assert [line["action"] for line in lines] == ["listed", "withdrawn"]
    assert lines[1]["why"] == "the audit finds nothing wrong with it"

    # Listed again later, it is on the list again.
    gaps.list_automatically(paths, HOLLOW, ASKED_ON, NOON + timedelta(days=2))
    assert [gap.file for gap in gaps.listed(paths)] == [HOLLOW.file]


def test_where_a_person_and_swish_both_list_a_file_the_persons_row_holds(home: Path) -> None:
    by_hand = ROW.replace("boxscorematchupsv3,0022100132", "boxscorehustlev2,0022600227")
    paths = scratch_paths(home, seeds={gaps.SEED_FILE: HEADER + by_hand})
    gaps.list_automatically(paths, HOLLOW, ASKED_ON, NOON)

    (row,) = gaps.load(paths).rows
    assert (row.kind, row.automatic, row.reason) == (Kind.UNAVAILABLE, False, "Nothing there.")


def test_only_the_copy_that_keeps_the_archive_lists_and_dev_reads_its_list(home: Path) -> None:
    live, dev = make_paths(home, Environment.LIVE), make_paths(home, Environment.DEV)
    for paths in (live, dev):
        paths.archive.mkdir(parents=True)
    gaps.list_automatically(live, HOLLOW, ASKED_ON, NOON)

    assert [gap.file for gap in gaps.listed(dev)] == [HOLLOW.file]
    assert not dev.archive_listed_gaps_file.exists()
    with pytest.raises(CollectorError, match="Only the live copy adds to the list"):
        gaps.list_automatically(dev, HOLLOW, ASKED_ON, NOON)
    with pytest.raises(CollectorError, match="Only the live copy changes the list"):
        gaps.withdraw(dev, HOLLOW, "it is whole", NOON)


@pytest.mark.parametrize(
    ("line", "message"),
    [
        ('{"action": "removed"}', 'line 1: its action is neither "listed" nor "withdrawn"'),
        ('{"action": "listed", "at": "2026-11-19T17:00:00+00:00"}', "entry 1: KeyError: 'source'"),
    ],
)
def test_a_bad_line_in_swishs_own_list_is_named(home: Path, line: str, message: str) -> None:
    paths = scratch_paths(home)
    paths.archive_listed_gaps_file.write_text(line + "\n")
    with pytest.raises(CollectorError, match=message):
        gaps.load(paths)


def test_a_line_of_swishs_own_list_that_was_cut_short_is_passed_over(home: Path) -> None:
    paths = scratch_paths(home)
    file = paths.archive_listed_gaps_file
    gaps.list_automatically(paths, HOLLOW, ASKED_ON, NOON)
    whole = file.read_bytes()
    other = replace(HOLLOW, game_id="0022600228", game="Montréal at PHI")

    # The power went while a line was written, in the middle of a letter of two bytes.
    gaps.list_automatically(paths, other, ASKED_ON, NOON)
    file.write_bytes(file.read_bytes()[: file.read_bytes().index("é".encode()) + 1])
    assert [gap.file for gap in gaps.listed(paths)] == [HOLLOW.file]
    # The next line starts on its own.
    gaps.list_automatically(paths, other, ASKED_ON, NOON + timedelta(days=1))
    assert [gap.file for gap in gaps.listed(paths)] == [HOLLOW.file, other.file]

    # An older version added the next line straight behind the half one. Both are still read.
    file.write_bytes(whole[:40] + whole)
    assert [gap.file for gap in gaps.listed(paths)] == [HOLLOW.file]


def test_the_database_holds_both_parts_of_the_list(home: Path) -> None:
    paths = repo_paths(home)
    migrate(paths)
    load_seeds(paths)
    by_hand = len(gaps.load_seed(paths).rows)
    gaps.list_automatically(paths, HOLLOW, ASKED_ON, NOON)

    def rows() -> list[tuple[str, str]]:
        with visit(paths) as db:
            return db.execute(
                "SELECT game_id, kind FROM ops.source_gaps WHERE reason LIKE '%Listed by swish.'"
            ).fetchall()

    def count() -> int:
        with visit(paths) as db:
            (found,) = db.execute("SELECT count(*) FROM ops.source_gaps").fetchone() or (0,)
            return int(found)

    # The seed loader knows only the seed file. Loading the whole list adds the row swish listed.
    assert (count(), rows()) == (by_hand, [])
    assert gaps.sync_database(paths) == by_hand + 1
    assert (count(), rows()) == (by_hand + 1, [("0022600227", "hollow")])
    # Seeding again leaves the table with the seed file's rows, until the list is loaded again.
    load_seeds(paths)
    assert count() == by_hand
    gaps.withdraw(paths, HOLLOW, "it is whole", NOON)
    assert gaps.sync_database(paths) == by_hand and rows() == []
