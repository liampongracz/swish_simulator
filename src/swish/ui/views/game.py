"""The Game page (build step U2): one game in depth, as one of its runs has it.

The address names the game, the run, the player and the statistic, and it is what the pickers follow, so a
link from another page and a click on this one do the same thing. The box score is a part of its own: a
click in it redraws only it and the player's chart below it.
"""

from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import numpy as np
import pandas as pd
import streamlit as st

from swish.common import EASTERN, runs
from swish.db import DatabaseBusyError, run_queue
from swish.ui import address, adjustments, bets, chrome, data, format, queries, sim_charts
from swish.ui.queries import (
    GameHeader,
    GameRun,
    GameView,
    PlayerLine,
    PlayerNews,
    PricedBet,
    QueuedRun,
    StatSummary,
)
from swish.ui.views import what_if
from swish.ui.views.slate import has_tipped

_KIND = {"morning": "Morning run", "afternoon": "Afternoon run", "pre_tip": "Pre-tip run"}
_TYPE = {"what_if": "What-if run", "shadow": "Run without its overrides", "backtest": "Backtest run"}
_MARKETS = {"spreads": "Spread", "totals": "Total", "h2h": "Moneyline"}
# The columns of the box score, and the statistics the player's chart can show.
_BOX = (
    "minutes", "points", "rebounds", "assists", "threes_made", "steals", "blocks", "turnovers",
    "points_rebounds_assists",
)  # fmt: skip
_CHARTED = (
    "points", "rebounds", "assists", "threes_made", "points_rebounds_assists", "points_rebounds",
    "points_assists", "rebounds_assists", "blocks_steals", "steals", "blocks", "turnovers", "minutes",
    "field_goals_made", "free_throws_made", "free_throws_attempted",
)  # fmt: skip
# What a player reaches in a game or doesn't. It has a chance and nothing to chart, and it can be picked
# where a book posts it.
_REACHED = ("double_double", "triple_double")
# Where the page keeps which box scores it has drawn.
_TABLES = "box_scores"
# How many of the teammates a projection turns on are shown.
_TEAMMATES = 3
_OPEN = (run_queue.WAITING, run_queue.RUNNING)


def _table(rows: Sequence[dict[str, Any]], status: str | None = None) -> None:
    frame = pd.DataFrame(rows)
    shown = frame if status is None else frame.style.apply(format.status_style, subset=[status])
    st.table(shown, hide_index=True, border="horizontal")


# The pickers.


def _follow_game() -> None:
    address.write(game=st.session_state["picked_game"], run=None, player=None)


def _follow_run(newest: str | None) -> None:
    # The newest run isn't named, so that the address goes on to the next one when it is made.
    picked = st.session_state["picked_run"]
    address.write(run=None if picked == newest else picked)


def game_picker(page: queries.GamePage) -> None:
    """The day's games, and the one shown where it is of another day."""
    names = {
        game.game_id: f"{game.game}, {'no time yet' if game.tip_at is None else format.clock(game.tip_at)}"
        for game in page.games
    }
    shown = None if page.view is None else page.view.header
    if shown is not None:
        names.setdefault(shown.game_id, f"{shown.game}, {format.long_day(shown.game_date)}")
    st.session_state["picked_game"] = None if shown is None else shown.game_id
    st.selectbox(
        "Game", list(names), format_func=names.__getitem__, key="picked_game", on_change=_follow_game,
        index=0 if shown else None, placeholder="Choose a game",
    )  # fmt: skip


def run_name(run: GameRun, header: GameHeader, tries: str = "") -> str:
    """A run as the picker lists it: ``News run, 6:32 PM, injury report``. ``tries`` is what a what-if run
    changes."""
    kind = _TYPE.get(run.run_type) or _KIND.get(run.cutoff_label or "", "News run")
    same_day = run.run_at.astimezone(EASTERN).date() == header.game_date
    said = [kind, format.clock(run.run_at) if same_day else format.day_and_clock(run.run_at)]
    if run.reason is not None:
        said.append(format.words(run.reason))
    if tries:
        said.append(tries)
    if run.is_first_look:
        said.append("first look")
    return ", ".join(said) + ("" if run.checks_passed else " (checks failed)")


