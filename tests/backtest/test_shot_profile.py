"""Scoring the shot profile a defense allows, on a game planted by hand."""

from datetime import date
from pathlib import Path

import pytest

from swish.backtest.draws import only
from swish.backtest.errors import BacktestError
from swish.backtest.shot_profile import (
    BANDS,
    FEATURES,
    RIM_OF_TWOS,
    THREES,
    shot_profile_registry,
    walk_shot_profile,
    walk_shot_profile_each,
)
from swish.backtest.tendencies import _loss
from swish.backtest.tune import settings_to_try
from swish.common import FeaturesSettings, Paths
from swish.db import transaction, visit
from swish.features import Context, build_context
from swish.models import against
from swish.models.draws import ZONES, offense, value_of
from swish.models.shot_profile import more_at_rim, more_threes, shot_profile
from tests.backtest.test_baseline import run
from tests.backtest.test_defense import plant
from tests.features.helpers import LAKERS, NUGGETS, database, eastern, repo_registry
from tests.features.test_offense import (
    ABOVE,
    AUSTIN,
    LAKERS_FIVE,
    LEBRON,
    MID,
    NIKOLA,
    NUGGETS_FIVE,
    PAINT,
    RIM,
)

TONIGHT, DAY = "0022500615", date(2026, 1, 20)
# The field goal attempts of the 20th: who took each and from where. All are in the half court.
SHOTS = ((NIKOLA, PAINT), (AUSTIN, ABOVE), (NIKOLA, MID), (LEBRON, RIM), (LEBRON, RIM))


def planted(paths: Paths, season: int = 2025) -> None:
    """The games the five on defense are scored on, with each team's possessions counted, as a
    loaded game's are, so that a team's fit reads them."""
    plant(paths, season)
    with visit(paths) as db, transaction(db):
        db.execute("UPDATE core.team_games SET possessions = 100")


@pytest.fixture
def paths(home: Path) -> Paths:
    paths = database(home)
    planted(paths)
    return paths


def loose() -> FeaturesSettings:
    """The repository's registry with a team's effect pulled toward nothing by next to no games, so
    that one game of January leaves each defense a number to see."""
    features = repo_registry()
    entry = features.features["E4"]
    changed = entry.model_copy(update={"k": 0.01, "tuned": entry.tuned | {"weight": 1.0}})
    return features.model_copy(update={"features": features.features | {"E4": changed}})


def tonight(paths: Paths) -> Context:
    registry = shot_profile_registry(loose())
    with visit(paths) as db:
        return build_context(db, paths, registry, TONIGHT, eastern(DAY, 19, 15), stage=2, cached=False)


def test_only_what_the_shot_zone_reads_is_built() -> None:
    registry = shot_profile_registry(repo_registry())
    built = {declared.feature_id for declared in registry.at_stage(2)}
    assert built == set(FEATURES) == {"C1", "C2", "C3", "C5", "C7", "C8", "D1", "D4", "D5", "D7", "E4"}


def test_each_attempt_and_each_two_is_scored_with_the_team_in_and_without(paths: Paths) -> None:
    registry = shot_profile_registry(loose())
    with visit(paths) as db:
        scored = walk_shot_profile(db, DAY, DAY, "pre_tip", registry, holdout=True)
        with pytest.raises(BacktestError, match="the season held back"):
            walk_shot_profile(db, DAY, DAY, "pre_tip", registry)
    assert (scored.games, scored.dates, scored.without_numbers, scored.without_chances) == (1, 1, 0, 0)
    context = tonight(paths)
    teams, rates, defended = shot_profile(context), offense(context), against.defense(context)
    assert teams is not None and rates is not None and defended is not None
    # The 8th left each defense a number of its own.
    assert more_threes(teams, LAKERS) != 0 and more_at_rim(teams, NUGGETS) != 0

    threes_with = threes_alone = rim_with = rim_alone = 0.0
    twos = 0
    for player_id, zone in SHOTS:
        defending, five = (NUGGETS, NUGGETS_FIVE) if player_id in LAKERS_FIVE else (LAKERS, LAKERS_FIVE)
        plain = against.zones(rates, defended, player_id, sorted(five))
        moved = against.zones(
            rates,
            defended,
            player_id,
            sorted(five),
            more_threes=more_threes(teams, defending),
            more_at_rim=more_at_rim(teams, defending),
        )
        three_zones = [at for at, one in enumerate(ZONES) if value_of(one) == 3]
        is_three = value_of(zone) == 3
        threes_with += _loss(sum(moved[at] for at in three_zones), is_three, 1)
        threes_alone += _loss(sum(plain[at] for at in three_zones), is_three, 1)
        if not is_three:
            twos += 1
            rim = ZONES.index(RIM)
            moved_twos, plain_twos = (1 - sum(mix[at] for at in three_zones) for mix in (moved, plain))
            rim_with += _loss(moved[rim] / moved_twos, zone == RIM, 1)
            rim_alone += _loss(plain[rim] / plain_twos, zone == RIM, 1)
    threes = scored.draws[THREES]
    assert threes.rows[DAY] == 5
    assert threes.players[DAY] == pytest.approx(threes_with)
    assert threes.league[DAY] == pytest.approx(threes_alone)
    assert sum(band.happened for band in scored.by[THREES].values()) == 1
    at_rim = scored.draws[RIM_OF_TWOS]
    assert at_rim.rows[DAY] == twos == 4
    assert at_rim.players[DAY] == pytest.approx(rim_with)
    assert at_rim.league[DAY] == pytest.approx(rim_alone)
    assert sum(band.rows for band in scored.by[RIM_OF_TWOS].values()) == 4
    assert sum(band.happened for band in scored.by[RIM_OF_TWOS].values()) == 2
    assert scored.bands == (BANDS, BANDS)


