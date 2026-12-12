# Crashing the glass

Decided 2026-12-11, while building the first part of step 2.3b: a team's rebounding beyond what
its players' rebounding explains (E3). These are the choices the design left open. The code is in
`swish.features.tendencies`, `swish.models.crashing` and `swish.backtest.crashing`.

**Nothing here has been run on a real season yet.** Every number is a starting value. What to run
is at the end.

## What is built

| Feature | What it gives each of the game's two teams | Read by |
| --- | --- | --- |
| E3 Crashing the glass | `offense_rebounds_beyond` and `defense_rebounds_beyond`: what the team adds to the log odds that a rebounded miss goes to the offense, on its own misses and on its opponents', against an average opponent | Who gets the rebound |

It enters at stage 2 with the league's number, `league_rebounds_beyond`, and a `weight`, which is
how much of a team's effect the rebound draw uses.

The design has E3 as "the team's offensive rebound rate beyond what its players' rebounding
explains, and the rate its defense allows beyond its players", with a half-life of 30 games. It is
the first of step 2.3's team effects that sit on top of the players' rates. E4, the shot profile
a defense allows, and E5, a team's fouls, are still to come.

## What the players explain

The rebound draw already knows who is on the floor: each player's share of the rebounds on his
side (C10 on offense, D6 on defense) is a strength, each side as a team has the league's share,
and the offense's chance of a rebounded miss is its six strengths over all twelve. A team of good
offensive rebounders is therefore already expected to get more of its misses. What E3 measures is
what that rule leaves over: a team that sends four to the glass by choice, or one that runs back
on defense and gives the rebound up.

- **For each rebounded miss in the window, the offense's chance under that rule is worked out
  from the ten on the floor.** A player's share is his own over this season and last, pulled
  toward the league's by 80 rebounded misses on the floor, which is the k C10 and D6 start from.
  It is a plain count over the window: the recency and the layers of C10 and D6 are left out, so
  that the whole league's shares are read once a week and not rebuilt for every past game.
- **What is left over in a game is the rebounds the offense got less the ones expected**, over
  the game's rebounded misses, turned into log odds at the league's rate: a difference in the
  share divided by p(1 − p), where p is the league's share of rebounded misses that go to the
  offense. Over the range teams differ in, that is the shift in log odds that gives the
  difference.
- **One regression across the league gives each team's two effects**, as pace's does (E1): a
  game's leftover is the league's, plus the offense's effect, plus the opponent's defense's, the
  effects pulled toward zero by k games. A game counts by its recency and by its rebounded
  misses, 45 of them as one game. This season and last, with the offseason counted as 12 more
  games, and a half-life of 30 games, as the design has it.
- **k starts at 20 games.** A game's offensive rebounds are a noisy measure, around 45 trials at
  a rate near 0.27, and what is left after the players are taken out is smaller than a team's
  whole rate. It is to be tuned.

A player's own share already has some of his team's habit in it: a big man on a team that crashes
gets more offensive rebounds for it. So part of a team's tendency is in its players' shares and
only the rest is here. That is as the design words it, and it is why the feature is judged by
what it adds to the players' shares and not against the league's rate.

A miss with other than five listed on a side is left out, with heaves, garbage time and the
preseason, as the rebounding shares leave them out.

## The model

`swish.models.crashing` reads the feature once for a context:

- **`more_offensive(given, offense_team_id, defense_team_id)`**: what the two teams add to the log
  odds that a rebounded miss goes to the offense. It is the offense's effect plus the defense's,
  each against the league's number, times the weight. Two average teams add nothing, and so does
  a team the context says nothing of. No pair of teams adds more than 1 in log odds either way.
- **The league's own leftover is not added.** It is what the feature's plain counts leave over
  across the league, near zero, and says nothing of the shares the draw itself reads.
- **`to_the_offense(chance, more)`**: a chance moved by that much.

Both rebound draws take it as their last argument: `swish.models.laid_out.rebound(laid, offense,
defense, more_offensive)` for many misses at once, where it is one number or one for each miss,
and `swish.models.shares.rebound(given, offense, defense, more_offensive)` for one. The chances of
the offense's five and the offense as a team are scaled together so that their sum moves by that
much in log odds, and the defense's six are scaled to the rest. Who gets it within a side is as
it was. Without the argument each draw is what it was before.

## The score

`swish backtest crashing` builds the shares beside the shooter and E3 for each game at the run's
cutoff and sets the game's own rebounded misses against them twice: with the ten players' shares
alone, and with what the two teams add. What is scored is whether each rebounded miss went to the
offense, to a player or to the team, by log loss, with the game dates resampled. A second table
sets the offense's share expected under each against what happened, by how far the two teams were
expected to move it.

`swish backtest tune E3 --from ... --to ... --draw crashing --k 10,20,40` scores other settings of
k the same way, and `--set weight=0,0.5,1` of the weight.

The design's test of step 2.3, team rebounds and totals, waits for simulated games.

## What to run

From `swish_sim`, after `uv run swish db copy`:

```
uv run swish features leaks --at "2025-01-15 17:00" --stage 2
uv run swish backtest crashing --from 2024-10-22 --to 2025-04-13
```

The leak check should say no feature changed. The backtest should show the log loss with the
teams a little below the players alone, and the gain will be small: most of what makes a team a
good rebounding team is its players. What matters is that it is there in 95 percent of resamples,
and that in the second table the pairs of teams expected to move the offense's share up did get
more of their misses than the players' shares gave. If it isn't, E3 is switched off by its weight
and is not kept.

Still to do: tune k and the weight on 2022-23 to 2024-25, E4 and E5, and team rebounds per game
once the simulator reads `more_offensive`.
