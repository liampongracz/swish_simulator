# swish.collectors

The eight collectors, the day's plan files, pacing and the pull log.

- Design: [Data collectors](https://docs.google.com/document/d/1dSMqilE7oqz1ozIgC_x8L93159iwZ1p5DiAaTuVWcJY/edit?tab=t.sm4ktqebgomi)
- May import from: common, db and archive.

**Status:** step C3. The schedule and game collectors fetch into the raw archive, by hand for now. The
plan files, the pull log and catch-up arrive with step C4, and the other collectors with C5 to C7.

## What is here

| Module | What it does |
| --- | --- |
| `hosts.py` | `Host`: one request at a time for each host, at its pace, with its retries and its stop rule. |
| `fetcher.py` | `Fetcher`: carries out a list of pulls. Sends each request in the host's turn, checks the answer, saves it, and tries a failure again. |
| `sources/nba.py` | Builds requests to the NBA's hosts from nba_api's addresses, parameters and headers. |
| `sources/schedule.py` | The schedule collector, and reading a saved schedule to the games to pull. |
| `sources/games.py` | The games collector: the eight files of a finished game, and their checks. |
| `cli.py` | The `swish collect` commands. |
| `errors.py` | The errors the collectors raise on purpose. |

## Collecting by hand

NBA hosts refuse cloud machines, so these run on the Mac. Each has a `--dry-run` that prints what it
would do and fetches nothing.

```
uv run swish collect schedule                 # the current season's schedule
uv run swish collect schedule --season 2025-26   # a past season's, from stats.nba.com

uv run swish collect games --from 2026-11-09 --to 2026-11-15 --dry-run   # the plan
uv run swish collect games --from 2026-11-09 --to 2026-11-15             # fetch it
```

- **Schedule first.** `collect games` takes its games from the newest saved schedule, so run
  `collect schedule` before it. A game counts as finished only once the saved schedule says so.
- **Which games:** regular season, NBA Cup, play-in and playoff games. Preseason and All-Star games are
  left out. The third digit of the game ID tells them apart.
- **Dates** are game dates in Eastern time, which is how the NBA files a game.
- **Eight files a game:** the live play-by-play from the live feed, and from stats.nba.com
  PlayByPlayV3, GameRotation, and the traditional, tracking, hustle, matchup and summary box scores.
- **Done means saved.** A file the archive holds a good copy of is never fetched again. A second run
  over the same dates fetches nothing, and a run stopped with Ctrl-C picks up where it left off.
- **A response that fails its check** is kept under the archive's `_rejected` folder, named in the
  output, and fetched again by the next run. That is how a tracking or hustle box score that isn't
  out yet arrives later.
- **A request that fails** is tried again after the host's waits, while the other files carry on.
  After three failures in a row the host is left alone for an hour: the command ends, says until
  when, and the next run carries on from there.
- **Where it lands:** `data/dev/archive` from the working clone. Look at it with
  `uv run swish archive status` and `uv run swish archive ls --date 2026-11-09`.

A week of games is about 50 games and 400 requests, which takes about a quarter of an hour at one
request every 1 to 2 seconds.

## What a collector checks before it keeps a file

| File | Kept when |
| --- | --- |
| Live play-by-play | It is valid JSON for the right game, and its last action is the end of the game. |
| PlayByPlayV3 | It is valid JSON for the right game, and its last action ends the fourth period or a later one with the score not tied. PlayByPlayV3 has no action for the end of a game. |
| Box scores and GameRotation | They are for the right game, and both teams are there with players listed. |
| Schedule | It reads as a schedule for the season asked for, and lists at least as many games as the last saved copy. |

## Adding a collector

A collector is a module in `sources` that builds `Job`s, and the fetcher does the rest:

```python
from swish.archive import Archive, Pull
from swish.collectors import Fetcher, Job, WebTransport
from swish.collectors.sources import nba

request = nba.stats_request(BoxScoreTraditionalV3, game_id="0022500123")
pull = Pull(source="nba_stats", endpoint="boxscoretraditionalv3", params=dict(request.params), ...)
job = Job(pull, request, check=lambda content: None)  # the check returns the reason a response is bad

fetcher = Fetcher(runtime.paths, runtime.settings, Archive(runtime.paths), WebTransport())
for outcome in fetcher.run([job]):
    print(outcome.result, outcome.detail)
```

- **nba_api builds, swish sends.** nba_api knows each endpoint's address, parameters and headers.
  swish sends the request itself so that it waits for the host's turn, and so that the bytes saved
  are the ones that arrived.
- **Tests never reach the network.** They pass a transport that answers from `tests/fixtures/raw`,
  which holds real responses.

## Calling a host

Every request to an outside host goes through that host's `Host`, in every swish program. The fetcher
does this for a collector, so a collector rarely uses `Host` itself:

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