def run_picker(view: GameView) -> None:
    """The game's live and what-if runs, the newest first, and the run shown whatever it is."""
    shown = view.run
    if shown is None:
        st.selectbox("Run", [], placeholder="No run yet", disabled=True)
        return
    tries = {one.run_id: what_if.changes_said(one) for one in view.what_ifs if one.run_id is not None}
    names = {
        run.run_id: run_name(run, view.header, tries.get(run.run_id, ""))
        for run in view.runs
        if run.is_pickable or run == shown or run.run_id in tries
    }
    newest = next((run.run_id for run in view.runs if run.run_type == "live" and run.checks_passed), None)
    if newest is not None:
        names[newest] = f"Newest: {names[newest][0].lower()}{names[newest][1:]}"
    st.session_state["picked_run"] = shown.run_id
    st.selectbox(
        "Run", list(names), format_func=names.__getitem__, key="picked_run", on_change=_follow_run,
        args=(newest,),
    )  # fmt: skip


# Asking for a run.


def ask_again(game_id: str, tip_at: datetime | None) -> None:
    """Ask for a fresh run of a game. The moment is looked at again here, since the button may have been
    drawn a while before the tip."""
    now = data.now()
    if tip_at is None or tip_at <= now:
        st.toast("The game has tipped, so no run was asked for.", icon=":material/block:")
        return
    try:
        data.change(
            data.runtime().paths, run_queue.enqueue_news, game_id, run_queue.MANUAL, now, run_queue.UI
        )
    except DatabaseBusyError as error:
        st.toast(
            f"The database is busy, held by {error.holder or 'another program'}. Nothing was asked for. Try "
            "again in a moment.",
            icon=":material/hourglass:",
        )
        return
    st.toast("Asked for a run. It starts within a minute.", icon=":material/check:")


def _request_said(request: QueuedRun) -> str:
    who = "by hand" if request.reason == run_queue.MANUAL else f"for {format.words(request.reason)}"
    ended = f": {request.message}" if request.message else "."
    return f"Last asked for {who} at {format.clock(request.requested_at)}, {request.status}{ended}"


def run_again(view: GameView, now: datetime) -> None:
    header = view.header
    tipped = has_tipped(header.tip_at, header.status, now)
    refused = (
        "The game has tipped."
        if tipped
        else "The game isn't on the schedule with a time."
        if header.tip_at is None or header.status != "scheduled"
        else None
    )
    st.button(
        "Run again", icon=":material/refresh:", key="run_again", disabled=refused is not None,
        help=refused or "Ask for a fresh run. If nothing has changed since the last one, none is made.",
        on_click=ask_again, args=(header.game_id, header.tip_at),
    )  # fmt: skip


@st.fragment(run_every=data.LIVE_SECONDS)
def _watch(day: Any, game_id: str, run_id: str | None, seen: tuple[str, int]) -> None:
    """Look for the end of a request while the page is open, and draw the page again when it comes."""
    page = chrome.ask(queries.game_page, day, game_id, run_id)
    if page is None or page.view is None or page.view.header.last_request is None:
        return
    request = page.view.header.last_request
    if (request.status, len(page.view.runs)) != seen:
        st.rerun()
    st.caption(_request_said(request))


# The top of the page.


def _rest(team: str, days: int | None, back_to_back: bool | None) -> str | None:
    if back_to_back:
        return f"{team} on a back-to-back"
    return None if days is None else f"{team} on {format.count(days, 'day')} of rest"


def header_lines(header: GameHeader) -> None:
    st.title(header.game)
    st.markdown(
        f"{header.away_name} at {header.home_name}{' (neutral site)' if header.is_neutral_site else ''}"
    )
    if header.home_score is not None and header.away_score is not None:
        st.markdown(f"**{header.away} {header.away_score}, {header.home} {header.home_score}**")
    tip = (
        f"{format.day_and_clock(header.tip_at)} ET"
        if header.tip_at is not None
        else f"{format.long_day(header.game_date)}, no time yet"
    )
    said = [
        tip if header.status != "postponed" else f"Postponed, was {tip}",
        ", ".join(one for one in (header.venue, header.city) if one),
        _rest(header.away, header.away_rest_days, header.away_is_back_to_back),
        _rest(header.home, header.home_rest_days, header.home_is_back_to_back),
        f"Referees: {', '.join(header.referees)}" if header.referees else "Referees not posted",
    ]
    st.caption(" · ".join(one for one in said if one))


