# The injury reports

Decided 2026-12-03, while building parser step R6: the injury report parser. These are the choices the
design left open or that the real files forced. The code is in `swish.parsers`:
`sources/injury_reports.py` reads a PDF, `reasons.py` sorts a reason into a category, and
`load_injuries.py` writes the rows.

## The result, measured

Every injury report in the archive on 2026-12-03 was read by the finished reader, on the laptop.

| Season | Reports | Read | Rows |
| --- | --- | --- | --- |
| 2021-22 | 3,495 | 3,495 | 278,628 |
| 2022-23 | 3,478 | 3,478 | 257,198 |
| 2023-24 | 3,399 | 3,399 | 282,485 |
| 2024-25 | 3,494 | 3,494 | 301,668 |
| 2025-26 | 10,348 | 10,348 | 855,348 |
| 2026-27, to December 2 | 2,903 | 2,903 | 267,370 |
| All | 27,117 | 27,117 | 2,242,697 |

**Every report was read, and none failed.** 2025-26 has three times the reports because the NBA went
from one an hour to one every 15 minutes on 22 December 2025.

Of the 2.24 million rows, 1.49 million are out, 251,000 questionable, 158,000 available, 79,000
probable and 44,000 doubtful, and 222,000 are for a team that hadn't filed yet. No report has a status
other than those five.

**Three saved reports are reproduced exactly.** One from each layout is in `tests/fixtures/raw/nba_injury`
with the rows a person reads off the PDF, each checked by eye against the page: 17 April 2022 (25 rows,
six teams not yet filed, a wrapped reason), 10 May 2024 (19 rows) and 7 May 2026 (16 rows, one cut in
two by a page break).

**Reading one report takes 0.17 seconds on average**, 0.18 at the middle, 0.33 for the slowest one in
twenty and 0.55 for the slowest of all, on one core of the laptop's sandbox. The whole archive is 76
minutes of reading on one core. The loader reads with four processes at once, so a first load should
take about 20 minutes, and a day's reports a few seconds. The first load against the database is
still to be run: the laptop's sandbox has no DuckDB, so what was measured there is the reading, and
matching games was measured against the schedule files.

## What a report looks like

A report is a table of seven columns: game date, game time, matchup, team, player name, current
status and reason. The date, the time, the matchup and the team are printed once and hold for the
rows below. A long reason wraps, and the player's name and status are then printed level with the
middle of it. A team that hasn't filed has one row that says NOT YET SUBMITTED. A team with nobody to
list isn't in the report at all.

The NBA has made the report with two programs, and they lay it out differently:

| | Until 2 May 2023 | From 2 May 2023 |
| --- | --- | --- |
| Program named in the file | iTextSharp | GemBox.Document |
| Reports | 6,411 | 20,706 |
| Header row | On every page | On the first page only |
| Spaces between words | Characters | In later files only gaps, with no space characters at all |
| A row at the bottom of a page | Kept whole | Often cut in two: 12,531 rows in all |

Both changed over on the same day, 2 May 2023, between two reports.

## How a report is read

- **Columns come from the header row**, as the design says, and never from fixed positions. A page
  with no header uses the first page's.
- **Rows come from the table's ruled lines**, not from the lines of text. A wrapped reason is two or
  three lines of text and one row, and only the ruled lines say where it ends.
- **Words come from the gaps between letters.** The later files have no space characters, so a gap of
  more than a point is a space.
- **A row cut by a page break is put back together.** The next page then starts with a row that has
  only the rest of a reason.
- **The layout is known from the file itself**, by the program it names. One reader handles both,
  since the same rules read both.
- **A report is read whole or not at all.** A header that isn't the seven columns, a status the
  reader doesn't know, text outside the table, a row with no team above it, a page of another report:
  each fails the file with a message that says what and where.

## Tying a row to a game and a team

- **The game** is found by the Eastern date and the two teams the report prints.
- **A game that isn't on the schedule has its rows left out.** 745 reports list one of 28 such games:
  23 that the NBA postponed after the report came out, half of them in December 2021, and five games
  of the All-Star weekends of 2022 to 2024, which the report prints as UNK@UNK. The file's note in
  the manifest says which game and how many rows.
