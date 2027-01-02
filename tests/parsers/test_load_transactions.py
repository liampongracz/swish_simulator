"""The transaction log loader: ref.transactions from the saved copies of the NBA's log, each move with
the time it could first be known."""

from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest

from swish.archive import ArchiveError
from swish.common import EASTERN, Paths
from swish.parsers import load_transactions as load_transactions_module
from swish.parsers import worklist
from swish.parsers.load_transactions import known_at, load_transactions
from swish.parsers.sources.transactions import SOURCE
from tests.helpers import FakeClock
from tests.parsers.helpers import NOW, changed, database, raw, rows, save, statuses

LOG = "nba_transactions/player_movement_some_moves"
PELICANS, SUNS = 1610612740, 1610612756

# The copies as the collectors fetched them: the first in the morning of 3 December 2026, before the
# trade of that day, then the afternoon copy that shows it, then the next morning's.
MORNING = datetime(2026, 12, 3, 11, 4, 54, tzinfo=UTC)
AFTERNOON = datetime(2026, 12, 3, 21, 30, 5, tzinfo=UTC)
NEXT_MORNING = datetime(2026, 12, 4, 11, 3, 51, tzinfo=UTC)
LATER = datetime(2026, 12, 5, 12, tzinfo=UTC)

MOVE = (
    "SELECT move_date, kind, from_team_id, contract_type, description, known_at, is_backfill, "
    "withdrawn_at, source, source_file_id, parser_version FROM ref.transactions "
    "WHERE log_group = ? ORDER BY team_id, player_id"
)
ALL = "SELECT * EXCLUDE (loaded_at) FROM ref.transactions ORDER BY log_group, team_id, player_id"


def rows_of(whole: Any) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = whole["NBA_Player_Movement"]["rows"]
    return found


def before_the_trade(whole: Any) -> None:
    """The log as it was before the trade of 3 December: without its three rows."""
    del rows_of(whole)[:3]


def save_copy(paths: Paths, at: datetime, content: bytes | None = None, **how: Any) -> int:
    return save(
        paths,
        FakeClock(at),
        "player_movement",
        raw(LOG) if content is None else content,
        source=SOURCE,
        season="2026-27",
        game_date=at.astimezone(EASTERN).date(),
        **how,
    )


@pytest.fixture
def paths(tmp_path: Path) -> Paths:
    return database(tmp_path)


def test_a_move_is_known_from_the_pull_that_shows_it_or_from_the_morning_after_if_that_is_earlier() -> None:
    fetched = datetime(2026, 12, 3, 16, 30, tzinfo=EASTERN)

    # Made that day and shown that afternoon: known from the pull.
    assert known_at(date(2026, 12, 3), fetched) == (fetched, False)
    # Made the day before: known from 6:00 AM that morning, whenever the pull was.
    assert known_at(date(2026, 12, 2), fetched) == (datetime(2026, 12, 3, 6, tzinfo=EASTERN), True)
    assert known_at(date(2019, 7, 6), fetched) == (datetime(2019, 7, 7, 6, tzinfo=EASTERN), True)


def test_the_first_copy_gives_every_move_the_morning_after_its_date(paths: Paths) -> None:
    first = save_copy(paths, MORNING, changed(raw(LOG), before_the_trade))

    report = load_transactions(paths, 1, NOW)

    assert (report.files, report.from_the_start, report.failures) == (1, True, [])
    assert (report.moves, report.added, report.changed, report.added_live) == (29, 29, 0, 0)
    assert (report.withdrawn, report.without_player) == (0, 1)
    assert statuses(paths) == {first: ("parsed", "transactions", 1, None)}
    assert rows(paths, MOVE, "Signing 1158904") == [
        (
            date(2026, 11, 30),
            "signing",
            None,
            "standard",
            "Utah Jazz signed guard Cam Thomas to a Rest-of-Season Contract.",
            datetime(2026, 12, 1, 6, tzinfo=EASTERN),
            True,
            None,
            SOURCE,
            first,
            1,
        )
    ]
    assert rows(paths, "SELECT DISTINCT loaded_at FROM ref.transactions") == [(NOW,)]


def test_a_move_a_later_copy_shows_is_known_from_that_pull(paths: Paths) -> None:
    save_copy(paths, MORNING, changed(raw(LOG), before_the_trade))
    load_transactions(paths, 1, NOW)
    before = rows(paths, ALL)
    afternoon = save_copy(paths, AFTERNOON)

    report = load_transactions(paths, 1, LATER)

    assert (report.files, report.from_the_start) == (1, False)
    assert (report.moves, report.added, report.changed, report.added_live) == (31, 2, 0, 2)
    green = "New Orleans Pelicans received guard Jalen Green from Phoenix Suns."
    murray = "Phoenix Suns received guard Dejounte Murray from New Orleans Pelicans."
    assert rows(paths, MOVE, "Trade 2026019") == [
        (date(2026, 12, 3), "trade", SUNS, None, green, AFTERNOON, False, None, SOURCE, afternoon, 1),
        (date(2026, 12, 3), "trade", PELICANS, None, murray, AFTERNOON, False, None, SOURCE, afternoon, 1),
    ]
    # The moves the first copy showed are as they were, and weren't written again.
    assert [row for row in rows(paths, ALL) if row[0] != "Trade 2026019"] == before
    assert rows(paths, "SELECT count(*) FROM ref.transactions WHERE loaded_at = ?", LATER) == [(2,)]


