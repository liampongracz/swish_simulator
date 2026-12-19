"""Scoring who is credited beside the shooter, the assist, the block and the rebound, on chances
held out."""

import math
from datetime import date
from pathlib import Path

import pytest

from swish.backtest.draws import (
    ASSIST,
    BLOCK,
    CREDIT_BANDS,
    DRAWS,
    PASSER,
    REBOUND,
    REBOUNDER,
    REBOUNDS,
    SHARE_FEATURES,
    band_of,
    registry_of,
    walk_draws,
)
from swish.common import Paths
from swish.db import visit
from swish.features import build_context
from swish.models.shares import DEFENSIVE, OFFENSIVE, Shares, assist, block, of_the_league, rebound, shares
from tests.backtest.test_baseline import run
from tests.features.helpers import LAKERS, NUGGETS, add_roster_spell, batch, database, eastern, repo_registry
from tests.features.test_offense import (
    ABOVE,
    AUSTIN,
    CORNER,
    LAKERS_FIVE,
    LEBRON,
    MID,
    NEW,
    NIKOLA,
    NUGGETS_FIVE,
    PAINT,
    RIM,
    Planted,
)
from tests.features.test_shares import OTHER_NUGGET, this_season

TONIGHT, DAY = "0022500615", date(2026, 1, 20)
# A player who is on neither five.
SENT_ON = 99


def plant(paths: Paths, season: int = 2025) -> None:
    """The game of 8 January that the players' shares are counted from, with a make from the corner
    and a miss from midrange beside its own so that the league has a share for every zone, and a
    game on the 20th with four makes and four misses to score. One make was assisted by a player
    who wasn't on the floor, one miss ended the period, and a heave is left out."""
    with batch(paths):
        for player, team in ((LEBRON, LAKERS), (AUSTIN, LAKERS), (NEW, LAKERS), (NIKOLA, NUGGETS)):
            add_roster_spell(paths, player, team, eastern(date(2024, 10, 1), 12))
        year = season + 1
        before = this_season(paths, f"002{season % 100}00540", date(year, 1, 8), season)
        before.add(AUSTIN, "made_fg", zone=CORNER, assist=LEBRON)
        before.add(NIKOLA, "missed_fg", zone=MID, rebound="defensive", rebounder=LEBRON)
        game = Planted(paths, f"002{season % 100}00615", date(year, 1, 20), season=season)
        game.add(LEBRON, "made_fg", zone=RIM, assist=AUSTIN)
        game.add(AUSTIN, "made_fg", zone=ABOVE)
        game.add(NIKOLA, "made_fg", zone=PAINT, assist=OTHER_NUGGET, is_shooting_foul=True, fta=1, ftm=1)
        game.add(LEBRON, "made_fg", zone=MID, assist=SENT_ON)
        game.add(LEBRON, "missed_fg", zone=RIM, block=NIKOLA, rebound="defensive", rebounder=NIKOLA)
        game.add(AUSTIN, "missed_fg", zone=ABOVE, rebound="team_offensive")
        game.add(NIKOLA, "missed_fg", zone=PAINT, rebound="offensive", rebounder=OTHER_NUGGET)
        game.add(NIKOLA, "missed_fg", zone=MID)
        game.add(LEBRON, "missed_fg", zone=ABOVE, is_heave=True, block=NIKOLA)
        game.add(LEBRON, "turnover", turnover_type="live")


@pytest.fixture
def paths(home: Path) -> Paths:
    paths = database(home)
    plant(paths)
    return paths


def shares_tonight(paths: Paths) -> Shares:
    registry = registry_of(repo_registry())
    with visit(paths) as db:
        context = build_context(db, paths, registry, TONIGHT, eastern(DAY, 19, 15), stage=2, cached=False)
    given = shares(context)
    assert given is not None
    return given


def but(five: tuple[int, ...], shooter: int) -> list[int]:
    return [one for one in five if one != shooter]


