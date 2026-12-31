"""The What-if section of the Game page (build step U5): try a change on a run before saving it.

The changes are saved as drafts, which no live run reads, and the run lane makes the run on screen again
with them. The section waits for it, shows its first look and then the whole of it beside the run it changes,
and has the drafts saved as overrides or dropped. What was chosen is in
docs/decisions/2026-12-30-what-if-runs.md.
"""

from collections.abc import Sequence
from datetime import datetime

import pandas as pd
import streamlit as st

from swish.db import DatabaseBusyError, run_queue
from swish.overrides import (
    MODEL_TYPES,
    OverrideError,
    OverrideInput,
    SavedOverride,
    ask_what_if,
    check_entry,
    drop_drafts,
    promote_drafts,
)
from swish.ui import address, bets, chrome, comparison, data, format, queries
from swish.ui.disk import read_disk_health
from swish.ui.queries import Comparison, GameRun, GameView, WhatIf, WhatIfStanding
from swish.ui.views.overrides import SOURCES, TYPES, busy_said, value_field

# The page looks at a request this often while it waits for its run.
LOOK_SECONDS = 2
# After this long a request that still waits says what the run lane is doing.
PATIENCE_SECONDS = 30
# How many of the players a change moved are listed at once.
_MOST_MOVED = 10
_OPEN = (run_queue.WAITING, run_queue.RUNNING)
_KINDS = {kind: name for kind, name in TYPES.items() if kind in MODEL_TYPES}
# What the form's widgets are kept under.
_PLAYER, _KIND, _CHANCE, _MINUTES, _PLACE = (
    "try_player", "try_kind", "try_chance", "try_minutes", "try_place",
)  # fmt: skip
_CHANGES, _PROBLEM, _SHOWN, _REASON, _SOURCE = (
    "try_changes", "try_problem", "try_shown", "try_reason", "try_source",
)  # fmt: skip
# What a draft says of itself until the user says why, when it is saved.
_NO_REASON_YET, _NO_SOURCE_YET = "What-if.", "own_read"


def changes_said(one: WhatIf) -> str:
    """What a what-if run tries: ``Jayson Tatum out, Jaylen Brown at most 24 min``."""
    return ", ".join(
        f"{draft.player} {format.override(draft.override_type, draft.value, None)}" for draft in one.drafts
    )


def base_run(view: GameView) -> GameRun | None:
    """The run a change is tried on: the live run on screen, or the one the what-if run on screen was
    compared with."""
    run = view.run
    if run is not None and run.run_type == "what_if":
        run = next((one for one in view.runs if one.run_id == run.base_run_id), None)
    return run if run is not None and run.run_type == "live" and run.checks_passed else None


# Asking for a run.


def _changes(game_id: str) -> list[OverrideInput]:
    """The changes picked so far for a game, which are kept until they are run."""
    kept: dict[str, list[OverrideInput]] = st.session_state.setdefault(_CHANGES, {})
    return kept.setdefault(game_id, [])


def _in_the_form(game_id: str) -> OverrideInput | None:
    """The change the form holds now. None until it has a player and a value."""
    state = st.session_state
    kind = state.get(_KIND) or "availability"
    chance = state.get(_CHANCE)
    value = {
        "availability": None if chance is None else chance / 100,
        "minutes_cap": state.get(_MINUTES),
        "minutes_target": state.get(_MINUTES),
        "starter": state.get(_PLACE),
    }[kind]
    if state.get(_PLAYER) is None or value is None:
        return None
    return OverrideInput(
        kind, _NO_REASON_YET, _NO_SOURCE_YET, player_id=state[_PLAYER], game_id=game_id, value=value
    )