def test_a_move_reworded_by_a_later_copy_keeps_the_time_it_was_known(paths: Paths) -> None:
    first = save_copy(paths, MORNING)
    load_transactions(paths, 1, NOW)

    def reworded(whole: Any) -> None:
        rows_of(whole)[4]["TRANSACTION_DESCRIPTION"] = "Utah Jazz waived center Anthony Bradley."

    save_copy(paths, NEXT_MORNING, changed(raw(LOG), reworded))
    report = load_transactions(paths, 1, LATER)

    assert (report.added, report.changed) == (0, 1)
    [(_, _, _, _, description, known, assumed, withdrawn, _, file_id, _)] = rows(paths, MOVE, "Waive 1158906")
    assert description == "Utah Jazz waived center Anthony Bradley."
    assert (known, assumed, withdrawn, file_id) == (
        datetime(2026, 12, 1, 6, tzinfo=EASTERN),
        True,
        None,
        first,
    )


def test_a_move_a_later_copy_drops_is_marked_withdrawn_until_a_copy_shows_it_again(paths: Paths) -> None:
    save_copy(paths, MORNING)
    load_transactions(paths, 1, NOW)

    def dropped(whole: Any) -> None:
        del rows_of(whole)[4]

    save_copy(paths, AFTERNOON, changed(raw(LOG), dropped))
    report = load_transactions(paths, 1, LATER)

    assert (report.moves, report.withdrawn, report.changed) == (31, 1, 1)
    assert rows(
        paths, "SELECT log_group, withdrawn_at FROM ref.transactions WHERE withdrawn_at IS NOT NULL"
    ) == [("Waive 1158906", AFTERNOON)]

    save_copy(paths, NEXT_MORNING)
    report = load_transactions(paths, 1, LATER)

    assert (report.withdrawn, report.changed) == (0, 1)
    assert rows(paths, "SELECT count(*) FROM ref.transactions WHERE withdrawn_at IS NOT NULL") == [(0,)]


def test_a_run_with_nothing_new_reads_nothing(paths: Paths) -> None:
    save_copy(paths, MORNING)
    load_transactions(paths, 1, NOW)

    report = load_transactions(paths, 1, LATER)

    assert (report.files, report.moves, report.added) == (0, 31, 0)
    assert rows(paths, "SELECT DISTINCT loaded_at FROM ref.transactions") == [(NOW,)]


def test_raising_the_version_reads_every_copy_again_and_gives_the_same_rows(paths: Paths) -> None:
    copies = [
        save_copy(paths, MORNING, changed(raw(LOG), before_the_trade)),
        save_copy(paths, AFTERNOON),
        save_copy(paths, NEXT_MORNING),
    ]
    load_transactions(paths, 1, NOW)
    load_transactions(paths, 1, NOW)
    before = rows(paths, ALL)

    report = load_transactions(paths, 2, LATER)

    assert (report.files, report.from_the_start) == (3, True)
    assert statuses(paths) == dict.fromkeys(copies, ("parsed", "transactions", 2, None))
    # All that differs is the version on each row, the last column.
    assert [row[:-1] for row in rows(paths, ALL)] == [row[:-1] for row in before]
    assert {row[-1] for row in rows(paths, ALL)} == {2}


def test_reading_the_copies_one_run_at_a_time_gives_the_rows_one_run_over_all_gives(
    paths: Paths, tmp_path_factory: pytest.TempPathFactory
) -> None:
    copies = [(MORNING, changed(raw(LOG), before_the_trade)), (AFTERNOON, raw(LOG)), (NEXT_MORNING, raw(LOG))]
    for at, content in copies:
        save_copy(paths, at, content)
        load_transactions(paths, 1, NOW)

    at_once = database(tmp_path_factory.mktemp("at_once"))
    for at, content in copies:
        save_copy(at_once, at, content)
    load_transactions(at_once, 1, NOW)

    assert rows(paths, ALL) == rows(at_once, ALL)


def test_an_older_copy_that_turns_up_late_starts_the_run_again_from_the_first_copy(paths: Paths) -> None:
    save_copy(paths, AFTERNOON)
    load_transactions(paths, 1, NOW)
    assert rows(paths, MOVE, "Trade 2026019")[0][5] == AFTERNOON

    # A copy from two days before, which already showed the trade's rows.
    earlier = datetime(2026, 12, 3, 15, tzinfo=UTC)
    older = save_copy(paths, earlier)
    report = load_transactions(paths, 1, LATER)

    assert (report.files, report.from_the_start) == (2, True)
    [(_, _, _, _, _, known, _, _, _, file_id, _), _] = rows(paths, MOVE, "Trade 2026019")
    assert (known, file_id) == (earlier, older)


