# Raw fixtures

Real responses from the sources, saved by the C1 probe on 17 and 18 November 2026 and by the R1 probe
on 27 November, and gzipped. The
collector tests answer requests with these in place of the network.

| File | What it is |
| --- | --- |
| `nba_stats/<endpoint>_0022500615.json.gz` | The seven stats.nba.com files of one finished game, San Antonio at Houston on 20 January 2026. |
| `nba_stats/commonteamroster_1610612747_2024-25.json.gz` | The Lakers' roster for 2024-25 as stats.nba.com gave it on 27 November 2026: 17 players and 8 coaches. Saved by the R1 probe, as are the next two. |
| `nba_stats/draftcombinestats_2024-25.json.gz` | The draft combine of the 2024-25 season: 83 players. |
| `nba_stats/commonplayerinfo_1629029.json.gz` | One player's details. |
| `nba_live/playbyplay_0022500100.json.gz` | The live play-by-play of one finished game from the 2025-26 season. |
| `nba_live/scheduleleaguev2_2026-27_ten_days.json.gz` | The 2026-27 schedule file, cut down to eleven of its dates: one preseason day, the week of 9 to 15 November, two days with games still to play, and the NBA Cup final. Each game is whole. |
| `nba_lineups/daily_lineups_20261117.json.gz` | The lineups file of 17 November 2026, read that evening: three finished games, one being played and one still to tip, every lineup confirmed. |
| `odds_api/odds_20261117.json.gz` | The Odds API's game lines, read at 11:20 PM Eastern on 17 November 2026: two games being played, whose start times are the real ones, and ten of the next day's twelve, from ten books. |
| `odds_api/historical_odds_20231213.json.gz` | A past game-line snapshot from The Odds API's historical endpoint, for 13 December 2023: nineteen games from eight books. |

The game files are for one game. `tests/collectors/helpers.py` writes the game ID a test asks for into
the answer, so one set of files stands in for any game. It does the same with the roster's team and
season, the combine's season and the player of the player's details.