def _add(game_id: str) -> None:
    """Take the form's change among those to try, in place of the one there was of its player and type."""
    state = st.session_state
    state[_PROBLEM] = None
    entry = _in_the_form(game_id)
    if entry is None:
        state[_PROBLEM] = "Choose a player and say what changes."
        return
    try:
        check_entry(entry)
    except OverrideError as error:
        state[_PROBLEM] = str(error)
        return
    changes = _changes(game_id)
    same = (entry.player_id, entry.override_type)
    changes[:] = [one for one in changes if (one.player_id, one.override_type) != same] + [entry]
    state[_CHANCE] = state[_MINUTES] = state[_PLACE] = state[_PLAYER] = None


def _take_out(game_id: str, place: int) -> None:
    del _changes(game_id)[place]


def _run(game_id: str, base: GameRun) -> None:
    """Ask for the run, with what the form still holds among its changes."""
    state = st.session_state
    if _in_the_form(game_id) is not None or not _changes(game_id):
        _add(game_id)
        if state[_PROBLEM]:
            return
    changes = _changes(game_id)
    state[_PROBLEM] = None
    try:
        asked = data.change(
            data.runtime().paths,
            lambda db: ask_what_if(db, game_id, base.run_id, base.cutoff_at, changes, data.now()),
        )
    except OverrideError as error:
        state[_PROBLEM] = str(error)
        return
    except DatabaseBusyError as error:
        state[_PROBLEM] = busy_said(error, "Nothing was asked for, and your changes are still here.")
        return
    changes.clear()
    state[_SHOWN] = asked.request_id


def _form(view: GameView, base: GameRun) -> None:
    """The changes to try, and the button that asks for the run."""
    game_id, state = view.header.game_id, st.session_state
    teams = {view.header.away_team_id: view.header.away, view.header.home_team_id: view.header.home}
    players = {
        one.player_id: f"{one.player} ({teams.get(one.team_id, '')})"
        for one in view.availability.players
        if one.player_id is not None
    }
    if state.get(_PLAYER) not in players:
        state[_PLAYER] = None
    with st.container(border=True):
        kind = st.pills(
            "Change", list(_KINDS), format_func=_KINDS.__getitem__, key=_KIND, default="availability",
            required=True, label_visibility="collapsed",
        )  # fmt: skip
        left, middle, right = st.columns([3, 3, 1], vertical_alignment="bottom")
        left.selectbox(
            "Player", list(players), format_func=players.__getitem__, key=_PLAYER, index=None,
            placeholder="Type a name",
        )  # fmt: skip
        with middle:
            value_field(kind or "availability", _CHANCE, _MINUTES, _PLACE)
        right.button("Add", icon=":material/add:", key="try_add", on_click=_add, args=(game_id,),
                     help="Add it to the changes, to try several at once.")  # fmt: skip
        for place, one in enumerate(_changes(game_id)):
            said, button = st.columns([6, 1], vertical_alignment="center")
            words = format.override(one.override_type, one.value, None)
            said.markdown(f"**{players.get(one.player_id or 0, one.player_id)}** {words}")
            button.button("Take out", key=f"try_take_out_{place}", on_click=_take_out, args=(game_id, place))
        st.button(
            "Run what-if", type="primary", icon=":material/science:", key="try_run", on_click=_run,
            args=(game_id, base),
        )  # fmt: skip
        if state.get(_PROBLEM):
            st.error(state[_PROBLEM], icon=":material/error:")


# Waiting for it.


def _lane_said(standing: WhatIfStanding, now: datetime) -> str:
    """Why a request still waits: what the run lane is busy with, or that it has stopped."""
    stays = "The request stays in the queue."
    lane = next(one for one in read_disk_health(data.runtime().paths, now).lanes if one.lane == "run")
    if lane.paused:
        return f"The run lane is paused, so nothing is run. {stays}"
    if lane.silent(now):
        last = None if lane.heartbeat is None else lane.heartbeat.at
        return f"The run lane has stopped: it last started {format.ago(last, now)}. {stays}"
    if standing.others_running:
        games = " and ".join(
            f"the {format.words(kind).replace('pre tip', 'pre-tip')} run of {game}"
            for kind, game in standing.others_running
        )
        return f"The run lane is busy with {games}. This run is next."
    return "The run lane is busy with another of its jobs. This run is the first it will make after it."


