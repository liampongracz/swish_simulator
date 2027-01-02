"""The swish parse commands: what a person types to load the schedule and the players."""

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from swish.cli import app
from swish.common import Paths, SwishError
from swish.parsers import cli, game_load
from tests.helpers import FakeClock, seeded_database
from tests.parsers.helpers import (
    CELTICS_BUCKS,
    CELTICS_KNICKS,
    LINES_0130,
    LINES_0134,
    LINES_0137,
    LINEUPS_ACTIVE_LIST,
    LINEUPS_CONFIRMED,
    LINEUPS_DAY,
    LINEUPS_MORNING,
    LIVE,
    NOW,
    PLAY_BY_PLAY,
    PROPS_PRE_TIP,
    REPORT_2022,
    REPORT_2026,
    REPORT_SPURS,
    SCHEDULE_2023,
    SCHEDULE_2026,
    SECOND_PLAY_BY_PLAY,
    SPURS_ROCKETS,
    WARRIORS_HORNETS,
    WIZARDS,
    SavedGame,
    changed,
    correction,
    fetched_at,
    game_file,
    game_players,
    injury_report,
    lineups_copy,
    list_in_box_score,
    list_players,
    raw,
    referee_page,
    rows,
    save,
    save_game,
    save_game_file,
    schedule_game,
    write_corrections,
)

FETCHED = datetime(2026, 12, 1, 11, tzinfo=UTC)


@pytest.fixture
def paths(home: Path, monkeypatch: pytest.MonkeyPatch) -> Paths:
    """A database with the seed tables loaded, as `swish db migrate` and `swish db seed` leave it."""
    monkeypatch.setattr(cli, "new_now", lambda: NOW)
    return seeded_database(home)


def run(*arguments: str, code: int = 0) -> str:
    """Run one parse command. An error swish raised on purpose is returned as its message."""
    result = CliRunner().invoke(app, ["parse", *arguments])
    assert result.exit_code == code, result.output
    if isinstance(result.exception, SwishError):
        return result.output + str(result.exception)
    return result.output


def test_the_schedule_command_loads_each_season_and_says_what_it_left_out(paths: Paths) -> None:
    assert run("schedule") == "No schedule file is waiting to be read.\n"

    clock = FakeClock(FETCHED)
    past = save(paths, clock, "scheduleleaguev2", raw(SCHEDULE_2023), season="2023-24")
    save(paths, clock, "scheduleleaguev2", raw(SCHEDULE_2026), source="nba_live", season="2026-27")
    clock.advance(86400)
    newest = save(paths, clock, "scheduleleaguev2", raw(SCHEDULE_2026), source="nba_live", season="2026-27")

    assert run("schedule").splitlines() == [
        f"2023-24: 55 games from file {past}.",
        "  Left out, All-Star games: 1.",
        "  Left out, games against a team from outside the NBA: 3.",
        "  2 preseason games at a site that isn't in ref.venues, which is left empty for them.",
        f"2026-27: 69 games from file {newest}.",
        "  Left out, games whose teams aren't set yet: 1.",
        "  1 preseason game at a site that isn't in ref.venues, which is left empty for them.",
        "Skipped 1 older schedule file.",
        "Schedule context: 188 rows changed.",
    ]
    assert rows(paths, "SELECT count(*), min(loaded_at), max(loaded_at) FROM core.games") == [(124, NOW, NOW)]
    assert run("schedule") == "No schedule file is waiting to be read.\n"


def test_the_schedule_command_ends_badly_when_a_file_cannot_be_read(paths: Paths) -> None:
    clock = FakeClock(FETCHED)
    save(paths, clock, "scheduleleaguev2", b"{}", source="nba_live", season="2026-27")
    output = run("schedule", code=1)
    assert "1 file couldn't be read:" in output and "The file isn't a season's schedule" in output


def test_the_schedule_command_says_which_arena_needs_a_line_in_the_seed_file(paths: Paths) -> None:
    renamed = raw(SCHEDULE_2026).replace(b'"Scotiabank Arena"', b'"A New Name Arena"')
    save(paths, FakeClock(FETCHED), "scheduleleaguev2", renamed, source="nba_live", season="2026-27")
    output = run("schedule")
    assert (
        "  No arena matched for 5 games at A New Name Arena, Toronto. Add it to "
        "database/seeds/ref.venue_names.csv, and to ref.venues.csv if the building is new."
    ) in output
    assert rows(
        paths, "SELECT count(*) FROM core.games WHERE venue_id IS NULL AND season_type = 'regular'"
    ) == [(5,)]


def test_the_reference_command_loads_the_players_and_says_what_is_missing(paths: Paths) -> None:
    assert run("reference") == "No reference file is waiting to be read.\n"

    clock = FakeClock(FETCHED)
    save(paths, clock, "playerindex", raw("nba_stats/playerindex_some_players"), season="2026-27")
    save(
        paths,
        clock,
        "commonteamroster",
        raw("nba_stats/commonteamroster_1610612747_2024-25"),
        season="2024-25",
    )
    save(
        paths,
        clock,
        "leaguedashplayerstats",
        raw("nba_stats/leaguedashplayerstats_2026-27_some_players"),
        season="2026-27",
    )
    assert run("reference").splitlines() == [
        "Read 2 files and skipped 1 that a newer file replaces or that are of a season still being played.",
        "ref.players: 31 players, 31 added or changed. 17 have a birth date.",
        "ref.roster_pulls: 17 rows from 1 roster fetched live.",
        "The archive has no good copy of the draft history, so what it gives is empty.",
    ]

    clock.time = datetime(2027, 7, 2, tzinfo=UTC)
    save(
        paths,
        clock,
        "leaguedashplayerstats",
        raw("nba_stats/leaguedashplayerstats_2026-27_some_players"),
        season="2026-27",
    )
    save(paths, clock, "drafthistory", b"not JSON")
    output = run("reference", code=1)
    assert "ref.player_seasons: 10 rows for 1 season starting in 2026." in output
    assert "1 file couldn't be read:" in output and "has no DraftHistory table" in output


