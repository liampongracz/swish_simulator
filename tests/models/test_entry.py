"""Who enters: a player's chance of entering for his rank tonight, checked by hand."""

from dataclasses import replace
from datetime import date

import pytest

from swish.features import Context, Game, Value, tables
from swish.features.arithmetic import Estimate
from swish.features.minutes import NEW_PLAYER, EntryChances
from swish.models import chance_at, entry_chances, settled_fives
from tests.features.helpers import LAKERS, NUGGETS, context_of, eastern

GAME = Game(
    "0022500615",
    2025,
    "regular",
    date(2026, 1, 20),
    eastern(date(2026, 1, 20), 21),
    NUGGETS,
    LAKERS,
    1,
    False,
)
ALWAYS, OFTEN = "95_or_more", "50_to_74"
# The league's chance of entering: one who nearly always enters does at any rank, and one who enters
# half the time does less often the further down he is.
CHANCES = {(1, ALWAYS): 1.0, (2, ALWAYS): 0.98, (3, ALWAYS): 0.9}
CHANCES |= {(1, OFTEN): 0.9, (2, OFTEN): 0.8, (3, OFTEN): 0.5, (4, OFTEN): 0.3, (4, NEW_PLAYER): 0.1}


def table(chances: dict[tuple[int, str], float]) -> EntryChances:
    return EntryChances({cell: Estimate(chance, 100.0) for cell, chance in chances.items()}, {})


TABLE = table(CHANCES)


def test_a_chance_at_a_rank_between_two_is_taken_between_theirs() -> None:
    assert chance_at(TABLE, 2, OFTEN) == 0.8
    assert chance_at(TABLE, 2.25, OFTEN) == pytest.approx(0.75 * 0.8 + 0.25 * 0.5)
    # A band with no chance at the next rank keeps the one it has, and one with neither has none.
    assert chance_at(TABLE, 3.5, ALWAYS) == 0.9
    assert chance_at(TABLE, 1, NEW_PLAYER) is None
    # A rank past the last is the last.
    assert chance_at(table({(15, OFTEN): 0.2}), 17.4, OFTEN) == 0.2


def context(playing: dict[int, float]) -> Context:
    """Four Lakers: two who always enter, then two who enter half the time, by minutes. ``playing``
    is each one's chance of playing where he isn't sure to."""
    values: list[Value] = []
    for player_id, minutes, share in ((11, 34.0, 1.0), (12, 30.0, 1.0), (13, 12.0, 0.6), (14, 6.0, 0.5)):
        values.append(Value("B1", "standing_minutes", team_id=LAKERS, player_id=player_id, number=minutes))
        values.append(Value("B1", "standing_share", team_id=LAKERS, player_id=player_id, number=share))
    # A Laker with no game yet stands behind them all.
    values.append(Value("B1", "standing_minutes", team_id=LAKERS, player_id=15, number=None))
    values.append(Value("B1", "standing_share", team_id=LAKERS, player_id=15, number=None))
    for player_id, chance in playing.items():
        values.append(Value("A2", "chance", team_id=LAKERS, player_id=player_id, number=chance))
    return context_of(GAME, eastern(date(2026, 1, 20), 17), [*values, tables.given("B1", TABLE)])


def test_with_everyone_sure_to_play_a_player_has_the_chance_of_his_place() -> None:
    assert entry_chances(context({})) == {11: 1.0, 12: 0.98, 13: 0.5, 14: 0.3}


def test_a_teammate_ahead_who_may_sit_moves_a_player_up_by_the_chance_that_he_does() -> None:
    # The second man is at 0.25 to play. The third stands at 2.25 and the fourth at 3.25.
    found = entry_chances(context({12: 0.25}))
    assert found[11] == 1.0 and found[12] == 0.98
    assert found[13] == pytest.approx(0.75 * 0.8 + 0.25 * 0.5)
    assert found[14] == pytest.approx(0.75 * 0.5 + 0.25 * 0.3)
    # The new player, fifth of five, stands at 4.25: past the last rank the table has for him.
    assert found[15] == 0.1


def test_a_context_with_no_chance_by_rank_gives_nothing() -> None:
    values = (Value("B1", "entered_share", team_id=LAKERS, player_id=11, number=1.0),)
    assert entry_chances(Context(GAME, eastern(date(2026, 1, 20), 17), "fs_test", 1, values)) == {}


def test_a_confirmed_starter_enters_whatever_his_rank() -> None:
    made = context({12: 0.25})
    posted = (
        Value("A5", "five", team_id=LAKERS, text="confirmed"),
        Value("A5", "starter", team_id=LAKERS, player_id=14, number=1.0),
        Value("A5", "starter", team_id=LAKERS, player_id=13, number=0.0),
        # The second man is on the active list as out.
        Value("A5", "active", team_id=LAKERS, player_id=12, number=0.0),
    )
    with_five = replace(made, values=(*made.values, *posted))
    # The third man moves up a whole place for the second, and so does the new one behind them all.
    # The fourth starts.
    assert entry_chances(with_five) == {11: 1.0, 12: 0.98, 13: 0.8, 14: 1.0, 15: 0.1}
    # With no chance of entering by rank in the context, the starters are all it holds.
    bare = Context(made.game, made.cutoff, made.feature_set_id, made.stage, posted)
    assert entry_chances(bare) == {14: 1.0}


def test_a_player_the_user_has_starting_enters_whatever_his_rank() -> None:
    made = context({})
    assert entry_chances(made)[14] < 1
    said = (
        Value("A6", "starts", team_id=LAKERS, player_id=14, number=1.0),
        Value("A6", "starts", team_id=LAKERS, player_id=11, number=0.0),
    )
    found = entry_chances(replace(made, values=(*made.values, *said)))
    # One who comes off the bench keeps the chance of his place.
    assert found[14] == 1.0 and found[11] == entry_chances(made)[11]


def test_the_teammate_who_takes_a_scratched_starters_place_enters_as_a_starter_does() -> None:
    made = context({})
    posted = (
        Value("A5", "five", team_id=LAKERS, text="confirmed"),
        Value("A5", "starter", team_id=LAKERS, player_id=11, number=1.0),
        Value("A5", "starter", team_id=LAKERS, player_id=12, number=1.0),
        *(Value("A5", "active", team_id=LAKERS, player_id=player, number=1.0) for player in (11, 12, 13, 14)),
        # The first two are the usual starters. Of the bench, who plays the most stands in, and the
        # fourth man plays more than the third here.
        *(
            Value("B2", "started_share", team_id=LAKERS, player_id=player, number=float(player < 13))
            for player in (11, 12, 13, 14)
        ),
        Value("B1", "minutes", team_id=LAKERS, player_id=13, number=6.0),
        Value("B1", "minutes", team_id=LAKERS, player_id=14, number=12.0),
    )
    confirmed = replace(made, values=(*made.values, *posted))
    assert settled_fives(confirmed) == {LAKERS: frozenset({11, 12})}
    assert entry_chances(confirmed)[14] == 0.3
    # The user rules the second starter out in the warmup. The fourth man takes his place in the
    # five, so he enters: before the follow-up review he kept the chance of his place on the bench,
    # while the projected five and his ceiling already had him starting.
    scratch = Value("A6", "chance", team_id=LAKERS, player_id=12, number=0.0)
    scratched = replace(confirmed, values=(*confirmed.values, scratch))
    assert settled_fives(scratched) == {LAKERS: frozenset({11, 14})}
    found = entry_chances(scratched)
    assert found[11] == 1.0 and found[14] == 1.0
    # The third man moves up a place for the starter who is out, and stays a reserve.
    assert found[13] == 0.8
