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
  `uv run pytest -m slow`. `-n auto` runs either on every core at once, one worker for each, as the checks on
  GitHub do.
- A test that wants a database with every migration and seed file uses `seeded_database` in `helpers.py`,
  or the `database` helper of its folder. The database is built once in each worker and copied for each test.
- No test calls a real source. A collector is tested against saved responses.
- Tests never touch live data. They run in their own environment, in a temporary folder removed afterwards.

Design: [Repository layout](https://docs.google.com/document/d/1dSMqilE7oqz1ozIgC_x8L93159iwZ1p5DiAaTuVWcJY/edit?tab=t.qmn354hhu5b0), section "Tests".
