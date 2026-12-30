"""The Edges page (build step U4): the list to act from. Every side the pricer has priced for the day's games,
the flagged ones first, at the books the user has accounts with.

A click on a bet opens every book's price on it under the table. The page suggests no stake and keeps no
record of bets.
"""

from collections.abc import Sequence
from datetime import date, datetime, timedelta
from typing import Any

import pandas as pd
import streamlit as st

from swish.ui import address, bets, chrome, confirmation, data, format, queries
from swish.ui.queries import FLAGGED, NEWEST, RUN_MODES, BookQuote, EdgesPage, LiveTests, PricedBet
from swish.ui.views.slate import RUN_NAMES, has_tipped

# How often the page draws itself again, in seconds. Its answers are kept for 30.
_REFRESH_SECONDS = 60
# A price older than this is marked. The odds are read every 15 minutes.
OLD_PRICE = timedelta(minutes=20)
# What would have been flagged but for something that says more of the inputs than of the price.
HELD_BACK = ("thin_market", "starters_unconfirmed", "market_moved", "large_gap")
_BEST, _POSTED, _ALL = "Best price at my books", "Posted at my books", "Every bettable book"
_GROUPS = {"props_standard": "Props", "props_alternate": "Alternate lines", "game_lines": "Game lines"}
_PICKED, _STATUSES, _BOOKS = "picked_bet", "edge_statuses", "books"
_NUMBERS = ("Model", "Market", "Edge", "Blend", "Value", "By model")


# The test.


def banner(test: LiveTests, live_test_from: date | None) -> None:
    """The three parts of the edge confirmation test and how far each has got, said above everything until
    they have all passed."""
    if confirmation.passes(test.props):
        st.success(
            "**Edges are confirmed.** All three parts of the test have passed. "
            + confirmation.live_said(test.props),
            icon=":material/verified:",
        )
        return
    scored = 0 if test.props is None else test.props.bets
    with st.container(border=True):
        st.markdown(
            ":orange-badge[:material/warning: Unconfirmed] **These edges haven't been proven live yet.**"
        )
        first, second, third = st.columns([2, 3, 4], gap="medium")
        first.markdown(":green[:material/check_circle:] **Part 1**")
        first.caption(confirmation.DEVELOPMENT)
        second.markdown(":green[:material/check_circle:] **Part 2**")
        second.caption(confirmation.HELD_BACK)
        since = "" if live_test_from is None else f", since {live_test_from:%B %-d}"
        third.markdown(f":orange[:material/pending:] **Part 3, live{since}**")
        third.progress(
            min(scored / confirmation.LIVE_BETS, 1.0),
            text=f"{scored:,} of {confirmation.LIVE_BETS} flagged props with a close",
        )
        third.caption(confirmation.live_said(test.props))


# The filters.


def _show(*statuses: str) -> None:
    st.session_state[_STATUSES] = list(statuses)


def _status_filter(status: Any, preset: Any) -> tuple[str, ...]:
    """The statuses asked for, in the pricer's order."""
    st.session_state.setdefault(_STATUSES, [FLAGGED])
    picked = status.multiselect(
        "Status", list(bets.STATUS), format_func=bets.STATUS.__getitem__, key=_STATUSES,
        placeholder="Every status", help="None at all is every status.",
    )  # fmt: skip
    held = set(picked) == set(HELD_BACK)
    preset.button(
        "Show flagged" if held else "Show held-back", key="show_held_back", width="stretch",
        on_click=_show, args=(FLAGGED,) if held else HELD_BACK,
        help="Bets the blend would have flagged but for a thin market, starters not confirmed, a market "
        "that has moved or a large gap.",
    )  # fmt: skip
    return tuple(status for status in bets.STATUS if status in picked)


def _my_books(page: EdgesPage, books: Any, which: Any) -> tuple[tuple[str, ...], str]:
    """The user's books and what is asked of them. The books are in the address."""
    names = {book.book_key: book.name for book in page.books if book.is_bettable}
    start = [book for book in bets.my_books(data.runtime().settings) if book in names]
    picked = books.multiselect(
        "My sportsbooks", list(names), default=start, format_func=names.__getitem__, key=_BOOKS,
        bind="query-params", placeholder="Every bettable book", help="None at all is every bettable book.",
    )  # fmt: skip
    mode = which.segmented_control(
        "Show the bets with", (_BEST, _POSTED, _ALL), default=_BEST, required=True, key="edge_mode",
        help="The best price at one of my books, or a price at one of them that need not be the best.",
    )  # fmt: skip
    return tuple(picked), mode if picked else _ALL


