# Possessions, chances and stints

Decided 2026-12-03, while building parser step R5: who is on the floor, possessions and chances,
stints, the box score test, and the five event tables. These are the choices the design left open or
that the real files forced. The code is in `swish.parsers`: `on_floor.py`, `possessions.py`,
`game_state.py`, `stints.py`, `box_test.py` and `game_events.py`.

## The result, measured

Every game in the archive on 2026-12-03 was run through the finished code. A game passes when every
step holds and every count of the box score test is equal, with no correction by hand.

| Season | Games | Pass | Share |
| --- | --- | --- | --- |
| 2021-22 | 1,323 | 1,315 | 99.4 percent |
| 2022-23 | 1,320 | 1,318 | 99.8 percent |
| 2023-24 | 1,319 | 1,312 | 99.5 percent |
| 2024-25 | 1,321 | 1,318 | 99.8 percent |
| 2025-26 | 1,322 | 1,321 | 99.9 percent |
| 2026-27, to December 2 | 311 | 304 | 97.7 percent |
| All | 6,916 | 6,888 | 99.6 percent |

The design asked for 99 percent of the development seasons' games, as a first guess to be replaced by
the measured rate. **The measured rate is 99.6 percent**, and 99.7 over the five finished seasons. No
season is under 99 but 2026-27, where four of the seven games held have no usable play-by-play at all:
two the NBA never published and two whose running score is wrong, as found in step R4.

The design's second condition also holds: **in every game that passes and has a second play-by-play,
every scoring play is in it for the same team, player and points.** That is 6,887 games. The one other
passing game, 0022600265, has a second file that doesn't end on the final score, so nothing is compared.

The passing games give 3.86 million actions, 1.37 million possessions, 1.57 million chances and
211,000 stints. A game has 199 possessions on average, both teams together.

## The 28 games that are held

A held game keeps its box scores and spells and has no events. Each is for the corrections file of
step R8, but for the four with no usable play-by-play.

| Held at | Why | Games |
| --- | --- | --- |
| Events | No usable play-by-play | 4, all 2026-27: 0022600101, 0022600126, 0022600009, 0022600045 |
| On the floor | A player acts while the spells have him off the floor | 1: 0022600302 |
| Possessions | A team acts once while the other has the ball, and nothing in the feed explains it | 11: 0022100107, 0022100142, 0022100450, 0022100900, 0022300019, 0022300322, 0022301024, 0022400758, 0022400862, 0022500587, 0022600134 |
| Box score test | A player's count differs from his box score line | 6, the ones step R4 listed: 0022100493, 0042100213, 0022200081, 0022300016, 0022300253, 0022300324 |
| Box score test | A team's own turnovers differ from the summary by one | 4: 0022101135, 0042100171, 0022200323, 0042300303 |
| Box score test | A trip to the line that no chance ends with, or the other way round | 2: 0022401150, 0022600129 |

Each of the eleven games held at the possessions has exactly one such action. None was loosened to get
through: a rule was added only where the feed showed what had happened, and these are the ones it
doesn't.

## Who is on the floor

Two things say who was on the floor. The rotation file gives each player's spells to a tenth of a
second. The play-by-play has a row for each substitution, so the box score's starters and those rows
give every spell too.

- **The rotation decides who.** It is the one that adds up to the box score's minutes. The two agree
  within two seconds for every player in 6,763 of the 6,885 games that have both.
- **The play-by-play decides the order.** Several substitutions share a clock time with the foul and
  the free throws around them, and only the feed's order says which actions came before the change. So
  each change in the spells takes effect at the substitution that matches it: the same player, the
  same direction, within two seconds. A change with no such row takes effect after the last action at
  its time.
- **A game with no usable rotation gets its spells from the play-by-play.** They must put five a side
  on the floor all game and give every player his box score minutes within two seconds. All 27 such
  games do, so every game with a usable play-by-play has spells. They are stored in
  `core.player_spells` with the live play-by-play as their source, and with no points, since the feed
  gives the times and not the points of a spell.
