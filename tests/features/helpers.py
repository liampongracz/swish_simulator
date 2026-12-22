"""What the feature tests share: a small database with rows put in by hand, and ways to plant a
feature that exists only for one test."""

import json
import math
import tomllib
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any

import duckdb
import pytest

from swish.common import EASTERN, FeatureSettings, FeaturesSettings, Paths
from swish.db import transaction, visit
from swish.features import Context, Game, Value, define, known, queries
from swish.features import registry as registry_module
from swish.features.define import Asked, Build, Definition
from swish.features.queries import KnownView
from swish.features.tables import Given
from swish.parsers.builders import schedule_context
from tests.helpers import REPO_ROOT, seeded_database

LAKERS, NUGGETS, KNICKS, CELTICS = 1610612747, 1610612743, 1610612752, 1610612738
# Three more for the tests of travel, which need arenas north and south of each other.
BULLS, ROCKETS, HEAT = 1610612741, 1610612745, 1610612748
# Each team's own arena, by its ID in ref.venues.
HOME_OF = {LAKERS: 1000069, NUGGETS: 1000046, KNICKS: 30, CELTICS: 17, BULLS: 66, ROCKETS: 215, HEAT: 1000100}

LOADED = datetime(2026, 12, 1, 12, tzinfo=UTC)
# The columns every loaded row ends with: where it came from and when it was written.
_FROM = ("nba_stats", 1, 1, LOADED)


def context_of(game: Game, cutoff: datetime, held: Iterable[Value | Given], *, stage: int = 1) -> Context:
    """A context made by hand, of values and of tables given with ``swish.features.tables.given``."""
    held = tuple(held)
    return Context(
        game,
        cutoff,
        "fs_test",
        stage,
        tuple(one for one in held if isinstance(one, Value)),
        tuple(one for one in held if isinstance(one, Given)),
    )


def eastern(day: date, hour: int, minute: int = 0, second: int = 0) -> datetime:
    """A moment on the Eastern clock."""
    return datetime.combine(day, time(hour, minute, second), tzinfo=EASTERN)


def database(home: Path) -> Paths:
    """A database with every migration applied and every seed file loaded, and no games."""
    return seeded_database(home)


@dataclass
class _Batch:
    """A batch that is open: the connection its rows go through, and whether a game is among them."""

    db: duckdb.DuckDBPyConnection
    games_added: bool = False


# The batch that is open on each database file, by the file's resolved path, as the database's own
# locks are kept in ``swish.db.connection``.
_BATCHES: dict[Path, _Batch] = {}


def _open_batch(paths: Paths) -> _Batch | None:
    """The batch that is open on this database, if one is."""
    return _BATCHES.get(paths.database_file.resolve())


@contextmanager
def batch(paths: Paths) -> Iterator[None]:
    """Put the rows of the block in with one visit to the database, as one transaction.

    On its own each helper below opens the database for its one row, which takes far longer than
    the row does: a fixture with a season of made-up games spends nearly all its time opening and
    closing. Inside the block the helpers write through one open connection, and the rest and
    travel that ``add_game`` gives each team are worked out once, when the block ends, from all
    the games together. The database is then as it would be with no batch.

    The block holds the database open, so it holds only rows put in: a ``visit`` of its own inside
    it, to read or to run a command, is refused. A helper outside this file joins the batch by
    writing through ``writing``.

    A batch inside a batch is part of the outer one, so a helper that puts in a whole game can be
    a batch and be called from a fixture that is one too. The inner one is no transaction of its
    own: there is one transaction, the outer batch's, and nothing is undone where the inner one
    ends. An error that leaves the outer batch undoes every row of it. An error caught inside the
    outer batch undoes nothing: the rows put in before it, the inner batch's among them, are kept
    when the outer one ends. A row the database itself refused ends the transaction, so the
    statements after it are refused too, and all of it is undone.
    """
    if _open_batch(paths) is not None:
        yield
        return
    file = paths.database_file.resolve()
    try:
        with visit(paths) as db, transaction(db):
            opened = _BATCHES[file] = _Batch(db)
            yield
    finally:
        _BATCHES.pop(file, None)
    if opened.games_added:
        schedule_context.build(paths)


