# The pricer

Decided 2026-12-16, building the pricer's steps P1 to P7 from Liam's implementation plan and the
design's Pricer tab. Each choice below is where the design left room, or where the code had to say
something the design doesn't. The thresholds are the design's first guesses, kept in
`config/pricer.toml`, and change only on backtest evidence.

The code is `swish.pricer` (`stats`, `settle`, `model`, `summarize`, `consensus`, `compare`,
`blend`, `checks`, `price`, `store`, `cli`), migrations 0021 and 0022, the settings `PricerSettings` and
`PricingRules` in `swish.common.settings`, the job `price_odds` in `config/jobs.toml`, and in the
backtest `swish.backtest.market`, `swish.backtest.gate` and `swish.backtest.market_reference`.

## The tables

- **market.consensus** is computed from market.odds alone, one row per snapshot, market, player and
  outcome, and per line of an alternate market. It is the market's view, not a parse of a file, so
  `swish parse rebuild` leaves it alone, and `swish pricer consensus --all` rebuilds it from the
  odds. Each row keeps the commit that wrote it.
- **market.consensus_reads** has one row per snapshot the pricer has read, with how many consensus
  rows it gave. A snapshot that gives none, of first baskets alone or with every price dropped, is
  still read once: the minute's job finds new snapshots here, not in market.consensus (migration
  0022, after review).
- **Keys with an empty part.** A game market has no player and a moneyline has no line. DuckDB
  refuses an empty part in a primary key and lets duplicates through a plain unique rule, so
  market.consensus, output.market_projections and output.market_edges have a unique index that
  counts an empty part as a value (`coalesce(player_id, -1)`, `coalesce(line, 'NaN')`).
- **output.projection_runs** is written by the pricer from the run's record when it prices a run.
  The pricer's own settings are a version in model.model_versions under the component `pricer`,
  named by a hash of the settings, and listed among the run's model versions.
