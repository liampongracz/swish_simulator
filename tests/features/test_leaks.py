"""The leak check: no feature changes when the database forgets what came after the cutoff.

``test_no_registered_feature_reads_the_market_or_past_the_cutoff`` is the test every feature of the
registry must pass. The rest hold the check itself: that it forgets everything later and nothing
earlier, and that a feature planted to read what it shouldn't is caught.
"""

from collections.abc import Iterable
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from swish.common import Environment, FeaturesSettings, Paths
from swish.db import visit
from swish.features import FeatureError, Value, build_context, leaks, queries, read_registry
from swish.features.define import Asked, Build
from swish.features.known import Known
from swish.features.leaks import PAST_THE_CUTOFF, THE_MARKET, Checked, Forgotten, check, check_scratch
from tests.features.helpers import (
    CELTICS,
    KNICKS,
    LAKERS,
    NUGGETS,
    add_chance,
    add_foul,
    add_game,
    add_injury_row,
    add_lineup_row,
    add_matchup,
    add_odds_snapshot,
    add_override,
    add_player,
    add_player_game,
    add_player_season,
    add_player_stat,
    add_referee,
    add_roster_spell,
    add_stint,
    batch,
    database,
    eastern,
    entry,
    plant,
    plant_view,
    registry_with,
    repo_registry,
    writing,
)
from tests.helpers import copy_of, repo_paths

GAME, OTHER_GAME, EARLY_GAME = "0022500615", "0022500616", "0022500614"
GAME_DAY = date(2026, 1, 20)
CUTOFF = eastern(GAME_DAY, 17)
SECOND = timedelta(seconds=1)
MUCH_LATER = eastern(date(2027, 1, 20), 17)
STAYS, ARRIVES, LEAVES = 201, 202, 203


