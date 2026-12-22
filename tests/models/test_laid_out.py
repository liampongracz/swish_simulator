"""The draws for many chances at once give what each draw gives for one chance."""

import numpy as np
import pytest

from swish.features.offense import VALUES, ZONES
from swish.features.shares import BLOCK_ZONES
from swish.models import against, draws, laid_out, shares
from swish.models.against import Defender, Defense
from swish.models.draws import Offense, PlayerRates, value_of
from swish.models.shares import DEFENSIVE, OFFENSIVE, PlayerShares, Shares
from tests.features.helpers import context_of, eastern
from tests.models.test_against import EFFECTS, defender
from tests.models.test_against import context as held_with
from tests.models.test_baseline import GAME
from tests.models.test_shares import LEAGUE as SHARES

# Twelve players with numbers of their own, and one the models say nothing of, who has the league's.
PLAYERS = tuple(range(1, 13))
UNSEEN = 99
ORDER = (*PLAYERS, UNSEEN)
CHANCES = 400


def shares_of(made_up: np.random.Generator, width: int) -> tuple[float, ...]:
    drawn = made_up.random(width) + 0.05
    return tuple(float(share) for share in drawn / drawn.sum())


def numbers(made_up: np.random.Generator, width: int, low: float, high: float) -> tuple[float, ...]:
    return tuple(float(number) for number in made_up.uniform(low, high, width))


def a_player(made_up: np.random.Generator) -> PlayerRates:
    return PlayerRates(
        strength=float(made_up.uniform(0.05, 0.4)),
        live=float(made_up.uniform(0.02, 0.12)),
        dead=float(made_up.uniform(0.02, 0.1)),
        mix=shares_of(made_up, len(ZONES)),
        mix_in_transition=shares_of(made_up, len(ZONES)),
        accuracy=numbers(made_up, len(ZONES), 0.25, 0.75),
        fouls=numbers(made_up, len(VALUES), 0.01, 0.3),
        and_ones=numbers(made_up, len(VALUES), 0.1, 0.5),
        free_throws=float(made_up.uniform(0.5, 0.95)),
    )


def a_share(made_up: np.random.Generator, most_blocks: float = 0.05) -> PlayerShares:
    return PlayerShares(
        assisted=numbers(made_up, len(ZONES), 0.2, 0.95),
        assists=float(made_up.uniform(0.0, 0.3)),
        offensive=float(made_up.uniform(0.01, 0.15)),
        defensive=float(made_up.uniform(0.05, 0.35)),
        blocks=numbers(made_up, len(BLOCK_ZONES), 0.0, most_blocks),
    )


def a_defender(made_up: np.random.Generator) -> Defender:
    return Defender(
        steals=float(made_up.uniform(0.004, 0.04)),
        fouls=float(made_up.uniform(0.005, 0.06)),
        rim_deterrence=float(made_up.normal(0, 0.1)),
        rim_accuracy=float(made_up.normal(0, 0.1)),
        three_deterrence=float(made_up.normal(0, 0.1)),
    )


def made_up_models(seed: int = 7) -> tuple[Offense, Shares, Defense]:
    made_up = np.random.default_rng(seed)
    rates = Offense(
        {player_id: a_player(made_up) for player_id in PLAYERS}, a_player(made_up), 0.012, rim_ratio=2.4
    )
    given = Shares({player_id: a_share(made_up) for player_id in PLAYERS}, a_share(made_up), 0.08, 0.03)
    defended = Defense(
        {player_id: a_defender(made_up) for player_id in PLAYERS},
        Defender(0.016, 0.02),
        steal_weight=0.8,
        foul_weight=0.6,
        rim_weight=0.9,
        rim_make_weight=0.7,
        three_weight=0.5,
        rim_rest=0.4,
        rim_make_rest=0.6,
    )
    return rates, given, defended


def some_chances(seed: int = 11, among: int = len(ORDER)) -> tuple[np.ndarray, ...]:
    """For each chance, five places on offense, five on defense, a zone, and whether it runs. The
    shooter is the first of the offense's five."""
    made_up = np.random.default_rng(seed)
    floor = np.array([made_up.permutation(among)[:10] for _ in range(CHANCES)])
    return (
        floor[:, :5],
        floor[:, 5:],
        made_up.integers(0, len(ZONES), CHANCES),
        made_up.random(CHANCES) < 0.3,
    )


