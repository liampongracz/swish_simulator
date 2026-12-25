"""Scoring the draws of a chance: steps 2.2a to 2.2c and 2.4 of the possession model, on chances
held out.

The design is in the Possession model tab, under "Build steps and tests", and in the Backtest and
scoring tab: a draw is scored by log loss, the penalty for the chance given to what happened. Each
game's context is built from what was known at the run's cutoff, and the game's own chances are
then read and each draw of each chance is scored twice: with every player given the league's rates,
and with each player given his own. The first is the reference a model has to beat.

**The draws**, each over the chances it has something to say of:

1. ``WHO``: which of the five on offense ended the chance, or the team, over the chances ended by
   a field goal attempt, a trip to the line from a shooting foul or a turnover.
2. ``TURNOVER``: whether a chance a player ended was a turnover with a steal, one without, or
   neither.
3. ``ZONE``: which zone a field goal attempt came from.
4. ``FOUL``: whether a try, a field goal attempt or a fouled miss, drew a shooting foul. It is
   scored by what the shot was worth and not by its zone, as a fouled miss has a zone in some
   seasons only.
5. ``MAKE``: whether an attempt that drew no foul went in.
6. ``THROUGH``: whether a try that drew a shooting foul went in. A fouled three goes in at the
   league's rate for every player, so only the twos can tell the two versions apart.
7. ``FREE_THROW``: whether each free throw of those chances went in.
8. ``ASSIST``: whether a made field goal was assisted, and by which of the shooter's four teammates.
9. ``BLOCK``: whether a missed field goal was blocked, and by which of the five defenders.
10. ``REBOUND``: which of the ten on the floor got a missed field goal that was rebounded, or which
    team. A miss the period ended on has no rebound, and the rebound of a missed free throw is its
    own case, for a later step.

The first seven are drawn from ``swish.models.draws`` and the last three from
``swish.models.shares``, and a game is scored on each set where its context has the league's
numbers for it.

**The five on defense**, from ``swish.models.against``, are scored on six more:

- ``STEALER``: which of the five defenders stole the ball, on a turnover with a steal, and
  ``FOULER``: which was charged with a shooting foul. Each is scored as the ten above are: with
  every defender given the league's rates, so each of the five as likely as another, and with each
  given his own.
- ``TURNOVER_AGAINST`` and ``FOUL_AGAINST``: the turnover and the shooting foul again, with the
  five defenders' rates in. These aren't scored against the league. The reference is the
  player's own rate alone, which is what the defenders have to add to.
- ``ZONE_AGAINST``: the zone of a field goal attempt again, with the five's three-point
  deterrence and rim deterrence in, and ``MAKE_AGAINST``: whether a shot at the rim that drew no
  foul went in, with the five's rim accuracy allowed in. Each against the player's own alone.

The five on the floor are the five who were: this scores the rates with the rotation known, which
is the design's "actual rotation" run. Heaves and garbage time are left out, as the rates leave
them out.

Only the features the draws read are built, so a season takes minutes and not the hour a whole
context would.
"""

import math
from collections import defaultdict
from collections.abc import Callable, Hashable, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta
from typing import Any

import duckdb

from swish.backtest import queries
from swish.backtest.errors import BacktestError
from swish.backtest.scoring import PROBABILITY_FLOOR, Compared, compare_sums
from swish.backtest.walk import HOLDOUT_SEASON, REGULAR_SEASON, cutoff_of
from swish.common import FeaturesSettings
from swish.common.clock import EASTERN
from swish.features import Registry, context_from, read_registry
from swish.features.arithmetic import GARBAGE_TIME_MARGIN, GARBAGE_TIME_SECONDS_LEFT, REGULATION_SECONDS
from swish.features.known import Known
from swish.features.offense import RIM, ROLE_PRIOR
from swish.models import against, shares
from swish.models.against import Defense
from swish.models.draws import (
    VALUES,
    ZONES,
    Offense,
    fouled_on,
    free_throw,
    makes,
    makes_through,
    of_the_league,
    offense,
    turnover,
    value_of,
    who_ends,
    zones,
)
from swish.models.shares import BLOCK_ZONE_OF, DEFENSIVE, OFFENSIVE, Shares

