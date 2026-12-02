# Past rosters

Decided 2026-12-01, in the design inspection before the parsers are built. It applies to the parser that
builds `ref.rosters`, the name matching of injury reports, the feature builder's roster at a cutoff, the
leak tests and the backtest harness. Nothing is built for it yet.

## The problem

Live, the 30 rosters are pulled every morning, and a signing or a trade is dated by the first pull that
shows it. For past seasons the NBA serves only the roster a team had when the season ended, so the design
built past rosters from who appears in each team's box scores.

A box score is written after the game. A roster read from tonight's box score knows who was on the team
at the tip, and a run at 10:00 AM does not: it would project a player who was signed that afternoon, and
would already have dropped one who was traded at 2:00 PM. The backtest would then know of a trade
before the odds it is priced against do.

The table had a second gap. A spell had one known-at time and two events, its start and its end, so a
query could not ask when a player's leaving became known.

## The decision

1. **A run sees the roster as it was known at its cutoff.** The players a run projects come from
   `ref.rosters` at the cutoff, never from the box score of the game being projected.
2. **Each start and each end of a spell carries the time it could first have been known.** A player is on
   a team at a cutoff when the spell's `known_at` is at or before it and its `end_known_at` is empty or
   after it. The start and end dates say when he was on the team. They serve history and name matching.
3. **That time is the earliest record of the change:**
   - a roster pull that shows it, by its fetch time;
   - an injury report that names the player under his new team, by the time printed on it;
   - a box score list that shows it, his new team's or his old one's, 20 minutes before that game's tip.
     That is when inactive players are posted, and it is the time the design already gives a past game's
     starters;
   - the NBA's transaction log, which gives the move a date and no time of day, at 6:00 AM ET the next
     day, the hour of the morning roster pull. Live, it is the first pull of the log that shows the move.
   A 10-day contract ends when its ten days are up, which is known from the signing, unless the log or
   a list shows otherwise.
4. **So a pre-tip run reads the game's own list and the earlier runs don't.** The pre-tip cutoff is 15
   minutes before the tip, after the inactive list is out, as it is live.
5. **What a run does with a change it couldn't see.** A player who joined after the cutoff has no
   projection from that run. A player who had left by the game is projected, and the projection is scored
   against the nothing he played. He is not a training row for the availability model, because no report
   foretells a trade or a release.
6. **A scorecard segment:** a team's first game after its roster changed.
7. **Names.** An injury report can name a new player before any roster shows him. A name not found on the
   team's roster is matched to the one player with that name on any roster or in any box score of that
   season or the one before. Matching a name is not knowledge of the future, so it may use the dates.
8. **The leak tests cover the players a run projects.** A player whose arrival was known a second after
   the cutoff is not projected, and one whose leaving was known a second after it still is.

## The evidence

The summary box score (BoxScoreSummaryV3) of every regular season game of 2021-22 to 2025-26 in the
archive, 12,294 team-games, each compared with the same team's game before it.

- **The list is the roster.** It names the players who dressed and the inactive ones: 16.6 to 17.6 names
  a team by season. A team may carry 15 players and two or three more on two-way contracts. A player
  missing from one list and back in a later one is rare, 8 to 37 a season.
- **How often it changes.** A team's list differed from the one before it in 5.9 to 7.6 percent of
  team-games, and in 11.5 percent in 2021-22, the season of the hardship signings.
- **Arrivals.** 141 to 268 players a season were on a list for the first time after their team's first
  game. 41 to 138 of them played that night, and 25 to 81 played 10 minutes or more.
- **Departures.** 128 to 258 players a season were on a list and never on that team's again. 34 to 48 of
  them had averaged 10 minutes or more over the team's last ten games.
- **What it touches.** A player of 10 minutes or more arrived or left in 41 to 78 team-games a season,
  1.7 to 3.2 percent.

