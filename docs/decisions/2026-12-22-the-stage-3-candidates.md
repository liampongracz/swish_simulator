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

**Not scored on real seasons yet.** The bar and the versions tried are set down here before the scores.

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
  1,000, 30,000 and 100,000 are tried.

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

## How they are scored

    swish backtest matchups --from 2022-10-18 --to 2025-04-13
    swish backtest familiarity --from 2022-10-18 --to 2025-04-13

Every regular season game of the three seasons, each from what was known at the run's cutoff. Heaves and
garbage time are left out. `--workers` walks the dates side by side.

A shooting foul is scored by what the try was worth and not by its zone, as a fouled miss has no zone on
file: each zone's chance of a foul, by how often a try worth that comes from it.
