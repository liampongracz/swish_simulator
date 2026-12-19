"""Step 1.3d's shares of a player's minutes: in his first games back from an absence (A3), through a
listing (A1) and on a heavy night (B10).

Each share is counted from a few made-up past games planted by hand, so each one is a sum a person can
do. A share is a player's minutes against his level, over the same for the normal games, pulled toward
1 by k player-games. A past game is read at each of the three runs' cutoffs and counts once.
"""

from datetime import date, datetime
from pathlib import Path

import pytest

from swish.common import Paths
from swish.db import visit
from swish.features import Context, availability, build_context, read_registry
from swish.features.minutes import margin_band, margin_names, margin_share, workload_band
from tests.features.helpers import (
    CELTICS,
    LAKERS,
    NUGGETS,
    add_game,
    add_injury_row,
    add_player_game,
    add_roster_spell,
    batch,
    database,
    eastern,
    writing,
)
from tests.features.test_team_strength import settings

LEBRON, AUSTIN, RUI = 11, 12, 13
NIKOLA, JAMAL, AARON = 21, 22, 23
ROSTER = {LAKERS: (LEBRON, AUSTIN, RUI), NUGGETS: (NIKOLA, JAMAL, AARON)}
# Tuesday 20 January 2026, the Lakers at Denver. The fits are as of Monday the 19th.
GAME, GAME_DAY = "0022500615", date(2026, 1, 20)
AFTERNOON = eastern(GAME_DAY, 17)
# Five games of the two before it, every other day.
EARLIER = {"0022500540": 8, "0022500550": 10, "0022500560": 12, "0022500570": 14, "0022500580": 16}
K = 2.0


@pytest.fixture
def paths(home: Path) -> Paths:
    paths = database(home)
    with batch(paths):
        add_game(paths, GAME, GAME_DAY, LAKERS, NUGGETS, status="scheduled")
        for team, players in ROSTER.items():
            for player in players:
                add_roster_spell(paths, player, team, eastern(date(2025, 10, 1), 12))
    return paths


def build(paths: Paths, cutoff: datetime = AFTERNOON, **changes: dict[str, object]) -> Context:
    # The registry has switched off B10's two shares. Here both are given unless a test says not.
    shares = {"A1": {"k": K}, "A3": {"k": K}, "B10": {"k": K, "workload_minutes": 1.0, "margin_minutes": 1.0}}
    registry = read_registry(settings(**(shares | changes)))
    with visit(paths) as db:
        return build_context(db, paths, registry, GAME, cutoff, cached=False)


def played(paths: Paths, did: dict[int, str], minutes: dict[int, list[float]] | None = None) -> None:
    """The five earlier games. ``did`` says, for a player, what he did in each, oldest first: P played,
    C sat by the coach's decision and X was inactive. Everyone else played every game. A player
    played 30 minutes in each game unless ``minutes`` gives his own, one for each game he played."""
    with batch(paths):
        left = {player: list(mine) for player, mine in (minutes or {}).items()}
        for place, (game_id, day) in enumerate(EARLIER.items()):
            add_game(paths, game_id, date(2026, 1, day), LAKERS, NUGGETS)
            for team, players in ROSTER.items():
                for player in players:
                    what = did.get(player, "PPPPP")[place]
                    if what == "P":
                        seconds = round(60 * (left[player].pop(0) if player in left else 30.0))
                        add_player_game(paths, game_id, player, team, seconds=seconds)
                    elif what == "C":
                        add_player_game(
                            paths, game_id, player, team, status="dnp_coach", reason="DNP - Coach's Decision"
                        )
                    else:
                        add_player_game(paths, game_id, player, team, status="inactive")


def of(context: Context, feature: str, name: str, player_id: int = LEBRON) -> float | None:
    team = LAKERS if player_id < 20 else NUGGETS
    return context.number(feature, name, team_id=team, player_id=player_id)


def pulled(*groups: tuple[float, float]) -> float:
    """A share pulled toward 1 through layers, each a number of player-games and their share."""
    share = 1.0
    for games, own in groups:
        share = (games * own + K * share) / (games + K)
    return share


