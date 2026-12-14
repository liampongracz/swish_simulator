"""The rotation timeline: who a team has on the floor at each half minute of tonight's game. Step
2.1a of the minutes and rotation model, the templates.

The design is in the Minutes and rotation tab, under "Part 4: when". What was chosen here is in
docs/decisions/2026-12-11-rotation-templates.md.

Coaches are creatures of habit, so tonight's rotation starts from one the team has played, a
**template**, and is edited for who is in uniform and for each player's minutes. ``templates_for``
gives a team's templates for one set of players in uniform: up to ``TEMPLATES`` of them, each the
five on the floor at each of regulation's 96 half-minute steps, with a weight. The simulator draws
one for each game it plays.

**How a team's templates are made:**

1. **Tonight's minutes.** The players in uniform are taken as sure to be available and the rest as
   out, and stage 1's models are asked again: who starts (``swish.models.starters``) and each
   player's minutes and chance of entering (``swish.models.baseline``). So a starter drawn out
   gives his minutes to the teammates who absorb them and his start to his stand-in. The minutes
   are then moved for the kind of game and what the season has at stake (``swish.models.depth``):
   toward the top of the rotation in the postseason, and away from it for a team with nothing
   left to play for.
2. **Garbage time out.** A rotation in which the team emptied its bench is restated as a game
   still to be won: it is its own up to that step, and from there on the nearest of the team's
   games in which it didn't. Tonight's blowout is ``swish.models.benching``'s to play.
3. **Choosing.** Each rotation of the team's library (B13) has a weight: it halves with every
   ``template_half_life`` of the team's games since, and is multiplied by ``starter_out`` for each
   of its starters who doesn't start tonight and by ``reserve_out`` for each of its three
   most-played reserves who isn't in uniform. Where the context has coach tenure (E9), one played
   before tonight's coach took over is multiplied by its ``previous_coach`` too. The heaviest are
   kept.
4. **A night's budget.** Each template is given a night of its own: every player in uniform who
   doesn't start enters by his chance of entering, and each who plays is given his minutes plus a
   draw from his night-to-night spread (B1). They are scaled to regulation's 240, each held to
   his ceiling. The minutes and the chances are for a game still to be won: stage 1's are for
   games as they went, so what garbage time has done to each player's nights in the team's
   rotations is taken out first (``garbage_time``).
5. **Filling gaps.** A starter of the template who doesn't start tonight hands his spells to one
   of tonight's starters who didn't start then, and takes that player's if he had any. A player
   of the template who isn't playing tonight hands his to a player who wasn't in it. Who takes
   whose is by how often the one has come on for the other (B13), pulled toward how alike their
   positions are, and by how close the minutes are. A player still without a spell takes part of
   one from the teammate he most often comes on for, never of a half's opening stint.
6. **Fitting the budget.** Spells are lengthened and shortened a half minute at a time, at their
   ends, where coaches make their changes: at a substitution the player over his budget gives a
   step to the player under it, the widest gap first, until no substitution has two players a
   minute apart. The spells of a player nobody replaced shrink to nothing this way. Coaches open
   each half with their starters and seldom cut that stint short, so each half's opening stint is
   left as the template had it, up to its first substitution, and a substitution that ends a
   stint begun as a half opened is moved only where nothing else can be.

A substitution is one player for another in one of five **seats**. Where several players change at
once the play-by-play doesn't say who came on for whom, and they are paired by B13.

A blowout is answered by ``swish.models.benching`` (step 2.1b), foul trouble by
``swish.models.foul_trouble`` (2.1c), and a close finish and overtime by ``swish.models.closing``
(2.1d). The step-by-step model for a team with too few rotations of its own is still to come.
Until then a team's templates are the best it has, however few fit, and the backtest says how they
do where few do.
"""

import hashlib
import math
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date

import numpy as np

from swish.features import Context
from swish.features.coaches import PREVIOUS_COACH
from swish.features.context import checked, make_value
from swish.features.player_profile import NO_POSITION, POSITIONS
from swish.features.rotations import (
    ON_THE_FLOOR,
    PAIR_K,
    RESERVE_OUT,
    SPREAD_SCALE,
    STARTER_OUT,
    STEPS,
    TEMPLATE_HALF_LIFE,
    Rotation,
    Rotations,
    spells_of,
)
from swish.models.baseline import LEAST_MINUTES, REGULATION_MINUTES, player_minutes, scale_to
from swish.models.depth import power_of, reshaped
from swish.models.errors import RotationError
from swish.models.starters import projected_starters

__all__ = [
    "RESERVES",
    "TEMPLATES",
    "Choices",
    "GarbageTime",
    "Night",
    "Templates",
    "choices_for",
    "edited",
    "fits",
    "garbage_time",
    "neutral",
    "on_the_floor",
    "pairs_for",
    "seats_of",
    "template_of",
    "templates_for",
    "tonight",
    "weights_of",
]

