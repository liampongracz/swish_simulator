# Posted lineups

Decided 2026-12-08, while building feature A5 of step 1.2: what a team's posted lineup settles
before the tip. The feature is in `swish.features.availability`, and `swish.models.playing` puts it
on the chance of playing, the projected five and the minutes.

## What the design asks for

The catalog's A5 is "whether the player is in the posted starting five, about 20 to 25 minutes
before tip", and the minutes model says "posted starters (A5) replace the projection" for the
pre-tip run. [The lineups file](2026-12-03-the-lineups-file.md) turned out to hold more than that. A
team's entry goes through three forms in a day: an expected five from the morning, an active list
about 50 minutes before the tip with the five still expected, and the confirmed five about 22
minutes before. On the first 11 game days the confirmed five was right for 508 of 510 starters, and
of the players on an active list, 1,448 of 1,449 listed active were in the box score and none of
516 listed inactive was.

## What was chosen

- **A5 gives everything the latest version of a team's entry says.** For a team that has posted a
  five: whether it is expected or confirmed, and who is in it. For each player on its active list:
  whether he is active. The latest version at or before the cutoff is the one read, so a run sees
  what the file said at its cutoff and nothing after.
- **A player listed inactive doesn't play.** His chance of playing is 0, whatever the injury report
  had him at.
- **A player listed active is available as often as players who dressed have been.** An active
  player nearly always plays or sits by the coach's decision. A few dress and sit for an injury,
  and those weren't available as the chance of playing means it. A5 gives the league's rate: of the
  players who dressed in the games of this season and last, the share who were available, refitted
  each Monday. The box score's list of who dressed stands in for the active list, which has no
  history before 19 November 2026.
- **A confirmed starter plays, and enters.** His chance of playing and his chance of entering are
  both 1.
- **A confirmed five replaces the projected five.** Each of the five is sure to start and nobody
  else on the team does. The rule for the five, the stand-ins and the chances of a returning starter
  aren't asked. In the baseline's minutes a starter's ceiling goes to the five confirmed, where
  until then it goes to those who started the team's last game.
- **The expected five is given and not used.** The design keeps the model's own projected five
  until a season of expected fives shows whether the NBA's is better. `swish backtest starters` now
  scores the five a team had posted by the cutoff beside the baseline's, on the teams that had
  posted one, so that comparison builds up from the day collection began. On the first 11 game days
  the first expected five had 87 percent of starters and the whole five for 49 percent of teams, and
  the last expected five before the tip 91 and 63 percent. The baseline's on 2024-25 had 87 and 51
  percent in the morning and 89 and 55.5 percent in the afternoon. Those are different games, so they
  say only that the two are close.
- **The models read the chance of playing in one place.** `chances_of_playing` gives the feature
  builder's chance (A2) with the posted lineup put on it, and the minutes, the starters and the
  chance of entering all read it. A2 itself stays what the injury report and the player's history
  say. So a registry with A5 dropped gives everything as it was without the posted lineup, which is
  how it is scored.

## How it is scored

At the pre-tip run, `swish backtest availability` and `swish backtest minutes` each have a last step
for the posted lineup: every step before it is built without A5, and the last with it. At the
morning and afternoon runs there is no such step, since nearly nothing is posted by then that the
models use. `swish backtest starters --run pre_tip` scores the five with the confirmed fives in it.

## What it can be checked on

The lineups file has been collected since 19 November 2026, so what a team really posted exists only
for the games since. There are two places to check it:

- **On the live weeks** the three commands can be run at `--run pre_tip` from 19 November 2026 on.
  That is a few weeks of games: enough to see that the confirmed fives and the active lists are
  read, and too few to tune anything on.
- **On past seasons** the design recovers the confirmed five and the inactive players from each
  game's box score, dated 20 minutes before its tip. `swish parse lineups` now does that, for every
  team whose own confirmed five the file doesn't have from before the tip, as
  [the lineups file](2026-12-03-the-lineups-file.md) sets out. With it the pre-tip run of 2024-25
  knows who started and who was inactive, as the live run does, and the posted lineup's worth to the
  minutes can be measured over a season. The five and the inactive players are then right by
  construction, so the starters' score and most of the chance of playing's say nothing new. What is
  measured is the minutes, and how often a player who dressed wasn't available.

## The result, measured

On planted lineups each rule is held to cases worked out in the tests: the three forms of an entry,
a version posted a second after the cutoff, the count behind an active player's chance, and what a
list and a confirmed five do to the chance of playing, the five, the chance of entering and the
minutes.

On the made-up league each team was given a confirmed five and an active list for every game, read
from its box score and dated 22 minutes before the tip, which is what the recovery for past seasons
will write. The pre-tip walk of two weeks, 107 games:

| What is scored | Without the posted lineup | With it |
| --- | --- | --- |
| Chance of playing, log loss | 0.1047 | 0.0000 |
| Minutes, mean absolute error | 3.125 | 2.778 |
| Minutes, for the 161 teams missing a regular | 3.355 | 2.956 |
| Starters, of the five | 4.687 at the afternoon cutoff | 5.000 |

Each was better in every resample. The chance of playing and the five are right by construction,
since the lineup planted is the one played. In the made-up league nobody dresses and sits hurt, so
an active player's chance is exactly 1, which a real season's won't be. What the walk does show is
that the lineup reaches all three models, and what knowing who plays is worth to the minutes: about
a third of a minute for each player, and more where a regular is out. The made-up league has far
more players out than a real one, so a real season's gain will be smaller.

On 2024-25, with the confirmed fives recovered from the box scores, it was: the pre-tip minutes went
from 4.630 without the posted lineup to 4.589 with it, and from 4.794 to 4.743 for the teams missing
a regular, each better in every resample. The ladder, and two groups of players to look at again,
are in [the code review of stage 1](2026-12-10-the-code-review-of-stage-1.md).

## What is left out for now

- **A late change to a confirmed five.** Two of 102 confirmed fives were changed at the tip. The
  pre-tip run takes the five as posted.
- **The expected five in the projection**, as above.
- **A chance for an active player by his injury status.** One listed questionable who then dresses
  may sit hurt more often than the league's rate says. The rate is one number for now.
