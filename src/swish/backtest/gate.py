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
- **Prop log loss against the closing line:** for each player who played and each standard prop
  the pricer read at the close (``swish.backtest.market``), the chance of the over at the closing
  line given no push, from stage 2's simulated games and from stage 1's, scored by log loss against
  what happened, with the same bar. The closing line's own log loss is shown beside them: the
  design's score is the model's less the market's, on the same props, and stage 2 is held to
  stage 1's on it. Pushes are left out and counted. Without closing props, as in a working copy
  whose closes the pricer hasn't read, it is not scored, and a gate with a verdict not scored is
  incomplete, never passed.

The same closes give the market weight test (``swish.pricer.blend``): for each market, the results
fitted on the market's log odds and stage 2's together. A model weight clearly above zero, its
middle 90 percent over resamples of the dates above zero, says the model knows something the
market doesn't, and the blend weight is the share of the model that gives the lowest log loss, the
number ``config/pricer.toml`` takes.

Double-doubles and triple-doubles are scored by log loss and by how often they happened in bands
of the chance, beside a reference that knows only how often each player has reached one: his rate
over the season's games before the day, every one of them and not only those walked, pulled toward
the league's rate of the season before by ``PRIOR_GAMES``.
"""

import math
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date

import numpy as np

from swish.backtest.draws import Draw
from swish.backtest.fourth_quarter import Fourths
from swish.backtest.market import Closing
from swish.backtest.scoring import SEED, Compared
from swish.models import PlayerLine
from swish.pricer.blend import EDGE, fit_weight, weight_test
from swish.pricer.milestones import DOUBLE, Milestone
from swish.pricer.model import MARGIN, TOTAL, Priced, side_of
from swish.pricer.settle import ABOVE
from swish.pricer.stats import COMBINATIONS

__all__ = [
    "AGAINST_BEFORE",
    "BANDS",
    "BEFORE_CLOSE",
    "COVERAGE_TOLERANCE",
    "FAILED",
    "INCOMPLETE",
    "NEW_CLOSE",
    "NO_WORSE_MARGIN",
    "PASSED",
    "WEIGHT_RESAMPLES",
    "Gate",
    "GateRows",
    "Verdict",
    "Weighed",
    "add_closing",
    "add_game",
    "gate_of",
    "learn",
    "no_worse",
    "no_worse_verdict",
    "player_verdicts",
    "prop_verdict",
    "range_verdicts",
    "reached",
    "real_lines",
    "scored_beside",
    "weighed",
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
# The statistics a line is scored on, by their names in stage 1's lines, in the real results' order
# after the seconds.
STATS = ("points", "rebounds", "assists", "threes", "steals", "blocks", "turnovers")
# What a gate says: every verdict passed, one failed, or none failed and one couldn't be scored.
PASSED, FAILED, INCOMPLETE = "passed", "failed", "incomplete"
# The props' log losses, each pair on the same props: the stage's own against those of the stage
# before it, which the gate holds, and each of the two against the closing line's. At this gate the
# two are stages 2 and 1, and at the stage 3 gate (``swish.backtest.stage3_gate``) stages 3 and 2.
AGAINST_BEFORE, NEW_CLOSE, BEFORE_CLOSE = "new, before", "new, close", "before, close"
# A player's real line by the names of market.markets, in ``PLAYER_RESULTS``'s order after the
# seconds.
_REAL_STATS = ("points", "rebounds", "assists", "threes_made", "steals", "blocks", "turnovers")
# How many times the dates are resampled for the range of the model's weight. Each is a fit, so
# fewer than a loss's.
WEIGHT_RESAMPLES = 200


@dataclass
class GateRows:
    """What the season check collects for the gate. ``lines`` has, by minutes or statistic, each
    date's absolute misses under stage 2 (``players``) and stage 1 (``league``), and ``ranged`` the
    same for the CRPS of each stage's range. ``games`` has the absolute misses of the margin and
    the total, and ``ranged`` their CRPS too. ``milestones`` has, for double-doubles and
    triple-doubles, each player-game's date, stage 2's chance, the reference's chance and whether it
    happened. ``seen`` counts, by season and player, his games and double-doubles and triple-doubles
    before the day being scored, for the reference, and ``league`` the league's by season.
    ``props`` has each date's log losses of the props at the close, by the pair compared
    (``AGAINST_BEFORE``, ``NEW_CLOSE`` and ``BEFORE_CLOSE``). ``markets`` has, by market, each
    closing line's date, stage 2's chance of its first side, the market's and whether it won, for
    the market weight test, and ``pushes`` the lines that pushed, which neither scores. ``thin``
    counts by market the closing lines of a thin market, which only the comparison of stage 2 with
    stage 1 scores. ``fourths`` has the fourth quarters, which stage 1 doesn't play, so only two
    later versions are scored on them. The stage 3 gate collects the same with stage 3 where this
    says stage 2, and stage 2 where it says stage 1."""

    lines: dict[str, Draw] = field(default_factory=lambda: defaultdict(Draw))
    ranged: dict[str, Draw] = field(default_factory=lambda: defaultdict(Draw))
    games: dict[str, Draw] = field(default_factory=lambda: defaultdict(Draw))
    milestones: dict[str, list[tuple[date, float, float, bool]]] = field(
        default_factory=lambda: {"double_double": [], "triple_double": []}
    )
    seen: dict[tuple[int, int], list[int]] = field(default_factory=lambda: defaultdict(lambda: [0, 0, 0]))
    league: dict[int, list[int]] = field(default_factory=lambda: defaultdict(lambda: [0, 0, 0]))
    props: dict[str, Draw] = field(default_factory=lambda: defaultdict(Draw))
    markets: dict[str, list[tuple[date, float, float, bool]]] = field(
        default_factory=lambda: defaultdict(list)
    )
    pushes: Counter[str] = field(default_factory=Counter)
    thin: Counter[str] = field(default_factory=Counter)
    fourths: Fourths = field(default_factory=Fourths)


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


def real_lines(results: Sequence[tuple]) -> dict[int, dict[str, float]]:
    """By player, what he did by the names of market.markets: each statistic of ``PLAYER_RESULTS``,
    the sums the books post props on, and 1 or 0 for a double-double and a triple-double. A count
    the box score doesn't have is left out, and so is every sum made of it."""
    found: dict[int, dict[str, float]] = {}
    for _game_id, _team_id, player_id, _seconds, *counts in results:
        line = {
            name: float(count) for name, count in zip(_REAL_STATS, counts, strict=True) if count is not None
        }
        for name, parts in COMBINATIONS.items():
            if all(part in line for part in parts):
                line[name] = math.fsum(line[part] for part in parts)
        categories = [line.get(name) for name in ("points", "rebounds", "assists", "steals", "blocks")]
        if all(count is not None for count in categories):
            count = reached(categories)
            line["double_double"], line["triple_double"] = float(count >= 2), float(count >= 3)
        found[int(player_id)] = line
    return found


