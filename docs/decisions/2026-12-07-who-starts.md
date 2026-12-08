# Who starts

Decided 2026-12-07, while building baseline step 1.3e. The step has two parts: the five a team is
projected to start, which this note covers, and a fringe player's chance of entering the game, which
comes next. These are the choices the design left open. The design is in the Models tab, under
"Part 2: who starts". The code is in `swish.models.starters`, with its inputs in
`swish.features.minutes` (B2) and `swish.features.availability` (A3), and its scoring in
`swish.backtest.starters`.

## What is built

1. **The usual starters.** B2 gives each rostered player `started_share`: the share of the games he
   entered, this season and last, that he started, the recent ones counting most. A usual starter
   is a player whose share is a half or more.
2. **The stand-ins.** For each usual starter and each teammate, B2 gives `starts_without_<ID>`: how
   many of the team's games this season that the usual starter missed the teammate started.
3. **Returning starters.** A3 gives `start_share` for a player in his first five games back from an
   absence of three games or more who started the last game he entered before it: the share of
   such players who started, by the length of the absence and the game back.
4. **The rule.** `starting_five` takes a team's candidates and the players who can play, and returns
   the five.
5. **The chance.** `start_chances` gives each player's chance of starting if he plays, and
   `projected_starters` reads both from a game's context and marks the projected five.
6. **The score.** `swish backtest starters` walks past dates and scores the projected five against
   the five who started each team's last game.

## The rule for the five

For one set of players who can play:

1. The usual starters who can play start, the ones who have started most first, up to five.
2. Where that leaves a place open, each usual starter who can't play is replaced in turn, by the
   teammate who has most often started in his absence this season. Failing that, it is the
   teammate with the most recent minutes (B1) at the absent starter's positions: his minutes times
   the overlap of the two players' position scores (P3).
3. A place still open goes to whoever has started most, and then to whoever has played most.

A team with six usual starters, as after a trade or a change of role, starts the five who have
started most, and the sixth is the first to step in when one of them is out. A returning starter
who comes off the bench is replaced as if he were out.

## Choices the design left open

- **"Most of their recent games" is a recency-weighted half.** The share started with a half-life of
  5 games, with the offseason counted as 8 extra games. On 2024-25 a half-life of 1 game was
  better, and the registry has it now (see "On real seasons"). `swish backtest tune B2 --by five
  --half-life 1,2,5` lists others.
- **A stand-in is counted, not weighted.** How many of the missed games he started is a small count
  for most pairs, and the largest count wins. A tie goes to the minutes at the absent starter's
  positions. Only this season's games for this team count, since last season's stand-in may have
  left or changed role.
- **A missed game is one the starter was on the team's list for and didn't enter.** A game he sat
  by the coach's decision counts, as does one he was inactive for.
- **A returning starter's chance to start is a league curve.** It is fitted with the ramp of his
  minutes, from the same games and with the same pull of k games toward the first game back over
  every length of absence, and that toward 1. A player who came off the bench before his absence
  has none. It is as of the latest Monday.
- **A chance of starting is counted over the ways the night can go.** A player whose chance of
  playing is between 5 and 95 percent may or may not play, and a returning usual starter may or may
  not start. Every combination is given its five by the rule and its probability, the questions
  taken as independent, which is the assumption the simulator's sampled rosters will make too. A
  player's chance of starting if he plays is the probability of the combinations in which he
  starts, over that of the ones in which he plays.
- **At most eight questions are left open for a team,** the ones about the players who play most.
  That is 256 combinations. The rest are given their likelier answer. A team with more than eight
  players in doubt is rare, and the players left out are the ones least likely to start.
- **The projected five are the five most likely to start,** each player's chance of playing counted
  in. So a starter who is unlikely to play isn't one of the five, and his stand-in is.
- **Tuning the chance is by squared error.** The absolute error of a chance is lowest when every
  chance is pushed to 0 or 1, and the squared error is lowest for the true chance.

