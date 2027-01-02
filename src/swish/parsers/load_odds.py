"""The odds loader: writes the prices in each saved response from The Odds API into
market.odds_snapshots and market.odds.

A response makes one snapshot for each game it has pre-game prices for. A game-line response lists
every game, and a props response is of one.

- **The game** is found by the two team names and the Eastern date of the start time the response
  gives. Where no game is on that date, one a day either side is taken, since the books list some
  games under the day before or after. A team name with no line in the seed file fails the file.
- **A game that isn't in core.games** has no snapshot, and the file's note in the manifest says so:
  a postponed game is listed for days before the books take it down, and a book now and then lists one
  under a wrong date. If the game may still be put on the schedule (``worklist.may_come``) the file
  waits, and is read again once a schedule has been loaded.
- **A game that had started** has no snapshot: by the start time the response gives it, or by its
  real tip once the play-by-play is loaded.
- **A game a response lists with no prices** has no snapshot.
- **The player** is kept by the name The Odds API gives. The player names builder gives the price
  its ``player_id`` afterwards, and is told the games whose props were loaded.

A snapshot's ID is its file's ID times 1,000 plus the game's place in the response, so it stays the
same when the file is read again.

A long work list is read by several processes at once, and written a few hundred files at a time.
Then the builder removes the snapshots a real tip has overtaken and labels the rest.
"""

import time
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from functools import partial
from itertools import batched
from typing import Any

import duckdb

from swish.archive import ArchiveError, Companion
from swish.common import EASTERN, OddsSettings, Paths
from swish.db import transaction, visit
from swish.parsers import queries, seeds, worklist
from swish.parsers.builders import snapshot_labels
from swish.parsers.builders.snapshot_labels import INTERVAL, Built
from swish.parsers.errors import ParserError
from swish.parsers.names import TeamNames
from swish.parsers.sources import odds
from swish.parsers.sources.odds import FILES, MARKET_SET_OF, PARSER, PROPS, SOURCE, Catalog, OddsFile
from swish.parsers.worklist import ListedFile, Mark, Record

# Files written in one transaction.
FILES_PER_VISIT = 200
# A work list shorter than this is read by one process.
POOL_FROM = 16
# A snapshot's ID is its file's ID times this, plus the game's place in the response.
ID_STEP = 1000
# The response header that says what the call was charged.
CHARGED = "x-requests-last"


@dataclass(frozen=True)
class Read:
    """What reading one file gave: the response, or why it couldn't be read."""

    found: OddsFile | None
    error: str | None


def read_file(catalog: Catalog, content: bytes, fetched_at: datetime) -> Read:
    """Read one response. Nothing is raised, so that one bad file can't stop the others."""
    try:
        return Read(odds.read_odds(content, fetched_at, catalog), None)
    except ParserError as error:
        return Read(None, str(error))
    except Exception as error:
        return Read(None, f"The response couldn't be read: {type(error).__name__}: {error}")


@dataclass
class OddsReport:
    """What a run of the loader did."""

    files: int = 0
    snapshots: int = 0
    prices: int = 0
    # The games whose players' props were loaded.
    prop_games: set[str] = field(default_factory=set)
    # Listings of a game that had started, by the response's own start time or by the real tip.
    in_play: int = 0
    # Listings of a game with no prices.
    no_prices: int = 0
    # Games a response listed that aren't in core.games, as "date Away at Home", with how many files.
    left_out: Counter[str] = field(default_factory=Counter)
    # Files left waiting because a game they list may still be put on the schedule.
    waiting: int = 0
    # Prices left out, by book, by market and by "market: outcome".
    unknown_books: Counter[str] = field(default_factory=Counter)
    unknown_markets: Counter[str] = field(default_factory=Counter)
    unknown_outcomes: Counter[str] = field(default_factory=Counter)
    # Prices a book listed twice, of which the better was kept.
    listed_twice: int = 0
    # Files that couldn't be read or loaded, as "path: what went wrong".
    failures: list[str] = field(default_factory=list)
    # Files still on the work list because of ``limit``.
    left: int = 0
    seconds: float = 0.0
    built: Built | None = None


@dataclass(frozen=True)
class Known:
    """What the database knows that a response is tied to."""

    names: TeamNames
    # The game on each date between two teams, by (date, away team, home team).
    games: dict[tuple[date, int, int], str]
    # When each loaded game really started.
    tips: dict[str, datetime]
    catalog: Catalog


@dataclass
class _Batch:
    """The rows and marks of a few hundred files, written together."""

    snapshots: list[tuple[Any, ...]] = field(default_factory=list)
    # The columns of market.odds, in the order of queries.INSERT_ODDS.
    prices: tuple[list[Any], ...] = field(default_factory=lambda: tuple([] for _ in range(9)))
    marks: list[Mark] = field(default_factory=list)
    # Files whose rows are written here, so whatever they had before is removed first.
    read: list[int] = field(default_factory=list)
    games: set[str] = field(default_factory=set)


