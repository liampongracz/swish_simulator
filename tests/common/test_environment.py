"""SWISH_ENV chooses the environment, and unset means dev."""

import pytest

from swish.common import Environment, StartupError
from swish.common.environment import current_environment


def test_unset_means_dev() -> None:
    assert current_environment({}) is Environment.DEV
    assert current_environment({"SWISH_ENV": ""}) is Environment.DEV


@pytest.mark.parametrize("name", ["live", "dev", "test"])
def test_each_environment_is_chosen_by_name(name: str) -> None:
    assert current_environment({"SWISH_ENV": name}).value == name


@pytest.mark.parametrize("name", ["prod", "LIVE", "live "])
def test_any_other_value_stops_the_program(name: str) -> None:
    with pytest.raises(StartupError, match="must be live, dev or test"):
        current_environment({"SWISH_ENV": name})
