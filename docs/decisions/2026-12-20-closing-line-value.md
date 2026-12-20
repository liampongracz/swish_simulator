# Closing line value

Decided 2026-12-20, building step 2 of the post-pricer roadmap from the design's Backtest and
scoring tab ("Scoring against the market", "Cutoff times" and "Live tracking"): every priced side
scored against the closing line and against what happened, past seasons replayed at the three
cutoffs, the ways of choosing bets set side by side, and the live runs scored each morning. Each
choice below is where the roadmap and the design left room.

The code is `swish.backtest.bets` (the scoring, which reads nothing), `clv` (the close and the
results read from the database), `edges` (the replay), `live` (the morning's scoring), `record` (the
tables and the files) and `bets_report` (what the commands print); the commands `swish backtest
edges` and `swish backtest live`; migration 0024; the job `morning_chain.score`; and, outside the
backtest, `price_reference`, `reference_snapshots` and `starters_unconfirmed` in
`swish.pricer.price` and one more scope in `swish.parsers.builders.snapshot_labels`.

Nothing here has been run on the real seasons. The numbers this record exists for are still to
come, and what to run is at the end.

## A bet

- **Every priced side with a price is a bet**, flagged or not: one side of one market line as the
  pricer set it beside the market, taken at the best price a bettable book had, at whatever line
  that book posted. The flagged ones are the test. The rest are what the flagged ones are read
  against: what each hold kept back, and the sides with no edge.
- **Only the snapshots that decide a run's flags make bets**: the pull made 15 minutes after a
  morning or afternoon cutoff, and the pull made for a pre-tip cutoff. A run is priced again every
  15 minutes until the tip, and those rows are the same opinion against a later market. Counting
  them would count one bet many times, and the later ones are bets nobody made at the cutoff.
- **A pricing for scoring alone is no bet.** Nothing could have acted on it.
- **A bet is scored at the line of the price taken**, which can differ from the market's line when
  the best price is a book's at another line. The pricer already stores the model's chance at that
  line (`best_model_prob`). The blend is stored at the market's line, so the blend at the line taken
  is worked out here: the model's chance there with the market's moved by the model's own
  difference between the two lines, which is how the pricer moves it for its off-market mark.

## The close

- **Closing line value is the closing market's chance of the side at the bet's line, given no push,
  less the break-even of the price taken**, as the design has it. The closing chance is the
  pricer's, from market.consensus at the game's closing snapshots, by the vig method the settings
  choose for the market.
- **Where the chance is read, in order:** a close at the bet's line, of the standard market, of the
  bet's own market or of another alternate line; and the standard market's close moved to the bet's
  line by the history of results. Each bet says which (`close_how`), and the commands print how
  many came from each.
- **Of the closes at the bet's line, one that isn't thin is taken before one that is** (after
  review). A bet on an alternate line at 24.5 was first read from that alternate's own close even
  where one book had posted it and the standard market had closed at 24.5 with eight, which threw
  the bet out of closing line value for nothing.
- **A close with one side alone gives no chance.** Its price still has the book's margin in it.
  Most alternate lines close with the over alone, so a moved prop is read from the alternates only
  where both sides were posted, and otherwise from history.
- **A thin close is kept apart.** Fewer books than `min_books` posting both sides is one or two
  books' chance. The bet keeps its closing chance and is marked, and it is left out of closing line
  value, as the stage 2 gate leaves thin closes out. It still counts for profit.
- **A late close is no close.** A closing snapshot taken more than 10 minutes before the start is
  left out, as everywhere else. See "The late close" below.

## A line that moved

The design: "when the line itself moved, the comparison uses the history of final margins against
closing spreads, and of final scores against closing totals", and for a prop "the history of
results against closing lines for that statistic".

- **The close is the anchor, and history only spreads it.** The close says how likely the number is
  to land above its own line. Past results say where, on each side of a closing line, results land.
  So the chance of the number between the close's line and the bet's is the close's chance of that
  side times the share of past results on that side that fell no further than the bet's line. At
  the closing line itself the answer is the close's own chance, whatever the history says, and a
  close that leans one way keeps its lean at every line.
- **Whole and half lines are kept apart**, since only a whole line can push. A bet's line that
  would push is scored given no push, as every chance here is.
