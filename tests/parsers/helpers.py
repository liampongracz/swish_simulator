"""What the parser tests share: the saved real files, a database with the seed tables loaded, and a
way to put a file into the archive as a collector would."""

import csv
import gzip
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest

from swish.archive import Archive, Pull, Reply, Saved, load_pending
from swish.common import Paths
from swish.db import visit
from swish.parsers import seeds
from swish.parsers.names import TeamNames
from swish.parsers.seeds import Venues
from swish.parsers.sources.odds import KIND_OF_RULE, Catalog
from tests.helpers import REPO_ROOT, FakeClock, seeded_database

RAW = REPO_ROOT / "tests" / "fixtures" / "raw"

# The time written on the rows a test loads.
NOW = datetime(2026, 11, 19, 11, 30, tzinfo=UTC)

SCHEDULE_2026 = "nba_live/scheduleleaguev2_2026-27_ten_days"
SCHEDULE_2023 = "nba_stats/scheduleleaguev2_2023-24_twelve_days"


# The saved injury reports, one from each layout, by the name of the file. Each has its rows beside it,
# checked by eye against the PDF.
REPORT_2022 = "injury_report_2022-04-17_12PM"
REPORT_2024 = "injury_report_2024-05-10_05PM"
REPORT_2026 = "injury_report_2026-05-07_0600PM"
# The report of 5:30 PM Eastern on 20 January 2026, the day San Antonio played at Houston. It lists 14
# games of that day and the next, and has no file of rows beside it.
REPORT_SPURS = "injury_report_2026-01-20_0530PM"


# The referee page of 2 December 2026: as it was before the crews were posted, and with its 11 crews.
REFEREE_PAGE_EMPTY = "nba_officials/referee_assignments_20261202_before_posting"
REFEREE_PAGE = "nba_officials/referee_assignments_20261202"


# Five copies of the lineups file of 24 November 2026, a day of three games, by the time each was
# fetched: the expected fives, the first game's active lists, its confirmed fives, a copy from after
# its tip and one from late in the evening.
LINEUPS_DAY = date(2026, 11, 24)
LINEUPS_MORNING = "20261124T140003Z"
LINEUPS_ACTIVE_LIST = "20261124T230501Z"
LINEUPS_CONFIRMED = "20261124T233602Z"
LINEUPS_FIRST_TIP = "20261125T003703Z"
LINEUPS_LATE = "20261125T024303Z"
LINEUPS_COPIES = (LINEUPS_MORNING, LINEUPS_ACTIVE_LIST, LINEUPS_CONFIRMED, LINEUPS_FIRST_TIP, LINEUPS_LATE)
# The lineups file of 17 November 2026, read that evening: five games, every lineup confirmed.
LINEUPS_EVENING = "20261117"


# Saved responses from The Odds API. Game lines: the live response of 11:20 PM Eastern on 17 November
# 2026, with two games being played and ten of the next day's, and a bought one of 13 December 2023.
ODDS_API = "odds_api"
LINES_EVENING = "odds_api/odds_20261117"
LINES_EVENING_AT = datetime(2026, 11, 18, 4, 20, tzinfo=UTC)
LINES_2023 = "odds_api/historical_odds_20231213"
# Three bought game-line snapshots of 20 January 2026, made for 8:30, 8:34 and 8:37 PM Eastern. San
# Antonio at Houston was listed for 8:00 PM and tipped at 8:35:08. The books had its start at 8:35,
# then 8:38, then 8:35 again, so the third snapshot has it in play.
LINES_0130 = "odds_api/historical_odds_20260121T0130"
LINES_0134 = "odds_api/historical_odds_20260121T0134"
LINES_0137 = "odds_api/historical_odds_20260121T0137"
# The props of that game bought for 15 minutes before its listed tip, and its first-basket props
# bought for its close, by when it had started. The first-basket props of Phoenix at Philadelphia,
# the same evening, bought for a minute before its start.
PROPS_PRE_TIP = "odds_api/historical_event_odds_SAS-at-HOU_pre_tip"
PROPS_IN_PLAY = "odds_api/historical_event_odds_SAS-at-HOU_closing_first"
PROPS_FIRST = "odds_api/historical_event_odds_PHX-at-PHI_closing_first"
# The live props of Memphis at Detroit, pulled at 5:15 PM Eastern on 2 December 2026.
PROPS_LIVE = "odds_api/event_odds_MEM-at-DET_afternoon"
PROPS_LIVE_AT = datetime(2026, 12, 2, 22, 15, 4, tzinfo=UTC)


