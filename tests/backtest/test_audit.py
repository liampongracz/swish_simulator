"""The nightly residual audit: which run a game is audited on, what is flagged, what each miss was of, and
what a person has said of one staying where it is."""

import json
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import duckdb
import pytest

from swish.backtest import audit
from swish.backtest.audit import SHOOTING, STRUCTURAL, audit_days
from swish.common import Paths
from swish.db import DatabaseError, visit
from swish.db.audit_notes import update_review_note
from tests.features.helpers import add_box_line, add_game
from tests.helpers import seeded_database

DAY = date(2025, 11, 20)
HOME, AWAY = 1610612752, 1610612738
GAME_ID = "0022500100"
STAR, BENCH, SAT, VISITOR = 101, 102, 103, 201
RUN = "pre-tip-run"


@pytest.fixture
def paths(home: Path) -> Paths:
    found = seeded_database(home)
    add_game(found, GAME_ID, DAY, AWAY, HOME, score=(100, 110))
    return found


def add_run(
    paths: Paths,
    run_id: str = RUN,
    label: str = "pre_tip",
    *,
    game_id: str = GAME_ID,
    stale: bool = False,
    passed: bool = True,
    run_type: str = "live",
    minute: int = 0,
) -> None:
    with visit(paths) as db:
        db.execute(
            """
            INSERT INTO output.projection_runs (
                run_id, game_id, run_type, cutoff_label, cutoff_at, run_at, n_sims, seed, stage,
                checks_passed, stale_inputs, feature_set_id, context_hash, runtime_seconds, checks
            ) VALUES (?, ?, ?, ?, ?, ?, 10000, 7, 'stint', ?, ?, 'fs', 'hash', 40, '{}')
            """,
            [
                run_id, game_id, run_type, label, f"2025-11-20 23:{minute:02d}:00+00",
                f"2025-11-20 23:{minute:02d}:30+00", passed,
                json.dumps({"features": "Late."}) if stale else None,
            ],
        )  # fmt: skip


def project(
    paths: Paths, entity: Any, stat: str, mean: float, sd: float | None, *, run_id: str = RUN, **more: Any
) -> None:
    kind = more.pop("kind", "player")
    with visit(paths) as db:
        db.execute(
            """
            INSERT INTO output.projections (
                run_id, entity_type, entity_id, stat_name, period, mean, sd, p_plays, is_bimodal
            ) VALUES (?, ?, ?, ?, 'full_game', ?, ?, ?, false)
            """,
            [run_id, kind, str(entity), stat, mean, sd, more.pop("p_plays", 1.0)],
        )
    assert not more


def of_player(
    paths: Paths, player_id: int, *, run_id: str = RUN, **lines: tuple[float, float | None]
) -> None:
    for stat, (mean, sd) in lines.items():
        project(paths, player_id, stat, mean, sd, run_id=run_id)


def shots(paths: Paths, player_id: int, *line: int, game_id: str = GAME_ID, threes_taken: int = 0) -> None:
    """Field goals made and taken, threes, and free throws made and taken."""
    with visit(paths) as db:
        db.execute(
            "UPDATE core.player_games SET fgm = ?, fga = ?, fg3m = ?, ftm = ?, fta = ?, fg3a = ? "
            "WHERE player_id = ? AND game_id = ?",
            [*line, threes_taken, player_id, game_id],
        )


def flags(paths: Paths, columns: str = "entity_id, stat_name, kind") -> list[tuple[Any, ...]]:
    with visit(paths) as db:
        return db.execute(
            f"SELECT {columns} FROM output.residual_flags ORDER BY run_id, entity_id, stat_name"
        ).fetchall()


def test_a_miss_of_two_and_a_half_standard_deviations_is_flagged_with_its_numbers(paths: Paths) -> None:
    add_run(paths)
    add_box_line(paths, GAME_ID, STAR, HOME, 34, points=45, rebounds=10, assists=5)
    of_player(paths, STAR, points=(25.0, 8.0), rebounds=(5.0, 2.1), assists=(6.0, 2.0), minutes=(34, 4))
    found = audit_days(paths, DAY, DAY)

    # 20 points over 8 is 2.5 either way. Rebounds are 5 over 2.1, which is 2.38, and aren't flagged.
    assert flags(
        paths, "run_id, game_id, entity_id, stat_name, projected, actual, z_score, is_reviewed, note"
    ) == [(RUN, GAME_ID, str(STAR), "points", 25.0, 45.0, 2.5, False, None)]
    assert (found.games, len(found.flagged)) == (1, 1)


