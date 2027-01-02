"""The player names builder: gives each row of an injury report and each prop price its player.

The injury report and the books print a player's name and no ID. The parsers keep the name as printed,
and this builder works out the player afterwards, so a name matched later reaches the rows loaded
earlier. It looks for the players a name could mean where the name is printed:

- **A name on an injury report** is looked for among the players of the team it is printed under: the
  ones in that team's box scores and lineups of that season, which list the inactive players too.
  Failing that it is looked for among those who came to the team that season and that no game has listed
  yet, and then among everyone of any team in that season or the one before, since a report can name a
  player under his new team before anything else does.
- **A name in the prop odds** is looked for among the players of the game's two teams, listed the
  same way, and failing that among those who came to either.

``swish.parsers.names`` says when a name fits a player. A name is matched only when exactly one of
those players fits it, so nothing is guessed: a book that lists a player in the wrong game leaves
those prices with no player.

The builder writes the player on the rows of ``pregame.injury_reports`` and ``market.odds`` that
lack him or have another, and keeps ``ref.id_map``: one row per name, with the player it means and how
it was matched. A name that found a player nowhere waits for review, with the nearest player as a
suggestion. A person settles it with a line in the seed file ``ref.player_names``.

The odds are tens of millions of rows, and a parser loads a few games' more of them each minute. So it
has only those games' names matched, the rows loaded earlier among them, and the prices of every other
game are never read. `swish parse names`, which each morning's load runs, looks at every name again. That
is when a new box score or a new line of the seed file reaches the rows of older games.

The lists of a team's players come from its games. Who came to a team comes from the rosters fetched
live and the transaction log, ``ref.roster_pulls`` and ``ref.transactions``, which both have the NBA's
IDs. So a player's prices of his first night with a team have him, and so have those of opening night.
Neither comes from ``ref.rosters``: the rosters builder reads the players these names were matched to, so
neither can wait for the other.
"""

from collections import Counter, defaultdict
from collections.abc import Collection, Iterable
from dataclasses import dataclass, field
from typing import Any, NamedTuple

import duckdb

from swish.common import Paths, first_name_first
from swish.db import read_snapshot, transaction, visit
from swish.parsers import queries
from swish.parsers.names import MANUAL, MATCH_METHODS, SHARED, PlayerNames
from swish.parsers.sources import injury_reports, odds

INJURIES, ODDS = injury_reports.SOURCE, odds.SOURCE
SOURCES = (INJURIES, ODDS)
# The kind of thing ref.id_map holds names for.
PLAYER = "player"

# The players of each team in a season, by season and team.
type Lists = dict[tuple[int, int], set[int]]
# The players some games have listed, and those who came to the same teams.
type Two = tuple[set[int], set[int]]


class Teams:
    """Who each team has in a season: the players its games have listed, and those who came to it, by the
    rosters fetched live and the transaction log."""

    def __init__(
        self, listed: Iterable[tuple[int, int, int]], arrived: Iterable[tuple[int, int, int]]
    ) -> None:
        self._listed: Lists = defaultdict(set)
        self._arrived: Lists = defaultdict(set)
        # The same, of every team together.
        self._listed_in: dict[int, set[int]] = defaultdict(set)
        self._arrived_in: dict[int, set[int]] = defaultdict(set)
        for lists, whole, rows in (
            (self._listed, self._listed_in, listed),
            (self._arrived, self._arrived_in, arrived),
        ):
            for season, team_id, player_id in rows:
                lists[season, team_id].add(player_id)
                whole[season].add(player_id)

    def of(self, season: int, *teams: int) -> Two:
        """The players the teams' games have listed, and those who came to them."""
        return (
            {player for team_id in teams for player in self._listed.get((season, team_id), ())},
            {player for team_id in teams for player in self._arrived.get((season, team_id), ())},
        )

    def anywhere(self, season: int) -> Two:
        """The same of every team, in a season or the one before."""
        return (
            self._listed_in.get(season, set()) | self._listed_in.get(season - 1, set()),
            self._arrived_in.get(season, set()) | self._arrived_in.get(season - 1, set()),
        )

    @property
    def listed(self) -> set[int]:
        """Every player some game has listed."""
        return {player for players in self._listed_in.values() for player in players}


