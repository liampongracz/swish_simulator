# The residual audit and the drift alarm

Decided 2026-12-30, from Liam's plan for step 5 of the post-pricer roadmap. This is its first part (5A):
the audit and the alarm the Backtest and scoring tab asks for, the scores of the overrides by type and
source, and the Performance and Audit pages that show them. There is no migration.

## Where it runs

- **Both are the end of `swish backtest live`**, step 5 of the morning chain, over the days it has just
  scored. An error in either fails the step, so the lane tries again. Nothing it had written is lost by
  that: every part writes in place of what it had.
- **The command makes the working copy again when it is done.** The Performance and Audit pages read
  that copy. The update step makes it before the scoring, so without this the pages would show the scores
  of the day before until the next morning.

## The audit

- **One run a game**: the pre-tip run, or without one the afternoon run, or the morning run. It is the
  newest of its cutoff that passed its checks, and one with inputs out of date is passed over. The three
  runs miss the same players, and would say so three times.
- **What is looked at**: the margin, the total, and for each player who played his minutes, points,
  rebounds, assists, threes, and points, rebounds and assists together.
- **What is flagged**: a miss of 2.5 standard deviations or more, of the simulated games. A statistic
  whose standard deviation is under 0.75 also has to be missed by 3 or more. A player expected to make 0.3
  threes who makes two is three deviations off, and it means nothing.
- **Structural or shooting, for a player.** Minutes, rebounds and assists are structural. A miss of points
  or threes is structural where his minutes were 1.5 standard deviations off, or his shots 35% off on the
  same side as the miss. For his threes the shots are the threes he took: he can take twice as many of them
  on his usual number of shots, and that is a change of role. Otherwise he took about the shots he was
  expected to, and it is shooting.
- **Structural or shooting, for a game.** Each team's points are set against what its own shots would have
  brought at the shares it was expected to make. Where at least half of the miss is points made or lost on
  those shots it is shooting. The rest is the shots themselves, which the pace, the turnovers, the rebounds
  and the fouls decide. A run with no projected shots is judged by the possessions, and one with neither is
  structural, so that somebody looks at it.
- **What a person wrote is never touched.** The last three days are audited again each morning, so a
  corrected box score changes a flag's numbers. The reviewed mark and the note aren't among the columns it
  updates. A flag that no longer holds is deleted, unless it was reviewed or has a note.
- **The mark and the note are written by `swish.db.audit_notes`**, since the UI may not import the
  backtest. A miss that isn't flagged any more says so and saves nothing.

## The drift alarm

It reads the files the scoring keeps of each day, over the 30 days before today, and leaves what it finds in
`state/drift.json`. The health summary and the Performance page both read that file, so the figures are
worked out once.

| Check | Read on | Warns | Fails |
| --- | --- | --- | --- |
| Closing line value of the flagged bets | 30 bets with a close | Below zero | The middle 90% of the resamples is below zero, on 5 dates or more |
| Coverage of the middle 50% and 80%, for minutes, points, rebounds and assists | 200 player-games | More than 5 points off | More than 7 points off |
| Bias of the margin, the total and the players' minutes | 30 games | More than 2.5 standard errors from zero | Never |

- **A game counts once**, at its last cutoff, and for the bias its players' misses are averaged first. The
  misses of one game go together, and counting each would make the standard error far too small.
- **The bets count from `live_test_from`**, as the live test does.
- **Too few results is ok**, and says how many there are: "Gathering sample (12/30 bets, 85/200
  player-games, 4/30 games)." Of the checks that wait for the same thing, the one with the fewest is said.
  The first weeks of a season would otherwise open with an alarm.
- **It is an item of the health summary**, `drift`. It warns too when the file is three days old, since
  then the scoring has stopped.
- **Every statistic's coverage has the same target**, which holds since each result is placed among the
  simulated games, below.

## Placing a result among the simulated games

