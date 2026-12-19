"""Size (P2), fitted on season totals planted by hand, and the prior it gives a player's rebounds,
steals and blocks (C12)."""

from collections.abc import Mapping
from datetime import date
from pathlib import Path

import pytest

from swish.common import Paths
from swish.db import visit
from swish.features import Context, build_context, read_registry
from swish.features.box_rates import (
    AGE_PRIOR,
    ROLE_PRIOR,
    SIZE_PRIOR,
    SLOT_PRIOR,
    STATS,
    rate_of,
    times_league_of,
)
from swish.features.leaks import check
from swish.features.player_profile import LEAST_BY_SIZE, SIZE_STATS, SizeCurve
from tests.features.helpers import (
    LAKERS,
    NUGGETS,
    add_box_line,
    add_game,
    add_player,
    add_player_season,
    add_roster_spell,
    batch,
    database,
    eastern,
    repo_registry,
)
from tests.features.test_team_strength import settings

# Tuesday 20 January 2026: the Lakers at Denver, in the season of 2025-26.
GAME, GAME_DAY = "0022500615", date(2026, 1, 20)
AFTERNOON = eastern(GAME_DAY, 17)
# On the Lakers: a guard, a center, one whose weight isn't on file, and one who isn't on file. On the
# Nuggets: a player of the usual size.
GUARD, CENTER, NO_WEIGHT, NOT_ON_FILE, USUAL = 11, 12, 13, 14, 21
TEAM_OF = {GUARD: LAKERS, CENTER: LAKERS, NO_WEIGHT: LAKERS, NOT_ON_FILE: LAKERS, USUAL: NUGGETS}
SIZE_OF = {GUARD: (74, 190), CENTER: (84, 260), USUAL: (78, 215)}
# The league does half of each count a minute in every season planted.
LEAGUE_RATE = 0.5
# What the planted players did, as a multiple of the league: the level, and what each inch above 78,
# the square of those inches, and each ten pounds above 215 add.
PLANTED = {
    "rebounds": (1.0, 0.08, 0.0, 0.02),
    "steals": (1.0, -0.03, 0.0, 0.0),
    "blocks": (1.0, 0.15, 0.02, 0.01),
}
# The players whose season is on file, with their height, weight and minutes.
SIZED = {
    301: (72, 185, 1000),
    302: (75, 200, 1500),
    303: (78, 215, 2000),
    304: (81, 235, 1500),
    305: (84, 255, 1000),
    306: (80, 250, 800),
    307: (76, 180, 700),
}
FILLER, FILLER_MINUTES = 300, 10000


def planted(stat: str, height: float, weight: float) -> float:
    level, per_inch, per_inch_squared, per_ten_pounds = PLANTED[stat]
    inches = height - 78
    return level + per_inch * inches + per_inch_squared * inches**2 + per_ten_pounds * (weight - 215) / 10


def season_of(
    paths: Paths, player_id: int, season: int, minutes: float, **multiples: float
) -> dict[str, float]:
    """One season's totals: each of the three at the multiple given of the league's rate, and the
    other four at the league's rate. Returns the counts of the three."""
    counts = {stat: multiples.get(stat, 1.0) * LEAGUE_RATE * minutes for stat in STATS}
    add_player_season(paths, player_id, season, minutes, **counts)
    return {stat: counts[stat] for stat in SIZE_STATS}


def league_of(paths: Paths, season: int, players: Mapping[int, tuple[int, int, float]]) -> None:
    """One season of the league: each sized player on the planted curves, and a filler with no size
    on file whose counts bring the league's rate to ``LEAGUE_RATE``."""
    with batch(paths):
        total = dict.fromkeys(SIZE_STATS, 0.0)
        minutes = float(FILLER_MINUTES)
        for player_id, (height, weight, played) in players.items():
            found = season_of(
                paths,
                player_id,
                season,
                played,
                **{stat: planted(stat, height, weight) for stat in SIZE_STATS},
            )
            minutes += played
            for stat in SIZE_STATS:
                total[stat] += found[stat]
        filler = {
            stat: (LEAGUE_RATE * minutes - total[stat]) / (LEAGUE_RATE * FILLER_MINUTES)
            for stat in SIZE_STATS
        }
        season_of(paths, FILLER, season, FILLER_MINUTES, **filler)


@pytest.fixture
def paths(home: Path) -> Paths:
    """Tonight's game and rosters, and one season's totals in which seven players of seven sizes
    are exactly on the planted curves."""
    paths = database(home)
    with batch(paths):
        add_game(paths, GAME, GAME_DAY, LAKERS, NUGGETS, status="scheduled")
        for player, team in TEAM_OF.items():
            add_roster_spell(paths, player, team, eastern(date(2025, 10, 1), 12))
        for player, (height, weight) in SIZE_OF.items():
            add_player(
                paths, player, height=height, weight=weight, wingspan=88.5 if player == CENTER else None
            )
        add_player(paths, NO_WEIGHT, height=80)
        add_player(paths, FILLER)
        for player, (height, weight, _) in SIZED.items():
            add_player(paths, player, height=height, weight=weight)
        league_of(paths, 2024, SIZED)
    return paths


