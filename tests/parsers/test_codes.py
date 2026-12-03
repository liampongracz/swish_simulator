"""The codes the parsers write are the ones the seed file lists."""

import csv

from swish.parsers import game_load
from swish.parsers.sources import box_scores, events
from tests.helpers import REPO_ROOT


def seeded(code_type: str) -> list[str]:
    with (REPO_ROOT / "database" / "seeds" / "ref.codes.csv").open(newline="") as file:
        return [row["code"] for row in csv.DictReader(file) if row["code_type"] == code_type]


def test_every_action_type_foul_type_and_shot_zone_is_in_the_seed_file() -> None:
    assert seeded("action_type") == list(events.ACTION_TYPES)
    assert seeded("foul_type") == list(events.FOUL_TYPES)
    assert seeded("shot_zone") == list(events.SHOT_ZONES)


def test_every_step_a_game_can_be_held_at_is_in_the_seed_file() -> None:
    assert seeded("load_step") == [
        game_load.BOX_SCORES_STEP,
        game_load.ROTATION_STEP,
        game_load.EVENTS_STEP,
        game_load.ON_FLOOR_STEP,
    ]


def test_every_player_status_and_statistic_group_is_in_the_seed_file() -> None:
    assert set(seeded("player_status")) == {
        box_scores.PLAYED,
        box_scores.DID_NOT_PLAY,
        box_scores.INACTIVE,
        box_scores.NOT_WITH_TEAM,
    }
    assert seeded("load_status")[:2] == ["none", game_load.BOX_ONLY]