The first morning the alarm ran, it failed on the assists: the middle 80% held 72.1% of 1,748 results from
December 19 to 29. Nothing was wrong with the model. Liam's plan has the finding and the fix, in section 7.

- **What went wrong.** The scoring had only each run's stored percentiles, and counted a result on the end
  of a range as half inside. In two of three player-games the 10th percentile of the assists is 0, and
  there is nothing below 0, so a night without an assist should count as more than half in. A calibrated
  run reads about 72 to 74% that way. The first version of this note left five points of room for whole
  numbers, and had the error on the wrong side: it expected them to read high.
- **What is done now.** `swish backtest live` reads the simulated games kept in the run's folder. A result
  has a stretch among them, from the share of games below it to the share at or below it, and what counts
  is how much of the stretch is between the 25th and 75th percentiles, or the 10th and 90th. That is what
  `swish backtest simulator` comes to on average, which draws a point of the stretch at random. Nothing is
  drawn here, so a day scored again says the same. For a calibrated run it averages 50 and 80 percent
  exactly, whatever the statistic, one that is nearly always 0 too.
- **The live runs are calibrated by it.** On those same 80 games, as the plan has them:

  | | Middle 50% | Middle 80% | Middle 80% by the percentiles |
  | --- | --- | --- | --- |
  | Minutes | 51.4% | 80.0% | 79.9% |
  | Points | 50.6% | 80.2% | 78.6% |
  | Rebounds | 51.4% | 81.8% | 78.9% |
  | Assists | 49.1% | 78.3% | 72.1% |

- **The percentiles stay as the fallback**, for a run whose folder is gone, and the command says how many
  runs that was. The tidy job deletes what-if and news runs and never the run of a cutoff, so it should
  be none.
- **The files of the days scored before keep the old figures** until they are scored again:
  `swish backtest live live --days 14` on 2026-12-30 reaches back past the first of them.

The same morning's warning, that the totals ran 5.68 points high, is no such artifact. The plan tracks it,
and nothing is changed for it here.

## The overrides by type and source

The files of `swish backtest live` already had a row for each override and statistic. They now give
segments of `live` as well: `override=all`, `override_type=...` and `override_source=...`, each with a
statistic. `scored` is how many overrides there are, `gain` how much closer to what happened the run with
the override was, in the statistic's own units, and `win_rate` how often it was closer, of those that moved
the projection. The game's margin and total are counted once for a game, however many overrides it had.

## The pages

- **Performance** shows every live day as one, or any recorded backtest, beside the one it was compared
  with. The two past seasons' figures are written in `ui/confirmation.py`, since those backtests are in the
  development database and the live app can't see it.
- **The chart has a bar for each day and one line for every day so far**, each day weighed by its bets, so
  the line ends on the scorecard's own figure.
- **Audit** opens on the day picked, or on the last one before it with a finished game, and says which.
  The games come from the working copy. The flagged misses come from the live database, so a saved note
  shows at once.
- **"Enter override" opens the form** on the next game of the player's team now, with him chosen. A
  player whose team has no game on the schedule has no link.
- **On the Slate**, a click on the result of a finished game opens its audit, and one on anything else in
  the row opens the game.
- **The Overrides page** gives a type or a source its scores once 30 of it have been scored, and its count
  until then. It lists a player or a team with the same type of override saved three times or more.
  Withdrawn and replaced entries aren't counted.

## How it is checked

- `tests/backtest/test_audit.py` and `tests/backtest/test_drift.py`: what is flagged and why, what a
  second audit leaves alone, and each line of the table above.
- `tests/ui/test_performance_and_audit_queries.py` holds the page's choice of a game's run to the
  audit's, over games with stale, failed and unnamed runs.
- `tests/ui/test_performance_and_audit_pages.py` opens both pages with nothing stored, with half of it and
  with all of it, and saves a note.

## Still to do

- **Look at the first weeks of flags.** The thresholds of 1.5 deviations, 35% and one half are judgment,
  and no season has been audited with them.
- **Set the coverage targets from development** once the live figures say whether the whole numbers need it.
