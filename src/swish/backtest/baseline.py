"""The baseline as projectors, so ``walk`` can score it like any other.

For each game they build the game's context through the reader the walk opened, at the walk's
cutoff, and give what the baseline makes of it.

- ``baseline``: the game's margin and total, from the team anchors moved for who is expected to
  play.
- ``score_steps``: the margin and total a step at a time: the team anchors alone, then with the
  roster adjustment.
- ``baseline_minutes``: each rostered player's minutes if he plays, scaled to the team's total. It
  starts from his full-strength minutes and the shifts for absent teammates, or, with
  ``full_strength`` off, from his recent minutes.
- ``recent_minutes``: each rostered player's recent minutes as the feature builder gives them (B1),
  which is what step 1.3a's minutes start from. Scoring the two side by side says what the scaling
  adds.
- ``minutes_steps``: the baseline's minutes built up a step at a time, each as a projector.
- ``first_games_back``, ``listed_players``, ``heavy_nights`` and ``lopsided_games``: markers of the
  players in their first five games back, playing through a listing, on second nights and in games
  expected to end far apart, which the minutes are also scored on.
"""

from collections.abc import Iterator, Sequence

from swish.backtest.walk import MARGIN, MINUTES, TOTAL, Projection, Projector
from swish.common import FeatureSettings, FeaturesSettings
from swish.features import Game, Registry, context_from, read_registry
from swish.features.availability import LISTING_MINUTES, RAMP_GAMES
from swish.features.game_context import EFFECTS
from swish.features.known import Known
from swish.features.minutes import (
    ENTER_BY_MARGIN,
    ENTER_BY_RANK,
    MARGIN_MINUTES,
    PROJECTED_ROLE,
    WORKLOAD_MINUTES,
)
from swish.features.team_strength import ROSTER_WEIGHT
from swish.models import player_minutes, team_scores

_RECENT, _STARTER, _SHIFTS, _POOL = "B1", "B2", "B4", "B5"
_RAMP, _LISTING, _WORKLOAD, _POSTED = "A3", "A1", "B10", "A5"
_IMPACT, _ROSTER = "I3", "I4"
# The features of step 1.6, in the order their effects are added, each with the word its step is
# shown by.
CONDITION_STEPS = (("G1", "rest"), ("G2", "travel"), ("G3", "altitude"))
# The switch in the registry for position in the prior of a shift.
_POSITION = "position_weight"
# A game is expected to end far apart where the baseline's margin is this many points or more.
LOPSIDED = 8.0


def baseline(registry: Registry) -> Projector:
    """The baseline under one registry: a projector that gives each game's margin and total."""

    def project(known: Known, games: Sequence[Game]) -> Iterator[Projection]:
        for game in games:
            scores = team_scores(context_from(known, registry, game.game_id))
            if scores is not None:
                yield Projection(game.game_id, MARGIN, scores.margin)
                yield Projection(game.game_id, TOTAL, scores.total)

    return project


def score_steps(features: FeaturesSettings) -> list[tuple[str, Projector]]:
    """The baseline's margin and total built up a step at a time, each with the words it is shown by.

    - The team anchors: each team's offense, defense and pace, and home court. It is the registry
      with player impact (I3) and the roster-adjusted rating (I4) dropped, and with no effect of
      rest, travel or altitude.
    - The roster adjustment: each team's rating moved for who is expected to play, which is step
      1.4.
    - The rest effect, the travel effect and the altitude effect: what each team comes into the
      game with (G1, G2, G3), added one at a time, which is step 1.6.

    The last step is the registry as it is, and is shown as the baseline. A step the registry
    doesn't use is left out, since it is then the same as the step before it. Where it uses none of
    them only the baseline is given.
    """
    entries = dict(features.features)

    def used(feature_id: str, switch: str) -> bool:
        entry = entries.get(feature_id)
        return entry is not None and entry.status != "dropped" and entry.tuned.get(switch, 0) != 0

    parts = [("roster adjustment", _ROSTER, ROSTER_WEIGHT)]
    parts += [(f"{name} effect", feature_id, EFFECTS) for feature_id, name in CONDITION_STEPS]
    added = [part for part in parts if used(part[1], part[2])]
    # The registry before each part: from the registry as it is, each part switched off in turn, the
    # last one first. The roster adjustment is switched off by dropping its two features.
    before = [entries]
    for _, feature_id, switch in reversed(added):
        entry = before[0][feature_id]
        if feature_id == _ROSTER:
            off = {
                one: before[0][one].model_copy(update={"status": "dropped"})
                for one in (_IMPACT, _ROSTER)
                if one in before[0]
            }
        else:
            off = {feature_id: entry.model_copy(update={"tuned": entry.tuned | {switch: 0.0}})}
        before.insert(0, before[0] | off)
    names = ["team anchors", *(name for name, _, _ in added)]
    names[-1] = "baseline"
    return [
        (name, baseline(read_registry(features.model_copy(update={"features": changed}))))
        for name, changed in zip(names, before, strict=True)
    ]


