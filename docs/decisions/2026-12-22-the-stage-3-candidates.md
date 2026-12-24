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

**What came of it.** Who guards whom is kept for one thing, who is charged with a shooting foul. The size
mismatch passed on past chances and did nothing for the players' averages in the simulator, so it is
dropped. Familiarity made the chances of new fives worse and is dropped.

The draws are in `swish.models.matchups` and `swish.models.familiarity`, and the scoring in
`swish.backtest.matchups` and `swish.backtest.familiarity`.

They were scored twice. The bar and the versions tried were set down before the first scores, which
dropped familiarity and most of who guards whom, and moved three numbers. What the second would be read
by, and how the anchor would be measured, were set down before it, and the one place this departs from
them is said where it does.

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
- A k of 10,000 is tried for the mismatch in place of 100,000.

What it is read by is as before: 99% of resamples, two seasons of three and the sign. The mismatch passes
on the zone and the make together, with each of its three slopes having its sign in two seasons of three.
Of the seven things a defender does, each that passes at one lean or more goes into the loop at the lean
that does best, and the rest stay the five's together.

**Who was on whom** is told best with `meeting_k` at 500: better than 200 in 99.4% of resamples and than
1,000 in every one. D8's own k did best at 30, the smallest tried, better than 100 in every resample, by
0.0007 in 2.007. It is set to 30. Each step down has gained less than the one before, and nothing smaller
was tried. What follows was scored with it at 100.

**What a defender does** came out as before:

| | lean | change | better in | seasons |
|---|---|---|---|---|
| who fouled | 0.5 | -0.02651 | 100% | 3 of 3 |
| a two at the rim (D1) | 0.25 | -0.00003 | 100% | 3 of 3 |
| a two at the rim (D1) | 0.5 | -0.00004 | 99.8% | 3 of 3 |

The turnover, who stole it, the shooting foul, the three and the make at the rim fail at every lean.

**Who fouled was scored once more** with D8's k at 30, on the same games, with 0.4, 0.6 and 0.75 beside the
three leans set down before:

| lean | against none | against 0.5 | better than 0.5 in |
|---|---|---|---|
| 0.25 | -0.01830 | +0.00844 | 0% |
| 0.4 | -0.02443 | +0.00231 | 0% |
| 0.5 | -0.02674 | | |
| 0.6 | -0.02768 | -0.00094 | 100% |
| 0.75 | -0.02651 | +0.00024 | 23.6% |
| 1 | -0.01708 | +0.00966 | 0% |

0.6 is better than 0.5 in all three seasons, and by about as much with k at 100, so it comes from trying what
lies between a half and all and not from the new k. `fouler_lean` is set to 0.6, which `swish backtest
matchups` tries too since. At a lean of 0.5 a k of 30 is better than 100 here as well, by 0.00023 in every
resample. The games played for the anchor below had the lean at 0.5.

**The size mismatch passes again**, better by 0.00018 in every resample and in all three seasons, and all
three of its slopes have their sign in each. The usual edge was tried in another form too, over the
defenders D8's own shares would expect on a player of his roles, since D8 spreads a player's defenders over
the five more than the matchup box score does. That came to 0.00011, so the box score's usual edge is
the better one, and the other is not in the code.

## The players' anchor

The anchor moves each player so that what he averages lands on stage 1's line, his threes and turnovers all
the way and his points half of it. That line knows nothing of who guards him, so the anchor could take back
what the mismatch adds to his average. It was measured on every 20th game of 2024-25 (62 of them) at the
afternoon's cutoff, 2,000 plays each with the mismatch on and off, the anchor on and off, on two seeds. For
players with 10 minutes or more, the share of what the mismatch adds that the anchor leaves is the slope
of one on the other, with the other seed's in place of a run's own noise.

- **At its real size the mismatch can't be seen.** It moves a player's average by about 0.03 points and 0.007
  threes, less than 2,000 plays can tell, so the share left came out anywhere from -6 to 7.
- **Five times as strong, the anchor leaves his points and takes back his threes.** 0.63 of the points were
  left (0.12 to 1.68) and -0.21 of the threes (-0.52 to 0.09), which is what an anchor on half the points
  and all of the threes should do.
- **With the anchor on, the averages got no closer to what the players had.** The change in how far they
  missed by, at its real size, where the misses are about 4.8 points and 0.95 threes:

| | points | better in | threes | better in |
|---|---|---|---|---|
| the anchor off | -0.004 | 84.5% | -0.001 | 72.9% |
| the anchor on | +0.016 | 4.1% | -0.001 | 80.7% |

With the other form of the usual edge there was a small gain with the anchor off, 0.008 points (97.9%) and
0.003 threes (99.9%), and none with it on, +0.009 points (15.6%) and -0.001 threes (72.4%).

**So the mismatch is dropped.** The plan asks that a candidate still helps with the anchor on, and this one
does nothing there for a player's threes and, if anything, harm to his points. It would cost time on every
play and a feature to keep up for that. Its scoring stays in `swish backtest matchups`, so it can be taken up
again. To check it closer would take a good deal more than 2,000 plays a game, as what it does is smaller
than their noise.

**Who is charged with a foul doesn't meet the anchor**, which moves no player's fouls. On the same games it
moved how far the average fouls missed by -0.0002, better in 54% of resamples, so it neither helps nor
harms the averages. What it changes is which player has the foul when a given one has the ball, which is
what the draws scored.

## In the loop

- **One layer, `matchups`.** Which of the five is charged with a shooting foul leans to the one likelier to be
  on the shooter, by `fouler_lean`, 0.6, among the five on the floor at that moment. How many fouls there are
  is still the five's together, as is everything else they do. It draws no number of its own, so with it off
  a run is what it was number for number, and with it on the first chance to differ is the first with a
  shooting foul.
- **The two at the rim stays the five's**, though it passed, which is where this departs from what was set
  down. It gained 0.00004, a quarter of what the size mismatch did, and the mismatch did nothing in the
  simulator that could be seen. It wasn't run there by itself.
- **`mismatch` and `familiarity`** were declared with the layers in 4.1 and move nothing.
- **What it costs** is too little to measure: 1,000 plays of the made-up game took 5.8 seconds with it and
  6.0 without. Who is on the shooter is worked out only for the chances with a shooting foul.

## How they are scored

    swish backtest matchups --from 2022-10-18 --to 2025-04-13
    swish backtest familiarity --from 2022-10-18 --to 2025-04-13

Every regular season game of the three seasons, each from what was known at the run's cutoff. Heaves and
garbage time are left out. `--workers` walks the dates side by side.

A shooting foul is scored by what the try was worth and not by its zone, as a fouled miss has no zone on
file: each zone's chance of a foul, by how often a try worth that comes from it.
