"""The team anchors: team offense and defense (I1), team pace (I2) and home court (G4).

Each is fitted on made-up games with strengths planted in them and no noise, so the fit has one right
answer. With nearly no pull toward the average it must find that answer, and with the pull it must
land between the answer and the average.
"""

from collections.abc import Mapping
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from swish.common import FeaturesSettings, Paths
from swish.db import visit
from swish.features import Context, build_context, read_registry
from swish.features.leaks import check
from tests.features.helpers import (
    CELTICS,
    HOME_OF,
    KNICKS,
    LAKERS,
    NUGGETS,
    add_game,
    batch,
    database,
    eastern,
    registry_with,
    repo_registry,
)

TEAMS = (LAKERS, NUGGETS, KNICKS, CELTICS)
# What is planted, each adding to nothing over the four teams, so the league's average is the league's.
LEAGUE, EDGE = 110, 4
OFFENSE = {LAKERS: 4, NUGGETS: -2, KNICKS: 1, CELTICS: -3}
DEFENSE = {LAKERS: -1, NUGGETS: 3, KNICKS: -2, CELTICS: 0}
LEAGUE_PACE = 100
PACE = {LAKERS: 2, NUGGETS: -1, KNICKS: -3, CELTICS: 2}
STRENGTH = {LAKERS: 5, NUGGETS: -1, KNICKS: -3, CELTICS: -1}
ARENA = {LAKERS: -1, NUGGETS: 3, KNICKS: -1, CELTICS: -1}

# Tuesday 20 January 2026: the Lakers at Denver. The fit is as of Monday the 19th.
GAME, GAME_DAY = "0022500615", date(2026, 1, 20)
AFTERNOON = eastern(GAME_DAY, 17)
# Nearly no pull: a penalty too small to move an effect in its sixth decimal place by much.
BARELY = 1e-6
NEAR = 1e-4


def settings(**changes: Mapping[str, object]) -> FeaturesSettings:
    """The repository's registry with some features' numbers changed: I1={"k": 1.0}. A name the
    entry doesn't have is one of its tuned numbers. A feature the registry has dropped is built
    where a test changes it, so that its own tests still run."""
    kept = repo_registry().features
    changed = {}
    for feature_id, change in changes.items():
        entry = kept[feature_id]
        fields = {name: value for name, value in change.items() if name in type(entry).model_fields}
        tuned = {name: value for name, value in change.items() if name not in fields}
        revived = {"status": "candidate"} if entry.status == "dropped" else {}
        changed[feature_id] = entry.model_copy(update=revived | fields | {"tuned": entry.tuned | tuned})
    return registry_with(changed)


def build(
    paths: Paths, registry: FeaturesSettings | None = None, game_id: str = GAME, cutoff: datetime = AFTERNOON
) -> Context:
    with visit(paths) as db:
        return build_context(db, paths, read_registry(registry or settings()), game_id, cutoff, cached=False)


def round_robin(
    paths: Paths,
    first_day: date,
    *,
    season: int = 2025,
    offense: dict[int, int] = OFFENSE,
    defense: dict[int, int] = DEFENSE,
    paced: bool = False,
) -> None:
    """Every team at home to every other once, a game a day from ``first_day``: 12 games.

    Each team has 100 possessions, so its points are its points per 100: the league's average, its
    offense, the opponent's defense, and half the home edge more or less. With ``paced`` the scores
    are left alone and each team has the possessions the two teams' paces make.
    """
    with batch(paths):
        day = first_day
        for home in TEAMS:
            for away in TEAMS:
                if home == away:
                    continue
                game_id = f"00{season % 100}{day:%m%d}{home % 100:02d}{away % 100:02d}"
                if paced:
                    pace = LEAGUE_PACE + PACE[home] + PACE[away]
                    add_game(paths, game_id, day, away, home, season=season, possessions=(pace, pace))
                else:
                    home_points = LEAGUE + offense[home] + defense[away] + EDGE // 2
                    away_points = LEAGUE + offense[away] + defense[home] - EDGE // 2
                    add_game(
                        paths, game_id, day, away, home, season=season, score=(away_points, home_points),
                        possessions=(100, 100),
                    )  # fmt: skip
                day += timedelta(days=1)


