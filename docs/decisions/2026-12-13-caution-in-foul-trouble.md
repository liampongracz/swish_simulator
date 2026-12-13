# Caution in foul trouble

Decided 2026-12-13, for step 2.1c of the minutes and rotation model, foul trouble. It adds to
[foul trouble](2026-12-11-foul-trouble.md) and to the fourth run of
[stage 2 in the loop](2026-12-13-stage-2-in-the-loop.md).

The code is `swish.features.fouls` (E6, version 2), `swish.models.foul_trouble` and the loop's
`_charge`.

## Why

Foul trouble drawn in the game was switched off for every foul but the fifth, because the templates
are real rotations that hold their own sits for fouls. With it so, simulated players fouled out
0.23 times a team-game against 0.09 real: a player on four or five fouls played on wherever his
template had him, and was charged at his usual rate. Real players in foul trouble foul less, and
the design names it, as a candidate at stage 3: "foul trouble on a defender's own foul rate" (H4).
It is brought forward here because the foul-outs are wrong now.

## What E6 measures

For each number of fouls a player can hold, 0 to 5, the feature counts the half-minute steps of
regulation players were on the floor holding that many, and the fouls charged to them then, over
this season and last, as of the Monday. Each player's fouls held at each count are set against what
his own rate over all his steps would give, and the counts are summed over the league:

    charged_holding_n = (fouls charged holding n + 25) / (fouls his own rate gives holding n + 25)

with what his own rate gave as its sample. A step counts for the fouls held as it began. A foul
counts where he was on the floor at its step or the one before, as the table of sits has it, and
overtime isn't counted.

- **Against his own rate.** A foul-prone player is on the floor with four fouls more often than a
  careful one, so the league's rate holding four would look high for the wrong reason. Set against
  each player's own, a number below 1 is what holding the fouls does.
- **Pulled toward 1 by 25 fouls.** Few players are on the floor holding five, and none of them for
  long. A starting value, `CAUTION_K`.
- **What it leans.** A night on which a player fouls more than his own rate is a night he reaches
  four fouls, so the counts high in that night lean toward 1. A number is, if anything, nearer 1
  than the truth.

## What the loop does

A foul by the defense is charged to one of the five on the floor by each one's strength at drawing
it. Each one's strength is multiplied by the number for the fouls he holds, so a player holding
four or five is charged less and his teammates more. The five's fouls are as many as before.
Nobody is careful while foul trouble is switched off as a layer, and a player is careful whatever
`foul_trouble_from` says, since that setting is about sits, which the templates already hold.

## On 2024-25

E6 as known before 15 January 2025 (this season and last), how often a player is charged with a
foul holding each number against his own rate, with the fouls his rate gives as the sample:

| fouls held          | 0     | 1     | 2     | 3     | 4     | 5     |
| ------------------- | ----- | ----- | ----- | ----- | ----- | ----- |
| charged, against own | 0.96  | 1.03  | 1.03  | 1.07  | 1.04  | 0.87  |
| fouls his rate gives | 32,319 | 19,896 | 11,173 | 4,944 | 1,723 | 361  |

Only a player on five fouls is careful, and by 13 percent. On three and four he is charged a
little more than his rate, which is the lean above: the nights a player reaches three or four are
his foul-prone nights. The true caution is stronger than this measures, by how much this can't say.

**What it does to foul-outs: nothing yet.** Every 41st game of 2024-25 (30 games) was played 400
times with the caution as E6 has it and again with every number 1, on the same seeds: players
fouled out 0.239 times a team-game either way (a difference of -0.000, with a standard error of
0.005). A player on five fouls is charged less, and one on three or four a little more, and the two
cancel. The caution is kept, as the design's H4 and as the place a better measure goes: one that
sets a player's fouls holding each number against his own rate that same night, which the lean
above calls for, would say how careful a player really is.

The season check on a tenth of 2024-25 (124 games in three stretches of dates, 100 runs each, as in
[the reconciliation](2026-12-13-the-reconciliation.md)): players fouled out 0.224 a team-game
against 0.085 real, and 0.263 with nobody sat and nobody careful ("No fouls"). Sitting a player on
his fifth foul and the caution together take off about a quarter of the gap, so most of it is
still there. What is left is what the handoff named: the templates are real rotations, which hold
the sits of the night they come from and not of the simulated one, so a simulated player who picks
up his fourth foul early plays on where his template has him. The fix is the design's, templates
"from competitive stretches with no foul trouble", with the sits drawn from the second foul on
(`foul_trouble_from = 2`) once they are. That is the next step of 2.1c, and the caution stays, as
the design's H4.

## To run

On the MacBook, from `~/projects/NBA_SIM/swish_sim`:

```
uv run swish db copy
uv run swish backtest simulator --from 2024-10-22 --to 2025-04-13 --every 10
```

The players fouled out are under "the game's facts", and beside them under "No fouls", which plays
the same games with nobody sat and nobody careful.
