"""The stage 2 gate: does the stint simulator beat stage 1, with its ranges where they should be?

The design is in the Backtest and scoring tab, under "Stage sign-off": stage 2 "beats stage 1 on
mean absolute error for minutes and player statistics. The 50 and 80 percent ranges cover within 3
percentage points of their stated rates. Margin and total scores, and prop log loss against the
closing line, are no worse than stage 1." Under "Scores by target", from stage 2 on the primary score
of minutes, player statistics, margins and totals is CRPS. What was chosen is in
docs/decisions/2026-12-13-the-stage-2-gate.md and docs/decisions/2026-12-14-the-stage-2-audit.md.

``swish backtest simulator`` collects, for each player who played in each game it walks, stage 1's
line if he plays (``swish.models.player_lines``) beside stage 2's average over the simulated games
he entered and what happened, the CRPS of each stage's simulated games he entered, and his chance of
a double-double and of a triple-double (``swish.pricer.milestones``). ``gate_of`` then scores them:

- **No worse than stage 1:** for minutes and each statistic, the absolute miss of stage 2's average
  against stage 1's line, and the CRPS of each stage's range, with the game dates resampled. The
  design asks that stage 2 beat stage 1 on the miss. Since each player is anchored to stage 1's
  line (``swish.simulator.anchor``) the bar is that it is no worse, within a margin: worse by no
  more than ``NO_WORSE_MARGIN`` of stage 1's in 95 percent of the resamples (``no_worse``). How
  often it is better is shown beside it.
- **Ranges:** stage 2's share inside the middle 50 and 80 percent, within 3 points of 50% and 80%,
  for minutes, each statistic, the margin and the total.
- **No worse on margins and totals:** each game's simulated margin and total against stage 1's, by
  the absolute miss of the average and by CRPS, with the same bar.
- **Prop log loss against the closing line** needs the pricer's props and the market's closing
  lines, and neither is built. It is reported as not scored, and a gate with a verdict not scored
  is incomplete, never passed.

Double-doubles and triple-doubles are scored by log loss and by how often they happened in bands
of the chance, beside a reference that knows only how often each player has reached one: his rate
over the season's games before the day, every one of them and not only those walked, pulled toward
the league's rate of the season before by ``PRIOR_GAMES``.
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
    "COVERAGE_TOLERANCE",
    "FAILED",
    "INCOMPLETE",
    "NO_WORSE_MARGIN",
    "PASSED",
    "Gate",
    "GateRows",
    "Verdict",
    "add_game",
    "gate_of",
    "learn",
    "no_worse",
    "reached",
]

# How much worse than stage 1's a score may be and still be no worse, as a share of stage 1's: Liam's
# choice of 2026-12-14, in docs/decisions/2026-12-14-the-players-anchor.md.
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
# What a gate says: every verdict passed, one failed, or none failed and one couldn't be scored.
PASSED, FAILED, INCOMPLETE = "passed", "failed", "incomplete"


@dataclass
class GateRows:
    """What the season check collects for the gate. ``lines`` has, by minutes or statistic, each
    date's absolute misses under stage 2 (``players``) and stage 1 (``league``), and ``ranged`` the
    same for the CRPS of each stage's range. ``games`` has the absolute misses of the margin and
    the total, and ``ranged`` their CRPS too. ``milestones`` has, for double-doubles and
    triple-doubles, each player-game's date, stage 2's chance, the reference's chance and whether it
    happened. ``seen`` counts, by season and player, his games and double-doubles and triple-doubles
    before the day being scored, for the reference, and ``league`` the league's by season."""

    lines: dict[str, Draw] = field(default_factory=lambda: defaultdict(Draw))
    ranged: dict[str, Draw] = field(default_factory=lambda: defaultdict(Draw))
    games: dict[str, Draw] = field(default_factory=lambda: defaultdict(Draw))
    milestones: dict[str, list[tuple[date, float, float, bool]]] = field(
        default_factory=lambda: {"double_double": [], "triple_double": []}
    )
    seen: dict[tuple[int, int], list[int]] = field(default_factory=lambda: defaultdict(lambda: [0, 0, 0]))
    league: dict[int, list[int]] = field(default_factory=lambda: defaultdict(lambda: [0, 0, 0]))


def reached(counts: Sequence[float | None]) -> int:
    """How many of the five categories, points, rebounds, assists, steals and blocks in that order,
    reached 10."""
    return sum(1 for count in counts if count is not None and count >= DOUBLE)


def learn(rows: GateRows, season: int, player_id: int, counts: Sequence[float | None]) -> None:
    """Count one game a player played into the reference: his points, rebounds, assists, steals and
    blocks in that order. The season check counts every game of a season before the day it scores,
    whether it walks it or not, and none of the day's own."""
    count = reached(counts)
    for kept in (rows.seen[season, player_id], rows.league[season]):
        kept[0], kept[1], kept[2] = kept[0] + 1, kept[1] + (count >= 2), kept[2] + (count >= 3)


