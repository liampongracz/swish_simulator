"""The Overrides page (build step U3): what the user knows and the model doesn't yet. An override is entered
and withdrawn here, and the page shows what the last ones changed.

The form is filled in from the address, so a link on the Game page opens it with the game and the player
already chosen. What was typed stays while the database is busy, and nothing is saved then.
"""

from collections.abc import Sequence
from datetime import date, datetime, timedelta
from typing import Any

import pandas as pd
import streamlit as st

from swish.common import EASTERN
from swish.db import DatabaseBusyError
from swish.db.run_queue import Request
from swish.overrides import (
    MAX_DATED_DAYS,
    MAX_MINUTES,
    MODEL_TYPES,
    OFF_THE_BENCH,
    STARTS,
    CoveredGame,
    InForceOverride,
    OverrideError,
    OverrideInput,
    OverrideWarning,
    check_entry,
    looked_at,
    save_override,
    warnings_before,
    withdraw_override,
)
from swish.ui import address, chrome, data, format, queries
from swish.ui.queries import EntryChoices, EntryGame, OverridesPage, PastOverride, Projected

_ONE_GAME, _DATED = "One game", "Until a date"
_AVAILABILITY, _CAP, _TARGET, _STARTER, _NOTE = (
    "availability", "minutes_cap", "minutes_target", "starter", "note",
)  # fmt: skip
TYPES = {
    _AVAILABILITY: "Availability", _CAP: "Minutes cap", _TARGET: "Minutes target", _STARTER: "Starter",
    _NOTE: "Note",
}  # fmt: skip
# Shown and switched off: nothing in the models reads it yet.
_LATER = ("Usage shift",)
_NOT_YET = "No model reads it yet, so an entry would change nothing."
PLACES = {STARTS: "Starts", OFF_THE_BENCH: "Comes off the bench"}
SOURCES = {
    "news_report": "News report", "team": "Team announcement", "own_read": "Own read", "other": "Other",
}  # fmt: skip
# How many overrides have to be scored before a score of them says anything.
SCORES_NEEDED = 30
# How many times the same kind of override has to be entered for one player or team to be listed.
REPEATS_FROM = 3
# What the scores can be read in: the overridden player's own figures, and the game's.
_SCORED_ON = {
    "minutes": "Minutes", "points": "Points", "rebounds": "Rebounds", "assists": "Assists",
    "margin": "Margin", "total": "Total",
}  # fmt: skip
# What the form's widgets are kept under, and what the page keeps beside them.
_SCOPE, _GAME, _UNTIL, _TYPE, _PLAYER, _TEAM = (
    "entry_scope", "entry_game", "entry_until", "entry_type", "entry_player", "entry_team",
)  # fmt: skip
_CHANCE, _MINUTES, _PLACE, _WORDS, _REASON, _SOURCE = (
    "entry_chance", "entry_minutes", "entry_place", "entry_words", "entry_reason", "entry_source",
)  # fmt: skip
_ASKED, _PROBLEM, _DONE = "entry_asked", "entry_problem", "entry_done"


def _why(reason: str, source: str) -> str:
    """The reason and the source, such as ``Warmed up with a limp (own read)``."""
    return f"{reason.rstrip('.')} ({SOURCES.get(source, source).lower()})"


def _until(expires_at: datetime) -> str:
    """The last day an override until a date covers. It ends at the midnight after."""
    last = (expires_at - timedelta(microseconds=1)).astimezone(EASTERN).date()
    return f"Until {last:%b %-d}"


# Saving and withdrawing.


def busy_said(error: DatabaseBusyError, nothing: str) -> str:
    """What a button says that found the database held by another program."""
    holder = error.holder or "another program"
    return f"The database is busy, held by {holder}. {nothing} Try again in a moment."


def _runs_said(requests: Sequence[Request], choices: EntryChoices) -> str:
    names = {game.game_id: game.game for game in choices.games}
    if not requests:
        return "No run was asked for."
    games = ", ".join(names.get(one.game_id, one.game_id) for one in requests)
    return f"A run was asked for of {games}. It starts within a minute."


def _entry() -> OverrideInput:
    """The entry the form holds now."""
    state = st.session_state
    kind = state[_TYPE] or _AVAILABILITY
    dated = state[_SCOPE] == _DATED
    until = state.get(_UNTIL)
    value: float | None = None
    if kind == _AVAILABILITY:
        chance = state.get(_CHANCE)
        value = None if chance is None else chance / 100
    elif kind in (_CAP, _TARGET):
        value = state.get(_MINUTES)
    elif kind == _STARTER:
        value = state.get(_PLACE)
    return OverrideInput(
        override_type=kind,
        reason=state.get(_REASON) or "",
        source=state.get(_SOURCE) or "",
        player_id=None if kind == _NOTE else state.get(_PLAYER),
        team_id=state.get(_TEAM) if kind == _NOTE else None,
        game_id=None if dated else state.get(_GAME),
        value=value,
        value_text=state.get(_WORDS) if kind == _NOTE else None,
        expires_at=format.eastern_day(until)[1] if dated and until else None,
    )


