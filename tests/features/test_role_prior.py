"""The role prior of the rates of a chance (C2, C5, C8) and of the shares beside the shooter and
on defense (C4, C9, C10, D3, D4, D6): a player with nothing behind him starts from what the
players of his roles do."""

from datetime import date
from pathlib import Path

import pytest

from swish.common import Paths
from swish.features import Context
from swish.features.offense import (
    ROLE_PRIOR,
    ZONES,
    foul_rate_of,
    share_of,
    turnover_rate_of,
)
from swish.features.player_profile import POSITIONS
from swish.features.shares import block_rate_of
from tests.features.helpers import (
    LAKERS,
    NUGGETS,
    add_game,
    add_player,
    add_roster_spell,
    batch,
    database,
    eastern,
    writing,
)
from tests.features.test_offense import (
    ABOVE,
    AUSTIN,
    CORNER,
    GAME,
    GAME_DAY,
    LEBRON,
    MID,
    NEW,
    NIKOLA,
    PAINT,
    RIM,
    build,
    of,
    this_season,
)
from tests.features.test_shares import LEAGUE_ASSISTS, LEAGUE_DEFENSIVE, LEAGUE_OFFENSIVE
from tests.features.test_shares import build as build_shares
from tests.features.test_shares import this_season as a_night_of_credits

EARLIER = "0022500540"
# A rostered Laker who isn't on file and hasn't played: nothing says what he is.
NOT_ON_FILE = 17
# What each of the three who played did by the box score, which is what his position is read
# from: Austin's threes and assists are a guard's, and Nikola's rebounds and blocks a big's.
BOX = {LEBRON: (20, 4, 6, 6, 1), AUSTIN: (16, 10, 9, 2, 0), NIKOLA: (18, 1, 3, 14, 3)}
# Each one's attempts in the half court, by zone, as ``this_season`` plants them, with the
# chances he ended, his turnovers with a steal, and his tries for two with those that drew a foul.
ATTEMPTS = {
    LEBRON: {MID: 4, RIM: 4},
    AUSTIN: {ABOVE: 5, CORNER: 5},
    NIKOLA: {PAINT: 10},
}
ENDED = {LEBRON: (14, 2), AUSTIN: (10, 0), NIKOLA: (12, 0)}
TWOS = {LEBRON: (11, 2), AUSTIN: (0, 0), NIKOLA: (11, 0)}
SWITCHED: dict[str, float | None] = {ROLE_PRIOR: 1}
# The switch off, as the registry had it until 2024-25 was scored. It is on there since.
OFF: dict[str, float | None] = {ROLE_PRIOR: 0}


def with_the_roles(paths: Paths) -> Context:
    return build(paths, C2=SWITCHED, C5=SWITCHED, C8=SWITCHED)


def without_the_roles(paths: Paths) -> Context:
    return build(paths, C2=OFF, C5=OFF, C8=OFF)


@pytest.fixture
def paths(home: Path) -> Paths:
    paths = database(home)
    with batch(paths):
        add_game(paths, GAME, GAME_DAY, LAKERS, NUGGETS, status="scheduled")
        for player, team in ((LEBRON, LAKERS), (AUSTIN, LAKERS), (NEW, LAKERS), (NIKOLA, NUGGETS)):
            add_roster_spell(paths, player, team, eastern(date(2025, 10, 1), 12))
    return paths


@pytest.fixture
def played(paths: Paths) -> Paths:
    """One game of January with its box score, a new guard on file and a player who isn't."""
    with batch(paths):
        this_season(paths)
        box_scores(paths)
        add_player(paths, NEW, position="G")
        add_roster_spell(paths, NOT_ON_FILE, LAKERS, eastern(date(2025, 10, 1), 12))
    return paths


def box_scores(paths: Paths) -> None:
    """Give the three who played the box score their positions are read from."""
    with writing(paths) as db:
        for player, (shots, threes, assists, rebounds, blocks) in BOX.items():
            db.execute(
                """
                UPDATE core.player_games
                SET fga = ?, fg3a = ?, ast = ?, oreb = 0, dreb = ?, blk = ?
                WHERE game_id = ? AND player_id = ?
                """,
                [shots, threes, assists, rebounds, blocks, EARLIER, player],
            )


def scores(context: Context) -> dict[int, tuple[float, ...]]:
    """The three players' position scores (P3), in the order of ``POSITIONS``."""
    found = {}
    for player in BOX:
        mine = [of(context, "P3", name, player) for name in POSITIONS]
        assert all(score is not None for score in mine)
        found[player] = tuple(float(score or 0.0) for score in mine)
    return found


def by_role(context: Context, counts: dict[int, float], of_them: dict[int, float]) -> list[float]:
    """Each role's rate: the players' counts over what they are counted of, each player counted
    by his score for the role."""
    mine = scores(context)
    return [
        sum(mine[player][role] * counts[player] for player in BOX)
        / sum(mine[player][role] * of_them[player] for player in BOX)
        for role in range(len(POSITIONS))
    ]