class IdRow(NamedTuple):
    """What ref.id_map says of one name: the player it means, the nearest player while it waits, and how
    it was matched."""

    nba_id: str | None
    suggested: str | None
    method: str | None


def _strongest(methods: Iterable[str]) -> str:
    return min(methods, key=MATCH_METHODS.index)


@dataclass(frozen=True)
class Waiting:
    """A name on the review list: it found a player nowhere it is printed."""

    source: str
    name: str
    # The rows that carry it.
    rows: int
    first_season: int
    last_season: int
    # The nearest player, and his name.
    suggested: int | None = None
    suggested_name: str | None = None
    # The players the name fits, when it fits more than one in the same place.
    fits: tuple[str, ...] = ()


@dataclass
class SourceNames:
    """What the builder found for one source."""

    # The names by how they were matched.
    matched: Counter[str] = field(default_factory=Counter)
    waiting: list[Waiting] = field(default_factory=list)
    # The rows that carry a name, and those of them left with no player.
    rows: int = 0
    rows_without: int = 0
    # The rows whose player this run set or changed.
    rows_changed: int = 0

    @property
    def names(self) -> int:
        return sum(self.matched.values()) + len(self.waiting)


@dataclass
class Built:
    """What the builder did, by source."""

    sources: dict[str, SourceNames] = field(default_factory=dict)
    # ref.players is empty, so nothing was matched and nothing changed.
    no_players: bool = False
    # The players a game lists whom neither ref.players nor the seed file gives a name, so that no name
    # printed anywhere can be matched to them.
    nameless: list[int] = field(default_factory=list)


@dataclass
class _Name:
    """What became of one name over every place it is printed."""

    players: set[int] = field(default_factory=set)
    methods: set[str] = field(default_factory=set)
    rows: int = 0
    rows_without: int = 0
    seasons: set[int] = field(default_factory=set)
    # The players who were in every place the name is printed.
    always: set[int] | None = None
    # The players the name fits where it fits more than one.
    several: set[int] = field(default_factory=set)


class _Source:
    """The names of one source as they are worked through."""

    def __init__(self, source: str, names: PlayerNames) -> None:
        self.source = source
        self.names = names
        self.found: dict[str, _Name] = defaultdict(_Name)

    def look(
        self,
        printed: str,
        rows: int,
        season: int,
        on_team: Two,
        failing_that: Two | tuple[()] = (),
    ) -> int | None:
        """The player a name means in one place, noted under the name as printed: among those of the
        teams it is printed for, ``on_team``, and ``failing_that`` among others."""
        written = _written(self.source, printed)
        fit = None
        for among in (*on_team, *failing_that):
            fit = fit or self.names.fits(self.source, written, among)
        name = self.found[printed]
        name.rows += rows
        name.seasons.add(season)
        there = set().union(*on_team)
        name.always = there if name.always is None else name.always & there
        if fit is not None and len(fit[1]) == 1:
            name.players.add(fit[1][0])
            name.methods.add(fit[0])
            return fit[1][0]
        name.rows_without += rows
        if fit is not None:
            name.several.update(fit[1])
        return None

    def summary(self) -> tuple[SourceNames, dict[str, IdRow]]:
        """The source's figures and its rows of ref.id_map, by name."""
        summed = SourceNames()
        id_map: dict[str, IdRow] = {}
        for printed, name in sorted(self.found.items()):
            summed.rows += name.rows
            summed.rows_without += name.rows_without
            method: str | None
            nba_id = suggested = None
            if len(name.players) == 1:
                method = _strongest(name.methods)
                nba_id = str(next(iter(name.players)))
            elif name.players:
                method, nba_id = SHARED, None
            else:
                method = None
                nearest = self.names.nearest(_written(self.source, printed), name.always or ())
                suggested = None if name.several else nearest
                summed.waiting.append(
                    Waiting(
                        self.source,
                        printed,
                        name.rows,
                        min(name.seasons),
                        max(name.seasons),
                        suggested,
                        self.names.name(suggested) if suggested is not None else None,
                        tuple(sorted(self.names.name(player) or str(player) for player in name.several)),
                    )
                )
            if method is not None:
                summed.matched[method] += 1
            id_map[printed] = IdRow(nba_id, str(suggested) if suggested is not None else None, method)
        summed.waiting.sort(key=lambda waiting: (-waiting.rows, waiting.name))
        return summed, id_map


