"""The role cluster (P4), from box scores planted by hand, and the prior it gives a player's rates
(C12)."""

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
from swish.features.player_profile import (
    POSITIONS,
    PRIOR_MINUTES,
    Position,
    listed_scores,
    role_multiples,
    role_shares,
)
from tests.features.helpers import (
    CELTICS,
    LAKERS,
    NUGGETS,
    add_game,
    add_player,
    add_player_season,
    add_roster_spell,
    batch,
    database,
    eastern,
    repo_registry,
    writing,
)
from tests.features.test_team_strength import settings

# Tuesday 20 January 2026: the Lakers at Denver. The roles are as of Monday the 19th.
GAME, GAME_DAY = "0022500615", date(2026, 1, 20)
AFTERNOON = eastern(GAME_DAY, 17)
EARLIER = "0022500540"
# Five Lakers who have played, from the smallest to the largest, and three who haven't: a listed
# guard, a listed forward and center, and one who isn't on file.
PLAYED = (11, 12, 13, 14, 15)
NEW_GUARD, NEW_BIG, NOT_ON_FILE = 16, 17, 18
# What each of the five does in 36 minutes: the smaller he is the more threes and assists, and the
# larger the more rebounds and blocks.
BOX = {
    11: {"points": 18, "threes": 4, "assists": 8, "rebounds": 2, "blocks": 0, "steals": 2, "turnovers": 3},
    12: {"points": 18, "threes": 3, "assists": 6, "rebounds": 4, "blocks": 0, "steals": 2, "turnovers": 3},
    13: {"points": 18, "threes": 2, "assists": 4, "rebounds": 6, "blocks": 1, "steals": 1, "turnovers": 2},
    14: {"points": 18, "threes": 1, "assists": 2, "rebounds": 8, "blocks": 2, "steals": 1, "turnovers": 2},
    15: {"points": 18, "threes": 0, "assists": 1, "rebounds": 12, "blocks": 3, "steals": 0, "turnovers": 2},
}


def line(paths: Paths, game_id: str, player_id: int, minutes: int = 36, like: int | None = None) -> None:
    """One player's line in a game, with the counts his position is read from and his rates are:
    his own of ``BOX``, or another player's."""
    did = BOX[like or player_id]
    with writing(paths) as db:
        db.execute(
            """
            INSERT INTO core.player_games (
                game_id, player_id, team_id, is_starter, status, seconds, points, fga, fg3a, fg3m, ast,
                oreb, dreb, blk, stl, tov, source, source_file_id, parser_version, loaded_at
            ) VALUES (?, ?, ?, TRUE, 'played', ?, ?, 14, ?, ?, ?, 0, ?, ?, ?, ?, 'nba_stats', 1, 1, now())
            """,
            [
                game_id, player_id, LAKERS, minutes * 60, did["points"], 2 * did["threes"], did["threes"],
                did["assists"], did["rebounds"], did["blocks"], did["steals"], did["turnovers"],
            ],
        )  # fmt: skip


@pytest.fixture
def paths(home: Path) -> Paths:
    """Tonight's game, and one earlier game of the season in which the five played."""
    paths = database(home)
    with batch(paths):
        add_game(paths, GAME, GAME_DAY, LAKERS, NUGGETS, status="scheduled")
        add_game(paths, EARLIER, date(2026, 1, 8), LAKERS, CELTICS)
        for player in (*PLAYED, NEW_GUARD, NEW_BIG, NOT_ON_FILE):
            add_roster_spell(paths, player, LAKERS, eastern(date(2025, 10, 1), 12))
        for player in PLAYED:
            line(paths, EARLIER, player)
        for player, position in ((NEW_GUARD, "G"), (NEW_BIG, "F-C"), (11, "G"), (15, "C")):
            add_player(paths, player, position=position)
    return paths


def build(paths: Paths, **numbers: float | None) -> Context:
    """Tonight's context, with every game of a season counting alike in the box rates, and role and
    size the only priors of step 1.5b in use, whatever the registry has settled on."""
    changed = {"half_life_games": None, SLOT_PRIOR: 0, SIZE_PRIOR: 1, AGE_PRIOR: 0, ROLE_PRIOR: 1} | numbers
    with visit(paths) as db:
        return build_context(db, paths, read_registry(settings(C12=changed)), GAME, AFTERNOON, cached=False)


def role(context: Context, name: str, player_id: int) -> float | None:
    return context.number("P4", name, team_id=LAKERS, player_id=player_id)


def shares(context: Context, player_id: int) -> tuple[float | None, ...]:
    return tuple(role(context, f"{name}_share", player_id) for name in POSITIONS)