def test_the_status_command_shows_the_files_and_the_tables(paths: Paths) -> None:
    assert run("status").splitlines() == [
        "Files:",
        "  schedule        none in the archive",
        "  reference       none in the archive",
        "  transactions    none in the archive",
        "  box_scores      none in the archive",
        "  rotation        none in the archive",
        "  events          none in the archive",
        "  injury_reports  none in the archive",
        "  referees        none in the archive",
        "  lineups         none in the archive",
        "  odds            none in the archive",
        "  0 waiting files of kinds no parser reads yet.",
        "core.games:",
        "  empty",
        "ref.players: 0 players, 0 with a birth date and 0 with a wingspan.",
        "ref.player_seasons: 0 rows for 0 seasons.",
        "ref.officials: 0 officials.",
        "ref.transactions: 0 moves, 0 of them withdrawn.",
        "ref.rosters: 0 spells, 0 of them current.",
        "Games loaded, of those that are final, leaving the preseason out:",
        "  none",
        "pregame.injury_reports, by the season of the game:",
        "  empty",
        "pregame.referee_assignments: 0 games from the referee page and 0 from the box score, 0 officials "
        "with no match.",
        "pregame.lineups: 0 games with an expected lineup, 0 with a confirmed one, 0 with one recovered from "
        "the box score and 0 with the actual one, 0 rows.",
        "market.odds_snapshots, by the season of the game:",
        "  empty",
        "ref.id_map, the names matched to players:",
        "  empty",
    ]

    clock = FakeClock(FETCHED)
    save(paths, clock, "scheduleleaguev2", raw(SCHEDULE_2023), season="2023-24")
    save(paths, clock, "scheduleleaguev2", b"{}", season="2022-23")
    save(paths, clock, "playerindex", raw("nba_stats/playerindex_some_players"), season="2026-27")
    save(paths, clock, "boxscoretraditionalv3", b"{}", season="2026-27")
    save(paths, clock, "playbyplayv3", b"{}", season="2026-27")
    save(paths, clock, "odds", b"[]", source="odds_api", season="2026-27")
    save(paths, clock, "transactions", b"{}", source="nba_transactions")
    run("schedule", code=1)
    clock.advance(60)
    save(paths, clock, "scheduleleaguev2", raw(SCHEDULE_2023), season="2023-24")

    assert run("status").splitlines() == [
        "Files:",
        "  schedule        1 to read, 1 parsed, 1 failed",
        "  reference       1 to read",
        "  transactions    none in the archive",
        "  box_scores      1 to read",
        "  rotation        none in the archive",
        "  events          1 to read",
        "  injury_reports  none in the archive",
        "  referees        none in the archive",
        "  lineups         none in the archive",
        "  odds            1 to read",
        "  1 waiting file of kinds no parser reads yet.",
        "core.games:",
        "  2023-24 preseason      8 games, 8 final, 2 with no arena matched",
        "  2023-24 regular       40 games, 40 final",
        "  2023-24 cup_final      1 game, 1 final",
        "  2023-24 play_in        2 games, 2 final",
        "  2023-24 playoffs       4 games, 4 final",
        "ref.players: 0 players, 0 with a birth date and 0 with a wingspan.",
        "ref.player_seasons: 0 rows for 0 seasons.",
        "ref.officials: 0 officials.",
        "ref.transactions: 0 moves, 0 of them withdrawn.",
        "ref.rosters: 0 spells, 0 of them current.",
        "Games loaded, of those that are final, leaving the preseason out:",
        "  2023-24     0 of 47 with box scores, 0 with spells, 0 with events",
        "pregame.injury_reports, by the season of the game:",
        "  empty",
        "pregame.referee_assignments: 0 games from the referee page and 0 from the box score, 0 officials "
        "with no match.",
        "pregame.lineups: 0 games with an expected lineup, 0 with a confirmed one, 0 with one recovered from "
        "the box score and 0 with the actual one, 0 rows.",
        "market.odds_snapshots, by the season of the game:",
        "  empty",
        "ref.id_map, the names matched to players:",
        "  empty",
    ]


def test_the_games_command_loads_each_game_and_says_what_it_found(paths: Paths) -> None:
    assert run("games") == "No game is waiting to be loaded.\n"

    clock = FakeClock(FETCHED)
    save_game(paths, clock, SPURS_ROCKETS)
    save_game_file(paths, clock, SPURS_ROCKETS, PLAY_BY_PLAY, source=LIVE)
    save_game_file(paths, clock, SPURS_ROCKETS, SECOND_PLAY_BY_PLAY)
    save_game(paths, clock, WARRIORS_HORNETS, ("boxscoretraditionalv3", "gamerotation"))
    save_game_file(paths, clock, CELTICS_KNICKS, "boxscoretraditionalv3")

    waiting = (
        "1 game with files in the archive isn't in core.games, and was left for the next run. Run "
        "`swish parse schedule` first."
    )
    assert run("games").splitlines() == [
        "Loaded 2 games, 1 with every player's spells on the floor.",
        "  core.chances: 227 rows",
        "  core.events: 576 rows",
        "  core.game_officials: 3 rows",
        "  core.player_game_stats: 540 rows",
        "  core.player_games: 61 rows",
        "  core.player_matchups: 158 rows",
        "  core.player_spells: 79 rows",
        "  core.possessions: 196 rows",
        "  core.stint_players: 350 rows",
        "  core.stints: 35 rows",
        "  ref.officials: 3 officials",
        "1 game was loaded without spells:",
        "  0022100194: The rotation doesn't fit the game: the away team doesn't have five players on the "
        "floor for 2,168.6 seconds; the away team has a spell that ends before it starts; the home team "
        "doesn't have five players on the floor for 2,880.0 seconds; the home team has a spell that ends "
        "before it starts.",
        "The play-by-play's running score follows its actions in 1 game. 0 later fixes from the NBA's "
        "second play-by-play were put on the actions.",
        "1 game has no play-by-play that can be used:",
        "  0022100194: The archive has no good copy of the live play-by-play.",
        "1 game passed the box score test and has its events, possessions, chances and stints loaded.",
        "1 game didn't pass the check summary, which is written in ops.game_loads:",
        "  0022100194",
        waiting,
    ]
    assert rows(paths, "SELECT DISTINCT loaded_at FROM core.player_games") == [(NOW,)]
    # A second run has only the game the schedule doesn't have yet.
    assert run("games").splitlines() == [waiting]


