"""Turns what the probe measured into one page, in the order of the Data collectors tab's table."""

from typing import Any

NOT_RUN = "Not measured yet."


def build(results: dict[str, Any]) -> str:
    """The summary, as Markdown. ``results`` maps a check's name to what it returned."""
    parts = [
        "# Step C1: what the source checks measured",
        "",
        *_section("The first season the live play-by-play feed serves", results.get("feed"), _feed),
        *_section("The season in which foul zones begin", results.get("fouls"), _fouls),
        *_section(
            "Injury reports: gaps, the change to 15 minutes, reports a day",
            results.get("injuries"),
            _injuries,
        ),
        *_section("Lineups file: the time zone of its stamps", results.get("lineups"), _lineups),
        *_section("Lineups file: when each version appears", results.get("lineups_watch"), _watch),
        *_section("The Odds API: what the first calls were charged", results.get("odds"), _odds),
        *_section("stats.nba.com: which endpoints serve 2021-22 in full", results.get("stats"), _stats),
    ]
    return "\n".join(parts) + "\n"


def _section(title: str, result: dict[str, Any] | None, render: Any) -> list[str]:
    if result is None:
        body = [NOT_RUN]
    elif result.get("failed"):
        body = [f"Stopped early and can be run again: {result['failed']}"]
    else:
        body = render(result)
    return [f"## {title}", "", *body, ""]


def _table(header: list[str], rows: list[list[Any]]) -> list[str]:
    lines = ["| " + " | ".join(header) + " |", "|" + " --- |" * len(header)]
    lines += ["| " + " | ".join("" if cell is None else str(cell) for cell in row) + " |" for row in rows]
    return lines


def _feed(result: dict[str, Any]) -> list[str]:
    lines = [f"First season served: **{result['first_season'] or 'none of those checked'}**."]
    if result.get("partly_served"):
        lines.append("Only one of that season's two sampled games is served, so it may be partly served.")
    whole = result.get("whole_game") or {}
    if whole.get("actions"):
        lines.append(
            f"Game {whole['game']} of that season, read whole: {whole['actions']} actions, ending with "
            f'"{whole["last_action"]}"; {whole["fouls"]} fouls, {whole["with_zone"]} with a zone, '
            f"{whole['with_coordinates']} with coordinates."
        )
    lines += [
        "",
        *_table(
            ["Season", "Game", "Status"], [[r["season"], r["game"], r["status"]] for r in result["checked"]]
        ),
    ]
    return lines


def _fouls(result: dict[str, Any]) -> list[str]:
    lines = []
    last, first = result.get("last_without"), result.get("first_with")
    if last and first:
        lines.append(
            f"Zones begin in **{first['season']}**: the last game read without them is game {last['game']} "
            f"of {last['season']}, played {last['played']}, and the first with them is game {first['game']} "
            f"of {first['season']}, played {first['played']}."
        )
    if result.get("note"):
        lines.append(result["note"])
    rows = [
        [
            game["season"],
            game["game"],
            game.get("played", f"status {game['status']}"),
            game.get("fouls"),
            game.get("with_zone"),
            game.get("with_coordinates"),
            game.get("with_fouled_player"),
            game.get("with_official"),
            game.get("last_action"),
        ]
        for game in result["games"]
    ]
    header = [
        "Season",
        "Game",
        "Played",
        "Fouls",
        "With a zone",
        "With coordinates",
        "With the fouled player",
    ]
    return [*lines, "", *_table([*header, "With the official", "Last action"], rows)]


def _injuries(result: dict[str, Any]) -> list[str]:
    if result.get("error"):
        return [result["error"]]
    lines = [
        f"First day with a report on the quarter hour: **{result['first_quarter_hour_day']}**. "
        f"First day whose file names carry minutes: **{result['first_day_named_with_minutes']}**.",
        "",
        *_table(
            ["Day", "5 PM, hourly name", "5 PM, name with minutes", "5:15 PM report"],
            [
                [d["day"], d["hourly_name"], d["minutes_name"], d["quarter_hour_report"]]
                for d in result["change_days"]
            ],
        ),
        "",
        "Reports in a day:",
        "",
        *_table(
            ["Day", "Reports", "Times checked", "First", "Last"],
            [
                [d["day"], d["reports"], d["checked"], *(d["times"][:1] or [""]), *(d["times"][-1:] or [""])]
                for d in result["reports_in_a_day"]
            ],
        ),
        "",
        "History, from the 5 PM report on one Friday of each week:",
        "",
    ]
    rows = []
    for season in result["seasons"]:
        gaps = "; ".join(
            f"{gap['day']} (reports on days around it: {_days(gap['days_around_with_a_report'])})"
            for gap in season["missing"]
        )
        found = f"{season['weeks_with_a_report']} of {season['weeks_sampled']}"
        rows.append([season["season"], found, gaps or "none", season["note"]])
    lines += _table(["Season", "Weeks with a report", "Fridays without one", "Note"], rows)
    return [*lines, "", f"Statuses the host gave: {result['statuses']}."]


