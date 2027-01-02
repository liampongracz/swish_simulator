# Building the rosters

Decided 2026-12-05, in step R10. [Past rosters](2026-12-01-past-rosters.md) says what `ref.rosters` must
hold and why: a run sees the roster as it was known at its cutoff, and each start and each end of a
spell carries the time it could first have been known. This note is how the table is built, what the
real transaction log showed, and the rules that had to be added to make it work.

## The three tables

- **`ref.transactions`** is the NBA's transaction log, one row per player per move, with the time the
  move could first be known. `swish parse transactions` fills it.
- **`ref.roster_pulls`** is each live pull of a team's roster, one row per player, with the fetch time.
  The reference parser fills it from the roster files it already read for birth dates. A roster
  fetched long after the fact, such as a past season's, shows the team at the season's end and is left
  out.
- **`ref.rosters`** is the spells. `swish parse rosters` works it out from those two tables, the box
  score lists in `core.player_games` and the injury reports. It reads tables and never a file.

The feature builder's reader has a view over the third, `known_rosters`: the rows whose `known_at` is at
or before the cutoff and whose `end_known_at` is empty or after it. It has no column that says when a
spell ends, so a run can't know a player is about to leave.

## What the log holds

The copy of 5 December 2026 has 10,160 rows from 1 July 2015 on, newest first.

| Kind | Rows | A sentence |
| :-- | --: | :-- |
| Signing | 4,678 | Utah Jazz signed guard Cam Thomas to a Rest-of-Season Contract. |
| Waive | 3,453 | Utah Jazz waived center Tony Bradley. |
| Trade | 1,817 | New Orleans Pelicans received guard Jalen Green from Phoenix Suns. |
| ContractConverted | 139 | Phoenix Suns converted the contract of forward Drew Timme to a Two-Way Contract. |
| AwardOnWaivers | 73 | Phoenix Suns claimed forward Drew Timme off waivers. |

- **A trade** has a row for each player a team received, under that team, with the sending team's ID.
  522 of its rows are for picks and cash, name no player, and are left out. That leaves 9,638 moves.
- **A signing's contract** is one of eight wordings. Two-Way Contract (971) and 10-Day Contract (775)
  are their own kinds. Contract, Rest-of-Season Contract, Rookie Scale Contract, Veteran Extension,
  Rookie Scale Extension and Substitute Player Contract are all `standard`, as is the NBA Contract a
  two-way player is converted to. The verb is signed or re-signed, and it isn't used: John Tonje's
  first row with Boston says the Celtics re-signed him to a 10-day contract.
- **Every row has a label**, such as `Signing 1158839` or `Trade 2026019`. A label, a team and a
  player name one row: no two of the 9,638 share all three. That is the table's key.
- **The number in a label runs in the order the moves were made.** 70 times a player has two rows on
  one day. Signed and waived (6), claimed and converted (8) and traded twice (10) all have the lower
  number first. Trades are numbered apart from the rest, and the 34 players traded and waived in a
  day show that a trade comes first. A player can't be waived and then traded.
- **A 10-day contract is followed by another signing with the same team within 30 days 387 times of
  775**: a second 10-day contract (216), a rest-of-season contract (137) or a two-way one (34). The
  next signing is dated 10 days after the first 254 times and 11 days after 58 times.

## When a move is known

The collectors have saved the log every morning since 1 December 2026, and on the afternoon of a game
day. The seven copies so far differ three times:

- The trade of 3 December, Jalen Green for Dejounte Murray, is in the copy of 4:30 PM that day and not
  in the morning's.
- A row for picks, dated 8 November, first showed on 2 December.
- Igor Milicic's two rows were reworded, from "Igor Milicic, Jr." to "Igor Milicic", under the same
  labels.

So the rule is one line. **A move is known from the fetch time of the first copy that shows it, or from
6:00 AM Eastern on the day after its date if that is earlier.** Every move made before the log was
collected gets the morning after its date, which is the rule the first note set for the past. A move
made since gets the pull that showed it, which was 4:30 PM on the day of the trade above. A move the
log is late to show still counts from the morning after it was made, since the move was public then.

A row keeps the time it was first known when a later copy rewords it. A move that a later copy no
longer shows is marked withdrawn, and the rosters builder leaves it out. None has been withdrawn yet.