- **A game line reads every past close of its market.** A prop reads the closes nearest its own
  line, as many lines out as it takes to have 200 of them: points around a line of 25.5 spread
  wider than around 8.5.
- **Fewer than 200 past results, or none on one side, gives no chance.** The bet is counted under
  "a moved line with too little history" and left out of closing line value.
- **A line further out than past results fell gives no chance** (after review). Where fewer than 5
  past results landed further from their closing line than the bet's line is from this one, the
  count would say the bet can't win, or can't lose, on the word of a hundred games. That is a
  closing line value of minus the whole break-even from a tail nothing supports. It mostly meets
  far alternate lines, which are outside the props' test and inside the row of all flagged bets.
- **In development the history is every finished game up to the last date scored**, the games being
  scored among them. One game is one of thousands of distances from a line, and what is read from
  them is a spread, so this was not walked forward a date at a time. The live command counts it up
  to the day before.
- **With `--holdout` the history stops the day before the first date** (after review), so the rule
  the season held back is scored by is the one the development seasons left, and nothing of that
  season goes into its own scoring.
- **Spreads and totals have no alternate lines collected**, so a moved game line is always read
  from history.

## What happened

- **Profit is of one unit at the price taken**: the price less one for a win, minus one for a loss,
  nothing for a push. It is printed for reference only, as the design says.
- **A prop of a player who didn't play is void**: left out of the counts, closing line value and
  profit, and counted beside them.
- **A statistic the box score doesn't have leaves the bet unsettled.** It keeps its closing line
  value.
- **Ranges come from resampling whole game dates**, 2,000 times with the scoring slice's seed. The
  printed range is the middle 90 percent, so its low end above zero is the design's 95 percent
  confidence, one-sided. The share of resamples above zero is printed too.
- **Only the dates that have a value are resampled** (after review). Closing line value and profit
  each resample their own dates: those with a bet that has a close, and those with a settled bet.
  At first both drew from every date with a bet, so a date whose props had only thin closes, or
  whose games weren't settled, was drawn as an empty date. Each resample then held a different
  number of dates with anything on them, and the range and the share above zero were off.
- **One date has no range, and fewer than 10 pass nothing** (after review). Every resample of one
  date is that date, so any closing line value above zero was above it in every resample and was
  printed as a pass. On fewer than two dates the range and the share are left empty. The verdict is
  read on at least 10 dates with a close (`LEAST_DATES`): on a handful the share moves in steps too
  coarse for a 95 percent bar.
- **The share won is of the bets that didn't push**, and is stored with that count.
- **The props are tested as one group**, as the design says, and the game lines as another. The
  alternate lines are a third group, shown and not part of the test: they have no blend and most
  have no two-sided close.

## The replay

- **`swish backtest edges`** plays each finished regular season game at stage 2 from what was known
  at each run's cutoff (`swish.common.runs.cutoff_of`, the live runs' instants), and prices it with
  `price_reference`: part 3 of the pricer against the snapshots that decide the run's flags, chosen
  and compared by the code a live run is priced by, with nothing written. So a flag here is a flag
  there.
- **2,000 simulated games by default, not the season check's 100 or step P6's 500.** A flag needs
  the model's chance above the break-even by 3 points and by 3 of its sampling errors. At 500 games
  the sampling error near even is 2.2 points, so nothing is flagged below 6.7, and the large-gap
  hold starts at 8: almost no flag is left. At 2,000 the floor is 3.4, near a live run's 3.0 at
  10,000. The command prints the floor for the `--sims` given.
- **A pre-tip run without confirmed starters is held, as live.** Where the history has no lineup
  confirmed by 15 minutes before the tip, every would-be flag of that run has the status
  `starters_unconfirmed`. The command counts those runs, the status has its own rows, and the
  "flagged, with the holds lifted" row has them with the rest.
- **The season held back is refused without `--holdout`**, checked before anything long is read.
- **Workers and kept pieces are `swish backtest simulator`'s.** Each piece is a third as many games
  when three cutoffs are played, so a piece takes about as long. The history of results is read
  once by the parent and handed to each worker.
- **Each run is recorded** in output.backtest_runs with its scores by segment, and every bet is
  written to a Parquet file under `backtests/edges/`, so another cut needs no replay.

## The ways of choosing bets

