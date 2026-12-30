"""The drift alarm: whether the live results of the last 30 days have left the range they should be in.

The design is in the Backtest and scoring tab, under "Live tracking": "an alert when 30-day coverage or
calibration leaves the range seen in development, or when 30-day closing line value is negative with 95
percent confidence." What was chosen is in
docs/decisions/2026-12-30-the-residual-audit-and-the-drift-alarm.md.

``update`` is the last part of ``swish backtest live``. It reads the files the scoring kept of each day,
never the database, and writes what it finds to ``state/drift.json``. The health summary and the
Performance page read that file, so both have the same figures and neither works them out again. Three
things are looked at, over the 30 days before today:

- **The flagged bets' closing line value**, on the bets with a close, from the day the live test counts
  from. It fails where the middle 90 percent of the resamples of the game dates is below zero, so that 95
  in 100 are, and warns where the average is.
- **The coverage** of the players' minutes, points, rebounds and assists: how often the middle 50 and the
  middle 80 percent held what happened. It warns more than 5 points off, and fails more than 7.
- **The bias** of the margin, the total and the players' minutes. It warns where the average miss is more
  than 2.5 standard errors from zero, each game counted as one, since the players of a game miss together.

Each is read on a least number of bets, player-games or games. Until there are that many the check is ok
and says how many there are. A game is counted once, at the last cutoff it has a run for: its three runs
miss the same way.
"""

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import numpy as np

from swish.backtest.audit import PREFERRED
from swish.backtest.bets import RESAMPLES, SEED, resampled
from swish.backtest.record import read_rows
from swish.common import Paths
from swish.pricer.compare import FLAGGED

__all__ = ["DAYS", "Check", "Drift", "checks_of", "update"]

Status = Literal["ok", "warn", "fail"]
_WORST: dict[Status, int] = {"ok": 0, "warn": 1, "fail": 2}

DAYS = 30
CLV, BIAS = "clv", "bias"
# The least each check is read on.
LEAST_BETS, LEAST_DATES, LEAST_PLAYER_GAMES, LEAST_GAMES = 30, 5, 200, 30
COVERED_STATS = ("minutes", "points", "rebounds", "assists")
BIASED_STATS = ("margin", "total", "minutes")
# Each range, the share of results it should hold, and how far off that is a warning and a failure.
RANGES = (("coverage_50", "inside_50", 0.50), ("coverage_80", "inside_80", 0.80))
WARN_OFF, FAIL_OFF = 0.05, 0.07
# How many standard errors from zero an average miss is a warning at.
BIAS_SE = 2.5

Rows = Mapping[str, np.ndarray]


@dataclass(frozen=True)
class Check:
    """One figure of the last 30 days. ``n`` counts what it is of and ``needed`` how many of those it is
    read on. ``value`` is the figure, ``low`` and ``high`` the middle 90 percent of it over resamples of
    the dates, and ``se`` its standard error, each where it has one."""

    check: str
    status: Status
    says: str
    n: int
    needed: int
    stat: str | None = None
    dates: int | None = None
    value: float | None = None
    low: float | None = None
    high: float | None = None
    se: float | None = None

    @property
    def gathering(self) -> bool:
        return self.n < self.needed


@dataclass(frozen=True)
class Drift:
    """The checks of one morning, over the days from ``first`` to ``last``. The bets are those from
    ``bets_from`` on, where that is given."""

    day: date
    computed_at: datetime
    first: date
    last: date
    bets_from: date | None
    checks: tuple[Check, ...]

    @property
    def status(self) -> Status:
        return max((one.status for one in self.checks), key=_WORST.__getitem__, default="ok")

    def as_json(self) -> dict[str, Any]:
        return {
            "day": self.day.isoformat(),
            "computed_at": self.computed_at.isoformat(),
            "from": self.first.isoformat(),
            "to": self.last.isoformat(),
            "bets_from": None if self.bets_from is None else self.bets_from.isoformat(),
            "status": self.status,
            "checks": [asdict(one) | {"gathering": one.gathering} for one in self.checks],
        }


def _gathering(n: int, needed: int, things: str) -> str:
    return f"Gathering sample ({n:,}/{needed:,} {things})."


def _points(value: float) -> str:
    return f"{100 * value:+.2f}%"


def _clv(bets: Rows) -> Check:
    """The closing line value of the flagged bets, with the dates resampled as the live test has them."""
    if not bets:
        return Check(CLV, "ok", _gathering(0, LEAST_BETS, "bets"), 0, LEAST_BETS, dates=0)
    mine = (bets["status"] == FLAGGED) & ~bets["stale"].astype(bool)
    n, dates, value, low, high, _ = resampled(
        bets["clv"][mine].astype(float), bets["game_date"][mine], RESAMPLES, SEED
    )
    status: Status = "ok"
    if value is None or n < LEAST_BETS:
        says = _gathering(n, LEAST_BETS, "bets")
    else:
        span = "" if low is None or high is None else f" ({_points(low)} to {_points(high)})"
        says = (
            f"The flagged bets' closing line value over {DAYS} days is {_points(value)}{span}, on {n:,} bets"
        )
        if dates >= LEAST_DATES and high is not None and high < 0:
            status, says = "fail", f"{says}: below zero with 95% confidence."
        elif value < 0:
            status, says = "warn", f"{says}: below zero."
        else:
            says += "."
    return Check(CLV, status, says, n, LEAST_BETS, dates=dates, value=value, low=low, high=high)


