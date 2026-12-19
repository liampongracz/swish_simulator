"""Pace (E1), transition frequency (E2), crashing the glass (E3), the shot profile a defense allows
(E4) and the team's foul tendency (E5), fitted on made-up games with the answer planted in them."""

import math
from datetime import date, datetime
from pathlib import Path

import pytest

from swish.common import Paths
from swish.db import visit
from swish.features import Context, build_context, fits, read_registry
from swish.features.tendencies import A_GAME_OF_CHANCES, A_GAME_WON_IN_PLAY
from tests.features.helpers import (
    CELTICS,
    LAKERS,
    NUGGETS,
    add_chance,
    add_foul,
    add_game,
    add_stint,
    batch,
    database,
    eastern,
)
from tests.features.test_team_strength import BARELY, settings

# Tuesday 20 January 2026: the Lakers at Denver. The fits are as of Monday the 19th.
GAME, GAME_DAY = "0022500615", date(2026, 1, 20)
AFTERNOON = eastern(GAME_DAY, 17)
FIVES = {
    LAKERS: (11, 12, 13, 14, 15),
    NUGGETS: (21, 22, 23, 24, 25),
    CELTICS: (31, 32, 33, 34, 35),
}
# What is planted: the league's seconds to the end of a first chance, and each team's effect on
# offense and on defense, each adding to nothing over the three teams.
LEAGUE = 14.0
OFFENSE = {LAKERS: -1.0, NUGGETS: 0.0, CELTICS: 1.0}
DEFENSE = {LAKERS: 0.5, NUGGETS: -0.5, CELTICS: 0.0}
# And the same of the share of possessions won in play that are in transition.
RUNS = 0.5
RUNNING = {LAKERS: 0.25, NUGGETS: 0.0, CELTICS: -0.25}
ALLOWING = {LAKERS: 0.0, NUGGETS: 0.25, CELTICS: -0.25}
ALIKE = {"half_life_games": None, "offseason_games": 0}


class Played:
    """One finished game with a five of each team on the floor, and a counter for its chances."""

    def __init__(
        self, paths: Paths, game_id: str, day: date, away: int, home: int, season_type: str = "regular"
    ) -> None:
        self.paths, self.game_id, self.seq = paths, game_id, 0
        season = day.year if day.month >= 10 else day.year - 1
        add_game(
            paths, game_id, day, away, home, possessions=(100, 100), season=season, season_type=season_type
        )
        add_stint(paths, game_id, 1, FIVES[home], FIVES[away])
        self.other = {home: away, away: home}

    def add(self, team: int, many: int = 1, *, seconds: float = 15.0, **how: object) -> None:
        """``many`` chances of one team that took ``seconds`` each, missed shots unless told otherwise."""
        for _ in range(many):
            self.seq += 1
            add_chance(
                self.paths, self.game_id, self.seq, team, self.other[team], FIVES[team][0],
                seconds=seconds, **how,  # type: ignore[arg-type]
            )  # fmt: skip


@pytest.fixture
def paths(home: Path) -> Paths:
    paths = database(home)
    add_game(paths, GAME, GAME_DAY, LAKERS, NUGGETS, status="scheduled")
    return paths


def build(
    paths: Paths, game_id: str = GAME, cutoff: datetime = AFTERNOON, **changes: dict[str, float | None]
) -> Context:
    """A game's context for stage 2, with every game counting alike unless a change says otherwise."""
    numbers: dict[str, dict[str, float | None]] = {
        name: dict(ALIKE) for name in ("E1", "E2", "E3", "E4", "E5")
    }
    for feature_id, change in changes.items():
        numbers[feature_id] = numbers[feature_id] | change
    registry = read_registry(settings(**numbers))
    with visit(paths) as db:
        return build_context(db, paths, registry, game_id, cutoff, stage=2, cached=False)


