"""The chance that several bets all win: each leg settled as the pricer settles it, the legs of one game
counted together, and those of different games multiplied."""

import math
from collections.abc import Sequence
from dataclasses import replace
from itertools import combinations
from pathlib import Path

import duckdb
import numpy as np
import pytest

from swish.common import Paths
from swish.pricer import milestones
from swish.pricer.model import Model, side_of
from swish.pricer.settle import ABOVE, Market, american_of
from swish.simulator import files
from swish.simulator.output import Simulations
from swish.ui import parlay, queries
from swish.ui.parlay import LOSS, PUSH, VOID, WIN, Count, GameLegs, Parlay
from swish.ui.queries import ParlaySide
from tests.helpers import repo_paths
from tests.pricer.helpers import AWAY_PLAYERS, HOME_PLAYERS, MARKETS, built, stage_one
from tests.ui.game_day import IN_DOUBT, NEWS_RUN, STAR, TONIGHT, at, game_day, in_two_cases, record, simulated
from tests.ui.test_queries_readonly import reading

OUTCOMES = {
    "moneyline": ("home", "away"), "spread": ("home", "away"), "total": ("over", "under"),
    "player_over_under": ("over", "under"), "player_yes_no": ("yes", "no"),
}  # fmt: skip


def leg(market_key: str, outcome: str, line: float | None = None, player_id: int | None = None) -> ParlaySide:
    market = MARKETS[market_key]
    return ParlaySide(
        TONIGHT, "NYK", "BOS", market_key, market.stat_name, market.settle_rule, player_id,
        None if player_id is None else f"Player {player_id}", outcome, line, None, None, None, False,
    )  # fmt: skip


def kept(home: Path, sims: Simulations) -> Path:
    made = replace(record("made", sims.game_id, at(17)), n_sims=sims.games)
    return files.keep(repo_paths(home), sims, made)


def read(folder: Path, *players: int) -> parlay.SimulatedGames:
    found = parlay.read_games(folder, players)
    assert found is not None
    return found


def alone(games: parlay.SimulatedGames, one: ParlaySide) -> Count | None:
    found = parlay.of_game(games, [one])
    assert found.alone[0] == found.together
    return found.together


def every_side(market: Market, lines: Sequence[float]) -> list[tuple[str, float | None]]:
    has_line = market.settle_rule not in ("moneyline", "player_yes_no")
    outcomes = OUTCOMES[market.settle_rule]
    return [(outcome, line) for outcome in outcomes for line in (lines if has_line else (None,))]


# Held to the pricer.


def test_a_leg_by_itself_is_the_pricers_own_share_to_the_last_digit(home: Path) -> None:
    """Every side of every line the pricer stored for a run, counted again from its files."""
    paths = game_day(home)
    with reading(paths) as db:
        stored = queries.priced_sides(db, NEWS_RUN)
        fair = {
            tuple(row[:4]): row[4]
            for row in db.execute(
                "SELECT market_key, player_id, outcome, line, fair_price_american "
                "FROM output.market_projections WHERE run_id = ?",
                [NEWS_RUN],
            ).fetchall()
        }
    games = read(paths.run_folder(TONIGHT, NEWS_RUN), *{one.player_id for one in stored if one.player_id})
    assert len(stored) == len(fair) > 200
    assert {one.settle_rule for one in stored} >= {"moneyline", "spread", "total", "player_over_under"}
    for one in stored:
        found = alone(games, one)
        assert found is not None
        assert (found.chance, found.push, found.games) == (one.model_prob, one.push_prob, one.n_games)
        price = fair[one.key[1:]]
        never_loses = found.fair_decimal is not None and found.fair_decimal <= 1
        assert price == (
            None if found.fair_decimal is None or never_loses else american_of(found.fair_decimal)
        )


