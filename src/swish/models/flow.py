"""How a possession flows: how it began, how much of the shot clock its chance has used, and the end
of the period. Step 3.1 of the possession model.

The design is in the Possession model tab, where "each stage 3 term is fitted with the stage 2
log-odds, transition included, as a fixed starting point", and in the Features tab, rows H6, E8 and
H7. What the features give is in docs/decisions/2026-12-15-the-flow-of-a-possession.md, and how it is
used here in docs/decisions/2026-12-22-the-flow-in-the-loop.md.

**How long a chance takes and whether it is in transition** (H6), by how it began, in place of
``swish.models.tempo``'s one number for every start:

- ``first_chance_seconds``: the seconds a chance that began one way takes, one team against another:
  the league's for that start, plus what the offense and the defense each add.
- ``length_scale``: the same over the league's, and ``scales`` for many chances at once, from what
  ``added_seconds`` says the two teams add.
- ``runs``: the chance that a possession begun with the ball won in play is in transition.
- ``beyond_scale``: for one of those, whose length is drawn once it is known whether it is in
  transition, how far past ``QUICK`` seconds one that isn't goes, for the chances of the start to
  take what the two teams' do on average.

**What the start and the shot clock do to a chance** (H6's ``StartShifts``), as arrays, with
``start`` a place in ``START_TYPES`` and ``band`` one in ``BANDS`` for each chance:

- ``more_shots``: what is added to the log odds of a three and of a two at the rim. The player's
  shot mix (C2) is already split between the half court and transition, so what transition does is
  no part of it.
- ``more_turnovers``, ``more_makes`` and ``more_assisted``: the same for a turnover, a make by zone
  and an assisted make. The player's own rates of these (C8, C3 and C4) are over every chance,
  transition and the half court together, so a chance in transition is moved by what transition
  does, and one that isn't the other way, by as much as leaves the average chance where it was.
- ``team_share``: the share of chances that end in a turnover charged to the team, a shot clock
  violation among them.

**A second chance** (E8): ``second_shots`` and ``second_makes`` give what the two teams add to the log
odds of a three, of a two at the rim and of a make after an offensive rebound, on top of the league's
shift for one, which is H6's.

**The end of a period** (H7): ``ends_of`` lays out, for chances that begin with less than a shot clock
left, how often the horn ends one with no shot, how often it ends in a heave and how long the others
take, by the seconds left, and ``band_of_left`` and ``kind_of`` say which row of it a chance reads: at
the end of a game a team ahead lets the clock run out and one behind shoots at once. ``seconds_used``
draws how long after one that ends in play the next can begin, and ``share_past`` says how often that is
long.
"""

from dataclasses import dataclass, replace
from typing import cast

import numpy as np

from swish.features import Context
from swish.features.flow import (
    ASSISTED,
    BANDS,
    CLOCKS,
    DEFENSE,
    MAKE,
    MAKE_WEIGHT,
    OFFENSE,
    RIM,
    SECOND_CHANCE,
    START_TYPES,
    THREE,
    TURNOVER,
    WON_IN_PLAY,
    ZONES,
    EndOfPeriod,
    PeriodEnd,
    StartShifts,
    clock_of,
    seconds_name,
    transition_name,
)
from swish.features.offense import ShotMix
from swish.features.queries import TRANSITION_SECONDS, USED_PARTS
from swish.models.errors import ModelError

__all__ = [
    "BANDS",
    "QUICK",
    "START_TYPES",
    "Ends",
    "Flow",
    "SecondChance",
    "Shifts",
    "added_seconds",
    "band_of_left",
    "bands_of",
    "beyond_scale",
    "ends_of",
    "first_chance_seconds",
    "flow",
    "kind_of",
    "length_scale",
    "more_assisted",
    "more_makes",
    "more_shots",
    "more_turnovers",
    "of_the_league",
    "runs",
    "scales",
    "second_chance",
    "second_makes",
    "second_shots",
    "seconds_used",
    "share_past",
    "shifts_of",
    "team_share",
]

# The seconds within which a chance is in transition where the ball was won in play, as the feature
# builder has it.
QUICK = float(TRANSITION_SECONDS)
# No pair of teams is taken to be faster or slower than the league by more than this, as a share of
# the league's seconds, and no possession won in play surer than this to be in transition, as
# ``swish.models.tempo`` has both.
_MOST = 0.5
_SUREST = 0.99
# The least the league's chances of a start that aren't in transition go past ``QUICK``, in seconds, for
# a stretch of them to be worked out.
_FEWEST = 1e-6
# A chance that isn't in transition goes no further past ``QUICK`` than the league's by more than
# this, as a share of what the league's go past it, nor less far.
_FARTHEST = 0.75
_EARLY, _MIDDLE, _LATE = range(len(BANDS))
_SECOND = START_TYPES.index(SECOND_CHANCE)


