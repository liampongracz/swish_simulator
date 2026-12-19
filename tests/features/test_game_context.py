"""Travel (G2) and altitude (G3), and what rest, travel and altitude add to scoring (step 1.6).

Each team's travel and altitude are checked by hand against the arenas. The effects are fitted on
made-up games with an effect planted in them and no noise.
"""

import random
import shutil
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from swish.common import FeaturesSettings, Paths
from swish.db import visit
from swish.features import Context, read_registry
from swish.features.game_context import CONDITIONS, ConditionEffects, Effect
from swish.features.leaks import check
from tests.features.helpers import (
    BULLS,
    CELTICS,
    HEAT,
    KNICKS,
    LAKERS,
    NUGGETS,
    ROCKETS,
    add_game,
    batch,
    database,
    writing,
)
from tests.features.test_team_strength import (
    AFTERNOON,
    BARELY,
    GAME,
    GAME_DAY,
    numbers,
    settings,
)
from tests.features.test_team_strength import build as build_with
from tests.helpers import repo_paths

# The arenas, as ref.venues has them: feet above the sea.
FEET = {LAKERS: 270, NUGGETS: 5280, KNICKS: 35, CELTICS: 20, BULLS: 595, ROCKETS: 50, HEAT: 10}
# Six teams in four time zones, with a northern and a southern team in two of them, so that how far
# a team came and how many hours of clock it crossed aren't the same thing.
SIX = (LAKERS, NUGGETS, BULLS, ROCKETS, KNICKS, HEAT)
# Every made-up game is 110 points a team for each 100 possessions, with 4 more for the home team
# than the visitor, before any condition.
LEAGUE, EDGE = 110, 4
REST, TRAVEL, ALTITUDE = "G1", "G2", "G3"


def with_effects(**changes: Mapping[str, object]) -> FeaturesSettings:
    """The repository's registry with the effects of rest, travel and altitude in use, whatever its
    own setting says of them, and some features' numbers changed: G1={"k": 1.0}."""
    conditions = {
        feature: {"effects": 1.0, **changes.get(feature, {})} for feature in (REST, TRAVEL, ALTITUDE)
    }
    return settings(**{**changes, **conditions})


def build(
    paths: Paths, registry: FeaturesSettings | None = None, game_id: str = GAME, cutoff: datetime = AFTERNOON
) -> Context:
    """Build a game's context with the effects in use, unless a registry is given."""
    return build_with(paths, with_effects() if registry is None else registry, game_id, cutoff)


@pytest.fixture
def paths(home: Path) -> Paths:
    paths = database(home)
    add_game(paths, GAME, GAME_DAY, LAKERS, NUGGETS, status="scheduled")
    return paths


def came(paths: Paths, game_id: str, team_id: int) -> tuple[float | None, int | None]:
    """How far a team came to a game and across how many hours of clock, as the schedule has it."""
    with visit(paths) as db:
        [(miles, clock)] = db.execute(
            "SELECT travel_miles, tz_shift_hours FROM core.team_games WHERE game_id = ? AND team_id = ?",
            [game_id, team_id],
        ).fetchall()
    return miles, clock


def rescore(paths: Paths, scores: dict[str, tuple[float, float]]) -> None:
    """Give finished games other scores: for each, the away team's points and the home team's."""
    with writing(paths) as db:
        for game_id, (away, home) in scores.items():
            db.execute(
                "UPDATE core.games SET away_score = ?, home_score = ? WHERE game_id = ?",
                [away, home, game_id],
            )
            db.execute("UPDATE core.team_games SET points = ? WHERE game_id = ? AND is_home", [home, game_id])
            db.execute(
                "UPDATE core.team_games SET points = ? WHERE game_id = ? AND NOT is_home", [away, game_id]
            )


@dataclass(frozen=True)
class Played:
    """One made-up game, with how much of each condition each of its two teams came with."""

    game_id: str
    home: int
    away: int
    states: dict[int, dict[str, float]]


@dataclass(frozen=True)
class Season:
    """A stretch of a made-up season, in a database of its own, and its games."""

    home: Path
    games: tuple[Played, ...]


