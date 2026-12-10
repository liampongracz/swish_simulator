"""The projected five walked forward and scored against the five who started each team's last game."""

from collections.abc import Iterator, Sequence
from datetime import date
from pathlib import Path

import pytest
from typer.testing import CliRunner

from swish.backtest import Scored, absolute_error, compare_by_date, squared_error, walk_each
from swish.backtest.availability import regulars
from swish.backtest.scoring import calibration
from swish.backtest.starters import (
    FIVE,
    Misses,
    fives,
    last_games_five,
    misses,
    not_all,
    posted_five,
    projected_five,
)
from swish.backtest.walk import (
    AFTERNOON,
    AVAILABLE,
    ENTERED,
    PRE_TIP,
    STARTED,
    Projection,
    Unscored,
    results,
    walk,
)
from swish.cli import app
from swish.common import Paths
from swish.db import visit
from swish.features import Game, read_registry
from swish.features.availability import SWITCHES
from swish.features.known import Known
from tests.backtest.test_baseline import run
from tests.backtest.test_walk import add_game
from tests.features.helpers import (
    LAKERS,
    NUGGETS,
    add_injury_row,
    add_lineup_row,
    add_player_game,
    add_roster_spell,
    eastern,
    repo_registry,
)
from tests.features.test_team_strength import settings
from tests.helpers import repo_paths

# Six players a team. The first five of each start, and the sixth comes off the bench.
LAKERS_SIX, NUGGETS_SIX = (11, 12, 13, 14, 15, 16), (21, 22, 23, 24, 25, 26)
ROSTER = {LAKERS: LAKERS_SIX, NUGGETS: NUGGETS_SIX}
FIFTH, SIXTH, DENVERS_FIFTH, DENVERS_SIXTH = 15, 16, 25, 26
MONDAY, WEDNESDAY, SUNDAY = date(2025, 1, 13), date(2025, 1, 15), date(2025, 1, 19)
MONDAY_GAME, WEDNESDAY_GAME = "0022400501", "0022400503"
OUT, BENCH = "out", "bench"


def box(paths: Paths, game_id: str, change: dict[int, str]) -> None:
    """A game's box score. Each team's first five start and its sixth comes off the bench, but for
    those in ``change``: ``OUT`` is inactive, ``BENCH`` comes off the bench, and anything else starts."""
    for team, players in ROSTER.items():
        for place, player in enumerate(players):
            what = change.get(player)
            if what == OUT:
                add_player_game(paths, game_id, player, team, status="inactive")
            else:
                starts = what != BENCH and (what is not None or place < 5)
                add_player_game(paths, game_id, player, team, starter=starts)


@pytest.fixture
def paths(home: Path) -> Paths:
    """Three weeks of the 2024-25 season, six players a team.

    3 January   Everyone plays, and each team's first five start.
    5 January   The Lakers' fifth starter is reported out and is inactive. Their sixth man starts.
    7, 9        As on the 3rd.
    Monday      The 4:30 PM report has the Lakers' fifth starter out again. Their sixth man starts.
    Wednesday   He is back and starts. Denver's sixth man starts for its fifth starter, who comes off
                the bench with nothing reported.
    """
    for command in (["doctor"], ["db", "migrate"], ["db", "seed"]):
        assert CliRunner().invoke(app, command).exit_code == 0
    paths = repo_paths(home)
    for team, players in ROSTER.items():
        for player in players:
            add_roster_spell(paths, player, team, eastern(date(2024, 10, 1), 12))
    stood_in = {FIFTH: OUT, SIXTH: "starts"}
    for game_id, day, change in (
        ("0022400440", date(2025, 1, 3), {}),
        ("0022400450", date(2025, 1, 5), stood_in),
        ("0022400460", date(2025, 1, 7), {}),
        ("0022400475", date(2025, 1, 9), {}),
        (MONDAY_GAME, MONDAY, stood_in),
        (WEDNESDAY_GAME, WEDNESDAY, {DENVERS_FIFTH: BENCH, DENVERS_SIXTH: "starts"}),
    ):
        add_game(paths, game_id, day, LAKERS, NUGGETS)
        if change is stood_in:
            for hour, minute in ((9, 30), (16, 30)):
                add_injury_row(
                    paths, eastern(day, hour, minute), game_id, LAKERS, "Fifth, Lakers", player_id=FIFTH
                )
        box(paths, game_id, change)
    return paths