# How long a chance takes, and transition.


@dataclass(frozen=True)
class Flow:
    """What a context says of its two teams by how a chance began: the league's seconds to the end of
    a chance and its share in transition, by the start, and each team's own of both, by the side, the
    team and the start."""

    league_seconds: dict[str, float]
    league_transition: dict[str, float]
    seconds: dict[tuple[str, int, str], float]
    transition: dict[tuple[str, int, str], float]


def _read(context: Context) -> Flow | None:
    league_seconds = {
        start: number
        for start in START_TYPES
        if (number := context.number("H6", f"league_seconds_{start}")) is not None and number > 0
    }
    league_transition = {
        start: number
        for start in WON_IN_PLAY
        if (number := context.number("H6", f"league_transition_share_{start}")) is not None
    }
    if not league_seconds:
        return None
    seconds: dict[tuple[str, int, str], float] = {}
    transition: dict[tuple[str, int, str], float] = {}
    named = {
        name_of(side, start): (held, side, start)
        for name_of, held, starts in (
            (seconds_name, seconds, START_TYPES),
            (transition_name, transition, WON_IN_PLAY),
        )
        for side in (OFFENSE, DEFENSE)
        for start in starts
    }
    for value in context.of("H6"):
        if value.team_id is not None and value.number is not None and value.name in named:
            held, side, start = named[value.name]
            held[side, value.team_id, start] = value.number
    return Flow(league_seconds, league_transition, seconds, transition)


def flow(context: Context) -> Flow | None:
    """What a game's context has of how long its teams' chances take by how they began, read once for
    the context. None where the context has no league number: one built for an earlier stage, or for
    a game before the league has played one."""
    return context.once("flow", lambda: _read(context))


def of_the_league(given: Flow) -> Flow:
    """The same with every team at the league's: an average team, whichever it is."""
    return replace(given, seconds={}, transition={})


def added_seconds(given: Flow, offense_team_id: int, defense_team_id: int, start: str) -> float:
    """What one team's offense and the other's defense add to the seconds of a chance that began one
    way: 0 for a start the league has no seconds for."""
    league = given.league_seconds.get(start)
    if league is None:
        return 0.0
    fast = given.seconds.get((OFFENSE, offense_team_id, start), league) - league
    return fast + given.seconds.get((DEFENSE, defense_team_id, start), league) - league


def scales(league: np.ndarray, added: np.ndarray) -> np.ndarray:
    """What the league's lengths are multiplied by for chances that take ``league`` seconds on
    average and ``added`` more, held to the bounds."""
    found: np.ndarray = 1 + np.clip(added / league, -_MOST, _MOST)
    return found


def first_chance_seconds(
    given: Flow, offense_team_id: int, defense_team_id: int, start: str, more_seconds: float = 0.0
) -> float | None:
    """How many seconds a chance that began one way takes one team against the other, on average: the
    league's for the start, plus what the offense adds and what the defense does. None where the
    league has had no such chance. ``more_seconds`` is what the five on offense add to a first
    chance beyond their team's pace (F8)."""
    league = given.league_seconds.get(start)
    if league is None:
        return None
    added = added_seconds(given, offense_team_id, defense_team_id, start) + more_seconds
    return league + min(max(added, -_MOST * league), _MOST * league)


def length_scale(
    given: Flow, offense_team_id: int, defense_team_id: int, start: str, more_seconds: float = 0.0
) -> float:
    """What the length of a chance that began one way, drawn from the league's lengths for that start,
    is multiplied by for one team's offense against the other's defense."""
    seconds = first_chance_seconds(given, offense_team_id, defense_team_id, start, more_seconds)
    return 1.0 if seconds is None else seconds / given.league_seconds[start]


def runs(given: Flow, offense_team_id: int, defense_team_id: int, start: str) -> float:
    """The chance that a possession one team begins with the ball won in play is in transition
    against the other: the league's share for that start, plus the two teams' effects on it. 0 for a
    start that is never in transition."""
    league = given.league_transition.get(start)
    if league is None:
        return 0.0
    running = given.transition.get((OFFENSE, offense_team_id, start), league) - league
    allowed = given.transition.get((DEFENSE, defense_team_id, start), league) - league
    return min(max(league + running + allowed, 1 - _SUREST), _SUREST)


