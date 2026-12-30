"""How far the edge confirmation test is, in words. Until its three parts pass, every edge is unconfirmed.

The test is in the Backtest and scoring tab of the design: flagged bets have a closing line value above
zero in 95 percent of the resamples of the game dates, on the seasons the rule was made on, on a season
held back and then live. The first two were decided in docs/decisions/2026-12-20-closing-line-value.md. The
third is read each morning by ``swish backtest live``, whose rule this repeats, since the UI can't import the
backtest: tests/ui/test_edges_page.py holds the two together.
"""

from dataclasses import dataclass

from swish.ui.queries import LiveTest, LiveTests

# The live part is read once this many flagged props have a close to be set against, on this many dates,
# and it passes above zero in this share of the resamples.
LIVE_BETS, LEAST_DATES, CONFIDENCE = 200, 10, 0.95

DEVELOPMENT = "Passed on the seasons the rule was made on, 2023 to 2025."
HELD_BACK = (
    "Passed on the season held back, 2025-26: a closing line value of +1.86% over 12,295 flagged props, "
    "above zero in every resample, and a return of +1.59%."
)


@dataclass(frozen=True)
class PastSeason:
    """What the flag rule did on the flagged props of a past season."""

    name: str
    bets: int
    clv: float
    roi: float


# The two seasons the live bets are read beside, as docs/decisions/2026-12-20-closing-line-value.md has them.
# They are kept here because those backtests are recorded in the development database, which the live app
# can't see. The rule was chosen on the first and only checked on the second, so the second is the one to
# plan on.
PAST_SEASONS = (
    PastSeason("Development, 2024-25", 17_257, 0.0187, 0.0373),
    PastSeason("Season held back, 2025-26", 12_295, 0.0186, 0.0159),
)


def passes(props: LiveTest | None) -> bool:
    """Whether the live part of the test has passed."""
    return (
        props is not None
        and props.bets >= LIVE_BETS
        and props.dates >= LEAST_DATES
        and props.above_zero is not None
        and props.above_zero >= CONFIDENCE
    )


def points(share: float | None) -> str:
    """A closing line value or a return, such as ``+1.86%``."""
    return "" if share is None else f"{100 * share:+.2f}%"


def live_said(props: LiveTest | None) -> str:
    """What the live bets show so far: their closing line value, with the middle 90 percent of it."""
    if props is None:
        return "None of them has been scored yet. The bets of a day are scored the next morning."
    said = f"Their closing line value is {points(props.clv)}"
    if props.clv_low is not None and props.clv_high is not None:
        said += f" ({points(props.clv_low)} to {points(props.clv_high)})"
    said += f" on {props.dates:,} {'date' if props.dates == 1 else 'dates'}"
    if props.above_zero is not None:
        said += f", above zero in {props.above_zero:.0%} of resamples"
    if props.roi is not None:
        said += f". Return: {points(props.roi)}"
    return said + "."


def short(test: LiveTests) -> str:
    """The state of the test in one sentence, for a page with no room for more."""
    if passes(test.props):
        return "Edges are confirmed: all three parts of the test have passed."
    scored = 0 if test.props is None else test.props.bets
    return f"Edges are unconfirmed: {min(scored, LIVE_BETS):,} of {LIVE_BETS} live flagged props are scored."
