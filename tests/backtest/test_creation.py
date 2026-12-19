"""Scoring creation, on a game planted by hand."""

import math
from datetime import date
from pathlib import Path

import numpy as np
import pytest

from swish.backtest.creation import FEATURES, Passing, creation_registry, score_game, walk_creation
from swish.backtest.errors import BacktestError
from swish.backtest.scoring import PROBABILITY_FLOOR
from swish.common import Paths
from swish.db import visit
from swish.features import Context, build_context
from swish.features.lineups import ASSISTED, CREATED, TURNOVER, creation_effect_on
from swish.features.offense import ZONES
from swish.models import against, laid_out, shares
from swish.models.draws import offense
from swish.models.lineups import created_of, creation_shifts, lineups_of, shifts
from tests.backtest.test_baseline import run
from tests.features.helpers import LAKERS, NUGGETS, add_roster_spell, batch, database, eastern, repo_registry
from tests.features.test_creation import Passed
from tests.features.test_creation import this_season as two_fives
from tests.features.test_lineups import SECOND_FIVE, SITS
from tests.features.test_offense import (
    AUSTIN,
    CORNER,
    LAKERS_FIVE,
    LEBRON,
    NEW,
    NIKOLA,
    NUGGETS_FIVE,
    RIM,
    of,
)
from tests.features.test_offense import this_season as a_whole_night
from tests.features.test_shares import this_season as a_night_of_credits

TONIGHT, DAY = "0022500615", date(2026, 1, 20)
# The chances of the 20th: the stint, who ended it, how, and who passed for a make.
CHANCES = (
    (1, LEBRON, "made_fg", SITS),
    (1, LEBRON, "made_fg", None),
    (2, LEBRON, "made_fg", None),
    (2, LEBRON, "made_fg", None),
    (2, LEBRON, "turnover", None),
    (2, NEW, "made_fg", LEBRON),
)
FIVES = {1: LAKERS_FIVE, 2: SECOND_FIVE}


@pytest.fixture
def paths(home: Path) -> Paths:
    """Three nights of January behind tonight's game: one that gives the league every rate the
    draws read, one that gives it every share beside the shooter, and one with the Lakers in two
    fives and their passes."""
    paths = database(home)
    with batch(paths):
        for player, team in ((LEBRON, LAKERS), (AUSTIN, LAKERS), (NEW, LAKERS), (NIKOLA, NUGGETS)):
            add_roster_spell(paths, player, team, eastern(date(2025, 10, 1), 12))
        a_whole_night(paths, "0022500520", date(2026, 1, 6))
        a_night_of_credits(paths, "0022500530", date(2026, 1, 7))
        two_fives(paths)
    return paths


def tonight(paths: Paths) -> None:
    game = Passed(paths, TONIGHT, DAY)
    for stint, player, end_type, passer in CHANCES:
        if end_type == "made_fg":
            game.makes(stint, player, CORNER if player == NEW else RIM, 1, assist=passer)
        else:
            game.add(stint, player, end_type, 1, turnover_type="dead")


def context_tonight(paths: Paths) -> Context:
    with visit(paths) as db:
        return build_context(
            db,
            paths,
            creation_registry(repo_registry()),
            TONIGHT,
            eastern(DAY, 19, 15),
            stage=2,
            cached=False,
        )


def test_only_what_the_scores_read_is_built() -> None:
    registry = creation_registry(repo_registry())
    assert {declared.feature_id for declared in registry.at_stage(2)} == set(FEATURES)
    assert {"F1", "F3", "C4", "C9", "D4"} <= set(FEATURES) and "F2" not in FEATURES