@pytest.fixture
def paths(home: Path) -> Paths:
    paths = database(home)
    add_game(paths, GAME, GAME_DAY, LAKERS, NUGGETS, status="scheduled")
    return paths


def numbers(context: Context, feature: str, team_id: int | None = None) -> dict[str, float | None]:
    return {value.name: value.number for value in context.of(feature) if value.team_id == team_id}


def samples(context: Context, feature: str, team_id: int | None = None) -> dict[str, float | None]:
    return {value.name: value.sample for value in context.of(feature) if value.team_id == team_id}


# I1: team offense and defense.


def test_planted_offense_and_defense_are_found_when_nothing_pulls_them(paths: Paths) -> None:
    round_robin(paths, date(2026, 1, 1))
    context = build(paths, settings(I1={"k": BARELY, "half_life_games": None}))
    # Every game went exactly as planted, so no margin fell any way from what the ratings say.
    assert numbers(context, "I1") == {
        "league_per_100": pytest.approx(LEAGUE, abs=NEAR),
        "margin_spread": pytest.approx(0, abs=NEAR),
        "total_spread": pytest.approx(0, abs=NEAR),
    }
    assert numbers(context, "I1", LAKERS) == {
        "offense_per_100": pytest.approx(114, abs=NEAR),
        "defense_per_100": pytest.approx(109, abs=NEAR),
    }
    assert numbers(context, "I1", NUGGETS) == {
        "offense_per_100": pytest.approx(108, abs=NEAR),
        "defense_per_100": pytest.approx(113, abs=NEAR),
    }
    # Six games each, counted evenly, and the 12 games of the league.
    assert samples(context, "I1", LAKERS)["offense_per_100"] == pytest.approx(6, abs=NEAR)
    assert samples(context, "I1") == {"league_per_100": 12, "margin_spread": 12, "total_spread": 12}


def test_the_pull_moves_a_rating_toward_the_leagues_average_and_never_past_it(paths: Paths) -> None:
    round_robin(paths, date(2026, 1, 1))
    as_registered = numbers(build(paths), "I1", LAKERS)
    offense, defense = as_registered["offense_per_100"], as_registered["defense_per_100"]
    assert offense is not None and LEAGUE < offense < 114
    assert defense is not None and 109 < defense < LEAGUE
    # A stronger pull moves it further.
    harder = numbers(build(paths, settings(I1={"k": 60.0})), "I1", LAKERS)["offense_per_100"]
    assert harder is not None and LEAGUE < harder < offense
    # Under a pull with no end every team is the league's average, which leans to the newest games.
    flat = build(paths, settings(I1={"k": 1e9}))
    league = numbers(flat, "I1")["league_per_100"]
    assert numbers(flat, "I1", LAKERS) == {
        "offense_per_100": pytest.approx(league, abs=NEAR),
        "defense_per_100": pytest.approx(league, abs=NEAR),
    }


def test_last_seasons_games_count_and_count_for_less_the_longer_the_offseason(paths: Paths) -> None:
    # Last season the teams were as planted. This season every team has been average.
    level = dict.fromkeys(TEAMS, 0)
    round_robin(paths, date(2025, 1, 1), season=2024)
    round_robin(paths, date(2026, 1, 1), offense=level, defense=level)

    def lakers_offense(**change: object) -> float:
        offense = numbers(build(paths, settings(I1={"k": BARELY} | change)), "I1", LAKERS)["offense_per_100"]
        assert offense is not None
        return offense

    # With every game counted alike, the rating is halfway between the two seasons.
    assert lakers_offense(half_life_games=None) == pytest.approx(112, abs=NEAR)
    # With a half-life, this season's games count for more,
    short_summer = lakers_offense(offseason_games=0.0)
    assert LEAGUE < short_summer < 112
    # and a longer offseason leaves last season less still.
    long_summer = lakers_offense(offseason_games=40.0)
    assert LEAGUE < long_summer < short_summer
    # A season further back isn't read at all.
    round_robin(paths, date(2024, 1, 1), season=2023, offense=dict.fromkeys(TEAMS, 50))
    assert lakers_offense(offseason_games=40.0) == long_summer


