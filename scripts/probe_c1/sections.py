"""The five source checks. Each returns what it measured as plain data, which the report turns into text.

Every check asks for as little as answers its question: an existence check where a download isn't
needed, and a halving search where a scan isn't.
"""

import json
from collections import Counter
from datetime import date, datetime, timedelta
from typing import Any

from nba_api.stats import endpoints

from scripts.probe_c1 import analysis
from scripts.probe_c1.fetch import STATS_HOST, Fetcher

FEED = "https://cdn.nba.com/static/json/liveData/playbyplay/playbyplay_{}.json"
SCHEDULE = "https://cdn.nba.com/static/json/staticData/scheduleLeagueV2.json"
LINEUPS = f"https://{STATS_HOST}/js/data/leaders/00_daily_lineups_{{:%Y%m%d}}.json"
ODDS_API = "https://api.the-odds-api.com/v4"

# The five backfill seasons, by the year each starts in.
BACKFILL_SEASONS = range(2021, 2026)
GAMES_IN_A_SEASON = 1230
# The first and last day a report could be filed in each season: opening night to the last Finals game.
SEASON_DAYS = {
    2021: (date(2021, 10, 19), date(2022, 6, 16)),
    2022: (date(2022, 10, 18), date(2023, 6, 12)),
    2023: (date(2023, 10, 24), date(2024, 6, 17)),
    2024: (date(2024, 10, 22), date(2025, 6, 22)),
    2025: (date(2025, 10, 21), date(2026, 6, 5)),
}
# The source checks found hourly reports on December 19, 2025 and 15-minute reports on December 24.
LAST_KNOWN_HOURLY = date(2025, 12, 19)
FIRST_KNOWN_QUARTER_HOURLY = date(2025, 12, 24)
REPORT_HOUR = 17
MOST_GAPS_EXPLORED = 8
# Two finished game days of this season, on either side of the clock change of November 1, 2026. The
# lineups check needs both to tell a stamp in UTC from a stamp in Eastern time. It needs finished days
# because a stamp is rewritten while its game is played: the first real run read a day in progress, where
# games that had just tipped were stamped 26 minutes before the tip and the others two hours after it.
DAYLIGHT_DAY = date(2026, 10, 28)
STANDARD_DAY = date(2026, 11, 16)

STATS_ENDPOINTS = (
    endpoints.PlayByPlayV3,
    endpoints.GameRotation,
    endpoints.BoxScoreTraditionalV3,
    endpoints.BoxScorePlayerTrackV3,
    endpoints.BoxScoreHustleV2,
    endpoints.BoxScoreMatchupsV3,
    endpoints.BoxScoreSummaryV3,
)
GAMES_2021_22 = {
    "the first game": "0022100001",
    "a mid-season game": "0022100615",
    "the last game of the Finals": "0042100406",
}
REFERENCE_GAME = "0022500615"
# Lists that are empty in some games for reasons that have nothing to do with the season: a game need
# not have a national broadcaster, and a team need not have an inactive player.
VARIES_BY_GAME = ("broadcasters", "inactives")

# Nine US books and Pinnacle. The real list is settled with the books seed file; ten books are what
# the price check needs, because up to ten are charged as one region.
BOOKS = (
    "draftkings",
    "fanduel",
    "betmgm",
    "williamhill_us",
    "fanatics",
    "betrivers",
    "espnbet",
    "hardrockbet",
    "ballybet",
    "pinnacle",
)
MARKETS = ("h2h", "spreads", "totals")
# A Wednesday evening in 2023-24, the earliest season the odds backfill buys.
HISTORICAL_AT = "2023-12-13T23:00:00Z"


