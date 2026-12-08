"""Who enters, as projectors, so ``walk`` can score the chance of entering like any other projection.

Each gives a probability for every player on either roster: that he enters the game if he is
available for it. The walk sets it against whether he did, for the players who were available.

- ``chance_of_entering``: the baseline's, the league's chance for the player's rank among the
  teammates who can play tonight and his band of games entered, moved for the chance of a blowout,
  with the band put on it as its group. With ``blowouts`` off it is the chance by rank alone.
- ``entered_share``: the share of the games he was available for that he entered (B1), which is the
  reference the chance by rank has to beat. A player with no such game is given 1.
- ``deep_bench``: a marker on the players who don't always enter, those whose share is below
  ``ALWAYS``, since the rest are near certain either way.
"""

from collections.abc import Iterator, Sequence

from swish.backtest.walk import ENTERED, Projection, Projector
from swish.common import FeaturesSettings
from swish.features import Game, Registry, context_from
from swish.features.known import Known
from swish.features.minutes import ENTER_BY_MARGIN, ENTER_BY_RANK, Standing, entry_band
from swish.models import entry_chances, margin_bands

_RECENT = "B1"
# A player whose share of games entered is this or more is taken as one who always enters.
ALWAYS = 0.95


def moved_for_blowouts(features: FeaturesSettings) -> bool:
    """Whether the registry has a deep reserve's chance of entering moved for the chance of a
    blowout: B1 in use, with both its chance by rank and its part by the margin switched on."""
    recent = features.features.get(_RECENT)
    if recent is None or recent.status == "dropped":
        return False
    return recent.tuned.get(ENTER_BY_RANK, 0) != 0 and recent.tuned.get(ENTER_BY_MARGIN, 0) != 0


def chance_of_entering(registry: Registry, *, blowouts: bool = True) -> Projector:
    """The baseline's chance of entering under one registry, for each rostered player it has one for,
    with his band of games entered as its group. With ``blowouts`` off no chance is moved for how
    far apart the game may end."""

    def project(known: Known, games: Sequence[Game]) -> Iterator[Projection]:
        for game in games:
            context = context_from(known, registry, game.game_id)
            shares = {v.player_id: v.number for v in context.of(_RECENT) if v.name == "standing_share"}
            margins = margin_bands(context) if blowouts else None
            for player_id, chance in sorted(entry_chances(context, margins).items()):
                share = shares.get(player_id)
                band = entry_band(None if share is None else Standing(0.0, share))
                yield Projection(game.game_id, ENTERED, chance, player_id, band)

    return project


def entered_share(registry: Registry) -> Projector:
    """Each rostered player's own share of the games he was available for that he entered."""

    def project(known: Known, games: Sequence[Game]) -> Iterator[Projection]:
        for game in games:
            for value in context_from(known, registry, game.game_id).of(_RECENT):
                if value.name == "entered_share" and value.player_id is not None:
                    share = 1.0 if value.number is None else value.number
                    yield Projection(game.game_id, ENTERED, share, value.player_id)

    return project


def deep_bench(registry: Registry) -> Projector:
    """The players who don't always enter: each rostered player whose share of games entered is
    below ``ALWAYS``, given that share. It is a marker for scoring the rest on, not a projection."""

    def project(known: Known, games: Sequence[Game]) -> Iterator[Projection]:
        for game in games:
            for value in context_from(known, registry, game.game_id).of(_RECENT):
                if value.name == "entered_share" and value.number is not None and value.number < ALWAYS:
                    yield Projection(game.game_id, ENTERED, value.number, value.player_id)

    return project
