"""Step S2's check: the league's rates counted from a season, and the season replayed at them.

The season here is one the loop itself played at rates that are known, written into a database as
the parser writes a real one. Counting must give those rates back, and replaying the season at the
counted rates must match it.
"""

from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from swish.common import Paths
from swish.db import visit
from swish.simulator import league
from swish.simulator.errors import SimulatorError
from swish.simulator.league import REQUIRED, compare, count_rates, games_of, rates_from
from swish.simulator.loop import END_TYPES, Trace
from swish.simulator.output import Simulations
from swish.simulator.rates import START_TYPES, ZONES, LeagueRates, stand_in
from swish.simulator.rotation import made_up
from tests.features.helpers import LAKERS, NUGGETS, database
from tests.simulator.helpers import AWAY_PLAYERS, HOME_PLAYERS, SEASON, SEED, season

GAMES = 300


@pytest.fixture(scope="module")
def played(tmp_path_factory: pytest.TempPathFactory) -> tuple[Paths, Simulations]:
    """A season of 300 games at the made-up league's rates, in a database of its own."""
    paths = database(tmp_path_factory.mktemp("season") / "NBA_SIM")
    return paths, season(paths, GAMES)


@pytest.fixture(scope="module")
def counted(played: tuple[Paths, Simulations]) -> LeagueRates:
    with visit(played[0]) as db:
        return count_rates(db, SEASON)


def test_a_seasons_counted_rates_are_the_ones_it_was_played_at(counted: LeagueRates) -> None:
    planted = stand_in()
    # About 70,000 chances were counted. Each rate is held as near as that many pin it down.
    near = {
        "chances_per_quarter": 0.3, "leftover": 0.03, "team_turnover": 0.002, "lost": 0.002,
        "turnover": 0.006, "live": 0.025, "offensive_foul": 0.035, "trip": 0.004, "trip_shots": 0.02,
        "trip_keeps": 0.02, "zones": 0.008, "shooting_foul": 0.012, "make": 0.02, "assisted": 0.025,
        "blocked": 0.02, "make_fouled": 0.035, "free_throw": 0.01, "rebounds": 0.02,
        "other_fouls": 0.004, "technicals": 0.002, "technical_made": 0.06,
    }  # fmt: skip
    for name, within in near.items():
        found, wanted = np.asarray(getattr(counted, name)), np.asarray(getattr(planted, name))
        assert np.abs(found - wanted).max() < within, name
    lengths = np.zeros(len(counted.lengths))
    lengths[: len(planted.lengths)] = planted.lengths
    assert np.abs(np.asarray(counted.lengths) - lengths).max() < 0.002
    assert counted.mean_length == pytest.approx(planted.mean_length, abs=0.1)
    assert counted.source == "counted from the 300 regular games of the season starting in 2025"


def test_a_seasons_games_are_read_with_their_stints_and_box_scores(played: tuple[Paths, Simulations]) -> None:
    paths, sims = played
    with visit(paths) as db:
        games = games_of(db, SEASON)
        box = league.box_scores(db, SEASON)
        seconds = league.player_seconds(db, SEASON)
        assert games_of(db, SEASON, "playoffs") == [] and games_of(db, SEASON - 1) == []
    assert len(games) == GAMES and len(box) == 2 * GAMES and len(seconds) == 20 * GAMES
    first = games[0]
    assert (first.game_id, first.home_team_id, first.away_team_id) == ("0022500001", NUGGETS, LAKERS)
    assert first.periods == 4 + int(sims.overtimes[0])
    assert first.stints[0].home_player_ids == HOME_PLAYERS[:5] and first.stints[0].start_seconds == 0.0
    assert first.stints[-1].end_seconds == 2880.0 + 300.0 * int(sims.overtimes[0])
    # A team's line: the game, the team, whether it was at home, the periods, then its box score.
    game_id, team_id, is_home, periods, points, possessions, *_ = box[0]
    assert (game_id, team_id, is_home, periods) == ("0022500001", NUGGETS, True, first.periods)
    assert points == sims.points[0, 0] and sims.possessions is not None
    assert possessions == sims.possessions[0, 0].sum()
    assert seconds["0022500001", AWAY_PLAYERS[0]] == sims.stat("seconds")[0, 1, 0]