def run_state(view: GameView, now: datetime) -> None:
    """What to know of the run before its numbers are read."""
    header, run = view.header, view.run
    if run is None:
        failed = next((one for one in view.runs if one.run_type == "live"), None)
        if failed is not None:
            st.error(
                f"Every run of this game has failed its checks, the last at {format.clock(failed.run_at)}. "
                "So there are no numbers to show.",
                icon=":material/error:",
            )
            return
        coming = None if header.tip_at is None else runs.next_run(header.game_date, header.tip_at, now)
        next_one = (
            ""
            if coming is None
            else f" The next is the {_KIND[coming[0]].lower()} at {format.clock(coming[1])}."
        )
        st.info(f"This game has no run yet.{next_one}", icon=":material/schedule:")
        return
    if not run.checks_passed:
        st.error("This run failed its checks, so don't rely on its numbers.", icon=":material/error:")
    failed_since = [
        one
        for one in view.runs
        if one.run_type == "live" and not one.checks_passed and one.run_at > run.run_at
    ]
    if failed_since:
        st.warning(
            f"A newer run, at {format.clock(failed_since[0].run_at)}, failed its checks. This one is older.",
            icon=":material/warning:",
        )
    if run.run_type in ("shadow", "backtest"):
        st.warning(f"This is a {_TYPE[run.run_type].lower()}, not a projection.", icon=":material/warning:")
    if run.run_type == "what_if":
        tried = next((what_if.changes_said(one) for one in view.what_ifs if one.run_id == run.run_id), "")
        st.info(
            f"This is a what-if run and not the game's projection.{f' It tries: {tried}.' if tried else ''}"
            + (f" It is a first look, of {run.n_sims:,} games." if run.is_first_look else ""),
            icon=":material/science:",
        )
    for reason in run.stale_inputs.values():
        st.warning(f"This run is stale. {reason}", icon=":material/history:")


def run_details(run: GameRun) -> None:
    with st.expander("Run details"):
        facts = {
            "Run": run.run_id,
            "Cutoff": f"{format.day_and_clock(run.cutoff_at)} ET",
            "Made": f"{format.day_and_clock(run.run_at)} ET, in {run.runtime_seconds:.0f} s",
            "Simulated games": f"{run.n_sims:,}, {run.stage}, seed {run.seed}",
            "Overrides applied": ", ".join(map(str, run.override_ids)) or "none",
            "Fitted models": ", ".join(f"{part} {one}" for part, one in run.model_versions.items()) or "none",
            "Features": run.feature_set_id,
            "Repeats": run.base_run_id or "",
            "Commit": (run.code_commit or "")[:7],
            "Simulated games kept in": run.sims_path or "dropped",
        }
        _table([{"What": what, "Is": said} for what, said in facts.items() if said])
        st.markdown("**Checks**" + ("" if run.checks_passed else " (failed)"))
        if run.checks:
            _table([{"Check": format.words(one), "Found": str(found)} for one, found in run.checks.items()])
        else:
            st.caption("The run kept no checks.")


# The game's markets.


def bets_table(found: Sequence[PricedBet]) -> None:
    """Both sides of some lines, as the pricer stored them."""
    _table(
        [
            {
                "Bet": bets.side(bet, bet.line).capitalize() if bet.outcome in ("over", "under", "yes", "no")
                else bets.side(bet, bet.line),
                "Model": format.percent(bet.model_prob),
                "Market": format.percent(bet.market_prob),
                "Edge": format.gain(bet.edge),
                "Blend": format.percent(bet.best_blend_prob),
                "Best price": bets.price(bet) + (" (off market)" if bet.is_off_market else ""),
                "Value": format.gain(bets.value(bet)),
                "Status": bets.STATUS.get(bet.status, bet.status),
            }
            for bet in found
        ],
        status="Status",
    )  # fmt: skip


@st.cache_data(max_entries=20, show_spinner=False)
def _game_games(sims_folder: str | None) -> tuple[np.ndarray, np.ndarray] | None:
    return sim_charts.read_game_distribution(sims_folder)


@st.cache_data(max_entries=200, show_spinner=False)
def _player_games(sims_folder: str | None, player_id: int, stat: str) -> np.ndarray | None:
    return sim_charts.read_player_distribution(sims_folder, player_id, stat)


