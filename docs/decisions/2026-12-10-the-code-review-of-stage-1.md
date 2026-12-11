# The code review of stage 1

Decided 2026-12-10, after stage 1's features were built and before stage 2 began. The code as it stood
at commit `f9453c2`, feature set `fs_2b87f67c1428`, was read by a second reviewer, who listed twenty
findings: four high, ten medium and six low. This note says what was done about each, in the review's
own numbering, and what was decided against. Nineteen are fixed here. The fourteenth is about how
stage 2 is laid out, and is left for its design with a proposal.

Each fix is held by a test on a made-up database. The fixes that can move a number on record are
marked, and the commands that check them are at the end, with what they showed on 2024-25 once the
fixes were merged.

## The high findings

### 1. A postponement was known before it happened

The schedule parser stores each team's rest and travel in `core.team_games`, worked out from the
team's game before. It leaves out a game that was postponed, and it leaves out every game postponed
to date. `known_team_schedule` passed the stored columns through. So at 5:00 AM on the morning after
a game was called off, a team already had three days of rest, while the count of its games in the
last seven days still held the game. The leak check kept those columns as part of the schedule and
saw nothing.

- **The view works them out.** `known_team_schedule` gives `rest_days`, `is_back_to_back`,
  `travel_miles` and `tz_shift_hours` from `known_schedule`, with the same arithmetic as the parser
  and the games that weren't known to be postponed at the cutoff. A test holds the view equal to the
  stored columns once every postponement is known.
- **The check forgets the stored columns.** They aren't a fact of the schedule, so the rule for
  `core.team_games` no longer keeps them, and a view that read them again is caught. A row that
  loses only them isn't counted as forgotten, or the check could never say that a database had
  learned nothing after a cutoff.
- **G1, G2, A2, A4 and B10 have a new version**, since each reads the view.

The parser still writes the columns, for readers that want today's word and have no cutoff.

### 2. A shift's prior could be many times the regular's minutes

B4's prior hands a regular's minutes to his teammates in proportion to their room. A teammate's room
counts by how often he enters in the pool, and whole in his own share. A player who entered one game
in ten and held most of the room was handed ten times the regular's minutes: 320 for a regular of 32,
and B3 then took that out of the games the regular missed, down to 308 minutes below zero.

- **The prior is held to the player's own room and to the minutes handed out.** Neither bound moves
  a prior on a team with room to spare, which is every team but one whose regulars all sit at their
  ceilings.
- **B3 is still allowed below zero.** It is for a player who plays only when a regular is out, and
  the shift is added back on the nights the regular sits. Holding it at zero would give him the
  shift twice.

**This can move the minutes on record**, though only for the teams the bound reaches.

### 3. At the pre-tip run, the scaled minutes had the posted lineup

`swish backtest minutes --run pre_tip` builds the minutes a step at a time, with the posted lineup
(A5) as the last step. Every step before it was to be without the lineup. The scaled minutes were
built from the whole registry, and they take each player's chance of playing, which the lineup
replaces. So the second step had the lineup and the third lost it.

- **The scaled minutes are built without A5** wherever the lineup is a step of its own.

**The pre-tip ladder on record changes**: the scaled minutes will be worse than they were shown, and
the step with the shifts better against them. The baseline's own number doesn't change.

### 4. A short half-life lost every digit

C12's spread and lift are fitted against each player's rate as it stood before each game. Those sums
were one running sum over every player in turn, with each value made larger by its age, and a
player's own were what was left after taking away the sum before him. At a half-life of one game the
running sum reached 10^24, and a player late in the order was left with nothing. At the registry's
half-life of 20 games the loss was in the thirteenth digit.

- **Each player's season is summed on its own**, a game at a time: the sum so far, made a little
  less, plus the game before. C12 has a new version.

## The medium findings

### 5. A week's fits depended on which day asked first

P1, P2 and P5 fit their curves once a week and keep them for the week. The seasons they were fitted
on were the ones over at the cutoff of whichever game asked first. In the week a season ends, a
run that began on Monday kept fits without that season, and one that began on Thursday kept fits
with it, under the same key.

- **The fits take the seasons over on the Monday**, which the queries are now handed. The league's
  rates by season behind them are kept by the week as well.
- **P1, P2 and P5 have a new version.**

### 6. The range of a player's minutes was read off other minutes than his counts

