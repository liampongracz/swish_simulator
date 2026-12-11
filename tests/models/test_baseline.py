"""The baseline's team scores and minutes: a game's two scores from the team anchors, and each
player's minutes scaled to the team's total, checked by hand."""

from dataclasses import replace
from datetime import date

import pytest

from swish.features import Context, Game, Value, tables
from swish.features.arithmetic import Estimate
from swish.features.minutes import EntryChances, without
from swish.features.tables import Given
from swish.models import (
    PlayerMinutes,
    TeamScores,
    baseline,
    margin_bands,
    player_lines,
    player_minutes,
    player_ranges,
    scale_to,
    team_scores,
)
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


def context(*held: Value | Given) -> Context:
    return context_of(GAME, eastern(date(2026, 1, 20), 17), held)


# Denver, at home, scores 114 and allows 109 for each 100 possessions and plays at 102. The Lakers
# score 108, allow 113 and play at 97. The league scores 110 at a pace of 100.
ANCHORS = (
    Value("G4", "home_per_100", number=4.0),
    Value("I1", "league_per_100", number=110.0),
    Value("I1", "offense_per_100", team_id=NUGGETS, number=114.0),
    Value("I1", "defense_per_100", team_id=NUGGETS, number=109.0),
    Value("I1", "offense_per_100", team_id=LAKERS, number=108.0),
    Value("I1", "defense_per_100", team_id=LAKERS, number=113.0),
    Value("I2", "league_pace_per_48", number=100.0),
    Value("I2", "game_minutes", number=48.0),
    Value("I2", "pace_per_48", team_id=NUGGETS, number=102.0),
    Value("I2", "pace_per_48", team_id=LAKERS, number=97.0),
)


def test_a_games_scores_come_from_pace_the_two_ratings_and_home_court() -> None:
    scores = team_scores(context(*ANCHORS))
    # A pace of 102 + 97 - 100 = 99 over 48 minutes. Denver scores 114 + 113 - 110 + 2 = 119 for each
    # 100 possessions, and the Lakers 108 + 109 - 110 - 2 = 105.
    assert scores is not None
    assert scores == TeamScores(home=0.99 * 119, away=0.99 * 105, possessions=99.0)
    assert scores.margin == 0.99 * 119 - 0.99 * 105 and scores.total == 0.99 * 224


def test_the_expected_overtime_lengthens_the_game_and_leaves_the_rates_alone() -> None:
    longer = tuple(
        replace(value, number=48.5) if value.name == "game_minutes" else value for value in ANCHORS
    )
    scores = team_scores(context(*longer))
    assert scores is not None and scores.possessions == 99 * 48.5 / 48
    assert scores.home / scores.possessions == 1.19 and scores.away / scores.possessions == 1.05


def test_the_home_edge_moves_the_margin_and_not_the_total() -> None:
    with_edge = team_scores(context(*ANCHORS))
    neutral = team_scores(
        context(*(replace(value, number=0.0) if value.feature == "G4" else value for value in ANCHORS))
    )
    assert with_edge is not None and neutral is not None
    assert with_edge.total == neutral.total
    # Four points for each 100 possessions, on 99 possessions.
    assert round(with_edge.margin - neutral.margin, 9) == 3.96


def test_a_context_that_lacks_an_anchor_gives_no_scores() -> None:
    for gone in range(len(ANCHORS)):
        assert team_scores(context(*ANCHORS[:gone], *ANCHORS[gone + 1 :])) is None
    # A value that is there and missing is no number either.
    missing = tuple(
        replace(value, number=None) if value.name == "league_per_100" else value for value in ANCHORS
    )
    assert team_scores(context(*missing)) is None


# The baseline's minutes.

PLAYERS = tuple(range(1, 9))


