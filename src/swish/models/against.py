"""The five on defense, from each defender's own rates and effects: step 2.4 of the possession
model.

The design is in the Possession model tab, under "The draws", "How an adjustment is fitted" and
"Lineup effects". The draws of ``swish.models.draws`` start from the player with the ball alone.
This module puts in what the five defenders on the floor do to four of them, and says which of the
five did it:

- ``turnover``: whether a chance a player ends is a turnover with a steal, and without one, with
  the five defenders' steal rates (D4) in.
- ``fouled`` and ``fouled_on``: whether his try draws a shooting foul, with the shooting fouls the
  five commit (D7) in.
- ``stealer``: which of the five stole the ball, and ``fouler``: which was charged with the
  shooting foul. A defender's chance is his own rate over the five's sum.
- ``zones``: which zone his field goal attempt comes from, with the five's three-point deterrence
  (D5) and rim deterrence (D1) in, and ``tries`` the same for a try, the fouled misses put back.
- ``makes``: whether his attempt goes in where it draws no foul, with the five's rim accuracy
  allowed (D2) in for a shot at the rim.

**How the five move a chance.** ``steals_against`` is the five's steal rates summed, over five
times the league's rate: 1.2 for a five that steals a fifth more often than five average
defenders. The odds of the offense's player losing the ball to a steal are multiplied by that
number raised to the feature's ``lineup_weight``, so a weight of 0 leaves the player's own chance
as it was and a weight of 1 moves it by the whole ratio. A turnover without a steal keeps its
share of what is left. ``fouls_against`` and the shooting foul work the same way.

**How the five move where a shot comes from.** A defender's effect on a draw is in log odds
against an average defender, and the five's add up. Their sum, times the feature's
``lineup_weight``, is added to the log odds of the shooter's own chance: first that his attempt is
a three (D5), then that a two is at the rim (D1), which is the order the effects were fitted in.
At the rim (D1 and D2) the five's protection has diminishing returns, rim protection (F4):
``protection`` counts the strongest protector in full and each other one by the feature's
``rest_weight``, and a defender who lets more through in full.
The two kinds of three keep their shares of his threes, and the paint and midrange theirs of his
twos away from the rim. A shot at the rim that draws no foul goes in with his own accuracy moved
the same way (D2). Nothing is moved for accuracy elsewhere: what defenders do to it is mostly
noise.

With every defender given the league's rates the ratio is 1, every effect is 0, the chances are
those of ``swish.models.draws``, and each of the five is as likely as another to be credited. A
context built without D1, D2 or D5 has no effect for it, and the draw it would move is left alone.

``defense`` reads the rates of a context once. A defender the context says nothing of, or says
nothing of for one rate, has the league's for it, and ``of_the_league`` gives every defender the
league's.
"""

import math
from collections.abc import Sequence
from dataclasses import dataclass, replace

from swish.features import Context
from swish.features.defenders import REST_WEIGHT
from swish.features.offense import RIM, ZONES
from swish.features.shares import LINEUP_WEIGHT
from swish.models import draws
from swish.models.draws import Offense, value_of

__all__ = [
    "Defender",
    "Defense",
    "defense",
    "fouled",
    "fouled_on",
    "fouler",
    "fouls_against",
    "makes",
    "of_the_league",
    "protection",
    "rim_accuracy_allowed",
    "rim_deterrence",
    "stealer",
    "steals_against",
    "three_point_deterrence",
    "tries",
    "turnover",
    "zones",
]


@dataclass(frozen=True)
class Defender:
    """One defender's own rates while he is on the floor: his steals for each chance the opponents
    end, and the shooting fouls he is charged with for each of their tries. After them are his
    effects in log odds against an average defender, 0 where the context has none: on an
    opponent's two being at the rim (D1), on a shot at the rim going in (D2), and on an attempt
    being a three (D5)."""

    steals: float
    fouls: float
    rim_deterrence: float = 0.0
    rim_accuracy: float = 0.0
    three_deterrence: float = 0.0


