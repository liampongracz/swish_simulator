"""The rates a simulated chance is drawn from.

The design is in the Possession model tab, under "The draws", and the Simulator tab's step S2: "The
loop, with real rotations replayed and every player at league rates." What was chosen here is in
docs/decisions/2026-12-11-the-loop-at-league-rates.md.

The simulator fits nothing. ``LeagueRates`` is what the league does in one chance, as plain numbers:
the parameter set of step S2. ``Rates`` is the same laid out as the loop reads it, with a place for
every player of the two teams, so that a later step gives a player his own rates by filling his
place and changes nothing in the loop. At step S2 every place holds the league's.

**A chance, in the order it is drawn** (the Possession model tab's ten draws):

1. How long it takes: one of the league's lengths, times the scale below.
2. Who ends it: one of the five on offense, by their usage strengths, or nobody: a turnover charged
   to the team, or the ball lost with nothing charged (a jump ball lost, the offense's own foul with
   no turnover, a heave credited to the team).
3. Whether he turns it over, and how: stolen, his own foul, or another dead ball.
4. Otherwise whether he is fouled with no shot and sent to the line, as in the penalty. Stage 2
   plays the league's average rate of these, and stage 3 the penalty itself.
5. Otherwise he shoots: the zone, whether he is fouled on it, and whether it goes in. A fouled
   attempt goes in at its own lower rate, and one that misses is no field goal attempt.
6. An assist on a make, by the shot's zone. A block on a clean miss, by its zone.
7. The free throws: two or three for a foul on a miss, one after a make, and what the trip of
   draw 4 gave.
8. The rebound of a clean miss or of a missed last free throw: the offense's or the defense's, a
   player's or the team's, or none where the ball went dead.
9. Fouls by the defense that didn't end the chance, and a technical foul's free throw.

**The scale on the lengths.** A simulated period is chances laid end to end until one is still
running at the horn, and that last one counts for nothing. The league's own lengths laid that way
don't fill a period with as many chances as the league's periods hold, since the chance the horn
cuts is longer on average than the stretch the league's periods end with. So every length is
multiplied by one number, worked out here once, with which the count expected in twelve minutes is
the league's. It is the same kind of number as the scale the reconciliation step sets for each team.
"""

import json
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field, fields
from functools import lru_cache
from typing import Any

import numpy as np

from swish.simulator.errors import SimulatorError

# The five shot zones, in the order of ref.codes.
ZONES = ("restricted_area", "paint", "midrange", "corner_three", "above_break_three")
# What a make from each is worth.
ZONE_VALUES = (2, 2, 2, 3, 3)
VALUES = (2, 3)
# What a rebound is drawn for: a clean miss from each zone, and a missed last free throw.
REBOUND_CASES = (*ZONES, "free_throw")
FREE_THROW_CASE = len(ZONES)
# How a rebound falls out, in the order the loop draws it.
OFFENSIVE, DEFENSIVE, TEAM_OFFENSIVE, TEAM_DEFENSIVE, DEAD_KEPT, DEAD_LOST = range(6)
REBOUND_OUTCOMES = (
    "offensive", "defensive", "team_offensive", "team_defensive", "dead_kept", "dead_lost",
)  # fmt: skip
# The most free throws a foul away from a shot gives.
MOST_TRIP_SHOTS = 3
# How a chance starts, as ref.codes has them, in the order the loop numbers them.
START_TYPES = (
    "period_start", "made_shot", "defensive_rebound", "live_turnover", "dead_ball", "offensive_rebound",
)  # fmt: skip
# Chance lengths are counted in tenths of a second, as the play-by-play counts time.
TENTHS = 10
QUARTER_SECONDS = 720
# The scale on the lengths is looked for between these. Outside them the lengths and the count of
# chances don't belong to the same league, and the run stops.
SCALES = (0.8, 1.25)


def _as_tuples(value: Any) -> Any:
    """A value read from JSON with every list a tuple again, as the rates hold them."""
    return tuple(_as_tuples(one) for one in value) if isinstance(value, list) else value


def _share(name: str, number: float) -> None:
    if not 0.0 <= number <= 1.0:
        raise SimulatorError(f"The league's {name} is {number}. A share is between 0 and 1.")


def _shares(name: str, numbers: Sequence[float], length: int, *, whole: bool = False) -> None:
    if len(numbers) != length:
        raise SimulatorError(f"The league's {name} has {len(numbers)} numbers and needs {length}.")
    for number in numbers:
        _share(name, number)
    if whole and abs(sum(numbers) - 1.0) > 1e-6:
        raise SimulatorError(f"The league's {name} are shares of a whole and sum to {sum(numbers)}.")