def test_a_player_who_sat_and_a_figure_with_no_range_are_not_flagged(paths: Paths) -> None:
    add_run(paths)
    add_box_line(paths, GAME_ID, STAR, HOME, 34, points=45)
    add_box_line(paths, GAME_ID, SAT, HOME, 0)
    of_player(paths, STAR, points=(1.0, 0.0), assists=(9.0, None))
    of_player(paths, SAT, points=(25.0, 1.0), minutes=(34.0, 2.0))
    # Steals aren't audited.
    of_player(paths, STAR, steals=(9.0, 1.0))
    assert audit_days(paths, DAY, DAY).flagged == []
    assert flags(paths) == []


def test_a_statistic_with_little_range_has_to_be_missed_by_three(paths: Paths) -> None:
    add_run(paths)
    add_box_line(paths, GAME_ID, STAR, HOME, 20, threes=2)
    add_box_line(paths, GAME_ID, BENCH, HOME, 20, threes=4)
    of_player(paths, STAR, threes_made=(0.3, 0.5))
    of_player(paths, BENCH, threes_made=(0.3, 0.5))
    audit_days(paths, DAY, DAY)
    assert flags(paths) == [(str(BENCH), "threes_made", SHOOTING)]


def test_the_run_is_the_last_cutoffs_and_never_a_stale_or_failed_or_shadow_one(paths: Paths) -> None:
    add_box_line(paths, GAME_ID, STAR, HOME, 34, points=60)
    for run_id, label, more in (
        ("am", "morning", {}), ("pm", "afternoon", {}), ("tip", "pre_tip", {"stale": True}),
        ("shadow", "pre_tip", {"run_type": "shadow"}), ("broken", "pre_tip", {"passed": False}),
    ):  # fmt: skip
        add_run(paths, run_id, label, **more)
        of_player(paths, STAR, run_id=run_id, points=(25.0, 8.0))
    audit_days(paths, DAY, DAY)
    assert flags(paths, "run_id") == [("pm",)]

    # A pre-tip run made since takes its place, and the game isn't flagged twice.
    add_run(paths, "tip-2", "pre_tip", minute=5)
    of_player(paths, STAR, run_id="tip-2", points=(26.0, 8.0))
    audit_days(paths, DAY, DAY)
    assert flags(paths, "run_id") == [("tip-2",)]


def test_a_game_with_no_result_or_no_run_is_not_audited(paths: Paths) -> None:
    assert audit_days(paths, DAY, DAY).games == 0
    add_run(paths)
    of_player(paths, STAR, points=(25.0, 8.0))
    with visit(paths) as db:
        db.execute("UPDATE core.games SET status = 'scheduled', home_score = NULL, away_score = NULL")
    assert audit_days(paths, DAY, DAY).games == 0
    assert audit_days(paths, DAY + timedelta(days=1), DAY + timedelta(days=3)).games == 0


@pytest.mark.parametrize(
    ("minutes", "taken", "points", "kind"),
    [
        # Thirty-four minutes and about the shots expected: they fell.
        (34, 20, 45, SHOOTING),
        # The same minutes and 27 shots of the 20 expected.
        (34, 27, 45, STRUCTURAL),
        (34, 26, 45, SHOOTING),
        # Six minutes over a range of 4 is a miss of the minutes, whichever way they went.
        (40, 20, 45, STRUCTURAL),
        (28, 20, 45, STRUCTURAL),
        # Fewer shots don't explain more points, and do explain fewer.
        (34, 13, 45, SHOOTING),
        (34, 13, 4, STRUCTURAL),
        (34, 14, 4, SHOOTING),
        (34, 27, 4, SHOOTING),
    ],
)
def test_a_scoring_miss_is_structural_where_the_minutes_or_the_shots_were_off(
    paths: Paths, minutes: int, taken: int, points: int, kind: str
) -> None:
    add_run(paths)
    add_box_line(paths, GAME_ID, STAR, HOME, minutes, points=points)
    shots(paths, STAR, 1, taken, 0, 0, 0)
    of_player(
        paths, STAR, minutes=(34.0, 4.0), points=(25.0, 8.0), field_goals_attempted=(20.0, 3.0)
    )  # fmt: skip
    audit_days(paths, DAY, DAY)
    assert flags(paths) == [(str(STAR), "points", kind)]


