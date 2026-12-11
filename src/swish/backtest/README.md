# swish.backtest

The harness, scoring, reports and the residual audit.

- Design: [Backtest and scoring](https://docs.google.com/document/d/1dSMqilE7oqz1ozIgC_x8L93159iwZ1p5DiAaTuVWcJY/edit?tab=t.eg2d4o5hyhjz)
- May import from: common, db, features, models, overrides, simulator and pricer.

**Status:** a thin slice, built as step FB4 of the feature builder so the baseline's steps can be
tested as they land. It walks past dates one at a time, scores the naive references and the baseline,
and compares two versions by resampling game dates. Eleven commands read it, listed below. A game's
margin and total are set against the closing line (`baseline`), each player's chance of playing
against who was available (`availability`), each player's minutes and box score line against what he
did (`minutes`, `stats`) and their ranges against how often they held it (`ranges`), each team's
projected five against who started (`starters`), and each player's chance of entering against whether
he did (`entry`). `references` scores the naive references alone, and `tune` scores the baseline
under other settings of one feature's numbers. Three commands are stage 2's: `templates` counts how
often a team has enough rotations of its own that fit a game, `draws` scores the draws of a
chance from the players' own rates against the league's, by log loss on the chances of past games,
and `tendencies` scores each team's pace and how often it runs against the league's.
It writes nothing: the tables, the saved scores, the experiment log and the scores
against the market's probabilities are still to come. The choices made are in
[the scoring slice](../../../docs/decisions/2026-12-05-the-scoring-slice.md),
[the team anchors](../../../docs/decisions/2026-12-05-the-team-anchors.md),
[who plays](../../../docs/decisions/2026-12-05-who-plays.md),
[player statistics](../../../docs/decisions/2026-12-08-player-statistics.md),
[the range of a line](../../../docs/decisions/2026-12-08-the-range-of-a-line.md),
[player offense rates](../../../docs/decisions/2026-12-11-player-offense-rates.md),
[shooting fouls and free throws](../../../docs/decisions/2026-12-11-shooting-fouls-and-free-throws.md) and
[template coverage](../../../docs/decisions/2026-12-11-template-coverage.md), which has the count
on 2024-25.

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
  for each rostered player, and `league_rate(registry)` one rate for everybody. `steps` gives the
  chance built up a group of its regression's terms at a time, each as a registry, so each group is
  scored against the model without it. A projection can carry a word, its group, and the chance
  carries the player's status: `calibration_by_group` sets the chances given against how often those
  players were available for each status, and `calibration` does it band by band. `counts_missing`
  sets the number of a team's players who weren't available against the number their chances gave,
  each player taken to be drawn on his own.
- **Whether a player started is a target too**, `started`: 1 for a player on a team's list who
  started and 0 for one who didn't, whether or not he played. `projected_five(registry)` gives each
  rostered player's chance of starting and marks the five projected to start, and `last_games_five`
  gives the five who started the team's last game. `fives` turns either walk's rows into one row for
  each team in each game, the number of its five who started set against five, which is what the two
  are scored and compared on. Each projector says which team a player is named for, so a
  player named for one team who starts for the other, having been traded, counts for neither, and
  `fives` takes the walk's `unscored` projections too, so a team none of whose five were on its
  list is given none right. `not_all` is the loss for the whole five: 1 where it wasn't right.
- **Whether a player entered is a target as well**, `entered`: 1 for a player who was available and
  played, and 0 for one who dressed and sat by the coach's decision. A player who wasn't available
  has no result, so a projection for him is counted with those left out. `chance_of_entering(registry)`
  gives the baseline's chance, with the player's band of games entered as its group, and
  `entered_share(registry)` his own share, which is the reference.
- **The closing line is read after the walk**, as the results are: for each game, the spread and the
  total most books posted in its closing snapshot.
- **The season held back, 2025-26, is refused** unless the walk is told a stage is finished.

## The commands

| Command | What it does |
| --- | --- |
| `swish backtest references --from 2024-10-22 --to 2025-04-13` | Scores the naive references over a stretch of past dates: each rostered player's minutes and box score counts by his season average and by his last five games, and each game's margin and total by the league's average. Says the mean absolute error and the bias of each, and whether the last five beat the season average. `--run` picks the morning, afternoon or pre_tip cutoff. It reads the working copy, so run `swish db copy` first. Writes nothing. |
| `swish backtest baseline --from 2024-10-22 --to 2025-04-13` | Scores the baseline over a stretch of past dates. So far that is each game's margin and total, built up a step at a time: the team anchors, the roster adjustment, and the effects of rest, of travel and of altitude, each where the registry uses it. Says each step's mean absolute error and bias and whether it beat the step before, then the baseline, which is the last step, against the league average and the closing line on the games both have. The steps are then shown again for the games in which a team was missing a regular, where the roster adjustment is judged, and for the games in which a team was on the second night of a back-to-back, had come 1,000 miles or more, or was 3,000 feet or more above what it is used to, where those three are. Takes `--run` as well, reads the working copy and writes nothing. |
| `swish backtest availability --from 2024-10-22 --to 2025-04-13` | Scores the chance that each rostered player is available: that he plays, or sits by the coach's decision. It is scored a step at a time: one league rate given to everybody, the rate for his injury status, then with each group the registry uses added in turn, each compared with the step before. The groups are the reason, the hours until the tip, his history, his team's adjustment, his own and rest on second nights. The registry has his team's adjustment switched off (`use_team` on A2), so it has no step. Two tables then set the chances given against how often those players were available, by status and by the size of the chance, and a third sets the number of regulars each team was missing against the number the chances gave. At `--run pre_tip` a last step adds what each team has posted in the NBA's lineups file. Takes `--run` as well, reads the working copy and writes nothing. |
| `swish backtest minutes --from 2024-10-22 --to 2025-04-13` | Scores the baseline's minutes for each player who played, a step at a time: his recent minutes as they are, then those scaled to the team's total under each player's ceiling, then from his full-strength minutes with the shifts for teammates who may sit, then with position in the prior of a shift and with a team's minutes by position held to their usual range where the registry uses them, then with the shares of a player's minutes in his first games back, through a listing and on a heavy night, one at a time, then with the chance of entering by rank and with a starter's ceiling for the projected five, then with a deep reserve's chance of entering and each player's share of his minutes moved for the chance that the game ends far apart, the last being the baseline's. At `--run pre_tip` the last step adds what each team has posted in the NBA's lineups file, and the steps before it are without it. Each is set beside the season average and the last five games, and compared with the step before and with the last five games. The same is then shown for the teams that were missing a regular, for the players in their first five games back from an absence, for the players listed as doubtful, questionable or probable outside a ramp, for the players on the second night of a back-to-back, and for the players in games the baseline expected to end 8 points apart or more. Takes `--run` as well, reads the working copy and writes nothing. |
| `swish backtest starters --from 2024-10-22 --to 2025-04-13` | Scores the five each team is projected to start: its usual starters who can play, with the teammate who has started in his absence in place of one who can't. Says how many of the five started on average and for what share of teams the whole five was right, beside the same for the five who started the team's last game, and compares the two on the starters each got wrong and on the teams without the whole five right. Where teams had posted a five in the NBA's lineups file by the cutoff, that five is scored too and the baseline is compared with it. Two lines say what became of the players each named who didn't start: out, dressed and sat, or off the bench. The same scores are then shown for the teams that were missing a regular. A last table sets each player's chance of starting against how often those players started. Takes `--run` as well, reads the working copy and writes nothing. |
| `swish backtest entry --from 2024-10-22 --to 2025-04-13` | Scores the chance that each available player enters the game: the league's for his rank among the teammates who can play tonight and for how often he has been entering. It is set against whether he did, by log loss, beside the reference, his own share of the games he was available for that he entered, and the two are compared. The same is then shown for the players who don't always enter. Two tables set the chance against how often those players entered, by how often they had and by the size of the chance. Where the registry moves a deep reserve's chance for the chance of a blowout, the baseline is also compared with the chance by rank alone, for the players who don't always enter and for those of them in games expected to end 8 points apart or more. Takes `--run` as well, reads the working copy and writes nothing. |
| `swish backtest stats --from 2024-10-22 --to 2025-04-13` | Scores the baseline's box score lines for each player who played: his points, rebounds, assists, threes, steals, blocks and turnovers, each his projected minutes times what he does for each minute. Each statistic is set beside his season average and his last five games, with the baseline against both, and the same is shown for the players in their first five games back from an absence and for those with no game of an earlier season, who are mostly rookies. Where the registry uses priors for players with little history, the lines are built up a prior at a time: first with the league's rate as every player's prior, then with the draft slot, size, age and experience, and the role cluster switched on in turn, each one the registry uses a step of its own compared with the step before. The last step is the baseline. The registry has age switched off (`age_prior` on C12), so it has no step. A step that projected just what the one before it did is said to have, since a prior with nothing to fit on changes nothing and would otherwise read as no better. |
| `swish backtest ranges --from 2024-10-22 --to 2025-04-13` | Says how often the baseline's 50 and 80 percent ranges held what happened, for the minutes and each of the seven statistics of every player who played, with the share below each range and above it. A count is taken as spread from half below it to half above, as the ranges are made. The same is shown for the players in their first five games back and for those with no game of an earlier season. The baseline passes where each range is within 3 percentage points of its stated share. Two more tables say where a range goes wrong: each count's ranges as they would have been had the minutes played been known, and both kinds of range for the lowest, middle and highest third of the players by how many were expected, with the minutes' own ranges by thirds of the minutes. A last table has what each count's chances were made of: the league's spread, growth and lift, and the shares of its points made in ones, twos and threes. |
| `swish backtest tune I1 --from 2022-10-18 --to 2025-04-13 --k 8,15,30` | Scores the baseline under each setting of one feature's numbers: every combination of the half-lives (`--half-life 10,20,40`, where `none` is no decay), the values of k (`--k`) and the feature's other tuned numbers (`--set offseason_games=6,12,24`), with the registry's own setting among them. Lists the margin and total error of each from the best, by `--by margin` or `--by total`, and compares the best with the registry's. `--by minutes` scores the baseline's minutes instead, `--by available` the chance of playing by log loss, `--by started` the chance of starting by squared error, `--by five` the projected five by the starters wrong for each team, `--by entered` the chance of entering by log loss, and `--by points` or another statistic the baseline's box score lines, listing all seven, as in `swish backtest tune B1 --from 2022-10-18 --to 2025-04-13 --half-life 4,8,16 --by minutes` and `swish backtest tune B4 --from 2022-10-18 --to 2025-04-13 --k 5,10,20 --set prior_share=0,0.5,1 --by minutes`. A feature whose entry has no k refuses `--k`: per-minute box rates have a k for each statistic among their tuned numbers, as in `swish backtest tune C12 --from 2022-10-18 --to 2025-04-13 --by points --set points_k=30,60,125`. `--draw` scores one draw of a chance in place of the baseline, by log loss with each player given his own rates, for the features the draw is scored from: `who`, `turnover`, `zone`, `foul`, `make`, `through` or `free-throw` for C1, C2, C3, C5, C7 and C8, `assist`, `block` or `rebound` for C4, C9, C10, D3 and D6, and `length` for E1 and `transition` for E2, which `swish backtest tendencies` scores, as in `swish backtest tune C3 --from 2022-10-18 --to 2025-04-13 --draw make --set above_break_three_k=300,600,1200`. It uses the pre-tip cutoff unless `--run` says otherwise, as `draws` does. Changes nothing: a better setting goes into `config/features.toml` by hand. The season held back is always refused. |
| `swish backtest templates --from 2024-10-22 --to 2025-04-13` | The template coverage check that stage 2's rotation timeline starts from. For each team in each game of the dates, counts the team's earlier games of this season and last under the same coach whose rotation fits the game: every one of its starters who could play that night started. Says for what share of team-games 5 or more fit, with none of a rotation's starters and top three reserves replaced for being unavailable, with at most one, at most two, and any number, over every earlier game and over the ones that ended under 20 points apart. The same is shown by how many games the team had played under its coach. It walks nothing and scores nothing: the starters and who was available are the box score's own. Reads the working copy and writes nothing. |
| `swish backtest draws --from 2024-10-22 --to 2025-04-13` | Scores the draws of a chance from the players' own rates, which is steps 2.2a to 2.2c of the possession model. For each game the rates are built from what was known at the run's cutoff: usage (C1), shot mix (C2), accuracy by zone (C3), assisted share (C4), shooting fouls drawn (C5), free-throw accuracy (C7), turnovers (C8), assist rate (C9), rebounding on offense (C10) and on defense (D6) and blocks (D3), and no other feature. Each chance of the game is then scored by log loss on ten draws: who of the five on offense ended it, whether it was a turnover, which zone the shot came from, whether a try drew a shooting foul, whether a shot that drew no foul went in, whether one that drew a foul did, whether each free throw of the trip went in, whether a make was assisted and by which teammate, whether a miss was blocked and by which defender, and which of the ten on the floor or which team got the rebound of a miss. Each is scored with every player given the league's rates and with each given his own, and the two are compared by resampling the dates. The fives on the floor are the fives who were, and heaves and garbage time are left out. A second table sets how often each thing was expected against how often it happened: by the chance a player was given of ending a chance, of the assist and of the rebound, by the kind of turnover, by the zone, for the fouls by what the shot was worth, and by who the rebound went to. Takes `--run`, which is `pre_tip` unless it is given, reads the working copy and writes nothing. |
| `swish backtest tendencies --from 2024-10-22 --to 2025-04-13` | Scores each team's pace and how often it runs, which is step 2.3a of the possession model. For each game, pace (E1) and transition frequency (E2) are built from what was known at the run's cutoff, and no other feature. The game's own possessions are then set against them, with each team given its own numbers and with every team given the league's: the seconds each team's possessions took to the end of their first chance, on average over the game, by absolute error, and whether each possession begun with the ball won in play ended within 8 seconds, by log loss. The two are compared by resampling the dates. A second table sets what was expected against what happened, by how far from the league's a team was expected to be. A chance the horn cut or that ended in a heave is left out. Takes `--run`, which is `pre_tip` unless it is given, reads the working copy and writes nothing. |

## The modules

| Module | What it holds |
| --- | --- |
| `walk.py` | `walk`, and `walk_each` for several projectors through shared readers, the runs' cutoffs, the targets, and reading what happened. |
| `scoring.py` | The losses, `calibration`, `calibration_by_group`, `counts_missing`, `compare_by_date`, and `compare_sums` for two versions already added up by date. It reads nothing. |
| `references.py` | The naive references: season average, last five, league average. |
| `baseline.py` | The baseline as projectors: a game's margin and total, each player's minutes from full strength or from his recent minutes, and his recent minutes before they are scaled. `score_steps` gives the margin and total built up a step at a time: the team anchors alone, which is the registry with I3 and I4 dropped and no effect of rest, travel or altitude, then the roster adjustment, then the effects of rest (G1), travel (G2) and altitude (G3), each as the registry with the later ones switched off. A step the registry doesn't use is left out, and the last is the baseline. `games_with` marks the games in which a team comes with some amount of one condition, which the margin and total are also scored on. `minutes_steps` gives the minutes built up a step at a time, each step as the registry with the later ones switched off, and for the pre-tip run with the posted lineup as the last. `first_games_back`, `listed_players`, `heavy_nights` and `lopsided_games` mark the players the minutes are also scored on: in their first games back, playing through a listing, on a second night, and in games the baseline expects to end 8 points apart or more. |
| `availability.py` | The chance of playing as a projector, one league rate as its reference, the regulars alone, and `steps`: the chance built up a group at a time, with the posted lineup as the last step of the pre-tip run. |
| `starters.py` | The baseline's starters as a projector, each player's chance of starting with the projected five marked, the five who started each team's last game as its reference, the five a team had posted by the cutoff, `fives`, which turns a walk's rows into one row for each team in each game: how many of its five started, and `misses`, which says what became of the named players who didn't start, read from the box scores' own lists. |
| `entry.py` | The chance of entering as a projector, with the margin's part or by rank alone, a player's own share of games entered as its reference, and a marker on the players who don't always enter. |
| `stats.py` | The baseline's box score lines as a projector, one projection for each statistic of each player, `line_steps`, the lines built up a prior at a time from the league's rate as every player's prior, and a marker on the players with no game of an earlier season. |
| `ranges.py` | The ends of the baseline's 50 and 80 percent ranges as projectors, one for each end, and `coverage`: the share of results inside a range, below it and above it. `ends_and_parts` gives with them what each range was made of, each number of the model's `Made` as a projector, `ends_given_minutes` the ends a count's ranges would have had if the minutes played had been known, from those numbers, and `thirds` the players split in three by how many were expected. |
| `tune.py` | A registry for each setting of a grid of one feature's numbers. |
| `market.py` | The closing spread and total of each game, as a reference. |
| `templates.py` | The template coverage check: a team's `Night`, `replaced`, which says whether one night's rotation fits another and how many of its eight would be replaced, and `covered`, the count of a team-game's library that fits. |
| `draws.py` | `walk_draws`: the ten draws of a chance scored on the chances of past games, each date's losses added up under the players' rates and under the league's, with how often each thing was expected and happened. `score_chance` scores the seven draws of `swish.models.draws` on one chance and `score_credits` the assist, the block and the rebound of `swish.models.shares` on one shot. `walk_draws_each` scores them under several registries in one walk, which is how `tune --draw` tries a feature's numbers. `registry_of` gives a registry that builds only the features the draws read, or only those behind one draw. |
| `tendencies.py` | `walk_tendencies`: each team's first chances in the games of past dates set against pace (E1) and transition frequency (E2) as `swish.models.tempo` reads them, under the teams' own numbers and under the league's, with what was expected and what happened by how far from the league's a team was expected to be. `walk_tendencies_each` scores several registries in one walk, for `tune --draw length` and `--draw transition`. |
| `queries.py` | Every SQL statement: the harness's own, the closing lines', and the references', which name only the reader's views. |
| `cli.py` | The commands. |