def _coverage(rows: Rows, stat: str) -> list[Check]:
    """How often each range of a statistic held what the players did. A range with no width has no
    answer, and isn't counted (``swish.backtest.live``)."""
    found = []
    for name, column, target in RANGES:
        held = rows[column][rows["stat"] == stat] if rows else np.empty(0)
        held = held[~np.isnan(held)]
        n = len(held)
        value = float(held.mean()) if n else None
        status: Status = "ok"
        if value is None or n < LEAST_PLAYER_GAMES:
            says = _gathering(n, LEAST_PLAYER_GAMES, "player-games")
        else:
            off = round(abs(value - target), 9)
            status = "fail" if off > FAIL_OFF else "warn" if off > WARN_OFF else "ok"
            says = (
                f"The middle {target:.0%} of the players' {stat} held {value:.1%} of {n:,} results over "
                f"{DAYS} days."
            )
        found.append(Check(name, status, says, n, LEAST_PLAYER_GAMES, stat=stat, value=value))
    return found


def _bias(rows: Rows, stat: str) -> Check:
    """The average miss of a statistic, above zero where the projections ran high. The players' misses of
    a game are averaged first, so that each game counts once."""
    if rows:
        mine = rows["stat"] == stat
        games, at = np.unique(rows["game_id"][mine].astype(str), return_inverse=True)
        apart = (rows["projected"] - rows["actual"])[mine]
        by_game = np.bincount(at, weights=apart, minlength=len(games)) / np.bincount(at, minlength=len(games))
    else:
        by_game = np.empty(0)
    n = len(by_game)
    value = float(by_game.mean()) if n else None
    se = float(by_game.std(ddof=1)) / math.sqrt(n) if n > 1 else None
    status: Status = "ok"
    if value is None or se is None or n < LEAST_GAMES:
        says = _gathering(n, LEAST_GAMES, "games")
    else:
        off = abs(value) > BIAS_SE * se
        whose = "the players' minutes" if stat == "minutes" else f"the {stat}"
        says = (
            f"The projections of {whose} ran {abs(value):.2f} {'high' if value > 0 else 'low'} on average "
            f"over {DAYS} days, on {n:,} games"
        )
        says += f", more than {BIAS_SE} standard errors of {se:.2f}." if off else "."
        status = "warn" if off else "ok"
    return Check(BIAS, status, says, n, LEAST_GAMES, stat=stat, value=value, se=se)


def _last_runs(rows: Rows) -> Rows:
    """The rows of each game's last cutoff alone."""
    if not rows:
        return rows
    place = {cutoff: at for at, cutoff in enumerate(PREFERRED)}
    at = np.array([place[cutoff] for cutoff in rows["cutoff"]])
    games, game = np.unique(rows["game_id"].astype(str), return_inverse=True)
    best = np.full(len(games), len(PREFERRED))
    np.minimum.at(best, game, at)
    mine = at == best[game]
    return {name: column[mine] for name, column in rows.items()}


def checks_of(bets: Rows, projections: Rows) -> tuple[Check, ...]:
    """The checks of some days' bets and projections, as their files have them. Either may be empty."""
    rows = _last_runs(projections)
    return (
        _clv(bets),
        *(check for stat in COVERED_STATS for check in _coverage(rows, stat)),
        *(_bias(rows, stat) for stat in BIASED_STATS),
    )


def _joined(files: Sequence[Path]) -> dict[str, np.ndarray]:
    """The rows of the files there are, laid end to end."""
    parts = [read_rows(file) for file in files if file.is_file()]
    return {name: np.concatenate([one[name] for one in parts]) for name in parts[0]} if parts else {}


def update(paths: Paths, day: date, now: datetime, bets_from: date | None = None) -> Drift:
    """Work out the checks for a morning, over the ``DAYS`` days before it, and keep them in
    ``state/drift.json``, whole or not at all. The bets of the days before ``bets_from``
    (``live_test_from`` in ``config/pricer.toml``) were flagged by an earlier rule and are left out."""
    folder = paths.backtests / "live"
    days = [day - timedelta(days=back) for back in range(DAYS, 0, -1)]
    counted = [one for one in days if bets_from is None or one >= bets_from]
    found = Drift(
        day=day,
        computed_at=now,
        first=days[0],
        last=days[-1],
        bets_from=bets_from,
        checks=checks_of(
            _joined([folder / f"{one.isoformat()}.bets.parquet" for one in counted]),
            _joined([folder / f"{one.isoformat()}.projections.parquet" for one in days]),
        ),
    )
    file = paths.writable(paths.drift_file)
    file.parent.mkdir(parents=True, exist_ok=True)
    staged = file.with_suffix(".json.new")
    staged.write_text(json.dumps(found.as_json(), indent=1) + "\n", encoding="utf-8")
    staged.replace(file)
    return found
