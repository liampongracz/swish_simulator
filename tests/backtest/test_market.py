"""The backtest's closing lines, as the pricer read them into market.consensus."""

from dataclasses import replace
from datetime import timedelta
from pathlib import Path

from swish.backtest.market import closing_markets
from swish.db import visit
from swish.pricer import store
from swish.pricer.price import build_consensus
from tests.helpers import seeded_database
from tests.pricer.helpers import CONFIG, CUTOFF, GAME_ID, US_BOOKS, two_sided, write_snapshot


def test_a_close_pulled_in_several_calls_is_read_whole_and_a_thin_one_is_marked(tmp_path: Path) -> None:
    paths = seeded_database(tmp_path)
    close = CUTOFF + timedelta(hours=2)
    points = two_sided("player_points", 20.5, -110, -110, US_BOOKS[:4], player_id=101)
    rebounds = two_sided("player_rebounds", 8.5, -110, -110, US_BOOKS[:2], player_id=102)
    with visit(paths) as db:
        # Two calls made for the close, the second a minute after the first.
        write_snapshot(db, 1, [replace(one, snapshot_id=1) for one in points], close, "props", "closing")
        write_snapshot(db, 2, [replace(one, snapshot_id=2) for one in rebounds], close, "props", "closing",
                       taken_after=timedelta(minutes=1, seconds=30))  # fmt: skip
        build_consensus(db, [1, 2], store.market_data(db), CONFIG, None)
        found = closing_markets(db, [GAME_ID], CONFIG)[GAME_ID]
    by_market = {(one.market.market_key, one.player_id): one for one in found}
    assert set(by_market) == {("player_points", 101), ("player_rebounds", 102)}
    assert not by_market["player_points", 101].is_thin and by_market["player_rebounds", 102].is_thin
