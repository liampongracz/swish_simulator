# swish_simulator

Swish projects NBA games by simulating them possession by possession, prices player props and game markets
from the simulations, and compares those prices with the books. It runs on one Mac: cron starts the jobs,
the data sits in a local DuckDB database, and a Streamlit app shows the results.

The design lives in the design doc, one tab per component. The folder layout is explained in its
[Repository layout](https://docs.google.com/document/d/1dSMqilE7oqz1ozIgC_x8L93159iwZ1p5DiAaTuVWcJY/edit?tab=t.qmn354hhu5b0) tab.

**Status:** setup steps G1 to G3 and collector steps C1 to C6. The project installs with one command,
`swish` knows its paths, its environments and its settings, and it can build its database. The raw archive
can save a response, list what it holds and rebuild its manifest. `swish collect daily` fetches the
schedule, last night's games, the second pulls, the 30 team rosters and the NBA's transaction log, records every pull in the
pull log, and catches up after a gap. `swish collect timed` fetches injury reports, the lineups file, the referee page, the
afternoon transaction log and the odds and prop snapshots at their minutes, and counts the credits the odds cost. `swish deploy` moves the live copy
to a tested commit. Scheduler steps J2 to J5 are built too: `swish lane` is one start of a lane, which runs
the jobs in `config/jobs.toml` that are due and not done, every run goes in the run log, and long readers
have a working copy of the database of their own. `swish cron install` has cron start the four lanes from
the live copy every minute. The fetch lane then makes the timed pulls by itself, and the bulk lane starts
the morning chain at 6:00 AM Eastern, or when the laptop next wakes. The chain's first step is the daily
run, and its other steps are added as the parsers and the rest are built. The run queue is built (step J7):
`swish request-runs` in the react lane asks for each game's morning, afternoon and pre-tip run at its cutoff
and for a news run when a game's injuries, lineups, referees or tip time change, `swish run-projections` in
the run lane simulates and prices them, and `swish refit` checks the week's fits on Mondays. Of the backfill (step C7),
`swish collect games` fetches past seasons' games, `swish collect backfill odds` buys their odds and
props, `swish collect backfill injuries` fetches their injury reports, and
`swish collect backfill reference` fetches their rosters, season totals and draft data.
The parsers are built (steps R2 to R10): `swish parse schedule` loads every season's games into the
database with each team's rest and travel, `swish parse reference` loads the players, `swish parse games`
loads each finished game's box scores and who was on the floor when, and builds its play-by-play into
possessions, chances and stints, which load when the game passes the box score test,
`swish parse held` lists the games that don't, each with the reason, and a line in
`database/corrections.toml` puts such a game right, and
`swish parse injuries` loads every injury report's rows from its PDF, `swish parse referees` loads
each day's crews from the referee page, `swish parse lineups` loads each team's expected and
confirmed starters from the lineups file, `swish parse odds` loads every saved odds response:
each game's snapshots with their prices, labeled morning, afternoon, pre-tip or closing, and
`swish parse names` matches the names on the injury reports and in the prop odds to players and
lists the ones that wait for review, `swish parse transactions` loads the NBA's log of signings,
waivers and trades, and `swish parse rosters` works out who was on each team and when each arrival and
leaving could first be known. `swish parse daily` runs them all in order, and is step 3 of the
morning chain. `swish parse pregame` reads the pre-game files that wait, every minute in the react
lane. `swish parse rebuild` empties every table the parsers fill, loads it again from the archive, and
says how long that took and whether each table came back the same.

The feature builder has its frame (step FB1): one entry point that takes a game and a cutoff and gives
the game's features from what was known by then, a registry that declares every feature in
`config/features.toml`, and a cache. The first feature through it was each team's rest. The builder's reader has each team's roster as it was known at a cutoff (step R10). Every
feature is checked for leaks (step FB2): it must give the same values with the odds tables emptied and
with everything learned after the cutoff taken out of a scratch copy of the database.
The arithmetic every rate shares is built (step FB3): recency weights, shrinkage toward a prior and the
effective sample size behind each estimate.

The baseline has its first step (step 1.1), the team anchors: each team's offense, defense and pace and
the home edge, fitted on every team's games as of each Monday, and a game's margin and total made from
them in `swish.models`. `swish backtest baseline` scores them over real dates against the league's
average and the closing line. The numbers they are tuned by are starting values, and
`swish backtest tune` tries others. Its second step is built (steps 1.2a to 1.2c): each rostered
player's injury status at the cutoff with what he did in the games before, and his chance of playing
from the league's rate for that status, a regression on the reason, the hours until the tip, that
history and the second night of a back-to-back, and an adjustment of its own for each team and each
player. `swish backtest availability` scores it against who was available, a step at a time. Its
third step has begun (steps 1.3a to 1.3d): each player's recent minutes and role, his minutes at
full strength and the shift when a regular teammate sits, his position scores and his team's minutes
by position, the share of his minutes he plays in his first games back from an absence, through a
listing and on a heavy night, and the baseline's minutes, scaled to the team's total under each
player's ceiling. `swish backtest minutes` scores them against the season average and the last five
games, overall, for the teams missing a regular, for the players in their first five games back and
for those on a second night. Step 1.3e is built too: the five each team is projected to start, from
its usual starters, who has started in each one's absence and a returning starter's chance to
start, and the chance that an available player enters the game, from his rank among the teammates
who can play. `swish backtest starters` scores the five against the five who started the team's last
game, and `swish backtest entry` the chance of entering against a player's own share of games
entered. The posted lineup is built as well (feature A5 of step 1.2): the five a team has posted in
the NBA's lineups file and its active list. Before the tip the active list replaces the chance of
playing and a confirmed five replaces the projected five, and at `--run pre_tip` the backtests score
each with and without them. Manual availability is built too (feature A6): an availability override
saved in `model.overrides` replaces a player's chance of playing. So is manual minutes (feature
B12): a minutes cap lowers a player's ceiling, and a minutes target fixes his minutes with his
teammates' scaled around them. A starter override (A6 too) gives a player a place in the five or
takes it, until his team confirms its five. Which overrides apply to a game at a cutoff is one rule,
`api.overrides_asof` (migrations 0025 and 0026), and `swish.overrides` saves and withdraws them. The form
is the UI's Overrides page.

