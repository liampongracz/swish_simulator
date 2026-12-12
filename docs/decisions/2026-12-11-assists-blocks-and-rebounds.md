# Assists, blocks and rebounds

Decided 2026-12-11, while building step 2.2c: who is credited beside the shooter of a field goal
attempt. Whether a make was assisted and by whom, whether a miss was blocked and by whom, and who
got the rebound, each from the players' own shares. These are the choices the design left open.
The code is in `swish.features.shares`, `swish.models.shares` and `swish.backtest.draws`. It builds
on [player offense rates](2026-12-11-player-offense-rates.md) and
[shooting fouls and free throws](2026-12-11-shooting-fouls-and-free-throws.md).

**Nothing here has been run on real seasons yet.** Every k and half-life is a starting value. What
to run is at the end.

## What is built

| Feature | What it gives each rostered player | Read by the draw |
| --- | --- | --- |
| C4 Assisted share | `<zone>_assisted_share`: the share of his makes from each zone that were assisted | Whether a make is assisted |
| C9 Assist rate | `assist_rate`: his assists over his teammates' makes while he was on the floor | Who passed |
| C10 Offensive rebounding | `offensive_rebound_share`: his offensive rebounds over his team's rebounded misses while he was on the floor | The rebound |
| D6 Defensive rebounding | `defensive_rebound_share`: the same on defense | The rebound |
| D3 Blocks | `<zone>_block_rate`: his blocks over the opponents' misses from a zone while he was on the floor, for the rim, the paint, midrange and the threes as one | Whether a miss is blocked, and by whom |

All five enter at stage 2. The league's numbers come with them: its assisted share by zone and its
block rates by zone as tables, and as values of the game its assist rate, its rebounding share for
a player on each side, and the share of rebounds credited to each side as a team.

## A share is for each opportunity on the floor

The catalog words C9, C10 and D6 as shares "while on the floor", and D3 as blocks "per opponent
attempt while on the floor". A chance has the five on each side at the shot, so each is counted
exactly:

- **C9** over the makes of his teammates while he was on the floor. His own makes aren't his to
  assist. The league's rate is its assisted makes over four times its makes, as each make has four
  teammates of the shooter on the floor.
- **C10 and D6** over the missed field goals that somebody rebounded while he was on the floor on
  that side. A team's rebounds are among them. A miss the period ended on has no rebound and isn't
  one. The league's share for a player is a fifth of what the side's players got between them.
- **D3** over the opponents' misses from the zone while he was on the floor. The league's rate is
  its blocks over five times its misses.

**Blocks are for each miss, where the catalog has each attempt.** The possession model draws the
make first and then whether the miss was blocked, so the rate the draw needs is for a miss. A rate
for each attempt would have to be divided by the chance of a miss, which differs by shooter.

**The context-neutral fit of the design isn't built for these.** The design asks that C9, C10 and
D6 be "fitted as a player strength in a model of which player on the floor gets the event", as C1
is. Counting over the opportunities on the floor already does part of that: a reserve's share is
of the makes and misses he was there for. What it leaves is who he shared them with: a center
beside another center gets fewer rebounds than his share says. The fit is worth trying once the
counted shares have a score to beat, and it would give its strengths under the same names.

## What is counted

Field goal attempts, as the other rates count them: heaves and garbage time left out, the
preseason left out, the playoffs counted with the regular season.

- **The rebound of a missed free throw isn't here.** The design has it as its own case. The
  shares are of the rebounds of missed field goals, and so is the draw's score.
- **C4, C9, C10 and D6 read this season and last**, in two layers as the other rates are: this
  season's share, the newest games counting most, is pulled toward last season's by k, and last
  season's toward the league's by `prior_k`. The catalog's priors, the role for C4 and size for
  the rebounding shares, wait with the role and size priors of the other stage 2 rates.
- **C4 has no half-life.** The catalog has it by the season.
- **D3 reads three seasons as one tally**, with a half-life of 80 of the player's own games and
  each offseason counted as 20 more, as accuracy (C3) is read. Each zone has its own k: 150
  misses at the rim, 250 in the paint, 500 from midrange and 2,000 for the threes, which are
  seldom blocked. The catalog's prior, height and wingspan, waits too.
- **The league's numbers are as of the latest Monday**, over the same seasons as the players'.

The design's candidates aren't built: the shooter's own rate of being blocked (D3), a lower share
of his own missed threes for the shooter (C10), and box-outs as a prior (D6).

## The draws

`swish.models.shares` gives three draws, each from the shares alone:

- **The assist.** A make is assisted with the chance the shooter's assisted share from the zone
  gives (C4). Who passed is drawn among his four teammates: a teammate's chance is his assist rate
  (C9) over the four's sum. With four teammates of the league's rate, each is as likely as
  another.
- **The block.** A defender's chance of blocking a miss is his own rate for the zone (D3), and the
  five's sum is the chance that it was blocked at all. A lineup with a shot blocker in it blocks
  more, with nothing fitted for it. The sum is held under 95 percent.
- **The rebound.** One draw among twelve: the five on offense, the five on defense and each side
  as a team. Each player's share on his side is a strength, each team's is the league's share for
  it, and a chance is a strength over the sum of the twelve. With the league's shares the twelve
  add up to 1 and the offense gets the rebound as often as the league's do. A big man on defense
  lowers every other chance, the offense's among them, so the lineups decide how often the
  offense gets one with nothing fitted for it. That is the start the design gives the draw:
  "rebounding strengths on both sides (C10, D6)". Crashing (E3), size (F5), the zone and whether
  the miss was blocked move it in later steps.

A team's share of the rebounds is the league's for every team. About one rebound in ten is
credited to a team, as the design has it.

## The score

`swish backtest draws` gains three lines, each by log loss against the league's shares:

- **Assist**: of each make, whether it was unassisted or which of the four teammates passed.
- **Block**: of each miss, whether nobody blocked it or which of the five defenders did.
- **Rebound**: of each rebounded miss, which of the twelve got it.

Beside them it sets what was expected against what happened: the share of makes assisted by zone,
the share of misses blocked by zone, who the rebounds went to (a player on offense, the offense as
a team, a player on defense, the defense as a team), and for the passer and the rebounder how
often a player given a chance in each band was the one.

A make or a miss whose shooter, passer, blocker or rebounder wasn't among the five of his side at
the shot is left out and counted. The three are scored wherever the league has a share for every
zone, whether or not the game has the league's rates for the first seven draws.

`swish backtest tune` takes `--draw assist`, `--draw block` and `--draw rebound` for these five
features, and builds only them. The first seven draws are tuned with only their six.

The design's other test of this step, player rebounds and assists against stage 1, needs simulated
games. It waits for the simulator to read these shares.

## What to run

From `swish_sim`, after `uv run swish db copy`:

```
uv run swish features leaks --at "2025-01-15 17:00" --stage 2
uv run swish backtest draws --from 2024-10-22 --to 2025-04-13
```

The leak check should say no feature changed. The backtest's first seven lines should be what they
were. The three new lines should show the players' shares below the league's, the rebound by the
most: who rebounds is the surest thing a player's own numbers say. The block may win by little,
as most misses aren't blocked whoever defends. In the second table, the share of rebounds that
went to a player on offense should be close under both versions, and the passers and rebounders
given the highest chances should be credited about that often.

Still to do: tune each half-life and k by this score on 2022-23 to 2024-25, try the fit of
strengths across the league for C9, C10 and D6, and check rebounds and assists per game against
stage 1 once the simulator reads these shares.