WHO, TURNOVER, ZONE, MAKE = "who ends it", "turnover", "shot zone", "make or miss"
FOUL, THROUGH, FREE_THROW = "shooting foul", "through a foul", "free throw"
ASSIST, BLOCK, REBOUND = "assist", "block", "rebound"
DRAWS = (WHO, TURNOVER, ZONE, FOUL, MAKE, THROUGH, FREE_THROW, ASSIST, BLOCK, REBOUND)
# What is set against what happened beside the draws' own: each teammate's chance of the assist
# and each player's of the rebound.
PASSER, REBOUNDER = "the passer", "the rebounder"
# The six of the five on defense: who stole the ball and who was charged with the shooting foul,
# and the turnover, the shooting foul, the shot zone and the make at the rim with the five
# defenders in.
STEALER, FOULER = "who steals it", "who is charged"
TURNOVER_AGAINST, FOUL_AGAINST = "turnover against the five", "shooting foul against the five"
ZONE_AGAINST, MAKE_AGAINST = "shot zone against the five", "make at the rim against the five"
DEFENDED = (STEALER, FOULER, TURNOVER_AGAINST, FOUL_AGAINST, ZONE_AGAINST, MAKE_AGAINST)
# The four of them scored against the player's own rate alone, and not against the league's.
AGAINST = (TURNOVER_AGAINST, FOUL_AGAINST, ZONE_AGAINST, MAKE_AGAINST)
# What is set against what happened beside the shot zone's own score: whether an attempt was a
# three, and whether a two was at the rim.
THREES_AGAINST, RIM_AGAINST = "threes against the five", "the rim against the five"
# The features the draws read: those the first seven read between them, those the last three do,
# and those of the five on defense. No other is built.
RATE_FEATURES = ("C1", "C2", "C3", "C5", "C7", "C8")
SHARE_FEATURES = ("C4", "C9", "C10", "D3", "D6")
DEFENSE_FEATURES = ("D1", "D2", "D4", "D5", "D7")
FEATURES = (
    *("C1", "C2", "C3", "C4", "C5", "C7", "C8", "C9", "C10"),
    *("D1", "D2", "D3", "D4", "D5", "D6", "D7"),
)
# The features with a role prior to switch: docs/decisions/2026-12-11-the-role-prior-of-a-chance.md.
ROLE_PRIORS = ("C2", "C4", "C5", "C8", "C9", "C10", "D3", "D4", "D6", "D7")
# How much each rim protector after the strongest counts (F4), as `swish backtest rim-protection`
# scores it: 1 is the five's effects added up.
RESTS = (1.0, 0.75, 0.5, 0.25, 0.0)
# What a try was worth, in words, for the draws shown by it, and the one line of free throws.
WORTH = {2: "twos", 3: "threes"}
EVERY = "every one"
# The features behind each draw. A draw is scored only where the league's numbers of all of them
# are known, so they are built together.
READ_BY = {
    **{draw: SHARE_FEATURES if draw in (ASSIST, BLOCK, REBOUND) else RATE_FEATURES for draw in DRAWS},
    STEALER: DEFENSE_FEATURES,
    FOULER: DEFENSE_FEATURES,
    **dict.fromkeys(AGAINST, (*RATE_FEATURES, *DEFENSE_FEATURES)),
}
# The stage those features enter at.
STAGE = 2
# What a chance a player ended was, for the turnover draw.
WITH_A_STEAL, WITHOUT_ONE, NEITHER = "with a steal", "without one", "no turnover"
# The bands a player's chance of ending a chance is shown by: each from its number up to the next.
WHO_BANDS = (0.0, 0.10, 0.15, 0.20, 0.25, 0.30)
# The bands a teammate's chance of the assist and a player's of the rebound are shown by.
CREDIT_BANDS = (0.0, 0.05, 0.10, 0.15, 0.20, 0.30)
# The bands a five on defense is shown by: how often it steals the ball, or is charged with a
# shooting foul, as a multiple of what five average defenders do.
FIVE_BANDS = (0.0, 0.85, 0.95, 1.05, 1.15)
# The bands a five's effects on a draw are shown by, added up, in log odds: the edges between
# them.
EFFECT_BANDS = (-0.06, -0.02, 0.02, 0.06)
# Who a rebound went to, in words: a player of a side, or the side as a team.
REBOUNDS = {
    (OFFENSIVE, True): "a player on offense",
    (OFFENSIVE, False): "the offense as a team",
    (DEFENSIVE, True): "a player on defense",
    (DEFENSIVE, False): "the defense as a team",
}
# The chances' word for a rebound credited to a team is its side's with this before it.
_TEAM = "team_"
# A game's chances are read through the feature builder's reader, opened at this time on the day
# after, when the game's result is known.
_READ_AT = time(12)


