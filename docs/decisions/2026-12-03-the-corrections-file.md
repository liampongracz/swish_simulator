# The corrections file

Decided 2026-12-03, while building parser step R8. The code is `swish.parsers.corrections`, the file is
`database/corrections.toml`, and `swish parse held` shows the held list.

## The problem

Step R5 left 28 games held: their play-by-play, built into possessions, didn't equal their box score.
The design's answer is a short file in the repository. A source error that can't be parsed around is
fixed by a line there, with the reason, and the archive is never edited. The step passes when every
held game in five seasons is corrected, waived or explained.

## What was measured

Everything below was read on the laptop from the archive, and nothing was written there. Each held
game was looked at action by action in its live play-by-play, its second play-by-play (PlayByPlayV3)
and its box scores. Then every game in the archive was put through the finished code with the
finished file.

| Season | Games | Loaded in full | Lines used | Games with a line |
| --- | --- | --- | --- | --- |
| 2021-22 | 1,323 | 1,323 | 10 | 8 |
| 2022-23 | 1,320 | 1,320 | 2 | 2 |
| 2023-24 | 1,319 | 1,319 | 9 | 7 |
| 2024-25 | 1,321 | 1,321 | 7 | 3 |
| 2025-26 | 1,322 | 1,322 | 1 | 1 |
| 2026-27, to December 3 | 322 | 319 | 3 | 2 |
| All | 6,927 | 6,924 | 32 | 23 |

**Every game of the five finished seasons loads in full: 6,605 of 6,605.** This season has 319 of
322, and the three that are held are explained below.

- **23 games need a line, one game in 300.** The design's worry was a share far above 1 percent, which
  would have called for named tolerances in place of a file. It is 0.33 percent.
- **Every line in the file is used.**
- **The games that loaded before have the same number of rows.** In each of the five finished seasons
  the actions, possessions, chances and stints went up by exactly those of the newly loaded games,
  against the counts of step R5.
- The games loaded in full give 3.88 million actions, 1.38 million possessions, 1.58 million chances
  and 212,000 stints.

## What became of each held game

| What was wrong | Games | What was done |
| --- | --- | --- |
| The ball changes hands and no action says how | 9: 0022100107, 0022100142, 0022100450, 0022100900, 0022300019, 0022300322, 0022301024, 0022500587, 0022600134 | Waived, each at the one action where it happens. In 0022100142 a technical foul listed after its free throw is also moved |
| A replay took a call back and an action stayed in | 2: 0022400758, 0022400862 | The turnover that went with an overturned offensive foul is dropped. A rebound the feed gave to the wrong team is set to the right one. The box score still counts both the old way, so those counts are waived |
| A player's count differs from his box score line | 6: 0022100493, 0042100213, 0022200081, 0022300016, 0022300253, 0022300324 | Waived: 9 counts, each an assist, a foul or a steal that the two files give differently |
| A team's own turnovers differ from the summary by one | 4: 0022101135, 0042100171, 0022200323, 0042300303 | Waived |
| A free throw numbered 1 of 3 on a foul that gives two | 1: 0022401150 | Set to 1 of 2, and a parser rule since 2027-01-02 |
| The first five actions of the game are out of order | 1: 0022600045 | Two actions moved |
| A trip to the line that no chance ends with | 1: 0022600129 | A parser rule, below |
| A player acts while off the floor | 2: 0022600302, and 0022600330, played since step R5 | A parser rule, below |
| No usable play-by-play | 3: 0022600009, 0022600101, 0022600126 | Still held |

The file's 32 lines are 25 waivers, 3 reorders, 3 sets and 1 drop. No game needed an action added.

Changed 2027-01-02. The line for 0022401150 is gone: the builder now reads a trip numbered in two parts
as one trip by itself. 0022600389 has a line, a waiver like the first nine: Detroit scored and then got
free throws from Cleveland, and neither play-by-play says how Cleveland lost the ball in between.

**Where nothing says which file is right, the play-by-play is kept as it is.** In ten games the box
score and the play-by-play disagree on one count and no third source settles it. The waiver accepts
the difference and changes neither: the box score tables say what the box score says, and the event
tables say what the play-by-play says.

## Two rules in place of lines

Two games had a cause the parser could read, so they got a rule and no line. A rule also covers the
next game with the same cause.

- **A technical free throw the feed doesn't mark is no score of the play.** Free throws that follow
  the team's own made shot or made last free throw belong to the chance that scored. In 0022600129 a
  made technical free throw, known as one only by its foul, came just before two ordinary free
  throws, and they were tied to it. The look back now passes over every technical free throw.
