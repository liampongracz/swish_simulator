"""Scoring the five on defense on chances held out: who stole the ball, who was charged, and the
turnover and the shooting foul with the five defenders' rates in."""

import math
from datetime import date
from pathlib import Path

import pytest

from swish.backtest.draws import (
    AGAINST,
    DEFENDED,
    DEFENSE_FEATURES,
    FIVE_BANDS,
    FOUL_AGAINST,
    FOULER,
    RATE_FEATURES,
    READ_BY,
    STEALER,
    TURNOVER_AGAINST,
    five_band,
    registry_of,
    walk_draws,
)
from swish.common import Paths
from swish.db import visit
from swish.features import Context, build_context
from swish.models import against, draws
from swish.models.against import Defense, defense, fouler, of_the_league, stealer
from swish.models.draws import Offense, offense
from tests.backtest.test_baseline import run
from tests.features.helpers import LAKERS, NUGGETS, add_roster_spell, database, eastern, repo_registry
from tests.features.test_offense import (
    ABOVE,
    AUSTIN,
    LAKERS_FIVE,
    LEBRON,
    MID,
    NEW,
    NIKOLA,
    NUGGETS_FIVE,
    PAINT,
    Planted,
    this_season,
)
from tests.features.test_shares import OTHER_NUGGET, with_the_ball_lost

TONIGHT, DAY = "0022500615", date(2026, 1, 20)
# A player who is on neither five.
SENT_ON = 99


def plant(paths: Paths, season: int = 2025) -> None:
    """The game of 8 January that the rates are counted from, with its steals and its shooting
    fouls credited, and a game on the 20th to score: four turnovers, three of them with a steal
    and one of those by a player who wasn't on the floor, two tries that drew a shooting foul and
    two that didn't."""
    for player, team in ((LEBRON, LAKERS), (AUSTIN, LAKERS), (NEW, LAKERS), (NIKOLA, NUGGETS)):
        add_roster_spell(paths, player, team, eastern(date(2024, 10, 1), 12))
    year = season + 1
    before = this_season(paths, f"002{season % 100}00540", date(year, 1, 8), season=season)
    with_the_ball_lost(before)
    game = Planted(paths, f"002{season % 100}00615", date(year, 1, 20), season=season)
    game.add(LEBRON, "turnover", turnover_type="live", steal=NIKOLA)
    game.add(LEBRON, "turnover", turnover_type="live", steal=SENT_ON)
    game.add(AUSTIN, "turnover", turnover_type="dead")
    game.add(NIKOLA, "turnover", turnover_type="live", steal=LEBRON)
    game.add(LEBRON, "free_throws", is_shooting_foul=True, fouler=NIKOLA, fta=2, ftm=1)
    game.add(NIKOLA, "made_fg", zone=PAINT, is_shooting_foul=True, fouler=AUSTIN, fta=1, ftm=1)
    game.add(AUSTIN, "made_fg", zone=ABOVE)
    game.add(NIKOLA, "missed_fg", zone=MID)


@pytest.fixture
def paths(home: Path) -> Paths:
    paths = database(home)
    plant(paths)
    return paths


def tonight(paths: Paths) -> Context:
    registry = registry_of(repo_registry())
    with visit(paths) as db:
        return build_context(db, paths, registry, TONIGHT, eastern(DAY, 19, 15), stage=2, cached=False)


