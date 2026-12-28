"""Scoring the draws of a chance on chances held out."""

import math
from datetime import date
from pathlib import Path

import pytest

from swish.backtest.draws import (
    DRAWS,
    EVERY,
    FEATURES,
    FOUL,
    FREE_THROW,
    MAKE,
    ROLE_PRIORS,
    THROUGH,
    TURNOVER,
    WHO,
    WITH_A_STEAL,
    WITHOUT_ONE,
    ZONE,
    Draw,
    band_of,
    only,
    registry_of,
    walk_draws,
    walk_draws_each,
    with_role_priors,
)
from swish.backtest.errors import BacktestError
from swish.backtest.scoring import PROBABILITY_FLOOR
from swish.backtest.tune import settings_to_try
from swish.common import Paths
from swish.db import visit
from swish.features import build_context
from swish.models.draws import (
    Offense,
    fouled_on,
    free_throw,
    makes,
    makes_through,
    of_the_league,
    offense,
    turnover,
    who_ends,
    zones,
)
from tests.backtest.test_baseline import run
from tests.features.helpers import (
    LAKERS,
    NUGGETS,
    add_roster_spell,
    batch,
    database,
    eastern,
    repo_registry,
    set_free_throws,
)
from tests.features.test_offense import (
    ABOVE,
    AUSTIN,
    CORNER,
    LAKERS_FIVE,
    LEBRON,
    MID,
    NEW,
    NIKOLA,
    NUGGETS_FIVE,
    PAINT,
    RIM,
    Planted,
    this_season,
)

TONIGHT, DAY = "0022500615", date(2026, 1, 20)
# The draws these games can be scored on. Nobody was credited beside a shooter on the 8th, so the
# league has no share for the assist, the block and the rebound, which tests/backtest/test_credits.py
# scores.
SCORED = DRAWS[:7]
# A Laker on the floor whom no roster has, and a player who is on neither five.
UNLISTED, SENT_ON = 13, 99


@pytest.fixture
def paths(home: Path) -> Paths:
    """The game of 8 January that the players' rates are counted from, and a game on the 20th with
    eight chances to score. Nikola's made shot through a foul has a free throw, which he made, and
    the fouled miss of the player sent on has two, of which he made one."""
    paths = database(home)
    with batch(paths):
        for player, team in ((LEBRON, LAKERS), (AUSTIN, LAKERS), (NEW, LAKERS), (NIKOLA, NUGGETS)):
            add_roster_spell(paths, player, team, eastern(date(2025, 10, 1), 12))
        this_season(paths)
        game = Planted(paths, TONIGHT, DAY)
        game.shots(LEBRON, MID, 1, 0)
        game.add(LEBRON, "turnover", turnover_type="live")
        game.shots(AUSTIN, ABOVE, 0, 1, start_type="live_turnover", seconds=4.0)
        game.add(NIKOLA, "made_fg", zone=PAINT, is_shooting_foul=True, fta=1, ftm=1)
        game.add(None, "turnover", turnover_type="dead")
        game.shots(UNLISTED, RIM, 0, 1)
        game.add(LEBRON, "missed_fg", zone=ABOVE, is_heave=True)
        game.add(SENT_ON, "free_throws", is_shooting_foul=True, fta=2, ftm=1)
    return paths


def rates_tonight(paths: Paths) -> Offense:
    registry = registry_of(repo_registry())
    with visit(paths) as db:
        context = build_context(db, paths, registry, TONIGHT, eastern(DAY, 19, 15), stage=2, cached=False)
    rates = offense(context)
    assert rates is not None
    return rates


def test_only_the_features_the_draws_read_are_built() -> None:
    registry = registry_of(repo_registry())
    assert tuple(declared.feature_id for declared in registry.at_stage(2)) == FEATURES
    assert registry.at_stage(1) == ()
    with pytest.raises(BacktestError, match="The registry has no Z9"):
        registry_of(repo_registry(), ("C1", "Z9"))