A player's counts are worked out over a hundred numbers of minutes, moved together so that their
mean is his projected minutes. The range of his minutes was read off the misses unmoved. For a
player projected for 4 minutes the two were far apart: the unmoved range went to 12 minutes at the
top where the moved minutes stop under 10. And a player projected for most of a game lost some of
his mean: the minutes were moved up and then held to 48, and what the hold took wasn't given back.

- **The range of minutes is read off the moved minutes**, through `minutes_between`.
- **The number they are moved by counts the hold at 48 minutes in**, so the mean is kept at any
  projection. `scale_of` works it out exactly, with no search.
- This can move the ranges on record: the share of games inside the 50 and the 80 percent range of
  minutes, most for the players of few minutes, and a little of each count's for the players of
  many. The command is at the end.

### 7. A confirmed starter the user ruled out still started

A late scratch in the warmup is entered as an availability override (A6) after the team has
confirmed its five (A5). The chance of playing took the override, and the five did not: he was
still given as sure to start, and nobody was projected in his place.

- **A confirmed starter with an override that leaves him under a 5 percent chance is no longer one
  of the five.** `ruled_out_starters` names him, and `confirmed_fives` leaves him out.
- **His place goes to a teammate**, by the rule the projected five already has for an absent
  starter: whoever has most often started in his absence, then whoever has the most recent minutes
  at his positions, among those expected to play. `settled_fives` is the five that come of it.
  The baseline gives the stand-in a starter's ceiling.
- An override that leaves him some chance leaves him in the five: the team's word on who starts
  stands, and the user's on whether he plays.
- No feature changes, so there is no new version: the models read the same values another way.

### 8. With nothing left to share, the players who sit were given their ceilings

`scale_to` gives the number a team's minutes are multiplied by. Where targets had already used up
the game and nobody else was expected to play, it gave the number that puts a player at his
ceiling, where it should have given none.

- **A total of none or less gives 0.** The review also asked for 0 inside the loop where nobody
  left is expected to play. That was not done: with a total above none the loop reaches that point
  only by rounding, with the total already met by players held at their ceilings, and 0 there
  would take their minutes away. A comment says so.
- Through `player_minutes` the case can't be reached for a player's own minutes, since each is
  worked out for a game he plays in. It could be reached for the others around him.

### 9. The score of a five counted a traded player for the wrong team

A projection named a player and no team, and the walk took the team from the box score. So a
player named in one team's five who had since been traded to tonight's opponent, and started for
it, was counted as a starter the opponent had named: a five with four right could read as five,
or as six. A team none of whose five were in the box score had no row and was left out of the
mean. And what became of a named player who didn't start was looked up among the rostered players
only, so one who came off the bench and wasn't on the roster was counted as out.

- **A projection may name its team**, and is then set only against the player's result for that
  team. The three projectors of a five all do. What can't be set against a result is kept in the
  walk's `unscored`.
- **`fives` takes them**, and gives a team with no row none right.
- **`misses` reads who was available and who entered from the box scores' own lists.** The
  starters command no longer walks the chance of playing and of entering to get them.
- This can move the starters' scores on record by a little, toward fewer right. The command is at
  the end.

### 10. The ranges of a date were kept by the reader's place in memory

The four ends of the ranges share one reading of each date's games, which was kept under
`id(known)`. Python gives a new reader the place in memory of one just dropped, so the projectors
could hand back another cutoff's ranges, and one reader asked about other games was handed the
first games'.

- **The reading is kept by the reader**, through `known.once`, under the feature set and the
  games asked. It is dropped when the reader closes.

### 11. One game had a spread

`spread` gives None for fewer than two games' worth of weight, and told by the weight left once
the mean has used one game's worth up. For one game that is none, but rounding left a little for
some weights, and the spread came out as 0.0 or as 3e-07.

- **Fewer than two games with any weight give None**, before any arithmetic.
- B1's spread of a player's minutes is the caller it reaches: a player with one game had a spread
  of nothing where he now has none. B1 has a new version.

### 12. Leak tests that could not have failed

Five of the features' own leak tests said that tonight's game was played and left it scheduled, so
its rows could never be read, and P3's had no later game at all. Each asked only that the check
forgot some row of any table.

- **Each test finishes tonight's game and plays a later one**, with rows that would move its feature.
- **Each names the table whose rows had to be forgotten**, through `Checked.forgot`. The total
  alone is passed by a later row of any table, whether the feature reads that table or not.

