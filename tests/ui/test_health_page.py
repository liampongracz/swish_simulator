"""The app and its Health page, run as the browser would run them: with nothing stored, with something in
every block, with the laptop asleep, and with the database busy."""

from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from swish.common import LANES, Environment, Runtime, StartupError
from swish.db import refresh_working_copy, visit
from swish.scheduler import job_runs, run_log
from swish.ui import chrome, data
from tests.helpers import repo_paths, seeded_database
from tests.ui.helpers import (
    DAY,
    MINUTE,
    NOW,
    ago,
    beat,
    busy_evening,
    open_app,
    open_problem,
    quiet_evening,
    rows,
    runtime_of,
    shown,
    words,
)
from tests.ui.test_data import busy

BLOCKS = [
    "Summary", "Open alerts", "Lanes and jobs", "Run queue", "Held games", "Names to match",
    "Pulls and credits", "Waits for the database",
]  # fmt: skip


def light(app: AppTest) -> str:
    """The health light, as the sidebar has it."""
    [badge] = [one.value for one in app.sidebar.markdown if "-badge[" in one.value]
    return str(badge)


def test_a_database_with_nothing_in_it_gives_a_page_that_says_so(home: Path) -> None:
    paths = seeded_database(home)
    beat(paths, NOW)
    app = shown(open_app("health"))
    assert words(app.title) == ["Health"] and words(app.subheader) == BLOCKS
    said = " ".join(words(app.caption))
    for empty in (
        "No health summary has been made yet.", "Nothing is open.",
        "No job has run on Wednesday, November 19.",
        "Nothing waits, and no run was asked for", "No game is held.", "Every name has a player.",
        "No odds response has said how many credits are left.", "No pull was planned",
        "Nobody waited a second for it",
    ):  # fmt: skip
        assert empty in said
    assert "green" in light(app) and words(app.warning) == []


def test_every_block_shows_what_is_stored(home: Path) -> None:
    busy_evening(home)
    app = shown(open_app("health"))
    assert words(app.subheader) == BLOCKS

    assert [(row["Item"], row["Status"], row["Says"]) for row in rows(app.table, "Item")] == [
        ("names", "warn", "3 names wait for a match."),
        ("lanes", "ok", ""),
        ("pulls", "ok", ""),
    ]
    assert "The backup is 3 days old. Plug in the drive." in words(app.main.markdown)
    assert [(row["Lane"], row["Status"], row["Running"]) for row in rows(app.table, "Found")] == [
        (LANES[0], "alive", ""),
        (LANES[1], "alive", ""),
        (LANES[2], "alive", "run projections, 60 s"),
        (LANES[3], "paused", ""),
    ]
    # The job that went wrong comes first, and yesterday's trouble is not today's.
    jobs = [(row["Job"], row["Runs"], row["Went wrong"], row["Longest"]) for row in rows(app.table, "Job")]
    assert jobs == [
        ("archive audit", 1, 1, "3 min"),
        ("run projections", 1, 0, "60 s"),
        ("price odds", 2, 0, "90 s"),
    ]
    assert len(app.dataframe[0].value) == 4
    assert "1 waiting, 1 replaced, 1 failed, 1 done." in words(app.caption)
    assert [(row["Because"], row["Status"], row["Says"]) for row in rows(app.table, "Because")] == [
        ("injury report", "waiting", ""),
        ("lineups", "replaced", "A newer request, for injury report, took its place."),
        ("manual", "failed", "Its features couldn't be built."),
    ]
    assert [one.label for one in app.expander] == [
        "Every run (4)", "DEN at HOU, 2025-11-18: held at box score test",
    ]  # fmt: skip
    assert '"box":110' in app.json[0].value.replace(" ", "")
    assert [row["Nearest player"] for row in rows(app.table, "Printed")] == [
        "Nic Claxton (1629651)", "Nic Claxton (1629651)", "nobody near it",
    ]  # fmt: skip
    # One line for a name two sources print, and one to be finished by hand.
    assert app.code[0].value == 'all,Nicolas Claxton,1629651\nall,"Somebody, Jr.",'
    assert (app.metric[0].label, app.metric[0].value) == ("Odds API credits left", "81,234")
    pulls = {row["Source"]: row for row in rows(app.table, "Credits used")}
    assert (pulls["odds api"]["Done"], pulls["odds api"]["Failed"]) == (2, 1)
    assert (pulls["odds api"]["Credits used"], pulls["odds api"]["Last error"]) == (
        12,
        "The host answered 503.",
    )
    assert "The longest was 2.4 s, by `swish pricer update`" in " ".join(words(app.markdown))
    assert "orange" in light(app)


