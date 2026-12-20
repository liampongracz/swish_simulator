"""The report of scored bets, as lines of text: what ``swish backtest edges`` and ``swish backtest
live`` print.

Every number is ``swish.backtest.bets.summarize``'s. Closing line value and profit are shown in
points of a hundred: a closing line value of +1.20 is a bet made 1.2 percentage points better than
the close, and a profit of -4.50 is 4.5 units lost for each 100 staked.
"""

from collections import Counter

import numpy as np

from swish.backtest.bets import ALTERNATE as FROM_ALTERNATE
from swish.backtest.bets import (
    ALTERNATES,
    GAME_LINES,
    GROUPS,
    HISTORY,
    HOWS,
    NO_CLOSE,
    NO_HISTORY,
    ONE_SIDED_CLOSE,
    PROPS,
    RULES,
    SAME_LINE,
    Summary,
    Table,
    summarize,
)
from swish.common.runs import RUNS
from swish.pricer.compare import SCORING_ONLY, STATUSES

__all__ = ["CONFIDENCE", "LEAST_DATES", "LIVE_BETS", "confirmed", "report_lines"]

# The share of resamples of the game dates in which flagged bets' closing line value must be above
# zero: the design's "positive closing line value on flagged bets with 95 percent confidence".
CONFIDENCE = 0.95
# The fewest live flagged bets the third part of the test is read on.
LIVE_BETS = 200
# The fewest game dates with a close that any part of the test is read on. The confidence comes
# from resampling dates, and a handful can't carry it: on two dates the share of resamples above
# zero can only be a quarter, three quarters or all of them.
LEAST_DATES = 10

_GROUP_WORDS = {GAME_LINES: "game lines", PROPS: "props, as one group", ALTERNATES: "alternate lines"}
_RULE_WORDS = {
    "flagged": "flagged (the model's own chance)",
    "candidates": "flagged, with the holds lifted",
    "blend_above_break_even": "blend above the break-even",
    "blend_by_1": "blend above it by 1 point",
    "blend_by_2": "blend above it by 2 points",
    "blend_by_3": "blend above it by 3 points",
    "blend_by_1_unheld": "by 1 point, gap and move holds kept",
    "blend_by_2_unheld": "by 2 points, gap and move holds kept",
    "blend_by_3_unheld": "by 3 points, gap and move holds kept",
    "off_market_model_agrees": "off-market, model on its side",
    "off_market_flagged": "off-market and flagged",
    "flagged_on_market": "flagged, not off-market",
}
_HOW_WORDS = {
    SAME_LINE: "at the bet's own line",
    FROM_ALTERNATE: "from a closing alternate line",
    HISTORY: "moved to the bet's line by the history of results",
    NO_CLOSE: "no close",
    ONE_SIDED_CLOSE: "a close with one side alone",
    NO_HISTORY: "a moved line with too little history",
}
_NAME = 36
HEADING = (
    f"  {'':<{_NAME}}{'Bets':>9}{'CLV':>8}{'Middle 90%':>18}{'Above 0':>9}"
    f"{'Profit':>9}{'Middle 90%':>19}{'Won':>8}"
)


def _points(value: float | None) -> str:
    return "--" if value is None else f"{100 * value:+.2f}"


def _span(low: float | None, high: float | None) -> str:
    return "" if low is None or high is None else f"{100 * low:+.2f} to {100 * high:+.2f}"


def _share(value: float | None) -> str:
    return "--" if value is None else f"{value:.1%}"


def _line(name: str, one: Summary) -> str:
    return (
        f"  {name:<{_NAME}}{one.bets:>9,}{_points(one.clv):>8}{_span(one.clv_low, one.clv_high):>18}"
        f"{_share(one.clv_above):>9}{_points(one.roi):>9}{_span(one.roi_low, one.roi_high):>19}"
        f"{_share(one.won):>8}"
    )


def confirmed(one: Summary, least: int = 1, least_dates: int = LEAST_DATES) -> bool:
    """Whether some bets pass the edge confirmation test: closing line value above zero in 95
    percent of the resamples of the game dates, on at least ``least`` bets with a close, on at
    least ``least_dates`` dates."""
    return (
        one.clv_above is not None
        and one.closes >= least
        and one.clv_dates >= least_dates
        and one.clv_above >= CONFIDENCE
    )


def _sources(table: Table) -> list[str]:
    counts = Counter(table.columns["close_how"].tolist())
    total = len(table)
    lines = [
        f"  {_HOW_WORDS[how]:<52}{counts[at]:>11,}{counts[at] / total:>8.1%}"
        for at, how in enumerate(HOWS)
        if counts[at]
    ]
    thin = int(np.sum(table.columns["close_thin"] & ~np.isnan(table.columns["close_prob"])))
    if thin:
        lines.append(
            f"  {thin:,} of those closes are of a thin market, one or two books' chance, and are left "
            "out of closing line value."
        )
    return lines


