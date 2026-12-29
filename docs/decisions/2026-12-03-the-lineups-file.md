# The lineups file

Decided 2026-12-03, while building the second part of parser step R7: the lineups parser. The code is
in `swish.parsers`: `sources/lineups.py` reads a copy of the file, `load_lineups.py` writes each
team's versions, and `builders/actual_lineups.py` writes the lineup each game was played with.

## What the file turned out to be

The NBA's daily lineups file lists the day's games, and under each team a row for each player it has
something to say of. A team's entry goes through three forms in a day:

| Form | What the entry holds | First seen, at the middle |
| --- | --- | --- |
| The expected five | Five rows marked Expected, each with a position | At the first poll of the day, 9:00 AM Eastern |
| The active list | A row for every player on the roster, Active or Inactive, with no position. The five are still marked Expected | 50 minutes before the tip |
| The confirmed five | The five rows with a position are now marked Confirmed | 22 minutes before the tip |

The design expected the first and the third. The second is new: **the active list comes about half an
hour before the starters are confirmed**, with the five still only expected. That is half an hour's
notice of who is out.

So a row with a position is a starter, and a row without one says whether a player is active. While
the five is expected and the active list is up, the file lists each starter twice. An expected
starter's own row always says Active, whatever the list says of him, so it counts for nothing.

## What was measured

Every copy of the file in the archive on 2026-12-03 was read on the laptop: 827 copies from 11 game
days, 19 November to 2 December 2026, with 85 games and so 170 team entries.

- **All 827 were read, and none failed.** Every game is on the schedule and every team is one of its
  game's two.
- **827 copies hold 489 versions.** A copy is saved whenever anything in the file changes, and most
  changes touch one or two teams. A team has three versions a game on average, and never more than
  eight.
- **The expected five** was seen for 160 of the 170 team entries, at the middle 11 hours before the
  tip.
- **The confirmed five was caught before the tip for 102 of 170.** On the five days the collector
  polled all day, it was caught for every one of 78. On the other six days the collector ran for part
  of the day or not at all near the tip: 24 were caught, 30 were first seen after the tip and 38
  never.

How right the file was, against the box scores of the same games:

| | Starters right | Whole five right |
| --- | --- | --- |
| The first expected five | 697 of 800, 87 percent | 79 of 160 teams, 49 percent |
| The last expected five before the tip | 731 of 800, 91 percent | 100 of 160 teams, 63 percent |
| The confirmed five, before the tip | 508 of 510 | 100 of 102 teams |
| The active list, before the tip | 1,448 of 1,449 listed active are in the box score, and none of the 516 listed inactive is | |

Two confirmed fives were wrong, and the file put both right at the tip. Ten game days is a small
sample, and the feature builder will measure this again over a season.

## Choices

- **A version is one team's entry, written only when it changes.** Loading every copy whole would
  write 123,000 rows for these 11 days. Versions are 5,967. `known_at` is the fetch time of the first
  copy that shows the version, as the design says.
- **The loader works a day at a time.** Telling what changed takes the copies in order. When any copy
  of a day is still to read, every copy of that day is read again and the day's rows are written
  afresh. A full day is about 150 small copies, so this takes a moment.
- **One row for each player in a version**, with `is_starter` and `is_active`. `is_active` is empty
  when the entry has no active list, except for a confirmed starter. `is_starter` is empty in an
  entry that names no five, which happened once, for one copy, during a game.
- **A version is `expected` until its five is marked confirmed**, even once it has the active list.
  The latest version at or before a cutoff says everything the file had said of the team by then.
- **Versions from after the tip are kept**, with their real `known_at`. A run with a cutoff before the
  tip never sees them.
- **The player comes with the NBA's ID**, so no name is matched.
- **A copy fetched long after the day**, which the archive marks as a backfill, shows only how the
  file ended up. Its entry is written as known 20 minutes before the tip, as the design says, marked
  `is_backfill`, and only for a team whose confirmed five no copy from the day itself caught before
  the tip. No such copy is in the archive yet, since the lineups backfill isn't built. One caution
  for when it is: a finished day's file has the corrections made at the tip, so a backfilled five is
  a little closer to the actual five than a confirmed one really was.
- **A game that isn't on the schedule** has its rows left out and noted on the copy. If the day is
  today's or later, its copies stay on the work list and the day is read again on the next run. Since
  2026-12-29 for two days at most:
  [files that wait for the schedule](2026-12-29-files-that-wait-for-the-schedule.md).
- **The actual lineup** is written from `core.player_games` when a game's box score is loaded, and
  again when it is loaded again: who started, and who dressed. It is known from the tip.
- **A confirmed lineup is recovered from the box score** for each team whose confirmed five the file
  doesn't have from before the tip. This was added on 2026-12-08, with feature A5. The design
  treats past seasons' starters as known from 20 minutes before the tip, and the file has no history
  before 19 November 2026. The recovered rows are of the type `confirmed`, dated 20 minutes before
  the tip and marked `is_backfill`: the box score's starters are the five, and a player who dressed
  is active. They carry the box score's source, which tells them from the file's. They are written
  again when the box score is, and taken out if the box score is or if the file's own confirmed
  five for the team turns up, as a backfilled copy's would. A five the file first showed after the
  tip stays beside the recovered one, with the time it was really seen. The same caution holds as
  for a backfilled copy: this is the lineup played, which a confirmed five was for 508 of 510
  starters, so a pre-tip run of a past game knows a little more than a live one did.

## The table

`pregame.lineups` has the design's columns and five more: `is_backfill`, and the usual four that say
where a row came from. `is_starter` can be empty, which the design didn't allow for.
