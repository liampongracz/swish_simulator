"""One rule for which overrides apply. ``api.overrides_asof`` is what the scheduler, the overrides and
the UI read, and the feature builder has the rule in its own statements, A6 and B12, over the views that
hold it to its cutoff. These tests put the same rows before both and ask for the same answer."""

import random
from collections.abc import Iterator
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import duckdb
import pytest

from swish.common import Paths
from swish.db import visit
from swish.features import queries
from swish.features.known import Known
from swish.features.minutes import MOST_MINUTES
from tests.features.helpers import (
    CELTICS,
    KNICKS,
    LAKERS,
    NUGGETS,
    add_game,
    add_lineup_row,
    add_override,
    add_roster_spell,
    batch,
    database,
    eastern,
)

DAY = date(2025, 12, 5)
GAME, OTHER_GAME = "0022500401", "0022500402"
HOME_TEAM, AWAY_TEAM = CELTICS, KNICKS
TIP = eastern(DAY, 19, 30)
JOINED = eastern(date(2025, 10, 1), 12)
# Two rosters of four, a player of another team and one on no roster.
HOME, AWAY = (11, 12, 13, 14), (21, 22, 23, 24)
ELSEWHERE, NOBODY = 31, 99
KINDS = ("availability", "minutes_cap", "minutes_target", "starter")
WEEK_ON = eastern(date(2025, 12, 12), 12)


@pytest.fixture
def paths(home: Path) -> Paths:
    paths = database(home)
    with batch(paths):
        add_game(paths, GAME, DAY, AWAY_TEAM, HOME_TEAM, status="scheduled")
        add_game(paths, OTHER_GAME, DAY, NUGGETS, LAKERS, status="scheduled")
        for team, players in ((HOME_TEAM, HOME), (AWAY_TEAM, AWAY), (LAKERS, (ELSEWHERE,))):
            for player_id in players:
                add_roster_spell(paths, player_id, team, JOINED)
    return paths


def by_the_features(db: duckdb.DuckDBPyConnection, game_id: str, cutoff: datetime) -> list[tuple[Any, ...]]:
    """What A6 and B12 would be given at the cutoff: the team, the player, the type, the value and
    whether a posted lineup has overtaken it."""
    with Known(db, cutoff) as known:
        chances = known.rows(queries.AVAILABILITY_OVERRIDES, [game_id])
        minutes = known.rows(queries.MINUTES_OVERRIDES, [game_id, MOST_MINUTES])
        starts = known.rows(queries.STARTER_OVERRIDES, [game_id])
    return sorted(
        [(team, player, "availability", value, overtaken) for team, player, value, overtaken in chances]
        + [(team, player, kind, value, False) for team, player, kind, value in minutes]
        + [(team, player, "starter", value, overtaken) for team, player, value, overtaken in starts]
    )


def by_the_macro(db: duckdb.DuckDBPyConnection, game_id: str, cutoff: datetime) -> list[tuple[Any, ...]]:
    return sorted(
        db.execute(
            """
            SELECT team_id, player_id, override_type, value, is_overtaken
            FROM api.overrides_asof(?, ?)
            WHERE override_type IN ('availability', 'minutes_cap', 'minutes_target', 'starter')
            """,
            [game_id, cutoff],
        ).fetchall()
    )


def at_each(paths: Paths, *cutoffs: datetime, game_id: str = GAME) -> Iterator[list[tuple[Any, ...]]]:
    """The answer at each cutoff, once the two agree on it."""
    with visit(paths) as db:
        for cutoff in cutoffs:
            found = by_the_macro(db, game_id, cutoff)
            assert found == by_the_features(db, game_id, cutoff), cutoff
            yield found


def values(rows: list[tuple[Any, ...]]) -> dict[tuple[int, str], float]:
    return {(player, kind): value for _, player, kind, value, _ in rows}


def test_an_entry_for_the_game_outranks_one_until_a_date_and_the_later_of_two_alike_stands(
    paths: Paths,
) -> None:
    add_override(paths, eastern(DAY, 9), 11, 0.2, game_id=GAME, expires_at=TIP)
    add_override(paths, eastern(DAY, 11), 11, 0.4, game_id=GAME, expires_at=TIP)
    add_override(paths, eastern(DAY, 12), 11, 0.9, expires_at=WEEK_ON)
    add_override(paths, eastern(DAY, 9), 21, 20.0, expires_at=WEEK_ON, kind="minutes_cap")
    add_override(paths, eastern(DAY, 11), 21, 24.0, game_id=GAME, expires_at=TIP, kind="minutes_cap")
    add_override(paths, eastern(DAY, 12), 21, 30.0, game_id=GAME, expires_at=TIP, kind="minutes_target")
    nine, noon, evening = at_each(paths, eastern(DAY, 10), eastern(DAY, 12), eastern(DAY, 17))
    assert values(nine) == {(11, "availability"): 0.2, (21, "minutes_cap"): 20.0}
    assert values(noon)[11, "availability"] == 0.4 and values(noon)[21, "minutes_cap"] == 24.0
    assert values(evening) == {
        (11, "availability"): 0.4,
        (21, "minutes_cap"): 24.0,
        (21, "minutes_target"): 30.0,
    }