- **A game is held** when a player shoots, rebounds, fouls or turns the ball over while the spells have
  him off the floor. A technical foul can be called on the bench and a free throw can be shot by a
  player sent on for it, so those two don't count.

The check `spells_agree` says where the two sources are more than two seconds apart for some player.
It is written down and holds nothing, since the rotation decides either way.

## The rules of a possession

A possession runs until the defense gains the ball or the period ends, as the design says. The builder
walks the actions in order and keeps its own view of who has the ball. A made shot, a made last free
throw, a turnover, a defensive rebound and a jump ball the defense wins pass the ball. The feed has no
field that says who has the ball on every action, and it doesn't always log a play in the order it
happened, so the files forced these rules:

- **Free throws are tied to their foul first.** A technical foul's free throw is in no possession and
  its point is counted apart. Free throws that follow the team's own made shot or made last free throw,
  in the same play, belong to the chance that scored. Since 2027-01-02 that takes more than the other
  team having no action in between: see below.
- **Fouls that give free throws and the ball.** The free throws of a flagrant, clear-path or transition
  take foul end the chance, and the offense starts a new one from a dead ball. So does the one free
  throw of a foul away from the play, and of a foul the feed calls a take foul. Two free throws for a
  foul away from the play are an ordinary trip.
- **A jump ball the defense wins** ends the possession only if the defense is the next to act. The
  scorer often charges a turnover for it in the action that follows, and then the turnover ends it.
  Only the tip that starts a period sets who has the ball by itself.
- **A turnover on the play just scored or missed.** A lane violation or a goaltending call is logged
  after the made shot or free throw, when the ball has already passed. The ball goes back to that team
  for the turnover. The same holds for a shot clock violation or an offensive foul logged within two
  seconds after a miss the scorer gave to the defense as a team rebound.
- **A turnover logged before free throws the team still has to shoot** ends the possession once they
  are shot. A lane violation on a free throw that isn't the last costs that free throw only.
- **Trips the feed breaks up.** "1 of 3" followed by "2 of 2" is one trip. A trip the feed never
  finishes is closed by whatever happens next.
- **Rebounds.** A team rebound to the defense starts the next possession from a dead ball. The rebound
  the feed logs after a missed first free throw is in no chance.
- **A steal's own row** is in the possession it starts, since the feed logs it after the turnover.

**Changed 2027-01-02**, after a review. Every game in the archive was run before and after. About 190 of
7,000 games have other chances or possessions, and every game that loaded still loads.

- **Free throws after a score are tied to it by the play.** A shooting foul gives one free throw on a
  made shot, and more only on a miss, so more than one is never the score's. Any other foul has to come
  within two seconds of the made shot, and at the same time as the made free throw. Before, a flagrant
  or loose-ball foul the next offense made ten seconds later was put on the basket before it.
- **A possession starts from the game as the team gained the ball.** Where the feed shows a change of
  ball only by the next team's own action, such as a basket after a jump ball, the margin and the
  penalty at the start had that action's points and the fouls before it. They are now read before them.
- **A trip numbered in two parts** is made one where the trips are found, so the box score test sees one
  trip too.

## A seventh way a possession ends

The design lists six: made shot, missed shot, turnover, free throws, jump ball and end of period. The
files have a seventh, `foul`: the offense's own foul gives the other team the ball or free throws and
the scorer charges no turnover. It happens with a flagrant foul by the team with the ball and with a
foul in a fight for a loose ball. Counting these as turnovers would break the box score test, and
leaving them out would break alternation. `ref.codes` lists the seven, and an eighth that step R8
added: `unlogged`, for the few possessions a line of the corrections file lets end with nothing to say
how.

## The penalty

`game_state.py` works out the score, each team's fouls toward the penalty and each player's personal
fouls at any point of a game, so the builders and the features ask one function. The penalty follows
the NBA's rule: a team's fifth foul in a quarter, its fourth in an overtime, and its second in the last
two minutes of any period. Offensive, double and technical fouls don't count. The feed's own penalty
tag disagrees with the rule in 18 games of 6,912, which the check `penalty_tags` notes.

## Stints

