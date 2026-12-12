"""How much more often a foul is called under tonight's crew."""

import pytest

from swish.features import Context, Value
from swish.features.context import make_value
from swish.models.referees import crew, more_other_fouls, more_shooting_fouls
from tests.features.helpers import context_of, eastern
from tests.models.test_baseline import GAME


def context(*held: Value, weight: float = 0.5) -> Context:
    return context_of(
        GAME, eastern(GAME.game_date, 17), (make_value("G5", "weight", number=weight), *held), stage=2
    )


def test_the_crew_adds_its_value_times_the_weight_whichever_team_defends() -> None:
    given = crew(
        context(
            make_value("G5", "crew_shooting_fouls", number=0.2),
            make_value("G5", "crew_other_fouls", number=-0.1),
        )
    )
    assert given is not None
    assert more_shooting_fouls(given) == pytest.approx(0.1)
    assert more_other_fouls(given) == pytest.approx(-0.05)
    # No crew moves the log odds out of all measure.
    wild = crew(context(make_value("G5", "crew_shooting_fouls", number=-9.0), weight=1.0))
    assert wild is not None and more_shooting_fouls(wild) == -0.5


def test_a_context_without_a_crew_or_with_one_kind_of_foul_alone() -> None:
    assert crew(context_of(GAME, eastern(GAME.game_date, 17), (), stage=2)) is None
    # A game whose crew wasn't known has only the weight.
    assert crew(context(make_value("G5", "crew_shooting_fouls"), make_value("G5", "officials"))) is None
    # With a value for one kind alone, the other adds nothing.
    given = crew(context(make_value("G5", "crew_shooting_fouls", number=0.2), weight=1.0))
    assert given is not None
    assert more_shooting_fouls(given) == pytest.approx(0.2)
    assert more_other_fouls(given) == 0.0