def test_each_draw_is_scored_on_the_chances_it_has_something_to_say_of(paths: Paths) -> None:
    with visit(paths) as db:
        drawn = walk_draws(db, DAY, DAY, "pre_tip", registry_of(repo_registry()), holdout=True)
    assert (drawn.games, drawn.dates, drawn.without_rates, drawn.without_chances) == (1, 1, 0, 0)
    # The heave is left out. The free throws of the player sent on are in no five.
    assert (drawn.unplaced, drawn.short_handed) == (1, 0)
    assert (drawn.without_shares, drawn.uncredited) == (1, 0)
    assert all(drawn.draws[draw].compared() is None for draw in DRAWS[7:])
    rows = {draw: sum(drawn.draws[draw].rows.values()) for draw in SCORED}
    # Who ended it: every chance but the heave and the trip of the player sent on. Whether it was a
    # turnover: every one a player ended. The zone: the four attempts. Whether it drew a foul: the
    # four attempts and the fouled miss. Make or miss: the three attempts that drew no foul.
    # Through a foul: the two that drew one. And the three free throws.
    assert rows == {WHO: 6, TURNOVER: 6, ZONE: 4, FOUL: 5, MAKE: 3, THROUGH: 2, FREE_THROW: 3}

    rates = rates_tonight(paths)
    league = of_the_league(rates)

    def losses(version: Offense) -> dict[str, float]:
        lakers, nuggets = who_ends(version, LAKERS_FIVE), who_ends(version, NUGGETS_FIVE)
        ended = [
            lakers[LEBRON],
            lakers[LEBRON],
            lakers[AUSTIN],
            nuggets[NIKOLA],
            nuggets[None],
            lakers[UNLISTED],
        ]
        live, dead = turnover(version, LEBRON)
        lost = [1 - live - dead, live]
        lost += [1 - sum(turnover(version, one)) for one in (AUSTIN, NIKOLA, UNLISTED, SENT_ON)]
        shot = [
            zones(version, LEBRON)[2],
            zones(version, AUSTIN, in_transition=True)[4],
            zones(version, NIKOLA)[1],
            zones(version, UNLISTED)[0],
        ]
        made = [
            makes(version, LEBRON, MID),
            1 - makes(version, AUSTIN, ABOVE),
            1 - makes(version, UNLISTED, RIM),
        ]
        drew = [
            1 - fouled_on(version, LEBRON, 2),
            1 - fouled_on(version, AUSTIN, 3),
            fouled_on(version, NIKOLA, 2),
            1 - fouled_on(version, UNLISTED, 2),
            fouled_on(version, SENT_ON, 2),
        ]
        through = [makes_through(version, NIKOLA, 2), 1 - makes_through(version, SENT_ON, 2)]
        thrown = [free_throw(version, NIKOLA), free_throw(version, SENT_ON), 1 - free_throw(version, SENT_ON)]
        chances = {
            WHO: ended,
            TURNOVER: lost,
            ZONE: shot,
            FOUL: drew,
            MAKE: made,
            THROUGH: through,
            FREE_THROW: thrown,
        }
        # A chance of nothing or of everything is held a little off it, as the score holds it: no
        # three had drawn a foul, so Austin's was sure not to.
        held = {
            draw: [min(max(chance, PROBABILITY_FLOOR), 1 - PROBABILITY_FLOOR) for chance in chances[draw]]
            for draw in SCORED
        }
        return {draw: math.fsum(-math.log(chance) for chance in held[draw]) for draw in SCORED}

    for draw in SCORED:
        assert drawn.draws[draw].players[DAY] == pytest.approx(losses(rates)[draw]), draw
        assert drawn.draws[draw].league[DAY] == pytest.approx(losses(league)[draw]), draw
        compared = drawn.draws[draw].compared()
        assert compared is not None and compared.rows == rows[draw] and compared.dates == 1
        assert compared.new == pytest.approx(losses(rates)[draw] / rows[draw])
    # LeBron ended more than his share on the 8th, so his chance of ending one is above a fifth,
    # and the players' rates are better on who ended these.
    assert who_ends(rates, LAKERS_FIVE)[LEBRON] > who_ends(league, LAKERS_FIVE)[LEBRON]
    # The player no roster has is given the league's rates, strength and all.
    assert makes(rates, UNLISTED, RIM) == makes(league, UNLISTED, RIM)