def test_a_seed_line_the_page_gives_matches_the_name_it_was_made_for() -> None:
    """The line goes into a seed file by hand, so it has to be read back as the name and the player."""
    from swish.parsers.names import MANUAL, PlayerNames
    from swish.ui.views.health import seed_line

    [source, name, player_id] = seed_line("Nicolas Claxton", 1629651).split(",")
    names = PlayerNames.of([(1629651, "Nic Claxton")], [(source, name, int(player_id))])
    assert names.fits("odds_api", "Nicolas Claxton", {1629651}) == (MANUAL, [1629651])


@pytest.mark.parametrize("ever", [True, False])
def test_the_page_says_the_system_is_asleep_once_no_lane_starts(home: Path, ever: bool) -> None:
    paths = quiet_evening(home)
    if ever:
        beat(paths, ago(190))
    else:
        for lane in LANES:
            paths.lane_heartbeat_file(lane).unlink()
    app = shown(open_app("health"))
    [banner] = words(app.warning)
    assert "The system is asleep." in banner and "the last state it stored" in banner
    when = (
        "No lane has started since Wed Nov 19, 3:30 PM ET, 3.2 h ago." if ever else "No lane has ever started"
    )
    assert when in banner
    assert "red" in light(app) and "No lane is being started." in words(app.sidebar.caption)
    assert {row["Status"] for row in rows(app.table, "Found")} == {"not being started"}


