"""What the archive tests share: a few pulls and replies that look like the real ones."""

import json
from datetime import date
from typing import Any

from swish.archive import Pull, Reply, game_label

GAME_ID = "0022500123"
GAME_DAY = date(2025, 11, 18)


def game_pull(endpoint: str = "boxscoretraditionalv3", **change: Any) -> Pull:
    fields: dict[str, Any] = {
        "source": "nba_stats",
        "endpoint": endpoint,
        "params": {"GameID": GAME_ID},
        "season": "2025-26",
        "game_date": GAME_DAY,
        "game_id": GAME_ID,
        "label": game_label("BOS", "PHI", GAME_ID),
        "reason": "scheduled",
    }
    return Pull(**(fields | change))


def lineups_pull() -> Pull:
    return Pull(
        source="nba_lineups",
        endpoint="daily_lineups",
        params={"date": "20251118"},
        season="2025-26",
        game_date=GAME_DAY,
    )


def json_reply(payload: Any = None, **change: Any) -> Reply:
    content = json.dumps(payload if payload is not None else {"game": {"gameId": GAME_ID}}).encode()
    fields: dict[str, Any] = {"content": content, "extension": "json", "http_status": 200}
    return Reply(**(fields | change))
