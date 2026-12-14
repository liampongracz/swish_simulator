# Stage 2 in the loop

Decided 2026-12-13, for the simulator's steps S3 and S4. The design is in the Simulator tab: S3 is
"rotation inside the loop (2.1)" and passes when "average simulated minutes match stage 1, and
traced games pass the realism checks in the Minutes and rotation tab"; S4 is "player rates, lineup
tables and the nightly draws (2.2 to 2.6)" and passes on "the scores for those steps, and coverage
of the 50 and 80 percent ranges". Stage 2's models were built and run on 2024-25 first
([stage 2 on 2024-25](2026-12-12-stage-2-on-2024-25.md)), and this note says how the loop now reads
them, what the design left open, and what is still to come.

The code is `swish.simulator.stage2` (the draws before the tip), `swish.simulator.players` (the
players' rates laid out for the loop) and `swish.simulator.loop`, with the season's check in
`swish backtest simulator`.

## What a stage 2 run does

`simulate` at stage 2 with the roster mode `drawn` plays a game from its context:

1. **Prepare.** Stage 1's roster and each player's chance of being in uniform; every number the
   draws of a chance read, laid out once by place for both teams (`swish.models.laid_out` and the
   modules beside it); when a bench is emptied (B9); what a foul does (E6); and who comes on for
   whom (B13's pairs, by `swish.models.foul_trouble.stand_ins`).
2. **Before the tip.** Once for the run, 64 rosters for each team (`roster_scenarios` in
   `config/simulator.toml`), each player in uniform in his chance's share of them. For each set of
   players in uniform among them, its templates' choices (`choices_for`), its closing fives and its
   bench five. Each game plays one roster of each team, every roster as often as the others, and
   draws one of its set's templates, a closing five by their weights, and whether it holds that
   five through a close finish (B8's `hold`). A template is a rotation drawn by the choices'
   weights, given a night's budget of its own and edited for it (`template_of`) when a game first
   draws it.
3. **Each step.** The template's five, then the game's events, each over the one before it: a
   close finish (the closing five, where the game holds it), a bench emptied (the bench five, by
   the margin and the step), foul trouble (a player sat until the step he may be back) and a
   player fouled out. A player who sits or is done is replaced by the first of his stand-ins who is
   in uniform, off the floor and free. Overtime is the closing five's.
4. **Each chance.** From the players' own rates, as `swish.models` gives each draw for the five on
   offense and the five on defense. The loop holds no rule of the possession model.

A replay (`actual_rotation`) plays the real stints with the same draws of a chance. Switching off
the layer `players` puts every player at the league's rates, which is what step S2's check plays.
Step S2's replays at the league's rates come out number for number as they did.

## The order of a chance

The other thread's suggested order, with what the league's rates still give:

1. The offense's own foul with no turnover (C6's `own_fouls`, charged to one of the five evenly),
   or the ball lost with nothing charged. Both are the league's: the second is S2's `lost`, which
   holds the first.
2. A foul by the defense that isn't on a shot (`foul_chance`, with E5 and G5 added): who is charged
   and who drew it, and whether it ends the chance at the line with two free throws for him
   (`to_the_line`). One that doesn't goes on as the chance would have.
3. Who ends it (`who_ends`): one of the five, or the team with a turnover.
4. A turnover (`turnover`, with the five on offense's shifts F1 to F3): stolen or not, who stole it,
   and whether a dead-ball turnover was his offensive foul (D7's `offensive_foul_share`).
5. The zone of his try (`tries`, in transition or not, with the shot profile the defending team
   allows, E4, and the five defenders' rim deterrence through rim protection, F4), a shooting foul
   on it (`fouled`, with E5 and G5), and the make (`makes` with no foul, `through` with one).
6. An assist (`assist`, with F3) on a make, a block on a clean miss.
7. The free throws, at his own rate.
8. The rebound of a clean miss: dead in the league's share of misses from its zone, and otherwise
   one of the ten's or a team's (`rebound`, with E3). A missed last free throw falls to a side as
   the league's do, and to one of its five by his share.
9. A technical foul's free throw, at the league's rate.

**Fouls are counted once.** A personal foul is the shooting foul (the fouler's), the foul not on a
shot (the one charged), the offense's own foul and the offensive foul among the turnovers. S2's
residual of the box score's fouls, charged as offensive-foul turnovers, isn't used: D7 counts the
offensive fouls from the events.

**Transition.** A possession won with a defensive rebound or a steal is in transition by the two
teams' chance (E2), and its first chance draws its zone from the transition mix. A possession that
starts another way, and a second chance, is in the half court.

**The length of a chance** is the league's, scaled as at S2 so that a period holds the league's
count of chances, then by the two teams' pace and what the five on offense add (E1, F8):
`tempo.length_scales` gives it for many chances at once.

**The league's rates** come from the season before the game's (`count_rates`), so that a backtest
reads nothing of the season it walks. They give only what no model of a player gives: the lengths,
the periods that end with a chance unfinished, the ball lost with nothing charged, the share of
trips after which the offense keeps the ball, the misses that go dead, the rebound of a missed free
throw and the technical fouls.

## What the design left open, and what was chosen

- **Who is in uniform is drawn, and a short team is drawn again.** The design's "roster floor"
  redraws a roster with fewer than eight. As at stage 1, that moves every player's chance of
  playing, so only a roster that leaves a team fewer than five, which can't play, is drawn again.
- **A run draws its rosters once.** The design draws who is in uniform for each simulated game.
  Editing a template is most of a run's time before the tip, and every set of players in uniform
  wants templates of its own. A player all but sure to play still sits now and then, so ten
  thousand games drawn one by one turn up hundreds of sets: the first run of a real game took 1,196
  seconds for 10,000 games on the MacBook, against the target of a minute. So a run draws 64
  rosters for each team, each player in uniform in his chance's share of them to within one (the
  whole number of rosters it comes to, and one more by what is left over), and in which ones drawn
  by himself. Each game plays one roster of each team, every roster as often as the others within a
  block. Each player's share of games in uniform is then his chance to within one roster in 64, a
  few dozen sets have templates made at most, and the time no longer grows with the number of
  games.
- **Templates by how common the set is.** The rosters' most common set of players in uniform is
  given 30 templates, as `templates_for` gives, and every other set its share of 30 by how many
  rosters have it, no fewer than six. Each template is a rotation drawn by the choices' weights and
  given its own night's budget, so a set given six is a fair draw of its thirty, and two templates of
  one rotation have two budgets. A template is edited only when a game first draws it, and kept for
  the run. On a test library of 40 rotations a team, 10,000 games edited 154 templates where drawing
  templates for every set of every block edited 6,360.
- **The precedence of the game's events.** A player fouled out never plays; a bench emptied beats
  the closing five, since a game decided isn't close; the closing five beats the template; and a
  player sat for a foul is replaced by his first free stand-in, whether he was the template's or a
  closer. Nobody is sat for a foul while his team's bench is emptied, or in overtime.
- **A player sat for a foul plays on where nobody is free** to replace him. A team short of a
  player who has fouled out plays on short-handed and the game is marked, as at S2.
- **Overtime is the closing five's**, with the drawn five, whether or not regulation's finish was
  called close (H8 in `swish.models.closing`). A bench emptied is cleared at the end of regulation.
- **Who starts** is each game's five on the floor at the tip: the template's first five, which is
  tonight's starting five for that set of players.
- **When each bench was emptied** is kept with each simulated game, as the design's game facts have
  it, and written to the run's `teams.parquet`.

## A team with no rotation of its own

`templates_for` raises a RotationError where a team has no rotation to start from. The coordinator
passed on the suggestion of [the step-by-step model waits](2026-12-12-the-step-by-step-model-waits.md):
the team's rotations under its last coach, and failing that every step alike. Reading the library
(`swish.features.rotations`) shows it isn't kept by coach: it holds every game the team played this
season and last, whoever coached. So the error comes only for a team with no game in either, such as
a new team, or a season with nothing loaded before it, and "its last coach's rotations" is what the
library already gives a team after a coaching change.

For that rare case the team is given one **stock rotation**: tonight's five starters play two thirds
of each quarter, each spelled for the last third by one of the next five by minutes at a time of his
own, staggered three steps apart. It is passed to `templates_for` as a borrowed rotation (a new
argument, `borrowed`), which edits it for who is in uniform and fits it to each player's budget as it
would one of the team's own. So the minutes are the team's own and only the shape is made up, which
is better than every step alike, whose substitutions would come every half minute. The run's record
names the teams given it, under `stock_rotation`.

## Speed

10,000 games of a made-up matchup at stage 2 took 11.3 seconds on one core of the cloud machine,
against 4.9 to 5.5 at the league's rates. The first run of a real game (0022400500, at
2025-01-01 17:00) took 1,196 seconds on the MacBook, nearly all of it editing templates for the
hundreds of sets of players in uniform its 10,000 games drew, which is why a run now draws its
rosters once.

## The first run, on a tenth of 2024-25

`swish backtest simulator --every 10` on 2024-25 played 123 games 100 times each, before the rosters
were drawn once for a run, and every run check passed. Neither step passes yet.

- **The stage match.** 3,064 players' simulated minutes were 1.75 minutes from stage 1's on average,
  within one minute for 37.0% and within two for 65.7%. In the game timed, the deep reserves played
  less than stage 1 gives them (3.3 minutes against 7.7, say) and the rotation players more. The
  check now splits the gap by stage 1's minutes and shows what the templates gave before the game's
  events changed them, to say whether the budgets or the events move the minutes.
- **Realism.** The starting five played together 10.73 minutes against 13.25 as played, the spread
  of a spell's length was 5.78 minutes against 4.11, the substitutions 23.81 against 22.37, and the
  two teammates who play together most 29.12 against 29.95.
- **The league.** Every figure within about 1% of the real one but pace, 98.8 possessions against
  99.7, and scoring, 114.3 points for each 100 against 112.9.
- **The ranges.** Each statistic's middle 50 and 80 percent held 44.9% to 51.0% and 74.6% to 80.8%
  of the real counts: points and rebounds a little narrow, the rest calibrated.
- **The score.** The simulated margin was 11.38 points from what happened on average, against
  stage 1's 10.49, and its spread 17.9 against 16.3 real. The average simulated margin was -0.5,
  against stage 1's 1.1 and 0.3 real: nothing in stage 2 yet gives the home team its edge. Both
  wait on S5 and 2.6b.

## The second run: where the minutes go

The same tenth of the season, with the rosters drawn once for a run and the check split by stage 1's
minutes. 10,000 games of the game timed took 23.0 seconds, against 1,196. A player's simulated
minutes were 1.53 from stage 1's on average, within one minute for 40.7%.

| Stage 1's minutes | Players | Stage 1 | Templates | Simulated | Apart |
| --- | --- | --- | --- | --- | --- |
| under 5 | 521 | 2.58 | 2.15 | 3.50 | +0.92 |
| 5 to 15 | 665 | 9.69 | 9.00 | 10.22 | +0.53 |
| 15 to 25 | 700 | 20.38 | 20.41 | 20.51 | +0.12 |
| 25 or more | 1,178 | 31.55 | 31.96 | 30.74 | -0.81 |

The templates are as stage 1 less garbage time: the reserves short by about half a minute, which
the starters' budgets take up. The game's events then move about 1.2 minutes from each starter to
the bench, more than twice what garbage time took out, so the bench ends long and the starters
short. Of the realism figures the templates alone give the starting five 11.92 minutes together
(13.25 as played) and the spread of a spell's length 6.02 (4.11), and the events take the first to
10.87 and add 1.5 substitutions a game. So the spread is the templates' (step 2.1a's, known since
the rotation's runs), and the minutes and a third of the starting five's gap are the events'.

Each of the three events is now a layer a run can switch off: `closing`, `benching` and
`foul_trouble` (`record.EVENTS`). The check plays each game again with each off in turn, and prints
the minutes and the realism figures for each, to say which event moves the minutes. Foul trouble is
the likeliest: the templates are real rotations, which already hold their own players' sits for
fouls, so a sit drawn by the loop on top counts it twice, as the foul trouble note warned.

## The third run: what each event does

The same games, played again with each event switched off in turn (each player's simulated minutes
by stage 1's, and the realism figures):

| | All in | No closing | No benching | No fouls |
| --- | --- | --- | --- | --- |
| minutes, stage 1 under 5 | 3.50 | 3.55 | 2.24 | 3.45 |
| minutes, stage 1 5 to 15 | 10.22 | 10.33 | 9.45 | 9.85 |
| minutes, stage 1 15 to 25 | 20.51 | 20.61 | 20.72 | 20.27 |
| minutes, stage 1 25 or more | 30.74 | 30.60 | 31.61 | 31.11 |
| minutes apart from stage 1, either way | 1.53 | 1.56 | 1.35 | 1.40 |
| the starting five together | 10.87 | 10.76 | 10.95 | 11.73 |
| players subbed on | 23.90 | 23.89 | 23.50 | 22.88 |
| a spell's spread | 5.79 | 5.81 | 5.85 | 5.95 |
| the top pair together | 29.07 | 28.86 | 29.73 | 29.26 |

- **The closing five** moves little: 0.14 minutes to each starter.
- **Foul trouble is counted twice, and is off.** It breaks up the starting five (11.73 minutes
  together without it, 10.87 with it, 11.92 in the templates and 13.25 as played), adds a
  substitution a game, and takes 0.37 minutes from each starter. The templates are real rotations
  that hold their own sits for fouls, and the design makes them "from competitive stretches with
  no foul trouble" for this reason. So foul trouble was switched off until the templates are made
  that way (step 2.1a), with fouling out still played. The fourth run showed what that costs:
  players fouled out three times as often as real ones, 0.27 a team-game against 0.09, as a player
  on five fouls played on wherever his template had him, and a template rarely holds a fifth
  foul's sit. So a player is now sat from his fifth foul only, by E6's chances for it
  (`foul_trouble_from = 5` in `config/simulator.toml`; 2 is the whole of E6 and 6 none). The season
  check plays each game with nobody sat as well, under "No fouls", and prints the players fouled
  out and the benches emptied under each switch.
- **The benches are emptied about twice as often as the templates allow for.** Garbage time took
  0.43 minutes from the deepest players' templates and 0.69 from the next, and benches emptied in
  the game give them back 1.26 and 0.77, taking 0.87 from each starter where the templates gave him
  0.41. The likeliest cause is upstream of benching: the simulated margins are too wide. A game's
  simulated margin spreads 17.0 points either way (the game timed), where stage 1's misses, about
  10.5 points a game, put the real spread near 13. At the league's rates with a fixed rotation the
  loop spreads a margin 17.1 points and a total 20.7, so the width is the possessions' own: each is
  drawn by itself, and nothing in a real game that pulls a lead back (a leading team slowing down,
  a trailing one hurrying, the bench of a decided game) is in the draws yet. A spread of 17 puts
  about twice as many games 20 or more apart as a spread of 13 does, which is about what the
  benches show. The season check now counts the games decided by 20 or more, real and simulated,
  the players who fouled out and the team-games whose bench was emptied, to say so.

What pulls a margin back is the design's game state (H1 and H2 in the Features tab: "trailing teams
speed up and shoot more threes late; leading teams slow down") and garbage time's league
adjustment, with the ranges of 2.6b and the reconciliation of 2.7 on top. Liam chose the game state
first, applied in every chance. It is built, with a table of each game's margin and total against
the simulated ones under every switch: [the game state](2026-12-13-the-game-state.md).

## Still to come

- **2.6b, the team's night and the game's pace.** Built, and sized at 0: the simulated games
  already spread a team's points more than the real ones miss. See
  [the team's night and the game's pace](2026-12-13-the-teams-night-and-the-games-pace.md).
- **S5, the reconciliation pass.** Built: a pilot of each run sets one make shift and one
  chance-length scale for each team, toward a blend of its own scoring and pace with the team
  anchors. See [the reconciliation](2026-12-13-the-reconciliation.md).
- **Garbage time's league adjustment** to every draw once both benches are emptied, which the design
  names, isn't built.
- **A minutes cap** entered by hand (B12) is in the budgets the templates are fitted to, and is
  now enforced step by step too: once a player has played his cap he is done for the night, as one
  who has fouled out, and his first stand-in takes his place. So foul trouble, a closing five or
  overtime can't take him past it. `Nights.caps` holds each player's cap in seconds, from
  `stage2.caps_of`.

## Draws and streams

The rosters, and each template's rotation and budget, are drawn from the run's own `scenarios`
stream (`seeds.whole_run`), made from the run's seed alone and keyed by the team, the set of
players in uniform and the template's number. So a 2,000 run plays the rosters and templates of a
10,000 run, and a template is the same whichever block draws it first. A block draws which roster
each game plays from its `roster` stream, and the template, the closing five, whether it is held
and the draws of when a bench is emptied from `budgets`. Play is from `tip` and `floor` as at the
league's rates. The `nights` stream draws 2.6b's team's night and game's pace.

## To run

On the MacBook, from `~/projects/NBA_SIM/swish_sim`:

```
uv run swish db copy
uv run swish backtest game-state --from 2024-10-22 --to 2025-04-13
uv run swish backtest simulator --from 2024-10-22 --to 2025-04-13 --every 10
uv run swish backtest simulator --from 2024-10-22 --to 2025-04-13
uv run swish simulate game 0022400500 --at '2025-01-01 17:00' --stage 2 --sims 10000
```

The first scores the game state on its own. The second is a tenth of the season, for a quick look.
The third is the whole season, which builds each game's context for stage 2 as the backtests do and
plays it 100 times. The fourth times 10,000 games of one real game against the target of a minute.
