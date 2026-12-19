"""Scoring rebounding size, on a game planted by hand."""

from datetime import date
from pathlib import Path

import numpy as np
import pytest

from swish.backtest.draws import only
from swish.backtest.errors import BacktestError
from swish.backtest.lineups import NEW_TOGETHER, sorted_five
from swish.backtest.sizes import (
    BANDS,
    FEATURES,
    Rebounded,
    score_game,
    sizes_registry,
    walk_sizes,
    walk_sizes_each,
)
from swish.backtest.tendencies import _loss, band_of
from swish.backtest.tune import settings_to_try
from swish.common import Paths
from swish.db import visit
from swish.features import Context, Registry, build_context
from swish.features.context import make_value
from swish.features.sizes import HEIGHT, SIZED, size_effect_of, usual_strength_of
from swish.models import shares
from swish.models.crashing import to_the_offense
from swish.models.shares import OFFENSIVE
from swish.models.sizes import more_offensive, sizes_of, strengths, taller
from tests.backtest.test_baseline import run
from tests.backtest.test_credits import plant
from tests.features.helpers import LAKERS, add_player, batch, context_of, database, eastern, repo_registry
from tests.features.test_offense import LAKERS_FIVE, LEBRON, NIKOLA, NUGGETS_FIVE
from tests.models.test_baseline import GAME

TONIGHT, DAY = "0022500615", date(2026, 1, 20)
# The rebounded misses of the 20th and how many went to the offense: one of the Lakers' two, as a
# team's, and Denver's one.
LAKERS_GOT, NUGGETS_GOT = (1, 2), (1, 1)


def planted(paths: Paths, season: int = 2025) -> None:
    """The games the shares beside the shooter are scored on, with a height on file for one
    player of each team."""
    with batch(paths):
        plant(paths, season)
        add_player(paths, LEBRON, height=81)
        add_player(paths, NIKOLA, height=83)


@pytest.fixture
def paths(home: Path) -> Paths:
    paths = database(home)
    planted(paths)
    return paths


def loose() -> Registry:
    """The registry with the slopes hardly pulled, so that the one game before moves them."""
    [barely, _] = settings_to_try(only(repo_registry(), FEATURES), "F5", {"k": [1.0]})
    assert dict(barely.numbers)["k"] == 1.0
    return barely.registry


def tonight(paths: Paths, registry: Registry) -> Context:
    with visit(paths) as db:
        return build_context(db, paths, registry, TONIGHT, eastern(DAY, 19, 15), stage=2, cached=False)


def chances(context: Context, five: tuple[int, ...], against: tuple[int, ...]) -> tuple[float, float]:
    """The offense's chance of a rebounded miss with the players' shares alone, and with the two
    fives' sizes in."""
    given = shares.shares(context)
    assert given is not None
    offense, defense = sorted(five), sorted(against)
    alone = sum(
        chance for (side, _), chance in shares.rebound(given, offense, defense).items() if side == OFFENSIVE
    )
    player_ids = sorted({*five, *against})
    sizes = sizes_of(context, player_ids)
    inches = taller(
        sizes,
        np.array([[player_ids.index(one) for one in offense]]),
        np.array([[player_ids.index(one) for one in defense]]),
    )
    more = float(more_offensive(sizes, *strengths(given, offense, defense), inches)[0])
    return alone, to_the_offense(alone, more)


def test_only_the_shares_and_rebounding_size_are_built() -> None:
    registry = sizes_registry(repo_registry())
    built = tuple(declared.feature_id for declared in registry.at_stage(2))
    assert set(built) == set(FEATURES) == {"C4", "C9", "C10", "D3", "D6", "F5"}
    assert registry.at_stage(1) == ()