Step 1.4, the roster adjustment, is built: each player's impact on his team's scoring and defense
(I3), from a regression over three seasons of stints with a prior from his box score, and each team's
rating moved by the difference between the lineup expected tonight and the lineups the rating was
earned with (I4). `swish backtest baseline` scores the margin and total with and without it, overall
and for the games in which a team was missing a regular. Its numbers are starting values, still to
be tuned on real seasons.

The margin's part in the minutes is built on top of it: the chance that tonight's game ends close or
far apart, from the baseline's expected margin, moves each player's share of his minutes (B10) and a
deep reserve's chance of entering (B1). `swish backtest minutes` and `swish backtest entry` score
each as a step of its own. On 2024-25 the deep reserve's part helped and is kept, and the share of
a player's minutes did nothing for the games expected to end far apart and is switched off.

Step 1.5, player statistics, has begun (step 1.5a): what each player does for each minute he plays
(C12), from this season's games pulled toward last season's and the league's, and his box score line
as his minutes times each rate. `swish backtest stats` scores his points, rebounds, assists, threes,
steals, blocks and turnovers against his season average and his last five games. The range of each
is built too (step 1.5c): how far a player's minutes fall from what was expected and the spread of
each count give the chance of every count, and `swish backtest ranges` says how often the 50 and 80
percent ranges held what happened. On 2024-25 the lines beat both references on five of the seven
statistics, missing on threes and blocks. Last season's rate is since pulled toward the league's by
30 minutes, from 500, and each statistic has a k of its own. The ranges held within 3 points for
the minutes and six statistics and were about 5 points too narrow for points, and the spread of
each count is since fitted against a player's rate as it stood before each game.

Step 1.6, rest, travel and altitude, is built: how far each team came and across how many hours
of clock (G2), the height it has gained over what it is used to (G3), and what each of those and of
a back-to-back or a third game in four nights (G1) adds to the points a team scores and allows,
fitted over three seasons on what the team ratings leave unexplained. The baseline moves each
team's rating by them, counted from what is usual, and `swish backtest baseline` scores each as a
step of its own. On 2024-25 none of the three made the margin or the total better by the rule, so
all three effects are switched off in the registry. The conditions are still given.

Stage 2 has begun. What a feature fits across the league is given whole, as a table, and
`swish backtest templates` counts how often a team has enough rotations of its own that fit a game.
Step 2.2a, player offense, is built: a player's usage strength, fitted across the league so that it
doesn't depend on whom he played beside (C1), his turnovers for each chance he ends (C8), his shot
mix by zone (C2) and his accuracy by zone (C3). Step 2.2b adds the shooting fouls he draws and how
often his fouled shot goes in (C5), and his free-throw accuracy (C7). Step 2.2c adds who is credited
beside the shooter: how often a player's makes are assisted (C4), his assists for each make of a
teammate (C9), his rebounds for each rebounded miss on offense (C10) and on defense (D6), and his
blocks for each miss (D3), each counted over what he was on the floor for. `swish backtest draws`
scores the ten draws they start, by log loss on the chances of past games against the league's
rates. On 2024-25 the players' rates beat the league's on each of step 2.2a's four draws. Step 2.3a
adds each team's pace on offense and on defense (E1) and how often it runs (E2), from which a
chance's length is scaled for the two teams on the floor, and `swish backtest tendencies` scores
them against the league's. Step 2.3b has its first part, crashing the glass (E3): how much more
often a team gets a rebounded miss than its players' rebounding shares give, on offense and on
defense, which moves the rebound draw and which `swish backtest crashing` scores, and its second, the
team foul tendency (E5): how much more often a defense is charged with a shooting foul and with
a foul not on a shot than its defenders' rates give, which `swish backtest team-fouls` scores. Step 2.5 has creation (F3) beside the usage load and spacing: what the passing around a
player does to his turnovers and to whether his makes are assisted, which `swish backtest
creation` scores, and rebounding size (F5): what the two fives' combined rebounding and their
heights add to the players' own shares of a rebound, which `swish backtest sizes` scores. Step
2.3 also has lineup pace (F8): what the five on offense add to how long a chance takes, beyond
their team's pace, which `swish backtest lineup-pace` scores. Step 2.6a also has the referee
crew (G5): what tonight's officials add to the shooting fouls and to the fouls not on a shot,
beyond what the teams and the players would draw, which `swish backtest referees` scores. Step
2.5 also has ball handling (C11): each player's touches from the tracking box scores, and how far
the chances lean to the ball handlers of a five that is short of its usual touches, which `swish
backtest handling` scores. Step 2.4a is the first of the five on defense: each defender's steals
(D4) and the shooting fouls he commits (D7), which say who stole the ball and who was charged, and
move the chance of a steal and of a shooting foul for the five on the floor. Step 2.4b adds what
a defender does to where the opponents shoot from and to their shots at the rim: rim deterrence
(D1), rim accuracy allowed (D2) and three-point deterrence (D5), each his effect in one regression
of the league's shots on the shooter and the five defenders. The five's effects add up and move the
shooter's own zone and his make at the rim. `swish backtest draws` scores the five on defense after
its ten draws. Step 2.1a has its first part, the rotation templates: each team's past rotations
on the half-minute grid and who comes on for whom (B13), weighed, edited for who is in uniform
and fitted to each player's minutes, which `swish backtest rotation` scores on who is on the floor
at each half minute. Step 2.1b is the blowouts: the league's table of when a team empties its
bench, by side, margin and minutes left (B9), which the simulator reads at each half-minute step,
with each team's rotations and minutes restated without garbage time so that it isn't counted
twice. `swish backtest benching` scores it. Step 2.1c is foul trouble: the league's table of how
often a player sits after each of his fouls, by period and time left (E6), from which the
simulator benches a player until the next period and names his replacement. `swish backtest
fouls` scores it. Step 2.1d is the closing five: the fives each team has closed its close finishes
with and each player's share of them (B8), from which the simulator draws the five a team plays
once a game is within five points inside the last five minutes, and in overtime. `swish backtest
closing` scores it. Step 2.6a is the fouls that aren't on a shot: how often each player draws one
(C6) and is charged with one (D7), from which the possession model draws whether a chance has one,
who is charged and who drew it, so that foul trouble counts every personal foul. `swish backtest
other-fouls` scores it. The first part of step 2.6b is the player's night: how far apart a
player's nights are in usage and in accuracy beyond what chance alone produces (C13), from which
the simulator gives each player one swing for a whole simulated game. `swish backtest swings`
scores it. The first part of step 2.5 is the five on offense: what the usage load of a five (F1)
and the spacing around a player (F2) do to his shot's zone, his makes and his turnovers, each
set against what he usually has beside him. `swish backtest lineups` scores it. Steps 2.2b, 2.2c,
2.3a, 2.4, 2.6a and the first parts of 2.5 and 2.6b haven't been run on real seasons yet, and nor
have 2.1a to 2.1d.

