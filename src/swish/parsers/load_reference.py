"""The reference loader: fills ref.players, ref.roster_pulls and ref.player_seasons from the reference
files.

**ref.players** has a row for every player in the player index, and for any player a roster or a
player's details name before the index does. Each run with a file still to read works the table out in
two steps, so that the same files always give the same rows:

1. *The league's lists.* The newest player index gives the name, height, weight, position and first
   season of every player it lists. The newest draft history gives the draft year, round and overall
   pick, and the index gives them for a player the history lacks. Every draft combine gives wingspans,
   and a player measured at two has the later one. These are read whole on every run, and an older
   copy of one is skipped.
2. *The files about single players.* Each roster and each player's details still to read is taken in
   the order it was fetched. It gives the birth date, which no league list has. For a player the index
   doesn't list yet it gives the rest too, until the index does.

**ref.roster_pulls** has a row for each player on each roster that was fetched live, with the fetch
time, so the rosters builder can date a signing or a release by the first pull that shows it. A roster
with no players, as the NBA gives between two seasons, leaves no row. A roster fetched long after the
fact, such as a past season's, shows the team at the season's end and is left out.

**ref.player_seasons** takes a season's totals only from a file fetched after that season ended, on or
after July 1. Totals fetched during a season are skipped: the table holds completed seasons.

Everything is written in one transaction, with the marks on the files.
"""

import json
from collections.abc import Callable
from dataclasses import astuple, dataclass, field, replace
from datetime import date, datetime
from functools import partial
from itertools import batched
from typing import Any

from swish.archive import ArchiveError
from swish.common import EASTERN, Paths
from swish.db import transaction, visit
from swish.parsers import queries, worklist
from swish.parsers.errors import ParserError
from swish.parsers.sources import reference
from swish.parsers.sources.reference import SeasonLine
from swish.parsers.sources.schedule import season_year
from swish.parsers.worklist import BATCH_ROWS, ListedFile, Mark, Record

# A season's totals are final once this day of the year it ends in has come.
SEASON_OVER = (7, 1)


@dataclass(frozen=True)
class Player:
    """One row of ref.players, without the time it was loaded."""

    player_id: int
    full_name: str
    birth_date: date | None = None
    height_in: int | None = None
    weight_lb: int | None = None
    wingspan_in: float | None = None
    position: str | None = None
    draft_year: int | None = None
    draft_round: int | None = None
    draft_pick: int | None = None
    first_season: int | None = None
    source: str = reference.SOURCE
    source_file_id: int = 0
    parser_version: int = 0


@dataclass
class ReferenceReport:
    players: int = 0
    players_changed: int = 0
    with_birth_date: int = 0
    seasons_loaded: list[int] = field(default_factory=list)
    season_rows: int = 0
    # Rosters fetched live whose players were written to ref.roster_pulls, and the rows written.
    roster_pulls: int = 0
    roster_pull_rows: int = 0
    files_parsed: int = 0
    files_skipped: int = 0
    # Files that couldn't be read, as "path: what went wrong".
    failures: list[str] = field(default_factory=list)
    # The league lists there is no good copy of, in words.
    missing: list[str] = field(default_factory=list)


class _Run:
    """One run's files, and what it decides about each."""

    def __init__(
        self, record: Record, files: list[ListedFile], version: int, report: ReferenceReport
    ) -> None:
        self.record = record
        self.version = version
        self.report = report
        self.marks: list[Mark] = []
        # The rosters fetched live, each as the file, its team and its players.
        self.pulls: list[tuple[ListedFile, int, list[int]]] = []
        self._good = [file for file in files if file.is_good(reference.PARSER, version)]

    def is_due(self, file: ListedFile) -> bool:
        return file.is_due(reference.PARSER, self.version)

    def good(self, endpoint: str) -> list[ListedFile]:
        """The readable files of one kind, oldest first."""
        return [file for file in self._good if file.endpoint == endpoint]

    def fail(self, file: ListedFile, error: Exception | str) -> None:
        self.marks.append(worklist.failed(file, error))
        self.report.failures.append(f"{file.path}: {error}")

    def read[T](self, file: ListedFile, reader: Callable[[bytes], T]) -> T | None:
        """What a reader makes of a file, or None, with the file marked failed, if it can't be read."""
        try:
            return reader(self.record.content(file))
        except (ParserError, ArchiveError) as error:
            self.fail(file, error)
            return None

    def newest[T](
        self, files: list[ListedFile], reader: Callable[[bytes], T], what: str
    ) -> tuple[ListedFile, T] | None:
        """The newest of some files that can be read, with what the reader makes of it. It is marked
        parsed, and the older ones still to read are skipped."""
        for place in range(len(files) - 1, -1, -1):
            file = files[place]
            value = self.read(file, reader)
            if value is None:
                continue
            if self.is_due(file):
                self.marks.append(worklist.parsed(file))
            why = f"A newer {what} was read: file {file.file_id}."
            self.marks.extend(worklist.skipped(older, why) for older in files[:place] if self.is_due(older))
            return file, value
        return None

    def by_season(self, endpoint: str) -> dict[str, list[ListedFile]]:
        """The readable files of one kind, by the season the archive files them under."""
        found: dict[str, list[ListedFile]] = {}
        for file in self.good(endpoint):
            try:
                season = self.record.companion(file).season
            except ArchiveError as error:
                self.fail(file, error)
                continue
            if season is None:
                self.fail(file, "The archive doesn't say which season the file is for.")
            else:
                found.setdefault(season, []).append(file)
        return found


