"""The schedule loader: writes each season's newest schedule file into core.games and core.team_games.

For each season with a schedule file still to read, the newest is loaded and the older ones are
skipped, since a newer schedule says everything an older one did. So is a file older than the schedule
the season's games already come from, which would bring back a game that was since called off. If the
newest can't be read it is marked failed and the one before it is tried.

A game the schedule already gave is brought up to date, never from an older file than the row came
from. A game the schedule no longer lists is removed while nothing has been loaded for it, as with a
playoff game that was not needed. One that has a box score stays and is reported.

The arena is matched to a building through ref.venue_names. An arena with no line there leaves the
game's venue empty and is reported, apart from the preseason's one-off sites, which are only counted.
A game is at a neutral site when the schedule says so, when it is the Cup final, or when it is not in
the arena the home team plays most of that season's home games in.

Each season is written in one transaction, with the marks on its files.
"""

import json
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from itertools import batched
from typing import Any

from swish.archive import ArchiveError
from swish.common import Paths
from swish.db import transaction, visit
from swish.parsers import queries, seeds, worklist
from swish.parsers.builders import schedule_context
from swish.parsers.errors import ParserError
from swish.parsers.names import TeamNames
from swish.parsers.seeds import Venues
from swish.parsers.sources import schedule
from swish.parsers.sources.schedule import Schedule, ScheduledGame
from swish.parsers.worklist import BATCH_ROWS, ListedFile, Mark, Record

NO_LOAD = "none"


@dataclass
class SeasonLoad:
    """What loading one season's schedule did."""

    season: str
    file_id: int
    games: int = 0
    left_out: Counter[str] = field(default_factory=Counter)
    unknown: list[str] = field(default_factory=list)
    # Arenas with no line in ref.venue_names, as "name, city", with how many games each has.
    unmatched_arenas: Counter[str] = field(default_factory=Counter)
    unmatched_preseason_games: int = 0
    removed: int = 0
    # Games the schedule no longer lists that have rows loaded, so they were left as they are.
    gone_but_loaded: list[str] = field(default_factory=list)


@dataclass
class ScheduleReport:
    loads: list[SeasonLoad] = field(default_factory=list)
    # Files that couldn't be read, as "path: what went wrong".
    failures: list[str] = field(default_factory=list)
    superseded: int = 0
    context_rows: int = 0


def _label(season: int) -> str:
    """A season as the archive files it: 2026 is 2026-27."""
    return f"{season}-{(season + 1) % 100:02d}"


def _usual_homes(found: Schedule, venue_of: dict[str, int | None], known: Venues) -> dict[int, int]:
    """The arena each team plays most of the season's home games in. A team with no regular-season
    home game listed yet gets its arena from ref.teams."""
    counts: dict[int, Counter[int]] = {}
    for game in found.games:
        venue_id = venue_of[game.game_id]
        if game.season_type == schedule.REGULAR and venue_id is not None:
            counts.setdefault(game.home_team_id, Counter())[venue_id] += 1
    usual = dict(known.home)
    for team_id, venues in counts.items():
        # The most games. If two arenas are level, the team's arena in ref.teams, then the lower ID.
        home = known.home.get(team_id)
        usual[team_id] = min(venues, key=lambda venue_id: (-venues[venue_id], venue_id != home, venue_id))
    return usual


def _is_neutral(game: ScheduledGame, venue_id: int | None, usual: dict[int, int]) -> bool:
    if game.listed_neutral or game.season_type == schedule.CUP_FINAL:
        return True
    return bool(game.arena_name) and venue_id != usual.get(game.home_team_id)


def game_rows(
    found: Schedule, known: Venues, file: ListedFile, version: int, now: datetime, load: SeasonLoad
) -> list[tuple[Any, ...]]:
    """The core.games rows of one schedule, in the order ``queries.upsert_games`` expects."""
    venue_of: dict[str, int | None] = {}
    for game in found.games:
        venue_id = known.venue_id(game.arena_name, game.arena_city) if game.arena_name else None
        venue_of[game.game_id] = venue_id
        if game.arena_name and venue_id is None:
            if game.season_type == schedule.PRESEASON:
                load.unmatched_preseason_games += 1
            else:
                load.unmatched_arenas[f"{game.arena_name}, {game.arena_city}"] += 1
    usual = _usual_homes(found, venue_of, known)
    return [
        (
            game.game_id,
            game.season,
            game.season_type,
            game.is_cup,
            game.game_date,
            game.tip_at,
            game.home_team_id,
            game.away_team_id,
            venue_of[game.game_id],
            _is_neutral(game, venue_of[game.game_id], usual),
            game.status,
            game.home_score,
            game.away_score,
            file.fetched_at,
            json.dumps(game.extra, sort_keys=True, ensure_ascii=False),
            file.source,
            file.file_id,
            version,
            now,
        )
        for game in found.games
    ]