| Season | Team-games | List changed | Arrivals | Played that night | Departures | Had averaged 10 minutes |
| :-- | --: | --: | --: | --: | --: | --: |
| 2021-22 | 2,460 | 282 | 268 | 138 | 258 | 45 |
| 2022-23 | 2,460 | 145 | 141 | 41 | 128 | 34 |
| 2023-24 | 2,460 | 175 | 169 | 52 | 157 | 48 |
| 2024-25 | 2,460 | 169 | 170 | 49 | 156 | 38 |
| 2025-26 | 2,454 | 187 | 179 | 65 | 166 | 45 |

The archive lacks the summary of three games of 2025-26.

## What the inspection's own fix got wrong

The inspection proposed "the team's previous box score plus anyone named on its injury reports before
the cutoff". Injury reports name only players with a status, so a healthy new player is on none. Three
players joined a team in the days the live archive holds both reports and box scores, November 22 to
28, 2026:

- G. Vincent, Sacramento, and L. Lovering, Memphis, were on no report before their first game. Lovering
  played 20 minutes in his.
- K. Porter Jr., Orlando, was injured, and was on every report from 4:00 PM the day before.

That rule would also have kept every traded player on his old team for one game too many at every
cutoff. The rule above keeps him only until the first record that he left, and the pre-tip run always
has the night's list.

## The transaction log

The NBA publishes a log of signings, waivers and trades, the file behind nba.com/players/transactions.
The collectors thread probed it on 2026-12-01: one file of 10,156 moves from July 2015 on, each with a
type, a date with no time of day, a team and a player. A trade has a row for each player received, with
the sending team beside it.

Set against the box score lists of the same five seasons:

- **Arrivals.** 923 of the 927 have an entry. The other 4 played no minutes that night.
- **Departures.** 641 of the 865 have a waiver or a trade. Of the other 224, 204 were 10-day contracts
  that ran out, which the signing dates: 187 of them had run their ten days before the team's next game.
- **The day.** 351 arrivals, 38 percent, are dated on the day of the player's first game with the team,
  and 378 the day before. 165 departures are dated on the day of the first game without the player.
- **What is left.** The log has no time of day, so a move counts as known from 6:00 AM ET the next day.
  The roster at the morning and afternoon cutoffs is then wrong about a player of 10 minutes or more in
  0.3 to 1.1 percent of team-games by season, against 1.7 to 3.2 percent from the lists alone.

So the log is the main record for past seasons, the 10-day rule fills most of what it lacks, and the box
score lists catch the rest and give the pre-tip run the night's roster.

## Not settled: moves made on a game day

Whether a move dated on a game day was public by 5:00 PM can't be read from the log. Counting it from
the next morning is knowing too little, which a backtest can afford. Once the collectors pull the log
live, the times at which it changes will show how soon a move appears, and whether the afternoon run of
a past game can be given that day's moves.

## What it replaces in the design

- Parsers tab, rosters over time: past rosters come from the box score lists, and each change is dated
  by its earliest record.
- Parsers tab, known gaps: the count of changes, what the transaction log dates, and what it leaves.
- Parsers tab, matching names: the fallback for a player a report names before a roster shows him.
- Schema, `ref.rosters`: `known_at` is for the start of a spell, and a new column `end_known_at` is for
  its end. The rule for the roster at a cutoff is written there.
- Minutes and rotation tab, part 1: the roster is the one known at the cutoff, and what happens to a
  player who left or joined after it.
- Features tab, leak tests: the players a run projects are an input too.
- Backtest and scoring tab: past rosters beside past referees and starters, and the new segment.

## Left for the collectors

- The transaction log as a collected file: once for the past, and live every morning and afternoon.
  Its last-modified time does not say when a move appeared. On the first live day, 2026-12-01, the 6:00
  AM copy had a last-modified time nine hours later than the copy fetched the evening before, with the
  same 10,156 rows and the same size, so the NBA rewrites the file without changing it. The record of a
  move is the first pull whose content shows it.
- Live, rosters are pulled at 6:00 AM only, so a trade made at 2:00 PM would be unknown to the 5:00 PM
  run. Liam chose on 2026-12-01 to pull the log at 6:00 AM every day and again at 4:30 PM ET on game
  days, which the collectors thread built.
