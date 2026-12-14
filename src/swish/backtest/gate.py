"""The stage 2 gate: does the stint simulator beat stage 1, with its ranges where they should be?

The design is in the Backtest and scoring tab, under "Stage sign-off": stage 2 "beats stage 1 on
mean absolute error for minutes and player statistics. The 50 and 80 percent ranges cover within 3
percentage points of their stated rates. Margin and total scores, and prop log loss against the
closing line, are no worse than stage 1." What was chosen is in
docs/decisions/2026-12-13-the-stage-2-gate.md.

``swish backtest simulator`` collects, for each player who played in each game it walks, stage 1's
line if he plays (``swish.models.player_lines``) beside stage 2's average over the simulated games
he entered and what happened, and his chance of a double-double and of a triple-double
(``swish.pricer.milestones``). ``gate_of`` then scores them:

- **No worse than stage 1:** for minutes and each statistic, the absolute miss of stage 2's average
  against stage 1's line, with the game dates resampled. The design asks that stage 2 beat stage 1
  here. Since each player is anchored to stage 1's line (``swish.simulator.anchor``) the bar is
  that it is no worse, within a margin: it fails only where it is worse by more than
  ``NO_WORSE_MARGIN`` of stage 1's miss in 95 percent of the resamples. With a few thousand
  players the resamples catch a difference of well under 1 percent, so without a margin "no worse"
  would ask that stage 2 land on stage 1 exactly. How often it is better is shown beside it.
- **Ranges:** stage 2's share inside the middle 50 and 80 percent, within 3 points of 50% and 80%.
- **No worse on margins and totals:** each game's simulated average against stage 1's projection,
  by the absolute miss. No worse is not worse in 95 percent of the resamples.
- **Prop log loss against the closing line** needs the pricer's props and the market's closing
  lines, and neither is built, so it is reported as not scored.

Double-doubles and triple-doubles are scored by log loss and by how often they happened in bands
of the chance, beside a reference that knows only how often each player has reached one: his rate
over the season's games before, pulled toward the league's by ``PRIOR_GAMES``.
"""

import math
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date

import numpy as np

from swish.backtest.draws import Draw
from swish.backtest.scoring import Compared
from swish.models import PlayerLine
from swish.pricer.milestones import DOUBLE, Milestone

__all__ = [
    "BANDS",
    "BEATS",
    "COVERAGE_TOLERANCE",
    "NO_WORSE_MARGIN",
    "Gate",
    "GateRows",
    "Verdict",
    "add_game",
    "gate_of",
    "reached",
]

# The bar: better in this share of the resamples of the dates.
BEATS = 0.95
# How much worse than stage 1's an average's miss may be and still be no worse, as a share of stage
# 1's: Liam's choice of 2026-12-14, in docs/decisions/2026-12-14-the-players-anchor.md.
NO_WORSE_MARGIN = 0.01
# How far a range's coverage may be from its stated rate, in shares.
COVERAGE_TOLERANCE = 0.03
# The bands of the chance a double-double or triple-double is shown by.
BANDS = (0.0, 0.02, 0.1, 0.25, 0.5, 0.75)
# The reference's pull toward the league's rate, in games.
PRIOR_GAMES = 10
# A chance is held this far from 0 and 1 in a log loss.
_EDGE = 1e-4
# The statistics a line is scored on, by their names in stage 1's lines, in the real results' order
# after the seconds.
STATS = ("points", "rebounds", "assists", "threes", "steals", "blocks", "turnovers")


@dataclass
class GateRows:
    """What the season check collects for the gate. ``lines`` has, by minutes or statistic, each
    date's absolute misses under stage 2 (``players``) and stage 1 (``league``). ``games`` has the
    same for the margin and the total. ``milestones`` has, for double-doubles and triple-doubles,
    each player-game's date, stage 2's chance, the reference's chance and whether it happened.
    ``seen`` counts each player's games and double-doubles and triple-doubles before, for the
    reference, and ``league`` the league's."""

    lines: dict[str, Draw] = field(default_factory=lambda: defaultdict(Draw))
    games: dict[str, Draw] = field(default_factory=lambda: defaultdict(Draw))
    milestones: dict[str, list[tuple[date, float, float, bool]]] = field(
        default_factory=lambda: {"double_double": [], "triple_double": []}
    )
    seen: dict[int, list[int]] = field(default_factory=lambda: defaultdict(lambda: [0, 0, 0]))
    league: list[int] = field(default_factory=lambda: [0, 0, 0])