def _game_id(known: Known, day: date, away: int, home: int) -> str | None:
    for shift in (0, -1, 1):
        game_id = known.games.get((day + timedelta(days=shift), away, home))
        if game_id is not None:
            return game_id
    return None


def _teams(known: Known, game: odds.Game) -> tuple[int, int]:
    """The away team and the home team of a game a response lists."""
    if game.position >= ID_STEP:
        raise ParserError(f"The response lists more than {ID_STEP:,} games.")
    found = []
    for name in (game.away_team, game.home_team):
        team_id = known.names.team_id(SOURCE, name)
        if team_id is None:
            raise ParserError(
                f'The response lists {game.away_team} at {game.home_team}, and "{name}" has no line in '
                "database/seeds/ref.team_names.csv."
            )
        found.append(team_id)
    return found[0], found[1]


def _credits(companion: Companion) -> int | None:
    charged = companion.headers.get(CHARGED, "")
    return int(charged) if charged.isdigit() else None


def _take(
    file: ListedFile,
    companion: Companion,
    found: OddsFile,
    known: Known,
    batch: _Batch,
    version: int,
    now: datetime,
    report: OddsReport,
) -> None:
    """Add one response's snapshots and prices to the batch, and say how its file is left. Raises
    ParserError when the response names a team the seed file doesn't know."""
    market_set = MARKET_SET_OF[file.endpoint]
    credits = _credits(companion)
    left_out: list[str] = []
    may_come = False
    snapshots: list[tuple[Any, ...]] = []
    kept: list[tuple[int, odds.Game]] = []
    in_play = no_prices = 0
    # The teams of every game first, so that a file that fails has added nothing to the report.
    sides = [_teams(known, game) for game in found.games]
    for game, teams in zip(found.games, sides, strict=True):
        if game.in_play:
            in_play += 1
            continue
        day = game.starts_at.astimezone(EASTERN).date()
        game_id = _game_id(known, day, teams[0], teams[1])
        if game_id is None:
            left_out.append(f"{day} {game.away_team} at {game.home_team}")
            may_come = may_come or worklist.may_come(file, day, now)
            continue
        batch.games.add(game_id)
        tipped_at = known.tips.get(game_id)
        if tipped_at is not None and found.taken_at >= tipped_at:
            in_play += 1
            continue
        if not game.prices:
            no_prices += 1
            continue
        snapshot_id = file.file_id * ID_STEP + game.position
        snapshots.append(
            (
                snapshot_id,
                game_id,
                market_set,
                game.event_id,
                file.fetched_at,
                found.taken_at,
                companion.slot_at,
                game.starts_at,
                INTERVAL,
                False,
                found.is_historical,
                credits,
                game.prices,
                file.source,
                file.file_id,
                version,
                now,
            )
        )
        kept.append((snapshot_id, game))
    batch.snapshots.extend(snapshots)
    for snapshot_id, game in kept:
        columns: tuple[list[Any], ...] = (
            [snapshot_id] * game.prices,
            game.books,
            game.markets,
            game.players,
            game.updated,
            game.outcomes,
            game.lines,
            [odds.decimal(price) for price in game.american],
            game.american,
        )
        for column, more in zip(batch.prices, columns, strict=True):
            column.extend(more)
    batch.read.append(file.file_id)
    report.files += 1
    report.in_play += in_play
    report.no_prices += no_prices
    report.snapshots += len(snapshots)
    report.prices += sum(game.prices for _, game in kept)
    if market_set == PROPS:
        report.prop_games.update(game_id for _, game_id, *_ in snapshots)
    report.left_out.update(left_out)
    report.unknown_books.update(found.unknown_books)
    report.unknown_markets.update(found.unknown_markets)
    report.unknown_outcomes.update(found.unknown_outcomes)
    report.listed_twice += sum(found.listed_twice.values())
    notes = [f"Left out, not on the schedule: {', '.join(left_out)}."] if left_out else []
    unknown = found.unknown_books + found.unknown_markets + found.unknown_outcomes
    if unknown:
        notes.append(f"Not in the seed files: {', '.join(sorted(unknown))}.")
    note = " ".join(notes) or None
    if may_come:
        report.waiting += 1
        batch.marks.append(worklist.waiting(file, note))
    else:
        batch.marks.append(Mark(file.file_id, worklist.PARSED, note))