@pytest.mark.parametrize("made", ["loop", "two cases", "baseline"])
def test_every_market_is_settled_as_the_pricer_settles_it(home: Path, made: str) -> None:
    """Every priced market of the seed file, on whole and on half lines, for every player, those who may sit
    and one the baseline has no rate for among them."""
    sims = stage_one(300) if made == "baseline" else in_two_cases() if made == "two cases" else simulated()
    model, players = Model(sims), (*HOME_PLAYERS, *AWAY_PLAYERS)
    games = read(kept(home, sims), *players, 999)
    counted = 0
    for market in MARKETS.values():
        if not market.is_priced:
            continue
        lines = (0.0, 1.0, 2.5, 8.0, 14.5) if market.is_player else (-6.0, -2.5, 0.0, 3.0, 219.0, 230.5)
        for player_id in (*players, 999) if market.is_player else (None,):
            for outcome, line in every_side(market, lines):
                shares = model.shares(market, player_id, outcome, line)
                found = alone(games, leg(market.market_key, outcome, line, player_id))
                assert (found is None) == (shares is None), (market.market_key, player_id)
                if found is None or shares is None:
                    continue
                counted += 1
                assert (found.wins, found.pushes, found.games) == (shares.wins, shares.pushes, shares.games)
                assert found.sampling_error == pytest.approx(
                    math.sqrt(shares.win * (1 - shares.win) / shares.games)
                )
                if shares.fair_decimal is None:
                    assert found.fair_decimal is None
                else:
                    assert found.fair_decimal == pytest.approx(shares.fair_decimal, rel=1e-12)
    assert counted > 1000


def test_the_rules_said_again_are_the_pricers() -> None:
    assert milestones.CATEGORIES == parlay.CATEGORIES and milestones.DOUBLE == parlay.DOUBLE
    for market in MARKETS.values():
        for outcome in OUTCOMES.get(market.settle_rule, ()):
            for line in (None,) if market.settle_rule in ("moneyline", "player_yes_no") else (-4.5, 3.0):
                way, at_line = side_of(market, outcome, line)
                assert parlay.way_and_line(leg(market.market_key, outcome, line)) == (
                    1 if way == ABOVE else -1,
                    at_line,
                )


# The legs of one game.


def test_two_legs_of_one_game_match_a_count_straight_from_the_files(home: Path) -> None:
    folder = kept(home, simulated())
    games = read(folder, STAR, HOME_PLAYERS[1])
    found = parlay.of_game(
        games,
        [leg("h2h", "home"), leg("player_points", "over", 18.5, STAR), leg("totals", "under", 230.5)],
    )
    counted = duckdb.execute(
        """
        SELECT count(*) FILTER (WHERE home.points > away.points AND star.points > 18.5
            AND home.points + away.points < 230.5), count(*)
        FROM read_parquet($teams) AS home
        JOIN read_parquet($teams) AS away ON away.sim = home.sim AND away.team = 1
        JOIN read_parquet($players) AS star ON star.sim = home.sim AND star.player_id = $star
            AND star.seconds > 0
        WHERE home.team = 0
        """,
        {"teams": str(folder / "teams.parquet"), "players": str(folder / "players.parquet"), "star": STAR},
    ).fetchone()
    together = found.together
    assert counted is not None and together is not None and 0 < counted[0] < counted[1] == 400
    assert (together.wins, together.games) == counted
    assert together.chance == counted[0] / 400
    assert together.sampling_error == math.sqrt(together.chance * (1 - together.chance) / 400)
    # No leg can push, so the price is one over the chance.
    assert together.pushes == 0 and together.fair_decimal == pytest.approx(1 / together.chance)
    assert found.apart == math.prod(one.chance for one in found.alone if one is not None)


def test_legs_that_win_together_are_linked_and_independent_ones_match_their_product() -> None:
    random = np.random.default_rng(5)
    games = 10_000
    first, other = random.random(games) < 0.4, random.random(games) < 0.3
    same = first & (random.random(games) < 0.8)

    def whole(*legs: np.ndarray) -> Parlay:
        marks = np.stack([np.where(one, WIN, LOSS) for one in legs], axis=1)
        single = tuple(parlay.count(marks[:, [column]]) for column in range(len(legs)))
        found = parlay.together([GameLegs(single, parlay.count(marks))])
        assert found is not None
        return found

    apart, linked = whole(first, other), whole(first, same)
    assert abs(apart.chance - apart.apart) < 2 * apart.sampling_error and not apart.is_linked
    assert linked.is_linked and linked.lift is not None and linked.lift == pytest.approx(1 / 0.4, rel=0.05)
    # Two sides of one line never win together.
    never = whole(first, ~first)
    assert never.chance == 0 and never.lift == 0 and never.fair_decimal is None and never.is_small
    assert never.is_linked
    # Two long shots that never came in together may still be independent: one game was to be expected.
    rare = whole(np.arange(games) < 100, np.arange(games) >= games - 100)
    assert rare.chance == 0 and rare.apart == pytest.approx(1e-4) and not rare.is_linked