def _chance(model: Priced, closing: Closing) -> float | None:
    """A stage's chance of a closing line given no push, held half a simulated game from 0 and 1: a
    side none of a hundred games won has a chance of 1 in 200, not none, so one game the other way
    costs a log loss of 5.3 and not 9.2."""
    shares = model.shares(closing.market, closing.player_id, closing.outcome, closing.line)
    if shares is None or not shares.decided:
        return None
    edge = 0.5 / shares.decided
    return min(max(shares.wins / shares.decided, edge), 1 - edge)


def add_closing(
    rows: GateRows,
    day: date,
    closing: Sequence[Closing],
    stage_2: Priced,
    stage_1: Priced | None,
    players: dict[int, dict[str, float]],
    margin_total: tuple[float, float] | None,
) -> None:
    """Add one game's closing lines: each game line and each prop of a player who played (``players``,
    as ``real_lines`` gives them), settled on what happened. Stage 2's chance of each and the
    market's go to the market weight test, and where stage 1 prices a prop too, the log losses of
    both stages and the closing line's go to the gate. A line that pushed is counted and left out.

    A thin market's chance is fewer than three books', often one shaded book's, and is no measure of
    the market: its line is scored for stage 2 against stage 1 alone, both stages being held to the
    same line, and it is counted and left out of the closing line's losses and the weight test."""
    real = {} if margin_total is None else {MARGIN: margin_total[0], TOTAL: margin_total[1]}
    for one in closing:
        market = one.market
        if market.is_player:
            value = None if one.player_id is None else players.get(one.player_id, {}).get(market.stat_name)
        else:
            value = real.get(market.stat_name)
        if value is None:
            continue
        side, at = side_of(market, one.outcome, one.line)
        second = _chance(stage_2, one)
        if second is None:
            continue
        if value == at:
            rows.pushes[market.market_key] += 1
            continue
        won = value > at if side == ABOVE else value < at
        if one.is_thin:
            rows.thin[market.market_key] += 1
        else:
            rows.markets[market.market_key].append((day, second, one.chance, won))
        first = _chance(stage_1, one) if stage_1 is not None and market.is_player else None
        if first is None:
            continue
        losses = _log_loss(second, won), _log_loss(first, won), _log_loss(one.chance, won)
        rows.props[AGAINST_BEFORE].add_losses(day, losses[0], losses[1])
        if not one.is_thin:
            rows.props[NEW_CLOSE].add_losses(day, losses[0], losses[2])
            rows.props[BEFORE_CLOSE].add_losses(day, losses[1], losses[2])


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
class Weighed:
    """The market weight test of one market: how many closing lines and how many pushed, the log
    loss of stage 2's chances and of the market's, the market's and the model's weights fitted
    together, the middle 90 percent of the model's over resamples of the dates, and the blend
    weight, the share of the model from 0 to 1 that gives the lowest log loss."""

    rows: int
    pushes: int
    model_loss: float
    market_loss: float
    market_weight: float
    model_weight: float
    low: float
    high: float
    blend: float

    @property
    def knows_more(self) -> bool:
        """Whether the model's weight is clearly above zero: the low end of its range is."""
        return self.low > 0


