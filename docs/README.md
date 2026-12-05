# docs

The design stays in the design doc: [DESIGN - NBA Simulator](https://docs.google.com/document/d/1dSMqilE7oqz1ozIgC_x8L93159iwZ1p5DiAaTuVWcJY/edit).

This folder holds what belongs next to the code: how to deploy, how to restore a backup, the runbook, and
short notes on decisions made while building.

## How to

- [Deploying](deploying.md): what `swish deploy` does, what each of its messages means, and rolling back.
- [Restoring from the backup](restoring.md): what the backup holds, the restore drill, and rebuilding the home folder after a loss.

## Decisions

- [Paid pulls land in the live archive](decisions/2026-11-17-paid-pulls-land-in-live.md): why the raw archive, and never the database, moves from dev to live.
- [How a deploy runs](decisions/2026-11-19-how-a-deploy-runs.md): why the commit being deployed runs its own deploy, and why the database is migrated after the live copy moves.
- [How the lanes run jobs](decisions/2026-11-20-how-the-lanes-run-jobs.md): why the run log is files first, why a job runs inside its lane's program, and what "left for the next morning" means.
- [How cron starts the lanes](decisions/2026-11-20-how-cron-starts-the-lanes.md): why the crontab lines are written by a command, why the fetch lane's pulls never open the database, and how the laptop is kept awake.
- [How alerts reach the phone](decisions/2026-11-20-how-alerts-reach-the-phone.md): why the alerts are a file first, what an hour without a network sends, how fifty failures become three messages, and how the game-day check is paused.
- [How backups and restores work](decisions/2026-11-20-how-backups-and-restores-work.md): why the backup target is never created, what the weekly export's manifest is for, how a restore proves itself, and how a weekly job is due.
- [The closing line](decisions/2026-11-25-the-closing-line.md): why the books' start and the real tip decide which odds are pre-game, never the NBA's listed time, and what a late close is.
- [Who coached when](decisions/2026-11-27-who-coached-when.md): why past head coaches are a seed file kept by hand, and what a spell's dates mean.
- [Heaves](decisions/2026-11-30-heaves.md): the action the feed logs from 2025-26, the one rule that finds the same shot in every season, and what the box score does with it.
- [The cutoff and the price](decisions/2026-11-30-the-cutoff-and-the-price.md): what a run may see at its cutoff, which time counts as known for a report and an odds snapshot, and why the morning and afternoon runs are priced 15 minutes later.
- [Past rosters](decisions/2026-12-01-past-rosters.md): why a past roster is never read from the game being projected, how each signing, trade and release gets the time it could first have been known, and what the box scores show of how often a roster changes.
- [Props at stage 1](decisions/2026-12-01-props-at-stage-1.md): why the baseline draws each player's line so that props have a score to beat, what two held-out seasons of box scores and a week of prop odds show, and why it flags no prop.
- [One archive of record](decisions/2026-12-01-one-archive-of-record.md): why the live archive is the only one parsed, how dev's game backfill is copied into it with new file IDs, and what stays in dev.
- [Game files that stay wrong](decisions/2026-12-01-game-files-that-stay-wrong.md): why the daily run asks again for a file that is missing or incomplete, lists it as a gap by itself after a week of asking, and keeps those rows in the archive and not in the seed file.
- [The schedule and the players](decisions/2026-12-03-the-schedule-and-the-players.md): which listed games become games, why the Cup final is its own season type, how an arena's names map to one building, what a neutral site is, and how the player table is put together from six kinds of file.
- [Possessions, chances and stints](decisions/2026-12-03-possessions-chances-and-stints.md): the measured pass rate of the box score test, the 28 games that are held and why, who decides who is on the floor, the rules of a possession that the real files forced, and where the build departs from the design.
- [The daily parse and the rebuild](decisions/2026-12-03-the-daily-parse-and-the-rebuild.md): the three commands that run the parsers, the order of a full run, how a rebuild is checked table by table and why it leaves the seed files alone, the scheduler's three jobs, the alert for a file that can't be read, the two new health items, how the rebuild holds the clock still for the odds labels, and what the first load and the first rebuild of the real archive measured.
- [The corrections file](decisions/2026-12-03-the-corrections-file.md): what became of each of the 28 held games, the five kinds of line and when a line is used, the two parser rules written in place of lines, the three games still held and why, and where the build departs from the design.
- [The injury reports](decisions/2026-12-03-the-injury-reports.md): what was measured over all 27,117 reports in the archive, the two layouts the NBA has used, how a report's PDF is read, what happens to a game that isn't on the schedule, how a reason gets its category, and where the build departs from the design.
- [The lineups file](decisions/2026-12-03-the-lineups-file.md): the three forms a team's entry takes in a day, what was measured over the 827 saved copies, how right the expected and confirmed fives were, and why a row is written only when a team's entry changes.
- [Matching names to players](decisions/2026-12-03-matching-names-to-players.md): what was measured over every name in the prop odds and the injury reports, the four ways a name fits a player, why it is only looked for on the team or in the game, what waits for review, and where the build departs from the design.
- [The odds](decisions/2026-12-03-the-odds.md): what was measured over the 59,515 saved odds responses, what a snapshot is, which games and prices are left out, how each snapshot gets its label, how the labels fall on three seasons, and how fast the load is.
- [The referee page](decisions/2026-12-03-the-referee-page.md): what was measured over the 74 saved copies of the page, why an official is matched by name and not by number, and how a game no saved page lists gets its crew from the box score.
- [The events and the later fixes](decisions/2026-12-03-the-events-and-the-later-fixes.md): what the play-by-play holds season by season, why the live feed alone doesn't equal the box score, how the NBA's second play-by-play is used to put that right, and what was measured over every game in the archive.
- [Box scores and spells](decisions/2026-12-03-box-scores-and-spells.md): why a game is loaded whole from the newest copy of each file, the two checks that hold a game, what was measured over every game in the archive, who counts as inactive, and how the parser follows the list of known gaps.
- [Building the rosters](decisions/2026-12-05-building-the-rosters.md): what the real transaction log holds, the one rule for when a move is known, how the log, the box score lists, the roster pulls and the injury reports are put together in the order they could be known, and the rules the first note didn't have: a change of contract starts a new spell, a 10-day contract is written with its end, and a player missing from a season's first list left on June 30.
- [The feature builder's frame](decisions/2026-12-05-the-feature-builders-frame.md): when a game's result counts as known, how one reader holds every feature to the cutoff, what makes a new feature set, why fractions are added outside SQL, the shape of the cache, and a wrong answer from DuckDB 2.0.0 that is now switched off for every connection.
- [The leak check](decisions/2026-12-05-the-leak-check.md): how every feature is shown to read neither the market nor past its cutoff, by working it out again on a scratch copy of the database with the odds emptied and the later rows taken out; why the cutoff's rule is written a second time, table by table; what the check was shown to catch, and what it can't see.
- [The shared arithmetic](decisions/2026-12-05-the-shared-arithmetic.md): how a rate is worked out from a player's games: a game's age in his own games with each offseason counted as extra, the weights, the shrinkage toward a prior, why the prior counts as k opportunities in the effective sample size at every layer, and why every sum is one that doesn't depend on the order of the rows.
