# The margin and the minutes

Decided 2026-12-08, after baseline step 1.4 gave the baseline an expected margin. Two parts of the
minutes model waited for it: the third adjustment of step 1.3d, "starters lose minutes in likely
blowouts", and the deep bench of step 1.3e, which enters when a game is out of reach. The code is
`swish.features.team_strength` (I1), `swish.features.minutes` (B1 and B10), `swish.models.margin`,
`swish.models.baseline`, `swish.models.entry` and `swish.backtest`.

**Judged on 2024-25:** the deep reserves' chance of entering is kept, and the share of a player's
minutes is switched off. The numbers are in "On real seasons" at the end of this note.

## What the design asks for

- Part 3, "how long": "starters lose minutes in likely blowouts", as one of three adjustments to a
  player's minutes, with the return from an absence and the heavy schedule.
- "Deep bench": the players at the end of the bench enter mostly in games that are out of reach.
- I4 "gives the minutes model its expected margin".

## The shape of it

How far apart a game ends isn't known before it. Its chance is. So there are two halves:

1. **What a band of margin means**, which the feature builder fits from past games by how they
   ended: the share of his minutes a player plays in a game that ended that far apart (B10), and
   how much likelier a deep reserve is to enter one (B1).
2. **How likely each band is tonight**, which the model works out from the baseline's expected
   margin and how far margins fall from it (I1).

The baseline weighs the first by the second. A game between equals is given nearly the usual
minutes, and one with a 12 point favorite has its starters' minutes trimmed a little and its bench
a little likelier to empty.

- **Why not fit minutes on the expected margin directly**, as the earlier notes planned. That fit
  needs the expected margin of every past game as it stood before the game: a saved context for
  each, two seasons back, and a refit whenever the ratings' settings change. The final margin is in
  the database for every game, the fit by it is a plain count like workload's, and the expected
  margin is used only at the end, where tonight's is known. The two halves can also be judged
  apart: the bands' chances against how games ended, and the shares against the minutes.
- **Why it isn't circular.** The expected margin moves the minutes, and the minutes move the
  expected margin through the roster adjustment. The chance of each band is worked out once, from
  the margin with the minutes as they stand before any of this. The baseline's final margin then
  uses the moved minutes, and isn't fed back again: a few minutes moved between teammates change
  a team's lineup impact very little.

## The bands

Four bands of a game's final margin, either way: under 10 points, 10 to 19, 20 to 29, and 30 or
more. A game the home team loses by 25 empties the benches as one it wins by 25 does. The feature
builder and the models share the one list, in `swish.features.minutes`.

- **Either way, and not by who won.** The winner's starters and the loser's both sit the end of a
  blowout. A split by side would halve every count, and the difference between the sides is small
  beside the difference between a blowout and a close game. It can be added if the real seasons
  show the favorite's starters are trimmed more than the underdog's.

## How far margins fall from the ratings (I1)

`margin_spread` is new in I1: the root of the mean square of each game's margin less what the
fitted ratings say of it, over the games the ratings were fitted on, with the same recency weights.
It is the league's, refitted each Monday with the ratings.

- **It is measured on the games the ratings were fitted to**, so it is a little narrower than a
  projection's real miss. With a pull of 8 games on two seasons the difference is small. If the
  backtest shows the bands' chances off, the spread of the baseline's own past misses can take its
  place.
- **One spread for every game.** A game with a regular out, or early in a season, is less certain.
  That is for the simulator, which draws the game.
- **The total's spread beside it, added on 2026-12-11.** `total_spread` is the same measure of the
  two teams' points together, each game set against the ratings fitted without it, as the margin's
  has been since the code review of stage 1. The simulator's first stage draws a game's total
  around its projection by it, where it had a fixed 18.5 points. Nothing in the baseline reads it.

## The chance of each band (`swish.models.margin`)

The margin is taken to fall around the expected one like a bell curve as wide as the spread. A
final margin is a whole number, so "under 10" is within 9.5 points either way, and the others
follow. With a spread of 12.5 points:

| Expected margin | Under 10 | 10 to 19 | 20 to 29 | 30 or more |
|---|---|---|---|---|
| 0 | 55% | 33% | 10% | 2% |
| 6 | 50% | 34% | 13% | 3% |
| 12 | 38% | 34% | 20% | 8% |

These are from the curve, with a made-up spread: no real season is behind them.

## A player's share of his minutes by the margin (B10)

- **Fitted like workload's share**, from the same lines: for players of a role, by whether they
  started their last game, and a band of level, 10 to 19 minutes a game, 20 to 29, or 30 and more.
  A cell's share is the players' minutes over their levels in the games that ended in the band,
  against the same over every game of that role and level. It is pulled toward 1 by B10's k,
  30 player-games, and refitted each Monday over this season and last.
- **Each of tonight's players is given four numbers**, one for each band, for his role and level.
  The baseline multiplies his starting minutes by their average, weighed by tonight's chances,
  before the team's minutes are scaled. So what the starters give up goes to their teammates, as
  with the other shares.
- **A player under 10 minutes a game has none.** For him the margin's part is whether he enters.
- **It has its own switch**, `margin_minutes`, apart from `workload_minutes`, which stays off.

