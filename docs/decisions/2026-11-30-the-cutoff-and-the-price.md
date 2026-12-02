# The cutoff and the price

Decided 2026-11-30, in the design inspection before the parsers are built. It applies to every parser
that stores a known-at time, the feature builder's point-in-time queries, the leak tests, the pricer and
the backtest harness. Nothing is built for it yet.

## The problem

The design had the feature builder use rows "whose known_at is before the cutoff". The 5:00 PM run is
meant to use the 5:00 PM injury report, whose known-at time is exactly 5:00 PM, so a strict comparison
drops the run's own report. Measuring the times in the archive turned up three more things:

- A file's fetch time says little about when its contents were known.
- No odds snapshot's own time ever equals a cutoff, so "the snapshot at the cutoff" needs a rule.
- A run that has read a report is priced against odds from before the market could see that report.

## The decision

1. **At or before.** A run sees a row when the row's known-at time is at or before the run's cutoff.
2. **An injury report's known-at time is the time printed on it**, at the top of the PDF. It is not the
   fetch time, and not the time in the file name.
3. **An odds snapshot is found by the time its pull was made for**, its `slot_at`. Its own time, the
   fetch time of a live response or the time the API gives a bought one, is stored beside it. A live
   snapshot counts for its slot only when fetched within 5 minutes after it.
4. **A morning or afternoon run is priced 15 minutes after its cutoff.** That pricing decides the run's
   flags and is the one scored. The price at the cutoff is kept beside it for comparison. Liam chose
   this on 2026-11-30. The pre-tip run is unchanged.
5. **The leak tests include the boundary.** A report timed exactly at the cutoff is used, and one timed
   a second later is not. A live scored run and a backtest at the same cutoff read the same report.

## The evidence

From the live archive, 22 to 30 November 2026, and the 2025-26 odds bought so far.

- **Injury reports.** All 843 live reports were posted 3 to 18 seconds after their printed time, by the
  `last-modified` header (median 4). The collector fetched them a median 17 minutes after, and 516 more
  than 5 minutes after, because the laptop was often asleep.
- **Live odds.** 215 game-line pulls were fetched 1 to 243 seconds after their slot (median 3), and 199
  within a minute.
- **Bought odds.** All 1,500 sampled snapshots are stamped 1 to 5 minutes before the time asked for.
  The API keeps one about 37 seconds past each fifth minute, so the 5:00 PM snapshot is from 4:55:37.
- **Price before the news.** A backtest's 5:00 PM run would read the 5:00 PM report and be priced
  against odds from 4:55:37. Live, the snapshot is fetched about two seconds before the report is
  posted. Either way the run would be scored at a price nobody could have bet on that report.
- **How often it matters.** In 2025-26, about 1 game in 100 moves 2 points of win probability or more
  within a 15-minute window during the day. Those are the games a model that has read the report would
  flag.

## Settled: the hourly reports came out at half past

Until December 22, 2025 the NBA issued one report an hour and named it by the hour, such as `05PM`. The
backfill gives such a file the top of the hour as its `slot_at`. The reports came out 30 minutes later.

- **What suggested it.** In those weeks, 1.30% of game-windows starting at half past moved 2 points of
  win probability or more, against 0.35 to 0.71% for the other three quarter hours. Once reports come
  every 15 minutes the four are level, at 0.64 to 1.00%.
- **What settled it, on 2026-12-01.** The backfill saved two days, October 19, 2021 and November 12,
  2025, 15 reports each. Every one of the 30 files is printed 30 minutes after the hour in its name: the
  file named `05PM` reads "Injury Report: 10/19/21 05:30 PM". Its `last-modified` header is 1 to 2
  seconds after the printed time on the first day and 4 to 7 seconds on the second.

So the rule above is the one that matters: the known-at time is the time printed on the report. Reading
it from the file name or from `slot_at` would leak 30 minutes into every backtest before that date.
Before December 22, 2025 the 5:00 PM run's newest report is the 4:30 PM one, and the 10:00 AM run's is
the 9:30 AM one, so the prices at 10:15 AM and 5:15 PM come 45 minutes after the report and not 15.

## What it changes in the design

- "Before the cutoff" becomes "at or before the cutoff" in the Features, Schema, Backtest and
  Components tabs.
- `pregame.injury_reports.report_at` is the printed time.
- `market.odds_snapshots` gets `slot_at`, and `snapshot_at` is the time the prices were known.
- The morning and afternoon runs are priced against the 10:15 AM and 5:15 PM snapshots.

## Left for the collectors

- The snapshots 15 minutes after the morning and afternoon cutoffs become labeled ones, so they are
  never held back and a missed one is bought back.
- The afternoon prop pull moves from 5:00 PM to 5:15 PM, live and in the backfill. Game lines need
  nothing new, because the 15-minute grid already has both times.