# How many templates a team is given for one set of players in uniform, at most.
TEMPLATES = 30
# The reserves of a rotation that count when it is weighed, beside its starters: the three who
# played most. A rotation fits tonight, as the coverage check counts it, when each of its starters
# who is in uniform starts.
RESERVES = 3
STEPS_A_MINUTE = 2
# A night's draw from a player's spread is held within this many spreads of his minutes.
_WIDEST = 2.0
# A substitution moves a step from one player to the other only while they are this far apart or
# more, in steps over or under budget.
_APART = 2
# How many substitutions are made for one template, at most, where none is left to move.
_CARVES = 24
# The steps each half opens at. Coaches open a half with their starters and seldom cut that stint
# short, so the fit leaves each half's opening stint, from the step it opens at to its first
# substitution, as the template had it, and moves the end of a stint begun as a half opened last. On
# 2024-25 the starting five played together 8.40 minutes a game in the templates fitted with no
# preference, and 8.78 with those spells only moved last, against 12.79 as played: the fit still
# opened a third of second halves with another five on made-up games, and a player new to a template
# was given the end of a starter's opening stint. With the opening stints kept, 11.86. The starting
# five's stretches together later in a half are moved last of all: on two weeks of 2024-25, 12.37
# minutes a game against 11.95 without and 12.60 as played (docs/decisions, the starting five
# together).
_OPENINGS = (0, STEPS // 2)

Scores = tuple[float, ...]
# A seat's spells: the player, the step he took the seat at, and the step he left it at.
Seat = list[list[int]]


@dataclass(frozen=True)
class Night:
    """What stage 1 says of one team tonight with a given set of players in uniform: who starts,
    and for each player in uniform his minutes if he plays, his ceiling, his chance of entering
    and his night-to-night spread."""

    team_id: int
    starters: tuple[int, ...]
    minutes: dict[int, float]
    ceilings: dict[int, float]
    chances: dict[int, float]
    spreads: dict[int, float]


@dataclass(frozen=True)
class Templates:
    """A team's templates for one set of players in uniform. ``fives`` is by template, step and
    seat: the place in ``player_ids`` of each of the five on the floor. ``weights`` add up to 1.
    ``game_ids`` are the games each was made from, and ``steps`` each one's budget, by template
    and place: how many steps the player was to play."""

    player_ids: tuple[int, ...]
    fives: np.ndarray
    weights: np.ndarray
    game_ids: tuple[str, ...]
    steps: np.ndarray


def _in_uniform(context: Context, playing: Mapping[int, bool]) -> Context:
    """The same context with some players sure to be available and others sure not to be, as the
    user's own word on each (A6) would have it."""
    team_of = {
        value.player_id: value.team_id
        for value in context.values
        if value.player_id in playing and value.team_id is not None
    }
    kept = [
        value
        for value in context.values
        if not (value.feature == "A6" and value.name == "chance" and value.player_id in playing)
    ]
    said = [
        make_value("A6", "chance", team_of.get(player_id), player_id, float(is_in))
        for player_id, is_in in sorted(playing.items())
    ]
    return replace(context, values=checked((*kept, *said)))


def tonight(context: Context, team_id: int, in_uniform: Mapping[int, bool]) -> Night:
    """What stage 1 says of a team's night with these of its players in uniform and those out:
    ``in_uniform`` says which, by player. Five start: the five stage 1 projects, and where it
    projects fewer, the players in uniform with the most minutes beside them.

    It is worked out once for a context, a team and a set of players, whoever asks.

    Raises RotationError where fewer than five are in uniform.
    """
    key = ("the night of", team_id, tuple(sorted(in_uniform.items())))
    return context.once(key, lambda: _worked_night(context, team_id, in_uniform))


def _worked_night(context: Context, team_id: int, in_uniform: Mapping[int, bool]) -> Night:
    dressed = [player_id for player_id, is_in in sorted(in_uniform.items()) if is_in]
    if len(dressed) < ON_THE_FLOOR:
        raise RotationError(
            f"Team {team_id} has {len(dressed)} players in uniform, and a rotation needs five."
        )
    held = _in_uniform(context, in_uniform)
    stage_1 = {one.player_id: one for one in player_minutes(held) if one.team_id == team_id}
    spread = {value.player_id: value.number for value in context.of("B1") if value.name == "spread"}
    minutes = {
        player_id: stage_1[player_id].minutes if player_id in stage_1 else 0.0 for player_id in dressed
    }
    projected = [
        one.player_id
        for one in projected_starters(held)
        if one.team_id == team_id and one.projected and one.player_id in minutes
    ]
    rest = sorted(
        (player_id for player_id in dressed if player_id not in projected), key=lambda p: (-minutes[p], p)
    )
    starters = tuple(sorted([*projected, *rest][:ON_THE_FLOOR]))
    chances = {player_id: stage_1[player_id].chance if player_id in stage_1 else 0.0 for player_id in dressed}
    return Night(
        team_id,
        starters,
        reshaped(minutes, chances, power_of(context, team_id)),
        {
            player_id: stage_1[player_id].ceiling if player_id in stage_1 else float(REGULATION_MINUTES)
            for player_id in dressed
        },
        chances,
        {player_id: spread.get(player_id) or 0.0 for player_id in dressed},
    )


def neutral(rotations: Sequence[Rotation]) -> list[Rotation]:
    """A team's rotations as each would have gone in a game still to be won. One in which the
    team emptied its bench is its own up to that step, and from there on the nearest of the
    team's games in which it didn't, one with the same starters before any other. The bench is
    emptied in tonight's game by ``swish.models.benching``, from the margin, and would be counted
    twice if the templates had it in them too. With no game to take the rest from, a rotation is
    left as it was played."""
    whole = [place for place, rotation in enumerate(rotations) if rotation.emptied is None]
    restated = []
    for place, rotation in enumerate(rotations):
        if rotation.emptied is None or not whole:
            restated.append(rotation)
            continue
        starters = rotation.starters
        nearest = min(
            whole, key=lambda other: (rotations[other].starters != starters, abs(other - place), other)
        )
        fives = [*rotation.fives()[: rotation.emptied], *rotations[nearest].fives()[rotation.emptied :]]
        restated.append(replace(rotation, spells=spells_of(fives), emptied=None))
    return restated


@dataclass(frozen=True)
class GarbageTime:
    """What garbage time has done to each player's nights in a team's rotations. ``minutes`` is
    what to add to a player's minutes in a game he plays in to have them for a game still to be
    won, and ``entering`` what to multiply his chance of entering by: the share of the games he
    entered that he would have entered had none been decided."""

    minutes: dict[int, float]
    entering: dict[int, float]


NO_GARBAGE_TIME = GarbageTime({}, {})


def garbage_time(played: Sequence[Rotation], restated: Sequence[Rotation], half_life: float) -> GarbageTime:
    """What garbage time has done to each player's nights, from a team's rotations as they were
    played and as ``neutral`` restated them, oldest first. A game counts by its age in the team's
    games, as a template's weight does.

    Stage 1's minutes are for games as they went, and so have the regulars' early nights and the
    last players' late minutes in them. The bench is emptied again in the simulated games that
    are decided, so a template's budget is for a game that isn't: a regular's minutes go up by
    what garbage time has cost him, and a player who has entered only with the game decided
    doesn't enter by his chance at all.
    """
    entered: defaultdict[int, float] = defaultdict(float)
    was: defaultdict[int, float] = defaultdict(float)
    would_enter: defaultdict[int, float] = defaultdict(float)
    would: defaultdict[int, float] = defaultdict(float)
    for age, (before, after) in enumerate(zip(reversed(played), reversed(restated), strict=True)):
        weight = 0.5 ** (age / half_life)
        for player_id, steps in before.steps_of().items():
            entered[player_id] += weight
            was[player_id] += weight * steps
        for player_id, steps in after.steps_of().items():
            would_enter[player_id] += weight
            would[player_id] += weight * steps
    minutes, entering = {}, {}
    for player_id, games in entered.items():
        neutral_games = would_enter.get(player_id, 0.0)
        entering[player_id] = min(neutral_games / games, 1.0)
        if neutral_games > 0:
            shift = would[player_id] / neutral_games - was[player_id] / games
            minutes[player_id] = shift / STEPS_A_MINUTE
    return GarbageTime(minutes, entering)


def _reserves(rotation: Rotation) -> tuple[int, ...]:
    """The reserves of a rotation who played most, ``RESERVES`` of them."""
    played, starters = rotation.steps_of(), set(rotation.starters)
    bench = sorted(
        (player_id for player_id in played if player_id not in starters), key=lambda p: (-played[p], p)
    )
    return tuple(bench[:RESERVES])


def fits(rotation: Rotation, starters: Sequence[int], in_uniform: Sequence[int]) -> bool:
    """Whether a rotation fits tonight, as the coverage check counts it: each of its starters who
    is in uniform starts."""
    return not (set(rotation.starters) & set(in_uniform)) - set(starters)


def weights_of(
    rotations: Sequence[Rotation],
    starters: Sequence[int],
    in_uniform: Sequence[int],
    half_life: float,
    starter_out: float,
    reserve_out: float,
) -> list[float]:
    """The weight of each of a team's rotations as a template for tonight, oldest first as they
    are handed in. The newest counts 1 before who played in it is looked at."""
    found = []
    for age, rotation in enumerate(reversed(rotations)):
        missing = len(set(rotation.starters) - set(starters))
        gone = len(set(_reserves(rotation)) - set(in_uniform))
        found.append(0.5 ** (age / half_life) * starter_out**missing * reserve_out**gone)
    return found[::-1]


def _under_the_coach(
    context: Context, team_id: int, rotations: Sequence[Rotation], weights: Sequence[float]
) -> list[float]:
    """The rotations' weights with those played before tonight's coach took over multiplied by the
    discount coach tenure (E9) gives, where the context has it."""
    tenure = context.of("E9")
    discount = next(
        (value.number for value in tenure if value.name == PREVIOUS_COACH and value.team_id is None), None
    )
    since = next((value.text for value in tenure if value.name == "since" and value.team_id == team_id), None)
    if discount is None or since is None or discount == 1.0:
        return list(weights)
    day = date.fromisoformat(since)
    return [
        weight * (discount if rotation.game_date < day else 1.0)
        for weight, rotation in zip(weights, rotations, strict=True)
    ]


class _Pairs:
    """How readily one player takes another's place: how often he has come on as the other left
    (B13), pulled toward how alike their positions are by ``k`` substitutions."""

    def __init__(
        self,
        came_on: Mapping[int, Mapping[int, float]],
        left: Mapping[int, float],
        positions: Mapping[int, Scores],
        k: float,
    ) -> None:
        self._came_on, self._left, self._positions, self._k = came_on, left, positions, k

    def alike(self, one: int, other: int) -> float:
        mine = self._positions.get(one, NO_POSITION.scores)
        his = self._positions.get(other, NO_POSITION.scores)
        return math.fsum(min(a, b) for a, b in zip(mine, his, strict=True))

    def takes(self, leaving: int, coming: int) -> float:
        """The share of the times ``leaving`` left the floor that ``coming`` came on, with the
        prior counted in."""
        left = self._left.get(leaving, 0.0)
        came = self._came_on.get(leaving, {}).get(coming, 0.0)
        return (
            (came + self._k * self.alike(leaving, coming)) / (left + self._k) if left + self._k > 0 else 0.0
        )


def seats_of(rotation: Rotation, takes: "_Pairs | None" = None) -> list[Seat]:
    """A rotation as five seats, each a run of spells that covers regulation: the player, the
    step he took the seat at and the step he left it at. At a step where several change, who
    takes whose seat is by ``takes``, the likeliest pair first, and by the order of their IDs
    without it."""
    fives = rotation.fives()
    seats: list[Seat] = [[[player_id, 0, STEPS]] for player_id in fives[0]]
    for step in range(1, STEPS):
        before, now = set(fives[step - 1]), set(fives[step])
        leaving, coming = sorted(before - now), sorted(now - before)
        pairs = sorted(
            ((off, on) for off in leaving for on in coming),
            key=lambda pair: (-(takes.takes(*pair) if takes else 0.0), pair),
        )
        done: set[int] = set()
        for off, on in pairs:
            if off in done or on in done:
                continue
            done |= {off, on}
            seat = next(seat for seat in seats if seat[-1][0] == off)
            seat[-1][2] = step
            seat.append([on, step, STEPS])
    return seats


def _steps(seats: Sequence[Seat]) -> dict[int, int]:
    played: dict[int, int] = {}
    for seat in seats:
        for player_id, start, stop in seat:
            played[player_id] = played.get(player_id, 0) + stop - start
    return played


def _renamed(seats: Sequence[Seat], names: Mapping[int, int]) -> None:
    for seat in seats:
        for spell in seat:
            spell[0] = names.get(spell[0], spell[0])


def _merged(seat: Seat) -> None:
    """Drop the spells of no length and join a player's spells that touch."""
    kept: Seat = []
    for spell in seat:
        if spell[2] <= spell[1]:
            continue
        if kept and kept[-1][0] == spell[0]:
            kept[-1][2] = spell[2]
        else:
            kept.append(spell)
    seat[:] = kept


def _opening(spell: Sequence[int]) -> bool:
    """Whether a spell is one of a half's opening stint: its player is on as the half opens."""
    return any(spell[1] <= step < spell[2] for step in _OPENINGS)


def _kept(seats: Sequence[Seat]) -> list[bool]:
    """The steps the fit leaves as they are: each half's opening stint, from the step it opens at
    to its first substitution, where the five it opens with all play tonight."""
    fives: list[set[int]] = [set() for _ in range(STEPS)]
    for seat in seats:
        for player_id, start, stop in seat:
            for step in range(start, stop):
                fives[step].add(player_id)
    kept = [False] * STEPS
    for opens in _OPENINGS:
        if any(player_id < 0 for player_id in fives[opens]):
            continue
        step = opens
        while step < opens + STEPS // 2 and fives[step] == fives[opens]:
            kept[step] = True
            step += 1
    return kept


def _together(seats: Sequence[Seat]) -> list[bool]:
    """The steps tonight's starting five are on the floor together, as late in the second and
    fourth quarters: none where one of them is a role nobody plays tonight."""
    fives: list[set[int]] = [set() for _ in range(STEPS)]
    for seat in seats:
        for player_id, start, stop in seat:
            for step in range(start, stop):
                fives[step].add(player_id)
    if any(player_id < 0 for player_id in fives[0]):
        return [False] * STEPS
    return [five == fives[0] for five in fives]


def _moved(
    seats: list[Seat],
    over: dict[int, int],
    floor: list[set[int]],
    kept: Sequence[bool],
    together: Sequence[bool],
) -> None:
    """Move the substitutions a step at a time, the widest gap first, until none has two players
    ``_APART`` steps apart or more. No step of a half's opening stint (``kept``) changes hands. A
    step the starting five play together (``together``) changes hands only where no other can,
    and then a substitution that ends a spell begun as a half opened, or is made as a half opens."""
    while True:
        best: tuple[bool, bool, int, int, int] | None = None
        move: tuple[Seat, int, bool] | None = None
        for seat in seats:
            for place in range(len(seat) - 1):
                first, second = seat[place], seat[place + 1]
                edge = first[2]
                gap = over[first[0]] - over[second[0]]
                elsewhere = first[1] not in _OPENINGS and edge not in _OPENINGS
                # The first is further over, and the second comes on a step sooner. Or the second
                # is, and the first stays a step longer. Neither can be in two seats at once.
                if gap >= _APART and second[0] not in floor[edge - 1] and not kept[edge - 1]:
                    found = (not together[edge - 1], elsewhere, gap, first[2] - first[1], -edge)
                elif -gap >= _APART and first[0] not in floor[edge] and not kept[edge]:
                    found = (not together[edge], elsewhere, -gap, second[2] - second[1], -edge)
                else:
                    continue
                if best is None or found > best:
                    best, move = found, (seat, place, gap > 0)
        if move is None:
            return
        seat, place, sooner = move
        first, second = seat[place], seat[place + 1]
        step = first[2] - 1 if sooner else first[2]
        gives, takes = (first, second) if sooner else (second, first)
        floor[step].discard(gives[0])
        floor[step].add(takes[0])
        over[gives[0]] -= 1
        over[takes[0]] += 1
        shift = -1 if sooner else 1
        first[2] += shift
        second[1] += shift
        _merged(seat)


def _carved(
    seats: list[Seat],
    over: dict[int, int],
    floor: list[set[int]],
    kept: Sequence[bool],
    giver: int,
    taker: int,
) -> bool:
    """Make a substitution where there is none to move: the taker comes on for the giver for part
    of one of the giver's spells, half the gap between them at most. It is the end of a spell
    that doesn't end the game, or else the start of one that doesn't start it, or else its
    middle, the giver's longest spell first and those on the floor as a half opens last, wherever
    the taker is off the floor throughout and no half's opening stint is cut. Whether one was
    made."""
    spells = sorted(
        ((seat, spell) for seat in seats for spell in seat if spell[0] == giver and spell[2] - spell[1] > 1),
        key=lambda found: (_opening(found[1]), -(found[1][2] - found[1][1]), found[1][1]),
    )
    length = (over[giver] - over[taker]) // 2
    while length >= 1:
        for seat, spell in spells:
            start, stop = spell[1], spell[2]
            if stop - start <= length:
                continue
            middle = start + (stop - start - length) // 2
            windows = [
                *([stop - length] if stop < STEPS else []),
                *([start] if start > 0 else []),
                middle,
            ]
            for first in windows:
                if any(kept[step] or taker in floor[step] for step in range(first, first + length)):
                    continue
                place = seat.index(spell)
                seat[place : place + 1] = [
                    [giver, start, first],
                    [taker, first, first + length],
                    [giver, first + length, stop],
                ]
                _merged(seat)
                for step in range(first, first + length):
                    floor[step].discard(giver)
                    floor[step].add(taker)
                over[giver] -= length
                over[taker] += length
                return True
        length //= 2
    return False


def _fitted(seats: list[Seat], budget: Mapping[int, int], kept: Sequence[bool]) -> None:
    """Lengthen and shorten the spells until each player is on the floor for his budget of steps,
    as near as can be, leaving the ``kept`` steps as they are and the starting five's stretches
    together as long as can be. A player with no budget is to play
    none. Where no substitution is left to move and two players are still apart, one is made
    between them."""
    played = _steps(seats)
    over = {
        player_id: played.get(player_id, 0) - budget.get(player_id, 0) for player_id in {*played, *budget}
    }
    floor: list[set[int]] = [set() for _ in range(STEPS)]
    for seat in seats:
        for player_id, start, stop in seat:
            for step in range(start, stop):
                floor[step].add(player_id)
    together = _together(seats)
    for _ in range(_CARVES):
        _moved(seats, over, floor, kept, together)
        givers = sorted(over, key=lambda p: (-over[p], p))
        takers = sorted(budget, key=lambda p: (over[p], p))
        made = next(
            (
                True
                for giver in givers
                for taker in takers
                if over[giver] - over[taker] >= _APART
                and giver != taker
                and _carved(seats, over, floor, kept, giver, taker)
            ),
            False,
        )
        if not made:
            return


def _free_end(spell: Sequence[int], kept: Sequence[bool]) -> int:
    """How many steps can be cut from the end of a spell: those after the last that is ``kept``,
    and never the whole of it."""
    free = 0
    while spell[2] - free - 1 > spell[1] and not kept[spell[2] - free - 1]:
        free += 1
    return free


def _given_a_spell(
    seats: list[Seat], player_id: int, budget: Mapping[int, int], pairs: _Pairs, kept: Sequence[bool]
) -> None:
    """Give a player who has no spell part of one: of the teammate he most readily comes on for,
    the longest spell that is neither on the floor as a half opens nor ends the game, from its
    end. Where every spell of that teammate is one or the other, the end of his longest all the
    same, short of a half's opening stint (``kept``)."""
    played = _steps(seats)
    donors = sorted(
        (other for other in played if other in budget),
        key=lambda other: (-pairs.takes(other, player_id) * max(played[other] - budget[other], 1), other),
    )
    for donor in donors:
        spells = [
            (seat, spell)
            for seat in seats
            for spell in seat
            if spell[0] == donor and _free_end(spell, kept) > 0
        ]
        if not spells:
            continue
        seat, spell = max(
            spells,
            key=lambda found: (
                not _opening(found[1]),
                found[1][2] < STEPS,
                found[1][2] - found[1][1],
                -found[1][1],
            ),
        )
        length = min(max(budget[player_id], 1), (spell[2] - spell[1]) // 2, _free_end(spell, kept))
        stop = spell[2]
        spell[2] = stop - length
        seat.insert(seat.index(spell) + 1, [player_id, stop - length, stop])
        return


def _filled(fives: list[list[int]], budget: Mapping[int, int]) -> None:
    """Give every step that a player nobody replaced still holds to the teammate furthest under
    his budget who is off the floor."""
    over = {player_id: -steps for player_id, steps in budget.items()}
    for five in fives:
        for player_id in five:
            if player_id in over:
                over[player_id] += 1
    for five in fives:
        for seat, player_id in enumerate(five):
            if player_id in budget:
                continue
            bench = sorted((other for other in budget if other not in five), key=lambda p: (over[p], p))
            if not bench:
                raise RotationError(
                    "A team has nobody off the floor to take a step that nobody was left to play."
                )
            five[seat] = bench[0]
            over[bench[0]] += 1


def edited(
    rotation: Rotation,
    starters: Sequence[int],
    budget: Mapping[int, int],
    pairs: _Pairs,
) -> list[list[int]]:
    """A rotation edited for tonight: the five on the floor at each step, each player on for his
    budget of steps as near as its substitutions allow. ``budget`` has the players who play
    tonight and nobody else, the starters among them, and adds up to five players for every step.
    """
    seats = seats_of(rotation, pairs)
    played = _steps(seats)
    # Who holds each role of the template: the player himself while he plays tonight.
    holder: dict[int, int | None] = {role: role if role in budget else None for role in played}
    spare = [player_id for player_id in budget if player_id not in played]
    open_starts = [role for role in rotation.starters if role not in starters]
    for incoming in sorted(
        (player_id for player_id in starters if player_id not in rotation.starters), key=lambda p: -budget[p]
    ):
        role = max(open_starts, key=lambda one: (pairs.alike(one, incoming), -one))
        open_starts.remove(role)
        benched = holder[role]
        holder[role] = incoming
        if incoming in played:
            holder[incoming] = benched
        else:
            spare.remove(incoming)
            if benched is not None:
                spare.append(benched)
    # A role nobody holds goes to a player with none, the readiest and nearest in minutes first.
    empty = [role for role, held in holder.items() if held is None]
    matches = sorted(
        ((role, player_id) for role in empty for player_id in spare),
        key=lambda pair: (
            -pairs.takes(*pair) * (1 - abs(played[pair[0]] - budget[pair[1]]) / STEPS),
            pair,
        ),
    )
    for role, player_id in matches:
        if holder[role] is None and player_id in spare:
            holder[role] = player_id
            spare.remove(player_id)
    # A role still empty is played by nobody: its holder is a number no player has.
    names = {role: held if held is not None else -role for role, held in holder.items()}
    # Two roles can't swap through one another's names, so each takes a name of its own first.
    _renamed(seats, {role: -(10**9) - place for place, role in enumerate(names)})
    _renamed(seats, {-(10**9) - place: name for place, name in enumerate(names.values())})
    for seat in seats:
        _merged(seat)
    kept = _kept(seats)
    for player_id in sorted(spare, key=lambda p: -budget[p]):
        _given_a_spell(seats, player_id, budget, pairs, kept)
    _fitted(seats, budget, kept)
    fives: list[list[int]] = [[] for _ in range(STEPS)]
    for seat in seats:
        for player_id, start, stop in seat:
            for step in range(start, stop):
                fives[step].append(player_id)
    _filled(fives, budget)
    return fives


def _budget(
    night: Night, scale: float, generator: np.random.Generator, garbage: GarbageTime = NO_GARBAGE_TIME
) -> dict[int, int]:
    """One night's budget of steps for each player who plays: the starters and whoever enters by
    his chance, each given his minutes and a draw from his spread, scaled to regulation with each
    held to his ceiling, and rounded to whole steps that add up to five players for every step.
    The minutes and the chances are for a game still to be won: stage 1's, with what garbage
    time has done to each player's nights taken out."""
    dressed = sorted(night.minutes)
    enters = generator.random(len(dressed))
    swings = np.clip(generator.standard_normal(len(dressed)), -_WIDEST, _WIDEST)
    playing = [
        player_id
        for player_id, draw in zip(dressed, enters, strict=True)
        if player_id in night.starters
        or (
            draw < night.chances[player_id] * garbage.entering.get(player_id, 1.0)
            and night.minutes[player_id] > 0
        )
    ]
    ceilings = [max(night.ceilings[player_id], LEAST_MINUTES) for player_id in playing]
    usual = {
        player_id: night.minutes[player_id] + garbage.minutes.get(player_id, 0.0) for player_id in playing
    }
    drawn = [
        min(max(usual[player_id] + scale * night.spreads[player_id] * float(swing), LEAST_MINUTES), ceiling)
        for player_id, swing, ceiling in zip(
            playing, (swings[dressed.index(player_id)] for player_id in playing), ceilings, strict=True
        )
    ]
    total = float(ON_THE_FLOOR * REGULATION_MINUTES)
    by = scale_to(drawn, ceilings, [1.0] * len(playing), total)
    if by is None:
        # Everyone at his ceiling falls short of the game: the ceilings give way, in proportion.
        minutes = [one * total / math.fsum(drawn) for one in drawn]
    else:
        minutes = [min(one * by, ceiling) for one, ceiling in zip(drawn, ceilings, strict=True)]
    exact = [min(one * STEPS_A_MINUTE, float(STEPS)) for one in minutes]
    # Everyone who plays has a step, and the rest are rounded by the largest remainder, so the
    # budgets always add up to five players for every step.
    steps = [max(int(one), 1) for one in exact]
    short = ON_THE_FLOOR * STEPS - sum(steps)
    for place in sorted(range(len(steps)), key=lambda at: (steps[at] - exact[at], playing[at])):
        if short <= 0:
            break
        if steps[place] < STEPS:
            steps[place] += 1
            short -= 1
    # A step given to one who would have had none is taken from whoever was rounded up the most.
    for place in sorted(range(len(steps)), key=lambda at: (exact[at] - steps[at], playing[at])):
        if short >= 0:
            break
        if steps[place] > 1:
            steps[place] -= 1
            short += 1
    return dict(zip(playing, steps, strict=True))


def _number(numbers: Mapping[str, float | None], name: str, without: float) -> float:
    """One of the model's numbers as the context has it, or what stands in where it has none."""
    found = numbers.get(name)
    return without if found is None else found


def _positions(context: Context) -> dict[int, Scores]:
    """Each player's position scores, where the context has all of them."""
    scores: dict[int, dict[str, float]] = {}
    for value in context.of("P3"):
        if value.player_id is not None and value.number is not None and value.name in POSITIONS:
            scores.setdefault(value.player_id, {})[value.name] = value.number
    return {
        player_id: tuple(mine[name] for name in POSITIONS)
        for player_id, mine in scores.items()
        if len(mine) == len(POSITIONS)
    }


def _stream(context: Context, team_id: int, dressed: Sequence[int]) -> np.random.Generator:
    """A stream of draws of its own for one team's templates in one game with one set of players
    in uniform: the same templates every time they are asked for."""
    named = f"{context.game.game_id}:{team_id}:{','.join(map(str, dressed))}"
    return np.random.default_rng(int.from_bytes(hashlib.sha256(named.encode("ascii")).digest()[:8], "big"))


def pairs_for(context: Context, team_id: int) -> _Pairs:
    """How readily each of a team's players takes another's place, as tonight's context has it:
    the substitution pairs (B13), pulled toward how alike two players' positions are. With no
    library it is the positions alone."""
    library = context.table("B13", Rotations)
    number = {value.name: value.number for value in context.of("B13") if value.player_id is None}
    return _Pairs(
        library.came_on.get(team_id, {}) if library is not None else {},
        library.left.get(team_id, {}) if library is not None else {},
        _positions(context),
        _number(number, PAIR_K, 0.0 if library is not None else 1.0),
    )


@dataclass(frozen=True)
class Choices:
    """What a team's templates for one set of players in uniform are made from, before any is
    edited: tonight's night, the rotations kept, heaviest first, with their weights, which add up
    to 1, and what each edit reads. ``template_of`` makes one template from it."""

    team_id: int
    player_ids: tuple[int, ...]
    night: Night
    rotations: tuple[Rotation, ...]
    weights: np.ndarray
    pairs: _Pairs
    scale: float
    garbage: GarbageTime


def choices_for(
    context: Context,
    team_id: int,
    player_ids: Sequence[int],
    in_uniform: Sequence[bool],
    *,
    most: int = TEMPLATES,
    borrowed: Sequence[Rotation] | None = None,
) -> Choices:
    """Steps 1 to 3 of a team's templates for one set of players in uniform: tonight's minutes,
    garbage time out and the rotations chosen and weighed. ``in_uniform`` says which of
    ``player_ids``, in their order, and ``borrowed`` is as ``templates_for`` has it. Nothing is
    edited yet, so asking costs little beside stage 1's night, which is kept for the context.

    Raises RotationError as ``templates_for`` does.
    """
    playing = {int(player_id): bool(is_in) for player_id, is_in in zip(player_ids, in_uniform, strict=True)}
    night = tonight(context, team_id, playing)
    library = context.table("B13", Rotations)
    played = library.by_team.get(team_id, ()) if library is not None else ()
    if not played and borrowed:
        played = tuple(borrowed)
    if not played:
        raise RotationError(f"The context has no rotation of team {team_id} to start tonight's from.")
    rotations = context.once(("neutral rotations", team_id), lambda: neutral(played))
    number = {value.name: value.number for value in context.of("B13") if value.player_id is None}
    weights = weights_of(
        rotations,
        night.starters,
        sorted(night.minutes),
        _number(number, TEMPLATE_HALF_LIFE, float(TEMPLATES)),
        _number(number, STARTER_OUT, 1.0),
        _number(number, RESERVE_OUT, 1.0),
    )
    weights = _under_the_coach(context, team_id, rotations, weights)
    order = sorted(range(len(rotations)), key=lambda place: (-weights[place], -place))[:most]
    half_life = _number(number, TEMPLATE_HALF_LIFE, float(TEMPLATES))
    kept = np.array([weights[place] for place in order], dtype=float)
    return Choices(
        team_id,
        tuple(int(player_id) for player_id in player_ids),
        night,
        tuple(rotations[place] for place in order),
        kept / kept.sum(),
        pairs_for(context, team_id),
        _number(number, SPREAD_SCALE, 1.0),
        context.once(("garbage time", team_id), lambda: garbage_time(played, rotations, half_life)),
    )


def template_of(choices: Choices, at: int, generator: np.random.Generator) -> tuple[np.ndarray, np.ndarray]:
    """Steps 4 to 6 for one of the rotations chosen, the ``at``-th: a night's budget drawn from
    ``generator``, and the rotation edited and fitted to it. Gives the template, by step and seat,
    each the place of a player in the choices' ``player_ids``, and its budget in steps by place."""
    place_of = {player_id: place for place, player_id in enumerate(choices.player_ids)}
    budget = _budget(choices.night, choices.scale, generator, choices.garbage)
    steps = np.zeros(len(place_of), dtype=np.int64)
    for player_id, count in budget.items():
        steps[place_of[player_id]] = count
    fives = np.array(
        [
            [place_of[player_id] for player_id in five]
            for five in edited(choices.rotations[at], choices.night.starters, budget, choices.pairs)
        ],
        dtype=np.int64,
    ).reshape(STEPS, ON_THE_FLOOR)
    return fives, steps


def templates_for(
    context: Context,
    team_id: int,
    player_ids: Sequence[int],
    in_uniform: Sequence[bool],
    generator: np.random.Generator | None = None,
    *,
    most: int = TEMPLATES,
    borrowed: Sequence[Rotation] | None = None,
) -> Templates:
    """A team's templates for tonight with some of its players in uniform: ``in_uniform`` says
    which of ``player_ids``, in their order, and the fives name each player by his place in them.
    It is ``choices_for`` and then ``template_of`` for each rotation chosen, in turn.

    Each template's night is drawn from ``generator``. Without one the draws are from a stream
    named by the game, the team and who is in uniform, so the same question has the same answer.

    ``borrowed`` are rotations to start from where the context has none of the team's own, as in a
    coach's first game: another team's, say. Each is edited as the team's own would be, so every
    spell in it passes to one of tonight's players. A team with rotations of its own never reads
    them.

    Raises RotationError where fewer than five are in uniform, or the context has no rotation of
    the team's to start from and none was borrowed.
    """
    choices = choices_for(context, team_id, player_ids, in_uniform, most=most, borrowed=borrowed)
    stream = generator if generator is not None else _stream(context, team_id, sorted(choices.night.minutes))
    made = [template_of(choices, at, stream) for at in range(len(choices.rotations))]
    return Templates(
        choices.player_ids,
        np.stack([fives for fives, _ in made]),
        choices.weights,
        tuple(rotation.game_id for rotation in choices.rotations),
        np.stack([steps for _, steps in made]),
    )


def on_the_floor(templates: Templates) -> np.ndarray:
    """The chance that each player is on the floor at each step, over a team's templates by their
    weights: by place and step."""
    chance = np.zeros((len(templates.player_ids), STEPS))
    for fives, weight in zip(templates.fives, templates.weights, strict=True):
        np.add.at(chance, (fives, np.arange(STEPS)[:, None]), weight)
    return chance
