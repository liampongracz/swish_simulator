"""Messages to the phone through Pushover, and the two signals to healthchecks.io."""

import itertools
import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from swish.common import Runtime
from swish.scheduler import awake, phone, pulse
from swish.scheduler.alerts import Message
from tests.scheduler.helpers import (
    API_KEY,
    APP_TOKEN,
    CHAIN,
    DAY,
    MORNING_URL,
    PULSE_URL,
    USER_KEY,
    FakeWeb,
    eastern,
    runtime_with,
    with_keys,
)

NOON = eastern(12, 0)
MINUTE = timedelta(minutes=1)
LAST_TIP = eastern(22, 40)
MESSAGE = Message("swish: disk low", "19 GB of disk is free.", (1,))


@pytest.fixture
def runtime(home: Path) -> Runtime:
    return with_keys(runtime_with(home, CHAIN))


def messages_written(runtime: Runtime) -> list[dict[str, object]]:
    file = runtime.paths.messages_file(DAY)
    return [json.loads(line) for line in file.read_text().splitlines()]


def test_a_message_goes_to_pushover_and_is_written_down_without_the_keys(runtime: Runtime) -> None:
    web = FakeWeb()

    delivery = phone.send(runtime, MESSAGE, NOON, web)

    assert delivery == phone.Delivery(True)
    assert web.posts == [
        (
            "https://api.pushover.net/1/messages.json",
            {
                "token": APP_TOKEN,
                "user": USER_KEY,
                "title": "swish: disk low",
                "message": "19 GB of disk is free.",
            },
            {},
        )
    ]
    assert messages_written(runtime) == [
        {
            "at": NOON.isoformat(),
            "title": "swish: disk low",
            "text": "19 GB of disk is free.",
            "delivered": True,
            "why": None,
        }
    ]
    written = runtime.paths.messages_file(DAY).read_text()
    assert APP_TOKEN not in written and USER_KEY not in written


def test_a_message_that_did_not_go_says_why_and_whether_to_try_again(runtime: Runtime) -> None:
    web = FakeWeb()
    web.answers["pushover"] = 400
    assert phone.send(runtime, MESSAGE, NOON, web) == phone.Delivery(False, "Pushover answered 400")
    web.answers["pushover"] = 429
    assert phone.send(runtime, MESSAGE, NOON, web) == phone.Delivery(False, "Pushover answered 429", True)
    web.answers["pushover"] = 502
    assert phone.send(runtime, MESSAGE, NOON, web) == phone.Delivery(False, "Pushover answered 502", True)
    web.down = True
    assert phone.send(runtime, MESSAGE, NOON, web) == phone.Delivery(
        False, "Pushover gave no answer (ConnectionError)", True
    )
    assert [line["delivered"] for line in messages_written(runtime)] == [False] * 4


def test_without_the_keys_nothing_is_asked_and_the_message_is_still_written_down(home: Path) -> None:
    runtime = runtime_with(home, CHAIN)
    web = FakeWeb()
    assert not phone.set_up(runtime)

    assert phone.send(runtime, MESSAGE, NOON, web) == phone.Delivery(False, "Pushover is not set up")

    assert web.posts == []
    assert [(line["title"], line["why"]) for line in messages_written(runtime)] == [
        ("swish: disk low", "Pushover is not set up")
    ]


def test_a_message_that_went_is_said_to_have_gone_though_it_cant_be_written_down(
    runtime: Runtime, caplog: pytest.LogCaptureFixture
) -> None:
    # Something the file can't be opened over, as a full disk can't hold one more line.
    runtime.paths.messages_file(DAY).mkdir(parents=True)
    web = FakeWeb()
    assert phone.send(runtime, MESSAGE, NOON, web) == phone.Delivery(True)
    assert len(web.messages) == 1
    assert "The message wasn't written to messages.jsonl" in caplog.text


def test_a_long_message_is_cut_to_what_pushover_takes(runtime: Runtime) -> None:
    web = FakeWeb()
    phone.send(runtime, Message("t" * 300, "m" * 2000), NOON, web)
    ((_, form, _),) = web.posts
    assert (len(form["title"]), len(form["message"])) == (250, 1024)


def game_day(monkeypatch: pytest.MonkeyPatch, last_tip: datetime | None = LAST_TIP) -> None:
    monkeypatch.setattr(awake, "last_timed_pull", lambda runtime, now: last_tip)


