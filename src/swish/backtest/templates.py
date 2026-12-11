"""The template coverage check: how often a team has enough rotations of its own to start from.

The design is in the Minutes and rotation tab, under "Part 4", at "Coverage first". Stage 2 builds a
game's rotation from one the coach has used, a template, edited for tonight's roster. Where fewer
than ``ENOUGH`` templates fit, a step-by-step substitution model runs instead. Before either is
built, this counts how often a past team-game had enough that fit, which says how much work the
step-by-step model deserves.

**What is counted:**

1. A team's library for a game is its earlier regular season games of this season and last under
   the coach in charge tonight (``ref.coach_spells``).
2. A rotation is taken for its starters and the three reserves who played most, its eight.
3. A template fits tonight when every one of its starters who is available tonight starts tonight.
   One of its eight who isn't available is replaced, which is what the substitution pairs (B13)
   will do once they are built. How many of the eight have to be replaced is counted, so the report
   can say how often enough templates fit with none replaced, with one, with two, and with any
   number.
4. A team-game is covered when ``ENOUGH`` or more of its library fit.

Tonight's starters and who was available are the box score's own, which is what the pre-tip run
knows from the posted lineup. An earlier run knows less, and its coverage can only be lower.

The design keeps only competitive games in the library. A rotation is used up to the point where a
game event took over, so a game that ended far apart still gives its first three quarters. The
report gives both: every game, and the games that ended under ``BLOWOUT`` points apart.
"""

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

import duckdb

from swish.backtest import queries
from swish.backtest.errors import BacktestError
from swish.backtest.walk import HOLDOUT_SEASON

# A team needs this many templates that fit, or the step-by-step model runs.
ENOUGH = 5
# The reserves of a rotation that have to match, beside its starters: the three who played most.
RESERVES = 3
# The library holds this season's games and last season's.
SEASONS = 2
# A game that ended this many points apart or more isn't a competitive one.
BLOWOUT = 20
# How many of a template's eight may be replaced, for each line of the report. None is any number.
REPLACED: tuple[int | None, ...] = (0, 1, 2, None)
# The first game under a coach of each band of the report, with the words the band is shown by.
EXPERIENCE = ((0, "under 10"), (10, "10 to 19"), (20, "20 to 39"), (40, "40 or more"))


@dataclass(frozen=True)
class Night:
    """One team's game: who started, the three reserves who played most, and who was available.
    ``coach`` is None where no coach is on file for the team that day."""

    game_date: date
    game_id: str
    season: int
    team_id: int
    margin: int
    coach: str | None
    starters: frozenset[int]
    reserves: frozenset[int]
    available: frozenset[int]


def replaced(template: Night, tonight: Night) -> int | None:
    """How many of a template's starters and top reserves would have to be replaced for it to be
    tonight's rotation. None where it doesn't fit: one of its starters is available tonight and
    doesn't start."""
    if (template.starters & tonight.available) - tonight.starters:
        return None
    return len((template.starters | template.reserves) - tonight.available)


@dataclass(frozen=True)
class Covered:
    """One team's game and the templates that fit it. ``library`` is the team's earlier games under
    tonight's coach. ``fits`` is how many of them fit with at most each of ``REPLACED`` replaced, in
    that order, and ``competitive`` the same from the games that ended under ``BLOWOUT`` apart."""

    game_date: date
    game_id: str
    team_id: int
    library: int
    fits: tuple[int, ...]
    competitive: tuple[int, ...]


def _counted(needed: Sequence[int | None]) -> tuple[int, ...]:
    fitting = [one for one in needed if one is not None]
    return tuple(
        len(fitting) if most is None else sum(1 for one in fitting if one <= most) for most in REPLACED
    )


def covered(nights: Sequence[Night], first: date, last: date) -> list[Covered]:
    """Each team-game from ``first`` to ``last`` with how many templates fit it, in the order of
    date, game and team. ``nights`` are the teams' games through ``last``, with those of the season
    before the first."""
    by_team: defaultdict[int, list[Night]] = defaultdict(list)
    for night in sorted(nights, key=lambda one: (one.game_date, one.game_id)):
        by_team[night.team_id].append(night)
    found = []
    for team_id, games in by_team.items():
        for place, tonight in enumerate(games):
            if not first <= tonight.game_date <= last:
                continue
            library = [
                earlier
                for earlier in games[:place]
                if earlier.coach is not None
                and earlier.coach == tonight.coach
                and earlier.season > tonight.season - SEASONS
            ]
            every = [replaced(template, tonight) for template in library]
            close = [replaced(template, tonight) for template in library if template.margin < BLOWOUT]
            found.append(
                Covered(
                    tonight.game_date,
                    tonight.game_id,
                    team_id,
                    len(library),
                    _counted(every),
                    _counted(close),
                )
            )
    return sorted(found, key=lambda one: (one.game_date, one.game_id, one.team_id))


def nights_through(
    db: duckdb.DuckDBPyConnection, first: date, last: date, *, holdout: bool = False
) -> list[Night]:
    """Every team's finished regular season games through ``last``, from the season before the one
    ``first`` falls in.

    Raises BacktestError if the dates reach into the holdout season without ``holdout``, as a walk
    does, and if no finished regular season game falls in them.
    """
    seasons = [season for (season,) in db.execute(queries.SEASONS_OF_GAMES, [first, last]).fetchall()]
    if not seasons:
        raise BacktestError(f"No finished regular season game from {first} to {last} is in the database.")
    if HOLDOUT_SEASON in seasons and not holdout:
        raise BacktestError(
            f"{first} to {last} reaches into {HOLDOUT_SEASON}-{(HOLDOUT_SEASON + 1) % 100:02d}, the "
            "season held back. It is scored once, when a stage is finished, and never to tune or to choose."
        )
    lines: defaultdict[tuple[date, str, int, int, int, str | None], list[tuple[int, bool, int]]]
    lines = defaultdict(list)
    for game_date, game_id, season, team_id, margin, coach, player_id, started, seconds in db.execute(
        queries.NIGHTS_PLAYED, [min(seasons) - SEASONS + 1, max(seasons), last]
    ).fetchall():
        lines[game_date, game_id, season, team_id, margin, coach].append((player_id, started, seconds))
    found = []
    for (game_date, game_id, season, team_id, margin, coach), players in lines.items():
        # The reserves who played most, the lower ID first among equals. One who never came on isn't one.
        bench = sorted(
            ((-seconds, player_id) for player_id, started, seconds in players if not started and seconds > 0)
        )
        found.append(
            Night(
                game_date,
                game_id,
                season,
                team_id,
                margin,
                coach,
                frozenset(player_id for player_id, started, _ in players if started),
                frozenset(player_id for _, player_id in bench[:RESERVES]),
                frozenset(player_id for player_id, _, _ in players),
            )
        )
    return found


def share_covered(rows: Sequence[Covered], place: int, *, competitive: bool = False) -> float | None:
    """The share of team-games with ``ENOUGH`` templates that fit, with at most the number at
    ``place`` of ``REPLACED`` replaced. None with no team-game."""
    if not rows:
        return None
    enough = sum(1 for row in rows if (row.competitive if competitive else row.fits)[place] >= ENOUGH)
    return enough / len(rows)
