"""The two outside services the scheduler talks to: Pushover and healthchecks.io.

Everything goes through one small ``Web`` so that a test can stand in for the network. An address or a
key is never put in an error message or a log, because both services take their secret in the request. For
the same reason an answer that sends the request on to another address isn't followed: the keys would go
there too. It counts as an answer that isn't a yes.
"""

from collections.abc import Mapping
from typing import Protocol

import requests

from swish.common import SwishError

TIMEOUT_SECONDS = 10.0


class WebError(SwishError):
    """A service gave no answer. The message names the service and never the address."""


class Web(Protocol):
    def get(self, url: str, timeout: float = TIMEOUT_SECONDS) -> int:
        """Ask for an address. Returns the status code."""
        ...

    def post(
        self,
        url: str,
        data: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        timeout: float = TIMEOUT_SECONDS,
    ) -> int:
        """Send a form to an address. Returns the status code."""
        ...


class RealWeb:
    """Sends the requests over the network."""

    def get(self, url: str, timeout: float = TIMEOUT_SECONDS) -> int:
        try:
            return requests.get(url, timeout=timeout, allow_redirects=False).status_code
        except requests.RequestException as error:
            raise WebError(f"no answer ({type(error).__name__})") from None

    def post(
        self,
        url: str,
        data: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        timeout: float = TIMEOUT_SECONDS,
    ) -> int:
        try:
            return requests.post(
                url, data=data, headers=headers, timeout=timeout, allow_redirects=False
            ).status_code
        except requests.RequestException as error:
            raise WebError(f"no answer ({type(error).__name__})") from None


def new_web() -> Web:
    """The web a command uses. The tests put a stand-in here."""
    return RealWeb()
