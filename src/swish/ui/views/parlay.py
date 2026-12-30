"""The Parlay page (build step U8): the chance that several bets all win, and the price it is worth.

A leg is picked from the lines the day's newest runs were priced at. The legs are in the address, so that a
parlay can be bookmarked, and are kept while other pages are looked at. What is counted is counted in
``swish.ui.parlay``. Books' parlay prices aren't collected, so there is no edge to show.
"""

from collections.abc import Iterable, Sequence
from datetime import date, datetime
from itertools import groupby

import streamlit as st

from swish.ui import address, bets, chrome, data, format, parlay, queries
from swish.ui.parlay import Count, GameLegs, Parlay, SimulatedGames
from swish.ui.queries import LegKey, ParlayGame, ParlayPage, ParlaySide
from swish.ui.views.slate import RUN_NAMES, has_tipped

_REFRESH_SECONDS = 60
# Where the legs of each day are kept while another page is shown.
_LEGS = "parlay_legs"
_GAME_MARKETS = {"moneyline": "Winner", "spread": "Spread", "total": "Total points"}
_WIDTHS = (5.2, 1.3, 2.1, 1.1, 1.4, 0.7)

# A statistic's lines and the sides of each: a spread's by the home team's line.
type _Lines = dict[float | None, list[ParlaySide]]


# The legs.


def _game_key(day: date) -> str:
    """The picker of the game to pick from. Each day has its own, since each has its own games."""
    return f"parlay_game_{day}"


def _legs(day: date) -> list[LegKey]:
    """The legs chosen: those in the address, or those kept from before the page was left."""
    kept: dict[date, list[LegKey]] = st.session_state.setdefault(_LEGS, {})
    kept[day] = (address.read_legs() or kept.get(day, []))[: parlay.MOST_LEGS]
    address.write_legs(kept[day])
    return kept[day]


def _keep(day: date, legs: Iterable[LegKey]) -> None:
    st.session_state[_LEGS][day] = list(legs)
    address.write_legs(st.session_state[_LEGS][day])


# Picking a leg.


def _lines_by_market(sides: Iterable[ParlaySide]) -> dict[str, _Lines]:
    """The lines of each market by its name. A statistic's alternate lines are among its own."""
    found: dict[str, _Lines] = {}
    for side in sides:
        name = _GAME_MARKETS.get(side.settle_rule) or format.stat(side.stat_name)
        flipped = side.settle_rule == "spread" and side.outcome == "away" and side.line is not None
        line = -side.line + 0.0 if flipped and side.line is not None else side.line
        there = found.setdefault(name, {}).setdefault(line, [])
        if all(one.outcome != side.outcome for one in there):
            there.append(side)
    return {name: dict(sorted(lines.items(), key=lambda one: one[0] or 0.0)) for name, lines in found.items()}


def _first_line(lines: _Lines) -> int:
    """Where the picker of a line starts: at the market's, or at the one nearest an even chance."""

    def order(line: float | None) -> tuple[bool, float]:
        first = lines[line][0]
        return not first.is_market_line, abs((first.model_prob or 0.0) - 0.5)

    return list(lines).index(min(lines, key=order))


def _line_said(line: float | None, sides: Sequence[ParlaySide]) -> str:
    said = format.line(line, signed=sides[0].settle_rule == "spread")
    return f"{said} (market)" if sides[0].is_market_line else said