def test_two_entries_of_one_moment_go_to_the_later_id(paths: Paths) -> None:
    add_override(paths, eastern(DAY, 9), 11, 0.2, game_id=GAME, expires_at=TIP)
    add_override(paths, eastern(DAY, 9), 11, 0.7, game_id=GAME, expires_at=TIP)
    [found] = at_each(paths, eastern(DAY, 17))
    assert values(found) == {(11, "availability"): 0.7}


def test_a_withdrawn_entry_is_seen_before_it_was_withdrawn_and_uncovers_the_one_under_it(
    paths: Paths,
) -> None:
    add_override(paths, eastern(DAY, 9), 11, 0.5, expires_at=WEEK_ON)
    add_override(
        paths, eastern(DAY, 11), 11, 0.0, game_id=GAME, expires_at=TIP, withdrawn_at=eastern(DAY, 14)
    )
    before, at_the_moment, after = at_each(paths, eastern(DAY, 13, 59), eastern(DAY, 14), eastern(DAY, 17))
    assert values(before) == {(11, "availability"): 0.0}
    assert values(at_the_moment) == values(after) == {(11, "availability"): 0.5}


def test_an_entry_that_expires_before_the_cutoff_or_before_the_tip_does_not_apply(paths: Paths) -> None:
    entered = eastern(DAY, 9)
    # One is over by the cutoff. One is still open then, and over before the tip. One ends at the tip.
    add_override(paths, entered, 11, 0.1, expires_at=eastern(DAY, 12))
    add_override(paths, entered, 12, 0.2, expires_at=eastern(DAY, 18))
    add_override(paths, entered, 13, 0.3, expires_at=TIP)
    # An entry that names the game counts for as long as it hasn't expired.
    add_override(paths, entered, 14, 0.4, game_id=GAME, expires_at=eastern(DAY, 18))
    five, seven = at_each(paths, eastern(DAY, 17), eastern(DAY, 19))
    assert values(five) == {(13, "availability"): 0.3, (14, "availability"): 0.4}
    assert values(seven) == {(13, "availability"): 0.3}


def test_a_draft_another_game_another_team_and_a_player_on_no_roster_give_nothing(paths: Paths) -> None:
    entered = eastern(DAY, 9)
    add_override(paths, entered, 11, 0.0, game_id=GAME, expires_at=TIP, draft=True)
    add_override(paths, entered, 12, 0.0, game_id=OTHER_GAME, expires_at=TIP)
    add_override(paths, entered, ELSEWHERE, 0.0, game_id=GAME, expires_at=TIP)
    add_override(paths, entered, ELSEWHERE, 0.3, expires_at=WEEK_ON)
    add_override(paths, entered, NOBODY, 0.0, game_id=GAME, expires_at=TIP)
    [here] = at_each(paths, eastern(DAY, 17))
    assert here == []
    [there] = at_each(paths, eastern(DAY, 17), game_id=OTHER_GAME)
    assert values(there) == {(ELSEWHERE, "availability"): 0.3}


def test_a_player_is_covered_with_the_team_he_was_on_at_the_cutoff(paths: Paths) -> None:
    # Traded at noon on the day of the game from the Lakers, who play in the other one.
    with batch(paths):
        add_roster_spell(paths, 41, LAKERS, JOINED, eastern(DAY, 12))
        add_roster_spell(paths, 41, HOME_TEAM, eastern(DAY, 12))
        add_override(paths, eastern(DAY, 9), 41, 18.0, expires_at=WEEK_ON, kind="minutes_cap")
    ten, two = at_each(paths, eastern(DAY, 10), eastern(DAY, 14))
    assert ten == [] and two == [(HOME_TEAM, 41, "minutes_cap", 18.0, False)]
    ten, two = at_each(paths, eastern(DAY, 10), eastern(DAY, 14), game_id=OTHER_GAME)
    assert ten == [(LAKERS, 41, "minutes_cap", 18.0, False)] and two == []