def test_the_five_on_defense_are_scored_on_the_steals_and_the_fouls_of_the_night(paths: Paths) -> None:
    with visit(paths) as db:
        drawn = walk_draws(db, DAY, DAY, "pre_tip", registry_of(repo_registry()), holdout=True)
    assert (drawn.games, drawn.without_rates, drawn.without_defense) == (1, 0, 0)
    rows = {draw: sum(drawn.draws[draw].rows.values()) for draw in DEFENDED}
    # Two steals by a defender on the floor and one by a player who wasn't. Two shooting fouls. All
    # eight chances for the turnover, and the four that weren't one for the shooting foul.
    assert rows == {STEALER: 2, FOULER: 2, TURNOVER_AGAINST: 8, FOUL_AGAINST: 4}
    assert (drawn.undefended, drawn.uncharged) == (0, 1)

    context = tonight(paths)
    rates, given = offense(context), defense(context)
    assert rates is not None and given is not None
    usual = of_the_league(given)
    # Nikola stole two of the three balls Denver took on the 8th, so he is likelier than a fifth.
    assert stealer(given, NUGGETS_FIVE)[NIKOLA] > 0.2 > stealer(given, NUGGETS_FIVE)[OTHER_NUGGET] > 0
    assert fouler(given, LAKERS_FIVE)[AUSTIN] > 0.2

    def credited(version: Defense) -> dict[str, float]:
        chances = {
            STEALER: [stealer(version, NUGGETS_FIVE)[NIKOLA], stealer(version, LAKERS_FIVE)[LEBRON]],
            FOULER: [fouler(version, NUGGETS_FIVE)[NIKOLA], fouler(version, LAKERS_FIVE)[AUSTIN]],
        }
        return {draw: math.fsum(-math.log(chance) for chance in chances[draw]) for draw in chances}

    for draw in (STEALER, FOULER):
        assert drawn.draws[draw].players[DAY] == pytest.approx(credited(given)[draw]), draw
        assert drawn.draws[draw].league[DAY] == pytest.approx(credited(usual)[draw]), draw
        assert drawn.draws[draw].league[DAY] == pytest.approx(2 * math.log(5))
        assert sum(band.rows for band in drawn.by[draw].values()) == 2 * 5
        assert sum(band.happened for band in drawn.by[draw].values()) == 2
        assert sum(band.players for band in drawn.by[draw].values()) == pytest.approx(2.0)

    def moved(version: Defense, mine: Offense) -> dict[str, float]:
        """The penalties with a version of the defenders in: every one average is the player's
        own rate alone."""

        def lost(player: int, five: tuple[int, ...], place: int) -> float:
            stolen, without = against.turnover(mine, version, player, five)
            return (stolen, without, 1 - stolen - without)[place]

        def foul(player: int, value: int, five: tuple[int, ...], happened: bool) -> float:
            chance = against.fouled_on(mine, version, player, value, five)
            return chance if happened else 1 - chance

        chances = {
            TURNOVER_AGAINST: [
                lost(LEBRON, NUGGETS_FIVE, 0),
                lost(LEBRON, NUGGETS_FIVE, 0),
                lost(AUSTIN, NUGGETS_FIVE, 1),
                lost(NIKOLA, LAKERS_FIVE, 0),
                lost(LEBRON, NUGGETS_FIVE, 2),
                lost(NIKOLA, LAKERS_FIVE, 2),
                lost(AUSTIN, NUGGETS_FIVE, 2),
                lost(NIKOLA, LAKERS_FIVE, 2),
            ],
            FOUL_AGAINST: [
                foul(LEBRON, 2, NUGGETS_FIVE, True),
                foul(NIKOLA, 2, LAKERS_FIVE, True),
                foul(AUSTIN, 3, NUGGETS_FIVE, False),
                foul(NIKOLA, 2, LAKERS_FIVE, False),
            ],
        }
        return {draw: math.fsum(-math.log(chance) for chance in chances[draw]) for draw in chances}

    for draw in AGAINST:
        assert drawn.draws[draw].players[DAY] == pytest.approx(moved(given, rates)[draw]), draw
        assert drawn.draws[draw].league[DAY] == pytest.approx(moved(usual, rates)[draw]), draw
    # The reference is the player's own rate with no defender in it.
    alone = -math.log(draws.turnover(rates, AUSTIN)[1])
    assert -math.log(against.turnover(rates, usual, AUSTIN, NUGGETS_FIVE)[1]) == pytest.approx(alone)
    # Each five is shown in the band its steals put it in, with how often a steal was expected
    # with it and without it, and how often there was one.
    bands = drawn.by[TURNOVER_AGAINST]
    assert sum(band.rows for band in bands.values()) == 8
    assert sum(band.happened for band in bands.values()) == 3
    band = bands[five_band(against.steals_against(given, NUGGETS_FIVE))]
    assert against.steals_against(given, NUGGETS_FIVE) > 1 and band.players > band.league
    assert sum(band.happened for band in drawn.by[FOUL_AGAINST].values()) == 2