def _kept(
    page: EdgesPage, books: Sequence[str], mode: str, now: datetime, live: bool, places: Sequence[Any]
) -> list[PricedBet]:
    """The bets left by the filters, the most valuable first. ``places`` is where the filters go."""
    game, group, value, marks = places
    games = {one.game_id: one.game for one in page.games}
    picked = game.selectbox(
        "Game",
        list(games),
        format_func=games.__getitem__,
        index=None,
        key="edge_game",
        placeholder="All games",
    )
    groups = group.pills(
        "Market", list(_GROUPS), format_func=_GROUPS.__getitem__, selection_mode="multi", key="edge_groups"
    )
    least = value.slider(
        "Least value", 0, 20, 0, format="%d%%", key="edge_least",
        help="The expected profit on one unit by the blend. At 0 nothing is left out.",
    )  # fmt: skip
    hide_off = marks.toggle("Hide off-market", key="edge_hide_off")
    hide_old = marks.toggle("Hide old prices", key="edge_hide_old", disabled=not live)
    found = page.bets
    if mode == _BEST:
        found = bets.best_at(found, page.posted, books)
    elif mode == _POSTED:
        found = [bet for bet in found if bets.at_books(bet, page.posted, books) is not None]
    return [
        bet
        for bet in found
        if (not groups or bet.collect_group in groups)
        and (picked is None or bet.game_id == picked)
        and (least == 0 or 100 * (bets.value(bet) or 0.0) >= least)
        and not (hide_off and bet.is_off_market)
        and not (hide_old and live and now - bet.snapshot_at > OLD_PRICE)
    ]


# The table.


def _age(bet: PricedBet, now: datetime, live: bool) -> str:
    """How old a price is, or when it was read for a day that is over."""
    if not live:
        return format.clock(bet.snapshot_at)
    if has_tipped(bet.tip_at, "scheduled", now):
        return "Tipped"
    old = now - bet.snapshot_at
    return f"{format.span(old)}{', old' if old > OLD_PRICE else ''}"


def _status(bet: PricedBet, confirmed: bool) -> str:
    said = bets.STATUS.get(bet.status, bet.status)
    return f"{said}, unconfirmed" if bet.status == FLAGGED and not confirmed else said


def _best_price(bet: PricedBet, page: EdgesPage, books: Sequence[str]) -> str:
    said = bets.price(bet, page.posted, books)
    return f"{said} (off market)" if bet.is_off_market else said


def _frame(
    page: EdgesPage, found: Sequence[PricedBet], books: Sequence[str], mode: str, now: datetime, live: bool
) -> pd.DataFrame:
    confirmed = confirmation.passes(page.test.props)
    rows = []
    for bet in found:
        mine = bets.at_books(bet, page.posted, books)
        rows.append(
            {
                "Tip": "" if bet.tip_at is None else format.clock(bet.tip_at),
                "Game": bet.game,
                "Bet": bets.name(bet),
                "Best price": _best_price(bet, page, books),
                "At my books": "" if mine is None else bets.price_at(bet, mine),
                "Age": _age(bet, now, live),
                "Model": bet.model_prob,
                "Market": bet.market_prob,
                "Edge": bet.edge,
                "Blend": bet.best_blend_prob,
                "Value": bet.blend_ev,
                "Status": _status(bet, confirmed),
                "By model": bet.ev,
            }
        )
    frame = pd.DataFrame(rows)
    frame[list(_NUMBERS)] = frame[list(_NUMBERS)].astype(float)
    return frame if mode == _POSTED else frame.drop(columns="At my books")


def _colors(row: "pd.Series[Any]") -> list[str]:
    """Blue is the model and grey is the market. A price that is old or that nobody can take is grey or
    amber."""
    grey, amber = f"color: {format.MARKET_GREY}", f"color: {format.AMBER}; font-weight: 600"
    if row["Age"] == "Tipped":
        return [grey] * len(row)
    good = f"color: {format.GREEN}; font-weight: 600"
    flagged = str(row["Status"]).startswith("Flagged")
    styles = {
        "Model": f"color: {format.MODEL_BLUE}; font-weight: 600",
        "Market": grey,
        "Best price": amber if str(row["Best price"]).endswith("(off market)") else "",
        "Value": good if flagged else "",
        "Status": good if flagged else amber if row["Status"] != bets.STATUS["no_edge"] else grey,
        "Age": amber if str(row["Age"]).endswith("old") else "",
    }
    return [styles.get(str(name), "") for name in row.index]