def round_robin(paths: Paths, year: int = 2026) -> None:
    """Each of three teams at each of the others in January, every team's first chances as long,
    and as often in transition, as what is planted says. Each team has four chances a game: two
    after a made shot, and two with the ball won in play of which the planted share end within 8
    seconds."""
    pairs = ((LAKERS, NUGGETS), (NUGGETS, CELTICS), (CELTICS, LAKERS))
    for place, (away, home) in enumerate(pairs):
        game = Played(paths, f"002{(year - 1) % 100}0050{place}", date(year, 1, 6 + 2 * place), away, home)
        for team, opponent in ((away, home), (home, away)):
            seconds = LEAGUE + OFFENSE[team] + DEFENSE[opponent]
            share = RUNS + RUNNING[team] + ALLOWING[opponent]
            # Four possessions won in play, a quarter of them for each quarter of the share, and
            # four after a made shot. The eight take the planted seconds on average.
            fast = round(4 * share)
            game.add(team, fast, seconds=6.0, start_type="defensive_rebound")
            game.add(team, 4 - fast, seconds=20.0, start_type="live_turnover")
            rest = (8 * seconds - 6.0 * fast - 20.0 * (4 - fast)) / 4
            game.add(team, 4, seconds=rest, start_type="made_shot")


def test_pace_finds_each_teams_seconds_on_offense_and_on_defense(paths: Paths) -> None:
    round_robin(paths)
    context = build(paths, E1={"k": BARELY})
    assert context.number("E1", "league_seconds") == pytest.approx(LEAGUE, abs=1e-3)
    for team in (LAKERS, NUGGETS):
        offense, defense = (
            context.number("E1", name, team_id=team) for name in ("offense_seconds", "defense_seconds")
        )
        assert offense == pytest.approx(LEAGUE + OFFENSE[team], abs=1e-3)
        assert defense == pytest.approx(LEAGUE + DEFENSE[team], abs=1e-3)
    # The league's number is over the three games, and each team's over its own two.
    values = {(value.name, value.team_id): value for value in context.of("E1")}
    assert len(values) == 5 and values["league_seconds", None].sample == 3
    behind = fits.sample([8 / A_GAME_OF_CHANCES] * 2, BARELY)
    assert values["offense_seconds", LAKERS].sample == pytest.approx(behind)


def test_transition_finds_how_often_each_team_runs_and_lets_its_opponents_run(paths: Paths) -> None:
    round_robin(paths)
    context = build(paths, E2={"k": BARELY})
    assert context.number("E2", "league_transition_share") == pytest.approx(RUNS, abs=1e-3)
    for team in (LAKERS, NUGGETS):
        offense = context.number("E2", "offense_transition_share", team_id=team)
        defense = context.number("E2", "defense_transition_share", team_id=team)
        assert offense == pytest.approx(RUNS + RUNNING[team], abs=1e-3)
        assert defense == pytest.approx(RUNS + ALLOWING[team], abs=1e-3)
    values = {(value.name, value.team_id): value for value in context.of("E2")}
    behind = fits.sample([4 / A_GAME_WON_IN_PLAY] * 2, BARELY)
    assert len(values) == 5 and values["defense_transition_share", NUGGETS].sample == pytest.approx(behind)


def test_a_teams_effect_is_pulled_toward_the_leagues_by_k_games(paths: Paths) -> None:
    game = Played(paths, "0022500500", date(2026, 1, 6), LAKERS, NUGGETS)
    game.add(LAKERS, 10, seconds=12.0, start_type="defensive_rebound")
    game.add(NUGGETS, 10, seconds=16.0, start_type="defensive_rebound")
    game.add(NUGGETS, 5, seconds=4.0, start_type="live_turnover")
    k = 0.3
    context = build(paths, E1={"k": k}, E2={"k": k})
    # The Lakers took 12 seconds and Denver 12: fifteen chances of 16 and 4. Nothing tells them
    # apart, and nothing tells the Lakers' offense from Denver's defense.
    assert context.number("E1", "league_seconds") == pytest.approx(12.0, abs=1e-5)
    assert context.number("E1", "offense_seconds", team_id=LAKERS) == pytest.approx(12.0, abs=1e-5)
    # The Lakers ran on none of 10 and Denver on 5 of 15. With one game the league's share is
    # between the two, and each side's effect has half of what is left of the gap after the pull.
    lakers, nuggets = 10 / A_GAME_WON_IN_PLAY, 15 / A_GAME_WON_IN_PLAY
    league = context.number("E2", "league_transition_share")
    running = context.number("E2", "offense_transition_share", team_id=NUGGETS)
    allowing = context.number("E2", "defense_transition_share", team_id=LAKERS)
    assert league is not None and running is not None and allowing is not None
    assert 0 < league < 1 / 3 and running == pytest.approx(allowing, abs=1e-6)
    # What the fit leaves of Denver's game: its share, less the league's and the two effects, is
    # the effect times k over the game's weight.
    effect = running - league
    assert 1 / 3 - league - 2 * effect == pytest.approx(effect * k / nuggets, abs=1e-5)
    stopping = context.number("E2", "defense_transition_share", team_id=NUGGETS)
    assert stopping is not None and 0 - league - 2 * (stopping - league) == pytest.approx(
        (stopping - league) * k / lakers, abs=1e-5
    )
    # With a pull of many games both teams are at the league's.
    pulled = build(paths, E2={"k": 1e6})
    assert pulled.number("E2", "offense_transition_share", team_id=NUGGETS) == pytest.approx(
        pulled.number("E2", "league_transition_share"), abs=1e-4
    )