def test_the_games_command_ends_badly_when_a_game_cannot_be_loaded(paths: Paths) -> None:
    def short(whole: Any) -> None:
        whole["boxScoreTraditional"]["homeTeam"]["players"][0]["statistics"]["assists"] -= 1

    clock = FakeClock(FETCHED)
    save_game(paths, clock, SPURS_ROCKETS, ())
    save_game(paths, clock, CELTICS_KNICKS, ("boxscoretraditionalv3",))
    save_game_file(
        paths,
        clock,
        SPURS_ROCKETS,
        "boxscoretraditionalv3",
        changed(game_file(SPURS_ROCKETS, "boxscoretraditionalv3"), short),
    )
    clock.advance(60)
    save_game_file(paths, clock, CELTICS_KNICKS, "boxscoresummaryv3", b"not JSON")

    why = (
        "The traditional box score doesn't add up: the home team's ast is 29, and its players' add up to 28."
    )
    assert run("games", "--limit", "5", code=1).splitlines() == [
        "Loaded 1 game, 0 with every player's spells on the floor.",
        "  core.chances: 0 rows",
        "  core.events: 0 rows",
        "  core.game_officials: 0 rows",
        "  core.player_game_stats: 0 rows",
        "  core.player_games: 29 rows",
        "  core.player_matchups: 0 rows",
        "  core.player_spells: 0 rows",
        "  core.possessions: 0 rows",
        "  core.stint_players: 0 rows",
        "  core.stints: 0 rows",
        "  ref.officials: 0 officials",
        "1 game couldn't be loaded and keeps what it had:",
        f"  0022500615: {why}",
        "1 game was loaded without spells:",
        "  0022100005: The archive has no good copy of the rotation.",
        "The play-by-play's running score follows its actions in 0 games. 0 later fixes from the NBA's "
        "second play-by-play were put on the actions.",
        "1 game has no play-by-play that can be used:",
        "  0022100005: The archive has no good copy of the live play-by-play.",
        "0 games passed the box score test and have their events, possessions, chances and stints loaded.",
        "1 game didn't pass the check summary, which is written in ops.game_loads:",
        "  0022100005",
        "1 file couldn't be read:",
        "  archive/nba_stats/boxscoresummaryv3/2021-22/2021-10-20/0022100005_20261201T110101Z.json.gz: "
        "The summary box score is not valid JSON.",
    ]
    assert run("status").splitlines() == [
        "Files:",
        "  schedule        none in the archive",
        "  reference       none in the archive",
        "  transactions    none in the archive",
        "  box_scores      2 parsed, 1 failed",
        "  rotation        none in the archive",
        "  events          none in the archive",
        "  injury_reports  none in the archive",
        "  referees        none in the archive",
        "  lineups         none in the archive",
        "  odds            none in the archive",
        "  0 waiting files of kinds no parser reads yet.",
        "core.games:",
        "  2021-22 regular        1 game, 1 final",
        "  2025-26 regular        1 game, 1 final",
        "ref.players: 0 players, 0 with a birth date and 0 with a wingspan.",
        "ref.player_seasons: 0 rows for 0 seasons.",
        "ref.officials: 0 officials.",
        "ref.transactions: 0 moves, 0 of them withdrawn.",
        "ref.rosters: 0 spells, 0 of them current.",
        "Games loaded, of those that are final, leaving the preseason out:",
        "  2021-22     1 of 1 with box scores, 0 with spells, 0 with events",
        "  2025-26     0 of 1 with box scores, 0 with spells, 0 with events",
        "pregame.injury_reports, by the season of the game:",
        "  empty",
        "pregame.referee_assignments: 0 games from the referee page and 0 from the box score, 0 officials "
        "with no match.",
        "pregame.lineups: 0 games with an expected lineup, 0 with a confirmed one, 0 with one recovered from "
        "the box score and 0 with the actual one, 0 rows.",
        "market.odds_snapshots, by the season of the game:",
        "  empty",
        "ref.id_map, the names matched to players:",
        "  empty",
        "2 games are held. `swish parse held` lists each with its reason.",
        "1 game couldn't be loaded on the last try:",
        f"  0022500615, held at box_scores: {why}",
    ]


def test_the_games_command_stops_at_its_limit(paths: Paths) -> None:
    clock = FakeClock(FETCHED)
    save_game(paths, clock, SPURS_ROCKETS, ("boxscoretraditionalv3", "gamerotation"))
    save_game(paths, clock, CELTICS_KNICKS, ("boxscoretraditionalv3", "gamerotation"))

    output = run("games", "--limit", "1").splitlines()

    assert output[0] == "Loaded 1 game, 1 with every player's spells on the floor."
    assert output[-1] == "1 game still to load. Run the command again for the rest."
    assert rows(paths, "SELECT game_id FROM ops.game_loads") == [("0022100005",)]


