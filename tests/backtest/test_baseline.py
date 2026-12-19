"""The baseline walked forward and scored: against results, the league's average and the closing line."""

from datetime import date, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from swish.backtest import Scored, absolute_error, compare_by_date, mean, signed_error, walk, walk_each
from swish.backtest.baseline import LOPSIDED, baseline, games_with, lopsided_games, score_steps
from swish.backtest.market import closing_lines, scored_lines
from swish.backtest.references import league_average
from swish.backtest.walk import AFTERNOON, GAME_TARGETS, MARGIN, MINUTES, PRE_TIP, TOTAL
from swish.cli import app
from swish.common import FeaturesSettings, Paths, Settings, SwishError
from swish.common.settings import load_settings
from swish.db import transaction, visit
from swish.features import build_context, read_registry
from swish.models import team_scores
from tests.backtest.test_walk import add_game
from tests.features import test_game_context as context_games
from tests.features import test_player_impact as impact
from tests.features.helpers import (
    CELTICS,
    KNICKS,
    LAKERS,
    NUGGETS,
    add_lineup_row,
    add_player_game,
    add_roster_spell,
    eastern,
    repo_registry,
)
from tests.features.test_team_strength import BARELY, DEFENSE, EDGE, LEAGUE, OFFENSE, round_robin, settings
from tests.helpers import copy_of, repo_paths, seeded_database

MONDAY, WEDNESDAY, FRIDAY, SUNDAY = date(2025, 1, 13), date(2025, 1, 15), date(2025, 1, 17), date(2025, 1, 19)
FIRST_GAME, SECOND_GAME, THIRD_GAME = "0022400501", "0022400503", "0022400504"
# The registry's steps, and the words the games of each condition of step 1.6 are shown by.
STEPS = ["team anchors", "roster adjustment", "rest effect", "travel effect", "baseline"]
MISSING = (
    "a team was missing a regular. A regular had averaged 20 minutes or more in the season's games he played"
)
TIRED = "a team was on the second night of a back-to-back"
FAR = "a team had come 1,000 miles or more"
HIGH = "a team was 3,000 feet or more above what it is used to"
# The effects of rest, travel and altitude switched off, which leaves the anchors and the roster.
NO_EFFECTS = {feature_id: {"effects": 0.0} for feature_id in ("G1", "G2", "G3")}


def use(monkeypatch: pytest.MonkeyPatch, registry: FeaturesSettings) -> None:
    """Have the commands read this registry in place of the repository's own file."""

    def loaded(paths: Paths) -> Settings:
        return load_settings(paths).model_copy(update={"features": registry})

    monkeypatch.setattr("swish.common.runtime.load_settings", loaded)


def as_planted(paths: Paths, game_id: str, day: date, away: int, home: int) -> None:
    """A finished game that went exactly as the planted strengths say, on 100 possessions a team."""
    home_points = LEAGUE + OFFENSE[home] + DEFENSE[away] + EDGE // 2
    away_points = LEAGUE + OFFENSE[away] + DEFENSE[home] - EDGE // 2
    add_game(paths, game_id, day, away, home, score=(away_points, home_points), possessions=(100, 100))


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> Paths:
    """The 2024-25 season so far: every team at home to every other once from New Year's Day to the
    12th, each game exactly as the planted strengths say. Then a week of three games that go the same
    way, and one game of the season before, which gives the league an average to start from. It is
    built once for the file, and each test has a copy."""
    paths = seeded_database(tmp_path_factory.mktemp("baseline") / "NBA_SIM")
    add_game(paths, "0022300900", date(2024, 3, 1), KNICKS, CELTICS, score=(100, 120), season=2023)
    round_robin(paths, date(2025, 1, 1), season=2024)
    as_planted(paths, FIRST_GAME, MONDAY, LAKERS, NUGGETS)
    as_planted(paths, SECOND_GAME, WEDNESDAY, LAKERS, KNICKS)
    as_planted(paths, THIRD_GAME, FRIDAY, NUGGETS, LAKERS)
    return paths


@pytest.fixture
def paths(built: Paths, home: Path) -> Paths:
    """The test's own copy of that season, which it may change."""
    return copy_of(built, home)


