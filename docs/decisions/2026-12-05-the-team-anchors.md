# The team anchors

Decided 2026-12-05, while building baseline step 1.1: team offense and defense (I1), team pace (I2)
and home court (G4), and the margin and total the baseline makes of them. The design names the three
features in the Features tab and gives each a line. These are the choices it left open. The code is
`swish.features.fits`, `swish.features.team_strength`, `swish.features.game_context`,
`swish.models.baseline` and `swish.backtest.baseline`.

**Nothing here is tuned on real data yet.** Every penalty and the offseason's length are starting
values, reasoned below and tried on a made-up league. `swish backtest baseline` scores them on a real
season, and `swish backtest tune` tries others on the development seasons. What those runs show in
dev, and any number changed for them, is to be added at the end of this note.

## What a fitted feature is

A team's rating can't be a tally of its own games, because it depends on whom it played. The three
features each come from one regression over every team's games. `fits.py` holds what they share.

- **A fit is worked out inside the build, as of a Monday.** The design refits these features weekly,
  on all games before a Monday, and has backtests refit at the same weekly steps. A fit here reads
  the reader's games of before the latest Monday on or before the cutoff's Eastern date, and is
  worked out afresh in each build. A live run and a backtest of the same game and cutoff therefore
  get the same numbers with no saved fit to keep in step, and the leak check covers a fit like any
  other feature. Saving each Monday's fit as a row of `model.model_versions` is left to step FB5.
- **Weekly and not daily, because the design says so.** A fit takes about a hundredth of a second,
  so a daily refit would cost nothing, and it would use up to six more days of games. With a
  half-life of 20 games that is a small gain. It is one line to change, and the backtest can score
  it.
- **A reader remembers a fit until it closes.** A fit is over the league's games, so it is the same
  for every game of a night. `Known.once` keeps it for as long as the reader is open, with the views
  it read. A season's walk went from 111 seconds to 33.
- **A walk keeps a Monday's fit for the week.** A fit reads only games of before the refit day, so
  every reader of one week would work out the same one. A reader can be handed a place to keep fits,
  and `Known.weekly` keeps a fit there under the refit day and the last day whose results it could
  use, so a reader of before 6:00 AM on a Monday, when Sunday's results aren't known yet, gets a fit
  of its own. Only `walk_each` hands one over, and it lasts for that walk. `build_context` and the
  leak check hand none, so a live build and the leak check work every fit out afresh. A test builds
  each game of a walk alone and holds the numbers equal. A season's walk went from 33 seconds to
  about 30 on the made-up league. The larger gain is for the fits to come that read many more rows
  than a team fit does.
- **The regression is a ridge.** Each effect of a team is pulled toward zero by a penalty, which
  counts as that many games saying the effect is zero. For one team alone it is the design's
  shrinkage, (successes + k x prior) / (opportunities + k), with the prior at the league's average,
  and a test holds the two to the same number. The feature's `k` in the registry is the penalty, in
  games.
- **A game's recency weight comes from both its teams.** A half-life counts a team's own games and a
  game has two teams. Its age is the average of the two teams' ages, each counted back from that
  team's latest game, with every offseason since counted as extra games.
- **A fitted number is kept to six decimal places.** The digits past them depend on the order a
  machine's arithmetic is done in, and a context's hash must not. The games are read in a stated
  order and the columns sorted, and a test shuffles 300 games and gets the same 61 numbers.
- **The effective sample behind an effect** is Kish's over the weights of the team's own games, with
  the penalty counted as k more, as for every rate.

## I1: team offense and defense

Each team's points per 100 possessions in a game are the league's average, plus that team's offense,
plus the opponent's defense, plus or minus half a home edge. The values are each team's points scored
and allowed per 100 possessions against an average opponent on a neutral floor, with the league's
average beside them.

- **A game counts by its possessions**, with 100 of them as one game, so k is in games.
- **Each team's own possessions** divide its points, not the game's average.
- **Whole games.** Garbage time stays in. The garbage-time rule is for rates counted possession by
  possession, and these come from the team box score.
- **Every game but the preseason:** regular season, cup final, play-in and playoffs.
- **The prior is the design's, by one regression.** The design's prior is "previous season pulled
  toward the mean". Last season's games stay in the regression with the offseason counted as extra
  games, and the penalty pulls toward the league's average, so a team starts a season at last
  season's rating, weighted to its end and pulled toward the mean. As this season's games arrive
  they take over. Two numbers set how fast: `offseason_games` and `k`.