def test_what_was_expected_is_set_against_what_happened(paths: Paths) -> None:
    with visit(paths) as db:
        drawn = walk_draws(db, DAY, DAY, "pre_tip", registry_of(repo_registry()), holdout=True)
    rates = rates_tonight(paths)
    # A row for each of the five on the floor in each of the five chances a player in a five ended.
    # The turnover charged to Denver has its five in the rows, and nobody ended it.
    by_band = drawn.by[WHO]
    assert sum(band.rows for band in by_band.values()) == 6 * 5
    assert sum(band.happened for band in by_band.values()) == 5
    # LeBron, Austin and Nikola were each given 20 to 25 percent: two of them in each of the Lakers'
    # four chances and one in each of Denver's two. They ended four of the five.
    busy = by_band[band_of(who_ends(rates, LAKERS_FIVE)[LEBRON])]
    assert (busy.rows, busy.happened) == (10, 4) and busy.players > busy.league
    assert busy.league == pytest.approx(10 * who_ends(of_the_league(rates), LAKERS_FIVE)[LEBRON])
    assert band_of(0.0) == "0% to 10%" and band_of(0.2) == "20% to 25%" and band_of(0.31) == "30% or more"
    steals = drawn.by[TURNOVER][WITH_A_STEAL]
    assert (steals.rows, steals.happened, drawn.by[TURNOVER][WITHOUT_ONE].happened) == (6, 1, 0)
    assert steals.league == pytest.approx(6 * turnover(of_the_league(rates), LEBRON)[0])
    # Each of the four attempts has a row for each zone.
    assert {zone: (one.rows, one.happened) for zone, one in drawn.by[ZONE].items()} == {
        RIM: (4, 1),
        PAINT: (4, 1),
        MID: (4, 1),
        "corner_three": (4, 0),
        ABOVE: (4, 1),
    }
    assert sum(one.players for one in drawn.by[ZONE].values()) == pytest.approx(4.0)
    assert {zone: (one.rows, one.happened) for zone, one in drawn.by[MAKE].items()} == {
        MID: (1, 1),
        ABOVE: (1, 0),
        RIM: (1, 0),
    }
    # Two of the four tries worth two drew a foul, and one of those went in. Austin's three drew none.
    assert {worth: (one.rows, one.happened) for worth, one in drawn.by[FOUL].items()} == {
        "twos": (4, 2),
        "threes": (1, 0),
    }
    assert {worth: (one.rows, one.happened) for worth, one in drawn.by[THROUGH].items()} == {"twos": (2, 1)}
    thrown = drawn.by[FREE_THROW][EVERY]
    assert (thrown.rows, thrown.happened) == (3, 2)
    # LeBron made 6 of 8 on the 8th and Nikola 1 of 2, so Nikola's free throw was less likely to go
    # in than the league's, and the player nobody has a line for has the league's.
    assert free_throw(rates, NIKOLA) < free_throw(rates, SENT_ON) == pytest.approx(0.7, abs=1e-6)
    assert thrown.league == pytest.approx(3 * 0.7, abs=1e-5)


def test_a_game_with_no_league_rate_behind_it_or_no_chance_is_counted_and_not_scored(paths: Paths) -> None:
    # A game on the 20th with its result and no play-by-play.
    Planted(paths, "0022500617", DAY)
    with visit(paths) as db:
        drawn = walk_draws(db, date(2026, 1, 8), DAY, "pre_tip", registry_of(repo_registry()), holdout=True)
        # On the 8th the league hadn't ended a chance.
        assert (drawn.games, drawn.dates, drawn.without_rates, drawn.without_chances) == (3, 2, 1, 1)
        assert sum(drawn.draws[WHO].rows.values()) == 6
        with pytest.raises(BacktestError, match="the season held back"):
            walk_draws(db, DAY, DAY, "pre_tip", registry_of(repo_registry()))


def test_a_draw_with_no_row_has_nothing_to_compare() -> None:
    assert Draw().compared() is None


