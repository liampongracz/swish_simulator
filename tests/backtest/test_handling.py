"""Scoring ball handling, on a game planted by hand."""

from datetime import date
from pathlib import Path

import numpy as np
import pytest

from swish.backtest.draws import only
from swish.backtest.errors import BacktestError
from swish.backtest.handling import (
    BANDS,
    FEATURES,
    Handled,
    handling_registry,
    score_game,
    walk_handling,
    walk_handling_each,
)
from swish.backtest.lineups import NO_SHARES
from swish.backtest.tune import settings_to_try
from swish.common import Paths
from swish.db import transaction, visit
from swish.features import Context, Registry, build_context
from swish.models import draws, laid_out
from swish.models.handling import handling_of, leans
from tests.backtest.test_baseline import run
from tests.features.helpers import (
    LAKERS,
    NUGGETS,
    add_player_stat,
    add_roster_spell,
    context_of,
    database,
    eastern,
    repo_registry,
)
from tests.features.test_handling import ENDED, TOUCHES
from tests.features.test_lineups import SECOND_FIVE, TwoFives
from tests.features.test_offense import AUSTIN, LAKERS_FIVE, LEBRON, NEW, NUGGETS_FIVE, RIM, this_season
from tests.models.test_baseline import GAME

TONIGHT, DAY = "0022500615", date(2026, 1, 20)
# What each of the Lakers' two fives ended on the 20th. Beside the new player LeBron ends most.
PLAYED = {
    LAKERS_FIVE: {LEBRON: 3, AUSTIN: 2, LAKERS_FIVE[-1]: 1},
    SECOND_FIVE: {LEBRON: 4, AUSTIN: 1, NEW: 1},
}


def planted(paths: Paths, season: int = 2025) -> None:
    """A night of every kind of chance, then the night the feature's own test plants, in which
    the Lakers' main ball handler sits for a stint and LeBron ends twice as many chances, and the
    20th to score. Each team's
    possessions are counted as a loaded game's are."""
    for player, team in (
        *((one, LAKERS) for one in (*LAKERS_FIVE, NEW)),
        *((one, NUGGETS) for one in NUGGETS_FIVE),
    ):
        add_roster_spell(paths, player, team, eastern(date(2024, 10, 1), 12))
    year, games = season + 1, f"002{season % 100}00"
    # A game with every kind of chance in it, so that the league has each of its rates.
    this_season(paths, f"{games}530", date(year, 1, 6), season=season)
    before = TwoFives(paths, f"{games}540", date(year, 1, 8), season=season)
    for stint, five in enumerate(ENDED, start=1):
        for player, many in ENDED[five].items():
            before.add(stint, player, "missed_fg", many, zone=RIM)
    for player, touches in TOUCHES.items():
        add_player_stat(paths, before.game_id, player, "touches", touches)
        add_player_stat(paths, before.game_id, player, "passes", touches / 2)
    tonight = TwoFives(paths, f"{games}615", date(year, 1, 20), season=season)
    for stint, five in enumerate(PLAYED, start=1):
        for player, many in PLAYED[five].items():
            tonight.add(stint, player, "missed_fg", many, zone=RIM)
    with visit(paths) as db, transaction(db):
        db.execute("UPDATE core.team_games SET possessions = 100")


@pytest.fixture
def paths(home: Path) -> Paths:
    paths = database(home)
    planted(paths)
    return paths


def loose() -> Registry:
    """The registry with the slope hardly pulled, so that one night gives it."""
    [barely, _] = settings_to_try(only(repo_registry(), FEATURES), "C11", {"k": [1.0]})
    assert dict(barely.numbers)["k"] == 1.0
    return barely.registry


def tonight(paths: Paths, registry: Registry) -> Context:
    with visit(paths) as db:
        return build_context(db, paths, registry, TONIGHT, eastern(DAY, 19, 15), stage=2, cached=False)


def test_only_the_rates_of_a_chance_and_ball_handling_are_built() -> None:
    registry = handling_registry(repo_registry())
    built = {declared.feature_id for declared in registry.at_stage(2)}
    assert built == set(FEATURES) == {"C1", "C2", "C3", "C5", "C7", "C8", "C11"}


