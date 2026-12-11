# The referee crew

Decided 2026-12-11, while building step 2.6a: what tonight's officials add to the fouls, beyond
what the teams and the players on the floor would draw (G5). These are the choices the design
left open. The code is in `swish.features.referees`, `swish.models.referees` and
`swish.backtest.referees`. It follows
[the team foul tendency](2026-12-11-the-team-foul-tendency.md), whose leftovers it is fitted on.

**Nothing here has been run on a real season yet.** Every number is a starting value. What to run
is at the end.

## What is built

| Feature | What it gives | Read by |
| --- | --- | --- |
| G5 Referee crew | For the game, `crew_shooting_fouls` and `crew_other_fouls`: what its officials add to the log odds that a try draws a shooting foul, and that a chance has a foul that isn't on a shot. With them `officials`, how many the crew has | The shooting foul and the fouls not on a shot |

It enters at stage 2 with a `weight`.

The design has G5 as "each official's fouls per possession relative to what the teams would
draw, from a regression controlling for teams; the crew value combines the three", over three
seasons with a large k.

## A new view of the reader

The feature reader had no view of the referee assignments. `known_referees` is new: every row of
`pregame.referee_assignments` known at or before the cutoff, with the game, the official, his
role and when it was known. The leak check has a rule for the table, so a version of the page
posted after the cutoff is forgotten with everything else that came later.

Two things about that table are worth knowing:

- **A game no saved referee page lists has the crew of its box score**, taken as known from 9:00
  AM Eastern on the day of the game, which is about when the page posts a day's crews. That is
  every game before the page was collected, so on a past season the crew "known that morning" is
  the crew that worked. A late change of official isn't seen. The referee parser decided this,
  and the feature takes it as it stands.
- **An official named before his first game here has no ID until that game is loaded.** The view
  shows the ID he was given later. The page had his name, and the fit has never seen him either
  way, so he adds nothing.

## The choices

- **Fitted on what the defenders' rates left over**, the same leftovers the team foul tendency
  (E5) is fitted on: for each team's chances with the ball in each game, how far the log odds of
  a foul were from what the five defenders on the floor give. A regression on fouls for each
  possession would charge an official with the players he happened to see. This one starts from
  what the players leave.
- **One regression for each kind of foul, refitted each Monday.** What was left over is the
  league's, plus the offense's of the season, plus the defense's of the season, plus an effect
  of each official who worked the game. An official's effect is pulled toward nothing by k of a
  team's games, 150 to start, which is 75 games of his. A team's is pulled by 20, as E5's is.
- **The teams are in the fit and their effects are thrown away.** They are there so that an
  official isn't charged with the teams he saw. E5 has the teams' numbers, fitted its own way.
- **The crew's value is the sum of its officials' effects.** Each row of the fit has every
  official of its game in it, so the sum is what the fit gives for those officials together.
  The alternate is left out. An official the fit never saw adds nothing.
- **Two seasons, not the design's three, and every game alike.** The leftovers are read for E5
  already, over this season and last, so the crew costs one more small fit a week and no more
  reading. A third season would need the leftovers read again over a longer window. It is the
  first thing to try if the crew helps.
- **No heavier weight on the crew chief.** The design has it as a candidate once a season of
  referee pages gives the roles. The box scores give none.
- **The crew is the latest version of the page known at the cutoff.** A change posted before the
  cutoff stands in for the morning's crew. A game with no crew known has no value, and the
  model adds nothing.
- **A crew adds or takes no more than 0.5 in log odds**, which is far past anything a fit
  should give.

## The model

`swish.models.referees`:

- **`crew(context)`** reads the crew's two values and the weight, once for a context.
- **`more_shooting_fouls(given)`** and **`more_other_fouls(given)`** give what the crew adds to
  each kind of foul: its value times the weight, the same whichever team defends.

Each goes on top of what the defending team adds (`swish.models.team_fouls`). The draws take the
sum of the two as their last argument, as they took the team's alone.

## The score

`swish backtest referees` builds the rates of a chance, the fouls, E5 and G5 for each game at
the run's cutoff, and scores the game twice: with what the players' rates and the defending team
give, and with what the crew adds to that. The scores are the team foul tendency's: whether each
try drew a shooting foul, by log loss, and how many fouls not on a shot each team drew, by the
loss of a count. Under them is what was expected each way and what happened, by how far the crew
was expected to move it. A game whose crew wasn't known at the cutoff isn't scored.
`swish backtest tune G5 --draw crew-shooting-fouls` and `--draw crew-other-fouls` score other
settings of k and of the weight. The walk is `swish.backtest.team_fouls`'s, which now takes what
is added and what it is scored against.

## What to run

From `swish_sim`, after `uv run swish db copy`:

```
uv run swish features leaks --at "2025-01-15 17:00" --stage 2
uv run swish backtest referees --from 2024-10-22 --to 2025-04-13
```

The leak check should say no feature changed. An official's effect is small beside the noise of
a game's fouls, so the gain, if there is one, will be small: what matters is whether it is there
in 95 percent of resamples, and whether the crews expected to call more did. If it isn't, the
weight goes to 0 and G5 is not kept. `swish backtest stage-2` runs it with the rest.

Still to do: tuning k and the weight on 2022-23 to 2024-25, a third season in the fit, and the
crew chief's weight once the pages have a season of roles.
