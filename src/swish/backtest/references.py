"""The naive references: the simplest projections worth beating.

A model is kept only if it beats these on the same games. Each is a projector for ``walk``: it is
handed the feature builder's reader and a date's games, and reads only what was known at the cutoff.

- ``season_average``: each player's average this season, in the games he played.
- ``last_five``: his average over the last five games he played. The design calls it the harder of the
  two to beat.
- ``league_average``: for a game's margin and total, the league's average home margin and total so
  far.

A player is projected if he is on either team's roster as it was known at the cutoff and has a game
to average. Nobody else is: a reference doesn't know tonight's box score any more than a model does.
"""

from collections.abc import Iterator, Sequence

from swish.backtest import queries
from swish.backtest.walk import MARGIN, PLAYER_TARGETS, TOTAL, Projection
from swish.features import Game
from swish.features.known import Known

LAST_GAMES = 5
# Until a season has this many finished games, the league's averages are last season's.
LEAGUE_GAMES_NEEDED = 100


def _averages(rows: Sequence[tuple[object, ...]]) -> Iterator[Projection]:
    """A projection of each player target from a player's totals over some games."""
    for game_id, _team_id, player_id, games, seconds, *counts in rows:
        assert isinstance(game_id, str) and isinstance(player_id, int)
        assert isinstance(games, int) and isinstance(seconds, int)
        yield Projection(game_id, PLAYER_TARGETS[0], seconds / 60 / games, player_id)
        for target, count in zip(PLAYER_TARGETS[1:], counts, strict=True):
            # A count no box score of his has is missing, and isn't projected.
            if count is not None:
                assert isinstance(count, int)
                yield Projection(game_id, target, count / games, player_id)


def season_average(known: Known, games: Sequence[Game]) -> Iterator[Projection]:
    """Each rostered player's minutes and counts a game this season, in the games he played."""
    yield from _averages(known.rows(queries.SEASON_TOTALS, [[game.game_id for game in games]]))


def last_five(known: Known, games: Sequence[Game]) -> Iterator[Projection]:
    """Each rostered player's minutes and counts a game over the last five games he played, of this
    season or the one before."""
    yield from _averages(
        known.rows(queries.LAST_GAMES_TOTALS, [[game.game_id for game in games], LAST_GAMES])
    )


def league_average(known: Known, games: Sequence[Game]) -> Iterator[Projection]:
    """For each game, the league's average home margin and total this season so far. Last season's
    stand in until this one has 100 finished games. With neither, the game isn't projected."""
    for game_id, played, margin, total, played_before, margin_before, total_before in known.rows(
        queries.LEAGUE_TOTALS, [[game.game_id for game in games]]
    ):
        if played < LEAGUE_GAMES_NEEDED:
            played, margin, total = played_before, margin_before, total_before
        if played:
            yield Projection(game_id, MARGIN, margin / played)
            yield Projection(game_id, TOTAL, total / played)
