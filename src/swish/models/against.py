"""The five on defense, from each defender's own rates: step 2.4a of the possession model.

The design is in the Possession model tab, under "The draws" and "The defense". The draws of
``swish.models.draws`` start from the player with the ball alone. This module puts in what the
five defenders on the floor do to two of them, and says which of the five did it:

- ``turnover``: whether a chance a player ends is a turnover with a steal, and without one, with
  the five defenders' steal rates (D4) in.
- ``fouled`` and ``fouled_on``: whether his try draws a shooting foul, with the shooting fouls the
  five commit (D7) in.
- ``stealer``: which of the five stole the ball, and ``fouler``: which was charged with the
  shooting foul. A defender's chance is his own rate over the five's sum.

**How the five move a chance.** ``steals_against`` is the five's steal rates summed, over five
times the league's rate: 1.2 for a five that steals a fifth more often than five average
defenders. The odds of the offense's player losing the ball to a steal are multiplied by that
number raised to the feature's ``lineup_weight``, so a weight of 0 leaves the player's own chance
as it was and a weight of 1 moves it by the whole ratio. A turnover without a steal keeps its
share of what is left. ``fouls_against`` and the shooting foul work the same way.

With every defender given the league's rates the ratio is 1, the chances are those of
``swish.models.draws``, and each of the five is as likely as another to be credited.

``defense`` reads the rates of a context once. A defender the context says nothing of, or says
nothing of for one rate, has the league's for it, and ``of_the_league`` gives every defender the
league's.
"""

from collections.abc import Sequence
from dataclasses import dataclass, replace

from swish.features import Context
from swish.features.shares import LINEUP_WEIGHT
from swish.models import draws
from swish.models.draws import Offense

__all__ = [
    "Defender",
    "Defense",
    "defense",
    "fouled",
    "fouled_on",
    "fouler",
    "fouls_against",
    "of_the_league",
    "stealer",
    "steals_against",
    "turnover",
]


@dataclass(frozen=True)
class Defender:
    """One defender's own rates while he is on the floor: his steals for each chance the opponents
    end, and the shooting fouls he is charged with for each of their tries."""

    steals: float
    fouls: float


@dataclass(frozen=True)
class Defense:
    """What a context says of the defenders: each rostered player's rates, the league's for a
    player it says nothing of, and how much of a five's rates against the league's moves the
    chance of a steal and of a shooting foul."""

    players: dict[int, Defender]
    league: Defender
    steal_weight: float
    foul_weight: float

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
    for feature_id in ("D4", "D7"):
        for value in context.of(feature_id):
            if value.player_id is not None and value.number is not None:
                given.setdefault(value.player_id, {})[value.name] = value.number
    players = {
        player_id: Defender(
            mine.get("steal_rate", league.steals), mine.get("shooting_foul_rate", league.fouls)
        )
        for player_id, mine in given.items()
    }
    return Defense(players, league, steal_weight, foul_weight)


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


def _moved(chance: float, ratio: float, weight: float) -> float:
    """A chance with its odds multiplied by a ratio raised to a weight."""
    if ratio <= 0 or chance >= 1:
        return chance
    times = ratio**weight
    return chance * times / (1 - chance + chance * times)


def turnover(rates: Offense, given: Defense, player_id: int, defenders: Sequence[int]) -> tuple[float, float]:
    """The chance that a chance this player ends is a turnover with a steal, and without one,
    against these defenders. The odds of the steal are moved by the defenders' steal rates, and
    the turnover without one keeps its share of the rest."""
    live, dead = draws.turnover(rates, player_id)
    stolen = _moved(live, steals_against(given, defenders), given.steal_weight)
    return stolen, dead * (1 - stolen) / (1 - live) if live < 1 else 0.0


def fouled(rates: Offense, given: Defense, player_id: int, zone: str, defenders: Sequence[int]) -> float:
    """The chance that this player's try from one zone draws a shooting foul, against these
    defenders."""
    return _moved(draws.fouled(rates, player_id, zone), fouls_against(given, defenders), given.foul_weight)


def fouled_on(rates: Offense, given: Defense, player_id: int, value: int, defenders: Sequence[int]) -> float:
    """The chance that this player's try worth ``value`` draws a shooting foul, whatever its zone,
    against these defenders."""
    return _moved(
        draws.fouled_on(rates, player_id, value), fouls_against(given, defenders), given.foul_weight
    )
