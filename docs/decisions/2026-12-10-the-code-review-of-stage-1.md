# The code review of stage 1

Decided 2026-12-10, after stage 1's features were built and before stage 2 began. The code as it stood
at commit `f9453c2`, feature set `fs_2b87f67c1428`, was read by a second reviewer, who listed twenty
findings: four high, ten medium and six low. This note says what was done about each, in the review's
own numbering, and what was decided against.

Nothing here was measured on real seasons. Each fix is held by a test on a made-up database. The
fixes that can move a number on record are marked, and the commands that check them are at the end.

## The high findings

### 1. A postponement was known before it happened

The schedule parser stores each team's rest and travel in `core.team_games`, worked out from the
team's game before. It leaves out a game that was postponed, and it leaves out every game postponed
to date. `known_team_schedule` passed the stored columns through. So at 5:00 AM on the morning after
a game was called off, a team already had three days of rest, while the count of its games in the
last seven days still held the game. The leak check kept those columns as part of the schedule and
saw nothing.

- **The view works them out.** `known_team_schedule` gives `rest_days`, `is_back_to_back`,
  `travel_miles` and `tz_shift_hours` from `known_schedule`, with the same arithmetic as the parser
  and the games that weren't known to be postponed at the cutoff. A test holds the view equal to the
  stored columns once every postponement is known.
- **The check forgets the stored columns.** They aren't a fact of the schedule, so the rule for
  `core.team_games` no longer keeps them, and a view that read them again is caught.
- **G1, G2, A2, A4 and B10 have a new version**, since each reads the view.

The parser still writes the columns, for readers that want today's word and have no cutoff.

### 2. A shift's prior could be many times the regular's minutes

B4's prior hands a regular's minutes to his teammates in proportion to their room. A teammate's room
counts by how often he enters in the pool, and whole in his own share. A player who entered one game
in ten and held most of the room was handed ten times the regular's minutes: 320 for a regular of 32,
and B3 then took that out of the games the regular missed, down to 308 minutes below zero.

- **The prior is held to the player's own room and to the minutes handed out.** Neither bound moves
  a prior on a team with room to spare, which is every team but one whose regulars all sit at their
  ceilings.
- **B3 is still allowed below zero.** It is for a player who plays only when a regular is out, and
  the shift is added back on the nights the regular sits. Holding it at zero would give him the
  shift twice.

**This can move the minutes on record**, though only for the teams the bound reaches.

### 3. At the pre-tip run, the scaled minutes had the posted lineup

`swish backtest minutes --run pre_tip` builds the minutes a step at a time, with the posted lineup
(A5) as the last step. Every step before it was to be without the lineup. The scaled minutes were
built from the whole registry, and they take each player's chance of playing, which the lineup
replaces. So the second step had the lineup and the third lost it.

- **The scaled minutes are built without A5** wherever the lineup is a step of its own.

**The pre-tip ladder on record changes**: the scaled minutes will be worse than they were shown, and
the step with the shifts better against them. The baseline's own number doesn't change.

### 4. A short half-life lost every digit

C12's spread and lift are fitted against each player's rate as it stood before each game. Those sums
were one running sum over every player in turn, with each value made larger by its age, and a
player's own were what was left after taking away the sum before him. At a half-life of one game the
running sum reached 10^24, and a player late in the order was left with nothing. At the registry's
half-life of 20 games the loss was in the thirteenth digit.

- **Each player's season is summed on its own**, a game at a time: the sum so far, made a little
  less, plus the game before. C12 has a new version.

## The medium findings

### 12. Leak tests that could not have failed

Five of the features' own leak tests said that tonight's game was played and left it scheduled, so
its rows could never be read, and P3's had no later game at all. Each asked only that the check
forgot some row of any table.

- **Each test finishes tonight's game and plays a later one**, with rows that would move its feature.
- **Each names the table whose rows had to be forgotten**, through `Checked.forgot`. It matters
  more since finding 1: a team's rows of the games still to be played always have their stored rest
  to lose, so the total alone says nothing.

## What to run

From `swish_sim`, on `main` once the fixes are merged. Each reads the dev copy and writes nothing
but the feature cache, which the new feature set fills again.

```
uv run swish db copy
uv run swish features leaks --at "2025-01-15 17:00"
uv run swish backtest minutes --from 2024-10-22 --to 2025-04-13
uv run swish backtest minutes --from 2024-10-22 --to 2025-04-13 --run pre_tip
```

The leak check should say no feature changed. The minutes should stand within a hundredth of the
4.675 on record, and the pre-tip run gives the ladder as it should have been.
