"""The Slate page (build step U2), where the app opens: what is on today, and where the model and the
market differ.

The part below the title draws itself again each minute, but not for a day that is over. Clicking a game
opens its page, and clicking the result of one that is over opens its audit.
"""

from collections.abc import Sequence
from datetime import date, datetime
from typing import Any

import pandas as pd
import streamlit as st

from swish.common import runs
from swish.ui import address, bets, chrome, confirmation, data, format, queries
from swish.ui.queries import NEWEST, RUN_MODES, Change, PricedBet, SlateGame, SlatePage

# How often the page draws itself again, in seconds. Its answers are kept for 30.
_REFRESH_SECONDS = 60
# How many flagged bets the strip has room for.
_STRIP = 6
# How many changes are shown before the list scrolls.
_CHANGES = 10
RUN_NAMES = {NEWEST: "Newest", runs.MORNING: "Morning", runs.AFTERNOON: "Afternoon", runs.PRE_TIP: "Pre-tip"}
_RESULT = "Result"
_MODEL, _MARKET = (
    ["Model spread", "Model total", "Model win"],
    ["Market spread", "Market total", "Market win"],
)


def has_tipped(tip_at: datetime | None, status: str, now: datetime) -> bool:
    """Whether a game has started, by the clock or by the schedule's word."""
    return status in ("in_progress", "final") or (tip_at is not None and tip_at <= now)


def _next_run(game: SlateGame, now: datetime) -> tuple[str, datetime] | None:
    if game.tip_at is None or game.status != "scheduled":
        return None
    return runs.next_run(game.game_date, game.tip_at, now)


def status_line(page: SlatePage, day: date, now: datetime) -> None:
    status = page.status
    said = [f"**{format.count(status.games, 'game')}**"]
    if status.odds_at is not None:
        said.append(f"Odds from {format.moment(status.odds_at, day)} ({format.ago(status.odds_at, now)})")
    else:
        said.append("No odds yet")
    if status.injury_report_at is not None:
        said.append(f"Injury report of {format.moment(status.injury_report_at, day)}")
    else:
        said.append("No injury report yet")
    coming = [found for game in page.games if (found := _next_run(game, now)) is not None]
    if coming:
        kind, at = min(coming, key=lambda one: one[1])
        games = sum(one == (kind, at) for one in coming)
        said.append(
            f"Next scored run: {RUN_NAMES[kind].lower()} at {format.clock(at)}, {format.count(games, 'game')}"
        )
    st.markdown(" · ".join(said))


def flagged_strip(page: SlatePage, day: date, now: datetime) -> None:
    """The flagged bets with the best price at one of the user's books, the most valuable first. Once a
    game has tipped its bets are gone, but a day that is over shows what was flagged before the tips."""
    books = bets.my_books(data.runtime().settings)
    open_games = {
        game.game_id
        for game in page.games
        if day < chrome.today() or not has_tipped(game.tip_at, game.status, now)
    }
    flagged = [bet for bet in page.flagged if bet.game_id in open_games]
    mine = bets.best_at(flagged, page.posted, books)
    st.subheader("Flagged bets")
    where = "every bettable book" if not books else "my sportsbooks"
    if not mine:
        elsewhere = f" {format.count(len(flagged), 'is', 'are')} at other books." if flagged else ""
        st.caption(f"Nothing is flagged with its best price at {where}.{elsewhere}")
        return
    shown = mine[:_STRIP]
    st.caption(
        f"The best {len(shown)} of {len(mine)} at {where}, of {len(flagged)} in all, by expected profit on "
        f"one unit. {confirmation.short(page.test)}"
    )
    for column, bet in zip(st.columns(_STRIP), shown, strict=False):
        with column, st.container(border=True, height="stretch"):
            _card(bet, bets.price(bet, page.posted, books))
    st.page_link(address.EDGES_PAGE, label="See every edge", icon=":material/arrow_forward:")


def _card(bet: PricedBet, price: str) -> None:
    st.markdown(f"**{bets.name(bet)}**")
    st.markdown(f"{price}  \n:green[**{format.gain(bets.value(bet))}**]")
    tip = "" if bet.tip_at is None else f", {format.clock(bet.tip_at)}"
    st.caption(f"{bet.game}{tip}")
    st.page_link(
        address.GAME_PAGE,
        label="Open the game",
        icon=":material/arrow_forward:",
        query_params=address.of_game(bet.game_id, player_id=bet.player_id, stat=bet.stat_name),
    )