def roster(
    recent: float = 30.0,
    *,
    high: float | None = None,
    chances: dict[int, float] | None = None,
    entered: dict[int, float] | None = None,
    starters: tuple[int, ...] = (),
    full: float | None = None,
    shifts: dict[tuple[int, int], float] | None = None,
) -> list[Value]:
    """Eight Lakers who have each been playing ``recent`` minutes, with a starter's high end at 40
    and a reserve's at 35. With ``full`` each has that many minutes at full strength, and ``shifts``
    has what a player gains when a teammate is out, by the two of them."""
    values = [
        Value("B2", "starter_high_minutes", number=40.0),
        Value("B2", "reserve_high_minutes", number=35.0),
    ]
    for player in PLAYERS:
        values.append(Value("B1", "minutes", team_id=LAKERS, player_id=player, number=recent))
        values.append(Value("B1", "high_minutes", team_id=LAKERS, player_id=player, number=high))
        values.append(
            Value("B2", "started_last", team_id=LAKERS, player_id=player, number=float(player in starters))
        )
        if chances and player in chances:
            values.append(Value("A2", "chance", team_id=LAKERS, player_id=player, number=chances[player]))
        if entered and player in entered:
            values.append(
                Value("B1", "entered_share", team_id=LAKERS, player_id=player, number=entered[player])
            )
        if full is not None:
            values.append(Value("B3", "minutes", team_id=LAKERS, player_id=player, number=full))
    for (player, regular), gained in (shifts or {}).items():
        values.append(Value("B4", without(regular), team_id=LAKERS, player_id=player, number=gained))
    return values


def minutes(*values: Value | Given, full_strength: bool = False) -> dict[int, float]:
    """Each player's minutes. The tests of the scaling start every player from his recent minutes,
    which is the baseline with ``full_strength`` off."""
    made = player_minutes(context(*values), full_strength=full_strength)
    return {player.player_id: player.minutes for player in made}


def test_the_number_to_scale_by_brings_the_expected_minutes_to_the_total() -> None:
    # Two players of 30 minutes are to share 50: five sixths each.
    assert scale_to([30, 30], [40, 40], [1, 1], 50) == 50 / 60
    # One of them enters half the time, so the two are expected to play 45, and share 60.
    assert scale_to([30, 30], [40, 40], [1, 0.5], 60) == 60 / 45
    # The first can't go past 33, so the second takes what is left of 70: (70 - 33) / 30.
    assert scale_to([30, 30], [33, 40], [1, 1], 70) == 37 / 30
    # Both at their ceilings come to 73, which is short of 80.
    assert scale_to([30, 30], [33, 40], [1, 1], 80) is None
    assert scale_to([30, 30], [33, 40], [1, 1], 73) == pytest.approx(40 / 30)
    # With nothing left to share nobody is given minutes, whether or not anyone is expected to
    # play. The second case gave 40 / 30 before the review, which put both at their ceilings.
    assert scale_to([30, 30], [40, 40], [1, 1], -10) == 0.0
    assert scale_to([30, 30], [40, 40], [0, 0], -10) == 0.0
    assert scale_to([30, 30], [40, 40], [0, 0], 0) == 0.0


def test_a_team_whose_recent_minutes_come_to_the_total_keeps_them() -> None:
    # Eight players of 30 minutes are 240, and a game of 48 minutes has 240 to share.
    assert minutes(*roster()) == dict.fromkeys(PLAYERS, 30.0)
    # Eight of 25 come to 200, so each is scaled up by 240 / 200.
    assert minutes(*roster(25.0)) == dict.fromkeys(PLAYERS, 30.0)
    # An expected length of 48.5 minutes gives the team 242.5.
    longer = minutes(*roster(), Value("I2", "game_minutes", number=48.5))
    assert longer == pytest.approx(dict.fromkeys(PLAYERS, 242.5 / 8))


def test_a_player_in_doubt_gives_his_teammates_minutes_and_keeps_his_own() -> None:
    given = minutes(*roster(chances={1: 0.5}))
    # A teammate plays in a game the first player enters half the time: 7.5 players of 30 minutes
    # are expected, so each is scaled by 240 / 225.
    assert given[2] == 32.0 and len(set(given.values())) == 2
    # His own minutes are for a game he plays in, where all eight play.
    assert given[1] == 30.0
    # The share of games he enters when available counts the same way as his chance of playing.
    assert minutes(*roster(entered={1: 0.5})) == given
    assert minutes(*roster(chances={1: 0.8}, entered={1: 0.625})) == given


