# Rebounding size

Decided 2026-12-11, while building step 2.5: what the two fives' combined rebounding and their
heights add to the rebound draw (F5). These are the choices the design left open. The code is in
`swish.features.sizes`, `swish.models.sizes` and `swish.backtest.sizes`. It follows
[assists, blocks and rebounds](2026-12-11-assists-blocks-and-rebounds.md), which has the players'
rebounding shares (C10, D6), and [crashing the glass](2026-12-11-crashing-the-glass.md), which has
what a team adds to them (E3).

**Nothing here has been run on a real season yet.** Every number is a starting value. What to run
is at the end.

## What is built

| Feature | What it gives | Read by |
| --- | --- | --- |
| F5 Rebounding size | For the game, three slopes on the log odds that a rebounded miss goes to the offense: `offense_effect`, for each 1 the log of the offense's combined strength is above `usual_offense_strength`; `defense_effect`, the same of the defense's against `usual_defense_strength`; and `height_effect`, for each inch the offense's five is taller than the defense's on average. For each player, `height` in inches where one is on file, and for the game `league_height` for a player without one | The rebound draw |

It enters at stage 2 with a `lineup_weight`.

The design has F5 as the "combined rebounding rates and heights of each side's five", which
enters the rebound draw. As a candidate it has each player's effect on his team's rebound rate
while on the floor, from a regularized regression, in place of the players' own shares.

## Why the shares alone fall short

The rebound draw already combines the ten players' rates: each player's share on his side is a
strength, and the offense's chance is its strengths over both sides'. Two things are missing from
that rule.

- **A share was earned beside a player's usual teammates.** Five strong rebounders on the floor
  together compete with each other for the same misses, so they should get less than their five
  shares add up to. The rule gives them all of it.
- **Size is in the rule only as far as the shares hold it.** A player with few misses behind him
  is near the league's share whatever his height, and a small five may give up rebounds its
  players' shares don't show.

## The choices

- **Three slopes across the league, on top of the rule.** The log odds the rule gives are the
  log of the offense's combined strength less the log of the defense's. F5 adds a slope times
  how far each of those logs is from the league's usual, and a slope times the difference in
  height. A slope of nothing leaves the rule as it is. An `offense_effect` of -0.2 says a five
  whose shares add up to 10 percent more than usual gets 8 percent more, not 10.
- **The usual strength is the one whose log is the mean over the league's rebounded misses**, for
  each side. Two usual fives are moved by nothing.
- **Height is the mean of the five on offense less the mean of the five on defense, in inches.**
  One number and not two, since what matters at the rim is who is taller than whom. A player with
  no height on file has the league's: the mean over the players on the floor for the misses the
  fit read.
- **They are fitted once a week on the rebounded misses of this season and last**, by which fives
  were on the floor, one after another: the offense's strength, then the defense's with the
  first already in, then height with both in. Each is pulled toward nothing by k misses, 5000 to
  start. Height comes last so that it has only what the combined shares leave.
- **A player's strength in the fit is his share over those two seasons**, pulled toward the
  league's by 80 misses, as crashing the glass reads it. The possession model's strengths are
  C10's and D6's, which weigh recent games more. The two are close, and what is fitted is a
  slope on a distance from the usual, which a small difference in level hardly moves.
- **It moves the log odds by no more than 0.5 either way.**
- **The candidate regression is not built.** It would replace the shares in the rebound draw,
  where this adds to them, and it is only worth its cost if this shows that the plain shares
  miss something.
- **Weight and wingspan are not in.** Height is on file for nearly every player. The other two
  are the size prior's (P2), which is still to come.

## The model

`swish.models.sizes`:

- **`sizes_of(context, player_ids)`** lays the players' heights out by place, with the usual
  strengths and the three slopes, the weight already in.
- **`laid_strengths(laid, offense, defense)`** and **`strengths(shares, offense, defense)`** give
  each side's combined strength as the rebound draws have it, for many misses and for one.
- **`taller(given, offense, defense)`** gives how many inches taller the offense's five is.
- **`more_offensive(given, mine, theirs, inches_taller)`** gives what is added to the log odds.
  It is added to what `swish.models.crashing.more_offensive` gives for the two teams, and the
  sum is the last argument of `laid_out.rebound` and `shares.rebound`.

A context without F5 gives slopes of 0, and without the argument each draw is what it was.

## The score

`swish backtest sizes` builds the shares beside the shooter and F5 for each game at the run's
cutoff, and scores whether each rebounded miss went to the offense by log loss, with the ten
players' shares alone and with the sizes in. It is given over every miss and once more over the
fives on offense with fewer than 50 earlier chances together, which is the design's test of step
2.5. Under it is the offense's share that was expected each way and what happened, by how far
the sizes were expected to move it. `swish backtest tune F5 --draw sizes` scores other settings
of k and of the weight.

## What to run

From `swish_sim`, after `uv run swish db copy`:

```
uv run swish features leaks --at "2025-01-15 17:00" --stage 2
uv run swish backtest sizes --from 2024-10-22 --to 2025-04-13
```

The leak check should say no feature changed. I'd expect the offense's slope to be below 0 and
the defense's above 0, each well short of 1 in size, if strong rebounders together get less than
their shares add up to. Height's may be near nothing, as a player's share already holds most of
what his height does. The score with the sizes in should be no worse than without, and better on
the fives that have seldom played together. If it isn't, the weight goes to 0 and F5 is not kept.

Still to do: tuning k and the weight on 2022-23 to 2024-25, and the candidate regression if this
shows the plain shares miss something.
