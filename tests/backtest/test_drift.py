"""The drift alarm: the last 30 days' closing line value, coverage and bias, and the file they are left
in."""

import json
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from swish.backtest.audit import PREFERRED
from swish.backtest.bets import Around, summarize
from swish.backtest.drift import COVERED_STATS, Check, checks_of, update
from swish.backtest.live import score_day
from swish.backtest.record import write_rows
from swish.common import Paths
from swish.db import visit
from tests.backtest.test_live import DAY, live_game
from tests.helpers import seeded_database
from tests.pricer.helpers import CONFIG, played

TODAY = date(2027, 1, 20)
NOW = datetime(2027, 1, 20, 11, 5, tzinfo=UTC)


@pytest.fixture
def paths(home: Path) -> Paths:
    return seeded_database(home)


def bets(clv: Sequence[float], dates: int = 6, **more: Any) -> dict[str, np.ndarray]:
    """Flagged bets with a closing line value each, over some dates."""
    count = len(clv)
    rows = {
        "game_date": np.array(
            [TODAY - timedelta(days=1 + at % dates) for at in range(count)], "datetime64[D]"
        ),
        "status": np.array(["flagged"] * count, dtype=object),
        "stale": np.zeros(count, dtype=bool),
        "clv": np.array(clv, dtype=float),
    }
    return rows | {name: np.asarray(one) for name, one in more.items()}


def projections(
    stat: str,
    apart: Sequence[float],
    *,
    a_game: int = 1,
    inside: tuple[Sequence[float], Sequence[float]] | None = None,
    cutoff: str = "pre_tip",
) -> dict[str, np.ndarray]:
    """Projections of a statistic, each off by an amount, so many to a game."""
    count = len(apart)
    held = inside or (np.full(count, np.nan), np.full(count, np.nan))
    return {
        "game_id": np.array([f"g{at // a_game:04}" for at in range(count)], dtype=object),
        "cutoff": np.array([cutoff] * count, dtype=object),
        "stat": np.array([stat] * count, dtype=object),
        "projected": 20.0 + np.array(apart, dtype=float),
        "actual": np.full(count, 20.0),
        "inside_50": np.array(held[0], dtype=float),
        "inside_80": np.array(held[1], dtype=float),
    }


def joined(*parts: dict[str, np.ndarray]) -> dict[str, np.ndarray]:
    return {name: np.concatenate([one[name] for one in parts]) for name in parts[0]}


def one(checks: Sequence[Check], check: str, stat: str | None = None) -> Check:
    [found] = [each for each in checks if (each.check, each.stat) == (check, stat)]
    return found


def share(count: int, held: float) -> list[float]:
    """So many results, that share of them inside."""
    return [1.0 if at < round(count * held) else 0.0 for at in range(count)]


def test_with_too_little_to_go_by_every_check_is_ok_and_says_how_much_there_is() -> None:
    checks = checks_of({}, {})
    assert {check.status for check in checks} == {"ok"}
    assert {check.says for check in checks} == {
        "Gathering sample (0/30 bets).",
        "Gathering sample (0/200 player-games).",
        "Gathering sample (0/30 games).",
    }
    # However bad they look.
    checks = checks_of(
        bets([-0.2] * 29),
        joined(
            projections("points", [9.0] * 199, inside=([0.0] * 199, [0.0] * 199)),
            projections("margin", [9.0, 9.5] * 14),
        ),
    )
    assert {check.status for check in checks} == {"ok"}
    assert one(checks, "clv").says == "Gathering sample (29/30 bets)."
    assert one(checks, "coverage_50", "points").says == "Gathering sample (199/200 player-games)."
    assert one(checks, "bias", "margin").says == "Gathering sample (28/30 games)."


def test_closing_line_value_fails_below_zero_with_confidence_and_warns_below_it() -> None:
    sure = one(checks_of(bets([-0.03, -0.02, -0.025] * 12), {}), "clv")
    assert sure.status == "fail" and sure.high is not None and sure.high < 0
    assert sure.says.endswith("on 36 bets: below zero with 95% confidence.")
    # The same on four dates can only warn: a handful of dates can't carry the confidence.
    assert one(checks_of(bets([-0.03, -0.02, -0.025] * 12, dates=4), {}), "clv").status == "warn"
    # An average below zero that some dates are well above.
    unsure = one(checks_of(bets([-0.09, 0.05, -0.02, -0.08, 0.09, -0.01] * 6), {}), "clv")
    assert unsure.status == "warn" and unsure.high is not None and unsure.high > 0
    assert one(checks_of(bets([0.02, 0.01] * 20), {}), "clv").status == "ok"


def test_only_flagged_bets_with_a_close_and_fresh_inputs_count() -> None:
    clv = [-0.05] * 30 + [np.nan] * 5 + [-0.05] * 20
    status = np.array(["flagged"] * 45 + ["no_edge"] * 10, dtype=object)
    stale = np.array([False] * 35 + [True] * 10 + [False] * 10)
    assert one(checks_of(bets(clv, status=status, stale=stale), {}), "clv").n == 30


@pytest.mark.parametrize(
    ("held", "fifty", "eighty"),
    [
        ((0.50, 0.80), "ok", "ok"),
        ((0.45, 0.85), "ok", "ok"),
        ((0.44, 0.86), "warn", "warn"),
        ((0.57, 0.73), "warn", "warn"),
        ((0.58, 0.72), "fail", "fail"),
    ],
)
def test_coverage_warns_five_points_off_and_fails_past_seven(
    held: tuple[float, float], fifty: str, eighty: str
) -> None:
    rows = projections("rebounds", [0.0] * 200, inside=(share(200, held[0]), share(200, held[1])))
    checks = checks_of({}, rows)
    assert (one(checks, "coverage_50", "rebounds").status, one(checks, "coverage_80", "rebounds").status) == (
        fifty, eighty,
    )  # fmt: skip
    # The other statistics have none of their own.
    assert one(checks, "coverage_50", "points").n == 0