The backtest has its first slice (step FB4): it walks past dates one at a time, each projected from what
was known at the cutoff, scores the naive references, and compares two versions by resampling game
dates. `swish backtest references` runs the references over real dates. See `src/swish/backtest/README.md`.
`swish features registry` lists the features, `swish features build` builds one game's and
`swish features leaks` runs the leak check on real games.

The simulator has its first four build steps (S1 to S4). A run has its inputs, outputs, record, seeds
and blocks, and stage 1 draws the baseline's scores and each player's line into simulated games. The
loop plays a game chance by chance on the half-minute grid, on a rotation it is handed, with every
player at the league's rates, and six rules are checked in every simulated game.
`swish simulate league` counts a season's rates, replays its rotations and sets the simulated league
against the real one, and `swish simulate speed` times 10,000 games. On 2024-25 the simulated league
matches the real one on pace, scoring, the free throw rate and the rebound rate, and 10,000 games take
5 seconds on one core. Steps S3 and S4 are built: at stage 2 the loop draws each team's rotation
before the tip and changes it in the game for close finishes, blowouts and foul trouble, and draws
every chance from the players' own rates. `swish backtest simulator` walks a season at stage 2 and
prints what the two steps are judged on. Step S5 is built: a pilot of each stage 2 run sets one make
shift and one chance-length scale for each team, so that the run lands on a blend of its own scoring
and pace with the team anchors, weighted 0.7 and 0.8 from 2023-24. On a tenth of 2024-25 the
reconciled average margin misses by 11.78 against stage 1's 11.60.
Step S6, stage 3, is built: a run can be asked for at stage 3, which holds each substitution until
the ball is dead, draws a chance by how the possession began and how much of the shot clock it used, ends
a period with the league's heaves and held shots, counts the team fouls that put a defense in the
penalty, and plays the last minutes as teams do, with fouls on purpose, the clock run down and
two-for-ones. It passed its gate against stage 2 on 2022-23 to 2024-25, and on 2025-26, opened once, it held
every line it was held to. Live runs stay at stage 2 until the switch, which waits for stage 2's days live.
See `src/swish/simulator/README.md`.

The pricer is built (steps P1 to P7): each run's projections and priced lines, each odds snapshot's
market view with the vig taken off, and the model beside the market with the best price, the flag
and its status. `swish pricer update` prices every new snapshot each minute from the kept games of
the newest run, the stage 2 gate scores the props against the closing line, and `swish backtest
market-reference` scores the vig methods and Pinnacle's weight on the development seasons' closes.
See `src/swish/pricer/README.md`.

Step 2 of the post-pricer roadmap is built, and was run on 2023-24 and 2024-25 on 2026-12-20. The
flag rule was chosen from that run and locked on 2026-12-21, before the one look at 2025-26: a
standard prop is flagged when the blend of model and market at the best price's line beats the
break-even by 3 points, and game lines and alternate lines aren't flagged. On 2025-26 it passed, with
a closing line value of +1.86% over 12,295 flagged props. Stage 3, with blend weights of its own, passed the
same two parts: +1.25% on 2023-24 and 2024-25 and +1.81% on 2025-26
(`docs/decisions/2026-12-28-stage-3-on-the-season-held-back.md`). `swish backtest
edges` replays stage 2 or 3 and the pricer at the morning, afternoon and pre-tip cutoffs of past seasons
and scores every priced side as a bet, by closing line value and by the profit of flat stakes, by
cutoff, market and hold status, with the ways of choosing bets side by side. `swish backtest live`
scores the live runs each morning by the same rules, as step 5 of the morning chain, and counts
toward the 200 live flagged bets of the edge confirmation test. Both write output.backtest_runs and
output.backtest_scores (migration 0024). See `docs/decisions/2026-12-20-closing-line-value.md`.

Step 3 of the post-pricer roadmap, overrides and the first pages of the UI, is built: the rule above,
the views the pages read, the blend at the best price's line with its expected profit beside each edge,
and a visit to the database that gives up after its seconds. Overrides can be saved and withdrawn
(`swish.overrides`), which asks for the runs they change. A scored run with an override in it is made
once more without it, and the two are scored side by side each morning. `swish ui` serves the pages. The
Slate has the day's games with the model beside the market, the flagged bets at the user's own
sportsbooks and what changed today. The Game page has one game's markets, simulated box score, odds and
news, and a click on any number of the box score shows how it is spread over the simulated games, with
the market's line on it. The Edges page lists every priced side, the flagged ones at the user's books
first, with every book's price on the one that is clicked, and says how far the live test is that every
edge is unconfirmed until. The Overrides page has the form, what is in force, what the last overrides
changed, whether each type of them helps, and who is entered again and again. The Performance page has how
the projections and the flagged bets have done, live and in any recorded backtest. The Audit page has a
day's finished games, with the misses too large for chance to review. The Health page has what ran, what
failed and what waits for a person. A health light and a banner that says when the laptop sleeps are on
every page. See `docs/decisions/2026-12-21-overrides-and-the-ui.md` and `src/swish/ui/README.md`.