def _box_scores(paths: Paths) -> None:
    """Give every finished game's two teams a box score, with points by period."""
    with writing(paths) as db:
        db.execute(
            """
            UPDATE core.team_games SET fgm = 40, fga = 88, possessions = 99, period_points = [25, 25, 30, 30]
            WHERE points IS NOT NULL
            """
        )
        db.execute(
            "UPDATE core.games SET periods = 4, attendance = 18000, extra = '{\"note\": 1}' "
            "WHERE status = 'final'"
        )


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> Paths:
    """A database as it stands long after 20 January 2026, with rows from before and after 5:00 PM
    that day in every table the reader reads. The games of that day and the days after are final,
    with their box scores, as they are for a backtest. It is built once, and each test has a copy.

    When a table gets a rule in ``queries.FORGET``, put rows of it here on both sides of the cutoff.
    """
    paths = database(tmp_path_factory.mktemp("leaks") / "NBA_SIM")
    with batch(paths):
        add_game(paths, "0022500590", date(2026, 1, 16), CELTICS, NUGGETS)
        add_game(paths, "0022500595", date(2026, 1, 18), KNICKS, NUGGETS, status="postponed")
        add_game(paths, "0022500610", date(2026, 1, 19), LAKERS, CELTICS)
        add_game(paths, EARLY_GAME, GAME_DAY, KNICKS, CELTICS, score=(90, 95), tip_hour=13)
        add_game(paths, GAME, GAME_DAY, LAKERS, NUGGETS, score=(101, 117))
        add_game(paths, OTHER_GAME, GAME_DAY, CELTICS, KNICKS, tip_hour=20)
        add_game(paths, "0022500630", date(2026, 1, 22), KNICKS, LAKERS)
        add_game(paths, "0022500640", date(2026, 1, 23), NUGGETS, CELTICS, status="postponed")
        add_game(paths, "0022500650", date(2026, 1, 25), LAKERS, KNICKS, status="scheduled")
        _box_scores(paths)
        for game_id in ("0022500610", GAME, "0022500630"):
            add_player_game(paths, game_id, STAYS, LAKERS)
        add_player_game(paths, "0022500610", LEAVES, LAKERS)
        # What the cameras counted of the game the night before, and of the game itself.
        add_player_stat(paths, "0022500610", STAYS, "touches", 60.0)
        add_player_stat(paths, GAME, STAYS, "touches", 75.0)
        # A stint of the game the night before, and two of the game itself.
        add_stint(paths, "0022500610", 1, (1, 2, 3, 4, STAYS), (11, 12, 13, 14, 15))
        add_stint(paths, GAME, 1, (1, 2, 3, 4, STAYS), (21, 22, 23, 24, 25))
        add_stint(paths, GAME, 2, (1, 2, 3, 4, STAYS), (21, 22, 23, 24, 26))
        # A chance of the game the night before, and one in each stint of the game itself.
        add_chance(paths, "0022500610", 1, LAKERS, CELTICS, STAYS, "made_fg", zone="midrange")
        add_chance(paths, GAME, 1, LAKERS, NUGGETS, STAYS, "made_fg", zone="midrange")
        add_chance(paths, GAME, 2, LAKERS, NUGGETS, STAYS, "turnover", turnover_type="live", stint=2)
        add_player_game(paths, "0022500630", ARRIVES, LAKERS)
        # A foul of the game the night before, and one of the game itself.
        add_foul(paths, "0022500610", 1, LAKERS, STAYS, 100.0)
        add_foul(paths, GAME, 1, LAKERS, STAYS, 100.0)
        # Who guarded whom in the game the night before, and in the game itself.
        add_matchup(paths, "0022500610", 11, STAYS, 12.5)
        add_matchup(paths, GAME, 21, STAYS, 14.0)

        add_injury_row(paths, CUTOFF - timedelta(minutes=30), GAME, LAKERS, "James, LeBron", "questionable")
        add_injury_row(paths, CUTOFF, GAME, LAKERS, "James, LeBron", "probable")
        add_injury_row(paths, CUTOFF + SECOND, GAME, LAKERS, "James, LeBron", "out")
        add_lineup_row(paths, CUTOFF - timedelta(hours=1), GAME, LAKERS, STAYS)
        add_lineup_row(paths, CUTOFF + timedelta(hours=2), GAME, LAKERS, STAYS, "confirmed")
        # The crew as the morning's page had it, and a change to it posted after the cutoff.
        add_referee(paths, CUTOFF - timedelta(hours=8), GAME, 48, "crew_chief")
        add_referee(paths, CUTOFF + timedelta(hours=1), GAME, 23, "crew_chief")

        new_year = eastern(date(2026, 1, 1), 9)
        add_roster_spell(paths, STAYS, LAKERS, new_year)
        add_roster_spell(paths, ARRIVES, LAKERS, CUTOFF + SECOND)
        add_roster_spell(paths, LEAVES, LAKERS, new_year, end_known_at=CUTOFF + SECOND)
        add_roster_spell(paths, LEAVES, KNICKS, eastern(date(2025, 10, 1), 9), end_known_at=new_year)

        # Three manual overrides that last past every reader here. One was entered before the cutoff and
        # stands, one was entered before it and withdrawn after, and one was entered after.
        for entered_at, withdrawn_at in (
            (CUTOFF - SECOND, None),
            (CUTOFF - SECOND, CUTOFF + SECOND),
            (CUTOFF + SECOND, None),
        ):
            add_override(
                paths, entered_at, STAYS, 0.0, game_id=GAME,
                expires_at=MUCH_LATER + timedelta(days=1), withdrawn_at=withdrawn_at,
            )  # fmt: skip

        # A rookie on the Lakers, drafted in 2025, and the totals of three seasons. Those of 2023-24 and
        # 2024-25 were over, with two rookies' among them. Those of 2025-26, his own among them, weren't.
        add_player(paths, STAYS, pick=5, born=date(2005, 3, 1), draft_year=2025)
        add_player(paths, 301, pick=3, born=date(2004, 3, 1), draft_year=2024)
        add_player(paths, 302, born=date(2001, 3, 1))
        add_player(paths, 303, pick=20, born=date(1998, 3, 1), draft_year=2018)
        add_player_season(paths, 303, 2023, 2000, age=25, points=900, rebounds=400, assists=300, threes=120)
        add_player_season(paths, 303, 2024, 2000, age=26, points=950, rebounds=380, assists=310, threes=130)
        add_player_season(paths, 301, 2024, 1500, age=20, points=600, rebounds=250, assists=150, threes=60)
        add_player_season(paths, 302, 2024, 600, age=23, points=180, rebounds=90, assists=40, threes=20)
        add_player_season(paths, 301, 2025, 1800, age=21, points=900, rebounds=300, assists=200, threes=90)
        add_player_season(paths, STAYS, 2025, 1700, age=20, points=800, rebounds=300, assists=250, threes=80)

        add_odds_snapshot(paths, 1, GAME, CUTOFF - timedelta(hours=1))
        add_odds_snapshot(paths, 2, GAME, CUTOFF + timedelta(hours=2))
    return paths