def test_a_rating_changes_on_monday_and_not_between(paths: Paths) -> None:
    round_robin(paths, date(2026, 1, 1))
    next_game = "0022500700"
    add_game(paths, next_game, date(2026, 1, 27), LAKERS, NUGGETS, status="scheduled")
    before = numbers(build(paths), "I1", LAKERS)
    # On Monday the 19th the Lakers score 150 on 100 possessions.
    add_game(
        paths, "0022500610", date(2026, 1, 19), CELTICS, LAKERS, score=(110, 150), possessions=(100, 100)
    )
    assert numbers(build(paths), "I1", LAKERS) == before
    # Through Sunday the 25th the fit is still the one of the 19th,
    sunday = numbers(build(paths, game_id=next_game, cutoff=eastern(date(2026, 1, 25), 17)), "I1", LAKERS)
    assert sunday == before
    # and from Monday the 26th the game is in it.
    after = numbers(build(paths, game_id=next_game, cutoff=eastern(date(2026, 1, 27), 17)), "I1", LAKERS)
    assert after["offense_per_100"] > before["offense_per_100"]  # type: ignore[operator]


def test_a_team_with_no_game_is_at_the_leagues_average_on_the_prior_alone(paths: Paths) -> None:
    add_game(paths, "0022500500", date(2026, 1, 5), KNICKS, CELTICS, score=(104, 116), possessions=(100, 100))
    context = build(paths, settings(I1={"half_life_games": None}, I2={"half_life_games": None}))
    assert numbers(context, "I1", LAKERS) == {"offense_per_100": 110.0, "defense_per_100": 110.0}
    # The registry's k, and nothing else behind it.
    assert samples(context, "I1", LAKERS) == {"offense_per_100": 8.0, "defense_per_100": 8.0}
    assert numbers(context, "I2", LAKERS) == {"pace_per_48": 100.0}
    assert samples(context, "I2", LAKERS) == {"pace_per_48": 5.0}


def test_with_no_finished_game_every_anchor_is_missing(paths: Paths) -> None:
    context = build(paths)
    for feature in ("I1", "I2", "G4"):
        values = context.of(feature)
        assert values and all(value.number is None and value.sample is None for value in values)
    assert {value.name for value in context.of("I1")} == {
        "league_per_100",
        "offense_per_100",
        "defense_per_100",
    }


# I2: team pace.


def test_planted_pace_is_found_and_overtime_is_counted_by_the_minute(paths: Paths) -> None:
    round_robin(paths, date(2026, 1, 1), paced=True)
    # One more game, which went to overtime: Denver and New York make a pace of 96, and 53 minutes
    # at that pace are 106 possessions.
    add_game(paths, "0022500590", date(2026, 1, 14), KNICKS, NUGGETS, possessions=(106, 106), periods=5)
    context = build(paths, settings(I2={"k": BARELY, "half_life_games": None}))
    assert numbers(context, "I2") == {
        "league_pace_per_48": pytest.approx(LEAGUE_PACE, abs=NEAR),
        # Twelve games of 48 minutes and one of 53.
        "game_minutes": pytest.approx((12 * 48 + 53) / 13, abs=1e-6),
    }
    assert numbers(context, "I2", LAKERS) == {"pace_per_48": pytest.approx(102, abs=NEAR)}
    assert numbers(context, "I2", NUGGETS) == {"pace_per_48": pytest.approx(99, abs=NEAR)}
    assert samples(context, "I2", NUGGETS) == {"pace_per_48": pytest.approx(7, abs=NEAR)}


