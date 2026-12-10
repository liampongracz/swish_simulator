# The leak check

Decided 2026-12-05, while building feature builder step FB2: the leak tests, run on every registered
feature. The design asks for "an automated check that no input to a past game's features was learned
after the cutoff, and that adding later games does not change them", and for every feature to give
"the same value with every odds table emptied". These are the choices it left open. The code is in
`swish.features.leaks`, and its statements are in `swish.features.queries`, under `FORGET`.

Nothing here was measured on real data. The check is tested on a small database made by hand and was
timed on a made-up one of five seasons. Its first run on dev's games is still to come.

## What the check does

It works each game's features out three times, on a scratch copy of the database:

1. as the copy came;
2. with every odds table emptied;
3. with everything learned after the cutoff taken out as well.

A value that differs between 1 and 2 means its feature reads the market. One that differs between 2
and 3 means its feature reads past the cutoff. A feature that passes gives the same values all three
times. The order is what lets the check say which of the two a leak is.

The check runs on every feature the registry builds, with no list of its own to keep up, so a new
feature is covered the day it is declared.

## The rule is said twice

The reader's views already apply the cutoff. The check would prove nothing if it asked the views what
came later. So the rule is written a second time, as what a database would **not** have held yet,
table by table:

| Table | What it forgets |
| --- | --- |
| `core.games` | A game whose result wasn't known is on the schedule and not played: no score, status scheduled, nothing loaded |
| `core.team_games` | A team's row of such a game says who plays whom and where, and has no box score. Its stored rest and travel go too, since 2026-12-10: see below |
| `core.player_games` | No player has a line in such a game |
| `pregame.injury_reports` | A report printed after the cutoff is gone |
| `pregame.lineups` | A lineup known after the cutoff is gone |
| `ref.rosters` | A spell whose start was learned after the cutoff is gone, and one whose end was learned after it is open again |

A game's result counts as known by the same 6:00 AM rule the reader uses, from one function,
`results_through`. That rule has its own test.

Two tests hold the two statements against each other on a database with rows on both sides of a
cutoff. After the forgetting, the reader at the cutoff sees every row it saw before, so nothing that
was known was taken. And a reader opened a year later sees no more than that, so nothing later was
left.

## Choices

- **A row that stays is emptied by naming what is kept.** The rule for `core.games` lists the
  schedule's columns, and every other column is emptied. A result column added to the table later is
  forgotten without anyone remembering to add it. The other way round, a new column would stay in the
  scratch copy and a feature that read it would pass.
- **Every table a view reads needs a rule, or a reason it needs none.** The check follows each view of
  the reader down to its tables, through `api.game_context` and any other view between. It stops if
  one has no rule in `FORGET` and no line in `TIMELESS`, which so far holds only `ref.venues`. A view
  added for possessions or referees can't be forgotten by the check, because the check won't run
  until it has the rule. A view that reads the market stops it too.
- **The check deletes, so it runs only on a copy it made.** `check` copies the database to a temporary
  folder, as the deploy's rehearsal does, and the functions that delete refuse any paths but the test
  environment's. On the Mac the copy is a clone: moments, and no space beyond the rows that change.
  Nothing it builds is saved in the feature cache, since a context built on a scratch copy isn't the
  database's.
- **It catches a feature that goes round the reader too.** The reader refuses a statement that names a
  table, and a test holds that no feature's module opens the database. A feature that found another
  way would still change when the rows it read were taken out.
- **A run that had nothing to forget says so.** At a cutoff later than everything in the database, no
  feature can change, and the check would pass a leak. The command says that the run proved nothing
  and asks for an earlier cutoff.
- **The test in the repository needs later rows in every table with a rule.** Its made-up database
  stands as a database does long after the cutoff: the day's games and later ones are final. The test
  fails if a rule took out no rows, so a new rule brings new rows with it.

## What the check was shown to catch

Each of these is a test with a planted feature:

- one that reaches round the reader for the game's own final score;
- one that reaches round the reader for a betting line;
- one that reads a view written without the cutoff's rule, for each of the six tables, and for both
  halves of the roster's rule: an arrival not yet known and a leaving not yet known.

On a made-up database of five seasons, 6,500 games and 195,000 player lines, the check of one day's 8
games took 3 seconds, with half the database taken out of the copy.

## What it doesn't see

- **A row changed in place after the cutoff with no trace.** The NBA corrects a box score days later,
  and the database holds only the corrected one. The frame's note accepts that. The same holds for a
  tip time moved after the cutoff, and for what `ref.players` says of a player today.
- **A feature that leaks only where the database has nothing later.** The check sees the games and
  cutoffs it is run on. That is why it runs in the tests on a database built to have later rows
  everywhere, and in dev on real days.
- **Fitted features.** A rating refitted each week must be fitted only on games before each cutoff.
  The check will see it if the fit is done inside the build. A fit saved ahead in a file is outside
  the database, and steps 1.1 and FB5 must keep its date with it.

## The stored rest and travel, after the code review

Added 2026-12-10. The review of stage 1 found a leak the check had passed. The schedule parser stores
each team's rest and travel in `core.team_games`, worked out from the team's game before, and it
skips a game that was postponed. It skips every game postponed to date. So a row of tonight's game
could say three days of rest because last night's game was called off, hours before anyone knew
that. `known_team_schedule` passed those columns through, and the rule for `core.team_games` kept
them as part of the schedule, so the check forgot nothing and saw no change.

Both halves are put right:

- **The view works the rest and the travel out itself**, from `known_schedule` and the games that
  weren't known to be postponed at the cutoff. A test holds it equal to the stored columns once
  every postponement is known, and another holds the hours before the morning after a postponement.
- **The check no longer keeps the stored columns.** They aren't a fact of the schedule: they depend
  on which later games were played. A feature that read them again would change when they are taken
  out, and a planted view of them is one of the tests.

A row that loses only its stored rest isn't counted among the rows forgotten. Every game still to
be played has such rows, however little was learned after the cutoff, so counting them would stop
the check from ever saying "nothing in the database was learned after this cutoff". The rule lists
the four columns as worked out, apart from the columns it keeps.

## Left for later steps

- **The first run on real games**, in dev: `swish features leaks --at` with a cutoff some weeks back.
- **A live run and a backtest at the same cutoff read the same report.** That is step FB5, where the
  live path exists to compare.
- **The players a run projects.** The roster's boundary is tested on the reader's view, and the check
  covers any feature that reads it. Step 1.2 builds the first one.
