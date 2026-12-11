"""Usage (C1), shot mix (C2), accuracy by zone (C3) and turnovers (C8), counted from chances planted
by hand."""

from datetime import date, datetime
from pathlib import Path

import numpy as np
import pytest

from swish.common import Paths
from swish.db import visit
from swish.features import Context, build_context, read_registry
from swish.features.leaks import check
from swish.features.offense import (
    EVEN,
    ZONES,
    ShotMix,
    ZoneAccuracy,
    _ages,
    accuracy_of,
    beside_league,
    fit_strengths,
    k_of,
    moved_to_transition,
    share_of,
    transition_share_of,
    turnover_rate_of,
)
from tests.features.helpers import (
    LAKERS,
    NUGGETS,
    add_chance,
    add_game,
    add_player_game,
    add_roster_spell,
    add_stint,
    database,
    eastern,
)
from tests.features.test_team_strength import settings

RIM, PAINT, MID, CORNER, ABOVE = ZONES
LEBRON, AUSTIN, NIKOLA, NEW = 11, 12, 21, 16
LAKERS_FIVE, NUGGETS_FIVE = (11, 12, 13, 14, 15), (21, 22, 23, 24, 25)
# Tuesday 20 January 2026: the Lakers at Denver. The league's rates are as of Monday the 19th.
GAME, GAME_DAY = "0022500615", date(2026, 1, 20)
AFTERNOON = eastern(GAME_DAY, 17)
K, PRIOR_K, TRANSITION_K, ZONE_K = 20.0, 40.0, 10.0, 30.0
ALIKE = {"half_life_games": None, "prior_k": PRIOR_K}


@pytest.fixture
def paths(home: Path) -> Paths:
    paths = database(home)
    add_game(paths, GAME, GAME_DAY, LAKERS, NUGGETS, status="scheduled")
    for player, team in ((LEBRON, LAKERS), (AUSTIN, LAKERS), (NEW, LAKERS), (NIKOLA, NUGGETS)):
        add_roster_spell(paths, player, team, eastern(date(2025, 10, 1), 12))
    return paths


def build(paths: Paths, cutoff: datetime = AFTERNOON, **changes: dict[str, float | None]) -> Context:
    """Tonight's context for stage 2, with every game of a season counting alike and each feature
    pulled by this file's numbers, unless a change says otherwise."""
    numbers: dict[str, dict[str, float | None]] = {
        "C1": ALIKE | {"k": K},
        "C2": ALIKE | {"k": K, "transition_k": TRANSITION_K},
        "C3": {"half_life_games": None, "nearby": 0} | {k_of(zone): ZONE_K for zone in ZONES},
        "C8": ALIKE | {"k": K},
    }
    for feature_id, change in changes.items():
        numbers[feature_id] = numbers[feature_id] | change
    registry = read_registry(settings(**numbers))
    with visit(paths) as db:
        return build_context(db, paths, registry, GAME, cutoff, stage=2, cached=False)


def of(context: Context, feature_id: str, name: str, player_id: int = LEBRON) -> float | None:
    team_id = NUGGETS if player_id == NIKOLA else LAKERS
    return context.number(feature_id, name, team_id=team_id, player_id=player_id)


def sample(context: Context, feature_id: str, name: str, player_id: int = LEBRON) -> float | None:
    [value] = [one for one in context.of(feature_id) if one.player_id == player_id and one.name == name]
    return value.sample