def test_who_ended_each_chance_is_scored_with_the_lean_and_without(paths: Paths) -> None:
    registry = loose()
    with visit(paths) as db:
        scored = walk_handling(db, DAY, DAY, "pre_tip", registry, holdout=True)
        with pytest.raises(BacktestError, match="the season held back"):
            walk_handling(db, DAY, DAY, "pre_tip", registry)
    assert (scored.games, scored.dates, scored.without_numbers, scored.without_chances) == (1, 1, 0, 0)
    context = tonight(paths, registry)
    rates = draws.offense(context)
    assert rates is not None
    player_ids = sorted({player for five in PLAYED for player in five})
    place_of = {player: place for place, player in enumerate(player_ids)}
    laid = laid_out.of(rates, NO_SHARES, None, player_ids)
    given = handling_of(context, player_ids)
    # The 8th gave a slope: LeBron ended more where the five was short of touches.
    assert given.effect > 0 and scored.sloped == 1 and scored.slope == pytest.approx(given.effect)
    with_the_lean = alone = 0.0
    for five, ended in PLAYED.items():
        places = np.array([[place_of[player] for player in five]])
        plain = laid_out.who_ends(laid, places)[0, :-1]
        moved = laid_out.who_ends(laid, places, leans(given, places))[0, :-1]
        plain, moved = plain / plain.sum(), moved / moved.sum()
        for player, many in ended.items():
            alone -= many * np.log(plain[five.index(player)])
            with_the_lean -= many * np.log(moved[five.index(player)])
        # Beside the new player the lean is toward LeBron.
        if five == SECOND_FIVE:
            assert moved[five.index(LEBRON)] > plain[five.index(LEBRON)]
    assert scored.draw.rows[DAY] == 12
    assert scored.draw.players[DAY] == pytest.approx(with_the_lean)
    assert scored.draw.league[DAY] == pytest.approx(alone)
    # Neither five had ended 50 chances together, so every chance is one of a five seldom seen.
    assert scored.seldom.rows[DAY] == 12
    assert scored.seldom.players[DAY] == pytest.approx(with_the_lean)
    # A row for each player of a five in each of its chances, and each chance ended once.
    assert sum(band.rows for band in scored.by.values()) == 12 * 5
    assert sum(band.happened for band in scored.by.values()) == 12
    assert sum(band.teams for band in scored.by.values()) == pytest.approx(12)
    assert len(BANDS) == 4


def test_a_context_with_no_rate_to_start_from_scores_nothing() -> None:
    scored = Handled("pre_tip")
    without = context_of(GAME, eastern(GAME.game_date, 17), (), stage=2)
    played = [(list(LAKERS_FIVE), [3, 2, 0, 0, 1])]
    # A context with no rate to start from scores nothing.
    assert not score_game(scored, DAY, without, played)
    assert scored.draw.compared() is None


def test_several_registries_are_scored_in_one_walk_as_each_is_alone(paths: Paths) -> None:
    settings = settings_to_try(only(repo_registry(), FEATURES), "C11", {"k": [1.0], "lineup_weight": [0.0]})
    registries = [one.registry for one in settings]
    with visit(paths) as db:
        both = walk_handling_each(db, DAY, DAY, "pre_tip", registries, holdout=True)
        apart = [walk_handling(db, DAY, DAY, "pre_tip", one, holdout=True) for one in registries]
    for together, alone in zip(both, apart, strict=True):
        assert together.draw.players == alone.draw.players
    # With none of the lean used, the strengths stand alone.
    assert dict(settings[0].numbers)["lineup_weight"] == 0.0
    assert both[0].draw.players[DAY] == pytest.approx(both[0].draw.league[DAY])


def test_the_handling_command_gives_the_score_and_what_was_expected(paths: Paths) -> None:
    run("db", "copy")
    lines = run(
        "backtest", "handling", "--from", "2026-01-20", "--to", "2026-01-20", "--holdout"
    ).splitlines()
    assert lines[0] == (
        "Scored ball handling in 1 games on 1 dates, 2026-01-20 to 2026-01-20, each game as known at "
        "the pre_tip run."
    )
    assert lines[1].startswith("The slope the chances lean by was ")
    assert lines[2].startswith("Which of the five ended each chance, over 12 of them. Log loss")
    assert lines[3].startswith("  with the lean: ")
    assert lines[4].startswith(" on the fives with fewer than 50 earlier chances together, over 12 of them")
    assert lines[7].split() == ["rows", "alone", "leaned", "ended"]
    assert [line[2:28].strip() for line in lines[8:13]] == [
        "2 points or more below",
        "0.5 to 2 points below",
        "within 0.5 points",
        "0.5 to 2 points above",
        "2 points or more above",
    ]
    assert lines[-1] == "0 games had no rate to start from and 0 had no chance loaded."
    assert "the season held back" in run(
        "backtest", "handling", "--from", "2026-01-20", "--to", "2026-01-20", code=1
    )


def test_the_tune_command_scores_ball_handling(home: Path) -> None:
    planted(database(home), 2024)
    run("db", "copy")
    asked = ("backtest", "tune", "C11", "--from", "2025-01-20", "--to", "2025-01-20")
    lines = run(*asked, "--draw", "handling", "--set", "lineup_weight=0,0.5").splitlines()
    assert lines[0] == (
        "Tried 3 settings of C11 over 2025-01-20 to 2025-01-20 at the pre-tip cutoff: 1 games on 1 dates."
    )
    assert lines[1] == (
        "Log loss on which of the five ended a chance, with the lean toward the five's ball handlers, "
        "on 12 scored under each, the best first:"
    )
    assert lines[2].split() == ["lineup_weight", "log", "loss"]
    refused = run(
        "backtest", "tune", "C8", "--from", "2025-01-20", "--to", "2025-01-20",
        "--draw", "handling", "--k", "5", code=1,
    )  # fmt: skip
    assert "The draw of ball handling is scored from C11, and C8 isn't one of them" in refused