def only(features: FeaturesSettings, keep: Sequence[str] = FEATURES) -> FeaturesSettings:
    """The registry's settings with only some features built: every other is marked dropped, which
    is how a registry says a feature isn't built. One it keeps is built even where the registry has
    dropped it, so that a dropped feature can still be scored.

    Raises BacktestError for a feature the registry doesn't have.
    """
    unknown = sorted(set(keep) - set(features.features))
    if unknown:
        raise BacktestError(f"The registry has no {', '.join(unknown)} to score the draws with.")
    kept = {
        feature_id: (
            (entry.model_copy(update={"status": "candidate"}) if entry.status == "dropped" else entry)
            if feature_id in keep
            else entry.model_copy(update={"status": "dropped"})
        )
        for feature_id, entry in features.features.items()
    }
    return features.model_copy(update={"features": kept})


def with_role_priors(features: FeaturesSettings, on: bool = True) -> FeaturesSettings:
    """The registry's settings with the role prior switched on, or off, in every feature of
    ``ROLE_PRIORS``: what a player with little behind him starts from, the players of his roles
    or the league."""
    changed = {
        feature_id: features.features[feature_id].model_copy(
            update={"tuned": features.features[feature_id].tuned | {ROLE_PRIOR: 1.0 if on else 0.0}}
        )
        for feature_id in ROLE_PRIORS
    }
    return features.model_copy(update={"features": features.features | changed})


def with_rest(rest: float) -> Callable[[Defense], Defense]:
    """What a five's rates become with each rim protector after the strongest counted ``rest`` times,
    at the rim and for the make there (F4)."""

    def changed(given: Defense) -> Defense:
        return replace(given, rim_rest=rest, rim_make_rest=rest)

    return changed


def registry_of(features: FeaturesSettings, keep: Sequence[str] = FEATURES) -> Registry:
    """The registry with only some features built, as ``only`` has it. The feature set it names is
    its own, and nothing built under it is saved.

    Raises BacktestError for a feature the registry doesn't have.
    """
    return read_registry(only(features, keep))


def _loss(chance: float) -> float:
    """The penalty for the chance given to what happened: minus its natural log, with the chance
    held off 0 and 1 as ``swish.backtest.scoring`` holds it."""
    return -math.log(min(max(chance, PROBABILITY_FLOOR), 1.0 - PROBABILITY_FLOOR))


@dataclass
class Draw:
    """One draw scored on the same rows under the players' rates and under the league's: each
    date's sum of losses, and how many rows they are."""

    players: defaultdict[date, float] = field(default_factory=lambda: defaultdict(float))
    league: defaultdict[date, float] = field(default_factory=lambda: defaultdict(float))
    rows: defaultdict[date, int] = field(default_factory=lambda: defaultdict(int))

    def add(self, day: date, players: float, league: float) -> None:
        """One row: the chance each version gave to what happened."""
        self.players[day] += _loss(players)
        self.league[day] += _loss(league)
        self.rows[day] += 1

    def add_losses(self, day: date, players: float, league: float, rows: int = 1) -> None:
        """Some rows whose penalties are already worked out: each version's, added up over them."""
        self.players[day] += players
        self.league[day] += league
        self.rows[day] += rows

    def join(self, other: "Draw") -> None:
        """Add the rows of ``other``, by their dates."""
        for mine, more in ((self.players, other.players), (self.league, other.league)):
            for day, loss in more.items():
                mine[day] += loss
        for day, rows in other.rows.items():
            self.rows[day] += rows

    def compared(self) -> Compared | None:
        """The players' rates against the league's, with the game dates resampled. None with no
        row."""
        return compare_sums(self.players, self.league, self.rows)


