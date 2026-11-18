# swish.collectors

The eight collectors, the day's plan files, pacing and the pull log.

- Design: [Data collectors](https://docs.google.com/document/d/1dSMqilE7oqz1ozIgC_x8L93159iwZ1p5DiAaTuVWcJY/edit?tab=t.sm4ktqebgomi)
- May import from: common, db and archive.

**Status:** step C2. The rules for calling a host are here. The collectors themselves arrive with steps
C3 to C7.

## What is here

| Module | What it does |
| --- | --- |
| `hosts.py` | `Host`: one request at a time for each host, at its pace, with its retries and its stop rule. |
| `errors.py` | The errors the collectors raise on purpose. |

## Calling a host

Every request to an outside host goes through that host's `Host`, in every swish program:

```python
from swish.collectors import HostStoppedError, host

stats = host(runtime.paths, runtime.settings, "stats.nba.com")
with stats.turn():  # waits for the lock, then for the host's gap
    response = session.get(url, timeout=stats.rule.timeout_seconds)
if good(response):
    stats.succeeded()
else:
    stopped_until = stats.failed()  # a time, once the host is being left alone
    try_again_at = stats.retry_at(tries, failed_at)  # None when the pull has run out of tries
```

- **One at a time:** a turn holds a lock file for the host under `data/<environment>/state/hosts`, so two
  jobs never call a host together and the backfill can't double the pace of the morning run.
- **Pace:** the gap is counted from the end of the last request, whichever program made it.
- **Stopping:** after the set number of failed pulls in a row, a turn raises `HostStoppedError` at once
  until the stop is over. Nothing sleeps through a stop.
- **Retries:** `retry_at` only says when. The fetcher decides what to do in the meantime.
- **The values** for each host are in `config/collectors.toml`, taken from the design's "Pace, retries and
  blocks" table. A host with no table there is refused.

## Running a collector by hand

Every collector is a `swish collect` command that a person can type, and cron uses the same commands.
These rules hold for each one as it is built:

- **Safe to run twice.** A pull that is done is never fetched again.
- **Stops and resumes.** A run that is stopped picks up where it left off, so the backfill can be started
  by hand on as many nights as it takes.
- **A dry run first.** `--dry-run` prints the plan and its Odds API credit cost, and fetches nothing.
- **Dev by default.** A command typed in the working clone writes to `data/dev`. The backfill and anything
  that spends credits is run from the live copy, as `docs/decisions/2026-11-17-paid-pulls-land-in-live.md`
  explains.