class Planted:
    """One past game between the two teams with its fives on the floor all night, and a counter for
    the chances put in it."""

    def __init__(
        self, paths: Paths, game_id: str, day: date, season: int = 2025, season_type: str = "regular"
    ) -> None:
        self.paths, self.game_id, self.seq = paths, game_id, 0
        add_game(paths, game_id, day, LAKERS, NUGGETS, season=season, season_type=season_type)
        for player in (LEBRON, AUSTIN):
            add_player_game(paths, game_id, player, LAKERS)
        add_player_game(paths, game_id, NIKOLA, NUGGETS)
        add_stint(paths, game_id, 1, NUGGETS_FIVE, LAKERS_FIVE)

    def add(self, player_id: int | None, end_type: str, many: int = 1, **how: object) -> None:
        """``many`` chances ended one way by one player, or by Denver as a team with no player."""
        teams = (LAKERS, NUGGETS) if player_id in LAKERS_FIVE else (NUGGETS, LAKERS)
        for _ in range(many):
            self.seq += 1
            add_chance(self.paths, self.game_id, self.seq, *teams, player_id, end_type, **how)  # type: ignore[arg-type]

    def shots(self, player_id: int, zone: str, made: int, missed: int, **how: object) -> None:
        self.add(player_id, "made_fg", made, zone=zone, **how)
        self.add(player_id, "missed_fg", missed, zone=zone, **how)


FAST = {"start_type": "live_turnover", "seconds": 5.0}


def this_season(
    paths: Paths, game_id: str = "0022500540", day: date = date(2026, 1, 8), season_type: str = "regular"
) -> Planted:
    """One game of January.

    LeBron ends 14 chances: 1 of 4 from midrange and 2 of 3 at the rim in the half court, 2 of 2 at
    the rim in transition, a made shot at the rim through a foul, a fouled miss, two turnovers with
    a steal and one without. Austin ends 10: 2 of 5 from above the break and 3 of 5 from the corner.
    Nikola ends 12: 6 of 10 in the paint, and in transition a miss in the paint and a make from
    above the break. Denver has one turnover charged to the team.
    """
    game = Planted(paths, game_id, day, season_type=season_type)
    game.shots(LEBRON, MID, 1, 3)
    game.shots(LEBRON, RIM, 2, 1)
    game.shots(LEBRON, RIM, 2, 0, **FAST)
    game.add(LEBRON, "made_fg", zone=RIM, is_shooting_foul=True)
    game.add(LEBRON, "free_throws", is_shooting_foul=True)
    game.add(LEBRON, "turnover", 2, turnover_type="live")
    game.add(LEBRON, "turnover", turnover_type="dead")
    game.shots(AUSTIN, ABOVE, 2, 3)
    game.shots(AUSTIN, CORNER, 3, 2)
    game.shots(NIKOLA, PAINT, 6, 4)
    game.shots(NIKOLA, PAINT, 0, 1, start_type="defensive_rebound", seconds=6.0)
    game.shots(NIKOLA, ABOVE, 1, 0, start_type="defensive_rebound", seconds=8.0)
    game.add(None, "turnover", turnover_type="dead")
    return game


# The league's counts in that game: 36 chances ended by a player, 28 attempts in the half court and
# 4 in transition.
ENDED, SLOW, FAST_ONES = 36, 28, 4
LEAGUE_SLOW = {RIM: 4 / 28, PAINT: 10 / 28, MID: 4 / 28, CORNER: 5 / 28, ABOVE: 5 / 28}
LEAGUE_FAST = {RIM: 2 / 4, PAINT: 1 / 4, MID: 0.0, CORNER: 0.0, ABOVE: 1 / 4}
LEAGUE_MADE = {RIM: 4 / 5, PAINT: 6 / 11, MID: 1 / 4, CORNER: 3 / 5, ABOVE: 3 / 6}


# C8.