@contextmanager
def writing(paths: Paths) -> Iterator[duckdb.DuckDBPyConnection]:
    """The connection a helper puts its rows in through: the open batch's, or with no batch open a
    visit of its own, as one transaction."""
    open_batch = _open_batch(paths)
    if open_batch is not None:
        yield open_batch.db
        return
    with visit(paths) as db, transaction(db):
        yield db


def repo_registry() -> FeaturesSettings:
    """The repository's own registry file."""
    return FeaturesSettings.model_validate(
        tomllib.loads((REPO_ROOT / "config" / "features.toml").read_text(encoding="utf-8"))
    )


def add_game(
    paths: Paths,
    game_id: str,
    day: date,
    away: int,
    home: int,
    *,
    status: str = "final",
    score: tuple[int, int] | None = (100, 110),
    season: int = 2025,
    tip_hour: int = 19,
    possessions: tuple[int, int] | None = None,
    periods: int = 4,
    season_type: str = "regular",
    neutral: bool = False,
) -> None:
    """Put a game on the schedule as the schedule parser would, with a row for each team. ``score`` is
    the away team's points and the home team's, and ``possessions`` the same two teams' possessions,
    which a game has once its events are loaded. Each team's rest and travel are then worked out."""
    tip = eastern(day, tip_hour, 30).astimezone(UTC)
    is_final = score is not None and status == "final"
    away_score, home_score = score if score and is_final else (None, None)
    away_possessions, home_possessions = possessions if possessions and is_final else (None, None)
    load_status = "none" if not is_final else "full" if possessions else "box_only"
    with writing(paths) as db:
        db.execute(
            """
            INSERT INTO core.games (
                game_id, season, season_type, is_cup, game_date, tip_at, home_team_id, away_team_id,
                venue_id, is_neutral_site, status, home_score, away_score, periods, schedule_known_at,
                load_status, source, source_file_id, parser_version, loaded_at
            ) VALUES (?, ?, ?, FALSE, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                game_id, season, season_type, day, tip, home, away, HOME_OF[home], neutral, status,
                home_score, away_score, periods if is_final else None, LOADED, load_status, *_FROM,
            ],
        )  # fmt: skip
        for team, other, is_home, points, counted in (
            (home, away, True, home_score, home_possessions),
            (away, home, False, away_score, away_possessions),
        ):
            db.execute(
                """
                INSERT INTO core.team_games (
                    game_id, team_id, opponent_team_id, is_home, points, possessions,
                    source, source_file_id, parser_version, loaded_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [game_id, team, other, is_home, points, counted, *_FROM],
            )
    open_batch = _open_batch(paths)
    if open_batch is None:
        schedule_context.build(paths)
    else:
        open_batch.games_added = True


def finish_game(
    paths: Paths,
    game_id: str,
    score: tuple[int, int] = (100, 110),
    possessions: tuple[int, int] | None = None,
) -> None:
    """Give a game that is on the schedule its result, as the database holds it once the game has
    been played: the away team's points and the home team's, and the same two teams' possessions
    where its events are loaded. A leak test does this to the game it checks, since a past day's
    database holds that game's result too."""
    away_score, home_score = score
    away_possessions, home_possessions = possessions or (None, None)
    with writing(paths) as db:
        db.execute(
            """
            UPDATE core.games
            SET status = 'final', home_score = ?, away_score = ?, periods = 4, load_status = ?
            WHERE game_id = ?
            """,
            [home_score, away_score, "full" if possessions else "box_only", game_id],
        )
        for is_home, points, counted in (
            (True, home_score, home_possessions),
            (False, away_score, away_possessions),
        ):
            db.execute(
                "UPDATE core.team_games SET points = ?, possessions = ? WHERE game_id = ? AND is_home = ?",
                [points, counted, game_id, is_home],
            )


def add_player_game(
    paths: Paths,
    game_id: str,
    player_id: int,
    team_id: int,
    seconds: int = 1800,
    status: str = "played",
    reason: str | None = None,
    *,
    starter: bool = True,
) -> None:
    """Put one player's line in a game's box score. One who didn't play has a status that says so,
    with the box score's comment as its reason where there was one, and no time or points. One who
    played started, unless ``starter`` says he came off the bench."""
    played = status == "played"
    with writing(paths) as db:
        db.execute(
            """
            INSERT INTO core.player_games (
                game_id, player_id, team_id, is_starter, status, status_reason, seconds, points,
                source, source_file_id, parser_version, loaded_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                game_id, player_id, team_id, played and starter, status, reason, seconds if played else None,
                20 if played else None, *_FROM,
            ],
        )  # fmt: skip


def set_free_throws(paths: Paths, game_id: str, player_id: int, made: int, taken: int) -> None:
    """Give one player's line in a game's box score its free throws made and taken."""
    with writing(paths) as db:
        db.execute(
            "UPDATE core.player_games SET ftm = ?, fta = ? WHERE game_id = ? AND player_id = ?",
            [made, taken, game_id, player_id],
        )


def add_box_line(
    paths: Paths,
    game_id: str,
    player_id: int,
    team_id: int,
    minutes: float,
    *,
    points: int = 0,
    rebounds: int = 0,
    assists: int = 0,
    threes: int = 0,
    steals: int = 0,
    blocks: int = 0,
    turnovers: int | None = 0,
    starter: bool = True,
    field_goals: int | None = None,
    free_throws: int | None = None,
) -> None:
    """Put the line of a player who played in a game's box score, with every count the baseline's
    statistics are made of. His rebounds are all defensive. With no turnovers the box score lacks
    that count, and it says how his points were made only where his field goals, his threes among
    them, and his free throws are given."""
    with writing(paths) as db:
        db.execute(
            """
            INSERT INTO core.player_games (
                game_id, player_id, team_id, is_starter, status, seconds, points, oreb, dreb, ast, fg3m,
                stl, blk, tov, fgm, ftm, source, source_file_id, parser_version, loaded_at
            ) VALUES (?, ?, ?, ?, 'played', ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                game_id, player_id, team_id, starter, round(minutes * 60), points, rebounds, assists,
                threes, steals, blocks, turnovers, field_goals, free_throws, *_FROM,
            ],
        )  # fmt: skip


def add_player_stat(
    paths: Paths, game_id: str, player_id: int, name: str, value: float, group: str = "tracking"
) -> None:
    """Put one number of a player's tracking or hustle box score in the database, such as his
    touches in a game."""
    with writing(paths) as db:
        db.execute(
            """
            INSERT INTO core.player_game_stats (
                game_id, player_id, stat_group, stat_name, value, source, source_file_id,
                parser_version, loaded_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [game_id, player_id, group, name, value, *_FROM],
        )


def add_player(
    paths: Paths,
    player_id: int,
    *,
    pick: int | None = None,
    born: date | None = None,
    draft_year: int | None = None,
    height: int | None = None,
    weight: int | None = None,
    wingspan: float | None = None,
    position: str | None = None,
) -> None:
    """Put one player on file, with the overall pick and year of his draft, his birth date, his
    height and wingspan in inches and weight in pounds, and his listed position. With no pick he is
    undrafted."""
    with writing(paths) as db:
        db.execute(
            """
            INSERT INTO ref.players (
                player_id, full_name, birth_date, height_in, weight_lb, wingspan_in, position, draft_year,
                draft_round, draft_pick, source, source_file_id, parser_version, loaded_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                player_id, f"Player {player_id}", born, height, weight, wingspan, position,
                draft_year if pick is not None else None, None if pick is None else 1 + (pick > 30), pick,
                *_FROM,
            ],
        )  # fmt: skip


def add_player_season(
    paths: Paths,
    player_id: int,
    season: int,
    minutes: float,
    *,
    age: float | None = 21.0,
    points: float = 0,
    rebounds: float = 0,
    assists: float = 0,
    threes: float = 0,
    steals: float = 0,
    blocks: float = 0,
    turnovers: float = 0,
) -> None:
    """Put one player's totals for one regular season on file, as the reference loader would. His
    rebounds are all defensive."""
    totals = {
        "pts": points, "oreb": 0, "dreb": rebounds, "ast": assists, "fg3m": threes, "stl": steals,
        "blk": blocks, "tov": turnovers,
    }  # fmt: skip
    with writing(paths) as db:
        db.execute(
            """
            INSERT INTO ref.player_seasons (
                player_id, season, age, games, minutes, totals, source, source_file_id, parser_version,
                loaded_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [player_id, season, age, max(1, round(minutes / 24)), minutes, json.dumps(totals), *_FROM],
        )


def add_stint(
    paths: Paths,
    game_id: str,
    seq: int,
    home_five: Sequence[int],
    away_five: Sequence[int],
    home: tuple[int, int] = (100, 110),
    away: tuple[int, int] = (100, 110),
    *,
    start_seconds: float = 0.0,
    start_margin: int = 0,
) -> None:
    """Put one stint of a game in the database, as the stint builder would. ``home`` and ``away`` are
    each team's possessions in it and the points of those possessions."""
    home_five, away_five = sorted(home_five), sorted(away_five)
    with writing(paths) as db:
        db.execute(
            """
            INSERT INTO core.stints (
                stint_id, game_id, seq, start_seconds, end_seconds, home_player_ids, away_player_ids,
                home_lineup_key, away_lineup_key, home_possessions, away_possessions, home_points,
                away_points, start_margin, source, source_file_id, parser_version, loaded_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                f"{game_id}-{seq:03d}", game_id, seq, start_seconds, start_seconds + 60.0, home_five,
                away_five, "-".join(map(str, home_five)), "-".join(map(str, away_five)), home[0], away[0],
                home[1], away[1], start_margin, *_FROM,
            ],
        )  # fmt: skip


def add_chance(
    paths: Paths,
    game_id: str,
    seq: int,
    offense_team_id: int,
    defense_team_id: int,
    player_id: int | None,
    end_type: str = "missed_fg",
    *,
    stint: int = 1,
    zone: str | None = None,
    turnover_type: str | None = None,
    is_shooting_foul: bool = False,
    is_heave: bool = False,
    start_type: str = "made_shot",
    start_seconds: float = 0.0,
    seconds: float = 15.0,
    start_margin: int = 0,
    shot_value: int | None = None,
    fta: int = 0,
    ftm: int = 0,
    assist: int | None = None,
    block: int | None = None,
    rebound: str | None = None,
    rebounder: int | None = None,
    place: int = 1,
    steal: int | None = None,
    fouler: int | None = None,
    period: int = 1,
    in_bonus: bool = False,
    other_fouls: Sequence[int] = (),
) -> None:
    """Put one possession of one chance in the database, as the possession builder would: who ended
    it and how. ``stint`` is the ``seq`` of the stint on the floor, which ``add_stint`` puts there. A
    shot is worth three from a zone whose name ends in three, and two from any other, unless
    ``shot_value`` says what it was worth, as it must for a fouled three that missed and has no
    zone. ``fta`` and ``ftm`` are the free throws taken and made. ``assist`` and ``block`` are who assisted
    a make and who blocked a miss, ``rebound`` the type of rebound that followed and ``rebounder``
    who got it, where a player did. ``place`` is the chance's place in its possession, which is past
    1 for a chance after an offensive rebound. ``steal`` is who stole the ball of a turnover, and
    ``fouler`` the defender charged with a shooting foul. ``period`` is the possession's period,
    ``in_bonus`` whether the defense was in the penalty as it began, and ``other_fouls`` the action
    numbers of the fouls not on a shot during the chance, as ``add_foul`` numbers them."""
    is_shot = end_type in ("made_fg", "missed_fg")
    is_three = shot_value == 3 if shot_value is not None else zone is not None and zone.endswith("three")
    shot_value = (3 if is_three else 2) if is_shot or is_shooting_foul else None
    possession = f"{game_id}-{seq:03d}"
    with writing(paths) as db:
        db.execute(
            """
            INSERT INTO core.possessions (
                possession_id, game_id, stint_id, period, start_seconds, end_seconds, offense_team_id,
                defense_team_id, start_type, end_type, points, fga, fg3a, fta, oreb, tov, start_margin,
                is_defense_in_bonus, source, source_file_id, parser_version, loaded_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, 0, 0, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                possession, game_id, f"{game_id}-{stint:03d}", period, start_seconds,
                start_seconds + seconds, offense_team_id, defense_team_id, start_type, end_type,
                int(is_shot), int(is_shot and is_three), int(end_type == "turnover"), start_margin,
                in_bonus, *_FROM,
            ],
        )  # fmt: skip
        db.execute(
            """
            INSERT INTO core.chances (
                chance_id, possession_id, game_id, stint_id, seq, start_seconds, end_seconds, start_type,
                end_type, player_id, zone, shot_value, is_made, is_shooting_foul, turnover_type,
                other_foul_actions, fta, ftm, is_sub_during_fts, is_heave, assist_player_id,
                block_player_id, rebound_type, rebound_player_id, steal_player_id, foul_player_id,
                source, source_file_id, parser_version, loaded_at
            ) VALUES (
                ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, FALSE, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                ?, ?
            )
            """,
            [
                f"{possession}-{place}", possession, game_id, f"{game_id}-{stint:03d}", place, start_seconds,
                start_seconds + seconds, start_type, end_type, player_id, zone, shot_value,
                (end_type == "made_fg") if is_shot else None, is_shooting_foul, turnover_type,
                list(other_fouls), fta, ftm,
                is_heave, assist, block, rebound, rebounder, steal, fouler, *_FROM,
            ],
        )  # fmt: skip


def add_foul(
    paths: Paths,
    game_id: str,
    number: int,
    team_id: int,
    player_id: int | None,
    elapsed_seconds: float,
    *,
    kind: str = "personal",
    drawn: int | None = None,
    possession: int | None = None,
    stint: int | None = None,
    period: int | None = None,
) -> None:
    """Put one foul of a game in the database, as the event parser would: the action's number in
    the game, who was charged and for which team, how long after the tip, and the kind of foul.
    The period is the quarter that second is in, the last second of a quarter belonging to it.
    ``drawn`` is who drew it. ``possession`` is the ``seq`` of the possession it was called in, as
    ``add_chance`` numbers them, and ``stint`` the ``seq`` of the stint on the floor. ``period``
    says which period it was in where that isn't the quarter its second is in, as in overtime."""
    if period is None:
        period = min(max(math.ceil(elapsed_seconds / 720.0), 1), 4)
    period_ends = 720.0 * period if period <= 4 else 2880.0 + 300.0 * (period - 4)
    with writing(paths) as db:
        db.execute(
            """
            INSERT INTO core.events (
                game_id, action_number, order_number, period, clock_seconds, elapsed_seconds, team_id,
                action_type, sub_type, qualifiers, player_id, foul_drawn_player_id, home_score,
                away_score, possession_id, stint_id, source, source_file_id, parser_version, loaded_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'foul', ?, [], ?, ?, 0, 0, ?, ?, ?, ?, ?, ?)
            """,
            [
                game_id, number, number * 10, period, period_ends - elapsed_seconds, elapsed_seconds,
                team_id, kind, player_id, drawn,
                None if possession is None else f"{game_id}-{possession:03d}",
                None if stint is None else f"{game_id}-{stint:03d}", *_FROM,
            ],
        )  # fmt: skip


def add_matchup(
    paths: Paths,
    game_id: str,
    off_player_id: int,
    def_player_id: int,
    possessions: float,
    *,
    seconds: float | None = None,
) -> None:
    """Put one row of a game's matchup box score in the database: how many possessions, and how
    many seconds, one defender guarded one player on offense. With no seconds given, a possession
    is counted as 12 of them."""
    with writing(paths) as db:
        db.execute(
            """
            INSERT INTO core.player_matchups (
                game_id, off_player_id, def_player_id, matchup_seconds, partial_possessions, points,
                fgm, fga, fg3m, fg3a, ast, tov, extra, source, source_file_id, parser_version, loaded_at
            ) VALUES (?, ?, ?, ?, ?, 0, 0, 0, 0, 0, 0, 0, '{}', ?, ?, ?, ?)
            """,
            [
                game_id, off_player_id, def_player_id, 12.0 * possessions if seconds is None else seconds,
                possessions, *_FROM,
            ],
        )  # fmt: skip


def add_injury_row(
    paths: Paths,
    report_at: datetime,
    game_id: str,
    team_id: int,
    name: str,
    status: str = "out",
    *,
    player_id: int | None = None,
    reason_category: str | None = "injury",
) -> None:
    """Put one row of one injury report in the database. A row has a player's ID once his name has
    been matched, and the row of a team that hasn't filed is ``status="not_submitted"``."""
    with writing(paths) as db:
        db.execute(
            """
            INSERT INTO pregame.injury_reports (
                report_at, game_id, team_id, player_id, player_name_raw, status, reason, reason_category,
                source, source_file_id, parser_version, loaded_at
            ) VALUES (?, ?, ?, ?, ?, ?, 'Injury/Illness - Left Knee; Soreness', ?, ?, ?, ?, ?)
            """,
            [report_at, game_id, team_id, player_id, name, status, reason_category, *_FROM],
        )


def add_roster_spell(
    paths: Paths,
    player_id: int,
    team_id: int,
    known_at: datetime,
    end_known_at: datetime | None = None,
    contract_type: str | None = "standard",
) -> None:
    """Put one spell of one player on one team in the database, as the rosters builder would. Its
    dates are the Eastern days of the two times."""
    start = known_at.astimezone(EASTERN).date()
    end = end_known_at.astimezone(EASTERN).date() if end_known_at is not None else None
    with writing(paths) as db:
        db.execute(
            """
            INSERT INTO ref.rosters (
                player_id, team_id, start_date, end_date, joined_date, contract_type, known_at, known_from,
                end_known_at, end_known_from, loaded_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'transaction_log', ?, ?, ?)
            """,
            [
                player_id,
                team_id,
                start,
                end,
                start,
                contract_type,
                known_at,
                end_known_at,
                "transaction_log" if end_known_at is not None else None,
                LOADED,
            ],
        )


def add_lineup_row(
    paths: Paths,
    known_at: datetime,
    game_id: str,
    team_id: int,
    player_id: int,
    lineup_type: str = "expected",
    *,
    starter: bool | None = True,
    active: bool | None = None,
) -> None:
    """Put one player of one version of a team's posted lineup in the database: one of its five,
    unless ``starter`` says otherwise, with what its active list says of him where it has one."""
    with writing(paths) as db:
        db.execute(
            """
            INSERT INTO pregame.lineups (
                game_id, team_id, player_id, lineup_type, is_starter, is_active, known_at, is_backfill,
                source, source_file_id, parser_version, loaded_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, FALSE, ?, ?, ?, ?)
            """,
            [game_id, team_id, player_id, lineup_type, starter, active, known_at, *_FROM],
        )


def add_referee(
    paths: Paths,
    known_at: datetime,
    game_id: str,
    official_id: int | None,
    role: str | None = "referee",
    *,
    name: str | None = None,
    backfill: bool = False,
) -> None:
    """Put one official of one version of a game's crew in the database, as the referee page had
    him. One the page named before his first game has no ID, and a crew copied from the box score
    is ``backfill`` and has no roles."""
    with writing(paths) as db:
        db.execute(
            """
            INSERT INTO pregame.referee_assignments (
                game_id, official_id, official_name_raw, jersey_num, role, known_at, is_backfill,
                source, source_file_id, parser_version, loaded_at
            ) VALUES (?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?)
            """,
            [game_id, official_id, name or f"Official {official_id}", role, known_at, backfill, *_FROM],
        )


def add_override(
    paths: Paths,
    entered_at: datetime,
    player_id: int | None,
    value: float | None,
    *,
    game_id: str | None = None,
    team_id: int | None = None,
    text: str | None = None,
    expires_at: datetime | None = None,
    withdrawn_at: datetime | None = None,
    kind: str = "availability",
    draft: bool = False,
) -> int:
    """Save one manual override as the UI's form would, and give its ID. With no expiry it lasts a
    day from when it was entered. One for a whole team has no player."""
    with writing(paths) as db:
        [(override_id,)] = db.execute(
            "SELECT coalesce(max(override_id), 0) + 1 FROM model.overrides"
        ).fetchall()
        db.execute(
            """
            INSERT INTO model.overrides (
                override_id, game_id, team_id, player_id, override_type, value, value_text, reason,
                entered_at, expires_at, is_active, withdrawn_at, source, is_draft
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'A beat writer said so.', ?, ?, ?, ?, 'news_report', ?)
            """,
            [
                override_id, game_id, team_id, player_id, kind, value, text, entered_at,
                expires_at or entered_at + timedelta(days=1), withdrawn_at is None, withdrawn_at, draft,
            ],
        )  # fmt: skip
    return int(override_id)


def add_odds_snapshot(paths: Paths, snapshot_id: int, game_id: str, at: datetime) -> None:
    """Put one pull of one game's odds in the database, with one price in it."""
    with writing(paths) as db:
        db.execute(
            """
            INSERT INTO market.odds_snapshots (
                snapshot_id, game_id, market_set, event_id, requested_at, snapshot_at, slot_at, starts_at,
                snapshot_label, is_late_close, is_historical, prices,
                source, source_file_id, parser_version, loaded_at
            ) VALUES (?, ?, 'game', 'event', ?, ?, ?, ?, 'afternoon', FALSE, FALSE, 1, ?, ?, ?, ?)
            """,
            [snapshot_id, game_id, at, at, at, at, *_FROM],
        )
        db.execute(
            """
            INSERT INTO market.odds (snapshot_id, book_key, market_key, outcome, line, price_decimal,
                price_american)
            VALUES (?, 'pinnacle', 'spreads', 'home', -4.5, 1.91, -110)
            """,
            [snapshot_id],
        )


def entry(**change: Any) -> FeatureSettings:
    """A registry entry for a feature that exists only in a test."""
    fields: dict[str, Any] = {
        "name": "A test's feature",
        "stage": 1,
        "definition": "Whatever the test says.",
        "purpose": "To test the frame.",
        "sources": ["known_schedule"],
        "window": "Current",
        "models": ["baseline"],
    }
    return FeatureSettings(**(fields | change))


def registry_with(features: dict[str, FeatureSettings], *, keep: bool = True) -> FeaturesSettings:
    """The repository's registry with a test's entries added, or only the test's."""
    kept = dict(repo_registry().features) if keep else {}
    return FeaturesSettings(description="A test's registry.", features=kept | features)


def plant(
    monkeypatch: pytest.MonkeyPatch,
    feature_id: str,
    build: Build,
    *,
    needs: tuple[str, ...] = (),
    tuned: tuple[str, ...] = (),
) -> None:
    """Give a feature code for the length of one test, as ``@feature`` would."""
    monkeypatch.setitem(define._DEFINED, feature_id, Definition(feature_id, build, needs, tuned))


def plant_view(monkeypatch: pytest.MonkeyPatch, name: str, select: str) -> None:
    """Give the reader one more view for the length of one test, made by a SELECT statement."""
    view = KnownView(name, "A test's view.", f"CREATE OR REPLACE TEMP VIEW {name} AS {select}")
    monkeypatch.setattr(queries, "KNOWN_VIEWS", (*queries.KNOWN_VIEWS, view))
    monkeypatch.setattr(known, "VIEWS", known.VIEWS | {name})
    # The registry holds a feature's sources against the name it imported.
    monkeypatch.setattr(registry_module, "VIEWS", known.VIEWS | {name})


def one_value(number: float = 1.0) -> Build:
    """The code of a feature that gives one value about the game and reads nothing."""

    def build(asked: Asked) -> Iterable[Value]:
        return [asked.value("number", number)]

    return build
