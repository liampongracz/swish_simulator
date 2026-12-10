# Who enters

Decided 2026-12-07, while building the second part of baseline step 1.3e: the chance that a player
who is available enters the game. The first part, the projected five, is in
[who starts](2026-12-07-who-starts.md). These are the choices the design left open. The design is in
the Models tab, under "Part 3: how long", at "Deep bench". The code is in `swish.features.minutes`
(B1) and `swish.models.entry`, and its scoring in `swish.backtest.entry`.

## What is built

1. **A player's standing.** B1 gives each rostered player `standing_minutes`, his minutes a game
   over the last 20 games he was available for, a game he didn't enter counting as none, and
   `standing_share`, the share of them he entered.
2. **The league's chance of entering.** B1 gives `enters_<band>_at_<rank>`: the chance that a player
   in that band of share, at that rank by standing among the teammates available that night,
   entered. It is fitted each Monday from this season's games and last season's.
3. **Tonight's chance.** `entry_chances` ranks a team's players by standing, counts each teammate
   ahead by his chance of playing, and reads the league's chance at that rank.
4. **Its use.** The baseline's minutes count a player by his chance of playing times this chance,
   where they counted him by his own share of games entered before.
5. **The projected five's ceilings.** The baseline gives a starter's ceiling to the five projected
   to start, where it gave it to whoever started the last game he entered.
6. **The score.** `swish backtest entry` scores the chance of entering against whether each
   available player entered, beside his own share as the reference. `swish backtest minutes` has a
   step for each of 4 and 5.

## Choices the design left open

- **Rank is by minutes a game he is available for.** A fringe player who once played 30 minutes of a
  blowout has a high mean in the games he entered and a low one over the games he dressed for. The
  second is what says where he stands.
- **A standing is over 20 games, counted alike.** It is its own count and not B1's recency-weighted
  one, so that the league's past games and tonight's players are measured by one function, and
  tuning B1's half-life for minutes doesn't move it. A player's games for another team count: they
  are his, and a traded player keeps a standing.
- **The bands of share are under 25 percent, 25 to 49, 50 to 74, 75 to 94, and 95 or more,** with a
  band of its own for a player with no game to go on. Ranks run from 1 to 15, and 15 takes everyone
  after it.
- **A cell is pulled twice.** A rank's rate is pulled toward the league's by `entry_k`
  player-games, and a band's rate at that rank toward the rank's by as many. The starting value is
  50, and `swish backtest tune B1 --by entered --set entry_k=10,50,200` lists others.
- **The past games are ranked among the players who were available,** which is known after the
  fact. Tonight it isn't, so a teammate ahead counts by his chance of playing and a rank falls
  between two whole ones. The chance is taken between the two cells, by how near the rank is to
  each.
- **Who is scored.** A player who was available: he played, or he dressed and sat by the coach's
  decision. One who wasn't has no result. The players who had entered under 95 percent of their
  games are scored on their own too, since the rest are near certain either way.

## What is left out for now

- **The chance of a blowout.** A bench empties in one. It needed the expected margin, which came
  with step 1.4. It is built now: see
  [the margin and the minutes](2026-12-08-the-margin-and-the-minutes.md).
- **Sampling.** The simulator will draw who plays and rank each sampled roster whole. The table of
  chances by whole rank is what it will read.
- **A reserve's increment for starting.** The design gives a reserve who starts more minutes from
  his own history as a starter. The shifts (B4) already hand him minutes when the starter he stands
  in for is out, so here he gets a starter's ceiling and nothing more, which can't count the same
  minutes twice.

## Each can be switched off

`enter_by_rank` on B1 is 1 in the registry and `projected_role` on B2 is 0, as decided below. With
`enter_by_rank` at 0 the league's chances aren't worked out and the baseline takes a player's own
share again. With `projected_role` at 0 a starter is whoever started the last game he entered.
`swish backtest minutes` shows each as a step, scored against the step before, so each is kept or
switched off by what it does on real seasons.

## The result, measured

On planted box scores the counts behind a cell are ones a person can add up, and the tests hold the
fitted chances to them: 17 players available over six games, three at one rank and band.

On the made-up league the players past a team's tenth place enter on the toss of a coin, whoever
else is out, so there is little here for a rank to find. The afternoon walk of two weeks:

| Entered | Players | Log loss | Against his own share |
| --- | --- | --- | --- |
| His own share, all who were available | 2,887 | 0.2604 | |
| The chance by rank | 2,887 | 0.2536 | -0.0068, better in 97.7% of resamples |
| His own share, those who don't always enter | 1,052 | 0.7147 | |
| The chance by rank | 1,052 | 0.6942 | -0.0205, better in 98.5% |

The chances were close to what happened: the players given 40 to 50 percent entered 49.8 percent of
the time, and those given 50 to 60 percent, 52.0. In `swish backtest minutes` the step with entry
moved the error by +0.006 and the projected five's ceilings by -0.002, neither clear of chance. The
entry walk took thirteen seconds for 107 games.

## On real seasons

`swish backtest entry --from 2024-10-22 --to 2025-04-13`, the 2024-25 season at the afternoon
cutoff, with feature set fs_56057a5bfdf0:

| Entered | Players | Log loss | Against his own share |
| --- | --- | --- | --- |
| His own share, all who were available | 31,131 | 0.3426 | |
| The chance by rank | 31,131 | 0.2689 | -0.0738, better in 100.0% of resamples |
| His own share, those who don't always enter | 13,088 | 0.6165 | |
| The chance by rank | 13,088 | 0.5617 | -0.0548, better in 100.0% |

The chances were close to what happened in every band of size: the players given 40 to 50 percent
entered 44.4 percent of the time against 44.8 given, and those given 80 to 90 percent, 86.3 against
85.0. Two small bands of share were off. The 713 who had entered under a quarter of their games
were given 36.3 percent and entered 29.6, and the 111 new players were given 49.4 and entered 59.5.

`swish backtest minutes` over the same season, each step against the one before:

| Minutes | All 26,145 | Teams missing a regular | Second nights | Listed players |
| --- | --- | --- | --- | --- |
| With listings, the baseline before this step | 4.742 | 4.925 | 4.996 | 4.503 |
| With entry by rank | 4.677 | 4.843 | 4.873 | 4.356 |
| Difference | -0.065 | -0.082 | -0.123 | -0.147 |
| With the projected five's ceilings | 4.681 | 4.849 | 4.878 | 4.357 |
| Difference | +0.004 | +0.006 | +0.005 | +0.001 |

Entry by rank was better in every resample on all four, and it took the bias from +0.57 minutes to
+0.45. It is kept. A player's own share had been too high for the fringe of a full roster and too
low for the same players on a night when regulars sat, which is where the gain is largest.

The projected five's ceilings were worse overall in all but 0.1 percent of resamples, by little. They
are switched off, with `projected_role` at 0, and a starter is again whoever started the last game he
entered. It can be tried again now that the five are chosen with a shorter memory:
`swish backtest tune B2 --by minutes --set projected_role=0,1`.

The baseline's minutes on 2024-25 are now 4.677, against 5.131 for the last five games.
