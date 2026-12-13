"""How much more often the attempts against a defense are threes, and its opponents' twos at the
rim, than the shooter and the five defenders give, from the team's own scheme."""

import numpy as np
import pytest

from swish.features import Context, Value
from swish.features.context import make_value
from swish.features.offense import RIM, ZONES
from swish.models import against, laid_out
from swish.models.draws import value_of
from swish.models.errors import ModelError
from swish.models.shot_profile import more_at_rim, more_threes, of_the_league, shot_profile
from tests.features.helpers import CELTICS, LAKERS, NUGGETS, context_of, eastern
from tests.models.test_baseline import GAME
from tests.models.test_laid_out import ORDER, made_up_models, some_chances
from tests.models.test_team_fouls import log_odds

THREE_ZONES = [at for at, zone in enumerate(ZONES) if value_of(zone) == 3]
AT_RIM = ZONES.index(RIM)


def team(team_id: int, name: str, number: float) -> Value:
    return make_value("E4", name, team_id, None, number)


def context(*held: Value, weight: float = 0.5) -> Context:
    return context_of(
        GAME, eastern(GAME.game_date, 17), (make_value("E4", "weight", number=weight), *held), stage=2
    )


LEAGUE = (
    make_value("E4", "league_threes_beyond", number=0.01),
    make_value("E4", "league_rim_beyond", number=-0.02),
)


def threes_and_rim(mix: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """The share of attempts that are threes and the share of twos at the rim, for each row."""
    threes = mix[:, THREE_ZONES].sum(axis=1)
    return threes, mix[:, AT_RIM] / (1 - threes)


def test_a_defense_adds_its_own_effect_against_the_leagues_times_the_weight() -> None:
    given = shot_profile(
        context(
            *LEAGUE,
            team(LAKERS, "threes_beyond", 0.21),
            team(LAKERS, "rim_beyond", -0.12),
            team(NUGGETS, "rim_beyond", 0.18),
        )
    )
    assert given is not None
    assert more_threes(given, LAKERS) == pytest.approx(0.5 * 0.2)
    assert more_at_rim(given, LAKERS) == pytest.approx(0.5 * -0.1)
    assert more_at_rim(given, NUGGETS) == pytest.approx(0.5 * 0.2)
    # A team the context says nothing of adds nothing, and nor does any with every team at the league's.
    assert more_threes(given, NUGGETS) == 0.0 and more_at_rim(given, CELTICS) == 0.0
    assert more_threes(of_the_league(given), LAKERS) == 0.0
    # No team moves the log odds out of all measure.
    wild = shot_profile(context(*LEAGUE, team(LAKERS, "threes_beyond", -9.0), weight=1.0))
    assert wild is not None and more_threes(wild, LAKERS) == -1.0


def test_a_context_without_the_feature_or_with_one_kind_of_attempt_alone() -> None:
    assert shot_profile(context_of(GAME, eastern(GAME.game_date, 17), (), stage=2)) is None
    # Before the league has taken a shot only the weight is given.
    assert shot_profile(context(make_value("E4", "league_threes_beyond"))) is None
    # With the league's number for one alone, the other adds nothing.
    given = shot_profile(context(LEAGUE[0], team(LAKERS, "threes_beyond", 0.21), weight=1.0))
    assert given is not None
    assert more_threes(given, LAKERS) == pytest.approx(0.2)
    assert more_at_rim(given, LAKERS) == 0.0


def test_the_threes_and_the_twos_at_the_rim_are_moved_in_log_odds() -> None:
    rates, given, defended = made_up_models()
    laid = laid_out.of(rates, given, defended, ORDER)
    offense, defense, _, running = some_chances()
    shooter = offense[:, 0]
    alone = laid_out.zones(laid, shooter, defense, running)
    more = np.column_stack([np.linspace(-0.3, 0.3, len(shooter)), np.linspace(0.4, -0.4, len(shooter))])
    moved = laid_out.zones(laid, shooter, defense, running, None, more)
    assert moved.sum(axis=1) == pytest.approx(np.ones(len(shooter)))
    threes, rim = threes_and_rim(moved)
    threes_alone, rim_alone = threes_and_rim(alone)
    # In transition too: the team's scheme moves every attempt.
    assert log_odds(threes) == pytest.approx(log_odds(threes_alone) + more[:, 0])
    assert log_odds(rim) == pytest.approx(log_odds(rim_alone) + more[:, 1])
    # Within the threes, and within the twos away from the rim, the shooter's own mix is kept.
    assert moved[:, THREE_ZONES[0]] / threes == pytest.approx(alone[:, THREE_ZONES[0]] / threes_alone)
    # One pair moves every attempt alike, and nothing moves none.
    one = laid_out.zones(laid, shooter, defense, running, None, (0.2, -0.1))
    assert log_odds(threes_and_rim(one)[0]) == pytest.approx(log_odds(threes_alone) + 0.2)
    assert laid_out.zones(laid, shooter, defense, running, None, (0.0, 0.0)) == pytest.approx(alone)
    with pytest.raises(ModelError, match="shot profile of shape"):
        laid_out.zones(laid, shooter, defense, running, None, np.zeros((3, 2)))
    # The tries are still the whole of them, and move with it.
    tries = laid_out.tries(laid, shooter, defense, running, None, None, more)
    assert tries.sum(axis=1) == pytest.approx(np.ones(len(shooter)))
    assert not np.allclose(tries, laid_out.tries(laid, shooter, defense, running))
    # The draw for one attempt says the same.
    for row in (0, len(shooter) - 1):
        player_id = ORDER[shooter[row]]
        defenders = [ORDER[place] for place in defense[row]]
        mix = against.zones(
            rates,
            defended,
            player_id,
            defenders,
            in_transition=bool(running[row]),
            more_threes=float(more[row, 0]),
            more_at_rim=float(more[row, 1]),
        )
        assert mix == pytest.approx(tuple(moved[row]))
        assert against.zones(rates, defended, player_id, defenders, in_transition=bool(running[row])) == (
            pytest.approx(tuple(alone[row]))
        )
        tried = against.tries(
            rates,
            defended,
            player_id,
            defenders,
            in_transition=bool(running[row]),
            more_threes=float(more[row, 0]),
            more_at_rim=float(more[row, 1]),
        )
        assert tried == pytest.approx(tuple(tries[row]))