All are scored over the same bets, as segments named `rule=...`:

- `flagged`: the pricer's rule as it is. The model's own chance above the best price's break-even
  by `flag_edge` and its sampling errors, with nothing holding it.
- `candidates`: the same with the holds lifted.
- `blend_above_break_even`, `blend_by_1`, `blend_by_2`, `blend_by_3`: the blend of model and market
  at the line taken above the best price's break-even by nothing, 1, 2 and 3 points. Only the 13
  standard prop markets with a weight have a blend. A thin or one-sided market and a pre-tip run
  without starters are left out, as the flags leave them out.
- **These four are the blend as it is.** They have no margin for sampling error and no hold on a
  large gap, both of which the flagged bets have. The blend moves by its weight times what the
  model's chance moves, so at a weight of 0.2 and 2,000 simulated games its sampling error is about
  a quarter of a point, where the model's own is 1.1. `blend_above_break_even` therefore bets on
  noise near the line and is the floor the others are read against, and `blend_by_1` is already
  about four of the blend's sampling errors.
- `blend_by_1_unheld`, `blend_by_2_unheld`, `blend_by_3_unheld` (after review): the same with the
  pricer's holds on a large gap and a moved market kept. A model 30 points from the market pulls
  its blend over any of these margins, so without the hold the blend rows carry bets the flagged
  row never does. These three stand on the flagged bets' footing.
- `off_market_model_agrees`, `off_market_flagged`, `flagged_on_market`: the prices the pricer marks
  as off the market where the model is on their side, the flagged ones among them, and the flagged
  bets without them. The first leaves out thin and one-sided markets and held pre-tip runs, as the
  blend rows do (after review): a one-sided market's chance still has the vig in and a thin one's is
  one or two books', so a price there isn't off any market.

The rule to keep is chosen on the development seasons from these rows and written into
`config/pricer.toml` before the holdout is opened. Nothing is chosen yet.

## Live scoring

- **`swish backtest live` is step 5 of the morning chain**, the job `morning_chain.score`, which
  waits for the parse step as the design has it. It stands after the update step in the jobs file
  so that it reads the day's working copy, and doesn't wait for it: with no update, yesterday's
  games are still scored.
- **The check step waits for it** (after review), as it waits for the update. Without that, a first
  try that failed left the check free to run at once, report the chain as failed and send the
  signal before the score step's second try. The cost is the update's: a score step that fails all
  four tries leaves the day with no health summary and no signal, which is the alert.
- **The database is held only to read a day's rows and to write its scores** (after review). The
  morning chain runs beside the lanes that pull and price odds, which wait for the database, and
  the react lane had waited 9.5 seconds for it on December 19. At first one visit covered a whole
  day, and one more every day so far: the Parquet files written and read, and 2,000 resamples of
  some hundreds of segments, over a season of bets by the spring. Now each bet is scored, each file
  written or read and every segment resampled with the database closed. Where there is no working
  copy to read the history of results from, the database is read for it 500 games a visit.
- **The last three days are scored each morning**, each in place of what it had. A box score held
  for a day, a close bought back, and a late-close mark lifted are picked up without anyone asking.
- **The runs are the newest live run of each cutoff that passed its checks** (`api.latest_runs`).
  A game with no run at a cutoff is counted and scored at the cutoffs it has. December 19 has
  afternoon and pre-tip runs alone.
- **The bets are the run's stored edges at its reference snapshots**, set against the close in
  market.consensus. This is the pairing the pricer left open for the morning and afternoon runs:
  they need no pricing against the close, because closing line value asks for the close's chance at
  the bet's line and not the model's chance at the close's. A closing snapshot the pricer hasn't
  read, such as one bought back that morning, is read first.
- **A run whose inputs were out of date is scored under `stale` and in nothing else**, as the
  Scheduler tab says.
- **The projections are scored too**: each stored projection of a player who played, and of the
  margin and total, by the mean's miss, its bias, and how often the middle 50 and 80 percent held
  the result, a result on a range's end counted as half inside.
