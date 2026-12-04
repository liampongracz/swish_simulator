# The schedule and the players

Decided 2026-12-03, while building parser step R2: the seed loaders, the schedule and reference
parsers, and team matching. These are the choices the design left open or that the real files forced.
The code is in `swish.parsers`.

## Which listed games become games

A season's schedule file lists about 1,400 games. `core.games` takes the preseason, the regular
season, the Cup final, the play-in and the playoffs. Three kinds are left out and counted on every run:

- **All-Star games.** No model is fitted on them or prices them.
- **Games against a team from outside the NBA**, as in the preseason. A game needs two NBA teams.
- **Games whose teams aren't set yet**, such as the Cup's knockout games before the groups end. They
  are loaded by the first schedule that names both teams.

Over the six seasons from 2021-22 the files list 8,279 games and 8,226 are loaded: 1,230 regular
season games in each finished season, and 1,226 so far listed with both teams in 2026-27.

## The Cup final is its own season type

The design gives `season_type` four values. The Cup final is a fifth, `cup_final`. The NBA gives it a
game ID of its own kind, it is played at a neutral site, and it counts in no team's record or player's
statistics, so it is not a regular season game and must not be fitted or scored as one. The other Cup
games are regular season games with `is_cup` set. `ref.codes` lists the five values.

A kind of game the parser has not seen before is stored under the digit the NBA gives it and reported,
as the design asks of any unknown value. The same goes for a game status: the schedule's 1, 2 and 3 are
`scheduled`, `in_progress` and `final`, a postponed game is `postponed`, and anything else is kept as
it arrived. `in_progress` is a value the design didn't list. A schedule fetched during a game has it.

## One building, several names

The schedule names an arena and gives no ID for it. The box score summary does give one, and the NBA
gives a renamed arena a new ID, so the ID can't be the building either. Over six seasons the schedule
uses 50 arena names, apart from the preseason's one-off sites, for the 39 buildings in `ref.venues`.

So there are two seed files. `ref.venues` has one row for each building, keyed by the NBA's arena ID
for its newest name, with where it is, how high and in which time zone. `ref.venue_names` has one row
for each name the NBA has used for it, with the arena ID that name had. The schedule parser matches on
the name and the city. The box score parser will match on the arena ID.

- **No match:** the game's `venue_id` is left empty, the arena's name stays in `extra`, and the run
  reports the arena. Nothing is guessed.
- **The preseason's one-off sites** (Abu Dhabi, Honolulu, Seattle and 23 more) are not in the
  seed file. Their games have no venue, and are counted on each run and not reported one by one. The
  cost is that a team's first game after one has no travel distance.
- **Where the numbers came from:** the latitude, longitude, elevation and time zone of each building
  were entered by hand, to the accuracy of the building. They are good for travel distance and altitude.
  They have not been checked against a survey.

## A neutral site

The schedule's own flag is filled in only from 2024-25. So a game is at a neutral site when the flag
says so, when it is the Cup final, or when it is not played in the arena where the home team plays
most of its regular season home games that season. That last rule finds the games in Mexico City,
Paris, London and Berlin, the Cup semifinals in Las Vegas, and the Spurs' two home games a season in
Austin, in every season. It also follows a team that moves, as the Clippers did in 2024.

## A newer schedule replaces an older one

Every morning's schedule file lists the whole season. For each season the newest file still to read
is loaded and the older ones are skipped. A row is never taken back to an older schedule than the one
it came from, which is what `schedule_known_at` records. The schedule never touches `periods` or
`load_status`, which the game parsers write. A game the schedule no longer lists is removed while
nothing is loaded for it, as with a playoff game that was not needed, and is kept and reported once it
has a box score.

## Rest, travel and time zone

The schedule context builder fills four columns of `core.team_games` from the team's game before, in
the same season. That game is the team's last of any kind, preseason included, that wasn't postponed.

- `rest_days` is the number of days between the two Eastern dates, so it is 1 on the second night of a
  back-to-back, which is when `is_back_to_back` is true.
- `travel_miles` is the straight-line distance between the two arenas.
- `tz_shift_hours` is the difference between the two arenas' clocks at this game's tip. East is
  positive. Taking both clocks at one moment keeps the change to and from daylight time out of it.

A team's first game of a season has none of the four. Every row is worked out again on each run, which
takes a moment, so the builder has no version of its own.

## How ref.players is put together

Six kinds of file say something about a player, and they disagree. The rule is:

1. **The player index decides** the name, height, weight, position and first season of every player it
   lists. It is the NBA's own list of everyone, refreshed weekly.
2. **The draft history decides** the draft year, round and overall pick, since it has every pick with
   its number. The index's draft columns are used for a player the history lacks. A player drafted
   twice has the later draft. A pick from before the NBA numbered them overall has a year and no number.
3. **The combines decide** the wingspan. A player measured at two has the later one.
4. **A roster or a player's details** give the birth date, which no league list has. For a player who
   signed after the last index they give the rest too, until an index lists him.

The first three are read whole on every run, and the rosters are taken in the order they were fetched.
That makes the table the same whether the files are read a few each morning or all at once in a
rebuild, which a test holds it to.

**Until the reference backfill has run, most players have no birth date.** The archive has rosters
only for 2026-27, so only players on a roster since December 1, 2026 have one.
`swish collect backfill reference` fetches the rest.

## ref.player_seasons holds completed seasons only

The design calls the table one row per player per completed regular season. A totals file is loaded
only if it was fetched on or after July 1 of the year its season ends in. Totals fetched during a
season are skipped. The table is empty until the reference backfill has run.

## Which parser read a file

`ops.source_files` gains three columns: `parser`, `parser_version` and `parsed_at`. A file is due for
its parser while it is pending, and again once the parser's version in `config/parsers.toml` is higher
than the version that last read it. That is how raising a version reparses, as the design asks. A file
a collector's check turned down has no parser and is never due.

## Left for later steps

- **ref.rosters and ref.officials** need the box scores, which list every player a team had on a night
  and the officials. `ref.officials` came with step R3. `ref.rosters` waits for the name matching of
  step R7: see [box scores and spells](2026-12-03-box-scores-and-spells.md).
- **ref.id_map** comes with the odds and injury report parsers, in step R7.
- **Team names on the injury report and the referee page** are checked when those parsers are built.
  The seed file already holds every name the schedule, the lineups file and The Odds API use.
- **The morning chain** runs the parsers since step R9: see
  [the daily parse and the rebuild](2026-12-03-the-daily-parse-and-the-rebuild.md).
