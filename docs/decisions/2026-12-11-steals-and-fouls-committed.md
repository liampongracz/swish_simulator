# Steals and fouls committed

Decided 2026-12-11, while building step 2.4a: the first of what the five on defense do to a
chance. Who stole the ball on a turnover with a steal, who was charged with a shooting foul, and
how much a five that steals or fouls more than most moves the chance of each. These are the
choices the design left open. The code is in `swish.features.shares`, `swish.models.against` and
`swish.backtest.draws`. It builds on [player offense rates](2026-12-11-player-offense-rates.md),
[shooting fouls and free throws](2026-12-11-shooting-fouls-and-free-throws.md) and
[assists, blocks and rebounds](2026-12-11-assists-blocks-and-rebounds.md).

**Nothing here has been run on real seasons yet.** Every k, half-life and weight is a starting
value. What to run is at the end.

## What is built

| Feature | What it gives each rostered player | Read by |
| --- | --- | --- |
| D4 Forced turnovers | `steal_rate`: his steals over the chances the opponents ended while he was on the floor | Who stole the ball, and how often this five takes it |
| D7 Fouls committed | `shooting_foul_rate`: the shooting fouls he was charged with over the opponents' tries while he was on the floor | Who was charged, and how often this five fouls a shooter |

Both enter at stage 2. Each gives the game the league's rate for one defender and its
`lineup_weight`, the model's number for how much of a five's rates moves a chance.

## A rate is for each opportunity on the floor

As the shares beside the shooter are, each rate is counted over what the player was on the floor
for, from the five on defense at the chance:

- **D4** over the chances the opponents ended while he defended: the ones ended by a field goal
  attempt, a trip to the line from a shooting foul or a turnover, which are the chances the
  turnover draw is made on. The league's rate is its steals over five times its chances, as five
  defenders were on the floor for each.
- **D7** over the opponents' tries while he defended, a try being a field goal attempt or a
  fouled miss, which is what the foul draw is made on. A foul on a make counts as one. The
  league's rate is the shooting fouls charged to a defender over five times its tries.

Heaves and garbage time are left out, the preseason is left out, and the playoffs are counted
with the regular season, as for the other rates.

**Half of each catalog entry waits.**

- D4 has the charges a player draws beside his steals. A chance doesn't say who drew an offensive
  foul, so an offensive foul stays a turnover without a steal, with no defender credited.
- D7 has the fouls that aren't on a shot. They came with the step that draws them, 2.6a: see
  [the fouls that aren't on a shot](2026-12-11-other-fouls.md).

**How each is read.**

- **D4 reads three seasons as one tally**, with a half-life of 80 of the player's own games and
  each offseason counted as 20 more, as blocks (D3) are read. Steals are rare, one for every
  sixty or seventy chances a defender is on the floor for, so the rate needs the seasons. It is
  pulled toward the league's by a k of 1,000 chances.
- **D7 reads this season and last** in two layers: this season's rate, with a half-life of 30
  games, is pulled toward last season's by a k of 800 tries, and last season's toward the
  league's by the same. How a player fouls moves with his role and his minutes, so the newest
  games are worth more.
- **The league's rates are as of the latest Monday**, over the same seasons as the players'.

The catalog's priors, size and role for both, wait with the role and size priors of the other
stage 2 rates.

## Who is credited

`swish.models.against` draws the defender among the five on the floor: his rate over the five's
sum. With five of the league's rate each is as likely as another, which is the reference the
backtest scores against. A steal credited to a player who wasn't among the five, or a chance
with other than five defenders listed, is left out of the score and counted.

## What the five do to the chance

The draws of step 2.2 start from the player with the ball alone. A five's rates, summed and set
against five times the league's, say how often this five takes the ball or fouls a shooter as a
multiple of what five average defenders do: `steals_against` and `fouls_against`. A five at 1.2
steals a fifth more often.

The chance is moved in odds, as the design has every later step move a draw:

- **The turnover.** The odds that the player loses the ball to a steal are multiplied by the
  five's ratio raised to D4's `lineup_weight`. A turnover without a steal keeps its share of what
  is left, so a five that steals more makes turnovers likelier overall and shots a little rarer.
- **The shooting foul.** The odds that his try draws a foul are multiplied by the five's ratio
  raised to D7's `lineup_weight`, for a try worth two or three and for a try from a zone.

**The weight is a number to tune, and starts at 1.** A weight of 0 leaves the player's own chance
as it was and 1 moves it by the whole ratio. Two things pull against each other. The defenders'
rates are already pulled toward the league's, which argues for a weight above 1. And part of a
defender's steals come from the ball handlers he happened to face, which the offense's own rate
already has, which argues for less. The backtest settles it.

**It is a ratio and not a regression.** The design's defense has a fitted effect for each
defender, as step 2.4b builds for shot zones and makes (D1, D2, D5). A steal and a foul are
credited to one defender by name, so the counted rate says directly who is behind them, and one
weight for the five is what is left to fit. If the weight tunes well away from 1, or the bands
below come out uneven, the regression is the next thing to try.

## How it is scored

`swish backtest draws` scores the five on defense after its ten draws, on the same chances:

- **Who steals it** and **who is charged**, by log loss, with every defender given the league's
  rate and with each given his own. Even odds among five is a loss of 1.6094.
- **The turnover and the shooting foul against the five**, by log loss, from the player's own
  rate alone and with the five's rates in. The reference here is step 2.2's own score, as that is
  what the defenders have to add to.

A table shows each defender's chance against how often he was the one, by the chance he was
given, and another shows how often a steal and a foul were expected alone and with the five,
against how often they happened, by where the five stood against five average defenders: under
0.85 times, 0.85 to 0.95, 0.95 to 1.05, 1.05 to 1.15, and 1.15 or more. If the weight is right,
"with five" follows "happened" from band to band where "alone" stays flat.

Each is kept where it is better in 95 percent of resamples of the game dates.

## What to run

```
uv run swish db copy
uv run swish features leaks --at "2025-01-15 17:00" --stage 2
uv run swish backtest draws --from 2024-10-22 --to 2025-04-13
```

And to tune, each by the draw that reads it:

```
uv run swish backtest tune D4 --from 2024-10-22 --to 2025-04-13 --draw stealer --k 300,1000,3000
uv run swish backtest tune D7 --from 2024-10-22 --to 2025-04-13 --draw fouler --k 250,800,2500
uv run swish backtest tune D4 --from 2024-10-22 --to 2025-04-13 --draw turnover-against --set lineup_weight=0,0.5,1,1.5,2
uv run swish backtest tune D7 --from 2024-10-22 --to 2025-04-13 --draw foul-against --set lineup_weight=0,0.5,1,1.5,2
```

## What waits

- Charges drawn, and the fouls that aren't on a shot.
- The role and size priors.
- The offense's part in a steal beyond the player's own turnover rate: a five that passes more
  loses the ball differently from one that doesn't.
- A defender's foul trouble, which changes how he defends and how long he plays.
