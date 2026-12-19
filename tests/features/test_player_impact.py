"""The roster adjustment's features: player impact (I3) and the lineups a team's rating was earned
with (I4).

Impact is fitted on made-up stints with each player's offense and defense planted in them and no
noise, so the fit has one right answer. With nearly no pull it must find that answer, and with the
pull it must land between the answer and the average. With the box-score prior it is held to the
same regression worked out the long way.
"""

from collections.abc import Mapping
from datetime import date, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from swish.common import FeaturesSettings, Paths
from swish.db import visit
from swish.features import Context, build_context, read_registry, team_strength
from swish.features.leaks import check
from tests.features.helpers import (
    LAKERS,
    NUGGETS,
    add_game,
    add_player_game,
    add_roster_spell,
    add_stint,
    batch,
    database,
    eastern,
    finish_game,
    registry_with,
    repo_registry,
)

# What is planted. Each team's offense adds to nothing and so does its defense, so the league's
# average is the league's and no effect can hide in another.
LEAGUE, EDGE = 110, 4
OFFENSE = {11: 3, 12: 1, 13: 0, 14: -1, 15: -1, 16: -2, 21: 2, 22: 2, 23: -1, 24: 0, 25: -2, 26: -1}
DEFENSE = {11: -1, 12: 0, 13: 2, 14: -1, 15: 1, 16: -1, 21: 1, 22: -2, 23: 0, 24: 1, 25: 1, 26: -1}
PLAYERS = {LAKERS: (11, 12, 13, 14, 15, 16), NUGGETS: (21, 22, 23, 24, 25, 26)}
# The seconds each player plays in a game. A team's come to 240 minutes.
SECONDS = dict(zip((11, 12, 13, 14, 15, 16), (2700, 2700, 2400, 2400, 2400, 1800), strict=True)) | dict(
    zip((21, 22, 23, 24, 25, 26), (2880, 2880, 2880, 2160, 1800, 1800), strict=True)
)

# Tuesday 20 January 2026: the Lakers at Denver. The fit is as of Monday the 19th.
GAME, GAME_DAY = "0022500615", date(2026, 1, 20)
FIRST, SECOND = "0022500500", "0022500510"
AFTERNOON = eastern(GAME_DAY, 17)
# Nearly no pull: a penalty too small to move an effect in its fourth decimal place.
BARELY = 1e-6
NEAR = 1e-4
NO_DECAY: dict[str, object] = {"half_life_games": None}
ALONE: dict[str, object] = {"k": BARELY, "box_prior": 0.0} | NO_DECAY


def settings(**changes: Mapping[str, object]) -> FeaturesSettings:
    """The repository's registry with some features' numbers changed: I3={"k": 1.0}. A name the
    entry doesn't have is one of its tuned numbers."""
    kept = repo_registry().features
    changed = {}
    for feature_id, change in changes.items():
        entry = kept[feature_id]
        fields = {name: value for name, value in change.items() if name in type(entry).model_fields}
        tuned = {name: value for name, value in change.items() if name not in fields}
        changed[feature_id] = entry.model_copy(update=fields | {"tuned": entry.tuned | tuned})
    return registry_with(changed)


def build(paths: Paths, registry: FeaturesSettings | None = None, cutoff: datetime = AFTERNOON) -> Context:
    with visit(paths) as db:
        return build_context(db, paths, read_registry(registry or settings()), GAME, cutoff, cached=False)


def fives(team_id: int) -> list[tuple[int, ...]]:
    """A team's six fives: each one leaves a different player out."""
    return [tuple(player for player in PLAYERS[team_id] if player != out) for out in PLAYERS[team_id]]