def build(paths: Paths, **numbers: float | None) -> Context:
    """Tonight's context, with every game of a season counting alike in the box rates, and size
    and the draft slot the only priors of step 1.5b in use, whatever the registry has settled on."""
    changed = {"half_life_games": None, SLOT_PRIOR: 1, SIZE_PRIOR: 1, AGE_PRIOR: 0, ROLE_PRIOR: 0} | numbers
    with visit(paths) as db:
        return build_context(db, paths, read_registry(settings(C12=changed)), GAME, AFTERNOON, cached=False)


def size(context: Context, name: str, player_id: int) -> float | None:
    return context.number("P2", name, team_id=TEAM_OF[player_id], player_id=player_id)


def multiples(context: Context, player_id: int) -> dict[str, float | None]:
    return {stat: size(context, times_league_of(stat), player_id) for stat in STATS}


# The curve.


def test_a_curve_gives_the_level_and_a_step_for_each_inch_its_square_and_each_ten_pounds() -> None:
    curve = SizeCurve(level=1.0, per_inch=0.15, per_inch_squared=0.02, per_ten_pounds=0.01, seasons=7)
    assert curve.at(78, 215) == pytest.approx(1.0)
    assert curve.at(84, 215) == pytest.approx(1.0 + 0.9 + 0.72)
    assert curve.at(84, 255) == pytest.approx(1.0 + 0.9 + 0.72 + 0.04)
    assert curve.at(74, 215) == pytest.approx(1.0 - 0.6 + 0.32)
    # No size's multiple is below the least.
    steep = SizeCurve(level=1.0, per_inch=0.3, per_inch_squared=0.0, per_ten_pounds=0.0, seasons=7)
    assert steep.at(72, 215) == LEAST_BY_SIZE


# What the feature gives.


def test_a_player_is_given_what_players_of_his_height_and_weight_did_as_a_multiple_of_the_league(
    paths: Paths,
) -> None:
    context = build(paths)
    for player, (height, weight) in SIZE_OF.items():
        found = multiples(context, player)
        for stat in SIZE_STATS:
            assert found[stat] == pytest.approx(planted(stat, height, weight)), (player, stat)
        # Size says nothing of the other four.
        assert {stat for stat, number in found.items() if number is not None} == set(SIZE_STATS)
    # A center blocks over three times the shots a guard does, and steals fewer balls.
    guard, center = multiples(context, GUARD), multiples(context, CENTER)
    assert (center["blocks"] or 0) > 3 * (guard["blocks"] or 0)
    assert (center["steals"] or 0) < (guard["steals"] or 0)
    # The sample is the seven seasons the curves were fitted on.
    given = [value for value in context.of("P2") if value.name == times_league_of("blocks")]
    assert {value.sample for value in given} == {7.0}


def test_every_player_on_file_has_his_height_weight_and_wingspan(paths: Paths) -> None:
    context = build(paths)
    assert [size(context, name, CENTER) for name in ("height_in", "weight_lb", "wingspan_in")] == [
        84,
        260,
        88.5,
    ]
    assert [size(context, name, GUARD) for name in ("height_in", "weight_lb", "wingspan_in")] == [
        74,
        190,
        None,
    ]
    # One whose weight isn't on file has his height and no multiple.
    assert size(context, "height_in", NO_WEIGHT) == 80 and size(context, "weight_lb", NO_WEIGHT) is None
    assert set(multiples(context, NO_WEIGHT).values()) == {None}
    # One who isn't on file has nothing at all.
    assert {value.player_id for value in context.of("P2")} == {GUARD, CENTER, NO_WEIGHT, USUAL}


def test_a_season_counts_by_its_minutes(home: Path) -> None:
    paths = database(home)
    add_game(paths, GAME, GAME_DAY, LAKERS, NUGGETS, status="scheduled")
    add_roster_spell(paths, USUAL, NUGGETS, eastern(date(2025, 10, 1), 12))
    for player in (USUAL, 301, 302):
        add_player(paths, player, height=78, weight=215)
    add_player(paths, FILLER)
    # Two players of the usual size: one at 0.6 of the league's blocks over 300 minutes, one at 1.2
    # over 100.
    season_of(paths, 301, 2024, 300, blocks=0.6)
    season_of(paths, 302, 2024, 100, blocks=1.2)
    season_of(paths, FILLER, 2024, 1000, blocks=1.1)
    found = multiples(build(paths), USUAL)
    assert found["blocks"] == pytest.approx(0.75)
    assert found["rebounds"] == pytest.approx(1.0) and found["steals"] == pytest.approx(1.0)


