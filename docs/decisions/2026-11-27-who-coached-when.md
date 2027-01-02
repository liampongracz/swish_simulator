# Who coached each team when

Decided 2026-11-27, in the design inspection before the parsers are built. It applies to the coach
features of stage 2: foul-trouble policy, late-game tactics, coach tenure and the rotation features.

## The problem

The design has features that depend on a team's coach, and no table or source for who that was. The
Reference collector's probe on 2026-11-27 showed that the NBA's roster call can't fill it for the past.
A past season's roster names the coaches of today: the Lakers' 2021-22 roster has Darvin Ham, who was
hired after that season, coaches who were fired are missing, and 2015-16 has no head coach at all.

## The decision

1. **A hand-kept seed file,** `database/seeds/ref.coach_spells.csv`, loaded into `ref.coach_spells`. It
   has one row for each stretch that one head coach was in charge of a team's games.
2. **A game's coach** is the spell of its team whose dates hold the game's date in Eastern time. When a
   coach left on a game day, the row ends the day before and the note says so.
3. **Interim coaches** have their own rows. A coach who began as interim and was then given the job has
   one row, not marked interim.
4. **Live changes** come from the Reference collector's morning roster poll, which serves today's
   coaches. A head coach there who doesn't match the open row for his team raises an alert, and the file
   is edited by hand. The check was built on 2027-01-02, in `swish.parsers.coaches`: the morning's health
   summary warns of each such team, interim coaches included, until the file is right.

## What is in the file

69 spells for the 30 teams: every coach in charge at any time from the first game of 2021-22 to
27 November 2026, each back to the day that spell began. 14 changes came during a season.

The check's first run, on 2027-01-02, found two changes the file had missed. Washington let Brian Keefe go
on 28 November 2026, after that night's game, and Sacramento let Doug Christie go on 3 December. Adam
Caporn and Mike Woodson took over as interim coaches, and have their rows now, 71 in all.

- Every game played in 2021-22 to 2025-26, 6,605 of them, falls in exactly one spell of each of its teams.
- For each change during a season, the last game before it and the first after it match the saved
  schedules.
- The changes from October 2025 on were read from the NBA's coaching tracker and public lists on
  2026-11-27. The earlier ones were written from memory and checked against the schedules only for their
  game dates. Hire dates before 2021-22 matter only for coach tenure and may be a few days off.

## Left out

- An assistant who stood in for a few games while the head coach was ill, suspended for a game or in
  health protocols, as many were in 2021-22. The head coach of record is kept. Gregg Popovich's absence
  from November 2024 is the exception, since he never returned: Mitch Johnson's spell starts there.
- Coaches before 2021-22 who had left by then. The archive starts with that season.
- The NBA's coach IDs. The roster poll has them for today's coaches, and they can be added as a column
  once it runs.