def _columns(rows: Iterable[tuple[object, ...]], width: int) -> list[list[object]]:
    """Rows turned into one list for each column, as the statements that take lists want them."""
    columns: list[list[object]] = [[] for _ in range(width)]
    for row in rows:
        for column, value in zip(columns, row, strict=True):
            column.append(value)
    return columns


def _written(source: str, printed: str) -> str:
    """A name as a source prints it, first name first."""
    return first_name_first(printed) if source == INJURIES else printed


def _injuries(
    db: duckdb.DuckDBPyConnection, names: PlayerNames, teams: Teams, games: list[str] | None
) -> tuple[_Source, list[tuple[Any, ...]]]:
    """Match the names on the injury reports. Returns them with the rows to change."""
    source = _Source(INJURIES, names)
    changed: list[tuple[Any, ...]] = []
    printed_there = (
        db.execute(queries.INJURY_NAMES)
        if games is None
        else db.execute(queries.INJURY_NAMES_OF_GAMES, [games])
    )
    for season, team_id, printed, has, rows in printed_there.fetchall():
        player_id = source.look(printed, rows, season, teams.of(season, team_id), teams.anywhere(season))
        if player_id != has:
            changed.append((season, team_id, printed, has, player_id))
    return source, changed


def _odds(
    db: duckdb.DuckDBPyConnection, names: PlayerNames, teams: Teams, games: list[str] | None
) -> tuple[_Source, list[tuple[Any, ...]]]:
    """Match the names in the prop odds. Returns them with the rows to change."""
    source = _Source(ODDS, names)
    changed: list[tuple[Any, ...]] = []
    if games is None:
        printed_there = db.execute(queries.PROP_NAMES)
    else:
        [(low, high)] = db.execute(queries.PROP_SNAPSHOT_RANGE, [games]).fetchall()
        printed_there = db.execute(queries.PROP_NAMES_OF_GAMES, [low, high, games])
    in_game: dict[str, Two] = {}
    for game_id, season, home, away, printed, has, rows in printed_there.fetchall():
        on_team = in_game.get(game_id)
        if on_team is None:
            on_team = in_game[game_id] = teams.of(season, home, away)
        player_id = source.look(printed, rows, season, on_team)
        if player_id != has:
            changed.append((game_id, printed, has, player_id))
    return source, changed


_MATCHERS = {INJURIES: _injuries, ODDS: _odds}


def _merged(before: dict[str, IdRow], here: dict[str, IdRow]) -> dict[str, IdRow]:
    """The names of a source after those of a few games were matched: what these games say, added to what
    is known from every game. A run over every game works the rows out from nothing again, so what this
    can't see, such as a name no row prints any more, lasts until then."""
    merged = dict(before)
    for name, found in here.items():
        had = before.get(name)
        if had is None:
            merged[name] = found
        elif found.method is None or had.method == SHARED:
            # These games add nothing. A name that waits keeps the nearest player of every place it is in.
            continue
        elif had.method is None:
            merged[name] = found
        elif found.method == SHARED or found.nba_id != had.nba_id:
            merged[name] = IdRow(None, None, SHARED)
        else:
            merged[name] = had._replace(method=_strongest((had.method, found.method)))
    return merged