def gone_from_the_archive(monkeypatch: pytest.MonkeyPatch, *file_ids: int) -> None:
    """Have the archive give every copy of the log but these."""
    content = worklist.Record.content

    def reading(self: worklist.Record, file: worklist.ListedFile) -> bytes:
        if file.file_id in file_ids:
            raise ArchiveError("The file can't be opened.")
        return content(self, file)

    monkeypatch.setattr(worklist.Record, "content", reading)


def test_starting_again_with_no_copy_that_can_be_read_leaves_the_rows_as_they_are(
    paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    copies = [save_copy(paths, MORNING), save_copy(paths, AFTERNOON)]
    load_transactions(paths, 1, NOW)
    before, marks = rows(paths, ALL), statuses(paths)

    with monkeypatch.context() as broken:
        gone_from_the_archive(broken, *copies)
        report = load_transactions(paths, 2, LATER)

    assert (report.files, report.from_the_start, report.kept, report.moves) == (0, True, True, 31)
    assert len(report.failures) == 2
    # The copies were read before, so they aren't given up on, and the next run tries them again.
    assert (rows(paths, ALL), statuses(paths)) == (before, marks)
    assert load_transactions(paths, 2, LATER).files == 2


def test_starting_again_without_a_copy_read_before_never_moves_when_a_move_was_known(
    paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = save_copy(paths, MORNING, changed(raw(LOG), before_the_trade))
    afternoon = save_copy(paths, AFTERNOON)
    newest = save_copy(paths, datetime(2026, 12, 4, 21, tzinfo=UTC))
    load_transactions(paths, 1, NOW)
    before = rows(paths, ALL)
    assert rows(paths, MOVE, "Trade 2026019")[0][5] == AFTERNOON
    bad = save_copy(paths, datetime(2026, 12, 3, 12, tzinfo=UTC), b"<html>Access Denied</html>")
    late = save_copy(paths, datetime(2026, 12, 3, 13, tzinfo=UTC), changed(raw(LOG), before_the_trade))

    # The late copies start the run again, and the copy that first showed the trade can't be read.
    with monkeypatch.context() as broken:
        gone_from_the_archive(broken, afternoon)
        report = load_transactions(paths, 1, LATER)

    assert (report.kept, report.moves, report.added, report.changed) == (True, 31, 0, 0)
    assert rows(paths, ALL) == before
    found = {file_id: mark[0] for file_id, mark in statuses(paths).items()}
    assert found == {
        first: "parsed",
        afternoon: "parsed",
        newest: "parsed",
        bad: "failed",
        late: "pending",
    }

    report = load_transactions(paths, 1, LATER)
    assert (report.files, report.kept) == (4, False)
    assert rows(paths, ALL) == before
    assert statuses(paths)[late][0] == "parsed"


def test_a_copy_another_run_reads_meanwhile_is_not_written_over(
    paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    save_copy(paths, MORNING, changed(raw(LOG), before_the_trade))
    read, left = load_transactions_module.read_log, [True]

    def reading(content: bytes) -> Any:
        if left:
            left.pop()
            # The react lane reads the morning's copy and the afternoon's, which shows the trade.
            save_copy(paths, AFTERNOON)
            load_transactions(paths, 1, NOW)
        return read(content)

    monkeypatch.setattr(load_transactions_module, "read_log", reading)
    report = load_transactions(paths, 1, LATER)

    assert (report.files, report.moves, report.added) == (0, 31, 0)
    assert rows(paths, MOVE, "Trade 2026019")[0][5] == AFTERNOON
    assert rows(paths, "SELECT DISTINCT loaded_at FROM ref.transactions") == [(NOW,)]
    assert {mark[0] for mark in statuses(paths).values()} == {"parsed"}


def test_a_copy_that_cant_be_read_fails_and_the_rest_are_loaded(paths: Paths) -> None:
    good = save_copy(paths, MORNING)
    bad = save_copy(paths, AFTERNOON, b"<html>Access Denied</html>")
    turned_down = save_copy(paths, NEXT_MORNING, b"{}", rejected="it lists 0 transactions")

    report = load_transactions(paths, 1, NOW)

    assert (report.files, report.moves) == (1, 31)
    [failure] = report.failures
    assert "no list of transactions" in failure
    found = statuses(paths)
    assert found[good] == ("parsed", "transactions", 1, None)
    assert found[bad][:3] == ("failed", "transactions", 1)
    assert found[turned_down][:2] == ("skipped", None)
    # The copy that failed isn't tried again until the parser's version is raised.
    assert load_transactions(paths, 1, LATER).files == 0
