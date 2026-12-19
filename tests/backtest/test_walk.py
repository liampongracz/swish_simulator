"""Walking forward: a week of made-up games projected date by date and checked by hand."""

from collections.abc import Iterator, Sequence
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from swish.backtest import (
    BacktestError,
    Projection,
    absolute_error,
    compare_by_date,
    mean,
    references,
    signed_error,
    walk,
    walk_each,
)
from swish.backtest.references import last_five, league_average, season_average
from swish.backtest.walk import (
    AFTERNOON,
    MARGIN,
    MINUTES,
    MORNING,
    PLAYER_TARGETS,
    POINTS,
    PRE_TIP,
    TOTAL,
    cutoff_of,
)
from swish.common import Paths
from swish.db import visit
from swish.features import Game
from swish.features.known import Known
from tests.features import helpers
from tests.features.helpers import (
    CELTICS,
    KNICKS,
    LAKERS,
    NUGGETS,
    add_roster_spell,
    batch,
    database,
    eastern,
    writing,
)

ANT, BEN, CAL = 301, 302, 303
MONDAY = date(2025, 1, 13)
WEDNESDAY, FRIDAY, SUNDAY = date(2025, 1, 15), date(2025, 1, 17), date(2025, 1, 19)
FIRST_GAME, SECOND_GAME, THIRD_GAME = "0022500501", "0022500503", "0022500504"
LAST_GAME = "0022500505"
NEW_YEAR = eastern(date(2025, 1, 1), 9)


def add_game(paths: Paths, game_id: str, day: date, away: int, home: int, **change: Any) -> None:
    """Put a finished game of 2024-25 on the schedule, a season the backtest may tune on."""
    helpers.add_game(paths, game_id, day, away, home, **({"season": 2024} | change))


def add_line(paths: Paths, game_id: str, player_id: int, team_id: int, minutes: int, points: int) -> None:
    """Put one player's line in a game's box score: his minutes and points, and a count of every
    other kind that is a tenth of his points."""
    other = points // 10
    with writing(paths) as db:
        db.execute(
            """
            INSERT INTO core.player_games (
                game_id, player_id, team_id, is_starter, status, seconds, points, oreb, dreb, ast, fg3m,
                stl, blk, tov, source, source_file_id, parser_version, loaded_at
            ) VALUES (?, ?, ?, TRUE, 'played', ?, ?, ?, ?, ?, ?, ?, ?, ?, 'nba_stats', 1, 1, ?)
            """,
            [game_id, player_id, team_id, minutes * 60, points, other, other, *[other] * 5, NEW_YEAR],
        )


@pytest.fixture
def paths(home: Path) -> Paths:
    """A week of the 2024-25 season. Ant plays for the Lakers and Ben for Denver, and both have been
    on their rosters since New Year. Scores are the away team's, then the home team's.

    Monday      Lakers 100 at Denver 110.  Ant 30 minutes and 20 points, Ben 36 and 30.
    Tuesday     Knicks 90 at Boston 95.
    Wednesday   Lakers 105 at Knicks 99.   Ant 34 and 26.
    Friday      Denver 120 at Lakers 100.  Ant 26 and 14, Ben 40 and 40.
    Sunday      Boston 101 at Lakers 111.  Ant 32 and 22.
    """
    paths = database(home)
    with batch(paths):
        add_game(paths, FIRST_GAME, MONDAY, LAKERS, NUGGETS, score=(100, 110))
        add_game(paths, "0022500502", date(2025, 1, 14), KNICKS, CELTICS, score=(90, 95))
        add_game(paths, SECOND_GAME, WEDNESDAY, LAKERS, KNICKS, score=(105, 99))
        add_game(paths, THIRD_GAME, FRIDAY, NUGGETS, LAKERS, score=(120, 100))
        add_game(paths, LAST_GAME, SUNDAY, CELTICS, LAKERS, score=(101, 111))
        for game_id, minutes, points in ((FIRST_GAME, 30, 20), (SECOND_GAME, 34, 26), (THIRD_GAME, 26, 14)):
            add_line(paths, game_id, ANT, LAKERS, minutes, points)
        add_line(paths, LAST_GAME, ANT, LAKERS, 32, 22)
        add_line(paths, FIRST_GAME, BEN, NUGGETS, 36, 30)
        add_line(paths, THIRD_GAME, BEN, NUGGETS, 40, 40)
        add_roster_spell(paths, ANT, LAKERS, NEW_YEAR)
        add_roster_spell(paths, BEN, NUGGETS, NEW_YEAR)
    return paths