@st.cache_data(max_entries=100, show_spinner=False)
def _split(sims_folder: str | None, player_id: int, stat: str) -> list[sim_charts.TwoCases]:
    settings = data.runtime().settings.pricer
    return sim_charts.read_bimodal_split(sims_folder, player_id, stat, settings)


@st.cache_data(max_entries=20, show_spinner=False)
def _on_floor(sims_folder: str | None) -> pd.DataFrame | None:
    return sim_charts.read_on_floor(sims_folder)


@st.cache_data(max_entries=20, show_spinner=False)
def _adjustments(sims_folder: str | None) -> dict[str, Any] | None:
    return sim_charts.read_adjustments(sims_folder)


def _folder(run: GameRun) -> str | None:
    """Where a run's simulated games are, or None once they have been dropped."""
    return None if run.sims_path is None else str(data.runtime().paths.data / run.sims_path)


def _market_now(view: GameView, market_key: str) -> tuple[float | None, float | None]:
    """The market's line and the home or over side's chance: from the odds the run was priced against, or
    the newest odds where it was priced against none."""
    for bet in [] if view.markets is None else view.markets.bets:
        if bet.market_key == market_key and bet.outcome in ("home", "over"):
            return bet.line, bet.market_prob
    for point in reversed(view.odds):
        if point.market_key == market_key:
            return point.line, point.market_prob
    return None, None


def game_markets(view: GameView) -> None:
    st.subheader("Game markets")
    home = view.header.home
    spread, total, win = (_market_now(view, key) for key in _MARKETS)
    markets = view.markets
    fair_spread, fair_total = (
        None if markets is None or name not in markets.projected else markets.projected[name].mean
        for name in ("fair_spread", "fair_total")
    )
    fair_win = None if markets is None else markets.win.get(view.header.home_team_id)
    tiles = (
        (f"{home} spread", format.line(fair_spread, signed=True), format.line(spread[0], signed=True)),
        ("Total", format.line(fair_total), format.line(total[0])),
        (f"{home} to win", format.percent(fair_win), format.percent(win[1])),
    )
    for column, (name, model, market) in zip(st.columns(3), tiles, strict=True):
        with column, st.container(border=True):
            st.metric(f"{name}, model", model or "no run")
            st.caption(f"Market: {market or 'no odds yet'}")
    if markets is None or view.run is None:
        return
    if markets.bets:
        st.caption(f"Priced against the odds of {format.day_and_clock(markets.bets[0].snapshot_at)} ET.")
        bets_table(markets.bets)
    else:
        st.caption("This run hasn't been priced against any odds yet.")
    with st.expander("The simulated margin and total"):
        games = _game_games(_folder(view.run))
        if games is None:
            st.caption("This run's simulated games have been dropped, so there is nothing to draw.")
            return
        margin, points = games
        left, right = st.columns(2)
        # A home team at -4.5 covers when it wins by more than 4.5, so the line sits at the margin 4.5.
        left.altair_chart(
            sim_charts.game_market_chart(
                margin,
                f"{home} margin",
                None
                if spread[0] is None
                else (f"Market {home} {format.line(spread[0], signed=True)}", -spread[0]),
                None
                if fair_spread is None
                else (f"Fair {home} {format.line(fair_spread, signed=True)}", -fair_spread),
            )
        )
        right.altair_chart(
            sim_charts.game_market_chart(
                points,
                "Total points",
                None if total[0] is None else (f"Market {format.line(total[0])}", total[0]),
                None if fair_total is None else (f"Fair {format.line(fair_total)}", fair_total),
            )
        )


def odds_through_the_day(view: GameView) -> None:
    st.subheader("Odds through the day")
    if not view.odds:
        st.caption("No odds have been read for this game yet.")
        return
    times = [(run_name(run, view.header), run.run_at) for run in view.runs if run.run_type == "live"]
    for column, key in zip(st.columns(3), _MARKETS, strict=True):
        chart = sim_charts.odds_timeline_chart(view.odds, key, times)
        if chart is not None:
            column.altair_chart(chart)
    st.caption("The market's reading at each snapshot. A blue line is the moment a run was made.")


# Who plays.


def _lineup_said(player: PlayerNews) -> str:
    if player.lineup is None:
        return ""
    if player.is_active is False:
        return "inactive"
    place = "starts" if player.is_starter else "on the bench" if player.is_starter is not None else "active"
    return f"{place} ({player.lineup})"


