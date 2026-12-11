# Shooting fouls and free throws

Decided 2026-12-11, while building step 2.2b: whether a shot draws a shooting foul, whether a
fouled shot goes in, and whether each free throw does, each from the player's own rate. These are
the choices the design left open. The code is in `swish.features.offense`, `swish.models.draws` and
`swish.backtest.draws`. It builds on [player offense rates](2026-12-11-player-offense-rates.md).

**Nothing here has been run on real seasons yet.** Every k and half-life is a starting value. What
to run is at the end.

## What is built

| Feature | What it gives each rostered player | Read by the draw |
| --- | --- | --- |
| C5 Shooting fouls drawn | `two_foul_rate` and `three_foul_rate`, for each try, and `two_and_one_share`, the share of his fouled twos that go in | Shooting foul, and make through a foul |
| C7 Free-throw accuracy | `free_throw_accuracy` | Each free throw |

Both enter at stage 2. The league's numbers come with them as values of the game: its two foul
rates, the share of fouled twos and of fouled threes that go in, how many times likelier a foul is
at the rim than on another two, and its free-throw accuracy.

## A try

The box score counts no field goal attempt for a shot that drew a foul and missed. The simulator
draws the zone, then the foul, then the make, so what it draws a foul for is a **try**: a field
goal attempt or a fouled miss. The design says the same: C5 "counts missed shooting fouls in its
attempt denominator".

- **The fouls a player draws are for each try**, for twos and for threes. A fouled miss has no
  zone in most seasons, and it has what the shot was worth from the number of free throws, so the
  rate is by the shot's value, as the catalog has it.
- **A fouled three's rate is pulled by its own k**, `three_k`, far larger than the twos'. About
  one three in fifty draws a foul, so a player's own rate takes many hundreds of tries to show.
- **The share of fouled shots that go in is the player's for twos and the league's for threes**,
  as the design has it. His is counted over both seasons at once and pulled toward the league's by
  `and_one_k` fouled tries.
- **The prior is last season's rate, pulled toward the league's.** The catalog's prior is the
  role. That waits with the role prior of C1, C2 and C8.

## The rim against the other twos

The catalog asks for "rim against other twos as a league ratio". A made shot through a foul has
its zone. A fouled miss has the zone the feed's label gives it, which it does in some seasons and
not in others.

- **The fouled misses with no zone are shared between the rim and the rest as those with one
  are.** The ratio is then the rim's fouls for each try over the other twos', across the league
  over this season and last. A window with one season labelled and one not still gives a ratio,
  from the season that has the labels.
- **Under 200 labelled fouled misses there is no ratio**, and a foul is taken to be as likely on
  any two. A handful of labels would give a ratio from nothing.
- **The model splits each player's rate by the ratio** (`foul_by_zone`). His rate at the rim is
  the ratio times his rate on other twos, and the two are set so that over his own tries in the
  half court the fouls for each two-point try are what C5 says. The design asks for this: the
  ratio is "normalized per player by their two-point rim share so each player's overall two-point
  foul rate stays exact". The split is found by halving, as the tries themselves depend on it.
- **The same split is used in transition.** A player's tries in transition are more often at the
  rim, so he draws more fouls there than his rate over all his twos, as players do.

## The zones of tries

C2 is a player's mix of field goal attempts. His tries have more shots at the rim than his
attempts do, as the rim is where the fouled misses are. Drawing a simulated shot's zone from the
mix of attempts and then a foul would give him too few shots at the rim and too few attempts
everywhere a foul is likely.

`tries` puts the fouled misses back. Of the tries from a zone, the box score counts as attempts
those that drew no foul and those that went in through one, so each zone's share of his tries is
its share of his attempts over that. Drawn in the simulator's order, zone and then foul and then
make, his attempts by zone, his fouls for each try and his makes through a foul all come out as
his rates have them. A test holds this.

C2 and C3 are unchanged: the mix is still of attempts, which is what the box score and the zone
draw's score can see in every season.

## Free-throw accuracy

- **From the box score.** It has every free throw: those of a shooting foul, of a foul in the
  penalty and of a technical. A chance has only the first.
- **Three seasons, where the catalog has the career.** The statement that counts the other rates
  reads three seasons of a player's games, and C7 reads the same rows. At a half-life of 160 of
  his own games, with each offseason counted as 20 more, a game of a fourth season back would
  count for under a third of a new one. If tuning asks for a longer half-life, the window is what
  to widen.
- **Pulled toward the league's by k free throws**, 30 to start. Players differ far more in this
  than chance alone makes them, so a player's own rate shows within a few dozen attempts.
- **The design's candidate, a league shift for the first free throw of a trip, isn't built.**

## The score

`swish backtest draws` gains three lines, each by log loss against the league's rates:

- **Shooting foul**: whether a try drew one, by what the shot was worth and not by its zone, as a
  fouled miss has a zone in some seasons only.
- **Through a foul**: whether a fouled try went in. A fouled three goes in at the league's rate
  for every player, so only the twos can tell the two versions apart.
- **Free throw**: whether each free throw of a trip from a shooting foul went in.

The design's other test of this step, free throw attempts per game, needs simulated games. It
waits for the simulator to read these rates.

`swish.models.draws.offense` gives no rates for a game whose context lacks a league rate. Before
the league has had a fouled three, one is taken to go in as often as a fouled two, so that the
first days of a first season aren't lost for it.

## What to run

From `swish_sim`, after `uv run swish db copy`:

```
uv run swish features leaks --at "2025-01-15 17:00" --stage 2
uv run swish backtest draws --from 2024-10-22 --to 2025-04-13
```

The leak check should say no feature changed. The backtest should show the players' rates below
the league's on the shooting foul, the make through a foul and the free throw. Free throws should
win by the most for each row, as players differ most in them. The make through a foul may be no
better than the league's: a player has few fouled twos a season, and if it isn't, `and_one_k` goes
up until the league's share is all that is left.

Still to do: tune each half-life and k by this score on 2022-23 to 2024-25, with `swish backtest
tune C5 --draw foul`, `--draw through` and `swish backtest tune C7 --draw free-throw`, and check
free throw attempts per game once the simulator reads these rates.