def reached(counts: Sequence[float | None]) -> int:
    """How many of the five categories, points, rebounds, assists, steals and blocks in that order,
    reached 10."""
    return sum(1 for count in counts if count is not None and count >= DOUBLE)


def _reference(rows: GateRows, player_id: int) -> tuple[float, float]:
    games, doubles, triples = rows.seen[player_id]
    league_games, league_doubles, league_triples = rows.league
    base = [(done / league_games) if league_games else 0.0 for done in (league_doubles, league_triples)]
    return (
        (doubles + PRIOR_GAMES * base[0]) / (games + PRIOR_GAMES),
        (triples + PRIOR_GAMES * base[1]) / (games + PRIOR_GAMES),
    )


def add_game(
    rows: GateRows,
    day: date,
    stage_1: Sequence[PlayerLine],
    simulated: dict[tuple[int, int], tuple[float, dict[str, float]]],
    milestones: Sequence[Milestone],
    results: Sequence[tuple],
    scores: tuple[float, float, float, float, float, float] | None,
) -> None:
    """Add one game. ``simulated`` has, by team and player, stage 2's average minutes and counts
    over the simulated games he entered. ``results`` are the players' real lines as
    ``PLAYER_RESULTS`` gives them. ``scores`` are the real margin and total, stage 2's average
    margin and total, and stage 1's, in that order."""
    lines = {(one.team_id, one.player_id): one for one in stage_1}
    chances = {(one.team_id, one.player_id): one for one in milestones}
    for _game_id, team_id, player_id, seconds, *counts in results:
        key = (int(team_id), int(player_id))
        first, second = lines.get(key), simulated.get(key)
        real = dict(zip(STATS, counts, strict=True))
        if first is not None and second is not None:
            minutes = float(seconds) / 60
            rows.lines["minutes"].add_losses(day, abs(second[0] - minutes), abs(first.minutes - minutes))
            for stat in STATS:
                expected = first.counts.get(stat)
                if expected is None or real[stat] is None or stat not in second[1]:
                    continue
                happened = float(real[stat])
                rows.lines[stat].add_losses(day, abs(second[1][stat] - happened), abs(expected - happened))
        categories = [real["points"], real["rebounds"], real["assists"], real["steals"], real["blocks"]]
        count = reached(categories)
        mine = chances.get(key)
        if mine is not None and mine.double_double is not None and mine.triple_double is not None:
            reference = _reference(rows, int(player_id))
            rows.milestones["double_double"].append((day, mine.double_double, reference[0], count >= 2))
            rows.milestones["triple_double"].append((day, mine.triple_double, reference[1], count >= 3))
        seen = rows.seen[int(player_id)]
        seen[0], seen[1], seen[2] = seen[0] + 1, seen[1] + (count >= 2), seen[2] + (count >= 3)
        rows.league[0], rows.league[1], rows.league[2] = (
            rows.league[0] + 1, rows.league[1] + (count >= 2), rows.league[2] + (count >= 3),
        )  # fmt: skip
    if scores is not None:
        margin, total, simulated_margin, simulated_total, first_margin, first_total = scores
        rows.games["margin"].add_losses(day, abs(simulated_margin - margin), abs(first_margin - margin))
        rows.games["total"].add_losses(day, abs(simulated_total - total), abs(first_total - total))


@dataclass(frozen=True)
class Verdict:
    """One line of the gate: what is held, the numbers, and whether it passes. ``passed`` is None
    where it couldn't be scored."""

    what: str
    shown: str
    passed: bool | None


