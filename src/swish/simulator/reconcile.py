"""The reconciliation pass (step 2.7, simulator step S5): the simulated scoring and pace held near the
team anchors.

The design is in the Possession model tab, under "Keeping totals in line", and in the Simulator tab
as step 3 of a run, "Reconcile". What was chosen here is in
docs/decisions/2026-12-13-the-reconciliation.md.

Stage 2's scores are the sum of what happens on the floor, and nothing else holds them to what a plain
team rating says. The two are separate forecasts of the same game, and the run blends them:

- **Bottom-up** (``bottom_up``): each team's points for each 100 possessions and the game's
  possessions, from a pilot of the run's own games, played before the run with everything else as
  it will be: rosters, rotations, the game's events and the game state.
- **Top-down** (``top_down``): the same three numbers from the team anchors, as stage 1 has them:
  the teams' ratings and pace (I1, I2) moved for who is expected to play (I4), the home edge (G4)
  and what each team comes in with (step 1.6), from ``swish.models.team_scores``.
- **The target** (``blend``): the bottom-up figure moved part of the way toward the top-down one,
  by one weight for the scoring rates and another for the pace, from ``config/simulator.toml``.
  The weights are fitted on a season before the one a backtest scores; ``swish backtest simulator``
  prints the weights its own games ask for.
- **How it is applied** (``levers``): one number for each team added to the log odds of its every
  attempt going in, and one scale on the length of every chance, the same in each simulated game
  of the run. A player's share of his team's outcomes is left alone.

The make's number is the rate's gap over what moving every attempt's log odds by 1 adds to a
possession, ``reconcile_points_per_log_odds``. The pace's scale is the pilot's possessions, with what
the makes' numbers add to them (``reconcile_possessions_per_log_odds``), over the target's, the same
for both teams, since the anchors give one pace for a game. Both conversions were measured on
2024-25 by playing games again with every make moved, on the same random numbers.

After the run, ``gap`` says how far the simulated rates and pace landed from the target: the design
flags a run more than half a point for each 100 possessions from it.
"""

from dataclasses import asdict, dataclass

import numpy as np

from swish.features import Context
from swish.models import team_scores
from swish.simulator.output import Simulations

__all__ = ["Figures", "Reconciled", "blend", "bottom_up", "gap", "levers", "top_down"]

# A run whose simulated rates or pace land further than this from the target is flagged, in points
# for each 100 possessions and in possessions. The design's figure for the rates.
FLAGGED_AT = 0.5


@dataclass(frozen=True)
class Figures:
    """One forecast of a game: each team's points for each 100 possessions and the possessions each
    team has, overtime in."""

    home: float
    away: float
    pace: float

    @property
    def margin(self) -> float:
        """The home team's points less the visitor's."""
        return self.pace * (self.home - self.away) / 100

    @property
    def total(self) -> float:
        """Both teams' points."""
        return self.pace * (self.home + self.away) / 100


@dataclass(frozen=True)
class Reconciled:
    """What the reconciliation of a run worked out: the two forecasts, the weights, the target, the
    two levers and the pilot's number of games."""

    bottom_up: Figures
    top_down: Figures
    rate_weight: float
    pace_weight: float
    target: Figures
    more_makes: tuple[float, float]
    longer: float
    pilot: int

    def written(self, landed: Figures | None = None) -> dict[str, object]:
        """The reconciliation as the run record keeps it, with where the run landed against the
        target if it is known."""
        whole: dict[str, object] = {
            "bottom_up": asdict(self.bottom_up),
            "top_down": asdict(self.top_down),
            "rate_weight": self.rate_weight,
            "pace_weight": self.pace_weight,
            "target": asdict(self.target),
            "more_makes": list(self.more_makes),
            "longer": self.longer,
            "pilot": self.pilot,
        }
        if landed is not None:
            missed = gap(landed, self.target)
            whole["landed"] = asdict(landed)
            whole["gap"] = asdict(missed)
            whole["flagged"] = max(abs(missed.home), abs(missed.away)) > FLAGGED_AT
        return whole


def bottom_up(sims: Simulations) -> Figures:
    """The scoring rates and pace of a block of simulated games: each team's points over its
    possessions, both summed over the games, and the possessions a team has on average."""
    if sims.possessions is None:
        raise ValueError("The simulated games have no possessions counted, so they give no rate.")
    possessions = sims.possessions.astype(float).sum(axis=2).sum(axis=0)
    points = sims.points.astype(float).sum(axis=0)
    rates = 100 * points / np.maximum(possessions, 1.0)
    return Figures(float(rates[0]), float(rates[1]), float(possessions.mean() / sims.games))


def top_down(context: Context) -> Figures | None:
    """The scoring rates and pace the team anchors give a game, as stage 1 has them. None where the
    context lacks an anchor."""
    scores = team_scores(context)
    if scores is None or scores.possessions <= 0:
        return None
    return Figures(
        100 * scores.home / scores.possessions, 100 * scores.away / scores.possessions, scores.possessions
    )


def blend(bottom: Figures, top: Figures, rate_weight: float, pace_weight: float) -> Figures:
    """The target: the bottom-up figures moved toward the top-down ones by the weights, 0 leaving
    them where they are and 1 taking them all the way."""
    return Figures(
        bottom.home + rate_weight * (top.home - bottom.home),
        bottom.away + rate_weight * (top.away - bottom.away),
        bottom.pace + pace_weight * (top.pace - bottom.pace),
    )


def levers(
    bottom: Figures, target: Figures, points_per_log_odds: float, possessions_per_log_odds: float = 0.0
) -> tuple[np.ndarray, np.ndarray]:
    """What moves a run from the bottom-up figures to the target: by team, what is added to the log
    odds of its attempts going in, and what the length of its chances is multiplied by.

    ``points_per_log_odds`` is what moving every attempt's log odds by 1 adds to a team's points
    for each possession, and ``possessions_per_log_odds`` what moving both teams' by 1 adds to a
    team's possessions: more makes leave fewer second chances, so a possession ends sooner. The
    length's scale is set against the pace the makes leave."""
    more_makes = np.array([target.home - bottom.home, target.away - bottom.away]) / 100 / points_per_log_odds
    paced = bottom.pace + possessions_per_log_odds * float(more_makes.mean())
    longer = np.full(2, paced / target.pace if target.pace > 0 else 1.0)
    return more_makes, longer


def gap(landed: Figures, target: Figures) -> Figures:
    """How far a run landed from its target, landed less target."""
    return Figures(landed.home - target.home, landed.away - target.away, landed.pace - target.pace)
