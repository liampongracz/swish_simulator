"""Late-game tactics: fouling on purpose, milking the clock and two-for-ones. Step 3.3 of the possession
model.

The design is in the Possession model tab, and in the Features tab, row E7. What the feature gives is
in docs/decisions/2026-12-15-late-game-tactics.md, and how it is used here in
docs/decisions/2026-12-22-the-penalty-and-the-late-game.md.

Each of the three is a league table and a ratio for each of tonight's teams, its coach's habit. Each
function takes many chances at once, with ``side`` the place in ``team_ids`` of the team whose habit
it is:

- ``on_purpose``: the chance that the defense fouls on purpose as a chance begins, in the last two
  minutes of the fourth quarter or an overtime, by the margin of the team with the ball and the
  seconds left. It is the league's share for the spot times the defending team's ratio.
  ``seconds_to_foul`` draws when that foul comes, and ``again`` is the chance that a defense whose
  foul gave no free throws fouls once more.
- ``more_fouls``: what is added to the log odds of a foul not on a shot in the other chances of the same
  spots. A defense that chases the ball first fouls on purpose too, later in the chance, and there
  such fouls are far more frequent than in the rest of a period.
- ``pace``: what the length of a first chance is multiplied by. In the last five minutes of the same
  periods it goes by the same margin, longer for a team that leads and shorter for one that trails,
  and the team with the ball adds its own ratio while it leads, which is what a coach chooses. Before
  then it is the league's for the quarter: teams slow down as the fourth begins.
- ``goes_for_two``: the chance that a possession which begins with 28 to 48 seconds left in one of the
  first three quarters ends its first chance with 26 or more left, so that the other team can't hold
  the ball to the horn. ``aimed`` moves the number a chance's length is drawn by, so that this share
  of chances is over by then and the others aren't.

``coach_weight`` is how much of a team's own ratios is used, E7's number. On the seasons they were
scored over they told the simulator nothing the league's tables didn't, so it is 0.

Garbage time is the game state's (H1), whose pace and makes take the place of all of this. The tables
stop at the margins of the design's rule for it, and the caller leaves out a game whose benches are
both in.
"""

from collections.abc import Sequence
from dataclasses import dataclass, replace

import numpy as np

from swish.features import Context
from swish.features.late_game import (
    COACH_WEIGHT,
    EARLY_QUARTERS,
    FOULS,
    MILK,
    SHOT_CLOCK,
    TWO_FOR_ONE,
    TWO_FOR_ONE_TO,
)
from swish.features.late_game import LateGame as LateGameTable

__all__ = [
    "LateGame",
    "again",
    "aimed",
    "goes_for_two",
    "late_game_of",
    "may_go_for_two",
    "more_fouls",
    "of_the_league",
    "on_purpose",
    "pace",
    "seconds_to_foul",
]

# No chance is surer than this to be fouled on purpose, or to go for two.
_SUREST = 0.98


@dataclass(frozen=True)
class LateGame:
    """``LateGame`` of the features laid out as the draws read it, for the two teams of ``team_ids``.
    ``fouled`` and ``later`` are by band of margins and band of the seconds left, ``foul_after`` and
    ``again`` by the second alone, ``pace`` by band of ``pace_margins``, ``fourth_pace`` by band of
    ``fourth_margins``, ``quarter_pace`` by quarter and ``two_for_one`` by band of the seconds left.
    ``fouls``, ``milk`` and ``twos`` are each team's ratios, in the order of ``team_ids``."""

    team_ids: tuple[int, ...]
    foul_seconds: float
    quick_seconds: float
    foul_margins: np.ndarray
    foul_left: np.ndarray
    fouled: np.ndarray
    foul_after: np.ndarray
    again: np.ndarray
    later: np.ndarray
    late_seconds: float
    pace_margins: np.ndarray
    pace: np.ndarray
    fourth_margins: np.ndarray
    fourth_pace: np.ndarray
    quarter_pace: np.ndarray
    two_for_one_left: np.ndarray
    taken_left: float
    two_for_one: np.ndarray
    fouls: np.ndarray
    milk: np.ndarray
    twos: np.ndarray


def late_game_of(
    context: Context, team_ids: Sequence[int], coach_weight: float | None = None
) -> LateGame | None:
    """What a context has of its teams' late game. None where it has none: one built for an earlier
    stage, or for a game before the league has played a late one. ``coach_weight`` is how much of the
    teams' own ratios is used, the context's where it isn't given."""
    table = context.table("E7", LateGameTable)
    if table is None:
        return None
    ratios = {
        (value.name, value.team_id): value.number
        for value in context.of("E7")
        if value.team_id is not None and value.number is not None
    }

    weight = context.number("E7", COACH_WEIGHT) if coach_weight is None else coach_weight
    weight = 1.0 if weight is None else weight

    def ratio(kind: str) -> np.ndarray:
        his = np.array([ratios.get((f"{kind}_ratio", team), 1.0) for team in team_ids])
        found: np.ndarray = 1 + weight * (his - 1)
        return found

    return LateGame(
        tuple(team_ids),
        table.foul_seconds,
        table.quick_seconds,
        np.array(table.foul_margins),
        np.array(table.foul_left),
        np.array(table.fouled),
        np.array(table.foul_after),
        np.array(table.again),
        np.array(table.later),
        table.late_seconds,
        np.array(table.pace_margins),
        np.array(table.pace),
        np.array(table.fourth_margins),
        np.array(table.fourth_pace),
        np.array(table.quarter_pace),
        np.array(table.two_for_one_left),
        table.taken_left,
        np.array(table.two_for_one),
        ratio(FOULS),
        ratio(MILK),
        ratio(TWO_FOR_ONE),
    )