def _missing(entry: OverrideInput, dated: bool) -> str | None:
    """What is still to be chosen, in the form's own words. The rules say the rest."""
    if not dated and entry.game_id is None:
        return "Choose a game."
    if entry.player_id is None and entry.team_id is None:
        return "Choose a team." if entry.override_type == _NOTE else "Choose a player."
    return None


def _save(choices: EntryChoices) -> None:
    """Save what the form holds. It is stamped with the clock once the database is open."""
    state = st.session_state
    state[_DONE], state[_PROBLEM] = None, None
    entry = _entry()
    runtime = data.runtime()
    try:
        problem = _missing(entry, state[_SCOPE] == _DATED)
        if problem is not None:
            raise OverrideError(problem)
        check_entry(entry)
        saved = data.change(
            runtime.paths,
            lambda db: save_override(db, entry, data.now(), news_days=runtime.settings.jobs.runs.news_days),
        )
    except OverrideError as error:
        state[_PROBLEM] = str(error)
        return
    except DatabaseBusyError as error:
        state[_PROBLEM] = busy_said(error, "Nothing was saved, and what you typed is still here.")
        return
    runs = "" if entry.override_type == _NOTE else f" {_runs_said(saved.requests, choices)}"
    state[_DONE] = (f"Saved.{runs}", saved.warnings)
    # Ready for the next one of the same game.
    state[_CHANCE] = state[_MINUTES] = state[_PLACE] = state[_PLAYER] = None
    state[_WORDS] = state[_REASON] = ""


def _withdraw(override_id: int, name: str, choices: EntryChoices) -> None:
    state = st.session_state
    state[_DONE], state[_PROBLEM] = None, None
    runtime = data.runtime()
    try:
        done = data.change(
            runtime.paths,
            lambda db: withdraw_override(
                db, override_id, data.now(), news_days=runtime.settings.jobs.runs.news_days
            ),
        )
    except OverrideError as error:
        st.toast(str(error), icon=":material/block:")
        return
    except DatabaseBusyError as error:
        st.toast(busy_said(error, "Nothing was withdrawn."), icon=":material/hourglass:")
        return
    runs = f" {_runs_said(done.requests, choices)}" if done.override.override_type in MODEL_TYPES else ""
    st.toast(f"Withdrew the override of {name}.{runs}", icon=":material/check:")


# The form.


def _fill_in(choices: EntryChoices) -> None:
    """Start the form with what the address names, once for each link followed."""
    state = st.session_state
    asked = (address.read(address.GAME), address.read(address.PLAYER))
    if state.get(_ASKED) == asked and _SCOPE in state:
        return
    state[_ASKED] = asked
    game_id, player = asked
    games = {game.game_id for game in choices.games}
    state[_SCOPE], state[_TYPE], state[_SOURCE] = _ONE_GAME, _AVAILABILITY, "news_report"
    state[_GAME] = game_id if game_id in games else None
    found = next((one.player_id for one in choices.players if str(one.player_id) == player), None)
    state[_PLAYER] = found if game_id is None or game_id in games else None
    if game_id is not None and game_id not in games:
        state[_PROBLEM] = "That game has tipped or isn't coming, so nothing can be entered for it."


def _keep_to(key: str, options: Sequence[Any]) -> None:
    """Let go of a choice that is no longer offered, as when another game is picked."""
    if st.session_state.get(key) not in options:
        st.session_state[key] = None


def _game_name(game: EntryGame, today: date) -> str:
    return f"{game.game}, {format.moment(game.tip_at, today)}"


def _subject(kind: str, game: EntryGame | None, choices: EntryChoices) -> None:
    """The player, or the team for a note: of the game picked, or of the league for an entry until a
    date."""
    teams = choices.teams if game is None else {
        one: choices.teams.get(one, str(one)) for one in (game.away_team_id, game.home_team_id)
    }  # fmt: skip
    if kind == _NOTE:
        options = sorted(teams, key=teams.__getitem__)
        _keep_to(_TEAM, options)
        st.selectbox(
            "Team", options, format_func=teams.__getitem__, key=_TEAM, placeholder="Choose a team", index=None
        )
        return
    players = {one.player_id: f"{one.player} ({one.team})" for one in choices.players if one.team_id in teams}
    _keep_to(_PLAYER, list(players))
    st.selectbox(
        "Player", list(players), format_func=players.__getitem__, key=_PLAYER, index=None,
        placeholder="Type a name",
    )  # fmt: skip


