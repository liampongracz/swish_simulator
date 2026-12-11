"""Scoring lineup pace, on a game planted by hand."""

from datetime import date
from pathlib import Path

import numpy as np
import pytest

from swish.backtest.draws import only
from swish.backtest.errors import BacktestError
from swish.backtest.lineup_pace import (
    BANDS,
    FEATURES,
    Paced,
    lineup_pace_registry,
    score_game,
    walk_lineup_pace,
    walk_lineup_pace_each,
)
from swish.backtest.lineups import NEW_TOGETHER, sorted_five
from swish.backtest.tendencies import band_of
from swish.backtest.tune import settings_to_try
from swish.common import Paths
from swish.db import transaction, visit
from swish.features import Context, Registry, build_context
from swish.features.context import make_value
from swish.models.lineup_pace import lineup_pace_of, more_seconds
from swish.models.tempo import first_chance_seconds, tempo
from tests.backtest.test_baseline import run
from tests.features.helpers import (
    LAKERS,
    NUGGETS,
    add_roster_spell,
    context_of,
    database,
    eastern,
    repo_registry,
)
from tests.features.test_lineup_pace import Timed
from tests.features.test_lineups import SECOND_FIVE
from tests.features.test_offense import LAKERS_FIVE, NEW, NUGGETS_FIVE
from tests.models.test_baseline import GAME
from tests.models.test_tempo import LEAGUE

TONIGHT, DAY = "0022500615", date(2026, 1, 20)
# The first chances of the 20th: the team with the ball, the stint, how many and the seconds each
# took. The Lakers' usual five is the faster again.
PLAYED = ((LAKERS, 1, 3, 11.0), (LAKERS, 2, 2, 19.0), (NUGGETS, 1, 2, 14.0))
FIVES = {(LAKERS, 1): LAKERS_FIVE, (LAKERS, 2): SECOND_FIVE, (NUGGETS, 1): NUGGETS_FIVE}


def planted(paths: Paths, season: int = 2025) -> None:
    """A night of January in which the Lakers' usual five takes 12 seconds and the five with the
    new player 18, with possessions won in play among them so that the league has a share in
    transition, and the 20th to score. Each team's possessions are counted as a loaded game's
    are: a fit reads no game without them."""
    for player, team in (
        *((one, LAKERS) for one in (*LAKERS_FIVE, NEW)),
        *((one, NUGGETS) for one in NUGGETS_FIVE),
    ):
        add_roster_spell(paths, player, team, eastern(date(2024, 10, 1), 12))
    year = season + 1
    before = Timed(paths, f"002{season % 100}00540", date(year, 1, 8), season=season)
    before.first(1, LAKERS, 6, 12.0)
    before.first(2, LAKERS, 4, 18.0)
    before.first(1, NUGGETS, 3, 14.0)
    before.first(1, NUGGETS, 1, 6.0, start_type="defensive_rebound")
    before.first(1, NUGGETS, 1, 22.0, start_type="live_turnover")
    tonight = Timed(paths, f"002{season % 100}00615", date(year, 1, 20), season=season)
    for team, stint, many, seconds in PLAYED:
        tonight.first(stint, team, many, seconds)
    with visit(paths) as db, transaction(db):
        db.execute("UPDATE core.team_games SET possessions = 100")


@pytest.fixture
def paths(home: Path) -> Paths:
    paths = database(home)
    planted(paths)
    return paths


def loose() -> Registry:
    """The registry with the players' effects hardly pulled, so that one night moves them."""
    [barely, _] = settings_to_try(only(repo_registry(), FEATURES), "F8", {"k": [1.0]})
    assert dict(barely.numbers)["k"] == 1.0
    return barely.registry


def tonight(paths: Paths, registry: Registry) -> Context:
    with visit(paths) as db:
        return build_context(db, paths, registry, TONIGHT, eastern(DAY, 19, 15), stage=2, cached=False)


def expected(context: Context, team: int, five: tuple[int, ...]) -> tuple[float, float]:
    """The seconds a first chance of one five was expected to take with the teams' pace alone, and
    with what the five adds."""
    given = tempo(context)
    assert given is not None
    paced = lineup_pace_of(context, sorted(five))
    more = float(more_seconds(paced, team, np.array([[0, 1, 2, 3, 4]]))[0])
    other = NUGGETS if team == LAKERS else LAKERS
    return first_chance_seconds(given, team, other), first_chance_seconds(given, team, other, more)