- **A game that may still come is waited for.** If the game left out is today's or later, the
  schedule may only be behind, as when a playoff series is set late. The report's other rows are
  loaded, the file stays on the work list, and it is read again on each run until the game is there
  or its day has passed. Since 2026-12-29 it is waited for two days at most:
  [files that wait for the schedule](2026-12-29-files-that-wait-for-the-schedule.md).
- **The team** must be one of the game's two. A team name or code with no line in the seed file fails
  the file, as does a team printed under a game it isn't in. Neither happened in any report.
- **The player** is kept by his printed name. Matching names to players is step R7, and `player_id`
  is empty until then.
- **Two files of one report.** A report is known by the time printed on it. Where two files hold the
  same report, the one fetched last is loaded and the other is skipped. Three reports have two files.
- **The time printed on the report is its `report_at`.** The hourly files are named for the hour and
  print the half hour, so the file named 5 PM is the report of 5:30 PM.

## The reason's category

The printed reason is kept as it is. Its category comes from keywords in the seed file
`ref.reason_keywords`, which `swish db seed` loads. A keyword fits whole words only, and where several
fit, the first in the file's order wins. A reason labeled Injury/Illness is searched after its label
and is an injury when nothing else fits.

Every label the six seasons print has a keyword:

| Label | Rows | Category |
| --- | --- | --- |
| Injury/Illness | 1,383,491 | injury, illness or rest, by what follows |
| G League | 511,489 | g_league |
| Health and Safety Protocols | 28,326 | illness |
| Not With Team | 26,226 | other |
| Personal Reasons | 14,930 | personal |
| Return to Competition Reconditioning | 10,244 | injury |
| Rest | 10,154 | rest |
| League Suspension, Team Suspension | 8,632 | suspension |
| Trade Pending | 5,235 | other |
| Concussion Protocol | 4,393 | injury |
| Ineligible To Play | 1,461 | other |
| Coach's Decision | 1,339 | other |
| A dash and nothing else | 15,233 | none |

Three of these are judgment calls, and each is one line in the seed file:

- **Injury management is rest.** "Injury/Illness - Left Knee; Injury Management" is how a team now
  lists a player it is resting, since the league stopped teams from resting healthy players. More
  than 60,000 rows say injury management or injury maintenance.
- **Return to Competition Reconditioning is an injury.** The player is building back up after an
  absence, whatever caused it.
- **A seventh category, `other`.** The design has six. Not With Team, Trade Pending, Ineligible To
  Play and Coach's Decision fit none of them.

A reason that no keyword fits has no category, and the command lists it with the line to add.

## Where this departs from the design

- **Rows of a game that isn't on the schedule are left out, and the file still loads.** The design
  failed the whole file when a team wasn't on that day's schedule. About 3 reports in 100 list a
  postponed game or an All-Star game, and failing those would lose every other row in them.
- **One reader for both layouts, chosen by the file and not by its date.** The design had a reader
  for each layout, chosen by layout dates kept in the settings. The file says which program made it,
  which can't be out of date, so there are no layout dates in `config/parsers.toml`. A third program
  fails the file by name.
- **The game time isn't stored.** The report prints it with no morning or evening, and `core.games`
  has the tip.
- **A seventh reason category**, `other`, as above.
- **Rows from ruled lines.** The design rebuilt rows from the positions of words. The ruled lines are
  what say where a wrapped row ends.

## Left for later steps

- **Matching names to players**, step R7.
- **What changed between two reports.** The design has the parser hand the games whose rows changed
  to the scheduler. Step R9 built the timed parse and the alert when a file fails. The list of
  changed games waits for the scheduler's step that asks for projection runs: see
  [the daily parse and the rebuild](2026-12-03-the-daily-parse-and-the-rebuild.md).
- **The first full load**, on the laptop, once this is merged: `swish parse injuries`.
