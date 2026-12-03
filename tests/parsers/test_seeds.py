"""The seed files the parsers match against: the teams, their names, the arenas and theirs."""

from pathlib import Path
from zoneinfo import ZoneInfo

from swish.parsers.builders.schedule_context import miles_between
from tests.parsers.helpers import database, rows, team_names, venues

CELTICS, TD_GARDEN = 1610612738, 17


def test_the_seed_files_fit_together(home: Path) -> None:
    paths = database(home)
    # Reading them checks that no name belongs to two teams or two buildings, and that every name
    # and every team's home arena points at a row that is there.
    names, known = team_names(paths), venues(paths)
    assert len(names.team_ids) == 30 and set(known.home) == names.team_ids
    assert known.home[CELTICS] == TD_GARDEN
    assert known.venue_id("TD Garden", "Boston") == known.venue_id("td garden", "BOSTON") == TD_GARDEN
    assert known.venue_id("TD Garden", "Chicago") is None

    # Today each team has an arena of its own.
    homes = list(known.home.values())
    assert len(set(homes)) == 30

    assert rows(paths, "SELECT conference, count(*) FROM ref.teams GROUP BY ALL ORDER BY 1") == [
        ("East", 15),
        ("West", 15),
    ]
    assert rows(
        paths,
        "SELECT count(DISTINCT division), min(teams), max(teams) "
        "FROM (SELECT division, count(*) AS teams FROM ref.teams GROUP BY ALL)",
    ) == [(6, 5, 5)]
    # The coaches' seed file names the same teams by the same codes.
    assert rows(
        paths,
        "SELECT count(*) FROM ref.coach_spells AS spell LEFT JOIN ref.teams AS team USING (team_id) "
        "WHERE team.abbreviation IS DISTINCT FROM spell.team",
    ) == [(0,)]


def test_every_arena_is_somewhere_real(home: Path) -> None:
    paths = database(home)
    known = venues(paths)
    found = rows(paths, "SELECT venue_id, name, latitude, longitude, elevation_ft, timezone FROM ref.venues")
    assert len(found) == 39
    for venue_id, name, latitude, longitude, elevation, timezone in found:
        assert ZoneInfo(timezone).key == timezone, name
        assert 15 < latitude < 60 and -125 < longitude < 15 and -50 < elevation < 8000, name
        assert known.get(venue_id) is not None

    # A spot check of the numbers: Denver is a mile high, and about 370 miles from Salt Lake City.
    by_id = {venue_id: known.get(venue_id) for venue_id, *_ in found}
    denver, salt_lake = by_id[1000046], by_id[known.home[1610612762]]
    assert denver is not None and salt_lake is not None
    assert 365 < miles_between(denver, salt_lake) < 375
    assert rows(paths, "SELECT elevation_ft FROM ref.venues WHERE venue_id = 1000046") == [(5280,)]
    # Every name in ref.venue_names is the name of a building, and every building has its own name there.
    assert rows(
        paths,
        "SELECT count(*) FROM ref.venues AS venue WHERE NOT EXISTS (SELECT 1 FROM ref.venue_names AS name "
        "WHERE name.venue_id = venue.venue_id AND name.name = venue.name AND name.city = venue.city)",
    ) == [(0,)]