@pytest.mark.parametrize(
    ("kind", "good", "bad"),
    [
        ("availability", 1.0, 1.01),
        ("availability", 0.0, -0.1),
        ("minutes_cap", 48.0, 48.5),
        ("minutes_cap", 12.0, 0.0),
        ("minutes_target", 30.0, -5.0),
        ("minutes_target", 30.0, None),
        ("starter", 1.0, 0.5),
        ("starter", 0.0, 2.0),
        ("starter", 1.0, None),
    ],
)
def test_a_value_out_of_range_is_passed_over_and_the_entry_before_it_stands(
    paths: Paths, kind: str, good: float, bad: float | None
) -> None:
    add_override(paths, eastern(DAY, 9), 11, good, game_id=GAME, expires_at=TIP, kind=kind)
    add_override(paths, eastern(DAY, 10), 11, bad, game_id=GAME, expires_at=TIP, kind=kind)
    [found] = at_each(paths, eastern(DAY, 17))
    assert values(found) == {(11, kind): good}


def test_a_posted_lineup_that_changes_its_word_overtakes_a_chance_and_no_minutes(paths: Paths) -> None:
    morning, entered, evening = eastern(DAY, 9), eastern(DAY, 14), eastern(DAY, 18, 45)
    for player_id in (11, 12, 13):
        add_lineup_row(paths, morning, GAME, HOME_TEAM, player_id, starter=True)
        add_override(paths, entered, player_id, 0.3, game_id=GAME, expires_at=TIP)
    add_override(paths, entered, 11, 24.0, game_id=GAME, expires_at=TIP, kind="minutes_cap")
    # The file comes to say 11 is out, says nothing new of 12, and has 13 in a confirmed five.
    add_lineup_row(paths, evening, GAME, HOME_TEAM, 11, starter=False, active=False)
    add_lineup_row(paths, evening, GAME, HOME_TEAM, 12, starter=True)
    add_lineup_row(paths, evening, GAME, HOME_TEAM, 13, "confirmed", starter=True)
    # What a game was played with is known only from its tip, and is no posted lineup.
    add_lineup_row(paths, eastern(DAY, 15), GAME, HOME_TEAM, 12, "actual", starter=True, active=True)
    five, seven = at_each(paths, eastern(DAY, 17), eastern(DAY, 19))
    assert not any(overtaken for *_, overtaken in five)
    assert {(player, kind): overtaken for _, player, kind, _, overtaken in seven} == {
        (11, "availability"): True,
        (11, "minutes_cap"): False,
        (12, "availability"): False,
        (13, "availability"): True,
    }


def test_a_five_confirmed_or_changed_after_the_entry_overtakes_whoever_it_was_said_of(paths: Paths) -> None:
    def post(at: datetime, team_id: int, kind: str, five: tuple[int, ...]) -> None:
        for player_id in HOME if team_id == HOME_TEAM else AWAY:
            add_lineup_row(paths, at, GAME, team_id, player_id, kind, starter=player_id in five, active=True)

    def starts(at: datetime, player_id: int, value: float) -> None:
        add_override(paths, at, player_id, value, game_id=GAME, expires_at=TIP, kind="starter")

    post(eastern(DAY, 9), HOME_TEAM, "expected", (11, 12))
    post(eastern(DAY, 9), AWAY_TEAM, "expected", (21, 22))
    # Two of the home team before it confirms, one the five has and one it leaves on the bench. An
    # expected five that changes settles nothing.
    starts(eastern(DAY, 14), 11, 0.0)
    starts(eastern(DAY, 14), 13, 1.0)
    post(eastern(DAY, 18), HOME_TEAM, "expected", (11, 14))
    post(eastern(DAY, 19, 8), HOME_TEAM, "confirmed", (11, 12))
    # One after it, which a version that says the same again leaves standing.
    starts(eastern(DAY, 19, 10), 14, 1.0)
    post(eastern(DAY, 19, 12), HOME_TEAM, "confirmed", (11, 12))
    # The visitors never confirm theirs.
    starts(eastern(DAY, 14), 23, 1.0)
    before, confirmed, again = at_each(paths, eastern(DAY, 18, 30), eastern(DAY, 19, 9), eastern(DAY, 19, 13))
    assert [row[-1] for row in before] == [False] * 3
    assert {player: gone for _, player, _, _, gone in confirmed} == {11: True, 13: True, 23: False}
    assert {player: gone for _, player, _, _, gone in again} == {11: True, 13: True, 14: False, 23: False}
    # A late scratch changes the five it confirmed, and that settles the places afresh.
    post(eastern(DAY, 19, 15), HOME_TEAM, "confirmed", (11, 13))
    [changed] = at_each(paths, eastern(DAY, 19, 16))
    assert {player: gone for _, player, _, _, gone in changed} == {11: True, 13: True, 14: True, 23: False}