- **Views for the UI and the backtest:** `api.closing_lines` (each closing snapshot's prices),
  `api.latest_runs` (the newest live run of each game, and of each cutoff, that passed its checks)
  and `api.latest_edges` (that run's edges against the newest snapshot that priced each market, by
  market and not by market set, so props pulled in several calls each show from their own newest).

## Part 1: projections

- **A player's numbers are over the games he took the floor in.** Stage 1 marks a statistic it had
  no rate for with -1 in every game he enters; those games are left out of that statistic alone.
- **Stage 1 prices no double-double or triple-double.** It draws each statistic by itself, so
  their chance of landing together means nothing. Stages 2 and 3 count them with
  `swish.pricer.milestones`.
- **Two peaks.** A teammate is uncertain when he is in uniform in more than 5% and fewer than 95%
  of the simulated games. A player's statistic is bimodal when splitting his games on one such
  teammate moves its average by more than half its standard deviation, with at least 100 of his
  games on each side.
- **The fair line** is the half point at which the side is closest to an even chance; between two
  equally near, the lower. A count never goes below 0.5. A side that never loses in the simulated
  games has no fair price rather than a made-up one.
- **Which lines are stored.** Game lines at every half point within 6 points of the market's line,
  or of the model's fair line without odds, and every line a book posts. Standard props at every
  posted line and the model's fair line; alternates at the lines posted. A backtest can store the
  posted lines alone (`--only-posted`).
- **Checks.** The shares of each line sum to one, the two sides mirror each other, a harder line
  never wins more often, the percentiles are in order and finite, the margin's mean is the home
  mean less the away mean, the moneyline agrees with the margin, and from stage 2 a team's points
  are its players' means times their chance of playing. A pricing that fails one is logged and
  nothing of it is written, the market's consensus included. A re-pricing checks the market's quotes
  as well and writes nothing when they fail.

## Part 2: the market's view

- **Cleaning,** as the design lists it: a game line's book with one side missing, a price of 1.0 or
  less, a price with no line, or a line that isn't a number, in a market settled at a line, spreads that don't mirror, a negative vig or one above the cap (12% game lines, 15% props),
  and a book updated more than 15 minutes before the snapshot. Each drop is counted by reason and
  market, and `swish pricer consensus` prints the counts.
- **Both vig methods** are stored for the moneylines and every prop. Spreads and totals sit near
  even, where the two agree, and are stored in proportion only. The power method is solved for all
  of a snapshot's two-sided quotes at once, by bisection.
- **The line.** A standard market's line is the one most books posted; between lines posted by
  equally many, the one nearer their median, then the lower. Each alternate line is its own row.
- **The median across books** counts each book once and the sharp book (Pinnacle) `sharp_weight`
  times, a weighted median that with whole weights is the median of the values repeated. It starts
  at 1, and step P5 kept it there (see "The market reference, on real seasons" below).
- **One side or both (after review).** A prop's book often posts the over or the yes alone. Where
  any book posts both sides of a line and passes the vig check, the market's chance comes from those
  books alone, without their vig, and `n_books` counts them; the one-sided prices stay on offer for
  the best price. One such book makes a thin market, not a one-sided one. The line is chosen among
  the books posting both sides when there are any. A game line's book posting one side alone is
  always dropped.
- **A one-sided line,** where no book posts both sides, has the median of the books' own implied
  chances, the vig still in, is marked `is_one_sided` and is never flagged. A market with fewer than
  3 books at its line is `is_thin`.

## Part 3: the model beside the market

- **Snapshots.** A morning or afternoon run is priced against the pull of each market set made 15
  minutes after its cutoff, which decides its flags, and against the one made for the cutoff itself
  as `scoring_only`, for comparison (docs/decisions/2026-11-30-the-cutoff-and-the-price.md). A
  pre-tip run is priced at its cutoff. A live snapshot counts for the cutoff's comparison only when it
  was taken within 5 minutes after its slot. A run made for news, with no slot, is priced against the
  newest snapshot of each market set at its cutoff, and a what-if run against the snapshots of the
  run it is compared with, those it was priced against since included, and held as that run is for
  unconfirmed starters (after review).
- **The pull that decides the flags (second and third reviews).** Of each market set, the pull made
  for the pricing time, found by the time it was made for, however late it was fetched. Where a
  morning or afternoon run has none, the first pull made within `stand_in_minutes` (15) after it
  stands in: the next on the 15-minute game-line grid where one was missed, or the next game lines
  for a tip off the grid. Two cutoffs' props pulls are at least 30 minutes apart (an afternoon
  cutoff is at least 60 minutes before the tip, and the pre-tip pull 15), so a run never takes
  another cutoff's props: a morning run, with no props pulled at 10:15, and the afternoon run of a
  game tipping before 5:00 PM, with no afternoon props pull, flag no prop. A pre-tip run takes no
  stand-in, as there is no time left before the tip. A market set with no pull to decide the flags
  is priced for scoring alone in every later snapshot, as nothing tells whether the market has moved
  since the pricing time. Any snapshot made before the pricing time is `scoring_only`, however far
  the market sits from the model: the market hasn't had the time the run waits for. A close stands
  in only where it was made for the time itself.
- **Closes are for scoring only,** for every run, live or backtest. A snapshot is labelled the close
  once the game has started, so a close priced then, such as one bought back the next morning, can
  never be bet.
- **The best price** is the highest expected profit among the bettable books' clean prices for the
  side, valued with the model's own shares at each book's line, so -5 at even money can beat -4.5 at
  -108. An alternate line is shopped only at its own line, as each is a market of its own.
- **Off the market** means the best price's break-even is more than 3 points below the market's
  chance moved to the best price's line by the model's own difference between the two lines.