@dataclass(frozen=True)
class LeagueRates:
    """What the league does in one chance. Every share is of what the line before it left.

    ``lengths`` is the share of chances that take each number of tenths of a second, from none up.
    ``chances_per_quarter`` is how many chances, both teams', a twelve-minute period holds, without
    the one the horn cuts. ``leftover`` is the share of periods that end with a chance unfinished:
    the rest end on a play at the horn.
    """

    lengths: tuple[float, ...]
    chances_per_quarter: float
    leftover: float
    # Of all chances: a turnover charged to the team, and the ball lost with nothing charged.
    team_turnover: float
    lost: float
    # Of the chances a player ends: a turnover. Of his turnovers: a steal. Of his dead-ball
    # turnovers: his own foul.
    turnover: float
    live: float
    offensive_foul: float
    # Of the chances a player ends without a turnover: free throws for a foul that wasn't on a shot.
    # Of those trips: one, two and three free throws, and the offense keeping the ball after them.
    trip: float
    trip_shots: tuple[float, ...]
    trip_keeps: float
    # Of his attempts, the fouled ones counted in: each zone. By zone: fouled on the attempt, a
    # clean attempt made, a make assisted, a clean miss blocked.
    zones: tuple[float, ...]
    shooting_foul: tuple[float, ...]
    make: tuple[float, ...]
    assisted: tuple[float, ...]
    blocked: tuple[float, ...]
    # A fouled attempt made, by what it is worth: a two, a three.
    make_fouled: tuple[float, ...]
    free_throw: float
    # For each of ``REBOUND_CASES``, the share of misses that fall each of ``REBOUND_OUTCOMES``.
    rebounds: tuple[tuple[float, ...], ...]
    # For each chance: fouls by the defense that don't end it, and technical free throws, with the
    # share of those made.
    other_fouls: float
    technicals: float
    technical_made: float
    # By how a chance starts, in the order of ``START_TYPES``: the share of its chances that take
    # each number of tenths, as ``lengths`` has them. A chance after a defensive rebound or a steal
    # is far shorter than one after a make, which ties a game's pace to its misses. Empty where they
    # weren't counted, and every chance is drawn from ``lengths``.
    lengths_by_start: tuple[tuple[float, ...], ...] = ()
    # Both of the chances that began with a shot clock or more left in their period, for a loop that
    # draws the others apart, as stage 3's end of a period does: those are shorter, and drawn from
    # ``lengths`` as well they would be in twice. Empty where they weren't counted.
    early_lengths: tuple[float, ...] = ()
    early_lengths_by_start: tuple[tuple[float, ...], ...] = ()
    # What these were counted from, in words, for the run record.
    source: str = field(default="", compare=False)

    def __post_init__(self) -> None:
        if not self.lengths or min(self.lengths) < 0 or abs(sum(self.lengths) - 1.0) > 1e-6:
            raise SimulatorError("The league's chance lengths are shares of a whole, one for each tenth.")
        if len(self.lengths) < 2 or self.lengths[0] >= 1.0:
            raise SimulatorError("Every chance of the league takes no time, so no period would ever end.")
        for by_start in (self.lengths_by_start, self.early_lengths_by_start):
            if by_start and (
                len(by_start) != len(START_TYPES)
                or any(len(one) != len(self.lengths) for one in by_start)
                or any(min(one) < 0 or abs(sum(one) - 1.0) > 1e-6 for one in by_start)
            ):
                raise SimulatorError(
                    "The league's chance lengths by how a chance starts are shares of a whole, one for each "
                    f"tenth, for each of {', '.join(START_TYPES)}."
                )
        if bool(self.early_lengths) != bool(self.early_lengths_by_start) or (
            self.early_lengths
            and (
                len(self.early_lengths) != len(self.lengths)
                or min(self.early_lengths) < 0
                or abs(sum(self.early_lengths) - 1.0) > 1e-6
                or self.early_lengths[0] >= 1.0
            )
        ):
            raise SimulatorError(
                "The lengths of the chances that began before a period's last shot clock are shares of a "
                "whole, one for each tenth, with the same by how a chance starts."
            )
        if self.chances_per_quarter <= 0:
            raise SimulatorError(f"A period of the league holds {self.chances_per_quarter} chances.")
        for name in (
            "leftover", "team_turnover", "lost", "turnover", "live", "offensive_foul", "trip",
            "trip_keeps", "free_throw", "other_fouls", "technicals", "technical_made",
        ):  # fmt: skip
            _share(name, getattr(self, name))
        if self.team_turnover + self.lost >= 1.0:
            raise SimulatorError("No chance of the league is ended by a player.")
        _shares("trip_shots", self.trip_shots, MOST_TRIP_SHOTS, whole=True)
        _shares("zones", self.zones, len(ZONES), whole=True)
        for name in ("shooting_foul", "make", "assisted", "blocked"):
            _shares(name, getattr(self, name), len(ZONES))
        _shares("make_fouled", self.make_fouled, len(VALUES))
        if len(self.rebounds) != len(REBOUND_CASES):
            raise SimulatorError(f"The league's rebounds need a line for each of {REBOUND_CASES}.")
        for case, shares in zip(REBOUND_CASES, self.rebounds, strict=True):
            _shares(f"rebounds after a {case}", shares, len(REBOUND_OUTCOMES), whole=True)

    @property
    def mean_length(self) -> float:
        """The league's average chance, in seconds."""
        return float(np.arange(len(self.lengths)) @ np.asarray(self.lengths)) / TENTHS

    def written(self) -> str:
        """The rates as the text of a file, which ``read`` gives back number for number."""
        return json.dumps(asdict(self), indent=1, sort_keys=True) + "\n"

    @classmethod
    def read(cls, text: str) -> "LeagueRates":
        """The rates a file's text holds, checked as counted ones are.

        Raises SimulatorError for a text that isn't a set of rates, or was written before one of them
        was counted.
        """
        try:
            whole = json.loads(text)
            if missing := {one.name for one in fields(cls)} - set(whole):
                raise ValueError(f"it has no {', '.join(sorted(missing))}")
            return cls(**{name: _as_tuples(value) for name, value in whole.items()})
        except (ValueError, TypeError, AttributeError) as error:
            raise SimulatorError(f"The text doesn't hold the league's rates: {error}") from error