@dataclass(frozen=True)
class Milestones:
    """A double-double or triple-double scored: how many player-games, the log loss of stage 2 and
    of the reference with the dates resampled, and by band of stage 2's chance, how many, the
    average chance and how often it happened."""

    rows: int
    compared: Compared | None
    bands: tuple[tuple[float, int, float, float], ...]


@dataclass(frozen=True)
class Gate:
    """The gate's verdicts in order, and the two milestones scored."""

    verdicts: tuple[Verdict, ...]
    milestones: dict[str, Milestones]

    @property
    def passed(self) -> bool:
        return all(one.passed is not False for one in self.verdicts)


def _log_loss(chance: float, happened: bool) -> float:
    held = min(max(chance, _EDGE), 1 - _EDGE)
    return -math.log(held if happened else 1 - held)


def _milestones(rows: list[tuple[date, float, float, bool]]) -> Milestones:
    draw = Draw()
    for day, chance, reference, happened in rows:
        draw.add_losses(day, _log_loss(chance, happened), _log_loss(reference, happened))
    chances = np.array([one[1] for one in rows], dtype=float).reshape(-1)
    outcomes = np.array([one[3] for one in rows], dtype=float).reshape(-1)
    band = np.searchsorted(BANDS, chances, side="right") - 1
    shown = []
    for at, low in enumerate(BANDS):
        mine = band == at
        if mine.any():
            shown.append((low, int(mine.sum()), float(chances[mine].mean()), float(outcomes[mine].mean())))
    return Milestones(len(rows), draw.compared(), tuple(shown))


def gate_of(rows: GateRows, coverage: dict[str, tuple[int, int, int]]) -> Gate:
    """The gate from what the season check collected, with stage 2's coverage of minutes and each
    statistic: the counts inside the middle 50 and 80 percent and how many were placed."""
    verdicts = []
    for name in ("minutes", *STATS):
        compared = rows.lines[name].compared() if name in rows.lines else None
        if compared is None:
            verdicts.append(Verdict(f"{name}: no worse than stage 1", "nothing to score", None))
            continue
        verdicts.append(
            Verdict(
                f"{name}: no worse than stage 1",
                f"{compared.new:.3f} against {compared.old:.3f}, {compared.difference:+.3f} "
                f"({compared.low:+.3f} to {compared.high:+.3f}), better in {compared.wins:.1%}, "
                f"allowed {NO_WORSE_MARGIN * compared.old:+.3f}",
                # The low end of the middle 90 percent of the resamples is where 95 percent are worse.
                compared.low <= NO_WORSE_MARGIN * compared.old,
            )
        )
    for name, (fifty, eighty, placed) in coverage.items():
        if not placed:
            verdicts.append(Verdict(f"{name}: ranges", "nothing placed", None))
            continue
        shares = (fifty / placed, eighty / placed)
        verdicts.append(
            Verdict(
                f"{name}: ranges",
                f"middle 50 holds {shares[0]:.1%}, middle 80 holds {shares[1]:.1%}",
                abs(shares[0] - 0.5) <= COVERAGE_TOLERANCE and abs(shares[1] - 0.8) <= COVERAGE_TOLERANCE,
            )
        )
    for name in ("margin", "total"):
        compared = rows.games[name].compared() if name in rows.games else None
        if compared is None:
            verdicts.append(Verdict(f"{name}: no worse than stage 1", "nothing to score", None))
            continue
        verdicts.append(
            Verdict(
                f"{name}: no worse than stage 1",
                f"{compared.new:.2f} against {compared.old:.2f}, {compared.difference:+.2f} "
                f"({compared.low:+.2f} to {compared.high:+.2f}), worse in {1 - compared.wins:.1%}",
                1 - compared.wins < BEATS,
            )
        )
    verdicts.append(
        Verdict(
            "prop log loss against the closing line",
            "not scored: the pricer's props and the closing lines aren't built",
            None,
        )
    )
    milestones = {name: _milestones(found) for name, found in rows.milestones.items()}
    return Gate(tuple(verdicts), milestones)
