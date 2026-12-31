"""Messages to the phone, through Pushover.

Every message made for the phone is written to the day's messages file, sent or not, so there is a
record of what the phone was told and of what it would have been told before Pushover was set up.
"""

import json
import logging
from dataclasses import dataclass
from datetime import datetime

from swish.common import EASTERN, Runtime
from swish.scheduler.alerts import Message
from swish.scheduler.web import Web, WebError

log = logging.getLogger(__name__)

PUSHOVER = "https://api.pushover.net/1/messages.json"
NOT_SET_UP = "Pushover is not set up"
# Pushover's limits for a message and its title.
MAX_TEXT, MAX_TITLE = 1024, 250


@dataclass(frozen=True)
class Delivery:
    """How sending one message went."""

    delivered: bool
    # Why it didn't go. None when it did.
    why: str | None = None
    # Whether trying again later could help. Not when the keys are missing or were refused.
    try_again: bool = False


def set_up(runtime: Runtime) -> bool:
    """Whether both Pushover keys are in the outside settings file."""
    keys = runtime.settings.local.pushover
    return keys.app_token is not None and keys.user_key is not None


def _deliver(runtime: Runtime, message: Message, web: Web) -> Delivery:
    keys = runtime.settings.local.pushover
    if keys.app_token is None or keys.user_key is None:
        return Delivery(False, NOT_SET_UP)
    form = {
        "token": keys.app_token.get_secret_value(),
        "user": keys.user_key.get_secret_value(),
        "title": message.title[:MAX_TITLE],
        "message": message.text[:MAX_TEXT],
    }
    try:
        status = web.post(PUSHOVER, data=form)
    except WebError as error:
        return Delivery(False, f"Pushover gave {error}", try_again=True)
    if status == 200:
        return Delivery(True)
    # A 4xx answer means the keys or the message were refused, and the same request would be again.
    return Delivery(False, f"Pushover answered {status}", try_again=status >= 500 or status == 429)


def send(runtime: Runtime, message: Message, now: datetime, web: Web) -> Delivery:
    """Send one message to the phone, and write down that it was made and how it went.

    By then it has gone, so a record that can't be written, as on a full disk, is only logged. The caller
    still has to hear how it went, or it would send the message again every minute."""
    delivery = _deliver(runtime, message, web)
    paths = runtime.paths
    file = paths.writable(paths.messages_file(now.astimezone(EASTERN).date()))
    line = {
        "at": now.isoformat(),
        "title": message.title,
        "text": message.text,
        "delivered": delivery.delivered,
        "why": delivery.why,
    }
    try:
        file.parent.mkdir(parents=True, exist_ok=True)
        with file.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(line, ensure_ascii=False) + "\n")
    except OSError as error:
        log.warning("The message wasn't written to %s: %s", file.name, error)
    return delivery
