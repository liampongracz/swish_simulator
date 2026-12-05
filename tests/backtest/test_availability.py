"""The chance of playing walked forward and scored: by log loss, against one league rate.

A week of two games is planted for the rates to be learned from, as in
``tests/features/test_availability.py``, and then a week of two games to walk.
"""

import math
from datetime import date
from pathlib import Path

import pytest
from typer.testing import CliRunner

from swish.backtest import compare_by_date, log_loss, mean, walk, walk_each
from swish.backtest.availability import chance_of_playing, league_rate
from swish.backtest.scoring import calibration
from swish.backtest.walk import AFTERNOON, AVAILABLE, MORNING, results
from swish.cli import app
from swish.common import Paths
from swish.db import visit
from swish.features import Registry, read_registry
from tests.backtest.test_baseline import run
from tests.backtest.test_walk import add_game
from tests.features.helpers import (
    LAKERS,
    NUGGETS,
    add_injury_row,
    add_player_game,
    add_roster_spell,
    eastern,
    repo_registry,
)
from tests.features.test_team_strength import settings
from tests.helpers import repo_paths

LEBRON, AUSTIN, RUI = 11, 12, 13
NIKOLA, JAMAL, AARON = 21, 22, 23
ROSTER = {LAKERS: (LEBRON, AUSTIN, RUI), NUGGETS: (NIKOLA, JAMAL, AARON)}

# The week the rates are learned from, and the week walked. 13 January 2025 is a Monday.
LEARN_FIRST, LEARN_SECOND = date(2025, 1, 7), date(2025, 1, 9)
MONDAY, WEDNESDAY, SUNDAY = date(2025, 1, 13), date(2025, 1, 15), date(2025, 1, 19)
MONDAY_GAME, WEDNESDAY_GAME = "0022400501", "0022400503"

# What the week learned from makes of each status, with a k of 4. Its 36 players at the three
# cutoffs were 5 out and never available, 7 not listed and always, and 18 with no report of whom 15
# were. 27 of the 36 were available.
K, LEAGUE = 4.0, 0.75
OUT = round((0 + K * LEAGUE) / (5 + K), 6)
NOT_LISTED = round((7 + K * LEAGUE) / (7 + K), 6)
NO_REPORT = round((15 + K * LEAGUE) / (18 + K), 6)


def box(paths: Paths, game_id: str, sat: dict[int, tuple[str, str | None]]) -> None:
    """A game's box score: every rostered player played, but for those in ``sat``."""
    for team, players in ROSTER.items():
        for player in players:
            status, reason = sat.get(player, ("played", None))
            add_player_game(paths, game_id, player, team, status=status, reason=reason)


@pytest.fixture
def paths(home: Path) -> Paths:
    """Two weeks of the 2024-25 season, three players a team.

    The week learned from is the one ``tests/features/test_availability.py`` plants. Then:

    Monday      Lakers at Denver. The 4:30 PM report has LeBron out, and he is inactive.
    Wednesday   Denver at Lakers. No report. Rui dresses and sits hurt, and Aaron sits by the
                coach's decision.
    """
    for command in (["doctor"], ["db", "migrate"], ["db", "seed"]):
        assert CliRunner().invoke(app, command).exit_code == 0
    paths = repo_paths(home)
    for team, players in ROSTER.items():
        for player in players:
            add_roster_spell(paths, player, team, eastern(date(2024, 10, 1), 12))

    first, second = "0022400460", "0022400475"
    add_game(paths, first, LEARN_FIRST, LAKERS, NUGGETS)
    early, late = eastern(LEARN_FIRST, 9, 30), eastern(LEARN_FIRST, 16, 30)
    add_injury_row(paths, early, first, LAKERS, "James, LeBron", "questionable", player_id=LEBRON)
    add_injury_row(paths, early, first, LAKERS, "Reaves, Austin", "out", player_id=AUSTIN)
    add_injury_row(paths, early, first, NUGGETS, "NOT YET SUBMITTED", "not_submitted", reason_category=None)
    add_injury_row(paths, late, first, LAKERS, "James, LeBron", "available", player_id=LEBRON)
    add_injury_row(paths, late, first, LAKERS, "Reaves, Austin", "out", player_id=AUSTIN)
    add_injury_row(paths, late, first, NUGGETS, "Jokic, Nikola", "out", player_id=NIKOLA)
    box(
        paths,
        first,
        {
            AUSTIN: ("inactive", None),
            NIKOLA: ("inactive", None),
            AARON: ("dnp_coach", "DNP - Coach's Decision"),
        },
    )
    add_game(paths, second, LEARN_SECOND, NUGGETS, LAKERS)
    box(paths, second, {AUSTIN: ("inactive", None)})

    add_game(paths, MONDAY_GAME, MONDAY, LAKERS, NUGGETS)
    add_injury_row(paths, eastern(MONDAY, 16, 30), MONDAY_GAME, LAKERS, "James, LeBron", player_id=LEBRON)
    box(paths, MONDAY_GAME, {LEBRON: ("inactive", None)})
    add_game(paths, WEDNESDAY_GAME, WEDNESDAY, NUGGETS, LAKERS)
    box(
        paths,
        WEDNESDAY_GAME,
        {
            RUI: ("dnp_coach", "DNP - Injury/Illness - Left Ankle; Sprain"),
            AARON: ("dnp_coach", "DNP - Coach's Decision"),
        },
    )
    return paths


