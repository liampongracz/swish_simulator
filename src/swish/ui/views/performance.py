"""The Performance page (build step U7): whether the projections are calibrated and the flagged bets beat the
closing line.

Every figure is one the morning's scoring or a backtest stored. The scores come from the working copy,
which the scoring makes again when it is done, and the drift alarm from the file it leaves.
"""

from collections.abc import Sequence
from typing import Any

import pandas as pd
import streamlit as st

from swish.common import runs
from swish.ui import address, chrome, confirmation, data, format, queries, score_charts
from swish.ui.disk import DriftAlarm, read_drift
from swish.ui.queries import FLAGGED, FLAGGED_PROPS, LIVE, BacktestRecord, PerformancePage, StoredScore
from swish.ui.views.edges import banner
from swish.ui.views.slate import RUN_NAMES

# Which backtest is shown. The address has it too.
_SHOWN = "picked_backtest"
_CUTOFF, _BREAKDOWN = "performance_cutoff", "performance_breakdown"
_SPLITS = {"development": "Development", "holdout": "Season held back", "live": "Live"}
_BADGE = {"ok": "green", "warn": "orange", "fail": "red"}
_DRIFT_SAID = {"ok": "No drift", "warn": "Drifting", "fail": "Drifted"}
_CHECKS = {
    "clv": "Closing line value", "coverage_50": "Middle 50%", "coverage_80": "Middle 80%", "bias": "Bias",
}  # fmt: skip
_BY_MARKET, _BY_STATUS, _BY_RULE = "Market", "Status", "Way of choosing"
# The statistics of a scorecard, in the pages' order, and the game's own first.
_STATS = ("margin", "total", *format.STATS)
_STAT_NAMES = {"margin": "Margin", "total": "Total"}

type Scores = dict[tuple[str, str], StoredScore]


def _by_name(scores: Sequence[StoredScore]) -> Scores:
    return {(one.segment, one.metric): one for one in scores}


def _value(scores: Scores, segment: str, metric: str) -> float | None:
    found = scores.get((segment, metric))
    return None if found is None else found.value


def _name(record: BacktestRecord) -> str:
    if record.backtest_run_id == LIVE:
        return f"Live, every day so far ({record.start_date:%b %-d} to {record.end_date:%b %-d, %Y})"
    split = _SPLITS.get(record.split, record.split)
    return (
        f"{split}, {record.start_date:%b %-d, %Y} to {record.end_date:%b %-d, %Y} · {record.backtest_run_id}"
    )


# How things stand.


def _figure(check: str, value: float | None) -> str:
    if value is None:
        return ""
    if check == "clv":
        return confirmation.points(value)
    return format.percent(value) if check.startswith("coverage") else f"{value:+.2f}"


def drift_card(alarm: DriftAlarm | None) -> None:
    """The last 30 days, by the file the morning's scoring wrote."""
    with st.container(border=True, height="stretch"):
        st.markdown("**The last 30 days**")
        if alarm is None:
            st.caption("The drift alarm hasn't been worked out yet. The morning's scoring does it.")
            return
        if alarm.status == "ok" and all(check.n < check.needed for check in alarm.checks):
            st.badge("Too early to say", color="gray")
        else:
            st.badge(_DRIFT_SAID.get(alarm.status, alarm.status), color=_BADGE.get(alarm.status, "gray"))  # type: ignore[arg-type]
        for check in alarm.checks:
            if check.status != "ok":
                st.markdown(f":{_BADGE.get(check.status, 'gray')}[{check.says}]")
        clv = next((check for check in alarm.checks if check.check == "clv"), None)
        if clv is not None and clv.status == "ok":
            st.markdown(clv.says)
        st.caption(f"{alarm.first:%b %-d} to {alarm.last:%b %-d}, worked out {alarm.day:%b %-d}.")
        with st.expander("Every check"):
            st.table(
                pd.DataFrame(
                    {
                        "Check": _CHECKS.get(check.check, check.check),
                        "Of": "Flagged bets" if check.stat is None
                        else _STAT_NAMES.get(check.stat, format.stat(check.stat)),
                        "Status": check.status,
                        "Figure": _figure(check.check, check.value),
                        "Results": f"{check.n:,} of {check.needed:,} needed" if check.n < check.needed
                        else f"{check.n:,}",
                    }
                    for check in alarm.checks
                ).style.apply(format.status_style, subset=["Status"]),
                hide_index=True, border="horizontal",
            )  # fmt: skip