def odds_catalog() -> Catalog:
    """The books and markets of the seed files, as the odds loader reads them from the database."""
    seeds_folder = REPO_ROOT / "database" / "seeds"
    with (
        (seeds_folder / "market.books.csv").open() as books,
        (seeds_folder / "market.markets.csv").open() as markets,
    ):
        return Catalog(
            frozenset(row["book_key"] for row in csv.DictReader(books)),
            {
                row["market_key"]: (KIND_OF_RULE[row["settle_rule"]], row["scope"] == "player")
                for row in csv.DictReader(markets)
            },
        )


def lineups_copy(stamp: str) -> bytes:
    """One saved copy of the lineups file."""
    return raw(f"nba_lineups/daily_lineups_{stamp}")


def fetched_at(stamp: str) -> datetime:
    """When a copy named by its fetch time was fetched."""
    return datetime.strptime(stamp, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)


def referee_page(name: str = REFEREE_PAGE) -> bytes:
    """One saved copy of the referee assignments page."""
    return gzip.decompress((RAW / f"{name}.html.gz").read_bytes())


def injury_report(name: str) -> bytes:
    """One saved injury report, as the NBA served it."""
    return (RAW / "nba_injury" / f"{name}.pdf").read_bytes()


def injury_rows(name: str) -> list[tuple[str, ...]]:
    """The rows of a saved injury report as a person reads them off the PDF: game date, game time,
    matchup, team, player, status and reason."""
    lines = (RAW / "nba_injury" / f"{name}.rows.txt").read_text().splitlines()
    return [tuple(line.split("|")) for line in lines]


def raw(name: str) -> bytes:
    """One saved real file, such as nba_stats/playerindex_some_players."""
    return gzip.decompress((RAW / f"{name}.json.gz").read_bytes())


def changed(content: bytes, change: Callable[[Any], None]) -> bytes:
    """A saved file with something altered."""
    whole = json.loads(content)
    change(whole)
    return json.dumps(whole).encode()


def database(home: Path) -> Paths:
    """A database with every migration applied and every seed file loaded."""
    return seeded_database(home)


def team_names(paths: Paths) -> TeamNames:
    with visit(paths) as db:
        return seeds.team_names(db)


def venues(paths: Paths) -> Venues:
    with visit(paths) as db:
        return seeds.venues(db)


def save(
    paths: Paths,
    clock: FakeClock,
    endpoint: str,
    content: bytes,
    *,
    source: str = "nba_stats",
    season: str | None = None,
    label: str | None = None,
    params: dict[str, Any] | None = None,
    rejected: str | None = None,
    game_id: str | None = None,
    game_date: date | None = None,
    extension: str = "json",
    is_backfill: bool = False,
    slot_at: datetime | None = None,
    headers: dict[str, str] | None = None,
) -> int:
    """Save a file in the archive at the clock's time, with its row in the manifest. Returns its file ID."""
    pull = Pull(
        source=source,
        endpoint=endpoint,
        params=params or {},
        season=season,
        label=label,
        game_id=game_id,
        game_date=game_date,
        is_backfill=is_backfill,
        slot_at=slot_at,
    )
    reply = Reply(content=content, extension=extension, headers=headers or {})
    kept = Archive(paths, clock).save(pull, reply, rejected=rejected)
    assert isinstance(kept, Saved)
    load_pending(paths)
    return kept.companion.file_id


@dataclass(frozen=True)
class SavedGame:
    """A real game the fixtures have files of, as the schedule has it."""

    game_id: str
    season: int
    day: date
    away: int
    home: int
    venue_id: int
    away_score: int
    home_score: int

    @property
    def season_name(self) -> str:
        return f"{self.season}-{(self.season + 1) % 100:02d}"


CELTICS, KNICKS, SPURS, ROCKETS, WIZARDS, WOLVES = (
    1610612738,
    1610612752,
    1610612759,
    1610612745,
    1610612764,
    1610612750,
)
WARRIORS, HORNETS, SUNS, THUNDER, MAVERICKS, HEAT = (
    1610612744,
    1610612766,
    1610612756,
    1610612760,
    1610612742,
    1610612748,
)
BUCKS, NUGGETS = 1610612749, 1610612743
# San Antonio at Houston: the fixtures have all seven of its stats.nba.com files.
SPURS_ROCKETS = SavedGame("0022500615", 2025, date(2026, 1, 20), SPURS, ROCKETS, 215, 106, 111)
# Boston at New York, in two overtimes: all six box score and rotation files.
CELTICS_KNICKS = SavedGame("0022100005", 2021, date(2021, 10, 20), CELTICS, KNICKS, 30, 134, 138)
# Washington at Minnesota, whose summary the NBA never filled in: the traditional and live box scores.
WIZARDS_WOLVES = SavedGame("0022500259", 2025, date(2025, 11, 19), WIZARDS, WOLVES, 61, 109, 120)
# Golden State at Charlotte, whose rotation doesn't fit the game: the traditional box score and it.
WARRIORS_HORNETS = SavedGame("0022100194", 2021, date(2021, 11, 14), WARRIORS, HORNETS, 9, 102, 106)
# Phoenix at Oklahoma City, whose rotation credits Phoenix three points too many: the same two files.
SUNS_THUNDER = SavedGame("0022100893", 2021, date(2022, 2, 24), SUNS, THUNDER, 1000052, 124, 104)
# Dallas at Miami, whose box score lists the inactive players too: the traditional box score.
MAVERICKS_HEAT = SavedGame("0022600122", 2026, date(2026, 10, 26), MAVERICKS, HEAT, 1000100, 113, 109)
# Boston at Milwaukee and Denver at Minnesota, whose box scores the NBA changed after the game: the
# traditional box score and the two play-by-plays.
CELTICS_BUCKS = SavedGame("0022101198", 2021, date(2022, 4, 7), CELTICS, BUCKS, 642, 121, 127)
NUGGETS_WOLVES = SavedGame("0022100087", 2021, date(2021, 10, 30), NUGGETS, WOLVES, 61, 93, 91)