def test_no_player_is_scaled_past_his_ceiling() -> None:
    # A reserve's high end is 35. With two of the eight sure to sit, six of 30 minutes would each
    # need 40, and are held at 35.
    held = minutes(*roster(chances={7: 0.0, 8: 0.0}))
    assert [held[player] for player in (1, 6)] == [35.0, 35.0]
    # A starter's high end is 40, so the four who started last take what the two reserves can't:
    # (240 - 2 x 35) / 4 is past 40, and they are held there.
    starters = minutes(*roster(chances={7: 0.0, 8: 0.0}, starters=(1, 2, 3, 4)))
    assert [starters[player] for player in (1, 4, 5, 6)] == [40.0, 40.0, 35.0, 35.0]
    # A player's own high end counts if it is the higher.
    own = minutes(*roster(high=44.0, chances={7: 0.0, 8: 0.0}))
    assert own[1] == 40.0
    # No ceiling is past the length of the game, or below his recent minutes.
    assert minutes(*roster(high=60.0, chances=dict.fromkeys(range(4, 9), 0.0)))[1] == 48.0
    assert minutes(*roster(38.0))[1] == 30.0
    low = [
        Value("B1", "minutes", team_id=LAKERS, player_id=1, number=38.0),
        Value("B2", "reserve_high_minutes", number=35.0),
    ]
    assert minutes(*low) == {1: 38.0}


def test_a_player_with_no_recent_minutes_is_given_none() -> None:
    values = [value for value in roster() if not (value.name == "minutes" and value.player_id == 8)]
    values.append(Value("B1", "minutes", team_id=LAKERS, player_id=8))
    given = minutes(*values)
    assert set(given) == set(PLAYERS[:-1])
    # The seven share the 240, each held to a reserve's 35.
    assert set(given.values()) == {round(240 / 7, 6)}
    assert player_minutes(context(), full_strength=False) == []


def test_each_teams_minutes_are_scaled_on_their_own() -> None:
    nuggets = [
        Value("B1", "minutes", team_id=NUGGETS, player_id=player, number=20.0) for player in range(21, 31)
    ]
    found = player_minutes(context(*roster(25.0), *nuggets), full_strength=False)
    assert [player.team_id for player in found] == sorted(player.team_id for player in found)
    by_team = {
        team: {player.minutes for player in found if player.team_id == team} for team in (LAKERS, NUGGETS)
    }
    assert by_team == {LAKERS: {30.0}, NUGGETS: {24.0}}
    [one] = [player for player in found if player.player_id == 1]
    assert (one.start, one.ceiling, one.chance) == (25.0, 35.0, 1.0)


# The baseline's minutes from full strength, with the shifts for teammates who may sit.

# The first player's 30 minutes, handed to the seven others.
HANDED = {(2, 1): 5.0, (3, 1): 5.0, (4, 1): 5.0, (5, 1): 5.0, (6, 1): 5.0, (7, 1): 3.0, (8, 1): 2.0}


def test_a_player_starts_from_full_strength_and_gains_what_an_absent_regular_hands_him() -> None:
    given = minutes(*roster(full=30.0, chances={1: 0.0}, shifts=HANDED), full_strength=True)
    # The seven come to 240 with the shifts, so nothing is left for the scaling to do.
    assert [given[player] for player in (2, 6, 7, 8)] == [35.0, 35.0, 33.0, 32.0]
    # His own minutes are for a game he plays in, where nobody has gained anything from him.
    assert given[1] == 30.0
    # His recent minutes are no part of it.
    assert minutes(*roster(12.0, full=30.0, chances={1: 0.0}, shifts=HANDED), full_strength=True) == given


def test_a_regular_in_doubt_hands_his_minutes_out_by_the_chance_that_he_sits() -> None:
    given = minutes(*roster(full=30.0, chances={1: 0.5}, shifts=HANDED), full_strength=True)
    # Half of each shift, and half of his own minutes expected: still 240.
    assert [given[player] for player in (1, 2, 7, 8)] == [30.0, 32.5, 31.5, 31.0]
    # A regular who is sure to play, or has no chance in the context, hands nothing out.
    assert minutes(*roster(full=30.0, shifts=HANDED), full_strength=True) == dict.fromkeys(PLAYERS, 30.0)


def test_with_no_shift_the_scaling_alone_makes_an_absent_players_minutes_good() -> None:
    given = minutes(*roster(full=30.0, chances={1: 0.0}), full_strength=True)
    assert given[2] == round(240 / 7, 6) and given[1] == 30.0