def test_each_run_has_its_cutoff() -> None:
    evening = eastern(MONDAY, 19, 30)
    assert cutoff_of(MORNING, MONDAY, evening) == eastern(MONDAY, 10)
    assert cutoff_of(AFTERNOON, MONDAY, evening) == eastern(MONDAY, 17)
    assert cutoff_of(PRE_TIP, MONDAY, evening) == eastern(MONDAY, 19, 15)
    # A game that tips at 1:00 PM has its afternoon run an hour before.
    assert cutoff_of(AFTERNOON, MONDAY, eastern(MONDAY, 13)) == eastern(MONDAY, 12)
    with pytest.raises(BacktestError, match="There is no evening run"):
        cutoff_of("evening", MONDAY, evening)


def test_a_week_of_season_averages_matches_the_sums_done_by_hand(paths: Paths) -> None:
    with visit(paths) as db:
        walked = walk(db, MONDAY, SUNDAY, AFTERNOON, season_average, [MINUTES, POINTS])

    assert (walked.games, walked.dates) == (5, 5)
    # On Monday neither has played a game, so neither is projected.
    assert walked.missing == {MINUTES: 2, POINTS: 2}
    minutes = {(row.game_id, row.player_id): (row.projected, row.actual) for row in walked.of(MINUTES)}
    assert minutes == {
        # Ant: 30, then the mean of 30 and 34, then of 30, 34 and 26.
        (SECOND_GAME, ANT): (30.0, 34.0),
        (THIRD_GAME, ANT): (32.0, 26.0),
        (LAST_GAME, ANT): (30.0, 32.0),
        # Ben: his one game before.
        (THIRD_GAME, BEN): (36.0, 40.0),
    }
    # Misses of 4, 6, 2 and 4, two high and two low.
    assert mean(walked.of(MINUTES), absolute_error) == 4.0
    assert mean(walked.of(MINUTES), signed_error) == -1.0
    points = {(row.game_id, row.player_id): (row.projected, row.actual) for row in walked.of(POINTS)}
    assert points == {
        (SECOND_GAME, ANT): (20.0, 26.0),
        (THIRD_GAME, ANT): (23.0, 14.0),
        (LAST_GAME, ANT): (20.0, 22.0),
        (THIRD_GAME, BEN): (30.0, 40.0),
    }
    assert mean(walked.of(POINTS), absolute_error) == 6.75
    friday = [row for row in walked.of(MINUTES) if row.game_date == FRIDAY]
    assert {(row.team_id, row.player_id) for row in friday} == {(LAKERS, ANT), (NUGGETS, BEN)}