def _write(paths: Paths, batch: _Batch, version: int, now: datetime) -> None:
    with visit(paths) as db, transaction(db):
        if batch.read:
            [(before,)] = db.execute(queries.SNAPSHOTS_OF_FILES, [batch.read]).fetchall()
            if before:
                low, high = min(batch.read) * ID_STEP, (max(batch.read) + 1) * ID_STEP - 1
                db.execute(queries.DELETE_ODDS_OF_FILES, [low, high, batch.read])
                db.execute(queries.DELETE_SNAPSHOTS_OF_FILES, [batch.read])
        if batch.snapshots:
            columns = [list(column) for column in zip(*batch.snapshots, strict=True)]
            db.execute(queries.INSERT_ODDS_SNAPSHOTS, columns)
        if batch.prices[0]:
            db.execute(queries.INSERT_ODDS, list(batch.prices))
        worklist.mark(db, batch.marks, PARSER, version, now)


def known_from(db: duckdb.DuckDBPyConnection) -> Known:
    games = {
        (game_date, away, home): game_id
        for game_date, away, home, game_id in db.execute(queries.GAMES_BY_DAY).fetchall()
    }
    if not games:
        raise ParserError("core.games is empty. Run `swish parse schedule` first.")
    books = frozenset(book for (book,) in db.execute(queries.BOOKS).fetchall())
    markets = {
        market: (odds.KIND_OF_RULE[rule], scope == "player")
        for market, rule, scope in db.execute(queries.MARKETS).fetchall()
        if rule in odds.KIND_OF_RULE
    }
    if not books or not markets:
        raise ParserError("market.books or market.markets is empty. Run `swish db seed` first.")
    tips = dict(db.execute(queries.REAL_TIPS).fetchall())
    return Known(seeds.team_names(db), games, tips, Catalog(books, markets))


def _readings(
    record: Record,
    files: Iterable[ListedFile],
    read_many: Callable[[list[bytes], list[datetime]], Iterable[Read]],
) -> Iterator[tuple[ListedFile, Companion | None, Read]]:
    """Each file with what the archive knows of it and what reading it gave. A file the archive can't
    give is a failed read."""
    contents: list[bytes] = []
    readable: list[tuple[ListedFile, Companion]] = []
    for file in files:
        try:
            companion, content = record.read(file)
        except ArchiveError as error:
            yield file, None, Read(None, str(error))
        else:
            contents.append(content)
            readable.append((file, companion))
    readings = read_many(contents, [file.fetched_at for file, _ in readable])
    for (file, companion), read in zip(readable, readings, strict=True):
        yield file, companion, read


def load_odds(
    paths: Paths,
    version: int,
    rules: OddsSettings,
    now: datetime,
    limit: int | None = None,
    workers: int = 1,
    labels_at: datetime | None = None,
) -> OddsReport:
    """Load every saved odds response still to read, oldest first, and at most ``limit`` of them, then
    label the snapshots. ``rules`` are the collectors' odds settings, which say what each snapshot was
    made for. ``now`` is written on the rows as the time they were loaded, and decides which games may
    still be put on the schedule. ``workers`` is how many processes read a long work list.

    A game's last snapshot is its close only once the game has started, which is the one thing here
    that the clock decides and the archive doesn't. ``labels_at`` is the time that is judged at, and
    ``now`` when it isn't given. The full rebuild gives the time it began."""
    started = time.perf_counter()
    record = Record(paths)
    report = OddsReport()
    with visit(paths) as db:
        due = [file for file in worklist.listed(db, FILES, now) if file.is_due(PARSER, version)]
        known = known_from(db) if due else None
    if limit is not None:
        report.left = max(len(due) - limit, 0)
        due = due[:limit]
    touched: set[str] = set()

    def run(read_many: Callable[[list[bytes], list[datetime]], Iterable[Read]]) -> None:
        assert known is not None
        for some in batched(due, FILES_PER_VISIT):
            batch = _Batch()
            for file, companion, read in _readings(record, some, read_many):
                try:
                    if read.found is None or companion is None:
                        raise ParserError(read.error or "The response couldn't be read.")
                    _take(file, companion, read.found, known, batch, version, now, report)
                except ParserError as error:
                    report.failures.append(f"{file.path}: {error}")
                    batch.marks.append(worklist.failed(file, error))
            _write(paths, batch, version, now)
            touched.update(batch.games)

    if due:
        assert known is not None
        read_one = partial(read_file, known.catalog)
        if workers > 1 and len(due) >= POOL_FROM:
            with ProcessPoolExecutor(max_workers=workers) as pool:
                run(lambda contents, times: pool.map(read_one, contents, times, chunksize=8))
        else:
            run(lambda contents, times: map(read_one, contents, times))
    report.built = snapshot_labels.build(paths, rules, touched, labels_at or now)
    report.seconds = time.perf_counter() - started
    return report
