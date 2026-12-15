# Matchups and familiarity

Decided 2026-12-15, while building step 3.4: who guards whom (D8), the size mismatch it makes (F6),
and how long a lineup has played together (F7). All three are candidates from the catalog: the
design leaves open whether the matchup box score can be trusted for this, and whether familiarity
adds anything beyond the players. The code is in `swish.features.matchups` and
`swish.features.familiarity`, with the reader's new view and the statements in
`swish.features.queries`.

**Nothing here has been run on real seasons yet.** Every k is a starting value.

## The reader's new view

`known_matchups` is the matchup box score, `core.player_matchups`: for each player on offense in a
game, the possessions (partial, as the NBA counts them) and seconds each defender guarded him, with
the points, shots, assists and turnovers. Its row of a game is read once the game's result is
known, as every box score is: it joins `known_games`. Its rule for the leak check is the same as the
other box scores': nobody had guarded anybody in a game that hadn't been played (`Forget`,
"of a later game"). The tests hold the boundary (`tests/features/test_known.py`) and the leak check
plants a matchup on each side of the cutoff (`tests/features/test_leaks.py`).

In dev the matchup box score covers about 1,320 games a season from 2021-22 to 2025-26, nearly every
game, and 316 of 2026-27 so far.

On the dev games of 20 November 2026, `swish features leaks --stage 3` took 19,492 later rows of
the matchup box score out, with everything else learned after the cutoff, and no feature changed:
257,164 values of all 70 features came out the same all three times.

## D8, defensive assignments

The design: "from the matchups box score, the share of each opponent's possessions a player
guards, by opponent role". Built so:

- **Roles are the position scores (P3)**, a guard, wing and big score for each player that add to
  1, so a matchup counts toward each role pair by both players' scores. The league's table is, for
  defenders of each role, the share of their possessions against each role.
- **A defender's shares** (`guards_guard_share` and the others) are his own possessions against
  each role, pulled toward what defenders of his roles do by k possessions (300), from this season
  and last as of the latest Monday, last season's for half. `guarded_per_game` is the possessions he
  guarded in a game he guarded anybody, this season's or last season's where he has none yet.
- **The table `Assignments`** has, for each player on offense on either roster, the chance each
  defender on the other roster is the one guarding him over a game: the defender's possessions in
  a game times his share against the player's roles, scaled to add to 1 over the defenders, moved
  toward the two players' own past meetings by `meeting_k` possessions (50, about two games'
  worth). On the floor the simulator takes the five's chances and scales them to add to 1.
- **A defender who hasn't guarded anybody this season or last isn't in the table.** He may never
  play, and a guess of his time would take chances from those who do. For such a player in the
  five on the floor, the simulator can fall back on his shares, which his roles set.

## F6, the size mismatch

The design: "height difference against the likely defender (D8)". For each player on the two
rosters with a height on file (P2):

- `height_edge`, his height less the heights of the defenders D8 expects on him, each by its
  chance, and `primary_height_edge`, less the likeliest one's.
- `usual_height_edge`, his edge over the defenders the box score had on him this season, or last
  season where he has none, by the possessions each guarded him. A guard is always shorter than
  who guards him; what moves a night is how far tonight's edge is from his usual one.
- **Four slopes**, fitted each Monday on every player's games of this season and last: how far the
  log odds of a three, of a two at the rim, of a make at the rim and of a make elsewhere move for
  each inch a game's edge is above the player's usual one, beyond his own rates of the season. Each
  is `fits.slope`, as the lineup slopes of F1 and F2 are, pulled toward nothing by k attempts.

The edge of a past game is from the defenders who guarded him in it, which only the box score after
the game knows. The fit reads past games, so this is no leak; tonight's edge comes from D8's
expectation alone.

## F7, familiarity

The design: "possessions the five and each pair have played together". For each of tonight's two
teams, the table `Familiarity` has the possessions each five of players on tonight's roster has
played together this season, and each pair, from the stints of the team's games whose results were
known. A possession is counted at both ends of the floor, the team's own and its opponent's, as the
stints give them. With them each team's possessions this season and how many of tonight's fives
have played together. A five with a player who has left is kept out of the fives, and its pairs of
players still on the roster are counted.

F7 gives the counts and no effect: what a lineup's time together does to its points is for the
possession model's lineup effects to fit, on lineups with few possessions together, as step 2.5's
backtest scored them.

## A first look on dev

Built for the first game of 20 November 2026: the league's table has guards guarding guards for
49% of their possessions and bigs guarding bigs for 41%; F6's slopes have the signs the purpose
expects (a make at the rim +0.037 and a three -0.026 in log odds for each inch); F7 counted 261
fives and 178 pairs of the two rosters.

## What to run

- D8: log loss on who was guarding the shooter (from the matchup box score, by possessions) with
  the role table alone, with each defender's shares, and with the past meetings.
- F6: log loss on the zone and the make against the player's own rates, with and without the
  slopes, on 2024-25.
- F7: the lineup effects' error on lineups with fewer than 50 possessions together, with and
  without familiarity.
