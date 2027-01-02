"""Scheduler step J6: a game day with an hour without a network, through the real fetch and react lanes.

Cron's part is played by a loop that starts each lane once a minute, with saved responses in place of
the sources and a stand-in for Pushover and healthchecks.io. From 4:00 PM to 5:05 PM nothing answers:
not the sources, not Pushover, not healthchecks.io. The afternoon's labeled game lines fall in that hour
and are missed.

What it shows is the design's rule that an hour without a network sends one alert. The phone hears
nothing while it lasts, because nothing can be sent, and one message once it is over. The missed
snapshots, the failing job and the hosts are kept for the morning message. All the while the game-day
signal stops reaching healthchecks.io, which is what brings the outside alert within 20 minutes.
"""

import itertools
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from swish.cli import app
from swish.collectors import cli as collectors_cli
from swish.collectors.fetcher import Answer, NoAnswerError, Request
from swish.common import Environment, Runtime
from swish.common.checkout import Checkout
from swish.common.settings import load_settings
from swish.db import visit
from swish.scheduler import alerts, health, lanes, queries
from swish.scheduler import cli as scheduler_cli
from tests.collectors.helpers import SavedResponses, eastern, two_games_a_day
from tests.helpers import FAKE_KEY, REPO_ROOT, FakeClock, repo_paths
from tests.scheduler.helpers import PULSE_URL, FakeWeb, with_keys

FRIDAY = date(2026, 11, 13)
MINUTE = timedelta(minutes=1)
START = eastern(13, 8, 55)
DOWN_FROM, DOWN_UNTIL = eastern(13, 16, 0), eastern(13, 17, 5)


class Network(SavedResponses):
    """Saved responses that stop coming while the network is down."""

    down = False

    def get(self, request: Request, timeout: float) -> Answer:
        if self.down:
            self.requests.append(request)
            raise NoAnswerError(f"{request.host} gave no answer")
        return super().get(request, timeout)


@pytest.fixture
def live(home: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Runtime, Network, FakeWeb, FakeClock]:
    """The live environment on Friday 13 November at 6:05 AM Eastern, with two games at 7 PM, every
    key in place and the morning's daily run done."""
    paths = repo_paths(home, Environment.LIVE)
    paths.settings_file.parent.mkdir(parents=True, exist_ok=True)
    paths.settings_file.write_text(f'[odds_api]\nkey = "{FAKE_KEY}"\n')
    paths.settings_file.chmod(0o600)
    checkout = Checkout(root=REPO_ROOT, kind="live copy", commit="0123abc", changes=())
    runtime = with_keys(Runtime(paths=paths, checkout=checkout, settings=load_settings(paths)))

    network, web, clock = Network(), FakeWeb(), FakeClock(eastern(13, 6, 5))
    network.schedule = two_games_a_day()
    network.odds.clock = clock
    monkeypatch.setattr(collectors_cli, "new_transport", lambda: network)
    monkeypatch.setattr(collectors_cli, "new_clock", lambda: clock)
    monkeypatch.setattr(scheduler_cli, "new_clock", lambda: clock)
    monkeypatch.setattr(scheduler_cli, "web", lambda: web)
    for command in (["db", "migrate"], ["collect", "daily"]):
        result = CliRunner().invoke(app, command, obj=runtime)
        assert result.exit_code == 0, result.output
    return runtime, network, web, clock


