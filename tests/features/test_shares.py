"""Assisted share (C4), assist rate (C9), offensive rebounding (C10), blocks (D3), forced turnovers
(D4), defensive rebounding (D6) and fouls committed (D7), counted from chances planted by hand."""

from datetime import date, datetime
from pathlib import Path

import pytest

from swish.common import Paths
from swish.db import visit
from swish.features import Context, build_context, read_registry
from swish.features.offense import k_of
from swish.features.shares import (
    BLOCK_ZONE_OF,
    BLOCK_ZONES,
    AssistedShares,
    BlockRates,
    assisted_share_of,
    block_rate_of,
)
from tests.features.helpers import LAKERS, NUGGETS, add_game, add_roster_spell, batch, database, eastern
from tests.features.test_offense import (
    ABOVE,
    AFTERNOON,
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
    Planted,
    of,
    sample,
)
from tests.features.test_team_strength import settings

# A Laker and a Nugget on the floor whom no roster has.
ROLE_PLAYER, OTHER_NUGGET = 13, 22
K, PRIOR_K, ZONE_K = 20.0, 40.0, 30.0
ALIKE = {"half_life_games": None, "k": K, "prior_k": PRIOR_K}


@pytest.fixture
def paths(home: Path) -> Paths:
    paths = database(home)
    with batch(paths):
        add_game(paths, GAME, GAME_DAY, LAKERS, NUGGETS, status="scheduled")
        for player, team in ((LEBRON, LAKERS), (AUSTIN, LAKERS), (NEW, LAKERS), (NIKOLA, NUGGETS)):
            add_roster_spell(paths, player, team, eastern(date(2025, 10, 1), 12))
    return paths


def build(paths: Paths, cutoff: datetime = AFTERNOON, **changes: dict[str, float | None]) -> Context:
    """Tonight's context for stage 2, with every game of a season counting alike and each feature
    pulled by this file's numbers, unless a change says otherwise."""
    numbers: dict[str, dict[str, float | None]] = {
        "C4": dict(ALIKE),
        "C9": dict(ALIKE),
        "C10": dict(ALIKE),
        "D6": dict(ALIKE),
        "D3": {"half_life_games": None, "offseason_games": 0} | {k_of(zone): ZONE_K for zone in BLOCK_ZONES},
        "D4": {"half_life_games": None, "offseason_games": 0, "k": K},
        "D7": dict(ALIKE),
    }
    for feature_id, change in changes.items():
        numbers[feature_id] = numbers[feature_id] | change
    registry = read_registry(settings(**numbers))
    with visit(paths) as db:
        return build_context(db, paths, registry, GAME, cutoff, stage=2, cached=False)


def this_season(
    paths: Paths, game_id: str = "0022500540", day: date = date(2026, 1, 8), season: int = 2025
) -> Planted:
    """One game of January.

    The Lakers make 12 shots, 7 of them assisted. LeBron makes 4 at the rim, 3 from Austin's
    passes, and 2 from midrange on his own. Austin makes 4 from above the break, 3 from LeBron's
    passes. A role player makes 2 in the paint, 1 from LeBron's pass. They miss 7: LeBron 3 at the
    rim, one of them blocked by Nikola, and Austin 4 from above the break. Nikola rebounds 3 of
    them, Denver has one as a team, Austin and LeBron get one each, and the period ends on one.

    Nikola makes 3 in the paint, one from a teammate's pass, and misses 2 there. LeBron blocks one
    and rebounds it, and the other goes out of bounds to Denver.
    """
    game = Planted(paths, game_id, day, season=season)
    game.add(LEBRON, "made_fg", 3, zone=RIM, assist=AUSTIN)
    game.add(LEBRON, "made_fg", zone=RIM)
    game.add(LEBRON, "made_fg", 2, zone=MID)
    game.add(AUSTIN, "made_fg", 3, zone=ABOVE, assist=LEBRON)
    game.add(AUSTIN, "made_fg", zone=ABOVE)
    game.add(ROLE_PLAYER, "made_fg", zone=PAINT, assist=LEBRON)
    game.add(ROLE_PLAYER, "made_fg", zone=PAINT)
    game.add(LEBRON, "missed_fg", zone=RIM, block=NIKOLA, rebound="defensive", rebounder=NIKOLA)
    game.add(LEBRON, "missed_fg", zone=RIM, rebound="defensive", rebounder=NIKOLA)
    game.add(LEBRON, "missed_fg", zone=RIM, rebound="offensive", rebounder=AUSTIN)
    game.add(AUSTIN, "missed_fg", zone=ABOVE, rebound="defensive", rebounder=NIKOLA)
    game.add(AUSTIN, "missed_fg", zone=ABOVE, rebound="team_defensive")
    game.add(AUSTIN, "missed_fg", zone=ABOVE, rebound="offensive", rebounder=LEBRON)
    game.add(AUSTIN, "missed_fg", zone=ABOVE)
    game.add(NIKOLA, "made_fg", zone=PAINT, assist=OTHER_NUGGET)
    game.add(NIKOLA, "made_fg", 2, zone=PAINT)
    game.add(NIKOLA, "missed_fg", zone=PAINT, block=LEBRON, rebound="defensive", rebounder=LEBRON)
    game.add(NIKOLA, "missed_fg", zone=PAINT, rebound="team_offensive")
    return game