The morning's scoring ends with the residual audit, which flags those misses and says whether each was of
the role or of the shooting, and with the drift alarm, which looks at the last 30 days' closing line
value, coverage and bias and is an item of the health summary. See
`docs/decisions/2026-12-30-the-residual-audit-and-the-drift-alarm.md`.

The daily update is built (step FB5): `swish features update` builds the features of the day's
games and keeps the week's fits on disk, so that a live run reads them and gives the context a
backtest gives at the same cutoff. It isn't on the live morning chain yet.
See `src/swish/features/README.md` for the steps still to come.

## Where things are

| Folder | What it holds |
| --- | --- |
| `config/` | Settings, one TOML file per component, and the scheduler's jobs file |
| `database/` | Migrations, seed files, corrections and the data dictionary |
| `src/swish/` | All the code, one folder per component |
| `tests/` | Tests, laid out like `src/swish`, and their fixtures |
| `notebooks/` | Exploration only; nothing imports from here |
| `scripts/` | One-off helpers that are not part of the system |
| `deploy/` | The crontab lines and the setup notes for the live copy |
| `docs/` | A link to the design, the runbook and decision notes |

## Where the data lives

Nothing the system fetches, parses, fits or simulates is committed. Everything it produces sits under one
home folder outside the repository, `~/projects/NBA_SIM` unless `SWISH_HOME` says otherwise:

```
~/projects/NBA_SIM/
├── swish_sim/          the working clone of this repository, where editing happens
├── swish_sim_live/     the live checkout, which cron runs at the deployed commit
├── settings/           config.toml: keys and this Mac's settings; never in git
└── data/
    ├── live/           db, archive, plans, models, features, contexts, runs,
    │                   backtests, exports, state and logs for the live system
    └── dev/            the same folders, for development
```

`SWISH_ENV` picks the environment. Cron sets it to `live`; unset means `dev`, so a command typed in the
working clone can't reach live data by accident. Never edit `swish_sim_live` by hand: it only moves to a
new commit through the deploy command, from code pushed to `main`.

Three rules keep the environments apart, and `swish` enforces them:

- **A program writes data only below its own environment's folder.** A command in dev that tries to write
  under `data/live` is stopped, even through a symbolic link.
- **Dev reads the live archive.** The live archive is the archive of record, and both databases are built
  from it. Dev's own archive is a scratch space where a collector being tried saves its files, which are
  never parsed. The `swish archive` commands look at the live archive from dev, and at dev's own with
  `--scratch`.
- **A live program starts only from the live copy, at a commit pushed to main, with nothing uncommitted.**
  `SWISH_ENV=live` in the working clone stops before it does anything, and so does a live copy with a file
  edited by hand or a commit made there that isn't on `origin/main`. The check uses `origin/main` as of
  the live copy's last fetch, which the deploy command does first.
- **A program stops on a setting it doesn't know.** A mistyped key in any settings file is reported when
  the program starts, with the file and the key.

## Deploying

A change reaches the live copy in two steps: it is merged to `main` on GitHub, and then deployed from the
working clone.

```
cd ~/projects/NBA_SIM/swish_sim
uv run swish deploy            # the newest commit on main
uv run swish deploy --check    # test it and rehearse its migrations, and change nothing
```

The working clone can be on any branch, with work in progress. The deploy doesn't use its files: it tests
a fresh copy of the commit from GitHub. It does these things in order, and stops at the first that fails:

1. fetches `main` into the live copy and picks its newest commit;
2. builds a test copy of exactly that commit in a temporary folder and runs the fast and the slow tests;
3. applies the commit's migrations and seed files to a copy of the live database, as a rehearsal;
4. holds the live copy, so that nothing new starts from it, and waits for running live programs to end;
5. moves the live copy to the commit and rebuilds its environment from the lock file;
6. has the live copy check its setup, migrate the live database and load the seed files;
7. tags the commit, such as `deploy-2026-11-19-2032`, pushes the tag and lets the live copy go.

**If a test or the rehearsal fails, nothing has changed.** A failure after that puts the live copy back
where it was, and the message says so. `docs/deploying.md` covers each message and what to do about it,
and rolling back to an earlier commit.


## The database

Each environment has its own DuckDB file, at `data/<environment>/db/swish.duckdb`. Three rules apply:

- **One door.** Every program opens the database through `swish.db.visit`, for one short piece of work. It
  takes a lock file first, so a second program waits its turn.
- **The schema comes only from `database/migrations`.** `swish db migrate` applies the numbered files in
  order and records each one. A program is refused the database unless it has had exactly this checkout's
  migrations, so code never runs against a schema it wasn't written for.
- **Every column is documented.** `database/data_dictionary.toml` describes each table and column, and a
  test fails when the two disagree.

`database/README.md` explains how to add a migration, a seed file and a dictionary entry.

### Looking at the database

`uv run swish db view` opens DuckDB's own viewer in the browser, at `http://localhost:4213`, with the
schemas and tables on the left and a place to run SQL. Press Enter in the terminal to close it.

- **It shows a copy.** DuckDB lets one program hold a database file, so a viewer open on the real file
  would stop every job. The command copies the file between two visits, shows the copy and removes it when
  the viewer closes. Jobs keep running, and what they write after the copy was made isn't shown. Run the
  command again for a fresh copy.
- **Nothing done there is kept.** A table changed in the viewer changes only the copy.
- **The first run needs the internet.** The viewer is DuckDB's `ui` extension, which DuckDB downloads once
  from `extensions.duckdb.org` and keeps in `~/.duckdb`. Nothing else in swish downloads an extension.
- **The live database** is viewed from the live copy: in `swish_sim_live`, run
  `SWISH_ENV=live .venv/bin/swish db view`.