def add_closing_lines(
    paths: Paths,
    snapshot_id: int,
    game_id: str,
    at: datetime,
    spreads: dict[str, float],
    totals: dict[str, float],
    *,
    label: str = "closing",
    late: bool = False,
) -> None:
    """Put one pull of a game's lines in the database: each book's spread, from the home team's side,
    and its total."""
    prices = [
        (book, "spreads", side, sign * line)
        for book, line in spreads.items()
        for side, sign in (("home", 1), ("away", -1))
    ]
    prices += [(book, "totals", side, line) for book, line in totals.items() for side in ("over", "under")]
    with visit(paths) as db, transaction(db):
        db.execute(
            """
            INSERT INTO market.odds_snapshots (
                snapshot_id, game_id, market_set, event_id, requested_at, snapshot_at, slot_at, starts_at,
                snapshot_label, is_late_close, is_historical, prices,
                source, source_file_id, parser_version, loaded_at
            ) VALUES (?, ?, 'game_lines', 'event', ?, ?, ?, ?, ?, ?, TRUE, ?, 'the_odds_api', 1, 1, ?)
            """,
            [snapshot_id, game_id, at, at, at, at, label, late, len(prices), at],
        )
        for book, market, outcome, line in prices:
            db.execute(
                """
                INSERT INTO market.odds (snapshot_id, book_key, market_key, outcome, line, price_decimal,
                    price_american)
                VALUES (?, ?, ?, ?, ?, 1.91, -110)
                """,
                [snapshot_id, book, market, outcome, line],
            )


def run(*arguments: str, code: int = 0) -> str:
    """Run one swish command. An error swish raised on purpose is returned as its message."""
    result = CliRunner().invoke(app, list(arguments))
    assert result.exit_code == code, result.output
    if isinstance(result.exception, SwishError):
        return result.output + str(result.exception)
    return result.output


# The baseline as a projector.


def test_the_baseline_projects_games_that_go_as_planted_to_the_point(paths: Paths) -> None:
    # With nearly no pull, the fit of the 13th has each team as planted.
    barely = {"k": BARELY, "half_life_games": None}
    # The effects of rest, travel and altitude are fitted on what a pull of their own leaves of each
    # team, so they are left out here.
    registry = read_registry(settings(I1=barely, I2=barely, G4={"k": BARELY, "team_k": BARELY}, **NO_EFFECTS))
    with visit(paths) as db:
        walked = walk(db, MONDAY, SUNDAY, AFTERNOON, baseline(registry), GAME_TARGETS)
    assert (walked.games, walked.dates, dict(walked.missing)) == (3, 3, {})
    # Monday: Denver 109, the Lakers 115. Wednesday: the Knicks 112, the Lakers 110. Friday: the
    # Lakers 119, Denver 105.
    assert [(row.game_id, row.target, row.actual) for row in walked.rows] == [
        (FIRST_GAME, MARGIN, -6.0),
        (FIRST_GAME, TOTAL, 224.0),
        (SECOND_GAME, MARGIN, 2.0),
        (SECOND_GAME, TOTAL, 222.0),
        (THIRD_GAME, MARGIN, 14.0),
        (THIRD_GAME, TOTAL, 224.0),
    ]
    assert all(row.projected == pytest.approx(row.actual, abs=1e-3) for row in walked.rows)


def test_a_game_is_projected_from_the_fit_of_its_weeks_monday(paths: Paths) -> None:
    registry = read_registry(repo_registry())
    with visit(paths) as db:
        before = walk(db, FRIDAY, FRIDAY, AFTERNOON, baseline(registry), GAME_TARGETS).rows
    # Thursday's game is known on Friday, and Friday's projection doesn't move for it. It is between
    # the two teams that don't play on Friday, whose rest it doesn't change.
    add_game(paths, "0022400599", date(2025, 1, 16), CELTICS, KNICKS, score=(80, 160), possessions=(100, 100))
    with visit(paths) as db:
        after = walk(db, FRIDAY, FRIDAY, AFTERNOON, baseline(registry), GAME_TARGETS).rows
    assert before == after and len(before) == 2