def test_a_week_of_league_averages_matches_the_sums_done_by_hand(
    paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(references, "LEAGUE_GAMES_NEEDED", 1)
    with visit(paths) as db:
        walked = walk(db, MONDAY, SUNDAY, AFTERNOON, league_average, [MARGIN, TOTAL])

    # Monday's game has no game before it.
    assert walked.missing == {MARGIN: 1, TOTAL: 1}
    # Home margins of +10, +5, -6, -20 and +10, and totals of 210, 185, 204, 220 and 212.
    assert [(row.projected, row.actual) for row in walked.of(MARGIN)] == [
        (10.0, 5.0),
        (7.5, -6.0),
        (3.0, -20.0),
        (-2.75, 10.0),
    ]
    assert mean(walked.of(MARGIN), absolute_error) == (5 + 13.5 + 23 + 12.75) / 4
    assert [(row.projected, row.actual) for row in walked.of(TOTAL)] == [
        (210.0, 185.0),
        (197.5, 204.0),
        (599 / 3, 220.0),
        (204.75, 212.0),
    ]
    assert all(row.team_id is None and row.player_id is None for row in walked.rows)


def test_the_leagues_averages_are_last_seasons_until_this_one_has_enough_games(paths: Paths) -> None:
    # A game of last season, which Boston won at home 120 to 100.
    add_game(paths, "0022400900", date(2024, 3, 1), KNICKS, CELTICS, score=(100, 120), season=2023)
    with visit(paths) as db:
        walked = walk(db, MONDAY, SUNDAY, AFTERNOON, league_average, [MARGIN, TOTAL])
    assert {row.projected for row in walked.of(MARGIN)} == {20.0}
    assert {row.projected for row in walked.of(TOTAL)} == {220.0}
    assert len(walked.rows) == 10


def test_the_last_five_are_the_last_five_games_he_played_of_any_season(home: Path) -> None:
    paths = database(home)
    add_roster_spell(paths, ANT, LAKERS, eastern(date(2024, 1, 1), 9))
    # One game last season, then six this season, then the one being projected.
    add_game(paths, "0022400900", date(2024, 3, 1), LAKERS, CELTICS, season=2023)
    add_line(paths, "0022400900", ANT, LAKERS, 10, 10)
    played = [20, 30, 40, 30, 20, 36]
    for place, minutes in enumerate(played):
        add_game(paths, f"00225006{place:02d}", MONDAY + timedelta(days=2 * place), LAKERS, CELTICS)
        add_line(paths, f"00225006{place:02d}", ANT, LAKERS, minutes, 10)
    target = MONDAY + timedelta(days=12)
    add_game(paths, "0022500620", target, LAKERS, CELTICS)
    add_line(paths, "0022500620", ANT, LAKERS, 33, 10)

    with visit(paths) as db:
        recent = walk(db, MONDAY, target, AFTERNOON, last_five, [MINUTES])
        season = walk(db, MONDAY, target, AFTERNOON, season_average, [MINUTES])

    # On the first night of this season, the last five games are last season's one.
    assert recent.of(MINUTES)[0].projected == 10.0
    assert season.missing[MINUTES] == 1 and recent.missing[MINUTES] == 0
    # For the last game: the five before it, 30, 40, 30, 20 and 36, against all six of the season.
    assert recent.of(MINUTES)[-1].projected == (30 + 40 + 30 + 20 + 36) / 5
    assert season.of(MINUTES)[-1].projected == sum(played) / 6
    compared = compare_by_date(recent.of(MINUTES), season.of(MINUTES), absolute_error)
    assert compared is not None and (compared.rows, compared.unpaired) == (6, 1)


def test_a_result_is_used_from_the_morning_after_and_not_before(paths: Paths) -> None:
    # A game the Lakers played early on Wednesday, before their evening game.
    add_game(paths, "0022500599", WEDNESDAY, CELTICS, LAKERS, tip_hour=12)
    add_line(paths, "0022500599", ANT, LAKERS, 48, 60)
    with visit(paths) as db:
        walked = walk(db, WEDNESDAY, FRIDAY, PRE_TIP, season_average, [MINUTES])
    projected = {row.game_id: row.projected for row in walked.of(MINUTES) if row.player_id == ANT}
    # At Wednesday's evening tip the afternoon's 48 minutes aren't known. By Friday they are.
    assert projected == {"0022500599": 30.0, SECOND_GAME: 30.0, THIRD_GAME: (30 + 48 + 34) / 3}


def test_only_players_on_the_roster_known_at_the_cutoff_are_projected(paths: Paths) -> None:
    # Cal has played for Denver all season, and the roster learns of him on Friday evening.
    add_line(paths, FIRST_GAME, CAL, NUGGETS, 20, 10)
    add_line(paths, THIRD_GAME, CAL, NUGGETS, 22, 10)
    add_roster_spell(paths, CAL, NUGGETS, eastern(FRIDAY, 19, 10))
    # Ant's leaving the Lakers is known on Saturday, and he still has a line on Sunday.
    with visit(paths) as db:
        db.execute(
            "UPDATE ref.rosters SET end_date = ?, end_known_at = ?, end_known_from = 'transaction_log' "
            "WHERE player_id = ?",
            [FRIDAY, eastern(date(2025, 1, 18), 6), ANT],
        )
        afternoon = walk(db, FRIDAY, SUNDAY, AFTERNOON, season_average, [MINUTES])
        pre_tip = walk(db, FRIDAY, SUNDAY, PRE_TIP, season_average, [MINUTES])
    assert {(row.game_id, row.player_id) for row in afternoon.rows} == {(THIRD_GAME, ANT), (THIRD_GAME, BEN)}
    assert afternoon.missing[MINUTES] == 2
    assert {(row.game_id, row.player_id) for row in pre_tip.rows} == {
        (THIRD_GAME, ANT),
        (THIRD_GAME, BEN),
        (THIRD_GAME, CAL),
    }


def test_a_projection_of_a_player_who_then_did_not_play_is_left_out_and_counted(paths: Paths) -> None:
    # Ben is on Denver's roster and Denver isn't playing, so he isn't projected. Ant sits on Sunday.
    with visit(paths) as db:
        db.execute("DELETE FROM core.player_games WHERE game_id = ? AND player_id = ?", [LAST_GAME, ANT])
        walked = walk(db, SUNDAY, SUNDAY, AFTERNOON, season_average, PLAYER_TARGETS)
    assert walked.rows == []
    assert walked.not_played == dict.fromkeys(PLAYER_TARGETS, 1)
    assert walked.missing == {}


def test_only_regular_season_games_are_walked_unless_asked(paths: Paths) -> None:
    with visit(paths) as db:
        db.execute("UPDATE core.games SET season_type = 'playoffs' WHERE game_id = ?", [LAST_GAME])
        assert walk(db, MONDAY, SUNDAY, AFTERNOON, season_average, [MINUTES]).games == 4
        both = walk(
            db, MONDAY, SUNDAY, AFTERNOON, season_average, [MINUTES], season_types=["regular", "playoffs"]
        )
        assert both.games == 5


def test_a_projector_is_handed_the_reader_at_the_cutoff_and_each_dates_games(paths: Paths) -> None:
    seen: list[tuple[datetime, list[str], int]] = []

    def watching(known: Known, games: Sequence[Game]) -> Iterator[Projection]:
        [(results_known,)] = known.rows("SELECT count(*) FROM known_games")
        seen.append((known.cutoff, [game.game_id for game in games], results_known))
        return iter(())

    with visit(paths) as db:
        walked = walk(db, MONDAY, WEDNESDAY, MORNING, watching, [MARGIN])

    assert seen == [
        (eastern(MONDAY, 10), [FIRST_GAME], 0),
        (eastern(date(2025, 1, 14), 10), ["0022500502"], 1),
        (eastern(WEDNESDAY, 10), [SECOND_GAME], 2),
    ]
    assert walked.rows == [] and walked.missing == {MARGIN: 3}


def test_several_projectors_walk_together_and_share_each_dates_reader(paths: Paths) -> None:
    worked: list[datetime] = []

    def a_minute_more(known: Known, games: Sequence[Game]) -> Iterator[Projection]:
        known.once("a fit of the league", lambda: worked.append(known.cutoff))
        for projection in season_average(known, games):
            yield Projection(
                projection.game_id, projection.target, projection.projected + 1, projection.player_id
            )

    def remembering(known: Known, games: Sequence[Game]) -> Iterator[Projection]:
        known.once("a fit of the league", lambda: worked.append(known.cutoff))
        yield from season_average(known, games)

    with visit(paths) as db:
        alone = walk(db, MONDAY, SUNDAY, AFTERNOON, season_average, [MINUTES])
        together = walk_each(db, MONDAY, SUNDAY, AFTERNOON, [remembering, a_minute_more], [MINUTES])
    # Each is scored as it would be alone,
    assert together[0] == alone and len(alone.rows) == 4
    assert [row.projected for row in together[1].rows] == [row.projected + 1 for row in alone.rows]
    assert (together[1].games, together[1].dates, together[1].missing) == (
        alone.games,
        alone.dates,
        alone.missing,
    )
    # and the work a reader remembers was done once for each date, not once for each projector.
    assert len(worked) == alone.dates == 5


def test_a_projection_of_a_target_the_walk_was_not_asked_to_score_is_passed_over(paths: Paths) -> None:
    with visit(paths) as db:
        walked = walk(db, MONDAY, SUNDAY, AFTERNOON, season_average, [POINTS])
    assert {row.target for row in walked.rows} == {POINTS}
    assert walked.missing == {POINTS: 2}


def test_a_projector_that_gives_what_it_cannot_is_stopped(paths: Paths) -> None:
    def gives(*projections: Projection) -> object:
        return lambda known, games: projections

    cases = {
        "gave spread, which isn't a target": gives(Projection(FIRST_GAME, "spread", 2.5)),
        "which it wasn't handed": gives(Projection(LAST_GAME, MARGIN, 3.0)),
        "names a player, and is of the whole game": gives(Projection(FIRST_GAME, MARGIN, 3.0, ANT)),
        "gave margin twice": gives(Projection(FIRST_GAME, MARGIN, 3.0), Projection(FIRST_GAME, MARGIN, 4.0)),
    }
    with visit(paths) as db:
        for message, projector in cases.items():
            with pytest.raises(BacktestError, match=message):
                walk(db, MONDAY, MONDAY, AFTERNOON, projector, [MARGIN])  # type: ignore[arg-type]
        with pytest.raises(BacktestError, match="names no player"):
            walk(db, MONDAY, MONDAY, AFTERNOON, gives(Projection(FIRST_GAME, MINUTES, 3.0)), [MINUTES])  # type: ignore[arg-type]
        with pytest.raises(BacktestError, match="There is no target steals_and_blocks"):
            walk(db, MONDAY, MONDAY, AFTERNOON, season_average, ["steals_and_blocks"])


def test_a_references_statement_names_only_the_readers_views(paths: Paths) -> None:
    def reaching(known: Known, games: Sequence[Game]) -> Iterator[Projection]:
        known.rows("SELECT home_score FROM core.games")
        return iter(())

    with visit(paths) as db, pytest.raises(Exception, match=r"names core\.games"):
        walk(db, MONDAY, MONDAY, AFTERNOON, reaching, [MARGIN])


def test_the_season_held_back_is_walked_only_when_a_stage_is_finished(paths: Paths) -> None:
    opening_night = date(2025, 10, 21)
    add_game(paths, "0022500001", opening_night, LAKERS, CELTICS, season=2025)
    with visit(paths) as db:
        with pytest.raises(BacktestError, match="reaches into 2025-26, the season held back"):
            walk(db, MONDAY, opening_night, AFTERNOON, league_average, [MARGIN])
        walked = walk(db, MONDAY, opening_night, AFTERNOON, league_average, [MARGIN], holdout=True)
    assert walked.games == 6