def odds_calls() -> list[tuple[str, str, dict[str, str], int]]:
    """The three calls to The Odds API: what each is, its address, its parameters and its documented cost."""
    lines = {
        "bookmakers": ",".join(BOOKS),
        "markets": ",".join(MARKETS),
        "oddsFormat": "american",
        "dateFormat": "iso",
    }
    sport = "sports/basketball_nba"
    return [
        ("the events list", f"{ODDS_API}/{sport}/events", {}, 0),
        (
            "live game lines",
            f"{ODDS_API}/{sport}/odds",
            lines,
            analysis.expected_credits(len(MARKETS), len(BOOKS), historical=False),
        ),
        (
            "historical game lines",
            f"{ODDS_API}/historical/{sport}/odds",
            lines | {"date": HISTORICAL_AT},
            analysis.expected_credits(len(MARKETS), len(BOOKS), historical=True),
        ),
    ]


def probe_feed(fetcher: Fetcher) -> dict[str, Any]:
    """The first season the live play-by-play feed serves.

    Walks back from 2019-20, which is known to be served, and checks an early and a mid-season game in
    each season until it reaches a season with neither.
    """
    rows = []
    served: list[tuple[int, list[int]]] = []
    for season in range(2019, 2009, -1):
        found = []
        for number in (1, 600):
            status = fetcher.exists(FEED.format(analysis.game_id(season, number)))
            rows.append({"season": analysis.season_label(season), "game": number, "status": status})
            if status == 200:
                found.append(number)
        print(f"  {analysis.season_label(season)}: {len(found)} of 2 sampled games served")
        if not found:
            break
        served.append((season, found))
    result: dict[str, Any] = {"checked": rows, "first_season": None}
    if served:
        first, found = served[-1]
        result["first_season"] = analysis.season_label(first)
        result["partly_served"] = len(found) < 2
        # One whole game from that season, to see that the file is complete and what its fouls carry.
        number = found[-1]
        reply = fetcher.get(FEED.format(analysis.game_id(first, number)))
        result["whole_game"] = {"game": number, "status": reply.status} | (
            analysis.foul_summary(reply.json()) if reply.ok else {}
        )
    return result


def probe_fouls(fetcher: Fetcher) -> dict[str, Any]:
    """The season in which fouls begin to carry a court zone, counted over whole games.

    Reads an early and a late game of each backfill season, then halves the gap between the last game
    without zones and the first with them until it is about one day of games wide.
    """
    measured: dict[tuple[int, int], dict[str, Any]] = {}

    def measure(season: int, number: int) -> dict[str, Any]:
        game = analysis.game_id(season, number)
        reply = fetcher.get(FEED.format(game))
        row: dict[str, Any] = {
            "season": analysis.season_label(season),
            "game": number,
            "game_id": game,
            "status": reply.status,
        }
        if reply.ok:
            row |= analysis.foul_summary(reply.json())
            row["zones"] = analysis.has_zones(row)
            print(
                f"  {row['season']} game {number}: {row['fouls']} fouls, {row['with_zone']} with a zone, "
                f"{row['with_coordinates']} with coordinates"
            )
        else:
            print(f"  {row['season']} game {number}: status {reply.status}")
        measured[(season, number)] = row
        return row

    points = [(season, number) for season in BACKFILL_SEASONS for number in (100, 1100)]
    flags = [measure(*point).get("zones") for point in points]
    result: dict[str, Any] = {"note": "", "last_without": None, "first_with": None}
    if None in flags:
        result["note"] = "A sampled game isn't served, so no start was searched for."
    elif True not in flags:
        result["note"] = "No sampled game has zones on its fouls."
    elif flags[0]:
        result["note"] = "The earliest sampled game already has zones."
    elif False in flags[flags.index(True) :]:
        result["note"] = "Zones come and go between the sampled games, so no single start was searched for."
    else:
        (low_season, low), (high_season, high) = points[flags.index(True) - 1], points[flags.index(True)]
        if low_season == high_season:
            between = [(low_season, number) for number in range(low, high + 1)]
        else:
            between = [(low_season, number) for number in range(low, GAMES_IN_A_SEASON + 1)]
            between += [(high_season, number) for number in range(1, high + 1)]
        start, end = 0, len(between) - 1
        while end - start > 15:
            middle = (start + end) // 2
            row = measure(*between[middle])
            if row["status"] != 200:
                result["note"] = f"The search stopped at game {row['game_id']}, which isn't served."
                break
            start, end = (start, middle) if row["zones"] else (middle, end)
        result["last_without"] = measured[between[start]]
        result["first_with"] = measured[between[end]]
    result["games"] = [measured[key] for key in sorted(measured)]
    return result


