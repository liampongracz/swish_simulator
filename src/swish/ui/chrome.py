"""What every page has around it: the address, the day, the health light and the asleep banner, and how a
page asks for its data and says when the data is old.

The date being viewed is part of the address, as ``?date=2026-12-21``, so a page can be bookmarked and
survives a refresh. Today's address has no date, and follows the day.
"""

from collections.abc import Callable
from datetime import date
from typing import Any

import streamlit as st

from swish.common import EASTERN, Environment, Runtime, StartupError, held
from swish.db import DatabaseBusyError, DatabaseError
from swish.ui import address, data, format
from swish.ui.disk import DiskHealth, read_disk_health

DAY = address.DAY
_TODAY = "today"
# The light and the banner look at the files again this often, so a page left open stays right.
_LOOK_SECONDS = 60


def _command(runtime: Runtime) -> str:
    """The command that started the app, which is the one to start it with again."""
    return "swish live ui" if runtime.environment is Environment.LIVE else "swish ui"


def started() -> Runtime:
    """The runtime of the app, or a page that says why the app can't run and nothing more.

    A deploy doesn't wait for the app, so the app looks out for one. While the live copy is being moved,
    and once it has been, the code in memory isn't the code the database is for.
    """
    try:
        runtime = data.runtime()
    except StartupError as error:
        st.error(f"The app can't start. {error}", icon=":material/error:")
        st.stop()
    if held(runtime.paths):
        st.warning(
            "A deploy is moving the live copy to a new commit. When it has finished, stop "
            f"`{_command(runtime)}` and start it again.",
            icon=":material/deployed_code_update:",
        )
        st.stop()
    if data.moved(runtime):
        st.warning(
            "The live copy has moved to a new commit since this app was started. Stop "
            f"`{_command(runtime)}` and start it again.",
            icon=":material/deployed_code_update:",
        )
        st.stop()
    return runtime


def today() -> date:
    """The day now, Eastern."""
    return data.now().astimezone(EASTERN).date()


def day_picker() -> None:
    """The date picker, tied to the address. A page left open on today moves on at midnight, and one
    left on another day stays there."""
    now = today()
    state = st.session_state
    was = state.get(_TODAY)
    if was is not None and was != now and state.get(DAY) == was:
        state[DAY] = now
    state[_TODAY] = now
    st.date_input(
        "Day", value=now, key=DAY, bind="query-params", format="YYYY-MM-DD", on_change=address.leave_game
    )


def picked_day() -> date:
    """The day the pages show."""
    found = st.session_state.get(DAY)
    return found if isinstance(found, date) else today()


def _look() -> DiskHealth:
    return read_disk_health(data.runtime().paths, data.now())


@st.fragment(run_every=_LOOK_SECONDS)
def health_light() -> None:
    """Green, amber or red, with the reasons under it."""
    light = _look().light
    said = {"green": "Healthy", "amber": "Something waits", "red": "Needs attention"}[light.color]
    st.badge(said, icon=":material/circle:", color=format.BADGE[light.color])  # type: ignore[arg-type]
    for reason in light.reasons:
        st.caption(reason)


@st.fragment(run_every=_LOOK_SECONDS)
def asleep_banner() -> None:
    """Said on every page while no lane is being started: what is shown is the last state stored."""
    health = _look()
    if not health.asleep:
        return
    last = health.last_start
    when = (
        "No lane has ever started here."
        if last is None
        else f"No lane has started since {format.day_and_clock(last)} ET, {format.ago(last, health.read_at)}."
    )
    st.warning(
        f"**The system is asleep.** {when} What is shown is the last state it stored.",
        icon=":material/bedtime:",
    )


def ask[T](query: Callable[..., T], *args: Any, history: bool = False) -> T | None:
    """A query's answer, with a word on the page when it isn't fresh. None when there is none to show,
    and then the page has already been told why."""
    paths = data.runtime().paths
    try:
        answer = (data.history_query if history else data.live_query)(paths, query, *args)
    except DatabaseBusyError as error:
        st.warning(
            f"The database is busy, held by {error.holder or 'a program that did not say what it is'}, and "
            "nothing was read before. Refresh the page in a moment.",
            icon=":material/hourglass:",
        )
        return None
    except DatabaseError as error:
        st.info(str(error), icon=":material/database_off:")
        return None
    if answer.busy:
        st.warning(
            f"Database busy. Showing data from {format.clock(answer.read_at, seconds=True)} ET.",
            icon=":material/hourglass:",
        )
    return answer.value


def room() -> None:
    """Take some of the empty space from around the page, which Streamlit leaves even on a wide one: the
    tables need the width."""
    st.html("<style>.stMainBlockContainer { padding: 3rem 2.5rem 4rem }</style>")


def sidebar() -> None:
    """The day, the health light, and which environment this is when it isn't the live one."""
    environment = data.runtime().environment
    with st.sidebar:
        day_picker()
        health_light()
        if environment is not Environment.LIVE:
            st.caption(f"This is the {environment.value} environment.")
