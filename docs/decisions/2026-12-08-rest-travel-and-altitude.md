# Rest, travel and altitude

Decided 2026-12-08, while building baseline step 1.6: travel (G2), altitude (G3), and what they and
rest (G1) add to a game's margin and total. The design gives each feature a line in the Features
tab. These are the choices it left open. The code is `swish.features.game_context`,
`swish.models.conditions`, `swish.models.baseline` and `swish.backtest.baseline`.

**None of the three effects is kept.** On 2024-25 none passed the rule, so `effects` is 0 for G1,
G2 and G3 and the baseline's margin and total are what the roster adjustment gives. The conditions
themselves are still in the context. What the season showed is under "On real seasons" at the end
of this note.

## What the design asks for

- G1: "days of rest, back-to-back and three-in-four flags, and games in the last seven days, for
  each team". "Tired teams shoot slightly worse and coaches trim minutes; effects are fitted on
  margin, pace and accuracy."
- G2: "miles from the previous game and time-zone change, with eastward and westward moves kept
  separate". "Tested as a small drag on accuracy and margin after long trips and body-clock shifts;
  kept only if backtests confirm it."
- G3: "venue elevation for the visiting team, measured against its home arena and the venues it
  played at in the last three days, which matters in Denver and Utah". "Kept only if backtests
  confirm it."
- Step 1.6 is "small adjustments for rest, travel and altitude", scored by the "gain in margin and
  total error; each is expected to be small".

## What each team comes into a game with

- **Rest (G1)** is as it was: the days since the team's last game, whether this is the second night
  of a back-to-back, whether it is the third game in four nights, and its games in the seven days
  before.
- **Travel (G2)** is three numbers: how far the team came from the arena of its last game, in
  thousands of miles, and the hours tonight's clock is ahead of that arena's (`hours_east`) or
  behind it (`hours_west`). They are the schedule's own `travel_miles` and `tz_shift_hours`. A team
  with no game before this one, or an arena the database can't place, has none of each.
- **Altitude (G3)** is one number: how many thousands of feet higher tonight's arena is than the
  team is used to. A team is used to its own arena, or to the highest arena it has played at in the
  three days before if that is higher. So a team at home has gained nothing, and neither has a team
  on its second game in Denver in three days. A team's own arena is the one most of its home games
  of the season are at, by the schedule.
- **The design's further candidates for travel aren't built**: road games in a row, and the first
  home game after four or more on the road. They wait on what the three above show.

## What a condition is worth

- **Each condition has two effects**: what one of it adds to the points a team scores for each 100
  possessions, and what it adds to the points the team allows. A margin and a total both follow
  from those. The conditions are the back-to-back and the third game in four nights (G1), a
  thousand miles, an hour east and an hour west (G2), and a thousand feet gained (G3).
- **They are fitted in two steps, over three seasons.** First each team's points for each 100
  possessions in each game are set against what the teams and the arena say of them: the league's
  rate, the team's offense that season, the opponent's defense, half the home edge either way and
  half the arena's own. The pulls are those the team ratings and home court start with. What is
  left of each game is then fitted on the conditions of the two teams.
- **Why two steps and not one.** The baseline's ratings and its home edge are fitted without the
  conditions, and the baseline adds the conditions on top. What belongs on top of ratings fitted
  that way is what those ratings leave unexplained. One regression with everything in it would
  give the conditions more, and take it from ratings the baseline doesn't use. Altitude is the
  plain case: nearly all of it is at two arenas, and home court (G4) already gives each arena an
  edge of its own. Fitted together, height would take the whole of Denver's edge, and the baseline
  would then count it again in G4's.
- **All six conditions are in one fit**, so that a long trip isn't credited with what the second
  night of a back-to-back did. Each feature gives only its own effects, pulled toward none by its
  own k. In its fit the other features' conditions have a fixed pull of 100 games. So tuning one
  feature's k moves that feature and no other.
