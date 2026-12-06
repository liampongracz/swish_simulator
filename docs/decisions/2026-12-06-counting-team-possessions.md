# Counting each team's possessions

The first real-data run of `swish backtest baseline` over 2024-25 projected no game, and
`swish backtest tune I1` over three seasons found nothing to score under any setting.

## What was wrong

The team anchors (I1, I2) and the home edge (G4) rate points by possessions, and read each team's
possessions in a game from `core.team_games.possessions`. The data dictionary says that column is
counted from `core.possessions`, and the table was made with it, but the game loader never wrote it:
its update of a team's line sets the box score counts and leaves the possessions alone. So every game
in the database had none, `GAMES_TO_FIT` left every game out as one whose possessions weren't counted,
and each fit had nothing to fit.

The fixture tests of the features didn't catch it because they write the team lines themselves,
possessions included. The parser tests didn't because none looked at that column.

## What changed

- The loader counts each team's possessions from the possessions it has just written, in the same
  transaction, whenever it writes a game's events. A game held at the box score test keeps the events
  and the counts of an earlier load, or has none, as before.
- Migration `0019_count_team_possessions.sql` counts them for the games loaded before this, from the
  `core.possessions` rows already there. It changes no table, only fills the empty column, and running
  the loader again would give the same counts.
- The parser tests check the counts after a full load, after a load with no play-by-play, and after a
  held load that keeps an earlier load's events. A migration test checks the backfill on one game with
  events and one without.

## What it leaves

A game whose events never loaded still has no possessions and stays out of the fits. The note on
[possessions, chances and stints](2026-12-03-possessions-chances-and-stints.md) and the one on
[the corrections file](2026-12-03-the-corrections-file.md) put that at three games of the archive, so
the anchors lose almost nothing. Estimating a held game's possessions from its box score was left out
for that reason: it would mix two ways of counting for three games.

## Running it

In dev, after pulling: `uv run swish db migrate`, then `uv run swish db copy`, since backtests read the
working copy. The live database gets the migration from the next deploy, which migrates it and makes
its own working copy.