def of_the_league(given: LateGame) -> LateGame:
    """The same with two average coaches, which is what a team's ratios are scored against."""
    one = np.ones(len(given.team_ids))
    return replace(given, fouls=one, milk=one, twos=one)


def _band(numbers: np.ndarray, edges: np.ndarray) -> np.ndarray:
    """Which band each number is in, by where the bands begin."""
    found: np.ndarray = np.clip(np.searchsorted(edges, numbers, side="right") - 1, 0, len(edges) - 1)
    return found


def _margin(margins: np.ndarray, bands: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Which band of margins each is in, and whether it is in one."""
    within = (margins[:, None] >= bands[None, :, 0]) & (margins[:, None] <= bands[None, :, 1])
    return within.argmax(axis=1), within.any(axis=1)


def on_purpose(given: LateGame, side: np.ndarray, margin: np.ndarray, left: np.ndarray) -> np.ndarray:
    """The chance that each chance of the fourth quarter or an overtime is fouled on purpose. ``side``
    is the team on defense, ``margin`` how far ahead the team with the ball is and ``left`` the
    seconds left as the chance begins. 0 where no team fouls on purpose."""
    band, there = _margin(margin, given.foul_margins)
    share = given.fouled[band, _band(left, given.foul_left)] * given.fouls[side]
    found: np.ndarray = np.where(there & (left <= given.foul_seconds), np.clip(share, 0.0, _SUREST), 0.0)
    return found


def seconds_to_foul(given: LateGame, left: np.ndarray, drawn: np.ndarray) -> np.ndarray:
    """How many seconds after its start each chance fouled on purpose is fouled, by a number drawn
    evenly from 0 to 1: the league's average for the seconds left, most of them sooner, none later
    than a foul on purpose is counted, and none after the horn."""
    average = given.foul_after[_band(left, given.foul_left)]
    average = np.clip(average, 1e-3, given.quick_seconds)
    found: np.ndarray = np.minimum(given.quick_seconds * drawn ** (given.quick_seconds / average - 1), left)
    return found


def again(given: LateGame, left: np.ndarray) -> np.ndarray:
    """The chance that a defense that has just fouled on purpose with a foul to give does so again, with
    ``left`` seconds left."""
    found: np.ndarray = np.clip(given.again[_band(left, given.foul_left)], 0.0, _SUREST)
    return found


def more_fouls(
    given: LateGame, margin: np.ndarray, left: np.ndarray, usual: float
) -> tuple[np.ndarray, np.ndarray]:
    """What is added to the log odds that a chance of the fourth quarter or an overtime which wasn't
    fouled on purpose has a foul not on a shot, over the league's ``usual`` share, and whether the
    chance is in a spot where that is so. In every other spot it is the penalty's to say
    (``swish.models.penalty``)."""
    band, there = _margin(margin, given.foul_margins)
    there = there & (left <= given.foul_seconds)
    if not 0 < usual < 1:
        return np.zeros(len(margin)), there
    share = np.clip(given.later[band, _band(left, given.foul_left)], 1e-3, _SUREST)
    moved = np.log(share / (1 - share)) - np.log(usual / (1 - usual))
    return np.where(there, moved, 0.0), there


def pace(
    given: LateGame, period: int | np.ndarray, side: np.ndarray, margin: np.ndarray, left: np.ndarray
) -> np.ndarray:
    """What the length of each first chance of ``period`` is multiplied by. ``side`` is the team with the
    ball. 1 within the last shot clock, and in the last five minutes at a margin of garbage time."""
    band, there = _margin(margin, given.pace_margins)
    late = np.where(there, given.pace[band] * np.where(margin > 0, given.milk[side], 1.0), 1.0)
    # Before then the bands at either end have every wider margin too.
    widest = given.fourth_margins
    band, _ = _margin(np.clip(margin, widest[0, 0], widest[-1, 1]), widest)
    fourth = np.where(left <= given.late_seconds, late, given.fourth_pace[band])
    early = given.quarter_pace[np.minimum(period, EARLY_QUARTERS[-1]) - 1]
    times = np.where(np.greater(period, EARLY_QUARTERS[-1]), fourth, early)
    found: np.ndarray = np.where(left > SHOT_CLOCK, times, 1.0)
    return found


def may_go_for_two(given: LateGame, left: np.ndarray) -> np.ndarray:
    """Whether each possession of the first three quarters begins with the seconds left for one."""
    found: np.ndarray = (left >= given.two_for_one_left[0]) & (left < TWO_FOR_ONE_TO)
    return found


def goes_for_two(given: LateGame, side: np.ndarray, left: np.ndarray) -> np.ndarray:
    """The chance that a possession of the first three quarters goes for two, by the team with the
    ball and the seconds left, for those ``may_go_for_two`` marks."""
    share = given.two_for_one[_band(left, given.two_for_one_left)] * given.twos[side]
    found: np.ndarray = np.clip(share, 1 - _SUREST, _SUREST)
    return found


def aimed(drawn: np.ndarray, within: np.ndarray, share: np.ndarray) -> np.ndarray:
    """The numbers between 0 and 1 that lengths are drawn by, moved so that a ``share`` of them fall
    where ``within`` of them did, and the rest beyond. Each side keeps its order and its shape, so a
    chance that goes for two is as long as one that would have been over in time anyway. Where every
    length is on one side there is nothing to move."""
    went = drawn < share
    inside = within * drawn / np.where(share > 0, share, 1.0)
    beyond = within + (1 - within) * (drawn - share) / np.where(share < 1, 1 - share, 1.0)
    found: np.ndarray = np.where((within <= 0) | (within >= 1), drawn, np.where(went, inside, beyond))
    return found