- **The flag** is the design's: the model's chance at the best line, given no push, beats the
  break-even by 3 points or more and by more than 3 of its sampling errors. Changed on 2026-12-21:
  the flag is read on the blend at the best line, a market with no blend weight is never flagged,
  and the props' large gap is 30 points
  ([closing line value](2026-12-20-closing-line-value.md), "The rule locked on 2026-12-21").
- **Statuses.** A pricing for scoring alone is `scoring_only`, and a one-sided line `one_sided`,
  whatever the numbers. Otherwise a side that would be flagged is held back, first match winning, as
  `thin_market`, `starters_unconfirmed`, `market_moved` or `large_gap` (an edge above 8 points), and
  is `flagged` when nothing holds it; a side that wouldn't be is `no_edge`. The holds apply only to
  sides that would be flagged, so the backtest's closing line value by status says what each hold
  costs.
- **The market has moved** when its chance moved more than 3 points since the snapshot the run was
  priced against, or its line 2 points or more on a game line and 1 or more on a prop. Game lines
  move in half points, so 2 is the design's "more than 1.5".
- **Starters.** A pre-tip run holds its flags back unless both teams had five confirmed starters
  in `pregame.lineups` by its cutoff, and so does a what-if run compared with one.
- **Stage 1 flags no prop,** and nor does a run with no props read at its pricing time: a props
  snapshot of first baskets alone gives the pricer none.
  `props_first` markets are never priced.

## Re-pricing (P4)

A stored run is priced again against later snapshots from the simulated games kept in its folder,
with nothing simulated: `swish pricer reprice`, and every minute `swish pricer update` (the
`price_odds` job, after the parsers), which reads each snapshot not yet in market.consensus_reads
into market.consensus and prices the newest live run of each of its games against those that gave
it a market. A line posted since is priced and added. The run's earlier snapshots are read back from
market.consensus, not worked out again from the odds. On a made-up game of 10,000 simulated games
with a full props snapshot it takes 0.4 seconds, against the design's 1.

A minute with new odds leaves a row in the run log (`report_run`). A run that fails its checks
there makes the job's run partial: the other games are priced as usual, and the watch's
`pricing_failed` check sends it to the phone at once, open for an hour, since the job fails only
in the minutes that bring that game a snapshot and `job_failing` would never see it fail 15 minutes
on end (second review).

`swish pricer consensus --missing` reads every snapshot not read yet, of any age, and prints its
progress at each tenth of a long read. Each batch of 200 is kept as it is done, so the first read of
the three seasons' 388,526 snapshots, about 7 minutes, can be stopped and taken up again with
`--missing`. `--all` reads every one again from the start.

## The blend (P6)

`logit(blend) = w * logit(model) + (1 - w) * logit(market)`, with `w` by market key in the
`[blend]` table of `config/pricer.toml`, stored as `blend_prob` beside the model's chance and never
in its place. Flags came from the model's own chance until 2026-12-21, and from the blend since
([closing line value](2026-12-20-closing-line-value.md)). The design asks for weights fitted by
the market weight test, and two development seasons give a rough estimate at best, so a market
gets a weight only once the test says the model's weight is clearly above zero. Thirteen prop
markets passed (see "The blend, on real seasons" below).

## The backtest (P5 and P7)

- **The closing line** in `swish.backtest.market` is the pricer's, read from market.consensus at
  the close. A game whose close the pricer hasn't read has its spread and total counted from the
  books' prices as before. A close pulled in several calls is read whole (second review).
- **The stage 2 gate scores the props.** For each player who played and each standard prop the
  pricer read at the close, the chance of the over at the closing line, given no push, from each
  stage's simulated games, by log loss against what happened. Stage 2 is held to stage 1's by the
  gate's bar (no worse within 1 percent, with the dates resampled); the closing line's own loss is
  shown beside both, as the design's score is the model's less the market's. Pushes are counted and
  left out. Only the props both stages price are compared, so the double-doubles are not among them.
  Without closing props the verdict is not scored and the gate is incomplete.
