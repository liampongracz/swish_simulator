# The role prior of a chance

Decided 2026-12-11. The design has every rate built in layers: "the league rate for the player's
role cluster and size, or for the draft slot and age of a rookie (P5), then the player's previous
seasons adjusted for age, then the current season. Rookies and players with few minutes lean on
the first layer." At stage 2 the first layer has been the league's one rate for everybody, and the
notes of steps 2.2a and 2.2c left the role for later. This note adds it, as a switch that is off
until it has been scored.

**Nothing here has been run on real seasons yet.** What to run is at the end.

## Why it matters

A rookie center with nothing behind him was given the league's shot mix, which is roughly two fifths
threes, the league's share of the rebounds, which is a guard's and a big's averaged, and the
league's block rate. Every team plays a few players like that, and early in a season most players
have little of this season behind them. Stage 1 has the same prior for its per-minute rates
(C12), and it was kept there on 2024-25: for the players with no game of an earlier season it was
better in every resample on assists, threes, blocks and turnovers.

## What is built

**A switch, `role_prior`, in ten features.** With it on, the oldest layer of a player's rate is
pulled toward what the players of his roles do, in place of the league's rate:

| Feature | The rate |
| --- | --- |
| C2 | the shot mix in the half court |
| C5 | shooting fouls drawn, on twos and on threes |
| C8 | turnovers with a steal and without |
| C4 | the assisted share of his makes, by zone |
| C9 | his assists over his teammates' makes |
| C10, D6 | his share of the rebounds on each side |
| D3 | his blocks over the opponents' misses, by zone |
| D4 | his steals |
| D7 | the shooting fouls he is charged with |

**The roles are stage 1's.** The guards, the wings and the bigs, with soft edges: each of the
league's players belongs to each by his position score (P3). A role's rate is the league's
players' counts added up, each player counted by his score for the role, over the same seasons
and as of the same Monday as the league's own rate. A player on tonight's rosters belongs to each
role as P4 has it: by his own scores where he has played, by his listed position where he
hasn't, and by some of each with few minutes. His prior is the three roles' rates counted by how
far he belongs to each.

**Nothing else moves.** The ks are what they were, so are the league's own numbers, and a player
with seasons behind him is pulled toward the role's rate only through his oldest layer. A player
with no role, as one who isn't on file and hasn't played, has the league's. So has everybody where
a role has nothing to count a rate over.

**The scoring is one command.** `swish backtest role-priors` walks the dates once and scores every
draw of a chance twice, with the switch off in all ten features and with it on in all ten. `swish
backtest tune` can also try one feature's switch by one draw, as in
`--draw zone --set role_prior=0,1` for C2.

## What was chosen, and what was left

- **Off to begin with.** C1, C2, C3 and C8 were kept on 2024-25 with the league's rate as their
  first layer. With the switch off every value is what it was, so nothing kept changes until the
  switch has been scored.
- **The role, and not yet the size.** The catalog has size (P2) as the prior for rebounding,
  blocks and steals. The position scores are themselves read from rebounds, blocks, assists and
  threes, so a big by his scores is a rebounder and a shot blocker. For a player who hasn't played
  the listed position is all there is. Height and weight would say more of him, and that is the
  next thing to try if the switch helps.
- **Not usage (C1).** A strength comes out of a fit of who ended each chance, and its prior is a
  fifth. A role's strength would need the fit run once to say what the roles' are. Left for now.
- **Not accuracy (C3) or free throws (C7).** Accuracy's prior is already the league's for the
  zone moved by what the player makes in the other zones of its kind.
- **Not the draft slot or age.** The design has them for a rookie's first layer. Stage 1 has both
  for its per-minute rates, and they are for a later pass here.
- **The score is over every chance.** Most chances are ended by players with a season behind
  them, whom the switch hardly moves, so the gain to look for is small and steady. A score over
  the players with little behind them alone would show more, and is the next thing to add if the
  whole says too little.

## To run

```
uv run swish db copy
uv run swish backtest role-priors --from 2024-10-22 --to 2025-04-13
```

A draw whose loss is lower with the switch in nearly every resample has its features' switches
turned on, each with a raised version. One that is no better stays off.