@dataclass(frozen=True)
class _Lists:
    """What the league's lists say."""

    # The players the index lists.
    listed: set[int]
    picks: dict[int, reference.Pick]
    # Each measured player's wingspan, with the year of the combine.
    spans: dict[int, tuple[int, float]]


def _league_lists(run: _Run, players: dict[int, Player]) -> _Lists:
    """Step 1: the player index, the draft history and the combines."""
    index = run.newest(run.good(reference.PLAYERS), reference.read_player_index, "player index")
    history = run.newest(run.good(reference.DRAFT), reference.read_draft_history, "draft history")
    if index is None:
        run.report.missing.append("the player index")
    if history is None:
        run.report.missing.append("the draft history")

    picks: dict[int, reference.Pick] = {}
    for pick in history[1] if history else []:
        # A player drafted twice went with the later draft.
        if pick.player_id not in picks or pick.year > picks[pick.player_id].year:
            picks[pick.player_id] = pick

    spans: dict[int, tuple[int, float]] = {}
    for season, files in sorted(run.by_season(reference.COMBINE).items()):
        combine = run.newest(files, reference.read_combine, f"{season} draft combine")
        if combine is None:
            continue
        year, measured = combine[1]
        for player_id, span in measured.items():
            if player_id not in spans or year > spans[player_id][0]:
                spans[player_id] = (year, span)

    listed: set[int] = set()
    for facts in index[1] if index else []:
        listed.add(facts.player_id)
        before = players.get(facts.player_id)
        players[facts.player_id] = Player(
            player_id=facts.player_id,
            full_name=facts.full_name or (before.full_name if before else str(facts.player_id)),
            birth_date=before.birth_date if before else None,
            height_in=facts.height_in,
            weight_lb=facts.weight_lb,
            position=facts.position,
            draft_year=facts.draft_year,
            draft_round=facts.draft_round,
            draft_pick=facts.draft_pick,
            first_season=facts.first_season,
            source_file_id=index[0].file_id if index else 0,
        )
    return _Lists(listed, picks, spans)


def _drafts_and_wingspans(players: dict[int, Player], lists: _Lists) -> None:
    """The draft history's word on every player it lists, and the combines' on every player measured."""
    for player_id, player in players.items():
        pick = lists.picks.get(player_id)
        if pick is not None:
            player = replace(player, draft_year=pick.year, draft_round=pick.round, draft_pick=pick.pick)
        span = lists.spans.get(player_id)
        players[player_id] = replace(player, wingspan_in=span[1] if span else None)


def _single_players(run: _Run, players: dict[int, Player], listed: set[int]) -> None:
    """Step 2: the rosters and the player details still to read, oldest first."""
    files = [
        file
        for file in sorted(
            run.good(reference.ROSTER) + run.good(reference.DETAILS), key=lambda file: file.order
        )
        if run.is_due(file)
    ]
    for file in files:
        if file.endpoint == reference.ROSTER:
            said = run.read(file, reference.read_roster)
        else:
            one = run.read(file, reference.read_player_details)
            said = [one] if one is not None else None
        if said is None:
            continue
        if file.endpoint == reference.ROSTER and not file.is_backfill:
            pull = run.read(file, reference.read_roster_list)
            if pull is None:
                continue
            run.pulls.append((file, *pull))
        run.marks.append(worklist.parsed(file))
        for facts in said:
            before = players.get(facts.player_id)
            if facts.player_id in listed and before is not None:
                if facts.birth_date is not None:
                    players[facts.player_id] = replace(before, birth_date=facts.birth_date)
                continue
            if facts.full_name is None:
                continue
            # The index doesn't list him yet, so this file is all that is known of him.
            players[facts.player_id] = Player(
                player_id=facts.player_id,
                full_name=facts.full_name,
                birth_date=facts.birth_date or (before.birth_date if before else None),
                height_in=facts.height_in,
                weight_lb=facts.weight_lb,
                wingspan_in=before.wingspan_in if before else None,
                position=facts.position,
                draft_year=facts.draft_year or (before.draft_year if before else None),
                draft_round=facts.draft_round or (before.draft_round if before else None),
                draft_pick=facts.draft_pick or (before.draft_pick if before else None),
                first_season=facts.first_season or (before.first_season if before else None),
                source_file_id=file.file_id,
            )


