"""The referee loader: writes each saved version of the referee page into pregame.referee_assignments.

The collector saves the page each time it changes, so every saved copy is a version, and every version
is loaded: each records what was known when it was fetched. A copy from before the day's crews were
posted has no rows and is marked as read.

- **The game** is found by the day the page shows and the two teams it names. A team name with no line
  in the seed file fails the page.
- **A game that isn't in core.games** has its rows left out, and the page's note in the manifest says
  so. If the page is today's or later the schedule may only be behind, so the page stays on the work
  list and is read again on the next run.
- **The official** is matched by name to ref.officials. One with no match keeps his name and gets his
  ID later, from the builder.

Then the builder matches the officials still waiting and copies, from the box scores, the crews of
the games no saved page lists.
"""

from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from swish.archive import ArchiveError
from swish.common import EASTERN, Paths
from swish.db import transaction, visit
from swish.parsers import queries, seeds, worklist
from swish.parsers.builders import referee_assignments
from swish.parsers.builders.referee_assignments import Built
from swish.parsers.errors import ParserError
from swish.parsers.names import OfficialNames, TeamNames
from swish.parsers.sources import referees
from swish.parsers.sources.referees import FILES, PARSER, SOURCE, RefereePage
from swish.parsers.worklist import ListedFile, Mark, Record


@dataclass
class RefereesReport:
    """What a run of the loader did."""

    # Pages read, and how many of them showed crews.
    pages: int = 0
    with_crews: int = 0
    rows: int = 0
    # Games a page listed that aren't in core.games, as "date Away @ Home", with how many pages.
    left_out: Counter[str] = field(default_factory=Counter)
    # Pages left on the work list because a game of today or later isn't on the schedule yet.
    waiting: list[str] = field(default_factory=list)
    # Files that couldn't be read or loaded, as "path: what went wrong".
    failures: list[str] = field(default_factory=list)
    built: Built | None = None


@dataclass(frozen=True)
class Known:
    """What the database knows that a page's rows are tied to."""

    names: TeamNames
    # The game on each date between two teams, by (date, away team, home team).
    games: dict[tuple[date, int, int], str]
    officials: OfficialNames


@dataclass
class Resolved:
    """One page's rows, ready to write."""

    rows: list[tuple[Any, ...]]
    left_out: list[str]


def resolve(page: RefereePage, known: Known, file: ListedFile, version: int, now: datetime) -> Resolved:
    """Tie each crew of a page to its game and each official to his ID. Raises ParserError when the
    page names a team the seed file doesn't know, or lists an official twice in one game."""
    found = Resolved([], [])
    seen: set[tuple[str, str]] = set()
    for crew in page.crews:
        teams: list[int] = []
        for name in (crew.away_name, crew.home_name):
            team_id = known.names.team_id(SOURCE, name)
            if team_id is None:
                raise ParserError(
                    f'The page lists a game {crew.away_name} @ {crew.home_name}, and "{name}" has no '
                    "line in database/seeds/ref.team_names.csv."
                )
            teams.append(team_id)
        game_id = known.games.get((page.day, teams[0], teams[1]))
        if game_id is None:
            found.left_out.append(f"{page.day} {crew.away_name} @ {crew.home_name}")
            continue
        for official in crew.officials:
            if (game_id, official.name) in seen:
                raise ParserError(
                    f"The page lists {official.name} twice for {crew.away_name} @ {crew.home_name}."
                )
            seen.add((game_id, official.name))
            found.rows.append(
                (
                    game_id,
                    known.officials.official_id(official.name, official.number),
                    official.name,
                    official.number,
                    official.role,
                    file.fetched_at,
                    False,
                    file.source,
                    file.file_id,
                    version,
                    now,
                )
            )
    return found


def _load(
    record: Record, file: ListedFile, known: Known, version: int, now: datetime, report: RefereesReport
) -> tuple[list[tuple[Any, ...]], Mark | None]:
    """One page's rows and how the file is left. No mark leaves the file on the work list."""
    try:
        page = referees.read_referee_page(record.content(file))
        found = resolve(page, known, file, version, now)
    except (ParserError, ArchiveError) as error:
        report.failures.append(f"{file.path}: {error}")
        return [], worklist.failed(file, error)
    report.pages += 1
    report.with_crews += bool(page.crews)
    report.rows += len(found.rows)
    report.left_out.update(found.left_out)
    if found.left_out and page.day >= now.astimezone(EASTERN).date():
        report.waiting.append(file.path)
        return found.rows, None
    note = f"Left out, not on the schedule: {', '.join(found.left_out)}." if found.left_out else None
    return found.rows, Mark(file.file_id, worklist.PARSED, note)


def load_referees(paths: Paths, version: int, now: datetime) -> RefereesReport:
    """Load every version of the referee page still to read, oldest first, then match the officials
    and copy the crews of the games no page lists. ``now`` is written on the rows as the time they
    were loaded, and decides whether a page's games may still be put on the schedule."""
    record = Record(paths)
    report = RefereesReport()
    with visit(paths) as db:
        due = [file for file in worklist.listed(db, FILES) if file.is_due(PARSER, version)]
        games = {
            (game_date, away, home): game_id
            for game_date, away, home, game_id in db.execute(queries.GAMES_BY_DAY).fetchall()
        }
        if due and not games:
            raise ParserError("core.games is empty. Run `swish parse schedule` first.")
        known = Known(seeds.team_names(db), games, OfficialNames.of(db.execute(queries.OFFICIALS).fetchall()))
    rows: list[tuple[Any, ...]] = []
    marks: list[Mark] = []
    read: list[int] = []
    for file in due:
        some, mark = _load(record, file, known, version, now, report)
        rows.extend(some)
        if mark is None or mark.status == worklist.PARSED:
            # A page that can't be read keeps the rows an earlier version of the parser gave it.
            read.append(file.file_id)
        if mark is not None:
            marks.append(mark)
    if due:
        with visit(paths) as db, transaction(db):
            db.execute(queries.DELETE_REFEREE_PAGES, [read])
            if rows:
                db.execute(
                    queries.INSERT_REFEREE_ASSIGNMENTS, [list(column) for column in zip(*rows, strict=True)]
                )
            worklist.mark(db, marks, PARSER, version, now)
    report.built = referee_assignments.build(paths, version, now)
    return report