def chances_by(lengths: Sequence[float] | np.ndarray, seconds: float) -> np.ndarray:
    """How many chances are expected to have ended by each tenth of a second up to ``seconds``,
    when chances of the lengths given are laid end to end from zero. ``lengths`` is the share of
    chances that take each number of tenths."""
    share = np.asarray(lengths, dtype=float)
    reach = len(share) - 1
    ended = np.cumsum(share)
    steps = round(seconds * TENTHS)
    expected = np.zeros(steps + 1)
    # A chance of no time leaves the clock where it was, so it is counted out of every step.
    carried = 1.0 - share[0]
    for tenth in range(steps + 1):
        back = min(tenth, reach)
        earlier = float(share[1 : back + 1] @ expected[tenth - back : tenth][::-1]) if back else 0.0
        expected[tenth] = (float(ended[min(tenth, reach)]) + earlier) / carried
    return expected


@lru_cache(maxsize=8)
def length_scale(league: LeagueRates) -> float:
    """The number every chance length is multiplied by for a twelve-minute period to hold as many
    chances as the league's do. It is worked out once for a set of rates and remembered, since a
    season's replays ask for it game after game.

    Raises SimulatorError where no scale between ``SCALES`` does it.
    """
    low, high = SCALES
    expected = chances_by(league.lengths, QUARTER_SECONDS / low)
    # With the lengths scaled by s, a period holds what the unscaled ones hold in 720 / s seconds.
    reached = int(np.searchsorted(expected, league.chances_per_quarter, side="left"))
    if reached >= len(expected) or reached < QUARTER_SECONDS / high * TENTHS:
        raise SimulatorError(
            f"The league's chances take {league.mean_length:.2f} seconds on average and a period holds "
            f"{league.chances_per_quarter:.2f} of them. No scale from {low} to {high} on the lengths "
            "makes the two agree, so they weren't counted from the same games."
        )
    # Lengths are whole tenths, so the count moves in steps: the tenth whose count is nearest the
    # league's is taken. The period then ends half a tenth past it, so that no chance ends on the
    # horn itself, where the last digit of a sum would decide whether it counted.
    nearer = reached - 1 if reached and league.chances_per_quarter - expected[reached - 1] < (
        expected[reached] - league.chances_per_quarter
    ) else reached  # fmt: skip
    return QUARTER_SECONDS * TENTHS / (nearer + 0.5)


@dataclass(frozen=True)
class Rates:
    """The rates of one game, laid out as the loop reads them.

    An array with a place for each player is by team and place: the home team is team 0, the visitor
    team 1, and a player's place is his in ``Roster.player_ids``. A strength is what a player's
    share of a draw is made from: his strength over the total of the players on the floor.
    """

    league: LeagueRates
    # Chance lengths: the share of chances no longer than each tenth, and the scale on them, and the
    # same by how a chance starts, or None where the league's weren't counted that way.
    lengths_below: np.ndarray
    scale: float
    # Strengths, by team and place.
    usage: np.ndarray
    assisting: np.ndarray
    stealing: np.ndarray
    blocking: np.ndarray
    fouling: np.ndarray
    offensive_rebounding: np.ndarray
    defensive_rebounding: np.ndarray
    # Shares, by team and place: of the chances he ends, a turnover; of those left, a trip to the
    # line with no shot; his free throws made.
    turnover: np.ndarray
    trip: np.ndarray
    free_throw: np.ndarray
    # By team, place and zone: the share of his attempts no further down the list of zones than
    # each, fouled on the attempt, a clean attempt made and a make assisted.
    zones_below: np.ndarray
    shooting_foul: np.ndarray
    make: np.ndarray
    assisted: np.ndarray
    # By team, place and shot value: a fouled attempt made.
    make_fouled: np.ndarray
    # The league's, as arrays: a clean miss blocked by zone, the share of trips with no more than
    # each number of free throws, and for each rebound case the share no further down the outcomes.
    blocked: np.ndarray
    trip_shots_below: np.ndarray
    rebounds_below: np.ndarray
    lengths_below_by_start: np.ndarray | None = None


