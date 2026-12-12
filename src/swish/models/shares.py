"""The draws of who is credited beside the shooter, from the players' own shares: step 2.2c of the
possession model.

The design is in the Possession model tab, under "The draws" and "Shares". A field goal attempt can
credit a second player, and each draw here starts from the players' own shares, with nothing yet
for the lineup, the game or the kind of miss:

- ``assist``: whether a make was assisted and by whom. Whether it was is the shooter's assisted
  share in the zone (C4). Who passed is drawn among his four teammates: a teammate's chance is his
  assist rate (C9) over the four's sum.
- ``block``: whether a miss was blocked and by whom. A defender's chance is his own block rate for
  the zone (D3), which is for each miss he is on the floor for, and the five's sum is the chance
  that it was blocked at all.
- ``rebound``: who of the ten gets a rebounded miss, or which team. A player's chance is his
  rebounding share on his side (C10 on offense, D6 on defense) over the sum of the ten's and of
  the two teams' shares, which are the league's.

With every player given the league's shares the four passers are as likely as one another, a miss
is blocked as often as the league's are from the zone, and the rebound goes to the offense as
often as the league's do.

``shares`` reads the shares of a context once. A player the context says nothing of, or says
nothing of for one share, has the league's for it, and ``of_the_league`` gives every player the
league's: the reference the players' own are scored against.
"""

import math
from collections.abc import Sequence
from dataclasses import dataclass, replace

from swish.features import Context
from swish.features.offense import ZONES
from swish.features.shares import (
    BLOCK_ZONE_OF,
    BLOCK_ZONES,
    AssistedShares,
    BlockRates,
    assisted_share_of,
    block_rate_of,
)

__all__ = [
    "BLOCK_ZONES",
    "BLOCK_ZONE_OF",
    "DEFENSIVE",
    "OFFENSIVE",
    "PlayerShares",
    "Shares",
    "assist",
    "block",
    "of_the_league",
    "rebound",
    "shares",
]

# The side a rebound goes to, as the chances name it.
OFFENSIVE, DEFENSIVE = "offensive", "defensive"
# No miss is taken to be blocked more often than this, whoever the five defenders are.
_MOST_BLOCKS = 0.95


@dataclass(frozen=True)
class PlayerShares:
    """One player's own share for each draw. ``assisted`` is the share of his makes from each zone
    that are assisted, in the order of ``ZONES``. ``assists`` is the share of his teammates' makes
    he assists, ``offensive`` and ``defensive`` the share of the rebounded misses he gets on each
    side, and ``blocks`` his blocks for each miss from each of ``BLOCK_ZONES``, in their order.
    Each but ``assisted`` is for what happens while he is on the floor."""

    assisted: tuple[float, ...]
    assists: float
    offensive: float
    defensive: float
    blocks: tuple[float, ...]


@dataclass(frozen=True)
class Shares:
    """What a context says of who is credited beside the shooter: each rostered player's shares,
    the league's for a player it says nothing of, and the share of rebounded misses credited to
    the offense as a team and to the defense as a team."""

    players: dict[int, PlayerShares]
    league: PlayerShares
    team_offensive: float
    team_defensive: float

    def of(self, player_id: int) -> PlayerShares:
        """One player's shares: his own, or the league's."""
        return self.players.get(player_id, self.league)


def _read(context: Context) -> Shares | None:
    assisted, blocked = context.table("C4", AssistedShares), context.table("D3", BlockRates)
    numbers = [
        context.number("C9", "league_assist_rate"),
        context.number("C10", "league_offensive_rebound_share"),
        context.number("D6", "league_defensive_rebound_share"),
        context.number("C10", "league_team_offensive_share"),
        context.number("D6", "league_team_defensive_share"),
    ]
    if assisted is None or any(zone not in assisted.by_zone for zone in ZONES):
        return None
    if blocked is None or any(zone not in blocked.by_zone for zone in BLOCK_ZONES):
        return None
    known = [number for number in numbers if number is not None]
    if len(known) < len(numbers):
        return None
    assists, offensive, defensive, team_offensive, team_defensive = known
    league = PlayerShares(
        tuple(assisted.by_zone[zone] for zone in ZONES),
        assists,
        offensive,
        defensive,
        tuple(blocked.by_zone[zone] for zone in BLOCK_ZONES),
    )
    given: dict[int, dict[str, float]] = {}
    for feature_id in ("C4", "C9", "C10", "D3", "D6"):
        for value in context.of(feature_id):
            if value.player_id is not None and value.number is not None:
                given.setdefault(value.player_id, {})[value.name] = value.number
    players: dict[int, PlayerShares] = {}
    for player_id, mine in given.items():
        players[player_id] = PlayerShares(
            tuple(
                mine.get(assisted_share_of(zone), league.assisted[place]) for place, zone in enumerate(ZONES)
            ),
            mine.get("assist_rate", league.assists),
            mine.get("offensive_rebound_share", league.offensive),
            mine.get("defensive_rebound_share", league.defensive),
            tuple(
                mine.get(block_rate_of(zone), league.blocks[place]) for place, zone in enumerate(BLOCK_ZONES)
            ),
        )
    return Shares(players, league, team_offensive, team_defensive)