# The league's counts in that game: 15 makes of which 8 were assisted, and 8 rebounded misses.
MADE, ASSISTED, REBOUNDED = 15, 8, 8
LEAGUE_ASSISTS = ASSISTED / (4 * MADE)
LEAGUE_OFFENSIVE, LEAGUE_DEFENSIVE = 2 / (5 * REBOUNDED), 4 / (5 * REBOUNDED)


def test_an_assisted_share_is_a_players_assisted_makes_over_his_makes_from_a_zone(paths: Paths) -> None:
    this_season(paths)
    context = build(paths)
    table = context.table("C4", AssistedShares)
    assert table is not None
    # Nobody made a shot from the corner, so the league has no share for it.
    assert table.by_zone == {RIM: 0.75, PAINT: 0.4, MID: 0.0, ABOVE: 0.75}
    assert table.makes == (4, 5, 2, 0, 4)
    # Nikola's one assisted make of three in the paint, pulled toward the league's two of five.
    paint = assisted_share_of(PAINT)
    assert of(context, "C4", paint, NIKOLA) == pytest.approx((1 + K * 0.4) / (3 + K), abs=1e-6)
    assert sample(context, "C4", paint, NIKOLA) == pytest.approx(3 + K)
    assert of(context, "C4", assisted_share_of(RIM)) == pytest.approx(0.75, abs=1e-6)
    assert of(context, "C4", assisted_share_of(MID)) == 0
    # A player with no make from a zone has the league's share, and none where it has none.
    assert of(context, "C4", paint) == pytest.approx(0.4, abs=1e-6) and sample(context, "C4", paint) == K
    assert of(context, "C4", assisted_share_of(CORNER)) is None
    assert len(context.of("C4")) == 5 * 4


def test_an_assist_rate_is_a_players_assists_over_his_teammates_makes_on_the_floor(paths: Paths) -> None:
    this_season(paths)
    context = build(paths)
    assert context.number("C9", "league_assist_rate") == pytest.approx(LEAGUE_ASSISTS, abs=1e-6)
    # LeBron was on the floor for 6 makes by teammates and assisted 4. His own 6 aren't his to assist.
    assert of(context, "C9", "assist_rate") == pytest.approx((4 + K * LEAGUE_ASSISTS) / (6 + K), abs=1e-6)
    assert sample(context, "C9", "assist_rate") == pytest.approx(6 + K)
    austin = (3 + K * LEAGUE_ASSISTS) / (8 + K)
    assert of(context, "C9", "assist_rate", AUSTIN) == pytest.approx(austin, abs=1e-6)
    # Nikola's teammates made nothing, and a player with no game has the league's rate too.
    assert of(context, "C9", "assist_rate", NIKOLA) == pytest.approx(LEAGUE_ASSISTS, abs=1e-6)
    assert of(context, "C9", "assist_rate", NEW) == pytest.approx(LEAGUE_ASSISTS, abs=1e-6)
    assert sample(context, "C9", "assist_rate", NEW) == K
    assert len(context.of("C9")) == 4 + 1


