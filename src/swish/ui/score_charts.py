"""The chart of the Performance page: the closing line value of the flagged bets, day by day.

It keeps to the app's colors, as ``swish.ui.sim_charts`` does: blue is the model's bets, the lighter blue
each day by itself and the darker one every day so far, and grey is what they are read beside.
"""

from collections.abc import Sequence
from typing import Any

import altair as alt
import pandas as pd

from swish.ui import format
from swish.ui.confirmation import PastSeason
from swish.ui.queries import LiveDay
from swish.ui.sim_charts import Chart

EACH_DAY, SO_FAR = "Each day", "Every day so far"
_COLORS = {EACH_DAY: "#6d97ee", SO_FAR: format.MODEL_BLUE}
_HEIGHT = 260
# The bars are this wide until there are so many days that they fill the width between them.
_BAR, _FEW_DAYS = 14, 45


def clv_chart(days: Sequence[LiveDay], seasons: Sequence[PastSeason]) -> Chart:
    """Each live day's closing line value as a bar and that of every bet up to it as a line, on one scale,
    with the past seasons' as dashed lines across."""
    frame = pd.DataFrame(
        {
            "day": one.day.isoformat(),
            "when": f"{one.day:%b %-d}",
            "clv": one.clv,
            "bets": one.bets,
            "so_far": one.clv_so_far,
            "bets_so_far": one.bets_so_far,
            "each": EACH_DAY,
            "all": SO_FAR,
        }
        for one in days
    )
    # A place for each day there is. A time axis would repeat a date where there are few of them.
    said = "timeFormat(toDate(datum.value + 'T12:00'), '%b %-d')"
    x = alt.X(
        "day:O", title=None, axis=alt.Axis(labelExpr=said, labelAngle=0, labelOverlap=True, ticks=False)
    )
    wide: Any = {"size": _BAR} if len(days) <= _FEW_DAYS else {"width": {"band": 0.7}}
    y_axis = alt.Axis(format="+.1%", tickCount=5)
    color = alt.Scale(domain=list(_COLORS), range=list(_COLORS.values()))
    legend = alt.Legend(title=None, orient="top")
    tips = [
        alt.Tooltip("when:N", title="Day"),
        alt.Tooltip("clv:Q", title="The day's", format="+.2%"),
        alt.Tooltip("bets:Q", title="Bets with a close", format=","),
        alt.Tooltip("so_far:Q", title="Every day so far", format="+.2%"),
        alt.Tooltip("bets_so_far:Q", title="Bets so far", format=","),
    ]
    base = alt.Chart(frame)
    bars = base.mark_bar(cornerRadiusEnd=3, **wide).encode(
        x=x, y=alt.Y("clv:Q", title="Closing line value", axis=y_axis),
        color=alt.Color("each:N", scale=color, legend=legend), tooltip=tips,
    )  # fmt: skip
    line = base.mark_line(strokeWidth=2, point=alt.OverlayMarkDef(size=60, filled=True)).encode(
        x=x, y="so_far:Q", color=alt.Color("all:N", scale=color, legend=legend), tooltip=tips
    )
    past = pd.DataFrame(
        {"name": f"{one.name}: {100 * one.clv:+.2f}%", "clv": one.clv, "at": number}
        for number, one in enumerate(seasons)
    )
    rules = (
        alt.Chart(past)
        .mark_rule(color=format.MARKET_GREY, strokeWidth=1.5, strokeDash=[6, 4])
        .encode(y="clv:Q", tooltip=[alt.Tooltip("name:N", title="Past season")])
    )
    return alt.layer(rules, bars, line).properties(height=_HEIGHT)
