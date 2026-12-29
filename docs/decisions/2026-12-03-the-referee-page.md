# The referee page

Decided 2026-12-03, while building the first part of parser step R7: the referee parser. The code is
in `swish.parsers`: `sources/referees.py` reads a page, `load_referees.py` writes its rows, and
`builders/referee_assignments.py` matches officials and fills in the games no page lists.

## What was measured

Every saved copy of the NBA's referee assignments page in the archive on 2026-12-03 was read on the
laptop: 74 copies from ten game days, 19 November to 2 December 2026.

- **All 74 were read.** Nine are from before the day's crews were posted and have no rows. The other
  65 list 531 crews between them, three officials each.
- **Every game was found** on the schedule by the page's day and its two team names.
- **Every official was matched**: all 1,593 entries are officials who have worked a game in the
  archive.
- **Every crew is the crew that worked the game.** All 531 equal the officials in the game's box
  score, by name.
- **No crew changed during a day.** The collector saves the page whenever it changes, and each change
  after the crews were first posted was in the G League's table or elsewhere on the page.

## Choices

- **Only the NBA's section is read**, as the design says. The page has a section for each league,
  each with a heading, the day and a table. The reader finds the one headed "NBA Referee Assignments"
  and reads the table under it.
- **Every saved version is loaded.** Each records what was known when it was fetched, and `known_at`
  is the fetch time.
- **An official is matched by name, and by number only to tell two of one name apart.** The design
  matched by name and number. Ten of the 86 officials of the last two seasons changed number between
  them, and `ref.officials` keeps the number from an official's newest game, so a strict match on both
  would lose an official at the start of each season.
- **An official with no match keeps his name.** A page can name a first-year official before he has
  worked a game. His rows wait, and take his ID once a loaded game has an official of that name.
- **A fourth role, `alternate`.** The page has a column for it. It is empty in every saved copy, and
  the NBA uses it in the playoffs.
- **A game no saved page lists gets its crew from the box score.** The design did this for the
  seasons before the archive. The same rule covers any game day the collector missed. The rows are
  marked `is_backfill`, have no role, since the box score gives none, and are known from 9:00 AM
  Eastern on the day of the game. The builder makes them again on every run, so a game stops being
  backfilled once a page that lists it is loaded.
- **A game that isn't on the schedule** has its rows left out and noted on the file. If the page is
  today's, the file stays on the work list and is read again on the next run, as with an injury
  report. Since 2026-12-29 for two days at most:
  [files that wait for the schedule](2026-12-29-files-that-wait-for-the-schedule.md).

## The table

`pregame.referee_assignments` has the design's columns and four more: the official's name as
written, his number, `is_backfill`, and the usual four that say where a row came from. Its key is the
game, the name and `known_at`, since an official with no match has no ID to key on.

## Left for later

- **`ref.id_map`**, with the names waiting for review, comes with name matching later in step R7.
