"""The daily update (step FB5): the week's fits kept on disk, the day's contexts built from them,
and a live context that is the one a backtest gives at the same cutoff."""

import pickle
from collections.abc import Iterable
from datetime import date, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from swish.cli import app
from swish.common import Environment, Paths, SwishError, WrongEnvironmentError
from swish.db import visit
from swish.features import Value, build_context, cache, cli, context_from, live_context, read_registry
from swish.features.builder import work_out_context
from swish.features.define import Asked
from swish.features.errors import FeatureError
from swish.features.kept import KeptFits, fits_folder
from swish.features.known import Known
from swish.features.update import Updated, update
from tests.features.helpers import (
    CELTICS,
    KNICKS,
    LAKERS,
    NUGGETS,
    add_game,
    eastern,
    entry,
    plant,
    registry_with,
    repo_registry,
)
from tests.features.test_team_strength import AFTERNOON, GAME, GAME_DAY, round_robin
from tests.helpers import repo_paths

MONDAY, SUNDAY = date(2026, 1, 19), date(2026, 1, 18)
# A fit's key, as the reader makes it: the Monday, the last day of results and the work's own key.
KEY = (MONDAY, SUNDAY, ("fit", "I1", 2025, (1, 20.0, 8.0, ())))
PRE_TIP = eastern(GAME_DAY, 20, 30)


@pytest.fixture
def paths(home: Path, monkeypatch: pytest.MonkeyPatch) -> Paths:
    """Every team at home to every other once in the first twelve days of January 2026, and then the
    Lakers at Denver on Tuesday the 20th and the Knicks at Boston the same night."""
    monkeypatch.setattr(cli, "new_now", lambda: AFTERNOON)
    for command in (["doctor"], ["db", "migrate"], ["db", "seed"]):
        assert CliRunner().invoke(app, command).exit_code == 0
    paths = repo_paths(home)
    round_robin(paths, date(2026, 1, 1))
    add_game(paths, GAME, GAME_DAY, LAKERS, NUGGETS, status="scheduled", tip_hour=21)
    add_game(paths, "0022500616", GAME_DAY, KNICKS, CELTICS, status="scheduled")
    return paths


def updated(paths: Paths, day: date = GAME_DAY, now: datetime = AFTERNOON) -> Updated:
    with visit(paths) as db:
        return update(db, paths, read_registry(repo_registry()), day, now)


def run(*arguments: str, code: int = 0) -> str:
    result = CliRunner().invoke(app, ["features", *arguments])
    assert result.exit_code == code, result.output
    if isinstance(result.exception, SwishError):
        return result.output + str(result.exception)
    return result.output


# The fits kept on disk.


def test_a_fit_kept_by_one_program_is_read_by_the_next(paths: Paths) -> None:
    first = KeptFits(paths, "fs_test")
    assert KEY not in first and len(first) == 0
    first[KEY] = ({"home": 4.0}, frozenset({"known_games"}))
    assert first.written == [KEY] and first[KEY] == ({"home": 4.0}, frozenset({"known_games"}))
    second = KeptFits(paths, "fs_test")
    assert KEY in second and second[KEY] == first[KEY] and list(second) == [KEY]
    assert second.written == []
    # It is one file, in the folder of its feature set and its Monday, below this environment's data.
    [file] = fits_folder(paths, "fs_test").rglob("*.pickle")
    assert file.parent.name == "20260119" and file.name.startswith("20260118.")
    assert file.is_relative_to(paths.models) and not list(file.parent.glob("*.tmp"))


