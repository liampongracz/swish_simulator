"""The baseline's ranges walked forward, and how often they held what happened."""

from datetime import date
from pathlib import Path

import pytest
from typer.testing import CliRunner

from swish.backtest import Scored, ranges, walk_each
from swish.backtest.ranges import (
    PARTS,
    Coverage,
    coverage,
    end_names,
    ends_and_parts,
    ends_given_minutes,
    held,
    minutes_played,
    range_ends,
    thirds,
)
from swish.backtest.stats import STAT_TARGETS
from swish.backtest.walk import AFTERNOON, MINUTES, PLAYER_TARGETS
from swish.cli import app
from swish.common import Paths
from swish.db import visit
from swish.features import Context, build_context, read_registry
from swish.features.known import Known
from swish.models import Made, PlayerRanges, player_ranges
from swish.models.ranges import count_chances, middle
from tests.backtest.test_baseline import run
from tests.backtest.test_stats import BOX, NEW, ROSTER
from tests.backtest.test_walk import add_game
from tests.features.helpers import LAKERS, NUGGETS, add_box_line, add_roster_spell, eastern, repo_registry
from tests.helpers import repo_paths

MONDAY, WEDNESDAY, SUNDAY = date(2025, 1, 13), date(2025, 1, 15), date(2025, 1, 19)
MONDAY_GAME, WEDNESDAY_GAME = "0022400501", "0022400503"
WEEK = ("--from", "2025-01-13", "--to", "2025-01-19")


@pytest.fixture
def paths(home: Path) -> Paths:
    """A game of last March, twelve from the 2nd of December on every third day, and one on Monday
    and one on Wednesday of the week walked. Three players a team, each playing 28 minutes and then
    32 by turns, and doing in each what ``BOX`` says of him."""
    for command in (["doctor"], ["db", "migrate"], ["db", "seed"]):
        assert CliRunner().invoke(app, command).exit_code == 0
    paths = repo_paths(home)
    for team, players in ROSTER.items():
        for player in players:
            add_roster_spell(paths, player, team, eastern(date(2023, 10, 1), 12))
    games = [("0022300900", date(2024, 3, 5))]
    games += [
        (f"00224003{place:02d}", date.fromordinal(date(2024, 12, 2).toordinal() + 3 * place))
        for place in range(12)
    ]
    games += [(MONDAY_GAME, MONDAY), (WEDNESDAY_GAME, WEDNESDAY)]
    for place, (game_id, day) in enumerate(games):
        add_game(paths, game_id, day, LAKERS, NUGGETS, season=2023 if place == 0 else 2024)
        for team, players in ROSTER.items():
            for player in players:
                if place == 0 and player in NEW:
                    continue
                points, rebounds, assists, threes, steals, blocks, turnovers = BOX[player]
                add_box_line(
                    paths, game_id, player, team, 28 if place % 2 else 32,
                    points=points, rebounds=rebounds, assists=assists, threes=threes, steals=steals,
                    blocks=blocks, turnovers=turnovers,
                )  # fmt: skip
    return paths


def test_a_result_is_inside_a_range_below_it_or_above_it() -> None:
    # Minutes are inside or not, the ends counted in.
    assert held(25.0, 35.0, 30.0, whole=False) == (1.0, 0.0, 0.0)
    assert held(25.0, 35.0, 35.0, whole=False) == (1.0, 0.0, 0.0)
    assert held(25.0, 35.0, 24.9, whole=False) == (0.0, 1.0, 0.0)
    assert held(25.0, 35.0, 36.0, whole=False) == (0.0, 0.0, 1.0)
    # A count is spread from half below it to half above. A 2 against a range from 1.75 to 4.5 is
    # three quarters inside and a quarter below.
    assert held(1.75, 4.5, 2.0, whole=True) == (0.75, 0.25, 0.0)
    assert held(1.75, 4.5, 3.0, whole=True) == (1.0, 0.0, 0.0)
    assert held(1.75, 4.5, 5.0, whole=True) == (0.0, 0.0, 1.0)
    assert held(1.75, 4.5, 1.0, whole=True) == (0.0, 1.0, 0.0)
    # A range narrower than one count holds only part of the count it is in.
    assert held(-0.25, 0.25, 0.0, whole=True) == (0.5, 0.25, 0.25)


def test_coverage_is_the_share_of_results_inside_a_range_on_those_with_both_ends() -> None:
    def rows(*ends: tuple[int, float, float]) -> list[Scored]:
        return [
            Scored(MONDAY, MONDAY_GAME, "points", LAKERS, player, projected, actual)
            for player, projected, actual in ends
        ]

    lows = rows((11, 1.75, 2.0), (12, 1.75, 5.0), (13, 0.0, 9.0))
    highs = rows((11, 4.5, 2.0), (12, 4.5, 5.0))
    assert coverage(lows, highs, "points") == Coverage(2, 0.375, 0.125, 0.5)
    assert coverage(lows, [], "points") is None
    assert end_names() == ("low_50", "high_50", "low_80", "high_80")


