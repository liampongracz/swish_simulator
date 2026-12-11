"""The draws of a chance from the players' own rates: step 2.2a of the possession model.

The design is in the Possession model tab, under "The draws". A chance is a chain of draws, and each
starts from the acting player's own rate in the game's context. This module gives the four that
step 2.2a builds, from those rates alone, with nothing yet for the defense, the lineup or the game:

- ``who_ends``: which of the five on offense ends the chance, or the team. A player's chance is his
  usage strength (C1) over the sum of the five strengths on the floor, which is the usage sum (F1).
- ``turnover``: whether the chance he ends is a turnover, with a steal or without one (C8).
- ``zones``: which zone his shot comes from, in the half court or in transition (C2).
- ``makes``: whether a shot from that zone goes in, where it drew no foul (C3).

``offense`` reads the rates of a context once. A player the context says nothing of, or says
nothing of for one rate, has the league's for it, and ``of_the_league`` gives every player the
league's: the reference each later step is scored against. Every later step of the possession model
moves these chances in log-odds, and this is the model with no such move.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace

from swish.features import Context
from swish.features.offense import (
    DEAD,
    EVEN,
    LIVE,
    ZONES,
    ShotMix,
    ZoneAccuracy,
    accuracy_of,
    share_of,
    transition_share_of,
    turnover_rate_of,
)

__all__ = [
    "ZONES",
    "Offense",
    "PlayerRates",
    "makes",
    "of_the_league",
    "offense",
    "turnover",
    "who_ends",
    "zones",
]


@dataclass(frozen=True)
class PlayerRates:
    """One player's own rate for each draw. The mixes and the accuracy are by zone, in the order of
    ``ZONES``."""

    strength: float
    live: float
    dead: float
    mix: tuple[float, ...]
    mix_in_transition: tuple[float, ...]
    accuracy: tuple[float, ...]


@dataclass(frozen=True)
class Offense:
    """What a context says of the offense's draws: each rostered player's rates, the league's for
    a player it says nothing of, and the share of ended chances that are a turnover charged to a
    team and no player."""

    players: dict[int, PlayerRates]
    league: PlayerRates
    team_share: float

    def of(self, player_id: int) -> PlayerRates:
        """One player's rates: his own, or the league's."""
        return self.players.get(player_id, self.league)


def _read(context: Context) -> Offense | None:
    mix, made = context.table("C2", ShotMix), context.table("C3", ZoneAccuracy)
    team_share = context.number("C1", "league_team_share")
    live = context.number("C8", f"league_{turnover_rate_of(LIVE)}")
    dead = context.number("C8", f"league_{turnover_rate_of(DEAD)}")
    if mix is None or made is None or team_share is None or live is None or dead is None:
        return None
    if any(zone not in made.by_zone for zone in ZONES):
        return None
    league = PlayerRates(
        EVEN,
        live,
        dead,
        tuple(mix.half_court[zone] for zone in ZONES),
        tuple(mix.transition[zone] for zone in ZONES),
        tuple(made.by_zone[zone] for zone in ZONES),
    )
    given: dict[int, dict[str, float]] = {}
    for feature_id in ("C1", "C2", "C3", "C8"):
        for value in context.of(feature_id):
            if value.player_id is not None and value.number is not None:
                given.setdefault(value.player_id, {})[value.name] = value.number
    players: dict[int, PlayerRates] = {}
    for player_id, numbers in given.items():
        players[player_id] = PlayerRates(
            numbers.get("strength", EVEN),
            numbers.get(turnover_rate_of(LIVE), league.live),
            numbers.get(turnover_rate_of(DEAD), league.dead),
            _to_one(_by_zone(numbers, share_of, league.mix)),
            _to_one(_by_zone(numbers, transition_share_of, league.mix_in_transition)),
            _by_zone(numbers, accuracy_of, league.accuracy),
        )
    return Offense(players, league, team_share)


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
    before the league has ended a chance, turned the ball over, and shot from every zone in the
    half court and in transition."""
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