def _enter(header: GameHeader, player: PlayerNews, now: datetime, label: str = "Enter") -> str:
    """A link that opens the override form with this game and player chosen. There is none once the game
    has tipped, or while it has no tip time, since the form takes neither. It opens beside this page, which
    stays as it is."""
    if (
        player.player_id is None
        or header.status != "scheduled"
        or header.tip_at is None
        or has_tipped(header.tip_at, header.status, now)
    ):
        return ""
    return f"[{label}](/overrides?{urlencode(address.of_override(header.game_id, player.player_id))})"


def _override_cell(entered: Sequence[str], header: GameHeader, player: PlayerNews, now: datetime) -> str:
    said = "; ".join(entered)
    return f"{said} {_enter(header, player, now, 'Change')}".strip() if said else _enter(header, player, now)


def _who_plays(players: Sequence[PlayerNews], header: GameHeader, now: datetime) -> list[dict[str, Any]]:
    return [
        {
            "Player": player.player,
            "Lineup": _lineup_said(player),
            "Plays": format.percent(player.p_plays),
            "Minutes": format.average(player.minutes),
            "Override": _enter(header, player, now),
        }
        for player in players
    ]


def availability(view: GameView, now: datetime) -> None:
    """The players there is news of, and everyone on the rosters on request."""
    st.subheader("Availability")
    news, header = view.availability, view.header
    teams = {header.away_team_id: header.away, header.home_team_id: header.home}
    report = (
        "Neither team is on an injury report yet"
        if news.injury_report_at is None
        else f"The injury report is of {format.moment(news.injury_report_at, header.game_date)}"
    )
    st.caption(f"As of {format.moment(min(news.as_of, now), header.game_date)}. {report}.")
    for team_id in news.not_submitted:
        st.caption(f":orange[{teams.get(team_id, team_id)} hasn't filed its report.]")
    entered: dict[int, list[str]] = {}
    for one in news.overrides:
        if one.player_id is None:
            note = f"**{teams.get(one.team_id, '')}:** {one.value_text or one.reason}"
            st.info(note, icon=":material/sticky_note_2:")
            continue
        entered.setdefault(one.player_id, []).append(
            format.override(one.override_type, one.value, one.value_text or one.reason)
            + (", overtaken by the lineup" if one.is_overtaken else "")
        )
    told = [
        player
        for player in news.players
        if player.status is not None or player.is_active is False or player.player_id in entered
    ]
    if told:
        _table(
            [
                {
                    "Team": teams.get(player.team_id, ""),
                    "Player": player.player,
                    "Report": player.status or "",
                    "Reason": player.reason or "",
                    "Lineup": _lineup_said(player),
                    "Plays": format.percent(player.p_plays),
                    "Minutes": format.average(player.minutes),
                    "Override": _override_cell(entered.get(player.player_id or 0, ()), header, player, now),
                }
                for player in sorted(told, key=lambda one: one.team_id != header.away_team_id)
            ],
            status="Report",
        )
        st.caption(
            "Plays is the share of the run's simulated games a player took the floor in, and Minutes his "
            "average in those. Both are empty for a player who took it in none."
        )
    else:
        st.caption("Nobody is on the report, inactive or overridden.")
    with st.expander("Everyone on the rosters"):
        for column, (team_id, name) in zip(st.columns(2), teams.items(), strict=True):
            column.markdown(f"**{name}**")
            players = [player for player in news.players if player.team_id == team_id]
            with column:
                if players:
                    _table(_who_plays(players, header, now))
                else:
                    st.caption("No roster is known for this moment.")


# The box score and the player's chart.


def _flags(line: PlayerLine) -> str:
    return ", ".join(
        f"{format.STATS[stat][0] if stat in format.STATS else format.words(stat)} {bets.side(bet, bet.line)}"
        for stat, found in line.bets.items()
        for bet in found
        if bet.status == "flagged"
    )


def _box_frame(lines: Sequence[PlayerLine]) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "Player": line.player,
            "Plays": line.p_plays,
            **{format.STATS[stat][0]: line.stats[stat].mean if stat in line.stats else None for stat in _BOX},
            "Two cases": ", ".join(
                format.STATS[stat][0] for stat in _BOX if stat in line.stats and line.stats[stat].is_bimodal
            ),
            "Flagged": _flags(line),
        }
        for line in lines
    )


