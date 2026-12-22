# Manual availability

Decided 2026-12-08, while building feature A6 of step 1.2: how an availability override the user
enters reaches the chance of playing. The table is `model.overrides` (migration 0020), the feature
is in `swish.features.availability`, and `swish.models.playing` puts it on the chance of playing.

## What the design asks for

The catalog's A6 is "an availability override from model.overrides", which "adds news the data
doesn't have yet, such as a game-time decision". The minutes model says an availability override
"replaces the model's probability for the player". The override rules are in the design's UI and
overrides tab: an entry counts only if it was made before the tip, a saved row is never changed, a
withdrawal stamps a time and a run with an earlier cutoff still applies the override, every override
expires, a draft is never applied to a live run, a new entry for the same player, game and type
replaces the old one, and an entry for one game outranks one that runs until a date.

## What was chosen

- **The table is the design's, column for column.** `override_id` is given by the code that saves a
  row, one more than the highest, as every other ID in the database is. The types and sources are in
  the codes file. Nothing writes to the table yet: the form comes with the UI.
- **The feature builder reads it through a view of its own, `known_overrides`.** It holds the saved
  overrides in force at the cutoff: entered at or before it, not withdrawn by then, not expired by
  then, and not a draft. The entry time is the row's `known_at`, as the design says. A cutoff is
  always before the tip, so an entry after the tip can't reach a game's features.
- **A6 gives a chance for each player an override applies to.** An override applies to tonight's
  game when it names the game, or names none and lasts to the tip or beyond. Its value has to be
  from 0 to 1 and the player on one of the two rosters. One for this game outranks one for every
  game, and of two alike the later entry stands. This is the replacement rule read at the cutoff:
  the earlier row isn't changed, so a run from before the later entry still gets the earlier one.
- **The override is the last word on the chance of playing.** `chances_of_playing` takes the feature
  builder's chance (A2), puts the posted lineup on it (A5), and then the override. It replaces the
  chance for a player the list has as inactive and for a confirmed starter as much as for anyone
  else, since the user may have entered it after seeing them.
- **Unless the team said something new after the entry.** Where the team's posted lineup changed
  what it says of the player after the override was entered, A6 gives `overtaken` in place of the
  chance, and the lineup stands. Changed means he went on the active list as in or out, his place on
  it flipped, or he went into the confirmed five. The design doesn't cover this. It was added
  because most overrides are entered in the afternoon and end at the tip, and the active list comes
  out about 50 minutes before it. An entry of 0.7 for a player the list then has as inactive would
  otherwise keep him at 0.7, against a list that was right for every one of 516 players listed
  inactive on the first 11 game days. An override entered after the list said its word stands,
  since the user could see the list. A version that repeats what the list already said isn't a
  change, so the confirmed five 20 minutes before the tip doesn't overtake an entry about a bench
  player made after the active list.
- **A confirmed starter the user has out is still one of the confirmed five.** The override changes
  his chance of playing and nothing about who the team named. Which five starts when he doesn't
  play is the starter override's and the simulator's roster sampler's to settle.
- **A registry with A6 dropped gives the model alone.** That is the shadow run the design scores
  every overridden game with, so nothing more is needed for it here.

## What isn't built yet

- **`api.overrides_asof`.** The design has one macro answer which overrides apply to a game at a
  cutoff, for the simulator, the backtest and the UI. It comes with the overrides component. The
  feature builder can't read an `api` macro, since its reader takes everything from the `known_*`
  views that the leak check holds, so the two will state the rule twice. When the macro is written,
  a test has to hold it to the same answer as `known_overrides` and A6 on the same rows.
- **The other types.** The starter override was built on 2026-12-22, as a second value of this feature:
  see [the starter override](2026-12-22-the-starter-override.md). Minutes caps and targets are feature B12, which is built now: see
  [manual minutes](2026-12-08-manual-minutes.md). The starter override and usage shift come with
  their models. `known_overrides` already carries every type.
- **The mark for an override the injury report caught up with.** That is the UI's.

## How it is checked

No override exists for a past season, so no backtest step scores A6: the design measures overrides
only going forward, by running each overridden game with and without them. The fixture tests hold
the rules: an entry at the cutoff and a second after it, a withdrawal seen from before and after its
time, an expiry, a draft, another type, a player on neither roster, another game's override, the
game's outranking the dated one, the later entry replacing the earlier, and the lineup overtaking
an entry or not. The leak check forgets overrides entered after the cutoff and puts back the ones
withdrawn after it.
