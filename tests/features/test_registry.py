"""The registry: every feature declared once, held against the code, and the feature set it makes."""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from swish.common import Environment, FeaturesSettings, SettingsError
from swish.common.settings import load_settings
from swish.db import visit
from swish.features import FeatureError, feature_set_id, queries, read_registry, record_feature_set
from swish.features.context import OVERRIDE_FEATURES
from swish.features.define import defined, feature
from tests.features.helpers import database, entry, one_value, plant, registry_with, repo_registry
from tests.helpers import copy_component_settings, make_paths

# The registry.


def test_the_repositorys_registry_and_the_code_agree() -> None:
    registry = read_registry(repo_registry())
    # Every feature the code defines is declared, and every one the registry hasn't dropped is built.
    assert set(repo_registry().features) == set(defined())
    dropped = {
        feature_id for feature_id, entry in repo_registry().features.items() if entry.status == "dropped"
    }
    assert {declared.feature_id for declared in registry.features} == set(defined()) - dropped
    assert registry.feature_set_id == feature_set_id(repo_registry())
    assert registry.feature_set_id.startswith("fs_") and len(registry.feature_set_id) == 15


# The views rest (G1) reads, as its entry lists them.
SCHEDULE = '["known_schedule", "known_team_schedule", "known_games", "known_team_games"]'


def problems(home: Path, change: str) -> list[str]:
    """What the settings loader says of the repository's registry file with one line of an entry changed."""
    paths = make_paths(home, Environment.DEV)
    copy_component_settings(paths)
    file = paths.config_dir / "features.toml"
    old, new = change.split(" -> ")
    assert old in file.read_text()
    file.write_text(file.read_text().replace(old, new))
    with pytest.raises(SettingsError) as caught:
        load_settings(paths)
    return caught.value.problems


def test_a_mistyped_key_in_an_entry_stops_the_program_when_it_starts(home: Path) -> None:
    [problem] = problems(home, 'name = "Rest" -> windw = "Current"\nname = "Rest"')
    assert "features.toml: unknown setting features.G1.windw." in problem


@pytest.mark.parametrize(
    ("change", "where"),
    [
        ("stage = 1 -> stage = 4", "features.G1.stage"),
        ('models = ["baseline", "context"] -> models = ["baseline", "contxt"]', "features.G1.models.1"),
        (f'sources = {SCHEDULE} -> sources = ["core.team_games"]', "features.G1.sources.0"),
        (f"sources = {SCHEDULE} -> sources = []", "features.G1.sources"),
        ("[features.G1] -> [features.Z1]", "features.Z1"),
        ('name = "Rest" -> name = "Rest"\nhalf_life_games = 0', "features.G1.half_life_games"),
        ('name = "Rest" -> name = "Rest"\nstatus = "keep"', "features.G1.status"),
        ('name = "Home court" -> name = "Home court"\nversion = "2"', "features.G4.version"),
    ],
)
def test_an_entry_with_a_value_that_cannot_be_right_stops_the_program(
    home: Path, change: str, where: str
) -> None:
    assert any(where in problem for problem in problems(home, change))


def test_a_feature_declared_with_no_code_stops_the_builder() -> None:
    with pytest.raises(FeatureError, match=r"A9 is declared, and swish\.features has no code for it"):
        read_registry(registry_with({"A9": entry()}))


def test_code_with_no_entry_stops_the_builder(monkeypatch: pytest.MonkeyPatch) -> None:
    plant(monkeypatch, "A9", one_value())
    with pytest.raises(FeatureError, match=r"A9 has code in swish\.features and no entry"):
        read_registry(repo_registry())


def test_a_source_the_reader_does_not_have_stops_the_builder(monkeypatch: pytest.MonkeyPatch) -> None:
    plant(monkeypatch, "A9", one_value())
    with pytest.raises(FeatureError, match="A9 lists the source known_odds, which the reader doesn't have"):
        read_registry(registry_with({"A9": entry(sources=["known_odds"])}))


def test_a_tuned_number_only_one_side_has_stops_the_builder(monkeypatch: pytest.MonkeyPatch) -> None:
    plant(monkeypatch, "A9", one_value(), tuned=("margin", "minutes_left"))
    with pytest.raises(FeatureError) as caught:
        read_registry(registry_with({"A9": entry(tuned={"margin": 20.0, "minuts_left": 8.0})}))
    assert str(caught.value).splitlines() == [
        "config/features.toml: A9: its code asks for the tuned number minutes_left, which its entry lacks.",
        "config/features.toml: A9: its entry has the tuned number minuts_left, which its code never "
        "asks for.",
    ]


def test_a_feature_is_built_after_the_ones_it_needs(monkeypatch: pytest.MonkeyPatch) -> None:
    plant(monkeypatch, "A9", one_value(), needs=("P9",))
    plant(monkeypatch, "P9", one_value(), needs=("H9",))
    plant(monkeypatch, "H9", one_value())
    registry = read_registry(registry_with({name: entry() for name in ("A9", "H9", "P9")}))
    order = [declared.feature_id for declared in registry.features]
    # A9 waits for P9, which waits for H9.
    assert [name for name in order if name in ("A9", "H9", "P9")] == ["H9", "P9", "A9"]
    # A feature that waits for nothing keeps the catalog's order. A2 waits for A4, B3 for B4, and C12
    # for P1, P2, P4 and P5.
    assert order.index("A4") < order.index("A2") and order.index("B4") < order.index("B3")
    assert all(order.index(needed) < order.index("C12") for needed in ("P1", "P2", "P4", "P5"))
    others = [name for name in order if name not in ("A9", "A2", "B3", "C12")]
    assert others == sorted(others, key=lambda name: (name[0], int(name[1:]))) and "G1" in others