Never open `swish.duckdb` itself in the DuckDB shell or a desktop viewer while swish is in use.

## The raw archive

Everything swish fetches is kept exactly as it arrived, one file for each request, under
`data/<environment>/archive`. The files are laid out to be browsed by hand: by what was asked for, then
by when they are about.

```
archive/
└── nba_stats/                        the source: who was asked
    └── boxscoretraditionalv3/        the endpoint: what was asked for
        └── 2025-26/                  the season
            └── 2025-11-18/           the game date, report date or day of the slate (Eastern)
                ├── BOS-at-PHI_0022500123_20251119T110512Z.json.gz
                ├── BOS-at-PHI_0022500123_20251119T110512Z.json.gz.meta.json
                ├── DEN-at-LAL_0022500127_20251119T110547Z.json.gz
                └── ...
```

- **A file's name** says what it covers and when it was fetched, in UTC. Every pull of a game sits in that
  game's date folder, so a second pull or a backfill lands beside the first.
- **The `.meta.json` companion** beside each file is readable JSON: the request, the fetch time, the status
  and a hash of the content.
- **JSON is gzipped and a PDF is kept as it is**, so an injury report opens with a click.
- **Nothing is overwritten, changed or deleted.** A repeat pull is a new file, and files are read-only.
- **The live archive is the archive of record.** Only the live copy writes it, and dev reads it. The game
  backfill that was fetched in dev is copied into it once, with new file IDs, by
  `uv run swish live archive import --from dev`. Dev's own archive is left as it is, as a scratch space.

| To | Run |
| --- | --- |
| See what the archive holds | `uv run swish archive status` |
| Find a game's files under every endpoint | `uv run swish archive ls --game BOS-at-PHI --date 2025-11-18` |
| Read a file, unzipped and laid out | `uv run swish archive show <path or file ID>` |
| Read one without swish | `gunzip -c <file> \| less` |
| Rebuild or catch up the manifest in the database | `uv run swish archive sync`, or `--dry-run` to see first |
| Check files against their hashes | `uv run swish archive check` |
| Copy dev's archive into live, once | `uv run swish live archive import --from dev --dry-run`, then without `--dry-run` |

Please don't unzip a file in place by double-clicking it in Finder, which leaves a second copy in the
archive. `src/swish/archive/README.md` has the full layout and how the collectors use it.

## Settings and keys

Settings a person might change live in `config/`, one TOML file for each component, and are committed.
Keys and this Mac's own settings live outside the repository, in `~/projects/NBA_SIM/settings/config.toml`.
`config/config.example.toml` shows its shape. To create it:

```
cp config/config.example.toml ~/projects/NBA_SIM/settings/config.toml
chmod 600 ~/projects/NBA_SIM/settings/config.toml
```

Every value in it is optional until the component that uses it is built.

## The doctor

`uv run swish doctor` checks the setup and can be run at any time. It creates the folders that are missing
for its own environment, and never changes a file or folder that exists. It reports:

- the environment, the checkout and its commit, and whether Python runs from this checkout's `.venv`;
- whether the home folder sits somewhere cron can read and no service syncs;
- whether the settings file is private, and whether every setting is known and valid;
- which keys are not set yet, by name and never by value;
- once the settings file names a backup folder, whether it is there, outside the home folder, whole on
  this Mac and can be written to;
- once it names a check at healthchecks.io, whether both addresses and the API key can do their work;
- the free disk space.

It exits with an error if a check fails. Run from the working clone it creates `data/dev`; the folders
under `data/live` are created when it runs from the live copy with `SWISH_ENV=live`.

On the Mac it also says whether the crontab starts the four lanes and whether the laptop is set to wake
each morning. Both are warnings, with the command that puts each right, because a Mac that is only used
for development needs neither. `deploy/README.md` has the steps.

## Setup