# A3: return from absence.


@pytest.mark.parametrize(
    ("did", "back", "absence"),
    [
        # Missing three or more going into tonight: tonight is his first game back.
        ("PPXXX", 1, 3),
        ("PXXXX", 1, 4),
        # Back from three, he has been available for one and then two games since.
        ("XXXPX", 2, 3),
        ("XXXPP", 3, 3),
        # Sitting by the coach's decision is being available.
        ("XXXCP", 3, 3),
    ],
)
def test_games_back_counts_the_games_he_was_available_for_since_an_absence_of_three(
    paths: Paths, did: str, back: int, absence: int
) -> None:
    played(paths, {LEBRON: did})
    context = build(paths)
    assert (of(context, "A3", "games_back"), of(context, "A3", "absence_games")) == (back, absence)


@pytest.mark.parametrize("did", ["PPPPP", "PXXPP", "PPPXX"])
def test_a_player_with_no_absence_of_three_games_has_no_return(paths: Paths, did: str) -> None:
    played(paths, {LEBRON: did})
    context = build(paths)
    assert [value.name for value in context.of("A3") if value.player_id == LEBRON] == []


def test_the_ramp_is_the_share_of_his_level_before_the_absence_players_played_on_their_return(
    paths: Paths,
) -> None:
    # LeBron played 30 minutes, missed three games and came back for 15: half his level. Everyone
    # else played their 30 every game, which is the normal share of 1. Austin has missed the last
    # three, so tonight would be his first game back from three games.
    played(paths, {LEBRON: "PXXXP", AUSTIN: "PPXXX"}, {LEBRON: [30.0, 15.0]})
    context = build(paths)
    # The share for a first game back after three to five games, pulled toward the first game back
    # over every length, and that toward 1.
    share = pulled((1, 0.5), (1, 0.5))
    assert of(context, "A3", "minutes_share", AUSTIN) == pytest.approx(share, abs=1e-6)
    # LeBron is in his second game back, which no player has been in: the share is 1.
    assert of(context, "A3", "games_back") == 2
    assert of(context, "A3", "minutes_share") == 1.0


def test_a_long_absence_has_its_own_ramp(paths: Paths) -> None:
    played(paths, {LEBRON: "PXXXP", AUSTIN: "PPXXX"}, {LEBRON: [30.0, 15.0]})
    # Rui hasn't played this season: his absence is five games, in the same band as three.
    with visit(paths) as db:
        db.execute(
            "UPDATE core.player_games SET status = 'inactive', seconds = NULL WHERE player_id = ?", [RUI]
        )
    context = build(paths)
    assert of(context, "A3", "absence_games", RUI) == 5
    assert of(context, "A3", "minutes_share", RUI) == of(context, "A3", "minutes_share", AUSTIN)
    assert availability.absence_band(5) == 1 and availability.absence_band(6) == 2
    assert availability.absence_band(21) == 4


def test_a_player_below_ten_minutes_says_nothing_of_the_ramp(paths: Paths) -> None:
    # LeBron played 8 minutes before his absence: his return isn't measured.
    played(paths, {LEBRON: "PXXXP", AUSTIN: "PPXXX"}, {LEBRON: [8.0, 2.0]})
    assert of(build(paths), "A3", "minutes_share", AUSTIN) == 1.0


def benched(paths: Paths, player_id: int, *game_ids: str) -> None:
    """Have a player come off the bench in some games he played."""
    with writing(paths) as db:
        for game_id in game_ids:
            db.execute(
                "UPDATE core.player_games SET is_starter = FALSE WHERE player_id = ? AND game_id = ?",
                [player_id, game_id],
            )


