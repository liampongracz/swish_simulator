# The events and the later fixes

Decided 2026-12-03, while building parser step R4: the event parser. These are the choices the design
left open or that the real files forced. The code is in `swish.parsers`, in `sources/events.py`,
`sources/stats_events.py` and `event_fixes.py`, and `swish parse games` runs it.

The step passes when, for one season, the running score follows the actions and each player's counts
from the events equal the box score. It was measured on every season in the archive.

## The finding: the live play-by-play is never corrected, and the box score is

The design takes the live play-by-play as the event source and expects it to add up to the box score
in at least 99 percent of games. It doesn't. Counted from the live feed alone, every player's 14 counts
equal his box score line in this many games:

| Season | Games | Equal, live feed alone | Equal, with the later fixes |
| --- | ---: | ---: | ---: |
| 2021-22 | 1,323 | 998 | 1,321 |
| 2022-23 | 1,320 | 1,213 | 1,319 |
| 2023-24 | 1,319 | 1,227 | 1,316 |
| 2024-25 | 1,321 | 1,273 | 1,321 |
| 2025-26 | 1,322 | 1,240 | 1,322 |
| 2026-27, to 1 December | 311 | 276 | 307 |
| All | 6,916 | 6,227 | 6,906 |

The live feed is what the scorers typed during the game, and it stays that way. After a game the NBA
reviews it and changes the box score: a steal goes to another player, a rebound goes from a player to
his team or to the other team, a three-point miss is ruled a two, a tip and its rebound are taken out.
In 2021-22 that happened in one game in four.

The NBA's second play-by-play, PlayByPlayV3 from stats.nba.com, is kept with the box score and has
those changes. It gives each action the number the live feed gives it. The collectors already fetch it
for every game, as a cross-check.

**So the second play-by-play is used for more than the design gave it.** The design reads it "only to
compare scoring plays with the live feed" and leaves a full parser of it out. It is now read whole, and
its changes are put on the live feed's actions. The live feed is still the event source: it alone has
the order of play, the real time of each action, who drew a foul, the official who called it and the
tags. The second file only says where the box score was changed afterward.

The design's corrections file, kept by hand, stays for what is left: six games in six seasons, below.
Without the second file it would have needed a line for some 1,300 changes in 696 games.

## What a fix is

`event_fixes.apply_fixes` lays a game's two files side by side by action number and changes the live
feed's action where the second file differs on something a box score counts. Every change is listed
with the action's number, the kind of fix, what was there and what is there now, and the list is
written in `ops.game_loads.corrections`.

| Kind | What changes | Fixes in six seasons |
| --- | --- | ---: |
| `player` | Who took the shot or free throw, got the rebound, lost the ball or fouled | 347 |
| `team` | The team, where the action moved to the other team | 49 |
| `rebound_kind` | Offensive or defensive, for a rebound that moved to the other team | 49 |
| `steal` | Who stole the ball, or that nobody did | 181 |
| `block` | Who blocked the shot, or that nobody did | 95 |
| `assist` | Who assisted, or that nobody did | 62 |
| `shot_value` | A three ruled a two, or a two a three | 26 |
| `made` | A shot or free throw that went in after all, or didn't | 2 |
| `heave` | A heave the league later gave to the player who threw it | 6 |
| `dropped` | A shot, free throw, rebound or turnover the second file doesn't have is taken out | 215 |
| `added` | One only the second file has is put in | 257 |

The rules behind them:

- **Only what a box score counts is touched.** Shots, free throws, rebounds and turnovers are moved,
  taken out and put in. A foul is only moved to another player: the second file lists double fouls and
  technical fouls its own way, so a foul it lacks is no sign the foul was taken out. Substitutions,
  timeouts, stoppages and everything else stay the live feed's.
- **A shot, a free throw and a foul always keep a player.** Only a rebound or a turnover can move to
  the team.
- **A fixed action keeps the live feed's order, times and tags.** Where the player changed, the
  description is the second file's, since the live feed's words name the wrong player.
- **An action that is put in** goes right after the action it follows in the second file. It has the
  second file's period, clock, team, player and location, no real time and no tags, and `added_from` in
  its extra fields says where it came from.
- **The running score is counted again** after the fixes, since two of them move it. The two live
  files the list of known gaps has as ending a point short, games 0022400072 and 0022500029, are put
  right this way: in each the NBA ruled one free throw good afterward.
- **The assist** is only a name in the second file's description, such as `(Sengun 1 AST)`. It is
  matched to a player through the names the file puts beside player IDs, with accents taken off, since
  the descriptions write Dončić as Doncic. Where two teammates share the name, the live feed's player
  is kept. That happened 453 times in six seasons and caused no difference from a box score.
- **The feed's own steal and block rows.** The live feed has a row for the turnover with the stealer's
  name on it, and a second row for the steal. The box score counts are taken from the names on the
  turnover and on the shot. The second row follows: it gets the new player when a steal moves, and goes
  when the steal does.

**Changed 2027-01-02**, after a review:

- **An action put in keeps its place in 2026-27 too.** The feed used to leave room between two order
  numbers. Many are now one apart, and an action put in got the number of the action after it. The
  actions after it are now moved up as far as they have to be.
- **An action the second file has under another number** is the same action. In some 20 games the NBA wrote
  a few of them again, most of them a foul with its free throws, and they were taken out and put in
  before their foul. They are now paired by kind, team, player and time.
