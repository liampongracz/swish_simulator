"""The games loader: writes each finished game's box scores, spells and event tables.

A game is due when one of its files is still to read, when the list of known gaps says something of
its files that its last load didn't know, or when its lines in the corrections file aren't the ones
its last load had. A due game is loaded whole from the newest good copy of
each of its files, so the second pull of a game, two days after it, replaces what the first one gave,
and a tracking box score that arrives late is added to a game that is already there.

For each kind of file the newest copy is read and the older ones are skipped. A copy that can't be
read is marked failed and the one before it is tried.

A game is written in one transaction: its rows in the five game tables are deleted and written again,
the two teams' lines in core.team_games and the game's own row are brought up to date, the attempt
goes into ops.game_loads, and its files are marked. A game whose traditional box score is missing or
doesn't add up keeps whatever it had, and only the attempt is written.

The five event tables, with the game's actions, possessions, chances and stints, are replaced the same
way when the game passes the box score test, and each team's possessions in core.team_games are
counted from them. A game that doesn't pass keeps the events and the counts it had, or none, and its
box scores and spells are loaded all the same. The spells of a game that was loaded in full belong to
those events, though. A load that is held leaves them when it has none of its own, or only ones it worked
out from the play-by-play it is held for.

An error nobody expected stops one game and no other: nothing of the game is written, its files stay on
the work list, and the next run tries it again.

A game that isn't in core.games is left for later: its files stay on the work list, and the next run
after `swish parse schedule` loads it.
"""

import json
import logging
from collections import Counter
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from datetime import datetime
from itertools import batched
from typing import Any

import duckdb

from swish.archive import ArchiveError
from swish.common import Paths
from swish.db import transaction, visit
from swish.parsers import corrections, game_load, queries, worklist
from swish.parsers.builders import officials
from swish.parsers.corrections import Correction, Corrections
from swish.parsers.errors import ParserError
from swish.parsers.game_load import GameFiles, GameLoad, KnownGame, Read
from swish.parsers.sources import box_scores, events, rotation, stats_events
from swish.parsers.worklist import ListedFile, Mark, Record

_log = logging.getLogger(__name__)

# The errors of the database that are about the rows it was handed. Any other, such as a full disk, is
# nothing to do with the game being written, and ends the run.
_ROWS_AT_FAULT = (duckdb.IntegrityError, duckdb.DataError, duckdb.ProgrammingError)

# Games written between two openings of the database, so that another command gets a turn. A game
# takes about a twentieth of a second to write, so a visit stays near one second.
GAMES_PER_VISIT = 25

_READERS: dict[tuple[str, str], Callable[[bytes], Any]] = {
    (box_scores.SOURCE, box_scores.TRADITIONAL): box_scores.read_box_score,
    (box_scores.SOURCE, box_scores.TRACKING): box_scores.read_tracking,
    (box_scores.SOURCE, box_scores.HUSTLE): box_scores.read_hustle,
    (box_scores.SOURCE, box_scores.MATCHUPS): box_scores.read_matchups,
    (box_scores.SOURCE, box_scores.SUMMARY): box_scores.read_summary,
    (box_scores.LIVE_SOURCE, box_scores.LIVE_BOX_SCORE): box_scores.read_live_box_score,
    (rotation.SOURCE, rotation.ROTATION): rotation.read_rotation,
    (events.SOURCE, events.PLAY_BY_PLAY): events.read_events,
    (stats_events.SOURCE, stats_events.PLAY_BY_PLAY): stats_events.read_stats_events,
}
_TRADITIONAL = (box_scores.SOURCE, box_scores.TRADITIONAL)
FILES = tuple(_READERS)

# The steps after the events, where a game's box scores and spells are loaded and its events held.
_LATER_STEPS = game_load.STEPS[game_load.STEPS.index(game_load.EVENTS_STEP) + 1 :]
# The failed checks a report says in its own lines: the ones that hold a game.
_SAID_ELSEWHERE = frozenset(
    {
        "five_a_side",
        "running_score",
        "corrections",
        "play_by_play_spells",
        "on_floor",
        "alternation",
        "stints",
        "team_points",
        "team_rebounds",
        "team_turnovers",
        "possession_points",
        "chance_coverage",
        "feed_view",
    }
)


