"""What moved each projection of a run, and by how much: the account the Game page shows under "Why
this projection moved".

The design is in the Simulator tab, under "Outputs", and in the UI's Player Detail. What was chosen here
is in docs/decisions/2026-12-30-why-a-projection-moved.md.

``adjustments_of`` reads what the run already worked out: the baseline's minutes, the anchor, the
reconciliation and the simulated games. It draws nothing and nothing reads it back, so a run has the
same simulated games with it and without it. ``swish.simulator.files.keep`` writes it beside the
run's record, and it is dropped with the simulated games.

**A player's minutes** are steps that add up to his average over the simulated games he entered:

1. ``usual``: his minutes when the regulars are all available, in a competitive game that ends in
   regulation (B3).
2. ``teammates``: what he gains for each teammate who may sit, by the chance that he does (B4).
3. ``share``: his return from an absence, his listing, a heavy night and the chance of a blowout (A3,
   A1, B10).
4. ``override``: the user's cap or target (B12).
5. ``team_total``: the team's minutes shared out to five players for the length of the game, each
   player held to his ceiling.
6. ``game_kind``: the postseason, or nothing to play for (G7, G6). Here the steps come to stage 1's line.
7. ``rotation``: the team's own rotations played out, against that line.
8. ``anchor``: the way back toward stage 1's line (``swish.simulator.anchor``).
9. ``played``: what is left, which the run's own games made of it.

A run of stage 1 has no rotation and no anchor, and one with the anchor switched off has all of the
difference in ``rotation``. A player stage 1 has no line for has the last three alone.

**A team's scoring** is steps that add up to what the team ratings expect of it for each 100
possessions: ``offense`` (I1), ``opponent`` (the other defense against the league's), ``lineup`` and
``opponent_lineup`` (who is expected to play, I4), ``conditions`` and ``opponent_conditions`` (rest,
travel and altitude) and ``home_edge`` (G4). **The pace** starts at the league's, and has each team's own
against it and the length of the game. Beside each is what the reconciliation did
(``swish.simulator.reconcile``): what the simulated games gave by themselves, what they were moved to,
what that multiplies them by, and where the run landed.
"""

import math
from collections.abc import Collection

import numpy as np

from swish.features import Context
from swish.features.context import OVERRIDE_FEATURES
from swish.models import (
    Shift,
    TeamScores,
    condition_shifts,
    expected_minutes,
    player_minutes,
    roster_shifts,
    team_scores,
)
from swish.models.referees import crew, more_other_fouls, more_shooting_fouls
from swish.overrides.types import AVAILABILITY, MINUTES_CAP, MINUTES_TARGET, STARTER
from swish.simulator import reconcile
from swish.simulator.anchor import Anchored, lines_of
from swish.simulator.output import SECONDS, Simulations
from swish.simulator.record import REFEREES

__all__ = ["MINUTES_STEPS", "PACE_STEPS", "SCORING_STEPS", "VERSION", "adjustments_of"]

# The form of the file. A reader leaves one with another number alone.
VERSION = 1
MINUTES_STEPS = (
    "usual", "teammates", "share", "override", "team_total", "game_kind", "rotation", "anchor", "played",
)  # fmt: skip
SCORING_STEPS = (
    "offense", "opponent", "lineup", "opponent_lineup", "conditions", "opponent_conditions", "home_edge",
)  # fmt: skip
PACE_STEPS = ("league", "home", "away", "length")
DECIMALS = 4
# The user's words in a context, by feature and name, as the overrides table calls each.
_SAID = {
    ("A6", "chance"): AVAILABILITY, ("A6", "starts"): STARTER, ("B12", "cap"): MINUTES_CAP,
    ("B12", "target"): MINUTES_TARGET,
}  # fmt: skip
_NOTHING = Shift(0.0, 0.0)

# What the games gave by themselves, what the run was moved to, and where it landed.
type _Figures = tuple[reconcile.Figures, reconcile.Figures, reconcile.Figures]


def adjustments_of(
    context: Context,
    sims: Simulations,
    anchored: Anchored | None = None,
    reconciled: reconcile.Reconciled | None = None,
    landed: reconcile.Figures | None = None,
    layers_off: Collection[str] = (),
) -> dict[str, object]:
    """The account of a run drawn from a game's context, ready to be written as JSON. ``anchored`` and
    ``reconciled`` are what the run's anchor and reconciliation worked out, where it had them, and
    ``landed`` is where a reconciled run came to (``reconcile.bottom_up``)."""
    scores = team_scores(context)
    held = None if reconciled is None or landed is None else (reconciled.bottom_up, reconciled.target, landed)
    return {
        "version": VERSION,
        "stage": sims.stage,
        "players": _players(context, sims, anchored),
        "scoring": _scoring(context, scores, held),
        "pace": _pace(context, scores, held),
        "fouls": _fouls(context, sims, layers_off),
        "overrides": [
            {
                "team_id": value.team_id,
                "player_id": value.player_id,
                "kind": _SAID[feature, value.name],
                "value": value.number,
            }
            for feature in sorted(OVERRIDE_FEATURES)
            for value in context.of(feature)
            if value.player_id is not None and value.number is not None and (feature, value.name) in _SAID
        ],
    }


def _round(number: float) -> float:
    # Adding 0.0 turns a rounded -0.0 into 0.0.
    return round(float(number), DECIMALS) + 0.0


def _steps(steps: dict[str, float]) -> list[dict[str, object]]:
    return [{"step": name, "by": _round(by)} for name, by in steps.items()]