def test_a_fit_is_found_only_by_its_own_key_and_feature_set(paths: Paths) -> None:
    KeptFits(paths, "fs_test")[KEY] = "the fit"
    monday, through, work = KEY
    assert (monday, date(2026, 1, 17), work) not in KeptFits(paths, "fs_test")
    assert (monday, through, ("fit", "I2", 2025, ())) not in KeptFits(paths, "fs_test")
    assert KEY not in KeptFits(paths, "fs_other")
    with pytest.raises(KeyError):
        KeptFits(paths, "fs_other")[KEY]
    # A file that turns out to hold another key's fit isn't this key's.
    [file] = fits_folder(paths, "fs_test").rglob("*.pickle")
    file.write_bytes(pickle.dumps(((monday, through, "another"), "another fit")))
    assert KEY not in KeptFits(paths, "fs_test")


def test_afresh_reads_nothing_kept_before_and_replaces_it(paths: Paths) -> None:
    KeptFits(paths, "fs_test")[KEY] = "yesterday's"
    afresh = KeptFits(paths, "fs_test", afresh=True)
    assert KEY not in afresh
    afresh[KEY] = "today's"
    assert afresh[KEY] == "today's" and KeptFits(paths, "fs_test")[KEY] == "today's"
    assert len(list(fits_folder(paths, "fs_test").rglob("*.pickle"))) == 1


def test_a_fit_can_be_deleted_and_a_key_must_be_the_readers(paths: Paths) -> None:
    kept = KeptFits(paths, "fs_test")
    kept[KEY] = "the fit"
    del kept[KEY]
    assert KEY not in kept and not list(fits_folder(paths, "fs_test").rglob("*.pickle"))
    with pytest.raises(FeatureError, match="this key isn't those three"):
        kept["I1"] = "a fit"


def test_only_this_weeks_fits_and_last_weeks_are_left(paths: Paths) -> None:
    kept = KeptFits(paths, "fs_test")
    for monday in (date(2026, 1, 5), date(2026, 1, 12), MONDAY):
        kept[monday, SUNDAY, "work"] = "a fit"
    folder = fits_folder(paths, "fs_test")
    (folder / "notes").mkdir()
    assert kept.forget_before(MONDAY) == 1
    assert sorted(week.name for week in folder.iterdir()) == ["20260112", "20260119", "notes"]
    assert kept.forget_before(MONDAY) == 0
    assert KeptFits(paths, "fs_never").forget_before(MONDAY) == 0


def test_fits_are_never_written_into_another_environments_data(paths: Paths) -> None:
    live = KeptFits(paths.for_reading(Environment.LIVE), "fs_test")
    with pytest.raises(WrongEnvironmentError):
        live[KEY] = "a fit"


# The update.


def test_the_update_builds_the_days_games_and_keeps_the_weeks_fits(paths: Paths) -> None:
    registry = read_registry(repo_registry())
    done = updated(paths)
    assert [built.game.game_id for built in done.built] == ["0022500616", GAME]
    assert (done.day, done.cutoff, done.monday, done.held) == (GAME_DAY, AFTERNOON, MONDAY, ())
    assert done.fits > 5 and done.weeks_forgotten == 0 and done.seconds > 0
    # Every fit is under the week's Monday, and each context is saved where a build reads it.
    folder = fits_folder(paths, registry.feature_set_id)
    assert [week.name for week in folder.iterdir()] == ["20260119"]
    assert len(list(folder.rglob("*.pickle"))) == done.fits
    for built in done.built:
        assert cache.read(paths, registry.feature_set_id, built.game, AFTERNOON, 1) == built


def test_a_live_context_is_the_one_a_backtest_gives_at_the_same_cutoff(paths: Paths) -> None:
    registry = read_registry(repo_registry())
    done = updated(paths)
    live = {built.game.game_id: built.hash for built in done.built}
    with visit(paths) as db:
        # A backtest builds a date's games through one reader that shares a dictionary of fits.
        with Known(db, AFTERNOON, {}) as known:
            walked = {game_id: context_from(known, registry, game_id).hash for game_id in live}
        alone = work_out_context(db, registry, GAME, AFTERNOON).hash
        from_file = live_context(db, paths, registry, GAME, AFTERNOON).hash
    assert live == walked and live[GAME] == alone == from_file