@dataclass
class Expected:
    """How often something was expected under each version and how often it happened, over some
    rows."""

    rows: int = 0
    players: float = 0.0
    league: float = 0.0
    happened: int = 0

    def add(self, players: float, league: float, happened: bool) -> None:
        self.rows += 1
        self.players += players
        self.league += league
        self.happened += happened


@dataclass
class Drawn:
    """What a walk of the draws gives.

    ``draws`` has each draw's scores. ``by`` has, for each draw, how often each thing was expected
    and how often it happened: for ``WHO`` by the band of the chance a player was given, for
    ``TURNOVER`` by its kind, for ``ZONE`` and ``MAKE`` by the zone, for ``FOUL`` and ``THROUGH``
    by what the try was worth, and for ``FREE_THROW`` in one line. For ``ASSIST`` it is whether a
    make was assisted, by the zone, for ``BLOCK`` whether a miss was blocked, by the block's zone,
    and for ``REBOUND`` who the rebound went to, as ``REBOUNDS`` words it. Under ``PASSER`` and
    ``REBOUNDER`` are each teammate's chance of the assist and each player's of the rebound, by
    the band of ``CREDIT_BANDS`` the chance given was in.

    ``games`` counts the games walked, ``without_rates`` those whose context had no league rate to
    draw from, ``without_shares`` those with no league share for the last three draws, and
    ``without_chances`` those with no chance loaded. ``unplaced`` counts the chances ended by a
    player who wasn't one of the five on the floor, as a free throw shooter sent on for the trip
    isn't, and ``short_handed`` those with other than five on the floor. Both are left out of
    ``WHO``. ``uncredited`` counts the assists, blocks and rebounds that couldn't be scored: the
    shooter or the player credited wasn't among the five of his side, or a side had other than
    five.

    For the five on defense, ``by`` has under ``STEALER`` and ``FOULER`` each defender's chance of
    being the one, by the band of ``WHO_BANDS`` it was in, and under ``TURNOVER_AGAINST`` and
    ``FOUL_AGAINST`` how often a steal and a shooting foul were expected, by the band of
    ``FIVE_BANDS`` the five defenders were in. For those two, ``league`` holds what the player's
    own rate alone gave and ``players`` what it gave with the five in. The same holds under
    ``THREES_AGAINST``, ``RIM_AGAINST`` and ``MAKE_AGAINST``: how often an attempt was expected to
    be a three, a two to be at the rim and a shot at the rim to go in, by the band of
    ``EFFECT_BANDS`` the five's effects, added up, were in. ``without_defense`` counts
    the games with no league rate for a defender, ``undefended`` the chances whose defense had
    other than five on the floor, which are left out of the four, and ``uncharged`` the steals and
    the shooting fouls credited to a player who wasn't among the five.
    """

    run: str
    draws: dict[str, Draw] = field(default_factory=lambda: {draw: Draw() for draw in (*DRAWS, *DEFENDED)})
    by: dict[str, defaultdict[str, Expected]] = field(
        default_factory=lambda: {
            draw: defaultdict(Expected)
            for draw in (*DRAWS, PASSER, REBOUNDER, *DEFENDED, THREES_AGAINST, RIM_AGAINST)
        }
    )
    games: int = 0
    dates: int = 0
    without_rates: int = 0
    without_shares: int = 0
    without_chances: int = 0
    unplaced: int = 0
    short_handed: int = 0
    uncredited: int = 0
    without_defense: int = 0
    undefended: int = 0
    uncharged: int = 0


def band_of(chance: float, bands: Sequence[float] = WHO_BANDS) -> str:
    """The band a chance falls in, in words: one of ``WHO_BANDS``, or of the bands given."""
    low = max(edge for edge in bands if edge <= chance)
    place = bands.index(low)
    if place == len(bands) - 1:
        return f"{low:.0%} or more"
    return f"{low:.0%} to {bands[place + 1]:.0%}"


def five_band(times: float) -> str:
    """The band of ``FIVE_BANDS`` a five on defense falls in, in words."""
    low = max(edge for edge in FIVE_BANDS if edge <= times)
    place = FIVE_BANDS.index(low)
    if place == 0:
        return f"under {FIVE_BANDS[1]:g} times"
    if place == len(FIVE_BANDS) - 1:
        return f"{low:g} times or more"
    return f"{low:g} to {FIVE_BANDS[place + 1]:g} times"