def picked_cell(lines: Sequence[PlayerLine], cells: Sequence[Sequence[Any]]) -> tuple[int, str | None] | None:
    """The player a click in a box score is on, and the statistic where it is on one."""
    if not cells or cells[0][0] >= len(lines):
        return None
    row, column = cells[0]
    stat = next((stat for stat in _BOX if format.STATS[stat][0] == column), None)
    return lines[row].player_id, stat


def _table_key(view: GameView, name: str) -> str:
    """The name Streamlit keeps one team's box score under. The game is in it, or the cell clicked in one
    game would still be marked in the team's next one."""
    return f"box_{view.header.game_id}_{name}"


def _follow_cell(key: str, lines: Sequence[PlayerLine]) -> None:
    found = picked_cell(lines, st.session_state[key].selection.cells)
    if found is not None:
        # The other box score lets go of its cell, or a second click on it would say nothing new.
        for other in st.session_state.get(_TABLES, ()):
            if other != key:
                st.session_state[other] = {"selection": {"rows": [], "columns": [], "cells": []}}
        player_id, stat = found
        address.write(player=str(player_id), **({} if stat is None else {"stat": stat}))


def _follow_player() -> None:
    address.write(player=str(st.session_state["picked_player"]))


def _follow_stat() -> None:
    address.write(stat=st.session_state["picked_stat"])


@st.fragment
def box_score(view: GameView) -> None:
    st.subheader("Simulated box score")
    if not view.box_score:
        st.caption("There is no run to show players from.")
        return
    two_cases = any(one.is_bimodal for line in view.box_score for one in line.stats.values())
    st.caption(
        "Each player's averages over the simulated games he took the floor in. Click a number to see how it "
        "is spread."
        + (" Two cases names the statistics that move with whether a teammate plays." if two_cases else "")
    )
    header = view.header
    sides = {header.away_team_id: header.away, header.home_team_id: header.home, None: "Team not known"}
    numbers = [format.STATS[stat][0] for stat in _BOX]
    st.session_state[_TABLES] = [_table_key(view, name) for name in sides.values()]
    for team_id, name in sides.items():
        lines = [line for line in view.box_score if line.team_id == team_id]
        if not lines:
            continue
        st.markdown(f"**{name}**")
        key = _table_key(view, name)
        frame = _box_frame(lines)
        frame[["Plays", *numbers]] = frame[["Plays", *numbers]].astype(float)
        # Neither says anything where it is empty all the way down.
        frame = frame.drop(columns=[one for one in ("Two cases", "Flagged") if not any(frame[one])])
        st.dataframe(
            frame.style.format(
                {
                    "Plays": lambda value: "" if pd.isna(value) else format.percent(value),
                    **dict.fromkeys(numbers, lambda value: "" if pd.isna(value) else format.average(value)),
                }
            ),
            hide_index=True, key=key, on_select=lambda key=key, lines=lines: _follow_cell(key, lines),
            selection_mode="single-cell", height="content", placeholder="",
        )  # fmt: skip
    player_chart(view)


def _shown_player(view: GameView) -> PlayerLine:
    """The player the address names, or the one with the most minutes."""
    asked = address.read(address.PLAYER)
    return next((line for line in view.box_score if str(line.player_id) == asked), view.box_score[0])


def player_chart(view: GameView) -> None:
    """How one statistic of one player is spread over the simulated games, and what the pricer stored of
    it."""
    line = _shown_player(view)
    names = {one.player_id: one.player for one in view.box_score}
    charted = [stat for stat in _CHARTED if stat in line.stats]
    charted += [stat for stat in _REACHED if stat in line.stats and stat in line.bets]
    asked = address.read(address.STAT)
    stat = asked if asked in charted else charted[0]
    st.session_state["picked_player"], st.session_state["picked_stat"] = line.player_id, stat
    with st.container(border=True):
        left, right = st.columns([1, 3], vertical_alignment="bottom")
        left.selectbox(
            "Player",
            list(names),
            format_func=names.__getitem__,
            key="picked_player",
            on_change=_follow_player,
        )
        right.pills(
            "Statistic", charted, format_func=lambda one: format.STATS[one][0], key="picked_stat",
            required=True, on_change=_follow_stat,
        )  # fmt: skip
        summary = line.stats[stat]
        cases = _split(_shown_folder(view), line.player_id, stat) if summary.is_bimodal else []
        priced = line.bets.get(stat, [])
        main = [bet for bet in priced if bet.collect_group == "props_standard"]
        if stat in _REACHED:
            st.markdown(
                f"{line.player} has a {format.stat(stat).lower()} in **{format.percent(summary.mean)}** of "
                "the simulated games he plays in."
            )
        else:
            chart, figures = st.columns([5, 2], vertical_alignment="center")
            with chart:
                _distribution(view, line, stat, summary, main)
            with figures:
                _figures(line, summary)
            if summary.is_bimodal:
                # In a container of its own, what is open below it stays open when its chart is switched on.
                with st.container():
                    two_cases(view, stat, cases, main[0].line if main else None)
        _priced(line, stat, main, [bet for bet in priced if bet not in main])
        why_it_moved(view, line)