@pytest.fixture
def paths(built: Paths, home: Path) -> Paths:
    """The test's own copy of that database, which it may change."""
    return copy_of(built, home)


def checked(paths: Paths, settings: FeaturesSettings | None = None, *, stage: int = 1) -> Checked:
    return check(paths, read_registry(settings or repo_registry()), CUTOFF, stage=stage)


def every_view(paths: Paths, cutoff: datetime) -> dict[str, list[tuple[object, ...]]]:
    """Every row of every view of the reader at one cutoff."""
    with visit(paths) as db, Known(db, cutoff) as known:
        return {
            view.name: known.rows(f"SELECT * FROM {view.name} ORDER BY ALL") for view in queries.KNOWN_VIEWS
        }


def row_counts(paths: Paths) -> dict[str, int]:
    with visit(paths) as db:
        tables = db.execute(
            "SELECT table_schema || '.' || table_name FROM information_schema.tables "
            "WHERE table_type = 'BASE TABLE' ORDER BY ALL"
        ).fetchall()
        return {table: db.execute(f"SELECT count(*) FROM {table}").fetchall()[0][0] for (table,) in tables}


# The test every feature must pass.


@pytest.mark.parametrize("stage", [1, 2, 3])
def test_no_registered_feature_reads_the_market_or_past_the_cutoff(paths: Paths, stage: int) -> None:
    registry = read_registry(repo_registry())
    found = checked(paths, stage=stage)
    assert found.leaks == ()
    # The check had something to find: both games still to tip, every feature of the stage, and later
    # rows in every table with a rule.
    assert found.games == (GAME, OTHER_GAME)
    assert found.features == tuple(declared.feature_id for declared in registry.at_stage(stage))
    assert found.values > 0
    assert found.odds_rows > 0
    for table in found.forgotten:
        assert table.gone + table.emptied > 0, f"The made-up database has no later rows of {table.table}."


def test_a_postponement_not_yet_known_changes_no_feature(paths: Paths) -> None:
    # Denver's game of the 18th was postponed. At noon on the 18th nobody knew, so Denver comes into
    # the game of the 20th on one day's rest and not on three. The table's own rest for that game was
    # worked out later, knowing, and the check takes it out.
    noon = eastern(date(2026, 1, 18), 12)
    registry = read_registry(repo_registry())
    with visit(paths) as db:
        [(stored,)] = db.execute(
            "SELECT rest_days FROM core.team_games WHERE game_id = ? AND team_id = ?", [GAME, NUGGETS]
        ).fetchall()
        context = build_context(db, paths, registry, GAME, noon, cached=False)
    rest = {value.team_id: value.number for value in context.of("G1") if value.name == "rest_days"}
    assert (stored, rest[NUGGETS]) == (4, 2.0)
    assert check(paths, registry, noon, [GAME]).leaks == ()


# What the check forgets.