def _reference(rows: GateRows, season: int, player_id: int) -> tuple[float, float]:
    """His rate of double-doubles and of triple-doubles over the season's games before, pulled
    toward the league's rate of the season before, or of this one's games so far where there was
    none."""
    games, doubles, triples = rows.seen.get((season, player_id), [0, 0, 0])
    before = rows.league.get(season - 1, [0, 0, 0])
    league_games, league_doubles, league_triples = before if before[0] else rows.league.get(season, [0, 0, 0])
    base = [(done / league_games) if league_games else 0.0 for done in (league_doubles, league_triples)]
    return (
        (doubles + PRIOR_GAMES * base[0]) / (games + PRIOR_GAMES),
        (triples + PRIOR_GAMES * base[1]) / (games + PRIOR_GAMES),
    )


def add_game(
    rows: GateRows,
    day: date,
    season: int,
    stage_1: Sequence[PlayerLine],
    simulated: dict[tuple[int, int], tuple[float, dict[str, float]]],
    milestones: Sequence[Milestone],
    results: Sequence[tuple],
    scores: tuple[float, float, float, float, float, float] | None,
    ranged: dict[str, list[tuple[float, float]]] | None = None,
) -> None:
    """Add one game. ``simulated`` has, by team and player, stage 2's average minutes and counts
    over the simulated games he entered. ``results`` are the players' real lines as
    ``PLAYER_RESULTS`` gives them. ``scores`` are the real margin and total, stage 2's average
    margin and total, and stage 1's, in that order. ``ranged`` has, by minutes, statistic, margin or
    total, the CRPS of stage 2's range and of stage 1's for each player or game scored. The
    reference for the double-doubles is what ``learn`` was told before the day."""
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
            reference = _reference(rows, season, int(player_id))
            rows.milestones["double_double"].append((day, mine.double_double, reference[0], count >= 2))
            rows.milestones["triple_double"].append((day, mine.triple_double, reference[1], count >= 3))
    if scores is not None:
        margin, total, simulated_margin, simulated_total, first_margin, first_total = scores
        rows.games["margin"].add_losses(day, abs(simulated_margin - margin), abs(first_margin - margin))
        rows.games["total"].add_losses(day, abs(simulated_total - total), abs(first_total - total))
    for name, pairs in (ranged or {}).items():
        for second_crps, first_crps in pairs:
            rows.ranged[name].add_losses(day, second_crps, first_crps)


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
    def status(self) -> str:
        """``FAILED`` where a verdict failed, else ``INCOMPLETE`` where one couldn't be scored,
        else ``PASSED``."""
        if any(one.passed is False for one in self.verdicts):
            return FAILED
        return INCOMPLETE if any(one.passed is None for one in self.verdicts) else PASSED

    @property
    def passed(self) -> bool:
        """Whether every verdict was scored and passed."""
        return self.status == PASSED


def no_worse(compared: Compared) -> bool:
    """Whether a new version is no worse than the old: worse by no more than ``NO_WORSE_MARGIN`` of
    the old's loss in 95 percent of the resamples, the high end of their middle 90 percent. So a
    version has to show it is within the margin, and a sample too small to show it fails."""
    return compared.high <= NO_WORSE_MARGIN * compared.old


def _no_worse_verdict(what: str, compared: Compared | None, places: int) -> Verdict:
    if compared is None:
        return Verdict(what, "nothing to score", None)
    allowed = NO_WORSE_MARGIN * compared.old
    return Verdict(
        what,
        f"{compared.new:.{places}f} against {compared.old:.{places}f}, {compared.difference:+.{places}f} "
        f"({compared.low:+.{places}f} to {compared.high:+.{places}f}), better in {compared.wins:.1%}, "
        f"allowed {allowed:+.{places}f}",
        no_worse(compared),
    )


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
    """The gate from what the season check collected, with stage 2's coverage of minutes, each
    statistic, the margin and the total: the counts inside the middle 50 and 80 percent and how many
    were placed."""
    verdicts = []
    for name in ("minutes", *STATS):
        compared = rows.lines[name].compared() if name in rows.lines else None
        verdicts.append(_no_worse_verdict(f"{name}: no worse than stage 1", compared, 3))
        compared = rows.ranged[name].compared() if name in rows.ranged else None
        verdicts.append(_no_worse_verdict(f"{name}: CRPS no worse than stage 1", compared, 3))
    for name, (fifty, eighty, placed) in coverage.items():
        if not placed:
            verdicts.append(Verdict(f"{name}: ranges", "nothing placed", None))
            continue
        shares = (fifty / placed, eighty / placed)
        verdicts.append(
            Verdict(
                f"{name}: ranges",
                f"middle 50 holds {shares[0]:.1%}, middle 80 holds {shares[1]:.1%}, of {placed:,}",
                abs(shares[0] - 0.5) <= COVERAGE_TOLERANCE and abs(shares[1] - 0.8) <= COVERAGE_TOLERANCE,
            )
        )
    for name in ("margin", "total"):
        compared = rows.games[name].compared() if name in rows.games else None
        verdicts.append(_no_worse_verdict(f"{name}: no worse than stage 1", compared, 2))
        compared = rows.ranged[name].compared() if name in rows.ranged else None
        verdicts.append(_no_worse_verdict(f"{name}: CRPS no worse than stage 1", compared, 2))
    verdicts.append(
        Verdict(
            "prop log loss against the closing line",
            "not scored: the pricer's props and the closing lines aren't built",
            None,
        )
    )
    milestones = {name: _milestones(found) for name, found in rows.milestones.items()}
    return Gate(tuple(verdicts), milestones)
