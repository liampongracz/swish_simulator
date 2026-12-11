# swish.models

The baseline, minutes and possession models: fitting and loading.

- Design: [Minutes and rotation](https://docs.google.com/document/d/1dSMqilE7oqz1ozIgC_x8L93159iwZ1p5DiAaTuVWcJY/edit?tab=t.qrbpcd5qkbee) and [Possession model](https://docs.google.com/document/d/1dSMqilE7oqz1ozIgC_x8L93159iwZ1p5DiAaTuVWcJY/edit?tab=t.dx47u1vh3uho)
- May import from: common, db and features.
- Reads nothing from the market schema, and no view or macro built on it. The models never see betting lines, and `tests/test_market_wall.py` holds that.

**Status:** the baseline of stage 1, built as steps 1.1 to 1.6 of the feature builder's steps. It
gives a game's two scores from the team anchors in the game's context, moved for who is expected to
play (I3, I4), and each player's minutes from his full-strength minutes, the shifts for teammates who
may sit, his role, his chance of playing and the share of his minutes he plays tonight in his first
games back or through a listing, scaled to the team's total. It also gives the five each team is
projected to start, each player's chance of starting, and his chance of entering a game he is
available for, by his rank among the teammates who can play and by how far apart the game may end.
Step 1.2's later parts are here too: once a team has posted its lineup (A5), its active list replaces
the chance of playing and its confirmed five replaces the projected five, less any starter ruled out
since, and an override replaces a player's chance of playing (A6) or caps or fixes his minutes (B12).
Each player's box score line is his minutes times what he does for each minute, and each statistic
has a 50 and an 80 percent range around it.

The possession model of stage 2 has its first three steps, 2.2a to 2.2c: the chances of the draws
of a chance from the players' own rates, in `draws.py`, from who ends it to each free throw, and
of who is credited beside the shooter, in `shares.py`: the assist, the block and the rebound.
Step 2.3a is how long a chance takes and how often a possession is in transition, from the two
teams' own tendencies, in `tempo.py`. Step 2.3b's first part is what the two teams add to the
offense's chance of a rebound beyond its players' shares, in `crashing.py`. Step 2.4 is the five on defense, in `against.py`: which of
the five defenders stole the ball and which was charged with a shooting foul, the chance of a steal
and of a shooting foul moved by the five's own rates, and the shot's zone and the make at the rim
moved by the five's effects. Step 2.6a is the fouls that aren't on a shot, in `other_fouls.py`:
whether a chance has one, who of the five defenders is charged and who of the five on offense drew
it. The first part of step 2.6b is the player's night, in `swings.py`: one swing in usage and one
in accuracy for each player, for the whole of a simulated game. The first part of step 2.5 is
the five on offense, in `lineups.py`: what the usage load of a five and the spacing around a
player add to the log odds of his shot's zone, his makes and his turnovers, which the draws of
`laid_out.py` take as their last argument. The choices are in
[the five on offense](../../../docs/decisions/2026-12-11-the-five-on-offense.md). Nothing moves
the draws yet for the game.
The rotation timeline of stage 2 has the first part of its step 2.1a, in `rotation.py`: a team's
past rotations weighed, edited for who is in uniform and fitted to each player's minutes, which is
what the simulator draws a game's rotation from. The choices made are in
[rotation templates](../../../docs/decisions/2026-12-11-rotation-templates.md). Step 2.1b, the
blowouts, is in `benching.py`: the chance that a team empties its bench at each step of a
simulated game, from the margin and the time left, and the five it plays once it has. The
templates and their minutes are restated without garbage time, so that it isn't counted twice.
The choices are in [emptying the bench](../../../docs/decisions/2026-12-11-emptying-the-bench.md).
Step 2.1c, foul trouble, is in `foul_trouble.py`: the chance that a player is benched for a foul,
when he is back, and who replaces him. The choices are in
[foul trouble](../../../docs/decisions/2026-12-11-foul-trouble.md). Step 2.1d, the close finish
and overtime, is in `closing.py`: the fives a team closes with, for the players in uniform, and
when it starts closing. The choices are in
[the closing five](../../../docs/decisions/2026-12-11-the-closing-five.md).

`laid_out.py` says the same draws once more for many chances at once, as arrays, which is what
the simulator's loop reads: a draw there gives what its namesake gives for the same players, and
a test holds each to it, so a rule is changed in both or in neither.
The choices made are in
[player offense rates](../../../docs/decisions/2026-12-11-player-offense-rates.md),
[shooting fouls and free throws](../../../docs/decisions/2026-12-11-shooting-fouls-and-free-throws.md),
[assists, blocks and rebounds](../../../docs/decisions/2026-12-11-assists-blocks-and-rebounds.md),
[pace and transition](../../../docs/decisions/2026-12-11-pace-and-transition.md),
[steals and fouls committed](../../../docs/decisions/2026-12-11-steals-and-fouls-committed.md) and
[the defenders' effects](../../../docs/decisions/2026-12-11-the-defenders-effects.md).

Five parts are built and switched off in `config/features.toml`, as none helped on 2024-25: the
effects of rest, travel and altitude on the scores (`effects` on G1 to G3), the share of a player's
minutes on a heavy night and by the expected margin (`workload_minutes` and `margin_minutes` on
B10), position in the prior of a shift (`position_weight` on B4), and a starter's ceiling for the
projected five (`projected_role` on B2). The team's usual minutes by position (B5) is dropped, so no
context has it and the baseline doesn't hold the minutes to it.
Nothing is fitted here yet: the anchors and the chance of playing are fitted in `swish.features`.
What a feature fits across the league comes to a model whole, as a table asked for by its class:
`context.table("B1", EntryChances)` is the league's chance of entering, and None where the registry
has it switched off. A game's minutes, its scores, the chances of playing and the confirmed fives
are each worked out once for a context, whichever of the scores, the lines and the ranges asks
first. Both are in
[tables for what the league fits](../../../docs/decisions/2026-12-11-tables-for-what-the-league-fits.md).
The choices made are in [the team anchors](../../../docs/decisions/2026-12-05-the-team-anchors.md),
[minutes](../../../docs/decisions/2026-12-06-minutes.md),
[who starts](../../../docs/decisions/2026-12-07-who-starts.md),
[who enters](../../../docs/decisions/2026-12-07-who-enters.md),
[posted lineups](../../../docs/decisions/2026-12-08-posted-lineups.md),
[player statistics](../../../docs/decisions/2026-12-08-player-statistics.md) and
[the range of a line](../../../docs/decisions/2026-12-08-the-range-of-a-line.md).

```python
from swish.features import build_context
from swish.models import player_minutes, projected_starters, team_scores

context = build_context(db, runtime.paths, registry, "0022500615", cutoff)
scores = team_scores(context)
scores.margin, scores.total  # the home team's margin and both teams' points, overtime included

for player in player_minutes(context):
    player.minutes  # the minutes he is expected to play if he plays

for player in projected_starters(context):
    player.projected  # whether he is one of the five his team is projected to start
    player.chance, player.starts  # his chance of starting if he plays, and of starting tonight
```

## The modules

| Module | What it holds |
| --- | --- |
| `baseline.py` | `team_scores`: a game's pace, possessions and each team's points from team offense and defense (I1), each moved by the team's roster shift and by its shift for rest, travel and altitude, pace (I2) and home court (G4). It gives nothing when the context lacks one of the anchors. `expected_minutes`: each player's minutes if he plays times his chance of entering, which is what the roster shift weighs players by. `margin_bands`: the chance that tonight's game ends in each band of margin, from the expected margin with the minutes as they stand before the margin moves them. `player_minutes`: each rostered player's minutes if he plays, from his full-strength minutes (B3), the shifts for the regular teammates who may sit (B4), his role (B2), which is the projected five's where the registry says so, and his chance of playing (A2) times his chance of entering, scaled by `scale_to` to the team's total under each player's ceiling. His start is multiplied by the shares of his minutes the context gives him: for a return (A3) or a listing (A1), a heavy night (B10), and how far apart the game may end (B10), the last weighed by `margin_bands`. A minutes cap the user entered (B12) lowers his ceiling, and a minutes target fixes his minutes, with his teammates' scaled to what is left of the team's total. Where the context has the team's usual minutes by position (B5, dropped from the registry for now), the minutes at guard, wing and big are held to their usual range by the players' position scores (P3). With `full_strength` off it starts from his recent minutes (B1) instead, with no shift and no pool. |
| `roster.py` | `roster_shifts`: how far each team's offense and defense move tonight, in points per 100 possessions: the impact (I3) of the lineup expected to play, each player counted by his share of the team's expected minutes, less the impact of the lineups its rating was earned with (I4), times the weight in I4's entry. `roster_weight` is that weight, and 0 where the registry has no roster adjustment. |
| `starters.py` | `starting_five`: the five a team starts for one set of players who can play: its usual starters (B2), each one who can't play replaced by the teammate who has most often started in his absence (B2) or, failing that, who plays the most minutes (B1) at his positions (P3). `start_chances`: each player's chance of starting if he plays, counted over the ways the night can go: who plays (A2) and whether a returning starter starts (A3). `projected_starters`: both read from a game's context, with the five most likely to start marked. A team that has confirmed its five (A5) is given that five instead. `settled_fives`: that five, with the place of any starter the user has ruled out since (A6) given to a teammate by the same rule. |
| `playing.py` | `chances_of_playing`: each player's chance of being available tonight, which every other model reads. It is the feature builder's (A2) until his team's posted lineup names him (A5): then 0 for a player listed inactive, the league's chance for one who dressed for a player listed active, and 1 for a confirmed starter. An availability override the user entered (A6) replaces all of that, unless the lineup changed its word on the player after the entry. `confirmed_fives`: the five of each team that has confirmed one, without a starter the user has ruled out since, whom `ruled_out_starters` names. |
| `entry.py` | `entry_chances`: each rostered player's chance of entering a game he is available for: the league's chance (B1) for his band of games entered at his rank by standing among the teammates who can play, a teammate ahead of him counted by his chance of playing. A confirmed starter (A5) is sure to enter, and so is the teammate who takes the place of one the user has ruled out since (A6). Given the chance of each band of margin, a player ninth or lower in that order has his chance multiplied by how much likelier such a player is to enter in each (B1), and held to 1. `chance_at` reads the chance at a rank between two whole ones. |
| `margin.py` | `margin_chances`: the chance that a game expected to end a number of points apart ends under 10 apart, 10 to 19, 20 to 29, or 30 or more, either way, from a bell curve as wide as the league's margins fall from the team ratings (I1's `margin_spread`). |
| `conditions.py` | `condition_shifts`: how far each team's offense and defense move tonight for what it comes into the game with: for each condition of rest (G1), travel (G2) and altitude (G3) the context has an effect for, the effect times how far the team's condition tonight is from what is usual for a team at home or away. A team at a neutral site is away. |
| `lines.py` | `player_lines`: each player's box score line if he plays: his minutes from `player_minutes` times his points, rebounds, assists, threes, steals, blocks and turnovers for each minute (C12), with his chance of entering beside it. A statistic the context has no rate for is left out. |
| `ranges.py` | `player_ranges`: what each player's line may be if he plays. `drawn_minutes` gives a hundred numbers of minutes he may play, each as likely as the next, from how far minutes fall from what was expected (B1). `count_chances` gives the chance of every whole count of a statistic over the counts expected at those minutes, from the statistic's spread (C12), and for points from the shares of the league's makes worth one, two and three. `Made` is what one statistic's chances are made of besides the minutes, and gives the count expected at any minutes, which grows faster or slower than they do by the statistic's lift (C12). `PlayerRanges.middle` is the middle share of them, the 50 or the 80 percent range, with ends that fall between whole counts. For minutes it is `minutes_between`, read off the same hundred numbers of minutes. Nothing is drawn at random. |
| `draws.py` | Steps 2.2a and 2.2b of the possession model: the draws of a chance from the players' own rates, with no adjustment yet. `offense` reads a stage 2 context's rates once. `who_ends` gives the chance that each of the five on offense ends a chance, his usage strength (C1) over the five's sum, and the team's share. `turnover` gives the chance that a chance a player ends is a turnover with a steal and without one (C8), `zones` the chance of each zone for his shot in the half court or in transition (C2), and `makes` the chance that an attempt from a zone goes in where it drew no foul (C3). `fouled` gives the chance that his try from a zone draws a shooting foul (C5), his rate on twos split between the rim and the other twos by the league's ratio, and `fouled_on` the same by what the shot is worth. `tries` gives the zones of his tries, his attempts with the fouled misses put back, which is what a simulated shot is drawn from. `makes_through` gives the chance that a fouled try goes in (C5) and `free_throw` that each free throw does (C7). A player the context says nothing of has the league's rates, and `of_the_league` gives them to everybody, which is the reference. |
| `shares.py` | Step 2.2c of the possession model: who is credited beside the shooter, from the players' own shares, with no adjustment yet. `shares` reads a stage 2 context's shares once. `assist` gives the chance that each of the shooter's four teammates assisted his make from a zone, his assisted share there (C4) split by the teammates' assist rates (C9), and that nobody did. `block` gives the chance that each of the five defenders blocked a miss from a zone, his own block rate for it (D3), and that nobody did. `rebound` gives the chance that each of the ten on the floor gets a rebounded miss, or either side as a team: his rebounding share on his side (C10, D6) over the sum of the ten's and the two teams'. A player the context says nothing of has the league's shares, and `of_the_league` gives them to everybody, which is the reference. |
| `tempo.py` | Step 2.3a of the possession model: the first draw of a chance, from the two teams' tendencies, with no adjustment yet. `tempo` reads a stage 2 context's numbers once. `first_chance_seconds` gives how long a possession of one team against another takes to the end of its first chance: the league's seconds, plus what the offense adds, plus what the defense does (E1). `length_scale` is the same over the league's, which is what the simulator multiplies a chance's length by. `runs` gives the chance that a possession begun with the ball won in play is in transition (E2). A team the context says nothing of is at the league's, and `of_the_league` puts every team there, which is the reference. |
| `crashing.py` | The first part of step 2.3b: crashing the glass (E3). `crashing` reads a stage 2 context's numbers once, None where it has none. `more_offensive` gives what one team's offense against another's defense adds to the log odds that a rebounded miss goes to the offense, on top of the ten players' shares: the two teams' effects against the league's, times the feature's weight, and nothing for two average teams. `to_the_offense` moves a chance by it. The rebound draws of `laid_out.py` and `shares.py` take it as their last argument, and without it are as they were. |
| `against.py` | Step 2.4 of the possession model: the five on defense, from each defender's own rates and effects. `defense` reads a stage 2 context's rates once. `stealer` gives the chance that each of the five defenders stole the ball on a turnover with a steal, his steal rate (D4) over the five's sum, and `fouler` the chance that each was charged with a shooting foul, from the shooting fouls each commits (D7). `steals_against` and `fouls_against` give a five's rates as a multiple of five average defenders'. `turnover`, `fouled` and `fouled_on` give the chances of `draws.py` with the odds of a steal and of a shooting foul multiplied by that, raised to the feature's `lineup_weight`. `zones` gives the chance that the shooter's attempt comes from each zone with the five's three-point deterrence (D5) and then their rim deterrence (D1) added to his own log odds, `tries` the same for a try, and `makes` his chance of making a shot at the rim with their rim accuracy allowed (D2) added. `of_the_league` gives every defender the league's rates and no effect, which leaves the chances as the player's own. |
| `laid_out.py` | The draws of `draws.py`, `shares.py` and `against.py` for many chances at once, for the simulator's loop. `lay_out` reads a stage 2 context once and lays every number the draws read out by place, a row for each player in the order the caller names them, and `of` does the same from the three modules' own readings. Each draw then takes arrays of places with a row for each chance, `shooter` of n, `five` and `defenders` of n by 5, `teammates` of n by 4 and a zone as its place in `ZONES`, and gives an array with a row for each chance and a column for each option: `who_ends` (the five and then the team), `turnover` (with a steal, without one), `stealer`, `fouler`, `zones`, `tries`, `fouled` and `makes` (by zone), `assist` (the four teammates and then nobody), `block` (the five defenders and then nobody) and `rebound` (the five on offense, the five on defense, the offense as a team, the defense as a team). The make through a foul, the free throw and each defender's numbers are read straight from the layout. Without a defender's rate in the context every chance is the player's own. Two million chances of every draw take under three seconds. `tempo.py` has no array form: it gives two numbers for a game's two teams, read once |
| `other_fouls.py` | Step 2.6a, the tenth draw: the fouls that aren't on a shot. `other_fouls_of` lays a context's rates out by place as an `OtherFouls`, None where it has no league rate. `foul_chance` is the chance that each chance has one, the league's with its odds moved by what the five on offense draw (C6) and the five on defense commit (D7) against five average players. `charged` and `drawer` give each of the five's share, `to_the_line` the chance that a foul ends the chance with `PENALTY_FREE_THROWS` for the player who drew it, the league's average at stage 2, and `own_foul` the league's chance that a chance ends with the offense's own foul. `offensive_foul` is the chance that a turnover nobody stole was the offensive foul of the player who lost the ball (D7). `of_the_league` gives every player the league's rates |
| `swings.py` | Step 2.6b's first part, the player's night (C13). `swings_of` lays a context's swings out by place as a `Swings`, None where it has no league swing. `nights` turns two standard normal numbers for each player into what his usage strength is multiplied by that night, with an average of 1, and what is added to the log odds of his makes. `on_the_night` gives the laid-out rates of that one night, and `of_the_league` every player the league's swings. The second layer of the ranges, for the same two rates: `unsure_of` reads how unsure each player's strength and accuracy from each zone are from the samples beside the values, and `true_rates` draws a multiplier and a shift for each zone from them |
| `lineups.py` | Step 2.5's first part, the five on offense (F1, F2). `lineups_of` lays out by place each player's usage strength and the sum he usually plays in (C1), his made threes for each attempt and the spacing he usually has around him (F2), and each feature's slopes with its weight in, as a `Lineups`. `apart` gives how far each chance's five is from what its player usually has, 0 where he has no usual, and `shifts` what that adds to each of five log odds, n by 5 in the order of `swish.features.lineups.OUTCOMES`. The draws `turnover`, `zones`, `tries` and `makes` of `laid_out.py` take it as their last argument. `load_alone` and `spacing_alone` switch one feature off, for the backtest |
| `rotation.py` | Step 2.1a of the minutes and rotation model, the templates. `templates_for` gives a team's templates for one set of players in uniform: up to 30 of its past rotations (B13), each the five on the floor at each of regulation's 96 half-minute steps, as places in the caller's own order of players, with a weight. `tonight` asks stage 1 again with those players sure to play and the rest out: who starts, and each one's minutes, ceiling and chance of entering. `weights_of` weighs a rotation by its age and by which of its starters and top reserves are missing, and `fits` says whether it fits as the coverage check counts it. `edited` edits one rotation: who takes the spells of a player who isn't playing or isn't starting, by the substitution pairs and position, and then each spell lengthened or shortened a half minute at a time until each player is on for his budget. `seats_of` lays a rotation out as five seats, and `on_the_floor` gives each player's chance of being on at each step over a team's templates. It raises `RotationError` for fewer than five in uniform, or no rotation to start from. Nothing answers the game yet Before any of it, `neutral` restates a rotation in which the team emptied its bench as a game still to be won, and `garbage_time` says what to add to each player's stage 1 minutes and multiply his chance of entering by for a budget without garbage time |
| `benching.py` | Step 2.1b, emptying the bench. `benching_of` lays the league's table (B9) out by step as a `Benching`, None where the context has none. `chances_of_emptying` gives the chance for many teams at a step from each one's margin, `stepped` moves many simulated games a step on from a draw for each, the regulars back where the margin falls under `margin_closes`, and `emptied_along` gives the chance along one known path of the margin with no draw. `regulars_of` and `bench_of` say who a team's regulars are tonight and which five play once the bench is emptied, and `bench_five` gives that five as places in the caller's order of players, as `templates_for` does |
| `foul_trouble.py` | Step 2.1c, foul trouble. `trouble_of` lays the league's table (E6) out by step as a `Trouble`, None where the context has none: `chances`, by how many personal fouls a player has with this one and the step, the chance that he is benched for it, which is the table's share over a first foul's at the same step, and `back`, the step a player benched at a step may come back at: the next period's first, and in the fourth quarter `late_minutes` before the end. `chance_of_sitting` and `chances_of_sitting` read it. `stand_ins` gives, for each of a team's players by place, the others in the order they would replace him, from who has come on for him (B13) and position. `FOULS_OUT` is the six that put a player out |
| `closing.py` | Step 2.1d, the closing five and overtime. `closing_for` gives a team's closing fives for one set of players in uniform as a `Closing`: `fives`, by five the places of its players in the IDs handed in, `weights`, which add up to 1, `close_margin` and `first_step`. They are the fives the team closed its close finishes with (B8), a player who is out replaced by the one with the largest closing share and the five counted `member_out` for it, and with no close finish the five with the largest shares. `closing_shares` is each player's share pulled toward the league's for his place in tonight's minutes. `closes` turns a team's closing on at the first step from `first_step` with the margin inside `close_margin`, for many games at once, and it stays on. `closing_chances` is the chance each player is one of the five. The drawn five also plays overtime |
| `errors.py` | `RotationError`: no rotation can be made for a team. |
