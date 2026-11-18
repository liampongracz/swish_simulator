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
