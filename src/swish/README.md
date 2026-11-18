# src/swish

All the code, as one Python package with one folder per component. The table runs in the direction data
flows: a folder may import only from folders above it, and a test enforces that.

| Folder | What it does | May import from |
| --- | --- | --- |
| `common/` | Paths, settings, the clock, logging and the environment guard. Only this folder knows where anything sits on disk. | Nothing else in swish |
| `db/` | The one door to the database, the migration runner and the seed loader. | common |
| `archive/` | Writes and reads raw files, their companion files and the manifest. The raw files themselves live under the data folder. | common and db |
| `collectors/` | The eight collectors, the day's plan files, pacing and the pull log. | common, db and archive |
| `parsers/` | The nine source parsers, the five builders, name matching and the checks. | common, db and archive |
| `features/` | The feature builder, with one module for each feature group of the catalog. | common and db |
| `models/` | The baseline, minutes and possession models: fitting and loading. | common, db and features |
| `overrides/` | The override rules, and which overrides apply at a cutoff. | common and db |
| `simulator/` | The run steps, the three stages, run files and the run checks. | common, db, features, models and overrides |
| `pricer/` | Projections, the market's view, edges and the settle rules. | common, db and the simulator's run files |
| `backtest/` | The harness, scoring, reports and the residual audit. | common, db, features, models, overrides, simulator and pricer |
| `scheduler/` | Lanes, jobs, the run queue, alerts, the health summary and deploy. | every folder above it, because it starts their commands |
| `ui/` | The Streamlit app: pages, the query module and charts. | common, db, overrides and the simulator's run files |

Rules that hold in every folder:

- Every component folder has a `README.md`, an `__init__.py` that lists what other components may call,
  and (once it has commands) a `cli.py`.
- Other components import from a folder's top level only. Anything deeper is that component's own business.
- SQL lives only in `database/migrations` and in a `queries.py` module inside the component that needs it.
- Only `common` knows paths. No other module joins folder names together.

`cli.py` here will be the `swish` command, which gathers each component's commands.

Design: [Repository layout](https://docs.google.com/document/d/1dSMqilE7oqz1ozIgC_x8L93159iwZ1p5DiAaTuVWcJY/edit?tab=t.qmn354hhu5b0), section "The code".