def value_field(kind: str, chance: str = _CHANCE, minutes: str = _MINUTES, place: str = _PLACE) -> None:
    """The field for what an override of a type says, kept under the name given for its kind of value. The
    Game page asks for the changes of a what-if run with it too."""
    if kind == _AVAILABILITY:
        st.number_input(
            "Chance of playing, percent", 0, 100, value=None, step=5, key=chance,
            placeholder="0 is out, 100 plays",
        )  # fmt: skip
    elif kind == _STARTER:
        st.pills(
            "In the starting five", list(PLACES), format_func=PLACES.__getitem__, key=place,
            help="It stands until his team confirms its five, about 20 minutes before the tip. Whether he "
            "plays is the availability override's to say.",
        )  # fmt: skip
    elif kind == _NOTE:
        st.text_area("Note", key=_WORDS, placeholder="Shown with the game. The model doesn't read it.")
    else:
        st.number_input(
            "Most minutes he plays" if kind == _CAP else "Minutes he plays", 1.0, MAX_MINUTES, value=None,
            step=1.0, format="%g", key=minutes, placeholder=f"1 to {MAX_MINUTES:g}",
        )  # fmt: skip


def _warnings_now(page: OverridesPage, now: datetime) -> tuple[OverrideWarning, ...]:
    """What the entry would be saved with a warning of, while it is being filled in."""
    entry = _entry()
    try:
        check_entry(OverrideInput(**{**vars(entry), "reason": entry.reason or "-"}))
    except OverrideError:
        return ()
    choices = page.choices
    team_id = entry.team_id or next(
        (one.team_id for one in choices.players if one.player_id == entry.player_id), None
    )
    games = [
        CoveredGame(game.game_id, game.tip_at, game.home_team_id, game.away_team_id, game.game)
        for game in choices.games
        if team_id in (game.home_team_id, game.away_team_id)
        and (game.game_id == entry.game_id if entry.expires_at is None else game.tip_at <= entry.expires_at)
    ]
    if team_id is None or (entry.expires_at is None and not games):
        return ()
    near = looked_at(games, now, data.runtime().settings.jobs.runs.news_days)
    return warnings_before(
        entry, team_id, entry.expires_at or games[0].tip_at, now,
        [one.override for one in page.in_force],
        {game: page.standing.get(game.game_id, []) for game in near},
    )  # fmt: skip


def entry_form(page: OverridesPage, now: datetime) -> None:
    """The form. Only what the entry needs is asked for, and only the games still to come are offered."""
    choices, today = page.choices, chrome.today()
    _fill_in(choices)
    state = st.session_state
    st.subheader("Enter an override")
    with st.container(border=True):
        dated = (
            st.segmented_control(
                "For", (_ONE_GAME, _DATED), key=_SCOPE, required=True, label_visibility="collapsed"
            )
            == _DATED
        )
        games = {game.game_id: game for game in choices.games}
        game: EntryGame | None = None
        if dated:
            state.setdefault(_UNTIL, today + timedelta(days=7))
            st.date_input(
                "Until the end of", key=_UNTIL, min_value=today,
                max_value=today + timedelta(days=MAX_DATED_DAYS - 1),
                help=f"It covers every game of his until then, for {MAX_DATED_DAYS} days at most.",
            )  # fmt: skip
        else:
            _keep_to(_GAME, list(games))
            picked = st.selectbox(
                "Game", list(games), format_func=lambda one: _game_name(games[one], today), key=_GAME,
                index=None, placeholder="Choose a game still to come",
            )  # fmt: skip
            game = None if picked is None else games[picked]
        kind = st.pills("What", list(TYPES), format_func=TYPES.__getitem__, key=_TYPE, required=True)
        st.pills("Not yet", _LATER, disabled=True, help=_NOT_YET, key="entry_later")
        kind = kind or _AVAILABILITY
        _subject(kind, game, choices)
        value_field(kind)
        st.text_input("Reason", key=_REASON, placeholder="Warmed up with a limp", max_chars=300)
        st.pills("Source", list(SOURCES), format_func=SOURCES.__getitem__, key=_SOURCE, required=True)
        for warning in _warnings_now(page, now):
            st.warning(warning.message, icon=":material/info:")
        st.button(
            "Save", type="primary", icon=":material/check:", key="entry_save", on_click=_save, args=(choices,)
        )
        if state.get(_PROBLEM):
            st.error(state[_PROBLEM], icon=":material/error:")
        if state.get(_DONE):
            words, warnings = state[_DONE]
            st.success(words, icon=":material/check:")
            for warning in warnings:
                st.warning(warning.message, icon=":material/info:")


