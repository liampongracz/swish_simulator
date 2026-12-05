"""The player names builder: gives each row of an injury report and each prop price its player.

The injury report and the books print a player's name and no ID. The parsers keep the name as printed,
and this builder works out the player afterwards, so a name matched later reaches the rows loaded
earlier. On each run it looks at every name of a source again, wherever it is printed:

- **A name on an injury report** is looked for among the players of the team it is printed under: the
  ones in that team's box scores and lineups of that season, which list the inactive players too.
  Failing that it is looked for among everyone listed by any team in that season or the one before,
  since a report can name a player under his new team before a game lists him there.
- **A name in the prop odds** is looked for among the players of the game's two teams, listed the
  same way.

``swish.parsers.names`` says when a name fits a player. A name is matched only when exactly one of
those players fits it, so nothing is guessed: a book that lists a player in the wrong game leaves
those prices with no player.

The builder writes the player on the rows of ``pregame.injury_reports`` and ``market.odds`` that
lack him or have another, and makes the source's rows of ``ref.id_map`` again: one row per name, with
the player it means and how it was matched. A name that found a player nowhere waits for review, with
the nearest player as a suggestion. A person settles it with a line in the seed file
``ref.player_names``.

The lists of a team's players come from its games. They don't come from ``ref.rosters``: the rosters
builder reads the players these names were matched to, so neither can wait for the other.
"""

from collections import Counter, defaultdict
from collections.abc import Collection, Iterable
from dataclasses import dataclass, field

import duckdb

from swish.common import Paths
from swish.db import transaction, visit
from swish.parsers import queries
from swish.parsers.names import MANUAL, MATCH_METHODS, SHARED, PlayerNames, first_name_first
from swish.parsers.sources import injury_reports, odds

INJURIES, ODDS = injury_reports.SOURCE, odds.SOURCE
SOURCES = (INJURIES, ODDS)
# The kind of thing ref.id_map holds names for.
PLAYER = "player"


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
        written: str,
        rows: int,
        season: int,
        among: Collection[int],
        failing_that: Collection[int] = (),
    ) -> int | None:
        """The player a name means in one place, noted under the name as printed. ``written`` is the
        name first name first."""
        fit = self.names.fits(self.source, written, among)
        if fit is None and failing_that:
            fit = self.names.fits(self.source, written, failing_that)
        name = self.found[printed]
        name.rows += rows
        name.seasons.add(season)
        name.always = set(among) if name.always is None else name.always & set(among)
        if fit is not None and len(fit[1]) == 1:
            name.players.add(fit[1][0])
            name.methods.add(fit[0])
            return fit[1][0]
        name.rows_without += rows
        if fit is not None:
            name.several.update(fit[1])
        return None

    def summary(self) -> tuple[SourceNames, list[tuple[object, ...]]]:
        """The source's figures and its rows of ref.id_map."""
        summed = SourceNames()
        id_map: list[tuple[object, ...]] = []
        for printed, name in sorted(self.found.items()):
            summed.rows += name.rows
            summed.rows_without += name.rows_without
            method: str | None
            nba_id = suggested = None
            if len(name.players) == 1:
                method = min(name.methods, key=MATCH_METHODS.index)
                nba_id = str(next(iter(name.players)))
            elif name.players:
                method, nba_id = SHARED, None
            else:
                method = None
                written = first_name_first(printed) if self.source == INJURIES else printed
                suggested = None if name.several else self.names.nearest(written, name.always or ())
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
            id_map.append(
                (
                    PLAYER,
                    self.source,
                    printed,
                    nba_id,
                    str(suggested) if suggested is not None else None,
                    method,
                    method == MANUAL,
                )
            )
        summed.waiting.sort(key=lambda waiting: (-waiting.rows, waiting.name))
        return summed, id_map


def _columns(rows: Iterable[tuple[object, ...]], width: int) -> list[list[object]]:
    """Rows turned into one list for each column, as the statements that take lists want them."""
    columns: list[list[object]] = [[] for _ in range(width)]
    for row in rows:
        for column, value in zip(columns, row, strict=True):
            column.append(value)
    return columns


def _changed(db: duckdb.DuckDBPyConnection, statement: str, columns: list[list[object]]) -> int:
    [(count,)] = db.execute(statement, columns).fetchall()
    return int(count)


def _injuries(
    db: duckdb.DuckDBPyConnection, names: PlayerNames, lists: dict[tuple[int, int], set[int]]
) -> tuple[SourceNames, list[tuple[object, ...]]]:
    by_season: dict[int, set[int]] = defaultdict(set)
    for (season, _), players in lists.items():
        by_season[season] |= players
    source = _Source(INJURIES, names)
    found = []
    for season, team_id, printed, rows in db.execute(queries.INJURY_NAMES).fetchall():
        wider = by_season.get(season, set()) | by_season.get(season - 1, set())
        player_id = source.look(
            printed, first_name_first(printed), rows, season, lists.get((season, team_id), ()), wider
        )
        found.append((season, team_id, printed, player_id))
    summed, id_map = source.summary()
    summed.rows_changed = _changed(db, queries.SET_INJURY_PLAYERS, _columns(found, 4))
    return summed, id_map


def _odds(
    db: duckdb.DuckDBPyConnection, names: PlayerNames, lists: dict[tuple[int, int], set[int]]
) -> tuple[SourceNames, list[tuple[object, ...]]]:
    source = _Source(ODDS, names)
    found = []
    in_game: dict[str, set[int]] = {}
    for game_id, season, home, away, printed, rows in db.execute(queries.PROP_NAMES).fetchall():
        among = in_game.get(game_id)
        if among is None:
            among = in_game[game_id] = lists.get((season, home), set()) | lists.get((season, away), set())
        found.append((game_id, printed, source.look(printed, printed, rows, season, among)))
    summed, id_map = source.summary()
    summed.rows_changed = _changed(db, queries.SET_ODDS_PLAYERS, _columns(found, 3))
    return summed, id_map


_BUILDERS = {INJURIES: _injuries, ODDS: _odds}


def build(paths: Paths, sources: Collection[str] = SOURCES) -> Built:
    """Match every name of ``sources`` again: write each row's player, and make the sources' rows of
    ref.id_map again."""
    built = Built()
    with visit(paths) as db, transaction(db):
        players = db.execute(queries.PLAYER_FULL_NAMES).fetchall()
        if not players:
            built.no_players = True
            return built
        names = PlayerNames.of(players, db.execute(queries.OTHER_PLAYER_NAMES).fetchall())
        lists: dict[tuple[int, int], set[int]] = defaultdict(set)
        for season, team_id, player_id in db.execute(queries.TEAM_LISTS).fetchall():
            lists[season, team_id].add(player_id)
        for source in SOURCES:
            if source not in sources:
                continue
            summed, id_map = _BUILDERS[source](db, names, lists)
            db.execute(queries.DELETE_ID_MAP, [PLAYER, source])
            if id_map:
                db.execute(queries.INSERT_ID_MAP, _columns(id_map, 7))
            built.sources[source] = summed
    return built
