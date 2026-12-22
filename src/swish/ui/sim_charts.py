"""One player's or one game's simulated games, read from the run's files and drawn.

A run keeps every simulated game in two Parquet files (``swish.simulator.files``), and the database
keeps only their summaries. A chart of a whole distribution therefore reads the files, and it reads one
player at a time, which takes a few milliseconds where the whole run would take seconds.

The files are dropped after a while. Everything here that reads them gives None once they are gone, and
``quantile_chart`` then draws the percentiles the database still has.

The charts keep to the app's colors: blue is the model and grey is the market. A darker and a lighter
blue are the two sides of a line, which the legend names with their shares, so the shades are never
needed to tell them apart. Both blues read on a light and on a dark page.
"""

from collections.abc import Iterable, Sequence
from datetime import datetime
from pathlib import Path

import altair as alt
import duckdb
import numpy as np
import pandas as pd

from swish.common import EASTERN
from swish.simulator.files import PLAYERS_FILE, TEAMS_FILE
from swish.ui import format, queries
from swish.ui.queries import OddsPoint, StatSummary

# What a chart is once its height is set, which may be layers or one of them alone.
type Chart = alt.LayerChart | alt.FacetChart

MINUTES = "minutes"
# Each statistic a player's chart can show, by its name in output.projections, and the columns it is
# added up from: the first set a run has all of. The loop writes the box score's own columns and the
# baseline writes the names on the left. The pricer counts them the same way (``swish.pricer.stats``),
# and tests/ui/test_sim_charts.py holds the two together.
STAT_COLUMNS: dict[str, tuple[tuple[str, ...], ...]] = {
    "points": (("points",),),
    "rebounds": (("rebounds",), ("oreb", "dreb")),
    "assists": (("assists",), ("ast",)),
    "threes_made": (("threes",), ("fg3m",)),
    "steals": (("steals",), ("stl",)),
    "blocks": (("blocks",), ("blk",)),
    "turnovers": (("turnovers",), ("tov",)),
    "field_goals_made": (("fgm",),),
    "free_throws_made": (("ftm",),),
    "free_throws_attempted": (("fta",),),
}
COMBINATIONS: dict[str, tuple[str, ...]] = {
    "points_rebounds_assists": ("points", "rebounds", "assists"),
    "points_rebounds": ("points", "rebounds"),
    "points_assists": ("points", "assists"),
    "rebounds_assists": ("rebounds", "assists"),
    "blocks_steals": ("blocks", "steals"),
}
# What the baseline puts in a game the player enters where it has no rate of his to draw from.
_NOTHING_DRAWN = -1

# The two sides of a line, in the model's color and a lighter one.
OVER, UNDER = format.MODEL_BLUE, "#6d97ee"
# The best price's line, where a book posts another line than the market's.
BEST = "#f47230"

_HEIGHT = 260
# How wide a bar of the minutes chart is.
_MINUTES_BIN = 2


def _columns_of(there: Iterable[str], stat_name: str) -> list[str] | None:
    """The columns a statistic is added up from, among those a run has. None where it hasn't them."""
    held = set(there)
    found: list[str] = []
    for part in COMBINATIONS.get(stat_name, (stat_name,)):
        columns = next((one for one in STAT_COLUMNS.get(part, ()) if held.issuperset(one)), None)
        if columns is None:
            return None
        found.extend(columns)
    return found


def _read(statement: str, file: Path, *values: int) -> dict[str, np.ndarray]:
    with duckdb.connect() as scratch:
        found: dict[str, np.ndarray] = scratch.execute(statement, [str(file), *values]).fetchnumpy()
    return found


def read_player_distribution(
    sims_folder: str | Path | None, player_id: int, stat_name: str
) -> np.ndarray | None:
    """One statistic of one player in each simulated game he took the floor in, which are the games his
    projection and his props are counted over. None where the files are gone, or the run has no such
    statistic of his."""
    if sims_folder is None or not (file := Path(sims_folder) / PLAYERS_FILE).is_file():
        return None
    lines = _read(queries.SIMULATED_LINES, file, player_id)
    if stat_name == MINUTES:
        values: np.ndarray = lines["seconds"].astype(float) / 60
        return values if len(values) else None
    columns = _columns_of(lines, stat_name)
    if columns is None:
        return None
    drawn = np.logical_and.reduce([lines[one] != _NOTHING_DRAWN for one in columns])
    values = np.sum([lines[one].astype(np.int64) for one in columns], axis=0)[drawn]
    return values if len(values) else None


def read_game_distribution(sims_folder: str | Path | None) -> tuple[np.ndarray, np.ndarray] | None:
    """The home team's margin and both teams' points in every simulated game, or None where the files are
    gone."""
    if sims_folder is None or not (file := Path(sims_folder) / TEAMS_FILE).is_file():
        return None
    scores = _read(queries.SIMULATED_SCORES, file)
    return scores["margin"], scores["total"]


