"""The stage 3 gate: does the possession simulator beat stage 2 where it should, and nowhere lose?

The design is in the Backtest and scoring tab, under "Stage sign-off": stage 3 "beats stage 2 on
totals and on fourth-quarter scoring in close games, with no stage 2 score getting worse". What was
chosen is in docs/decisions/2026-12-22-the-stage-3-gate.md.

``swish backtest simulator --stage 3`` plays each game at stage 3 and again at stage 2, from the same
context and the same random numbers, and collects both in the ``GateRows`` the stage 2 gate uses,
with stage 3's losses in the new version's place and stage 2's in the old one's. ``stage3_gate_of``
then says:

- **Better on totals:** the CRPS of the simulated totals is lower than stage 2's in ``BETTER`` of the
  resamples of the game dates. CRPS is the design's primary score of a total from stage 2 on. The
  absolute miss of the average is held to no worse: the reconciliation puts both stages' averages
  near the same target, so it has little room to move.
- **Better on the fourth quarter of close games:** the points both teams score in the fourth, in the
  games within 8 points after the third (``swish.backtest.fourth_quarter``), by CRPS and by the
  absolute miss, each lower than stage 2's in ``BETTER`` of the resamples.
- **No worse:** minutes, each statistic and the margin, by the absolute miss and by CRPS, and the
  props' log loss at the closing line, by the stage 2 gate's own bar (``gate.no_worse``).
- **Ranges:** stage 3's middle 50 and 80 percent within 3 points of 50% and 80% for minutes, each
  statistic, the margin and the total, as at stage 2.

**What stage 2 is played with.** Stage 3 may ask for other weights of the reconciliation and other
nights than stage 2 was signed off with. Stage 2 is what stage 3 would replace, so it is played with
its own settings (``STAGE_2_SETTINGS``) whatever ``config/simulator.toml`` has come to hold.
"""

from dataclasses import dataclass, field

from swish.backtest.fourth_quarter import CLOSE, FourthScored, fourths_scored
from swish.backtest.gate import (
    Gate,
    GateRows,
    Verdict,
    no_worse_verdict,
    player_verdicts,
    prop_verdict,
    range_verdicts,
    scored_beside,
)
from swish.backtest.scoring import Compared
from swish.common import SimulatorSettings

__all__ = ["BETTER", "STAGE_2_SETTINGS", "Stage3Gate", "better", "stage3_gate_of", "stage_2_settings"]

# The share of resamples of the dates a score must be lower in to be better: the design's bar for a
# part of the model that isn't a candidate.
BETTER = 0.95
_BEFORE = "stage 2"

# What stage 2 was signed off with on 2022-25 and run live with from 2026-12-21, of the settings
# stage 3 may ask to be sized again: docs/decisions/2026-12-15-the-end-of-stage-2.md.
STAGE_2_SETTINGS = {
    "rate_weight": 0.7,
    "pace_weight": 0.8,
    "reconcile_points_per_log_odds": 0.44,
    "reconcile_possessions_per_log_odds": 5.0,
    "team_night_spread": 0.0,
    "game_pace_spread": 0.022,
    "game_night_spread": 4.85,
}


@dataclass(frozen=True)
class Stage3Gate(Gate):
    """The stage 3 gate's verdicts, and with them the fourth quarters of each set of games scored, by
    its name in ``fourth_quarter.SETS``, and how many games of each were left out for too few
    simulated games as close as the real one."""

    fourths: dict[str, FourthScored] = field(default_factory=dict)
    left_out: dict[str, int] = field(default_factory=dict)


def stage_2_settings(config: SimulatorSettings) -> SimulatorSettings:
    """The settings stage 2 is played with beside a stage 3 run of ``config``: its own, with the
    run's seed, blocks and pilots."""
    return config.model_copy(update=STAGE_2_SETTINGS)


def better(compared: Compared) -> bool:
    """Whether a new version is better than the old: a lower loss in ``BETTER`` of the resamples."""
    return compared.wins >= BETTER


def _better_verdict(what: str, compared: Compared | None, places: int) -> Verdict:
    if compared is None:
        return Verdict(what, "nothing to score", None)
    return Verdict(
        what,
        f"{compared.new:.{places}f} against {compared.old:.{places}f}, {compared.difference:+.{places}f} "
        f"({compared.low:+.{places}f} to {compared.high:+.{places}f}), better in {compared.wins:.1%}, "
        f"needs {BETTER:.0%}",
        better(compared),
    )


def stage3_gate_of(rows: GateRows, coverage: dict[str, tuple[int, int, int]]) -> Stage3Gate:
    """The gate from what the season check collected at stage 3, with stage 3's coverage as
    ``gate.gate_of`` takes stage 2's."""

    def compared(name: str, *, ranged: bool) -> Compared | None:
        kept = rows.ranged if ranged else rows.games
        return kept[name].compared() if name in kept else None

    fourths = fourths_scored(rows.fourths)
    close = fourths.get(CLOSE)
    verdicts = [
        _better_verdict("total: CRPS better than stage 2", compared("total", ranged=True), 2),
        _better_verdict("close 4th quarters: CRPS better", close.ranged if close else None, 3),
        _better_verdict("close 4th quarters: miss better", close.miss if close else None, 3),
        *player_verdicts(rows, _BEFORE),
        *range_verdicts(coverage),
        no_worse_verdict("margin: no worse than stage 2", compared("margin", ranged=False), 2),
        no_worse_verdict("margin: CRPS no worse than stage 2", compared("margin", ranged=True), 2),
        no_worse_verdict("total: no worse than stage 2", compared("total", ranged=False), 2),
        prop_verdict(rows, _BEFORE),
    ]
    milestones, closing, weights, thin = scored_beside(rows)
    return Stage3Gate(
        tuple(verdicts),
        milestones,
        closing,
        weights,
        thin,
        fourths,
        dict(sorted(rows.fourths.left_out.items())),
    )
