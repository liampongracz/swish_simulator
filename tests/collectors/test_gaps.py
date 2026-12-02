"""The list of known gaps: the repository's own list reads cleanly, and a bad row is named."""

import collections
from pathlib import Path

import pytest

from swish.collectors import CollectorError, gaps
from swish.collectors.gaps import Kind
from swish.collectors.sources import games
from tests.helpers import repo_paths, scratch_paths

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
    kinds = collections.Counter(gap.kind for gap in known.rows)
    assert kinds == {Kind.UNAVAILABLE: 16, Kind.HOLLOW: 22, Kind.PARTIAL: 9, Kind.FLAWED: 61}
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
