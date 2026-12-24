"""What stage 3's models say of a game, laid out as the loop reads it.

The design is in the Simulator tab, under step S6, and the draws are the Possession model tab's stage
3. What was chosen here is in docs/decisions/2026-12-22-the-flow-in-the-loop.md.

As ``swish.simulator.players`` does for stage 2, this reads one game's context once, before the loop
starts, and packs every number the loop needs into arrays by team, by how a chance started and by
place. The simulator holds no rule of the possession model: each is ``swish.models.flow``'s.

**The layers.** Each is one of ``record.STAGE3_LAYERS``, and a layer left out is None here:

- ``flow`` (H6): how long a chance takes and whether it is in transition by how it began, in place
  of pace and transition (E1, E2), and what the start and the band of the shot clock do to it.
- ``second`` (E8): what the two teams add to a shot after an offensive rebound.
- ``ends`` (H7): how a chance that begins with less than a shot clock left ends.
- ``penalty`` (H3): how often a defense fouls and how often that gives free throws, by its team fouls,
  which the loop keeps.
- ``late`` (E7): fouls on purpose, the late game's pace and two-for-ones. With it on, the end of the
  fourth quarter and of overtime goes by the margin (H7).
- ``guards`` (D8): who guards whom, which leans who is charged with a shooting foul, and what the five on
  defense do to the twos at the rim, to the one guarding the player with the ball.
- ``sizes`` (F6): what his height against the five, each by the chance that he is the one guarding him,
  does to his threes and his makes.

A replay at the league's rates (step S2) has them too, with every team at the league's, no second
chances and nobody guarding anybody: ``of_the_league`` gives those.
"""

from collections.abc import Collection, Sequence
from dataclasses import dataclass, replace

import numpy as np

from swish.features import Context
from swish.models import flow, late_game, matchups
from swish.models.flow import QUICK, Ends, Shifts
from swish.models.late_game import LateGame
from swish.models.matchups import Leans, Matchups
from swish.models.penalty import Standings, standings_of
from swish.simulator.errors import SimulatorError
from swish.simulator.rates import (
    QUARTER_SECONDS,
    SCALES,
    START_TYPES,
    TENTHS,
    LeagueRates,
    Rates,
    chances_by,
)
from swish.simulator.record import (
    END_OF_PERIOD,
    FLOW,
    LATE_GAME,
    MATCHUPS,
    MISMATCH,
    PENALTY,
    SECOND_CHANCES,
)
from swish.simulator.rotation import AWAY, HOME

# How finely a chance's length is laid out in ``_after``, and how often ``scale_with`` halves its search.
_POINTS = 100
_HALVINGS = 30
# The place in ``swish.models.flow.START_TYPES`` of each of the loop's start types: the two lists
# have the same names in different orders.
IN_FLOW = np.array([flow.START_TYPES.index(start) for start in START_TYPES])
WON_IN_PLAY = np.array([start in ("defensive_rebound", "live_turnover") for start in START_TYPES])


@dataclass(frozen=True)
class Flowing:
    """The start of a chance (H6). Every array but the last three is by the loop's start types, and
    ``added`` and ``runs`` by the team with the ball first.

    ``league`` is the seconds the league's chances of a start take and ``added`` what the two teams
    add to them. ``runs`` is the chance that a chance is in transition, 0 for a start that never is.
    ``shifts`` is what the start and the band of the shot clock do, or None where the context has no
    such table.
    """

    league: np.ndarray
    added: np.ndarray
    runs: np.ndarray
    shifts: Shifts | None = None

    def scales(self, offense: np.ndarray, start: np.ndarray, more_seconds: np.ndarray) -> np.ndarray:
        """What the league's length for each chance's start is multiplied by. ``more_seconds`` is
        what the five on offense add (F8)."""
        league = self.league[start]
        found: np.ndarray = flow.scales(league, self.added[offense, start] + more_seconds)
        return found


@dataclass(frozen=True)
class SecondChances:
    """What the two teams add after an offensive rebound (E8), by the team with the ball: to the log
    odds of a three and of a two at the rim, and to those of a make."""

    shots: np.ndarray
    makes: np.ndarray


@dataclass(frozen=True)
class Early:
    """The lengths of the league's chances that began before a period's last shot clock, as the loop
    reads them: the share no longer than each tenth, over every start and by how a chance starts."""

    below: np.ndarray
    below_by_start: np.ndarray


