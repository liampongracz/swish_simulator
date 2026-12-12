"""The draws of a chance from the players' own rates: steps 2.2a and 2.2b of the possession model.

The design is in the Possession model tab, under "The draws". A chance is a chain of draws, and each
starts from the acting player's own rate in the game's context. This module gives the ones built so
far, from those rates alone, with nothing yet for the defense, the lineup or the game:

- ``who_ends``: which of the five on offense ends the chance, or the team. A player's chance is his
  usage strength (C1) over the sum of the five strengths on the floor, which is the usage sum (F1).
- ``turnover``: whether the chance he ends is a turnover, with a steal or without one (C8).
- ``zones``: which zone his field goal attempt comes from, in the half court or in transition (C2),
  and ``tries`` the same with his fouled misses put back, which is what a simulated shot is drawn
  from.
- ``fouled``: whether his try from a zone draws a shooting foul (C5), and ``fouled_on``, the same
  for a try worth two or three, whatever its zone.
- ``makes``: whether a shot from that zone goes in, where it drew no foul (C3), and
  ``makes_through``, where it drew one (C5).
- ``free_throw``: whether each of his free throws goes in (C7).

**A try and an attempt.** The box score counts no field goal attempt for a shot that drew a foul
and missed. The simulator draws the zone first and the foul after, so it draws the zone of a try:
an attempt or a fouled miss. A player's mix of attempts (C2) has fewer shots at the rim than his
tries do, as the rim is where the fouled misses are. ``tries`` puts them back: each zone's share of
his attempts over the share of tries from it that the box score counts. Drawn in that order, his
attempts by zone, his fouls for each try and his makes through a foul all come out as his rates
have them.

**The rim.** C5 gives a player's fouls for each two-point try and the league's ratio of the rim's
rate to the other twos'. ``fouled`` splits his rate by that ratio so that, over his own mix of the
half court, his fouls for each two-point try are what C5 says.

``offense`` reads the rates of a context once. A player the context says nothing of, or says
nothing of for one rate, has the league's for it, and ``of_the_league`` gives every player the
league's: the reference each later step is scored against. Every later step of the possession model
moves these chances in log-odds, and this is the model with no such move.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from functools import lru_cache

from swish.features import Context
from swish.features.offense import (
    DEAD,
    EVEN,
    LIVE,
    RIM,
    THREES,
    VALUES,
    ZONES,
    ShotMix,
    ZoneAccuracy,
    accuracy_of,
    and_one_share_of,
    foul_rate_of,
    share_of,
    transition_share_of,
    turnover_rate_of,
)

__all__ = [
    "VALUES",
    "ZONES",
    "Offense",
    "PlayerRates",
    "foul_by_zone",
    "fouled",
    "fouled_on",
    "free_throw",
    "makes",
    "makes_through",
    "of_the_league",
    "offense",
    "tries",
    "turnover",
    "value_of",
    "who_ends",
    "zones",
]

# No try is taken to draw a foul more often than this, however a player's rate is split.
_MOST_FOULS = 0.95
# How many times the split of a player's fouls between the rim and the other twos is halved toward.
_HALVINGS = 60


@dataclass(frozen=True)
class PlayerRates:
    """One player's own rate for each draw. The mixes and the accuracy are by zone, in the order of
    ``ZONES``. ``fouls`` is the shooting fouls he draws for each try and ``and_ones`` the share of
    his fouled tries that go in, each for twos and then for threes, in the order of ``VALUES``."""

    strength: float
    live: float
    dead: float
    mix: tuple[float, ...]
    mix_in_transition: tuple[float, ...]
    accuracy: tuple[float, ...]
    fouls: tuple[float, ...]
    and_ones: tuple[float, ...]
    free_throws: float


@dataclass(frozen=True)
class Offense:
    """What a context says of the offense's draws: each rostered player's rates, the league's for
    a player it says nothing of, the share of ended chances that are a turnover charged to a team
    and no player, and how many times likelier a try at the rim is to draw a shooting foul than
    another two, which is 1 where the context doesn't say."""

    players: dict[int, PlayerRates]
    league: PlayerRates
    team_share: float
    rim_ratio: float = 1.0

    def of(self, player_id: int) -> PlayerRates:
        """One player's rates: his own, or the league's."""
        return self.players.get(player_id, self.league)


