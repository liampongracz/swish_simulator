# Matching names to players

Decided 2026-12-03, while building the fourth part of parser step R7: name matching. The code is in
`swish.parsers`: `names.py` says when a name fits a player, and `builders/player_names.py` gives each
row of `pregame.injury_reports` and each price in `market.odds` its player and writes `ref.id_map`.
The lines a person adds are in `database/seeds/ref.player_names.csv`.

## The problem

The injury report prints a player as `VanVleet, Fred` and the books as `Fred VanVleet`. Neither gives
an ID. Every table keys on the NBA's ID, so each name has to be tied to a player, and a wrong tie is
worse than none: it would put one player's injury or prices on another.

## What was measured

Everything below was read on the laptop from the archive, and nothing was written there. The players a
name could mean were taken from the box scores of six seasons, which list a team's inactive players
too: 1,139 players.

- **No two players share a name within a season**, with suffixes such as Jr. set aside, from 2021-22
  to 2026-27.
- **The prop odds name a player 71,437 times**, counting a name once for each game it is priced in:
  1,013 different names over three bought seasons and the days collected live.
  - 67,184 (94.0 percent) are the player's name in the NBA's player index, with the suffix set aside.
    Forty of them carry a note in brackets as well, from 12 names such as `Jalen (2001) Johnson` and
    `Daniel Theis (IND)`.
  - 3,042 are a first name cut short, as `G Antetokounmpo`, `K. Durant` or `Mil. Bridges`, with one
    player in the game who fits: 245 names. They are all from 2023-24, nearly all from BetMGM and
    ESPN BET, on about 35,000 prices of 53.8 million.
  - 1,095 are a nickname, a given name or a misspelling, from 25 names: `Nicolas Claxton` for Nic
    Claxton in 222 games, `Carlton Carrington` for Bub Carrington in 163, `Ron Holland`, `Herb Jones`,
    `Moe Wagner`, `Bojan Bogdanovich`, `Jaden Ivy`.
  - 78 are a first name cut short that two players in the game fit: `J. Green` in 44 Houston games,
    with Jalen Green and Jeff Green, `J. Williams` in 18 Oklahoma City games, with Jalen Williams and
    Jaylin Williams, and 16 others such as `T. Young`.
  - 38 are a player listed in a game his team wasn't in. All but one fall in four games of 2023-24,
    where a book put the players of another game under the wrong one: Phoenix and Minnesota players
    under Milwaukee at Toronto, for one.
- **The injury reports name a player under a team 3,559 times**, counting a name once for each team
  and season, over all 27,122 reports in the archive: 1,070 different names.
  - 3,506 are the player's name in the index, found among the players his team listed that season.
  - 23 are found only among everyone listed in that season or the one before. Each is a player the
    report names under a team that never listed him in a game that season.
  - 28 need a line, from 25 names: `Martin Jr., Kenyon` for KJ Martin, `Yang, Hansen` for the player
    the index calls Yang Hansen, `Sarr, Alexandre`, `Cenac Jr., Christopher`, `Williams, Jeenathan`
    for Nate Williams, `Jones, David` for David Jones Garcia, and 16 players who are in a box score
    and not in the player index at all.
  - 2 are players who were never in a box score: Azuolas Tubelis and Taevion Kinsey.
- **19 players in the box scores are not in the NBA's player index**: two-way and training-camp players
  such as Justin Tillman, Charles Bediako and Otega Oweh. `ref.players` has no row for them, so they
  have no name to match.

## The rules

**A name is looked for only among the players it could mean.**

| Where the name is | Who it could mean |
| --- | --- |
| On an injury report, under a team | The players that team has listed in that season, in its box scores and its lineups. Failing that, those who came to the team that season. Failing that, everyone any team listed in that season or the one before, and then everyone who came to any team |
| In the prop odds of a game | The players the game's two teams have listed in that season. Failing that, those who came to either |

*Changed 2027-01-02.* A player came to a team when a roster fetched live has him or the transaction log
has his signing, trade or claim. Those were not looked at before, so a traded player's afternoon prices
of his first night had no player, and on opening night neither did anyone outside the expected fives.
They come after the players a game has listed and are looked at only when none of those fits, so a name
that was matched before is matched to the same player now.

**It is matched when exactly one of them fits**, by the first of these that fits anyone:

1. A line of the seed file gives him that name.
2. It is his name in `ref.players`, with case, accents and punctuation removed.
3. It is his name with a suffix such as Jr., Sr., II, III or IV set aside.
4. The first name is cut short, one letter or a few that end in a period, the first name he has starts
   with it, and the rest of the name is his.

