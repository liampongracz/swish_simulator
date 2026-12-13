# swish.pricer

Projections, the market's view, edges and the settle rules.

- Design: [Pricer](https://docs.google.com/document/d/1dSMqilE7oqz1ozIgC_x8L93159iwZ1p5DiAaTuVWcJY/edit?tab=t.o29t2xkrs89f)
- May import from: common, db and the simulator's run files.

**Status:** the pricer isn't built yet, except for what stage 2 enables for it: the chance of a
double-double and of a triple-double, counted from a run's simulated box scores in
`milestones.py`. What was chosen is in
[the stage 2 gate](../../../docs/decisions/2026-12-13-the-stage-2-gate.md).

| File | What it does |
| --- | --- |
| `milestones.py` | `milestones_of` says which simulated games each player reaches a double-double and a triple-double in, two or three of his points, rebounds, assists, steals and blocks at 10 or more, and `milestone_chances` gives each player's chance of each over the simulated games he entered. |