def made_season(home: Path) -> Season:
    """Ten weeks in which the six teams play on some days and not on others, and Tuesday's game
    after them. Each game is 100 possessions a team and goes 112 to 108 for the home team.

    How much of each condition a team came with is worked out here from where it had played, and
    not by the code under test. How far it came and across how many hours is the schedule's own.
    """
    paths = database(home)
    drawn, first = random.Random(11), date(2025, 11, 3)
    # Where each team has played: the day and the team whose arena it was.
    been: dict[int, list[tuple[date, int]]] = defaultdict(list)
    games: list[Played] = []
    with batch(paths):
        for number in range(70):
            day = first + timedelta(days=number)
            teams = drawn.sample(SIX, 6)
            for home_team, away_team in (teams[:2], teams[2:4], teams[4:])[
                : drawn.choice((0, 1, 1, 1, 2, 2))
            ]:
                game_id = f"00225{len(games):05d}"
                states = {}
                for team in (home_team, away_team):
                    lately = [where for on, where in been[team] if 1 <= (day - on).days <= 3]
                    used_to = max([FEET[team], *(FEET[where] for where in lately)])
                    states[team] = {
                        "is_back_to_back": float(any((day - on).days == 1 for on, _ in been[team])),
                        "is_three_in_four": float(len(lately) >= 2),
                        "thousand_feet_gained": max(FEET[home_team] - used_to, 0) / 1000,
                    }
                for team in (home_team, away_team):
                    been[team].append((day, home_team))
                score = (LEAGUE - EDGE // 2, LEAGUE + EDGE // 2)
                add_game(paths, game_id, day, away_team, home_team, score=score, possessions=(100, 100))
                games.append(Played(game_id, home_team, away_team, states))
    for game in games:
        for team in (game.home, game.away):
            miles, clock = came(paths, game.game_id, team)
            game.states[team] |= {
                "thousand_miles": (miles or 0.0) / 1000,
                "hours_east": float(max(clock or 0, 0)),
                "hours_west": float(max(-(clock or 0), 0)),
            }
    add_game(paths, GAME, GAME_DAY, LAKERS, NUGGETS, status="scheduled")
    return Season(home, tuple(games))


@pytest.fixture(scope="module")
def season(tmp_path_factory: pytest.TempPathFactory) -> Season:
    return made_season(tmp_path_factory.mktemp("season") / "NBA_SIM")


def planted(home: Path, season: Season, effects: dict[str, tuple[float, float]]) -> Paths:
    """A copy of the made-up season with effects planted in its scores: for each condition named,
    what one of it adds to the points the team with it scores, and to the points it allows."""
    shutil.copytree(season.home, home)
    paths = repo_paths(home)
    scores = {}
    for game in season.games:
        points = {}
        for team, other, side in ((game.home, game.away, 1), (game.away, game.home, -1)):
            points[team] = LEAGUE + side * EDGE / 2
            for state, (scored, allowed) in effects.items():
                points[team] += scored * game.states[team][state] + allowed * game.states[other][state]
        scores[game.game_id] = (points[game.away], points[game.home])
    rescore(paths, scores)
    return paths


# G2, travel.


def test_travel_is_how_far_a_team_came_and_across_how_many_hours_of_clock(paths: Paths) -> None:
    # The Lakers were in New York on Sunday. Denver hasn't played.
    add_game(paths, "0022500600", date(2026, 1, 18), LAKERS, KNICKS)
    context = build(paths)
    miles, clock = came(paths, GAME, LAKERS)
    assert miles is not None and clock == -2
    # New York to Denver is some 1,630 miles, and two hours back on the clock.
    assert numbers(context, TRAVEL, LAKERS) == {
        "thousand_miles": pytest.approx(1.63, abs=0.02),
        "hours_east": 0.0,
        "hours_west": 2.0,
    }
    assert numbers(context, TRAVEL, LAKERS)["thousand_miles"] == round(miles / 1000, 6)
    # A team with no game before this one has come from nowhere.
    assert numbers(context, TRAVEL, NUGGETS) == {"thousand_miles": 0.0, "hours_east": 0.0, "hours_west": 0.0}
    # No game has been played to its end with its possessions counted, so there is no effect to give.
    assert len(context.of(TRAVEL)) == 6 and context.table(TRAVEL, ConditionEffects) is None


def test_a_team_that_came_east_has_its_hours_as_hours_east(paths: Paths) -> None:
    # The Lakers were at home on Sunday, and Denver in New York on Saturday.
    add_game(paths, "0022500600", date(2026, 1, 18), CELTICS, LAKERS)
    add_game(paths, "0022500590", date(2026, 1, 17), NUGGETS, KNICKS)
    context = build(paths)
    assert numbers(context, TRAVEL, LAKERS) == {
        "thousand_miles": pytest.approx(0.83, abs=0.02),
        "hours_east": 1.0,
        "hours_west": 0.0,
    }
    assert numbers(context, TRAVEL, NUGGETS) == {
        "thousand_miles": pytest.approx(1.63, abs=0.02),
        "hours_east": 0.0,
        "hours_west": 2.0,
    }


# G3, altitude.


def gained(paths: Paths, team_id: int, game_id: str = GAME) -> float | None:
    return numbers(build(paths, game_id=game_id), ALTITUDE, team_id)["thousand_feet_gained"]


def test_altitude_is_the_height_a_visitor_has_gained_over_its_own_arena(paths: Paths) -> None:
    # The Lakers' arena is 270 feet up and Denver's 5,280.
    add_game(paths, "0022500500", date(2026, 1, 10), KNICKS, LAKERS)
    assert gained(paths, LAKERS) == 5.01
    assert gained(paths, NUGGETS) == 0.0
    # A lower arena played at since doesn't change what the Lakers are used to.
    add_game(paths, "0022500600", date(2026, 1, 18), LAKERS, KNICKS)
    assert gained(paths, LAKERS) == 5.01


def test_a_team_that_has_just_played_as_high_has_gained_nothing(paths: Paths) -> None:
    add_game(paths, "0022500500", date(2026, 1, 10), KNICKS, LAKERS)
    # The Lakers were in Denver on Friday, four days before, which is too long ago to count.
    add_game(paths, "0022500580", date(2026, 1, 16), LAKERS, NUGGETS)
    assert gained(paths, LAKERS) == 5.01
    # On Saturday, three days before, it isn't.
    add_game(paths, "0022500590", date(2026, 1, 17), LAKERS, NUGGETS)
    assert gained(paths, LAKERS) == 0.0


def test_a_team_at_a_lower_arena_or_one_no_higher_has_gained_nothing(home: Path) -> None:
    paths = database(home)
    add_game(paths, "0022500500", date(2026, 1, 10), LAKERS, KNICKS)
    add_game(paths, "0022500510", date(2026, 1, 11), CELTICS, NUGGETS)
    add_game(paths, GAME, GAME_DAY, NUGGETS, LAKERS, status="scheduled")
    assert gained(paths, NUGGETS) == 0.0 and gained(paths, LAKERS) == 0.0
    # The Knicks, from 35 feet, gain 235 in Los Angeles.
    add_game(paths, "0022500630", date(2026, 1, 22), KNICKS, LAKERS, status="scheduled")
    assert gained(paths, KNICKS, "0022500630") == 0.235


def test_a_team_whose_own_arena_the_schedule_does_not_show_has_gained_nothing(paths: Paths) -> None:
    # The Lakers have no home game on the season's schedule, so there is nothing to measure from.
    assert gained(paths, LAKERS) == 0.0
    assert len(build(paths).of(ALTITUDE)) == 2


# What the conditions add to scoring.

BACK_TO_BACK = {"is_back_to_back": (-3.0, 2.0)}


def table(context: Context, feature: str) -> ConditionEffects:
    """One feature's table of effects, which the context must have."""
    found = context.table(feature, ConditionEffects)
    assert found is not None
    return found


def effects(paths: Paths, feature: str, **changes: object) -> dict[str, tuple[float, float]]:
    """One feature's effects: what each of its conditions adds to the points a team scores and to
    the points it allows, by the condition."""
    context = build(paths, with_effects(**{feature: changes}))
    return {
        state: (effect.scored, effect.allowed)
        for state, effect in table(context, feature).by_condition.items()
    }


def test_with_nothing_planted_no_condition_has_an_effect(home: Path, season: Season) -> None:
    paths = planted(home, season, {})
    context = build(paths)
    for feature in (REST, TRAVEL, ALTITUDE):
        found = table(context, feature)
        assert list(found.by_condition) == list(CONDITIONS[feature])
        assert all((effect.scored, effect.allowed) == (0.0, 0.0) for effect in found.by_condition.values())
        # Each is from every game of the season so far.
        assert found.games == len(season.games)
        # A feature's effects are in its table, and its values are each a team's.
        assert numbers(context, feature) == {}


def test_what_is_usual_of_a_condition_is_its_average_at_home_and_away(home: Path, season: Season) -> None:
    context = build(planted(home, season, {}))
    for feature, states in (
        (REST, ("is_back_to_back", "is_three_in_four")),
        (TRAVEL, ("thousand_miles", "hours_east", "hours_west")),
        (ALTITUDE, ("thousand_feet_gained",)),
    ):
        found = table(context, feature).by_condition
        for state in states:
            at_home = [game.states[game.home][state] for game in season.games]
            away = [game.states[game.away][state] for game in season.games]
            assert found[state].usual_at_home == pytest.approx(sum(at_home) / len(at_home), abs=1e-6)
            assert found[state].usual_away == pytest.approx(sum(away) / len(away), abs=1e-6)
    # A team at home has gained no height, and visitors have.
    gained = table(context, ALTITUDE).by_condition["thousand_feet_gained"]
    assert gained.usual(at_home=True) == 0.0 and gained.usual(at_home=False) > 0.3
    assert Effect(-1.0, 0.5, 0.1, 0.6).usual(at_home=False) == 0.6


def test_a_planted_effect_of_a_back_to_back_is_found(home: Path, season: Season) -> None:
    paths = planted(home, season, BACK_TO_BACK)
    found = effects(paths, REST, k=BARELY)
    # Nearly all of it. The rest is in the ratings of the teams that had more such nights, which is
    # where the baseline has it too.
    assert set(found) == {"is_back_to_back", "is_three_in_four"}
    assert found["is_back_to_back"] == pytest.approx((-3.0, 2.0), abs=0.3)
    assert found["is_three_in_four"] == pytest.approx((0.0, 0.0), abs=0.3)


def test_a_planted_effect_of_miles_or_of_hours_is_found_as_that_one(home: Path, season: Season) -> None:
    miles = effects(planted(home / "miles", season, {"thousand_miles": (-1.0, 0.5)}), TRAVEL, k=BARELY)
    assert miles["thousand_miles"] == pytest.approx((-1.0, 0.5), abs=0.2)
    assert all(abs(one) < 0.2 for way in ("hours_east", "hours_west") for one in miles[way])
    east = effects(planted(home / "east", season, {"hours_east": (-1.0, 0.5)}), TRAVEL, k=BARELY)
    assert east["hours_east"] == pytest.approx((-1.0, 0.5), abs=0.2)
    assert all(abs(one) < 0.2 for other in ("hours_west", "thousand_miles") for one in east[other])


def test_altitude_is_what_height_explains_beyond_the_arena_and_its_team(home: Path, season: Season) -> None:
    paths = planted(home, season, {"thousand_feet_gained": (-0.6, 0.4)})
    found = effects(paths, ALTITUDE, k=BARELY)
    # Only Denver is high here, so much of what its visitors lose is taken first as Denver's own
    # defense and offense and its arena's edge. Height is given what those leave, which is over half.
    scored, allowed = found["thousand_feet_gained"]
    assert -0.6 < scored < -0.3
    assert 0.2 < allowed < 0.4


def test_k_pulls_a_features_own_effects_toward_none(home: Path, season: Season) -> None:
    paths = planted(home, season, BACK_TO_BACK)
    barely, registered, held = (effects(paths, REST, k=k) for k in (BARELY, 100.0, 1e9))
    for pulled, free in zip(registered["is_back_to_back"], barely["is_back_to_back"], strict=True):
        assert 0 < abs(pulled) < 0.5 * abs(free)
        assert pulled * free > 0
    assert held and all(effect == pytest.approx((0.0, 0.0), abs=1e-4) for effect in held.values())
    # Travel's k is travel's own: the effects of rest are the same whatever it is.
    with_travel_held = build(paths, with_effects(G1={"k": BARELY}, G2={"k": 1e9}))
    assert {
        state: (effect.scored, effect.allowed)
        for state, effect in table(with_travel_held, REST).by_condition.items()
    } == barely


def test_with_effects_off_a_feature_gives_each_teams_condition_and_no_more(
    home: Path, season: Season
) -> None:
    paths = planted(home, season, BACK_TO_BACK)
    on, off = build(paths), build(paths, with_effects(G1={"effects": 0.0}, G3={"effects": 0.0}))
    assert off.table(REST, ConditionEffects) is None and off.table(ALTITUDE, ConditionEffects) is None
    for team in (LAKERS, NUGGETS):
        assert numbers(off, REST, team) == numbers(on, REST, team)
        assert numbers(off, ALTITUDE, team) == numbers(on, ALTITUDE, team)
    # Travel's are still fitted, with rest's and altitude's conditions in the fit as before.
    assert table(off, TRAVEL) == table(on, TRAVEL) and len(table(on, TRAVEL).by_condition) == 3


def test_the_effects_are_fitted_on_three_seasons_and_no_more(home: Path, season: Season) -> None:
    paths = planted(home, season, BACK_TO_BACK)
    before = build(paths)
    # A game of 2022-23, three seasons before, isn't read.
    add_game(
        paths,
        "0022200001",
        date(2022, 11, 1),
        HEAT,
        BULLS,
        season=2022,
        score=(60, 160),
        possessions=(100, 100),
    )
    after = build(paths)
    for feature in (REST, TRAVEL, ALTITUDE):
        assert table(after, feature) == table(before, feature)
    # One of 2023-24 is.
    add_game(
        paths,
        "0022300001",
        date(2023, 11, 1),
        HEAT,
        BULLS,
        season=2023,
        score=(60, 160),
        possessions=(100, 100),
    )
    assert table(build(paths), REST).games == len(season.games) + 1


def test_the_effects_are_those_of_the_weeks_monday(home: Path, season: Season) -> None:
    paths = planted(home, season, BACK_TO_BACK)
    before = build(paths)
    # Monday's game is known by Tuesday afternoon, and the week's fit was made without it.
    add_game(paths, "0022500610", date(2026, 1, 19), HEAT, KNICKS, score=(60, 160), possessions=(100, 100))
    after = build(paths)
    for feature in (REST, TRAVEL, ALTITUDE):
        assert table(after, feature) == table(before, feature)


def test_the_conditions_and_their_effects_read_nothing_past_the_cutoff(home: Path, season: Season) -> None:
    paths = planted(home, season, BACK_TO_BACK)
    # Games that end after Tuesday afternoon's cutoff, each far from what the ratings say: Tuesday
    # night's own, another that night and one on Wednesday. And one of Monday, which is known.
    add_game(paths, "0022500610", date(2026, 1, 19), HEAT, KNICKS, score=(60, 160), possessions=(100, 100))
    add_game(paths, "0022500617", GAME_DAY, BULLS, ROCKETS, score=(90, 150), possessions=(90, 90))
    add_game(paths, "0022500620", date(2026, 1, 21), LAKERS, HEAT, score=(90, 150), possessions=(90, 90))
    found = check(paths, read_registry(with_effects()), AFTERNOON)
    assert found.leaks == () and found.forgot("core.games") == 2
    assert "is_back_to_back" in table(build(paths), REST).by_condition
