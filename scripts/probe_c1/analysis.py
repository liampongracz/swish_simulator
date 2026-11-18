"""What the probe works out from a response. Nothing here fetches anything, so all of it is tested."""

import math
import statistics
from collections import Counter
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

EASTERN = ZoneInfo("America/New_York")

# The fields of a foul in the live play-by-play that could hold where it happened.
ZONE_KEYS = ("area", "areaDetail")
COORDINATE_KEYS = ("x", "y")


def filled(value: object) -> bool:
    """Whether a field holds something. Zero counts, because a coordinate can be zero."""
    return value is not None and value != "" and value != [] and value != {}


def game_id(season: int, number: int, kind: int = 2) -> str:
    """The NBA's ID for a game. ``season`` is the year it starts in; ``kind`` 2 is the regular season."""
    return f"00{kind}{season % 100:02d}{number:05d}"


def season_label(season: int) -> str:
    return f"{season}-{(season + 1) % 100:02d}"


# The live play-by-play.


def foul_summary(payload: Any) -> dict[str, Any]:
    """Count, over one whole game, how many fouls carry a zone, coordinates and each other field."""
    actions = payload["game"]["actions"]
    fouls = [action for action in actions if action.get("actionType") == "foul"]
    fields: Counter[str] = Counter()
    for foul in fouls:
        fields.update(key for key, value in foul.items() if filled(value))
    last = actions[-1] if actions else {}
    return {
        "actions": len(actions),
        "fouls": len(fouls),
        "with_zone": sum(any(filled(foul.get(key)) for key in ZONE_KEYS) for foul in fouls),
        "with_coordinates": sum(all(filled(foul.get(key)) for key in COORDINATE_KEYS) for foul in fouls),
        "with_fouled_player": fields["foulDrawnPersonId"],
        "with_official": fields["officialId"],
        "fields": dict(sorted(fields.items())),
        "played": str(actions[0].get("timeActual", ""))[:10] if actions else "",
        "last_action": f"{last.get('actionType', '')} {last.get('subType', '')}".strip(),
    }


def has_zones(summary: dict[str, Any]) -> bool:
    """Whether most fouls in a game carry a zone."""
    return bool(summary["fouls"]) and summary["with_zone"] * 2 > summary["fouls"]


# Injury report files.

REPORT_FOLDER = "https://ak-static.cms.nba.com/referee/injury/"


def report_url(day: date, hour: int, minute: int = 0, *, with_minutes: bool) -> str:
    """The address of one report. The time is Eastern.

    Until December 2025 a name carried the hour, such as 05PM. Since then it carries the minutes too,
    such as 05_15PM.
    """
    clock = datetime(2000, 1, 1, hour, minute)
    stamp = clock.strftime("%I_%M%p") if with_minutes else clock.strftime("%I%p")
    return f"{REPORT_FOLDER}Injury-Report_{day.isoformat()}_{stamp}.pdf"


def day_slots(step_minutes: int) -> list[tuple[int, int]]:
    """Every (hour, minute) of a day, ``step_minutes`` apart."""
    return [divmod(minutes, 60) for minutes in range(0, 24 * 60, step_minutes)]


def weekly_days(first: date, last: date, weekday: int = 4) -> list[date]:
    """One day in each week from ``first`` to ``last``. Weekday 4 is Friday."""
    day = first + timedelta(days=(weekday - first.weekday()) % 7)
    days = []
    while day <= last:
        days.append(day)
        day += timedelta(days=7)
    return days


def slot_label(hour: int, minute: int) -> str:
    return datetime(2000, 1, 1, hour, minute).strftime("%I:%M %p").lstrip("0")


# The lineups file and the schedule.


def _walk(node: Any, inside: tuple[dict[str, Any], ...] = ()) -> Iterator[tuple[dict[str, Any], ...]]:
    """Every dictionary in a JSON value, each with the dictionaries around it, outermost first."""
    if isinstance(node, dict):
        chain = (*inside, node)
        yield chain
        for value in node.values():
            yield from _walk(value, chain)
    elif isinstance(node, list):
        for item in node:
            yield from _walk(item, inside)


def _nearest(chain: tuple[dict[str, Any], ...], *keys: str) -> Any:
    """The value of the first of ``keys`` found in the innermost dictionary that has one."""
    for holder in reversed(chain):
        for key in keys:
            if filled(holder.get(key)):
                return holder[key]
    return None