def registry(k: float = K) -> Registry:
    return read_registry(settings(A2={"k": k}))


def test_each_rostered_player_is_given_his_statuss_chance_and_set_against_the_box_score(
    paths: Paths,
) -> None:
    with visit(paths) as db:
        walked = walk(db, MONDAY, SUNDAY, AFTERNOON, chance_of_playing(registry()), [AVAILABLE])
    assert (walked.games, walked.dates, dict(walked.missing), dict(walked.not_played)) == (2, 2, {}, {})
    assert {(row.game_id, row.player_id): (row.projected, row.actual) for row in walked.rows} == {
        # LeBron was listed as out and was inactive. Nobody else was listed.
        (MONDAY_GAME, LEBRON): (OUT, 0.0),
        (MONDAY_GAME, AUSTIN): (NOT_LISTED, 1.0),
        (MONDAY_GAME, RUI): (NOT_LISTED, 1.0),
        (MONDAY_GAME, NIKOLA): (NOT_LISTED, 1.0),
        (MONDAY_GAME, JAMAL): (NOT_LISTED, 1.0),
        (MONDAY_GAME, AARON): (NOT_LISTED, 1.0),
        # No report was printed. Rui dressed and sat hurt, so he wasn't available, and Aaron sat by
        # the coach's decision, so he was.
        (WEDNESDAY_GAME, LEBRON): (NO_REPORT, 1.0),
        (WEDNESDAY_GAME, AUSTIN): (NO_REPORT, 1.0),
        (WEDNESDAY_GAME, RUI): (NO_REPORT, 0.0),
        (WEDNESDAY_GAME, NIKOLA): (NO_REPORT, 1.0),
        (WEDNESDAY_GAME, JAMAL): (NO_REPORT, 1.0),
        (WEDNESDAY_GAME, AARON): (NO_REPORT, 1.0),
    }
    by_hand = -(
        math.log(1 - OUT) + 5 * math.log(NOT_LISTED) + 5 * math.log(NO_REPORT) + math.log(1 - NO_REPORT)
    )
    assert mean(walked.rows, log_loss) == pytest.approx(by_hand / 12)


def test_the_chance_by_status_beats_one_league_rate_given_to_everybody(paths: Paths) -> None:
    with visit(paths) as db:
        ours, league = walk_each(
            db,
            MONDAY,
            SUNDAY,
            AFTERNOON,
            [chance_of_playing(registry()), league_rate(registry())],
            [AVAILABLE],
        )
    assert {row.projected for row in league.rows} == {LEAGUE} and len(league.rows) == 12
    # Ten were available and two weren't.
    by_hand = -(10 * math.log(LEAGUE) + 2 * math.log(1 - LEAGUE)) / 12
    assert mean(league.rows, log_loss) == pytest.approx(by_hand)
    compared = compare_by_date(ours.rows, league.rows, log_loss)
    assert compared is not None and compared.rows == 12 and compared.difference < 0


def test_a_morning_walk_gives_the_chance_of_the_status_known_that_morning(paths: Paths) -> None:
    # Monday's report was printed at 4:30 PM, so at 10:00 AM nobody had one.
    with visit(paths) as db:
        walked = walk(db, MONDAY, MONDAY, MORNING, chance_of_playing(registry()), [AVAILABLE])
    assert {row.projected for row in walked.rows} == {NO_REPORT}


