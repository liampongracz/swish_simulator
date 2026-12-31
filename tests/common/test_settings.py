"""The loader reads every settings file and stops on anything it doesn't know."""

import re
from pathlib import Path

import pytest
from pydantic import Field, model_validator

from swish.common import Environment, Settings, SettingsError, SettingsModel
from swish.common.settings import EXAMPLE_FILE, load_settings
from tests.helpers import FAKE_KEY, REPO_ROOT, copy_component_settings, make_paths

A_KEY = FAKE_KEY


@pytest.fixture(autouse=True)
def _a_checkout_with_settings(home: Path) -> None:
    """The stand-in checkout starts with the repository's own settings files."""
    copy_component_settings(make_paths(home, Environment.DEV))


def write_local(home: Path, text: str) -> None:
    file = make_paths(home, Environment.DEV).settings_file
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text)


def problems(home: Path, model: type[Settings] = Settings) -> list[str]:
    with pytest.raises(SettingsError) as caught:
        load_settings(make_paths(home, Environment.DEV), model)
    return caught.value.problems


# The outside file, settings/config.toml.


def test_no_outside_file_means_nothing_is_set(home: Path) -> None:
    settings = load_settings(make_paths(home, Environment.DEV))
    assert settings.local.odds_api.key is None
    assert "odds_api.key" in settings.local.unset()


def test_a_valid_file_loads_and_keeps_its_keys_hidden(home: Path) -> None:
    write_local(home, f'[odds_api]\nkey = "{A_KEY}"\n\n[backup]\ntarget = "/Volumes/Backup/NBA_SIM"\n')
    settings = load_settings(make_paths(home, Environment.DEV))
    assert settings.local.odds_api.key is not None
    assert settings.local.odds_api.key.get_secret_value() == A_KEY
    assert A_KEY not in repr(settings)
    assert settings.local.backup.target == Path("/Volumes/Backup/NBA_SIM")
    assert "odds_api.key" not in settings.local.unset()


def test_the_users_books_are_unset_until_they_are_given_and_none_can_be_asked_for(home: Path) -> None:
    local = load_settings(make_paths(home, Environment.DEV)).local
    assert local.ui.my_books is None and "ui.my_books" in local.unset()
    write_local(home, '[ui]\nmy_books = ["draftkings", "betmgm"]\n')
    local = load_settings(make_paths(home, Environment.DEV)).local
    assert local.ui.my_books == ["draftkings", "betmgm"] and "ui.my_books" not in local.unset()
    # An empty list is a choice too, of every book.
    write_local(home, "[ui]\nmy_books = []\n")
    local = load_settings(make_paths(home, Environment.DEV)).local
    assert local.ui.my_books == [] and "ui.my_books" not in local.unset()


def test_an_unknown_setting_stops_the_program(home: Path) -> None:
    write_local(home, f'[odds_api]\nkee = "{A_KEY}"\n')
    [problem] = problems(home)
    assert "unknown setting odds_api.kee" in problem
    assert "config.toml" in problem


def test_an_unknown_table_stops_the_program(home: Path) -> None:
    write_local(home, '[oddsapi]\nkey = "x"\n')
    assert any("unknown setting oddsapi" in problem for problem in problems(home))


def test_a_value_of_the_wrong_type_stops_the_program(home: Path) -> None:
    write_local(home, "[odds_api]\nkey = 12345\n")
    [problem] = problems(home)
    assert "odds_api.key" in problem


def test_an_empty_key_stops_the_program(home: Path) -> None:
    write_local(home, '[odds_api]\nkey = ""\n')
    assert "odds_api.key" in problems(home)[0]


def test_a_file_that_is_not_toml_stops_the_program(home: Path) -> None:
    write_local(home, "[odds_api\nkey = \n")
    assert "can't be read as TOML" in problems(home)[0]


def test_every_problem_is_reported_at_once_and_no_value_is_shown(home: Path) -> None:
    write_local(home, f'[odds_api]\nkee = "{A_KEY}"\n\n[pushover]\napp_token = 7\nextra = "{A_KEY}"\n')
    found = problems(home)
    assert len(found) == 3
    assert A_KEY not in "\n".join(found)