@dataclass(frozen=True)
class Defense:
    """What a context says of the defenders: each rostered player's rates, the league's for a
    player it says nothing of, and how much of a five's rates against the league's moves the
    chance of a steal and of a shooting foul. After them is how much of a five's effects, added
    up, moves the chance that a two is at the rim, that a shot at the rim goes in, and that an
    attempt is a three: 0 where the context has no such effect. Last is how much each rim
    protector after the strongest counts, for the rim and for the make there (F4): 1, the effects
    added up, where the context has no such number."""

    players: dict[int, Defender]
    league: Defender
    steal_weight: float
    foul_weight: float
    rim_weight: float = 0.0
    rim_make_weight: float = 0.0
    three_weight: float = 0.0
    rim_rest: float = 1.0
    rim_make_rest: float = 1.0

    def of(self, player_id: int) -> Defender:
        """One defender's rates: his own, or the league's."""
        return self.players.get(player_id, self.league)


def _read(context: Context) -> Defense | None:
    numbers = [
        context.number("D4", "league_steal_rate"),
        context.number("D7", "league_shooting_foul_rate"),
        context.number("D4", LINEUP_WEIGHT),
        context.number("D7", LINEUP_WEIGHT),
    ]
    known = [number for number in numbers if number is not None]
    if len(known) < len(numbers):
        return None
    steals, fouls, steal_weight, foul_weight = known
    if steals <= 0 or fouls <= 0:
        return None
    league = Defender(steals, fouls)
    given: dict[int, dict[str, float]] = {}
    for feature_id in ("D1", "D2", "D4", "D5", "D7"):
        for value in context.of(feature_id):
            if value.player_id is not None and value.number is not None:
                given.setdefault(value.player_id, {})[value.name] = value.number
    players = {
        player_id: Defender(
            mine.get("steal_rate", league.steals),
            mine.get("shooting_foul_rate", league.fouls),
            mine.get("rim_deterrence", 0.0),
            mine.get("rim_accuracy_allowed", 0.0),
            mine.get("three_point_deterrence", 0.0),
        )
        for player_id, mine in given.items()
    }
    return Defense(
        players,
        league,
        steal_weight,
        foul_weight,
        context.number("D1", LINEUP_WEIGHT) or 0.0,
        context.number("D2", LINEUP_WEIGHT) or 0.0,
        context.number("D5", LINEUP_WEIGHT) or 0.0,
        _rest(context.number("D1", REST_WEIGHT)),
        _rest(context.number("D2", REST_WEIGHT)),
    )


def _rest(number: float | None) -> float:
    """How much each rim protector after the strongest counts: the context's, held to 0 to 1, or 1
    where it has none."""
    return 1.0 if number is None else min(max(number, 0.0), 1.0)


def defense(context: Context) -> Defense | None:
    """The rates a game's context has for its defenders, read once for the context. None where the
    context has no league rate to fall back on: one built for stage 1, or for a game before the
    league has a steal and a shooting foul charged to a defender."""
    return context.once("the five on defense", lambda: _read(context))


def of_the_league(given: Defense) -> Defense:
    """The same with every defender given the league's rates: an average defender, whoever he is."""
    return replace(given, players={})


def _among(rates: Sequence[float], defenders: Sequence[int]) -> dict[int, float]:
    total = sum(rates)
    return {
        player_id: rate / total if total > 0 else 1 / len(defenders)
        for player_id, rate in zip(defenders, rates, strict=True)
    }


def stealer(given: Defense, defenders: Sequence[int]) -> dict[int, float]:
    """The chance that each of the defenders on the floor is the one who stole the ball, on a
    turnover with a steal: his steal rate over the defenders' sum."""
    return _among([given.of(player_id).steals for player_id in defenders], defenders)


def fouler(given: Defense, defenders: Sequence[int]) -> dict[int, float]:
    """The chance that each of the defenders on the floor is the one charged with a shooting foul:
    his shooting foul rate over the defenders' sum."""
    return _among([given.of(player_id).fouls for player_id in defenders], defenders)