### 13. The registry, the READMEs and the notes had drifted from the code

The review listed where `config/features.toml`, the three READMEs and three decision notes said
something the code no longer did.

- **The registry's words are the code's again.** A1's definition has the share of a player's minutes
  through a listing and its two seasons. B10's says what it gives: the share for every kind of night,
  set against all nights alike, for starters and reserves by their minutes. B1's window has the third
  season its league tables read. A4 no longer says the reader has no birth date. `miss_scale` is no
  longer called untested.
- **Sources no code reads are gone.** B2, B3, B4 and P3 named `known_games`, and B5 named three views
  it never read. `tests/features/test_sources.py` now reads each feature's code and fails when an
  entry names a view that no statement the feature can reach names, or leaves one out.
- **Five changes had gone in with no new version.** A1, A2, B2, B4 and B10 each had code that changed
  what they give under the old number. Each has a new version in this change, and its comment says
  what it counts. No context built before the review is read again, as the feature set is new.
- **Nineteen features are marked kept**, where all 26 said candidate. They are the ones whose decision
  note kept them on 2024-25:

  | Kept | By |
  | --- | --- |
  | A2, A4 | [who plays](2026-12-05-who-plays.md) |
  | A1, A3, B1, B2, B3, B4, P3 | [minutes](2026-12-06-minutes.md), [who starts](2026-12-07-who-starts.md) and [who enters](2026-12-07-who-enters.md) |
  | A5 | [posted lineups](2026-12-08-posted-lineups.md) |
  | G4, I1, I2 | [the team anchors](2026-12-05-the-team-anchors.md) |
  | I3, I4 | [the roster adjustment](2026-12-08-the-roster-adjustment.md) |
  | C12 | [player statistics](2026-12-08-player-statistics.md) and [the range of a line](2026-12-08-the-range-of-a-line.md) |
  | P2, P4, P5 | [size](2026-12-09-size.md), [the role cluster](2026-12-09-the-role-cluster.md) and [the draft slot](2026-12-09-the-draft-slot.md) |

  Seven stay candidates. G1, G2, G3, P1 and B10 are built and give their numbers, but the part of
  each that would move the baseline is switched off, as none helped on 2024-25. A6 and B12 are the
  user's overrides, which no past season has, so no backtest has judged them. B5 is dropped. **The
  statuses are a reading of the notes, and Liam's to confirm.** A status isn't part of the feature
  set, so changing one moves no number.
- **The READMEs say what is built.** `swish.features` counts 26 features and one dropped, lists what
  is fitted each Monday, and has B1's misses with their tails. `swish.models` has the posted lineup
  and the overrides, and names the five parts that are built and switched off. `swish.backtest` lists
  its nine commands, and the rows for `availability` and `stats` have the steps as they are made.
- **Three sentences in the notes were wrong**, and are corrected where they stand: with
  `margin_minutes` at 0 the shares aren't fitted at all
  ([the margin and the minutes](2026-12-08-the-margin-and-the-minutes.md)), the lift is fitted on the
  lines of players who usually play 12 minutes or more
  ([the range of a line](2026-12-08-the-range-of-a-line.md)), and `projected_role` is 0
  ([who enters](2026-12-07-who-enters.md)).

### 14. Four shapes that will cost more in stage 2

The review named four: the weekly fits live in `swish.features` while `swish.models` only does
arithmetic, league tables are written into every game's context as rows with their keys in the
name, the baseline works out a game's minutes more than once, and three statements and four step
ladders each do the same thing their own way.

**Nothing was changed for these.** None gives a wrong number today, and each is a choice about how
stage 2 is laid out, which is its design's to make and hasn't begun. What is proposed, for Liam to
decide before stage 2 starts:

- **Weekly fits become their own thing, kept once a week.** A fitted table is a typed object that
  `swish.features` makes and keeps by its Monday, and a model asks for it by name. A game's context
  keeps only what is the game's own. That takes the tables out of every game's file and the name
  parsing out of `swish.models`, and gives stage 2's fitted models a place to live.
- **The minutes are worked out once for each game.** One pass that the scores, the lines and the
  ranges all read.
- **One statement for a team's schedule, and one ladder for a backtest's steps**, when either is next
  touched.

## The low findings

### 15. The spread of the margin was measured on the games the ratings were fitted to

