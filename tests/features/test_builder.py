"""The entry point: a game and a cutoff in, the game's context out."""

from collections.abc import Iterable
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path

import duckdb
import numpy as np
import pytest

from swish.common import Environment, FeaturesSettings, Paths, WrongEnvironmentError
from swish.db import visit
from swish.features import Context, FeatureError, Value, build_context, cache, queries, read_registry
from swish.features.builder import context_from, work_out_context
from swish.features.define import Asked
from swish.features.known import Known
from tests.features.helpers import (
    CELTICS,
    KNICKS,
    LAKERS,
    NUGGETS,
    add_game,
    batch,
    database,
    eastern,
    entry,
    one_value,
    plant,
    registry_with,
    repo_registry,
)

GAME = "0022500615"
GAME_DAY = date(2026, 1, 20)
AFTERNOON = eastern(GAME_DAY, 17)


@pytest.fixture
def paths(home: Path) -> Paths:
    """The Lakers at Denver on 20 January, their third game in four nights and the second of a
    back-to-back. Denver has had three days off."""
    paths = database(home)
    with batch(paths):
        add_game(paths, "0022500590", date(2026, 1, 16), CELTICS, NUGGETS)
        add_game(paths, "0022500601", date(2026, 1, 17), LAKERS, KNICKS)
        add_game(paths, "0022500610", date(2026, 1, 19), LAKERS, CELTICS)
        add_game(paths, GAME, GAME_DAY, LAKERS, NUGGETS, status="scheduled")
    return paths


def build(
    paths: Paths,
    settings: FeaturesSettings | None = None,
    game_id: str = GAME,
    cutoff: datetime = AFTERNOON,
    *,
    stage: int = 1,
    cached: bool = True,
) -> Context:
    registry = read_registry(settings or repo_registry())
    with visit(paths) as db:
        return build_context(db, paths, registry, game_id, cutoff, stage=stage, cached=cached)


def numbers(context: Context, feature: str, team_id: int | None = None) -> dict[str, float | None]:
    return {value.name: value.number for value in context.of(feature) if value.team_id == team_id}


# The frame.


def test_a_context_builds_twice_to_the_same_hash(paths: Paths) -> None:
    first = build(paths, cached=False)
    again = build(paths, cached=False)
    assert first.values and first == again and first.hash == again.hash
    assert len(first.hash) == 64

    # Read back from its file, it is the same context still.
    saved = build(paths)
    assert saved == first and saved.hash == first.hash


def test_a_context_says_which_game_cutoff_feature_set_and_stage_it_is_for(paths: Paths) -> None:
    context = build(paths)
    assert context.game.game_id == GAME and context.game.game_date == GAME_DAY
    assert (context.game.away_team_id, context.game.home_team_id) == (LAKERS, NUGGETS)
    assert context.cutoff == AFTERNOON and context.cutoff.utcoffset() == timedelta(0)
    assert context.feature_set_id == read_registry(repo_registry()).feature_set_id
    assert context.stage == 1

    # Each of them is in the hash.
    hashes = {
        context.hash,
        replace(context, cutoff=AFTERNOON + timedelta(seconds=1)).hash,
        replace(context, feature_set_id="fs_000000000000").hash,
        replace(context, stage=2).hash,
        replace(context, game=replace(context.game, game_id="0022500616")).hash,
        replace(context, values=context.values[1:]).hash,
    }
    assert len(hashes) == 6


def test_the_same_values_in_another_order_are_the_same_context(paths: Paths) -> None:
    def backwards(asked: Asked) -> Iterable[Value]:
        return [asked.value("number", 2.0, team_id=NUGGETS), asked.value("number", 1.0, team_id=LAKERS)]

    def forwards(asked: Asked) -> Iterable[Value]:
        return reversed(list(backwards(asked)))

    settings = registry_with({"A9": entry()})
    with pytest.MonkeyPatch.context() as patch:
        plant(patch, "A9", backwards)
        one = build(paths, settings, cached=False)
    with pytest.MonkeyPatch.context() as patch:
        plant(patch, "A9", forwards)
        other = build(paths, settings, cached=False)
    assert one.hash == other.hash
    # A context keeps its values in one order of its own: by feature, name, team and player.
    assert [value.team_id for value in one.of("A9")] == sorted([LAKERS, NUGGETS])