@dataclass(frozen=True)
class Stage3:
    """One game's stage 3 as the loop reads it. A layer that is None moves nothing. Where ``ends``
    plays a period's last shot clock, ``early`` is what the lengths of the chances before it are drawn
    from, in place of those of every chance, and ``scale`` what they are multiplied by in place of stage
    2's number (``scale_with``). ``rule`` is the penalty's table with either ``penalty`` or ``late`` on:
    the second needs the rule in it to say what a foul on purpose gives."""

    flow: Flowing | None = None
    second: SecondChances | None = None
    ends: Ends | None = None
    scale: float | None = None
    early: Early | None = None
    penalty: Standings | None = None
    late: LateGame | None = None
    rule: Standings | None = None
    guards: Matchups | None = None
    sizes: Matchups | None = None

    @property
    def draws(self) -> bool:
        """Whether any of them is on."""
        layers = (self.flow, self.second, self.ends, self.penalty, self.late, self.guards, self.sizes)
        return any(one is not None for one in layers)


@dataclass(frozen=True)
class Halves:
    """The league's chance lengths on either side of ``QUICK`` seconds, by how a chance starts: the
    last tenth within them, the share of chances that take no longer, and the average seconds of
    those, of the others and of all. They are the league's own seconds, before the scale that fits its
    chances to a quarter (``Rates.scale``)."""

    last: np.ndarray
    within: np.ndarray
    quick: np.ndarray
    slow: np.ndarray
    whole: np.ndarray


def halves_of(rates: Rates) -> Halves:
    """The lengths the loop draws from, split where a chance won in play stops being in transition."""
    below = rates.lengths_below_by_start
    if below is None:
        below = np.tile(rates.lengths_below, (len(START_TYPES), 1))
    share = np.diff(below, axis=1, prepend=0.0)
    seconds = np.arange(below.shape[1]) / TENTHS
    last = max(int(np.searchsorted(seconds, QUICK, side="right")) - 1, 0)
    within = below[:, last]
    beyond = below[:, -1] - within

    def average(part: slice, over: np.ndarray, otherwise: float) -> np.ndarray:
        found: np.ndarray = np.where(
            over > 0, (share[:, part] @ seconds[part]) / np.where(over > 0, over, 1.0), otherwise
        )
        return found

    return Halves(
        last=np.full(len(START_TYPES), last),
        within=within,
        quick=average(slice(0, last + 1), within, QUICK),
        slow=average(slice(last + 1, None), beyond, QUICK),
        whole=share @ seconds,
    )


def _flowing(given: flow.Flow, shifts: Shifts | None, team_ids: tuple[int, int]) -> Flowing:
    # A start the league has no seconds for keeps the league's lengths: nothing is much beside no end.
    league = np.array([given.league_seconds.get(start, np.inf) for start in START_TYPES])
    added, runs = np.zeros((2, len(START_TYPES))), np.zeros((2, len(START_TYPES)))
    for side in (HOME, AWAY):
        teams = team_ids[side], team_ids[1 - side]
        for place, start in enumerate(START_TYPES):
            added[side, place] = flow.added_seconds(given, *teams, start)
            runs[side, place] = flow.runs(given, *teams, start)
    return Flowing(league, added, runs, shifts)


def _after(ends: Ends, last: int) -> np.ndarray:
    """How many chances of a period's last shot clock end by the horn, on average, by the tenths left
    as the first of them starts: each is cut, or is a heave, or is played and leaves its seconds to the
    next."""
    tenths = round(ends.window * TENTHS)
    left = np.arange(tenths + 1) / TENTHS
    band = flow.band_of_left(ends, left)
    drawn = (np.arange(_POINTS) + 0.5) / _POINTS
    found = np.zeros(tenths + 1)
    for at in range(1, tenths + 1):
        used = flow.seconds_used(ends, last, np.full(_POINTS, band[at]), np.full(_POINTS, left[at]), drawn)
        # Hardly any time is used by some, whose next chance has as many to come as this one: the tenth
        # before stands in for it.
        then = np.interp(left[at] - used, left[:at], found[:at]).mean()
        heave = ends.heave[last, band[at]]
        found[at] = heave + (1 - ends.horn[last, band[at]] - heave) * (1 + then)
    return found


