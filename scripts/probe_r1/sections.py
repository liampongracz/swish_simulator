"""The reference checks. Each returns what it measured as plain data, which the report turns into text.

The questions come from the plan for the Reference collector: what a past season's team roster really
lists, which coaches it names, how far back each endpoint goes, and which fields come back filled.
"""

import json
import unicodedata
from collections import Counter
from typing import Any

from nba_api.stats import endpoints
from nba_api.stats.static import teams as static_teams

from scripts.probe_c1.fetch import STATS_HOST, Fetcher

Rows = list[dict[str, Any]]

# A finished season with moves whose dates are known, to see what a past roster lists.
PAST_SEASON = "2024-25"
CURRENT_SEASON = "2026-27"
# Players traded during that season: the team each left and the team each joined.
TRADED = {
    "Luka Doncic": ("DAL", "LAL"),
    "Anthony Davis": ("LAL", "DAL"),
    "De'Aaron Fox": ("SAC", "SAS"),
    "Zach LaVine": ("CHI", "SAC"),
    "Jimmy Butler": ("MIA", "GSW"),
}
# Teams that changed head coach during that season: the one who left and the one who took over.
COACH_CHANGES = {
    "SAC": ("Mike Brown", "Doug Christie"),
    "MEM": ("Taylor Jenkins", "Tuomas Iisalo"),
    "DEN": ("Michael Malone", "David Adelman"),
}
# One team's roster in older seasons and in this one, to see how far back the fields and coaches go.
ONE_TEAM = "LAL"
ONE_TEAM_SEASONS = ("2010-11", "2015-16", "2021-22", CURRENT_SEASON)
COMBINE_SEASONS = ("2000-01", "2005-06", "2010-11", "2015-16", "2020-21", PAST_SEASON, CURRENT_SEASON)
ANTHRO_SEASONS = ("2010-11", PAST_SEASON)
TOTALS_SEASONS = ("2010-11", PAST_SEASON)
ROSTER_FIELDS = ("POSITION", "HEIGHT", "WEIGHT", "BIRTH_DATE", "EXP", "HOW_ACQUIRED")
PLAYER_FIELDS = (
    "POSITION",
    "HEIGHT",
    "WEIGHT",
    "BIRTHDATE",
    "DRAFT_YEAR",
    "DRAFT_ROUND",
    "DRAFT_NUMBER",
    "FROM_YEAR",
    "TO_YEAR",
)
COMBINE_FIELDS = ("HEIGHT_WO_SHOES", "WEIGHT", "WINGSPAN", "STANDING_REACH")
# A player to read one CommonPlayerInfo answer for.
ONE_PLAYER = 1629029


def plain(name: str) -> str:
    """A name in lowercase ASCII, so Dončić and Doncic compare equal."""
    folded = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    return " ".join(folded.lower().split())


def tables(body: bytes) -> dict[str, Rows]:
    """The tables of a stats.nba.com answer, each as a list of rows by column name."""
    whole = json.loads(body)
    sets = whole.get("resultSets", whole.get("resultSet", []))
    if isinstance(sets, dict):
        sets = [sets]
    return {
        each["name"]: [dict(zip(each["headers"], row, strict=False)) for row in each["rowSet"]]
        for each in sets
    }


def ask(fetcher: Fetcher, endpoint: Any, **arguments: Any) -> tuple[int, dict[str, Rows]]:
    """One endpoint's answer, with nba_api's own parameters for it."""
    parameters = endpoint(get_request=False, **arguments).parameters
    reply = fetcher.get(
        f"https://{STATS_HOST}/stats/{endpoint.endpoint}",
        {key: "" if value is None else str(value) for key, value in parameters.items()},
    )
    return reply.status, tables(reply.body) if reply.ok else {}


def filled(rows: Rows, fields: tuple[str, ...]) -> dict[str, str]:
    """For each field, how many rows have a value. A field the rows don't have at all says so."""
    found = {}
    for field in fields:
        if not rows or field not in rows[0]:
            found[field] = "no such column"
        else:
            count = sum(row[field] not in (None, "", " ") for row in rows)
            found[field] = f"{count} of {len(rows)}"
    return found


def columns(rows: Rows) -> list[str]:
    return list(rows[0]) if rows else []


def team_ids() -> dict[str, int]:
    return {team["abbreviation"]: team["id"] for team in static_teams.get_teams()}