- **The kind of a rebound that moves to the other team** comes from the second file when the live feed
  doesn't name the miss, or the miss was taken out.
- **A shot ruled a miss has no assist**, and a heave that becomes a player's shot has his words.

**The second file is used only when it is whole.** It must have the periods the box score has and end
on the box score's final score for both teams. One file in the archive doesn't, for game 0022600265 of
2026-27, and that game's live feed equals the box score without it.

## What holds a game, and what is only written down

This is step 3 of the design's nine. A game is held at the events when:

- the archive has no live play-by-play that can be read, or the list of known gaps says the NBA has
  nothing usable. Two games of 2026-27 are so, 0022600101 and 0022600126.
- the score the feed gives after an action isn't the one its actions add up to. Two games of 2026-27
  are so, 0022600009 and 0022600045. No game of the five finished seasons is.

A game that gets through goes on to the steps built in R5, from who is on the floor to the box score
test: see [possessions, chances and stints](2026-12-03-possessions-chances-and-stints.md). Its box scores and
spells are loaded either way, as before.

Three checks are written in `ops.game_loads.checks` and hold nothing:

- `second_play_by_play`: whether the second file was there and whole.
- `event_counts`: whether every player's counts from the actions, after the fixes, equal his box score
  line. Where they don't, the check lists each player and count, as the box score's number and the
  actions'. Step R5's box score test holds a game on this.
- `action_types`: an action type or a kind of foul the parser doesn't know. It is stored as it arrived,
  as the design asks. One action in six seasons is so, a foul with no kind in game 0022400322.

**Step R4 wrote no event.** The design loads the event tables only when the box score test passes,
and that test needs the possessions and chances of step R5. So `core.events` and its migration came
with R5, and the `events` parser went to version 2 so that the play-by-plays R4 had marked read are
read again.

## The six games that still differ

In these the box score and both play-by-plays disagree, and nothing in the files says which is right.
They are for the corrections file of step R8.

| Game | What differs |
| --- | --- |
| 0022100493 | An assist: one player has 5 in the box score and 4 in the actions, and a teammate 1 and 2 |
| 0022300016 | An assist, the same way |
| 0042100213 | A personal foul: a player has 4 in the box score and 5 in the actions |
| 0022200081 | A personal foul: 4 and 5 |
| 0022300253 | A personal foul: 3 and 2 |
| 0022300324 | A steal the second file moved and the box score didn't. The live feed alone equals the box score |

## What the live feed holds, measured

Every one of the 6,914 live files reads, and none has an action type the parser doesn't know.

- **Order.** 224 files of 2026-27 don't list their actions in order of play, and one repeats an order
  number. The reader sorts by the feed's order number and then its action number.
- **The types.** The feed's words differ by season. 2021-22 logs stoppages, instant replays and
  scorers' notes as actions, and its steals and blocks have no kind. From 2025-26 a missed
  end-of-period heave is its own action, credited to the team. 2026-27 adds a kind of free throw, kinds
  of ejection and two kinds of timeout. The parser writes one of 18 action types and, for a foul, one
  of 23 foul types. They are in `ref.codes`. The feed's own words for a foul stay in the extra fields.
- **Fouls.** 99.9 percent name the official and 97 percent the player fouled. None has a location.
- **Shot locations.** Every shot has one but 69 in 2026-27, which give the spot only as a share of the
  court. The reader works the location out from that, and on every other shot of the season the two
  ways agree within a foot.
- **Shot zones.** The zone is one of five, worked out from the location: the restricted area within 4
  feet of the basket, the rest of the paint, midrange, a corner three no farther out than 9.25 feet, and
  an above-the-break three. The feed's own label is there only from 2022-23 to 2025-26. It disagrees on
  about 7,000 of a season's 233,000 shots, all at the edge of the restricted area and the paint, where
  it is coarser. It is kept in `area` and used for nothing.
- **Extra fields.** Every field with no column is kept under its name in snake case, where it says
  something.

## Heaves

A heave the feed credits to the team is in no player's line and in no team's. Two things were found:

- **A blocked heave is still a block.** The blocker gets it in the box score, in 30 games of 2025-26
  and 3 of 2026-27. The counts take a block from a heave as from any shot. Since 2027-01-02 the `block`
  fix covers heaves. The second file has only the blocker's name there, with no ID and no team, so he is
  the one player of the game with that name. Where it has no block, the live feed's is kept.
- **Six heaves of 2025-26 were given to their shooters afterward.** The second file has them as
  ordinary missed threes and the box score counts them. The `heave` fix turns each into the player's
  shot.

In 2026-27 the feed names the player who threw a heave. He is kept on the row, and the heave still
counts for nobody.

## Found, and left for step R5

- **Team rebounds.** The summary's count of a team's own rebounds is higher than the play-by-play's in
  nine team lines of ten, by one to six. The play-by-play leaves out the rebounds it tags as dead-ball, and
  the summary seems to count some of them. The box score test compares these, so R5 has to settle which
  ones. It did: the summary counts every one, and with them every team line is equal.
- **Team turnovers** differ from the summary in 4 games of 6,916. R5 holds those four.

## Speed

The play-by-play step takes about 20 thousandths of a second a game on top of the 60 the box scores and
spells take, so a full load of the archive stays near ten minutes.
