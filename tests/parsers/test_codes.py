"""The codes the parsers write are the ones the seed file lists."""

import csv

from swish.parsers import game_load, names, possessions, reasons
from swish.parsers.builders import snapshot_labels
from swish.parsers.sources import box_scores, events, injury_reports, lineups, odds, referees
from tests.helpers import REPO_ROOT


def seeded(code_type: str) -> list[str]:
    with (REPO_ROOT / "database" / "seeds" / "ref.codes.csv").open(newline="") as file:
        return [row["code"] for row in csv.DictReader(file) if row["code_type"] == code_type]


def test_every_action_type_foul_type_and_shot_zone_is_in_the_seed_file() -> None:
    assert seeded("action_type") == list(events.ACTION_TYPES)
    assert seeded("foul_type") == list(events.FOUL_TYPES)
    assert seeded("shot_zone") == list(events.SHOT_ZONES)


def test_every_step_a_game_can_be_held_at_is_in_the_seed_file() -> None:
    assert seeded("load_step") == list(game_load.STEPS)


def test_every_way_a_possession_starts_and_ends_is_in_the_seed_file() -> None:
    assert seeded("possession_start") == list(possessions.START_TYPES)
    assert seeded("possession_end") == list(possessions.END_TYPES)
    assert seeded("turnover_type") == list(possessions.TURNOVER_TYPES)
    assert seeded("rebound_type") == list(possessions.REBOUND_TYPES)


def test_every_player_status_and_statistic_group_is_in_the_seed_file() -> None:
    assert set(seeded("player_status")) == {
        box_scores.PLAYED,
        box_scores.DID_NOT_PLAY,
        box_scores.INACTIVE,
        box_scores.NOT_WITH_TEAM,
    }
    assert seeded("load_status") == ["none", game_load.BOX_ONLY, game_load.FULL]


def test_every_injury_status_and_reason_category_is_in_the_seed_file() -> None:
    assert seeded("injury_status") == [*injury_reports.STATUSES.values(), injury_reports.NOT_SUBMITTED]
    assert seeded("reason_category") == list(reasons.CATEGORIES)


def test_every_role_an_official_can_have_is_in_the_seed_file() -> None:
    assert seeded("referee_role") == list(referees.ROLES.values())


def test_every_type_of_lineup_is_in_the_seed_file() -> None:
    assert seeded("lineup_type") == list(lineups.LINEUP_TYPES)


def test_every_market_set_snapshot_label_and_outcome_is_in_the_seed_file() -> None:
    assert seeded("market_set") == list(odds.MARKET_SETS)
    assert seeded("snapshot_label") == list(snapshot_labels.LABELS)
    assert seeded("odds_outcome") == list(odds.OUTCOMES)


def test_every_way_a_name_is_matched_to_a_player_is_in_the_seed_file() -> None:
    assert seeded("match_method") == list(names.MATCH_METHODS)