def scores(context: Context, player_id: int) -> tuple[float, float, float]:
    guard, wing, big = (context.number("P3", name, team_id=LAKERS, player_id=player_id) for name in POSITIONS)
    assert guard is not None and wing is not None and big is not None
    return guard, wing, big


# The pieces.


def test_a_listed_position_is_each_of_its_letters_in_equal_parts() -> None:
    assert listed_scores("G") == (1.0, 0.0, 0.0)
    assert listed_scores("F") == (0.0, 1.0, 0.0)
    assert listed_scores("C") == (0.0, 0.0, 1.0)
    assert listed_scores("G-F") == (0.5, 0.5, 0.0)
    assert listed_scores("f-c") == (0.0, 0.5, 0.5)
    assert listed_scores(None) is None and listed_scores("") is None and listed_scores("?") is None


def test_a_player_belongs_to_a_role_by_his_scores_and_with_few_minutes_by_his_listed_position() -> None:
    played = Position(0.0, 0.2, 0.8, PRIOR_MINUTES)
    # With as many minutes as the prior counts for, half of each.
    assert role_shares(played, (1.0, 0.0, 0.0)) == pytest.approx((0.5, 0.1, 0.4))
    assert role_shares(Position(0.0, 0.2, 0.8, 3 * PRIOR_MINUTES), (1.0, 0.0, 0.0)) == pytest.approx(
        (0.25, 0.15, 0.6)
    )
    # One of the two alone is taken as it is.
    assert role_shares(played, None) == (0.0, 0.2, 0.8)
    assert role_shares(None, (0.5, 0.5, 0.0)) == (0.5, 0.5, 0.0)
    assert role_shares(None, None) is None


def test_a_roles_rate_counts_each_player_by_his_score_for_it() -> None:
    zeros = [0.0] * (len(STATS) - 1)
    # A guard with 30 points in 100 minutes, a big with 10 in 100, and one who is half of each with
    # 40 in 200. A fourth has no scores and is left out.
    totals = [
        [1, 100.0, 30.0, *zeros],
        [2, 100.0, 10.0, *zeros],
        [3, 200.0, 40.0, *zeros],
        [4, 50.0, 99.0, *zeros],
    ]
    positions = {
        1: Position(1.0, 0.0, 0.0, 100.0),
        2: Position(0.0, 0.0, 1.0, 100.0),
        3: Position(0.5, 0.0, 0.5, 200.0),
    }
    found = role_multiples(positions, totals)
    assert found is not None
    guard, wing, big = found
    # The league scored 80 in 400 minutes: 0.2 a minute. The guards scored 30 + 20 in 100 + 100.
    assert guard[0] == pytest.approx(0.25 / 0.2)
    assert big[0] == pytest.approx(0.15 / 0.2)
    # Nobody is a wing, and nobody rebounded: both are at the league's rate.
    assert wing == (1.0,) * len(STATS) and guard[1:] == (1.0,) * (len(STATS) - 1)
    assert role_multiples({}, totals) is None


# What the feature gives.


def test_a_player_who_has_played_belongs_to_the_roles_by_his_position_scores(paths: Paths) -> None:
    context = build(paths)
    # Not on file, so no listed position: his scores as they are.
    assert shares(context, 13) == pytest.approx(scores(context, 13))
    # Listed as a guard, with 36 minutes behind his scores against the prior's 300.
    weight = 36 / (36 + PRIOR_MINUTES)
    mine = scores(context, 11)
    assert shares(context, 11) == pytest.approx(
        tuple(weight * own + (1 - weight) * told for own, told in zip(mine, (1.0, 0.0, 0.0), strict=True)),
        abs=1e-6,
    )
    assert role(context, "guard_share", 11) is not None
    assert sum(share or 0 for share in shares(context, 11)) == pytest.approx(1.0)
    values = [value for value in context.of("P4") if value.player_id == 11]
    assert {value.sample for value in values} == {36.0}


def test_a_player_who_hasnt_played_belongs_to_them_by_his_listed_position(paths: Paths) -> None:
    context = build(paths)
    assert shares(context, NEW_GUARD) == (1.0, 0.0, 0.0)
    assert shares(context, NEW_BIG) == (0.0, 0.5, 0.5)
    assert {value.sample for value in context.of("P4") if value.player_id == NEW_GUARD} == {0.0}
    # One with neither scores nor a listed position has nothing.
    assert not [value for value in context.of("P4") if value.player_id == NOT_ON_FILE]


