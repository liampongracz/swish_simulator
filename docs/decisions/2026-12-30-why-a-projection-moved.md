# Why a projection moved

Decided 2026-12-30, from Liam's plan for step 5 of the post-pricer roadmap. This is its second part (5B,
UI step U6). The Game page now says who is on the floor through the game, which teammate a projection
turns on, and what moved a player's minutes and his team's scoring. The code is in `swish.simulator.adjustments`, `swish.ui.sim_charts`, `swish.ui.adjustments` and
`swish/ui/views/game.py`.

## The adjustments file

- **A run keeps `adjustments.json` beside `run.json`.** `simulate` works it out once the games are played,
  from numbers the run already had: the baseline's minutes, the anchor, the reconciliation and the
  simulated games. It draws nothing at random and nothing reads it back, so a run has the same games with
  it and without it, at every stage. `tests/simulator/test_adjustments.py` holds that. It takes under a
  millisecond a game.
- **It is written with the folder.** `files.keep` writes it in the same temporary folder as the simulated
  games, which then takes its name in one step. There is no migration, and it is dropped with the games.
- **Minutes are steps that add up.** The design asks for "a breakdown of which adjustments moved it and by
  how much". The steps go from a player's usual minutes to his simulated average, so nothing is left out:
  teammates who may sit, his return or listing, the user's cap or target, sharing out the team's minutes,
  the kind of game, the team's own rotations, the anchor, and what the simulated games made of it.
- **A cap counts for what it takes off his start.** Where it also stops the team's minutes from being
  scaled up onto him, that part is in "Sharing out the team's minutes", which is smaller for it.
- **A team's scoring is in points for each 100 possessions**, since that is how the model adds it up: its
  offense, the other team's defense, who plays for either, rest and travel, and home court come to what
  the team ratings expect. The reconciliation is said as what it multiplies the simulated rate by, and so
  is the pace. The referees are said as what they multiply the odds of a foul by.
- **A step that rounds to nothing isn't shown.** Rest and travel have no row while the registry has their
  effects switched off, since they move nothing. The first step is always shown, since the others are said
  as what they add to it: a player who is only in the game by an override starts from 0.0.
- **A run made before this has no such file.** The page says so, and says something else where the run's
  files have been dropped. A file of a later form is left alone rather than misread.
- **A replay of a real rotation has none**, since no context drew it.

`PlayerMinutes` now carries how a player's start came about: his full-strength minutes, what he gains for
each teammate, his share, and his start before the user's word. The minutes themselves are worked out as
before.

## The two cases

- **The page works the split out again from the run's files.** The database keeps only that a projection
  has two cases, and not on whom it turns. `read_bimodal_split` uses the pricer's own settings and rule:
  a teammate in uniform in more than 5% and less than 95% of the games, 100 games on each side, and
  averages further apart than half a standard deviation. The UI may not import the pricer, so a test
  holds the two to the same answer for every player and statistic of a real simulated run, at each stage.
- **The teammate who moves it furthest comes first**, and up to three are listed. The chart is of the
  first alone. It is two charts side by side on the same axes, since bars laid over each other hide the
  line they are both read against.
- **In uniform and not on the floor.** The chance shown is the share of simulated games the teammate is in
  uniform for, which is what the pricer splits on.

## The rotation

- **It is the share of all simulated games**, those a player sits out too, so a player who may not play is
  paler all the way through. The file has a share for each half minute, and a cell is the average of two.
- **Ten players a team, the most minutes first.** Overtime isn't drawn: few games reach it.
- **One blue, stronger for more**, drawn as how solid it is, so that it reads on a light and on a dark page.
