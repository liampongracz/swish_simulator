# config

Settings: anything a person might change without changing code. They live here, in git, so a changed
threshold is a commit that can be reviewed and traced, and every run records the commit (and so the
settings) it used.

- One TOML file per component, such as `collectors.toml`, `parsers.toml` and `pricer.toml`.
- `jobs.toml`: the four lanes with their time limits, the laptop's wake time and how long it is held awake, and when an alert goes to the phone (quiet hours, the hourly limit and each check's threshold), what the weekly tidy step keeps, and the scheduler's list of jobs (lane, due rule, the day of the week for a weekly job, command and what it waits for).
- `features.toml`: the feature registry. Every feature the builder computes is declared once there, with its half-life, k and tuned numbers. Changing one makes a new feature set.
- `simulator.toml`: the base seed every game's seed is made from, how many games a run and a screening run simulate, the size of a block, and the spread of a game's total until the feature builder fits one.
- `config.example.toml`: the shape of the outside settings file, with no real values.

API keys and this Mac's own paths never go here. They live in `~/projects/NBA_SIM/settings/config.toml`,
readable only by its owner. Fitted numbers, such as model parameters, are not settings either; they are
saved under the data folder and recorded in `model.model_versions`.

One loader in `swish.common` reads every file, checks each value's type and range when a program starts,
and refuses to start on a key it doesn't know. Each file has a model in `swish/common/settings.py` that
names its keys. A `.toml` file here without a model stops the program too, so a misnamed file is caught.

Design: [Repository layout](https://docs.google.com/document/d/1dSMqilE7oqz1ozIgC_x8L93159iwZ1p5DiAaTuVWcJY/edit?tab=t.qmn354hhu5b0), section "Settings and keys".
