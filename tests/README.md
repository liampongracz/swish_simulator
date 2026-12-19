# tests

Tests mirror `src/swish`: one folder per component, plus cross-component tests and fixtures.

- `integration/`: tests that cross components, such as the recorded day.
- `scripts/`: tests of the one-off helpers in the top-level `scripts` folder.
- `fixtures/raw/`: a few real files from each source, including the hard cases.
- `fixtures/recorded_day/`: one game day of saved responses, for the replay tests.
- `fixtures/expected/`: the tables those files must parse to.

`conftest.py` puts every test in the test environment with a temporary folder as its home, so no test can
reach `~/projects/NBA_SIM`. `helpers.py` holds what the tests share.

Rules:

- Fast tests run in seconds on every commit; slow ones (the recorded day, a full rebuild) run before a deploy.
  `uv run pytest` runs the fast ones. A slow test is marked `@pytest.mark.slow` and runs with
  `uv run pytest -m slow`. `-n auto --dist worksteal` runs the fast ones on every core at once, one worker
  for each, as the checks on GitHub and a deploy do. The slow ones run one at a time: some of them time
  real waits, which a busy computer would stretch.
- A database that takes seconds to build, such as a season of made-up games, is built once for the file
  by a fixture with `scope="module"` called `built`, and each test gets a copy from `copy_of` in
  `helpers.py`. Only a fixture takes `built`, never a test, which `test_fixture_rules.py` checks. Such
  a fixture builds with functions that take `Paths`, never by running a swish command.
- A test that wants a database with every migration and seed file uses `seeded_database` in `helpers.py`,
  or the `database` helper of its folder. The database is built once in each worker and copied for each test.
  Only the tests of the commands themselves set one up with `swish doctor`, `db migrate` and `db seed`:
  `test_cli.py`, `db/` and `common/test_doctor.py`.
- A helper or a fixture that puts many rows in the database does it inside `with batch(paths):`, from
  `features/helpers.py`. The rows then go in with one visit and one transaction, where each helper on its
  own opens the database for its one row. A helper that writes rows itself joins the batch by writing
  through `writing(paths)`. Nothing inside a batch may open the database to read it.
- DuckDB has one thread in the tests: `conftest.py` sets `SWISH_DB_THREADS` to 1 for the whole run, since
  a worker on every core would otherwise start a thread for every core.
- No test calls a real source. A collector is tested against saved responses.
- Tests never touch live data. They run in their own environment, in a temporary folder removed afterwards.

Design: [Repository layout](https://docs.google.com/document/d/1dSMqilE7oqz1ozIgC_x8L93159iwZ1p5DiAaTuVWcJY/edit?tab=t.qmn354hhu5b0), section "Tests".
