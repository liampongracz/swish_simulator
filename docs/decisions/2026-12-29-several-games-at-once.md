# Several games at once

Decided 2026-12-29 from Liam's review of the live system, before the live runs go to stage 3. It changes
how the run lane's job works through the queue. What a run is, and the queue itself, are as they were in
[the run queue](2026-12-19-the-run-queue.md).

## The problem

The job took one request at a time from its first visit to the database to its last. On 2026-12-23, a day
of 15 games, the morning's runs were due at 10:02:07 and the last one started 13 minutes later. It was
taken about 14 minutes and 54 seconds after the cutoff, and at 15 minutes it would have been missed. The gate
for live wants every scored run started within five.

Measured on the laptop for the 197 scored runs from 2026-12-20 on, at stage 2:

| Part of a run | Median |
| --- | --- |
| The visits to take it and build its features | 8 s |
| The simulation | 35 s |
| Keeping it, pricing it and closing it | 2 s |

And about 50 seconds went by before the first of them. The react lane asks for the runs a few seconds into
a minute, and the run lane had looked, found nothing and ended a few seconds before.

## Games side by side, and not the blocks of one game

The review offered two ways to use the laptop's cores.

- **Play one game's five blocks at the same time.** It was the first choice there, on the reading that a
  29-second stage 3 run would take 7 or 8. It would take about 15. A run plays four pilots before its
  blocks, 1,000 games each, and each pilot is corrected by the one before it, so they can only follow each
  other. They are a third of the run's time. Playing them in parts would change the numbers of every run
  since the sign-off. And everything around the simulation would still wait its turn, so by the figures
  above the last of fifteen games would start after about six minutes.
- **Play several games at the same time.** This is what was built. A simulation reads no file and never
  opens the database, so it can be handed to another process whole. No line of the simulator changed, and
  a run gives the same games whoever plays it.

What is given up is that one run alone is no faster. A what-if run or a late scratch still takes its
half minute.

**Four at once.** Stage 3 on the laptop, on 2026-12-29, with other programs busy:

| Games at once | One simulation | All of them back after | Time for each game |
| --- | --- | --- | --- |
| 1 | 29 s | 29 s | 29 s |
| 3 | 33 s | 35 s | 12 s |
| 4 | 36 s | 38 s | 9 s |
| 5 | 43 s | 45 s | 9 s |
| 6 | 46 s | 49 s | 8 s |

Past four the processes mostly slow each other down, and the other lanes and the person at the laptop
need a core too. `games_at_once` in `config/jobs.toml` is the number, and 1 is the job as it was.

## How it works

- **The job does everything but play.** It takes a request, builds its features and hands the game over
  (`swish.scheduler.crew`), and takes the next while there is a place free. When a game has been played
  it keeps the run, prices it and closes the request. So there is still one program with one visit at a
  time, and the order of the queue holds.
- **A game with a run under way isn't taken again until that has ended.** Its next news run is skipped if
  nothing has changed since its last run, and that can't be told while the last run is being made.
- **A shadow run waits until every scored run that is due has started.** Before, it was played right after
  its own run, and a few overrides on a full slate would have pushed the last games past five minutes. News
  waits for the shadow runs in turn. The request stays open until its shadow run is priced.
- **The processes start afresh and end with the job.** They start with the first game, so a minute with
  nothing to run starts none. A lane at its time limit ends at once and tells nobody, so each process
  watches for the job's end by itself. A process that is stopped from outside, as when memory runs out,
  takes the others' games with it. Each of those is played once more before its run fails.

## Around a cutoff

- **An idle job stands by.** From a minute before a scored cutoff until its runs are in the queue, a job
  that finds nothing to do doesn't end. It looks at the queue's file every two seconds, for
  `stand_by_seconds` at most, so it has ended before cron's next start. It holds no database meanwhile.
- **The slate is built in one visit.** Most of a build reads the past games of every player rostered on the
  date, which is the same for all of its games. The first scored run of a cutoff now builds the others'
  features too, through the same reader, as the backtests always have, and each is read back from its file
  when its own run is taken. It goes on to other games for ten seconds at most, so the visit isn't much
  longer than one build was. A build took 4 to 7 seconds on the laptop, and fifteen of them took
  the database for over a minute.
- **Tomorrow's news waits for today's cutoffs.** News is taken by tip, so today's games already went
  first. But just before a cutoff, with nothing else to do, the job would start on tomorrow's and have its
  places full when the runs came due. Now a news run of a later day's game waits while a cutoff's runs are
  still to be asked for.
- **`news_days` stays at 2.** The review offered 1 as another way to thin the queue. It is also how far ahead
  an override asks for a run and the override page looks, and with 1 tomorrow evening's games would have no
  run until this evening. By the figures here the last of a burst of 15 news runs now starts after about
  three minutes, where on 2026-12-22 one waited 16.
- **Two limits for a wait.** `scored_wait_minutes` is the gate's 5 minutes and `queue_wait_minutes` is now 15,
  for news runs. The alert and the health summary use both.

## What it gives

A morning of 15 stage 3 games, played through the real job, queue, processes, simulator and pricer on a
4-core Linux machine, with made-up games and the builds replaced by waits as long as the laptop's: every run
had started 2 minutes and 44 seconds after it was due, and all were priced after 3 minutes and 36 seconds.

That counts from when the runs are due, as the health summary does. They are due once the cutoff's files are
read, which was two minutes after the cutoff on 2026-12-23 and 2026-12-27. Counted from the cutoff itself the
last start is close to five minutes. If the gate is to be read that way, the two minutes before are the
place to look.

**Still to see on the laptop:** the first big slate after the deploy. The run log's line for `projection_runs`
and the `runs` item of the next morning's health summary, which now gives the longest wait of a scored run
by itself, say how it went.

## The morning update reads the copy

The bulk lane's one long hold of the database, 49 to 58 seconds each morning, was the daily update working the
week's fits out. The update made the working copy when it was done. It now makes the copy first and builds
from it, so the database is held for moments. The copy holds everything the update reads, and `--no-copy`
still builds from the database itself.