def test_the_check_forgets_what_was_learned_after_the_cutoff_table_by_table(paths: Paths) -> None:
    assert checked(paths).forgotten == (
        # The three games of the 20th and the one of the 22nd were final, and the one of the 23rd was
        # postponed. The game of the 25th was only ever scheduled, so it had nothing to forget.
        Forgotten("core.games", gone=0, emptied=5),
        # The two teams of each of the four final games had a box score to lose. The rows of the
        # other two games lost only their stored rest, which isn't counted: it is worked out from
        # the schedule, and is there however little was learned after the cutoff.
        Forgotten("core.team_games", gone=0, emptied=8),
        Forgotten("core.player_games", gone=3, emptied=0),
        Forgotten("core.player_game_stats", gone=1, emptied=0),
        Forgotten("core.stints", gone=2, emptied=0),
        Forgotten("core.possessions", gone=2, emptied=0),
        Forgotten("core.chances", gone=2, emptied=0),
        # The game's own foul.
        Forgotten("core.events", gone=1, emptied=0),
        # Who guarded whom in the game itself.
        Forgotten("core.player_matchups", gone=1, emptied=0),
        Forgotten("pregame.injury_reports", gone=1, emptied=0),
        Forgotten("pregame.lineups", gone=1, emptied=0),
        Forgotten("pregame.referee_assignments", gone=1, emptied=0),
        Forgotten("ref.rosters", gone=1, emptied=1),
        Forgotten("model.overrides", gone=1, emptied=1),
        # The hand-kept list of coaches: the eight spells that began after the 20th, and the eight that
        # were running then and ended later.
        Forgotten("ref.coach_spells", gone=8, emptied=8),
        # The two lines of 2025-26, which had months to run.
        Forgotten("ref.player_seasons", gone=2, emptied=0),
    )
    assert checked(paths).odds_rows > 2


def test_forgetting_takes_nothing_that_was_known_and_everything_that_was_not(paths: Paths) -> None:
    known_then = every_view(paths, CUTOFF)
    seen_later = every_view(paths, MUCH_LATER)
    for view in (
        "known_games",
        "known_player_games",
        "known_player_stats",
        "known_stints",
        "known_chances",
        "known_matchups",
        "known_injury_reports",
        "known_lineups",
        "known_referees",
        "known_player_seasons",
    ):
        assert len(seen_later[view]) > len(known_then[view]), view
    assert seen_later["known_rosters"] != known_then["known_rosters"]
    # A year on, one override is known that wasn't, and one that was withdrawn is gone.
    assert len(known_then["known_overrides"]) == 2 and len(seen_later["known_overrides"]) == 2
    assert seen_later["known_overrides"] != known_then["known_overrides"]

    check_scratch(paths, read_registry(repo_registry()), CUTOFF)

    # Nothing that was known is gone: the reader at the cutoff sees what it saw.
    assert every_view(paths, CUTOFF) == known_then
    # Nothing later is left: a reader a year on sees no more than was known at the cutoff.
    assert every_view(paths, MUCH_LATER) == known_then


def test_a_game_not_yet_played_is_left_on_the_schedule_with_no_result_and_no_stored_rest(
    paths: Paths,
) -> None:
    check_scratch(paths, read_registry(repo_registry()), CUTOFF)
    with visit(paths) as db:
        games = db.execute(
            """
            SELECT game_id, status, home_score, away_score, periods, attendance, extra, load_status, tip_at
            FROM core.games WHERE game_date >= ? ORDER BY game_id
            """,
            [GAME_DAY],
        ).fetchall()
        teams = db.execute(
            """
            SELECT team_id, rest_days, is_back_to_back, points, fgm, period_points
            FROM core.team_games WHERE game_id = ? ORDER BY is_home
            """,
            [GAME],
        ).fetchall()
        before = db.execute(
            "SELECT status, home_score, periods FROM core.games WHERE game_date < ? ORDER BY game_id",
            [GAME_DAY],
        ).fetchall()
    assert [row[:8] for row in games] == [
        (game_id, "scheduled", None, None, None, None, None, "none")
        for game_id in (EARLY_GAME, GAME, OTHER_GAME, "0022500630", "0022500640", "0022500650")
    ]
    assert all(row[8] is not None for row in games)
    # The Lakers played the night before, and Denver last played on the 16th.
    # The stored rest goes with the box score: it was worked out knowing which later games were
    # postponed. The reader works a team's rest out itself, from the schedule as it was known.
    assert teams == [(LAKERS, None, None, None, None, None), (NUGGETS, None, None, None, None, None)]
    with visit(paths) as db, Known(db, CUTOFF) as known:
        assert known.rows(
            "SELECT team_id, rest_days, is_back_to_back FROM known_team_schedule WHERE game_id = ? "
            "ORDER BY is_home",
            [GAME],
        ) == [(LAKERS, 1, True), (NUGGETS, 4, False)]
    assert before == [("final", 110, 4), ("postponed", None, None), ("final", 110, 4)]


