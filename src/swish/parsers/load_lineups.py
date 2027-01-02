"""The lineups loader: writes what the NBA's daily lineups file said of each team into pregame.lineups.

The collector saves the file each time it changes, about 150 copies on a full game day. Most changes
touch one or two teams, so a copy is not a version. A version is one team's entry, and it is written
only when it differs from that team's entry in the copy before: the expected five, a change to it,
the active list, the confirmed five. Its ``known_at`` is the fetch time of the first copy that shows
it.

Telling what changed takes the copies in order, so the loader works a day at a time. When any copy of
a day is still to read, every copy of that day is read again, oldest first, and the day's rows are
written afresh.

- **The game** is found by the ID the file gives. A team that isn't one of the game's two fails the
  copy.
- **A game that isn't in core.games** has its rows left out, and the copy's note in the manifest says
  so. If the game may still be put on the schedule (``worklist.may_come``) the copy waits, and is read
  again once a schedule has been loaded.
- **A copy fetched long after the day**, which the archive marks as a backfill, shows only how the
  file ended up. A team's confirmed five there is written as known 20 minutes before the tip, which is
  about when starters are confirmed, and only where no copy from the day itself has the team's
  confirmed five from before the tip. An entry with no confirmed five is left to the box score, below.
- **A copy read before that can't be read now** keeps the rows it gave and its mark, and the rest of
  the day is read without it.

Then the builders write, from each loaded game's box score, the actual lineup it was played with and
a confirmed lineup for each team whose own the file doesn't have from before the tip.
"""

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from swish.archive import ArchiveError
from swish.common import Paths
from swish.db import transaction, visit
from swish.parsers import queries, worklist
from swish.parsers.builders import actual_lineups, recovered_lineups
from swish.parsers.builders.actual_lineups import Built
from swish.parsers.builders.recovered_lineups import Recovered
from swish.parsers.errors import ParserError
from swish.parsers.sources import lineups
from swish.parsers.sources.lineups import (
    CONFIRMED,
    CONFIRMED_BEFORE_TIP,
    FILES,
    PARSER,
    STARTERS,
    GameLineups,
    TeamLineup,
)
from swish.parsers.worklist import ListedFile, Mark, Record


@dataclass
class LineupsReport:
    """What a run of the loader did."""

    # Days read again, and the copies of the file read for them.
    days: int = 0
    copies: int = 0
    # Versions written, by lineup type, and their rows.
    versions: Counter[str] = field(default_factory=Counter)
    rows: int = 0
    # Games a copy listed that aren't in core.games, with how many copies.
    left_out: Counter[str] = field(default_factory=Counter)
    # Copies left waiting because a game they list may still be put on the schedule.
    waiting: int = 0
    # Files that couldn't be read or loaded, as "path: what went wrong".
    failures: list[str] = field(default_factory=list)
    built: Built | None = None
    recovered: Recovered | None = None


@dataclass(frozen=True)
class KnownGame:
    """A game as core.games has it."""

    game_date: date
    home_team_id: int
    away_team_id: int
    tip_at: datetime | None


@dataclass
class Day:
    """One day's copies, read in order."""

    rows: list[tuple[Any, ...]] = field(default_factory=list)
    marks: list[Mark] = field(default_factory=list)
    # Each team's entry as the newest copy read so far has it, by game and team.
    latest: dict[tuple[str, int], TeamLineup] = field(default_factory=dict)
    # Teams whose confirmed five a copy from the day itself showed before the tip.
    confirmed: set[tuple[str, int]] = field(default_factory=set)
    # Each team's entry in the newest backfilled copy, with that copy.
    backfilled: dict[tuple[str, int], tuple[TeamLineup, ListedFile]] = field(default_factory=dict)
    # Copies read before that can't be read now, whose rows stay.
    kept: set[int] = field(default_factory=set)


def check(games: tuple[GameLineups, ...], known: dict[str, KnownGame]) -> list[str]:
    """The games of a copy that aren't in core.games. Raises ParserError when a team isn't one of its
    game's two."""
    left_out: list[str] = []
    for game in games:
        found = known.get(game.game_id)
        if found is None:
            left_out.append(game.game_id)
            continue
        for team in game.teams:
            if team.team_id not in (found.home_team_id, found.away_team_id):
                raise ParserError(
                    f"The file lists team {team.team_id} in game {game.game_id}, which core.games has "
                    f"between teams {found.away_team_id} and {found.home_team_id}."
                )
    return left_out


# Where a row of ``_rows`` says whether it is from a backfilled copy.
_IS_BACKFILL = 7


def _rows(
    game_id: str,
    team: TeamLineup,
    known_at: datetime,
    file: ListedFile,
    version: int,
    now: datetime,
) -> list[tuple[Any, ...]]:
    return [
        (
            game_id,
            team.team_id,
            player.player_id,
            team.lineup_type,
            player.is_starter,
            player.is_active,
            known_at,
            file.is_backfill,
            file.source,
            file.file_id,
            version,
            now,
        )
        for player in team.players
    ]


