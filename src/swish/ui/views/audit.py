"""The Audit page (build step U7): where a day's projections missed by more than chance, and what a person
makes of each.

The games and what was projected of them come from the working copy. The flagged misses come from the live
database, where the reviewed mark and the note are kept, so what is saved here shows at once.
"""

from collections import Counter
from collections.abc import Sequence
from datetime import date
from typing import Any

import pandas as pd
import streamlit as st

from swish.db import DatabaseBusyError, DatabaseError
from swish.db.audit_notes import update_review_note
from swish.ui import address, chrome, data, format, queries
from swish.ui.queries import AuditDay, AuditedGame, FlaggedMiss
from swish.ui.views.slate import RUN_NAMES

_ALL, _STRUCTURAL, _SHOOTING = "All", "structural", "shooting"
_KINDS = {_ALL: "All", _STRUCTURAL: "Structural", _SHOOTING: "Shooting"}
_KIND_COLOR = {_STRUCTURAL: "orange", _SHOOTING: "blue"}
_KIND, _UNREVIEWED, _GAME, _STAT = "audit_kind", "audit_unreviewed", "audit_game", "audit_stat"
_PROBLEM = "audit_problem"
_STAT_NAMES = {"margin": "Margin", "total": "Total"}


def _stat(name: str) -> str:
    return _STAT_NAMES.get(name, format.stat(name))


def _signed(name: str, value: float) -> str:
    """A figure of a miss: a margin with its sign, and anything else to one decimal."""
    return format.margin(value) if name == "margin" else format.average(value)


# The games.


def games_table(found: AuditDay, misses: Sequence[FlaggedMiss] | None) -> None:
    """Each finished game beside what was projected, with how many misses were flagged in it."""
    counted = Counter(miss.game_id for miss in misses or ())
    st.subheader("Games")
    st.table(
        pd.DataFrame(
            {
                "Game": game.game,
                "Result": game.result,
                "Margin": f"{game.real_margin:+d}",
                "Projected margin": format.margin(game.margin),
                "Total": f"{game.real_total:,}",
                "Projected total": format.average(game.total),
                "Run": "No run to audit" if game.cutoff_label is None else RUN_NAMES[game.cutoff_label],
                "Flagged misses": "" if misses is None or game.run_id is None else f"{counted[game.game_id]}",
            }
            for game in found.games
        ),
        hide_index=True, border="horizontal",
    )  # fmt: skip
    st.caption(
        "Margins are the home team's, the second one named. A game is audited on its last run before the tip "
        "that passed its checks with its inputs up to date."
    )


# The misses.


def _filters(games: Sequence[AuditedGame], misses: Sequence[FlaggedMiss]) -> list[FlaggedMiss]:
    """The misses the filters leave, the largest first. The game can come from the address."""
    kind_at, game_at, stat_at, seen_at = st.columns([3, 3, 3, 2], vertical_alignment="bottom")
    kind = kind_at.segmented_control(
        "Kind", list(_KINDS), format_func=_KINDS.__getitem__, default=_ALL, required=True, key=_KIND,
        help="Structural misses are of minutes, shots taken and chances. Shooting misses are shots that fell "
        "or didn't, and say little of the model.",
    ) or _ALL  # fmt: skip
    names = {game.game_id: game.game for game in games}
    asked = address.read(address.GAME)
    if st.session_state.get(f"{_GAME}_asked") != asked:
        st.session_state[f"{_GAME}_asked"] = asked
        st.session_state[_GAME] = asked if asked in names else None
    if st.session_state.get(_GAME) not in names:
        st.session_state[_GAME] = None
    game_id = game_at.selectbox(
        "Game", list(names), format_func=names.__getitem__, index=None, key=_GAME, placeholder="Every game",
        on_change=_game_picked,
    )  # fmt: skip
    stats = [one for one in (*_STAT_NAMES, *format.STATS) if any(miss.stat_name == one for miss in misses)]
    if st.session_state.get(_STAT) not in stats:
        st.session_state[_STAT] = None
    stat = stat_at.selectbox(
        "Statistic", stats, format_func=_stat, index=None, key=_STAT, placeholder="Every statistic"
    )
    unreviewed = seen_at.toggle("Not reviewed yet", key=_UNREVIEWED)
    return [
        miss
        for miss in misses
        if kind in (_ALL, miss.kind)
        and game_id in (None, miss.game_id)
        and stat in (None, miss.stat_name)
        and not (unreviewed and miss.is_reviewed)
    ]


def _game_picked() -> None:
    """Keep the game picked in the address."""
    picked = st.session_state.get(_GAME)
    address.write(**{address.GAME: picked})
    st.session_state[f"{_GAME}_asked"] = picked