def waiting_said(standing: WhatIfStanding, requested_at: datetime, now: datetime) -> str:
    """Where a request stands, in a line."""
    first = data.runtime().settings.simulator.block_size
    if standing.status == run_queue.RUNNING:
        if standing.run_id is None:
            return f"Playing the first {first:,} games."
        return "This is the first look. The whole run is being played, and takes its place in a moment."
    if (now - requested_at).total_seconds() >= PATIENCE_SECONDS:
        return _lane_said(standing, now)
    return "Waiting for the run lane, which starts every minute."


@st.fragment(run_every=LOOK_SECONDS)
def _wait(one: WhatIf) -> None:
    """Look at a request while its run is awaited, and draw the page again when it has come further."""
    try:
        standing = data.look(data.runtime().paths, queries.what_if_standing, one.request_id)
    except DatabaseBusyError:
        st.info("The database is busy. Looking again in a moment.", icon="spinner")
        return
    if standing is None or (standing.status, standing.run_id) != (one.status, one.run_id):
        data.forget()
        st.rerun()
    st.info(waiting_said(standing, one.requested_at, data.now()), icon="spinner")


# What it came to.


def _compared(view: GameView, one: WhatIf) -> GameRun | None:
    """The run of a request that has figures to compare: its first look, or the whole of it. None before
    either, and for one that failed its checks."""
    run = next((each for each in view.runs if each.run_id == one.run_id), None)
    if run is None or not run.checks_passed:
        return None
    # A whole run whose prices fail their checks has no row. One made before that was so has a row that
    # says it passed, and its request says that it failed.
    return run if run.is_first_look or one.status != run_queue.FAILED else None


def _table(rows: Sequence[dict[str, str]]) -> None:
    st.table(pd.DataFrame(rows), hide_index=True, border="horizontal")


def _tiles(view: GameView, found: Comparison) -> None:
    home = view.header.home
    moves = comparison.game_moves(found.base, found.tried, view.header.home_team_id)
    spread, total, win = moves.fair_spread, moves.fair_total, moves.win
    # Each figure now, what it was, and how far the average behind it moved.
    tiles: tuple[tuple[str, str, str, str | None], ...] = (
        (
            f"{home} spread", format.line(spread.now, signed=True), format.line(spread.was, signed=True),
            f"{format.margin(moves.margin.moved)} margin" if moves.margin.shows() else None,
        ),
        (
            "Total", format.line(total.now), format.line(total.was),
            f"{format.margin(moves.total.moved)} points" if moves.total.shows() else None,
        ),
        (
            f"{home} to win", format.percent(win.now), format.percent(win.was),
            format.gain(win.moved) if win.shows(comparison.SEEN_IN_A_CHANCE) else None,
        ),
    )  # fmt: skip
    for column, (name, now, was, moved) in zip(st.columns(3), tiles, strict=True):
        with column, st.container(border=True):
            st.metric(name, now or "none", moved, delta_color="off")
            st.caption(f"Was {was or 'none'}{'' if moved else ', and stays there'}")


def _players(view: GameView, found: Comparison) -> None:
    moves = comparison.player_moves(found.base, found.tried)
    if not moves:
        st.caption("No player's figures moved.")
        return
    teams = {view.header.away_team_id: view.header.away, view.header.home_team_id: view.header.home}

    def rows(some: Sequence[comparison.PlayerMoves]) -> list[dict[str, str]]:
        return [
            {
                "Player": one.player,
                "Team": teams.get(one.team_id or 0, ""),
                "Plays": comparison.chance_cell(one.plays),
                **{format.STATS[stat][0]: comparison.cell(one.stats[stat]) for stat in comparison.STATS},
            }
            for one in some
        ]

    st.markdown("**Players it moves the most**")
    _table(rows(moves[:_MOST_MOVED]))
    st.caption(
        "Averages over the simulated games he plays in, with how far each moved. The first is the one whose "
        "minutes moved the furthest, a game he sits out counting as none."
    )
    if len(moves) > _MOST_MOVED:
        with st.expander(f"The others it moves ({len(moves) - _MOST_MOVED})"):
            _table(rows(moves[_MOST_MOVED:]))