def scale_with(league: LeagueRates, ends: Ends) -> float:
    """What every chance length is multiplied by for a quarter to hold as many chances as the league's
    do, as ``swish.simulator.rates.length_scale`` works it out, where the chances of its last shot
    clock end as ``ends`` has them. The others are of the lengths the league's have before it, where
    the league has them counted.

    Raises SimulatorError where no scale between ``SCALES`` does it.
    """
    low, high = SCALES
    share = np.asarray(league.early_lengths or league.lengths, dtype=float)
    ended = chances_by(share, QUARTER_SECONDS / low)
    starts = np.diff(ended, prepend=0.0)
    starts[0] += 1.0
    # A game has three quarters of the first kind and one of the last.
    after = (3 * _after(ends, 0) + _after(ends, 1)) / 4
    left = np.arange(len(after)) / TENTHS

    def held(scale: float) -> float:
        """How many chances a quarter holds with the lengths times ``scale``."""
        at = np.arange(len(ended)) * (scale / TENTHS)
        opens = int(np.searchsorted(at, QUARTER_SECONDS - ends.window, side="right"))
        closes = int(np.searchsorted(at, QUARTER_SECONDS, side="right"))
        places = np.arange(opens, closes)
        first = max(opens - len(share), 0)
        lengths = places[:, None] - np.arange(first, opens)[None, :]
        reached = np.where(lengths < len(share), share[np.minimum(lengths, len(share) - 1)], 0.0)
        into = reached @ starts[first:opens]
        later = np.interp(QUARTER_SECONDS - at[places], left, after)
        return float(ended[opens - 1] + into @ (1 + later))

    if not held(high) <= league.chances_per_quarter <= held(low):
        raise SimulatorError(
            f"No scale from {low} to {high} on the league's chance lengths gives a period its "
            f"{league.chances_per_quarter:.2f} chances with its last seconds played as the league has them."
        )
    for _ in range(_HALVINGS):
        middle = (low + high) / 2
        low, high = (middle, high) if held(middle) > league.chances_per_quarter else (low, middle)
    return (low + high) / 2


def early_of(league: LeagueRates) -> Early | None:
    """The lengths of the league's chances before a period's last shot clock, or None where they
    weren't counted."""
    if not league.early_lengths:
        return None
    return Early(
        np.cumsum(league.early_lengths),
        np.cumsum(np.asarray(league.early_lengths_by_start, dtype=float), axis=1),
    )


def stage3_of(
    context: Context,
    team_ids: tuple[int, int],
    league: LeagueRates,
    off: Collection[str] = (),
    player_ids: Sequence[int] = (),
) -> Stage3:
    """Read a game's context for stage 3's layers, but those ``off`` names. A context that hasn't what
    a layer reads, as one built for stage 2 hasn't, leaves the layer out. ``league`` is the league's
    rates the loop plays with, and ``player_ids`` both teams' players in the order of
    ``swish.simulator.players.ids_of``, without whom nobody guards anybody."""
    given = flow.flow(context) if FLOW not in off else None
    second = flow.second_chance(context) if SECOND_CHANCES not in off else None
    added = None
    if second is not None:
        teams = [(team_ids[side], team_ids[1 - side]) for side in (HOME, AWAY)]
        added = SecondChances(
            shots=np.array([flow.second_shots(second, *both) for both in teams]),
            makes=np.array([flow.second_makes(second, *both) for both in teams]),
        )
    ends = flow.ends_of(context) if END_OF_PERIOD not in off else None
    # A foul on purpose gives free throws or doesn't by the penalty's rule, whether or not the
    # penalty moves the other fouls.
    standings = standings_of(context) if not {PENALTY, LATE_GAME} <= set(off) else None
    late = late_game.late_game_of(context, team_ids) if LATE_GAME not in off and standings else None
    guards = matchups.matchups_of(context, player_ids) if len(player_ids) else None
    return Stage3(
        flow=_flowing(given, flow.shifts_of(context), team_ids) if given is not None else None,
        second=added,
        ends=ends,
        scale=scale_with(league, ends) if ends is not None else None,
        early=early_of(league) if ends is not None else None,
        penalty=standings if PENALTY not in off else None,
        late=late,
        rule=standings,
        guards=guards if MATCHUPS not in off and guards is not None and guards.leans != Leans() else None,
        sizes=guards if MISMATCH not in off and guards is not None and guards.per_inch.any() else None,
    )


def of_the_league(context: Context, league: LeagueRates, off: Collection[str] = ()) -> Stage3:
    """The same with two average teams, for a replay of the league at its own rates."""
    given = flow.flow(context) if FLOW not in off else None
    found = stage3_of(context, (0, 0), league, (*off, FLOW, SECOND_CHANCES))
    if given is None:
        return found
    # A replay draws a zone from the league's one mix, in transition or not.
    shifts = flow.shifts_of(context, by_zone=False)
    return replace(found, flow=_flowing(flow.of_the_league(given), shifts, (0, 0)))
