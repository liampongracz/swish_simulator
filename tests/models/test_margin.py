"""The margin's part in the minutes: the chance of each band of margin, and what the baseline makes
of it for a player's minutes and a deep reserve's chance of entering, checked by hand."""

from statistics import NormalDist

import pytest

from swish.features import Value, tables
from swish.features.arithmetic import Estimate
from swish.features.minutes import EntryChances, margin_names, margin_share
from swish.features.tables import Given
from swish.models import entry_chances, margin_bands, margin_chances, player_minutes, team_scores
from tests.features.helpers import LAKERS, NUGGETS
from tests.models.test_baseline import ANCHORS, context, roster

SPREAD = Value("I1", "margin_spread", number=12.0)
# Denver is expected to win by 0.99 x 14 points.
EXPECTED = 13.86


def test_the_chance_of_a_band_is_the_bell_curves_share_between_its_edges() -> None:
    chances = margin_chances(0.0, 10.0)
    curve = NormalDist(0.0, 10.0)
    # A final margin is a whole number, so under 10 is within 9.5 either way.
    within = [curve.cdf(edge) - curve.cdf(-edge) for edge in (9.5, 19.5, 29.5)]
    assert chances == pytest.approx(
        (within[0], within[1] - within[0], within[2] - within[1], 1 - within[2]), abs=1e-12
    )
    assert len(chances) == len(margin_names()) and sum(chances) == pytest.approx(1.0)


def test_a_game_expected_further_apart_is_likelier_to_end_far_apart_either_way() -> None:
    level, apart = margin_chances(0.0, 12.0), margin_chances(12.0, 12.0)
    assert apart[0] < level[0] and all(far > near for far, near in zip(apart[1:], level[1:], strict=True))
    # The home team losing by 12 is as far apart as its winning by 12.
    assert margin_chances(-12.0, 12.0) == pytest.approx(apart, abs=1e-12)
    # A wider spread puts more games far apart.
    assert margin_chances(0.0, 15.0)[3] > level[3]
    with pytest.raises(ValueError, match="above zero"):
        margin_chances(3.0, 0.0)


def test_tonights_bands_are_around_the_baselines_margin_by_the_leagues_spread() -> None:
    made = context(*ANCHORS, SPREAD)
    scores = team_scores(made)
    assert scores is not None and scores.margin == pytest.approx(EXPECTED)
    assert margin_bands(made) == pytest.approx(margin_chances(EXPECTED, 12.0), abs=1e-12)
    # Without the spread, or without the anchors, there are none.
    assert margin_bands(context(*ANCHORS)) is None
    assert margin_bands(context(SPREAD)) is None


def shares(player: int, *numbers: float) -> list[Value]:
    """One Laker's share of his minutes in each band of margin, closest first."""
    return [
        Value("B10", margin_share(name), team_id=LAKERS, player_id=player, number=number)
        for name, number in zip(margin_names(), numbers, strict=True)
    ]


def minutes(*values: Value | Given, margin: bool = True) -> dict[int, float]:
    made = player_minutes(context(*values), margin=margin)
    return {player.player_id: player.minutes for player in made}


def test_a_players_share_by_the_margin_is_weighed_by_the_chance_of_each_band() -> None:
    # The first player plays his 30 in a close game and half of them in any other.
    given = minutes(*ANCHORS, SPREAD, *roster(full=30.0), *shares(1, 1.0, 0.5, 0.5, 0.5))
    close = margin_chances(EXPECTED, 12.0)[0]
    his = 30.0 * (close + 0.5 * (1 - close))
    # What he gives up goes to the seven others alike, since they all share one scaling.
    assert given[1] == pytest.approx(his * 240 / (210 + his), abs=1e-6)
    assert given[2] == pytest.approx(30.0 * 240 / (210 + his), abs=1e-6)
    assert sum(given.values()) == pytest.approx(240.0)
    # A game expected to be level is likelier to end close, and he is given more of them.
    level = tuple(
        Value(value.feature, value.name, team_id=value.team_id, number=110.0)
        if value.name in ("offense_per_100", "defense_per_100")
        else Value(value.feature, value.name, team_id=value.team_id, number=0.0)
        if value.feature == "G4"
        else value
        for value in ANCHORS
    )
    assert minutes(*level, SPREAD, *roster(full=30.0), *shares(1, 1.0, 0.5, 0.5, 0.5))[1] > given[1]