You need [uv](https://docs.astral.sh/uv/) 0.11 or newer (`brew install uv`). uv installs Python 3.12 itself.

```
git clone git@github.com:liampongracz/swish_simulator.git ~/projects/NBA_SIM/swish_sim
cd ~/projects/NBA_SIM/swish_sim
uv sync                      # installs Python 3.12 and every package into ./.venv
uv run pre-commit install    # turns on the checks that run before each commit
uv run swish doctor          # creates the missing folders under ~/projects/NBA_SIM and checks the setup
uv run swish db migrate      # creates the dev database, or brings it up to date
```

## The Python environment

Every package installs into a virtual environment, `.venv`, inside the checkout. Nothing is installed into
the Mac's own Python, Homebrew's Python or any other project, so this project can't conflict with them.

- **One environment for each checkout.** `swish_sim/.venv` and `swish_sim_live/.venv` are separate folders,
  each built from `uv.lock` by `uv sync` run inside that checkout. `.venv` is never committed.
- **Each runs its own code.** An environment installs the `src/swish` of the checkout it sits in. The
  `swish` command in the working clone can't run the live copy's code, or the other way round.
- **Python is uv's own.** `pyproject.toml` tells uv to use a Python 3.12 that uv installed, never Homebrew's
  or the system's. A `brew upgrade` can't break either environment.
- **Nothing to activate.** Inside a checkout, start everything with `uv run`, as in `uv run swish` or
  `uv run pytest`. From anywhere else, such as a crontab line, give the full path:
  `~/projects/NBA_SIM/swish_sim_live/.venv/bin/swish`.
- **The live copy has no development tools.** Its environment is built with `uv sync --locked --no-dev`,
  which installs exactly what `uv.lock` names and fails if the lock file is out of date. The deploy command
  runs this each time it moves the live copy.
- **It is checked.** `uv run swish --version` prints the code folder and the environment, and a test fails
  if the suite runs from anything but its own checkout's `.venv`.
- **Easy to rebuild.** Delete `.venv` and run `uv sync`. Nothing else lives there.

Two things would defeat this, so avoid them: setting `UV_PROJECT_ENVIRONMENT`, which points uv at another
folder, and running `pip install` by hand. With another project's environment activated in the shell,
`uv run` still uses this checkout's `.venv` and says so.

## Everyday commands

| Command | What it does |
| --- | --- |
| `uv run swish` | The one command that starts everything; lists what it can do |
| `uv run swish doctor` | Checks the setup and creates missing folders |
| `uv run swish deploy` | Tests the newest commit on main, then moves the live copy to it. `--check` tests and changes nothing, `--commit` picks an earlier commit |
| `uv run swish status` | When each lane last started, what ran today, which daily jobs are not done, which problems are open and when healthchecks.io was last signaled |
| `uv run swish alerts` | The problems that are open. `--test` sends a test message to the phone and a signal to each healthchecks.io check |
| `uv run swish health` | Works out and prints the day's health summary: pulls, credits, lanes, the morning chain, yesterday's runs, the week's fits, backups and disk. The morning chain runs it each day |
| `uv run swish refit` | The Monday check of the week's fits: simulates the next game with them and, if the run passes its checks, makes them the active version. The Monday chain runs it |
| `uv run swish backup status` | Where the backup goes, and when the archive and the weekly export were last copied there |
| `uv run swish backup daily` and `weekly` | The morning chain's back up step, which copies new archive files, and the Monday chain's export step, which exports the tables that can't be rebuilt and copies them with the seed files and a bundle of the repository |
| `uv run swish backup restore --to FOLDER` | The restore drill: builds a home folder from the backup and compares its database with the original. See `docs/restoring.md` |
| `uv run swish run JOB` | Starts one job from `config/jobs.toml` now, under its lane's lock. `--date 2026-11-18` picks the day a daily job is run for |
| `uv run swish pause` | Pauses the react, run and bulk lanes for maintenance. Name lanes to pause only those, or `--all` to pause fetch too. `uv run swish resume` undoes it |
| `uv run swish lane NAME` | One start of the fetch, react, run or bulk lane: runs its jobs that are due and not done. Cron runs this every minute |
| `uv run swish cron install` | Puts the four lines that start the lanes into the crontab, after asking. `cron show` prints them and says what is set, `cron remove` takes them out |
| `uv run swish live COMMAND` | Runs a swish command in the live copy, as cron does: `uv run swish live status`, `uv run swish live pause --all` |
| `uv run swish ui` | Serves the pages on this computer and opens them in the browser. `uv run swish live ui` serves the live ones, and can be left running. Nobody else can open them. `--port` picks another port than 8501, `--no-browser` opens nothing |
| `uv run swish db status` | Where this environment's database is, and which migrations it has had |
| `uv run swish db migrate` | Applies the migrations the database hasn't had |
| `uv run swish db seed` | Reloads the lookup tables from `database/seeds` |
| `uv run swish db copy` | Makes a fresh working copy of the database, which backtests, notebooks and other long readers open |
| `uv run swish db export` | Writes the ops, model and output schemas to Parquet under the data folder's `exports`, with a manifest of every table's row count |
| `uv run swish db view` | Opens a copy of the database in the browser, to look at and query |
| `uv run swish collect daily` | The daily run: the schedule, last night's games, second pulls, the 30 team rosters, the transaction log, and whatever an earlier day still owes. On Mondays also the reference files that change slowly. `--dry-run` prints the plan. With `--spend` it also buys back yesterday's missed labeled odds snapshots |
| `uv run swish collect timed` | The timed run: the injury reports, lineups polls, referee page polls and the afternoon transaction log due at this minute. `--watch` keeps going until just after the day's last tip, `--dry-run` prints what is due. With `--spend` it also fetches the odds and prop snapshots, which cost credits |
| `uv run swish collect credits` | Shows a day's Odds API credits, planned against charged, and how close each closing snapshot came to its game's start. `--date 2026-11-18` picks the day |
| `uv run swish collect plan` | Shows a day's plan and where each pull stands. `--date 2026-11-18` picks the day, `--all` lists every pull |
| `uv run swish collect load-logs` | Brings the database's list of archive files and its pull log up to date. The react lane runs it every minute with `--changed` |
| `uv run swish collect schedule` | Fetches the season's schedule. `--season 2025-26` fetches a past one |
| `uv run swish collect games --from 2026-11-09 --to 2026-11-15` | Fetches the eight files of each finished game in those dates. `--dry-run` prints the plan, `--keep-going` waits out a block instead of ending, and `--gap 5` slows this run down |
| `uv run swish live collect backfill odds` | Buys past seasons' game lines and player props from The Odds API, step by step, into the live archive. `--dry-run` prints every step's calls and credits and buys nothing. `--season`, `--from`, `--to` and `--step` narrow it. Stopped and run again, it buys nothing twice |
| `uv run swish live collect backfill injuries` | Fetches past seasons' injury reports from the NBA into the live archive: the daytime reports of every day from 2021-22 on. `--dry-run` prints each season's days and reports and fetches nothing. `--season`, `--from` and `--to` narrow it. Stopped and run again, it fetches nothing twice. `--recheck-not-there` asks again for the reports it was told the NBA doesn't have |
| `uv run swish live collect backfill reference` | Fetches past seasons' reference data from the NBA into the live archive: team rosters and season totals from 2010-11, the draft combine from 2000-01, the draft history and the list of every player, then the details of each player no roster lists. `--dry-run` prints the files and fetches nothing. `--season` narrows it. Stopped and run again, it fetches nothing twice |
| `uv run swish collect audit --from 2026-11-09 --to 2026-11-15` | Reads the saved game files of those dates and reports a play-by-play whose final score differs from the box score's, a tracking box score of zeros, a file the archive has no good copy of, and a row of the list of known gaps that no longer holds. Fetches nothing. `--all` also lists what the list already has |
| `uv run swish collect gaps` | Shows the game files that are missing or incomplete and being asked for again each day, and the ones swish has added to the list of known gaps by itself. Then loads the whole list into the database |
| `uv run swish features registry` | Lists every feature the registry declares, and names the feature set they make. Says where the registry and the code differ |
| `uv run swish features build GAME_ID --at "2026-12-05 17:00"` | Builds one game's features as they stood at a cutoff, Eastern time, and says what was built. `--values` prints every value, and `--fresh` works them out again |
| `uv run swish features leaks --at "2026-11-20 17:00"` | Checks on that day's games that no feature reads the market or past the cutoff, on a scratch copy of the database. Says what it took out and each value that changed |
| `uv run swish features update` | The daily update: builds the features of today's games that haven't tipped, keeps the week's fits on disk, says how long it took, and makes a fresh working copy. `--stage` says which stage to build (1 unless told), `--no-copy` leaves the working copy alone. The morning chain runs it with `--stage 2` |
| `uv run swish backtest references --from 2024-10-22 --to 2025-04-13` | Scores the naive references over those dates: each player's season average and last five games, and the league's average margin and total. Reads the working copy, so run `uv run swish db copy` first |
| `uv run swish backtest baseline --from 2024-10-22 --to 2025-04-13` | Scores the baseline over those dates: so far each game's margin and total, a step at a time from the team anchors through the roster adjustment to rest, travel and altitude, against what happened, the league's average and the closing line. Reads the working copy too |
| `uv run swish backtest availability --from 2024-10-22 --to 2025-04-13` | Scores each rostered player's chance of playing over those dates by log loss, a step at a time from one league rate to the full regression, with tables of the chances given against how often those players were available. Reads the working copy too |
| `uv run swish backtest tune I1 --from 2022-10-18 --to 2025-04-13 --k 8,15,30` | Scores the baseline under each setting of one feature's numbers and lists them from the best. `--half-life` and `--set name=values` give the other numbers to try, and `--draw make` or another draw scores a draw of a chance in place of the baseline. Changes nothing |
| `uv run swish backtest tendencies --from 2024-10-22 --to 2025-04-13` | Scores each team's pace on offense and on defense and how often it runs, built as known before each game, against the league's for every team: the seconds its possessions took by absolute error, and whether each possession won in play was in transition by log loss |
| `uv run swish backtest rotation --from 2024-10-22 --to 2025-04-13` | Scores who is on the floor at each half minute from each team's rotation templates, built as known before each game for the players who were in uniform, against every step alike and against the same rotations as they were played, with the realism checks and how far the templates' minutes are from stage 1's |
| `uv run swish backtest benching --from 2024-10-22 --to 2025-04-13` | Scores when a team empties its bench, each game followed along the margin it was played to: the table's chance at each half-minute step at which a team could have against one chance for every step, with the expected and the emptied counts by margin and by minutes left, and then the fourth quarter, who is on the floor and the regulars' minutes, from the templates alone and with the bench emptied |
| `uv run swish backtest fouls --from 2024-10-22 --to 2025-04-13` | Scores what a coach does with a player who fouls, each game followed along the fouls that were called: whether a player was off the floor a minute after his second to fifth foul, from the league's table against one share for every foul, and the player's minutes in the rest of the period after a foul that runs ahead of it, from the templates alone and with the benching played |
| `uv run swish backtest closing --from 2024-10-22 --to 2025-04-13` | Scores who a team has on the floor at the end of a close game, each game followed along the margin it was played with: from the first half-minute step inside the last five minutes at which a team was within five points, the share of the time played by the rotation templates' fives, by the team's closing fives (B8), by the likeliest of them and by the five with the most minutes, and log loss on who was on the floor, the closing fives against the templates alone |
| `uv run swish backtest other-fouls --from 2024-10-22 --to 2025-04-13` | Scores the fouls that aren't on a shot: how many each team drew in a game against the chance of one summed over its chances with the fives that were on the floor, the players' own rates (C6, D7) against the league's by absolute error, then which of the five defenders was charged and which of the five on offense drew it, by log loss against one chance in five |
| `uv run swish backtest swings --from 2024-10-22 --to 2025-04-13` | Scores the player's night (C13): the chances a player ended, given the fives he was on the floor with, and the shots he made, given his attempts, each against a range from chance alone, with the uncertainty of his rate, with the league's swing and with his own. Prints the squared miss over the one expected and how often the middle 50 and 80 percent held the count, then the log loss with the swing against without |
| `uv run swish backtest lineups --from 2024-10-22 --to 2025-04-13` | Scores the five on offense (F1, F2): whether an attempt in the half court was a three, whether a two was at the rim, whether a shot at the rim and one from elsewhere went in, and whether a chance was a turnover, each from the player's own rate with the defenders in and then with the usage load, with spacing and with both, by log loss, once over every chance and once over the fives with fewer than 50 earlier chances together, with what was expected and what happened by how far the five was from the player's usual |
| `uv run swish backtest role-priors --from 2024-10-22 --to 2025-04-13` | Scores the role prior of the rates of a chance: every draw of a chance twice in one walk, with the switch `role_prior` off and on in the ten features that have it, each player given his own rates, by log loss with the dates resampled |
| `uv run swish backtest crashing --from 2024-10-22 --to 2025-04-13` | Scores crashing the glass (E3): whether each rebounded miss went to the offense, with the ten players' rebounding shares alone and with what the two teams add to them, by log loss with the dates resampled, and the offense's share expected against what happened by how far the teams were expected to move it |
| `uv run swish backtest team-fouls --from 2024-10-22 --to 2025-04-13` | Scores the team foul tendency (E5): whether each try drew a shooting foul, by log loss, and how many fouls not on a shot each team drew in a game, by the loss of a count, each with the players' rates alone and with what the defending team adds to them, with the dates resampled |
| `uv run swish backtest creation --from 2024-10-22 --to 2025-04-13` | Scores creation (F3): whether a chance a player ended was a turnover and whether a shot he made was assisted, each without and with what the passing around him adds, by log loss with the dates resampled, over every chance and over the fives that had seldom played together |
| `uv run swish backtest sizes --from 2024-10-22 --to 2025-04-13` | Scores rebounding size (F5): whether each rebounded miss went to the offense, with the ten players' rebounding shares alone and with what the two fives' combined rebounding and heights add, over every miss and over the fives that have seldom played together |
| `uv run swish backtest lineup-pace --from 2024-10-22 --to 2025-04-13` | Scores lineup pace (F8): how many seconds each first chance took, with the two teams' pace alone and with what the five on offense adds, over every first chance and over the fives that have seldom played together |
| `uv run swish backtest referees --from 2024-10-22 --to 2025-04-13` | Scores the referee crew (G5): whether each try drew a shooting foul, by log loss, and how many fouls not on a shot each team drew, with the players and the defending team alone and with what the game's officials add |
| `uv run swish backtest handling --from 2024-10-22 --to 2025-04-13` | Scores ball handling (C11): which of the five ended each chance, by log loss, with the five's usage strengths alone and with the lean toward its ball handlers, over every chance and over the fives that have seldom played together |
| `uv run swish backtest stage-2 --from 2024-10-22 --to 2025-04-13` | Runs every backtest of stage 2 in turn, each as its own command would, and prints each one's output under its name. One that stops says why and the rest still run. `--only` names some of them |
| `uv run swish simulate league --season 2024-25` | Checks the loop against the league: counts the season's rates, replays each game's rotation at them, and prints each figure for the real league and the simulated one. `--games 200` replays that many. It reads the working copy, so run `swish db copy` first |
| `uv run swish simulate speed` | Times 10,000 simulated games of a made-up matchup on one core, against the target of a minute |
| `uv run swish simulate game 0022600315 --at '2026-12-05 17:00'` | Runs stage 1 for one game from what was known at the cutoff. `--keep` keeps the run in its folder |
| `uv run swish simulate game 0022600315 --at '2026-12-05 17:00' --stage 2` | Runs stage 2 for the same game, and prints each player's simulated minutes beside stage 1's |
| `uv run swish backtest simulator --from 2024-10-22 --to 2025-04-13` | Steps S3 to S5's check: plays each game of the dates 100 times at stage 2, reconciled from a pilot of `--pilot` games, and prints minutes beside stage 1, the four realism checks, the league's figures, the reconciliation's forecasts and weights, and the 50 and 80 percent ranges. `--every 10` takes every tenth game, and `--stage 3` plays stage 3 against stage 2 and ends with the stage 3 gate. It writes the team-game table and prints the sizes of 2.6b's team's night and game's pace |
| `uv run swish backtest market-reference --from 2023-10-24 --to 2025-04-13` | The pricer's step P5: the closing game lines read again with the vig taken off in proportion and by the power method and Pinnacle counted once and twice, each scored by log loss against results, and the moneylines by the favorite's chance. It reads the working copy, so run `swish db copy` first |
| `uv run swish backtest edges --from 2023-10-24 --to 2025-04-13 --workers 4` | Replays stage 2, or 3 with `--stage 3`, and the pricer at the morning, afternoon and pre-tip cutoffs, 2,000 simulated games each, and scores every priced side as a bet against the close (closing line value) and the box score (profit of flat stakes): flagged bets by cutoff, market and group with the edge confirmation test, each hold status, and the ways of choosing bets side by side. Writes the bets to `backtests/edges/` and the scores to output.backtest_runs and output.backtest_scores. It reads the working copy, so run `swish db migrate` and `swish db copy` first. `--every 5` is a quicker look, and `--holdout` is for the season held back once the rule is locked |
| `uv run swish backtest live` | Scores the live runs of the last three days against the close and what happened, and every live day so far as one, then flags the misses too large for chance and checks the last 30 days for drift. Step 5 of the morning chain runs it each morning |
| `uv run swish pricer consensus --all` | Reads every odds snapshot into market.consensus, as after `swish parse rebuild`. Without `--all` it reads the last two days' new snapshots, and with `--missing` every one not read yet, of any age |
| `uv run swish pricer price RUN` | Prices a kept run against its snapshots and its close: projections, priced lines and edges. `swish pricer reprice RUN_ID` prices a stored run again against later snapshots, with nothing simulated |
| `uv run swish archive status` | Where the raw archive is, and the files for each source and endpoint. In dev it is the live archive, and `--scratch` shows dev's own |
| `uv run swish archive ls` and `show` | Lists archive files, and prints one unzipped. `--scratch` in dev looks in dev's own archive |
| `uv run swish archive sync` | Adds a manifest row for every archive file that lacks one. `--dry-run` changes nothing. In dev it fills dev's database from the live archive, and `--rebuild` first empties dev's list of files, which may still hold dev's own from before |
| `uv run swish archive check` | Checks that files have their companions and match their hashes |
| `uv run swish live archive import --from dev` | Copies the dev archive's files into the live archive, each with a new file ID, and checks each copy against its hash. Dev's archive is only read. `--dry-run` prints the files and sizes and writes nothing. `--source`, `--endpoint` and `--season` narrow it. Stopped and run again, it carries on and copies nothing twice |
| `uv run pytest` | The fast tests, which include the import rules. `uv run pytest -m slow` runs the slow ones. Add `-n auto` to run them on every core at once, as the checks on GitHub do |
| `uv run ruff check` and `uv run ruff format` | Lint and format |
| `uv run mypy` | Types |
| `uv run lint-imports` | The table of allowed imports from `src/swish/README.md`, with details |
| `uv run pre-commit run --all-files` | Every check that runs before a commit |

Before each commit, pre-commit runs ruff, scans for keys, and blocks data files, the outside settings file
and anything over 1 MB outside `tests/fixtures`. GitHub runs the same checks, the types and the fast tests
on every push.

## Changing a dependency

Every version is pinned: direct dependencies in `pyproject.toml`, and everything they bring in, in
`uv.lock`. To add or upgrade a package, change its pin in `pyproject.toml`, run `uv lock` and commit both
files. The versions of the pre-commit hooks are in `.pre-commit-config.yaml`, and those of uv and the
GitHub actions are in `.github/workflows/checks.yml`.