def test_a_returning_starters_chance_to_start_is_the_share_of_such_players_who_did(paths: Paths) -> None:
    # LeBron started, missed three games and came off the bench on his return. Austin, a starter,
    # has missed the last three, so tonight would be his first game back.
    played(paths, {LEBRON: "PXXXP", AUSTIN: "PPXXX", RUI: "PPXXX"})
    benched(paths, LEBRON, "0022500580")
    # Rui came off the bench before his absence: his return says nothing of who starts.
    benched(paths, RUI, "0022500540", "0022500550")
    context = build(paths)
    # One returning starter, who didn't start: none of one, pulled toward the first game back over
    # every length and that toward 1.
    assert of(context, "A3", "start_share", AUSTIN) == pytest.approx(pulled((1, 0.0), (1, 0.0)), abs=1e-6)
    assert "start_share" not in [value.name for value in context.of("A3") if value.player_id == RUI]
    assert of(context, "A3", "minutes_share", RUI) is not None
    # LeBron is in his second game back, which no starter has been in: he is taken to start.
    assert of(context, "A3", "start_share") == 1.0


def test_a_returning_starter_who_started_counts_toward_the_share(paths: Paths) -> None:
    # LeBron came back off the bench and Nikola came back as a starter: one of two.
    played(paths, {LEBRON: "PXXXP", NIKOLA: "PXXXP", AUSTIN: "PPXXX"})
    benched(paths, LEBRON, "0022500580")
    half = pulled((2, 0.5), (2, 0.5))
    assert of(build(paths), "A3", "start_share", AUSTIN) == pytest.approx(half, abs=1e-6)


# A1: playing through a listing.


def listed_before(paths: Paths, game_id: str, day: int, status: str, reason: str | None = "injury") -> None:
    add_injury_row(
        paths, eastern(date(2026, 1, day), 8), game_id, LAKERS, "James, LeBron", status,
        player_id=LEBRON, reason_category=reason,
    )  # fmt: skip


def test_a_listed_players_share_is_what_players_played_through_that_listing(paths: Paths) -> None:
    # LeBron was listed as questionable all day before the last game, and played 21 of his 30.
    played(paths, {}, {LEBRON: [30.0, 30.0, 30.0, 30.0, 21.0]})
    listed_before(paths, "0022500580", 16, "questionable")
    listed_before(paths, GAME, 20, "questionable")
    context = build(paths)
    status = pulled((1, 0.7))
    assert of(context, "A1", "minutes_share") == pytest.approx(pulled((1, 0.7), (1, 0.7)), abs=1e-6)
    assert status == pytest.approx(0.9)
    # Austin isn't listed and has no share.
    assert of(context, "A1", "minutes_share", AUSTIN) is None


def test_a_reason_nobody_played_through_has_the_statuss_share(paths: Paths) -> None:
    played(paths, {}, {LEBRON: [30.0, 30.0, 30.0, 30.0, 21.0]})
    listed_before(paths, "0022500580", 16, "questionable")
    listed_before(paths, GAME, 20, "questionable", "rest")
    assert of(build(paths), "A1", "minutes_share") == pytest.approx(pulled((1, 0.7)), abs=1e-6)


def test_the_listing_share_is_left_out_when_the_registry_switches_it_off(paths: Paths) -> None:
    played(paths, {}, {LEBRON: [30.0, 30.0, 30.0, 30.0, 21.0]})
    listed_before(paths, "0022500580", 16, "questionable")
    listed_before(paths, GAME, 20, "questionable")
    context = build(paths, A1={"k": K, "listing_minutes": 0.0})
    assert of(context, "A1", "minutes_share") is None
    assert of(context, "A1", "games_missed") == 0


def test_a_listed_player_in_his_ramp_is_measured_for_the_ramp_alone(paths: Paths) -> None:
    # LeBron came back from three games listed as probable, and played 15 of his 30. That says what a
    # first game back is, and nothing of what probable is.
    played(paths, {LEBRON: "PXXXP", AUSTIN: "PPXXX"}, {LEBRON: [30.0, 15.0]})
    listed_before(paths, "0022500580", 16, "probable")
    listed_before(paths, GAME, 20, "probable")
    context = build(paths)
    assert of(context, "A3", "minutes_share", AUSTIN) == pytest.approx(pulled((1, 0.5), (1, 0.5)), abs=1e-6)
    assert of(context, "A1", "minutes_share") == 1.0


# B10: recent workload.


