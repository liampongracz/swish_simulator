# swish.overrides

The override rules, and which overrides apply at a cutoff.

- Design: [UI and overrides](https://docs.google.com/document/d/1dSMqilE7oqz1ozIgC_x8L93159iwZ1p5DiAaTuVWcJY/edit?tab=t.11wtmncyx2ky)
- What was chosen: [Overrides and the UI](../../../docs/decisions/2026-12-21-overrides-and-the-ui.md),
  [the starter override](../../../docs/decisions/2026-12-22-the-starter-override.md) and
  [what-if runs](../../../docs/decisions/2026-12-30-what-if-runs.md)
- May import from: common and db.
- Reads nothing from the market schema, and no view or macro built on it. The models never see betting lines, and `tests/test_market_wall.py` holds that.

## The modules

| Module | What it holds |
| --- | --- |
| `types.py` | What an override is: `OverrideInput`, which the form sends, `Override`, a row of `model.overrides`, and what each function gives back. The types that can be entered (`ENABLED_TYPES`), the ones that change a run (`MODEL_TYPES`), the sources and the limits. |
| `rules.py` | What is refused and what is warned of. It reads no database and no clock. `warnings_before` says while an entry is typed what `save_override` will say of it. |
| `store.py` | `save_override`, `withdraw_override`, `for_game` (what applies to a game at a cutoff) and `in_force` (what the Overrides page lists). For a what-if run, `ask_what_if` saves drafts with the request that tries them, and `promote_drafts` and `drop_drafts` end them. |
| `queries.py` | The SQL. |
| `errors.py` | `OverrideError`, whose words are for the form. |

```python
with visit(paths, timeout=5.0) as db:
    saved = save_override(
        db,
        OverrideInput("availability", "In a boot", "team", player_id=2544, game_id="0022600401", value=0),
        clock.now(),
    )
```

Saving and withdrawing ask for a news run of each covered game that tips within two days, in the same
transaction. The type `usage_shift` is known and refused: no model reads it yet.

A draft is an override that is being tried. Only the what-if run it was saved with reads it.
`promote_drafts` saves a copy that is in force from then on, and either way the draft is withdrawn.

At each scored cutoff a game with an override is run a second time without it, and the two are scored
side by side the next morning: `swish.scheduler.projection_runs` and `swish.backtest.pairs`.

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
| `value`, `value_text` | As entered. A starter override is 1 for starts and 0 for off the bench |
| `reason`, `source` | As entered |
| `entered_at`, `expires_at` | As saved |
| `affects_model` | False for a note, which changes nothing in the model |
| `is_overtaken` | A chance of playing: the lineups file changed what it says of the player after the entry. A starter override: his team confirmed its five, or changed it, after the entry. The run then uses the file |

- **In force** means saved and not a draft, entered at or before the cutoff, and not withdrawn or expired
  by then.
- **It applies to the game** if it names the game, or names none and doesn't expire before the tip.
- **One stands** for each player and type. An entry for the game outranks one until a date, and between
  two alike the later stands. A chance outside 0 to 1, minutes outside 0 to 48, or a starter override other
  than 0 or 1 is passed over first.

The feature builder reads overrides through its own view, `known_overrides`, as features A6
([manual availability](../../../docs/decisions/2026-12-08-manual-availability.md)) and B12
([manual minutes](../../../docs/decisions/2026-12-08-manual-minutes.md)). The rule is stated in both
places, and `tests/overrides/test_asof_parity.py` holds them to the same answer. A change to one is a
change to both.