A note in brackets is set aside before any of them. When two players fit, the name is matched to
neither.

So a match never depends on a name alone. `T. Young` is Trae Young in one game and Thaddeus Young in
another, and a player a book lists in the wrong game gets no player there.

**The design said a near match is never used, and that holds.** Rule 4 is the one addition to the
design, which had only the cleaned name. It was added because the alternative was 245 lines in the
seed file for names no book has printed since 2024. It needs the same things an exact match does:
one player, in that game, and no other who fits. Matches made by it have their own code in
`ref.id_map`, `shortened`, so they can be found and left out.

**A name that finds a player nowhere waits for review.** It is a row in `ref.id_map` with no player.
The nearest player is shown beside it and never used: the one with the same last name who was on the
team, or in the game, every time the name was printed, and with the same first letter if two have
the last name. A person settles it with a line in `database/seeds/ref.player_names.csv`: the name, the
player's ID, and the source or `all`. The line still counts only where that player is among those the
name could mean.

## Where the build departs from the design

- **The player on each row is the match, and `ref.id_map` is the record of it.** The design keys
  `ref.id_map` on the source and the name. A name can mean two players, each in his own game, so the
  table can't say which player a row means. The builder writes `player_id` on every row of
  `pregame.injury_reports` and `market.odds`, and `ref.id_map` has one row per name: the player when
  the name meant one everywhere, `shared` when it meant two (`T. Young` and `T. Mann` so far), and
  nothing while it waits.
- **Shared names need no line.** The design told two players with one name apart by team in the seed
  file. Looking only among the players of the team or the game does that already.
- **`ref.id_map` holds players only.** Teams are matched through `ref.team_names`, games by date and
  teams, and officials by name, and none of them needs a row in it.
- **The lists of a team's players come from its games.** The design matches within "that team's
  roster on that date", from `ref.rosters`. That table is its own later step, since it also needs the
  transaction log and the times each move could first be known. Until then a team's players are
  everyone it listed in the season. The cost: a player's first prop prices with a new team have no
  player until a lineup or a box score lists him there, which is at the latest the next morning, and
  the rows already loaded get him then. *Changed 2027-01-02:* the transaction log and the rosters
  fetched live are read as well, which closes that gap. They are read directly and not from
  `ref.rosters`, because the rosters builder reads the players these names were matched to.
- **Names are matched after the load, by a builder.** A name matched later, by a new box score or a
  new line, has to reach the rows loaded before, so every name is looked at again on each run. On a
  made-up database with 54 million prices that took 13 seconds the first time and under 3 afterwards.
  In live it took a median of 5 seconds and up to 45, with the database held, after each file the react
  lane loaded. Since 2027-01-02 a parser has only the names of the games it loaded matched, every name is
  matched once a morning, and both read a copy of the database and hold the database itself only to write
  what differs. On a made-up database with 33 million prices a game's new props hold it for 0.01 seconds.

## The seed file

`ref.player_names.csv` starts with 50 lines, each checked against the archive: the player on the
line was on the team, or in the game, every time the name was printed.

- 25 nicknames, given names and other spellings the NBA doesn't use, for every source.
- 6 misspellings from the books, for The Odds API only.
- 19 names of players who are in a box score and whom the player index doesn't list.

With them, every name in the archive finds its player but four: the two on the injury reports who
never played, and `J. Green` and `J. Williams`.

## Still open

- **`ref.players` should have a row for every player in a box score.** The 19 it lacks are matched
  through the seed file for now. The reference parser could take them from the box scores. *Changed
  2027-01-02:* a player it lacks now goes by the first of his lines in the seed file, so a name near his
  shows him as the nearest player, which it couldn't before. `swish parse names` says when a game lists
  a player who has neither a row nor a line. The gap doesn't grow: since December each team's roster is
  fetched every morning, and a player on one gets a row that day.
- **Four names wait for review and will stay there**: two players on the injury reports who never
  appeared in a game, and two names in the props that two players fit.
- **The real loader has not run on the laptop.** The figures above come from the matcher run over
  every stored name there, with the players taken from the box scores. `swish parse names` will say
  the same once the tables are loaded, or show what differs.
- **Rosters over time** (`ref.rosters`, with the transaction log) is not built. Name matching will read
  it once it is. *Changed 2027-01-02:* it is built, and name matching reads the two tables under it, as
  said above.