def steals_against(given: Defense, defenders: Sequence[int]) -> float:
    """How often the defenders on the floor steal the ball, as a multiple of what as many average
    defenders do: their steal rates summed, over the league's rate for each of them."""
    return sum(given.of(player_id).steals for player_id in defenders) / (len(defenders) * given.league.steals)


def fouls_against(given: Defense, defenders: Sequence[int]) -> float:
    """How often the defenders on the floor are charged with a shooting foul, as a multiple of
    what as many average defenders are."""
    return sum(given.of(player_id).fouls for player_id in defenders) / (len(defenders) * given.league.fouls)


def protection(effects: Sequence[float], rest: float) -> float:
    """What a five's effects at the rim come to, with diminishing returns (F4): the strongest
    protector, the most below 0, in full, each other one below 0 times ``rest``, and each above 0 in
    full. With ``rest`` at 1 it is their sum."""
    kept_out = sorted(effect for effect in effects if effect < 0)
    let_in = math.fsum(effect for effect in effects if effect > 0)
    if not kept_out:
        return let_in
    return let_in + kept_out[0] + rest * math.fsum(kept_out[1:])


def rim_deterrence(given: Defense, defenders: Sequence[int]) -> float:
    """What the defenders on the floor do between them to the log odds that an opponent's two is
    at the rim (D1): their effects with rim protection's diminishing returns (``protection``).
    Below 0 for a five that keeps shots away from it."""
    return protection([given.of(player_id).rim_deterrence for player_id in defenders], given.rim_rest)


def rim_accuracy_allowed(given: Defense, defenders: Sequence[int]) -> float:
    """What the defenders on the floor do between them to the log odds that a shot at the rim goes
    in (D2): their effects with rim protection's diminishing returns (``protection``)."""
    return protection([given.of(player_id).rim_accuracy for player_id in defenders], given.rim_make_rest)


def three_point_deterrence(given: Defense, defenders: Sequence[int]) -> float:
    """What the defenders on the floor do between them to the log odds that an opponent's attempt
    is a three (D5): their effects added up."""
    return math.fsum(given.of(player_id).three_deterrence for player_id in defenders)


def _shifted(chance: float, shift: float) -> float:
    """A chance with a number added to its log odds. Nothing and certain stay as they are."""
    if not 0 < chance < 1:
        return chance
    times = math.exp(shift)
    return chance * times / (1 - chance + chance * times)


def _moved(chance: float, ratio: float, weight: float) -> float:
    """A chance with its odds multiplied by a ratio raised to a weight."""
    return _shifted(chance, weight * math.log(ratio)) if ratio > 0 else chance


def turnover(rates: Offense, given: Defense, player_id: int, defenders: Sequence[int]) -> tuple[float, float]:
    """The chance that a chance this player ends is a turnover with a steal, and without one,
    against these defenders. The odds of the steal are moved by the defenders' steal rates, and
    the turnover without one keeps its share of the rest."""
    live, dead = draws.turnover(rates, player_id)
    stolen = _moved(live, steals_against(given, defenders), given.steal_weight)
    return stolen, dead * (1 - stolen) / (1 - live) if live < 1 else 0.0


def fouled(
    rates: Offense,
    given: Defense,
    player_id: int,
    zone: str,
    defenders: Sequence[int],
    more_fouls: float = 0.0,
) -> float:
    """The chance that this player's try from one zone draws a shooting foul, against these
    defenders. ``more_fouls`` is what the defending team adds to its log odds beyond its
    defenders' rates, as ``swish.models.team_fouls.more_shooting_fouls`` gives it."""
    alone = _moved(draws.fouled(rates, player_id, zone), fouls_against(given, defenders), given.foul_weight)
    return _shifted(alone, more_fouls) if more_fouls else alone