def test_only_a_possessions_first_chance_that_the_clock_did_not_end_is_counted(paths: Paths) -> None:
    round_robin(paths)
    context = build(paths, E1={"k": 1.0}, E2={"k": 1.0})
    game = Played(paths, "0022500510", date(2026, 1, 14), LAKERS, NUGGETS)
    # A putback after an offensive rebound, a chance the horn cut, a heave, and a preseason game.
    game.add(LAKERS, 3, seconds=2.0, start_type="offensive_rebound", place=2)
    game.add(LAKERS, seconds=1.0, end_type="period_end", start_type="defensive_rebound")
    game.add(NUGGETS, seconds=3.0, start_type="live_turnover", is_heave=True)
    preseason = Played(paths, "0012500010", date(2025, 10, 10), LAKERS, NUGGETS, season_type="preseason")
    preseason.add(LAKERS, 5, seconds=3.0, start_type="defensive_rebound")
    again = build(paths, E1={"k": 1.0}, E2={"k": 1.0})
    for feature_id in ("E1", "E2"):
        assert [value.number for value in again.of(feature_id)] == [
            value.number for value in context.of(feature_id)
        ], feature_id
    # Garbage time is in: a game's possessions are counted to its end.
    late = Played(paths, "0022500511", date(2026, 1, 15), LAKERS, NUGGETS)
    late.add(LAKERS, 8, seconds=5.0, start_margin=30, start_seconds=2700.0)
    late.add(NUGGETS, 8, seconds=14.0, start_margin=-30, start_seconds=2700.0)
    faster = build(paths, E1={"k": 1.0})
    before = context.number("E1", "offense_seconds", team_id=LAKERS)
    after = faster.number("E1", "offense_seconds", team_id=LAKERS)
    assert before is not None and after is not None and after < before


def test_the_newest_games_count_most_and_a_game_of_this_week_waits_for_monday(paths: Paths) -> None:
    older = Played(paths, "0022500500", date(2026, 1, 6), LAKERS, NUGGETS)
    newer = Played(paths, "0022500501", date(2026, 1, 8), LAKERS, NUGGETS)
    for game, seconds in ((older, 12.0), (newer, 16.0)):
        game.add(LAKERS, 4, seconds=seconds)
        game.add(NUGGETS, 4, seconds=seconds)
    assert build(paths).number("E1", "league_seconds") == pytest.approx(14.0)
    # With a half-life of one game the older game counts half.
    halved = build(paths, E1={"half_life_games": 1})
    assert halved.number("E1", "league_seconds") == pytest.approx((0.5 * 12 + 16) / 1.5, abs=1e-5)
    # A game of Monday the 19th is after the fit's day, and changes nothing until the next Monday.
    monday = Played(paths, "0022500600", date(2026, 1, 19), LAKERS, NUGGETS)
    monday.add(LAKERS, 4, seconds=30.0)
    monday.add(NUGGETS, 4, seconds=30.0)
    assert build(paths).number("E1", "league_seconds") == pytest.approx(14.0)


def test_playoff_games_carry_a_shift_of_their_own(paths: Paths) -> None:
    for game_id, day, kind, seconds in (
        ("0022400500", date(2025, 1, 6), "regular", 14.0),
        ("0042400101", date(2025, 4, 20), "playoffs", 16.0),
    ):
        game = Played(paths, game_id, day, LAKERS, NUGGETS, season_type=kind)
        game.add(LAKERS, 4, seconds=seconds)
        game.add(NUGGETS, 4, seconds=seconds)
    # Tonight is a regular season game of the next season, which reads last season's.
    assert build(paths).number("E1", "league_seconds") == pytest.approx(14.0, abs=1e-5)
    add_game(
        paths, "0042500101", date(2026, 4, 20), LAKERS, NUGGETS, status="scheduled", season_type="playoffs"
    )
    tonight = build(paths, "0042500101", eastern(date(2026, 4, 20), 17))
    assert tonight.number("E1", "league_seconds") == pytest.approx(16.0, abs=1e-5)
    assert tonight.number("E1", "offense_seconds", team_id=LAKERS) == pytest.approx(16.0, abs=1e-5)