def test_a_rebounding_share_is_a_players_rebounds_over_the_rebounded_misses_on_the_floor(
    paths: Paths,
) -> None:
    this_season(paths)
    context = build(paths)
    # Of the 8 rebounded misses, players of the offense got 2 and of the defense 4, and each team 1.
    assert context.number("C10", "league_offensive_rebound_share") == pytest.approx(LEAGUE_OFFENSIVE)
    assert context.number("C10", "league_team_offensive_share") == pytest.approx(1 / 8)
    assert context.number("D6", "league_defensive_rebound_share") == pytest.approx(LEAGUE_DEFENSIVE)
    assert context.number("D6", "league_team_defensive_share") == pytest.approx(1 / 8)
    # The five shares of each side and the two teams' add up to every rebound.
    assert sum((5 * LEAGUE_OFFENSIVE, 5 * LEAGUE_DEFENSIVE, 2 / 8)) == pytest.approx(1.0)
    # The Lakers had 6 misses rebounded, the one the period ended on left out. LeBron got one.
    offensive, defensive = "offensive_rebound_share", "defensive_rebound_share"
    assert of(context, "C10", offensive) == pytest.approx((1 + K * LEAGUE_OFFENSIVE) / (6 + K), abs=1e-6)
    assert sample(context, "C10", offensive) == pytest.approx(6 + K)
    assert of(context, "C10", offensive, NIKOLA) == pytest.approx(K * LEAGUE_OFFENSIVE / (2 + K), abs=1e-6)
    # On defense Nikola got 3 of those 6, and LeBron one of Denver's two.
    assert of(context, "D6", defensive, NIKOLA) == pytest.approx(
        (3 + K * LEAGUE_DEFENSIVE) / (6 + K), abs=1e-6
    )
    assert of(context, "D6", defensive) == pytest.approx((1 + K * LEAGUE_DEFENSIVE) / (2 + K), abs=1e-6)
    assert of(context, "D6", defensive, NEW) == pytest.approx(LEAGUE_DEFENSIVE, abs=1e-6)
    assert len(context.of("C10")) == 4 + 2 and len(context.of("D6")) == 4 + 2


def test_a_block_rate_is_a_players_blocks_over_the_misses_from_a_zone_on_the_floor(paths: Paths) -> None:
    this_season(paths)
    context = build(paths)
    table = context.table("D3", BlockRates)
    assert table is not None
    assert BLOCK_ZONES == (RIM, PAINT, MID, "three")
    assert BLOCK_ZONE_OF[CORNER] == BLOCK_ZONE_OF[ABOVE] == "three" and BLOCK_ZONE_OF[RIM] == RIM
    # One of 3 misses at the rim and one of 2 in the paint were blocked, with five defenders on the
    # floor for each, and none of the 4 threes. Nobody missed from midrange.
    assert table.by_zone == {RIM: round(1 / 15, 6), PAINT: 0.1, "three": 0.0}
    assert table.misses == (3, 2, 0, 4)
    rim = block_rate_of(RIM)
    assert of(context, "D3", rim, NIKOLA) == pytest.approx((1 + ZONE_K / 15) / (3 + ZONE_K), abs=1e-6)
    assert sample(context, "D3", rim, NIKOLA) == pytest.approx(3 + ZONE_K)
    assert of(context, "D3", block_rate_of(PAINT)) == pytest.approx(
        (1 + ZONE_K * 0.1) / (2 + ZONE_K), abs=1e-6
    )
    # The miss the period ended on is a miss he was on the floor for: 4 threes.
    assert of(context, "D3", block_rate_of("three"), NIKOLA) == 0
    assert sample(context, "D3", block_rate_of("three"), NIKOLA) == pytest.approx(4 + ZONE_K)
    # LeBron wasn't on defense for a miss at the rim, and nobody has a rate from midrange.
    assert of(context, "D3", rim) == pytest.approx(1 / 15, abs=1e-6)
    assert of(context, "D3", block_rate_of(MID)) is None
    assert len(context.of("D3")) == 4 * 4


def with_the_ball_lost(game: Planted) -> None:
    """Beside a game's shots: the Lakers lose the ball four times, twice to Nikola, once to
    another Nugget and once out of bounds, and Denver once, to LeBron. LeBron is fouled on a shot
    he misses, by Nikola, and Nikola on one he makes, by Austin."""
    game.add(LEBRON, "turnover", 2, turnover_type="live", steal=NIKOLA)
    game.add(AUSTIN, "turnover", turnover_type="live", steal=OTHER_NUGGET)
    game.add(LEBRON, "turnover", turnover_type="dead")
    game.add(NIKOLA, "turnover", turnover_type="live", steal=LEBRON)
    game.add(LEBRON, "free_throws", is_shooting_foul=True, fouler=NIKOLA, fta=2, ftm=1)
    game.add(NIKOLA, "made_fg", zone=PAINT, is_shooting_foul=True, fouler=AUSTIN, fta=1, ftm=1)


