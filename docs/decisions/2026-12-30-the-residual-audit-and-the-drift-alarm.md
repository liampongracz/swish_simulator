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
- **The points' coverage is read as the others are.** Points, rebounds and assists are whole numbers, and
  a range of few values holds more than its share. Five points off leaves room for that, but a season's
  results have to show it does. If a check warns for that alone, its target should become what
  development had.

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
