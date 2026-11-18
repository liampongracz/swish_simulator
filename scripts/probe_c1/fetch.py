"""Every request the probe makes goes through here: one host at a time, slowly, and never twice.

A response that was fetched once is kept under the output folder and read from there on the next run,
so running the probe again after a failure repeats nothing, and a paid call is never paid for twice.
"""

import gzip
import hashlib
import json
import re
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlsplit

import requests
from nba_api.live.nba.library.http import STATS_HEADERS as LIVE_FEED_HEADERS
from nba_api.stats.library.http import STATS_HEADERS

STATS_HOST = "stats.nba.com"
BROWSER = {
    "User-Agent": LIVE_FEED_HEADERS["User-Agent"],
    "Accept": "*/*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.nba.com/",
}
# The seconds between two requests to one host, as the Data collectors tab sets them.
PACE = {STATS_HOST: 2.5}
DEFAULT_PACE = 1.0
TIMEOUT = 30
STOP_AFTER = 3
# stats.nba.com answers for a lineups file it doesn't have by redirecting in a circle. That is an answer,
# not a failure, so it is given this status, kept, and not asked again. A short limit ends the circle early.
REDIRECT_LOOP = 310
MOST_REDIRECTS = 5
KEPT_HEADERS = (
    "date",
    "last-modified",
    "etag",
    "age",
    "cache-control",
    "content-type",
    "content-length",
    "x-requests-last",
    "x-requests-used",
    "x-requests-remaining",
)


class FetchFailedError(Exception):
    """A request failed twice, or its host failed three times in a row and is no longer called."""


@dataclass(frozen=True)
class Reply:
    url: str
    status: int
    headers: dict[str, str]
    body: bytes
    fetched_at: str
    from_cache: bool

    @property
    def ok(self) -> bool:
        return self.status == 200

    def json(self) -> Any:
        return json.loads(self.body)


def headers_for(host: str) -> dict[str, str]:
    """The headers each host expects. nba_api keeps the stats.nba.com set up to date."""
    if host == STATS_HOST:
        chosen = dict(STATS_HEADERS)
    elif host.endswith("the-odds-api.com"):
        return {"Accept": "application/json"}
    else:
        chosen = dict(BROWSER)
    # requests can't read brotli unless an extra package is installed, so it isn't asked for.
    chosen["Accept-Encoding"] = "gzip, deflate"
    return chosen