- **Starting values:** half-life 20 games, from the design. k = 15: a team's points per 100 in one
  game scatter by about 11.5 around its level, and teams differ by about 3, so a game is about 15
  times noisier than the spread between teams. `offseason_games` = 12, which with those two carries
  a little over half of last season's rating into opening night.
- **The home edge in this regression is its own**, fitted on the same two seasons and not given as
  a value. The baseline uses G4's, which has three seasons behind it.

## I2: team pace

A game's possessions per 48 minutes are the league's average plus an effect for each of its two
teams. The values are each team's pace against an opponent of average pace, with the league's.

- **Pace is per 48 minutes**, so an overtime game counts by its length: 48 minutes and 5 for each
  overtime period.
- **Play-in and playoff games carry one league-wide shift.** The design fits pace separately for
  the playoffs, where it slows. One shift for every team is the least that does that, and a team's
  own effect is shared between the two kinds of game. The values are for a game of tonight's kind.
- **The expected length of a game is given with it**, `game_minutes`: 48, and 5 for each overtime
  period of the average game the fit read. Margins and totals settle with overtime, so the baseline
  spreads its possessions over that length.
- **Starting values:** half-life 20 games, k = 5, `offseason_games` = 12.

## G4: home court

The home team's margin per 100 possessions in a game is its strength that season, less the
visitor's, plus the league's home edge, plus the arena's own. The values are the league's edge, the
arena's own and their sum, which is what the home team gets tonight.

- **Three seasons, counted alike**, as the design says. A team has a strength for each season.
- **An arena's own effect is pulled by k = 400 games.** An arena hosts 41 games a season, so after
  three seasons it keeps under a quarter of what its games show. The design says "shrunk heavily".
- **A team's strength in a season is pulled by 7 games**, the registry's `team_k`.
- **A neutral site has no edge**: the value is 0, and the arena's own is missing. A played game at
  a neutral site tells the fit about the two teams and nothing about home court.
- **The edge moves the margin and leaves the total alone.** The home team gets half and the visitor
  loses half.

## The baseline's margin and total

`swish.models.baseline.team_scores` reads a game's context and gives each team's expected points:

1. the game's pace is the home team's plus the visitor's, less the league's;
2. its possessions are that pace over the expected length of a game;
3. a team's points per 100 possessions are its offense plus the opponent's defense, less the
   league's average, with half the home edge added or taken away;
4. its points are the possessions times that rate.

It gives nothing when the context lacks an anchor, as before the database has a finished game. The
draw around these averages, with the spread and the link between the two scores, comes with the
simulator's stage 1.

## Scoring it

`swish backtest baseline` walks a stretch of dates and sets the baseline's margin and total against
what happened, against the league's average on the same games, and against the closing line.

- **The closing line is the line most books posted** in the game's closing snapshot of game lines,
  the home team's spread with its sign turned and the over's total. Lines posted by equally many
  books are averaged. A close taken more than 10 minutes before the start is left out. It is the
  first step of the design's market probability. `market.consensus` will replace it when the pricer
  builds it.
- **The closing line is read after the walk**, as the results are. It isn't a projector, since
  nothing knew it at the cutoff. The backtest is outside the wall that keeps the models from the
  market, and the features and the model here name no market table.

## Tuning

The design fits each feature's half-life and k together on a coarse grid, on the development
seasons. `swish backtest tune I1 --from D --to D --half-life 10,20,40 --k 8,15,30 --set
offseason_games=6,12,24` does that for one feature: it makes a registry for every combination, walks
the baseline under each, and lists the margin and total error of each from the best.

- **One walk for every setting.** `walk_each` hands a date's games to every setting's baseline
  through one reader. The builder works a feature's values out once for a game, a reader and a
  tuning, so the features the grid doesn't touch are built once and not once a setting. 27 settings
  of I1 over a made-up season took 3 minutes, against 15 for 27 walks.
- **The registry's own setting is always among them**, and the best on each target is compared with
  it on the same games by resampling dates.
- **By mean absolute error**, as the step is scored. The design's "held-out log loss on the next
  game's outcomes" is for rates of events. A margin and a total have no log loss until the baseline
  draws a spread around them.
- **It changes nothing.** A better setting goes into `config/features.toml` by a commit, which makes
  a new feature set.
- **The best of many settings looks better than it is.** The comparison isn't corrected for having
  picked the best of the grid. The command says so, and the rule is to change the registry only for
  a setting that wins in nearly every resample and whose neighbours in the grid agree with it.