def _is_over(season: int, fetched_at: datetime) -> bool:
    """Whether a season that started in ``season`` had ended when a file was fetched."""
    return fetched_at.astimezone(EASTERN).date() >= date(season + 1, *SEASON_OVER)


def _season_totals(run: _Run) -> dict[int, tuple[ListedFile, list[SeasonLine]]]:
    """The completed seasons with a totals file still to read, each with its newest file's lines."""
    found: dict[int, tuple[ListedFile, list[SeasonLine]]] = {}
    for season, files in sorted(run.by_season(reference.TOTALS).items()):
        if not any(run.is_due(file) for file in files):
            continue
        try:
            year = season_year(season)
        except ParserError as error:
            for file in files:
                run.fail(file, error)
            continue
        finished = [file for file in files if _is_over(year, file.fetched_at)]
        why = f"The {season} season wasn't over when this was fetched."
        run.marks.extend(
            worklist.skipped(file, why) for file in files if file not in finished and run.is_due(file)
        )
        newest = run.newest(finished, partial(_totals_of, year, season), f"copy of the {season} totals")
        # A file that isn't due is the one the season's rows already come from.
        if newest is not None and run.is_due(newest[0]):
            found[year] = newest
    return found


def _totals_of(year: int, season: str, content: bytes) -> list[SeasonLine]:
    """A season's lines. Raises ParserError for a file that holds another season's than it is filed under,
    so that the copy before it is tried."""
    held, lines = reference.read_season_totals(content)
    if held != year:
        raise ParserError(f"The file is filed under {season} and holds the totals of {held}.")
    return lines


def load_reference(paths: Paths, version: int, now: datetime) -> ReferenceReport:
    """Read every reference file still to read. ``now`` is written on the rows as the time they were
    loaded."""
    report = ReferenceReport()
    with visit(paths) as db:
        files = worklist.listed(db, reference.FILES)
        stored = {row[0]: Player(*row) for row in db.execute(queries.PLAYERS).fetchall()}
    run = _Run(Record(paths), files, version, report)
    if not any(run.is_due(file) for file in files):
        report.players = len(stored)
        report.with_birth_date = sum(player.birth_date is not None for player in stored.values())
        return report

    players = dict(stored)
    lists = _league_lists(run, players)
    _single_players(run, players, lists.listed)
    _drafts_and_wingspans(players, lists)
    players = {player_id: replace(player, parser_version=version) for player_id, player in players.items()}
    changed = [player for player_id, player in players.items() if stored.get(player_id) != player]
    seasons = _season_totals(run)

    with visit(paths) as db, transaction(db):
        for some in batched(changed, BATCH_ROWS):
            values: list[Any] = [value for player in some for value in (*astuple(player), now)]
            db.execute(queries.upsert_players(len(some)), values)
        for year, (file, lines) in seasons.items():
            db.execute(queries.DELETE_PLAYER_SEASON, [year])
            rows = [
                (
                    line.player_id,
                    year,
                    line.age,
                    line.games,
                    line.minutes,
                    json.dumps(line.totals, sort_keys=True),
                    file.source,
                    file.file_id,
                    version,
                    now,
                )
                for line in lines
            ]
            for batch in batched(rows, BATCH_ROWS):
                db.execute(
                    queries.insert_player_seasons(len(batch)), [value for row in batch for value in row]
                )
            report.season_rows += len(rows)
        if run.pulls:
            db.execute(queries.DELETE_ROSTER_PULLS, [[file.file_id for file, _, _ in run.pulls]])
            listed = [
                (team_id, file.fetched_at, player_id, file.source, file.file_id, version, now)
                for file, team_id, players in run.pulls
                for player_id in players
            ]
            if listed:
                columns = [list(column) for column in zip(*listed, strict=True)]
                db.execute(queries.INSERT_ROSTER_PULLS, columns)
            report.roster_pulls, report.roster_pull_rows = len(run.pulls), len(listed)
        worklist.mark(db, run.marks, reference.PARSER, version, now)

    report.players = len(players)
    report.players_changed = len(changed)
    report.with_birth_date = sum(player.birth_date is not None for player in players.values())
    report.seasons_loaded = sorted(seasons)
    report.files_parsed = sum(mark.status == worklist.PARSED for mark in run.marks)
    report.files_skipped = sum(mark.status == worklist.SKIPPED for mark in run.marks)
    return report