def test_before_the_league_has_a_game_nothing_is_known(paths: Paths) -> None:
    context = build(paths)
    for feature_id in ("E1", "E2"):
        assert [value.number for value in context.of(feature_id)] == [None] * 5
    # A game with its result and no play-by-play is read by neither.
    add_game(paths, "0022500500", date(2026, 1, 6), LAKERS, NUGGETS, possessions=(100, 100))
    assert build(paths).number("E1", "league_seconds") is None
    # And a team with no game of its own is at the league's.
    game = Played(paths, "0022500501", date(2026, 1, 8), CELTICS, NUGGETS)
    game.add(CELTICS, 4, seconds=12.0)
    game.add(NUGGETS, 4, seconds=16.0)
    known = build(paths, E1={"k": 1.0})
    assert known.number("E1", "offense_seconds", team_id=LAKERS) == known.number("E1", "league_seconds")
    samples = {(value.name, value.team_id): value.sample for value in known.of("E1")}
    assert samples["offense_seconds", LAKERS] == fits.sample([], 1.0)


# E3: crashing the glass. What is planted: three tenths of the league's rebounded misses go to the
# offense, and each team's offense gets more or fewer, and its defense allows more or fewer.
TO_OFFENSE = 0.3
CRASHING = {LAKERS: 0.1, NUGGETS: 0.0, CELTICS: -0.1}
GIVING_UP = {LAKERS: 0.0, NUGGETS: 0.1, CELTICS: -0.1}
# A tenth more of the rebounds, in log odds at the league's rate.
A_TENTH = 0.1 / (TO_OFFENSE * (1 - TO_OFFENSE))


def test_crashing_finds_what_each_team_gets_beyond_its_players(paths: Paths) -> None:
    # Every rebound goes to a team and no player, so the players' shares say the same of every
    # five, and what each team got beyond the league's rate is all its own.
    pairs = ((LAKERS, NUGGETS), (NUGGETS, CELTICS), (CELTICS, LAKERS))
    for place, (away, home) in enumerate(pairs):
        game = Played(paths, f"002250050{place}", date(2026, 1, 6 + 2 * place), away, home)
        for team, opponent in ((away, home), (home, away)):
            got = round(10 * (TO_OFFENSE + CRASHING[team] + GIVING_UP[opponent]))
            game.add(team, got, rebound="team_offensive")
            game.add(team, 10 - got, rebound="team_defensive")
    context = build(paths, E3={"k": BARELY})
    assert context.number("E3", "weight") == 1.0
    assert context.number("E3", "league_rebounds_beyond") == pytest.approx(0.0, abs=1e-3)
    for team in (LAKERS, NUGGETS):
        offense = context.number("E3", "offense_rebounds_beyond", team_id=team)
        defense = context.number("E3", "defense_rebounds_beyond", team_id=team)
        assert offense == pytest.approx(10 * CRASHING[team] * A_TENTH, abs=1e-3)
        assert defense == pytest.approx(10 * GIVING_UP[team] * A_TENTH, abs=1e-3)
    # Pulled hard toward nothing, every team is at the league's.
    held = build(paths, E3={"k": 1e9})
    assert held.number("E3", "offense_rebounds_beyond", team_id=LAKERS) == pytest.approx(0.0, abs=1e-3)