def test_a_turnover_rate_is_a_players_turnovers_over_the_chances_he_ended(paths: Paths) -> None:
    this_season(paths)
    context = build(paths)
    live, dead = turnover_rate_of("live"), turnover_rate_of("dead")
    assert context.number("C8", f"league_{live}") == pytest.approx(2 / ENDED, abs=1e-6)
    assert context.number("C8", f"league_{dead}") == pytest.approx(1 / ENDED, abs=1e-6)
    # LeBron ended 14 chances, pulled toward the league's by 20.
    assert of(context, "C8", live) == pytest.approx((2 + K * 2 / ENDED) / (14 + K), abs=1e-6)
    assert of(context, "C8", dead) == pytest.approx((1 + K * 1 / ENDED) / (14 + K), abs=1e-6)
    assert sample(context, "C8", live) == pytest.approx(14 + K)
    # The turnover charged to Denver is no player's.
    assert of(context, "C8", dead, NIKOLA) == pytest.approx((K * 1 / ENDED) / (12 + K), abs=1e-6)
    # A player with no game has the league's rate, with the prior's sample.
    assert of(context, "C8", live, NEW) == pytest.approx(2 / ENDED, abs=1e-6)
    assert sample(context, "C8", live, NEW) == pytest.approx(K)
    # Two rates for each of four players, and the league's two.
    assert len(context.of("C8")) == 2 * 4 + 2


def test_before_the_league_has_ended_a_chance_every_rate_is_missing(paths: Paths) -> None:
    context = build(paths)
    assert all(value.number is None for feature_id in ("C2", "C3", "C8") for value in context.of(feature_id))
    assert len(context.of("C8")) == 10 and len(context.of("C2")) == 40 and len(context.of("C3")) == 20
    assert context.table("C2", ShotMix) is None and context.table("C3", ZoneAccuracy) is None
    assert context.number("C1", "league_team_share") is None
    # Usage starts everybody at a fifth.
    assert of(context, "C1", "strength") == pytest.approx(EVEN)
    assert of(context, "C1", "usual_sum") is None


def test_last_seasons_rate_is_the_prior_and_is_itself_pulled_toward_the_leagues(paths: Paths) -> None:
    this_season(paths)
    last = Planted(paths, "0022400900", date(2025, 3, 3), season=2024)
    last.add(LEBRON, "turnover", 4, turnover_type="live")
    last.shots(LEBRON, MID, 0, 6)
    context = build(paths)
    live = turnover_rate_of("live")
    # The league's rate is over both seasons: 6 of 46.
    league = 6 / (ENDED + 10)
    before = (4 + PRIOR_K * league) / (10 + PRIOR_K)
    assert of(context, "C8", live) == pytest.approx((2 + K * before) / (14 + K), abs=1e-6)
    # Austin played that game and ended nothing in it.
    assert of(context, "C8", live, AUSTIN) == pytest.approx(K * league / (10 + K), abs=1e-6)
    # A game of two seasons back isn't read by the turnovers. Accuracy reads it.
    older = Planted(paths, "0022300900", date(2024, 3, 3), season=2023)
    older.add(LEBRON, "turnover", 5, turnover_type="live")
    older.shots(LEBRON, MID, 3, 0)
    again = build(paths)
    assert of(again, "C8", live) == of(context, "C8", live)
    assert of(again, "C3", accuracy_of(MID)) != of(context, "C3", accuracy_of(MID))


def test_the_newest_of_a_players_games_count_most(paths: Paths) -> None:
    this_season(paths)
    later = Planted(paths, "0022500550", date(2026, 1, 10))
    later.shots(LEBRON, MID, 0, 6)
    context = build(paths, C8={"half_life_games": 1})
    # The league's rate is 2 of 42. The game of the 8th counts half, where he ended 14 and lost 2.
    league = 2 / (ENDED + 6)
    rate = (0.5 * 2 + K * league) / (0.5 * 14 + 6 + K)
    assert of(context, "C8", turnover_rate_of("live")) == pytest.approx(rate, abs=1e-6)
    # A game he played and ended nothing in ages the others all the same: Austin played the 10th.
    austin = (K * league) / (0.5 * 10 + K)
    assert of(context, "C8", turnover_rate_of("live"), AUSTIN) == pytest.approx(austin, abs=1e-6)


