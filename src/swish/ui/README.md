# swish.ui

The Streamlit app: pages, the query module and charts.

- Design: [UI and overrides](https://docs.google.com/document/d/1dSMqilE7oqz1ozIgC_x8L93159iwZ1p5DiAaTuVWcJY/edit?tab=t.11wtmncyx2ky)
- Decisions: `docs/decisions/2026-12-21-overrides-and-the-ui.md`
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
| `views/` | The pages, one file each. A page asks for stored rows and shows them, and has no SQL. |
| `chrome.py` | The frame: the day in the address, the health light, the asleep banner, the look for a deploy, and `ask`, which gets a page its data and says on the page when the data is old. |
| `queries.py` | Every query, as plain functions that take an open connection and give back rows. The only SQL in the UI. |
| `data.py` | How a query reaches the database: `live_query` makes a short visit and keeps the answer for 30 seconds, `history_query` reads the working copy. |
| `disk.py` | What the system's own files say of its health: `read_disk_health`. |
| `format.py` | How times, chances, lines and prices are written, and what each color means. |

## The pages

| Page | Answers |
| --- | --- |
| Health | What ran, what failed and what waits for a person |

## Rules

- **Nothing is worked out in a page.** Projections, chances and edges are shown as stored.
- **One visit a page.** Give a page one query function that asks for all it shows, and call it with
  `chrome.ask`. A page waits 5 seconds for the database at most, and then shows the last answer there was
  with its time.
- **The pages write nothing**, but for what `swish.overrides` and `swish.db.run_queue` write.
- **A new page** is a file in `views`, a line in `app.py`, its queries in `queries.py`, and a test that
  loads it with the database empty and with something in it.
- **A color means something**: blue is the model, grey is the market, and green, amber and red say how
  something stands.
- **Don't call the folder of pages `pages`.** `app.py` says why.
