# Foul trouble

Decided 2026-12-11, for step 2.1c of the minutes and rotation model. The design is in the Minutes
and rotation tab, under "Part 5: game events": a player whose "fouls run ahead of the period, such
as two in the first quarter or four in the third", "is likely benched until the next period, or
until late in a close game", and a sixth foul puts him out. This note says how that is built, what
the design left open, and what is still to come.

The view is `known_fouls` in `swish.features.queries`, the feature E6 in `swish.features.fouls`,
the model `swish.models.foul_trouble`, and the scoring `swish backtest fouls`, in
`swish.backtest.trouble`.

## What is built

**A view of personal fouls (`known_fouls`).** The reader had no play-by-play action in it, only
chances and stints. The view gives each personal foul of a game whose result is known, offensive
fouls included and technical fouls not: who was charged, for which team, in which period and how
long after the tip. It reads `core.events`, which has a rule in the leak check now: no action of a
game whose result wasn't known had happened yet.

**What coaches have done (E6).** A league table, fitted each Monday on the games of this season
and last. Every personal foul of regulation charged to a player on the floor, his first to his
fifth, is counted by which of his it was, the period, and the minutes left in the period (under
3, 3 to 6, 6 or more), with whether he sat: whether he was off the floor two half-minute steps
later. A foul with fewer than two steps left in its period isn't counted. A cell is pulled toward
its foul's and period's share over every time by k fouls (50), and that toward the foul's own.

**In a simulated game (`swish.models.foul_trouble`).** When a player on the floor is charged with
a foul, the simulator reads the chance that he is benched for it and draws. The chance is the
table's share for that foul read against a first foul's at the same point of a period: of the
players who wouldn't have sat anyway, the share who did. A benched player leaves at the next
step and is back for the next period, or in the fourth quarter with `late_minutes` (5) left. From
then the template has him where it would have. His replacement, and a fouled-out player's, is the
first of his stand-ins who is in uniform, off the floor and free to play: the teammates in the
order they have come on for him (B13), pulled toward how alike their positions are.

**The scoring (`swish backtest fouls`).** Each game is followed along the fouls that were called.
First is whether a player sat after his second to fifth foul: the table's share by log loss
against one share for every foul, with the sat and the expected counts for each foul and quarter.
Then the minutes after a foul that runs ahead of the period: the player's minutes in the rest of
the period from the templates alone and with the benching played, beside what he played.

## What the design left open, and what was chosen

- **Counted, not regressed, and the league's.** As with emptying the bench, a table of shares
  with each cell pulled toward its row says what a regression on the same three things would. The
  design fits the policy "for each coach", with the league as its prior. The league's table is
  that prior, and the coach's own adjustment comes with step 2.1e, where the coach enters the
  rotation model.
- **Two seasons and not three.** The catalog gives E6 three seasons. Two seasons have about a
  hundred thousand fouls, the cells that matter have thousands each, and the fit reads the same
  stints the bench's table does.
- **A first foul is the measure of sitting for any reason.** A player is taken off every few
  minutes whatever he has done, so some who sat after a second foul would have sat then anyway. A
  first foul hardly ever benches a player, so its share at the same point of a period is how often
  a player sits there for any reason, and the model benches for a later foul only by what is over
  it. The backtest scores the table's own share, which is what was counted.
- **Which fouls are in trouble is the table's to say.** The design's examples are a second in the
  first quarter and a fourth in the third. Every foul from the second to the fifth in every
  period has a cell, and one that doesn't run ahead of the period comes out near a first foul's
  share and benches nobody. The backtest's minutes are shown for the fouls that do run ahead: a
  second in the first quarter, a third by the half, a fourth by the end of the third, and a fifth
  at any time.
- **Back for the next period.** The design's rule. In the fourth quarter there is no next period,
  and "late in a close game" is `late_minutes`, a tuned number at a starting value of 5, which is
  about where the closing five comes on (step 2.1d). The margin isn't looked at yet: a benched
  player comes back late whatever the score, and a blowout takes the regulars off through the
  bench's own rule.
- **Sat means off the floor a minute later.** Coaches take a player off at the foul's own dead
  ball or the next one. Two steps is long enough for both and short enough that the template's
  own substitutions are few.

## Still to come

- **Lengthening his later spells.** The design has a benched player's "remaining spells
  lengthened toward the budget", so that a starter who sat early plays more later. For now he
  plays what the template gives him once he is back. The backtest's minutes are of the rest of
  the period, which this doesn't touch.
- **Foul trouble out of the templates.** The design's templates "come from competitive stretches
  with no foul trouble". A past rotation in which a starter sat early with fouls is still a
  template as it was played, so a little of foul trouble is counted twice. Garbage time was the
  larger of the two and is out since step 2.1b.
- **The coach's own policy**, with step 2.1e, and a defender in foul trouble fouling less, a
  candidate at stage 3 (H4).

## The numbers

Not run on a real season yet. The command is
`uv run swish backtest fouls --from 2024-10-22 --to 2025-04-13`, after `uv run swish db copy`.
The step is kept if the table beats one share for every foul in 95 percent of resamples of the
game dates, the sat and the expected counts are close for each foul and quarter, and the minutes
after a foul that runs ahead of the period are closer to what was played with the benching than
without it.