def shares(context: Context) -> Shares | None:
    """The shares a game's context has for who is credited beside the shooter, read once for the
    context. None where the context has no league share to fall back on: one built for stage 1, or
    for a game before the league has made a shot from every zone, missed one from each of
    ``BLOCK_ZONES`` and rebounded a miss."""
    return context.once("shares beside the shooter", lambda: _read(context))


def of_the_league(given: Shares) -> Shares:
    """The same with every player given the league's shares: an average player, whoever he is."""
    return replace(given, players={})


def assist(given: Shares, shooter: int, teammates: Sequence[int], zone: str) -> dict[int | None, float]:
    """The chance that each of the shooter's teammates on the floor assisted his make from one
    zone, and under None that nobody did. That it was assisted is the shooter's assisted share
    from the zone, and a teammate's part of it his assist rate over the teammates' sum."""
    assisted = given.of(shooter).assisted[ZONES.index(zone)]
    rates = [given.of(player_id).assists for player_id in teammates]
    total = sum(rates)
    chances: dict[int | None, float] = {
        player_id: assisted * (rate / total if total > 0 else 1 / len(teammates))
        for player_id, rate in zip(teammates, rates, strict=True)
    }
    chances[None] = 1 - assisted
    return chances


def block(given: Shares, defenders: Sequence[int], zone: str) -> dict[int | None, float]:
    """The chance that each of the defenders on the floor blocked a miss from one shot zone, and
    under None that nobody did. A defender's is his block rate for misses from the zone."""
    place = BLOCK_ZONES.index(BLOCK_ZONE_OF[zone])
    rates = [given.of(player_id).blocks[place] for player_id in defenders]
    total = sum(rates)
    scale = _MOST_BLOCKS / total if total > _MOST_BLOCKS else 1.0
    chances: dict[int | None, float] = {
        player_id: scale * rate for player_id, rate in zip(defenders, rates, strict=True)
    }
    chances[None] = 1 - scale * total
    return chances


def rebound(
    given: Shares, offense: Sequence[int], defense: Sequence[int], more_offensive: float = 0.0
) -> dict[tuple[str, int | None], float]:
    """The chance that each of the ten on the floor gets a rebounded miss, by ``OFFENSIVE`` or
    ``DEFENSIVE`` and the player, and under a side and None that it is credited to that side's
    team. Each player's rebounding share on his side, and the league's share for each team, is a
    strength, and a chance is a strength over the sum of the twelve.

    ``more_offensive`` is what the two teams add to the log odds that the miss goes to the offense,
    as ``swish.models.crashing.more_offensive`` gives it: the offense's chances are scaled together
    to it, and the defense's to the rest.
    """
    strengths: dict[tuple[str, int | None], float] = {
        (OFFENSIVE, None): given.team_offensive,
        (DEFENSIVE, None): given.team_defensive,
    }
    for player_id in offense:
        strengths[OFFENSIVE, player_id] = given.of(player_id).offensive
    for player_id in defense:
        strengths[DEFENSIVE, player_id] = given.of(player_id).defensive
    total = sum(strengths.values())
    chances = {who: strength / total for who, strength in strengths.items()}
    alone = sum(chance for (side, _), chance in chances.items() if side == OFFENSIVE)
    if not more_offensive or not 0.0 < alone < 1.0:
        return chances
    moved = 1.0 / (1.0 + (1.0 - alone) / alone * math.exp(-more_offensive))
    scale = {OFFENSIVE: moved / alone, DEFENSIVE: (1.0 - moved) / (1.0 - alone)}
    return {(side, who): chance * scale[side] for (side, who), chance in chances.items()}