def ids(places: np.ndarray) -> list[int]:
    return [ORDER[place] for place in places]


def held_to_the_one_chance_draws(rates: Offense, given: Shares, defended: Defense) -> None:
    """Every draw of the laid-out module, row by row, against its namesake for the same players."""
    laid = laid_out.of(rates, given, defended, ORDER)
    offense, defense, zone, running = some_chances()
    shooter, teammates = offense[:, 0], offense[:, 1:]
    drawn = {
        "who ends": laid_out.who_ends(laid, offense),
        "turnover": laid_out.turnover(laid, shooter, defense),
        "stealer": laid_out.stealer(laid, defense),
        "fouler": laid_out.fouler(laid, defense),
        "zones": laid_out.zones(laid, shooter, defense, running),
        "tries": laid_out.tries(laid, shooter, defense, running),
        "fouled": laid_out.fouled(laid, shooter, defense),
        "makes": laid_out.makes(laid, shooter, defense),
        "assist": laid_out.assist(laid, shooter, teammates, zone),
        "block": laid_out.block(laid, defense, zone),
        "rebound": laid_out.rebound(laid, offense, defense),
    }
    for row in range(CHANCES):
        five, against_five = ids(offense[row]), ids(defense[row])
        with_ball, name, runs = five[0], ZONES[zone[row]], bool(running[row])
        ends = draws.who_ends(rates, five)
        assists = shares.assist(given, with_ball, five[1:], name)
        blocks = shares.block(given, against_five, name)
        boards = shares.rebound(given, five, against_five)
        expected = {
            "who ends": [*(ends[player_id] for player_id in five), ends[None]],
            "turnover": against.turnover(rates, defended, with_ball, against_five),
            "stealer": list(against.stealer(defended, against_five).values()),
            "fouler": list(against.fouler(defended, against_five).values()),
            "zones": against.zones(rates, defended, with_ball, against_five, in_transition=runs),
            "tries": against.tries(rates, defended, with_ball, against_five, in_transition=runs),
            "fouled": [against.fouled(rates, defended, with_ball, each, against_five) for each in ZONES],
            "makes": [against.makes(rates, defended, with_ball, each, against_five) for each in ZONES],
            "assist": [*(assists[player_id] for player_id in five[1:]), assists[None]],
            "block": [*(blocks[player_id] for player_id in against_five), blocks[None]],
            "rebound": [
                *(boards[OFFENSIVE, player_id] for player_id in five),
                *(boards[DEFENSIVE, player_id] for player_id in against_five),
                boards[OFFENSIVE, None],
                boards[DEFENSIVE, None],
            ],
        }
        for draw, chances in expected.items():
            assert drawn[draw][row] == pytest.approx(list(chances), rel=1e-12, abs=1e-15), (draw, row)
    # What the loop reads straight from the layout is the one-chance draw's too.
    for place, player_id in enumerate(ORDER):
        assert laid.free_throws[place] == draws.free_throw(rates, player_id)
        for at, name in enumerate(ZONES):
            assert laid.through[place, at] == draws.makes_through(rates, player_id, value_of(name))
            assert laid.accuracy[place, at] == draws.makes(rates, player_id, name)
            assert laid.fouled[place, at] == draws.fouled(rates, player_id, name)


def test_every_draw_for_many_chances_is_the_draw_for_one() -> None:
    rates, given, defended = made_up_models()
    held_to_the_one_chance_draws(rates, given, defended)
    laid = laid_out.of(rates, given, defended, ORDER)
    offense, defense, zone, running = some_chances()
    # The options of each draw are the whole of it.
    for whole in (
        laid_out.who_ends(laid, offense),
        laid_out.stealer(laid, defense),
        laid_out.fouler(laid, defense),
        laid_out.zones(laid, offense[:, 0], defense, running),
        laid_out.tries(laid, offense[:, 0], defense, running),
        laid_out.assist(laid, offense[:, 0], offense[:, 1:], zone),
        laid_out.block(laid, defense, zone),
        laid_out.rebound(laid, offense, defense),
    ):
        assert whole.shape[0] == CHANCES
        assert whole.sum(axis=1) == pytest.approx(np.ones(CHANCES))
    # A player the models say nothing of is laid out with the league's numbers.
    unseen = ORDER.index(UNSEEN)
    assert laid.player_ids == ORDER
    assert laid.strength[unseen] == rates.league.strength
    assert tuple(laid.mix[unseen, 1]) == rates.league.mix_in_transition
    assert laid.steals[unseen] == defended.league.steals == laid.league_steals