def test_no_shift_takes_a_player_past_his_ceiling_or_below_a_minute() -> None:
    # 20 more would take the second player to 50, and a reserve's high end is 35. The six others
    # share what is left of the 240.
    high = minutes(*roster(full=30.0, chances={1: 0.0}, shifts={(2, 1): 20.0}), full_strength=True)
    assert high[2] == 35.0 and high[3] == round(205 / 6, 6)
    # A player's own full-strength minutes count toward his ceiling as his recent minutes do.
    alone = [
        Value("B3", "minutes", team_id=LAKERS, player_id=1, number=38.0),
        Value("B2", "reserve_high_minutes", number=35.0),
    ]
    assert minutes(*alone, full_strength=True) == {1: 38.0}
    # The last player plays only when a regular is out: his minutes at full strength are below
    # zero, and with the first player sure to play he starts from one minute.
    values = [
        value
        for value in roster(full=30.0, shifts={(8, 1): 9.0})
        if value.subject[1:] != ("minutes", LAKERS, 8)
    ]
    values.append(Value("B3", "minutes", team_id=LAKERS, player_id=8, number=-4.0))
    low = player_minutes(context(*values))
    assert [(player.start, player.minutes) for player in low if player.player_id == 8] == [
        (1.0, round(240 / 211, 6))
    ]


def test_the_chance_of_entering_by_rank_takes_the_place_of_a_players_own_share() -> None:
    # The eighth man has entered half his games, and the league's chance for one like him is a quarter.
    by_rank: list[Value | Given] = [
        tables.given("B1", EntryChances({(1, "50_to_74"): Estimate(0.25, 100.0)}, {})),
        Value("B1", "standing_minutes", team_id=LAKERS, player_id=8, number=5.0),
        Value("B1", "standing_share", team_id=LAKERS, player_id=8, number=0.5),
    ]
    given = minutes(*roster(full=30.0, entered={8: 0.5}), *by_rank, full_strength=True)
    # 7.25 players of 30 minutes are expected, so each of the seven is scaled by 240 / 217.5.
    assert given[1] == pytest.approx(30 * 240 / 217.5, abs=1e-6)
    # Without it his own share stands: 7.5 players, and 32 minutes.
    assert minutes(*roster(full=30.0, entered={8: 0.5}), full_strength=True)[1] == 32.0
    # Step 1.3a's minutes take his own share whatever the context has.
    assert minutes(*roster(entered={8: 0.5}), *by_rank)[1] == 32.0


def test_the_projected_five_are_given_a_starters_ceiling_where_the_registry_says_so() -> None:
    # The first four started last. The fifth and sixth are the usual starters, and the first three
    # fill the five as the ones with the lowest IDs among equals.
    shares = [
        Value("B2", "started_share", team_id=LAKERS, player_id=player, number=float(player in (5, 6)))
        for player in PLAYERS
    ]
    out = {7: 0.0, 8: 0.0}
    by_last = minutes(*roster(full=30.0, chances=out, starters=(1, 2, 3, 4)), *shares, full_strength=True)
    assert [by_last[player] for player in (1, 4, 5, 6)] == [40.0, 40.0, 35.0, 35.0]
    use = Value("B2", "projected_role", number=1.0)
    by_five = minutes(
        *roster(full=30.0, chances=out, starters=(1, 2, 3, 4)), *shares, use, full_strength=True
    )
    assert [by_five[player] for player in (1, 4, 5, 6)] == [40.0, 35.0, 40.0, 40.0]


