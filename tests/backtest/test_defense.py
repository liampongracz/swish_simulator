"""Scoring the five on defense on chances held out: who stole the ball, who was charged, and the
turnover, the shooting foul, the shot zone and the make at the rim with the five defenders in."""

import math
from datetime import date
from pathlib import Path

import pytest

from swish.backtest.draws import (
    AGAINST,
    DEFENDED,
    DEFENSE_FEATURES,
    DRAWS,
    FIVE_BANDS,
    FOUL_AGAINST,
    FOULER,
    MAKE_AGAINST,
    RATE_FEATURES,
    READ_BY,
    RESTS,
    RIM_AGAINST,
    STEALER,
    THREES_AGAINST,
    TURNOVER_AGAINST,
    ZONE_AGAINST,
    effect_band,
    effect_bands,
    five_band,
    registry_of,
    walk_draws,
    walk_draws_each,
    with_rest,
)
from swish.backtest.errors import BacktestError
from swish.common import Paths
from swish.db import visit
from swish.features import Context, build_context
from swish.models import against, draws
from swish.models.against import Defense, defense, fouler, of_the_league, stealer
from swish.models.draws import ZONES, Offense, offense
from tests.backtest.test_baseline import run
from tests.features.helpers import (
    LAKERS,
    NUGGETS,
    add_roster_spell,
    add_stint,
    batch,
    database,
    eastern,
    repo_registry,
)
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
    RIM,
    Planted,
    this_season,
)
from tests.features.test_shares import OTHER_NUGGET, with_the_ball_lost

TONIGHT, DAY = "0022500615", date(2026, 1, 20)
# A player who is on neither five.
SENT_ON = 99
# Denver's five with a reserve in Nikola's place.
WITHOUT_NIKOLA = (26, *NUGGETS_FIVE[1:])