def _key(miss: FlaggedMiss, what: str) -> str:
    return f"{what}_{miss.run_id}_{miss.entity_id}_{miss.stat_name}"


def _save(miss: FlaggedMiss) -> None:
    """Save what is said of a miss, as its box and its words stand now."""
    state = st.session_state
    state[_PROBLEM] = None
    reviewed, note = bool(state[_key(miss, "reviewed")]), str(state[_key(miss, "note")] or "")
    try:
        data.change(
            data.runtime().paths, update_review_note, miss.run_id, miss.entity_id, miss.stat_name, reviewed,
            note,
        )  # fmt: skip
    except DatabaseBusyError as error:
        holder = error.holder or "another program"
        state[_PROBLEM] = (
            f"The database is busy, held by {holder}. Nothing was saved, and what you typed is still here. "
            "Try again in a moment."
        )
        return
    except DatabaseError as error:
        state[_PROBLEM] = str(error)
        return
    st.toast(
        f"Saved what you said of {_who(miss)}'s {_stat(miss.stat_name).lower()}.", icon=":material/check:"
    )


def _who(miss: FlaggedMiss) -> str:
    if miss.player_id is None:
        return miss.game
    return miss.player or f"Player {miss.entity_id}"


def _row(miss: FlaggedMiss) -> None:
    """One miss: what it is, and what a person says of it."""
    with st.container(border=True):
        who, said, mark, note, save = st.columns([3, 3.2, 1.3, 4, 1.2], vertical_alignment="center")
        team = f" ({miss.team})" if miss.team else ""
        who.markdown(f"**{_who(miss)}**{team} · {_stat(miss.stat_name)}")
        if miss.player_id is not None:
            who.caption(miss.game)
        said.markdown(
            f"**{_signed(miss.stat_name, miss.actual)}**, projected {_signed(miss.stat_name, miss.projected)}"
        )
        said.badge(
            f"{_KINDS.get(miss.kind, miss.kind)}, {miss.z_score:+.1f} SD",
            color=_KIND_COLOR.get(miss.kind, "gray"),  # type: ignore[arg-type]
        )
        # What is stored is what the box and the words start from. What is typed since stays.
        mark.checkbox("Reviewed", value=miss.is_reviewed, key=_key(miss, "reviewed"))
        note.text_input(
            "Note", value=miss.note or "", key=_key(miss, "note"), label_visibility="collapsed",
            placeholder="Such as: started for the first time in a month", max_chars=500,
        )  # fmt: skip
        if miss.next_game_id is not None and miss.player_id is not None:
            note.page_link(
                address.OVERRIDES_PAGE, label=f"Enter override for {miss.next_game}",
                icon=":material/edit_note:",
                query_params=address.of_override(miss.next_game_id, miss.player_id),
            )  # fmt: skip
        save.button("Save", key=_key(miss, "save"), on_click=_save, args=(miss,), width="stretch")


def misses_list(found: AuditDay, misses: Sequence[FlaggedMiss]) -> None:
    st.subheader("Flagged misses")
    if not any(game.run_id for game in found.games):
        st.caption("None of these games has a run to audit.")
        return
    if not misses:
        st.caption(
            "No projection of these games missed by 2.5 standard deviations or more, or they haven't been "
            "audited yet. The audit is part of the morning's scoring."
        )
        return
    kinds = Counter(miss.kind for miss in misses)
    reviewed = sum(miss.is_reviewed for miss in misses)
    st.caption(
        f"{format.count(len(misses), 'miss', 'misses')} of 2.5 standard deviations or more: "
        f"{kinds[_STRUCTURAL]} structural and {kinds[_SHOOTING]} shooting. {reviewed} reviewed."
    )
    shown = _filters(found.games, misses)
    if st.session_state.get(_PROBLEM):
        st.error(st.session_state[_PROBLEM], icon=":material/error:")
    if not shown:
        st.caption("No miss is left by these filters.")
    for miss in shown:
        _row(miss)


def _misses(day: date) -> list[FlaggedMiss] | None:
    found: Any = chrome.ask(queries.flagged_misses, day, data.next_minute())
    return None if found is None else list(found)


def render() -> None:
    picked = chrome.picked_day()
    st.title("Audit")
    found = chrome.ask(queries.audited_day, picked, history=True)
    if found is None:
        return
    if found.day is None:
        st.caption(format.long_day(picked))
        st.info("No finished game has been loaded yet.", icon=":material/event_busy:")
        return
    st.caption(format.long_day(found.day))
    if found.day != picked:
        st.info(
            f"No game of {format.long_day(picked)} is over and loaded yet. This is the last day with one.",
            icon=":material/history:",
        )
    misses = _misses(found.day)
    games_table(found, misses)
    if misses is not None:
        misses_list(found, misses)


if __name__ == "__main__":
    render()