LIVE = "nba_live"
PLAY_BY_PLAY = "playbyplay"
SECOND_PLAY_BY_PLAY = "playbyplayv3"

GAME_ENDPOINTS = (
    "boxscoretraditionalv3",
    "boxscoreplayertrackv3",
    "boxscorehustlev2",
    "boxscorematchupsv3",
    "boxscoresummaryv3",
    "gamerotation",
)


def game_file(game: SavedGame, endpoint: str, source: str = "nba_stats") -> bytes:
    """One saved file of a game."""
    return raw(f"{source}/{endpoint}_{game.game_id}")


def schedule_game(paths: Paths, game: SavedGame, **change: Any) -> None:
    """Put a game into core.games and core.team_games, as the schedule parser would."""
    row: dict[str, Any] = {
        "game_id": game.game_id,
        "season": game.season,
        "season_type": "regular",
        "is_cup": False,
        "game_date": game.day,
        "home_team_id": game.home,
        "away_team_id": game.away,
        "venue_id": game.venue_id,
        "is_neutral_site": False,
        "status": "final",
        "home_score": game.home_score,
        "away_score": game.away_score,
        "schedule_known_at": NOW,
        "source": "nba_live",
        "source_file_id": 0,
        "parser_version": 1,
        "loaded_at": NOW,
    } | change
    marks = ", ".join("?" * len(row))
    with visit(paths) as db:
        db.execute(f"INSERT INTO core.games ({', '.join(row)}) VALUES ({marks})", list(row.values()))
        for team, other, is_home in ((game.home, game.away, True), (game.away, game.home, False)):
            db.execute(
                "INSERT INTO core.team_games (game_id, team_id, opponent_team_id, is_home, source, "
                "source_file_id, parser_version, loaded_at) VALUES (?, ?, ?, ?, 'nba_live', 0, 1, ?)",
                [game.game_id, team, other, is_home, NOW],
            )


def save_game_file(
    paths: Paths,
    clock: FakeClock,
    game: SavedGame,
    endpoint: str,
    content: bytes | None = None,
    *,
    source: str = "nba_stats",
    rejected: str | None = None,
) -> int:
    """Save one file of a game as the games collector files it. Returns its file ID."""
    return save(
        paths,
        clock,
        endpoint,
        game_file(game, endpoint, source) if content is None else content,
        source=source,
        season=game.season_name,
        label=f"{game.game_id}",
        params={"GameID": game.game_id},
        rejected=rejected,
        game_id=game.game_id,
        game_date=game.day,
    )


def save_game(
    paths: Paths, clock: FakeClock, game: SavedGame, endpoints: tuple[str, ...] = GAME_ENDPOINTS
) -> dict[str, int]:
    """Save a game's files, a second apart, and put the game on the schedule. Returns each file's ID."""
    schedule_game(paths, game)
    saved = {}
    for endpoint in endpoints:
        clock.advance(1)
        saved[endpoint] = save_game_file(paths, clock, game, endpoint)
    return saved


def game_players(game: SavedGame) -> dict[int, str]:
    """Everyone a game's saved box score and summary name, the inactive players too, by NBA ID."""
    box = json.loads(game_file(game, "boxscoretraditionalv3"))["boxScoreTraditional"]
    summary = json.loads(game_file(game, "boxscoresummaryv3"))["boxScoreSummary"]
    found = {}
    for side in ("awayTeam", "homeTeam"):
        for player in [*box[side]["players"], *summary[side]["inactives"]]:
            found[int(player["personId"])] = f"{player['firstName']} {player['familyName']}"
    return found