A stint is a stretch with the same ten players. A new one starts at every change and at the start of
every period. It counts the possessions that ended in it and their points, so free throws count for
the stint on the floor at the foul, and a technical foul's free throw counts for none. A stretch with
no game time is dropped. If a possession ended in one, the game is held. No game is.

## The box score test

A game's events load only when all of these hold. Counts must be equal. The one tolerance is the last.

| Check | What must hold | Games that fail, of 6,912 |
| --- | --- | --- |
| `spell_seconds` | Every player's time on the floor is his box score minutes within two seconds | 0 |
| `event_counts` | Every player's fourteen counts from the actions equal his box score line | 6 |
| `on_floor` | Nobody acts from off the floor | 1 |
| `alternation` | Possessions alternate between the teams within a period | 11 |
| `stints` | No stint without time has a possession | 0 |
| `team_points` | Each team's points from the actions equal the box score, and the summary by period | 0 |
| `team_rebounds`, `team_turnovers` | Rebounds and turnovers charged to a team equal the summary's | 0 and 4 |
| `possession_points` | Possession points plus technical free throws are the team's score | 0 |
| `chance_coverage` | Every shot, turnover and trip to the line is in exactly one chance | 2 |
| `feed_view` | The feed names another team with the ball on at most 5 shots and turnovers | 0 |

`scoring_plays` is the comparison with the second play-by-play. It is run on every game that has one
and has never failed.

**Team rebounds are settled.** Step R4 found the summary's count higher than the play-by-play's in nine
team lines of ten. The summary counts the dead-ball rebound the feed logs after a missed first free
throw. With those counted, every team line of every game is equal. They are in `core.events` and in no
chance.

Three notes are written in `ops.game_loads.checks` and hold nothing. They say where the feed's own
rows don't fit, in about one game in a hundred: `free_throw_fouls` for a trip to the line with no foul
found for it (74 games), `penalty_tags` (18) and `rebound_rows` for a rebound after no miss or a miss
with no rebound (8).

## How a game's events are loaded

- The five tables are replaced together, in the transaction that writes the game's box scores.
- **A game that fails keeps its last good version.** A load that doesn't pass leaves the event tables
  as they were, or empty, as the design asks. `core.games.load_status` then stays `full`, since the
  events are still there, and the attempt in `ops.game_loads` says what failed.
- Spells that an earlier load worked out from the play-by-play are kept by a later load that has
  neither spells nor events to put in their place. *Changed 2027-01-02:* the spells of a game that was
  loaded in full are kept, wherever they came from, by a later load that is held and has none, or has
  only ones it worked out from the play-by-play. Before, a game whose rotation was taken back lost its
  spells and still counted as loaded in full, and one held on a newer play-by-play got that one's spells
  beside the events of the older. A held load with a good rotation still replaces them.
- Every row carries the live play-by-play file it came from and the version of the `events` parser.
  Raising it has every game read again the next time the games are parsed.

## Where this departs from the design

- **Seconds keep their tenths.** The design has whole seconds in the event tables. The files count
  tenths, and `core.player_spells` already keeps them, so the start and end of a stint, a possession
  and a chance are decimals. Rounding them would make stints overlap.
- **A seventh end type**, `foul`, as above.
- **The feed-view check** covers shots and turnovers only, the two actions where the team with the
  ball is never in doubt. The feed's field is compared on those and on no other action.
- **The second play-by-play's fixes** are used for a team's own rebounds and turnovers too, and a free
  throw it adds is named as the live feed would name it.
- **Spells from the play-by-play** for a game with no usable rotation. The design held such a game.
- **`other_foul_actions`** on a chance lists every foul by the defense during the chance that wasn't
  its shooting foul, among them the foul that sent the offense to the line.

## Left for later steps

- **The corrections file**, step R8, for the 24 held games that have a usable play-by-play. It is
  built: see [the corrections file](2026-12-03-the-corrections-file.md). All but three games now load.
- **The feature builders** read these tables. Nothing reads them yet.

## Speed

The events add about a tenth of a second a game, most of it writing some 1,300 rows. A full load of
the archive should take 15 to 20 minutes. That is an estimate from single games and not a measured run.