def probe_injuries(fetcher: Fetcher, today: date) -> dict[str, Any]:
    """Gaps in the injury report history, the day reports went to every 15 minutes, and reports a day.

    Every request here asks only whether a file exists.
    """
    statuses: Counter[int] = Counter()

    def there(day: date, hour: int, minute: int = 0, *, with_minutes: bool) -> bool:
        status = fetcher.exists(analysis.report_url(day, hour, minute, with_minutes=with_minutes))
        statuses[status] += 1
        return status == 200

    # A file known to exist and one that can't, so that "missing" can be told from "blocked".
    result: dict[str, Any] = {"error": ""}
    if not there(LAST_KNOWN_HOURLY, REPORT_HOUR, with_minutes=False):
        result["error"] = f"A report known to exist isn't served. Statuses seen: {dict(statuses)}."
        return result
    if there(LAST_KNOWN_HOURLY, REPORT_HOUR, 7, with_minutes=True):
        result["error"] = (
            "The host says a report exists at a time when none can, so its answers can't be used."
        )
        return result

    # The change from hourly to every 15 minutes.
    days = []
    day = LAST_KNOWN_HOURLY
    while day <= FIRST_KNOWN_QUARTER_HOURLY:
        row: dict[str, Any] = {
            "day": day.isoformat(),
            "hourly_name": there(day, REPORT_HOUR, with_minutes=False),
            "minutes_name": there(day, REPORT_HOUR, with_minutes=True),
            "quarter_hour_report": there(day, REPORT_HOUR, 15, with_minutes=True),
        }
        print(f"  {row}")
        days.append(row)
        day += timedelta(days=1)
    result["change_days"] = days
    changed = next((date.fromisoformat(row["day"]) for row in days if row["quarter_hour_report"]), None)
    renamed = next((date.fromisoformat(row["day"]) for row in days if row["minutes_name"]), None)
    result["first_quarter_hour_day"] = changed.isoformat() if changed else None
    result["first_day_named_with_minutes"] = renamed.isoformat() if renamed else None

    # Reports in a day: the last hourly day, the first 15-minute day, and yesterday.
    def count(day: date) -> dict[str, Any]:
        # A day named the old way can only hold hourly reports. A day named with minutes is checked at
        # every quarter hour, whatever its reports turn out to be.
        with_minutes = renamed is None or day >= renamed
        slots = analysis.day_slots(15 if with_minutes else 60)
        found = [slot for slot in slots if there(day, *slot, with_minutes=with_minutes)]
        row = {
            "day": day.isoformat(),
            "checked": len(slots),
            "reports": len(found),
            "times": [analysis.slot_label(*slot) for slot in found],
        }
        print(f"  {row['day']}: {row['reports']} reports in {row['checked']} possible times")
        return row

    result["reports_in_a_day"] = []
    if changed:
        result["reports_in_a_day"].append(count(changed - timedelta(days=1)))
        result["reports_in_a_day"].append(count(changed))
    yesterday = today - timedelta(days=1)
    result["reports_in_a_day"].append(count(yesterday))

    # History: the 5 PM report on one Friday of every week, and the days around any that is missing.
    result["seasons"] = []
    for season, (first, last) in SEASON_DAYS.items():
        missing: list[dict[str, Any]] = []
        sampled = weekly = 0
        note = ""
        for day in analysis.weekly_days(first, min(last, yesterday)):
            with_minutes = renamed is not None and day >= renamed
            sampled += 1
            if there(day, REPORT_HOUR, with_minutes=with_minutes):
                weekly += 1
                continue
            if there(day, REPORT_HOUR, with_minutes=not with_minutes):
                weekly += 1
                note = "Some reports were found under the other form of the name."
                continue
            gap: dict[str, Any] = {"day": day.isoformat(), "days_around_with_a_report": None}
            if len(missing) < MOST_GAPS_EXPLORED:
                around = [day + timedelta(days=offset) for offset in (-3, -2, -1, 1, 2, 3)]
                gap["days_around_with_a_report"] = [
                    near.isoformat() for near in around if there(near, REPORT_HOUR, with_minutes=with_minutes)
                ]
            missing.append(gap)
            if sampled == len(missing) == 2 and not any(row["days_around_with_a_report"] for row in missing):
                # Nothing found at 5 PM at all, so the name or the hour differs in this season. Look at
                # every hour of one day, report it and stop, since more misses would say nothing new.
                hours = [slot for slot in analysis.day_slots(60) if there(day, *slot, with_minutes=False)]
                note = "No 5 PM report was found. Hours with a report on " + (
                    f"{day}: {[analysis.slot_label(*slot) for slot in hours]}."
                )
                break
        row = {
            "season": analysis.season_label(season),
            "weeks_sampled": sampled,
            "weeks_with_a_report": weekly,
            "missing": missing,
            "note": note,
        }
        print(f"  {row['season']}: {weekly} of {sampled} sampled weeks have a report")
        result["seasons"].append(row)
    result["statuses"] = {str(status): times for status, times in sorted(statuses.items())}
    return result