def plant(paths: Paths, season: int = 2025) -> None:
    """The game of 8 January that the rates are counted from, with its steals and its shooting
    fouls credited, and a stint with Nikola off the floor in which the Lakers got to the rim and
    shot threes, where with him on it they settled for midrange. Then a game on the 20th to score:
    four turnovers, three of them with a steal and one of those by a player who wasn't on the
    floor, two tries that drew a shooting foul, and four shots that didn't, two of them at the
    rim."""
    with batch(paths):
        for player, team in ((LEBRON, LAKERS), (AUSTIN, LAKERS), (NEW, LAKERS), (NIKOLA, NUGGETS)):
            add_roster_spell(paths, player, team, eastern(date(2024, 10, 1), 12))
        year = season + 1
        before = this_season(paths, f"002{season % 100}00540", date(year, 1, 8), season=season)
        with_the_ball_lost(before)
        add_stint(paths, before.game_id, 2, WITHOUT_NIKOLA, LAKERS_FIVE)
        before.add(LEBRON, "made_fg", 8, zone=RIM, stint=2)
        before.add(AUSTIN, "made_fg", 6, zone=ABOVE, stint=2)
        before.add(LEBRON, "missed_fg", 6, zone=MID)
        before.add(AUSTIN, "missed_fg", 6, zone=MID)
        game = Planted(paths, f"002{season % 100}00615", date(year, 1, 20), season=season)
        game.add(LEBRON, "turnover", turnover_type="live", steal=NIKOLA)
        game.add(LEBRON, "turnover", turnover_type="live", steal=SENT_ON)
        game.add(AUSTIN, "turnover", turnover_type="dead")
        game.add(NIKOLA, "turnover", turnover_type="live", steal=LEBRON)
        game.add(LEBRON, "free_throws", is_shooting_foul=True, fouler=NIKOLA, fta=2, ftm=1)
        game.add(NIKOLA, "made_fg", zone=PAINT, is_shooting_foul=True, fouler=AUSTIN, fta=1, ftm=1)
        game.add(AUSTIN, "made_fg", zone=ABOVE)
        game.add(NIKOLA, "missed_fg", zone=MID)
        game.add(LEBRON, "missed_fg", zone=RIM)
        game.add(LEBRON, "made_fg", zone=RIM)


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
    # ten chances for the turnover, and the six that weren't one for the shooting foul. The five
    # field goal attempts for the zone, and the two at the rim that drew no foul for the make.
    assert rows == {
        STEALER: 2,
        FOULER: 2,
        TURNOVER_AGAINST: 10,
        FOUL_AGAINST: 6,
        ZONE_AGAINST: 5,
        MAKE_AGAINST: 2,
    }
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

        def zone(player: int, where: str, five: tuple[int, ...]) -> float:
            return against.zones(mine, version, player, five)[ZONES.index(where)]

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
                lost(LEBRON, NUGGETS_FIVE, 2),
                lost(LEBRON, NUGGETS_FIVE, 2),
            ],
            FOUL_AGAINST: [
                foul(LEBRON, 2, NUGGETS_FIVE, True),
                foul(NIKOLA, 2, LAKERS_FIVE, True),
                foul(AUSTIN, 3, NUGGETS_FIVE, False),
                foul(NIKOLA, 2, LAKERS_FIVE, False),
                foul(LEBRON, 2, NUGGETS_FIVE, False),
                foul(LEBRON, 2, NUGGETS_FIVE, False),
            ],
            ZONE_AGAINST: [
                zone(NIKOLA, PAINT, LAKERS_FIVE),
                zone(AUSTIN, ABOVE, NUGGETS_FIVE),
                zone(NIKOLA, MID, LAKERS_FIVE),
                zone(LEBRON, RIM, NUGGETS_FIVE),
                zone(LEBRON, RIM, NUGGETS_FIVE),
            ],
            MAKE_AGAINST: [
                1 - against.makes(mine, version, LEBRON, RIM, NUGGETS_FIVE),
                against.makes(mine, version, LEBRON, RIM, NUGGETS_FIVE),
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
    assert sum(band.rows for band in bands.values()) == 10
    assert sum(band.happened for band in bands.values()) == 3
    band = bands[five_band(against.steals_against(given, NUGGETS_FIVE))]
    assert against.steals_against(given, NUGGETS_FIVE) > 1 and band.players > band.league
    assert sum(band.happened for band in drawn.by[FOUL_AGAINST].values()) == 2
    # With Nikola on the floor on the 8th the Lakers got to the rim less and took fewer threes, so
    # Denver's five with him lowers both tonight, and a shot at the rim is likelier to miss.
    assert given.of(NIKOLA).rim_deterrence < 0 and given.of(NIKOLA).three_deterrence < 0
    assert against.zones(rates, given, LEBRON, NUGGETS_FIVE)[0] < draws.zones(rates, LEBRON)[0]
    assert against.makes(rates, given, LEBRON, RIM, NUGGETS_FIVE) < draws.makes(rates, LEBRON, RIM)
    # The share of threes is shown for each attempt, the rim's share for each two, and the make
    # for each shot at the rim, by what the five do to it.
    assert sum(band.rows for band in drawn.by[THREES_AGAINST].values()) == 5
    assert sum(band.happened for band in drawn.by[THREES_AGAINST].values()) == 1
    assert sum(band.rows for band in drawn.by[RIM_AGAINST].values()) == 4
    assert sum(band.happened for band in drawn.by[RIM_AGAINST].values()) == 2
    held = drawn.by[MAKE_AGAINST][effect_band(against.rim_accuracy_allowed(given, NUGGETS_FIVE))]
    assert (held.rows, held.happened) == (2, 1) and held.players < held.league


def test_rim_protection_is_scored_at_each_weight_in_one_walk(paths: Paths) -> None:
    registry = registry_of(repo_registry())
    with visit(paths) as db:
        alone = walk_draws(db, DAY, DAY, "pre_tip", registry, holdout=True)
        every = walk_draws_each(
            db, DAY, DAY, "pre_tip", [registry], holdout=True, defenses=[with_rest(rest) for rest in RESTS]
        )
        with pytest.raises(BacktestError, match="under one registry"):
            walk_draws_each(db, DAY, DAY, "pre_tip", [registry] * 2, holdout=True, defenses=[with_rest(1.0)])
    added = every[0]
    assert [one.games for one in every] == [1] * len(RESTS) and RESTS[0] == 1.0
    # Every protector counted in full is the five's effects added up, as the walk has them alone,
    # and only the five on defense are scored.
    for draw in DEFENDED:
        assert added.draws[draw].players == pytest.approx(alone.draws[draw].players), draw
    assert not any(added.draws[draw].rows for draw in DRAWS)
    # The weight moves the zone and the make at the rim, and nothing else.
    context = tonight(paths)
    rates, given = offense(context), defense(context)
    assert rates is not None and given is not None
    for rest, changed in zip(RESTS, every, strict=True):
        for draw in (STEALER, FOULER, TURNOVER_AGAINST, FOUL_AGAINST):
            assert changed.draws[draw].players == added.draws[draw].players, draw
        version = with_rest(rest)(given)
        assert (version.rim_rest, version.rim_make_rest) == (rest, rest)
        made = against.makes(rates, version, LEBRON, RIM, NUGGETS_FIVE)
        assert changed.draws[MAKE_AGAINST].players[DAY] == pytest.approx(-math.log(made) - math.log(1 - made))


def test_a_fives_effects_are_shown_by_how_far_they_move_the_log_odds() -> None:
    assert effect_bands() == (
        "lowered by 0.06 or more",
        "lowered by 0.02 to 0.06",
        "within 0.02",
        "raised by 0.02 to 0.06",
        "raised by 0.06 or more",
    )
    assert [effect_band(effect) for effect in (-0.5, -0.06001, -0.06, -0.02, 0.0, 0.02, 0.06, 9.0)] == [
        effect_bands()[place] for place in (0, 0, 1, 2, 2, 3, 4, 4)
    ]


def test_a_five_is_shown_by_how_it_stands_against_five_average_defenders() -> None:
    assert [five_band(low) for low in FIVE_BANDS] == [
        "under 0.85 times",
        "0.85 to 0.95 times",
        "0.95 to 1.05 times",
        "1.05 to 1.15 times",
        "1.15 times or more",
    ]
    assert five_band(0.9499) == "0.85 to 0.95 times" and five_band(3.0) == "1.15 times or more"


def test_the_rim_protection_command_scores_each_weight_against_the_effects_added_up(paths: Paths) -> None:
    run("db", "copy")
    shown = run("backtest", "rim-protection", "--from", "2026-01-20", "--to", "2026-01-20", "--holdout")
    lines = shown.splitlines()
    assert lines[0].startswith("Scored the five on defense in 1 games on 1 dates, 2026-01-20 to 2026-01-20")
    assert lines[0].endswith("counted 1, 0.75, 0.5, 0.25 and 0 times.")
    assert lines[1] == "Log loss with the five in, against their effects added up (1). Lower is better:"
    assert lines[2] == "  shot zone against the five, over 5, D1's rest_weight:"
    assert [line.split()[0] for line in lines[3:7]] == ["0.75", "0.5", "0.25", "0"]
    assert lines[7] == "  make at the rim against the five, over 2, D2's rest_weight:"
    assert [line.split()[0] for line in lines[8:12]] == ["0.75", "0.5", "0.25", "0"]
    assert all("in 90% of resamples of the dates" in line for line in (*lines[3:7], *lines[8:12]))
    assert lines[-1] == "0 games had no defender's rate."
    assert "the season held back" in run(
        "backtest", "rim-protection", "--from", "2026-01-20", "--to", "2026-01-20", code=1
    )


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
        "Log loss on the turnover, the shooting foul, the shot zone and the make at the rim from the "
        "player's own rates alone, and with the five defenders in:"
    )
    assert [line.split("scored.")[0].split() for line in lines[start + 4 : start + 8]] == [
        ["turnover", "against", "the", "five", "10"],
        ["shooting", "foul", "against", "the", "five", "6"],
        ["shot", "zone", "against", "the", "five", "5"],
        ["make", "at", "the", "rim", "against", "the", "five", "2"],
    ]
    assert all(" Alone " in line and ", with the five " in line for line in lines[start + 4 : start + 8])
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
    for words, rows in (
        (" shot zone against the five, the share of attempts that were threes", 5),
        (" shot zone against the five, the share of twos that were at the rim", 4),
        (" make at the rim against the five, the share that went in", 2),
    ):
        at = lines.index(f"{words}, by what the five do to its log odds:")
        assert lines[at + 1].split() == ["rows", "alone", "with", "five", "happened"]
        assert [line[2:26].strip() for line in lines[at + 2 : at + 7]] == list(effect_bands())
        assert sum(int(line[26:36]) for line in lines[at + 2 : at + 7]) == rows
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
        "Log loss on turnover against the five with each player given his own rates, on 10 scored under "
        "each, the best first:"
    )
    assert lines[2].split() == ["lineup_weight", "log", "loss"]
    assert sorted(line.split()[0] for line in lines[3:5]) == ["0", "1"]
    assert sum(line.endswith("   the registry's") for line in lines[3:5]) == 1
    # A defender's rate is tuned by a draw that reads it.
    assert READ_BY[STEALER] == READ_BY[FOULER] == DEFENSE_FEATURES == ("D1", "D2", "D4", "D5", "D7")
    assert all(READ_BY[draw] == (*RATE_FEATURES, *DEFENSE_FEATURES) for draw in AGAINST)
    refused = run(*asked, "--draw", "rebound", "--k", "5", code=1)
    assert "The draw of rebound is scored from C4, C9, C10, D3, D6, and D4 isn't one of them" in refused
    lines = run("backtest", "tune", "D7", *asked[3:], "--draw", "fouler", "--k", "5,800").splitlines()
    assert lines[1] == (
        "Log loss on who is charged with each player given his own rates, on 2 scored under each, the "
        "best first:"
    )
    # The weight of the five's effects on the zone is tuned by the zone, and the fit behind them is
    # the same whatever the weight.
    lines = run(
        "backtest", "tune", "D1", *asked[3:], "--draw", "zone-against", "--set", "lineup_weight=0,2"
    ).splitlines()
    assert lines[1] == (
        "Log loss on shot zone against the five with each player given his own rates, on 5 scored under "
        "each, the best first:"
    )
    assert sorted(line.split()[0] for line in lines[3:6]) == ["0", "1", "2"]
    assert len({line.split()[1] for line in lines[3:6]}) == 3