def test_the_edges_of_each_rule_are_the_one_chance_draws_too() -> None:
    rates, given, defended = made_up_models(seed=3)
    made_up = np.random.default_rng(5)
    players = dict(rates.players)
    # One who never shoots a three, one who only does, one with nothing at the rim, one who never
    # has the ball stolen, and one with no mix at all.
    players[1] = PlayerRates(**{**vars(players[1]), "mix": (0.5, 0.3, 0.2, 0.0, 0.0)})
    players[2] = PlayerRates(**{**vars(players[2]), "mix": (0.0, 0.0, 0.0, 0.4, 0.6)})
    players[3] = PlayerRates(**{**vars(players[3]), "mix_in_transition": (0.0, 0.5, 0.2, 0.1, 0.2)})
    players[4] = PlayerRates(**{**vars(players[4]), "live": 0.0})
    players[5] = PlayerRates(**{**vars(players[5]), "mix": (0.0,) * len(ZONES)})
    rates = Offense(players, rates.league, rates.team_share, rates.rim_ratio)
    # Defenders who never steal or foul, so that a five of them moves nothing and credits evenly,
    # and five who block more of the misses between them than any five is taken to.
    quiet = {player_id: Defender(0.0, 0.0, 0.2, -0.3, 0.1) for player_id in PLAYERS[:6]}
    defended = Defense({**defended.players, **quiet}, defended.league, 0.8, 0.6, 0.9, 0.7, 0.5)
    credit = dict(given.players)
    for player_id in PLAYERS[6:]:
        credit[player_id] = a_share(made_up, most_blocks=0.6)
    for player_id in PLAYERS[:4]:
        credit[player_id] = PlayerShares(**{**vars(credit[player_id]), "assists": 0.0})
    given = Shares(credit, given.league, given.team_offensive, given.team_defensive)
    held_to_the_one_chance_draws(rates, given, defended)
    laid = laid_out.of(rates, given, defended, ORDER)
    # The edges are met: a five that never steals, and misses blocked up to the most allowed.
    _, defense, zone, _ = some_chances()
    assert (laid.steals[defense].sum(axis=1) == 0).any()
    assert np.isclose(laid_out.block(laid, defense, zone)[:, -1], 0.05).any()


def test_without_a_defenders_rate_every_chance_is_the_players_own() -> None:
    rates, given, _ = made_up_models()
    laid = laid_out.of(rates, given, None, ORDER)
    offense, defense, _, running = some_chances()
    shooter = offense[:, 0]
    turned = laid_out.turnover(laid, shooter, defense)
    mix = laid_out.zones(laid, shooter, defense, running)
    tried = laid_out.tries(laid, shooter, defense, running)
    fouls = laid_out.fouled(laid, shooter, defense)
    made = laid_out.makes(laid, shooter, defense)
    for row in range(CHANCES):
        player_id, runs = ORDER[shooter[row]], bool(running[row])
        assert tuple(turned[row]) == pytest.approx(draws.turnover(rates, player_id))
        assert tuple(mix[row]) == pytest.approx(draws.zones(rates, player_id, in_transition=runs))
        assert tuple(tried[row]) == pytest.approx(draws.tries(rates, player_id, in_transition=runs))
        assert list(fouls[row]) == pytest.approx([draws.fouled(rates, player_id, zone) for zone in ZONES])
        assert list(made[row]) == pytest.approx([draws.makes(rates, player_id, zone) for zone in ZONES])
    assert laid_out.stealer(laid, defense) == pytest.approx(np.full((CHANCES, 5), 0.2))