def test_the_games_command_counts_the_later_fixes_and_names_a_game_that_differs(paths: Paths) -> None:
    clock = FakeClock(FETCHED)
    save_game(paths, clock, CELTICS_BUCKS, ("boxscoretraditionalv3",))
    save_game_file(paths, clock, CELTICS_BUCKS, PLAY_BY_PLAY, source=LIVE)
    save_game_file(paths, clock, CELTICS_BUCKS, SECOND_PLAY_BY_PLAY)

    said = run("games").splitlines()

    # The fixture has no rotation, so the game's spells come from its play-by-play.
    assert said[0] == "Loaded 1 game, 1 with every player's spells on the floor."
    assert said[12:15] == [
        "The play-by-play's running score follows its actions in 1 game. 5 later fixes from the NBA's "
        "second play-by-play were put on the actions.",
        "1 game passed the box score test and has its events, possessions, chances and stints loaded. In 1 "
        "game with no usable rotation the spells were worked out from the play-by-play.",
        "1 game didn't pass the check summary, which is written in ops.game_loads:",
    ]
    assert not any("event_counts" in line for line in said)

    # A feed that names an unknown action is loaded, and the action is reported.
    def rename(whole: Any) -> None:
        whole["game"]["actions"][3]["actionType"] = "drone"

    clock.advance(86400)
    save_game_file(
        paths,
        clock,
        CELTICS_BUCKS,
        PLAY_BY_PLAY,
        changed(game_file(CELTICS_BUCKS, PLAY_BY_PLAY, LIVE), rename),
        source=LIVE,
    )
    said = run("games").splitlines()

    assert "1 game didn't pass the check action_types, which is written in ops.game_loads:" in said
    assert "An action the parser doesn't know, kept as it arrived in 1 game: drone" in said


def test_only_a_long_list_of_held_games_points_to_the_held_command(
    capsys: pytest.CaptureFixture[str],
) -> None:
    games = [f"00226{number:05}" for number in range(1, cli.NAMED + 3)]

    cli._games(games, "didn't pass the check spells_agree, which is written in ops.game_loads")
    cli._games(
        games,
        "is held at the step events and keeps the events it had",
        "are held at the step events and keep the events they had",
        held=True,
    )

    not_held, held = (lines := capsys.readouterr().out.splitlines())[: cli.NAMED + 2], lines[cli.NAMED + 2 :]
    assert not_held[0] == "22 games didn't pass the check spells_agree, which is written in ops.game_loads:"
    assert not_held[-1] == "  and 2 more."
    assert held[0] == "22 games are held at the step events and keep the events they had:"
    assert held[-1] == "  and 2 more. `swish parse held` lists every game that is held."