def test_a_run_later_in_the_day_reads_the_fits_and_works_none_out(paths: Paths) -> None:
    registry = read_registry(repo_registry())
    updated(paths)
    kept = KeptFits(paths, registry.feature_set_id)
    with visit(paths) as db:
        before_tip = build_context(db, paths, registry, GAME, PRE_TIP, cached=False, fits=kept)
        afresh = work_out_context(db, registry, GAME, PRE_TIP)
        assert live_context(db, paths, registry, GAME, PRE_TIP) == before_tip
    assert kept.written == [] and len(kept) > 5
    assert before_tip.hash == afresh.hash


def test_a_run_with_no_update_behind_it_works_the_fits_out_and_keeps_them(paths: Paths) -> None:
    registry = read_registry(repo_registry())
    with visit(paths) as db:
        first = live_context(db, paths, registry, GAME, AFTERNOON)
    kept = len(list(fits_folder(paths, registry.feature_set_id).rglob("*.pickle")))
    assert kept > 5
    with visit(paths) as db:
        assert work_out_context(db, registry, GAME, AFTERNOON).hash == first.hash


def test_each_mornings_update_makes_the_weeks_fits_again(paths: Paths) -> None:
    registry = read_registry(repo_registry())
    first = updated(paths)
    files = sorted(fits_folder(paths, registry.feature_set_id).rglob("*.pickle"))
    stamps = [file.stat().st_mtime_ns for file in files]
    # A game of before the Monday is loaded late. The next update's fits have it.
    add_game(paths, "0022500599", date(2026, 1, 15), CELTICS, LAKERS, score=(80, 140), possessions=(100, 100))
    second = updated(paths)
    assert second.fits == first.fits
    assert sorted(fits_folder(paths, registry.feature_set_id).rglob("*.pickle")) == files
    assert [file.stat().st_mtime_ns for file in files] != stamps
    assert [built.hash for built in second.built] != [built.hash for built in first.built]
    with visit(paths) as db:
        assert work_out_context(db, registry, GAME, AFTERNOON).hash == second.built[-1].hash


def test_a_day_with_no_game_still_to_tip_builds_nothing(paths: Paths) -> None:
    for day, now in ((date(2026, 1, 21), eastern(date(2026, 1, 21), 6)), (GAME_DAY, eastern(GAME_DAY, 23))):
        done = updated(paths, day, now)
        assert (done.built, done.held, done.fits) == ((), (), 0)
    # At 8 that evening Boston's game has tipped and Denver's hasn't.
    assert [built.game.game_id for built in updated(paths, GAME_DAY, eastern(GAME_DAY, 20)).built] == [GAME]


def test_a_game_that_cannot_be_built_is_held_alone(paths: Paths, monkeypatch: pytest.MonkeyPatch) -> None:
    def no_boston(asked: Asked) -> Iterable[Value]:
        if asked.game.home_team_id == CELTICS:
            raise FeatureError("Nothing is known of Boston.")
        return [asked.value("one", 1.0)]

    plant(monkeypatch, "A9", no_boston)
    registry = read_registry(registry_with({"A9": entry()}))
    with visit(paths) as db:
        done = update(db, paths, registry, GAME_DAY, AFTERNOON)
    assert [built.game.game_id for built in done.built] == [GAME]
    assert done.held == (("0022500616", "Nothing is known of Boston."),)


# The command.