def test_the_example_file_has_exactly_the_shape_the_loader_accepts(home: Path) -> None:
    example = (REPO_ROOT / "config" / EXAMPLE_FILE).read_text()
    # As shipped, with every line commented out, it is a valid file that sets nothing.
    write_local(home, example)
    assert load_settings(make_paths(home, Environment.DEV)).local.unset() != []
    # With its settings uncommented, every key is one the loader knows, and none is left out.
    write_local(home, re.sub(r"^# (\[|\w+ = )", r"\1", example, flags=re.MULTILINE))
    assert load_settings(make_paths(home, Environment.DEV)).local.unset() == []


# A component's file, config/<name>.toml. These use a made-up component, the tuner.


class TunerSettings(SettingsModel):
    min_edge: float = Field(ge=0, le=1)
    books: list[str]


class SettingsWithTuner(Settings):
    tuner: TunerSettings


def write_config(home: Path, name: str, text: str) -> None:
    folder = make_paths(home, Environment.DEV).config_dir
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(text)


def test_a_components_file_loads(home: Path) -> None:
    write_config(home, "tuner.toml", 'min_edge = 0.03\nbooks = ["a", "b"]\n')
    settings = load_settings(make_paths(home, Environment.DEV), SettingsWithTuner)
    assert settings.tuner.min_edge == 0.03
    assert settings.tuner.books == ["a", "b"]


def test_a_value_out_of_range_stops_the_program(home: Path) -> None:
    write_config(home, "tuner.toml", 'min_edge = 3.0\nbooks = ["a"]\n')
    [problem] = problems(home, SettingsWithTuner)
    assert "tuner.toml" in problem
    assert "min_edge" in problem


def test_an_unknown_setting_in_a_components_file_stops_the_program(home: Path) -> None:
    write_config(home, "tuner.toml", 'min_edge = 0.03\nbooks = ["a"]\nmin_egde = 0.05\n')
    [problem] = problems(home, SettingsWithTuner)
    assert "unknown setting min_egde" in problem


def test_a_missing_setting_stops_the_program(home: Path) -> None:
    write_config(home, "tuner.toml", "min_edge = 0.03\n")
    assert "books" in problems(home, SettingsWithTuner)[0]


def test_a_text_value_is_never_read_as_a_number(home: Path) -> None:
    write_config(home, "tuner.toml", 'min_edge = "0.03"\nbooks = ["a"]\n')
    assert "min_edge" in problems(home, SettingsWithTuner)[0]


def test_a_components_missing_file_stops_the_program(home: Path) -> None:
    assert any("tuner.toml: the file is missing" in problem for problem in problems(home, SettingsWithTuner))


def test_a_settings_file_swish_does_not_know_stops_the_program(home: Path) -> None:
    write_config(home, "pricr.toml", "min_edge = 0.03\n")
    write_config(home, EXAMPLE_FILE, "# the example is not a settings file\n")
    [problem] = problems(home)
    assert "pricr.toml: not a settings file swish knows" in problem


def test_the_file_with_the_keys_is_refused_inside_the_repository(home: Path) -> None:
    write_config(home, "config.toml", f'[odds_api]\nkey = "{A_KEY}"\n')
    [problem] = problems(home)
    assert "belongs outside the repository" in problem and str(home / "settings" / "config.toml") in problem
    assert A_KEY not in problem


def test_an_outside_file_that_cant_be_read_isnt_taken_for_a_missing_one(home: Path) -> None:
    file = make_paths(home, Environment.DEV).settings_file
    file.mkdir(parents=True)
    [problem] = problems(home)
    assert f"{file}: is not a file" in problem
    file.rmdir()
    file.symlink_to(home / "keys on a drive that is unplugged.toml")
    [problem] = problems(home)
    assert f"{file}: is not a file, or is a link to one that isn't there" in problem


@pytest.mark.parametrize("value", ["nan", "inf", "-inf"])
def test_a_number_that_isnt_finite_stops_the_program(home: Path, value: str) -> None:
    file = make_paths(home, Environment.DEV).config_dir / "simulator.toml"
    text, count = re.subn(r"(?m)^total_spread = .*$", f"total_spread = {value}", file.read_text())
    assert count == 1
    file.write_text(text)
    [problem] = problems(home)
    assert "simulator.toml: total_spread: " in problem and "finite number" in problem


def test_a_rule_about_all_the_files_together_is_reported_too(home: Path) -> None:
    class Fussy(Settings):
        @model_validator(mode="after")
        def _never(self) -> "Fussy":
            raise ValueError("nothing will do")

    assert problems(home, Fussy) == ["The settings files don't fit together: Value error, nothing will do."]