def effect_bands() -> tuple[str, ...]:
    """The bands of ``EFFECT_BANDS`` in words, from the five that lower a chance most."""
    far, near = EFFECT_BANDS[-1], EFFECT_BANDS[-2]
    return (
        f"lowered by {far:g} or more",
        f"lowered by {near:g} to {far:g}",
        f"within {near:g}",
        f"raised by {near:g} to {far:g}",
        f"raised by {far:g} or more",
    )


def effect_band(effect: float) -> str:
    """The band of ``EFFECT_BANDS`` a five's effects, added up, fall in, in words."""
    return effect_bands()[sum(effect >= edge for edge in EFFECT_BANDS)]


def score_chance(
    drawn: Drawn,
    day: date,
    rates: Offense,
    five: Sequence[int],
    player_id: int | None,
    end_type: str,
    turnover_type: str | None,
    zone: str | None,
    is_made: bool | None,
    is_shooting_foul: bool,
    in_transition: bool,
    shot_value: int | None = None,
    fta: int = 0,
    ftm: int = 0,
) -> None:
    """Score each draw one chance has something to say of, under the players' rates and under the
    league's."""
    league = of_the_league(rates)
    if len(five) != len(set(five)) or len(five) != 5:
        drawn.short_handed += 1
    elif player_id is not None and player_id not in five:
        drawn.unplaced += 1
    else:
        mine, usual = who_ends(rates, five), who_ends(league, five)
        drawn.draws[WHO].add(day, mine[player_id], usual[player_id])
        for on_floor in five:
            drawn.by[WHO][band_of(mine[on_floor])].add(mine[on_floor], usual[on_floor], on_floor == player_id)
    if player_id is None:
        return

    def score(draw: str, shown: str, chance: float, chance_usual: float, happened: bool) -> None:
        """One draw of two outcomes: the chance each version gave to the one that happened."""
        drawn.draws[draw].add(
            day, chance if happened else 1 - chance, chance_usual if happened else 1 - chance_usual
        )
        drawn.by[draw][shown].add(chance, chance_usual, happened)

    lost = {WITH_A_STEAL: turnover(rates, player_id)[0], WITHOUT_ONE: turnover(rates, player_id)[1]}
    lost_usual = {WITH_A_STEAL: turnover(league, player_id)[0], WITHOUT_ONE: turnover(league, player_id)[1]}
    lost[NEITHER], lost_usual[NEITHER] = (
        1 - lost[WITH_A_STEAL] - lost[WITHOUT_ONE],
        1 - lost_usual[WITH_A_STEAL] - lost_usual[WITHOUT_ONE],
    )
    what = NEITHER if end_type != "turnover" else WITH_A_STEAL if turnover_type == "live" else WITHOUT_ONE
    drawn.draws[TURNOVER].add(day, lost[what], lost_usual[what])
    for kind in (WITH_A_STEAL, WITHOUT_ONE):
        drawn.by[TURNOVER][kind].add(lost[kind], lost_usual[kind], kind == what)
    if end_type == "turnover":
        return
    for went_in in [True] * ftm + [False] * (fta - ftm):
        score(FREE_THROW, EVERY, free_throw(rates, player_id), free_throw(league, player_id), went_in)
    is_shot = end_type in ("made_fg", "missed_fg")
    if shot_value in VALUES:
        worth = WORTH[shot_value]
        score(
            FOUL,
            worth,
            fouled_on(rates, player_id, shot_value),
            fouled_on(league, player_id, shot_value),
            is_shooting_foul,
        )
        if is_shooting_foul:
            through = makes_through(rates, player_id, shot_value)
            score(THROUGH, worth, through, makes_through(league, player_id, shot_value), is_shot)
    if not is_shot or zone not in ZONES:
        return
    mix = zones(rates, player_id, in_transition=in_transition)
    mix_usual = zones(league, player_id, in_transition=in_transition)
    place = ZONES.index(zone)
    drawn.draws[ZONE].add(day, mix[place], mix_usual[place])
    for at, other in enumerate(ZONES):
        drawn.by[ZONE][other].add(mix[at], mix_usual[at], other == zone)
    if not is_shooting_foul:
        score(MAKE, zone, makes(rates, player_id, zone), makes(league, player_id, zone), bool(is_made))