def _players(context: Context, sims: Simulations, anchored: Anchored | None) -> list[dict[str, object]]:
    """Each player who entered a simulated game, in the roster's order."""
    baseline = {(one.team_id, one.player_id): one for one in player_minutes(context)}
    lines, _ = lines_of(context, sims.roster)
    seconds = sims.stat(SECONDS)
    entered = (seconds > 0).sum(axis=0)
    found: list[dict[str, object]] = []
    for team, place in zip(*np.nonzero(sims.roster.held & (entered > 0)), strict=True):
        team_id, player_id = int(sims.roster.team_ids[team]), int(sims.roster.player_ids[team, place])
        simulated = float(seconds[:, team, place].sum()) / float(entered[team, place]) / 60
        mine = baseline.get((team_id, player_id))
        steps: dict[str, float] = {}
        gains: list[tuple[int, float]] = []
        so_far = 0.0
        if mine is not None and not math.isnan(lines[team, place]):
            gains = [(teammate, gain) for teammate, gain in mine.gains if teammate != player_id]
            more = math.fsum(gain for _, gain in gains)
            shared = mine.share * (mine.level + more)
            so_far = float(lines[team, place])
            steps = {
                "usual": mine.level,
                "teammates": more,
                "share": shared - mine.level - more,
                "override": mine.start - mine.own_start,
                # The least and the most he may start from are part of how the team's are shared out.
                "team_total": mine.minutes - mine.start + mine.own_start - shared,
                "game_kind": so_far - mine.minutes,
            }
        piloted = 0.0 if anchored is None else float(anchored.usual[team, place])
        if anchored is not None and piloted > 0:
            held = float(anchored.more_minutes[team, place])
            steps |= {"rotation": piloted - so_far, "anchor": held, "played": simulated - piloted - held}
        else:
            steps["played" if sims.stage == 1 else "rotation"] = simulated - so_far
        found.append(
            {
                "team_id": team_id,
                "player_id": player_id,
                "simulated": _round(simulated),
                "minutes": _steps(steps),
                "teammates": [
                    {"player_id": teammate, "by": _round(gain)}
                    for teammate, gain in sorted(gains, key=lambda one: -abs(one[1]))
                    if _round(gain)
                ],
            }
        )
    return found


def _held(own: float, target: float, landed: float) -> dict[str, float]:
    """One figure of the reconciliation: what the games gave by themselves, what the run was moved to,
    what the one is multiplied by to come to the other, and where the run landed."""
    times = target / own if own else 1.0
    return {"own": _round(own), "target": _round(target), "times": _round(times), "landed": _round(landed)}


def _scoring(context: Context, scores: TeamScores | None, held: _Figures | None) -> list[dict[str, object]]:
    """Each team's points for each 100 possessions, the home team first. None where the context lacks
    the team anchors."""
    if scores is None:
        return []
    game = context.game
    sides = (game.home_team_id, game.away_team_id)
    league = context.number("I1", "league_per_100") or 0.0
    edge = context.number("G4", "home_per_100") or 0.0
    lineups = roster_shifts(context, expected_minutes(context))
    came = condition_shifts(context)
    found: list[dict[str, object]] = []
    for team_id, other, name, home in ((*sides, "home", True), (*sides[::-1], "away", False)):
        steps = {
            "offense": context.number("I1", "offense_per_100", team_id=team_id) or 0.0,
            "opponent": (context.number("I1", "defense_per_100", team_id=other) or 0.0) - league,
            "lineup": lineups.get(team_id, _NOTHING).offense,
            "opponent_lineup": lineups.get(other, _NOTHING).defense,
            "conditions": came.get(team_id, _NOTHING).offense,
            "opponent_conditions": came.get(other, _NOTHING).defense,
            "home_edge": edge / 2 if home else -edge / 2,
        }
        one: dict[str, object] = {
            "team_id": team_id,
            "steps": _steps(steps),
            "ratings": _round(math.fsum(steps.values())),
        }
        if held is not None:
            one["held"] = _held(*(getattr(figure, name) for figure in held))
        found.append(one)
    return found


def _pace(context: Context, scores: TeamScores | None, held: _Figures | None) -> dict[str, object] | None:
    """The possessions each team has, from the league's pace over 48 minutes, and what the ratings
    multiply that by."""
    league = context.number("I2", "league_pace_per_48")
    if scores is None or not league:
        return None
    game = context.game
    home, away = (
        (context.number("I2", "pace_per_48", team_id=team_id) or 0.0) - league
        for team_id in (game.home_team_id, game.away_team_id)
    )
    steps = {
        "league": league,
        "home": home,
        "away": away,
        "length": scores.possessions - (league + home + away),
    }
    found: dict[str, object] = {
        "steps": _steps(steps),
        "ratings": _round(scores.possessions),
        "times": _round(scores.possessions / league),
    }
    if held is not None:
        found["held"] = _held(*(figure.pace for figure in held))
    return found


def _fouls(context: Context, sims: Simulations, layers_off: Collection[str]) -> dict[str, float] | None:
    """What tonight's referees multiply the odds of each kind of foul by. None where the run didn't use
    them."""
    given = None if sims.stage == 1 or REFEREES in layers_off else crew(context)
    if given is None:
        return None
    return {
        "shooting": _round(math.exp(more_shooting_fouls(given))),
        "other": _round(math.exp(more_other_fouls(given))),
    }
