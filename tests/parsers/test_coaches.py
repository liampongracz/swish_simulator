"""The check on who coaches each team: the NBA's newest rosters against the list kept by hand."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from swish.common import Paths
from swish.db import visit
from swish.parsers import coaches
from swish.parsers.coaches import CoachCheck, OtherCoach
from swish.parsers.load_reference import load_reference
from swish.parsers.sources.reference import read_head_coaches
from tests.helpers import FakeClock
from tests.parsers.helpers import NOW, changed, database, raw, save

ROSTER = "nba_stats/commonteamroster_1610612747_2024-25"
MORNING = datetime(2026, 12, 4, 11, 3, tzinfo=UTC)


def with_coaches(*coached: tuple[str, str]) -> bytes:
    """The saved Lakers roster with these coaches, each a name and the kind of coach he is."""

    def put(whole: Any) -> None:
        [table] = [one for one in whole["resultSets"] if one["name"] == "Coaches"]
        row = dict(zip(table["headers"], table["rowSet"][0], strict=True))
        table["rowSet"] = [
            list((row | {"COACH_NAME": name, "COACH_TYPE": kind}).values()) for name, kind in coached
        ]

    return changed(raw(ROSTER), put)


@pytest.fixture
def paths(tmp_path: Path) -> Paths:
    return database(tmp_path)


def checked(paths: Paths) -> CoachCheck:
    load_reference(paths, 1, NOW)
    with visit(paths) as db:
        return coaches.check(db, paths)


def test_a_roster_names_who_is_in_charge_interim_or_not() -> None:
    assert read_head_coaches(raw(ROSTER)) == ["JJ Redick"]
    staff = with_coaches(
        ("A. Assistant", "Assistant Coach"),
        ("B. Associate", "Associate Head Coach"),
        ("C. Interim", "Interim Head Coach"),
    )
    assert read_head_coaches(staff) == ["C. Interim"]
    assert read_head_coaches(with_coaches(("A. Assistant", "Assistant Coach"))) == []


def test_the_newest_live_roster_is_set_against_the_row_with_no_end(paths: Paths) -> None:
    clock = FakeClock(MORNING)
    save(paths, clock, "commonteamroster", with_coaches(("Someone Else", "Head Coach")), season="2026-27")
    clock.advance(86400)
    save(paths, clock, "commonteamroster", raw(ROSTER), season="2026-27")
    # A past season's roster names today's coaches too, and a backfilled one is no live pull.
    clock.advance(60)
    other = with_coaches(("Darvin Ham", "Head Coach"))
    save(paths, clock, "commonteamroster", other, season="2021-22", is_backfill=True)

    assert checked(paths) == CoachCheck(1, [])

    clock.advance(86400)
    new = with_coaches(("Scott Brooks", "Interim Head Coach"))
    save(paths, clock, "commonteamroster", new, season="2026-27")
    assert checked(paths) == CoachCheck(1, [OtherCoach("LAL", "JJ Redick", "Scott Brooks")])


def test_an_accent_the_nba_leaves_out_is_no_difference_and_an_empty_place_is_one(paths: Paths) -> None:
    clock = FakeClock(MORNING)
    with visit(paths) as db:
        db.execute("UPDATE ref.coach_spells SET coach = 'J.J. Rédick' WHERE team = 'LAL' AND to_date IS NULL")
    save(paths, clock, "commonteamroster", raw(ROSTER), season="2026-27")
    assert checked(paths).differ == []

    clock.advance(86400)
    save(paths, clock, "commonteamroster", with_coaches(("A. B", "Assistant Coach")), season="2026-27")
    assert checked(paths).differ == [OtherCoach("LAL", "J.J. Rédick", None)]

    # Once the list ends his time too, the two agree again.
    with visit(paths) as db:
        db.execute(
            "UPDATE ref.coach_spells SET to_date = ? WHERE team = 'LAL' AND to_date IS NULL", [MORNING]
        )
    assert checked(paths).differ == []


def test_a_roster_the_archive_cant_give_is_passed_over(paths: Paths, monkeypatch: pytest.MonkeyPatch) -> None:
    save(paths, FakeClock(MORNING - timedelta(days=1)), "commonteamroster", raw(ROSTER), season="2026-27")
    load_reference(paths, 1, NOW)
    monkeypatch.setattr(coaches, "read_content", lambda *_: b"not JSON")
    with visit(paths) as db:
        assert coaches.check(db, paths) == CoachCheck(0, [])