def test_a_walk_projects_each_game_as_a_build_of_that_game_alone_would(paths: Paths) -> None:
    # A walk keeps a Monday's fit for the week and a game's values for the night. Neither may change
    # a number.
    registry = read_registry(repo_registry())
    with visit(paths) as db:
        walked = walk(db, MONDAY, SUNDAY, AFTERNOON, baseline(registry), GAME_TARGETS)
        for game_id, day in ((FIRST_GAME, MONDAY), (SECOND_GAME, WEDNESDAY), (THIRD_GAME, FRIDAY)):
            alone = team_scores(build_context(db, paths, registry, game_id, eastern(day, 17), cached=False))
            assert alone is not None
            [margin] = [row.projected for row in walked.of(MARGIN) if row.game_id == game_id]
            [total] = [row.projected for row in walked.of(TOTAL) if row.game_id == game_id]
            assert (margin, total) == (alone.margin, alone.total)


def test_a_game_with_no_game_before_it_is_counted_as_not_projected(home: Path) -> None:
    for command in (["doctor"], ["db", "migrate"], ["db", "seed"]):
        assert CliRunner().invoke(app, command).exit_code == 0
    paths = repo_paths(home)
    as_planted(paths, FIRST_GAME, MONDAY, LAKERS, NUGGETS)
    with visit(paths) as db:
        walked = walk(db, MONDAY, SUNDAY, AFTERNOON, baseline(read_registry(repo_registry())), GAME_TARGETS)
    assert walked.rows == [] and dict(walked.missing) == {MARGIN: 1, TOTAL: 1}


# The closing line.


def test_the_markets_line_is_the_one_most_books_posted_at_the_close(paths: Paths) -> None:
    tip = eastern(MONDAY, 19, 30)
    # Monday: two books have Denver favored by 4.5 and one by 5.5. One book each has 224.5 and 225.5.
    add_closing_lines(
        paths, 1000, FIRST_GAME, tip,
        {"draftkings": -4.5, "fanduel": -4.5, "betmgm": -5.5}, {"draftkings": 224.5, "fanduel": 225.5},
    )  # fmt: skip
    # The afternoon's lines for that game aren't the close.
    add_closing_lines(
        paths, 1001, FIRST_GAME, tip, {"draftkings": -9.5}, {"draftkings": 230.5}, label="afternoon"
    )
    # Wednesday's close was taken too early to count, and Friday's has the Lakers as underdogs at home.
    add_closing_lines(paths, 2000, SECOND_GAME, tip, {"draftkings": -1.5}, {"draftkings": 220.5}, late=True)
    add_closing_lines(paths, 3000, THIRD_GAME, tip, {"draftkings": 2.5}, {})
    with visit(paths) as db:
        lines = closing_lines(db, [FIRST_GAME, SECOND_GAME, THIRD_GAME])
        walked = walk(db, MONDAY, SUNDAY, AFTERNOON, league_average, GAME_TARGETS)
    assert lines == {(FIRST_GAME, MARGIN): 4.5, (FIRST_GAME, TOTAL): 225.0, (THIRD_GAME, MARGIN): -2.5}
    # Set against what happened: Denver lost by 6, and the Lakers won by 14.
    margins = scored_lines(lines, MARGIN, walked.rows)
    assert [(row.game_id, row.projected, row.actual) for row in margins] == [
        (FIRST_GAME, 4.5, -6.0),
        (THIRD_GAME, -2.5, 14.0),
    ]
    assert [row.game_date for row in margins] == [MONDAY, FRIDAY]
    assert [(row.projected, row.actual) for row in scored_lines(lines, TOTAL, walked.rows)] == [
        (225.0, 224.0)
    ]


def test_once_the_pricer_has_read_the_close_its_line_is_the_markets(paths: Paths) -> None:
    tip = eastern(MONDAY, 19, 30)
    # One book each at 224.5 and 225.5. Counted from the prices, the market's total is their average;
    # the pricer takes one line a book posted, the lower of two as near the median.
    add_closing_lines(
        paths, 1000, FIRST_GAME, tip,
        {"draftkings": -4.5, "fanduel": -4.5, "betmgm": -5.5}, {"draftkings": 224.5, "fanduel": 225.5},
    )  # fmt: skip
    add_closing_lines(paths, 3000, THIRD_GAME, tip, {"draftkings": 2.5}, {})
    run("pricer", "consensus", "--game", FIRST_GAME)
    with visit(paths) as db:
        lines = closing_lines(db, [FIRST_GAME, THIRD_GAME])
    # Friday's close wasn't read, so its spread is still counted.
    assert lines == {(FIRST_GAME, MARGIN): 4.5, (FIRST_GAME, TOTAL): 224.5, (THIRD_GAME, MARGIN): -2.5}


# The command.