@pytest.mark.parametrize(
    ("taken", "threes_taken", "made", "kind"),
    [
        # His usual ten shots, and all of them threes where six were expected.
        (10, 10, 6, STRUCTURAL),
        # The threes he was expected to take, and they fell.
        (10, 6, 5, SHOOTING),
        # Many more shots, and few of the others were threes.
        (16, 7, 6, SHOOTING),
        # Fewer threes explain making none, and fewer shots with as many threes don't.
        (10, 2, 0, STRUCTURAL),
        (5, 5, 0, SHOOTING),
        # More threes don't explain making none.
        (10, 9, 0, SHOOTING),
    ],
)
def test_a_miss_of_his_threes_is_judged_by_the_threes_he_took(
    paths: Paths, taken: int, threes_taken: int, made: int, kind: str
) -> None:
    add_run(paths)
    add_box_line(paths, GAME_ID, STAR, HOME, 34, threes=made)
    shots(paths, STAR, made, taken, made, 0, 0, threes_taken=threes_taken)
    of_player(
        paths, STAR, minutes=(34.0, 4.0), threes_made=(2.0, 0.8), field_goals_attempted=(10.0, 3.0),
        threes_attempted=(6.0, 2.0),
    )  # fmt: skip
    audit_days(paths, DAY, DAY)
    assert flags(paths) == [(str(STAR), "threes_made", kind)]


def test_minutes_rebounds_and_assists_are_always_structural(paths: Paths) -> None:
    add_run(paths)
    add_box_line(paths, GAME_ID, STAR, HOME, 34, points=25, rebounds=20, assists=15)
    add_box_line(paths, GAME_ID, BENCH, HOME, 30)
    of_player(paths, STAR, minutes=(34.0, 4.0), points=(25.0, 8.0), rebounds=(5.0, 2.0), assists=(4.0, 2.0))
    of_player(paths, BENCH, minutes=(12.0, 4.0))
    audit_days(paths, DAY, DAY)
    assert flags(paths) == [
        (str(STAR), "assists", STRUCTURAL),
        (str(STAR), "rebounds", STRUCTURAL),
        (str(BENCH), "minutes", STRUCTURAL),
    ]


def game_totals(paths: Paths, ours: tuple[int, ...], theirs: tuple[int, ...]) -> None:
    """A game that was projected at 100 each, on 45 percent from the floor with no threes, and 10 of 20 at
    the line, with what each side did: a player a team has every shot."""
    add_run(paths)
    project(paths, GAME_ID, "total", 200.0, 12.0, kind="game")
    project(paths, GAME_ID, "margin", 0.0, 12.0, kind="game")
    for team, player_id, line in ((HOME, STAR, ours), (AWAY, VISITOR, theirs)):
        add_box_line(paths, GAME_ID, player_id, team, 40, points=0)
        shots(paths, player_id, *line)
        of_player(
            paths, player_id, field_goals_made=(45.0, 4.0), field_goals_attempted=(100.0, 6.0),
            threes_made=(0.0, None), free_throws_made=(10.0, 2.0), free_throws_attempted=(20.0, 3.0),
        )  # fmt: skip
    points = [2 * fgm + fg3m + ftm for fgm, _, fg3m, ftm, _ in (ours, theirs)]
    with visit(paths) as db:
        db.execute("UPDATE core.games SET home_score = ?, away_score = ?", points)


@pytest.mark.parametrize(
    ("ours", "theirs", "expected"),
    [
        # The home team made 63 of its 100 shots, so the 36 points it was over by are shooting.
        ((63, 100, 0, 10, 20), (45, 100, 0, 10, 20), {"margin": SHOOTING, "total": SHOOTING}),
        # Both took 120 shots at the usual share: the total is pace, and the margin wasn't missed.
        ((54, 120, 0, 10, 20), (54, 120, 0, 10, 20), {"total": STRUCTURAL}),
        # The home team took 140 and the visitors 60, at the usual share: turnovers and rebounds.
        ((63, 140, 0, 10, 20), (27, 60, 0, 10, 20), {"margin": STRUCTURAL}),
        # Threes count for what they are worth: 45 made shots, 36 of them threes.
        ((45, 100, 36, 10, 20), (45, 100, 0, 10, 20), {"margin": SHOOTING, "total": SHOOTING}),
        # Forty free throws made on seventy trips more is getting to the line.
        ((45, 100, 0, 45, 90), (45, 100, 0, 10, 20), {"margin": STRUCTURAL, "total": STRUCTURAL}),
    ],
)
def test_a_games_miss_is_shooting_where_the_shots_fell_and_structural_where_there_were_more(
    paths: Paths, ours: tuple[int, ...], theirs: tuple[int, ...], expected: dict[str, str]
) -> None:
    game_totals(paths, ours, theirs)
    audit_days(paths, DAY, DAY)
    assert {stat: kind for entity, stat, kind in flags(paths) if entity == "game"} == expected


