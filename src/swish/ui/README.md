# swish.ui

The Streamlit app: pages, the query module and charts.

- Design: [UI and overrides](https://docs.google.com/document/d/1dSMqilE7oqz1ozIgC_x8L93159iwZ1p5DiAaTuVWcJY/edit?tab=t.11wtmncyx2ky)
- Decisions: `docs/decisions/2026-12-21-overrides-and-the-ui.md`,
  `docs/decisions/2026-12-30-the-residual-audit-and-the-drift-alarm.md`,
  `docs/decisions/2026-12-30-why-a-projection-moved.md`, `docs/decisions/2026-12-30-what-if-runs.md` and
  `docs/decisions/2026-12-30-the-parlay-page.md`
- May import from: common, db, overrides and the simulator's run files.

## Starting it

`uv run swish live ui` serves the live pages at http://127.0.0.1:8501 and opens them in the browser.
Leave it running, and stop it with Ctrl+C. Nothing else depends on it. `uv run swish ui` serves the dev
ones, and there a page is drawn again when its file is saved.

The pages are served to this computer alone, and there is no login. A deploy doesn't wait for the app.
Afterwards the pages ask for the command to be stopped and started again.

## What is here

| Module | What it does |
| --- | --- |
| `cli.py` | `swish ui`, which hands over to Streamlit. It doesn't import Streamlit, so other commands don't wait for it to load. |
| `app.py` | What Streamlit runs, on every click: the frame around every page, and then the page. |
| `views/` | The pages, one file each. A page asks for stored rows and shows them, and has no SQL. `what_if.py` is a section of the Game page. |
| `chrome.py` | The frame: the day in the address, the health light, the asleep banner, the look for a deploy, and `ask`, which gets a page its data and says on the page when the data is old. |
| `address.py` | What the address says of the page beside the day: the game, the run, the player, the statistic, the backtest and the legs of a parlay. |
| `queries.py` | Every query, as plain functions that take an open connection and give back rows. The only SQL in the UI. |
| `data.py` | How a query reaches the database: `live_query` makes a short visit and keeps the answer for 30 seconds, `history_query` reads the working copy, and `look` asks how things stand this moment, for a page that waits. |
| `disk.py` | What the system's own files say of its health: `read_disk_health`, and `read_drift` for the drift alarm. |
| `sim_charts.py` | The simulated games of one player or one game, read from a run's files, the teammate a projection turns on, who is on the floor by the minute, and the charts of them and of the odds. |
| `adjustments.py` | What moved a projection, in words, from the account the run kept of it. |
| `comparison.py` | A what-if run beside the run it changes: how far each figure moved. |
| `parlay.py` | The chance that several bets all win, counted from the simulated games of their runs, and its fair price. The one place where the UI works out a probability. |
| `score_charts.py` | The chart of the live days' closing line value. |
| `bets.py` | How a bet and its price are named, and which bets are at the user's own sportsbooks. |
| `confirmation.py` | How far the edge confirmation test is, in words. Until it passes every edge is called unconfirmed. The past seasons' figures it is read beside are here too. |
| `format.py` | How times, chances, lines and prices are written, and what each color means. |

## The pages

| Page | Answers |
| --- | --- |
| Slate | What is on today, where the model and the market differ, what is flagged at my sportsbooks and what changed. The app opens here |
| Game | One game and one of its runs: the markets, the simulated box score, how any player's statistic is spread with the market's line on it, the teammate it turns on, why it moved, each team's rotation, a change to try on it before saving it, the odds through the day and who plays |
| Edges | Every priced side of the day, the flagged first, at my sportsbooks or at all of them, with every book's price on the bet that is clicked, and how far the live test is |
| Parlay | The chance that several sides all win, those of one game counted together, beside the single chances multiplied, and the price it breaks even at |
| Overrides | Enter what the data doesn't know, see what is in force and withdraw it, what the last ones changed, whether each type and source helps, and who is entered again and again |
| Performance | How the projections and the flagged bets have done, live or in any recorded backtest: the edge confirmation test, the drift of the last 30 days, the scorecard, and the closing line value day by day |
| Audit | A day's finished games beside what was projected, and each miss too large for chance, to mark as reviewed and write a note on |
| Health | What ran, what failed and what waits for a person |

`/game?date=2026-12-21&game=0022600401&run=…&player=1628369&stat=points` opens the Game page as it was
left. Without a run it shows the newest that passed its checks. `/overrides?game=…&player=…` opens the form
with both chosen, `/edges?books=DraftKings&books=BetMGM` the bets at those books, `/audit?date=…&game=…`
the misses of one game, `/performance?backtest=…` a recorded backtest, and
`/parlay?leg=0022600401:h2h::home:&leg=0022600401:player_points:1628369:over:26.5` a parlay: a leg is its
game, market, player, side and line, with a part it hasn't left empty.

## Rules

- **Nothing is worked out in a page.** Projections, chances and edges are shown as stored. How far apart two
  runs are is worked out in `comparison.py`, and the chance of a parlay, which can't be stored ahead of
  time, in `parlay.py`.
- **One visit a page.** Give a page one query function that asks for all it shows, and call it with
  `chrome.ask`. A page waits 5 seconds for the database at most, and then shows the last answer there was
  with its time.
- **A click that is kept goes in the address**, through `address.py`, so that a page can be bookmarked and
  linked to.
- **A run is shown at the newest odds a flag can stand on.** Once a game has started its run is priced
  against the close too, for scoring alone, and a page doesn't take those odds for the ones to bet at.
- **A run's files may be gone.** What reads them gives nothing then, and the page shows the percentiles
  the database kept.
- **What the UI may not import it says again, and a test holds the two together**: how a statistic is
  counted, how a side of a line is settled, when a projection has two cases, and what the steps of the
  adjustments file are called.
- **The pages write nothing**, but for what `swish.overrides`, `swish.db.run_queue` and
  `swish.db.audit_notes` write.
- **History comes from the working copy**, with `chrome.ask(..., history=True)`, so that a long look back
  never holds the live database.
- **A new page** is a file in `views`, a line in `app.py`, its queries in `queries.py`, and a test that
  loads it with the database empty and with something in it.
- **A color means something**: blue is the model, grey is the market, and green, amber and red say how
  something stands.
- **Don't call the folder of pages `pages`.** `app.py` says why.