def test_a_season_with_no_play_by_play_has_no_rates(played: tuple[Paths, Simulations]) -> None:
    with (
        visit(played[0]) as db,
        pytest.raises(SimulatorError, match="No regular game of the season starting in 2031"),
    ):
        count_rates(db, 2031)


def test_a_season_replayed_at_its_own_rates_matches_itself(home: Path) -> None:
    paths = database(home)
    sims = season(paths, 10, seed=SEED + 1)
    with visit(paths) as db:
        rates = count_rates(db, SEASON)
        games = games_of(db, SEASON)
        box = league.box_scores(db, SEASON)
        seconds = league.player_seconds(db, SEASON)
    done: list[int] = []
    found = compare(rates, games, box, 150, SEED, seconds_played=seconds, progress=done.append)
    assert found.passed and (found.games, found.simulated) == (10, 1500) and done == list(range(1, 11))
    assert [gap.name for gap in found.gaps][:4] == list(REQUIRED)
    assert all(gap.matched for gap in found.gaps if gap.name in REQUIRED)
    assert all(one.passed for one in found.checks) and len(found.checks) == 6
    # The real side is the season's own box scores.
    pace = next(gap for gap in found.gaps if gap.name == "pace")
    assert sims.possessions is not None
    team_48s = 2 * (1 + sims.overtimes.astype(float) * 300 / 2880).sum()
    assert pace.actual == pytest.approx(sims.possessions.sum() / team_48s)
    # The made-up plan changes players on the half minute, so the replay has each player's real time.
    assert found.seconds_apart == 0.0
    assert set(found.spreads) == {"margin", "total"} and found.spreads["margin"][0] == pytest.approx(
        sims.margin.std()
    )


def test_a_loop_handed_other_rates_than_the_seasons_doesnt_match_it(
    played: tuple[Paths, Simulations],
) -> None:
    with visit(played[0]) as db:
        games = games_of(db, SEASON)[:3]
        box = league.box_scores(db, SEASON)
    colder = replace(stand_in(), make=tuple(share - 0.08 for share in stand_in().make))
    found = compare(colder, games, box, 40, SEED)
    scoring = next(gap for gap in found.gaps if gap.name == "scoring")
    assert not found.passed and not scoring.matched and scoring.apart < -5
    assert found.seconds_apart is None and all(one.passed for one in found.checks)


def test_a_game_whose_stints_cant_be_replayed_is_named(played: tuple[Paths, Simulations]) -> None:
    with visit(played[0]) as db:
        game = games_of(db, SEASON)[0]
    short = replace(game, stints=game.stints[:3])
    with pytest.raises(SimulatorError, match=r"Game 0022500001 can't be replayed\. The stints end"):
        compare(stand_in(), [short], [], 5, SEED)


# The counting rules, on counts small enough to work out by hand.


def row(end_type: str, chances: int, **told: object) -> tuple[object, ...]:
    """One line of ``queries.CHANCES``: so many chances that are alike in everything counted."""
    line: dict[str, object] = {
        "has_player": True, "zone": None, "shot_value": None, "is_made": False, "is_shooting_foul": False,
        "turnover_type": None, "is_assisted": False, "is_blocked": False, "rebound_type": None,
        "is_kept": False, "fta": 0, "ftm": 0, "other_fouls": 0, "is_regulation": True,
        "is_heave": False,
    }  # fmt: skip
    assert set(told) <= set(line)
    line.update(told)
    return (end_type, *line.values(), chances)


def shot(zone: str, chances: int, *, made: bool = False, **told: object) -> tuple[object, ...]:
    value = 3 if "three" in zone else 2
    more = {} if made else {"rebound_type": "defensive"}
    return row(
        "made_fg" if made else "missed_fg",
        chances,
        zone=zone,
        shot_value=value,
        is_made=made,
        **{**more, **told},
    )