def _is_a_five(five: Sequence[int]) -> bool:
    return len(five) == 5 and len(set(five)) == 5


def score_credits(
    drawn: Drawn,
    day: date,
    given: Shares,
    five: Sequence[int],
    defense: Sequence[int],
    player_id: int | None,
    end_type: str,
    zone: str | None,
    assist_player_id: int | None = None,
    block_player_id: int | None = None,
    rebound_type: str | None = None,
    rebound_player_id: int | None = None,
) -> None:
    """Score who was credited beside the shooter of one field goal attempt, under the players'
    shares and under the league's: the assist of a make, and the block and the rebound of a miss."""
    if player_id is None or zone not in ZONES or end_type not in ("made_fg", "missed_fg"):
        return
    league = shares.of_the_league(given)
    if end_type == "made_fg":
        teammates = [one for one in five if one != player_id]
        if not _is_a_five(five) or len(teammates) != 4 or assist_player_id not in (None, *teammates):
            drawn.uncredited += 1
            return
        mine = shares.assist(given, player_id, teammates, zone)
        usual = shares.assist(league, player_id, teammates, zone)
        drawn.draws[ASSIST].add(day, mine[assist_player_id], usual[assist_player_id])
        drawn.by[ASSIST][zone].add(1 - mine[None], 1 - usual[None], assist_player_id is not None)
        for teammate in teammates:
            band = band_of(mine[teammate], CREDIT_BANDS)
            drawn.by[PASSER][band].add(mine[teammate], usual[teammate], teammate == assist_player_id)
        return
    if not _is_a_five(defense) or block_player_id not in (None, *defense):
        drawn.uncredited += 1
    else:
        mine, usual = shares.block(given, defense, zone), shares.block(league, defense, zone)
        drawn.draws[BLOCK].add(day, mine[block_player_id], usual[block_player_id])
        drawn.by[BLOCK][BLOCK_ZONE_OF[zone]].add(1 - mine[None], 1 - usual[None], block_player_id is not None)
    if rebound_type is None:
        return
    side = rebound_type.removeprefix(_TEAM)
    by_a_player = not rebound_type.startswith(_TEAM)
    got = (side, rebound_player_id if by_a_player else None)
    among = shares.rebound(given, five, defense) if _is_a_five(five) and _is_a_five(defense) else {}
    if got not in among:
        drawn.uncredited += 1
        return
    even = shares.rebound(league, five, defense)
    drawn.draws[REBOUND].add(day, among[got], even[got])
    for kind, words in REBOUNDS.items():
        which = [who for who in among if (who[0], who[1] is not None) == kind]
        drawn.by[REBOUND][words].add(
            sum(among[who] for who in which),
            sum(even[who] for who in which),
            (side, by_a_player) == kind,
        )
    for who, chance in among.items():
        if who[1] is not None:
            drawn.by[REBOUNDER][band_of(chance, CREDIT_BANDS)].add(chance, even[who], who == got)


def _score_defender(
    drawn: Drawn, day: date, draw: str, mine: dict[int, float], usual: dict[int, float], credited: int
) -> None:
    """Score which of the five defenders was credited, under their own rates and the league's."""
    if credited not in mine:
        drawn.uncharged += 1
        return
    drawn.draws[draw].add(day, mine[credited], usual[credited])
    for defender, chance in mine.items():
        drawn.by[draw][band_of(chance)].add(chance, usual[defender], defender == credited)