def _names(view: GameView) -> dict[int, str]:
    """Everyone on either roster or in the box score, by ID."""
    names = {one.player_id: one.player for one in view.availability.players if one.player_id is not None}
    return {**names, **{one.player_id: one.player for one in view.box_score}}


def two_cases(
    view: GameView, stat: str, cases: Sequence[sim_charts.TwoCases], prop_line: float | None
) -> None:
    """What a projection comes to with and without each teammate it turns on."""
    if not cases:
        st.caption("This projection has two cases: it moves with whether a teammate plays.")
        return
    names = _names(view)
    shown = [(names.get(one.teammate_id, f"player {one.teammate_id}"), one) for one in cases[:_TEAMMATES]]
    st.markdown(
        f"**Two cases.** This projection depends {'most ' if len(shown) > 1 else ''}on **{shown[0][0]}**"
        + (f", then on {' and '.join(name for name, _ in shown[1:])}" if len(shown) > 1 else "")
        + "."
    )
    _table(
        [
            {
                "Case": f"If {name} {'plays' if plays else 'sits'}",
                "Chance": format.percent(one.p_plays if plays else 1 - one.p_plays),
                "Minutes": format.average(float(minutes.mean())),
                **({} if stat == "minutes" else {format.stat(stat): format.average(float(values.mean()))}),
            }
            for name, one in shown
            for plays, minutes, values in (
                (True, one.minutes_with, one.with_him),
                (False, one.minutes_without, one.without_him),
            )
        ]
    )
    name, first = shown[0]
    if st.toggle("Chart the two cases", key="two_cases"):
        for column, said, chart in zip(
            st.columns(2),
            (f"If {name} plays", f"If {name} sits"),
            sim_charts.two_case_charts(first, stat, prop_line),
            strict=True,
        ):
            column.markdown(f"**{said}**")
            column.altair_chart(chart)


def why_it_moved(view: GameView, line: PlayerLine) -> None:
    """What the run wrote of what moved a player's minutes and his team's scoring."""
    if view.run is None:
        return
    header = view.header
    with st.expander("Why this projection moved"):
        folder = _shown_folder(view)
        found = _adjustments(folder)
        if found is None:
            st.caption(
                "This run's files have been dropped, and this went with them."
                if _is_gone(folder)
                else "This run was made before runs kept what moved them. The next one will have it."
            )
            return
        names = _names(view)
        teams = {header.away_team_id: header.away, header.home_team_id: header.home}
        left, right = st.columns(2)
        with left:
            _steps_table(
                f"{line.player}'s minutes", "Minutes", adjustments.minutes_rows(found, line.player_id, names)
            )
        with right:
            _steps_table(
                f"{teams.get(line.team_id or 0, 'The team')}'s scoring",
                "Points per 100",
                adjustments.scoring_rows(found, line.team_id, teams),
            )
            _steps_table("Pace", "Possessions", adjustments.pace_rows(found, header.home, header.away))
        for said in adjustments.also_said(found, names):
            st.caption(said)


def _steps_table(title: str, unit: str, rows: adjustments.Rows) -> None:
    if rows:
        _table([{title: what, unit: figure} for what, figure in rows])


def _shown_folder(view: GameView) -> str | None:
    return None if view.run is None else _folder(view.run)


def _is_gone(folder: str | None) -> bool:
    return folder is None or not Path(folder).is_dir()