def _read(context: Context) -> Offense | None:
    mix, made = context.table("C2", ShotMix), context.table("C3", ZoneAccuracy)
    numbers = [
        context.number("C1", "league_team_share"),
        context.number("C8", f"league_{turnover_rate_of(LIVE)}"),
        context.number("C8", f"league_{turnover_rate_of(DEAD)}"),
        context.number("C7", "league_free_throw_accuracy"),
        *(context.number("C5", f"league_{foul_rate_of(value)}") for value in VALUES),
        context.number("C5", f"league_{and_one_share_of(2)}"),
    ]
    if mix is None or made is None or any(zone not in made.by_zone for zone in ZONES):
        return None
    known = [number for number in numbers if number is not None]
    if len(known) < len(numbers):
        return None
    team_share, live, dead, free_throws, *fouls, through = known
    # Before the league has had a fouled three, one goes in as often as a fouled two.
    through_a_three = context.number("C5", f"league_{and_one_share_of(3)}")
    league = PlayerRates(
        EVEN,
        live,
        dead,
        tuple(mix.half_court[zone] for zone in ZONES),
        tuple(mix.transition[zone] for zone in ZONES),
        tuple(made.by_zone[zone] for zone in ZONES),
        tuple(fouls),
        (through, through if through_a_three is None else through_a_three),
        free_throws,
    )
    given: dict[int, dict[str, float]] = {}
    for feature_id in ("C1", "C2", "C3", "C5", "C7", "C8"):
        for value in context.of(feature_id):
            if value.player_id is not None and value.number is not None:
                given.setdefault(value.player_id, {})[value.name] = value.number
    players: dict[int, PlayerRates] = {}
    for player_id, mine in given.items():
        players[player_id] = PlayerRates(
            mine.get("strength", EVEN),
            mine.get(turnover_rate_of(LIVE), league.live),
            mine.get(turnover_rate_of(DEAD), league.dead),
            _to_one(_by_zone(mine, share_of, league.mix)),
            _to_one(_by_zone(mine, transition_share_of, league.mix_in_transition)),
            _by_zone(mine, accuracy_of, league.accuracy),
            tuple(mine.get(foul_rate_of(value), league.fouls[at]) for at, value in enumerate(VALUES)),
            # A fouled three goes in at the league's rate, whoever shot it.
            tuple(mine.get(and_one_share_of(value), league.and_ones[at]) for at, value in enumerate(VALUES)),
            mine.get("free_throw_accuracy", league.free_throws),
        )
    ratio = context.number("C5", "league_rim_foul_ratio")
    return Offense(players, league, team_share, 1.0 if ratio is None else ratio)


def _by_zone(
    numbers: dict[str, float], name_of: Callable[[str], str], usual: tuple[float, ...]
) -> tuple[float, ...]:
    """A player's number for each zone, by the name its value has, and the league's where he has none."""
    return tuple(numbers.get(name_of(zone), usual[place]) for place, zone in enumerate(ZONES))


def _to_one(shares: tuple[float, ...]) -> tuple[float, ...]:
    """Shares made to add up to 1. A player's five are each rounded as they are saved, and are a
    hair off it."""
    total = sum(shares)
    return tuple(share / total for share in shares) if total > 0 else shares


def offense(context: Context) -> Offense | None:
    """The rates a game's context has for the offense's draws, read once for the context. None
    where the context has no league rate to fall back on: one built for stage 1, or for a game
    before the league has ended a chance, turned the ball over, shot from every zone in the half
    court and in transition, tried a two and a three, drawn a shooting foul on a two, and taken a
    free throw."""
    return context.once("offense rates", lambda: _read(context))


def of_the_league(rates: Offense) -> Offense:
    """The same with every player given the league's rates: an average player, whoever he is."""
    return replace(rates, players={})


def who_ends(rates: Offense, five: Sequence[int]) -> dict[int | None, float]:
    """The chance that each of the five on offense ends the chance, and under None that it is a
    turnover charged to the team. A player's is his strength over the five's sum, of what the team's
    share leaves."""
    strengths = [rates.of(player_id).strength for player_id in five]
    total = sum(strengths)
    chances: dict[int | None, float] = {
        player_id: (1 - rates.team_share) * strength / total
        for player_id, strength in zip(five, strengths, strict=True)
    }
    chances[None] = rates.team_share
    return chances