def test_a_posted_lineup_settles_who_plays_who_enters_and_who_has_a_starters_ceiling() -> None:
    # The first four started last. The seventh is at 0.8 to play and the eighth enters half his
    # games: 7.3 players are expected, and 7.8 in a game the eighth plays in.
    values = roster(full=30.0, chances={7: 0.8}, entered={8: 0.5}, starters=(1, 2, 3, 4))
    before = minutes(*values, full_strength=True)
    assert (before[1], before[8]) == (round(240 / 7.3, 6), round(240 / 7.8, 6))
    # The active list has the seventh out, and the confirmed five has the eighth in it for the first.
    posted = [Value("A5", "five", team_id=LAKERS, text="confirmed"), Value("A5", "active_chance", number=1.0)]
    posted += [
        Value("A5", "starter", team_id=LAKERS, player_id=player, number=float(player in (2, 3, 4, 5, 8)))
        for player in PLAYERS
    ]
    posted.append(Value("A5", "active", team_id=LAKERS, player_id=7, number=0.0))
    # Seven play, the eighth among them.
    after = minutes(*values, *posted, full_strength=True)
    assert after[1] == after[8] == round(240 / 7, 6)
    made = {player.player_id: player for player in player_minutes(context(*values, *posted))}
    assert (made[7].chance, made[8].chance) == (0.0, 1.0)
    # A starter's high end is 40 and a reserve's 35, and the five are the five posted.
    assert [made[player].ceiling for player in (1, 5, 8)] == [35.0, 40.0, 40.0]
    # Step 1.3a's minutes keep the role of the last game.
    scaled = {
        player.player_id: player for player in player_minutes(context(*values, *posted), full_strength=False)
    }
    assert [scaled[player].ceiling for player in (1, 5, 8)] == [40.0, 35.0, 35.0]
    # The user rules the eighth out in the warmup. He doesn't play, and his place in the five goes
    # to a teammate who can: the first and the sixth are alike, and the first is taken. He has a
    # starter's ceiling now, and the eighth a reserve's.
    scratch = [Value("A6", "chance", team_id=LAKERS, player_id=8, number=0.0)]
    scratch += [
        Value("B2", "started_share", team_id=LAKERS, player_id=player, number=float(player < 5))
        for player in PLAYERS
    ]
    late = {player.player_id: player for player in player_minutes(context(*values, *posted, *scratch))}
    assert late[8].chance == 0.0
    assert [late[player].ceiling for player in (1, 5, 6, 8)] == [40.0, 40.0, 35.0, 35.0]


def test_a_player_with_no_full_strength_minutes_is_given_none() -> None:
    assert player_minutes(context(*roster())) == []
    values = [*roster(full=30.0), Value("B3", "minutes", team_id=LAKERS, player_id=9)]
    assert {player.player_id for player in player_minutes(context(*values))} == set(PLAYERS)


# The baseline's minutes by position.

# Four guards, two wings and two bigs, each wholly his position.
BY_POSITION = dict.fromkeys((1, 2, 3, 4), (1.0, 0.0, 0.0)) | {5: (0.0, 1.0, 0.0), 6: (0.0, 1.0, 0.0)}
BY_POSITION |= {7: (0.0, 0.0, 1.0), 8: (0.0, 0.0, 1.0)}
# The team's usual range: half its minutes at guard and a quarter each at wing and at big, give or
# take a twentieth.
USUAL = {"guard": (0.45, 0.55), "wing": (0.2, 0.3), "big": (0.2, 0.3)}


def placed(
    positions: dict[int, tuple[float, float, float]] = BY_POSITION,
    usual: dict[str, tuple[float, float]] = USUAL,
) -> list[Value]:
    """The players' position scores and the Lakers' usual range of minutes at each position."""
    values = []
    for player, scores in positions.items():
        for name, score in zip(("guard", "wing", "big"), scores, strict=True):
            values.append(Value("P3", name, team_id=LAKERS, player_id=player, number=score))
    for name, (low, high) in usual.items():
        values.append(Value("B5", f"{name}_low", team_id=LAKERS, number=low))
        values.append(Value("B5", f"{name}_high", team_id=LAKERS, number=high))
    return values


def test_a_team_inside_its_usual_range_at_every_position_keeps_its_minutes() -> None:
    given = minutes(*roster(full=30.0), *placed(), full_strength=True)
    assert given == dict.fromkeys(PLAYERS, 30.0)


def test_with_a_big_out_the_other_big_takes_minutes_the_guards_would_have_had() -> None:
    absent = roster(full=30.0, high=48.0, chances={7: 0.0})
    # With no pool the seven who play are scaled alike, and the one big has a seventh of the minutes.
    assert minutes(*absent, full_strength=True)[8] == round(240 / 7, 6)
    given = minutes(*absent, *placed(), full_strength=True)
    # The bigs' minutes are brought up to the low end of their range, a fifth of 240.
    assert given[8] == pytest.approx(48.0, abs=0.5)
    # The guards were past the high end of theirs, and give up the most.
    assert given[1] < given[5] < round(240 / 7, 6)
    assert sum(given[player] for player in (1, 2, 3, 4)) <= 0.55 * 240
    assert sum(given[player] for player in PLAYERS if player != 7) == pytest.approx(240.0, abs=1e-4)
    # The absent big's own minutes are for a game he plays in, where every position is in its range.
    assert given[7] == 30.0


