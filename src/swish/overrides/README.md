# swish.overrides

The override rules, and which overrides apply at a cutoff.

- Design: [UI and overrides](https://docs.google.com/document/d/1dSMqilE7oqz1ozIgC_x8L93159iwZ1p5DiAaTuVWcJY/edit?tab=t.11wtmncyx2ky)
- May import from: common and db.
- Reads nothing from the market schema, and no view or macro built on it. The models never see betting lines, and `tests/test_market_wall.py` holds that.

## What exists so far

The table `model.overrides` (migration 0020), with its types and sources in the codes file. Nothing
in this package is built yet, and nothing writes to the table.

The feature builder already reads availability overrides, as feature A6, through its own view
`known_overrides`: saved rows entered at or before the cutoff, not withdrawn or expired by then, and
never a draft. For one game it takes the entry for that game over one that runs until a date, and the
later of two alike. See [Manual availability](../../../docs/decisions/2026-12-08-manual-availability.md).

When `api.overrides_asof` is written here, a test has to hold it to the same answer as that view and
A6 on the same rows, since the rule is then stated in two places.