def report_lines(table: Table, part: str, *, least: int = 1) -> list[str]:
    """The report of a table of scored bets. ``part`` names the part of the edge confirmation test
    the bets are: "part 1, development", "part 2, the holdout" or "part 3, live". ``least`` is the
    fewest flagged bets that part is read on."""
    if not len(table):
        return ["No side had a price on offer, so there is no bet to score."]
    fresh = ~table.columns["stale"]
    everything = summarize(table, fresh)
    lines = [
        f"{everything.bets:,} bets on {everything.dates:,} dates: every side the pricer set beside the "
        "market that a bettable book had a price for, taken at the best price.",
    ]
    if everything.void:
        lines.append(
            f"  {everything.void:,} more were props of a player who didn't play: void, and left out."
        )
    stale = int((~fresh).sum())
    if stale:
        lines.append(f"  {stale:,} more are of runs whose inputs were out of date, scored apart at the end.")
    lines += ["", "Where each bet's closing chance came from:", *_sources(table.where(fresh))]

    flagged = RULES["flagged"](table) & fresh
    lines += [
        "",
        f"The edge confirmation test, {part}: closing line value on flagged bets, which passes above "
        f"zero in {CONFIDENCE:.0%} of resamples of the game dates.",
        "CLV and profit are in points of a hundred. Profit is of flat one-unit stakes, for reference only.",
        HEADING,
    ]
    for group in GROUPS:
        one = summarize(table, flagged & table.group(group))
        if one.bets:
            lines.append(_line(_GROUP_WORDS[group], one))
    lines.append(_line("all flagged bets", summarize(table, flagged)))
    for group in (PROPS, GAME_LINES):
        one = summarize(table, flagged & table.group(group))
        if not one.closes:
            lines.append(f"  No flagged bet on the {_GROUP_WORDS[group].split(',')[0]} has a close to score.")
        elif one.closes < least:
            lines.append(
                f"  The {_GROUP_WORDS[group].split(',')[0]}: {one.closes:,} flagged bets with a close so "
                f"far, of the {least:,} this part is read on."
            )
        elif one.clv_dates < LEAST_DATES:
            lines.append(
                f"  The {_GROUP_WORDS[group].split(',')[0]}: {one.closes:,} flagged bets with a close on "
                f"{one.clv_dates:,} dates, of the {LEAST_DATES} dates the test is read on."
            )
        else:
            verdict = "pass" if confirmed(one, least) else "don't pass"
            lines.append(
                f"  The {_GROUP_WORDS[group].split(',')[0]} {verdict}: {_points(one.clv)} on "
                f"{one.closes:,} flagged bets, above zero in {_share(one.clv_above)} of resamples."
            )

    lines += ["", "Flagged bets by cutoff:", HEADING]
    for cutoff in RUNS:
        at_cutoff = table.word("cutoff", cutoff)
        for group in GROUPS:
            one = summarize(table, flagged & at_cutoff & table.group(group))
            if one.bets:
                lines.append(_line(f"{cutoff}, {_GROUP_WORDS[group].split(',')[0]}", one))

    lines += [
        "",
        "What each hold keeps back, and the sides with no edge beside them. A hold that keeps back bets",
        "with a closing line value like the flagged ones' costs good bets, and one whose bets have none",
        "earns its place.",
    ]
    for cutoff in RUNS:
        at_cutoff = table.word("cutoff", cutoff) & fresh
        for group in GROUPS:
            in_group = at_cutoff & table.group(group)
            if not in_group.any():
                continue
            lines += ["", f"  {cutoff}, {_GROUP_WORDS[group].split(',')[0]}", HEADING]
            for status in STATUSES:
                if status == SCORING_ONLY:
                    continue
                one = summarize(table, in_group & table.word("status", status))
                if one.bets:
                    lines.append(_line(f"  {status}", one))

    lines += ["", "Flagged bets by market, with every bet on the market beside them:"]
    for cutoff in RUNS:
        at_cutoff = table.word("cutoff", cutoff) & fresh
        rows = []
        for market_key in table.market_keys:
            of_market = at_cutoff & table.market(market_key)
            one = summarize(table, of_market & flagged)
            if one.bets:
                rows.append(_line(f"  {market_key}"[:_NAME], one))
                rows.append(_line("    every bet on it", summarize(table, of_market)))
        if rows:
            lines += ["", f"  {cutoff}", HEADING, *rows]

    lines += [
        "",
        "Ways of choosing bets, side by side. The blend is of the model and the market in log odds, and",
        "only the markets with a blend weight in config/pricer.toml have one. A price is off the market",
        "when it is far better than the market's chance at its line.",
    ]
    for group in GROUPS:
        in_group = table.group(group) & fresh
        rows = []
        for rule, chosen in RULES.items():
            one = summarize(table, chosen(table) & in_group)
            if one.bets:
                rows.append(_line(_RULE_WORDS[rule], one))
        if rows:
            lines += ["", f"  {_GROUP_WORDS[group]}", HEADING, *rows]
        for cutoff in RUNS:
            at_cutoff = in_group & table.word("cutoff", cutoff)
            rows = []
            for rule, chosen in RULES.items():
                one = summarize(table, chosen(table) & at_cutoff)
                if one.bets:
                    rows.append(_line(_RULE_WORDS[rule], one))
            if rows and group == PROPS:
                lines += ["", f"  {_GROUP_WORDS[group]}, {cutoff}", HEADING, *rows]

    if stale:
        lines += ["", "The runs whose inputs were out of date, scored apart:", HEADING]
        lines.append(_line("flagged", summarize(table, ~fresh & RULES["flagged"](table))))
        lines.append(_line("every bet", summarize(table, ~fresh)))
    return lines