def test_no_player_passes_his_ceiling_to_fill_a_position() -> None:
    # A reserve's high end is 35, so the one big is held there and the bigs stay short.
    given = minutes(*roster(full=30.0, chances={7: 0.0}), *placed(), full_strength=True)
    assert given[8] == 35.0
    assert sum(given[player] for player in PLAYERS if player != 7) == pytest.approx(240.0, abs=1e-4)


def test_a_player_with_no_position_scores_is_counted_as_the_leagues_minutes_are() -> None:
    known = {player: scores for player, scores in BY_POSITION.items() if player != 8}
    given = minutes(*roster(full=30.0, high=48.0, chances={7: 0.0}), *placed(known), full_strength=True)
    # He is a fifth of a big, and the only player who is one at all. So he is moved up, as far as
    # his ceiling, and the bigs still stay short of their range.
    assert given[1] < given[8] == 48.0
    # The pool is no part of step 1.3a's minutes.
    assert minutes(*roster(chances={7: 0.0}), *placed()) == minutes(*roster(chances={7: 0.0}))


# Step 1.3d: the shares of a player's minutes for a return, a listing and a heavy night.


def share(feature: str, player: int, number: float) -> Value:
    return Value(feature, "minutes_share", team_id=LAKERS, player_id=player, number=number)


def test_a_players_share_takes_minutes_from_him_and_hands_them_to_his_teammates() -> None:
    # The first player is in his first game back and plays 60% of his 30. The 12 minutes he gives
    # up go to the seven others alike, since they all share one scaling.
    given = minutes(*roster(full=30.0), share("A3", 1, 0.6), full_strength=True)
    assert given[1] == pytest.approx(18.0 * 240 / 228, abs=1e-6)
    assert given[2] == pytest.approx(30.0 * 240 / 228, abs=1e-6)
    assert sum(given.values()) == pytest.approx(240.0)


def test_a_player_in_his_ramp_takes_the_ramps_share_and_not_his_listings() -> None:
    ramp = minutes(*roster(full=30.0), share("A3", 1, 0.6), full_strength=True)
    both = minutes(*roster(full=30.0), share("A3", 1, 0.6), share("A1", 1, 0.9), full_strength=True)
    assert both == ramp
    # Out of a ramp his listing's share is his.
    listed = minutes(*roster(full=30.0), share("A1", 1, 0.9), full_strength=True)
    assert listed[1] == pytest.approx(27.0 * 240 / 237, abs=1e-6)


def test_a_heavy_nights_share_is_taken_on_top_of_a_return() -> None:
    given = minutes(*roster(full=30.0), share("A3", 1, 0.6), share("B10", 1, 0.5), full_strength=True)
    assert given[1] == pytest.approx(9.0 * 240 / 219, abs=1e-6)


def test_the_shares_are_no_part_of_step_1_3a() -> None:
    plain = minutes(*roster())
    assert minutes(*roster(), share("A3", 1, 0.6), share("B10", 2, 0.5)) == plain


# B12: the user's own word on a player's minutes.


def manual(name: str, player: int, number: float) -> Value:
    return Value("B12", name, team_id=LAKERS, player_id=player, number=number)


def test_a_cap_lowers_a_players_ceiling_and_his_teammates_take_up_the_rest() -> None:
    given = minutes(*roster(full=30.0), manual("cap", 1, 16.0), full_strength=True)
    # He is held to 16, and the seven others share the other 224.
    assert given[1] == 16.0 and given[2] == 32.0
    # A cap above what he would play changes nothing.
    assert minutes(*roster(full=30.0), manual("cap", 1, 36.0), full_strength=True) == dict.fromkeys(
        PLAYERS, 30.0
    )
    [capped] = [
        player
        for player in player_minutes(context(*roster(full=30.0), manual("cap", 1, 16.0)))
        if player.player_id == 1
    ]
    assert (capped.start, capped.ceiling, capped.minutes) == (16.0, 16.0, 16.0)