def read_json(body: bytes) -> Any:
    """A response as JSON, or None if it isn't JSON."""
    try:
        return json.loads(body)
    except ValueError:
        return None


def probe_lineups(fetcher: Fetcher, today: date) -> dict[str, Any]:
    """The time zone of the lineups file's stamps, and whether past seasons' files are served.

    The zone comes from two finished days, one in standard time and one in daylight time. Today's and
    yesterday's files are read too, to show what a day in progress looks like. When the expected and
    confirmed versions appear takes a day of polling, which `watch-lineups` does.
    """
    schedule = fetcher.get(SCHEDULE)
    tips = analysis.tips_by_game(schedule.json()) if schedule.ok else {}
    files = []
    stamps: list[dict[str, Any]] = []
    pairs: list[tuple[str, datetime]] = []
    finished = (STANDARD_DAY, DAYLIGHT_DAY)
    with_tips = tuple(dict.fromkeys((today, today - timedelta(days=1), *finished)))
    for day in (*with_tips, *(date(season + 1, 1, 15) for season in BACKFILL_SEASONS)):
        reply = fetcher.get(LINEUPS.format(day))
        row: dict[str, Any] = {"day": day.isoformat(), "status": reply.status, "fetched_at": reply.fetched_at}
        if reply.ok:
            payload = read_json(reply.body)
            entries = analysis.lineup_entries(payload)
            teams = analysis.team_states(entries)
            row |= {
                "last_modified": reply.headers.get("last-modified", ""),
                "players": len(entries),
                "lineup_statuses": dict(Counter(entry["lineup_status"] for entry in entries)),
                "roster_statuses": dict(Counter(entry["roster_status"] for entry in entries)),
                "teams": len(teams),
                "teams_expected": sum(team["expected"] >= 5 for team in teams.values()),
                "teams_confirmed": sum(team["confirmed"] >= 5 for team in teams.values()),
                "time_fields": analysis.time_fields(payload),
            }
            for name, team in teams.items() if day in with_tips else ():
                tip = tips.get(name.split()[0])
                if team["confirmed"] >= 5 and team["latest_stamp"] and tip:
                    if day in finished:
                        pairs.append((team["latest_stamp"], tip))
                    stamps.append(
                        {
                            "day": day.isoformat(),
                            "team": name,
                            "tip_eastern": f"{tip.astimezone(analysis.EASTERN):%I:%M %p}",
                            "stamp": team["latest_stamp"],
                            "minutes_after_tip": analysis.minutes_from(team["latest_stamp"], tip),
                        }
                    )
        print(f"  {day}: status {reply.status}, {row.get('teams_confirmed', 0)} teams confirmed")
        files.append(row)
    return {
        "schedule_status": schedule.status,
        "files": files,
        "time_zone": analysis.clock_change_zone(pairs),
        "stamps": stamps,
    }