def at_league_rates(league: LeagueRates, places: int) -> Rates:
    """The rates of a game in which every player does what the league does: step S2's.

    ``places`` is how many places each team's players are given.
    """
    if places < 5:
        raise SimulatorError(f"A team needs five players on the floor, and {places} places were given.")
    shape = (2, places)

    def each(number: float) -> np.ndarray:
        return np.full(shape, number)

    def by_zone(numbers: Sequence[float] | np.ndarray) -> np.ndarray:
        return np.broadcast_to(np.asarray(numbers, dtype=float), (*shape, len(numbers))).copy()

    return Rates(
        league=league,
        lengths_below=np.cumsum(league.lengths),
        scale=length_scale(league),
        usage=each(1.0),
        assisting=each(1.0),
        stealing=each(1.0),
        blocking=each(1.0),
        fouling=each(1.0),
        offensive_rebounding=each(1.0),
        defensive_rebounding=each(1.0),
        turnover=each(league.turnover),
        trip=each(league.trip),
        free_throw=each(league.free_throw),
        zones_below=by_zone(np.cumsum(league.zones)),
        shooting_foul=by_zone(league.shooting_foul),
        make=by_zone(league.make),
        assisted=by_zone(league.assisted),
        make_fouled=by_zone(league.make_fouled),
        blocked=np.asarray(league.blocked, dtype=float),
        trip_shots_below=np.cumsum(league.trip_shots),
        rebounds_below=np.cumsum(np.asarray(league.rebounds, dtype=float), axis=1),
        lengths_below_by_start=(
            np.cumsum(np.asarray(league.lengths_by_start, dtype=float), axis=1)
            if league.lengths_by_start
            else None
        ),
    )


def _stand_in_lengths() -> tuple[float, ...]:
    """Lengths shaped like the league's: most chances take 8 to 20 seconds, a few take none."""
    tenths = np.arange(1, 360)
    seconds = tenths / TENTHS
    shape, each = 3.2, 4.0
    weights = seconds ** (shape - 1) * np.exp(-seconds / each)
    none = 0.02
    return (none, *(float(weight) for weight in weights / weights.sum() * (1 - none)))


def stand_in() -> LeagueRates:
    """Made-up rates of about the league's size, for the tests and the timing run. Nothing here was
    counted from a game: a real run counts its rates with ``swish.simulator.league``."""
    lengths = _stand_in_lengths()
    return LeagueRates(
        lengths=lengths,
        # What these lengths give by themselves, so that their scale is 1.
        chances_per_quarter=float(chances_by(lengths, QUARTER_SECONDS)[-1]),
        leftover=0.93,
        team_turnover=0.006,
        lost=0.003,
        turnover=0.118,
        live=0.57,
        offensive_foul=0.33,
        trip=0.036,
        trip_shots=(0.06, 0.93, 0.01),
        trip_keeps=0.05,
        zones=(0.29, 0.17, 0.11, 0.10, 0.33),
        shooting_foul=(0.17, 0.10, 0.04, 0.012, 0.018),
        make=(0.67, 0.44, 0.42, 0.39, 0.355),
        assisted=(0.55, 0.42, 0.40, 0.95, 0.80),
        blocked=(0.22, 0.10, 0.03, 0.01, 0.01),
        make_fouled=(0.27, 0.06),
        free_throw=0.78,
        rebounds=(
            (0.300, 0.560, 0.050, 0.060, 0.015, 0.015),
            (0.270, 0.600, 0.045, 0.055, 0.015, 0.015),
            (0.210, 0.670, 0.040, 0.050, 0.015, 0.015),
            (0.230, 0.650, 0.040, 0.050, 0.015, 0.015),
            (0.230, 0.650, 0.040, 0.050, 0.015, 0.015),
            (0.090, 0.800, 0.020, 0.060, 0.010, 0.020),
        ),
        other_fouls=0.075,
        technicals=0.006,
        technical_made=0.85,
        source="made-up numbers of about the league's size",
    )