def test_each_rebounded_miss_is_scored_with_the_sizes_in_and_without(paths: Paths) -> None:
    registry = loose()
    with visit(paths) as db:
        scored = walk_sizes(db, DAY, DAY, "pre_tip", registry, holdout=True)
        with pytest.raises(BacktestError, match="the season held back"):
            walk_sizes(db, DAY, DAY, "pre_tip", registry)
    assert (scored.games, scored.dates, scored.without_numbers, scored.without_rebounds) == (1, 1, 0, 0)
    context = tonight(paths, registry)
    lakers, lakers_moved = chances(context, LAKERS_FIVE, NUGGETS_FIVE)
    nuggets, nuggets_moved = chances(context, NUGGETS_FIVE, LAKERS_FIVE)
    # The 8th left slopes of their own, so each chance is moved a little.
    assert lakers_moved != lakers and nuggets_moved != nuggets
    assert scored.sloped == 1
    assert scored.slopes == pytest.approx([context.number("F5", size_effect_of(name)) for name in SIZED])
    assert scored.draw.rows[DAY] == 3
    assert scored.draw.players[DAY] == pytest.approx(
        _loss(lakers_moved, *LAKERS_GOT) + _loss(nuggets_moved, *NUGGETS_GOT)
    )
    assert scored.draw.league[DAY] == pytest.approx(_loss(lakers, *LAKERS_GOT) + _loss(nuggets, *NUGGETS_GOT))
    # Neither five had ended 50 chances together, so every miss is one of a five seldom together.
    assert scored.seldom.rows == scored.draw.rows
    assert scored.seldom.players[DAY] == pytest.approx(scored.draw.players[DAY])
    # What was expected and what happened, by how far the sizes moved the offense's share.
    assert sum(band.rows for band in scored.by.values()) == 3
    assert sum(band.happened for band in scored.by.values()) == 2
    assert sum(band.teams for band in scored.by.values()) == pytest.approx(2 * lakers_moved + nuggets_moved)
    assert sum(band.league for band in scored.by.values()) == pytest.approx(2 * lakers + nuggets)
    assert scored.by[band_of(lakers_moved - lakers, BANDS)].rows >= 2


def test_a_five_that_has_played_together_often_is_not_among_the_seldom() -> None:
    league = shares.PlayerShares((0.5,) * 5, 0.2, 0.05, 0.15, (0.1,) * 3)
    given = shares.Shares({}, league, 0.05, 0.1)
    values = (
        make_value("F5", "lineup_weight", number=1.0),
        make_value("F5", usual_strength_of("offense"), number=0.3),
        make_value("F5", usual_strength_of("defense"), number=0.85),
        make_value("F5", "league_height", number=78.0),
        make_value("F5", size_effect_of("height"), number=0.1),
        *(make_value("F5", HEIGHT, LAKERS, player_id, 82.0) for player_id in LAKERS_FIVE),
    )
    context = context_of(GAME, eastern(GAME.game_date, 17), values, stage=2)
    scored = Rebounded("pre_tip")
    played = [
        (sorted(LAKERS_FIVE), sorted(NUGGETS_FIVE), 10, 4),
        (sorted(NUGGETS_FIVE), sorted(LAKERS_FIVE), 5, 1),
    ]
    score_game(scored, DAY, given, context, played, {sorted_five(LAKERS_FIVE): NEW_TOGETHER})
    alone = (5 * 0.05 + 0.05) / (5 * 0.05 + 0.05 + 5 * 0.15 + 0.1)
    # Both fives have the usual strength, and the Lakers are four inches taller than the league's.
    taller_moved, shorter_moved = to_the_offense(alone, 0.4), to_the_offense(alone, -0.4)
    assert scored.draw.rows[DAY] == 15
    assert scored.draw.players[DAY] == pytest.approx(_loss(taller_moved, 4, 10) + _loss(shorter_moved, 1, 5))
    assert scored.draw.league[DAY] == pytest.approx(_loss(alone, 4, 10) + _loss(alone, 1, 5))
    # The Lakers had ended 50 chances together and Denver's five none.
    assert scored.seldom.rows[DAY] == 5
    assert scored.seldom.players[DAY] == pytest.approx(_loss(shorter_moved, 1, 5))
    assert (scored.by[4].rows, scored.by[4].happened) == (10, 4)
    assert (scored.by[0].rows, scored.by[0].happened) == (5, 1)
    assert scored.by[4].teams == pytest.approx(10 * taller_moved)
    assert scored.by[4].league == pytest.approx(10 * alone)
    assert scored.slopes == pytest.approx([0.0, 0.0, 0.1]) and scored.sloped == 1
    # Without a count of earlier chances every five is taken as one seldom together.
    again = Rebounded("pre_tip")
    score_game(again, DAY, given, context, played)
    assert again.seldom.rows[DAY] == 15