def test_a_steal_rate_is_a_players_steals_over_the_chances_the_opponents_ended(paths: Paths) -> None:
    with_the_ball_lost(this_season(paths))
    context = build(paths, D4={"lineup_weight": 0.5})
    # The Lakers ended 24 chances: 19 shots, 4 turnovers and the fouled miss. Denver ended 7. Four
    # of the 31 had a steal, with five defenders on the floor for each.
    league = 4 / (5 * 31)
    assert context.number("D4", "league_steal_rate") == pytest.approx(league, abs=1e-6)
    assert context.number("D4", "lineup_weight") == 0.5
    assert of(context, "D4", "steal_rate", NIKOLA) == pytest.approx((2 + K * league) / (24 + K), abs=1e-6)
    assert sample(context, "D4", "steal_rate", NIKOLA) == pytest.approx(24 + K)
    assert of(context, "D4", "steal_rate") == pytest.approx((1 + K * league) / (7 + K), abs=1e-6)
    assert of(context, "D4", "steal_rate", AUSTIN) == pytest.approx(K * league / (7 + K), abs=1e-6)
    assert of(context, "D4", "steal_rate", NEW) == pytest.approx(league, abs=1e-6)
    assert len(context.of("D4")) == 4 + 2
    # It reads three seasons as one tally, an offseason counted as more games.
    older = Planted(paths, "0022300900", date(2024, 3, 3), season=2023)
    older.add(LEBRON, "turnover", 4, turnover_type="live", steal=NIKOLA)
    aged = build(paths, D4={"half_life_games": 5, "offseason_games": 3})
    weight, newest = 0.5 ** ((1 + 2 * 3) / 5), 1.0
    league = 8 / (5 * 35)
    rate = (weight * 4 + newest * 2 + K * league) / (weight * 4 + newest * 24 + K)
    assert of(aged, "D4", "steal_rate", NIKOLA) == pytest.approx(rate, abs=1e-6)


def test_a_shooting_foul_rate_is_the_fouls_a_player_is_charged_with_over_the_opponents_tries(
    paths: Paths,
) -> None:
    with_the_ball_lost(this_season(paths))
    context = build(paths, D7={"lineup_weight": 0.25})
    # The Lakers tried 20 times, the fouled miss among them, and Denver 6. Two drew a shooting foul.
    league = 2 / (5 * 26)
    assert context.number("D7", "league_shooting_foul_rate") == pytest.approx(league, abs=1e-6)
    assert context.number("D7", "lineup_weight") == 0.25
    name = "shooting_foul_rate"
    assert of(context, "D7", name, NIKOLA) == pytest.approx((1 + K * league) / (20 + K), abs=1e-6)
    assert sample(context, "D7", name, NIKOLA) == pytest.approx(20 + K)
    assert of(context, "D7", name, AUSTIN) == pytest.approx((1 + K * league) / (6 + K), abs=1e-6)
    assert of(context, "D7", name) == pytest.approx(K * league / (6 + K), abs=1e-6)
    assert of(context, "D7", name, NEW) == pytest.approx(league, abs=1e-6)
    # Each of the four rostered players has the two rates and the share of offensive fouls, and
    # the game the league's three and the two weights.
    assert len(context.of("D7")) == 3 * 4 + 5
    # Last season's rate is the prior, itself pulled toward the league's.
    last = Planted(paths, "0022400900", date(2025, 3, 3), season=2024)
    last.add(LEBRON, "free_throws", 5, is_shooting_foul=True, fouler=NIKOLA, fta=2, ftm=2)
    again = build(paths)
    league = 7 / (5 * 31)
    before = (5 + PRIOR_K * league) / (5 + PRIOR_K)
    assert of(again, "D7", name, NIKOLA) == pytest.approx((1 + K * before) / (20 + K), abs=1e-6)


def test_before_the_league_has_taken_a_shot_every_share_is_missing(paths: Paths) -> None:
    context = build(paths)
    built = ("C4", "C9", "C10", "D3", "D4", "D6", "D7")
    # The weight the model gives a lineup is a setting, and is there from the start.
    assert all(
        value.number is None
        for feature_id in built
        for value in context.of(feature_id)
        if not value.name.endswith("lineup_weight")
    )
    assert context.table("C4", AssistedShares) is None and context.table("D3", BlockRates) is None
    assert [len(context.of(feature_id)) for feature_id in built] == [20, 5, 6, 16, 6, 6, 17]