RIM = "restricted_area"
COUNTS = [
    # At the rim: 40 makes, half of them assisted, and 40 misses, ten of them blocked and ten rebounded
    # by the offense.
    shot(RIM, 20, made=True, is_assisted=True, other_fouls=1),
    shot(RIM, 20, made=True),
    shot(RIM, 10, is_blocked=True),
    shot(RIM, 20),
    shot(RIM, 10, rebound_type="offensive", is_kept=True),
    # Ten makes and ten misses from everywhere else.
    *(shot(zone, 10, made=made) for zone in ZONES[1:] for made in (True, False)),
    # Twenty fouled misses worth two. Half have no place on the floor, and four have the missed last
    # free throw rebounded.
    row("free_throws", 6, zone=RIM, shot_value=2, is_shooting_foul=True, fta=2, ftm=1),
    row(
        "free_throws",
        4,
        zone=RIM,
        shot_value=2,
        is_shooting_foul=True,
        fta=2,
        ftm=1,
        rebound_type="defensive",
    ),
    row("free_throws", 10, is_shooting_foul=True, fta=2, ftm=1),
    # Twenty turnovers by players, two by the team, and two jump balls lost.
    row("turnover", 12, turnover_type="live"),
    row("turnover", 8, turnover_type="dead"),
    row("turnover", 2, has_player=False, turnover_type="dead"),
    row("jump_ball", 2, has_player=False),
    # Six trips for a foul away from a shot, the foul among the chance's other fouls. Two give the
    # ball back with the free throws.
    row("free_throws", 4, fta=2, ftm=2, other_fouls=1),
    row("free_throws", 2, fta=2, ftm=2, other_fouls=1, is_kept=True),
    # Eight chances the horn cut.
    row("period_end", 8, has_player=False),
]
# The two teams' box scores, in the order of ``league.BOX_STATS``. Their 57 free throws are five more
# than the chances have, four of them made, and their 50 fouls four more than the defense's.
BOX = [
    (0, 0, 0, 0, 0, 0, 20, 30, 0, 0, 0, 0, 0, 0, 25),
    (0, 0, 0, 0, 0, 0, 16, 27, 0, 0, 0, 0, 0, 0, 25),
]


def test_heaves_can_be_left_out_of_every_rate_but_the_count_of_chances() -> None:
    thrown = [
        shot("above_break_three", 1, made=True, is_heave=True),
        shot("above_break_three", 29, rebound_type=None, is_heave=True),
    ]

    def counted(heaves: bool, *more: tuple[object, ...], box: Sequence[tuple[int, ...]] = BOX) -> LeagueRates:
        lengths = [(100, 150), (140, 60)]
        return rates_from([*COUNTS, *more], lengths, box, games=2, periods=8, source="", heaves=heaves)

    none, without, among = counted(False), counted(False, *thrown), counted(True, *thrown)
    # Thirty more chances over two games of four quarters, and nothing else of them.
    assert without.chances_per_quarter == pytest.approx(none.chances_per_quarter + 30 / 8)
    assert replace(without, chances_per_quarter=none.chances_per_quarter) == none
    assert among.chances_per_quarter == without.chances_per_quarter
    assert among.make[ZONES.index("above_break_three")] < without.make[ZONES.index("above_break_three")]
    # Two that went in and two that were missed with a foul, with their nine free throws and five fouls in the
    # box scores: none of those passes for a technical or an offensive foul.
    fouled = [
        shot("above_break_three", 1, made=True, is_heave=True, is_shooting_foul=True, fta=1, ftm=0),
        shot("above_break_three", 1, made=True, is_heave=True, other_fouls=1, fta=1, ftm=1),
        row(
            "free_throws", 1, zone="above_break_three", shot_value=3, is_shooting_foul=True, is_heave=True,
            fta=3, ftm=3,
        ),
        row(
            "free_throws", 1, zone="above_break_three", shot_value=3, is_shooting_foul=True, is_heave=True,
            fta=4, ftm=1, other_fouls=1,
        ),
    ]  # fmt: skip
    fta, ftm, pf = (league.BOX_STATS.index(name) for name in ("fta", "ftm", "pf"))
    line = list(BOX[0])
    line[fta], line[ftm], line[pf] = line[fta] + 9, line[ftm] + 5, line[pf] + 5
    apart = counted(False, *fouled, box=[tuple(line), BOX[1]])
    assert replace(apart, chances_per_quarter=none.chances_per_quarter) == none


def test_the_lengths_are_counted_by_how_each_chance_started_too() -> None:
    starts = [("made_shot", 140, 60), ("defensive_rebound", 100, 140), ("defensive_rebound", 140, 10)]
    rates = rates_from(COUNTS, [(100, 150), (140, 60)], BOX, games=2, periods=8, source="", starts=starts)
    by_start = dict(zip(START_TYPES, rates.lengths_by_start, strict=True))
    assert by_start["made_shot"][140] == 1.0
    assert by_start["defensive_rebound"][100] == pytest.approx(140 / 150)
    # A start type with no chance counted takes every chance's lengths.
    assert by_start["live_turnover"] == rates.lengths
    # Without them, every chance is drawn from the one set of lengths.
    assert (
        rates_from(COUNTS, [(100, 150), (140, 60)], BOX, games=2, periods=8, source="").lengths_by_start == ()
    )


