# Tables for what the league fits

Decided 2026-12-11, before stage 2's first feature. It takes up finding 14 of
[the code review of stage 1](2026-12-10-the-code-review-of-stage-1.md), which named four shapes that
would cost more in stage 2 and left them for stage 2's design. The code is in `swish.features`:
`tables.py` is new, and `context.py`, `define.py`, `builder.py`, `cache.py` and `leaks.py` carry it.

Nothing here was measured on real data, and nothing should measure differently: the numbers a model
reads are the same numbers, held another way. What to run to confirm that is at the end.

## What was wrong

A feature gave only values: a number or a word about the game, a team or a player. So what a feature
fitted across the league went into every game's context as values with no team and no player, and a
key that had nowhere else to go went into the name. Recent minutes (B1) gave
`enters_50_to_74_at_3`, `likelier_9_to_10_in_20_to_29` and `miss_28_or_more_at_95`, some 200 of them.
Three things followed.

- **The models parsed names.** `swish.models.entry` took the rank and the band back out of
  `enters_50_to_74_at_3`, and the ranges rebuilt a band's misses from 27 names. A table that lost one
  of its 27 was noticed only because the model counted them.
- **Every game's file held the week's tables.** They are the same for every game from one Monday to
  the next, and each context's Parquet file had its own copy.
- **Stage 2 has nowhere to put what it fits.** Its features fit more across the league than stage
  1's did, and its models are fitted objects. Neither is a row about a game.

## A feature gives values and tables

**A value is about tonight's game, a team in it or a player in it. A table is what a feature fitted
across the league, given whole.** A table is a frozen dataclass with `Table` as its base, defined in
the feature's own module, and a feature gives one with `asked.table(...)` beside its values. A model
asks the context for it by the feature and the class:

```python
entries = context.table("B1", EntryChances)   # None where the registry has it off
entries.at(3, "50_to_74")                     # the chance, or None
```

- **The class is the name.** A feature gives at most one table of a kind, and two stop the build.
  The reader gets a typed object, so a key is a key and a field has a type the checker holds.
- **A table holds plain things**: numbers, words, dates, tuples, sets, dictionaries and other frozen
  dataclasses. Anything else is refused when the feature gives it, since a table must have one text
  to make its name from. A number that isn't finite is refused too.
- **A feature that needs another's table** is handed it: `asked.table_of("P1", AgeLevels)`.

## A context names its tables, and they are kept once

- **A table has a digest**: a hash of its feature, its kind and everything it holds, the same
  whatever order its dictionaries were filled in.
- **The context's hash takes in each table's digest**, so two contexts are the same only if their
  values and their tables are.
- **A saved context names its tables and doesn't hold them.** The Parquet file is the values, as
  before, with the feature, kind and digest of each table in the file's own metadata. The table is
  kept once under `data/<env>/features/<feature set>/tables/`, in a file named for the three. Every
  game of the week names the same file. A new Monday's fit has another digest and another file.
- **A context whose table can't be read back is built again.** That covers a file that is gone, one
  that holds something other than its name says, and one written by a class that has since been
  renamed.
- **The leak check holds a table's entries as it holds values.** Each number and word of a table
  has a place, such as `by_rank[[3,"50_to_74"]].rate`, and an entry that changes between the three
  builds is a leak named by its place.

## What moved, and what stayed

**Moved to a table: every family of league values that had a key in its name.**

| Feature | Table | What it holds |
| --- | --- | --- |
| B1, recent minutes | `EntryChances` | The chance of entering by rank and band, and how many times likelier a deep reserve is to enter by the band of margin |
| B1, recent minutes | `MinutesMisses` | How far minutes fell from what was expected, at each percent, by band of expected minutes |
| C12, per-minute box rates | `CountSpreads` | Each statistic's spread, growth and lift, and the shares of the league's makes worth one, two and three |
| G1, G2, G3 | `ConditionEffects` | What each condition adds to the points a team scores and allows, and what is usual of it at home and away |
| P1, age and experience | `AgeLevels` | The level each statistic's rate starts from |

**Left as values: the league's single numbers**, such as I1's `league_per_100` and `margin_spread`,
I2's `league_pace_per_48`, G4's `home_per_100`, A2's `league_chance` and B2's `starter_high_minutes`.
Each is one number with a plain name and nothing to parse. Some of them depend on tonight's game:
the league's pace is the pace of games of tonight's kind. And a missing one already means something
to the baseline. Moving them would change how the models read them and gain nothing.

The six features that give a table have a new version, so the feature set is new: B1 7, C12 11,
G1 4, G2 3, G3 2 and P1 3. No setting changed.

## A game's minutes are worked out once

The baseline's scores, lines and ranges all start from a game's minutes, and each worked them out
for itself. The expected margin needs them without the margin's own part, so a game's minutes were
worked out six times or more for one context, with the chance of playing and the confirmed fives
several times inside each.

**A context remembers what was made of it.** `context.once(key, work)` works something out the first
time it is asked for and hands back the same thing after. The baseline's minutes, its team scores,
the chances of playing and the settled fives go through it. What is remembered is no part of the
context: it isn't in the hash, two contexts with the same values and tables are still equal, and a
changed copy of a context starts with nothing remembered.

## What waits

The review's other two shapes are left for the change that next touches them, as it proposed.

- **One statement for a team's schedule.** Rest (G1), workload (B10) and the team context each count
  a team's games of the days before in a statement of their own. Stage 2's schedule features are the
  next to read them, and the one statement comes with those.
- **One ladder for a backtest's steps.** The four ladders each switch parts of the registry off in
  turn in their own way. Stage 2 scores its features a step at a time by log loss, and the one
  ladder comes with the first of those backtests.

## What to run

From `swish_sim`, on the branch or on `main` once this is merged. `swish db copy` replaces the
working copy, and the rest read it and write nothing.

```
uv run swish db copy
uv run swish features registry
uv run swish features leaks --at "2025-01-15 17:00"
uv run swish backtest baseline --from 2024-10-22 --to 2025-04-13
uv run swish backtest minutes --from 2024-10-22 --to 2025-04-13
uv run swish backtest ranges --from 2024-10-22 --to 2025-04-13
```

The registry should name a new feature set and say the code and the registry agree. The leak check
should say no feature changed. Its count of values won't be the 30,076 of the last run, since each
number of a table is now counted by itself. Every number of the three backtests should be the one on
record in [the code review of stage 1](2026-12-10-the-code-review-of-stage-1.md), to the last digit
shown: the margin 10.846 and the total 14.536, the minutes 4.674, the minutes' ranges 49.3 and 79.1
percent and the points' 47.7 and 78.0. A number that moved is a fault in this change and not a
finding.
