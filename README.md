# swish_simulator

Swish projects NBA games by simulating them possession by possession, prices player props and game markets
from the simulations, and compares those prices with the books. It runs on one Mac: cron starts the jobs,
the data sits in a local DuckDB database, and a Streamlit app shows the results.

The design lives in the design doc, one tab per component. The folder layout is explained in its
[Repository layout](https://docs.google.com/document/d/1dSMqilE7oqz1ozIgC_x8L93159iwZ1p5DiAaTuVWcJY/edit?tab=t.qmn354hhu5b0) tab.

**Status:** the folder skeleton and the project setup (step G1). The `swish` command exists and has no
commands of its own yet.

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

You need [uv](https://docs.astral.sh/uv/) 0.11 or newer (`brew install uv`). uv installs Python 3.12 itself.

```
git clone git@github.com:liampongracz/swish_simulator.git ~/projects/NBA_SIM/swish_sim
cd ~/projects/NBA_SIM/swish_sim
uv sync                      # installs Python 3.12 and every package into ./.venv
uv run pre-commit install    # turns on the checks that run before each commit
uv run swish --version       # prints the checkout and the environment in use
```

## The Python environment

Every package installs into a virtual environment, `.venv`, inside the checkout. Nothing is installed into
the Mac's own Python, Homebrew's Python or any other project, so this project can't conflict with them.

- **One environment for each checkout.** `swish_sim/.venv` and `swish_sim_live/.venv` are separate folders,
  each built from `uv.lock` by `uv sync` run inside that checkout. `.venv` is never committed.
- **Each runs its own code.** An environment installs the `src/swish` of the checkout it sits in. The
  `swish` command in the working clone can't run the live copy's code, or the other way round.
- **Python is uv's own.** `pyproject.toml` tells uv to use a Python 3.12 that uv installed, never Homebrew's
  or the system's. A `brew upgrade` can't break either environment.
- **Nothing to activate.** Inside a checkout, start everything with `uv run`, as in `uv run swish` or
  `uv run pytest`. From anywhere else, such as a crontab line, give the full path:
  `~/projects/NBA_SIM/swish_sim_live/.venv/bin/swish`.
- **The live copy has no development tools.** Its environment is built with `uv sync --locked --no-dev`,
  which installs exactly what `uv.lock` names and fails if the lock file is out of date. The deploy command
  will run this; until it exists, it is the one command to run by hand in `swish_sim_live`.
- **It is checked.** `uv run swish --version` prints the code folder and the environment, and a test fails
  if the suite runs from anything but its own checkout's `.venv`.
- **Easy to rebuild.** Delete `.venv` and run `uv sync`. Nothing else lives there.

Two things would defeat this, so avoid them: setting `UV_PROJECT_ENVIRONMENT`, which points uv at another
folder, and running `pip install` by hand. With another project's environment activated in the shell,
`uv run` still uses this checkout's `.venv` and says so.

## Everyday commands

| Command | What it does |
| --- | --- |
| `uv run swish` | The one command that starts everything; lists what it can do |
| `uv run pytest` | The fast tests, which include the import rules. `uv run pytest -m slow` runs the slow ones |
| `uv run ruff check` and `uv run ruff format` | Lint and format |
| `uv run mypy` | Types |
| `uv run lint-imports` | The table of allowed imports from `src/swish/README.md`, with details |
| `uv run pre-commit run --all-files` | Every check that runs before a commit |

Before each commit, pre-commit runs ruff, scans for keys, and blocks data files, the outside settings file
and anything over 1 MB outside `tests/fixtures`. GitHub runs the same checks, the types and the fast tests
on every push.

## Changing a dependency

Every version is pinned: direct dependencies in `pyproject.toml`, and everything they bring in, in
`uv.lock`. To add or upgrade a package, change its pin in `pyproject.toml`, run `uv lock` and commit both
files. The versions of the pre-commit hooks are in `.pre-commit-config.yaml`, and those of uv and the
GitHub actions are in `.github/workflows/checks.yml`.