def weighed(
    rows: Sequence[tuple[date, float, float, bool]],
    pushes: int = 0,
    resamples: int = WEIGHT_RESAMPLES,
    seed: int = SEED,
) -> Weighed | None:
    """The market weight test of one market's closing lines, or None without any. Lines from one
    night move together, so whole dates are drawn, never single lines."""
    if not rows:
        return None
    model = np.array([one[1] for one in rows], dtype=float)
    market = np.array([one[2] for one in rows], dtype=float)
    won = np.array([one[3] for one in rows], dtype=bool)
    weights = weight_test(model, market, won)
    days: defaultdict[date, list[int]] = defaultdict(list)
    for at, one in enumerate(rows):
        days[one[0]].append(at)
    by_day = [np.array(found) for _, found in sorted(days.items())]
    found = [weights[1]]
    if len(by_day) > 1:
        random = np.random.default_rng(seed)
        found = []
        for _ in range(resamples):
            chosen = np.concatenate([by_day[at] for at in random.integers(0, len(by_day), len(by_day))])
            found.append(weight_test(model[chosen], market[chosen], won[chosen])[1])
    low, high = np.quantile(found, [0.05, 0.95])
    losses = [
        (_log_loss(mine, happened), _log_loss(theirs, happened))
        for mine, theirs, happened in zip(model, market, won, strict=True)
    ]
    return Weighed(
        len(rows),
        pushes,
        math.fsum(one[0] for one in losses) / len(losses),
        math.fsum(one[1] for one in losses) / len(losses),
        weights[0],
        weights[1],
        float(low),
        float(high),
        fit_weight(model, market, won),
    )