def _changed_bets(found: Comparison) -> None:
    st.markdown("**Bets it judges otherwise**")
    if not found.changed_bets:
        st.caption(
            "None: every bet has the status it had."
            if found.base.markets.bets
            else "The run it changes hasn't been priced against any odds."
        )
        return
    _table(
        [
            {
                "Bet": bets.name(one.bet),
                "Was": bets.STATUS.get(one.was, one.was),
                "Now": bets.STATUS.get(one.bet.status, one.bet.status),
                "Model": comparison.chance_cell(comparison.Figure(one.was_model_prob, one.bet.model_prob)),
                "Market": format.percent(one.bet.market_prob),
                "Value": format.gain(bets.value(one.bet)),
            }
            for one in found.changed_bets
        ]
    )


def _several(view: GameView, kept: Sequence[WhatIf]) -> None:
    """The what-if runs that are kept, side by side."""
    home, rows = view.header.home, []
    for one in kept:
        run = _compared(view, one)
        if run is None:
            continue
        found = chrome.ask(queries.what_if_comparison, run.run_id, one.base_run_id)
        if found is None:
            continue
        moves = comparison.game_moves(found.base, found.tried, view.header.home_team_id)
        rows.append(
            {
                "What if": changes_said(one),
                f"{home} by": comparison.cell(moves.margin),
                "Total": comparison.cell(moves.total),
                f"{home} to win": comparison.chance_cell(moves.win),
            }
        )
    if len(rows) > 1:
        _table(rows)


# Saving and dropping.


def _warnings_said(one: WhatIf, saved: Sequence[SavedOverride]) -> list[str]:
    """What the user should know of the changes just saved, each thing once. One about a player names him,
    since several are saved together."""
    names = {draft.player_id: draft.player for draft in one.drafts}
    said = [
        warning.message
        if warning.is_of_team or each.override.player_id is None
        else f"{names[each.override.player_id]}: {warning.message}"
        for each in saved
        for warning in each.warnings
    ]
    return list(dict.fromkeys(said))


def _save(one: WhatIf) -> None:
    """Save the drafts as overrides in force from now, and ask for the news run they need."""
    state = st.session_state
    runtime = data.runtime()
    reason, source = (state.get(_REASON) or "").strip(), state.get(_SOURCE)
    if not reason:
        st.toast("Say why first: an override needs a reason.", icon=":material/block:")
        return
    ids, days = [draft.override_id for draft in one.drafts], runtime.settings.jobs.runs.news_days
    try:
        saved = data.change(
            runtime.paths,
            lambda db: promote_drafts(db, ids, data.now(), days, reason=reason, source=source),
        )
    except OverrideError as error:
        st.toast(str(error), icon=":material/block:")
        return
    except DatabaseBusyError as error:
        st.toast(busy_said(error, "Nothing was saved."), icon=":material/hourglass:")
        return
    state[_REASON] = ""
    run = (
        "A run was asked for, and starts within a minute."
        if any(each.requests for each in saved)
        else "The next scored run has it: the game is too far off for a run now."
    )
    st.toast(f"Saved {format.count(len(saved), 'override')}. {run}", icon=":material/check:")
    for warning in _warnings_said(one, saved):
        st.toast(warning, icon=":material/info:")


def _drop(one: WhatIf) -> None:
    ids = [draft.override_id for draft in one.drafts]
    try:
        data.change(data.runtime().paths, lambda db: drop_drafts(db, ids, data.now()))
    except DatabaseBusyError as error:
        st.toast(busy_said(error, "Nothing was dropped."), icon=":material/hourglass:")
        return
    st.toast("Dropped. Nothing was saved.", icon=":material/check:")