def test_the_draws_command_gives_each_draws_log_loss_and_what_was_expected(paths: Paths) -> None:
    run("db", "copy")
    lines = run("backtest", "draws", "--from", "2026-01-20", "--to", "2026-01-20", "--holdout").splitlines()
    assert lines[0] == (
        "Scored the draws of 1 games on 1 dates, 2026-01-20 to 2026-01-20, each game as known at the "
        "pre_tip run and with the five on the floor known."
    )
    assert lines[1].startswith("Log loss on each draw, with every player given the league's rates")
    scored = [line.split()[: line.split().index("scored.")] for line in lines[2:9]]
    assert scored == [
        ["who", "ends", "it", "6"],
        ["turnover", "6"],
        ["shot", "zone", "4"],
        ["shooting", "foul", "5"],
        ["make", "or", "miss", "3"],
        ["through", "a", "foul", "2"],
        ["free", "throw", "3"],
    ]
    assert all("in 90% of resamples of the dates). Better in" in line for line in lines[2:9])
    assert [line.split() for line in lines[9:12]] == [
        [draw, "nothing", "to", "score."] for draw in ("assist", "block", "rebound")
    ]
    assert lines[12] == "How often each thing was expected under each, and how often it happened:"
    assert lines[13] == " who ends it, by the chance a player on the floor was given:"
    assert lines[14].split() == ["rows", "league", "players", "happened"]
    assert [line.strip().split("  ")[0] for line in lines[15:21]] == [
        "0% to 10%",
        "10% to 15%",
        "15% to 20%",
        "20% to 25%",
        "25% to 30%",
        "30% or more",
    ]
    assert " turnover, by its kind:" in lines and " make or miss, the share made, by zone:" in lines
    assert any(line.split()[:3] == ["above", "break", "three"] for line in lines)
    assert " shooting foul, the share of tries that drew one, a fouled miss counted as a try:" in lines
    assert " through a foul, the share of fouled tries that went in:" in lines
    thrown = lines.index(" free throw, the share made on the trips from a shooting foul:")
    # The league made 7 of 10. Nikola's 1 of 2 is pulled toward that by the registry's 30, and the
    # player sent on has the league's for both of his.
    players = ((1 + 30 * 0.7) / 32 + 2 * 0.7) / 3
    assert lines[thrown + 2].split() == ["every", "one", "3", "70.0%", f"{players:.1%}", "66.7%"]
    assert lines[-3] == (
        "0 games had no league rate to draw from and 0 had no chance loaded. 1 chances were ended by a "
        "player who wasn't one of the five on the floor and 0 had other than five on it, and are left "
        "out of who ends it."
    )
    assert lines[-2] == (
        "1 games had no league share to draw the assist, the block and the rebound from. 0 makes and "
        "misses had a shooter or a player credited who wasn't among the five of his side, and are left "
        "out of those three."
    )
    # Nobody was credited with a steal or charged with a foul before tonight.
    assert lines[-1].startswith("1 games had no league rate for a defender. 0 chances had other than five")
    assert "  who steals it   nothing to score." in lines
    assert "  shooting foul against the five    nothing to score." in lines
    assert "  make at the rim against the five  nothing to score." in lines
    refused = run("backtest", "draws", "--from", "2026-01-20", "--to", "2026-01-20", code=1)
    assert "the season held back" in refused


def test_several_registries_are_scored_in_one_walk_as_each_is_alone(paths: Paths) -> None:
    settings = settings_to_try(only(repo_registry()), "C8", {"k": [5.0]})
    assert [dict(setting.numbers)["k"] for setting in settings] == [5.0, 150.0]
    with visit(paths) as db:
        both = walk_draws_each(db, DAY, DAY, "pre_tip", [one.registry for one in settings], holdout=True)
        alone = [walk_draws(db, DAY, DAY, "pre_tip", one.registry, holdout=True) for one in settings]
    for together, apart in zip(both, alone, strict=True):
        assert (together.games, together.dates, together.unplaced) == (
            apart.games,
            apart.dates,
            apart.unplaced,
        )
        for draw in DRAWS:
            assert together.draws[draw].players == apart.draws[draw].players, draw
            assert together.draws[draw].league == apart.draws[draw].league, draw
    # A smaller k leaves LeBron's own turnovers of the 8th with more say, so the two differ on the
    # turnover, and on no draw that turnovers have nothing to do with.
    assert both[0].draws[TURNOVER].players != both[1].draws[TURNOVER].players
    assert both[0].draws[WHO].players == both[1].draws[WHO].players
    assert both[0].draws[TURNOVER].league == both[1].draws[TURNOVER].league


@pytest.fixture
def earlier(home: Path) -> Paths:
    """The same two games a season earlier, in a season that may be tuned on: 8 and 20 January 2025."""
    paths = database(home)
    with batch(paths):
        for player, team in ((LEBRON, LAKERS), (AUSTIN, LAKERS), (NIKOLA, NUGGETS)):
            add_roster_spell(paths, player, team, eastern(date(2024, 10, 1), 12))
        before = Planted(paths, "0022400540", date(2025, 1, 8), season=2024)
        before.add(LEBRON, "turnover", 6, turnover_type="live")
        before.shots(LEBRON, MID, 2, 2)
        before.shots(AUSTIN, ABOVE, 2, 6)
        before.shots(AUSTIN, CORNER, 1, 1)
        before.shots(NIKOLA, PAINT, 6, 4, start_type="defensive_rebound", seconds=5.0)
        before.shots(NIKOLA, RIM, 5, 5)
        before.add(NIKOLA, "free_throws", is_shooting_foul=True, fta=2, ftm=1)
        set_free_throws(paths, "0022400540", NIKOLA, 1, 2)
        game = Planted(paths, "0022400615", date(2025, 1, 20), season=2024)
        game.add(LEBRON, "turnover", 3, turnover_type="live")
        game.shots(LEBRON, MID, 1, 0)
        game.shots(AUSTIN, ABOVE, 0, 2)
    return paths