def lineup_entries(payload: Any) -> list[dict[str, Any]]:
    """One row for each player the lineups file lists, wherever it sits in the file.

    A player is any record with a ``lineupStatus`` field. Its team and game come from the records
    around it, so a change in the file's layout doesn't lose them.
    """
    rows = []
    for chain in _walk(payload):
        player = chain[-1]
        if "lineupStatus" not in player:
            continue
        rows.append(
            {
                "game_id": str(_nearest(chain[:-1], "gameId") or ""),
                "team": str(_nearest(chain[:-1], "teamAbbreviation", "teamTricode", "teamId") or ""),
                "player": str(_nearest(chain[-1:], "playerName", "lastName", "personId") or ""),
                "lineup_status": str(player.get("lineupStatus") or ""),
                "roster_status": str(player.get("rosterStatus") or ""),
                "position": str(player.get("position") or ""),
                "stamp": str(_nearest(chain[-1:], "timestamp", "timeStamp", "lastUpdated") or ""),
            }
        )
    return rows


def time_fields(payload: Any) -> dict[str, list[str]]:
    """Every field whose name suggests a time, with its lowest and highest value."""
    seen: dict[str, list[str]] = {}
    for chain in _walk(payload):
        for key, value in chain[-1].items():
            if isinstance(value, str) and value and any(word in key.lower() for word in ("time", "stamp")):
                seen.setdefault(key, []).append(value)
    return {key: [min(values), max(values)] for key, values in sorted(seen.items())}