def test_the_check_changes_only_its_own_copy_and_saves_no_context(paths: Paths) -> None:
    before = row_counts(paths)
    assert checked(paths).leaks == ()
    assert row_counts(paths) == before
    assert before["market.odds"] == 2
    assert not any(paths.features.rglob("*.parquet"))


def test_the_check_runs_only_where_the_database_may_be_destroyed(home: Path) -> None:
    dev = repo_paths(home, Environment.DEV)
    with pytest.raises(FeatureError, match="runs only on a scratch copy and never on the dev database"):
        check_scratch(dev, read_registry(repo_registry()), CUTOFF)


def test_a_database_that_was_never_made_cannot_be_checked(home: Path) -> None:
    with pytest.raises(FeatureError, match="There is no test database"):
        check(repo_paths(home), read_registry(repo_registry()), CUTOFF)


def test_with_no_games_named_the_check_takes_the_days_games_still_to_tip(paths: Paths) -> None:
    registry = read_registry(repo_registry())
    # At 5:00 PM the 1:30 PM game has tipped. At noon it hasn't.
    assert check(paths, registry, CUTOFF).games == (GAME, OTHER_GAME)
    assert check(paths, registry, eastern(GAME_DAY, 12)).games == (EARLY_GAME, GAME, OTHER_GAME)
    assert check(paths, registry, CUTOFF, [OTHER_GAME]).games == (OTHER_GAME,)
    with pytest.raises(FeatureError, match="at or after the tip"):
        check(paths, registry, CUTOFF, [EARLY_GAME])


def test_a_cutoff_after_everything_in_the_database_leaves_nothing_to_forget(paths: Paths) -> None:
    found = check(paths, read_registry(repo_registry()), MUCH_LATER, [])
    assert found.rows_forgotten == 0
    assert checked(paths).rows_forgotten == 50


# Every table the reader reads has a rule.


def test_every_table_a_view_of_the_reader_reads_has_a_rule_or_a_reason(paths: Paths) -> None:
    with visit(paths) as db:
        behind = leaks.tables_behind(db)
        assert leaks.not_covered(db) == []
    assert behind["known_schedule"] == {"core.games", "core.team_games", "ref.venues"}
    assert behind["known_player_games"] == {"core.player_games", "core.games"}
    assert behind["known_rosters"] == {"ref.rosters"}
    # And no rule is left over for a table the reader no longer reads.
    ruled = {rule.table for rule in queries.FORGET} | set(queries.TIMELESS)
    assert ruled == set().union(*behind.values())


