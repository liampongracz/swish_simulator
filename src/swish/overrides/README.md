# swish.overrides

The override rules, and which overrides apply at a cutoff.

- Design: [UI and overrides](https://docs.google.com/document/d/1dSMqilE7oqz1ozIgC_x8L93159iwZ1p5DiAaTuVWcJY/edit?tab=t.11wtmncyx2ky)
- What was chosen: [Overrides and the UI](../../../docs/decisions/2026-12-21-overrides-and-the-ui.md)
- May import from: common and db.
- Reads nothing from the market schema, and no view or macro built on it. The models never see betting lines, and `tests/test_market_wall.py` holds that.

## What exists so far

The table `model.overrides` (migration 0020), with its types and sources in the codes file, and the
rule for which of its rows apply (migration 0025). The package itself, which saves and withdraws
overrides, comes next. Nothing writes to the table yet.

## Which overrides apply: `api.overrides_asof`

```sql
SELECT * FROM api.overrides_asof('0022600401', TIMESTAMPTZ '2026-12-21 17:00-05:00')
```

One row for each player, or team, and type that has a saved override in force for the game at the
cutoff. It is a macro, so the data dictionary doesn't have it, and its columns are described here.

| Column | What it holds |
| --- | --- |
| `override_id` | The row of `model.overrides` that stands |
| `game_id` | The game it was entered for. Null for one that runs until a date |
| `team_id` | The team the player is on at the cutoff, or the team a note is for |
| `player_id` | The player. Null for a team's note |
| `override_type` | availability, minutes_cap, minutes_target, starter, usage_shift or note |
| `value`, `value_text` | As entered |
| `reason`, `source` | As entered |
| `entered_at`, `expires_at` | As saved |
| `affects_model` | False for a note, which changes nothing in the model |
| `is_overtaken` | A chance of playing only: the lineups file changed what it says of the player after the entry, so the run uses the file |

- **In force** means saved and not a draft, entered at or before the cutoff, and not withdrawn or expired
  by then.
- **It applies to the game** if it names the game, or names none and doesn't expire before the tip.
- **One stands** for each player and type. An entry for the game outranks one until a date, and between
  two alike the later stands. A chance outside 0 to 1, or minutes outside 0 to 48, is passed over first.

The feature builder reads overrides through its own view, `known_overrides`, as features A6
([manual availability](../../../docs/decisions/2026-12-08-manual-availability.md)) and B12
([manual minutes](../../../docs/decisions/2026-12-08-manual-minutes.md)). The rule is stated in both
places, and `tests/overrides/test_asof_parity.py` holds them to the same answer. A change to one is a
change to both.