## A deep reserve's chance of entering by the margin (B1)

- **For the ranks from ninth down**, in three groups: 9th and 10th, 11th and 12th, 13th and lower,
  by standing among the teammates available that night, as the chance by rank is.
- **A group's number for a band is its rate of entering the games that ended in it, over its rate
  in all games.** The rate in a band is pulled toward the group's own by `entry_k` player-games.
  It is the league's, and counted in the same pass as the chance by rank.
- **The baseline multiplies a deep reserve's chance by rank by the average of his group's four
  numbers**, weighed by tonight's chances, and holds it to 1. Over the league's usual mix of games
  the average is 1, so the chance by rank is left where it was on the whole.
- **A rank between two is deep from 9 on.** A teammate ahead who may sit moves a player up by the
  chance that he does, so the tenth man with a doubtful teammate ahead may stand at 9.5, which is
  deep, and the ninth at 8.5, which isn't.
- **Its switch is `enter_by_margin`.** It needs `enter_by_rank` on, since it moves that chance.

## How it is scored

- `swish backtest minutes` has two more steps before the baseline: "with blowouts", the deep
  reserves' chance of entering, and "with the margin", each player's share. Each is compared with
  the step before. The same is shown for the players in games the baseline expected to end 8
  points apart or more, which is the segment the margin's part is judged on.
- `swish backtest entry` scores the chance of entering with the margin's part in it, and sets it
  against the chance by rank alone for the players who don't always enter, overall and in the
  games expected to end 8 points apart or more.
- **8 points** is where the segment starts, not a number the model uses. Roughly a quarter of NBA
  games are expected to end that far apart. That is a rough figure, not one from the database, and
  the command says how many games the segment has.

## On a made-up league

The made-up league's minutes don't depend on the margin, and its scores are noisier than the NBA's,
with a spread of 20 points. For the games of 2025-01-15 every share and every ratio came out between
0.94 and 1.06, and over the 107 games of 2025-01-06 to 2025-01-19 the baseline's minutes error was
the same to the third decimal with the two parts and without, 3.116. So the parts do no harm where there is nothing to
find. Whether they find the real effect is for the real seasons.

## On real seasons

2024-25, the afternoon run, 1,230 games, feature set fs_3a1b4b5c6d4c, with both parts on. The rule
is the one every step of the minutes has had: better on its own segment in 95 percent of resamples
of the dates, and no worse over all.

**The deep reserves' chance of entering (B1), "with blowouts" against "with entry":**

| Players | Minutes error before | After | Difference | Better in |
| --- | --- | --- | --- | --- |
| In games expected to end 8 points apart or more (8,915) | 4.721 | 4.713 | -0.008 | 100.0% |
| All who played (26,145) | 4.677 | 4.675 | -0.002 | 99.7% |
| With a regular missing (19,699) | 4.843 | 4.841 | -0.002 | 98.0% |

The chance of entering itself, for the 13,088 times a player who doesn't always enter was
available: a log loss of 0.5596 against 0.5617 by rank alone, better in 99.5 percent of resamples.
For the 4,435 of them in games expected to end 8 points apart or more it was 0.5364 against 0.5401,
better in 97.9 percent, and the mean chance given went from 66.9 to 69.2 percent where 69.5 percent
entered. **Kept.**

**The share of a player's minutes (B10), "the baseline" against "with blowouts":**

| Players | Minutes error before | After | Difference | Better in |
| --- | --- | --- | --- | --- |
| In games expected to end 8 points apart or more (8,915) | 4.713 | 4.713 | +0.000 | 50.0% |
| All who played (26,145) | 4.675 | 4.673 | -0.002 | 91.2% |
| With a regular missing (19,699) | 4.841 | 4.839 | -0.001 | 82.3% |
| In their first five games back (2,643) | 4.739 | 4.741 | +0.002 | 18.2% |
| On a second night (4,779) | 4.873 | 4.875 | +0.002 | 24.2% |
| Playing through a listing (1,268) | 4.349 | 4.342 | -0.007 | 97.0% |

It did nothing on the segment it was built for and fell short of 95 percent over all, so
**`margin_minutes` is 0.** At 0 the feature doesn't fit the shares at all (`minutes_share` in
`swish.features.minutes` skips the fit), and at 1 it fits them and uses them again.

Why the share finds so little is likely the size of what there is to find. An expected margin of
8 points moves the chance of a game ending 20 or more apart by a few points of probability, and a
starter loses a few minutes in such a game, so the expected change is a fraction of a minute
against a typical miss of nearly 5. The deep reserves gain more because entering at all is the
larger part of their minutes. That reading isn't measured here.

The baseline's minutes with the share off are the "with blowouts" line: 4.675 against 5.131 for the
last five games.

## What is left out for now

- **The favorite's side.** See "The bands".
- **Garbage time in a player's statistics.** The design leaves it out of skill rates. That is for
  step 1.5.
- **The simulator's own blowouts.** Stage 2 plays the game and can sit starters when its own
  margin runs away. These shares are the baseline's, which plays no game.
