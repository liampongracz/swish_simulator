# swish_simulator

Swish projects NBA games by simulating them possession by possession, prices player props and game markets
from the simulations, and compares those prices with the books. It runs on one Mac: cron starts the jobs,
the data sits in a local DuckDB database, and a Streamlit app shows the results.

The design lives in the design doc, one tab per component. The folder layout is explained in its
[Repository layout](https://docs.google.com/document/d/1dSMqilE7oqz1ozIgC_x8L93159iwZ1p5DiAaTuVWcJY/edit?tab=t.qmn354hhu5b0) tab.

**Status:** folder skeleton only. No code yet.

## Where things are

| Folder | What it holds |
| --- | --- |
| `config/` | Settings, one TOML file per component, and the scheduler's jobs file |
| `database/` | Migrations, seed files, corrections and the data dictionary |
| `src/swish/` | All the code, one folder per component |
| `tests/` | Tests, laid out like `src/swish`, and their fixtures |
| `notebooks/` | Exploration only; nothing imports from here |
| `scripts/` | One-off helpers that are not part of the system |
| `deploy/` | The crontab lines and the setup notes for the live copy |
| `docs/` | A link to the design, the runbook and decision notes |

## Where the data lives

Nothing the system fetches, parses, fits or simulates is committed. Everything it produces sits under one
home folder outside the repository, `~/projects/NBA_SIM` unless `SWISH_HOME` says otherwise:

```
~/projects/NBA_SIM/
├── swish_sim/          the working clone of this repository, where editing happens
├── swish_sim_live/     the live checkout, which cron runs at the deployed commit
├── settings/           config.toml: keys and this Mac's settings; never in git
└── data/
    ├── live/           db, archive, plans, models, features, contexts, runs,
    │                   backtests, exports, state and logs for the live system
    └── dev/            the same folders, for development
```

`SWISH_ENV` picks the environment. Cron sets it to `live`; unset means `dev`, so a command typed in the
working clone can't reach live data by accident. Never edit `swish_sim_live` by hand: it only moves to a
new commit through the deploy command, from code pushed to `main`.

## Setup

Coming with setup step G1: `pyproject.toml`, the `uv` lock file, Python 3.12, the `swish` command and
the checks on GitHub.