def list_players(paths: Paths, players: dict[int, str]) -> None:
    """Put players into ref.players by name, as the reference parser would from the player index."""
    with visit(paths) as db:
        for player_id, name in players.items():
            db.execute(
                "INSERT INTO ref.players (player_id, full_name, source, source_file_id, parser_version, "
                "loaded_at) VALUES (?, ?, 'nba_stats', 0, 1, ?)",
                [player_id, name, NOW],
            )


def list_in_box_score(paths: Paths, game: SavedGame, team_id: int, player_id: int) -> None:
    """Put a player into a team's box score for a game, as the games parser would."""
    with visit(paths) as db:
        db.execute(
            "INSERT INTO core.player_games (game_id, player_id, team_id, is_starter, status, source, "
            "source_file_id, parser_version, loaded_at) "
            "VALUES (?, ?, ?, false, 'played', 'nba_stats', 0, 1, ?)",
            [game.game_id, player_id, team_id, NOW],
        )


def list_in_lineup(paths: Paths, game: SavedGame, team_id: int, player_id: int) -> None:
    """Put a player into a team's lineup for a game, as the lineups parser would from an active list."""
    with visit(paths) as db:
        db.execute(
            "INSERT INTO pregame.lineups (game_id, team_id, player_id, lineup_type, is_active, known_at, "
            "is_backfill, source, source_file_id, parser_version, loaded_at) "
            "VALUES (?, ?, ?, 'expected', true, ?, false, 'nba_lineups', 0, 1, ?)",
            [game.game_id, team_id, player_id, NOW, NOW],
        )


def log_move(
    paths: Paths, team_id: int, player_id: int, day: date, kind: str = "signing", *, withdrawn: bool = False
) -> None:
    """Put a move to a team into ref.transactions, as the transaction log's parser would."""
    with visit(paths) as db:
        db.execute(
            "INSERT INTO ref.transactions (log_group, team_id, player_id, move_date, kind, description, "
            "known_at, is_backfill, withdrawn_at, source, source_file_id, parser_version, loaded_at) "
            "VALUES (?, ?, ?, ?, ?, '', ?, false, ?, 'nba_stats', 0, 1, ?)",
            [f"{kind} {day}", team_id, player_id, day, kind, NOW, NOW if withdrawn else None, NOW],
        )


def pull_roster(paths: Paths, team_id: int, player_id: int, known_at: datetime) -> None:
    """Put a player into a team's roster as it was fetched live, as the reference parser would."""
    with visit(paths) as db:
        db.execute(
            "INSERT INTO ref.roster_pulls (team_id, known_at, player_id, source, source_file_id, "
            "parser_version, loaded_at) VALUES (?, ?, ?, 'nba_stats', 0, 1, ?)",
            [team_id, known_at, player_id, NOW],
        )


def list_gap(paths: Paths, game: SavedGame, endpoint: str, kind: str, source: str = "nba_stats") -> None:
    """Add a file to the list of known gaps, in the database's copy of it."""
    with visit(paths) as db:
        db.execute(
            "INSERT INTO ops.source_gaps VALUES (?, ?, ?, ?, 'A at B', ?, 'A reason.', ?)",
            [source, endpoint, game.game_id, game.day, kind, game.day],
        )


def rows(paths: Paths, sql: str, *values: Any) -> list[tuple[Any, ...]]:
    with visit(paths) as db:
        return db.execute(sql, list(values)).fetchall()


def statuses(paths: Paths) -> dict[int, tuple[Any, ...]]:
    """Each archive file's parse status, parser, version and note."""
    found = rows(
        paths, "SELECT file_id, parse_status, parser, parser_version, parse_error FROM ops.source_files"
    )
    return {file_id: tuple(rest) for file_id, *rest in found}


def _toml(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, dict):
        return "{ " + ", ".join(f"{key} = {_toml(one)}" for key, one in value.items()) + " }"
    if isinstance(value, list):
        return "[" + ", ".join(_toml(one) for one in value) + "]"
    return json.dumps(value, ensure_ascii=False)


def correction(game: SavedGame | str, kind: str, why: str = "A reason.", **said: Any) -> str:
    """One line of a corrections file, as a person writes it."""
    game_id = game.game_id if isinstance(game, SavedGame) else game
    written = {"game": game_id, "kind": kind, **said, "why": why}
    return "[[correction]]\n" + "".join(f"{key} = {_toml(value)}\n" for key, value in written.items())


def write_corrections(monkeypatch: pytest.MonkeyPatch, home: Path, *lines: str) -> Path:
    """Give every checkout a corrections file with these lines in place of the project's own."""
    file = home / "corrections.toml"
    file.write_text("\n".join(lines), encoding="utf-8")
    monkeypatch.setattr(Paths, "corrections_file", property(lambda _: file))
    return file