def score_defense(
    drawn: Drawn,
    day: date,
    rates: Offense | None,
    given: Defense,
    defenders: Sequence[int],
    player_id: int | None,
    end_type: str,
    turnover_type: str | None,
    zone: str | None,
    is_made: bool | None,
    is_shooting_foul: bool,
    in_transition: bool,
    shot_value: int | None = None,
    steal_player_id: int | None = None,
    foul_player_id: int | None = None,
) -> None:
    """Score the five on defense on one chance: who stole the ball and who was charged, under the
    defenders' own rates and under the league's, and, where the context has the offense's rates,
    the turnover, the shooting foul, the shot zone and the make at the rim with the five in
    against the player's own alone."""
    if player_id is None:
        return
    if not _is_a_five(defenders):
        drawn.undefended += 1
        return
    usual = against.of_the_league(given)
    lost = end_type == "turnover"
    stolen = lost and turnover_type == "live"
    if stolen and steal_player_id is not None:
        mine, even = against.stealer(given, defenders), against.stealer(usual, defenders)
        _score_defender(drawn, day, STEALER, mine, even, steal_player_id)
    if not lost and is_shooting_foul and foul_player_id is not None:
        mine, even = against.fouler(given, defenders), against.fouler(usual, defenders)
        _score_defender(drawn, day, FOULER, mine, even, foul_player_id)
    if rates is None:
        return
    alone = turnover(rates, player_id)
    moved = against.turnover(rates, given, player_id, defenders)
    place = 2 if not lost else 0 if stolen else 1
    drawn.draws[TURNOVER_AGAINST].add(day, (*moved, 1 - sum(moved))[place], (*alone, 1 - sum(alone))[place])
    band = five_band(against.steals_against(given, defenders))
    drawn.by[TURNOVER_AGAINST][band].add(moved[0], alone[0], stolen)
    if lost:
        return
    if shot_value in VALUES:
        plain = fouled_on(rates, player_id, shot_value)
        fouls = against.fouled_on(rates, given, player_id, shot_value, defenders)
        drawn.draws[FOUL_AGAINST].add(
            day, fouls if is_shooting_foul else 1 - fouls, plain if is_shooting_foul else 1 - plain
        )
        band = five_band(against.fouls_against(given, defenders))
        drawn.by[FOUL_AGAINST][band].add(fouls, plain, is_shooting_foul)
    if end_type not in ("made_fg", "missed_fg") or zone not in ZONES:
        return
    mix = zones(rates, player_id, in_transition=in_transition)
    against_them = against.zones(rates, given, player_id, defenders, in_transition=in_transition)
    at = ZONES.index(zone)
    drawn.draws[ZONE_AGAINST].add(day, against_them[at], mix[at])
    threes = [place for place, other in enumerate(ZONES) if value_of(other) == 3]
    rim = ZONES.index(RIM)
    band = effect_band(against.three_point_deterrence(given, defenders))
    drawn.by[THREES_AGAINST][band].add(
        sum(against_them[place] for place in threes), sum(mix[place] for place in threes), at in threes
    )
    if at not in threes:
        twos, twos_alone = (
            1 - sum(against_them[place] for place in threes),
            1 - sum(mix[place] for place in threes),
        )
        band = effect_band(against.rim_deterrence(given, defenders))
        drawn.by[RIM_AGAINST][band].add(
            against_them[rim] / twos if twos > 0 else 0.0,
            mix[rim] / twos_alone if twos_alone > 0 else 0.0,
            at == rim,
        )
    if at == rim and not is_shooting_foul:
        own = makes(rates, player_id, zone)
        with_them = against.makes(rates, given, player_id, zone, defenders)
        drawn.draws[MAKE_AGAINST].add(
            day, with_them if is_made else 1 - with_them, own if is_made else 1 - own
        )
        band = effect_band(against.rim_accuracy_allowed(given, defenders))
        drawn.by[MAKE_AGAINST][band].add(with_them, own, bool(is_made))