def test_a_range_with_no_width_is_not_counted() -> None:
    nothing = [np.nan] * 50
    rows = projections("assists", [0.0] * 250, inside=(share(200, 0.5) + nothing, share(200, 0.8) + nothing))
    checks = checks_of({}, rows)
    assert (one(checks, "coverage_50", "assists").n, one(checks, "coverage_50", "assists").value) == (
        200,
        0.5,
    )


def test_bias_is_judged_by_the_game_and_warns_past_two_and_a_half_standard_errors() -> None:
    # Off by 1 on average over 30 games, with a standard error of about 0.18 and then of about 1.
    assert one(checks_of({}, projections("total", [0.0, 2.0] * 15)), "bias", "total").status == "warn"
    assert one(checks_of({}, projections("total", [-4.6, 6.6] * 15)), "bias", "total").status == "ok"
    # Ten players of a game are one game, not ten.
    few = one(checks_of({}, projections("minutes", [1.0, 1.2] * 100, a_game=10)), "bias", "minutes")
    assert (few.n, few.status) == (20, "ok")
    many = one(checks_of({}, projections("minutes", [-1.0, -1.2, -1.4] * 100, a_game=10)), "bias", "minutes")
    assert (many.n, many.status) == (30, "warn")
    assert many.says.startswith("The projections of the players' minutes ran 1.20 low on average")


def test_a_game_counts_once_at_its_last_cutoff() -> None:
    off = {"morning": 5.0, "afternoon": 3.0, "pre_tip": 1.0}
    assert set(off) == set(PREFERRED)
    rows = joined(*(projections("margin", [apart] * 4, cutoff=cutoff) for cutoff, apart in off.items()))
    # The fifth game has no pre-tip run, so its afternoon run is its last.
    fifth = projections("margin", [3.0], cutoff="afternoon") | {"game_id": np.array(["g9"], dtype=object)}
    check = one(checks_of({}, joined(rows, fifth)), "bias", "margin")
    assert (check.n, check.value) == pytest.approx((5, (4 * 1.0 + 3.0) / 5))


def keep(paths: Paths, day: date, name: str, rows: dict[str, np.ndarray]) -> None:
    folder = paths.backtests / "live"
    folder.mkdir(parents=True, exist_ok=True)
    write_rows(rows, folder / f"{day.isoformat()}.{name}.parquet")


def test_the_file_has_the_last_thirty_days_and_the_bets_of_the_rule_there_is_now(paths: Paths) -> None:
    for back in (31, 30, 10, 1, 0):
        day = TODAY - timedelta(days=back)
        keep(paths, day, "bets", bets([-0.05] * 20) | {"game_date": np.array([day] * 20, "datetime64[D]")})
        keep(paths, day, "projections", projections("margin", [2.0]))
    found = update(paths, TODAY, NOW, bets_from=TODAY - timedelta(days=10))

    # Yesterday's and the tenth day's bets, and the projections of the three days in the window.
    assert (one(found.checks, "clv").n, one(found.checks, "clv").dates) == (40, 2)
    record = json.loads(paths.drift_file.read_text(encoding="utf-8"))
    assert (record["day"], record["from"], record["to"], record["bets_from"]) == (
        "2027-01-20", "2026-12-21", "2027-01-19", "2027-01-10",
    )  # fmt: skip
    assert record["status"] == found.status == "warn"
    assert [(each["check"], each["stat"]) for each in record["checks"]] == [
        (each.check, each.stat) for each in found.checks
    ]
    assert not list(paths.state.glob("drift.json.*"))
    # Nothing at all is a morning like any other.
    assert update(paths, TODAY + timedelta(days=200), NOW).status == "ok"
    assert json.loads(paths.drift_file.read_text(encoding="utf-8"))["bets_from"] is None


def test_the_figures_are_the_scorings_own(paths: Paths) -> None:
    live_game(paths, played(400))
    with visit(paths) as db:
        db.execute("UPDATE output.market_edges SET status = 'flagged' WHERE market_key = 'player_points'")
    day = score_day(paths, DAY, CONFIG, Around([]), NOW)
    assert day.table is not None
    found = update(paths, DAY + timedelta(days=1), NOW)
    flagged = summarize(day.table, day.table.word("status", "flagged"))
    clv = one(found.checks, "clv")
    assert flagged.closes > 0
    assert (clv.n, clv.dates, clv.value) == (flagged.closes, flagged.clv_dates, flagged.clv)
    mine = day.projections["stat"] == "minutes"
    apart = (day.projections["projected"] - day.projections["actual"])[mine]
    assert one(found.checks, "bias", "minutes").value == pytest.approx(float(apart.mean()))
    # How far each result fell inside its range is taken as the scoring kept it, a part of one too.
    for name, column in (("coverage_50", "inside_50"), ("coverage_80", "inside_80")):
        for stat in COVERED_STATS:
            kept = day.projections[column][day.projections["stat"] == stat]
            assert one(found.checks, name, stat).value == pytest.approx(float(kept.mean()))
    parts = day.projections["inside_80"]
    assert ((parts > 0) & (parts < 1)).any()
