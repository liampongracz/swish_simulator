# Late-game tactics

Decided 2026-12-15, while building step 3.3: what a team does late in a game or a quarter that its
players' rates don't say, as the league does it and as tonight's coach does it more or less. The
code is in `swish.features.late_game`, with its statements in `swish.features.queries`.

**Since scored and kept, without the coach's ratios**: see
[the penalty and the late game in the loop](2026-12-22-the-penalty-and-the-late-game.md). What follows is
as it was built, and versions 2 to 4 are at the end.

## What is built

| Part | The league's table | Each of tonight's teams |
| --- | --- | --- |
| Intentional fouls | In the last two minutes of the fourth quarter or an overtime, the share of chances fouled on purpose, by the offense's margin (down 3, or up 1 to 3, 4 to 6, 7 to 10, 11 to 15) and the seconds left (under 24, 24 to 60, 60 to 120) | `intentional_foul_ratio`, over its chances on defense |
| Milking the clock | In the last five minutes of the fourth quarter or an overtime, with more than a shot clock left, how long a first chance takes over what the same start takes away from the ends of periods, by the offense's margin, 19 at most either way | `clock_milk_ratio`, over its first chances on offense while leading |
| Two-for-ones | In the first three quarters, of the possessions that begin with 28 to 48 seconds left, the share whose first chance ends with 26 seconds or more left, by the seconds left, beside the share the rest of a period's pace gives | `two_for_one_ratio`, over its own such possessions |

## A league model with a coach adjustment

The design has E7 as "a league model with a coach adjustment". Each part is a league table, as of
the latest Monday from this season and last, last season's spots counted for half, and each team
has a ratio: what it did in the table's spots over what the table expected of it there, pulled
toward 1 by k of what was expected (5 to start; for the pace, k usual first chances' seconds).

- **The coach is the team's games under tonight's coach**, from the hand-kept list of who coached
  when (`known_coaches`), so a new coach starts from the league. Where the list has no spell, every
  game of the team counts.
- **A ratio, not an effect in log odds.** Each spot is a handful of events, and a coach either
  fouls more than the league or doesn't. A ratio over the expected count reads directly as "this
  team does it 1.4 times as often", and is 1 with nothing to say.

## What counts as each

- **A foul on purpose is a foul not on a shot the defense commits within 6 seconds of a chance's
  start**, with the offense ahead or the defense ahead by three, in the last two minutes. The feed
  doesn't mark a foul as intentional, and a quick foul is what fouling on purpose looks like.
  A defense ahead by three is in, as teams foul to give
  up two free throws rather than a three; ahead by one or two isn't, as teams rarely do.
- **Milking the clock is a first chance's length against the same start's usual length**, away
  from the ends of periods, so a possession after a made shot is compared with others after a made
  shot. A chance fouled on purpose, one the horn ended and a heave are left out. The table has
  every margin, so the simulator can slow a leading team and speed a trailing one; a team's ratio is
  over its leading chances only, which is what a coach chooses.
- **Garbage time is left out of all three**, by the design's rule: a margin of 20 or more with
  under 8 minutes left, which in the last five minutes is any margin of 20 or more. At first it was
  in, so the widest bands of the pace pooled a 9-point game with a 30-point one whose benches were
  in, and a leading team's ratio took its blowouts. The game state (H1) already gives garbage time
  its own pace, so the two would have overlapped. The pace's widest bands are now 9 to 19 either
  way, and a game in garbage time takes none of E7's pace: H1's is the one. The fouls' margins stop
  at 15 and the two-for-ones are in the first three quarters, so neither changed. A chance that
  began after its period's end, which no clock should give, is left out with them.
- **The table's counts are of chances, each counted once**: `fouled_chances`, `pace_chances` and
  `two_for_one_chances` alike. The shares and ratios count last season's for half; the counts say
  how many chances stood behind them.
- **A two-for-one is a first chance that ends with 26 seconds or more left**, so the other team's
  possession can't run the clock out, from possessions that begin 28 to 48 seconds before the end of
  one of the first three quarters. The table gives beside it the share the pace of the rest of a
  period would have ended that soon, so the simulator can tell a two-for-one from a quick shot. In
  dev, first chances that begin with 36 to 40 seconds left in the first three quarters take about
  9.5 seconds, where one after a made shot takes 15.8 and one after a dead ball 13.7 over a
  season: teams do go for two.

## A first look on dev

As of Monday 16 November 2026: with under 24 seconds left, 63% of chances whose offense led by 1 to
3 were fouled on purpose, and 20% of those whose defense led by 3. First chances in the last five
minutes ran 16% slower than usual with the offense up 4 to 8, 18% slower up 1 to 3, 17% slower up 9
to 19 (12% with garbage time in) and 21% faster down 9 to 19 (17% with it in). With 36 to 40 seconds
left in a quarter, 76% of possessions went for two, where the usual pace gives 40%.

## What to run

Once the stage 3 loop runs: the free throws and possessions of the last two minutes of close games,
the seconds of a possession in the last five minutes by margin, and the possessions at the ends of
quarters, against real ones, with the league's tables alone and with each team's ratio.

## Version 2

On 2026-12-22 the loop came to draw these ([in the loop](2026-12-22-the-penalty-and-the-late-game.md)),
and the table had to say three more things about a foul on purpose: how many seconds into the chance it
comes and how often a defense whose foul gave no free throws fouls again, both by the seconds left, and
how often a chance that wasn't fouled within 6 seconds has a foul not on a shot later, by the margin and
the seconds left. Each cell is pulled toward the average of its row by 20 chances, as the table's others
are. The shares and ratios of version 1 are unchanged.

## Version 3

Scored the next day, the late paces came out 5% too quick at every margin, and the fourth quarter as a
whole too fast. Version 1 had measured a usual chance as half a second longer than it is, by taking the
middle of each whole second when the feed's clock is in whole seconds, and had left out the chances that
began in a period's last minute. Now every pace is over the lengths of all the season's first chances with
more than a shot clock left, to the tenth of a second, each season against its own. The table has a pace
for each of the first three quarters and, by the margin, for the fourth before its last five minutes. With
the ratios comes `coach_weight`, how much of them the possession model uses, which is 0.

Version 4 gives the fourth quarter before its last five minutes two more bands, for margins of 20 or more
either way. Until garbage time begins, with eight minutes left, such a game is counted, and version 3 had
it with those of 9 to 19.