def roster(fetcher: Fetcher, team_id: int, season: str) -> tuple[int, Rows, Rows]:
    status, found = ask(fetcher, endpoints.CommonTeamRoster, team_id=team_id, season=season)
    return status, found.get("CommonTeamRoster", []), found.get("Coaches", [])


def coach_line(coach: dict[str, Any]) -> str:
    return f"{coach.get('COACH_NAME')} ({coach.get('COACH_TYPE')})"


def probe_rosters(fetcher: Fetcher) -> dict[str, Any]:
    """What the 30 team rosters of a finished season list: the players and coaches at its end, or
    everyone who was there during it."""
    teams = team_ids()
    on: dict[int, list[str]] = {}
    names: dict[int, str] = {}
    everyone: Rows = []
    coaches: dict[str, Rows] = {}
    statuses: Counter[int] = Counter()
    for team, team_id in sorted(teams.items()):
        status, players, staff = roster(fetcher, team_id, PAST_SEASON)
        statuses[status] += 1
        coaches[team] = staff
        everyone += players
        for player in players:
            on.setdefault(player["PLAYER_ID"], []).append(team)
            names[player["PLAYER_ID"]] = player["PLAYER"]
        print(f"  {team}: {len(players)} players, {len(staff)} coaches")

    by_name = {plain(name): player for player, name in names.items()}
    traded = {}
    for name, (left, joined) in TRADED.items():
        match = next((player for known, player in by_name.items() if known.startswith(plain(name))), None)
        traded[name] = {"left": left, "joined": joined, "listed_on": on.get(match, []) if match else []}

    changes: dict[str, dict[str, Any]] = {}
    for team, (left_name, took_over) in COACH_CHANGES.items():
        listed = {plain(str(coach.get("COACH_NAME"))): coach for coach in coaches.get(team, [])}
        changes[team] = {
            person: coach_line(listed[plain(person)]) if plain(person) in listed else "not listed"
            for person in (left_name, took_over)
        }
        changes[team]["all"] = [coach_line(coach) for coach in coaches.get(team, [])]

    # Who played that season, to see whether a player waived or traded away is on any roster.
    status, totals = ask(
        fetcher, endpoints.LeagueDashPlayerStats, season=PAST_SEASON, per_mode_detailed="Totals"
    )
    played = {row["PLAYER_ID"]: row["PLAYER_NAME"] for row in totals.get("LeagueDashPlayerStats", [])}
    played_not_listed = sorted(name for player, name in played.items() if player not in on)
    listed_not_played = sorted(name for player, name in names.items() if player not in played)
    heads = Counter(
        sum(1 for coach in staff if str(coach.get("COACH_TYPE", "")).strip() == "Head Coach")
        for staff in coaches.values()
    )
    return {
        "season": PAST_SEASON,
        "statuses": dict(statuses),
        "players": len(names),
        "rows": len(everyone),
        "on_two_or_more": sorted(
            f"{names[player]}: {', '.join(where)}" for player, where in on.items() if len(where) > 1
        ),
        "roster_columns": columns(everyone),
        "coach_columns": columns(next((staff for staff in coaches.values() if staff), [])),
        "filled": filled(everyone, ROSTER_FIELDS),
        "traded": traded,
        "coach_changes": changes,
        "coach_types": dict(Counter(str(c.get("COACH_TYPE")) for staff in coaches.values() for c in staff)),
        "teams_by_head_coaches_listed": {str(count): teams_ for count, teams_ in sorted(heads.items())},
        "totals_status": status,
        "played": len(played),
        "played_not_listed": len(played_not_listed),
        "played_not_listed_examples": played_not_listed[:12],
        "listed_not_played": len(listed_not_played),
    }


def probe_seasons(fetcher: Fetcher) -> dict[str, Any]:
    """One team's roster in older seasons and in this one: how far back the fields and coaches go."""
    team_id = team_ids()[ONE_TEAM]
    rows = []
    for season in ONE_TEAM_SEASONS:
        status, players, staff = roster(fetcher, team_id, season)
        rows.append(
            {
                "season": season,
                "status": status,
                "players": len(players),
                "coaches": len(staff),
                "head_coaches": [
                    str(coach.get("COACH_NAME"))
                    for coach in staff
                    if str(coach.get("COACH_TYPE", "")).strip() == "Head Coach"
                ],
                "filled": filled(players, ROSTER_FIELDS),
            }
        )
        print(f"  {ONE_TEAM} {season}: {len(players)} players, {len(staff)} coaches")
    return {"team": ONE_TEAM, "seasons": rows}


