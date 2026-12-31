"""The requests to Pushover and healthchecks.io: what is said when one fails, and where a key may go."""

from collections.abc import Callable
from typing import Any

import pytest
import requests
from requests.adapters import HTTPAdapter

from swish.scheduler.web import RealWeb, WebError
from tests.helpers import FAKE_KEY

# As it is before the tests' guard against the real network takes its place.
REQUEST = requests.Session.request

URL = f"https://hc-ping.com/{FAKE_KEY}"


@pytest.fixture
def answer(monkeypatch: pytest.MonkeyPatch) -> Callable[..., list[requests.PreparedRequest]]:
    """Have every request answered here, below the part of ``requests`` that follows an answer on to
    another address. Gives the requests that were sent."""

    def set_up(status: int = 200, moved_to: str | None = None, fails: Exception | None = None) -> Any:
        sent: list[requests.PreparedRequest] = []

        def send(self: HTTPAdapter, request: requests.PreparedRequest, **_: Any) -> requests.Response:
            sent.append(request)
            if fails is not None:
                raise fails
            response = requests.Response()
            response.status_code, response.request, response.url = status, request, str(request.url)
            if moved_to is not None:
                response.headers["Location"] = moved_to
            response._content = b""
            return response

        monkeypatch.setattr(requests.Session, "request", REQUEST)
        monkeypatch.setattr(HTTPAdapter, "send", send)
        return sent

    return set_up


def test_an_answer_that_points_elsewhere_is_not_followed(
    answer: Callable[..., list[requests.PreparedRequest]],
) -> None:
    """The request would go there with its keys."""
    for status in (301, 302, 307, 308):
        sent = answer(status, moved_to="https://elsewhere.example/")
        web = RealWeb()
        assert web.get(URL) == status
        assert web.post("https://healthchecks.io/api", headers={"X-Api-Key": FAKE_KEY}) == status
        assert web.post("https://api.pushover.net", data={"token": FAKE_KEY}) == status
        assert [str(one.url).split("/")[2] for one in sent] == [
            "hc-ping.com",
            "healthchecks.io",
            "api.pushover.net",
        ]


def test_a_request_that_fails_says_so_without_the_address_or_the_keys(
    answer: Callable[..., list[requests.PreparedRequest]],
) -> None:
    answer(fails=requests.ConnectionError(f"Max retries exceeded with url: {URL}"))
    web = RealWeb()
    asks: list[Callable[[], int]] = [
        lambda: web.get(URL),
        lambda: web.post(URL, data={"token": FAKE_KEY}),
    ]
    for ask in asks:
        with pytest.raises(WebError) as failed:
            ask()
        assert str(failed.value) == "no answer (ConnectionError)"
        # A traceback in a log shows an error's cause as well, which has the address in it.
        assert failed.value.__cause__ is None and failed.value.__suppress_context__
