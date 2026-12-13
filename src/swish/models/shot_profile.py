"""How much more often the attempts against a defense are threes, and its opponents' twos at the
rim, than the shooter and the five defenders give, from the team's own scheme: step 2.3b of the
possession model, for the shot zone.

The design is in the Features tab, under "E. Team tendencies": the shot profile allowed (E4) is
the opponents' threes and shots at the rim against a defense beyond what its players explain, and
it moves where an attempt comes from. The choices it left open are in
docs/decisions/2026-12-12-the-shot-profile-allowed.md.

- ``more_threes``: what a team's defense adds to the log odds that an attempt against it is a
  three, on top of what the shooter's own mix and the five defenders' three-point deterrence give.
- ``more_at_rim``: the same for the log odds that a two against it is at the rim, on top of the
  five defenders' rim deterrence.

Each is the team's number against the league's, times the feature's weight, so an average team
adds nothing. ``shot_profile`` reads a context's numbers once. A team the context says nothing of
adds nothing, and ``of_the_league`` puts every team there: the players alone, which is the
reference the teams' own numbers are scored against. The draws take what these give as their last
argument: ``zones`` and ``tries`` in ``swish.models.laid_out`` and in ``swish.models.against``.
"""

from dataclasses import dataclass, replace

from swish.features import Context

__all__ = ["ShotProfile", "more_at_rim", "more_threes", "of_the_league", "shot_profile"]

# No team is taken to move the log odds of where an attempt comes from by more than this.
_MOST = 1.0


@dataclass(frozen=True)
class ShotProfile:
    """What a context says of the game's two teams: how much of a team's effect is used, what the
    players leave over across the league for the threes and for the twos at the rim, None where
    the league has taken none, and each team's own, by the team. Each but the weight is in log
    odds."""

    weight: float
    league_threes: float | None
    league_rim: float | None
    threes: dict[int, float]
    rim: dict[int, float]


def _read(context: Context) -> ShotProfile | None:
    weight = context.number("E4", "weight")
    league_threes = context.number("E4", "league_threes_beyond")
    league_rim = context.number("E4", "league_rim_beyond")
    if weight is None or (league_threes is None and league_rim is None):
        return None
    held: dict[str, dict[int, float]] = {"threes_beyond": {}, "rim_beyond": {}}
    for value in context.of("E4"):
        if value.team_id is not None and value.number is not None and value.name in held:
            held[value.name][value.team_id] = value.number
    return ShotProfile(weight, league_threes, league_rim, held["threes_beyond"], held["rim_beyond"])


def shot_profile(context: Context) -> ShotProfile | None:
    """What a game's context has of the shot profile its teams' defenses allow beyond their
    players, read once for the context. None where the context has no league number: one built
    for stage 1 or without E4, or for a game before the league has taken a shot."""
    return context.once("the shot profile allowed", lambda: _read(context))


def of_the_league(given: ShotProfile) -> ShotProfile:
    """The same with every team at the league's: an average team, whichever it is."""
    return replace(given, threes={}, rim={})


def _more(weight: float, league: float | None, teams: dict[int, float], team_id: int) -> float:
    if league is None:
        return 0.0
    return min(max(weight * (teams.get(team_id, league) - league), -_MOST), _MOST)


def more_threes(given: ShotProfile, defense_team_id: int) -> float:
    """What one team's defense adds to the log odds that an attempt against it is a three, on top
    of what the shooter's mix and the five defenders' effects give."""
    return _more(given.weight, given.league_threes, given.threes, defense_team_id)


def more_at_rim(given: ShotProfile, defense_team_id: int) -> float:
    """What one team's defense adds to the log odds that a two against it is at the rim, on top of
    what the shooter's mix and the five defenders' effects give."""
    return _more(given.weight, given.league_rim, given.rim, defense_team_id)