The loader reads only the new copies when they are all newer than those it has read. Otherwise it starts
again from the first copy, so the same copies always give the same rows. One copy takes a fifth of a
second.

## How the records are put together

The builder takes every record in the order it could be known, and keeps each player's spell as it
stood at that moment. A record that shows a player on a team he has no spell with starts one, and ends
the spell he had elsewhere. So each change is dated by its earliest record, and what the table says of
any moment is what could be known then. A test builds the table twice, once from every record and once
from only those known by a cutoff, and the two give the same roster at that cutoff.

| Record | Known | Starts a spell | Ends a spell |
| :-- | :-- | :-- | :-- |
| Transaction log | As above | Signing, trade, waiver claim | Waiver |
| Box score list | 20 minutes before the tip | A player on it | A player with a spell who isn't on it |
| Roster pull | When it was fetched | A player on it | A player with a spell who isn't on it |
| Injury report | The time printed on it | A player named under a team | Never |

Records known at the same moment are taken in a fixed order, and the moves of one day in the order the
log's numbers give.

## Rules the first note didn't have

1. **A change of contract ends the spell and starts another.** The design gives a spell one
   `contract_type`. A two-way player converted in January would otherwise show `standard` to a run in
   November. So a conversion, a new signing of another kind, a second 10-day contract and the first
   word of a contract all end the spell and start one the next day. A new column, `joined_date`, is
   the first day of his unbroken time with the team and is the same on both rows, for the features that
   count his games since he joined. The rule that makes the leak tests simple follows from this:
   nothing on a row but its end is ever learned after its `known_at`.
2. **A spell first seen on a list has no contract** until the log names one, which is usually the next
   morning: 38 percent of arrivals are dated the day of the player's first game. A traded player keeps
   the contract he had with the team that sent him, and a claimed one the contract he was waived on.
   A spell of a player who signed before July 2015 has none.
3. **A 10-day contract ends at the midnight after its tenth day**, and the row is written with that end
   when the spell starts, even while it is still to come. The NBA's rule is ten days or three games,
   whichever is longer, and the builder uses the ten days alone. A list or a pull that shows the player
   afterwards starts another spell.
4. **An injury report never puts a player back on the team of his last spell.** A report can lag a
   move, and a traded player named under his old team would otherwise bounce between the two. The log,
   a list or a pull brings a player back. Changed 2027-01-02: it is the last team he left that counts,
   and any team he left in the week before. The last spell can be with the team he is on now, when his
   contract became known the morning after his first game, and a player traded on twice in a day has
   left two teams.
5. **The offseason rule.** A contract that runs out is in no log, and the archive has no preseason
   games. Built from the log alone, the 30 teams have 24 to 40 players each today, since nothing ends
   the spell of a free agent who left. A team's first list of a season does, but it is known only 20
   minutes before the tip, so the morning run of a past opening night would project every player who
   had left in July. So a player who isn't on his team's first list of a season, with no record since
   June that shows him there, is taken to have left when contracts end on June 30, known from midnight.
   This is the one place the builder uses a later record to date an earlier one. What it assumes is
   public knowledge: who was under contract on July 1.
6. **A team's first list in the archive, in October 2021, gets the same rule.** Spells from the log's
   first six years have nothing but the log behind them, so the rosters before that date are rough.

## What the build measured, and what waits for dev

Against the real log, in a scratch database with no games:

- The reader takes all 9,638 moves, and none has a kind or a contract it doesn't know.
- The seven copies load as above: two moves added from the afternoon pull, two reworded, none
  withdrawn.
- The builder makes 5,400 spells from the log alone in a quarter of a second: 3,489 standard, 982
  two-way, 775 10-day and 154 with no contract, which are players traded or claimed whose signing the log
  doesn't have.
  765 of the 10-day spells run their ten days, and 10 end sooner by a waiver or another signing.

With five seasons of made-up box score lists and injury reports the builder takes half a second, so it
can run in the react lane after each injury report.

The table's real test needs the box score lists, which are in dev's database. `swish parse rosters`
ends with a check, by season: each team's list in each regular season game against the roster known at
10:00 AM Eastern that day. It counts the team-games where the roster lacked a listed player, where it
lacked one who went on to play 10 minutes or more, and where it had a player the list lacked. The first
note measured that the log leaves the morning roster wrong about a player of 10 minutes or more in 0.3
to 1.1 percent of team-games. The check should land there.