def _pick(table: str, keys: Sequence[tuple[Any, ...]]) -> None:
    """Keep which bet was clicked, by what it is and not by its place, which moves when prices do."""
    cells = st.session_state[table].selection.cells
    st.session_state[_PICKED] = keys[cells[0][0]] if cells and cells[0][0] < len(keys) else None


def _column(label: str, says: str) -> Any:
    return st.column_config.Column(label, help=says)


def bets_table(
    page: EdgesPage, found: Sequence[PricedBet], books: Sequence[str], mode: str, now: datetime, live: bool
) -> None:
    def write(form: Any) -> Any:
        return lambda value: "" if pd.isna(value) else form(value)

    chances, gains = ("Model", "Market", "Blend"), ("Edge", "Value", "By model")
    style = _frame(page, found, books, mode, now, live).style.apply(_colors, axis=1)
    keys = [bet.key for bet in found]
    # Another list is another table, so that no click on the last one stays on the wrong row.
    table = f"edges_{abs(hash(tuple(keys)))}"
    st.dataframe(
        style.format(
            {**dict.fromkeys(chances, write(format.percent)), **dict.fromkeys(gains, write(format.gain))}
        ),
        hide_index=True, key=table, on_select=lambda: _pick(table, keys), selection_mode="single-cell",
        height="content" if len(found) <= 14 else 530, placeholder="",
        column_config={
            "Bet": _column("Bet", "The side, at the line most books have."),
            "Best price": _column(
                "Best price", "The bettable book worth the most by the model, with its line where that isn't "
                "the market's."
            ),
            "At my books": _column("At my books", "The easiest line at my books, and the best price at it."),
            "Model": _column("Model", "The model's chance at the market's line."),
            "Market": _column("Market", "The market's chance, with the books' margin taken out."),
            "Edge": _column("Edge", "The model's chance less the market's, at the market's line."),
            "Blend": _column(
                "Blend", "Model and market together, at the best price's line. A flag stands on this. Click "
                "the bet for the blend at the market's line."
            ),
            "Value": _column("Value", "The expected profit on one unit at the best price, by the blend."),
            "By model": _column("By model", "The expected profit by the model alone."),
            "Status": _column("Status", "Flagged, or what kept it from being. Click the bet for why."),
            "Age": _column("Age", "How long ago the price was read. Past 20 minutes it is old."),
        },
    )  # fmt: skip


# One bet at every book.


def _quote_rows(
    quotes: Sequence[BookQuote], bet: PricedBet, books: Sequence[str], now: datetime, live: bool
) -> list[dict[str, str]]:
    mine = next((quote for quote in quotes if quote.is_bettable and quote.book_key in books), None)
    best = (bet.best_line, bet.best_price)
    rows = []
    for quote in quotes:
        marks = [
            # Books often post the same line and price, and the bet names only the first of them.
            (quote.is_bettable and (quote.line, quote.price) == best, "best price"),
            (quote is mine, "best of my books"),
            (quote.book_key in books and quote is not mine, "my book"),
            (quote.is_sharp, "sharp"),
            (not quote.is_bettable, "for reference"),
        ]
        rows.append(
            {
                "Book": quote.book,
                "Line": bets.side(bet, quote.line),
                "American": format.american(quote.price),
                "Decimal": f"{quote.price:.2f}",
                "Break-even": format.break_even(quote.price),
                "Updated": "" if quote.updated_at is None
                else format.ago(quote.updated_at, now) if live else format.clock(quote.updated_at),
                "": ", ".join(said for shown, said in marks if shown),
            }
        )  # fmt: skip
    return rows


def _highlighted(row: "pd.Series[Any]") -> list[str]:
    marked = "best price" in str(row[""]) or "best of my books" in str(row[""])
    return [f"color: {format.GREEN}; font-weight: 600" if marked else ""] * len(row)


def _close() -> None:
    st.session_state[_PICKED] = None


