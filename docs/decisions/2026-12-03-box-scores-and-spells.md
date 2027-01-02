# Box scores and spells

Decided 2026-12-03, while building parser step R3: the box score parser, the rotation parser and the
officials builder. These are the choices the design left open or that the real files forced. The code
is in `swish.parsers`, and the command is `swish parse games`.

## A game is loaded whole, from the newest copy of each file

A finished game has up to seven files here: the traditional, tracking, hustle and matchup box scores,
the summary, the rotation, and the live box score that is fetched when the summary has a hole in it.
Each is pulled the morning after the game and again a day later.

The loader works by game, not by file. A game is due when any of its files is still to read. It is
then loaded from the newest good copy of every file it has, in one transaction: its rows in the five
game tables are deleted and written again, the two teams' lines and the game's own row are brought up
to date, and the attempt is logged. So the second pull replaces what the first gave, and a tracking box
score that arrives a week late is added to a game that is already there. Older copies are marked
skipped, with the file that replaced them. A copy that can't be read is marked failed, and the one
before it is used.

A game that isn't in `core.games` waits. Its files stay on the work list, and the first run after
`swish parse schedule` loads it.

## Two steps, and what each holds

The design walks a game through nine steps. This part of the parsers has the first two.

1. **Box scores.** The traditional box score must be there, be of the two teams the schedule has, and
   add up: each team's 14 counts must equal the sum of its players', each team needs five starters, and
   its players' minutes must make five players for a whole game. A game that fails keeps whatever it
   had. Nothing of it is written but the attempt, with status `failed`. *Changed 2027-01-02:* a player on
   both teams fails it too. One broke the write before, and with it the run.
2. **Rotation.** The spells must put exactly five players a side on the floor at every moment from the
   tip to the final horn, with no spell running backward and no player in two spells at once. A game
   that fails is loaded without spells, held at `rotation`.

A game that gets through both is held at `events`, the step that comes next, until the event parser is
built. Its `load_status` is `box_only`.

Everything else is a check that is written down and holds nothing: the summary's score and periods
against the box score, the final score against the schedule, the arena against the schedule's, the
matchup box score naming only players who played, each player's time on the floor against his box score
minutes, and the spells' points against the score. `ops.game_loads.checks` lists every check that ran,
and `swish parse games` names the games that failed one.

## What the files hold, measured

The readers were run over every game in the live archive, 6,916 games from 2021-22 to 2026-27:

- No file is unreadable, and no player has a status the parser doesn't know.
- Every traditional box score adds up, with five starters a side. Team minutes are off only in the two
  files the list of known gaps already has.
- Every game has a summary or a live box score, and none disagrees with the box score on the score or
  the number of periods.
- Of the 6,915 rotations, 6,889 put five a side on the floor at every moment. The 26 that don't are all
  on the list of known gaps as flawed.
- In those 6,889, every player's time on the floor is within one second of his box score minutes.
- 13 rotations have good times and credit the wrong points. 11 are on the list. Two are not: game
  0022100124, Brooklyn at Detroit in 2021-22, credits Detroit 89 of its 90 points, and game 0022600309,
  New Orleans at Portland in 2026-27, credits New Orleans 108 of its 109.

## Spells are seconds with a decimal

The design gives `in_seconds` and `out_seconds` as whole numbers. The file counts tenths of a second,
and a spell can start or end between two seconds, as at 707.7. Rounding could leave four or six players
on the floor for a second, which is what the five-a-side check exists to rule out. The two columns are
`DOUBLE`.

A spell that starts and ends at the same moment is left out. The NBA lists one when a player is sent on
and taken off at one stoppage, 150 to 250 times a season. With them in, a good rotation has six players
on the floor for no time at all.

## A spell's points are used only where they add up

The times and the points in a rotation file go wrong separately. Where a team's spells don't credit
exactly the points the box score has, or the list of known gaps calls the file flawed, the spells are
loaded with `points` and `point_diff` empty, for both teams. The two unlisted files above are caught
this way with no row in the list.

## Who was not in uniform

The traditional box score lists the players who dressed. Until 2026-27 the players who weren't in
uniform are only in the summary, as a list of names with no reason. From 2026-27 the box score lists
them itself, with a comment such as `Inactive - Injury/Illness`.

`core.player_games` has a row for every player on either list. The status is one of four, in
`ref.codes`:

| Status | What it means | How it is read |
| --- | --- | --- |
| `played` | Came on, even for a moment the clock didn't move in | Has minutes, or has a time of 0:00 and no comment |
| `dnp_coach` | Dressed and never came on | A comment starting `DNP`, or no comment and no time |
| `inactive` | Not in uniform | A comment starting `DND` or `Inactive`, or on the summary's inactive list |
| `not_with_team` | Away from the team | A comment starting `NWT` |

A comment that fits none of these is stored as it arrived and reported, as the design asks of any
unknown value. Across the archive the box scores have 147,889 played, 29,007 did not play, 3,534
inactive and 405 not with the team, and the summaries list 56,655 inactive players.

Where the summary and the live box score both list a player, the live box score's row is used, since
only it says why he was out.

**A player who didn't play has no numbers.** His seconds, his 14 counts and his plus-minus are empty,
not zero, so an average over his rows can't be dragged down by nights he sat.

## Following the list of known gaps

