# The closing line

Decided 2026-11-25, in the design inspection before the parsers are built. It applies to the odds
parser, the market tables and `api.closing_lines`. The rules are in `swish.parsers.closing`.

## The problem

The design drops a game from any odds snapshot taken at or after its scheduled tip, and calls the last
snapshot before tip the closing line. The scheduled tip there is the NBA's listed time, on the hour or
the half hour. The books give each game their own start, usually 10 to 12 minutes later, and take
pre-game bets until then. Since PR 23 and 25 the collectors take the closing snapshot a minute before
the books' start, so a parser built to the design would drop every closing snapshot. Since PR 26 the
pre-tip snapshot, 15 minutes before the listed time, would stand in as the close, and the pre-tip run's
closing line value would be zero by construction.

## The decision

The NBA's listed time never decides which prices are pre-game. The books' start and the real tip do.

1. **Pre-game.** A game's prices in a snapshot are pre-game when the snapshot was taken before the start
   that same snapshot gives the game (`commence_time`), and before the real tip once it is known.
2. **The close** is a game's last pre-game snapshot, of game lines and of props separately. Each
   snapshot is judged by its own start, so when the books move a game's start the close is the last
   snapshot before the start they settled on.
3. **The real tip** is the first period's start in the live play-by-play, or its earliest first-period
   action when there is no start action. It is known the morning after. Until then the books' start
   alone decides. The guard only ever moves a close earlier.
4. **A late close** is one taken more than 10 minutes before its start, the earlier of the books' start
   and the real tip. It is kept, as the last price known, and marked so that scoring can leave it out.
5. **A snapshot's time** is the fetch time of a live response, and The Odds API's own `timestamp` for a
   past one, never the time it was bought.

## The evidence

- **Live, 22 to 24 November 2026, 15 games.** The real tip came 10 to 13 minutes after the listed time
  and the closing snapshot 9 to 10 minutes after it, so 1 to 4 minutes before the real tip, with every
  book's last update before the snapshot.
- **Past, the 2025-26 snapshots bought so far, 21 October 2025 to 29 March 2026, 1,119 games.**
  - The books' start was 10 to 12 minutes after the listed time in 90% of games (median 11).
  - The old rule picks an earlier snapshot than the close in 1,081 games (97%).
  - The books changed a game's start during the day in 648 games (58%), mostly by a minute or two,
    sometimes from the listed time to 10 minutes later.
  - The books' last start came after the real tip in 336 games (30%). In 123 of them (11%) the
    snapshot before the books' start was taken after the real tip. The guard moves those closes back 5
    to 15 minutes (median 5). With it, no close in the season has a book updated after the real tip.
  - 16 closes are late. 9 are the games of 29 March, whose buy stopped at the 1 PM Eastern slot. The
    other 7 are games that tipped before their one closing call's snapshot, where the next snapshot back
    is the 15-minute grid.

## What it replaces in the design

- Parsers tab, odds parser: "drop a game from a snapshot taken at or after its scheduled tip" becomes
  the pre-game rule above.
- Schema, `api.closing_lines`: "the last snapshot before tip" becomes "the last pre-game snapshot", with
  the late mark.
- The snapshot labels: the closing label is the snapshot a minute before the books' start.
- The collectors' run check: the closing snapshot is checked against the books' start, not "within five
  minutes of the scheduled tip".

## Still to decide with the collectors

- In 10% of 2025-26 games the real tip came more than a minute before the books' start. Live, the guard
  then falls back to the game-line snapshot five minutes before the start, but the props have no such
  snapshot and fall back to the pre-tip one, so the close is late. Taking the closing call at the earlier
  of a minute before the books' start and 9 minutes after the listed time would have been before the
  real tip in all but at most 2 of the 1,119 games.
- A past day's real tip is known when its odds are bought, so the backfill's closing call can ask for
  the minute before the earlier of the books' start and the real tip. That would replace the 123
  closing snapshots that came after the tip.
