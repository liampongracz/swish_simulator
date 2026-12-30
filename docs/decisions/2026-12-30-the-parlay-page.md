# The Parlay page

Decided 2026-12-30, from Liam's plan for step 5 of the post-pricer roadmap. This is its last part (5D, UI
step U8). The Parlay page gives the chance that several bets all win, beside what the single chances
multiplied would say, and the price it breaks even at. The counting is in `swish/ui/parlay.py`, the page in
`swish/ui/views/parlay.py` and its rows in `swish/ui/queries.py`. There is no migration.

## What a leg is

- **A side of a line the pricer priced.** The pickers offer every line stored for a game's newest live run
  that passed its checks, and start at the market's own line. A statistic's alternate lines are listed with
  its own.
- **A leg names its game and not its run**, as `leg=0022600401:player_points:1628369:over:26.5` in the
  address. When a newer run is made the page counts the same legs on it. The legs of one game are therefore
  always counted on the same simulated games.
- **It is settled as the pricer settles it.** The UI may not import the pricer, so the rules are said again
  in `ui/parlay.py`. `tests/ui/test_parlay.py` counts every line stored for a run again from the run's files
  and gets the stored chance, push share and fair price to the last digit. It also holds every priced market
  of the seed file to `swish.pricer.model`, on whole and half lines, for the baseline and the played games.
- **Up to 12 legs.**

## Legs of one game

- **The chance is a count**: the simulated games in which every leg wins, over the games in which every leg
  stands. The page shows both numbers, and the sampling error `sqrt(p(1 - p) / N)`.
- **A leg on a player who sits is void**, as a prop is at a sportsbook, and the pricer counts his props over
  the games he plays in. So the legs of a game are counted over the simulated games in which everyone named
  takes the floor, and the page says how many that is when it isn't all of them. For one leg this is the
  stored chance. Counting a void leg as a loss would make every parlay on a doubtful player look unlikely
  for the wrong reason.
- **The correlation lift is the chance over the product of the single chances.** It is called linked only
  when the two are further apart than two sampling errors. The error used is the larger of the count's own
  and the one independent legs would have, since a count of no wins has none of its own.

## The fair price and pushes

A leg on a whole number can push. The chance shown is of every leg winning outright. The fair price allows
for the usual rule, that a push takes its leg out and the parlay goes on as one of the legs left:

- **The smaller parlay is paid at its own fair price**, worked out the same way, and with no leg left the
  stake comes back. A book pays the smaller parlay at its own price, which isn't collected, and the fair one
  is the only one that adds no edge of its own.
- **It agrees with everything it should.** For one leg it is the pricer's fair price. For independent legs it
  is exactly the product of their fair prices, pushes and all. Where no leg can push it is one over the
  chance.
- **There can be no fair price although the legs win.** Two legs of a game that push in each other's wins
  can be paid the whole stake back by the smaller parlays alone. What a win would have to pay is then nothing
  or less, so the page shows no price and says why.
- **Some books count a push as a loss.** Where a push can happen, the page also says the fair price at one
  of those, which is one over the chance.

## Different games

Games are simulated separately, so their chances are multiplied, and so are their fair prices. The sampling
error is that of a product of separate counts. A table under the figures has each game's own part.

## What little rests on

- **Fewer than 30 wins is a small count.** A game whose legs all win in fewer than 30 simulated games is
  named in a warning, with the count and its sampling error. The rule is for each game and not for the
  product, since that is where the counting is done.
- **No wins has no price.** The page says that the chance is too small to count or that the legs can't win
  together.
- **There is no edge.** Books' parlay prices aren't collected, so nothing on the page says whether a parlay
  is worth betting.

## When there is nothing to count

- **A run whose files were dropped** can't have its legs counted together. The page names the game and offers
  no leg of it. One leg of such a game, from an old address, still counts by the chance the pricer stored, and
  two or more give no figure at all rather than a product that would pass for one.
- **A player who isn't in the run**, or a statistic the baseline doesn't draw, leaves its leg with no chance,
  and the page asks for it to be taken out.
- **What isn't a leg in the address is left out**: a game of another day, or a market nothing is priced on.

The legs of a day are kept while other pages are looked at, and another day starts with its own.