# What stands.


def _name(one: InForceOverride) -> str:
    return one.player_name or one.team or "nobody"


def _card(one: InForceOverride, choices: EntryChoices, today: date) -> None:
    override = one.override
    names = {game.game_id: game.game for game in choices.games}
    with st.container(border=True):
        left, right = st.columns([5, 1], vertical_alignment="center")
        team = f" ({one.team})" if one.player_name and one.team else ""
        words = format.override(override.override_type, override.value, override.value_text)
        left.markdown(
            f"**{_name(one)}**{team} · {TYPES.get(override.override_type, override.override_type)}: "
            f"**{words}**"
        )
        scope = _until(override.expires_at)
        if override.game_id is not None:
            scope = names.get(override.game_id, f"game {override.game_id}")
        elif one.games:
            scope += f", next {names.get(one.games[0].game_id, one.games[0].matchup)}"
        left.caption(
            f"{scope} · {_why(override.reason, override.source)} · "
            f"Entered {format.moment(override.entered_at, today)} · "
            f"Ends {format.moment(override.expires_at, today)}"
        )
        marks = [
            (one.caught_up_by_report, "Now in the report", "green", "The injury report says the same."),
            (one.is_overtaken, "Overtaken by the lineup", "orange", "The lineups file has changed since."),
            (not one.games, "No game ahead", "gray", "He has no game before it ends, so it does nothing."),
            (bool(one.games) and not one.is_applied, "Outranked", "orange",
             "Another entry for his next game stands in its place."),
        ]  # fmt: skip
        for shown, label, color, why in marks:
            if shown:
                left.badge(label, color=color, help=why)  # type: ignore[arg-type]
        right.button(
            "Withdraw", key=f"withdraw_{override.override_id}", on_click=_withdraw,
            args=(override.override_id, _name(one), choices), width="stretch",
        )  # fmt: skip


def in_force(page: OverridesPage, today: date) -> None:
    st.subheader("In force")
    if not page.in_force:
        st.caption("Nothing is entered for a game still to come.")
        return
    for one in page.in_force:
        _card(one, page.choices, today)


# What was entered before.


def _state(past: PastOverride, now: datetime, today: date) -> str:
    if past.withdrawn_at is not None:
        return f"Withdrawn {format.moment(past.withdrawn_at, today)}"
    return "In force" if past.expires_at > now else "Ended"


def _both(mine: float | None, other: float | None, write: Any) -> str:
    """A figure of the run with its overrides, and of the one without: ``24.0, was 32.7``."""
    if mine is None and other is None:
        return ""
    return f"{write(mine) or 'none'}, was {write(other) or 'none'}"


def _pair_said(past: PastOverride) -> dict[str, str]:
    columns: tuple[tuple[str, str, Any], ...] = (
        ("Plays", "p_plays", format.percent), ("Minutes", "minutes", format.average),
        ("Points", "points", format.average), ("Margin", "margin", format.margin),
        ("Total", "total", format.average),
    )  # fmt: skip
    pair = past.paired
    if pair is None:
        return {name: "" for name, *_ in columns}

    def of(side: Projected, field: str) -> float | None:
        found: float | None = getattr(side, field)
        return found

    return {
        name: _both(of(pair.with_overrides, field), of(pair.without, field), write)
        for name, field, write in columns
    }


def recent(page: OverridesPage, now: datetime, today: date) -> None:
    """The last overrides, each beside what the model had without it."""
    st.subheader("Recent overrides, with and without")
    if not page.recent:
        st.caption("No override has been entered yet.")
        return
    st.progress(
        min(page.scored / SCORES_NEEDED, 1.0),
        text=f"{page.scored:,} of the {SCORES_NEEDED} scored overrides it takes to say whether they help",
    )
    st.dataframe(
        [
            {
                "Entered": format.moment(past.entered_at, today),
                "Who": past.player or past.team or "",
                "For": past.game or _until(past.expires_at),
                "Override": format.override(past.override_type, past.value, past.value_text),
                "State": _state(past, now, today),
                **_pair_said(past),
                "Run": "" if past.paired is None
                else f"{past.paired.game}, {format.words(past.paired.cutoff_label)}",
                "Reason": _why(past.reason, past.source),
            }
            for past in page.recent
        ],
        hide_index=True, height="content" if len(page.recent) <= 12 else 460,
    )  # fmt: skip
    st.caption(
        "Each scored run with an override in it is made a second time without it. The first figure is the "
        "newest such run's, and the second is what the model had by itself. Minutes and points are his "
        "averages in the simulated games he plays in, and the margin is the home team's."
    )