def overrides_card(page: PerformancePage) -> None:
    """Whether what the user enters helps, in the overridden player's minutes."""
    with st.container(border=True, height="stretch"):
        st.markdown("**With and without the overrides**")
        found = _by_name(page.override_scores)
        segment = "override=all|stat=minutes"
        scored, gain = found.get((segment, "scored")), found.get((segment, "gain"))
        if scored is None or gain is None:
            st.caption("No override has been scored yet. Each is scored the morning after its game.")
        else:
            won = found.get((segment, "win_rate"))
            left, middle, right = st.columns(3)
            left.metric("Scored", f"{scored.n:,}", help="Overrides whose game has been run both ways.")
            middle.metric(
                "Closer with it", "" if won is None else format.percent(won.value),
                help="Of the overrides that moved the player's minutes, the share the run with it was closer "
                "on.",
            )  # fmt: skip
            right.metric(
                "Average gain", f"{gain.value:+.1f} min",
                help="How much closer to the minutes he played the run with the override was.",
            )  # fmt: skip
        st.page_link(
            address.OVERRIDES_PAGE, label="Scores by type and source", icon=":material/arrow_forward:"
        )


# The scorecard.


def _bets_row(name: str, scores: Scores, segment: str) -> dict[str, Any] | None:
    clv, roi = scores.get((segment, "clv")), scores.get((segment, "roi"))
    if clv is None and roi is None:
        return None
    span = "" if clv is None or clv.low is None or clv.high is None else (
        f"{confirmation.points(clv.low)} to {confirmation.points(clv.high)}"
    )  # fmt: skip
    return {
        "": name,
        "Bets": "" if clv is None else f"{clv.n:,}",
        "CLV": "" if clv is None else confirmation.points(clv.value),
        "Middle 90%": span,
        "Above zero": format.percent(_value(scores, segment, "clv_above_zero")),
        "Return": confirmation.points(None if roi is None else roi.value),
        "Won": format.percent(_value(scores, segment, "win_rate")),
        "Model's edge": confirmation.points(_value(scores, segment, "model_edge")),
    }


def _bets_table(rows: Sequence[dict[str, Any]], first: str = "") -> None:
    """The rows as a table, without the columns none of them fills."""
    frame = pd.DataFrame(rows).fillna("")
    frame = frame[[name for name in frame if name == "" or any(frame[name])]]
    st.table(frame.rename(columns={"": first}), hide_index=True, border="horizontal")


def bets_scorecard(page: PerformancePage) -> None:
    """The flagged bets, beside the backtest this one was set against and the past seasons'."""
    scores = _by_name(page.scores)
    rows = [
        _bets_row("Flagged props", scores, FLAGGED_PROPS),
        _bets_row("Every flagged bet", scores, "rule=flagged"),
    ]
    if page.reference is not None:
        rows.append(
            _bets_row(
                f"Reference: {page.reference.backtest_run_id}", _by_name(page.reference_scores), FLAGGED_PROPS
            )
        )
    mine = [row for row in rows if row is not None]
    st.markdown("**Flagged bets**")
    if not mine:
        st.caption("None of its flagged bets has been scored.")
    past = [
        {"": one.name, "Bets": f"{one.bets:,}", "CLV": confirmation.points(one.clv),
         "Return": confirmation.points(one.roi)}
        for one in confirmation.PAST_SEASONS
    ]  # fmt: skip
    _bets_table([*mine, *past])
    st.caption(
        "CLV is the closing chance less the break-even of the price taken, and the middle 90% is over "
        "resamples of the game dates. The return is of one unit a bet. The last two rows are the flag rule "
        "on the flagged props of the seasons it was chosen on and checked on."
    )


def projections_scorecard(page: PerformancePage) -> None:
    """The projections of every player who played and of the game, at one cutoff."""
    scores, reference = _by_name(page.scores), _by_name(page.reference_scores)
    st.markdown("**Projections**")
    there = [
        cutoff for cutoff in runs.RUNS
        if any(one.segment.startswith(f"cutoff={cutoff}|stat=") for one in page.scores)
    ]  # fmt: skip
    if not there:
        st.caption("This backtest scored bets alone.")
        return
    cutoff = _cutoff(there, "projections")
    rows = []
    for stat in _STATS:
        segment = f"cutoff={cutoff}|stat={stat}"
        missed = scores.get((segment, "mae"))
        if missed is None:
            continue
        row = {
            "Statistic": _STAT_NAMES.get(stat, format.stat(stat)),
            "Results": f"{missed.n:,}",
            "Average miss": f"{missed.value:.2f}",
            "Bias": f"{_value(scores, segment, 'bias') or 0.0:+.2f}",
            "In the middle 50%": format.percent(_value(scores, segment, "coverage_50")),
            "In the middle 80%": format.percent(_value(scores, segment, "coverage_80")),
        }
        if reference:
            theirs = _value(reference, segment, "mae")
            row["Reference's miss"] = "" if theirs is None else f"{theirs:.2f}"
        rows.append(row)
    st.table(pd.DataFrame(rows), hide_index=True, border="horizontal")
    st.caption(
        "Bias is above zero where the projections ran high. The middle ranges should hold 50% and 80% of the "
        "results. Those of the statistics that are nearly always 0, 1 or 2 read low, since only the "
        "percentiles are stored."
    )


def _cutoff(there: Sequence[str], where: str) -> str:
    picked = st.segmented_control(
        "Run", there, default=there[-1], required=True, format_func=RUN_NAMES.__getitem__,
        key=f"{_CUTOFF}_{where}",
    )  # fmt: skip
    return picked or there[-1]