def test_heaves_garbage_time_and_the_preseason_are_left_out(paths: Paths) -> None:
    this_season(paths)
    before = build(paths)
    this_season(paths, "0012500010", date(2025, 10, 10), season_type="preseason")
    more = Planted(paths, "0022500550", date(2026, 1, 10))
    more.add(LEBRON, "missed_fg", 3, zone=ABOVE, is_heave=True)
    # A margin of 20 with under 8 minutes left, which is 2,400 seconds in.
    more.add(LEBRON, "turnover", 3, turnover_type="live", start_seconds=2401.0, start_margin=-20)
    after = build(paths)
    for feature_id in ("C1", "C2", "C3", "C8"):
        assert [(one.name, one.number) for one in after.of(feature_id)] == [
            (one.name, one.number) for one in before.of(feature_id)
        ], feature_id
    # A chance with the margin at 19, or a second earlier, is counted.
    more.add(LEBRON, "turnover", turnover_type="live", start_seconds=2401.0, start_margin=19)
    more.add(LEBRON, "turnover", turnover_type="live", start_seconds=2400.0, start_margin=20)
    counted = build(paths)
    league = 4 / (ENDED + 2)
    assert of(counted, "C8", turnover_rate_of("live")) == pytest.approx((4 + K * league) / (16 + K), abs=1e-6)


# C2.


def test_a_mix_is_the_share_of_a_players_attempts_from_each_zone(paths: Paths) -> None:
    this_season(paths)
    context = build(paths)
    league = context.table("C2", ShotMix)
    assert league is not None and league.attempts == (SLOW, FAST_ONES)
    assert league.half_court == pytest.approx(LEAGUE_SLOW, abs=1e-6)
    assert league.transition == pytest.approx(LEAGUE_FAST, abs=1e-6)
    # In the half court LeBron took 4 from midrange and 4 at the rim, the made shot through a foul
    # among them. The fouled miss is no attempt.
    taken = {RIM: 4, MID: 4}
    for zone in ZONES:
        share = (taken.get(zone, 0) + K * LEAGUE_SLOW[zone]) / (8 + K)
        assert of(context, "C2", share_of(zone)) == pytest.approx(share, abs=1e-6), zone
    assert sum(of(context, "C2", share_of(zone)) or 0 for zone in ZONES) == pytest.approx(1.0, abs=1e-5)
    assert sample(context, "C2", share_of(RIM)) == pytest.approx(8 + K)
    # A player with no game has the league's mix.
    assert of(context, "C2", share_of(PAINT), NEW) == pytest.approx(10 / SLOW, abs=1e-6)


def test_a_mix_in_transition_is_pulled_toward_the_half_courts_moved_as_the_leagues_moves(
    paths: Paths,
) -> None:
    this_season(paths)
    context = build(paths)
    league = context.table("C2", ShotMix)
    assert league is not None
    slow = [of(context, "C2", share_of(zone)) or 0.0 for zone in ZONES]
    priors = moved_to_transition(slow, league)
    assert sum(priors) == pytest.approx(1.0)
    # The league takes half its shots in transition at the rim and a seventh in the half court, so
    # the rim's share of a prior grows, and midrange, which the league never takes there, has none.
    assert priors[0] > slow[0] and priors[2] == 0.0
    # LeBron took 2 in transition, both at the rim.
    for place, zone in enumerate(ZONES):
        share = ((2 if zone == RIM else 0) + TRANSITION_K * priors[place]) / (2 + TRANSITION_K)
        assert of(context, "C2", transition_share_of(zone)) == pytest.approx(share, abs=1e-5), zone
    assert sample(context, "C2", transition_share_of(RIM)) == pytest.approx(2 + TRANSITION_K)
    # A chance that began with a rebound and ran 8 seconds is in transition, and one of 9 isn't.
    assert of(context, "C2", transition_share_of(ABOVE), NIKOLA) > priors[4]  # type: ignore[operator]
    more = Planted(paths, "0022500550", date(2026, 1, 10))
    more.shots(NIKOLA, MID, 0, 2, start_type="defensive_rebound", seconds=9.0)
    more.shots(NIKOLA, MID, 0, 2, start_type="offensive_rebound", seconds=2.0)
    again = context_table(build(paths))
    assert again.attempts == (SLOW + 4, FAST_ONES)


