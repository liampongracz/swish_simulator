# The scoring slice

Decided 2026-12-05, while building feature builder step FB4: a thin slice of scoring, enough for the
baseline's steps to be tested as they are built. The design is the Backtest and scoring tab. This
slice has its walk by game date, the naive references, error and log loss, and the comparison of two
versions by resampling game dates. These are the choices made. The code is in `swish.backtest`.

Nothing here was measured on real data. The slice is tested on a week of made-up games checked by
hand, and was timed on a made-up season. Its first run on real dates is still to come, in dev.

## The shape

- **A projector** is anything that takes the feature builder's reader and a date's games and gives
  projections: a target, a number, and the player it is of. A naive reference is one. So is each model
  to come, which will build a game's context and project from it.
- **`walk`** goes through the dates in order. For each it opens the reader at the run's cutoff, hands
  the projector the day's games, and only then reads what happened. It gives back each projection
  beside its result.
- **A loss** turns such a row into a penalty: absolute error for a number, log loss for a probability.
- **`compare_by_date`** sets two versions against each other.

## Choices

- **A projector is handed the reader and never the connection.** A reference's statements go through
  `Known.rows`, which refuses any that name a table, so a reference reads only what was known at the
  cutoff, by the same rule as a feature. The games to walk and their results are the harness's own to
  read.
- **The cutoffs are the design's.** Morning: 10:00 AM Eastern. Afternoon: 5:00 PM, or 60 minutes
  before the tip if that is earlier. Pre-tip: 15 minutes before the tip. A date's games that share a
  cutoff are handed over together.
- **The targets** are a player's minutes and his seven box score counts (points, rebounds, assists,
  threes, steals, blocks, turnovers), and a game's margin and total. The margin is the home team's.
  Overtime is in both, as the markets settle them.
- **A player target is scored over the players who played.** A projection of a player who then didn't
  play is left out, as a bet on him would be void, and counted. Whether he plays is its own target,
  scored by log loss in step 1.2. A player who played with no projection is counted as missing, so a
  version can't look better by projecting only the players it is sure of.
- **Two versions are compared on the rows both projected.** The rest are counted as unpaired. The
  difference is the new version's mean loss less the old one's, so below zero the new one is better.
- **Whole dates are resampled**, 2,000 times as the design sets, from a fixed seed, so a comparison
  comes out the same each time it is run. A resample's difference is over the rows of the dates it
  drew, which keeps a busy night's weight. The range reported is the middle 90 percent, and the share
  of resamples in which the new version had the lower loss is what the design's 95 and 99 percent
  rules will read.
- **A probability is held a millionth away from 0 and 1** before its log is taken. A model that says
  never and is wrong then pays 13.8, not a number without limit.
- **Only the regular season is walked unless asked.** The playoffs have their own rotations and are
  scored as a segment later.
- **The season held back is refused.** A walk whose dates reach into 2025-26 stops unless it is told
  the stage is finished. The season is a constant in `walk.py` for now. It belongs in a settings file
  with the experiment log, and moves on when 2026-27 is complete.

## The naive references

- **Season average**: a player's mean minutes and counts in the games he played this season, with any
  team. No preseason.
- **Last five**: the same over the last five games he played, of any season. On opening night those
  are last season's. The design calls this the harder of the two to beat.
- **League average**: for a game's margin and total, the mean home margin and total of the season's
  finished games so far. Until the season has 100 of them, about two weeks, last season's stand in.
  One season's average total can be several points from the next, and a reference from ten games
  would be too easy to beat.

Each projects only the players on either team's roster as it was known at the cutoff, from
`known_rosters`. A reference doesn't know tonight's box score any more than a model does.

## What was checked

- **By hand:** a week of five games. One player's season average goes 30, then 32, then 30 against
  the 34, 26 and 32 minutes he played. With another's one game the mean miss is 4.0 minutes and the
  bias -1.0. The league's averages for margin and total match the sums written in the test.
- **A model against itself gives zero:** difference 0, range 0 to 0, and it wins in no resample.
- **A comparison done by hand:** two dates, where the four ways to draw them give -1, -1/3 twice and
  +1. The range is -1 to +1 and the new version wins in three draws of four.
- A result isn't used until the morning after its game. A player the roster learns of after the
  cutoff isn't projected. A statement that names a table is refused.
- On a made-up season of 1,300 games the three references took 10 to 14 seconds each to walk, and a
  comparison of 38,000 rows a sixth of a second.

## Left for later steps

- **The tables and the files.** `output.backtest_runs` and `output.backtest_scores`, the per-game
  scores as Parquet, and the experiment log. This slice prints what it finds and writes nothing.
- **The other scores:** CRPS, coverage of the 50 and 80 percent ranges, calibration, and everything
  against the market.
- **Segments:** minutes tier, games with a regular out, point in the season.
- **Refitting on Mondays.** No fitted model exists yet. Step 1.1 brings the first.
- **The reference for the chance of playing**, a single league rate by status, with step 1.2.