def _picker(page: ParlayPage, day: date, legs: Sequence[LegKey]) -> None:
    """A game, one of its players or the game itself, a market and a line, with a button for each side."""
    held = {game.game_id: game.game for game in page.games if game.run_id and game.sims_path}
    if page.picked is None:
        return
    with st.container(border=True):
        of_game, of_whom, of_what, at_line = st.columns([2, 2.6, 2.6, 1.8])
        picked = of_game.selectbox(
            "Game", list(held), format_func=held.__getitem__, key=_game_key(day),
            index=list(held).index(page.picked.game_id),
        )  # fmt: skip
        # The game itself is 0 here, since a picker takes None for nothing picked.
        names = {side.player_id or 0: side.player or "The game" for side in page.sides}
        if not names:
            st.caption("Its run was priced at no line.")
            return
        whom = of_whom.selectbox(
            "Game or player", list(names), format_func=names.__getitem__, key=f"parlay_whom_{picked}"
        )
        markets = _lines_by_market(side for side in page.sides if (side.player_id or 0) == whom)
        what = of_what.selectbox("Market", list(markets), key=f"parlay_what_{picked}_{whom}")
        lines = markets[what]
        if None in lines:
            line = None
            at_line.selectbox("Line", ["None"], key="parlay_no_line", disabled=True)
        else:
            line = at_line.selectbox(
                "Line", list(lines), index=_first_line(lines), key=f"parlay_line_{picked}_{whom}_{what}",
                format_func=lambda one: _line_said(one, lines[one]),
            )  # fmt: skip
        said, *places = st.columns([3.4, 2.8, 2.8], vertical_alignment="center")
        full = len(legs) >= parlay.MOST_LEGS
        said.caption(
            f"A parlay takes {parlay.MOST_LEGS} legs." if full
            else "Add a side as a leg. The chance is the run's own."
        )  # fmt: skip
        for place, side in zip(places, lines[line], strict=False):
            named = bets.side(side, side.line)
            place.button(
                f"{named[0].upper()}{named[1:]} · {format.percent(side.model_prob)}",
                key=f"parlay_add_{side.outcome}", icon=":material/add:", width="stretch",
                on_click=_keep, args=(day, [*legs, side.key]), disabled=full or side.key in legs,
            )  # fmt: skip


def _not_to_pick(games: Iterable[ParlayGame]) -> None:
    """The games of the day that no leg can be picked from, with why."""
    waiting = [game.game for game in games if game.run_id is None]
    dropped = [game.game for game in games if game.run_id is not None and game.sims_path is None]
    if waiting:
        st.caption(f"No run yet: {', '.join(waiting)}.")
    if dropped:
        st.caption(f"Simulated games no longer kept: {', '.join(dropped)}.")


# The legs chosen, and all of them together.


@st.cache_data(max_entries=30, show_spinner=False)
def _simulated(sims_folder: str, player_ids: tuple[int, ...]) -> SimulatedGames | None:
    return parlay.read_games(sims_folder, player_ids)


def _counted(game: ParlayGame, legs: Sequence[ParlaySide]) -> GameLegs:
    """One game's legs, counted on its run's simulated games."""
    named = tuple(sorted({leg.player_id for leg in legs if leg.player_id is not None}))
    folder = None if game.sims_path is None else str(data.runtime().paths.data / game.sims_path)
    return parlay.of_game(None if folder is None else _simulated(folder, named), legs)


def _run_said(game: ParlayGame, now: datetime) -> str:
    """Such as ``BOS at NYK · Pre-tip run, 7:18 PM``."""
    said = [game.game]
    if game.run_at is not None:
        said.append(f"{RUN_NAMES.get(game.cutoff_label or '', 'News')} run, {format.clock(game.run_at)}")
    if has_tipped(game.tip_at, game.status, now):
        said.append("tipped")
    return " · ".join(said)


def _price(decimal: float | None) -> str:
    """A fair price, or that there is none: for what never wins, for what never loses, and for what its
    pushes alone pay for."""
    return "none" if decimal is None or decimal <= 1 else format.american(decimal)


def _of_games(wins: int, games: int) -> str:
    return f"{wins:,} of {games:,}"


