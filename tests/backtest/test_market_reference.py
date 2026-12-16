"""Build step P5 of the pricer: each version of the closing market probability scored against what
happened, on made-up closes."""

from datetime import date, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from swish.backtest.errors import BacktestError
from swish.backtest.market_reference import POWER, PROPORTIONAL, Variant, favorites, walk_market_reference
from swish.cli import app
from swish.common import Paths, PricerSettings
from swish.db import visit
from swish.pricer.consensus import Price
from tests.backtest.test_walk import add_game
from tests.features.helpers import CELTICS, KNICKS, LAKERS, NUGGETS, eastern
from tests.helpers import repo_paths
from tests.pricer.helpers import price, two_sided, write_snapshot

MONDAY, WEDNESDAY, FRIDAY = date(2025, 1, 13), date(2025, 1, 15), date(2025, 1, 17)
FIRST_GAME, SECOND_GAME, THIRD_GAME = "0022500501", "0022500503", "0022500504"
BOOKS = ("draftkings", "fanduel", "betmgm")


@pytest.fixture
def paths(home: Path) -> Paths:
    """Three games of a week in January 2025 and one of the season before. Monday Denver beat the
    Lakers by 10 at home, 110 to 100; Wednesday the Lakers won by 6 at the Knicks, 105 to 99; Friday
    the Lakers lost by 20 at home to Denver, 100 to 120."""
    for command in (["doctor"], ["db", "migrate"], ["db", "seed"]):
        assert CliRunner().invoke(app, command).exit_code == 0
    paths = repo_paths(home)
    add_game(paths, "0022400900", date(2024, 3, 1), KNICKS, CELTICS, score=(100, 120), season=2023)
    add_game(paths, FIRST_GAME, MONDAY, LAKERS, NUGGETS, score=(100, 110))
    add_game(paths, SECOND_GAME, WEDNESDAY, LAKERS, KNICKS, score=(105, 99))
    add_game(paths, THIRD_GAME, FRIDAY, NUGGETS, LAKERS, score=(120, 100))
    return paths


def close(
    paths: Paths, snapshot_id: int, game_id: str, at: datetime, prices: list[Price], label: str = "closing"
) -> None:
    with visit(paths) as db:
        write_snapshot(
            db,
            snapshot_id,
            [Price(snapshot_id, *(one.book_key, one.market_key, one.player_id, one.outcome, one.line),
                   one.price_decimal, None) for one in prices],
            at,
            label=label,
            game_id=game_id,
        )  # fmt: skip


def game_lines(
    moneylines: tuple[tuple[int, int], ...], spread: float, total: float, pinnacle: tuple[int, int]
) -> list[Price]:
    """Three books' moneylines, one each, Pinnacle's, and the three books' spread and total."""
    found = [
        price(book, "h2h", side, None, prices[at])
        for book, prices in zip((*BOOKS, "pinnacle"), (*moneylines, pinnacle), strict=True)
        for at, side in enumerate(("home", "away"))
    ]
    return [
        *found,
        *two_sided("spreads", spread, -110, -110, BOOKS),
        *two_sided("totals", total, -110, -110, BOOKS),
    ]


@pytest.fixture
def closed(paths: Paths) -> Paths:
    # Monday: Denver a heavy favorite at home, more so at Pinnacle, and the total at 210, which pushed.
    heavy = ((-350, 280), (-400, 300), (-450, 340))
    close(paths, 1000, FIRST_GAME, eastern(MONDAY, 19, 25), game_lines(heavy, -9.5, 210.0, (-700, 500)))
    # An afternoon snapshot isn't the close.
    away = ((300, -400),) * 3
    close(
        paths, 1001, FIRST_GAME, eastern(MONDAY, 17), game_lines(away, 9.5, 230.0, (300, -400)), "afternoon"
    )
    even = ((-150, 130),) * 3
    close(paths, 2000, SECOND_GAME, eastern(WEDNESDAY, 19, 25), game_lines(even, -3.5, 210.5, (-150, 130)))
    longshot = ((200, -240),) * 3
    close(paths, 3000, THIRD_GAME, eastern(FRIDAY, 19, 25), game_lines(longshot, 6.5, 215.5, (220, -260)))
    return paths