def test_the_baseline_command_sets_the_baseline_against_the_league_and_the_close(
    paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    add_closing_lines(
        paths, 1000, FIRST_GAME, eastern(MONDAY, 19, 30), {"draftkings": -4.5}, {"draftkings": 225.5}
    )
    run("db", "copy")
    # The registry with the effects of rest, travel and altitude in use, so that each is a step.
    kept = context_games.with_effects()
    use(monkeypatch, kept)
    registry = read_registry(kept)
    with visit(paths) as db:
        ours = walk(db, MONDAY, SUNDAY, AFTERNOON, baseline(registry), GAME_TARGETS)
        league = walk(db, MONDAY, SUNDAY, AFTERNOON, league_average, GAME_TARGETS)
    steps = score_steps(kept)
    with visit(paths) as db:
        [anchors] = walk_each(db, MONDAY, SUNDAY, AFTERNOON, [steps[0][1]], GAME_TARGETS)
    lines = run("backtest", "baseline", "--from", "2025-01-13", "--to", "2025-01-19").splitlines()

    assert lines[0] == (
        "Walked 2025-01-13 to 2025-01-19 at the afternoon cutoff: 3 games on 3 dates, with feature set "
        f"{registry.feature_set_id}."
    )
    mine, average = ours.of(MARGIN), league.of(MARGIN)
    compared = compare_by_date(mine, average, absolute_error)
    assert compared is not None

    def scored(rows: list[Scored]) -> str:
        return (
            f"3 projected. Mean absolute error {mean(rows, absolute_error):.3f}, "
            f"bias {mean(rows, signed_error):+.3f}."
        )

    # Each step is scored and set against the one before it. The first is the anchors and the last
    # the registry as it is.
    assert lines[1] == "Margin, for each game:"
    assert [lines[place].split("  ")[1] for place in (2, 3, 5, 7, 9)] == STEPS
    assert lines[2] == f"  team anchors          {scored(anchors.of(MARGIN))}"
    # Nobody has a stint or a box score here, so no rating is moved for who plays.
    assert lines[3] == f"  roster adjustment      {scored(anchors.of(MARGIN))}"
    assert lines[4] == (
        "  The roster adjustment against the team anchors, on the 3 both projected: +0.000 (+0.000 to "
        "+0.000 in 90% of resamples of the dates). Better in 0.0% of them."
    )
    assert lines[6].startswith("  The rest effect against the roster adjustment, on the 3 both projected: ")
    assert lines[8].startswith("  The travel effect against the rest effect, on the 3 both projected: ")
    assert lines[9] == f"  baseline              {scored(mine)}"
    assert lines[10].startswith("  The baseline against the travel effect, on the 3 both projected: ")
    assert lines[11:13] == [
        # Last season's one game stands in for the league: the home team by 20. The home teams lost by
        # 6, won by 2 and won by 14.
        "  league average        3 projected. Mean absolute error 16.667, bias +16.667.",
        f"  The baseline against the league average, on the 3 both projected: {compared.difference:+.3f} "
        f"({compared.low:+.3f} to {compared.high:+.3f} in 90% of resamples of the dates). Better in "
        f"{compared.wins:.1%} of them.",
    ]
    # Denver was favored by 4.5 and lost by 6.
    assert lines[13] == "  closing line          1 with one. Mean absolute error 10.500, bias +10.500."
    assert lines[14].startswith("  The baseline against the closing line, on the 1 both projected: ")
    assert lines[15] == "Total, for each game:"
    assert lines[26].startswith("  The baseline against the league average, on the 3 both projected: ")
    assert lines[27] == "  closing line          1 with one. Mean absolute error 1.500, bias +1.500."
    assert lines[29:31] == [f"The same, for the 0 games in which {MISSING}:", "  None in these games."]
    # Nobody played the night before. Each game has a team that crossed the country to it, and on
    # Monday the Lakers are in Denver.
    assert lines[31:33] == [f"The same, for the 0 games in which {TIRED}:", "  None in these games."]
    assert lines[33:35] == [f"The same, for the 3 games in which {FAR}:", "Margin:"]
    assert lines[35] == lines[2] and lines[44] == "Total:"
    assert lines[54:56] == [f"The same, for the 1 game in which {HIGH}:", "Margin:"]
    assert lines[56].startswith("  team anchors          1 projected.") and len(lines) == 75


def test_the_baseline_command_says_when_the_database_has_no_closing_line(paths: Paths) -> None:
    run("db", "copy")
    lines = run(
        "backtest", "baseline", "--from", "2025-01-13", "--to", "2025-01-19", "--run", "morning"
    ).splitlines()
    assert lines[0].startswith("Walked 2025-01-13 to 2025-01-19 at the morning cutoff: 3 games on 3 dates")
    # The repository's registry has the effects of rest, travel and altitude off, so the steps are the
    # anchors and the roster adjustment, which is the baseline, and no condition's games are shown.
    assert [line.split("  ")[1] for line in lines[2:4]] == ["team anchors", "baseline"]
    assert lines[7] == "  closing line    none in the database for these games."
    assert lines[8] == "Total, for each game:" and len(lines) == 17
    assert lines[15:] == [f"The same, for the 0 games in which {MISSING}:", "  None in these games."]


def test_the_baseline_command_says_plainly_what_it_cannot_do(paths: Paths) -> None:
    assert "There is no working copy" in run(
        "backtest", "baseline", "--from", "2025-01-13", "--to", "2025-01-19", code=1
    )
    run("db", "copy")
    assert "There is no evening run." in run(
        "backtest", "baseline", "--from", "2025-01-13", "--to", "2025-01-19", "--run", "evening", code=1
    )
    assert "No finished regular season game from 2028-01-12 to 2028-01-18" in run(
        "backtest", "baseline", "--from", "2028-01-12", "--to", "2028-01-18", code=1
    )
    add_game(paths, "0022500001", date(2025, 10, 21), LAKERS, CELTICS, season=2025)
    run("db", "copy")
    assert "reaches into 2025-26, the season held back" in run(
        "backtest", "baseline", "--from", "2025-10-21", "--to", "2025-10-21", code=1
    )


# The roster adjustment in the walk.


def test_a_team_missing_its_best_player_is_projected_below_its_anchors(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for command in (["doctor"], ["db", "migrate"], ["db", "seed"]):
        assert CliRunner().invoke(app, command).exit_code == 0
    paths = repo_paths(home)
    # The Lakers and Denver have met twice with everyone playing. On Tuesday the 14th they meet
    # again, and the Lakers' best player is inactive. Half an hour before the tip the list says so.
    impact.played(paths, "0022400500", date(2025, 1, 5), LAKERS, NUGGETS, season=2024)
    impact.played(paths, "0022400510", date(2025, 1, 7), NUGGETS, LAKERS, season=2024)
    tuesday = date(2025, 1, 14)
    impact.played(paths, FIRST_GAME, tuesday, NUGGETS, LAKERS, sits=(11,), season=2024)
    add_player_game(paths, FIRST_GAME, 11, LAKERS, status="inactive", reason="INACTIVE_INJURY - Knee")
    for team_id, players in impact.PLAYERS.items():
        for player_id in players:
            add_roster_spell(paths, player_id, team_id, eastern(date(2025, 1, 1), 9))
    add_lineup_row(paths, eastern(tuesday, 19), FIRST_GAME, LAKERS, 11, starter=None, active=False)
    run("db", "copy")

    assert [name for name, _ in score_steps(context_games.with_effects())] == STEPS
    # The roster adjustment by itself: the registry with no effect of rest, travel or altitude.
    steps = score_steps(settings(**NO_EFFECTS))
    assert [name for name, _ in steps] == ["team anchors", "baseline"]
    with visit(paths) as db:
        anchors, moved = walk_each(
            db, tuesday, tuesday, PRE_TIP, [projector for _, projector in steps], GAME_TARGETS
        )
    [alone], [with_it] = anchors.of(MARGIN), moved.of(MARGIN)
    # Denver is at home, so its margin grows when the Lakers are rated without him. He is worth 3
    # points on offense and 1 on defense for each 100 possessions he plays, before the pull, and
    # these made-up games have 3,600 possessions a team.
    assert 0.5 * 36 < with_it.projected - alone.projected < 4 * 36

    use(monkeypatch, context_games.with_effects())
    lines = run(
        "backtest", "baseline", "--from", "2025-01-14", "--to", "2025-01-14", "--run", "pre_tip"
    ).splitlines()
    assert lines[2].startswith("  team anchors          1 projected.")
    assert lines[4].startswith("  The roster adjustment against the team anchors, on the 1 both projected: ")
    assert lines[27] == f"The same, for the 1 game in which {MISSING}:"
    assert lines[28] == "Margin:" and lines[29:38] == lines[2:11]
    assert lines[38] == "Total:" and lines[48] == f"The same, for the 0 games in which {TIRED}:"
    # The game is expected to end far apart, so its players are marked for the margin's part, each
    # with the margin expected.
    by_itself = read_registry(settings(**NO_EFFECTS))
    with visit(paths) as db:
        [apart] = walk_each(db, tuesday, tuesday, PRE_TIP, [lopsided_games(by_itself)], [MINUTES])
    rostered = {player_id for players in impact.PLAYERS.values() for player_id in players}
    assert apart.of(MINUTES) and {row.player_id for row in apart.of(MINUTES)} <= rostered
    assert {round(row.projected, 6) for row in apart.of(MINUTES)} == {round(abs(with_it.projected), 6)}
    assert abs(with_it.projected) >= LOPSIDED
    # At the afternoon run nothing says he is out, and the two are nearly the same.
    with visit(paths) as db:
        anchors, moved = walk_each(
            db, tuesday, tuesday, AFTERNOON, [projector for _, projector in steps], GAME_TARGETS
        )
    assert abs(moved.of(MARGIN)[0].projected - anchors.of(MARGIN)[0].projected) < 0.5 * 36


def test_a_step_the_registry_does_not_use_is_left_out_of_the_steps() -> None:
    kept = context_games.with_effects()
    assert [name for name, _ in score_steps(kept)] == STEPS
    entry = kept.features["I4"]
    for changed in (
        entry.model_copy(update={"status": "dropped"}),
        entry.model_copy(update={"tuned": entry.tuned | {"roster_weight": 0.0}}),
    ):
        off = kept.model_copy(update={"features": kept.features | {"I4": changed}})
        assert [name for name, _ in score_steps(off)] == [
            "team anchors", "rest effect", "travel effect", "baseline",
        ]  # fmt: skip
    # Altitude is the last of them, so with travel off it is rest's that is followed by the baseline.
    for change in ({"G2": {"effects": 0.0}}, {"G2": {"status": "dropped"}}):
        assert [name for name, _ in score_steps(context_games.with_effects(**change))] == [
            "team anchors", "roster adjustment", "rest effect", "baseline",
        ]  # fmt: skip
    without_altitude = context_games.with_effects(G3={"effects": 0.0})
    assert [name for name, _ in score_steps(without_altitude)] == [*STEPS[:3], "baseline"]
    # With none of them in use there is one step, the anchors, and they are the baseline.
    alone = settings(I4={"roster_weight": 0.0}, **NO_EFFECTS)
    assert [name for name, _ in score_steps(alone)] == ["baseline"]


# Rest, travel and altitude in the walk.


def test_a_planted_effect_of_rest_is_found_by_the_walk_and_shown_as_its_step(home: Path) -> None:
    # Ten weeks of a made-up season in which a team on the second night of a back-to-back scores 3
    # fewer for each 100 possessions and allows 2 more. The last three weeks are walked.
    season = context_games.made_season(home / "made")
    paths = context_games.planted(home / "NBA_SIM", season, {"is_back_to_back": (-3.0, 2.0)})
    registry = context_games.with_effects(G1={"k": BARELY})
    steps = dict(score_steps(registry))
    tired = games_with(read_registry(registry), "G1", "is_back_to_back", 1.0)
    with visit(paths) as db:
        before, after, marked = walk_each(
            db,
            date(2025, 12, 22),
            date(2026, 1, 11),
            AFTERNOON,
            [steps["roster adjustment"], steps["rest effect"], tired],
            GAME_TARGETS,
            holdout=True,
        )
    on_one = {row.game_id for row in marked.of(MARGIN)}
    assert 5 < len(on_one) < after.games and {row.projected for row in marked.of(MARGIN)} == {1.0}
    assert on_one == {
        game.game_id
        for game in season.games
        if game.game_id in {row.game_id for row in after.rows}
        and max(states["is_back_to_back"] for states in game.states.values()) == 1.0
    }
    for target in GAME_TARGETS:
        compared = compare_by_date(
            [row for row in after.of(target) if row.game_id in on_one],
            [row for row in before.of(target) if row.game_id in on_one],
            absolute_error,
        )
        assert compared is not None and compared.difference < 0 and compared.wins > 0.95
