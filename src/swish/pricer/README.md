# swish.pricer

Projections, the market's view, edges and the settle rules.

- Design: [Pricer](https://docs.google.com/document/d/1dSMqilE7oqz1ozIgC_x8L93159iwZ1p5DiAaTuVWcJY/edit?tab=t.o29t2xkrs89f)
- May import from: common, db and the simulator's run files.
- Settings: `config/pricer.toml` (`PricerSettings` in `swish.common.settings`).

**Status:** steps P1 to P7 are built. A run's simulated games are summarized into
output.projections and priced at every line worth storing into output.market_projections; each odds
snapshot is cleaned, has its vig taken off both ways and is read into market.consensus; and the
model is set beside the market, with the best price on offer, the flag and its status, in
output.market_edges. A stored run is priced again against later snapshots from its kept games in
0.4 seconds, with nothing simulated. Props are priced end to end: standard, the five sums, alternate
lines, milestones and, from stage 2, double-doubles and triple-doubles. The stage 2 gate scores
prop log loss against the closing line, and `swish backtest market-reference` (step P5) scores the
vig methods and the sharp book's weight once the development seasons' odds are in the working copy.
`swish backtest edges` scores every priced side against the close and what happened on past
seasons, and `swish backtest live` does it for the live runs each morning
([closing line value](../../../docs/decisions/2026-12-20-closing-line-value.md)).
What was chosen is in [the pricer](../../../docs/decisions/2026-12-16-the-pricer.md).

Its three parts are pure arithmetic, with no database: they can be checked by hand and tested in
milliseconds. `price.py` and `store.py` are the only files that read or write tables.

| File | What it does |
| --- | --- |
| `stats.py` | Reads a player's statistic by its name in market.markets from whichever columns a stage gives (stage 1's own names, the loop's box score), adds up the sums the books post, and leaves out stage 1's statistics it drew no rate for. |
| `settle.py` | The settle rules. `Distribution` keeps a settled number sorted and counts any side of any line's wins, pushes and losses in one search; `Shares` gives the win share, the chance given no push, its sampling error, the fair price and the expected profit of a price; `fair_line` is the half point nearest an even chance. |
| `model.py` | `Model` reads one run's simulated games through the settle rules: the margin, the total, and each player's statistic over the games he took the floor in, double-doubles and triple-doubles from stage 2. |
| `milestones.py` | `milestones_of` says which simulated games each player reaches a double-double and a triple-double in, two or three of his points, rebounds, assists, steals and blocks at 10 or more, and `milestone_chances` gives each player's chance of each over the simulated games he entered. |
| `summarize.py` | Part 1: each player's, team's and the game's projections (mean, standard deviation, percentiles, chance of playing, two peaks) and the priced lines to store. |
| `consensus.py` | Part 2: cleans a snapshot's prices with a report of what was dropped and why, takes the vig off in proportion and by the power method, picks the market's line, and takes the weighted median across books into `ConsensusRow`s. |
| `compare.py` | Part 3: the edge, the best price at any line, off-market prices, the blend at the market's line and at the best price's, the flag read on the second, the expected profit it gives, and the status, for each side of each line. A market with no blend weight is never flagged. |
| `blend.py` | The log-odds blend, the blend at another line than the market's (`blend_at`), the weight with the lowest log loss, and the market weight test. |
| `checks.py` | The pricer's sanity checks: shares that sum to one and mirror, lines in order, percentiles in order, the margin and the moneyline agreeing, team points from player points, and devigged chances that sum to one. A run whose pricing fails one gets no row in `output.projection_runs`. |
| `price.py` | Runs the three parts for a run (`price_run`), for a stored run again (`reprice`), and for every new snapshot (`update`), and builds market.consensus (`build_consensus`). `price_reference` runs part 3 against the snapshots that decide a run's flags with nothing written, which the backtest replays past cutoffs with, and `reference_snapshots` names those snapshots for a stored run. |
| `store.py` and `queries.py` | What the pricer reads and writes. |
| `cli.py` | `swish pricer consensus`, `price`, `reprice` and `update`. |

| Command | What it does |
| --- | --- |
| `uv run swish pricer consensus` | Reads the odds snapshots of the last two days it has not read yet into market.consensus, and prints what cleaning left out and why. `--game` reads a game's, `--all` every one, as after `swish parse rebuild`, and `--missing` every one not read yet, of any age, which takes up a long first read that stopped |
| `uv run swish pricer price RUN` | Prices a kept run, by its folder or ID: its row, projections, priced lines and edges against the snapshots made for its cutoff, 15 minutes after a morning or afternoon cutoff, and the close. `--only-posted` stores the posted lines alone |
| `uv run swish pricer reprice RUN_ID` | Prices a stored run again against every snapshot since its cutoff, or those named by `--snapshot`, from its kept games |
| `uv run swish pricer update` | What the `price_odds` job runs every minute: each new snapshot into market.consensus, and the newest live run of each of its games priced against it. A scored run that a later run overtook before its own snapshot arrived is priced against that snapshot too, and so is its shadow run while the scored run is the newest of its cutoff |