def test_what_the_players_shares_give_is_taken_out_first(paths: Paths) -> None:
    # One game. The Lakers miss 10: their first player gets 4 and Denver's first player 6. Denver
    # misses 10: its first player gets 2 and the Lakers' first player 8.
    game = Played(paths, "0022500500", date(2026, 1, 6), LAKERS, NUGGETS)
    lakers, nuggets = FIVES[LAKERS][0], FIVES[NUGGETS][0]
    game.add(LAKERS, 4, rebound="offensive", rebounder=lakers)
    game.add(LAKERS, 6, rebound="defensive", rebounder=nuggets)
    game.add(NUGGETS, 2, rebound="offensive", rebounder=nuggets)
    game.add(NUGGETS, 8, rebound="defensive", rebounder=lakers)
    # The league's player gets 6 of 100 on offense and 14 of 100 on defense, and each player's own
    # share is pulled toward that by 80 misses.
    his, others = (4 + 80 * 0.06) / 90, 4 * (80 * 0.06) / 90
    theirs = (6 + 80 * 0.14) / 90 + 4 * (80 * 0.14) / 90
    expected = (his + others) / (his + others + theirs)
    # The Lakers got 4 where their players' shares gave ten times that. With one game there is
    # nothing to tell their offense from Denver's defense, so each has half of what is left over.
    left_over = (4 - 10 * expected) / 10 / (0.3 * 0.7)
    context = build(paths, E3={"k": BARELY})
    assert context.number("E3", "offense_rebounds_beyond", team_id=LAKERS) == pytest.approx(
        left_over / 2, abs=1e-3
    )
    assert context.number("E3", "defense_rebounds_beyond", team_id=NUGGETS) == pytest.approx(
        left_over / 2, abs=1e-3
    )
    # Far less than the tenth of the rebounds the Lakers got beyond the league's rate.
    assert 0 < left_over < A_TENTH


def test_before_the_league_has_rebounded_a_miss_only_the_weight_is_known(paths: Paths) -> None:
    given = {value.name: value.number for value in build(paths).of("E3")}
    assert given.pop("weight") == 1.0
    assert set(given.values()) == {None}


# E5: the team's foul tendency. What is planted: a fifth of the league's tries draw a shooting
# foul and a fifth of its chances have a foul not on a shot, and each team's defense is charged
# with more or fewer of each. Every foul is charged to the defense's first player.
FOULED = 0.2
HACKING = {LAKERS: 0.1, NUGGETS: 0.0, CELTICS: -0.1}
REACHING = {LAKERS: -0.1, NUGGETS: 0.1, CELTICS: 0.0}
TRIES = 20
PAIRS = ((LAKERS, NUGGETS), (NUGGETS, CELTICS), (CELTICS, LAKERS))


def fouls_planted(paths: Paths) -> None:
    """Three games, each team with 20 tries against each of the others. A team's defense is charged
    with a shooting foul on its share of them, and with a foul not on a shot in its own share of
    the chances."""
    with batch(paths):
        for place, (away, home) in enumerate(PAIRS):
            game = Played(paths, f"002250050{place}", date(2026, 1, 6 + 2 * place), away, home)
            number = 0
            for team, opponent in ((away, home), (home, away)):
                fouler = FIVES[opponent][0]
                shooting = round(TRIES * (FOULED + HACKING[opponent]))
                others = round(TRIES * (FOULED + REACHING[opponent]))
                for chance in range(TRIES):
                    if chance < shooting:
                        game.add(team, end_type="made_fg", is_shooting_foul=True, fouler=fouler)
                    else:
                        game.add(team)
                    if chance < others:
                        number += 1
                        add_foul(
                            paths, game.game_id, number, opponent, fouler, 30.0 * number,
                            possession=game.seq, stint=1,
                        )  # fmt: skip


def left_over(extra: dict[int, float], team: int) -> float:
    """What a team's defenders' rates leave over, in log odds at the league's rate. Its first
    player was charged with every foul of its 40 tries, or chances, on defense, and each
    defender's rate is pulled toward a fifth of the league's by 800 of them."""
    charged = 2 * TRIES * (FOULED + extra[team])
    of_the_five = (charged + 5 * 800 * FOULED / 5) / (2 * TRIES + 800)
    return (FOULED + extra[team] - of_the_five) / (FOULED * (1 - FOULED))


def test_the_foul_tendency_is_what_each_defense_is_charged_with_beyond_its_defenders(paths: Paths) -> None:
    fouls_planted(paths)
    context = build(paths, E5={"k": BARELY})
    # The registry's weight: 0 since 2024-25, and the effects are given all the same.
    assert context.number("E5", "weight") == 0.0
    for name, extra in (("shooting_fouls_beyond", HACKING), ("other_fouls_beyond", REACHING)):
        for team in (LAKERS, NUGGETS):
            given = context.number("E5", name, team_id=team)
            assert given == pytest.approx(left_over(extra, team), abs=2e-3), (name, team)
    # The defenders' own rates take a little of it: the Lakers' defense was charged on a tenth
    # more of the tries, which is 0.625 in log odds at a fifth, and a little less is left.
    hacking = context.number("E5", "shooting_fouls_beyond", team_id=LAKERS)
    assert hacking is not None and 0.5 < hacking < 0.1 / (FOULED * (1 - FOULED))
    assert context.number("E5", "league_shooting_fouls_beyond") == pytest.approx(
        sum(left_over(HACKING, team) for team in HACKING) / 3, abs=2e-3
    )
    # Only a team's defense has a number: what the team with the ball adds is its players'.
    assert {value.name for value in context.of("E5") if value.team_id is not None} == {
        "shooting_fouls_beyond",
        "other_fouls_beyond",
    }
    # Pulled hard toward nothing, every team is at the league's.
    held = build(paths, E5={"k": 1e9})
    assert held.number("E5", "shooting_fouls_beyond", team_id=LAKERS) == pytest.approx(
        held.number("E5", "league_shooting_fouls_beyond"), abs=1e-3
    )


