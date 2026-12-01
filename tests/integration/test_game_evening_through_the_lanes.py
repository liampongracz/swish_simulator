"""Scheduler step J4: a game day replayed minute by minute through the real fetch and react lanes.

Cron's part is played by a loop that starts each lane once a minute, with saved responses in place of
the network and a stand-in for The Odds API. The lanes, the jobs file and the collectors' commands are
the real ones, in the live environment, where odds are always fetched.

What it shows is the design's rule for the fetch lane: it never opens the database, so a timed pull
never waits for it. The database's lock is held from morning to night, as a long load in the bulk lane
would hold it, and every labeled odds snapshot is still fetched within a minute of its time.
"""

import fcntl
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from swish.cli import app
from swish.collectors import cli as collectors_cli
from swish.collectors import planner, plans
from swish.collectors import queries as collector_queries
from swish.collectors.sources import odds
from swish.common import Environment, Runtime
from swish.common.checkout import Checkout
from swish.common.settings import load_settings
from swish.db import visit
from swish.scheduler import cli as scheduler_cli
from swish.scheduler import lanes, run_log
from tests.collectors.helpers import SavedResponses, eastern, two_games_a_day
from tests.helpers import FAKE_KEY, REPO_ROOT, FakeClock, repo_paths

FRIDAY = date(2026, 11, 13)
MINUTE = timedelta(minutes=1)


@pytest.fixture
def live(home: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Runtime, SavedResponses, FakeClock]:
    """The live environment on Friday 13 November at 6:05 AM Eastern, with two games at 7 PM, a key
    for The Odds API and the morning's daily run done."""
    paths = repo_paths(home, Environment.LIVE)
    paths.settings_file.parent.mkdir(parents=True, exist_ok=True)
    paths.settings_file.write_text(f'[odds_api]\nkey = "{FAKE_KEY}"\n')
    paths.settings_file.chmod(0o600)
    checkout = Checkout(root=REPO_ROOT, kind="live copy", commit="0123abc", changes=())
    runtime = Runtime(paths=paths, checkout=checkout, settings=load_settings(paths))

    responses, clock = SavedResponses(), FakeClock(eastern(13, 6, 5))
    responses.schedule = two_games_a_day()
    responses.odds.clock = clock
    monkeypatch.setattr(collectors_cli, "new_transport", lambda: responses)
    monkeypatch.setattr(collectors_cli, "new_clock", lambda: clock)
    monkeypatch.setattr(scheduler_cli, "new_clock", lambda: clock)
    for command in (["db", "migrate"], ["collect", "daily"]):
        result = CliRunner().invoke(app, command, obj=runtime)
        assert result.exit_code == 0, result.output
    return runtime, responses, clock


@pytest.mark.slow
def test_every_labeled_snapshot_is_fetched_within_a_minute_while_the_database_is_held(
    live: tuple[Runtime, SavedResponses, FakeClock],
) -> None:
    runtime, transport, clock = live
    paths = runtime.paths
    with visit(paths) as db:
        before = dict(db.execute(collector_queries.COUNT_PULLS_BY_STATUS).fetchall())

    # A long load holds the database from now until after the last tip.
    with paths.database_lock_file.open("a") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        minute = eastern(13, 6, 6)
        while minute <= eastern(13, 19, 20):
            # Cron starts the lane on the minute, and the program is up a second or two later.
            clock.time = minute + timedelta(seconds=2)
            report = lanes.run_lane(runtime, clock, "fetch")
            assert report.state == "worked"
            minute += MINUTE
        fcntl.flock(held, fcntl.LOCK_UN)

    plan = plans.read_plan(paths, FRIDAY)
    assert plan is not None
    standings = planner.standings(paths, plan, runtime.settings.collectors.daily, clock.now())
    attempts = plans.read_attempts(paths, FRIDAY)
    labeled = [pull for pull in plan.pulls if pull.timed and pull.labeled]
    # The game lines at the morning and afternoon cutoffs and 15 minutes after each, when those runs are
    # priced, and the pre-tip and closing ones. One call fetches them for both games. And each game's
    # three sets of props.
    assert Counter(pull.endpoint for pull in labeled) == {"odds": 6, "event_odds": 6}
    for pull in labeled:
        assert standings[pull.key].status is planner.Status.DONE, pull.key
        (attempt,) = attempts[pull.pull_id]
        assert timedelta(0) <= attempt.at - pull.due_at < MINUTE, pull.key

    # Every timed pull of the day whose time has come was made: none was missed and none failed. A poll
    # of a page that hadn't changed since the last one saves no new file.
    timed = [pull for pull in plan.pulls if pull.timed and pull.due_at <= clock.now()]
    ended = Counter(standings[pull.key].status for pull in timed)
    assert set(ended) == {planner.Status.DONE, planner.Status.UNCHANGED}
    saved = ended[planner.Status.DONE]
    assert transport.odds.used == sum(odds.cost(pull) for pull in plan.pulls if pull.source == odds.SOURCE)

    # The run log has a line for each minute that saved something, and no failure.
    runs = [run for run in run_log.read(paths) if run.job_name == "timed_pulls"]
    assert runs and all(run.status == "success" and run.rows_written for run in runs)
    assert sum(run.rows_written or 0 for run in runs) == saved

    # The database heard nothing all day. One start of the react lane then brings it up to date.
    with visit(paths) as db:
        assert dict(db.execute(collector_queries.COUNT_PULLS_BY_STATUS).fetchall()) == before
    assert lanes.run_lane(runtime, clock, "react").state == "worked"
    with visit(paths) as db:
        after = dict(db.execute(collector_queries.COUNT_PULLS_BY_STATUS).fetchall())
    assert after["done"] == before["done"] + saved
    assert after["unchanged"] == ended[planner.Status.UNCHANGED]