def beyond_scale(seconds: np.ndarray, runs: np.ndarray, quick: np.ndarray, slow: np.ndarray) -> np.ndarray:
    """What the seconds past ``QUICK`` of a chance that isn't in transition are multiplied by, where
    the ball was won in play: a share ``runs`` of the start's chances are in transition and take
    ``quick`` seconds on average, the league's others take ``slow``, and all of them together are to
    take ``seconds``. A chance in transition keeps its length, so what the two teams add to a
    chance's seconds beyond how often they run falls on the others, as far as the bounds go."""
    others = (seconds - runs * quick) / np.maximum(1 - runs, 1 - _SUREST)
    beyond = np.maximum(slow - QUICK, _FEWEST)
    found: np.ndarray = np.clip((others - QUICK) / beyond, 1 - _FARTHEST, 1 + _FARTHEST)
    return found


# What the start and the shot clock do.


@dataclass(frozen=True)
class Shifts:
    """``StartShifts`` laid out as the draws read it. The first four are by start and band: what is
    added to the log odds of a turnover, of a three, of a two at the rim, of a make and of an
    assisted make. ``running`` is what is added beyond them to a turnover on a chance that isn't in
    transition and on one that is, and ``running_makes`` and ``running_assisted`` the same by zone,
    each centered so that the league's average chance is where it was. ``team_share`` is the share of
    chances by start and band that end in a turnover charged to the team. ``early`` and ``late`` are
    the seconds at which each start's early band ends and its late band begins."""

    turnover: np.ndarray
    three: np.ndarray
    rim: np.ndarray
    make: np.ndarray
    assisted: np.ndarray
    running: np.ndarray
    running_makes: np.ndarray
    running_assisted: np.ndarray
    team_share: np.ndarray
    early: np.ndarray
    late: np.ndarray


def _centered(move: float, share: float) -> tuple[float, float]:
    """What a chance in the half court and one in transition are moved by, where transition moves the
    log odds by ``move`` and a ``share`` of chances are in it, for an average of nothing."""
    return -share * move, (1 - share) * move


def _shifts(table: StartShifts, given: Flow | None, mixes: np.ndarray | None) -> Shifts:
    if table.starts != START_TYPES or table.bands != BANDS or set(CLOCKS) != {24, 14}:
        raise ModelError("The start shifts are for other starts or bands than the model's.")
    clocks = [clock_of(start) for start in START_TYPES]

    def by_start(outcome: str) -> np.ndarray:
        return np.array(
            [
                [shift + more for more in table.by_band[outcome][clock]]
                for shift, clock in zip(table.by_start[outcome], clocks, strict=True)
            ]
        )

    counted = np.array([table.chances[start] for start in START_TYPES], dtype=float)
    # The league's share of chances in transition. The early band alone would miss those that took 8
    # seconds to the tenth, so it is used only for a start the league's share isn't known for.
    total = counted.sum()
    ran = [
        counted[place].sum() * given.league_transition[start]
        if given is not None and start in given.league_transition
        else counted[place, _EARLY]
        for place, start in enumerate(START_TYPES)
        if start in WON_IN_PLAY
    ]
    share = float(sum(ran) / total) if total else 0.0
    in_zone = np.full(len(ZONES), share)
    if mixes is not None and share > 0:
        # A zone the league shoots more from in transition has more of its attempts there.
        fast, slow = share * mixes[1], (1 - share) * mixes[0]
        in_zone = np.where(fast + slow > 0, fast / np.where(fast + slow > 0, fast + slow, 1.0), share)

    def by_zone(outcome: str) -> np.ndarray:
        moves = table.transition_by_zone[outcome]
        return np.array(
            [_centered(moves.get(zone, 0.0), float(at)) for zone, at in zip(ZONES, in_zone, strict=True)]
        ).T

    return Shifts(
        turnover=by_start(TURNOVER),
        three=by_start(THREE),
        rim=by_start(RIM),
        make=by_start(MAKE),
        assisted=by_start(ASSISTED),
        running=np.array(_centered(table.transition[TURNOVER], share)),
        running_makes=by_zone(MAKE),
        running_assisted=by_zone(ASSISTED),
        team_share=np.array([table.team_turnovers[start] for start in START_TYPES]),
        early=np.array([table.early_share * clock for clock in clocks]),
        late=np.array([table.late_share * clock for clock in clocks]),
    )