def _legs_table(
    day: date, found: Sequence[tuple[ParlayGame, Sequence[ParlaySide], GameLegs]], now: datetime
) -> None:
    """Each leg by itself, a row for each with a button to take it out."""
    title, clear = st.columns([8, 1.4], vertical_alignment="bottom")
    title.subheader("Legs")
    clear.button("Clear all", key="parlay_clear", on_click=_keep, args=(day, []), width="stretch")
    keys = [leg.key for _, legs, _ in found for leg in legs]
    heads = ("", "Chance", "Simulated games won", "Push", "Fair price", "")
    for column, head in zip(st.columns(_WIDTHS), heads, strict=True):
        column.caption(head)
    for game, legs, counted in found:
        for leg, alone in zip(legs, counted.alone, strict=True):
            named, chance, wins, push, fair, out = st.columns(_WIDTHS, vertical_alignment="center")
            named.markdown(f"**{bets.name(leg)}**  \n:gray[:small[{_run_said(game, now)}]]")
            if alone is None:
                chance.markdown("none")
                wins.caption("The run has no simulated game to count it on.")
            else:
                chance.markdown(f":blue[**{format.small_percent(alone.chance)}**]")
                wins.markdown(_of_games(alone.wins, alone.games))
                push.markdown(format.small_percent(alone.push) if alone.pushes else "none")
                fair.markdown(_price(alone.fair_decimal))
            out.button(
                "", key=f"parlay_drop_{address.leg_text(leg.key)}", icon=":material/close:",
                help="Take this leg out.", on_click=_keep,
                args=(day, [key for key in keys if key != leg.key]),
            )  # fmt: skip


def _small_count(name: str, counted: Count) -> None:
    """What stands beside a combination that wins in too few games to rest much on."""
    if not counted.is_small:
        return
    if not counted.wins:
        st.warning(
            f"**{name}: these legs never all win** in the {counted.games:,} simulated games. The chance is "
            "too small to count, or they can't win together, so there is no price.",
            icon=":material/warning:",
        )
        return
    st.warning(
        f"**{name}: a small count.** These legs all win in only {_of_games(counted.wins, counted.games)} "
        f"simulated games, so the chance of {format.small_percent(counted.chance)} has a sampling error of "
        f"{format.small_percent(counted.sampling_error)}. Fewer than {parlay.SMALL_COUNT} is too few to rest "
        "a bet on.",
        icon=":material/warning:",
    )


def _linked_said(whole: Parlay) -> str:
    if whole.lift is None:
        return ""
    if not whole.is_linked:
        return "Within sampling error of independent"
    return f"They win together {'more' if whole.lift > 1 else 'less'} often than if independent"


def _together(whole: Parlay, legs: int) -> None:
    """The chance that every leg wins beside the product of the single ones, and the price it is worth."""
    one_game = whole.games[0] if len(whole.games) == 1 else None
    counted = [] if one_game is None else [f"{_of_games(one_game.wins, one_game.games)} simulated games"]
    if whole.chance:
        # A count of none has no error to speak of, and the warning says what it means.
        counted.append(f"sampling error {format.small_percent(whole.sampling_error)}")
    no_price = (
        "What the pushes pay back covers the stake" if whole.chance else "Never wins in a simulated game"
    )
    figures = [
        ("All of them win", format.small_percent(whole.chance), ", ".join(counted).capitalize()),
        (
            "Fair price", _price(whole.fair_decimal),
            no_price if whole.fair_decimal is None
            else f"{whole.fair_decimal:.2f} in decimal, to break even",
        ),
    ]  # fmt: skip
    if legs > 1:
        figures[1:1] = [
            ("If they were independent", format.small_percent(whole.apart), "The single chances multiplied"),
            ("Correlation lift", "none" if whole.lift is None else f"{whole.lift:.2f}x", _linked_said(whole)),
        ]  # fmt: skip
    for column, (label, figure, said) in zip(st.columns(len(figures)), figures, strict=True):
        column.metric(label, figure)
        column.caption(said)


def _pushes_said(whole: Parlay) -> None:
    """What a push does to the price, where one can happen."""
    if not any(one.pushes for one in whole.games) or not whole.chance:
        return
    st.caption(
        "A push takes its leg out and the others stand, and the fair price allows for it. The chance is of "
        "every leg winning outright. At a book where a push loses the parlay, the fair price is "
        f"{_price(1 / whole.chance)}."
    )