def test_the_lengths_before_the_last_shot_clock_are_counted_apart(played: tuple[Paths, Simulations]) -> None:
    lengths = [(100, 150), (140, 60)]
    early = [("made_shot", 140, 60), ("defensive_rebound", 100, 90)]
    rates = rates_from(COUNTS, lengths, BOX, games=2, periods=8, source="", early=early)
    assert rates.early_lengths[100] == 0.6 and rates.lengths[100] == pytest.approx(150 / 210)
    by_start = dict(zip(START_TYPES, rates.early_lengths_by_start, strict=True))
    assert by_start["made_shot"][140] == 1.0 and by_start["dead_ball"] == rates.early_lengths
    assert rates_from(COUNTS, lengths, BOX, games=2, periods=8, source="").early_lengths == ()
    # In a season they are those of the chances that began with 24 seconds or more left, overtime's too.
    paths, sims = played
    assert isinstance(sims.trace, Trace)
    period, start, end, kind = (
        sims.trace.column(name) for name in ("period", "start_seconds", "end_seconds", "end_type")
    )
    is_early = (np.where(period <= 4, 720, 300) - start >= 24) & (kind != END_TYPES.index("period_end"))
    counted = np.bincount(np.rint((end - start)[is_early] * 10).astype(int), minlength=len(rates.lengths))
    with visit(paths) as db:
        found = count_rates(db, SEASON)
    assert (period > 4).any() and found.early_lengths != found.lengths
    assert found.early_lengths == pytest.approx(tuple(counted / counted.sum()), abs=2e-5)


def test_each_rate_is_one_count_over_another() -> None:
    rates = rates_from(COUNTS, [(100, 150), (140, 60)], BOX, games=2, periods=8, source="by hand")
    # 210 chances that weren't cut, in the eight quarters of two games.
    assert rates.chances_per_quarter == 210 / 8 and rates.leftover == 1.0
    assert rates.lengths[100] == pytest.approx(150 / 210) and rates.lengths[140] == pytest.approx(60 / 210)
    assert (rates.team_turnover, rates.lost) == (2 / 210, 2 / 210)
    # Players ended 206, turned 20 of them over, and 12 of those were stolen.
    assert rates.turnover == 20 / 206 and rates.live == 0.6
    assert rates.trip == 6 / 186 and rates.trip_shots == (0.0, 1.0, 0.0) and rates.trip_keeps == 2 / 6
    # The ten fouled misses with no place on the floor go where the ten with one went: the rim.
    assert rates.zones == pytest.approx((100 / 180, 20 / 180, 20 / 180, 20 / 180, 20 / 180))
    assert rates.shooting_foul == pytest.approx((0.2, 0.0, 0.0, 0.0, 0.0))
    assert rates.make == pytest.approx((0.5,) * 5) and rates.make_fouled == (0.0, 0.0)
    assert rates.assisted == pytest.approx((0.5, 0.0, 0.0, 0.0, 0.0))
    assert rates.blocked == pytest.approx((0.25, 0.0, 0.0, 0.0, 0.0))
    assert rates.free_throw == 32 / 52
    assert rates.rebounds[0] == pytest.approx((0.25, 0.75, 0.0, 0.0, 0.0, 0.0))
    assert all(line == pytest.approx((0.0, 1.0, 0.0, 0.0, 0.0, 0.0)) for line in rates.rebounds[1:])
    # The defense's fouls: 20 on shots, six that sent a player to the line and 20 others. The box
    # scores have four more, which are the offense's, on four of its eight dead-ball turnovers.
    assert rates.other_fouls == 20 / 210 and rates.offensive_foul == 0.5
    # The box scores' five free throws that no chance has are technicals, and four went in.
    assert rates.technicals == 5 / 210 and rates.technical_made == 0.8
    assert rates.source == "by hand"