def test_the_season_being_played_is_not_fitted_on(paths: Paths) -> None:
    before = build(paths)
    # Long after, the database has this season's totals, in which a center blocks nothing.
    add_player(paths, 308, height=84, weight=260)
    season_of(paths, 308, 2025, 3000, blocks=0.0, rebounds=0.0)
    assert build(paths).of("P2") == before.of("P2")


def test_size_reads_nothing_from_after_the_cutoff(paths: Paths) -> None:
    add_player(paths, 308, height=84, weight=260)
    season_of(paths, 308, 2025, 3000, blocks=0.0)
    found = check(paths, read_registry(repo_registry()), AFTERNOON)
    assert found.leaks == () and found.forgot("ref.player_seasons") > 0


# The prior of a player's rates.


def league_plays(paths: Paths) -> None:
    """A game of each of the last two seasons in which the player of the usual size does one of
    each count a minute, so the league's rate of each is 1."""
    with batch(paths):
        add_game(paths, "0022400900", date(2025, 3, 5), LAKERS, NUGGETS, season=2024)
        add_game(paths, "0022500540", date(2026, 1, 8), LAKERS, NUGGETS)
        for game_id in ("0022400900", "0022500540"):
            add_box_line(
                paths, game_id, USUAL, NUGGETS, 30,
                points=30, rebounds=30, assists=30, threes=30, steals=30, blocks=30, turnovers=30,
            )  # fmt: skip


def rate(context: Context, player_id: int, stat: str) -> float | None:
    return context.number("C12", rate_of(stat), team_id=TEAM_OF[player_id], player_id=player_id)


def test_a_player_with_no_game_starts_from_the_leagues_rate_times_his_sizes_multiple(paths: Paths) -> None:
    league_plays(paths)
    context = build(paths)
    for player, (height, weight) in ((GUARD, SIZE_OF[GUARD]), (CENTER, SIZE_OF[CENTER])):
        for stat in SIZE_STATS:
            assert rate(context, player, stat) == pytest.approx(planted(stat, height, weight)), (player, stat)
        # The other four start from the league's rate, as before.
        assert rate(context, player, "points") == pytest.approx(1.0)
    # So does everything of a player with no size on file, and of every player with the size prior
    # switched off.
    assert rate(context, NOT_ON_FILE, "blocks") == pytest.approx(1.0)
    off = build(paths, **{SIZE_PRIOR: 0})
    assert rate(off, CENTER, "blocks") == pytest.approx(1.0)
    assert off.of("P2") == context.of("P2")


def test_a_players_own_games_pull_him_from_his_sizes_rate(paths: Paths) -> None:
    league_plays(paths)
    # The center played 30 minutes of the game last season and blocked 3 shots.
    add_box_line(paths, "0022400900", CENTER, LAKERS, 30, blocks=3)
    context = build(paths, prior_k=30.0)
    # The league blocked 63 shots in 90 minutes over the two seasons.
    first = 63 / 90 * planted("blocks", *SIZE_OF[CENTER])
    assert rate(context, CENTER, "blocks") == pytest.approx((3 + 30 * first) / (30 + 30))
    off = build(paths, prior_k=30.0, **{SIZE_PRIOR: 0})
    assert rate(off, CENTER, "blocks") == pytest.approx((3 + 30 * 63 / 90) / (30 + 30))


def test_a_rookies_draft_slot_and_his_size_both_count(paths: Paths) -> None:
    league_plays(paths)
    # A second season on file, in which one more center was a rookie, the first pick at 21: his
    # rebounds were what his size says, 1.56 times the league's.
    sized = SIZED | {309: (84, 255, 1200)}
    add_player(paths, 309, pick=1, draft_year=2023, height=84, weight=255)
    league_of(paths, 2023, sized)
    with visit(paths) as db:
        db.execute(
            "UPDATE ref.players SET draft_pick = 1, draft_round = 1, draft_year = 2025 WHERE player_id = ?",
            [CENTER],
        )
    context = build(paths)
    slot = context.number("P5", times_league_of("rebounds"), team_id=LAKERS, player_id=CENTER)
    by_size = size(context, times_league_of("rebounds"), CENTER)
    assert slot is not None and by_size is not None
    assert slot == pytest.approx(planted("rebounds", 84, 255))
    assert by_size == pytest.approx(planted("rebounds", *SIZE_OF[CENTER]))
    assert rate(context, CENTER, "rebounds") == pytest.approx(slot * by_size)
