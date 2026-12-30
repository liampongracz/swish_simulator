"""What the address says of the page being shown, beside the day.

A page can be bookmarked and linked to because what it shows is in the address: the game, the run, the
player and the statistic, such as ``/game?date=2026-12-21&game=0022600401&player=1628369&stat=points``.
The day is the date picker's, in ``swish.ui.chrome``.
"""

import streamlit as st

DAY, GAME, RUN, PLAYER, STAT = "date", "game", "run", "player", "stat"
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
    """Take the game and what is shown of it out of the address. Another day has other games."""
    write(**dict.fromkeys((GAME, RUN, PLAYER)))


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
