# The stage 3 candidates, scored on the draws first

Decided 2026-12-22, building part 4.4 of the post-pricer roadmap (the simulator's step S6). Step 3.4 of
the possession model has three candidates: who guards whom (D8), the size mismatch it makes (F6), and how
long a five has played together (F7). What the features give is in
[matchups and familiarity](2026-12-15-matchups-and-familiarity.md).

Each is scored on the draws of past chances before any of it goes near the loop, against everything stage
2 has of the ten players, the two teams and the crew. The bar is higher than for the rest of stage 3:
better in 99% of 2,000 resamples of the dates, in at least two seasons of three, and with the sign its
purpose says. One that fails is dropped in the registry. One that passes goes into the loop, and is then
checked with the players' anchor on and off, since the anchor pulls each player's average back toward a
line that doesn't know who guards him.

The draws are in `swish.models.matchups` and `swish.models.familiarity`, and the scoring in
`swish.backtest.matchups` and `swish.backtest.familiarity`.

They were scored twice. The bar and the versions tried were set down before the first scores, which
dropped familiarity and most of who guards whom, and moved three numbers; what the second would be read
by was set down before it, under "The second scoring".

## Who guards whom

- **On the floor, a defender's chance doesn't go with how much he plays.** D8's table has each defender's
  chance over a whole game, so a starter with 45 possessions a game has three times the chance of a
  reserve with 15. With both on the floor that is no longer true. The table's chances are divided by the
  possessions each guards in a game before the five's are scaled to add to 1.
- **A defender the table lacks**, as he guarded nobody this season or last, has what his shares against
  the player's roles come to on the same scale.
- **The five keep the size of their effect.** The steals, fouls and deterrence of a five were fitted as
  sums. The one on the shooter in place of the sum would be a fifth of it. So each of the five counts a
  number of times that adds up to 5: once each at stage 2, and at a lean of 1 five times his chance of
  being the one on the shooter. Leans of 0.25, 0.5 and 1 are tried.
- **Who is credited leans the same way.** If a turnover against a player goes with the steals of the one
  guarding him, so does whose steal it is. The plan named the turnover, the foul and the three. The
  credits are scored beside them, as the steals and fouls of a defender are props of their own.
- **The rim is judged by itself.** Keeping shots from the rim, and off them once there, may be the work of
  whoever helps and not of the man on the shooter, so D1 and D2 can stay the five's while the others lean.
- **Who was on whom is scored too**, from the matchup box score: over the chances a player was on the floor
  for, the average chance of each defender, against the possessions each really guarded him for. This is
  what `k` and `meeting_k` are chosen by, as it is the question they answer.

## The size mismatch

- **The edge is worked out for the five on the floor**: the shooter's height less each defender's by his
  chance of being the one on him, less the edge the shooter usually has. A switch or a substitution moves
  it, where the feature's own number is one for the whole game.
- **What is usual has to come from the same place** (since the second scoring). The matchup box score has a
  center guarded by the other center more often than D8's shares do, which give every one of the five a
  part of him. So over D8's defenders a center has an edge above the box score's usual one on most
  nights, and a guard one below, with nobody small or tall on the floor. His usual edge is now his height
  less that of whoever D8's own shares put on players of his roles across the league. The slopes are
  still fitted on the box score alone, each game's edge against the player's own usual one in it.
- **It is added to what the five on offense do**, on top of the defenders' own effects, the usage load,
  spacing and creation. The slopes were fitted against the shooter's own rates alone, so part of what they
  hold may be the defenders' own effects at the rim. Scored on top of those, only what is new counts.
- **The slopes read two seasons of shots**, several hundred thousand, so a k of 1,000 hardly pulls them.
  1,000, 30,000 and 100,000 were tried.

## Familiarity

- **F7 gave counts and no effect, and version 2 gives both.** The slopes are fitted each Monday beside the
  usage load's and spacing's, for the same five things and in the same way: how a player did in fives more
  and less familiar than he usually had that season, on top of his own rate, with the load's and
  spacing's parts in.
- **Two numbers of a five**: the average over its ten pairs of the log of 1 plus their possessions together,
  and the log of 1 plus its own. The pairs' slope is fitted first and the five's on what is left, as the
  two go together, and every five but a season's first has some of the first.
- **Each past game's five is as it was before that game**, so a slope isn't read from possessions that
  hadn't happened.
- **It is judged on the new fives**, those with fewer than 50 possessions together this season at both
  ends, as the design asks, by the log loss of a chance as a whole. Every five is scored beside them.
- **Only the offense's five is in it.** A five that defends better for knowing each other would show in the
  other team's chances. The purpose in the registry is about the points a five scores, and the design's
  test is of the lineup effects, which are the offense's.

## The first scoring

On all 3,690 regular season games of 2022-23 to 2024-25, in log loss, where less is better. The last
column is how many of the three seasons were better.

**Familiarity is dropped.** On the new fives, a chance as a whole:

| k | change | better in | seasons |
|---|---|---|---|
| 1,000 | +0.00010 | 0.0% | 1 of 3 |
| 30,000 | +0.00008 | 0.0% | 1 of 3 |
| 100,000 | +0.00006 | 0.0% | 1 of 3 |

Most of it is the two at the rim: the slope says that a familiar five takes fewer, and it doesn't. Makes at
the rim are better over every five, in all resamples and seasons, and on the new ones in 85% of
resamples, which isn't enough.

**Who was on whom is well told**, 2.051 against 2.109 with any of the five alike, better in every
resample. `meeting_k` was best at 200, the largest tried, and better than the 50 it had in every resample.
On every 20th game (186 of them) 200 came to 2.0075, 500 to 2.0074, 1,000 to 2.0126 and 3,000 to 2.0202,
against 2.0486 at 50. 200 and 500 can't be told apart, and as elsewhere the larger is taken, 500. A
defender's own k was best at 100, the smallest tried, and is set to it.

**What a defender does is mostly not on the player he guards.** The best lean of each, of the three:

| | lean | change | better in | at 99% |
|---|---|---|---|---|
| a turnover (D4) | 0.25 | +0.00001 | 15.8% | no |
| who stole it | 0.25 | +0.00889 | 0.0% | no |
| a shooting foul (D7) | 0.25 | +0.00003 | 0.0% | no |
| who fouled | 0.25 | -0.01637 | 100% | yes |
| a three (D5) | 0.25 | -0.00000 | 50.2% | no |
| a two at the rim (D1) | 0.25 | -0.00004 | 99.9% | yes |
| a make at the rim (D2) | 0.25 | +0.00000 | 30.5% | no |

A steal doesn't go with the matchup at all: a defender with a 65% chance of being on the player who lost the
ball has 20% of the steals, as any of the five has. A steal is as often the work of whoever is in the passing
lane. A foul on the shooter is the work of whoever is on him, and yet how often there is one goes with the
five's rates together.

**The size mismatch passes**, at a k of 1,000: the zone by 0.00014 and the make by 0.00003, 0.00017 together,
better in 100%, 99.5% and 100% of resamples and in all three seasons. But one slope had the wrong sign: a
two at the rim, which should go up with the edge, had +0.0043, -0.0019 and -0.0026 for each inch in the three
seasons, on about 14 games of each. The three and the make at the rim had theirs in all three.

## The second scoring

The size mismatch and the leans were scored with `meeting_k` at 50, and at 200 on every 20th game the
mismatch gained 0.00008 in place of 0.00014, and who fouled was best at a lean of 0.5. So they are scored
again on every game, with what the first scoring moved:

- `meeting_k` is 500 and D8's k is 100, each with a value tried on either side of it.
- The size mismatch has no slope for a two at the rim (F6, version 2). Its purpose says now that a make
  elsewhere should go up with the edge too, which was written before its slope was looked at.
- A player's usual edge is as D8 would have it, for the reason under "The size mismatch". This is a
  change of what the plan asked for, and it wasn't prompted by a score. The mismatch is scored with the box
  score's usual edge too, at the registry's k, and that one is taken if it does better.
- A k of 10,000 is tried for the mismatch in place of 100,000.

What it is read by is as before: 99% of resamples, two seasons of three and the sign. The mismatch passes
on the zone and the make together, with each of its three slopes having its sign in two seasons of three.
Of the seven things a defender does, each that passes at one lean or more goes into the loop at the lean
that does best, and the rest stay the five's together. The turnover, the steal, the shooting foul and
the three would have to turn around to pass.

## In the loop

- **Two layers**, `matchups` and `mismatch`, each switched off by its name. `familiarity` was declared with
  them in 4.1 and moves nothing. Neither draws a number of its own, so with both off a run is what it was
  number for number, and with one off the draws before a foul are the same.
- **`matchups`** leans two draws to the one likelier to be on the shooter: which of the five is charged with
  the foul, by `fouler_lean`, and what the five do to his twos at the rim, by `rim_lean`. How many shooting
  fouls there are is still the five's together, as is everything else they do.
- **`mismatch`** adds the edge in inches times its slopes to what the five on offense do, for a three in the
  half court and for the makes, with the ten that are on the floor at that moment.
- **What it costs**: 1,000 plays of the made-up game take about 9% longer, some 3 seconds on 10,000.

## The players' anchor

The anchor moves each player so that what he averages lands on stage 1's line, his threes and turnovers all
the way and his points half of it. That line knows nothing of who guards him, so the anchor takes back some
of what the mismatch adds to his average, and leaves what it does from one five to the next. How much is
measured like this, on every 20th game of 2024-25 with 2,000 plays each, at the afternoon's cutoff:

- Eight runs of each game: `mismatch` on and off, with the anchor on and off, on two seeds.
- For each player with 10 minutes or more on average, what the layer adds to his points and to his made threes
  with the anchor off and with it on.
- The share that is left is the slope of the second on the first. A run's own noise would pull it down, so
  what the layer adds with the anchor off on the other seed stands in for it: the covariance of that with
  the change with the anchor on, over its covariance with the change with the anchor off.
- Beside it, how far the players' average points and threes were from what they really had in the four
  settings, and the same for their fouls with `matchups` on and off, which the anchor doesn't touch.

## How they are scored

    swish backtest matchups --from 2022-10-18 --to 2025-04-13
    swish backtest familiarity --from 2022-10-18 --to 2025-04-13

Every regular season game of the three seasons, each from what was known at the run's cutoff. Heaves and
garbage time are left out. `--workers` walks the dates side by side.

A shooting foul is scored by what the try was worth and not by its zone, as a fouled miss has no zone on
file: each zone's chance of a foul, by how often a try worth that comes from it.