@dataclass(frozen=True)
class Gate:
    """The gate's verdicts in order, the two milestones scored, the props' log losses against the
    closing line's by stage (``NEW_CLOSE`` and ``BEFORE_CLOSE``), the market weight test
    by market, and the closing lines of thin markets left out of both, by market."""

    verdicts: tuple[Verdict, ...]
    milestones: dict[str, Milestones]
    closing: dict[str, Compared] = field(default_factory=dict)
    weights: dict[str, Weighed] = field(default_factory=dict)
    thin: dict[str, int] = field(default_factory=dict)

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


def no_worse_verdict(what: str, compared: Compared | None, places: int) -> Verdict:
    """The verdict that holds a score to ``no_worse``."""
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
    held = min(max(chance, EDGE), 1 - EDGE)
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


def player_verdicts(rows: GateRows, before: str) -> list[Verdict]:
    """Minutes and each statistic, by the absolute miss and by CRPS, no worse than ``before``, the
    stage they are held to."""
    verdicts = []
    for name in ("minutes", *STATS):
        compared = rows.lines[name].compared() if name in rows.lines else None
        verdicts.append(no_worse_verdict(f"{name}: no worse than {before}", compared, 3))
        compared = rows.ranged[name].compared() if name in rows.ranged else None
        verdicts.append(no_worse_verdict(f"{name}: CRPS no worse than {before}", compared, 3))
    return verdicts


def range_verdicts(coverage: dict[str, tuple[int, int, int]]) -> list[Verdict]:
    """Each range's coverage against its stated rate, from the counts inside the middle 50 and 80
    percent and how many were placed."""
    verdicts = []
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
    return verdicts


def prop_verdict(rows: GateRows, before: str) -> Verdict:
    """The props' log loss at the closing line, no worse than ``before``'s on the same props."""
    what = f"props: log loss no worse than {before}"
    compared = rows.props[AGAINST_BEFORE].compared() if AGAINST_BEFORE in rows.props else None
    if compared is None:
        return Verdict(what, "nothing to score: no closing props the pricer read", None)
    return no_worse_verdict(what, compared, 4)


def scored_beside(
    rows: GateRows,
) -> tuple[dict[str, Milestones], dict[str, Compared], dict[str, Weighed], dict[str, int]]:
    """What a gate shows beside its verdicts and doesn't hold: the milestones, the props against the
    closing line, the market weight test, and the closing lines of thin markets."""
    milestones = {name: _milestones(found) for name, found in rows.milestones.items()}
    closing = {
        name: found
        for name in (NEW_CLOSE, BEFORE_CLOSE)
        if name in rows.props and (found := rows.props[name].compared()) is not None
    }
    weights = {
        market_key: weight
        for market_key, lines in sorted(rows.markets.items())
        if (weight := weighed(lines, rows.pushes.get(market_key, 0))) is not None
    }
    return milestones, closing, weights, dict(sorted(rows.thin.items()))


def gate_of(rows: GateRows, coverage: dict[str, tuple[int, int, int]]) -> Gate:
    """The gate from what the season check collected, with stage 2's coverage of minutes, each
    statistic, the margin and the total: the counts inside the middle 50 and 80 percent and how many
    were placed."""
    verdicts = [*player_verdicts(rows, "stage 1"), *range_verdicts(coverage)]
    for name in ("margin", "total"):
        compared = rows.games[name].compared() if name in rows.games else None
        verdicts.append(no_worse_verdict(f"{name}: no worse than stage 1", compared, 2))
        compared = rows.ranged[name].compared() if name in rows.ranged else None
        verdicts.append(no_worse_verdict(f"{name}: CRPS no worse than stage 1", compared, 2))
    verdicts.append(prop_verdict(rows, "stage 1"))
    return Gate(tuple(verdicts), *scored_beside(rows))
