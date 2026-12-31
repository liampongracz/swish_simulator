"""Where a file goes in the archive, and what it is called."""

from datetime import UTC, date, datetime
from typing import Any

import pytest

from swish.archive import ArchiveError, game_label
from swish.archive.layout import companion_name, fetched_in_name, place

FETCHED = datetime(2025, 11, 19, 11, 5, 12, tzinfo=UTC)


def spot_for(**change: Any) -> Any:
    fields: dict[str, Any] = {
        "source": "nba_stats",
        "endpoint": "gamerotation",
        "season": "2025-26",
        "covers": None,
        "label": None,
        "extension": "json",
        "fetched_at": FETCHED,
    }
    return place(**(fields | change))


def test_a_game_file_is_filed_by_source_endpoint_season_and_game_date() -> None:
    spot = spot_for(
        endpoint="boxscoretraditionalv3",
        covers=date(2025, 11, 18),
        label=game_label("BOS", "PHI", "0022500123"),
    )
    assert spot.folder.as_posix() == "nba_stats/boxscoretraditionalv3/2025-26/2025-11-18"
    assert spot.name() == "BOS-at-PHI_0022500123_20251119T110512Z.json.gz"
    assert companion_name(spot.name()) == "BOS-at-PHI_0022500123_20251119T110512Z.json.gz.meta.json"


def test_a_file_with_no_label_is_named_for_its_endpoint() -> None:
    spot = spot_for(source="odds_api", endpoint="odds")
    assert spot.name() == "odds_20251119T110512Z.json.gz"
    # Two files fetched in the same second are told apart.
    assert spot.name(2) == "odds_20251119T110512Z-2.json.gz"


def test_a_file_about_no_date_is_filed_under_the_eastern_date_it_was_fetched_on() -> None:
    late_evening_eastern = datetime(2025, 11, 19, 3, 30, tzinfo=UTC)
    spot = spot_for(endpoint="scheduleleaguev2", fetched_at=late_evening_eastern)
    assert spot.folder.as_posix() == "nba_stats/scheduleleaguev2/2025-26/2025-11-18"
    assert spot.name() == "scheduleleaguev2_20251119T033000Z.json.gz"


def test_a_file_that_belongs_to_no_season_says_so() -> None:
    spot = spot_for(endpoint="drafthistory", season=None)
    assert spot.folder.as_posix() == "nba_stats/drafthistory/no-season/2025-11-19"


def test_a_pdf_is_kept_as_it_arrived_and_a_rejected_file_goes_under_rejected() -> None:
    spot = spot_for(
        source="nba_injury",
        endpoint="injury_report",
        covers=date(2025, 11, 18),
        label="report-0515PM",
        extension="pdf",
        rejected=True,
    )
    assert spot.folder.as_posix() == "_rejected/nba_injury/injury_report/2025-26/2025-11-18"
    assert spot.name() == "report-0515PM_20251119T110512Z.pdf"


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"source": "NBA Stats"}, "can't name a folder"),
        ({"source": "_rejected"}, "can't name a folder"),
        ({"endpoint": "../elsewhere"}, "can't name a folder"),
        ({"season": "2025"}, "not a season"),
        ({"season": "2025-27"}, "not a season"),
        ({"label": "BOS at PHI"}, "can't be part of a file name"),
        ({"label": "a/b"}, "can't be part of a file name"),
        ({"extension": "JSON.gz"}, "not a file type"),
        ({"fetched_at": datetime(2025, 11, 19, 11, 5, 12)}, "time zone"),
    ],
)
def test_a_name_that_could_not_be_a_folder_or_a_file_is_refused(change: dict[str, Any], message: str) -> None:
    with pytest.raises(ArchiveError, match=message):
        spot_for(**change)


def test_a_game_label_needs_team_codes_and_a_game_id() -> None:
    assert game_label("BOS", "PHI", "0022500123") == "BOS-at-PHI_0022500123"
    with pytest.raises(ArchiveError, match="team codes"):
        game_label("Celtics", "PHI", "0022500123")
    with pytest.raises(ArchiveError, match="ten digits"):
        game_label("BOS", "PHI", "123")


def test_a_files_name_says_when_it_was_fetched() -> None:
    for label in (None, "BOS-at-PHI_0022500123", "a_20200101T000000Z.b"):
        for extension in ("json", "pdf"):
            for copy in (1, 2, 12):
                name = spot_for(label=label, extension=extension).name(copy)
                assert fetched_in_name(name) == fetched_in_name(companion_name(name)) == FETCHED, name
    for name in ("README.txt", "gamerotation.json.gz", "gamerotation_20251399T110512Z.json.gz"):
        assert fetched_in_name(name) is None


def test_digits_of_other_alphabets_name_no_season_and_no_fetch_time() -> None:
    # Both are digits to Python, and neither is what a person would look for in a folder's name.
    for season in ("\u0662\u0660\u0662\u0665-\u0662\u0666", "202\uff15-26"):
        with pytest.raises(ArchiveError, match="is not a season"):
            spot_for(season=season)
    assert fetched_in_name("odds_\uff12025\u0661119T110512Z.json.gz") is None


def test_an_empty_label_is_refused_and_not_taken_for_none() -> None:
    with pytest.raises(ArchiveError, match='The label "" can\'t be part of a file name'):
        spot_for(label="")