def team_states(entries: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """For each team in each game: how many starters are expected or confirmed, and the latest stamp."""
    teams: dict[str, dict[str, Any]] = {}
    for entry in entries:
        team = teams.setdefault(
            f"{entry['game_id']} {entry['team']}",
            {"expected": 0, "confirmed": 0, "listed": 0, "inactive": 0, "latest_stamp": ""},
        )
        status = entry["lineup_status"].lower()
        starter = filled(entry["position"])
        team["listed"] += 1
        team["expected"] += starter and status == "expected"
        team["confirmed"] += starter and status == "confirmed"
        team["inactive"] += entry["roster_status"].lower() == "inactive"
        team["latest_stamp"] = max(team["latest_stamp"], entry["stamp"])
    return teams


def first_seen(snapshots: list[tuple[datetime, list[dict[str, Any]]]]) -> dict[str, dict[str, Any]]:
    """For each team, the fetch time of the first copy that shows five expected and five confirmed
    starters. ``snapshots`` are (fetch time, entries) pairs in the order they were fetched."""
    seen: dict[str, dict[str, Any]] = {}
    for fetched_at, entries in snapshots:
        for team, state in team_states(entries).items():
            row = seen.setdefault(team, {"expected_at": None, "confirmed_at": None, "confirmed_stamp": ""})
            if row["expected_at"] is None and state["expected"] >= 5:
                row["expected_at"] = fetched_at
            if row["confirmed_at"] is None and state["confirmed"] >= 5:
                row["confirmed_at"] = fetched_at
                row["confirmed_stamp"] = state["latest_stamp"]
    return seen


def parse_stamp(raw: str) -> datetime | None:
    """Read a time stamp. The result has a time zone only if the stamp names one."""
    try:
        return datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    except ValueError:
        return None


def tips_by_game(schedule: Any) -> dict[str, datetime]:
    """Each game's scheduled tip in UTC, from the NBA schedule file."""
    tips = {}
    for chain in _walk(schedule):
        game = chain[-1]
        tip = parse_stamp(str(game.get("gameDateTimeUTC") or ""))
        if filled(game.get("gameId")) and tip is not None:
            tips[str(game["gameId"])] = tip if tip.tzinfo else tip.replace(tzinfo=UTC)
    return tips


def stamp_zone(pairs: list[tuple[str, datetime]], before: str = "the tip") -> dict[str, Any]:
    """Work out the time zone of the lineups file's stamps.

    ``pairs`` are (stamp of a confirmed lineup, a moment it must come shortly before). That moment is
    the game's tip, or the fetch time of the first copy that showed the lineup. The stamp is read as UTC
    and as Eastern, and the reading that puts the typical stamp within three hours before the moment is
    the right one.
    """
    readings: dict[str, list[float]] = {"UTC": [], "Eastern": []}
    explicit = 0
    for raw, moment in pairs:
        stamp = parse_stamp(raw)
        if stamp is None:
            continue
        if stamp.tzinfo is not None:
            explicit += 1
            continue
        for name, zone in (("UTC", UTC), ("Eastern", EASTERN)):
            readings[name].append((stamp.replace(tzinfo=zone) - moment).total_seconds() / 60)
    medians = {name: round(statistics.median(values)) for name, values in readings.items() if values}
    fits = [name for name, minutes in medians.items() if -180 <= minutes <= 15]
    if explicit and not medians:
        verdict = "The stamps name their own time zone."
    elif len(fits) == 1:
        verdict = f"{fits[0]}: the typical confirmed stamp is {-medians[fits[0]]} minutes before {before}."
    elif not medians:
        verdict = "Not measured: no confirmed lineup with a stamp was found."
    else:
        verdict = f"Not settled: neither reading, or both, puts the stamps shortly before {before}."
    return {"verdict": verdict, "lineups": len(readings["UTC"]) + explicit, "minutes_after": medians}


def minutes_from(raw: str, moment: datetime) -> dict[str, int]:
    """How many minutes a stamp falls after a moment, reading the stamp as UTC and as Eastern.

    Empty if the stamp can't be read or names its own time zone.
    """
    stamp = parse_stamp(raw)
    if stamp is None or stamp.tzinfo is not None:
        return {}
    return {
        name: round((stamp.replace(tzinfo=zone) - moment).total_seconds() / 60)
        for name, zone in (("UTC", UTC), ("Eastern", EASTERN))
    }


def clock_change_zone(pairs: list[tuple[str, datetime]]) -> dict[str, Any]:
    """Work out the time zone of the stamps from games on both sides of a clock change.

    ``pairs`` are (stamp of a confirmed lineup, that game's tip in UTC). The distance from a stamp to its
    tip can't settle the zone alone: in winter a stamp two hours before the tip when read as UTC is three
    hours after it when read as Eastern, and either could be what the stamp records. But a stamp read in
    the wrong zone moves an hour against the tip when the clocks change. So the right reading is the one
    that sits the same distance from the tip in standard time and in daylight time.
    """
    minutes: dict[str, dict[str, list[int]]] = {name: {} for name in ("UTC", "Eastern")}
    for raw, tip in pairs:
        clock = "daylight" if tip.astimezone(EASTERN).dst() else "standard"
        for name, distance in minutes_from(raw, tip).items():
            minutes[name].setdefault(clock, []).append(distance)
    medians = {
        name: {clock: round(statistics.median(values)) for clock, values in sorted(clocks.items())}
        for name, clocks in minutes.items()
    }
    steady = [
        name
        for name, clocks in medians.items()
        if len(clocks) == 2 and abs(clocks["standard"] - clocks["daylight"]) <= 20
    ]
    if len(steady) == 1:
        distance = medians[steady[0]]["standard"]
        side = "before" if distance < 0 else "after"
        verdict = (
            f"{steady[0]}: the typical stamp is {abs(distance)} minutes {side} the tip, "
            "in standard time and in daylight time alike."
        )
    elif any(len(clocks) < 2 for clocks in medians.values()):
        verdict = "Not settled: it takes confirmed lineups from both standard time and daylight time."
    else:
        verdict = (
            "Not settled: neither reading, or both, keeps its distance from the tip across the clock change."
        )
    lineups = sum(len(values) for values in minutes["UTC"].values())
    spans = {
        name: {clock: [min(values), max(values)] for clock, values in sorted(clocks.items())}
        for name, clocks in minutes.items()
    }
    return {
        "verdict": verdict,
        "lineups": lineups,
        "median_minutes_after_tip": medians,
        "least_and_most_minutes_after_tip": spans,
    }


# stats.nba.com responses.


def shape(payload: Any) -> dict[str, int]:
    """How much a response holds: the total length of every list, by where it sits.

    Player lists also get a count of the players with at least one statistic that isn't zero, since an
    endpoint can answer for an old game with every player listed and every number empty.
    """
    sizes: Counter[str] = Counter()

    def visit(node: Any, path: str) -> None:
        if isinstance(node, dict):
            if path == "resultSets[]" and "rowSet" in node:
                sizes[f"resultSets.{node.get('name')}"] += len(node["rowSet"])
                return
            for key, value in node.items():
                visit(value, f"{path}.{key}" if path else key)
        elif isinstance(node, list):
            sizes[path] += len(node)
            for item in node:
                if isinstance(item, dict):
                    numbers = item.get("statistics")
                    if isinstance(numbers, dict):
                        sizes[f"{path} with numbers"] += any(
                            isinstance(value, int | float) and value != 0 for value in numbers.values()
                        )
                    visit(item, f"{path}[]")

    visit(payload, "")
    return dict(sorted(sizes.items()))


def missing_against(reference: dict[str, int], measured: dict[str, int]) -> list[str]:
    """The lists a reference game fills and this game leaves empty."""
    return [path for path, size in reference.items() if size and not measured.get(path)]


# The Odds API.


def expected_credits(markets: int, books: int, *, historical: bool) -> int:
    """What the documentation says a game-lines call costs. Every 10 books count as one region."""
    return (10 if historical else 1) * markets * math.ceil(books / 10)


def books_seen(events: Any) -> dict[str, int]:
    """How many games each book has prices for in an odds response."""
    counts: Counter[str] = Counter()
    for event in events if isinstance(events, list) else []:
        counts.update(str(book.get("key")) for book in event.get("bookmakers", []))
    return dict(sorted(counts.items()))