def five_of(rows: list[Scored], game_id: str, team_id: int) -> set[int | None]:
    return {
        row.player_id for row in rows if (row.game_id, row.team_id, row.group) == (game_id, team_id, FIVE)
    }


def right(scored: list[Scored]) -> dict[tuple[str, int | None], float]:
    """How many of each team's five started, from the rows ``fives`` makes."""
    return {(row.game_id, row.team_id): row.projected for row in scored}


def test_who_started_is_read_for_everyone_on_a_list(paths: Paths) -> None:
    with visit(paths) as db:
        happened = results(db, [MONDAY_GAME], [STARTED])
    lakers = {player: happened[MONDAY_GAME, STARTED, player] for player in LAKERS_SIX}
    # The fifth starter was inactive, which is not starting, and the sixth man started.
    assert lakers == {
        11: (LAKERS, 1.0),
        12: (LAKERS, 1.0),
        13: (LAKERS, 1.0),
        14: (LAKERS, 1.0),
        FIFTH: (LAKERS, 0.0),
        SIXTH: (LAKERS, 1.0),
    }
    assert happened[MONDAY_GAME, STARTED, DENVERS_SIXTH] == (NUGGETS, 0.0)


def test_the_last_games_five_are_the_starters_of_the_teams_game_before(paths: Paths) -> None:
    with visit(paths) as db:
        [walked] = walk_each(db, MONDAY, SUNDAY, AFTERNOON, [last_games_five], [STARTED])
    rows = walked.of(STARTED)
    # Monday's reference is the five of the 9th, and Wednesday's the five who started on Monday.
    assert five_of(rows, MONDAY_GAME, LAKERS) == {11, 12, 13, 14, FIFTH}
    assert five_of(rows, WEDNESDAY_GAME, LAKERS) == {11, 12, 13, 14, SIXTH}
    assert five_of(rows, WEDNESDAY_GAME, NUGGETS) == {21, 22, 23, 24, DENVERS_FIFTH}
    assert all(row.projected == 1.0 for row in rows)
    # Four teams: the Lakers' five were one wrong both nights, and Denver's on Wednesday.
    scored = fives(rows)
    assert right(scored) == {
        (MONDAY_GAME, LAKERS): 4.0,
        (MONDAY_GAME, NUGGETS): 5.0,
        (WEDNESDAY_GAME, LAKERS): 4.0,
        (WEDNESDAY_GAME, NUGGETS): 4.0,
    }
    assert all(row.actual == 5.0 and row.player_id is None for row in scored)
    # Rows come by game and then by team, and Denver's number is the lower.
    assert [not_all(row) for row in scored] == [0.0, 1.0, 1.0, 1.0]
    assert [absolute_error(row) for row in scored] == [0.0, 1.0, 1.0, 1.0]