def played(
    paths: Paths, game_id: str, day: date, home: int, away: int, *, sits: tuple[int, ...] = (), **game: object
) -> None:
    """A finished game of 36 stints: every five of the home team against every five of the visitor,
    100 possessions each way. A team's points in a stint are the league's average, its five's
    offense, the other five's defense, and half the home edge more or less. Each player has a line
    in the box score, but for those in ``sits``."""
    with batch(paths):
        add_game(paths, game_id, day, away, home, score=(3960, 3960), possessions=(3600, 3600), **game)  # type: ignore[arg-type]
        seq = 0
        for home_five in fives(home):
            for away_five in fives(away):
                seq += 1
                home_points = LEAGUE + sum(OFFENSE[p] for p in home_five) + sum(DEFENSE[p] for p in away_five)
                away_points = LEAGUE + sum(OFFENSE[p] for p in away_five) + sum(DEFENSE[p] for p in home_five)
                add_stint(
                    paths, game_id, seq, home_five, away_five, (100, home_points + EDGE // 2),
                    (100, away_points - EDGE // 2),
                )  # fmt: skip
        for team_id in (home, away):
            for player_id in PLAYERS[team_id]:
                if player_id not in sits:
                    add_player_game(paths, game_id, player_id, team_id, SECONDS[player_id])


@pytest.fixture
def paths(home: Path) -> Paths:
    """The two teams have met twice, once on each floor, and meet again on the 20th."""
    paths = database(home)
    with batch(paths):
        add_game(paths, GAME, GAME_DAY, LAKERS, NUGGETS, status="scheduled")
        played(paths, FIRST, date(2026, 1, 5), LAKERS, NUGGETS)
        played(paths, SECOND, date(2026, 1, 7), NUGGETS, LAKERS)
        for team_id, players in PLAYERS.items():
            for player_id in players:
                add_roster_spell(paths, player_id, team_id, eastern(date(2026, 1, 1), 9))
    return paths


def impact(context: Context) -> dict[int | None, tuple[float | None, float | None]]:
    found: dict[int | None, list[float | None]] = {}
    for value in context.of("I3"):
        found.setdefault(value.player_id, [None, None])[value.name == "defense_per_100"] = value.number
    return {player_id: (offense, defense) for player_id, (offense, defense) in found.items()}


def usual(context: Context, team_id: int) -> tuple[float | None, float | None]:
    return (
        context.number("I4", "usual_offense_per_100", team_id=team_id),
        context.number("I4", "usual_defense_per_100", team_id=team_id),
    )


def near(pairs: Mapping[int, tuple[float, float]]) -> Any:
    """Each player's offense and defense, each to within a ten-thousandth."""
    return {
        player: (pytest.approx(offense, abs=NEAR), pytest.approx(defense, abs=NEAR))
        for player, (offense, defense) in pairs.items()
    }


PLANTED = near({player: (OFFENSE[player], DEFENSE[player]) for player in OFFENSE})

# I3: player impact.


def test_planted_impact_is_found_when_nothing_pulls_it(paths: Paths) -> None:
    context = build(paths, settings(I3=ALONE))
    assert impact(context) == PLANTED
    # Each value is the player's, with his team.
    assert {(value.team_id, value.player_id) for value in context.of("I3")} == {
        (team_id, player_id) for team_id, players in PLAYERS.items() for player_id in players
    }
    # He was on the floor for 30 of his team's 36 stints in each game: 60 hundreds of possessions.
    assert all(value.sample == pytest.approx(60, abs=NEAR) for value in context.of("I3"))


def test_the_pull_moves_an_impact_toward_the_average_and_never_past_it(paths: Paths) -> None:
    pulled = impact(build(paths, settings(I3={"k": 20.0, "box_prior": 0.0} | NO_DECAY)))
    harder = impact(build(paths, settings(I3={"k": 200.0, "box_prior": 0.0} | NO_DECAY)))
    for player, (offense, defense) in pulled.items():
        assert player is not None and offense is not None and defense is not None
        for mine, planted, more in (
            (offense, OFFENSE[player], harder[player][0]),
            (defense, DEFENSE[player], harder[player][1]),
        ):
            assert more is not None
            if planted:
                assert 0 < mine / planted < 1 and 0 < more / planted < mine / planted
            else:
                assert abs(mine) < 0.5
    # The sample counts the pull as that many more hundreds of possessions.
    context = build(paths, settings(I3={"k": 20.0, "box_prior": 0.0} | NO_DECAY))
    assert all(value.sample == pytest.approx(80, abs=NEAR) for value in context.of("I3"))


def test_garbage_time_the_preseason_and_the_week_of_the_game_are_left_out(paths: Paths) -> None:
    lakers, nuggets = fives(LAKERS)[0], fives(NUGGETS)[0]
    # A stint that starts 25 points apart with five minutes left, in which the Lakers score 300.
    add_stint(
        paths, FIRST, 40, lakers, nuggets, (100, 300), (100, 110), start_seconds=2600.0, start_margin=-25
    )
    # The same score in a preseason game, and in a game played on the Monday the fit is as of.
    add_game(
        paths,
        "0012500001",
        date(2025, 10, 10),
        NUGGETS,
        LAKERS,
        season_type="preseason",
        possessions=(100, 100),
    )
    add_stint(paths, "0012500001", 1, lakers, nuggets, (100, 300), (100, 110))
    add_game(paths, "0022500600", date(2026, 1, 19), NUGGETS, LAKERS, possessions=(100, 100))
    add_stint(paths, "0022500600", 1, lakers, nuggets, (100, 300), (100, 110))
    assert impact(build(paths, settings(I3=ALONE))) == PLANTED
    # A close stint late in the game counts, and so does one far apart early in it.
    add_stint(
        paths, FIRST, 41, lakers, nuggets, (100, 300), (100, 110), start_seconds=2600.0, start_margin=-19
    )
    assert impact(build(paths, settings(I3=ALONE))) != PLANTED


def test_a_game_a_week_later_is_read_by_the_next_weeks_fit(paths: Paths) -> None:
    add_game(paths, "0022500600", date(2026, 1, 19), NUGGETS, LAKERS, possessions=(100, 100))
    add_stint(paths, "0022500600", 1, fives(LAKERS)[0], fives(NUGGETS)[0], (100, 300), (100, 110))
    add_game(paths, "0022500700", date(2026, 1, 27), LAKERS, NUGGETS, status="scheduled")
    with visit(paths) as db:
        registry = read_registry(settings(I3=ALONE))
        later = build_context(db, paths, registry, "0022500700", eastern(date(2026, 1, 27), 17), cached=False)
    assert impact(later) != PLANTED


def test_impact_is_given_for_the_rosters_and_for_whoever_played_for_either_team(paths: Paths) -> None:
    # A Laker who has never played, and a Nugget who has left the roster since he played.
    add_roster_spell(paths, 17, LAKERS, eastern(date(2026, 1, 15), 9))
    with visit(paths) as db:
        db.execute("DELETE FROM ref.rosters WHERE player_id = 26")
    context = build(paths, settings(I3=ALONE))
    assert impact(context) == PLANTED | {17: (0.0, 0.0)}
    # With no stint behind him, a player's sample is the pull alone.
    [sample] = {value.sample for value in context.of("I3") if value.player_id == 17}
    assert sample == pytest.approx(BARELY)


def test_with_no_stint_in_the_window_there_is_no_impact(home: Path) -> None:
    empty = database(home)
    add_game(empty, GAME, GAME_DAY, LAKERS, NUGGETS, status="scheduled")
    add_roster_spell(empty, 11, LAKERS, eastern(date(2026, 1, 1), 9))
    context = build(empty)
    assert context.of("I3") == ()
    assert [(value.name, value.number) for value in context.of("I4")] == [("weight", 1.0)]


def the_long_way(k: float) -> dict[int, tuple[float, float]]:
    """The fit with the box-score prior, worked out as one least-squares problem with a row for each
    observation and a row for each penalty. Every player has two games, his minutes are his planted
    seconds, and he scored 20 points in each."""
    players = sorted(OFFENSE)
    place = {player: index for index, player in enumerate(players)}
    count = len(players)
    minutes = np.array([2 * SECONDS[player] / 60 for player in players])
    a_game = minutes / (2 + team_strength.PRIOR_GAMES)
    league = 40 * count / minutes.sum()
    points = 36 * (40 + team_strength.PRIOR_MINUTES * league) / (minutes + team_strength.PRIOR_MINUTES)
    box = np.column_stack([a_game, points])
    # Every player has 60 hundreds of possessions behind him, so the weighted average is the plain one.
    box = (box - box.mean(axis=0)) / box.std(axis=0)
    terms = box.shape[1]
    width = 2 * count + 2 + 2 * terms
    rows, outcomes = [], []
    for home, away in ((LAKERS, NUGGETS), (NUGGETS, LAKERS)):
        for home_five in fives(home):
            for away_five in fives(away):
                for offense, defense, side in ((home_five, away_five, 1), (away_five, home_five, -1)):
                    row = np.zeros(width)
                    for player in offense:
                        row[place[player]] = 1.0
                        row[2 * count + 2 : 2 * count + 2 + terms] += box[place[player]]
                    for player in defense:
                        row[count + place[player]] = 1.0
                        row[2 * count + 2 + terms :] += box[place[player]]
                    row[2 * count], row[2 * count + 1] = 1.0, side * 0.5
                    rows.append(row)
                    outcomes.append(
                        LEAGUE
                        + sum(OFFENSE[p] for p in offense)
                        + sum(DEFENSE[p] for p in defense)
                        + side * EDGE / 2
                    )
    penalties = np.array([k] * (2 * count) + [0.0, 0.0] + [team_strength.BOX_PENALTY] * (2 * terms))
    design = np.vstack([np.array(rows), np.diag(np.sqrt(penalties))])
    solved, *_ = np.linalg.lstsq(design, np.concatenate([outcomes, np.zeros(width)]), rcond=None)
    said = box @ solved[2 * count + 2 : 2 * count + 2 + terms], box @ solved[2 * count + 2 + terms :]
    return {
        player: (
            float(solved[place[player]] + said[0][place[player]]),
            float(solved[count + place[player]] + said[1][place[player]]),
        )
        for player in players
    }


def test_with_the_box_score_prior_the_fit_is_the_same_regression_worked_out_the_long_way(
    paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The prior is fitted only on a league of players. Here 12 are let stand for one.
    monkeypatch.setattr(team_strength, "PRIOR_PLAYERS", 12)
    for k in (5.0, 60.0):
        found = impact(build(paths, settings(I3={"k": k} | NO_DECAY)))
        expected = the_long_way(k)
        assert found == near(expected)
    # It isn't the fit without the prior.
    assert impact(build(paths, settings(I3={"k": 60.0} | NO_DECAY))) != impact(
        build(paths, settings(I3={"k": 60.0, "box_prior": 0.0} | NO_DECAY))
    )


def test_a_player_with_no_box_score_has_the_prior_of_those_with_the_fewest_minutes(
    paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(team_strength, "PRIOR_PLAYERS", 12)
    add_roster_spell(paths, 17, LAKERS, eastern(date(2026, 1, 15), 9))
    found = impact(build(paths, settings(I3={"k": 60.0} | NO_DECAY)))
    # The tenth of players with the fewest minutes a game is the three with 30 minutes. Their own
    # part is pulled hard at this k, so he is near them and far from the Laker with the best offense.
    fewest = [found[player] for player in (16, 25, 26)]
    assert found[17][0] == pytest.approx(np.mean([offense for offense, _ in fewest]), abs=1.0)
    assert found[17] != (0.0, 0.0)


# I4: the lineups a team's rating was earned with.


def lineup(team_id: int, kind: Mapping[int, int], sits: tuple[int, ...] = ()) -> float:
    """The impact of a team's lineup in one game: its players' planted effects, each counted by his
    share of the team's seconds, times five."""
    players = [player for player in PLAYERS[team_id] if player not in sits]
    return 5 * sum(SECONDS[p] * kind[p] for p in players) / sum(SECONDS[p] for p in players)


def test_a_teams_usual_lineup_is_its_players_impact_by_their_share_of_its_minutes(paths: Paths) -> None:
    context = build(paths, settings(I3=ALONE, I4=NO_DECAY))
    assert context.number("I4", "weight") == 1.0
    for team_id in (LAKERS, NUGGETS):
        [expected] = near({team_id: (lineup(team_id, OFFENSE), lineup(team_id, DEFENSE))}).values()
        assert usual(context, team_id) == expected
    # Two games, counted evenly.
    assert {value.sample for value in context.of("I4") if value.team_id is not None} == {2.0}


def test_the_usual_lineup_weighs_a_teams_games_by_their_recency(home: Path) -> None:
    paths = database(home)
    add_game(paths, GAME, GAME_DAY, LAKERS, NUGGETS, status="scheduled")
    played(paths, FIRST, date(2026, 1, 5), LAKERS, NUGGETS)
    # The Lakers' best player sat the second game out.
    played(paths, SECOND, date(2026, 1, 7), NUGGETS, LAKERS, sits=(11,))
    with_him, without = lineup(LAKERS, OFFENSE), lineup(LAKERS, OFFENSE, sits=(11,))
    evenly = build(paths, settings(I3=ALONE, I4=NO_DECAY))
    assert usual(evenly, LAKERS)[0] == pytest.approx((with_him + without) / 2, abs=NEAR)
    # With a half-life of one game the later game weighs twice the earlier.
    lately = build(paths, settings(I3=ALONE, I4={"half_life_games": 1.0}))
    assert usual(lately, LAKERS)[0] == pytest.approx((with_him + 2 * without) / 3, abs=NEAR)
    [games] = {value.sample for value in lately.of("I4") if value.team_id == LAKERS}
    assert games == pytest.approx(9 / 5)
    # Nobody is on a roster here: impact is given for whoever played for either team.
    assert set(impact(evenly)) == set(OFFENSE)


def test_the_roster_adjustment_reads_nothing_from_after_the_cutoff(paths: Paths) -> None:
    # The game itself is played with a five that scores 300 and a player sitting out, and a game
    # like it follows.
    finish_game(paths, GAME, (3960, 3960), (3600, 3600))
    add_stint(paths, GAME, 1, fives(NUGGETS)[0], fives(LAKERS)[0], (100, 300), (100, 110))
    for team_id, players in PLAYERS.items():
        for player_id in players:
            if player_id != 12:
                add_player_game(paths, GAME, player_id, team_id, SECONDS[player_id])
    played(paths, "0022500630", date(2026, 1, 22), LAKERS, NUGGETS, sits=(12,))
    add_stint(paths, "0022500630", 40, fives(LAKERS)[0], fives(NUGGETS)[0], (100, 300), (100, 110))
    found = check(paths, read_registry(settings(I3=ALONE, I4=NO_DECAY)), AFTERNOON)
    assert found.leaks == ()
    # Both games had a result, stints and box score lines to forget.
    assert found.forgot("core.games") == 2
    assert found.forgot("core.stints") == 38 and found.forgot("core.player_games") > 0
    assert impact(build(paths, settings(I3=ALONE))) == PLANTED