def _buttons(one: WhatIf) -> None:
    """What to do with the changes, and with the run where there is one."""
    with st.container(horizontal=True):
        with st.popover("Save overrides", icon=":material/check:"):
            st.caption(f"{changes_said(one)}. In force from now until the tip.")
            st.text_input("Reason", key=_REASON, placeholder="Warmed up with a limp", max_chars=300)
            st.pills("Source", list(SOURCES), format_func=SOURCES.__getitem__, key=_SOURCE,
                     default="news_report", required=True)  # fmt: skip
            st.button("Save", type="primary", key="try_save", on_click=_save, args=(one,))
        st.button(
            "Drop", icon=":material/delete:", key="try_drop", on_click=_drop, args=(one,),
            help="Nothing is saved, and the run stays in the run picker for a week.",
        )  # fmt: skip
        if one.run_id is not None and address.read(address.RUN) != one.run_id:
            st.button(
                "Show the whole page as this run", icon=":material/open_in_full:", key="try_open",
                on_click=lambda: address.write(run=one.run_id),
            )  # fmt: skip


def _shown(kept: Sequence[WhatIf]) -> WhatIf:
    """The what-if run to compare: the one picked where there are several."""
    if len(kept) == 1:
        return kept[0]
    by_id = {one.request_id: one for one in kept}
    if st.session_state.get(_SHOWN) not in by_id:
        st.session_state[_SHOWN] = kept[0].request_id
    picked = st.selectbox(
        "Compare", list(by_id), key=_SHOWN,
        format_func=lambda one: f"{changes_said(by_id[one])}, {format.clock(by_id[one].requested_at)}",
    )  # fmt: skip
    return by_id[picked]


def _ended_said(one: WhatIf, run: GameRun | None) -> str:
    """Why a request has no whole run to show. ``run`` is what is shown of it all the same."""
    if run is not None:
        what = "The full run didn't finish."
    elif one.run_id is not None:
        what = "Its figures aren't shown."
    else:
        what = "It wasn't run."
    return f"{what} {one.message or ''}".strip()


def _result(view: GameView, one: WhatIf) -> None:
    run = _compared(view, one)
    base = next((each for each in view.runs if each.run_id == one.base_run_id), None)
    with st.container(border=True):
        st.markdown(f"**What if: {changes_said(one)}**")
        if one.status in _OPEN:
            _wait(one)
        elif one.status != run_queue.DONE:
            st.warning(_ended_said(one, run), icon=":material/error:")
        if run is not None:
            if run.is_first_look:
                st.badge(f"Preliminary: {run.n_sims:,} games", icon=":material/timelapse:", color="orange")
            against = "" if base is None else f" beside the run of {format.clock(base.run_at)}"
            st.caption(f"{run.n_sims:,} simulated games{against}, with the same draws and the same data.")
            for reason in run.stale_inputs.values():
                st.warning(reason, icon=":material/history:")
            found = chrome.ask(queries.what_if_comparison, run.run_id, one.base_run_id)
            if found is not None:
                _tiles(view, found)
                _players(view, found)
                _changed_bets(found)
        _buttons(one)


def section(view: GameView, base: GameRun, base_name: str, now: datetime) -> None:
    """The whole section, for a game that hasn't tipped."""
    st.subheader("What if")
    newest = next((one for one in view.runs if one.run_type == "live" and one.checks_passed), None)
    newer = "" if newest is None or newest == base else " There is a newer run of this game."
    st.caption(
        "Try a change before saving it. The run on screen is made again with the change and nothing else: "
        f"{base_name[0].lower()}{base_name[1:]}, made {format.ago(base.run_at, now)}. What has come in since "
        f"isn't in it.{newer}"
    )
    _form(view, base)
    kept = [one for one in view.what_ifs if one.is_open]
    if not kept:
        return
    if len(kept) > 1:
        _several(view, kept)
    _result(view, _shown(kept))