@pytest.mark.parametrize(("had", "kind"), [(118, STRUCTURAL), (100, SHOOTING), (None, STRUCTURAL)])
def test_a_run_with_no_shots_is_judged_by_the_possessions(paths: Paths, had: int | None, kind: str) -> None:
    """The way a stage 1 run is: its projections have no field goals."""
    add_run(paths)
    project(paths, GAME_ID, "total", 200.0, 12.0, kind="game")
    add_box_line(paths, GAME_ID, STAR, HOME, 40, points=40)
    for team in (HOME, AWAY):
        project(paths, team, "possessions", 100.0, 4.0, kind="team")
        project(paths, team, "points", 100.0, 9.0, kind="team")
    with visit(paths) as db:
        db.execute("UPDATE core.games SET home_score = 118, away_score = 118")
        for team in (HOME, AWAY) if had else ():
            db.execute(
                """
                INSERT INTO core.possessions
                SELECT concat(?, '-', number), ?, 'stint', 1, 0, 10, ?, 0, 'x', 'x', 1, 1, 0, 0, 0, 0, 0,
                    false, 'x', 1, 1, now()
                FROM range(?) AS one(number)
                """,
                [team, GAME_ID, team, had],
            )
    audit_days(paths, DAY, DAY)
    assert flags(paths) == [("game", "total", kind)]


def test_what_a_person_said_stays_when_the_day_is_audited_again(paths: Paths) -> None:
    add_run(paths)
    add_box_line(paths, GAME_ID, STAR, HOME, 34, points=50, rebounds=20)
    add_box_line(paths, GAME_ID, BENCH, HOME, 20, points=40)
    for player_id in (STAR, BENCH):
        of_player(
            paths, player_id, points=(25.0, 8.0), rebounds=(5.0, 3.0), minutes=(34.0, 9.0),
            field_goals_attempted=(20.0, 3.0),
        )  # fmt: skip
    shots(paths, STAR, 10, 20, 0, 0, 0)
    audit_days(paths, DAY, DAY)
    assert flags(paths) == [(str(STAR), "points", SHOOTING), (str(STAR), "rebounds", STRUCTURAL)]
    with visit(paths) as db:
        update_review_note(db, RUN, str(STAR), "points", True, "  Hot hand. ")

    # The box score is corrected: more points on more shots, and the rebounds were another player's.
    with visit(paths) as db:
        db.execute(
            "UPDATE core.player_games SET points = 53, fga = 30, dreb = 5, oreb = 0 WHERE player_id = ?",
            [STAR],
        )
    audit_days(paths, DAY, DAY)
    columns = "entity_id, stat_name, actual, z_score, kind, is_reviewed, note"
    assert flags(paths, columns) == [(str(STAR), "points", 53.0, 3.5, STRUCTURAL, True, "Hot hand.")]

    # Corrected to a miss that wouldn't be flagged, it stays, since somebody reviewed it, with the numbers
    # as they are now.
    with visit(paths) as db:
        db.execute("UPDATE core.player_games SET points = 41 WHERE player_id = ?", [STAR])
    assert audit_days(paths, DAY, DAY).flagged == []
    assert flags(paths, columns) == [(str(STAR), "points", 41.0, 2.0, STRUCTURAL, True, "Hot hand.")]


def test_a_note_alone_keeps_a_flag_and_an_empty_one_is_none(paths: Paths) -> None:
    add_run(paths)
    add_box_line(paths, GAME_ID, STAR, HOME, 34, points=50, rebounds=20)
    of_player(paths, STAR, points=(25.0, 8.0), rebounds=(5.0, 3.0))
    audit_days(paths, DAY, DAY)
    with visit(paths) as db:
        update_review_note(db, RUN, str(STAR), "points", False, "Look at the film")
        update_review_note(db, RUN, str(STAR), "rebounds", False, "   ")
        db.execute("UPDATE core.player_games SET points = 25, dreb = 5, oreb = 0")
    audit_days(paths, DAY, DAY)
    assert flags(paths, "stat_name, actual, is_reviewed, note") == [
        ("points", 25.0, False, "Look at the film")
    ]
    with visit(paths) as db, pytest.raises(DatabaseError, match="isn't flagged any more"):
        update_review_note(db, RUN, str(STAR), "rebounds", True, None)


def test_the_database_is_closed_while_the_misses_are_worked_out(
    paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    add_run(paths)
    add_box_line(paths, GAME_ID, STAR, HOME, 34, points=50)
    of_player(paths, STAR, points=(25.0, 8.0))
    seen: list[str] = []
    held: list[str] = []

    @contextmanager
    def counted(paths: Paths) -> Iterator[duckdb.DuckDBPyConnection]:
        with visit(paths) as db:
            seen.append("visit")
            held.append("held")
            yield db
            held.pop()

    real = audit._misses

    def closed(game: Any) -> Any:
        assert not held
        seen.append("work")
        return real(game)

    monkeypatch.setattr(audit, "visit", counted)
    monkeypatch.setattr(audit, "_misses", closed)
    audit_days(paths, DAY, DAY)
    assert seen == ["visit", "work", "visit"]