## What is left out for now

- **Uncertain spots.** The design gives two candidates with similar histories a probability each.
  Here the rule picks one, and the only uncertainty is in who plays and in a returning starter. The
  calibration table that `swish backtest starters` prints will show what that costs: if the players
  given 95 to 100 percent start much less often than that, the place to add it is known.
- **Each coach's tendency to change starters.** It needs the coaches' spells set against the changes
  of starter, and is worth building only if the score shows the room.
- **Posted starters (A5).** They replace the projection before the tip. That was built next, and is
  in [posted lineups](2026-12-08-posted-lineups.md).
- **A reserve's increment for starting.** The second part of the step gives the projected five a
  starter's ceiling in the baseline's minutes, as a step of `swish backtest minutes` that can be
  kept or switched off. It is in [who enters](2026-12-07-who-enters.md).

## How it is scored

The design's score is the share of projected starters who did start, and the share of games in
which the whole five was right. `swish backtest starters` gives both for each team in each game,
for the projected five and for the reference, the five who started the team's last game. It
compares the two on the starters each got wrong and on the teams whose whole five wasn't right,
with the same resampling of dates as the other backtests. It shows the same for the teams that were
missing a regular, which is where a rule has something to add to last game's five. A last table
sets the chance of starting against how often those players started.

A projected starter who isn't on his team's list in the box score counts as one who didn't start.

## The result, measured

On planted box scores each rule is held to cases worked out in the tests: the stand-in by starts
and by position, the sixth usual starter, the returning starter, and the chances of a team with one
and with two players in doubt.

On the made-up league, starters were planted so that a team's top five by place start, a starter
who is out is replaced by one fixed backup, and a starter back from six games or more comes off the
bench half the time. The afternoon walk of two weeks, 214 teams:

| Starters | Of the five, started | All five right |
| --- | --- | --- |
| Last game's five | 4.089 | 38.3% of teams |
| The projected five | 4.687 | 71.5% |

The projected five got 0.598 fewer starters wrong for each team, in every resample. Most of what it
missed was availability: a projected starter who then sat, or a real starter who had been listed as
doubtful or questionable. The made-up league has far more players out than a real one, so both the
reference's misses and the gain are larger here than a real season will give. For the 161 teams
missing a regular it was 4.609 of the five against 3.994. The players given a chance of starting of
90 percent or more started 96.5 percent of the time, and those given under 10 percent, 1.4 percent.
The walk took twelve seconds for 107 games.

`swish backtest tune B2 --by started --half-life 3,5,10` on the same two weeks put a half-life of
10 games ahead of the registry's 5 by 0.0018 of squared error. That says only that the made-up
league's starters never change, so a longer memory costs it nothing.

## On real seasons

`swish backtest starters --from 2024-10-22 --to 2025-04-13`, the 2024-25 season, 2,460 teams in a
game, with feature set fs_e795ef7d82ca:

| Cutoff | Starters | Of the five, started | All five right | Against last game's five |
| --- | --- | --- | --- | --- |
| Afternoon | Last game's five | 4.197 | 46.0% | |
| Afternoon | The projected five | 4.356 | 48.2% | -0.159 starters wrong, better in 100.0% of resamples. Whole five, better in 97.0% |
| Morning | Last game's five | 4.197 | 46.0% | |
| Morning | The projected five | 4.248 | 43.7% | -0.051 starters wrong, better in 99.1%. Whole five, worse: better in 1.6% |

For the 1,868 times a team was missing a regular, the afternoon's five had 4.234 right against
4.076, better in every resample, and the whole five for 39.6 percent against 38.5, better in 78.3
percent. In the morning they had 4.101 against 4.077 and the whole five for 34.5 percent against
38.6, which was worse in every resample.

So in the afternoon the rule beats last game's five on both of the design's scores. In the morning
it names more starters and has the whole five less often, and the whole five is the score the
design asks for.

