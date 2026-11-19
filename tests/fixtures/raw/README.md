# Raw fixtures

Real responses from the sources, saved by the C1 probe on 17 and 18 November 2026 and gzipped. The
collector tests answer requests with these in place of the network.

| File | What it is |
| --- | --- |
| `nba_stats/<endpoint>_0022500615.json.gz` | The seven stats.nba.com files of one finished game, San Antonio at Houston on 20 January 2026. |
| `nba_live/playbyplay_0022500100.json.gz` | The live play-by-play of one finished game from the 2025-26 season. |
| `nba_live/scheduleleaguev2_2026-27_ten_days.json.gz` | The 2026-27 schedule file, cut down to eleven of its dates: one preseason day, the week of 9 to 15 November, two days with games still to play, and the NBA Cup final. Each game is whole. |
| `nba_lineups/daily_lineups_20261117.json.gz` | The lineups file of 17 November 2026, read that evening: three finished games, one being played and one still to tip, every lineup confirmed. |

The game files are for one game. `tests/collectors/helpers.py` writes the game ID a test asks for into
the answer, so one set of files stands in for any game.