def test_last_seasons_share_is_the_prior_and_is_itself_pulled_toward_the_leagues(paths: Paths) -> None:
    this_season(paths)
    last = Planted(paths, "0022400900", date(2025, 3, 3), season=2024)
    last.add(AUSTIN, "made_fg", 10, zone=ABOVE, assist=LEBRON)
    last.add(NIKOLA, "missed_fg", 4, zone=RIM, rebound="defensive", rebounder=LEBRON)
    context = build(paths)
    # The league over both seasons: 18 assisted of 25 makes, and 8 defensive rebounds of 12.
    league = 18 / (4 * 25)
    before = (10 + PRIOR_K * league) / (10 + PRIOR_K)
    assert of(context, "C9", "assist_rate") == pytest.approx((4 + K * before) / (6 + K), abs=1e-6)
    league = 8 / (5 * 12)
    before = (4 + PRIOR_K * league) / (4 + PRIOR_K)
    assert of(context, "D6", "defensive_rebound_share") == pytest.approx((1 + K * before) / (2 + K), abs=1e-6)
    # Austin's ten assisted threes of last season pull his share above the break toward one.
    above = assisted_share_of(ABOVE)
    share = 13 / 14
    before = (10 + PRIOR_K * share) / (10 + PRIOR_K)
    assert of(context, "C4", above, AUSTIN) == pytest.approx((3 + K * before) / (4 + K), abs=1e-6)
    # A game of two seasons back isn't read by these. Blocks read it.
    older = Planted(paths, "0022300900", date(2024, 3, 3), season=2023)
    older.add(AUSTIN, "made_fg", 5, zone=ABOVE)
    older.add(LEBRON, "missed_fg", 5, zone=RIM, block=NIKOLA, rebound="defensive", rebounder=NIKOLA)
    again = build(paths)
    for feature_id, name, player in (
        ("C4", above, AUSTIN),
        ("C9", "assist_rate", LEBRON),
        ("D6", "defensive_rebound_share", NIKOLA),
    ):
        assert of(again, feature_id, name, player) == of(context, feature_id, name, player)
    assert of(again, "D3", block_rate_of(RIM), NIKOLA) > of(context, "D3", block_rate_of(RIM), NIKOLA)  # type: ignore[operator]


def test_the_newest_of_a_players_games_count_most(paths: Paths) -> None:
    this_season(paths)
    later = Planted(paths, "0022500550", date(2026, 1, 10))
    later.add(AUSTIN, "made_fg", 6, zone=ABOVE)
    context = build(paths, C9={"half_life_games": 1})
    # The league: 8 assisted of 21 makes. The game of the 8th counts half, where LeBron assisted 4 of 6.
    league = 8 / (4 * 21)
    rate = (0.5 * 4 + K * league) / (0.5 * 6 + 6 + K)
    assert of(context, "C9", "assist_rate") == pytest.approx(rate, abs=1e-6)
    # Blocks count each offseason as more games: a block of last season, 2 games and a summer of 3 back.
    last = Planted(paths, "0022400900", date(2025, 3, 3), season=2024)
    last.add(LEBRON, "missed_fg", 4, zone=RIM, block=NIKOLA)
    aged = build(paths, D3={"half_life_games": 5, "offseason_games": 3})
    weight = 0.5 ** ((2 + 3) / 5)
    # The league's rim: 5 blocked of 7 misses.
    league = 5 / (5 * 7)
    rate = (weight * 4 + 0.5 ** (1 / 5) * 1 + ZONE_K * league) / (weight * 4 + 0.5 ** (1 / 5) * 3 + ZONE_K)
    assert of(aged, "D3", block_rate_of(RIM), NIKOLA) == pytest.approx(rate, abs=1e-6)


def test_heaves_garbage_time_and_the_preseason_are_left_out(paths: Paths) -> None:
    this_season(paths)
    context = build(paths)
    game = Planted(paths, "0022500550", date(2026, 1, 10))
    game.add(AUSTIN, "made_fg", 3, zone=ABOVE, assist=LEBRON, start_margin=25, start_seconds=2500.0)
    game.add(
        AUSTIN, "missed_fg", zone=ABOVE, is_heave=True, block=NIKOLA, rebound="defensive", rebounder=NIKOLA
    )
    game.add(LEBRON, "turnover", 2, turnover_type="live", steal=NIKOLA, start_margin=25, start_seconds=2500.0)
    game.add(
        LEBRON,
        "free_throws",
        is_shooting_foul=True,
        fouler=NIKOLA,
        fta=2,
        start_margin=25,
        start_seconds=2500.0,
    )
    preseason = Planted(paths, "0012500010", date(2025, 10, 10), season_type="preseason")
    preseason.add(AUSTIN, "made_fg", 3, zone=ABOVE, assist=LEBRON)
    preseason.add(LEBRON, "turnover", turnover_type="live", steal=NIKOLA)
    again = build(paths)
    for feature_id in ("C4", "C9", "C10", "D3", "D4", "D6", "D7"):
        assert [value.number for value in again.of(feature_id)] == [
            value.number for value in context.of(feature_id)
        ], feature_id