def games_with(registry: Registry, feature_id: str, state: str, least: float) -> Projector:
    """The games in which either team comes with ``least`` or more of one condition, each given 1 as
    its margin. It is a marker for scoring the margin and total on, not a margin."""

    def project(known: Known, games: Sequence[Game]) -> Iterator[Projection]:
        for game in games:
            values = context_from(known, registry, game.game_id).of(feature_id)
            if any(value.name == state and (value.number or 0.0) >= least for value in values):
                yield Projection(game.game_id, MARGIN, 1.0)

    return project


def baseline_minutes(registry: Registry, *, full_strength: bool = True) -> Projector:
    """The baseline's minutes under one registry: a projector that gives each rostered player's.
    With ``full_strength`` off it gives step 1.3a's: his recent minutes, scaled."""

    def project(known: Known, games: Sequence[Game]) -> Iterator[Projection]:
        for game in games:
            context = context_from(known, registry, game.game_id)
            for player in player_minutes(context, full_strength=full_strength):
                yield Projection(game.game_id, MINUTES, player.minutes, player.player_id)

    return project


def recent_minutes(registry: Registry) -> Projector:
    """Each rostered player's recent minutes, as they are before the baseline scales them."""

    def project(known: Known, games: Sequence[Game]) -> Iterator[Projection]:
        for game in games:
            for value in context_from(known, registry, game.game_id).of(_RECENT):
                if value.name == "minutes" and value.number is not None:
                    yield Projection(game.game_id, MINUTES, value.number, value.player_id)

    return project


def minutes_steps(features: FeaturesSettings, *, posted: bool = False) -> list[tuple[str, Projector]]:
    """The baseline's minutes built up a step at a time, each with the words it is shown by.

    - Recent minutes as they are.
    - Those scaled to the team's total under each player's ceiling, which is step 1.3a.
    - With the shifts: from full-strength minutes and the shifts for teammates who may sit, which
      is step 1.3b. It is the registry with position taken out of the prior of a shift, with no
      pool by position and none of step 1.3d's shares.
    - With position: position is in the prior of a shift. It is the first half of step 1.3c.
    - With the pool: a team's minutes by position are held to their usual range, the second half.
    - With the ramp, with listings and with workload: step 1.3d's shares of a player's minutes in his
      first games back (A3), through a listing (A1) and on a heavy night (B10), added one at a time.
    - With entry and with the five: step 1.3e's chance of entering for a player's rank tonight (B1),
      and a starter's ceiling for the five projected to start (B2).
    - With blowouts and with the margin: a deep reserve's chance of entering (B1) and each player's
      share of his minutes (B10), each by the chance that the game ends far apart.
    - With the lineup: what each team has posted (A5), which is the players its active list has in
      and out and the five it has confirmed. It is a step only with ``posted``, which is for the
      pre-tip run: every step before it is then without the posted lineup. Without ``posted`` every
      step has it, which says little at an earlier cutoff.

    The last step is the registry as it is, and is shown as the baseline. A step the registry
    doesn't use is left out, since it is then the same as the step after it. Scoring each step
    against the one before says what each adds.
    """
    registry = read_registry(features)
    entries = dict(features.features)

    def used(feature_id: str, switch: str | None) -> bool:
        entry = entries.get(feature_id)
        if entry is None or entry.status == "dropped":
            return False
        return switch is None or entry.tuned.get(switch, 0) != 0

    # The scaled minutes take each player's chance of playing, which the posted lineup replaces. So
    # where the lineup is a step of its own, they are worked out without it like every step before it.
    unposted = registry
    if posted and used(_POSTED, None):
        dropped = entries[_POSTED].model_copy(update={"status": "dropped"})
        unposted = read_registry(features.model_copy(update={"features": entries | {_POSTED: dropped}}))
    found = [
        ("recent minutes", recent_minutes(registry)),
        ("scaled minutes", baseline_minutes(unposted, full_strength=False)),
    ]

    # The parts added after the shifts, in the order they are added: the words a part is shown by,
    # its feature, and its switch in the feature's entry. With no switch the whole feature is the
    # part. Step 1.3d's three come first, then step 1.3e's two, then the margin's two.
    parts: list[tuple[str, str, str | None]] = [
        ("with the ramp", _RAMP, None),
        ("with listings", _LISTING, LISTING_MINUTES),
        ("with workload", _WORKLOAD, WORKLOAD_MINUTES),
        ("with entry", _RECENT, ENTER_BY_RANK),
        ("with the five", _STARTER, PROJECTED_ROLE),
        ("with blowouts", _RECENT, ENTER_BY_MARGIN),
        ("with the margin", _WORKLOAD, MARGIN_MINUTES),
    ]
    if posted:
        parts.append(("with the lineup", _POSTED, None))
    # A deep reserve's chance by the margin moves his chance by rank, so it needs that one in use.
    added = [
        part
        for part in parts
        if used(part[1], part[2]) and (part[2] != ENTER_BY_MARGIN or used(_RECENT, ENTER_BY_RANK))
    ]
    # The registry before each part: from the registry as it is, each part switched off in turn,
    # the last one first.
    before = [entries]
    for _, feature_id, switch in reversed(added):
        entry = before[0][feature_id]
        off = (
            entry.model_copy(update={"status": "dropped"})
            if switch is None
            else entry.model_copy(update={"tuned": entry.tuned | {switch: 0.0}})
        )
        before.insert(0, before[0] | {feature_id: off})
    shares_off = before[0]

    shifts, pool = shares_off.get(_SHIFTS), shares_off.get(_POOL)
    by_position = shifts is not None and shifts.status != "dropped" and shifts.tuned.get(_POSITION, 0) != 0
    pooled = pool is not None and pool.status != "dropped"
    unpooled = shares_off | (
        {_POOL: pool.model_copy(update={"status": "dropped"})} if pool is not None else {}
    )
    stages: list[tuple[str, dict[str, FeatureSettings]]] = []
    if by_position and shifts is not None:
        no_position = shifts.model_copy(update={"tuned": shifts.tuned | {_POSITION: 0.0}})
        stages.append(("with the shifts", unpooled | {_SHIFTS: no_position}))
    if pooled:
        stages.append(("with position" if by_position else "with the shifts", unpooled))
    last = "with the pool" if pooled else "with position" if by_position else "with the shifts"
    stages.append((last, shares_off))
    for (name, _, _), with_it in zip(added, before[1:], strict=True):
        stages.append((name, with_it))
    for name, changed in stages[:-1]:
        found.append(
            (name, baseline_minutes(read_registry(features.model_copy(update={"features": changed}))))
        )
    found.append(("the baseline", baseline_minutes(registry)))
    return found