def test_a_five_is_shown_by_how_it_stands_against_five_average_defenders() -> None:
    assert [five_band(low) for low in FIVE_BANDS] == [
        "under 0.85 times",
        "0.85 to 0.95 times",
        "0.95 to 1.05 times",
        "1.05 to 1.15 times",
        "1.15 times or more",
    ]
    assert five_band(0.9499) == "0.85 to 0.95 times" and five_band(3.0) == "1.15 times or more"


def test_the_draws_command_shows_the_five_on_defense(paths: Paths) -> None:
    run("db", "copy")
    lines = run("backtest", "draws", "--from", "2026-01-20", "--to", "2026-01-20", "--holdout").splitlines()
    start = lines.index(
        "The five on defense. Log loss on which of them was credited, with every defender given the "
        "league's rates and with each given his own:"
    )
    assert [line.split()[:5] for line in lines[start + 1 : start + 3]] == [
        ["who", "steals", "it", "2", "scored."],
        ["who", "is", "charged", "2", "scored."],
    ]
    assert all("League 1.6094, players " in line for line in lines[start + 1 : start + 3])
    assert lines[start + 3] == (
        "Log loss on the turnover and the shooting foul from the player's own rate alone, and with the "
        "five defenders' rates in:"
    )
    assert lines[start + 4].split()[:6] == ["turnover", "against", "the", "five", "8", "scored."]
    assert lines[start + 5].split()[:7] == ["shooting", "foul", "against", "the", "five", "4", "scored."]
    assert all(" Alone " in line and ", with the five " in line for line in lines[start + 4 : start + 6])
    stole = lines.index(
        " who steals it, by the chance a defender on the floor was given of having stolen it:"
    )
    assert lines[stole + 1].split() == ["rows", "league", "players", "happened"]
    assert sum(int(line[22:32]) for line in lines[stole + 2 : stole + 8]) == 2 * 5
    lost = lines.index(
        " turnover against the five, the share of chances lost to a steal, by how often the five steal "
        "against five average defenders:"
    )
    assert lines[lost + 1].split() == ["rows", "alone", "with", "five", "happened"]
    assert [line[2:22].strip() for line in lines[lost + 2 : lost + 7]] == [
        five_band(low) for low in FIVE_BANDS
    ]
    assert lines[-1] == (
        "0 games had no league rate for a defender. 0 chances had other than five on defense, and 1 steals "
        "and shooting fouls were credited to a player who wasn't among the five, and are left out of the "
        "defenders' scores."
    )


def test_the_tune_command_scores_the_weight_of_the_five_by_the_turnover(home: Path) -> None:
    plant(database(home), season=2024)
    run("db", "copy")
    asked = ("backtest", "tune", "D4", "--from", "2025-01-20", "--to", "2025-01-20")
    lines = run(*asked, "--draw", "turnover-against", "--set", "lineup_weight=0,1").splitlines()
    assert lines[0] == (
        "Tried 2 settings of D4 over 2025-01-20 to 2025-01-20 at the pre-tip cutoff: 1 games on 1 dates."
    )
    assert lines[1] == (
        "Log loss on turnover against the five with each player given his own rates, on 8 scored under "
        "each, the best first:"
    )
    assert lines[2].split() == ["lineup_weight", "log", "loss"]
    assert sorted(line.split()[0] for line in lines[3:5]) == ["0", "1"]
    assert sum(line.endswith("   the registry's") for line in lines[3:5]) == 1
    # A defender's rate is tuned by a draw that reads it.
    assert READ_BY[STEALER] == READ_BY[FOULER] == DEFENSE_FEATURES == ("D4", "D7")
    assert READ_BY[TURNOVER_AGAINST] == READ_BY[FOUL_AGAINST] == (*RATE_FEATURES, *DEFENSE_FEATURES)
    refused = run(*asked, "--draw", "rebound", "--k", "5", code=1)
    assert "The draw of rebound is scored from C4, C9, C10, D3, D6, and D4 isn't one of them" in refused
    lines = run("backtest", "tune", "D7", *asked[3:], "--draw", "fouler", "--k", "5,800").splitlines()
    assert lines[1] == (
        "Log loss on who is charged with each player given his own rates, on 2 scored under each, the "
        "best first:"
    )