def test_workload_gives_each_teams_nights_and_each_players_minutes_in_the_days_before(paths: Paths) -> None:
    played(paths, {}, {LEBRON: [30.0, 30.0, 30.0, 31.0, 32.0]})
    # The Lakers also hosted the Celtics on the 18th and visited them on the 19th: tonight is their
    # second night and their third game in four. The Nuggets have neither.
    for game_id, day, away, home, minutes in (
        ("0022500590", 18, CELTICS, LAKERS, 33),
        ("0022500600", 19, LAKERS, CELTICS, 34),
    ):
        add_game(paths, game_id, date(2026, 1, day), away, home)
        add_player_game(paths, game_id, LEBRON, LAKERS, seconds=60 * minutes)
    context = build(paths)
    assert context.number("B10", "second_night", team_id=LAKERS) == 1.0
    assert context.number("B10", "third_in_four", team_id=LAKERS) == 1.0
    assert context.number("B10", "second_night", team_id=NUGGETS) == 0.0
    assert context.number("B10", "third_in_four", team_id=NUGGETS) == 0.0
    # The 7 days before the 20th are the 13th to the 19th, and the 3 days the 17th to the 19th.
    assert of(context, "B10", "minutes_7_days") == 31.0 + 32.0 + 33.0 + 34.0
    assert of(context, "B10", "minutes_3_days") == 33.0 + 34.0
    assert of(context, "B10", "minutes_7_days", RUI) == 60.0
    # Nobody has played a second night that was a third in four: each Laker's share is 1, on k alone.
    # Every night before was a normal one, so a normal night's share is 1 too, on the 25 player-nights
    # of starters of 30 minutes or more: 12 Nuggets', 8 of Austin and Rui, and 5 of LeBron.
    shares = {
        value.player_id: (value.number, value.sample)
        for value in context.of("B10")
        if value.name == "minutes_share"
    }
    assert shares == {
        LEBRON: (1.0, K), AUSTIN: (1.0, K), RUI: (1.0, K),
        NIKOLA: (1.0, 25 + K), JAMAL: (1.0, 25 + K), AARON: (1.0, 25 + K),
    }  # fmt: skip


def test_a_preseason_game_counts_toward_a_third_in_four_as_it_does_toward_the_teams_rest(
    paths: Paths,
) -> None:
    played(paths, {})
    # The Lakers hosted the Celtics on the 18th, and played them again on the 19th in a game the
    # schedule has as the preseason's. Rest (G1) counts a game of any kind. Before the review
    # workload left the preseason's out, and the two disagreed about the same night.
    add_game(paths, "0022500590", date(2026, 1, 18), CELTICS, LAKERS)
    add_game(paths, "0012500099", date(2026, 1, 19), LAKERS, CELTICS, season_type="preseason")
    context = build(paths)
    assert context.number("G1", "is_three_in_four", team_id=LAKERS) == 1.0
    assert context.number("B10", "third_in_four", team_id=LAKERS) == 1.0
    assert context.number("B10", "second_night", team_id=LAKERS) == 1.0
    assert context.number("B10", "third_in_four", team_id=NUGGETS) == 0.0


def test_a_second_nights_share_is_what_players_of_that_level_played_on_one(paths: Paths) -> None:
    # Four games, the last two on back-to-back nights, the 12th and 13th, and another last night.
    days = {"0022500500": 5, "0022500530": 9, "0022500560": 12, "0022500565": 13, "0022500600": 19}
    for game_id, day in days.items():
        add_game(paths, game_id, date(2026, 1, day), LAKERS, NUGGETS)
        for team, players in ROSTER.items():
            for player in players:
                minutes = 24 if (player, day) == (LEBRON, 13) else 30
                add_player_game(paths, game_id, player, team, seconds=60 * minutes)
    context = build(paths)
    # On the 13th the six players, all starters, had averaged 30 and played 174 of their 180. Over
    # every night of starters of 30 minutes or more, 18 player-nights, they played 534 of 540.
    share = pulled((6, (174 / 180) / (534 / 540)))
    assert of(context, "B10", "minutes_share", AUSTIN) == pytest.approx(share, abs=1e-6)
    assert of(context, "B10", "minutes_share", NIKOLA) == pytest.approx(share, abs=1e-6)
    # LeBron's level is now 28.8, in the band below, where nobody has played a second night.
    assert of(context, "B10", "minutes_share") == 1.0