def _team_rows(found: Schedule, file: ListedFile, version: int, now: datetime) -> list[tuple[Any, ...]]:
    rows: list[tuple[Any, ...]] = []
    for game in found.games:
        for team, other, is_home in (
            (game.home_team_id, game.away_team_id, True),
            (game.away_team_id, game.home_team_id, False),
        ):
            rows.append((game.game_id, team, other, is_home, file.source, file.file_id, version, now))
    return rows


def _write(
    paths: Paths,
    found: Schedule,
    games: list[tuple[Any, ...]],
    file: ListedFile,
    marks: list[Mark],
    version: int,
    now: datetime,
    load: SeasonLoad,
) -> None:
    listed = {game.game_id for game in found.games}
    with visit(paths) as db, transaction(db):
        for rows in batched(games, BATCH_ROWS):
            db.execute(queries.upsert_games(len(rows)), [value for row in rows for value in row])
        now_there = db.execute(queries.SEASON_GAMES, [found.season]).fetchall()
        # A game from a newer schedule keeps its two teams as that one has them.
        newer = {game_id for game_id, _, known_at in now_there if known_at > file.fetched_at}
        of_teams = [row for row in _team_rows(found, file, version, now) if row[0] not in newer]
        for rows in batched(of_teams, BATCH_ROWS):
            db.execute(queries.upsert_team_games(len(rows)), [value for row in rows for value in row])
        gone: list[str] = []
        for game_id, load_status, known_at in now_there:
            # A row from a newer schedule than this file is that schedule's to remove.
            if game_id in listed or known_at > file.fetched_at:
                continue
            if load_status == NO_LOAD:
                gone.append(game_id)
            else:
                load.gone_but_loaded.append(game_id)
        for some in batched(gone, BATCH_ROWS):
            db.execute(queries.delete_games(len(some)), list(some))
        db.execute(queries.DELETE_STRAY_TEAM_GAMES)
        worklist.mark(db, marks, schedule.PARSER, version, now)
    load.removed = len(gone)


def _load_season(
    paths: Paths,
    record: Record,
    season: str,
    due: list[ListedFile],
    newest: tuple[datetime, int] | None,
    names: TeamNames,
    known: Venues,
    version: int,
    now: datetime,
    report: ScheduleReport,
) -> None:
    marks: list[Mark] = []
    if newest is not None:
        late = [file for file in due if file.order < newest]
        due = due[len(late) :]
        marks.extend(worklist.skipped(one, f"A newer schedule is loaded: file {newest[1]}.") for one in late)
        report.superseded += len(late)
    # Newest first: the first one that can be read is loaded.
    for place, file in enumerate(reversed(due)):
        load = SeasonLoad(season=season, file_id=file.file_id)
        try:
            found = schedule.read_schedule(record.content(file), names)
            if _label(found.season) != season:
                raise ParserError(
                    f"The file is filed under {season} and holds the schedule of {found.season}."
                )
            games = game_rows(found, known, file, version, now, load)
        except (ParserError, ArchiveError) as error:
            marks.append(worklist.failed(file, error))
            report.failures.append(f"{file.path}: {error}")
            continue
        older = list(reversed(due))[place + 1 :]
        marks.append(worklist.parsed(file))
        marks.extend(
            worklist.skipped(one, f"A newer schedule was loaded: file {file.file_id}.") for one in older
        )
        load.games, load.left_out, load.unknown = len(games), found.left_out, found.unknown
        _write(paths, found, games, file, marks, version, now, load)
        report.loads.append(load)
        report.superseded += len(older)
        return
    # None of the season's files could be read, or all are older than the schedule that is loaded.
    with visit(paths) as db, transaction(db):
        worklist.mark(db, marks, schedule.PARSER, version, now)


def load_schedules(paths: Paths, version: int, now: datetime) -> ScheduleReport:
    """Load every season's schedule that has a file still to read, then bring the schedule context up
    to date. ``now`` is written on the rows as the time they were loaded."""
    record = Record(paths)
    with visit(paths) as db:
        names = seeds.team_names(db)
        known = seeds.venues(db)
        due = [file for file in worklist.listed(db, schedule.FILES) if file.is_due(schedule.PARSER, version)]
        newest = {
            _label(season): (known_at, file_id)
            for season, file_id, known_at in db.execute(queries.NEWEST_SCHEDULES).fetchall()
        }
    report = ScheduleReport()
    by_season: dict[str, list[ListedFile]] = {}
    unfiled: list[Mark] = []
    for file in due:
        try:
            season = record.companion(file).season
        except ArchiveError as error:
            season, problem = None, str(error)
        else:
            problem = "The archive doesn't say which season the schedule is for."
        if season is None:
            unfiled.append(worklist.failed(file, problem))
            report.failures.append(f"{file.path}: {problem}")
        else:
            by_season.setdefault(season, []).append(file)
    if unfiled:
        with visit(paths) as db, transaction(db):
            worklist.mark(db, unfiled, schedule.PARSER, version, now)
    for season in sorted(by_season):
        _load_season(
            paths, record, season, by_season[season], newest.get(season), names, known, version, now, report
        )
    if report.loads:
        report.context_rows = schedule_context.build(paths)
    return report