def rotation(view: GameView) -> None:
    """Who is on the floor through the game, by team."""
    if view.run is None:
        return
    with st.expander("Rotation"):
        folder = _shown_folder(view)
        shares = _on_floor(folder)
        if shares is None:
            st.caption(
                "This run's simulated games have been dropped, so there is no rotation to draw."
                if _is_gone(folder)
                else "This run played no game minute by minute, so it has no rotation to draw."
            )
            return
        header, names = view.header, _names(view)
        for column, team, name in zip(st.columns(2), (1, 0), (header.away, header.home), strict=True):
            chart = sim_charts.rotation_chart(shares, team, names)
            column.markdown(f"**{name}**")
            if chart is None:
                column.caption("Nobody of this team is in the file.")
            else:
                column.altair_chart(chart)
        st.caption(
            "The stronger the blue, the more of the simulated games a player is on the floor in at that "
            f"minute. Each team's {sim_charts.ROTATION_PLAYERS} players with the most minutes, over every "
            "game, those he sits out too. Overtime isn't drawn."
        )


def _distribution(
    view: GameView, line: PlayerLine, stat: str, summary: StatSummary, main: Sequence[PricedBet]
) -> None:
    prop_line = main[0].line if main else None
    best = bets.worth_most(main)
    folder = _shown_folder(view)
    values = _player_games(folder, line.player_id, stat)
    if values is not None:
        st.altair_chart(
            sim_charts.player_histogram_chart(
                values, stat, prop_line, None if best is None else best.best_line
            )
        )
        return
    st.caption(
        "This run's simulated games have been dropped. These are the percentiles that were kept."
        if _is_gone(folder)
        else "The run's files have nothing on this player."
    )
    chart = sim_charts.quantile_chart(summary, stat, prop_line)
    if chart is not None:
        st.altair_chart(chart)


def _figures(line: PlayerLine, summary: StatSummary) -> None:
    """The stored figures. None of them is worked out from the chart."""
    said = {
        "Average": format.average(summary.mean),
        "Median": format.average(summary.p50),
        "Middle 50%": f"{format.average(summary.p25)} to {format.average(summary.p75)}",
        "Middle 80%": f"{format.average(summary.p10)} to {format.average(summary.p90)}",
        "Standard deviation": format.average(summary.sd),
        "Plays": format.percent(line.p_plays),
    }
    _table([{line.player: name, "": figure} for name, figure in said.items()])


def _priced(line: PlayerLine, stat: str, main: Sequence[PricedBet], others: Sequence[PricedBet]) -> None:
    if main:
        st.caption(f"Priced against the odds of {format.day_and_clock(main[0].snapshot_at)} ET.")
        bets_table(main)
    else:
        st.caption(f"No book's line on {line.player}'s {format.stat(stat).lower()} has been priced.")
    if others:
        with st.expander(f"Other lines ({len(others)})"):
            bets_table(others)


def render() -> None:
    day, now = chrome.picked_day(), data.now()
    game_id, run_id = address.read(address.GAME), address.read(address.RUN)
    page = chrome.ask(queries.game_page, day, game_id, run_id)
    if page is None:
        st.title("Game")
        return
    left, middle, right = st.columns([3, 4, 1], vertical_alignment="bottom")
    with left:
        game_picker(page)
    view = page.view
    if view is None:
        st.title("Game")
        if game_id is not None:
            st.info(f"There is no game {game_id}.", icon=":material/search_off:")
        else:
            st.info(f"No games are on the schedule for {format.long_day(day)}.", icon=":material/event_busy:")
        return
    with middle:
        run_picker(view)
    with right:
        run_again(view, now)
    request = view.header.last_request
    if request is not None and request.status in _OPEN:
        _watch(day, view.header.game_id, run_id, (request.status, len(view.runs)))
    elif request is not None:
        st.caption(_request_said(request))
    header_lines(view.header)
    if view.header.game_date != day:
        st.info(
            f"This game is on {format.long_day(view.header.game_date)}, and the day picked is "
            f"{format.long_day(day)}.",
            icon=":material/event:",
        )
    run_state(view, now)
    if view.run is not None:
        run_details(view.run)
    game_markets(view)
    box_score(view)
    rotation(view)
    base = what_if.base_run(view)
    if (
        base is not None
        and view.header.tip_at is not None
        and view.header.status == "scheduled"
        and not has_tipped(view.header.tip_at, view.header.status, now)
    ):
        what_if.section(view, base, run_name(base, view.header), now)
    odds_through_the_day(view)
    availability(view, now)


if __name__ == "__main__":
    render()