def test_the_ends_walked_are_the_models_for_each_games_context(paths: Paths) -> None:
    registry = read_registry(repo_registry())
    with visit(paths) as db:
        ends = walk_each(db, MONDAY, SUNDAY, AFTERNOON, range_ends(registry), PLAYER_TARGETS)
        context = build_context(db, paths, registry, WEDNESDAY_GAME, eastern(WEDNESDAY, 17), cached=False)
    made = {player.player_id: player for player in player_ranges(context)}
    for (share, side), walked in zip([(0.5, 0), (0.5, 1), (0.8, 0), (0.8, 1)], ends, strict=True):
        assert (walked.games, walked.dates) == (2, 2)
        wednesday = {
            (row.player_id, row.target): row.projected for row in walked.rows if row.game_id == WEDNESDAY_GAME
        }
        assert wednesday == {
            (player_id, target): (player.middle(target, share) or ())[side]
            for player_id, player in made.items()
            for target in PLAYER_TARGETS
        }
        # Minutes and seven statistics for six players in each of two games.
        assert len(walked.rows) == 2 * 6 * 8
    # Everyone has been playing 28 or 32 minutes by turns, two or so off the mean of his last five
    # either way, and the registry counts nine tenths of a miss.
    misses = made[11].misses
    assert misses is not None and -0.9 * 4 < misses[0] < -1.5 and 1.5 < misses[-1] < 0.9 * 4


