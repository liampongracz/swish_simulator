"""What the address says of the page being shown, beside the day.

A page can be bookmarked and linked to because what it shows is in the address: the game, the run, the
player and the statistic, such as ``/game?date=2026-12-21&game=0022600401&player=1628369&stat=points``.
The Parlay page has a ``leg`` for each of its legs. The day is the date picker's, in ``swish.ui.chrome``.
"""

import math
from collections.abc import Iterable

import streamlit as st

from swish.ui.queries import LegKey

DAY, GAME, RUN, PLAYER, STAT = "date", "game", "run", "player", "stat"
LEG = "leg"
BACKTEST = "backtest"
GAME_PAGE, EDGES_PAGE, OVERRIDES_PAGE = "views/game.py", "views/edges.py", "views/overrides.py"
PERFORMANCE_PAGE, AUDIT_PAGE = "views/performance.py", "views/audit.py"


def read(name: str) -> str | None:
    """One value of the address, or None where it has none."""
    return st.query_params.get(name) or None


def write(**values: str | None) -> None:
    """Put values in the address, and take out those that are None. The page isn't loaded again."""
    for name, value in values.items():
        if value is None:
            st.query_params.pop(name, None)
        elif st.query_params.get(name) != value:
            st.query_params[name] = value


def leave_game() -> None:
    """Take the game, what is shown of it and the legs of a parlay out of the address. Another day has other
    games."""
    write(**dict.fromkeys((GAME, RUN, PLAYER, LEG)))


def leg_text(leg: LegKey) -> str:
    """A leg of a parlay as the address has it: ``0022600401:player_points:1628369:over:26.5``. A part it
    hasn't is left empty."""
    line = "" if leg.line is None else f"{leg.line:g}"
    return f"{leg.game_id}:{leg.market_key}:{leg.player_id or ''}:{leg.outcome}:{line}"


def _leg(text: str) -> LegKey | None:
    """A leg out of the address, or None for something that isn't one."""
    parts = text.split(":")
    if len(parts) != 5 or not (parts[0] and parts[1] and parts[3]):
        return None
    game_id, market_key, player, outcome, line = parts
    try:
        found = LegKey(game_id, market_key, int(player) if player else None, outcome, float(line or 0))
    except ValueError:
        return None
    if found.line is None or not math.isfinite(found.line):
        return None
    return found if line else found._replace(line=None)


def read_legs() -> list[LegKey]:
    """The legs of the parlay in the address, each once."""
    found = (_leg(text) for text in st.query_params.get_all(LEG))
    return list(dict.fromkeys(leg for leg in found if leg is not None))


def write_legs(legs: Iterable[LegKey]) -> None:
    """Put the legs of the parlay in the address, in place of those there."""
    said = [leg_text(leg) for leg in legs]
    if not said:
        st.query_params.pop(LEG, None)
    elif st.query_params.get_all(LEG) != said:
        st.query_params[LEG] = said


def of_override(game_id: str, player_id: int | None = None) -> dict[str, str]:
    """What a link to the Overrides page puts in its address, to open its form with a game and a player
    already chosen."""
    return {GAME: game_id} | ({} if player_id is None else {PLAYER: str(player_id)})


def of_audit(game_id: str | None = None) -> dict[str, str]:
    """What a link to the Audit page puts in its address, to open it on one game of the day. The day is the
    date picker's, as on the Game page."""
    return {} if game_id is None else {GAME: game_id}


def of_game(
    game_id: str,
    *,
    run_id: str | None = None,
    player_id: int | None = None,
    stat: str | None = None,
) -> dict[str, str]:
    """What a link to a game puts in the Game page's address, with one of its runs, players and statistics.
    The day isn't in it: the date picker keeps its day from page to page, and Streamlit lets nothing else
    write it."""
    values = {
        GAME: game_id,
        RUN: run_id,
        PLAYER: None if player_id is None else str(player_id),
        STAT: stat,
    }
    return {name: value for name, value in values.items() if value is not None}