def test_a_feature_gets_the_values_of_the_ones_it_needs(
    paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    def doubled(asked: Asked) -> Iterable[Value]:
        assert set(asked.built) == {"G1"}
        for value in asked.built["G1"]:
            if value.name == "games_last_7_days" and value.number is not None:
                yield asked.value("twice", value.number * 2, team_id=value.team_id)

    plant(monkeypatch, "A9", doubled, needs=("G1",))
    context = build(paths, registry_with({"A9": entry()}))
    assert numbers(context, "A9", LAKERS) == {"twice": 4.0}


def test_a_feature_is_handed_its_own_entry_of_the_registry(
    paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    def tuned(asked: Asked) -> Iterable[Value]:
        assert asked.feature_id == "A9" and asked.game.game_id == GAME and asked.cutoff == AFTERNOON
        yield asked.value("margin", asked.tuned("margin"))
        yield asked.value("half_life", asked.settings.half_life_games, sample=asked.settings.k)

    plant(monkeypatch, "A9", tuned, tuned=("margin",))
    settings = registry_with({"A9": entry(tuned={"margin": 20.0}, half_life_games=15, k=150.0)})
    assert build(paths, settings).of("A9") == (
        Value("A9", "half_life", number=15.0, sample=150.0),
        Value("A9", "margin", number=20.0),
    )


def test_a_context_for_a_stage_holds_the_features_that_have_entered_by_then(
    paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    plant(monkeypatch, "A9", one_value())
    plant(monkeypatch, "H9", one_value())
    settings = registry_with({"A9": entry(stage=2), "H9": entry(stage=3)})
    # A3, A4, A6, B1, B3, B4, B12, C12 and P1 to P5 give a value only for a team with a player on
    # its roster, and this game's teams have none.
    # I3 gives none before a stint is loaded. B5, C11, C13 and F5 are dropped and aren't built. C1
    # to C10, D1 to D7, E1 and E2 enter at stage 2, where C1, C5 to C10, D4, D6, D7, E1 and E2 give
    # the league's numbers for the game, missing as they are, and D1, D2 and D5 the weight the
    # model gives a five's effects. B13, B8, B9 and E6 enter at stage 2 too, and give the rotation
    # model's numbers, and F1, F2, F3 and F8 with the weight the model gives them, as E3, E4 and E5 do
    # with the weight the draws use of them, and H1 with the weight the make draw uses of it. B11, G6
    # and G7 enter at stage 2 and give their values for any game. B14 enters at stage 2 and gives
    # nothing before a stint is loaded. E9 is dropped. D8, E7, E8, F6, F7, H3, H6 and H7 enter at
    # stage 3, where H6 gives the league's numbers for the game, missing as they are, H7 the rule its
    # heaves are under, F6 its slopes, F7 each team's possessions together and E8 the weight the makes
    # have for what the teams add. D8 gives its table alone for rosters with nobody on them, and E7
    # and H3 nothing before a chance is loaded.
    stage_3 = {"D8", "E7", "E8", "F6", "F7", "H3", "H6", "H7"}
    first = (
        set(repo_registry().features)
        - stage_3
        - {
            "H1",
            "B8",
            "B9",
            "B13",
            "C13",
            "C1",
            "C2",
            "C3",
            "C4",
            "C5",
            "C6",
            "C7",
            "C8",
            "C9",
            "C10",
            "C11",
            "D1",
            "D2",
            "D3",
            "D4",
            "D5",
            "D6",
            "D7",
            "E1",
            "E2",
            "E3",
            "E4",
            "E5",
            "E6",
            "F1",
            "F2",
            "F3",
            "F5",
            "F8",
            "G5",
            "B11",
            "B14",
            "E9",
            "G6",
            "G7",
            "A3",
            "A4",
            "A6",
            "B1",
            "B3",
            "B4",
            "B5",
            "B12",
            "C12",
            "I3",
            "P1",
            "P2",
            "P3",
            "P4",
            "P5",
        }
    )
    second = first | {
        "A9",
        "B8",
        "B9",
        "B13",
        "C1",
        "C5",
        "C6",
        "C7",
        "C8",
        "C9",
        "C10",
        "D1",
        "D2",
        "D4",
        "D5",
        "D6",
        "D7",
        "E1",
        "E2",
        "E3",
        "E4",
        "E5",
        "E6",
        "F1",
        "F2",
        "F3",
        "F8",
        "G5",
        "G6",
        "G7",
        "B11",
        "H1",
    }
    for stage, features in ((1, first), (2, second), (3, second | {"H9", "E8", "F6", "F7", "H6", "H7"})):
        context = build(paths, settings, stage=stage)
        assert {value.feature for value in context.values} == features and context.stage == stage
    with pytest.raises(FeatureError, match="There is no stage 4"):
        build(paths, settings, stage=4)


# What stops a build.


def test_a_feature_that_reads_a_view_it_does_not_declare_stops_the_build(
    paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    def reads_results(asked: Asked) -> Iterable[Value]:
        [(games,)] = asked.known.rows("SELECT count(*) FROM known_games")
        return [asked.value("games", games)]

    plant(monkeypatch, "A9", reads_results)
    with pytest.raises(
        FeatureError, match="A9 read known_games, which its entry in the registry doesn't list"
    ):
        build(paths, registry_with({"A9": entry(sources=["known_schedule"])}))
    assert numbers(build(paths, registry_with({"A9": entry(sources=["known_games"])})), "A9") == {
        "games": 3.0
    }


def test_a_feature_that_names_a_table_stops_the_build(paths: Paths, monkeypatch: pytest.MonkeyPatch) -> None:
    def reads_past_the_reader(asked: Asked) -> Iterable[Value]:
        [(games,)] = asked.known.rows("SELECT count(*) FROM core.games")
        return [asked.value("games", games)]

    plant(monkeypatch, "A9", reads_past_the_reader)
    with pytest.raises(FeatureError, match=r"names core\.games"):
        build(paths, registry_with({"A9": entry()}))


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), "12", True])
def test_a_value_that_is_not_a_finite_number_stops_the_build(
    paths: Paths, monkeypatch: pytest.MonkeyPatch, bad: object
) -> None:
    plant(monkeypatch, "A9", one_value(bad))  # type: ignore[arg-type]
    with pytest.raises(FeatureError, match="A number is a finite number"):
        build(paths, registry_with({"A9": entry()}))


def test_numbers_from_numpy_are_kept_as_plain_numbers(paths: Paths, monkeypatch: pytest.MonkeyPatch) -> None:
    def from_numpy(asked: Asked) -> Iterable[Value]:
        yield asked.value("a_rate", np.float64(0.25), sample=np.float32(8.0), team_id=np.int64(LAKERS))
        yield asked.value("a_count", np.int64(3), player_id=np.int32(2544))
        yield asked.value("minus_zero", -0.0)

    plant(monkeypatch, "A9", from_numpy)
    values = build(paths, registry_with({"A9": entry()})).of("A9")
    assert values == (
        Value("A9", "a_count", player_id=2544, number=3.0),
        Value("A9", "a_rate", team_id=LAKERS, number=0.25, sample=8.0),
        Value("A9", "minus_zero", number=0.0),
    )
    assert [type(value.number) for value in values] == [float, float, float]
    assert type(values[0].player_id) is int and type(values[1].team_id) is int
    assert str(values[2].number) == "0.0"


def test_an_id_that_is_not_whole_and_a_text_that_is_not_text_stop_the_build(
    paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = registry_with({"A9": entry()})
    plant(monkeypatch, "A9", lambda asked: [asked.value("number", 1.0, team_id=1610612747.0)])  # type: ignore[arg-type]
    with pytest.raises(FeatureError, match="An ID is whole"):
        build(paths, settings)
    plant(monkeypatch, "A9", lambda asked: [asked.value("report_at", text=AFTERNOON)])  # type: ignore[arg-type]
    with pytest.raises(FeatureError, match="Write a time or a date out as text"):
        build(paths, settings)


def test_a_tuned_number_the_code_did_not_list_stops_the_build(
    paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    plant(monkeypatch, "A9", lambda asked: [asked.value("margin", asked.tuned("margin"))])
    with pytest.raises(FeatureError, match="asks for the tuned number margin, which it didn't list"):
        build(paths, registry_with({"A9": entry()}))


def test_the_same_value_given_twice_stops_the_build(paths: Paths, monkeypatch: pytest.MonkeyPatch) -> None:
    plant(monkeypatch, "A9", lambda asked: [asked.value("number", 1.0), asked.value("number", 2.0)])
    with pytest.raises(FeatureError, match="A9 gave number twice"):
        build(paths, registry_with({"A9": entry()}))


def test_a_feature_cannot_give_another_features_values(paths: Paths, monkeypatch: pytest.MonkeyPatch) -> None:
    plant(monkeypatch, "A9", lambda asked: [Value("G1", "rest_days", team_id=LAKERS, number=9.0)])
    with pytest.raises(FeatureError, match="The code of A9 gave values of G1"):
        build(paths, registry_with({"A9": entry()}))


def test_a_game_is_projected_before_it_starts(paths: Paths) -> None:
    tip = eastern(GAME_DAY, 19, 30)
    assert build(paths, cutoff=tip - timedelta(seconds=1)).values
    for late in (tip, tip + timedelta(hours=3)):
        with pytest.raises(FeatureError, match="A game is projected before it starts"):
            build(paths, cutoff=late)


def test_a_game_the_schedule_lacks_and_a_cutoff_with_no_zone_are_refused(paths: Paths) -> None:
    with pytest.raises(FeatureError, match="The schedule has no game 0029999999"):
        build(paths, game_id="0029999999")
    with pytest.raises(FeatureError, match="has no time zone"):
        build(paths, cutoff=datetime(2026, 1, 20, 17))


# The cache.


def test_a_built_context_is_read_back_until_it_is_built_afresh(
    paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = registry_with({"A9": entry()})
    plant(monkeypatch, "A9", one_value(1.0))
    assert numbers(build(paths, settings), "A9") == {"number": 1.0}

    # The code now gives another number, which a person marks by raising the feature's version. Until
    # then the saved file stands.
    plant(monkeypatch, "A9", one_value(2.0))
    assert numbers(build(paths, settings), "A9") == {"number": 1.0}
    assert numbers(build(paths, settings, cached=False), "A9") == {"number": 2.0}
    assert numbers(build(paths, settings), "A9") == {"number": 2.0}
    assert numbers(build(paths, registry_with({"A9": entry(version=2)})), "A9") == {"number": 2.0}


def test_a_context_can_be_worked_out_with_no_file_read_or_written(paths: Paths) -> None:
    # The leak check builds on a scratch copy. What it builds must never be saved as the database's.
    registry = read_registry(repo_registry())
    with visit(paths) as db:
        worked_out = work_out_context(db, registry, GAME, AFTERNOON)
    assert not any(paths.features.rglob("*.parquet"))
    assert worked_out == build(paths)
    with visit(paths) as db, pytest.raises(FeatureError, match="at or after the tip"):
        work_out_context(db, registry, GAME, eastern(GAME_DAY, 20))


def test_through_one_reader_a_feature_of_a_game_is_worked_out_once_for_each_tuning(
    paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    add_game(paths, "0022500616", GAME_DAY, KNICKS, CELTICS, status="scheduled")
    worked: list[tuple[str, float | None]] = []

    def counted(asked: Asked) -> Iterable[Value]:
        worked.append((asked.game.game_id, asked.settings.k))
        return [asked.value("k", asked.settings.k)]

    plant(monkeypatch, "A9", counted)
    one = read_registry(registry_with({"A9": entry(k=10.0)}))
    other = read_registry(registry_with({"A9": entry(k=20.0)}))
    with visit(paths) as db:
        with Known(db, AFTERNOON) as known:
            first = context_from(known, one, GAME)
            assert context_from(known, one, GAME) == first
            assert worked == [(GAME, 10.0)]
            # Another tuning, and another game, are other work.
            assert context_from(known, other, GAME).of("A9") == (Value("A9", "k", number=20.0),)
            context_from(known, one, "0022500616")
            assert worked == [(GAME, 10.0), (GAME, 20.0), ("0022500616", 10.0)]
            # The first registry's context still has its own values.
            assert context_from(known, one, GAME).of("A9") == (Value("A9", "k", number=10.0),)
        # Nothing is carried to the next reader.
        with Known(db, AFTERNOON) as again:
            assert context_from(again, one, GAME) == first
    assert len(worked) == 4


def test_each_game_cutoff_feature_set_and_stage_has_a_file_of_its_own(paths: Paths) -> None:
    add_game(paths, "0022500616", GAME_DAY, KNICKS, CELTICS, status="scheduled")
    one = build(paths)
    build(paths, cutoff=eastern(GAME_DAY, 10))
    build(paths, stage=2)
    build(paths, game_id="0022500616")
    folder = paths.feature_set_folder(one.feature_set_id)
    assert sorted(file.relative_to(folder).as_posix() for file in folder.rglob("*.parquet")) == [
        "2025/0022500615/20260120T150000Z.stage1.parquet",
        "2025/0022500615/20260120T220000Z.stage1.parquet",
        "2025/0022500615/20260120T220000Z.stage2.parquet",
        "2025/0022500616/20260120T220000Z.stage1.parquet",
    ]
    assert not list(folder.rglob("*.tmp"))


def test_the_files_of_many_games_read_as_one_table(paths: Paths, monkeypatch: pytest.MonkeyPatch) -> None:
    def kinds(asked: Asked) -> Iterable[Value]:
        yield asked.value("a_word", text="questionable", player_id=2544, team_id=LAKERS)
        yield asked.value("a_rate", 0.375, sample=41.5, player_id=2544)
        yield asked.value("nothing_to_say", team_id=NUGGETS)

    plant(monkeypatch, "A9", kinds)
    settings = registry_with({"A9": entry()})
    add_game(paths, "0022500616", GAME_DAY, KNICKS, CELTICS, status="scheduled")
    first, second = build(paths, settings), build(paths, settings, game_id="0022500616")

    files = str(paths.feature_set_folder(first.feature_set_id) / "*" / "*" / "*.parquet")
    with duckdb.connect() as scratch:
        scratch.execute(queries.SET_UTC)
        table = scratch.execute(
            "SELECT * FROM read_parquet(?) WHERE feature = 'A9' ORDER BY game_id, name", [files]
        ).fetchall()
    assert table[:3] == [
        (GAME, AFTERNOON, "A9", "a_rate", None, 2544, 0.375, None, 41.5),
        (GAME, AFTERNOON, "A9", "a_word", LAKERS, 2544, None, "questionable", None),
        (GAME, AFTERNOON, "A9", "nothing_to_say", NUGGETS, None, None, None, None),
    ]
    assert [row[0] for row in table[3:]] == ["0022500616"] * 3
    # Every kind of value comes back from its file as it went in.
    assert build(paths, settings) == first and build(paths, settings).hash == first.hash
    assert second.hash != first.hash


def test_a_context_with_no_values_is_saved_and_read_back(paths: Paths) -> None:
    settings = registry_with({}, keep=False)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("swish.features.define._DEFINED", {})
        empty = build(paths, settings)
        assert empty.values == () and build(paths, settings) == empty


def test_the_cache_is_written_only_below_this_environments_data(paths: Paths) -> None:
    context = build(paths)
    with pytest.raises(WrongEnvironmentError):
        cache.write(paths.for_reading(Environment.LIVE), context)


# G1, rest.


def test_rest_is_each_teams_days_off_and_its_games_of_the_days_before(paths: Paths) -> None:
    context = build(paths)
    assert numbers(context, "G1", LAKERS) == {
        "rest_days": 1.0,
        "is_back_to_back": 1.0,
        "is_three_in_four": 1.0,
        "games_last_7_days": 2.0,
    }
    assert numbers(context, "G1", NUGGETS) == {
        "rest_days": 4.0,
        "is_back_to_back": 0.0,
        "is_three_in_four": 0.0,
        "games_last_7_days": 1.0,
    }
    assert len(context.of("G1")) == 8 and all(value.player_id is None for value in context.values)


def test_a_teams_first_game_of_a_season_has_no_rest_to_give(home: Path) -> None:
    paths = database(home)
    add_game(paths, "0022400999", date(2025, 4, 13), LAKERS, NUGGETS, season=2024)
    add_game(paths, "0022500001", date(2025, 10, 21), LAKERS, NUGGETS, status="scheduled")
    context = build(paths, game_id="0022500001", cutoff=eastern(date(2025, 10, 21), 17))
    # Missing, and not zero: last season's final game is not the game before.
    assert numbers(context, "G1", LAKERS) == {
        "rest_days": None,
        "is_back_to_back": None,
        "is_three_in_four": 0.0,
        "games_last_7_days": 0.0,
    }


def test_a_postponed_game_is_not_a_game_played(paths: Paths) -> None:
    with visit(paths) as db:
        db.execute(
            "UPDATE core.games SET status = 'postponed', home_score = NULL WHERE game_id = '0022500610'"
        )
    from swish.parsers.builders import schedule_context

    schedule_context.build(paths)
    assert numbers(build(paths), "G1", LAKERS) == {
        "rest_days": 3.0,
        "is_back_to_back": 0.0,
        "is_three_in_four": 0.0,
        "games_last_7_days": 1.0,
    }


def test_a_game_postponed_last_night_still_counts_until_the_morning(paths: Paths) -> None:
    with visit(paths) as db:
        db.execute(
            "UPDATE core.games SET status = 'postponed', home_score = NULL WHERE game_id = '0022500610'"
        )
    from swish.parsers.builders import schedule_context

    schedule_context.build(paths)
    # At 5:00 AM the results of the 19th aren't in, so nobody knows that game wasn't played. The
    # team's rest and its count of games agree: the second night, and the third game in four.
    assert numbers(build(paths, cutoff=eastern(GAME_DAY, 5)), "G1", LAKERS) == {
        "rest_days": 1.0,
        "is_back_to_back": 1.0,
        "is_three_in_four": 1.0,
        "games_last_7_days": 2.0,
    }


def test_rest_counts_the_seven_days_before_and_not_an_eighth(home: Path) -> None:
    paths = database(home)
    add_game(paths, "0022500500", date(2026, 1, 12), LAKERS, KNICKS)
    add_game(paths, "0022500510", date(2026, 1, 13), LAKERS, CELTICS)
    add_game(paths, "0022500560", date(2026, 1, 17), LAKERS, KNICKS)
    add_game(paths, GAME, GAME_DAY, LAKERS, NUGGETS, status="scheduled")
    # 13 January is seven days before, and 12 January eight. 17 January is three days before, so it
    # is one game in the three days before and not the two that make a third in four nights.
    assert numbers(build(paths), "G1", LAKERS) == {
        "rest_days": 3.0,
        "is_back_to_back": 0.0,
        "is_three_in_four": 0.0,
        "games_last_7_days": 2.0,
    }