def fouled_on(
    rates: Offense,
    given: Defense,
    player_id: int,
    value: int,
    defenders: Sequence[int],
    more_fouls: float = 0.0,
) -> float:
    """The chance that this player's try worth ``value`` draws a shooting foul, whatever its zone,
    against these defenders, with ``more_fouls`` as ``fouled`` has it."""
    alone = _moved(
        draws.fouled_on(rates, player_id, value), fouls_against(given, defenders), given.foul_weight
    )
    return _shifted(alone, more_fouls) if more_fouls else alone


def zones(
    rates: Offense,
    given: Defense,
    player_id: int,
    defenders: Sequence[int],
    *,
    in_transition: bool = False,
    more_threes: float = 0.0,
    more_at_rim: float = 0.0,
) -> tuple[float, ...]:
    """The chance that this player's field goal attempt comes from each zone, in the order of
    ``ZONES``, against these defenders. The log odds that it is a three are moved by the
    defenders' three-point deterrence, and then the log odds that a two is at the rim by their rim
    deterrence. Within the threes and within the twos away from the rim his own mix is kept.

    ``more_threes`` and ``more_at_rim`` are what the defending team adds to each beyond its
    defenders, as ``swish.models.shot_profile`` gives them. Without them the players stand alone.
    """
    alone = draws.zones(rates, player_id, in_transition=in_transition)
    whole = math.fsum(alone)
    if whole <= 0:
        return alone
    mix = [share / whole for share in alone]
    threes = math.fsum(share for zone, share in zip(ZONES, mix, strict=True) if value_of(zone) == 3)
    at_rim = mix[ZONES.index(RIM)]
    twos = 1 - threes
    others = twos - at_rim
    from_three = _shifted(threes, given.three_weight * three_point_deterrence(given, defenders) + more_threes)
    rim_of_twos = (
        _shifted(at_rim / twos, given.rim_weight * rim_deterrence(given, defenders) + more_at_rim)
        if twos > 0
        else 0.0
    )
    moved = []
    for zone, share in zip(ZONES, mix, strict=True):
        if value_of(zone) == 3:
            moved.append(share * from_three / threes if threes > 0 else 0.0)
        elif zone == RIM:
            moved.append((1 - from_three) * rim_of_twos)
        else:
            moved.append(share * (1 - from_three) * (1 - rim_of_twos) / others if others > 0 else 0.0)
    return tuple(moved)


def tries(
    rates: Offense,
    given: Defense,
    player_id: int,
    defenders: Sequence[int],
    *,
    in_transition: bool = False,
    more_threes: float = 0.0,
    more_at_rim: float = 0.0,
) -> tuple[float, ...]:
    """The chance that this player's try comes from each zone, in the order of ``ZONES``, against
    these defenders: his mix of attempts against them with the fouled misses put back, as
    ``swish.models.draws.tries`` puts them back, from the fouls these defenders commit. The
    defending team's shot profile, where given, is in as it is in ``zones``."""
    mix = zones(
        rates,
        given,
        player_id,
        defenders,
        in_transition=in_transition,
        more_threes=more_threes,
        more_at_rim=more_at_rim,
    )
    shares = [
        share
        / (
            1
            - fouled(rates, given, player_id, zone, defenders)
            * (1 - draws.makes_through(rates, player_id, value_of(zone)))
        )
        for zone, share in zip(ZONES, mix, strict=True)
    ]
    total = math.fsum(shares)
    return tuple(share / total for share in shares) if total > 0 else mix


def makes(rates: Offense, given: Defense, player_id: int, zone: str, defenders: Sequence[int]) -> float:
    """The chance that this player's attempt from one zone goes in, where it draws no foul,
    against these defenders. At the rim the log odds are moved by the defenders' rim accuracy
    allowed, and from anywhere else it is his own."""
    alone = draws.makes(rates, player_id, zone)
    if zone != RIM:
        return alone
    return _shifted(alone, given.rim_make_weight * rim_accuracy_allowed(given, defenders))
