# Manual minutes

Decided 2026-12-08, while building feature B12 of step 1.3: how a minutes cap or a minutes target
the user enters reaches the baseline's minutes. The table is `model.overrides`, the feature is in
`swish.features.minutes`, and `swish.models.baseline` applies it. The rules for which overrides are
in force at a cutoff are A6's, in [manual availability](2026-12-08-manual-availability.md).

## What the design asks for

The catalog's B12 is "a minutes cap or target from model.overrides", which "applies news such as a
minutes restriction". The override types say what each does:

- A minutes cap "lowers the player's ceiling. From the stint simulator on, the player leaves for
  good on reaching it." The example is a player back from injury on a 24-minute limit.
- A minutes target "fixes the player's minutes, and teammates' minutes are fitted around it." The
  example is a coach saying a rookie will play 30.

## What was chosen

- **B12 gives `cap` and `target` for each player an override applies to.** It reads
  `known_overrides`, as A6 does, with the same rule for what applies: the override names tonight's
  game, or names none and lasts to the tip or beyond, the player is on one of the two rosters, one
  for this game outranks one for every game, and of two alike the later entry stands.
- **A cap and a target are two types, so a player may have one of each.** The design's rule is one
  override for each player, game and type. A later target doesn't replace a cap.
- **A value has to be above 0 and at most 48 minutes.** The form will refuse anything else. A row
  outside that is passed over, and an earlier entry in range stands. A player who isn't to play at
  all is an availability override of 0, not a target of 0.
- **A cap lowers the ceiling.** A player's ceiling is the higher of his own high end and his
  role's. With a cap it is the lower of that and the cap. His minutes are held to it before and
  after the team's are scaled, so the minutes he gives up go to his teammates. A cap above what he
  would play changes nothing.
- **A target is his minutes.** He starts from it, and it is his ceiling, so no share for a return,
  a listing or the margin moves it and no shift from an absent teammate is added to it. It may be
  above the ceiling he would otherwise have: the user's word is taken over the model's.
- **His teammates are scaled around it.** The minutes expected of him, his target by his chance of
  entering, are taken off the team's total, and the others are scaled to what is left, each under
  his own ceiling. Before this a player at his ceiling could still be scaled down with everyone
  else when a team had more minutes than the game holds. A player with a target isn't.
- **With both, the target is held to the cap.** A coach who says 30 for a player the user has
  capped at 24 gets 24. The form can warn about it.
- **A target gives minutes to a player who has none to start from.** A rookie in his first game
  has no full-strength minutes and would get no projection. With a target he is given it. A cap
  alone gives him nothing, since there is nothing for it to hold.
- **Targets that come to more than the game holds leave the others none.** The design has the form
  warn about it. The model doesn't refuse: it gives each player with a target his minutes and the
  others what is left, which is nothing.
- **No lineup overtakes it.** A6 gives way when the team's posted lineup changes its word on a
  player after the entry. The lineups file says nothing of minutes, so a cap or a target stands
  until it is withdrawn or expires. A player the list has as inactive has no chance of playing,
  and his target then counts for nothing among his teammates.
- **Step 1.3a's minutes take no override**, as they take no share: they are a player's recent
  minutes, scaled, which is what the later steps are scored against.
- **Nothing is scored.** Past seasons have no overrides, so no backtest can score them. The live
  scoring runs every game with an override a second time without it. A registry with B12 dropped
  is that second run.

## What isn't built yet

- **The cap in the stint simulator**, where a player leaves for good on reaching it. That is
  stage 2's.
- **The starter override and the usage shift.** They come with their models.
- **The form**, which comes with the UI, and `api.overrides_asof`, which comes with the overrides
  component. See the manual availability note.