def test_the_held_command_lists_each_held_game_and_the_games_command_counts_the_lines_used(
    paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    def dunk_too_early(whole: Any) -> None:
        next(one for one in whole["game"]["actions"] if one["actionNumber"] == 12)["orderNumber"] = 95000

    write_corrections(monkeypatch, paths.home)
    assert run("held").splitlines() == [
        "No game is held.",
        "The corrections file has 0 lines for 0 games.",
    ]

    clock = FakeClock(FETCHED)
    save_game(paths, clock, SPURS_ROCKETS)
    feed = changed(game_file(SPURS_ROCKETS, PLAY_BY_PLAY, LIVE), dunk_too_early)
    save_game_file(paths, clock, SPURS_ROCKETS, PLAY_BY_PLAY, feed, source=LIVE)
    save_game_file(paths, clock, SPURS_ROCKETS, SECOND_PLAY_BY_PLAY)
    save_game(paths, clock, CELTICS_BUCKS, ("boxscoretraditionalv3",))
    save_game_file(paths, clock, CELTICS_BUCKS, PLAY_BY_PLAY, source=LIVE)
    save_game_file(paths, clock, CELTICS_BUCKS, SECOND_PLAY_BY_PLAY)
    # A final game with no file in the archive.
    schedule_game(paths, CELTICS_KNICKS)
    run("games")

    not_tried = (
        "1 final game has not been tried yet. `swish parse games` tries a game once its box score is in "
        "the archive."
    )
    assert run("held").splitlines() == [
        "1 game is held:",
        "  0022500615  2026-01-20  SAS at HOU  held at events: The play-by-play's running score doesn't "
        "follow its actions: after action 10 the feed has 0 to 0, home team first, and the actions add up "
        "to 2 to 0; after action 14 the feed has 2 to 3, home team first, and the actions add up to 0 to 3.",
        not_tried,
        "The corrections file has 0 lines for 0 games.",
    ]

    # One line puts the first game right, and one for the second names a difference it doesn't have.
    write_corrections(
        monkeypatch,
        paths.home,
        correction(
            SPURS_ROCKETS,
            "reorder",
            action=12,
            says="A. Thompson cutting DUNK (2 PTS) (A. Sengun 1 AST)",
            after=11,
        ),
        correction(CELTICS_BUCKS, "waive", check="alternation", action=5),
    )
    why = (
        "1 of the game's 1 lines in the corrections file no longer fit it. Remove or rewrite: the waive "
        "line for alternation, action 5: the test no longer finds that difference."
    )
    said = run("games").splitlines()

    assert said[0] == "Loaded 2 games, 1 with every player's spells on the floor."
    assert (
        "The spells of 1 held game stay as the last full load left them, with the events built on them."
        in said
    )
    assert said[14:18] == [
        "1 game passed the box score test and has its events, possessions, chances and stints loaded.",
        "1 line of the corrections file was used, on 1 game.",
        "1 game is held at the step corrections and keeps the events it had:",
        f"  0022101198: {why}",
    ]
    assert run("held").splitlines() == [
        "1 game is held:",
        "  0022101198  2022-04-07  BOS at MIL  held at corrections, keeps the events of an earlier load: "
        f"{why}",
        not_tried,
        "The corrections file has 2 lines for 2 games.",
    ]
    assert run("status").splitlines()[-1] == (
        "1 game is held. `swish parse held` lists each with its reason."
    )
    # The held game keeps its events, so both count as loaded with them.
    assert "  2021-22     1 of 2 with box scores, 1 with spells, 1 with events" in run("status").splitlines()


def test_the_games_command_stops_at_a_corrections_file_that_is_not_written_right(
    paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_corrections(monkeypatch, paths.home, correction(SPURS_ROCKETS, "swap", action=12))

    problem = (
        'Line 1 of the corrections file is of kind "swap". The kinds are: reorder, set, drop, add, waive.'
    )
    assert problem in run("games", code=1)
    assert problem in run("held", code=1)


# What a parser says of its names before `swish parse reference` has run.
NO_PLAYERS = (
    "No name was matched to a player, since ref.players is empty. Run `swish parse reference`, then "
    "`swish parse names`."
)


def save_report(paths: Paths, clock: FakeClock, name: str, content: bytes | None = None) -> int:
    return save(
        paths,
        clock,
        "injury_report",
        injury_report(name) if content is None else content,
        source="nba_injury",
        season="2025-26",
        label=f"report-{name.split('_')[3]}",
        extension="pdf",
    )


def test_the_injuries_command_loads_each_report_and_says_what_it_left_out(paths: Paths) -> None:
    clock = FakeClock(FETCHED)
    save_report(paths, clock, REPORT_2026)
    assert "core.games is empty. Run `swish parse schedule` first." in run("injuries", code=1)

    # Three of the report's four games, as the schedule parser would have put them.
    games = (
        ("0042500201", "2026-05-07", 1610612739, 1610612765),
        ("0042500211", "2026-05-07", 1610612747, 1610612760),
        ("0042500222", "2026-05-08", 1610612752, 1610612755),
    )
    for game_id, day, away, home in games:
        rows(
            paths,
            "INSERT INTO core.games (game_id, season, season_type, is_cup, game_date, home_team_id, "
            "away_team_id, is_neutral_site, status, schedule_known_at, source, source_file_id, "
            "parser_version, loaded_at) VALUES (?, 2025, 'playoffs', false, ?, ?, ?, false, 'final', ?, "
            "'nba_live', 0, 1, ?) RETURNING game_id",
            game_id,
            day,
            home,
            away,
            NOW,
            NOW,
        )
    clock.advance(60)
    save_report(paths, clock, REPORT_2026)
    clock.advance(60)
    save_report(paths, clock, REPORT_2022)
    clock.advance(60)
    save_report(paths, clock, REPORT_2026, b"<html>Not found</html>")

    said = run("injuries", code=1).splitlines()

    assert said[:8] == [
        "Loaded 2 reports: 12 rows, 0 of them for a team that hadn't filed.",
        "  Skipped 1 older copy of a report.",
        "  1 row cut in two by a page break, put back together.",
        "  Left out 29 rows of 8 games that aren't on the schedule, over every report that lists them:",
        "    2022-04-17 ATL@MIA: 8 rows",
        "    2022-04-17 BKN@BOS: 3 rows",
        "    2022-04-17 CHI@MIL: 4 rows",
        "    2022-04-17 NOP@PHX: 4 rows",
    ]
    assert said[11] == "    2026-05-08 SAS@MIN: 4 rows"
    assert said[12] == NO_PLAYERS
    assert said[13].startswith("Reading took 0.") and "The run took" in said[13]
    assert said[14] == "1 file couldn't be read:"
    assert "The report can't be opened as a PDF" in said[15]
    assert run("injuries") == "No injury report is waiting to be read.\n"
    # A run that loads no report has no name to match.
    clock.advance(60)
    save_report(paths, clock, REPORT_2026, b"<html>Not found</html>")
    said = run("injuries", code=1).splitlines()
    assert said[0] == "Loaded 0 reports: 0 rows, 0 of them for a team that hadn't filed."
    assert NO_PLAYERS not in said

    status = run("status").splitlines()
    assert "  injury_reports  2 parsed, 1 skipped, 2 failed" in status
    at = status.index("pregame.injury_reports, by the season of the game:")
    assert status[at + 1] == "  2025-26 1 report, 12 rows, 0 for a team that hadn't filed"


def test_the_injuries_command_stops_at_its_limit(paths: Paths) -> None:
    rows(
        paths,
        "INSERT INTO core.games (game_id, season, season_type, is_cup, game_date, home_team_id, "
        "away_team_id, is_neutral_site, status, schedule_known_at, source, source_file_id, "
        "parser_version, loaded_at) VALUES ('0042500232', 2025, 'playoffs', false, '2026-05-08', "
        "1610612750, 1610612759, false, 'final', ?, 'nba_live', 0, 1, ?) RETURNING game_id",
        NOW,
        NOW,
    )
    clock = FakeClock(FETCHED)
    save_report(paths, clock, REPORT_2022)
    clock.advance(60)
    save_report(paths, clock, REPORT_2026)

    said = run("injuries", "--limit", "1").splitlines()
    assert said[0] == "Loaded 1 report: 0 rows, 0 of them for a team that hadn't filed."
    assert said[-1] == "1 report still to read."
    said = run("injuries", "--limit", "1").splitlines()
    assert said[0] == "Loaded 1 report: 4 rows, 1 of them for a team that hadn't filed."


def test_the_referees_command_loads_the_page_and_the_crews_of_the_other_games(paths: Paths) -> None:
    said = run("referees").splitlines()
    assert said == [
        "No version of the referee page is waiting to be read.",
        "Crews from the box score, for the games no saved page lists: 0 games, 0 rows.",
    ]

    # Two of the page's eleven games, and a game from before the page was collected.
    for game_id, day, away, home in (
        ("0022600301", "2026-12-02", 1610612763, 1610612765),
        ("0022600302", "2026-12-02", 1610612743, 1610612755),
        ("0022100005", "2021-10-20", 1610612738, 1610612752),
    ):
        rows(
            paths,
            "INSERT INTO core.games (game_id, season, season_type, is_cup, game_date, home_team_id, "
            "away_team_id, is_neutral_site, status, schedule_known_at, source, source_file_id, "
            "parser_version, loaded_at) VALUES (?, 2026, 'regular', false, ?, ?, ?, false, 'final', ?, "
            "'nba_live', 0, 1, ?) RETURNING game_id",
            game_id,
            day,
            home,
            away,
            NOW,
            NOW,
        )
    for official_id, name, number in ((1830, "Scott Foster", 48), (2530, "Ed Malloy", 14)):
        rows(
            paths,
            "INSERT INTO core.game_officials (game_id, official_id, full_name, jersey_num, source, "
            "source_file_id, parser_version, loaded_at) VALUES ('0022100005', ?, ?, ?, 'nba_stats', 0, 1, ?) "
            "RETURNING game_id",
            official_id,
            name,
            number,
            NOW,
        )
    rows(
        paths,
        "INSERT INTO ref.officials VALUES (1830, 'Scott Foster', 48, 2021, 'x', 0, 1, ?) RETURNING 1",
        NOW,
    )
    clock = FakeClock(FETCHED)
    save(
        paths,
        clock,
        "referee_assignments",
        referee_page(),
        source="nba_officials",
        season="2026-27",
        extension="html",
    )
    clock.advance(3600)
    save(paths, clock, "referee_assignments", b"<html></html>", source="nba_officials", extension="html")

    said = run("referees", code=1).splitlines()

    assert said[:3] == [
        "Read 1 version of the referee page, 1 with crews: 6 rows.",
        "  9 games a page lists aren't on the schedule, so left out:",
        "    2026-12-02 Brooklyn @ Oklahoma City, on 1 version",
    ]
    assert said[12:] == [
        "5 officials have no match in ref.officials yet, and are kept by name: Aaron Smith (#51), Brandon "
        "Schwab (#49), James Capers (#19), Nate Cearley (#84), Ray Acosta (#54).",
        "Crews from the box score, for the games no saved page lists: 1 game, 2 rows.",
        "1 file couldn't be read:",
        said[-1],
    ]
    assert 'The page has no section headed "NBA Referee Assignments".' in said[-1]

    status = run("status").splitlines()
    # The test's clock is before the page's day, so the page waits for its other nine games.
    assert said[11].startswith("  1 version lists a game that may still be put on the schedule.")
    assert "  referees        1 waiting for the schedule, 1 failed" in status
    assert (
        "pregame.referee_assignments: 2 games from the referee page and 1 from the box score, 5 officials "
        "with no match."
    ) in status


def test_the_lineups_command_loads_each_teams_versions(paths: Paths) -> None:
    assert run("lineups").splitlines() == [
        "No copy of the lineups file is waiting to be read.",
        "Actual lineups from the box score: 0 games, 0 rows.",
        "Confirmed lineups recovered from the box score, for a team whose own wasn't caught before the tip: "
        "0 teams, 0 rows.",
    ]

    # Two of the day's three games.
    for game_id, away, home in (
        ("0022600052", 1610612765, 1610612753),
        ("0022600053", 1610612738, 1610612764),
    ):
        rows(
            paths,
            "INSERT INTO core.games (game_id, season, season_type, is_cup, game_date, home_team_id, "
            "away_team_id, is_neutral_site, status, schedule_known_at, source, source_file_id, "
            "parser_version, loaded_at) VALUES (?, 2026, 'regular', false, ?, ?, ?, false, 'scheduled', ?, "
            "'nba_live', 0, 1, ?) RETURNING game_id",
            game_id,
            LINEUPS_DAY,
            home,
            away,
            NOW,
            NOW,
        )
    for stamp in (LINEUPS_MORNING, LINEUPS_ACTIVE_LIST, LINEUPS_CONFIRMED):
        save(
            paths,
            FakeClock(fetched_at(stamp)),
            "daily_lineups",
            lineups_copy(stamp),
            source="nba_lineups",
            season="2026-27",
            game_date=LINEUPS_DAY,
        )
    save(
        paths,
        FakeClock(fetched_at(LINEUPS_CONFIRMED) + timedelta(minutes=1)),
        "daily_lineups",
        b"{}",
        source="nba_lineups",
        game_date=LINEUPS_DAY,
    )

    said = run("lineups", code=1).splitlines()

    assert said[:-1] == [
        "Read 3 copies of the lineups file, for 1 day: 8 versions of a team's entry (6 expected, 2 "
        "confirmed), 90 rows.",
        "  1 game the file lists isn't on the schedule, so left out:",
        "    0022600054, in 3 copies",
        # The test's clock is before the day, so its copies wait for the third game.
        "  3 copies list a game that may still be put on the schedule. The other games are loaded, and the "
        "day is read again once `swish parse schedule` has loaded a newer one.",
        "Actual lineups from the box score: 0 games, 0 rows.",
        "Confirmed lineups recovered from the box score, for a team whose own wasn't caught before the tip: "
        "0 teams, 0 rows.",
        "1 file couldn't be read:",
    ]
    assert "The file has no list of games." in said[-1]

    status = run("status").splitlines()
    assert "  lineups         3 waiting for the schedule, 1 failed" in status
    assert (
        "pregame.lineups: 2 games with an expected lineup, 1 with a confirmed one, 0 with one recovered from "
        "the box score and 0 with the actual one, 90 rows."
    ) in status


def test_the_odds_command_loads_the_snapshots_and_labels_them(paths: Paths) -> None:
    assert run("odds").splitlines() == [
        "No odds response is waiting to be read.",
        "Labels set or changed on 0 snapshots.",
    ]

    schedule_game(paths, SPURS_ROCKETS, tip_at=datetime(2026, 1, 21, 1, 0, tzinfo=UTC))
    bought = FakeClock(datetime(2026, 11, 25, 3, 34, 41, tzinfo=UTC))
    for name, endpoint, minute in (
        (LINES_0130, "historical_odds", 30),
        (LINES_0134, "historical_odds", 34),
        (LINES_0137, "historical_odds", 37),
        (PROPS_PRE_TIP, "historical_event_odds", 0),
    ):
        bought.advance(1)
        slot_at = datetime(2026, 1, 21, 1, minute, tzinfo=UTC) - timedelta(minutes=15 * (minute == 0))
        save(
            paths,
            bought,
            endpoint,
            raw(name),
            source="odds_api",
            params={"date": str(slot_at)},
            slot_at=slot_at,
        )
    bought.advance(1)
    save(paths, bought, "event_odds", b"<html>", source="odds_api")

    said = run("odds", code=1).splitlines()

    assert [line for line in said[:-1] if not line.startswith("The run took")] == [
        "Read 4 odds responses: 3 snapshots of a game, 2,050 prices.",
        "  7 listings of a game that had started, so with in-play prices, not read.",
        "  20 prices a book listed twice. The better one for the bettor is kept.",
        "  10 games the responses list aren't on the schedule, so left out:",
        "    2026-01-20 Los Angeles Lakers at Denver Nuggets, in 3 responses",
        "    2026-01-20 Miami Heat at Sacramento Kings, in 3 responses",
        "    2026-01-20 Minnesota Timberwolves at Utah Jazz, in 3 responses",
        "    2026-01-20 Toronto Raptors at Golden State Warriors, in 3 responses",
        "    2026-01-21 Atlanta Hawks at Memphis Grizzlies, in 3 responses",
        "    2026-01-21 Brooklyn Nets at New York Knicks, in 3 responses",
        "    2026-01-21 Cleveland Cavaliers at Charlotte Hornets, in 3 responses",
        "    2026-01-21 Detroit Pistons at New Orleans Pelicans, in 3 responses",
        "    2026-01-21 Indiana Pacers at Boston Celtics, in 3 responses",
        "    2026-01-21 Oklahoma City Thunder at Milwaukee Bucks, in 3 responses",
        "Labels set or changed on 2 snapshots.",
        NO_PLAYERS,
        "1 file couldn't be read:",
    ]
    assert "The file isn't JSON" in said[-1]

    # A response of game lines prints no player, so no name is looked at.
    bought.advance(1)
    save(paths, bought, "historical_odds", raw(LINES_0130), source="odds_api", params={"date": "again"})
    said = run("odds").splitlines()
    assert said[0].startswith("Read 1 odds response: 1 snapshot of a game, ")
    assert not [line for line in said if line.startswith(("Players:", "No name"))]

    status = run("status").splitlines()
    assert "  odds            5 parsed, 1 failed" in status
    assert status[-5:] == [
        "market.odds_snapshots, by the season of the game:",
        "  2025-26 game_lines 3 snapshots of 1 game, 168 prices, 1 with a closing snapshot",
        "  2025-26 props      1 snapshot of 1 game, 1,938 prices, 1 with a closing snapshot, 1 of them late",
        "ref.id_map, the names matched to players:",
        "  empty",
    ]
    assert run("odds").splitlines() == [
        "No odds response is waiting to be read.",
        "Labels set or changed on 0 snapshots.",
    ]


def test_the_names_command_matches_every_name_and_lists_the_ones_that_wait(paths: Paths) -> None:
    assert run("names", code=1) == (
        "ref.players is empty, so no name can be matched. Run `swish parse reference` first.\n"
    )

    # San Antonio at Houston: its box scores, the injury report of that evening and its props.
    clock = FakeClock(datetime(2026, 1, 21, 9, tzinfo=UTC))
    save_game(paths, clock, SPURS_ROCKETS)
    list_players(paths, game_players(SPURS_ROCKETS))
    run("games")
    save(
        paths,
        clock,
        "injury_report",
        injury_report(REPORT_SPURS),
        source="nba_injury",
        season="2025-26",
        label="report-0530PM",
        extension="pdf",
    )
    slot_at = datetime(2026, 1, 21, 0, 45, tzinfo=UTC)
    save(
        paths,
        FakeClock(datetime(2026, 11, 25, 3, 34, 41, tzinfo=UTC)),
        "historical_event_odds",
        raw(PROPS_PRE_TIP),
        source="odds_api",
        params={"date": str(slot_at)},
        slot_at=slot_at,
    )

    assert "Players: 9 rows given a player, 9 of 9 names matched." in run("injuries").splitlines()
    assert "Players: 1,938 rows given a player, 17 of 17 names matched." in run("odds").splitlines()
    assert run("names").splitlines() == [
        "The injury reports: 9 names on 9 rows. Matched: 9 by the name itself. Waiting for review: 0.",
        "  0 rows given a player or another one. 0 rows have a name and no player.",
        "The prop odds: 17 names on 1,938 rows. Matched: 17 by the name itself. Waiting for review: 0.",
        "  0 rows given a player or another one. 0 rows have a name and no player.",
    ]

    # The reports of 2024-25 printed Bub Carrington as Carlton, and a report of that season printed a
    # two-way player of the 76ers who never got into a game.
    game = SavedGame("0022400456", 2024, date(2025, 1, 1), 1610612741, WIZARDS, 0, 107, 125)
    schedule_game(paths, game, venue_id=None)
    list_players(paths, {1642267: "Bub Carrington"})
    list_in_box_score(paths, game, WIZARDS, 1642267)
    for name in ("Carrington, Carlton", "Tubelis, Azuolas"):
        rows(
            paths,
            "INSERT INTO pregame.injury_reports (report_at, game_id, team_id, player_name_raw, status, "
            "source, source_file_id, parser_version, loaded_at) VALUES (?, ?, ?, ?, 'out', 'nba_injury', 0, "
            "1, ?) RETURNING game_id",
            NOW,
            game.game_id,
            WIZARDS,
            name,
            NOW,
        )

    assert run("names").splitlines()[:2] == [
        "The injury reports: 11 names on 11 rows. Matched: 9 by the name itself, 1 by a line of the seed "
        "file. Waiting for review: 1.",
        "  1 row given a player or another one. 1 row has a name and no player.",
    ]
    rows(paths, "DELETE FROM ref.player_names WHERE name = 'Carlton Carrington' RETURNING name")
    assert run("names").splitlines() == [
        "The injury reports: 11 names on 11 rows. Matched: 9 by the name itself. Waiting for review: 2.",
        "  1 row given a player or another one. 2 rows have a name and no player.",
        "The prop odds: 17 names on 1,938 rows. Matched: 17 by the name itself. Waiting for review: 0.",
        "  0 rows given a player or another one. 0 rows have a name and no player.",
        "Waiting for review:",
        '  nba_injury: "Carrington, Carlton", 1 row, 2024-25. Nearest: Bub Carrington (1642267).',
        '  nba_injury: "Tubelis, Azuolas", 1 row, 2024-25. Nobody near it is on the team.',
        "To match a name, add a line with it and the player's ID to database/seeds/ref.player_names.csv, "
        "then run `swish db seed` and `swish parse names`.",
    ]
    # A player a game lists whom nothing gives a name.
    list_in_box_score(paths, game, WIZARDS, 9)
    assert run("names").splitlines()[-1] == (
        "1 player listed for a game with no name in ref.players or in the seed file, so nothing printed can "
        "be matched: 9."
    )
    # The game's files here have no play-by-play, so it is held at the events.
    assert run("status").splitlines()[-4:] == [
        "ref.id_map, the names matched to players:",
        "  nba_injury 9 names matched, 2 waiting for review",
        "  odds_api   17 names matched, 0 waiting for review",
        "1 game is held. `swish parse held` lists each with its reason.",
    ]


def test_the_transactions_command_says_when_the_log_it_has_is_kept(paths: Paths) -> None:
    clock = FakeClock(datetime(2026, 12, 3, 21, 30, tzinfo=UTC))
    log = raw("nba_transactions/player_movement_some_moves")
    saved = save(paths, clock, "player_movement", log, source="nba_transactions", season="2026-27")
    run("transactions")
    # A newer version of the parser reads every copy again, and this one is gone from the disk.
    rows(paths, "UPDATE ops.source_files SET parser_version = 0 WHERE file_id = ? RETURNING file_id", saved)
    [(path,)] = rows(paths, "SELECT path FROM ops.source_files WHERE file_id = ?", saved)
    (paths.data / path).unlink()

    said = run("transactions", code=1).splitlines()

    assert said[0] == (
        "ref.transactions stays as it was. The run had to start again from the first copy, and a copy it "
        "needs can't be read now. The next run tries again."
    )
    assert any(path in line for line in said[1:])
    assert rows(paths, "SELECT count(*) FROM ref.transactions") == [(31,)]


def test_the_games_command_names_a_game_that_met_an_error_and_ends_badly(
    paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    save_game(paths, FakeClock(FETCHED), SPURS_ROCKETS)

    def breaks(*_: object) -> None:
        raise LookupError("a hole in the parser")

    monkeypatch.setattr(game_load, "assemble", breaks)
    said = run("games", code=1).splitlines()

    assert said == [
        "Loaded 0 games, 0 with every player's spells on the floor.",
        "1 game met an error the parser didn't expect, keeps what it had and is tried again by the next run:",
        "  0022500615: LookupError: a hole in the parser",
    ]


def test_the_transactions_and_rosters_commands_load_the_log_and_work_out_the_spells(paths: Paths) -> None:
    assert run("transactions") == "No copy of the transaction log is waiting to be read.\n"
    assert run("rosters").splitlines() == [
        "Read 0 moves of the transaction log, 0 box score lists, 0 roster pulls and 0 names from the "
        "injury reports.",
        "ref.rosters: 0 spells, 0 of them current. 0 written and 0 removed.",
    ]

    def hardship(whole: Any) -> None:
        log = whole["NBA_Player_Movement"]["rows"]
        log[3]["TRANSACTION_DESCRIPTION"] = "Utah Jazz signed guard Cam Thomas to a Hardship Contract."
        log[4]["Transaction_Type"] = "Suspension"

    clock = FakeClock(datetime(2026, 12, 3, 21, 30, tzinfo=UTC))
    log = changed(raw("nba_transactions/player_movement_some_moves"), hardship)
    save(paths, clock, "player_movement", log, source="nba_transactions", season="2026-27")

    assert run("transactions").splitlines() == [
        "Read 1 copy of the log, starting again from the first.",
        "ref.transactions: 31 moves, 31 added and 0 changed. 2 of those added are known from the pull that "
        "showed them, and the rest from the morning after their date.",
        "  The newest copy has 2 rows for picks and cash, which name no player and are left out.",
        "  1 move is of a kind the parser doesn't know, and the rosters builder passes over them: "
        "Suspension (1). Add the kind to swish/parsers/sources/transactions.py.",
        "  1 signing names a contract the parser doesn't know, so they have none: Hardship Contract (1). "
        "Add the wording to swish/parsers/sources/transactions.py.",
    ]

    # Dallas at Miami on 26 October 2026: Miami listed a player the log has on no team.
    game = SavedGame("0022600122", 2026, date(2026, 10, 26), 1610612742, 1610612748, 1000100, 113, 109)
    schedule_game(paths, game, tip_at=datetime(2026, 10, 26, 23, 30, tzinfo=UTC))
    rows(
        paths,
        "INSERT INTO core.player_games (game_id, player_id, team_id, is_starter, status, seconds, source, "
        "source_file_id, parser_version, loaded_at) VALUES (?, 1628389, 1610612748, true, 'played', 2000, "
        "'nba_stats', 0, 1, ?) RETURNING game_id",
        game.game_id,
        NOW,
    )

    assert run("rosters").splitlines() == [
        "Read 31 moves of the transaction log, 1 box score list, 0 roster pulls and 0 names from the "
        "injury reports.",
        "ref.rosters: 24 spells, 16 of them current. 24 written and 0 removed.",
        "  Started: 23 by the transaction log, 1 by a box score list.",
        "  Ended: 5 by the transaction log, 3 by a 10-day contract running out.",
        "  Contracts: 5 standard, 8 two-way, 3 10-day and 8 that no record names.",
        "Each team's list in each regular season game, against the roster known at 10:00 AM Eastern that "
        "day:",
        "  2026-27     1 team-games. The roster lacked a listed player in 1 (100.0%), one who played 10 "
        "minutes or more in 1 (100.0%), and had a player the list lacked in 0 (0.0%).",
        "Why the roster lacked a player who then played 10 minutes or more, each time it did:",
        "  2026-27     1 times: 1 in no record before that day.",
    ]
    assert run("rosters", "--misses", "2026").splitlines()[-2:] == [
        "Each time in 2026-27:",
        "  2026-10-26 MIA no name (1628389): in no record before that day.",
    ]
    assert (
        run("rosters").splitlines()[1]
        == "ref.rosters: 24 spells, 16 of them current. 0 written and 0 removed."
    )
    assert run("status").splitlines()[17:19] == [
        "ref.transactions: 31 moves, 0 of them withdrawn.",
        "ref.rosters: 24 spells, 16 of them current.",
    ]