def test_a_view_of_a_table_with_no_rule_stops_the_check(
    paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    plant_view(monkeypatch, "known_spells", "SELECT game_id FROM core.player_spells")
    with pytest.raises(
        FeatureError,
        match=r"known_spells reads core\.player_spells, and the leak check has no rule for that table",
    ):
        checked(paths)


def test_a_view_of_the_market_stops_the_check(paths: Paths, monkeypatch: pytest.MonkeyPatch) -> None:
    plant_view(monkeypatch, "known_prices", "SELECT snapshot_id FROM market.odds")
    with pytest.raises(FeatureError, match=r"known_prices reads market\.odds\. No feature reads a betting"):
        checked(paths)


# Planted leaks.


def reaching_round(sql: str) -> Build:
    """The code of a feature that goes round the reader to the connection behind it."""

    def build(asked: Asked) -> Iterable[Value]:
        [(found,)] = asked.known._db.execute(sql, [asked.game.game_id]).fetchall()
        return [asked.value("found", found)]

    return build


def test_a_feature_that_reaches_round_the_reader_for_the_games_own_score_is_caught(
    paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    plant(monkeypatch, "A9", reaching_round("SELECT home_score FROM core.games WHERE game_id = ?"))
    found = check(paths, read_registry(registry_with({"A9": entry()})), CUTOFF, [GAME])
    [leak] = found.leaks
    assert (leak.game_id, leak.feature, leak.name, leak.reads) == (GAME, "A9", "found", PAST_THE_CUTOFF)
    assert leak.before is not None and leak.before.number == 117.0
    assert leak.after is not None and leak.after.number is None


def test_a_feature_that_reaches_round_the_reader_for_a_price_is_caught(
    paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    earliest_line = """
        SELECT min(line) FROM market.odds JOIN market.odds_snapshots USING (snapshot_id) WHERE game_id = ?
    """
    plant(monkeypatch, "A9", reaching_round(earliest_line))
    found = check(paths, read_registry(registry_with({"A9": entry()})), CUTOFF, [GAME])
    [leak] = found.leaks
    assert (leak.feature, leak.reads) == ("A9", THE_MARKET)
    assert leak.before is not None and leak.before.number == -4.5
    assert leak.after is not None and leak.after.number is None


# For each table with a rule, a view of it written without the cutoff's rule. A feature that counts
# the view's rows then counts rows that weren't there yet.
LEAKY_VIEWS = [
    ("core.games", "SELECT game_id FROM core.games WHERE status = 'final'"),
    ("core.team_games", "SELECT game_id FROM core.team_games WHERE points IS NOT NULL"),
    # The rest the parser stored, worked out knowing which later games were postponed.
    ("core.team_games", "SELECT game_id FROM core.team_games WHERE rest_days IS NOT NULL"),
    ("core.player_games", "SELECT game_id FROM core.player_games"),
    ("core.player_game_stats", "SELECT game_id FROM core.player_game_stats"),
    ("core.stints", "SELECT game_id FROM core.stints"),
    ("core.possessions", "SELECT game_id FROM core.possessions"),
    ("core.chances", "SELECT game_id FROM core.chances"),
    ("core.events", "SELECT game_id FROM core.events"),
    ("core.player_matchups", "SELECT game_id FROM core.player_matchups"),
    ("pregame.injury_reports", "SELECT game_id FROM pregame.injury_reports"),
    ("pregame.lineups", "SELECT game_id FROM pregame.lineups"),
    ("pregame.referee_assignments", "SELECT game_id FROM pregame.referee_assignments"),
    # A player whose arrival wasn't known yet, and one whose leaving wasn't.
    ("ref.rosters", "SELECT player_id FROM ref.rosters"),
    ("ref.rosters", "SELECT player_id FROM ref.rosters WHERE end_date IS NOT NULL"),
    # An override that hadn't been entered yet, and one that hadn't been withdrawn.
    ("model.overrides", "SELECT override_id FROM model.overrides"),
    ("model.overrides", "SELECT override_id FROM model.overrides WHERE NOT is_active"),
    # A coach who hadn't taken over yet, and the end of a spell that was still running.
    ("ref.coach_spells", "SELECT team_id FROM ref.coach_spells"),
    ("ref.coach_spells", "SELECT team_id FROM ref.coach_spells WHERE to_date IS NOT NULL"),
    # A season's totals before the season was over.
    ("ref.player_seasons", "SELECT player_id FROM ref.player_seasons"),
]


def test_there_is_a_leaky_view_to_plant_for_every_table_with_a_rule() -> None:
    assert {table for table, _ in LEAKY_VIEWS} == {rule.table for rule in queries.FORGET}


@pytest.mark.parametrize(("table", "select"), LEAKY_VIEWS)
def test_a_feature_that_reads_a_view_written_without_the_cutoff_is_caught(
    paths: Paths, monkeypatch: pytest.MonkeyPatch, table: str, select: str
) -> None:
    def counts(asked: Asked) -> Iterable[Value]:
        [(rows,)] = asked.known.rows("SELECT count(*) FROM known_everything")
        return [asked.value("rows", rows)]

    plant_view(monkeypatch, "known_everything", select)
    plant(monkeypatch, "A9", counts)
    found = checked(paths, registry_with({"A9": entry(sources=["known_everything"])}))
    assert {(leak.game_id, leak.feature, leak.reads) for leak in found.leaks} == {
        (GAME, "A9", PAST_THE_CUTOFF),
        (OTHER_GAME, "A9", PAST_THE_CUTOFF),
    }
    # The registry's own features are in the same run, and none of them is blamed.
    assert "G1" in found.features