def _sides(values: np.ndarray, line: float | None) -> np.ndarray:
    if line is None:
        return np.full(len(values), "All games")
    return np.where(values > line, "Over", np.where(values < line, "Under", "On the line"))


def bins_of(values: np.ndarray, width: float, line: float | None = None) -> pd.DataFrame:
    """How many games fall in each bar, by the side of the line they are on. A bar a line falls inside,
    which only a bar of minutes can be, is split between the two sides."""
    # A whole number sits in the middle of its bar, and a stretch of minutes starts at its left edge.
    shift = 0.5 if width == 1 else 0.0
    start = np.floor((values + shift) / width) * width - shift
    frame = pd.DataFrame({"start": start, "side": _sides(values, line)})
    counted = frame.groupby(["start", "side"], sort=True).size().rename("games").reset_index()
    counted["end"] = counted["start"] + width
    counted["share"] = counted["games"] / len(values)
    counted["covers"] = [
        f"{one + shift:g}" if width == 1 else f"{one:g} to {one + width:g}" for one in counted["start"]
    ]
    return counted


def _rules(marks: Sequence[tuple[str, float, str]]) -> list[alt.Chart]:
    """A dashed line across the chart at each place in its color, with its name beside its top. The names
    are each at a height of their own, since two lines are often half a point apart."""
    layers: list[alt.Chart] = []
    for number, (name, at, color) in enumerate(marks):
        base = alt.Chart(pd.DataFrame({"name": [name], "at": [at]})).encode(
            x="at:Q", tooltip=[alt.Tooltip("name:N", title="Line")]
        )
        layers += [
            base.mark_rule(color=color, strokeWidth=2, strokeDash=[6, 4]),
            base.mark_text(
                align="left", baseline="top", dx=6, dy=0, fontSize=12, fontWeight="bold", color=format.INK
            ).encode(text="name:N", y=alt.value(4 + 16 * number)),
        ]
    return layers


def _histogram(
    counted: pd.DataFrame, x_title: str, marks: Sequence[tuple[str, float, str]], sides: dict[str, str]
) -> Chart:
    """The bars, their legend where there are two sides, and the lines over them. ``sides`` has each
    side's name in the legend."""
    counted = counted.assign(named=counted["side"].map(sides))
    colors = {"Over": OVER, "Under": UNDER, "On the line": format.MARKET_GREY, "All games": UNDER}
    present = [side for side in colors if (counted["side"] == side).any()]
    legend = alt.Legend(title=None, orient="top") if len(present) > 1 else None
    # The bars have square corners: given round ones, this version of Vega draws no bars at all.
    bars = (
        alt.Chart(counted)
        .mark_bar(binSpacing=1)
        .encode(
            x=alt.X(
                "start:Q",
                bin="binned",
                title=x_title,
                axis=alt.Axis(grid=False, tickMinStep=1),
                scale=alt.Scale(nice=False),
            ),
            x2="end:Q",
            y=alt.Y("share:Q", title="Share of simulated games", axis=alt.Axis(format="%", tickCount=4)),
            color=alt.Color(
                "named:N",
                scale=alt.Scale(
                    domain=[sides[one] for one in present], range=[colors[one] for one in present]
                ),
                legend=legend,
            ),
            tooltip=[
                alt.Tooltip("covers:N", title=x_title),
                alt.Tooltip("share:Q", title="Share", format=".1%"),
                alt.Tooltip("games:Q", title="Simulated games", format=","),
            ],
        )
    )
    return alt.layer(bars, *_rules(marks)).properties(height=_HEIGHT)


def player_histogram_chart(
    values: np.ndarray, stat_name: str, prop_line: float | None = None, best_line: float | None = None
) -> Chart:
    """A player's simulated games by one statistic, a bar for each number or for every two minutes, split
    at the prop's line. The market's line is grey, and the best price's is drawn when it is another."""
    counted = bins_of(values, _MINUTES_BIN if stat_name == MINUTES else 1, prop_line)
    shares = counted.groupby("side")["games"].sum() / len(values)
    sides = {
        side: side if side == "All games" else f"{side} {format.line(prop_line)}: {format.percent(share)}"
        for side, share in shares.items()
    }
    if "On the line" in sides:
        sides["On the line"] = f"Exactly {format.line(prop_line)}: {format.percent(shares['On the line'])}"
    marks = []
    if prop_line is not None:
        marks.append((f"Market {format.line(prop_line)}", prop_line, format.MARKET_GREY))
    if best_line is not None and best_line != prop_line:
        marks.append((f"Best price {format.line(best_line)}", best_line, BEST))
    return _histogram(counted, format.stat(stat_name), marks, sides)