I1's `margin_spread` was the size of the misses of the ratings on the same games they were fitted
on. Sixty-one numbers fitted to a few hundred games miss those games by less than they will miss
the next one, most of all early in a season, so the chances of a blowout were a little too sure.

- **Each game is set against the ratings fitted without it.** `fits.left_out` gives those misses
  exactly from the one fit, with no refitting, for a game's two rows left out together. A test holds
  it equal to refitting without each game.
- A game nothing else speaks for keeps its own miss, as leaving it out leaves nothing to fit.
- **I1 has a new version, and this can move numbers on record**: a wider spread moves the chance a
  game ends far apart, which B1's chance of a deep reserve entering reads, and so the minutes.

### 16. A preseason game counted toward rest but not toward a third game in four nights

G1's rest and the schedule's own columns count a preseason game. B10's nights left it out, so in
the first week a team could be on a third game in four nights by one and not the other.

- **A preseason game counts everywhere.** A team's legs don't know what kind of game it was. B10's
  two statements no longer leave it out, and its new version counts this.

### 17. The morning run had no cutoff before an early tip

The afternoon run is at 5:00 PM Eastern or an hour before the tip, whichever is earlier. The
morning run was at 10:00 AM whatever the tip, so a game in Paris or London that tips by then had a
cutoff at or after its tip, and building its features raised.

- **The morning run is at 10:00 AM Eastern or an hour before the tip, whichever is earlier.**

### 18. Two reports that could mislead

`swish backtest stats` and `ranges` show the players with no game of an earlier season apart. In
the first season with box scores every veteran was one of them. And the table of ranges given the
minutes played took those minutes from the minutes' own ranges, so with `miss_scale` at 0 it was
empty without saying so.

- **A new player also has no totals of an earlier season on file**, which C12 and P5 already ask.
- **The minutes played are read from the box scores** by `minutes_played`, whatever B1 gives.

### 19. Sums of fractions in the statements

The feature statements keep fractions out of their sums, since the database may add them in a
different order from one run to the next and the last digit can differ. Five statements didn't.

- **Seconds are summed whole and divided once**, in the statement behind A1's and A3's shares and
  in B10's two, and the levels behind the shares are summed as exact decimals. The season totals were made one row each
  under finding 5. P3 sums each season's whole counts and weighs the two seasons in the code.
- P4's statement already summed whole numbers and divided once. It is left.
- A1, A3, B10 and P3 have a new version for it, though no number should move past the sixth place.

### 20. Behaviours with no test

The review listed eight. Each is now held by the test added with its fix: the pre-tip ladder (3),
the prior of a player who seldom enters (2), a short half-life over many players (4), a week's fits
across the first of July (5), a confirmed starter ruled out (7), nothing left to share (8), a traded
player and a five wholly off the list (9), and a postponement the reader doesn't know of yet (1).

## The review of the fixes

The fixes were read in turn, as pull request 74, and four more things were found. All are fixed in
the same pull request. None changes a feature, so no version moves.

- **Minutes of none could be scaled up to a mean out of reach.** `scale_of`, added for finding 6,
  kept the sum of the minutes not yet held by taking each off a running total. Where the rest were
  none that left about 1e-14, which was then scaled by 1e16 to make the mean. The sum is now added
  up afresh at each step, and a number at none ends the search.
- **A mean of a whole game could read as past it.** 48 over a number, times the number, can come
  out a last digit above 48, and `scale_of` then gave None. A product within a billionth of a whole
  game is at it. A mean below none gives None too.
- **The teammate who took a scratched starter's place kept a reserve's chance of entering.** The
  fix for finding 7 gave him the start and a starter's ceiling, but `entry_chances` still read the
  confirmed five less the starter ruled out. It reads `settled_fives` now, so he is sure to enter.
- **The sources test only looked one way.** It failed on a source the code doesn't read. It now
  also fails on a view the code can reach that the entry doesn't list, which the builder only
  catches on a path that runs.
- Three smaller ones: a stale sentence in the features README's row for step 1.3, `fits.left_out`
  refusing a set of none, and a test of the ranges given the minutes played with `miss_scale` at 0.

## The versions

Sixteen features have a new version, and the feature set is new: A1 3, A2 2, A3 3, A4 2, B1 6, B2 3,
B4 2, B10 4, C12 10, G1 3, G2 2, I1 3, P1 2, P2 2, P3 2 and P5 2. No setting changed.

## What to run