def _run_said(game: SlateGame, now: datetime) -> str:
    """The run a row comes from, and what is wrong with it."""
    if game.run_id is not None and game.run_at is not None:
        kind = RUN_NAMES.get(game.cutoff_label or "", "News")
        said = [f"{kind}, {format.clock(game.run_at)}"]
    else:
        coming = _next_run(game, now)
        said = ["No run" if coming is None else f"{RUN_NAMES[coming[0]]} run at {format.clock(coming[1])}"]
    if game.stale_inputs:
        said.append("Stale")
    if game.failed_at is not None:
        said.append("Checks failed")
    return " · ".join(said)


def _news_said(game: SlateGame) -> str:
    listed = [
        f"{number} {word}"
        for number, word in (
            (game.players_out, "out"),
            (game.players_doubtful, "D"),
            (game.players_questionable, "Q"),
        )
        if number
    ]
    said = [", ".join(listed)] if listed else []
    if game.overrides_in_force:
        said.append(format.count(game.overrides_in_force, "override"))
    if game.starters_confirmed:
        said.append("starters in")
    if game.referees_posted:
        said.append("refs in")
    return " · ".join(said)


def _tip_said(game: SlateGame) -> str:
    if game.status == "postponed":
        return "Postponed"
    return "No time yet" if game.tip_at is None else format.clock(game.tip_at)


def _result_said(game: SlateGame) -> str:
    if game.home_score is None or game.away_score is None:
        return ""
    return f"{game.away} {game.away_score}, {game.home} {game.home_score}"


def _rows(games: Sequence[SlateGame], now: datetime) -> pd.DataFrame:
    frame = pd.DataFrame(
        {
            "Tip": _tip_said(game),
            "Game": game.game,
            "Model spread": game.model_spread,
            "Market spread": game.market_spread,
            "Model total": game.model_total,
            "Market total": game.market_total,
            "Model win": game.model_win,
            "Market win": game.market_win,
            "Flagged": game.flagged,
            "Best value": game.best_ev,
            _RESULT: _result_said(game),
            "Run": _run_said(game, now),
            "News": _news_said(game),
        }
        for game in games
    )
    numbers = [*_MODEL, *_MARKET, "Best value"]
    frame[numbers] = frame[numbers].astype(float)
    return frame if any(frame[_RESULT]) else frame.drop(columns=_RESULT)


def _colors(row: "pd.Series[Any]", tipped: Sequence[bool]) -> list[str]:
    """A game that has tipped is grey. The model's numbers are blue and the market's are grey."""
    over = tipped[int(str(row.name))]
    blue = f"color: {format.MODEL_BLUE}; font-weight: 600"
    grey = f"color: {format.MARKET_GREY}"
    return [grey if over or name in _MARKET else blue if name in _MODEL else "" for name in row.index]


def _shown[T](write: Any) -> Any:
    """A number's form in a table, with nothing where there is none."""
    return lambda value: "" if pd.isna(value) else write(value)


def _column(label: str, says: str) -> Any:
    return st.column_config.Column(label, help=says)