def test_each_version_of_the_close_is_set_against_what_happened(closed: Paths) -> None:
    with visit(closed) as db:
        found = walk_market_reference(db, MONDAY, FRIDAY, PricerSettings())
    assert (found.games, found.closes) == (3, 3)
    once, twice = Variant(PROPORTIONAL, 1.0), Variant(PROPORTIONAL, 2.0)
    power = Variant(POWER, 1.0)
    # Monday's total pushed and is left out; spreads and totals are read in proportion only.
    assert found.pushes == {"totals": 1}
    assert [len(found.rows["h2h", one]) for one in (once, power, twice)] == [3, 3, 3]
    assert len(found.rows["totals", once]) == 2 and not found.rows.get(("spreads", power))
    # The home teams won Monday's moneyline and lost the other two; Monday's spread covered, Friday's
    # didn't, and Wednesday's 210.5 went under.
    assert [won for _, _, won in found.rows["h2h", once]] == [True, False, False]
    assert [won for _, _, won in found.rows["spreads", once]] == [True, False, False]
    assert [won for _, _, won in found.rows["totals", once]] == [False, True]
    # The power method gives the heavy favorite more than proportion does, and Pinnacle counted
    # twice moves Monday's favorite toward its own, stronger price.
    monday = {one: found.rows["h2h", one][0][1] for one in (once, power, twice)}
    assert monday[power] > monday[once] and monday[twice] > monday[once]
    assert found.loss("h2h", once) is not None and found.loss("spreads", power) is None
    compared = found.draws["h2h", power, once].compared()
    assert compared is not None and compared.rows == 3
    # Wednesday's favorite, the Knicks, was 58% in proportion, Friday's, Denver, 68%, and Monday's,
    # Denver, 77%. Both Denvers won.
    shown = favorites(found)
    assert [(low, games) for low, games, *_ in shown] == [(0.5, 1), (0.6, 1), (0.7, 1)]
    assert [won for *_, won, _, _ in shown] == [0.0, 1.0, 1.0]
    assert shown[2][2] == pytest.approx(0.7725, abs=0.001) and shown[2][3] > shown[2][2]


def test_the_season_held_back_is_refused(paths: Paths) -> None:
    add_game(paths, "0022500900", date(2026, 1, 5), KNICKS, CELTICS, score=(100, 120), season=2025)
    with visit(paths) as db, pytest.raises(BacktestError, match="the season held back"):
        walk_market_reference(db, date(2026, 1, 1), date(2026, 1, 31), PricerSettings())


def test_the_command_prints_each_version_and_the_favorites(closed: Paths) -> None:
    assert CliRunner().invoke(app, ["db", "copy"]).exit_code == 0
    result = CliRunner().invoke(
        app, ["backtest", "market-reference", "--from", "2025-01-13", "--to", "2025-01-19"]
    )
    assert result.exit_code == 0, result.output
    lines = result.output.splitlines()
    assert lines[0] == (
        "3 finished regular season games from 2025-01-13 to 2025-01-19; 3 have a closing snapshot of game "
        "lines taken within 10 minutes of the start."
    )
    assert any(line.startswith("  power, sharp book 2x") for line in lines)
    assert "  Pushes, left out: 1 totals." in lines
    assert any(line.startswith("  h2h     power, sharp book 1x") for line in lines)
    assert any(line.strip().startswith("70%") for line in lines)


def test_without_closing_odds_there_is_nothing_to_score(paths: Paths) -> None:
    assert CliRunner().invoke(app, ["db", "copy"]).exit_code == 0
    result = CliRunner().invoke(
        app, ["backtest", "market-reference", "--from", "2025-01-13", "--to", "2025-01-19"]
    )
    assert result.exit_code == 0, result.output
    assert (
        result.output.splitlines()[-1]
        == "Nothing to score: no closing odds of these games in the working copy."
    )
