"""Other fouls drawn (C6) and the other half of fouls committed (D7), counted from chances and
fouls planted by hand."""

from datetime import date, datetime
from pathlib import Path

import pytest

from swish.common import Paths
from swish.db import visit
from swish.features import Context, build_context, read_registry
from tests.features.helpers import (
    LAKERS,
    NUGGETS,
    add_foul,
    add_game,
    add_roster_spell,
    batch,
    database,
    eastern,
)
from tests.features.test_offense import (
    AFTERNOON,
    AUSTIN,
    GAME,
    GAME_DAY,
    LEBRON,
    NEW,
    NIKOLA,
    RIM,
    Planted,
    of,
    sample,
)
from tests.features.test_shares import OTHER_NUGGET, ROLE_PLAYER
from tests.features.test_team_strength import settings

K, PRIOR_K = 20.0, 40.0
ALIKE = {"half_life_games": None, "k": K, "prior_k": PRIOR_K}


@pytest.fixture
def paths(home: Path) -> Paths:
    paths = database(home)
    with batch(paths):
        add_game(paths, GAME, GAME_DAY, LAKERS, NUGGETS, status="scheduled")
        for player, team in ((LEBRON, LAKERS), (AUSTIN, LAKERS), (NEW, LAKERS), (NIKOLA, NUGGETS)):
            add_roster_spell(paths, player, team, eastern(date(2025, 10, 1), 12))
    return paths


def build(paths: Paths, cutoff: datetime = AFTERNOON, **changes: dict[str, float | None]) -> Context:
    numbers: dict[str, dict[str, float | None]] = {
        "C6": dict(ALIKE),
        "D7": dict(ALIKE) | {"other_k": K, "other_prior_k": PRIOR_K, "offensive_k": 4.0},
    }
    for feature_id, change in changes.items():
        numbers[feature_id] = numbers[feature_id] | change
    with visit(paths) as db:
        return build_context(
            db, paths, read_registry(settings(**numbers)), GAME, cutoff, stage=2, cached=False
        )


class Fouled(Planted):
    """A planted game whose fouls are numbered as they are added, each in the possession added
    last."""

    fouls = 0

    def foul(self, team_id: int, player_id: int, drawn: int | None = None, kind: str = "personal") -> None:
        self.fouls += 1
        add_foul(
            self.paths, self.game_id, self.fouls, team_id, player_id, 30.0 * self.fouls,
            kind=kind, drawn=drawn, possession=self.seq, stint=1,
        )  # fmt: skip


def this_season(
    paths: Paths, game_id: str = "0022500540", day: date = date(2026, 1, 8), season: int = 2025
) -> Fouled:
    """One game of January. The Lakers have 19 chances and Denver 11.

    On the Lakers' chances Nikola is charged with three fouls not on a shot, two drawn by LeBron
    and one by Austin, another Nugget with one that LeBron drew, and Nikola with a shooting foul.
    LeBron loses the ball to a charge and Austin out of bounds. On Denver's, Austin is charged
    with one that Nikola drew and LeBron with one the feed names nobody for, one chance ends at
    the line with no shooting foul, and one with Denver's own foul.
    """
    game = Fouled(paths, game_id, day, season=season)
    game.add(LEBRON, "made_fg", 16, zone=RIM)
    game.foul(NUGGETS, NIKOLA, LEBRON)
    game.foul(NUGGETS, NIKOLA, LEBRON, kind="loose_ball")
    game.foul(NUGGETS, NIKOLA, AUSTIN, kind="take")
    game.foul(NUGGETS, OTHER_NUGGET, LEBRON)
    game.add(LEBRON, "free_throws", is_shooting_foul=True, fouler=NIKOLA, fta=2, ftm=1)
    game.foul(NUGGETS, NIKOLA, LEBRON, kind="shooting")
    game.add(None, "free_throws", fta=2, ftm=2)
    game.add(LEBRON, "turnover", turnover_type="dead")
    game.foul(LAKERS, LEBRON, NIKOLA, kind="charge")
    game.add(AUSTIN, "turnover", turnover_type="dead")
    game.add(NIKOLA, "made_fg", 9, zone=RIM)
    game.foul(LAKERS, AUSTIN, NIKOLA)
    game.foul(LAKERS, LEBRON)
    game.add(None, "foul")
    game.foul(NUGGETS, NIKOLA, ROLE_PLAYER, kind="loose_ball")
    return game


def test_the_view_says_who_drew_a_foul_and_who_was_on_the_floor(paths: Paths) -> None:
    from swish.features.known import Known

    this_season(paths)
    with visit(paths) as db, Known(db, AFTERNOON) as known:
        rows = known.rows(
            """
            SELECT player_id, drawn_player_id, sub_type, offense_team_id,
                list_contains(defense_player_ids, player_id),
                list_contains(offense_player_ids, drawn_player_id)
            FROM known_fouls ORDER BY order_number
            """
        )
    assert rows[0] == (NIKOLA, LEBRON, "personal", LAKERS, True, True)
    assert rows[5] == (LEBRON, NIKOLA, "charge", LAKERS, False, False)
    # Denver's own foul with the ball: the offense is Denver, and Nikola isn't on defense.
    assert rows[-1] == (NIKOLA, ROLE_PLAYER, "loose_ball", NUGGETS, False, False)


