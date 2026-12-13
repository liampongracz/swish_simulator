# Rim protection

Decided 2026-12-12, while building the rest of step 2.5: rim protection (F4), the design's
diminishing returns at the rim. These are the choices the design left open. The code is in
`swish.features.defenders`, `swish.models.against`, `swish.models.laid_out` and
`swish backtest rim-protection`. It follows [the defenders' effects](2026-12-11-the-defenders-effects.md),
which has each defender's effect on whether a two is at the rim (D1) and whether a shot there goes
in (D2), and where the five's effects add up.

**On 2024-25 no weight below 1 helped, and both stay at 1**, which is the five's effects added up
as they were before. The numbers are at the end.

## What is built

- **The five's protection at the rim**, in `swish.models.against.protection`: the strongest rim
  protector of the five, the one most below 0, counts in full, and each other one below 0 counts
  `rest_weight` times. A defender above 0, who lets more through, counts in full. At 1 it is the
  five's effects added up, as before.
- **Two numbers, D1's and D2's `rest_weight`**, one for whether a two is at the rim and one for
  whether a shot there goes in. Both start at 1, and D1 and D2 are raised to version 2 for them.
- **The same in the simulator's arrays**, `swish.models.laid_out.protection`, which a test holds
  to the one-chance draws with both weights below 1.
- **`swish backtest rim-protection`**, which walks the games once and scores the shot zone and the
  make at the rim against the five with the weight at 1, 0.75, 0.5, 0.25 and 0, each against 1.

## The choices

**F4 has no entry of its own.** The design calls it derived: it is how the five's D1 and D2 come
together, not a number read from the games. Its two numbers are tuned numbers of D1 and D2, which
the registry already traces, and the five is put together where the draws are. An entry of its own
would have to name views it doesn't read, which the registry's check of sources refuses.

**The strongest counts in full and the rest by one weight.** The design says the strongest
defender counts most and the rest add less. A weight on everyone after the strongest is the
plainest way to say it, with one number to choose, and 1 is where the fit already is. A weight
falling with each one after (the second by w, the third by w², and so on) was the other way; with
one rim protector in most fives and two in a few, the two would come out much the same.

**Only protection has diminishing returns.** A defender who lets more shots in at the rim is
counted in full, however many there are: two poor rim defenders aren't better than one. So a five
of one strong protector and four who let shots in is the protector plus all four.

**The effects stay fitted as they add up.** D1 and D2 are fitted in one regression in which the
five add up. Fitting them again with the strongest counting more would need the order of the five
inside the fit, which moves as the effects move. The weight is instead chosen on games after the
fit, by the walk forward, so a weight below 1 has to beat the sum on shots the fit hasn't seen.

**D5 is left as it is.** Three-point deterrence is spread over the five, and the design gives it no
diminishing returns.

## What to run

From `swish_sim`, about as long as `swish backtest draws` takes:

```
uv run swish backtest rim-protection --from 2024-10-22 --to 2025-04-13 | tee rim-protection.txt
```

For each draw the line with the lowest log loss, better than 1 in 95% of resamples or more, sets
that feature's `rest_weight`. Where none is, the weight stays at 1 and the five add up.

## On 2024-25

`swish backtest stage-2 --only rim-protection,shot-profile`, run 2026-12-12 on 1,230 games, each
weight against 1:

| `rest_weight` | Shot zone against the five (D1), 211,278 attempts | Better in | Make at the rim (D2), 55,900 | Better in |
| --- | --- | --- | --- | --- |
| 0.75 | 1.36344 against 1.36334 | 0.0% | 0.64745 against 0.64746 | 65.0% |
| 0.5 | 1.36357 | 0.0% | 0.64746 | 47.2% |
| 0.25 | 1.36375 | 0.0% | 0.64749 | 29.2% |
| 0 | 1.36396 | 0.0% | 0.64754 | 14.7% |

- **On the shot zone every weight below 1 was worse, in every resample, and more so the lower it
  went.** Whether a two is at the rim moves with every protector on the floor. A second one keeps
  shots away as the fit says he does, not less.
- **On the make at the rim the weight made no difference** that the resamples could tell, the best
  of them 0.75 in 65.0%.
- **Both `rest_weight` stay at 1**, and the draws are what they were before F4. The code and the
  command stay, so a later season can ask again. The command is out of `swish backtest stage-2`,
  as the commands of the other features not taken up are, and still runs alone.
