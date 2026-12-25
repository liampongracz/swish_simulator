# The starter override

Decided 2026-12-22, building the second half of part 4.5 of step 4. The user can now say that a player
starts, or that he comes off the bench. The design's form has had the type since step U3, and step 3
left it switched off, since no model read it: see
[Overrides and the UI](2026-12-21-overrides-and-the-ui.md).

The code is `swish.features.availability` (A6), `swish.models.starters`, `swish.overrides`, migration 0026
and the Overrides page. The usage shift waits for a step of its own.

## What it says

- **1 is starts and 0 is comes off the bench.** The page offers the two as a choice, with neither picked
  at first. Any other number is refused, and one put in the table by hand is passed over.
- **It says nothing of whether he plays.** That is the availability override's. A player can have both: one
  said to start who has an even chance of playing starts in the games he is in uniform for.
- **It gives him no minutes.** He opens the game, enters it for sure if he plays, and has a starter's
  ceiling on his minutes. What he averages is still what his own games and the players who are out say.
  A user who expects him to play more enters a minutes target too.

## Which one stands

- **It is read by A6, as `starts`**, beside the chance of playing. The rule for which entry applies and
  which outranks another is the chance's, word for word. Being A6's it is left out of the shadow run with
  the rest of what the user entered, so it is scored with and without like the others.
- **A confirmed five overtakes it.** Once the team posts its confirmed five, or changes the one it posted,
  every entry made before says nothing, and A6 gives `starts_overtaken` in its place. The five settles
  every place, so it counts for a player it leaves out as much as for one it names. A chance of playing
  goes by what the file says of the player himself, which is why the two have different rules.
- **An entry made after the confirmed five stands**, as the user could see the five. A version that posts
  the same five again changes nothing.
- **An expected five overtakes nothing.** The league posts one each morning, and it is a guess.
- **Migration 0026 puts the same rule in `api.overrides_asof`**, which the page, the run lane and the
  scoring read. `tests/overrides/test_asof_parity.py` holds the two to one answer, with starter entries
  among its 300 random rows. The plan didn't list a migration.

## What it does to the five

- **Those said to start go in first**, in every set of players that has them in uniform. Then the rule is
  what it was, so the usual starter who has started least gives his place up. Where a starter is out, the
  open place is the one that is taken, and nobody else gives theirs up.
- **One said to come off the bench is replaced as a starter who is out is**, by the teammate who has
  started most in his absence, or who plays the most at his positions. He starts only where fewer than
  five others can play.
- **A starter back from a long absence who is spoken for** no longer has a chance of coming off the bench.
- **A confirmed five is changed by the same rule** where the entry came after it.
- **More than five of a team said to start** is saved with a warning, and the five who have started most
  take the places.

## What it changes elsewhere

- **A6 is at version 2, so the feature set's ID changes.** Part 4.5 has the one change of ID in step 4 on
  purpose. The live copy stays where it is until stage 3 is signed off, so its kept fits aren't touched.
- **With no starter entry in force nothing changes.** Stage 2 plays the same games to the last digit.

## How it is checked

No past season has an override, so no backtest scores it. The tests hold the rule for the five by hand,
before and after a confirmed five, an entry on each side of the confirmation, and a simulated game in
which a reserve said to start opens every game he is in uniform for. From its first use the paired runs
score it like the others.