def test_several_registries_are_scored_in_one_walk_as_each_is_alone(paths: Paths) -> None:
    grid = {"k": [1.0], "lineup_weight": [0.0, 1.0]}
    settings = settings_to_try(only(repo_registry(), FEATURES), "F5", grid)
    assert [dict(setting.numbers) for setting in settings] == [
        {"k": 1.0, "lineup_weight": 0.0},
        {"k": 1.0, "lineup_weight": 1.0},
        {"k": 5000.0, "lineup_weight": 1.0},
    ]
    registries = [one.registry for one in settings[:2]]
    with visit(paths) as db:
        both = walk_sizes_each(db, DAY, DAY, "pre_tip", registries, holdout=True)
        alone = [walk_sizes(db, DAY, DAY, "pre_tip", one, holdout=True) for one in registries]
    for together, apart in zip(both, alone, strict=True):
        assert together.draw.players == apart.draw.players
    # With none of the slopes used, the players' shares stand alone.
    assert both[0].draw.players[DAY] == pytest.approx(both[0].draw.league[DAY])
    assert both[0].sloped == 0
    assert both[1].draw.players[DAY] != pytest.approx(both[1].draw.league[DAY])
    assert both[0].draw.league == both[1].draw.league


def test_the_sizes_command_gives_the_score_and_what_was_expected(paths: Paths) -> None:
    run("db", "copy")
    lines = run("backtest", "sizes", "--from", "2026-01-20", "--to", "2026-01-20", "--holdout").splitlines()
    assert lines[0] == (
        "Scored rebounding size in 1 games on 1 dates, 2026-01-20 to 2026-01-20, each game as known at "
        "the pre_tip run."
    )
    at = next(place for place, line in enumerate(lines) if line.startswith("Whether each rebounded miss"))
    assert "over 3 of them. Log loss, lower is better" in lines[at]
    assert lines[at + 1].startswith("  with the sizes: ")
    assert "in 90% of resamples of the dates). Better in" in lines[at + 1]
    assert lines[at + 2].startswith(
        " on the fives with fewer than 50 earlier chances together, over 3 of them"
    )
    assert lines[at + 3].startswith("  with the sizes: ")
    assert lines[at + 4].startswith("The offense's share of the rebounds expected under each")
    assert lines[at + 5].split() == ["rows", "players", "sizes", "happened"]
    assert [line[2:28].strip() for line in lines[at + 6 : at + 11]] == [
        "3 points or more below",
        "1 to 3 points below",
        "within 1 points",
        "1 to 3 points above",
        "3 points or more above",
    ]
    assert sum(int(line[28:38]) for line in lines[at + 6 : at + 11]) == 3
    assert lines[-1] == "0 games had no league number to start from and 0 had no rebounded miss loaded."
    assert "the season held back" in run(
        "backtest", "sizes", "--from", "2026-01-20", "--to", "2026-01-20", code=1
    )


def test_the_tune_command_scores_rebounding_size(home: Path) -> None:
    planted(database(home), 2024)
    run("db", "copy")
    asked = ("backtest", "tune", "F5", "--from", "2025-01-20", "--to", "2025-01-20", "--draw", "sizes")
    lines = run(*asked, "--set", "lineup_weight=0,0.5").splitlines()
    assert lines[0] == (
        "Tried 3 settings of F5 over 2025-01-20 to 2025-01-20 at the pre-tip cutoff: 1 games on 1 dates."
    )
    assert lines[1] == (
        "Log loss on whether a rebounded miss went to the offense, with what the two fives' sizes add, on "
        "3 scored under each, the best first:"
    )
    assert lines[2].split() == ["lineup_weight", "log", "loss"]
    assert sorted(line.split()[0] for line in lines[3:6]) == ["0", "0.5", "1"]
    refused = run(
        "backtest", "tune", "E3", "--from", "2025-01-20", "--to", "2025-01-20", "--draw", "sizes",
        "--set", "weight=0", code=1,
    )  # fmt: skip
    assert "The draw of rebounding size is scored from F5, and E3 isn't one of them" in refused