### The first run in dev

Liam ran it on 2026-12-05, on every game in dev: 9,638 moves, 13,864 box score lists, 150 roster pulls
and 124,827 names from the injury reports gave 6,123 spells, 526 of them current, in one second.

| Season | Team-games | Roster lacked a listed player | One who played 10 minutes or more | Roster had a player the list lacked |
| --- | --- | --- | --- | --- |
| 2021-22 | 2,460 | 150 (6.1%) | 40 (1.6%) | 47 (1.9%) |
| 2022-23 | 2,460 | 56 (2.3%) | 13 (0.5%) | 26 (1.1%) |
| 2023-24 | 2,460 | 76 (3.1%) | 19 (0.8%) | 29 (1.2%) |
| 2024-25 | 2,460 | 88 (3.6%) | 29 (1.2%) | 35 (1.4%) |
| 2025-26 | 2,460 | 96 (3.9%) | 36 (1.5%) | 48 (2.0%) |
| 2026-27 | 654 | 22 (3.4%) | 2 (0.3%) | 6 (0.9%) |

Three seasons are inside the first note's range and three are above it: 1.2, 1.5 and 1.6 percent. The
check didn't say why. `swish parse rosters` now gives each miss a reason, the first of these that holds:

- **he joined that day**: the log dates a signing, a claim or a trade for him to that team on the day
  of the game, so it showed the next morning. No roster built that morning could have had him;
- **the log dates his arrival after the game**, by up to three days;
- **the roster had taken him off**, and by which record or rule: the log, a box score list, an injury
  report, a 10-day contract running out or the offseason rule. These are the builder's own doing, and
  the ones a rule could be changed for;
- **nothing named him with the team before that day**.

`--misses 2025` lists each miss of the season that starts in that year.

### What the reasons show

Liam ran it again the same day. A team-game can have two such players, so there are a few more misses
than team-games.

| Season | Misses | Joined that day, by the log | Logged after the game | Taken off by the roster | In no record before |
| --- | --- | --- | --- | --- | --- |
| 2021-22 | 47 | 46 | 0 | 1, by an injury report | 0 |
| 2022-23 | 14 | 11 | 0 | 0 | 3 |
| 2023-24 | 20 | 20 | 0 | 0 | 0 |
| 2024-25 | 29 | 28 | 1 | 0 | 0 |
| 2025-26 | 40 | 36 | 0 | 2: an injury report, and a 10-day contract running out | 2 |
| 2026-27 | 2 | 2 | 0 | 0 | 0 |

Of the 152 misses, 143 are players the log dates to the team on the day of the game. The log gives no
time of day, so a move counts as known from the next morning, and no roster built at 10:00 AM could
have had them. The seasons above 1 percent are the ones with the most such signings: 2021-22 had the
hardship contracts of that winter. The builder's own rules took a player off wrongly three times in
five and a quarter seasons, and five players were in no record at all. With the same-day arrivals set
aside, every season is under 0.2 percent of team-games.

**No rule is changed.** Three seasons measure a little more than the first note's range of 0.3 to 1.1
percent, and the reasons say all of it is same-day arrivals. Two things follow:

- A player who joins on the day of a game and plays has no projection in the morning and afternoon
  runs. The pre-tip run has the night's list, so it has him.
- The afternoon run could be given the day's moves if the live log shows them by 5:00 PM. A move that
  is collected live is known from the pull that showed it, so a season of live collection will say
  how often that is. Past seasons can't, because their log has dates and no times.

## Where the build departs from the design

- `ref.rosters` has three columns the schema tab doesn't: `joined_date`, and `known_from` and
  `end_known_from`, which name the record or the rule behind each start and end.
- `contract_type` can be empty.
- A spell is a player's time on a team under one kind of contract, not his whole time on the team.
- `ref.transactions` and `ref.roster_pulls` are new tables.

## Left for later

- **Names.** The player names builder still finds a team's players in its box scores and lineups. The
  rosters builder reads the players those names were matched to, so the two can't each wait for the
  other. The names builder could read the log's players as well.
- **Moves made on a game day.** The first note left open whether an afternoon run of a past game can be
  given that day's moves. The afternoon pulls will show how soon a move appears: the one trade so far
  was in the 4:30 PM copy.
- **Head coaches** are still the seed file `ref.coach_spells`.