def test_playoff_games_have_a_pace_of_their_own(paths: Paths) -> None:
    round_robin(paths, date(2026, 1, 1), paced=True)
    # Last spring's playoff games were four possessions slower, whoever played.
    for number, (away, home) in enumerate(
        ((LAKERS, NUGGETS), (NUGGETS, LAKERS), (KNICKS, CELTICS), (CELTICS, KNICKS))
    ):
        pace = LEAGUE_PACE - 4 + PACE[home] + PACE[away]
        add_game(
            paths, f"004240010{number}", date(2025, 5, 1 + number), away, home, season=2024,
            season_type="playoffs", possessions=(pace, pace),
        )  # fmt: skip
    add_game(paths, "0042500101", GAME_DAY, KNICKS, CELTICS, status="scheduled", season_type="playoffs")
    barely = settings(I2={"k": BARELY, "half_life_games": None})
    regular = build(paths, barely)
    assert numbers(regular, "I2")["league_pace_per_48"] == pytest.approx(LEAGUE_PACE, abs=NEAR)
    assert numbers(regular, "I2", LAKERS) == {"pace_per_48": pytest.approx(102, abs=NEAR)}
    playoff = build(paths, barely, game_id="0042500101")
    assert numbers(playoff, "I2")["league_pace_per_48"] == pytest.approx(LEAGUE_PACE - 4, abs=NEAR)
    assert numbers(playoff, "I2", KNICKS) == {"pace_per_48": pytest.approx(LEAGUE_PACE - 4 - 3, abs=NEAR)}


# G4: home court.


def home_games(paths: Paths, first_day: date, *, season: int = 2025) -> None:
    """Every team at home to every other once. The visitor scores 110 on 100 possessions and the home
    team 110 plus the gap in strength, the league's home edge and its arena's own."""
    with batch(paths):
        day = first_day
        for home in TEAMS:
            for away in TEAMS:
                if home == away:
                    continue
                points = LEAGUE + STRENGTH[home] - STRENGTH[away] + EDGE + ARENA[home]
                game_id = f"00{season % 100}{day:%m%d}{home % 100:02d}{away % 100:02d}"
                add_game(
                    paths,
                    game_id,
                    day,
                    away,
                    home,
                    season=season,
                    score=(LEAGUE, points),
                    possessions=(100, 100),
                )
                day += timedelta(days=1)


def test_the_planted_home_edge_and_an_arenas_own_are_found_when_nothing_pulls_them(paths: Paths) -> None:
    home_games(paths, date(2026, 1, 1))
    context = build(paths, settings(G4={"k": BARELY, "team_k": BARELY}))
    assert numbers(context, "G4") == {
        "league_home_per_100": pytest.approx(EDGE, abs=NEAR),
        "venue_per_100": pytest.approx(ARENA[NUGGETS], abs=NEAR),
        "home_per_100": pytest.approx(EDGE + ARENA[NUGGETS], abs=NEAR),
    }
    # The 12 games of the league, and Denver's three at home.
    assert samples(context, "G4") == {
        "league_home_per_100": 12,
        "venue_per_100": pytest.approx(3, abs=NEAR),
        "home_per_100": None,
    }


def test_an_arenas_own_edge_is_pulled_heavily_toward_the_leagues(paths: Paths) -> None:
    home_games(paths, date(2026, 1, 1))
    as_registered = numbers(build(paths), "G4")
    assert as_registered["league_home_per_100"] == pytest.approx(EDGE, abs=0.1)
    # Three home games say little against a pull of 400.
    assert 0 < as_registered["venue_per_100"] < 0.1  # type: ignore[operator]
    assert samples(build(paths), "G4")["venue_per_100"] == 403.0


def test_a_game_at_a_neutral_site_has_no_home_edge(paths: Paths) -> None:
    home_games(paths, date(2026, 1, 1))
    barely = settings(G4={"k": BARELY, "team_k": BARELY})
    # A game played on a neutral floor went as the two teams' strengths say, with no edge. It moves
    # nothing.
    add_game(
        paths, "0022500580", date(2026, 1, 14), KNICKS, LAKERS, neutral=True,
        score=(LEAGUE, LEAGUE + STRENGTH[LAKERS] - STRENGTH[KNICKS]), possessions=(100, 100),
    )  # fmt: skip
    assert numbers(build(paths, barely), "G4")["league_home_per_100"] == pytest.approx(EDGE, abs=NEAR)
    # And tonight's game, were it on a neutral floor.
    add_game(paths, "0022500616", GAME_DAY, KNICKS, CELTICS, status="scheduled", neutral=True)
    neutral = build(paths, barely, game_id="0022500616")
    assert numbers(neutral, "G4") == {
        "league_home_per_100": pytest.approx(EDGE, abs=NEAR),
        "venue_per_100": None,
        "home_per_100": 0.0,
    }