def first_games_back(registry: Registry) -> Projector:
    """The players in their first five games back from an absence (A3), each given his game back. It
    is what the minutes are scored on for the ramp: the projection is a marker, not a number of
    minutes."""

    def project(known: Known, games: Sequence[Game]) -> Iterator[Projection]:
        for game in games:
            for value in context_from(known, registry, game.game_id).of(_RAMP):
                if value.name == "games_back" and value.number is not None and value.number <= RAMP_GAMES:
                    yield Projection(game.game_id, MINUTES, value.number, value.player_id)

    return project


def listed_players(registry: Registry) -> Projector:
    """The players on the two rosters given a share of their minutes for a listing (A1) and not in
    their first games back (A3), whose ramp is taken instead, each given 1. Like ``first_games_back``
    it marks the players the minutes are scored on for listings."""

    def project(known: Known, games: Sequence[Game]) -> Iterator[Projection]:
        for game in games:
            context = context_from(known, registry, game.game_id)
            back = {
                value.player_id
                for value in context.of(_RAMP)
                if value.name == "games_back" and value.number is not None and value.number <= RAMP_GAMES
            }
            for value in context.of(_LISTING):
                if value.name == "minutes_share" and value.number is not None and value.player_id not in back:
                    yield Projection(game.game_id, MINUTES, 1.0, value.player_id)

    return project


def heavy_nights(registry: Registry) -> Projector:
    """The players on the two rosters whose team is on the second night of a back-to-back (B10), each
    given 1. Like ``first_games_back`` it marks the players the minutes are scored on for workload."""

    def project(known: Known, games: Sequence[Game]) -> Iterator[Projection]:
        for game in games:
            context = context_from(known, registry, game.game_id)
            second = {
                value.team_id
                for value in context.of(_WORKLOAD)
                if value.name == "second_night" and value.number
            }
            for value in context.of(_WORKLOAD):
                if value.name == "minutes_7_days" and value.team_id in second:
                    yield Projection(game.game_id, MINUTES, 1.0, value.player_id)

    return project


def lopsided_games(registry: Registry, target: str = MINUTES) -> Projector:
    """The players on the two rosters of a game the baseline expects to end ``LOPSIDED`` points
    apart or more, each given the margin expected, either way. Like ``first_games_back`` it marks
    the players a target is scored on for the margin's part."""

    def project(known: Known, games: Sequence[Game]) -> Iterator[Projection]:
        for game in games:
            context = context_from(known, registry, game.game_id)
            scores = team_scores(context)
            if scores is None or abs(scores.margin) < LOPSIDED:
                continue
            for value in context.of(_RECENT):
                if value.name == "entered_share":
                    yield Projection(game.game_id, target, abs(scores.margin), value.player_id)

    return project
