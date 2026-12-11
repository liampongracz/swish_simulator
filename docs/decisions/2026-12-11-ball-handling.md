# Ball handling

Decided 2026-12-11, while building step 2.5: who takes over the ball when a team's main ball
handler sits (C11). These are the choices the design left open. The code is in
`swish.features.handling`, `swish.models.handling` and `swish.backtest.handling`. It follows
[the five on offense](2026-12-11-the-five-on-offense.md), which has the usage load (F1).

**Nothing here has been run on a real season yet.** Every number is a starting value. What to run
is at the end.

## What is built

| Feature | What it gives | Read by |
| --- | --- | --- |
| C11 Ball handling | For each player, `touches` and `passes` for each minute he plays, and `usual_touches`, the sum of touches of the fives he usually plays in. For the game, `handling_effect`: the slope that who ends a chance leans by | Who ends a chance |

It enters at stage 2 with a `lineup_weight`.

The design has C11 as "touches and passes per game from tracking box scores, with the unassisted
share of the player's makes", a candidate that "estimates who takes over the ball, and the
turnovers that come with it, when a primary handler is out". Under the model's known weaknesses
it says: when a high-usage player sits, the model raises every teammate's share in proportion,
and in practice the main ball handler often takes more than that.

## A new view of the reader

The feature reader had no view of the tracking box scores. `known_player_stats` is new: every row
of `core.player_game_stats`, the tracking and hustle box scores, of the games whose result was
known at the cutoff. The leak check has a rule for the table: the rows of a game whose result
wasn't known are forgotten.

One thing to know: a game's tracking numbers are taken as known when its result is, because
they are loaded with the game. Live, the tracking box score can be published some hours after
the final score. The features here are refitted each Monday and read a player's last games with
a half-life of 20, so a night's delay moves little, but a morning run the day after a game may
have one game fewer than a backtest of the same morning has.

## The choices

- **Touches and passes are for each minute, not for each game.** A player's minutes change from
  night to night, and what the model needs is how much he has the ball while he is on the floor.
  Each is his count over his minutes in the games of this season and last that the cameras
  counted, the newest counting most with a half-life of 20 games, pulled toward the league's by
  200 minutes.
- **Only touches move the model.** Passes are given, as the design lists them, and nothing reads
  them yet. The unassisted share of a player's makes is assisted share's (C4) and isn't repeated.
- **The lean is one slope on who ends a chance.** A player's share of his five's chances is his
  usage strength over the five's sum. With the lean, his strength is first multiplied by e to
  the power of the slope, times how far his touches are from the league's (his over the
  league's, less 1), times how short his five is of touches (the sum of the fives he usually
  plays in, less this five's sum, each player's touches over the league's). So a five short of
  its usual touches leans toward its ball handlers and away from those who seldom have the ball,
  a five with more than usual leans the other way, and a player in his usual fives isn't moved.
- **How short a five is, is against what each player is used to**, as the usage load and spacing
  are: the mean of the sums of the fives he has played in this season, by their chances.
- **The slope is fitted across the league each Monday** on the chances the players ended in this
  season and last, by the five on the floor, on top of the players' usage strengths of a season.
  It is pulled toward nothing by k chances, 5000 to start. `swish.features.fits.tilt` is new for
  it: the fit of how a choice among a few leans with one number, the same way `slope` fits how a
  yes or no does.
- **In the fit a player's touches are of his season**, every game alike, pulled toward the
  league's by 100 minutes. A player the cameras never counted has the league's.
- **It doesn't touch the turnovers.** The design's words have "the turnovers that come with it".
  A player who ends more chances already loses the ball more in the model, by his own turnover
  rate, and the usage load (F1) raises that rate when he is asked to do more. A slope of the
  turnover rate on a five's touches is left until this one has been scored.
- **A player's strength is multiplied or divided by no more than e**, which is far past anything
  a fit should give.

## The model

`swish.models.handling`:

- **`handling_of(context, player_ids)`** lays the players' touches over the league's and their
  usual sums out by place, with the slope and the weight.
- **`leans(given, five)`** gives, for many chances at once, what is added to the log of each of
  the five's strengths.

`swish.models.laid_out.who_ends` takes that as an optional last argument. Without it the
strengths stand alone, and a context without C11 leans nothing.

`swish.features.lineups.strengths_by_season` is new too: each player's usage strength of a
season, worked out once for the week. The usage load, spacing and creation read it where each
worked the same strengths out for itself, which gives the same numbers and saves the work.

## The score

`swish backtest handling` builds the rates of a chance and C11 for each game at the run's
cutoff, and scores which of the five ended each chance by log loss, with the five's usage
strengths alone and with the lean. It is given over every chance and once more over the fives
with fewer than 50 earlier chances together. Under it is the share of a five's chances each
player was expected to end each way and the share he ended, by how far his share was expected
to move. `swish backtest tune C11 --draw handling` scores other settings of k, of the weight and
of `own_k`.

## What to run

From `swish_sim`, after `uv run swish db copy`:

```
uv run swish features leaks --at "2025-01-15 17:00" --stage 2
uv run swish backtest handling --from 2024-10-22 --to 2025-04-13
```

The leak check should say no feature changed. The slope should be above 0 if ball handlers do
take more than their share when a five is short of touches. Most chances are played by fives
near their usual, so the gain over every chance will be small: what matters is whether it is
there in 95 percent of resamples, and whether the players whose share was expected to rise did
end more. If it isn't, the weight goes to 0 and C11 is not kept. `swish backtest stage-2` runs
it with the rest.

Still to do: tuning k and the weight on 2022-23 to 2024-25, and a slope of the turnover rate if
this one helps.
