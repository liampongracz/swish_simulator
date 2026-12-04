# Raw fixtures

Real responses from the sources, saved by the C1 probe on 17 and 18 November 2026 and by the R1 probe
on 27 November, and gzipped. Four more were cut from the live archive's files on 3 December for the
parser tests, and 24 game files were copied whole from it the same day. The
collector tests answer requests with these in place of the network.

| File | What it is |
| --- | --- |
| `nba_stats/<endpoint>_0022500615.json.gz` | The seven stats.nba.com files of one finished game, San Antonio at Houston on 20 January 2026. |
| `nba_stats/<endpoint>_0022100005.json.gz` | The four box scores, the summary and the rotation of Boston at New York on 20 October 2021, which went to two overtimes. For the game parser tests, as are the next four rows. |
| `nba_stats/boxscoretraditionalv3_0022500259.json.gz`, `nba_live/boxscore_0022500259.json.gz` | Washington at Minnesota on 19 November 2025, one of three games whose summary the NBA never filled in: the traditional box score, and the live box score that stands in for the summary. |
| `nba_stats/boxscoretraditionalv3_0022100194.json.gz`, `nba_stats/gamerotation_0022100194.json.gz` | Golden State at Charlotte on 14 November 2021, whose rotation has spells that end before they start. |
| `nba_stats/boxscoretraditionalv3_0022100893.json.gz`, `nba_stats/gamerotation_0022100893.json.gz` | Phoenix at Oklahoma City on 24 February 2022, whose rotation has good times and credits Phoenix 127 points where it scored 124. |
| `nba_stats/boxscoretraditionalv3_0022600122.json.gz` | Dallas at Miami on 26 October 2026, from the season the box score began listing the inactive players itself. |
| `nba_stats/commonteamroster_1610612747_2024-25.json.gz` | The Lakers' roster for 2024-25 as stats.nba.com gave it on 27 November 2026: 17 players and 8 coaches. Saved by the R1 probe, as are the next two. |
| `nba_stats/draftcombinestats_2024-25.json.gz` | The draft combine of the 2024-25 season: 83 players. |
| `nba_stats/commonplayerinfo_1629029.json.gz` | One player's details. |
| `nba_stats/scheduleleaguev2_2023-24_twelve_days.json.gz` | The 2023-24 schedule file as stats.nba.com gave it on 25 November 2026, cut down to twelve of its dates: two preseason days, one with teams from outside the NBA, three days in November with a game in Mexico City, the Cup semifinals and final in Las Vegas, the All-Star game, two days in March with the Spurs in Austin, a play-in day and a playoff day. Each game is whole. For the parser tests, as are the next three. |
| `nba_stats/playerindex_some_players.json.gz` | The player index of 1 December 2026, cut down to 29 of its 5,201 players: 15 of the 17 on the saved Lakers roster, some from the season totals and the combine, and a few from long ago. Bronny James and Trey Jemison III are cut on purpose, so the tests have players a roster names before the index does. Each row is whole. |
| `nba_stats/drafthistory_some_picks.json.gz` | The draft history of 1 December 2026, cut down to the 22 picks of those players and of Bronny James. One player was drafted twice, and one pick is from before picks had overall numbers. |
| `nba_stats/leaguedashplayerstats_2026-27_some_players.json.gz` | The 2026-27 season totals as of 1 December 2026, cut down to 10 of its 484 players. |
| `nba_live/playbyplay_0022500100.json.gz` | The live play-by-play of one finished game from the 2025-26 season. |
| `nba_live/playbyplay_<game>.json.gz`, `nba_stats/playbyplayv3_<game>.json.gz` for games 0022500615, 0022100005 and 0022600122 | The two play-by-plays of three games above: San Antonio at Houston, which has a heave, Boston at New York in two overtimes, and Dallas at Miami from 2026-27. The NBA changed nothing in them after the game. For the event parser tests, as are the next two rows. |
| The two play-by-plays and `nba_stats/boxscoretraditionalv3_0022101198.json.gz` | Boston at Milwaukee on 7 April 2022. After the game the NBA moved a rebound to the other team, added a turnover and moved a steal, so the live play-by-play doesn't equal the box score and the second one does. |
| The two play-by-plays and `nba_stats/boxscoretraditionalv3_0022100087.json.gz` | Denver at Minnesota on 30 October 2021. After the game the NBA took out a tip and its rebound, moved a rebound to the other team and moved a block to another shot. |
| `nba_live/scheduleleaguev2_2026-27_ten_days.json.gz` | The 2026-27 schedule file, cut down to eleven of its dates: one preseason day, the week of 9 to 15 November, two days with games still to play, and the NBA Cup final. Each game is whole. |
| `nba_injury/injury_report_<date>_<time>.pdf`, each with a `.rows.txt` beside it | Three injury reports as the NBA served them, copied whole from the live archive on 3 December 2026, one from each layout: 17 April 2022 from the first program, 10 May 2024 from the second, and 7 May 2026 from the second once it stopped writing space characters, with a row cut in two by a page break. The `.rows.txt` file has the rows a person reads off the PDF, one a line: game date, game time, matchup, team, player, status and reason, with a bar between them. Each was checked by eye against the page. |
| `nba_injury/injury_report_2026-01-20_0530PM.pdf` | The report of 5:30 PM Eastern on 20 January 2026, copied whole from the live archive on 3 December 2026: 113 rows over 14 games, nine of them for San Antonio at Houston, whose box scores and props are saved too. It has no `.rows.txt`: the name matching tests use the nine names. |
| `nba_officials/referee_assignments_20261202.html.gz`, `nba_officials/referee_assignments_20261202_before_posting.html.gz` | Two copies of the NBA's referee assignments page of 2 December 2026, whole, from the live archive: one fetched at 8:45 AM Eastern, before the crews were posted, and one an hour later with the crews of the day's 11 games. |
| `nba_lineups/daily_lineups_20261117.json.gz` | The lineups file of 17 November 2026, read that evening: three finished games, one being played and one still to tip, every lineup confirmed. |
| `nba_lineups/daily_lineups_20261124T140003Z.json.gz` and four more named by their fetch time | Five copies of the lineups file of 24 November 2026, a day of three games, whole, from the live archive: the expected fives at 9:00 AM Eastern, the first game's active lists at 6:05 PM, its confirmed fives at 6:36 PM, a copy from after its tip at 7:37 PM, in which one confirmed five has changed, and one from 9:43 PM. |
| `odds_api/odds_20261117.json.gz` | The Odds API's game lines, read at 11:20 PM Eastern on 17 November 2026: two games being played, whose start times are the real ones, and ten of the next day's twelve, from ten books. |
| `odds_api/historical_odds_20231213.json.gz` | A past game-line snapshot from The Odds API's historical endpoint, for 13 December 2023: nineteen games from eight books. |
| `odds_api/historical_odds_20260121T0130.json.gz`, `..._20260121T0134.json.gz`, `..._20260121T0137.json.gz` | Three bought game-line snapshots of 20 January 2026, whole, from the live archive, named by the time each was made for, in UTC: 8:30, 8:34 and 8:37 PM Eastern. Thirteen games each. San Antonio at Houston was listed for 8:00 PM and tipped at 8:35:08, as its saved play-by-play shows. The books had its start at 8:35, then 8:38, then 8:35 again, so the third snapshot has it in play. |
| `odds_api/historical_event_odds_SAS-at-HOU_pre_tip.json.gz` | That game's standard props, bought for 15 minutes before its listed tip: 1,958 prices from ten books, 20 of them a second listing of the same price. |
| `odds_api/historical_event_odds_SAS-at-HOU_closing_first.json.gz` | That game's first-quarter and first-basket props, bought for its close and taken after it had started, so every price in it is an in-play one. |
| `odds_api/historical_event_odds_PHX-at-PHI_closing_first.json.gz` | The first-quarter and first-basket props of Phoenix at Philadelphia, the same evening, bought for a minute before its start: 237 prices, with the market on how the first basket is scored. |
| `odds_api/event_odds_MEM-at-DET_afternoon.json.gz` | The live props of Memphis at Detroit, pulled at 5:15 PM Eastern on 2 December 2026, when the afternoon run is priced: 999 prices from nine books. |

The game files are for one game. `tests/collectors/helpers.py` writes the game ID a test asks for into
the answer, so one set of files stands in for any game. It does the same with the roster's team and
season, the combine's season and the player of the player's details.