def probe_draft(fetcher: Fetcher) -> dict[str, Any]:
    """Draft history in one call, and the combine's measurements season by season."""
    status, found = ask(fetcher, endpoints.DraftHistory)
    picks = found.get("DraftHistory", [])
    years = sorted({str(pick.get("SEASON")) for pick in picks})
    result: dict[str, Any] = {
        "history_status": status,
        "picks": len(picks),
        "columns": columns(picks),
        "first_year": years[0] if years else None,
        "last_year": years[-1] if years else None,
        "picks_by_recent_year": {
            year: sum(str(p.get("SEASON")) == year for p in picks) for year in years[-4:]
        },
        "combine": [],
        "anthro": [],
    }
    print(f"  draft history: {len(picks)} picks")
    for season in COMBINE_SEASONS:
        status, found = ask(fetcher, endpoints.DraftCombineStats, season_all_time=season)
        rows = found.get("DraftCombineStats", [])
        result["combine"].append(
            {"season": season, "status": status, "players": len(rows), "filled": filled(rows, COMBINE_FIELDS)}
        )
        print(f"  combine {season}: {len(rows)} players")
        if rows and "columns" not in result.get("combine_shape", {}):
            result["combine_shape"] = {"columns": columns(rows)}
    for season in ANTHRO_SEASONS:
        status, found = ask(fetcher, endpoints.DraftCombinePlayerAnthro, season_year=season)
        rows = next(iter(found.values()), [])
        result["anthro"].append(
            {"season": season, "status": status, "players": len(rows), "filled": filled(rows, COMBINE_FIELDS)}
        )
    return result


def probe_players(fetcher: Fetcher) -> dict[str, Any]:
    """The calls that list many players at once, and one player's own details, for what each holds."""
    status, found = ask(fetcher, endpoints.PlayerIndex, season=PAST_SEASON, historical_nullable="1")
    index = found.get("PlayerIndex", [])
    now_status, now_found = ask(fetcher, endpoints.PlayerIndex, season=PAST_SEASON)
    all_status, all_found = ask(
        fetcher, endpoints.CommonAllPlayers, season=PAST_SEASON, is_only_current_season=0
    )
    everyone = all_found.get("CommonAllPlayers", [])
    one_status, one_found = ask(fetcher, endpoints.CommonPlayerInfo, player_id=ONE_PLAYER)
    one = one_found.get("CommonPlayerInfo", [])

    _, totals = ask(fetcher, endpoints.LeagueDashPlayerStats, season=PAST_SEASON, per_mode_detailed="Totals")
    played = {row["PLAYER_ID"] for row in totals.get("LeagueDashPlayerStats", [])}
    indexed = {row.get("PERSON_ID") for row in index}
    result: dict[str, Any] = {
        "season": PAST_SEASON,
        "index_status": status,
        "index_players": len(index),
        "index_columns": columns(index),
        "index_filled": filled(index, PLAYER_FIELDS),
        "index_without_historical_status": now_status,
        "index_without_historical_players": len(now_found.get("PlayerIndex", [])),
        "played": len(played),
        "played_and_in_index": len(played & indexed),
        "all_players_status": all_status,
        "all_players": len(everyone),
        "all_players_columns": columns(everyone),
        "one_player_status": one_status,
        "one_player_columns": columns(one),
        "one_player": {
            field: one[0].get(field)
            for field in (
                "DISPLAY_FIRST_LAST",
                "BIRTHDATE",
                "HEIGHT",
                "WEIGHT",
                "POSITION",
                "DRAFT_YEAR",
                "DRAFT_ROUND",
                "DRAFT_NUMBER",
            )
        }
        if one
        else {},
        "totals": [],
    }
    print(f"  player index: {len(index)} players. All players: {len(everyone)}")
    for season in TOTALS_SEASONS:
        status, found = ask(
            fetcher, endpoints.LeagueDashPlayerStats, season=season, per_mode_detailed="Totals"
        )
        rows = found.get("LeagueDashPlayerStats", [])
        result["totals"].append(
            {"season": season, "status": status, "players": len(rows), "columns": columns(rows)}
        )
        print(f"  season totals {season}: {len(rows)} players")
    return result


def calls_planned() -> int:
    """How many requests a full run makes."""
    return (
        len(static_teams.get_teams())
        + len(ONE_TEAM_SEASONS)
        + 1
        + len(COMBINE_SEASONS)
        + len(ANTHRO_SEASONS)
        + 4
        + len(TOTALS_SEASONS)
    )