def test_the_update_command_says_what_it_built_and_how_long_it_took(paths: Paths) -> None:
    registry = read_registry(repo_registry())
    lines = run("update", "2026-01-20", "--at", "2026-01-20 17:00").splitlines()
    assert lines[0] == (
        "Built the features of 2 games of 2026-01-20, as known at 2026-01-20 17:00:00 Eastern, with "
        f"feature set {registry.feature_set_id}, stage 1."
    )
    assert lines[1].startswith(f"  0022500616  team {KNICKS} at team {CELTICS}  ")
    assert lines[2].startswith(f"  {GAME}  team {LAKERS} at team {NUGGETS}  ") and lines[2].endswith(
        " values"
    )
    assert (
        lines[3].startswith("Worked out and kept ") and " fits as of Monday 2026-01-19. It took " in lines[3]
    )
    assert lines[4].startswith(f"The working copy is at {paths.database_working_file}: ")
    assert len(lines) == 5 and paths.database_working_file.is_file()
    with visit(paths) as db:
        assert db.execute("SELECT feature_set_id FROM model.feature_sets").fetchall() == [
            (registry.feature_set_id,)
        ]
    # With no day and no time it is today's, as known now. Run twice, it says the same.
    again = run("update").splitlines()
    assert again[:3] == lines[:3] and len(again) == 5


def test_the_update_command_builds_the_stage_it_is_given(paths: Paths) -> None:
    def values(lines: list[str]) -> int:
        return int(lines[1].rsplit("  ", 1)[1].removesuffix(" values").replace(",", ""))

    first = run("update", "2026-01-20", "--at", "2026-01-20 17:00", "--no-copy").splitlines()
    third = run("update", "2026-01-20", "--at", "2026-01-20 17:00", "--no-copy", "--stage", "3").splitlines()
    assert first[0].endswith(", stage 1.") and third[0].endswith(", stage 3.")
    # Stage 3 builds every feature of the stages before it as well, and its own.
    assert values(third) > values(first)


def test_the_update_command_makes_the_working_copy_on_a_day_with_nothing_to_build(paths: Paths) -> None:
    lines = run("update", "2026-01-21", "--at", "2026-01-21 06:00").splitlines()
    assert lines == [
        "No game of 2026-01-21 was still to tip at 2026-01-21 06:00:00 Eastern, so nothing was built.",
        lines[1],
    ]
    assert lines[1].startswith("The working copy is at ") and paths.database_working_file.is_file()
    paths.database_working_file.unlink()
    assert len(run("update", "2026-01-21", "--at", "2026-01-21 06:00", "--no-copy").splitlines()) == 1
    assert not paths.database_working_file.exists()


def test_the_update_command_deletes_the_fits_of_weeks_gone_by(paths: Paths) -> None:
    registry = read_registry(repo_registry())
    folder = fits_folder(paths, registry.feature_set_id)
    for week in ("20260105", "20260112"):
        (folder / week).mkdir(parents=True)
    output = run("update", "2026-01-20", "--at", "2026-01-20 17:00", "--no-copy")
    assert "Deleted the fits of 1 earlier week.\n" in output
    assert sorted(week.name for week in folder.iterdir()) == ["20260112", "20260119"]


def test_the_update_command_fails_when_a_game_was_not_built(
    paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_boston(asked: Asked) -> Iterable[Value]:
        if asked.game.home_team_id == CELTICS:
            raise FeatureError("Nothing is known of Boston.")
        return [asked.value("one", 1.0)]

    plant(monkeypatch, "A9", no_boston)
    monkeypatch.setattr(cli, "read_registry", lambda _: read_registry(registry_with({"A9": entry()})))
    lines = run("update", "2026-01-20", "--at", "2026-01-20 17:00", code=1).splitlines()
    assert lines[0].startswith("Built the features of 1 game of 2026-01-20, ")
    assert lines[2] == "  0022500616  not built: Nothing is known of Boston."
    # The working copy is still made, for the day's other readers.
    assert lines[-1].startswith("The working copy is at ")


def test_the_update_command_says_plainly_what_it_cannot_read(paths: Paths) -> None:
    assert '"tuesday" isn\'t a day swish can read. Write it like 2026-12-08.' in run(
        "update", "tuesday", code=1
    )
    assert "isn't a time swish can read" in run("update", "2026-01-20", "--at", "five", code=1)