def context_table(context: Context) -> ShotMix:
    league = context.table("C2", ShotMix)
    assert league is not None
    return league


def test_a_mix_moves_to_transition_as_the_leagues_does() -> None:
    league = ShotMix(
        dict(zip(ZONES, (0.2, 0.2, 0.2, 0.2, 0.2), strict=True)),
        dict(zip(ZONES, (0.4, 0.2, 0.1, 0.1, 0.2), strict=True)),
        (100, 100),
    )
    moved = moved_to_transition([0.5, 0.0, 0.5, 0.0, 0.0], league)
    # The rim's share doubles and midrange's halves, and the two are made to add up to 1 again.
    assert moved == pytest.approx([0.8, 0.0, 0.2, 0.0, 0.0])
    # A zone the league never takes in the half court keeps its share.
    never = ShotMix({**league.half_court, RIM: 0.0}, league.transition, (100, 100))
    assert moved_to_transition([1.0, 0.0, 0.0, 0.0, 0.0], never) == pytest.approx([1.0, 0, 0, 0, 0])


# C3.


def test_accuracy_is_a_players_makes_over_his_attempts_that_drew_no_foul(paths: Paths) -> None:
    this_season(paths)
    context = build(paths)
    league = context.table("C3", ZoneAccuracy)
    assert league is not None and league.attempts == (5, 11, 4, 5, 6)
    assert league.by_zone == pytest.approx(LEAGUE_MADE, abs=1e-6)
    # LeBron made 4 of 5 at the rim, in the half court and in transition together. The made shot
    # through a foul isn't among them.
    assert of(context, "C3", accuracy_of(RIM)) == pytest.approx((4 + ZONE_K * 4 / 5) / (5 + ZONE_K), abs=1e-6)
    assert of(context, "C3", accuracy_of(MID)) == pytest.approx((1 + ZONE_K * 1 / 4) / (4 + ZONE_K), abs=1e-6)
    assert sample(context, "C3", accuracy_of(MID)) == pytest.approx(4 + ZONE_K)
    # A zone he has no attempt from has the league's rate.
    assert of(context, "C3", accuracy_of(CORNER)) == pytest.approx(3 / 5, abs=1e-6)
    # Each zone is pulled by its own k.
    heavier = build(paths, C3={k_of(MID): 100.0})
    assert of(heavier, "C3", accuracy_of(MID)) == pytest.approx((1 + 100 * 1 / 4) / (4 + 100), abs=1e-6)
    assert of(heavier, "C3", accuracy_of(RIM)) == of(context, "C3", accuracy_of(RIM))


def test_the_other_zones_of_a_kind_move_a_zones_prior(paths: Paths) -> None:
    this_season(paths)
    plain = build(paths)
    context = build(paths, C3={"nearby": 1, "nearby_k": 5.0})
    # Austin made 2 of 5 from above the break, where the league makes half, so 2.5 were expected.
    multiple = beside_league([2], [5 * 3 / 6], 5.0)
    assert multiple == pytest.approx((2 + 5) / (2.5 + 5))
    corner = (3 + ZONE_K * (3 / 5) * multiple) / (5 + ZONE_K)
    assert of(context, "C3", accuracy_of(CORNER), AUSTIN) == pytest.approx(corner, abs=1e-6)
    assert corner < (of(plain, "C3", accuracy_of(CORNER), AUSTIN) or 0)
    # His threes say nothing of his twos, where he has no attempt.
    assert of(context, "C3", accuracy_of(MID), AUSTIN) == pytest.approx(1 / 4, abs=1e-6)
    # LeBron's 4 of 5 at the rim, where 4 were expected, leave his midrange prior where it was, and
    # his 1 of 4 from midrange, where 1 was expected, leaves the rim's.
    assert of(context, "C3", accuracy_of(MID)) == pytest.approx(of(plain, "C3", accuracy_of(MID)), abs=1e-6)