def test_the_projected_five_put_the_stand_in_for_a_starter_who_is_out(paths: Paths) -> None:
    # The chance of playing as the status's own rate, hardly pulled: nobody reported out on the 5th
    # was available, so one reported out is given next to no chance.
    registry = read_registry(settings(A2={"k": 1e-6} | dict.fromkeys(SWITCHES, 0.0)))
    with visit(paths) as db:
        [walked] = walk_each(db, MONDAY, SUNDAY, AFTERNOON, [projected_five(registry)], [STARTED])
    rows = walked.of(STARTED)
    # Monday: the fifth starter is out, and the sixth man started the game he missed on the 5th.
    assert five_of(rows, MONDAY_GAME, LAKERS) == {11, 12, 13, 14, SIXTH}
    # Wednesday: he is back with nothing reported. Denver's change of starter couldn't be known.
    assert five_of(rows, WEDNESDAY_GAME, LAKERS) == {11, 12, 13, 14, FIFTH}
    assert five_of(rows, WEDNESDAY_GAME, NUGGETS) == {21, 22, 23, 24, DENVERS_FIFTH}
    assert right(fives(rows)) == {
        (MONDAY_GAME, LAKERS): 5.0,
        (MONDAY_GAME, NUGGETS): 5.0,
        (WEDNESDAY_GAME, LAKERS): 5.0,
        (WEDNESDAY_GAME, NUGGETS): 4.0,
    }
    # Every rostered player has a chance of starting, which is his chance if he plays times his
    # chance of playing.
    monday = {row.player_id: row for row in rows if (row.game_id, row.team_id) == (MONDAY_GAME, LAKERS)}
    assert set(monday) == set(LAKERS_SIX)
    assert monday[11].projected == pytest.approx(1.0, abs=1e-3)
    assert monday[FIFTH].projected == pytest.approx(0.0, abs=1e-3)
    assert monday[SIXTH].projected == pytest.approx(1.0, abs=1e-3)


def test_at_the_registrys_own_pull_two_reports_of_out_are_too_few_to_bench_a_starter(paths: Paths) -> None:
    registry = read_registry(repo_registry())
    with visit(paths) as db:
        [walked] = walk_each(db, MONDAY, SUNDAY, AFTERNOON, [projected_five(registry)], [STARTED])
    rows = walked.of(STARTED)
    monday = {row.player_id: row for row in rows if (row.game_id, row.team_id) == (MONDAY_GAME, LAKERS)}
    # One game's reports hardly move the chance of playing from the league's, so the fifth starter is
    # still the likelier to start. His chance of starting and the sixth man's are of the one place.
    assert 0.5 < monday[FIFTH].projected < 0.9
    assert monday[FIFTH].projected + monday[SIXTH].projected == pytest.approx(1.0, abs=0.01)
    assert five_of(rows, MONDAY_GAME, LAKERS) == {11, 12, 13, 14, FIFTH}
    assert monday[FIFTH].group == FIVE and monday[SIXTH].group is None


def test_at_the_pre_tip_run_a_confirmed_five_replaces_the_projected_five(paths: Paths) -> None:
    # Denver confirms Wednesday's five 22 minutes before the tip, with its sixth man in for its fifth.
    for player in NUGGETS_SIX:
        add_lineup_row(
            paths, eastern(WEDNESDAY, 19, 8), WEDNESDAY_GAME, NUGGETS, player, "confirmed",
            starter=player != DENVERS_FIFTH, active=True,
        )  # fmt: skip
    registry = read_registry(repo_registry())
    with visit(paths) as db:
        [early] = walk_each(db, MONDAY, SUNDAY, AFTERNOON, [projected_five(registry)], [STARTED])
        [late] = walk_each(db, MONDAY, SUNDAY, PRE_TIP, [projected_five(registry)], [STARTED])
    assert five_of(early.of(STARTED), WEDNESDAY_GAME, NUGGETS) == {21, 22, 23, 24, DENVERS_FIFTH}
    assert five_of(late.of(STARTED), WEDNESDAY_GAME, NUGGETS) == {21, 22, 23, 24, DENVERS_SIXTH}
    assert right(fives(late.of(STARTED)))[WEDNESDAY_GAME, NUGGETS] == 5.0
    # Each of the five is sure to start, and the one left out is sure not to.
    denver = {
        row.player_id: row.projected
        for row in late.of(STARTED)
        if (row.game_id, row.team_id) == (WEDNESDAY_GAME, NUGGETS)
    }
    assert denver == dict.fromkeys((21, 22, 23, 24, DENVERS_SIXTH), 1.0) | {DENVERS_FIFTH: 0.0}
    # The Lakers have confirmed nothing, and their five is projected as before.
    assert five_of(late.of(STARTED), WEDNESDAY_GAME, LAKERS) == five_of(
        early.of(STARTED), WEDNESDAY_GAME, LAKERS
    )