def test_a_player_is_given_what_the_players_of_his_roles_do_as_a_multiple_of_the_league(paths: Paths) -> None:
    context = build(paths)
    guard = {stat: role(context, times_league_of(stat), NEW_GUARD) or 0 for stat in STATS}
    big = {stat: role(context, times_league_of(stat), NEW_BIG) or 0 for stat in STATS}
    # The guards make more threes and assists than the league, and the bigs more rebounds and blocks.
    assert guard["threes"] > 1.2 and guard["assists"] > 1.2 and guard["rebounds"] < 0.8
    assert big["threes"] < 0.8 and big["rebounds"] > 1.2 and big["blocks"] > 1.2
    # Everyone scored the same, so a role says nothing of points.
    assert guard["points"] == pytest.approx(1.0) and big["points"] == pytest.approx(1.0)
    # A role's rates are the league's players', each counted by his score: worked out again here
    # from the five's scores and counts.
    positions = {player: Position(*scores(context, player), 36.0) for player in PLAYED}
    totals = [[player, 36.0, *(float(BOX[player][stat]) for stat in STATS)] for player in PLAYED]
    again = role_multiples(positions, totals)
    assert again is not None
    for place, stat in enumerate(STATS):
        assert guard[stat] == pytest.approx(again[0][place], abs=1e-5)
        assert big[stat] == pytest.approx(0.5 * again[1][place] + 0.5 * again[2][place], abs=1e-5)


def test_a_game_of_monday_waits_a_week(paths: Paths) -> None:
    before = build(paths)
    # A game on Monday the 19th in which the smallest of the five rebounds like the largest.
    add_game(paths, "0022500610", date(2026, 1, 19), LAKERS, CELTICS)
    line(paths, "0022500610", 11, like=15)
    assert build(paths).of("P4") == before.of("P4")


def test_the_role_cluster_reads_nothing_from_after_the_cutoff(paths: Paths) -> None:
    add_game(paths, "0022500630", date(2026, 1, 22), LAKERS, CELTICS)
    line(paths, "0022500630", 11)
    found = check(paths, read_registry(repo_registry()), AFTERNOON)
    assert found.leaks == ()
    assert found.forgot("core.games") == 1 and found.forgot("core.player_games") == 1


# The prior of a player's rates.


def rate(context: Context, player_id: int, stat: str) -> float | None:
    return context.number("C12", rate_of(stat), team_id=LAKERS, player_id=player_id)


def test_a_player_with_no_game_starts_from_the_leagues_rate_times_his_roles_multiple(paths: Paths) -> None:
    context = build(paths)
    off = build(paths, **{ROLE_PRIOR: 0})
    for player in (NEW_GUARD, NEW_BIG):
        for stat in STATS:
            league, multiple = rate(off, player, stat), role(context, times_league_of(stat), player)
            assert league is not None and multiple is not None
            assert rate(context, player, stat) == pytest.approx(league * multiple, abs=1e-5), (player, stat)
    # One with no role starts from the league's rate, as before.
    assert rate(context, NOT_ON_FILE, "threes") == rate(off, NOT_ON_FILE, "threes")
    assert off.of("P4") == context.of("P4")


def test_size_speaks_for_rebounds_steals_and_blocks_where_it_is_known(paths: Paths) -> None:
    # The new big's height and weight go on file, with one season's totals of a player his size who
    # did one and a half times the league's rebounds.
    with visit(paths) as db:
        db.execute("UPDATE ref.players SET height_in = 84, weight_lb = 250 WHERE player_id = ?", [NEW_BIG])
    add_player(paths, 301, height=84, weight=250)
    add_player(paths, 302)
    same = dict.fromkeys(STATS, 500.0)
    add_player_season(paths, 301, 2024, 1000, **(same | {"rebounds": 1500.0}))
    add_player_season(paths, 302, 2024, 1000, **(same | {"rebounds": 500.0}))
    context = build(paths)
    without = build(paths, **{ROLE_PRIOR: 0, SIZE_PRIOR: 0})
    by_size = context.number("P2", times_league_of("rebounds"), team_id=LAKERS, player_id=NEW_BIG)
    assert by_size is not None and by_size == pytest.approx(1.5, abs=1e-4)
    league = rate(without, NEW_BIG, "rebounds")
    assert league is not None
    # His rebounds start from his size's multiple and not his role's, and his threes from his role's.
    assert rate(context, NEW_BIG, "rebounds") == pytest.approx(league * by_size, abs=1e-5)
    threes, multiple = rate(without, NEW_BIG, "threes"), role(context, times_league_of("threes"), NEW_BIG)
    assert threes is not None and multiple is not None
    assert rate(context, NEW_BIG, "threes") == pytest.approx(threes * multiple, abs=1e-5)