def test_home_court_reads_three_seasons_and_no_more(paths: Paths) -> None:
    home_games(paths, date(2024, 1, 1), season=2023)
    barely = settings(G4={"k": BARELY, "team_k": BARELY})
    assert numbers(build(paths, barely), "G4")["league_home_per_100"] == pytest.approx(EDGE, abs=NEAR)
    assert HOME_OF[NUGGETS] is not None
    # A home win by 60 four seasons ago isn't read.
    add_game(
        paths,
        "0022200001",
        date(2023, 1, 1),
        KNICKS,
        NUGGETS,
        season=2022,
        score=(100, 160),
        possessions=(100, 100),
    )
    assert numbers(build(paths, barely), "G4")["league_home_per_100"] == pytest.approx(EDGE, abs=NEAR)


# All three.


def test_the_anchors_read_nothing_from_after_the_cutoff_or_from_the_market(paths: Paths) -> None:
    round_robin(paths, date(2026, 1, 1))
    # Games of the 19th, the 20th and the 21st are in the database with their results, as they are
    # when a past day is checked.
    add_game(
        paths, "0022500610", date(2026, 1, 19), CELTICS, LAKERS, score=(110, 150), possessions=(100, 100)
    )
    add_game(paths, "0022500617", GAME_DAY, KNICKS, CELTICS, score=(90, 140), possessions=(90, 90))
    add_game(paths, "0022500620", date(2026, 1, 21), LAKERS, KNICKS, score=(90, 140), possessions=(90, 90))
    found = check(paths, read_registry(settings()), AFTERNOON)
    # The games of the 20th and the 21st had results to forget. The 19th's was known.
    assert found.leaks == () and found.forgot("core.games") == 2
    assert numbers(build(paths), "I1", LAKERS)["offense_per_100"] is not None


def test_the_margins_spread_is_how_far_the_games_fell_from_the_ratings(paths: Paths) -> None:
    round_robin(paths, date(2026, 1, 1))
    # Two more games between teams of nothing planted against each other would move the ratings.
    # So the fit is pulled so hard that every team is the league's average and nobody has an edge:
    # each game is then expected to be level, and the spread is the root mean square of the margins.
    context = build(paths, settings(I1={"k": 1e9, "half_life_games": None}, G4={"k": 1e9}))
    margins = [
        (LEAGUE + OFFENSE[home] + DEFENSE[away] + EDGE // 2)
        - (LEAGUE + OFFENSE[away] + DEFENSE[home] - EDGE // 2)
        for home in TEAMS
        for away in TEAMS
        if home != away
    ]
    # One home edge for the league is still fitted, and each game is set against the fit made
    # without it. So each margin is measured from the mean of the other eleven.
    others = [(sum(margins) - margin) / (len(margins) - 1) for margin in margins]
    expected = (
        sum((margin - other) ** 2 for margin, other in zip(margins, others, strict=True)) / len(margins)
    ) ** 0.5
    assert numbers(context, "I1")["margin_spread"] == pytest.approx(expected, abs=1e-3)
    # Measured from the mean of all twelve, as before the review, it came to a twelfth less.
    mean = sum(margins) / len(margins)
    inside = (sum((margin - mean) ** 2 for margin in margins) / len(margins)) ** 0.5
    assert expected == pytest.approx(inside * 12 / 11)
    # The total's spread is measured the same way: each game's two scores together, from the mean of
    # the other eleven games' totals.
    totals = [
        2 * LEAGUE + OFFENSE[home] + DEFENSE[away] + OFFENSE[away] + DEFENSE[home]
        for home in TEAMS
        for away in TEAMS
        if home != away
    ]
    rest = [(sum(totals) - total) / (len(totals) - 1) for total in totals]
    apart = (
        sum((total - other) ** 2 for total, other in zip(totals, rest, strict=True)) / len(totals)
    ) ** 0.5
    assert apart > 1
    assert numbers(context, "I1")["total_spread"] == pytest.approx(apart, abs=1e-3)