def _by_game(found: Sequence[tuple[ParlayGame, Sequence[ParlaySide], GameLegs]]) -> None:
    """Each game's own part of a parlay across games, which are multiplied."""
    rows = [
        {
            "Game": game.game,
            "Legs": len(legs),
            "Simulated games won": _of_games(one.wins, one.games),
            "All win": format.small_percent(one.chance),
            "Sampling error": format.small_percent(one.sampling_error),
            "If independent": format.small_percent(counted.apart),
            "Fair price": _price(one.fair_decimal),
        }
        for game, legs, counted in found
        if (one := counted.together) is not None
    ]
    st.table(rows, border="horizontal")
    st.caption("Games are simulated separately, so the chances of different games are multiplied.")


def _why_not(game: ParlayGame, counted: GameLegs) -> str:
    """Why the legs of a game can't be counted together."""
    if game.run_id is None:
        return "it has no run yet, so its legs can't be counted."
    if counted.is_dropped:
        return (
            "the simulated games of its run are no longer kept, so its legs can't be counted together. Take "
            "out all but one of them."
        )
    if None in counted.alone:
        return "its run has no simulated game to count one of the legs on. Take that leg out."
    return "no simulated game has all of the players named on the floor, so the legs can't all stand."


def _whole(found: Sequence[tuple[ParlayGame, Sequence[ParlaySide], GameLegs]]) -> None:
    """All of the legs together, with what can't be counted and what little rests on."""
    st.subheader("Together")
    for game, _, counted in found:
        if counted.together is not None:
            _small_count(game.game, counted.together)
        else:
            st.warning(f"**{game.game}:** {_why_not(game, counted)}", icon=":material/block:")
    whole = parlay.together([counted for _, _, counted in found])
    if whole is None:
        return
    _together(whole, sum(len(legs) for _, legs, _ in found))
    _pushes_said(whole)
    void = [(game.game, one) for game, _, legs in found if (one := legs.together) is not None and one.void]
    for name, one in void:
        st.caption(
            f"{name}: a leg on a player who doesn't play is void, so this is over the {one.games:,} of "
            f"{one.games + one.void:,} simulated games in which everyone named takes the floor."
        )
    if len(found) > 1:
        _by_game(found)


# The page.


def _parlay(day: date) -> None:
    now = data.now()
    legs = _legs(day)
    picked = st.session_state.get(_game_key(day))
    page = chrome.ask(queries.parlay_page, day, data.next_minute(), picked, tuple(legs))
    if page is None:
        return
    if not page.games:
        st.info("No games are on the schedule.", icon=":material/event_busy:")
        return
    if (known := [leg.key for leg in page.legs]) != legs:
        # An old address can name what isn't a leg of the day.
        _keep(day, legs := known)
    _picker(page, day, legs)
    _not_to_pick(page.games)
    if not page.legs:
        nothing = "No game of the day can be picked from yet."
        start = "Pick a side to start. Legs of one game are counted together, and different games multiplied."
        st.info(nothing if page.picked is None else start, icon=":material/link:")
        return
    games = {game.game_id: game for game in page.games}
    order = list(dict.fromkeys(leg.game_id for leg in page.legs))
    by_game = groupby(sorted(page.legs, key=lambda leg: order.index(leg.game_id)), lambda leg: leg.game_id)
    found = [
        (games[game_id], legs_there, _counted(games[game_id], legs_there))
        for game_id, legs_there in ((game_id, list(there)) for game_id, there in by_game)
    ]
    _legs_table(day, found, now)
    _whole(found)


def render() -> None:
    day = chrome.picked_day()
    st.title("Parlay")
    st.caption(format.long_day(day))
    every = _REFRESH_SECONDS if day >= chrome.today() else None
    st.fragment(_parlay, run_every=every)(day)


if __name__ == "__main__":
    render()