def test_a_reserves_share_is_fitted_apart_from_a_starters(paths: Paths) -> None:
    # As above, but Rui and Aaron came off the bench every night, and on the 13th each played 36.
    days = {"0022500500": 5, "0022500530": 9, "0022500560": 12, "0022500565": 13, "0022500600": 19}
    for game_id, day in days.items():
        add_game(paths, game_id, date(2026, 1, day), LAKERS, NUGGETS)
        for team, players in ROSTER.items():
            for player in players:
                minutes = 36 if player in (RUI, AARON) and day == 13 else 30
                add_player_game(
                    paths, game_id, player, team, seconds=60 * minutes, starter=player not in (RUI, AARON)
                )
    context = build(paths)
    # The reserves played 72 of their 60 on the second night, and 192 of 180 over every night. The
    # starters played every night alike.
    assert of(context, "B10", "minutes_share", RUI) == pytest.approx(
        pulled((2, (72 / 60) / (192 / 180))), abs=1e-6
    )
    assert of(context, "B10", "minutes_share", AUSTIN) == pytest.approx(pulled((4, 1.0)), abs=1e-6)


def test_a_spot_start_counts_in_the_role_the_player_had_before_the_night(paths: Paths) -> None:
    # Rui and Aaron come off the bench, but on the second night, the 13th, Rui started and played 36.
    days = {"0022500500": 5, "0022500530": 9, "0022500560": 12, "0022500565": 13, "0022500600": 19}
    for game_id, day in days.items():
        add_game(paths, game_id, date(2026, 1, day), LAKERS, NUGGETS)
        for team, players in ROSTER.items():
            for player in players:
                spot = (player, day) == (RUI, 13)
                minutes = 36 if spot else 30
                starter = spot or player not in (RUI, AARON)
                add_player_game(paths, game_id, player, team, seconds=60 * minutes, starter=starter)
    context = build(paths)
    # Whether he would start wasn't known before the tip, so his night counts with the reserves', as
    # he came off the bench the night before: 66 of their 60 on the second night, and 186 of 180 over
    # every night. The starters played every night alike.
    assert of(context, "B10", "minutes_share", RUI) == pytest.approx(
        pulled((2, (66 / 60) / (186 / 180))), abs=1e-6
    )
    assert of(context, "B10", "minutes_share", AUSTIN) == pytest.approx(pulled((4, 1.0)), abs=1e-6)


def test_the_workload_share_is_left_out_when_the_registry_switches_it_off(paths: Paths) -> None:
    days = {"0022500500": 5, "0022500530": 9, "0022500560": 12, "0022500565": 13, "0022500600": 19}
    for game_id, day in days.items():
        add_game(paths, game_id, date(2026, 1, day), LAKERS, NUGGETS)
        for team, players in ROSTER.items():
            for player in players:
                add_player_game(paths, game_id, player, team, seconds=60 * 30)
    context = build(paths, B10={"k": K, "workload_minutes": 0.0})
    assert of(context, "B10", "minutes_share", AUSTIN) is None
    # The night and the minutes of the days before are still given. Tonight follows last night's game,
    # the 19th, where he played 30.
    assert context.number("B10", "second_night", team_id=LAKERS) == 1.0
    assert of(context, "B10", "minutes_3_days", AUSTIN) == 30.0


# B10: the share of a player's minutes by how far apart the game ends.

# Five games every few days, the last of them last night. The fit is as of Monday the 19th.
MARGIN_DAYS = {"0022500500": 5, "0022500530": 9, "0022500560": 12, "0022500565": 13, "0022500600": 19}