def test_a_busy_database_leaves_the_last_answer_on_the_page_with_its_time(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = busy_evening(home)
    app = shown(open_app("health"))
    assert words(app.warning) == []
    st.cache_data.clear()  # What Streamlit does once the 30 seconds are over.
    monkeypatch.setattr(data, "now", lambda: NOW + 2 * MINUTE)
    with busy(paths, monkeypatch):
        shown(app)
        assert words(app.warning) == ["Database busy. Showing data from 6:40:12 PM ET."]
        assert [row["Item"] for row in rows(app.table, "Item")] == ["names", "lanes", "pulls"]
        # A tab opened now has it too.
        assert words(shown(open_app("health")).warning) == words(app.warning)


def test_a_busy_database_nothing_was_read_from_leaves_what_the_files_say(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = busy_evening(home)
    with busy(paths, monkeypatch):
        app = shown(open_app("health"))
    [said] = words(app.warning)
    assert "The database is busy, held by" in said
    assert words(app.subheader) == [
        "Open alerts", "Lanes and jobs", "Pulls and credits", "Waits for the database",
    ]  # fmt: skip
    assert app.metric[0].value == "81,234" and "orange" in light(app)
    # The alerts file is what the database's copy is made from, so the page can still say what is open.
    assert "The backup is 3 days old. Plug in the drive." in words(app.main.markdown)
    assert any(one.startswith("Open since Wed Nov 19, 7:00 AM ET.") for one in words(app.caption))


def test_with_no_database_an_alerts_file_that_cant_be_read_is_not_taken_for_an_empty_one(home: Path) -> None:
    paths = quiet_evening(home)
    paths.alerts_file.parent.mkdir(parents=True, exist_ok=True)
    paths.alerts_file.write_text("{half")
    paths.database_file.unlink()
    said = words(shown(open_app("health")).main.caption)
    assert "The alerts file can't be read." in said and "Nothing is open." not in said


def test_a_run_a_crash_left_as_running_gives_way_to_the_one_running_now(home: Path) -> None:
    paths = busy_evening(home)
    left = run_log.start(
        paths, job_name="price_odds", lane=LANES[2], target=None, due_at=ago(300), attempt=1,
        trigger="schedule", started_at=ago(300), code_commit="abc1234def",
    )  # fmt: skip
    job_runs.load(paths)
    assert left is not None
    found = {row["Lane"]: row["Running"] for row in rows(shown(open_app("health")).table, "Found")}
    assert found[LANES[2]] == "run projections, 60 s"


def test_a_home_with_no_database_says_how_to_make_one(home: Path) -> None:
    paths = repo_paths(home)
    app = shown(open_app("health"))
    [said] = words(app.info)
    assert "Run `swish db migrate` to make it." in said and not paths.database_file.exists()


def test_the_day_in_the_address_is_the_day_shown(home: Path) -> None:
    """The browser is what writes a picked day into the address, so that half was tried by hand."""
    busy_evening(home)
    app = open_app("health")
    app.query_params["date"] = str(DAY - timedelta(days=1))
    shown(app)
    assert app.date_input[0].value == DAY - timedelta(days=1)
    assert [(row["Job"], row["Says"]) for row in rows(app.table, "Job")] == [
        ("price odds", "Yesterday's trouble.")
    ]
    # What is open or waits is always as it is now.
    assert "The backup is 3 days old. Plug in the drive." in words(app.main.markdown)
    app.date_input[0].set_value(DAY)
    shown(app)
    assert len(rows(app.table, "Job")) == 3


def test_a_page_left_open_on_today_moves_on_at_midnight(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    quiet_evening(home)
    app, other = shown(open_app("health")), open_app("health")
    other.query_params["date"] = "2025-11-10"
    shown(other)
    monkeypatch.setattr(data, "now", lambda: NOW + timedelta(hours=8))
    assert shown(app).date_input[0].value == DAY + timedelta(days=1)
    assert shown(other).date_input[0].value == date(2025, 11, 10)


def test_an_alert_on_the_phone_turns_the_light_red(home: Path) -> None:
    paths = quiet_evening(home)
    assert "green" in light(shown(open_app("health")))
    open_problem(paths, "disk/full", "now", "The disk is full. Run `swish tidy`.")
    app = shown(open_app("health"))
    assert "red" in light(app) and "The disk is full. Run `swish tidy`." in words(app.sidebar.caption)


@pytest.mark.parametrize(
    ("which", "environment", "command"),
    [("held", Environment.LIVE, "swish live ui"), ("moved", Environment.LIVE, "swish live ui"),
     ("moved", Environment.TEST, "swish ui")],
)  # fmt: skip
def test_a_deploy_stops_the_pages_until_the_app_is_started_again(
    home: Path, monkeypatch: pytest.MonkeyPatch, which: str, environment: Environment, command: str
) -> None:
    """A deploy doesn't wait for the app, so the app must not ask a database made for other code."""
    paths = quiet_evening(home)
    runtime = replace(runtime_of(paths), paths=replace(paths, environment=environment))
    monkeypatch.setattr(data, "runtime", lambda: runtime)
    if which == "held":
        monkeypatch.setattr(chrome, "held", lambda paths: True)
    else:
        monkeypatch.setattr(data, "moved", lambda runtime: True)
    app = shown(open_app("health"))
    [said] = words(app.warning)
    assert f"stop `{command}` and start it again" in said.replace("Stop", "stop")
    assert words(app.title) == [] and len(app.date_input) == 0


def test_a_program_that_may_not_start_says_why_on_the_page(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refused() -> Runtime:
        raise StartupError("The live copy has uncommitted changes.")

    monkeypatch.setattr(data, "runtime", refused)
    app = shown(open_app("health"))
    assert words(app.error) == ["The app can't start. The live copy has uncommitted changes."]
    assert words(app.title) == []


def test_the_page_writes_nothing(home: Path) -> None:
    paths = busy_evening(home)
    refresh_working_copy(paths)
    with visit(paths) as db:
        before = db.execute("SELECT table_name, estimated_size FROM duckdb_tables() ORDER BY ALL").fetchall()
    files = {one for one in paths.data.rglob("*") if one.is_file()}
    shown(open_app("health"))
    with visit(paths) as db:
        after = db.execute("SELECT table_name, estimated_size FROM duckdb_tables() ORDER BY ALL").fetchall()
    assert before == after and {one for one in paths.data.rglob("*") if one.is_file()} == files
