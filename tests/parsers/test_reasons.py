"""Sorting an injury report's printed reason into a category."""

import csv

import pytest

from swish.parsers.errors import ParserError
from swish.parsers.reasons import CATEGORIES, Reasons
from tests.helpers import REPO_ROOT


def seeded() -> Reasons:
    """The sorter built from the seed file, in its order."""
    with (REPO_ROOT / "database" / "seeds" / "ref.reason_keywords.csv").open(newline="") as file:
        lines = sorted(csv.DictReader(file), key=lambda line: (int(line["sort_order"]), line["keyword"]))
    return Reasons.of((line["keyword"], line["reason_category"]) for line in lines)


@pytest.mark.parametrize(
    ("reason", "category"),
    [
        ("Injury/Illness - Left Ankle; Sprain", "injury"),
        ("Injury/Illness - Right ACL; Surgical Recovery", "injury"),
        ("Injury/Illness - N/a; Return to Competition Reconditioning/Back Soreness", "injury"),
        ("Injury/Illness - Head; Post Traumatic Headache", "injury"),
        ("Injury/Illness", "injury"),
        ("Concussion Protocol", "injury"),
        ("Return to Competition Reconditioning", "injury"),
        ("Not with Team - Return to Competition Reconditioning", "injury"),
        ("Injury/Illness - Illness; Illness", "illness"),
        ("Injury/Illness - N/A; Non-Covid Illness", "illness"),
        ("Injury/Illness - N/A; Flu-like symptoms", "illness"),
        ("Injury/Illness - N/A; Upper Respiratory Infection", "illness"),
        ("Injury/Illness - Head; Migraine", "illness"),
        ("Injury/Illness - N/A; Health & Safety Protocols", "illness"),
        ("Health and Safety Protocols", "illness"),
        ("Injury/Illness - Left Knee; Injury Management", "rest"),
        ("Injury/Illness - Right Achilles; Injury Maintenance", "rest"),
        ("Rest", "rest"),
        ("Rest - Left Knee Injury Management", "rest"),
        ("Rest - Trade Transition", "rest"),
        ("G League - Two-Way", "g_league"),
        ("G League - On Assignment", "g_league"),
        ("Personal Reasons", "personal"),
        ("League Suspension", "suspension"),
        ("Team Suspension", "suspension"),
        ("Not With Team", "other"),
        ("Trade Pending", "other"),
        ("Ineligible To Play", "other"),
        ("Coach's Decision - Travel", "other"),
    ],
)
def test_each_kind_of_reason_the_reports_print_gets_its_category(reason: str, category: str) -> None:
    assert seeded().category(reason) == category


def test_a_reason_labeled_injury_or_illness_isnt_an_illness_for_its_label() -> None:
    reasons = seeded()
    assert reasons.category("Injury/Illness - Right Knee; Soreness") == "injury"
    assert reasons.category("INJURY / ILLNESS - right knee; soreness") == "injury"


def test_a_keyword_fits_whole_words_only_and_in_any_case() -> None:
    reasons = Reasons.of([("rest", "rest"), ("g league", "g_league")])
    assert reasons.category("REST") == "rest"
    assert reasons.category("Forest Fire") is None
    assert reasons.category("Arrested") is None
    assert reasons.category("G  League - Two-Way") == "g_league"
    assert reasons.category("Big League") is None


def test_where_several_keywords_fit_the_first_in_the_seed_files_order_wins() -> None:
    assert Reasons.of([("rest", "rest"), ("trade", "other")]).category("Rest - Trade Transition") == "rest"
    assert Reasons.of([("trade", "other"), ("rest", "rest")]).category("Rest - Trade Transition") == "other"


def test_a_reason_no_keyword_fits_has_no_category_unless_it_is_labeled_an_injury() -> None:
    reasons = seeded()
    assert reasons.category("Jury Duty") is None
    assert not reasons.says_nothing("Jury Duty")
    assert reasons.category("Injury/Illness - Jury Duty") == "injury"


def test_no_reason_and_a_dash_say_nothing() -> None:
    reasons = seeded()
    for nothing in (None, "", "-", " - "):
        assert reasons.category(nothing) is None
        assert reasons.says_nothing(nothing)


def test_a_keyword_with_a_category_that_isnt_one_is_refused() -> None:
    with pytest.raises(ParserError, match='gives "rest" the category resting'):
        Reasons.of([("rest", "resting")])


def test_every_category_in_the_seed_file_is_one() -> None:
    with (REPO_ROOT / "database" / "seeds" / "ref.reason_keywords.csv").open(newline="") as file:
        assert {line["reason_category"] for line in csv.DictReader(file)} <= set(CATEGORIES)