def test_the_repositorys_own_settings_files_load(home: Path) -> None:
    paths = make_paths(home, Environment.DEV)
    real = type(paths)(environment=paths.environment, home=home, checkout=REPO_ROOT)
    settings = load_settings(real)
    assert settings.local.unset() != []
    stats = settings.collectors.hosts["stats.nba.com"]
    assert (stats.min_gap_seconds, stats.max_gap_seconds, stats.timeout_seconds) == (1.0, 2.0, 30)
    assert stats.retry_after_seconds == [30, 120, 600]
    assert (stats.stop_after_failures, stats.stop_for_seconds) == (3, 3600)
    assert settings.collectors.hosts["official.nba.com"].stop_after_failures is None
    daily = settings.collectors.daily
    assert (daily.starts_at, daily.repull_after_days, daily.recheck_days) == ("06:00", 2, 14)
    assert (daily.retry_turned_down_seconds, daily.give_up_after_seconds) == (3600, 86400)
    timed = settings.collectors.timed
    assert (timed.injury_every_minutes, timed.injury_try_after_seconds) == (15, [60, 120, 300, 600])
    assert (timed.injury_from, timed.injury_to, timed.injury_history_from) == ("09:00", "23:00", "2021-22")
    assert (timed.lineups_from, timed.lineups_every_minutes) == ("09:00", 5)
    assert (timed.lineups_every_minute_from, timed.lineups_every_minute_to) == (45, 10)
    assert (timed.referees_from, timed.referees_every_minutes, timed.referees_retry_seconds) == (
        "08:45",
        60,
        600,
    )
    assert settings.collectors.hosts["ak-static.cms.nba.com"].retry_after_seconds == []
    reference = settings.collectors.reference
    assert (reference.weekly_on, reference.history_from, reference.combine_from) == (
        "monday",
        "2010-11",
        "2000-01",
    )
    assert reference.transactions_again_at == "16:30"


# The collectors' own file.

ODDS_TABLE = (
    '[odds]\ngrid_from = "09:00"\ngrid_every_minutes = 15\npre_tip_minutes = 30\n'
    'also_before_start_minutes = [5]\nclosing_minutes = 1\nmorning_at = "10:00"\nafternoon_at = "17:00"\n'
    "afternoon_before_tip_minutes = 60\npriced_after_minutes = 15\n"
    "reserve_credits = 2000\nbuy_back_days = 1\n"
    '[odds.props]\nafternoon = ["props_standard"]\npre_tip = ["props_standard"]\nclosing = []\n'
    '[odds.backfill]\nseasons = ["2025-26"]\ngap_seconds = 0.2\nkeep_credits = 25000\n'
    '[[odds.backfill.steps]]\nname = "game lines"\nlines = true\n'
)


def test_a_host_whose_gap_is_not_a_range_stops_the_program(home: Path) -> None:
    write_config(
        home,
        "collectors.toml",
        '[hosts."stats.nba.com"]\nmin_gap_seconds = 3.0\nmax_gap_seconds = 2.0\n'
        "timeout_seconds = 30\nretry_after_seconds = [30]\n"
        '[daily]\nstarts_at = "06:00"\nrepull_after_days = 2\nretry_turned_down_seconds = 3600\n'
        "give_up_after_seconds = 86400\nrecheck_days = 14\n"
        "[timed]\ninjury_every_minutes = 15\ninjury_try_after_seconds = [60, 120, 300, 600]\n"
        'injury_from = "09:00"\ninjury_to = "23:00"\ninjury_history_from = "2021-22"\n'
        'lineups_from = "09:00"\nlineups_every_minutes = 5\nlineups_every_minute_from = 45\n'
        'lineups_every_minute_to = 15\nreferees_from = "08:45"\nreferees_every_minutes = 60\n'
        "referees_retry_seconds = 600\n"
        '[reference]\nweekly_on = "monday"\nhistory_from = "2010-11"\ncombine_from = "2000-01"\n'
        'transactions_again_at = "16:30"\n'
        "[gaps]\nlist_after_days = 7\nrecheck_at_most = 40\nreask_after_days = 90\nreask_at_most = 5\n"
        + ODDS_TABLE,
    )
    [problem] = problems(home)
    assert "collectors.toml" in problem
    assert "max_gap_seconds must not be less than min_gap_seconds" in problem


