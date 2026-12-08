"""Group C of the catalog, so far its last line: C12, per-minute box rates. What a player does with
his minutes, as the box score counts it.

The design is in the Features tab, under "C. Offense", and in "How every feature is built" at
"Layered priors". The choices it left open are in docs/decisions/2026-12-08-player-statistics.md.

The baseline in ``swish.models`` multiplies each rate by the player's projected minutes, which gives
his points, rebounds, assists, threes, steals, blocks and turnovers. Only the baseline reads them:
from stage 2 on a player's line comes from the chances the simulator plays.

**How a player's rate is worked out, for each statistic:**

1. The league's rate is every player's count over every player's minutes, in this season's games
   and last season's, as of the latest Monday.
2. His rate last season is his count over his minutes in last season's games, every game alike,
   pulled toward the league's by ``prior_k`` minutes.
3. His rate this season is the same over this season's games, the newest counting most, pulled
   toward step 2's by k minutes.

A player with no game has the league's rate, and one with no game last season is pulled straight
toward it.
"""

from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass

from swish.features import fits, queries
from swish.features.arithmetic import games_ago, layered, recency_weights, tally
from swish.features.context import Value
from swish.features.define import Asked, feature
from swish.features.known import refit_day

# The statistics a rate is given for, in the order the statements below give their counts.
STATS = ("points", "rebounds", "assists", "threes", "steals", "blocks", "turnovers")
# A rate is read from this season's games and last season's.
SEASONS = 2
# The number in C12's entry that last season's rate is pulled toward the league's by, in minutes.
PRIOR_K = "prior_k"


def rate_of(stat: str) -> str:
    """The name of the value that gives one statistic's rate."""
    return f"{stat}_per_minute"


@dataclass(frozen=True)
class _Played:
    """One game a player played: its season, his minutes and his counts, in the order of ``STATS``."""

    season: int
    minutes: float
    counts: tuple[float, ...]


def _lines_of_the_day(asked: Asked) -> dict[str, dict[tuple[int, int], list[_Played]]]:
    """Every rostered player of each game of tonight's date with the games he played, oldest first,
    by game and then by team and player. One statement answers for every game of the date."""
    day = asked.game.game_date

    def read() -> dict[str, dict[tuple[int, int], list[_Played]]]:
        tonight = [game_id for (game_id,) in asked.known.rows(queries.GAMES_ON, [day])]
        found: defaultdict[str, dict[tuple[int, int], list[_Played]]] = defaultdict(dict)
        for game_id, team_id, player_id, season, seconds, *counts in asked.known.rows(
            queries.BOX_LINES_OF_ROSTERS, [tonight]
        ):
            mine = found[game_id].setdefault((team_id, player_id), [])
            if season is not None:
                mine.append(_Played(season, seconds / 60, tuple(float(count) for count in counts)))
        return dict(found)

    return asked.known.once(("box lines of rosters", day), read)


def _league(asked: Asked) -> tuple[float, ...] | None:
    """The league's rate for each statistic over this season and last, as of the latest Monday. None
    before any game."""
    season = asked.game.season

    def read() -> tuple[float, ...] | None:
        ((minutes, *counts),) = asked.known.rows(
            queries.LEAGUE_BOX_TOTALS, [season - SEASONS + 1, season, refit_day(asked.cutoff)]
        )
        if not minutes:
            return None
        return tuple(float(count) / float(minutes) for count in counts)

    return asked.known.weekly(("league box rates", season), read)


@feature("C12", tuned=(PRIOR_K,))
def box_rates(asked: Asked) -> Iterator[Value]:
    """Per-minute box rates: what each player on the two rosters does for each minute he plays.

    ``points_per_minute``, and the same for rebounds, assists, threes, steals, blocks and turnovers,
    are his count over his minutes in this season's games, the newest counting most, pulled toward
    his rate last season by k minutes. Last season's is pulled toward the league's by ``prior_k``
    minutes. The sample is the minutes behind the rate, the priors' among them. A value is missing
    only before the league has played a game and he has none of his own.
    """
    season, half_life = asked.game.season, asked.settings.half_life_games
    k, prior_k = fits.penalty_of(asked), asked.tuned(PRIOR_K)
    league = _league(asked)
    players = _lines_of_the_day(asked).get(asked.game.game_id, {})
    for (team_id, player_id), games in sorted(players.items()):
        before = [game for game in games if game.season < season]
        now = [game for game in games if game.season == season]
        weights = recency_weights(games_ago([game.season for game in now], season), half_life)
        for place, stat in enumerate(STATS):
            last = tally([game.counts[place] for game in before], [game.minutes for game in before])
            this = tally([game.counts[place] for game in now], [game.minutes for game in now], weights)
            rate = layered(None if league is None else league[place], [(last, prior_k), (this, k)])
            yield asked.value(
                rate_of(stat),
                None if rate is None else round(rate.rate, fits.DECIMALS),
                team_id=team_id,
                player_id=player_id,
                sample=None if rate is None else round(rate.sample, fits.DECIMALS),
            )