def test_a_target_fixes_a_players_minutes_and_his_teammates_are_scaled_around_them() -> None:
    # Up: he plays 38, past the 35 a reserve's ceiling would allow, and the others give up 8.
    up = minutes(*roster(full=30.0), manual("target", 1, 38.0), full_strength=True)
    assert up[1] == 38.0 and up[2] == pytest.approx(202 / 7, abs=1e-6)
    # Down: nine players of 30 are more than a game holds, so everyone is scaled down but him.
    nine = [*roster(full=30.0), Value("B3", "minutes", team_id=LAKERS, player_id=9, number=30.0)]
    plain = minutes(*nine, full_strength=True)
    assert plain[1] == pytest.approx(240 / 9, abs=1e-6)
    down = minutes(*nine, manual("target", 1, 30.0), full_strength=True)
    assert down[1] == 30.0 and down[2] == pytest.approx(210 / 8, abs=1e-6)
    assert sum(down.values()) == pytest.approx(240.0)


def test_a_target_counts_by_the_players_chance_of_playing_for_his_teammates() -> None:
    # He is even to play, and plays 38 if he does. The others are scaled to 240 less the 19 expected
    # of him, and his own minutes are for a game he plays in.
    given = minutes(*roster(full=30.0, chances={1: 0.5}), manual("target", 1, 38.0), full_strength=True)
    assert given[1] == 38.0 and given[2] == pytest.approx(221 / 7, abs=1e-6)


def test_a_target_is_held_to_the_players_cap_and_stands_without_minutes_to_start_from() -> None:
    both = minutes(*roster(full=30.0), manual("target", 1, 30.0), manual("cap", 1, 24.0), full_strength=True)
    assert both[1] == 24.0 and both[2] == pytest.approx(216 / 7, abs=1e-6)
    # A ninth Laker has no game behind him, and the coach says he will play 20.
    new = minutes(*roster(full=30.0), manual("target", 9, 20.0), full_strength=True)
    assert new[9] == 20.0 and new[1] == pytest.approx(220 / 8, abs=1e-6)
    # A cap alone gives him nothing: there is nothing for it to hold.
    assert 9 not in minutes(*roster(full=30.0), manual("cap", 9, 20.0), full_strength=True)


def test_targets_past_what_the_game_holds_leave_the_others_none() -> None:
    fixed = [manual("target", player, 48.0) for player in range(1, 7)]
    given = minutes(*roster(full=30.0), *fixed, full_strength=True)
    assert [given[player] for player in (1, 6, 7, 8)] == [48.0, 48.0, 0.0, 0.0]


def test_a_minutes_override_is_no_part_of_step_1_3a() -> None:
    plain = minutes(*roster())
    assert minutes(*roster(), manual("cap", 1, 16.0), manual("target", 2, 38.0)) == plain


def test_a_games_minutes_are_worked_out_once_for_a_context(monkeypatch: pytest.MonkeyPatch) -> None:
    worked: list[tuple[bool, bool]] = []
    real = baseline._worked_minutes

    def counted(context: Context, *, full_strength: bool, margin: bool) -> tuple[PlayerMinutes, ...]:
        worked.append((full_strength, margin))
        return real(context, full_strength=full_strength, margin=margin)

    monkeypatch.setattr(baseline, "_worked_minutes", counted)
    spread = Value("I1", "margin_spread", number=12.0)
    weight = Value("I4", "weight", number=1.0)
    made = context(*ANCHORS, spread, weight, *roster(full=30.0))
    first = player_minutes(made)
    # The scores, the lines and the ranges all start from the same minutes.
    assert team_scores(made) is not None and margin_bands(made) is not None
    assert len(player_lines(made)) == len(player_ranges(made)) == len(first)
    assert sorted(worked) == sorted(set(worked)) and (True, True) in worked
    # Each caller has a list of its own, so one that changes its list changes nobody else's.
    again = player_minutes(made)
    assert again == first and again is not first
    # Step 1.3a's minutes are other minutes, and another context starts again.
    player_minutes(made, full_strength=False)
    player_minutes(replace(made, values=made.values[:-1]))
    assert worked.count((False, True)) == 1 and worked.count((True, True)) == 2