def _days(days: list[str] | None) -> str:
    if days is None:
        return "not checked"
    return ", ".join(days) or "none within three days"


def _lineups(result: dict[str, Any]) -> list[str]:
    zone = result["time_zone"]
    lines = [
        f"Time zone of the stamps: **{zone['verdict']}** Measured on {zone['lineups']} confirmed lineups. "
        f"Median minutes from tip to stamp under each reading: {zone['median_minutes_after_tip']}. "
        f"Least and most: {zone.get('least_and_most_minutes_after_tip')}.",
        "",
    ]
    rows = [
        [
            file["day"],
            file["status"],
            file.get("teams"),
            file.get("teams_expected"),
            file.get("teams_confirmed"),
            file.get("last_modified"),
            file.get("time_fields"),
        ]
        for file in result["files"]
    ]
    header = ["Day", "Status", "Teams", "Expected", "Confirmed", "Last changed, by the host", "Time fields"]
    note = (
        "Status 310 stands for a redirect that goes in a circle, which is how the host answers for some days."
    )
    stamps = [
        [
            stamp["day"],
            stamp["team"],
            stamp["tip_eastern"],
            stamp["stamp"],
            stamp["minutes_after_tip"].get("UTC"),
            stamp["minutes_after_tip"].get("Eastern"),
        ]
        for stamp in result.get("stamps", [])
    ]
    by_team = [
        "Day",
        "Team",
        "Tip, Eastern",
        "Stamp",
        "Minutes after tip, as UTC",
        "Minutes after tip, as Eastern",
    ]
    return [*lines, *_table(header, rows), "", note, "", *_table(by_team, stamps)]


def _watch(result: dict[str, Any]) -> list[str]:
    lines = [
        f"Watched {result['day']} from {result['first_poll']} to {result['last_poll']} Eastern: "
        f"{result['polls']} polls, {result['failed_polls']} failed, {result['copies']} different copies.",
        f"The day's file was first served at {result['file_first_served'] or 'no time while watching'}.",
        f"Expected lineups first seen, minutes before the tip: {result['expected_minutes_before_tip']}.",
        f"Confirmed lineups first seen, minutes before the tip: {result['confirmed_minutes_before_tip']}.",
        f"Time zone of the stamps, from fetch times: {result['time_zone_from_fetch_times']['verdict']}",
        "",
    ]
    rows = [
        [
            team["team"],
            team["tip"],
            team["expected_first_seen"],
            team["expected_minutes_before_tip"],
            team["confirmed_first_seen"],
            team["confirmed_minutes_before_tip"],
            team["confirmed_stamp"],
        ]
        for team in result["teams"]
    ]
    header = [
        "Team",
        "Tip",
        "Expected first seen",
        "Minutes before",
        "Confirmed first seen",
        "Minutes before",
    ]
    return [*lines, *_table([*header, "Stamp when confirmed"], rows)]


def _odds(result: dict[str, Any]) -> list[str]:
    rows = []
    for call in result["calls"]:
        agrees = "yes" if call["charged"] == call["documented"] else "NO"
        books = ", ".join(f"{book} {games}" for book, games in call.get("books", {}).items())
        rows.append(
            [
                call["call"],
                call["status"],
                call["documented"],
                call["charged"],
                agrees,
                call["remaining"],
                call.get("games"),
                books or call.get("error", ""),
            ]
        )
    header = ["Call", "Status", "Documented", "Charged", "As documented", "Credits left", "Games"]
    lines = _table([*header, "Books, with the games each prices"], rows)
    return [*lines, "", result["stopped"]] if result.get("stopped") else lines


def _stats(result: dict[str, Any]) -> list[str]:
    rows = []
    for endpoint in result["endpoints"]:
        problems = "; ".join(
            f"{game['game']}: status {game['status']}"
            + (f", empty: {', '.join(game['empty_lists'])}" if game["empty_lists"] else "")
            for game in endpoint["games"]
            if not game["in_full"]
        )
        if not endpoint["reference"]:
            problems = (
                f"The 2025-26 game to compare with wasn't served (status {endpoint['reference_status']})."
            )
        varies = sorted(
            {path for game in endpoint["games"] for path in game.get("empty_lists_that_vary_by_game", [])}
        )
        rows.append(
            [endpoint["endpoint"], "yes" if endpoint["in_full"] else "NO", problems, ", ".join(varies)]
        )
    header = ["Endpoint", "Serves 2021-22 in full", "What is missing", "Empty in some games, and not counted"]
    return _table(header, rows)