def test_the_five_a_team_had_posted_by_the_cutoff_are_scored_beside_the_baselines(paths: Paths) -> None:
    # On Monday morning the Lakers are expected to start their usual five, and their fifth is out.
    for player in LAKERS_SIX[:5]:
        add_lineup_row(paths, eastern(MONDAY, 9), MONDAY_GAME, LAKERS, player)
    # Denver confirms Wednesday's five before the tip.
    for player in NUGGETS_SIX:
        add_lineup_row(
            paths, eastern(WEDNESDAY, 19, 8), WEDNESDAY_GAME, NUGGETS, player, "confirmed",
            starter=player != DENVERS_FIFTH, active=True,
        )  # fmt: skip
    registry = read_registry(repo_registry())
    with visit(paths) as db:
        [early] = walk_each(db, MONDAY, SUNDAY, AFTERNOON, [posted_five(registry)], [STARTED])
        [late] = walk_each(db, MONDAY, SUNDAY, PRE_TIP, [posted_five(registry)], [STARTED])
    assert five_of(early.of(STARTED), MONDAY_GAME, LAKERS) == {11, 12, 13, 14, FIFTH}
    assert right(fives(early.of(STARTED))) == {(MONDAY_GAME, LAKERS): 4.0}
    assert right(fives(late.of(STARTED))) == {(MONDAY_GAME, LAKERS): 4.0, (WEDNESDAY_GAME, NUGGETS): 5.0}
    run("db", "copy")
    lines = run(
        "backtest", "starters", "--from", "2025-01-13", "--to", "2025-01-19", "--run", "pre_tip"
    ).splitlines()
    assert lines[0].startswith("Walked 2025-01-13 to 2025-01-19 at the pre-tip cutoff: 2 games on 2 dates")
    assert lines[6] == (
        f"  {'the posted five':<18}     2 teams. 4.500 of the five started on average, and all five for "
        "50.0% of the teams."
    )
    assert lines[7].startswith("  The baseline against the posted five, on the 2 both projected: +0.000")
    assert lines[9] == "What became of the players each named who didn't start:"
    # With nothing posted, as at any cutoff of a past season, the lines are left out.
    afternoon = run("backtest", "starters", "--from", "2025-01-15", "--to", "2025-01-19").splitlines()
    assert not any("the posted five" in line for line in afternoon)


def test_the_starters_command_scores_the_projected_five_against_the_last_games(paths: Paths) -> None:
    run("db", "copy")
    registry = read_registry(repo_registry())
    with visit(paths) as db:
        reference, ours, usual = walk_each(
            db,
            MONDAY,
            SUNDAY,
            AFTERNOON,
            [last_games_five, projected_five(registry), regulars(registry)],
            [STARTED, AVAILABLE],
        )
    theirs, mine = fives(reference.of(STARTED)), fives(ours.of(STARTED))
    wrong, whole = compare_by_date(mine, theirs, absolute_error), compare_by_date(mine, theirs, not_all)
    assert wrong is not None and whole is not None
    lines = run("backtest", "starters", "--from", "2025-01-13", "--to", "2025-01-19").splitlines()
    assert lines[:4] == [
        "Walked 2025-01-13 to 2025-01-19 at the afternoon cutoff: 2 games on 2 dates, with feature set "
        f"{registry.feature_set_id}.",
        "Starters, for each team in each game:",
        "  last game's five       4 teams. 4.250 of the five started on average, and all five for 25.0% "
        "of the teams.",
        "  the baseline           4 teams. 4.500 of the five started on average, and all five for 50.0% "
        "of the teams.",
    ]
    # The baseline has the Lakers' five right on Wednesday, where their last game's five had the
    # stand-in: one starter fewer wrong over four teams, and one more team with the whole five right.
    assert (wrong.difference, whole.difference) == (-0.25, -0.25)
    assert lines[4].startswith("  The baseline against last game's five, on the 4 both projected: -0.250 (")
    assert lines[5].startswith("    In the share of teams without the whole five right: -0.250 (")
    # The Lakers were missing their fifth starter, a regular, on Monday.
    assert {(row.game_id, row.team_id) for row in usual.of(AVAILABLE) if not row.actual} == {
        (MONDAY_GAME, LAKERS)
    }
    # The Lakers' fifth starter was out on Monday, and each named one who came off the bench on
    # Wednesday: the Lakers' stand-in for last game's five, and Denver's fifth starter for both.
    assert lines[6:9] == [
        "What became of the players each named who didn't start:",
        "  last game's five       3 didn't start. 1 weren't available, 0 dressed and sat, 2 came off the "
        "bench and 0 were on no list.",
        "  the baseline           2 didn't start. 1 weren't available, 0 dressed and sat, 1 came off the "
        "bench and 0 were on no list.",
    ]
    assert lines[9:12] == [
        "The same, for the 1 times a team was missing a regular. A regular had averaged 20 minutes or "
        "more in the season's games he played:",
        "  last game's five       1 teams. 4.000 of the five started on average, and all five for 0.0% "
        "of the teams.",
        "  the baseline           1 teams. 4.000 of the five started on average, and all five for 0.0% "
        "of the teams.",
    ]
    place = lines.index("The baseline's chance of starting, against how often those players started:")
    assert lines[place + 1] == f"  {'chance':<16}{'players':>9}{'mean chance':>14}{'started':>12}"
    bands = calibration(ours.of(STARTED))
    assert len(lines) == place + 2 + len(bands)
    assert sum(band.rows for band in bands) == 24
    last = bands[-1]
    span = f"{last.low:.0%} to {last.high:.0%}"
    assert lines[-1] == f"  {span:<16}{last.rows:>9,}{last.given:>14.1%}{last.happened:>12.1%}"