def test_only_the_tendencies_and_lineup_pace_are_built() -> None:
    registry = lineup_pace_registry(repo_registry())
    built = tuple(declared.feature_id for declared in registry.at_stage(2))
    assert set(built) == set(FEATURES) == {"E1", "E2", "F8"}
    assert registry.at_stage(1) == ()


def test_each_first_chance_is_scored_with_the_five_in_and_without(paths: Paths) -> None:
    registry = loose()
    with visit(paths) as db:
        scored = walk_lineup_pace(db, DAY, DAY, "pre_tip", registry, holdout=True)
        with pytest.raises(BacktestError, match="the season held back"):
            walk_lineup_pace(db, DAY, DAY, "pre_tip", registry)
    assert (scored.games, scored.dates, scored.without_numbers, scored.without_chances) == (1, 1, 0, 0)
    context = tonight(paths, registry)
    with_it, without = 0.0, 0.0
    for team, stint, many, seconds in PLAYED:
        usual, moved = expected(context, team, FIVES[team, stint])
        with_it += many * (moved - seconds) ** 2
        without += many * (usual - seconds) ** 2
    # The Lakers' usual five was expected to be faster than the Lakers usually are, and the five
    # with the new player slower.
    fast, slow = expected(context, LAKERS, LAKERS_FIVE), expected(context, LAKERS, SECOND_FIVE)
    assert fast[1] < fast[0] == slow[0] < slow[1]
    # Denver had one five on the floor all the night before, so it is moved by nothing.
    usual, moved = expected(context, NUGGETS, NUGGETS_FIVE)
    assert moved == pytest.approx(usual)
    assert scored.draw.rows[DAY] == 7
    assert scored.draw.players[DAY] == pytest.approx(with_it)
    assert scored.draw.league[DAY] == pytest.approx(without)
    assert with_it < without
    # No five had ended 50 chances together, so every first chance is one of a five seldom together.
    assert scored.seldom.rows == scored.draw.rows
    assert scored.seldom.players[DAY] == pytest.approx(with_it)
    # What was expected and what a first chance took, by how many seconds the five was to add.
    assert sum(band.rows for band in scored.by.values()) == 7
    assert sum(band.happened for band in scored.by.values()) == pytest.approx(3 * 11.0 + 2 * 19.0 + 2 * 14.0)
    assert scored.by[band_of(fast[1] - fast[0], BANDS)].rows >= 3
    assert scored.by[band_of(0.0, BANDS)].rows >= 2


def test_a_five_that_has_played_together_often_is_not_among_the_seldom() -> None:
    values = (
        *LEAGUE,
        make_value("F8", "lineup_weight", number=1.0),
        make_value("F8", "pace_effect", LAKERS, NEW, 1.5),
        make_value("F8", "usual_lineup_pace", LAKERS, None, 0.5),
    )
    context = context_of(GAME, eastern(GAME.game_date, 17), values, stage=2)
    given = tempo(context)
    assert given is not None
    played = [
        (LAKERS, NUGGETS, sorted(LAKERS_FIVE), 4, 4 * 13.0),
        (LAKERS, NUGGETS, sorted(SECOND_FIVE), 2, 2 * 16.0),
        (NUGGETS, LAKERS, sorted(NUGGETS_FIVE), 0, 0.0),
    ]
    scored = Paced("pre_tip")
    score_game(scored, DAY, given, context, played, {sorted_five(LAKERS_FIVE): NEW_TOGETHER})
    # The league's first chance takes 14 seconds. The usual five is half a second under what the
    # Lakers usually have, and the five with the new player a second over.
    assert scored.draw.rows[DAY] == 6
    assert scored.draw.players[DAY] == pytest.approx(4 * (13.5 - 13.0) ** 2 + 2 * (15.0 - 16.0) ** 2)
    assert scored.draw.league[DAY] == pytest.approx(4 * (14.0 - 13.0) ** 2 + 2 * (14.0 - 16.0) ** 2)
    # The usual five had ended 50 chances together, and the other none.
    assert scored.seldom.rows[DAY] == 2
    assert scored.seldom.players[DAY] == pytest.approx(2 * (15.0 - 16.0) ** 2)
    assert (scored.by[0].rows, scored.by[0].happened) == (4, 52.0)
    assert (scored.by[4].rows, scored.by[4].happened) == (2, 32.0)
    assert scored.by[4].teams == pytest.approx(2 * 15.0) and scored.by[4].league == pytest.approx(2 * 14.0)
    # Without a count of earlier chances every five is taken as one seldom together.
    again = Paced("pre_tip")
    score_game(again, DAY, given, context, played)
    assert again.seldom.rows[DAY] == 6


