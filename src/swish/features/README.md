# swish.features

The feature builder, with one module for each feature group of the catalog.

- Design: [Features](https://docs.google.com/document/d/1dSMqilE7oqz1ozIgC_x8L93159iwZ1p5DiAaTuVWcJY/edit?tab=t.2igu8v8zof5b)
- May import from: common and db.
- Reads nothing from the market schema, and no view or macro built on it. The models never see betting lines, and `tests/test_market_wall.py` holds that.

**Status:** every step of stage 1 is built: FB1 to FB5 and steps 1.1 to 1.6, as the table of build
steps below has them, and stage 2 has steps 2.2a to 2.2c, 2.3a, 2.4a and 2.4b, and the first part
of 2.1a. The
entry point, the reader that applies the cutoff, the registry, the feature sets and the cache are
built, and 45 features run through them, 26 at stage 1 and 19 more at stage 2:

- **Who plays.** A1, injury status and its history, with the share of his minutes a player plays
  through a listing; A2, the chance of playing; A3, return from absence; A4, rest on back-to-backs;
  A5, the lineup a team has posted; A6, the user's availability override.
- **Minutes.** B1, recent minutes, with the chance of entering and how far minutes fall from what
  was expected; B2, starter; B3, full-strength minutes; B4, minutes when a teammate sits; B10,
  recent workload; B12, the user's minutes override.
- **Box score.** C12, per-minute box rates.
- **The rotation, at stage 2.** B13, substitution pairs, with each team's past rotations on the
  half-minute grid.
- **A chance, at stage 2.** C1, usage; C2, shot mix; C3, accuracy by zone; C5, shooting fouls drawn;
  C7, free-throw accuracy; C8, turnovers.
- **Beside the shooter, at stage 2.** C4, assisted share; C9, assist rate; C10, offensive
  rebounding; D3, blocks; D6, defensive rebounding.
- **The five on defense, at stage 2.** D1, rim deterrence; D2, rim accuracy allowed; D4, forced
  turnovers, the steals; D5, three-point deterrence; D7, fouls committed, the shooting fouls.
- **A team's tendencies, at stage 2.** E1, pace on offense and on defense; E2, transition
  frequency.
- **The game.** G1, rest; G2, travel; G3, altitude; G4, home court.
- **Teams and impact.** I1, team offense and defense; I2, team pace; I3, player impact; I4, the
  roster-adjusted rating.
- **Players.** P1, age and experience; P2, size; P3, position scores; P4, the role cluster; P5, the
  draft slot.

One more, B5, the positional minutes pool, is declared and has its code, and is dropped: the
builder doesn't build it.

Whatever is fitted across the league is fitted as of each Monday: the regressions of I1, I2, I3 and
G4, A2's, the effects of G1 to G3 where they are on, the league's tables behind A1, A3, A5, B1, B2,
B4, B10 and C12, the position scores of P3 and P4, the curves of P1, P2 and P5, and at stage 2
the usage strengths of C1, the league's rates behind C2, C3, C5, C7 and C8, its shares behind
C4, C9, C10, D3 and D6, and the regressions of E1 and E2. The reader also
has each team's roster as it was known at the cutoff, `known_rosters`, from the table
`swish parse rosters` builds in `swish.parsers`. Every feature the registry builds is checked for
leaks, in the tests and by `swish features leaks` on real games. The baseline in `swish.models`
reads a context and gives a game's margin and total, and each player's minutes, line and ranges.

What was judged on 2024-25 is in `config/features.toml`, entry by entry. Twenty-three features are
marked kept, the four of step 2.2a among them. G1, G2, G3, B10 and P1 are still candidates: the conditions and the numbers they give
are built, and what was fitted on them made nothing better, so the effects of rest, travel and
altitude, both of workload's shares and age as a prior are switched off. A6 and B12 are candidates
too, as no past season has an override to judge them on. Parts of kept features are switched off
as well: A2's adjustment for each team, position in B4's prior, and a starter's ceiling for the
projected five in B2. I1's k and C12's are tuned on 2022-23 to 2024-25. The numbers of I2, G4, I3
and I4 are starting values still. The code review of stage 1 and what was done about it is in
[the code review of stage 1](../../../docs/decisions/2026-12-10-the-code-review-of-stage-1.md).
How a context holds what a feature fits across the league, which is the layout stage 2 builds on, is
in [tables for what the league fits](../../../docs/decisions/2026-12-11-tables-for-what-the-league-fits.md).
Stage 2's first features, what a player does with a chance, are in
[player offense rates](../../../docs/decisions/2026-12-11-player-offense-rates.md) and
[shooting fouls and free throws](../../../docs/decisions/2026-12-11-shooting-fouls-and-free-throws.md),
who is credited beside the shooter in
[assists, blocks and rebounds](../../../docs/decisions/2026-12-11-assists-blocks-and-rebounds.md),
a team's tendencies in
[pace and transition](../../../docs/decisions/2026-12-11-pace-and-transition.md),
and the five on defense in
[steals and fouls committed](../../../docs/decisions/2026-12-11-steals-and-fouls-committed.md) and
[the defenders' effects](../../../docs/decisions/2026-12-11-the-defenders-effects.md).
The choices made while building are in
[the feature builder's frame](../../../docs/decisions/2026-12-05-the-feature-builders-frame.md),
[building the rosters](../../../docs/decisions/2026-12-05-building-the-rosters.md),
[the leak check](../../../docs/decisions/2026-12-05-the-leak-check.md),
[the shared arithmetic](../../../docs/decisions/2026-12-05-the-shared-arithmetic.md),
[the team anchors](../../../docs/decisions/2026-12-05-the-team-anchors.md) and
[who plays](../../../docs/decisions/2026-12-05-who-plays.md).

## How it works

`build_context` is the one entry point. It takes a game and a cutoff and gives the game's **context**:
every feature of that game as it stood at the cutoff. Training, live runs and backtests all call it.

```python
from swish.db import visit
from swish.features import build_context, read_registry

registry = read_registry(runtime.settings.features)
with visit(runtime.paths) as db:
    context = build_context(db, runtime.paths, registry, "0022500615", cutoff)
context.of("G1")  # the values of one feature
context.table("B1", EntryChances)  # a table one feature fitted across the league, or None
context.hash  # a name for exactly this context
```

- **The cutoff is applied in one place.** A feature reads history only through the reader, `Known`,
  whose views let through what was known at the cutoff. A row with a time of its own, such as an injury
  report, is read if that time is at or before the cutoff. A game's result is read from 6:00 AM
  Eastern on the day after the game. The schedule is known ahead, and a game counts as postponed
  only once its day has passed: a team's rest and travel are worked out from the schedule as it was
  known then. A feature's statement that names a table is refused before it runs.
- **Every feature is declared once**, in `config/features.toml`: what it is, what it reads, its
  half-life, prior and k, the models that use it and its stage. A key the file shouldn't have stops
  every program when it starts. A feature declared with no code, code with no entry, a source the
  reader doesn't have and a tuned number only one side has each stop the builder.
- **A feature set is one version of the definitions.** Its ID is worked out from the registry: which
  features are built, and each one's stage, version, half-life, k and tuned numbers. Change any of
  those and the ID changes. Change only words and it doesn't. The first build with a new set writes its
  row in `model.feature_sets`.
- **A context holds values and tables.** A value is about the game, one team or one player. A table
  is what a feature fitted across the league as of Monday, given whole as a typed object: B1's
  chances of entering and misses of minutes, C12's spreads, the effects of G1 to G3 and P1's levels.
  A model asks for a table by its feature and its class, and gets None where the registry has the
  fit switched off.
- **A context is cached** as a Parquet file under `data/<env>/features/<feature set>/<season>/<game>/`,
  named for its cutoff and stage. The next build of the same game, cutoff, set and stage reads it back.
  The file holds the values and names the tables. A table is kept once, under
  `data/<env>/features/<feature set>/tables/`, for every game of the week that names it.
- **The same inputs give the same context**, to the last digit: the same values, the same tables and
  the same hash.
- **What is made of a context is worked out once.** `context.once` remembers it with the context, so
  the baseline's scores, lines and ranges all read one pass over a game's minutes.
- **Through one reader, a feature of a game is worked out once for each tuning.** A backtest opens one
  reader for a night's games and may build each game under several registries. A fit over the
  league's games is kept for the whole night, and a feature's values for a game are kept for as long
  as its version, half-life, k and tuned numbers are the same. Nothing is kept from one reader to the
  next, but for a Monday's fit in a backtest's walk: the walk hands its readers one place to keep
  fits, and `Known.weekly` works a fit out once for the week.
- **No feature reads the market or past the cutoff, and a check holds it.** The leak check works a
  game's features out three times on a scratch copy of the database: as it came, with the odds tables
  emptied, and with everything learned after the cutoff taken out. A value that changes is a leak,
  and so is any number of a table. It covers every feature the registry builds, without a list of
  its own.

## The commands

| Command | What it does |
| --- | --- |
| `swish features registry` | Lists every feature the registry declares, with its stage, status, version and tuning, and names the feature set they make. Says where the registry and the code differ. Changes nothing. |
| `swish features build GAME_ID --at "2026-12-05 17:00"` | Builds one game's features as they stood at a cutoff and says how many values and tables each feature gave, how many values are missing, and the context's hash. The time is Eastern unless it carries a zone. `--values` prints every value and every entry of every table, `--stage` builds for stage 2 or 3, and `--fresh` works the values out again and replaces the saved file. Writes the feature set's row the first time. |
| `swish features leaks --at "2026-11-20 17:00"` | Checks on real games that no feature reads the market or past a cutoff. It takes the games of the cutoff's day that hadn't tipped, or the game IDs you give, and says what it took out of its scratch copy and each value that changed. Pick a cutoff some weeks back, so there is something later to take out. It ends with an error if a value changed. The database is only copied, and nothing is saved. |
| `swish features update` | The daily update, which is the morning chain's step once it is switched on. Builds the features of each of today's games that hasn't tipped, as known now, works out the week's fits afresh and keeps them on disk for the day's runs, says how long that took, and then replaces the working copy as `swish db copy` does. Takes a day, `--at` for another cutoff and `--no-copy`. Safe to run twice. |

Run them from the working clone, where they read and write the dev database and `data/dev`.

## Adding a feature

1. Write its function in the module of its group, marked `@feature("B1")`. It is handed an `Asked`: the
   game, the cutoff, the reader and its own entry of the registry. It gives values with `asked.value`.
   What it fits across the league it gives whole, as a table: a frozen dataclass with `Table` as its
   base, defined in the same module and given with `asked.table`. A key belongs in a table's
   dictionary and never in a value's name.
2. Put its statements in `queries.py`. They may name the reader's views (`known_games`,
   `known_player_games` and the rest) and nothing else. If it needs history the reader doesn't have,
   add a view to `KNOWN_VIEWS` there, with the cutoff rule in it, and a test of its boundary in
   `tests/features/test_known.py`. If the view reads a table no other view does, the leak check stops
   until the table has a rule in `FORGET`, saying what of it is learned after a cutoff. Put rows of
   it on both sides of the cutoff in the database `tests/features/test_leaks.py` makes.
3. Keep fractions out of SQL. A statement returns counts and rows in a stated order, and the Python
   that reads it does the arithmetic. DuckDB adds numbers in whatever order its threads finish, so a
   sum of fractions can differ in its last digit between two runs, and the context's hash with it.
   For a rate, the arithmetic is in `arithmetic.py`: `games_ago` and `recency_weights` weight a
   player's games by age, `tally` adds them up, and `shrink` or `layered` pulls the rate toward its
   prior and gives the estimate with its effective sample size. Give both: `asked.value(name,
   estimate.rate, sample=estimate.sample)`.
4. A rating that depends on whom a team or a player faced comes from a regression, not from a tally
   of its own games. `fits.py` has what such a feature shares: `games_before` reads the games of
   before the refit day, the latest Monday on or before the cutoff; `weights_by_game` weights them
   by age; `ridge` fits the regression, with the feature's `k` as the penalty that pulls each effect
   toward zero; and `fitted_once` works the fit out once for a reader, or once for a week in a walk, since
   it is the same for every game of a season read in that week. Keep everything that depends on tonight's game out of the fit.
5. Declare it in `config/features.toml`, with its purpose written before it is tested, and every view
   it reads under `sources`.
6. When its code later changes what it gives, in values or in tables, raise its `version`. Raise it
   too when a table's class is renamed or its fields change: a saved table of the old shape can't be
   read back, and the contexts that name it are built again.

The leak test needs nothing added: it runs on every feature the registry builds.

A value is a number, a word or both missing, about the game, one team or one player. A rate carries
its effective sample size beside it. A value that can't be worked out is given as missing and never as
zero. A table holds plain things: numbers, words, dates, tuples, sets, dictionaries and other frozen
dataclasses. A table with nothing in it isn't given.

## The modules

| Module | What it holds |
| --- | --- |
| `builder.py` | `build_context`, the entry point, and `live_context`, the same for a live run with the week's fits read from where the update kept them. |
| `leaks.py` | The leak check: the scratch copy, what it forgets, and the values and the entries of tables that changed. |
| `known.py` | `Known`, the reader, and the rule for when a game's result counts as known. |
| `queries.py` | Every SQL statement: the reader's views, the statements the features run, and the leak check's rules for what each table learned after a cutoff. |
| `registry.py` | The registry held against the code, the feature set's ID and its row. |
| `define.py` | `@feature` and `Asked`: how a feature's code is written down, and how it gives a value or a table. |
| `context.py` | `Context`, `Game` and `Value`, the context's hash, and `Context.once` for what is made of a context. |
| `tables.py` | `Table`, the base of what a feature fits across the league, a table's digest and its entries, and where a table is kept. |
| `cache.py` | Reading and writing a context's Parquet file, and the tables it names. |
| `kept.py` | `KeptFits`: the week's fits on disk, a folder for each feature set and each Monday, for the builds of a live day. |
| `update.py` | `update`: the daily update. It builds the context of each of the day's games that hasn't tipped and keeps the week's fits those builds work out. |
| `arithmetic.py` | What every rate shares: recency weights, shrinkage toward a prior, the effective sample size, layered priors, the spread and the garbage-time rule. It reads nothing. |
| `fits.py` | What the fitted features share: the refit day, the games a fit reads, their weights, the ridge regression, the sample behind an effect, the penalized logistic regression on counts, the same for many rows with few terms each, which is never laid out as a matrix of every term, and the fit of one effect for each owner of some rows, such as each player. |
| `availability.py` | Group A of the catalog. So far A1, injury status and what a player did in the games before, with the share of his minutes a player plays through a listing; A3, where a player stands after an absence, the share of his minutes in his first five games back and, for one who started before it, the share of such players who start; A4, the second night of a back-to-back and a player's usual minutes; A2, the chance of playing: the league's rate for each status, a penalized logistic regression on the reason, the time until the tip, the history and the second night, and an adjustment of its own for each team and each player; and A5, what the latest version of each team's entry in the NBA's lineups file says: its five, expected or confirmed, its active list, and the league's chance that a player who dressed was available; and A6, the chance of playing from the user's availability override in force for the game, or a mark that the team's posted lineup has since said otherwise. |
| `game_context.py` | Group G of the catalog: G1, rest, G2, travel, G3, altitude, and G4, home court. The first three give what each team comes into the game with and, where their entry has `effects` on, what one of each condition adds to the points a team scores and allows for each 100 possessions, with what is usual of it at home and away. |
| `minutes.py` | Group B of the catalog. So far B1, a player's recent minutes, their spread and high end and the share of games he entered, with his standing over the last 20 games he was available for and the league's chance of entering by rank and by how often a player has entered, and for the ranks from ninth down how much likelier such a player is to enter by how far apart the game ends; B2, whether he started last, the share of his games he has started, how often he has started in each usual starter's absence, and the high end of a starter's and a reserve's minutes; B4, how a player's minutes change when each regular teammate is out, fitted for each team as of Monday; B3, his minutes with those shifts taken out of the games a regular missed; B5, the share of a team's minutes it usually plays at guard, wing and big, which is dropped and no longer built; and B10, how heavy tonight's schedule is, a player's minutes in the days before, the share of his minutes players of his role and level play on such a night, and the share they play by how far apart the game ends; and B12, the minutes cap and the minutes target the user has entered for a player in `model.overrides`. B1 also gives how far the league's minutes fell from what was expected, at every fifth percent of the games from the 5th to the 95th and at each percent below the 5th and above the 95th, by how many minutes were expected. |
| `box_rates.py` | Group C of the catalog, so far its last line. C12, per-minute box rates: a player's points, rebounds, assists, threes, steals, blocks and turnovers for each minute, from this season's games with the newest counting most, pulled toward his rate last season by the statistic's own k, which is pulled toward the league's as of Monday. With them is the league's spread of each count around the number expected, fitted against each player's rate as it stood before each game (`rates_as_they_stood`), the lift of each count, which is how much faster than his minutes a player's count grows when he plays more than usual (`fit_lift`, `usual_minutes`), and the shares of the league's makes that are free throws, twos and threes. |
| `offense.py` | Group C of the catalog at stage 2: what a player does with a chance. C1, usage: a player's strength at ending his team's chances, fitted across the league each Monday so that the chance he ends one is his strength over the sum of the five on the floor, in two layers, with the usual sum of the fives he played in. C8, turnovers: his turnovers with a steal and without one for each chance he ends. C2, shot mix: the share of his attempts from each of the five zones, in the half court and in transition, with the league's two mixes as a table. C3, accuracy by zone: his makes over his attempts that drew no foul, over three seasons, pulled toward the league's rate for the zone moved by how he shoots from the other zones of its kind, with the league's rates as a table. C5, shooting fouls drawn: his fouled tries over his tries, for twos and for threes, where a try is an attempt or a fouled miss, with the share of his fouled twos that go in, and for the league how many times likelier a foul is at the rim than on another two. C7, free-throw accuracy: his makes over his free throws by the box score, over three seasons. Heaves, garbage time and the preseason are left out of all the counts of chances. |
| `shares.py` | Who is credited beside the shooter, at stage 2, each counted over the field goal attempts a player was on the floor for, from the five on each side at the shot. C4, assisted share: the share of his makes from each zone that were assisted, with the league's by zone as a table. C9, assist rate: his assists over his teammates' makes while he was on the floor. C10 and D6, rebounding: his rebounds over the rebounded misses while he was on the floor on offense and on defense, with the league's share for a player and for each side as a team. D3, blocks: his blocks over the opponents' misses from the rim, the paint, midrange and the threes as one, each pulled toward the league's by its own k, with the league's rates as a table. The first four pull this season toward last and last toward the league's, and blocks read three seasons as one tally. D4, forced turnovers: his steals over the chances the opponents ended while he was on the floor, three seasons as one tally. D7, fouls committed: the shooting fouls he was charged with over the opponents' tries while he was on the floor, this season pulled toward last. Each of the two gives the game the league's rate for one defender and `lineup_weight`, how much of a five's rates against the league's the possession model moves a chance by. |
| `defenders.py` | Group D of the catalog's fitted effects, at stage 2: what a defender on the floor does, in log odds against an average defender. D5, three-point deterrence: whether an opponent's attempt is a three. D1, rim deterrence: whether an opponent's two is at the rim. D2, rim accuracy allowed: whether a shot at the rim that drew no foul goes in. Each is one regression of this season's field goal attempts and last season's, refitted each Monday, on the shooter and the five defenders, with an effect for a chance in transition, each defender's effect pulled toward nothing by k attempts. The shooter's effect takes his habits out of the defenders' and is thrown away. Each gives the game `lineup_weight`, how much of the five's effects, added up, the possession model moves the shooter's own chance by. |
| `player_profile.py` | Group P of the catalog. So far P3, a player's guard, wing and big scores, from his rebounds, blocks, assists and threes set against the league's players as of Monday, and P5, the draft slot: a player's overall pick, and for a rookie what rookies at his pick and age have done for each minute as a multiple of the league's rate, fitted on every finished season's totals, and P2, size: a player's height, weight and wingspan, and what players of his height and weight have done in rebounds, steals and blocks as a multiple of the league's rate, and P1, age and experience: a player's age and seasons, and the share of last season's rates that players of his age have carried into the next, and P4, the role cluster: how far a player is a guard, a wing and a big, from his position scores or his listed position, and what the players of those roles do as a multiple of the league's rate. |
| `team_strength.py` | Group I of the catalog. I1, team offense and defense, and I2, team pace. I3, player impact: each player's effect on the points his team scores and allows for each 100 possessions, from one regression over three seasons of stints with a box-score prior fitted in it. I4, the feature builder's half of the roster-adjusted rating: the impact of the lineups each team's rating was earned with. |
| `tendencies.py` | Group E of the catalog at stage 2: what a team does whoever is on the floor. E1, pace: the seconds a team's possessions take to the end of their first chance, on offense and on defense, from one ridge regression of each team's average in a game on its own offense and its opponent's defense, as the team ratings are fitted. E2, transition frequency: of the possessions begun with the ball won in play, the share whose first chance ended within 8 seconds, fitted the same way. A chance the horn cut or that ended in a heave is left out, and garbage time is in. |
| `rotations.py` | B13 at stage 2: substitution pairs, with the rotations they are counted from. The table `Rotations` has, for each of tonight's two teams, the rotations of its games of this season and last known at the cutoff, its newest 82, each a `Rotation`: every player's spells in regulation on the half-minute grid, who was available and how far apart the game ended. `on_the_grid` moves a game's substitutions to the half minute and `spells_of` makes the spells. With them is how often each teammate came on as each player left the floor, a game counting by its age. The library is read fresh for each game and not as of the latest Monday. The numbers the rotation model is tuned by are in B13's entry and handed on as values |

## The build steps

The steps of the feature builder and the baseline, in order. Each has a test it must pass before the
next begins. A step's test on real data runs in dev as the step lands.

| Step | What it builds | It passes when |
| --- | --- | --- |
| FB1 | The frame: the entry point, the reader, the registry, the feature sets and the cache | A game's context builds twice to the same hash, and a mistyped registry entry stops the program. Done |
| R10 | The dated rosters table, `ref.rosters`, from the transaction log, the box score lists, the roster pulls and the injury reports, and the reader's view of it | A player's arrival known a second after the cutoff isn't on the roster, and one whose leaving was known a second after still is. Built. In dev, the morning roster should lack a 10-minute player in about 1 percent of team-games or fewer |
| FB2 | The leak tests, run on every registered feature | A feature planted to read past the cutoff fails. Every feature is unchanged with later games removed and with every odds table emptied. Built. In dev, `swish features leaks` at a cutoff some weeks back should say no feature changed |
| FB3 | The shared arithmetic: recency weights, shrinkage, effective sample size, layered priors and the garbage-time rule | Rates planted in made-up games are recovered, and worked examples match by hand. Built |
| FB4 | A thin slice of scoring: walking forward by game date, the naive references, error and log loss, resampling by date | A model scored against itself gives zero, and a week checked by hand matches. Built, in `swish.backtest`. In dev, `swish backtest references` gives the numbers each baseline step has to beat |
| 1.1 | Team anchors: I1, I2, G4 | Margin and total error beats the league-average reference. Built, with the baseline's margin and total in `swish.models`. On planted games the fits find what was planted. In dev, `swish backtest baseline` should show the baseline better than the league average in 95 percent of resamples. On 2024-25 it was, in every resample: 11.199 against 12.646 on the margin and 14.616 against 15.832 on the total. I1's k is tuned on 2022-23 to 2024-25, at 8. I2's and G4's numbers are starting values still |
| 1.2 | Availability: A1, A2, A4 to A6 | Playing probabilities are calibrated against who played. 1.2a to 1.2c are built: A1 with a player's history, A4, and A2 as the league's rate for each injury status with a regression on the reason, the hours until the tip, the history and the second night of a back-to-back, and an adjustment of its own for each team and each player. In dev, `swish backtest availability` should show the rate by status far below one league rate's log loss, each group better than the step before in 95 percent of resamples, with rest judged at `--run morning`, each status's chances close to how often those players were available, and the regulars a team was missing close to the number given. A5 is built: the posted five and the active list, which `swish.models.playing` puts on the chance of playing, the projected five and the minutes. In dev, at `--run pre_tip` on the weeks since 19 November 2026, `swish backtest availability` and `swish backtest minutes` should each show their last step, with the lineup, no worse than the step before, and `swish backtest starters` nearly every five right for the teams that had confirmed one. For past seasons `swish parse lineups` recovers each team's confirmed five and active list from the box score, dated 20 minutes before the tip, so `swish backtest minutes --run pre_tip` on 2024-25 should show the baseline, which has the lineup, below the step before it, overall and for the teams missing a regular, in 95 percent of resamples. It did, once the recovered lineups were loaded in dev: 4.589 against 4.630 overall and 4.743 against 4.794 for the teams missing a regular, better in every resample. A6 is built: an availability override from `model.overrides` replaces the chance of playing. No past season has overrides, so it has no backtest step and is held by fixture tests |
| 1.3 | Minutes: A3, B1 to B5, B10, B12, P3 | Minutes error beats the season average and the last-five average, overall and in games with a regular out. 1.3a is built: B1, recent minutes, B2, starter, and the baseline's minutes scaled to the team's total under each player's ceiling. 1.3b is built: B3, full-strength minutes, and B4, the shift when a regular teammate sits. 1.3c is built: P3, position scores, in the prior of a shift, and B5, the positional minutes pool. On 2024-25 neither helped, so position is out of the prior and B5 is dropped, while 1.3b is kept with B3 at a half-life of 3 games and no pull toward last season. Of 1.3d, the ramp and the listings are kept and workload's share is switched off. The baseline's minutes on 2024-25 are 4.742 against 5.131 for the last five games. 1.3d is built: A3's ramp, A1's share through a listing and B10, recent workload. Its part for the expected margin was built with step 1.4, and is in that row. In dev, `swish backtest minutes` should show recent minutes below the last five games' error, 5.131 on 2024-25, the scaled minutes below recent minutes, each step of 1.3b and 1.3c below the one before for the teams missing a regular, and each share of 1.3d below the one before on its own segment, the first five games back, the listed players or the second nights, each in 95 percent of resamples. A step that isn't is switched off. The first part of 1.3e is built: B2's share of games started and starts in a usual starter's absence, A3's share of returning starters who start, and the projected five in `swish.models`. In dev, `swish backtest starters` should show the projected five with fewer starters wrong than the five who started the team's last game, overall and for the teams missing a regular, each in 95 percent of resamples. The second part is built: B1's standing and the league's chance of entering by rank, read by `swish.models.entry`, and a starter's ceiling for the projected five. In dev, `swish backtest entry` should show the chance by rank with a lower log loss than a player's own share, overall and for the players who don't always enter, and `swish backtest minutes` should show the steps with entry and with the five no worse than the step before. One that is worse is switched off. On 2024-25 the chance by rank beat a player's own share, 0.2689 against 0.3426 in log loss, and took the minutes from 4.742 to 4.677, so it is kept. The projected five's ceilings were a little worse and are switched off. The share of starts has a half-life of 1 game, from 5, which got 0.109 fewer starters wrong for each team in the morning. With it the projected five had 4.457 of the five and the whole five for 55.5 percent of teams in the afternoon, and 4.356 and 51.0 percent in the morning, against 4.197 and 46.0 percent for last game's five, better in every resample, so 1.3e passes. B12, manual minutes, is built: a cap lowers a player's ceiling and a target fixes his minutes. Past seasons have no overrides, so it is scored only live |
| 1.4 | Roster adjustment: I3, I4 | Margin error improves in games missing a rotation player. Built: in dev, `swish backtest baseline` should show the baseline below the team anchors on the margin for the games in which a team was missing a regular, in 95 percent of resamples, and no worse over every game. On 2024-25 it did: 10.845 against 11.093 on the margin, better in 99.5 percent of resamples, and 14.533 against 14.614 on the total, so the adjustment is kept. k, the half-life and the weight are starting values: `swish backtest tune I3 --by margin --k 30,60,120,240` and `swish backtest tune I4 --by margin --set roster_weight=0.5,0.75,1` try others. The margin's part in the minutes, which waited for this step, is built on it: I1's `margin_spread`, B10's share of a player's minutes by how far apart a game ends, and B1's number for how much likelier a deep reserve is to enter by it. In dev, `swish backtest minutes` should show the steps with blowouts and with the margin below the step before for the players in games expected to end 8 points apart or more, in 95 percent of resamples, and no worse over all, and `swish backtest entry` the baseline below the chance by rank alone for the players who don't always enter. A part that isn't is switched off. On 2024-25 the deep reserve's chance took the minutes in those games from 4.721 to 4.713, better in every resample, and the log loss of entering from 0.5617 to 0.5596, so it is kept. The share of a player's minutes left those games where they were, better in 50.0 percent of resamples, so it is switched off |
| 1.5 | Player statistics: C12, P1, P2, P4, P5 | Player statistic error beats the naive references, and the 50 and 80 percent ranges cover. 1.5a is built: C12, per-minute box rates, and the baseline's box score line, a player's minutes times each rate. In dev, `swish backtest stats` should show the baseline below the season average and the last five games on each of the seven statistics in 95 percent of resamples, and it reports the players in their first games back and those with no game of an earlier season apart. On 2024-25 five of the seven passed, with threes and blocks short of the season average. Tuned on 2022-23 to 2024-25, `prior_k` is 30, from 500, which is better on all seven. One k didn't serve, as 125 is better for points and worse for steals, so each statistic has its own: 125 minutes for points, rebounds, assists, threes and blocks, 250 for turnovers and 500 for steals. `swish backtest tune C12 --by points --set points_k=30,60,125` tries others for points. 1.5c is built: how far minutes fall from what was expected (B1), the spread of each count (C12), and the baseline's 50 and 80 percent ranges. In dev, `swish backtest ranges` should show each range holding within 3 percentage points of its stated share for the minutes and each statistic. On 2024-25 the minutes and six statistics passed and `miss_scale` stays. The ranges of points were about 5 points too narrow, and the spread is since fitted against a player's rate as it stood before each game, which didn't move them: 45.1 and 74.5 percent. `swish backtest ranges` also shows the ranges given the minutes each played, and by how many were expected, to say why. They showed two causes, about half each. With the minutes known, points held 47.7 and 77.4 percent, and what was left was in the low scorers, whose ranges sat above none because points aren't made one at a time. So C12 now gives the shares of the league's makes worth one, two and three, where `lumps` is on, and the lift of each count, where `lifts` is on, and the baseline makes points from makes and has a count grow faster than the minutes by the lift. On 2024-25 the makes did their part and `lumps` stays: with the minutes known, points held 49.3 and 78.9 percent, and each third within 1.4 points. The lift was worth 0.9 and 1.0 and points still held 46.7 and 76.7 percent, 0.3 short. A probe of the walk found the minutes drawn too few to reach the nights cut short and run long, and the lift fitted too low, at 0.12 for points where the baseline's own misses of minutes asked for 0.20. So B1 now gives the misses at each percent below the 5th and above the 95th as well, the baseline draws a hundred numbers of minutes from them where it drew twenty, and the lift is fitted on the lines of players who usually play 12 minutes or more. With that, the minutes and all seven statistics pass on 2024-25: points hold 47.7 and 78.0 percent, and lose 1.4 and 0.8 points once the minutes are drawn, from 2.6 and 2.2. The players in their first five games back hold 46.9 percent of their points in the 50 percent range, 0.1 past the 3 points, on 2,643 lines. With the tuned values six of the seven statistics pass, blocks being 0.002 short of the season average. 1.5b's first part is built: P5, the draft slot, which C12 takes as the prior of a player with no game of last season where `slot_prior` is on. `swish backtest stats` shows the lines with the league's rate as every player's prior beside the baseline, and the draft slot stays if the baseline is the better for the players with no game of an earlier season in 95 percent of resamples. Its second part is built too: P2, size, which multiplies the league's rate of rebounds, steals and blocks where `size_prior` is on, and is the next step of `swish backtest stats`. Its third is P1, age and experience, which carries last season's rate into this one where `age_prior` is on, and is the step after that. Its fourth and last is P4, the role cluster, which multiplies the league's rate of each statistic size says nothing of where `role_prior` is on, and is the last step. Settled on 2024-25, with the 16 seasons' totals from 2010-11 loaded: the draft slot, size and the role cluster are kept and age is switched off. For the players with no game of an earlier season the draft slot was better in every resample on all seven statistics, their points by 0.107 with the bias going from 0.497 high to 0.023; size was better on rebounds by 0.039 and blocks by 0.012 in every resample and on steals in 97.2 percent; and role on assists, threes, blocks and turnovers in every resample. Age made points, assists, threes, blocks and turnovers worse overall. With the three priors the new players' points are 3.725 against a season average of 3.959, and they beat it on rebounds and assists too, and are still behind it on threes and blocks. Overall, with age off, six of the seven statistics beat both references and blocks tie the season average, at 0.515 against 0.516. The priors need the past seasons' totals: `swish live collect backfill reference` fetches them, and `swish archive sync` and `swish parse reference` in dev load them. `swish backtest stats` says in words when a step changed nothing, which is what a prior with nothing to fit on does |
| 1.6 | Context: G2, G3, and G1's effect | Each is kept only if margin and total error gain. Built: travel (G2), altitude (G3), and the effects of each condition of G1 to G3 on the points a team scores and allows, which the baseline adds to each team's rating, counted from what is usual. In dev, `swish backtest baseline` shows each as a step of its own, overall and for the games in which a team was on the second night of a back-to-back, had come 1,000 miles or more, or was 3,000 feet or more above what it is used to. An effect is kept if its step is better than the one before in 95 percent of resamples on its own games, on the margin or the total, and no worse overall. On 2024-25 none passed: rest made the margin 0.147 better on the back-to-back games but in 91 percent of resamples, travel did nothing for the margin and made the total worse, and altitude made the margin worse in the games at height. All three have `effects` set to 0. `swish backtest tune G1 --set effects=1 --k 100,300,1000` tries rest again with other pulls |
| FB5 | The daily update, its step in the morning chain and the Monday refit | A live context and a backtest's context at the same cutoff are identical, and the update's time on the laptop is known. Built: `swish features update` builds the day's games and keeps the week's fits on disk, and the tests hold a live context against a backtest's by its hash. It is not on the live chain yet: the job to add is in the decision note. In dev, `swish features update DAY --at "DAY 10:00" --no-copy` on a game day gives its time on the laptop |
| 2.2a | Player offense from the players' rates alone: C1, C2, C3, C8, with F1 worked out for a five by the model | Log loss on each draw beats the league's rates. Built: the reader's view of chances, the four features, the draws in `swish.models` and `swish backtest draws`. On planted chances each rate is what was planted, and a strength comes out the same whoever a player played beside. In dev, `swish backtest draws` should show the players' rates below the league's on who ends a chance, the turnover, the zone and the make, each in 95 percent of resamples. On 2024-25 it did, each in every resample: 1.5962 against 1.6391 on who ends a chance, 0.4503 against 0.4542 on the turnover, 1.3674 against 1.5042 on the zone and 0.6589 against 0.6611 on the make, so the four are kept. Every k is still a starting value, to be tuned by the same score |
| 2.2b | Shooting fouls and free throws: C5, C7 | Log loss on fouls, and free throw attempts per game. Built: the two features, the foul, the make through a foul and the free throw in `swish.models.draws`, with a player's rate on twos split between the rim and the other twos by the league's ratio, and three more lines of `swish backtest draws`. On planted chances each rate is what was planted, and drawn in the simulator's order a player's attempts by zone, his fouls for each try and his makes through a foul come out as his rates have them. In dev, `swish backtest draws` should show the players' rates below the league's on the shooting foul, the make through a foul and the free throw, each in 95 percent of resamples. Free throw attempts per game wait for the simulator to read these rates. Not run on real seasons yet, and every k is a starting value |
| 2.2c | Assists, blocks and rebounds from shares: C4, C9, C10, D3, D6 | Player rebounds and assists against stage 1. Built: the five features, the assist, the block and the rebound in `swish.models.shares`, and three more lines of `swish backtest draws`, each by log loss against the league's shares. On planted shots each share is what was planted: a player's assists over his teammates' makes on the floor, his rebounds over the rebounded misses on his side, his blocks over the opponents' misses from a zone. In dev, `swish backtest draws` should show the players' shares below the league's on the assist, the block and the rebound, each in 95 percent of resamples. Rebounds and assists per game against stage 1 wait for the simulator to read these shares. Not run on real seasons yet, and every k is a starting value |
| 2.3a | Pace and transition: E1, E2 | Possessions per game and totals. Built: the two features, a chance's length for one team's offense against another's defense in `swish.models.tempo`, and `swish backtest tendencies`, which sets each team's first chances in a game against its own numbers and against the league's: the seconds they took by absolute error, and whether each possession won in play was in transition by log loss. On planted games each team's seconds and share on each side are what was planted. In dev, `swish backtest tendencies` should show the teams' numbers below the league's on both, each in 95 percent of resamples. Possessions per game wait for the simulator to read the scale. Not run on real seasons yet, and every k is a starting value |
| 2.4a | The five on defense, from each defender's own rates: D4, D7 | Log loss on who is credited beats even odds among the five, and the turnover and the shooting foul are better with the five's rates in than from the player's own rate alone. Built: the two features, who stole the ball and who was charged in `swish.models.against`, a five's rates against five average defenders moving the odds of a steal and of a shooting foul by each feature's `lineup_weight`, and four more scores in `swish backtest draws`. On planted chances each rate is what was planted: a player's steals over the chances the opponents ended while he was on the floor, and the shooting fouls he was charged with over their tries. In dev, `swish backtest draws` should show the defenders' rates below the league's on who steals it and who is charged, and the turnover and the shooting foul against the five below the same from the player alone, each in 95 percent of resamples. Not run on real seasons yet, and every k and weight is a starting value |
| 2.4b | The defenders' effects on the zone and the make: D1, D2, D5 | Log loss on the opponent's shot zone and on makes at the rim is better with the five's effects in than from the shooter's own rates alone. Built: the three features, each one regression of the league's shots on the shooter and the five defenders in `fits.logistic_wide`, the zone and the make at the rim moved by the five's effects in `swish.models.against`, and two more scores in `swish backtest draws`. On planted shots a defender's effect is what the same regression laid out whole gives, a defender isn't charged with the shooters he faced or with fast breaks, and last season counts for its weight. In dev, `swish backtest draws` should show the shot zone and the make at the rim against the five below the same from the player alone, each in 95 percent of resamples, and what happened falling from band to band as the five's effects say. The tracking and height priors wait. Not run on real seasons yet, and every k and weight is a starting value |
| 2.1a | Rotation templates and replacements: B13, with B6 and B7 for the step-by-step model | Log loss on who is on the floor by game minute, and the realism checks. Built so far: B13 with each team's past rotations, the edited templates in `swish.models.rotation`, and `swish backtest rotation`. Not run on a real season yet. The step-by-step model and neutral budgets are still to come |
