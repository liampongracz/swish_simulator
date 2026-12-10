"""Who starts, as projectors, so ``walk`` can score the projected five like any other projection.

- ``projected_five``: each rostered player's chance of starting as the baseline makes it, with the
  five a team is projected to start marked.
- ``last_games_five``: the five who started the team's last game, which is the naive reference the
  projected five have to beat.
- ``posted_five``: the five a team had posted in the NBA's lineups file by the cutoff, expected or
  confirmed. Before the five is confirmed it is the NBA's own projection, which ours is set beside.
- ``fives``: a walk's rows turned into one row for each team in each game, which is what the two
  are scored and compared on: how many of the five named did start.
- ``misses``: what became of the players named who didn't start: out, sat, or off the bench.

Each projector says which team a player is named for, so a player named in one team's five who has
since been traded to tonight's opponent, and starts for it, counts for neither.

The design scores the share of the projected starters who started and the share of teams whose whole
five was right, since one wrong starter changes every lineup after it.
"""

from collections import defaultdict
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass

from swish.backtest import queries
from swish.backtest.scoring import Scored
from swish.backtest.walk import AVAILABLE, ENTERED, STARTED, Projection, Projector, Unscored
from swish.features import Game, Registry, context_from
from swish.features.known import Known
from swish.models import projected_starters
from swish.models.starters import STARTERS

# The word put on the projections of the five a team is projected to start.
FIVE = "five"
_POSTED = "A5"


def projected_five(registry: Registry) -> Projector:
    """The baseline's starters under one registry: a projector that gives each rostered player's
    chance of starting tonight, with the five projected to start marked as such."""

    def project(known: Known, games: Sequence[Game]) -> Iterator[Projection]:
        for game in games:
            for player in projected_starters(context_from(known, registry, game.game_id)):
                yield Projection(
                    game.game_id,
                    STARTED,
                    player.starts,
                    player.player_id,
                    FIVE if player.projected else None,
                    player.team_id,
                )

    return project


def last_games_five(known: Known, games: Sequence[Game]) -> Iterator[Projection]:
    """The players who started each team's last game, each given 1 and marked as one of the five. A
    team with no game before this one has none."""
    for game_id, team_id, player_id in known.rows(
        queries.LAST_GAMES_STARTERS, [[game.game_id for game in games]]
    ):
        yield Projection(game_id, STARTED, 1.0, player_id, FIVE, team_id)


def posted_five(registry: Registry) -> Projector:
    """The five each team had posted by the cutoff (A5), expected or confirmed, each given 1 and
    marked as one of the five. A team that had posted none has none, and neither has a registry that
    doesn't build the posted lineup."""

    def project(known: Known, games: Sequence[Game]) -> Iterator[Projection]:
        for game in games:
            for value in context_from(known, registry, game.game_id).of(_POSTED):
                if value.name in ("starter", "expected_starter") and value.number:
                    yield Projection(game.game_id, STARTED, 1.0, value.player_id, FIVE, value.team_id)

    return project


def fives(rows: Sequence[Scored], unscored: Sequence[Unscored] = ()) -> list[Scored]:
    """One row for each team in each game that was projected: how many of the five it was projected
    to start did start, set against five. A projected starter who was on no list of the team's in
    the box score has no row, and so counts as one who didn't start. ``unscored`` are the walk's
    projections with no result, which is where a team none of whose players has a row is found: it
    got none of its five right."""
    right: defaultdict[tuple[str, int], int] = defaultdict(int)
    dates = {}
    for left_out in unscored:
        if left_out.target == STARTED:
            dates[left_out.game_id, left_out.team_id] = left_out.game_date
            right[left_out.game_id, left_out.team_id] += 0
    for row in rows:
        if row.target != STARTED or row.team_id is None:
            continue
        dates[row.game_id, row.team_id] = row.game_date
        right[row.game_id, row.team_id] += int(row.group == FIVE and row.actual == 1.0)
    return [
        Scored(dates[game_id, team_id], game_id, STARTED, team_id, None, float(count), float(STARTERS))
        for (game_id, team_id), count in sorted(right.items())
    ]


@dataclass(frozen=True)
class Misses:
    """Why the players named in some fives didn't start: how many weren't available, how many
    dressed and sat by the coach's decision, how many came off the bench, and how many were on no
    list in the box score or were never named, as where a team had no five to name."""

    out: int
    sat: int
    bench: int
    unlisted: int

    @property
    def all(self) -> int:
        return self.out + self.sat + self.bench + self.unlisted


Happened = Mapping[tuple[str, str, int | None], tuple[int | None, float]]


def misses(rows: Sequence[Scored], happened: Happened, unscored: Sequence[Unscored] = ()) -> Misses:
    """What became of the players named in the fives of a walk's ``rows`` who didn't start.

    ``happened`` is what ``swish.backtest.walk.results`` gives for the same games, with who was
    available and who entered in it. It has everyone on a list in the box score, where a projector's
    rows have only the players it projected. ``unscored`` are the walk's projections with no result,
    as ``fives`` takes them.
    """
    out = sat = bench = 0
    for row in rows:
        if row.target != STARTED or row.group != FIVE or row.actual == 1.0:
            continue
        _, was_available = happened.get((row.game_id, AVAILABLE, row.player_id), (None, 0.0))
        _, did_enter = happened.get((row.game_id, ENTERED, row.player_id), (None, 0.0))
        if not was_available:
            out += 1
        elif not did_enter:
            sat += 1
        else:
            bench += 1
    wrong = sum(int(row.actual - row.projected) for row in fives(rows, unscored))
    return Misses(out, sat, bench, wrong - out - sat - bench)


def not_all(row: Scored) -> float:
    """A loss for a row of ``fives``: 1 where the whole five wasn't right, and 0 where it was."""
    return float(row.projected < row.actual)