def test_a_player_who_joined_late_or_had_left_is_counted_and_not_scored(paths: Paths) -> None:
    # One joined Denver at 6:00 PM on Monday and played. Another was on the Lakers' roster all
    # season and is on neither list of either game.
    add_roster_spell(paths, 24, NUGGETS, eastern(MONDAY, 18))
    add_player_game(paths, MONDAY_GAME, 24, NUGGETS)
    add_roster_spell(paths, 14, LAKERS, eastern(date(2024, 10, 1), 12))
    with visit(paths) as db:
        walked = walk(db, MONDAY, MONDAY, AFTERNOON, chance_of_playing(registry()), [AVAILABLE])
    assert {row.player_id for row in walked.rows} == {LEBRON, AUSTIN, RUI, NIKOLA, JAMAL, AARON}
    assert (walked.missing[AVAILABLE], walked.not_played[AVAILABLE]) == (1, 1)


def test_whether_a_player_was_available_is_read_for_everyone_on_a_list(paths: Paths) -> None:
    with visit(paths) as db:
        happened = results(db, [WEDNESDAY_GAME], [AVAILABLE])
    assert happened == {
        (WEDNESDAY_GAME, AVAILABLE, LEBRON): (LAKERS, 1.0),
        (WEDNESDAY_GAME, AVAILABLE, AUSTIN): (LAKERS, 1.0),
        (WEDNESDAY_GAME, AVAILABLE, RUI): (LAKERS, 0.0),
        (WEDNESDAY_GAME, AVAILABLE, NIKOLA): (NUGGETS, 1.0),
        (WEDNESDAY_GAME, AVAILABLE, JAMAL): (NUGGETS, 1.0),
        (WEDNESDAY_GAME, AVAILABLE, AARON): (NUGGETS, 1.0),
    }


def test_the_availability_command_scores_the_chance_and_shows_its_calibration(paths: Paths) -> None:
    run("db", "copy")
    registered = read_registry(repo_registry())
    with visit(paths) as db:
        ours, league = walk_each(
            db,
            MONDAY,
            SUNDAY,
            AFTERNOON,
            [chance_of_playing(registered), league_rate(registered)],
            [AVAILABLE],
        )
    compared = compare_by_date(ours.rows, league.rows, log_loss)
    assert compared is not None
    lines = run("backtest", "availability", "--from", "2025-01-13", "--to", "2025-01-19").splitlines()
    given = sum(row.projected for row in ours.rows) / 12
    assert lines[:6] == [
        "Walked 2025-01-13 to 2025-01-19 at the afternoon cutoff: 2 games on 2 dates, with feature set "
        f"{registered.feature_set_id}.",
        "Available, for each rostered player on his team's list in the box score:",
        f"  by status            12 projected. Log loss {mean(ours.rows, log_loss):.4f}. The mean chance "
        f"given was {given:.1%}, and 83.3% were available.",
        # Ten of the twelve were available, and everybody was given 27 in 36.
        "  one league rate      12 projected. Log loss 0.4708. The mean chance given was 75.0%, and 83.3% "
        "were available.",
        f"  The chance by status against one league rate, on the 12 both projected: "
        f"{compared.difference:+.4f} ({compared.low:+.4f} to {compared.high:+.4f} in 90% of resamples of "
        f"the dates). Better in {compared.wins:.1%} of them.",
        "  0 players on a list were given no chance, as one who joined his team after the cutoff is. 0 on a "
        "roster were on neither list, and are left out.",
    ]
    assert lines[6] == "The chance given, against how often those players were available:"
    assert lines[7].split() == ["chance", "players", "mean", "chance", "available"]
    bands = calibration(ours.rows)
    assert len(lines) == 8 + len(bands)
    assert sum(int(line.split()[3]) for line in lines[8:]) == 12


def test_the_availability_command_says_plainly_what_it_cannot_do(paths: Paths) -> None:
    run("db", "copy")
    message = run("backtest", "availability", "--from", "2025-03-01", "--to", "2025-03-07", code=1)
    assert "No finished regular season game from 2025-03-01 to 2025-03-07 is in the database." in message
    message = run(
        "backtest", "availability", "--from", "2025-01-13", "--to", "2025-01-19", "--run", "noon", code=1
    )
    assert "There is no noon run." in message
