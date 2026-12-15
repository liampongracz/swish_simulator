"""F7 of the catalog, at stage 3: familiarity. Step 3.4, a candidate.

The design is in the Features tab, row F7: the possessions the five and each pair of them have
played together. A lineup that has played together a lot may do better than its players' own
numbers add up to, and one thrown together may do worse; whether it does is for the backtest of
stage 3 to say. What was chosen is in docs/decisions/2026-12-15-matchups-and-familiarity.md.

- **F7, familiarity.** For each of the two teams, ``possessions``: the possessions of both teams in
  its games of this season whose results were known, the preseason's left out. The table
  ``Familiarity`` has, for each five of each team whose players are all on tonight's roster, the
  possessions they have played together this season, and the same for each pair of players. A
  possession is counted at both ends: the team's own and the other team's, as a stint gives them.
"""

from collections.abc import Iterator
from dataclasses import dataclass
from itertools import combinations

from swish.features import queries
from swish.features.context import Value
from swish.features.define import Asked, feature
from swish.features.tables import Given, Table


@dataclass(frozen=True)
class Familiarity(Table):
    """The possessions players of tonight's two rosters have played together this season, at both
    ends of the floor. ``fives`` is keyed by the team and its five from the lowest id up, and
    ``pairs`` by the team and the two players, the lower id first. A five or a pair that hasn't
    played together has no entry: its possessions are none."""

    fives: dict[tuple[int, ...], int]
    pairs: dict[tuple[int, int, int], int]


def familiarity(
    stints: list[tuple[int, tuple[int, ...], int]], rosters: dict[int, frozenset[int]]
) -> tuple[dict[int, int], Familiarity]:
    """Each team's possessions, and its fives' and pairs' possessions together, from its stints:
    the team, the five on the floor, and the possessions of both teams. Only fives and pairs of
    players on the team's roster are kept, each from the lowest id up whatever order it came in."""
    totals: dict[int, int] = {}
    fives: dict[tuple[int, ...], int] = {}
    pairs: dict[tuple[int, int, int], int] = {}
    for team, five, possessions in stints:
        totals[team] = totals.get(team, 0) + possessions
        roster = rosters.get(team, frozenset())
        on_it = tuple(sorted(player for player in five if player in roster))
        if len(on_it) == len(five) == 5:
            fives[(team, *on_it)] = fives.get((team, *on_it), 0) + possessions
        for one, other in combinations(on_it, 2):
            pairs[team, one, other] = pairs.get((team, one, other), 0) + possessions
    return totals, Familiarity(dict(sorted(fives.items())), dict(sorted(pairs.items())))


@feature("F7")
def lineup_familiarity(asked: Asked) -> Iterator[Value | Given]:
    """Familiarity (F7): for each of the two teams, ``possessions``, the possessions of both teams in
    its games of this season so far, and ``fives_played``, how many fives of tonight's roster have
    played together. With them the table ``Familiarity``, once a five or a pair of the two rosters
    has played together: a table with nothing in it isn't given."""
    rosters: dict[int, set[int]] = {asked.game.home_team_id: set(), asked.game.away_team_id: set()}
    for team, player in asked.known.rows(queries.ROSTERS_OF, [asked.game.game_id]):
        rosters.setdefault(int(team), set()).add(int(player))
    stints = [
        (int(team), tuple(int(player) for player in five), int(possessions))
        for team, five, possessions in asked.known.rows(queries.STINTS_OF_THE_TEAMS, [asked.game.game_id])
    ]
    totals, table = familiarity(stints, {team: frozenset(players) for team, players in rosters.items()})
    for team in (asked.game.home_team_id, asked.game.away_team_id):
        yield asked.value("possessions", totals.get(team, 0), team_id=team)
        yield asked.value("fives_played", sum(1 for five in table.fives if five[0] == team), team_id=team)
    if table.fives or table.pairs:
        yield asked.table(table)