def every_book(page: EdgesPage, bet: PricedBet, books: Sequence[str], now: datetime, live: bool) -> None:
    """The bet that was clicked, at each book that posted it in the snapshot it was priced against."""
    quotes = chrome.ask(
        queries.snapshot_quotes_for_bet, bet.snapshot_id, bet.market_key, bet.player_id, bet.outcome,
        bet.line if bet.is_alternate else None,
    )  # fmt: skip
    with st.container(border=True):
        left, middle, right = st.columns([6, 2, 1], vertical_alignment="center")
        left.markdown(f"**{bets.name(bet)}** · {bet.game}")
        middle.page_link(
            address.GAME_PAGE,
            label="Open on the Game page",
            icon=":material/arrow_forward:",
            query_params=address.of_game(
                bet.game_id, run_id=bet.run_id, player_id=bet.player_id, stat=bet.stat_name
            ),
        )
        right.button("Close", key="close_bet", on_click=_close, width="stretch")
        at_best = f"Blend at {bets.side(bet, bet.best_line)}" if bet.best_line is not None else "Blend"
        figures = [
            ("Model", format.percent(bet.model_prob)),
            ("Market, no margin", format.percent(bet.market_prob)),
            (at_best, format.percent(bet.best_blend_prob)),
            ("Value", format.gain(bet.blend_ev)),
            ("Model's sampling error", format.percent(bet.prob_se)),
        ]
        if bet.best_line != bet.line:
            figures.insert(2, (f"Blend at {bets.side(bet, bet.line)}", format.percent(bet.blend_prob)))
        for column, (name, figure) in zip(st.columns(len(figures)), figures, strict=True):
            column.metric(name, figure or "none")
        age = f", {format.ago(bet.snapshot_at, now)}" if live else ""
        said = page.statuses.get(bet.status, "")
        st.caption(
            f"{bets.STATUS.get(bet.status, bet.status)}: {said}. Priced against the odds of "
            f"{format.day_and_clock(bet.snapshot_at)} ET{age}."
        )
        if quotes:
            frame = pd.DataFrame(_quote_rows(quotes, bet, books, now, live))
            st.table(frame.style.apply(_highlighted, axis=1), hide_index=True, border="horizontal")
            st.caption(
                "Every book that posted this side in that snapshot, the easiest line first and then the best "
                "price. Look at the book itself before you bet."
            )
        elif quotes is not None:
            st.caption("No book's price is kept for this snapshot.")


# The page.


def _nothing_said(page: EdgesPage, mode: str) -> str:
    if not page.games:
        return "No games are on the schedule."
    if page.bets and mode == _BEST:
        return (
            f"None of the {format.count(len(page.bets), 'bet')} with these statuses is left by the filters. "
            f"“{_POSTED}” and “{_ALL}” show more."
        )
    if page.bets:
        return (
            f"None of the {format.count(len(page.bets), 'bet')} with these statuses is left by the filters."
        )
    return "No bet has these statuses."


def _edges(day: date, run_mode: str) -> None:
    now, live = data.now(), day >= chrome.today()
    live_test_from = data.runtime().settings.pricer.live_test_from
    above, filters = st.container(), st.container()
    with filters:
        status, preset, my_books, game = st.columns([3, 1.5, 3.5, 2], vertical_alignment="bottom")
        which, group, value, marks = st.columns([4.7, 2.9, 1.6, 1.6], vertical_alignment="bottom")
        statuses = _status_filter(status, preset)
        page = chrome.ask(queries.edges_page, day, run_mode, statuses, live_test_from)
        if page is None:
            return
        books, mode = _my_books(page, my_books, which)
        found = _kept(page, books, mode, now, live, (game, group, value, marks))
    with above:
        banner(page.test, live_test_from)
    if found:
        st.caption(
            f"{format.count(len(found), 'bet')}, the most valuable first. Click one to see every book's "
            "price."
        )
        bets_table(page, found, books, mode, now, live)
    else:
        st.info(_nothing_said(page, mode), icon=":material/search_off:")
    picked = st.session_state.get(_PICKED)
    bet = next((bet for bet in page.bets if bet.key == picked), None)
    if bet is not None:
        every_book(page, bet, books, now, live)


def render() -> None:
    day = chrome.picked_day()
    st.title("Edges")
    st.caption(format.long_day(day))
    run_mode = st.segmented_control(
        "Run", RUN_MODES, default=NEWEST, required=True, format_func=RUN_NAMES.__getitem__, key="show",
        bind="query-params", help="Each game's newest run, or its run for one of the three scored times.",
    )  # fmt: skip
    every = _REFRESH_SECONDS if day >= chrome.today() else None
    st.fragment(_edges, run_every=every)(day, run_mode or NEWEST)


if __name__ == "__main__":
    render()