def test_a_leg_on_a_player_who_sits_is_void_and_the_others_are_counted_where_all_stand(home: Path) -> None:
    sims = in_two_cases()
    games = read(kept(home, sims), STAR, IN_DOUBT)
    legs = [leg("player_points", "over", 12.5, IN_DOUBT), leg("player_points", "over", 20.5, STAR)]
    found = parlay.of_game(games, legs)
    points = sims.stat("points")
    place, star = HOME_PLAYERS.index(IN_DOUBT), HOME_PLAYERS.index(STAR)
    plays = sims.stat("seconds")[:, 0, place] > 0
    played = int(plays.sum())
    both = (points[:, 0, place] > 12.5) & (points[:, 0, star] > 20.5)
    assert found.together is not None and 0 < played < sims.games
    assert (found.together.games, found.together.void) == (played, sims.games - played)
    assert found.together.wins == (both & plays).sum()
    # Each by itself is over the games he plays in, as the pricer has it.
    assert [one.games for one in found.alone if one is not None] == [played, sims.games]


def test_players_who_never_play_together_cant_be_counted_together() -> None:
    marks = np.array([[WIN, VOID], [VOID, WIN], [LOSS, VOID], [VOID, LOSS]])
    assert parlay.count(marks) is None and parlay.count(marks[:, [0]]) is not None


# The price.


def test_a_push_takes_its_leg_out_and_the_others_stand() -> None:
    # Of ten games: both win in 2, the first wins as the second pushes in 1, both push in 1, and one loses in
    # the other 6, once with a push beside it.
    marks = np.array(
        [[WIN, WIN]] * 2
        + [[WIN, PUSH]]
        + [[PUSH, PUSH]]
        + [[LOSS, WIN]] * 3
        + [[WIN, LOSS]] * 2
        + [[LOSS, PUSH]]
    )
    found = parlay.count(marks)
    assert found is not None and (found.wins, found.pushes, found.games) == (2, 2, 10)
    first = parlay.count(marks[:, [0]])
    assert first is not None and first.fair_decimal == pytest.approx(9 / 5)
    # One unit on each game comes back whole: twice at the price, once at the first leg's own, once as it was.
    assert found.fair_decimal == pytest.approx((10 - 9 / 5 - 1) / 2)


def test_legs_whose_pushes_pay_the_stake_back_have_no_price() -> None:
    """Two legs that push in each other's wins: each alone is worth 55/46, and is paid in 90 games of 100."""
    marks = np.array([[WIN, PUSH]] * 45 + [[PUSH, WIN]] * 45 + [[WIN, WIN]] + [[LOSS, LOSS]] * 9)
    found = parlay.count(marks)
    assert found is not None and found.wins == 1 and 90 * 55 / 46 > 100
    assert found.fair_decimal is None
    # Two of them multiplied would have come to a price above zero.
    game = GameLegs((parlay.count(marks[:, [0]]), parlay.count(marks[:, [1]])), found)
    whole = parlay.together([game, game])
    assert whole is not None and whole.chance == pytest.approx(0.0001) and whole.fair_decimal is None
    # A third leg that pushes where the two win leaves them, and they have no price to be paid at.
    third = np.array([LOSS] * 90 + [PUSH] + [LOSS] * 9)
    wider = np.vstack([np.column_stack([marks, third]), [[WIN, WIN, WIN]]])
    most = parlay.count(wider)
    assert most is not None and most.wins == 1 and most.fair_decimal is None


def test_the_pushes_may_pay_back_nearly_all_of_the_stake() -> None:
    # Up to there, what is left for a win is a price like any other: 90 games are paid 1.1 and 100 are staked.
    marks = np.array([[WIN, PUSH]] * 45 + [[PUSH, WIN]] * 45 + [[WIN, WIN]] * 5 + [[LOSS, LOSS]] * 5)
    found = parlay.count(marks)
    assert found is not None and found.fair_decimal == pytest.approx((100 - 90 * 55 / 50) / 5)