def test_several_registries_are_scored_in_one_walk_as_each_is_alone(paths: Paths) -> None:
    grid = {"k": [1.0], "lineup_weight": [0.0, 1.0]}
    settings = settings_to_try(only(repo_registry(), FEATURES), "F8", grid)
    assert [dict(setting.numbers) for setting in settings] == [
        {"k": 1.0, "lineup_weight": 0.0},
        {"k": 1.0, "lineup_weight": 1.0},
        {"k": 2000.0, "lineup_weight": 1.0},
    ]
    registries = [one.registry for one in settings[:2]]
    with visit(paths) as db:
        both = walk_lineup_pace_each(db, DAY, DAY, "pre_tip", registries, holdout=True)
        alone = [walk_lineup_pace(db, DAY, DAY, "pre_tip", one, holdout=True) for one in registries]
    for together, apart in zip(both, alone, strict=True):
        assert together.draw.players == apart.draw.players
    # With none of the five's seconds used, the two teams' pace stands alone.
    assert both[0].draw.players[DAY] == pytest.approx(both[0].draw.league[DAY])
    assert both[1].draw.players[DAY] != pytest.approx(both[1].draw.league[DAY])
    assert both[0].draw.league == both[1].draw.league


def test_the_lineup_pace_command_gives_the_score_and_what_was_expected(paths: Paths) -> None:
    run("db", "copy")
    lines = run(
        "backtest", "lineup-pace", "--from", "2026-01-20", "--to", "2026-01-20", "--holdout"
    ).splitlines()
    assert lines[0] == (
        "Scored lineup pace in 1 games on 1 dates, 2026-01-20 to 2026-01-20, each game as known at the "
        "pre_tip run."
    )
    assert lines[1].startswith("How many seconds each first chance took, over 7 of them. Squared error")
    assert lines[2].startswith("  with the five: ")
    assert "in 90% of resamples of the dates). Better in" in lines[2]
    assert lines[3].startswith(" on the fives with fewer than 50 earlier chances together, over 7 of them")
    assert lines[4].startswith("  with the five: ")
    assert lines[5].startswith("The seconds expected under each and what a first chance took")
    assert lines[6].split() == ["rows", "teams", "the", "five", "took"]
    assert [line[2:28].strip() for line in lines[7:12]] == [
        "0.4 seconds or more faster",
        "0.15 to 0.4 seconds faster",
        "within 0.15 seconds",
        "0.15 to 0.4 seconds slower",
        "0.4 seconds or more slower",
    ]
    assert sum(int(line[28:38]) for line in lines[7:12]) == 7
    assert lines[-1] == "0 games had no league number to start from and 0 had no first chance loaded."
    assert "the season held back" in run(
        "backtest", "lineup-pace", "--from", "2026-01-20", "--to", "2026-01-20", code=1
    )


def test_the_tune_command_scores_lineup_pace(home: Path) -> None:
    planted(database(home), 2024)
    run("db", "copy")
    asked = ("backtest", "tune", "F8", "--from", "2025-01-20", "--to", "2025-01-20", "--draw", "lineup-pace")
    lines = run(*asked, "--set", "lineup_weight=0,0.5").splitlines()
    assert lines[0] == (
        "Tried 3 settings of F8 over 2025-01-20 to 2025-01-20 at the pre-tip cutoff: 1 games on 1 dates."
    )
    assert lines[1] == (
        "Squared error in seconds on how long a first chance took, with what the five on offense adds, "
        "on 7 scored under each, the best first:"
    )
    assert lines[2].split() == ["lineup_weight", "squared", "error"]
    assert sorted(line.split()[0] for line in lines[3:6]) == ["0", "0.5", "1"]
    refused = run(
        "backtest", "tune", "E1", "--from", "2025-01-20", "--to", "2025-01-20", "--draw", "lineup-pace",
        "--k", "5", code=1,
    )  # fmt: skip
    assert "The draw of lineup pace is scored from F8, and E1 isn't one of them" in refused