@dataclass
class _Matched:
    """One source's names, matched, with what is left to write."""

    source: str
    summed: SourceNames
    # The rows to change, by where the name is printed: the player they have and the one they should have.
    changed: list[tuple[Any, ...]]
    # The source's rows of ref.id_map, as they were read and as they should be.
    before: dict[str, IdRow]
    after: dict[str, IdRow]

    @property
    def is_written(self) -> bool:
        return not self.changed and self.before == self.after


def _match(
    db: duckdb.DuckDBPyConnection, source: str, names: PlayerNames, teams: Teams, games: list[str] | None
) -> _Matched:
    """Match one source's names, in every game or in the given ones."""
    found, changed = _MATCHERS[source](db, names, teams, games)
    summed, after = found.summary()
    before = {name: IdRow(*row) for name, *row in db.execute(queries.ID_MAP, [PLAYER, source]).fetchall()}
    if games is not None:
        after = _merged(before, after)
        # A name these games don't match may have its player from another game.
        for waiting in list(summed.waiting):
            method = after[waiting.name].method
            if method is not None:
                summed.waiting.remove(waiting)
                summed.matched[method] += 1
    return _Matched(source, summed, changed, before, after)


def _write(db: duckdb.DuckDBPyConnection, matched: _Matched) -> None:
    """Write what one source's names were matched to. A row that another program has changed since the
    names were read keeps what that program gave it, which it worked out from a newer database."""
    source, changed = matched.source, matched.changed
    if changed and source == INJURIES:
        found = db.execute(queries.SET_INJURY_PLAYERS, _columns(changed, 5))
        [(matched.summed.rows_changed,)] = found.fetchall()
    elif changed:
        [(low, high)] = db.execute(
            queries.PROP_SNAPSHOT_RANGE, [sorted({game_id for game_id, *_ in changed})]
        ).fetchall()
        found = db.execute(queries.SET_ODDS_PLAYERS, [*_columns(changed, 4), low, high])
        [(matched.summed.rows_changed,)] = found.fetchall()
    before, after = matched.before, matched.after
    now = {name: IdRow(*row) for name, *row in db.execute(queries.ID_MAP, [PLAYER, source]).fetchall()}
    stale = sorted(
        name
        for name in before.keys() | after.keys()
        if before.get(name) != after.get(name) and now.get(name) == before.get(name)
    )
    if not stale:
        return
    db.execute(queries.DELETE_ID_MAP, [PLAYER, source, stale])
    new = [
        (PLAYER, source, name, *after[name], after[name].method == MANUAL) for name in stale if name in after
    ]
    if new:
        db.execute(queries.INSERT_ID_MAP, _columns(new, 7))


def build(paths: Paths, sources: Collection[str] = SOURCES, games: Collection[str] | None = None) -> Built:
    """Match the names of ``sources`` and write each row's player and each name's row of ref.id_map.

    With ``games``, only the names printed for those games are matched, which is what a parser asks for
    after it has loaded rows of a few games. Without, every name is matched again and ref.id_map is made
    again from nothing.

    The names are read from a copy of the database, so nobody waits for that, and the database itself is
    held only while the rows that differ are written.
    """
    only = None if games is None else sorted(games)
    with read_snapshot(paths) as db:
        players = db.execute(queries.PLAYER_FULL_NAMES).fetchall()
        if not players:
            return Built(no_players=True)
        names = PlayerNames.of(players, db.execute(queries.OTHER_PLAYER_NAMES).fetchall())
        teams = Teams(db.execute(queries.TEAM_LISTS).fetchall(), db.execute(queries.TEAM_ARRIVALS).fetchall())
        found = [_match(db, source, names, teams, only) for source in SOURCES if source in sources]
    unwritten = [matched for matched in found if not matched.is_written]
    if unwritten:
        with visit(paths) as db, transaction(db):
            for matched in unwritten:
                _write(db, matched)
    return Built(
        {matched.source: matched.summed for matched in found},
        nameless=sorted(player for player in teams.listed if names.name(player) is None),
    )
