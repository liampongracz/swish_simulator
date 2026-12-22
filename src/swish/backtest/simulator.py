"""Stage 2's simulated games against the real ones: the checks of the simulator's steps S3 and S4.

The design is in the Simulator tab, under "Build steps and tests": step S3 passes when "average
simulated minutes match stage 1, and traced games pass the realism checks in the Minutes and
rotation tab", and step S4 when the possession model's steps have their scores, which their own
backtests give, and "coverage of the 50 and 80 percent ranges". What was chosen is in
docs/decisions/2026-12-13-stage-2-in-the-loop.md.

``walk_simulator`` walks the dates as every backtest does. Each game is played ``sims`` times by
``swish.simulator.simulate`` at stage 2 from its context at the run's cutoff, everything drawn,
with the league's rates of the season before for what no model of a player gives. Then:

- **The stage match.** Each player's average simulated minutes, over the games he is in uniform
  for and those he isn't, beside stage 1's expected minutes: his minutes if he plays times his
  chance of entering.
- **Realism.** The rotations of the first ``traced`` simulated games of each, beside the rotation
  each team really played, on the four things the Minutes and rotation tab names: how long the
  starting five play together, the substitutions, the spread of a spell's length and the time the
  two teammates who play together most share. All on the half-minute grid of regulation.
- **The league.** The figures of step S2 (``swish.simulator.league.FIGURES``) over the simulated
  games beside the real ones, and the spread of the margin and the total.
- **The margin and the total.** For each game, what happened beside the simulated average and
  spread, and where it fell among the simulated games: the share inside the middle 50 and 80
  percent, as for the players. The same for the games played with each switch flipped.
- **Coverage.** For each player who played, where his real count of each statistic falls among
  his simulated counts in the games he played in: the share inside the middle 50 and the middle 80
  percent. A count is a whole number, so where it lands on a step of the simulated counts it is
  placed at random within the step, which makes a calibrated range hold exactly its share.
- **The team-games.** For each team of each game, its real points and possessions beside the
  simulated mean and variance of each and of its points for each 100 possessions, which is what the
  team's night and the game's pace of step 2.6b are sized from.
- **The backward pass.** With ``switches``, each game is played again with each of them flipped,
  and the gate's scores (the absolute miss of the average and the CRPS of the range, of minutes,
  each statistic, the margin and the total) are kept with everything in against the same game
  with the switch flipped, and the ranges with each, by season: the design's "each kept feature is
  turned off once in the finished model".
- **Stage 3.** With ``stage`` 3 each game is played at stage 3 and again at stage 2, with stage 2's
  own settings, and the gate's scores are stage 3's against stage 2's, the fourth quarters of close
  games among them (``swish.backtest.stage3_gate``). The rest of the walk is as above, of stage 3's
  games, and the backward pass can also switch stage 3's layers and stage 2's other features.
- **The reconciliation (S5).** For each game, the bottom-up, top-down, target and landed scoring
  rates and pace its run recorded, beside what happened, and the weights those games ask for: what
  the walk-forward regression of the design fits, of what happened less the bottom-up figure on the
  top-down less the bottom-up.
"""

import csv
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Hashable, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path
from typing import Any

import duckdb
import numpy as np

from swish.backtest import queries
from swish.backtest.errors import BacktestError
from swish.backtest.fourth_quarter import Fourth, add_fourth, fourth_of, join_fourths
from swish.backtest.gate import GateRows, add_closing, add_game, learn, real_lines
from swish.backtest.market import Closing, closing_markets
from swish.backtest.scoring import crps, in_middle, placed
from swish.backtest.stage3_gate import stage_2_settings
from swish.backtest.walk import HOLDOUT_SEASON, cutoff_of
from swish.common import PricerSettings, SimulatorSettings, SwishError
from swish.features import Context, Registry, context_from
from swish.features.known import Known
from swish.models import player_lines, player_minutes, team_scores
from swish.pricer.milestones import milestone_chances
from swish.pricer.model import Model
from swish.simulator import RunSettings, Simulations, simulate
from swish.simulator.league import FIGURES, box_scores, box_totals, count_rates, games_of, totals_of
from swish.simulator.rates import LeagueRates
from swish.simulator.record import (
    ANCHOR,
    BACKTEST,
    BENCHING,
    CLOSING,
    CRASHING,
    CREATION,
    EARLY_EXITS,
    END_OF_PERIOD,
    FLOW,
    FOUL_TROUBLE,
    GAME_STATE,
    GARBAGE_TIME,
    HELD_SUBS,
    LATE_GAME,
    LINEUP_PACE,
    NIGHTS,
    PENALTY,
    RECONCILIATION,
    REFEREES,
    SECOND_CHANCES,
    SHOT_PROFILE,
    SPACING,
    SWITCHES,
    USAGE_LOAD,
)
from swish.simulator.rotation import AWAY, FOULS_OUT, HOME, REGULATION_STEPS, STEP_SECONDS, replayed

# The statistics whose ranges are covered, by their names in the simulated lines and in the real
# results' order after the seconds.
# A game decided by this many points or more is a blowout, for the count of them.
DECIDED_BY = 20


# The games played with nothing switched, beside those with each of ``SWITCHES`` flipped.
ALL_IN = "all_in"


# The backward pass of stage 3: its layers that the loop plays, and the features of a chance stage 2
# kept on one season. The candidates (D8, F6 and F7) join them if they are ever wired in.
_STAGE_3_WORDS = {
    HELD_SUBS: "No held subs",
    FLOW: "No flow",
    SECOND_CHANCES: "No 2nd chance",
    END_OF_PERIOD: "No period end",
    PENALTY: "No penalty",
    LATE_GAME: "No late game",
    CRASHING: "No crashing",
    USAGE_LOAD: "No load",
    SPACING: "No spacing",
    CREATION: "No creation",
    LINEUP_PACE: "No five pace",
    REFEREES: "No referees",
}


def event_words(config: SimulatorSettings, stage: int = 2) -> dict[str, str]:
    """The switches the season check plays the games of a stage with, each switched the other way,
    and its name for each: off, or for foul trouble, on for every foul where the settings sit a
    player for none. The nights, the team's and the players', are switched only where any is drawn.
    Stage 3 adds its own layers and the features of a chance stage 2 kept on one season."""
    fouls = "No fouls" if config.foul_trouble_from < FOULS_OUT else "All fouls"
    spreads = (
        config.team_night_spread,
        config.game_pace_spread,
        config.game_night_spread,
        config.usage_night_spread,
        config.rebounding_night_spread,
    )
    nights = {NIGHTS: "No nights"} if any(spread > 0 for spread in spreads) else {}
    return {
        RECONCILIATION: "No reconcile",
        ANCHOR: "No anchor",
        **nights,
        GAME_STATE: "No state",
        GARBAGE_TIME: "No garbage",
        SHOT_PROFILE: "No profile",
        CLOSING: "No closing",
        BENCHING: "No benching",
        FOUL_TROUBLE: fouls,
        EARLY_EXITS: "No exits",
        **(_STAGE_3_WORDS if stage == 3 else {}),
    }