def test_the_team_can_have_a_share_of_its_own_in_each_chance() -> None:
    laid = laid_out.of(*made_up_models(), ORDER)
    five, _, _, _ = some_chances()
    usual = laid_out.who_ends(laid, five)
    same = laid_out.who_ends(laid, five, team_share=np.full(CHANCES, laid.team_share))
    assert same == pytest.approx(usual)
    shares = np.linspace(0.0, 0.5, CHANCES)
    moved = laid_out.who_ends(laid, five, team_share=shares)
    assert moved.sum(axis=1) == pytest.approx(np.ones(CHANCES)) and np.array_equal(moved[:, -1], shares)
    # What is left is the players', who keep their shares of each other.
    assert moved[:, :-1] / (1 - shares)[:, None] == pytest.approx(usual[:, :-1] / (1 - laid.team_share))


def test_a_mix_is_moved_by_its_threes_and_by_its_twos_at_the_rim() -> None:
    mixes = np.array([[0.3, 0.1, 0.2, 0.1, 0.3], [0.0, 0.0, 0.0, 0.4, 0.6], [0.5, 0.2, 0.3, 0.0, 0.0]])
    none, some = np.zeros(3), np.full(3, 0.7)
    three = [place for place, zone in enumerate(ZONES) if value_of(zone) == 3]
    rim = ZONES.index("restricted_area")

    def odds(share: np.ndarray) -> np.ndarray:
        found: np.ndarray = share / (1 - share)
        return found

    assert laid_out.moved_zones(mixes, none, none) == pytest.approx(mixes)
    threes, rims = laid_out.moved_zones(mixes, some, none), laid_out.moved_zones(mixes, none, some)
    for moved in (threes, rims):
        assert moved.sum(axis=1) == pytest.approx(np.ones(3)) and (moved[mixes == 0] == 0).all()
    # More of one are threes, and both kinds of shot keep their shares within the kind.
    was, now = mixes[0, three].sum(), threes[0, three].sum()
    assert odds(now) == pytest.approx(odds(was) * np.exp(0.7))
    assert threes[0, three] / now == pytest.approx(mixes[0, three] / was)
    assert np.delete(threes[0], three) / (1 - now) == pytest.approx(np.delete(mixes[0], three) / (1 - was))
    # And more twos at the rim leave the threes as they were.
    assert rims[0, three] == pytest.approx(mixes[0, three])
    assert odds(rims[0, rim] / (1 - was)) == pytest.approx(odds(mixes[0, rim] / (1 - was)) * np.exp(0.7))
    # A shooter of nothing but threes, or of nothing but twos, stays one.
    assert threes[1] == pytest.approx(mixes[1]) and threes[2] == pytest.approx(mixes[2])


def test_a_context_is_laid_out_as_its_three_models_are() -> None:
    held = held_with(
        *SHARES,
        *EFFECTS,
        defender(6, "D4", "steal_rate", 0.032),
        defender(7, "D7", "shooting_foul_rate", 0.06),
        defender(6, "D1", "rim_deterrence", -0.3),
        defender(8, "D5", "three_point_deterrence", 0.4),
    )
    rates, given, defended = draws.offense(held), shares.shares(held), against.defense(held)
    assert rates is not None and given is not None and defended is not None
    laid = laid_out.lay_out(held, (1, 6, 7, 8, 9, 10))
    assert laid is not None
    direct = laid_out.of(rates, given, defended, (1, 6, 7, 8, 9, 10))
    for name, number in vars(laid).items():
        assert np.array_equal(number, vars(direct)[name]), name
    assert (laid.steals[1], laid.league_steals, laid.three_deterrence[3]) == (0.032, 0.016, 0.4)
    assert (laid.rim_weight, laid.three_weight) == (1.0, 0.5)
    defenders = np.array([[1, 2, 3, 4, 5]])
    mix = laid_out.zones(laid, np.array([0]), defenders, np.array([False]))
    assert tuple(mix[0]) == pytest.approx(against.zones(rates, defended, 1, [6, 7, 8, 9, 10]))
    # A stage 1 context has no rate for the offense: there is nothing to lay out.
    assert laid_out.lay_out(context_of(GAME, eastern(GAME.game_date, 17), ()), (1, 2)) is None
    # And one with the offense's rates but no share has nobody to credit.
    assert laid_out.lay_out(held_with(), (1, 2)) is None
