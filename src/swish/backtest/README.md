# swish.backtest

The harness, scoring, reports and the residual audit.

- Design: [Backtest and scoring](https://docs.google.com/document/d/1dSMqilE7oqz1ozIgC_x8L93159iwZ1p5DiAaTuVWcJY/edit?tab=t.eg2d4o5hyhjz)
- May import from: common, db, features, models, overrides, simulator and pricer.

**Status:** a thin slice, built as step FB4 of the feature builder so the baseline's steps can be
tested as they land. It walks past dates one at a time, scores the naive references and the baseline,
and compares two versions by resampling game dates. A game's margin and total are also set against
the closing line, and each player's chance of playing against who was available. It writes nothing: the tables, the saved scores, the experiment log and the scores
against the market's probabilities are still to come. The choices made are in
[the scoring slice](../../../docs/decisions/2026-12-05-the-scoring-slice.md),
[the team anchors](../../../docs/decisions/2026-12-05-the-team-anchors.md) and
[who plays](../../../docs/decisions/2026-12-05-who-plays.md).

## How it works

```python
from swish.backtest import absolute_error, compare_by_date, walk
from swish.backtest.references import last_five, season_average
from swish.backtest.walk import AFTERNOON, MINUTES
from swish.db import read_copy

with read_copy(runtime.paths) as db:
    old = walk(db, first, last, AFTERNOON, season_average, [MINUTES])
    new = walk(db, first, last, AFTERNOON, last_five, [MINUTES])
compared = compare_by_date(new.of(MINUTES), old.of(MINUTES), absolute_error)
compared.difference  # below zero: the new version is better
compared.wins  # the share of 2,000 resamples of the dates in which it was
```

- **A projector** takes the feature builder's reader and a date's games and gives projections. It is
  handed the reader and never the connection, so it reads only what was known at the cutoff. The
  naive references are projectors, and each model will be one.
- **`walk`** goes through the dates in order. For each it opens the reader at the run's cutoff, hands
  over the day's games, and only then reads what happened.
- **Who is scored:** for a player's minutes and counts, the players who played. One projected who
  didn't play is left out and counted. One who played with no projection is counted as missing.
- **Two versions are compared on the rows both projected**, and whole game dates are resampled 2,000
  times from a fixed seed, since one night's rows rise and fall together.
- **Several projectors can walk together.** `walk_each` hands each date's games to all of them
  through one reader, so what the reader remembers is worked out once. Trying many settings of one
  feature's numbers is one such walk.
- **The baseline is a projector** too: `baseline(registry)` builds each game's context through the
  walk's reader and gives what `swish.models` makes of it.
- **Whether a player was available is a target of its own**, `available`. Its result is 1 or 0 for
  every player on a team's list in the box score, played or not, and its projection is a
  probability, scored by log loss. `chance_of_playing(registry)` gives the feature builder's chance
  for each rostered player, and `league_rate(registry)` one rate for everybody. `calibration` sets
  the chances given against how often those players were available, band by band.
- **The closing line is read after the walk**, as the results are: for each game, the spread and the
  total most books posted in its closing snapshot.
- **The season held back, 2025-26, is refused** unless the walk is told a stage is finished.

## The commands

| Command | What it does |
| --- | --- |
| `swish backtest references --from 2024-10-22 --to 2025-04-13` | Scores the naive references over a stretch of past dates: each rostered player's minutes and box score counts by his season average and by his last five games, and each game's margin and total by the league's average. Says the mean absolute error and the bias of each, and whether the last five beat the season average. `--run` picks the morning, afternoon or pre_tip cutoff. It reads the working copy, so run `swish db copy` first. Writes nothing. |
| `swish backtest baseline --from 2024-10-22 --to 2025-04-13` | Scores the baseline over a stretch of past dates. So far that is each game's margin and total, from the team anchors. Says the mean absolute error and the bias beside the league average's and the closing line's, and whether the baseline beat each on the games both have. Takes `--run` as well, reads the working copy and writes nothing. |
| `swish backtest availability --from 2024-10-22 --to 2025-04-13` | Scores the chance that each rostered player is available: that he plays, or sits by the coach's decision. So far the chance is the league's rate for his injury status. Says its log loss beside that of one league rate given to everybody, whether it beat it, and a table of the chances given against how often those players were available. Takes `--run` as well, reads the working copy and writes nothing. |
| `swish backtest tune I1 --from 2022-10-18 --to 2025-04-13 --k 8,15,30` | Scores the baseline under each setting of one feature's numbers: every combination of the half-lives (`--half-life 10,20,40`, where `none` is no decay), the values of k (`--k`) and the feature's other tuned numbers (`--set offseason_games=6,12,24`), with the registry's own setting among them. Lists the margin and total error of each from the best, by `--by margin` or `--by total`, and compares the best with the registry's. Changes nothing: a better setting goes into `config/features.toml` by hand. The season held back is always refused. |

## The modules

| Module | What it holds |
| --- | --- |
| `walk.py` | `walk`, and `walk_each` for several projectors through shared readers, the runs' cutoffs, the targets, and reading what happened. |
| `scoring.py` | The losses, `calibration` and `compare_by_date`. It reads nothing. |
| `references.py` | The naive references: season average, last five, league average. |
| `baseline.py` | The baseline as a projector. |
| `availability.py` | The chance of playing as a projector, and one league rate as its reference. |
| `tune.py` | A registry for each setting of a grid of one feature's numbers. |
| `market.py` | The closing spread and total of each game, as a reference. |
| `queries.py` | Every SQL statement: the harness's own, the closing lines', and the references', which name only the reader's views. |
| `cli.py` | The commands. |