def test_the_tune_command_lists_a_features_settings_by_a_draw(earlier: Paths) -> None:
    run("db", "copy")
    asked = ("backtest", "tune", "C8", "--from", "2025-01-20", "--to", "2025-01-20")
    lines = run(*asked, "--draw", "turnover", "--k", "5,1000").splitlines()
    assert lines[0] == (
        "Tried 3 settings of C8 over 2025-01-20 to 2025-01-20 at the pre-tip cutoff: 1 games on 1 dates."
    )
    assert lines[1] == (
        "Log loss on turnover with each player given his own rates, on 6 scored under each, the best first:"
    )
    assert lines[2].split() == ["k", "log", "loss"]
    # LeBron lost 6 of the 10 chances he ended on the 8th and 3 of 4 tonight, so the less his rate
    # is pulled toward the league's, the better.
    listed = [line.split() for line in lines[3:6]]
    assert [words[0] for words in listed] == ["5", "150", "1000"]
    assert [float(words[1]) for words in listed] == sorted(float(words[1]) for words in listed)
    assert lines[4].endswith("   the registry's")
    assert lines[6] == "The best is k 5."
    assert lines[7].startswith("  It against the registry's, on the 6 both scored: -")
    assert lines[8].startswith("The best of 3 settings looks better than it is.")
    # With the registry's own setting the best, there is nothing to compare.
    assert (
        run(*asked, "--draw", "turnover", "--k", "1000").splitlines()[-1]
        == "The registry's setting is the best."
    )


def test_the_role_prior_is_a_setting_the_tune_command_can_try(earlier: Paths) -> None:
    run("db", "copy")
    asked = ("backtest", "tune", "C2", "--from", "2025-01-20", "--to", "2025-01-20")
    lines = run(*asked, "--draw", "zone", "--set", "role_prior=0,1").splitlines()
    assert lines[0] == (
        "Tried 2 settings of C2 over 2025-01-20 to 2025-01-20 at the pre-tip cutoff: 1 games on 1 dates."
    )
    assert lines[2].split() == ["role_prior", "log", "loss"]
    assert sorted(line.split()[0] for line in lines[3:5]) == ["0", "1"]


def test_the_role_priors_command_scores_every_draw_with_the_switch_off_and_on(earlier: Paths) -> None:
    run("db", "copy")
    lines = run("backtest", "role-priors", "--from", "2025-01-20", "--to", "2025-01-20").splitlines()
    assert lines[0].startswith("Scored the draws of 1 games on 1 dates, 2025-01-20 to 2025-01-20")
    assert lines[0].endswith("with the role prior off and on in C2, C4, C5, C8, C9, C10, D3, D4, D6, D7.")
    assert lines[1] == "Log loss with each player given his own rates. Lower is better:"
    # No box score says what anybody is, so no role has a rate and the two are one.
    scored = {line.strip().split(",")[0]: line for line in lines[2:-1]}
    assert {"who ends it", "turnover", "shot zone", "make or miss"} <= set(scored)
    assert ": +0.00000 (" in scored["shot zone"]
    assert scored["shot zone"].endswith("of them, and in 0 of 1 seasons.")
    assert lines[-1].startswith("0 games had no rate yet")
    switched = with_role_priors(repo_registry())
    assert {switched.features[feature].tuned["role_prior"] for feature in ROLE_PRIORS} == {1.0}
    assert with_role_priors(switched, on=False).features["C2"].tuned["role_prior"] == 0.0


def test_tuning_by_a_draw_says_plainly_what_it_cannot_do(earlier: Paths) -> None:
    run("db", "copy")
    asked = ("backtest", "tune", "C8", "--from", "2025-01-20", "--to", "2025-01-20")
    assert "There is no draw called points. The draws are who, turnover, zone" in run(
        *asked, "--draw", "points", "--k", "5", code=1
    )
    refused = run(
        "backtest",
        "tune",
        "I1",
        "--from",
        "2025-01-20",
        "--to",
        "2025-01-20",
        "--draw",
        "who",
        "--k",
        "5",
        code=1,
    )
    assert (
        "The draw of who ends it is scored from C1, C2, C3, C5, C7, C8, and I1 isn't one of them" in refused
    )
    assert "Give at least one value to try" in run(*asked, "--draw", "turnover", code=1)
    # No free throw was taken on the 20th.
    assert "No chance was scored on free throw under one of the settings" in run(
        *asked, "--draw", "free-throw", "--k", "5", code=1
    )
    # The season held back is never tuned on.
    Planted(earlier, TONIGHT, DAY)
    run("db", "copy")
    assert "reaches into 2025-26, the season held back" in run(
        "backtest",
        "tune",
        "C8",
        "--from",
        "2026-01-20",
        "--to",
        "2026-01-20",
        "--draw",
        "turnover",
        "--k",
        "5",
        code=1,
    )