def test_the_assist_the_block_and_the_rebound_are_scored_on_the_shots_they_follow(paths: Paths) -> None:
    with visit(paths) as db:
        drawn = walk_draws(db, DAY, DAY, "pre_tip", registry_of(repo_registry()), holdout=True)
    # Nobody turned the ball over or went to the line on the 8th, so the first seven draws have no
    # league rate behind them, and the last three are scored all the same.
    assert (drawn.games, drawn.without_rates, drawn.without_shares, drawn.without_chances) == (1, 1, 0, 0)
    assert all(drawn.draws[draw].compared() is None for draw in DRAWS[:7])
    rows = {draw: sum(drawn.draws[draw].rows.values()) for draw in (ASSIST, BLOCK, REBOUND)}
    # The assist: the three makes whose passer, if any, was on the floor. The block: the four misses,
    # the heave left out. The rebound: the three of them that somebody rebounded.
    assert rows == {ASSIST: 3, BLOCK: 4, REBOUND: 3} and drawn.uncredited == 1

    given = shares_tonight(paths)
    league = of_the_league(given)

    def losses(version: Shares) -> dict[str, float]:
        lakers_shot = rebound(version, LAKERS_FIVE, NUGGETS_FIVE)
        chances = {
            ASSIST: [
                assist(version, LEBRON, but(LAKERS_FIVE, LEBRON), RIM)[AUSTIN],
                assist(version, AUSTIN, but(LAKERS_FIVE, AUSTIN), ABOVE)[None],
                assist(version, NIKOLA, but(NUGGETS_FIVE, NIKOLA), PAINT)[OTHER_NUGGET],
            ],
            BLOCK: [
                block(version, NUGGETS_FIVE, RIM)[NIKOLA],
                block(version, NUGGETS_FIVE, ABOVE)[None],
                block(version, LAKERS_FIVE, PAINT)[None],
                block(version, LAKERS_FIVE, MID)[None],
            ],
            REBOUND: [
                lakers_shot[DEFENSIVE, NIKOLA],
                lakers_shot[OFFENSIVE, None],
                rebound(version, NUGGETS_FIVE, LAKERS_FIVE)[OFFENSIVE, OTHER_NUGGET],
            ],
        }
        return {draw: math.fsum(-math.log(chance) for chance in chances[draw]) for draw in chances}

    for draw in (ASSIST, BLOCK, REBOUND):
        assert drawn.draws[draw].players[DAY] == pytest.approx(losses(given)[draw]), draw
        assert drawn.draws[draw].league[DAY] == pytest.approx(losses(league)[draw]), draw
        compared = drawn.draws[draw].compared()
        assert compared is not None and compared.rows == rows[draw]
    # Austin assisted three of the eight makes he could have on the 8th and Nikola rebounded half
    # of the Lakers' misses, so each was likelier tonight than a player with the league's shares.
    assert losses(given)[ASSIST] < losses(league)[ASSIST]
    assert losses(given)[REBOUND] < losses(league)[REBOUND]


def test_who_was_expected_to_be_credited_is_set_against_who_was(paths: Paths) -> None:
    with visit(paths) as db:
        drawn = walk_draws(db, DAY, DAY, "pre_tip", registry_of(repo_registry()), holdout=True)
    given = shares_tonight(paths)
    league = of_the_league(given)
    # Whether each make was assisted, by its zone.
    assert {zone: (one.rows, one.happened) for zone, one in drawn.by[ASSIST].items()} == {
        RIM: (1, 1),
        ABOVE: (1, 0),
        PAINT: (1, 1),
    }
    at_rim = assist(given, LEBRON, but(LAKERS_FIVE, LEBRON), RIM)
    assert drawn.by[ASSIST][RIM].players == pytest.approx(1 - at_rim[None])
    assert drawn.by[ASSIST][RIM].league == pytest.approx(0.75, abs=1e-6)
    # A row for each of the four teammates of each make, in the band of the chance he was given.
    passers = drawn.by[PASSER]
    assert sum(band.rows for band in passers.values()) == 3 * 4
    assert sum(band.happened for band in passers.values()) == 2
    assert passers[band_of(at_rim[AUSTIN], CREDIT_BANDS)].happened == 1
    assert sum(band.players for band in passers.values()) == pytest.approx(
        sum(one.players for one in drawn.by[ASSIST].values())
    )
    assert band_of(0.0, CREDIT_BANDS) == "0% to 5%" and band_of(0.4, CREDIT_BANDS) == "30% or more"
    # Whether each miss was blocked, by the block's zone: the two kinds of three are one.
    assert {zone: (one.rows, one.happened) for zone, one in drawn.by[BLOCK].items()} == {
        RIM: (1, 1),
        "three": (1, 0),
        PAINT: (1, 0),
        MID: (1, 0),
    }
    assert drawn.by[BLOCK][RIM].league == pytest.approx(1 - block(league, NUGGETS_FIVE, RIM)[None])
    # Who each of the three rebounds went to.
    assert {words: (one.rows, one.happened) for words, one in drawn.by[REBOUND].items()} == {
        "a player on offense": (3, 1),
        "the offense as a team": (3, 1),
        "a player on defense": (3, 1),
        "the defense as a team": (3, 0),
    }
    assert tuple(drawn.by[REBOUND]) == tuple(REBOUNDS.values())
    assert sum(one.players for one in drawn.by[REBOUND].values()) == pytest.approx(3.0)
    assert sum(one.league for one in drawn.by[REBOUND].values()) == pytest.approx(3.0)
    # Of the league's 9 rebounds on the 8th, players of the offense got 2.
    assert drawn.by[REBOUND]["a player on offense"].league == pytest.approx(3 * 2 / 9, abs=1e-5)
    rebounders = drawn.by[REBOUNDER]
    assert sum(band.rows for band in rebounders.values()) == 3 * 10
    assert sum(band.happened for band in rebounders.values()) == 2


