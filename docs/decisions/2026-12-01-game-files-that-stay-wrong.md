# Game files that stay wrong

Decided 2026-12-01 by Liam, after the audit of the 2026-27 games fetched so far found 18 files to add to
the list of known gaps by hand. It applies to the eight files of a finished game.

## The problem

A game's files are pulled the morning after it and again a day later. After that nothing asked for a file
again, and nothing noticed one that was missing:

- The morning check audited the last seven days and reported only what was wrong inside a saved file. A
  file the archive had no good copy of was never named. The Milwaukee at Miami rotation of November 18
  was missing for nearly two weeks before anyone saw it.
- Every file that stayed wrong needed a person: run the audit, look at the file, add a row to
  `database/seeds/ops.source_gaps.csv`, commit, deploy. The same few things go wrong every week, so the
  work would never end.
- A file listed as unavailable was never asked for again, though the NBA does repair some.

## The decision

The daily run deals with these files by itself, and tells Liam what it did.

1. **A file that is missing or incomplete is asked for again once a day.** The audit reads every finished
   game of the season, not a week of them. A file is open when the archive holds no good copy of it, or
   holds one the audit finds something wrong with, and the list has no row for it.
2. **After seven days of asking, the file is listed as a gap, automatically.** Seven different days on
   which the NBA answered is the test a person applied before adding a row. The row says what was found
   and on which days. The morning message says once that a file was listed.
3. **A file listed as unavailable is asked for again every 90 days.** If the NBA has it now, a row swish
   listed comes off the list, and a row a person listed is named in the morning message.
4. **The morning check covers the whole season and names what is missing.**

## What is worse than what

The order decides how much care each kind gets:

1. **A missing play-by-play or traditional box score** costs the game itself: without one there is no
   score to hold the other files against, and no possessions. No game lacks its traditional box score
   or its PlayByPlayV3 today. Two lack the live play-by-play, and PlayByPlayV3 holds the same plays.
2. **A missing or wrong rotation** costs who was on the court, which the lineup features need. The
   substitutions in the play-by-play say the same less exactly.
3. **Tracking, hustle and matchup box scores** feed fewer features, and a game without one is still a
   whole game. These are most of the gaps.
4. **A summary with no duration or a blank form** costs almost nothing: the live box score stands in.

The watch treats all of them alike. The order matters for what a person looks at first when the morning
message names more than one thing.

## Why the list has a second part, in the archive

The rows swish lists by itself are kept in `_listed_gaps.jsonl` at the top of the live archive, and not
in the seed file:

- The seed file is in the repository. The live copy is never edited by hand and never commits, so it
  can't add rows there.
- The list says what the archive's files are worth, so it belongs with them and is backed up with them.
- It can be rebuilt. A file's days of asking are counted from the copies in the archive, good or turned
  down, so nothing is remembered between runs but the list itself. If the list were lost, the next daily
  run would list the same files again.
- The file only grows. A line lists a file, and a later line takes it off, so it is also the record of
  what was listed when.

Where both parts name a file, the seed file's row holds, so a person can always overrule the watch.

## What keeps it from doing harm

- **Only live asks again and lists.** Dev reads live's list and changes nothing.
- **At most 40 files are asked for again in a day,** and 5 of the ones listed as unavailable. The NBA
  refuses a computer after about 600 requests in a short time, and a morning's own pulls come first.
- **Never many at once.** When more than 40 files are open, none is listed and the morning message says
  so. If the NBA renames a field, every file of every game would look hollow, and listing them all as
  gaps would be wrong.
- **A request that got no answer doesn't count** as a day of asking. A week with the NBA unreachable
  lists nothing.
- **A game that was never collected is not the watch's.** It is left to `swish collect games`, and the
  morning message names such games with the command that fetches them.
- **`hollow`, `partial` and `flawed` files are not asked for again once listed.** Their numbers are read
  as missing from then on. If the NBA is known to have repaired one, fetch it with `collect games` and
  the next daily run takes the row off.

## What a deploy does to the database's copy

`swish db seed` replaces `ops.source_gaps` with the seed file's rows, and a deploy seeds. The rows swish
listed are back in the table with the next daily run, or at once with `swish live collect gaps`. Nothing
reads the table yet. The parsers, when they are built, should run after the daily run in the morning
chain, as the design has them, so that they see the whole list.

## For the design doc

The Data collectors tab should say, under past games: that a file is asked for a third time and more
when it is missing or incomplete, that it is listed after seven days of asking, where the two parts of
the list are kept, and that the morning check reads the whole season.