@dataclass(frozen=True)
class Versions:
    """The versions of the three parsers that read a game's files."""

    box_scores: int
    rotation: int
    events: int

    def of(self, file: ListedFile) -> tuple[str, int]:
        """The parser that reads a file, and its version."""
        kind = (file.source, file.endpoint)
        if kind in rotation.FILES:
            return rotation.PARSER, self.rotation
        if kind in events.FILES or kind in stats_events.FILES:
            return events.PARSER, self.events
        return box_scores.PARSER, self.box_scores

    def by_parser(self) -> dict[str, int]:
        return {
            box_scores.PARSER: self.box_scores,
            rotation.PARSER: self.rotation,
            events.PARSER: self.events,
        }

    def as_json(self) -> str:
        return json.dumps(self.by_parser())


@dataclass
class GamesReport:
    """What a run of the games loader did."""

    # Games loaded, and how many of them have spells.
    loaded: int = 0
    with_spells: int = 0
    # Games whose box score couldn't be loaded, and loaded games without spells, each with the reason.
    failed: dict[str, str] = field(default_factory=dict)
    without_spells: dict[str, str] = field(default_factory=dict)
    # Held games that were left the spells they had, with the events of their last full load.
    kept_spells: int = 0
    # Games that met an error nobody expected, each with the error. Nothing of them was written.
    broke: dict[str, str] = field(default_factory=dict)
    # Loaded games whose play-by-play's running score follows its actions, the games it doesn't in or
    # that have no play-by-play, and the NBA's later fixes that were put on the actions.
    with_events: int = 0
    without_events: dict[str, str] = field(default_factory=dict)
    fixes: int = 0
    unknown_actions: Counter[str] = field(default_factory=Counter)
    # Games whose event tables were loaded, and the games held at a step after the events, by step,
    # each with the reason.
    full: int = 0
    held: dict[str, dict[str, str]] = field(default_factory=dict)
    # Games whose spells were worked out from the play-by-play, having no usable rotation.
    spells_from_play_by_play: int = 0
    # Loaded games that lines of the corrections file were used on, and how many lines.
    corrected: dict[str, int] = field(default_factory=dict)
    # Games with files in the archive that core.games doesn't have.
    not_scheduled: list[str] = field(default_factory=list)
    # Due games left for the next run because of the limit.
    left: int = 0
    # Checks that failed, by name, and the games of each. The two above are not repeated here.
    checks: dict[str, list[str]] = field(default_factory=dict)
    unknown_statuses: Counter[str] = field(default_factory=Counter)
    # Rows written, by table.
    rows: Counter[str] = field(default_factory=Counter)
    files_parsed: int = 0
    files_skipped: int = 0
    # Files that couldn't be read, as "path: why".
    failures: list[str] = field(default_factory=list)
    officials: int = 0

    @property
    def attempted(self) -> int:
        return self.loaded + len(self.failed) + len(self.broke)


@dataclass
class _Known:
    """What a run reads from the database before it starts."""

    files: dict[str, list[ListedFile]]
    games: dict[str, KnownGame]
    # What the list of known gaps says of each game's files, by "source/endpoint".
    gaps: dict[str, dict[str, str]]
    last_gaps: dict[str, dict[str, str]]
    arenas: dict[int, int]
    # The corrections file, and the lines of it each game's last load had.
    lines: Corrections
    last_lines: dict[str, list[dict[str, Any]]]
    # Whether a run that was cut short left an official of a loaded game out of ref.officials.
    officials_left_out: bool

    def lines_of(self, game_id: str) -> tuple[Correction, ...]:
        return self.lines.of(game_id)


def read_corrections(paths: Paths) -> Corrections:
    """The corrections file of this checkout. A checkout without the file has no corrections."""
    file = paths.corrections_file
    return corrections.read_corrections(file.read_bytes()) if file.exists() else Corrections()