- **A condition is counted from what is usual.** A team's rating is over all its nights, some of
  them second nights, and the home edge is over visitors who had mostly travelled. So the ratings
  already hold the usual amount of each condition. The fit takes the league's average of each
  condition from every game, for a team at home and for a team away, and each feature gives those
  two averages with its effects. A team is then moved only by how far tonight is from usual: the
  second night of a back-to-back counts for a little less than the whole effect, and a rested team
  is a little above its rating. Without this the baseline would lower every tired team from a
  rating that is already lowered for its tired nights, and its totals would drift low.
- **A team at a neutral site is counted as away.**
- **The effects are refitted each Monday** on the games before it, like the team ratings.
- **Pace is left out.** The design names margin, pace and accuracy. The effects here are on points
  for each 100 possessions, which is where accuracy shows. A team's pace on a tired night isn't
  moved. It can be added as a third effect if the total's error on those nights asks for it.

## How the baseline uses them

`swish.models.conditions` gives each team a shift tonight: the sum over its conditions of the
effect times how far tonight is from usual. The baseline adds it to the team's offense and defense
after the roster shift. A feature with `effects = 0` in its entry gives each team's condition and
no effect, and moves nothing.

Minutes aren't touched here. That coaches trim minutes on a tired night is rest's part in the chance
of playing (A4) and the workload share (B10).

## How it is scored

`swish backtest baseline` now builds the margin and the total up a step at a time: the team anchors,
the roster adjustment, then the effects of rest, of travel and of altitude, each compared with the
step before it on the same games. The last step is the baseline. The same is shown for the games in
which a team was on the second night of a back-to-back, had come 1,000 miles or more, or was 3,000
feet or more above what it is used to, since each effect moves few games by much.

The rule is the one every step has had: an effect is kept if its step is better than the one before
in 95 percent of resamples on its own games, on the margin or the total, and not worse overall on
either. One that isn't has `effects` set to 0, and the feature stays for the model after the
baseline to try.

`swish backtest tune G1 --k 30,100,300,1000` tries other pulls, and the same for G2 and G3.

## What to watch for

- **Rest that works through who sits.** Part of what a back-to-back costs a team is that its
  regulars sit. The roster adjustment already moves a team for a player whose chance of playing is
  low, and the effect fitted here is of the night as a whole, resting players included. The rest
  step comes after the roster adjustment, so it is judged by what it adds to that. If it adds
  nothing, this is the likely reason, and a larger k or none is the answer.
- **Miles and hours move together.** A long trip crosses time zones, so the three conditions of
  travel say nearly the same thing and their separate effects are poorly told apart. Travel's k
  starts at 500 for that, five times the others'. The backtest judges travel as a whole.
- **Altitude is two arenas.** With only Denver and Utah high, a thousand feet is hard to tell from
  those two arenas' own edges. A few visitors arrive already used to the height, and they are what
  separates the two.

## On made-up games

In the tests, ten weeks of a six-team season are made with an effect planted and no noise, and
fitted with nearly no pull.

| Planted | Found |
| --- | --- |
| A back-to-back: 3.0 fewer scored, 2.0 more allowed | 2.86 fewer, 1.88 more |
| A thousand miles: 1.0 fewer scored, 0.5 more allowed | 1.08 fewer, 0.51 more |
| An hour east: 1.0 fewer scored, 0.5 more allowed | 0.92 fewer, 0.41 more |
| A thousand feet gained: 0.6 fewer scored, 0.4 more allowed | 0.40 fewer, 0.24 more |
| Nothing | Nothing, to the last decimal |

What isn't found is in the ratings of the teams that had more of the condition, where the baseline
has it too. Altitude loses the most, since Denver is the only high arena of the six.

## On the made-up league

Nothing of rest, travel or altitude was planted in the made-up league's scores, and its schedule is
drawn at random: nearly half of its teams' nights are second nights of a back-to-back, and a
visitor has come 1,500 miles on average. So two weeks of it say what fitting noise costs, and that
the steps run. Over 107 games, with three seasons behind the fit, each step against the one before:

| Step | Margin | Better in | Total | Better in |
| --- | --- | --- | --- | --- |
| Rest effect, k 100 | +0.141 | 7.6% | -0.003 | 59.9% |
| Travel effect, k 500 | +0.063 | 10.9% | -0.000 | 52.0% |
| Altitude effect, k 100 | -0.000 | 57.6% | +0.021 | 15.2% |

A margin's spread in that league is 21 points, so none of these is far from nothing. With travel's
k at 100 its step cost 0.125 on the margin: the fit there gave a thousand miles 1.1 more points
scored and an hour east or west 0.7 fewer, which is the three conditions of travel being told apart
badly. That is why travel's k starts at 500.

## On real seasons

`swish backtest baseline --from 2024-10-22 --to 2025-04-13` in dev on 2026-12-08, at the afternoon
cutoff, with feature set `fs_85ffc997cfd3`: 1,230 games on 163 dates. Each step's mean absolute
error, with its difference from the step before and the share of resamples of the dates in which it
was the better.

All 1,230 games:

| Step | Margin | Against the step before | Total | Against the step before |
| --- | --- | --- | --- | --- |
| Team anchors | 11.093 | | 14.614 | |
| Roster adjustment | 10.846 | -0.247, 99.5% | 14.535 | -0.080, 83.3% |
| Rest | 10.812 | -0.034, 83.2% | 14.551 | +0.016, 5.0% |
| Travel | 10.809 | -0.003, 73.4% | 14.578 | +0.027, 2.9% |
| Altitude | 10.832 | +0.023, 2.7% | 14.583 | +0.004, 0.1% |

Each effect on its own games:

| Effect | Its games | Margin against the step before | Total against the step before |
| --- | --- | --- | --- |
| Rest | 379 with a team on the second night of a back-to-back | -0.147 (-0.335 to +0.027), 91.2% | +0.001 (-0.047 to +0.046), 47.9% |
| Travel | 397 with a team that had come 1,000 miles or more | +0.002 (-0.015 to +0.019), 42.0% | +0.069 (+0.005 to +0.133), 3.9% |
| Altitude | 75 with a team 3,000 feet or more above what it is used to | +0.364 (+0.053 to +0.672), 3.1% | +0.071 (+0.039 to +0.102), 0.0% |

**None passes, and all three are switched off.**

- **Rest** is the near miss. The margin is better on the back-to-back games by 0.147, but in 91.2
  percent of resamples and not 95. Overall it is
  better in 83.2 percent, and the total is worse by 0.016 in 95 percent. The harm to the total is
  outside the back-to-back games, where it is level: an effect counted from what is usual moves
  every other game a little the other way, and so does the third game in four nights.
- **Travel** does nothing for the margin, overall or on its own games, and makes the total worse on
  both. On its own games the total's bias goes from -2.572 to -2.877: the effect lowers a total
  that was already too low.
- **Altitude** makes the margin worse by 0.364 on its 75 games. The margin there was already 2.5
  points too far toward the home team after travel, and altitude makes it 4.2. The likely reading
  is that home court by venue (G4) has Denver's and Utah's edge already, and that what three
  seasons of the ratings' misses said of height was those two arenas' own edge, counted again. It
  is what "Altitude is two arenas" above warned of.

**What is left open:**

- Rest with a stronger pull, or as the back-to-back alone without the third game in four nights.
  `swish backtest tune G1 --set effects=1 --k 100,300,1000` lists the first against the registry's
  setting, which now has no effect. One season is 379 back-to-back games, so three seasons would
  say more than a finer k.
- The total is 1.6 points too low after the roster adjustment, and 2.5 or more in the games after
  long trips. That is the roster adjustment's and the anchors', not this step's, and is still to be
  traced.