class Fetcher:
    """Makes requests and keeps what comes back under ``folder``."""

    def __init__(self, folder: Path, *, secret: str | None = None, fresh: bool = False) -> None:
        self.folder = folder
        self.raw = folder / "raw"
        self.index_file = folder / "calls.json"
        self.secret = secret
        self.fresh = fresh
        self.session = requests.Session()
        self.session.max_redirects = MOST_REDIRECTS
        self.made: dict[str, int] = {}
        self._last_call: dict[str, float] = {}
        self._failures: dict[str, int] = {}
        self._head_refused: set[str] = set()
        self._head_trusted: set[str] = set()
        self.index: dict[str, dict[str, Any]] = (
            json.loads(self.index_file.read_text()) if self.index_file.is_file() else {}
        )

    def get(self, url: str, params: dict[str, str] | None = None, *, reuse: bool = True) -> Reply:
        """Fetch a file and keep it. ``params`` never include the key, which ``get_with_key`` adds."""
        return self._call("GET", url, params or {}, {}, reuse=reuse)

    def get_with_key(self, url: str, params: dict[str, str], key_name: str) -> Reply:
        """Fetch with the secret added as ``key_name``. The secret is never written or printed."""
        assert self.secret is not None
        return self._call("GET", url, params, {key_name: self.secret}, reuse=True)

    def exists(self, url: str) -> int:
        """The status a host gives for a file, without downloading it.

        A HEAD request asks. The first time a host says a file is missing, the answer is checked by
        asking for the file's first byte, in case the host refuses HEAD requests. If the two disagree,
        the host is asked for first bytes from then on.
        """
        host = urlsplit(url).netloc
        if host not in self._head_refused:
            status = self._call("HEAD", url, {}, {}, reuse=True).status
            if status == 200 or host in self._head_trusted:
                return status
            if self._call("RANGE", url, {}, {}, reuse=True).status != 200:
                self._head_trusted.add(host)
                return status
            self._head_refused.add(host)
        return self._call("RANGE", url, {}, {}, reuse=True).status

    def _call(
        self, method: str, url: str, params: dict[str, str], private: dict[str, str], *, reuse: bool
    ) -> Reply:
        shown = f"{url}?{urlencode(sorted(params.items()))}" if params else url
        name = f"{method} {shown}"
        host = urlsplit(url).netloc
        if reuse and not self.fresh and name in self.index:
            return self._from_cache(shown, self.index[name])
        if self._failures.get(host, 0) >= STOP_AFTER:
            raise FetchFailedError(f"{host} failed {STOP_AFTER} times in a row, so it isn't called again.")

        response = None
        looped = False
        for attempt in (1, 2):
            self._wait(host)
            try:
                response = self.session.request(
                    "GET" if method == "RANGE" else method,
                    url,
                    params=sorted({**params, **private}.items()),
                    headers=headers_for(host) | ({"Range": "bytes=0-0"} if method == "RANGE" else {}),
                    timeout=TIMEOUT,
                )
            except requests.TooManyRedirects:
                looped = True
                break
            except requests.RequestException as error:
                problem = self.redact(f"{type(error).__name__}: {error}")
            else:
                if response.status_code < 500 and response.status_code != 429:
                    break
                problem = f"status {response.status_code}"
            self._failures[host] = self._failures.get(host, 0) + 1
            print(f"    failed: {name}: {problem}")
            if attempt == 2 or self._failures[host] >= STOP_AFTER or problem == "status 429":
                raise FetchFailedError(f"{name} failed: {problem}")
            time.sleep(15)
        self._failures[host] = 0

        if looped or response is None:
            status, headers, body = REDIRECT_LOOP, {}, b""
        else:
            status = 200 if method == "RANGE" and response.status_code == 206 else response.status_code
            headers = {key: response.headers[key] for key in KEPT_HEADERS if key in response.headers}
            body = response.content if method == "GET" else b""
        reply = Reply(
            url=shown,
            status=status,
            headers=headers,
            body=body,
            fetched_at=datetime.now(UTC).isoformat(timespec="seconds"),
            from_cache=False,
        )
        # A found file and a plainly missing one are remembered. Anything else is asked again next time.
        if reuse and (reply.ok or looped or (method != "GET" and status in (403, 404))):
            self._remember(name, reply, keep_body=method == "GET" and reply.ok)
        return reply

    def forgive(self, host: str) -> None:
        """Let a host be called again after it failed. Only the day-long watch does this, between polls."""
        self._failures[host] = 0

    def _wait(self, host: str) -> None:
        pace = PACE.get(host, DEFAULT_PACE)
        since = time.monotonic() - self._last_call.get(host, -pace)
        if since < pace:
            time.sleep(pace - since)
        self._last_call[host] = time.monotonic()
        self.made[host] = self.made.get(host, 0) + 1

    def _remember(self, name: str, reply: Reply, *, keep_body: bool) -> None:
        entry: dict[str, Any] = {
            "status": reply.status,
            "headers": reply.headers,
            "fetched_at": reply.fetched_at,
        }
        if keep_body:
            entry["file"] = str(self.save(reply.url, reply.body).relative_to(self.folder))
        self.index[name] = entry
        self.index_file.write_text(json.dumps(self.index, indent=1))

    def save(self, shown_url: str, body: bytes, suffix: str = "") -> Path:
        """Write a response, compressed, under raw/<host>/. Returns the file."""
        parts = urlsplit(shown_url)
        stem = re.sub(r"[^A-Za-z0-9._-]+", "_", f"{parts.path.rsplit('/', 1)[-1]}_{parts.query}").strip("_")
        if len(stem) > 120:
            stem = f"{stem[:100]}_{hashlib.sha256(shown_url.encode()).hexdigest()[:12]}"
        file = self.raw / parts.netloc / f"{stem}{suffix}.gz"
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(gzip.compress(body))
        return file

    def _from_cache(self, shown: str, entry: dict[str, Any]) -> Reply:
        body = gzip.decompress((self.folder / entry["file"]).read_bytes()) if "file" in entry else b""
        return Reply(shown, entry["status"], entry["headers"], body, entry["fetched_at"], from_cache=True)

    def redact(self, text: str) -> str:
        return text.replace(self.secret, "***") if self.secret else text