def game_market_chart(
    values: np.ndarray,
    title: str,
    market: tuple[str, float] | None = None,
    fair: tuple[str, float] | None = None,
) -> Chart:
    """The simulated margins or totals, with the market's line and the model's fair line. Each line is its
    name and its place on the axis, since a spread of -4.5 is a margin of 4.5."""
    marks = []
    if market is not None:
        marks.append((*market, format.MARKET_GREY))
    if fair is not None:
        marks.append((*fair, OVER))
    return _histogram(bins_of(values, 1), title, marks, {"All games": "All games"})


def quantile_chart(summary: StatSummary, stat_name: str, prop_line: float | None = None) -> Chart | None:
    """What is left to draw of a run whose files are gone: the middle 80 and 50 percent of the simulated
    games and their median. None for a statistic with no percentiles."""
    if summary.p50 is None:
        return None
    spans = pd.DataFrame(
        [
            ("10th to 90th percentile", summary.p10, summary.p90, UNDER),
            ("25th to 75th percentile", summary.p25, summary.p75, OVER),
        ],
        columns=["covers", "low", "high", "color"],
    )
    tips = [alt.Tooltip(f"{one}:{kind}") for one, kind in (("covers", "N"), ("low", "Q"), ("high", "Q"))]
    bands = (
        alt.Chart(spans)
        .mark_bar(height=22, cornerRadius=3)
        .encode(
            x=alt.X("low:Q", title=format.stat(stat_name), scale=alt.Scale(zero=False, nice=True)),
            x2="high:Q",
            y=alt.Y("covers:N", title=None, sort=None, axis=alt.Axis(labelLimit=220)),
            color=alt.Color("color:N", scale=None),
            tooltip=tips,
        )
    )
    marks = [(f"Median {summary.p50:.1f}", summary.p50, OVER)]
    if prop_line is not None:
        marks.append((f"Market {format.line(prop_line)}", prop_line, format.MARKET_GREY))
    return alt.layer(bands, *_rules(marks)).properties(height=140)


# What each game market's chart is called, and how its axis is written.
_TIMELINE = {
    "spreads": ("Home team's spread", "+.1f"),
    "totals": ("Total points", ".1f"),
    "h2h": ("Home team's chance to win", ".0%"),
}


def odds_timeline_chart(
    points: Sequence[OddsPoint], market_key: str, run_times: Iterable[tuple[str, datetime]]
) -> Chart | None:
    """How the market moved through the day on one game market, with the moment of each run marked. The
    three markets have scales of their own, so each is a chart of its own. None with nothing to draw."""
    title, written = _TIMELINE[market_key]
    frame = pd.DataFrame(
        {
            "at": one.snapshot_at.astimezone(EASTERN).replace(tzinfo=None),
            "value": one.market_prob if market_key == "h2h" else one.line,
            "chance": one.market_prob,
            "books": one.n_books,
            "clock": format.clock(one.snapshot_at),
        }
        for one in points
        if one.market_key == market_key
    )
    if frame.empty:
        return None
    side = "Home covers" if market_key == "spreads" else "Over" if market_key == "totals" else "Home wins"
    line = (
        alt.Chart(frame)
        .mark_line(
            interpolate="step-after", strokeWidth=2, color=format.MARKET_GREY,
            point=alt.OverlayMarkDef(size=60, filled=True, color=format.MARKET_GREY),
        )
        .encode(
            x=alt.X("at:T", title=None, axis=alt.Axis(format="%-I:%M %p", grid=False, tickCount=5)),
            y=alt.Y(
                "value:Q", title=None, scale=alt.Scale(zero=False, padding=12),
                axis=alt.Axis(format=written, tickCount=4),
            ),
            tooltip=[
                alt.Tooltip("clock:N", title="Snapshot"),
                alt.Tooltip("value:Q", title=title, format=written),
                alt.Tooltip("chance:Q", title=side, format=".1%"),
                alt.Tooltip("books:Q", title="Books"),
            ],
        )
    )  # fmt: skip
    first, last = frame["at"].min(), frame["at"].max()
    runs = pd.DataFrame(
        [
            (name, moment, format.clock(at))
            for name, at in run_times
            if first <= (moment := at.astimezone(EASTERN).replace(tzinfo=None)) <= last
        ],
        columns=["name", "at", "clock"],
    )
    ticks = (
        alt.Chart(runs)
        .mark_rule(strokeWidth=1.5, strokeDash=[6, 4], color=format.MODEL_BLUE)
        .encode(x="at:T", tooltip=[alt.Tooltip("name:N", title="Run"), alt.Tooltip("clock:N", title="Made")])
    )
    return alt.layer(ticks, line).properties(height=180, title=title)