def _has_five(team: TeamLineup) -> bool:
    """Whether the entry is a confirmed five. An active list is of the same type, with no starters."""
    starters = sum(player.is_starter is True for player in team.players)
    return team.lineup_type == CONFIRMED and starters == STARTERS


def _read_day(
    record: Record,
    copies: list[ListedFile],
    known: dict[str, KnownGame],
    version: int,
    now: datetime,
    report: LineupsReport,
) -> Day:
    """Read one day's copies, oldest first, into the versions they show."""
    day = Day()
    for file in copies:
        try:
            games = lineups.read_lineups(record.content(file))
            left_out = check(games, known)
        except (ParserError, ArchiveError) as error:
            report.failures.append(f"{file.path}: {error}")
            if file.was_read:
                day.kept.add(file.file_id)
            else:
                day.marks.append(worklist.failed(file, error))
            continue
        report.copies += 1
        report.left_out.update(left_out)
        for game in games:
            found = known.get(game.game_id)
            if found is None:
                continue
            for team in game.teams:
                key = (game.game_id, team.team_id)
                if file.is_backfill:
                    day.backfilled[key] = (team, file)
                elif day.latest.get(key) != team:
                    day.latest[key] = team
                    day.rows.extend(_rows(game.game_id, team, file.fetched_at, file, version, now))
                    report.versions[team.lineup_type] += 1
                    before_tip = found.tip_at is not None and file.fetched_at < found.tip_at
                    if _has_five(team) and before_tip:
                        day.confirmed.add(key)
        if not file.is_due(PARSER, version):
            continue
        note = f"Left out, not on the schedule: {', '.join(left_out)}." if left_out else None
        if note is not None and file.game_date is not None and worklist.may_come(file, file.game_date, now):
            report.waiting += 1
            day.marks.append(worklist.waiting(file, note))
        else:
            day.marks.append(Mark(file.file_id, worklist.PARSED, note))
    for key, (team, file) in sorted(day.backfilled.items()):
        tip_at = known[key[0]].tip_at
        if key in day.confirmed or tip_at is None or not _has_five(team):
            continue
        day.rows.extend(_rows(key[0], team, tip_at - CONFIRMED_BEFORE_TIP, file, version, now))
        report.versions[team.lineup_type] += 1
    return day


def load_lineups(paths: Paths, version: int, now: datetime) -> LineupsReport:
    """Load every day that has a copy of the lineups file still to read, then write the actual lineup
    of each loaded game, and a confirmed one from the box score for each team whose own was never
    caught. ``now`` is written on the rows as the time they were loaded, and decides whether a copy's
    games may still be put on the schedule."""
    record = Record(paths)
    report = LineupsReport()
    with visit(paths) as db:
        listed = worklist.listed(db, FILES, now)
        due = {file.game_date for file in listed if file.is_due(PARSER, version)}
        known = {
            game_id: KnownGame(game_date, home, away, tip_at)
            for game_id, game_date, home, away, tip_at in db.execute(queries.GAMES_BY_ID).fetchall()
        }
        if due and not known:
            raise ParserError("core.games is empty. Run `swish parse schedule` first.")
    by_day: dict[date | None, list[ListedFile]] = defaultdict(list)
    for file in listed:
        if file.game_date in due:
            by_day[file.game_date].append(file)
    rows: list[tuple[Any, ...]] = []
    marks: list[Mark] = []
    replaced: list[int] = []
    for game_date, files in sorted(by_day.items(), key=lambda item: str(item[0])):
        if game_date is None:
            for file in files:
                if file.is_due(PARSER, version):
                    error = "The archive doesn't say which day this copy of the lineups file is for."
                    report.failures.append(f"{file.path}: {error}")
                    marks.append(worklist.failed(file, error))
            continue
        report.days += 1
        day = _read_day(
            record, [file for file in files if file.is_good(PARSER, version)], known, version, now, report
        )
        rows.extend(day.rows)
        marks.extend(day.marks)
        replaced.extend(file.file_id for file in files if file.file_id not in day.kept)
    report.rows = len(rows)
    if due:
        with visit(paths) as db, transaction(db):
            db.execute(queries.DELETE_LINEUPS_OF_FILES, [replaced])
            # A backfilled copy's rows are dated as a recovered lineup's are, and as an older backfilled
            # copy's, so those go first. The builder puts back the recovered ones still wanted.
            backfilled = sorted({row[0] for row in rows if row[_IS_BACKFILL]})
            db.execute(queries.DELETE_BACKFILLED_LINEUPS_OF_GAMES, [backfilled])
            if rows:
                db.execute(queries.INSERT_LINEUPS, [list(column) for column in zip(*rows, strict=True)])
            worklist.mark(db, marks, PARSER, version, now)
    report.built = actual_lineups.build(paths, version, now)
    report.recovered = recovered_lineups.build(paths, version, now)
    return report
