# Emptying the bench

Decided 2026-12-11, for step 2.1b of the minutes and rotation model. The design is in the Minutes
and rotation tab, under "Part 5: game events": in a blowout "the team empties its bench. Regulars
leave and don't return unless the margin closes", and the moment is predicted "from the margin
and the time left, separately for the leading and the trailing team". This note says how that is
built, what the design left open, and what is still to come.

The feature is B9 in `swish.features.rotations`, the model `swish.models.benching`, with the
restating of the templates in `swish.models.rotation`, and the scoring `swish backtest benching`,
in `swish.backtest.benching`.

## What is built

**When benches have been emptied (B9).** A league table, fitted each Monday on the games of this
season and last. In each game a team's regulars are the five who played in it with the most
minutes a game over the team's last 10 games. The team emptied its bench at the half-minute step
from which none of them was on the floor again, where that was in the second half with the team
15 points or more ahead or behind. Every step of the second half with the margin that large, up
to the one the bench was emptied at, is a step at which it could have been. The table is the share
of those steps at which it was, for a team leading and for one trailing, by the margin (15 to 19,
20 to 24, 25 to 29, 30 or more) and the minutes left (under 2, 2 to 4, 4 to 6, 6 to 9, 9 to 12,
12 to 18, 18 or more). A cell is pulled toward its margin's share over every time by k steps (50),
and that toward the side's own.

**In a simulated game (`swish.models.benching`).** At each step, for each team with its regulars
still on, the simulator reads the chance from the table at the team's margin and the step, and
draws. From that step the team plays its bench five in place of its template's five. Where the
margin falls under `margin_closes` (10) the template's five comes back, and the bench can be
emptied again. `stepped` does this for many games at once. Tonight's regulars are the five in
uniform with the most minutes by stage 1, and the bench five the five with the fewest of the rest.

**Garbage time out of the templates.** A team's library now says, for each rotation, the step its
bench was emptied at. Before the templates are made, such a rotation is restated as a game still
to be won: it is its own up to that step, and from there on the nearest of the team's games in
which the bench wasn't emptied, one with the same starters before any other. A template's budget
is restated the same way. Stage 1's minutes are for games as they went, so each player's minutes
go up or down by what garbage time has done to his nights in the team's rotations, and his chance
of entering is multiplied by the share of the games he entered that he would have entered had
none been decided. A player who has come on only with the game decided doesn't enter a template.
He enters when the bench is emptied.

**The scoring (`swish backtest benching`).** Each game is followed along the margin it was played
to. First is the chance of emptying the bench at each step at which a team could have, by log
loss against one chance for every step, with how often a bench was expected to be emptied and how
often it was, by the side and the margin and by the minutes left. Then the fourth quarter: log
loss on who is on the floor from the templates alone and from the templates with the bench
emptied along the margin, and the regulars' minutes in the quarter under each, beside what they
played, by how far apart the teams were as the quarter began.

## What the design left open, and what was chosen

- **Counted, not regressed.** The moment is predicted from three things, the side, the margin and
  the time left, and two seasons have a step at risk for every cell many times over. A table of
  shares with each cell pulled toward its row says the same as a regression with every
  interaction in it, and is read by the simulator with one lookup. Each team's coach is not in it:
  the coach's adjustment is step 2.1e's.
- **The margin at a step is the scoreboard's as the last possession before it began.** The stints
  say the margin only where somebody was substituted.
- **Regulars are counted two ways.** In past games, by minutes a game over the team's last 10
  games among those who played, which needs nothing but the stints. Tonight, by stage 1's minutes
  among those in uniform, which is the design's "top five active players by baseline minutes".
  The backtest marks the moment with tonight's regulars, so it also says how well the two agree.
- **The moment is the last regular's leaving.** A coach takes his starters off one or two at a
  time over a few minutes. The table marks the step the last of them left, and the simulator
  changes all five at that step. So in a simulated blowout the regulars play a little longer than
  they did, and the last of the bench a little less. The regulars' minutes by margin in the
  backtest say by how much. A gradual emptying, a regular at a time, is the refinement if it is
  large.
- **The first half is never garbage time**, whatever the margin, and no bench is emptied under 15
  points, the design's starting rule. Both are constants of the feature.
- **The regulars come back under 10 points.** The design says they "don't return unless the
  margin closes", and leaves where. `margin_closes` is a tuned number of B9, at a starting value.
  A team that emptied its bench in a past game and then brought a regular back isn't counted as
  having emptied it, so the table's chances are of emptying it for good, and the return is rare
  by construction: the margin has to fall five points or more with the bench fives on.
- **The rest of a decided game is taken from another game.** The design restates the time after a
  bench was emptied as "the player's usual share of that stretch". A template has to say who is on
  the floor at each step, so the stretch is taken whole from the nearest game in which the team
  played to the end. Who comes on for whom (B13) is no longer counted from the step a bench was
  emptied at.
- **Minutes are restated by a shift, not refitted.** The design trains the minutes model on
  neutral games. Stage 1's model is left as it is, since it must stay right for games as they go.
  What garbage time did is measured in the team's own rotations, a game counting by its age as a
  template's weight does, and applied to the budget. The check is the design's: stage 2's
  average minutes must match stage 1's once the simulator plays its blowouts.

## Still to come

- The trailing team's intentional fouls and the league's adjustment to the draws once both
  benches are emptied are the simulator's and stage 3's (H1, H2, E7).
- The coach's own habit of emptying early or late, with step 2.1e.
- Overtime: the table is of regulation.

## The numbers

Not run on a real season yet. The command is
`uv run swish backtest benching --from 2024-10-22 --to 2025-04-13`, after `uv run swish db copy`.
The step is kept if the table beats one chance for every step in 95 percent of resamples of the
game dates, the expected and the emptied counts are close in every row, and the fourth quarter's
loss with the bench emptied is below the templates' alone where the teams were 15 or more apart,
and no worse where they were close. What to look at first if they aren't: the regulars' minutes
by margin say whether benches are emptied too early or too late, and the row for games under 10
apart says whether the restated budgets give the regulars too much.