def games_table(page: SlatePage, day: date, now: datetime) -> None:
    st.subheader("Games")
    tipped = [has_tipped(game.tip_at, game.status, now) for game in page.games]
    frame = _rows(page.games, now)
    style = frame.style.apply(_colors, axis=1, tipped=tipped).format(
        {
            **dict.fromkeys(
                ("Model spread", "Market spread"), _shown(lambda one: format.line(one, signed=True))
            ),
            **dict.fromkeys(("Model total", "Market total"), _shown(format.line)),
            **dict.fromkeys(("Model win", "Market win"), _shown(format.percent)),
            "Best value": _shown(format.gain),
        }
    )
    # A click anywhere on a game's row picks its cell, and that opens the game.
    picked = st.dataframe(
        style,
        hide_index=True,
        key="slate_games",
        on_select="rerun",
        selection_mode="single-cell",
        height="content",
        placeholder="",
        column_config={
            "Model spread": _column("Spread", "The home team's fair spread, by the run."),
            "Market spread": _column("Market", "The home team's spread, as most books have it."),
            "Model total": _column("Total", "The fair total, by the run."),
            "Market total": _column("Market", "The total, as most books have it."),
            "Model win": _column("Win", "The home team's chance to win, by the run."),
            "Market win": _column("Market", "The home team's chance by the odds, with the margin taken out."),
            "Flagged": _column("Flags", "The flagged bets on the game, at every bettable book."),
            "Best value": _column("Best", "The most a flagged bet is expected to earn on one unit."),
            _RESULT: _column(
                _RESULT, "The final score. Click it to see where the projections of the game missed."
            ),
            "News": _column(
                "News", "D is doubtful and Q is questionable, by the newest injury report before the tip."
            ),
        },
    )
    over = _RESULT in frame
    st.caption(
        f"Click a game to open it{', and its result to see where the projections missed' if over else ''}. "
        "Blue is the model and grey is the market, by the odds the run was last priced against. "
        "Spreads and chances to win are the home team's, the second one named."
    )
    for game in page.games:
        for reason in game.stale_inputs.values():
            st.caption(f":orange[Stale:] {game.game}. {reason}")
    if picked.selection.cells:
        row, column = picked.selection.cells[0]
        game = page.games[row]
        if column == _RESULT and _result_said(game):
            st.switch_page(address.AUDIT_PAGE, query_params=address.of_audit(game.game_id))
        else:
            st.switch_page(address.GAME_PAGE, query_params=address.of_game(game.game_id))


def _change_said(change: Change) -> str:
    """What happened, such as ``Jayson Tatum: out (was questionable)``."""
    if change.request.reason is None:
        return f"{RUN_NAMES.get(change.request.kind, change.request.kind)} run came due"
    if change.listings:
        return ". ".join(
            f"{one.player}: {'no longer listed' if one.now is None else format.words(one.now)}"
            f" ({'not listed before' if one.was is None else f'was {format.words(one.was)}'})"
            for one in change.listings
        )
    return {
        "injury_report": "The injury report changed",
        "lineups": "A lineup was posted or changed",
        "referees": "The referees were posted or changed",
        "schedule": "The schedule changed",
        "features": "The morning update finished late",
        "model_version": "A new model was made active",
        "late": "A scored run was missed",
        "override": "An override was saved or withdrawn",
        "manual": "A run was asked for by hand",
    }.get(change.request.reason, format.words(change.request.reason).capitalize())


def _outcome_said(change: Change) -> str:
    request = change.request
    if request.status == "done" and request.finished_at is not None:
        return f"Run made at {format.clock(request.finished_at)}"
    return format.words(request.status).capitalize() + (f": {request.message}" if request.message else "")


def changes(page: SlatePage, day: date) -> None:
    st.subheader("Today's changes" if day == chrome.today() else "The day's changes")
    if not page.changes:
        st.caption(f"Nothing asked for a run on {format.long_day(day)}.")
        return
    frame = pd.DataFrame(
        {
            "Time": format.clock(one.request.requested_at),
            "Game": one.request.game or one.request.game_id,
            "What changed": _change_said(one),
            "What came of it": _outcome_said(one),
        }
        for one in page.changes
    )
    with st.container(height="content" if len(frame) <= _CHANGES else 480, border=False):
        st.table(frame, hide_index=True, border="horizontal")


def _slate(day: date, run_mode: str) -> None:
    now = data.now()
    live_test_from = data.runtime().settings.pricer.live_test_from
    page = chrome.ask(queries.slate_page, day, run_mode, *format.eastern_day(day), live_test_from)
    if page is None:
        return
    if not page.games:
        st.info(f"No games are on the schedule for {format.long_day(day)}.", icon=":material/event_busy:")
        return
    status_line(page, day, now)
    flagged_strip(page, day, now)
    games_table(page, day, now)
    changes(page, day)


def render() -> None:
    day = chrome.picked_day()
    st.title("Slate")
    st.caption(format.long_day(day))
    run_mode = st.segmented_control(
        "Run", RUN_MODES, default=NEWEST, required=True, format_func=RUN_NAMES.__getitem__, key="show",
        bind="query-params", help="Each game's newest run, or its run for one of the three scored times.",
    )  # fmt: skip
    every = _REFRESH_SECONDS if day >= chrome.today() else None
    st.fragment(_slate, run_every=every)(day, run_mode or NEWEST)


if __name__ == "__main__":
    render()