- **Thin closes (second review).** On the 2024-25 closes the review sampled, points, rebounds,
  assists, threes and points-rebounds-assists had 3 or more books posting both sides at the line 71
  to 85 percent of the time; steals, turnovers, blocks-steals, field goals and free throws almost
  never did. A thin close is one or two books' chance, often one shaded book's, and no measure of the
  market. So a thin close is scored for stage 2 against stage 1, both held to the same line, which is
  fair whoever posted it, and left out of the closing line's own losses and of the market weight
  test. `swish backtest simulator` prints how many were left out, by market. One-sided closes were
  already left out of everything.
- **Chances at the ends.** Both stages' chances of a closing line are held half a simulated game
  from 0 and 1, so at the backtest's 100 simulated games a side none of them won has a chance of 1
  in 200, and one game the other way costs a log loss of 5.3, where it cost 9.2 in the gate and
  weighed 13.8 in the weight test's log odds. Every chance is then held
  1 in 10,000 from the ends, one floor (`swish.pricer.blend.EDGE`) for the gate's log losses and the
  blend's log odds (second review).
- **The market weight test** is printed by `swish backtest simulator` for every market with closes:
  the results fitted on the market's log odds and stage 2's together, the model's weight with its
  middle 90 percent over 200 resamples of the dates, and the blend weight with the lowest log loss.
  The fit is pulled toward weights of 1 on the market and 0 on the model by a penalty of half the
  squared distance (`RIDGE` 1), nothing against a season's lines, and each Newton step is halved
  until it improves the fit. Without them a resample of a sparse market whose results the log odds
  split perfectly ran the weights past 100 (second review).
- **Step P5** is `swish backtest market-reference`: the closing game lines of the dates read again
  four ways, the vig in proportion or by the power method, Pinnacle once or twice, each scored by
  log loss against results, against the pricer's starting version, with the moneylines shown by the
  favorite's chance as well. It needs the closing odds of the development seasons in the working
  copy. Until it had run on 2023-24 and 2024-25, `vig_method` stayed `proportional` and
  `sharp_weight` 1, the design's starting point. Its result is below.

## The market reference, on real seasons (P5)