def test_the_starters_command_says_plainly_what_it_cannot_do(paths: Paths) -> None:
    run("db", "copy")
    none = run("backtest", "starters", "--from", "2025-02-01", "--to", "2025-02-02", code=1)
    assert "No finished regular season game from 2025-02-01 to 2025-02-02 is in the database." in none


def test_the_tune_command_can_list_a_features_settings_by_the_chance_of_starting(paths: Paths) -> None:
    run("db", "copy")
    lines = run(
        "backtest", "tune", "B2", "--from", "2025-01-13", "--to", "2025-01-19", "--by", "started",
        "--half-life", "1,5",
    ).splitlines()  # fmt: skip
    assert lines[:3] == [
        "Tried 2 settings of B2 over 2025-01-13 to 2025-01-19 at the afternoon cutoff: 2 games on 2 dates.",
        "The chance of starting's mean squared error under each, the best on the started first:",
        f"  {'half_life_games':>18}{'started':>18}",
    ]
    assert sorted(line.split()[0] for line in lines[3:5]) == ["1", "5"]
    assert sum(line.endswith("the registry's") for line in lines[3:5]) == 1
    # By anything else it says what it can list by.
    wrong = run(
        "backtest", "tune", "B2", "--from", "2025-01-13", "--to", "2025-01-19", "--by", "fives", code=1
    )
    assert "by five, by entered or by a box score statistic such as points, not by fives." in wrong


def test_the_tune_command_can_list_a_features_settings_by_the_five(paths: Paths) -> None:
    run("db", "copy")
    lines = run(
        "backtest", "tune", "B2", "--from", "2025-01-13", "--to", "2025-01-19", "--by", "five",
        "--half-life", "1,5",
    ).splitlines()  # fmt: skip
    assert lines[1:3] == [
        "The starters wrong in a team's projected five under each, the best on the five first:",
        f"  {'half_life_games':>18}{'five':>18}",
    ]
    # At the registry's half-life two of the four teams had one starter wrong.
    [registered] = [line for line in lines[3:5] if line.endswith("the registry's")]
    assert registered.split()[:2] == ["1", "0.500"]