@pytest.mark.parametrize("legs", [2, 3, 4])
def test_the_price_of_independent_legs_is_the_product_of_theirs_with_pushes_and_all(legs: int) -> None:
    """Every way three endings can fall on each leg, as often as their chances multiplied say."""
    ends = [([WIN] * 4 + [PUSH] + [LOSS] * 5), ([WIN] * 2 + [PUSH] * 2 + [LOSS]), ([WIN] * 3 + [LOSS] * 2),
            ([WIN, PUSH, LOSS, LOSS])][:legs]  # fmt: skip
    marks = np.stack([one.ravel() for one in np.meshgrid(*ends, indexing="ij")], axis=1)
    found = parlay.count(marks)
    single = [parlay.count(marks[:, [column]]) for column in range(legs)]
    prices = [one.fair_decimal for one in single if one is not None and one.fair_decimal is not None]
    assert found is not None and len(prices) == legs
    assert found.fair_decimal == pytest.approx(math.prod(prices))
    # In any order of the legs, and nothing but the legs named counts.
    for pair in combinations(range(legs), 2):
        two, turned = parlay.count(marks[:, list(pair)]), parlay.count(marks[:, list(pair)[::-1]])
        assert two is not None and turned is not None
        assert two.fair_decimal == pytest.approx(turned.fair_decimal)


# Different games.


def of(wins: int, games: int = 10_000) -> GameLegs:
    counted = parlay.count(np.repeat([WIN, LOSS], [wins, games - wins])[:, None])
    return GameLegs((counted,), counted)


def test_games_are_multiplied_and_so_are_their_prices() -> None:
    whole = parlay.together([of(4_000), of(2_500), of(5_000)])
    assert whole is not None and whole.chance == pytest.approx(0.05) and whole.apart == whole.chance
    assert whole.fair_decimal == pytest.approx(20) and whole.lift == 1 and not whole.is_linked
    # The sampling error is that of a product of three counts, each erring by itself.
    random = np.random.default_rng(11)
    drawn = np.prod([random.binomial(10_000, one, 200_000) / 10_000 for one in (0.4, 0.25, 0.5)], axis=0)
    assert whole.sampling_error == pytest.approx(float(drawn.std()), rel=0.02)
    single = parlay.together([of(4_000)])
    assert single is not None and single.sampling_error == pytest.approx(math.sqrt(0.4 * 0.6 / 10_000))


@pytest.mark.parametrize(("wins", "small"), [(0, True), (29, True), (30, False)])
def test_a_combination_that_wins_in_fewer_than_thirty_games_is_small(wins: int, small: bool) -> None:
    whole = parlay.together([of(5_000), of(wins)])
    assert whole is not None and whole.is_small is small


# Files that are gone.


def test_a_run_whose_files_are_gone_has_its_single_legs_as_stored_and_no_more(home: Path) -> None:
    paths: Paths = game_day(home)
    with reading(paths) as db:
        sides = [one for one in queries.priced_sides(db, NEWS_RUN) if one.player_id == STAR]
    games = read(paths.run_folder(TONIGHT, NEWS_RUN), STAR)
    for one in sides:
        assert parlay.of_game(None, [one]).together == alone(games, one)
    two = parlay.of_game(None, sides[:2])
    assert two.is_dropped and None not in two.alone and two.together is None
    assert parlay.together([of(5_000), two]) is None
    # Two halves of seven games each round up to four, and nothing is lost in fewer than no games.
    halves = parlay.of_game(None, [replace(sides[0], model_prob=0.5, push_prob=0.5, n_games=7)]).together
    assert halves is not None and (halves.wins, halves.pushes, halves.fair_decimal) == (4, 4, 1.0)
    # A leg at a line the pricer didn't store has nothing to stand on.
    off = replace(sides[0], model_prob=None, push_prob=None, n_games=None)
    assert parlay.of_game(None, [off]).together is None
    assert parlay.read_games(None) is None and parlay.read_games(home / "gone") is None


def test_a_leg_there_is_nothing_to_settle_on_is_none(home: Path) -> None:
    lines = {name: np.ones((3, 2, len(HOME_PLAYERS)), dtype=np.int64) for name in ("seconds", "points")}
    games = read(kept(home, built(lines, np.array([[100, 99], [90, 95], [110, 100]]))), STAR)
    assert parlay.settled(games, leg("player_points", "over", None, STAR)) is None
    assert parlay.settled(games, leg("player_points", "above", 1.5, STAR)) is None
    assert parlay.settled(games, leg("player_points", "over", 1.5, 999)) is None
    assert parlay.together([]) is None
    ends = parlay.settled(games, leg("spreads", "home", -1.0))
    assert ends is not None and ends.tolist() == [PUSH, LOSS, WIN]
