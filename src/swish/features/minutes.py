"""Group B of the catalog: minutes and rotation. How many minutes each player plays.

The design is in the Models tab, under "Part 3: how long". The choices it left open are in
docs/decisions/2026-12-06-minutes.md.

Built so far: B1 and B2, which is step 1.3a. The baseline in ``swish.models`` makes each player's
minutes of them, scaled to the team's total. B3 to B5, B10 and B12 come with steps 1.3b to 1.3e.
"""

import math
from collections import defaultdict
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

from swish.features import fits, queries
from swish.features.arithmetic import games_ago, recency_weights, shrink, spread, tally
from swish.features.context import Value
from swish.features.define import Asked, feature
from swish.features.known import refit_day

# A player's minutes are read from this season's games and last season's.
SEASONS = 2
# The high end of a player's minutes, and of a role's: the share of games at or below it.
HIGH_END = 0.9


@dataclass(frozen=True)
class Line:
    """One box score line of a player: the season, the minutes he played, whether he started and
    whether he was available. A player who was available and has no minutes sat the game out by the
    coach's decision."""

    season: int
    minutes: float
    started: bool
    was_available: bool

    @property
    def entered(self) -> bool:
        return self.minutes > 0


@dataclass(frozen=True)
class _Rostered:
    """One player on a roster tonight, with his lines oldest first."""

    team_id: int
    player_id: int
    lines: tuple[Line, ...]


def _tonight(asked: Asked) -> list[_Rostered]:
    """Every rostered player of tonight's game with his lines. One statement answers for every game
    of the date, since a reader is usually asked for all of a night's games."""
    day = asked.game.game_date

    def read() -> dict[str, list[_Rostered]]:
        tonight = [game_id for (game_id,) in asked.known.rows(queries.GAMES_ON, [day])]
        lines: defaultdict[tuple[str, int, int], list[Line]] = defaultdict(list)
        for game_id, team_id, player_id, played, season, seconds, started, available in asked.known.rows(
            queries.LINES_OF_ROSTERS, [tonight]
        ):
            mine = lines[game_id, team_id, player_id]
            if played is not None:
                mine.append(Line(season, seconds / 60, bool(started), bool(available)))
        found: defaultdict[str, list[_Rostered]] = defaultdict(list)
        for (game_id, team_id, player_id), mine in lines.items():
            found[game_id].append(_Rostered(team_id, player_id, tuple(mine)))
        return dict(found)

    return asked.known.once(("lines of rosters", day), read).get(asked.game.game_id, [])


def high_end(minutes: Sequence[float]) -> float | None:
    """The high end of some games' minutes: the lowest of them that ``HIGH_END`` of them are at or
    below. None with no game."""
    if not minutes:
        return None
    return sorted(minutes)[max(math.ceil(HIGH_END * len(minutes)) - 1, 0)]


@feature("B1", tuned=("offseason_games",))
def recent_minutes(asked: Asked) -> Iterator[Value]:
    """Recent minutes: how long each player on the two rosters has been playing, and how often.

    ``minutes`` is the recency-weighted mean of his minutes in the games he entered, of this season
    and last, with the offseason between counted as extra games. It is pulled toward his plain mean
    this season by k games, or toward last season's until he has entered one. ``spread`` is how far
    his minutes vary from game to game under the same weights, and ``high_minutes`` the high end of
    them. ``entered_share`` is the share of the games he was available for that he entered, under
    the same weights. Each is missing for a player with no such game.
    """
    game, k = asked.game, fits.penalty_of(asked)
    half_life, offseason = asked.settings.half_life_games, asked.tuned("offseason_games")
    for player in _tonight(asked):
        entered = [line for line in player.lines if line.entered]
        minutes = [line.minutes for line in entered]
        weights = recency_weights(
            games_ago([line.season for line in entered], game.season, offseason), half_life
        )
        this_season = [line.minutes for line in entered if line.season == game.season]
        prior = tally(this_season or minutes, [1.0] * len(this_season or minutes)).rate
        recent = shrink(tally(minutes, [1.0] * len(minutes), weights), prior, k)
        available = [line for line in player.lines if line.was_available]
        ages = games_ago([line.season for line in available], game.season, offseason)
        share = tally(
            [float(line.entered) for line in available],
            [1.0] * len(available),
            recency_weights(ages, half_life),
        )
        team_id, player_id = player.team_id, player.player_id
        yield asked.value(
            "minutes",
            None if recent is None else round(recent.rate, fits.DECIMALS),
            team_id=team_id,
            player_id=player_id,
            sample=None if recent is None else round(recent.sample, fits.DECIMALS),
        )
        apart = spread(minutes, weights)
        yield asked.value(
            "spread",
            None if apart is None else round(apart, fits.DECIMALS),
            team_id=team_id,
            player_id=player_id,
        )
        yield asked.value("high_minutes", high_end(minutes), team_id=team_id, player_id=player_id)
        yield asked.value(
            "entered_share",
            None if share.rate is None else round(share.rate, fits.DECIMALS),
            team_id=team_id,
            player_id=player_id,
            sample=round(share.sample, fits.DECIMALS) if share.rate is not None else None,
        )


def _high_by_role(asked: Asked) -> dict[bool, tuple[float, int]]:
    """The high end of the minutes of the league's starters and of its reserves, each with the number
    of lines behind it, over the games before the latest Monday."""
    season = asked.game.season

    def read() -> dict[bool, tuple[float, int]]:
        rows = asked.known.rows(
            queries.HIGH_SECONDS_BY_ROLE, [HIGH_END, season - SEASONS + 1, season, refit_day(asked.cutoff)]
        )
        return {bool(started): (seconds / 60, int(lines)) for started, seconds, lines in rows}

    return asked.known.weekly(("high minutes by role", season), read)


@feature("B2")
def starter(asked: Asked) -> Iterator[Value]:
    """Starter: whether each player on the two rosters started the last game he entered, and how long
    a starter and a reserve play at the high end.

    ``started_last`` is missing for a player who has entered no game this season or last.
    ``starter_high_minutes`` and ``reserve_high_minutes`` are the league's, over this season and
    last as of the latest Monday: the minutes that nine in ten of a role's games were at or below.
    The players a team is projected to start, and the starters it has posted (A5), come later.
    """
    by_role = _high_by_role(asked)
    for started, name in ((True, "starter_high_minutes"), (False, "reserve_high_minutes")):
        high, lines = by_role.get(started, (None, None))
        yield asked.value(name, high, sample=lines)
    for player in _tonight(asked):
        entered = [line for line in player.lines if line.entered]
        yield asked.value(
            "started_last",
            float(entered[-1].started) if entered else None,
            team_id=player.team_id,
            player_id=player.player_id,
        )