def test_any_rows_give_both_the_same_answer(paths: Paths) -> None:
    """Three hundred entries and sixty lineup rows made at random, read at a dozen cutoffs. What is
    written above by hand covers each rule alone. This covers the rules together."""
    draw = random.Random(20251205)
    players = (*HOME, *AWAY, ELSEWHERE, NOBODY)
    start = eastern(DAY, 6)

    def moment(hours: float = 16.0) -> datetime:
        # On the minute, so that many moments fall together.
        return start + timedelta(minutes=draw.randrange(0, int(hours * 60), 15))

    with batch(paths):
        for _ in range(300):
            kind = draw.choice(KINDS)
            in_range = {"availability": [0.0, 0.25, 1.0], "starter": [0.0, 1.0, 1.0]}.get(
                kind, [0.5, 24.0, 48.0]
            )
            entered = moment()
            game_id = draw.choice([GAME, GAME, OTHER_GAME, None])
            add_override(
                paths,
                entered,
                draw.choice(players),
                draw.choice([*in_range, *in_range, -1.0, 60.0, None]),
                game_id=game_id,
                expires_at=draw.choice([TIP, TIP, WEEK_ON, entered + timedelta(hours=draw.randrange(1, 9))]),
                withdrawn_at=draw.choice(
                    [None, None, entered + timedelta(minutes=draw.randrange(0, 600, 15))]
                ),
                kind=kind,
                draft=draw.random() < 0.1,
            )
        for player_id in (*HOME, *AWAY):
            for known_at in sorted({moment() for _ in range(8)}):
                add_lineup_row(
                    paths, known_at, GAME, HOME_TEAM if player_id in HOME else AWAY_TEAM, player_id,
                    draw.choice(["expected", "confirmed"]), starter=draw.choice([True, False, None]),
                    active=draw.choice([True, False, None]),
                )  # fmt: skip
    cutoffs = [start + timedelta(minutes=75 * step) for step in range(12)]
    here = list(at_each(paths, *cutoffs))
    there = list(at_each(paths, *cutoffs, game_id=OTHER_GAME))
    # Enough of each kind of answer for the comparison to say something.
    assert sum(len(rows) for rows in here) > 100 and any(there)
    assert {overtaken for rows in here for *_, overtaken in rows} == {True, False}


# What only the macro gives.


def rows_of(paths: Paths, cutoff: datetime, game_id: str = GAME) -> list[dict[str, Any]]:
    with visit(paths) as db:
        found = db.execute("SELECT * FROM api.overrides_asof(?, ?) ORDER BY override_id", [game_id, cutoff])
        names = [column[0] for column in found.description]
        return [dict(zip(names, row, strict=True)) for row in found.fetchall()]


def test_a_note_is_given_for_a_player_or_a_team_and_changes_no_model(paths: Paths) -> None:
    entered = eastern(DAY, 9)
    add_override(paths, entered, 11, None, text="Sore knee.", game_id=GAME, expires_at=TIP, kind="note")
    add_override(paths, entered, 11, 0.5, game_id=GAME, expires_at=TIP)
    add_override(paths, entered, None, None, team_id=HOME_TEAM, text="Rest.", expires_at=WEEK_ON, kind="note")
    add_override(paths, entered, None, None, team_id=AWAY_TEAM, text="Late.", game_id=GAME, expires_at=TIP,
                 kind="note")  # fmt: skip
    # A note of a team that isn't playing, and a chance for a whole team, which there isn't.
    add_override(paths, entered, None, None, team_id=LAKERS, text="No.", expires_at=WEEK_ON, kind="note")
    add_override(paths, entered, None, 0.5, team_id=HOME_TEAM, game_id=GAME, expires_at=TIP)
    found = rows_of(paths, eastern(DAY, 17))
    assert [(row["player_id"], row["team_id"], row["value_text"], row["affects_model"]) for row in found] == [
        (11, HOME_TEAM, "Sore knee.", False),
        (11, HOME_TEAM, None, True),
        (None, HOME_TEAM, "Rest.", False),
        (None, AWAY_TEAM, "Late.", False),
    ]
    assert [row["is_overtaken"] for row in found] == [False] * 4
    assert list(found[0]) == [
        "override_id", "game_id", "team_id", "player_id", "override_type", "value", "value_text", "reason",
        "source", "entered_at", "expires_at", "affects_model", "is_overtaken",
    ]  # fmt: skip


def test_a_game_with_no_tip_yet_and_a_game_there_is_not(paths: Paths) -> None:
    add_override(paths, eastern(DAY, 9), 11, 0.5, expires_at=eastern(DAY, 18))
    with visit(paths) as db:
        db.execute("UPDATE core.games SET tip_at = NULL WHERE game_id = ?", [GAME])
    [found] = at_each(paths, eastern(DAY, 17))
    assert values(found) == {(11, "availability"): 0.5}
    assert rows_of(paths, eastern(DAY, 17), "0029999999") == []