Run on 2026-12-17: `swish backtest market-reference --from 2023-10-24 --to 2025-04-13`, the 2023-24
and 2024-25 regular seasons. All 2,460 finished games had a closing snapshot of game lines taken
within 10 minutes of the start. Of 126,790 prices read, 2 were left out (totals whose two sides
weren't the same line), and 63,394 quotes were kept. Pushes were left out: 25 spreads and 9 totals.

| Version | Moneyline (2,460) | Spread (2,435) | Total (2,451) |
| --- | --- | --- | --- |
| In proportion, Pinnacle once (the start) | 0.58076 | 0.69328 | 0.69310 |
| Power, Pinnacle once | 0.58040 | | |
| In proportion, Pinnacle twice | 0.58077 | 0.69335 | 0.69292 |
| Power, Pinnacle twice | 0.58050 | | |

Each against the start, the difference in log loss with its middle 90 percent over resamples of
the dates:

| Version | Market | Difference | Middle 90 percent | Lower in |
| --- | --- | --- | --- | --- |
| Power, Pinnacle once | Moneyline | -0.00036 | -0.00157 to +0.00093 | 67.8% of resamples |
| In proportion, Pinnacle twice | Moneyline | +0.00001 | -0.00010 to +0.00013 | 42.5% |
| Power, Pinnacle twice | Moneyline | -0.00027 | -0.00147 to +0.00100 | 64.5% |
| In proportion, Pinnacle twice | Spread | +0.00007 | -0.00003 to +0.00018 | 11.5% |
| In proportion, Pinnacle twice | Total | -0.00018 | -0.00028 to -0.00007 | 99.4% |

The moneylines by the favorite's chance in proportion, Pinnacle once:

| Favorite's chance | Games | In proportion | Power | Won | Loss, in proportion | Loss, power |
| --- | --- | --- | --- | --- | --- | --- |
| 50 to 60% | 705 | 55.2% | 55.5% | 56.3% | 0.68269 | 0.68246 |
| 60 to 70% | 695 | 64.8% | 65.8% | 63.3% | 0.65655 | 0.65758 |
| 70 to 80% | 560 | 74.9% | 76.5% | 76.8% | 0.54454 | 0.54434 |
| 80 to 90% | 449 | 84.6% | 86.9% | 86.2% | 0.39930 | 0.39885 |
| 90% and up | 51 | 91.4% | 94.1% | 98.0% | 0.13438 | 0.11234 |

- **The moneylines' `vig_method` becomes `power`.** Over all the games the gain is no clearer than
  chance: lower in 68 percent of resamples, with the middle 90 percent across zero. It is decided
  where the two methods differ most, on the heavy favorites. In the 1,060 games whose favorite had
  70 percent or more, in proportion expected about 846 favorite wins, the power method 867, and 867
  came. In proportion was about 1.6 standard deviations short, the favorite-longshot bias the power
  method is built to take out, and the power method had the lower loss in each of those bands.
  Between 60 and 70 percent it went the other way: the power method was 2.5 points above what
  happened and in proportion 1.5. Being wrong costs little: at the top of its range the power
  method's loss is 0.0009 above the start's.
- **What it changes.** The market probability a moneyline's edge is measured against, so the edge
  column, the large-gap hold, the off-market mark, the moved rule, the blend, and the backtest's
  closing line and market weight test. A flag's own test compares the model's chance with
  the best price's break-even and does not change. Both methods are stored, so nothing needs to be
  read again.
- **`sharp_weight` stays 1.** Twice was no better on the moneylines and a little worse on the
  spreads, lower in 11.5 percent of resamples. On the totals it was lower in 99.4 percent, but by
  0.00018, three hundredths of a percent of the loss. The weight is one setting for every market,
  the props among them, and a gain that small on one market doesn't carry it.
- **The props keep `proportional`.** Step P5 reads only the game lines and says nothing about the
  props. Their method waits for a test on the props' own closes.

## The blend, on real seasons (P6)

Run on 2026-12-18: `swish backtest simulator --from 2023-10-24 --to 2025-04-13 --sims 500
--no-events --workers 4`, the 2023-24 and 2024-25 regular seasons at the pre-tip cutoff. It covered
2,460 finished games on 323 dates and 338,598 solid closing props, in 140.7 minutes. Every run
check passed. The market weight test fits the results on the market's log odds and stage 2's
together. The model's weight is shown with its middle 90 percent over resamples of the dates. The
blend is the weight on the model, from 0 to 1, whose blend has the lowest log loss.

| Market | Lines | Pushes | Model | Market | Market w | Model w | Middle 90% | Blend | Set |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| h2h | 2,460 | 0 | 0.6027 | 0.5804 | 1.01 | -0.06 | -0.29 to +0.19 | 0.02 | |
| spreads | 2,427 | 25 | 0.7149 | 0.6933 | 0.62 | -0.04 | -0.21 to +0.12 | 0.00 | |
| totals | 2,406 | 9 | 0.7091 | 0.6931 | 0.96 | 0.09 | -0.06 to +0.26 | 0.10 | |
| player_assists | 30,460 | 0 | 0.6966 | 0.6835 | 0.81 | 0.18 | +0.14 to +0.23 | 0.18 | 0.18 |
| player_blocks | 22,913 | 0 | 0.6283 | 0.6194 | 0.87 | 0.18 | +0.13 to +0.25 | 0.21 | 0.21 |
| player_blocks_steals | 17,038 | 0 | 0.6851 | 0.6750 | 0.82 | 0.22 | +0.16 to +0.28 | 0.23 | 0.23 |
| player_double_double | 8,697 | 0 | 0.5516 | 0.5373 | 1.02 | 0.12 | +0.04 to +0.20 | 0.20 | 0.20 |
| player_points | 34,181 | 0 | 0.7058 | 0.6916 | 1.14 | 0.16 | +0.12 to +0.21 | 0.16 | 0.16 |
| player_points_assists | 30,302 | 0 | 0.7104 | 0.6920 | 1.27 | 0.14 | +0.10 to +0.19 | 0.14 | 0.14 |
| player_points_rebounds | 32,264 | 0 | 0.7101 | 0.6922 | 1.27 | 0.14 | +0.11 to +0.18 | 0.14 | 0.14 |
| player_points_rebounds_assists | 32,520 | 0 | 0.7152 | 0.6920 | 1.28 | 0.10 | +0.07 to +0.14 | 0.10 | 0.10 |
| player_rebounds | 34,147 | 0 | 0.6988 | 0.6865 | 1.02 | 0.19 | +0.15 to +0.22 | 0.19 | 0.19 |
| player_rebounds_assists | 30,144 | 0 | 0.7080 | 0.6906 | 0.88 | 0.16 | +0.12 to +0.20 | 0.16 | 0.16 |
| player_steals | 24,364 | 0 | 0.6773 | 0.6705 | 0.77 | 0.29 | +0.24 to +0.34 | 0.30 | 0.30 |
| player_threes | 30,792 | 0 | 0.6821 | 0.6713 | 1.03 | 0.13 | +0.07 to +0.18 | 0.15 | 0.15 |
| player_triple_double | 426 | 0 | 0.5488 | 0.5272 | 0.50 | 0.33 | -0.02 to +0.71 | 0.15 | |
| player_turnovers | 19,473 | 0 | 0.6878 | 0.6767 | 0.87 | 0.18 | +0.11 to +0.24 | 0.18 | 0.18 |

- **Thirteen prop markets get their blend.** In each, the model's weight stayed above zero across
  the middle 90 percent of resamples, so the model knows something the closing line doesn't. Each
  takes the blend with the lowest log loss, from 0.10 for points-rebounds-assists to 0.30 for
  steals.
- **The game lines and the triple-double stay without one.** For moneylines, spreads and totals the
  model's weight is near zero and its middle 90 percent crosses it, and on the moneylines and
  spreads the blend is 0.02 and 0.00. The triple-double's weight is the largest, 0.33, but on 426
  lines its range runs from -0.02 to +0.71. An earlier run on every fifth date showed a weight of
  0.37 on the totals over 485 games. On all 2,406 it settled at 0.09, so a fifth of the dates is too
  few to set a weight on.
- **Why 500 simulated games.** A chance counted from 100 simulated games carries noise of its own,
  and noise in a forecast pulls its fitted weight toward zero. At 100 the props' log loss was 0.0187
  above the closing line's (0.6991 against 0.6804). At 500 it was 0.0142 (0.6947), below stage 1's
  0.6954 on all props, thin closes included (-0.0005, better in 90.2 percent of resamples). The
  model's weights rose, and the triple-double went from worse than the shrunken baseline (+0.0005,
  better in 21.2 percent) to better (-0.0018, 100 percent). A live run plays 10,000 games, with
  less noise still, so these weights are if anything a little low for it.
- **Before the starters are known.** The same test at the afternoon cutoff (`--run afternoon
  --every 5`: 494 games, 68,003 closing props) kept every prop market's model weight above zero, 7
  of them clearly: steals, turnovers, blocks-steals, threes, points, rebounds and assists. The
  signal doesn't come only from the confirmed starters at tip.
- **What it changes.** Only the stored `blend_prob` of those markets' standard lines. No flag reads
  it (until 2026-12-21, when the flag was moved onto the blend and these weights became the list of
  markets that can be flagged). The alternate lines get no blend, as the test scores only the
  standard line. These weights
  are frozen before the one look at the 2025-26 holdout, and nothing is tuned on that result.