def test_no_feature_is_built_from_what_the_user_entered_by_hand() -> None:
    """A shadow run leaves the overrides out by dropping the values of A6 and B12 from the context
    (``Context.without_overrides``), which is right only while no other feature has them in it."""
    assert set(defined()) >= OVERRIDE_FEATURES
    for feature_id, definition in defined().items():
        assert not OVERRIDE_FEATURES & set(definition.needs), feature_id
    readers = {
        name
        for name, statement in vars(queries).items()
        if isinstance(statement, str) and "known_overrides" in statement
    }
    # The last is the view itself as a what-if run's reader has it, with the drafts in it.
    assert readers == {
        "AVAILABILITY_OVERRIDES", "MINUTES_OVERRIDES", "STARTER_OVERRIDES", "DRAFTED_OVERRIDES",
    }  # fmt: skip


def test_a_feature_that_needs_one_it_cannot_have_stops_the_builder(monkeypatch: pytest.MonkeyPatch) -> None:
    plant(monkeypatch, "A9", one_value(), needs=("B99",))
    with pytest.raises(FeatureError, match="A9 needs B99, which isn't declared or was dropped"):
        read_registry(registry_with({"A9": entry()}))

    plant(monkeypatch, "B99", one_value())
    with pytest.raises(FeatureError, match="A9 needs B99, which isn't declared or was dropped"):
        read_registry(registry_with({"A9": entry(), "B99": entry(status="dropped")}))
    with pytest.raises(
        FeatureError, match="A9 enters at stage 1 and needs B99, which enters only at stage 2"
    ):
        read_registry(registry_with({"A9": entry(), "B99": entry(stage=2)}))

    plant(monkeypatch, "B99", one_value(), needs=("A9",))
    with pytest.raises(FeatureError, match="need each other in a circle"):
        read_registry(registry_with({"A9": entry(), "B99": entry()}))


def test_a_dropped_feature_stays_declared_and_is_not_built() -> None:
    # Its code may be gone too: nothing is held against it.
    registry = read_registry(registry_with({"A9": entry(status="dropped")}))
    built = [declared.feature_id for declared in registry.features]
    assert "A9" not in built and built == [
        declared.feature_id for declared in read_registry(repo_registry()).features
    ]


def test_two_functions_cannot_be_the_code_of_one_feature() -> None:
    with pytest.raises(FeatureError, match="Two functions say they are the code of G1"):
        feature("G1")(one_value())


# The feature set.


def only(**change: object) -> FeaturesSettings:
    return registry_with({"A9": entry(**change)}, keep=False)


def test_a_change_that_can_change_a_value_makes_a_new_feature_set() -> None:
    first = feature_set_id(only())
    changed = [
        only(version=2),
        only(stage=2),
        only(half_life_games=20),
        only(k=150.0),
        only(tuned={"margin": 20.0}),
        only(status="dropped"),
        registry_with({"A9": entry(), "B99": entry()}, keep=False),
        registry_with({"B99": entry()}, keep=False),
    ]
    ids = [feature_set_id(settings) for settings in changed]
    assert first not in ids and len(set(ids)) == len(ids)
    assert feature_set_id(only(half_life_games=20)) != feature_set_id(only(half_life_games=40))
    assert feature_set_id(only(tuned={"margin": 20.0})) != feature_set_id(only(tuned={"margin": 21.0}))


def test_a_change_of_words_keeps_the_feature_set() -> None:
    first = feature_set_id(only())
    same = [
        only(name="Another name"),
        only(definition="Said better."),
        only(purpose="Said better."),
        only(window="Two seasons"),
        only(prior="The league rate"),
        only(sources=["known_games"]),
        only(models=["minutes"]),
        only(status="kept"),
        FeaturesSettings(description="Another description.", features=only().features),
    ]
    assert {feature_set_id(settings) for settings in same} == {first}
    # Nor does the order the file lists its features in.
    both = {"A9": entry(), "B99": entry(version=3)}
    assert feature_set_id(registry_with(both, keep=False)) == feature_set_id(
        registry_with(dict(reversed(both.items())), keep=False)
    )


def test_a_feature_set_is_written_down_once(home: Path) -> None:
    paths = database(home)
    registry = read_registry(repo_registry())
    first, later = datetime(2026, 12, 5, 15, tzinfo=UTC), datetime(2026, 12, 6, 15, tzinfo=UTC)
    with visit(paths) as db:
        record_feature_set(db, paths, registry, "abc123", first)
        record_feature_set(db, paths, registry, "def456", later)
        assert db.execute("SELECT * FROM model.feature_sets").fetchall() == [
            (
                registry.feature_set_id,
                "abc123",
                repo_registry().description,
                f"features/{registry.feature_set_id}",
                first,
            )
        ]
