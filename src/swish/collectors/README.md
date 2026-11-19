# swish.collectors

The eight collectors, the day's plan files, pacing and the pull log.

- Design: [Data collectors](https://docs.google.com/document/d/1dSMqilE7oqz1ozIgC_x8L93159iwZ1p5DiAaTuVWcJY/edit?tab=t.sm4ktqebgomi)
- May import from: common, db and archive.

**Status:** step C4. The daily run plans each day, fetches the schedule and the games into the raw
archive, records every pull and catches up after a gap. It is typed by hand for now. Cron and the other
collectors arrive with steps C5 to C7.

## What is here

| Module | What it does |
| --- | --- |
| `hosts.py` | `Host`: one request at a time for each host, at its pace, with its retries and its stop rule. |
| `fetcher.py` | `Fetcher`: carries out a list of pulls. Sends each request in the host's turn, checks the answer, saves it, and tries a failure again. |
| `sources/nba.py` | Builds requests to the NBA's hosts from nba_api's addresses, parameters and headers. |
| `sources/schedule.py` | The schedule collector, and reading a saved schedule to the games to pull. |
| `sources/games.py` | The games collector: the eight files of a finished game, and their checks. |
| `plans.py` | The plan files: each day's list of pulls, and the record of every try at them. Hands out pull IDs. |
| `planner.py` | Which pulls a day should hold, where each one stands, and the first day that isn't complete. |
| `daily.py` | The daily run: schedule first, then every day from the first open one to today, in order. |
| `pull_log.py` | Loads `ops.pulls` in the database from the plan files. |
| `queries.py` | Every SQL statement the collectors run. |
| `cli.py` | The `swish collect` commands. |
| `errors.py` | The errors the collectors raise on purpose. |

## The daily run

```
uv run swish collect daily --dry-run     # what it would fetch
uv run swish collect daily               # fetch it
uv run swish collect plan                # today's plan and where each pull stands
uv run swish collect plan --date 2026-11-18 --all
uv run swish collect load-logs           # bring the database's two logs up to date
```

A **collecting day** starts at 6:00 AM Eastern and runs for 24 hours. Its plan lists the pulls due from
then on:

- the schedule;
- the eight files of each game played the day before;
- a second pull of the files of each game played two days before, once the NBA has corrected them.

Every run does the same four things, so the morning run, a second run and the first run after a week
with the laptop shut are one and the same:

1. fetch the schedule;
2. find the first day that isn't complete;
3. plan each day from there to today, in date order;
4. fetch whatever is planned, due and not done.

Running it twice costs one schedule request.

### Plan files

Each day has two plain files in `data/<environment>/plans`, so a pull never waits for the database:

| File | What it holds |
| --- | --- |
| `2026-11-19.json` | The plan: every pull that should exist for the day, with its pull ID and due time. |
| `2026-11-19.attempts.jsonl` | One line for each try at one of those pulls, added as it happens. |

- **A plan only grows.** Planning a day again keeps every pull with its ID and adds the new ones, such
  as the files of a game that finished since.
- **A plan is settled** once it was made from a schedule fetched on or after the day's start, with no
  game still being played. **A day is complete** once its plan is settled and every pull is finished
  with. The plan file is stamped `complete`.
- **Pull IDs** come from a counter beside the plans. Each saved file carries the ID of the pull that
  asked for it, in its companion file and in `ops.source_files`.

### Where a pull stands

The status is worked out from the files each time, never stored and trusted:

| Status | Meaning |
| --- | --- |
| `done` | The archive holds a good copy for it. Delete the file and the pull is due again. |
| `unchanged` | It was fetched and found the same as the last saved copy. |
| `pending` | Not tried yet, or its host was being left alone. |
| `failed` | Tried without success. The next run tries it again. |
| `unavailable` | Its response still failed its check a day after it first did, so the source has nothing for it. |
| `missed` | Its time passed before it succeeded. Only the schedule can be missed so far. |

- **A file that fails its check**, such as a box score that isn't out yet, is tried again after an hour
  and given up on once it is turned down again a day after the first time. The times are in
  `config/collectors.toml` under `[daily]`.
- **A file fetched another way counts.** A first pull is done if `swish collect games` already saved
  the file. A second pull needs a copy fetched once it was due.
- **After a gap, one fetch can serve two pulls.** If a game's first and second pulls are both due, it
  is fetched once.
- **Deleted files come back.** Every run checks the last 14 days of plans against the archive. To have
  an older day checked, run `swish collect daily --from <day>`.

### The pull log

`ops.pulls` in the database has one row for each planned pull, with its status, tries and last error.
`swish collect daily` loads it when it finishes, and `swish collect load-logs` does it at any time. It
can be rebuilt from the plan files, so a missing or old database never loses a pull.

## Collecting by hand

These fetch outside the plan: a past season's schedule, or a range of game dates. NBA hosts refuse
cloud machines, so every collect command runs on the Mac. Each has a `--dry-run` that prints what it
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