def test_a_missed_last_free_throw_goes_dead_as_often_as_the_ones_known_to_have_missed() -> None:
    # Ten fouled shots with both free throws missed: six rebounded, three dead with the offense
    # keeping the ball and one dead with the ball going over.
    missed_both = [
        row("free_throws", 6, zone=RIM, shot_value=2, is_shooting_foul=True, fta=2, rebound_type="defensive"),
        row("free_throws", 3, zone=RIM, shot_value=2, is_shooting_foul=True, fta=2, is_kept=True),
        row("free_throws", 1, zone=RIM, shot_value=2, is_shooting_foul=True, fta=2),
    ]
    rates = rates_from([*COUNTS, *missed_both], [(100, 220)], BOX, games=2, periods=8, source="")
    assert rates.rebounds[5] == pytest.approx((0.0, 0.6, 0.0, 0.0, 0.3, 0.1))


def test_a_make_with_a_free_throw_after_it_is_a_fouled_make_whatever_the_foul_was_called() -> None:
    # Ten makes in the paint, each with one free throw for a foul that wasn't called a shooting foul
    # and so stands among the chance's other fouls.
    and_ones = [shot("paint", 10, made=True, fta=1, ftm=1, other_fouls=1)]
    rates = rates_from([*COUNTS, *and_ones], [(100, 220)], BOX, games=2, periods=8, source="")
    assert rates.shooting_foul == pytest.approx((0.2, 10 / 30, 0.0, 0.0, 0.0))
    assert rates.make_fouled == (10 / 30, 0.0) and rates.make[1] == 0.5
    # The foul is counted once, as the foul on the shot.
    assert rates.other_fouls == 20 / 220


def test_a_miss_with_no_rebound_is_dead_and_kept_where_the_possession_goes_on() -> None:
    dead = [
        shot("paint", 3, rebound_type=None, is_kept=True),
        shot("paint", 2, rebound_type=None),
        shot("paint", 5, rebound_type="team_offensive", is_kept=True),
    ]
    rates = rates_from([*COUNTS, *dead], [(100, 220)], BOX, games=2, periods=8, source="")
    assert rates.rebounds[1] == pytest.approx((0.0, 0.5, 0.25, 0.0, 0.15, 0.1))


def test_games_with_too_little_to_count_a_rate_from_say_so() -> None:
    with pytest.raises(SimulatorError, match="No chance was counted"):
        rates_from([], [], [], games=0, periods=0, source="")
    with pytest.raises(SimulatorError, match="no shot from the midrange"):
        rates_from(
            [line for line in COUNTS if line[2] != "midrange"],
            [(100, 190)],
            BOX,
            games=2,
            periods=8,
            source="",
        )
    no_rebound = [line for line in COUNTS if not (line[0] == "free_throws" and line[9] == "defensive")]
    with pytest.raises(SimulatorError, match="no rebound of a free throw"):
        rates_from(no_rebound, [(100, 206)], BOX, games=2, periods=8, source="")
    assert made_up(10).steps == 96


def test_kept_rates_are_counted_once_and_read_back_number_for_number(
    played: tuple[Paths, Simulations], counted: LeagueRates, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = played[0]
    file = paths.league_rates_file(SEASON, "regular")
    file.unlink(missing_ok=True)
    with visit(paths) as db:
        first = league.kept_rates(db, paths, SEASON)
    assert first == counted and first.source == counted.source
    assert file.is_file() and file.is_relative_to(paths.models) and not list(file.parent.glob("*.tmp"))

    # A second run of the season's games reads the file and counts nothing.
    def no_counting(*what: object, **how: object) -> None:
        raise AssertionError("The kept rates were counted again.")

    with monkeypatch.context() as patched:
        patched.setattr(league, "count_rates", no_counting)
        with visit(paths) as db:
            again = league.kept_rates(db, paths, SEASON)
    assert again == first and again.source == first.source

    # Afresh counts whatever is kept, and a file that can't be read is counted again.
    file.write_text("half a file")
    with visit(paths) as db:
        assert league.kept_rates(db, paths, SEASON) == counted
        assert league.kept_rates(db, paths, SEASON, afresh=True) == counted
    assert LeagueRates.read(file.read_text()) == counted


def test_a_season_with_no_play_by_play_keeps_no_rates(played: tuple[Paths, Simulations]) -> None:
    paths = played[0]
    with visit(paths) as db, pytest.raises(SimulatorError, match="No regular game of the season"):
        league.kept_rates(db, paths, 2031)
    assert not paths.league_rates_file(2031, "regular").exists()