- **The season held back can't be tuned on.** The command has no `--holdout`.

On the made-up league no setting of the 27 beat the starting values on the margin by more than the
noise (the best was 0.005 points better, and better in 72 percent of resamples), which says the
command doesn't find gains that aren't there.

## What was checked

- **Planted strengths, no noise.** Four teams play each other home and away, each game exactly as
  planted offenses, defenses, paces, a home edge and an arena's own edge say. With nearly no pull,
  each fit finds what was planted to four decimal places. With the registry's pull each rating lands
  between the planted one and the league's average.
- **By hand:** four games at 10 under a penalty of 4 give 5. Two seasons that disagree give the
  halfway rating when counted alike, and lean to this season with a half-life. A game of Monday
  moves nothing until the next Monday. The baseline's scores from one set of anchors are worked out
  in the test.
- **The baseline projects planted games to the point** in a walk of a week.
- **The leak check** finds no value of the three changed with the odds emptied and later games
  taken out.
- **A made-up league at real size:** 30 teams, three seasons of 1,230 games, strengths that carry
  over by about two thirds from season to season, and noise in every score. Over the third season
  the ratings at its end matched the planted ones with correlations of 0.92 for offense, 0.80 for
  defense and 0.98 for pace. The baseline missed the margin by 13.09 points against the league
  average's 13.58, and the total by 16.01 against 17.52, and was the better in every one of 2,000
  resamples of the dates. The best possible in that league, knowing the planted strengths, is about
  12.9 for the margin. The made-up scores are noisier than real ones, so only the comparison carries
  over.

## On real seasons

Run in dev on 6 December, once each team's possessions were counted (before that every fit had no
game; see [counting each team's possessions](2026-12-06-counting-team-possessions.md)).

`swish backtest baseline` over 2024-25, at the afternoon cutoff, 1,230 games, with I1's k at 15:

| | Margin MAE | Margin bias | Total MAE | Total bias |
| --- | --- | --- | --- | --- |
| Baseline | 11.199 | +0.660 | 14.616 | -0.990 |
| League average | 12.646 | +0.144 | 15.832 | -1.082 |
| Closing line | 10.515 | +0.226 | 14.084 | -0.818 |

The baseline beat the league average by 1.447 points on the margin (1.239 to 1.658 in 90% of
resamples of the dates) and by 1.216 on the total (0.919 to 1.524), better in every resample. It was
0.683 behind the closing line on the margin and 0.532 on the total. Rosters and injuries, which the
line knows and the anchors don't, come with steps 1.4 and on.

`swish backtest tune I1` over 2022-23 to 2024-25 (3,690 games) on the grid of half-lives 10, 20 and
40, k 8, 15 and 30, and offseason games 6, 12 and 24:

- **k.** The smaller the k, the better the margin at every half-life: at a half-life of 20, k 8 gave
  10.817 to 10.832 across the three offseasons, k 15 gave 10.897 to 10.902 and k 30 gave 11.065 to
  11.095. The best, half-life 20, k 8 and offseason 24, was 0.080 better than the registry's (0.056
  to 0.102) and better in every resample, and its neighbours agree. **k is now 8.** It is the edge of
  the grid, so 4, 6, 8 and 11 are to be tried next.
- **Half-life.** 20 was best at k 8 and k 15 on the margin, with 40 close behind. It stays at 20.
- **Offseason games.** Within 0.015 of each other at every half-life and k: it stays at 12.
- **The total** preferred a half-life of 10 at k 8 (14.681), 0.021 better than the registry's and
  better in 83% of resamples, which isn't enough to change it.

## Left for later

- **Tuning on real seasons.** I1's k has been tuned (above), and lower values are still to try. I2's
  and G4's settings are next, each with `swish backtest tune`.
- **Refitting daily.** One line, and the tune command's walk can score it against the weekly refit.
- **Games with no possessions counted** are left out of the fits. On the first real-data run that was
  every game, since the game loader never wrote the count: see
  [counting each team's possessions](2026-12-06-counting-team-possessions.md). With the count written,
  three held games are left out, and no estimate from the box score stands in for them.
- **Saved fits.** Each Monday's fit as a `fitted_features` row of `model.model_versions`, with step
  FB5.
- **The spread around the averages**, and the chance of overtime, with the simulator's stage 1.
- **The market's probability**, with the pricer.