def shifts_of(context: Context, *, by_zone: bool = True) -> Shifts | None:
    """The start's and the shot clock's shifts of a context, laid out once for the context. None
    where the context has none. The league's shot mixes (C2) say how many of a zone's attempts are in
    transition, and without them every zone has the league's share. ``by_zone`` off is for a loop that
    draws the zone from one mix, in transition or not, where that is what every zone has."""

    def read() -> Shifts | None:
        table = context.table("H6", StartShifts)
        mix = context.table("C2", ShotMix) if by_zone else None
        if table is None:
            return None
        mixes = (
            None
            if mix is None
            else np.array([[each[zone] for zone in ZONES] for each in (mix.half_court, mix.transition)])
        )
        return _shifts(table, flow(context), mixes)

    return context.once("start shifts" if by_zone else "start shifts in one mix", read)


def bands_of(given: Shifts, start: np.ndarray, seconds: np.ndarray) -> np.ndarray:
    """The band of the shot clock each chance ended in, from how it began and how long it took, as the
    shifts were counted. A chance won in play that took 8 seconds to the tenth is in transition and in
    the middle band."""
    found: np.ndarray = np.where(
        seconds < given.early[start], _EARLY, np.where(seconds >= given.late[start], _LATE, _MIDDLE)
    )
    return found


def more_shots(given: Shifts, start: np.ndarray, band: np.ndarray) -> np.ndarray:
    """What is added to the log odds that an attempt is a three and that a two is at the rim: n by 2,
    as ``swish.models.laid_out.zones`` takes it from the defending team."""
    return np.column_stack([given.three[start, band], given.rim[start, band]])


def more_turnovers(given: Shifts, start: np.ndarray, band: np.ndarray, running: np.ndarray) -> np.ndarray:
    """What is added to the log odds that a chance a player ends is a turnover."""
    found: np.ndarray = given.turnover[start, band] + given.running[np.asarray(running).astype(int)]
    return found


def more_makes(given: Shifts, start: np.ndarray, band: np.ndarray, running: np.ndarray) -> np.ndarray:
    """What is added to the log odds that an attempt that drew no foul goes in, by zone: n by 5."""
    found: np.ndarray = (
        given.make[start, band][:, None] + given.running_makes[np.asarray(running).astype(int)]
    )
    return found


def more_assisted(given: Shifts, start: np.ndarray, band: np.ndarray, running: np.ndarray) -> np.ndarray:
    """What is added to the log odds that a make is assisted, by zone: n by 5."""
    found: np.ndarray = (
        given.assisted[start, band][:, None] + given.running_assisted[np.asarray(running).astype(int)]
    )
    return found


def team_share(given: Shifts, start: np.ndarray, band: np.ndarray) -> np.ndarray:
    """The chance that a chance ends in a turnover charged to the team."""
    found: np.ndarray = given.team_share[start, band]
    return found


# Second chances.


@dataclass(frozen=True)
class SecondChance:
    """What each team adds to the log odds of a three, of a two at the rim and of a make after an
    offensive rebound (E8), beyond the league's shift for one, by the side, the team and the
    outcome, and how much of what they add to a make is used."""

    effects: dict[tuple[str, int, str], float]
    make_weight: float = 1.0


def second_chance(context: Context) -> SecondChance | None:
    """What a context has of its teams' second chances. None where it has none."""

    def read() -> SecondChance | None:
        named = {
            f"{side}_{outcome}_shift": (side, outcome)
            for side in (OFFENSE, DEFENSE)
            for outcome in (THREE, RIM, MAKE)
        }
        effects = {
            (named[value.name][0], value.team_id, named[value.name][1]): value.number
            for value in context.of("E8")
            if value.team_id is not None and value.number is not None and value.name in named
        }
        weight = context.number("E8", MAKE_WEIGHT)
        return SecondChance(effects, 1.0 if weight is None else weight) if effects else None

    return context.once("second chances", read)


def _both(given: SecondChance, offense_team_id: int, defense_team_id: int, outcome: str) -> float:
    return given.effects.get((OFFENSE, offense_team_id, outcome), 0.0) + given.effects.get(
        (DEFENSE, defense_team_id, outcome), 0.0
    )


def second_shots(given: SecondChance, offense_team_id: int, defense_team_id: int) -> tuple[float, float]:
    """What the two teams add after an offensive rebound to the log odds that an attempt is a three
    and that a two is at the rim."""
    return (
        _both(given, offense_team_id, defense_team_id, THREE),
        _both(given, offense_team_id, defense_team_id, RIM),
    )


def second_makes(given: SecondChance, offense_team_id: int, defense_team_id: int) -> float:
    """What the two teams add after an offensive rebound to the log odds that an attempt that drew no
    foul goes in, as much of it as is used."""
    return given.make_weight * _both(given, offense_team_id, defense_team_id, MAKE)


# The end of a period.