def _known(db: duckdb.DuckDBPyConnection, lines: Corrections) -> _Known:
    files: dict[str, list[ListedFile]] = {}
    for file in worklist.listed(db, FILES):
        if file.game_id is not None:
            files.setdefault(file.game_id, []).append(file)
    gaps: dict[str, dict[str, str]] = {}
    for source, endpoint, game_id, kind in db.execute(queries.GAPS).fetchall():
        if (source, endpoint) in _READERS:
            gaps.setdefault(game_id, {})[game_load.gap_key(source, endpoint)] = kind
    return _Known(
        files=files,
        games={row[0]: KnownGame(*row) for row in db.execute(queries.GAMES_TO_LOAD).fetchall()},
        gaps=gaps,
        last_gaps={game_id: json.loads(said) for game_id, said in db.execute(queries.LAST_GAPS).fetchall()},
        arenas=dict(db.execute(queries.ARENAS).fetchall()),
        lines=lines,
        last_lines={
            game_id: [entry["line"] for entry in json.loads(said) if entry["from"] == corrections.FROM]
            for game_id, said in db.execute(queries.LAST_CORRECTIONS).fetchall()
            if said is not None
        },
        officials_left_out=db.execute(queries.OFFICIALS_LEFT_OUT).fetchall() != [(0,)],
    )


def _is_due(game_id: str, known: _Known, versions: Versions) -> bool:
    if any(file.is_due(*versions.of(file)) for file in known.files[game_id]):
        return True
    if game_id not in known.last_gaps:
        return False
    if known.last_gaps[game_id] != known.gaps.get(game_id, {}):
        return True
    return known.last_lines.get(game_id, []) != [line.as_json() for line in known.lines_of(game_id)]


class _Attempt:
    """One game's files being read: what was found, and how each file is left."""

    def __init__(self, game_id: str, files: list[ListedFile], gaps: dict[str, str], versions: Versions):
        self.game_id = game_id
        self.gaps = gaps
        self.versions = versions
        self.marks: list[tuple[ListedFile, Mark]] = []
        self.failures: list[str] = []
        # Each kind's good copies, newest first.
        self._good: dict[tuple[str, str], list[ListedFile]] = {}
        for file in sorted(files, key=lambda file: file.order, reverse=True):
            if file.is_good(*versions.of(file)):
                self._good.setdefault((file.source, file.endpoint), []).append(file)

    def _mark(self, file: ListedFile, mark: Mark) -> None:
        # A file that was read before and is left the same way again keeps the mark it has.
        if file.is_due(*self.versions.of(file)) or mark.status != file.status:
            self.marks.append((file, mark))

    def read(self, record: Record, kind: tuple[str, str]) -> Read[Any] | None:
        """What the newest readable copy of one kind of file says, or None when there is none."""
        copies = self._good.pop(kind, [])
        if self.gaps.get(game_load.gap_key(*kind)) == game_load.UNAVAILABLE:
            for file in copies:
                self._mark(
                    file,
                    worklist.skipped(file, "The list of known gaps says the NBA has nothing usable here."),
                )
            return None
        for place, file in enumerate(copies):
            try:
                value = _READERS[kind](record.content(file))
                inside = value[0] if isinstance(value, tuple) else value.game_id
                if inside != self.game_id:
                    raise ParserError(f"The file is filed under game {self.game_id} and is of game {inside}.")
            except Exception as error:
                why = (
                    error
                    if isinstance(error, (ParserError, ArchiveError))
                    else f"The file couldn't be read: {type(error).__name__}: {error}"
                )
                self._mark(file, worklist.failed(file, why))
                self.failures.append(f"{file.path}: {why}")
                continue
            self._mark(file, worklist.parsed(file))
            for older in copies[place + 1 :]:
                self._mark(older, worklist.skipped(older, f"A newer copy was read: file {file.file_id}."))
            return Read(value[1] if isinstance(value, tuple) else value, file)
        return None

    def skip_the_rest(self, why: str) -> None:
        """Leave every file not yet read as skipped, for a game that is held."""
        for copies in self._good.values():
            for file in copies:
                self._mark(file, worklist.skipped(file, why))
        self._good.clear()