def test_a_rate_is_the_fouls_not_on_a_shot_over_the_chances_on_the_floor(paths: Paths) -> None:
    this_season(paths)
    context = build(paths, C6={"lineup_weight": 0.5}, D7={"other_lineup_weight": 0.25})
    # 30 chances, and six fouls not on a shot by the team without the ball: four by Denver and
    # two by the Lakers. Five of them name a player of the offense as drawing them.
    drawn, charged = 5 / (5 * 30), 6 / (5 * 30)
    assert context.number("C6", "league_other_foul_drawn_rate") == pytest.approx(drawn, abs=1e-6)
    assert context.number("C6", "league_other_fouls") == pytest.approx(6 / 30, abs=1e-6)
    assert context.number("C6", "league_at_the_line") == pytest.approx(1 / 30, abs=1e-6)
    assert context.number("C6", "league_own_fouls") == pytest.approx(1 / 30, abs=1e-6)
    assert context.number("C6", "lineup_weight") == 0.5
    name = "other_foul_drawn_rate"
    assert of(context, "C6", name, LEBRON) == pytest.approx((3 + K * drawn) / (19 + K), abs=1e-6)
    assert sample(context, "C6", name, LEBRON) == pytest.approx(19 + K)
    assert of(context, "C6", name, AUSTIN) == pytest.approx((1 + K * drawn) / (19 + K), abs=1e-6)
    assert of(context, "C6", name, NIKOLA) == pytest.approx((1 + K * drawn) / (11 + K), abs=1e-6)
    assert of(context, "C6", name, NEW) == pytest.approx(drawn, abs=1e-6)
    assert len(context.of("C6")) == 4 + 5
    # The other half of D7: who was charged, over the chances the opponents had.
    assert context.number("D7", "league_other_foul_rate") == pytest.approx(charged, abs=1e-6)
    assert context.number("D7", "other_lineup_weight") == 0.25
    name = "other_foul_rate"
    assert of(context, "D7", name, NIKOLA) == pytest.approx((3 + K * charged) / (19 + K), abs=1e-6)
    assert of(context, "D7", name, LEBRON) == pytest.approx((1 + K * charged) / (11 + K), abs=1e-6)
    assert of(context, "D7", name, AUSTIN) == pytest.approx((1 + K * charged) / (11 + K), abs=1e-6)
    assert of(context, "D7", name, NEW) == pytest.approx(charged, abs=1e-6)
    # The third part: one of the two turnovers without a steal was an offensive foul, LeBron's.
    assert context.number("D7", "league_offensive_foul_share") == pytest.approx(0.5)
    name = "offensive_foul_share"
    assert of(context, "D7", name, LEBRON) == pytest.approx((1 + 4 * 0.5) / (1 + 4), abs=1e-6)
    assert of(context, "D7", name, AUSTIN) == pytest.approx((0 + 4 * 0.5) / (1 + 4), abs=1e-6)
    assert of(context, "D7", name, NIKOLA) == pytest.approx(0.5, abs=1e-6)


def test_last_seasons_rate_is_the_prior_and_garbage_time_is_left_out(paths: Paths) -> None:
    this_season(paths)
    last = Fouled(paths, "0022400900", date(2025, 3, 3), season=2024)
    last.add(LEBRON, "made_fg", 10, zone=RIM)
    for _ in range(4):
        last.foul(NUGGETS, NIKOLA, LEBRON)
    # A chance of a possession that began 30 points apart in the last minutes, and its foul.
    last.add(LEBRON, "made_fg", zone=RIM, start_seconds=2800.0, start_margin=30)
    last.foul(NUGGETS, NIKOLA, LEBRON)
    context = build(paths)
    league = 9 / (5 * 40)
    before = (4 + PRIOR_K * league) / (10 + PRIOR_K)
    assert context.number("C6", "league_other_fouls") == pytest.approx(10 / 40, abs=1e-6)
    assert of(context, "C6", "other_foul_drawn_rate", LEBRON) == pytest.approx(
        (3 + K * before) / (19 + K), abs=1e-6
    )
    charged = 10 / (5 * 40)
    before = (4 + PRIOR_K * charged) / (10 + PRIOR_K)
    assert of(context, "D7", "other_foul_rate", NIKOLA) == pytest.approx(
        (3 + K * before) / (19 + K), abs=1e-6
    )


def test_before_the_league_has_had_a_chance_every_rate_is_missing(paths: Paths) -> None:
    context = build(paths)
    assert context.number("C6", "league_other_fouls") is None
    assert of(context, "C6", "other_foul_drawn_rate", LEBRON) is None
    assert of(context, "D7", "other_foul_rate", NIKOLA) is None
    assert context.number("D7", "league_offensive_foul_share") is None
    assert of(context, "D7", "offensive_foul_share", LEBRON) is None