def walk_draws_each(
    db: duckdb.DuckDBPyConnection,
    first: date,
    last: date,
    run: str,
    registries: Sequence[Registry],
    *,
    season_types: Sequence[str] = REGULAR_SEASON,
    holdout: bool = False,
    defenses: Sequence[Callable[[Defense], Defense]] = (),
) -> list[Drawn]:
    """Score the draws on every chance of the finished games from ``first`` to ``last``, date by
    date, each game from its context at the run's cutoff, once under each registry. With
    ``defenses``, under one registry, only the five on defense are scored, once with the
    defenders' rates changed by each of them.

    ``db`` is a connection from ``swish.db.read_copy``. Each registry is one from ``registry_of``,
    or any that builds the features the draws read. The registries share one reader, so what
    doesn't depend on a feature's numbers is read once for all of them. A date's chances are read
    only once its contexts are built, through the feature builder's reader opened the day after.

    Raises BacktestError if the dates reach into the holdout season without ``holdout``.
    """
    by_date: defaultdict[date, defaultdict[datetime, list[str]]] = defaultdict(lambda: defaultdict(list))
    for game_date, game_id, tip_at, season in db.execute(
        queries.GAMES_TO_WALK, [first, last, list(season_types)]
    ).fetchall():
        if season == HOLDOUT_SEASON and not holdout:
            raise BacktestError(
                f"{first} to {last} reaches into {season}-{(season + 1) % 100:02d}, the season held back. "
                "It is scored once, when a stage is finished, and never to tune or to choose."
            )
        if tip_at is not None:
            by_date[game_date][cutoff_of(run, game_date, tip_at)].append(game_id)

    if defenses and len(registries) != 1:
        raise BacktestError("The five on defense are changed under one registry, not several.")
    every = [Drawn(run) for _ in (defenses or registries)]
    fits: dict[Hashable, Any] = {}
    garbage_time = (GARBAGE_TIME_MARGIN, REGULATION_SECONDS - GARBAGE_TIME_SECONDS_LEFT)
    for game_date in sorted(by_date):
        rates: list[dict[str, tuple[Offense | None, Shares | None, Defense | None]]] = [
            {} for _ in registries
        ]
        for cutoff, game_ids in sorted(by_date[game_date].items()):
            with Known(db, cutoff, fits) as known:
                for game_id in game_ids:
                    for under, registry in zip(rates, registries, strict=True):
                        context = context_from(known, registry, game_id, stage=STAGE)
                        under[game_id] = (
                            offense(context),
                            shares.shares(context),
                            against.defense(context),
                        )
        # Only now is the date's truth read.
        games = sorted(game_id for game_ids in by_date[game_date].values() for game_id in game_ids)
        after = datetime.combine(game_date + timedelta(days=1), _READ_AT, tzinfo=EASTERN)
        with Known(db, after) as known:
            played = known.rows(queries.CHANCES_PLAYED, [games, *garbage_time])
        seen = {game_id for game_id, *_ in played}
        credits = queries.CHANCE_COLUMNS + queries.CREDIT_COLUMNS
        if defenses:
            [under] = rates
            for drawn, changed in zip(every, defenses, strict=True):
                for game_id, _, defense, *chance in played:
                    mine, _, defended = under[game_id]
                    if defended is not None:
                        score_defense(
                            drawn, game_date, mine, changed(defended), defense, *chance[:8], *chance[credits:]
                        )
        else:
            for drawn, under in zip(every, rates, strict=True):
                for game_id, five, defense, *chance in played:
                    mine, given, defended = under[game_id]
                    if mine is not None:
                        score_chance(drawn, game_date, mine, five, *chance[: queries.CHANCE_COLUMNS])
                    if given is not None:
                        player_id, end_type, _, zone = chance[:4]
                        credited = chance[queries.CHANCE_COLUMNS : credits]
                        score_credits(
                            drawn, game_date, given, five, defense, player_id, end_type, zone, *credited
                        )
                    if defended is not None:
                        score_defense(
                            drawn, game_date, mine, defended, defense, *chance[:8], *chance[credits:]
                        )
        for drawn, under in zip(every, rates * len(every) if defenses else rates, strict=True):
            drawn.games += len(games)
            drawn.dates += 1
            drawn.without_rates += sum(mine is None for mine, _, _ in under.values())
            drawn.without_shares += sum(given is None for _, given, _ in under.values())
            drawn.without_defense += sum(defended is None for _, _, defended in under.values())
            drawn.without_chances += len(set(games) - seen)
    return every


def walk_draws(
    db: duckdb.DuckDBPyConnection,
    first: date,
    last: date,
    run: str,
    registry: Registry,
    *,
    season_types: Sequence[str] = REGULAR_SEASON,
    holdout: bool = False,
) -> Drawn:
    """Score the draws under one registry, as ``walk_draws_each`` does under each of several."""
    [drawn] = walk_draws_each(db, first, last, run, [registry], season_types=season_types, holdout=holdout)
    return drawn
