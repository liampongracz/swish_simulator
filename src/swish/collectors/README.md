# swish.collectors

The seven collectors, the day's plan files, pacing and the pull log.

- Design: [Data collectors](https://docs.google.com/document/d/1dSMqilE7oqz1ozIgC_x8L93159iwZ1p5DiAaTuVWcJY/edit?tab=t.sm4ktqebgomi)
- May import from: common, db and archive.

**Status:** step C7, in part. The daily run plans each day, fetches the schedule, the games, the
team rosters and the transaction log into the raw archive, records every pull and catches up after a gap. The timed run
fetches injury reports, the lineups file, the referee page, the afternoon transaction log and the odds and prop snapshots
at their minutes. In the live copy the
scheduler starts both: the bulk lane runs the daily run as the first step of the morning chain, and the
fetch lane starts the timed run every minute. Of the backfill, the games (`swish collect games`), the
odds and props (`swish collect backfill odds`), the injury reports
(`swish collect backfill injuries`) and the reference data (`swish collect backfill reference`) are
built.

## What is here

| Module | What it does |
| --- | --- |
| `hosts.py` | `Host`: one request at a time for each host, at its pace, with its retries and its stop rule. |
| `fetcher.py` | `Fetcher`: carries out a list of pulls. Sends each request in the host's turn, checks the answer, saves it, and tries a failure again. |
| `sources/nba.py` | Builds requests to the NBA's hosts from nba_api's addresses, parameters and headers. |
| `sources/schedule.py` | The schedule collector, and reading a saved schedule to the games to pull. |
| `sources/games.py` | The games collector: the eight files of a finished game, their checks, and the live box score that stands in for a summary box score the NBA doesn't have. |
| `gaps.py` | The list of known gaps: game files the NBA doesn't have, or has with something wrong in them. |
| `audit.py` | The audit: reads a game's saved files side by side and finds what a check on one file can't see. |
| `watch.py` | The watch on game files: asks again each day for one that is missing or incomplete, lists it as a gap when a week of asking doesn't help, and asks once more every few months. |
| `sources/reference.py` | The reference collector: team rosters with their coaches, season totals, the draft combine, the draft history, the list of every player and a player's details. |
| `reference_backfill.py` | The reference backfill: past seasons' rosters, totals and combines, then the players no roster lists. |
| `sources/transactions.py` | The transactions collector: the NBA's log of every signing, waiver and trade since July 2015, each morning and on a game day's afternoon. |
| `sources/injuries.py` | The injury report collector: one PDF for every quarter of an hour of the daytime. |
| `sources/lineups.py` | The lineups collector: polls of the NBA's daily lineups file. |
| `sources/referees.py` | The referees collector: polls of the referee assignments page. |
| `sources/odds.py` | The odds collector: game lines and player props from The Odds API, what each call costs, and the credit counts. |
| `credits.py` | Adds up a day's odds calls: planned, charged, and how close each closing snapshot came. |
| `odds_backfill.py` | The odds backfill: past seasons' game lines and props, bought step by step from the historical endpoints. |
| `injury_backfill.py` | The injury report backfill: past seasons' reports, fetched from the NBA's server day by day. |
| `alone.py` | The lock that keeps two backfills of the same kind from running at once. |
| `long_runs.py` | The clock of a run that takes hours, which ends the run when a deploy is waiting. |
| `plans.py` | The plan files: each day's list of pulls, and the record of every try at them. Hands out pull IDs. |
| `planner.py` | Which pulls a day should hold, where each one stands, and the first day that isn't complete. |
| `daily.py` | The daily run: schedule first, then every day from the first open one to today, in order. |
| `timed.py` | The timed run: today's pulls that are due at this minute. `watch` repeats it through a game day. |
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
- a second pull of the files of each game played two days before, once the NBA has corrected them;
- the 30 team rosters, and on Mondays the [reference files](#reference-data) that change slowly;
- the NBA's [transaction log](#the-transaction-log);
- a pull for each game file that is missing or incomplete, and now and then one for a file listed as
  unavailable, which [the watch](#files-the-nba-doesnt-have) adds;
- the pulls made at a set minute, which [the timed run](#the-timed-run) fetches.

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
  asked for it, in its companion file and in `ops.source_files`. The counter is on the drive before
  the plan that uses its IDs, so a power cut can't make a later plan hand them out again. If the counter
  file is lost, it carries on from the highest ID in any plan or attempts file.

### Where a pull stands

The status is worked out from the files each time, never stored and trusted:

| Status | Meaning |
| --- | --- |
| `done` | The archive holds a good copy for it. Delete the file and the pull is due again. |
| `unchanged` | It was fetched and found the same as the last saved copy. |
| `pending` | Not tried yet, or its host was being left alone. |
| `failed` | Tried without success. The next run tries it again. |
| `unavailable` | The source has nothing for it. Its response still failed its check, or the source still said it has no such file, a day after it first did, or the response failed its check and was charged for, or the source still said it has no such file at the last time set for asking, or its time passed with the source answering and never having it. |
| `missed` | Its time passed without the source being reached. A poll of a page that is overwritten can't be made up. |

- **A file that fails its check**, such as a box score that isn't out yet, is tried again by the first
  run an hour or more later, and given up on once it is turned down again a day after the first time. So
  is a game file the NBA says it doesn't have, with status 404.
  The times are in `config/collectors.toml` under `[daily]`. In live, the daily run is started at
  6:00 AM and again at 1:00 PM, so a file the NBA hadn't filled in by the morning gets a second try
  the same day.
- **A file fetched another way counts.** A first pull is done if `swish collect games` already saved
  the file. A second pull needs a copy fetched once it was due.
- **After a gap, one fetch can serve two pulls.** If a game's first and second pulls are both due, it
  is fetched once. A pull that asks again for a file is settled by the first answer its day has,
  whichever pull fetched it: `done` when the answer was saved, `unavailable` when it was turned down.
- **Deleted files come back.** Every run checks the last 14 days of plans against the archive. To have
  an older day checked, run `swish collect daily --from <day>`.

### The pull log

`ops.pulls` in the database has one row for each planned pull, with its status, tries and last error.
`swish collect daily` loads it when it finishes, and `swish collect load-logs` does it at any time. It
can be rebuilt from the plan files, so a missing or old database never loses a pull. If two pulls ever
carry the same pull ID, the load keeps the first, loads everything else and then fails, naming both.

## The timed run

```
uv run swish collect timed --dry-run     # what is due at this minute
uv run swish collect timed               # fetch it and end. The fetch lane starts this every minute
uv run swish collect timed --watch       # keep going until just after the day's last tip
uv run swish collect plan                # how many of each kind are done, to come or missed
```

Four sources change through the day, so they are asked at set minutes. Their pulls are in the day's
plan beside the morning's, each with the minute it is due:

| Source | Asked | Kept |
| --- | --- | --- |
| Injury reports | One PDF for every quarter of an hour from 9:00 AM to 11:00 PM Eastern. Asked a minute after its time, then again at 2, 5 and 10 minutes while it isn't there. | Every report asked for. |
| Lineups file | Every 5 minutes from 9:00 AM Eastern to the last tip, and every minute from 45 to 10 minutes before each tip. | Only a copy that differs from the last one saved. |
| Referee page | Hourly from 8:45 AM Eastern to the first tip. Until it lists the day's officials it is asked again every 10 minutes. | Only a copy that differs from the last one saved. |
| Transaction log | Once at 4:30 PM Eastern on a game day, beside the morning's pull, so that a move made during the day reaches the 5:00 PM run. Missed if it can't be made by 5:00 PM. | Only a copy that differs from the morning's. |

The times are in `config/collectors.toml` under `[timed]`, and the transaction log's under `[reference]`. A day without games has injury reports only.
The NBA reissues the report through the night too. Those are left out: teams file through the day,
and what little is filed overnight is in the 9:00 AM report.

- **A run never waits.** It reads the plan file, fetches what is due and ends. A failed request is left
  for the next run, and so is a pull whose host can't be asked yet. One timed run works at a time. A dry
  run only looks, so it works beside one and never keeps one from starting.
- **Odds go first**: the game lines, then the props, then the polls and the injury reports. A closing
  snapshot has one minute, and a page that gives no answer takes half a minute to fail. When an odds
  pull comes due while a run is still at the polls or the reports, such as after a night the laptop
  slept through, the run fetches it before it goes on with them. That includes the closing snapshots that
  the run's own game-line call added to the plan. One whose time goes by as well, during a slow call, is
  missed and not paid for.
- **A poll belongs to its minute.** Once the next poll is due, an earlier one that didn't happen is
  `missed`, and `swish collect plan` counts it. The page has been overwritten, so it can't be made up.
- **An injury report can be fetched late.** The files stay on the NBA's server, so tomorrow's
  `swish collect daily` fetches any that today's timed runs didn't. The daily run leaves today's timed
  pulls alone.
- **A report that isn't there** is answered with status 403. Still not there 10 minutes after its time,
  it is `unavailable`: no report was issued at that time.
- **In a lane it leaves the database alone.** The fetch lane runs `collect timed --no-load`, which saves
  the files and the record of tries and never opens the database, so a pull can't wait behind a long
  load. The react lane runs `collect load-logs --changed` each minute, which lists the new files and
  loads the pull log for the days whose plan or record of tries changed. The run also tells its lane
  how many files it saved, so a minute with something in it leaves a line in the run log. So does one in
  which a call was paid for and its answer turned down, and a minute in which the load found something. A
  report that isn't up yet is no failure, and leaves none.
- **`--watch` is for a game day without cron**, such as one in the dev copy. Start it in a Terminal
  window in the morning and leave it. It sleeps until the next pull is due, prints a line for each pull,
  keeps the Mac awake while the lid is open, and ends five minutes after the last tip. Ctrl-C stops it,
  with exit code 130, and starting it again carries on.
- **The referee page has the day's date before it has the officials.** At 8:45 AM it usually shows
  today's date over an empty table, and the table is filled in around 9:00 AM. So a copy is kept once the
  page's NBA section shows the day's date and names at least one official. A copy that doesn't is kept
  under the archive's `_rejected` folder, and the page is asked for again 10 minutes later.

## Odds and credits

```
uv run swish collect timed --dry-run           # what the rest of today's odds would cost
uv run swish collect timed --watch --spend     # a game day, with odds
uv run swish collect daily --spend             # also buys back yesterday's missed labeled snapshots
uv run swish collect credits                   # planned against charged, and each closing snapshot
uv run swish collect credits --date 2026-11-18
```

The Odds API charges credits, so its pulls need leave. **The dev copy plans and fetches no odds unless
`--spend` is given**, and says what they would cost. The live copy always may. The key is in
`settings/config.toml` under `[odds_api]`, outside the repository.

| Call | When | Cost |
| --- | --- | --- |
| Game lines, every listed game in one call | Every 15 minutes from 9:00 AM Eastern to the last tip. 15 minutes before each tip time on the NBA's schedule. 5 minutes and 1 minute before the start time the books give each game. | 3 credits |
| Player props, one call for each game | When its afternoon run is priced, for a game that tips after 5:00 PM: 5:15 PM, or 45 minutes before a tip before 6:00 PM. 15 minutes before its tip, and 1 minute before the books' start. | 1 credit for each market that comes back, at most 17 |
| A past game-line snapshot | The morning after one was missed. | 30 credits |

The times are in `config/collectors.toml` under `[odds]`. The books are the rows marked active in
`database/seeds/market.books.csv`, and the markets are the rows of `database/seeds/market.markets.csv`,
by their group. A planned pull holds its books and markets, so a plan file says what each call costs.

- **The books' start time.** The NBA lists a game on the hour or the half hour. The books usually have
  it start 10 minutes later, and take bets until then. The last two game-line snapshots and the closing
  props are planned around the books' time, which is read from the day's newest saved response that
  lists the game. They join the plan after the first such response, so the morning's plan is two
  snapshots short for each tip time. A game the books never list gets none. A start with seconds in it is
  taken to the minute, so that the last two snapshots keep their full minutes.
- **When the books move a start**, the last snapshots move with it. Of the first 268 games collected
  live, 25 were moved by more than five minutes after they were first listed, one by an hour. The pulls
  at the old time stay in the plan, so such a day has a few more calls. In the last five minutes before
  a start the books set the minute the game really starts, and that moves nothing.
- **Runs are priced 15 minutes after their cutoffs**, once the market has had time to see the news a
  run has read (`docs/decisions/2026-11-30-the-cutoff-and-the-price.md`). The morning cutoff is 10:00
  AM. A game's afternoon cutoff is 5:00 PM, or 60 minutes before its tip if that is earlier, so most
  games are priced at 5:15 PM and a game that tips before 6:00 PM at 45 minutes before its tip. The
  afternoon props are pulled then. Before this change they were pulled at 5:00 PM, from November 22,
  2026, and those files stay as they are.
- **Labeled snapshots** are the ones the backtests and the scoring use: each game's morning and
  afternoon cutoffs, the snapshots 15 minutes after them that those runs are priced against, 15
  minutes before each tip, and the closing one. All but the closing one are on the 15-minute grid for
  a game that tips on the hour or the half hour. A game-line snapshot must be fetched within five
  minutes of its time, and the closing one before the books' start. After that it is `missed`.
- **Buying back.** The next morning's `swish collect daily` buys each labeled game-line snapshot that
  was `missed` from the historical endpoint, as it stood at its time. Prop snapshots and the snapshots
  in between are not bought back. Only yesterday's are, and only for a day whose plan already held
  odds pulls, so a day nobody meant to pay for is never bought.
- **The reserve.** Every response says how many credits remain, and the last count is kept in
  `state/odds_credits.json`. While fewer remain than `reserve_credits`, the snapshots that aren't
  labeled are held back, also when a run's own call took the credits below it. Labeled snapshots and
  props still go out.
- **Props need the game's ID** at The Odds API, which comes from a saved game-line response. The
  game-line call of a minute goes first and each game's prop call follows, a second apart. If the
  game-line call fails, the props of the games listed already don't wait for its next try. A game's props
  are given up as not listed only by a response saved since they came due: the books may have posted the
  game after the one before.
- **A failed call** is tried again after 5, 15 and 30 seconds. A refused key or an empty balance fails
  at once, with The Odds API's own code, such as `OUT_OF_USAGE_CREDITS`.
- **An answer that fails its check** is kept under `_rejected`. If it was charged, it is never asked for
  again and never bought back. One that cost nothing, such as an error page that isn't The Odds API's
  own, is asked for again by the next run, and a labeled snapshot is bought back the next morning.
- **The key never reaches a file.** A request names the settings table that holds the key, and the
  fetcher adds it as the request is sent. It is not in a plan, an archive file, a companion file, an
  attempts file or anything a command prints. An answer that repeats the key, as it is or encoded, is
  not kept. A request with a key follows no redirect, which would take the key to another address.

## The odds backfill

```
uv run swish live collect schedule --season 2025-26         # once for each past season, if it isn't saved
uv run swish live collect backfill odds --dry-run            # every step's calls and credits. Buys nothing
uv run swish live collect backfill odds --from 2026-03-14 --to 2026-03-14   # one day in full, to measure
uv run swish live collect backfill odds                      # the whole purchase, step by step
uv run swish live collect backfill odds --step 1 --season 2025-26           # one step of one season
uv run swish live collect backfill odds --from 2026-10-20 --to 2026-11-22   # this season before live began
```

`swish collect backfill odds` buys past seasons' game lines and player props from The Odds API's
historical endpoints, where a call costs ten times a live one. It runs from the live copy, so the files
land in `data/live/archive` and are bought once. Typed in the working clone without `live`, it refuses
unless `--spend` is given, which is for a day or two while testing.

- **A past day gets a live day's snapshots.** The same code plans both: game lines every 15 minutes
  from 9:00 AM Eastern to the last tip, 15 minutes before each tip, and one minute before the start
  the books gave each game. Only the extra live snapshot five minutes before the start is left out.
  The Odds API keeps a snapshot every five minutes and answers with the latest one at or before the
  time asked for. The answer says which it is, and that time is when its prices were known.
- **The pre-tip snapshot is 15 minutes before the tip.** It was 30 until the first nights of live
  lineups files showed confirmed starters are rarely posted by then. For a game that tips on the hour
  or the half hour both times are on the grid. A game-line snapshot bought at 30 minutes for another
  tip time stays in the archive as one more point on the day's curve.
- **Steps**, in `config/collectors.toml` under `[[odds.backfill.steps]]`, are bought in order, each for
  every season before the next begins: the game lines, standard props at closing, standard props
  before the tip and in the afternoon, alternate props at closing, first-quarter and first-basket
  props at closing, and standard props in the morning. The last is bought only while at least
  800,000 credits remain. `--step 2` buys one step, and can be given more than once.
- **Morning and afternoon props are bought when those runs are priced**, as live: 10:15 AM, and 5:15
  PM or 45 minutes before an earlier tip. Before this change they were planned at 10:00 AM and 5:00
  PM. The one day bought that way, March 14, 2026, keeps those files as extra points, and its props
  at the new times are bought the next time its step runs.
- **Which days.** Without options, the seasons listed under `[odds.backfill]`. `--season` names
  others, and `--from` and `--to` narrow it to dates, in whichever saved seasons they fall. A day the
  live collectors had gets only what it is missing: a pull they saved counts like a past snapshot of
  the same time. That buys the snapshots from before the day's first live one, and the steps the live
  collectors don't have. A day that isn't over is left alone, and so is the day before until the daily
  run has had its day of buying back what was missed.
- **The schedule comes first.** A season's game days and tip times come from its saved schedule, so
  the command names any season whose schedule isn't saved in this copy and stops.
- **The books' start times and the games' IDs** come from the day's own game-line snapshots. The last
  snapshot taken before a game started decides, so when the books moved a start during the day, as
  they did for DEN at LAL on 2026-03-14 (6:40 PM until 1:40 PM, then 8:40 PM), the closing snapshot
  is a minute before the start they settled on. So a day's game lines are bought in two rounds, the
  grid and then the closing snapshots,
  and its props only once its game lines are in. A props step run too early says so and buys nothing
  for that day, and the dry run says for which days and how many of the credits that is. A day the live
  collectors had may never have all of its game lines. There it is enough that one is in from the last
  half hour before each tip. A game the books never listed has no closing line and no props.
- **Nothing is bought twice.** A call is done when the archive holds its answer, so the command can
  be stopped with Ctrl-C at any moment and run again. It keeps no plan files and writes nothing to the
  pull log: the archive's list of files, with each file's snapshot time, cost and `backfill` reason,
  is the record. Game lines are filed under `odds_api/historical_odds` and props under
  `odds_api/historical_event_odds`, in the game date's folder.
- **Charged once.** An answer that fails its check is kept under `_rejected`. If it was charged, it is
  not asked for again. One that cost nothing, such as an error page, is asked for again. An ask The
  Odds API says it has nothing for is written to `state/odds_backfill.jsonl` and not asked for again.
- **The dry run is the check.** `--dry-run` lists each step, and each season within it, with how many
  calls are saved, turned down, not there and still to buy, and what those cost. Game lines cost
  exactly 30 credits a call. A props call costs 10 for each market that comes back, so its figure is
  the most it can cost. Once some are bought, the dry run also says what share of that they were
  really charged. When a season shows nothing to buy, its files match its schedule.
- **Credits.** Every answer says how many credits remain. The command stops before a step the
  remainder doesn't cover, and before a day that would leave fewer than `keep_credits`, which is kept
  for the live snapshots of the rest of the month. Each step is priced again when its turn comes. The
  day's second round is held against the credits too, and so is every call, since the live collectors
  spend from the same credits meanwhile. A run that stops for the credits ends with exit code 1, like any
  other that didn't finish.
- **Pace.** `gap_seconds` is the wait between two calls, 0.1 seconds, and `--gap` changes it for one
  run. The backfill shares the host's lock with the live snapshots, and holds it only while it calls
  and not while it waits. So a live call waits for one backfill call at most, whatever the `--gap`. A call that gets no usable answer, such as one refused for coming too fast,
  is tried again after 5, 15 and 30 seconds, and the next call waits 5 seconds. The run ends at the
  first call that fails every try, and after three answers in a row that fail their check.
- **One at a time.** A second odds backfill in the same environment ends at once with an error, before
  it spends anything. Two would find the same calls to buy and pay for them twice. `--dry-run` works
  meanwhile. The injury and the reference backfill do the same, each for itself.
- **While it runs**, the Mac is kept awake as long as its lid is open. When a deploy begins, the backfill
  ends by itself within seconds and says so, as [the long runs](#running-a-collector-by-hand) all do. Run
  the same command again once the live copy has moved.

## The injury report backfill

```
uv run swish live collect schedule --season 2021-22         # once for each past season, if it isn't saved
uv run swish live collect backfill injuries --dry-run        # every season's days and reports. Fetches nothing
uv run swish live collect backfill injuries --from 2021-10-19 --to 2021-10-19   # one day, to see it work
uv run swish live collect backfill injuries                  # every season from 2021-22 on, oldest first
uv run swish live collect backfill injuries --season 2024-25                    # one season
```

`swish collect backfill injuries` fetches past seasons' injury reports, which the NBA still serves. It
costs nothing, and it runs from the live copy so the files land in `data/live/archive`. The reports are
what the model of who plays is fitted on, and what a backtest reads as of its cutoff.

- **A past day gets a live day's reports**: the ones from `injury_from` to `injury_to`, 9:00 AM to
  11:00 PM Eastern. Until December 22, 2025 the NBA issued one report an hour, named by the hour
  (`05PM`), so such a day has 15. Since then there is one every 15 minutes (`05_15PM`), and a day has 57.
- **Which days.** Each season from the day before its first game, since teams file the day before they
  play, to the day of its last. Without options, every season from `injury_history_from` to this one.
  `--season` names seasons, and `--from` and `--to` narrow it to dates. A day collected
  live is left to the daily run until that has finished with each of its reports, and so is a day that
  isn't over. After that the backfill asks for the reports the live run never got, as on a day the host
  turned the computer away.
- **The schedule comes first.** A season's days come from its saved schedule, so the command names any
  season whose schedule isn't saved in this copy and stops.
- **Nothing is fetched twice.** A report is done when the archive holds it, whether the backfill or a
  live run saved it, so the command can be stopped with Ctrl-C at any moment and run again. It keeps no
  plan files and writes nothing to the pull log. Each file is saved in its date's folder with the
  report's own time as its `slot_at` and the reason `backfill`, so nothing reads its fetch time as the
  time it was known.
- **A report the NBA doesn't have**, as on the days of the All-Star break, is written to
  `state/injury_backfill.jsonl` and not asked for again. `--recheck-not-there` asks for those again too,
  for the days it is run for.
- **Refused is not the same as not there.** The host answers 403 for a report it doesn't have, which is
  also how it would turn a computer away, for hours or for a few minutes. So after every four in a
  row that aren't there, and at the end of any day that had one, a saved report of another day is asked for once
  more, and a second one if the host says it doesn't have the first. If it has neither, the run ends and
  nothing of that day is written down. On a day that had some reports, the others are each asked for a
  second time before that. With no saved report to check by, they are asked for again by the next run.
- **Pace.** One request a second, the host's own rule in `config/collectors.toml`, and `--gap` changes it
  for one run. A request that gets no usable answer is left for the next run and the next request waits
  5 seconds. The run ends after five of them in a row, and after three answers in a row that aren't
  PDFs.
- **Size.** A report is about 96 kilobytes and a PDF doesn't compress. Five seasons come to about
  27,000 files and 2.6 GB, and the dry run gives the figure for what is left.
- **While it runs**, the Mac is kept awake as long as its lid is open. When a deploy begins, the backfill
  ends by itself within seconds and says so, as [the long runs](#running-a-collector-by-hand) all do. Run
  the same command again once the live copy has moved.

## Reference data

```
uv run swish collect plan                                    # today's rosters are among its pulls
uv run swish live collect backfill reference --dry-run       # what the past holds. Fetches nothing
uv run swish live collect backfill reference --season 2025-26   # one season, to see it work
uv run swish live collect backfill reference                 # everything, about 18 minutes
```

The reference collector fetches who is on each team, who coaches it, and what is known of every
player. All of it comes from stats.nba.com and costs nothing.

| File | Call | What it holds |
| --- | --- | --- |
| Team roster | CommonTeamRoster, one for a team and a season | The players, with height, weight, birth date, position and experience, and the coaching staff |
| Season totals | LeagueDashPlayerStats, one for a season | One row for each player who played, with age, games, minutes and totals |
| Draft combine | DraftCombineStats, one for a season | Wingspan, standing reach and the other measurements |
| Draft history | DraftHistory, one call | Every pick since 1947 |
| Player index | PlayerIndex with its history, one call | Every player there has been: position, height, weight, draft slot, first and last year. No birth dates |
| Player details | CommonPlayerInfo, one for a player | One player's details, birth date among them |

- **What a roster is worth depends on when it is asked for.** The probe in `scripts/probe_r1` found
  that a past season's roster is the roster at the season's end. A player traded in February is only on
  the team he finished with, and one who was waived is on none: 41 of the 569 who played in 2024-25.
  The coaches are a later staff still. The Lakers' 2021-22 roster names a coach hired after that
  season, and a coach fired in a season is gone from it. So a past roster gives player details, and
  nothing about who was on a team or coached it on a given night.
- **Live, every morning.** The 30 rosters of the current season are in every day's plan and the daily
  run fetches them, after last night's games. Every answer is saved, changed or not, so the archive
  shows what each roster was on each morning, and a signing, a trade or a new coach is dated by the
  first morning it shows up. A roster can't be fetched as it stood on a past day, so the pull expires
  with its day, and a day that is already over when it is first planned gets none.
- **Once a week.** On the day `[reference] weekly_on` names, Monday, the plan also holds the player
  index, the draft history, the season's combine and, once the season has a finished game, its
  totals. These stay due until they are fetched, so a Monday slept through is made up the next morning.
- **The past, once.** `swish collect backfill reference` fetches the player index and the draft history,
  the season totals and 30 rosters of every finished season from `history_from`, 2010-11, and the
  combine of every season from `combine_from`, 2000-01: 525 files. `--season` keeps it to the seasons
  named. The current season's rosters are left to the daily run.
- **Then the players no roster lists.** A roster is the only one of these files with a birth date
  besides a player's own details. Once every roster and every season's totals are saved, the same run
  counts the players who played and are on no saved roster and asks for each one's details, one call
  each. A run with `--season` doesn't: with rosters missing, nearly everyone would look to be on none. The
  season under way is left out until it is over, since its rosters still change every day.
- **Nothing is fetched twice.** A file is done when the archive holds a good copy, so the command can be
  stopped with Ctrl-C and run again. It keeps no plan files. Each file is saved with the reason
  `backfill`, so nothing reads its fetch time as the time it was known.
- **Where the files go.** `nba_stats/<endpoint>/<season>/<day fetched>/`, with a roster named for its
  team (`LAL_...`) and a player's details for the player's ID. The draft history and the player
  details are about no season and go under `no-season`.
- **Pace and blocks.** The host's own pace, a request every 1 to 2 seconds, and `--gap` slows one run
  down. When the NBA stops answering, the run ends and the same command carries on an hour later.
- **Between two seasons** the NBA hasn't been seen yet. From July the files are asked for the season
  about to start. A roster that comes back with no players is turned down, kept under `_rejected`, and
  asked for again by the next run.

## The transaction log

The rosters say who is on a team, and not when a player joined or left it. A past season's roster is
the one at its end, and a box score lists only who dressed. The NBA's transaction log, the file behind
nba.com's transactions page (`stats.nba.com/js/data/playermovement/NBA_Player_Movement.json`), says
when. One file lists every signing, waiver and trade since July 1, 2015: 10,156 rows when it was first
fetched on November 30, 2026. How the parsers date a roster change by it is in
`docs/decisions/2026-12-01-past-rosters.md`.

- **A row** is one move: its kind (`Signing`, `Waive`, `Trade`, `ContractConverted` or
  `AwardOnWaivers`), its day with no time of day, the team's and the player's NBA IDs, and a sentence
  such as "Utah Jazz signed guard Cam Thomas to a Rest-of-Season Contract." The IDs come as decimals,
  such as `1610612762.0`.
- **A trade** has a row for each player or pick a team received, under the receiving team, with the
  sending team's ID in `Additional_Sort`. `GroupSort` names the deal, such as `Trade 2026016`, so its
  rows can be put together. A pick, cash or draft consideration has no player.
- **When it is pulled.** With the rosters at the start of each collecting day, and on a game day again
  at 4:30 PM Eastern (`[reference] transactions_again_at`), so that a move made during the day reaches
  the 5:00 PM run. The afternoon pull is missed if it can't be made by 5:00 PM. A day without games has
  no afternoon run, so it gets no afternoon pull, and doesn't keep the laptop awake for one.
- **What is kept.** The morning's copy every day, and the afternoon's only when it differs from the
  morning's. Each is filed as `nba_transactions/player_movement/<season>/<day>/`, and its
  `last-modified` header says when the NBA last changed the file.
- **The past needs no backfill.** One copy covers every season from 2015-16. A copy can't be fetched as
  it stood on an earlier day, so a day that is over gets no pull.

## Collecting by hand

These fetch outside the plan: a past season's schedule, or a range of game dates. NBA hosts refuse
cloud machines, so every collect command runs on the Mac. Each has a `--dry-run` that prints what it
would do and fetches nothing.

```
uv run swish collect schedule                 # the current season's schedule
uv run swish collect schedule --season 2025-26   # a past season's, from stats.nba.com

uv run swish collect games --from 2026-11-09 --to 2026-11-15 --dry-run   # the plan
uv run swish collect games --from 2026-11-09 --to 2026-11-15             # fetch it
uv run swish collect games --from 2021-10-01 --to 2026-06-30 --keep-going   # a backfill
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
- **A file the NBA will never have** is not asked for once it is on the list of known gaps. The plan
  counts it apart, as "unavailable at the NBA". See "Files the NBA doesn't have" below.
- **A request that fails** is tried again after the host's waits, while the other files carry on.
  After three failures in a row the host is left alone for an hour: the command ends, says until
  when, and the next run carries on from there.
- **A long run that keeps going.** With `--keep-going` the command doesn't end when a host is left
  alone. It asks again 10 minutes later, then after 20, 40 and 60 minutes while the host is still
  blocked, and starts the waits again once files come through. Each try costs about three refused
  requests. It ends when every file has been tried, at Ctrl-C, or when a deploy begins, and keeps the Mac
  awake while its lid is open. Each block is printed with its time and how many files the run saved
  before it. Only this run asks that soon: every other program, the live lanes among them, leaves the
  host alone for the full hour, or until this run finds that it answers again.
- **What the NBA allows.** On Nov 19 and 20 the NBA blocked the Mac's address at stats.nba.com and
  cdn.nba.com together after 595 to 606 files a run, both at 1 to 2 seconds a request and at 5 to 7.
  It counts requests, so a slower pace only makes each run longer. The lineups file comes from
  stats.nba.com, so on a game day run a backfill overnight and stop it before 9:00 AM.
- **A slower pace for one run.** `--gap 5` leaves at least 5 seconds, and up to 7, between two
  requests to the same host. Only this run is slowed: the settings file and every other program keep
  their own pace. A host's own longer gap still holds.
- **Where it lands:** the live archive when it is run as `uv run swish live collect games`, which is how
  games are fetched for keeps. From the working clone it lands in `data/dev/archive`, dev's scratch
  archive, which is never parsed: look at it with `uv run swish archive status --scratch` and
  `uv run swish archive ls --scratch --date 2026-11-09`.

A week of games is about 50 games and 400 requests, which takes about a quarter of an hour at one
request every 1 to 2 seconds.

## What a collector checks before it keeps a file

| File | Kept when |
| --- | --- |
| Live play-by-play | It is valid JSON for the right game, it has the action that ends the game, and nothing after that action is in a later period or changes the score. The NBA sometimes lists a blank memo, a replay review or a foul at 0:00 after the end. |
| PlayByPlayV3 | It is valid JSON for the right game, its last period is the fourth or a later one, that period has its end entry, and the final score isn't a tie. PlayByPlayV3 has no action for the end of a game, and it sometimes lists a replay review or a last-second miss after the entry that ends the last period. The final score is the highest score in the file, because the end entry now and then carries an old one. |
| Box scores and GameRotation | They are for the right game, and both teams are there with players listed. |
| Live box score | It is valid JSON for the right game, the game is over, and both teams are there with players listed. |
| Schedule | It reads as a schedule for the season asked for, still lists every game the last saved copy has as finished, and lists at least nine tenths as many games in all. A few fewer is normal: a playoff series that ends early drops the games it doesn't need. |
| Team roster | It reads as a stats.nba.com answer with a roster table and a coaches table, it lists at least one player, and every row is for the team and the season asked for. |
| Season totals, draft combine, draft history, player index, player details | It lists at least one player, each with an ID. The totals and the combine are for the season asked for and the details are for the player asked for. A finished season's totals list 300 players or more, the draft history 5,000 picks or more, and the player index 3,000 players or more: asked without its history it lists about 130. |
| Injury report | It is a PDF of more than 4 kilobytes that is there to its end. A real report is 60 to 100. |
| Lineups file | It is valid JSON with a list of games, each with its ID and its two teams. |
| Transaction log | It is valid JSON with a list of 5,000 transactions or more, each with its kind, its day, its team, its player and its description. The log held 10,156 in November 2026. |
| Referee page | It has a section for the NBA's assignments that shows the day's date and names at least one official. A section of another league, such as the G League, doesn't count. |

## Files the NBA doesn't have

A few game files never arrive, however often they are asked for, and a few arrive with something wrong
in them. Four things deal with that: the list of known gaps, the stand-in for a summary, the audit that
finds such files, and the watch that asks again and adds to the list by itself.

**The list of known gaps** names one file of one game in each row, says what kind of gap it is and why,
and carries the day it was last confirmed:

| Kind | What it means | What swish does |
| --- | --- | --- |
| `unavailable` | The NBA has nothing usable for the file, and asking again won't change that. | `collect games` doesn't ask for it, and counts it apart. The watch asks once more every 90 days. |
| `hollow` | The archive holds the file, and nothing, or next to nothing, in it was measured. | It is to be read as missing, not as zeros. The parsers are to leave it out. |
| `partial` | The archive holds the file, and it was measured for part of the game. | Its totals are to be read as missing, not as a whole game's. The parsers are to leave them out. |
| `flawed` | The archive holds the file, and the part its reason names is wrong. | That part is to be read as missing, and the rest can be used. A summary listed as flawed gets the live box score beside it. |

The list has two parts, and a file in either is treated the same:

- **The rows a person listed** are in `database/seeds/ops.source_gaps.csv`. A new row is a one-line
  change to the file and a commit. The first 29 rows were found on Nov 22, 2026, when the whole backfill
  was read, 61 more on Nov 23, when the audit was widened to all eight files, and 18 on Dec 1, when the
  2026-27 games fetched so far were read. Five more came on Jan 1, 2027, when the audit began to look at
  each part of a tracking and a hustle box score.
- **The rows swish listed by itself** are in `_listed_gaps.jsonl` at the top of the live archive. The
  watch adds a line when a week of asking hasn't helped, and a later line when the NBA has repaired the
  file and it comes off the list. Nothing is ever taken out of the file, so it is also the record of
  what was listed when, with the days the file was asked for. A line that a power cut left half written is
  passed over, and the next daily run finds out again what it was to say. Where both parts name a file, the seed
  file's row holds. Dev reads live's file, as it reads live's archive.

`ops.source_gaps` in the database holds both parts. `swish db seed` loads the seed file's rows, and
every daily run, and `swish collect gaps`, makes the table the whole list again. So after a deploy,
which seeds, the rows swish listed are back in the table with the next daily run.

**The watch** is part of the daily run in live, and does nothing in dev. It reads every finished game
of the season with the audit, and a file is open when the archive holds no good copy of it, or holds one
the audit finds something wrong with, and the list has no row for it:

- **It asks again once a day.** Each day's plan gets one pull for every open file the day doesn't already
  ask for, oldest game first, up to 40 a day. Most of what is wrong on the first morning is right within
  a day or two: a hustle box score the NBA hadn't charted yet, a tracking file that wasn't out.
- **It lists a file after seven days of asking.** A day counts when the NBA answered on it, with a copy
  that was saved or turned down, or by saying that it has no such file. The copies are in the archive and
  those answers in the days' records of tries. A request that got no answer doesn't count, and neither
  does a page that isn't JSON, which is a fault of the moment. A day starts at 6:00 AM Eastern, like the
  collecting day, so a run that goes on past midnight asks on one day. The row says what the newest copy has wrong, or why the answers were turned down, and
  on which days it was asked for. From then on the file is a known gap and is no longer asked for.
- **It asks once more every 90 days** for a file listed as unavailable, up to 5 a day. If the NBA has it
  now, the audit looks at the copy. When it is a good one, a row swish listed is taken off the list. When
  next to nothing in it was measured, or a part is wrong, the row is changed to `hollow`, `partial` or
  `flawed`, so its zeros are never read as real. A row a person listed is named in the morning message
  with what to change in the seed file.
- **It never lists many files at once.** When more than 40 files are open, none is listed, and the
  morning message says so. That many at once is a change at the NBA or a mistake in a check, and a
  person should look before the list grows by that much.
- **A corrected rotation brings its box scores along.** When a rotation comes back changed, or first comes
  days after the other files, the box scores with minutes in them (traditional, tracking and hustle) are
  asked for once more by the next run, unless a good copy came with it. Each is asked for again each day
  after that while the answer is turned down, up to the same seven days. Until a good copy has come, the
  parser holds the game: its minutes don't agree. One that is listed as unavailable is asked for once
  more too.
- **It never stops the daily run.** If the watch can't read the season's files, the run says so, plans
  and fetches the day's own pulls without it, and the morning check reports the same failure.
- **It mends what was collected and doesn't backfill.** A game the archive holds nothing of is left to
  `swish collect games`, and the morning message names such games once they are a day overdue.

The numbers are in `config/collectors.toml` under `[gaps]`. `swish collect gaps` shows the files being
asked for again, with the days each has been asked for, and the files swish has listed:

```
uv run swish live collect gaps
```

**The live box score stands in for a summary box score.** When the NBA answers a summary box score with
a blank form, the game's live box score, `nba_live/boxscore`, is fetched in its place. It holds the tip
time, the length, the attendance, the arena, the officials, the score by period and the inactive
players. It lacks the broadcasters, the last five meetings and the season averages. It is fetched once
the archive holds a turned-down copy of the summary and no good one, or the list has a row for the
summary, such as one whose duration is 0:00: by the next `collect games` over the date, or by the next
daily run, which adds the pull to the day's plan. That holds for any game of the season, so a summary
swish lists after a week of asking gets its stand-in the next morning. It is not fetched for any other
game.

**The audit** reads the saved files of a range of dates and fetches nothing. In dev it reads the live
archive, which is the archive of record:

```
uv run swish collect audit --from 2021-10-01 --to 2026-06-30         # what is new
uv run swish collect audit --from 2021-10-01 --to 2026-06-30 --all   # and what the list already has
```

It reads all eight of a game's files and holds each against the traditional box score, or against the
least a whole game has:

| File | What the audit finds |
| --- | --- |
| Traditional box score | A team total that isn't the sum of its players', or team minutes that aren't its players' minutes. |
| Both play-by-plays | A final score other than the box score's, from a file cut short in a way its check missed or one the NBA got wrong. |
| Rotation | Stints whose on-court time isn't five players for the length of the game, or that credit a team with other points than the box score's. |
| Summary box score | A score other than the box score's, scores by period that don't add up to it, no duration, or no officials. |
| Tracking box score | A team under 12 miles, 250 touches or 150 passes. |
| Hustle box score | A team under 15 contested shots, or every hustle statistic zero. |
| Matchup box score | A team whose matchups cover under 60 minutes. |

The least a whole game has is set well under the lowest of the 6,675 games of 2021-22 to 2025-26 that
were measured in full: about 15.3 miles, 294 touches, 209 passes, 23 contested shots and 75 minutes of
matchups. A total under one of them was measured for part of the game at most. The audit also holds the
list against the archive: a file listed as unavailable that the archive now has, and a file listed with
something wrong that it finds nothing wrong with.

A finding the list has a row for is known. One it has no row for is new. The audit also names the files
the archive holds no good copy of: one by one for a game it holds other files of, and as a count with
the command that fetches them for games it holds nothing of. The command ends with exit code 1 while
something is new or missing. In live the watch deals with both, so nothing needs doing unless a file
should be listed sooner than a week of asking allows: then add a row to the seed file. Run the audit
after a backfill.

Each morning the chain's check step runs the audit over the season's games so far, as the `game_files`
item of the health summary. The item is quiet while the watch is asking for a file again. It is a
warning, and the morning message carries its line, when:

- a file was added to the list since the last morning's check, which is said once and needs nothing;
- a row a person listed no longer holds, until the row is taken out of the seed file;
- finished games older than last night's have no files at all, with the command that fetches them;
- more files are open than the watch takes on, or files have had their days of asking and weren't
  listed, with the audit command that lists them.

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
- **Pace:** the gap is counted from the end of the last request, whichever program made it. A turn waits
  it out without the lock, so a program that waits long never keeps another from its call.
- **A longer gap for one run**, as `--gap` gives, is counted from that run's own last request. Other
  programs call the host at its own pace meanwhile.
- **Stopping:** after the set number of failed pulls in a row, a turn raises `HostStoppedError` at once
  until the stop is over. Nothing sleeps through a stop. The first pull that works after it clears the
  stop. A program can be handed the end of a stop it made itself, to ask again sooner than the others, as
  `collect games --keep-going` does.
- **Retries:** `retry_at` only says when. The fetcher decides what to do in the meantime.
- **The values** for each host are in `config/collectors.toml`, taken from the design's "Pace, retries and
  blocks" table. A host with no table there is refused.

## Running a collector by hand

Every collector is a `swish collect` command that a person can type, and cron uses the same commands.
These rules hold for each one as it is built:

- **Safe to run twice.** A pull that is done is never fetched again.
- **Stops and resumes.** A run that is stopped picks up where it left off, so the backfill can be started
  by hand on as many nights as it takes. Ctrl-C ends one with exit code 130 once what it saved is listed
  in the database, and the Mac may sleep again.
- **Makes way for a deploy.** A deploy waits two minutes for the live programs to end. The runs that take
  hours, which are the backfills, `collect games` and `collect timed --watch`, look for its hold at every
  wait, at most 15 seconds apart. When one finds it, it ends with exit code 1 and says to run the same
  command again after the deploy.
- **A dry run first.** `--dry-run` prints the plan and its Odds API credit cost, and fetches nothing.
- **Dev by default.** A command typed in the working clone writes to `data/dev`, whose archive is a
  scratch space that is never parsed. A backfill, and anything that spends credits, is run from the live
  copy so its files land in the archive of record, as `docs/decisions/2026-11-17-paid-pulls-land-in-live.md`
  and `docs/decisions/2026-12-01-one-archive-of-record.md` explain.