def probe_stats(fetcher: Fetcher) -> dict[str, Any]:
    """Which stats.nba.com endpoints serve 2021-22 in full.

    Each endpoint is asked for three 2021-22 games and one 2025-26 game. A 2021-22 game is served in
    full when it fills every list the 2025-26 game fills.
    """

    def ask(endpoint: Any, game: str) -> tuple[int, dict[str, int]]:
        parameters = endpoint(game_id=game, get_request=False).parameters
        reply = fetcher.get(
            f"https://{STATS_HOST}/stats/{endpoint.endpoint}",
            {key: str(value) for key, value in parameters.items()},
        )
        return reply.status, analysis.shape(read_json(reply.body)) if reply.ok else {}

    rows = []
    for endpoint in STATS_ENDPOINTS:
        reference_status, reference = ask(endpoint, REFERENCE_GAME)
        row: dict[str, Any] = {
            "endpoint": endpoint.__name__,
            "reference_status": reference_status,
            "reference": reference,
            "games": [],
        }
        for label, game in GAMES_2021_22.items():
            status, measured = ask(endpoint, game)
            empty = analysis.missing_against(reference, measured)
            missing = [path for path in empty if not any(word in path.lower() for word in VARIES_BY_GAME)]
            row["games"].append(
                {
                    "game": label,
                    "game_id": game,
                    "status": status,
                    "in_full": status == 200 and bool(reference) and not missing,
                    "empty_lists": missing,
                    "empty_lists_that_vary_by_game": [path for path in empty if path not in missing],
                    "shape": measured,
                }
            )
        row["in_full"] = all(game["in_full"] for game in row["games"])
        print(f"  {row['endpoint']}: {'in full' if row['in_full'] else 'NOT in full'}")
        rows.append(row)
    return {"endpoints": rows}


def probe_odds(fetcher: Fetcher) -> dict[str, Any]:
    """That The Odds API charges what its documentation says: 3 credits live and 30 historical.

    The events list is free and comes first, so a bad key or an empty account stops the probe before
    it spends anything.
    """
    calls = []
    needed = sum(cost for *_, cost in odds_calls())
    for label, url, parameters, expected in odds_calls():
        reply = fetcher.get_with_key(url, parameters, "apiKey")
        row: dict[str, Any] = {
            "call": label,
            "status": reply.status,
            "documented": expected,
            "charged": _number(reply.headers.get("x-requests-last")),
            "used": _number(reply.headers.get("x-requests-used")),
            "remaining": _number(reply.headers.get("x-requests-remaining")),
            "fetched_at": reply.fetched_at,
        }
        if reply.ok:
            payload = reply.json()
            events = payload.get("data", []) if isinstance(payload, dict) else payload
            row |= {"games": len(events), "books": analysis.books_seen(events)}
            if isinstance(payload, dict):
                row["snapshot"] = payload.get("timestamp")
        else:
            row["error"] = fetcher.redact(reply.body.decode(errors="replace")[:300])
        print(f"  {label}: status {reply.status}, charged {row['charged']}, documented {expected}")
        calls.append(row)
        if label == "the events list" and not reply.ok:
            return {
                "calls": calls,
                "stopped": f"Stopped before spending: the events list answered {reply.status}.",
            }
        if label == "the events list" and (row["remaining"] or 0) < needed:
            return {
                "calls": calls,
                "stopped": f"Stopped before spending: the account needs {needed} credits.",
            }
    return {"calls": calls, "stopped": ""}


def _number(text: str | None) -> int | None:
    try:
        return round(float(text)) if text is not None else None
    except ValueError:
        return None
