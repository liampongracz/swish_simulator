# scripts

One-off helpers that are not part of the system. Anything a job needs moves into `src/swish` and becomes
a `swish` command.

## probe_c1

Step C1 of the [Data collectors](https://docs.google.com/document/d/1dSMqilE7oqz1ozIgC_x8L93159iwZ1p5DiAaTuVWcJY/edit?tab=t.sm4ktqebgomi)
plan: a probe of every source, run once from the laptop, that measures each item in the last column of
the tab's "What the source checks found" table. NBA hosts refuse cloud machines, so it runs on the Mac.

```
uv run python -m scripts.probe_c1 plan            what each command asks for; fetches nothing
uv run python -m scripts.probe_c1 nba             the NBA checks, about 12 minutes
uv run python -m scripts.probe_c1 odds --spend    three calls to The Odds API, 33 credits
uv run python -m scripts.probe_c1 watch-lineups   one game day of the lineups file, until the last tip
uv run python -m scripts.probe_c1 report          print the summary again
```

- **Where the results go:** `data/dev/probes/c1`. `summary.md` is the page to read, `results/` holds what
  each check measured, and `raw/` holds every response as it arrived.
- **Nothing is fetched twice:** a response is kept once it has arrived, and a rerun reads the kept copy. A
  check that stopped early can be run again, and the paid calls are never paid for twice. `nba --fresh`
  asks again for everything.
- **The key:** `odds` reads The Odds API key from `settings/config.toml`. It is never printed or written.
- **The lineups watch:** start it before the day's lineups are posted, early in the morning, with the Mac
  on power and its lid open. It asks macOS not to sleep while it runs.

## probe_r1

A probe for the Reference collector, run once from the laptop before the collector is built: what
stats.nba.com's roster, coach, draft and player calls really serve.

```
uv run python -m scripts.probe_r1 plan      what it asks for; fetches nothing
uv run python -m scripts.probe_r1 run       the checks, 50 requests, about 3 minutes
uv run python -m scripts.probe_r1 report    print the summary again
```

- **What it answers:** whether a finished season's team roster is the roster at the season's end or
  everyone who was on it, with five players traded during 2024-25 and three teams that changed head
  coach as the test. How far back the roster's fields and coaches go. How many picks the draft history
  holds, and which seasons of the combine have wingspan and reach. What the calls that list many
  players at once hold, as a fallback for players a roster misses.
- **What it found,** on 27 November 2026: a past roster is the roster at the season's end, its coaches
  are a later staff still, and every other call serves what the collector needs. The findings are in
  `src/swish/collectors/README.md`, section "Reference data".
- **Where the results go:** `data/dev/probes/r1`. `summary.md` is the page to read, `results/` holds
  what each check measured, and `raw/` holds every response as it arrived.
- **Nothing is fetched twice:** it uses the C1 probe's fetcher, so a rerun reads the kept copies, and
  `run --fresh` asks again for everything.

## probe_j1

Step J1 of the [Scheduler](https://docs.google.com/document/d/1dSMqilE7oqz1ozIgC_x8L93159iwZ1p5DiAaTuVWcJY/edit?tab=t.6kw4h0apl3z0)
plan: a probe of how this MacBook runs timed jobs, which measures the items in the last column of the
tab's "What the laptop check found" table. It uses cron, `pmset` and `caffeinate`, so it runs on the Mac.

```
uv run python -m scripts.probe_j1 plan          the steps, in order
uv run python -m scripts.probe_j1 install       add four lines to your crontab, one for each lane
uv run python -m scripts.probe_j1 status        whether the lanes are starting each minute
uv run python -m scripts.probe_j1 sleep-test    one test of sleeping and waking, about ten minutes
uv run python -m scripts.probe_j1 lid-test      whether caffeinate keeps a closed Mac awake
uv run python -m scripts.probe_j1 set-wake      set the repeating wake, for a night's test
uv run python -m scripts.probe_j1 report        what was measured
uv run python -m scripts.probe_j1 remove        take the crontab lines and the wake out again
```

- **How it measures:** the four crontab lines start a small program every minute, as the lanes will. Each
  start is one line in a file. A minute without a line is a minute the Mac was asleep, so the files show
  when it slept, when it woke and how long it stayed awake.
- **A sleep test** schedules one wake a few minutes ahead, then the Mac sleeps. `--lid closed` has you
  close the lid, and otherwise the probe puts the Mac to sleep itself. With `--hold`, the first start
  after the wake runs `caffeinate`, as the fetch lane will on a game day.
- **Your password** is asked for by `sleep-test`, `set-wake` and `remove`, because macOS lets only an
  administrator schedule or cancel a wake. The probe passes it to nothing: `sudo` asks for it itself.
- **Where the results go:** `data/dev/probes/j1`. `summary.md` is the page to read, with what macOS
  logged about each sleep and wake beside what cron did.
- **Afterwards** `remove` takes the four lines out of the crontab and cancels the repeating wake. Lines
  of your own in the crontab are never touched.