def test_the_ranges_read_are_kept_by_the_reader_for_the_games_it_was_asked(
    paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    read: list[str] = []

    def counted(context: Context) -> list[PlayerRanges]:
        read.append(context.game.game_id)
        return player_ranges(context)

    monkeypatch.setattr(ranges, "player_ranges", counted)
    ends = range_ends(read_registry(repo_registry()))
    with visit(paths) as db:
        with Known(db, eastern(MONDAY, 17)) as known:
            monday, wednesday = known.game(MONDAY_GAME), known.game(WEDNESDAY_GAME)
            # The four ends share one reading of a game.
            first = [{projection.game_id for projection in end(known, [monday])} for end in ends]
            assert first == [{MONDAY_GAME}] * 4 and read == [MONDAY_GAME]
            # Other games of the same reader are read for themselves. Before the review the
            # reading was kept by the reader's place in memory alone, and this gave Monday's.
            assert {projection.game_id for projection in ends[0](known, [wednesday])} == {WEDNESDAY_GAME}
        # And another reader reads again, as its cutoff is another.
        with Known(db, eastern(WEDNESDAY, 17)) as later:
            assert {projection.game_id for projection in ends[0](later, [wednesday])} == {WEDNESDAY_GAME}
    assert read == [MONDAY_GAME, WEDNESDAY_GAME, WEDNESDAY_GAME]


def test_the_ranges_command_says_how_often_each_range_held_what_happened(paths: Paths) -> None:
    run("db", "copy")
    lines = run("backtest", "ranges", *WEEK).splitlines()
    registry = read_registry(repo_registry())
    assert lines[0] == (
        "Walked 2025-01-13 to 2025-01-19 at the afternoon cutoff: 2 games on 2 dates, with feature set "
        f"{registry.feature_set_id}."
    )
    assert lines[1].startswith("How often each range held what happened, for each player who played.")
    assert lines[2].split() == [
        "statistic", "projected", "in", "the", "50%", "below", "above", "in", "the", "80%", "below", "above",
    ]  # fmt: skip
    assert [line.split()[0] for line in lines[3:11]] == list(PLAYER_TARGETS)
    with visit(paths) as db:
        low, high, wide_low, wide_high = walk_each(
            db, MONDAY, SUNDAY, AFTERNOON, range_ends(registry), PLAYER_TARGETS
        )
    for line, target in zip(lines[3:11], PLAYER_TARGETS, strict=True):
        half, wide = (
            coverage(low.of(target), high.of(target), target),
            coverage(wide_low.of(target), wide_high.of(target), target),
        )
        assert half is not None and wide is not None
        assert line.split() == [
            target, "12",
            f"{half.inside:.1%}", f"{half.below:.1%}", f"{half.above:.1%}",
            f"{wide.inside:.1%}", f"{wide.below:.1%}", f"{wide.above:.1%}",
        ]  # fmt: skip
    # Everyone did just what he always does, so every count is inside its wider range.
    points = coverage(wide_low.of("points"), wide_high.of("points"), "points")
    assert points is not None and points.inside > 0.9
    assert coverage(low.of(MINUTES), high.of(MINUTES), MINUTES) is not None
    assert lines[11] == (
        "The same, for the 0 times players in their first five games back from an absence of three "
        "games or more played:"
    )
    assert lines[12] == "  None in these games."
    assert lines[13] == "The same, for the 4 times players with no game of an earlier season played:"
    assert lines[15].split()[:2] == ["minutes", "4"]
    # Then each count's ranges given the minutes played, and both kinds of range by thirds.
    assert lines[23].startswith("Each count's ranges had the minutes each player went on to play been known")
    assert [line.split()[0] for line in lines[25:32]] == list(STAT_TARGETS)
    assert lines[32].startswith("By how many the baseline expected of a player, for the lowest third")
    # The minutes first, by thirds of the minutes, and then each statistic.
    assert [line.split()[:2] for line in lines[34:43]] == [
        ["minutes,", "lowest"], ["minutes,", "middle"], ["minutes,", "highest"],
        ["points,", "lowest"], ["given", "minutes"], ["points,", "middle"], ["given", "minutes"],
        ["points,", "highest"], ["given", "minutes"],
    ]  # fmt: skip
    # Twelve lines of the minutes and of each statistic, four to a third.
    assert {line.split()[2] for line in lines[34:79]} == {"4"}
    with visit(paths) as db:
        ends, parts = ends_and_parts(registry)
        _, *made = walk_each(db, MONDAY, SUNDAY, AFTERNOON, [*ends, *parts], PLAYER_TARGETS)[len(ends) :]
        played = minutes_played(db, made)
    # The minutes played are read from the box scores, for everyone who played.
    assert played == {(row.game_id, row.player_id): row.actual for row in low.of(MINUTES)}
    given = ends_given_minutes([one.of("points") for one in made], played)
    # Last, what each count's chances were made of: the league's spread, growth and lift.
    assert lines[79].startswith("What each count's chances were made of, as the mean over the players")
    assert lines[80].split() == ["statistic", "spread", "growth", "lift"]
    assert [line.split()[0] for line in lines[81:]] == list(STAT_TARGETS)
    by_name = dict(zip(Made.NAMES, made, strict=True))

    def mean_of(name: str, target: str) -> float:
        rows = by_name[name].of(target)
        return sum(row.projected for row in rows) / len(rows)

    assert lines[81].split()[:4] == [
        "points",
        f"{mean_of('spread', 'points'):.3f}",
        f"{mean_of('growth', 'points'):.4f}",
        f"{mean_of('lift', 'points'):+.3f}",
    ]
    # The fixture's box scores don't say how a point was made, so points are made one at a time,
    # and the line says nothing of the makes.
    assert mean_of("ones", "points") == 1.0 and "made" not in lines[81]
    half = coverage(given[0], given[1], "points")
    assert half is not None
    assert lines[25].split()[:5] == [
        "points",
        "12",
        f"{half.inside:.1%}",
        f"{half.below:.1%}",
        f"{half.above:.1%}",
    ]


def test_with_no_range_of_the_minutes_the_counts_are_still_given_the_minutes_played(paths: Paths) -> None:
    # With B1's miss_scale at 0 the baseline gives no range of the minutes, so the walk of the ranges
    # has no row of the minutes to read the minutes played from. The table of each count's ranges
    # given those minutes was empty then, before the review, and said nothing of it.
    features = repo_registry()
    recent = features.features["B1"]
    off = recent.model_copy(update={"tuned": recent.tuned | {"miss_scale": 0.0}})
    registry = read_registry(features.model_copy(update={"features": features.features | {"B1": off}}))
    with visit(paths) as db:
        ends, parts = ends_and_parts(registry)
        walked = walk_each(db, MONDAY, SUNDAY, AFTERNOON, [*ends, *parts], PLAYER_TARGETS)
        played = minutes_played(db, walked)
    low, (_, *made) = walked[0], walked[len(ends) :]
    assert not low.of(MINUTES) and low.of("points")
    # Six players in each of two games, read from the box scores.
    assert len(played) == 12 and set(played.values()) == {28.0, 32.0}
    given = ends_given_minutes([one.of("points") for one in made], played)
    assert [len(end) for end in given] == [12] * len(end_names())


def test_the_parts_walked_are_what_the_models_ranges_were_made_of(paths: Paths) -> None:
    registry = read_registry(repo_registry())
    with visit(paths) as db:
        ends, parts = ends_and_parts(registry)
        walked = walk_each(db, MONDAY, SUNDAY, AFTERNOON, [*ends, *parts], PLAYER_TARGETS)
        context = build_context(db, paths, registry, WEDNESDAY_GAME, eastern(WEDNESDAY, 17), cached=False)
    made = {player.player_id: player for player in player_ranges(context)}
    expected, *numbers = walked[len(ends) :]
    assert ("expected", *Made.NAMES) == PARTS and len(parts) == len(PARTS)
    for place, one in enumerate(numbers):
        assert {
            (row.player_id, row.target): row.projected for row in one.rows if row.game_id == WEDNESDAY_GAME
        } == {
            (player_id, stat): made_of.numbers()[place]
            for player_id, player in made.items()
            for stat, made_of in player.parts.items()
        }
    # Seven statistics for six players in each of two games, and no minutes.
    assert len(expected.rows) == 2 * 6 * 7 and not expected.of(MINUTES)
    for row in expected.rows:
        if row.game_id == WEDNESDAY_GAME:
            assert row.player_id is not None
            player = made[row.player_id]
            assert row.projected == pytest.approx(player.minutes * player.parts[row.target].rate)


def test_the_ends_given_the_minutes_played_are_the_middle_of_the_counts_chances_at_those_minutes() -> None:
    def scored(player: int, target: str, projected: float, actual: float) -> Scored:
        return Scored(MONDAY, MONDAY_GAME, target, LAKERS, player, projected, actual)

    # Two players who do half a point a minute. The first played 30 minutes and the second 10.
    rates = [scored(11, "points", 0.5, 20), scored(12, "points", 0.5, 2), scored(13, "points", 0.5, 9)]
    spreads = [scored(player, "points", 2.0, 0) for player in (11, 12, 13)]
    growths = [scored(player, "points", 0.05, 0) for player in (11, 12)]
    # No lift, 24 minutes projected, a level of one, and every make worth one.
    rest = [
        [scored(player, "points", number, 0) for player in (11, 12, 13)] for number in (0, 24, 1, 1, 0, 0)
    ]
    minutes: dict[tuple[str, int | None], float] = {
        (MONDAY_GAME, 11): 30.0,
        (MONDAY_GAME, 12): 10.0,
        (MONDAY_GAME, 13): 20.0,
    }
    ends = ends_given_minutes([rates, spreads, growths, *rest], minutes)
    # The third has no growth, so he is left out.
    assert [[row.player_id for row in end] for end in ends] == [[11, 12]] * 4
    for place, (player, played) in enumerate(((11, 30.0), (12, 10.0))):
        chances = count_chances((0.5 * played,), 2.0, 0.05)
        assert [end[place].projected for end in ends] == [*middle(chances, 0.5), *middle(chances, 0.8)]
        # Each end keeps what he did, to be set against.
        assert {end[place].actual for end in ends} == {20.0 if player == 11 else 2.0}
    # The one who played 30 is set against a range around 15 points, not around the 12 expected of 24.
    assert ends[0][0].projected < 15 < ends[1][0].projected
    # 20 points in 30 minutes and 2 in 10 are both inside the wider range around 15 and around 5.
    assert coverage(ends[2], ends[3], "points") == Coverage(rows=2, inside=1.0, below=0.0, above=0.0)
    # With a lift of 1 and the makes in twos, his chances at the 30 minutes he played are the
    # model's: 0.5 * 30 * 30 / 24 points expected, in makes worth two.
    lifted = [[scored(11, "points", number, 20)] for number in (0.5, 2.0, 0.05, 1.0, 24, 1, 0, 1, 0)]
    chances = count_chances((0.5 * 30 * 30 / 24,), 2.0, 0.05, (0.0, 1.0))
    assert [end[0].projected for end in ends_given_minutes(lifted, minutes)] == [
        *middle(chances, 0.5),
        *middle(chances, 0.8),
    ]
    assert chances[1] == pytest.approx(0.0, abs=1e-9) and chances[2] > 0


def test_thirds_split_the_players_by_how_many_were_expected() -> None:
    rows = [
        Scored(MONDAY, MONDAY_GAME, "points", LAKERS, player, expected, 0.0)
        for player, expected in ((1, 9.0), (2, 3.0), (3, 30.0), (4, 3.0), (5, 12.0), (6, 21.0), (7, 1.0))
    ]
    low, middle_third, high = thirds(rows)
    assert {player for _, player in low} == {7, 2}
    assert {player for _, player in middle_third} == {4, 1, 5}
    assert {player for _, player in high} == {6, 3}
    assert thirds([]) == [set(), set(), set()]


def test_the_ranges_command_says_plainly_what_it_cannot_do(paths: Paths) -> None:
    run("db", "copy")
    message = run("backtest", "ranges", "--from", "2025-03-01", "--to", "2025-03-07", code=1)
    assert "No finished regular season game from 2025-03-01 to 2025-03-07 is in the database." in message
    assert "There is no noon run." in run("backtest", "ranges", *WEEK, "--run", "noon", code=1)