def test_a_games_chances_are_scored_with_creation_in_and_without(paths: Paths) -> None:
    tonight(paths)
    registry = creation_registry(repo_registry())
    with visit(paths) as db:
        scored = walk_creation(db, DAY, DAY, "pre_tip", registry, holdout=True)
        with pytest.raises(BacktestError, match="held back"):
            walk_creation(db, DAY, DAY, "pre_tip", registry)
    assert (scored.games, scored.dates, scored.without_rates, scored.without_chances) == (1, 1, 0, 0)
    assert (scored.unplaced, scored.sloped) == (0, 1)
    # Six chances ended, five of them makes.
    assert {outcome: scored.draws[outcome].rows[DAY] for outcome in CREATED} == {TURNOVER: 6, ASSISTED: 5}
    # The second five had ended few chances together, so its four chances are among the seldom.
    assert scored.seldom[TURNOVER].rows[DAY] >= 4
    for outcome in CREATED:
        assert sum(cell.rows for cell in scored.by[outcome].values()) == scored.draws[outcome].rows[DAY]
    assert sum(cell.happened for cell in scored.by[ASSISTED].values()) == 2
    assert sum(cell.happened for cell in scored.by[TURNOVER].values()) == 1

    context = context_tonight(paths)
    slopes = [context.number("F3", creation_effect_on(outcome)) for outcome in CREATED]
    assert all(slope is not None and slope != 0 for slope in slopes)
    assert scored.slopes == pytest.approx(slopes)
    players = sorted({*LAKERS_FIVE, *SECOND_FIVE, *NUGGETS_FIVE})
    place_of = {player: place for place, player in enumerate(players)}
    rates, beside = offense(context), shares.shares(context)
    assert rates is not None and beside is not None
    laid = laid_out.of(rates, beside, against.defense(context), players)
    created = created_of(context, players)
    shooter = np.array([place_of[player] for _, player, _, _ in CHANCES])
    five = np.array([[place_of[one] for one in FIVES[stint]] for stint, *_ in CHANCES])
    defenders = np.tile([place_of[one] for one in NUGGETS_FIVE], (len(CHANCES), 1))

    # The turnover: each chance's own chance of one with the load in, and with creation as well.
    before = shifts(lineups_of(context, players), shooter, five)
    for column, moved in (("league", before), ("players", before + creation_shifts(created, shooter, five))):
        chance = laid_out.turnover(laid, shooter, defenders, moved).sum(axis=1)
        loss = sum(
            -math.log(one if end_type == "turnover" else 1 - one)
            for one, (_, _, end_type, _) in zip(chance, CHANCES, strict=True)
        )
        assert getattr(scored.draws[TURNOVER], column)[DAY] == pytest.approx(loss), column

    # The assist, by hand: the shooter's own share for the zone, and with its log odds moved by
    # the slope times how far the passing around him is from his usual.
    slope, league = slopes[1], context.number("F3", "league_creation")
    assert slope is not None and league is not None
    alone = with_it = 0.0
    for stint, player, end_type, passer in CHANCES:
        if end_type != "made_fg":
            continue
        zone = ZONES.index(CORNER if player == NEW else RIM)
        own = float(laid.assisted[place_of[player], zone])
        around = 0.0
        for one in FIVES[stint]:
            passing = of(context, "F3", "creation", one) if one in (LEBRON, AUSTIN, NEW) else league
            assert passing is not None
            around += passing if one != player else 0.0
        usual = of(context, "F3", "usual_creation", player)
        assert usual is not None
        # A share of nothing stays where it is, and is held a little off it when it is scored.
        moved = 1 / (1 + (1 - own) / own * math.exp(-slope * (around - usual))) if 0 < own < 1 else own
        own, moved = (min(max(one, PROBABILITY_FLOOR), 1 - PROBABILITY_FLOOR) for one in (own, moved))
        alone += -math.log(own if passer is not None else 1 - own)
        with_it += -math.log(moved if passer is not None else 1 - moved)
    assert scored.draws[ASSISTED].league[DAY] == pytest.approx(alone)
    assert scored.draws[ASSISTED].players[DAY] == pytest.approx(with_it, rel=1e-5)


def test_without_a_count_of_earlier_chances_every_five_is_one_that_has_seldom_played(paths: Paths) -> None:
    tonight(paths)
    context = context_tonight(paths)
    scored = Passing("pre_tip")
    played = [
        (
            list(FIVES[stint]), list(NUGGETS_FIVE), player, end_type,
            "dead" if end_type == "turnover" else None, CORNER if player == NEW else RIM,
            end_type == "made_fg", False, False, 2, 0, 0, passer, None, None, None, None, None,
        )
        for stint, player, end_type, passer in CHANCES
    ]  # fmt: skip
    # A chance ended by a player who isn't one of the five is left out.
    played.append(
        (
            list(LAKERS_FIVE),
            list(NUGGETS_FIVE),
            NEW,
            "made_fg",
            None,
            RIM,
            True,
            False,
            False,
            2,
            0,
            0,
            None,
            None,
            None,
            None,
            None,
            None,
        )
    )
    score_game(scored, DAY, context, played)
    assert scored.unplaced == 1
    for outcome in CREATED:
        assert scored.seldom[outcome].rows == scored.draws[outcome].rows
        assert scored.seldom[outcome].players == scored.draws[outcome].players


def test_the_command_prints_each_score(paths: Paths) -> None:
    tonight(paths)
    run("db", "copy")
    lines = run(
        "backtest", "creation", "--from", "2026-01-20", "--to", "2026-01-20", "--holdout"
    ).splitlines()
    assert lines[0] == (
        "Scored creation on the chances of 1 games on 1 dates, 2026-01-20 to 2026-01-20, each as known "
        "at the pre_tip run."
    )
    assert lines[1].startswith("The slopes the possession model used, averaged over 1 games")
    assert lines[2].split()[:3] == ["a", "turnover,", "of"] and lines[3].split()[0] == "assisted,"
    assert lines[4].startswith(
        "Whether it was a turnover, of the chances a player ended, over 6 of them. Log loss"
    )
    assert lines[5].startswith("  with creation: ")
    assert any(
        line.startswith("Whether it was assisted, of the shots a player made, over 5 of them.")
        for line in lines
    )
    assert sum(line == " by how far the passing around the player was from his usual:" for line in lines) == 2
    assert lines[-1] == (
        "0 games had no rate for the offense and 0 no chance loaded. 0 chances were left out for who was "
        "on the floor."
    )
    assert "the season held back" in run(
        "backtest", "creation", "--from", "2026-01-20", "--to", "2026-01-20", code=1
    )
