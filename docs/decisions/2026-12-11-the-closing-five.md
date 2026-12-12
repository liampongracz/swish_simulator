# The closing five

Decided 2026-12-11, for step 2.1d of the minutes and rotation model. The design is in the Minutes
and rotation tab, under "Part 5: game events": in a close finish, where "the margin is small with
about five minutes left", "the closing five come on and stay on", and in overtime "the closing five
play most of each five-minute period". The closing five is "drawn as a unit from the closing
lineups the coach has actually used in close finishes, after replacements for absent players", and
"when too few of those lineups fit tonight's roster, each player's share of close finishes (B8)
fills the gaps, with minutes rank as the prior". This note says how that is built, what the design
left open, and what is still to come.

The feature B8 is in `swish.features.closing`, the model in `swish.models.closing`, and the
scoring is `swish backtest closing`, in `swish.backtest.closing`.

## What is built

**A rotation says its margin late (B13, version 3).** Each rotation of a team's library has the
team's own margin with five minutes left, as the stint on the floor then began. The library is
read once for a game, whichever of B13 and B8 asks first.

**Closing role (B8).** A close finish is a game the team was within `close_margin` points in (5),
ahead or behind, with five minutes of regulation left. From the team's close finishes of this
season and last, a game counted by its age in the team's games (half-life 30) and each offseason
since as 20 more:

- each player's `closing_share`: the share of their last five minutes he was on the floor for,
  over those he was available in, with the games as its sample;
- the team's closing fives, in the table `ClosingFives`: for each close finish the five who
  played the most of its last five minutes, a tie going to the player on the floor at the end,
  and how often the team closed with each.

The same table has the prior, the league's as of the latest Monday: the players who played in a
close finish are put in the order of their minutes a game over their team's last 10 games, and
for each place in it, first to ninth and the rest together, the share of the last five minutes
the players there were on the floor for.

**In a simulated game (`swish.models.closing`).** `closing_for` gives a team's closing fives for
one set of players in uniform, up to ten, each with a weight, and the simulator draws one for each
game as it draws a template. A five with a player who isn't in uniform has him replaced by the
player in uniform, not already in it, with the largest closing share, and its weight is multiplied
by `member_out` (0.5) for each one replaced. A player's closing share is his own pulled toward the
league's for his place in tonight's minutes by `prior_games` close finishes (5). A team with no
close finish closes with the five with the largest shares. `closes` turns a team's closing on at
the first step inside the last five minutes at which it is within `close_margin`, and it stays on
to the end of regulation. While it is on, the drawn five is on the floor in place of the
template's.

**Overtime (H8).** The drawn closing five plays overtime, whether or not regulation's finish was
called close. H8 is the simulator's own state, as H4 is: nothing is fitted for it.

**The scoring (`swish backtest closing`).** Each game is followed along the margin it was played
with. A team is scored from the step the model would have it start closing at to the end of
regulation. The design's score is the share of that time played by the predicted closing five. It
is given for the templates alone, for the closing fives by their weights, for the likeliest
closing five alone, and for the five in uniform with the most minutes. With it is log loss on
whether each player in uniform was on the floor at each of those steps: the chance that he is one
of the closing five against the chance the templates alone give him.

## What the design left open, and what was chosen

- **Close is five points with five minutes left.** The design says "small" and "about five
  minutes". Five points is a starting value, in the registry as `close_margin`, and the five
  minutes are the grid's last ten steps, which is also when a player benched for foul trouble in
  the fourth quarter comes back (`late_minutes`).
- **The margin as the stint began.** A rotation of the library has its stints and their margins
  and not every possession's, so a past game is called close by the margin as the stint on the
  floor with five minutes left began. A stint late in a close game is short, and a game a point
  or two the wrong side of five is closed much as its neighbours are. The simulator and the
  backtest read tonight's margin step by step.
- **It stays on.** Once a team is closing it closes to the end, as the design has it, even where
  the margin opens. A margin that reaches 15 can still empty the bench through the bench's own
  rule, which is the simulator's to order: an emptied bench stays emptied.
- **A game that becomes close inside the last five minutes** starts closing at that step. A team
  nine down with five minutes left and four down with three left closes the last three.
- **The closing five of a game is the five who played most of its end,** and not the lineup that
  played most. Offense-for-defense swaps in the last seconds split a close finish into many
  lineups, and the design leaves them out: they "change a few possessions and almost no minutes".
- **Gaps are filled by closing share and not by position.** The design's rule. The share of a
  player who has seldom been asked is mostly the prior for his place in the minutes, so a
  starter's stand-in who plays his minutes tonight closes like a starter.
- **This season and last, by age.** The catalog gives B8 the season. A team has about 35 close
  finishes a season, and early in one it has few, so last season's count too, each as 20 games
  older, with a half-life of 30 of the team's games.
- **The prior is by the place in the minutes, counted across the league,** from the same stints
  the bench's table reads, and the model adds it: only the model knows who is in uniform tonight
  and so each player's place. Where a context has no league share yet the prior is a player's
  minutes as a share of the game.
- **Per coach comes later.** The fives are the team's of this season and last, which is the coach
  where he hasn't changed. The coach filter (E9) and what a new coach does belong to step 2.1e.

## Still to come

- Overtime's rotation is the closing five throughout, and "most of each five-minute period"
  becomes that. A second overtime with tired or fouled-out players leans on the stand-ins.
- A closer who is benched for foul trouble inside the last five minutes is done for the night by
  step 2.1c's rule, and the closing five then plays his stand-in. Whether coaches bring such a
  player back for the last possessions isn't modelled.
- Neutral minutes: the templates still hold the close finishes they were played with. A template
  from a close game has its closing five in it, and one from a game that wasn't has the usual
  substitutions. Whether that double-counts closing time is for the minutes check of the whole
  rotation model to say, once the simulator plays the events.
- Nothing has been run on a real season. `close_margin`, `member_out`, the half-life and
  `prior_games` are starting values.

## To run

```
uv run swish db copy
uv run swish backtest closing --from 2024-10-22 --to 2025-04-13
```

## On 2024-25

The first run fell short of the bar, and the model was reworked: it closes with the five in
uniform with the largest closing shares, held for a share `hold` of a team's close finishes, with
the template playing on in the rest. The fives the team has closed with are kept behind the switch
`from_history`. A second run scored each five held for a quarter, half, three quarters and all of
the finishes, and the fives the team has closed with, drawn by how often and held for half, did
best: 0.4070 against 0.4379 for the templates alone. `from_history` is on and B8 is kept. The
numbers and the reasons are in [stage 2 on 2024-25](2026-12-12-stage-2-on-2024-25.md).