def test_the_misses_are_sorted_by_what_became_of_the_player() -> None:
    def row(target: str, player: int, actual: float, group: str | None = None) -> Scored:
        return Scored(MONDAY, MONDAY_GAME, target, LAKERS, player, 1.0, actual, group)

    # Five named: one started, one was out, one dressed and sat, one came off the bench, and the
    # fifth, on no list, has no row.
    named = [row(STARTED, 11, 1.0, FIVE), *(row(STARTED, player, 0.0, FIVE) for player in (12, 13, 14))]
    named.append(row(STARTED, 16, 1.0))
    # What happened is read as the walk reads it, for everyone on a list in the box score.
    happened: dict[tuple[str, str, int | None], tuple[int | None, float]] = {
        (MONDAY_GAME, AVAILABLE, 12): (LAKERS, 0.0),
        (MONDAY_GAME, AVAILABLE, 13): (LAKERS, 1.0),
        (MONDAY_GAME, AVAILABLE, 14): (LAKERS, 1.0),
        (MONDAY_GAME, ENTERED, 13): (LAKERS, 0.0),
        (MONDAY_GAME, ENTERED, 14): (LAKERS, 1.0),
    }
    unscored = [Unscored(MONDAY, MONDAY_GAME, STARTED, LAKERS, 15, 1.0, FIVE)]
    assert misses(named, happened, unscored) == Misses(out=1, sat=1, bench=1, unlisted=1)
    assert misses(named, happened, unscored).all == 4
    # A team named with no row at all had five more on no list.
    gone = [Unscored(MONDAY, MONDAY_GAME, STARTED, NUGGETS, player, 1.0, FIVE) for player in NUGGETS_SIX[:5]]
    assert misses(named, happened, [*unscored, *gone]) == Misses(out=1, sat=1, bench=1, unlisted=6)


def test_a_player_named_for_one_team_who_starts_for_the_other_counts_for_neither(paths: Paths) -> None:
    # On Friday the Lakers' first starter has been traded to Denver, and starts for it in the place
    # of Denver's sixth man. The Lakers' sixth man starts in his.
    friday, friday_game = date(2025, 1, 17), "0022400520"
    add_game(paths, friday_game, friday, LAKERS, NUGGETS)
    for player in LAKERS_SIX[1:]:
        add_player_game(paths, friday_game, player, LAKERS, starter=True)
    for player in (11, *NUGGETS_SIX):
        add_player_game(paths, friday_game, player, NUGGETS, starter=player != DENVERS_SIXTH)
    with visit(paths) as db:
        walked = walk(db, friday, friday, AFTERNOON, last_games_five, [STARTED])
    # Wednesday's fives are named: the Lakers' with him in it, and Denver's with its sixth man. Four
    # of each started. Before the review his start was counted for Denver, as a fifth.
    assert right(fives(walked.of(STARTED), walked.unscored)) == {
        (friday_game, LAKERS): 4.0,
        (friday_game, NUGGETS): 4.0,
    }
    assert walked.unscored == [Unscored(friday, friday_game, STARTED, LAKERS, 11, 1.0, FIVE)]
    assert 11 not in {row.player_id for row in walked.rows}
    # His start for Denver is a result nobody projected.
    assert (walked.missing[STARTED], walked.not_played[STARTED]) == (3, 1)


def test_a_team_none_of_whose_five_were_on_its_list_got_none_right(paths: Paths) -> None:
    def strangers(known: Known, games: Sequence[Game]) -> Iterator[Projection]:
        for game in games:
            for player in range(91, 96):
                yield Projection(game.game_id, STARTED, 1.0, player, FIVE, LAKERS)

    with visit(paths) as db:
        walked = walk(db, MONDAY, MONDAY, AFTERNOON, strangers, [STARTED])
    assert walked.rows == [] and len(walked.unscored) == 5
    # With no row the team was left out before the review, which flattered the mean.
    assert fives(walked.rows) == []
    assert fives(walked.rows, walked.unscored) == [
        Scored(MONDAY, MONDAY_GAME, STARTED, LAKERS, None, 0.0, 5.0)
    ]


def test_squared_error_is_the_square_of_the_miss() -> None:
    row = Scored(MONDAY, MONDAY_GAME, STARTED, LAKERS, 11, 0.7, 1.0)
    assert squared_error(row) == pytest.approx(0.09)