def test_several_registries_are_scored_in_one_walk_as_each_is_alone(paths: Paths) -> None:
    settings = settings_to_try(only(loose(), FEATURES), "E4", {"weight": [0.0]})
    assert [dict(setting.numbers)["weight"] for setting in settings] == [0.0, 1.0]
    registries = [one.registry for one in settings]
    with visit(paths) as db:
        both = walk_shot_profile_each(db, DAY, DAY, "pre_tip", registries, holdout=True)
        apart = [walk_shot_profile(db, DAY, DAY, "pre_tip", one, holdout=True) for one in registries]
    for together, alone in zip(both, apart, strict=True):
        for name in (THREES, RIM_OF_TWOS):
            assert together.draws[name].players == alone.draws[name].players, name
    # With none of a team's effect used, the players stand alone.
    for name in (THREES, RIM_OF_TWOS):
        assert both[0].draws[name].players[DAY] == pytest.approx(both[0].draws[name].league[DAY])
        assert both[1].draws[name].players[DAY] != pytest.approx(both[1].draws[name].league[DAY])


def test_the_shot_profile_command_gives_each_score_and_what_was_expected(paths: Paths) -> None:
    run("db", "copy")
    lines = run(
        "backtest", "shot-profile", "--from", "2026-01-20", "--to", "2026-01-20", "--holdout"
    ).splitlines()
    assert lines[0] == (
        "Scored the shot profile allowed in 1 games on 1 dates, 2026-01-20 to 2026-01-20, each game as "
        "known at the pre_tip run."
    )
    assert lines[1].startswith("threes allowed is whether each attempt was a three, and twos at the rim")
    assert lines[2].split()[:4] == ["threes", "allowed", "5", "scored."]
    assert lines[3].split()[:7] == ["twos", "at", "the", "rim", "allowed", "4", "scored."]
    assert lines[4].startswith("What was expected under each and what happened")
    assert lines[5] == " threes allowed, the share of attempts that were threes, a row an attempt:"
    assert lines[6].split() == ["rows", "players", "teams", "happened"]
    assert [line[2:28].strip() for line in lines[7:12]] == [
        "2 points or more below",
        "0.5 to 2 points below",
        "within 0.5 points",
        "0.5 to 2 points above",
        "2 points or more above",
    ]
    assert lines[12] == " twos at the rim allowed, the share of twos at the rim, a row a two:"
    assert lines[-1] == "0 games had no league number to start from and 0 had no attempt loaded."
    assert "the season held back" in run(
        "backtest", "shot-profile", "--from", "2026-01-20", "--to", "2026-01-20", code=1
    )


def test_the_tune_command_scores_the_shot_profile(home: Path) -> None:
    planted(database(home), 2024)
    run("db", "copy")
    asked = ("backtest", "tune", "E4", "--from", "2025-01-20", "--to", "2025-01-20")
    lines = run(*asked, "--draw", "team-threes", "--set", "weight=0,0.5").splitlines()
    assert lines[0] == (
        "Tried 3 settings of E4 over 2025-01-20 to 2025-01-20 at the pre-tip cutoff: 1 games on 1 dates."
    )
    assert lines[1] == (
        "Log loss on whether an attempt was a three, with what the defending team adds, on 5 scored under "
        "each, the best first:"
    )
    assert lines[2].split() == ["weight", "log", "loss"]
    rim = run(*asked, "--draw", "team-rim", "--k", "5").splitlines()
    assert rim[1].startswith("Log loss on whether a two was at the rim, with what the defending team adds")
    assert rim[2].split() == ["k", "log", "loss"]
    refused = run(
        "backtest", "tune", "D7", "--from", "2025-01-20", "--to", "2025-01-20",
        "--draw", "team-rim", "--k", "5", code=1,
    )  # fmt: skip
    assert "The draw of twos at the rim allowed is scored from E4, and D7 isn't one of them" in refused