# Whether they help.


def _scores_rows(page: OverridesPage, prefix: str, names: dict[str, str], stat: str) -> list[dict[str, str]]:
    """The scores of each type or source in one statistic, the most used first. One with fewer than
    ``SCORES_NEEDED`` scored overrides has its count and nothing more."""
    found = {(one.segment, one.metric): one for one in page.scores}
    rows = []
    for name, said in names.items():
        segment = f"{prefix}{name}|stat={stat}"
        scored, gain = found.get((segment, "scored")), found.get((segment, "gain"))
        if scored is None or gain is None:
            continue
        row = {
            "": said,
            "Scored": f"{scored.n:,}",
            "Closer with it": "",
            "Average gain": "",
            "Middle 90%": "",
        }
        if scored.n < SCORES_NEEDED:
            row["Closer with it"] = f"{SCORES_NEEDED - scored.n} more to say"
        else:
            won = found.get((segment, "win_rate"))
            row["Closer with it"] = "" if won is None else format.percent(won.value)
            row["Average gain"] = f"{gain.value:+.2f}"
            if gain.low is not None and gain.high is not None:
                row["Middle 90%"] = f"{gain.low:+.2f} to {gain.high:+.2f}"
        rows.append(row)
    return sorted(rows, key=lambda row: -int(row["Scored"].replace(",", "")))


def scores(page: OverridesPage) -> None:
    """How often a run was closer with the user's entries than without them, by type and by source."""
    st.subheader("Do they help?")
    if not page.scores:
        st.caption(
            "No override has been scored yet. Each is scored the morning after its game, by the run with it "
            "beside the same run without it."
        )
        return
    stat = st.segmented_control(
        "Scored on", list(_SCORED_ON), format_func=_SCORED_ON.__getitem__, default="minutes", required=True,
        key="scored_on",
    ) or "minutes"  # fmt: skip
    for column, (title, prefix, names) in zip(
        st.columns(2, gap="large"),
        (
            ("By type", "override_type=", {name: said for name, said in TYPES.items() if name != _NOTE}),
            ("By source", "override_source=", SOURCES),
        ),
        strict=True,
    ):
        with column:
            rows = _scores_rows(page, prefix, names, stat)
            if rows:
                st.table(pd.DataFrame(rows).rename(columns={"": title}), hide_index=True, border="horizontal")
            else:
                st.markdown(f"**{title}**")
                st.caption("None has been scored on this.")
    st.caption(
        "The gain is how much closer to what happened the run with the override was, in the statistic's own "
        "units, and the middle 90% is over resamples of the game dates. The share is of those that moved the "
        f"projection. A type or a source is scored once it has {SCORES_NEEDED} scored overrides."
    )


def repeated(page: OverridesPage) -> None:
    """What keeps being entered, which the model might learn to do by itself."""
    st.subheader("Entered again and again")
    if not page.repeats:
        st.caption(
            f"Nobody has had the same kind of override {REPEATS_FROM} times. One who has is listed here, as "
            "a candidate for a feature of the model."
        )
        return
    st.table(
        pd.DataFrame(
            {
                "Who": one.who + (f" ({one.team})" if one.team else ""),
                "Type": TYPES.get(one.override_type, one.override_type),
                "Times": f"{one.times:,}",
                "First": f"{one.first_at.astimezone(EASTERN):%b %-d, %Y}",
                "Last": f"{one.last_at.astimezone(EASTERN):%b %-d, %Y}",
                "The last one": format.override(one.override_type, one.value, one.value_text),
                "Reason": one.reason,
            }
            for one in page.repeats
        ),
        hide_index=True, border="horizontal",
    )  # fmt: skip
    st.caption(
        f"The same kind of override entered {REPEATS_FROM} times or more for one player or team. Those that "
        "were withdrawn or replaced aren't counted. Each is a candidate for a feature of the model."
    )


def render() -> None:
    now, today = data.next_minute(), chrome.today()
    st.title("Overrides")
    st.caption("What you know and the model doesn't yet. It counts only if it is entered before the tip.")
    page = chrome.ask(queries.overrides_page, now, REPEATS_FROM)
    if page is None:
        return
    left, right = st.columns([2, 3], gap="large")
    with left:
        entry_form(page, now)
    with right:
        in_force(page, today)
    recent(page, now, today)
    scores(page)
    repeated(page)


if __name__ == "__main__":
    render()