def test_a_new_guard_starts_from_the_guards_mix(played: Paths) -> None:
    off, on = without_the_roles(played), with_the_roles(played)
    taken = {player: float(sum(zones.values())) for player, zones in ATTEMPTS.items()}
    guards = {}
    for zone in ZONES:
        from_it = {player: float(zones.get(zone, 0)) for player, zones in ATTEMPTS.items()}
        league = sum(from_it.values()) / sum(taken.values())
        guards[zone] = by_role(on, from_it, taken)[POSITIONS.index("guard")]
        # With the switch off he has the league's mix, and with it on the guards'.
        assert of(off, "C2", share_of(zone), NEW) == pytest.approx(league, abs=1e-6)
        assert of(on, "C2", share_of(zone), NEW) == pytest.approx(guards[zone], abs=1e-6)
        # A player nothing is known of has the league's either way.
        assert of(on, "C2", share_of(zone), NOT_ON_FILE) == pytest.approx(league, abs=1e-6)
    assert sum(guards.values()) == pytest.approx(1.0)
    # Austin is the guard of the three, so the guards take more threes than the league does.
    assert guards[ABOVE] > 10 / 28 / 2 + 0.05
    # A player's own mix moves by less, as his own attempts are in it.
    for player in BOX:
        mine = [of(on, "C2", share_of(zone), player) for zone in ZONES]
        assert sum(share or 0.0 for share in mine) == pytest.approx(1.0, abs=1e-5)


def test_his_turnovers_and_fouls_start_from_the_guards_too(played: Paths) -> None:
    off, on = without_the_roles(played), with_the_roles(played)
    ended = {player: float(chances) for player, (chances, _) in ENDED.items()}
    stolen = {player: float(lost) for player, (_, lost) in ENDED.items()}
    guards = by_role(on, stolen, ended)[POSITIONS.index("guard")]
    assert of(off, "C8", turnover_rate_of("live"), NEW) == pytest.approx(2 / 36, abs=1e-6)
    assert of(on, "C8", turnover_rate_of("live"), NEW) == pytest.approx(guards, abs=1e-6)
    tried = {player: float(tries) for player, (tries, _) in TWOS.items()}
    fouled = {player: float(fouls) for player, (_, fouls) in TWOS.items()}
    guards = by_role(on, fouled, tried)[POSITIONS.index("guard")]
    assert of(off, "C5", foul_rate_of(2), NEW) == pytest.approx(2 / 22, abs=1e-6)
    assert of(on, "C5", foul_rate_of(2), NEW) == pytest.approx(guards, abs=1e-6)
    # The league's own numbers are what they were.
    for name in (f"league_{turnover_rate_of('live')}", f"league_{foul_rate_of(2)}"):
        feature = "C8" if "turnover" in name else "C5"
        assert on.number(feature, name) == off.number(feature, name)


def test_without_a_box_score_no_role_has_a_rate_and_the_leagues_stands(paths: Paths) -> None:
    this_season(paths)
    add_player(paths, NEW, position="G")
    off, on = without_the_roles(paths), with_the_roles(paths)
    for zone in ZONES:
        assert of(on, "C2", share_of(zone), NEW) == of(off, "C2", share_of(zone), NEW)
    assert of(on, "C8", turnover_rate_of("live"), NEW) == of(off, "C8", turnover_rate_of("live"), NEW)


# The shares. What each of the three was credited with on the night ``a_night_of_credits`` plants,
# and what it is counted over: his assists over his teammates' makes, his rebounds over the
# rebounded misses on each side, and his blocks over the opponents' misses at the rim.
ASSISTS = {LEBRON: (4, 6), AUSTIN: (3, 8), NIKOLA: (0, 0)}
OFFENSIVE = {LEBRON: (1, 6), AUSTIN: (1, 6), NIKOLA: (0, 2)}
DEFENSIVE = {LEBRON: (1, 2), AUSTIN: (0, 2), NIKOLA: (3, 6)}
RIM_BLOCKS = {LEBRON: (0, 0), AUSTIN: (0, 0), NIKOLA: (1, 3)}


def guards_or_league(context: Context, counted: dict[int, tuple[int, int]], league: float) -> float:
    """What a new guard starts from: the guards' share, or the league's where a role has nothing
    to count a share over."""
    mine = scores(context)
    over = [sum(mine[player][role] * counted[player][1] for player in BOX) for role in range(len(POSITIONS))]
    if not all(over):
        return league
    return by_role(
        context,
        {player: float(credits) for player, (credits, _) in counted.items()},
        {player: float(chances) for player, (_, chances) in counted.items()},
    )[POSITIONS.index("guard")]


def test_a_new_guards_shares_start_from_the_guards(paths: Paths) -> None:
    a_night_of_credits(paths)
    box_scores(paths)
    add_player(paths, NEW, position="G")
    off = build_shares(paths, C4=OFF, C9=OFF, C10=OFF, D6=OFF, D3=OFF, D4=OFF, D7=OFF)
    on = build_shares(
        paths, C4=SWITCHED, C9=SWITCHED, C10=SWITCHED, D6=SWITCHED, D3=SWITCHED, D4=SWITCHED, D7=SWITCHED
    )
    asked = (
        ("C9", "assist_rate", ASSISTS, LEAGUE_ASSISTS),
        ("C10", "offensive_rebound_share", OFFENSIVE, LEAGUE_OFFENSIVE),
        ("D6", "defensive_rebound_share", DEFENSIVE, LEAGUE_DEFENSIVE),
        ("D3", block_rate_of(RIM), RIM_BLOCKS, 1 / 15),
    )
    moved = 0
    for feature, name, counted, league in asked:
        assert of(off, feature, name, NEW) == pytest.approx(league, abs=1e-6)
        expected = guards_or_league(on, counted, league)
        assert of(on, feature, name, NEW) == pytest.approx(expected, abs=1e-6)
        moved += abs(expected - league) > 1e-4
        # The league's own number, where the feature gives one, is what it was.
        for value in off.of(feature):
            if value.player_id is None:
                assert on.number(feature, value.name) == value.number
    # At least the assists and the rebounds have a guards' share that isn't the league's.
    assert moved >= 3