def margin_games(
    paths: Paths, minutes_in_the_blowout: dict[int, int], reserves: tuple[int, ...] = ()
) -> None:
    """The five games, each ending 5 apart but the one of the 13th, which ends 25 apart. Everyone
    plays 30 minutes in each, but for the minutes given for the blowout."""
    with batch(paths):
        for game_id, day in MARGIN_DAYS.items():
            score = (100, 125) if day == 13 else (100, 105)
            add_game(paths, game_id, date(2026, 1, day), LAKERS, NUGGETS, score=score)
            for team, players in ROSTER.items():
                for player in players:
                    minutes = minutes_in_the_blowout.get(player, 30) if day == 13 else 30
                    add_player_game(
                        paths, game_id, player, team, seconds=60 * minutes, starter=player not in reserves
                    )


def test_a_margins_share_is_what_players_of_that_role_and_level_played_in_such_games(paths: Paths) -> None:
    margin_games(paths, {LEBRON: 24})
    context = build(paths)
    # In the blowout the six, all starters, had averaged 30 and played 174 of their 180. Over the
    # three games before Monday that have a game before them, 18 player-games, they played 534 of 540.
    usual = 534 / 540
    shares = [of(context, "B10", margin_share(name), AUSTIN) for name in margin_names()]
    assert shares == pytest.approx(
        [pulled((12, 1.0 / usual)), 1.0, pulled((6, (174 / 180) / usual)), 1.0], abs=1e-6
    )
    assert margin_names() == ("under_10", "10_to_19", "20_to_29", "30_or_more")
    # A share has the player-games behind it, and one no game is behind stands on the pull alone.
    samples = {
        value.name: value.sample
        for value in context.of("B10")
        if value.player_id == NIKOLA and value.name.startswith("margin_share")
    }
    assert samples == {
        "margin_share_under_10": 12 + K, "margin_share_10_to_19": K,
        "margin_share_20_to_29": 6 + K, "margin_share_30_or_more": K,
    }  # fmt: skip
    # LeBron's level is now 28.8, in the band below, where nobody has played.
    assert [of(context, "B10", margin_share(name)) for name in margin_names()] == [1.0] * 4


def test_a_reserves_share_by_the_margin_is_fitted_apart_from_a_starters(paths: Paths) -> None:
    # Rui and Aaron come off the bench, and each played 36 in the blowout.
    margin_games(paths, {RUI: 36, AARON: 36}, reserves=(RUI, AARON))
    context = build(paths)
    # The reserves played 72 of their 60 in the blowout, and 192 of 180 over the three games.
    assert of(context, "B10", margin_share("20_to_29"), RUI) == pytest.approx(
        pulled((2, (72 / 60) / (192 / 180))), abs=1e-6
    )
    assert of(context, "B10", margin_share("under_10"), RUI) == pytest.approx(
        pulled((4, 1.0 / (192 / 180))), abs=1e-6
    )
    # The starters played every game alike.
    assert of(context, "B10", margin_share("20_to_29"), AUSTIN) == pytest.approx(1.0, abs=1e-6)


def test_the_share_by_the_margin_is_as_of_the_latest_monday_and_can_be_switched_off(paths: Paths) -> None:
    margin_games(paths, {LEBRON: 24})
    before = of(build(paths), "B10", margin_share("under_10"), AUSTIN)
    # Last night's game, the 19th, ended 5 apart and waits for the next Monday.
    assert before == pytest.approx(pulled((12, 540 / 534)), abs=1e-6)
    off = build(paths, B10={"k": K, "margin_minutes": 0.0})
    assert not [value.name for value in off.of("B10") if value.name.startswith("margin_share")]
    assert of(off, "B10", "minutes_3_days", AUSTIN) == 30.0


def test_the_bands_of_a_games_margin() -> None:
    assert [margin_band(margin) for margin in (1, 9, 10, -10, 19, 20, -29, 30, 54)] == [
        0, 0, 1, 1, 1, 2, 2, 3, 3,
    ]  # fmt: skip
    assert margin_share("20_to_29") == "margin_share_20_to_29"


def test_the_bands_of_a_players_level() -> None:
    assert [workload_band(level) for level in (None, 9.9, 10.0, 19.9, 20.0, 30.0, 44.0)] == [
        0,
        0,
        1,
        1,
        2,
        3,
        3,
    ]