def test_the_margin_moves_nothing_without_its_chances_or_when_it_is_left_out() -> None:
    plain = dict.fromkeys(range(1, 9), 30.0)
    moved = shares(1, 1.0, 0.5, 0.5, 0.5)
    # No spread in the context: the bands can't be worked out, and the shares aren't taken.
    assert minutes(*ANCHORS, *roster(full=30.0), *moved) == plain
    # With ``margin`` off, which is what the expected margin itself is worked out from.
    assert minutes(*ANCHORS, SPREAD, *roster(full=30.0), *moved, margin=False) == plain
    # Step 1.3a's minutes take no share.
    made = player_minutes(context(*ANCHORS, SPREAD, *roster(), *moved), full_strength=False)
    assert {player.player_id: player.minutes for player in made} == plain
    # A player with no share in a band keeps his minutes in it.
    one = [Value("B10", margin_share("20_to_29"), team_id=LAKERS, player_id=1, number=0.5)]
    chance = margin_chances(EXPECTED, 12.0)[2]
    his = 30.0 * (1 - 0.5 * chance)
    assert minutes(*ANCHORS, SPREAD, *roster(full=30.0), *one)[1] == pytest.approx(
        his * 240 / (210 + his), abs=1e-6
    )


# Ten Lakers by standing. The ninth and tenth enter three games in ten in the usual game.
BAND = "25_to_49"
STANDING: list[Value] = []
for place in range(1, 11):
    deep = place >= 9
    STANDING.append(
        Value("B1", "standing_minutes", team_id=LAKERS, player_id=place, number=3.0 if deep else 40.0 - place)
    )
    STANDING.append(
        Value("B1", "standing_share", team_id=LAKERS, player_id=place, number=0.3 if deep else 1.0)
    )
BY_RANK = {(rank, "95_or_more"): Estimate(1.0, 100.0) for rank in range(1, 11)}
BY_RANK |= {(rank, BAND): Estimate(0.3, 100.0) for rank in range(1, 11)}
# Such a player is half as likely to enter a close game, and three times as likely one 20 apart.
TIMES = dict(zip(margin_names(), (0.5, 1.5, 3.0, 3.5), strict=True))


def bench(*bands: str) -> list[Value | Given]:
    """The ten, with the league's chance of entering at each rank and how much likelier the ninth
    and tenth are to enter in each of ``bands`` of margin."""
    likelier = {("9_to_10", name): Estimate(TIMES[name], 100.0) for name in bands}
    return [*STANDING, tables.given("B1", EntryChances(BY_RANK, likelier))]


BENCH = bench(*margin_names())


def test_a_deep_reserves_chance_is_moved_by_the_chance_of_each_band() -> None:
    made = context(*BENCH)
    chances = (0.6, 0.25, 0.1, 0.05)
    found = entry_chances(made, chances)
    times = 0.6 * 0.5 + 0.25 * 1.5 + 0.1 * 3.0 + 0.05 * 3.5
    assert found[9] == found[10] == pytest.approx(0.3 * times, abs=1e-6)
    # The eight ahead of them aren't moved, and without the chances nobody is.
    assert all(found[player] == 1.0 for player in range(1, 9))
    assert entry_chances(made)[9] == 0.3
    # A chance is held to 1, and a band the context has nothing for leaves the chance as it is.
    assert entry_chances(made, (0.0, 0.0, 0.0, 1.0))[9] == 1.0
    one_band = context(*bench(margin_names()[2]))
    assert entry_chances(one_band, (0.5, 0.0, 0.5, 0.0))[9] == pytest.approx(0.3 * 2.0)


def test_a_reserve_moved_up_by_a_teammates_doubt_is_deep_only_from_the_ninth_place() -> None:
    # The third man is even to play, so the ninth stands at 8.5 and the tenth at 9.5.
    doubt = Value("A2", "chance", team_id=LAKERS, player_id=3, number=0.5)
    found = entry_chances(context(*BENCH, doubt), (0.0, 0.0, 1.0, 0.0))
    assert found[9] == 0.3 and found[10] == pytest.approx(0.9)


def test_the_baselines_minutes_take_the_deep_reserves_chance_by_the_margin() -> None:
    # Ten Lakers of 30 minutes at full strength, the last two as above, in Denver.
    values = [*ANCHORS, SPREAD, *BENCH]
    values += [
        Value("B3", "minutes", team_id=LAKERS, player_id=player, number=30.0) for player in range(1, 11)
    ]
    values += [Value("B2", "reserve_high_minutes", number=35.0)]
    made = {player.player_id: player for player in player_minutes(context(*values))}
    chances = margin_chances(EXPECTED, 12.0)
    times = sum(chance * times for chance, times in zip(chances, (0.5, 1.5, 3.0, 3.5), strict=True))
    assert made[9].chance == pytest.approx(0.3 * times, abs=1e-6)
    assert made[1].chance == 1.0
    # The expected margin is from the minutes before any of this, so it is the same game either way.
    plain = {player.player_id: player for player in player_minutes(context(*values), margin=False)}
    assert plain[9].chance == 0.3 and NUGGETS not in {player.team_id for player in made.values()}