def test_before_the_league_has_had_a_foul_only_the_weight_is_known(paths: Paths) -> None:
    given = {(value.name, value.team_id): value.number for value in build(paths).of("E5")}
    assert given.pop(("weight", None)) == 0.0
    assert len(given) == 6 and set(given.values()) == {None}


# E4. What is planted: the share of the attempts against an average defense that are threes, and of
# the twos at the rim, and what each defense adds to each in log odds, adding to nothing over the
# three teams.
THREES, AT_RIM = 0.4, 0.5
THREES_ALLOWED = {LAKERS: 0.5, NUGGETS: -0.5, CELTICS: 0.0}
RIM_ALLOWED = {LAKERS: -0.5, NUGGETS: 0.5, CELTICS: 0.0}
SHOTS = 60


def _moved(chance: float, shift: float) -> float:
    return 1.0 / (1.0 + math.exp(-(math.log(chance / (1.0 - chance)) + shift)))


def shots_planted(paths: Paths) -> None:
    """Three games, each team with 60 attempts against each of the others, all taken by its first
    player. Of the attempts against a defense the planted share are threes, and of its twos the
    planted share are at the rim."""
    for place, (away, home) in enumerate(PAIRS):
        game = Played(paths, f"002250050{place}", date(2026, 1, 6 + 2 * place), away, home)
        for team, opponent in ((away, home), (home, away)):
            threes = round(SHOTS * _moved(THREES, THREES_ALLOWED[opponent]))
            at_rim = round((SHOTS - threes) * _moved(AT_RIM, RIM_ALLOWED[opponent]))
            for shot in range(SHOTS):
                zone = (
                    "above_break_three"
                    if shot < threes
                    else "restricted_area"
                    if shot < threes + at_rim
                    else "midrange"
                )
                game.add(team, zone=zone)


def test_the_shot_profile_is_what_each_defense_allows_beyond_the_shooters_and_its_defenders(
    paths: Paths,
) -> None:
    shots_planted(paths)
    context = build(paths, E4={"k": BARELY})
    assert context.number("E4", "weight") == 1.0
    for name, planted in (("threes_beyond", THREES_ALLOWED), ("rim_beyond", RIM_ALLOWED)):
        league = context.number("E4", f"league_{name}")
        lakers, nuggets = (context.number("E4", name, team_id=team) for team in (LAKERS, NUGGETS))
        assert league is not None and lakers is not None and nuggets is not None
        assert league == pytest.approx(0.0, abs=0.05), name
        # Each shooter met both other defenses, so his own effect takes their average, and the team
        # with the ball takes that back: what is left for a defense is about what was planted, a
        # little less, as the five defenders' effects take a little of it.
        for team, given in ((LAKERS, lakers), (NUGGETS, nuggets)):
            assert abs(given - league) == pytest.approx(abs(planted[team]), abs=0.15), (name, team)
            assert (given - league) * planted[team] > 0, (name, team)
    # Only a team's defense has a number: what the team with the ball adds is its shooters'.
    assert {value.name for value in context.of("E4") if value.team_id is not None} == {
        "threes_beyond",
        "rim_beyond",
    }
    # Pulled hard toward nothing, every team is at the league's.
    held = build(paths, E4={"k": 1e9})
    assert held.number("E4", "threes_beyond", team_id=LAKERS) == pytest.approx(
        held.number("E4", "league_threes_beyond"), abs=1e-3
    )


def test_before_the_league_has_taken_a_shot_only_the_weight_is_known(paths: Paths) -> None:
    given = {(value.name, value.team_id): value.number for value in build(paths).of("E4")}
    assert given.pop(("weight", None)) == 1.0
    assert len(given) == 6 and set(given.values()) == {None}