The parser reads `ops.source_gaps`, the database's copy of the list, and does what each kind says:

- **unavailable**: the file isn't read, whatever the archive holds of it.
- **hollow** or **partial**: the file is read, and none of its statistics is loaded. A tracking, hustle
  or matchup box score of these kinds gives no rows, so the statistics are missing and never zero.
- **flawed**: the part that is wrong is left out. For a tracking or hustle box score that is any
  statistic that is zero for every player, and in a tracking one also the shots, the rebound chances
  or the speed when the players have far less of it between them than in any whole game. For a rotation
  it is the points. For a summary nothing is left out: the live box score fills in what it lacks.

`ops.game_loads.gaps` keeps what the list said when the game was loaded. A game whose files are all
read is loaded again when the list says something else, so adding a row to the list, or the daily run
adding one by itself, corrects the tables on the next run.

The table holds the whole list only after a daily run. `swish db seed` leaves it with the seed file's
rows alone until the next one, so a `swish parse games` run in between loads the games the daily run
listed by itself as if they weren't listed, and the run after the next daily run puts them right.

**Found, and fixed on 2027-01-01 (after review).** About 30 tracking and hustle files had a statistic at
zero for every player that can't have been zero, and were not on the list. The audit checked a file's
totals for a few statistics only. It now holds what the players of both teams add up to against the
least any whole game has, for each part of the file that can be missing while the rest is there. The
7,100 games of 2021-22 to December 2026 gave the numbers, and the gap is wide:

| Part | Fewest in a whole game | Least the audit takes | What the files that fall short have |
| --- | --- | --- | --- |
| Contested shots | 38 | 30 | 0 to 4, and 13 and 28 in two games followed for part of the time |
| Uncontested shots | 54 | 45 | 0 to 2, and 28 and 38 in the same two |
| Shots defended at the rim | 19 | 12 | 0 or 1, and 6 and 8 in the same two |
| Rebound chances | 69 | 50 | none fall short yet |
| Speed, added up | 56 | 30 | none fall short yet |
| Deflections | 4 | 1 | 0, in one game |
| Points from screens | 2 | 1 | 0, in 18 games of this season |
| Box outs | 1 | 1 | 0, in two games |
| Rebounds by the team after a box out | 1 | 1 | 0, in the same 18 games and the same two |

The 18 hustle files of this season show how the NBA fills one in. The points from screens, the box outs
at each end and who won the rebound after them come later than the rest, and are zero for everyone until
then, beside ordinary counts of screens and box outs. Asking again can still bring them, and the watch
does that before it lists a file.

Other statistics are zero for everyone on ordinary nights, charges drawn in nearly half of all games, so
neither the audit nor the parser takes a zero in those for a fault. In a file that is listed they are
left out with the rest that is zero.

## What is and isn't stored of the tracking, hustle and matchup files

`core.player_game_stats` has a row for each statistic of each player who played: 15 from the tracking
box score and 15 from the hustle box score. Minutes, percentages, and the counts the traditional box
score already has are not stored. Statistic names are the file's field names in snake case, so a field
the NBA adds becomes a statistic with no change to the code.

The hustle box score leaves out some players who played, in 4,076 of the 6,916 games. Those players
have no hustle rows. A player with no hustle rows in a game that has hustle rows was charted with
nothing, which the feature builder can read as zero.

`core.player_matchups` has the seven counts the design names. The file's other fields go into `extra`,
only where they aren't zero, which keeps 1.3 million rows small.

## What the summary adds to a game and its teams

- `core.games` gains `attendance` and `duration_minutes`. A summary gives the duration as `2:21`, two
  hours and 21 minutes. Twenty summaries have none, and the live box score stands in.
- `core.team_games` gains `team_rebounds`, `team_turnovers` and `period_points`. The first two are the
  rebounds and turnovers charged to a team and to no player. The box score test in step R5 needs them
  to make the play-by-play add up to the box score.
- `periods` is worked out from the minutes the players add up to, so it needs no summary.

## The officials

`core.game_officials` keeps each official's name and number beside his ID, so `ref.officials` can be
made again from it alone, as a builder should be. Neither the summary nor the live box score says which
official was the crew chief, so `role` is empty.

`ref.officials.first_season` is the first season an official has a loaded game in. The archive starts
with 2021-22, so it is 2021 at the earliest, whenever his career began.

## The log of loads

`ops.game_loads` has a row for every attempt, and rows are never changed. It gains one column the
design doesn't have, `gaps`, described above. `corrections` is empty until the event parser applies the
corrections file.

## Left for later steps

- **ref.rosters** was to come with this step. It doesn't. `core.player_games` now holds every player a
  team listed on a night, which is one of the four records [past rosters](2026-12-01-past-rosters.md)
  are dated from. The other three are the roster pulls, the transaction log and the injury reports, and
  the last two need the name matching of step R7. The roster builder comes with that step.
- **Actual lineups** from the pregame lineups file come with step R7.
- **Several games at once.** Games are read one after another, about 17 a second in a trial on 400
  copies of a real game, so a full reparse of six seasons takes minutes. Step R9 left them out, and
  the rebuild measured on 5 December 2026 loaded all 6,927 games in 13 minutes, so they stay out.
- **The morning chain** runs the parsers since step R9: see
  [the daily parse and the rebuild](2026-12-03-the-daily-parse-and-the-rebuild.md).