- **A turnover logged right after a jump ball is timed at the jump ball.** On a held ball the scorer
  charges the turnover once the jump ball is lost, a few seconds on, to the player who was tied up.
  In 0022600302 and 0022600330 that player had gone off at the stoppage, and was listed as playing
  from the bench.

## How a line works

```toml
[[correction]]
game = "0022600045"
kind = "reorder"
action = 9
says = "P. Siakam bad pass out-of-bounds TURNOVER (1 TO)"
after = 8
why = "The feed puts this turnover, at 11:27, before the opening tip."
```

| Kind | Does | Names |
| --- | --- | --- |
| `reorder` | Moves an action before or after another | `action`, `says`, and `before` or `after` |
| `set` | Changes one field of an action | `action`, `says`, `field`, `to` |
| `drop` | Removes an action | `action`, `says` |
| `add` | Inserts an action at the moment of the one beside it | `action` (an unused number), `before` or `after`, `new` |
| `waive` | Accepts one named difference a check finds | `check`, and what names the difference |

- **Every line says why.** A line with no reason, an unknown key or a wrong kind of value stops the
  load before any game is touched, and so does a line that is there twice.
- **A line that names an action gives the feed's words for it**, in `says`, and is used only while the
  action still reads so.
- **A waiver names the exact difference**: the check, the player or team, and both numbers. It is used
  only while the test finds exactly that. Five checks can be waived: a player's counts
  (`event_counts`), a team's own rebounds and turnovers (`team_rebounds`, `team_turnovers`), a break in
  alternation at one action (`alternation`) and an action by a player off the floor (`on_floor`).
- **A line that no longer fits holds the game.** If the NBA fixes its feed, the line is used for
  nothing, the game is held at the step `corrections`, and the message names the line to remove. A
  line never patches something it wasn't written for.
- **Every line is logged** with the game's load, in `ops.game_loads.corrections`, after the NBA's own
  later fixes: whether it was used, what it changed, and the line itself.
- **Changing the file loads the game again.** A game is due when its lines in the file aren't the
  ones its last load logged.
- **The file reaches the live system with the code**, through a deploy. A new line is a commit.

## What a waived break means in the tables

Nine possessions in six seasons end with the other team simply having the ball. Their end type is a
new, eighth one, **`unlogged`**. Before this step the builder closed such a possession as a jump
ball, which it wasn't. The possession is counted, with no turnover and no shot to end it, and the
possessions around it alternate as they must. A model that fits how possessions end should leave
these nine out or treat them as their own kind.

## The three games still held

All three are from this season and are held at the events, with their box scores and spells loaded.

- **0022600101 and 0022600126**, Memphis at Golden State on October 23 and Memphis at Utah on October
  26: the NBA never published a usable live play-by-play, and the list of known gaps says so.
- **0022600009**, Houston at San Antonio on October 23: the live feed lists actions in the order they
  were typed in, in at least seven places. Seventeen moves were tried. The feed's own score after each
  action then contradicts the order the second play-by-play gives, and one clock time is wrong as
  well. That is past what a short list of lines should carry.

The second play-by-play has all three games whole. A reader that builds a game's events from it, for
a game with no usable live feed, would load them. It is not built: it would be a second event reader
to keep in step with the first, for three games, and it is worth doing only if such games keep coming.

## Where the build departs from the design

- **Lines are made at three moments, not one.** The design applies them after the events are read and
  before the players are attached. A reorder has to come before the running score is checked, since
  that check reads the actions in order. A set, drop or add comes after the NBA's own later fixes, so
  those can't undo it. A waiver is asked by each check as it finds a difference.
- **The step's own check comes last.** A game is held at step 4 when a line was used for nothing,
  which is known only once every later step has run.
- **A waiver can accept a break in alternation or an action from off the floor**, as well as a count
  in the box score test. Nine of the eleven games held at the possessions needed the first. No line
  uses the second yet.
- **An eighth end type**, `unlogged`, as above.
- **The held list is a command**, `swish parse held`, that reads the newest load of each game in
  `ops.game_loads`. It is no table of its own.

## Adding a line

1. `swish parse held` names each held game with its step and reason.
2. The newest row of the game in `ops.game_loads` has every check with what differed.
3. Look at the action in the game's files, and add a line to `database/corrections.toml` with what was
   found as the reason.
4. `swish parse games` loads the game again. If the line fits, the game loads. If it doesn't, the
   message says why.

## Still open

- **The real loader has not run on the laptop.** The figures above come from the loader's own code
  run over every game there, with nothing written. `swish parse games` and then `swish parse held`
  will say the same once the tables are loaded, or show what differs.
- **Events from the second play-by-play**, for the three games still held.
- **The morning message** lists newly held games since step R9, through the health summary's `games`
  item: see [the daily parse and the rebuild](2026-12-03-the-daily-parse-and-the-rebuild.md).