def test_the_pulse_goes_every_five_minutes_from_nine_to_the_last_tip_and_then_the_check_is_paused(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    game_day(monkeypatch)
    web = FakeWeb()
    said: dict[datetime, str] = {}
    minute = eastern(8, 50)
    while minute <= eastern(23, 30):
        # Cron starts the lane a second or two after the minute, and never at the same moment twice.
        now = minute + timedelta(seconds=1 + minute.minute % 3)
        did = pulse.game_day_pulse(runtime, now, web)
        if did is not None:
            said[minute] = did
        minute += MINUTE

    signals = [at for at, did in said.items() if did == "Sent the game-day signal."]
    assert signals[0] == eastern(9, 0) and signals[-1] == eastern(22, 35)
    assert all(later - earlier == 5 * MINUTE for earlier, later in itertools.pairwise(signals))
    assert web.gets == [PULSE_URL] * len(signals)
    # At the first start after the last tip the check is paused, once, through the API and with its key.
    (paused,) = [(at, did) for at, did in said.items() if did != "Sent the game-day signal."]
    assert paused == (
        eastern(22, 40),
        "The last tip has passed, so the game-day check is paused until tomorrow's first signal.",
    )
    assert web.posts == [
        (
            "https://healthchecks.io/api/v3/checks/22222222-fake-fake-fake-222222222222/pause",
            {},
            {"X-Api-Key": API_KEY},
        )
    ]
    state = pulse.read(runtime.paths)
    assert (state.pulse_at, state.paused_for) == (eastern(22, 35, 3), DAY)


def test_no_pulse_on_a_day_without_games_or_without_an_address(
    runtime: Runtime, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    web = FakeWeb()
    game_day(monkeypatch, last_tip=None)
    assert pulse.game_day_pulse(runtime, NOON, web) is None

    game_day(monkeypatch)
    assert pulse.game_day_pulse(with_keys(runtime, checks=False), NOON, web) is None
    assert web.gets == [] and web.posts == []


def test_a_signal_that_did_not_arrive_is_tried_again_the_next_minute(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    game_day(monkeypatch)
    web = FakeWeb()
    web.down = True
    with pytest.raises(pulse.SignalError) as failed:
        pulse.game_day_pulse(runtime, NOON, web)
    assert str(failed.value) == (
        "The game-day signal didn't arrive: healthchecks.io gave no answer (ConnectionError)."
    )
    web.down = False
    web.answers["hc-ping"] = 503
    with pytest.raises(pulse.SignalError, match=r"signal didn't arrive: healthchecks.io answered 503\."):
        pulse.game_day_pulse(runtime, NOON + MINUTE, web)
    web.answers.clear()
    assert pulse.game_day_pulse(runtime, NOON + 2 * MINUTE, web) == "Sent the game-day signal."
    assert pulse.game_day_pulse(runtime, NOON + 3 * MINUTE, web) is None


def test_the_check_is_left_running_without_an_api_key_and_a_pause_that_failed_is_tried_again(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    game_day(monkeypatch)
    web = FakeWeb()
    assert pulse.game_day_pulse(runtime, LAST_TIP, web) == "Sent the game-day signal."

    assert pulse.game_day_pulse(with_keys(runtime, api_key=False), LAST_TIP + MINUTE, web) is None
    assert web.posts == []

    web.answers["/pause"] = 401
    with pytest.raises(pulse.SignalError, match=r"check wasn't paused: healthchecks.io answered 401\."):
        pulse.game_day_pulse(runtime, LAST_TIP + MINUTE, web)
    web.answers.clear()
    assert pulse.game_day_pulse(runtime, LAST_TIP + 2 * MINUTE, web) is not None
    assert pulse.game_day_pulse(runtime, LAST_TIP + 3 * MINUTE, web) is None
    assert len(web.posts) == 2


def test_a_check_paused_too_early_is_paused_again_after_the_tip_that_was_moved(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    game_day(monkeypatch)
    web = FakeWeb()
    paused = "The last tip has passed, so the game-day check is paused until tomorrow's first signal."
    assert pulse.game_day_pulse(runtime, LAST_TIP, web) == "Sent the game-day signal."
    assert pulse.game_day_pulse(runtime, LAST_TIP + MINUTE, web) == paused
    assert pulse.read(runtime.paths).paused_for == DAY

    # A game of the day is moved to half an hour later, and the signals go on for it.
    game_day(monkeypatch, LAST_TIP + 30 * MINUTE)
    assert pulse.game_day_pulse(runtime, LAST_TIP + 5 * MINUTE, web) == "Sent the game-day signal."
    # The signal started the check again, so the check isn't paused any more.
    assert pulse.read(runtime.paths).paused_for is None
    assert pulse.game_day_pulse(runtime, LAST_TIP + 31 * MINUTE, web) == paused
    assert len(web.posts) == 2


def test_a_day_whose_pulse_never_went_is_not_paused(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The laptop was closed all day and opened after the last tip. The check is already down, and
    # healthchecks.io has said so. Pausing it now would hide that.
    game_day(monkeypatch)
    web = FakeWeb()
    assert pulse.game_day_pulse(runtime, LAST_TIP + MINUTE, web) is None
    assert web.posts == []


def test_two_lanes_that_signal_at_once_each_keep_their_time(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The bulk lane's chain finishes while the fetch lane waits for its own signal to be answered."""
    game_day(monkeypatch)

    class Meanwhile(FakeWeb):
        def get(self, url: str, timeout: float = 10.0) -> int:
            assert url == PULSE_URL
            assert pulse.morning_chain_signal(runtime, NOON, FakeWeb()) is None
            return super().get(url, timeout)

    assert pulse.game_day_pulse(runtime, NOON + MINUTE, Meanwhile()) == "Sent the game-day signal."
    state = pulse.read(runtime.paths)
    assert (state.pulse_at, state.morning_chain_at) == (NOON + MINUTE, NOON)
    left = {file.name for file in runtime.paths.state.iterdir() if file.name.startswith("pulse")}
    assert left == {"pulse.json", "pulse.lock"}


def test_the_morning_chain_signal_and_the_test_signals(runtime: Runtime) -> None:
    web = FakeWeb()
    assert pulse.morning_chain_signal(runtime, NOON, web) is None
    assert web.gets == [MORNING_URL]
    assert pulse.read(runtime.paths).morning_chain_at == NOON

    web.answers["11111111"] = 404
    assert pulse.morning_chain_signal(runtime, NOON, web) == "healthchecks.io answered 404"
    assert pulse.morning_chain_signal(with_keys(runtime, checks=False), NOON, web) == pulse.NOT_SET_UP

    assert pulse.test_signals(runtime, web) == {
        "morning chain": "healthchecks.io answered 404",
        "game day": None,
    }
    assert pulse.test_signals(with_keys(runtime, checks=False), web) == {
        "morning chain": pulse.NOT_SET_UP,
        "game day": pulse.NOT_SET_UP,
    }
