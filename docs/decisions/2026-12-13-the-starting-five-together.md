# The starting five together

Decided 2026-12-13, for step 2.1a of the minutes and rotation model, the templates. It adds to
[rotation templates](2026-12-11-rotation-templates.md).

The code is `_together` and `_moved` in `swish.models.rotation`.

## Why

The fourth run of [stage 2 in the loop](2026-12-13-stage-2-in-the-loop.md) found the starting five
on the floor together 11.65 minutes a game where they played 13.25. The fit that moves each
template's substitutions until every player has his minutes for tonight left each half's opening
stint as it was, and then moved the substitutions wherever a gap was widest. A coach brings his
starters back together late in the second and fourth quarters, and the fit broke those stretches up
as readily as any other: on two weeks of 2024-25 (4 to 17 November, 110 games) the templates had
the starting five together 0.48 minutes in the second quarter and 0.54 in the fourth, against 1.15
and 1.15 as played.

## What the fit does now

Before the fit, each step at which tonight's starting five are all on the floor together in the
edited template is marked. A substitution that would change hands at a marked step is moved only
where no other move can close the gap, and before a substitution that ends a spell begun as a half
opened. The opening stints are still kept outright.

Keeping every such step outright was tried first. It put the five together 14.33 minutes a game
(1.65 in the second quarter, 1.84 in the fourth), more than was played, and left some players up to
two minutes short of their minutes, which the fit is there to give them.

## On two weeks of 2024-25

`swish backtest rotation --from 2024-11-04 --to 2024-11-17`, for each team-game on average:

|                                          | before | now   | played |
| ---------------------------------------- | ------ | ----- | ------ |
| minutes the starting five played together | 11.95  | 12.37 | 12.60  |
| in the second quarter                     | 0.48   | 0.77  | 1.15   |
| in the fourth quarter                     | 0.54   | 0.72  | 1.15   |
| times a player came on                    | 25.26  | 25.19 | 27.20  |
| length of a spell, in minutes             | 8.01   | 8.03  | 7.64   |
| spread of a spell's length, in minutes    | 6.03   | 6.06  | 3.97   |
| log loss on who is on the floor           | 0.4690 | 0.4673 |       |

The templates and stage 1's minutes stay 1.95 minutes apart for a player.

## The spread of a spell's length is still wide

The spells are a little long on average and much more spread than real ones. A count of every
spell in the templates of one week (4 to 10 November) before and after they were edited for
tonight's players: before, the spread is 4.48 minutes, near the 3.97 played; after, 6.06. The edit
makes both ends: spells of one half-minute step, 2.9 percent of spells before and 8.7 percent after,
as the fit moves a substitution a step at a time and a spell is shortened to one step without
ending, and spells of 24 minutes or more, 0.4 percent before and 2.6 percent after, where a player's
spells either side of a rest are joined once the rest is moved away. With the templates fitted to
stage 1's minutes with no game-to-game swing (B1's `spread_scale` at 0) the spread after editing is
5.52, so about a fifth of the widening comes from the swing and the rest from the fit.

Three changes were tried and dropped: filling a player's minutes a run of steps at a time (no
change), tidying each one-step spell into its neighbours after the fit (the spread didn't move, as
the steps went to long spells), and moving a substitution that would join two spells only where no
other could (5.98, with more code than it is worth). What would close it is a fit that gives and
takes whole spells and rests, with the length of a real spell as its prior, which is a part of the
step-by-step model of [the step-by-step model waits](2026-12-12-the-step-by-step-model-waits.md).

## To run

On the MacBook, from `~/projects/NBA_SIM/swish_sim`:

```
uv run swish db copy
uv run swish backtest rotation --from 2024-10-22 --to 2025-04-13
```