The chances are too sure at the top. In the afternoon the players given 90 percent or more, 98.1
on average, started 90.9 percent of the time, and the 29,065 given under 10 percent started 3.5
percent of the time, which is about four starts in ten teams that the rule gave no chance. That is
what "uncertain spots" and a coach's changes, both left out, would be for. Two things were added to
find where it goes wrong before either is built: `swish backtest starters` now says what became of
the named players who didn't start, out, dressed and sat, or off the bench, and `swish backtest
tune B2 --by five` scores a setting by the starters wrong in the five, so the half-life of the share
of starts can be tried against the whole five.

### Where the misses were, and the half-life

The morning's misses, of the players each named who didn't start:

| Starters | Didn't start | Weren't available | Dressed and sat | Came off the bench | On no list |
| --- | --- | --- | --- | --- | --- |
| Last game's five | 1,976 | 1,003 | 70 | 861 | 42 |
| The projected five | 1,851 | 756 | 106 | 988 | 1 |

The rule did what it was built for: it named 247 fewer players who then weren't available. It lost
half of that back by naming 127 more who played and came off the bench. Those are changes of
lineup that last game's five sees at once and a share of starts over several games sees late.

`swish backtest tune B2 --by five --half-life 1,2,3,5,10 --run morning`, the starters wrong for
each team:

| Half-life of the share of starts | Starters wrong |
| --- | --- |
| 1 game | 0.644 |
| 2 | 0.675 |
| 3 | 0.706 |
| 5, the registry's | 0.752 |
| 10 | 0.825 |

Each shorter half-life was better than the one before, and 1 game was better than 5 by 0.109 in
every resample. The registry now has 1. At that half-life a usual starter is whoever started the
last game he entered, and the games before it only order them: a starter who has been out is still
a usual starter, with the most starts behind him, so he takes his place back from the stand-in when
he can play. That is close to the catalog's own words for B2, "projected starter from the last game
and the injury report". 0.644 wrong is 4.356 of the five right in the morning, against 4.197 for last
game's five.

On the made-up league, whose starters change only when a player is out, 1 game is a little worse
than 5: 4.617 of the five against 4.687. A real season's lineups change, and that is what decides.

### At a half-life of 1 game

`swish backtest starters` over the same season at both cutoffs, with feature set fs_305ec3f8d1bd,
which has the half-life of 1 game:

| Cutoff | Starters | Of the five, started | All five right | Against last game's five |
| --- | --- | --- | --- | --- |
| Afternoon | Last game's five | 4.197 | 46.0% | |
| Afternoon | The projected five | 4.457 | 55.5% | Better on both in 100.0% of resamples |
| Morning | Last game's five | 4.197 | 46.0% | |
| Morning | The projected five | 4.356 | 51.0% | Better on both in 100.0% of resamples |

So the projected five now beat last game's five on both of the design's scores at both cutoffs, and
this part of step 1.3e passes. For the teams missing a regular, the afternoon's five had 4.348 right
and the whole five for 47.2 percent, against 4.076 and 38.5 percent.

What became of the players the projected five named who didn't start:

| Cutoff | Didn't start | Weren't available | Dressed and sat | Came off the bench | On no list |
| --- | --- | --- | --- | --- | --- |
| Afternoon | 1,335 | 422 | 96 | 816 | 1 |
| Morning | 1,584 | 745 | 91 | 747 | 1 |

The morning's players who came off the bench fell from 988 to 747, which is what the shorter
half-life was for. The difference between the two cutoffs is now nearly all availability: the
afternoon's report takes 323 players out of the five who then didn't play.

The chances are still too sure at the top: in the afternoon the players given 90 percent or more,
98.1 on average, started 93.1 percent of the time. A confirmed five settles that before the tip.
For the morning and afternoon it is what uncertain spots and a coach's changes would be for.