@dataclass(frozen=True)
class Ends:
    """H7's table laid out, each array by the kind of ending and by the band of the seconds left as the
    chance began. The first kind is a period before the fourth, the second the fourth or an overtime
    whatever the score, and then those by the margin of the team with the ball, one for each band of
    ``margins``, without the chances fouled on purpose (``kind_of``). They hold the chance that the
    horn ends it with no shot, the chance that it ends in a heave and how often a heave goes in.
    ``used_below`` is of a chance that ends in neither: the chance that it takes no more than each equal
    part of the seconds left, up to the start of the next chance, and last that it takes them all.
    ``edges`` is where each band begins and ``window`` where the last ends. ``after_change`` says whether
    a missed heave is the team's and not the shooter's, as from 2025-26 on."""

    edges: np.ndarray
    window: float
    after_change: bool
    horn: np.ndarray
    heave: np.ndarray
    heave_made: np.ndarray
    used_below: np.ndarray
    margins: np.ndarray

    @property
    def share_used(self) -> np.ndarray:
        """How much of the seconds left a chance that ends in play takes, on average, by kind and
        band."""
        each = np.diff(self.used_below, axis=-1, prepend=0.0)
        parts = each.shape[-1] - 1
        found: np.ndarray = each @ np.append((np.arange(parts) + 0.5) / parts, 1.0)
        return found


def _used_below(one: PeriodEnd) -> np.ndarray:
    """The running total of a band's ``used``. Where no chance ended in play, one would take all the
    seconds left."""
    if not one.used:
        return np.append(np.zeros(USED_PARTS), 1.0)
    found: np.ndarray = np.cumsum(one.used) / sum(one.used)
    return found


def ends_of(context: Context) -> Ends | None:
    """The end of a period as a context has it, laid out. None where it has none."""

    def read() -> Ends | None:
        table = context.table("H7", EndOfPeriod)
        if table is None:
            return None
        kinds = (table.quarters, table.last, *table.by_margin)

        def each(number: str) -> np.ndarray:
            return np.array([[cast(float, getattr(one, number)) for one in bands] for bands in kinds])

        return Ends(
            edges=np.array(table.edges),
            window=table.window,
            after_change=table.after_change,
            horn=each("horn"),
            heave=each("heave"),
            heave_made=each("heave_made"),
            used_below=np.array([[_used_below(one) for one in bands] for bands in kinds]),
            margins=np.array(table.margins).reshape(-1, 2),
        )

    return context.once("the end of a period", read)


def band_of_left(given: Ends, left: np.ndarray) -> np.ndarray:
    """The band of the seconds left each chance began in."""
    found: np.ndarray = np.clip(np.searchsorted(given.edges, left, side="right") - 1, 0, None)
    return found


def kind_of(given: Ends, margin: np.ndarray) -> np.ndarray:
    """Which kind of ending each chance of the fourth quarter or an overtime has where fouls on
    purpose are drawn apart, by the margin of the team with the ball."""
    lows = given.margins[:, 0]
    found: np.ndarray = 2 + np.clip(np.searchsorted(lows, margin, side="right") - 1, 0, len(lows) - 1)
    return found


def seconds_used(
    given: Ends, kind: np.ndarray | int, band: np.ndarray, left: np.ndarray, drawn: np.ndarray
) -> np.ndarray:
    """How long a chance that ends in neither the horn nor a heave takes, up to the start of the next
    one, of the seconds left as it began, by a number drawn evenly from 0 to 1. ``kind`` is the kind of
    ending: 0 before the fourth quarter, 1 in it and in overtime, or one of ``kind_of``. It is the
    league's own spread of them for the band, laid evenly within each part, so a team holds for the last
    shot as often as the league's do. One that takes them all leaves no time for another."""
    below = given.used_below[kind, band]
    parts = below.shape[-1] - 1
    part = np.minimum((drawn[:, None] >= below).sum(axis=1), parts)
    each = np.arange(drawn.size)
    before = np.where(part > 0, below[each, np.maximum(part - 1, 0)], 0.0)
    within = below[each, part] - before
    into = np.where(within > 0, (drawn - before) / np.where(within > 0, within, 1.0), 0.0)
    found: np.ndarray = left * np.where(part == parts, 1.0, np.minimum((part + into) / parts, 1.0))
    return found


def share_past(given: Ends, kind: np.ndarray, band: np.ndarray, part: float) -> np.ndarray:
    """How often ``seconds_used`` takes more than a ``part`` of the seconds left."""
    below = given.used_below[kind, band]
    parts = below.shape[-1] - 1
    whole = min(int(part * parts), parts - 1)
    before = below[..., whole - 1] if whole else np.zeros(below.shape[:-1])
    found: np.ndarray = 1 - before - (part * parts - whole) * (below[..., whole] - before)
    return found