def _attempt(
    record: Record,
    game: KnownGame,
    attempt: _Attempt,
    arenas: dict[int, int],
    lines: tuple[Correction, ...],
    now: datetime,
) -> GameLoad:
    box = attempt.read(record, _TRADITIONAL)
    if box is None:
        why = "The archive has no traditional box score that can be read."
    else:
        why = game_load.box_score_problem(game, box.value) or ""
    if box is None or why:
        attempt.skip_the_rest(f"The game wasn't loaded. {why}")
        file_ids = [] if box is None else [box.file.file_id]
        return game_load.held(game.game_id, why, attempt.gaps, file_ids, lines)
    files = GameFiles(
        box=box,
        tracking=attempt.read(record, (box_scores.SOURCE, box_scores.TRACKING)),
        hustle=attempt.read(record, (box_scores.SOURCE, box_scores.HUSTLE)),
        matchups=attempt.read(record, (box_scores.SOURCE, box_scores.MATCHUPS)),
        summary=attempt.read(record, (box_scores.SOURCE, box_scores.SUMMARY)),
        live=attempt.read(record, (box_scores.LIVE_SOURCE, box_scores.LIVE_BOX_SCORE)),
        rotation=attempt.read(record, (rotation.SOURCE, rotation.ROTATION)),
        events=attempt.read(record, (events.SOURCE, events.PLAY_BY_PLAY)),
        stats_events=attempt.read(record, (stats_events.SOURCE, stats_events.PLAY_BY_PLAY)),
    )
    versions = attempt.versions
    return game_load.assemble(
        game, files, attempt.gaps, arenas, versions.box_scores, versions.rotation, versions.events, now, lines
    )


def _insert(db: duckdb.DuckDBPyConnection, statement: str, rows: list[tuple[Any, ...]]) -> None:
    if rows:
        db.execute(statement, [list(column) for column in zip(*rows, strict=True)])


def _write(
    db: duckdb.DuckDBPyConnection, load: GameLoad, attempt: _Attempt, versions: Versions, now: datetime
) -> None:
    """Write one game, or only the attempt when its box score couldn't be loaded."""
    with transaction(db):
        if load.loaded:
            # The events of a full game were built on its spells. A load that is held keeps those events, so
            # it keeps the spells too, unless a good rotation has others.
            load.kept_spells = (
                load.status != game_load.FULL
                and (not load.spells or load.spells_from_play_by_play)
                and db.execute(queries.LOAD_STATUS, [load.game_id]).fetchall() == [(game_load.FULL,)]
            )
            if load.kept_spells:
                load.spells, load.spells_from_play_by_play = [], False
            for table in queries.GAME_TABLES:
                if table != "core.player_spells" or not load.kept_spells:
                    db.execute(queries.delete_game_rows(table), [load.game_id])
            _insert(db, queries.INSERT_PLAYER_GAMES, load.player_games)
            _insert(db, queries.INSERT_PLAYER_GAME_STATS, load.stats)
            _insert(db, queries.INSERT_PLAYER_MATCHUPS, load.matchups)
            _insert(db, queries.INSERT_GAME_OFFICIALS, load.officials)
            _insert(db, queries.INSERT_PLAYER_SPELLS, load.spells)
            for team_id, line in load.team_lines.items():
                db.execute(queries.SET_TEAM_LINE, [*line, load.game_id, team_id])
            db.execute(
                queries.SET_GAME_FACTS,
                [load.periods, load.attendance, load.duration_minutes, load.status, load.game_id],
            )
        if load.status == game_load.FULL:
            for table in queries.EVENT_TABLES:
                db.execute(queries.delete_game_rows(table), [load.game_id])
            _insert(db, queries.INSERT_STINTS, load.stints)
            _insert(db, queries.INSERT_STINT_PLAYERS, load.stint_players)
            _insert(db, queries.INSERT_POSSESSIONS, load.possessions)
            db.execute(queries.COUNT_TEAM_POSSESSIONS, [load.game_id, load.game_id])
            _insert(db, queries.INSERT_CHANCES, load.chances)
            _insert(db, queries.INSERT_EVENTS, load.events)
        [(load_id,)] = db.execute(queries.NEXT_LOAD_ID).fetchall()
        db.execute(
            queries.INSERT_GAME_LOAD,
            [
                load_id,
                load.game_id,
                now,
                load.status,
                load.held_at_step,
                versions.as_json(),
                load.file_ids,
                json.dumps([check.as_json() for check in load.checks]),
                json.dumps(load.gaps, sort_keys=True),
                json.dumps(load.fixes + load.corrections) if load.fixes or load.corrections else None,
                load.message,
            ],
        )
        for parser, version in versions.by_parser().items():
            marks = [mark for file, mark in attempt.marks if versions.of(file)[0] == parser]
            worklist.mark(db, marks, parser, version, now)