From `swish_sim`, on the branch or on `main` once the fixes are merged. `swish db copy` replaces the
working copy, and the rest read it and write nothing.

```
uv run swish db copy
uv run swish features leaks --at "2025-01-15 17:00"
uv run swish backtest baseline --from 2024-10-22 --to 2025-04-13
uv run swish backtest minutes --from 2024-10-22 --to 2025-04-13
uv run swish backtest minutes --from 2024-10-22 --to 2025-04-13 --run pre_tip
uv run swish backtest ranges --from 2024-10-22 --to 2025-04-13
uv run swish backtest starters --from 2024-10-22 --to 2025-04-13
```

The leak check should say no feature changed. The baseline's margin and total should stand within a
hundredth of the 10.845 and 14.533 on record: the fixes reach them only through the minutes behind
the roster adjustment. The minutes should stand within a hundredth of the 4.675 on record, and the pre-tip run gives the ladder as it should
have been. The ranges should each still hold within 3 points of 50 and of 80 percent of the games.
The starters' scores can move a little, as a five is now scored for the team it was named for.

## What the runs showed

Run on 2026-12-10 from `swish_sim` on `main` at `cab69fd`, feature set `fs_1c81d067bd8b`, over
2024-10-22 to 2025-04-13: 1,230 games on 163 dates.

- **The leak check found nothing.** No feature changed: 30,076 values came out the same all three
  times, with 4,766 rows of `core.team_games` emptied of their rest and travel.
- **Nothing on record moved by more than a few thousandths.**

  | What is scored | On record | After the fixes |
  | --- | --- | --- |
  | Margin, the baseline | 10.845 | 10.846 |
  | Total, the baseline | 14.533 | 14.536 |
  | Minutes, with entry | 4.677 | 4.677 |
  | Minutes, the baseline | 4.675 | 4.674 |
  | Minutes, in games expected 8 apart or more | 4.713 | 4.713 |
  | Starters, of the five | 4.457 | 4.457 |
  | Starters, the whole five right | 55.5% | 55.5% |

  So the bound on a shift's prior (2) and the spread of the margin with each game left out (15)
  change little on a real season, as was hoped. The baseline's margin is still better than the team
  anchors' in 99.5 percent of resamples.
- **The ranges all pass.** The minutes hold 49.3 and 79.1 percent, from 50.0 and 79.6, which is
  what reading them off the minutes the counts are drawn over (6) cost. Points hold 47.7 and 78.0,
  as on record, and the other six are within 1 point. The players in their first five games back
  hold 46.8 percent of their points in the 50 percent range, from 46.9: still just past the 3.
- **The starters' scores are the same**, and the misses now say who was on no list of the team's:
  43 of the players last game's five named, and 1 of the baseline's.
- **At the pre-tip run the posted lineup is worth 0.041 of a minute.** The first run's last step
  came out the same as the one before it for every player, because the dev database had no
  confirmed five recovered from a box score: `swish parse status` said 0 games. With them loaded
  by `swish parse lineups` and `swish db copy`, the ladder is the first on record with the lineup
  in its last step alone:

  | Step | Every player | Teams missing a regular |
  | --- | --- | --- |
  | Last five games | 5.136 | 5.272 |
  | Scaled minutes | 5.007 | 5.175 |
  | With the shifts | 4.726 | 4.913 |
  | With the ramp | 4.712 | 4.897 |
  | With listings | 4.712 | 4.897 |
  | With entry | 4.633 | 4.797 |
  | With blowouts | 4.630 | 4.794 |
  | The baseline, with the lineup | 4.589 | 4.743 |

  The lineup's step is better than the one before it in every resample, by 0.041 (0.031 to 0.051)
  for every player and by 0.052 for the teams missing a regular, so step 1.2's test for A5 passes
  on 2024-25. The bias of the minutes goes from +0.520 to +0.021.
- **Two things in that run to look at again.** With the lineup the players in their first five
  games back are better in 88.6 percent of resamples, short of 95, and their bias goes from -0.037
  to -0.510. The 175 listed players who played are worse by 0.094, though with so few of them the
  difference could as well be none (-0.048 to +0.236), and their bias goes from +0.003 to -0.389. The lineup takes
  about half a minute off everyone who played, which sets the whole right and leaves these two
  groups short: the ramp and the share through a listing were judged without it. Nothing is
  changed for it here. The recovered lineup is also the one played, so a live pre-tip run knows a
  little less than this one did.
