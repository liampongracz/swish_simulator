"""Who plays once a team has posted its lineup: what the lineup settles, checked by hand."""

from datetime import date

from swish.features import Context, Game, Value
from swish.features.availability import CONFIRMED, EXPECTED
from swish.models import chances_of_playing, confirmed_fives, ruled_out_starters
from tests.features.helpers import LAKERS, NUGGETS, eastern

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
# The injury report's chances: three Lakers in doubt, and a Nugget.
REPORTED = {11: 0.6, 12: 0.5, 13: 0.9, 21: 0.7}


def context(*posted: Value, active_chance: float | None = 0.99) -> Context:
    values = [
        Value("A2", "chance", team_id=LAKERS if player < 20 else NUGGETS, player_id=player, number=chance)
        for player, chance in REPORTED.items()
    ]
    # A Laker the fit has no chance for yet.
    values.append(Value("A2", "chance", team_id=LAKERS, player_id=14, number=None))
    values.append(Value("A5", "active_chance", number=active_chance))
    return Context(GAME, eastern(date(2026, 1, 20), 20, 45), "fs_test", 1, (*values, *posted))


def lakers(name: str, player: int, number: float) -> Value:
    return Value("A5", name, team_id=LAKERS, player_id=player, number=number)


def test_with_nothing_posted_the_chance_of_playing_is_the_feature_builders() -> None:
    assert chances_of_playing(context()) == REPORTED
    assert confirmed_fives(context()) == {}
    # A context with no posted lineup at all, as a registry without A5 gives.
    bare = Context(GAME, eastern(date(2026, 1, 20), 17), "fs_test", 1, context().of("A2"))
    assert chances_of_playing(bare) == REPORTED


def test_a_player_listed_inactive_doesnt_play_and_one_listed_active_nearly_always_does() -> None:
    listed = (lakers("active", 11, 1.0), lakers("active", 12, 0.0), lakers("active", 14, 1.0))
    # The third Laker and the Nugget aren't on a list yet, and keep the report's chance.
    assert chances_of_playing(context(*listed)) == {11: 0.99, 12: 0.0, 13: 0.9, 14: 0.99, 21: 0.7}
    # Before the league has a game to count, an active player is taken as sure.
    assert chances_of_playing(context(*listed, active_chance=None))[11] == 1.0


def test_a_confirmed_starter_plays() -> None:
    posted = (
        Value("A5", "five", team_id=LAKERS, text=CONFIRMED),
        lakers("starter", 11, 1.0),
        lakers("starter", 12, 0.0),
        lakers("active", 11, 1.0),
        lakers("active", 12, 1.0),
        # A starter the roster doesn't have yet.
        lakers("starter", 19, 1.0),
        lakers("active", 19, 1.0),
    )
    assert chances_of_playing(context(*posted)) == {11: 1.0, 12: 0.99, 13: 0.9, 19: 1.0, 21: 0.7}
    assert confirmed_fives(context(*posted)) == {LAKERS: frozenset({11, 19})}


def test_an_expected_five_settles_nothing() -> None:
    posted = (
        Value("A5", "five", team_id=LAKERS, text=EXPECTED),
        lakers("expected_starter", 11, 1.0),
        lakers("expected_starter", 12, 1.0),
    )
    assert chances_of_playing(context(*posted)) == REPORTED
    assert confirmed_fives(context(*posted)) == {}


def test_an_override_replaces_the_chance_whatever_else_is_said() -> None:
    posted = (
        Value("A5", "five", team_id=LAKERS, text=CONFIRMED),
        lakers("starter", 11, 1.0),
        lakers("active", 12, 1.0),
        # The user has the confirmed starter out, the active player at one half, and the Nugget in.
        Value("A6", "chance", team_id=LAKERS, player_id=11, number=0.0),
        Value("A6", "chance", team_id=LAKERS, player_id=12, number=0.5),
        Value("A6", "chance", team_id=NUGGETS, player_id=21, number=1.0),
        # One the posted lineup overtook gives no chance.
        Value("A6", "overtaken", team_id=LAKERS, player_id=13, number=1.0),
    )
    assert chances_of_playing(context(*posted)) == {11: 0.0, 12: 0.5, 13: 0.9, 21: 1.0}
    # The starter the user has out is no longer one of the five, and is named as ruled out.
    assert confirmed_fives(context(*posted)) == {LAKERS: frozenset()}
    assert ruled_out_starters(context(*posted)) == {LAKERS: frozenset({11})}


def test_a_confirmed_starter_the_user_leaves_some_chance_is_still_one_of_the_five() -> None:
    posted = (
        Value("A5", "five", team_id=LAKERS, text=CONFIRMED),
        lakers("starter", 11, 1.0),
        lakers("starter", 12, 1.0),
        Value("A6", "chance", team_id=LAKERS, player_id=11, number=0.5),
        # A player ruled out who was never one of the five is nobody's place to fill.
        Value("A6", "chance", team_id=LAKERS, player_id=13, number=0.0),
    )
    assert confirmed_fives(context(*posted)) == {LAKERS: frozenset({11, 12})}
    assert ruled_out_starters(context(*posted)) == {}