def _count(report: GamesReport, load: GameLoad, attempt: _Attempt) -> None:
    report.failures += attempt.failures
    report.files_parsed += sum(mark.status == worklist.PARSED for _, mark in attempt.marks)
    report.files_skipped += sum(mark.status == worklist.SKIPPED for _, mark in attempt.marks)
    if not load.loaded:
        report.failed[load.game_id] = load.message or ""
        return
    report.loaded += 1
    report.kept_spells += load.kept_spells
    if load.spells:
        report.with_spells += 1
    elif not load.kept_spells:
        report.without_spells[load.game_id] = load.message or ""
    if load.events_follow:
        report.with_events += 1
    else:
        why = next(check.detail for check in load.checks if check.name == "running_score")
        report.without_events[load.game_id] = why if isinstance(why, str) else "; ".join(why)
    report.fixes += len(load.fixes)
    report.full += load.status == game_load.FULL
    report.spells_from_play_by_play += load.spells_from_play_by_play
    if load.lines_used:
        report.corrected[load.game_id] = load.lines_used
    if load.held_at_step in _LATER_STEPS:
        report.held.setdefault(load.held_at_step, {})[load.game_id] = load.message or ""
    for name in load.failed_checks:
        if name not in _SAID_ELSEWHERE:
            report.checks.setdefault(name, []).append(load.game_id)
    report.unknown_statuses.update(load.unknown_statuses)
    report.unknown_actions.update(load.unknown_actions)
    report.rows.update(
        {
            "core.player_games": len(load.player_games),
            "core.player_game_stats": len(load.stats),
            "core.player_matchups": len(load.matchups),
            "core.game_officials": len(load.officials),
            "core.player_spells": len(load.spells),
            "core.events": len(load.events),
            "core.possessions": len(load.possessions),
            "core.chances": len(load.chances),
            "core.stints": len(load.stints),
            "core.stint_players": len(load.stint_players),
        }
    )


def _broke(report: GamesReport, game_id: str, error: Exception) -> None:
    """Note a game that met an error nobody expected, so that the run goes on with the next. Raises the
    error again when it isn't the game's: one of the database's that isn't about the rows."""
    if isinstance(error, duckdb.Error) and not isinstance(error, _ROWS_AT_FAULT):
        raise error
    _log.warning("Game %s met an error nobody expected.", game_id, exc_info=error)
    report.broke[game_id] = f"{type(error).__name__}: {error}"


def load_games(
    paths: Paths, versions: Versions, now: datetime, limit: int | None = None, only: Collection[str] = ()
) -> GamesReport:
    """Load every game that is due, oldest first, and then make ref.officials again, also when the run
    ends with an error part way or an earlier one did. ``limit`` stops after that many games. ``now`` is
    written on the rows as the time they were loaded.

    With ``only`` those games are loaded and no other, due or not: it is how a held game is tried again
    once the parser has learned to read it. Raises ParserError for one with no file in the archive."""
    record = Record(paths)
    report = GamesReport()
    lines = read_corrections(paths)
    with visit(paths) as db:
        known = _known(db, lines)
    unknown = sorted(set(only) - set(known.files))
    if unknown:
        raise ParserError(f"The archive has no file of game {', '.join(unknown)}.")
    due = sorted(set(only) or (game_id for game_id in known.files if _is_due(game_id, known, versions)))
    report.not_scheduled = [game_id for game_id in due if game_id not in known.games]
    ready = sorted(
        (game_id for game_id in due if game_id in known.games),
        key=lambda game_id: (known.games[game_id].game_date, game_id),
    )
    if limit is not None:
        ready, report.left = ready[:limit], len(ready[limit:])
    try:
        for some in batched(ready, GAMES_PER_VISIT):
            attempts = []
            for game_id in some:
                attempt = _Attempt(game_id, known.files[game_id], known.gaps.get(game_id, {}), versions)
                game = known.games[game_id]
                try:
                    load = _attempt(record, game, attempt, known.arenas, known.lines_of(game_id), now)
                except Exception as error:
                    _broke(report, game_id, error)
                else:
                    attempts.append((load, attempt))
            with visit(paths) as db:
                for load, attempt in attempts:
                    try:
                        _write(db, load, attempt, versions, now)
                    except Exception as error:
                        _broke(report, load.game_id, error)
                    else:
                        _count(report, load, attempt)
    finally:
        if report.loaded or known.officials_left_out:
            report.officials = officials.build(paths)
    return report