def test_an_offseason_counts_as_more_games_for_accuracy(paths: Paths) -> None:
    this_season(paths)
    last = Planted(paths, "0022400900", date(2025, 3, 3), season=2024)
    last.shots(LEBRON, MID, 4, 0)
    context = build(paths, C3={"half_life_games": 10, "offseason_games": 9})
    # The league made 5 of 8 from midrange. Last season's game is one game and one offseason back.
    weight = 0.5 ** ((1 + 9) / 10)
    rate = (1 + weight * 4 + ZONE_K * 5 / 8) / (4 + weight * 4 + ZONE_K)
    assert of(context, "C3", accuracy_of(MID)) == pytest.approx(rate, abs=1e-6)


# C1.


def test_with_one_five_a_strength_is_a_share_pulled_toward_its_prior() -> None:
    fives, ended = np.array([[0, 1, 2, 3, 4]]), np.array([[30.0, 10.0, 20.0, 20.0, 20.0]])
    fitted = fit_strengths(fives, ended, np.ones((1, 5)), np.full(5, EVEN), 100.0)
    # The five strengths add up to 1, so each is the plain rate: (30 + 100 x 0.2) / (100 + 100).
    assert fitted.strength == pytest.approx([0.25, 0.15, 0.2, 0.2, 0.2], abs=1e-9)
    assert fitted.counted[0].successes == 30 and fitted.counted[0].opportunities == pytest.approx(100)
    assert fitted.usual_sum == pytest.approx([1.0] * 5)


def test_a_strength_does_not_depend_on_who_a_player_happened_to_play_with() -> None:
    # Eight players of known strengths, and what each five of them would end of 100 chances.
    true = np.array([0.40, 0.25, 0.20, 0.15, 0.15, 0.10, 0.10, 0.05])
    fives = np.array([[0, 1, 2, 3, 4], [3, 4, 5, 6, 7], [0, 1, 5, 6, 7], [2, 3, 4, 5, 6], [1, 2, 3, 6, 7]])
    ended = 100 * true[fives] / true[fives].sum(axis=1, keepdims=True)
    # The last player ends 7 chances of 100 beside the reserves and 5.6 beside the first two.
    assert ended[1, 4] == pytest.approx(9.09, abs=0.01) and ended[2, 4] == pytest.approx(5.56, abs=0.01)
    fitted = fit_strengths(fives, ended, np.ones(fives.shape), np.full(8, EVEN), 1e-9)
    # With next to no prior the fit finds the strengths again, up to the one scale they all share.
    assert fitted.strength / fitted.strength[0] == pytest.approx(true / true[0], abs=1e-6)
    # Every player ended as many chances as the strengths say he would.
    expected = 100 * fitted.strength[fives] / fitted.strength[fives].sum(axis=1, keepdims=True)
    assert np.bincount(fives.ravel(), expected.ravel()) == pytest.approx(
        np.bincount(fives.ravel(), ended.ravel())
    )
    # A plain share would have had the last player at 6 percent or so whoever he played with.
    assert fitted.strength[7] / fitted.strength[0] == pytest.approx(0.125, abs=1e-6)


def test_a_row_counts_for_each_player_by_his_own_weight() -> None:
    fives = np.array([[0, 1, 2, 3, 4], [0, 1, 2, 3, 4]])
    ended = np.array([[40.0, 15.0, 15.0, 15.0, 15.0], [20.0, 20.0, 20.0, 20.0, 20.0]])
    # The first row counts half for the first player and in full for the rest.
    weights = np.array([[0.5, 1, 1, 1, 1], [1.0, 1, 1, 1, 1]])
    fitted = fit_strengths(fives, ended, weights, np.full(5, EVEN), 50.0)
    sums = float(fitted.strength.sum())
    first = (0.5 * 40 + 20 + 50 * EVEN) / (0.5 * 100 / sums + 100 / sums + 50)
    assert fitted.strength[0] == pytest.approx(first, abs=1e-9)
    # The squares of the weights are behind the sample, as a tally's are.
    assert fitted.counted[0].squares == pytest.approx((0.25 * 100 + 100) / sums)