def test_the_draws_command_shows_the_three_draws_beside_the_shooter(paths: Paths) -> None:
    run("db", "copy")
    lines = run("backtest", "draws", "--from", "2026-01-20", "--to", "2026-01-20", "--holdout").splitlines()
    assert [line.split()[:3] for line in lines[9:12]] == [
        ["assist", "3", "scored."],
        ["block", "4", "scored."],
        ["rebound", "3", "scored."],
    ]
    assisted = lines.index(" assist, the share of makes that were assisted, by zone:")
    # The league's makes at the rim on the 8th were LeBron's four, three of them assisted.
    assert lines[assisted + 2].split()[:4] == ["restricted", "area", "1", "75.0%"]
    assert lines[assisted + 2].split()[-1] == "100.0%"
    passed = lines.index(" assist, by the chance a teammate of the shooter was given of it:")
    assert [line.strip().split("  ")[0] for line in lines[passed + 2 : passed + 8]] == [
        "0% to 5%",
        "5% to 10%",
        "10% to 15%",
        "15% to 20%",
        "20% to 30%",
        "30% or more",
    ]
    blocked = lines.index(" block, the share of misses that were blocked, by zone:")
    assert [line.split()[0] for line in lines[blocked + 2 : blocked + 6]] == [
        "restricted",
        "paint",
        "midrange",
        "three",
    ]
    went = lines.index(" rebound, the share of rebounded misses that went to each:")
    assert lines[went + 2].split() == [
        "a",
        "player",
        "on",
        "offense",
        "3",
        "22.2%",
        *lines[went + 2].split()[6:],
    ]
    assert lines[went + 5].split()[:6] == ["the", "defense", "as", "a", "team", "3"]
    assert " rebound, by the chance a player on the floor was given of it:" in lines
    assert lines[-2] == (
        "0 games had no league share to draw the assist, the block and the rebound from. 1 makes and "
        "misses had a shooter or a player credited who wasn't among the five of his side, and are left "
        "out of those three."
    )


def test_the_tune_command_scores_a_share_by_its_draw(home: Path) -> None:
    plant(database(home), season=2024)
    run("db", "copy")
    asked = ("backtest", "tune", "C9", "--from", "2025-01-20", "--to", "2025-01-20")
    lines = run(*asked, "--draw", "assist", "--k", "5,1000").splitlines()
    assert lines[0] == (
        "Tried 3 settings of C9 over 2025-01-20 to 2025-01-20 at the pre-tip cutoff: 1 games on 1 dates."
    )
    assert lines[1] == (
        "Log loss on assist with each player given his own rates, on 3 scored under each, the best first:"
    )
    # Austin passed for more of his teammates' makes on the 8th than the league's players did, and
    # for LeBron's tonight, so the less his rate is pulled toward the league's, the better.
    assert [line.split()[0] for line in lines[3:6]] == ["5", "60", "1000"]
    assert lines[6] == "The best is k 5."
    # A share is tuned by a draw that reads it, and only the features of that draw are built.
    refused = run(*asked, "--draw", "who", "--k", "5", code=1)
    assert (
        "The draw of who ends it is scored from C1, C2, C3, C5, C7, C8, and C9 isn't one of them" in refused
    )
    assert SHARE_FEATURES == ("C4", "C9", "C10", "D3", "D6")
    assert "The draw of rebound is scored from C4, C9, C10, D3, D6, and C8 isn't one of them" in run(
        "backtest",
        "tune",
        "C8",
        "--from",
        "2025-01-20",
        "--to",
        "2025-01-20",
        "--draw",
        "rebound",
        "--k",
        "5",
        code=1,
    )