@pytest.mark.slow
def test_an_hour_without_a_network_sends_one_alert_once_it_is_over(
    live: tuple[Runtime, Network, FakeWeb, FakeClock],
) -> None:
    runtime, network, web, clock = live
    paths = runtime.paths
    signals: list[datetime] = []
    told: dict[datetime, str] = {}

    minute = START
    while minute <= eastern(13, 18, 30):
        network.down = web.down = DOWN_FROM <= minute < DOWN_UNTIL
        # Cron starts the lanes on the minute, and the programs are up a second or two later.
        clock.time = minute + timedelta(seconds=2)
        before = len(web.gets), len(web.messages)
        assert lanes.run_lane(runtime, clock, "fetch").state == "worked"
        # The morning's hours are the fetch lane's alone here. The react lane, with the watch job, runs
        # for the morning message and then from the afternoon on.
        if minute == START or minute >= eastern(13, 15, 30):
            assert lanes.run_lane(runtime, clock, "react").state == "worked"
        if not web.down and len(web.gets) > before[0]:
            signals.append(minute)
        for title, _ in web.messages[before[1] :]:
            if not web.down:
                told[minute] = title
        minute += MINUTE

    # The morning message went at the first start. After it, the phone got one message all day: a
    # few minutes after the network was back, once the wait after the last try that failed had passed.
    (first, morning), (at, title) = sorted(told.items())
    assert (first, morning) == (START, "swish: Fri Nov 13")
    assert title == "swish: sources unreachable" and DOWN_UNTIL < at <= DOWN_UNTIL + 5 * MINUTE
    said = dict(web.messages)["swish: sources unreachable"]
    assert (
        said.startswith("No source answered from 4:0") and "PM, so the pulls due then were not made." in said
    )

    # Pushover was tried while the network was down, a few times and not every minute, and those
    # tries are written down as not delivered.
    tries = [form["title"] for url, form, _ in web.posts if "pushover" in url]
    assert tries.count("swish: sources unreachable") in (2, 3, 4)

    book = alerts.read(paths)
    by_family: dict[str, list[alerts.Alert]] = {}
    for alert in book.alerts:
        by_family.setdefault(alert.family, []).append(alert)
    # The time without a network is one alert. It opened once two hosts had failed, it went to the
    # phone once, and it closed when the phone had been told.
    (outage,) = by_family["sources_unreachable"]
    assert (outage.level, outage.send_count, outage.open) == ("now", 1, False)
    assert DOWN_FROM < outage.opened_at <= DOWN_FROM + 20 * MINUTE
    # The afternoon's labeled game lines, due at 5:00 PM and good for five minutes, were missed. The
    # alert is open, at the level that waits for the morning message, and was never sent on its own.
    # The props of that snapshot are good for fifteen minutes and were bought when the network was back.
    (missed,) = by_family["snapshot_missed"]
    assert (missed.level, missed.send_count, missed.open) == ("morning", 0, True)
    assert missed.message.startswith("The labeled odds snapshot due at 5:00 PM was missed.")
    # The timed pulls and the game-day signal failed all the while. Each was one alert of its own, kept from
    # the phone.
    failing = {alert.key: (alert.level, alert.send_count, alert.open) for alert in by_family["job_failing"]}
    assert failing == {
        "job_failing/timed_pulls": ("morning", 0, False),
        "job_failing/pulse": ("morning", 0, False),
    }
    assert len(by_family["job_failing"]) == 2
    # Nothing else reached the top level.
    others = [
        alert for family, found in by_family.items() if family != "sources_unreachable" for alert in found
    ]
    assert all(alert.level != "now" for alert in others)

    # The game-day signal reached healthchecks.io every five minutes from 9:00 AM, stopped for the
    # hour, and started again when the network was back. The gap is what brings the outside alert.
    assert signals[0] == eastern(13, 9, 0)
    gaps = [
        (earlier, later) for earlier, later in itertools.pairwise(signals) if later - earlier > 5 * MINUTE
    ]
    assert gaps == [(eastern(13, 15, 55), eastern(13, 17, 5))]
    assert set(web.gets) == {PULSE_URL}

    # The database has the alerts too, loaded by the watch job.
    with visit(paths) as db:
        rows = db.execute(queries.ALERTS).fetchall()
    assert len(rows) == len(book.alerts)

    # The next morning's health summary counts what the day cost, by source. The loop stops at 6:30 PM,
    # so the pulls due from then to the 7:00 PM tips are missed too: the lineups file's polls each minute
    # to 10 minutes before the tips, and the pre-tip and closing odds. The 4:30 PM transaction log fell
    # in the hour without a network. The lineups file's host was last given up on at 5:04:52 PM, after the
    # odds call had used up its tries, so it was left alone for the 6:00 PM poll too.
    lost = health.pulls(runtime, FRIDAY + timedelta(days=1), eastern(14, 6, 30))
    assert lost.status == "warn" and lost.message is not None
    assert lost.message.startswith(
        "Of yesterday's 331 pulls, 62 were missed and 0 failed (nba_lineups 47, nba_officials 1, "
        "nba_transactions 1, "
    )
    assert lost.value["by_source"]["odds_api"] == {"done": 36, "missed": 13}