- **That coverage is rough for the statistics with few values, and reads low** (after review). Only
  the percentiles are stored, so how much of the chance sits on a range's end isn't known. Where 9
  games in 10 have no block, every stored percentile is 0 and a half for the end would score a
  perfectly calibrated 90 percent as 45. A range with no width is therefore not counted. A range
  one count wide still is, and still reads low. Coverage near 50 on blocks, steals, threes and
  turnovers is this, not a miscalibrated model. `swish backtest simulator` places each result among
  the simulated games themselves and is the calibrated measure; doing the same for live runs from
  their kept games is still to do.
- **A day with projections and no bet still counts.** Every day so far is joined from the days that
  have a row of their own, read from their files by name, and a day scored again with no bets or no
  projections left loses that file (after review: such a day's projections were dropped, and an old
  file could have been read back).
- **Each day is `live_` and its date** in output.backtest_runs, with its bets in
  `backtests/live/`. **`live` is every day so far as one**, joined from the days' files: its flagged
  bets are the third part of the edge confirmation test, and the command says how many of the 200 it
  has.

## The tables

Migration 0024 adds the three tables of the design's output schema.

- **output.backtest_runs** is as designed. `split` is development, holdout or live, and `level`
  is market for these runs.
- **output.backtest_scores** is keyed by run, segment and metric. A segment is words joined by
  bars, such as `rule=flagged|cutoff=pre_tip|group=props`, `cutoff=morning|status=large_gap` and
  `cutoff=afternoon|market=player_points|status=flagged`. The metrics are `clv`, with the middle
  90 percent in `ci_low` and `ci_high`, `clv_dates`, `clv_above_zero` (on two dates or more), `roi`,
  `win_rate` (counted on the bets that didn't push), `model_edge` and `void`, and for projections
  `mae`, `bias`, `coverage_50` and `coverage_80`.
- **output.residual_flags** is created and nothing writes it. The residual audit is step 6 of the
  chain and is not built.

## The late close

The daily parse record left this open: a close is marked late when it was taken more than 10 minutes
before the start, the start being the books' or the real tip, whichever came first. The real tip
arrives the next morning, and a game that only got its real tip was not labeled again, so a close
marked late the evening before stayed marked when the real tip put it within the 10 minutes. Live
scoring leaves late closes out, so this would have dropped games from part 3.

The label builder now also takes up every game whose close is marked late and whose real tip came
within 10 minutes after that close. A close that is late by the real tip too is not read again.

## What is tested

- The scoring by hand-made bets and closes: each source of a closing chance, the moved line on both
  sides of totals and spreads and on whole lines, thin and one-sided closes, settling, void bets,
  the blend at the line taken, each rule, the segments, and the table written and read back.
- `price_reference` against a priced run's stored edges.
- The replay end to end on a made-up game with odds at each cutoff and a close, with stand-ins for
  the feature builder and the simulator, as the run queue's tests have: the cutoffs, the snapshots
  each run takes, the afternoon run with no pull, the pre-tip hold, the close and the box score.
- Live scoring on a priced live run in a database: the bets, the close read on the way, a moved
  close, a game with no result yet scored again, a stale run, a day with nothing, a day left with
  projections alone, that the database is closed while the work is done, and the command through
  the real bulk lane.
- What the review of 2026-12-20 found, each with a test that fails on the code as it was: dates
  with no value resampled, a pass on one date, the thin close taken first, the off-market rule's
  missing mask, the share won's count, and a far line read as impossible.
- The late close, lifted and left alone.

The replay has not played a real game at stage 2 here: no database with real seasons was at hand.

## Still to do

- **Run it on 2023-24 and 2024-25**, in dev, after `swish db migrate` and `swish db copy`:
  `swish backtest edges --from 2023-10-24 --to 2025-04-13 --workers 4`. `--every 5` first gives a
  look in about a fifth of the time. How long the whole run takes is not measured: step P6's pass
  played one cutoff at 500 games in 140.7 minutes with 4 workers, and this plays three at 2,000.
- **Choose the rule and lock it**, from the rows of the ways of choosing bets, then run the holdout
  once with `--holdout`.
- **See how many pre-tip runs the history can confirm starters for.** If few, the pre-tip flags of
  the development seasons are all under `starters_unconfirmed`, and the test of that cutoff rests on
  the holds-lifted row and on the live runs.
- **The residual audit**, step 6 of the chain.
- **Live coverage from the kept simulated games**, for the statistics with few values.
- **Alternate spreads and totals** are not collected. With them a moved game line could be read from
  the close itself.