def test_a_rows_age_is_how_many_of_the_players_own_games_came_after() -> None:
    player = np.array([0, 0, 0, 1, 1, 0])
    game = np.array([0, 3, 5, 3, 5, 3])
    # The first player played three games and the second two. Two rows of one game are of one age.
    assert _ages(player, game).tolist() == [2, 1, 0, 1, 0, 1]
    assert _ages(np.array([], dtype=np.int64), np.array([], dtype=np.int64)).tolist() == []


def test_usage_is_fitted_on_the_fives_of_the_leagues_chances(paths: Paths) -> None:
    this_season(paths)
    context = build(paths)
    # The Lakers' five ended 24 chances, 14 of them LeBron's and 10 Austin's, and its strengths add
    # up to 1, so each is a plain rate pulled toward a fifth.
    assert of(context, "C1", "strength") == pytest.approx((14 + K * EVEN) / (24 + K), abs=1e-6)
    assert of(context, "C1", "strength", AUSTIN) == pytest.approx((10 + K * EVEN) / (24 + K), abs=1e-6)
    assert of(context, "C1", "strength", NIKOLA) == pytest.approx((12 + K * EVEN) / (12 + K), abs=1e-6)
    assert sample(context, "C1", "strength") == pytest.approx(24 + K, abs=1e-5)
    assert of(context, "C1", "usual_sum") == pytest.approx(1.0, abs=1e-6)
    # A player with no chance on the floor has a fifth, and no usual sum.
    assert of(context, "C1", "strength", NEW) == pytest.approx(EVEN)
    assert sample(context, "C1", "strength", NEW) == pytest.approx(K)
    assert of(context, "C1", "usual_sum", NEW) is None
    # Denver's turnover with no player is one of 37 chances ended.
    assert context.number("C1", "league_team_share") == pytest.approx(1 / 37, abs=1e-6)
    assert len(context.of("C1")) == 2 * 4 + 1


def test_last_seasons_strength_is_the_prior_of_this_seasons(paths: Paths) -> None:
    this_season(paths)
    last = Planted(paths, "0022400900", date(2025, 3, 3), season=2024)
    last.shots(LEBRON, MID, 0, 6)
    last.shots(AUSTIN, MID, 0, 4)
    context = build(paths)
    before = (6 + PRIOR_K * EVEN) / (10 + PRIOR_K)
    assert of(context, "C1", "strength") == pytest.approx((14 + K * before) / (24 + K), abs=1e-6)
    # Nikola was on the floor last season and ended nothing, so his prior is below a fifth.
    assert of(context, "C1", "strength", NIKOLA) == pytest.approx((12 + K * EVEN) / (12 + K), abs=1e-6)


def test_usage_is_as_of_the_latest_monday(paths: Paths) -> None:
    this_season(paths)
    before = build(paths)
    # A game on Monday the 19th is after the fit's day, though its result is known on Tuesday.
    monday = Planted(paths, "0022500600", date(2026, 1, 19))
    monday.shots(AUSTIN, MID, 0, 9)
    after = build(paths)
    assert of(after, "C1", "strength") == of(before, "C1", "strength")
    # The tallies read it: Austin has 9 more attempts from midrange.
    assert of(after, "C2", share_of(MID), AUSTIN) > of(before, "C2", share_of(MID), AUSTIN)  # type: ignore[operator]
    # The league's mix is the Monday's too.
    assert context_table(after) == context_table(before)


def test_the_player_offense_rates_read_nothing_past_the_cutoff(paths: Paths) -> None:
    this_season(paths)
    late = Planted(paths, "0022500630", date(2026, 1, 22))
    late.shots(LEBRON, MID, 5, 0)
    registry = read_registry(settings())
    found = check(paths, registry, AFTERNOON, [GAME], stage=2)
    assert found.leaks == ()
    assert found.forgot("core.chances") == 5 and found.forgot("core.possessions") == 5
