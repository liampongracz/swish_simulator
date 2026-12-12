# Rotation templates

Decided 2026-12-11, for step 2.1a of the minutes and rotation model. The design is in the Minutes
and rotation tab, under "Part 4: when": tonight's rotation "starts from one the coach has actually
used and is edited for tonight's roster and minutes". This note says how that is built so far, what
the design left open, and what is still to come before the step is whole.

The feature is `swish.features.rotations` (B13), the model `swish.models.rotation`, and the
scoring `swish backtest rotation`, in `swish.backtest.rotation`.

## What is built

**The library and the pairs (B13).** For each of tonight's two teams, the feature gives the
rotations of its games of this season and last, each as every player's spells in regulation on the
half-minute grid the simulator moves by, with who was available that night. From the same
rotations it counts, for each player who left the floor, how often each teammate came on at the
same step, a game counting by its age.

**A team's templates (`templates_for`).** For one set of players in uniform, up to 30 past
rotations, each edited for tonight and each with a weight. The simulator draws one for each game
it plays. They are made in five steps:

1. Stage 1 is asked again with the players in uniform sure to play and the rest out: who starts,
   and each player's minutes, ceiling and chance of entering.
2. Each rotation of the library is weighed, and the heaviest are kept.
3. Each is given a night of its own: who of the bench enters, and each player's minutes with a draw
   from his night-to-night spread (B1), scaled to regulation's 240.
4. The gaps are filled: who takes the spells of a player who isn't playing, or isn't starting.
5. Spells are lengthened and shortened, a half minute at a time, until each player's minutes are
   his budget.

**The scoring (`swish backtest rotation`).** Each player in uniform is given a chance of being on
the floor at each half minute, the share of the templates' weight that has him on, scored by log
loss against whether he was. Two references are scored on the same rows. The four realism checks
of the design follow, and how far a player's minutes in the templates are from stage 1's.

## What the design left open, and what was chosen

- **The library is read fresh for each game.** Everything else a feature gives about the league is
  as of the latest Monday. A team's last game is the rotation most like tonight's, and after a
  trade or an injury the last few are the only ones like it, so the library holds every game known
  at the cutoff. It is a table of the game's own, a file for each game, and holds a team's newest
  82 games to keep that file small.
- **The coach isn't looked at yet.** The design keeps the rotations "under its current coach".
  That is the coaching-change rule (E9), which is step 2.1e's. Until then a new coach's team
  starts from his predecessor's rotations, weighed down only by age and by who played.
- **Every game is in the library, blowouts too.** The design keeps competitive games, each "up to
  the point where a game event took over". Since step 2.1b a rotation says the step its team
  emptied its bench at, and is restated from there as a game still to be won before it is made a
  template: see [emptying the bench](2026-12-11-emptying-the-bench.md). Where foul trouble took
  over is step 2.1c's to say. The coverage check found the count of fitting rotations nearly the
  same with and without the games that ended far apart.
- **A weight, not a rule for what fits.** The design draws a template "weighted toward recent
  games and toward games whose available players match tonight's, with the starting five counting
  most". A rotation's weight halves every `template_half_life` of the team's games (15), and is
  multiplied by `starter_out` (0.35) for each of its starters who doesn't start tonight and by
  `reserve_out` (0.7) for each of its three most-played reserves who isn't in uniform. All three
  are starting values. No rotation is refused: a team with few that fit is given the best it has.
- **A substitution is one player for another in a seat.** The play-by-play says who went off and
  who came on at a dead ball, and not who for whom. A rotation is laid out as five seats, and where
  several change at once they are paired by B13, the likeliest pair first.
- **Who takes whose spells.** A starter of the template who doesn't start tonight hands his seat
  at the tip to one of tonight's starters who didn't start then, the likeliest by position, and
  takes that player's spells if he had any: the two swap. A player of the template who isn't
  playing hands his spells to a player who wasn't in it: the one who has most often come on as he
  left (B13), pulled toward how alike their positions are by `pair_k` substitutions (4), times how
  near his minutes are to the spells'. A player still without a spell is given part of one, of the
  teammate he most readily comes on for.
- **Fitting the minutes.** At each substitution the player further over his budget gives a step
  to the other, the widest gap first, until none has two players a minute apart. This keeps the
  order in which players come on and go off and makes its changes where the coach made his. The
  spells of a player nobody replaced shrink to nothing the same way. Where no substitution is left
  to move and two players are still apart, as for one who played all 48 minutes that night and is
  to sit tonight, a substitution is made: the end of his longest spell that doesn't end the game.
- **Tonight's minutes are stage 1's, with garbage time taken out.** The design's budget is a
  player's minutes "in a game that stays competitive and ends in regulation". Stage 1's minutes
  are for games as they went, blowouts included, scaled here to 240. Since step 2.1b each
  player's minutes and chance of entering are shifted by what garbage time has done to his nights
  in the team's rotations, and the blowouts are added back by the simulator.
- **One set of templates for each set of players in uniform.** The simulator draws who is active
  in each game it plays and asks for the templates of that set, once for each set it draws. So a
  starter drawn out gives his minutes to the teammates stage 1 says absorb them, his start to his
  stand-in, and his spells to his replacement, in the same simulated game.
- **Thirty nights, not ten thousand.** The design draws a budget for each simulated game. Editing
  a rotation takes about a millisecond, which ten thousand games can't each afford, so each of a
  set's templates carries one night's draw and the simulator draws among them.
- **Every chance is held 2 percent from none and from certain when it is scored.** Thirty
  templates can give a chance of none to something that happens. The same floor is used for the
  two references.

## Still to come in step 2.1a

- **The step-by-step model (B6, B7)** for a team with fewer than five rotations that fit. The
  coverage check put that at about one team-game in sixteen. `swish backtest rotation` scores
  those team-games on their own, which says how much the model has to add.
- Neutral budgets came with step 2.1b: see [emptying the bench](2026-12-11-emptying-the-bench.md).

## The numbers

Not run on a real season yet. The command is
`uv run swish backtest rotation --from 2024-10-22 --to 2025-04-13`, after `uv run swish db copy`.
The step is kept if the edited templates beat every step alike, and the rotations as played, in
95 percent of resamples of the game dates, and the realism checks are close. What to look at
first if they aren't: the starting five's minutes together and the count of entries say whether
fitting the minutes breaks up what the coach did, and the minutes against stage 1's say whether
the budgets are reached.

## On 2024-25

The templates beat both references, and kept the starting five together for too little of the
game: 8.40 minutes against 12.79 as played. Moving the substitutions of a half's opening stint last
raised it only to 8.78, and the fit now leaves each half's opening stint as the template had it, up
to its first substitution, which raised it to 11.86 and the templates' score to 0.4583 against
0.4671. The numbers and the reasons are in
[stage 2 on 2024-25](2026-12-12-stage-2-on-2024-25.md).