@pytest.mark.parametrize(
    ("line", "becomes", "problem"),
    [
        ("injury_every_minutes = 15", "injury_every_minutes = 25", "must divide an hour evenly"),
        (
            "injury_try_after_seconds = [60, 120, 300, 600]",
            "injury_try_after_seconds = [600, 60]",
            "must run from the shortest wait to the longest",
        ),
        ("injury_try_after_seconds = [60, 120, 300, 600]", "injury_try_after_seconds = []", "at least 1"),
        (
            "lineups_every_minute_to = 10",
            "lineups_every_minute_to = 50",
            "lineups_every_minute_to must not be more than lineups_every_minute_from",
        ),
        ('injury_to = "23:00"', 'injury_to = "08:00"', "injury_to must not be before injury_from"),
        ('injury_from = "09:00"', 'injury_from = "9 AM"', "injury_from"),
        ('injury_history_from = "2021-22"', 'injury_history_from = "2021"', "injury_history_from"),
        ('lineups_from = "09:00"', 'lineups_from = "9 AM"', "lineups_from"),
        ('weekly_on = "monday"', 'weekly_on = "Mondays"', "weekly_on"),
        ('history_from = "2010-11"', "history_from = 2010", "history_from"),
        ('combine_from = "2000-01"', "", "combine_from"),
        ('transactions_again_at = "16:30"', 'transactions_again_at = "4:30 PM"', "transactions_again_at"),
        ("referees_retry_seconds = 600", "referees_retry_seconds = 5", "referees_retry_seconds"),
    ],
)
def test_timed_rules_that_make_no_sense_stop_the_program(
    home: Path, line: str, becomes: str, problem: str
) -> None:
    file = make_paths(home, Environment.DEV).config_dir / "collectors.toml"
    text = file.read_text()
    assert text.count(line) == 1
    file.write_text(text.replace(line, becomes))
    [found] = problems(home)
    assert "collectors.toml" in found and problem in found


@pytest.mark.parametrize(
    ("line", "becomes", "problem"),
    [
        ("grid_every_minutes = 15", "grid_every_minutes = 25", "must divide an hour evenly"),
        ("closing_minutes = 1", "closing_minutes = 30", "closing_minutes must be less than pre_tip_minutes"),
        ('morning_at = "10:00"', 'morning_at = "10 AM"', "morning_at"),
        (
            "priced_after_minutes = 15",
            "priced_after_minutes = 45",
            "so that an early game is priced before its pre-tip snapshot",
        ),
        ("reserve_credits = 2000", "reserve_credits = -1", "reserve_credits"),
        (
            'pre_tip = ["props_standard"]\nclosing = ["props_standard"]',
            'pre_tip = ["props_standard"]\nclosing = ["Props Standard"]',
            "closing",
        ),
        ('seasons = ["2025-26", "2024-25", "2023-24"]', 'seasons = ["2025"]', "seasons"),
        ("gap_seconds = 0.1", "gap_seconds = -1", "gap_seconds"),
        (
            'name = "game lines"\nlines = true',
            'name = "game lines"\nlines = true\nclosing = ["props_standard"]',
            "a step buys either the game lines or prop groups, and not both or neither",
        ),
        (
            'name = "alternate props at closing"',
            'name = "game lines"',
            "two steps of the odds backfill have the same name",
        ),
    ],
)
def test_odds_rules_that_make_no_sense_stop_the_program(
    home: Path, line: str, becomes: str, problem: str
) -> None:
    file = make_paths(home, Environment.DEV).config_dir / "collectors.toml"
    text = file.read_text()
    assert text.count(line) == 1
    file.write_text(text.replace(line, becomes))
    [found] = problems(home)
    assert "collectors.toml" in found and problem in found


def test_the_odds_rules_are_read(home: Path) -> None:
    odds = load_settings(make_paths(home, Environment.DEV)).collectors.odds
    assert (odds.grid_from, odds.grid_every_minutes, odds.pre_tip_minutes) == ("09:00", 15, 15)
    assert (odds.also_before_start_minutes, odds.closing_minutes) == ([5], 1)
    assert (odds.morning_at, odds.afternoon_at) == ("10:00", "17:00")
    assert (odds.afternoon_before_tip_minutes, odds.priced_after_minutes) == (60, 15)
    assert (odds.reserve_credits, odds.buy_back_days) == (2000, 1)
    assert odds.props.afternoon == odds.props.pre_tip == odds.props.closing == ["props_standard"]


def test_a_missing_file_is_reported_once(home: Path) -> None:
    (make_paths(home, Environment.DEV).config_dir / "collectors.toml").unlink()
    [problem] = problems(home)
    assert "collectors.toml: the file is missing." in problem