# Closing line value.


def clv_over_time(page: PerformancePage) -> None:
    st.subheader("Closing line value, live")
    if not page.days:
        st.caption("No live day's flagged props have been scored against the close yet.")
        return
    st.altair_chart(score_charts.clv_chart(page.days, confirmation.PAST_SEASONS))
    last = page.days[-1]
    past = " and ".join(f"{confirmation.points(one.clv)} ({one.name})" for one in confirmation.PAST_SEASONS)
    st.caption(
        f"The flagged props of {format.count(len(page.days), 'day')}, {last.bets_so_far:,} bets with a "
        f"close. The dashed lines are {past}."
    )
    with st.expander("As a table"):
        st.table(
            pd.DataFrame(
                {
                    "Day": f"{one.day:%a %b %-d}", "Bets": f"{one.bets:,}",
                    "CLV": confirmation.points(one.clv), "Bets so far": f"{one.bets_so_far:,}",
                    "CLV so far": confirmation.points(one.clv_so_far),
                }
                for one in reversed(page.days)
            ),
            hide_index=True, border="horizontal",
        )  # fmt: skip


def _segments(page: PerformancePage, by: str, cutoff: str) -> list[tuple[str, str]]:
    """The segments of a breakdown, each with its name, in the order stored."""
    start, end = {
        _BY_MARKET: (f"cutoff={cutoff}|market=", f"|status={FLAGGED}"),
        _BY_STATUS: (f"cutoff={cutoff}|status=", ""),
        _BY_RULE: ("rule=", f"|cutoff={cutoff}|group=props"),
    }[by]
    found = dict.fromkeys(one.segment for one in page.scores)
    named = [
        (one.removeprefix(start).removesuffix(end), one)
        for one in found
        if one.startswith(start) and one.endswith(end)
    ]
    return [(format.words(name).capitalize(), segment) for name, segment in named if "|" not in name]


def breakdown(page: PerformancePage) -> None:
    """The bets of the backtest shown, split by market, by status or by the way of choosing them."""
    st.subheader("The bets split up")
    there = [
        cutoff
        for cutoff in runs.RUNS
        if any(f"cutoff={cutoff}|status=" in one.segment for one in page.scores)
    ]
    if not there:
        st.caption("None of its bets has been scored.")
        return
    left, right = st.columns([2, 3])
    with left:
        by = st.segmented_control(
            "By", (_BY_MARKET, _BY_STATUS, _BY_RULE), default=_BY_MARKET, required=True, key=_BREAKDOWN
        ) or _BY_MARKET  # fmt: skip
    with right:
        cutoff = _cutoff(there, "bets")
    scores = _by_name(page.scores)
    rows = [
        row for name, segment in _segments(page, by, cutoff)
        if (row := _bets_row(name, scores, segment)) is not None
    ]  # fmt: skip
    if not rows:
        st.caption("Nothing was flagged at this cutoff.")
        return
    _bets_table(rows, by)
    said = {
        _BY_MARKET: "The flagged bets of each market.",
        _BY_STATUS: "Every bet with each status. A hold earns its place where what it holds back does worse.",
        _BY_RULE: "The props each rule would have bet on. The pricer's own is Flagged.",
    }  # fmt: skip
    st.caption(said[by])


def _follow_pick() -> None:
    """Keep the backtest picked in the address."""
    address.write(**{address.BACKTEST: st.session_state.get(_SHOWN)})


def _picked(records: Sequence[BacktestRecord]) -> str:
    """The backtest to show: the one in the address, or every live day as one."""
    known = {one.backtest_run_id: one for one in records}
    asked = address.read(address.BACKTEST)
    st.session_state[_SHOWN] = asked if asked in known else next(iter(known))
    return st.selectbox(
        "Show", list(known), format_func=lambda one: _name(known[one]), key=_SHOWN, on_change=_follow_pick
    )


def render() -> None:
    st.title("Performance")
    st.caption("How the projections and the flagged bets have done, by the morning's scoring.")
    live_test_from = data.runtime().settings.pricer.live_test_from
    records = chrome.ask(queries.recorded_backtests, history=True)
    if records is None:
        return
    # With none recorded the page is still asked for: its cards say what there isn't yet.
    shown = LIVE if not records else _picked(records)
    page = chrome.ask(queries.performance_page, shown, live_test_from, history=True)
    if page is None:
        return
    banner(page.test, live_test_from)
    left, right = st.columns(2)
    with left:
        drift_card(read_drift(data.runtime().paths))
    with right:
        overrides_card(page)
    st.subheader("Scorecard")
    if page.record is None:
        st.info(
            "No live day has been scored yet. The morning after a day with live runs, `swish backtest live` "
            "scores them.",
            icon=":material/hourglass_empty:",
        )
    else:
        st.caption(page.record.description)
        bets_scorecard(page)
        projections_scorecard(page)
    clv_over_time(page)
    if page.record is not None:
        breakdown(page)


if __name__ == "__main__":
    render()