def _flipped(
    event: str, settings: RunSettings, config: SimulatorSettings
) -> tuple[RunSettings, SimulatorSettings]:
    """A run's settings with the game state or one of the game's events switched the other way."""
    if event == FOUL_TROUBLE and config.foul_trouble_from >= FOULS_OUT:
        return settings, config.model_copy(update={"foul_trouble_from": 2})
    return replace(settings, layers_off=(event,)), config


# The stage match is told by stage 1's expected minutes: bands with their lower ends.
MINUTE_BANDS = ((0.0, "under 5"), (5.0, "5 to 15"), (15.0, "15 to 25"), (25.0, "25 or more"))
COVERED = ("points", "rebounds", "assists", "threes", "steals", "blocks", "turnovers")
_SIMULATED_OF = {
    "points": ("points",),
    "rebounds": ("oreb", "dreb"),
    "assists": ("ast",),
    "threes": ("fg3m",),
    "steals": ("stl",),
    "blocks": ("blk",),
    "turnovers": ("tov",),
}
# A player is scored, his range placed and his average set against stage 1's, only where he entered
# this share of the simulated games or more, so the players scored don't change with how many games
# are simulated; and never from fewer games than ``LEAST_GAMES``, too few to place a range in.
LEAST_SHARE = 0.1
LEAST_GAMES = 10
# The four realism checks.
REALISM = (
    ("starting_five", "minutes the starting five play together"),
    ("substitutions", "players subbed on, a team-game"),
    ("spell_spread", "spread of a spell's length, in minutes"),
    ("top_pair", "minutes the two teammates who play together most share"),
)
_STEPS_A_MINUTE = 60 // STEP_SECONDS
# The steps a quarter starts at: a change there is a coach's at the break.
_QUARTER_STARTS = frozenset(range(0, REGULATION_STEPS, REGULATION_STEPS // 4))


@dataclass(frozen=True)
class Ranged:
    """One game's margin and total, the home team's margin: what happened, the simulated average
    and standard deviation, and where what happened fell among the simulated, between 0 and 1. With
    them, the share of the simulated games decided by ``DECIDED_BY`` or more."""

    margin: float
    margin_mean: float
    margin_spread: float
    margin_at: float
    total: float
    total_mean: float
    total_spread: float
    total_at: float
    blowouts: float


@dataclass
class Simulated:
    """What a walk of a stage's simulated games gives: stage 2's, or with ``stage`` 3 stage 3's.
    ``realism`` and ``spreads`` are each a pair: real, then simulated. ``coverage`` is, by statistic,
    the counts inside the middle 50 and 80 percent and how many were placed. ``team_games`` are the
    rows of the table for 2.6b. ``skipped`` counts the games that couldn't be played, by the reason,
    with the first of each."""

    run: str
    stage: int = 2
    sims: int = 0
    games: int = 0
    dates: int = 0
    seconds: float = 0.0
    real: dict[str, float] = field(default_factory=lambda: defaultdict(float))
    simulated: dict[str, float] = field(default_factory=lambda: defaultdict(float))
    failed: Counter[str] = field(default_factory=Counter)
    # Each player of each game: stage 1's expected minutes, his templates' and his simulated ones.
    minutes: list[tuple[float, float, float]] = field(default_factory=list)
    realism: dict[str, list[list[float]]] = field(
        default_factory=lambda: {name: [[], [], []] for name, _ in REALISM}
    )
    coverage: dict[str, list[int]] = field(default_factory=lambda: {stat: [0, 0, 0] for stat in COVERED})
    minutes_coverage: list[int] = field(default_factory=lambda: [0, 0, 0])
    # How many players' real minutes fell below the middle 80 percent of the simulated ones, and how
    # many above it: early exits (B14) fill in the low end.
    minutes_tails: list[int] = field(default_factory=lambda: [0, 0])
    margins: list[tuple[float, float, float]] = field(default_factory=list)
    totals: list[tuple[float, float, float]] = field(default_factory=list)
    spreads: dict[str, tuple[list[float], list[float]]] = field(
        default_factory=lambda: {"margin": ([], []), "total": ([], [])}
    )
    team_games: list[dict[str, Any]] = field(default_factory=list)
    # Facts of each game: whether it was decided by DECIDED_BY or more and the share of the simulated
    # ones that were, and for each team-game, the players who fouled out and the simulated average,
    # and the share of the simulated games in which its bench was emptied.
    blowouts: list[tuple[float, float]] = field(default_factory=list)
    fouled_out: list[tuple[float, float]] = field(default_factory=list)
    emptied: list[float] = field(default_factory=list)
    # The same games with the game state and each of the game's events switched in turn, by the
    # switch: each player's stage 1 and simulated minutes, and the realism figures of the traced
    # games.
    without_minutes: dict[str, list[tuple[float, float]]] = field(
        default_factory=lambda: {event: [] for event in SWITCHES}
    )
    without_realism: dict[str, dict[str, list[float]]] = field(
        default_factory=lambda: {event: {name: [] for name, _ in REALISM} for event in SWITCHES}
    )
    # And for each team-game, the simulated players fouled out and the share of the simulated
    # games with its bench emptied.
    without_fouled_out: dict[str, list[float]] = field(
        default_factory=lambda: {event: [] for event in SWITCHES}
    )
    without_emptied: dict[str, list[float]] = field(default_factory=lambda: {event: [] for event in SWITCHES})
    # The margin and the total of each game, with nothing switched under ALL_IN and with each
    # switch flipped under its name.
    ranged: dict[str, list[Ranged]] = field(
        default_factory=lambda: {variant: [] for variant in (ALL_IN, *SWITCHES)}
    )
    # Each reconciled game's figures, as ``reconciled_row`` gives them: the date, and for each of the
    # bottom-up, top-down, target, landed and real forecasts, the home and visiting teams' points
    # for each 100 possessions and the possessions a team has.
    reconciled: list[dict[str, Any]] = field(default_factory=list)
    stocked: int = 0
    # What the stage's gate scores (``swish.backtest.gate`` and ``swish.backtest.stage3_gate``).
    gate: GateRows = field(default_factory=GateRows)
    # The backward pass, by switch: the gate's losses with everything in, as the new version, against
    # the same games with the switch flipped, as the old. Under ALL_IN and each switch, by season and
    # by minutes or statistic, the players' real counts inside the middle 50 and 80 percent of the
    # simulated ones and how many were placed.
    backward: dict[str, GateRows] = field(default_factory=dict)
    seasons_covered: dict[str, dict[int, dict[str, list[int]]]] = field(default_factory=dict)
    skipped: Counter[str] = field(default_factory=Counter)
    first_skip: dict[str, str] = field(default_factory=dict)


def hold_back(found: Sequence[tuple[Any, ...]], first: date, last: date, holdout: bool) -> None:
    """Raises BacktestError if any of the games found, each ending with its season, is in the season
    held back and ``holdout`` doesn't say to score it. Every game of the dates is held to the rule,
    not only those a stride picks."""
    for *_, season in found:
        if season == HOLDOUT_SEASON and not holdout:
            raise BacktestError(
                f"{first} to {last} reaches into {season}-{(season + 1) % 100:02d}, the season held back. "
                "It is scored once, when a stage is finished, and never to tune or to choose."
            )


def stretches_of(
    db: duckdb.DuckDBPyConnection, first: date, last: date, count: int, *, holdout: bool = False
) -> list[tuple[date, date]]:
    """The dates from ``first`` to ``last`` cut into up to ``count`` stretches of about as many of the
    games a walk plays, none of them sharing a date, in date order.

    Raises BacktestError if the dates reach into the season held back without ``holdout``, before
    any stretch is walked."""
    games = db.execute(queries.SIMULATED_GAMES, [first, last]).fetchall()
    hold_back(games, first, last, holdout)
    on: Counter[date] = Counter(row[0] for row in games)
    days = sorted(on)
    if not days:
        return [(first, last)]
    each = sum(on.values()) / count
    found: list[tuple[date, date]] = []
    began, so_far = days[0], 0
    for at, day in enumerate(days):
        so_far += on[day]
        if so_far >= each * (len(found) + 1) and len(found) < count - 1 and at < len(days) - 1:
            found.append((began, day))
            began = days[at + 1]
    found.append((began, last))
    found[0] = (first, found[0][1])
    return found


# A run with workers is walked in pieces of about this many games played, each kept as it is done.
PIECE_GAMES = 50


def pieces_of(
    db: duckdb.DuckDBPyConnection,
    first: date,
    last: date,
    count: int,
    every: int,
    *,
    holdout: bool = False,
    size: int = PIECE_GAMES,
) -> list[tuple[date, date]]:
    """The dates cut into stretches as ``stretches_of`` cuts them, and each stretch cut again into
    pieces of about ``size`` games played, in date order. A piece starts only on a new date and where
    a whole number of strides of ``every`` games of its stretch went before it, so the pieces play
    the games their stretch would.

    Raises BacktestError if the dates reach into the season held back without ``holdout``."""
    stretches = stretches_of(db, first, last, count, holdout=holdout)
    games = db.execute(queries.SIMULATED_GAMES, [first, last]).fetchall()
    pieces: list[tuple[date, date]] = []
    for one, two in stretches:
        mine = [row[0] for row in games if one <= row[0] <= two]
        began, played = one, 0
        for at, day in enumerate(mine):
            if at and at % every == 0 and played >= size and mine[at - 1] != day:
                pieces.append((began, mine[at - 1]))
                began, played = day, 0
            played += at % every == 0
        pieces.append((began, two))
    return pieces


def joined(parts: Sequence[Simulated]) -> Simulated:
    """Walks of dates apart, as one: what each counted, added up, and its rows, laid end to end. The
    time is the longest's, as the walks ran side by side."""
    whole = Simulated(parts[0].run, stage=parts[0].stage, sims=parts[0].sims)
    for part in parts:
        whole.games += part.games
        whole.dates += part.dates
        whole.seconds = max(whole.seconds, part.seconds)
        whole.stocked += part.stocked
        whole.failed.update(part.failed)
        whole.skipped.update(part.skipped)
        for reason, first in part.first_skip.items():
            whole.first_skip.setdefault(reason, first)
        for name, number in part.real.items():
            whole.real[name] += number
        for name, number in part.simulated.items():
            whole.simulated[name] += number
        for stat, counts in part.coverage.items():
            whole.coverage[stat] = [one + two for one, two in zip(whole.coverage[stat], counts, strict=True)]
        whole.minutes_coverage = [
            one + two for one, two in zip(whole.minutes_coverage, part.minutes_coverage, strict=True)
        ]
        whole.minutes_tails = [
            one + two for one, two in zip(whole.minutes_tails, part.minutes_tails, strict=True)
        ]
        for rows in (
            "minutes",
            "margins",
            "totals",
            "team_games",
            "blowouts",
            "fouled_out",
            "emptied",
            "reconciled",
        ):
            getattr(whole, rows).extend(getattr(part, rows))
        for name, three in part.realism.items():
            for kept, more in zip(whole.realism[name], three, strict=True):
                kept.extend(more)
        for name, (real, drawn) in part.spreads.items():
            whole.spreads[name][0].extend(real)
            whole.spreads[name][1].extend(drawn)
        for by_switch in ("without_minutes", "without_fouled_out", "without_emptied", "ranged"):
            for event, rows_of in getattr(part, by_switch).items():
                getattr(whole, by_switch).setdefault(event, []).extend(rows_of)
        for event, figures in part.without_realism.items():
            for name, numbers in figures.items():
                whole.without_realism[event][name].extend(numbers)
        _join_gate(whole.gate, part.gate)
        for event, switched in part.backward.items():
            _join_gate(whole.backward.setdefault(event, GateRows()), switched)
        for variant, by_season in part.seasons_covered.items():
            for season, by_name in by_season.items():
                counted = whole.seasons_covered.setdefault(variant, {}).setdefault(season, {})
                for name, counts in by_name.items():
                    counted[name] = [
                        one + two for one, two in zip(counted.get(name, [0, 0, 0]), counts, strict=True)
                    ]
    return whole


def _join_gate(whole: GateRows, part: GateRows) -> None:
    """One walk's gate rows into another's: their dates don't meet, so each date's losses are
    carried as they are."""
    for kept, more in (
        (whole.lines, part.lines),
        (whole.ranged, part.ranged),
        (whole.games, part.games),
        (whole.props, part.props),
    ):
        for name, draw in more.items():
            kept[name].join(draw)
    for name, rows_of in part.milestones.items():
        whole.milestones[name].extend(rows_of)
    for market_key, lines in part.markets.items():
        whole.markets[market_key].extend(lines)
    whole.pushes.update(part.pushes)
    whole.thin.update(part.thin)
    join_fourths(whole.fourths, part.fourths)


def portable(walked: Simulated) -> Simulated:
    """A walk that can be handed between processes: the counts the gate's reference learned from
    are dropped, as nothing after the walk reads them."""
    for rows in (walked.gate, *walked.backward.values()):
        rows.seen = {}
        rows.league = {}
    return walked


def ranged_of(sims: Simulations, margin: float, total: float, random: np.random.Generator) -> Ranged:
    """Where one game's real margin and total fall among its simulated ones."""
    margins, totals = sims.margin.astype(float), sims.total.astype(float)
    return Ranged(
        margin=margin,
        margin_mean=float(margins.mean()),
        margin_spread=float(margins.std()),
        margin_at=placed(margin, margins, float(random.random())),
        total=total,
        total_mean=float(totals.mean()),
        total_spread=float(totals.std()),
        total_at=placed(total, totals, float(random.random())),
        blowouts=float((np.abs(margins) >= DECIDED_BY).mean()),
    )


# The forecasts of a reconciled game, in the record's words, and the real one.
FORECASTS = ("bottom_up", "top_down", "target", "landed")
REAL = "real"


def reconciled_row(game_date: date, written: dict[str, Any], box: Sequence[tuple]) -> dict[str, Any] | None:
    """One game's reconciliation, as the run record wrote it, beside what happened: each team's
    points for each 100 possessions and the possessions a team had. None where the box score lacks
    a team or its possessions."""
    real = {bool(line[2]): (float(line[4] or 0), float(line[5] or 0)) for line in box}
    if len(real) < 2 or not all(possessions > 0 for _, possessions in real.values()):
        return None
    row: dict[str, Any] = {"date": game_date}
    for name in FORECASTS:
        figures = written.get(name)
        if not isinstance(figures, dict) or not {"home", "away", "pace"} <= set(figures):
            return None
        row.update({f"{name}_{key}": float(figures[key]) for key in ("home", "away", "pace")})
    (home, home_possessions), (away, away_possessions) = real[True], real[False]
    row.update(
        {
            f"{REAL}_home": 100 * home / home_possessions,
            f"{REAL}_away": 100 * away / away_possessions,
            f"{REAL}_pace": (home_possessions + away_possessions) / 2,
        }
    )
    return row


@dataclass(frozen=True)
class Asked:
    """The weight a walk's games ask for, with the middle 90 percent of it over resamples of the
    dates, and how many forecasts it is fitted on."""

    weight: float
    low: float
    high: float
    count: int


def _weight(real: np.ndarray, bottom: np.ndarray, top: np.ndarray) -> float:
    """The weight that puts a blend of the two forecasts nearest what happened, by squares: real
    less bottom-up, regressed on top-down less bottom-up with no constant."""
    apart = top - bottom
    scale = float(apart @ apart)
    return float(apart @ (real - bottom)) / scale if scale > 0 else 0.0


def weights_asked(
    rows: Sequence[dict[str, Any]], random: np.random.Generator, resamples: int = 1000
) -> dict[str, Asked]:
    """The weights the reconciled games ask for, by ``rate`` and ``pace``: of the scoring rates, the
    two teams' of each game counted apart, and of the pace. The middle 90 percent is over the walk's
    dates drawn again with replacement, ``resamples`` times."""
    if not rows:
        return {}
    dates = np.array([row["date"] for row in rows])
    unique, at = np.unique(dates, return_inverse=True)
    by_date = [np.flatnonzero(at == one) for one in range(len(unique))]

    def columns(chosen: np.ndarray) -> dict[str, tuple[np.ndarray, np.ndarray, np.ndarray]]:
        picked = [rows[int(one)] for one in chosen]
        found: dict[str, tuple[np.ndarray, np.ndarray, np.ndarray]] = {}
        for name, keys in (("rate", ("home", "away")), ("pace", ("pace",))):
            found[name] = tuple(  # type: ignore[assignment]
                np.array([row[f"{source}_{key}"] for row in picked for key in keys])
                for source in (REAL, "bottom_up", "top_down")
            )
        return found

    whole = columns(np.arange(len(rows)))
    drawn: dict[str, list[float]] = {name: [] for name in whole}
    for _ in range(resamples):
        chosen = np.concatenate([by_date[int(one)] for one in random.integers(0, len(by_date), len(by_date))])
        for name, (real, bottom, top) in columns(chosen).items():
            drawn[name].append(_weight(real, bottom, top))
    asked = {}
    for name, (real, bottom, top) in whole.items():
        low, high = np.quantile(drawn[name], [0.05, 0.95])
        asked[name] = Asked(_weight(real, bottom, top), float(low), float(high), len(real))
    return asked


@dataclass(frozen=True)
class NightsAsked:
    """Step 2.6b's sizes the team-games of a walk ask for, with what they are made of. In points a
    game: ``missed``, the root of the mean square of each team's real points less its simulated
    average, and ``within``, the root of the simulated games' own variance. In shares of a team's
    possessions: ``pace_missed`` and ``pace_within`` the same of the possessions. ``team_night``, in
    points for each 100 possessions, and ``game_pace``, as a share, are the spreads the settings
    should hold for the two to be equal, from what the run's settings held. ``link`` is how the two
    teams' real points fall from their simulated averages together, as a correlation, and
    ``simulated_link`` how their simulated points move together. In points a game, ``together`` is
    how far the two teams' real misses move together (their mean product) and ``simulated_together``
    the same of the simulated points (their covariance, on average); ``game_night``, in points for
    each 100 possessions, is the spread of the game's night the settings should hold for the two to
    be equal."""

    missed: float
    within: float
    team_night: float
    pace_missed: float
    pace_within: float
    game_pace: float
    link: float
    simulated_link: float
    team_games: int
    together: float = float("nan")
    simulated_together: float = float("nan")
    game_night: float = 0.0


def nights_asked(
    team_games: Sequence[dict[str, Any]], night: float, pace: float, shared: float = 0.0
) -> NightsAsked | None:
    """The team's night, the game's pace and the game's night a walk's team-games ask for, given the
    spreads the run's settings held, ``night`` and ``shared`` in points for each 100 possessions and
    ``pace`` as a share.

    A spread is sized so that the simulated games vary as much as the real results miss their
    averages: what is missed beyond the simulated games' own variance is the layer's. The team's
    night is sized on a team's points, the scoring the design names and what the margin and the
    total are made of, and not on its points for each 100 possessions: in the real games a team's
    rating and its possessions miss in opposite directions, which the simulated games don't, so
    the rating's miss asks for more than the points need. The game's night is sized so that the two
    teams' simulated points move together as much as their real misses do: what they move together
    beyond the simulated games' own covariance, which the pace is part of, is the layer's. None where
    the team-games have no possessions.
    """
    rows = [row for row in team_games if row["possessions"] > 0 and row["possessions_mean"] > 0]
    if not rows:
        return None
    apart = np.array([row["points"] - row["points_mean"] for row in rows])
    missed = float(np.mean(np.square(apart)))
    within = float(np.mean([row["points_var"] for row in rows]))
    per_100 = 100 / float(np.mean([row["possessions_mean"] for row in rows]))
    drawn = night / per_100
    shares = np.log(np.array([row["possessions"] / row["possessions_mean"] for row in rows]))
    pace_within = float(np.mean([row["possessions_var"] / row["possessions_mean"] ** 2 for row in rows]))
    pace_missed = float(np.mean(np.square(shares)))
    by_game: defaultdict[str, dict[bool, float]] = defaultdict(dict)
    for row, missed_by in zip(rows, apart, strict=True):
        by_game[row["game_id"]][bool(row["is_home"])] = float(missed_by)
    pairs = np.array([(both[True], both[False]) for both in by_game.values() if len(both) == 2])
    link = float(np.corrcoef(pairs.T)[0, 1]) if len(pairs) > 2 else float("nan")
    simulated = [row["points_link"] for row in rows if "points_link" in row and row["is_home"]]
    variances: defaultdict[str, dict[bool, float]] = defaultdict(dict)
    links: dict[str, float] = {}
    for row in rows:
        variances[row["game_id"]][bool(row["is_home"])] = float(row["points_var"])
        if "points_link" in row:
            links[row["game_id"]] = float(row["points_link"])
    both_ways = [
        (both[True] * both[False], variances[game_id], links[game_id])
        for game_id, both in by_game.items()
        if len(both) == 2 and game_id in links and len(variances[game_id]) == 2
    ]
    together = float(np.mean([product for product, _, _ in both_ways])) if both_ways else float("nan")
    simulated_together = (
        float(np.nanmean([one * np.sqrt(var[True] * var[False]) for _, var, one in both_ways]))
        if both_ways
        else float("nan")
    )
    shared_drawn = shared / per_100
    game_night = (
        float(np.sqrt(max(shared_drawn**2 + together - simulated_together, 0.0))) * per_100
        if both_ways
        else 0.0
    )
    return NightsAsked(
        missed=float(np.sqrt(missed)),
        within=float(np.sqrt(within)),
        team_night=float(np.sqrt(max(drawn**2 + missed - within, 0.0))) * per_100,
        pace_missed=float(np.sqrt(pace_missed)),
        pace_within=float(np.sqrt(pace_within)),
        game_pace=float(np.sqrt(max(pace**2 + pace_missed - pace_within, 0.0))),
        link=link,
        simulated_link=float(np.nanmean(simulated)) if simulated else float("nan"),
        team_games=len(rows),
        together=together,
        simulated_together=simulated_together,
        game_night=game_night,
    )


def realism_of(fives: np.ndarray) -> dict[str, float]:
    """The four realism figures of one team's regulation, from its five places at each step."""
    on = np.zeros((fives.shape[0], int(fives.max()) + 1), dtype=bool)
    on[np.arange(fives.shape[0])[:, None], fives] = True
    starting = on[0]
    together = float((on[:, starting].all(axis=1)).sum()) / _STEPS_A_MINUTE
    came_on = np.clip(on[1:].astype(np.int8) - on[:-1].astype(np.int8), 0, None).sum(axis=1)
    subs = float(sum(count for step, count in enumerate(came_on, start=1) if step not in _QUARTER_STARTS))
    lengths: list[int] = []
    for player in range(on.shape[1]):
        edges = np.diff(np.concatenate([[0], on[:, player].astype(np.int8), [0]]))
        lengths += list(np.flatnonzero(edges == -1) - np.flatnonzero(edges == 1))
    shared = on.T.astype(np.int64) @ on.astype(np.int64)
    np.fill_diagonal(shared, 0)
    return {
        "starting_five": together,
        "substitutions": subs,
        "spell_spread": float(np.std(np.asarray(lengths) / _STEPS_A_MINUTE)) if lengths else 0.0,
        "top_pair": float(shared.max()) / _STEPS_A_MINUTE,
    }


def score_facts(
    simulated: Simulated, sims: Simulations, real_margin: float | None, fouled_out: dict[int, int]
) -> None:
    """Add one game's facts: blowouts, players fouled out and benches emptied. ``fouled_out`` has
    the players who fouled out of the real game, by team."""
    if real_margin is not None:
        simulated.blowouts.append(
            (float(abs(real_margin) >= DECIDED_BY), float((np.abs(sims.margin) >= DECIDED_BY).mean()))
        )
    for team, team_id in enumerate(sims.roster.team_ids):
        if sims.fouled_out_at is not None and team_id in fouled_out:
            out = (sims.fouled_out_at[:, team] >= 0).sum(axis=1)
            simulated.fouled_out.append((float(fouled_out[team_id]), float(out.mean())))
        if sims.emptied_at is not None:
            simulated.emptied.append(float((sims.emptied_at[:, team] >= 0).mean()))


def score_without(
    simulated: Simulated,
    event: str,
    sims: Simulations,
    expected: dict[tuple[int, int], float],
    real_plan: tuple[np.ndarray, list[int]] | None,
) -> None:
    """Add one game's simulated games with the game state or one of the game's events switched:
    each player's minutes beside stage 1's, the traced games' realism figures, and each team's
    players fouled out and how often its bench was emptied."""
    roster = sims.roster
    for team in range(len(roster.team_ids)):
        if sims.fouled_out_at is not None:
            out = (sims.fouled_out_at[:, team] >= 0).sum(axis=1)
            simulated.without_fouled_out[event].append(float(out.mean()))
        if sims.emptied_at is not None:
            simulated.without_emptied[event].append(float((sims.emptied_at[:, team] >= 0).mean()))
    seconds = sims.stat("seconds").astype(float)
    for team, team_id in enumerate(roster.team_ids):
        for place, player_id in enumerate(roster.player_ids[team]):
            mine = expected.get((team_id, int(player_id)), 0.0) if player_id else 0.0
            average = float(seconds[:, team, place].mean()) if player_id else 0.0
            if mine > 0 or average > 0:
                simulated.without_minutes[event].append((mine / 60, average / 60))
    trace = sims.trace
    if trace is not None and real_plan is not None:
        fives = trace.fives  # type: ignore[attr-defined]
        for team, team_id in enumerate(roster.team_ids):
            if team_id in real_plan[1]:
                for game in range(fives.shape[1]):
                    for name, number in realism_of(fives[:, game, team]).items():
                        simulated.without_realism[event][name].append(number)


def enough(entered: np.ndarray) -> bool:
    """Whether a player entered enough of the simulated games, by game, to be scored."""
    count = int(entered.sum())
    return count >= LEAST_GAMES and count >= LEAST_SHARE * entered.size


def score_game(
    simulated: Simulated,
    sims: Simulations,
    expected: dict[tuple[int, int], float],
    real_plan: tuple[np.ndarray, list[int]] | None,
    lines: Sequence[tuple],
    box: Sequence[tuple],
    baseline: tuple[float, float] | None,
    random: np.random.Generator,
) -> None:
    """Add one game's simulated games to the walk: ``expected`` has stage 1's seconds by team and
    player, ``real_plan`` the five places each team really had at each step of regulation with the
    team IDs in that plan's order, ``lines`` the players' real results and ``box`` the two teams'
    lines, as ``box_scores`` gives them. ``baseline`` is stage 1's margin and total."""
    roster = sims.roster
    seconds = sims.stat("seconds").astype(float)
    planned = sims.planned.astype(float) if sims.planned is not None else np.full(seconds.shape, np.nan)
    for team, team_id in enumerate(roster.team_ids):
        for place, player_id in enumerate(roster.player_ids[team]):
            if not player_id:
                continue
            mine = expected.get((team_id, int(player_id)), 0.0)
            average = float(seconds[:, team, place].mean())
            if mine > 0 or average > 0:
                simulated.minutes.append(
                    (mine / 60, float(planned[:, team, place].mean()) / 60, average / 60)
                )
    # Realism: the traced games' rotations, and the real ones.
    trace = sims.trace
    if trace is not None and real_plan is not None:
        fives = trace.fives  # type: ignore[attr-defined]
        real_fives, real_teams = real_plan
        for team, team_id in enumerate(roster.team_ids):
            if team_id not in real_teams:
                continue
            as_played = realism_of(real_fives[:, real_teams.index(team_id)])
            planned = trace.planned  # type: ignore[attr-defined]
            for game in range(fives.shape[1]):
                drawn = realism_of(fives[:, game, team])
                for name, _ in REALISM:
                    simulated.realism[name][1].append(drawn[name])
                if planned is not None:
                    alone = realism_of(planned[:, game, team])
                    for name, _ in REALISM:
                        simulated.realism[name][2].append(alone[name])
            for name, _ in REALISM:
                simulated.realism[name][0].append(as_played[name])
    # The league's figures.
    for name, number in totals_of(sims).items():
        simulated.simulated[name] += number / sims.games
    for name, number in box_totals(box).items():
        simulated.real[name] += number
    # Coverage of each player who played.
    place_of = {
        (team_id, int(player_id)): (team, place)
        for team, team_id in enumerate(roster.team_ids)
        for place, player_id in enumerate(roster.player_ids[team])
        if player_id
    }
    for _game_id, team_id, player_id, played, *counts in lines:
        at = place_of.get((int(team_id), int(player_id)))
        if at is None:
            continue
        team, place = at
        entered = seconds[:, team, place] > 0
        if not enough(entered):
            continue
        where = placed(float(played), seconds[entered, team, place], float(random.random()))
        inside = in_middle(where)
        held = simulated.minutes_coverage
        held[0], held[1], held[2] = held[0] + inside[0], held[1] + inside[1], held[2] + 1
        tails = simulated.minutes_tails
        tails[0], tails[1] = tails[0] + (where < 0.1), tails[1] + (where >= 0.9)
        for stat, count in zip(COVERED, counts, strict=True):
            if count is None:
                continue
            drawn = sum(
                sims.stat(name)[entered, team, place].astype(np.int64) for name in _SIMULATED_OF[stat]
            )
            inside = in_middle(placed(float(count), np.asarray(drawn), float(random.random())))
            kept = simulated.coverage[stat]
            kept[0], kept[1], kept[2] = kept[0] + inside[0], kept[1] + inside[1], kept[2] + 1
    # The margin and the total, and the team-games.
    real_points = {bool(is_home): float(line[0] or 0) for _, _, is_home, _, *line in box}
    if len(real_points) == 2:
        margin, total = real_points[True] - real_points[False], real_points[True] + real_points[False]
        simulated.spreads["margin"][0].append(margin)
        simulated.spreads["total"][0].append(total)
        simulated.spreads["margin"][1].extend(sims.margin.astype(float).tolist())
        simulated.spreads["total"][1].extend(sims.total.astype(float).tolist())
        if baseline is not None:
            simulated.margins.append((margin, float(sims.margin.mean()), baseline[0]))
            simulated.totals.append((total, float(sims.total.mean()), baseline[1]))
    assert sims.possessions is not None
    possessions = sims.possessions.astype(float).sum(axis=2)
    points = sims.points.astype(float)
    rating = 100 * points / np.maximum(possessions, 1.0)
    for game_id, team_id, is_home, periods, real, real_possessions, *_ in box:
        if int(team_id) not in roster.team_ids:
            continue
        team = roster.team_ids.index(int(team_id))
        simulated.team_games.append(
            {
                "game_id": game_id,
                "team_id": int(team_id),
                "is_home": bool(is_home),
                "periods": int(periods),
                "points": float(real or 0),
                "possessions": float(real_possessions or 0),
                "sims": sims.games,
                "points_mean": float(points[:, team].mean()),
                "points_var": float(points[:, team].var()),
                "possessions_mean": float(possessions[:, team].mean()),
                "possessions_var": float(possessions[:, team].var()),
                "rating_mean": float(rating[:, team].mean()),
                "rating_var": float(rating[:, team].var()),
                "points_link": float(np.corrcoef(points[:, HOME], points[:, AWAY])[0, 1])
                if points[:, HOME].std() > 0 and points[:, AWAY].std() > 0
                else 0.0,
            }
        )


def walk_simulator(
    db: duckdb.DuckDBPyConnection,
    first: date,
    last: date,
    run: str,
    registry: Registry,
    config: SimulatorSettings,
    *,
    stage: int = 2,
    sims: int = 100,
    traced: int = 10,
    every: int = 1,
    holdout: bool = False,
    events: bool = True,
    switches: Sequence[str] | None = None,
    pricer: PricerSettings | None = None,
    progress: Callable[[int, int], None] | None = None,
) -> Simulated:
    """Play every ``every``-th finished regular season game from ``first`` to ``last`` ``sims``
    times at ``stage``, 2 or 3, each from what was known at the run's cutoff, and set the simulated
    games against the real ones. The gate sets stage 2 against stage 1's lines and simulated games,
    and stage 3 against stage 2's games of the same context.

    With ``events`` each game is played again with each of the game's events switched off in turn, to
    say what each does to the minutes and the rotations, and with ``switches`` only with those of
    ``SWITCHES``; either way the backward pass scores each against everything in. The closing lines
    the pricer read (``swish.backtest.market``) are priced from both stages' simulated games for the
    gate, by ``pricer``'s settings or the defaults. ``progress`` is told how many games are done, of
    how many.

    Raises BacktestError if the dates reach into the holdout season without ``holdout``, or the
    season before a game's has no games to count the league's rates from.
    """
    began = time.perf_counter()
    found = db.execute(queries.SIMULATED_GAMES, [first, last]).fetchall()
    hold_back(found, first, last, holdout)
    chosen = found[::every]
    by_date: defaultdict[date, defaultdict[Any, list[tuple[str, int]]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for game_date, game_id, tip_at, season in chosen:
        by_date[game_date][cutoff_of(run, game_date, tip_at)].append((game_id, int(season)))
    simulated = Simulated(run, stage=stage, sims=sims)
    leagues: dict[int, LeagueRates] = {}
    plans: dict[str, tuple[np.ndarray, list[int]] | None] = {}
    boxes: dict[str, list[tuple]] = defaultdict(list)
    seasons_read: set[int] = set()
    lines: defaultdict[str, list[tuple]] = defaultdict(list)
    fouled_out: defaultdict[str, dict[int, int]] = defaultdict(dict)
    # Every game each player played in the seasons walked and the ones before, for the gate's
    # reference, which learns each date's before the date is scored.
    history: list[tuple] = []
    closing: dict[str, list[Closing]] = {}
    by_period: defaultdict[str, dict[bool, Sequence[int]]] = defaultdict(dict)
    if chosen:
        named = [[game_id for _, game_id, _, _ in chosen]]
        closing = closing_markets(db, named[0], pricer or PricerSettings())
        for row in db.execute(queries.PLAYER_RESULTS, named).fetchall():
            lines[row[0]].append(row)
        for game_id, team_id, count in db.execute(queries.FOULED_OUT, named).fetchall():
            fouled_out[game_id][int(team_id)] = int(count)
        for game_id, is_home, points in db.execute(queries.PERIOD_POINTS, named).fetchall():
            by_period[game_id][bool(is_home)] = points
        walked = {int(season) for *_, season in chosen}
        history = db.execute(
            queries.SEASONS_PLAYED, [sorted(walked | {one - 1 for one in walked})]
        ).fetchall()
    learned = 0
    random = np.random.default_rng(config.base_seed)
    # The backward pass places its ranges with numbers of its own, so the rest of the walk is the
    # same with it or without.
    backward_random = np.random.default_rng(config.base_seed + 1)
    fourth_random = np.random.default_rng(config.base_seed + 2)
    flips = (
        [event for event in event_words(config, stage) if switches is None or event in switches]
        if events
        else []
    )
    settings = RunSettings(stage=stage, sims=sims, traced=traced, run_type=BACKTEST)
    fits: dict[Hashable, Any] = {}
    done = 0
    for game_date in sorted(by_date):
        simulated.dates += 1
        while learned < len(history) and history[learned][0] < game_date:
            _, season_played, player_id, *counts = history[learned]
            learn(simulated.gate, int(season_played), int(player_id), counts)
            learned += 1
        for cutoff, games in sorted(by_date[game_date].items()):
            with Known(db, cutoff, fits) as known:
                for game_id, season in games:
                    if season not in seasons_read:
                        seasons_read.add(season)
                        for one in games_of(db, season):
                            plans[one.game_id] = _plan_of(one)
                        for line in box_scores(db, season):
                            boxes[line[0]].append(line)
                    if season - 1 not in leagues:
                        try:
                            leagues[season - 1] = count_rates(db, season - 1)
                        except SwishError as error:
                            raise BacktestError(
                                f"Stage {stage} reads the league's rates of the season before a game's. "
                                f"{error}"
                            ) from None
                    try:
                        context = context_from(known, registry, game_id, stage=stage)
                        made = simulate(context, settings, config, league=leagues[season - 1])
                        second = (
                            simulate(
                                context,
                                RunSettings(stage=2, sims=sims, run_type=BACKTEST),
                                stage_2_settings(config),
                                league=leagues[season - 1],
                            ).simulations
                            if stage == 3
                            else None
                        )
                    except SwishError as error:
                        reason = type(error).__name__
                        simulated.skipped[reason] += 1
                        simulated.first_skip.setdefault(reason, f"{game_id}: {error}")
                        continue
                    for name, failed in made.record.checks.items():
                        if isinstance(failed, int):
                            simulated.failed[name] += failed
                    stocked = made.record.checks.get("stock_rotation")
                    simulated.stocked += len(stocked) if isinstance(stocked, list) else 0
                    expected = {
                        (one.team_id, one.player_id): 60 * one.minutes * one.chance
                        for one in player_minutes(context)
                    }
                    scores = team_scores(context)
                    score_game(
                        simulated,
                        made.simulations,
                        expected,
                        plans.get(game_id),
                        lines.get(game_id, []),
                        boxes.get(game_id, []),
                        (scores.margin, scores.total) if scores is not None else None,
                        random,
                    )
                    fourth = fourth_of(
                        by_period.get(game_id, {}),
                        scores.margin if scores is not None else None,
                        float(fourth_random.random()),
                    )
                    if second is not None:
                        gated_on_stage_2(simulated.gate, game_date, season, made.simulations, second,
                                         lines.get(game_id, []), boxes.get(game_id, []),
                                         closing.get(game_id, []), fourth)  # fmt: skip
                    else:
                        # Stage 1's simulated games of the same context, for the CRPS of its ranges.
                        try:
                            baseline = simulate(
                                context, RunSettings(stage=1, sims=sims, run_type=BACKTEST), config
                            ).simulations
                        except SwishError:
                            baseline = None
                        gated(simulated.gate, game_date, season, context, made.simulations, baseline,
                              lines.get(game_id, []), boxes.get(game_id, []),
                              closing.get(game_id, []))  # fmt: skip
                    written = made.record.checks.get("reconciliation")
                    if isinstance(written, dict):
                        forecasts = reconciled_row(game_date, written, boxes.get(game_id, []))
                        if forecasts is not None:
                            simulated.reconciled.append(forecasts)
                    real = {bool(line[2]): float(line[4] or 0) for line in boxes.get(game_id, [])}
                    score_facts(
                        simulated,
                        made.simulations,
                        real[True] - real[False] if len(real) == 2 else None,
                        fouled_out.get(game_id, {}),
                    )
                    both = (real[True] - real[False], real[True] + real[False]) if len(real) == 2 else None
                    if both is not None:
                        simulated.ranged[ALL_IN].append(ranged_of(made.simulations, *both, random))
                    if flips:
                        covered(simulated, ALL_IN, season, made.simulations, lines.get(game_id, []),
                                backward_random)  # fmt: skip
                    for event in flips:
                        flipped, flipped_config = _flipped(event, settings, config)
                        without = simulate(context, flipped, flipped_config, league=leagues[season - 1])
                        score_without(simulated, event, without.simulations, expected, plans.get(game_id))
                        if both is not None:
                            simulated.ranged[event].append(ranged_of(without.simulations, *both, random))
                        backward_scored(
                            simulated.backward.setdefault(event, GateRows()),
                            game_date,
                            made.simulations,
                            without.simulations,
                            lines.get(game_id, []),
                            boxes.get(game_id, []),
                            fourth,
                        )
                        covered(simulated, event, season, without.simulations, lines.get(game_id, []),
                                backward_random)  # fmt: skip
                    simulated.games += 1
                    done += 1
                    if progress is not None:
                        progress(done, len(chosen))
    simulated.seconds = time.perf_counter() - began
    return simulated


def drawn_of(sims: Simulations) -> dict[tuple[int, int], dict[str, np.ndarray]]:
    """By team and player, his minutes and each statistic in the simulated games he entered, for
    each player who entered enough of them to be scored."""
    seconds = sims.stat("seconds").astype(float)
    drawn: dict[tuple[int, int], dict[str, np.ndarray]] = {}
    for team, team_id in enumerate(sims.roster.team_ids):
        for place, player_id in enumerate(sims.roster.player_ids[team]):
            entered = seconds[:, team, place] > 0
            if not player_id or not enough(entered):
                continue
            mine = {"minutes": seconds[entered, team, place] / 60}
            for stat in COVERED:
                mine[stat] = np.sum(
                    [sims.stat(name)[entered, team, place].astype(float) for name in _SIMULATED_OF[stat]],
                    axis=0,
                )
            drawn[int(team_id), int(player_id)] = mine
    return drawn


def backward_scored(
    rows: GateRows,
    day: date,
    sims: Simulations,
    without: Simulations,
    results: Sequence[tuple],
    box: Sequence[tuple],
    fourth: Fourth | None = None,
) -> None:
    """Add one game to a switch's backward pass: by the gate's scores, the losses of the simulated
    games with everything in (``sims``), as the new version, and of the same game played with the
    switch flipped (``without``), as the old. Each player who played is scored where both had him
    enter enough of their simulated games, on the absolute miss of his average and the CRPS of his
    range, and the game on its margin and total, and on its fourth quarter where ``fourth`` has it."""
    mine, theirs = drawn_of(sims), drawn_of(without)
    for _game_id, team_id, player_id, played, *counts in results:
        key = (int(team_id), int(player_id))
        one, two = mine.get(key), theirs.get(key)
        if one is None or two is None:
            continue
        real = {"minutes": float(played) / 60, **dict(zip(COVERED, counts, strict=True))}
        for name, happened in real.items():
            if happened is None:
                continue
            value = float(happened)
            rows.lines[name].add_losses(
                day, abs(float(one[name].mean()) - value), abs(float(two[name].mean()) - value)
            )
            rows.ranged[name].add_losses(day, crps(one[name], value), crps(two[name], value))
    points = {bool(is_home): float(line[0] or 0) for _, _, is_home, _, *line in box}
    if len(points) == 2:
        both = {"margin": points[True] - points[False], "total": points[True] + points[False]}
        for name, value in both.items():
            first, second = getattr(sims, name).astype(float), getattr(without, name).astype(float)
            rows.games[name].add_losses(
                day, abs(float(first.mean()) - value), abs(float(second.mean()) - value)
            )
            rows.ranged[name].add_losses(day, crps(first, value), crps(second, value))
    if fourth is not None:
        add_fourth(rows.fourths, day, sims, without, fourth)


def gated_on_stage_2(
    rows: GateRows,
    day: date,
    season: int,
    sims: Simulations,
    second: Simulations,
    results: Sequence[tuple],
    box: Sequence[tuple],
    closing: Sequence[Closing] = (),
    fourth: Fourth | None = None,
) -> None:
    """Add one game to what the stage 3 gate scores: stage 3's simulated games (``sims``) against
    stage 2's of the same context (``second``), as ``backward_scored`` sets two versions of a game
    against each other, each player's double-double and triple-double chances, and each closing line
    priced from both."""
    backward_scored(rows, day, sims, second, results, box, fourth)
    add_game(rows, day, season, (), {}, milestone_chances(sims), results, None)
    if closing:
        points = {bool(is_home): float(line[0] or 0) for _, _, is_home, _, *line in box}
        add_closing(
            rows,
            day,
            closing,
            Model(sims),
            Model(second),
            real_lines(results),
            (points[True] - points[False], points[True] + points[False]) if len(points) == 2 else None,
        )


def covered(
    simulated: Simulated,
    variant: str,
    season: int,
    sims: Simulations,
    results: Sequence[tuple],
    random: np.random.Generator,
) -> None:
    """Count one game's players into the ranges of ``variant`` for its season: for minutes and each
    statistic, whether each real count fell inside the middle 50 and 80 percent of his simulated
    ones in the games he entered, for each player who entered enough of them."""
    drawn = drawn_of(sims)
    kept = simulated.seasons_covered.setdefault(variant, {}).setdefault(season, {})
    for _game_id, team_id, player_id, played, *counts in results:
        mine = drawn.get((int(team_id), int(player_id)))
        if mine is None:
            continue
        real = {"minutes": float(played) / 60, **dict(zip(COVERED, counts, strict=True))}
        for name, happened in real.items():
            if happened is None:
                continue
            inside = in_middle(placed(float(happened), mine[name], float(random.random())))
            counted = kept.setdefault(name, [0, 0, 0])
            counted[0], counted[1], counted[2] = (
                counted[0] + inside[0],
                counted[1] + inside[1],
                counted[2] + 1,
            )


def gated(
    rows: GateRows,
    day: date,
    season: int,
    context: Context,
    sims: Simulations,
    baseline: Simulations | None,
    results: Sequence[tuple],
    box: Sequence[tuple],
    closing: Sequence[Closing] = (),
) -> None:
    """Add one game to what the stage 2 gate scores: stage 1's lines and scores, stage 2's averages
    over the simulated games each player entered, the CRPS of each stage's range where stage 1's
    simulated games (``baseline``) are given, his double-double and triple-double chances, each
    closing line priced from both stages' simulated games, and what happened."""
    drawn = drawn_of(sims)
    averages = {
        key: (float(mine["minutes"].mean()), {stat: float(np.mean(mine[stat])) for stat in COVERED})
        for key, mine in drawn.items()
    }
    real = {bool(is_home): float(line[0] or 0) for _, _, is_home, _, *line in box}
    scores = team_scores(context)
    both = None
    if len(real) == 2 and scores is not None:
        both = (
            real[True] - real[False],
            real[True] + real[False],
            float(sims.margin.mean()),
            float(sims.total.mean()),
            scores.margin,
            scores.total,
        )
    ranged = _ranged(drawn, baseline, results, sims, real) if baseline is not None else None
    add_game(
        rows, day, season, player_lines(context), averages, milestone_chances(sims), results, both, ranged
    )
    if closing:
        add_closing(
            rows,
            day,
            closing,
            Model(sims),
            Model(baseline) if baseline is not None else None,
            real_lines(results),
            (real[True] - real[False], real[True] + real[False]) if len(real) == 2 else None,
        )


def _ranged(
    drawn: dict[tuple[int, int], dict[str, np.ndarray]],
    baseline: Simulations,
    results: Sequence[tuple],
    sims: Simulations,
    real: dict[bool, float],
) -> dict[str, list[tuple[float, float]]]:
    """The CRPS of stage 2's range and of stage 1's, by minutes, statistic, margin and total, for
    each player who played and whom both stages had enter enough of their simulated games, and for
    the game. Each stage's range of a player is over the simulated games he entered, as a prop is
    settled only if he plays."""
    found: defaultdict[str, list[tuple[float, float]]] = defaultdict(list)
    place_of = {
        (int(team_id), int(player_id)): (team, place)
        for team, team_id in enumerate(baseline.roster.team_ids)
        for place, player_id in enumerate(baseline.roster.player_ids[team])
        if player_id
    }
    first_seconds = baseline.stat("seconds").astype(float)
    for _game_id, team_id, player_id, played, *counts in results:
        key = (int(team_id), int(player_id))
        mine, at = drawn.get(key), place_of.get(key)
        if mine is None or at is None:
            continue
        team, place = at
        entered = first_seconds[:, team, place] > 0
        if not enough(entered):
            continue
        found["minutes"].append(
            (
                crps(mine["minutes"], float(played) / 60),
                crps(first_seconds[entered, team, place] / 60, float(played) / 60),
            )
        )
        for stat, count in zip(COVERED, counts, strict=True):
            theirs = baseline.stat(stat)[entered, team, place].astype(float)
            if count is None or (theirs < 0).any():
                continue
            found[stat].append((crps(mine[stat], float(count)), crps(theirs, float(count))))
    if len(real) == 2:
        margin, total = real[True] - real[False], real[True] + real[False]
        found["margin"].append((crps(sims.margin, margin), crps(baseline.margin, margin)))
        found["total"].append((crps(sims.total, total), crps(baseline.total, total)))
    return dict(found)


def _plan_of(one: Any) -> tuple[np.ndarray, list[int]] | None:
    """The five places each team really had at each step of regulation, and the teams in the
    plan's order. None where the stints can't be put on the grid."""
    try:
        roster, plan = replayed(one.home_team_id, one.away_team_id, one.stints)
    except SwishError:
        return None
    if plan.steps < REGULATION_STEPS or len(set(roster.team_ids)) != 2:
        return None
    return plan.fives[:REGULATION_STEPS], list(roster.team_ids)


def write_team_games(simulated: Simulated, file: Path) -> None:
    """The table for 2.6b, one row for each team of each game, as a file of comma-separated
    values."""
    file.parent.mkdir(parents=True, exist_ok=True)
    if not simulated.team_games:
        return
    with file.open("w", newline="") as out:
        writer = csv.DictWriter(out, fieldnames=list(simulated.team_games[0]))
        writer.writeheader()
        writer.writerows(simulated.team_games)


def figures_of(simulated: Simulated) -> list[tuple[str, str, float, float, float | None]]:
    """Each of step S2's figures over the walk: its name, its words, the real league's, the
    simulated one's and how far apart they may be and still match."""
    rows: list[tuple[str, str, float, float, float | None]] = []
    real, mine = dict(simulated.real), dict(simulated.simulated)
    if not real.get("possessions") or not mine.get("possessions"):
        return rows
    for figure in FIGURES:
        rows.append((figure.name, figure.words, figure.of(real), figure.of(mine), figure.within))
    return rows