def turnover(rates: Offense, player_id: int) -> tuple[float, float]:
    """The chance that a chance this player ends is a turnover with a steal, and without one."""
    mine = rates.of(player_id)
    return mine.live, mine.dead


def zones(rates: Offense, player_id: int, *, in_transition: bool = False) -> tuple[float, ...]:
    """The chance that this player's field goal attempt comes from each zone, in the order of
    ``ZONES``."""
    mine = rates.of(player_id)
    return mine.mix_in_transition if in_transition else mine.mix


def makes(rates: Offense, player_id: int, zone: str) -> float:
    """The chance that this player's attempt from one zone goes in, where it draws no foul."""
    return rates.of(player_id).accuracy[ZONES.index(zone)]


def value_of(zone: str) -> int:
    """What a shot from one zone is worth: 3 or 2."""
    return 3 if zone in THREES else 2


@lru_cache(maxsize=4096)
def foul_by_zone(mine: PlayerRates, rim_ratio: float) -> tuple[float, ...]:
    """The chance that one player's try from each zone draws a shooting foul, in the order of
    ``ZONES``.

    A three draws one at his rate for threes. His rate for twos is split between the rim and the
    other two-point zones so that the rim's is ``rim_ratio`` times the others', and so that over
    his tries in the half court the fouls for each two-point try are his rate. His tries are his
    attempts with the fouled misses put back, which themselves depend on the split, so the split
    is found by halving: the others' rate that gives his own.
    """
    two, three = (mine.fouls[VALUES.index(value)] for value in VALUES)
    missed = 1 - mine.and_ones[VALUES.index(2)]
    at_rim = sum(share for zone, share in zip(ZONES, mine.mix, strict=True) if zone == RIM)
    elsewhere = (
        sum(share for zone, share in zip(ZONES, mine.mix, strict=True) if value_of(zone) == 2) - at_rim
    )

    def drawn(others: float) -> float:
        """His fouls for each two-point try, were the other twos' rate this."""
        rim = min(rim_ratio * others, _MOST_FOULS)
        tries_at_rim, tries_elsewhere = at_rim / (1 - rim * missed), elsewhere / (1 - others * missed)
        return (rim * tries_at_rim + others * tries_elsewhere) / (tries_at_rim + tries_elsewhere)

    others = min(two, _MOST_FOULS)
    if at_rim + elsewhere > 0 and rim_ratio != 1:
        low, high = 0.0, _MOST_FOULS
        for _ in range(_HALVINGS):
            others = (low + high) / 2
            low, high = (others, high) if drawn(others) < two else (low, others)
    rim = min(rim_ratio * others, _MOST_FOULS)
    return tuple(
        min(three, _MOST_FOULS) if value_of(zone) == 3 else rim if zone == RIM else others for zone in ZONES
    )


def fouled(rates: Offense, player_id: int, zone: str) -> float:
    """The chance that this player's try from one zone draws a shooting foul."""
    return foul_by_zone(rates.of(player_id), rates.rim_ratio)[ZONES.index(zone)]


def fouled_on(rates: Offense, player_id: int, value: int) -> float:
    """The chance that this player's try worth ``value`` draws a shooting foul, whatever its zone."""
    return rates.of(player_id).fouls[VALUES.index(value)]


def tries(rates: Offense, player_id: int, *, in_transition: bool = False) -> tuple[float, ...]:
    """The chance that this player's try comes from each zone, in the order of ``ZONES``: his mix
    of field goal attempts with the fouled misses put back. Of the tries from a zone, the box score
    counts as attempts those that drew no foul and those that went in through one."""
    mine = rates.of(player_id)
    fouls = foul_by_zone(mine, rates.rim_ratio)
    shares = [
        share / (1 - foul * (1 - mine.and_ones[VALUES.index(value_of(zone))]))
        for zone, share, foul in zip(
            ZONES, zones(rates, player_id, in_transition=in_transition), fouls, strict=True
        )
    ]
    return _to_one(tuple(shares))


def makes_through(rates: Offense, player_id: int, value: int) -> float:
    """The chance that this player's try worth ``value`` goes in, where it draws a shooting foul."""
    return rates.of(player_id).and_ones[VALUES.index(value)]


def free_throw(rates: Offense, player_id: int) -> float:
    """The chance that each of this player's free throws goes in."""
    return rates.of(player_id).free_throws
